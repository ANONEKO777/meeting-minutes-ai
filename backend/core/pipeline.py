"""One run over a meeting: the steps of `Step` in order, each kept in `cache/<step>.json` with a
fingerprint of what it was made from.

A step whose fingerprint still fits is skipped, so a rerun does only what changed and a run that
was cut off goes on after its last finished step. MERGE and MINUTES write their file before their
cache entry: a crash between the two repeats the step, which gives the same result.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast

from pydantic import TypeAdapter

from backend.core import audio, echo
from backend.core.edits import grounded
from backend.core.errors import AppError
from backend.core.files import read_file, write_file
from backend.core.jobs import Job, JobBook, JobStatus
from backend.core.merge import merge, whole_track
from backend.core.model import (
    SCHEMA_VERSION,
    AsrSegment,
    LastRun,
    Meeting,
    MeetingSource,
    MeetingState,
    Span,
    SpeakerId,
    SpeakerTurn,
    Step,
    Track,
    Transcript,
)
from backend.core.ports import Cancelled, Diarizer, MinutesWriter, Recognizer
from backend.core.store import MeetingStore
from backend.core.terms import recited
from backend.core.zh_script import as_written

log = logging.getLogger(__name__)
T = TypeVar("T")

_SHARE: Mapping[Step, float] = {
    Step.AUDIO: 0.05,
    Step.VAD: 0.05,
    Step.ASR: 0.35,
    Step.DIARIZE: 0.2,
    Step.MERGE: 0.01,
    Step.MINUTES: 0.34,
}
"""How much of the progress bar each step is. A guess until a long meeting is measured."""
_STEPS = tuple(Step)
_PCM = {Track.MIC: "mic.pcm", Track.SYSTEM: "system.pcm"}


class Vad(Protocol):
    def speech(
        self,
        wav: Path,
        *,
        played: Path | None = None,
        progress: Callable[[float], None],
        cancel: threading.Event,
    ) -> list[Span]: ...


@dataclass(frozen=True, slots=True)
class Ports:
    vad: Vad
    recognizer: Recognizer
    diarizer: Diarizer
    minutes: MinutesWriter | None
    keys: Mapping[Step, str]
    """For each of VAD, ASR, DIARIZE and MINUTES, a text that changes when the model or a setting
    of it does, so that the step is run again."""
    terms: Sequence[str] = ()
    """What the recogniser is told to listen for."""
    names: Sequence[str] = ()
    """Names to spell the way they are written here, whether the recogniser was told or not."""


@dataclass(frozen=True, slots=True)
class _Audio:
    duration_ms: int
    tracks: tuple[Track, ...]


@dataclass(frozen=True, slots=True)
class _Merged:
    turns: str
    """The digest of the turns the transcript was made from (`merge` says what for)."""


def _digest(*parts: object) -> str:
    plain = TypeAdapter(object).dump_python(parts, mode="json")
    return hashlib.sha256(json.dumps(plain, sort_keys=True).encode()).hexdigest()


class _Cache:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(exist_ok=True)

    def _entry(self, step: Step) -> dict[str, Any]:
        try:
            entry: object = json.loads(read_file(self.folder / f"{step}.json"))
        except (FileNotFoundError, ValueError):
            return {}
        return cast("dict[str, Any]", entry) if isinstance(entry, dict) else {}

    def latest(self, step: Step, shape: type[T]) -> T | None:
        """The last result, whatever it was made from."""
        try:
            result = json.dumps(self._entry(step)["result"])
            return TypeAdapter(shape).validate_json(result, strict=True)
        except (KeyError, ValueError):
            return None

    def load(self, step: Step, fingerprint: str, shape: type[T]) -> T | None:
        if self._entry(step).get("fingerprint") != fingerprint:
            return None
        return self.latest(step, shape)

    def terms(self) -> tuple[str, ...]:
        """What the recogniser was told when it made the result that is kept."""
        return tuple(self._entry(Step.ASR).get("terms", ()))

    def save(self, step: Step, fingerprint: str, result: object, **more: object) -> None:
        entry = {
            "schema_version": SCHEMA_VERSION,
            "fingerprint": fingerprint,
            "result": result,
            **more,
        }
        write_file(self.folder / f"{step}.json", TypeAdapter(object).dump_json(entry))

    def expire(self, first: Step) -> None:
        for step in _STEPS[_STEPS.index(first) :]:
            if entry := self._entry(step):
                self.save(step, "", entry.get("result"))


class _Run:
    def __init__(
        self,
        store: MeetingStore,
        meeting: Meeting,
        ports: Ports,
        report: Callable[[Step, float], None],
        cancel: threading.Event,
        from_step: Step | None = None,
    ) -> None:
        self.store, self.meeting, self.ports = store, meeting, ports
        self.after_recognition = from_step in _STEPS[_STEPS.index(Step.ASR) + 1 :]
        self.report, self.cancel = report, cancel
        self.folder = store.folder(meeting.id)
        self.cache = _Cache(self.folder / "cache")
        self.wav = self.folder / "audio.wav"

    def step(
        self,
        step: Step,
        fingerprint: str,
        shape: type[T],
        make: Callable[[], T],
        **more: object,
    ) -> T:
        if self.cancel.is_set():
            raise Cancelled
        kept = self.cache.load(step, fingerprint, shape)
        if kept is None:
            self.report(step, 0.0)
            kept = make()
            self.cache.save(step, fingerprint, kept, **more)
        self.report(step, 1.0)
        return kept

    def go(self) -> list[Step]:
        """The steps that were left out because the app has nothing to do them with."""
        sound, made_from = self.audio()
        heard_from = made_from
        if len(sound.tracks) > 1:
            heard_from = _digest(made_from, echo.SETTINGS_KEY)
        self.drop_track_wavs()
        try:
            spans = self.step(
                Step.VAD,
                _digest(heard_from, self.ports.keys[Step.VAD]),
                dict[Track, list[Span]],
                lambda: self.find_speech(sound),
            )
            if not any(spans.values()):
                raise AppError("no_speech", "這段錄音裡沒有偵測到說話聲。")
            segments = self.segments(sound, spans, heard_from)
            turns = self.turns(sound, spans, made_from)
        finally:
            self.drop_track_wavs()
        self.merge(segments, turns)
        return self.write_minutes()

    def audio(self) -> tuple[_Audio, str]:
        if self.meeting.source is MeetingSource.RECORDED:
            pcms = {track: self.folder / name for track, name in _PCM.items()}
            pcms = {track: pcm for track, pcm in pcms.items() if audio.pcm_samples(pcm)}
            if not pcms:
                raise AppError("recording_empty", "這場錄音沒有任何聲音資料。")
            fingerprint = _digest({t: audio.pcm_samples(pcm) for t, pcm in pcms.items()})
            tracks = tuple(pcms)
        else:
            source = self.store.source(self.meeting.id)
            pcms = {}
            fingerprint = _digest(source.size, source.mtime_ns)
            tracks = (Track.MIX,)

        def make() -> _Audio:
            if pcms:
                audio.mix(list(pcms.values()), self.wav, cancel=self.cancel)
            else:
                self.convert_source()
            duration_ms = audio.wav_duration_ms(self.wav)
            if not duration_ms:
                raise AppError("audio_empty", "這個音檔沒有任何聲音資料。")
            return _Audio(duration_ms, tracks)

        kept = self.cache.load(Step.AUDIO, fingerprint, _Audio)
        if kept is not None and audio.wav_duration_ms(self.wav) != kept.duration_ms:
            self.cache.expire(Step.AUDIO)
        sound = self.step(Step.AUDIO, fingerprint, _Audio, make)
        if self.meeting.duration_ms != sound.duration_ms:
            self.store.update(self.meeting.id, lambda m: replace(m, duration_ms=sound.duration_ms))
        return sound, fingerprint

    def convert_source(self) -> None:
        file = Path(self.store.source(self.meeting.id).path)
        if file.is_file():
            audio.convert(file, self.wav, cancel=self.cancel)
        elif audio.wav_duration_ms(self.wav) is None:
            raise AppError(
                "source_missing", f"找不到原始檔案「{file.name}」，它可能已被移動或刪除。"
            )

    def drop_track_wavs(self) -> None:
        """Before a run too: one that was cut off may have left some made with older settings."""
        for track in _PCM:
            (self.cache.folder / f"{track}.wav").unlink(missing_ok=True)

    def track_wav(self, sound: _Audio, track: Track) -> Path:
        """`audio.wav` is the track itself when there is only one. Next to the computer's sound,
        the microphone is without what it heard of that."""
        if len(sound.tracks) == 1:
            return self.wav
        pcm, wav = self.folder / _PCM[track], self.cache.folder / f"{track}.wav"
        if not wav.exists():
            if track is Track.MIC:
                system = self.folder / _PCM[Track.SYSTEM]
                audio.without_echo(pcm, system, wav, cancel=self.cancel)
            else:
                audio.mix([pcm], wav, cancel=self.cancel)
        return wav

    def find_speech(self, sound: _Audio) -> dict[Track, list[Span]]:
        found: dict[Track, list[Span]] = {}
        for index, track in enumerate(sound.tracks):

            def progress(fraction: float, before: int = index) -> None:
                self.report(Step.VAD, (before + fraction) / len(sound.tracks))

            wav = self.track_wav(sound, track)
            two = track is Track.MIC and Track.SYSTEM in sound.tracks
            played = self.track_wav(sound, Track.SYSTEM) if two else None
            found[track] = self.ports.vad.speech(
                wav, played=played, progress=progress, cancel=self.cancel
            )
        return found

    def segments(
        self, sound: _Audio, spans: Mapping[Track, Sequence[Span]], heard_from: str
    ) -> list[AsrSegment]:
        def fingerprint(terms: Sequence[str]) -> str:
            return _digest(heard_from, spans, self.ports.keys[Step.ASR], terms)

        terms = self.ports.terms
        if self.after_recognition:
            # Who asks for new minutes did not ask to hear the meeting again with a longer list.
            told = self.cache.terms()
            if self.cache.load(Step.ASR, fingerprint(told), list[AsrSegment]) is not None:
                terms = told
        heard = self.step(
            Step.ASR,
            fingerprint(terms),
            list[AsrSegment],
            lambda: self.recognize(sound, spans),
            terms=terms,
        )
        # Outside the step, so that a new spelling or rule needs no new recognition.
        read_back = recited([segment.text for segment in heard], terms)
        heard = [segment for segment, echo in zip(heard, read_back, strict=True) if not echo]
        spelled = as_written([segment.text for segment in heard], self.ports.names)
        return [replace(s, text=text) for s, text in zip(heard, spelled, strict=True)]

    def recognize(self, sound: _Audio, spans: Mapping[Track, Sequence[Span]]) -> list[AsrSegment]:
        speech = {t: sum(s.end_ms - s.start_ms for s in found) for t, found in spans.items()}
        whole = sum(speech.values())
        done = 0
        segments: list[AsrSegment] = []
        for track, found in spans.items():
            if not found:
                continue

            def progress(fraction: float, before: int = done, own: int = speech[track]) -> None:
                self.report(Step.ASR, (before + fraction * own) / whole)

            segments += self.ports.recognizer.transcribe(
                self.track_wav(sound, track),
                found,
                track,
                terms=self.ports.terms,
                progress=progress,
                cancel=self.cancel,
            )
            done += speech[track]
        return segments

    def turns(
        self, sound: _Audio, spans: Mapping[Track, Sequence[Span]], made_from: str
    ) -> list[SpeakerTurn]:
        """Who spoke on the track that is not the microphone. The microphone is one person, who
        counts as one of the people the user named."""
        track = next((t for t in sound.tracks if t is not Track.MIC), None)
        found = spans.get(track, ()) if track else ()
        people = self.meeting.speaker_count
        if people is not None and Track.MIC in sound.tracks:
            people = max(1, people - 1)
        one_voice = people == 1 or not found
        key = "one voice" if one_voice else self.ports.keys[Step.DIARIZE]

        def make() -> list[SpeakerTurn]:
            if track is None or one_voice:
                return whole_track(found, SpeakerId("voice"))
            return self.ports.diarizer.diarize(
                self.track_wav(sound, track),
                found,
                speaker_count=people,
                progress=lambda fraction: self.report(Step.DIARIZE, fraction),
                cancel=self.cancel,
            )

        fingerprint = _digest(made_from, found, people, key)
        return self.step(Step.DIARIZE, fingerprint, list[SpeakerTurn], make)

    def merge(self, segments: Sequence[AsrSegment], turns: Sequence[SpeakerTurn]) -> None:
        used = _digest(turns)
        before = self.cache.latest(Step.MERGE, _Merged)

        def change(old: Transcript | None) -> Transcript:
            new_turns = before is None or before.turns != used
            return merge(segments, turns, old, new_turns=new_turns)

        def make() -> _Merged:
            self.store.update_transcript(self.meeting.id, change)
            return _Merged(used)

        if self.store.transcript(self.meeting.id) is None:
            self.cache.expire(Step.MERGE)
        self.step(Step.MERGE, _digest(segments, turns), _Merged, make)

    def write_minutes(self) -> list[Step]:
        writer, transcript = self.ports.minutes, self.store.transcript(self.meeting.id)
        if writer is None or transcript is None:
            return [Step.MINUTES]
        kept = self.store.minutes(self.meeting.id)

        def make() -> bool:
            minutes = writer.write(
                transcript,
                keep=None if kept is None else grounded(kept, transcript),
                progress=lambda fraction: self.report(Step.MINUTES, fraction),
                cancel=self.cancel,
            )
            self.store.update_minutes(self.meeting.id, lambda _: grounded(minutes, transcript))
            return True

        if kept is None:
            self.cache.expire(Step.MINUTES)
        fingerprint = _digest(transcript, self.ports.keys[Step.MINUTES])
        self.step(Step.MINUTES, fingerprint, bool, make)
        return []


def start(
    store: MeetingStore,
    jobs: JobBook,
    ports: Ports,
    meeting_id: str,
    from_step: Step | None = None,
) -> Job:
    """Queue a run. `from_step` repeats that step and all after it, whatever is kept."""
    before = store.meeting(meeting_id).state
    skipped: tuple[Step, ...] = ()

    def admit() -> None:
        nonlocal before
        before = store.meeting(meeting_id).state
        if before is MeetingState.RECORDING:
            raise AppError("still_recording", "這場會議還在錄音，請先停止錄音。", status=409)
        store.update(meeting_id, lambda m: replace(m, state=MeetingState.PROCESSING))

    def settle(status: JobStatus, problem: str | None) -> None:
        ended = {JobStatus.DONE: MeetingState.DONE, JobStatus.FAILED: MeetingState.FAILED}
        if status in ended:
            run = LastRun(skipped, problem)
            store.update(meeting_id, lambda m: replace(m, state=ended[status], last_run=run))
        else:
            store.update(meeting_id, lambda m: replace(m, state=before))

    def work(job: Job) -> Mapping[str, object]:
        nonlocal skipped

        def report(step: Step, fraction: float) -> None:
            earlier = sum(_SHARE[s] for s in _STEPS[: _STEPS.index(step)])
            job.progress(step, fraction, earlier + _SHARE[step] * fraction)

        run = _Run(store, store.meeting(meeting_id), ports, report, job.cancel, from_step)
        if from_step is not None:
            run.cache.expire(from_step)
        skipped = tuple(run.go())
        return {"skipped": [step.value for step in skipped]}

    return jobs.submit(work, meeting_id=meeting_id, admit=admit, settle=settle)

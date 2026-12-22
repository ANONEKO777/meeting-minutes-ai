"""Turn the two corpora into 16 kHz mono recordings with one reference format.

python prepare.py aishell4 | alimeeting | joined | cut

Writes `<work>/diar/meetings/<corpus>/<id>.wav` and `.json`:

- `aishell4`: channel 1 of the array.
- `ali-far`: channel 1 of the array.
- `ali-near`: every headset, levelled to the same speech loudness and added.
- `ali-gated`: as `ali-near`, with each headset silent outside its own speaker's turns, which is
  what separate rooms sound like.
- `ali-system`, `ali-system-gated`: the same without the first speaker, whose headset is the
  microphone track, kept as `ali-mic` and `ali-mic-gated`.
- `joined`: recordings over an hour. One six-person meeting played two and three times, so every
  voice has to be known again; three sessions of the same six people and of the same five people;
  and a four-person and a two-person headset mix after each other.
- `aishell4-cut`: 8 minutes of two meetings from each of the five rooms, for the voice models that
  are too slow to run on whole meetings. The first stretch where the most people say 10 s or more.
"""

from __future__ import annotations

import argparse
import subprocess
from collections.abc import Iterable
from pathlib import Path

import numpy as np
from common import (
    SAMPLE_RATE,
    WORK,
    Audio,
    Meeting,
    Said,
    load_meetings,
    read_textgrid,
    read_wav,
    write_wav,
)

SPEECH_RMS = 0.05


def to_mono(source: Path, target: Path) -> Audio:
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source)]
            + ["-af", "pan=mono|c0=c0", "-ar", "16000", "-c:a", "pcm_s16le", str(target)],
            check=True,
        )
    return read_wav(target)


def samples_of(said: list[Said], length: int) -> np.ndarray[tuple[int], np.dtype[np.bool_]]:
    mask = np.zeros(length, dtype=np.bool_)
    for item in said:
        mask[item.start * 16 : item.end * 16] = True
    return mask


def added(tracks: Iterable[Audio]) -> Audio:
    return np.asarray(sum(tracks), dtype=np.float32)


def save(corpus: str, name: str, audio: Audio, said: list[Said]) -> None:
    meeting = Meeting(name, corpus, len(audio) * 1000 // SAMPLE_RATE, tuple(said))
    write_wav(meeting.wav, audio)
    meeting.save()
    print(corpus, name, len(meeting.speakers), round(meeting.duration / 60000, 1), flush=True)


def aishell4(root: Path) -> None:
    for grid in sorted(root.rglob("*.TextGrid")):
        said = read_textgrid(grid)
        audio_path = next(p for p in root.rglob(f"{grid.stem}.*") if p.suffix in (".flac", ".wav"))
        meeting = Meeting(grid.stem, "aishell4", 0, ())
        audio = to_mono(audio_path, meeting.wav)
        save("aishell4", grid.stem, audio, said)


def alimeeting(root: Path) -> None:
    for grid in sorted((root / "Eval_Ali_far" / "textgrid_dir").glob("*.TextGrid")):
        name = grid.stem
        said = read_textgrid(grid)
        far = next((root / "Eval_Ali_far" / "audio_dir").glob(f"{name}_*.wav"))
        save("ali-far", name, to_mono(far, Meeting(name, "ali-far", 0, ()).wav), said)

        near: dict[str, Audio] = {}
        spoken: dict[str, list[Said]] = {}
        for headset in sorted((root / "Eval_Ali_near" / "audio_dir").glob(f"{name}_N_*.wav")):
            speaker = headset.stem.rsplit("_", 1)[1]
            own = read_textgrid(
                root / "Eval_Ali_near" / "textgrid_dir" / f"{headset.stem}.TextGrid"
            )
            spoken[speaker] = [Said(s.start, s.end, speaker, s.text) for s in own]
            audio = to_mono(headset, WORK / "diar" / "headsets" / f"{headset.stem}.wav")
            level = float(np.sqrt(np.mean(audio[samples_of(own, len(audio))] ** 2)))
            near[speaker] = audio * (SPEECH_RMS / level)
        length = max(map(len, near.values()))
        near = {k: np.pad(v, (0, length - len(v))) for k, v in near.items()}
        gated = {k: v * samples_of(spoken[k], length) for k, v in near.items()}
        me, *others = sorted(near)
        for suffix, tracks in (("", near), ("-gated", gated)):
            everyone = sorted((s for k in near for s in spoken[k]), key=lambda s: s.start)
            rest = [s for s in everyone if s.speaker != me]
            whole = "ali-near" if not suffix else "ali-gated"
            save(whole, name, added(tracks.values()), everyone)
            save(f"ali-mic{suffix}", name, tracks[me], spoken[me])
            system = added(tracks[k] for k in others)
            save(f"ali-system{suffix}", name, system, rest)


def joined() -> None:
    def join(name: str, meetings: list[Meeting]) -> None:
        said: list[Said] = []
        audio = [read_wav(m.wav) for m in meetings]
        offset = 0
        for meeting, samples in zip(meetings, audio, strict=True):
            said += [
                Said(s.start + offset, s.end + offset, s.speaker, s.text) for s in meeting.said
            ]
            offset += len(samples) // 16
        save("joined", name, np.concatenate(audio), said)

    rooms = {m.id: m for m in load_meetings("aishell4")}
    near = {m.id: m for m in load_meetings("ali-near")}
    join("room6-twice", [rooms["L_R003S01C02"]] * 2)
    join("room6-thrice", [rooms["L_R003S01C02"]] * 3)
    join("room6-sessions", [rooms[f"L_R003S0{i}C02"] for i in (1, 2, 3)])
    join("room5-sessions", [rooms[f"S_R003S0{i}C01"] for i in (1, 2, 3)])
    join("headset-4-then-2", [near["R8003_M8001"], near["R8009_M8018"]])


def cut(length: int = 480_000) -> None:
    def talkers(meeting: Meeting, start: int) -> int:
        spoken: dict[str, int] = {}
        for s in meeting.said:
            inside = min(s.end, start + length) - max(s.start, start)
            spoken[s.speaker] = spoken.get(s.speaker, 0) + max(0, inside)
        return sum(ms >= 10_000 for ms in spoken.values())

    rooms: dict[str, list[Meeting]] = {}
    for meeting in load_meetings("aishell4"):
        rooms.setdefault(meeting.id[:6], []).append(meeting)
    for meeting in (m for room in rooms.values() for m in room[:2]):
        starts = range(0, meeting.duration - length, 60_000)
        start = max(starts, key=lambda at: talkers(meeting, at))
        end = start + length
        said = [
            Said(max(s.start, start) - start, min(s.end, end) - start, s.speaker, s.text)
            for s in meeting.said
            if s.start < end and s.end > start
        ]
        audio = read_wav(meeting.wav)[start * 16 : end * 16]
        save("aishell4-cut", meeting.id, audio, said)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", choices=("aishell4", "alimeeting", "joined", "cut"))
    corpus = parser.parse_args().corpus
    if corpus in ("joined", "cut"):
        (joined if corpus == "joined" else cut)()
        return
    root = WORK / "data" / corpus
    if not (root / "DONE").exists():
        raise SystemExit(f"{root} is not complete yet")
    if corpus == "aishell4":
        aishell4(root)
    else:
        alimeeting(next(p.parent for p in root.rglob("Eval_Ali_far")))


if __name__ == "__main__":
    main()

"""Does it help to diarize only the computer's sound and take the microphone as one person?

python scripts/model_slot.py --need-gb 0.3 -- <python> tracks.py

`one track` diarizes everybody mixed together. `two tracks` diarizes the mix without the first
speaker, and gives that speaker the speech a VAD finds in their own headset. Both are scored
against everybody. In the plain corpora each headset also hears the people next to it. In the
`gated` ones it does not, as when everybody sits in their own room with headphones.
"""

from __future__ import annotations

from asr import speech
from common import Der, Turn, load_meetings, read_wav, score_der, turn_corrections
from infer import result_path
from report import nemotron

SETTINGS = {"min_total": 5000}


def main() -> None:
    for whole, suffix in (("ali-near", ""), ("ali-gated", "-gated")):
        totals: dict[str, Der] = {}
        work: dict[str, list[int]] = {}
        right: dict[str, int] = {}
        meetings = [
            m
            for m in load_meetings(whole)
            if result_path("nemotron", whole, m.id).exists()
            and result_path("nemotron", f"ali-system{suffix}", m.id).exists()
        ]
        system = {m.id: m for m in load_meetings(f"ali-system{suffix}")}
        mic = {m.id: m for m in load_meetings(f"ali-mic{suffix}")}
        for meeting in meetings:
            mine = [Turn(a, b, "me") for a, b in speech(read_wav(mic[meeting.id].wav))]
            ways = {
                "one track": nemotron(meeting, None, SETTINGS),
                "two tracks": [*mine, *nemotron(system[meeting.id], None, SETTINGS)],
            }
            for way, turns in ways.items():
                der, names = score_der(
                    meeting.turns, turns, meeting.duration, collar=0, overlap=True
                )
                totals[way] = totals.get(way, Der()) + der
                counts = turn_corrections(meeting.turns, turns, names, meeting.duration)
                work[way] = [a + b for a, b in zip(work.get(way, [0] * 4), counts, strict=True)]
                found = len({t.speaker for t in turns})
                right[way] = right.get(way, 0) + (found == len(meeting.speakers))
        hours = sum(m.duration for m in meetings) / 3_600_000
        for way, der in totals.items():
            parts = {k: round(v, 1) for k, v in der.percent().items()}
            lines, reassign, long, split = (round(n / hours) for n in work[way])
            print(
                f"{whole:9} {way:10} {parts} count right {right[way]}/{len(meetings)}, per hour "
                f"{lines} lines, {reassign} to reassign ({long} over 1 s), {split} to split",
                flush=True,
            )


if __name__ == "__main__":
    main()

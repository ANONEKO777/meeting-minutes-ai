"""Long meetings: one pass over everything against one pass for each part, linked by voice.

python scripts/model_slot.py --need-gb 0.3 -- <python> link.py EMBEDDING [THRESHOLD]

The parts are the sessions behind `joined/room6-sessions` and `joined/room5-sessions`. Each speaker
of a part gets one voice vector from up to 60 s of speech without overlap. A part's speakers are
then paired one to one with the speakers known so far. A pair under the threshold is a new speaker.
"""

# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import sys

import numpy as np
import sherpa_onnx
from clustering import embedding_path
from common import Audio, Turn, as_float, best_mapping, load_meetings, map_wav, score_der
from numpy.typing import NDArray
from report import nemotron

SETTINGS = {"min_total": 5000}
PARTS = {
    "room6-sessions": [f"L_R003S0{i}C02" for i in (1, 2, 3)],
    "room5-sessions": [f"S_R003S0{i}C01" for i in (1, 2, 3)],
}
Vector = NDArray[np.float32]


def alone(turns: list[Turn], speaker: str, limit: int = 60_000) -> list[tuple[int, int]]:
    """The longest stretches where only this speaker talks, up to `limit` in total."""
    others = [t for t in turns if t.speaker != speaker]
    found: list[tuple[int, int]] = []
    for turn in (t for t in turns if t.speaker == speaker):
        start = turn.start
        for other in others:
            if other.end <= start or other.start >= turn.end:
                continue
            found.append((start, other.start))
            start = max(start, other.end)
        found.append((start, turn.end))
    picked: list[tuple[int, int]] = []
    for start, end in sorted(found, key=lambda s: s[0] - s[1]):
        if end - start < 500 or limit <= 0:
            break
        picked.append((start, start + min(end - start, limit)))
        limit -= end - start
    return picked


def main() -> None:
    name = sys.argv[1]
    threshold = float(sys.argv[2]) if len(sys.argv) > 2 else 0.4
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(embedding_path(name)), num_threads=4)
    )

    def voice(pieces: list[Audio]) -> Vector:
        stream = extractor.create_stream()
        for piece in pieces:
            stream.accept_waveform(16000, piece)
        stream.input_finished()
        vector = np.array(extractor.compute(stream), dtype=np.float32)
        return np.asarray(vector / np.linalg.norm(vector), dtype=np.float32)

    sessions = {m.id: m for m in load_meetings("aishell4")}
    for whole in (m for m in load_meetings("joined") if m.id in PARTS):
        known: dict[str, Vector] = {}
        linked: list[Turn] = []
        offset = 0
        for part in (sessions[i] for i in PARTS[whole.id]):
            turns = nemotron(part, None, SETTINGS)
            audio = map_wav(part.wav)
            here: dict[str, Vector] = {}
            for speaker in sorted({t.speaker for t in turns}):
                pieces = [as_float(audio[a * 16 : b * 16]) for a, b in alone(turns, speaker)]
                if pieces:
                    here[speaker] = voice(pieces)
            alike = {(k, h): float(known[k] @ here[h]) for k in known for h in here}
            print(
                part.id, "similarity", sorted((round(v, 2) for v in alike.values()), reverse=True)
            )
            close = {pair: value for pair, value in alike.items() if value >= threshold}
            names = best_mapping(close, list(known), list(here))
            for speaker, vector in here.items():
                if speaker not in names:
                    names[speaker] = f"V{len(known)}"
                    known[names[speaker]] = vector
            linked += [
                Turn(t.start + offset, t.end + offset, names.get(t.speaker, "none")) for t in turns
            ]
            offset += len(audio) // 16
        for way, turns in (("one pass", nemotron(whole, None, SETTINGS)), ("linked parts", linked)):
            der, _ = score_der(whole.turns, turns, whole.duration, collar=0, overlap=True)
            parts = {k: round(v, 1) for k, v in der.percent().items()}
            print(whole.id, way, len({t.speaker for t in turns}), "speakers", parts, flush=True)


if __name__ == "__main__":
    main()

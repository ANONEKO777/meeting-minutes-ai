"""Compare the numpy port of Nemotron with the results sherpa-onnx's own tests expect.

python check_port.py AMI.wav AMI.rttm

The clip is `test_files/diar/ami_en2002d_2132` of NVIDIA/NeMo-Speech.cpp. The expected INT8 result
of the 30.4 s profile is in sherpa-onnx's `scripts/nemo/nemotron-3-diarization/test_diarization.py`:
42 turns, 4 speakers, DER 29.4307%. The speaker cache is checked first with the cases of
`nemotron-diarization-test.cc`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from common import Turn, map_wav, score_der
from nemotron import (
    CACHE,
    FIFO,
    SpeakerCache,
    open_session,
    select_frames,
    speaker_probabilities,
    turns_from,
)


def check_cache() -> None:
    probs = np.zeros((300, 8), dtype=np.float32)
    assert (select_frames(probs) == 300).all()
    probs[:, 0] = 0.9
    chosen = select_frames(probs)
    assert (chosen == 300).sum() == 8
    assert [int(chosen[i]) for i in (0, 219, 220, 255)] == [0, 219, 264, 299]

    probs[:] = 0
    probs[:15, 0] = probs[20, :2] = 0.9
    assert (select_frames(probs) == 20).sum() == 2
    probs[15, 0] = 0.9
    assert select_frames(probs)[15:18].tolist() == [15, 300, 20]

    cache = SpeakerCache()
    rows = CACHE + FIFO + 380
    embeds = np.zeros((rows, 512), dtype=np.float32)
    embeds[:, 0] = np.arange(rows)
    logits = np.full((rows * 8, 8), -12, dtype=np.float32)
    logits[:8, 0] = 12
    silence = np.full(512, -1, dtype=np.float32)
    cache.update(logits, embeds, silence)
    assert len(cache.context) == CACHE + FIFO
    assert [cache.context[i, 0] for i in (0, 1, CACHE, -1)] == [0, -1, 300, 339]
    logits[:] = -12
    cache.update(logits, embeds, silence)
    assert [cache.context[i, 0] for i in (0, CACHE)] == [0, 604]
    print("speaker cache: as in sherpa-onnx's tests")


def main() -> None:
    check_cache()
    audio = map_wav(Path(sys.argv[1]))
    reference: list[Turn] = []
    for line in Path(sys.argv[2]).read_text().splitlines():
        field = line.split()
        start = round(float(field[3]) * 1000)
        reference.append(Turn(start, start + round(float(field[4]) * 1000), field[7]))
    turns = turns_from(speaker_probabilities(audio, open_session()))
    duration = len(audio) // 16
    der, _ = score_der(reference, turns, duration, collar=0, overlap=True)
    print(
        f"{len(turns)} turns, {len({t.speaker for t in turns})} speakers, DER {100 * der.rate:.4f}%"
    )


if __name__ == "__main__":
    main()

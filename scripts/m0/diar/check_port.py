"""Compare the numpy port of Nemotron with the results sherpa-onnx's own tests expect.

python check_port.py AMI.wav AMI.rttm

The clip is `test_files/diar/ami_en2002d_2132` of NVIDIA/NeMo-Speech.cpp. The expected INT8 result
of the 30.4 s profile is in sherpa-onnx's `scripts/nemo/nemotron-3-diarization/test_diarization.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

from common import Turn, read_wav, score_der
from nemotron import open_session, speaker_probabilities, turns_from


def main() -> None:
    audio = read_wav(Path(sys.argv[1]))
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

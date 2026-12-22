"""Compare `clustering.py` with sherpa-onnx's own pipeline on the start of one meeting.

python check_clustering.py EMBEDDING CORPUS ID [SECONDS]
"""

# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import sys
import time

import sherpa_onnx
from clustering import SEGMENTATION, diarize, embed, embedding_path, segment
from common import Turn, load_meetings, read_wav, score_der


def main() -> None:
    name, corpus, wanted = sys.argv[1:4]
    seconds = int(sys.argv[4]) if len(sys.argv) > 4 else 600
    meeting = next(m for m in load_meetings(corpus) if m.id == wanted)
    audio = read_wav(meeting.wav)[: seconds * 16000]
    local = segment(audio)
    voices = embed(audio, local, name)
    for count, threshold in ((None, 0.6), (4, 0.5)):
        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(SEGMENTATION)
                ),
                num_threads=4,
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(embedding_path(name)), num_threads=4
            ),
            clustering=sherpa_onnx.FastClusteringConfig(
                num_clusters=count or -1, threshold=threshold
            ),
        )
        official = sherpa_onnx.OfflineSpeakerDiarization(config)
        started = time.perf_counter()
        result = official.process(audio)
        took = time.perf_counter() - started
        theirs = [
            Turn(round(s.start * 1000), round(s.end * 1000), str(s.speaker))
            for s in result.sort_by_start_time()
        ]
        ours = diarize(local, voices, threshold=threshold, speaker_count=count)
        der, _ = score_der(theirs, ours, seconds * 1000, collar=0, overlap=True)
        print(
            f"count {count} threshold {threshold}: official {result.num_speakers} speakers "
            f"{len(theirs)} turns in {took:.1f} s, port {len({t.speaker for t in ours})} speakers "
            f"{len(ours)} turns, difference {100 * der.rate:.2f}% of speaker time",
            flush=True,
        )


if __name__ == "__main__":
    main()

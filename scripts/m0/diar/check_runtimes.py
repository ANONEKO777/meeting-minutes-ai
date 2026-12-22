"""Do sherpa-onnx's onnxruntime and the onnxruntime package work in one process?

python check_runtimes.py sherpa|onnxruntime WAV MODELS   # which one is imported first

Prints which onnxruntime.dll each one uses and whether both give a result.
"""

# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import importlib
import os
import sys
import wave
from pathlib import Path

import numpy as np


def main() -> None:
    order = ("sherpa_onnx", "onnxruntime")
    first, wav, models = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    if first == "onnxruntime":
        order = order[::-1]
    modules = {name: importlib.import_module(name) for name in order}
    sherpa, ort = modules["sherpa_onnx"], modules["onnxruntime"]

    with wave.open(wav, "rb") as source:
        audio = np.frombuffer(source.readframes(source.getnframes()), "<i2") / np.float32(32768)

    def by_sherpa() -> int:
        config = sherpa.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(models / "seg/sherpa-onnx-pyannote-segmentation-3-0/model.onnx")
                )
            ),
            embedding=sherpa.SpeakerEmbeddingExtractorConfig(
                model=str(models / "emb/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")
            ),
            clustering=sherpa.FastClusteringConfig(num_clusters=4),
        )
        return int(sherpa.OfflineSpeakerDiarization(config).process(audio).num_speakers)

    def by_onnxruntime() -> int:
        model = next((models / "nemotron").rglob("*.onnx"))
        session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        window = np.zeros((1, 159 * 160 + 512), np.float32)
        window[0] = audio[: window.shape[1]]
        feed = {
            "frontend/preemphasized": window,
            "chunk_mel_length": np.array(159),
            "context_embeds": np.zeros((1, 0, 512), np.float32),
            "context_length": np.array(0),
        }
        return int(np.isfinite(session.run(None, feed)[0]).all())

    print("first:", order[0], "| onnxruntime package", ort.__version__)
    for _ in range(2):
        print("sherpa speakers", by_sherpa(), "| onnxruntime finite", by_onnxruntime())
    if os.name == "nt":
        import psutil

        for item in psutil.Process().memory_maps():
            if "onnx" in item.path.lower() and item.path.lower().endswith((".dll", ".pyd")):
                print("loaded", item.path)


if __name__ == "__main__":
    main()

"""Download the compared models, each into an empty folder of its own, and check size and hash.

    python scripts/m0/minutes/fetch.py <folder> [name ...]

The revision, size and hash are pinned here. They come from the Hugging Face API.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Weights:
    repository: str
    revision: str
    file: str
    size: int
    sha256: str

    @property
    def url(self) -> str:
        return f"https://huggingface.co/{self.repository}/resolve/{self.revision}/{self.file}"


CANDIDATES: dict[str, Weights] = {
    "gemma-4-12b": Weights(
        "google/gemma-4-12B-it-qat-q4_0-gguf",
        "29d097773436b69ff9feafd636ab4cf873786537",
        "gemma-4-12b-it-qat-q4_0.gguf",
        6975879296,
        "93567e57a8fe10b23569b9d9ec38cd005deedf71e29477c421a4b83f418a538b",
    ),
    "minicpm5-15b-a2.5b": Weights(
        "openbmb/MiniCPM5-15B-A2.5B-GGUF",
        "b88a7997e986940c7c55bb6f584ff73d2322ae66",
        "MiniCPM5-15B-A2.5B-Q4_K_M.gguf",
        9115883936,
        "658e7b698a9ad0a7bd061b9a676a48c5c6acc0cf8bb98e327d6b3c8b306cf523",
    ),
    "qwen3.5-9b": Weights(
        "unsloth/Qwen3.5-9B-GGUF",
        "3885219b6810b007914f3a7950a8d1b469d598a5",
        "Qwen3.5-9B-Q4_K_M.gguf",
        5680522464,
        "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
    ),
    "qwen3.8-27b": Weights(
        "unsloth/Qwen3.8-27B-GGUF",
        "4af51b3542f775b0a8e4b310bfb3f17e01c306c9",
        "Qwen3.8-27B-UD-Q4_K_S.gguf",
        15358213024,
        "75bc9c8adba2842e72f0ab5201aaa07133c5010b566305c09187fcbdcd364017",
    ),
}


def fetch(folder: Path, weights: Weights) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / weights.file
    if not path.exists() or path.stat().st_size != weights.size:
        subprocess.run(
            ["curl", "-sSfL", "--retry", "5", "-C", "-", "-o", str(path), weights.url], check=True
        )
    with path.open("rb") as source:
        found = hashlib.file_digest(source, "sha256").hexdigest()
    if (path.stat().st_size, found) != (weights.size, weights.sha256):
        raise SystemExit(f"{path} is not the pinned file")
    print(f"{path} is right", flush=True)


if __name__ == "__main__":
    for name in sys.argv[2:] or CANDIDATES:
        fetch(Path(sys.argv[1]) / name, CANDIDATES[name])

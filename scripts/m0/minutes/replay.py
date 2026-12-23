"""A model whose answers are kept, so that a run of the minutes can be repeated for free."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypedDict

from backend.llm.client import LlamaClient, Message, ReplyError
from backend.llm.server import LlamaServer, LlamaSetup

SHARED = Path("D:/WebProject/meeting-minutes-ai/.work/shared")
EXE = SHARED / "runtimes/llama.cpp-b12068-win-cuda12.4/llama-server.exe"
MODELS = {
    "9b": SHARED / "models/qwen3.5-9b-q4_k_m/Qwen3.5-9B-Q4_K_M.gguf",
    "27b": SHARED / "models/qwen3.8-27b-ud-q4_k_s/Qwen3.8-27B-UD-Q4_K_S.gguf",
}


SAMPLED_AT = 0.4


class Kept(TypedDict):
    key: str
    reply: str
    refused: str | None
    seconds: float


class NotKept(Exception):
    """The answer is not on file, and there is no model or no time left to ask."""


class Replay:
    """Asks `client` only what is not in `file`. With a `seed` the first answers are sampled too."""

    def __init__(
        self, file: Path, client: LlamaClient | None, stop_at: float, seed: int | None = None
    ) -> None:
        self._file, self._client, self._stop_at, self._seed = file, client, stop_at, seed
        self._kept: dict[str, Kept] = {}
        self.asked = 0
        self.seconds = 0.0
        """How long the model took for all answers of this replay, kept ones too."""
        if file.exists():
            for line in file.read_text("utf-8").splitlines():
                row: Kept = json.loads(line)
                self._kept[row["key"]] = row

    def sampled(self, seed: int) -> Replay:
        return Replay(self._file, self._client, self._stop_at, seed)

    def __call__(
        self,
        messages: Sequence[Message],
        *,
        schema: Mapping[str, Any],
        max_tokens: int,
        temperature: float,
    ) -> str:
        asked = [list(messages), schema, max_tokens, temperature, self._seed]
        key = hashlib.sha256(json.dumps(asked, ensure_ascii=False).encode()).hexdigest()[:24]
        if (row := self._kept.get(key)) is None:
            if self._client is None or time.monotonic() > self._stop_at:
                raise NotKept
            self._client.options = {}
            if self._seed is not None:
                self._client.options = {"seed": self._seed, "temperature": SAMPLED_AT}
            began = time.monotonic()
            refused = None
            reply = ""
            try:
                reply = self._client(
                    messages, schema=schema, max_tokens=max_tokens, temperature=temperature
                )
            except ReplyError as exc:
                refused = str(exc)
            spent = round(time.monotonic() - began, 3)
            row = Kept(key=key, reply=reply, refused=refused, seconds=spent)
            self._kept[key] = row
            self.asked += 1
            with self._file.open("a", encoding="utf-8") as sink:
                sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.seconds += row["seconds"]
        if row["refused"] is not None:
            raise ReplyError(row["refused"])
        return row["reply"]


@contextmanager
def model(name: str, folder: Path, *, live: bool, budget_s: float = 780) -> Generator[Replay]:
    """The answers of a model, from the file alone unless `live`."""
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{name}.jsonl"
    if not live:
        yield Replay(file, None, 0)
        return
    setup = LlamaSetup(EXE, MODELS[name], folder / f"{name}.log")
    with LlamaServer(setup, threading.Event()) as server:
        yield Replay(file, server.client(), time.monotonic() + budget_s)

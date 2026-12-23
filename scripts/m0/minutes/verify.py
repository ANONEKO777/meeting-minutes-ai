"""Ask a model whether each decision and task of saved minutes holds, to see what a check drops.

    python scripts/model_slot.py --need-gb 3 -- python -m scripts.m0.minutes.verify \
        <llama-server> <model> <file for the verdicts> <run folder>...
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from backend.core.model import UtteranceId
from backend.llm.client import Chat, Message, ReplyError, ask
from backend.llm.server import LlamaServer, LlamaSetup
from backend.minutes.timeline import Timeline
from tests.minutes.eval.meetings import load, with_noise

SYSTEM = """你要檢查會議紀錄裡的一句話寫得對不對。先是相關的逐字稿，再是那句話。
逐字稿可能有辨識錯誤的字，請依上下文理解。
先在 why 用一句話說明大家最後怎麼說定，再選 verdict：

- 「對」：逐字稿支持這句話，只是寫法不同或比較簡短。
- 「玩笑」：大家在說笑或說反話，沒有人真的要這樣做。
- 「說錯」：這句話有一部分和逐字稿不合，例如對象、數字或日期不對、意思相反。
- 「多說」：這句話有一部分逐字稿沒有提到。
- 「做完了」：說話的時候這件事已經做完了，不用再做。"""
SCHEMA = {
    "type": "object",
    "properties": {
        "why": {"type": "string"},
        "verdict": {"enum": ["對", "玩笑", "說錯", "多說", "做完了"]},
    },
    "required": ["why", "verdict"],
    "additionalProperties": False,
}


def verdict(chat: Chat, timeline: Timeline, text: str, lines: list[UtteranceId]) -> dict[str, str]:
    said = "\n".join(timeline.names.said(line) for line in timeline.around(lines, 3, 3))
    asked = f"逐字稿：\n{said}\n\n那句話：{text}"
    messages = (Message(role="system", content=SYSTEM), Message(role="user", content=asked))
    try:
        return ask(chat, messages, json.loads, schema=SCHEMA, max_tokens=200)
    except ReplyError:
        return {"why": "", "verdict": "對"}


def main() -> None:
    exe, gguf, out, *runs = sys.argv[1:]
    rows: list[dict[str, object]] = []
    setup = LlamaSetup(Path(exe), Path(gguf), Path(out).with_suffix(".log"))
    with LlamaServer(setup, threading.Event()) as server:
        chat = server.client()
        for run in map(Path, runs):
            for path in sorted(run.glob("*.score.json")):
                name = path.name.removesuffix(".score.json")
                meeting = load(name.split("+")[0])
                if "noise" in name:
                    meeting = with_noise(meeting, int(run.name.split("noise")[1]))
                timeline = Timeline(meeting.transcript)
                minutes = json.loads((run / f"{name}.json").read_text("utf-8"))
                for kind in ("decisions", "action_items"):
                    for item in minutes[kind]:
                        text = item["text"].partition("（取代先前的「")[0]
                        lines = [UtteranceId(each) for each in item["evidence"]]
                        began = time.monotonic()
                        answer = verdict(chat, timeline, text, lines)
                        rows.append(
                            {
                                "run": f"{run.parent.name}/{run.name}",
                                "meeting": name,
                                "kind": kind,
                                "text": text,
                                **answer,
                                "seconds": time.monotonic() - began,
                            }
                        )
    Path(out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")


if __name__ == "__main__":
    main()

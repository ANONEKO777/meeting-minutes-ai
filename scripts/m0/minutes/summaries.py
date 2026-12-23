"""Write the summary of saved minutes in several ways, to compare them on the same items.

    python scripts/model_slot.py --need-gb 2 -- python -m scripts.m0.minutes.summaries \
        <llama-server> <model> <folder for the results> <run folder>...

free    the model writes from the list of items, as at 56cce86
cited   it names the items behind each sentence, and a sentence with a figure or a denial that
        those items lack is dropped
judged  as cited, and a second question for each sentence asks whether the items say all of it
picked  the model only chooses items, and the program puts their texts together
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.llm.client import Chat, Message, ReplyError, ask
from backend.llm.server import LlamaServer, LlamaSetup
from backend.minutes.compose import summarize
from backend.minutes.figures import unsaid
from backend.minutes.wording import pairs, tidy

REPLACED = re.compile(r"（取代先前的「.*」）$")
DENIAL = re.compile(r"不(?!過|同|錯|斷)|沒|無|未(?!來)|別(?!人|的|家)")

CITED = """你是會議紀錄員，使用台灣的繁體中文和台灣用語。
下面是整理好的會議紀錄，每一項前面有編號。寫 3 到 5 句的會議摘要，
讓沒參加的人知道談了什麼、決定了什麼、還有什麼沒解決。
每一句先在 from 列出它根據的編號，再寫 text。text 只能寫那幾項裡有的事，不能加上原因、影響或評論。
「還沒有結論」的事不能寫成已經決定。人名、數字和日期照抄，不能推算。"""

JUDGE = """你要檢查會議摘要裡的一句話。下面先是紀錄，再是那句話。
如果那句話說的每一件事紀錄裡都有，而且意思一樣，ok 就是 true。
只要有一件事紀錄沒寫、寫反了，或把沒決定的事說成決定了，ok 就是 false。先在 why 說明，再寫 ok。"""

PICK = """下面是一場會議的決議和還沒有結論的事，每一項前面有編號。
選出沒參加的人最需要知道的項目，最多 6 個，把編號寫在 chosen，最重要的先寫。
優先選影響大的：日期、金額、方向、做或不做。細節和例行的事不用選。"""


def schema(**fields: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def load(path: Path) -> tuple[list[str], list[str], list[str]]:
    minutes = json.loads(path.read_text("utf-8"))
    titles = [c["title"] for c in minutes["chapters"] if "沒有整理成功" not in c["title"]]
    decisions = [REPLACED.sub("", item["text"]) for item in minutes["decisions"]]
    return titles, decisions, [item["text"] for item in minutes["open_questions"]]


def free(chat: Chat, titles: list[str], decisions: list[str], questions: list[str]) -> str:
    record = [
        "談到的主題：",
        *(f"- {t}" for t in titles),
        "",
        "決議：",
        *(f"- {d}" for d in decisions),
    ]
    record += ["", "還沒有結論：", *(f"- {q}" for q in questions)]
    return summarize(chat, "\n".join(record)) or ""


def cited(
    chat: Chat, titles: list[str], decisions: list[str], questions: list[str]
) -> list[tuple[str, list[str]]]:
    items = [f"談到：{t}" for t in titles] + [f"決議：{d}" for d in decisions]
    items += [f"還沒有結論：{q}" for q in questions]
    record = "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))
    number = {"type": "integer", "minimum": 1, "maximum": len(items)}
    sentence = schema(
        **{"from": {"type": "array", "items": number, "minItems": 1, "maxItems": 12}},
        text={"type": "string"},
    )
    wanted = schema(sentences={"type": "array", "items": sentence, "minItems": 1, "maxItems": 5})

    def parse(reply: str) -> list[tuple[str, list[str]]]:
        kept: list[tuple[str, list[str]]] = []
        for row in json.loads(reply)["sentences"]:
            sources: list[str] = [items[n - 1] for n in dict.fromkeys(row["from"])]
            text, said = tidy(row["text"], record), "\n".join(sources)
            false_denial = DENIAL.search(text) and not DENIAL.search(said)
            if text and not unsaid(text, said) and pairs(text) & pairs(said) and not false_denial:
                kept.append((text, sources))
        if not kept:
            raise ReplyError("每一句都要根據 from 的項目")
        return kept

    messages = (Message(role="system", content=CITED), Message(role="user", content=record))
    try:
        return ask(chat, messages, parse, schema=wanted, max_tokens=900)
    except ReplyError:
        return []


def holds(chat: Chat, text: str, sources: list[str]) -> bool:
    asked = "紀錄：\n" + "\n".join(sources) + f"\n\n那句話：{text}"
    messages = (Message(role="system", content=JUDGE), Message(role="user", content=asked))
    form = schema(why={"type": "string"}, ok={"type": "boolean"})
    try:
        return ask(chat, messages, lambda r: bool(json.loads(r)["ok"]), schema=form, max_tokens=300)
    except ReplyError:
        return False


def picked(chat: Chat, titles: list[str], decisions: list[str], questions: list[str]) -> str:
    items = [f"決議：{d}" for d in decisions] + [f"還沒有結論：{q}" for q in questions]
    chosen = set(range(len(items)))
    if len(items) > 6:
        number = {"type": "integer", "minimum": 1, "maximum": len(items)}
        form = schema(chosen={"type": "array", "items": number, "minItems": 1, "maxItems": 6})
        listed = "\n".join(f"{n}. {item}" for n, item in enumerate(items, 1))
        messages = (Message(role="system", content=PICK), Message(role="user", content=listed))
        chosen = ask(
            chat,
            messages,
            lambda reply: {n - 1 for n in json.loads(reply)["chosen"]},
            schema=form,
            max_tokens=100,
        )

    def join(texts: list[str]) -> str:
        return "；".join(text.rstrip("。；，") for text in texts)

    settled = [d for n, d in enumerate(decisions) if n in chosen]
    asked = [q for n, q in enumerate(questions) if n + len(decisions) in chosen]
    text = f"這場會議談了{'、'.join(titles[:6])}{'等主題' if len(titles) > 6 else ''}。"
    text += f"決議：{join(settled)}。" if settled else ""
    return text + (f"還沒有結論：{join(asked)}。" if asked else "")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    exe, gguf, out, *runs = sys.argv[1:]
    setup = LlamaSetup(Path(exe), Path(gguf), Path(out) / "llama-server.log")
    with LlamaServer(setup, threading.Event()) as server:
        chat = server.client()
        for run in map(Path, runs):
            for path in sorted(
                p for p in run.glob("*.json") if (run / f"{p.stem}.score.json").exists()
            ):
                items = load(path)
                sentences = cited(chat, *items)
                began = time.monotonic()
                kept = [s for s in sentences if holds(chat, *s)]
                ways: dict[str, Callable[[], str]] = {
                    "free": lambda i=items: free(chat, *i),
                    "cited": lambda s=sentences: "".join(text for text, _ in s),
                    "judged": lambda k=kept: "".join(text for text, _ in k),
                    "picked": lambda i=items: picked(chat, *i),
                }
                print(f"== {run.name} {path.stem} judged in {time.monotonic() - began:.1f} s")
                for way, write in ways.items():
                    text = write()
                    folder = Path(out) / way / run.name
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / path.name).write_text(
                        json.dumps({"summary": text}, ensure_ascii=False), "utf-8"
                    )
                    print(f"{way:7} {text}")


if __name__ == "__main__":
    main()

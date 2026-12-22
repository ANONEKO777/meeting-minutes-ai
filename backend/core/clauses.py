from __future__ import annotations

import re

_CLAUSE = re.compile(r".+?(?:[。！？；，!?;]+[」』”\"')）]*|[,.](?=\s)|$)", re.DOTALL)
_SENTENCE_END = re.compile(r"[。！？!?.…][」』”\"')）]*$")


def split(text: str) -> list[str]:
    """`text` cut after its punctuation. Nothing is lost: joined again they are `text`."""
    return _CLAUSE.findall(text)


def ends_sentence(text: str) -> bool:
    return _SENTENCE_END.search(text) is not None

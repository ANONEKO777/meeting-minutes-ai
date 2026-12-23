"""Make the term lists from the reference, and count how many of the terms a run got.

    <scratch venv with jieba> scripts/m0/asr/terms.py      # writes terms_candidates.json

It lists what jieba tags as a person, place, organisation or other proper noun, plus
every Latin word, from the reference alone and before any run is read, so the list cannot favour
an engine. A person then strikes out what is no name; the result is `terms.json`, a list of terms
for each window id.
"""

from __future__ import annotations

import importlib
import random
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from common import OUT, TERMS, Heard, load_windows, read_json, write_json
from normal import normal

_NAME_TAGS = {"nr", "nrt", "nrfg", "ns", "nt", "nz", "eng"}


def candidates() -> None:
    posseg: Any = importlib.import_module("jieba.posseg")
    found: dict[str, dict[str, int]] = {}
    for window in load_windows():
        counts: Counter[str] = Counter()
        for said in window.said:
            for word in posseg.cut(said.text):
                latin = re.fullmatch(r"[A-Za-z][A-Za-z0-9]+", word.word)
                if (word.flag in _NAME_TAGS and len(word.word) > 1) or latin:
                    counts[word.word] += 1
        found[window.id] = dict(counts.most_common())
    write_json(OUT / "terms_candidates.json", found)


@dataclass(frozen=True, slots=True)
class Hits:
    """How often each term was said, and how often a run wrote it, for each window."""

    said: dict[str, int]
    got: dict[str, int]
    extra: int


def hits(heard: dict[str, list[Heard]], inputs: set[str], corpora: Sequence[str]) -> Hits:
    """Hits are capped per input at how often the term was said, the rest are `extra`."""
    lists: dict[str, list[str]] = read_json(TERMS)
    result = Hits({}, {}, 0)
    extra = 0
    for window in load_windows(corpora):
        reference = "\n".join(normal(s.text) for s in window.said)
        for kind in window.kinds:
            key = f"{window.id}.{kind}"
            if key not in inputs:
                continue
            text = normal("".join(h.text for h in heard[key]))
            for term in {normal(t) for t in lists[window.id]}:
                there, here = reference.count(term), text.count(term)
                result.said[f"{key}/{term}"] = there
                result.got[f"{key}/{term}"] = min(there, here)
                extra += max(here - there, 0)
    return replace(result, extra=extra)


def gain(one: Hits, two: Hits) -> tuple[float, float, float]:
    """The share of said terms `one` got minus the share `two` got, resampling terms."""
    keys = sorted(one.said)
    rng = random.Random(1)
    draws: list[float] = []
    for _ in range(4000):
        pick = rng.choices(keys, k=len(keys))
        gained = sum(one.got[k] - two.got[k] for k in pick)
        draws.append(gained / max(sum(one.said[k] for k in pick), 1))
    draws.sort()
    middle = sum(one.got[k] - two.got[k] for k in keys) / sum(one.said.values())
    return middle, draws[100], draws[3900]


if __name__ == "__main__":
    candidates()

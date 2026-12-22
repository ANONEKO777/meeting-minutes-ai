"""Make the term lists from the reference, and count how many of the terms a run got.

    <scratch venv with jieba> scripts/m0/asr/terms.py candidates      # writes terms_candidates.json
    uv run python scripts/m0/asr/terms.py score qwen qwen+own qwen+other

`candidates` lists what jieba tags as a person, place, organisation or other proper noun, plus
every Latin word, from the reference alone and before any run is read, so the list cannot favour
an engine. A person then strikes out what is no name; the result is `terms.json`, a list of terms
for each window id.
"""

from __future__ import annotations

import importlib
import random
import re
import sys
from collections import Counter
from typing import Any

from common import OUT, TERMS, load_heard, load_windows, read_json, write_json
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


def score(names: list[str]) -> None:
    """Hits are capped per window at how often the term was said; the rest are `extra`."""
    lists: dict[str, list[str]] = read_json(TERMS)
    windows = [w for w in load_windows() if lists.get(w.id)]
    print("| input | run | said | got | extra | against the first run, 95% over terms |")
    print("| --- | --- | --- | --- | --- | --- |")
    for corpus_kind in sorted({f"{w.corpus}.{k}" for w in windows for k in w.kinds}):
        corpus, kind = corpus_kind.split(".")
        first: dict[str, int] = {}
        for name in names:
            heard = load_heard(name)
            said = got = extra = 0
            hits: dict[str, int] = {}
            shares: dict[str, int] = {}
            for window in windows:
                key = f"{window.id}.{kind}"
                if window.corpus != corpus or key not in heard:
                    continue
                reference = "\n".join(normal(s.text) for s in window.said)
                text = normal("".join(h.text for h in heard[key]))
                for term in {normal(t) for t in lists[window.id]}:
                    there, here = reference.count(term), text.count(term)
                    said, got = said + there, got + min(there, here)
                    extra += max(here - there, 0)
                    hits[f"{window.id}/{term}"] = min(there, here)
                    shares[f"{window.id}/{term}"] = there
            if not said:
                continue
            first = first or hits
            print(
                f"| {corpus_kind} | {name} | {said} | {got / said:.1%} | {extra} | "
                f"{_interval(hits, first, shares)} |"
            )


def _interval(one: dict[str, int], two: dict[str, int], said: dict[str, int]) -> str:
    keys = sorted(said)
    rng = random.Random(1)
    draws: list[float] = []
    for _ in range(4000):
        pick = rng.choices(keys, k=len(keys))
        draws.append(sum(one[k] - two[k] for k in pick) / max(sum(said[k] for k in pick), 1))
    draws.sort()
    middle = sum(one[k] - two[k] for k in keys) / sum(said.values())
    return f"{middle:+.1%} [{draws[100]:+.1%}, {draws[3900]:+.1%}]"


if __name__ == "__main__":
    if sys.argv[1] == "candidates":
        candidates()
    else:
        score(sys.argv[2:])

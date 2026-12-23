"""One line for each model and kind of run, from the scores that score.sh left.

    python scripts/m0/minutes/compare.py <runs folder> [--dev]

Runs whose label differs only in the number at its end are added up. `extra` counts repeated items,
traps and inventions.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

EXTRA = ("repeated", "trapped", "invented")


def cell(rows: list[dict[str, Any]], part: str) -> str:
    found = sum(len(row[part]["found"]) for row in rows)
    expected = sum(row[part]["expected"] for row in rows)
    extra = sum(len(row[part][kind]) for row in rows for kind in EXTRA)
    precise = found / (found + extra) if found else 0.0
    recall = found / expected
    f1 = 2 * precise * recall / (precise + recall) if found else 0.0
    return f"{found:>3}/{expected:<3} +{extra:<3} F1 {f1:.2f}"


def details(rows: list[dict[str, Any]], *kinds: str) -> str:
    return "+".join(str(sum(len(r["action_items"][k]) for r in rows)) for k in kinds)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore
    of = "dev-" if "--dev" in sys.argv else "test-"
    groups: dict[tuple[str, str], list[Path]] = defaultdict(list)
    for folder in sorted(Path(sys.argv[1]).glob("*/*/")):
        groups[folder.parent.name, re.sub(r"\d+$", "", folder.name)].append(folder)
    print("model              run         n | decisions          | tasks              | wrong,no "
          "owner | wrong,no due | open  | min/h | card MiB")  # fmt: skip
    for (model, kind), folders in groups.items():
        rows = [
            json.loads(path.read_text("utf-8"))
            for folder in folders
            for path in sorted(folder.glob(f"{of}*.score.json"))
        ]
        if not rows:
            continue
        asked = [row["open_questions"] for row in rows]
        speed = sum(row["seconds"] for row in rows) / sum(row["minutes"] for row in rows)
        cards = [
            json.loads(path.read_text("utf-8"))["card_mib"]
            for folder in folders
            if (path := folder / "memory.json").exists()
        ]
        print(
            f"{model:<18} {kind:<10} {len(rows):>2} | {cell(rows, 'decisions')} | "
            f"{cell(rows, 'action_items')} | {details(rows, 'wrong_owner', 'no_owner'):>14} | "
            f"{details(rows, 'wrong_due', 'no_due'):>12} | "
            f"{sum(len(q['found']) for q in asked)}/{sum(q['expected'] for q in asked):<3} | "
            f"{speed:5.1f} | {max(cards, default=0)}"
        )


if __name__ == "__main__":
    main()

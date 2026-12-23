"""Write the measured tables of `docs/m0/asr.md` from the runs that exist.

    uv run python scripts/m0/asr/report.py

Each table replaces what stands between its two marks, so the text around it stays. Two runs are
only ever compared over the inputs both have.
"""

from __future__ import annotations

import re
import statistics
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from common import RUNS, Heard, load_heard, load_windows, read_json
from score import paired, rate, score, total
from speed import SPEED
from terms import gain, hits
from timing import Tally, add, spread_of

DOC = Path(__file__).resolve().parents[3] / "docs" / "m0" / "asr.md"
BASE = "qwen"
FEWEST = 5
"""Resampling fewer meetings than this gives an interval that looks sure and is not."""
KINDS = {
    "alimeeting.far": "AliMeeting 遠場",
    "alimeeting.mix": "AliMeeting 頭戴混音",
    "aishell4.far": "AISHELL-4 遠場",
    "synthetic.tts": "合成語音",
}
PLANNED = {
    "alimeeting": ("whisper", "qwen", "tea", "qwen-align", "qwen-pause", "whisper-pause"),
    "aishell4": ("whisper", "qwen", "tea"),
    "synthetic": ("whisper-served", "qwen", "tea"),
}
APP_RUNS = ("app-whisper", "app-q8", "app-q4i", "app-q8-raised")
"""What `app.py` ran, the first of which the others are compared to."""
TERM_RUNS = ("+own", "+own-tw", "+other")

Runs = dict[str, dict[str, list[Heard]]]
Table = list[str]


def points(values: tuple[float, float, float]) -> str:
    middle, low, high = (100 * v for v in values)
    return f"{middle:+.1f} [{low:+.1f}, {high:+.1f}]"


def head(*names: str) -> Table:
    return [f"| {' | '.join(names)} |", "|" + " --- |" * len(names)]


def row(*cells: object) -> str:
    return f"| {' | '.join(str(c) for c in cells)} |"


def runaway(items: Sequence[Heard]) -> int:
    """Pieces whose text repeats itself: over ten characters a second, twice as fast as speech."""
    return sum(
        len(item.text) > 40 and len(item.text) * 100 > item.end_ms - item.start_ms for item in items
    )


def status(runs: Runs) -> Table:
    table = head("資料", "設定", "完成的輸入", "全部輸入")
    for corpus, configs in PLANNED.items():
        count = sum(len(w.kinds) for w in load_windows([corpus]))
        for config in configs:
            done = len(runs.get(f"{corpus}-{config}", {}))
            table.append(row(corpus, config, done, count))
    return table


def rates(runs: Runs) -> Table:
    table = head(
        "輸入",
        "設定",
        "會議數",
        "字數",
        "CER",
        "替換",
        "漏字",
        "多字",
        "單人說話",
        "重疊",
        "去語助詞",
        "失控的段",
    )
    for corpus, configs in PLANNED.items():
        for config in configs:
            heard = runs.get(f"{corpus}-{config}")
            if not heard:
                continue
            scored = score(heard, set(heard), [corpus])
            for key, blocks in scored.items():
                if key.endswith("-fillers"):
                    continue
                n = total(blocks, "all")
                shares = [f"{v / n.chars:.1%}" for v in (n.replaced, n.left_out, n.added)]
                table.append(
                    row(
                        KINDS[key],
                        config,
                        len({b.window for b in blocks}),
                        n.chars,
                        f"{n.errors / n.chars:.1%}",
                        *shares,
                        f"{rate(blocks, 'single'):.1%}",
                        f"{rate(blocks, 'overlap'):.1%}" if total(blocks, "overlap").chars else "",
                        f"{rate(scored[f'{key}-fillers'], 'all'):.1%}",
                        runaway([h for k in heard if k.endswith(key[-4:]) for h in heard[k]]),
                    )
                )
    return table


def differences(runs: Runs) -> Table:
    table = head(
        "輸入",
        "比較",
        "共同會議數",
        "兩者 CER",
        "全部，差距 [以分鐘重抽]",
        "全部 [以會議重抽]",
        "單人說話",
        "重疊",
    )
    for corpus, configs in PLANNED.items():
        base = runs.get(f"{corpus}-{BASE}")
        for config in configs:
            heard = runs.get(f"{corpus}-{config}")
            if config == BASE or not heard or not base:
                continue
            shared = set(heard) & set(base)
            ours, theirs = score(heard, shared, [corpus]), score(base, shared, [corpus])
            for key, blocks in ours.items():
                if key.endswith("-fillers"):
                    continue
                other = theirs[key]
                meetings = len({b.window for b in blocks})
                table.append(
                    row(
                        KINDS[key],
                        f"{config} 減 {BASE}",
                        meetings,
                        f"{rate(blocks, 'all'):.1%} / {rate(other, 'all'):.1%}",
                        points(paired(blocks, other, "all", by_meeting=False)),
                        points(paired(blocks, other, "all", by_meeting=True))
                        if meetings >= FEWEST
                        else "會議太少",
                        points(paired(blocks, other, "single", by_meeting=False)),
                        points(paired(blocks, other, "overlap", by_meeting=False))
                        if total(blocks, "overlap").chars
                        else "",
                    )
                )
    return table


def times(runs: Runs) -> Table:
    table = head(
        "輸入",
        "設定",
        "會議數",
        "段數",
        "段長 秒 p50 / p90",
        "一段含兩人以上",
        "換人點到最近段首 秒 p50 / p90",
        "第一個字的誤差 秒 p50 / p90",
        "整段標一人，標錯的字",
        "逐字按時間標，標錯的字",
    )
    for corpus, configs in PLANNED.items():
        shared = [set(runs[f"{corpus}-{c}"]) for c in configs if runs.get(f"{corpus}-{c}")]
        if corpus == "synthetic" or not shared:
            continue
        inputs = set[str].intersection(*shared)
        for kind in ("far", "mix"):
            for config in configs:
                heard = runs.get(f"{corpus}-{config}")
                windows = [w for w in load_windows([corpus]) if f"{w.id}.{kind}" in inputs]
                if not heard or not windows:
                    continue
                tally = Tally()
                for window in windows:
                    add(tally, window, heard[f"{window.id}.{kind}"])
                table.append(
                    row(
                        KINDS[f"{corpus}.{kind}"],
                        config,
                        len(windows),
                        len(tally.segment_ms),
                        spread_of(tally.segment_ms),
                        f"{tally.crossing / len(tally.segment_ms):.0%}",
                        spread_of(tally.edge_ms),
                        spread_of([abs(v) for v in tally.onset_ms]),
                        f"{tally.wrong_by_segment / tally.chars:.1%}",
                        f"{tally.wrong_by_char / tally.chars:.1%}",
                    )
                )
    return table


def whole_text(
    heard: dict[str, list[Heard]], plain: dict[str, list[Heard]], shared: set[str], corpus: str
) -> str:
    """What a term list does to the whole text, for each kind of input."""
    ours, theirs = score(heard, shared, [corpus]), score(plain, shared, [corpus])
    return "；".join(
        f"{KINDS[key]} {points(paired(blocks, theirs[key], 'all', by_meeting=False))}"
        for key, blocks in ours.items()
        if not key.endswith("-fillers")
    )


def term_hits(runs: Runs) -> Table:
    names = {"": "不給", "+own": "這場的（簡體）", "+own-tw": "這場的（繁體）", "+other": "別場的"}
    table = head(
        "輸入",
        "設定",
        "詞彙表",
        "說了幾次",
        "辨識正確",
        "多寫",
        "與不給相比，百分點",
        "全文 CER 的變化，百分點（負數較好）",
    )
    for corpus in ("synthetic", "alimeeting"):
        for config in ("whisper-served", "qwen", "tea"):
            plain = runs.get(f"{corpus}-{config}")
            if not plain:
                continue
            for suffix, label in names.items():
                heard = runs.get(f"{corpus}-{config}{suffix}")
                if not heard:
                    continue
                shared = set(plain) & set(heard)
                one, two = hits(heard, shared, [corpus]), hits(plain, shared, [corpus])
                said = sum(one.said.values())
                got = sum(one.got.values()) / said
                compared = points(gain(one, two)) if suffix else ""
                table.append(
                    row(
                        corpus,
                        config,
                        label,
                        said,
                        f"{got:.1%}",
                        one.extra,
                        compared,
                        whole_text(heard, plain, shared, corpus) if suffix else "",
                    )
                )
    return table


def speeds() -> Table:
    table = head(
        "設定",
        "音檔 秒",
        "次數",
        "RTF 中位數（範圍）",
        "GPU 增加 MiB",
        "主機尖峰 MiB",
        "主機平均 MiB",
    )
    rounds: dict[str, list[dict[str, Any]]] = read_json(SPEED) if SPEED.exists() else {}
    for name, costs in rounds.items():
        rtf = [c["wall_s"] / c["audio_s"] for c in costs]
        table.append(
            row(
                name,
                round(costs[0]["audio_s"]),
                len(costs),
                f"{statistics.median(rtf):.4f}（{min(rtf):.4f} 到 {max(rtf):.4f}）",
                round(statistics.median(c["gpu_peak_mib"] - c["gpu_baseline_mib"] for c in costs)),
                round(max(c["host_peak_mib"] for c in costs)),
                round(statistics.median(c["host_mean_mib"] for c in costs)),
            )
        )
    return table if rounds else ["還沒有量。"]


def app_runs(runs: Runs) -> Table:
    table = head(
        "輸入",
        "設定",
        "會議數",
        "CER",
        "漏字",
        "多字",
        f"CER 減 {APP_RUNS[0]} [以會議重抽]",
        "標錯說話者的字",
        "GPU 尖峰增加 MiB",
        "十分鐘的錄音要幾秒",
        "失控的段",
    )
    for corpus in ("alimeeting", "aishell4"):
        base = runs.get(f"{corpus}-{APP_RUNS[0]}", {})
        for config in APP_RUNS:
            heard = runs.get(f"{corpus}-{config}")
            if not heard:
                continue
            costs = read_json(RUNS / f"{corpus}-{config}.json")["costs"]
            shared = set(heard) & set(base)
            ours, theirs = score(heard, shared, [corpus]), score(base, shared, [corpus])
            for key, blocks in score(heard, set(heard), [corpus]).items():
                if key.endswith("-fillers"):
                    continue
                kind = key.split(".")[1]
                tally = Tally()
                windows = [w for w in load_windows([corpus]) if f"{w.id}.{kind}" in heard]
                for window in windows:
                    add(tally, window, heard[f"{window.id}.{kind}"])
                own = [c for c in costs if c["input"].endswith(kind)]
                n = total(blocks, "all")
                table.append(
                    row(
                        KINDS[key],
                        config,
                        len(windows),
                        f"{n.errors / n.chars:.1%}",
                        f"{n.left_out / n.chars:.1%}",
                        f"{n.added / n.chars:.1%}",
                        points(paired(ours[key], theirs[key], "all", by_meeting=True))
                        if base and config != APP_RUNS[0]
                        else "",
                        f"{tally.wrong_by_segment / tally.chars:.1%}",
                        max(c["gpu_mib"] for c in own),
                        round(statistics.median(c["wall_s"] for c in own)),
                        runaway([h for k in heard if k.endswith(kind) for h in heard[k]]),
                    )
                )
    return table


def fill(text: str, name: str, table: Sequence[str]) -> str:
    marks = re.compile(rf"(<!-- table:{name} -->\n).*?(<!-- /table -->)", re.S)
    body = "\n".join(table)
    text, count = marks.subn(lambda m: f"{m.group(1)}\n{body}\n\n{m.group(2)}", text)
    if count != 1:
        raise SystemExit(f"{DOC} needs exactly one place for the table {name}")
    return text


def main() -> int:
    suffixes = ("", *TERM_RUNS)
    names = {f"{c}-{r}{s}" for c, rs in PLANNED.items() for r in rs for s in suffixes}
    names |= {f"alimeeting-whisper-served{s}" for s in suffixes}
    names |= {f"{c}-{r}" for c in ("alimeeting", "aishell4") for r in APP_RUNS}
    runs: Runs = {n: load_heard(n) for n in sorted(names) if (RUNS / f"{n}.json").exists()}
    text = DOC.read_text(encoding="utf-8")
    tables: dict[str, list[str]] = {
        "status": status(runs),
        "rates": rates(runs),
        "differences": differences(runs),
        "times": times(runs),
        "app": app_runs(runs),
        "terms": term_hits(runs),
        "speed": speeds(),
    }
    for name, table in tables.items():
        text = fill(text, name, table)
    DOC.write_text(text, encoding="utf-8", newline="\n")
    print(f"{DOC}: wrote {len(tables)} tables from {len(runs)} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())

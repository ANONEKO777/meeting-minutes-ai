from __future__ import annotations

import pytest

from backend.minutes.figures import at_odds, figures, unsaid


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("一百二十萬", {1_200_000}),
        ("1,200,000 元", {1_200_000}),
        ("120 萬", {1_200_000}),
        ("定價九千九百九", {9990}),
        ("兩百五和兩百零五", {250, 205}),
        ("兩萬五", {25_000}),
        ("三月二十二號", {3, 22}),
        ("二〇二六年", {2026}),
        ("百分之三", {3}),
        ("第三方的一個問題，萬一十分嚴重", set[float]()),
    ],
)
def test_numbers_are_read_in_every_way_of_writing(text: str, numbers: set[float]) -> None:
    assert figures(text) == numbers


def test_a_clear_ten_thousand_may_be_left_out() -> None:
    assert unsaid("Meta 五十萬、KOL 40 萬", "Meta 五十，KOL 四十") == set()
    assert unsaid("Meta 六十萬", "Meta 五十，KOL 四十") == {600_000}


@pytest.mark.parametrize(
    ("one", "other", "conflict"),
    [
        ("海報印兩百張", "海報印五百張", True),
        ("海報印兩百張", "印海報", False),
        ("海報印兩百張", "海報印兩百張、摺頁三千份", False),
        ("預算 50 萬", "預算五十", False),
        ("六月一號開始", "六月三號開始", True),
        ("6 月 1 日開始", "六月一號開始", False),
        ("六月十一號開始", "一起在六月開始", False),
        ("第一批五千組", "第一批加 150 組，共 5150 組", True),
    ],
)
def test_only_numbers_that_exclude_each_other_are_at_odds(
    one: str, other: str, conflict: bool
) -> None:
    assert at_odds(one, other) == at_odds(other, one) == conflict

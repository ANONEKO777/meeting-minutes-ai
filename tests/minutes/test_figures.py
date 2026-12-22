from __future__ import annotations

import pytest

from backend.minutes.figures import figures, unsaid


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

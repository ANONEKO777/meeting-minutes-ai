from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import Any

from backend.core import model

SAMPLE = Path(__file__).parents[1] / "contract" / "detail.sample.json"


def names(shape: type) -> set[str]:
    return {field.name for field in fields(shape)}


def test_the_sample_has_the_fields_of_the_model() -> None:
    sample: dict[str, Any] = json.loads(SAMPLE.read_text("utf-8"))
    minutes = sample["minutes"]
    pairs: list[tuple[Any, type]] = [
        (sample["meeting"], model.Meeting),
        (sample["transcript"], model.Transcript),
        (minutes, model.Minutes),
        *[(row, model.Speaker) for row in sample["transcript"]["speakers"]],
        *[(row, model.Utterance) for row in sample["transcript"]["utterances"]],
        *[(row, model.Chapter) for row in minutes["chapters"]],
        *[(row, model.Note) for row in minutes["decisions"] + minutes["open_questions"]],
        *[(row, model.Note) for row in minutes["proposals"]],
        *[(row, model.ActionItem) for row in minutes["action_items"]],
        *[(row, model.Term) for row in minutes["terms"]],
        (minutes["removed"], model.Removed),
        *[(row, model.Note) for row in minutes["removed"]["decisions"]],
        *[(row, model.Span) for row in minutes["gaps"]],
    ]
    for row, shape in pairs:
        assert set(row) == names(shape), shape.__name__

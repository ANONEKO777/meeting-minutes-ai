"""What the routers share. Each router is made by a `router(services)` function."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from backend.core.jobs import JobBook
from backend.core.pipeline import Ports
from backend.core.store import MeetingStore
from backend.engines.settings import EngineSettings


@dataclass(frozen=True, slots=True)
class Services:
    user_data: Path
    store: MeetingStore
    jobs: JobBook
    """Its `model_gate` is what live captions hold while they run."""
    ports: Callable[[], Ports]
    """The engines as they are installed now. Raises `AppError` when one that a run needs is not
    there."""
    engines: Callable[[], EngineSettings | None]
    """Where the programs and models are now, or None when nothing is installed."""

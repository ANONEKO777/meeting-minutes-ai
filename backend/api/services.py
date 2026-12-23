"""What the routers share. Each router is made by a `router(services)` function."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from backend.core.jobs import JobBook
from backend.core.pipeline import Ports
from backend.core.store import MeetingStore
from backend.core.terms import TermStore
from backend.manager.folders import Folders


@dataclass(frozen=True, slots=True)
class Services:
    folders: Folders
    store: MeetingStore
    terms: TermStore
    jobs: JobBook
    """Its `model_gate` is what live captions hold while they run."""
    ports: Callable[[], Ports]
    """The engines as they are installed now. Raises `AppError` when one that a run needs is not
    there."""

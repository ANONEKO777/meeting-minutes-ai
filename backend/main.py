"""The local service the app talks to: `python -m backend.main`.

It listens on 127.0.0.1 on a port the system picks, makes a token that only this start knows, and
prints `READY port=<n> token=<t>` once it can answer.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import sys
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

import uvicorn
from fastapi import APIRouter, FastAPI

from backend.api import errors, jobs, live, meetings, setup, terms
from backend.api.auth import Guard, GuardConfig, app_origins, local_hosts, new_token
from backend.api.services import Services
from backend.core import parent_watch
from backend.core.data_lock import DataFolderLock
from backend.core.error_mode import silence_system_dialogs
from backend.core.errors import AppError
from backend.core.jobs import JobBook
from backend.core.pipeline import Ports
from backend.core.process_guard import stop_children_on_signals
from backend.core.store import MeetingStore
from backend.core.terms import TermStore
from backend.engines.installed import caption_files, installed_ports
from backend.engines.paths import clear_abandoned_work
from backend.live.service import LiveCaptions, installed_ears
from backend.manager.folders import Folders
from backend.manager.resolve import resolve

APP_DIR = "meeting-minutes-ai"
USER_DATA_ENV = "MMA_USER_DATA"
BUNDLE_ENV = "MMA_BUNDLE_DIR"
"""Set by the desktop shell: the folder of the programs that come inside the app."""
SHARED_DATA_ENV = "MMA_SHARED_DATA"
"""For development: another data folder whose models and programs are used where they are."""
GRACEFUL_SHUTDOWN_S = 5


def default_user_data(
    env: Mapping[str, str] | None = None, system: str = sys.platform, home: Path | None = None
) -> Path:
    """Where the platform keeps the data of an app. The desktop shell works out the same path."""
    env = os.environ if env is None else env
    home = home or Path.home()
    if named := env.get(USER_DATA_ENV):
        return Path(named)
    if system == "win32" and env.get("LOCALAPPDATA"):
        return Path(env["LOCALAPPDATA"]) / APP_DIR
    if system == "darwin":
        return home / "Library" / "Application Support" / APP_DIR
    data = env.get("XDG_DATA_HOME", "")
    return (Path(data) if os.path.isabs(data) else home / ".local" / "share") / APP_DIR


def _named_folder(env: str) -> Path | None:
    return Path(named) if (named := os.environ.get(env)) else None


def make_services(user_data: Path, *, ports: Callable[[], Ports] | None = None) -> Services:
    folders = Folders(user_data, _named_folder(SHARED_DATA_ENV), _named_folder(BUNDLE_ENV))
    names = TermStore(user_data / "terms.json")

    def installed() -> Ports:
        return installed_ports(
            lambda role: resolve(role, folders), user_data / "logs", names.read()
        )

    return Services(
        folders=folders,
        store=MeetingStore(user_data / "meetings"),
        terms=names,
        jobs=JobBook(),
        ports=ports or installed,
    )


@dataclass(frozen=True, slots=True)
class Part:
    """Another part of the app that answers requests, such as live captions."""

    router: APIRouter
    shutdown: Callable[[], None] = lambda: None


def other_parts(services: Services) -> list[Part]:
    """Where live captions and the setup page are connected."""
    captions = LiveCaptions(
        services.store.folder,
        lambda: installed_ears(
            caption_files(lambda role: resolve(role, services.folders), services.terms.read())
        ),
        services.jobs.model_gate,
    )
    return [
        Part(live.router(captions), captions.shutdown),
        Part(
            setup.router(
                services.folders, lambda work: services.jobs.submit(work, uses_model=False)
            )
        ),
    ]


def create_app(
    services: Services,
    guard: GuardConfig,
    parts: Sequence[Part] = (),
    on_ready: Callable[[], None] | None = None,
) -> FastAPI:
    """Holds the data folder until it stops. Raises `AppError` when another service has it."""
    held = DataFolderLock.acquire(services.folders.data)
    clear_abandoned_work()
    services.store.recover()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        if on_ready is not None:
            on_ready()
        yield
        for part in parts:
            await asyncio.to_thread(part.shutdown)
        await asyncio.to_thread(services.jobs.shutdown)
        held.release()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    errors.install(app)
    own = (meetings.router(services), jobs.router(services), terms.router(services.terms))
    for router in (*own, *(p.router for p in parts)):
        app.include_router(router)

    @app.get("/api/health")
    def health() -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": True, "version": version("meeting-minutes-ai")}

    app.add_middleware(Guard, config=guard)
    return app


def serve(services: Services, extra_origins: Sequence[str]) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    port: int = listener.getsockname()[1]
    token = new_token()
    guard = GuardConfig(token, local_hosts(port), app_origins() | frozenset(extra_origins))

    def ready() -> None:
        print(f"READY port={port} token={token}", flush=True)

    app = create_app(services, guard, other_parts(services), ready)
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S)
    )

    def stop() -> None:
        server.should_exit = True

    if (shell := parent_watch.parent_pid(os.environ)) is not None:
        parent_watch.watch(shell, stop)
    server.run(sockets=[listener])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.main", description=__doc__)
    parser.add_argument("--user-data", type=Path, metavar="DIR", help=f"default: ${USER_DATA_ENV}")
    parser.add_argument(
        "--origin", action="append", default=[], help="one more page allowed to call the service"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    silence_system_dialogs()
    stop_children_on_signals()
    try:
        serve(make_services((args.user_data or default_user_data()).absolute()), args.origin)
    except AppError as exc:
        print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

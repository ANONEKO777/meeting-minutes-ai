from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Header
from fastapi.responses import StreamingResponse

from backend.api.services import Services
from backend.core.jobs import EventLog


def event_stream(log: EventLog, last_event_id: int | None = None) -> StreamingResponse:
    """The events from the first one, or after the one a client that reconnects had last."""

    async def frames() -> AsyncIterator[str]:
        async for event in log.follow(-1 if last_event_id is None else last_event_id):
            if event is None:
                yield ": keepalive\n\n"
                continue
            data = json.dumps(event.data, ensure_ascii=False)
            yield f"id: {event.seq}\nevent: {event.kind}\ndata: {data}\n\n"

    return StreamingResponse(
        frames(), media_type="text/event-stream", headers={"cache-control": "no-store"}
    )


def router(services: Services) -> APIRouter:
    routes = APIRouter(prefix="/api/jobs")

    @routes.get("/{job_id}/events")
    async def events(  # pyright: ignore[reportUnusedFunction]
        job_id: str, last_event_id: Annotated[int | None, Header()] = None
    ) -> StreamingResponse:
        return event_stream(services.jobs.get(job_id).log, last_event_id)

    @routes.post("/{job_id}/cancel")
    def cancel(job_id: str) -> dict[str, object]:  # pyright: ignore[reportUnusedFunction]
        job = services.jobs.get(job_id)
        job.request_cancel()
        return job.describe()

    return routes

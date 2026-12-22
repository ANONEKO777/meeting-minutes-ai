from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Header, Response
from fastapi.responses import StreamingResponse

from backend.core.model import MeetingId
from backend.live.service import LiveCaptions
from backend.live.session import POLL_S, LiveSession

_PING_S = 15.0


def router(live: LiveCaptions) -> APIRouter:
    api = APIRouter(prefix="/api/live")

    @api.post("/{meeting_id}/start")
    def start(meeting_id: str) -> dict[str, bool]:  # pyright: ignore[reportUnusedFunction]
        live.start(MeetingId(meeting_id))
        return {"ok": True}

    @api.post("/{meeting_id}/stop")
    def stop(meeting_id: str) -> dict[str, bool]:  # pyright: ignore[reportUnusedFunction]
        live.stop(MeetingId(meeting_id))
        return {"ok": True}

    @api.get("/{meeting_id}/events")
    async def events(  # pyright: ignore[reportUnusedFunction]
        meeting_id: str, last_event_id: Annotated[str | None, Header()] = None
    ) -> Response:
        session = live.session(MeetingId(meeting_id))
        seen = _seen(session, last_event_id)
        if seen is None:
            # An EventSource connects again after the end. 204 is how a server tells it to stop.
            return Response(status_code=204)
        return StreamingResponse(
            _stream(session, seen),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    return api


def _seen(session: LiveSession, last_event_id: str | None) -> int | None:
    """How many messages the reader has had. None when it has had the end too. An id of another
    session counts as nothing seen."""
    key, _, count = (last_event_id or "").partition("-")
    if key != session.key:
        return 0
    return int(count) if count.isdecimal() else None


async def _stream(session: LiveSession, seen: int) -> AsyncIterator[str]:
    quiet_s = 0.0
    while True:
        # Read before the captions: a session that has ended adds no more of them.
        ended = session.ended
        for number, caption in session.after(seen):
            yield _message("caption", f"{session.key}-{number}", asdict(caption))
            seen = number
            quiet_s = 0.0
        if ended:
            break
        await asyncio.sleep(POLL_S)
        quiet_s += POLL_S
        if quiet_s >= _PING_S:
            yield ": ping\n\n"
            quiet_s = 0.0
    if session.error is not None:
        failure = {"code": session.error.code, "message": session.error.message}
        yield _message("failed", f"{session.key}-end", failure)
    else:
        yield _message("done", f"{session.key}-end", {})


def _message(event: str, message_id: str, data: Mapping[str, object]) -> str:
    return f"event: {event}\nid: {message_id}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

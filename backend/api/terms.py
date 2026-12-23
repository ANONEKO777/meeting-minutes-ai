# pyright: reportUnusedFunction=false
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StringConstraints

from backend.core.terms import TermStore

Written = Annotated[str, StringConstraints(max_length=100_000)]


class TermsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terms: list[Written]
    """As the person typed them. One entry may hold several names, as `tidy` separates them."""


def router(store: TermStore) -> APIRouter:
    routes = APIRouter(prefix="/api/terms")

    @routes.get("")
    def every() -> dict[str, list[str]]:
        return {"terms": list(store.read())}

    @routes.put("")
    def write(body: TermsBody) -> dict[str, list[str]]:
        return {"terms": list(store.replace(body.terms))}

    return routes

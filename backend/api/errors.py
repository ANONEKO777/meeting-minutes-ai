"""Every failure leaves as `{"error": {"code", "message"}}`, with a message a person can read."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from backend.core.errors import AppError
from backend.core.files import os_failure

log = logging.getLogger(__name__)


def _answer(error: AppError) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": error.code, "message": error.message}}, status_code=error.status
    )


def install(app: FastAPI) -> None:
    def app_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AppError)
        return _answer(exc)

    def os_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, OSError)
        log.error("a file operation failed", exc_info=exc)
        return _answer(os_failure(exc))

    def invalid(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        places = ["/".join(str(part) for part in error["loc"]) for error in exc.errors()]
        message = f"要求的內容不正確：{'、'.join(places)}。"
        return _answer(AppError("invalid_request", message, status=422))

    def http(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, HTTPException)
        return _answer(AppError("http_error", "沒有這項服務。", status=exc.status_code))

    def crashed(_: Request, exc: Exception) -> JSONResponse:
        return _answer(AppError("internal_error", "發生未預期的錯誤，請再試一次。", status=500))

    app.add_exception_handler(AppError, app_error)
    app.add_exception_handler(OSError, os_error)
    app.add_exception_handler(RequestValidationError, invalid)
    app.add_exception_handler(HTTPException, http)
    app.add_exception_handler(Exception, crashed)

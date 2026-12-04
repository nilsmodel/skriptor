"""422 responses for request validation errors, without the submitted input.

FastAPI's default handler returns every Pydantic error as is, including ``input``
(the submitted value; for a missing field the whole JSON body, so a password sent
under a wrong key came back in the response) and ``ctx``. It also failed on lone
surrogates: ``"\\ud800"`` is valid JSON, but the resulting ``str`` cannot be encoded
as UTF-8, so rendering the 422 raised and the client got a 500 instead.

This handler keeps only ``type``, ``loc`` and ``msg`` of each error (the shape the
OpenAPI ``ValidationError`` schema requires) and makes their strings UTF-8-safe.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def _utf8_safe(value: object) -> str:
    """``str(value)`` with lone surrogates as ``\\udXXX`` escapes (encodable as UTF-8)."""
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8")


def _loc_part(part: object) -> str | int:
    # Field names and list indices; dict keys would be client-controlled strings.
    if isinstance(part, int) and not isinstance(part, bool):
        return part
    return _utf8_safe(part)


def sanitize_validation_errors(errors: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Reduce Pydantic errors to ``type``/``loc``/``msg``; ``input``, ``ctx`` and
    ``url`` are dropped."""
    return [
        {
            "type": _utf8_safe(err.get("type", "")),
            "loc": [_loc_part(part) for part in err.get("loc", ())],
            "msg": _utf8_safe(err.get("msg", "")),
        }
        for err in errors
    ]


async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": sanitize_validation_errors(exc.errors())},
    )

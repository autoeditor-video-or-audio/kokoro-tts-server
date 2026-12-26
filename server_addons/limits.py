"""Limit of speech requests, and the end of a request whose client left."""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from typing import Optional

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from api.src.core.auth import require_api_key

logger = logging.getLogger(__name__)

SPEECH_PATHS = frozenset(
    {
        "/v1/audio/speech",
        "/dev/captioned_speech",
        "/dev/dialogue",
        "/dev/generate_from_phonemes",
        "/dev/tune",
    }
)
RETRY_AFTER_S = 2

# Set when the client of the current request is gone. The model queue reads it.
client_left: ContextVar[Optional[asyncio.Event]] = ContextVar(
    "client_left", default=None
)


class ClientLeft(RuntimeError):
    """Raised in place of the next sentence of a client that is gone.

    An ordinary error, not a cancellation: upstream closes encoders, files and
    voices on errors, and an encoder left open crashes the process.
    """


class SpeechRequestLimit:
    """503 above `limit` requests that wait for or use the server. 0 has no limit."""

    def __init__(self, app, limit: int):
        self.app = app
        self.limit = limit
        self.active = 0

    async def __call__(self, scope, receive, send):
        if not await self._counts(scope):
            return await self.app(scope, receive, send)
        # read first, so that an unfinished upload takes no place
        body = []
        while not body or body[-1].get("more_body"):
            body.append(await receive())
            if body[-1]["type"] == "http.disconnect":
                return
        if self.limit and self.active >= self.limit:
            return await self._refuse(scope, receive, send)
        self.active += 1
        try:
            await self._run(scope, body, receive, send)
        finally:
            self.active -= 1

    async def _counts(self, scope) -> bool:
        if scope["type"] != "http" or scope["method"] != "POST":
            return False
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        if path not in SPEECH_PATHS:
            return False
        try:
            await require_api_key(HTTPConnection(scope))
        except HTTPException:
            return False  # the route answers the 401
        return True

    async def _refuse(self, scope, receive, send):
        detail = {
            "error": "overloaded",
            "message": f"The server is already working on {self.active} requests",
            "type": "server_error",
        }
        response = JSONResponse(
            {"detail": detail}, 503, {"Retry-After": str(RETRY_AFTER_S)}
        )
        await response(scope, receive, send)

    async def _run(self, scope, body, receive, send):
        left = asyncio.Event()
        client_left.set(left)
        start = None

        async def watch():
            while (await receive())["type"] != "http.disconnect":
                pass
            left.set()

        async def app_receive():
            if body:
                return body.pop(0)
            # Not told that the client left: Starlette would cancel the upstream
            # code, and skip its cleanup. `ClientLeft` ends it instead.
            await asyncio.Event().wait()

        async def app_send(message):
            nonlocal start
            # Upstream starts the answer before it has any audio. Held until then,
            # a failure is still a 500, and a balancer can still try another server.
            if message["type"] == "http.response.start":
                start = message
                return
            # a client that reads slowly uses the network, not the server
            self.active -= 1
            try:
                if start:
                    first, start = start, None
                    await send(first)
                await send(message)
            finally:
                self.active += 1

        watcher = asyncio.create_task(watch())
        try:
            await self.app(scope, app_receive, app_send)
        except Exception:
            if not left.is_set():
                raise
            logger.debug("request ended after its client left", exc_info=True)
        finally:
            watcher.cancel()

"""Optional LAN relay of a camera's live H.264 video.

Added to the upstream integration at release time by relay/install.py. It uses only
the camera entity's ``stream_source()``, which returns a loopback HTTP URL, so it
does not depend on how upstream reads the camera.

Off unless /config/.storage/myq_lan_relay.json exists. Keys: bind (LAN address),
port, path (secret, 32+ chars, no leading slash), allow (client addresses).
That file holds a secret path: never commit it, log it or print it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol, TypedDict

from aiohttp import ClientSession, ClientTimeout, web
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)
_SETTING_FILE = Path("/config/.storage/myq_lan_relay.json")
_RETRY_FIRST = 2.0
_RETRY_MAX = 300.0
# No total limit: the video is endless. A silent source ends after sock_read.
_TIMEOUT = ClientTimeout(total=None, sock_connect=10, sock_read=60)


class _Setting(TypedDict):
    bind: str
    port: int
    path: str
    allow: set[str]


class RelayCamera(Protocol):
    """The parts of a Home Assistant camera entity that the relay uses."""

    hass: HomeAssistant

    def stream_source(self) -> Awaitable[str | None]:
        """Return the current video URL."""

    def async_on_remove(self, func: Callable[[], None]) -> None:
        """Run func when the entity is removed."""


def _read_setting() -> _Setting | None:
    """Return a validated setting, or None when the relay is off or invalid."""
    try:
        raw = json.loads(_SETTING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError, ValueError:
        _LOGGER.warning("LAN relay setting is unreadable; relay stays off")
        return None
    try:
        bind = str(raw["bind"])
        port = int(raw["port"])
        path = str(raw["path"])
        allow = {str(item) for item in raw["allow"]}
    except KeyError, TypeError, ValueError:
        _LOGGER.warning("LAN relay setting is incomplete; relay stays off")
        return None
    if not (1024 <= port <= 65535) or len(path) < 32 or path.startswith("/") or not allow:
        _LOGGER.warning("LAN relay setting is not valid; relay stays off")
        return None
    return {"bind": bind, "port": port, "path": "/" + path, "allow": allow}


async def _proxy(
    camera: RelayCamera, session: ClientSession, request: web.Request
) -> web.StreamResponse:
    """Copy the camera's current video to one allowed client."""
    response: web.StreamResponse | None = None
    try:
        # Ask every time: the loopback URL changes when the source is restarted.
        source = await camera.stream_source()
        if source is None or not source.startswith("http://127.0.0.1:"):
            raise web.HTTPServiceUnavailable()
        async with session.get(source, allow_redirects=False) as upstream:
            if upstream.status != 200:
                raise web.HTTPServiceUnavailable()
            response = web.StreamResponse(
                headers={
                    "Content-Type": upstream.headers.get("Content-Type", "video/h264"),
                    "Cache-Control": "no-store",
                }
            )
            await response.prepare(request)
            async for chunk in upstream.content.iter_any():
                await response.write(chunk)
    except web.HTTPException:
        raise
    except Exception as error:
        _LOGGER.debug("LAN relay reader ended: %s", type(error).__name__)
        if response is None or not response.prepared:
            raise web.HTTPServiceUnavailable() from None
    return response


async def _serve(camera: RelayCamera) -> None:
    """Listen until cancelled. Retry a busy port, for example during a reload."""
    loop = asyncio.get_running_loop()
    setting = await loop.run_in_executor(None, _read_setting)
    if setting is None:
        return
    async with ClientSession(timeout=_TIMEOUT) as session:

        async def handle(request: web.Request) -> web.StreamResponse:
            if request.remote not in setting["allow"]:
                raise web.HTTPForbidden()
            return await _proxy(camera, session, request)

        app = web.Application()
        app.router.add_get(setting["path"], handle, allow_head=False)
        runner = web.AppRunner(
            app, access_log=None, handler_cancellation=True, shutdown_timeout=0.1
        )
        try:
            await runner.setup()
            delay = _RETRY_FIRST
            while True:
                try:
                    await web.TCPSite(runner, setting["bind"], setting["port"]).start()
                    break
                except OSError as error:
                    if delay == _RETRY_FIRST:
                        _LOGGER.warning("LAN relay cannot start yet: %s", type(error).__name__)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, _RETRY_MAX)
            _LOGGER.info("LAN relay listening on port %s", setting["port"])
            await loop.create_future()
        finally:
            await runner.cleanup()


async def _run(camera: RelayCamera) -> None:
    """Keep a relay failure away from the camera entity."""
    try:
        await _serve(camera)
    except Exception as error:
        _LOGGER.warning("LAN relay stopped: %s", type(error).__name__)


def attach(camera: RelayCamera, *, enabled: bool) -> None:
    """Run the relay for as long as the camera entity exists. Never raises."""
    if not enabled:
        return
    try:
        task = camera.hass.async_create_background_task(_run(camera), "myq_lan_relay")

        def _cancel() -> None:
            task.cancel()

        camera.async_on_remove(_cancel)
    except Exception as error:
        _LOGGER.warning("LAN relay not started: %s", type(error).__name__)

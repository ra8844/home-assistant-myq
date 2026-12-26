"""LAN relay checks. The release workflow runs them inside the upstream tree."""

# isort: off
import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp import ClientSession, web
from homeassistant.core import HomeAssistant
from myqcloud import GarageDoor, MyQCamera

from custom_components.myq import lan_relay
from custom_components.myq.camera import MyQCameraEntity
from custom_components.myq.camera_media import CameraMedia

# isort: on

_PATH = "x" * 40


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@asynccontextmanager
async def _source(body: bytes) -> AsyncIterator[str]:
    async def play(_request: web.Request) -> web.Response:
        return web.Response(body=body, content_type="video/h264")

    app = web.Application()
    app.router.add_get("/live", play)
    runner = web.AppRunner(app)
    await runner.setup()
    port = _free_port()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    try:
        yield f"http://127.0.0.1:{port}/live"
    finally:
        await runner.cleanup()


class _Camera:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.url: str | None = None
        self.removers: list[object] = []

    async def stream_source(self) -> str | None:
        return self.url

    def async_on_remove(self, func: object) -> None:
        self.removers.append(func)


def _write_setting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, allow: str) -> str:
    port = _free_port()
    file = tmp_path / "relay.json"
    setting = {"bind": "127.0.0.1", "port": port, "path": _PATH, "allow": [allow]}
    file.write_text(json.dumps(setting))
    monkeypatch.setattr(lan_relay, "_SETTING_FILE", file)
    return f"http://127.0.0.1:{port}/{_PATH}"


async def _get(url: str) -> tuple[int, bytes]:
    for _ in range(100):
        try:
            async with ClientSession() as session, session.get(url) as response:
                return response.status, await response.read()
        except OSError:
            await asyncio.sleep(0.02)
    raise AssertionError("relay did not listen")


async def test_relay_follows_the_current_source_and_releases_the_port(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    socket_enabled: None,
) -> None:
    url = _write_setting(monkeypatch, tmp_path, "127.0.0.1")
    camera = _Camera(hass)
    lan_relay.attach(camera, enabled=True)
    assert (await _get(url))[0] == 503
    for body in (b"first", b"second"):
        async with _source(body) as camera.url:
            assert await _get(url) == (200, body)
    remove = camera.removers[0]
    assert callable(remove)
    remove()
    for _ in range(100):
        await asyncio.sleep(0.02)
        try:
            async with ClientSession() as session, session.get(url):
                pass
        except OSError:
            return
    raise AssertionError("relay still listens")


async def test_relay_refuses_other_clients(
    hass: HomeAssistant,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    socket_enabled: None,
) -> None:
    url = _write_setting(monkeypatch, tmp_path, "192.0.2.1")
    camera = _Camera(hass)
    lan_relay.attach(camera, enabled=True)
    assert (await _get(url))[0] == 403
    remove = camera.removers[0]
    assert callable(remove)
    remove()


async def test_relay_is_off_without_a_setting(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(lan_relay, "_SETTING_FILE", tmp_path / "absent.json")
    await asyncio.wait_for(lan_relay._run(_Camera(hass)), 5)


def test_attach_never_raises() -> None:
    camera = MagicMock()
    camera.hass = None
    lan_relay.attach(camera, enabled=True)


async def test_upstream_still_gives_a_loopback_http_source(socket_enabled: None) -> None:
    """The relay depends on this. A failure here means upstream changed its video."""
    camera = MyQCamera("TC-0005-10000001", True, "Integrated camera")
    door = GarageDoor("account-1", "door-1", "Garage", "Wi-Fi GDO", "closed", True, camera=camera)
    coordinator = MagicMock()
    coordinator.data = {door.serial_number: door}
    media = CameraMedia(coordinator, camera, door=door)
    entity = MyQCameraEntity(media)
    try:
        source = await entity.stream_source()
        assert source is not None
        assert source.startswith("http://127.0.0.1:")
    finally:
        assert media.live is not None
        await media.live.close()

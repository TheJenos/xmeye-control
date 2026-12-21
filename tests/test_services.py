"""Tests for choosing a recorder or one of its cameras in the services.

These need Home Assistant importable, so they skip when it is not installed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye import services
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError

from .conftest import FakeDevices


class Recorder:
    """Takes service calls the way a recorder would."""

    def __init__(self) -> None:
        self.renamed: list[tuple[int, str]] = []
        self.searched: list[int] = []
        self.config_entry = SimpleNamespace(entry_id="entry123")

    async def set_channel_title(self, channel: int, title: str) -> None:
        self.renamed.append((channel, title))

    async def search_recordings(self, channel: int, **_: Any) -> list[Any]:
        self.searched.append(channel)
        return []

    async def async_request_refresh(self) -> None: ...


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Register the services against a recorder with two cameras."""
    recorder = Recorder()
    devices = FakeDevices()
    box = devices.add({("xmeye", "entry123")})
    camera = devices.add({("xmeye", "entry123_channel_2")}, box.id)
    for device in (box, camera):
        device.config_entries = {"entry123"}
    entry = SimpleNamespace(
        domain="xmeye", state=ConfigEntryState.LOADED, runtime_data=recorder
    )
    handlers: dict[str, Any] = {}
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda _: entry),
        services=SimpleNamespace(
            has_service=lambda *_: False,
            async_register=lambda _domain, name, handler, **__: handlers.__setitem__(
                name, handler
            ),
        ),
    )

    async def run(coordinator: Any, job: Any) -> Any:
        return await job(coordinator)

    monkeypatch.setattr(services.dr, "async_get", lambda _: devices)
    monkeypatch.setattr(services, "_run", run)
    services.async_register_services(hass)

    async def call(name: str, **data: Any) -> Any:
        schema = {
            "set_channel_title": services.SET_CHANNEL_TITLE_SCHEMA,
            "search_recordings": services.SEARCH_RECORDINGS_SCHEMA,
        }[name]
        data = schema(
            {"start": "2026-01-01 00:00:00", "end": "2026-01-01 01:00:00", **data}
            if name == "search_recordings"
            else data
        )
        return await handlers[name](SimpleNamespace(data=data))

    return SimpleNamespace(
        call=call, recorder=recorder, box=box.id, camera=camera.id, devices=devices
    )


async def test_a_camera_brings_its_own_channel(setup: Any) -> None:
    await setup.call("set_channel_title", device_id=setup.camera, title="Gate")
    await setup.call("search_recordings", device_id=setup.camera)
    assert setup.recorder.renamed == [(2, "Gate")]
    assert setup.recorder.searched == [2]
    # The camera's device takes the new name too.
    assert setup.devices.async_get(setup.camera).name == "Gate"


async def test_the_recorder_needs_a_channel_to_rename(setup: Any) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await setup.call("set_channel_title", device_id=setup.box, title="Gate")
    assert err.value.translation_key == "channel_needed"
    await setup.call("set_channel_title", device_id=setup.box, channel=4, title="Gate")
    assert setup.recorder.renamed == [(4, "Gate")]


async def test_searching_the_recorder_starts_at_the_first_channel(setup: Any) -> None:
    await setup.call("search_recordings", device_id=setup.box)
    await setup.call("search_recordings", device_id=setup.box, channel=3)
    assert setup.recorder.searched == [0, 3]


async def test_a_channel_that_is_not_the_cameras_is_refused(setup: Any) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await setup.call(
            "set_channel_title", device_id=setup.camera, channel=0, title="Gate"
        )
    assert err.value.translation_key == "channel_mismatch"
    await setup.call("set_channel_title", device_id=setup.camera, channel=2, title="A")
    assert setup.recorder.renamed == [(2, "A")]

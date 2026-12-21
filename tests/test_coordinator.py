"""Tests for snapshots and remembered channels."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components import xmeye
from custom_components.xmeye import coordinator as module
from custom_components.xmeye.coordinator import XmeyeCoordinator
from custom_components.xmeye.dvrip import DvripConnectionError, DvripError

from .conftest import FakeDevices


def use_devices(monkeypatch: pytest.MonkeyPatch, devices: FakeDevices) -> None:
    """Give the integration ``devices`` as Home Assistant's device registry."""
    monkeypatch.setattr(xmeye.dr, "async_get", lambda _: devices)
    monkeypatch.setattr(
        xmeye.dr, "async_entries_for_config_entry", lambda d, _: list(d.devices)
    )


class FakeClient:
    """Takes snapshots, or fails with ``error``."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.asked = 0

    async def snapshot(self, channel: int) -> bytes:
        self.asked += 1
        if self.error:
            raise self.error
        return b"snapshot"


def test_each_recording_gets_a_connection_of_its_own() -> None:
    """A recorder refuses the second playback on a connection."""
    coordinator = object.__new__(XmeyeCoordinator)
    coordinator.host, coordinator.port = "192.168.1.2", 34567
    coordinator._username, coordinator._password = "user", "secret"
    coordinator.client = coordinator.create_client()
    other = coordinator.create_client()
    assert other is not coordinator.client
    assert (other.host, other.port) == ("192.168.1.2", 34567)
    assert (other.username, other.password) == ("user", "secret")


async def test_setup_and_unload_take_care_of_recordings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done: list[Any] = []

    async def remove_leftovers(_hass: Any) -> None:
        done.append("cleaned")

    monkeypatch.setattr(xmeye, "async_remove_leftovers", remove_leftovers)
    hass = SimpleNamespace(http=SimpleNamespace(register_view=done.append))
    assert await xmeye.async_setup(hass, {})
    assert done[0] == "cleaned"
    assert isinstance(done[1], xmeye.XmeyeRecordingView)
    assert not done[1].requires_auth
    done.clear()

    def closing(name: str) -> Any:
        async def close() -> None:
            done.append(name)

        return close

    async def unload_platforms(*_: Any) -> bool:
        return True

    hass.config_entries = SimpleNamespace(async_unload_platforms=unload_platforms)
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            playback=SimpleNamespace(async_close=closing("recording")),
            client=SimpleNamespace(close=closing("connection")),
        )
    )
    assert await xmeye.async_unload_entry(hass, entry)
    assert done == ["recording", "connection"]


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Build a coordinator around a fake client and fake live video."""
    coordinator = object.__new__(XmeyeCoordinator)
    coordinator.hass = None
    coordinator.host = "192.168.1.2"
    coordinator.client = FakeClient()
    coordinator.config_entry = SimpleNamespace(
        data={"username": "admin", "password": "it's & me"}, options={}
    )
    coordinator._stream_only = set()
    video = SimpleNamespace(image=b"still", sources=[])

    async def connected() -> FakeClient:
        return coordinator.client

    async def get_image(hass: Any, source: str) -> bytes | None:
        video.sources.append(source)
        return video.image

    coordinator.async_ensure_connected = connected
    monkeypatch.setattr(module, "async_get_image", get_image)
    return coordinator, video


async def test_a_snapshot_does_not_need_the_live_video(recorder: Any) -> None:
    coordinator, video = recorder
    assert await coordinator.async_snapshot(0) == b"snapshot"
    assert video.sources == []


async def test_the_live_video_replaces_a_snapshot_that_never_comes(
    recorder: Any,
) -> None:
    coordinator, video = recorder
    coordinator.client.error = DvripError("timed out")
    assert await coordinator.async_snapshot(0) == b"still"
    assert await coordinator.async_snapshot(0) == b"still"
    # The second time does not wait for the recorder again.
    assert coordinator.client.asked == 1
    assert "channel=1&" in video.sources[0]

    # Once the live video fails as well, both are tried again.
    video.image = None
    with pytest.raises(DvripError, match="no still"):
        await coordinator.async_snapshot(0)
    coordinator.client.error = None
    assert await coordinator.async_snapshot(0) == b"snapshot"


async def test_a_lost_connection_is_not_held_against_the_channel(
    recorder: Any,
) -> None:
    coordinator, video = recorder
    coordinator.client.error = DvripConnectionError("connection lost")
    with pytest.raises(DvripConnectionError):
        await coordinator.async_snapshot(0)
    assert video.sources == []
    assert coordinator._stream_only == set()


async def test_a_new_camera_is_remembered_and_adds_its_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Storing a channel triggers the update listener, which reloads."""
    events: list[str] = []
    entry = SimpleNamespace(
        data={"host": "x"},
        options={},
        async_on_unload=lambda _: None,
        add_update_listener=lambda _: events.append("listening"),
    )
    listeners: list[Any] = []

    class FakeCoordinator:
        def __init__(self, hass: Any, entry: Any) -> None:
            self.client = SimpleNamespace(seen_channels={0, 2})

        async def async_config_entry_first_refresh(self) -> None:
            """Pretend to poll."""

        def async_add_listener(self, listener: Any) -> None:
            listeners.append(listener)

    def update_entry(entry: Any, data: dict[str, Any]) -> None:
        entry.data = data
        events.append("stored")

    async def forward(entry: Any, platforms: Any) -> None:
        """Pretend to set up the platforms."""

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_update_entry=update_entry, async_forward_entry_setups=forward
        ),
    )
    monkeypatch.setattr(xmeye, "XmeyeCoordinator", FakeCoordinator)
    monkeypatch.setattr(xmeye, "async_register_services", lambda _: None)
    use_devices(monkeypatch, FakeDevices())
    entry.entry_id = "entry123"
    FakeCoordinator.device_name = "NVR"

    await xmeye.async_setup_entry(hass, entry)
    assert entry.data == {"host": "x", "seen_channels": [0, 2]}
    # The channels found during setup must not cause a reload.
    assert events == ["stored", "listening"]

    listeners[0]()
    assert len(events) == 2
    entry.runtime_data.client.seen_channels.add(1)
    listeners[0]()
    assert entry.data["seen_channels"] == [0, 1, 2]
    assert len(events) == 3


@pytest.mark.parametrize(
    ("functions", "expected"),
    [
        ({"OtherFunction": {"SupportAcrossIPCTalk": True}}, True),
        ({"OtherFunction": {"SupportAcrossIPCTalk": False}}, False),
        ({"OtherFunction": {}}, False),
        ({}, False),
        (None, False),
        ([], False),
    ],
)
def test_whether_the_recorder_can_talk_to_its_cameras(
    functions: Any, expected: bool
) -> None:
    assert module._supports_camera_talk(functions) is expected


async def test_new_camera_devices_start_in_the_recorders_area(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    devices = FakeDevices()
    recorder = devices.add({("xmeye", "entry123")})
    recorder.area_id = "garage"
    kept = devices.add({("xmeye", "entry123_channel_0")}, recorder.id)
    kept.area_id = None  # cleared by the user on purpose

    async def forward(entry: Any, platforms: Any) -> None:
        devices.add({("xmeye", "entry123_channel_1")}, recorder.id)
        devices.add({("other", "x")})

    class FakeCoordinator:
        device_name = "NVR"

        def __init__(self, hass: Any, entry: Any) -> None:
            self.client = SimpleNamespace(seen_channels=set())

        async def async_config_entry_first_refresh(self) -> None: ...

        def async_add_listener(self, listener: Any) -> None: ...

    entry = SimpleNamespace(
        entry_id="entry123",
        data={},
        options={},
        async_on_unload=lambda _: None,
        add_update_listener=lambda _: None,
    )
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_update_entry=lambda *_, **__: None,
            async_forward_entry_setups=forward,
        )
    )
    monkeypatch.setattr(xmeye, "XmeyeCoordinator", FakeCoordinator)
    monkeypatch.setattr(xmeye, "async_register_services", lambda _: None)
    use_devices(monkeypatch, devices)

    await xmeye.async_setup_entry(hass, entry)
    assert [d.area_id for d in devices.devices] == ["garage", None, "garage", None]


@pytest.mark.parametrize(
    ("identifier", "camera_type", "removable"),
    [
        ("entry123", "analog", False),
        ("entry123_channel_1", "analog", False),
        ("entry123_channel_1", "empty", True),
        ("entry123_channel_9", "", True),
    ],
)
async def test_only_a_camera_that_is_gone_can_be_removed(
    identifier: str, camera_type: str, removable: bool
) -> None:
    cameras = [{"channel": 1, "type": camera_type}] if camera_type else []
    data = SimpleNamespace(
        camera=lambda channel: next((c for c in cameras if c["channel"] == channel), {})
    )
    entry = SimpleNamespace(
        entry_id="entry123", runtime_data=SimpleNamespace(data=data)
    )
    device = SimpleNamespace(identifiers={("xmeye", identifier)})
    assert (
        await xmeye.async_remove_config_entry_device(None, entry, device) is removable
    )


async def test_camera_talk_is_asked_until_the_recorder_answers() -> None:
    coordinator = object.__new__(XmeyeCoordinator)
    coordinator.data = None
    coordinator.config_entry = SimpleNamespace(entry_id="entry123")
    reloads: list[str] = []
    coordinator.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=reloads.append)
    )
    answers: list[Any] = [
        DvripConnectionError("timed out"),
        {"OtherFunction": {"SupportAcrossIPCTalk": True}},
    ]

    class Client:
        async def system_function(self) -> Any:
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    await coordinator._async_read_camera_talk(Client())
    assert not coordinator._camera_talk_known
    assert coordinator.camera_talk is False

    coordinator.data = SimpleNamespace()  # set up meanwhile, without speakers
    await coordinator._async_read_camera_talk(Client())
    assert coordinator._camera_talk_known
    assert coordinator.camera_talk is True
    assert reloads == ["entry123"]

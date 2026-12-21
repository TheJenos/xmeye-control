"""Tests for per-camera speaker routing.

These need Home Assistant importable, so they skip when it is not installed.
The protocol tests in ``test_dvrip.py`` cover the wire format without it.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye.const import (
    ROUTE_CHANNEL,
    ROUTE_DIRECT,
)
from custom_components.xmeye.dvrip import DvripError
from custom_components.xmeye.media_player import (
    XmeyeCameraSpeaker,
    XmeyeDeviceSpeaker,
    async_setup_entry,
)
from homeassistant.exceptions import HomeAssistantError

from .conftest import fields, recorder_link

IP_CAMERA = {
    "channel": 0,
    "title": "Driveway",
    "type": "ip",
    "online": True,
    "ip": "192.168.1.50",
    "port": 34567,
    "username": "camuser",
    "password": "",
}

ANALOG_CHANNEL = {
    "channel": 1,
    "title": "Garage",
    "type": "analog",
    "online": True,
    "ip": None,
    "port": None,
    "username": "",
    "password": "",
}


class FakeEntry:
    entry_id = "entry123"
    data = {"username": "admin", "password": "nvrpass"}
    options: dict[str, Any] = {}


class FakeData:
    system_info: dict[str, Any] = {}

    def __init__(self, cameras: list[dict[str, Any]]) -> None:
        self.cameras = cameras

    def camera(self, channel: int) -> dict[str, Any]:
        for cam in self.cameras:
            if cam["channel"] == channel:
                return cam
        return {}


class FakeCoordinator:
    host = "192.168.1.2"
    device_name = "NVR"
    recorder_device_id = "recorder1"

    def __init__(self, cameras: list[dict[str, Any]]) -> None:
        self.config_entry = FakeEntry()
        self.data = FakeData(cameras)
        self.camera_talk = False
        self.clients: list[TalkClient] = []

    def create_client(self) -> TalkClient:
        self.clients.append(TalkClient(refuse_second_claim=True))
        return self.clients[-1]


class TalkClient:
    """Talks like a recorder: one claim per connection, ever."""

    def __init__(self, refuse_second_claim: bool = False, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.refuse_second_claim = refuse_second_claim
        self.claims: list[int | None] = []
        self.sent = 0
        self.connected = False
        self.closed = False

    async def connect(self) -> None:
        self.connected = True

    async def login(self) -> None: ...

    async def start_talk(self, channel: int | None = None) -> None:
        if self.claims and self.refuse_second_claim:
            raise DvripError("OPTalk claim failed: Request not permitted", 103)
        self.claims.append(channel)

    async def send_alaw(self, alaw: bytes, cancel: Any = None) -> int:
        self.sent += len(alaw)
        return 1

    async def stop_talk(self) -> None: ...

    async def close(self) -> None:
        self.closed = True


def make_speaker(channel: int = 0) -> XmeyeCameraSpeaker:
    """Build a camera speaker wired to a fake coordinator."""
    coordinator = FakeCoordinator([IP_CAMERA, ANALOG_CHANNEL])
    return XmeyeCameraSpeaker(coordinator, channel)


def test_ip_camera_prefers_the_direct_route() -> None:
    speaker = make_speaker(0)
    assert speaker._candidate_routes() == [ROUTE_DIRECT, ROUTE_CHANNEL]


def test_channel_without_an_address_can_only_use_the_recorder() -> None:
    speaker = make_speaker(1)
    assert speaker._candidate_routes() == [ROUTE_CHANNEL]


def test_remembered_route_is_tried_first() -> None:
    speaker = make_speaker(0)
    speaker._route = ROUTE_CHANNEL
    assert speaker._candidate_routes() == [ROUTE_CHANNEL, ROUTE_DIRECT]


async def test_falls_back_to_the_recorder_when_direct_fails() -> None:
    """A camera that refuses a direct session is reached via the recorder."""
    speaker = make_speaker(0)
    attempts: list[str] = []

    async def direct(alaw: bytes) -> None:
        attempts.append(ROUTE_DIRECT)
        raise DvripError("cannot connect to 192.168.1.50:34567")

    async def recorder(alaw: bytes) -> None:
        attempts.append(ROUTE_CHANNEL)

    speaker._async_deliver_direct = direct
    speaker._async_deliver_via_recorder = recorder

    await speaker._async_deliver(b"\x55" * 320)

    assert attempts == [ROUTE_DIRECT, ROUTE_CHANNEL]
    # The working route is remembered, so the next play skips the dead one.
    assert speaker._route == ROUTE_CHANNEL

    attempts.clear()
    await speaker._async_deliver(b"\x55" * 320)
    assert attempts == [ROUTE_CHANNEL]


async def test_a_dead_remembered_route_is_forgotten() -> None:
    """When the cached route stops working, the other one is tried and kept."""
    speaker = make_speaker(0)
    speaker._route = ROUTE_CHANNEL

    async def direct(alaw: bytes) -> None:
        return None

    async def recorder(alaw: bytes) -> None:
        raise DvripError("OPTalk claim failed: Request not permitted", 103)

    speaker._async_deliver_direct = direct
    speaker._async_deliver_via_recorder = recorder

    await speaker._async_deliver(b"\x55" * 320)
    assert speaker._route == ROUTE_DIRECT


async def test_error_names_every_route_that_was_tried() -> None:
    """If nothing works the user gets told what was attempted and why."""
    speaker = make_speaker(0)

    async def direct(alaw: bytes) -> None:
        raise DvripError("login failed: Username or password is incorrect", 106)

    async def recorder(alaw: bytes) -> None:
        raise DvripError("OPTalk claim failed: Request not permitted", 103)

    speaker._async_deliver_direct = direct
    speaker._async_deliver_via_recorder = recorder

    with pytest.raises(HomeAssistantError) as excinfo:
        await speaker._async_deliver(b"\x55" * 320)

    message = str(excinfo.value)
    assert "Driveway" in message
    assert "direct: login failed" in message
    assert "channel: OPTalk claim failed" in message
    assert speaker._route is None


async def test_direct_route_uses_camera_then_recorder_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The camera's own username is used; the password falls back to the NVR's."""
    speaker = make_speaker(0)
    built: dict[str, Any] = {}

    clients: list[TalkClient] = []

    def build(**kwargs: Any) -> TalkClient:
        built.update(kwargs)
        clients.append(TalkClient(**kwargs))
        return clients[-1]

    monkeypatch.setattr("custom_components.xmeye.media_player.DvripClient", build)
    await speaker._async_deliver_direct(b"\x55" * 320)
    built["talk_channel"] = clients[0].claims[0]
    built["sent"] = clients[0].sent
    built["closed"] = clients[0].closed

    assert built["host"] == "192.168.1.50"
    assert built["port"] == 34567
    assert built["username"] == "camuser"  # from the recorder's camera table
    assert built["password"] == "nvrpass"  # masked on read, so the NVR's is used
    # A direct session talks to the camera's own audio-out, not a channel.
    assert built["talk_channel"] is None
    assert built["sent"] == 320
    assert built["closed"] is True


async def test_recorder_speaker_plays_every_time() -> None:
    """The recorder refuses a second sound on a connection, so each gets one."""
    coordinator = FakeCoordinator([ANALOG_CHANNEL])
    speaker = XmeyeDeviceSpeaker(coordinator)
    for _ in range(3):
        await speaker._async_deliver(b"\x55" * 320)
    assert len(coordinator.clients) == 3
    assert all(c.claims == [None] and c.sent == 320 for c in coordinator.clients)
    assert all(c.closed for c in coordinator.clients)


async def test_camera_speaker_through_the_recorder_plays_every_time() -> None:
    coordinator = FakeCoordinator([ANALOG_CHANNEL])
    speaker = XmeyeCameraSpeaker(coordinator, 1)
    for _ in range(2):
        await speaker._async_deliver(b"\x55" * 320)
    assert [c.claims for c in coordinator.clients] == [[1], [1]]
    assert speaker._route == ROUTE_CHANNEL


async def test_connection_is_closed_when_talking_fails() -> None:
    coordinator = FakeCoordinator([ANALOG_CHANNEL])
    speaker = XmeyeDeviceSpeaker(coordinator)
    client = TalkClient()

    async def refuse(channel: int | None = None) -> None:
        raise DvripError("OPTalk claim failed: Request not permitted", 103)

    client.start_talk = refuse
    with pytest.raises(DvripError):
        await speaker._async_talk(client, b"\x55" * 320, None)
    assert client.closed


@pytest.mark.parametrize(
    ("mode", "camera_talk", "expected"),
    [
        ("ip_cameras", False, ["speaker", "speaker_0"]),
        ("ip_cameras", True, ["speaker", "speaker_0", "speaker_1"]),
        ("all", False, ["speaker", "speaker_0", "speaker_1"]),
        ("none", True, ["speaker"]),
    ],
)
async def test_which_cameras_get_a_speaker(
    mode: str, camera_talk: bool, expected: list[str]
) -> None:
    empty = {**ANALOG_CHANNEL, "channel": 2, "type": "empty", "title": ""}
    coordinator = FakeCoordinator([IP_CAMERA, ANALOG_CHANNEL, empty])
    coordinator.camera_talk = camera_talk
    entry = type("Entry", (), {"runtime_data": coordinator, "options": {}})()
    entry.options = {"camera_speakers": mode}
    coordinator.config_entry.options = entry.options
    added: list[Any] = []
    await async_setup_entry(None, entry, added.extend)
    assert [e.unique_id.removeprefix("entry123_") for e in added] == expected


def test_camera_speaker_is_on_the_camera_device() -> None:
    info = fields(make_speaker(1).device_info)
    assert info["identifiers"] == {("xmeye", "entry123_channel_1")}
    assert info["name"] == "Garage"
    assert {k: info[k] for k in recorder_link()} == recorder_link()


async def test_stopping_before_the_sound_starts_plays_nothing() -> None:
    coordinator = FakeCoordinator([IP_CAMERA])
    speaker = XmeyeCameraSpeaker(coordinator, 0)
    speaker._cancel.set()
    tried: list[str] = []

    async def deliver(alaw: bytes) -> None:
        tried.append("route")

    speaker._async_deliver_direct = deliver
    speaker._async_deliver_via_recorder = deliver
    await speaker._async_deliver(b"\x55" * 320)
    assert tried == []

    client = TalkClient()
    await speaker._async_talk(client, b"\x55" * 320, None)
    assert client.claims == [] and client.closed


async def test_a_route_stopped_halfway_is_not_remembered() -> None:
    speaker = make_speaker(0)

    async def direct(alaw: bytes) -> None:
        raise DvripError("cannot connect")

    async def recorder(alaw: bytes) -> None:
        speaker._cancel.set()  # stopped while playing

    speaker._async_deliver_direct = direct
    speaker._async_deliver_via_recorder = recorder
    await speaker._async_deliver(b"\x55" * 320)
    assert speaker._route is None

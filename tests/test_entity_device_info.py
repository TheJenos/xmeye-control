"""Tests for the shared entity base's DeviceInfo construction.

These need Home Assistant importable, so they skip when it is not installed.
No real device or socket is involved.
"""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye import entity
from custom_components.xmeye.entity import (
    XmeyeChannelEntity,
    XmeyeEntity,
    channel_device_id,
    channel_from_device_id,
)

from .conftest import fields, recorder_link


class FakeEntry:
    entry_id = "entry123"


class FakeData:
    def __init__(self, system_info: dict[str, Any]) -> None:
        self.system_info = system_info

    def camera(self, channel: int) -> dict[str, Any]:
        return {"channel": channel, "title": "Front" if channel == 0 else ""}


class FakeCoordinator:
    host = "192.168.1.2"
    device_name = "NVR"
    recorder_device_id = "recorder1"

    def __init__(self, system_info: dict[str, Any]) -> None:
        self.config_entry = FakeEntry()
        self.data = FakeData(system_info)


def test_non_string_system_info_fields_are_coerced_to_strings() -> None:
    """The device registry warns on (and will reject) non-string fields.

    Some firmware reports DeviceType etc. as a raw number rather than text.
    """
    coordinator = FakeCoordinator(
        {"DeviceType": 1234, "SoftWareVersion": 5, "HardWare": 6, "SerialNo": 789}
    )
    info = fields(XmeyeEntity(coordinator, "test").device_info)

    assert info["model"] == "1234"
    assert info["sw_version"] == "5"
    assert info["hw_version"] == "6"
    assert info["serial_number"] == "789"


def test_missing_system_info_fields_stay_none() -> None:
    """A field the device never reported must stay unset, not become "None"."""
    info = fields(XmeyeEntity(FakeCoordinator({}), "test").device_info)

    for key in ("model", "sw_version", "hw_version", "serial_number"):
        assert info.get(key) is None


def test_already_string_fields_pass_through_unchanged() -> None:
    coordinator = FakeCoordinator({"DeviceType": "NVR8-4080", "SerialNo": "ABC123"})
    info = fields(XmeyeEntity(coordinator, "test").device_info)

    assert info["model"] == "NVR8-4080"
    assert info["serial_number"] == "ABC123"


def test_each_camera_has_a_device_of_its_own() -> None:
    coordinator = FakeCoordinator({"DeviceType": "NVR8-4080"})
    front = fields(XmeyeChannelEntity(coordinator, 0, "test").device_info)
    assert front["identifiers"] == {("xmeye", "entry123_channel_0")}
    assert front["name"] == "Front"
    assert {k: front[k] for k in recorder_link()} == recorder_link()
    assert "via_device" not in front or "via_device_id" not in front
    unnamed = fields(XmeyeChannelEntity(coordinator, 4, "test").device_info)
    assert unnamed["name"] == "Channel 5"


def test_camera_device_identifiers_lead_back_to_their_channel() -> None:
    for channel in (0, 7, 12):
        identifier = channel_device_id("entry123", channel)
        assert channel_from_device_id("entry123", identifier) == channel
    assert channel_from_device_id("entry123", "entry123") is None
    assert channel_from_device_id("entry123", "other_channel_1") is None
    assert channel_from_device_id("entry123", "entry123_channel_x") is None


@pytest.mark.parametrize(
    ("by_id", "device_id", "expected"),
    [
        (True, "recorder1", {"via_device_id": "recorder1"}),
        # Better no link than one this Home Assistant refuses.
        (True, None, {}),
        (False, "recorder1", {"via_device": ("xmeye", "entry123")}),
    ],
)
def test_cameras_point_at_the_recorder_the_way_home_assistant_wants(
    monkeypatch: pytest.MonkeyPatch,
    by_id: bool,
    device_id: str | None,
    expected: dict[str, Any],
) -> None:
    monkeypatch.setattr(entity, "VIA_DEVICE_ID", by_id)
    coordinator = FakeCoordinator({})
    coordinator.recorder_device_id = device_id
    assert entity.via_recorder(coordinator) == expected


def test_a_device_is_found_with_either_lookup() -> None:
    device = object()
    calls: list[Any] = []

    class Old:
        def async_get_device(self, *, identifiers: set) -> Any:
            calls.append(("old", identifiers))
            return device

    class New(Old):
        def async_get_device_by_identifier(self, identifier: Any, entry_id: str) -> Any:
            calls.append(("new", identifier, entry_id))
            return device

    assert entity.find_device(Old(), "entry123", ("xmeye", "a")) is device
    assert entity.find_device(New(), "entry123", ("xmeye", "a")) is device
    assert calls == [("old", {("xmeye", "a")}), ("new", ("xmeye", "a"), "entry123")]

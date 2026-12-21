"""Shared entity base for the XMEye integration."""

from __future__ import annotations

import dataclasses
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import XmeyeCoordinator


def _takes_via_device_id() -> bool:
    """Whether this Home Assistant names a device's hub by device id.

    Newer versions want ``via_device_id`` and refuse to add some entities that
    give ``via_device``; older ones only know ``via_device``.
    """
    if dataclasses.is_dataclass(DeviceInfo):
        return any(f.name == "via_device_id" for f in dataclasses.fields(DeviceInfo))
    return "via_device_id" in getattr(DeviceInfo, "__annotations__", {})


VIA_DEVICE_ID = _takes_via_device_id()


def via_recorder(coordinator: XmeyeCoordinator) -> dict[str, Any]:
    """Return the device info that connects a camera through its recorder."""
    if VIA_DEVICE_ID:
        device_id = coordinator.recorder_device_id
        return {"via_device_id": device_id} if device_id else {}
    return {"via_device": (DOMAIN, coordinator.config_entry.entry_id)}


def find_device(devices: Any, entry_id: str, identifier: tuple[str, str]) -> Any:
    """Return this entry's device with ``identifier``, if there is one.

    Newer Home Assistant versions deprecate looking a device up without naming
    its config entry, so use their lookup where there is one.
    """
    if lookup := getattr(devices, "async_get_device_by_identifier", None):
        return lookup(identifier, entry_id)
    return devices.async_get_device(identifiers={identifier})


class XmeyeEntity(CoordinatorEntity[XmeyeCoordinator]):
    """Base entity tied to the device as a whole."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: XmeyeCoordinator, key: str) -> None:
        """Initialise with a key that makes the entity unique within the device."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        info = coordinator.data.system_info if coordinator.data else {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=coordinator.device_name,
            manufacturer=MANUFACTURER,
            model=_as_str(info.get("DeviceType")),
            sw_version=_as_str(info.get("SoftWareVersion")),
            hw_version=_as_str(info.get("HardWare")),
            serial_number=_as_str(info.get("SerialNo")),
            configuration_url=f"http://{coordinator.host}",
        )


def _as_str(value: Any) -> str | None:
    """Coerce a device-reported field to the string DeviceInfo requires.

    Firmware variants are inconsistent about whether fields like DeviceType
    come back as a string or a raw number; the device registry has started
    warning (and will eventually reject) anything that isn't a plain string.
    """
    if value is None:
        return None
    return str(value)


def channel_device_id(entry_id: str, channel: int) -> str:
    """Return the identifier of the device that stands for one camera."""
    return f"{entry_id}_channel_{channel}"


def channel_from_device_id(entry_id: str, identifier: str) -> int | None:
    """Return the channel a camera's device identifier stands for, if any."""
    prefix = channel_device_id(entry_id, 0)[:-1]
    rest = identifier.removeprefix(prefix)
    return int(rest) if rest != identifier and rest.isdigit() else None


class XmeyeChannelEntity(XmeyeEntity):
    """Base entity scoped to one channel, on a device of that camera's own."""

    def __init__(self, coordinator: XmeyeCoordinator, channel: int, key: str) -> None:
        """Initialise for ``channel``."""
        super().__init__(coordinator, f"{key}_{channel}")
        self._channel = channel
        entry_id = coordinator.config_entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, channel_device_id(entry_id, channel))},
            name=self.channel_title,
            manufacturer=MANUFACTURER,
            model="Camera",
            **via_recorder(coordinator),
        )

    @property
    def channel_data(self) -> dict[str, Any]:
        """The latest polled state for this channel."""
        return self.coordinator.data.camera(self._channel)

    @property
    def available(self) -> bool:
        """Unavailable once this channel has no camera attached or reachable.

        Subclasses whose whole purpose is to report that fact (e.g. the
        "online" connectivity sensor) override this back to the coordinator's
        plain availability, since gating it on ``online`` would hide the very
        state they exist to show.
        """
        return super().available and bool(self.channel_data.get("online"))

    @property
    def channel_title(self) -> str:
        """The device-configured channel name, or a positional fallback."""
        title = self.channel_data.get("title")
        if isinstance(title, str) and title:
            return title
        return f"Channel {self._channel + 1}"

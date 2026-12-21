"""Shared entity base for the XMEye integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import XmeyeCoordinator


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
            via_device=(DOMAIN, entry_id),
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

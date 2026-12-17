"""Per-channel binary sensors for the XMEye integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_SKIP_EMPTY_CHANNELS, DETECT_LABELS
from .coordinator import XmeyeConfigEntry, XmeyeCoordinator
from .detection import MotionDetection
from .entity import XmeyeChannelEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: XmeyeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up recording and connectivity sensors per channel."""
    coordinator = entry.runtime_data
    skip_empty = entry.options.get(CONF_SKIP_EMPTY_CHANNELS, True)
    entities: list[XmeyeChannelEntity] = []
    for cam in coordinator.data.cameras:
        if skip_empty and cam["type"] == "empty":
            continue
        entities.append(XmeyeRecordingSensor(coordinator, cam["channel"]))
        entities.append(XmeyeOnlineSensor(coordinator, cam["channel"]))
        entities.append(XmeyeMotionSensor(coordinator, cam["channel"]))
        if (detection := coordinator.detection) is not None:
            entities.extend(
                XmeyeDetectionSensor(coordinator, detection, cam["channel"], label)
                for label in DETECT_LABELS
            )
    async_add_entities(entities)


class XmeyeRecordingSensor(XmeyeChannelEntity, BinarySensorEntity):
    """On while the device is recording this channel."""

    _attr_translation_key = "recording"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: XmeyeCoordinator, channel: int) -> None:
        """Initialise for ``channel``."""
        super().__init__(coordinator, channel, "recording")
        self._attr_translation_placeholders = {"channel": self.channel_title}

    @property
    def is_on(self) -> bool:
        """Whether this channel is being recorded."""
        return bool(self.channel_data.get("recording"))


class XmeyeOnlineSensor(XmeyeChannelEntity, BinarySensorEntity):
    """On while the channel is carrying a video signal."""

    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: XmeyeCoordinator, channel: int) -> None:
        """Initialise for ``channel``."""
        super().__init__(coordinator, channel, "online")
        self._attr_translation_placeholders = {"channel": self.channel_title}

    @property
    def available(self) -> bool:
        """Stay available regardless of signal — that's what this reports."""
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        """Whether the channel currently has a signal."""
        return bool(self.channel_data.get("online"))


class XmeyeMotionSensor(XmeyeChannelEntity, BinarySensorEntity):
    """On while the device reports an active alert (motion, AI detection, ...) here.

    Unlike the other channel sensors, this is not read from the poll cycle:
    the device pushes alarm events unprompted, and the coordinator applies
    them to its data as they arrive (see ``XmeyeCoordinator._handle_alarm_event``).
    Which events fire, and their exact ``Event`` name, varies by firmware — the
    raw name is exposed as an attribute rather than filtered, since we cannot
    predict it across every Xiongmai variant.
    """

    _attr_translation_key = "alarm"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, coordinator: XmeyeCoordinator, channel: int) -> None:
        """Initialise for ``channel``."""
        super().__init__(coordinator, channel, "alarm")
        self._attr_translation_placeholders = {"channel": self.channel_title}

    @property
    def _alarm(self) -> dict[str, Any]:
        """This channel's latest alarm event, or an empty mapping."""
        return self.coordinator.data.motion.get(self._channel, {})

    @property
    def is_on(self) -> bool:
        """Whether the most recent alarm event for this channel is still active."""
        return bool(self._alarm.get("active"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the raw event name the device reported."""
        return {"channel": self._channel, "event": self._alarm.get("event")}


class XmeyeDetectionSensor(XmeyeChannelEntity, BinarySensorEntity):
    """On for a while after Mirage saw a person or vehicle on this channel.

    Off only means that nothing was recognised. The alarm sensor remains the
    one that reports motion, so a miss here never hides an alarm.
    """

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    def __init__(
        self,
        coordinator: XmeyeCoordinator,
        detection: MotionDetection,
        channel: int,
        label: str,
    ) -> None:
        """Initialise for ``label`` on ``channel``."""
        super().__init__(coordinator, channel, f"detected_{label}")
        self._detection = detection
        self._label = label
        self._attr_translation_key = f"detected_{label}"
        self._attr_translation_placeholders = {"channel": self.channel_title}

    @property
    def is_on(self) -> bool:
        """Whether one was seen recently."""
        return self._detection.confidence(self._channel, self._label) is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose how certain the detection is, to help choose the cutoff."""
        return {
            "channel": self._channel,
            "confidence": self._detection.confidence(self._channel, self._label),
        }

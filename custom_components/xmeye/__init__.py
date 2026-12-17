"""The XMEye (Xiongmai / Sofia DVRIP) integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DESCRIPTION_INTERVAL,
    CONF_DETECTION,
    CONF_DETECTION_THRESHOLD,
    CONF_SEEN_CHANNELS,
    DEFAULT_DESCRIPTION_INTERVAL,
    DEFAULT_DETECTION_THRESHOLD,
    DOMAIN,
)
from .coordinator import XmeyeConfigEntry, XmeyeCoordinator
from .detection import MotionDetection
from .mirage import async_get_detector
from .playback import async_remove_leftovers
from .services import async_register_services
from .views import XmeyeRecordingView

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up what all recorders share."""
    await async_remove_leftovers(hass)
    hass.http.register_view(XmeyeRecordingView(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: XmeyeConfigEntry) -> bool:
    """Set up XMEye from a config entry."""
    coordinator = XmeyeCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    @callback
    def remember_channels() -> None:
        """Store which channels have shown video, so they stay known.

        Once set up, this also reloads the entry, which adds the entities of a
        camera that was plugged in later.
        """
        seen = sorted(coordinator.client.seen_channels)
        if seen != entry.data.get(CONF_SEEN_CHANNELS, []):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_SEEN_CHANNELS: seen}
            )

    # Before the listener below, as these channels are about to be set up.
    remember_channels()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    entry.async_on_unload(coordinator.async_add_listener(remember_channels))

    if entry.options.get(CONF_DETECTION, False):
        _async_setup_detection(hass, entry)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_services(hass)
    return True


def _async_setup_detection(hass: HomeAssistant, entry: XmeyeConfigEntry) -> None:
    """Check snapshots for people and vehicles when motion is reported."""
    detection = MotionDetection(
        hass,
        entry.runtime_data,
        async_get_detector(hass),
        entry.options.get(CONF_DETECTION_THRESHOLD, DEFAULT_DETECTION_THRESHOLD),
        entry.options.get(CONF_DESCRIPTION_INTERVAL, DEFAULT_DESCRIPTION_INTERVAL),
    )
    entry.runtime_data.detection = detection
    entry.async_on_unload(detection.async_shutdown)
    # The first start installs and downloads Mirage; setup must not wait for it.
    entry.async_create_background_task(
        hass, detection.async_run(), "xmeye descriptions"
    )


async def async_unload_entry(hass: HomeAssistant, entry: XmeyeConfigEntry) -> bool:
    """Unload a config entry and close its connection."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        if entry.runtime_data.playback is not None:
            await entry.runtime_data.playback.async_close()
        await entry.runtime_data.client.close()
    return unloaded


async def _async_update_listener(hass: HomeAssistant, entry: XmeyeConfigEntry) -> None:
    """Reload when options change; most of them affect entity creation."""
    await hass.config_entries.async_reload(entry.entry_id)

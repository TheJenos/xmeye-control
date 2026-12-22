"""The XMEye (Xiongmai / Sofia DVRIP) integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_DESCRIPTION_INTERVAL,
    CONF_DETECTION,
    CONF_DETECTION_INTERVAL,
    CONF_DETECTION_THRESHOLD,
    CONF_SEEN_CHANNELS,
    CONF_SKIP_EMPTY_CHANNELS,
    DEFAULT_DESCRIPTION_INTERVAL,
    DEFAULT_DETECTION_INTERVAL,
    DEFAULT_DETECTION_THRESHOLD,
    DOMAIN,
    MANUFACTURER,
)
from .coordinator import XmeyeConfigEntry, XmeyeCoordinator
from .detection import MotionDetection
from .entity import channel_device_id, channel_from_device_id, find_device
from .mirage import async_get_detector
from .panel import async_setup_panel, async_show_panel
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
    await async_setup_panel(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: XmeyeConfigEntry) -> bool:
    """Set up XMEye from a config entry."""
    # First, so that the page is there even while the recorder is not.
    await async_show_panel(hass)
    coordinator = XmeyeCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    # Versions before 2.4.1 kept no record of which slots have had a camera.
    seen_known = CONF_SEEN_CHANNELS in entry.data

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

    # Cameras are devices of their own, connected through the recorder, which
    # has to exist before them.
    devices = dr.async_get(hass)
    recorder = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.entry_id)},
        name=coordinator.device_name,
        manufacturer=MANUFACTURER,
    )
    coordinator.recorder_device_id = recorder.id
    known = {d.id for d in dr.async_entries_for_config_entry(devices, entry.entry_id)}

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_services(hass)
    if seen_known:
        _async_remove_unused_channels(hass, entry)

    if recorder.area_id:
        # A new camera starts out where the recorder is, like its entities did
        # before cameras had devices of their own.
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
            if (
                device.id not in known
                and device.via_device_id == recorder.id
                and device.area_id is None
            ):
                devices.async_update_device(device.id, area_id=recorder.area_id)
    return True


@callback
def _async_remove_unused_channels(hass: HomeAssistant, entry: XmeyeConfigEntry) -> None:
    """Remove what earlier versions made for slots that never had a camera.

    Such entities are no longer set up, so they would stay unavailable for good.
    A slot that has shown video keeps its entities, even while it is empty, and
    nothing is removed unless the recorder answered every question about its
    slots.
    """
    coordinator = entry.runtime_data
    skip_empty = entry.options.get(CONF_SKIP_EMPTY_CHANNELS, True)
    if (
        not skip_empty
        or coordinator.data is None
        or not coordinator.client.channels_complete
    ):
        return
    unused = {
        cam["channel"]
        for cam in coordinator.data.cameras
        if cam["type"] == "empty"
        and cam["channel"] not in coordinator.client.seen_channels
    }
    if not unused:
        return
    entities = er.async_get(hass)
    prefix = f"{entry.entry_id}_"
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        key = entity.unique_id.removeprefix(prefix)
        channel = key.rpartition("_")[2]
        if key != entity.unique_id and channel.isdigit() and int(channel) in unused:
            entities.async_remove(entity.entity_id)
    devices = dr.async_get(hass)
    for channel in unused:
        identifier = (DOMAIN, channel_device_id(entry.entry_id, channel))
        if device := find_device(devices, entry.entry_id, identifier):
            devices.async_remove_device(device.id)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: XmeyeConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing the device of a camera that is gone, not the recorder's.

    The slot is forgotten too, so it is not set up again while it stays empty.
    """
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        channel = channel_from_device_id(entry.entry_id, identifier)
        if channel is None:
            return False
        coordinator = entry.runtime_data
        camera = coordinator.data.camera(channel) if coordinator.data else {}
        if camera.get("type", "empty") != "empty" and camera.get("online"):
            return False
        seen = coordinator.client.seen_channels
        if channel in seen:
            seen.discard(channel)
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_SEEN_CHANNELS: sorted(seen)}
            )
        return True
    return True


def _async_setup_detection(hass: HomeAssistant, entry: XmeyeConfigEntry) -> None:
    """Check snapshots for people and vehicles, on motion and on a timer."""
    detection = MotionDetection(
        hass,
        entry.runtime_data,
        async_get_detector(hass),
        entry.options.get(CONF_DETECTION_THRESHOLD, DEFAULT_DETECTION_THRESHOLD),
        entry.options.get(CONF_DESCRIPTION_INTERVAL, DEFAULT_DESCRIPTION_INTERVAL),
        entry.options.get(CONF_DETECTION_INTERVAL, DEFAULT_DETECTION_INTERVAL),
    )
    entry.runtime_data.detection = detection
    entry.async_on_unload(detection.async_shutdown)
    # The first start installs and downloads Mirage; setup must not wait for it.
    entry.async_create_background_task(
        hass, detection.async_run(), "xmeye descriptions"
    )
    entry.async_create_background_task(
        hass, detection.async_watch(), "xmeye person and vehicle checks"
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

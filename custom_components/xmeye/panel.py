"""The page in the sidebar: live cameras, and recordings on a timeline.

The page itself is ``frontend/panel.js``. It gets everything that is an entity
from Home Assistant; the commands here add which entities belong to which camera,
and the recordings.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import inspect
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import XmeyeConfigEntry, XmeyeCoordinator
from .dvrip import DvripError
from .media_source import TIME_FORMAT, piece_end, recording_span
from .playback import PlaybackError, async_start_playback
from .views import async_generate_recording_url

_LOGGER = logging.getLogger(__name__)

URL_PATH = DOMAIN
_STATIC_URL = "/xmeye_static"
# Named after its version, so that it can be cached for good.
_PLAYER = "hls-1.6.15.light.js"
_REGISTERED = f"{DOMAIN}_panel"

# Video can only start at a key frame, so it is requested from a little before the
# time that was picked. The page skips what that adds.
LEAD = timedelta(seconds=3)

# What the page shows of a camera: its name there, and the platform and key of the
# entity it comes from.
_ENTITIES = {
    "camera": ("camera", "camera"),
    "online": ("binary_sensor", "online"),
    "recording": ("binary_sensor", "recording"),
    "alarm": ("binary_sensor", "alarm"),
    "person": ("binary_sensor", "detected_person"),
    "vehicle": ("binary_sensor", "detected_vehicle"),
    "description": ("sensor", "description"),
}


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Serve the page's files and answer what it asks."""
    folder = Path(__file__).parent / "frontend"
    # These addresses stay the same with every version, so that a page that was
    # open during an update still finds the player.
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                f"{_STATIC_URL}/{name}", str(folder / name), cache_headers=cache
            )
            for name, cache in (("panel.js", False), (_PLAYER, True))
        ]
    )
    websocket_api.async_register_command(hass, ws_cameras)
    websocket_api.async_register_command(hass, ws_recordings)
    websocket_api.async_register_command(hass, ws_play)

    @callback
    def entry_changed(_change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if entry.domain == DOMAIN:
            async_hide_unused_panel(hass)

    # A recorder that is off is not unloaded when it gets disabled, but this comes.
    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, entry_changed)


async def async_show_panel(hass: HomeAssistant) -> None:
    """Put the page in the sidebar, unless it is there."""
    if hass.data.get(_REGISTERED):
        return
    hass.data[_REGISTERED] = True
    integration = await async_get_integration(hass, DOMAIN)
    options: dict[str, Any] = {}
    register = panel_custom.async_register_panel
    if "handle_safe_area" in inspect.signature(register).parameters:
        # The page keeps clear of notches itself. Older versions leave it to the
        # page anyway.
        options["handle_safe_area"] = True
    try:
        await register(
            hass,
            frontend_url_path=URL_PATH,
            webcomponent_name="xmeye-panel",
            sidebar_title="XMEye",
            sidebar_icon="mdi:cctv",
            # The version keeps browsers from using the page of an earlier one.
            module_url=f"{_STATIC_URL}/panel.js?v={integration.version}",
            **options,
        )
    except ValueError as err:
        # Something else uses this address; the rest works without the page.
        _LOGGER.warning("Could not add the XMEye page: %s", err)
        hass.data[_REGISTERED] = False


@callback
def async_hide_unused_panel(hass: HomeAssistant) -> None:
    """Take the page out of the sidebar once no recorder is in use."""
    if hass.config_entries.async_entries(DOMAIN, include_disabled=False):
        return
    if hass.data.pop(_REGISTERED, False):
        frontend.async_remove_panel(hass, URL_PATH)


@websocket_api.websocket_command({vol.Required("type"): "xmeye/cameras"})
@callback
def ws_cameras(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List the recorders, their cameras and the entities of those."""
    connection.send_result(
        msg["id"],
        {
            "recorders": [
                _recorder(hass, connection, entry)
                for entry in hass.config_entries.async_entries(DOMAIN)
                if entry.disabled_by is None
            ]
        },
    )


def _recorder(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    entry: XmeyeConfigEntry,
) -> dict[str, Any]:
    if entry.state is not ConfigEntryState.LOADED:
        return {
            "entry_id": entry.entry_id,
            "name": entry.title,
            "available": False,
            "cameras": [],
        }
    coordinator = entry.runtime_data
    devices = dr.async_get(hass)
    recorder = devices.async_get(coordinator.recorder_device_id or "")
    cameras = []
    for channel in sorted(cam["channel"] for cam in coordinator.data.cameras):
        entities = _entities(hass, entry.entry_id, channel)
        camera = entities.get("camera")
        if camera is None or not _may_see(connection, camera.entity_id):
            continue
        device = devices.async_get(camera.device_id or "")
        cameras.append(
            {
                "channel": channel,
                "name": _device_name(device) or f"Channel {channel + 1}",
                "entities": {
                    name: entity.entity_id for name, entity in entities.items()
                },
            }
        )
    return {
        "entry_id": entry.entry_id,
        "name": _device_name(recorder) or coordinator.device_name,
        "available": True,
        "cameras": cameras,
    }


def _device_name(device: dr.DeviceEntry | None) -> str | None:
    return (device.name_by_user or device.name) if device else None


def _entities(
    hass: HomeAssistant, entry_id: str, channel: int
) -> dict[str, er.RegistryEntry]:
    """Return a camera's entities that exist and are in use."""
    registry = er.async_get(hass)
    found = {}
    for name, (platform, key) in _ENTITIES.items():
        unique_id = f"{entry_id}_{key}_{channel}"
        entity_id = registry.async_get_entity_id(platform, DOMAIN, unique_id)
        entity = registry.async_get(entity_id) if entity_id else None
        if entity is not None and entity.disabled_by is None:
            found[name] = entity
    return found


def _may_see(connection: websocket_api.ActiveConnection, entity_id: str) -> bool:
    return connection.user.permissions.check_entity(entity_id, POLICY_READ)


def _camera(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> XmeyeCoordinator | None:
    """Return the recorder of the camera asked about, or answer with an error."""
    entry: XmeyeConfigEntry | None = hass.config_entries.async_get_entry(
        msg["entry_id"]
    )
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "No such camera")
        return None
    if entry.state is not ConfigEntryState.LOADED:
        connection.send_error(
            msg["id"], "not_available", f"{entry.title} is not available right now"
        )
        return None
    camera = _entities(hass, entry.entry_id, msg["channel"]).get("camera")
    if camera is None or not _may_see(connection, camera.entity_id):
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "No such camera")
        return None
    return entry.runtime_data


def _parse(value: Any, time_format: str) -> datetime:
    try:
        time = datetime.strptime(value, time_format)  # noqa: DTZ007
    except (TypeError, ValueError) as err:
        raise vol.Invalid(f"expected a time like {time_format}") from err
    # What recorders can store; it also keeps the arithmetic within bounds.
    if not 2000 <= time.year < 2064:
        raise vol.Invalid("there are no recordings from this year")
    return time


def _time(value: Any) -> datetime:
    """Validate a time by the recorder's clock."""
    return _parse(value, TIME_FORMAT)


def _day(value: Any) -> datetime:
    """Validate a day by the recorder's clock."""
    return _parse(value, "%Y-%m-%d")


async def _search(
    coordinator: XmeyeCoordinator, channel: int, day: datetime
) -> list[dict[str, Any]]:
    """Return the files a recorder has of a camera for one day."""
    client = await coordinator.async_ensure_connected()
    return await client.search_recordings(
        channel, start=f"{day:%Y-%m-%d} 00:00:00", end=f"{day:%Y-%m-%d} 23:59:59"
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "xmeye/recordings",
        vol.Required("entry_id"): str,
        vol.Required("channel"): int,
        vol.Required("day"): _day,
    }
)
@websocket_api.async_response
async def ws_recordings(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List what a recorder has of a camera for one day.

    Times are by the recorder's clock, and end with the day; a file can have begun
    on the day before. The start and end of the day are given in UTC as well, to
    look up what sensors saw meanwhile.
    """
    if (coordinator := _camera(hass, connection, msg)) is None:
        return
    day: datetime = msg["day"]
    next_day = day + timedelta(days=1)
    try:
        files = await _search(coordinator, msg["channel"], day)
    except DvripError as err:
        connection.send_error(msg["id"], "recorder_error", str(err))
        return
    recordings = [
        {
            "file": file["FileName"],
            "start": span[0].strftime(TIME_FORMAT),
            "end": span[1].strftime(TIME_FORMAT),
            "file_start": span[2].strftime(TIME_FORMAT),
        }
        for file in files
        if (span := recording_span(file, day)) is not None
    ]
    recordings.sort(key=lambda recording: (recording["start"], recording["end"]))
    zone = dt_util.get_default_time_zone()
    connection.send_result(
        msg["id"],
        {
            "recordings": recordings,
            "day_start": dt_util.as_utc(day.replace(tzinfo=zone)).isoformat(),
            "day_end": dt_util.as_utc(next_day.replace(tzinfo=zone)).isoformat(),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "xmeye/play",
        vol.Required("entry_id"): str,
        vol.Required("channel"): int,
        vol.Required("file"): str,
        vol.Required("start"): _time,
        vol.Required("end"): _time,
        vol.Required("time"): _time,
    }
)
@websocket_api.async_response
async def ws_play(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Play a recording from a given time on, for a few minutes.

    Starting right there means the player never has to wait for the recorder to
    send what comes before. The answer tells which time the video starts at, which
    is a key frame close to the one asked for, and where the next piece begins.
    ``start`` and ``end`` are those of the file.
    """
    if (coordinator := _camera(hass, connection, msg)) is None:
        return
    start, end, time = msg["start"], msg["end"], msg["time"]
    if not start <= time < end:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            "The recording does not include this time",
        )
        return
    if not connection.user.permissions.access_all_entities(POLICY_READ):
        # A file name does not tell reliably which camera it belongs to.
        try:
            files = await _search(coordinator, msg["channel"], time)
        except DvripError as err:
            connection.send_error(msg["id"], "recorder_error", str(err))
            return
        if msg["file"] not in {file.get("FileName") for file in files}:
            connection.send_error(
                msg["id"], websocket_api.ERR_NOT_FOUND, "No such recording"
            )
            return
    stop = piece_end(time, end)
    try:
        playback = await async_start_playback(
            hass, coordinator, msg["file"], max(time - LEAD, start), stop
        )
        # Before that, neither the exact start nor whether it works is known.
        await playback.async_wait_started(None)
    except PlaybackError as err:
        connection.send_error(msg["id"], "playback_failed", str(err))
        return
    connection.send_result(
        msg["id"],
        {
            "url": async_generate_recording_url(msg["entry_id"], playback.token),
            "start": playback.video_start.strftime(TIME_FORMAT),
            "end": stop.strftime(TIME_FORMAT),
        },
    )

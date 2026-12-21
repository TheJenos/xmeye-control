"""Connection management and polling for an XMEye device."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import shlex
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from homeassistant.components.ffmpeg import async_get_image
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SCAN_INTERVAL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_RTSP_PORT,
    CONF_RTSP_TEMPLATE,
    CONF_SEEN_CHANNELS,
    CONF_STREAM,
    DEFAULT_PORT,
    DEFAULT_RTSP_PORT,
    DEFAULT_RTSP_TEMPLATE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STREAM,
    DEFAULT_TIMEOUT,
    DEFAULT_USERNAME,
    DOMAIN,
)
from .dvrip import (
    DvripAuthError,
    DvripClient,
    DvripConnectionError,
    DvripError,
    safe_call,
)

if TYPE_CHECKING:
    from .detection import MotionDetection
    from .playback import RecordingPlayback

_LOGGER = logging.getLogger(__name__)

type XmeyeConfigEntry = ConfigEntry[XmeyeCoordinator]


@dataclass(slots=True)
class XmeyeData:
    """A single poll's worth of device state."""

    cameras: list[dict[str, Any]] = field(default_factory=list)
    system_info: dict[str, Any] = field(default_factory=dict)
    storage: list[dict[str, Any]] = field(default_factory=list)
    alarm: dict[str, Any] = field(default_factory=dict)
    # Pushed by the device between polls (see XmeyeCoordinator._handle_alarm_event),
    # so it is carried forward across polls rather than rebuilt from one.
    motion: dict[int, dict[str, Any]] = field(default_factory=dict)

    def camera(self, channel: int) -> dict[str, Any]:
        """Return the state of one channel, or an empty mapping."""
        for cam in self.cameras:
            if cam["channel"] == channel:
                return cam
        return {}


class XmeyeCoordinator(DataUpdateCoordinator[XmeyeData]):
    """Owns the DVRIP connection and keeps device state fresh.

    A single TCP session is shared by every entity: the protocol serialises
    request/reply by arrival order, so one connection with an internal lock is
    both simpler and kinder to the device than a socket per entity. Talking and
    recordings are the exceptions; see create_client().
    """

    config_entry: XmeyeConfigEntry

    # Set when person and vehicle detection is switched on in the options.
    detection: MotionDetection | None = None
    # The recording being watched, if any.
    playback: RecordingPlayback | None = None
    # Whether the recorder says it can send sound to its cameras, and whether it
    # has answered that yet.
    camera_talk: bool = False
    _camera_talk_known: bool = False
    # The recorder's own device, which cameras are connected through.
    recorder_device_id: str | None = None

    def __init__(self, hass: HomeAssistant, entry: XmeyeConfigEntry) -> None:
        """Initialise the coordinator from a config entry."""
        self.host: str = entry.data[CONF_HOST]
        self.port: int = entry.data.get(CONF_PORT, DEFAULT_PORT)
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)

        self._username: str = entry.data.get(CONF_USERNAME, "admin")
        self._password: str = entry.data.get(CONF_PASSWORD, "")
        self.client = self.create_client()
        self.client.seen_channels.update(entry.data.get(CONF_SEEN_CHANNELS, []))
        self.client.set_alarm_callback(self._handle_alarm_event)
        # Channels the recorder takes no snapshots of; see async_snapshot().
        self._stream_only: set[int] = set()
        self._connect_lock = asyncio.Lock()

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.host}",
            update_interval=timedelta(seconds=scan_interval),
        )

    @property
    def serial_number(self) -> str | None:
        """The device serial number, once SystemInfo has been read."""
        info = self.data.system_info if self.data else {}
        return info.get("SerialNo") or None

    @property
    def device_name(self) -> str:
        """A human-friendly name for the device."""
        info = self.data.system_info if self.data else {}
        device_type = info.get("DeviceType")
        if isinstance(device_type, str) and device_type:
            return device_type
        return f"XMEye {self.host}"

    def create_client(self) -> DvripClient:
        """Return a new client for the recorder, not connected yet.

        For what needs a connection of its own: a recorder lets a connection talk
        once, and play back once, and only closing the connection frees it.
        """
        return DvripClient(
            host=self.host,
            port=self.port,
            username=self._username,
            password=self._password,
            timeout=DEFAULT_TIMEOUT,
        )

    async def async_ensure_connected(self) -> DvripClient:
        """Return a logged-in client, reconnecting if the session has dropped."""
        async with self._connect_lock:
            if self.client.connected and self.client.session:
                return self.client
            await self.client.close()
            await self.client.connect()
            await self.client.login()
            # Subscribed per-session — a fresh login always needs this again.
            # Not every firmware answers it; that must not block startup.
            await safe_call(self.client.start_alarm_monitor(), None)
            _LOGGER.debug(
                "%s: logged in (%d channels)", self.host, self.client.channel_count
            )
            return self.client

    def rtsp_url(self, channel: int) -> str | None:
        """Build a channel's RTSP URL from the configured template."""
        entry = self.config_entry
        template = entry.options.get(CONF_RTSP_TEMPLATE, DEFAULT_RTSP_TEMPLATE)
        try:
            return template.format(
                host=self.host,
                rtsp_port=entry.options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT),
                username=quote(entry.data.get(CONF_USERNAME, DEFAULT_USERNAME)),
                password=quote(entry.data.get(CONF_PASSWORD, "")),
                # The RTSP path numbers channels from 1, DVRIP from 0.
                channel=channel + 1,
                stream=entry.options.get(CONF_STREAM, DEFAULT_STREAM),
            )
        except (KeyError, IndexError):
            _LOGGER.error(
                "Invalid RTSP template %r — check the integration options",
                template,
            )
            return None

    async def async_snapshot(self, channel: int) -> bytes:
        """Take a still of a channel, from its live video if need be.

        Some recorders never answer a snapshot request for some channels. Each
        attempt blocks the connection until it times out, so such a channel goes
        straight to the live video from then on, for as long as that works.
        """
        if channel not in self._stream_only:
            client = await self.async_ensure_connected()
            try:
                return await client.snapshot(channel)
            except DvripConnectionError:
                raise
            except DvripError as err:
                _LOGGER.debug("%s: %s, trying the live video", self.host, err)
                self._stream_only.add(channel)
        url = self.rtsp_url(channel)
        image = url and await async_get_image(
            self.hass, f"-rtsp_transport tcp -i {shlex.quote(url)}"
        )
        if not image:
            self._stream_only.discard(channel)
            raise DvripError(
                f"no snapshot and no still from the live video on channel {channel}"
            )
        return image

    def _handle_alarm_event(self, info: dict[str, Any]) -> None:
        """Update a channel's alarm state as soon as the device reports one.

        Runs from the socket read loop as events arrive, independent of the
        poll cycle, so an alert shows up immediately rather than at the next
        scheduled refresh.
        """
        channel = info.get("Channel")
        state = info.get("State")
        valid_state = state in ("Start", "Stop")
        if self.data is None or not isinstance(channel, int) or not valid_state:
            return
        self.data.motion[channel] = {
            "active": state == "Start",
            "event": info.get("Event"),
        }
        self.async_set_updated_data(self.data)
        if state == "Start" and self.detection is not None:
            self.detection.async_motion_started(channel)

    async def async_shutdown(self) -> None:
        """Close the connection when the entry unloads."""
        await super().async_shutdown()
        await self.client.close()

    async def _async_read_camera_talk(self, client: DvripClient) -> None:
        """Find out whether the recorder can talk to its cameras.

        Asked again on later polls until it answers, as speakers depend on it.
        """
        functions = await safe_call(client.system_function(), None)
        if not isinstance(functions, dict):
            return
        self._camera_talk_known = True
        talk = _supports_camera_talk(functions)
        if self.data is not None and talk != self.camera_talk:
            # The speakers were set up without knowing.
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        self.camera_talk = talk

    async def _async_update_data(self) -> XmeyeData:
        """Poll the device for channel state, system info and storage."""
        try:
            client = await self.async_ensure_connected()
            cameras = await client.list_cameras()
            system_info = await client.system_info()
            storage = await safe_call(client.storage_info(), [])
            work_state = await safe_call(client.work_state(), {})
            if not self._camera_talk_known:
                await self._async_read_camera_talk(client)
        except DvripAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DvripError as err:
            # Force a fresh login on the next cycle; a half-open socket will
            # otherwise keep failing the same way.
            await self.client.close()
            raise UpdateFailed(f"{self.host}: {err}") from err

        return XmeyeData(
            cameras=cameras,
            system_info=system_info,
            storage=_flatten_storage(storage),
            alarm=work_state if isinstance(work_state, dict) else {},
            # Pushed events land between polls; keep them rather than reset
            # to empty on every refresh.
            motion=self.data.motion if self.data else {},
        )


def _supports_camera_talk(functions: Any) -> bool:
    """Whether SystemFunction says talk can reach the cameras behind a recorder."""
    if not isinstance(functions, dict):
        return False
    return any(
        isinstance(group, dict) and group.get("SupportAcrossIPCTalk") is True
        for group in functions.values()
    )


def _flatten_storage(storage: Any) -> list[dict[str, Any]]:
    """Normalise StorageInfo's nested partition layout into a flat list.

    Firmwares report either a list of disks each holding a ``Partition`` list,
    or the partitions directly; both shapes end up as one list of partitions.
    """
    if not isinstance(storage, list):
        return []
    partitions: list[dict[str, Any]] = []
    for disk in storage:
        if not isinstance(disk, dict):
            continue
        parts = disk.get("Partition")
        if isinstance(parts, list):
            partitions.extend(p for p in parts if isinstance(p, dict))
        else:
            partitions.append(disk)
    return partitions

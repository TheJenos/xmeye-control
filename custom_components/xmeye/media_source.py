"""Expose XMEye recordings as browsable/playable media sources.

The device has no "list of days with recordings" query — only a time-range
file search — so the day list offered here is a fixed lookback window, not
something read from the device. Picking a day always issues a fresh search.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.media_player import MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import XmeyeConfigEntry, XmeyeCoordinator
from .dvrip import DvripError
from .playback import PlaybackError, async_start_playback
from .views import async_generate_recording_url

# The device is only asked about one day at a time; this just bounds how many
# day entries are offered to browse, going backward from today.
DAYS_BACK = 14

# Recorded files commonly span a full hour, and recorders send them at anything
# from real time to several times faster. Skipping ahead has to wait until the
# download gets there, so files are offered in pieces no longer than this.
RECORDING_CHUNK = timedelta(minutes=5)
# A rest shorter than this is added to the piece before it. Files often run a
# second over the hour, and that second may not even have a picture of its own.
SHORTEST_CHUNK = timedelta(seconds=30)
# Pieces are requested from a little earlier than their title says. Video can only
# start at a key frame, so the seconds before the first one would be missing from
# this piece as well as from the one before.
CHUNK_LEAD = timedelta(seconds=5)

# The media type has to be exactly this for Home Assistant to use its HLS player.
HLS_MEDIA_TYPE = "application/x-mpegURL"

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


async def async_get_media_source(hass: HomeAssistant) -> XmeyeMediaSource:
    """Set up the XMEye media source."""
    return XmeyeMediaSource(hass)


class XmeyeMediaSource(MediaSource):
    """Browse and resolve recordings stored on an XMEye device."""

    name = "XMEye"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise the media source."""
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve a recording identifier to a playable proxy URL."""
        parts = (item.identifier or "").split("|")
        if len(parts) != 5 or parts[0] != "FILE":
            raise Unresolvable(f"Unknown media item '{item.identifier}'")
        _, entry_id, filename, start, end = parts
        coordinator = self._coordinator(entry_id)
        try:
            playback = await async_start_playback(
                self.hass,
                coordinator,
                filename,
                datetime.strptime(start, TIME_FORMAT),  # noqa: DTZ007
                datetime.strptime(end, TIME_FORMAT),  # noqa: DTZ007
            )
        except ValueError as err:
            raise Unresolvable(f"Unknown media item '{item.identifier}'") from err
        except PlaybackError as err:
            raise Unresolvable(f"Could not play the recording: {err}") from err
        return PlayMedia(
            async_generate_recording_url(entry_id, playback.token), HLS_MEDIA_TYPE
        )

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse devices, then channels, then days, then recordings."""
        if not item.identifier:
            return self._async_root()

        parts = item.identifier.split("|")
        if parts[0] == "DEVICE":
            _, entry_id = parts
            return self._async_channels(entry_id)
        if parts[0] == "CHANNEL":
            _, entry_id, channel = parts
            return self._async_days(entry_id, int(channel))
        if parts[0] == "DAY":
            _, entry_id, channel, day = parts
            return await self._async_files(entry_id, int(channel), day)

        raise Unresolvable(f"Unknown media item '{item.identifier}'")

    def _async_root(self) -> BrowseMediaSource:
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"DEVICE|{entry.entry_id}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.PLAYLIST,
                title=entry.runtime_data.device_name,
                can_play=False,
                can_expand=True,
            )
            for entry in self.hass.config_entries.async_loaded_entries(DOMAIN)
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=MediaClass.APP,
            media_content_type=MediaType.PLAYLIST,
            title="XMEye",
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _async_channels(self, entry_id: str) -> BrowseMediaSource:
        coordinator = self._coordinator(entry_id)
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"CHANNEL|{entry_id}|{cam['channel']}",
                media_class=MediaClass.CHANNEL,
                media_content_type=MediaType.PLAYLIST,
                title=_channel_name(cam, cam["channel"]),
                can_play=False,
                can_expand=True,
            )
            for cam in coordinator.data.cameras
            if cam["type"] != "empty"
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"DEVICE|{entry_id}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.PLAYLIST,
            title=coordinator.device_name,
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _async_days(self, entry_id: str, channel: int) -> BrowseMediaSource:
        coordinator = self._coordinator(entry_id)
        today = dt_util.now()
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"DAY|{entry_id}|{channel}|{day}",
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.PLAYLIST,
                title=day,
                can_play=False,
                can_expand=True,
            )
            for day in (
                (today - timedelta(days=offset)).strftime("%Y-%m-%d")
                for offset in range(DAYS_BACK)
            )
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"CHANNEL|{entry_id}|{channel}",
            media_class=MediaClass.CHANNEL,
            media_content_type=MediaType.PLAYLIST,
            title=_channel_name(coordinator.data.camera(channel), channel),
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def _async_files(
        self, entry_id: str, channel: int, day: str
    ) -> BrowseMediaSource:
        coordinator = self._coordinator(entry_id)
        try:
            client = await coordinator.async_ensure_connected()
            files = await client.search_recordings(
                channel, start=f"{day} 00:00:00", end=f"{day} 23:59:59"
            )
        except DvripError as err:
            raise Unresolvable(f"Could not list recordings: {err}") from err

        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=(
                    f"FILE|{entry_id}|{file['FileName']}|"
                    f"{request_start.strftime(TIME_FORMAT)}|"
                    f"{chunk_end.strftime(TIME_FORMAT)}"
                ),
                media_class=MediaClass.VIDEO,
                media_content_type=MediaType.VIDEO,
                title=(
                    f"{chunk_start.strftime('%H:%M:%S')} - "
                    f"{chunk_end.strftime('%H:%M:%S')}"
                ),
                can_play=True,
                can_expand=False,
            )
            for file, chunk_start, chunk_end, request_start in sorted(
                (
                    (file, *chunk)
                    for file in files
                    for chunk in _chunks_for(file, datetime.fromisoformat(day))
                ),
                key=lambda entry: entry[1:],
            )
        ]
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=f"DAY|{entry_id}|{channel}|{day}",
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.PLAYLIST,
            title=day,
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _coordinator(self, entry_id: str) -> XmeyeCoordinator:
        entry: XmeyeConfigEntry | None = self.hass.config_entries.async_get_entry(
            entry_id
        )
        if entry is None:
            raise Unresolvable(f"Unknown XMEye device: {entry_id}")
        if entry.state is not ConfigEntryState.LOADED:
            raise Unresolvable(f"{entry.title} is not available right now")
        return entry.runtime_data


def _channel_name(cam: dict[str, Any], channel: int) -> str:
    """Return a channel's name on the recorder, or its number."""
    return cam.get("title") or f"Channel {channel + 1}"


def recording_span(
    file: dict[str, Any], day: datetime
) -> tuple[datetime, datetime, datetime] | None:
    """Return the part of a search_recordings() entry that is within ``day``.

    That is its start and end, and the start of the whole file, which can be on
    the day before.

    Returns None if there is no such part, for an entry missing the fields needed
    to play it back at all, or whose times don't parse as ``TIME_FORMAT``.
    """
    begin_raw = file.get("BeginTime")
    end_raw = file.get("EndTime")
    if not file.get("FileName") or not begin_raw or not end_raw:
        return None
    try:
        file_begin = datetime.strptime(begin_raw, TIME_FORMAT)  # noqa: DTZ007
        end = datetime.strptime(end_raw, TIME_FORMAT)  # noqa: DTZ007
    except ValueError:
        return None
    begin = max(file_begin, day)
    end = min(end, day + timedelta(days=1))
    return (begin, end, file_begin) if begin < end else None


def piece_end(start: datetime, end: datetime) -> datetime:
    """Return where to end a piece that starts at ``start``, of what ends at ``end``."""
    stop = start + RECORDING_CHUNK
    return end if end - stop < SHORTEST_CHUNK else stop


def _chunks_for(
    file: dict[str, Any], day: datetime
) -> list[tuple[datetime, datetime, datetime]]:
    """Split one search_recordings() entry into playable, bounded pieces.

    Each is a start, an end, and the time to request it from. A file can run past
    midnight; only the part within ``day`` is returned.
    """
    if (span := recording_span(file, day)) is None:
        return []
    cursor, end, file_begin = span
    chunks: list[tuple[datetime, datetime, datetime]] = []
    while cursor < end:
        chunk_end = piece_end(cursor, end)
        chunks.append((cursor, chunk_end, max(cursor - CHUNK_LEAD, file_begin)))
        cursor = chunk_end
    return chunks

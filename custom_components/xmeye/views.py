"""Serve the recording that is being watched."""

from __future__ import annotations

from http import HTTPStatus
import re
import secrets

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN
from .playback import INIT_SEGMENT, PLAYLIST, RecordingPlayback

_SEGMENT = re.compile(r"[0-9]{1,5}\.m4s")


@callback
def async_generate_recording_url(entry_id: str, token: str) -> str:
    """Build the URL of a playback's playlist."""
    return XmeyeRecordingView.url.format(
        entry_id=entry_id, token=token, filename=PLAYLIST
    )


class XmeyeRecordingView(HomeAssistantView):
    """Serve the HLS playlist and segments of a recording."""

    # The player requests the files in a playlist without signing in, so the
    # random token in the URL is what protects them, like for live streams.
    requires_auth = False
    cors_allowed = True
    url = "/api/xmeye/recording/{entry_id}/{token}/{filename}"
    name = "api:xmeye:recording"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialise the view."""
        self.hass = hass

    async def get(
        self, request: web.Request, entry_id: str, token: str, filename: str
    ) -> web.StreamResponse:
        """Serve one file, waiting for it while it is still being downloaded."""
        playback = self._playback(entry_id, token)
        if playback is None:
            # Another recording took its place, most likely.
            return web.Response(status=HTTPStatus.GONE)
        try:
            if filename == PLAYLIST:
                playlist = await playback.async_playlist()
                if playlist is not None:
                    return web.Response(
                        text=playlist, content_type="application/vnd.apple.mpegurl"
                    )
            if filename == INIT_SEGMENT or _SEGMENT.fullmatch(filename):
                path = await playback.async_file(filename)
                if path is not None:
                    return web.FileResponse(path, headers={"Content-Type": "video/mp4"})
        except TimeoutError:
            # The player tries again after this, unlike after a 404.
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        if self._playback(entry_id, token) is not playback:
            # The same happened while this was waiting.
            return web.Response(status=HTTPStatus.GONE)
        return web.Response(status=HTTPStatus.NOT_FOUND)

    def _playback(self, entry_id: str, token: str) -> RecordingPlayback | None:
        """Find the playback a URL belongs to."""
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            return None
        playback: RecordingPlayback | None = entry.runtime_data.playback
        if playback is None or not secrets.compare_digest(
            playback.token.encode(), token.encode()
        ):
            return None
        return playback

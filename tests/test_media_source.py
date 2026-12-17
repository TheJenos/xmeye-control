"""Tests for browsing and resolving XMEye recordings as media sources.

These need Home Assistant importable, so they skip when it is not installed.
No real device or socket is involved — everything is driven through a fake
coordinator and a fake config-entries registry.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.xmeye import media_source
from custom_components.xmeye.dvrip import DvripError
from custom_components.xmeye.media_source import XmeyeMediaSource
from custom_components.xmeye.playback import PlaybackError
from homeassistant.components.media_source import MediaSourceItem, Unresolvable
from homeassistant.config_entries import ConfigEntryState

CAMERAS = [
    {"channel": 0, "title": "Driveway", "type": "ip"},
    {"channel": 1, "title": "", "type": "empty"},
]

RECORDING = {
    "FileName": "/idea0/2024-01-01/001/main.h264",
    "BeginTime": "2024-01-01 10:00:00",
    "EndTime": "2024-01-01 10:05:00",
}


class FakeData:
    def __init__(self, cameras: list[dict[str, Any]]) -> None:
        self.cameras = cameras

    def camera(self, channel: int) -> dict[str, Any]:
        return self.cameras[channel]


class FakeClient:
    def __init__(self, files: list[dict[str, Any]]) -> None:
        self.files = files
        self.fail: DvripError | None = None
        self.calls: list[tuple[int, str, str]] = []

    async def search_recordings(
        self, channel: int, start: str, end: str
    ) -> list[dict[str, Any]]:
        self.calls.append((channel, start, end))
        if self.fail is not None:
            raise self.fail
        return self.files


class FakeCoordinator:
    device_name = "NVR"

    def __init__(
        self, cameras: list[dict[str, Any]], files: list[dict[str, Any]]
    ) -> None:
        self.data = FakeData(cameras)
        self.client = FakeClient(files)

    async def async_ensure_connected(self) -> FakeClient:
        return self.client


class FakeEntry:
    def __init__(self, entry_id: str, coordinator: FakeCoordinator) -> None:
        self.entry_id = entry_id
        self.title = "Recorder"
        self.state = ConfigEntryState.LOADED
        self.runtime_data = coordinator


class FakeConfigEntries:
    def __init__(self, entries: list[FakeEntry]) -> None:
        self._entries = {entry.entry_id: entry for entry in entries}

    def async_get_entry(self, entry_id: str) -> FakeEntry | None:
        return self._entries.get(entry_id)

    def async_loaded_entries(self, domain: str) -> list[FakeEntry]:
        return list(self._entries.values())


class FakeHass:
    def __init__(self, entries: list[FakeEntry]) -> None:
        self.config_entries = FakeConfigEntries(entries)


def make_source(
    files: list[dict[str, Any]] | None = None,
) -> tuple[XmeyeMediaSource, FakeCoordinator]:
    """Build a media source wired to one fake device with one camera."""
    coordinator = FakeCoordinator(CAMERAS, files if files is not None else [RECORDING])
    hass = FakeHass([FakeEntry("entry123", coordinator)])
    return XmeyeMediaSource(hass), coordinator


def item(identifier: str | None) -> MediaSourceItem:
    """Build a MediaSourceItem carrying only what browse/resolve use."""
    return MediaSourceItem(
        hass=None, domain="xmeye", identifier=identifier, target_media_player=None
    )


async def test_root_lists_devices() -> None:
    source, _ = make_source()
    root = await source.async_browse_media(item(None))
    assert [child.identifier for child in root.children] == ["DEVICE|entry123"]


async def test_device_lists_only_non_empty_channels() -> None:
    source, _ = make_source()
    result = await source.async_browse_media(item("DEVICE|entry123"))
    assert [child.title for child in result.children] == ["Driveway"]


async def test_channel_offers_a_lookback_window_of_days() -> None:
    source, _ = make_source()
    result = await source.async_browse_media(item("CHANNEL|entry123|0"))
    assert len(result.children) == 14
    assert result.title == "Driveway"


async def test_day_lists_recordings_found_for_that_channel_and_range() -> None:
    source, coordinator = make_source()
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))

    assert coordinator.client.calls == [
        (0, "2024-01-01 00:00:00", "2024-01-01 23:59:59")
    ]
    assert len(result.children) == 1
    file_item = result.children[0]
    assert file_item.can_play is True
    assert file_item.identifier == (
        "FILE|entry123|/idea0/2024-01-01/001/main.h264|"
        "2024-01-01 10:00:00|2024-01-01 10:05:00"
    )


async def test_day_skips_entries_missing_required_fields() -> None:
    source, _ = make_source(files=[{"FileName": "x"}])
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))
    assert result.children == []


async def test_day_splits_a_long_recording_into_bounded_chunks() -> None:
    """A 1-hour file becomes twelve 5-minute pieces, not one giant download."""
    hour_long = {
        "FileName": "/idea0/2024-01-01/001/main.h264",
        "BeginTime": "2024-01-01 10:00:00",
        "EndTime": "2024-01-01 11:00:00",
    }
    source, _ = make_source(files=[hour_long])
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))

    assert [child.title for child in result.children[:2]] == [
        "10:00:00 - 10:05:00",
        "10:05:00 - 10:10:00",
    ]
    # All but the first are requested from slightly earlier; see CHUNK_LEAD.
    assert [child.identifier for child in result.children] == [
        f"FILE|entry123|/idea0/2024-01-01/001/main.h264|"
        f"2024-01-01 {start}|2024-01-01 {end}:00"
        for start, end in [
            ("10:00:00", "10:05"),
            ("10:04:55", "10:10"),
            ("10:09:55", "10:15"),
            ("10:14:55", "10:20"),
            ("10:19:55", "10:25"),
            ("10:24:55", "10:30"),
            ("10:29:55", "10:35"),
            ("10:34:55", "10:40"),
            ("10:39:55", "10:45"),
            ("10:44:55", "10:50"),
            ("10:49:55", "10:55"),
            ("10:54:55", "11:00"),
        ]
    ]
    assert all(child.can_play for child in result.children)


async def test_day_gives_a_short_final_chunk_instead_of_dropping_it() -> None:
    """A recording that isn't an exact multiple of the chunk size keeps its tail."""
    odd_length = {
        "FileName": "f.h264",
        "BeginTime": "2024-01-01 10:00:00",
        "EndTime": "2024-01-01 10:12:00",
    }
    source, _ = make_source(files=[odd_length])
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))

    assert [child.title for child in result.children] == [
        "10:00:00 - 10:05:00",
        "10:05:00 - 10:10:00",
        "10:10:00 - 10:12:00",
    ]


async def test_day_adds_a_tiny_rest_to_the_chunk_before() -> None:
    """Recorders often close an hourly file one second into the next hour."""
    source, _ = make_source(files=[file("a", "01 10:00:00", "01 10:10:01")])
    assert await day_titles(source) == ["10:00:00 - 10:05:00", "10:05:00 - 10:10:01"]


async def test_day_shows_its_own_part_of_files_in_order() -> None:
    source, _ = make_source(
        files=[
            file("late", "01 23:58:00", "02 00:30:00"),
            file("early", "2023-12-31 23:30:00", "01 00:02:00"),
        ]
    )
    assert await day_titles(source) == ["00:00:00 - 00:02:00", "23:58:00 - 00:00:00"]


def file(name: str, begin: str, end: str) -> dict[str, str]:
    """Describe a recorded file; times without a year are in January 2024."""
    begin, end = (
        time if time.startswith("20") else f"2024-01-{time}" for time in (begin, end)
    )
    return {"FileName": name, "BeginTime": begin, "EndTime": end}


async def day_titles(source: XmeyeMediaSource) -> list[str]:
    """List what is offered for the first of January."""
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))
    return [child.title for child in result.children]


async def test_day_skips_a_recording_with_a_non_positive_duration() -> None:
    source, _ = make_source(
        files=[
            {
                "FileName": "f.h264",
                "BeginTime": "2024-01-01 10:10:00",
                "EndTime": "2024-01-01 10:00:00",
            }
        ]
    )
    result = await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))
    assert result.children == []


async def test_day_raises_unresolvable_on_device_error() -> None:
    source, coordinator = make_source()
    coordinator.client.fail = DvripError("Ret 103")
    with pytest.raises(Unresolvable):
        await source.async_browse_media(item("DAY|entry123|0|2024-01-01"))


async def test_unavailable_recorder_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _ = make_source()
    entry = source.hass.config_entries.async_get_entry("entry123")
    entry.state = ConfigEntryState.SETUP_RETRY
    for identifier in ("DEVICE|entry123", "CHANNEL|entry123|0"):
        with pytest.raises(Unresolvable, match="not available"):
            await source.async_browse_media(item(identifier))
    with pytest.raises(Unresolvable, match="not available"):
        await source.async_resolve_media(
            item("FILE|entry123|f|2024-01-01 10:00:00|2024-01-01 10:05:00")
        )


async def test_resolve_media_starts_playing_the_recording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, coordinator = make_source()
    started: list[Any] = []

    async def start(_hass: Any, *args: Any) -> Any:
        started.append(args)
        return SimpleNamespace(token="t0k3n")

    monkeypatch.setattr(media_source, "async_start_playback", start)
    identifier = (
        "FILE|entry123|/idea0/2024-01-01/001/main.h264|"
        "2024-01-01 10:00:00|2024-01-01 10:10:00"
    )
    played = await source.async_resolve_media(item(identifier))
    # Home Assistant only recognises HLS by exactly this type.
    assert played.mime_type == "application/x-mpegURL"
    assert played.url == "/api/xmeye/recording/entry123/t0k3n/playlist.m3u8"
    assert started == [
        (
            coordinator,
            "/idea0/2024-01-01/001/main.h264",
            datetime(2024, 1, 1, 10),
            datetime(2024, 1, 1, 10, 10),
        )
    ]


async def test_resolve_media_tells_why_a_recording_does_not_play(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _ = make_source()

    async def start(*_: Any) -> Any:
        raise PlaybackError("the recorder said no")

    monkeypatch.setattr(media_source, "async_start_playback", start)
    with pytest.raises(Unresolvable, match="the recorder said no"):
        await source.async_resolve_media(
            item("FILE|entry123|f|2024-01-01 10:00:00|2024-01-01 10:05:00")
        )


async def test_resolve_media_rejects_an_unknown_identifier() -> None:
    source, _ = make_source()
    for identifier in ("NOT|A|REAL|ITEM", "FILE|entry123|f|yesterday|today"):
        with pytest.raises(Unresolvable):
            await source.async_resolve_media(item(identifier))

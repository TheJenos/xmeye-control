"""Play a recording while it is being downloaded from the recorder.

Browsers cannot play what a recorder sends, and the HTML video element cannot
skip around in a video of unknown length. So ffmpeg repackages the recording into
short HLS segments, without re-encoding the picture, and the player gets the list
of all of them right away. Asking for one that is not there yet waits for it.
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import aclosing, suppress
from datetime import datetime, timedelta
import logging
import math
from pathlib import Path
import secrets
import shutil
import tempfile
from typing import TYPE_CHECKING, Any

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.event import async_call_later

from .dvrip import DvripError
from .recording import CODEC_HEVC, RecordingError, RecordingMuxer

if TYPE_CHECKING:
    from .coordinator import XmeyeCoordinator

_LOGGER = logging.getLogger(__name__)

PLAYLIST = "playlist.m3u8"
INIT_SEGMENT = "init.mp4"
_FFMPEG_PLAYLIST = "ffmpeg.m3u8"
_TEMP_DIR = "xmeye_recordings"

# The least a segment lasts, give or take. They start at key frames, and have to be
# longer than the time between any two: ffmpeg would otherwise write fewer than the
# player was promised. That time changes within a recording, such as when a camera
# lowers its frame rate at dusk, and is only guessed at first when there is no sound.
SEGMENT_SECONDS = 5.5
# Without a request for this long, the files of a recording are removed. A paused
# player does not ask for anything either.
IDLE_TIMEOUT = 600
# Home Assistant's player gives up on a file after 30 seconds.
FILE_TIMEOUT = 25
# How long starting a playback waits to see whether the recorder cooperates.
START_TIMEOUT = 15
# How long ffmpeg may take to write out the rest once it has everything.
FFMPEG_FINISH_TIMEOUT = 60
_POLL_INTERVAL = 0.2


class PlaybackError(Exception):
    """A recording could not be played."""


async def async_remove_leftovers(hass: HomeAssistant) -> None:
    """Remove files an earlier run did not get to remove, e.g. after a crash."""
    await hass.async_add_executor_job(
        shutil.rmtree, Path(tempfile.gettempdir()) / _TEMP_DIR, True
    )


async def async_start_playback(
    hass: HomeAssistant,
    coordinator: XmeyeCoordinator,
    filename: str,
    start: datetime,
    end: datetime,
) -> RecordingPlayback:
    """Start playing part of a recording, or continue if it already is.

    There is one playback per recorder: opening another recording stops the
    download of the previous one, which the viewer has most likely left.
    """
    current = coordinator.playback
    if current is not None and current.matches(filename, start, end):
        current.restart_idle_timer()
        await current.async_wait_started()
        return current

    playback = RecordingPlayback(hass, coordinator, filename, start, end)
    # Taking its place before waiting for anything keeps two quick clicks from
    # leaving a download behind that nobody can stop.
    coordinator.playback = playback

    async def replace() -> None:
        if current is not None:
            await current.async_close()
        await playback.async_start()

    # A script that is stopped right now must not leave this half done.
    await asyncio.shield(hass.async_create_task(replace(), "xmeye open recording"))
    await playback.async_wait_started()
    return playback


class RecordingPlayback:
    """One recording being downloaded and watched."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: XmeyeCoordinator,
        filename: str,
        start: datetime,
        end: datetime,
    ) -> None:
        """Initialise the playback; nothing happens before async_start()."""
        self.token = secrets.token_hex()
        # The recorder's time of the first picture; exact once it has started.
        self.video_start = start
        self._hass = hass
        self._coordinator = coordinator
        self._filename = filename
        self._start = start
        self._end = end
        self._dir: Path | None = None
        self._task: asyncio.Task[None] | None = None
        self._cancel_idle: CALLBACK_TYPE | None = None
        self._closed = False
        self._finished = False
        self._error: str | None = None
        # Set once the segments are known or there will not be any.
        self._started = asyncio.Event()
        self._segment_count = 0
        self._segment_seconds = 0.0
        self._last_segment_seconds = 0.0

    def matches(self, filename: str, start: datetime, end: datetime) -> bool:
        """Whether this is a working playback of the given recording."""
        return (
            not self._closed
            and self._error is None
            and (self._filename, self._start, self._end) == (filename, start, end)
        )

    async def async_start(self) -> None:
        """Start downloading in the background."""
        try:
            directory = await self._hass.async_add_executor_job(_make_directory)
        except OSError as err:
            self._error = f"no room for temporary files: {err}"
            self._started.set()
            return
        if self._closed:
            await self._hass.async_add_executor_job(shutil.rmtree, directory, True)
            return
        self._dir = directory
        self._task = self._coordinator.config_entry.async_create_background_task(
            self._hass, self._async_run(directory), "xmeye recording"
        )
        self.restart_idle_timer()

    async def async_wait_started(self, timeout: float | None = START_TIMEOUT) -> None:
        """Wait until there is something to play; raise if there will not be.

        A slow recorder may need longer than this waits. The player then waits
        for the playlist instead. Without a timeout this ends once the recorder
        sent something, failed or stayed silent for too long.
        """
        with suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await self._started.wait()
        if self._error is not None:
            raise PlaybackError(self._error)
        if self._closed:
            raise PlaybackError("another recording was opened")

    async def async_playlist(self) -> str | None:
        """Return the list of segments once they are known.

        Returns None if there are none, and raises TimeoutError if it is not
        known in time for the player.
        """
        self.restart_idle_timer()
        async with asyncio.timeout(FILE_TIMEOUT):
            await self._started.wait()
        if not self._segment_count:
            return None
        lengths = [self._segment_seconds] * (self._segment_count - 1)
        lengths.append(self._last_segment_seconds)
        return "\n".join(
            (
                "#EXTM3U",
                "#EXT-X-VERSION:7",
                f"#EXT-X-TARGETDURATION:{math.ceil(max(lengths))}",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-PLAYLIST-TYPE:VOD",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                f'#EXT-X-MAP:URI="{INIT_SEGMENT}"',
                *(
                    f"#EXTINF:{length:.3f},\n{index}.m4s"
                    for index, length in enumerate(lengths)
                ),
                "#EXT-X-ENDLIST",
                "",
            )
        )

    async def async_file(self, name: str) -> Path | None:
        """Return a segment once it is there.

        Returns None if it will never be, and raises TimeoutError if it is not
        there in time for the player.
        """
        self.restart_idle_timer()
        async with asyncio.timeout(FILE_TIMEOUT):
            while self._dir is not None:
                finished = self._finished
                path = self._dir / name
                if await self._hass.async_add_executor_job(self._is_ready, path):
                    return path
                if finished:
                    break
                await asyncio.sleep(_POLL_INTERVAL)
        return None

    def _is_ready(self, path: Path) -> bool:
        """Whether a file is complete. Runs in the executor."""
        if path.name == INIT_SEGMENT:
            # ffmpeg writes this one in place, just before the first segment.
            return path.exists() and (
                self._finished or path.with_name("0.m4s").exists()
            )
        if path.stem == str(self._segment_count - 1) and not self._finished:
            # Gets everything that is left in the end; see _join_rest().
            return False
        return path.exists()

    async def _async_run(self, directory: Path) -> None:
        """Download the recording and turn it into segments."""
        try:
            await self._async_download(directory)
            await self._hass.async_add_executor_job(
                _join_rest, directory, self._segment_count
            )
        except (DvripError, RecordingError, PlaybackError, OSError) as err:
            self._error = str(err) or type(err).__name__
        except Exception as err:
            _LOGGER.exception("Unexpected error playing a recording")
            self._error = str(err) or type(err).__name__
        finally:
            self._finished = True
            self._started.set()
        if self._error is not None:
            _LOGGER.warning(
                "%s: could not play recording %s from %s: %s",
                self._coordinator.host,
                self._filename,
                self._start,
                self._error,
            )

    async def _async_download(self, directory: Path) -> None:
        # A connection of its own: the recorder allows one playback for each, and
        # the shared one has to stay free for everything else.
        client = self._coordinator.create_client()
        muxer = RecordingMuxer(self._end)
        ffmpeg: _Ffmpeg | None = None
        try:
            await client.connect()
            await client.login()
            async with aclosing(
                client.stream_recording(
                    self._filename, str(self._start), str(self._end)
                )
            ) as received:
                async for data in received:
                    if not (output := muxer.feed(data)):
                        continue
                    if ffmpeg is None:
                        self._plan_segments(muxer, self._expected_seconds(muxer))
                        ffmpeg = await self._async_start_ffmpeg(directory, muxer)
                        self._started.set()
                    await ffmpeg.async_write(output)
            # The recorder is done; leave its connection before finishing up.
            await client.close()

            output = muxer.finish()
            if ffmpeg is None:
                if not output:
                    raise PlaybackError("the recorder has no video for this time")
                self._plan_segments(muxer, muxer.duration)
                ffmpeg = await self._async_start_ffmpeg(directory, muxer)
            await ffmpeg.async_write(output)
            await ffmpeg.async_finish()
        finally:
            if ffmpeg is not None:
                await ffmpeg.async_kill()
            await client.close()

    def _expected_seconds(self, muxer: RecordingMuxer) -> float:
        """Tell how long the video will be, from its first key frame on."""
        length = self._end - self._start
        if muxer.first_clock is not None:
            late = muxer.first_clock - self._start
            if timedelta() < late < length:
                length -= late
        return max(length.total_seconds(), muxer.duration)

    def _plan_segments(self, muxer: RecordingMuxer, seconds: float) -> None:
        """Decide on the segments, as the player wants to know them up front.

        Lengths that are a multiple of the time between key frames come out
        exactly. Other ones are off by less than that time, and do not add up.
        """
        self.video_start = muxer.first_clock or self._start
        group = max(muxer.longest_group, 0.1)
        self._segment_seconds = group * max(2, math.ceil(SEGMENT_SECONDS / group))
        # The last one takes what is left, so that it always exists even if the
        # recording turns out slightly shorter than it should be.
        count = max(1, int((seconds - 2) / self._segment_seconds))
        self._last_segment_seconds = seconds - (count - 1) * self._segment_seconds
        self._segment_count = count

    async def _async_start_ffmpeg(
        self, directory: Path, muxer: RecordingMuxer
    ) -> _Ffmpeg:
        arguments = ["-c:v", "copy"]
        if muxer.codec == CODEC_HEVC:
            # Apple players only accept H.265 with this tag.
            arguments += ["-tag:v", "hvc1"]
        if muxer.has_sound:
            # Fill gaps with silence, so that the sound stays with the picture.
            arguments += [
                *("-af", "aresample=16000:async=1000:first_pts=0"),
                *("-c:a", "aac", "-b:a", "48k"),
            ]
        # Slightly short, so that rounding never pushes a key frame that is meant
        # to start a segment into the one before.
        split = self._segment_seconds * 0.996
        process = await asyncio.create_subprocess_exec(
            get_ffmpeg_manager(self._hass).binary,
            *("-hide_banner", "-loglevel", "error"),
            *("-f", "matroska", "-i", "pipe:0"),
            *arguments,
            *("-f", "hls", "-hls_time", f"{split:.3f}", "-hls_list_size", "0"),
            *("-hls_segment_type", "fmp4", "-hls_flags", "temp_file"),
            *("-hls_fmp4_init_filename", INIT_SEGMENT),
            *("-hls_segment_filename", "%d.m4s"),
            _FFMPEG_PLAYLIST,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            cwd=directory,
        )
        return _Ffmpeg(process)

    def restart_idle_timer(self) -> None:
        """Put off removing the files, as somebody is using them."""
        if self._cancel_idle is not None:
            self._cancel_idle()
            self._cancel_idle = None
        if not self._closed:
            self._cancel_idle = async_call_later(
                self._hass, IDLE_TIMEOUT, self.async_close
            )

    async def async_close(self, *_: Any) -> None:
        """Stop downloading and remove the files."""
        self._closed = True
        self._started.set()
        if self._cancel_idle is not None:
            self._cancel_idle()
            self._cancel_idle = None
        if self._coordinator.playback is self:
            self._coordinator.playback = None
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
        directory, self._dir = self._dir, None
        if directory is not None:
            await self._hass.async_add_executor_job(shutil.rmtree, directory, True)


class _Ffmpeg:
    """A running ffmpeg that reads what it is given."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._messages: deque[str] = deque(maxlen=5)
        # Read all along: ffmpeg stops when nobody takes its messages.
        self._reader = asyncio.create_task(self._async_read_messages())

    async def _async_read_messages(self) -> None:
        assert self._process.stderr is not None  # noqa: S101 - for type checkers
        while line := await self._process.stderr.readline():
            self._messages.append(line.decode(errors="replace").strip())

    async def async_write(self, data: bytes) -> None:
        """Pass data on, waiting when ffmpeg cannot keep up."""
        assert self._process.stdin is not None  # noqa: S101 - for type checkers
        try:
            self._process.stdin.write(data)
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            await self._async_raise_failure()

    async def async_finish(self) -> None:
        """Let ffmpeg write out the rest."""
        assert self._process.stdin is not None  # noqa: S101 - for type checkers
        self._process.stdin.close()
        try:
            code = await asyncio.wait_for(self._process.wait(), FFMPEG_FINISH_TIMEOUT)
        except TimeoutError as err:
            raise PlaybackError("ffmpeg did not finish the recording") from err
        if code:
            await self._async_raise_failure()

    async def _async_raise_failure(self) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._reader, 2)
        reason = "; ".join(self._messages) or "it stopped without saying why"
        raise PlaybackError(f"ffmpeg could not convert the recording: {reason}")

    async def async_kill(self) -> None:
        """Make sure ffmpeg is gone."""
        if self._process.returncode is None:
            with suppress(ProcessLookupError):
                self._process.kill()
            await self._process.wait()
        self._reader.cancel()


def _make_directory() -> Path:
    root = Path(tempfile.gettempdir()) / _TEMP_DIR
    root.mkdir(mode=0o700, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=root))


def _join_rest(directory: Path, count: int) -> None:
    """Append segments beyond the listed ones to the last listed one."""
    index = count
    while (extra := directory / f"{index}.m4s").exists():
        with (directory / f"{count - 1}.m4s").open("ab") as last:
            last.write(extra.read_bytes())
        extra.unlink()
        index += 1

"""Tests for playing a recording while it is being downloaded.

These need Home Assistant importable, so they skip when it is not installed. The
recorder is always a fake, and so is ffmpeg except in the last tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from custom_components.xmeye import playback
from custom_components.xmeye.dvrip import DvripConnectionError, DvripError
from custom_components.xmeye.playback import PlaybackError, async_start_playback
from custom_components.xmeye.views import XmeyeRecordingView
from homeassistant.config_entries import ConfigEntryState

from .test_recording import group, run

START = datetime(2024, 1, 1, 10)
END = START + timedelta(minutes=1)


class FakeClient:
    """A recorder connection that sends 3 seconds of video whenever allowed."""

    def __init__(self, recorder: FakeRecorder) -> None:
        self.recorder = recorder
        self.closed = False

    async def connect(self) -> None:
        if self.recorder.fail is not None:
            raise self.recorder.fail

    async def login(self) -> None:
        """Pretend to log in."""

    async def close(self) -> None:
        self.closed = True

    async def stream_recording(
        self, filename: str, start: str, end: str
    ) -> AsyncGenerator[bytes]:
        self.recorder.requests.append((filename, start, end))
        for data in self.recorder.footage:
            yield data
        for index in range(self.recorder.groups):
            while index >= self.recorder.allowed:
                await asyncio.sleep(0.005)
            if self.recorder.break_at == index:
                raise DvripConnectionError("the recorder closed the connection")
            yield group(self.recorder.late + index * 3, 36, 3)


class FakeRecorder:
    """What the tests decide about the recorder."""

    def __init__(self) -> None:
        self.fail: DvripError | None = None
        # Groups of 3 seconds, or other footage instead.
        self.groups = 20
        self.late = 0
        self.footage: list[bytes] = []
        self.allowed = 1000
        self.break_at: int | None = None
        self.requests: list[tuple[str, str, str]] = []
        self.clients: list[FakeClient] = []

    def create_client(self) -> FakeClient:
        self.clients.append(FakeClient(self))
        return self.clients[-1]


class FakeFfmpeg:
    """Writes a segment for every two groups it has been given."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.groups = 0
        self.written = 0
        self.killed = False
        (directory / "init.mp4").write_bytes(b"init")

    async def async_write(self, data: bytes) -> None:
        self.groups += data.count(b"\x1f\x43\xb6\x75")
        while self.groups >= 2:
            self.groups -= 2
            self.write_segment()

    def write_segment(self) -> None:
        path = self.directory / f"{self.written}.m4s"
        path.write_bytes(b"<%d>" % self.written)
        self.written += 1

    async def async_finish(self) -> None:
        if self.groups:
            self.write_segment()

    async def async_kill(self) -> None:
        self.killed = True


class Setup:
    """A recorder in Home Assistant, as far as playback needs it."""

    def __init__(self) -> None:
        self.recorder = FakeRecorder()
        self.ffmpeg: list[FakeFfmpeg] = []
        self.tasks: list[asyncio.Task[None]] = []
        self.coordinator = SimpleNamespace(
            host="recorder", playback=None, create_client=self.recorder.create_client
        )
        self.entry = SimpleNamespace(
            domain="xmeye",
            state=ConfigEntryState.LOADED,
            runtime_data=self.coordinator,
            async_create_background_task=self.create_task,
        )
        self.coordinator.config_entry = self.entry
        self.hass = SimpleNamespace(
            async_add_executor_job=self.run,
            async_create_task=lambda job, _name: asyncio.create_task(job),
            config_entries=SimpleNamespace(
                async_get_entry={"entry": self.entry}.get,
            ),
        )

    async def run(self, job: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.to_thread(job, *args)

    def create_task(self, _hass: Any, job: Any, _name: str) -> asyncio.Task[None]:
        self.tasks.append(asyncio.create_task(job))
        return self.tasks[-1]

    async def play(
        self, filename: str = "f", end: datetime = END
    ) -> playback.RecordingPlayback:
        return await async_start_playback(
            self.hass, self.coordinator, filename, START, end
        )


@pytest.fixture
async def setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Run playback with a fake recorder, a fake ffmpeg and its own temp folder."""
    test = Setup()

    async def start_ffmpeg(_self: Any, directory: Path, muxer: Any) -> FakeFfmpeg:
        test.ffmpeg.append(FakeFfmpeg(directory))
        return test.ffmpeg[-1]

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(playback.RecordingPlayback, "_async_start_ffmpeg", start_ffmpeg)
    monkeypatch.setattr(playback, "async_call_later", lambda *_: lambda: None)
    monkeypatch.setattr(playback, "_POLL_INTERVAL", 0.005)
    yield test
    if test.coordinator.playback is not None:
        await test.coordinator.playback.async_close()


def folders() -> list[Path]:
    root = Path(tempfile.gettempdir()) / "xmeye_recordings"
    return list(root.iterdir()) if root.exists() else []


async def test_playlist_lists_everything_before_it_is_downloaded(setup: Setup) -> None:
    setup.recorder.allowed = 2
    played = await setup.play()
    assert setup.recorder.requests == [
        ("f", "2024-01-01 10:00:00", "2024-01-01 10:01:00")
    ]
    lines = (await played.async_playlist() or "").splitlines()
    assert lines.count("#EXTINF:6.000,") == 8
    # The last one takes the rest, so that it exists if the end comes early.
    assert lines[-3:] == ["#EXTINF:12.000,", "8.m4s", "#EXT-X-ENDLIST"]
    assert "#EXT-X-TARGETDURATION:12" in lines


async def test_playlist_is_shorter_when_the_video_starts_late(setup: Setup) -> None:
    setup.recorder.late = 9
    setup.recorder.groups = 17
    played = await setup.play()
    lines = (await played.async_playlist() or "").splitlines()
    lengths = [float(line[8:-1]) for line in lines if line.startswith("#EXTINF:")]
    assert sum(lengths) == pytest.approx(51)
    assert await played.async_file(f"{len(lengths) - 1}.m4s") is not None
    # Known by the time it can be watched, for a clock next to the picture.
    assert played.video_start == START + timedelta(seconds=9)


async def test_segment_is_waited_for(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup.recorder.allowed = 3
    played = await setup.play()
    first = await played.async_file("0.m4s")
    assert first is not None and first.read_bytes() == b"<0>"
    assert await played.async_file("init.mp4") is not None

    waiting = asyncio.create_task(played.async_file("5.m4s"))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    setup.recorder.allowed = 14
    path = await waiting
    assert path is not None and path.read_bytes() == b"<5>"

    monkeypatch.setattr(playback, "FILE_TIMEOUT", 0.05)
    with pytest.raises(TimeoutError):
        await played.async_file("7.m4s")


async def test_last_segment_gets_what_is_left(setup: Setup) -> None:
    setup.recorder.groups = 21
    setup.recorder.allowed = 20
    played = await setup.play()
    waiting = asyncio.create_task(played.async_file("8.m4s"))
    while setup.ffmpeg[0].written < 9:
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.05)
    assert not waiting.done()  # it is there, but not all of it

    setup.recorder.allowed = 21
    last = await waiting
    assert last is not None and last.read_bytes() == b"<8><9><10>"
    assert await played.async_file("9.m4s") is None
    assert setup.ffmpeg[0].killed
    assert setup.recorder.clients[0].closed


async def test_init_segment_is_complete_once_the_first_one_is_there(
    setup: Setup,
) -> None:
    setup.recorder.allowed = 2
    played = await setup.play()
    init = setup.ffmpeg[0].directory / "init.mp4"
    assert init.exists() and not played._is_ready(init)
    init.with_name("0.m4s").touch()
    assert played._is_ready(init)


async def test_short_recording_has_its_real_length(setup: Setup) -> None:
    setup.recorder.groups = 1
    played = await setup.play()
    lines = (await played.async_playlist() or "").splitlines()
    assert lines[-3:] == ["#EXTINF:3.000,", "0.m4s", "#EXT-X-ENDLIST"]


async def test_refusal_is_reported_when_opening(setup: Setup) -> None:
    setup.recorder.fail = DvripError("not permitted")
    with pytest.raises(PlaybackError, match="not permitted"):
        await setup.play()
    # Trying again is not stuck with the failure.
    setup.recorder.fail = None
    await setup.play()


async def test_time_without_video_is_reported(setup: Setup) -> None:
    setup.recorder.groups = 0
    with pytest.raises(PlaybackError, match="no video"):
        await setup.play()


async def test_missing_temp_folder_is_reported(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", "/does/not/exist")
    with pytest.raises(PlaybackError, match="temporary files"):
        await setup.play()


async def test_connection_lost_halfway_keeps_what_arrived(setup: Setup) -> None:
    setup.recorder.break_at = 5
    setup.recorder.allowed = 3
    played = await setup.play()
    setup.recorder.allowed = 1000
    assert await played.async_file("1.m4s") is not None
    assert await played.async_file("7.m4s") is None
    assert setup.recorder.clients[0].closed and setup.ffmpeg[0].killed
    # Opening it again makes a new attempt.
    setup.recorder.break_at = None
    assert await setup.play() is not played


async def test_same_recording_is_not_downloaded_twice(setup: Setup) -> None:
    played = await setup.play()
    assert await setup.play() is played
    assert len(setup.recorder.requests) == 1


async def test_opening_another_recording_stops_the_first(setup: Setup) -> None:
    setup.recorder.allowed = 3
    first = await setup.play()
    second = await setup.play("g")
    assert setup.coordinator.playback is second
    assert setup.recorder.clients[0].closed and setup.ffmpeg[0].killed
    assert not setup.recorder.clients[1].closed
    assert await first.async_file("0.m4s") is None
    assert len(folders()) == 1


async def test_quick_clicks_leave_only_the_last_one(setup: Setup) -> None:
    setup.recorder.allowed = 3
    results = await asyncio.gather(
        *(setup.play(name) for name in "abc"), return_exceptions=True
    )
    assert [type(result) for result in results[:2]] == [PlaybackError] * 2
    assert setup.coordinator.playback is results[2]
    assert [client.closed for client in setup.recorder.clients][-1] is False
    assert sum(not client.closed for client in setup.recorder.clients) == 1
    assert len(folders()) == 1


async def test_closing_removes_everything(setup: Setup) -> None:
    setup.recorder.allowed = 3
    played = await setup.play()
    waiting = asyncio.create_task(played.async_file("7.m4s"))
    await asyncio.sleep(0.02)
    await played.async_close()
    assert await waiting is None
    assert setup.coordinator.playback is None
    assert setup.recorder.clients[0].closed and setup.ffmpeg[0].killed
    assert setup.tasks[0].done()
    assert folders() == []


async def test_stopping_the_script_that_opens_it_does_no_harm(setup: Setup) -> None:
    for steps in range(12):
        setup.recorder.allowed = 3
        await setup.play("before")
        opening = asyncio.create_task(setup.play("after"))
        for _ in range(steps):
            await asyncio.sleep(0)
        opening.cancel()
        await asyncio.wait([opening])
        # It either never started, or works like any other.
        played = await asyncio.wait_for(setup.play("after"), 5)
        assert await played.async_file("0.m4s") is not None
        assert len(folders()) == 1
        await played.async_close()
        assert folders() == []


async def test_unwatched_recording_is_removed(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    timers: list[list[Any]] = []

    def call_later(_hass: Any, delay: float, action: Any) -> Callable[[], None]:
        timer = [delay, action, "running"]
        timers.append(timer)
        return lambda: timer.__setitem__(2, "cancelled")

    monkeypatch.setattr(playback, "async_call_later", call_later)
    played = await setup.play()
    for use in (
        lambda: played.async_file("0.m4s"),
        played.async_playlist,
        setup.play,
    ):
        count = len(timers)
        await use()
        assert len(timers) == count + 1
    assert [timer[2] for timer in timers] == ["cancelled"] * 3 + ["running"]
    delay, action, _ = timers[-1]
    assert delay == playback.IDLE_TIMEOUT
    await action(datetime(2024, 1, 1))
    assert folders() == []
    assert setup.coordinator.playback is None


async def test_leftovers_are_removed(setup: Setup) -> None:
    playback._make_directory()
    assert folders()
    await playback.async_remove_leftovers(setup.hass)
    assert folders() == []


async def test_view(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    setup.recorder.allowed = 3
    played = await setup.play()
    view = XmeyeRecordingView(setup.hass)

    async def get(request: web.Request) -> web.StreamResponse:
        return await view.get(request, **request.match_info)

    app = web.Application()
    app.router.add_get(view.url, get)
    async with TestClient(TestServer(app)) as client:

        async def status(path: str) -> int:
            async with client.get(f"/api/xmeye/recording/{path}") as response:
                return response.status

        url = f"entry/{played.token}"
        async with client.get(f"/api/xmeye/recording/{url}/playlist.m3u8") as reply:
            assert reply.status == 200
            assert reply.content_type == "application/vnd.apple.mpegurl"
            assert "0.m4s" in await reply.text()
        async with client.get(f"/api/xmeye/recording/{url}/0.m4s") as reply:
            assert reply.content_type == "video/mp4"
            assert await reply.read() == b"<0>"

        monkeypatch.setattr(playback, "FILE_TIMEOUT", 0.05)
        assert await status(f"{url}/7.m4s") == 503  # not there yet
        for wrong in (f"{url}/ffmpeg.m3u8", f"{url}/..%2F0.m4s"):
            assert await status(wrong) == 404
        for wrong in (
            "entry/wrong/0.m4s",
            "entry/%C3%A9/0.m4s",
            f"other/{played.token}/0.m4s",
        ):
            assert await status(wrong) == 410

        # Opening another recording ends requests that are waiting as well.
        monkeypatch.setattr(playback, "FILE_TIMEOUT", 5)
        waiting = asyncio.create_task(status(f"{url}/7.m4s"))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        await played.async_close()
        assert await waiting == 410

        setup.entry.state = ConfigEntryState.NOT_LOADED
        assert await status(f"{url}/0.m4s") == 410


@pytest.fixture
def real_ffmpeg(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> Setup:
    """Use the installed ffmpeg instead of the fake one."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    monkeypatch.setattr(
        playback.RecordingPlayback, "_async_start_ffmpeg", REAL_START_FFMPEG
    )
    monkeypatch.setattr(
        playback, "get_ffmpeg_manager", lambda _: SimpleNamespace(binary="ffmpeg")
    )
    setup.recorder.groups = 0
    return setup


REAL_START_FFMPEG = playback.RecordingPlayback._async_start_ffmpeg


def encoded_group(encoder: str) -> tuple[bytes, bytes]:
    """Encode a key frame and one frame that follows it."""
    options = {
        "libx264": "-bf 0 -x264-params slices=1:threads=1:log-level=none -f h264",
        "libx265": "-x265-params bframes=0:repeat-headers=1:log-level=none -f hevc",
    }[encoder]
    try:
        video = run(
            "ffmpeg -v error -f lavfi -i color=s=128x128:r=10:d=0.2"
            f" -c:v {encoder} {options} -"
        )
    except subprocess.CalledProcessError:
        pytest.skip(f"this ffmpeg has no {encoder}")
    units = video.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1")[1:]
    frames = [b"\0\0\0\1" + unit for unit in units]
    return b"".join(frames[:-1]), frames[-1]


def footage(
    video: tuple[bytes, bytes], *groups: tuple[int, float, float]
) -> list[bytes]:
    """Build runs of groups of 36 frames: how many, their length and their sound."""
    output = []
    at = 0.0
    for count, seconds, sound_seconds in groups:
        for _ in range(count):
            output.append(group(at, 36, sound_seconds, video, codec=0))
            at += seconds
    return output


async def test_real_ffmpeg_makes_what_players_need(real_ffmpeg: Setup) -> None:
    real_ffmpeg.recorder.footage = footage(encoded_group("libx265"), (21, 2.88, 2.88))
    played = await real_ffmpeg.play()
    playlist = (await played.async_playlist() or "").splitlines()
    names = ["init.mp4", *(line for line in playlist if line.endswith(".m4s"))]
    assert len(names) == 11
    paths = [await played.async_file(name) for name in names]
    video = b"".join(path.read_bytes() for path in paths if path is not None)

    probed = json.loads(
        run("ffprobe -v error -show_streams -show_packets -of json -", video)
    )
    picture, sound = probed["streams"]
    # Apple devices only play H.265 with this tag.
    assert (picture["codec_name"], picture["codec_tag_string"]) == ("hevc", "hvc1")
    assert sound["codec_name"] == "aac"
    packets = [p for p in probed["packets"] if p["codec_type"] == "video"]
    assert len(packets) == 21 * 36
    keys = [float(p["pts_time"]) for p in packets if "K" in p["flags"]]
    assert len(keys) == 21
    # 12.5 frames per second, although the recording says 12.
    assert keys[-1] - keys[0] == pytest.approx(20 * 2.88, abs=0.05)


@pytest.mark.parametrize(
    "groups",
    [
        pytest.param([(104, 2.88, 2.88)], id="steady"),
        pytest.param([(52, 2.88, 2.88), (35, 4.32, 4.32)], id="dusk"),
        pytest.param([(35, 4.32, 4.32), (52, 2.88, 2.88)], id="dawn"),
        pytest.param([(70, 4.32, 0)], id="night without sound"),
        pytest.param([(104, 2.88, 0)], id="day without sound"),
        pytest.param([(1, 2.88, 2.38), (103, 2.88, 2.88)], id="sound starts late"),
        pytest.param([(40, 2.88, 2.88), (1, 43, 2.88), (49, 2.88, 2.88)], id="gap"),
        pytest.param(
            [(40, 2.88, 2.88), (1, 70, 2.88), (39, 2.88, 2.88)], id="long gap"
        ),
    ],
)
async def test_every_promised_segment_exists(
    real_ffmpeg: Setup, groups: list[tuple[int, float, float]]
) -> None:
    """The player freezes on a segment that is listed but never comes."""
    real_ffmpeg.recorder.footage = footage(encoded_group("libx264"), *groups)
    end = START + timedelta(seconds=sum(count * length for count, length, _ in groups))
    played = await real_ffmpeg.play(end=end.replace(microsecond=0))
    playlist = (await played.async_playlist() or "").splitlines()
    names = [line for line in playlist if line.endswith(".m4s")]
    paths = [await played.async_file(name) for name in names]
    assert None not in paths

    # Each also has to hold about the time that the player expects in it.
    written = (paths[0].with_name("ffmpeg.m3u8")).read_text().splitlines()
    gap = max(length for _, length, _ in groups)
    for lines in (playlist, written):
        assert len([line for line in lines if line.startswith("#EXTINF")]) >= len(names)
    starts = []
    for lines in (playlist, written):
        at, all_starts = 0.0, []
        for line in lines:
            if line.startswith("#EXTINF:"):
                all_starts.append(at)
                at += float(line[8:].split(",")[0])
        starts.append(all_starts[: len(names)])
    for promised, real in zip(*starts, strict=True):
        assert abs(promised - real) < max(6, gap)


async def test_reason_why_ffmpeg_fails_is_reported(
    real_ffmpeg: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_ffmpeg.recorder.footage = footage(encoded_group("libx264"), (1, 3, 3))
    monkeypatch.setattr(
        playback.RecordingMuxer, "_matroska_header", lambda _: b"not a video"
    )
    with pytest.raises(PlaybackError, match=r"ffmpeg could not convert .*: .+"):
        await real_ffmpeg.play()

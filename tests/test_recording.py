"""Tests for reading the format recorders store video in."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import shutil
import struct
import subprocess
from typing import Any

import pytest
from xmeye_recording import RecordingError, RecordingMuxer

START = datetime(2024, 1, 1, 10)
# The start of a key frame and of a following frame in both formats.
HEVC = (b"\0\0\0\1\x40\1" + b"k" * 50, b"\0\0\0\1\2\1" + b"p" * 20)
H264 = (b"\0\0\0\1\x67\x42" + b"k" * 50, b"\0\0\0\1\x41\x9a" + b"p" * 20)


def key_frame(
    data: bytes, clock: datetime, codec: int = 0x53, fps: int = 12, marker: int = 0xFC
) -> bytes:
    packed = (
        clock.year - 2000 << 26
        | clock.month << 22
        | clock.day << 17
        | clock.hour << 12
        | clock.minute << 6
        | clock.second
    )
    return (
        bytes((0, 0, 1, marker, codec, fps, 0x20, 0x44))
        + struct.pack("<II", packed, len(data))
        + data
    )


def next_frame(data: bytes) -> bytes:
    return b"\0\0\1\xfd" + struct.pack("<I", len(data)) + data


def sound(seconds: float, codec: int = 0x0E) -> bytes:
    data = b"\xd5" * round(seconds * 8000)
    return bytes((0, 0, 1, 0xFA, codec, 2)) + struct.pack("<H", len(data)) + data


def group(
    at: float, frames: int, sound_seconds: float = 0.0, video: Any = HEVC, **header: Any
) -> bytes:
    """Build a key frame with what follows it, like a recorder stores it."""
    clock = START + timedelta(seconds=int(at))
    output = b"\0\0\1\xf9\x0e\0\x08\0" + bytes(8)
    output += key_frame(video[0], clock, **header)
    for _ in range(frames - 1):
        output += next_frame(video[1])
    while sound_seconds > 0.001:
        output += sound(min(sound_seconds, 0.04))
        sound_seconds -= 0.04
    return output


def convert(
    data: bytes, step: int = 32768, end: datetime | None = None
) -> tuple[RecordingMuxer, bytes]:
    muxer = RecordingMuxer(end)
    output = b"".join(
        muxer.feed(data[index : index + step]) for index in range(0, len(data), step)
    )
    return muxer, output + muxer.finish()


def test_reads_codec_size_and_clock() -> None:
    muxer, output = convert(group(0, 12) + group(1, 12))
    assert muxer.codec == "hevc"
    assert muxer.first_clock == START
    assert not muxer.has_sound
    # 2304 x 2592, of which the header has the highest bits in the codec byte.
    assert b"\xb0" + (2).to_bytes(1, "big") not in output[:4]
    assert (2304).to_bytes(2, "big") + b"\xba" in output
    assert (2592).to_bytes(2, "big") in output


@pytest.mark.parametrize(
    ("video", "codec", "expected"),
    [
        (H264, 0x02, "h264"),
        (H264, 0x12, "h264"),
        (HEVC, 0x03, "hevc"),
        (HEVC, 0x13, "hevc"),
        (HEVC, 0x12, "hevc"),  # the video itself is right, not the header
        ((b"unknown", b""), 0x53, "hevc"),
        ((b"unknown", b""), 0x52, "h264"),
    ],
)
def test_codec(video: Any, codec: int, expected: str) -> None:
    assert convert(group(0, 3, video=video, codec=codec))[0].codec == expected


def test_unknown_codec_is_refused() -> None:
    with pytest.raises(RecordingError, match="format 1"):
        convert(group(0, 3, video=(b"mpeg4", b""), codec=1))


def test_result_does_not_depend_on_how_the_data_arrives() -> None:
    data = group(0, 12, 1) + group(1, 12, 1) + group(2, 5, 0.4)
    assert convert(data, 1)[1] == convert(data, 7)[1] == convert(data)[1]


def test_sound_decides_the_frame_rate() -> None:
    """The header of a camera doing 12.5 or 8.33 frames per second says 12."""
    for seconds in (2.88, 4.32):
        data = b"".join(group(index * seconds, 36, seconds) for index in range(20))
        muxer = convert(data)[0]
        assert muxer.has_sound
        assert muxer.duration == pytest.approx(20 * seconds, abs=0.1)


def test_clock_corrects_the_frame_rate_without_sound() -> None:
    data = b"".join(group(index * 4.32, 36) for index in range(40))
    assert convert(data)[0].duration == pytest.approx(40 * 4.32, abs=3)


def test_missing_footage_leaves_a_gap_of_its_length() -> None:
    data = group(0, 24, 2) + group(2, 24, 2) + group(34, 24, 2) + group(36, 24, 2)
    assert convert(data)[0].duration == pytest.approx(38, abs=2)

    # Also a long one, as long as it can be part of what was asked for.
    data = group(0, 24, 2) + group(2, 24, 2) + group(150, 24, 2) + group(152, 24, 2)
    end = START + timedelta(minutes=5)
    assert convert(data, end=end)[0].duration == pytest.approx(154, abs=2)


def test_gap_does_not_change_the_frame_rate_after_it() -> None:
    muxer = RecordingMuxer()
    lengths = []
    for at in (0, 3, 6, 49, 52, 55, 58, 61):
        before = muxer.duration
        muxer.feed(group(at, 36))
        lengths.append(muxer.duration - before)
    assert lengths[4:] == pytest.approx([3, 3, 3, 3])
    assert muxer.duration == pytest.approx(61, abs=2)


def test_setting_the_clock_does_not_count_as_footage() -> None:
    data = b"".join(
        group(at, 24, 2) for at in (0, 2, 4, 3600, 3602, 3604, 60, 62, 64, 66)
    )
    end = START + timedelta(minutes=5)
    assert convert(data, end=end)[0].duration == pytest.approx(20, abs=2)


def test_starts_at_the_first_key_frame() -> None:
    middle = b"rest of a frame" + next_frame(HEVC[1]) + sound(0.04)
    whole = group(0, 12, 1) + group(1, 12, 1)
    assert convert(middle + whole)[1] == convert(whole)[1]


def test_frame_cut_off_at_the_end_is_left_out() -> None:
    whole = group(0, 12) + group(1, 12)
    assert convert(whole + next_frame(HEVC[1])[:-3])[1] == convert(whole)[1]


def test_damage_costs_only_the_damaged_frame() -> None:
    damaged = next_frame(b"x" * 500)[:100]
    tail = next_frame(HEVC[1])
    _, output = convert(group(0, 2) + damaged + tail + group(1, 2))
    assert b"xxx" not in output
    assert output.count(HEVC[1]) == 3

    # A length that makes no sense would otherwise swallow everything after it.
    absurd = b"\0\0\1\xfd\xff\xff\xff\x7f"
    _, output = convert(group(0, 2) + absurd + tail + group(1, 2))
    assert output.count(HEVC[1]) == 3


def test_pictures_and_unknown_sound_are_left_out() -> None:
    jpeg = key_frame(b"\xff\xd8picture", START, marker=0xFE)
    muxer, output = convert(group(0, 2) + jpeg + sound(0.04, codec=7) + group(1, 2))
    assert b"picture" not in output
    assert not muxer.has_sound


def test_nothing_playable_gives_nothing() -> None:
    assert convert(b"")[1] == convert(b"noise" * 100)[1] == b""


def run(command: str, data: bytes = b"") -> bytes:
    """Run a command that has to succeed without a word of complaint."""
    result = subprocess.run(  # noqa: S603
        command.split(), input=data, check=True, capture_output=True
    )
    assert result.stderr == b""
    return result.stdout


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("sound_codec", [None, 0x0E, 0x0A])
def test_ffmpeg_reads_the_result(sound_codec: int | None) -> None:
    """Check against the real thing, with real video."""
    try:
        video = run(
            "ffmpeg -v error -f lavfi -i testsrc2=s=2304x256:r=10:d=6 -c:v libx264"
            " -g 20 -bf 0 -x264-params scenecut=0:slices=1:threads=1 -f h264 -"
        )
    except subprocess.CalledProcessError:
        pytest.skip("this ffmpeg cannot make the test video")

    frames: list[tuple[bool, bytes]] = []
    units = b""
    for unit in video.replace(b"\0\0\0\1", b"\0\0\1").split(b"\0\0\1")[1:]:
        units += b"\0\0\1" + unit
        if unit[0] & 0x1F in (1, 5):
            frames.append((unit[0] & 0x1F == 5, units))
            units = b""
    assert len(frames) == 60

    data = b""
    for index, (key, frame) in enumerate(frames):
        # Claims 12 frames per second, while it really is 10.
        clock = START + timedelta(seconds=index // 10)
        data += key_frame(frame, clock, codec=0x12) if key else next_frame(frame)
        if sound_codec is not None:
            data += sound(0.1, sound_codec)
    muxer, output = convert(data)
    assert muxer.duration == pytest.approx(6, abs=0.01 if sound_codec else 1.5)

    mp4 = run(
        "ffmpeg -v error -f matroska -i - -c:v copy -c:a aac"
        " -movflags frag_keyframe+empty_moov -f mp4 -",
        output,
    )
    streams = json.loads(
        run("ffprobe -v error -count_frames -show_streams -of json -", mp4)
    )["streams"]
    assert streams[0]["codec_name"] == "h264"
    assert streams[0]["nb_read_frames"] == "60"
    assert [s["codec_name"] for s in streams[1:]] == (["aac"] if sound_codec else [])

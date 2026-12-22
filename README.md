# XMEye for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz)
[![Validate](https://github.com/TheJenos/xmeye-control/actions/workflows/validate.yml/badge.svg)](https://github.com/TheJenos/xmeye-control/actions/workflows/validate.yml)
[![Release](https://img.shields.io/github/v/release/TheJenos/xmeye-control?display_name=tag&sort=semver)](https://github.com/TheJenos/xmeye-control/releases)

A Home Assistant integration for **Xiongmai** DVRs, NVRs and IP cameras — the
enormous family of cheap recorders sold under **XMEye**, **iCSee**, **Sofia**
and a hundred OEM badges, whose RTSP banner reads `H264DVR` and which listen on
TCP port **34567**.

These devices speak DVRIP, not ONVIF. This integration talks DVRIP directly, so
it works on hardware where the generic ONVIF integration finds nothing.

The headline feature: **your DVR becomes a Home Assistant speaker.** Point
`tts.speak` at it and the device's own speaker talks.

## What you get

| Platform | Entities |
| --- | --- |
| `camera` | One per channel — JPEG snapshots over DVRIP, live video over RTSP |
| `media_player` | The recorder's speaker, **plus one per camera** — all driven over the OPTalk backchannel |
| `binary_sensor` | Per-channel *recording*, *signal* and *alarm*, plus optional *person* and *vehicle* |
| `sensor` | Per-channel bitrate and, optionally, a *description* of the picture; device uptime; storage total / free / used |
| `button` | Reboot |

Each camera is a device of its own, connected through the recorder, with its
camera, sensors and speaker on it.

Plus [a page in the sidebar](#the-xmeye-page) with live video and a timeline of
the recordings, the same recordings in the media browser, and services for
PTZ, renaming channels, setting the device clock and searching recordings.

## Installation

### HACS

[![Open your Home Assistant instance and open this repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=TheJenos&repository=xmeye-control&category=integration)

Click the button above, install **XMEye (Xiongmai / Sofia DVRIP)**, then restart
Home Assistant.

Or add it by hand:

1. HACS → ⋮ → **Custom repositories**
2. Add `https://github.com/TheJenos/xmeye-control` as an **Integration**
3. Install **XMEye (Xiongmai / Sofia DVRIP)**, then restart Home Assistant

Either way, finish with
[**Settings → Devices & Services → Add Integration → XMEye**](https://my.home-assistant.io/redirect/config_flow_start/?domain=xmeye).

### Manual

Download `xmeye.zip` from the
[latest release](https://github.com/TheJenos/xmeye-control/releases/latest) and
unzip it into your Home Assistant `config/` directory — it is laid out so the
files land in `config/custom_components/xmeye/`. Then restart Home Assistant.

## Setup

You need the device's IP, the DVRIP port (**34567**, not the web or RTSP port)
and an account on the recorder. `admin` with an empty password is the factory
default — if that still works, change it.

Home Assistant connects once to verify the credentials and reads the serial
number to identify the device.

### Options

| Option | Default | Notes |
| --- | --- | --- |
| Polling interval | 30 s | Also keeps the DVRIP session alive |
| RTSP port | 554 | |
| Stream quality | Sub stream | Main stream is sharper but much heavier |
| RTSP URL template | see below | Only touch this if live video fails |
| Talk channel | -1 | -1 = the recorder's own speaker output |
| Speakers for individual cameras | Cameras the recorder can talk to | Also *every channel in use*, or *none* |
| Hide unused channels | on | Skip channels with no camera attached |
| Describe cameras and detect people and vehicles | off | Experimental, see [below](#descriptions-and-detection-experimental) |
| Look for people and vehicles every | 60 s | At least 10 s; 0 = only when the recorder reports motion |
| Detection cutoff | 0.4 | How certain a detection must be, 0.3 to 0.9 |

The default RTSP template is Xiongmai's stock path:

```
rtsp://{host}:{rtsp_port}/user={username}&password={password}&channel={channel}&stream={stream}.sdp?
```

`{channel}` is 1-based here, matching the RTSP path (DVRIP itself counts from 0).

## Speaking through the device

Any audio Home Assistant can hand over is transcoded to 8 kHz mono G.711 A-law
and streamed to the speaker in real time.

You get two kinds of speaker entity:

- **`media_player.<device>_speaker`** — the recorder's own audio output.
- **`media_player.<camera>_speaker`** — one per camera, so you can speak
  through a *single* camera rather than the whole site.

Point TTS at whichever you want:

```yaml
action: tts.speak
target:
  entity_id: tts.google_translate_en_com
data:
  # One camera only — the person at the driveway hears this, nobody else
  media_player_entity_id: media_player.driveway_speaker
  message: Please leave the package at the door.
```

A doorbell chime, or anything else from a media source:

```yaml
action: media_player.play_media
target:
  entity_id: media_player.driveway_speaker
data:
  media_content_id: media-source://media_source/local/doorbell.mp3
  media_content_type: music
```

`media_player.media_stop` cuts playback short.

### How audio reaches one camera

Xiongmai hardware offers two routes to a single camera, and which one works is
entirely down to firmware:

| Route | What happens |
| --- | --- |
| `direct` | Home Assistant opens its own session to the camera's IP address and uses its speaker. Reliable wherever the camera is reachable. |
| `channel` | The recorder is asked to send the sound to that camera. Recorders that can do this say so, and then every camera in use gets a speaker. |

You don't have to know which. Both are tried in turn, and whichever worked is
remembered for next time — visible in the entity's `talk_route` attribute. If
neither works, the error names both attempts and why each failed.

For the direct route, credentials come from the camera entry in the recorder's
table, falling back to the recorder's own username and password. Most firmware
masks stored camera passwords on read, so the fallback is the normal case — it
works out of the box for kit sold as a bundle. If a camera has its own separate
password, add that camera to Home Assistant as its own XMEye device.

> **Not every camera has a speaker.** The sound only comes out of cameras that
> have one. On a DVR with analog cameras, audio out is usually a single jack on
> the recorder. Set the option to *every channel in use* to try per-camera talk
> on a recorder that does not say it supports it.

## PTZ

`xmeye.ptz` targets a camera entity; the channel is taken from the entity.

```yaml
action: xmeye.ptz
target:
  entity_id: camera.driveway
data:
  command: DirectionLeft
  step: 4
  duration: 0.5
```

Directional and zoom commands run continuously. Passing `duration` stops the
move automatically; otherwise call `xmeye.ptz_stop` with the same command.

Commands: `DirectionUp` / `Down` / `Left` / `Right` (plus the four diagonals),
`ZoomTile` / `ZoomWide`, `FocusNear` / `FocusFar`, `IrisSmall` / `IrisLarge`,
`SetPreset` / `GotoPreset` / `ClearPreset`, `StartTour` / `StopTour`.

## Descriptions and detection (experimental)

Switch on **Describe cameras and detect people and vehicles** in the options and
each camera gets a *person*, a *vehicle* and a *description* sensor. Every minute,
a snapshot of each camera is checked by
[Mirage](https://cactuscompute.com/blog/mirage), a small vision model that runs on
your Home Assistant machine. When the recorder reports motion, up to three more
snapshots are checked straight away. Pictures are not uploaded.

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.driveway_person
    to: "on"
actions:
  - action: notify.notify
    data:
      message: "Driveway: {{ states('sensor.driveway_description') }}"
```

The person and vehicle sensors stay on while Mirage keeps seeing someone, and
turn off about 30 seconds after a check that no longer does. So a parked car
keeps the *vehicle* sensor on. Their `confidence` attribute helps you choose a
cutoff.

Change how often cameras are checked with **Look for people and vehicles every**.
Each check keeps a small computer busy for a few seconds per camera, one camera at
a time, so with many cameras a round can take longer than the setting. Set it to
0 to check only when the recorder reports motion; many recorders never do, and
then the sensors never turn on.

### Descriptions

A description reads like *Person in white shirt, white car, tree. Street, night.*
It is made from a snapshot when Home Assistant starts, after each motion event,
whenever a person or vehicle is seen, and every five minutes; change that with
**Describe every** in the options. The `captured` attribute says when. To refresh
one yourself:

```yaml
action: xmeye.describe
target:
  entity_id: camera.driveway
response_variable: seen # seen["camera.driveway"].description
```

Descriptions are in English. **They are often wrong, by day as well as at night.**
In a look at 20 random test photos, about half named the main subject correctly;
others took sheep for an elephant or a bus for a train. Treat them as a hint, and
do not automate on their wording.

### How reliable it is

**Do not rely on this as a security alarm.** *Off* means nothing was recognised,
not that nobody is there; the *alarm* sensor still reports every motion event.
In a test on 285 public photos, using a cutoff of 0.3:

| | Day | Night |
| --- | --- | --- |
| Person, near or mid-distance | 36 of 40 | 37 of 40 |
| Person, far away | 15 of 20 | 13 of 20 |
| Vehicle | 15 of 20 | 18 of 20 |

The default of 0.4 gives fewer false detections but misses more. In the dark,
animals are sometimes taken for people. Infrared pictures of people were not
part of the test.

### What it needs

- Home Assistant 2025.5 or newer, on 64-bit Intel/AMD or ARM.
- About 23 MB of downloads plus a few Python packages, fetched the first time you
  switch it on, and about 175 MB of memory while it is active.

Mirage runs in a separate process, so a crash there does not affect Home
Assistant. Its usage reporting is switched off.

## Other services

```yaml
# Sync the recorder's clock to Home Assistant's
action: xmeye.set_time
data:
  device_id: !input recorder

# Rename a channel on the device itself (0-based)
action: xmeye.set_channel_title
data:
  device_id: !input recorder
  channel: 0
  title: Front door

# List what's on the disk
action: xmeye.search_recordings
data:
  device_id: !input recorder
  channel: 0
  start: "2026-09-13 00:00:00"
  end: "2026-09-13 23:59:59"
response_variable: found
```

## The XMEye page

The integration adds **XMEye** to the sidebar; there is nothing to set up. It
starts with a picture of every camera, refreshed about every ten seconds, with
what it shows if [descriptions and detection](#descriptions-and-detection-experimental)
are on. Pick a camera to watch it live, with its day below on a timeline:

- **Grey** is recorded. Click anywhere to play from there; the video starts right
  at that time instead of loading everything before it. Playing goes on into the
  next recording by itself.
- **Orange, blue and red** marks are people, vehicles and alarms, from the history
  of the sensors. The list next to the video has the same to click on. Home
  Assistant keeps ten days of history unless you changed that.
- Drag the timeline to move it. Zoom with the buttons, two fingers, or the mouse
  wheel while holding <kbd>Ctrl</kbd>. The arrow keys move 30 seconds.
- Switching to another camera stays at the same time.

To take it out of the sidebar, use **Edit sidebar** in your Home Assistant profile.
It shows only cameras that a user is allowed to see.

## Watching recordings

The [XMEye page](#the-xmeye-page) is the quickest way. For playing a recording on
a TV or another media player, open **Media → XMEye**, then pick the recorder, a
camera, a day and a time. Recordings are offered in pieces of five minutes, for the last 14 days.

A recording starts playing while it is still being fetched from the recorder.
Skipping ahead works too, but has to wait until the recorder has sent that part.

- Most recorders store H.265, which is passed on as it is. Whether it plays
  depends on your browser and device. If the picture stays black, try another one,
  or set the camera to H.264 in the recorder.
- One recording plays at a time per recorder. Opening another one stops the first.

## How it works

`dvrip.py` is a standalone asyncio implementation of the protocol, with no Home
Assistant imports — it can be lifted out and used on its own.

Every frame is a 20-byte header (`0xFF`, session id, sequence, command id,
payload length) followed by a JSON body terminated with `\n\0`. Logging in hashes
the password with Xiongmai's "Sofia" scheme: MD5, then each pair of adjacent
bytes summed modulo 62 into an alphanumeric alphabet, giving 8 characters. The
empty password is famously `tlJwpbo6`.

Audio takes a different path: claim the talk channel (`1434`), start it (`1430`),
then stream `1432` frames, each an 8-byte media header followed by 320 A-law
samples — 40 ms of audio — paced in real time so the device's jitter buffer
keeps up.

One TCP session is shared by every entity for a device, with requests serialised
behind a lock, because DVRIP matches replies to requests purely by arrival order.

Talking and recordings are the exceptions. A recorder lets a connection talk
once, and play back once, and refuses every later try with `Ret 103` until the
connection is closed. So each sound and each recording gets a connection of its
own. A recording arrives as video with a small header on every frame and the
sound in between. `recording.py` takes that apart and works out the timing,
ffmpeg repackages it without re-encoding the picture, and Home Assistant's HLS
player shows it.

## Known limits

- **Alarms depend on the firmware.** The *alarm* sensor needs the device to push
  alarm events over the control connection, which not every model does.
- **Uptime units vary.** `DeviceRunTime` is minutes on the firmware this was
  built against, but Xiongmai is not consistent across OEMs.
- **Talk is one-way.** Home Assistant → device only. There is no audio return.
- **Camera speakers may all sound in one place.** A recorder can accept sound
  for a camera and still play it through a single speaker. Each sound gets a
  connection of its own, and whether two can play at once is up to the
  recorder.
- **Snapshots go over DVRIP**, not HTTP, so they share the control connection
  and are rate-limited by it.

## Development

```bash
uvx --with pytest-asyncio pytest -q     # protocol tests, no HA install needed

pip install -r requirements-test.txt    # ...or the full suite, entity tests included
pytest -q

uvx ruff check custom_components tests
uvx ruff format custom_components tests
```

`requirements-test.txt` carries the runtime requirements of the Home Assistant
components this integration depends on. Home Assistant installs those lazily at
runtime, so importing `homeassistant.components.ffmpeg` in a test fails without
them.

The protocol tests drive a fake DVRIP server, covering framing, the Sofia hash,
channel merging, snapshot reassembly, per-channel talk claims and audio
packetisation without hardware. The entity tests cover speaker route selection
and fallback; they skip themselves when Home Assistant is not installed.

### Cutting a release

Releases are automated. Bump `version` in
[`custom_components/xmeye/manifest.json`](custom_components/xmeye/manifest.json)
and merge to `main` — that is the whole process.

On every push to `main` the [release workflow](.github/workflows/release.yml)
reads that version and looks for a matching `v<version>` tag. If one already
exists nothing happens, so ordinary commits never produce a release. If it does
not, the full validation suite runs, and only once hassfest, HACS, ruff and the
tests are all green does it tag the commit, publish a release with generated
notes, and attach `xmeye.zip`.

Because the check is "does this tag exist" rather than "did this file change",
the workflow is safe to re-run and copes with force pushes and squashed merges.
It can also be triggered by hand from the Actions tab.

## Legacy Node.js library

This project began as a Node.js library and CLI for the same protocol. It now
lives in [`legacy/`](legacy/) — unmaintained, but a useful protocol reference.

## License

MIT

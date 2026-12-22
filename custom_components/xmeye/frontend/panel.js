/**
 * The XMEye page: live cameras, and recordings on a timeline.
 *
 * Plain JavaScript without a build step. Home Assistant creates the element and
 * sets `hass`, `narrow` and `route` on it.
 *
 * Recorders keep local time without a time zone. Such a time is held here as the
 * number of seconds since 1970 as if it were UTC, called "wall" time, so that a
 * change to or from summer time never gets in the way of the arithmetic.
 */

const DAY = 86400;
const SNAPSHOT_SECONDS = 10;
const REFRESH_SECONDS = 60;
// Sightings closer together than this are shown as one.
const MERGE_SECONDS = 60;
// A sighting is played from a little before, to see somebody arrive.
const SIGHTING_LEAD = 5;
const MAX_LISTED = 200;
const PLAYER = "hls-1.6.15.light.js";
const SPANS = [
  [DAY, "24 h"],
  [6 * 3600, "6 h"],
  [3600, "1 h"],
  [600, "10 min"],
];
const SPEEDS = [1, 2, 4];
const STEP = 30;
const SIGHTINGS = {
  person: { name: "Person", icon: "person", color: "var(--xm-person)" },
  vehicle: { name: "Vehicle", icon: "car", color: "var(--xm-vehicle)" },
  alarm: { name: "Alarm", icon: "bell", color: "var(--xm-alarm)" },
};

const ICONS = {
  back: "M20 11v2H8l5.5 5.5-1.42 1.42L4.16 12l7.92-7.92L13.5 5.5 8 11h12z",
  play: "M8 5.14v14l11-7-11-7z",
  pause: "M14 19h4V5h-4v14zM6 19h4V5H6v14z",
  sound:
    "M14 3.23v2.06a7 7 0 010 13.42v2.06a9 9 0 000-17.54zM16.5 12A4.5 4.5 0 0014 7.97v8.05A4.5 4.5 0 0016.5 12zM3 9v6h4l5 5V4L7 9H3z",
  muted:
    "M3 9v6h4l5 5V4L7 9H3zM21.5 9.9l-1.4-1.4-2.1 2.1-2.1-2.1-1.4 1.4 2.1 2.1-2.1 2.1 1.4 1.4 2.1-2.1 2.1 2.1 1.4-1.4-2.1-2.1 2.1-2.1z",
  fullscreen:
    "M5 5h5v2H7v3H5V5zm9 0h5v5h-2V7h-3V5zm3 9h2v5h-5v-2h3v-3zm-7 3v2H5v-5h2v3h3z",
  previous: "M15.41 16.58L10.83 12l4.58-4.59L14 6l-6 6 6 6 1.41-1.42z",
  next: "M8.59 16.58L13.17 12 8.59 7.41 10 6l6 6-6 6-1.41-1.42z",
  info: "M11 9h2V7h-2v2zm1 11a8 8 0 110-16 8 8 0 010 16zm0-18a10 10 0 100 20 10 10 0 000-20zm-1 15h2v-6h-2v6z",
  person:
    "M12 4a4 4 0 110 8 4 4 0 010-8zm0 10c4.42 0 8 1.79 8 4v2H4v-2c0-2.21 3.58-4 8-4z",
  car: "M18.92 6A1.5 1.5 0 0017.5 5h-11c-.66 0-1.22.42-1.42 1L3 12v8a1 1 0 001 1h1a1 1 0 001-1v-1h12v1a1 1 0 001 1h1a1 1 0 001-1v-8l-2.08-6zM6.5 16a1.5 1.5 0 110-3 1.5 1.5 0 010 3zm11 0a1.5 1.5 0 110-3 1.5 1.5 0 010 3zM5 11l1.5-4.5h11L19 11H5z",
  bell: "M21 19v1H3v-1l2-2v-6a7 7 0 015-6.71V4a2 2 0 114 0v.29A7 7 0 0119 11v6l2 2zm-7 2a2 2 0 11-4 0h4z",
};

const STYLE = `
  :host {
    --xm-person: var(--orange-color, #ff9800);
    --xm-vehicle: var(--light-blue-color, #03a9f4);
    --xm-alarm: var(--red-color, #f44336);
    --xm-left: var(--safe-area-content-inset-left, var(--safe-area-inset-left, 0px));
    --xm-right: var(--safe-area-content-inset-right, var(--safe-area-inset-right, 0px));
    --xm-space: 16px;
    --xm-recording: var(--secondary-text-color, #727272);
    display: block;
    min-height: 100%;
    color: var(--primary-text-color);
    background: var(--primary-background-color);
    font-family: var(--ha-font-family-body, Roboto, sans-serif);
    -webkit-font-smoothing: antialiased;
  }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  button, select, input {
    font: inherit;
    color: inherit;
  }
  button { cursor: pointer; }
  button:disabled { cursor: default; opacity: 0.4; }
  :focus-visible {
    outline: 2px solid var(--primary-color);
    outline-offset: 2px;
  }
  svg { width: 24px; height: 24px; fill: currentColor; flex: none; display: block; }

  header {
    position: sticky;
    top: 0;
    z-index: 4;
    display: flex;
    align-items: center;
    gap: 4px;
    /* Home Assistant leaves notches and the status bar to the page. */
    height: calc(var(--header-height, 56px) + var(--safe-area-inset-top, 0px));
    padding: var(--safe-area-inset-top, 0px) calc(12px + var(--xm-right)) 0 calc(12px + var(--xm-left));
    color: var(--app-header-text-color, var(--text-primary-color));
    background: var(--app-header-background-color, var(--primary-color));
    border-bottom: var(--app-header-border-bottom, none);
  }
  h1 {
    margin: 0 0 0 8px;
    font-size: 20px;
    font-weight: 400;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-width: 44px;
    height: 44px;
    padding: 0 8px;
    border: 0;
    border-radius: 22px;
    background: none;
  }
  .icon:hover:not(:disabled) { background: rgba(127, 127, 127, 0.18); }

  main {
    max-width: 1600px;
    margin: 0 auto;
    padding: var(--xm-space) calc(var(--xm-space) + var(--xm-right))
      calc(var(--xm-space) + var(--safe-area-inset-bottom, 0px)) calc(var(--xm-space) + var(--xm-left));
  }
  h2 { margin: 24px 0 12px; font-size: 16px; font-weight: 500; }
  h2:first-child { margin-top: 0; }
  .grid {
    display: grid;
    gap: 16px;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr));
  }
  .card {
    background: var(--ha-card-background, var(--card-background-color, #fff));
    border: var(--ha-card-border-width, 1px) solid
      var(--ha-card-border-color, var(--divider-color));
    border-radius: var(--ha-card-border-radius, 12px);
    overflow: hidden;
  }
  .tile { display: block; width: 100%; padding: 0; text-align: start; }
  .tile:hover { border-color: var(--primary-color); }
  .picture {
    position: relative;
    display: block;
    aspect-ratio: 16 / 9;
    background: #000;
  }
  .picture img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .picture .none {
    position: absolute;
    inset: 0;
    display: grid;
    place-content: center;
    color: #bdbdbd;
    font-size: 14px;
  }
  .about { display: block; padding: 12px 16px 14px; }
  .name { display: flex; align-items: center; gap: 8px; min-height: 24px; }
  .name b { font-weight: 500; flex: 1; min-width: 0; overflow-wrap: anywhere; }
  .words {
    display: block;
    margin-top: 4px;
    font-size: 14px;
    line-height: 20px;
    color: var(--secondary-text-color);
  }
  .tile .words {
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .seen { display: inline-flex; align-items: center; gap: 4px; font-size: 13px; }
  .seen svg { width: 18px; height: 18px; }

  .switch {
    display: flex;
    gap: 8px;
    overflow-x: auto;
    margin: 0 0 12px;
    padding: 2px;
    scrollbar-width: none;
  }
  .pill {
    flex: none;
    min-height: 36px;
    padding: 0 14px;
    border: 1px solid var(--divider-color);
    border-radius: 18px;
    background: none;
    white-space: nowrap;
  }
  .pill:hover { border-color: var(--primary-color); }
  .pill[aria-pressed="true"] {
    border-color: var(--primary-color);
    background: var(--primary-color);
    color: var(--text-primary-color, #fff);
  }

  .detail { display: grid; gap: 16px; grid-template-columns: minmax(0, 1fr) 300px; }
  .detail > div { min-width: 0; }
  .stage {
    position: relative;
    background: #000;
    color: #fff;
    aspect-ratio: 16 / 9;
    /* Leaves room for the controls and the timeline without scrolling. */
    max-height: calc(100vh - 340px);
    min-height: 200px;
    width: 100%;
  }
  .stage:fullscreen { max-height: none; }
  .stage video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
  .over {
    position: absolute;
    inset: 0;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 12px;
    padding: 24px;
    text-align: center;
    background: rgba(0, 0, 0, 0.55);
  }
  .over p { margin: 0; max-width: 46ch; line-height: 1.4; }
  .over button {
    min-height: 40px;
    padding: 0 18px;
    border: 1px solid currentColor;
    border-radius: 20px;
    background: none;
  }
  .spinner {
    width: 36px;
    height: 36px;
    border: 3px solid rgba(255, 255, 255, 0.3);
    border-top-color: #fff;
    border-radius: 50%;
    animation: turn 1s linear infinite;
  }
  @keyframes turn { to { transform: rotate(360deg); } }
  @media (prefers-reduced-motion: reduce) { .spinner { animation-duration: 4s; } }

  .bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 4px;
    padding: 6px 8px;
  }
  .bar .group { display: flex; align-items: center; gap: 4px; margin-inline-start: auto; }
  .clock {
    margin: 0 8px;
    font-size: 18px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .live { font-weight: 500; }
  .live::before {
    content: "";
    display: inline-block;
    width: 8px;
    height: 8px;
    margin-inline-end: 8px;
    border-radius: 50%;
    background: var(--xm-alarm);
  }
  .live[aria-pressed="true"]::before { background: currentColor; }
  select, input[type="date"] {
    height: 36px;
    padding: 0 8px;
    border: 1px solid var(--divider-color);
    border-radius: 8px;
    background: var(--card-background-color, #fff);
    color-scheme: light dark;
  }

  .timeline {
    position: relative;
    height: 84px;
    border-top: 1px solid var(--divider-color);
    cursor: pointer;
    touch-action: pan-y;
    user-select: none;
    -webkit-user-select: none;
  }
  .timeline:focus-visible { outline-offset: -2px; }
  .timeline canvas { position: absolute; inset: 0; width: 100%; height: 100%; }
  .hint {
    position: absolute;
    top: 2px;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 12px;
    line-height: 16px;
    font-variant-numeric: tabular-nums;
    color: var(--primary-background-color);
    background: var(--primary-text-color);
    pointer-events: none;
    transform: translateX(-50%);
    white-space: nowrap;
  }
  .notice { padding: 8px 16px; font-size: 14px; color: var(--secondary-text-color); }

  .side { padding: 14px 16px; }
  .side h2 { margin: 18px 0 4px; }
  .side h2:first-child { margin: 0 0 4px; }
  .list { margin: 0 -16px -14px; padding: 0; list-style: none; max-height: 48vh; overflow: auto; }
  .list button {
    display: flex;
    align-items: center;
    gap: 12px;
    width: 100%;
    min-height: 44px;
    padding: 4px 16px;
    border: 0;
    background: none;
    text-align: start;
  }
  .list button:hover { background: rgba(127, 127, 127, 0.12); }
  .list time { margin-inline-start: auto; font-variant-numeric: tabular-nums; }
  .list small { color: var(--secondary-text-color); font-size: 13px; }
  .empty { padding: 48px 16px; text-align: center; color: var(--secondary-text-color); }

  @media (max-width: 900px) {
    :host { --xm-space: 8px; }
    .detail { grid-template-columns: minmax(0, 1fr); }
    .list { max-height: none; }
    .stage { max-height: 60vh; min-height: 0; }
  }
`;

/** Create an element; strings become text, never markup. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node && typeof value !== "string") node[name] = value;
    else if (value !== undefined) node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

function iconButton(name, label, onclick) {
  return el("button", { class: "icon", type: "button", "aria-label": label, title: label, onclick }, icon(name));
}

const pad = (number) => String(number).padStart(2, "0");
const dayOf = (wall) => Math.floor(wall / DAY) * DAY;

/** Read "2026-01-31 12:00:00" as wall time. */
function parseWall(text) {
  const [year, month, day, hour, minute, second] = text.split(/\D/).map(Number);
  return Date.UTC(year, month - 1, day, hour || 0, minute || 0, second || 0) / 1000;
}

function formatDay(wall) {
  const date = new Date(wall * 1000);
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
}

function formatWall(wall) {
  const date = new Date(Math.floor(wall) * 1000);
  return `${formatDay(wall)} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}`;
}

/** What went wrong, from any of the shapes Home Assistant reports it in. */
function reason(error) {
  return error?.message || error?.error?.message || (error === 3 ? "Connection lost" : String(error));
}

let hlsLibrary;
/** Load the player library that comes with the integration, once. */
function loadHls() {
  hlsLibrary ??= import(new URL(PLAYER, import.meta.url).href).then(
    (library) => library.default,
    (error) => {
      hlsLibrary = undefined;
      throw error;
    },
  );
  return hlsLibrary;
}

// What was being watched when Home Assistant took the page out, see below.
let kept = null;
const watchedHosts = new WeakSet();

/**
 * Home Assistant takes a page out after five minutes in the background. Some
 * versions leave it blank afterwards, so have it made again.
 */
function keepAlive(host) {
  if (!host?.addController || "_wasDisconnected" in host || watchedHosts.has(host)) return;
  watchedHosts.add(host);
  host.addController({
    hostConnected: () => {
      if (!host.firstChild && host.panel) host._createPanel?.(host.panel);
    },
  });
}

/** Plays one HLS address at a time in a video element. */
class Player {
  constructor(video, onproblem) {
    this.video = video;
    this._onproblem = onproblem;
    this._hls = null;
    this._url = null;
    this._load = 0;
    this._wanted = false;
    this._ending = null;
    video.addEventListener("play", () => {
      this._wanted = true;
    });
    video.addEventListener("pause", () => {
      this._wanted = false;
    });
    video.addEventListener("waiting", () => {
      if (this._ending) this._onproblem(this._ending);
    });
    video.addEventListener("error", () => this._mediaError());
  }

  /** Whether there is a video to play or pause. */
  get loaded() {
    return this._url !== null;
  }

  async load(url, { at = 0, live = false } = {}) {
    this.stop();
    const load = this._load;
    const Hls = await loadHls();
    if (load !== this._load) return;
    const { video } = this;
    this._url = url;
    if (!Hls.isSupported()) {
      // Older iPhones play HLS on their own only.
      video.src = url;
      if (at) {
        video.addEventListener(
          "loadedmetadata",
          () => {
            if (load === this._load) video.currentTime = at;
          },
          { once: true },
        );
      }
      this.play();
      return;
    }
    // Home Assistant holds a request until what it asks for is there.
    const policy = {
      default: {
        maxTimeToFirstByteMs: 30000,
        maxLoadTimeMs: 60000,
        timeoutRetry: { maxNumRetry: 2, retryDelayMs: 0, maxRetryDelayMs: 0 },
        errorRetry: { maxNumRetry: 4, retryDelayMs: 500, maxRetryDelayMs: 4000 },
      },
    };
    const hls = new Hls({
      fragLoadPolicy: policy,
      manifestLoadPolicy: policy,
      playlistLoadPolicy: policy,
      ...(live
        ? { backBufferLength: 30 }
        : // Keep all of a piece, so that moving around in it is instant.
          { startPosition: at, maxBufferLength: 600, maxMaxBufferLength: 600 }),
    });
    this._hls = hls;
    this._recovered = false;
    hls.on(Hls.Events.ERROR, (_event, data) => {
      if (hls !== this._hls) return;
      const codec =
        data.details === Hls.ErrorDetails.BUFFER_ADD_CODEC_ERROR ||
        data.details === Hls.ErrorDetails.MANIFEST_INCOMPATIBLE_CODECS_ERROR ||
        data.details === Hls.ErrorDetails.BUFFER_INCOMPATIBLE_CODECS_ERROR;
      const gone = data.response?.code === 410;
      if (codec) this._onproblem("codec");
      else if (!data.fatal && !gone) return;
      else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) this._recover();
      else {
        hls.stopLoad();
        const problem = gone ? "gone" : "failed";
        // Show what has arrived before telling that there is no more.
        if (this.has(video.currentTime + 0.5)) this._ending = problem;
        else this._onproblem(problem);
      }
    });
    // The library attaches the video again after some errors, which pauses it.
    hls.on(Hls.Events.MEDIA_ATTACHED, () => {
      if (hls === this._hls && this._wanted) this.play();
    });
    hls.loadSource(url);
    hls.attachMedia(video);
    this.play();
  }

  play() {
    this.video.play().catch(() => {
      // Not allowed before the user touches the page; the play button is there.
    });
  }

  /** Set the speed, also for when the video is attached again. */
  setSpeed(speed) {
    this.video.defaultPlaybackRate = speed;
    this.video.playbackRate = speed;
  }

  /** Whether a position can be shown without waiting. */
  has(position) {
    const { buffered } = this.video;
    for (let index = 0; index < buffered.length; index += 1) {
      if (buffered.start(index) <= position + 0.1 && position < buffered.end(index) - 0.5) return true;
    }
    return false;
  }

  _recover() {
    if (this._recovered) {
      this._onproblem("failed");
      return;
    }
    this._recovered = true;
    this._hls.recoverMediaError();
  }

  async _mediaError() {
    if (!this.loaded) return;
    if (this._hls) {
      this._recover();
      return;
    }
    // The browser gives the same reason for a missing video as for one that it
    // cannot show.
    const load = this._load;
    let problem = "failed";
    if (this.video.error?.code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) {
      const status = await fetch(this._url).then(
        (answer) => answer.status,
        () => 0,
      );
      problem = { 200: "codec", 410: "gone" }[status] || "failed";
    }
    if (load === this._load) this._onproblem(problem);
  }

  stop() {
    this._load += 1;
    this._url = null;
    this._ending = null;
    this._wanted = false;
    this._hls?.destroy();
    this._hls = null;
    if (this.video.hasAttribute("src")) {
      this.video.removeAttribute("src");
      this.video.load();
    }
  }
}

class XmeyePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._recorders = null;
    this._camera = null;
    this._shown = undefined;
    this._mode = "live";
    this._span = DAY;
    this._from = 0;
    // The day on the timeline, and the one that the recordings are of; they differ
    // until the recorder has answered.
    this._day = null;
    this._listed = null;
    this._recordings = [];
    this._sightings = [];
    this._piece = null;
    this._target = null;
    this._playing = 0;
    this._loading = 0;
    this._timers = new Set();
    this._updates = [];
    this._muted = true;
    try {
      this._muted = localStorage.getItem("xmeye-sound") !== "on";
    } catch {
      // Storage can be blocked; sound then starts off every time.
    }
  }

  set hass(hass) {
    const before = this._hass;
    this._hass = hass;
    if (this._menu) this._menu.hass = hass;
    if (!this.isConnected) return;
    if (!before) this._start();
    else if (before.entities !== hass.entities) this._loadCamerasSoon();
    if (!before || before.states !== hass.states) this._update();
    if (before && before.themes !== hass.themes) this._draw();
  }

  get hass() {
    return this._hass;
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  set route(route) {
    this._route = route;
    if (this._recorders) this._show();
  }

  connectedCallback() {
    this._visible = () => {
      if (document.hidden) return;
      this._updates.forEach((update) => update());
      this._refreshDay();
    };
    document.addEventListener("visibilitychange", this._visible);
    keepAlive(this.parentElement);
    if (this._hass) this._start();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._visible);
    if (document.hidden && this._camera && this._mode === "recording") {
      kept = { key: this._camera.key, time: this._now(), span: this._span };
    }
    this._leave();
    this._shown = undefined;
  }

  // ---- Cameras ----

  async _start() {
    this._build();
    await this._loadCameras();
  }

  _build() {
    if (this._main) return;
    this._title = el("h1", {}, "XMEye");
    this._menu = document.createElement("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    this._back = iconButton("back", "All cameras", () => this._go(null));
    this._main = el("main");
    this.shadowRoot.append(
      el("style", {}, STYLE),
      el("header", {}, this._menu, this._back, this._title),
      this._main,
    );
    this._back.hidden = true;
  }

  _loadCamerasSoon() {
    clearTimeout(this._camerasTimer);
    this._camerasTimer = setTimeout(() => {
      if (this.isConnected) this._loadCameras();
    }, 1000);
  }

  async _loadCameras() {
    let recorders;
    try {
      ({ recorders } = await this._hass.callWS({ type: "xmeye/cameras" }));
    } catch (error) {
      if (!this._recorders && this.isConnected) {
        this._main.replaceChildren(
          el("p", { class: "empty" }, `The cameras could not be loaded: ${reason(error)}`),
        );
      }
      return;
    }
    if (!this.isConnected) return;
    if (JSON.stringify(recorders) !== JSON.stringify(this._recorders)) {
      this._recorders = recorders;
      // Keep watching if the camera on screen is still the same.
      const current = this._camera && this._find(this._camera.key);
      if (!current || JSON.stringify(current) !== JSON.stringify(this._camera)) this._shown = undefined;
    }
    this._show();
  }

  _cameras() {
    const recorders = this._recorders || [];
    const names = recorders.flatMap((recorder) => recorder.cameras.map((camera) => camera.name));
    const unique = (name) => names.filter((other) => other === name).length === 1;
    return recorders.flatMap((recorder) =>
      recorder.cameras.map((camera) => ({
        ...camera,
        entry_id: recorder.entry_id,
        key: `${recorder.entry_id}/${camera.channel}`,
        label: unique(camera.name) ? camera.name : `${camera.name} (${recorder.name})`,
      })),
    );
  }

  _find(key) {
    return this._cameras().find((camera) => camera.key === key);
  }

  _go(camera) {
    const path = `${this._route?.prefix || "/xmeye"}${camera ? `/${camera.key}` : ""}`;
    history.pushState(null, "", path);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  /** Show what the address says, unless that is on screen already. */
  _show() {
    if (!this.isConnected || !this._main) return;
    const key = (this._route?.path || "").replace(/^\/+|\/+$/g, "");
    const camera = key ? this._find(key) : undefined;
    const showing = camera ? camera.key : "";
    if (this._shown === showing) return;

    // Another camera continues at the same time, to follow somebody around.
    const time = this._mode === "recording" && this._camera && camera ? this._now() : null;
    this._leave();
    this._shown = showing;
    this._camera = camera || null;
    this._back.hidden = !camera;
    this._title.textContent = camera ? camera.label : "XMEye";
    if (camera) this._showCamera(camera, time);
    else this._showAll();
    this._update();
  }

  /** Stop everything that belongs to what is on screen. */
  _leave() {
    this._playing += 1;
    this._loading += 1;
    this._player?.stop();
    this._player = null;
    this._video = null;
    this._canvas = null;
    this._resize?.disconnect();
    this._timers.forEach((timer) => clearInterval(timer));
    this._timers.clear();
    clearTimeout(this._stepTimer);
    clearTimeout(this._dateTimer);
    this._dateTimer = 0;
    this._updates = [];
    this._piece = null;
    this._target = null;
  }

  _every(seconds, action) {
    this._timers.add(
      setInterval(() => {
        if (!document.hidden) action();
      }, seconds * 1000),
    );
  }

  /** Bring what depends on entities up to date, at most once per picture. */
  _update() {
    if (this._updating) return;
    this._updating = true;
    requestAnimationFrame(() => {
      this._updating = false;
      this._updates.forEach((update) => update());
    });
  }

  _state(camera, name) {
    return this._hass.states[camera.entities[name]];
  }

  _online(camera) {
    const state = this._state(camera, "camera");
    return Boolean(state) && state.state !== "unavailable";
  }

  _words(camera) {
    const state = this._state(camera, "description");
    return state && !["unknown", "unavailable", ""].includes(state.state) ? state.state : "";
  }

  /** Icons for what a camera sees at the moment. */
  _seen(camera) {
    return Object.entries(SIGHTINGS)
      .filter(([name]) => this._state(camera, name)?.state === "on")
      .map(([, { name, icon: shape, color }]) =>
        el("span", { class: "seen", style: `color: ${color}` }, icon(shape), name),
      );
  }

  // ---- All cameras ----

  _showAll() {
    const groups = [];
    for (const recorder of this._recorders) {
      const cameras = this._cameras().filter((camera) => camera.entry_id === recorder.entry_id);
      if (this._recorders.length > 1) groups.push(el("h2", {}, recorder.name));
      if (cameras.length) {
        groups.push(el("div", { class: "grid" }, ...cameras.map((camera) => this._tile(camera))));
      } else {
        groups.push(
          el(
            "p",
            { class: "empty" },
            recorder.available
              ? `${recorder.name} has no cameras.`
              : `${recorder.name} is not available right now. Is it on and connected?`,
          ),
        );
      }
    }
    if (!groups.length) groups.push(el("p", { class: "empty" }, "There is no recorder yet."));
    this._main.replaceChildren(...groups);
    // One that was off when the page opened may be back.
    if (this._recorders.some((recorder) => !recorder.available)) {
      this._every(REFRESH_SECONDS / 4, () => this._loadCameras());
    }
  }

  _tile(camera) {
    const image = el("img", { alt: "", hidden: true });
    const none = el("span", { class: "none" });
    const seen = el("span", { class: "seen" });
    const words = el("span", { class: "words" });
    const tile = el(
      "button",
      { class: "tile card", type: "button", onclick: () => this._go(camera) },
      el("span", { class: "picture" }, image, none),
      el("span", { class: "about" }, el("span", { class: "name" }, el("b", {}, camera.name), seen), words),
    );
    let busy = false;
    let failed = false;
    let taken = 0;
    const refresh = () => {
      const picture = this._state(camera, "camera")?.attributes.entity_picture;
      if (busy || document.hidden || !this._online(camera) || !picture) return;
      if (Date.now() - taken < SNAPSHOT_SECONDS * 1000) return;
      busy = true;
      const next = new Image();
      const done = (worked) => {
        busy = false;
        failed = !worked;
        taken = Date.now();
        if (worked) {
          image.src = next.src;
          image.hidden = false;
        }
        none.textContent = image.hidden ? "No picture" : "";
      };
      next.onload = () => done(true);
      next.onerror = () => done(false);
      next.src = `${picture}${picture.includes("?") ? "&" : "?"}at=${Date.now()}`;
    };
    this._updates.push(() => {
      const online = this._online(camera);
      if (!online) image.hidden = true;
      none.textContent = online ? (image.hidden ? (failed ? "No picture" : "Loading…") : "") : "Offline";
      seen.replaceChildren(...this._seen(camera));
      words.textContent = this._words(camera);
      words.hidden = !words.textContent;
      refresh();
    });
    this._every(1, refresh);
    return tile;
  }

  // ---- One camera ----

  _showCamera(camera, time) {
    const switcher = el(
      "nav",
      { class: "switch", "aria-label": "Cameras" },
      ...this._cameras().map((other) =>
        el(
          "button",
          {
            class: "pill",
            type: "button",
            "aria-pressed": String(other.key === camera.key),
            onclick: () => this._go(other),
          },
          other.label,
        ),
      ),
    );

    this._video = el("video", { playsinline: "", muted: this._muted });
    this._player = new Player(this._video, (problem) => this._problem(problem));
    this._over = el("div", { class: "over", role: "status" });
    this._stage = el("div", { class: "stage" }, this._video, this._over);

    this._playButton = iconButton("pause", "Pause", () => this._toggle());
    this._soundButton = iconButton("muted", "Turn sound on", () => this._toggleSound());
    this._clock = el("span", { class: "clock" });
    this._liveButton = el("button", { class: "pill live", type: "button", onclick: () => this._playLive() }, "Live");
    this._speed = el(
      "select",
      {
        "aria-label": "Speed",
        onchange: () => this._player.setSpeed(Number(this._speed.value)),
      },
      ...SPEEDS.map((speed) => el("option", { value: String(speed) }, `${speed}×`)),
    );
    const controls = el(
      "div",
      { class: "bar" },
      this._step(-STEP),
      this._playButton,
      this._step(STEP),
      this._clock,
      this._liveButton,
      el(
        "span",
        { class: "group" },
        this._speed,
        this._soundButton,
        iconButton("fullscreen", "Full screen", () => this._fullscreen()),
      ),
    );

    this._date = el("input", {
      type: "date",
      "aria-label": "Day",
      onchange: () => this._pickDay(),
      onblur: () => {
        // Whatever was half typed.
        if (this._dateTimer) this._openTyped();
        this._typing = false;
        this._showDate();
      },
    });
    this._typing = false;
    this._nextDay = iconButton("next", "Next day", () => this._openDay(this._day + DAY));
    this._zooms = SPANS.map(([span, name]) =>
      el(
        "button",
        { class: "pill", type: "button", onclick: () => this._zoom(span) },
        name,
      ),
    );
    const days = el(
      "div",
      { class: "bar" },
      iconButton("previous", "Previous day", () => this._openDay(this._day - DAY)),
      this._date,
      this._nextDay,
      el("span", { class: "group" }, ...this._zooms),
    );

    this._notice = el("div", { class: "notice", role: "status", hidden: true });
    this._seenNow = el("span");
    const words = el("span", { class: "words" });
    this._sightingsTitle = el("h2", {}, "Sightings");
    this._list = el("ul", { class: "list" });
    const side = el(
      "div",
      {},
      el(
        "section",
        { class: "card side" },
        el("span", { class: "name" }, el("b", {}, "Now"), this._seenNow, iconButton("info", "More about this camera", () => this._moreInfo())),
        words,
        this._sightingsTitle,
        this._list,
      ),
    );

    this._main.replaceChildren(
      switcher,
      el(
        "div",
        { class: "detail" },
        el("div", {}, el("section", { class: "card" }, this._stage, controls, this._buildTimeline(), days, this._notice)),
        side,
      ),
    );
    switcher.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "nearest", inline: "center" });

    this._updates.push(() => {
      this._seenNow.replaceChildren(...this._seen(camera));
      words.textContent = this._online(camera) ? this._words(camera) : "This camera is offline.";
    });
    this._listen();
    this._showSound();

    this._day = null;
    this._listed = null;
    // What this camera has recorded, by day, and when that was asked.
    this._lists = new Map();
    this._shownList = null;
    const today = dayOf(this._today());
    this._newest = today;
    const before = kept?.key === camera.key ? kept : null;
    kept = null;
    if (before) {
      // The recorder plays one recording at a time, so ask before taking over.
      this._span = before.span;
      this._stand(before.time);
    } else if (time === null) {
      this._playLive();
      this._openDay(today);
    } else {
      this._playAt(time);
    }
    this._every(REFRESH_SECONDS, () => this._refreshDay());
  }

  _step(seconds) {
    const label = seconds < 0 ? `Back ${-seconds} seconds` : `Forward ${seconds} seconds`;
    return el(
      "button",
      { class: "icon", type: "button", "aria-label": label, title: label, onclick: () => this._move(seconds) },
      seconds < 0 ? `−${-seconds}s` : `+${seconds}s`,
    );
  }

  _listen() {
    const video = this._video;
    const on = (name, action) =>
      video.addEventListener(name, () => {
        if (video === this._video) action();
      });
    on("timeupdate", () => this._tick());
    on("seeked", () => this._tick());
    for (const change of ["play", "pause", "emptied"]) on(change, () => this._showPlaying());
    on("playing", () => {
      this._target = null;
      this._cover(null);
      // Without support for the picture some browsers only play the sound.
      if (!video.videoWidth && video.readyState >= 2) this._problem("codec");
      this._tick();
    });
    on("waiting", () => {
      if (!video.paused) this._cover("wait");
    });
    on("canplay", () => {
      // Also when it may not start by itself, so that the picture can be seen.
      if (!video.paused) return;
      this._cover(null);
      this._showPlaying();
    });
    on("ended", () => this._continue());
  }

  /** Cover the video with a message, "wait" for only a spinner, or nothing. */
  _cover(message, action) {
    if (!this._over) return;
    this._over.hidden = message === null;
    if (message === null) return;
    const parts = message === "wait" ? [el("div", { class: "spinner" })] : [el("p", {}, message)];
    if (action) parts.push(el("button", { type: "button", onclick: action[1] }, action[0]));
    this._over.replaceChildren(...parts);
  }

  _coverLoading(text) {
    this._over.hidden = false;
    this._over.replaceChildren(el("div", { class: "spinner" }), el("p", {}, text));
  }

  _problem(problem) {
    if (!this._over) return;
    const live = this._mode === "live";
    const time = this._now();
    // Keep showing the time that it stopped at.
    if (!live) this._target = time;
    this._player.stop();
    const again = ["Try again", () => (live ? this._playLive() : this._playAt(time))];
    if (problem === "codec") {
      this._cover(
        "This browser cannot show this camera's video, most likely because it is H.265. Another browser or device may, or set the camera to H.264 in the recorder.",
        again,
      );
    } else if (!live && problem === "gone") {
      this._cover("This stopped because another recording was opened. A recorder plays one at a time.", again);
    } else {
      this._cover(live ? "The live video is not available." : "The recording stopped playing.", again);
    }
  }

  _say(text) {
    this._notice.textContent = text || "";
    this._notice.hidden = !text;
  }

  // ---- Playing ----

  /** The current wall time in Home Assistant's time zone. */
  _today() {
    return this._toWall(Date.now());
  }

  _toWall(milliseconds) {
    const zone = this._hass.config.time_zone;
    if (this._zoneFor !== zone) {
      this._zoneFor = zone;
      this._zone = new Intl.DateTimeFormat("en-US", {
        timeZone: zone,
        hourCycle: "h23",
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        second: "numeric",
      });
    }
    const parts = {};
    for (const { type, value } of this._zone.formatToParts(milliseconds)) parts[type] = Number(value);
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second) / 1000;
  }

  _formatTime(wall, seconds = true) {
    const { language, time_format: format } = this._hass.locale || {};
    const key = `${language}|${format}|${seconds}`;
    this._times ??= {};
    this._times[key] ??= new Intl.DateTimeFormat(format === "system" ? undefined : language, {
      timeZone: "UTC",
      hour: "numeric",
      minute: "2-digit",
      ...(seconds ? { second: "2-digit" } : {}),
      ...(format === "12" ? { hour12: true } : format === "24" ? { hourCycle: "h23" } : {}),
    });
    return this._times[key].format(wall * 1000);
  }

  /** The time on screen, or about to be. */
  _now() {
    if (this._mode === "live") return this._today();
    if (this._target !== null) return this._target;
    return this._piece ? this._piece.start + this._video.currentTime : this._today();
  }

  async _playLive() {
    const playing = ++this._playing;
    clearTimeout(this._stepTimer);
    const camera = this._camera;
    this._mode = "live";
    this._piece = null;
    this._target = null;
    this._player.stop();
    this._say("");
    this._speed.value = "1";
    this._speed.disabled = true;
    this._player.setSpeed(1);
    this._liveButton.setAttribute("aria-pressed", "true");
    this._video.poster = this._state(camera, "camera")?.attributes.entity_picture || "";
    if (!this._online(camera)) {
      this._cover("This camera is offline. Its recordings are on the timeline below.", ["Try again", () => this._playLive()]);
      this._tick();
      return;
    }
    this._coverLoading("Starting the live video…");
    this._tick();
    if (dayOf(this._today()) !== this._day && this._day !== null) this._openDay(dayOf(this._today()));
    try {
      const { url } = await this._hass.callWS({ type: "camera/stream", entity_id: camera.entities.camera, format: "hls" });
      if (playing !== this._playing) return;
      await this._player.load(url, { live: true });
    } catch {
      if (playing === this._playing) this._problem("failed");
    }
  }

  /** Move by some seconds. Quick presses add up to a single jump. */
  _move(seconds) {
    const time = Math.min(this._now() + seconds, this._today());
    if (this._mode === "live" && seconds > 0) return;
    if (this._reach(time)) return;
    this._playing += 1;
    this._mode = "recording";
    this._liveButton.setAttribute("aria-pressed", "false");
    this._target = time;
    this._video.pause();
    this._coverLoading(this._formatTime(time));
    this._tick();
    clearTimeout(this._stepTimer);
    this._stepTimer = setTimeout(() => this._playAt(time, { backwards: seconds < 0 }), 300);
  }

  /** Go to a time within what the player has already, if it is. */
  _reach(time) {
    if (this._mode !== "recording" || !this._piece || this._target !== null) return false;
    const position = time - this._piece.start;
    if (position < 0 || time >= this._piece.end || !this._player.has(position)) return false;
    this._video.currentTime = position;
    this._player.play();
    return true;
  }

  /** Stay at a time without playing yet. */
  _stand(time) {
    this._mode = "recording";
    this._target = time;
    this._liveButton.setAttribute("aria-pressed", "false");
    this._cover(`Stopped at ${this._formatTime(time)}.`, ["Continue", () => this._playAt(time)]);
    this._showPlaying();
    this._tick();
    this._from = time - this._span / 2;
    this._loadDay(dayOf(time));
  }

  _seek(time) {
    if (!this._reach(time)) this._playAt(time);
  }

  /**
   * What is recorded on a day; null if the recorder does not tell. The timeline
   * goes to that day, unless this is `quiet`.
   */
  async _recordingsOf(day, { fresh = false, quiet = false } = {}) {
    if (!quiet || day === this._day) {
      return day === this._listed && !fresh ? this._recordings : this._loadDay(day);
    }
    const known = this._lists.get(day);
    if (known && !fresh) return known.recordings;
    return this._ask(day).then(
      ({ recordings }) => recordings,
      () => null,
    );
  }

  /** Where to play from: the time itself, or else the next recording. */
  _startIn(recordings, time) {
    const recording = recordings.find((other) => other.end - 1 > time);
    return recording && { recording, start: Math.max(time, recording.start) };
  }

  /** The end of the last recording before a time, to get back across a gap. */
  _endBefore(recordings, time) {
    const recording = recordings.filter((other) => other.end - 1 <= time).pop();
    return recording && { recording, start: Math.max(recording.start, recording.end - STEP) };
  }

  /** Play from a time on, from the recorder. */
  async _playAt(time, { backwards = false, quiet = false } = {}) {
    const playing = ++this._playing;
    clearTimeout(this._stepTimer);
    const camera = this._camera;
    this._mode = "recording";
    this._target = time;
    this._liveButton.setAttribute("aria-pressed", "false");
    this._speed.disabled = false;
    this._say("");
    this._video.pause();
    this._coverLoading(this._formatTime(time));
    this._tick();

    const day = dayOf(time);
    const asked = this._today();
    let recordings = await this._recordingsOf(day, { quiet });
    if (playing !== this._playing) return;
    let found = recordings && this._startIn(recordings, time);
    if (recordings && backwards && !(found?.start === time)) {
      let before = this._endBefore(recordings, time);
      if (!before) {
        const previous = await this._recordingsOf(day - DAY, { quiet: true });
        if (playing !== this._playing) return;
        before = previous && this._endBefore(previous, time);
        if (before) this._loadDay(day - DAY);
      }
      found = before || found;
    }
    if (recordings && !found && this._lists.get(day)?.at < Math.min(asked, day + DAY)) {
      // The last recording of the day may have grown since.
      recordings = await this._recordingsOf(day, { fresh: true, quiet });
      if (playing !== this._playing) return;
      found = recordings && this._startIn(recordings, time);
    }
    if (recordings && !found && day < dayOf(this._today())) {
      recordings = await this._recordingsOf(day + DAY, { quiet });
      if (playing !== this._playing) return;
      found = recordings && this._startIn(recordings, day + DAY);
    }
    if (!recordings) {
      this._player.stop();
      this._cover("The recorder did not answer.", ["Try again", () => this._playAt(time, { backwards })]);
      return;
    }
    if (!found) {
      this._player.stop();
      this._cover(`Nothing is recorded after ${this._formatTime(time)}.`, ["Go to live", () => this._playLive()]);
      return;
    }

    const { recording, start } = found;
    this._target = start;
    this._coverLoading(this._formatTime(start));
    if (dayOf(start) === this._day) this._reveal(start);
    // The one before must not get in the way while the recorder gets ready.
    this._player.stop();
    this._piece = null;
    this._video.poster = "";
    try {
      const piece = await this._hass.callWS({
        type: "xmeye/play",
        entry_id: camera.entry_id,
        channel: camera.channel,
        file: recording.file,
        start: formatWall(recording.fileStart),
        end: formatWall(recording.end),
        time: formatWall(start),
      });
      if (playing !== this._playing) return;
      this._piece = { start: parseWall(piece.start), end: parseWall(piece.end) };
      this._player.setSpeed(Number(this._speed.value));
      await this._player.load(piece.url, { at: Math.max(0, start - this._piece.start) });
    } catch (error) {
      if (playing !== this._playing) return;
      this._player.stop();
      // Today's last file is renamed as it grows; look again next time.
      this._listed = null;
      this._lists.delete(dayOf(start));
      this._cover(`This could not be played: ${reason(error)}`, ["Try again", () => this._playAt(start)]);
    }
  }

  /** Go on with the next piece once one has ended. */
  _continue() {
    if (this._mode !== "recording" || !this._piece) return;
    const { end } = this._piece;
    // Stay where the user looks meanwhile.
    this._playAt(end, { quiet: dayOf(end - 1) !== this._day });
  }

  _toggle() {
    const video = this._video;
    if (!this._player.loaded) {
      if (this._mode === "live") this._playLive();
      else this._playAt(this._now());
    } else if (!video.paused) video.pause();
    else if (video.ended) this._continue();
    else this._player.play();
  }

  _showPlaying() {
    const { paused } = this._video;
    this._playButton.replaceChildren(icon(paused ? "play" : "pause"));
    this._playButton.title = paused ? "Play" : "Pause";
    this._playButton.setAttribute("aria-label", this._playButton.title);
  }

  _toggleSound() {
    this._muted = !this._muted;
    try {
      localStorage.setItem("xmeye-sound", this._muted ? "off" : "on");
    } catch {
      // See the constructor.
    }
    this._showSound();
  }

  _showSound() {
    this._video.muted = this._muted;
    this._soundButton.replaceChildren(icon(this._muted ? "muted" : "sound"));
    this._soundButton.title = this._muted ? "Turn sound on" : "Turn sound off";
    this._soundButton.setAttribute("aria-label", this._soundButton.title);
  }

  _fullscreen() {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (this._stage.requestFullscreen) this._stage.requestFullscreen().catch(() => {});
    else this._video.webkitEnterFullscreen?.();
  }

  _moreInfo() {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        bubbles: true,
        composed: true,
        detail: { entityId: this._camera.entities.camera },
      }),
    );
  }

  // ---- A day of recordings ----

  /** Show a day without playing anything from it yet. */
  async _openDay(day) {
    this._from = day;
    if (!(await this._loadDay(day)) || day !== this._day) return;
    if (this._mode === "live" && day === dayOf(this._today())) this._reveal(this._today());
  }

  /** Open the day typed or picked, once it is complete. */
  _pickDay() {
    const { value } = this._date;
    clearTimeout(this._dateTimer);
    this._dateTimer = 0;
    this._typing = true;
    // While typing a year it is 0002, 0020 and so on.
    if (value < "2000" || value > this._date.max) return;
    this._dateTimer = setTimeout(() => this._openTyped(), 400);
  }

  _openTyped() {
    clearTimeout(this._dateTimer);
    this._dateTimer = 0;
    this._typing = false;
    this._openDay(parseWall(this._date.value));
  }

  _showDate() {
    const today = formatDay(dayOf(this._today()));
    // Setting this starts whatever is being typed over, even if it is the same.
    if (this._date.max !== today) this._date.max = today;
    const day = this._day === null ? "" : formatDay(this._day);
    if (!this._typing && day !== this._date.value) this._date.value = day;
  }

  /** Ask the recorder what it has of a day. */
  async _ask(day) {
    const { _camera: camera, _lists: lists } = this;
    const at = this._today();
    const result = await this._hass.callWS({
      type: "xmeye/recordings",
      entry_id: camera.entry_id,
      channel: camera.channel,
      day: formatDay(day),
    });
    const recordings = result.recordings
      .map((recording) => ({
        file: recording.file,
        start: parseWall(recording.start),
        end: parseWall(recording.end),
        fileStart: parseWall(recording.file_start),
      }))
      // Files overlap by a second, so the last one of a day reaches into the next.
      .filter((recording) => recording.end - recording.start > 1);
    lists.set(day, { recordings, at });
    return { recordings, result };
  }

  /**
   * Load what is recorded on a day, and show it unless another day was asked for
   * meanwhile. Returns null if the recorder does not tell.
   */
  async _loadDay(day) {
    const loading = ++this._loading;
    const camera = this._camera;
    if (day !== this._day) {
      this._day = day;
      this._listed = null;
      this._recordings = [];
      this._sightings = [];
      this._from = Math.min(Math.max(this._from, day), day + DAY - this._span);
      this._showDay();
    }
    let recordings;
    let result;
    try {
      ({ recordings, result } = await this._ask(day));
    } catch (error) {
      if (loading === this._loading) {
        this._say(`The recordings of this day could not be loaded: ${reason(error)}`);
      }
      return null;
    }
    if (loading === this._loading) {
      this._recordings = recordings;
      this._listed = day;
      this._say(recordings.length ? "" : "Nothing was recorded on this day.");
      this._showDay();
      this._loadSightings(camera, day, result, loading);
    }
    return recordings;
  }

  /** Keep up with the recorder and with the date. */
  _refreshDay() {
    if (!this._camera || !this._video || this._day === null) return;
    const before = this._newest;
    const today = dayOf(this._today());
    this._newest = today;
    if (today !== before && this._mode === "live" && this._day === before) this._openDay(today);
    else if (this._day !== this._listed || this._lists.get(this._day)?.at < this._day + DAY) {
      // Not known yet, or from before that day was over.
      this._loadDay(this._day);
    } else if (today !== before) this._showDay();
  }

  async _loadSightings(camera, day, { day_start: from, day_end: to }, loading) {
    const names = Object.keys(SIGHTINGS).filter((name) => camera.entities[name]);
    if (!names.length) return;
    let history;
    try {
      history = await this._hass.callWS({
        type: "history/history_during_period",
        start_time: from,
        end_time: to,
        entity_ids: names.map((name) => camera.entities[name]),
        minimal_response: true,
        no_attributes: true,
      });
    } catch {
      return; // no history is kept
    }
    if (loading !== this._loading) return;
    const last = Math.min(day + DAY, this._today());
    this._sightings = names
      .flatMap((name) => this._spans(history[camera.entities[name]] || [], day, last).map((span) => ({ name, ...span })))
      .sort((one, other) => other.start - one.start);
    this._showDay();
  }

  /** Turn a sensor's history into the times it was on. */
  _spans(states, first, last) {
    const spans = [];
    states.forEach(({ s: state, lu: from }, index) => {
      if (state !== "on") return;
      const to = states[index + 1]?.lu ?? Infinity;
      const previous = spans[spans.length - 1];
      if (previous && from - previous.to <= MERGE_SECONDS) previous.to = to;
      else spans.push({ from, to });
    });
    // Only now, as an hour repeats when summer time ends.
    return spans.map(({ from, to }) => {
      const start = Math.max(first, this._toWall(from * 1000));
      const end = to === Infinity ? last : Math.min(last, this._toWall(to * 1000));
      return { start, end: Math.max(start, end) };
    });
  }

  _showDay() {
    if (!this._canvas) return;
    this._showDate();
    this._nextDay.disabled = this._day >= dayOf(this._today());
    this._draw();

    const known = Object.keys(SIGHTINGS).some((name) => name !== "alarm" && this._camera.entities[name]);
    // Leave the list alone if nothing changed, as somebody may be using it.
    const list = JSON.stringify([this._day, this._sightings]);
    if (list === this._shownList) return;
    this._shownList = list;
    this._list.replaceChildren(
      ...this._sightings.slice(0, MAX_LISTED).map((sighting) => {
        const { name, icon: shape, color } = SIGHTINGS[sighting.name];
        const minutes = Math.round((sighting.end - sighting.start) / 60);
        return el(
          "li",
          {},
          el(
            "button",
            { type: "button", onclick: () => this._seek(Math.max(sighting.start - SIGHTING_LEAD, dayOf(sighting.start))) },
            el("span", { class: "seen", style: `color: ${color}` }, icon(shape)),
            name,
            minutes ? el("small", {}, `${minutes} min`) : null,
            el("time", {}, this._formatTime(sighting.start)),
          ),
        );
      }),
    );
    if (!this._sightings.length) {
      this._list.append(
        el(
          "li",
          { class: "words", style: "padding: 0 16px 14px" },
          known
            ? "No people or vehicles were seen on this day."
            : "Turn on person and vehicle detection in the integration's options to find them here.",
        ),
      );
    }
  }

  // ---- Timeline ----

  _buildTimeline() {
    this._canvas = el("canvas");
    this._hint = el("div", { class: "hint", hidden: true });
    this._timeline = el(
      "div",
      {
        class: "timeline",
        role: "slider",
        tabindex: "0",
        "aria-label": "Time",
        "aria-valuemin": "0",
        "aria-valuemax": String(DAY),
        onkeydown: (event) => {
          const step = { ArrowLeft: -STEP, ArrowRight: STEP, PageDown: -600, PageUp: 600 }[event.key];
          if (!step) return;
          event.preventDefault();
          this._move(step);
        },
        onpointerdown: (event) => this._pointerDown(event),
        onpointermove: (event) => this._pointerMove(event),
        onpointerup: (event) => this._pointerUp(event),
        onpointercancel: (event) => this._pointerUp(event, true),
        onpointerleave: () => {
          this._hint.hidden = true;
        },
      },
      this._canvas,
      this._hint,
    );
    // Scrolling the page has to keep working, so only zoom with a key held down.
    this._timeline.addEventListener(
      "wheel",
      (event) => {
        if (event.ctrlKey || event.metaKey) {
          event.preventDefault();
          // A wheel moves in big steps, a trackpad in many tiny ones.
          const amount = Math.min(20, Math.max(-20, event.deltaY));
          this._zoom(this._span * Math.exp(amount / 100), this._timeAt(event));
        } else if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
          event.preventDefault();
          this._pan((event.deltaX / this._timeline.clientWidth) * this._span);
        }
      },
      { passive: false },
    );
    this._pointers = new Map();
    this._resize = new ResizeObserver(() => this._draw());
    this._resize.observe(this._timeline);
    return this._timeline;
  }

  _timeAt({ clientX }) {
    const { left, width } = this._timeline.getBoundingClientRect();
    return this._from + ((clientX - left) / width) * this._span;
  }

  _pointerDown(event) {
    if (event.button) return;
    this._timeline.setPointerCapture(event.pointerId);
    this._pointers.set(event.pointerId, event.clientX);
    if (this._pointers.size === 1) this._drag = { x: event.clientX, from: this._from, moved: false };
    else this._drag = { ...this._pinch(), moved: true };
  }

  _pinch() {
    const [one, other] = [...this._pointers.values()];
    return { distance: Math.max(20, Math.abs(one - other)), span: this._span, middle: (one + other) / 2 };
  }

  _pointerMove(event) {
    const drag = this._drag;
    if (!this._pointers.has(event.pointerId) || !drag) {
      this._showHint(event);
      return;
    }
    this._pointers.set(event.pointerId, event.clientX);
    if (this._pointers.size > 1) {
      const { distance, middle } = this._pinch();
      if (drag.distance) this._zoom((drag.span * drag.distance) / distance, this._timeAt({ clientX: middle }));
      return;
    }
    if (drag.x === undefined) return;
    const moved = event.clientX - drag.x;
    if (Math.abs(moved) > 6) drag.moved = true;
    if (drag.moved) {
      this._hint.hidden = true;
      this._from = drag.from;
      this._pan((-moved / this._timeline.clientWidth) * this._span);
    }
  }

  _pointerUp(event, cancelled = false) {
    if (!this._pointers.delete(event.pointerId)) return;
    const drag = this._drag;
    if (this._pointers.size) return;
    this._drag = null;
    if (cancelled || drag.moved || this._day === null) return;
    this._seek(Math.min(this._timeAt(event), this._today()));
  }

  _showHint(event) {
    if (event.pointerType === "touch") return;
    const time = this._timeAt(event);
    const { left, width } = this._timeline.getBoundingClientRect();
    this._hint.textContent = this._formatTime(time);
    this._hint.style.left = `${Math.min(Math.max(event.clientX - left, 40), width - 40)}px`;
    this._hint.hidden = false;
  }

  _pan(seconds) {
    if (this._day === null) return;
    this._from = Math.min(Math.max(this._from + seconds, this._day), this._day + DAY - this._span);
    this._panned = Date.now();
    this._draw();
  }

  /** Show less or more time, keeping `around` in place, or else what is played. */
  _zoom(span, around = this._now()) {
    if (this._day === null) return;
    const inside = around >= this._from && around <= this._from + this._span;
    const share = inside ? (around - this._from) / this._span : 0.5;
    const time = this._from + share * this._span;
    this._span = Math.min(DAY, Math.max(SPANS[SPANS.length - 1][0], span));
    this._from = time - share * this._span;
    this._pan(0);
  }

  /** Move the timeline so that a time is on it. */
  _reveal(time) {
    if (this._day === null || (time >= this._from && time <= this._from + this._span)) {
      this._draw();
      return;
    }
    this._from = time - this._span / 4;
    this._pan(0);
  }

  _tick() {
    if (!this._canvas) return;
    const time = this._now();
    const live = this._mode === "live";
    this._clock.textContent = this._formatTime(time);
    // Follow the video, but not while the user looks around.
    if (!live && this._span < DAY && Date.now() - (this._panned || 0) > 8000 && dayOf(time) === this._day) this._reveal(time);
    else this._draw();
  }

  _draw() {
    if (!this._canvas || this._drawing) return;
    this._drawing = requestAnimationFrame(() => {
      this._drawing = 0;
      if (this._canvas) this._paint();
    });
  }

  _paint() {
    const width = this._timeline.clientWidth;
    const height = this._timeline.clientHeight;
    if (!width) return;
    const ratio = window.devicePixelRatio || 1;
    const canvas = this._canvas;
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    const context = canvas.getContext("2d");
    const style = getComputedStyle(this);
    const color = (name, fallback) => style.getPropertyValue(name).trim() || fallback;
    // Custom properties of this element come with their var() already filled in.
    const colors = {
      person: color("--xm-person", "#ff9800"),
      vehicle: color("--xm-vehicle", "#03a9f4"),
      alarm: color("--xm-alarm", "#f44336"),
    };
    const x = (time) => ((time - this._from) / this._span) * width;
    const box = (from, to, top, tall, least) => {
      const left = Math.max(-2, x(from));
      const right = Math.min(width + 2, x(to));
      if (right >= 0 && left <= width && right >= left) context.fillRect(left, top, Math.max(least, right - left), tall);
    };
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);

    // Hours or minutes, as many as fit.
    const steps = [60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 14400, 21600];
    const step = steps.find((seconds) => (seconds / this._span) * width >= 68) || 43200;
    context.font = `12px ${style.fontFamily}`;
    context.textAlign = "center";
    context.textBaseline = "alphabetic";
    for (let time = Math.ceil(this._from / step) * step; time <= this._from + this._span; time += step) {
      context.fillStyle = color("--divider-color", "#e0e0e0");
      context.fillRect(Math.round(x(time)), 22, 1, height - 22);
      const label = this._formatTime(time, false);
      const room = context.measureText(label).width / 2 + 2;
      if (x(time) >= room && x(time) <= width - room) {
        context.fillStyle = color("--secondary-text-color", "#727272");
        context.fillText(label, x(time), 15);
      }
    }

    context.fillStyle = color("--xm-recording", "#727272");
    context.globalAlpha = 0.6;
    for (const recording of this._recordings) box(recording.start, recording.end, 50, 26, 2);
    context.globalAlpha = 1;
    // Oldest last in the list; draw alarms first, as they mean the least.
    for (const [name, top] of [["alarm", 42], ["vehicle", 34], ["person", 26]]) {
      context.fillStyle = colors[name];
      for (const sighting of this._sightings) {
        if (sighting.name === name) box(sighting.start, sighting.end, top, 6, 3);
      }
    }

    const time = this._now();
    if (dayOf(time) === this._day) {
      context.fillStyle = color("--primary-color", "#03a9f4");
      context.fillRect(Math.round(x(time)) - 1, 20, 3, height - 20);
    }
    this._timeline.setAttribute("aria-valuenow", String(Math.round(time - dayOf(time))));
    this._timeline.setAttribute("aria-valuetext", this._formatTime(time));
    this._zooms.forEach((button, index) => {
      button.setAttribute("aria-pressed", String(Math.abs(this._span - SPANS[index][0]) < 1));
    });
  }
}

if (!customElements.get("xmeye-panel")) customElements.define("xmeye-panel", XmeyePanel);

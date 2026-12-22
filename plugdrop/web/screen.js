// The iPhone's screen: shows it live, and passes on taps, swipes, keys and buttons.

import { $, S, actions, api, attempt, h, heading, icon, own, post, remember, remembered, toast } from "./app.js";

const KEY = 0, DELTA = 1, KEY_AFTER_LOSS = 2, NEW_DECODER = 3, TURNED = 4, REACHABLE = 5; // kinds of messages in the stream
const FULL = 65535; // touches are sent as 0 to 65535, across and down
const pause = ms => new Promise(done => setTimeout(done, ms));
const clamp = (n, low, high) => Math.max(low, Math.min(high, n));

let player = null, stopped = false, asked = false; // asked: PlugDrop has been told to start, but doesn't say so yet

// ---- what is shown ----------------------------------------------------------

const again = (label = "Try again") => h("button.primary", { onclick: start }, label);
const HELP = {
  off: () => [own("See and control your iPhone here"), own("Its screen appears in this window, live. Click to tap, drag to swipe, and type with your keyboard."),
    null, again("Show the screen"), own("The first time, your iPhone has to be in Developer Mode, and PlugDrop downloads a small file from the internet (20 MB).")],
  old_ios: () => [own(`This needs ${S.live.phone?.kind === "iPad" ? "iPadOS" : "iOS"} 27`), own(`Your iPhone has version ${S.live.phone?.ios}. On it, open Settings, General, Software Update.`),
    null, null, "If no newer version is offered there, this model can’t show its screen on a PC."],
  developer_mode: () => [own("Switch on Developer Mode on your iPhone"), own("Apple lets a computer show and control an iPhone only in this mode."),
    [own("On your iPhone, open Settings, then Privacy & Security."), "Scroll to the bottom, open Developer Mode and switch it on.", own("Tap Restart. Afterwards unlock your iPhone and tap Turn On.")],
    again("It’s on, continue"), own("Developer Mode weakens some of the iPhone’s own protections. Switch it off again if you don’t use this. Your data stays as it is either way.")],
  starting: () => [own("Connecting to your iPhone’s screen…")],
  downloading: () => ["Downloading a file from the internet…", own("It is about 20 MB and is needed only once. Your iPhone gets it over the cable.")],
  preparing: () => [own("Preparing your iPhone…"), own("Keep it unlocked. This is needed once after each time the iPhone was switched on.")],
  in_use: () => [own("Your iPhone’s camera or microphone is in use"), "End the call or close the app that uses it. iOS doesn’t show the screen meanwhile.", null, again()],
  locked: () => [own("Unlock your iPhone"), "Enter your passcode on it, then try again.", null, again()],
  no_internet: () => ["No internet connection", own("The first time, a file has to be downloaded, and Apple has to approve it for your iPhone."), null, again()],
  lost: () => ["The connection was interrupted", own("Check the cable and unlock your iPhone."), null, again()],
  failed: () => [own("Your iPhone’s screen couldn’t be shown"), S.live.screen.detail, null, again()],
};

/** Show the view, or bring it up to date. */
export function openScreen(entered = false) {
  let { state } = S.live.screen;
  if (entered) stopped = false;
  if (state !== "off") asked = false;
  if (state === "off" && !stopped && remembered("screen-used", false) && S.live.status === "ready" && (entered || !$("#content > .screen"))) start();
  if (asked) state = "starting";
  heading(own("iPhone Screen"), state === "on" ? "Click to tap, drag to swipe, and type" : "");
  if (state === "on") {
    remember("screen-used", true);
    if (player?.el.isConnected) return;
    player?.end();
    player = new Player();
    $("#content").replaceChildren(player.el);
    player.begin();
    return;
  }
  closeScreen();
  actions();
  const [title, text, steps, button, hint] = (HELP[state] || HELP.failed)();
  $("#content").replaceChildren(h("div.screen", { "aria-live": "polite" }, h("div.setup", {},
    ["starting", "downloading", "preparing"].includes(state) && h("div.spinner"),
    h("h2", {}, title), text && h("p", {}, text), steps && h("ol", {}, steps.map(s => h("li", {}, s))), button, hint && h("p.hint", {}, hint))));
}
export function closeScreen() {
  player?.end();
  player = null;
}
async function start() {
  stopped = false;
  asked = true;
  await attempt(() => post("/api/screen/start").catch(e => { asked = false; throw e; }));
}

// ---- input ------------------------------------------------------------------

/** Everything goes out in order, one request at a time; movements that pile up meanwhile become one. */
const waiting = [];
let sending = false;
async function act(kind, value, moving = false) {
  const last = waiting.at(-1);
  if (moving && last?.moving) last.event = { [kind]: value };
  else waiting.push({ event: { [kind]: value }, moving });
  if (sending) return;
  sending = true;
  while (waiting.length) {
    try { await post("/api/screen/input", { events: waiting.splice(0).map(w => w.event) }); } catch { waiting.length = 0; }
  }
  sending = false;
}
const press = name => act("button", { name, state: "press" });

/** Positions on a keyboard, as USB numbers them. The Ctrl key acts as the iPhone's Command key: Ctrl+C copies there too. */
const USAGES = (() => {
  const all = {
    Enter: 0x28, Escape: 0x29, Backspace: 0x2a, Tab: 0x2b, Space: 0x2c, Minus: 0x2d, Equal: 0x2e, BracketLeft: 0x2f, BracketRight: 0x30, Backslash: 0x31,
    Semicolon: 0x33, Quote: 0x34, Backquote: 0x35, Comma: 0x36, Period: 0x37, Slash: 0x38, CapsLock: 0x39, IntlBackslash: 0x64,
    Home: 0x4a, PageUp: 0x4b, Delete: 0x4c, End: 0x4d, PageDown: 0x4e, ArrowRight: 0x4f, ArrowLeft: 0x50, ArrowDown: 0x51, ArrowUp: 0x52,
    NumpadDivide: 0x54, NumpadMultiply: 0x55, NumpadSubtract: 0x56, NumpadAdd: 0x57, NumpadEnter: 0x58, NumpadDecimal: 0x63,
    ShiftLeft: 0xe1, ShiftRight: 0xe5, ControlLeft: 0xe3, ControlRight: 0xe7, AltLeft: 0xe2, AltRight: 0xe6,
  };
  for (let n = 0; n < 26; n++) all[`Key${String.fromCharCode(65 + n)}`] = 0x04 + n;
  for (let n = 0; n < 10; n++) { all[`Digit${n}`] = n ? 0x1d + n : 0x27; all[`Numpad${n}`] = n ? 0x58 + n : 0x62; }
  return all;
})();

// ---- the picture ------------------------------------------------------------

class Player {
  constructor() {
    this.over = new AbortController();
    this.turn = 0; // clockwise degrees by which the picture has to be turned to stand upright
    this.keys = new Set();
    this.canvas = h("canvas", { tabIndex: 0, width: 2, height: 2, role: "application", "aria-label": own("iPhone screen. Click to tap, drag to swipe, type to enter text. F6 leaves the screen.") });
    this.note = h("p.asleep", { hidden: true }, own("Your iPhone doesn’t answer at the moment."));
    this.device = h("div.device", {}, this.canvas, this.note);
    const button = (label, symbol, act, hold) => {
      const el = h("button.icon", { "aria-label": label, title: label, onclick: e => { if (!hold || !e.detail) act(); this.canvas.focus(); } }, icon(symbol));
      if (hold) el.onpointerdown = e => { // goes on for as long as it is held
        if (e.button) return;
        act();
        const timer = setTimeout(() => { repeat = setInterval(act, 160); }, 450);
        let repeat;
        for (const end of ["pointerup", "pointercancel", "blur"]) addEventListener(end, () => { clearTimeout(timer); clearInterval(repeat); }, { once: true });
      };
      return el;
    };
    this.el = h("div.screen.live", {}, this.device, h("div.buttons", { role: "group", "aria-label": own("iPhone buttons") },
      button("Home", "home", () => press("home")), button(own("Lock or wake the iPhone"), "lock", () => press("lock")),
      button("Volume up", "louder", () => press("volume-up"), true), button("Volume down", "quieter", () => press("volume-down"), true),
      button("Siri", "siri", () => press("siri"))));
  }

  begin() {
    const signal = this.over.signal;
    const tool = (label, symbol, act) => h("button.icon", { "aria-label": label, title: label, onclick: act }, icon(symbol));
    this.speaker = tool("Sound", "muted", () => this.sound(!this.heard));
    actions(this.speaker, tool("Turn sideways", "turn", () => this.rotate()), tool("Save a screenshot", "camera", () => this.shoot()),
      h("button", { onclick: () => { stopped = true; attempt(() => post("/api/screen/stop")); } }, "Stop"));
    this.sound(remembered("screen-sound", false));
    this.listen(signal);
    new ResizeObserver(() => { if (this.el.isConnected) this.draw(); }).observe(this.el);
    this.watch(signal);
    this.canvas.focus({ preventScroll: true });
  }

  end() {
    if (this.over.signal.aborted) return;
    this.lift();
    this.over.abort();
    this.quiet?.abort();
    for (const f of [this.next, this.frame]) f?.close();
    this.next = this.frame = null;
    if (this.decoder?.state !== "closed") this.decoder?.close();
  }

  /** Keep the picture coming, whatever happens in between. */
  async watch(signal) {
    let failures = 0;
    while (!signal.aborted) {
      const seen = this.shown || 0;
      try { await this.play(signal); } catch (e) { if (!signal.aborted) console.warn("screen:", e); }
      if (signal.aborted) return;
      failures = this.shown > seen ? 0 : failures + 1;
      if (failures === 3 && !this.plain && this.refused) this.plain = true; // it said it could play this, but can't
      await pause(Math.min(3000, 300 * failures + 200));
    }
  }

  async play(signal) {
    if (!("VideoDecoder" in window)) throw new Error("This PC’s Microsoft Edge WebView2 is too old to show video. Install the Windows updates.");
    let config = await this.configure(await api("/api/screen/codec", { signal }));
    if (this.plain === undefined) this.plain = !(await VideoDecoder.isConfigSupported(config)).supported;
    if (this.plain) config = { codec: "avc1.42E034", optimizeForLatency: true };
    const renew = () => {
      if (this.decoder && this.decoder.state !== "closed") this.decoder.close();
      this.refused = false;
      const decoder = this.decoder = new VideoDecoder({
        output: frame => this.arrived(frame),
        error: () => { if (this.decoder === decoder) { this.refused = true; post("/api/screen/clearer").catch(() => {}); } },
      });
      decoder.configure(config);
    };
    renew();
    const response = await fetch(`/api/screen/stream${this.plain ? "?plain" : ""}`, { signal });
    if (!response.ok) throw new Error(`stream ${response.status}`);
    let started = false, at = 0;
    for await (const message of pieces(response.body)) {
      const type = message[0], data = message.subarray(1);
      if (type === REACHABLE) this.note.hidden = JSON.parse(new TextDecoder().decode(data)).online;
      else if (type === TURNED) { this.upright = JSON.parse(new TextDecoder().decode(data)).rotation; this.settle(); this.draw(); }
      else if (type === NEW_DECODER) { // another display, on phones that have two
        const fresh = await this.configure(JSON.parse(new TextDecoder().decode(data)));
        if (!this.plain) config = fresh;
        started = false;
        renew();
      } else if (type <= KEY_AFTER_LOSS) {
        const key = type !== DELTA;
        if (key && (type === KEY_AFTER_LOSS || this.refused || this.decoder.state !== "configured")) renew();
        started ||= key;
        if (!started || this.refused || this.decoder.state !== "configured") continue; // the next whole picture mends it
        this.decoder.decode(new EncodedVideoChunk({ type: key ? "key" : "delta", timestamp: at += 16667, data }));
      }
    }
  }

  async configure({ codec, description, display }) {
    this.display = display?.width > 0 && display?.height > 0 ? display : null;
    this.upright = typeof display?.rotation === "number" ? display.rotation : null;
    const data = Uint8Array.from(atob(description), c => c.charCodeAt(0)), size = pictureSize(data);
    // Without the size Edge takes every picture to be 1280 x 720 and cuts off the rest.
    return { codec: codec.trim(), description: data, optimizeForLatency: true, ...(size && { codedWidth: size[0], codedHeight: size[1] }) };
  }

  arrived(frame) {
    this.next?.close(); // only the newest picture counts
    this.next = frame;
    this.shown = (this.shown || 0) + 1;
    if (this.drawing) return;
    this.drawing = true;
    requestAnimationFrame(() => {
      this.drawing = false;
      if (!this.next || this.over.signal.aborted) return;
      this.frame?.close();
      [this.frame, this.next] = [this.next, null];
      this.settle();
      this.draw();
    });
  }

  /** Whether the picture still has to be turned. A phone that draws sideways itself already sends it upright. */
  settle() {
    const f = this.frame;
    if (!f) return;
    const wide = f.displayWidth > f.displayHeight;
    if (this.upright !== null && this.display) this.turn = wide === this.display.width > this.display.height ? this.upright : 0;
    else if (this.wide !== undefined && wide !== this.wide) this.turn = 0;
    this.wide = wide;
  }

  /** The part of the picture that is the screen: without the strip that fills up the last block, and without the
      grey that surrounds a smaller picture, which the phone sends for a moment when a lot moves. */
  part() {
    const f = this.frame, W = f.displayWidth, H = f.displayHeight;
    let w = W, height = H;
    if (this.display) {
      const k = Math.min(1, W / this.display.width);
      w = Math.min(W, Math.round(this.display.width * k));
      height = Math.min(H, Math.round(this.display.height * k));
    }
    const probe = this.probe ||= new OffscreenCanvas(96, 208).getContext("2d", { willReadFrequently: true });
    const { width: pw, height: ph } = probe.canvas;
    probe.drawImage(f, 0, 0, W, H, 0, 0, pw, ph);
    const { data } = probe.getImageData(0, 0, pw, ph);
    const grey = (x, y) => { const i = (y * pw + x) * 4; return Math.abs(data[i] - 128) < 6 && Math.abs(data[i + 1] - 128) < 6 && Math.abs(data[i + 2] - 128) < 6; };
    if (!grey(pw - 3, 2) || !grey(2, ph - 6) || !grey(pw - 3, ph - 6)) return [w, height];
    const mostly = (n, test) => { let c = 0; for (let k = 0; k < n; k += 4) c += test(k); return c / Math.ceil(n / 4) >= 0.6; };
    let right = pw, bottom = ph;
    while (right > 0 && mostly(ph, y => grey(right - 1, y))) right--;
    while (bottom > 0 && mostly(pw, x => grey(x, bottom - 1))) bottom--;
    const across = right / pw, down = bottom / ph;
    return across > 0.2 && across < 0.92 && down > 0.2 && down < 0.92 ? [Math.floor(across * W), Math.floor(down * H)] : [w, height];
  }

  /** Paint the newest picture as large as there is room, at the sharpness of this PC's screen. */
  draw(canvas = this.canvas, real = false) {
    if (!this.frame) return;
    const [w, height] = this.part(), sideways = this.turn % 180 !== 0;
    // The shape comes from the display itself: the pictures' own sizes vary a little.
    const { width: dw, height: dh } = this.display && (this.display.width > this.display.height) === this.wide ? this.display : { width: w, height };
    const shape = sideways ? dh / dw : dw / dh;
    let cw = sideways ? height : w, ch = sideways ? w : height;
    if (!real) {
      const room = this.el.getBoundingClientRect(), edge = 11, sharp = devicePixelRatio;
      const tall = Math.min(room.height - 40 - 2 * edge, (room.width - 150 - 2 * edge) / shape), wide = tall * shape;
      cw = Math.max(2, Math.round(wide * sharp));
      ch = Math.max(2, Math.round(tall * sharp));
      Object.assign(canvas.style, { width: `${wide}px`, height: `${tall}px` });
      this.device.style.setProperty("--round", `${Math.max(shape, 1 / shape) > 2 ? Math.min(wide, tall) * 0.135 : 8}px`);
      this.device.classList.add("ready");
    }
    if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
    const g = canvas.getContext("2d", { alpha: false });
    g.imageSmoothingQuality = "high";
    g.setTransform(1, 0, 0, 1, cw / 2, ch / 2);
    g.rotate(this.turn * Math.PI / 180);
    const [gw, gh] = sideways ? [ch, cw] : [cw, ch];
    g.drawImage(this.frame, 0, 0, w, height, -gw / 2, -gh / 2, gw, gh);
    g.setTransform(1, 0, 0, 1, 0, 0);
  }

  // -- touch and keys --

  /** A place in the window, as a place on the phone's screen held upright. */
  spot(clientX, clientY) {
    const box = this.canvas.getBoundingClientRect();
    const x = clamp((clientX - box.left) / box.width, 0, 1), y = clamp((clientY - box.top) / box.height, 0, 1);
    const [a, b] = { 0: [x, y], 90: [y, 1 - x], 180: [1 - x, 1 - y], 270: [1 - y, x] }[((this.turn % 360) + 360) % 360] || [x, y];
    return { x: Math.round(a * FULL), y: Math.round(b * FULL) };
  }
  touch(type, clientX, clientY, moving) {
    if (type === "contact") this.last = this.spot(clientX, clientY);
    act("touch", { type, ...this.last }, moving);
  }
  /** Let go of everything: nothing may stay pressed on the phone when the window can no longer see the release. */
  lift() {
    this.wheel = null;
    if (this.finger !== undefined) { this.finger = undefined; this.touch("release"); }
    if (this.keys.size) { this.keys.clear(); act("key", { usages: [] }); }
  }

  listen(signal) {
    const c = this.canvas, on = (target, type, act) => target.addEventListener(type, act, { signal });
    on(c, "pointerdown", e => {
      if (e.button) return;
      e.preventDefault();
      c.focus({ preventScroll: true });
      if (this.wheel) this.lift();
      c.setPointerCapture(e.pointerId);
      this.finger = e.pointerId;
      this.touch("contact", e.clientX, e.clientY);
    });
    on(c, "pointermove", e => { if (e.pointerId === this.finger) this.touch("contact", e.clientX, e.clientY, true); });
    const up = e => { if (e.pointerId === this.finger) { if (e.type === "pointerup") this.last = this.spot(e.clientX, e.clientY); this.lift(); } };
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) on(c, type, up);
    on(c, "contextmenu", e => { e.preventDefault(); press("home"); });
    on(c, "wheel", e => { e.preventDefault(); this.scroll(e); });
    on(window, "blur", () => this.lift());
    on(c, "blur", () => this.lift());
    on(c, "keydown", e => {
      e.stopPropagation(); // these keys belong to the phone, not to the window
      if (e.key === "F6") { e.preventDefault(); $("#actions button").focus(); return; }
      if (e.ctrlKey && e.code === "KeyV") return; // the paste event brings what this PC has copied
      const usage = USAGES[e.code];
      if (!usage || e.metaKey) return;
      e.preventDefault();
      if (e.repeat || this.keys.has(usage)) return;
      this.keys.add(usage);
      act("key", { usages: [...this.keys] });
      if (e.ctrlKey && ["KeyC", "KeyX"].includes(e.code)) this.fetchCopied();
    });
    on(c, "keyup", e => {
      e.stopPropagation();
      const usage = USAGES[e.code];
      if (usage && this.keys.delete(usage)) { e.preventDefault(); act("key", { usages: [...this.keys] }); }
    });
    on(document, "paste", e => { if (document.activeElement === c) { e.preventDefault(); this.paste(e.clipboardData); } });
  }

  /** The mouse wheel becomes a finger that drags, evenly and without a flick at the end. */
  scroll(e) {
    const step = e.deltaMode ? 32 : 1, room = this.canvas.getBoundingClientRect();
    const inside = (n, start, length) => clamp(n, start + length * 0.14, start + length * 0.86); // the edges have gestures of their own
    if (!this.wheel) {
      if (this.finger !== undefined) return;
      const x = inside(e.clientX, room.left, room.width), y = inside(e.clientY, room.top, room.height);
      this.finger = "wheel";
      const w = this.wheel = { x, y, toX: x, toY: y };
      this.touch("contact", x, y);
      let still = 0;
      const glide = () => {
        if (this.wheel !== w || this.over.signal.aborted) return;
        const dx = w.toX - w.x, dy = w.toY - w.y;
        still = Math.abs(dx) + Math.abs(dy) < 0.6 ? still + 1 : 0;
        if (still > 7) { this.lift(); return; }
        w.x += dx * 0.3;
        w.y += dy * 0.3;
        this.touch("contact", w.x, w.y, true);
        requestAnimationFrame(glide);
      };
      requestAnimationFrame(glide);
    }
    this.wheel.toX = inside(this.wheel.toX - e.deltaX * step, room.left, room.width);
    this.wheel.toY = inside(this.wheel.toY - e.deltaY * step, room.top, room.height);
  }

  paste(data) {
    const picture = [...data.files].find(f => f.type.startsWith("image/")), text = data.getData("text/plain");
    return attempt(async () => {
      if (text) await post("/api/screen/clipboard", { text });
      else if (picture) {
        const im = await createImageBitmap(picture), canvas = new OffscreenCanvas(im.width, im.height);
        canvas.getContext("2d").drawImage(im, 0, 0);
        await api("/api/screen/clipboard/image", { method: "POST", body: await canvas.convertToBlob({ type: "image/png" }) });
      } else return;
      act("key", { usages: [USAGES.ControlLeft] });
      act("key", { usages: [USAGES.ControlLeft, USAGES.KeyV] });
      act("key", { usages: [USAGES.ControlLeft] });
      act("key", { usages: [...this.keys] });
    });
  }
  /** What was just copied on the phone can be pasted on this PC as well. */
  async fetchCopied() {
    await pause(450);
    try {
      const { text } = await api("/api/screen/clipboard");
      if (text) await navigator.clipboard.writeText(text);
    } catch (e) { console.warn("clipboard:", e); }
  }

  // -- extras --

  rotate() {
    attempt(async () => {
      const { currentDeviceOrientation: now } = await post("/api/screen/rotate", { direction: "left" });
      if (this.upright === null) { this.turn = { portrait: 0, landscapeLeft: -90, portraitUpsideDown: 180, landscapeRight: 90 }[now] ?? this.turn; this.draw(); }
    });
    this.canvas.focus();
  }

  shoot() {
    if (!this.frame) return;
    const canvas = h("canvas");
    this.draw(canvas, true);
    attempt(async () => {
      const picture = await new Promise(done => canvas.toBlob(done, "image/png"));
      const { folder } = await api("/api/screen/picture", { method: "POST", body: picture });
      toast(`Screenshot saved in ${folder}`);
    });
    this.canvas.focus();
  }

  sound(on) {
    this.heard = on;
    remember("screen-sound", on);
    this.speaker.replaceChildren(icon(on ? "sound" : "muted"));
    this.speaker.title = on ? "Sound is on" : "Sound is off";
    this.speaker.setAttribute("aria-pressed", String(on));
    this.quiet?.abort();
    if (on) hear((this.quiet = new AbortController()).signal).catch(e => console.warn("sound:", e));
  }
}

/** Plays the phone's sound: plain samples in short portions, lined up one behind the other. */
async function hear(signal) {
  const RATE = 48000, LEAD = 0.06, BEHIND = 0.18; // seconds: a small reserve, and when it has grown too large
  const audio = new AudioContext({ sampleRate: RATE, latencyHint: "interactive" });
  const wake = () => audio.state === "suspended" && audio.resume();
  addEventListener("pointerdown", wake, { signal });
  signal.addEventListener("abort", () => audio.close(), { once: true });
  let next = 0;
  while (!signal.aborted) {
    try {
      const response = await fetch("/api/screen/sound", { signal });
      if (response.ok) for await (const data of pieces(response.body)) {
        const samples = new Int16Array(data.slice().buffer, 0, data.byteLength >> 1), length = samples.length >> 1;
        if (!length || audio.state !== "running") continue;
        const buffer = audio.createBuffer(2, length, RATE), sides = [buffer.getChannelData(0), buffer.getChannelData(1)];
        for (let n = 0; n < length; n++) { sides[0][n] = samples[2 * n] / 32768; sides[1][n] = samples[2 * n + 1] / 32768; }
        const now = audio.currentTime;
        if (next < now || next - now > BEHIND) next = now + LEAD;
        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.connect(audio.destination);
        source.start(next);
        next += buffer.duration;
      }
    } catch (e) { if (!signal.aborted) console.warn("sound:", e); }
    if (!signal.aborted) await pause(1000);
  }
}

/** The size of the pictures, which the description of an HEVC video ("hvcC") has in its sequence parameters. */
export function pictureSize(description) {
  try {
    let at = 23, unit;
    for (let lists = description[22]; lists && !unit; lists--) {
      const type = description[at] & 63;
      let count = description[at + 1] << 8 | description[at + 2];
      for (at += 3; count; count--) {
        const length = description[at] << 8 | description[at + 1];
        if (type === 33) unit ||= description.subarray(at + 4, at + 2 + length); // without its two bytes of header
        at += 2 + length;
      }
    }
    const bytes = [];
    unit.forEach((b, n) => { if (n < 2 || b !== 3 || unit[n - 1] || unit[n - 2]) bytes.push(b); }); // 0 0 3 stands for 0 0
    let bit = 0;
    const read = n => { let v = 0; while (n--) { if (bit >= bytes.length * 8) throw new RangeError("too short"); v = v * 2 + (bytes[bit >> 3] >> (7 - bit++ % 8) & 1); } return v; };
    const number = () => { let zeros = 0; while (!read(1)) zeros++; return 2 ** zeros - 1 + read(zeros); };
    read(4);
    const layers = read(3);
    read(1 + 96); // the profile and level
    const extra = Array.from({ length: layers }, () => [read(1), read(1)]);
    if (layers) read(2 * (8 - layers));
    for (const [profile, level] of extra) read(88 * profile + 8 * level);
    number();
    const colour = number();
    if (colour === 3) read(1);
    let width = number(), height = number();
    if (read(1)) { // a margin that isn't part of the picture
      const [left, right, top, bottom] = [number(), number(), number(), number()];
      width -= (left + right) * (colour === 1 || colour === 2 ? 2 : 1);
      height -= (top + bottom) * (colour === 1 ? 2 : 1);
    }
    return width > 0 && height > 0 ? [width, height] : null;
  } catch { return null; }
}

/** Splits a stream into its messages, each with its length in front. */
async function* pieces(body) {
  const reader = body.getReader();
  let held = [], size = 0, want = 4, head = true;
  const take = n => { // the first n bytes, joined only when they are complete
    const out = new Uint8Array(n);
    let at = 0;
    while (at < n) {
      const part = held[0], use = Math.min(part.length, n - at);
      out.set(part.subarray(0, use), at);
      at += use;
      if (use === part.length) held.shift(); else held[0] = part.subarray(use);
    }
    size -= n;
    return out;
  };
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return;
      held.push(value);
      size += value.length;
      while (size >= want) {
        const data = take(want);
        if (head) want = new DataView(data.buffer).getUint32(0);
        else { yield data; want = 4; }
        head = !head;
        if (!head && !want) { want = 4; head = true; }
      }
    }
  } finally { reader.cancel().catch(() => {}); }
}

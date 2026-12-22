import { closeScreen, openScreen } from "./screen.js";

export const $ = (s, root = document) => root.querySelector(s);
const VIDEO = 1, LIVE = 2, FAVORITE = 4, EDITED = 8, SELFIE = 16, RAW = 32, BURST = 64, CLOUD = 128, COPIED = 256;

/** Build an element: h("button.primary", {onclick}, "Copy"). Text is always inserted as text. */
export function h(spec, props = {}, ...children) {
  const [tag, ...classes] = spec.split(".");
  const el = document.createElement(tag || "div");
  if (classes.length) el.className = classes.join(" ");
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === false || v === null) continue;
    if (k in el && !k.startsWith("aria")) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false));
  return el;
}
export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

/** Make `old` look like `now` while keeping its elements, so clicks, focus and scrolling survive. */
function patch(old, now) {
  if (old.nodeName !== now.nodeName) return old.replaceWith(now);
  if (old.nodeType === 3) { if (old.data !== now.data) old.data = now.data; return; }
  for (const { name } of [...old.attributes]) if (!now.hasAttribute(name)) old.removeAttribute(name);
  for (const { name, value } of now.attributes) if (old.getAttribute(name) !== value) old.setAttribute(name, value);
  old.onclick = now.onclick;
  patchChildren(old, [...now.childNodes]);
}
function patchChildren(old, want) {
  const was = [...old.childNodes];
  want.forEach((n, i) => was[i] ? patch(was[i], n) : old.append(n));
  for (const n of was.slice(want.length)) n.remove();
}

/** For an image that failed to load: tries again in a moment, then gives up. The iPhone may just be reconnecting. */
const orElse = giveUp => function () {
  if (this.retried) return giveUp(this);
  this.retried = true;
  setTimeout(() => { if (this.isConnected) this.src = this.src; }, 2500);
};

const number = n => n.toLocaleString();
const count = (n, one, many = one + "s") => `${number(n)} ${n === 1 ? one : many}`;
function size(bytes) {
  if (bytes < 1000) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let n = bytes / 1000, u = 0;
  while (n >= 999.5 && u < 3) { n /= 1000; u++; }
  return `${n < 10 && u ? n.toFixed(1) : Math.round(n)} ${units[u]}`;
}
function clock(seconds) {
  const s = Math.round(seconds), m = Math.floor(s / 60), p = n => String(n).padStart(2, "0");
  return m >= 60 ? `${Math.floor(m / 60)}:${p(m % 60)}:${p(s % 60)}` : `${m}:${p(s % 60)}`;
}
function remaining(seconds) {
  if (seconds < 60) return "less than a minute left";
  const m = Math.round(seconds / 60);
  return m < 60 ? `${count(m, "minute")} left` : `${Math.floor(m / 60)} h ${m % 60} min left`;
}
const monthFormat = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
const dayFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "long", timeZone: "UTC" });
const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone: "UTC" });
const fileFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

let toastTimer;
export function toast(text) {
  const el = $("#toast");
  el.textContent = text;
  el.popover = "manual"; // above an open viewer or sheet
  if (el.matches(":popover-open")) el.hidePopover();
  el.showPopover();
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 4500);
}
export async function api(path, options) {
  const response = await fetch(path, options);
  const body = response.headers.get("content-type")?.includes("json") ? await response.json() : null;
  if (!response.ok) throw new Error(body?.error || "Something went wrong. Try again.");
  return body;
}
export const post = (path, body) => api(path, { method: "POST", body: body && JSON.stringify(body) });
export const attempt = async work => { try { return await work(); } catch (e) { toast(e.message); } };

export function remembered(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
export const remember = (key, value) => localStorage.setItem(key, JSON.stringify(value));

// ---- state ------------------------------------------------------------------

export const S = {
  live: null, version: 0, assets: [], byId: new Map(), albums: [], hidden: 0, apps: null,
  view: { type: "albums" }, query: "", items: [], selected: new Set(), anchor: null,
  zoom: remembered("zoom", 150), place: 0, selecting: false, icons: remembered("file-icons", true), dates: null, sort: { album: "", set: "new" }, sends: [], activityHidden: false,
};

const COLLECTIONS = [
  ["all", "All photos", "photos", () => true],
  ["new", "Not copied yet", "new", a => !(a.flags & (COPIED | CLOUD))],
  ["favorites", "Favourites", "fav", a => a.flags & FAVORITE],
];
const TYPES = [
  ["videos", "Videos", "video", a => a.flags & VIDEO],
  ["live", "Live Photos", "live", a => a.flags & LIVE],
  ["selfies", "Selfies", "selfie", a => a.flags & SELFIE],
  ["panoramas", "Panoramas", "pano", a => !(a.flags & VIDEO) && a.subtype === 1],
  ["slomo", "Slo-mo", "slow", a => a.flags & VIDEO && a.subtype === 101],
  ["timelapse", "Time-lapse", "lapse", a => a.flags & VIDEO && a.subtype === 102],
  ["bursts", "Bursts", "burst", a => a.flags & BURST],
  ["screenshots", "Screenshots", "screen", a => a.subtype === 10],
  ["recordings", "Screen recordings", "record", a => a.flags & VIDEO && a.subtype === 103],
  ["raw", "RAW", "type", a => a.flags & RAW],
  ["edited", "Edited", "edit", a => a.flags & EDITED],
  ["cloud", "Only in iCloud", "cloud", a => a.flags & CLOUD],
];

async function loadLibrary(version) {
  const data = await api("/api/library");
  S.version = version;
  S.anchor = null;
  S.assets = data.assets.map(([id, created, tz, w, h, duration, subtype, name, bytes, flags, caption]) =>
    ({ id, at: (created + tz) * 1000, w, h, duration, subtype, name, bytes, flags, caption }));
  S.byId = new Map(S.assets.map(a => [a.id, a]));
  S.albums = data.albums.map(a => ({ ...a, items: a.items.map(n => S.assets[n]) }));
  S.hidden = data.hidden;
  for (const id of S.selected) {
    if (S.view.type === "albums" ? !S.albums.some(a => a.id === id) : !noPhotos(S.view.type) && !S.byId.has(id)) S.selected.delete(id);
  }
  if (S.view.type === "album" && !S.albums.some(a => a.id === S.view.id)) { S.view = { type: "albums" }; S.selected.clear(); S.selecting = false; }
}

// ---- live updates from the program ------------------------------------------

function listen() {
  const events = new EventSource("/api/events");
  let working = Promise.resolve();
  events.onmessage = e => { const now = JSON.parse(e.data); working = working.then(() => update(now)).catch(console.error); };
  events.onerror = () => {
    if (S.live?.status !== "closed") update({ ...(S.live || { jobs: [] }), status: "closed" });
  };
}

async function update(now) {
  const before = S.live;
  S.live = now;
  if (now.status === "ready" && now.version !== S.version && !$("#viewer").open) {
    const shown = !$("#app").hidden;
    try { await loadLibrary(now.version); } catch { return; } // the next update retries
    if (!shown) S.apps = null;
    const keep = S.place;
    renderStatus(); // a hidden grid has no width to fill
    if (shown && S.view.type === "files") { renderNav(); if (folder.failed) openFolder(); }
    else { render(); $("#scroll").scrollTop = keep; paint(); }
    if (!S.apps) loadApps();
  }
  const differs = key => JSON.stringify(now[key]) !== JSON.stringify(before?.[key]);
  if (now.status !== before?.status || now.progress !== before?.progress || differs("asking") || (now.asking && differs("phones"))) renderStatus();
  if (now.status === "ready" && V.retry && $("#viewer").open) { V.retry = false; renderViewer(); }
  if (differs("phone") || differs("phones")) renderPhone();
  if (differs("screen") && S.view.type === "screen" && !$("#app").hidden) openScreen();
  renderUpdate();
  for (const job of now.jobs) {
    const was = before?.jobs.find(j => j.id === job.id);
    if (!was) S.activityHidden = false;
    if (was?.active && !job.active) S.activityHidden = false;
  }
  renderActivity();
}

const loadApps = () => attempt(async () => {
  S.apps = await api("/api/apps");
  renderNav();
  if (S.view.type === "files") { $("#title").textContent = placeName(); renderNotice(); }
  if (S.view.type === "apps") renderApps();
});

const HELP = {
  connecting: ["Looking for your iPhone…"],
  closed: ["PlugDrop has closed", "Close this window and open PlugDrop again from its shortcut."],
  no_phone: ["Connect your iPhone", "Plug any iPhone or iPad into this PC with a USB cable and unlock it. Your albums appear here by themselves.",
    null, "Nothing happens? Some cables only charge. Try another one, plugged straight into the PC."],
  untrusted: ["Trust this PC on your iPhone", null, ["Unlock your iPhone.", "Tap Trust when it asks about this computer.", "Enter your passcode."],
    "This is asked only once. No question on the screen? Unplug the cable and plug it back in."],
  locked: ["Unlock your iPhone", "Enter your passcode on it to continue."],
  denied: ["Your iPhone was told not to trust this PC", "Unplug it, plug it back in, then tap Trust."],
  no_service: ["One Apple component is needed", "Windows reaches your albums through Apple’s USB service, which comes with the free Apple Devices app. Open the app once to start the service."],
  library_error: ["Your photo library couldn’t be read"],
  error: ["Couldn’t connect to your iPhone", "Unplug it, plug it back in and unlock it."],
};

const kind = () => S.live?.phone?.kind || S.live?.asking?.kind || "iPhone";
export const own = text => text && kind() !== "iPhone" ? text.replaceAll("iPhone", kind()) : text;

/** Switch to another phone that is plugged in. */
const usePhone = udid => attempt(async () => {
  try { await post("/api/phone", { udid }); } catch (e) { renderPhone(); throw e; }
  S.version = 0;
  S.apps = null;
  Object.assign(S, { view: { type: "albums" }, query: "", dates: null, selecting: false });
  S.selected.clear();
  $("#search").value = "";
});

function renderStatus() {
  const { status, detail, progress } = S.live, ready = status === "ready" || (["loading", "connecting"].includes(status) && S.version > 0); // a short hiccup hides nothing
  $("#app").hidden = !ready;
  $("#welcome").hidden = ready;
  if (ready) { $("#refresh")?.toggleAttribute("disabled", status !== "ready"); return; }
  closeScreen();
  if ($("#viewer").open) $("#viewer").close();
  if ($("#copy").open) $("#copy").close();
  S.version = 0;
  if (status === "loading") {
    $("#welcome").replaceChildren(
      h("h1", {}, "Reading your photo library"),
      h("p", {}, progress < 1 ? "Copying the album list from your iPhone." : "Matching albums and files."),
      h("div.meter", {}, h("i", { style: `transform:scaleX(${progress})` })));
    return;
  }
  const [title, text, steps, hint] = HELP[status] || HELP.error, { asking, phones = [] } = S.live;
  const others = asking ? phones.filter(p => p.udid !== asking.udid) : [];
  $("#welcome").replaceChildren(...[
    h("h1", {}, asking?.name ? title.replace("your iPhone", asking.name).replace("Your iPhone", asking.name) : own(title)),
    text && h("p", {}, status === "no_phone" ? text : own(text)),
    steps && h("ol", {}, steps.map(s => h("li", {}, own(s)))),
    hint && h("p.hint", {}, hint),
    others.length > 0 && h("div.buttons", {}, others.map(p => h("button", { onclick: () => usePhone(p.udid) }, `Use ${p.name} instead`))),
    (status === "library_error" || status === "error") && detail && h("p", {}, detail),
    status === "no_service" && h("div.buttons", {},
      h("button.primary", { onclick: () => post("/api/open-apple-devices") }, "Open Apple Devices"),
      h("button", { onclick: () => { location.href = "ms-windows-store://pdp/?ProductId=9NP83LWLPZ9K"; } }, "Get it from Microsoft Store")),
    status === "library_error" && h("div.buttons", {}, h("button.primary", { onclick: () => post("/api/refresh") }, "Try again")),
  ].filter(Boolean));
}

// ---- new versions -----------------------------------------------------------

/** Release notes are written in Markdown; headings, lists and plain lines are all they need here. */
function notes(text) {
  const plain = s => s.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/[*_`]{1,3}/g, "");
  return text.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line =>
    line.startsWith("#") ? h("h3", {}, plain(line.replace(/^#+\s*/, ""))) : /^[-*+] /.test(line) ? h("li", {}, plain(line.slice(2))) : h("p", {}, plain(line)));
}

function renderUpdate() {
  const u = S.live.update, dialog = $("#update"), pill = $("#new-version");
  pill.hidden = !u;
  if (!u) return;
  const going = ["downloading", "waiting", "restarting"].includes(u.state);
  pill.textContent = going ? "Updating…" : `Update to ${u.version}`;
  $("#update-title").textContent = `PlugDrop ${u.version} is available`;
  $("#update-text").textContent = { downloading: "Downloading…", waiting: "PlugDrop restarts by itself as soon as the current copy has finished.",
    restarting: "Restarting…", failed: u.error }[u.state] || `You have ${u.current}. Updating takes a few seconds, and PlugDrop opens again by itself.`;
  $("#update-text").className = u.state === "failed" ? "bad" : "";
  $(".meter", dialog).hidden = u.state !== "downloading";
  $(".meter i", dialog).style.transform = `scaleX(${u.progress})`;
  $("#update-now").hidden = going;
  $("#update-now").textContent = u.state === "failed" ? "Try again" : "Update now";
  $("#update-later").textContent = going ? "Hide" : "Later";
  if ($("#update-notes").dataset.of !== u.version) { $("#update-notes").dataset.of = u.version; $("#update-notes").replaceChildren(...notes(u.notes)); }
  if (S.told !== u.version && !document.querySelector("dialog[open]")) { S.told = u.version; dialog.showModal(); $("#update-now").focus(); }
}
$("#new-version").onclick = () => $("#update").showModal();
$("#update-later").onclick = () => $("#update").close();
$("#update-now").onclick = () => attempt(() => post("/api/update"));

// ---- sidebar ----------------------------------------------------------------

function renderPhone() {
  const p = S.live.phone, plugged = S.live.phones || [];
  if (!p?.total) return;
  $("#phone").replaceChildren(
    plugged.length > 1
      ? h("select", { "aria-label": "iPhone to show", title: "Show another iPhone", onchange: e => usePhone(e.target.value) },
        plugged.map(x => h("option", { value: x.udid, selected: x.udid === p.udid }, x.name)))
      : h("strong", { title: p.name }, p.name),
    h("small", {}, `${p.model}, ${p.kind === "iPad" ? "iPadOS" : "iOS"} ${p.ios}`),
    h("div.meter", {}, h("i", { style: `transform:scaleX(${(p.total - p.free) / p.total})` })),
    h("small", {}, `${size(p.free)} free of ${size(p.total)}`));
}

function go(view) {
  S.view = view;
  S.selected.clear();
  S.anchor = null;
  S.query = $("#search").value = "";
  S.dates = null;
  S.selecting = false;
  if (view.type === "screen") openScreen(true);
  render();
  $("#scroll").scrollTop = S.place = 0;
}
const noPhotos = type => ["files", "storage", "apps", "screen"].includes(type);
const sameView = v => v.type === S.view.type && v.id === S.view.id;

function renderNav() {
  const picture = (src, symbol) => h("img", { src, alt: "", loading: "lazy", decoding: "async", onerror: orElse(el => el.replaceWith(icon(symbol))) });
  const item = (view, label, symbol, n, src) =>
    h("button", { onclick: () => go(view), title: label, "aria-current": sameView(view) || (view.type === "apps" && S.view.type === "files") ? "page" : undefined },
      src ? picture(src, symbol) : icon(symbol), h("span", {}, label), n !== undefined && h("small", {}, number(n)));
  const set = ([id, label, symbol, test], always) => {
    const n = S.assets.filter(test).length;
    return (n || always) && item({ type: "set", id }, label, symbol, n);
  };
  const [all, fresh, favorites] = COLLECTIONS;
  const scroll = $("#nav").scrollTop, at = [...$("#nav").children].indexOf(document.activeElement);
  $("#nav").replaceChildren(...[
    item({ type: "albums" }, "Albums", "albums", S.albums.length),
    set(all, true), set(fresh, true), set(favorites),
    h("h2", {}, kind()), item({ type: "apps" }, own("On My iPhone"), "folder"), item({ type: "storage" }, "Storage", "storage"),
    item({ type: "screen" }, own("iPhone Screen"), "mirror"),
    h("h2", {}, "Media types"), ...TYPES.map(t => set(t)),
    S.albums.length > 0 && h("h2", {}, "My albums"),
    ...S.albums.map(a => item({ type: "album", id: a.id }, [...a.folder, a.title].join(" / "), "album", a.items.length, a.cover && `/api/thumb/${a.cover}`)),
  ].filter(Boolean));
  if (at >= 0) $("#nav").children[at]?.focus({ preventScroll: true });
  $("#nav").scrollTop = scroll;
}

// ---- main area --------------------------------------------------------------

function matches(a, words) {
  const text = `${a.name} ${a.caption} ${dayFormat.format(a.at)}`.toLowerCase();
  return words.every(w => text.includes(w));
}

// ---- dates ------------------------------------------------------------------

/** Photos carry the clock time of the place where they were taken, counted as if it were UTC. Days are counted the same way. */
const DAY = 864e5;
const dayOf = (year, month, date) => Date.UTC(year, month, date);
const PRESETS = [ // name, and its first and last day given today's year, month and date
  ["Today", (y, m, d) => [dayOf(y, m, d), dayOf(y, m, d)]],
  ["Yesterday", (y, m, d) => [dayOf(y, m, d - 1), dayOf(y, m, d - 1)]],
  ["Last 7 days", (y, m, d) => [dayOf(y, m, d - 6), dayOf(y, m, d)]],
  ["Last 30 days", (y, m, d) => [dayOf(y, m, d - 29), dayOf(y, m, d)]],
  ["This month", (y, m) => [dayOf(y, m, 1), dayOf(y, m + 1, 0)]],
  ["Last month", (y, m) => [dayOf(y, m - 1, 1), dayOf(y, m, 0)]],
  ["This year", y => [dayOf(y, 0, 1), dayOf(y, 11, 31)]],
  ["Last year", y => [dayOf(y - 1, 0, 1), dayOf(y - 1, 11, 31)]],
];

/** The chosen days as [first, last]; either may be missing. */
function chosenDays() {
  if (!S.dates) return [null, null];
  const preset = PRESETS.find(p => p[0] === S.dates.preset), now = new Date();
  if (preset) return preset[1](now.getFullYear(), now.getMonth(), now.getDate());
  const { from, to } = S.dates;
  return from !== null && to !== null && from > to ? [to, from] : [from, to];
}
function datesLabel() {
  if (!S.dates) return "";
  if (S.dates.preset) return S.dates.preset;
  const [from, to] = chosenDays(), day = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
  return from === null ? `Until ${day.format(to)}` : to === null ? `Since ${day.format(from)}` : day.formatRange(from, to);
}
function chooseDates(dates) {
  S.dates = dates;
  S.selected.clear();
  S.anchor = null;
  render();
  $("#scroll").scrollTop = 0;
}
function renderDates() {
  const [from, to] = chosenDays(), iso = at => at === null ? "" : new Date(at).toISOString().slice(0, 10);
  const button = $("#dates");
  button.classList.toggle("on", !!S.dates);
  button.title = S.dates ? `Dates: ${datesLabel()}` : "Choose dates";
  button.setAttribute("aria-label", button.title);
  const choice = (name, dates) => h("button", { "aria-pressed": String((S.dates?.preset ?? (S.dates ? null : "All dates")) === name), onclick: () => chooseDates(dates) }, name);
  patchChildren($("#presets"), [choice("All dates", null), ...PRESETS.map(([name]) => choice(name, { preset: name }))]);
  for (const [id, at] of [["from", from], ["to", to]]) if (document.activeElement !== $(`#${id}`)) $(`#${id}`).value = iso(at);
}
for (const id of ["from", "to"]) $(`#${id}`).onchange = () => {
  const [from, to] = ["from", "to"].map(x => { const at = $(`#${x}`).valueAsNumber; return Number.isNaN(at) ? null : at; });
  chooseDates(from === null && to === null ? null : { from, to });
};

function render() {
  renderNav();
  const { type, id } = S.view, words = S.query.toLowerCase().split(/\s+/).filter(Boolean);
  grid = null;
  $("#search").hidden = noPhotos(type);
  $("#zoom").hidden = $("#sort").hidden = $("#dates").hidden = type === "albums" || $("#search").hidden;
  const back = { album: "Back to albums", files: "Back" }[type];
  $("#back").hidden = !back;
  if (back) $("#back").ariaLabel = $("#back").title = back;
  $("#notice").hidden = true;
  if (type === "screen") { openScreen(); paintSelection(); return; }
  closeScreen();
  if (type === "files") { openFolder(); renderNotice(); return; }
  if (type === "storage") { openStorage(); return; }
  if (type === "apps") { renderApps(); loadApps(); return; }
  if (type === "albums") renderAlbums(words);
  else {
    const album = type === "album" && S.albums.find(a => a.id === id);
    const collection = [...COLLECTIONS, ...TYPES].find(c => c[0] === id);
    const sort = S.sort[type], source = album ? album.items : S.assets.filter(collection[3]);
    $("#sort").value = sort;
    $("#sort").options[0].hidden = !album;
    const [from, to] = chosenDays(), some = words.length > 0 || !!S.dates;
    S.items = source.filter(a => (from === null || a.at >= from) && (to === null || a.at < to + DAY) && (!words.length || matches(a, words)));
    renderDates();
    if (sort) S.items.sort({ new: (a, b) => b.at - a.at, old: (a, b) => a.at - b.at, big: (a, b) => b.bytes - a.bytes }[sort]);
    const videos = S.items.filter(a => a.flags & VIDEO).length, photos = S.items.length - videos;
    heading(album ? album.title : collection[1],
      [datesLabel(), photos && count(photos, "photo"), videos && count(videos, "video"), S.items.length && size(S.items.reduce((n, a) => n + a.bytes, 0))]
        .filter(Boolean).join(", "));
    actions(
      id === "all" && refreshButton(),
      S.items.length > 0 && selectButton(),
      S.items.length > 0 && h("button.primary", { onclick: () => copyPhotos(S.items) }, `Copy ${words.length ? "results" : some ? "these" : "all"} to PC`));
    renderGrid(sort === "new" || sort === "old", some);
  }
  renderNotice();
  if (type !== "albums") {
    const here = new Set(S.items.map(a => a.id));
    for (const i of S.selected) if (!here.has(i)) S.selected.delete(i);
  }
  paintSelection();
}

export function heading(title, subtitle) {
  $("#title").textContent = title;
  $("#title").title = title;
  $("#subtitle").replaceChildren(...[subtitle].flat());
  document.title = `${title} - PlugDrop`;
}
export const actions = (...buttons) => $("#actions").replaceChildren(...buttons.filter(Boolean));
const refreshButton = () => h("button.icon", {
  id: "refresh", onclick: () => post("/api/refresh"), "aria-label": "Refresh from iPhone", title: "Refresh from iPhone",
  disabled: S.live.status === "loading",
}, icon("refresh"));
const empty = (title, text) => h("div.empty", {}, h("strong", {}, title), text && h("span", {}, text));

function renderNotice() {
  const el = $("#notice");
  if (S.view.type === "files") {
    const app = S.apps?.find(a => a.id === S.view.id);
    el.hidden = !app;
    if (app) {
      el.replaceChildren(h("span", {}, app.in_files
        ? `To add photos to your iPhone’s library, send them here. Then on the iPhone open Files, On My iPhone, ${app.name}, select them and tap Share, Save Images.`
        : `Files you send here appear inside ${app.name} on your iPhone.`));
    }
    return;
  }
  const slow = S.live.phone?.slow_cable && !remembered("cable-hint-closed", false);
  el.hidden = !slow;
  if (slow) {
    el.replaceChildren(
      h("span", {}, `This cable runs at USB 2 speed (${Math.round(S.live.phone.speed / 1e6)} MB/s). Your ${S.live.phone.model} supports much faster USB 3 cables (10 Gb/s).`),
      h("button.icon", { "aria-label": "Dismiss", onclick: () => { remember("cable-hint-closed", true); el.hidden = true; paint(); } }, icon("close")));
  }
}

function renderAlbums(words) {
  const shown = S.albums.filter(a => words.every(w => [...a.folder, a.title].join(" ").toLowerCase().includes(w)));
  heading("Albums", `${count(S.albums.length, "album")} on this iPhone${S.hidden ? `. ${count(S.hidden, "hidden item")} left out` : ""}`);
  actions(refreshButton(), shown.length > 0 && selectButton(), shown.length > 0 && h("button.primary", { onclick: () => copyAlbums(shown) }, "Copy all albums to PC"));
  const groups = new Map();
  for (const a of shown) {
    const key = a.shared ? "Shared albums" : a.folder.join(" / ");
    groups.set(key, [...(groups.get(key) || []), a]);
  }
  const ordered = [...groups].sort(([a], [b]) => (a !== "") - (b !== ""));
  S.items = ordered.flatMap(([, list]) => list);
  const card = a => {
    const el = h("div.album", { "data-id": a.id },
      h("button", { onclick: e => choose(e, a) || go({ type: "album", id: a.id }) },
        h("span.cover", {}, a.cover ? h("img", { src: `/api/thumb/${a.cover}`, alt: "", loading: "lazy", decoding: "async", onerror: orElse(el => el.replaceWith(icon("photos"))) }) : icon("photos")),
        h("b", {}, a.title), h("small", {}, number(a.items.length))),
      h("button.pick", { onclick: e => choose(e, a, true), "aria-label": `Select ${a.title}` }, icon("check")));
    return el;
  };
  const content = ordered.flatMap(([name, list]) => [name && h("h2", {}, name), ...list.map(card)]);
  $("#content").replaceChildren(shown.length ? h("div.albums", {}, content)
    : words.length ? empty("No albums match") : empty("No albums yet", "Albums you make in the iPhone’s Photos app appear here."));
  paintSelection();
}

// ---- photo grid: only the visible rows exist in the page ----------------------

let grid = null;
const HEADER = 48, GAP = 3;

function renderGrid(byMonth, searching) {
  if (!S.items.length) {
    $("#content").replaceChildren(S.dates ? empty("No photos from these dates", h("button", { onclick: () => chooseDates(null) }, "Show all dates")) : searching ? empty("Nothing matches", "Try a file name, a word from a caption, or a date such as “March 2025”.")
      : S.view.id === "new" ? empty("Everything is on this PC", "New photos you take will show up here.") : empty("This album is empty"));
    return;
  }
  const el = h("div.grid");
  $("#content").replaceChildren(el);
  grid = { el, byMonth, rows: [], live: new Map(), columns: 1 };
  measure();
}

function measure() {
  if (!grid) return;
  const width = $("#scroll").clientWidth;
  if (!width) return; // hidden; it is measured when it appears
  const columns = Math.max(2, Math.floor((width + GAP) / (S.zoom + GAP)));
  const tile = (width - GAP * (columns - 1)) / columns;
  let y = 0, n = 0;
  const rows = [], month = a => { const d = new Date(a.at); return d.getUTCFullYear() * 12 + d.getUTCMonth(); };
  const turn = S.sort[S.view.type] === "old" ? -1 : 1; // photos near midnight can be a month out of order
  while (n < S.items.length) {
    let end = S.items.length;
    if (grid.byMonth) {
      const label = monthFormat.format(S.items[n].at), m = month(S.items[n]) * turn;
      end = n + 1;
      while (end < S.items.length && month(S.items[end]) * turn >= m) end++;
      rows.push({ y, height: HEADER, label, from: n, to: end });
      y += HEADER;
    }
    for (; n < end; n += columns) {
      rows.push({ y, height: tile + GAP, from: n, to: Math.min(n + columns, end) });
      y += tile + GAP;
    }
    n = end;
  }
  for (const nodes of grid.live.values()) discard(nodes);
  Object.assign(grid, { rows, columns, tile, width, live: new Map() });
  grid.el.style.height = `${y + 90}px`;
  paint();
}

function discard(nodes) {
  for (const node of nodes) { $("img", node)?.removeAttribute("src"); node.remove(); } // also cancels the download
}

function paint() {
  if (!grid?.rows.length || !$("#scroll").clientWidth) return;
  S.place = $("#scroll").scrollTop;
  const top = $("#scroll").scrollTop - grid.el.offsetTop - 600, bottom = top + $("#scroll").clientHeight + 1200;
  let low = 0, high = grid.rows.length;
  while (low < high) { const mid = (low + high) >> 1; if (grid.rows[mid].y + grid.rows[mid].height < top) low = mid + 1; else high = mid; }
  const wanted = new Set();
  for (let r = low; r < grid.rows.length && grid.rows[r].y < bottom; r++) wanted.add(r);
  for (const [r, nodes] of grid.live) if (!wanted.has(r)) { discard(nodes); grid.live.delete(r); }
  for (const r of wanted) {
    if (grid.live.has(r)) continue;
    const row = grid.rows[r];
    const nodes = row.label ? [monthHeader(row)] : Array.from({ length: row.to - row.from }, (_, c) => photoTile(row.from + c, c, row.y));
    const after = Math.min(...[...grid.live.keys()].filter(k => k > r)), before = grid.live.get(after)?.[0] ?? null;
    for (const node of nodes) grid.el.insertBefore(node, before); // Tab follows the order on screen
    grid.live.set(r, nodes);
  }
}

const monthHeader = row => h("h2", { style: `top:${row.y}px` }, row.label,
  h("button.link", { onclick: () => {
    const ids = S.items.slice(row.from, row.to).map(a => a.id), all = ids.every(i => S.selected.has(i));
    for (const i of ids) all ? S.selected.delete(i) : S.selected.add(i);
    paintSelection();
  } }, "Select month"));

function photoTile(n, column, y) {
  const a = S.items[n], badges = [];
  if (a.flags & FAVORITE) { const heart = icon("fav"); heart.setAttribute("class", "heart"); badges.push(heart); }
  if (a.flags & CLOUD) badges.push(icon("cloud"));
  if (a.flags & LIVE) badges.push(icon("live"));
  if (a.flags & RAW) badges.push("RAW");
  if (a.flags & VIDEO) badges.push(clock(a.duration));
  const el = h("div.tile", { "data-id": a.id, "data-kind": a.flags & VIDEO ? "Video" : "No preview",
    style: `left:${column * (grid.tile + GAP)}px;top:${y}px;width:${grid.tile}px;height:${grid.tile}px` },
  h("button", { "data-n": n, "aria-label": `${a.flags & VIDEO ? "Video" : "Photo"}, ${timeFormat.format(a.at)}`, onclick: e => choose(e, a) || e.detail > 1 || view(n, el) },
    h("img", { src: `/api/thumb/${a.id}`, alt: "", decoding: "async", draggable: false, onerror: orElse(img => { img.remove(); el.classList.add("missing"); }) })),
  badges.length > 0 && h("div.badges", {}, badges),
  h("button.pick", { onclick: e => choose(e, a, true), tabIndex: -1, "aria-label": "Select" }, icon("check")));
  mark(el);
  return el;
}

// ---- selection --------------------------------------------------------------

const selectButton = () => h("button", { id: "select", onclick: () => selecting(!S.selecting), title: S.selecting ? "Leave selecting (Esc)" : "Select several items" }, S.selecting ? "Cancel" : "Select");

function selecting(on) {
  S.selecting = on;
  if (!on) S.selected.clear();
  S.anchor = null;
  $("#select")?.replaceWith(selectButton());
  if (S.view.type === "files") renderFiles(); else paintSelection();
}
function selectAll() {
  if (S.view.type === "files") { folder.entries.forEach(e => S.selected.add(e.name)); renderFiles(); }
  else { S.items.forEach(x => S.selected.add(x.id)); paintSelection(); }
}

/** While selecting, dragging across photos selects them, as on the iPhone. */
let sweep = null;
addEventListener("dragstart", e => e.preventDefault()); // a picture dragged by the browser would take the pointer away
function endSweep() {
  if (sweep?.moved) {
    S.anchor = sweep.last;
    const eat = e => e.stopPropagation(); // the click that follows isn't one
    addEventListener("click", eat, true);
    setTimeout(() => removeEventListener("click", eat, true), 50);
  }
  sweep = null;
  document.body.classList.remove("sweeping");
}
function sweepTo(x, y) {
  const n = document.elementFromPoint(x, y)?.closest(".tile")?.querySelector("[data-n]")?.dataset.n;
  if (n === undefined || +n === sweep.last) return;
  sweep.last = +n;
  if (+n !== sweep.from) sweep.moved = true;
  if (!sweep.moved) return;
  S.selected = new Set(sweep.before);
  for (let k = Math.min(sweep.from, +n); k <= Math.max(sweep.from, +n); k++) S.selected[sweep.adding ? "add" : "delete"](S.items[k].id);
  paintSelection();
}
$("#content").addEventListener("pointerdown", e => {
  const tile = S.selecting && grid && !e.button && e.pointerType === "mouse" && !e.shiftKey && e.target.closest(".tile");
  if (!tile) return;
  const from = +$("[data-n]", tile).dataset.n;
  sweep = { from, last: from, before: new Set(S.selected), adding: !S.selected.has(tile.dataset.id), moved: false, x: e.clientX, y: e.clientY };
  const step = () => { // near an edge, the photos scroll along
    if (!sweep) return;
    const box = $("#scroll").getBoundingClientRect(), push = sweep.y < box.top + 90 ? sweep.y - box.top - 90 : sweep.y > box.bottom - 60 ? sweep.y - box.bottom + 60 : 0;
    if (push && sweep.moved) { $("#scroll").scrollTop += push / 4; sweepTo(sweep.x, Math.max(box.top + 92, Math.min(box.bottom - 4, sweep.y))); }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
  document.body.classList.add("sweeping"); // bars floating above the photos are ignored meanwhile
});
addEventListener("pointermove", e => { if (sweep && !(e.buttons & 1)) endSweep(); else if (sweep) { sweep.x = e.clientX; sweep.y = e.clientY; sweepTo(e.clientX, e.clientY); } });
for (const end of ["pointerup", "pointercancel", "blur"]) addEventListener(end, endSweep);

/** Handles a click as a selection if it is one. Returns true if it was. */
function choose(event, item, always = false) {
  const n = S.items.indexOf(item);
  if (event.shiftKey && S.anchor !== null) {
    for (let k = Math.min(S.anchor, n); k <= Math.max(S.anchor, n); k++) S.selected.add(S.items[k].id);
  } else if (always || event.ctrlKey || event.metaKey || event.shiftKey || S.selecting || S.selected.size) {
    S.selected.has(item.id) ? S.selected.delete(item.id) : S.selected.add(item.id);
    S.anchor = n;
  } else { S.anchor = n; return false; }
  paintSelection();
  return true;
}

function mark(el) {
  const on = S.selected.has(el.dataset.id);
  el.classList.toggle("on", on);
  $(".pick", el)?.setAttribute("aria-pressed", on);
}

function paintSelection() {
  for (const el of document.querySelectorAll("#content [data-id]")) mark(el);
  $("#content").classList.toggle("selecting", S.selecting || S.selected.size > 0);
  renderSelection();
}

function renderSelection() {
  const bar = $("#selection"), n = S.selected.size;
  const type = S.view.type;
  bar.hidden = !n && !S.selecting;
  if (bar.hidden) return;
  const total = type === "files" ? folder.entries.length : S.items.length, all = n < total && h("button", { onclick: selectAll }, "Select all");
  if (!n) {
    S.paste = null;
    bar.replaceChildren(h("span", {}, grid ? "Click or drag across items to select them" : "Click items to select them"), ...[all].filter(Boolean));
    return;
  }
  let label, copy, paste;
  if (type === "files") {
    const chosen = folder.entries.filter(e => S.selected.has(e.name));
    const bytes = chosen.reduce((t, e) => t + (e.dir ? 0 : e.size), 0);
    label = `${count(n, "item")} selected${bytes ? `, ${size(bytes)}` : ""}`;
    const paths = chosen.map(e => join(S.view.path, e.name));
    copy = () => copyFiles(paths);
    paste = () => toClipboard("/api/copy/files", { place: S.view.id, paths }, n);
  } else if (type === "albums") {
    const chosen = S.albums.filter(a => S.selected.has(a.id));
    label = `${count(n, "album")} selected, ${count(chosen.reduce((t, a) => t + a.items.length, 0), "item")}`;
    copy = () => copyAlbums(chosen);
  } else {
    const chosen = (S.view.type === "album" ? S.albums.find(a => a.id === S.view.id).items : [...S.assets]).filter(a => S.selected.has(a.id));
    label = `${count(n, "item")} selected, ${size(chosen.reduce((t, a) => t + a.bytes, 0))}`;
    copy = () => copyPhotos(chosen);
    paste = () => toClipboard("/api/copy/photos", { photos: chosen.map(a => a.id), options: { edited: false, live_video: false, sidecars: false, jpeg: false, layout: "flat" } }, n);
  }
  S.paste = paste;
  bar.replaceChildren(h("span", {}, label), ...[all].filter(Boolean), h("button", { onclick: clearSelection }, "Clear"),
    ...(paste ? [h("button", { onclick: paste, title: "Then paste in File Explorer or an editor (Ctrl+C)" }, "Copy to clipboard")] : []),
    h("button.primary", { onclick: () => { copy(); sheet.fromSelection = true; } }, "Copy to PC"));
}
function clearSelection() {
  S.selected.clear();
  if (S.view.type === "files") renderFiles(); else paintSelection();
}

// ---- viewer -----------------------------------------------------------------
// The photo grows out of its tile and returns to it. Every movement starts from where the photo
// is on screen at that moment, so closing while it is still opening simply turns it around.

const V = { n: 0, info: remembered("info", false), live: false, scale: 1, x: 0, y: 0, rect: null, closing: false };
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const SPRING = getComputedStyle(document.documentElement).getPropertyValue("--spring");
const tileOf = n => $(`.tile [data-n="${n}"]`)?.closest(".tile");

function view(n, from = null) {
  if (V.closing) return;
  clearTimeout(searchTimer); // a search still waiting would change the list under the photo
  V.stepped = performance.now();
  V.tries = 0;
  $("#viewer").classList.remove("moving"); // stepping on while the first photo is still opening
  V.n = n;
  V.live = false;
  const dialog = $("#viewer"), opening = !dialog.open;
  if (opening) { dialog.showModal(); V.opened = performance.now(); }
  renderViewer();
  if (opening && from) fly(from, false);
}

/** Moves the photo between its tile and its place in the viewer. */
function fly(tile, back) {
  const frame = $(".frame"), shade = $(".shade"), dialog = $("#viewer"), r = V.rect;
  if (calm.matches || !frame || !tile) {
    const fade = dialog.animate({ opacity: back ? [1, 0] : [0, 1] }, { duration: 160, easing: "ease-out" });
    return fade.finished;
  }
  const t = tile.getBoundingClientRect(), k = Math.max(t.width / r.w, t.height / r.h);
  const ix = (r.w - t.width / k) / 2, iy = (r.h - t.height / k) / 2; // the part a square tile doesn't show
  const small = { transform: `translate(${t.left - r.x - ix * k}px, ${t.top - r.y - iy * k}px) scale(${k})`, clipPath: `inset(${iy}px ${ix}px)` };
  const large = { transform: `translate(${V.x}px, ${V.y}px) scale(${V.scale})`, clipPath: "inset(0px 0px)" };
  const now = getComputedStyle(frame), seen = { transform: now.transform, clipPath: now.clipPath === "none" ? "inset(0px 0px)" : now.clipPath };
  const dim = getComputedStyle(shade).opacity, moving = frame.getAnimations().length > 0;
  for (const el of [frame, shade]) el.getAnimations().forEach(x => x.cancel());
  dialog.classList.add("moving");
  tile.classList.add("away");
  const options = { duration: back ? 380 : 460, easing: SPRING, fill: "both" };
  const motion = frame.animate(back ? [moving ? seen : large, small] : [small, large], options);
  shade.animate({ opacity: back ? [dim, 0] : [0, 1] }, { ...options, duration: options.duration * .8 });
  const late = new Promise(done => setTimeout(done, options.duration + 250)); // a covered window may not draw frames
  return Promise.race([motion.finished, late]).catch(() => {}).then(() => {
    tile.classList.remove("away");
    if (!back && !V.closing && frame.isConnected) land();
  });
}

/** Ends the opening movement now, wherever it has got to. */
function land() {
  if (!$("#viewer").classList.contains("moving")) return;
  for (const el of [$(".frame"), $(".shade")]) el.getAnimations().forEach(x => x.cancel());
  $("#viewer").classList.remove("moving");
  settle();
  place();
}

async function closeViewer() {
  if (V.closing || !$("#viewer").open) return;
  V.closing = true;
  $("#viewer video")?.pause();
  if (grid) reveal(V.n);
  await fly(grid && tileOf(V.n), true);
  $("#viewer").close();
}

/** Where a w × h picture sits when it fills the stage. */
function fit(w, h) {
  const stage = $(".stage"), W = stage.clientWidth, H = stage.clientHeight, top = V.full ? 0 : 76, bottom = V.full ? 0 : S.items[V.n]?.flags & VIDEO ? 146 : 80;
  const k = Math.min(W / w, (H - top - bottom) / h);
  return { w: w * k, h: h * k, x: (W - w * k) / 2, y: top + (H - top - bottom - h * k) / 2 };
}

function settle() {
  const frame = $(".frame"), a = S.items[V.n];
  if (!frame || !a) return;
  const picture = $("img.full.ready", frame) || $("img", frame), known = picture?.naturalWidth && picture.classList.contains("full");
  const film = $("video", frame);
  const [w, h] = film?.videoWidth ? [film.videoWidth, film.videoHeight] : known ? [picture.naturalWidth, picture.naturalHeight] : a.w && a.h ? [a.w, a.h] : [4, 3];
  V.rect = fit(w, h);
  Object.assign(frame.style, { left: `${V.rect.x}px`, top: `${V.rect.y}px`, width: `${V.rect.w}px`, height: `${V.rect.h}px` });
}

const place = () => { const f = $(".frame"); if (f) f.style.transform = V.scale === 1 ? "" : `translate(${V.x}px, ${V.y}px) scale(${V.scale})`; };

/** Zoom to `scale`, keeping the point under the pointer still. */
function zoomTo(scale, clientX, clientY, smooth) {
  if (V.closing) return;
  land();
  const r = V.rect, frame = $(".frame"), box = $(".stage").getBoundingClientRect();
  scale = Math.max(1, Math.min(8, scale));
  const px = clientX - box.left - r.x, py = clientY - box.top - r.y;
  const before = getComputedStyle(frame).transform;
  V.x = px - (px - V.x) * scale / V.scale;
  V.y = py - (py - V.y) * scale / V.scale;
  V.scale = scale;
  keepInside();
  place();
  frame.getAnimations().forEach(x => x.cancel());
  if (smooth && !calm.matches) frame.animate([{ transform: before === "none" ? "matrix(1,0,0,1,0,0)" : before }, { transform: getComputedStyle(frame).transform === "none" ? "matrix(1,0,0,1,0,0)" : getComputedStyle(frame).transform }], { duration: 380, easing: SPRING });
  $(".stage").style.cursor = scale > 1 ? "grab" : "";
}
function keepInside() {
  const { w, h, x, y } = V.rect, { clientWidth: W, clientHeight: H } = $(".stage");
  const hold = (offset, start, length, room) => {
    const full = length * V.scale;
    return full <= room ? (room - full) / 2 - start : Math.min(-start, Math.max(room - full - start, offset));
  };
  if (V.scale === 1) { V.x = V.y = 0; return; }
  V.x = hold(V.x, x, w, W);
  V.y = hold(V.y, y, h, H);
}

/** Stop loading what the viewer is about to let go of. */
function release() {
  for (const el of document.querySelectorAll("#viewer video, #viewer img")) {
    el.onload = el.onerror = null;
    el.removeAttribute("src");
    if (el.tagName === "VIDEO") el.load();
  }
}

/** "Today" over "9:27 pm", as Photos titles what it shows. */
function photoTitle(a) {
  const now = new Date(), days = Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - Math.floor(a.at / 864e5) * 864e5) / 864e5);
  const at = new Date(a.at), form = o => at.toLocaleDateString(undefined, { timeZone: "UTC", ...o });
  const date = days === 0 ? "Today" : days === 1 ? "Yesterday" : days > 1 && days < 7 ? form({ weekday: "long" })
    : form({ day: "numeric", month: "long", ...(at.getUTCFullYear() === now.getFullYear() ? {} : { year: "numeric" }) });
  return h("p", { title: a.name }, h("b", {}, date), at.toLocaleTimeString(undefined, { timeZone: "UTC", hour: "numeric", minute: "2-digit" }));
}

const STRIP = 13; // neighbours shown on each side
function filmstrip(moved) {
  const from = Math.max(0, V.n - STRIP), to = Math.min(S.items.length, V.n + STRIP + 1);
  const strip = h("div.strip", {}, S.items.slice(from, to).map((a, k) => h(`button${from + k === V.n ? ".here" : ""}`, {
    tabIndex: -1, "aria-label": `Show ${a.name}`, onclick: e => { if (e.detail < 2) view(from + k); } },
    h("img", { src: `/api/thumb/${a.id}`, alt: "", draggable: false, decoding: "async", onerror() { this.remove(); } }))));
  strip.style.setProperty("--before", V.n - from);
  if (moved && !calm.matches) strip.animate([{ translate: `${Math.sign(moved) * Math.min(Math.abs(moved), 8) * 32}px 0` }, { translate: "0 0" }], { duration: 380, easing: SPRING });
  return h("div.film", {}, strip);
}

/** Fills the screen with the viewer. The window has to help: it is larger than the page it shows. */
async function fullScreen(on = !V.full) {
  if (on === Boolean(V.full)) return;
  V.full = on;
  $("#viewer").classList.toggle("full", on);
  if (window.pywebview?.api?.full_screen) window.pywebview.api.full_screen(on);
  else if (on) await $("#room").requestFullscreen().catch(() => {});
  else if (document.fullscreenElement) await document.exitFullscreen().catch(() => {});
  Object.assign(V, { scale: 1, x: 0, y: 0 });
  settle();
  place();
}
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement && V.full && !window.pywebview?.api?.full_screen) fullScreen(false); });

/** Whether the iPhone can't be reached right now, rather than the picture being at fault. */
const unreachable = async url => S.live.status !== "ready" || await fetch(url, { headers: { range: "bytes=0-0" } }).then(r => r.status === 503, () => true);

/** Play, scrub, mute and full screen, in one floating bar. */
function player(video, stage) {
  const bar = h("div.player", { role: "group", "aria-label": "Video controls" });
  const button = (name, label, symbol, act) => h("button.icon", { name, "aria-label": label, title: label, onclick: act }, icon(symbol));
  const toggle = () => video.paused ? video.play().catch(() => {}) : video.pause();
  const play = button("play", "Pause", "pause", toggle), mute = button("mute", "Mute", "sound", () => { video.muted = !video.muted; remember("muted", video.muted); });
  const line = h("input", { type: "range", min: 0, max: 1000, value: 0, step: 1, "aria-label": "Position" }), gone = h("time", {}, "0:00"), left = h("time", {}, "");
  let resume = false, scrubbing = false, wanted = null, timer;
  const show = () => {
    const length = video.duration || 0, at = scrubbing ? line.value / 1000 * length : video.currentTime;
    if (!scrubbing) line.value = length ? at / length * 1000 : 0;
    line.style.setProperty("--played", `${line.value / 10}%`);
    gone.textContent = clock(Math.floor(at));
    left.textContent = length ? `-${clock(Math.max(0, Math.ceil(length - at)))}` : "";
    line.setAttribute("aria-valuetext", `${gone.textContent} of ${clock(length)}`);
  };
  const follow = () => { if (!video.isConnected) return; show(); if (!video.paused) requestAnimationFrame(follow); };
  const seek = () => { // one jump at a time: the newest position replaces any that is still waiting
    if (wanted === null || video.seeking || !video.duration) return;
    video.currentTime = wanted;
    wanted = null;
  };
  const finish = () => {
    for (const end of ["pointerup", "pointercancel", "blur"]) removeEventListener(end, finish);
    scrubbing = false;
    seek();
    show();
    line.blur(); // the arrow keys belong to the photos again
    if (resume) video.play().catch(() => {});
  };
  line.onpointerdown = e => {
    if (e.button || scrubbing) return;
    scrubbing = true;
    resume = !video.paused;
    video.pause();
    for (const end of ["pointerup", "pointercancel", "blur"]) addEventListener(end, finish);
  };
  line.onkeydown = e => {
    const d = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5 }[e.key];
    if (d) { e.preventDefault(); wanted = Math.max(0, Math.min(video.duration || 0, video.currentTime + d)); seek(); }
  };
  line.oninput = () => { wanted = line.value / 1000 * (video.duration || 0); seek(); show(); };
  video.onseeked = () => { seek(); show(); };
  const state = () => {
    play.replaceChildren(icon(video.paused ? "play" : "pause"));
    play.ariaLabel = play.title = video.paused ? "Play" : "Pause";
    mute.replaceChildren(icon(video.muted || !video.volume ? "muted" : "sound"));
    mute.ariaLabel = mute.title = video.muted ? "Unmute" : "Mute";
    wake();
  };
  // Like on the iPhone, the controls leave while a video plays and return when the pointer moves.
  const wake = () => {
    stage.classList.remove("quiet");
    clearTimeout(timer);
    timer = setTimeout(() => { if (video.isConnected && !video.paused && !bar.matches(":hover, :focus-within:has(:focus-visible)")) stage.classList.add("quiet"); }, 2600);
  };
  video.onplay = () => { state(); follow(); };
  video.onpause = video.onvolumechange = state;
  video.onloadedmetadata = video.ontimeupdate = show;
  video.onwaiting = () => stage.classList.add("busy");
  video.onplaying = video.oncanplay = () => stage.classList.remove("busy");
  stage.addEventListener("pointermove", wake);
  stage.addEventListener("pointerleave", () => { if (!video.paused) stage.classList.add("quiet"); });
  const settled = () => performance.now() - Math.max(V.opened, V.stepped) > 500; // not the rest of the double click that led here
  video.onclick = () => settled() && toggle();
  video.ondblclick = () => settled() && fullScreen();
  video.muted = remembered("muted", false);
  Object.assign(V.keys, { " ": toggle, k: toggle, m: () => mute.click(), f: () => fullScreen() });
  bar.append(play, gone, line, left, mute, button("full", "Full screen", "full", () => fullScreen()));
  show();
  return bar;
}

function renderViewer() {
  if (!V.closing) $("#viewer").classList.remove("moving");
  const held = document.activeElement?.closest?.("#viewer button"), focused = held?.name, ring = held?.matches(":focus-visible");
  const a = S.items[V.n], isVideo = (a.flags & VIDEO) !== 0, playing = isVideo || V.live, moved = V.n - (V.shown ?? V.n);
  Object.assign(V, { scale: 1, x: 0, y: 0, shown: V.n, keys: { f: () => fullScreen() } });
  const chosen = S.selected.has(a.id);
  const step = d => h(`button.icon.step.${d < 0 ? "prev" : "next"}`, {
    name: d < 0 ? "prev" : "next", "aria-label": d < 0 ? "Previous" : "Next", hidden: !S.items[V.n + d], onclick: () => view(V.n + d) }, icon(d < 0 ? "left" : "right"));
  const frame = h("div.frame"), controls = h("footer", {}), stage = h("div.stage", {}, frame, h("div.chrome", {},
    h("header", {},
      h("div", {}, h("button.icon", { name: "close", "aria-label": "Close", title: "Close", onclick: closeViewer }, icon("left")),
        (a.flags & LIVE) !== 0 && h("button.live", { name: "live", "aria-pressed": String(V.live), title: V.live ? "Show the photo" : "Play Live Photo", onclick: () => { V.live = !V.live; renderViewer(); } }, icon("live"), "LIVE")),
      photoTitle(a),
      h("div", {}, h("button", { onclick: () => copyPhotos([a]) }, "Copy to PC"),
        h("div.capsule", {},
          h("button.icon", { name: "details", "aria-label": "Details", title: "Details", "aria-pressed": String(V.info),
            onclick() { // in place, so a video plays on and a zoomed photo stays as it is
              V.info = !V.info;
              remember("info", V.info);
              this.setAttribute("aria-pressed", V.info);
              V.info ? $("#room").append(infoPanel(a)) : $(".info")?.remove();
              settle();
              if (V.scale > 1) keepInside();
              place();
            } }, icon("info")),
          h("button.icon", { name: "select", "aria-label": chosen ? "Deselect" : "Select", title: chosen ? "Deselect" : "Select", "aria-pressed": String(chosen),
            onclick() {
              const on = !S.selected.has(a.id);
              on ? S.selected.add(a.id) : S.selected.delete(a.id);
              paintSelection();
              this.setAttribute("aria-pressed", on);
              this.ariaLabel = this.title = on ? "Deselect" : "Select";
              this.replaceChildren(icon(on ? "chosen" : "choose"));
            } }, icon(chosen ? "chosen" : "choose"))))),
    step(-1), step(1), controls));

  release();
  $("#room").replaceChildren(h("div.shade"), stage, ...(V.info ? [infoPanel(a)] : []));
  if (focused) $(`#viewer button[name=${focused}]`)?.focus({ focusVisible: ring });
  const note = text => { stage.classList.remove("busy"); stage.append(h("p.message", {}, text)); };
  const thumb = h("img", { src: `/api/thumb/${a.id}`, alt: "", draggable: false, onerror() { this.remove(); } });
  const slow = setTimeout(() => stage.classList.add("busy"), 400); // a spinner only if it takes a while
  const loaded = () => { clearTimeout(slow); stage.classList.remove("busy"); };
  frame.append(thumb);
  const cloud = (a.flags & CLOUD) !== 0 && `The full ${isVideo ? "video" : "photo"} is only in iCloud. Open it on your iPhone to download it.`;
  const failed = async (el, url, text) => {
    if (!el.isConnected) return;
    if (!cloud && await unreachable(url) && el.isConnected) {
      loaded();
      note("Reconnecting to your iPhone…");
      V.retry = true; // shown again as soon as it answers
      if (S.live.status === "ready" && V.tries++ < 5) setTimeout(() => { if (V.retry && stage.isConnected && S.live.status === "ready") { V.retry = false; renderViewer(); } }, 1500);
      return;
    }
    if (!el.isConnected) return;
    loaded();
    el.remove();
    controls.querySelector(".player")?.remove();
    note(cloud || text);
  };
  if (playing) {
    const video = h("video", { src: `/api/video/${a.id}`, autoplay: true, loop: !isVideo, playsInline: true });
    if (isVideo) controls.append(player(video, stage));
    video.addEventListener("loadeddata", () => { loaded(); thumb.remove(); });
    video.addEventListener("loadedmetadata", () => { if (!$("#viewer").classList.contains("moving")) settle(); });
    if (!isVideo) video.muted = remembered("muted", false);
    video.onerror = () => failed(video, `/api/video/${a.id}`, "This video can’t be played here. Copy it to your PC and open it in your usual player.");
    frame.append(video);
  } else {
    const full = h("img.full", { src: `/api/preview/${a.id}`, alt: a.caption || a.name, draggable: false, decoding: "async" });
    full.onload = () => {
      loaded();
      full.classList.add("ready");
      if (V.scale === 1 && !$("#viewer").classList.contains("moving")) settle();
      thumb.remove();
      const next = S.items[V.n + 1];
      if (next && !(next.flags & VIDEO) && full.isConnected) new Image().src = `/api/preview/${next.id}`;
    };
    full.onerror = () => failed(full, `/api/preview/${a.id}`, "This photo can’t be shown here, but it can still be copied.");
    frame.append(full);
    pannable(stage);
  }
  controls.append(filmstrip(moved));
  settle();
}

function pannable(stage) {
  let drag = null, dragged = false;
  let click; // one click hides or shows the controls, two zoom
  stage.onclick = e => {
    clearTimeout(click);
    if (dragged) { dragged = false; return; }
    if (e.detail === 1 && !e.target.closest("button, .film") && performance.now() - V.opened > 600) click = setTimeout(() => stage.classList.toggle("quiet"), 260);
  };
  stage.ondblclick = e => { clearTimeout(click); if (performance.now() - Math.max(V.opened, V.stepped) > 600 && !e.target.closest("button")) zoomTo(V.scale > 1 ? 1 : 2.5, e.clientX, e.clientY, true); };
  stage.onwheel = e => {
    e.preventDefault();
    if (e.ctrlKey || Math.abs(e.deltaY) > Math.abs(e.deltaX)) zoomTo(V.scale * Math.exp(-e.deltaY / (e.ctrlKey ? 120 : 420)), e.clientX, e.clientY, false);
    else if (V.scale > 1) { V.x -= e.deltaX; keepInside(); place(); }
  };
  stage.onpointerdown = e => {
    if (V.scale === 1 || e.button || e.target.closest("button")) return;
    stage.setPointerCapture(e.pointerId);
    $(".frame").getAnimations().forEach(x => x.cancel());
    drag = { x: e.clientX - V.x, y: e.clientY - V.y, from: [e.clientX, e.clientY] };
    dragged = false;
    stage.style.cursor = "grabbing";
  };
  stage.onpointermove = e => { if (drag) { if (Math.hypot(e.clientX - drag.from[0], e.clientY - drag.from[1]) > 4) dragged = true; V.x = e.clientX - drag.x; V.y = e.clientY - drag.y; keepInside(); place(); } };
  stage.onpointerup = stage.onpointercancel = () => { if (drag) { drag = null; stage.style.cursor = "grab"; } };
}

$("#viewer").addEventListener("cancel", e => { e.preventDefault(); V.full ? fullScreen(false) : closeViewer(); }); // Escape
$("#viewer").addEventListener("close", () => {
  release();
  $("#viewer").classList.remove("moving");
  $("#room").replaceChildren();
  V.closing = V.retry = false;
  V.shown = undefined;
  fullScreen(false);
  if ($("#search").value !== S.query) $("#search").dispatchEvent(new Event("input"));
  if (grid) { reveal(V.n); $(`[data-n="${V.n}"]`)?.focus({ preventScroll: true, focusVisible: false }); }
  if (S.live.status === "ready" && S.live.version !== S.version) update(S.live); // a copy finished meanwhile
});

function infoPanel(a) {
  const panel = h("aside.info", { "aria-label": "Details" }, h("h2", {}, a.name), h("p", {}, "Loading…"));
  const load = async () => {
    const d = await api(`/api/details/${a.id}`);
    const section = (title, ...rows) => rows.some(Boolean) ? [h("h3", {}, title), h("div.group", {}, rows.filter(Boolean))] : [];
    const c = d.camera;
    panel.replaceChildren(
      h("h2", {}, d.name), h("p", {}, timeFormat.format(new Date(d.when + "Z"))),
      ...section("Caption", d.caption && h("p", {}, d.caption), d.title && h("p", {}, d.title)),
      ...section("Camera", c.camera && h("p", {}, c.camera), c.lens && h("p", {}, c.lens),
        [c.focal, c.aperture, c.exposure, c.iso].some(Boolean) && h("p", {}, [c.focal, c.aperture, c.exposure, c.iso].filter(Boolean).join(", "))),
      ...section("Size", a.w && h("p", {}, `${a.w} × ${a.h}${a.flags & VIDEO ? "" : `, ${(a.w * a.h / 1e6).toFixed(1)} MP`}`)),
      ...section("Location", d.latitude !== null && h("p", {}, `${d.latitude.toFixed(5)}, ${d.longitude.toFixed(5)}`)),
      ...section("Albums", ...d.albums.map(x => h("p", {}, x))),
      ...section("Keywords", d.keywords.length > 0 && h("p", {}, d.keywords.join(", "))),
      ...section("Files on the iPhone", ...d.files.map(f =>
        h("div.file", {}, h("span", {}, f.edited ? `${a.flags & EDITED ? "Edited" : "As shown on iPhone"} (${f.name.split(".").pop()})` : f.name), h("span", {}, size(f.size))))));
  };
  load().catch(e => panel.replaceChildren(h("h2", {}, a.name), h("p", {}, e.message)));
  return panel;
}

function reveal(n) {
  const row = grid.rows.find(r => !r.label && n >= r.from && n < r.to), box = $("#scroll");
  if (!row) return;
  const y = row.y + grid.el.offsetTop, covered = $(".bar").offsetHeight;
  if (y < box.scrollTop + covered) box.scrollTop = y - covered - 8;
  else if (y + row.height > box.scrollTop + box.clientHeight - 80) box.scrollTop = y + row.height - box.clientHeight + 80;
  paint();
}

// ---- copying to the PC ------------------------------------------------------

let sheet = null;

const TOKENS = [["Original name", "{name}"], ["Date", "{date}"], ["Time", "{time}"], ["Year", "{year}"], ["Month", "{month}"], ["Day", "{day}"], ["Album", "{album}"]];
$("#tokens").replaceChildren(...TOKENS.map(([label, token]) => h("button", { type: "button", onclick: () => {
  const field = $("#pattern");
  field.setRangeText(token, field.selectionStart, field.selectionEnd, "end");
  field.focus();
  showExample();
} }, label)));
const chosenNames = () => $("#names").value || $("#pattern").value.trim() || "{name}";
let exampleTimer, exampleTurn = 0;
function showExample() {
  clearTimeout(exampleTimer);
  const turn = ++exampleTurn, { sample } = sheet;
  if (!sample) { $("#example").textContent = ""; return; }
  exampleTimer = setTimeout(async () => {
    let text = "";
    try { text = `For example ${(await api(`/api/name?${new URLSearchParams({ photo: sample.photo, album: sample.album || "", names: chosenNames() })}`)).name}`; } catch { /* only an example */ }
    if (turn === exampleTurn) $("#example").textContent = text;
  }, 60);
}
$("#names").onchange = () => {
  $("#own").hidden = !!$("#names").value;
  if (!$("#names").value) { if (!$("#pattern").value) $("#pattern").value = "{date} {name}"; $("#pattern").focus(); }
  showExample();
};
$("#pattern").oninput = showExample;

function openSheet(title, bytes, isPhotos, albumLabel, start, sample = null) {
  sheet = { bytes, isPhotos, start, sample, going: false, fromSelection: false, autoMonth: false };
  $("#copy-title").textContent = title;
  $("#layout").hidden = $("#extras").hidden = $("#naming").hidden = !isPhotos;
  $("#layout-album").textContent = albumLabel || "By album";
  const saved = { edited: true, live_video: true, sidecars: true, jpeg: false, layout: "album", names: "{name}", ...remembered("options", {}) };
  $("#names").value = saved.names;
  if ($("#names").selectedIndex < 0) $("#names").value = ""; // the user's own pattern
  $("#pattern").value = $("#names").value ? "" : saved.names;
  $("#own").hidden = !!$("#names").value;
  if (isPhotos) showExample();
  for (const name of ["edited", "live_video", "sidecars", "jpeg"]) $(`[name=${name}]`).checked = saved[name];
  sheet.autoMonth = !albumLabel && saved.layout === "album";
  $("#layout-album").title = albumLabel || "";
  const album = $("[name=layout][value=album]");
  album.parentElement.hidden = isPhotos && !albumLabel;
  $(`[name=layout][value=${!albumLabel && saved.layout === "album" ? "month" : saved.layout}]`).checked = true;
  $("#dest").value = remembered(isPhotos ? "dest" : "dest-files", null) || S.live.default_dest.replace(/\\iPhone$/, isPhotos ? "\\iPhone" : "\\iPhone files");
  $("#copy").showModal();
  $("#go").focus();
  checkSpace();
}

let spaceTimer, spaceTurn = 0;
function checkSpace() {
  clearTimeout(spaceTimer);
  const turn = ++spaceTurn;
  spaceTimer = setTimeout(async () => {
    const el = $("#space");
    let text, bad = false, blocked = false;
    try {
      const { free, drive } = await api(`/api/space?path=${encodeURIComponent($("#dest").value)}`);
      bad = sheet.bytes > free;
      text = bad ? `Needs about ${size(sheet.bytes)}, but ${drive} has only ${size(free)} free. That works only if most of it was copied here before.`
        : sheet.bytes ? `About ${size(sheet.bytes)}. ${drive} has ${size(free)} free.` : `${drive} has ${size(free)} free.`;
    } catch (e) { text = e.message; bad = blocked = true; }
    if (turn !== spaceTurn) return;
    el.textContent = text;
    el.classList.toggle("bad", bad);
    $("#go").disabled = blocked;
  }, 120);
}
$("#dest").oninput = checkSpace;
$("#cancel").onclick = () => $("#copy").close();
$("#browse").onclick = () => attempt(async () => {
  $("#browse").disabled = true;
  try {
    const { folder: chosen } = await post("/api/pick", { start: $("#dest").value });
    if (chosen) { $("#dest").value = chosen; checkSpace(); }
  } finally { $("#browse").disabled = false; }
});
$("#copy form").onsubmit = e => {
  e.preventDefault();
  const job = sheet;
  if (job.going) return;
  job.going = true;
  const dest = $("#dest").value.trim(), options = { layout: $("[name=layout]:checked").value, names: chosenNames() };
  for (const name of ["edited", "live_video", "sidecars", "jpeg"]) options[name] = $(`[name=${name}]`).checked;
  remember(job.isPhotos ? "dest" : "dest-files", dest);
  // "By month" was only chosen for the user because there is no album here; keep their real preference.
  if (job.isPhotos) remember("options", job.autoMonth && options.layout === "month" ? { ...options, layout: "album" } : options);
  attempt(async () => {
    try { await job.start(dest, options); } catch (error) { job.going = false; throw error; }
    $("#copy").close();
    if (job.fromSelection) selecting(false);
    if ($("#viewer").open) toast("Copying started");
  });
};

/** Copies the originals and offers them for pasting anywhere in Windows. */
const toClipboard = (path, body, n) => attempt(async () => {
  await post(path, { ...body, title: count(n, "item"), clipboard: true });
  clearSelection();
});

function copyPhotos(items) {
  const album = S.view.type === "album" && S.albums.find(a => a.id === S.view.id);
  const whole = album && items.length === album.items.length;
  const title = items.length === 1 ? items[0].name : whole ? album.title : count(items.length, "item") + (album ? ` from ${album.title}` : "");
  openSheet(`Copy ${title}`, weight(items), true, album && "Album folder",
    (dest, options) => post("/api/copy/photos", { title, dest, options, photos: items.map(a => a.id), from_album: album ? album.id : null }),
    items.length > 0 && { photo: items[0].id, album: album?.id });
}
const weight = items => items.reduce((n, a) => n + (a.flags & CLOUD ? 0 : a.bytes), 0);

function copyAlbums(albums) {
  const title = albums.length === 1 ? albums[0].title : count(albums.length, "album");
  openSheet(`Copy ${title}`, weight(albums.flatMap(x => x.items)), true, "By album",
    (dest, options) => post("/api/copy/photos", { title, dest, options, albums: albums.map(a => a.id) }),
    albums.filter(a => a.items.length).slice(0, 1).map(a => ({ photo: a.items[0].id, album: a.id }))[0]);
}
function copyFiles(paths) {
  const title = paths.length === 1 ? paths[0].split("/").pop() : count(paths.length, "item");
  openSheet(`Copy ${title}`, folder.entries.filter(e => !e.dir && paths.includes(join(S.view.path, e.name))).reduce((n, e) => n + e.size, 0), false, null,
    dest => post("/api/copy/files", { title, dest, place: S.view.id, paths }));
}

// ---- files ------------------------------------------------------------------

let folder = { entries: [] };
const join = (a, b) => a ? `${a}/${b}` : b;

function placeName() {
  return S.view.id === "media" ? "Media folders" : S.apps?.find(a => a.id === S.view.id)?.name || "Files";
}

const day = at => new Date(at * 1000).toLocaleDateString(undefined, { day: "2-digit", month: "2-digit", year: "2-digit" });
const redraw = nodes => { const el = $("#content"); el.firstElementChild?.matches(".places") ? patchChildren(el, nodes) : el.replaceChildren(...nodes); };
const folderArt = id => h("i.folder", {}, id && h("img", { src: `/api/app-icon/${encodeURIComponent(id)}`, alt: "", loading: "lazy", decoding: "async", onerror() { this.remove(); } }));

/** The same folders as under On My iPhone in the iPhone's Files app. */
function renderApps() {
  heading(own("On My iPhone"), "Open a folder to copy files to this PC or to send files to your iPhone");
  actions();
  renderSelection();
  const place = (a, note) => h("div.place", {}, h("button", { title: a.name, onclick: () => go({ type: "files", id: a.id, path: "" }) },
    folderArt(a.id === "media" ? null : a.id), h("b", {}, a.name), h("small", {}, note)));
  const full = (S.apps || []).filter(a => a.in_files && a.items), rest = (S.apps || []).filter(a => !full.includes(a));
  redraw([
    h("div.places", {}, full.map(a => place(a, count(a.items, "item"))), place({ id: "media", name: "Media folders" }, "Photos and videos")),
    h("div.usage", {}, h("strong", {}, S.apps ? "Missing a file you see on your iPhone?" : "Looking for your folders…"),
      h("p", {}, "Apple lets computers open the folders of apps, but not files that lie directly in On My iPhone, the Downloads folder or iCloud Drive. To copy one of those, open Files on the iPhone, hold the file, tap Move and choose one of these folders, such as VLC. It then appears here.")),
    ...(rest.length ? [h("h2.more", {}, "Other apps you can send files to"), h("div.places", {}, rest.map(a => place(a, a.items ? count(a.items, "item") : "Empty")))] : []),
  ]);
}

async function openStorage() {
  const here = S.view;
  heading("iPhone storage", "Asking your iPhone how much each app uses. This takes a few seconds.");
  actions(refreshButton());
  renderSelection();
  $("#content").replaceChildren();
  let u;
  try { u = await api("/api/usage"); } catch (e) {
    if (S.view === here) { heading("iPhone storage", ""); $("#content").replaceChildren(empty("The storage details can’t be read", e.message)); }
    return;
  }
  if (S.view !== here) return;
  const used = u.total - u.free, sum = key => u.apps.reduce((n, a) => n + a[key], 0);
  const parts = [["photos", "Photos and videos", u.photos], ["apps", "Apps", sum("app")], ["data", "App data", sum("data")]];
  parts.push(["other", "iOS and other", Math.max(0, used - parts.reduce((n, p) => n + p[2], 0))]);
  const shares = new Set(S.apps?.map(a => a.id)), list = u.apps.filter(a => a.app + a.data >= 1e6).sort((a, b) => b.app + b.data - a.app - a.data);
  heading("iPhone storage", `${size(used)} of ${size(u.total)} used, ${size(u.free)} free`);
  $("#content").replaceChildren(
    h("div.usage", {},
      h("div.stack", { "aria-hidden": "true" }, parts.map(([id, , bytes]) => h(`i.${id}`, { style: `flex-basis:${bytes / u.total * 100}%` }))),
      h("ul", {}, parts.map(([id, label, bytes]) => h("li", {}, h(`i.${id}`), label, h("small", {}, size(bytes)))))),
    h("div.files.sizes", {},
      h("div.row.head", {}, h("span"), h("small", {}, "App"), h("small.size", {}, "App"), h("small.size", {}, "Data"), h("small.size", {}, "Total")),
      list.map(a => h("div.row", {},
        h("img", { src: `/api/app-icon/${encodeURIComponent(a.id)}`, alt: "", loading: "lazy", decoding: "async", onerror() { this.replaceWith(icon("app")); } }),
        shares.has(a.id) ? h("button", { title: "Open its files", onclick: () => go({ type: "files", id: a.id, path: "" }) }, a.name) : h("span", {}, a.name),
        h("small.size", {}, size(a.app)), h("small.size", {}, size(a.data)), h("small.size.total", {}, size(a.app + a.data))))));
}

async function openFolder() {
  const { id, path } = S.view, here = S.view;
  const crumbs = path.split("/").filter(Boolean);
  const sub = h("span.crumbs", {}, h("button", { onclick: () => go({ ...here, path: "" }) }, "Top level"),
    ...crumbs.flatMap((c, n) => ["  ›  ", n === crumbs.length - 1 ? c : h("button", { onclick: () => go({ ...here, path: crumbs.slice(0, n + 1).join("/") }) }, c)]));
  heading(placeName(), crumbs.length ? sub : id === "media" ? "Read only, so nothing in your photo library can be changed by accident" : "Drop files here to send them to your iPhone");
  const folderActions = () => actions(selectButton(),
    h("button.icon", { "aria-label": S.icons ? "Show as list" : "Show as icons", title: S.icons ? "Show as list" : "Show as icons",
      onclick: () => { S.icons = !S.icons; remember("file-icons", S.icons); folderActions(); renderFiles(); } }, icon(S.icons ? "list" : "icons")),
    id !== "media" && h("button.primary", { onclick: () => $("#pick").click() }, "Send files to iPhone"));
  folderActions();
  folder = { entries: [] };
  S.selected.clear();
  S.anchor = null;
  renderSelection();
  $("#content").replaceChildren();
  try {
    const entries = await api(`/api/files?place=${encodeURIComponent(id)}&path=${encodeURIComponent(path)}`);
    if (S.view !== here) return;
    folder = { entries };
    renderFiles();
  } catch (e) {
    if (S.view !== here) return;
    folder = { entries: [], failed: true };
    $("#content").replaceChildren(empty("This folder can’t be opened", e.message));
  }
}

/** Shows what is selected among the icons of a folder, however many there are. */
function markEntries() {
  folder.entries.forEach((e, n) => {
    const el = $(".entries").children[n], on = S.selected.has(e.name);
    if (el.classList.contains("on") === on) return;
    el.classList.toggle("on", on);
    $(".pick", el).setAttribute("aria-pressed", on);
  });
  $("#content").classList.toggle("selecting", S.selecting || S.selected.size > 0);
  renderSelection();
}

function renderFiles() {
  const list = folder.entries, all = list.length > 0 && S.selected.size === list.length;
  if (!list.length) {
    $("#content").replaceChildren(S.view.id === "media" ? empty("This folder is empty") : empty("No files here yet", "Drop files anywhere in this window to send them to your iPhone."));
    renderSelection();
    return;
  }
  $("#content").classList.toggle("selecting", S.selecting || S.selected.size > 0);
  const choosing = (e, n, event, always) => {
    if (event.shiftKey && S.anchor !== null) for (let k = Math.min(S.anchor, n); k <= Math.max(S.anchor, n); k++) S.selected.add(list[k].name);
    else if (always || S.selecting || event.ctrlKey || S.selected.size) S.selected.has(e.name) ? S.selected.delete(e.name) : S.selected.add(e.name);
    else return false;
    S.anchor = n;
    if (S.icons && $(".entries")) markEntries(); else renderFiles();
    return true;
  };
  if (S.icons) {
    redraw([h("div.places.entries", {}, list.map((e, n) => h(`div.place${S.selected.has(e.name) ? ".on" : ""}`, {},
      h("button", { title: e.name, onclick: event => {
        if (event.detail > 1 || choosing(e, n, event)) return;
        e.dir ? go({ ...S.view, path: join(S.view.path, e.name) }) : choosing(e, n, event, true);
      } }, e.dir ? folderArt() : h("i.document", {}, h("span", {}, e.name.includes(".") ? e.name.split(".").pop().slice(0, 5) : "")),
        h("b", {}, e.name), h("small", {}, day(e.modified)), !e.dir && h("small", {}, size(e.size))),
      h("button.pick", { onclick: event => choosing(e, n, event, true), "aria-label": `Select ${e.name}`, "aria-pressed": String(S.selected.has(e.name)) }, icon("check")))))]);
    renderSelection();
    return;
  }
  const row = (e, n) => {
    const on = S.selected.has(e.name);
    const toggle = event => {
      if (event.detail > 1 && event.target.tagName !== "INPUT") return;
      if (event.shiftKey && S.anchor !== null) for (let k = Math.min(S.anchor, n); k <= Math.max(S.anchor, n); k++) S.selected.add(list[k].name);
      else on ? S.selected.delete(e.name) : S.selected.add(e.name);
      S.anchor = n;
      const tag = event.currentTarget.tagName;
      renderFiles();
      $(tag, $(".files").children[n + 1])?.focus();
    };
    return h(`div.row${e.dir ? ".dir" : ""}${on ? ".on" : ""}`, {},
      h("input", { type: "checkbox", checked: on, onclick: toggle, "aria-label": `Select ${e.name}` }), icon(e.dir ? "folder" : "file"),
      h("button", { title: e.name, onclick: event => {
        if (event.detail > 1) return;
        if (!e.dir) toggle(event);
        else if (!choosing(e, n, event)) go({ ...S.view, path: join(S.view.path, e.name) });
      } }, e.name),
      h("small.size", {}, e.dir ? "" : size(e.size)), h("small.date.born", {}, fileFormat.format(e.created * 1000)), h("small.date", {}, fileFormat.format(e.modified * 1000)));
  };
  $("#content").replaceChildren(h("div.files", {},
    h("div.row.head", {}, h("input", { type: "checkbox", checked: all, "aria-label": "Select all",
      onclick: () => { all ? S.selected.clear() : list.forEach(e => S.selected.add(e.name)); renderFiles(); } }), h("span"), h("small", {}, "Name"),
    h("small.size", {}, "Size"), h("small.date.born", {}, "Created"), h("small.date", {}, "Modified")),
    list.map(row)));
  renderSelection();
}

// Sending: one file at a time, in order, so a big video doesn't starve the rest.
const queue = [];
let sendingNow = false;

function send(files, view = S.view, app = placeName()) { // [{file, name}], where name may include folders
  if (!files.length) return;
  const batch = { id: crypto.randomUUID(), place: view.id, folder: view.path, app, files, done: 0, undated: 0, failures: [], sent: 0,
    total: files.reduce((n, f) => n + f.file.size, 0), state: "copying", started: performance.now() };
  S.sends.unshift(batch);
  S.activityHidden = false;
  queue.push(batch);
  renderActivity();
  if (!sendingNow) drain();
}

async function drain() {
  sendingNow = true;
  for (let batch; (batch = queue.shift());) {
    let base = 0;
    const created = await creationDates(batch.files.map(f => f.file));
    for (const [n, { file, name }] of batch.files.entries()) {
      if (batch.state !== "copying") break;
      try {
        const { dated } = await persistently(batch, () => sendOne(batch, file, name, created[n], loaded => { batch.sent = base + loaded; renderActivity(); }));
        batch.done++;
        if (!dated) batch.undated++;
      } catch (e) { if (batch.state === "copying") batch.failures.push({ name, reason: e.message }); if (e.gone) batch.state = "stopped"; }
      base += file.size;
      batch.sent = base;
    }
    if (batch.state === "copying") batch.state = "done";
    renderActivity();
    if (S.view.type === "files" && S.view.id === batch.place && !S.selected.size && S.live.status === "ready") openFolder();
  }
  sendingNow = false;
}

/** Sends again after a lost connection, once the iPhone is back. */
async function persistently(batch, work) {
  for (let tries = 1; ; tries++) {
    try { return await work(); } catch (e) {
      if (!e.lost || tries === 4 || batch.state !== "copying") throw e;
      const end = performance.now() + 600_000;
      batch.waiting = true;
      renderActivity();
      do await new Promise(done => setTimeout(done, 1000)); while (S.live.status !== "ready" && batch.state === "copying" && performance.now() < end);
      batch.waiting = false;
      if (S.live.status !== "ready") throw Object.assign(new Error("The iPhone was disconnected."), { gone: true });
    }
  }
}

// A page can read a file's modified date but not its creation date, so the window looks that up on the PC.
async function creationDates(files) {
  const bridge = window.chrome?.webview, out = [];
  if (!window.pywebview?.api?.created || !bridge?.postMessageWithAdditionalObjects) return out;
  try {
    for (let n = 0; n < files.length; n += 200) {
      const part = files.slice(n, n + 200);
      bridge.postMessageWithAdditionalObjects("FilesDropped", part);
      out.push(...await window.pywebview.api.created(part.map(f => f.name)));
    }
  } catch (e) { console.warn(e); }
  return out;
}

function sendOne(batch, file, name, created, progress) {
  return new Promise((resolve, reject) => {
    const x = batch.request = new XMLHttpRequest();
    x.open("PUT", `/api/files?place=${encodeURIComponent(batch.place)}`);
    x.setRequestHeader("x-name", encodeURIComponent(name));
    x.setRequestHeader("x-folder", encodeURIComponent(batch.folder));
    x.setRequestHeader("x-modified", file.lastModified / 1000);
    if (created) x.setRequestHeader("x-created", created);
    x.upload.onprogress = e => progress(e.loaded);
    x.onload = () => {
      if (x.status === 200) return resolve(JSON.parse(x.responseText));
      let reason = "Sending failed.";
      try { reason = JSON.parse(x.responseText).error; } catch { /* keep the general message */ }
      reject(Object.assign(new Error(reason), { lost: x.status === 503 }));
    };
    x.onerror = () => reject(new Error("The file couldn’t be read or PlugDrop was closed."));
    x.onabort = () => reject(new Error("Stopped"));
    x.send(file);
  });
}

$("#pick").onchange = e => { send([...e.target.files].map(file => ({ file, name: file.name }))); e.target.value = ""; };

async function droppedFiles(items) {
  const out = [];
  const walk = async (entry, prefix) => {
    if (entry.isFile) out.push({ file: await new Promise((ok, no) => entry.file(ok, no)), name: prefix + entry.name });
    else {
      const reader = entry.createReader();
      for (let part; (part = await new Promise((ok, no) => reader.readEntries(ok, no))).length;) for (const e of part) await walk(e, `${prefix}${entry.name}/`);
    }
  };
  for (const entry of [...items].map(i => i.webkitGetAsEntry()).filter(Boolean)) await walk(entry, ""); // entries are read before the first wait
  return out;
}
let dragDepth = 0;
const draggingFiles = e => e.dataTransfer?.types.includes("Files");
const canDrop = () => S.view.type === "files" && S.view.id !== "media" && !$("#app").hidden && !document.querySelector("dialog[open]");
addEventListener("dragenter", e => {
  if (!draggingFiles(e)) return;
  dragDepth++;
  $("#drop p").textContent = canDrop() ? `Send to ${placeName()}` : "Open a folder in On My iPhone first, then drop files there";
  $("#drop").hidden = false;
});
addEventListener("dragleave", e => { if (draggingFiles(e) && --dragDepth <= 0) { dragDepth = 0; $("#drop").hidden = true; } });
addEventListener("dragover", e => { if (draggingFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = canDrop() ? "copy" : "none"; } });
addEventListener("drop", e => {
  if (!draggingFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  $("#drop").hidden = true;
  const view = S.view, app = placeName();
  if (canDrop()) attempt(async () => send(await droppedFiles(e.dataTransfer.items), view, app));
});

// ---- transfers panel --------------------------------------------------------

function renderActivity() {
  const jobs = S.live.jobs, panel = $("#activity");
  panel.hidden = S.activityHidden || !(jobs.length + S.sends.length);
  if (panel.hidden) return;
  const busy = jobs.some(j => j.active) || S.sends.some(s => s.state === "copying");
  const open = new Set([...panel.querySelectorAll("details[open]")].map(d => d.dataset.id));
  const failures = (id, list, total) => total > 0 && h("details", { "data-id": id, open: open.has(id) }, h("summary", {}, `${count(total, "item")} not copied`),
    h("ul", {}, list.map(f => h("li", {}, `${f.name}: ${f.reason}`)), total > list.length && h("li", {}, `and ${number(total - list.length)} more`)));
  const card = (id, title, fraction, lines, button, problems) => h("div.job", {},
    h("div", {}, h("b", { title }, title), button),
    fraction !== null && h("div.meter", {}, h("i", { style: `transform:scaleX(${fraction})` })), ...lines.filter(Boolean), problems);

  patchChildren(panel, [
    h("header", {}, h("h2", {}, busy ? "Copying" : "Transfers"),
      h("button.icon", { "aria-label": busy ? "Hide transfers" : "Clear transfers", title: busy ? "Hide" : "Clear", onclick: () => {
        S.activityHidden = true;
        if (!busy) { S.sends = []; post("/api/jobs/clear"); }
        renderActivity();
      } }, icon("close"))),
    ...S.sends.map(s => {
      const going = s.state === "copying", speed = s.sent / Math.max(1, performance.now() - s.started) * 1000;
      return card(s.id, `To ${s.app}`, going ? s.sent / Math.max(1, s.total) : null, [
        going && s.waiting && h("p", {}, S.live.status === "no_phone" ? "Waiting for your iPhone. Plug it back in and sending goes on by itself." : "Reconnecting to your iPhone. Sending goes on by itself."),
        going && !s.waiting && h("p", {}, `${number(s.done)} of ${count(s.files.length, "file")}, ${size(s.sent)} of ${size(s.total)}${queue.includes(s) ? ", waiting" : `, ${size(speed)}/s`}`),
        s.state === "done" && s.done > 0 && h("p.good", {}, `${count(s.done, "file")} sent to your iPhone and checked`),
        s.undated > 0 && h("p", {}, `${count(s.undated, "file")} couldn’t keep the original date`),
        s.state === "stopped" && h("p", {}, `Stopped. ${count(s.done, "file")} sent.`),
      ], going && h("button.link", { onclick: () => { s.state = "stopped"; s.request?.abort(); renderActivity(); } }, "Stop"), failures(s.id, s.failures.slice(0, 50), s.failures.length));
    }),
    ...[...jobs].reverse().map(j => {
      const left = j.speed ? (j.bytes_total - j.bytes_done) / j.speed : 0;
      const done = j.state === "done", unverified = j.copied - j.verified;
      return card(j.id, j.title, j.active ? (["copying", "reconnecting"].includes(j.state) ? Math.min(1, j.bytes_done / Math.max(1, j.bytes_total)) : 0) : null, [
        j.state === "waiting" && h("p", {}, "Waiting for another copy into the same folder"),
        j.state === "preparing" && h("p", {}, j.files_total ? `Preparing, ${count(j.files_total, "file")} found` : "Preparing…"),
        j.state === "reconnecting" && h("p", {}, S.live.status === "no_phone" ? "Waiting for your iPhone. Plug it back in and the copy goes on by itself." : "Reconnecting to your iPhone. The copy goes on by itself."),
        j.state === "copying" && h("p", {}, `${number(j.files_done)} of ${count(j.files_total, "file")}, ${size(j.bytes_done)} of ${size(j.bytes_total)}`),
        j.state === "copying" && j.speed > 0 && h("p", {}, `${size(j.speed)}/s, ${remaining(left)}`),
        done && j.clipboard && h("p.good", {}, "Ready to paste"),
        done && !j.clipboard && j.copied > 0 && h("p.good", {}, unverified ? `${count(j.copied, "file")} copied` : `${count(j.copied, "file")} copied, each one verified identical`),
        done && unverified > 0 && h("p", {}, `${count(unverified, "file")} could only be checked by size`),
        j.converted > 0 && !j.active && h("p", {}, `${count(j.converted, "JPEG copy", "JPEG copies")} made`),
        j.already_there > 0 && !j.active && !j.clipboard && h("p", {}, `${count(j.already_there, "file")} already there, skipped`),
        done && !j.copied && !j.already_there && !j.failed && !j.in_icloud && h("p", {}, "Nothing to copy"),
        j.in_icloud > 0 && !j.active && h("p", {}, `${count(j.in_icloud, "item")} skipped because the original is only in iCloud`),
        j.message && h("p", { className: j.state === "failed" ? "bad" : "" }, j.message),
      ], j.active ? h("button.link", { disabled: j.stop, onclick: () => post(`/api/jobs/${j.id}/stop`) }, j.stop ? "Stopping…" : "Stop")
        : h("button.link", { onclick: () => attempt(() => post(`/api/jobs/${j.id}/show`)) }, "Show in folder"), failures(j.id, j.failures, j.failed));
    })]);
}

// ---- keyboard, resizing and controls ----------------------------------------

addEventListener("keydown", e => {
  if ($("#copy").open) return;
  if ($("#viewer").open) {
    if (V.closing || (e.target.type === "range" && e.key.startsWith("Arrow"))) return;
    if (V.keys?.[e.key.toLowerCase()] && !e.ctrlKey && !(e.key === " " && e.target.closest("button")?.matches(":focus-visible"))) { e.preventDefault(); V.keys[e.key.toLowerCase()](); return; }
    const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (d && S.items[V.n + d]) { e.preventDefault(); view(V.n + d); }
    return;
  }
  if (e.target.matches("input[type=search], input[type=text]")) {
    if (e.key === "Escape" && e.target.id === "search") { e.target.value = ""; e.target.dispatchEvent(new Event("input")); e.target.blur(); }
    return;
  }
  if (e.ctrlKey && e.key.toLowerCase() === "a" && !$("#app").hidden) {
    e.preventDefault();
    if (!["apps", "storage", "screen"].includes(S.view.type)) selectAll();
  } else if (e.ctrlKey && e.key.toLowerCase() === "c" && S.selected.size && S.paste && !getSelection().toString()) { e.preventDefault(); S.paste(); }
  else if (e.ctrlKey && e.key.toLowerCase() === "f" && !$("#search").hidden) { e.preventDefault(); $("#search").focus(); }
  else if (e.key === "Escape" && (S.selected.size || S.selecting)) selecting(false);
  else if (grid && document.activeElement?.dataset.n !== undefined) {
    const n = +document.activeElement.dataset.n, d = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -grid.columns, ArrowDown: grid.columns }[e.key];
    if (!d) return;
    e.preventDefault();
    const to = Math.max(0, Math.min(S.items.length - 1, n + d));
    reveal(to);
    $(`[data-n="${to}"]`)?.focus({ preventScroll: true });
  }
});

$("#sort").onchange = e => { S.sort[S.view.type] = e.target.value; S.anchor = null; render(); $("#scroll").scrollTop = 0; };
let searchTimer;
$("#search").oninput = e => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { S.query = e.target.value; S.selected.clear(); S.anchor = null; render(); $("#scroll").scrollTop = 0; }, 150); };
$("#zoom").value = S.zoom;
$("#zoom").oninput = e => { S.zoom = +e.target.value; remember("zoom", S.zoom); remeasure(); };
function remeasure() {
  if (!grid) return;
  const box = $("#scroll"), edge = grid.el.offsetTop - $(".bar").offsetHeight;
  const row = grid.rows.find(r => r.y + r.height > box.scrollTop - edge);
  measure();
  if (!row?.from) return;
  box.scrollTop = grid.rows.find(r => !r.label === !row.label && r.to > row.from).y + edge;
  paint();
}
$("#back").onclick = () => go({ type: S.view.type === "files" ? "apps" : "albums" });
let painting = 0;
function paintSoon() {
  if (painting) return;
  const now = () => { clearTimeout(painting); if (painting) { painting = 0; paint(); } };
  painting = setTimeout(now, 120); // a covered window may not draw frames, and must not stay blank afterwards
  requestAnimationFrame(now);
}
$("#scroll").addEventListener("scroll", () => { if ($("#scroll").clientWidth) S.place = $("#scroll").scrollTop; paintSoon(); }, { passive: true });
addEventListener("resize", () => { if ($("#viewer").open && !V.closing) { Object.assign(V, { scale: 1, x: 0, y: 0 }); settle(); place(); } });
new ResizeObserver(() => { if (grid && $("#scroll").clientWidth && $("#scroll").clientWidth !== grid.width) remeasure(); else paint(); }).observe($("#scroll"));

$("#welcome").replaceChildren(h("h1", {}, HELP.connecting[0]));
listen();

// The Windows title bar follows the light or dark look.
const darkLook = matchMedia("(prefers-color-scheme: dark)");
const tellWindow = () => window.pywebview?.api?.theme?.(darkLook.matches);
darkLook.addEventListener("change", tellWindow);
addEventListener("pywebviewready", tellWindow);

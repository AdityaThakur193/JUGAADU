"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const text = (s, v) => { const el = typeof s === "string" ? $(s) : s; v = v == null ? "" : String(v); if (el.textContent !== v) el.textContent = v; };
const calm = matchMedia("(prefers-reduced-motion: reduce)"), phone = matchMedia("(max-width:760px)");
const glide = () => calm.matches ? "instant" : "smooth";
const body = document.body, reels = $(".reels"), ref = $(".ref"), mine = $(".mine"), match = $(".match"), pair = $(".pair"), loupe = $(".loupe");

async function api(path, opts = {}) {
  let res;
  try { res = await fetch(path, { headers: { "Content-Type": "application/json", "X-Vrec": "1" }, ...opts }); }
  catch (_) { throw new Error("Jugaadu isn't answering. Check that it is still running on this PC."); }
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok) throw new Error(data && typeof data.detail === "string" ? data.detail : `${res.status} ${res.statusText}`);
  return data;
}
const post = (path, data) => api(path, { method: "POST", body: data && JSON.stringify(data) });
const jobUrl = (id) => `jobs/${encodeURIComponent(id)}`;

// ---- theme
function setTheme(t) { document.documentElement.dataset.theme = t; text("#theme", t === "night" ? "Day" : "Night"); }
$("#theme").onclick = () => { const t = document.documentElement.dataset.theme === "night" ? "day" : "night"; setTheme(t); try { localStorage.setItem("jugaadu-theme", t); } catch (_) { /* private mode */ } };
setTheme(document.documentElement.dataset.theme);

// ---- the label's drawing
const ray = (i) => `${153 + 320 * Math.cos(i * .2618)} ${160 + 320 * Math.sin(i * .2618)}`;
$("#rays").innerHTML = Array.from({ length: 12 }, (_, i) => `<path d="M153 160 L${ray(i * 2)} L${ray(i * 2 + 1)}Z"/>`).join("");
$("#holes").innerHTML = Array.from({ length: 17 }, (_, i) => `<rect x="${32 + i * 20}" y="273" width="10" height="8"/><rect x="${32 + i * 20}" y="321" width="10" height="8"/>`).join("") + [0, 1, 2, 3, 4].map((i) => `<rect x="${32 + i * 68}" y="286" width="60" height="30"/>`).join("");
$("#dots").innerHTML = Array.from({ length: 18 }, (_, i) => `<path class="${i % 2 ? "r" : "g"}" d="M${43 + i * 18} 115l6 6-6 6-6-6zM${43 + i * 18} 425l6 6-6 6-6-6z"/>`).join("");
function fitLabel() { const l = $(".label"); l.setAttribute("viewBox", phone.matches ? "0 205 390 150" : "0 0 390 560"); l.setAttribute("preserveAspectRatio", phone.matches ? "xMidYMid slice" : "xMidYMid meet"); }
phone.addEventListener("change", fitLabel); fitLabel();

// ---- the film: one list of shots {sec, name, ref, my}; ref and my are picture addresses
let shots = [], R = [], M = [];
function showFilm(list, { cut = true, filled = true } = {}) {
  look(-1); shots = list;
  for (const [el, k] of [[ref, "ref"], [mine, "my"]]) {
    el.replaceChildren(...list.map((s, i) => {
      const f = document.createElement("div"); f.className = "f"; f.dataset.i = i; f.append(document.createElement("b"));
      f.style.setProperty("--len", Math.round(Math.min(480, Math.max(38, s.sec * 111))) + "px");
      if (s[k]) f.style.backgroundImage = `url("${s[k]}")`;
      return f;
    }));
    el.classList.toggle("cut", cut);
  }
  mine.classList.toggle("all", filled); R = $$(".f", ref); M = $$(".f", mine);
}
const contents = (n) => text("#contents", n ? `Contents: ${n} shot${n === 1 ? "" : "s"}` : "Contents: your reel");
function showDemo() { showFilm(window.DEMO); contents(window.DEMO.length); $("#demo").hidden = false; }

/** Take one small picture per shot out of a video on this PC. Stops quietly if the browser can't play it. */
async function takePictures(src, times, put, still) {
  const v = document.createElement("video"); v.muted = true; v.preload = "auto"; v.src = src;
  const wait = (ev) => new Promise((ok, no) => { const t = setTimeout(no, 8000); v.addEventListener(ev, () => { clearTimeout(t); ok(); }, { once: true }); v.addEventListener("error", () => { clearTimeout(t); no(); }, { once: true }); });
  try {
    await wait("loadeddata");
    const c = document.createElement("canvas"); c.height = 240; c.width = Math.round(240 * v.videoWidth / v.videoHeight);
    for (let i = 0; i < times.length && still(); i++) {
      const ready = wait("seeked"); v.currentTime = Math.min(times[i], v.duration - .05); await ready;
      c.getContext("2d").drawImage(v, 0, 0, c.width, c.height); put(i, c.toDataURL("image/jpeg", .8));
    }
  } catch (_) { /* the film stays plain */ } finally { v.removeAttribute("src"); v.load(); }
}

// ---- the magnifier
let at = -1;
const busy = () => body.dataset.state === "running";
function look(i, kind = "my", x, y) {
  R.concat(M).forEach((f) => f.classList.remove("on")); at = i;
  if (i < 0) { loupe.classList.remove("show"); return; }
  const r = (kind === "my" ? M : R)[i].getBoundingClientRect(), s = shots[i]; R[i].classList.add("on"); M[i].classList.add("on");
  text("#look", `Shot ${i + 1} of ${shots.length}, ${s.sec.toFixed(2)} seconds${s.name ? ", " + s.name : ""}`);
  if (!s[kind]) { loupe.classList.remove("show"); return; }
  loupe.style.backgroundImage = `url("${s[kind]}")`;
  loupe.style.left = Math.min(innerWidth - 170, Math.max(8, (x ?? r.left + r.width / 2) - 80)) + "px"; loupe.style.top = Math.max(8, (y ?? r.top + r.height / 2) - 182) + "px"; loupe.classList.add("show");
}
const kindOf = (f) => f.parentNode === ref ? "ref" : "my";
reels.addEventListener("pointermove", (e) => { if (e.pointerType === "touch" || busy()) return; const f = e.target.closest(".f"); f ? look(+f.dataset.i, kindOf(f), e.clientX, e.clientY) : look(-1); });
reels.addEventListener("click", (e) => { const f = e.target.closest(".f"); if (!f || busy()) return; const i = +f.dataset.i; look(phone.matches && at === i ? -1 : i, kindOf(f)); });
reels.addEventListener("pointerleave", () => look(-1)); reels.addEventListener("blur", () => look(-1));
reels.addEventListener("keydown", (e) => { const d = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key]; if (e.key === "Escape") return look(-1); if (!d || busy()) return; e.preventDefault(); const i = Math.min(shots.length - 1, Math.max(0, at + d)); M[i].scrollIntoView({ block: "nearest", inline: "center", behavior: "instant" }); look(i); });

// ---- the match is the progress bar
// phase 0 getting the reel, 1 finding cuts (length unknown, so the match only searches), 2 watching your clips, 3 making the files
const PHASES = ["Getting the reel", "Finding the cuts", "Fitting your clips", "Making your timeline"];
const run = { phase: 0, part: 0, pos: 0, t0: 0, raf: 0 };
const edge = (i) => i < 0 ? (phone.matches ? 26 : 30) : phone.matches ? R[i].offsetTop + R[i].offsetHeight : R[i].offsetLeft + R[i].offsetWidth;
function drawMatch(now) {
  const v = phone.matches, n = R.length, first = edge(-1), last = edge(n - 1);
  if (run.phase === 1) { const span = Math.min(last - first, (v ? reels.clientHeight : reels.clientWidth) * .8); run.pos = first + span * (.5 - .5 * Math.cos((now - run.t0) / 1400)); }
  else { const to = run.phase === 0 ? first : first + (last - first) * run.part; run.pos = calm.matches ? to : run.pos + (to - run.pos) * .08; }
  match.style.transform = v ? `translateY(${run.pos}px)` : `translateX(${run.pos}px)`; match.style.opacity = run.phase ? "" : 0; pair.style.setProperty("--x", run.pos + "px");
  if (v) reels.scrollTop = run.pos - reels.clientHeight * .45; else reels.scrollLeft = run.pos - reels.clientWidth * .5;
  for (let i = 0; i < n; i++) {
    const passed = edge(i) <= run.pos + 2;
    if (run.phase === 2) R[i].classList.toggle("cut", passed);
    if (run.phase === 3) { R[i].classList.add("cut"); M[i].classList.toggle("in", (i ? edge(i - 1) : first) < run.pos); M[i].classList.toggle("cut", passed); }
  }
  run.raf = requestAnimationFrame(drawMatch);
}
function readMessage(m) {
  const num = /(\d+)\/(\d+)/.exec(m); let p = run.phase;
  if (/^fetching/.test(m)) p = 0;
  else if (/watching|mapping/.test(m)) p = 2;
  else if (/style|colour|export|render/.test(m)) p = 3;
  else if (m && p < 1) p = 1;
  if (p > run.phase) { run.phase = p; run.part = 0; run.t0 = performance.now(); if (p > 1) run.pos = edge(-1); }
  if (num) run.part = num[1] / num[2];
  else if (/mapping clips/.test(m)) run.part = 1;
  text("#stage", PHASES[run.phase]);
  return num && /watching/.test(m) ? `Watched ${num[1]} of ${num[2]} clips` : num && /rendered/.test(m) ? `Preview: ${num[1]} of ${num[2]} shots done`
    : run.phase === 1 ? "Listening to the beat and looking for every cut" : run.phase === 2 ? "Choosing the best moment for each shot" : run.phase === 3 ? "Matching colour and movement" : "Copying it onto this PC";
}

// ---- settings, remembered on this PC
const SET = { clips: "#clips", captions: "#captions", preview: "#preview", bars: "#bars", language: "#language", cookies_from_browser: "#cookies", open_resolve: "#open-resolve" };
const val = (s) => { const e = $(s); return e.type === "checkbox" ? e.checked : e.value.trim(); };
async function loadSettings() { try { const s = await api("settings"); for (const [k, q] of Object.entries(SET)) { const e = $(q); if (e.type === "checkbox") e.checked = !!s[k]; else if (!e.value) e.value = s[k] || ""; } } catch (_) { /* first run */ } }
const saveSettings = () => api("settings", { method: "PUT", body: JSON.stringify(Object.fromEntries(Object.entries(SET).map(([k, q]) => [k, val(q)]))) }).catch(() => {});
Object.values(SET).forEach((q) => $(q).addEventListener("change", saveSettings));

// ---- choosing opens a real Windows window
async function pick(btn, kind, field) {
  const was = btn.textContent; btn.disabled = true; text(btn, "Choose in the window that opened"); text("#msg", "");
  try { const r = await post("pick", { kind, start: kind === "folder" ? val(field) || null : null }); if (r.path) { $(field).value = r.path; if (kind === "folder") saveSettings(); } }
  catch (e) { text("#msg", e.message); } finally { btn.disabled = false; text(btn, was); btn.focus(); }
}
$("#file").onclick = (e) => pick(e.currentTarget, "video", "#link");
$("#folder").onclick = (e) => pick(e.currentTarget, "folder", "#clips");

// ---- start
const unquote = (s) => s.replace(/^"(.*)"$/, "$1");
const isPath = (s) => /^([a-z]:[\\/]|\\\\)/i.test(s);
function problem(v) {
  if (!v) return "Paste a reel link first, or choose a video file.";
  if (isPath(v)) return "";
  try { const u = new URL(v); if (/^https?:$/.test(u.protocol) && u.hostname.includes(".")) return ""; } catch (_) { /* not a link */ }
  return "That isn't a full link. It should start with https://";
}
async function start() {
  const link = unquote(val("#link")), bad = problem(link);
  if (bad) { setState("idle"); text("#msg", bad); $("#link").focus(); return; }
  const req = { to: val("#preview") ? "resolve,preview" : "resolve", no_speech: !val("#captions"), bars: val("#bars"), [isPath(link) ? "input" : "url"]: link };
  for (const [k, q] of [["section", "#section"], ["clips", "#clips"], ["language", "#language"], ["cookies_from_browser", "#cookies"]]) if (val(q)) req[k] = unquote(val(q));
  const go = $("#go"); go.disabled = true; text("#msg", ""); go.classList.add("hit");
  try { const r = await post("jobs", req); await openJob(r.job_id, true); }
  catch (e) { setState("idle"); text("#msg", e.message); } finally { go.disabled = false; go.classList.remove("hit"); }
}
$(".form").onsubmit = (e) => { e.preventDefault(); start(); };

// ---- one job on the page
let job = null, gen = 0, timer = 0, began = 0;
function setState(s) {
  const was = body.dataset.state; body.dataset.state = s; look(-1); cancelAnimationFrame(run.raf); match.style.opacity = "";
  if (s === "running") { Object.assign(run, { phase: 0, part: 0, pos: 0, t0: performance.now() }); run.raf = requestAnimationFrame(drawMatch); if (phone.matches) $(".do").scrollIntoView({ block: "start", behavior: glide() }); }
  else if (was === "running") reels.scrollTo({ left: 0, top: 0, behavior: glide() });
  if (s !== "running") clearTimeout(timer);
  if (s === "idle" || s === "running") $("#warnings").replaceChildren();
}
function home() { gen++; job = null; setState("idle"); showDemo(); loadJobs(); }

async function openJob(id, live) {
  const g = ++gen; clearTimeout(timer); job = null; began = live ? Date.now() : 0;
  let film = null, misses = 0;
  const still = () => g === gen;
  const poll = async () => {
    let j;
    try { j = await api(jobUrl(id)); misses = 0; }
    catch (e) { if (!still()) return; if (busy() && misses++ < 20) { text("#count", "Can't reach Jugaadu. Trying again."); timer = setTimeout(poll, 3000); return; } setState("idle"); text("#msg", e.message); return; }
    if (!still()) return;
    job = j;
    if (j.state === "running" || j.state === "queued") {
      if (!busy()) { $("#demo").hidden = true; contents(0); showFilm(Array.from({ length: 18 }, () => ({ sec: .8 })), { cut: false, filled: false }); setState("running"); }
      if (j.state === "queued") { text("#stage", "Waiting for the edit before this one"); text("#count", ""); }
      else {
        const say = readMessage(j.message || ""), s = began ? Math.round((Date.now() - began) / 1000) : 0;
        text("#count", say + (s > 4 ? `. ${s > 59 ? Math.floor(s / 60) + " min " : ""}${s % 60} s so far` : ""));
        if (run.phase >= 2 && !film) { film = await loadFilm(j, still); if (!still()) return; if (film) { showFilm(film, { cut: false, filled: false }); contents(film.length); refPictures(j, film, still); } }
      }
      timer = setTimeout(poll, 1000); return;
    }
    loadJobs();
    // after a failed run an older timeline may still be there: don't offer it as the result
    if (j.state !== "failed" && (j.files || []).includes("exports/fcp7xml/timeline.xml")) await showDone(j, film, still); else showError(j);
  };
  await poll();
}

/** The real shot lengths, and which clip went where once that is known. */
async function loadFilm(j, still) {
  const files = j.files || []; if (!files.includes("blueprint.json")) return null;
  try {
    const bp = await api(`${jobUrl(j.job_id)}/files/blueprint.json`); if (!still()) return null;
    const fps = bp.source.fps_rational[0] / bp.source.fps_rational[1];
    const list = bp.shots.map((s) => ({ sec: (s.end_frame - s.start_frame) / fps, at: (s.start_frame + s.end_frame) / 2 / fps }));
    list.source = String(bp.source.path || "").split(/[\\/]/).pop(); return list.length ? list : null;
  } catch (_) { return null; }
}
const MOST = 80; // pictures per strip: enough for any reel, light on the PC
const paint = (list, kind) => (i, url) => { list[i][kind] = url; const f = (kind === "ref" ? R : M)[i]; if (f && shots === list) f.style.backgroundImage = `url("${url}")`; };
function refPictures(j, list, still) {
  if (!list.source || !(j.files || []).includes(list.source)) return Promise.resolve();
  return list.pictures ??= takePictures(`${jobUrl(j.job_id)}/files/${encodeURIComponent(list.source)}`, list.slice(0, MOST).map((s) => s.at), paint(list, "ref"), still);
}
async function showDone(j, film, still) {
  const base = `${jobUrl(j.job_id)}/files/`, files = j.files || [], preview = files.includes("exports/preview/preview.mp4");
  film = film || await loadFilm(j, still); if (!still()) return;
  if (film && files.includes("mapping.json")) try { const m = await api(base + "mapping.json"); for (const p of m.placements) if (film[p.shot_index]) film[p.shot_index].name ??= p.clip_name; } catch (_) { /* names are extra */ }
  if (!still()) return;
  $("#demo").hidden = true; showFilm(film || []); contents(film && film.length); setState("done");
  const total = film ? film.reduce((a, s) => a + s.sec, 0) : 0;
  text("#ready", `${j.title || "Your edit"}${film ? `: ${film.length} shot${film.length === 1 ? "" : "s"}, ${total.toFixed(1)} seconds.` : "."}`);
  text("#launch", "Open DaVinci Resolve"); text("#how", (j.resolve_opened ? "Resolve is starting. " : "") + HOW);
  $("#watch").hidden = !preview; $("#player video").src = preview ? base + "exports/preview/preview.mp4" : ""; if (!preview) $("#player video").removeAttribute("src");
  $("#dl-xml").href = base + "exports/fcp7xml/timeline.xml"; text("#copy-xml", "Copy the timeline’s path");
  text("#checks", (j.exports || []).flatMap((e) => [`${e.ok ? "OK" : "Failed"}: ${e.exporter}`, ...Object.entries(e.checks || {}).map(([k, v]) => `${k}: ${v}`), ...(e.notes || [])]).join("\n") || "Kept in the edit’s folder.");
  showWarnings(j.warnings); if (phone.matches) $(".do").scrollIntoView({ block: "start", behavior: glide() });
  (async () => {
    if (film) { await refPictures(j, film, still); if (preview && still()) { await takePictures(base + "exports/preview/preview.mp4", film.slice(0, MOST).map((s) => s.at), paint(film, "my"), still); } }
  })();
  $("#hints-box").hidden = true;
  if (files.includes("exports/fcp7xml/HOW_TO_IMPORT.md")) try {
    const md = await fetch(base + "exports/fcp7xml/HOW_TO_IMPORT.md").then((r) => r.ok ? r.text() : ""), i = md.indexOf("## Reference hints");
    if (still() && i >= 0) { $("#hints-box").hidden = false; text("#hints", md.slice(i).replace(/^## .*\n+/, "")); }
  } catch (_) { /* extra */ }
}
const HOW = "In Resolve, open a project, then choose Workspace › Scripts › vrec_import_latest. Your timeline and clips appear there.";
function showWarnings(list) {
  const box = $("#warnings"); box.replaceChildren(); if (!list || !list.length) return;
  const d = document.createElement("details"), s = document.createElement("summary"); text(s, `${list.length} thing${list.length === 1 ? "" : "s"} to know about this edit`);
  d.append(s, ...list.map((w) => { const p = document.createElement("p"); text(p, w); return p; })); box.append(d);
}
function showError(j) {
  const all = `${j.error || ""} ${j.hint || ""}`, login = /log.?in|cookies|private|sign in/i.test(all) && !isPath(j.url || "");
  showDemo(); contents(0); $("#demo").hidden = true; setState("error");
  if (j.url && !val("#link")) $("#link").value = j.url;
  text("#why", login ? "This site only shows the reel to people who are logged in. Pick the browser where you are logged in, close that browser, then try again." : j.error || "This edit stopped before it was finished.");
  $("#login").hidden = !login; if (login && val("#cookies")) $("#login-from").value = val("#cookies");
  const tech = [login && j.error, j.hint].filter(Boolean).join("\n\n"); $("#tech").hidden = !tech; text("#tech-text", tech); showWarnings(j.warnings);
}
$("#again").onclick = () => { if (!$("#login").hidden) { $("#cookies").value = $("#login-from").value; saveSettings(); } start(); };
$("#back").onclick = () => { home(); $("#link").focus(); };
$("#new").onclick = () => { $("#link").value = ""; home(); $("#link").focus(); };
$("#launch").onclick = async () => {
  const id = job.job_id;
  try { if (!job.resolve_pointed) { await post(`${jobUrl(id)}/resolve`); job.resolve_pointed = true; } const r = await post("resolve/launch"); text("#how", (r.launched ? "Resolve is starting. " : "Resolve is already open. ") + HOW); }
  catch (e) { text("#how", e.message); }
};
$("#open-folder").onclick = () => post(`${jobUrl(job.job_id)}/open`).catch((e) => text("#how", e.message));
$("#copy-xml").onclick = async () => { try { await navigator.clipboard.writeText(job.xml_path); text("#copy-xml", "Path copied"); } catch (_) { prompt("Copy this path:", job.xml_path); } };
const player = $("#player"), video = $("#player video");
$("#watch").onclick = () => { player.showModal(); video.play().catch(() => {}); }; $("#close").onclick = () => player.close(); player.addEventListener("close", () => video.pause());

// ---- earlier edits: each match is one shot, longer match = longer shot
const STATES = { running: "Working now", queued: "Waiting", failed: "Didn’t finish", incomplete: "Didn’t finish" };
let showAll = false;
async function loadJobs() {
  let jobs; try { jobs = await api("jobs"); } catch (_) { return []; }
  $("#none").hidden = jobs.length > 0; $("#all").hidden = showAll || jobs.length <= 8;
  $("#jobs").replaceChildren(...(showAll ? jobs : jobs.slice(0, 8)).map((j) => {
    const li = document.createElement("li"), b = document.createElement("button"), tiny = document.createElement("div"), t = document.createElement("b"), s = document.createElement("small");
    tiny.className = "tiny"; tiny.setAttribute("aria-hidden", "true");
    tiny.append(...(j.shot_seconds || []).slice(0, 48).map((x) => { const i = document.createElement("i"); i.style.height = Math.min(56, 14 + Math.sqrt(x) * 17) + "px"; return i; }));
    const n = (j.shot_seconds || []).length, when = new Date(j.created_at); text(t, j.title || j.url || j.job_id);
    text(s, [STATES[j.state] || (n ? `${n} shot${n === 1 ? "" : "s"}` : "Ready"), isNaN(when) ? "" : when.toLocaleDateString(undefined, { day: "numeric", month: "short" })].filter(Boolean).join(", "));
    b.type = "button"; b.append(tiny, t, s); b.onclick = () => { openJob(j.job_id, false); scrollTo({ top: 0, behavior: glide() }); }; li.append(b); return li;
  }));
  return jobs;
}
$("#all").onclick = () => { showAll = true; loadJobs(); };

showDemo(); loadSettings();
loadJobs().then((jobs) => { const live = jobs.find((j) => j.state === "running") || jobs.find((j) => j.state === "queued"); if (live && body.dataset.state === "idle") openJob(live.job_id, false); });

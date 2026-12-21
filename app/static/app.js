"use strict";
/* Earshot web app — no framework, no build step. */

const $ = (sel, root = document) => root.querySelector(sel);
let view = $("#view");

// ---------- small helpers ----------

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function clock(sec, forceHours = false) {
  sec = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h || forceHours ? `${String(h).padStart(2, "0")}:${mm}:${ss}` : `${m}:${ss}`;
}

function when(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = (day(now) - day(d)) / 86400000;
  if (diff === 0) return `Today, ${time}`;
  if (diff === 1) return `Yesterday, ${time}`;
  if (diff < 7) return d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
  return d.toLocaleDateString([], { month: "short", day: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
}

function bytes(n) {
  if (!n) return "0 MB";
  if (n < 1e9) return `${(n / 1e6).toFixed(n < 1e7 ? 1 : 0)} MB`;
  return `${(n / 1e9).toFixed(1)} GB`;
}

let toastTimer;
function toast(msg, bad = false) {
  let el = $(".toast");
  if (!el) { el = document.createElement("div"); el.className = "toast"; el.setAttribute("role", "status"); document.body.append(el); }
  el.textContent = msg;
  el.classList.toggle("bad", bad);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), bad ? 6000 : 2500);
}

async function api(path, opts = {}) {
  const init = { ...opts, headers: { "X-Earshot": "1", ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, init);
  if (res.status === 401 && !path.startsWith("/api/auth/")) { showLogin(); throw new Error("Please sign in again"); }
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
    throw new Error(msg);
  }
  const type = res.headers.get("content-type") || "";
  return type.includes("json") ? res.json() : res.text();
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { toast("Couldn't copy — your browser blocked clipboard access", true); }
}

const ICON = {
  mic: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
  back: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>',
  search: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#9AA0AA" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/></svg>',
  spin: '<svg class="spin" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#FF8A3D" stroke-width="2" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
  pause: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>',
  play: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 4l13 8-13 8z"/></svg>',
  upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 16V4M7 9l5-5 5 5M5 20h14"/></svg>',
  screen: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#B4BAC4" stroke-width="1.8" aria-hidden="true"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8"/></svg>',
  mic20: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#B4BAC4" stroke-width="1.8" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
  info: '<svg viewBox="0 0 24 24" fill="none" stroke="#FF8A3D" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16v.5"/></svg>',
  ok: '<svg viewBox="0 0 24 24" fill="none" stroke="#7FD6A4" stroke-width="2" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>',
  dots: '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>',
};

const SPEAKER_COLORS = ["#7FB8FF", "#7FD6A4", "#D7A6FF", "#FFD27F", "#FF9CC8", "#7FE3E0", "#C9CDD4", "#B8E07F"];
const spkNum = (sid) => parseInt(String(sid).split("_")[1], 10) || 0;
const speakerColor = (sid) => (sid === "me" ? "#FF8A3D" : SPEAKER_COLORS[spkNum(sid) % SPEAKER_COLORS.length]);
const speakerDefault = (sid) => (sid === "me" ? "Me" : `Speaker ${spkNum(sid) + 1}`);
const speakerLabel = (rec, sid) => (rec.speakers?.[sid]?.name) || speakerDefault(sid);

// ---------- status sidebar ----------

let status = null;
async function refreshStatus() {
  try {
    status = await api("/api/status");
    const busy = (status.queued || 0) + (status.processing || 0);
    const q = $("#sys-queue");
    if (!status.models.ready) {
      q.textContent = status.models.error ? "Model error" : "Downloading models";
      q.className = "hot";
    } else {
      q.textContent = busy ? `${busy} transcribing` : "Idle";
      q.className = busy ? "hot" : "";
    }
    $("#sys-storage").textContent = bytes(status.storage_bytes);
  } catch { /* offline: leave as is */ }
}

// ---------- router ----------

let cleanup = null; // current view's teardown
let activeRecorder = null;

function route() {
  if (!$(".shell") || $(".shell").hidden) return;
  const hash = location.hash.replace(/^#/, "") || "/";
  const [, page, id] = hash.split("/");
  if (activeRecorder && activeRecorder.state !== "idle" && page !== activeRecorder.page) {
    // Never leave a running recording behind silently.
    if (!confirm("A recording is in progress. Leave this page? It keeps recording in the background until you stop it.")) {
      history.replaceState(null, "", `#/${activeRecorder.page}`);
      return;
    }
  }
  if (cleanup) { try { cleanup(); } catch {} cleanup = null; }
  // Fresh container per page so event listeners never pile up between views.
  const fresh = view.cloneNode(false);
  view.replaceWith(fresh);
  view = fresh;
  const sx = $("#side-extra"); // folders and tags, filled in by the notes page
  const freshSide = sx.cloneNode(false); sx.replaceWith(freshSide);
  const navKey = !page || page === "note" ? "recordings" : page;
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("on", a.dataset.nav === navKey));
  window.scrollTo(0, 0);
  if (page === "notes") return notesLibView(id);
  if (!page) return notesView();
  if (page === "record") return recordView();
  if (page === "dictate") return dictateView();
  if (page === "note" && id) return noteView(id);
  if (page === "settings") return settingsView();
  notesView();
}
window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (e) => {
  if (activeRecorder && activeRecorder.state !== "idle") { e.preventDefault(); e.returnValue = ""; }
});

// ---------- notes list ----------

function notesView() {
  let filter = "", query = "", timer = null, poll = null, alive = true;
  view.innerHTML = `
  <div class="page">
    <header style="display:flex;flex-wrap:wrap;align-items:center;gap:16px">
      <h1 class="grow">Recordings</h1>
      <label class="search">${ICON.search}<span class="sr-only">Search notes</span>
        <input type="search" id="q" placeholder="Search every transcript…" autocomplete="off"></label>
      <label class="btn" tabindex="0" title="Transcribe an audio file you already have">${ICON.upload}Upload
        <input type="file" id="file" accept="audio/*,video/*" class="sr-only"></label>
      <a class="btn" href="#/dictate">${ICON.mic}Dictate</a>
      <a class="btn primary" href="#/record"><span class="dot"></span>Record meeting</a>
    </header>
    <div id="jobs" style="display:flex;flex-direction:column;gap:12px"></div>
    <div class="chips" role="group" aria-label="Filter">
      <button class="chip on" data-f="">All</button>
      <button class="chip" data-f="meeting">Meetings</button>
      <button class="chip" data-f="dictation">Dictations</button>
    </div>
    <div id="list"></div>
  </div>`;

  async function load() {
    let items;
    try { items = await api(`/api/recordings?kind=${filter}&q=${encodeURIComponent(query)}`); }
    catch (e) { $("#list").innerHTML = `<div class="err">Couldn't load notes: ${esc(e.message)}</div>`; return; }
    if (!alive) return;
    const jobs = items.filter((r) => r.status === "queued" || r.status === "processing" || r.status === "failed");
    const done = items.filter((r) => r.status === "ready");
    $("#jobs").innerHTML = jobs.map(jobCard).join("");
    $("#list").innerHTML = done.length
      ? `<div class="list">${done.map(noteRow).join("")}</div>`
      : `<div class="empty">${query ? "Nothing matches that search." : "No notes yet.<br>Record a meeting, dictate a note, or upload an audio file to get started."}</div>`;
    clearTimeout(poll);
    if (jobs.some((j) => j.status !== "failed")) poll = setTimeout(load, 3000);
  }

  view.querySelectorAll(".chip").forEach((b) => b.addEventListener("click", () => {
    view.querySelectorAll(".chip").forEach((x) => x.classList.toggle("on", x === b));
    filter = b.dataset.f; load();
  }));
  $("#q").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => { query = e.target.value; load(); }, 250); });
  $("#file").parentElement.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); }
  });
  $("#file").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    fd.append("title", f.name.replace(/\.[^.]+$/, ""));
    fd.append("kind", "meeting");
    toast(`Uploading ${f.name}…`);
    try { await api("/api/upload", { method: "POST", body: fd }); toast("Uploaded — transcribing now"); load(); refreshStatus(); }
    catch (err) { toast(`Upload failed: ${err.message}`, true); }
    e.target.value = "";
  });
  view.addEventListener("click", async (e) => {
    const r = e.target.closest("[data-retry]");
    if (!r) return;
    e.preventDefault();
    try { await api(`/api/recordings/${r.dataset.retry}/retry`, { method: "POST" }); load(); }
    catch (err) { toast(err.message, true); }
  });
  load();
  cleanup = () => { alive = false; clearTimeout(poll); clearTimeout(timer); };
}

function jobCard(r) {
  if (r.status === "failed") {
    return `<div class="job" style="background:#1D1214;border-color:#4A2226">
      <div class="info"><div class="top"><a href="#/note/${r.id}" style="color:var(--text);font-weight:500">${esc(r.title)}</a>
      <span style="color:#FF9C9C">Transcription failed</span></div>
      <div style="font-size:13px;color:#E0B4B4">${esc(r.error || "")}</div></div>
      <button class="btn sm" data-retry="${r.id}">Retry</button></div>`;
  }
  const pct = Math.round((r.progress || 0) * 100);
  const label = r.status === "queued" ? "Waiting in queue" : `${esc(r.stage || "Transcribing")} · ${pct}%`;
  return `<a class="job" href="#/note/${r.id}">${ICON.spin}
    <div class="info"><div class="top"><span style="font-weight:500">${esc(r.title)}</span><span>${label}</span></div>
    <div class="track"><div style="width:${Math.max(2, pct)}%"></div></div></div></a>`;
}

function noteRow(r) {
  const mtg = r.kind === "meeting";
  const meta = [r.duration ? clock(r.duration) : "", mtg && r.speaker_count ? `${r.speaker_count} speaker${r.speaker_count === 1 ? "" : "s"}` : "", r.part_count > 1 ? `${r.part_count} parts` : ""].filter(Boolean).join(" · ");
  return `<a class="row" href="#/note/${r.id}">
    <div class="tag ${mtg ? "mtg" : "dic"}">${mtg ? "MTG" : "DIC"}</div>
    <div class="mid"><div class="t">${esc(r.title)}</div><div class="s">${esc(r.recap || r.snippet || "No speech was detected.")}</div></div>
    <div class="end"><span>${when(r.created_at)}</span><span class="mono">${meta}</span></div></a>`;
}

// ---------- recording engine (shared by meetings and dictation) ----------

class ChunkUploader {
  constructor(id) { this.id = id; this.seq = 0; this.queue = []; this.busy = false; this.sent = 0; this.lastAt = null; this.failing = false; this.onchange = () => {}; }
  push(blob) { this.queue.push({ seq: this.seq++, blob }); this.pump(); }
  async pump() {
    if (this.busy) return;
    this.busy = true;
    while (this.queue.length) {
      const item = this.queue[0];
      try {
        const res = await fetch(`/api/recordings/${this.id}/chunks/${item.seq}`, { method: "PUT", body: item.blob, headers: { "X-Earshot": "1" } });
        if (res.status === 401) { this.authLost = true; throw new Error("401"); }
        if (!res.ok) throw new Error(String(res.status));
        this.authLost = false;
        this.queue.shift();
        this.sent += item.blob.size;
        this.lastAt = Date.now();
        this.failing = false;
      } catch {
        // Server unreachable: keep the chunk and retry. Nothing is lost while the tab stays open.
        this.failing = true;
        this.onchange();
        await new Promise((r) => setTimeout(r, 3000));
      }
      this.onchange();
    }
    this.busy = false;
  }
  async drain() { while (this.queue.length || this.busy) await new Promise((r) => setTimeout(r, 200)); }
}

class Recorder {
  constructor({ kind, page }) { this.kind = kind; this.page = page; this.state = "idle"; this.elapsed = 0; this.streams = []; }

  async start({ title, consent, parentId, tabStream, micStream, numSpeakers }) {
    this.ctx = new AudioContext();
    const mix = this.ctx.createGain(); // only feeds the on-screen waveform
    this.mixAnalyser = this.ctx.createAnalyser();
    this.mixAnalyser.fftSize = 1024;
    mix.connect(this.mixAnalyser);
    const dest = this.ctx.createMediaStreamDestination();
    // Meetings are recorded in stereo: left = your mic, right = the meeting tab.
    // Keeping them apart lets the server label you with certainty and transcribe
    // both sides cleanly even when people talk over each other.
    const stereo = !!tabStream;
    let merger = null;
    if (stereo) {
      dest.channelCount = 2;
      merger = this.ctx.createChannelMerger(2);
      merger.connect(dest);
    }
    const hook = (stream, channel) => {
      const src = this.ctx.createMediaStreamSource(stream);
      const an = this.ctx.createAnalyser();
      an.fftSize = 1024;
      src.connect(an);
      src.connect(mix);
      if (merger) src.connect(merger, 0, channel); else src.connect(dest);
      this.streams.push(stream);
      return an;
    };
    if (micStream) this.micAnalyser = hook(micStream, 0);
    if (tabStream) this.tabAnalyser = hook(tabStream, 1);

    const rec = await api("/api/recordings", { method: "POST", json: { title, kind: this.kind, source: tabStream ? "tab" : "mic", consent, parent_id: parentId || null, num_speakers: numSpeakers || null } });
    this.id = rec.id;
    this.title = rec.title;
    this.uploader = new ChunkUploader(rec.id);

    const types = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"];
    const mimeType = types.find((t) => window.MediaRecorder && MediaRecorder.isTypeSupported(t));
    this.mr = new MediaRecorder(dest.stream, { mimeType, audioBitsPerSecond: stereo ? 128000 : 64000 });
    this.mr.ondataavailable = (e) => { if (e.data && e.data.size) this.uploader.push(e.data); };
    this.mr.start(10000); // a chunk every 10 s goes to the server straight away
    this.state = "recording";
    this.t0 = performance.now();
  }

  levels() {
    const rms = (an) => {
      if (!an) return 0;
      const buf = new Float32Array(an.fftSize);
      an.getFloatTimeDomainData(buf);
      let s = 0; for (const v of buf) s += v * v;
      return Math.min(1, Math.sqrt(s / buf.length) * 4);
    };
    return { tab: rms(this.tabAnalyser), mic: rms(this.micAnalyser), mix: rms(this.mixAnalyser) };
  }

  time() { return this.elapsed + (this.state === "recording" ? (performance.now() - this.t0) / 1000 : 0); }

  pause() { if (this.state !== "recording") return; this.elapsed = this.time(); this.mr.pause(); this.state = "paused"; }
  resume() { if (this.state !== "paused") return; this.t0 = performance.now(); this.mr.resume(); this.state = "recording"; }

  async stop() {
    if (this.state === "idle" || this.state === "stopping") return;
    const duration = this.time();
    this.state = "stopping";
    await new Promise((resolve) => { this.mr.onstop = resolve; try { this.mr.stop(); } catch { resolve(); } });
    this.streams.forEach((s) => s.getTracks().forEach((t) => t.stop()));
    try { await this.ctx.close(); } catch {}
    await this.uploader.drain();
    const res = await api(`/api/recordings/${this.id}/complete`, { method: "POST", json: { duration } });
    this.state = "idle";
    refreshStatus();
    return res;
  }

  abortCapture() {
    this.streams.forEach((s) => s.getTracks().forEach((t) => t.stop()));
    try { this.ctx?.close(); } catch {}
    this.state = "idle";
  }
}

function secureOk() {
  if (window.isSecureContext && navigator.mediaDevices) return true;
  return false;
}

const insecureHelp = `<div class="err"><b>Recording needs HTTPS.</b> Browsers only allow microphone and tab capture on a secure address.
  Open Earshot through your Zoraxy HTTPS address (or on <code>localhost</code>) instead of <code>http://${esc(location.host)}</code>.</div>`;

async function micDevices() {
  try { return (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput"); }
  catch { return []; }
}

async function getMic(deviceId) {
  return navigator.mediaDevices.getUserMedia({
    audio: { deviceId: deviceId ? { exact: deviceId } : undefined, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
}

// ---------- record meeting ----------

function recordView() {
  if (activeRecorder && activeRecorder.page === "record" && activeRecorder.state !== "idle") return recordingLive(activeRecorder);
  view.innerHTML = `
  <div class="bar"><a class="back" href="#/">${ICON.back}Recordings</a><div class="grow"></div></div>
  <div class="split">
    <section class="main">
      <h1>Record a meeting</h1>
      ${secureOk() ? "" : insecureHelp}
      <label style="display:flex;flex-direction:column;gap:8px"><span class="label">Title</span>
        <input class="field big" id="title" placeholder="e.g. Weekly ops sync" maxlength="200"></label>
      <label style="display:flex;flex-direction:column;gap:8px"><span class="label">Your microphone</span>
        <select class="field" id="mic"><option value="">Default microphone</option></select></label>
      <label style="display:flex;flex-direction:column;gap:8px"><span class="label">People on the call, including you (optional)</span>
        <input class="field" id="people" type="number" min="1" max="20" inputmode="numeric" placeholder="Leave blank to detect automatically" style="max-width:340px"></label>
      <label class="check"><input type="checkbox" id="consent">I've told everyone on this call that it's being recorded.</label>
      <div class="actions"><button class="btn primary big" id="go" disabled><span class="dot"></span>Choose meeting tab &amp; start</button></div>
      <div id="msg"></div>
    </section>
    <aside class="aside">
      <div class="card" style="display:flex;flex-direction:column;gap:12px">
        <div style="font-weight:600">How it works</div>
        <ol class="steps">
          <li>Open your meeting (Jitsi, Meet, Zoom web…) in another tab.</li>
          <li>Click start, pick that tab, and keep <b>“Also share tab audio”</b> turned on.</li>
          <li>Leave this tab open. Audio is saved to your server every 10 seconds.</li>
          <li>Press Stop when you're done. The transcript shows up in Notes.</li>
        </ol>
        <div class="muted" style="font-size:13px;line-height:1.55">For the best speaker labels, enter how many people are on the call. Headphones help too: your mic then only hears you.</div>
      </div>
      <div class="okbox">${ICON.info}<span>Only the audio is kept — the shared tab's picture is dropped immediately.</span></div>
    </aside>
  </div>`;

  const consent = $("#consent"), go = $("#go");
  consent.addEventListener("change", () => { go.disabled = !consent.checked || !secureOk(); });
  micDevices().then((list) => {
    $("#mic").innerHTML = `<option value="">Default microphone</option>` + list.filter((d) => d.deviceId && d.deviceId !== "default").map((d) => `<option value="${esc(d.deviceId)}">${esc(d.label || "Microphone")}</option>`).join("");
  });

  go.addEventListener("click", async () => {
    $("#msg").innerHTML = "";
    go.disabled = true;
    let tab, mic;
    try {
      tab = await navigator.mediaDevices.getDisplayMedia({
        video: true,
        audio: { suppressLocalAudioPlayback: false, echoCancellation: false, noiseSuppression: false, autoGainControl: false },
        preferCurrentTab: false, selfBrowserSurface: "exclude", surfaceSwitching: "include", systemAudio: "include",
      });
    } catch (e) {
      go.disabled = false;
      if (e.name !== "NotAllowedError") $("#msg").innerHTML = `<div class="err">Couldn't start screen capture: ${esc(e.message)}</div>`;
      return;
    }
    tab.getVideoTracks().forEach((t) => t.stop()); // audio only
    if (!tab.getAudioTracks().length) {
      tab.getTracks().forEach((t) => t.stop());
      go.disabled = false;
      $("#msg").innerHTML = `<div class="err">No audio came through. Pick the meeting <b>tab</b> (not a window), and make sure <b>“Also share tab audio”</b> is switched on.</div>`;
      return;
    }
    try { mic = await getMic($("#mic").value); }
    catch (e) {
      mic = null;
      toast("Microphone unavailable — recording the meeting tab only", true);
    }
    const r = new Recorder({ kind: "meeting", page: "record" });
    r.sourceLabel = "Shared tab audio";
    r.micLabel = mic ? (mic.getAudioTracks()[0].label || "Microphone") : null;
    r.consentAt = new Date();
    try {
      await r.start({ title: $("#title").value, consent: true, tabStream: tab, micStream: mic, numSpeakers: parseInt($("#people").value, 10) || null });
    } catch (e) {
      r.abortCapture();
      go.disabled = false;
      $("#msg").innerHTML = `<div class="err">Couldn't start recording: ${esc(e.message)}</div>`;
      return;
    }
    activeRecorder = r;
    tab.getAudioTracks()[0].addEventListener("ended", () => {
      if (r.state !== "idle" && r.state !== "stopping") { toast("Tab sharing ended — stopping the recording"); finishRecording(r); }
    });
    recordingLive(r);
  });
}

function recordingLive(r) {
  view.innerHTML = `
  <div class="bar"><a class="back" href="#/">${ICON.back}Recordings</a><div class="grow"></div><span class="pill rec" id="pill"><span class="dot"></span>Recording</span></div>
  <div class="split">
    <section class="main">
      <label style="display:flex;flex-direction:column;gap:8px"><span class="label">Title</span>
        <input class="field big" id="title" value="${esc(r.title)}" maxlength="200"></label>
      <div class="stage">
        <div class="clock" id="clock">00:00:00</div>
        <div class="wave" id="wave" aria-hidden="true">${"<span></span>".repeat(48)}</div>
        <div class="actions" style="justify-content:center">
          <button class="btn big" id="pause">${ICON.pause}Pause</button>
          <button class="btn stop big" id="stop"><span style="width:12px;height:12px;border-radius:2px;background:#1F0606"></span>Stop &amp; transcribe</button>
        </div>
      </div>
      <div style="display:flex;flex-direction:column;gap:16px">
        <div class="meter">${ICON.screen}<div class="info"><div class="top"><span>Meeting tab</span><span>${esc(r.sourceLabel || "")}</span></div><div class="track"><div id="lv-tab" style="width:0"></div></div></div></div>
        ${r.micLabel ? `<div class="meter">${ICON.mic20}<div class="info"><div class="top"><span>Your microphone</span><span>${esc(r.micLabel)}</span></div><div class="track"><div id="lv-mic" style="width:0;background:#7FB8FF"></div></div></div></div>` : ""}
      </div>
    </section>
    <aside class="aside">
      <div class="card" style="display:flex;flex-direction:column;gap:14px">
        <div style="font-weight:600">Session</div>
        <div class="kv"><span>Saved</span><b id="saved" style="color:#7FD6A4">0 MB</b></div>
        <div class="kv"><span>Last upload</span><b id="last">—</b></div>
        <div class="kv"><span>Format</span><b class="mono">opus</b></div>
      </div>
      <div class="warm">${ICON.info}<span>Keep this tab open until you stop. Closing it ends the recording — everything up to that point is already saved and will still be transcribed.</span></div>
      <div class="okbox">${ICON.ok}<span>Everyone was told this call is being recorded · confirmed ${r.consentAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</span></div>
    </aside>
  </div>`;
  liveLoop(r, { wave: true });
  $("#pause").addEventListener("click", () => {
    if (r.state === "recording") { r.pause(); $("#pause").innerHTML = `${ICON.play}Resume`; $("#pill").className = "pill paused"; $("#pill").innerHTML = "Paused"; }
    else if (r.state === "paused") { r.resume(); $("#pause").innerHTML = `${ICON.pause}Pause`; $("#pill").className = "pill rec"; $("#pill").innerHTML = '<span class="dot"></span>Recording'; }
  });
  $("#stop").addEventListener("click", () => finishRecording(r));
  $("#title").addEventListener("change", (e) => { if (r.id && e.target.value.trim()) api(`/api/recordings/${r.id}`, { method: "PATCH", json: { title: e.target.value } }).catch(() => {}); });
}

function liveLoop(r, { wave }) {
  const bars = wave ? [...view.querySelectorAll("#wave span")] : [];
  const hist = new Array(bars.length).fill(0);
  let raf, tick = 0;
  const frame = () => {
    raf = requestAnimationFrame(frame);
    const c = $("#clock");
    if (!c) return;
    c.textContent = clock(r.time(), r.kind === "meeting");
    const lv = r.levels();
    const t = $("#lv-tab"), m = $("#lv-mic");
    if (t) t.style.width = `${Math.round(lv.tab * 100)}%`;
    if (m) m.style.width = `${Math.round(lv.mic * 100)}%`;
    if (bars.length && ++tick % 4 === 0) {
      hist.shift(); hist.push(r.state === "recording" ? lv.mix : 0);
      bars.forEach((b, i) => { b.style.height = `${4 + Math.round(hist[i] * 68)}px`; b.style.background = r.state === "recording" ? "" : "#3A3F4A"; });
    }
    const s = $("#saved"), l = $("#last");
    if (s && r.uploader) {
      s.textContent = bytes(r.uploader.sent);
      if (r.uploader.authLost) { l.textContent = "Signed out — sign in to resume"; l.style.color = "#FF9C9C"; showLogin(); }
      else if (r.uploader.failing) { l.textContent = "Server unreachable — retrying"; l.style.color = "#FF9C9C"; }
      else if (r.uploader.lastAt) { l.textContent = `${Math.round((Date.now() - r.uploader.lastAt) / 1000)} s ago`; l.style.color = ""; }
    }
  };
  frame();
  cleanup = () => cancelAnimationFrame(raf);
}

async function finishRecording(r) {
  const stop = $("#stop");
  if (stop) { stop.disabled = true; stop.textContent = "Saving the last bit…"; }
  const p = $("#pause"); if (p) p.disabled = true;
  try {
    const res = await r.stop();
    activeRecorder = null;
    toast("Saved — transcribing now");
    location.hash = `#/note/${res.id}`;
  } catch (e) {
    activeRecorder = null;
    toast(`Couldn't finish: ${e.message}`, true);
    location.hash = "#/";
  }
}

// ---------- dictation ----------

function dictateView() {
  const r = activeRecorder && activeRecorder.page === "dictate" ? activeRecorder : null;
  view.innerHTML = `
  <div class="bar"><a class="back" href="#/">${ICON.back}Recordings</a><div class="grow"></div><span class="muted" style="font-size:13px">Mic only · no tab capture</span></div>
  <div class="split" style="gap:40px;align-items:flex-start">
    <section class="card" style="flex:1 1 360px;display:flex;flex-direction:column;align-items:center;gap:24px;padding:48px 24px;border-radius:20px">
      ${secureOk() ? "" : insecureHelp}
      <div id="state" class="muted" style="font-size:14px">Tap to start</div>
      <div class="mic-wrap" id="ring"><button class="mic" id="mic" aria-label="Start dictation">${ICON.mic}</button></div>
      <div class="clock" id="clock" style="font-size:36px">0:00</div>
      <div class="muted" id="hint" style="font-size:13px;text-align:center;line-height:1.5;max-width:260px">Short notes are usually ready in a few seconds.</div>
      <label style="display:flex;flex-direction:column;gap:6px;width:100%;max-width:300px"><span class="label">Save to</span>
        <select class="field" id="append"><option value="">A new note</option></select></label>
    </section>
    <section style="flex:999 1 480px;min-width:0;display:flex;flex-direction:column;gap:16px">
      <h2>Recent dictations</h2>
      <div id="recent" style="display:flex;flex-direction:column;gap:16px"></div>
    </section>
  </div>`;

  let alive = true, poll = null, live = r;
  const btn = $("#mic"), ring = $("#ring");

  function setLive(on) {
    btn.classList.toggle("live", on); ring.classList.toggle("live", on);
    btn.setAttribute("aria-label", on ? "Stop dictation" : "Start dictation");
    $("#state").textContent = on ? "Listening…" : "Tap to start";
    $("#hint").textContent = on ? "Tap to stop." : "Short notes are usually ready in a few seconds.";
    $("#append").disabled = on;
  }

  async function loadRecent() {
    let items;
    try { items = await api("/api/recordings?kind=dictation&limit=6"); } catch { return; }
    if (!alive) return;
    const sel = $("#append"), keep = sel.value;
    sel.innerHTML = `<option value="">A new note</option>` + items.filter((d) => d.status === "ready").map((d) => `<option value="${d.id}">Add to “${esc(d.title)}”</option>`).join("");
    sel.value = keep;
    $("#recent").innerHTML = items.length ? items.map(dictCard).join("") : `<div class="empty">Your dictations will show up here.</div>`;
    clearTimeout(poll);
    if (items.some((d) => d.status === "queued" || d.status === "processing")) poll = setTimeout(loadRecent, 2000);
  }

  btn.addEventListener("click", async () => {
    if (!secureOk()) return;
    if (live && live.state === "recording") {
      btn.disabled = true;
      $("#state").textContent = "Saving…";
      try { await live.stop(); } catch (e) { toast(`Couldn't finish: ${e.message}`, true); }
      activeRecorder = null; live = null;
      btn.disabled = false; setLive(false);
      $("#clock").textContent = "0:00";
      loadRecent();
      return;
    }
    let mic;
    try { mic = await getMic(); }
    catch (e) { toast(`Microphone blocked: ${e.message}`, true); return; }
    const rec = new Recorder({ kind: "dictation", page: "dictate" });
    try { await rec.start({ title: "", consent: false, parentId: $("#append").value, micStream: mic }); }
    catch (e) { rec.abortCapture(); toast(`Couldn't start: ${e.message}`, true); return; }
    activeRecorder = live = rec;
    setLive(true);
    liveLoop(rec, { wave: false });
    const prev = cleanup;
    cleanup = () => { prev && prev(); alive = false; clearTimeout(poll); };
  });

  $("#recent").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    const txt = await api(`/api/recordings/${b.dataset.copy}/export.txt`);
    copyText(txt.split("\n").slice(3).join("\n").trim());
  });

  if (live && live.state !== "idle") { setLive(true); liveLoop(live, { wave: false }); }
  loadRecent();
  const prev = cleanup;
  cleanup = () => { prev && prev(); alive = false; clearTimeout(poll); };
}

function dictCard(d) {
  const busy = d.status === "queued" || d.status === "processing";
  const meta = busy ? `${d.status === "queued" ? "Waiting" : esc(d.stage || "Transcribing")}…`
    : d.status === "failed" ? `<span style="color:#FF9C9C">Failed</span>`
    : `<span class="mono">${clock(d.duration)}</span>${d.processing_secs != null ? ` · transcribed in ${Math.max(1, Math.round(d.processing_secs))} s` : ""}${d.part_count > 1 ? ` · ${d.part_count} parts` : ""}`;
  return `<article class="card dict">
    <div class="hd"><a href="#/note/${d.id}">${esc(d.title)}</a><span>${meta}</span></div>
    <p>${busy ? '<span class="muted">Transcribing…</span>' : esc(d.snippet || "No speech was detected.")}</p>
    ${d.status === "ready" ? `<div class="actions">
      <button class="btn sm" data-copy="${d.id}">Copy</button>
      <a class="btn sm" href="#/note/${d.id}">Edit</a>
      <a class="btn sm" href="/api/recordings/${d.id}/export.md">Export .md</a></div>` : ""}
  </article>`;
}

// ---------- note / transcript ----------

function summaryText(sm) {
  const out = [];
  if (sm.recap) out.push(sm.recap, "");
  if (sm.decisions?.length) out.push("Decisions:", ...sm.decisions.map((d) => `- ${d}`), "");
  if (sm.action_items?.length) out.push("Action items:", ...sm.action_items.map((a) => `- ${a.task}${actionMeta(a) ? ` (${actionMeta(a)})` : ""}`), "");
  return out.join("\n").trim();
}

function actionMeta(a) {
  return [a.owner, a.due ? `due ${a.due}` : ""].filter(Boolean).join(" · ");
}

function noteView(id) {
  let rec = null, alive = true, poll = null, curPart = null, raf = null, summaryStale = false;
  const audio = new Audio();
  audio.preload = "metadata";

  view.innerHTML = `<div class="bar"><a class="back" href="#/">${ICON.back}Recordings</a></div><div class="page"><div class="muted">Loading…</div></div>`;

  async function load() {
    const prev = rec;
    try { rec = await api(`/api/recordings/${id}`); }
    catch (e) { view.innerHTML = `<div class="bar"><a class="back" href="#/">${ICON.back}Recordings</a></div><div class="page"><div class="err">${esc(e.message)}</div></div>`; return; }
    if (!alive) return;
    // While only the summary is being written, update just its card so typing
    // speaker names or fixing lines isn't interrupted by a full redraw.
    const partsKey = (r) => r.parts.map((p) => `${p.id}:${p.status}`).join(",");
    if (prev && $("#summary") && partsKey(prev) === partsKey(rec) && rec.parts.every((p) => p.status === "ready" || p.status === "failed")) {
      rec = { ...rec, title: prev.title, speakers: prev.speakers, parts: prev.parts };
      redrawSummary();
    } else {
      render();
    }
    const busy = rec.parts.some((p) => p.status === "queued" || p.status === "processing" || p.status === "recording")
      || rec.summary_status === "queued" || rec.summary_status === "running";
    clearTimeout(poll);
    if (busy) poll = setTimeout(load, 2000);
  }

  function render() {
    const mtg = rec.kind === "meeting";
    const allSegs = rec.parts.flatMap((p) => p.segments);
    const meta = [when(rec.created_at), rec.duration ? `<span class="mono">${clock(rec.duration)}</span>` : "", mtg && rec.speaker_count ? `${rec.speaker_count} speaker${rec.speaker_count === 1 ? "" : "s"}` : "", rec.source === "upload" ? "Uploaded file" : mtg ? "Meeting" : "Dictation"].filter(Boolean).join(" · ");
    const pending = rec.parts.filter((p) => p.status !== "ready");
    const playable = rec.parts.find((p) => p.has_audio);
    if (!curPart && playable) { curPart = playable.id; audio.src = `/api/recordings/${curPart}/audio`; }

    view.innerHTML = `
    <div class="bar">
      <a class="back" href="#/">${ICON.back}Recordings</a>
      <div style="flex:1 1 320px;min-width:0;display:flex;flex-direction:column;gap:4px">
        <label class="sr-only" for="ttl">Title</label>
        <input class="title-edit" id="ttl" value="${esc(rec.title)}" maxlength="200">
        <div class="muted" style="font-size:13px">${meta}</div>
      </div>
      <button class="btn sm" id="copy" ${allSegs.length ? "" : "disabled"}>Copy all</button>
      <a class="btn sm primary" href="/api/recordings/${rec.id}/export.md">Export .md</a>
      <div class="menu"><button class="icon-btn" id="more" aria-label="More actions" aria-expanded="false">${ICON.dots}</button></div>
    </div>
    ${playable ? `<div class="player">
      <button class="play" id="play" aria-label="Play">${ICON.play}</button>
      <span class="mono muted" id="cur" style="font-size:13px">0:00</span>
      <div class="scrub" id="scrub" role="slider" aria-label="Seek" tabindex="0"><div class="track"><div id="prog" style="width:0"></div></div></div>
      <span class="mono muted" id="dur" style="font-size:13px">${clock(rec.parts.find((p) => p.id === curPart)?.duration || 0)}</span>
      <button class="speed" id="speed">1×</button>
    </div>` : ""}
    ${audioNotice()}
    <div class="tx">
      ${mtg && Object.keys(rec.speakers).length ? `<aside class="speakers">
        <div class="label">Speakers</div>
        ${Object.entries(rec.speakers).map(([sid, s]) => `<label><span class="who"><span class="dot" style="background:${speakerColor(sid)}"></span>${sid === "me" ? "You · your mic" : speakerDefault(sid)} · ${s.share}%</span>
          <input class="field" data-spk="${sid}" value="${esc(s.name)}" placeholder="Add a name" maxlength="60" style="height:40px;font-size:14px"></label>`).join("")}
        <p class="muted" style="margin:4px 0 0;font-size:12px;line-height:1.5">Names apply to the whole transcript and the Markdown export.</p>
      </aside>` : ""}
      <section class="lines" id="lines">
        ${summaryCard()}
        ${pending.map(pendingCard).join("")}
        ${rec.parts.map((p, pi) => `${pi > 0 ? `<div class="divider">Added ${esc(when(p.created_at))}</div>` : ""}${p.segments.map((s, i) => lineHtml(p, s, i, mtg)).join("")}`).join("")}
        ${!allSegs.length && !pending.length ? `<div class="empty">No speech was detected in this recording.</div>` : ""}
      </section>
    </div>`;
    wire();
  }

  function summaryCard() {
    const st = rec.summary_status, sm = rec.summary;
    const working = st === "queued" || st === "running";
    const transcribing = rec.parts.some((p) => p.status !== "ready" && p.status !== "failed");
    let status = "";
    if (working) {
      const label = st === "queued" ? `Waiting in queue${rec.summary_position > 1 ? ` (#${rec.summary_position})` : ""}` : esc(rec.summary_stage || "Working");
      status = `<div class="sum-status">${ICON.spin}<span>${sm ? "Rewriting the summary" : "Writing a summary"} · ${label}</span></div>`;
    } else if (st === "failed") {
      status = `<div class="err">The summary failed: ${esc(rec.summary_error || "unknown error")} <button class="btn sm" data-summarize style="margin-left:8px">Try again</button></div>`;
    }
    if (!sm) {
      if (status) return `<div id="summary" class="summary">${status}</div>`;
      if (rec.kind !== "meeting" || transcribing || !rec.parts.some((p) => p.segments.length)) return `<div id="summary" hidden></div>`;
      return `<div id="summary" class="summary empty-sum"><span class="muted">No summary for this meeting yet.</span><button class="btn sm" data-summarize>Summarize</button></div>`;
    }
    const secs = sm.seconds ? ` in ${sm.seconds < 90 ? `${Math.round(sm.seconds)} s` : `${Math.round(sm.seconds / 60)} min`}` : "";
    return `<div id="summary" class="summary${working ? " dim" : ""}">
      ${status}
      <div class="sum-head"><span class="label">Summary</span>
        <div class="actions"><button class="btn sm" id="sum-copy">Copy</button>${working ? "" : `<button class="btn sm" data-summarize>Regenerate</button>`}</div></div>
      ${summaryStale && !working ? `<div class="sum-note">Names or lines changed since this was written. Regenerate to update it.</div>` : ""}
      ${sm.recap ? `<p class="recap">${esc(sm.recap)}</p>` : ""}
      ${sm.decisions?.length ? `<div class="label">Decisions</div><ul class="sum-list">${sm.decisions.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
      ${sm.action_items?.length ? `<div class="label">Action items</div><ul class="sum-list todo">${sm.action_items.map((a) => `<li><span>${esc(a.task)}</span>${actionMeta(a) ? `<span class="who">${esc(actionMeta(a))}</span>` : ""}</li>`).join("")}</ul>` : ""}
      ${!sm.decisions?.length && !sm.action_items?.length ? `<div class="muted" style="font-size:13px">No decisions or action items were found.</div>` : ""}
      <div class="sum-foot">Written on this server by ${esc(sm.model || "a local model")}${secs}. AI summaries can miss or misread things; the transcript below is the record.</div>
    </div>`;
  }

  function redrawSummary() {
    const el = $("#summary");
    if (el) { el.outerHTML = summaryCard(); $("#sum-copy")?.addEventListener("click", () => copyText(summaryText(rec.summary))); }
  }

  async function requestSummary() {
    try {
      rec = { ...rec, ...(await api(`/api/recordings/${rec.id}/summary`, { method: "POST" })) };
      summaryStale = false;
      redrawSummary();
      toast("Summary queued");
      clearTimeout(poll); poll = setTimeout(load, 1500);
    } catch (err) { toast(err.message, true); }
  }

  function audioNotice() {
    const expiring = rec.parts.map((p) => p.audio_expires_at).filter(Boolean);
    const gone = rec.parts.some((p) => p.audio_deleted);
    const fmt = (ts) => new Date(ts * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
    let text = "";
    if (expiring.length) text = `Audio will be deleted ${fmt(Math.min(...expiring))}. The transcript stays.`;
    else if (gone) text = "The audio has been deleted. Only the transcript is kept.";
    if (!text) return "";
    return `<div class="muted" style="font-size:12px;padding:8px 32px;border-bottom:1px solid var(--line)">${esc(text)}</div>`;
  }

  function pendingCard(p) {
    if (p.status === "failed") return `<div class="err" style="margin-bottom:12px">Transcription failed: ${esc(p.error || "unknown error")} <button class="btn sm" data-retry="${p.id}" style="margin-left:8px">Retry</button></div>`;
    const pct = Math.round((p.progress || 0) * 100);
    const label = p.status === "recording" ? "Still recording…" : p.status === "queued" ? `Waiting in queue${rec.queue_position > 1 ? ` (#${rec.queue_position})` : ""}` : `${esc(p.stage || "Transcribing")} · ${pct}%`;
    return `<div class="job" style="margin-bottom:12px">${ICON.spin}<div class="info"><div class="top"><span style="font-weight:500">${p.id === rec.id ? "Transcribing" : "New dictation"}</span><span>${label}</span></div>
      <div class="track"><div style="width:${Math.max(2, pct)}%"></div></div></div></div>`;
  }

  function lineHtml(part, s, i, mtg) {
    return `<div class="line" data-part="${part.id}" data-start="${s.start}" data-end="${s.end}">
      <button class="ts" data-seek="${s.start}" aria-label="Play from ${clock(s.start)}">${clock(s.start)}</button>
      <div class="body">${mtg ? `<span class="nm" style="color:${speakerColor(s.speaker)}">${esc(speakerLabel(rec, s.speaker))}</span>` : ""}
        <span class="tt" contenteditable="plaintext-only" spellcheck="true" data-edit="${part.id}:${i}">${esc(s.text)}</span></div></div>`;
  }

  function canSummarize() {
    const working = rec.summary_status === "queued" || rec.summary_status === "running";
    return !working && rec.parts.every((p) => p.status === "ready" || p.status === "failed") && rec.parts.some((p) => p.segments.length);
  }

  function wire() {
    const mtg = rec.kind === "meeting";
    $("#ttl").addEventListener("change", async (e) => {
      const t = e.target.value.trim(); if (!t) return;
      try { await api(`/api/recordings/${rec.id}`, { method: "PATCH", json: { title: t } }); rec.title = t; toast("Renamed"); } catch (err) { toast(err.message, true); }
    });
    $("#sum-copy")?.addEventListener("click", () => copyText(summaryText(rec.summary)));
    $("#copy").addEventListener("click", async () => copyText((await api(`/api/recordings/${rec.id}/export.txt`)).split("\n").slice(3).join("\n").trim()));
    $("#more").addEventListener("click", (e) => {
      e.stopPropagation();
      const wrap = e.currentTarget.parentElement;
      const open = wrap.querySelector(".menu-pop");
      if (open) { open.remove(); e.currentTarget.setAttribute("aria-expanded", "false"); return; }
      e.currentTarget.setAttribute("aria-expanded", "true");
      wrap.insertAdjacentHTML("beforeend", `<div class="menu-pop" role="menu">
        <button role="menuitem" id="mknote">Create note from this</button>
        <a role="menuitem" href="/api/recordings/${rec.id}/export.txt">Export .txt</a>
        ${rec.parts[0].has_audio ? `<a role="menuitem" href="/api/recordings/${rec.id}/audio" download="${esc(rec.title)}.webm">Download audio</a>` : ""}
        ${rec.parts[0].has_audio && rec.status !== "processing" && rec.status !== "queued" ? `<button role="menuitem" data-retry="${rec.id}">Transcribe again</button>${mtg ? `<button role="menuitem" id="recount">Transcribe again with a speaker count…</button>` : ""}` : ""}
        ${canSummarize() ? `<button role="menuitem" data-summarize>${rec.summary ? "Regenerate summary" : "Summarize"}</button>` : ""}
        ${rec.summary && rec.summary_status !== "running" ? `<button role="menuitem" id="sum-del">Remove summary</button>` : ""}
        <button role="menuitem" class="danger" id="del">Delete note</button></div>`);
      $("#mknote")?.addEventListener("click", () => createNoteFromRecording(rec.id, rec.title));
      $("#sum-del")?.addEventListener("click", async () => {
        try { rec = { ...rec, ...(await api(`/api/recordings/${rec.id}/summary`, { method: "DELETE" })) }; redrawSummary(); toast("Summary removed"); }
        catch (err) { toast(err.message, true); }
      });
      $("#recount")?.addEventListener("click", async () => {
        const n = parseInt(prompt("How many people were on the call, including you?", rec.num_speakers || ""), 10);
        if (!n || n < 1 || n > 20) return;
        try { await api(`/api/recordings/${rec.id}/retry`, { method: "POST", json: { num_speakers: n } }); toast("Re-transcribing with that speaker count"); load(); }
        catch (err) { toast(err.message, true); }
      });
      $("#del").addEventListener("click", async () => {
        if (!confirm(`Delete “${rec.title}” and its audio? This can't be undone.`)) return;
        try { await api(`/api/recordings/${rec.id}`, { method: "DELETE" }); toast("Deleted"); location.hash = "#/"; } catch (err) { toast(err.message, true); }
      });
    });
    view.querySelectorAll("[data-spk]").forEach((inp) => inp.addEventListener("change", async () => {
      try {
        rec = { ...rec, ...(await api(`/api/recordings/${rec.id}`, { method: "PATCH", json: { speaker_names: { [inp.dataset.spk]: inp.value } } })) };
        if (rec.summary && !summaryStale) { summaryStale = true; redrawSummary(); }
        view.querySelectorAll(".line").forEach((ln) => {
          const nm = ln.querySelector(".nm"); if (!nm) return;
          const part = rec.parts.find((p) => p.id === ln.dataset.part);
          const seg = part?.segments.find((s) => String(s.start) === ln.dataset.start);
          if (seg) nm.textContent = speakerLabel(rec, seg.speaker);
        });
      } catch (err) { toast(err.message, true); }
    }));
    view.querySelectorAll("[data-edit]").forEach((el) => {
      const original = el.textContent;
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); el.blur(); } if (e.key === "Escape") { el.textContent = original; el.blur(); } });
      el.addEventListener("blur", async () => {
        const text = el.textContent.trim();
        if (text === original.trim()) return;
        const [pid, idx] = el.dataset.edit.split(":");
        try {
          await api(`/api/recordings/${pid}/segments/${idx}`, { method: "PUT", json: { text } }); toast("Saved");
          if (rec.summary && !summaryStale) { summaryStale = true; redrawSummary(); }
        } catch (err) { toast(err.message, true); }
      });
    });
    const play = $("#play");
    if (!play) return;
    const setIcon = () => { play.innerHTML = audio.paused ? ICON.play : ICON.pause; play.setAttribute("aria-label", audio.paused ? "Play" : "Pause"); };
    play.addEventListener("click", () => { audio.paused ? audio.play().catch((e) => toast(e.message, true)) : audio.pause(); });
    audio.onplay = audio.onpause = setIcon;
    $("#speed").addEventListener("click", (e) => {
      const speeds = [1, 1.25, 1.5, 2]; const next = speeds[(speeds.indexOf(audio.playbackRate) + 1) % speeds.length];
      audio.playbackRate = next; e.target.textContent = `${next}×`;
    });
    const scrub = $("#scrub");
    const seekTo = (frac) => { const d = audio.duration; if (isFinite(d)) audio.currentTime = frac * d; };
    scrub.addEventListener("click", (e) => { const b = scrub.getBoundingClientRect(); seekTo((e.clientX - b.left) / b.width); });
    scrub.addEventListener("keydown", (e) => { if (e.key === "ArrowRight") audio.currentTime += 5; if (e.key === "ArrowLeft") audio.currentTime -= 5; });
    setIcon();
    tickPlayer();
  }

  view.addEventListener("click", async (e) => {
    if (!e.target.closest(".menu")) view.querySelectorAll(".menu-pop").forEach((m) => m.remove());
    if (e.target.closest("[data-summarize]")) { view.querySelectorAll(".menu-pop").forEach((m) => m.remove()); requestSummary(); return; }
    const r = e.target.closest("[data-retry]");
    if (r) {
      try { await api(`/api/recordings/${r.dataset.retry}/retry`, { method: "POST" }); toast("Queued for transcription"); load(); } catch (err) { toast(err.message, true); }
      return;
    }
    const s = e.target.closest("[data-seek]");
    if (s) {
      const part = s.closest(".line").dataset.part;
      if (part !== curPart) {
        const p = rec.parts.find((x) => x.id === part);
        if (!p?.has_audio) { toast("The audio for this part has been deleted", true); return; }
        curPart = part; audio.src = `/api/recordings/${part}/audio`;
        const d = $("#dur"); if (d) d.textContent = clock(p.duration || 0);
      }
      audio.currentTime = parseFloat(s.dataset.seek);
      audio.play().catch(() => {});
    }
  });

  let lastNow = null;
  function tickPlayer() {
    cancelAnimationFrame(raf);
    const step = () => {
      raf = requestAnimationFrame(step);
      const cur = $("#cur"); if (!cur) return;
      cur.textContent = clock(audio.currentTime);
      const d = isFinite(audio.duration) ? audio.duration : (rec.parts.find((p) => p.id === curPart)?.duration || 0);
      $("#prog").style.width = d ? `${Math.min(100, (audio.currentTime / d) * 100)}%` : "0";
      if (isFinite(audio.duration)) $("#dur").textContent = clock(audio.duration);
      let now = null;
      if (!audio.paused || audio.currentTime > 0) {
        const t = audio.currentTime;
        for (const ln of view.querySelectorAll(`.line[data-part="${curPart}"]`)) {
          if (t >= parseFloat(ln.dataset.start) && t < parseFloat(ln.dataset.end) + 0.8) { now = ln; break; }
        }
      }
      if (now !== lastNow) {
        lastNow?.classList.remove("now");
        now?.classList.add("now");
        if (now && !audio.paused) {
          const b = now.getBoundingClientRect();
          if (b.top < 80 || b.bottom > innerHeight - 40) now.scrollIntoView({ block: "center", behavior: "smooth" });
        }
        lastNow = now;
      }
    };
    step();
  }

  load();
  cleanup = () => { alive = false; clearTimeout(poll); cancelAnimationFrame(raf); audio.pause(); audio.src = ""; };
}

// ---------- settings ----------

async function settingsView() {
  view.innerHTML = `<div class="page"><h1>Settings</h1><div id="set" class="muted">Loading…</div></div>`;
  let s;
  try { s = await api("/api/status"); } catch (e) { $("#set").innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  const m = s.models;
  const modelState = m.ready ? `<b style="color:#7FD6A4">Ready</b>` : m.error ? `<b style="color:#FF9C9C">Error</b>` : `<b style="color:var(--accent)">Downloading ${esc(m.current || "")} · ${Math.round((m.progress || 0) * 100)}%</b>`;
  $("#set").outerHTML = `
  ${m.error ? `<div class="err">${esc(m.error)}</div>` : ""}
  <div class="settings">
    <div class="card"><div style="font-weight:600">Speech models</div>
      <div class="kv"><span>Status</span>${modelState}</div>
      <div class="kv"><span>Speech</span><b class="mono" style="font-size:12px">${esc(s.model_name.replace("sherpa-onnx-nemo-", ""))}</b></div>
      <div class="kv"><span>Decoding</span><b class="mono" style="font-size:12px">${esc(s.decoding)}</b></div>
      <div class="kv"><span>Speakers</span><b class="mono" style="font-size:12px">pyannote + wespeaker</b></div>
      <div class="kv"><span>On disk</span><b>${bytes(s.model_bytes)}</b></div></div>
    <div class="card"><div style="font-weight:600">Processing</div>
      <div class="kv"><span>CPU threads</span><b>${s.threads}</b></div>
      <div class="kv"><span>Speaker threshold</span><b>${s.diarization_threshold}</b></div>
      <div class="kv"><span>In queue</span><b>${s.queued + s.processing}</b></div></div>
    <div class="card"><div style="font-weight:600">AI summaries</div>
      <label class="check"><input type="checkbox" id="sum-on" ${s.summaries.enabled ? "checked" : ""} ${s.summaries.unsupported ? "disabled" : ""}>
        <span>Summarize meetings automatically: a short recap, decisions and action items at the top of each transcript.</span></label>
      ${s.summaries.unsupported ? `<div class="err" style="font-size:13px">${esc(s.summaries.unsupported)}</div>` : ""}
      <div class="kv"><span>Model</span><b class="mono" style="font-size:12px">${esc(s.summaries.model)}</b></div>
      <div class="kv"><span>Model file</span><b>${s.summaries.downloaded ? "Downloaded" : "Downloads on first use (2.7 GB)"}</b></div>
      <p class="muted" style="margin:0;font-size:12px;line-height:1.5">Runs on this server's CPU after transcription, never at the same time, so it doesn't add to peak RAM. Any note can also be summarized from its ⋯ menu.</p></div>
    <div class="card"><div style="font-weight:600">Storage</div>
      <div class="kv"><span>Audio + notes</span><b>${bytes(s.storage_bytes)}</b></div>
      <div class="kv"><span>Keep audio for</span><b>${s.keep_audio_hours ? `${s.keep_audio_hours} h after transcribing` : "Forever"}</b></div>
      <div class="kv"><span>Transcripts</span><b>Kept</b></div></div>
  </div>
  ${s.auth ? `<div class="settings">
    <div class="card"><div style="font-weight:600">Account</div>
      <div class="kv"><span>Signed in as</span><b>${esc(s.username || "")}</b></div>
      <div class="kv"><span>Active sign-ins</span><b>${s.sessions}</b></div>
      <div class="actions" style="margin-top:4px">
        <button class="btn sm" id="out-others" ${s.sessions > 1 ? "" : "disabled"}>Sign out other devices</button>
        <button class="btn sm" id="out-me">Sign out</button></div></div>
    <div class="card"><div style="font-weight:600">Change password</div>
      <form id="pw-form" style="display:flex;flex-direction:column;gap:12px" novalidate>
        <input type="text" name="username" autocomplete="username" value="${esc(s.username || "")}" hidden>
        <label class="form-row">Current password<input class="field" type="password" name="current" autocomplete="current-password" required></label>
        <label class="form-row">New password (10+ characters)<input class="field" type="password" name="new" autocomplete="new-password" minlength="10" required></label>
        <label class="form-row">New password again<input class="field" type="password" name="confirm" autocomplete="new-password" required></label>
        <div class="err auth-msg" id="pw-msg" role="alert"></div>
        <div><button class="btn sm primary" type="submit">Change password</button></div>
        <p class="muted" style="margin:0;font-size:12px;line-height:1.5">Changing it signs out every other device. Forgot it? Run <code>docker exec -it -u 99:100 Earshot python -m app.passwd</code> in the Unraid terminal.</p>
      </form></div>
  </div>` : `<div class="warm">${ICON.info}<span>Login is turned off (<code>AUTH_DISABLED=true</code>). Only do this when another login, such as SSO on your reverse proxy, protects Earshot.</span></div>`}
  <div class="card" style="font-size:14px;line-height:1.7;color:var(--muted)">
    These are set with container variables in the Unraid template:
    <code>MODEL_PRECISION</code> (<code>fp16</code> most accurate, <code>int8</code> about 30% faster),
    <code>THREADS</code> (CPU threads for transcription),
    <code>DIARIZATION_THRESHOLD</code> (lower finds more speakers, higher merges them; default 0.5),
    <code>KEEP_AUDIO_HOURS</code> (hours after transcription before audio is deleted; transcripts are kept; default 24),
    <code>SUMMARY_CONTEXT</code> (tokens the summary model reads at once; default 16384, longer meetings are summarized in parts),
    and <code>AUTH_DISABLED</code> (turn the login off when an SSO proxy handles it).
  </div>`;
  $("#sum-on")?.addEventListener("change", async (e) => {
    try { const r = await api("/api/settings", { method: "PATCH", json: { summaries: e.target.checked } }); toast(r.summaries ? "Meetings will be summarized automatically" : "Automatic summaries are off"); }
    catch (err) { e.target.checked = !e.target.checked; toast(err.message, true); }
  });
  $("#out-me")?.addEventListener("click", signOut);
  $("#out-others")?.addEventListener("click", async () => {
    try { const r = await api("/api/auth/logout-others", { method: "POST" }); toast(`Signed out ${r.ended} other device${r.ended === 1 ? "" : "s"}`); settingsView(); }
    catch (err) { toast(err.message, true); }
  });
  $("#pw-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target)), msg = $("#pw-msg");
    msg.textContent = "";
    if (f.new !== f.confirm) { msg.textContent = "The new passwords don't match."; return; }
    if (f.new.length < 10) { msg.textContent = "Use at least 10 characters."; return; }
    try { await api("/api/auth/password", { method: "POST", json: { current: f.current, new: f.new } }); toast("Password changed"); settingsView(); }
    catch (err) { msg.textContent = err.message; }
  });
}

// ---------- login ----------

let authState = null, appStarted = false, loginShown = false;

async function getAuthState() {
  try { return await (await fetch("/api/auth/state", { cache: "no-store" })).json(); }
  catch { return { signed_in: false, setup_needed: false, offline: true }; }
}

function startApp(st) {
  authState = st;
  loginShown = false;
  $("#auth").hidden = true;
  $("#auth").innerHTML = "";
  $(".shell").hidden = false;
  $("#signout").hidden = !!st.disabled;
  if (!appStarted) { appStarted = true; setInterval(refreshStatus, 5000); }
  refreshStatus();
  route();
}

async function showLogin(st) {
  if (loginShown) return;
  loginShown = true;
  st = st || await getAuthState();
  if (st.signed_in) { loginShown = false; return; }
  const setup = st.setup_needed;
  const recording = activeRecorder && activeRecorder.state !== "idle";
  $(".shell").hidden = true;
  const box = $("#auth");
  box.hidden = false;
  box.innerHTML = `
  <main class="auth-wrap">
    <div class="auth-card">
      <div class="brand"><img src="/static/icon.svg" width="36" height="36" alt=""><span>Earshot</span></div>
      <div style="display:flex;flex-direction:column;gap:8px">
        <h1 style="font-size:24px">${setup ? "Create your login" : "Sign in"}</h1>
        ${setup ? `<p>Earshot will be reachable from the internet, so it needs a password. To prove you own this server, enter the setup code from the container log: <b>Unraid → Docker → Earshot icon → Logs</b>.</p>` : ""}
        ${recording ? `<div class="warm" style="margin-top:4px">${ICON.info}<span>Your recording is still running. Sign in to keep uploading — nothing has been lost.</span></div>` : ""}
      </div>
      <form id="auth-form" novalidate>
        ${setup ? `<label class="f">Setup code<input class="field mono" name="code" autocomplete="one-time-code" placeholder="XXXX-XXXX-XXXX" required spellcheck="false" autocapitalize="characters"></label>` : ""}
        <label class="f">Username<input class="field" name="username" autocomplete="username" required autocapitalize="none" spellcheck="false" value="${setup ? "" : esc(localStorage.getItem("earshot-user") || "")}"></label>
        <label class="f">Password<input class="field" name="password" type="password" autocomplete="${setup ? "new-password" : "current-password"}" required ${setup ? 'minlength="10"' : ""}></label>
        ${setup ? `<label class="f">Password again<input class="field" name="confirm" type="password" autocomplete="new-password" required></label>
          <p style="font-size:13px">At least 10 characters. A passphrase of a few random words is ideal.</p>`
          : `<label class="check"><input type="checkbox" name="remember" checked>Keep me signed in on this device</label>`}
        <div class="err auth-msg" id="auth-msg" role="alert"></div>
        <button class="btn primary big" type="submit">${setup ? "Create login" : "Sign in"}</button>
      </form>
    </div>
  </main>`;
  const form = $("#auth-form"), msg = $("#auth-msg");
  (form.querySelector("input:not([value]), input[value='']") || form.querySelector("input[type=password]")).focus();
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    msg.textContent = "";
    const f = Object.fromEntries(new FormData(form));
    if (setup && f.password !== f.confirm) { msg.textContent = "The two passwords don't match."; return; }
    if (setup && f.password.length < 10) { msg.textContent = "Use at least 10 characters."; return; }
    if (!f.username || !f.password) { msg.textContent = "Enter your username and password."; return; }
    const btn = form.querySelector("button"); btn.disabled = true;
    try {
      const body = setup ? { code: f.code || "", username: f.username, password: f.password } : { username: f.username, password: f.password, remember: !!f.remember };
      await api(setup ? "/api/auth/setup" : "/api/auth/login", { method: "POST", json: body });
      try { localStorage.setItem("earshot-user", f.username); } catch {}
      startApp(await getAuthState());
      if (activeRecorder?.uploader) activeRecorder.uploader.pump();
    } catch (err) {
      msg.textContent = err.message;
      btn.disabled = false;
      form.querySelector("input[name=password]").select();
    }
  });
}

async function signOut() {
  if (activeRecorder && activeRecorder.state !== "idle") { toast("Stop the recording before signing out", true); return; }
  try { await api("/api/auth/logout", { method: "POST" }); } catch {}
  if (cleanup) { try { cleanup(); } catch {} cleanup = null; }
  showLogin();
}
$("#signout").addEventListener("click", signOut);

(async () => {
  const st = await getAuthState();
  if (st.signed_in) startApp(st); else showLogin(st);
})();

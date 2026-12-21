"use strict";
/* Earshot notes library: folders, tags, written notes linked to recordings.
   Loaded before app.js; uses its helpers ($, api, esc, clock, when, toast, ICON, view, cleanup) at call time. */

const NL = { folder: "all", tag: "", kind: "", q: "" };   // filters survive switching pages

function mmss(sec) { return clock(sec); }

function inlineMd(raw) {
  let h = esc(raw);
  h = h.replace(/\[([0-9:]+)\]\(ts:([a-f0-9]{32}):([\d.]+)\)/g, (m, label, id, sec) =>
    `<button class="tschip" data-ts="${id}:${sec}" title="Jump to ${label} in the transcript">${label}</button>`);
  return h.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/`([^`\n]+)`/g, "<code>$1</code>");
}

function renderBody(body) {
  const out = [];
  body.split("\n").forEach((line, i) => {
    let m;
    if (!line.trim()) { out.push(`<div class="gap"></div>`); return; }
    if ((m = line.match(/^(#{1,3})\s+(.*)$/))) { out.push(`<div class="h h${m[1].length}">${inlineMd(m[2])}</div>`); return; }
    if ((m = line.match(/^\s*-\s\[( |x|X)\]\s?(.*)$/))) {
      const on = m[1] !== " ";
      out.push(`<label class="ck${on ? " done" : ""}"><input type="checkbox" data-line="${i}" ${on ? "checked" : ""}><span>${inlineMd(m[2])}</span></label>`);
      return;
    }
    if ((m = line.match(/^\s*[-*]\s+(.*)$/))) { out.push(`<div class="bl"><span class="bd"></span><span>${inlineMd(m[1])}</span></div>`); return; }
    if ((m = line.match(/^>\s?(.*)$/))) { out.push(`<blockquote>${inlineMd(m[1])}</blockquote>`); return; }
    out.push(`<p>${inlineMd(line)}</p>`);
  });
  return out.join("");
}

function notesLibView(initialId) {
  let meta = { folders: [], tags: [], total: 0, pinned: 0, unfiled: 0 };
  let list = [], note = null, tab = "note", editing = false, alive = true;
  let picking = false, pickList = [], listTimer = null, saveTimer = null, saveState = "";
  let loadSeq = 0;
  const audio = new Audio();
  audio.preload = "metadata";
  let audioPart = null;

  const side = $("#side-extra");
  view.innerHTML = `
  <div class="nl">
    <section class="nl-list" aria-label="Note list">
      <div class="nl-head">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
          <h1 id="nl-title" style="font-size:24px">Notes</h1>
          <button class="btn sm primary" id="new-note">+ New note</button></div>
        <div id="folder-tools" class="actions"></div>
        <label class="search" style="flex:none;width:100%">${ICON.search}<span class="sr-only">Search notes</span>
          <input type="search" id="nq" placeholder="Search notes, tags, transcripts" autocomplete="off"><span class="mono muted" style="font-size:12px">/</span></label>
        <div class="chips" role="group" aria-label="Filter by type" id="kinds"></div>
      </div>
      <div id="rows"></div>
    </section>
    <section class="nl-pane" id="pane" aria-label="Note"></section>
  </div>`;
  $("#nq").value = NL.q;

  // ----- data -----
  async function loadMeta() {
    try { meta = await api("/api/notes-meta"); } catch (e) { toast(e.message, true); }
    if (!alive) return;
    if (NL.folder !== "all" && NL.folder !== "pinned" && NL.folder !== "none" && !meta.folders.some((f) => f.id === NL.folder)) NL.folder = "all";
    renderSide();
  }

  async function loadList() {
    const p = new URLSearchParams();
    if (NL.folder === "pinned") p.set("pinned", "true");
    else if (NL.folder !== "all") p.set("folder", NL.folder);
    if (NL.tag) p.set("tag", NL.tag);
    if (NL.kind) p.set("kind", NL.kind);
    if (NL.q.trim()) p.set("q", NL.q.trim());
    let rows;
    try { rows = await api(`/api/notes?${p}`); } catch (e) { $("#rows").innerHTML = `<div class="err" style="margin:16px">${esc(e.message)}</div>`; return; }
    if (!alive) return;
    list = rows;
    renderList();
  }

  async function open(id, { keepTab = false } = {}) {
    const seq = ++loadSeq;
    let n;
    try { n = await api(`/api/notes/${id}`); }
    catch (e) { if (seq === loadSeq) { note = null; renderPane(); } toast(e.message, true); return; }
    if (!alive || seq !== loadSeq) return;
    if (!note || note.id !== id) { audio.pause(); audioPart = null; }
    note = n;
    if (!keepTab) { tab = "note"; editing = false; }
    history.replaceState(null, "", `#/notes/${id}`);
    renderPane(); renderList();
  }

  function refresh() { loadMeta(); loadList(); }

  // ----- left: folders and tags (lives inside the app's side nav) -----
  function renderSide() {
    const kids = {};
    meta.folders.forEach((f) => (kids[f.parent_id || ""] ||= []).push(f));
    const tree = [];
    const walk = (pid, depth) => (kids[pid] || []).forEach((f) => { tree.push([f, depth]); walk(f.id, depth + 1); });
    walk("", 0);
    // Folders whose parent is missing still show up.
    meta.folders.forEach((f) => { if (!tree.some(([x]) => x.id === f.id)) tree.push([f, 0]); });
    const item = (id, label, count, depth = 0) =>
      `<button class="nv${NL.folder === id ? " on" : ""}" data-folder="${id}"><span style="padding-left:${depth * 14}px">${esc(label)}</span><span class="mono">${count}</span></button>`;
    side.innerHTML = `
      <div class="label" style="padding:0 12px 8px">Folders</div>
      <div class="folders">
        ${item("all", "All notes", meta.total)}
        ${item("pinned", "Pinned", meta.pinned)}
        ${meta.folders.length && meta.unfiled ? item("none", "Unfiled", meta.unfiled) : ""}
        ${tree.map(([f, d]) => item(f.id, f.name, f.count, d)).join("")}
        <button class="nv add" id="new-folder">+ New folder</button>
      </div>
      <div class="label" style="padding:18px 12px 10px">Tags</div>
      <div class="tagcloud">${meta.tags.length ? meta.tags.map((t) =>
        `<button class="tagpill${NL.tag === t.tag ? " on" : ""}" data-tag="${esc(t.tag)}" title="${t.count} note${t.count === 1 ? "" : "s"}">#${esc(t.tag)}</button>`).join("")
        : `<span class="muted" style="font-size:12px;padding:0 4px">Tags you add to notes show up here.</span>`}</div>`;
  }

  side.addEventListener("click", async (e) => {
    const f = e.target.closest("[data-folder]");
    if (f) { NL.folder = f.dataset.folder; renderSide(); loadList(); return; }
    const t = e.target.closest("[data-tag]");
    if (t) { NL.tag = NL.tag === t.dataset.tag ? "" : t.dataset.tag; renderSide(); loadList(); return; }
    if (e.target.closest("#new-folder")) await newFolder(realFolder() ? NL.folder : null);
  });

  const realFolder = () => meta.folders.find((x) => x.id === NL.folder);

  async function newFolder(parent) {
    const name = prompt(parent ? `New folder inside “${realFolder().name}”:` : "New folder name:");
    if (!name || !name.trim()) return;
    try {
      const r = await api("/api/folders", { method: "POST", json: { name, parent_id: parent } });
      NL.folder = r.id; await loadMeta(); loadList();
    } catch (err) { toast(err.message, true); }
  }

  // ----- middle: list -----
  function renderList() {
    const f = realFolder();
    $("#nl-title").textContent = NL.tag ? `#${NL.tag}` : f ? f.name : NL.folder === "pinned" ? "Pinned" : NL.folder === "none" ? "Unfiled" : "Notes";
    $("#folder-tools").innerHTML = f ? `<button class="btn sm" data-ft="sub">+ Subfolder</button><button class="btn sm" data-ft="rename">Rename</button><button class="btn sm" data-ft="delete">Delete folder</button>` : "";
    $("#kinds").innerHTML = [["", "All"], ["written", "Written"], ["meeting", "Meetings"], ["dictation", "Dictations"]]
      .map(([k, l]) => `<button class="chip${NL.kind === k ? " on" : ""}" data-kind="${k}">${l}</button>`).join("");
    $("#rows").innerHTML = list.length ? list.map((n) => `
      <button class="nrow${note && note.id === n.id ? " on" : ""}" data-note="${n.id}">
        <span class="nr-top"><span class="nr-title">${n.pinned ? `<span class="pin" title="Pinned">★</span>` : ""}${esc(n.title || "Untitled note")}</span><span class="muted nr-when">${esc(when(n.updated_at))}</span></span>
        <span class="nr-snip">${esc(n.snippet || "Empty note")}</span>
        <span class="nr-meta">
          <span class="kindtag">${n.kinds.includes("meeting") ? "Meeting" : n.kinds.includes("dictation") ? "Dictation" : "Written"}</span>
          ${n.tags.slice(0, 3).map((t) => `<span class="nr-tag">#${esc(t)}</span>`).join("")}
          ${n.recording_count ? `<span class="nr-links">${n.recording_count} recording${n.recording_count === 1 ? "" : "s"}</span>` : ""}
        </span></button>`).join("")
      : `<div class="empty" style="margin:20px">${NL.q || NL.tag || NL.kind ? "No notes match." : "No notes here yet.<br>Press “New note” to write one, or open a recording and choose “Create note”."}</div>`;
  }

  view.addEventListener("click", async (e) => {
    const row = e.target.closest("[data-note]");
    if (row) { open(row.dataset.note); return; }
    const k = e.target.closest("[data-kind]");
    if (k) { NL.kind = k.dataset.kind; loadList(); return; }
    const ft = e.target.closest("[data-ft]");
    if (ft) {
      const f = realFolder(); if (!f) return;
      if (ft.dataset.ft === "sub") await newFolder(f.id);
      else if (ft.dataset.ft === "rename") {
        const name = prompt("Rename folder:", f.name);
        if (name && name.trim()) { try { await api(`/api/folders/${f.id}`, { method: "PATCH", json: { name } }); refresh(); } catch (err) { toast(err.message, true); } }
      } else if (confirm(`Delete the folder “${f.name}”? Its notes and subfolders move up one level; nothing is deleted.`)) {
        try { await api(`/api/folders/${f.id}`, { method: "DELETE" }); NL.folder = "all"; refresh(); } catch (err) { toast(err.message, true); }
      }
      return;
    }
    if (e.target.closest("#new-note")) {
      try {
        const r = await api("/api/notes", { method: "POST", json: { folder_id: realFolder() ? NL.folder : null, tags: NL.tag ? [NL.tag] : [] } });
        await open(r.id); editing = true; renderPane(); $("#ttl")?.focus(); refresh();
      } catch (err) { toast(err.message, true); }
    }
  });

  $("#nq").addEventListener("input", (e) => { clearTimeout(listTimer); listTimer = setTimeout(() => { NL.q = e.target.value; loadList(); }, 250); });
  const onKey = (e) => {
    if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName) && !document.activeElement?.isContentEditable) { e.preventDefault(); $("#nq").focus(); }
  };
  document.addEventListener("keydown", onKey);

  // ----- right: the note -----
  function folderOptions(sel) {
    const byParent = {};
    meta.folders.forEach((f) => (byParent[f.parent_id || ""] ||= []).push(f));
    const opts = [`<option value="">No folder</option>`];
    const walk = (pid, d) => (byParent[pid] || []).forEach((f) => { opts.push(`<option value="${f.id}"${f.id === sel ? " selected" : ""}>${"— ".repeat(d)}${esc(f.name)}</option>`); walk(f.id, d + 1); });
    walk("", 0);
    return opts.join("");
  }

  function renderPane() {
    const pane = $("#pane");
    if (!note) {
      pane.innerHTML = `<div class="empty" style="margin:40px">Pick a note on the left, or start a new one.<br>Notes can be filed in folders, tagged, and linked to recordings.</div>`;
      return;
    }
    const n = note;
    const hasRec = n.recordings.length > 0;
    pane.innerHTML = `
    <article class="np-main">
      <div class="bar np-bar">
        <span class="muted" style="font-size:13px">${esc(n.folder_path || "No folder")}</span><span class="grow"></span>
        <label class="sr-only" for="mv">Move to folder</label>
        <select class="field" id="mv" style="width:auto;height:40px;font-size:13px;border-radius:9px">${folderOptions(n.folder_id)}</select>
        <button class="btn sm" id="pin" aria-pressed="${n.pinned}">${n.pinned ? "★ Pinned" : "Pin"}</button>
        <button class="btn sm" id="exp">Export</button>
        <button class="btn sm" id="del">Delete</button>
      </div>
      <div class="np-body">
        <label class="sr-only" for="ttl">Title</label>
        <input class="title-edit np-title" id="ttl" value="${esc(n.title)}" placeholder="Untitled note" maxlength="200">
        <div class="np-meta"><span class="muted">Updated ${esc(when(n.updated_at))} · ${n.words} words</span><span class="muted" id="savestate" aria-live="polite">${esc(saveState)}</span></div>
        <div class="np-tags">
          ${n.tags.map((t) => `<span class="tagchip">#${esc(t)}<button data-rmtag="${esc(t)}" aria-label="Remove tag ${esc(t)}">×</button></span>`).join("")}
          <input class="tag-add" id="tagadd" placeholder="+ tag" maxlength="40" aria-label="Add a tag">
        </div>
        <div role="tablist" aria-label="Note views" class="tabs">
          ${[["note", "Note"], ["transcript", "Transcript"], ["summary", "AI summary"]].map(([id, l]) =>
            `<button role="tab" class="tab${tab === id ? " on" : ""}" aria-selected="${tab === id}" data-tab="${id}"${id !== "note" && !hasRec ? ' title="Link a recording to use this tab"' : ""}>${l}</button>`).join("")}
        </div>
        <div id="tabbody">${tabBody()}</div>
      </div>
    </article>
    <aside class="np-side" aria-label="Connections">${sideBody()}</aside>`;
    wirePane();
  }

  function tabBody() {
    const n = note;
    if (tab === "note") {
      if (editing) return `
        <div class="actions" style="margin-bottom:10px">
          <button class="btn sm" data-fmt="- [ ] ">☐ Checklist</button><button class="btn sm" data-fmt="## ">Heading</button><button class="btn sm" data-fmt="- ">Bullet</button>
          <span class="grow"></span><button class="btn sm primary" id="done">Done</button></div>
        <textarea class="field editor" id="body" spellcheck="true" placeholder="Write here. Start a line with “- [ ] ” for a checklist. Cite a transcript moment from the Transcript tab.">${esc(n.body)}</textarea>`;
      return `<div class="actions" style="margin-bottom:6px"><button class="btn sm" id="edit">Edit</button></div>
        <div class="md">${n.body.trim() ? renderBody(n.body) : `<div class="muted">This note is empty. Press Edit to start writing${n.recordings.length ? ", or use the AI summary tab to bring in a summary" : ""}.</div>`}</div>`;
    }
    if (!n.recordings.length) return `<div class="empty">No recording is linked to this note yet.<br>Use “+ Link a recording” on the right to attach a meeting or dictation. Its transcript and summary then show here.</div>`;
    if (tab === "transcript") return n.recordings.map(transcriptHtml).join("");
    return n.recordings.map(summaryHtml).join("");
  }

  function transcriptHtml(r) {
    const mtg = r.kind === "meeting";
    const colors = {};
    return `<div class="warm" style="margin:6px 0 10px"><span>Transcript of <b style="font-weight:500;color:var(--text)">${esc(r.title)}</b>. Click a time to play from there; “Cite” adds the line to your note. <a href="#/note/${r.id}">Open recording</a></span></div>
      ${r.parts.map((p, pi) => `${pi ? `<div class="divider">Added ${esc(when(p.created_at))}</div>` : ""}${p.status !== "ready" ? `<div class="muted" style="padding:8px 16px">Still being transcribed…</div>` : ""}
        ${p.segments.map((s) => `<div class="line" data-part="${p.id}" data-start="${s.start}" data-end="${s.end}">
          <button class="ts" data-seek="${p.id}:${s.start}" aria-label="Play from ${mmss(s.start)}">${mmss(s.start)}</button>
          <div class="body">${mtg ? `<span class="nm" style="color:${speakerColor(s.color_key)}">${esc(s.speaker)}</span>` : ""}<span class="tt">${esc(s.text)}</span></div>
          <button class="cite" data-cite="${p.id}:${s.start}" data-text="${esc((mtg ? s.speaker + ": " : "") + s.text)}">Cite</button></div>`).join("")}`).join("")}
      ${r.parts.every((p) => !p.segments.length) ? `<div class="empty">No speech was detected in this recording.</div>` : ""}`;
  }

  function summaryHtml(r) {
    const sm = r.summary, st = r.summary_status;
    const head = `<div class="sum-head"><span class="muted" style="font-size:13px">AI summary of <b style="font-weight:500;color:var(--text)">${esc(r.title)}</b>, written on your server</span></div>`;
    if (st === "queued" || st === "running") return `<div class="summary">${head}<div class="sum-status">${ICON.spin}<span>Writing the summary…</span></div></div>`;
    if (!sm) return `<div class="summary">${head}<div class="muted" style="font-size:14px">No summary yet.</div>
      <div class="actions"><button class="btn sm" data-regen="${r.id}">Summarize</button></div></div>`;
    const items = sm.action_items || [];
    return `<div class="summary">${head}
      ${sm.recap ? `<div class="label">Recap</div><p class="recap">${esc(sm.recap)}</p>` : ""}
      ${sm.decisions?.length ? `<div class="label">Decisions</div><ul class="sum-list">${sm.decisions.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>` : ""}
      ${items.length ? `<div class="label">Action items</div><ul class="sum-list todo">${items.map((a) => `<li><span>${esc(a.task)}</span>${actionMeta(a) ? `<span class="who">${esc(actionMeta(a))}</span>` : ""}</li>`).join("")}</ul>` : ""}
      <div class="actions"><button class="btn primary" data-insert="${r.id}:summary">Insert into note</button>
        <button class="btn" data-insert="${r.id}:checklist" ${items.length ? "" : "disabled"}>Turn action items into checklist</button>
        <button class="btn sm" data-regen="${r.id}">Regenerate</button></div></div>`;
  }

  function sideBody() {
    const n = note;
    return `
    <div class="sidebox"><span class="label">Linked recordings</span>
      ${n.recordings.map((r) => `<div class="reccard"><a href="#/note/${r.id}" class="rc-t">${esc(r.title)}</a>
        <span class="muted" style="font-size:12px">${r.duration ? clock(r.duration) : ""}${r.speaker_count ? ` · ${r.speaker_count} speaker${r.speaker_count === 1 ? "" : "s"}` : ""} · ${r.kind === "meeting" ? "Meeting" : "Dictation"}</span>
        <span style="font-size:12px;color:var(--ok)">${r.status === "ready" ? "Transcript ready" : "Transcribing…"}${r.summary ? " · Summary ready" : ""}</span>
        <button class="linkbtn" data-unlink="${r.id}">Unlink</button></div>`).join("") || `<span class="muted" style="font-size:13px">None yet.</span>`}
      <button class="btn sm dashed" id="linkrec">${picking ? "Cancel" : "+ Link a recording"}</button>
      ${picking ? `<div class="picker">${pickList.length ? pickList.map((r) => `<button data-pick="${r.id}"><span>${esc(r.title)}</span><span class="muted mono">${r.duration ? clock(r.duration) : ""}</span></button>`).join("") : `<span class="muted" style="font-size:13px;padding:8px">No other recordings to link.</span>`}</div>` : ""}
    </div>
    <div class="sidebox"><span class="label">Related notes</span>
      ${n.related.map((r) => `<button class="linkbtn rel" data-note="${r.id}">${esc(r.title || "Untitled note")}</button>`).join("") || `<span class="muted" style="font-size:13px">Notes that share a tag or recording appear here.</span>`}</div>
    <div class="warm" style="font-size:12px"><span>Tip: on the Transcript tab, “Cite” drops a line and its timestamp into your note. Click the time chip later to jump back to that moment.</span></div>`;
  }

  // ----- saving -----
  function setSave(s) { saveState = s; const el = $("#savestate"); if (el) el.textContent = s; }

  async function save(patch, { quiet = false } = {}) {
    if (!note) return;
    const id = note.id;
    try {
      setSave("Saving…");
      const n = await api(`/api/notes/${id}`, { method: "PATCH", json: patch });
      if (!note || note.id !== id) return;
      // Keep what's on screen (the user may still be typing); take the server's other fields.
      note = { ...n, body: "body" in patch ? note.body : n.body, title: "title" in patch ? note.title : n.title };
      setSave("Saved");
      if (!quiet) { loadMeta(); }
      loadList();
    } catch (err) { setSave("Not saved"); toast(err.message, true); }
  }
  const saveSoon = (patch) => { clearTimeout(saveTimer); setSave("Editing…"); saveTimer = setTimeout(() => save(patch, { quiet: true }), 600); };
  const flush = () => { if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; } };

  function appendToBody(text) {
    const b = note.body.trimEnd();
    note.body = (b ? b + "\n\n" : "") + text + "\n";
    return save({ body: note.body });
  }

  // ----- audio / jumping into the transcript -----
  function seek(partId, sec, { play = true } = {}) {
    const part = note.recordings.flatMap((r) => r.parts).find((p) => p.id === partId);
    let line = null, best = -1;
    document.querySelectorAll(`.line[data-part="${partId}"]`).forEach((el) => { const s = +el.dataset.start; if (s <= sec + 0.5 && s >= best) { best = s; line = el; } });
    if (line) { line.scrollIntoView({ block: "center", behavior: "smooth" }); markNow(partId, +line.dataset.start); }
    if (!part || !part.has_audio) { toast("The audio for this recording has been deleted. The transcript is still here."); return; }
    const go = () => { audio.currentTime = sec; if (play) audio.play().catch(() => {}); };
    if (audioPart !== partId) { audioPart = partId; audio.src = `/api/recordings/${partId}/audio`; audio.addEventListener("loadedmetadata", go, { once: true }); }
    else go();
  }

  function markNow(partId, t) {
    document.querySelectorAll(".line.now").forEach((el) => el.classList.remove("now"));
    let hit = null;
    document.querySelectorAll(`.line[data-part="${partId}"]`).forEach((el) => { if (+el.dataset.start <= t + 0.05) hit = el; });
    hit?.classList.add("now");
  }
  audio.addEventListener("timeupdate", () => { if (tab === "transcript" && audioPart && !audio.paused) markNow(audioPart, audio.currentTime); });

  function jumpToChip(id, sec) {
    const part = note.recordings.flatMap((r) => r.parts).find((p) => p.id === id);
    if (!part) { toast("That recording is no longer linked to this note.", true); return; }
    tab = "transcript"; renderPane();
    seek(id, sec);
  }

  // ----- pane events -----
  function wirePane() {
    const pane = $("#pane");
    $("#ttl")?.addEventListener("input", (e) => { note.title = e.target.value; saveSoon({ title: e.target.value }); });
    $("#ttl")?.addEventListener("blur", () => { if (saveTimer) { flush(); save({ title: note.title }); } });
    $("#mv")?.addEventListener("change", async (e) => { await save({ set_folder: true, folder_id: e.target.value || null }); renderPane(); });
    $("#pin")?.addEventListener("click", async () => { await save({ pinned: !note.pinned }); renderPane(); });
    $("#exp")?.addEventListener("click", () => {
      const text = `# ${note.title || "Untitled note"}\n\n${note.tags.length ? note.tags.map((t) => `#${t}`).join(" ") + "\n\n" : ""}${note.body.replace(/\[([^\]]*)\]\(ts:[a-f0-9]{32}:[\d.]+\)/g, "[$1]")}`;
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
      a.download = `${(note.title || "note").replace(/[^\w .-]+/g, "").trim() || "note"}.md`;
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    });
    $("#del")?.addEventListener("click", async () => {
      if (!confirm(`Delete “${note.title || "Untitled note"}”? Linked recordings are not deleted.`)) return;
      try { await api(`/api/notes/${note.id}`, { method: "DELETE" }); note = null; history.replaceState(null, "", "#/notes"); renderPane(); refresh(); } catch (err) { toast(err.message, true); }
    });
    const tagInput = $("#tagadd");
    tagInput?.addEventListener("keydown", async (e) => {
      if ((e.key === "Enter" || e.key === ",") && tagInput.value.trim()) {
        e.preventDefault();
        const t = tagInput.value.trim().replace(/^#/, "");
        await save({ tags: [...new Set([...note.tags, t])] }); renderPane(); $("#tagadd")?.focus();
      }
    });
    $("#body")?.addEventListener("input", (e) => { note.body = e.target.value; saveSoon({ body: note.body }); });
    $("#body")?.addEventListener("blur", () => { if (saveTimer) { flush(); save({ body: note.body }); } });
    pane.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => { flush(); tab = b.dataset.tab; editing = false; renderPane(); }));
  }

  const paneClick = async (e) => {
      const t = e.target;
      const rm = t.closest("[data-rmtag]");
      if (rm) { await save({ tags: note.tags.filter((x) => x !== rm.dataset.rmtag) }); renderPane(); return; }
      if (t.closest("#edit")) { editing = true; renderPane(); $("#body")?.focus(); return; }
      if (t.closest("#done")) { flush(); await save({ body: note.body }); editing = false; renderPane(); return; }
      const fmt = t.closest("[data-fmt]");
      if (fmt) {
        const ta = $("#body"), pos = ta.selectionStart;
        const start = ta.value.lastIndexOf("\n", pos - 1) + 1;
        ta.setRangeText(fmt.dataset.fmt, start, start, "end");
        ta.dispatchEvent(new Event("input")); ta.focus(); return;
      }
      const chip = t.closest("[data-ts]");
      if (chip) { const [id, sec] = chip.dataset.ts.split(":"); jumpToChip(id, parseFloat(sec)); return; }
      const sk = t.closest("[data-seek]");
      if (sk) { const [id, sec] = sk.dataset.seek.split(":"); seek(id, parseFloat(sec)); return; }
      const cite = t.closest("[data-cite]");
      if (cite) {
        const [id, sec] = cite.dataset.cite.split(":");
        await appendToBody(`> ${cite.dataset.text} [${mmss(+sec)}](ts:${id}:${sec})`);
        toast("Added to your note"); return;
      }
      const ins = t.closest("[data-insert]");
      if (ins) {
        const [rid, mode] = ins.dataset.insert.split(":");
        try { note = await api(`/api/notes/${note.id}/insert`, { method: "POST", json: { recording_id: rid, mode } });
          tab = "note"; editing = false; renderPane(); refresh(); toast(mode === "checklist" ? "Action items added as a checklist" : "Summary added to your note"); }
        catch (err) { toast(err.message, true); }
        return;
      }
      const rg = t.closest("[data-regen]");
      if (rg) {
        try { await api(`/api/recordings/${rg.dataset.regen}/summary`, { method: "POST" }); toast("Summary queued"); pollSummary(); }
        catch (err) { toast(err.message, true); }
        return;
      }
      const un = t.closest("[data-unlink]");
      if (un) { try { note = await api(`/api/notes/${note.id}/recordings/${un.dataset.unlink}`, { method: "DELETE" }); renderPane(); refresh(); } catch (err) { toast(err.message, true); } return; }
      if (t.closest("#linkrec")) {
        picking = !picking;
        if (picking) { try { const all = await api("/api/recordings?limit=200"); const linked = new Set(note.recordings.map((r) => r.id)); pickList = all.filter((r) => r.status === "ready" && !linked.has(r.id)); } catch (err) { toast(err.message, true); picking = false; } }
        $(".np-side").innerHTML = sideBody(); return;
      }
      const pick = t.closest("[data-pick]");
      if (pick) { try { note = await api(`/api/notes/${note.id}/recordings`, { method: "POST", json: { recording_id: pick.dataset.pick } }); picking = false; renderPane(); refresh(); toast("Recording linked"); } catch (err) { toast(err.message, true); } return; }
  };
  const paneChange = async (e) => {
      const cb = e.target.closest?.('input[type="checkbox"][data-line]');
      if (!cb) return;
      const lines = note.body.split("\n"), i = +cb.dataset.line;
      lines[i] = lines[i].replace(/\[( |x|X)\]/, cb.checked ? "[x]" : "[ ]");
      note.body = lines.join("\n");
      await save({ body: note.body }, { quiet: true });
      cb.closest(".ck")?.classList.toggle("done", cb.checked);
  };
  $("#pane").addEventListener("click", paneClick);
  $("#pane").addEventListener("change", paneChange);

  let pollT = null;
  function pollSummary(n = 0) {
    clearTimeout(pollT);
    pollT = setTimeout(async () => {
      if (!alive || !note) return;
      await open(note.id, { keepTab: true });
      if (n < 120 && note?.recordings.some((r) => r.summary_status === "queued" || r.summary_status === "running")) pollSummary(n + 1);
    }, 3000);
  }

  // ----- start -----
  refresh();
  if (initialId) open(initialId); else renderPane();
  cleanup = () => {
    alive = false; flush(); clearTimeout(listTimer); clearTimeout(pollT);
    audio.pause(); audio.removeAttribute("src");
    document.removeEventListener("keydown", onKey);
    if (note && saveTimer === null) {/* nothing pending */}
  };
}

/** Create a note linked to a recording and open it (used from the recording page). */
async function createNoteFromRecording(rid, title) {
  try {
    const r = await api("/api/notes", { method: "POST", json: { title: title || "", recording_id: rid } });
    location.hash = `#/notes/${r.id}`;
  } catch (err) { toast(err.message, true); }
}

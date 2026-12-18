"use strict";

const TOKEN = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);

const S = {
  status: {},
  settings: {},
  models: {},
  schema: { tabs: [], groups: [], fields: [] },
  sources: [],
  apiKeys: [],
  profiles: [],
  devices: null, // {speakers, mics} once /api/devices has answered
  draft: {}, // settings being edited in the dialog
  keyDraft: {}, // keys typed in the dialog, not saved yet
  tab: "text",
  advanced: false,
  check: null, // {source, result} of the last readiness check, so a re-render keeps it
  suggestions: [],
  idx: -1,
  follow: true, // show the newest suggestion as soon as it arrives
  hovering: false, // don't swap the suggestion while the mouse is on it
  pending: false,
  notes: [],
  partial: {}, // the line still being spoken, one per speaker
  levelAt: { them: 0, me: 0 },
  lines: 0,
  find: "",
  disconnected: false,
  welcomed: false,
};

const partialKey = (speaker, name) => `${speaker}:${name || ""}`;

// ---------- helpers ----------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Small DOM builder, so nothing user-supplied ever goes through innerHTML.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key.startsWith("on")) node[key.toLowerCase()] = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}

function md(text) {
  // Small Markdown renderer: headings, bullet and numbered lists, **bold**, `code`.
  const inline = (s) => s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`([^`]+)`/g, "<code>$1</code>");
  let html = "";
  let list = null;
  const close = () => { if (list) { html += `</${list}>`; list = null; } };
  for (const raw of esc(text).split(/\r?\n/)) {
    const line = raw.trimEnd();
    let m;
    if (!line.trim()) { close(); continue; }
    if ((m = line.match(/^(#{1,6})\s+(.*)$/))) {
      close();
      const level = Math.min(6, m[1].length + 2);
      html += `<h${level} dir="auto">${inline(m[2])}</h${level}>`;
    } else if ((m = line.match(/^\s*[-*•]\s+(.*)$/))) {
      if (list !== "ul") { close(); html += "<ul>"; list = "ul"; }
      html += `<li dir="auto">${inline(m[1])}</li>`;
    } else if ((m = line.match(/^\s*\d+[.)]\s+(.*)$/))) {
      if (list !== "ol") { close(); html += "<ol>"; list = "ol"; }
      html += `<li dir="auto">${inline(m[1])}</li>`;
    } else {
      close();
      html += `<p dir="auto">${inline(line)}</p>`;
    }
  }
  close();
  return html;
}

const clock = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const short = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

async function api(action, body = {}) {
  try {
    const r = await fetch(`/api/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Token": TOKEN },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({ ok: false, error: `HTTP ${r.status}` }));
    if (!data.ok && data.error) toast(data.error, "error");
    return data;
  } catch {
    toast("Can't reach the app. Is its console window still open?", "error");
    return { ok: false };
  }
}

function toast(message, level = "info") {
  const node = el("div", { class: `toast ${level}`, text: message });
  node.onclick = () => node.remove();
  $("toasts").appendChild(node);
  setTimeout(() => node.remove(), level === "error" ? 12000 : 5000);
  while ($("toasts").children.length > 4) $("toasts").firstChild.remove();
}

async function copy(text, what = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = Object.assign(document.createElement("textarea"), { value: text });
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  toast(what);
}

const sourceById = (id) => S.sources.find((s) => s.id === id) || null;
const sourceName = (id) => (sourceById(id) || {}).name || id;
const chosenSource = () => S.draft.transcription || S.settings.transcription || "teams";

// ---------- live events ----------
function connect() {
  const es = new EventSource(`/events?token=${encodeURIComponent(TOKEN)}`);
  const on = (name, fn) => es.addEventListener(name, (e) => fn(JSON.parse(e.data)));
  on("snapshot", applySnapshot);
  on("reset", (snap) => { applySnapshot(snap); toast("New meeting started."); });
  on("status", applyStatus);
  on("settings", (s) => {
    S.settings = s;
    applyLook();
    fillSetup();
    if (!$("settingsDlg").open && !$("wizardDlg").open) S.draft = { ...s };
    if (!S.status.demo) applyStatus({ ...S.status, source: s.transcription });
  });
  on("api_keys", (keys) => {
    S.apiKeys = keys;
    if ($("settingsDlg").open && S.tab === "keys") renderSettings();
  });
  on("profiles", (list) => { S.profiles = list; renderProfiles(); });
  on("level", (d) => setLevel(d.speaker, d.db));
  on("partial", (d) => showPartial(d.speaker, d.text, d.name));
  on("utterance", addUtterance);
  on("suggestion", onSuggestion);
  on("thinking", (d) => $("thinking").classList.toggle("on", !!d.on));
  on("cost", setCost);
  on("knowledge", renderKnowledge);
  on("notice", (d) => toast(d.message, d.level));
  es.onopen = () => { if (S.disconnected) toast("Reconnected."); S.disconnected = false; };
  es.onerror = () => {
    if (!S.disconnected) toast("Lost connection to the app. Reconnecting...", "error");
    S.disconnected = true;
  };
}

function applySnapshot(snap) {
  S.settings = snap.settings;
  S.models = snap.models;
  S.schema = snap.schema || S.schema;
  S.sources = snap.sources || [];
  S.apiKeys = snap.api_keys || [];
  S.profiles = snap.profiles || [];
  S.draft = { ...snap.settings };
  applyLook();
  $("transcript").innerHTML = "";
  S.partial = {};
  S.lines = 0;
  for (const u of snap.transcript) addUtterance(u, true);
  if (!snap.transcript.length) $("transcript").innerHTML = '<div class="none">The conversation will appear here.</div>';
  updateLineCount();
  $("transcript").scrollTop = $("transcript").scrollHeight;
  S.suggestions = snap.suggestions;
  S.idx = S.suggestions.length - 1;
  S.follow = true;
  S.pending = false;
  renderSuggestion();
  S.notes = snap.notes;
  renderNotes();
  setCost(snap.cost);
  fillSetup();
  renderProfiles();
  renderKnowledge(snap.knowledge);
  applyStatus(snap.status);
  $("setup").open = !snap.status.listening && !S.settings.meeting_notes;
  if (snap.first_run && !S.welcomed) {
    S.welcomed = true;
    openWizard(0);
  }
}

// Colours and text size, straight from the settings.
function applyLook() {
  const theme = S.settings.theme || "system";
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = theme === "system" ? "light dark" : theme;
  document.documentElement.style.setProperty("--scale", (S.settings.text_size || 100) / 100);
}

function applyStatus(st) {
  const started = !!st.listening && !S.status.listening;
  S.status = st;
  if (started) $("setup").open = false; // give the suggestions room once the meeting is on
  document.body.classList.toggle("listening", !!st.listening);
  $("statusText").textContent = st.listening ? (st.demo ? "Listening (demo)" : "Listening") : "Not listening";
  const btn = $("btnListen");
  btn.textContent = st.listening ? "Stop" : "Start listening";
  btn.classList.toggle("stop", !!st.listening);
  const mic = $("btnMic");
  mic.hidden = st.source === "teams" || st.source === "windows"; // caption sources don't use the microphone
  mic.classList.toggle("off", !st.mic_on);
  mic.querySelector("use").setAttribute("href", st.mic_on ? "#i-mic" : "#i-mic-off");
  mic.title = st.mic_on ? "My microphone is transcribed. Click to stop." : "My microphone is NOT transcribed. Click to turn on.";
  $("btnPin").classList.toggle("on", !!st.topmost);
  $("btnAuto").classList.toggle("on", !!st.auto);
  $("btnAuto").textContent = st.auto ? "Auto: on" : "Auto: off";
  $("btnScreen").classList.toggle("on", !!st.watch_screen);
  $("btnScreen").textContent = st.watch_screen ? "Screen: on" : "Screen: off";
  const mode = [];
  if (!st.demo) mode.push(sourceName(st.source));
  if (st.demo) mode.push("demo meeting");
  if (st.offline) mode.push("offline preview (no AI)");
  $("mode").textContent = mode.join(" · ");
  renderBanners();
}

function renderBanners() {
  const st = S.status;
  const keys = st.keys || {};
  const list = [];
  if (!keys.claude && !st.offline) {
    list.push({
      text: "No Claude API key yet. The app can't suggest anything until you add one.",
      action: ["Add the key", () => openWizard(1)],
    });
  }
  if (!keys.azure && st.source === "azure") {
    list.push({
      text: "No Azure Speech key yet. Add it, or switch to one of the two free sources.",
      action: ["Open settings", () => openSettings("keys")],
    });
  }
  const box = $("banners");
  box.innerHTML = "";
  for (const item of list) {
    const row = el("div", { class: "banner" }, el("div", { text: item.text }));
    if (item.action) {
      row.append(el("button", { class: "btn small", type: "button", text: item.action[0], onclick: item.action[1] }));
    }
    box.append(row);
  }
}

// ---------- timer & levels ----------
setInterval(() => {
  const st = S.status;
  if (!st.started_at || !st.listening) { $("timer").textContent = ""; return; }
  const secs = Math.max(0, Math.floor(Date.now() / 1000 - st.started_at));
  const h = Math.floor(secs / 3600), m = Math.floor((secs % 3600) / 60), s = secs % 60;
  $("timer").textContent = (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(s).padStart(2, "0")}`;
}, 1000);

function setLevel(speaker, db) {
  const pct = Math.max(0, Math.min(1, (db + 60) / 48)) * 100;
  const bar = $(`lvl-${speaker}`);
  if (bar) bar.style.width = `${pct}%`;
  if (db > -100) S.levelAt[speaker] = Date.now();
}

// With Teams captions the bars only pulse when new words arrive; let them fall back afterwards.
setInterval(() => {
  for (const speaker of ["them", "me"]) {
    if (S.levelAt[speaker] && Date.now() - S.levelAt[speaker] > 900) {
      S.levelAt[speaker] = 0;
      $(`lvl-${speaker}`).style.width = "0%";
    }
  }
}, 300);

// ---------- transcript ----------
function lineEl(speaker, text, t, partial = false, name = "") {
  const node = el("div", { class: `line ${speaker}${partial ? " partial" : ""}` });
  const who = speaker === "me" ? "Me" : speaker === "screen" ? "Shared screen" : name || "Others";
  node.append(
    el("div", { class: "t", text: t ? short(t) : "" }),
    el("div", { class: "body" },
      el("div", { class: "who", dir: "auto", text: who }),
      el("div", { class: "txt", dir: "auto", text }),
    ),
  );
  node.dataset.raw = text;
  node.dataset.time = t ? short(t) : "";
  return node;
}

function nearBottom(box) {
  return box.scrollHeight - box.scrollTop - box.clientHeight < 60;
}

function keepPartialsLast(box) {
  for (const node of Object.values(S.partial)) box.appendChild(node);
}

// A line can change speaker while it is still growing (Live Captions: Others -> Me), so drop the
// in-progress line of the same name under the other speaker.
function dropPartials(name, exceptKey = null) {
  for (const key of Object.keys(S.partial)) {
    if (key !== exceptKey && key.endsWith(`:${name || ""}`)) {
      S.partial[key].remove();
      delete S.partial[key];
    }
  }
}

function showPartial(speaker, text, name = "") {
  const box = $("transcript");
  const stick = nearBottom(box);
  box.querySelector(".none")?.remove();
  const key = partialKey(speaker, name);
  dropPartials(name, key);
  if (!S.partial[key]) {
    S.partial[key] = lineEl(speaker, text, null, true, name);
    box.appendChild(S.partial[key]);
  } else {
    S.partial[key].querySelector(".txt").textContent = text;
    S.partial[key].dataset.raw = text;
  }
  if (stick) box.scrollTop = box.scrollHeight;
}

function addUtterance(u, bulk = false) {
  const box = $("transcript");
  const stick = bulk || nearBottom(box);
  box.querySelector(".none")?.remove();
  dropPartials(u.name);
  box.appendChild(lineEl(u.speaker, u.text, u.t, false, u.name));
  keepPartialsLast(box);
  S.lines += 1;
  while (box.querySelectorAll(".line:not(.partial)").length > 500) box.querySelector(".line:not(.partial)").remove();
  if (S.find) applyFind();
  if (!bulk) {
    updateLineCount();
    if (stick && !S.find) box.scrollTop = box.scrollHeight;
  }
}

function updateLineCount() {
  $("lineCount").textContent = S.lines ? `${S.lines} lines` : "";
}

// ---------- find in the transcript ----------
function applyFind() {
  const term = S.find.trim();
  const needle = term.toLowerCase();
  const pattern = term ? new RegExp(term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi") : null;
  let hits = 0;
  for (const line of $("transcript").querySelectorAll(".line")) {
    const raw = line.dataset.raw || "";
    const txt = line.querySelector(".txt");
    if (!needle) {
      line.classList.remove("hidden");
      txt.textContent = raw;
      continue;
    }
    const found = raw.toLowerCase().includes(needle);
    line.classList.toggle("hidden", !found);
    if (!found) { txt.textContent = raw; continue; }
    hits += 1;
    txt.innerHTML = esc(raw).replace(pattern, (m) => `<mark>${m}</mark>`);
  }
  const info = $("findInfo");
  info.hidden = !needle;
  info.textContent = !needle ? ""
    : hits ? `${hits} line${hits === 1 ? "" : "s"} match "${term}"` : `No line matches "${term}"`;
}

$("findInput").addEventListener("input", (e) => { S.find = e.target.value; applyFind(); });
$("findInput").addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    e.stopPropagation();
    e.target.value = "";
    S.find = "";
    applyFind();
  }
});

$("btnCopyTranscript").onclick = () => {
  const lines = [...$("transcript").querySelectorAll(".line:not(.partial)")].map((line) =>
    `[${line.dataset.time}] ${line.querySelector(".who").textContent}: ${line.dataset.raw}`);
  if (!lines.length) return toast("Nothing in the transcript yet.");
  copy(lines.join("\n"), `Copied ${lines.length} lines.`);
};

// ---------- suggestions ----------
function onSuggestion(s) {
  const wasLatest = S.idx === S.suggestions.length - 1;
  S.suggestions.push(s);
  if (S.suggestions.length > 50) { S.suggestions.shift(); S.idx = Math.max(0, S.idx - 1); }
  for (const note of s.new_notes || []) S.notes.unshift(note);
  if (s.new_notes?.length) renderNotes(s.new_notes.length);
  if (S.follow && wasLatest && !S.hovering) {
    S.idx = S.suggestions.length - 1;
    renderSuggestion(true);
  } else {
    S.pending = true;
    renderNav();
  }
}

function renderNav() {
  const n = S.suggestions.length;
  $("sugPos").textContent = n ? `${S.idx + 1}/${n}` : "0/0";
  $("prevSug").disabled = S.idx <= 0;
  $("nextSug").disabled = S.idx >= n - 1;
  $("newBadge").hidden = !(S.pending && S.idx < n - 1);
}

function renderSuggestion(flash = false) {
  const s = S.suggestions[S.idx];
  renderNav();
  $("sugEmpty").hidden = !!s;
  $("askYou").hidden = !s || !s.question_for_me;
  $("calm").hidden = !s || !!s.question_for_me;
  const qs = s ? s.questions : [];
  $("qHead").hidden = !qs.length;
  $("questions").innerHTML = "";
  if (!s) { $("topic").textContent = "-"; $("sugMeta").textContent = ""; return; }
  $("topic").textContent = s.topic || "-";
  $("qForMe").textContent = s.question_for_me;
  $("answer").textContent = s.answer;
  for (const q of qs) {
    const b = el("button", { type: "button", dir: "auto", title: "Click to copy", text: q, onclick: () => copy(q) });
    $("questions").append(el("li", {}, b));
  }
  const latest = S.idx === S.suggestions.length - 1;
  $("sugMeta").textContent = `${clock(s.t)} · ${s.latency}s` + (latest ? "" : " · older suggestion");
  if (flash) {
    const card = $("suggestCard");
    card.classList.remove("flash");
    void card.offsetWidth;
    card.classList.add("flash");
  }
}

function showLatest() {
  S.idx = S.suggestions.length - 1;
  S.follow = true;
  S.pending = false;
  renderSuggestion(true);
}

function renderNotes(fresh = 0) {
  const ul = $("notes");
  ul.innerHTML = "";
  if (!S.notes.length) {
    ul.innerHTML = '<li class="none">Decisions, action items and numbers show up here.</li>';
    return;
  }
  S.notes.slice(0, 60).forEach((n, i) => {
    const li = el("li", { dir: "auto", text: n });
    if (i < fresh) li.classList.add("flash");
    ul.appendChild(li);
  });
}

function setCost(c) {
  if (!c) return;
  const calls = `${c.calls} AI call${c.calls === 1 ? "" : "s"}`;
  $("cost").textContent = c.calls ? `${calls} · about $${c.usd.toFixed(2)}` : calls;
}

// ---------- meeting setup ----------
const SETUP_FIELDS = ["my_name", "my_role", "meeting_notes", "reply_language"];

function fillSetup() {
  const f = $("setupForm");
  if (f.contains(document.activeElement)) return; // don't overwrite while typing
  for (const name of SETUP_FIELDS) {
    if (f.elements[name]) f.elements[name].value = S.settings[name] ?? "";
  }
  $("setupHint").textContent = S.settings.my_name
    ? `${S.settings.my_name}${S.settings.my_role ? " · " + S.settings.my_role : ""}`
    : "Tell Claude who you are and what this meeting is about";
}

async function saveSetup() {
  const f = $("setupForm");
  const data = Object.fromEntries(SETUP_FIELDS.map((k) => [k, f.elements[k].value]));
  const r = await api("settings", data);
  if (r.ok) {
    $("setupSaved").textContent = "Saved";
    setTimeout(() => ($("setupSaved").textContent = ""), 2500);
  }
}

// Meeting setup saves itself shortly after you stop typing (the Save button still works).
let setupTimer = null;
$("setupForm").addEventListener("input", () => {
  clearTimeout(setupTimer);
  setupTimer = setTimeout(saveSetup, 800);
});
$("setupForm").addEventListener("submit", (e) => {
  e.preventDefault();
  clearTimeout(setupTimer);
  saveSetup();
});

// ---------- saved meeting setups ----------
function renderProfiles() {
  const select = $("profileSelect");
  const current = select.value;
  select.innerHTML = "";
  select.append(el("option", { value: "", text: S.profiles.length ? "Pick a saved setup..." : "Nothing saved yet" }));
  for (const p of S.profiles) {
    const bits = [p.role, p.files ? `${p.files} file${p.files === 1 ? "" : "s"}` : ""].filter(Boolean).join(" · ");
    select.append(el("option", { value: p.name, text: bits ? `${p.name} - ${bits}` : p.name, title: p.preview }));
  }
  if ([...select.options].some((o) => o.value === current)) select.value = current;
  $("btnProfileDelete").disabled = !select.value;
}

$("profileSelect").addEventListener("change", async (e) => {
  const name = e.target.value;
  $("btnProfileDelete").disabled = !name;
  if (!name) return;
  if (!confirm(`Load "${name}"? It replaces your role, notes, reply language and knowledge files.`)) {
    e.target.value = "";
    $("btnProfileDelete").disabled = true;
    return;
  }
  await api("profile_load", { name });
});

$("btnProfileSave").onclick = async () => {
  const suggested = $("profileSelect").value || (S.settings.my_role || "").slice(0, 40);
  const name = prompt("Save this meeting setup as:", suggested);
  if (name === null) return;
  const r = await api("profile_save", { name });
  if (r.ok) {
    S.profiles = r.profiles || S.profiles;
    renderProfiles();
    $("profileSelect").value = r.name;
    $("btnProfileDelete").disabled = false;
    toast(`Saved the setup "${r.name}".`);
  }
};

$("btnProfileDelete").onclick = async () => {
  const name = $("profileSelect").value;
  if (!name || !confirm(`Delete the saved setup "${name}"? Your current fields stay as they are.`)) return;
  const r = await api("profile_delete", { name });
  if (r.ok) toast(`Deleted "${name}".`);
};

// ---------- knowledge ----------
const fmtBytes = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
const fmtTokens = (n) => `~${n.toLocaleString()} tokens`;

function renderKnowledge(k) {
  if (!k) return;
  const ul = $("knList");
  ul.innerHTML = "";
  if (!k.entries.length) {
    ul.innerHTML = '<li class="none">No files yet. Add a .md or .txt file, or a folder of them.</li>';
  }
  for (const entry of k.entries) {
    const li = el("li", { class: "kn-entry" });
    const name = el("span", { class: "kn-name", dir: "ltr", title: entry.path, text: entry.path });
    const remove = el("button", {
      type: "button", class: "kn-remove", title: "Remove from knowledge", text: "\u2715",
      onclick: () => api("settings", { knowledge_files: (S.settings.knowledge_files || []).filter((p) => p !== entry.path) }),
    });
    li.append(el("div", { class: "kn-path" }, name, remove));
    const line = (cls, text) => li.append(el("div", { class: cls, text }));
    if (entry.error) line("kn-err", entry.error);
    for (const f of entry.files) {
      const prefix = entry.kind === "folder" ? `${f.name} \u00b7 ` : "";
      if (f.skipped) line("kn-file skipped", `${prefix}${f.skipped}`);
      else line("kn-file", `${prefix}${fmtBytes(f.bytes)} \u00b7 ${fmtTokens(f.tokens)}` +
        (f.dropped ? ` \u00b7 ${f.dropped} secret-looking line(s) left out` : ""));
    }
    if (entry.ignored) line("kn-file", `${entry.ignored} other file(s) in this folder are not read (only .md and .txt)`);
    ul.appendChild(li);
  }
  const t = k.total;
  const total = $("knTotal");
  total.className = `kn-total ${k.state}`;
  total.textContent = (t.files ? `Total: ${t.files} file${t.files === 1 ? "" : "s"} \u00b7 ${fmtBytes(t.bytes)} \u00b7 ${fmtTokens(t.tokens)}` : "") +
    (t.files && k.message ? " \u2014 " : "") + (k.message || "");
}

async function addKnowledgePath(path) {
  path = path.trim().replace(/^"+|"+$/g, "");
  if (!path) return false;
  const paths = [...(S.settings.knowledge_files || [])];
  if (!paths.includes(path)) paths.push(path);
  const r = await api("settings", { knowledge_files: paths });
  return !!r.ok;
}

async function pickKnowledge(kind) {
  const button = kind === "folder" ? $("knPickFolder") : $("knPickFiles");
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Choosing...";
  const r = await api("pick", { kind });
  button.disabled = false;
  button.textContent = label;
  if (!r.ok || r.cancelled) return;
  toast(r.added?.length ? `Added ${r.added.length} item(s) to the knowledge.` : "That was already in the list.");
}

$("knPickFiles").onclick = () => pickKnowledge("files");
$("knPickFolder").onclick = () => pickKnowledge("folder");
$("knAdd").onclick = async () => { if (await addKnowledgePath($("knPath").value)) $("knPath").value = ""; };
$("knPath").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); $("knAdd").click(); }
});
$("knReload").onclick = async () => {
  const r = await api("knowledge", { reload: true });
  if (r.ok) toast("Knowledge reloaded.");
};

// ---------- settings, built from the schema the app sends ----------
// A group or field can be limited to some meeting-text sources, so the dialog changes with that choice.
const visibleFor = (item, source) => !item.sources || item.sources.includes(source);
const fieldLabel = (f, source) => (f.label_by_source && f.label_by_source[source]) || f.label || f.key;
const fieldHelp = (f, source) => (f.help_by_source && f.help_by_source[source]) || f.help || "";

function deviceOptions(kind) {
  const list = (S.devices && S.devices[kind]) || [];
  const def = list.find((d) => d.is_default);
  return { list, defaultLabel: def ? `Windows default (${def.label})` : "Windows default" };
}

function renderField(field, source) {
  const value = S.draft[field.key];
  const help = fieldHelp(field, source);
  const label = fieldLabel(field, source);
  const set = (v) => { S.draft[field.key] = v; };

  if (field.type === "bool") {
    const input = el("input", { type: "checkbox", onchange: (e) => set(e.target.checked) });
    input.checked = !!value;
    const wrap = el("div", { class: "field" }, el("label", { class: "check" }, input, el("span", { text: label })));
    if (help) wrap.append(el("p", { class: "help", text: help }));
    return wrap;
  }

  let control;
  if (field.type === "choice") {
    control = el("select", {
      onchange: (e) => { set(e.target.value); if (field.key === "transcription") renderSettings(); },
    });
    for (const opt of field.options || []) control.append(el("option", { value: opt.value, text: opt.label }));
    control.value = value ?? "";
  } else if (field.type === "device") {
    const { list, defaultLabel } = deviceOptions(field.device_kind);
    control = el("select", { onchange: (e) => set(e.target.value) });
    control.append(el("option", { value: "", text: S.devices ? defaultLabel : "Loading devices..." }));
    for (const d of list) control.append(el("option", { value: d.label, text: d.label }));
    if (value && !list.some((d) => d.label === value)) {
      control.append(el("option", { value, text: `${value} (not connected)` }));
    }
    control.value = value || "";
  } else if (field.type === "int") {
    const input = el("input", {
      type: "number", min: field.min, max: field.max, step: field.step || 1,
      oninput: (e) => set(Number(e.target.value)),
    });
    input.value = value ?? "";
    control = field.suffix ? el("div", { class: "withsuffix" }, input, el("span", { text: field.suffix })) : input;
  } else if (field.type === "list") {
    control = el("input", { dir: "auto", placeholder: field.placeholder || "", oninput: (e) => set(e.target.value) });
    control.value = Array.isArray(value) ? value.join(", ") : value ?? "";
  } else if (field.type === "textarea") {
    control = el("textarea", { rows: 2, dir: "auto", placeholder: field.placeholder || "", oninput: (e) => set(e.target.value) });
    control.value = value ?? "";
  } else {
    control = el("input", { dir: "auto", placeholder: field.placeholder || "", oninput: (e) => set(e.target.value) });
    control.value = value ?? "";
  }

  const wrap = el("label", { class: "field" }, el("span", { class: "flabel", text: label }), control);
  if (help) wrap.append(el("p", { class: "help", text: help }));
  return wrap;
}

// What the chosen source is, what it needs, and whether it would work right now.
function renderSourceBox(source) {
  const info = sourceById(source);
  const box = el("div", { class: "sourcebox" });
  if (info) {
    box.append(el("p", { class: "sdesc", text: info.summary }));
    const facts = el("dl", { class: "facts" });
    for (const [key, label] of [["cost", "Cost"], ["works_with", "Works with"], ["needs", "You need"], ["best_for", "Best for"]]) {
      facts.append(el("dt", { text: label }), el("dd", { text: info[key] }));
    }
    box.append(facts);
    if (info.names === false) {
      box.append(el("p", { class: "help", text: "This source does not know who is speaking, so everyone else shows as Others." }));
    }
  }
  box.append(el("div", { class: "row" }, el("button", {
    class: "btn small", type: "button", id: "btnCheck",
    text: "Check if it is ready now", onclick: () => runCheck(source),
  })));
  const result = el("div", { class: "check-result", id: "checkResult" });
  if (S.check && S.check.source === source) renderCheck(result, S.check.result);
  box.append(result);
  return box;
}

const CHECK_WORDS = { ready: "Ready", action: "One step left", blocked: "Not available", unknown: "Could not check" };

function renderCheck(box, check) {
  if (!box) return;
  box.innerHTML = "";
  box.className = `check-result ${check.state}`;
  box.append(el("div", { class: "cr-head" },
    el("span", { class: "pill", text: CHECK_WORDS[check.state] || check.state }),
    el("span", { class: "cr-title", text: check.headline }),
  ));
  if (check.detail) box.append(el("p", { class: "cr-detail", text: check.detail }));
  if (check.steps?.length) {
    const ol = el("ol", { class: "cr-steps" });
    for (const step of check.steps) ol.append(el("li", { text: step }));
    box.append(ol);
  }
}

async function runCheck(source, automatic = false) {
  // One automatic check per source; the button always asks again.
  if (automatic && S.check && S.check.source === source) return;
  const button = $("btnCheck");
  if (button) { button.disabled = true; button.textContent = "Checking..."; }
  const r = await api("check_source", { source });
  if (button) { button.disabled = false; button.textContent = "Check again"; }
  if (!r.ok) return;
  S.check = { source, result: r.check };
  if (chosenSource() === source) renderCheck($("checkResult"), r.check);
}

function renderKeysTab() {
  const box = el("div", {});
  for (const key of S.apiKeys) {
    const input = el("input", {
      type: key.secret ? "password" : "text",
      placeholder: key.set && key.secret ? key.masked : key.placeholder,
      autocomplete: "off", spellcheck: "false", dir: "ltr",
      oninput: (e) => { S.keyDraft[key.name] = e.target.value; },
    });
    if (!key.secret && key.set) input.value = key.masked;
    const field = el("label", { class: "field" },
      el("span", { class: "flabel" },
        el("span", { text: key.label }),
        el("span", { class: `pill ${key.set ? "ok" : "none"}`, text: key.set ? "saved" : "not set" }),
      ),
      input,
      el("p", { class: "help", text: key.help }),
    );
    if (key.from_env) {
      field.append(el("p", { class: "help", text: "This one currently comes from a Windows environment variable." }));
    }
    box.append(field);
  }
  box.append(el("div", { class: "row" },
    el("button", { class: "btn small", type: "button", id: "btnTestKey", text: "Save and test the Claude key", onclick: testKey }),
    el("span", { class: "hint", id: "keyTest" }),
  ));
  box.append(el("p", {
    class: "help",
    text: "Keys are written to the .env file in the app folder. They stay on this PC, apart from the service they belong to.",
  }));
  return box;
}

async function testKey() {
  const button = $("btnTestKey");
  const out = $("keyTest");
  if (Object.keys(S.keyDraft).length) {
    const saved = await api("keys", S.keyDraft);
    if (!saved.ok) return;
    S.keyDraft = {};
  }
  button.disabled = true;
  out.className = "hint";
  out.textContent = "Asking Claude...";
  const r = await api("test_key");
  button.disabled = false;
  out.className = r.ok ? "hint ok" : "hint bad";
  out.textContent = r.ok ? `It works: ${r.model} replied.` : (r.error || "Failed.");
}

function renderMoreTab() {
  const box = el("div", { class: "more" });
  const group = (title, buttons) => {
    if (title) box.append(el("h3", { text: title }));
    box.append(el("div", { class: "morerow" }, buttons.map(([text, fn, hint]) =>
      el("button", { class: "btn", type: "button", text, title: hint || "", onclick: fn }))));
  };
  group("This meeting", [
    ["New meeting", async () => {
      if (!confirm("Start a new meeting? The current transcript is saved first.")) return;
      $("settingsDlg").close();
      await api("new_meeting");
    }, "Clears the transcript, the notes and the suggestions"],
    ["Saved meetings", () => api("open", { target: "sessions" }), "Opens the sessions folder"],
  ]);
  group("This app", [
    ["Setup guide", () => openWizard(0)],
    ["Give it to someone", openShare, "Makes a zip with nothing personal in it"],
    ["App folder", () => api("open", { target: "folder" })],
    ["Read me", () => api("open", { target: "readme" })],
  ]);
  group("", [
    ["Quit the app", async () => {
      if (!confirm("Quit Meeting Assistant? The transcript is saved first.")) return;
      $("settingsDlg").close();
      await api("quit");
      document.body.textContent = "";
      document.body.append(el("main", {}, el("div", { class: "card" },
        el("h2", { text: "Meeting Assistant has stopped" }),
        el("p", { text: "You can close this window. Run start.bat to open it again." }),
      )));
      setTimeout(() => window.close(), 400);
    }],
  ]);
  return box;
}

function renderSettings() {
  const source = chosenSource();
  const tabsBox = $("settingsTabs");
  tabsBox.innerHTML = "";
  for (const tab of S.schema.tabs) {
    tabsBox.append(el("button", {
      type: "button", class: `tab${tab.id === S.tab ? " on" : ""}`, text: tab.title,
      onclick: () => { S.tab = tab.id; renderSettings(); },
    }));
  }
  const tab = S.schema.tabs.find((t) => t.id === S.tab) || S.schema.tabs[0];
  $("tabHelp").textContent = tab?.help || "";
  $("tabHelp").hidden = !tab?.help;

  const body = $("settingsBody");
  body.innerHTML = "";
  let hasAdvanced = false;

  if (S.tab === "keys") {
    body.append(renderKeysTab());
  } else if (S.tab === "more") {
    body.append(renderMoreTab());
  } else {
    for (const group of S.schema.groups.filter((g) => g.tab === S.tab && visibleFor(g, source))) {
      const fields = S.schema.fields.filter((f) => f.group === group.id && visibleFor(f, source));
      hasAdvanced = hasAdvanced || fields.some((f) => f.advanced);
      const shown = fields.filter((f) => S.advanced || !f.advanced);
      if (!shown.length && group.id !== "source") continue;
      const set = el("fieldset", {}, el("legend", { text: group.title }));
      if (group.help) set.append(el("p", { class: "help", text: group.help }));
      for (const field of shown) set.append(renderField(field, source));
      if (group.id === "source") set.append(renderSourceBox(source));
      body.append(set);
    }
  }

  $("advRow").hidden = !hasAdvanced;
  $("showAdvanced").checked = S.advanced;
  $("settingsButtons").hidden = S.tab === "more";
  if (S.tab === "text") runCheck(source, true);
}

async function openSettings(tab = "text") {
  S.tab = tab;
  S.draft = { ...S.settings };
  S.keyDraft = {};
  S.check = null; // ask again each time the dialog opens; the PC may have changed
  renderSettings();
  if (!$("settingsDlg").open) $("settingsDlg").showModal();
  if (!S.devices) {
    const d = await api("devices");
    if (d.ok) {
      S.devices = { speakers: d.speakers, mics: d.mics };
      if ($("settingsDlg").open) renderSettings();
    }
  }
}

$("showAdvanced").addEventListener("change", (e) => { S.advanced = e.target.checked; renderSettings(); });
$("btnGuide").onclick = () => openWizard(0);

$("settingsForm").addEventListener("submit", async (e) => {
  if (e.submitter?.value !== "save") { S.keyDraft = {}; return; } // Close
  e.preventDefault();
  const keys = Object.keys(S.keyDraft).length ? await api("keys", S.keyDraft) : { ok: true, changed: [] };
  if (!keys.ok) return;
  S.keyDraft = {};
  const payload = {};
  for (const field of S.schema.fields) payload[field.key] = S.draft[field.key];
  const r = await api("settings", payload);
  if (!r.ok) return;
  const changed = (r.changed?.length || 0) + (keys.changed?.length || 0);
  $("settingsDlg").close();
  toast(changed ? "Settings saved." : "No changes.");
});

// ---------- setup guide ----------
let wizStep = 0;

const WIZ = [
  {
    title: "Welcome",
    build: () => {
      const box = el("div", {});
      box.append(el("p", {
        text: "This window sits next to your meeting, follows what is said, and suggests what you could say or ask. "
            + "Three short steps and you are ready.",
      }));
      const name = el("input", { id: "wizName", dir: "auto", placeholder: "First name is enough" });
      const role = el("input", { id: "wizRole", dir: "auto", placeholder: "e.g. IT lead for the app" });
      name.value = S.settings.my_name || "";
      role.value = S.settings.my_role || "";
      box.append(el("div", { class: "two" },
        el("label", { class: "field" }, el("span", { class: "flabel", text: "Your name, as it shows in the meeting" }), name),
        el("label", { class: "field" }, el("span", { class: "flabel", text: "Your role" }), role),
      ));
      box.append(el("p", {
        class: "help",
        text: "Your name lets the app mark your own lines as Me, so Claude knows which answers are already yours.",
      }));
      return box;
    },
    save: () => api("settings", { my_name: $("wizName").value, my_role: $("wizRole").value }),
  },
  {
    title: "Your Claude key",
    build: () => {
      const box = el("div", {});
      const have = (S.apiKeys.find((k) => k.name === "ANTHROPIC_API_KEY") || {}).set;
      box.append(el("p", {
        text: have
          ? "A Claude key is already saved on this PC. You can replace it here, or just continue."
          : "The suggestions come from Claude, so the app needs your own API key. You pay Anthropic per use: "
            + "a busy one-hour meeting costs roughly one to three dollars with the best model, a few cents with the cheapest.",
      }));
      const ol = el("ol", { class: "cr-steps" });
      for (const step of [
        "Open console.anthropic.com, sign in, and add billing.",
        "Go to Settings > API keys and create a key.",
        "Copy it (it starts with sk-ant-) and paste it below.",
      ]) ol.append(el("li", { text: step }));
      box.append(ol);
      box.append(el("label", { class: "field" },
        el("span", { class: "flabel", text: "Claude API key" }),
        el("input", {
          type: "password", id: "wizKey", dir: "ltr", autocomplete: "off", spellcheck: "false",
          placeholder: have ? "leave empty to keep the saved key" : "sk-ant-...",
        }),
      ));
      box.append(el("div", { class: "row" },
        el("button", { class: "btn small", type: "button", id: "wizTest", text: "Save and test", onclick: wizTestKey }),
        el("span", { class: "hint", id: "wizKeyOut" }),
      ));
      return box;
    },
    save: async () => {
      const value = $("wizKey").value.trim();
      if (value) await api("keys", { ANTHROPIC_API_KEY: value });
    },
  },
  {
    title: "Where the words come from",
    build: () => {
      const box = el("div", {});
      box.append(el("p", { text: "Pick how the app gets the meeting text. You can change this any time in Settings." }));
      const list = el("div", { class: "cards" });
      for (const source of S.sources) {
        list.append(el("button", {
          type: "button", class: `scard${chosenSource() === source.id ? " on" : ""}`,
          onclick: () => { S.draft.transcription = source.id; renderWizard(); },
        },
          el("div", { class: "scard-head" }, el("b", { text: source.name }), el("span", { class: "pill", text: source.cost })),
          el("p", { text: source.best_for }),
          el("p", { class: "help", text: `You need: ${source.needs}` }),
        ));
      }
      box.append(list);
      box.append(el("div", { class: "row" },
        el("button", { class: "btn small", type: "button", id: "btnCheck", text: "Check this one now", onclick: () => runCheck(chosenSource()) }),
      ));
      const result = el("div", { class: "check-result", id: "checkResult" });
      if (S.check && S.check.source === chosenSource()) renderCheck(result, S.check.result);
      box.append(result);
      return box;
    },
    save: () => api("settings", { transcription: chosenSource() }),
  },
  {
    title: "You are ready",
    build: () => {
      const box = el("div", {});
      const source = sourceById(chosenSource());
      box.append(el("p", { text: "In the meeting, do this:" }));
      const ol = el("ol", { class: "cr-steps" });
      for (const step of [
        ...(source?.steps || []),
        "Fill in Meeting setup: the agenda and the facts you may need. Claude builds its answers from those.",
        "Press Start listening, and read the suggestions while you listen.",
        "At the end press Summary. The transcript is saved under Settings > More > Saved meetings.",
      ]) ol.append(el("li", { text: step }));
      box.append(ol);
      box.append(el("p", {
        class: "help",
        text: "The meeting text goes to the Claude API. Tell the other participants you use an AI assistant, "
            + "and follow your company's policy.",
      }));
      return box;
    },
    save: () => Promise.resolve(),
  },
];

async function wizTestKey() {
  const out = $("wizKeyOut");
  const value = $("wizKey").value.trim();
  if (value) {
    const saved = await api("keys", { ANTHROPIC_API_KEY: value });
    if (!saved.ok) return;
  }
  out.className = "hint";
  out.textContent = "Asking Claude...";
  const r = await api("test_key");
  out.className = r.ok ? "hint ok" : "hint bad";
  out.textContent = r.ok ? "The key works." : (r.error || "Failed.");
}

function renderWizard() {
  const step = WIZ[wizStep];
  $("wizTitle").textContent = step.title;
  $("wizSteps").textContent = `Step ${wizStep + 1} of ${WIZ.length}`;
  const body = $("wizBody");
  body.innerHTML = "";
  body.append(step.build());
  $("wizBack").hidden = wizStep === 0;
  $("wizNext").textContent = wizStep === WIZ.length - 1 ? "Done" : "Next";
  $("wizSkip").textContent = wizStep === WIZ.length - 1 ? "Close" : "Skip for now";
}

function openWizard(step = 0) {
  wizStep = step;
  S.draft = { ...S.settings };
  if ($("settingsDlg").open) $("settingsDlg").close();
  renderWizard();
  if (!$("wizardDlg").open) $("wizardDlg").showModal();
}

$("wizNext").onclick = async () => {
  await WIZ[wizStep].save();
  if (wizStep === WIZ.length - 1) {
    $("wizardDlg").close();
    toast("All set. Press Start listening when the meeting begins.");
    return;
  }
  wizStep += 1;
  renderWizard();
};
$("wizBack").onclick = () => { wizStep = Math.max(0, wizStep - 1); renderWizard(); };
$("wizSkip").onclick = () => $("wizardDlg").close();

// ---------- give the app to someone ----------
function openShare() {
  if ($("settingsDlg").open) $("settingsDlg").close();
  const body = $("shareBody");
  body.innerHTML = "";
  body.append(el("p", { text: "This makes a zip of the app that you can send to anyone. Your own things stay here:" }));
  const ul = el("ul", {});
  for (const item of ["your Claude and Azure keys", "your name, role and meeting notes", "your saved setups",
    "your saved meetings", "your reference files in the knowledge folder"]) ul.append(el("li", { text: item }));
  body.append(ul);
  body.append(el("label", { class: "check" },
    el("input", { type: "checkbox", id: "shareKnowledge" }),
    el("span", { text: "Include my knowledge folder too (only if those files are meant for them)" }),
  ));
  $("shareMake").hidden = false;
  $("shareDlg").showModal();
}

$("shareClose").onclick = () => $("shareDlg").close();
$("shareMake").onclick = async () => {
  const include = !!$("shareKnowledge")?.checked;
  const button = $("shareMake");
  button.disabled = true;
  button.textContent = "Making the zip...";
  const r = await api("share", { include_knowledge: include });
  button.disabled = false;
  button.textContent = "Make the zip";
  if (!r.ok) return;
  const info = r.share;
  const body = $("shareBody");
  body.innerHTML = "";
  body.append(el("p", {}, el("b", { text: "Done. " }), el("span", { text: `${info.files} files, ${fmtBytes(info.bytes)}.` })));
  body.append(el("p", { class: "path", dir: "ltr", text: info.path }));
  body.append(el("p", { text: "Left out:" }));
  const left = el("ul", {});
  for (const item of info.left_out) left.append(el("li", { text: item }));
  body.append(left);
  body.append(el("p", { text: "What they do next:" }));
  const next = el("ol", { class: "cr-steps" });
  for (const step of info.next_steps) next.append(el("li", { text: step }));
  body.append(next);
  body.append(el("div", { class: "row" },
    el("button", { class: "btn small", type: "button", text: "Copy the path", onclick: () => copy(info.path) }),
    el("button", { class: "btn small", type: "button", text: "Open the folder", onclick: () => api("open", { target: "folder" }) }),
  ));
  button.hidden = true;
};

// ---------- help ----------
const HELP = `## In a meeting

1. Fill in **Meeting setup**: your name as it shows in the meeting, your role, and the agenda and facts you may need.
2. Give the app something to read: start the Teams transcript, or open Windows Live Captions. Settings shows what your source needs and checks it for you.
3. Press **Start listening**.
4. Read the cards. **They asked you** is a reply you could say; **You could ask** are questions that move the meeting on. Click either one to copy it.
5. Press **Summary** at the end.

## Keyboard

- **Ctrl + Enter** - suggest now
- **Ctrl + K** - jump to the Ask box
- **Ctrl + F** - find in the transcript
- **Ctrl + S** - write the summary
- **Ctrl + L** - start or stop listening
- **Ctrl + ,** - settings
- **F1** - this page
- **Esc** - close a dialog

## Good to know

- Hover over the suggestion card to stop it changing while you read it.
- **Saved setups** keep the role, notes and knowledge files of a meeting you hold again.
- **Knowledge** files (.md / .txt) let Claude answer detailed questions about your project. Facts in the meeting notes win over the files, because they are newer.
- **Screen: on** describes what someone shares in the Teams meeting, for about a cent each time.
- The figure at the bottom is an estimate of what this meeting has cost so far. Fewer calls cost less: raise **Suggest at most every** in Settings.
- Everything stays on this PC except the meeting text, which goes to the Claude API. Tell the other participants.`;

$("btnHelp").onclick = () => {
  $("helpBody").innerHTML = `<div class="md">${md(HELP)}</div>`;
  $("helpDlg").showModal();
};

// ---------- quick asks ----------
const QUICK_ASKS = [
  ["Catch me up", "I joined late or lost the thread. What has been said so far, in a few bullets?"],
  ["Action items", "List every action item so far: who, what, and by when."],
  ["Decisions", "What has been decided so far, and what is still open?"],
  ["My turn", "Based on the last few minutes, what should I say or ask right now?"],
];

for (const [label, question] of QUICK_ASKS) {
  $("quickAsks").append(el("button", {
    class: "chip", type: "button", text: label, title: question,
    onclick: () => { $("askInput").value = question; $("askForm").requestSubmit(); },
  }));
}

// ---------- buttons ----------
$("btnListen").onclick = async () => {
  const btn = $("btnListen");
  btn.disabled = true;
  await api(S.status.listening ? "stop" : "start");
  btn.disabled = false;
};
$("btnMic").onclick = () => api("mic", { on: !S.status.mic_on });
$("btnPin").onclick = async () => {
  const r = await api("topmost", { on: !S.status.topmost });
  if (r.ok && !r.found) toast("Pinning works in the app window that start.bat opens.");
};
$("btnSettings").onclick = () => openSettings();
$("btnSuggest").onclick = () => api("suggest");
$("btnAuto").onclick = () => api("auto", { on: !S.status.auto });
$("btnScreen").onclick = () => api("screen", { on: !S.status.watch_screen });
$("prevSug").onclick = () => { if (S.idx > 0) { S.idx -= 1; S.follow = false; renderSuggestion(); } };
$("nextSug").onclick = () => {
  if (S.idx < S.suggestions.length - 1) {
    S.idx += 1;
    if (S.idx === S.suggestions.length - 1) { S.follow = true; S.pending = false; }
    renderSuggestion();
  }
};
$("newBadge").onclick = showLatest;
$("answer").onclick = () => copy($("answer").textContent);
const card = $("suggestCard");
card.addEventListener("mouseenter", () => { S.hovering = true; });
card.addEventListener("mouseleave", () => {
  S.hovering = false;
  if (S.pending && S.follow) showLatest();
});

async function writeSummary() {
  $("summaryBody").innerHTML = '<p class="hint">Writing the summary...</p>';
  if (!$("summaryDlg").open) $("summaryDlg").showModal();
  const r = await api("summary");
  $("summaryBody").dataset.raw = r.ok ? r.text : "";
  $("summaryBody").innerHTML = r.ok ? `<div class="md">${md(r.text)}</div>` : `<p class="hint">${esc(r.error || "Failed.")}</p>`;
}
$("btnSummary").onclick = writeSummary;
$("copySummary").onclick = () => copy($("summaryBody").dataset.raw || $("summaryBody").innerText);
$("openMeetingFile").onclick = () => api("open", { target: "meeting" });

$("askForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("askInput");
  const question = input.value.trim();
  if (!question) return;
  input.value = "";
  const item = el("div", { class: "qa" },
    el("div", { class: "q", dir: "auto", text: question }),
    el("div", { class: "a wait", text: "Thinking..." }),
  );
  $("answers").prepend(item);
  while ($("answers").children.length > 8) $("answers").lastChild.remove();
  const r = await api("ask", { question });
  const a = item.querySelector(".a");
  a.classList.remove("wait");
  if (r.ok) {
    a.classList.add("md");
    a.innerHTML = md(r.text);
  } else {
    a.classList.add("err");
    a.textContent = r.error || "Failed.";
  }
});

// ---------- keyboard ----------
document.addEventListener("keydown", (e) => {
  if (e.key === "F1") { e.preventDefault(); return void $("btnHelp").click(); }
  if (!e.ctrlKey || e.altKey || e.metaKey) return;
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
  switch (e.key.toLowerCase()) {
    case "enter": e.preventDefault(); return void api("suggest");
    case "k": e.preventDefault(); return void $("askInput").focus();
    case "f": e.preventDefault(); $("findInput").focus(); return void $("findInput").select();
    case "s": e.preventDefault(); return void writeSummary();
    case ",": e.preventDefault(); return void openSettings();
    case "l":
      if (typing) return;
      e.preventDefault();
      return void $("btnListen").click();
  }
});

connect();

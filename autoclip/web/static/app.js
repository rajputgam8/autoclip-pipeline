const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  sourceMode: "url",
  uploadPath: null,
  uploadName: null,
  jobId: null,
  polling: null,
  clipsSig: "",
  logsCount: -1,
};

const api = async (path, opts = {}) => {
  const res = await fetch(path, opts);
  const ct = res.headers.get("content-type") || "";
  const body = ct.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = body && body.detail ? body.detail : body || res.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
};

const escapeHtml = (str) =>
  String(str).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

const bytes = (n) => {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(n) / Math.log(1024));
  return `${(n / Math.pow(1024, i)).toFixed(i ? 1 : 0)} ${units[i]}`;
};

/* ------------------------------------------------------------------ health */
async function loadHealth() {
  try {
    const h = await api("/api/health");
    const chips = [];
    chips.push(chip(h.ffmpeg && h.ffprobe ? "ok" : "warn", h.ffmpeg && h.ffprobe ? "ffmpeg ready" : "ffmpeg missing"));
    const engines = h.engines || {};
    const active = Object.keys(engines).filter((k) => engines[k]);
    chips.push(chip(engines.clipsai ? "ok" : "warn", engines.clipsai ? "ClipsAI" : engines.whisper ? "Whisper" : "Fixed engine"));
    chips.push(chip(h.postiz_configured ? "ok" : "warn", h.postiz_configured ? "Postiz connected" : "Postiz dry-run"));
    $("#health").innerHTML = chips.join("");

    const presetSel = $("#preset");
    presetSel.innerHTML = (h.presets || ["pop"]).map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
    if (h.default_preset) presetSel.value = h.default_preset;

    if (h.default_max_clips) $("#max-clips").value = h.default_max_clips;
    if (h.default_min_seconds) $("#min-seconds").value = h.default_min_seconds;
    if (h.default_max_seconds) $("#max-seconds").value = h.default_max_seconds;

    const engineSel = $("#engine");
    Array.from(engineSel.options).forEach((opt) => {
      if (opt.value === "clipsai" && !engines.clipsai) { opt.textContent += " — not installed"; }
      if (opt.value === "whisper" && !engines.whisper) { opt.textContent += " — not installed"; }
    });
  } catch (err) {
    $("#health").innerHTML = chip("warn", "environment check failed");
  }
}

const chip = (type, text) => `<span class="chip ${type}">${escapeHtml(text)}</span>`;

/* -------------------------------------------------------------------- tabs */
function initTabs() {
  $$(".tab[data-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      $$(".tab[data-tab]").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.sourceMode = tab.dataset.tab;
      $("#tab-url").classList.toggle("hidden", state.sourceMode !== "url");
      $("#tab-upload").classList.toggle("hidden", state.sourceMode !== "upload");
    });
  });
  $$(".tab[data-rtab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      $$(".tab[data-rtab]").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      $("#rtab-clips").classList.toggle("hidden", tab.dataset.rtab !== "clips");
      $("#rtab-logs").classList.toggle("hidden", tab.dataset.rtab !== "logs");
    });
  });
}

/* ------------------------------------------------------------------ upload */
function initUpload() {
  const input = $("#file-input");
  const dz = $("#dropzone");
  const label = $("#dz-file");

  const choose = () => input.click();
  dz.addEventListener("click", (e) => { if (e.target !== input) choose(); });
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    if (e.dataTransfer.files.length) uploadFile(e.dataTransfer.files[0]);
  });
  input.addEventListener("change", () => { if (input.files.length) uploadFile(input.files[0]); });

  async function uploadFile(file) {
    label.textContent = `Uploading ${file.name}…`;
    const bar = $("#upload-progress");
    bar.classList.remove("hidden");
    const fill = bar.querySelector(".bar");
    fill.style.width = "25%";

    const fd = new FormData();
    fd.append("file", file);
    try {
      fill.style.width = "65%";
      const res = await api("/api/upload", { method: "POST", body: fd });
      fill.style.width = "100%";
      state.uploadPath = res.path;
      state.uploadName = res.name;
      label.textContent = `${res.name} · ${bytes(res.size)}`;
      $("#form-error").classList.add("hidden");
    } catch (err) {
      label.textContent = "Upload failed";
      showError(err.message);
    } finally {
      setTimeout(() => { bar.classList.add("hidden"); fill.style.width = "0"; }, 600);
    }
  }
}

/* ------------------------------------------------------------------- start */
function showError(msg) {
  const box = $("#form-error");
  box.textContent = msg;
  box.classList.remove("hidden");
}

function collectParams() {
  const platforms = $$("#platforms input:checked").map((i) => i.value);
  return {
    engine: $("#engine").value,
    caption_preset: $("#preset").value,
    max_clips: parseInt($("#max-clips").value, 10) || 3,
    min_seconds: parseInt($("#min-seconds").value, 10) || 20,
    max_seconds: parseInt($("#max-seconds").value, 10) || 90,
    fit_mode: $("#fit-mode").value,
    post_type: $("#post-type").value,
    burn_captions: $("#burn-captions").checked,
    dry_run: $("#dry-run").checked,
    platforms: platforms.length ? platforms : ["youtube"],
  };
}

function setBusy(busy) {
  const btn = $("#start-btn");
  btn.disabled = busy;
  btn.querySelector(".spinner").classList.toggle("hidden", !busy);
  btn.querySelector(".btn-label").textContent = busy ? "Working…" : "Start clipping";
}

async function startJob() {
  $("#form-error").classList.add("hidden");
  let source;
  if (state.sourceMode === "upload") {
    if (!state.uploadPath) return showError("Choose a video file to upload first.");
    source = state.uploadPath;
  } else {
    source = $("#source-url").value.trim();
    if (!source) return showError("Paste a video URL first.");
  }

  const params = collectParams();
  if (params.min_seconds > params.max_seconds) return showError("Min seconds must be ≤ max seconds.");

  setBusy(true);
  try {
    const job = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source, ...params }),
    });
    state.jobId = job.id;
    state.clipsSig = "";
    state.logsCount = -1;
    $$(".tab[data-rtab]").forEach((t) => t.classList.toggle("active", t.dataset.rtab === "clips"));
    $("#rtab-clips").classList.remove("hidden");
    $("#rtab-logs").classList.add("hidden");
    renderJob(job);
    startPolling();
    refreshHistory();
  } catch (err) {
    showError(err.message);
  } finally {
    setBusy(false);
  }
}

/* ------------------------------------------------------------------ polling */
function startPolling() {
  stopPolling();
  state.polling = setInterval(pollJob, 1400);
}

function stopPolling() {
  if (state.polling) clearInterval(state.polling);
  state.polling = null;
}

async function pollJob() {
  if (!state.jobId) return;
  try {
    const job = await api(`/api/jobs/${state.jobId}`);
    renderJob(job);
    if (job.status === "done" || job.status === "error") {
      stopPolling();
      refreshHistory();
    }
  } catch (err) {
    stopPolling();
  }
}

/* ------------------------------------------------------------------ render */
let emptyShown = true;

function renderJob(job) {
  $("#empty-state").classList.add("hidden");
  $("#job-view").classList.remove("hidden");
  emptyShown = false;

  const badge = $("#status-badge");
  badge.textContent = job.status;
  badge.className = `badge ${job.status}`;

  $("#stage-label").textContent = job.stage || job.status;
  const pct = Math.max(0, Math.min(100, job.progress || 0));
  $("#progress-label").textContent = `${pct}%`;
  $("#progress-bar").style.width = `${pct}%`;

  const s = job.stats || {};
  const chips = [
    ["clips", s.rendered ?? job.rendered ?? 0],
    ["downloaded", s.downloaded ?? 0],
    ["published", s.published ?? 0],
    ["skipped", s.skipped ?? 0],
  ];
  if (job.status === "error") chips.push(["error", "yes"]);
  $("#stats").innerHTML = chips
    .map(([k, v]) => `<span class="stat">${escapeHtml(k)}: <b>${escapeHtml(v)}</b></span>`)
    .join("");

  if (job.error && job.status === "error") {
    $("#stats").innerHTML += `<span class="stat" style="color:#ff9aa6;border-color:rgba(255,92,108,.4)">${escapeHtml(job.error)}</span>`;
  }

  renderClips(job);
  renderLogs(job);
}

function renderClips(job) {
  const clips = job.clips || [];
  const sig = clips.map((c) => c.id).join(",");
  if (sig === state.clipsSig) {
    $("#clips-empty").classList.toggle("hidden", clips.length > 0);
    return;
  }
  state.clipsSig = sig;

  const wrap = $("#clips");
  wrap.innerHTML = clips
    .map((c, i) => {
      const dur = c.end != null && c.start != null ? (c.end - c.start).toFixed(1) : "?";
      const poster = c.thumbnail_url ? ` poster="${escapeHtml(c.thumbnail_url)}"` : "";
      return `
      <div class="clip-card">
        <video controls preload="metadata"${poster} src="${escapeHtml(c.video_url)}"></video>
        <div class="clip-body">
          <div class="clip-title">Clip ${String(i + 1).padStart(2, "0")} · ${dur}s</div>
          <div class="clip-sub">score ${c.score ?? "?"} · ${bytes(c.size)}</div>
          ${c.transcript ? `<div class="clip-transcript">${escapeHtml(c.transcript)}</div>` : ""}
          <div class="clip-actions">
            <a class="mini-btn" href="${escapeHtml(c.video_url)}" download>Download</a>
            ${c.thumbnail_url ? `<a class="mini-btn ghost" href="${escapeHtml(c.thumbnail_url)}" download target="_blank" title="Thumbnail">JPG</a>` : ""}
          </div>
        </div>
      </div>`;
    })
    .join("");
  $("#clips-empty").classList.toggle("hidden", clips.length > 0);
}

function renderLogs(job) {
  const logs = job.logs || [];
  if (logs.length === state.logsCount) return;
  state.logsCount = logs.length;
  const pre = $("#logs");
  const atBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
  pre.innerHTML = logs
    .map((l) => `<span class="l-${l.level}">${escapeHtml(l.message)}</span>`)
    .join("\n");
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

/* ----------------------------------------------------------------- history */
async function refreshHistory() {
  try {
    const jobs = await api("/api/jobs");
    const wrap = $("#history");
    if (!jobs.length) {
      wrap.innerHTML = `<p class="muted">No jobs yet.</p>`;
      return;
    }
    wrap.innerHTML = jobs.slice(0, 12)
      .map((j) => {
        const title = j.source_title || shortSource(j.source);
        const clips = (j.clips || []).length;
        return `
        <div class="history-item" data-id="${escapeHtml(j.id)}">
          <span class="history-dot ${escapeHtml(j.status)}"></span>
          <div class="history-main">
            <div class="history-title">${escapeHtml(title)}</div>
            <div class="history-sub">${escapeHtml(j.status)} · ${clips} clip(s) · ${escapeHtml((j.params?.engine) || "")}</div>
          </div>
          <button class="history-del" data-del="${escapeHtml(j.id)}" title="Delete">×</button>
        </div>`;
      })
      .join("");

    wrap.querySelectorAll(".history-item").forEach((item) => {
      item.addEventListener("click", (e) => {
        if (e.target.closest("[data-del]")) return;
        selectJob(item.dataset.id);
      });
    });
    wrap.querySelectorAll("[data-del]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        try {
          await api(`/api/jobs/${btn.dataset.del}`, { method: "DELETE" });
          if (state.jobId === btn.dataset.del) resetResult();
          refreshHistory();
        } catch (err) {
          /* ignore */
        }
      });
    });
  } catch (err) {
    /* ignore */
  }
}

async function selectJob(id) {
  try {
    const job = await api(`/api/jobs/${id}`);
    state.jobId = id;
    state.clipsSig = "";
    state.logsCount = -1;
    renderJob(job);
    if (job.status === "running" || job.status === "queued") startPolling();
    else stopPolling();
    $("#job-view").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showError(err.message);
  }
}

function resetResult() {
  state.jobId = null;
  state.clipsSig = "";
  state.logsCount = -1;
  $("#job-view").classList.add("hidden");
  $("#empty-state").classList.remove("hidden");
  const badge = $("#status-badge");
  badge.textContent = "idle";
  badge.className = "badge idle";
}

function shortSource(src) {
  if (!src) return "job";
  const parts = String(src).split("/");
  return parts[parts.length - 1] || src;
}

/* -------------------------------------------------------------------- init */
document.addEventListener("DOMContentLoaded", () => {
  initTabs();
  initUpload();
  loadHealth();
  refreshHistory();
  $("#start-btn").addEventListener("click", startJob);
});

"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const icons = {
  plus: '<path d="M12 5v14M5 12h14"/>',
  film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4m-4 6h4m10-6h4m-4 6h4"/>',
  sliders: '<path d="M4 7h5m4 0h7M4 17h9m4 0h3"/><circle cx="11" cy="7" r="2"/><circle cx="15" cy="17" r="2"/>',
  "chevron-right": '<path d="m9 5 7 7-7 7"/>',
  "chevron-down": '<path d="m6 9 6 6 6-6"/>',
  shield: '<path d="m12 3 8 3v6c0 4-5 7-8 9-3-2-8-5-8-9V6z"/><path d="m8 12 3 3 5-6"/>',
  save: '<path d="M5 3h12l4 4v14H3V3z"/><path d="M7 3v6h9V3M7 21v-8h10v8"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
  upload: '<path d="M12 16V3m-5 5 5-5 5 5M4 16v5h16v-5"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  play: '<path d="m8 4 12 8-12 8z"/>',
  pause: '<path d="M8 4v16M16 4v16"/>',
  "arrow-right": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
  rewind: '<path d="M4 5v14m15-14L8 12l11 7z"/>',
  file: '<path d="M14 3H5v18h14V8zM14 3v5h5M8 12h8m-8 4h6"/>',
  wave: '<path d="M3 10v4m4-7v10m5-14v18m5-14v10m4-7v4"/>',
  translate: '<path d="M3 5h11M8 3v2m-3 4c1 4 5 6 8 7M12 5c0 4-4 9-9 11m11 5 4-12 4 12m-7-4h6"/>',
  sparkles: '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5zM20 2v4m-2-2h4"/>',
  captions: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M6 10h4m3 0h5M6 14h7m3 0h2"/>',
  user: '<circle cx="12" cy="8" r="3"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
  "hard-drive": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="m3 14 3-9h12l3 9M7 16.5h.01M11 16.5h.01"/>',
  x: '<path d="m6 6 12 12M6 18 18 6"/>',
  cloud: '<path d="M7 19h11a4 4 0 0 0 1-8 7 7 0 0 0-13-3 5.5 5.5 0 0 0 1 11z"/>',
  package: '<path d="m3 7 9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/>',
  volume: '<path d="M3 9h4l5-5v16l-5-5H3zM16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'
};
function icon(name) { return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[name] || icons.file}</svg>`; }
function hydrateIcons(root = document) { $$("[data-icon]", root).forEach(el => { el.innerHTML = icon(el.dataset.icon); }); }
function esc(value) { return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }
function color(value) { return /^#[0-9a-f]{6}$/i.test(value || "") ? value : "#91a57e"; }
const state = { project: null, projects: [], settings: null, health: null, dirty: false, editVersion: 0, savePromise: null, autosave: null, polling: null, pollToken: 0, selected: null, busy: false, lastJob: "", audioId: null, switchToken: 0, authorizedVoices: new Map() };
const editor = { page: 0, timelineStart: 0, timelineEnd: 0, fullEditVersion: 0, edits: new Map(), cueTotals: null };
const SEGMENT_PAGE_SIZE = 40;
const cloudVoices = ["alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse"];
const speakerColors = ["#82956a", "#bda07b", "#7f9f9b", "#a490af", "#ad907e", "#8998b1"];
const actionLabels = { transcribe: "识别对白", translate: "翻译台词", synthesize: "生成配音", export: "导出作品", "chinese-movie": "生成中文版电影", clone: "创建授权音色", clone_voice: "创建授权音色", demo: "制作本地示例" };

async function api(path, options = {}) {
  const init = { ...options, headers: { ...options.headers } };
  if (init.body && !(init.body instanceof FormData)) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(init.body);
  }
  let response;
  try { response = await fetch(path, init); } catch { throw new Error("无法连接本地服务，请检查影译 Studio 服务是否正在运行。"); }
  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    const detail = data?.detail;
    const error = new Error(typeof detail === "string" ? detail : response.status === 409 ? "项目已更新或任务正在运行，请稍后重新加载项目。" : `操作未完成（HTTP ${response.status}）。`);
    error.status = response.status;
    throw error;
  }
  if (data === null) throw new Error("服务返回了无法识别的响应，请检查运行日志。");
  return data;
}
function toast(message, error = false) {
  const el = document.createElement("div");
  el.className = `toast${error ? " error" : ""}`;
  const text = document.createElement("span");
  text.textContent = message;
  el.append(text);
  const close = document.createElement("button");
  close.setAttribute("aria-label", "关闭提示");
  close.innerHTML = icon("x");
  close.addEventListener("click", () => el.remove());
  el.append(close);
  $("#toast-stack").append(el);
  setTimeout(() => el.remove(), error ? 12000 : 5000);
}
function time(ms, decimals = true) {
  ms = Math.max(0, Math.round(Number(ms) || 0));
  const h = Math.floor(ms / 3600000), m = Math.floor(ms / 60000) % 60, s = Math.floor(ms / 1000) % 60;
  return `${h ? String(h).padStart(2, "0") + ":" : ""}${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}${decimals ? "." + String(ms % 1000).padStart(3, "0") : ""}`;
}
function parseTime(value) {
  const clean = value.trim().replace(",", ".");
  if (!/^\d+(?::[0-5]?\d){0,2}(?:\.\d{1,3})?$/.test(clean)) return null;
  const parts = clean.split(":").map(Number);
  const ms = Math.round(parts.reduce((sum, part) => sum * 60 + part, 0) * 1000);
  return Number.isFinite(ms) ? ms : null;
}
function duration() { return Number(state.project?.media?.duration_ms) || Math.max(0, ...(state.project?.segments || []).map(s => s.end_ms)); }
function running() { return state.project?.job?.status === "running"; }
function locked() { return state.busy || running(); }
function speakerById(id) { return state.project?.speakers.find(s => s.id === id); }
function preferredVoice() { const voices = state.health?.system_voices || []; return voices.find(v => /zh|chinese|中文|huihui|yaoyao/i.test(`${v.language} ${v.id} ${v.name}`))?.id || voices[0]?.id || "Microsoft Huihui Desktop"; }
function languageName(code = state.project?.target_language || "zh-CN") { return state.health?.languages?.[code] || ({ "zh-CN": "简体中文", "zh-TW": "繁體中文", "en-US": "English", "ja-JP": "日本語", "ko-KR": "한국어", "es-ES": "Español", "fr-FR": "Français", "de-DE": "Deutsch" })[code] || code; }
function authorizationValid(speaker) {
  const auth = speaker?.authorization;
  if (!auth?.confirmed || !auth.consent_id || !auth.holder?.trim() || !auth.scope?.trim() || !auth.expires_at) return false;
  const today = new Date();
  const localDate = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  return auth.expires_at >= localDate;
}
function rememberAuthorizedVoices(project) {
  project.speakers.forEach(s => {
    if (["custom", "cosyvoice"].includes(s.voice_provider) && authorizationValid(s)) {
      const key = `${project.id}/${s.id}`;
      const entries = state.authorizedVoices.get(key) || {};
      entries[s.voice_provider] = { voice_id: s.voice_id, authorization: s.authorization };
      state.authorizedVoices.set(key, entries);
    }
  });
}
function defaultNarrator() { return { id: "narrator", name: "旁白", color: "#94a3b8", voice_provider: "system", voice_id: preferredVoice(), authorization: null }; }
function sortSegments(segments) { segments.sort((a, b) => a.start_ms - b.start_ms || a.end_ms - b.end_ms); }
function normalizeProject(project) {
  project.segments ||= [];
  sortSegments(project.segments);
  project.speakers ||= [];
  if (!project.speakers.some(s => s.id === "narrator")) project.speakers.push(defaultNarrator());
  project.outputs ||= [];
  rememberAuthorizedVoices(project);
  return project;
}
function openProjectEditor(project) {
  state.project = normalizeProject(project);
  state.dirty = false;
  state.selected = null;
  editor.page = 0;
  editor.fullEditVersion = 0;
  editor.edits.clear();
}
function setSaveState(text, bad = false) {
  $("#save-state").innerHTML = `<span class="status-dot" style="background:${bad ? "#bd9271" : "#99b084"}"></span>${esc(text)}`;
}
function markDirty({ segment = null, cueStateChanged = false } = {}) {
  if (!state.project) return;
  const firstEdit = !state.dirty;
  state.dirty = true;
  const version = ++state.editVersion;
  if (segment) editor.edits.set(segment.id, version);
  else {
    editor.fullEditVersion = version;
    editor.cueTotals = null;
  }
  const hadOutputs = Boolean(state.project.outputs?.length);
  if (hadOutputs) {
    state.project.outputs = [];
    renderOutputs();
  }
  if ($("#save-state").textContent !== "有修改 · 即将保存") setSaveState("有修改 · 即将保存");
  if (!segment || cueStateChanged) renderReviewStatus();
  if (firstEdit || hadOutputs || !segment || cueStateChanged) renderControls();
  clearTimeout(state.autosave);
  state.autosave = setTimeout(() => { saveProject().catch(error => { setSaveState("保存失败", true); toast(error.message, true); }); }, 1100);
}
async function saveProject() {
  clearTimeout(state.autosave);
  while (state.savePromise) await state.savePromise;
  if (!state.project || !state.dirty) return state.project;
  if (running()) throw new Error("任务正在运行，请等待处理完成后保存编辑。");
  const project = state.project, version = state.editVersion;
  const full = Boolean(editor.fullEditVersion);
  const summary = projectSummary(project);
  const url = `/api/projects/${encodeURIComponent(project.id)}`;
  const request = full
    ? api(url, { method: "PUT", body: { revision: project.revision, name: project.name, target_language: project.target_language,
      segments: project.segments, speakers: project.speakers } })
    : api(`${url}/segments`, { method: "PATCH", body: { revision: project.revision,
      segments: project.segments.filter(segment => editor.edits.has(segment.id)) } });
  setSaveState("正在保存…");
  state.savePromise = request.then(result => {
    if (state.project?.id !== project.id) return result;
    if (full && version === state.editVersion) {
      state.project = normalizeProject(result);
    } else {
      project.revision = result.revision;
      project.updated_at = result.updated_at;
      if (editor.fullEditVersion <= version) {
        const saved = new Map(result.segments.map(segment => [segment.id, segment]));
        project.segments = project.segments.map(segment => saved.has(segment.id) && (editor.edits.get(segment.id) || 0) <= version
          ? saved.get(segment.id) : segment);
        if (full) {
          project.speakers = result.speakers;
          rememberAuthorizedVoices(project);
        }
      }
    }
    for (const [id, editedAt] of editor.edits) {
      if (editedAt <= version) editor.edits.delete(id);
    }
    if (editor.fullEditVersion <= version) editor.fullEditVersion = 0;
    state.dirty = Boolean(editor.fullEditVersion || editor.edits.size);
    setSaveState(state.dirty ? "有修改 · 即将保存" : "已保存至本地");
    if (!state.dirty) {
      renderTimeline();
      if (!document.activeElement?.matches(".segments textarea, .segments input, .segments select, .speakers input, .speakers select")) {
        renderSegments();
        if (full) renderSpeakers();
      }
    }
    const savedSummary = full ? result : { ...summary, revision: result.revision, updated_at: result.updated_at };
    if (updateSummary(savedSummary)) renderProjectList();
    renderControls();
    return state.project;
  }).finally(() => { state.savePromise = null; });
  return state.savePromise;
}
async function flushEdits() {
  clearTimeout(state.autosave);
  for (let tries = 0; (state.dirty || state.savePromise) && tries < 8; tries++) await saveProject();
  if (state.dirty) throw new Error("请完成当前编辑后再开始处理。");
}
function projectSummary(project) {
  const { id, name, created_at, updated_at, revision, target_language, media, job } = project;
  return { id, name, created_at, updated_at, revision, target_language, media: { duration_ms: media?.duration_ms },
    job, segment_count: project.segment_count ?? project.segments?.length ?? 0 };
}
function updateSummary(project) {
  const latest = projectSummary(project);
  const index = state.projects.findIndex(entry => entry.id === latest.id);
  const previous = state.projects[index];
  if (previous) state.projects[index] = latest;
  else state.projects.push(latest);
  if (!previous || previous.updated_at !== latest.updated_at) {
    state.projects.sort((left, right) => String(right.updated_at).localeCompare(String(left.updated_at)));
  }
  return !previous || state.projects[index] !== latest || previous.name !== latest.name
    || previous.target_language !== latest.target_language || previous.media?.duration_ms !== latest.media.duration_ms;
}
function renderProjectList() {
  $("#project-count").textContent = state.projects.length;
  $("#project-list").innerHTML = state.projects.length ? state.projects.map(p => `<button class="project-item${p.id === state.project?.id ? " active" : ""}" data-project="${esc(p.id)}" title="${esc(p.name)}"${p.id === state.project?.id ? ' aria-current="page"' : ""}><span>${icon("film")}</span><span><b>${esc(p.name || "未命名项目")}</b><small>${p.media?.duration_ms ? time(p.media.duration_ms, false) + " · " : ""}英文 → ${esc(languageName(p.target_language || "zh-CN"))}</small></span></button>`).join("") : '<p class="sidebar-empty">每一个好故事，<br>都值得被更多人听见。</p>';
}
function cueOverflows(segment) {
  return Boolean(segment.audio_url) && segment.generated_duration_ms > segment.end_ms - segment.start_ms;
}
function cueState(segment) {
  const reviewed = segment.status === "ready";
  const audio = Boolean(segment.audio_url);
  return {
    translated: Number(Boolean(segment.translation?.trim())),
    audio: Number(audio),
    reviewed: Number(reviewed),
    reviewedAudio: Number(reviewed && audio),
    overflow: Number(cueOverflows(segment))
  };
}
function getCueTotals() {
  const segments = state.project?.segments;
  if (editor.cueTotals && editor.cueTotals.segments === segments) return editor.cueTotals;
  const totals = { segments, translated: 0, audio: 0, reviewed: 0, reviewedAudio: 0, overflow: 0 };
  for (const segment of segments || []) {
    for (const [key, value] of Object.entries(cueState(segment))) totals[key] += value;
  }
  editor.cueTotals = totals;
  return totals;
}
function editCue(segment, field, value, invalidateAudio = true) {
  const totals = getCueTotals();
  const previous = cueState(segment);
  segment[field] = value;
  if (invalidateAudio) {
    segment.audio_url = null;
    segment.generated_duration_ms = null;
    segment.status = "draft";
  }
  let cueStateChanged = false;
  for (const [key, current] of Object.entries(cueState(segment))) {
    const difference = current - previous[key];
    totals[key] += difference;
    if (difference) cueStateChanged = true;
  }
  markDirty({ segment, cueStateChanged });
}
function overflowCueTiming(segment) {
  if (!cueOverflows(segment)) return "";
  const window = segment.end_ms - segment.start_ms;
  const generated = Number(segment.generated_duration_ms);
  return '<div class="segment-flags overflow-timing">可用 ' + window + ' 毫秒 · 配音 ' + generated + ' 毫秒 · 超出 ' + (generated - window) + ' 毫秒</div>';
}
function renderControls() {
  const p = state.project, isLocked = locked(), count = p?.segments.length || 0;
  const cues = getCueTotals();
  const hasSegments = count > 0, hasTranslation = cues.translated > 0, hasAudio = cues.audio > 0;
  const readyForExport = hasSegments && cues.reviewedAudio === count && cues.overflow === 0;
  const disabled = {
    "chinese-movie-button": isLocked || !!(p && p.target_language !== "zh-CN"),
    "save-button": !p || isLocked || !state.dirty,
    "export-button": !readyForExport || isLocked,
    "workflow-source": !p || isLocked,
    "workflow-transcribe": !hasSegments || isLocked,
    "workflow-synthesize": !hasTranslation || isLocked,
    "workflow-export": !readyForExport || isLocked,
    "transcribe-button": !p || isLocked,
    "translate-button": !hasSegments || isLocked,
    "synthesize-button": !hasTranslation || isLocked,
    "add-speaker-button": !p || isLocked,
    "add-segment-button": !p || isLocked,
    "import-subtitles-button": !p || isLocked,
    "background-audio-button": !p || isLocked,
    "remove-background-button": !p?.background_audio || isLocked,
    "demo-button": state.busy,
    "review-all-button": !hasAudio || isLocked || cues.reviewed === count
  };
  Object.entries(disabled).forEach(([id, value]) => { $("#" + id).disabled = value; });
  const overflowButton = $("#job-edit-overflow");
  overflowButton.classList.toggle("hidden", isLocked || cues.overflow === 0);
  const background = p?.background_audio;
  $("#background-controls").classList.toggle("hidden", !p);
  $("#background-track-info").textContent = background ? background.source_name + " · " + background.gain_db + " dB" : "可添加独立音乐和音效";
  $("#background-audio-button").textContent = background ? "更换背景音轨" : "添加背景音轨";
  $("#remove-background-button").classList.toggle("hidden", !background);
  $("#export-audio-note").textContent = background ? "已添加背景音轨，导出时将混入主音轨。人物分轨保留独立对白。"
    : "MP4 使用原画面与新配音。可添加独立的音乐和音效轨。";
  $$(".segments textarea,.segments input,.segments select,.speakers input,.speakers select,.segment-controls button,.voice-card button").forEach(el => {
    el.disabled = isLocked || el.dataset.unavailable === "true";
  });
  const movieJob = p?.job?.action === "chinese-movie";
  const stageIndex = ["transcribe", "translate", "synthesize", "export"].indexOf(p?.job?.stage);
  const currentStep = movieJob && running() && stageIndex >= 0 ? stageIndex : !hasSegments ? 0 : !hasTranslation ? 1 : !hasAudio ? 2 : 3;
  const movieComplete = !!movieOutput() && !state.dirty && !running();
  $$(".workflow-step").forEach((el, i) => {
    el.classList.toggle("active", !movieComplete && i === currentStep);
    el.classList.toggle("complete", movieComplete || i < currentStep);
    if (!movieComplete && i === currentStep) el.setAttribute("aria-current", "step"); else el.removeAttribute("aria-current");
  });
  $("#chinese-movie-button-label").textContent = !p ? "导入英文电影" : movieJob && running() ? "正在生成中文版…" : movieOutput() ? "重新生成中文版电影" : "生成中文版电影";
  $("#movie-flow-hint").textContent = !p ? "导入后即可一键生成" : p.target_language !== "zh-CN" ? "一键成片仅支持简体中文，请新建中文项目" : running() ? "处理期间请保持软件开启" : p.segments.length ? "保留现有台词与译文，重新配音合成" : "点一次，自动完成识别到成片";
  $("#export-button").title = readyForExport ? "导出已校审的配音作品"
    : cues.overflow ? "请先处理超窗台词" : "所有台词生成配音并校审后即可导出";
  $("#transcribe-button").title = state.settings?.asr_provider === "cloud" ? "云端识别：音频将发送至配置的 API 服务，可能产生费用" : "本地 Whisper 识别：首次使用可能下载模型";
  $("#translate-button").title = state.settings?.translation_provider === "cloud" ? "云端翻译：台词将发送至配置的 API 服务，可能产生费用" : "使用已安装的本地翻译模型";
}
function renderJob() {
  const job = state.project?.job;
  const show = job && job.status !== "idle" && job.status;
  $("#job-panel").classList.toggle("hidden", !show);
  if (!show) return;
  $("#job-panel").className = `job-panel ${job.status}`;
  $("#job-label").textContent = `${actionLabels[job.action] || "项目处理"}${job.status === "completed" ? "已完成" : job.status === "failed" ? "未完成" : "进行中"}`;
  $("#job-message").textContent = job.error || job.message || (job.status === "running" ? "正在准备，请稍候…" : "");
  const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
  $("#job-percent").textContent = `${progress}%`;
  $("#job-progress").style.width = `${progress}%`;
}
function renderProject() {
  const p = state.project;
  if (p) updateSummary(p);
  renderProjectList();
  if (!p) { renderControls(); return; }
  $("#breadcrumb-name").textContent = p.name;
  $("#project-title").textContent = p.name;
  $("#project-title").title = "项目名称";
  $("#project-subtitle").textContent = `${p.source_name || "本地视频"} · ${time(p.media?.duration_ms || 0, false)} · 英文 → ${languageName()}`;
  $("#preview-language").innerHTML = `EN <span class="inline-arrow">→</span> ${esc(languageName())}`;
  $("#translation-column-label").innerHTML = `${esc(languageName())}译文 <b>${esc((p.target_language || "zh-CN").split("-")[0].toUpperCase())}</b>`;
  $("#video-info").textContent = p.media?.width ? `${p.media.width} × ${p.media.height}` : "本地视频";
  const video = $("#video");
  const hasVideo = Boolean(p.video_url) && !(p.job?.action === "demo" && p.job.status !== "completed");
  $("#empty-stage").classList.toggle("hidden", hasVideo);
  $("#empty-stage").classList.toggle("stage-pending", !hasVideo);
  if (!hasVideo) {
    $("#empty-stage h2").textContent = p.job?.status === "failed" ? "示例制作暂未完成" : "正在为故事准备画面";
    $("#empty-stage p").textContent = p.job?.status === "failed" ? "请查看上方任务提示，修复后重新创建示例。" : "示例视频与英文语音在本机生成，请稍候。";
  }
  video.classList.toggle("hidden", !hasVideo);
  if (hasVideo && (video.dataset.project !== p.id || video.dataset.url !== p.video_url)) {
    video.src = p.video_url;
    video.dataset.project = p.id;
    video.dataset.url = p.video_url;
    video.load();
  } else if (!hasVideo) {
    video.pause();
    video.removeAttribute("src");
    video.dataset.project = p.id;
    delete video.dataset.url;
  }
  const isDemo = p.is_demo || p.name?.includes("示例");
  const preparedDialogue = p.segments.some(segment => (segment.flags || []).some(flag => /预设|预先|预编写/.test(flag)));
  $("#preview-status").textContent = isDemo ? preparedDialogue ? "本地生成素材 · 预设台词示例" : p.segments.length ? "本地生成素材 · 实际 AI 处理" : "本地示例素材" : "源视频 · 英文原声";
  $("#demo-button").classList.add("hidden");
  renderTimeline();
  renderSegments();
  renderSpeakers();
  renderOutputs();
  renderJob();
  renderControls();
}
function segmentPage() {
  const segments = state.project?.segments || [];
  const count = Math.max(1, Math.ceil(segments.length / SEGMENT_PAGE_SIZE));
  editor.page = Math.max(0, Math.min(editor.page, count - 1));
  const offset = editor.page * SEGMENT_PAGE_SIZE;
  return { offset, count, rows: segments.slice(offset, offset + SEGMENT_PAGE_SIZE), total: segments.length };
}
function showSegmentPage(page) {
  editor.page = page;
  renderTimeline();
  renderSegments();
}
function showPlaybackPage() {
  const current = ($("#video").currentTime || 0) * 1000;
  const index = state.project?.segments.findLastIndex(segment => segment.start_ms <= current) ?? -1;
  showSegmentPage(Math.floor(Math.max(0, index) / SEGMENT_PAGE_SIZE));
}
function renderTimeline() {
  const p = state.project;
  if (!p) return;
  const { offset, rows, total: cueCount } = segmentPage();
  editor.timelineStart = 0;
  editor.timelineEnd = duration();
  if (!rows.length) {
    $("#timeline").innerHTML = '<div class="timeline-empty"><div class="empty-wave" aria-hidden="true"></div><span>点击「识别对白」或导入字幕，建立对白时间轴</span></div>';
    updateClock(); return;
  }
  if (offset) editor.timelineStart = rows[0].start_ms;
  if (offset + rows.length < cueCount) editor.timelineEnd = Math.max(...rows.map(segment => segment.end_ms));
  const span = Math.max(1, editor.timelineEnd - editor.timelineStart);
  const groups = new Map();
  for (const segment of rows) {
    if (!groups.has(segment.speaker_id)) groups.set(segment.speaker_id, []);
    groups.get(segment.speaker_id).push(segment);
  }
  const speakers = p.speakers.filter(speaker => groups.has(speaker.id));
  $("#timeline").innerHTML = `<div class="timeline-ruler">${[0, .2, .4, .6, .8, 1].map(v => `<span>${time(editor.timelineStart + span * v, false)}</span>`).join("")}</div>${speakers.map(s => `<div class="timeline-row"><span class="timeline-speaker" title="${esc(s.name)}">${esc(s.name)}</span><div class="timeline-track">${groups.get(s.id).map(seg => {
    const left = Math.max(0, Math.min(100, (seg.start_ms - editor.timelineStart) / span * 100));
    const width = Math.min(100 - left, Math.max(.15, (seg.end_ms - seg.start_ms) / span * 100));
    return `<button class="timeline-clip${seg.id === state.selected ? " selected" : ""}" data-seek="${esc(seg.id)}" style="left:${left}%;width:${width}%;--speaker-color:${color(s.color)}" title="${esc(`${time(seg.start_ms)} · ${s.name} · ${seg.translation || seg.text}`)}" aria-label="${esc(`定位 ${s.name} ${time(seg.start_ms)} 的台词`)}">${esc(seg.translation || seg.text || "待编辑")}</button>`;
  }).join("")}<span class="playhead"></span></div></div>`).join("")}`;
  updateClock();
}
function renderSegments() {
  const p = state.project;
  if (!p) return;
  const { offset, rows, count, total } = segmentPage();
  $("#segment-pager").classList.toggle("hidden", count <= 1);
  $("#segment-page-range").textContent = total ? `第 ${offset + 1}–${offset + rows.length} 句，共 ${total} 句` : "";
  $("#segment-page-count").textContent = `/ ${count}`;
  const jump = $("#segment-page-number");
  jump.max = count;
  jump.value = editor.page + 1;
  $("#segment-page-prev").disabled = editor.page === 0;
  $("#segment-page-next").disabled = editor.page >= count - 1;
  $("#segment-count").textContent = total;
  renderReviewStatus();
  if (!p.segments.length) {
    $("#segments").innerHTML = `<div class="empty-script"><span class="empty-icon">${icon("captions")}</span><b>开始聆听这个故事</b><p>识别视频中的英文对白，或导入 SRT / VTT 字幕。</p></div>`;
    return;
  }
  const options = new Map();
  const speakerOptions = selected => {
    if (!options.has(selected)) options.set(selected, p.speakers.map(s => `<option value="${esc(s.id)}"${s.id === selected ? " selected" : ""}>${esc(s.name)}</option>`).join(""));
    return options.get(selected);
  };
  $("#segments").innerHTML = rows.map((s, pageIndex) => {
    const index = offset + pageIndex;
    return `<article class="segment-row${state.selected === s.id ? " selected" : ""}" data-segment="${esc(s.id)}" data-segment-index="${index}" aria-label="第 ${index + 1} 句台词">
    <div class="segment-meta"><div class="segment-times"><input type="text" inputmode="decimal" data-field="start_ms" value="${time(s.start_ms)}" aria-label="第 ${index + 1} 句起始时间" title="起始时间，分:秒.毫秒"><input type="text" inputmode="decimal" data-field="end_ms" value="${time(s.end_ms)}" aria-label="第 ${index + 1} 句结束时间" title="结束时间，分:秒.毫秒"></div><select data-field="speaker_id" aria-label="第 ${index + 1} 句说话人">${speakerOptions(s.speaker_id)}</select></div>
    <div class="segment-text"><textarea data-field="text" rows="2" spellcheck="false" aria-label="第 ${index + 1} 句英文原文" placeholder="输入英文原文">${esc(s.text)}</textarea><div class="segment-footer"><button class="text-button" data-action="seek" data-id="${esc(s.id)}" title="定位到视频中的这句台词">${icon("play")} 原片定位</button></div></div>
    <div class="segment-text translation" data-language="${esc(languageName())}"><textarea data-field="translation" rows="2" spellcheck="false" aria-label="第 ${index + 1} 句${esc(languageName())}译文" placeholder="翻译后在这里校审目标语言表达">${esc(s.translation)}</textarea><div class="segment-footer"><span class="${s.audio_url ? "ready-badge" : "review-badge"}">${s.audio_url ? "配音已生成" : s.translation ? "等待生成配音" : "等待翻译"}</span>${s.generated_duration_ms ? `<span>${(s.generated_duration_ms / 1000).toFixed(2)} s</span>` : ""}${s.audio_url ? `<label class="review-toggle"><input type="checkbox" data-field="reviewed"${s.status === "ready" ? " checked" : ""} aria-label="第 ${index + 1} 句已校审">已校审</label>` : ""}</div></div>
    <div class="segment-controls"><button class="icon-button small" data-action="preview" data-id="${esc(s.id)}" aria-label="试听第 ${index + 1} 句配音" title="试听配音"${!s.audio_url ? ' disabled data-unavailable="true"' : ""}>${icon("volume")}</button><button class="icon-button small" data-action="synthesize-one" data-id="${esc(s.id)}" aria-label="重新生成第 ${index + 1} 句" title="生成这句配音"${!s.translation?.trim() ? ' disabled data-unavailable="true"' : ""}>${icon("sparkles")}</button><button class="icon-button small" data-action="delete-segment" data-id="${esc(s.id)}" aria-label="删除第 ${index + 1} 句台词" title="删除台词">${icon("trash")}</button></div>
    ${s.flags?.length ? `<div class="segment-flags">${s.flags.map(esc).join(" · ")}</div>` : ""}
    ${overflowCueTiming(s)}
  </article>`;
  }).join("");
  renderControls();
}
function renderReviewStatus() {
  const { audio, reviewedAudio: ready } = getCueTotals();
  const count = state.project?.segments.length || 0;
  $("#script-hint").textContent = count ? `${audio} / ${count} 句已配音 · 自动保存` : "按时间校审，逐句打磨表达";
  $("#review-bar").classList.toggle("hidden", audio === 0);
  $("#review-summary").textContent = `${ready} / ${count} 句已校审${audio < count ? " · 其余台词需先生成配音" : ready < count ? " · 请核对说话人、译文与声音" : " · 可以导出作品"}`;
}
function renderSpeakers() {
  const p = state.project;
  if (!p) return;
  $("#speaker-count").textContent = p.speakers.length;
  $("#speakers").innerHTML = p.speakers.map(s => {
    const count = p.segments.filter(seg => seg.speaker_id === s.id).length;
    const provider = s.voice_provider || "system";
    const registered = state.authorizedVoices.get(`${p.id}/${s.id}`) || {};
    const isAuthorizedProvider = ["custom", "cosyvoice"].includes(provider);
    let voices;
    if (provider === "system") {
      const available = state.health?.system_voices || [];
      voices = available.map(v => ({ id: v.id, name: v.name || v.id }));
      if (!voices.some(v => v.id === s.voice_id)) voices.unshift({ id: s.voice_id || preferredVoice(), name: s.voice_id || preferredVoice() });
    } else if (provider === "openai") voices = cloudVoices.map(v => ({ id: v, name: v }));
    else voices = [{ id: s.voice_id, name: provider === "cosyvoice" ? "CosyVoice 已登记音色" : "已授权自定义音色" }];
    return `<div class="voice-card" data-speaker="${esc(s.id)}"><div class="voice-card-top"><span class="speaker-avatar" style="--speaker-color:${color(s.color)}">${esc((s.name || "人").slice(0, 1))}</span><div class="voice-card-info"><input class="speaker-name" data-speaker-field="name" value="${esc(s.name)}" aria-label="人物名称" maxlength="60"><small>${count} 句对白 · ${s.id === "narrator" ? "未识别说话人归入此轨" : "固定音色绑定"}</small></div>${s.id !== "narrator" ? `<button class="icon-button small" data-action="delete-speaker" data-id="${esc(s.id)}" aria-label="删除人物 ${esc(s.name)}" title="删除人物，台词归入旁白">${icon("trash")}</button>` : ""}</div>
      <label class="voice-label" for="provider-${esc(s.id)}">音色来源</label><select id="provider-${esc(s.id)}" data-speaker-field="voice_provider" aria-label="${esc(s.name)}的音色来源"><option value="system"${provider === "system" ? " selected" : ""}>本机系统音色 · 本地合成</option><option value="openai"${provider === "openai" ? " selected" : ""}>通用 AI 音色 · 云端服务</option>${registered.custom || provider === "custom" ? `<option value="custom"${provider === "custom" ? " selected" : ""}>已授权人物音色 · 云端服务</option>` : ""}${registered.cosyvoice || provider === "cosyvoice" ? `<option value="cosyvoice"${provider === "cosyvoice" ? " selected" : ""}>CosyVoice 授权音色 · 本地</option>` : ""}</select>
      <label class="voice-label" for="voice-${esc(s.id)}">使用音色</label><select id="voice-${esc(s.id)}" data-speaker-field="voice_id" aria-label="${esc(s.name)}的声音">${voices.map(v => `<option value="${esc(v.id)}"${v.id === s.voice_id ? " selected" : ""}>${esc(v.name)}</option>`).join("")}</select>
      <div class="voice-card-bottom"><span class="authorization-badge">${icon("shield")}${isAuthorizedProvider ? authorizationValid(s) ? "授权至 " + esc(s.authorization.expires_at) : "授权无效 · 请重新登记" : "通用合成音色"}</span><button class="text-button" data-action="clone" data-id="${esc(s.id)}" title="上传授权录音与声音样本">授权音色 ${icon("plus")}</button></div></div>`;
  }).join("");
  renderControls();
}
function renderOutputs() {
  const outputs = state.project?.outputs || [];
  $("#outputs-panel").classList.toggle("hidden", !outputs.length);
  $("#outputs").innerHTML = outputs.map(o => `<a class="output-link" href="${esc(o.url)}" download="${esc(o.name)}"><span>${icon(o.kind === "video" ? "film" : o.kind === "audio" ? "wave" : "file")}</span><span><b>${esc(o.name)}</b><small>${esc(o.kind || "交付文件")}${o.size ? " · " + formatBytes(o.size) : ""}</small></span>${icon("download")}</a>`).join("");
  renderMovieResult();
}
function movieOutput() {
  return (state.project?.outputs || []).find(output => output.kind === "video" && /\.mp4$/i.test(output.name || ""));
}
function renderMovieResult() {
  const p = state.project;
  const output = p?.job?.action === "chinese-movie" && running() ? null : movieOutput();
  const video = $("#chinese-video");
  $("#movie-result").classList.toggle("hidden", !output);
  if (!output) {
    $$("track", video).forEach(track => track.remove());
    delete video.dataset.subtitleUrl;
    if (video.dataset.url) { video.pause(); video.removeAttribute("src"); video.load(); delete video.dataset.url; }
    $("#movie-download").removeAttribute("href");
    return;
  }
  const chinese = p.target_language === "zh-CN";
  const draft = p.machine_draft || p.review_status === "pending" || p.segments.some(s => s.status !== "ready");
  $("#movie-result-title").textContent = chinese ? "中文版电影已生成" : `${languageName()}配音电影已生成`;
  $("#movie-result-note").textContent = draft ? "机器翻配初稿 · 待听审。请检查对白含义、发音和时间同步。" : "配音电影已生成，可直接播放或下载 MP4。";
  $("#movie-download").href = output.url;
  $("#movie-download").download = output.name;
  $("#movie-file-info").textContent = `${output.name} · ${time(duration(), false)}${output.size ? " · " + formatBytes(output.size) : ""} · 原画面 + ${languageName()}配音${p.background_audio ? " + 背景音轨" : ""}`;
  const versionedUrl = url => `${url}${url.includes("?") ? "&" : "?"}v=${encodeURIComponent(p.updated_at || p.revision || "")}`;
  const playbackUrl = versionedUrl(output.url);
  const subtitles = p.outputs.find(item => item.name === "subtitles.vtt");
  const subtitleUrl = subtitles?.url ? versionedUrl(subtitles.url) : "";
  if ((video.dataset.subtitleUrl || "") !== subtitleUrl) {
    $$("track", video).forEach(track => track.remove());
    if (subtitleUrl) {
      const track = document.createElement("track");
      track.kind = "subtitles";
      track.srclang = chinese ? "zh" : p.target_language.split("-")[0];
      track.label = chinese ? "中文字幕" : `${languageName()}字幕`;
      track.default = true;
      track.src = subtitleUrl;
      video.append(track);
      // Dynamic tracks can miss initial automatic selection. Enable a new
      // track once; ordinary renders preserve the user's subtitle choice.
      track.track.mode = "showing";
    }
    video.dataset.subtitleUrl = subtitleUrl;
  }
  if (video.dataset.url !== playbackUrl) {
    video.src = playbackUrl;
    video.dataset.url = playbackUrl;
    video.load();
  }
}
function formatBytes(bytes) { return bytes > 1048576 ? (bytes / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(bytes / 1024)) + " KB"; }
function updateClock() {
  const current = ($("#video").currentTime || 0) * 1000;
  $("#timeline-clock").textContent = `${time(current)} / ${time(duration())}`;
  const span = Math.max(1, editor.timelineEnd - editor.timelineStart);
  const position = Math.max(0, Math.min(100, (current - editor.timelineStart) / span * 100));
  $$(".playhead").forEach(el => { el.style.left = `${position}%`; });
}
function selectSegment(id, scroll = false) {
  const index = state.project?.segments.findIndex(segment => segment.id === id) ?? -1;
  if (index < 0) return;
  state.selected = id;
  $("#video").currentTime = state.project.segments[index].start_ms / 1000;
  const page = Math.floor(index / SEGMENT_PAGE_SIZE);
  if (page !== editor.page) showSegmentPage(page);
  $$(".segment-row").forEach(el => el.classList.toggle("selected", el.dataset.segment === id));
  $$(".timeline-clip").forEach(el => el.classList.toggle("selected", el.dataset.seek === id));
  if (scroll) $$(".segment-row").find(el => el.dataset.segment === id)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  updateClock();
}
async function loadProject(id) {
  await flushEdits();
  if (state.busy) throw new Error("正在提交当前操作，请稍后切换项目。");
  const token = ++state.switchToken;
  stopPolling();
  $("#audio-preview").pause();
  const project = await api(`/api/projects/${encodeURIComponent(id)}`);
  if (token !== state.switchToken) return;
  openProjectEditor(project);
  const selectedUrl = new URL(window.location.href);
  selectedUrl.searchParams.set("project", id);
  window.history.replaceState(null, "", selectedUrl);
  state.lastJob = project.job?.status || "";
  setSaveState("已保存至本地");
  renderProject();
  startPolling();
}
function stopPolling() { clearTimeout(state.polling); state.pollToken++; }
function startPolling() {
  stopPolling();
  const token = state.pollToken, id = state.project?.id;
  if (!id || !running()) return;
  const url = `/api/projects/${encodeURIComponent(id)}`;
  const poll = async () => {
    if (token !== state.pollToken || state.project?.id !== id) return;
    try {
      const job = await api(`${url}/job`);
      if (token !== state.pollToken || state.project?.id !== id) return;
      if (job.status === "running") {
        const previous = state.project.job;
        state.project.job = job;
        updateSummary(state.project);
        renderJob();
        if (previous?.action !== job.action || previous?.stage !== job.stage) renderControls();
        state.polling = setTimeout(poll, 1500);
        return;
      }

      const project = normalizeProject(await api(url));
      if (token !== state.pollToken || state.project?.id !== id) return;
      const canReplace = !state.dirty && !state.savePromise;
      if (canReplace) state.project = project;
      else state.project.job = project.job;
      if (project.job?.status === "running") {
        renderJob();
        renderControls();
        state.polling = setTimeout(poll, 1500);
      } else {
        if (canReplace) renderProject();
        else { renderJob(); renderControls(); }
        if (project.job?.status === "failed") toast(project.job.error || project.job.message || "任务未完成，请检查设置后重试。", true);
        else if (project.job?.action === "chinese-movie") {
          toast("中文版电影已生成。可播放或下载 MP4，机器翻配初稿请先听审。");
          $("#movie-result").scrollIntoView({ behavior: "smooth", block: "start" });
        } else toast(`${actionLabels[project.job?.action] || "处理"}完成`);
      }
    } catch (error) {
      if (token !== state.pollToken) return;
      $("#job-message").textContent = `${error.message} 将自动重试。`;
      state.polling = setTimeout(poll, 4000);
    }
  };
  state.polling = setTimeout(poll, 1000);
}
function openDialog(id) {
  const dialog = $("#" + id);
  $(".form-error", dialog)?.classList.add("hidden");
  dialog.showModal();
}
function setFormError(form, message) { const el = $(".form-error", form); el.textContent = message; el.classList.remove("hidden"); }
async function withForm(form, callback) {
  const submit = $('button[type="submit"]', form), text = submit.innerHTML;
  submit.disabled = true;
  submit.textContent = "正在处理…";
  $(".form-error", form).classList.add("hidden");
  try { await callback(); } catch (error) { setFormError(form, error.message); }
  finally { submit.disabled = false; submit.innerHTML = text; }
}
async function withBusy(callback) {
  if (state.busy) return;
  state.busy = true;
  renderControls();
  try { return await callback(); } finally { state.busy = false; renderControls(); }
}
function requireCloud() {
  if (state.settings?.has_api_key) return;
  throw new Error("尚未配置云端 API Key。请打开「模型与偏好设置」填写密钥后重试；云服务会传输相应素材并可能产生费用。");
}
async function changeBackground(method, body) {
  if (!state.project || locked()) return;
  await withBusy(async () => {
    await flushEdits();
    const { id, revision } = state.project;
    let path = "/api/projects/" + encodeURIComponent(id) + "/background-audio";
    if (body) body.set("revision", revision);
    else path += "?revision=" + encodeURIComponent(revision);
    const project = await api(path, { method, body });
    if (state.project?.id !== id) return;
    state.project = normalizeProject(project);
    renderProject();
  });
}
async function startAction(action, body) {
  if (!state.project || locked()) return;
  await withBusy(async () => {
    await flushEdits();
    if (action === "transcribe" && state.settings?.asr_provider === "cloud") requireCloud();
    if (action === "transcribe" && state.settings?.asr_provider === "whisperx" && !(state.health?.whisperx_installed && state.health?.hf_token_configured)) throw new Error(state.health?.local_diarization_message || "WhisperX 多人识别尚未配置。需独立安装 WhisperX 并设置有模型访问权限的 HF_TOKEN；可在设置中选择普通本地 Whisper。" );
    if (action === "translate" && state.settings?.translation_provider === "cloud") requireCloud();
    if (action === "synthesize") {
      const included = state.project.segments.filter(seg => !body?.segment_ids || body.segment_ids.includes(seg.id));
      if (included.some(seg => ["openai", "custom"].includes(speakerById(seg.speaker_id)?.voice_provider))) requireCloud();
      const unauthorized = included.map(seg => speakerById(seg.speaker_id)).find(speaker => ["custom", "cosyvoice"].includes(speaker?.voice_provider) && !authorizationValid(speaker));
      if (unauthorized) throw new Error(`「${unauthorized.name}」的声音授权缺失或已过期。请重新登记授权音色后再生成。`);
      if (included.some(seg => speakerById(seg.speaker_id)?.voice_provider === "cosyvoice") && !state.settings?.cosyvoice_url) throw new Error("请先在设置中填写 CosyVoice 服务地址，并独立启动本机服务。");
    }
    const id = state.project.id;
    const project = await api(`/api/projects/${encodeURIComponent(id)}/${action}`, { method: "POST", ...(body === undefined ? {} : { body }) });
    if (state.project?.id !== id) return;
    state.project = normalizeProject(project);
    renderProject();
    startPolling();
  });
}
function showSettings() {
  const form = $("#settings-form");
  const settings = state.settings || {};
  ["base_url", "translation_model", "transcription_model", "tts_model", "asr_provider", "translation_provider", "whisper_model"].forEach(key => { if (form.elements[key]) form.elements[key].value = settings[key] || ""; });
  form.elements.cosyvoice_url.value = settings.cosyvoice_url || "http://127.0.0.1:50000";
  form.elements.cosyvoice_sample_rate.value = String(settings.cosyvoice_sample_rate || 24000);
  form.elements.api_key.value = "";
  form.elements.api_key.placeholder = settings.has_api_key ? "已配置；留空保留现有密钥" : "填写密钥以配置云端服务";
  $("#key-status").textContent = settings.has_api_key ? "当前进程已配置" : "尚未配置";
  const h = state.health;
  $("#whisperx-option").disabled = !(h?.whisperx_installed && h?.hf_token_configured);
  $("#whisperx-note").textContent = `普通本地 Whisper 不区分人物，统一归入旁白。WhisperX：${h?.local_diarization_message || "需独立安装并配置 HF_TOKEN 与模型访问权限。"}`;
  $("#cosyvoice-status").textContent = h?.cosyvoice?.reachable ? "服务已连接" : h?.cosyvoice?.configured ? "服务未连通" : "待配置";
  $("#cosyvoice-status").classList.toggle("connected", !!h?.cosyvoice?.reachable);
  $("#settings-capabilities").textContent = h ? `本地能力：FFmpeg ${h.ffmpeg ? "可用" : "未找到"} · Whisper ${h.local_asr ? "可用" : "尚未安装"} · 本地翻译 ${h.local_translation ? "可用" : "尚未安装"} · 系统音色 ${(h.system_voices || []).length} 个。本地模型首次使用可能下载模型文件。` : "本地环境信息暂不可用，请检查服务连接。";
  openDialog("settings-dialog");
}
function openClone(id) {
  const speaker = speakerById(id);
  if (!speaker) return;
  const form = $("#clone-form");
  form.reset();
  updateCloneProvider();
  form.elements.speaker_id.value = id;
  form.elements.name.value = speaker.name;
  const today = new Date();
  const localDate = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  form.elements.expires_at.min = localDate;
  openDialog("clone-dialog");
}
function addSegment() {
  if (!state.project || locked()) return;
  const start = Math.round($("#video").currentTime * 1000) || 0;
  const end = Math.min(duration(), start + 3000);
  if (end <= start) { toast("视频已到末尾，请先将播放位置移至要添加台词的时间。", true); return; }
  const segment = { id: crypto.randomUUID(), start_ms: start, end_ms: end, speaker_id: "narrator", text: "", translation: "", status: "draft", flags: [], audio_url: null, generated_duration_ms: null };
  state.project.segments.push(segment);
  sortSegments(state.project.segments);
  state.selected = segment.id;
  markDirty();
  showSegmentPage(Math.floor(state.project.segments.indexOf(segment) / SEGMENT_PAGE_SIZE));
  renderSpeakers();
  const row = $$(".segment-row").find(el => el.dataset.segment === segment.id);
  row?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  row?.querySelector("textarea")?.focus();
}
function addSpeaker() {
  if (!state.project || locked()) return;
  const n = state.project.speakers.length;
  state.project.speakers.push({ id: `speaker_${crypto.randomUUID()}`, name: `人物 ${n}`, color: speakerColors[(n - 1) % speakerColors.length], voice_provider: "system", voice_id: preferredVoice(), authorization: null });
  markDirty();
  renderSpeakers(); renderSegments();
  const inputs = $$(".speaker-name");
  inputs.at(-1)?.focus(); inputs.at(-1)?.select();
}
async function handleAction(action, id) {
  switch (action) {
    case "import": openDialog("import-dialog"); break;
    case "chinese-movie":
      if (!state.project) { openDialog("import-dialog"); break; }
      if (state.project.segments.some(s => s.audio_url) && !confirm("一键成片使用各角色选定的中文系统声音，其余角色使用默认声音。已有台词、译文和适用的配音会保留。继续？")) return;
      await startAction("chinese-movie", {}); break;
    case "edit-dialogue": $("#script-title").scrollIntoView({ behavior: "smooth", block: "start" }); break;
    case "edit-overflow": {
      const cue = state.project?.segments.find(cueOverflows);
      if (!cue || locked()) break;
      selectSegment(cue.id, true);
      $('[data-segment="' + CSS.escape(cue.id) + '"] textarea[data-field="translation"]')?.focus({ preventScroll: true });
      break;
    }
    case "background-audio":
      if (!state.project || locked()) break;
      $("#background-form").reset();
      $("#background-form").elements.gain_db.value = state.project.background_audio?.gain_db ?? -12;
      openDialog("background-dialog");
      break;
    case "remove-background":
      if (!state.project?.background_audio || locked() || !confirm("移除此项目的背景音轨？可以随时重新导入。")) break;
      await changeBackground("DELETE");
      toast("已移除项目的背景音轨。");
      break;
    case "settings": showSettings(); break;
    case "save": await flushEdits(); toast("项目已保存至本地"); break;
    case "demo":
      await withBusy(async () => {
        await flushEdits();
        toast("正在本机制作示例视频与英文语音，请稍候…");
        const project = await api("/api/projects/demo", { method: "POST" });
        openProjectEditor(project);
        renderProject(); startPolling();
        toast(project.job?.status === "running" ? "示例正在本机生成，完成后自动载入。中英台词预先编写。" : "本地示例已载入，中英台词预先编写。可直接生成系统音色配音。");
      }); break;
    case "transcribe":
      if (state.project?.segments.length && !confirm("重新识别会替换当前台词及已有配音。继续识别？")) return;
      await startAction("transcribe", { provider: state.settings?.asr_provider || "local" }); break;
    case "translate":
      if (state.project?.segments.some(s => s.translation?.trim()) && !confirm("重新翻译会替换当前译文并使已有配音失效。继续翻译？")) return;
      await startAction("translate"); break;
    case "synthesize": await startAction("synthesize", {}); break;
    case "synthesize-one": await startAction("synthesize", { segment_ids: [id] }); break;
    case "export-modal": if (state.project) openDialog("export-dialog"); break;
    case "subtitles": if (state.project) { updateSubtitleMode(); openDialog("subtitles-dialog"); } break;
    case "add-segment": addSegment(); break;
    case "add-speaker": addSpeaker(); break;
    case "review-all":
      if (!state.project || locked()) return;
      state.project.segments.forEach(segment => { if (segment.audio_url) segment.status = "ready"; });
      markDirty(); renderSegments(); toast("已将有配音的台词标记为已校审，原有质量提示保留。"); break;
    case "clone": openClone(id); break;
    case "rewind": $("#video").currentTime = 0; showSegmentPage(0); break;
    case "segment-page-prev": showSegmentPage(editor.page - 1); break;
    case "segment-page-next": showSegmentPage(editor.page + 1); break;
    case "segment-page-current": showPlaybackPage(); break;
    case "seek": selectSegment(id); break;
    case "preview": {
      const segment = state.project?.segments.find(s => s.id === id);
      if (!segment?.audio_url) return;
      const audio = $("#audio-preview");
      if (state.audioId === id && !audio.paused) { audio.pause(); state.audioId = null; return; }
      $("#video").pause();
      $("#chinese-video").pause();
      audio.src = segment.audio_url;
      state.audioId = id;
      await audio.play();
      selectSegment(id);
      break;
    }
    case "delete-segment":
      if (locked()) return;
      if (!confirm("删除这句台词及其配音？")) return;
      state.project.segments = state.project.segments.filter(s => s.id !== id);
      if (state.selected === id) state.selected = null;
      markDirty(); renderSegments(); renderTimeline(); renderSpeakers(); break;
    case "delete-speaker":
      if (locked() || id === "narrator") return;
      if (!confirm("删除此人物？关联台词会归入旁白，并需要重新生成配音。")) return;
      state.project.speakers = state.project.speakers.filter(s => s.id !== id);
      state.project.segments.filter(s => s.speaker_id === id).forEach(s => { s.speaker_id = "narrator"; s.audio_url = null; s.generated_duration_ms = null; s.status = "draft"; s.flags = [...new Set([...(s.flags || []), "原说话人已删除，归入旁白"])]; });
      markDirty(); renderSegments(); renderSpeakers(); renderTimeline(); break;
  }
}

document.addEventListener("click", event => {
  const close = event.target.closest("[data-close]");
  if (close) { close.closest("dialog").close(); return; }
  const project = event.target.closest("[data-project]");
  if (project) { loadProject(project.dataset.project).catch(error => toast(error.message, true)); return; }
  const seek = event.target.closest("[data-seek]");
  if (seek) { selectSegment(seek.dataset.seek, true); return; }
  const button = event.target.closest("[data-action]");
  if (button && !button.disabled) handleAction(button.dataset.action, button.dataset.id).catch(error => toast(error.message, true));
});
$("#segment-page-number").addEventListener("change", event => {
  showSegmentPage(Math.max(0, Math.trunc(Number(event.target.value) || 1) - 1));
});
$("#segment-page-number").addEventListener("keydown", event => {
  if (event.key === "Enter") event.target.blur();
});
function cueForRow(row) {
  const segments = state.project?.segments;
  const cue = segments?.[Number(row.dataset.segmentIndex)];
  return cue?.id === row.dataset.segment ? cue : segments?.find(segment => segment.id === row.dataset.segment);
}
$("#segments").addEventListener("input", event => {
  const field = event.target.dataset.field;
  if (!["text", "translation"].includes(field) || locked()) return;
  const row = event.target.closest("[data-segment]");
  const segment = cueForRow(row);
  if (!segment || segment[field] === event.target.value) return;
  editCue(segment, field, event.target.value);
  const preview = $('[data-action="preview"]', row);
  preview.disabled = true; preview.dataset.unavailable = "true";
  const synth = $('[data-action="synthesize-one"]', row);
  synth.disabled = !segment.translation.trim(); synth.dataset.unavailable = String(synth.disabled);
  const footer = $(".translation .segment-footer", row);
  const note = segment.translation.trim() ? "已编辑 · 配音待更新" : "等待翻译";
  if (footer.textContent !== note) footer.innerHTML = `<span class="review-badge">${note}</span>`;
});
$("#segments").addEventListener("change", event => {
  const field = event.target.dataset.field;
  if (!["start_ms", "end_ms", "speaker_id", "reviewed"].includes(field) || locked()) return;
  const row = event.target.closest("[data-segment]");
  const segment = cueForRow(row);
  if (!segment) return;
  if (field === "reviewed") {
    if (!segment.audio_url) return;
    editCue(segment, "status", event.target.checked ? "ready" : "review", false);
    return;
  }
  let value = event.target.value;
  if (field !== "speaker_id") {
    value = parseTime(value);
    const start = field === "start_ms" ? value : segment.start_ms;
    const end = field === "end_ms" ? value : segment.end_ms;
    if (value === null || start < 0 || end <= start || end > duration()) {
      toast("请输入有效时间：结束必须晚于起始，且不能超过视频时长。示例：00:03.500", true);
      event.target.value = time(segment[field]); return;
    }
    event.target.value = time(value);
  }
  if (segment[field] === value) return;
  editCue(segment, field, value);
  sortSegments(state.project.segments);
  state.selected = segment.id;
  showSegmentPage(Math.floor(state.project.segments.indexOf(segment) / SEGMENT_PAGE_SIZE));
  renderSpeakers();
});
$("#speakers").addEventListener("input", event => {
  if (event.target.dataset.speakerField !== "name" || locked()) return;
  const speaker = speakerById(event.target.closest("[data-speaker]").dataset.speaker);
  speaker.name = event.target.value;
  markDirty();
});
$("#speakers").addEventListener("change", event => {
  const field = event.target.dataset.speakerField;
  if (!field || locked()) return;
  const speaker = speakerById(event.target.closest("[data-speaker]").dataset.speaker);
  if (field === "name") {
    speaker.name = event.target.value.trim() || (speaker.id === "narrator" ? "旁白" : "未命名人物");
    event.target.value = speaker.name;
    markDirty(); renderSegments(); renderTimeline(); return;
  }
  if (field === "voice_provider") {
    const provider = event.target.value;
    if (["custom", "cosyvoice"].includes(provider)) {
      const registered = state.authorizedVoices.get(`${state.project.id}/${speaker.id}`)?.[provider];
      if (!registered || !authorizationValid({ authorization: registered.authorization })) {
        toast("该人物音色需要先完成有效的授权录音与样本登记。", true);
        event.target.value = speaker.voice_provider;
        return;
      }
      speaker.voice_id = registered.voice_id;
      speaker.authorization = registered.authorization;
    }
    speaker.voice_provider = provider;
    if (speaker.voice_provider === "system") speaker.voice_id = preferredVoice();
    else if (speaker.voice_provider === "openai") speaker.voice_id = "coral";
  } else speaker.voice_id = event.target.value;
  state.project.segments.filter(s => s.speaker_id === speaker.id).forEach(s => { s.audio_url = null; s.generated_duration_ms = null; s.status = "draft"; });
  markDirty();
  renderSpeakers(); renderSegments();
});
$("#video").addEventListener("timeupdate", updateClock);
$("#video").addEventListener("play", () => { $("#chinese-video").pause(); $("#audio-preview").pause(); });
$("#chinese-video").addEventListener("play", () => { $("#video").pause(); $("#audio-preview").pause(); });
$("#chinese-video").addEventListener("error", () => { if (movieOutput() && $("#chinese-video").currentSrc) toast("中文版电影暂时无法在此预览，请下载 MP4 使用本机播放器打开。", true); });
$("#video").addEventListener("error", () => { if (state.project && $("#video").currentSrc) toast("浏览器无法预览此视频编码。文件仍可用于处理；可尝试将素材转换为 H.264 / AAC MP4。", true); });
$("#audio-preview").addEventListener("error", () => toast("音频试听失败，请重新生成此句配音后重试。", true));

$("#video-file").addEventListener("change", () => { $("#file-label").textContent = $("#video-file").files[0]?.name || "选择或拖入英文视频"; });
function updateImportMode() {
  const form = $("#import-form"), generate = form.elements.generate_chinese.checked;
  if (generate) form.elements.target_language.value = "zh-CN";
  form.elements.target_language.disabled = generate;
  $('button[type="submit"]', form).innerHTML = `${icon("upload")} ${generate ? "导入并生成中文版" : "仅导入电影"}`;
}
$("#import-form").elements.generate_chinese.addEventListener("change", updateImportMode);
const videoDrop = $("#video-drop");
["dragenter", "dragover"].forEach(name => videoDrop.addEventListener(name, () => videoDrop.classList.add("dragging")));
["dragleave", "drop"].forEach(name => videoDrop.addEventListener(name, () => videoDrop.classList.remove("dragging")));
$("#import-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    await flushEdits();
    const body = new FormData(form);
    const generateChinese = form.elements.generate_chinese.checked;
    body.delete("generate_chinese");
    if (generateChinese) body.set("target_language", "zh-CN");
    if (!body.get("file")?.size) throw new Error("请先选择视频文件。");
    body.set("rights_confirmed", "true");
    const project = await api("/api/projects", { method: "POST", body });
    stopPolling(); openProjectEditor(project);
    renderProject(); $("#import-dialog").close(); form.reset(); updateImportMode(); $("#file-label").textContent = "选择或拖入英文视频";
    setSaveState("已保存至本地");
    if (generateChinese) {
      toast("英文电影已导入，正在开始自动生成中文版。");
      try { await startAction("chinese-movie", {}); }
      catch (error) { toast(`视频已保存，自动生成未开始：${error.message} 可在项目顶部重试。`, true); }
    } else toast("视频已导入。点击「生成中文版电影」即可自动完成识别、翻译、配音和合成。");
  });
});
$("#settings-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    const body = Object.fromEntries(new FormData(form));
    if (!body.api_key.trim()) delete body.api_key;
    body.cosyvoice_sample_rate = Number(body.cosyvoice_sample_rate);
    state.settings = await api("/api/settings", { method: "PUT", body });
    form.elements.api_key.value = "";
    $("#settings-dialog").close(); renderControls(); toast("设置已保存");
    try { state.health = await api("/api/health"); } catch { /* Settings are already saved; do not report a false failure. */ }
  });
});
$("#background-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    await changeBackground("POST", new FormData(form));
    $("#background-dialog").close();
    toast("背景音轨已保存。重新生成或导出时会混入主音轨。");
  });
});
$("#settings-dialog").addEventListener("close", () => { $("#settings-form").elements.api_key.value = ""; });
function updateSubtitleMode() {
  const form = $("#subtitles-form"), timeline = form.elements.mode.value === "timeline";
  form.elements.file.accept = timeline ? ".json" : ".srt,.vtt";
  $("#timeline-import-note").classList.toggle("hidden", !timeline);
  $("#subtitle-import-note").classList.toggle("hidden", timeline);
}
$("#subtitles-form").elements.mode.addEventListener("change", updateSubtitleMode);
$("#subtitles-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    if (!state.project) return;
    if (running()) throw new Error("请等待当前任务结束后导入字幕。");
    await flushEdits();
    const timeline = form.elements.mode.value === "timeline";
    const body = new FormData(form);
    if (timeline) body.delete("mode");
    const project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/${timeline ? "timeline" : "subtitles"}`, { method: "POST", body });
    openProjectEditor(project);
    renderProject(); $("#subtitles-dialog").close(); form.reset(); updateSubtitleMode(); toast(timeline ? "时间轴已导入，请核对角色并绑定音色。" : "字幕已导入");
  });
});
$("#export-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    await startAction("export", { format: form.elements.format.value, stems: form.elements.stems.checked });
    $("#export-dialog").close();
  });
});
$("#clone-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.target;
  withForm(form, async () => {
    if (!state.project || locked()) throw new Error("请等待当前任务结束后创建音色。");
    const local = form.elements.provider.value === "cosyvoice";
    if (!local) requireCloud();
    else if (!state.settings?.cosyvoice_url) throw new Error("请先在设置中填写 CosyVoice 本机服务地址。");
    await flushEdits();
    const body = new FormData(form);
    body.set("confirmed", "true");
    for (const field of ["consent_recording", "audio_sample"]) {
      const file = body.get(field);
      if (!file?.size) throw new Error("请同时选择授权录音和声音样本。");
      if (file.size > 10 * 1024 * 1024) throw new Error("授权录音与声音样本各自不能超过 10 MiB。");
    }
    const project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/voices/clone`, { method: "POST", body });
    state.project = normalizeProject(project); renderProject(); startPolling(); $("#clone-dialog").close(); form.reset(); updateCloneProvider();
  });
});
function updateCloneProvider() {
  const local = $("#clone-form").elements.provider.value === "cosyvoice";
  $("#clone-provider-note").textContent = local ? "在本机登记已授权音色，声音样本用于 CosyVoice 合成。请先独立启动本机 CosyVoice 服务；此流程不调用云端 API，仍需提交真实授权录音与用途声明。" : "授权录音和声音样本将上传至云端。服务需支持声音克隆且账户具备相应权限，可能产生费用。";
  $("#consent-recording-note").textContent = local ? "上传权利人清晰声明允许按所填用途合成其声音的真实录音，录音与授权范围需一致。" : "上传权利人本人清晰朗读服务商指定同意声明的录音。";
  $('#clone-form button[type="submit"]').textContent = local ? "登记本地授权音色" : "上传并创建音色";
}
$("#clone-form").elements.provider.addEventListener("change", updateCloneProvider);
window.addEventListener("beforeunload", event => { if (state.dirty || state.savePromise) { event.preventDefault(); event.returnValue = ""; } });
document.addEventListener("keydown", event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    event.preventDefault();
    if (state.project && !locked()) flushEdits().then(() => toast("项目已保存")).catch(error => toast(error.message, true));
  }
});
async function initialize() {
  hydrateIcons();
  updateImportMode();
  const results = await Promise.allSettled([api("/api/health"), api("/api/settings"), api("/api/projects?summary=true")]);
  if (results[0].status === "fulfilled") {
    state.health = results[0].value;
    const h = state.health;
    $("#capability-note").innerHTML = `${icon("hard-drive")}<span>${h.ffmpeg && h.ffprobe ? "本地音视频引擎已就绪" : "FFmpeg / FFprobe 尚未就绪"}<br>系统音色 ${(h.system_voices || []).length} 个 · ${h.local_asr ? "本地识别可用" : "本地识别待配置"}</span>`;
    if (h.languages && typeof h.languages === "object") {
      $("#import-form").elements.target_language.innerHTML = Object.entries(h.languages).map(([code, label]) => `<option value="${esc(code)}"${code === "zh-CN" ? " selected" : ""}>${esc(label)}</option>`).join("");
    }
  } else $("#capability-note").innerHTML = `${icon("hard-drive")}<span>本地服务暂不可用</span>`;
  if (results[1].status === "fulfilled") state.settings = results[1].value;
  if (results[2].status === "fulfilled") {
    state.projects = Array.isArray(results[2].value) ? results[2].value.map(projectSummary) : [];
    renderProjectList();
  }
  const error = results.find(r => r.status === "rejected");
  if (error) { $("#connection-error").textContent = error.reason.message; $("#connection-error").classList.remove("hidden"); }
  renderControls();
  const requestedProject = new URL(window.location.href).searchParams.get("project");
  if (requestedProject && state.projects.some(project => project.id === requestedProject)) {
    try { await loadProject(requestedProject); } catch (error) { toast(error.message, true); }
  }
}
window.yingyiDesktopState = () => ({ dirty: Boolean(state.dirty || state.savePromise), running: running(), busy: state.busy });
window.yingyiDesktopPrepareClose = () => {
  window.yingyiDesktopCloseResult = null;
  if (state.busy) { window.yingyiDesktopCloseResult = { ok: false, error: "正在提交操作，请稍后关闭。" }; return; }
  flushEdits().then(() => { window.yingyiDesktopCloseResult = { ok: true }; }).catch(error => { window.yingyiDesktopCloseResult = { ok: false, error: error.message }; });
};
initialize();

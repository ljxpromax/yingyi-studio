from __future__ import annotations

import json
import logging
import mimetypes
import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date
from hashlib import file_digest, sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import integrations, media, providers, store
from .models import (
    Authorization, ExportRequest, ProjectUpdate, Segment, SegmentEdits, SettingsUpdate,
    Speaker, SynthesizeRequest, TranscribeRequest, narrator,
)
from .subtitles import parse_subtitles

log = logging.getLogger("yingyi")
STATIC = Path(__file__).parent / "static"
STATIC.mkdir(exist_ok=True)
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="yingyi")
MAX_VIDEO_BYTES = 2 * 1024**3
# Increment when the one-click SAPI or clip rendering rules change.
_MOVIE_CLIP_RENDER_VERSION = 1
_MOVIE_CHECKPOINT_CLIPS = 16
_MOVIE_CHECKPOINT_SECONDS = 10
_MOVIE_GAP_NOTICE = "中文朗读已延伸至后方空白，请听审画面同步"
LANGUAGES = {"zh-CN": "简体中文", "zh-TW": "繁體中文", "en-US": "English", "ja-JP": "日本語",
             "ko-KR": "한국어", "es-ES": "Español", "fr-FR": "Français", "de-DE": "Deutsch"}
VOICE_CACHE: list[dict] | None = None
VOICE_LOCK = threading.Lock()


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.recover_interrupted_jobs()
    yield


app = FastAPI(title="影译 Studio", version="0.1.0", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"])


@app.middleware("http")
async def local_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
        parsed = urlsplit(origin)
        # A different localhost port is another application and is not trusted.
        if parsed.netloc.lower() != request.headers.get("host", "").lower():
            return JSONResponse({"detail": "不接受其他网站发起的写入请求"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    messages = []
    for item in exc.errors():
        location = ".".join(str(x) for x in item["loc"] if x != "body")
        messages.append(f"{location}：{item['msg']}")
    return JSONResponse({"detail": "；".join(messages)}, status_code=422)


@app.exception_handler(KeyError)
async def key_error(_: Request, __: KeyError):
    return JSONResponse({"detail": "项目不存在"}, status_code=404)


@app.exception_handler(ValueError)
async def value_error(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


def get_voices() -> list[dict]:
    global VOICE_CACHE
    with VOICE_LOCK:
        if VOICE_CACHE is None:
            VOICE_CACHE = media.system_voices()
        return VOICE_CACHE


def file_url(project_id: str, name: str) -> str:
    return f"/api/projects/{project_id}/files/{name.replace(chr(92), '/')}"


def idle_job() -> dict:
    return {"status": "idle", "action": "", "progress": 0, "message": "", "error": None}


def ensure_idle(project: dict) -> None:
    if project.get("job", {}).get("status") == "running":
        raise HTTPException(409, "项目正在处理，请等待当前步骤结束")


def invalidate(project: dict, ids: set[str] | None = None) -> None:
    for segment in project["segments"]:
        if ids is None or segment["id"] in ids:
            segment["audio_url"] = None
            segment["generated_duration_ms"] = None
            segment.pop("clip_file", None)
            segment.pop("movie_clip_stamp", None)
            segment["status"] = "draft" if not segment.get("flags") else "review"
    project["outputs"] = []


def safe_job_error(exc: Exception, settings: dict) -> str:
    message = str(exc) or type(exc).__name__
    if settings.get("api_key"):
        message = message.replace(settings["api_key"], "[已隐藏凭据]")
    return message[:1200]


def start_job(project_id: str, action: str, operation) -> dict:
    settings = store.get_settings(include_key=True)
    with store.lock(project_id):
        project = store.read(project_id)
        ensure_idle(project)
        project["job"] = {"status": "running", "action": action, "progress": 0, "message": "正在准备…", "error": None}
        job = store.begin_job(project)
        snapshot = store.public(project)
    folder = store.project_dir(project_id)

    def progress(percent: int, message: str, *, stage: str | None = None):
        changes = {"progress": max(0, min(int(percent), 99)), "message": message}
        if stage:
            changes["stage"] = stage
        store.update_job(project_id, job, **changes)

    def fail(exc: Exception) -> None:
        message = safe_job_error(exc, settings)
        log.warning("%s failed (%s): %s", action, project_id, message)
        with store.lock(project_id):
            current = store.read(project_id)
            current["job"].update(status="failed", message="处理未完成", error=message)
            store.finish_job(current)

    def work():
        try:
            result = operation(project, folder, settings, progress)
            with store.lock(project_id):
                current = store.read(project_id)
                result["revision"] = current["revision"]
                result["job"] = {"status": "completed", "action": action, "progress": 100,
                                 "message": ("中文版 MP4 已生成，机器初稿待听审" if action == "chinese-movie"
                                             else "处理完成"), "error": None}
                if current["job"].get("stage"):
                    result["job"]["stage"] = current["job"]["stage"]
                store.finish_job(result)
                if action == "transcribe":
                    providers.clear_local_asr_checkpoints(folder)
        except Exception as exc:
            fail(exc)

    try:
        POOL.submit(work)
    except RuntimeError as exc:
        fail(exc)
        raise HTTPException(503, "后台任务暂时无法启动，请稍后重试") from exc
    return snapshot


def validate_authorization(speaker: dict, project: dict) -> None:
    if speaker["voice_provider"] not in {"custom", "cosyvoice"}:
        return
    auth = speaker.get("authorization") or {}
    registered = project.get("voice_registry", {}).get(speaker["voice_id"])
    if not registered or not auth.get("confirmed"):
        raise ValueError(f"{speaker['name']}：请先提交授权录音与声音样本，创建授权音色")
    if registered.get("provider", "custom") != speaker["voice_provider"]:
        raise ValueError("声音授权记录与当前引擎不一致")
    if auth.get("consent_id") != registered["consent_id"]:
        raise ValueError("声音授权记录与当前音色不一致")
    if not registered.get("expires_at") or date.fromisoformat(registered["expires_at"]) < date.today():
        raise ValueError(f"{speaker['name']}：声音授权已到期，请更新授权后重新创建音色")
    for field in ("holder", "scope", "expires_at"):
        if auth.get(field) != registered.get(field):
            raise ValueError("授权资料须与创建音色时的记录一致")


def validate_project(project: dict) -> None:
    segments = project["segments"]
    speakers = project["speakers"]
    ids = {s["id"] for s in segments}
    speaker_ids = {s["id"] for s in speakers}
    if len(ids) != len(segments) or len(speaker_ids) != len(speakers):
        raise ValueError("台词或角色编号不能重复")
    for segment in segments:
        Segment.model_validate(segment)
        if segment["end_ms"] > project["media"]["duration_ms"] + 40:
            raise ValueError("台词结束时间超出视频长度")
        if segment["speaker_id"] not in speaker_ids:
            raise ValueError("台词引用了不存在的角色，请先重新分配该角色的台词")
    for speaker in speakers:
        Speaker.model_validate(speaker)
        validate_authorization(speaker, project)


@app.get("/api/health")
def health():
    try:
        voices = get_voices()
    except Exception:
        voices = []
    return {"ok": True, "ffmpeg": bool(shutil.which("ffmpeg")), "ffprobe": bool(shutil.which("ffprobe")),
            "system_voices": voices, **providers.capabilities(), "languages": LANGUAGES,
            "cosyvoice": integrations.cosyvoice_status(store.get_settings()),
            "version": "0.1.0"}


@app.get("/api/settings")
def settings_get():
    return store.get_settings()


@app.put("/api/settings")
def settings_put(value: SettingsUpdate):
    return store.update_settings(value.model_dump())


@app.get("/api/projects")
def projects_list(summary: bool = False):
    return store.summaries() if summary else store.listing()


async def save_upload(upload: UploadFile, destination: Path, limit: int) -> None:
    size = 0
    try:
        with destination.open("wb") as handle:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"文件超过允许大小（{limit // 1024 // 1024} MB）")
                handle.write(chunk)
        if not size:
            raise HTTPException(400, "文件内容为空")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()


def create_project(project_id: str, name: str, source_name: str, source_file: str, info: dict,
                   target_language: str, **extra) -> dict:
    project = {
        "id": project_id, "name": name[:160], "source_name": source_name,
        "source_file": source_file, "video_url": file_url(project_id, source_file),
        "created_at": store.now(), "updated_at": store.now(), "revision": 0,
        "target_language": target_language, "media": info, "segments": [],
        "speakers": [narrator()], "outputs": [], "job": idle_job(),
        "voice_registry": {}, "rights_confirmed": True, **extra,
    }
    return store.save(project)


@app.post("/api/projects")
async def project_upload(file: UploadFile = File(...), target_language: str = Form("zh-CN"),
                         name: str = Form(""), rights_confirmed: str = Form("false")):
    if rights_confirmed.lower() != "true":
        raise HTTPException(400, "请确认你有权处理和翻译此影视素材")
    if target_language not in LANGUAGES:
        raise HTTPException(400, "暂不支持此目标语言")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".mp4", ".mov", ".mkv", ".webm", ".avi"}:
        raise HTTPException(400, "请导入 MP4、MOV、MKV、WebM 或 AVI 视频")
    project_id = uuid4().hex
    folder = store.project_dir(project_id)
    folder.mkdir(parents=True)
    source_file = f"source{suffix}"
    source_name = Path((file.filename or "视频").replace("\\", "/")).name
    await save_upload(file, folder / source_file, MAX_VIDEO_BYTES)
    try:
        info = await run_in_threadpool(media.probe, folder / source_file)
        if not info.get("width") or not info.get("height"):
            raise ValueError("文件没有可用视频画面")
        if not info.get("has_audio"):
            raise ValueError("文件没有音轨，无法识别英文对白")
        if not info.get("duration_ms") or info["duration_ms"] > 6 * 60 * 60 * 1000:
            raise ValueError("首版支持时长大于零且不超过 6 小时的视频")
    except Exception as exc:
        (folder / source_file).unlink(missing_ok=True)
        raise HTTPException(400, str(exc)) from exc
    preview_file = await run_in_threadpool(media.ensure_preview, folder / source_file, folder)
    return store.public(create_project(project_id, name.strip() or Path(source_name).stem,
                                       source_name, source_file, info, target_language,
                                       preview_file=preview_file, video_url=file_url(project_id, preview_file)))


@app.post("/api/projects/demo")
def project_demo():
    project_id = uuid4().hex
    folder = store.project_dir(project_id)
    folder.mkdir(parents=True)
    # A placeholder project is immediately available while real media is generated.
    project = create_project(project_id, "海岸来信 · 本地示例", "本地生成的示例影片",
                             "source.mp4", {"duration_ms": 26000, "width": 1280, "height": 720,
                                            "fps": 24, "has_audio": True}, "zh-CN", is_demo=True)

    def make_demo(value, workdir, _settings, progress):
        progress(10, "正在用系统声音生成英文示例与视频画面…")
        result = media.create_demo(workdir)
        value.update(result)
        value["video_url"] = file_url(project_id, value["source_file"])
        if not any(s["id"] == "narrator" for s in value["speakers"]):
            value["speakers"].insert(0, narrator())
        value["segments"] = [Segment.model_validate(s).model_dump() for s in value["segments"]]
        value["speakers"] = [Speaker.model_validate(s).model_dump() for s in value["speakers"]]
        value["demo_note"] = "画面和英文系统语音在本机生成，中英台词预先编写，用于试用编辑与配音流程。"
        return value

    return start_job(project["id"], "demo", make_demo)


@app.get("/api/projects/{project_id}")
def project_get(project_id: str, summary: bool = False):
    if summary:
        return store.read_summary(project_id)
    return store.public(store.read(project_id))


@app.get("/api/projects/{project_id}/job")
def project_job(project_id: str):
    return store.job_status(project_id)


def project_for_edit(project_id: str, revision: int) -> dict:
    """Read and check the project while the caller holds the project lock."""
    value = store.read(project_id)
    ensure_idle(value)
    if revision != value["revision"]:
        raise HTTPException(409, "项目已有更新，请重新载入后再保存，避免覆盖其他修改")
    return value


def restore_segment_state(segment: dict, previous: dict, *, voice_changed: bool = False) -> bool:
    timing_changed = any(segment.get(key) != previous.get(key) for key in ("start_ms", "end_ms"))
    invalid = voice_changed or timing_changed or any(
        segment.get(key) != previous.get(key) for key in ("text", "translation", "speaker_id")
    )
    if invalid:
        # Never keep stale duration warnings after replacing a line.
        segment["flags"] = [flag for flag in segment.get("flags", [])
                            if not any(text in flag for text in ("超窗", "超时", "时长超", "语速", "超出时间窗"))]
    # Generated audio and the original ASR time are managed by the server.
    segment["audio_url"] = previous.get("audio_url")
    segment["generated_duration_ms"] = previous.get("generated_duration_ms")
    if previous.get("clip_file"):
        segment["clip_file"] = previous["clip_file"]
        if "movie_clip_stamp" in previous:
            segment["movie_clip_stamp"] = previous["movie_clip_stamp"]
    if timing_changed:
        segment.pop("source_end_ms", None)
    elif previous.get("source_end_ms") is not None:
        segment["source_end_ms"] = previous["source_end_ms"]
    return invalid


@app.put("/api/projects/{project_id}")
def project_update(project_id: str, changes: ProjectUpdate):
    with store.lock(project_id):
        value = project_for_edit(project_id, changes.revision)
        previous_segments = {s["id"]: s for s in value["segments"]}
        previous_speakers = {s["id"]: s for s in value["speakers"]}
        old_language = value["target_language"]
        if changes.name is not None:
            value["name"] = changes.name
        if changes.target_language is not None:
            if changes.target_language not in LANGUAGES:
                raise HTTPException(400, "暂不支持此目标语言")
            value["target_language"] = changes.target_language
        if changes.speakers is not None:
            value["speakers"] = [s.model_dump() for s in changes.speakers]
            if not any(s["id"] == "narrator" for s in value["speakers"]):
                value["speakers"].insert(0, narrator())
        if changes.segments is not None:
            value["segments"] = [s.model_dump() for s in changes.segments]
        changed_voices = {
            s["id"] for s in value["speakers"]
            if any(s.get(k) != previous_speakers.get(s["id"], {}).get(k)
                   for k in ("voice_id", "voice_provider", "authorization"))
        }
        invalid = set()
        for segment in value["segments"]:
            old = previous_segments.get(segment["id"], {})
            if restore_segment_state(segment, old, voice_changed=segment["speaker_id"] in changed_voices):
                invalid.add(segment["id"])
        if old_language != value["target_language"]:
            for segment in value["segments"]:
                segment["translation"] = ""
            invalid = {s["id"] for s in value["segments"]}
        if invalid:
            invalidate(value, invalid)
        elif changes.segments is not None or changes.speakers is not None or changes.name is not None:
            value["outputs"] = []
        value["segments"].sort(key=lambda s: (s["start_ms"], s["end_ms"]))
        validate_project(value)
        return store.public(store.save(value))


@app.patch("/api/projects/{project_id}/segments")
def project_edit_segments(project_id: str, changes: SegmentEdits):
    with store.lock(project_id):
        value = project_for_edit(project_id, changes.revision)
        positions = {segment["id"]: index for index, segment in enumerate(value["segments"])}
        speaker_ids = {speaker["id"] for speaker in value["speakers"]}
        for speaker in value["speakers"]:
            validate_authorization(speaker, value)
        updated = {}
        invalid = set()
        for edit in changes.segments:
            if edit.id in updated or edit.id not in positions:
                raise ValueError("台词编号重复或不存在，请重新载入项目")
            if edit.end_ms > value["media"]["duration_ms"] + 40:
                raise ValueError("台词结束时间超出视频长度")
            if edit.speaker_id not in speaker_ids:
                raise ValueError("台词引用了不存在的角色，请先重新分配该角色的台词")
            position = positions[edit.id]
            previous = value["segments"][position]
            segment = {**previous, **edit.model_dump()}
            if restore_segment_state(segment, previous):
                invalid.add(edit.id)
            value["segments"][position] = updated[edit.id] = segment
        value["outputs"] = []
        if invalid:
            invalidate(value, invalid)
        value["segments"].sort(key=lambda segment: (segment["start_ms"], segment["end_ms"]))
        store.save(value)
        return store.public({"revision": value["revision"], "updated_at": value["updated_at"],
                             "segments": list(updated.values())})


@app.post("/api/projects/{project_id}/transcribe")
def project_transcribe(project_id: str, options: TranscribeRequest):
    def work(value, folder, settings, progress):
        if options.provider:
            settings["asr_provider"] = options.provider
        result = providers.transcribe(folder / value["source_file"], folder, settings, progress)
        speakers = [Speaker.model_validate(s).model_dump() for s in result["speakers"]]
        if not any(s["id"] == "narrator" for s in speakers):
            speakers.insert(0, narrator())
        value["speakers"] = speakers
        value["segments"] = [Segment.model_validate(s).model_dump() for s in result["segments"]]
        invalidate(value)
        validate_project(value)
        return value
    return start_job(project_id, "transcribe", work)


@app.post("/api/projects/{project_id}/translate")
def project_translate(project_id: str):
    def work(value, _folder, settings, progress):
        if not value["segments"]:
            raise ValueError("请先识别或导入英文台词")
        translations = providers.translate(value["segments"], value["target_language"], settings, progress)
        if set(translations) != {s["id"] for s in value["segments"]}:
            raise ValueError("翻译返回的台词编号不完整，原有译文已保留，请重试")
        for segment in value["segments"]:
            if not isinstance(translations[segment["id"]], str) or not translations[segment["id"]].strip():
                raise ValueError("翻译服务返回空译文，原有译文已保留")
            segment["translation"] = translations[segment["id"]].strip()
        invalidate(value)
        validate_project(value)
        return value
    return start_job(project_id, "translate", work)


@app.post("/api/projects/{project_id}/synthesize")
def project_synthesize(project_id: str, options: SynthesizeRequest):
    def work(value, folder, settings, progress):
        selected = set(options.segment_ids) if options.segment_ids is not None else None
        if selected is not None and not selected.issubset({s["id"] for s in value["segments"]}):
            raise ValueError("要合成的台词编号不存在")
        segments = [s for s in value["segments"] if selected is None or s["id"] in selected]
        if not segments:
            raise ValueError("没有待合成台词，请先识别、导入或添加台词")
        speakers = {s["id"]: s for s in value["speakers"]}
        voices = {v["id"]: v for v in get_voices()}
        for segment in segments:
            if not segment["translation"].strip():
                raise ValueError(f"第 {value['segments'].index(segment) + 1} 句缺少译文，请填写后生成")
            speaker = speakers[segment["speaker_id"]]
            validate_authorization(speaker, value)
            if speaker["voice_provider"] == "system":
                voice = voices.get(speaker["voice_id"])
                if not voice:
                    raise ValueError(f"系统声音 {speaker['voice_id']} 不可用，请在人物面板选择已安装声音")
                if voice.get("language", "").split("-")[0].lower() != value["target_language"].split("-")[0].lower():
                    raise ValueError(f"{speaker['name']} 的系统声音与目标语言不匹配，请选择对应语言声音")
            elif speaker["voice_provider"] != "cosyvoice" and not settings.get("api_key"):
                raise ValueError("云端配音需要先在设置中配置 API Key")
        generation = uuid4().hex
        clips = folder / "clips" / generation
        clips.mkdir(parents=True, exist_ok=True)
        raw_dir = folder / "work"
        raw_dir.mkdir(exist_ok=True)
        with media.speech_session():
            for index, segment in enumerate(segments):
                progress(5 + int(index / len(segments) * 90), f"正在合成第 {index + 1} / {len(segments)} 句…")
                speaker = speakers[segment["speaker_id"]]
                raw = raw_dir / f"{segment['id']}-{uuid4().hex[:8]}.wav"
                if speaker["voice_provider"] == "system":
                    media.synthesize_system(segment["translation"], speaker["voice_id"], raw)
                elif speaker["voice_provider"] == "cosyvoice":
                    registered = value["voice_registry"][speaker["voice_id"]]
                    integrations.synthesize_cosyvoice(segment["translation"], folder / registered["reference_file"], raw, settings)
                else:
                    providers.synthesize_cloud(segment["translation"], speaker, raw, settings)
                try:
                    result = media.render_segment(raw, clips / f"{segment['id']}.wav",
                                                  segment["end_ms"] - segment["start_ms"])
                finally:
                    raw.unlink(missing_ok=True)
                segment["generated_duration_ms"] = result["duration_ms"]
                segment["clip_file"] = f"clips/{generation}/{segment['id']}.wav"
                segment["audio_url"] = file_url(project_id, segment["clip_file"])
                segment.pop("movie_clip_stamp", None)
                preserved = [f for f in segment.get("flags", [])
                             if not any(t in f for t in ("超窗", "超时", "时长超", "语速", "超出时间窗"))]
                segment["flags"] = list(dict.fromkeys(preserved + result.get("flags", [])))
                # Identification warnings remain visible; user can explicitly mark them reviewed.
                segment["status"] = "review" if segment["flags"] else "ready"
        value["outputs"] = []
        return value
    return start_job(project_id, "synthesize", work)


def _movie_clip_stamp(segment: dict, voice_id: str, clip: Path) -> str:
    fields = [
        _MOVIE_CLIP_RENDER_VERSION, voice_id, segment["speaker_id"], segment["translation"],
        segment["start_ms"], segment.get("source_end_ms"), segment["end_ms"],
        segment["generated_duration_ms"], segment["clip_file"],
    ]
    stamp = sha256(json.dumps(fields, ensure_ascii=False).encode("utf-8"))
    with clip.open("rb") as audio:
        return file_digest(audio, lambda: stamp).hexdigest()


def _reusable_movie_clip(folder: Path, segment: dict, voice_id: str, gap_end: int) -> bool:
    stamp = segment.get("movie_clip_stamp")
    if not stamp or not segment.get("clip_file") or not segment.get("audio_url") or not segment["translation"].strip():
        return False
    end = segment["end_ms"]
    original_end = segment.get("source_end_ms", end)
    if not segment["start_ms"] < original_end <= end or (end > original_end and end > gap_end):
        return False
    try:
        clip = media._segment_clip_path(folder, segment)
        frames, _ = media._clip_info(clip)
        duration = (frames * 1000 + media.SAMPLE_RATE - 1) // media.SAMPLE_RATE
        return (
            0 < duration <= end - segment["start_ms"]
            and duration == segment.get("generated_duration_ms")
            and _movie_clip_stamp(segment, voice_id, clip) == stamp
        )
    except (OSError, ValueError, media.MediaError):
        return False


@app.post("/api/projects/{project_id}/chinese-movie")
def project_chinese_movie(project_id: str):
    """Produce a Chinese movie draft locally, reusing edited lines on retries."""
    existing = store.read(project_id)
    ensure_idle(existing)
    if existing["target_language"] != "zh-CN":
        raise HTTPException(400, "一键中文版目前支持简体中文，请先将项目目标语言改为简体中文")
    if not existing.get("rights_confirmed"):
        raise HTTPException(400, "请先确认你有权处理和翻译此影视素材")

    def work(value, folder, settings, progress):
        # Never use a previously configured cloud engine or character clone for
        # this basic local workflow. Selecting it cannot incur a provider charge.
        settings = {**settings, "asr_provider": "local", "translation_provider": "local", "api_key": ""}
        voices = [v for v in get_voices() if v.get("language", "").lower().startswith("zh")]
        if not voices:
            raise ValueError("未找到中文系统声音，请在 Windows 中安装中文语音后重试")
        default_voice_id = next((v for v in voices if v.get("language", "").lower() == "zh-cn"), voices[0])["id"]
        installed_voice_ids = {voice["id"] for voice in voices}

        def checkpoint():
            # Save each finished phase (and partially synthesized clips) so a
            # retry can reuse human edits without a new recognition pass.
            with store.lock(project_id):
                current = store.read(project_id)
                value["revision"] = current["revision"]
                value["job"] = current["job"]
                store.save(value)

        def phase(stage, lower, upper):
            return lambda percent, message: progress(
                lower + int(max(0, min(percent, 100)) * (upper - lower) / 100),
                message, stage=stage,
            )

        progress(1, "正在准备英文电影识别…", stage="transcribe")
        recognized_here = not value["segments"]
        if recognized_here:
            result = providers.transcribe(folder / value["source_file"], folder, settings,
                                          phase("transcribe", 1, 34))
            value["segments"] = [Segment.model_validate(s).model_dump() for s in result["segments"]]
            value["speakers"] = [Speaker.model_validate(s).model_dump() for s in result["speakers"]]
        if not value["segments"]:
            raise ValueError("没有识别到英文对白，请检查电影原声或在高级编辑中导入英文字幕")
        if not any(s["id"] == "narrator" for s in value["speakers"]):
            value["speakers"].insert(0, narrator())
        voice_by_speaker = {}
        for speaker in value["speakers"]:
            voice_id = speaker.get("voice_id")
            if speaker.get("voice_provider") != "system" or voice_id not in installed_voice_ids:
                voice_id = default_voice_id
            voice_by_speaker[speaker["id"]] = voice_id
            speaker.update(voice_provider="system", voice_id=voice_id, authorization=None)
        source_sound_note = ("已混入用户提供的背景音轨。" if value.get("background_audio")
                             else "无独立背景音轨时仅输出中文配音。")
        value.update(movie_mode="chinese_draft", machine_draft=True, review_status="pending",
                     movie_note=f"中文系统配音机器初稿，待听审。{source_sound_note}")
        segments = value["segments"]
        segments.sort(key=lambda s: (s["start_ms"], s["end_ms"]))
        validate_project(value)
        source_duration = value["media"]["duration_ms"]
        pending_clips = []
        for index, segment in enumerate(segments):
            next_start = segments[index + 1]["start_ms"] if index + 1 < len(segments) else source_duration
            original_end = segment.get("source_end_ms", segment["end_ms"])
            gap_end = min(next_start, original_end + 10000, source_duration)
            if not _reusable_movie_clip(folder, segment, voice_by_speaker[segment["speaker_id"]], gap_end):
                # A previous extension belongs to its old audio and following gap.
                segment.pop("source_end_ms", None)
                if segment["start_ms"] < original_end < segment["end_ms"]:
                    segment["end_ms"] = original_end
                pending_clips.append((index, gap_end))
        pending_ids = {segments[index]["id"] for index, _ in pending_clips}
        invalidate(value, pending_ids)
        checkpoint()
        if recognized_here:
            providers.clear_local_asr_checkpoints(folder)

        progress(35, "正在将英文对白翻译为中文；保留已编辑的译文…", stage="translate")
        pending = [s for s in value["segments"] if not s["translation"].strip()]
        if pending:
            translations = providers.translate(pending, "zh-CN", settings, phase("translate", 35, 59))
            if set(translations) != {s["id"] for s in pending} or any(
                not isinstance(text, str) or not text.strip() for text in translations.values()
            ):
                raise ValueError("翻译返回的台词编号不完整或译文为空；英文台词已保留，请重试")
            for segment in pending:
                segment["translation"] = translations[segment["id"]].strip()
        # Provider output still has to meet the same text/timing constraints as
        # a hand-edited project before any audio generation is attempted.
        validate_project(value)
        for segment in value["segments"]:
            segment["status"] = "review"
            retained = segment.get("flags", [])
            if segment["id"] in pending_ids:
                retained = [flag for flag in retained if flag != _MOVIE_GAP_NOTICE
                            and not any(text in flag for text in ("超窗", "超时", "时长超", "语速", "超出时间窗"))]
            segment["flags"] = list(dict.fromkeys(retained + ["机器中文配音初稿，待听审"]))
        checkpoint()

        progress(60, "正在使用普通中文系统声音生成配音…", stage="synthesize")
        generation = uuid4().hex
        clips = folder / "clips" / generation
        raw_dir = folder / "work"
        if pending_clips:
            clips.mkdir(parents=True, exist_ok=True)
            raw_dir.mkdir(exist_ok=True)
        overflow = []
        last_checkpoint = monotonic()
        try:
            with media.speech_session():
                for count, (index, gap_end) in enumerate(pending_clips):
                    segment = segments[index]
                    progress(60 + int(count / len(pending_clips) * 27),
                             f"正在生成中文配音 {count + 1} / {len(pending_clips)}…", stage="synthesize")
                    raw = raw_dir / f"movie-{uuid4().hex}.wav"
                    clip = clips / f"{segment['id']}.wav"
                    voice_id = voice_by_speaker[segment["speaker_id"]]
                    try:
                        media.synthesize_system(segment["translation"], voice_id, raw)
                        window = segment["end_ms"] - segment["start_ms"]
                        result = media.render_segment(raw, clip, window)
                        if result["duration_ms"] > window and gap_end > segment["end_ms"]:
                            # Borrow only a following silent gap, up to ten seconds.
                            # render_segment caps acceleration at 1.25x and never
                            # trims speech. Re-render with the larger window to keep
                            # the normal rate where the available gap allows it.
                            result = media.render_segment(raw, clip, gap_end - segment["start_ms"])
                            extended_end = min(gap_end, segment["start_ms"] + result["duration_ms"])
                            if extended_end > segment["end_ms"]:
                                segment["source_end_ms"] = segment["end_ms"]
                                segment["end_ms"] = extended_end
                                segment["flags"].append(_MOVIE_GAP_NOTICE)
                        segment["generated_duration_ms"] = result["duration_ms"]
                        segment["clip_file"] = f"clips/{generation}/{segment['id']}.wav"
                        segment["audio_url"] = file_url(project_id, segment["clip_file"])
                        segment["flags"] = list(dict.fromkeys(segment["flags"] + result.get("flags", [])))
                        if result["duration_ms"] > segment["end_ms"] - segment["start_ms"]:
                            overflow.append(index + 1)
                        else:
                            segment["movie_clip_stamp"] = _movie_clip_stamp(segment, voice_id, clip)
                    finally:
                        raw.unlink(missing_ok=True)
                    if (count + 1) % _MOVIE_CHECKPOINT_CLIPS == 0 or monotonic() - last_checkpoint >= _MOVIE_CHECKPOINT_SECONDS:
                        checkpoint()
                        last_checkpoint = monotonic()
        finally:
            checkpoint()
        if overflow:
            lines = "、".join(str(n) for n in overflow[:12])
            raise ValueError(f"第 {lines} 句中文配音仍超出可用时间窗，已保留完整语音和台词。请精简这些句子的译文后重试；未截断尾字或过度加速。")

        progress(88, "正在合成中文版 MP4 和时间轴；机器初稿待听审…", stage="export")
        validate_project(value)
        outputs = media.render_exports(value, folder, "mp4", False, allow_draft=True)
        value["outputs"] = [{**item, "url": file_url(project_id, item.get("path", item["name"]))}
                            for item in outputs]
        return value

    return start_job(project_id, "chinese-movie", work)


def _background_project(project_id: str, revision: int) -> dict:
    project = store.read(project_id)
    ensure_idle(project)
    if project["revision"] != revision:
        raise HTTPException(409, "项目已有更新，请重新载入后再修改背景音轨")
    return project


def _remove_background_file(folder: Path, track: dict | None) -> None:
    if track:
        try:
            media.background_audio_path(folder, track["filename"]).unlink(missing_ok=True)
        except (OSError, media.MediaError):
            log.warning("Could not remove previous background audio for %s", folder.name)


@app.post("/api/projects/{project_id}/background-audio")
async def project_background_upload(project_id: str, file: UploadFile = File(...), revision: int = Form(...),
                                    rights_confirmed: bool = Form(False), gain_db: int = Form(-12, ge=-30, le=0)):
    project = _background_project(project_id, revision)
    if not rights_confirmed or not project.get("rights_confirmed"):
        raise HTTPException(400, "请确认有权使用此独立音轨，且音轨不包含原片对白")
    source_name = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(source_name).suffix.lower()
    if suffix not in media.BACKGROUND_AUDIO_SUFFIXES:
        raise HTTPException(400, "请选择 WAV、MP3、M4A、AAC、FLAC、OGG 或 Opus 音频")
    folder = store.project_dir(project_id)
    filename = f"{uuid4().hex}{suffix}"
    with tempfile.TemporaryDirectory(prefix="background-upload-", dir=folder) as temporary:
        staged = Path(temporary) / filename
        await save_upload(file, staged, MAX_VIDEO_BYTES)
        try:
            duration = await run_in_threadpool(media.probe_background_audio, staged)
            target = media.background_audio_path(folder, filename)
        except media.MediaError as exc:
            raise HTTPException(400, str(exc)) from exc
        with store.lock(project_id):
            project = _background_project(project_id, revision)
            previous = project.get("background_audio")
            target.parent.mkdir(exist_ok=True)
            staged.replace(target)
            project["background_audio"] = {
                "filename": filename, "source_name": source_name[:255], "duration_ms": duration, "gain_db": gain_db,
            }
            project["outputs"] = []
            try:
                store.save(project)
            except Exception:
                target.unlink(missing_ok=True)
                raise
    _remove_background_file(folder, previous)
    return store.public(project)


@app.delete("/api/projects/{project_id}/background-audio")
def project_background_remove(project_id: str, revision: int):
    with store.lock(project_id):
        project = _background_project(project_id, revision)
        previous = project.pop("background_audio", None)
        if previous:
            project["outputs"] = []
            store.save(project)
    _remove_background_file(store.project_dir(project_id), previous)
    return store.public(project)


@app.post("/api/projects/{project_id}/export")
def project_export(project_id: str, options: ExportRequest):
    def work(value, folder, _settings, progress):
        validate_project(value)
        progress(10, "正在检查时间窗并混合角色音轨…")
        outputs = media.render_exports(value, folder, options.format, options.stems)
        value["outputs"] = [
            {**item, "url": file_url(project_id, item.get("path", item["name"]))} for item in outputs
        ]
        return value
    return start_job(project_id, "export", work)


@app.post("/api/projects/{project_id}/subtitles")
async def project_subtitles(project_id: str, file: UploadFile = File(...), mode: str = Form("source")):
    if mode not in {"source", "target"}:
        raise HTTPException(400, "字幕模式必须为 source 或 target")
    if Path(file.filename or "").suffix.lower() not in {".srt", ".vtt"}:
        raise HTTPException(400, "请导入 UTF-8 编码的 SRT 或 VTT 文件")
    content = await file.read(5 * 1024**2 + 1)
    await file.close()
    if len(content) > 5 * 1024**2:
        raise HTTPException(413, "字幕文件不得超过 5 MB")
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "字幕不是 UTF-8 编码，请先转换编码") from exc
    with store.lock(project_id):
        value = store.read(project_id)
        ensure_idle(value)
        segments = parse_subtitles(decoded, value["media"]["duration_ms"])
        if mode == "source":
            value["segments"] = segments
        else:
            if len(segments) != len(value["segments"]):
                raise HTTPException(400, "译文字幕句数必须与原文一致；不同分段请先在台词编辑器调整")
            for old, new in zip(value["segments"], segments):
                if abs(old["start_ms"] - new["start_ms"]) > 100 or abs(old["end_ms"] - new["end_ms"]) > 100:
                    raise HTTPException(400, "译文字幕与原文时间轴不匹配（允许误差 100 ms）")
                old["translation"] = new["text"]
        invalidate(value)
        validate_project(value)
        return store.public(store.save(value))


@app.post("/api/projects/{project_id}/timeline")
async def project_timeline(project_id: str, file: UploadFile = File(...)):
    if Path(file.filename or "").suffix.lower() != ".json":
        raise HTTPException(400, "请导入 WhisperX / SoniTranslate / 影译时间轴 JSON")
    content = await file.read(10 * 1024**2 + 1)
    await file.close()
    if len(content) > 10 * 1024**2:
        raise HTTPException(413, "时间轴文件不得超过 10 MB")
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "时间轴 JSON 必须使用 UTF-8 编码") from exc
    with store.lock(project_id):
        value = store.read(project_id)
        ensure_idle(value)
        segments, speakers = integrations.import_timeline(decoded, value["media"]["duration_ms"])
        value.update(segments=segments, speakers=speakers)
        invalidate(value)
        validate_project(value)
        return store.public(store.save(value))


@app.post("/api/projects/{project_id}/voices/clone")
async def project_clone(project_id: str, speaker_id: str = Form(...), name: str = Form(...),
                        holder: str = Form(...), scope: str = Form(...), expires_at: str = Form(...),
                        confirmed: str = Form("false"), consent_recording: UploadFile = File(...),
                        audio_sample: UploadFile = File(...), provider: str = Form("cloud")):
    if provider not in {"cloud", "cosyvoice"}:
        raise HTTPException(400, "请选择 cloud 或 cosyvoice 声音引擎")
    if confirmed.lower() != "true" or not all(x.strip() for x in (name, holder, scope, expires_at)):
        raise HTTPException(400, "请完整填写权利人、用途和期限，并确认获得该声音的授权")
    auth = Authorization(confirmed=True, holder=holder.strip(), scope=scope.strip(), expires_at=expires_at)
    if date.fromisoformat(auth.expires_at) < date.today():
        raise HTTPException(400, "授权期限已过期")
    value = store.read(project_id)
    ensure_idle(value)
    if speaker_id not in {s["id"] for s in value["speakers"]}:
        raise HTTPException(400, "角色不存在")
    if provider == "cloud" and not store.get_settings()["has_api_key"]:
        raise HTTPException(400, "请先配置具有自定义声音权限的 API Key")
    folder = store.project_dir(project_id) / "private"
    folder.mkdir(exist_ok=True)
    paths = []
    try:
        for label, upload in (("consent", consent_recording), ("sample", audio_sample)):
            suffix = Path(upload.filename or "").suffix.lower()
            if suffix not in {".wav", ".mp3", ".m4a", ".mp4", ".ogg", ".flac", ".webm", ".aac"}:
                raise HTTPException(400, "声音参考文件格式不支持")
            path = folder / f"{label}-{uuid4().hex}{suffix}"
            await save_upload(upload, path, 10 * 1024**2)
            paths.append(path)
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
        raise

    def work(project, _folder, settings, progress):
        keep = False
        try:
            if provider == "cosyvoice":
                progress(10, "正在检查授权录音与本地声音样本…")
                consent_info, sample_info = media.probe(paths[0]), media.probe(paths[1])
                if not consent_info.get("has_audio") or not sample_info.get("has_audio"):
                    raise ValueError("授权录音与参考样本都必须包含可解码音频")
                if not 3000 <= sample_info["duration_ms"] <= 30000:
                    raise ValueError("本地音色参考样本需为 3–30 秒清晰单人讲话")
                if consent_info["duration_ms"] > 120000:
                    raise ValueError("授权录音请控制在 2 分钟内")
                reference = folder / f"reference-{uuid4().hex}.wav"
                media.extract_audio(paths[1], reference)
                result = {"voice_id": "local_ref_" + uuid4().hex,
                          "consent_id": "local_consent_" + uuid4().hex}
                voice_provider = "cosyvoice"
                private = {"reference_file": reference.relative_to(_folder).as_posix(),
                           "consent_file": paths[0].relative_to(_folder).as_posix()}
            else:
                progress(10, "正在提交授权录音并创建自定义声音…")
                result = providers.clone_voice(name, paths[0], paths[1], settings)
                voice_provider, private = "custom", {}
            registered = auth.model_dump()
            registered["consent_id"] = result["consent_id"]
            project.setdefault("voice_registry", {})[result["voice_id"]] = {
                **registered, **private, "provider": voice_provider,
                "name": name[:120], "created_at": store.now(),
            }
            speaker = next(s for s in project["speakers"] if s["id"] == speaker_id)
            speaker.update(voice_provider=voice_provider, voice_id=result["voice_id"], authorization=registered)
            invalidate(project, {s["id"] for s in project["segments"] if s["speaker_id"] == speaker_id})
            keep = provider == "cosyvoice"
            return project
        finally:
            for path in paths[1:] if keep else paths:
                path.unlink(missing_ok=True)

    try:
        return start_job(project_id, "clone", work)
    except BaseException:
        for path in paths:
            path.unlink(missing_ok=True)
        raise


@app.get("/api/projects/{project_id}/files/{filename:path}")
def project_file(project_id: str, filename: str, download: bool = False):
    value = store.read(project_id)
    folder = store.project_dir(project_id).resolve()
    path = (folder / filename).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        raise HTTPException(404, "文件不存在")
    allowed = {value["source_file"]}
    if value.get("preview_file"):
        allowed.add(value["preview_file"])
    for segment in value["segments"]:
        if segment.get("audio_url"):
            allowed.add(segment.get("clip_file", f"clips/{segment['id']}.wav"))
    for output in value["outputs"]:
        allowed.add(output.get("path", output["name"]))
    if path.relative_to(folder).as_posix() not in {n.replace("\\", "/") for n in allowed}:
        raise HTTPException(404, "文件不可用或已因修改而失效，请重新生成")
    return FileResponse(path, filename=path.name,
                        media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                        content_disposition_type="attachment" if download else "inline")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")

"""Small, atomic local project store with optimistic revisions and per-project locks."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("YINGYI_DATA_DIR", ROOT / "data")).resolve()
PROJECTS = DATA / "projects"
PROJECTS.mkdir(parents=True, exist_ok=True)
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_settings_lock = threading.RLock()
_api_key = os.environ.get("OPENAI_API_KEY", "")

DEFAULT_SETTINGS = {
    "base_url": "https://api.openai.com/v1",
    "translation_model": "gpt-4o-mini",
    "transcription_model": "gpt-4o-transcribe-diarize",
    "tts_model": "gpt-4o-mini-tts",
    "asr_provider": "local",
    "translation_provider": "local",
    "whisper_model": "base.en",
    "cosyvoice_url": "http://127.0.0.1:50000",
    "cosyvoice_sample_rate": 24000,
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def project_dir(project_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", project_id):
        raise KeyError("项目不存在")
    return PROJECTS / project_id


def lock(project_id: str) -> threading.RLock:
    project_dir(project_id)
    with _locks_guard:
        return _locks.setdefault(project_id, threading.RLock())


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def read(project_id: str) -> dict:
    with lock(project_id):
        path = project_dir(project_id) / "project.json"
        if not path.is_file():
            raise KeyError("项目不存在")
        return json.loads(path.read_text(encoding="utf-8"))


def save(project: dict) -> dict:
    with lock(project["id"]):
        project["updated_at"] = now()
        project["revision"] = project.get("revision", 0) + 1
        atomic_json(project_dir(project["id"]) / "project.json", project)
        return project


def public(project: dict) -> dict:
    result = copy.deepcopy(project)
    result.pop("voice_registry", None)
    return result


def listing() -> list[dict]:
    projects = []
    for path in PROJECTS.glob("*/project.json"):
        try:
            value = public(read(path.parent.name))
            value["segment_count"] = len(value.get("segments", []))
            projects.append(value)
        except (OSError, ValueError, KeyError):
            continue
    return sorted(projects, key=lambda p: p["updated_at"], reverse=True)


def get_settings(include_key: bool = False) -> dict:
    with _settings_lock:
        settings = DEFAULT_SETTINGS.copy()
        path = DATA / "settings.json"
        if path.is_file():
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                settings.update({k: v for k, v in value.items() if k in DEFAULT_SETTINGS})
            except (ValueError, OSError):
                pass
        settings["has_api_key"] = bool(_api_key)
        if include_key:
            settings["api_key"] = _api_key
        return settings


def update_settings(value: dict) -> dict:
    global _api_key
    with _settings_lock:
        key = value.pop("api_key", None)
        if key is not None:
            _api_key = key.strip()
        atomic_json(DATA / "settings.json", {k: v for k, v in value.items() if k in DEFAULT_SETTINGS})
        return get_settings()


def recover_interrupted_jobs() -> None:
    for project in listing():
        if project.get("job", {}).get("status") == "running":
            value = read(project["id"])
            value["job"] = {
                "status": "failed", "action": value["job"].get("action", ""),
                "progress": value["job"].get("progress", 0),
                "message": "上次处理因服务退出而中断，可重新执行。",
                "error": "服务已重新启动，未将中断任务标记为成功。",
            }
            save(value)

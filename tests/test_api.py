from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app import integrations, main, store
from app.models import SettingsUpdate, narrator


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(store, "_api_key", "")
    monkeypatch.setattr(main, "get_voices", lambda: [])
    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def project(api):
    value = main.create_project(uuid4().hex, "test", "test.mp4", "source.mp4",
                                {"duration_ms": 10000, "has_audio": True}, "zh-CN")
    value["segments"] = [{"id": "s1", "start_ms": 500, "end_ms": 4000,
                          "text": "Hello", "translation": "你好", "speaker_id": "narrator",
                          "status": "ready", "flags": [], "generated_duration_ms": 1000,
                          "audio_url": main.file_url(value["id"], "clips/old/s1.wav"),
                          "clip_file": "clips/old/s1.wav"}]
    return store.save(value)


def test_settings_never_persist_or_return_key(api):
    response = api.put("/api/settings", json={"api_key": "unit-test-secret"})
    assert response.status_code == 200
    assert response.json()["has_api_key"]
    assert "unit-test-secret" not in response.text
    assert "unit-test-secret" not in (store.DATA / "settings.json").read_text()
    assert "api_key" not in api.get("/api/settings").json()


def test_project_summaries_keep_full_api_and_index_legacy_project(api, project, monkeypatch):
    legacy = {**project, "id": uuid4().hex, "name": "Legacy project",
              "updated_at": "2026-01-01T00:00:00+00:00", "voice_registry": {"private": "omit"},
              "job": {"status": "completed", "legacy_detail": "preserve on raw job route"}}
    folder = store.project_dir(legacy["id"])
    store.atomic_json(folder / "project.json", legacy)
    cache = folder / store._SUMMARY_FILE
    assert not cache.exists()

    full = api.get("/api/projects").json()
    assert full[1]["segments"] == legacy["segments"]
    assert "voice_registry" not in full[1]
    detail = f"/api/projects/{legacy['id']}"
    assert api.get(detail).json()["segments"] == legacy["segments"]
    assert api.get(detail + "/job").json() == legacy["job"]
    summaries = api.get("/api/projects?summary=true").json()
    assert [entry["id"] for entry in summaries] == [project["id"], legacy["id"]]
    assert summaries[1] == api.get(detail + "?summary=true").json()
    assert summaries[1]["media"] == {"duration_ms": 10000}
    assert summaries[1]["segment_count"] == 1
    assert summaries[1]["revision"] == legacy["revision"]
    assert summaries[1]["job"] == {"status": "completed"}
    assert not {"segments", "speakers", "outputs", "voice_registry"} & summaries[1].keys()
    assert cache.exists()

    read_text = Path.read_text

    def guard_full_read(path, *args, **kwargs):
        assert path.name != "project.json"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guard_full_read)
    assert api.get("/api/projects?summary=true").json() == summaries
    assert api.get(detail + "?summary=true").json() == summaries[1]
    assert not store.has_running_jobs()
    store.recover_interrupted_jobs()


def test_summary_ignores_stale_partial_cache_and_repairs_authoritative_revision(api, project, monkeypatch):
    project_path = store.project_dir(project["id"]) / "project.json"
    cache = project_path.with_name(store._SUMMARY_FILE)
    old_cache = cache.read_bytes()
    project["name"] = "Renamed after interrupted summary write"
    atomic_json = store.atomic_json

    def fail_summary_only(path, value):
        if path.name == store._SUMMARY_FILE:
            raise OSError("interrupted summary publication")
        return atomic_json(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(store, "atomic_json", fail_summary_only)
        store.save(project)
        assert cache.read_bytes() == old_cache
        saved_file = project_path.read_bytes()
        summary = api.get(f"/api/projects/{project['id']}?summary=true").json()
        assert summary["name"] == project["name"] and summary["revision"] == project["revision"]
        assert project_path.read_bytes() == saved_file

    cache.write_text('{"version":', encoding="utf-8")
    assert api.get("/api/projects?summary=true").json() == [summary]
    assert json.loads(cache.read_text(encoding="utf-8"))["project"] == summary
    assert project_path.read_bytes() == saved_file
    project_path.write_text('{"id":', encoding="utf-8")
    assert api.get("/api/projects?summary=true").json() == []
    assert api.get(f"/api/projects/{project['id']}?summary=true").status_code == 400
    project_path.unlink()
    assert api.get("/api/projects?summary=true").json() == []
    assert api.get(f"/api/projects/{project['id']}?summary=true").status_code == 404


def test_reject_foreign_origin_and_remote_cosy(api):
    assert api.put("/api/settings", json={}, headers={"Origin": "https://foreign.example"}).status_code == 403
    assert api.put("/api/settings", json={"cosyvoice_url": "http://remote.example:50000"}).status_code == 422
    assert api.put("/api/settings", json={"base_url": "http://remote.example"}).status_code == 422


def test_stale_revision_and_audio_invalidation(api, project):
    endpoint = f"/api/projects/{project['id']}"
    old = copy.deepcopy(project["segments"])
    assert api.put(endpoint, json={"revision": 0, "segments": old}).status_code == 409
    old[0].update(translation="改变译文", audio_url="/forged.wav", generated_duration_ms=1,
                  clip_file="../../private/secret.wav", status="ready")
    response = api.put(endpoint, json={"revision": project["revision"], "segments": old})
    assert response.status_code == 200
    segment = response.json()["segments"][0]
    assert segment["audio_url"] is None and segment["generated_duration_ms"] is None
    assert "clip_file" not in segment and segment["status"] != "ready"


def test_review_preserves_only_server_clip(api, project):
    rows = copy.deepcopy(project["segments"])
    rows[0].update(clip_file="../../private.wav", audio_url="/forged.wav", generated_duration_ms=1)
    response = api.put(f"/api/projects/{project['id']}", json={"revision": project["revision"], "segments": rows})
    assert response.status_code == 200
    segment = response.json()["segments"][0]
    assert segment["clip_file"] == "clips/old/s1.wav"
    assert segment["generated_duration_ms"] == 1000


def test_patch_saves_only_changed_cues_and_keeps_legacy_project_access(api, project):
    first = project["segments"][0]
    first.update(source_end_ms=3000, movie_clip_stamp="server-only", flags=["配音超窗", "试听复核"])
    second = {**first, "id": "s2", "start_ms": 5000, "end_ms": 9000, "source_end_ms": 8000,
              "audio_url": main.file_url(project["id"], "clips/old/s2.wav"), "clip_file": "clips/old/s2.wav"}
    project["segments"].append(second)
    project["outputs"] = [{"name": "dubbing.wav"}]
    store.save(project)

    endpoint = f"/api/projects/{project['id']}"
    edited = {**first, "translation": "更新译文", "audio_url": "/forged.wav", "clip_file": "../private/file.wav"}
    payload = {"revision": project["revision"], "segments": [edited]}
    response = api.patch(endpoint + "/segments", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert set(result) == {"revision", "updated_at", "segments"}
    assert result["revision"] == project["revision"] + 1
    changed, = result["segments"]
    assert changed["translation"] == "更新译文" and changed["status"] == "review"
    assert changed["audio_url"] is None and changed["generated_duration_ms"] is None
    assert "clip_file" not in changed and "movie_clip_stamp" not in changed
    assert changed["source_end_ms"] == 3000 and changed["flags"] == ["试听复核"]
    assert api.patch(endpoint + "/segments", json=payload).status_code == 409

    saved = api.get(endpoint).json()
    assert saved["segments"][0] == changed and saved["outputs"] == []
    assert store.read(project["id"])["segments"][1] == second
    assert api.put(endpoint, json={"revision": result["revision"], "name": "Legacy full save"}).status_code == 200


def test_patch_resorts_timed_cue_and_rejects_invalid_rows_atomically(api, project):
    first = project["segments"][0]
    first["source_end_ms"] = 3500
    project["segments"].append({**first, "id": "s2", "start_ms": 5000, "end_ms": 7000, "source_end_ms": 7000})
    store.save(project)
    endpoint = f"/api/projects/{project['id']}/segments"
    edit = {**first, "start_ms": 8000, "end_ms": 9000}

    invalid = ({**edit, "id": "unknown"}, {**edit, "speaker_id": "unknown"}, {**edit, "end_ms": 20000}, edit)
    for bad in invalid:
        response = api.patch(endpoint, json={"revision": project["revision"], "segments": [edit, bad]})
        assert response.status_code == 400
        saved = store.read(project["id"])
        assert saved["revision"] == project["revision"]
        assert [segment["id"] for segment in saved["segments"]] == ["s1", "s2"]

    response = api.patch(endpoint, json={"revision": project["revision"], "segments": [edit]})
    assert response.status_code == 200, response.text
    assert [segment["id"] for segment in store.read(project["id"])["segments"]] == ["s2", "s1"]
    changed, = response.json()["segments"]
    assert "source_end_ms" not in changed


@pytest.mark.parametrize("failed", [False, True])
def test_job_progress_is_live_without_rewriting_project(api, project, monkeypatch, failed):
    job_started = threading.Event()
    allow_progress = threading.Event()
    progress_sent = threading.Event()
    allow_completion = threading.Event()
    endpoint = f"/api/projects/{project['id']}"
    path = store.project_dir(project["id"]) / "project.json"
    late_callback = None

    def translate(segments, _language, _settings, progress):
        nonlocal late_callback
        late_callback = progress
        job_started.set()
        assert allow_progress.wait(5)
        progress(67, "live status", stage="translate")
        progress_sent.set()
        assert allow_completion.wait(5)
        if failed:
            raise ValueError("test failure")
        return {segment["id"]: "更新译文" for segment in segments}

    monkeypatch.setattr(main.providers, "translate", translate)
    response = api.post(endpoint + "/translate")
    assert response.status_code == 200
    try:
        assert job_started.wait(5)
        saved_start = path.read_bytes()
        allow_progress.set()
        assert progress_sent.wait(5)
        status = api.get(endpoint + "/job")
        assert status.status_code == 200
        assert status.json() == {
            "status": "running", "action": "translate", "progress": 67,
            "message": "live status", "error": None, "stage": "translate",
        }
        current = api.get(endpoint).json()
        assert current["job"] == status.json()
        summary = api.get(endpoint + "?summary=true").json()
        assert summary["job"] == status.json() and summary["revision"] == current["revision"]
        assert store.has_running_jobs()
        assert current["revision"] == response.json()["revision"]
        assert path.read_bytes() == saved_start
        assert api.put(endpoint, json={"revision": current["revision"], "name": "blocked"}).status_code == 409
        assert api.patch(endpoint + "/segments", json={"revision": current["revision"], "segments": current["segments"]}).status_code == 409
        assert api.post(endpoint + "/translate").status_code == 409
    finally:
        allow_progress.set()
        allow_completion.set()

    for _ in range(500):
        status = api.get(endpoint + "/job").json()
        if status["status"] != "running":
            break
        time.sleep(.01)
    assert status["status"] == ("failed" if failed else "completed")
    assert status["progress"] == (67 if failed else 100)
    assert status["stage"] == "translate"
    assert json.loads(path.read_text(encoding="utf-8"))["job"] == status
    assert api.get(endpoint + "?summary=true").json()["job"] == status
    assert not store.has_running_jobs()
    late_callback(82, "late callback")
    assert api.get(endpoint + "/job").json() == status


def test_interrupted_job_recovers_from_durable_checkpoint(api, project):
    endpoint = f"/api/projects/{project['id']}"
    project["job"] = {"status": "running", "action": "chinese-movie", "progress": 59, "stage": "translate"}
    # An older version can commit the authoritative file without touching the summary.
    store.atomic_json(store.project_dir(project["id"]) / "project.json", project)
    store.recover_interrupted_jobs()
    status = api.get(endpoint + "/job").json()
    assert status["status"] == "failed"
    assert status["progress"] == 59 and status["stage"] == "translate"
    assert api.get(endpoint).json()["segments"] == project["segments"]


def test_failed_regeneration_preserves_previous_audio(api, project, monkeypatch):
    folder = store.project_dir(project["id"])
    first = project["segments"][0]
    second = copy.deepcopy(first)
    second.update(id="s2", start_ms=5000, end_ms=9000, clip_file="clips/old/s2.wav",
                  audio_url=main.file_url(project["id"], "clips/old/s2.wav"))
    project["segments"].append(second)
    for segment in project["segments"]:
        target = folder / segment["clip_file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"old-valid-audio")
    store.save(project)
    monkeypatch.setattr(main, "get_voices", lambda: [{"id": "Microsoft Huihui Desktop", "language": "zh-CN"}])
    calls = []
    def synth(text, voice, output):
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("deliberate second-clip failure")
        output.write_bytes(b"new-audio")
    def render(raw, output, window):
        output.write_bytes(raw.read_bytes())
        return {"duration_ms": 1000, "flags": []}
    monkeypatch.setattr(main.media, "synthesize_system", synth)
    monkeypatch.setattr(main.media, "render_segment", render)
    endpoint = f"/api/projects/{project['id']}"
    assert api.post(endpoint + "/synthesize", json={}).status_code == 200
    for _ in range(500):
        saved = api.get(endpoint).json()
        if saved["job"]["status"] != "running":
            break
        time.sleep(.01)
    assert saved["job"]["status"] == "failed"
    assert [s["clip_file"] for s in saved["segments"]] == ["clips/old/s1.wav", "clips/old/s2.wav"]
    assert all((folder / s["clip_file"]).read_bytes() == b"old-valid-audio" for s in saved["segments"])


def test_private_files_never_served(api, project):
    private = store.project_dir(project["id"]) / "private"
    private.mkdir()
    (private / "reference.wav").write_bytes(b"private")
    url = f"/api/projects/{project['id']}/files/"
    assert api.get(url + "private/reference.wav").status_code == 404
    assert api.get(url + "%2e%2e/project.json").status_code == 404


def test_clone_binding_cannot_be_forged_or_moved_to_other_engine(api, project):
    speaker = narrator()
    auth = {"confirmed": True, "holder": "actor", "scope": "test", "expires_at": "2099-12-31", "consent_id": "x"}
    speaker.update(voice_provider="cosyvoice", voice_id="local_ref_unknown", authorization=auth)
    response = api.put(f"/api/projects/{project['id']}", json={"revision": project["revision"], "speakers": [speaker]})
    assert response.status_code == 400
    project["voice_registry"] = {"local_ref_unknown": {**auth, "provider": "custom"}}
    store.save(project)
    with pytest.raises(ValueError, match="引擎"):
        main.validate_authorization(speaker, project)


def test_whisperx_import_roundtrip_without_trusting_voices(api, project):
    payload = {"segments": [
        {"start": 0.5, "end": 2.5, "text": "Hello", "speaker": "SPEAKER_00"},
        {"start": 3, "end": 4, "text": "Bye", "speaker": None},
        {"start": 4, "end": 6.2, "text": "Again", "speaker": "SPEAKER_00"}],
        "speakers": [{"id": "SPEAKER_00", "name": "角色甲", "voice_provider": "custom", "voice_id": "fake"}]}
    response = api.post(f"/api/projects/{project['id']}/timeline",
                        files={"file": ("timeline.json", json.dumps(payload), "application/json")})
    assert response.status_code == 200
    result = response.json()
    assert [s["speaker_id"] for s in result["segments"]] == ["SPEAKER_00", "narrator", "SPEAKER_00"]
    assert [s["end_ms"] for s in result["segments"]] == [2500, 4000, 6200]
    assert all(s["voice_provider"] == "system" for s in result["speakers"])
    assert all(s["audio_url"] is None for s in result["segments"])
    assert result["outputs"] == []


@pytest.mark.parametrize("start,end", [(True, 1), (float("nan"), 1), (-1, 1), (1, 11), (2, 1)])
def test_import_rejects_corrupt_time(start, end):
    with pytest.raises(ValueError):
        integrations.import_timeline(json.dumps({"segments": [{"start": start, "end": end, "text": "x"}]}), 10000)


def test_mixed_unknown_word_speakers_fallback_to_narrator():
    payload = {"segments": [{"start": 1, "end": 2, "text": "A B", "words": [
        {"word": "A", "speaker": "A"}, {"word": "B", "speaker": "B"}]}]}
    segments, _ = integrations.import_timeline(json.dumps(payload), 10000)
    assert segments[0]["speaker_id"] == "narrator"
    assert any("旁白" in f for f in segments[0]["flags"])
    payload["segments"][0]["words"][1].pop("speaker")
    segments, _ = integrations.import_timeline(json.dumps(payload), 10000)
    assert segments[0]["speaker_id"] == "narrator"


def test_own_export_schema_preserves_time_and_translation():
    payload = {"segments": [{"segment_id": "line_a", "source_start_ms": 12, "source_end_ms": 987,
                             "source_text": "Hi", "target_text": "你好", "speaker_id": "S1"}]}
    segments, _ = integrations.import_timeline(json.dumps(payload), 1000)
    assert segments[0]["start_ms"] == 12 and segments[0]["end_ms"] == 987
    assert segments[0]["translation"] == "你好"


def test_cosyvoice_official_pcm_contract(tmp_path, monkeypatch):
    import wave
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"reference")
    output = tmp_path / "output.wav"
    original = httpx.Client
    def handle(request):
        assert request.url.path == "/inference_cross_lingual"
        assert b'name="tts_text"' in request.content and b'name="prompt_wav"' in request.content
        return httpx.Response(200, content=b"\x00\x01" * 24000, headers={"content-type": "application/octet-stream"})
    monkeypatch.setattr(integrations.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handle), **kwargs))
    integrations.synthesize_cosyvoice("你好", reference, output, SettingsUpdate().model_dump())
    with wave.open(str(output)) as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getnframes()) == (24000, 1, 2, 24000)

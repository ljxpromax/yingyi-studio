"""Workflow contracts: local-only movie delivery and recoverable draft failures."""
from __future__ import annotations

import copy
import time
import wave
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main, store
from app.models import Segment, narrator


def write_clip(path, duration):
    with wave.open(str(path), "wb") as clip:
        clip.setparams((1, 3, 48_000, 0, "NONE", "not compressed"))
        clip.writeframes(b"\x01\x00\x00" * (duration * 48))


@pytest.fixture
def movie(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    monkeypatch.setattr(store, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(store, "_api_key", "paid-service-key-must-not-be-used")
    monkeypatch.setattr(main, "get_voices", lambda: [{"id": "zh-stock", "language": "zh-CN"}])
    store.update_settings({"asr_provider": "cloud", "translation_provider": "cloud"})
    with TestClient(main.app) as client:
        value = main.create_project(uuid4().hex, "movie", "movie.mp4", "source.mp4",
                                    {"duration_ms": 10000, "has_audio": True}, "zh-CN")
        calls = []
        lines = [Segment(id="line1", start_ms=500, end_ms=1500, text="Hello.",
                         flags=["未区分说话人，已合并为旁白"]).model_dump(),
                 Segment(id="line2", start_ms=5000, end_ms=7500, text="Bye.").model_dump()]

        def recognize(source, folder, settings, progress):
            assert settings["asr_provider"] == "local" and not settings["api_key"]
            calls.append("transcribe")
            progress(50, "recognizing")
            return {"segments": copy.deepcopy(lines), "speakers": [narrator()]}

        def translate(segments, language, settings, progress):
            assert settings["translation_provider"] == "local" and not settings["api_key"]
            assert language == "zh-CN"
            calls.append(("translate", [s["id"] for s in segments]))
            return {s["id"]: "你好。" for s in segments}

        def synthesize(text, voice, destination):
            assert voice == "zh-stock"
            calls.append(("synthesize", text))
            destination.write_bytes(b"speech")

        def render(raw, destination, window):
            write_clip(destination, 800)
            return {"duration_ms": 800, "flags": []}

        def export(project, folder, format, stems, *, allow_draft=False):
            assert allow_draft and format == "mp4" and not stems
            assert project["machine_draft"] and project["review_status"] == "pending"
            assert all(s["status"] == "review" for s in project["segments"])
            assert all(s["voice_provider"] == "system" for s in project["speakers"])
            assert all((folder / s["clip_file"]).is_file() for s in project["segments"])
            calls.append("export")
            return [{"name": "dubbing.mp4", "path": "exports/new/dubbing.mp4", "kind": "video"}]

        monkeypatch.setattr(main.providers, "transcribe", recognize)
        monkeypatch.setattr(main.providers, "translate", translate)
        monkeypatch.setattr(main.media, "synthesize_system", synthesize)
        monkeypatch.setattr(main.media, "render_segment", render)
        monkeypatch.setattr(main.media, "render_exports", export)
        yield client, value, calls, lines


def run_movie(client, value):
    endpoint = f"/api/projects/{value['id']}"
    response = client.post(endpoint + "/chinese-movie")
    assert response.status_code == 200, response.text
    assert response.json()["job"]["action"] == "chinese-movie"
    for _ in range(500):
        saved = client.get(endpoint).json()
        if saved["job"]["status"] != "running":
            return saved
        time.sleep(.01)
    pytest.fail("Local workflow did not finish")


def test_one_request_runs_local_movie_without_pretending_reviewed(movie):
    client, value, calls, _ = movie
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert saved["job"]["stage"] == "export"
    assert saved["outputs"][0]["url"].endswith("exports/new/dubbing.mp4")
    assert saved["review_status"] == "pending"
    assert all(s["status"] == "review" for s in saved["segments"])
    assert "未区分说话人" in saved["segments"][0]["flags"][0]
    assert calls[0] == "transcribe" and calls[-1] == "export"
    assert store.get_settings()["asr_provider"] == "cloud"  # Stored preferences unchanged.


def test_retry_keeps_manual_text_and_only_translates_missing_lines(movie):
    client, value, calls, lines = movie
    value["segments"] = lines
    lines[0].update(text="Human corrected source.", translation="人工修订的中文。")
    store.save(value)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert "transcribe" not in calls
    assert ("translate", ["line2"]) in calls
    assert saved["segments"][0]["text"] == "Human corrected source."
    assert saved["segments"][0]["translation"] == "人工修订的中文。"
    assert ("synthesize", "人工修订的中文。") in calls


def test_retry_regenerates_only_edited_clip_and_preserves_other_download(movie):
    client, value, calls, _ = movie
    initial = run_movie(client, value)
    assert initial["job"]["status"] == "completed"
    edited, untouched = initial["segments"]
    old_path = edited["clip_file"]
    old_url = edited["audio_url"]
    assert "movie_clip_stamp" not in untouched
    edited.update(translation="只重新朗读修改过的这一句。", movie_clip_stamp="forged")
    response = client.put(f"/api/projects/{value['id']}", json={
        "revision": initial["revision"], "segments": initial["segments"],
    })
    assert response.status_code == 200, response.text
    assert client.get(old_url).status_code == 404
    assert client.get(untouched["audio_url"]).status_code == 200

    calls.clear()
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert calls == [("synthesize", edited["translation"]), "export"]
    assert saved["segments"][0]["clip_file"] != old_path
    assert saved["segments"][1]["clip_file"] == untouched["clip_file"]
    assert all(s["status"] == "review" for s in saved["segments"])


def test_retry_replaces_same_size_corrupted_clip(movie):
    client, value, calls, _ = movie
    initial = run_movie(client, value)
    assert initial["job"]["status"] == "completed"
    changed, untouched = initial["segments"]
    clip = store.project_dir(value["id"]) / changed["clip_file"]
    content = clip.read_bytes()
    clip.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))

    calls.clear()
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert calls == [("synthesize", changed["translation"]), "export"]
    assert saved["segments"][0]["clip_file"] != changed["clip_file"]
    assert saved["segments"][1]["clip_file"] == untouched["clip_file"]


def test_retry_replaces_clips_when_stock_voice_changes(movie, monkeypatch):
    client, value, calls, _ = movie
    initial = run_movie(client, value)
    assert initial["job"]["status"] == "completed"
    monkeypatch.setattr(main, "get_voices", lambda: [{"id": "new-stock", "language": "zh-CN"}])

    def synthesize(text, voice, destination):
        calls.append(("voice", voice))
        destination.write_bytes(b"speech")

    monkeypatch.setattr(main.media, "synthesize_system", synthesize)
    calls.clear()
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert calls == [("voice", "new-stock"), ("voice", "new-stock"), "export"]
    assert all(new["clip_file"] != old["clip_file"] for new, old in zip(saved["segments"], initial["segments"]))


def test_one_click_uses_configured_local_chinese_role_voices(movie, monkeypatch):
    client, value, calls, lines = movie
    value["speakers"] = [
        narrator() | {"voice_id": "zh-stock"},
        narrator() | {"id": "role", "name": "角色", "voice_id": "zh-alternate"},
        narrator() | {"id": "cloud", "name": "其他角色", "voice_provider": "openai", "voice_id": "alloy"},
    ]
    lines[1]["speaker_id"] = "role"
    lines.append(lines[1] | {"id": "line3", "speaker_id": "cloud", "start_ms": 8000, "end_ms": 9600})
    value["segments"] = lines
    store.save(value)
    monkeypatch.setattr(main, "get_voices", lambda: [
        {"id": "zh-stock", "language": "zh-CN"}, {"id": "zh-alternate", "language": "zh-TW"},
    ])

    def synthesize(text, voice, destination):
        calls.append(("voice", voice))
        destination.write_bytes(b"speech")

    monkeypatch.setattr(main.media, "synthesize_system", synthesize)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert [call[1] for call in calls if call[0] == "voice"] == ["zh-stock", "zh-alternate", "zh-stock"]
    assert all(speaker["voice_provider"] == "system" and speaker["authorization"] is None
               for speaker in saved["speakers"])

    calls.clear()
    retry = run_movie(client, value)
    assert retry["job"]["status"] == "completed"
    assert calls == ["export"]


def test_independent_background_upload_and_removal_preserve_dubbing(movie, monkeypatch, tmp_path):
    client, value, _, _ = movie
    initial = run_movie(client, value)
    assert initial["job"]["status"] == "completed"
    clip = tmp_path / "soundtrack.wav"
    write_clip(clip, 600)
    monkeypatch.setattr(main.media, "probe_background_audio", lambda path: 600)
    endpoint = f"/api/projects/{value['id']}/background-audio"
    files = {"file": ("soundtrack.wav", clip.read_bytes(), "audio/wav")}
    request = {"revision": initial["revision"], "gain_db": -9}
    assert client.post(endpoint, files=files, data=request).status_code == 400
    response = client.post(endpoint, files=files, data={**request, "rights_confirmed": True})
    assert response.status_code == 200, response.text
    saved = response.json()
    track = saved["background_audio"]
    assert track["source_name"] == "soundtrack.wav" and track["gain_db"] == -9
    assert saved["outputs"] == [] and saved["segments"] == initial["segments"]
    path = main.media.background_audio_path(store.project_dir(value["id"]), track["filename"])
    assert path.read_bytes() == clip.read_bytes()
    assert client.get(f"/api/projects/{value['id']}/files/background/{track['filename']}").status_code == 404
    assert client.delete(endpoint, params={"revision": initial["revision"]}).status_code == 409
    removed = client.delete(endpoint, params={"revision": saved["revision"]})
    assert removed.status_code == 200 and "background_audio" not in removed.json()
    assert removed.json()["segments"] == initial["segments"] and not path.exists()


def test_retry_checks_borrowed_gap_when_next_cue_moves(movie, monkeypatch):
    client, value, calls, _ = movie

    def render(raw, destination, window):
        duration = 1300 if window == 1300 else 1500
        write_clip(destination, duration)
        return {"duration_ms": duration, "flags": ["配音超出时间窗"] if duration > window else []}

    monkeypatch.setattr(main.media, "render_segment", render)
    initial = run_movie(client, value)
    assert initial["job"]["status"] == "completed"
    first, second = initial["segments"]
    assert first["source_end_ms"] == 1500 and first["end_ms"] == 2000
    second["start_ms"] = 1800
    response = client.put(f"/api/projects/{value['id']}", json={
        "revision": initial["revision"], "segments": initial["segments"],
    })
    assert response.status_code == 200, response.text

    calls.clear()
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert [entry for entry in calls if isinstance(entry, tuple) and entry[0] == "synthesize"] == [
        ("synthesize", first["translation"]), ("synthesize", second["translation"]),
    ]
    assert saved["segments"][0]["clip_file"] != first["clip_file"]
    assert saved["segments"][0]["source_end_ms"] == 1500 and saved["segments"][0]["end_ms"] == 1800


def test_gap_extension_retains_source_time_and_does_not_cross_next_line(movie, monkeypatch):
    client, value, _, _ = movie

    def render(raw, destination, window):
        destination.write_bytes(raw.read_bytes())
        return {"duration_ms": 2000, "flags": ["配音超出时间窗"] if window < 2000 else []}

    monkeypatch.setattr(main.media, "render_segment", render)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    first, second = saved["segments"]
    assert first["source_end_ms"] == 1500
    assert first["end_ms"] == 2500 <= second["start_ms"]
    assert not any("超出时间窗" in flag for flag in first["flags"])
    # A browser save retains server provenance even though Segment ignores it.
    saved = client.put(f"/api/projects/{value['id']}", json={
        "revision": saved["revision"], "segments": saved["segments"],
    }).json()
    assert saved["segments"][0]["source_end_ms"] == 1500
    # A user changes the time window intentionally: stale machine provenance
    # must not leave an original end before their new start and block exports.
    saved["segments"][0].update(start_ms=1600, end_ms=3000)
    saved = client.put(f"/api/projects/{value['id']}", json={
        "revision": saved["revision"], "segments": saved["segments"],
    }).json()
    assert "source_end_ms" not in saved["segments"][0]


def test_overflow_keeps_complete_audio_and_draft_but_does_not_export(movie, monkeypatch):
    client, value, calls, lines = movie
    value["segments"] = lines
    lines[0]["end_ms"] = 5000  # No gap before the next cue.
    store.save(value)

    def render(raw, destination, window):
        destination.write_bytes(raw.read_bytes())
        return {"duration_ms": 11000, "flags": ["配音超出时间窗"]}

    monkeypatch.setattr(main.media, "render_segment", render)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "failed"
    assert "未截断尾字" in saved["job"]["error"]
    assert saved["job"]["stage"] == "synthesize"
    assert "export" not in calls and saved["outputs"] == []
    assert all(s["translation"] and s["generated_duration_ms"] == 11000 for s in saved["segments"])
    assert all((store.project_dir(value["id"]) / s["clip_file"]).read_bytes() == b"speech"
               for s in saved["segments"])


def test_movie_checkpoints_finished_clips_before_synthesis_returns(movie, monkeypatch):
    client, value, _, _ = movie
    monkeypatch.setattr(main, "_MOVIE_CHECKPOINT_CLIPS", 1)
    synthesize = main.media.synthesize_system
    observed = []

    def inspect_checkpoint(text, voice, destination):
        project = store.read(value["id"])
        observed.append([s["id"] for s in project["segments"] if s.get("clip_file")])
        synthesize(text, voice, destination)

    monkeypatch.setattr(main.media, "synthesize_system", inspect_checkpoint)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "completed"
    assert observed == [[], ["line1"]]


def test_synthesis_failure_retains_translation_and_finished_clips(movie, monkeypatch):
    client, value, _, _ = movie
    count = 0

    def synthesize(text, voice, destination):
        nonlocal count
        count += 1
        if count == 2:
            raise RuntimeError("Speech engine unavailable")
        destination.write_bytes(b"speech")

    monkeypatch.setattr(main.media, "synthesize_system", synthesize)
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "failed"
    assert all(s["translation"] == "你好。" for s in saved["segments"])
    assert saved["segments"][0]["audio_url"]
    assert not saved["segments"][1]["audio_url"]
    assert saved["outputs"] == []
    resumed = run_movie(client, value)
    assert resumed["job"]["status"] == "completed" and count == 3
    assert resumed["segments"][0]["clip_file"] == saved["segments"][0]["clip_file"]


def test_unsupported_language_does_not_reinterpret_existing_translation(movie):
    client, value, calls, _ = movie
    value["target_language"] = "ja-JP"
    store.save(value)
    response = client.post(f"/api/projects/{value['id']}/chinese-movie")
    assert response.status_code == 400
    assert "简体中文" in response.json()["detail"]
    assert not calls


def test_missing_chinese_voice_preserves_existing_project(movie, monkeypatch):
    client, value, _, lines = movie
    value["segments"] = lines
    value["outputs"] = [{"name": "previous.mp4"}]
    store.save(value)
    monkeypatch.setattr(main, "get_voices", lambda: [{"id": "en-stock", "language": "en-US"}])
    saved = run_movie(client, value)
    assert saved["job"]["status"] == "failed"
    assert "中文系统声音" in saved["job"]["error"]
    assert saved["outputs"] == [{"name": "previous.mp4"}]

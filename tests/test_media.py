"""Real local media integration tests; no paid services or fabricated TTS."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import wave
import zipfile
from pathlib import Path

import numpy as np
import pytest

from app import media
from app.subtitles import parse_subtitles


@pytest.fixture(scope="module")
def real_demo(tmp_path_factory):
    if os.name != "nt" or not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Windows SAPI and FFmpeg integration environment required")
    voices = media.system_voices()
    if not all(any(voice["language"].startswith(language) for voice in voices) for language in ("en", "zh")):
        pytest.skip("English and Chinese Windows speech voices required")
    folder = tmp_path_factory.mktemp("real-demo")
    project = media.create_demo(folder)
    project.update(id="media-test", name="本地媒体集成测试", target_language="zh-CN")
    for segment in project["segments"]:
        raw = folder / f"{segment['id']}-raw.wav"
        media.synthesize_system(segment["translation"], project["speakers"][0]["voice_id"], raw)
        result = media.render_segment(
            raw, folder / "clips" / f"{segment['id']}.wav",
            segment["end_ms"] - segment["start_ms"],
        )
        assert not result["flags"]
        segment.update(
            status="ready",
            generated_duration_ms=result["duration_ms"],
            audio_url=f"/api/projects/media-test/files/clips/{segment['id']}.wav",
        )
    return folder, project


@pytest.fixture
def project_copy(real_demo, tmp_path):
    original, project = real_demo
    folder = tmp_path / "project"
    shutil.copytree(original, folder)
    return folder, copy.deepcopy(project)


def read_wav(path):
    with wave.open(str(path), "rb") as audio:
        info = (audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getnframes())
        samples = media._decode24(audio.readframes(audio.getnframes()))
    return info, samples


def test_real_demo_and_system_synthesis(real_demo, tmp_path):
    folder, project = real_demo
    assert project["media"] == {
        "duration_ms": 26000, "width": 1280, "height": 720, "fps": 25.0, "has_audio": True,
    }
    assert len(project["segments"]) == 4
    assert all("非自动识别" in segment["flags"][0] for segment in project["segments"])
    for segment in project["segments"]:
        info, samples = read_wav(folder / "clips" / f"{segment['id']}.wav")
        assert info[:3] == (48000, 1, 3)
        assert 0 < info[3] / 48 <= segment["end_ms"] - segment["start_ms"]
        assert np.max(np.abs(samples)) > 0.01
    extracted = tmp_path / "extracted.wav"
    media.extract_audio(folder / project["source_file"], extracted)
    with wave.open(str(extracted), "rb") as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
        assert abs(audio.getnframes() / 16 - 26000) <= 40


def test_utf8_speech_content_is_data(real_demo, tmp_path):
    _, project = real_demo
    output = tmp_path / "quoted.wav"
    # If interpolated into PowerShell, this throws. JSON data must be spoken literally.
    media.synthesize_system(
        "中文测试。' $(throw 'injection') \" 括号测试。",
        project["speakers"][0]["voice_id"], output,
    )
    assert media.probe(output)["has_audio"]


def test_speech_session_reuses_worker_and_recovers_from_request_error(real_demo, tmp_path):
    _, project = real_demo
    voice = project["speakers"][0]["voice_id"]
    slow = tmp_path / "慢速.wav"
    fast = tmp_path / "快速.wav"
    text = "同一句台词，用来测试不同的语速。"

    with media.speech_session() as worker:
        assert worker.process is None
        media.synthesize_system(text, voice, slow, rate=-4)
        process = worker.process
        assert process is not None
        with pytest.raises(media.MediaError, match="系统音色"):
            media.synthesize_system(text, "missing-speech-test-voice", tmp_path / "invalid.wav")
        media.synthesize_system(text, voice, fast, rate=4)
        assert worker.process is process

    assert process.poll() == 0
    assert media.probe(fast)["duration_ms"] < media.probe(slow)["duration_ms"]


def test_speed_fit_has_cap_and_never_truncates(real_demo, tmp_path):
    folder, project = real_demo
    raw = folder / "clips" / f"{project['segments'][0]['id']}.wav"
    duration = media.probe(raw)["duration_ms"]
    target_window = int(duration * 0.9)
    fit = media.render_segment(raw, tmp_path / "fit.wav", target_window)
    assert not fit["flags"]
    assert duration / 1.25 - 80 <= fit["duration_ms"] <= target_window
    too_short = media.render_segment(raw, tmp_path / "too-short.wav", 250)
    assert too_short["flags"]
    assert too_short["duration_ms"] > 250
    assert duration / 1.25 - 80 <= too_short["duration_ms"] <= duration


def test_overlap_mix_and_stems_share_origin_and_duration(tmp_path):
    samples = (np.sin(np.arange(48000) * (2 * np.pi * 440 / 48000)) * 0.65).astype(np.float32)
    clip = tmp_path / "tone.wav"
    with wave.open(str(clip), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(3)
        writer.setframerate(48000)
        writer.writeframes(media._encode24(samples))
    clips = [
        {"path": clip, "speaker_id": "a", "frames": 48000, "start_frame": 12000},
        {"path": clip, "speaker_id": "b", "frames": 48000, "start_frame": 24000},
    ]
    master, stems, gain = media._mix(clips, 2000, tmp_path, True)
    master_info, master_samples = read_wav(master)
    first_info, first_samples = read_wav(stems["a"])
    second_info, second_samples = read_wav(stems["b"])
    assert master_info == first_info == second_info == (48000, 1, 3, 96000)
    assert 0 < gain < 1
    assert np.max(np.abs(master_samples - first_samples - second_samples)) < 1e-6
    assert np.max(np.abs(master_samples)) <= 0.980001
    assert not np.any(master_samples[:12000])
    assert not np.any(master_samples[72000:])
    assert np.max(np.abs(first_samples[12000:60000] - samples * gain)) < 1e-6
    assert np.max(np.abs(second_samples[24000:72000] - samples * gain)) < 1e-6


@pytest.mark.parametrize("format", ["wav", "m4a", "mp3", "mp4"])
def test_exports_are_complete_and_keep_video_timeline(project_copy, format, monkeypatch):
    folder, project = project_copy
    source = folder / project["source_file"]
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    probe = media.probe
    probed = []

    def record_probe(path):
        probed.append(path)
        return probe(path)

    with monkeypatch.context() as patch:
        patch.setattr(media, "probe", record_probe)
        outputs = media.render_exports(project, folder, format, True)
    assert probed == [source.resolve()]
    by_name = {output["name"]: output for output in outputs}
    required = {
        f"dubbing.{format}", "speaker-narrator.wav", "subtitles.srt", "subtitles.vtt",
        "sources.srt", "whisperx-compatible.json", "timeline.json", "quality-report.json", "delivery.zip",
    }
    assert required <= by_name.keys()
    assert all(output["size"] == (folder / output["name"]).stat().st_size > 0 for output in outputs)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    assert timeline["duration_ms"] == 26000
    assert timeline["synthesis_notice"] == media.SYNTHESIS_NOTICE
    assert timeline["audio"]["contains_original_dialogue"] is False
    for entry, segment in zip(timeline["segments"], project["segments"]):
        frames, exact_ms = media._clip_info(folder / entry["audio_file"])
        assert entry["source_start_ms"] == entry["actual_start_ms"] == segment["start_ms"]
        assert entry["source_end_ms"] == segment["end_ms"]
        assert abs(entry["actual_end_ms"] - entry["actual_start_ms"] - frames / 48) < 1
        assert entry["actual_end_ms"] <= entry["source_end_ms"]
        assert entry["generated_duration_ms"] == exact_ms
        assert entry["voice_id"] == project["speakers"][0]["voice_id"]
    for filename, text_key in [("subtitles.srt", "translation"), ("subtitles.vtt", "translation"), ("sources.srt", "text")]:
        imported = parse_subtitles((folder / filename).read_text(encoding="utf-8"), 26000)
        assert [(row["start_ms"], row["end_ms"], row["text"]) for row in imported] == [
            (row["start_ms"], row["end_ms"], row[text_key]) for row in project["segments"]
        ]
    compatible = json.loads((folder / "whisperx-compatible.json").read_text(encoding="utf-8"))
    assert compatible["language"] == "en"
    assert [(row["start"] * 1000, row["end"] * 1000, row["text"], row["speaker"]) for row in compatible["segments"]] == [
        (row["start_ms"], row["end_ms"], row["text"], row["speaker_id"]) for row in project["segments"]
    ]
    with zipfile.ZipFile(folder / "delivery.zip") as archive:
        assert archive.testzip() is None
        assert required - {"delivery.zip"} <= set(archive.namelist())
        assert all(row["audio_file"] in archive.namelist() for row in timeline["segments"])
        assert json.loads(archive.read("timeline.json")) == timeline
        primary = f"dubbing.{format}"
        expected_method = zipfile.ZIP_DEFLATED if format == "wav" else zipfile.ZIP_STORED
        assert archive.getinfo(primary).compress_type == expected_method
        assert archive.read(primary) == (folder / primary).read_bytes()
        assert archive.getinfo("timeline.json").compress_type == zipfile.ZIP_DEFLATED
        assert archive.getinfo(timeline["segments"][0]["audio_file"]).compress_type == zipfile.ZIP_DEFLATED
    info, _ = read_wav(folder / "speaker-narrator.wav")
    assert info == (48000, 1, 3, 26 * 48000)
    # Decode compressed delivery, checking actual sample duration (including codec delay).
    decoded = folder / "decoded-check.wav"
    subprocess.run([
        media._tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(folder / f"dubbing.{format}"), "-vn", "-c:a", "pcm_s16le", str(decoded),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)
    with wave.open(str(decoded), "rb") as audio:
        assert abs(audio.getnframes() * 1000 / audio.getframerate() - 26000) <= 40
    if format == "mp4":
        video_info = media.probe(folder / "dubbing.mp4")
        assert video_info["duration_ms"] == 26000
        assert video_info["fps"] == project["media"]["fps"]
        streams = media._probe_details(folder / "dubbing.mp4")["streams"]
        subtitles = next(stream for stream in streams if stream["codec_type"] == "subtitle")
        assert subtitles["codec_name"] == "mov_text"
        assert subtitles["tags"]["language"] == "chi"
        assert subtitles["disposition"]["default"] == 1
        assert next(stream for stream in streams if stream["codec_type"] == "audio")["tags"]["language"] == "chi"
        embedded = media._run([
            media._tool("ffmpeg"), "-v", "error", "-i", str(folder / "dubbing.mp4"),
            "-map", "0:s:0", "-f", "srt", "pipe:1",
        ])
        assert [(row["start_ms"], row["end_ms"], row["text"]) for row in parse_subtitles(embedded, 26000)] == [
            (row["start_ms"], row["end_ms"], row["translation"]) for row in project["segments"]
        ]


def test_independent_background_mixes_at_zero_without_entering_role_stems(project_copy):
    folder, project = project_copy
    filename = "1" * 32 + ".wav"
    background = media.background_audio_path(folder, filename)
    background.parent.mkdir()
    background_frames = 28_800
    with wave.open(str(background), "wb") as writer:
        writer.setparams((1, 3, 48_000, 0, "NONE", "not compressed"))
        writer.writeframes(media._encode24(np.full(background_frames, 0.25, np.float32)))
    assert media.probe_background_audio(background) == 600
    project["background_audio"] = {"filename": filename, "gain_db": -6}

    media.render_exports(project, folder, "wav", True)
    master_info, master = read_wav(folder / "dubbing.wav")
    stem_info, stem = read_wav(folder / "speaker-narrator.wav")
    assert master_info == stem_info == (48_000, 1, 3, 26 * 48_000)
    assert np.allclose(master[:background_frames], 0.25 * 10 ** (-6 / 20), atol=1e-6)
    assert not np.any(stem[:background_frames])
    assert np.array_equal(master[background_frames:], stem[background_frames:])
    report = json.loads((folder / "quality-report.json").read_text(encoding="utf-8"))
    assert report["audio"]["background_track"] == {
        "source": "user_supplied", "gain_db": -6, "start_ms": 0, "mixed_frames": background_frames,
    }
    assert not report["audio"]["contains_original_dialogue"]


def test_machine_draft_preserves_review_and_source_timing(project_copy):
    folder, project = project_copy
    for segment in project["segments"]:
        segment["status"] = "review"
        segment["flags"].append("机器翻译，待人工审校")
    first = project["segments"][0]
    first["source_end_ms"] = first["end_ms"]
    first["end_ms"] += 1000
    media.render_exports(project, folder, "mp4", False, allow_draft=True)
    assert media.probe(folder / "dubbing.mp4")["duration_ms"] == project["media"]["duration_ms"]
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    report = json.loads((folder / "quality-report.json").read_text(encoding="utf-8"))
    assert report["machine_draft"] is True
    assert report["review_status"] == timeline["review_status"] == "pending"
    assert "未经人工" in report["review_notice"]
    assert report["validation"] == {
        "all_segments_ready": False, "all_clips_within_windows": True,
        "all_clips_within_source": True, "actual_clip_files_verified": True,
    }
    assert report["pending_review_segment_ids"] == [s["id"] for s in project["segments"]]
    assert report["audio"]["contains_original_dialogue"] is False
    assert report["audio"]["contains_original_music_and_effects"] is False
    assert "原片音乐与音效未混入" in report["source_audio"]
    assert report["subtitles"]["embedded"] is True
    assert report["subtitles"]["can_disable_in_player"] is True
    assert all(row["review_status"] == "review" for row in timeline["segments"])
    assert timeline["segments"][0]["source_end_ms"] == first["source_end_ms"]
    assert timeline["segments"][0]["dubbing_window_end_ms"] == first["end_ms"]
    assert timeline["segments"][0]["flags"] == first["flags"]
    source_srt = parse_subtitles((folder / "sources.srt").read_text(encoding="utf-8"), 26000)
    target_srt = parse_subtitles((folder / "subtitles.srt").read_text(encoding="utf-8"), 26000)
    assert source_srt[0]["end_ms"] == first["source_end_ms"]
    assert target_srt[0]["end_ms"] == first["end_ms"]
    compatible = json.loads((folder / "whisperx-compatible.json").read_text(encoding="utf-8"))
    assert compatible["segments"][0]["end"] * 1000 == first["source_end_ms"]


@pytest.mark.parametrize("change,message", [
    ({"status": "draft"}, "尚未确认"),
    ({"status": "failed"}, "尚未确认"),
    ({"audio_url": None}, "已失效"),
    ({"generated_duration_ms": None}, "已失效"),
    ({"translation": ""}, "缺少译文"),
    ({"end_ms": 901, "generated_duration_ms": 1}, "超出时间窗"),
    ({"end_ms": 26001}, "超出素材"),
    ({"clip_file": "clips/../../outside/demo_1.wav"}, "路径无效"),
    ({"source_end_ms": 26001}, "原文时间窗无效"),
])
def test_draft_cannot_bypass_hard_export_validation(project_copy, change, message):
    folder, project = project_copy
    project["segments"][0]["status"] = "review"
    project["segments"][0].update(change)
    with pytest.raises(media.MediaError, match=message):
        media.render_exports(project, folder, "mp4", False, allow_draft=True)
    assert not (folder / "dubbing.mp4").exists()
    assert not (folder / "delivery.zip").exists()


@pytest.mark.parametrize(
    "change, message",
    [
        ({"status": "review"}, "尚未确认"),
        ({"audio_url": None}, "已失效"),
        ({"generated_duration_ms": None}, "已失效"),
        ({"translation": ""}, "缺少译文"),
        ({"end_ms": 901, "generated_duration_ms": 1}, "超出时间窗"),
        ({"end_ms": 26001}, "超出素材"),
    ],
)
def test_ready_cannot_bypass_hard_export_validation(project_copy, change, message):
    folder, project = project_copy
    project["segments"][0].update(change)
    with pytest.raises(media.MediaError, match=message):
        media.render_exports(project, folder, "wav", False)
    assert not (folder / "delivery.zip").exists()


def test_missing_audio_is_not_exportable_even_when_ready(project_copy):
    folder, project = project_copy
    (folder / "clips" / f"{project['segments'][0]['id']}.wav").unlink()
    with pytest.raises(media.MediaError):
        media.render_exports(project, folder, "wav")


@pytest.mark.parametrize("end,message", [(4, "损坏"), (-15, "读取不完整")])
def test_truncated_audio_is_not_exportable(project_copy, end, message):
    folder, project = project_copy
    clip = folder / "clips" / f"{project['segments'][0]['id']}.wav"
    clip.write_bytes(clip.read_bytes()[:end])
    with pytest.raises(media.MediaError, match=message):
        media.render_exports(project, folder, "wav", False)
    assert not (folder / "dubbing.wav").exists()
    assert not (folder / "delivery.zip").exists()


def test_generation_clip_survives_failed_retry_and_exports_portably(project_copy):
    folder, project = project_copy
    segment = project["segments"][0]
    previous = folder / "clips" / "previous-generation" / f"{segment['id']}.wav"
    previous.parent.mkdir()
    (folder / "clips" / previous.name).replace(previous)
    segment["clip_file"] = previous.relative_to(folder).as_posix()
    segment["audio_url"] = f"/api/projects/media-test/files/{segment['clip_file']}"
    previous_bytes = previous.read_bytes()
    failed_output = folder / "clips" / "new-generation" / previous.name
    invalid_raw = folder / "invalid-raw.wav"
    invalid_raw.write_bytes(b"a failed provider returned non-audio bytes")
    with pytest.raises(media.MediaError):
        media.render_segment(invalid_raw, failed_output, segment["end_ms"] - segment["start_ms"])
    assert previous.read_bytes() == previous_bytes
    assert not failed_output.exists()
    media.render_exports(project, folder, "wav", False)
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    assert timeline["segments"][0]["audio_file"] == f"clips/{segment['id']}.wav"
    with zipfile.ZipFile(folder / "delivery.zip") as archive:
        assert archive.read(f"clips/{segment['id']}.wav") == previous_bytes
        assert all("generation" not in name for name in archive.namelist())
    assert previous.read_bytes() == previous_bytes


@pytest.mark.parametrize("path", [
    "../outside/demo_1.wav", "clips/../../outside/demo_1.wav",
    "private/demo_1.wav", "clips/other-id.wav", "C:/outside/demo_1.wav",
])
def test_generation_clip_path_cannot_escape_project(project_copy, path):
    folder, project = project_copy
    project["segments"][0]["clip_file"] = path
    with pytest.raises(media.MediaError, match="路径无效"):
        media.render_exports(project, folder, "wav", False)


def test_subtitle_paragraphs_and_vtt_entities_round_trip(project_copy):
    folder, project = project_copy
    project["segments"][0]["translation"] = "第一行 & <示例>\n\n第二行"
    project["speakers"][0]["name"] = "角色 >\n<测试 & 人物"
    media.render_exports(project, folder, "wav", False)
    vtt = (folder / "subtitles.vtt").read_text(encoding="utf-8")
    assert "&amp;" in vtt and "&lt;" in vtt and "&gt;" in vtt
    assert "<v 角色 &gt; &lt;测试 &amp; 人物>" in vtt
    imported = parse_subtitles(vtt, 26000)
    assert len(imported) == len(project["segments"])
    assert imported[0]["text"] == "第一行 & <示例>\n第二行"
    imported_srt = parse_subtitles((folder / "subtitles.srt").read_text(encoding="utf-8"), 26000)
    assert len(imported_srt) == len(project["segments"])
    assert imported_srt[0]["text"] == "第一行 & <示例>\n第二行"


def test_browser_preview_converts_avi_without_changing_original(real_demo, tmp_path):
    folder, project = real_demo
    avi = tmp_path / "source.avi"
    subprocess.run([
        media._tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(folder / project["source_file"]), "-t", "2",
        "-c:v", "mpeg4", "-q:v", "5", "-c:a", "pcm_s16le", str(avi),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)
    original_hash = hashlib.sha256(avi.read_bytes()).hexdigest()
    preview_name = media.ensure_preview(avi, tmp_path)
    assert preview_name == "preview.mp4"
    assert hashlib.sha256(avi.read_bytes()).hexdigest() == original_hash
    assert media.probe(avi)["duration_ms"] == media.probe(tmp_path / preview_name)["duration_ms"]
    assert media.probe(avi)["fps"] == media.probe(tmp_path / preview_name)["fps"]
    streams = json.loads(subprocess.check_output([
        media._tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(tmp_path / preview_name),
    ], creationflags=media._CREATE_NO_WINDOW))["streams"]
    assert next(row for row in streams if row["codec_type"] == "video")["codec_name"] == "h264"
    assert next(row for row in streams if row["codec_type"] == "audio")["codec_name"] == "aac"


def test_browser_preview_reuses_compatible_mp4(real_demo):
    folder, project = real_demo
    assert media.ensure_preview(folder / project["source_file"], folder) == project["source_file"]

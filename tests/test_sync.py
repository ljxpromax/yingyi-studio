"""Real FFmpeg regression checks for audio/video timestamp offsets."""
import json
import os
import shutil
import subprocess
import wave
import zipfile
from pathlib import Path

import numpy as np
import pytest

from app import media, providers
from app.models import narrator


def make_source(path, video_start=0, audio_start=1, audio_length=1, gap=False):
    filters = f"[0:v]setpts=PTS+{video_start}/TB[v];[1:a]asetpts=PTS+{audio_start}/TB"
    if gap:
        filters += ",aselect='not(between(t,1,1.5))'"
    filters += "[a]"
    subprocess.run([
        media._tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=160x90:r=25:d=3",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={audio_length}",
        "-filter_complex", filters, "-map", "[v]", "-map", "[a]",
        "-c:v", "ffv1", "-c:a", "pcm_s16le", "-metadata", "title=source-title-a", "-copyts", str(path),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)


def samples(path):
    with wave.open(str(path)) as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")


@pytest.mark.parametrize("video_start,audio_start,audio_length,expected_start,expected_end", [
    (0, 1, 1, 1, 2), (1, 0, 2, 0, 1), (2, 3, 1, 1, 2),
])
def test_extract_keeps_video_relative_audio_offsets(tmp_path, video_start, audio_start, audio_length, expected_start, expected_end):
    source, output = tmp_path / "source.mkv", tmp_path / "aligned.wav"
    make_source(source, video_start, audio_start, audio_length)
    assert media.probe(source)["duration_ms"] == 3000
    media.extract_audio(source, output)
    audio = samples(output)
    assert len(audio) == 48000
    active = np.flatnonzero(abs(audio) > 100)
    assert abs(active[0] / 16000 - expected_start) <= .005
    assert abs(active[-1] / 16000 - expected_end) <= .005


def test_extract_preserves_internal_timestamp_gap(tmp_path):
    source, output = tmp_path / "source.mkv", tmp_path / "aligned.wav"
    make_source(source, audio_start=0, audio_length=3, gap=True)
    media.extract_audio(source, output)
    audio = samples(output)
    assert len(audio) == 48000
    assert np.max(abs(audio[18000:22000])) == 0
    assert np.max(abs(audio[26000:30000])) > 100


def test_cloud_compression_uses_same_time_origin(tmp_path):
    source, compressed = tmp_path / "source.mkv", tmp_path / "cloud.m4a"
    make_source(source)
    providers._compress_transcription_audio(source, compressed)
    decoded = tmp_path / "decoded.wav"
    media.extract_audio(compressed, decoded)
    audio = samples(decoded)
    active = np.flatnonzero(abs(audio) > 100)
    assert abs(active[0] / 16000 - 1) < .03
    assert abs(len(audio) / 16000 - 3) < .03
    assert not list(tmp_path.glob("cloud-audio-*"))


def test_audio_only_reference_normalizes_its_own_start(tmp_path):
    source, output = tmp_path / "reference.mka", tmp_path / "reference.wav"
    subprocess.run([
        media._tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=16000:duration=1", "-af", "asetpts=PTS+2/TB",
        "-c:a", "pcm_s16le", "-copyts", str(source),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)
    media.extract_audio(source, output)
    audio = samples(output)
    assert len(audio) == 16000
    assert np.flatnonzero(abs(audio) > 100)[0] < 20


def video_packets(path):
    return json.loads(media._run([
        media._tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_packets",
        "-show_entries", "packet=pts,dts,duration,data_hash", "-show_data_hash", "sha256",
        "-of", "json", str(path),
    ]))["packets"]


def record_video_codecs(monkeypatch):
    used = []
    run = media._run

    def record(args, **options):
        if Path(args[-1]).name == "dubbing.mp4" and "-c:v" in args:
            used.append(args[args.index("-c:v") + 1])
        return run(args, **options)

    monkeypatch.setattr(media, "_run", record)
    return used


def test_mp4_delivery_starts_at_zero_and_reuses_marked_frame_packets(tmp_path, monkeypatch):
    source, raw = tmp_path / "source.mkv", tmp_path / "tone.wav"
    make_source(source, video_start=2, audio_start=3)
    subprocess.run([
        media._tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
        "sine=frequency=440:sample_rate=48000:duration=0.8", "-c:a", "pcm_s16le", str(raw),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)
    result = media.render_segment(raw, tmp_path / "clips" / "s1.wav", 1000)
    project = {"id": "sync-test", "name": "sync", "source_file": source.name,
               "media": media.probe(source), "speakers": [narrator()], "segments": [
                   {"id": "s1", "start_ms": 1000, "end_ms": 2000, "speaker_id": "narrator",
                    "text": "Hi", "translation": "你好", "status": "ready", "flags": [],
                    "audio_url": "/test.wav", "generated_duration_ms": result["duration_ms"]}]}
    used = record_video_codecs(monkeypatch)
    media.render_exports(project, tmp_path, "mp4")
    delivered = tmp_path / "dubbing.mp4"
    assert media.probe(delivered)["duration_ms"] == 3000
    video = next(s for s in media._probe_details(delivered)["streams"] if s["codec_type"] == "video")
    assert abs(media._stream_start(video)) < .001
    packets = video_packets(delivered)
    assert len(packets) == 75
    # The synthetic source is black. The marked crop has visible white text.
    marked = subprocess.check_output([
        media._tool("ffmpeg"), "-v", "error", "-i", str(delivered), "-vf", "crop=96:36:44:10",
        "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-",
    ], creationflags=media._CREATE_NO_WINDOW)
    assert max(marked) >= 200
    decoded = tmp_path / "delivered.wav"
    media.extract_audio(delivered, decoded)
    active = np.flatnonzero(abs(samples(decoded)) > 100)
    assert abs(active[0] / 16000 - 1) < .03
    project["segments"][0].update(start_ms=1400, end_ms=2600, translation="更新的字幕")
    outputs = media.render_exports(project, tmp_path, "mp4")
    assert used == ["libx264", "copy"]
    assert media.probe(delivered)["duration_ms"] == 3000
    assert video_packets(delivered) == packets
    media.extract_audio(delivered, decoded)
    active = np.flatnonzero(abs(samples(decoded)) > 100)
    assert abs(active[0] / 16000 - 1.4) < .03
    embedded = media._run([media._tool("ffmpeg"), "-v", "error", "-i", str(delivered),
                           "-map", "0:s:0", "-f", "srt", "-"])
    assert "00:00:01,400 --> 00:00:02,600" in embedded and "更新的字幕" in embedded
    assert media._probe_details(delivered)["format"]["tags"]["comment"] == media.SYNTHESIS_NOTICE
    assert not media._probe_details(delivered)["format"]["tags"].get("title")
    with zipfile.ZipFile(tmp_path / "delivery.zip") as archive:
        assert archive.testzip() is None
        assert archive.read("dubbing.mp4") == delivered.read_bytes()
    assert media._MP4_VIDEO_CACHE not in {item["name"] for item in outputs}

    # A same-size edit, even with the original mtime, must not reuse old frames.
    stamp = source.stat()
    content = source.read_bytes()
    assert b"source-title-a" in content
    source.write_bytes(content.replace(b"source-title-a", b"source-title-b"))
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    media.render_exports(project, tmp_path, "mp4")
    assert used[-1] == "libx264"

    updated_font = tmp_path / media._font().name
    shutil.copyfile(media._font(), updated_font)
    monkeypatch.setattr(media, "_font", lambda: updated_font)
    media.render_exports(project, tmp_path, "mp4")
    assert used[-1] == "libx264"

    # A changed cached deliverable is never trusted even with its old mtime.
    stamp = delivered.stat()
    damaged = bytearray(delivered.read_bytes())
    damaged[-1] ^= 1
    delivered.write_bytes(damaged)
    os.utime(delivered, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    media.render_exports(project, tmp_path, "mp4")
    assert used == ["libx264", "copy", "libx264", "libx264", "libx264"]
    assert video_packets(delivered) == packets


def test_mp4_remux_timing_mismatch_reencodes_variable_rate_source(tmp_path, monkeypatch):
    source = tmp_path / "source.mkv"
    subprocess.run([
        media._tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
        "testsrc2=size=160x90:rate=30000/1001:duration=4",
        "-vf", "select='not(mod(n,7))+not(mod(n,3))',setpts=PTS+2/TB,setsar=4/3",
        "-c:v", "ffv1", "-fps_mode", "passthrough", "-copyts", str(source),
    ], check=True, creationflags=media._CREATE_NO_WINDOW)
    clips = tmp_path / "clips"
    clips.mkdir()
    with wave.open(str(clips / "s1.wav"), "wb") as writer:
        writer.setparams((1, 3, 48000, 0, "NONE", "not compressed"))
        writer.writeframes(bytes(48000 * 3 // 2))
    project = {"id": "vfr-test", "name": "vfr", "source_file": source.name, "speakers": [narrator()],
               "segments": [{"id": "s1", "start_ms": 1000, "end_ms": 2000, "speaker_id": "narrator",
                             "text": "Cue", "translation": "台词", "status": "ready", "flags": [],
                             "audio_url": "/test.wav", "generated_duration_ms": 500}]}
    used = record_video_codecs(monkeypatch)
    media.render_exports(project, tmp_path, "mp4", False)
    delivered = tmp_path / "dubbing.mp4"
    reference_track = media._mp4_video_track(delivered)
    packets = video_packets(delivered)
    assert reference_track["sample_aspect_ratio"] == "4:3"
    assert len({p["pts"] - packets[i - 1]["pts"] for i, p in enumerate(packets[1:], 1)}) > 1
    track = media._mp4_video_track

    def mismatched_track(path):
        result = track(path)
        # Different FFmpeg versions can preserve or change VFR track duration.
        if used[-1] == "copy":
            result["duration_ts"] = reference_track["duration_ts"] + 1
        return result

    monkeypatch.setattr(media, "_mp4_video_track", mismatched_track)
    media.render_exports(project, tmp_path, "mp4", False)
    assert used == ["libx264", "copy", "libx264"]
    assert media._mp4_video_track(delivered) == reference_track
    assert video_packets(delivered) == packets


@pytest.mark.parametrize("video_start,audio_start", [(0, 1), (2, 3)])
def test_preview_keeps_relative_offsets(tmp_path, video_start, audio_start):
    source = tmp_path / "source.mkv"
    make_source(source, video_start, audio_start)
    preview = tmp_path / media.ensure_preview(source, tmp_path)
    assert media.probe(preview)["duration_ms"] == 3000
    decoded = tmp_path / "preview-audio.wav"
    media.extract_audio(preview, decoded)
    active = np.flatnonzero(abs(samples(decoded)) > 100)
    assert abs(active[0] / 16000 - 1) < .03

"""Real FFmpeg regression checks for audio/video timestamp offsets."""
import subprocess
import wave

import numpy as np
import pytest

from app import media, providers


def make_source(path, video_start=0, audio_start=1, audio_length=1, gap=False):
    filters = f"[0:v]setpts=PTS+{video_start}/TB[v];[1:a]asetpts=PTS+{audio_start}/TB"
    if gap:
        filters += ",aselect='not(between(t,1,1.5))'"
    filters += "[a]"
    subprocess.run([
        media._tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=160x90:r=25:d=3",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={audio_length}",
        "-filter_complex", filters, "-map", "[v]", "-map", "[a]",
        "-c:v", "ffv1", "-c:a", "pcm_s16le", "-copyts", str(path),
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


def test_mp4_delivery_starts_video_at_zero_and_keeps_delayed_dubbing(tmp_path):
    from app.models import narrator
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
    media.render_exports(project, tmp_path, "mp4")
    delivered = tmp_path / "dubbing.mp4"
    assert media.probe(delivered)["duration_ms"] == 3000
    video = next(s for s in media._probe_details(delivered)["streams"] if s["codec_type"] == "video")
    assert abs(media._stream_start(video)) < .001
    decoded = tmp_path / "delivered.wav"
    media.extract_audio(delivered, decoded)
    active = np.flatnonzero(abs(samples(decoded)) > 100)
    assert abs(active[0] / 16000 - 1) < .03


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

"""Local media processing. All subprocesses use argument lists without a shell."""

from __future__ import annotations

import hashlib
import json
import html
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np


SAMPLE_RATE = 48_000
SYNTHESIS_NOTICE = "AI-generated dubbing / 人工智能合成配音"
BACKGROUND_AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
_BACKGROUND_INPUT_OPTIONS = (
    "-protocol_whitelist", "file",
    "-format_whitelist", "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2,aac,flac,ogg",
)
_MAX_PCM = 8_388_607
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MP4_VIDEO_CACHE = ".dubbing-video-cache.json"
_MP4_VIDEO_REVISION = 1
_MP4_LOCAL_INPUT = ("-protocol_whitelist", "file", "-f", "mov", "-enable_drefs", "0")
_MP4_VIDEO_ENCODE = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-fps_mode:v", "passthrough")


class MediaError(RuntimeError):
    """A safe error that can be shown in the local application."""


def _tool(name: str) -> str:
    executable = shutil.which(name)
    if not executable:
        raise MediaError(f"未找到 {name}，请安装 FFmpeg 并将其加入 PATH。")
    return executable


def _run(args: list[str], *, timeout: int = 900) -> str:
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError("媒体处理超时，请缩短素材或分段处理后重试。") from exc
    except OSError as exc:
        raise MediaError("无法启动本地媒体处理程序。") from exc
    if result.returncode:
        # Do not return an entire ffmpeg command/log containing local paths.
        raise MediaError(f"{Path(args[0]).stem} 处理失败，请检查素材是否可解码、磁盘空间和音色是否可用。")
    return result.stdout.decode("utf-8-sig", errors="replace").strip()


def _probe_details(path: Path, *, input_options: tuple[str, ...] = ()) -> dict:
    return json.loads(
        _run(
            [
                _tool("ffprobe"), "-v", "error", "-show_streams", "-show_format",
                "-of", "json", *input_options, str(Path(path).resolve()),
            ],
            timeout=60,
        )
    )


def _stream_start(stream: dict) -> float:
    value = stream.get("start_time", 0)
    value = float(value) if value not in (None, "", "N/A") else 0.0
    if not math.isfinite(value):
        raise MediaError("素材起始时间无效。")
    return value


def _stream_duration(stream: dict, container: dict) -> float:
    duration = stream.get("duration")
    if duration not in (None, "", "N/A"):
        return float(duration)
    # Matroska DURATION is the final timestamp, including a nonzero stream start.
    tagged = stream.get("tags", {}).get("DURATION")
    if tagged and re.fullmatch(r"\d+:\d{2}:\d{2}(?:\.\d+)?", tagged):
        hours, minutes, seconds = tagged.split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds) - _stream_start(stream)
    return float(container.get("duration", 0)) + _stream_start(container) - _stream_start(stream)


def probe(path: Path) -> dict:
    result = _probe_details(path)
    streams = result.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    reference = video or next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        duration_seconds = _stream_duration(reference, result.get("format", {}))
        if not math.isfinite(duration_seconds):
            raise ValueError("nonfinite duration")
        duration_ms = round(duration_seconds * 1000)
        numerator, denominator = video.get("avg_frame_rate", "0/1").split("/")
        fps = float(numerator) / float(denominator) if float(denominator) else 0
    except (ValueError, ZeroDivisionError, TypeError):
        raise MediaError("无法读取有效的视频时长或帧率。") from None
    if not math.isfinite(duration_ms) or duration_ms <= 0:
        raise MediaError("素材时长无效或没有可解码内容。")
    return {
        "duration_ms": duration_ms,
        "width": int(video.get("width", 0)),
        "height": int(video.get("height", 0)),
        "fps": round(fps, 6),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def background_audio_path(folder: Path, filename: str) -> Path:
    directory = folder.resolve() / "background"
    if (not re.fullmatch(r"[a-f0-9]{32}\.[a-z0-9]+", filename)
            or Path(filename).suffix not in BACKGROUND_AUDIO_SUFFIXES):
        raise MediaError("背景音轨的本地路径无效，请重新导入。")
    resolved = (directory / filename).resolve()
    if resolved != directory / filename:
        raise MediaError("背景音轨的本地路径无效，请重新导入。")
    return resolved


def probe_background_audio(path: Path) -> int:
    details = _probe_details(path, input_options=_BACKGROUND_INPUT_OPTIONS)
    streams = details.get("streams", [])
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    if audio is None or any(stream.get("codec_type") == "video" and
                           not stream.get("disposition", {}).get("attached_pic") for stream in streams):
        raise MediaError("请选择独立音频文件作为背景轨。")
    try:
        duration = _stream_duration(audio, details.get("format", {}))
        if not math.isfinite(duration) or not 0.001 <= duration <= 6 * 60 * 60:
            raise ValueError("Invalid background track duration")
    except (ValueError, TypeError):
        raise MediaError("背景音轨时长无效，须大于零且不超过 6 小时。") from None
    return round(duration * 1000)


class _SpeechWorker:
    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self.io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="yingyi-speech")

    @staticmethod
    def _exchange(process: subprocess.Popen[str], request: dict) -> dict:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        process.stdin.flush()
        return json.loads(process.stdout.readline())

    def request(self, request: dict, timeout: int) -> Any:
        try:
            if self.process is None:
                powershell = shutil.which("powershell") or shutil.which("pwsh")
                if not powershell:
                    raise MediaError("未找到 Windows PowerShell，无法使用系统音色。")
                self.process = subprocess.Popen(
                    [
                        powershell, "-NoLogo", "-NoProfile", "-NonInteractive",
                        "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass",
                        "-File", str(Path(__file__).with_name("speech.ps1").resolve()),
                    ],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    encoding="utf-8", creationflags=_CREATE_NO_WINDOW,
                )
            response = self.io.submit(self._exchange, self.process, request).result(timeout=timeout)
        except TimeoutError as exc:
            if self.process is not None:
                self.process.kill()
            raise MediaError("Windows 系统语音处理超时，请缩短台词后重试。") from exc
        except (OSError, ValueError) as exc:
            raise MediaError("Windows 系统语音未返回有效结果。") from exc
        if not isinstance(response, dict) or response.get("ok") is not True:
            raise MediaError("Windows 系统语音处理失败，请检查系统音色是否可用。")
        return response.get("value")

    def close(self) -> None:
        self.io.shutdown()
        if self.process is None:
            return
        with self.process as process:
            assert process.stdin is not None
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


_ACTIVE_SPEECH: ContextVar[_SpeechWorker | None] = ContextVar("active_speech", default=None)


@contextmanager
def speech_session() -> Iterator[_SpeechWorker]:
    """Reuse one lazily started Windows voice engine within a synthesis job."""
    worker = _SpeechWorker()
    token = _ACTIVE_SPEECH.set(worker)
    try:
        yield worker
    finally:
        _ACTIVE_SPEECH.reset(token)
        worker.close()


def _speech(request: dict, timeout: int = 180) -> Any:
    worker = _ACTIVE_SPEECH.get()
    if worker is not None:
        return worker.request(request, timeout)
    with speech_session() as worker:
        return worker.request(request, timeout)


def system_voices() -> list[dict]:
    result = _speech({"action": "voices"}, timeout=30)
    return [result] if isinstance(result, dict) else list(result or [])


def synthesize_system(text: str, voice_id: str, output: Path, rate: int = 0) -> None:
    if not str(text).strip():
        raise MediaError("配音文字不能为空。")
    if len(text) > 20_000:
        raise MediaError("单句配音文字过长，请拆成多个台词片段。")
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    _speech(
        {
            "action": "synthesize", "text": text, "voice_id": voice_id,
            "output": str(output), "rate": max(-10, min(10, int(rate))),
        },
        timeout=max(180, len(text) // 5),
    )
    if not output.is_file() or output.stat().st_size < 45:
        raise MediaError("系统音色未生成有效音频，请检查该音色是否支持目标语言。")


def extract_audio(source: Path, output: Path) -> None:
    source = Path(source).resolve()
    details = _probe_details(source)
    streams = details.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not audio:
        raise MediaError("素材没有可解码音轨。")
    # Every transcript uses the first video frame as time zero. For audio-only
    # voice samples, time zero is the beginning of that audio stream.
    reference = video or audio
    origin = _stream_start(reference)
    length = _stream_duration(reference, details.get("format", {}))
    if not math.isfinite(length) or length <= 0:
        raise MediaError("素材时长无效，无法提取同步音轨。")
    filters = (f"asetpts=PTS-({origin:.9f})/TB,"
               "aresample=16000:async=1:first_pts=0:min_hard_comp=0.001,"
               f"apad,atrim=duration={length:.9f}")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [
            _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
            "-copyts", "-i", str(source), "-vn", "-map", "0:a:0", "-af", filters,
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(output.resolve()),
        ],
        timeout=3600,
    )


def ensure_preview(source: Path, folder: Path) -> str:
    """Return a browser-playable file name while keeping the original untouched."""
    source, folder = Path(source).resolve(), Path(folder).resolve()
    source_info = probe(source)
    details = json.loads(_run([
        _tool("ffprobe"), "-v", "error", "-show_streams", "-of", "json", str(source),
    ], timeout=60))
    video = next((s for s in details.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in details.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not video:
        raise MediaError("素材没有可用于预览的视频画面。")
    compatible_video = video.get("codec_name") == "h264" and video.get("pix_fmt") == "yuv420p"
    compatible_audio = audio is None or audio.get("codec_name") == "aac"
    rotation = any(
        abs(float(item.get("rotation", 0))) > 0.001
        for item in video.get("side_data_list", [])
    ) or str(video.get("tags", {}).get("rotate", "0")) not in ("0", "")
    if source.suffix.lower() == ".mp4" and compatible_video and compatible_audio and not rotation:
        return source.name
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="preview-", dir=folder) as temporary:
        target = Path(temporary) / "preview.mp4"
        command = [
            _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
        ]
        if compatible_video and not rotation:
            command.extend(["-c:v", "copy"])
        else:
            command.extend([
                "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264",
                "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-fps_mode", "passthrough",
            ])
        command.extend(
            ["-c:a", "copy"] if compatible_audio else ["-c:a", "aac", "-b:a", "160k"]
        )
        command.extend(["-movflags", "+faststart", str(target)])
        _run(command, timeout=max(3600, source_info["duration_ms"] // 500))
        preview_info = probe(target)
        # Variable frame rates may differ by one frame at the final timestamp.
        allowed_delta = max(40, math.ceil(1000 / (source_info.get("fps") or 25)))
        if abs(preview_info["duration_ms"] - source_info["duration_ms"]) > allowed_delta:
            raise MediaError("预览转换后的时长与原视频不一致，请转换成 H.264/AAC MP4 后导入。")
        os.replace(target, folder / "preview.mp4")
    return "preview.mp4"


def render_segment(raw: Path, output: Path, window_ms: int) -> dict:
    if window_ms <= 0:
        raise MediaError("台词时间窗必须大于零。")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="segment-", dir=output.parent) as temporary:
        trimmed = Path(temporary) / "trimmed.wav"
        # Reverse only this short utterance to remove end silence without
        # deleting intentional pauses inside speech.
        trim = (
            "silenceremove=start_periods=1:start_duration=0.01:"
            "start_threshold=-48dB:start_silence=0.04,"
            "areverse,"
            "silenceremove=start_periods=1:start_duration=0.01:"
            "start_threshold=-48dB:start_silence=0.06,"
            "areverse"
        )
        _run(
            [
                _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(Path(raw).resolve()), "-vn", "-af", trim,
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s24le",
                "-metadata", f"comment={SYNTHESIS_NOTICE}", str(trimmed),
            ]
        )
        trimmed_frames, trimmed_ms = _clip_info(trimmed)
        if trimmed_ms <= 0:
            raise MediaError("素材时长无效或没有可解码内容。")
        window_frames = round(window_ms * SAMPLE_RATE / 1000)
        if trimmed_frames <= window_frames:
            os.replace(trimmed, output)
        else:
            # A small margin compensates for atempo's synthesis window rounding.
            speed = min(1.25, trimmed_frames / window_frames * 1.01)
            _run(
                [
                    _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(trimmed), "-af", f"atempo={speed:.8f}",
                    "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s24le",
                    "-metadata", f"comment={SYNTHESIS_NOTICE}",
                    str(output.resolve()),
                ]
            )
    frames, _ = _clip_info(output)
    duration_ms = math.ceil(frames * 1000 / SAMPLE_RATE)
    flags = []
    if duration_ms > window_ms:
        flags.append(f"配音超出时间窗 {duration_ms - window_ms} 毫秒，请精简译文或调整时间窗")
    return {"duration_ms": duration_ms, "flags": flags}


def _clip_info(path: Path) -> tuple[int, int]:
    try:
        with wave.open(str(path), "rb") as reader:
            if (reader.getframerate(), reader.getnchannels(), reader.getsampwidth()) != (48_000, 1, 3):
                raise MediaError("片段音频格式失效，请重新生成配音。")
            frames = reader.getnframes()
            if frames:
                # Verify the declared PCM data reaches the last complete sample.
                reader.setpos(frames - 1)
                if len(reader.readframes(1)) != reader.getsampwidth():
                    raise MediaError("片段音频读取不完整，请重新生成。")
            return frames, round(frames * 1000 / SAMPLE_RATE)
    except (EOFError, OSError, wave.Error) as exc:
        raise MediaError("片段音频缺失或损坏，请重新生成配音。") from exc


def _safe_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(value)):
        raise MediaError("项目中的片段或角色编号无效。")
    return str(value)


def _segment_clip_path(folder: Path, segment: dict) -> Path:
    """Resolve a server-owned generation path, retaining legacy clip support."""
    segment_id = _safe_id(segment["id"])
    relative = Path(segment.get("clip_file") or f"clips/{segment_id}.wav")
    root = Path(folder).resolve()
    clips_root = (root / "clips").resolve()
    if (
        relative.is_absolute() or relative.drive or not relative.parts
        or relative.parts[0].lower() != "clips"
        or ".." in relative.parts or relative.name != f"{segment_id}.wav"
        or not clips_root.is_relative_to(root)
    ):
        raise MediaError(f"片段 {segment_id} 的音频路径无效，请重新生成配音。")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(clips_root):
        raise MediaError(f"片段 {segment_id} 的音频路径无效，请重新生成配音。")
    return resolved


def _decode24(data: bytes) -> np.ndarray:
    samples = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
    values = samples[:, 0] | (samples[:, 1] << 8) | (samples[:, 2] << 16)
    return ((values ^ 0x800000) - 0x800000).astype(np.float32) / _MAX_PCM


def _encode24(samples: np.ndarray) -> bytes:
    values = np.rint(np.clip(samples, -1, 1) * _MAX_PCM).astype(np.int32)
    output = np.empty((len(values), 3), dtype=np.uint8)
    output[:, 0] = values & 255
    output[:, 1] = (values >> 8) & 255
    output[:, 2] = (values >> 16) & 255
    return output.tobytes()


def _mix(
    clips: list[dict], duration_ms: int, output_dir: Path, stems: bool, *, background: dict | None = None,
) -> tuple[Path, dict[str, Path], float]:
    """Stream one-second blocks. Only active clips are open at any point."""
    frame_count = round(duration_ms * SAMPLE_RATE / 1000)
    roles = sorted({clip["speaker_id"] for clip in clips})
    raw_paths = {"master": output_dir / "master.f32"}
    if stems:
        raw_paths.update({f"role:{role}": output_dir / f"stem-{role}.f32" for role in roles})
    writers = {key: path.open("wb") for key, path in raw_paths.items()}
    pending = sorted(clips, key=lambda c: c["start_frame"])
    if background:
        pending.insert(0, background)
    active: list[dict] = []
    cursor, peak = 0, 0.0
    try:
        for block_start in range(0, frame_count, SAMPLE_RATE):
            block_end = min(frame_count, block_start + SAMPLE_RATE)
            while cursor < len(pending) and pending[cursor]["start_frame"] < block_end:
                entry = dict(pending[cursor])
                entry["reader"] = wave.open(str(entry["path"]), "rb")
                active.append(entry)
                cursor += 1
            role_audio = {role: np.zeros(block_end - block_start, np.float32) for role in roles}
            master = np.zeros(block_end - block_start, np.float32)
            remaining = []
            for entry in active:
                start = max(block_start, entry["start_frame"])
                end = min(block_end, entry["start_frame"] + entry["frames"])
                if end > start:
                    data = entry["reader"].readframes(end - start)
                    if len(data) != (end - start) * 3:
                        raise MediaError("片段音频读取不完整，请重新生成。")
                    values = _decode24(data)
                    offset = start - block_start
                    if "background_gain" in entry:
                        master[offset : offset + len(values)] += values * entry["background_gain"]
                    else:
                        role_audio[entry["speaker_id"]][offset : offset + len(values)] += values
                if entry["start_frame"] + entry["frames"] <= block_end:
                    entry["reader"].close()
                else:
                    remaining.append(entry)
            active = remaining
            for role, samples in role_audio.items():
                master += samples
                if stems:
                    writers[f"role:{role}"].write(samples.astype("<f4", copy=False).tobytes())
                peak = max(peak, float(np.max(np.abs(samples), initial=0)))
            peak = max(peak, float(np.max(np.abs(master), initial=0)))
            writers["master"].write(master.astype("<f4", copy=False).tobytes())
    finally:
        for entry in active:
            entry["reader"].close()
        for writer in writers.values():
            writer.close()
    gain = min(1.0, 0.98 / peak) if peak else 1.0
    wav_paths = {}
    for key, raw_path in raw_paths.items():
        wav_path = raw_path.with_suffix(".wav")
        with raw_path.open("rb") as source, wave.open(str(wav_path), "wb") as target:
            target.setnchannels(1)
            target.setsampwidth(3)
            target.setframerate(SAMPLE_RATE)
            while chunk := source.read(SAMPLE_RATE * 4):
                target.writeframesraw(_encode24(np.frombuffer(chunk, dtype="<f4") * gain))
        raw_path.unlink()
        wav_paths[key] = wav_path
    return wav_paths["master"], {role: wav_paths[f"role:{role}"] for role in roles} if stems else {}, gain


def _stamp(ms: int, *, vtt: bool = False) -> str:
    seconds, millis = divmod(max(0, int(ms)), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}{'.' if vtt else ','}{millis:03}"


def _subtitle_text(value: str) -> str:
    # An empty line terminates an SRT/VTT cue, so normalize paragraph breaks.
    return "\n".join(line.strip() for line in str(value).splitlines() if line.strip())


def _font() -> Path:
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf"):
        if (windir / name).is_file():
            return windir / name
    raise MediaError("找不到用于视频合成标识的系统字体。")


def _filter_path(path: Path) -> str:
    return "'" + str(path.resolve()).replace("\\", "/").replace(":", "\\:").replace("'", "\\'") + "'"


def _drawtext(textfile: Path, size: int, x: str, y: str, extra: str = "", *, font: Path | None = None) -> str:
    return (
        f"drawtext=fontfile={_filter_path(font or _font())}:textfile={_filter_path(textfile)}:"
        f"fontsize={size}:fontcolor=white:x={x}:y={y}" + (f":{extra}" if extra else "")
    )


def _media_file_stamp(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino]


def _media_fingerprint(path: Path) -> dict:
    stamp = _media_file_stamp(path)
    with path.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if _media_file_stamp(path) != stamp:
        raise OSError("Media changed during fingerprinting.")
    return {"stamp": stamp, "sha256": digest}


def _mp4_timescale(time_base: object) -> str:
    match = re.fullmatch(r"1/([1-9][0-9]{0,9})", time_base) if isinstance(time_base, str) else None
    if not match or int(match[1]) > 2**31 - 1:
        raise MediaError("中文版 MP4 的视频时间轴无法验证。")
    return match[1]


def _mp4_video_track(path: Path) -> dict:
    streams = _probe_details(path, input_options=_MP4_LOCAL_INPUT)["streams"]
    if [stream.get("codec_name") for stream in streams] != ["h264", "aac", "mov_text"]:
        raise MediaError("中文版 MP4 的视频、配音或字幕轨无效。")
    video = streams[0]
    _mp4_timescale(video.get("time_base"))
    if video.get("start_pts") != 0 or not video.get("duration_ts") or not video.get("nb_frames"):
        raise MediaError("中文版 MP4 的视频时间轴无法验证。")
    return {key: video.get(key) for key in (
        "time_base", "start_pts", "duration_ts", "nb_frames", "avg_frame_rate", "r_frame_rate",
        "width", "height", "sample_aspect_ratio", "display_aspect_ratio", "pix_fmt",
        "color_range", "color_space", "color_transfer", "color_primaries", "chroma_location",
    )}


def _render_mp4(source: Path, master: Path, subtitles: Path, output: Path,
                media: dict, language: str, language_code: str) -> tuple[dict, dict] | None:
    executable = _tool("ffmpeg")
    font = _font()
    duration_ms = media["duration_ms"]
    folder = source.parent
    notice_text = "AI 合成配音"
    font_size = max(14, round(media["height"] * 0.026))
    x, y = "w-tw-20", "20"
    box = "box=1:boxcolor=black@0.55:boxborderw=8"
    normalize_pts = "setpts=PTS-STARTPTS"
    pad = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    timeout = max(3600, duration_ms // 500)
    audio_and_subtitles = [
        "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
        "-metadata:s:a:0", f"language={language_code}",
        "-c:s", "mov_text", "-metadata:s:s:0", f"language={language_code}",
        "-metadata:s:s:0", "title=中文字幕" if language == "zh" else "title=Translated subtitles",
        "-disposition:s:0", "default",
        "-t", f"{duration_ms / 1000:.3f}", "-movflags", "+faststart",
        "-metadata", f"comment={SYNTHESIS_NOTICE}", str(output),
    ]
    ffmpeg = [executable, "-hide_banner", "-loglevel", "error", "-y"]
    inputs_and_maps = [
        "-i", str(master), "-i", str(subtitles),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0", "-map_metadata", "-1",
    ]
    key = None
    try:
        key = {
            "version": _MP4_VIDEO_REVISION,
            "source_name": source.name, "source": _media_fingerprint(source), "duration_ms": duration_ms,
            "font": {"path": str(font.resolve()), **_media_fingerprint(font)},
            "ffmpeg": {"path": str(Path(executable).resolve()), "stamp": _media_file_stamp(Path(executable))},
            "render": [notice_text, font_size, x, y, box, normalize_pts, pad, *_MP4_VIDEO_ENCODE],
        }
    except OSError:
        pass

    previous = folder / output.name
    marker = folder / _MP4_VIDEO_CACHE
    if key is not None and not marker.is_symlink() and not previous.is_symlink():
        try:
            with marker.open("rb") as file:
                cache = json.loads(file.read(16_384))
            if isinstance(cache, dict) and cache.get("key") == key and cache.get("output") == _media_fingerprint(previous):
                track = cache["track"]
                timescale = _mp4_timescale(track["time_base"])
                # Only the already marked video is reused. Dialogue and subtitles
                # are rebuilt from the current project and explicitly mapped.
                _run([*ffmpeg, "-xerror", *_MP4_LOCAL_INPUT, "-i", str(previous), *inputs_and_maps,
                      "-c:v", "copy", "-copytb", "1", "-video_track_timescale", timescale,
                      *audio_and_subtitles], timeout=timeout)
                if _mp4_video_track(output) == track and _media_file_stamp(source) == key["source"]["stamp"]:
                    return key, track
        except (KeyError, TypeError, ValueError, OSError, MediaError):
            pass  # Cache is optional. Preserve original encoding behavior.

    notice = output.parent / "notice.txt"
    notice.write_text(notice_text, encoding="utf-8")
    overlay = _drawtext(notice, font_size, x, y, box, font=font)
    _run([*ffmpeg, "-i", str(source), *inputs_and_maps,
          "-vf", f"{normalize_pts},{overlay},{pad}",
          *_MP4_VIDEO_ENCODE, *audio_and_subtitles], timeout=timeout)
    if key is not None:
        try:
            return key, _mp4_video_track(output)
        except (KeyError, TypeError, ValueError, OSError, MediaError):
            pass
    return None


def _save_mp4_video_cache(cache: tuple[dict, dict], source: Path, output: Path, workspace: Path) -> None:
    key, track = cache
    try:
        if _media_file_stamp(source) != key["source"]["stamp"]:
            return
        temporary = workspace / _MP4_VIDEO_CACHE
        temporary.write_text(json.dumps({"key": key, "track": track, "output": _media_fingerprint(output)}),
                             encoding="utf-8")
        os.replace(temporary, output.parent / _MP4_VIDEO_CACHE)
    except OSError:
        pass  # A successful delivery does not depend on writable cache metadata.


def _tagged_wav(source: Path, output: Path) -> None:
    _run([
        _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), "-map_metadata", "-1", "-c:a", "pcm_s24le",
        "-metadata", f"comment={SYNTHESIS_NOTICE}", str(output),
    ], timeout=3600)


def _prepare_background(folder: Path, track: dict, duration_ms: int, workspace: Path) -> dict:
    source = background_audio_path(folder, track["filename"])
    if not source.is_file():
        raise MediaError("背景音轨文件缺失，请重新导入或移除背景音轨。")
    gain_db = track["gain_db"]
    if not isinstance(gain_db, int) or not -30 <= gain_db <= 0:
        raise MediaError("背景音轨音量必须在 -30 到 0 dB 之间。")
    normalized = workspace / "background.wav"
    _run([
        _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-xerror", "-y",
        *_BACKGROUND_INPUT_OPTIONS, "-i", str(source),
        "-map", "0:a:0", "-t", f"{duration_ms / 1000:.3f}", "-ar", str(SAMPLE_RATE),
        "-ac", "1", "-c:a", "pcm_s24le", str(normalized),
    ], timeout=max(3600, duration_ms // 500))
    frames, _ = _clip_info(normalized)
    if not frames:
        raise MediaError("背景音轨没有可混合的音频。")
    return {"path": normalized, "frames": frames, "start_frame": 0, "background_gain": 10 ** (gain_db / 20)}


def render_exports(
    project: dict, folder: Path, format: str, stems: bool = True, *, allow_draft: bool = False,
) -> list[dict]:
    """Export complete audio/video, optionally admitting an explicitly unreviewed draft.

    Draft mode relaxes only the human-review gate. Real clip format, path,
    duration and source-bound checks still apply to every segment.
    """
    if format not in {"wav", "m4a", "mp3", "mp4"}:
        raise MediaError("暂不支持此导出格式。")
    folder = Path(folder).resolve()
    segments = sorted(project.get("segments", []), key=lambda s: (s["start_ms"], s["id"]))
    if not segments:
        raise MediaError("没有可导出的台词，请先识别或导入字幕。")
    source = folder / Path(project["source_file"]).name
    media = probe(source)
    duration_ms = media["duration_ms"]
    speaker_map = {speaker["id"]: speaker for speaker in project.get("speakers", [])}
    overlap_ids = set()
    previous_end = -1
    for index, segment in enumerate(segments):
        if (
            segment["start_ms"] < previous_end
            or (index + 1 < len(segments) and segments[index + 1]["start_ms"] < segment["end_ms"])
        ):
            overlap_ids.add(segment["id"])
        previous_end = max(previous_end, segment["end_ms"])
    clips, timeline, clip_paths = [], [], {}
    for segment in segments:
        segment_id = _safe_id(segment["id"])
        role = _safe_id(segment.get("speaker_id", "narrator"))
        if role not in speaker_map:
            raise MediaError(f"片段 {segment_id} 没有有效的角色绑定。")
        if not str(segment.get("translation", "")).strip():
            raise MediaError(f"片段 {segment_id} 缺少译文。")
        if segment.get("status") not in ({"ready", "review"} if allow_draft else {"ready"}):
            raise MediaError(f"片段 {segment_id} 尚未确认就绪，请先校审并生成配音。")
        if not segment.get("audio_url") or not segment.get("generated_duration_ms"):
            raise MediaError(f"片段 {segment_id} 配音已失效，请重新生成后导出。")
        start, end = int(segment["start_ms"]), int(segment["end_ms"])
        if start < 0 or end <= start or end > duration_ms:
            raise MediaError(f"片段 {segment_id} 的时间窗超出素材范围。")
        source_end = int(segment.get("source_end_ms", end))
        if not start < source_end <= end:
            raise MediaError(f"片段 {segment_id} 的原文时间窗无效。")
        path = _segment_clip_path(folder, segment)
        if not path.is_file():
            raise MediaError(f"片段 {segment_id} 音频缺失，请重新生成配音。")
        clip_paths[segment_id] = path
        # Verify the actual clip, not client-supplied durations or status alone.
        frames, exact_ms = _clip_info(path)
        if exact_ms <= 0:
            raise MediaError(f"片段 {segment_id} 的配音时长无效，请重新生成。")
        if frames > round((end - start) * SAMPLE_RATE / 1000):
            raise MediaError(f"片段 {segment_id} 配音超出时间窗，请精简译文或调整时间窗后重新生成。")
        start_frame = round(start * SAMPLE_RATE / 1000)
        if start_frame + frames > round(duration_ms * SAMPLE_RATE / 1000):
            raise MediaError(f"片段 {segment_id} 配音超出视频末尾，无法完整导出。")
        clips.append({
            "path": path, "speaker_id": role, "frames": frames, "start_frame": start_frame,
        })
        speaker = speaker_map[role]
        timeline.append({
            "segment_id": segment_id, "speaker_id": role, "speaker_name": speaker.get("name", role),
            "voice_id": speaker.get("voice_id"), "voice_provider": speaker.get("voice_provider", "system"),
            "source_text": segment.get("text", ""), "target_text": segment["translation"],
            "source_start_ms": start, "source_end_ms": source_end,
            "dubbing_window_end_ms": end,
            "actual_start_ms": start, "actual_end_ms": start + exact_ms,
            "generated_duration_ms": exact_ms, "confidence": segment.get("confidence"),
            "overlap": bool(segment.get("overlap", False) or segment_id in overlap_ids),
            "review_status": segment["status"], "flags": segment.get("flags", []),
            "audio_file": f"clips/{segment_id}.wav",
        })
    with tempfile.TemporaryDirectory(prefix="export-", dir=folder) as temporary:
        workspace = Path(temporary)
        assembly = workspace / "assembly"
        assembly.mkdir()
        background_track = project.get("background_audio")
        background = _prepare_background(folder, background_track, duration_ms, workspace) if background_track else None
        master, role_paths, gain = _mix(clips, duration_ms, assembly, stems, background=background)
        files: list[tuple[Path, str]] = []
        srt = "\n\n".join(
            f"{index}\n{_stamp(s['start_ms'])} --> {_stamp(s['end_ms'])}\n{_subtitle_text(s['translation'])}"
            for index, s in enumerate(segments, 1)
        ) + "\n"
        target_subtitles = workspace / "subtitles.srt"
        target_subtitles.write_text(srt, encoding="utf-8")
        language = str(project.get("target_language", "zh-CN")).lower().split("-")[0]
        # MP4 uses ISO 639-2 language codes. Unknown pairs remain explicitly undetermined.
        language_code = {"zh": "chi", "en": "eng", "ja": "jpn", "ko": "kor",
                         "fr": "fra", "de": "deu", "es": "spa"}.get(language, "und")
        output = workspace / f"dubbing.{format}"
        video_cache = None
        if format == "wav":
            _tagged_wav(master, output)
        elif format in {"m4a", "mp3"}:
            _run([
                _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(master), "-c:a", "aac" if format == "m4a" else "libmp3lame",
                "-b:a", "192k", "-ar", str(SAMPLE_RATE),
                "-metadata", f"comment={SYNTHESIS_NOTICE}", str(output),
            ], timeout=3600)
        else:
            if not media["width"]:
                raise MediaError("素材没有视频画面，无法导出 MP4。")
            video_cache = _render_mp4(source, master, target_subtitles, output, media, language, language_code)
        files.append((output, "video" if format == "mp4" else "audio"))
        for role, role_path in role_paths.items():
            target = workspace / f"speaker-{role}.wav"
            _tagged_wav(role_path, target)
            files.append((target, "stem"))
        source_srt = "\n\n".join(
            f"{index}\n{_stamp(s['start_ms'])} --> {_stamp(s.get('source_end_ms', s['end_ms']))}\n{_subtitle_text(s.get('text', ''))}"
            for index, s in enumerate(segments, 1)
        ) + "\n"
        # VTT voice annotations retain the role mapping even when cues overlap.
        vtt = "WEBVTT\n\n" + "\n\n".join(
            f"{s['id']}\n{_stamp(s['start_ms'], vtt=True)} --> {_stamp(s['end_ms'], vtt=True)}\n"
            f"<v {html.escape(str(speaker_map[s['speaker_id']].get('name', s['speaker_id'])).replace(chr(10), ' ').replace(chr(13), ' '))}>"
            f"{html.escape(_subtitle_text(s['translation']), quote=False)}</v>"
            for s in segments
        ) + "\n"
        for name, content in (("subtitles.srt", srt), ("subtitles.vtt", vtt), ("sources.srt", source_srt)):
            target = workspace / name
            target.write_text(content, encoding="utf-8")
            files.append((target, "subtitle"))
        metadata = {
            "schema_version": 1, "project_id": project.get("id"), "name": project.get("name"),
            "target_language": project.get("target_language", "zh-CN"),
            "timebase": "milliseconds_from_video_start", "duration_ms": duration_ms,
            "synthesis_notice": SYNTHESIS_NOTICE,
            "machine_draft": bool(allow_draft),
            "review_status": "pending" if any(s["status"] != "ready" for s in segments) else "ready",
            "audio": {"sample_rate": SAMPLE_RATE, "channels": 1, "wav_bit_depth": 24,
                      "format": format, "mix_gain": gain, "contains_original_dialogue": False,
                      "contains_original_music_and_effects": False},
            "subtitles": {"sidecar": ["subtitles.srt", "subtitles.vtt"],
                          "embedded": format == "mp4", "codec": "mov_text" if format == "mp4" else None,
                          "language": language_code, "can_disable_in_player": format == "mp4"},
            "speakers": [
                {key: speaker.get(key) for key in ("id", "name", "voice_id", "voice_provider", "authorization")}
                for speaker in project.get("speakers", [])
            ],
            "segments": timeline,
        }
        if background:
            metadata["audio"]["background_track"] = {
                "source": "user_supplied", "gain_db": background_track["gain_db"], "start_ms": 0,
                "mixed_frames": min(background["frames"], round(duration_ms * SAMPLE_RATE / 1000)),
            }
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "synthesis_notice": SYNTHESIS_NOTICE, "project_id": project.get("id"),
            "segment_count": len(timeline), "duration_ms": duration_ms,
            "machine_draft": metadata["machine_draft"], "review_status": metadata["review_status"],
            "review_notice": "自动生成的译配初稿，未经人工逐句校审。" if allow_draft else "按片段就绪状态导出。",
            "pending_review_segment_ids": [s["id"] for s in segments if s["status"] != "ready"],
            "validation": {"all_segments_ready": all(s["status"] == "ready" for s in segments), "all_clips_within_windows": True,
                           "all_clips_within_source": True, "actual_clip_files_verified": True},
            "audio": metadata["audio"],
            "subtitles": metadata["subtitles"],
            "source_audio": ("混入了用户提供的无对白背景音轨；应用未提取原片音轨。"
                             if background else "仅导出目标语言纯配音；原片音乐与音效未混入。"),
            "flags": [{"segment_id": entry["segment_id"], "flags": entry["flags"]}
                      for entry in timeline if entry["flags"]],
            "format_notes": (
                "WAV 和角色分轨从视频起点开始，静音补齐至片长。"
                "AAC/MP3 编码可能带有编码延迟；同步基准为 JSON 以及包内 PCM WAV。"
            ),
        }
        interoperable = {
            "language": "en",
            "segments": [
                {
                    "start": segment["start_ms"] / 1000,
                    "end": segment.get("source_end_ms", segment["end_ms"]) / 1000,
                    "text": segment.get("text", ""),
                    "speaker": segment.get("speaker_id", "narrator"),
                }
                for segment in segments
            ],
            "metadata": {
                "source": "Yingyi Studio project export",
                "timebase": "seconds_from_video_start",
                "note": "Segment-level interchange; no word-level forced alignment is asserted.",
            },
        }
        # Supply a lossless sync reference for compressed deliveries as well.
        if format != "wav":
            reference = workspace / "dubbing-reference.wav"
            _tagged_wav(master, reference)
            files.append((reference, "audio"))
        for name, content in (
            ("timeline.json", metadata), ("quality-report.json", report),
            ("whisperx-compatible.json", interoperable),
        ):
            target = workspace / name
            target.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
            files.append((target, "metadata"))
        archive = workspace / "delivery.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as bundle:
            for path, _ in files:
                # Video and compressed audio already use codecs designed to reduce size.
                stored = path == output and format != "wav"
                bundle.write(path, path.name, compress_type=zipfile.ZIP_STORED if stored else None)
            for segment in segments:
                path = clip_paths[segment["id"]]
                bundle.write(path, f"clips/{segment['id']}.wav")
        files.append((archive, "archive"))
        outputs = []
        for path, kind in files:
            target = folder / path.name
            os.replace(path, target)
            outputs.append({"name": target.name, "kind": kind, "size": target.stat().st_size})
        if video_cache is not None:
            _save_mp4_video_cache(video_cache, source, folder / output.name, workspace)
        return outputs


def create_demo(folder: Path) -> dict:
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    voices = system_voices()
    english = next((v["id"] for v in voices if v["language"].startswith("en")), None)
    chinese = next((v["id"] for v in voices if v["language"].startswith("zh")), None)
    if not english:
        raise MediaError("示例需要 Windows 英语系统音色，请先安装英语语音包。")
    duration_ms = 26_000
    definitions = [
        (900, 5800, "Every story begins with a voice.", "每一个故事，都从一个声音开始。"),
        (7000, 11800, "Here, the words can change. The meaning stays.", "在这里，语言可以改变，含义依然保留。"),
        (13000, 18000, "Listen to this scene in a new language.", "用一种新的语言，聆听这一幕。"),
        (19500, 24900, "This sample includes prepared subtitles for you to edit.", "这个示例附带预设字幕，你可以直接编辑。"),
    ]
    segments = [
        {
            "id": f"demo_{index}", "start_ms": start, "end_ms": end,
            "speaker_id": "narrator", "text": text, "translation": translation,
            "status": "draft", "flags": ["预设示例字幕，非自动识别结果"],
            "audio_url": None, "generated_duration_ms": None,
        }
        for index, (start, end, text, translation) in enumerate(definitions, 1)
    ]
    with tempfile.TemporaryDirectory(prefix="demo-", dir=folder) as temporary:
        workspace = Path(temporary)
        clips = []
        with speech_session():
            for segment in segments:
                raw = workspace / f"{segment['id']}-raw.wav"
                clip = workspace / f"{segment['id']}.wav"
                synthesize_system(segment["text"], english, raw)
                result = render_segment(raw, clip, segment["end_ms"] - segment["start_ms"])
                if result["flags"]:
                    raise MediaError("系统英语音色未能适配示例时间轴，请选择常规语速音色。")
                frames, _ = _clip_info(clip)
                clips.append({
                    "path": clip, "speaker_id": "narrator", "frames": frames,
                    "start_frame": round(segment["start_ms"] * SAMPLE_RATE / 1000),
                })
        master, _, _ = _mix(clips, duration_ms, workspace, False)
        labels = [
            ("brand.txt", "YINGYI / STUDIO", 28, "70", "56", "fontcolor=0x8de0d1"),
            ("title.txt", "让故事，换一种语言", 66, "70", "155", ""),
            ("intro.txt", "ENGLISH TO CHINESE  /  LOCAL VOICE DEMO", 22, "74", "256", "fontcolor=0x8da8b5"),
            ("note.txt", "本地合成示例 · 预设中英字幕 · 非自动识别结果", 24, "70", "638", "fontcolor=0x8da8b5"),
        ]
        filters = [
            "drawgrid=width=80:height=80:thickness=1:color=0x2b5568@0.14",
            "drawbox=x=0:y=0:w=iw:h=8:color=0x8de0d1:t=fill",
            "drawbox=x=70:y=358:w=1140:h=218:color=0x132b3c@0.86:t=fill",
            "drawbox=x=70:y=358:w=5:h=218:color=0x8de0d1:t=fill",
        ]
        for name, text, size, x, y, extra in labels:
            textfile = workspace / name
            textfile.write_text(text, encoding="utf-8")
            filters.append(_drawtext(textfile, size, x, y, extra))
        for index, segment in enumerate(segments):
            for language, text, size, y in (
                ("en", segment["text"], 31, "408"),
                ("zh", segment["translation"], 34, "478"),
            ):
                textfile = workspace / f"line-{index}-{language}.txt"
                textfile.write_text(text, encoding="utf-8")
                filters.append(_drawtext(
                    textfile, size, "100", y,
                    f"enable='between(t,{segment['start_ms']/1000},{segment['end_ms']/1000})'",
                ))
        source = folder / "source.mp4"
        _run([
            _tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=0x091824:s=1280x720:r=25",
            "-i", str(master), "-vf", ",".join(filters),
            "-map", "0:v:0", "-map", "1:a:0",
            "-t", str(duration_ms / 1000), "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", "-metadata",
            "comment=AI-generated English system narration; prepared bilingual demonstration subtitles",
            str(source),
        ], timeout=600)
    return {
        "source_file": source.name, "media": probe(source), "segments": segments,
        "speakers": [{
            "id": "narrator", "name": "旁白", "color": "#94a3b8",
            "voice_provider": "system", "voice_id": chinese or "Microsoft Huihui Desktop",
            "authorization": None,
        }],
    }

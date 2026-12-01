"""Format and HTTP adapters; no upstream application code is bundled."""
from __future__ import annotations

import hashlib
import json
import math
import re
import wave
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .models import Segment, Speaker, narrator

COLORS = ["#846ee3", "#4b9f94", "#dc9c52", "#d37594", "#6499d4", "#a38b6b"]


def _identifier(value, prefix: str, index: int) -> str:
    label = str(value or f"{prefix}_{index:04d}")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", label):
        return label
    return prefix + "_" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]


def _milliseconds(value, scale: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("时间必须为数值：WhisperX 使用秒，影译时间轴使用毫秒")
    if not math.isfinite(value) or value < 0:
        raise ValueError("时间不能为负数或非有限值")
    return round(value * scale)


def import_timeline(content: str, duration_ms: int) -> tuple[list[dict], list[dict]]:
    """Accept WhisperX/SoniTranslate segments, exported timeline, or native project."""
    try:
        payload = json.loads(content)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("时间轴 JSON 无法解析") from exc
    rows = payload.get("segments") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not rows or len(rows) > 20000:
        raise ValueError("JSON 需包含 1–20000 条 segments")
    metadata = {}
    if isinstance(payload, dict) and isinstance(payload.get("speakers"), list):
        metadata = {str(s.get("id")): s for s in payload["speakers"] if isinstance(s, dict)}
    speakers = {"narrator": narrator()}
    segments, seen = [], set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"第 {index} 条台词不是 JSON 对象")
        if "source_start_ms" in row:
            start = _milliseconds(row["source_start_ms"], 1)
            end = _milliseconds(row.get("source_end_ms"), 1)
        elif "start_ms" in row:
            start = _milliseconds(row["start_ms"], 1)
            end = _milliseconds(row.get("end_ms"), 1)
        else:
            start = _milliseconds(row.get("start"), 1000)
            end = _milliseconds(row.get("end"), 1000)
        if end > duration_ms or start >= end:
            raise ValueError(f"第 {index} 条台词的时间窗无效或超出视频长度")
        text = row.get("source_text", row.get("text", ""))
        translated = row.get("target_text", row.get("translation", ""))
        if not isinstance(text, str) or not text.strip() or not isinstance(translated, str):
            raise ValueError(f"第 {index} 条台词需包含英文 text/source_text，译文须为字符串")
        speaker_label = row.get("speaker_id", row.get("speaker"))
        if speaker_label is not None and not isinstance(speaker_label, (str, int)):
            raise ValueError(f"第 {index} 条说话人标签应为字符串")
        if not speaker_label and isinstance(row.get("words"), list):
            labels = {str(w["speaker"]) if isinstance(w, dict) and w.get("speaker") else None
                      for w in row["words"]}
            if len(labels) == 1 and None not in labels:
                speaker_label = labels.pop()
        unknown = not speaker_label or str(speaker_label).lower() in {"unknown", "none", "null", "narrator"}
        speaker_id = "narrator" if unknown else _identifier(speaker_label, "speaker", index)
        if speaker_id not in speakers:
            meta = metadata.get(str(speaker_label), {})
            name = str(meta.get("name") or speaker_label)[:120]
            speakers[speaker_id] = Speaker(
                id=speaker_id, name=name, color=COLORS[(len(speakers) - 1) % len(COLORS)]
            ).model_dump()
        if len(speakers) > 200:
            raise ValueError("说话人数量不得超过 200")
        segment_id = _identifier(row.get("segment_id", row.get("id")), "seg", index)
        if segment_id in seen:
            raise ValueError(f"台词编号重复：{segment_id}")
        seen.add(segment_id)
        flags = ["外部时间轴已导入，请校审文本与角色"]
        if unknown:
            flags.append("说话人未识别，已合并旁白")
        segments.append(Segment(id=segment_id, start_ms=start, end_ms=end,
                                speaker_id=speaker_id, text=text.strip(),
                                translation=translated.strip(), flags=flags,
                                status="review").model_dump())
    segments.sort(key=lambda s: (s["start_ms"], s["end_ms"]))
    furthest_end = 0
    for segment in segments:
        if segment["start_ms"] < furthest_end:
            segment["flags"].append("对白重叠，请校审")
        furthest_end = max(furthest_end, segment["end_ms"])
    return segments, list(speakers.values())


def cosyvoice_url(settings: dict) -> str:
    value = settings.get("cosyvoice_url", "http://127.0.0.1:50000").rstrip("/")
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or
            parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or
            parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("CosyVoice 只允许连接本机服务")
    return value


def cosyvoice_status(settings: dict) -> dict:
    try:
        url = cosyvoice_url(settings)
        with httpx.Client(timeout=1, trust_env=False, follow_redirects=False) as client:
            result = client.get(url + "/openapi.json")
            result.raise_for_status()
            supported = "/inference_cross_lingual" in result.json().get("paths", {})
        return {"configured": True, "reachable": supported}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return {"configured": bool(settings.get("cosyvoice_url")), "reachable": False}


def synthesize_cosyvoice(text: str, reference: Path, output: Path, settings: dict) -> None:
    """Official FastAPI cross-lingual endpoint emits mono signed 16-bit raw PCM."""
    if not reference.is_file():
        raise ValueError("授权声音样本不存在，请重新登记音色")
    rate = settings.get("cosyvoice_sample_rate", 24000)
    if rate not in {22050, 24000, 48000}:
        raise ValueError("CosyVoice 采样率应与服务端模型一致")
    try:
        with reference.open("rb") as handle, httpx.Client(
            timeout=httpx.Timeout(600, connect=5), trust_env=False, follow_redirects=False
        ) as client:
            with client.stream("POST", cosyvoice_url(settings) + "/inference_cross_lingual",
                               data={"tts_text": text},
                               files={"prompt_wav": ("reference.wav", handle, "audio/wav")}) as response:
                if response.status_code != 200:
                    raise ValueError(f"CosyVoice 服务返回 HTTP {response.status_code}，请检查服务日志")
                content_type = response.headers.get("content-type", "").lower()
                if "json" in content_type or "text/" in content_type:
                    raise ValueError("CosyVoice 未返回音频；需使用官方 FastAPI cross_lingual 接口")
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > 40 * 1024**2:
                        raise ValueError("CosyVoice 单句返回音频过大")
                    chunks.append(chunk)
        pcm = b"".join(chunks)
        if len(pcm) < 200 or len(pcm) % 2 or pcm.startswith((b"{", b"<", b"RIFF")):
            raise ValueError("CosyVoice 应返回 16-bit 单声道 PCM，收到的内容格式不兼容")
        output.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(output), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(pcm)
    except httpx.HTTPError as exc:
        raise ValueError("无法完成 CosyVoice 推理，请确认本机服务已启动且模型加载成功") from exc

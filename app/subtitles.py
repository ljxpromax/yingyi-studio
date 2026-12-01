"""Strict SRT/WebVTT parsing, preserving source timing and Unicode dialogue."""
from __future__ import annotations

import re
import html
from uuid import uuid4

STAMP = r"(?:(\d{1,3}):)?(\d{2}):(\d{2})[,.](\d{3})"
TIMING = re.compile(rf"^\s*({STAMP})\s*-->\s*({STAMP})(?:\s+.*)?$")


def milliseconds(value: str) -> int:
    match = re.fullmatch(STAMP, value.strip())
    if not match:
        raise ValueError(f"无效字幕时间码：{value}")
    hours, minutes, seconds, fraction = match.groups()
    if int(minutes) > 59 or int(seconds) > 59:
        raise ValueError("字幕时间码的分、秒应在 00–59 之间")
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(fraction)


def parse_subtitles(content: str, duration_ms: int) -> list[dict]:
    text = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n[ \t]*\n", text.strip())
    result = []
    for block in blocks:
        lines = block.splitlines()
        if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_index = next((i for i, line in enumerate(lines[:2]) if "-->" in line), None)
        if timing_index is None:
            raise ValueError("字幕格式无效：每段必须包含起止时间码")
        timing = lines[timing_index].split("-->", 1)
        start = milliseconds(timing[0].strip())
        end = milliseconds(timing[1].strip().split()[0])
        if start >= end or end > duration_ms + 40:
            raise ValueError("字幕时间窗无效或超出视频时长")
        body = "\n".join(lines[timing_index + 1:]).strip()
        body = re.sub(r"</?(?:b|i|u|c(?:\.[^>]*)?|v(?:\s+[^>]*)?|lang(?:\s+[^>]*)?)>", "", body)
        body = html.unescape(body)
        if not body:
            raise ValueError("字幕正文不能为空")
        result.append({
            "id": uuid4().hex[:12], "start_ms": start, "end_ms": min(end, duration_ms),
            "speaker_id": "narrator", "text": body, "translation": "",
            "status": "review", "flags": ["字幕导入：说话人待确认"],
            "audio_url": None, "generated_duration_ms": None,
        })
    if not result:
        raise ValueError("未读取到有效的 SRT / VTT 字幕")
    return sorted(result, key=lambda s: (s["start_ms"], s["end_ms"]))

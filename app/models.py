"""Validated editable state. Generated files are managed only by the server."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class Authorization(BaseModel):
    confirmed: bool = False
    holder: str = Field(default="", max_length=200)
    scope: str = Field(default="", max_length=1000)
    expires_at: str = ""
    consent_id: str = Field(default="", max_length=200)

    @field_validator("expires_at")
    @classmethod
    def valid_date(cls, value: str) -> str:
        if value:
            date.fromisoformat(value)
        return value


class Speaker(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    name: str = Field(min_length=1, max_length=120)
    color: str = Field(default="#8b80e8", pattern=r"^#[0-9a-fA-F]{6}$")
    voice_provider: Literal["system", "openai", "custom", "cosyvoice"] = "system"
    voice_id: str = Field(default="Microsoft Huihui Desktop", max_length=200)
    authorization: Authorization | None = None


class Segment(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    speaker_id: str = Field(default="narrator", pattern=r"^[A-Za-z0-9_-]{1,80}$")
    text: str = Field(default="", max_length=8000)
    translation: str = Field(default="", max_length=4096)
    status: Literal["draft", "review", "ready"] = "draft"
    flags: list[str] = Field(default_factory=list, max_length=30)
    audio_url: str | None = None
    generated_duration_ms: int | None = None

    @model_validator(mode="after")
    def valid_window(self):
        if self.end_ms <= self.start_ms:
            raise ValueError("台词结束时间必须晚于开始时间")
        return self


class ProjectUpdate(BaseModel):
    revision: int
    name: str | None = Field(default=None, min_length=1, max_length=160)
    target_language: str | None = None
    segments: list[Segment] | None = Field(default=None, max_length=20000)
    speakers: list[Speaker] | None = Field(default=None, max_length=200)


class SegmentEdits(BaseModel):
    revision: int
    segments: list[Segment] = Field(min_length=1, max_length=20000)


class SettingsUpdate(BaseModel):
    base_url: str = "https://api.openai.com/v1"
    translation_model: str = Field(default="gpt-4o-mini", min_length=1, max_length=100)
    transcription_model: str = Field(default="gpt-4o-transcribe-diarize", min_length=1, max_length=100)
    tts_model: str = Field(default="gpt-4o-mini-tts", min_length=1, max_length=100)
    asr_provider: Literal["local", "cloud", "whisperx"] = "local"
    translation_provider: Literal["local", "cloud"] = "local"
    whisper_model: Literal["tiny.en", "base.en", "small.en", "medium.en", "small", "medium", "large-v3"] = "base.en"
    api_key: str | None = Field(default=None, max_length=1000)
    cosyvoice_url: str = "http://127.0.0.1:50000"
    cosyvoice_sample_rate: Literal[22050, 24000, 48000] = 24000

    @field_validator("cosyvoice_url")
    @classmethod
    def local_service(cls, value: str) -> str:
        from urllib.parse import urlsplit
        parsed = urlsplit(value)
        _ = parsed.port
        if (parsed.scheme not in {"http", "https"} or
                parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or
                parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("CosyVoice 地址必须是本机 HTTP(S) 地址，不带凭据或查询参数")
        return value.rstrip("/")

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        from urllib.parse import urlsplit
        parsed = urlsplit(value)
        _ = parsed.port
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("服务地址必须是不带凭据、查询参数的 HTTP(S) URL")
        if parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("远程服务必须使用 HTTPS；本机服务可用 HTTP")
        return value.rstrip("/")


class TranscribeRequest(BaseModel):
    provider: Literal["local", "cloud", "whisperx"] | None = None


class SynthesizeRequest(BaseModel):
    segment_ids: list[str] | None = Field(default=None, max_length=20000)


class ExportRequest(BaseModel):
    format: Literal["wav", "m4a", "mp3", "mp4"] = "wav"
    stems: bool = True


def narrator() -> dict:
    return Speaker(id="narrator", name="旁白", color="#94a3b8").model_dump()

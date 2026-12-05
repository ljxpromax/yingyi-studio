"""Provider boundary tests use HTTP mocks; no paid calls or model downloads."""
import copy
import io
import json
import sys
import types
import wave

import httpx
import pytest

from app import providers


@pytest.fixture
def segments():
    return [
        {"id": "s1", "text": "Do not open the door.", "start_ms": 0,
         "end_ms": 2000, "speaker_id": "speaker_001"},
        {"id": "s2", "text": "We must leave now.", "start_ms": 2000,
         "end_ms": 4000, "speaker_id": "speaker_002"},
    ]


def cloud(monkeypatch, handler):
    monkeypatch.setattr(providers, "_client", lambda _settings: httpx.Client(
        base_url="https://provider.test/v1/", transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer sk-test-only"},
    ))


def translation_reply(rows):
    return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"translations": rows}, ensure_ascii=False),
    }}]})


def test_cloud_translation_matches_ids_and_preserves_source(monkeypatch, segments):
    before = copy.deepcopy(segments)
    seen = []

    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        payload = json.loads(request.content)
        seen.append(json.loads(payload["messages"][1]["content"]))
        return translation_reply([
            {"id": "s2", "translation": "我们必须马上离开。"},
            {"id": "s1", "translation": "别开门。"},
        ])

    cloud(monkeypatch, handler)
    result = providers.translate(segments, "zh-CN", {}, lambda *_: None)
    assert result == {"s1": "别开门。", "s2": "我们必须马上离开。"}
    assert segments == before
    assert set(seen[0]["inputs"][0]) == {"id", "text", "speaker", "available_duration_ms"}


@pytest.mark.parametrize("rows", [
    [{"id": "s1", "translation": "别开门。"}],
    [{"id": "s1", "translation": "别开门。"}, {"id": "s1", "translation": "重复。"}],
    [{"id": "s1", "translation": "别开门。"}, {"id": "new", "translation": "新增。"}],
    [{"id": "s1", "translation": "别开门。", "start_ms": 30},
     {"id": "s2", "translation": "马上离开。"}],
    [{"id": "s1", "translation": ""}, {"id": "s2", "translation": "马上离开。"}],
])
def test_cloud_translation_rejects_invalid_output(monkeypatch, segments, rows):
    before = copy.deepcopy(segments)
    cloud(monkeypatch, lambda _: translation_reply(rows))
    with pytest.raises(providers.ProviderError, match="全部译文保持原状"):
        providers.translate(segments, "zh-CN", {}, lambda *_: None)
    assert segments == before


def test_rejects_duplicate_json_fields(segments):
    with pytest.raises(providers.ProviderError, match="重复字段"):
        providers._parse_translation('{"translations":[],"translations":[]}', segments)


def test_later_batch_error_is_transactional(monkeypatch):
    rows = [dict(id=f"s{i}", text="Hello", start_ms=i * 1000,
                 end_ms=(i + 1) * 1000, speaker_id="narrator") for i in range(31)]
    before = copy.deepcopy(rows)
    requests = []

    def handler(request):
        user = json.loads(json.loads(request.content)["messages"][1]["content"])
        requests.append(user)
        if len(requests) == 2:
            return translation_reply([])
        return translation_reply([{"id": item["id"], "translation": "你好"}
                                  for item in user["inputs"]])

    cloud(monkeypatch, handler)
    with pytest.raises(providers.ProviderError, match="第 2/2 批"):
        providers.translate(rows, "zh-CN", {}, lambda *_: None)
    assert rows == before
    assert len(requests[1]["context_only"]) == 3
    assert all(row["translation"] == "你好" for row in requests[1]["context_only"])


def test_http_errors_do_not_expose_provider_body_or_key():
    secret = "sk-pretend-secret-value"
    with httpx.Client(base_url="https://provider.test/v1/", transport=httpx.MockTransport(
        lambda _: httpx.Response(401, json={"error": {"message": secret}})
    )) as client:
        with pytest.raises(providers.ProviderError) as caught:
            providers._request(client, "audio/speech", "测试")
    assert secret not in str(caught.value)
    assert "401" in str(caught.value)


def test_network_errors_do_not_expose_request_details():
    def fail(request):
        raise httpx.ConnectError("sk-hidden-token", request=request)

    with httpx.Client(base_url="https://provider.test/v1/",
                      transport=httpx.MockTransport(fail)) as client:
        with pytest.raises(providers.ProviderError) as caught:
            providers._request(client, "audio/speech", "测试")
    assert "sk-hidden-token" not in str(caught.value)


@pytest.mark.parametrize("url", [
    "http://remote.example/v1", "https://user:secret@example.com/v1",
    "https://example.com/v1?api_key=secret", "https://example.com/#secret",
])
def test_client_rejects_unsafe_service_addresses(url):
    with pytest.raises(providers.ProviderError):
        providers._client({"base_url": url, "api_key": "sk-test"})


@pytest.mark.parametrize("authorization", [
    None, {"confirmed": False},
    {"confirmed": True, "holder": "Actor", "scope": "Film", "consent_id": "cons_1",
     "expires_at": "2000-01-01"},
    {"confirmed": True, "holder": "Actor", "scope": "Film", "consent_id": "",
     "expires_at": "2099-01-01"},
])
def test_custom_speech_authorization_before_any_network(monkeypatch, tmp_path, authorization):
    def no_network(_):
        pytest.fail("Unauthorized custom voices must not send a request")

    monkeypatch.setattr(providers, "_client", no_network)
    with pytest.raises(providers.ProviderError):
        providers.synthesize_cloud("你好", {
            "voice_provider": "custom", "voice_id": "voice_1", "authorization": authorization,
        }, tmp_path / "voice.wav", {})


def test_custom_voice_cannot_bypass_auth_by_builtin_provider(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "_client", lambda _: pytest.fail("Must block before network"))
    with pytest.raises(providers.ProviderError, match="自定义音色"):
        providers.synthesize_cloud("你好", {"voice_provider": "openai", "voice_id": "voice_1"},
                                   tmp_path / "voice.wav", {})


def test_custom_speech_posts_voice_object_and_saves_wav(monkeypatch, tmp_path):
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 240)
    audio = stream.getvalue()
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=audio)

    cloud(monkeypatch, handler)
    target = tmp_path / "speech.wav"
    providers.synthesize_cloud("你好", {
        "voice_provider": "custom", "voice_id": "voice_123",
        "authorization": {"confirmed": True, "holder": "Actor", "scope": "Film",
                          "consent_id": "cons_123", "expires_at": "2099-01-01"},
    }, target, {})
    assert target.read_bytes() == audio
    assert sent[0]["voice"] == {"id": "voice_123"}
    assert sent[0]["response_format"] == "wav"


def test_clone_uploads_consent_before_sample(monkeypatch, tmp_path):
    consent = tmp_path / "consent.wav"
    sample = tmp_path / "sample.wav"
    consent.write_bytes(b"consent-audio")
    sample.write_bytes(b"sample-audio")
    monkeypatch.setattr(providers.media, "probe", lambda _: {"has_audio": True, "duration_ms": 10000})
    calls = []

    def handler(request):
        calls.append((request.url.path, request.content))
        return httpx.Response(200, json={"id": "cons_123" if len(calls) == 1 else "voice_123"})

    cloud(monkeypatch, handler)
    assert providers.clone_voice("Actor", consent, sample, {}) == {
        "voice_id": "voice_123", "consent_id": "cons_123",
    }
    assert calls[0][0].endswith("/audio/voice_consents")
    assert b'name="language"' in calls[0][1] and b"\r\nzh\r\n" in calls[0][1]
    assert calls[1][0].endswith("/audio/voices")
    assert b"cons_123" in calls[1][1] and b'name="audio_sample"' in calls[1][1]


def test_diarization_preserves_repeated_speaker_and_unknown_fallback():
    parsed = providers._parse_diarized({"segments": [
        {"start": 0, "end": 1.1, "text": "Hello", "speaker": "A"},
        {"start": 1, "end": 2, "text": "Hi", "speaker": "B"},
        {"start": 2, "end": 3, "text": "Again", "speaker": "A"},
        {"start": 3, "end": 4, "text": "Hmm", "speaker": None},
    ]}, 4000)
    rows = parsed["segments"]
    assert rows[0]["speaker_id"] == rows[2]["speaker_id"]
    assert rows[0]["speaker_id"] != rows[1]["speaker_id"]
    assert rows[3]["speaker_id"] == "narrator"
    assert all("重叠对白，请核对" in row["flags"] for row in rows[:2])


@pytest.mark.parametrize("start,end", [(float("nan"), 1), (0, float("inf")), (-1, 1), (3, 2)])
def test_diarization_rejects_invalid_timings(start, end):
    with pytest.raises(providers.ProviderError):
        providers._parse_diarized({"segments": [
            {"start": start, "end": end, "text": "Hello", "speaker": "A"},
        ]}, 4000)


def test_whisperx_splits_word_groups_without_inventing_speakers():
    result = providers._whisperx_rows({"segments": [{"text": "Hello there. Hi. Hmm.", "words": [
        {"start": 0, "end": .4, "word": "Hello", "speaker": "A"},
        {"start": .4, "end": .8, "word": "there.", "speaker": "A"},
        {"start": .8, "end": 1.2, "word": "Hi.", "speaker": "B"},
        {"start": 1.2, "end": 1.6, "word": "Hmm."},
    ]}]})
    assert result == [
        {"start": 0.0, "end": .8, "text": "Hello there.", "speaker": "A"},
        {"start": .8, "end": 1.2, "text": "Hi.", "speaker": "B"},
        {"start": 1.2, "end": 1.6, "text": "Hmm.", "speaker": None},
    ]


def test_whisperx_unaligned_mixed_utterance_falls_back_without_dropping_text():
    source = {"start": 0, "end": 2, "text": "He said 2014.", "speaker": "A", "words": [
        {"start": 0, "end": 1, "word": "He said", "speaker": "A"},
        {"word": "2014.", "speaker": "B"},
    ]}
    result = providers._whisperx_rows({"segments": [source]})
    assert result[0]["text"] == source["text"]
    assert result[0]["speaker"] is None
    assert source["speaker"] == "A"


def test_local_asr_passes_normalized_numpy_audio_without_pyav(monkeypatch, tmp_path):
    """faster-whisper 1.2.1 path decoding uses a keyword removed by PyAV 19."""
    import numpy as np

    def extract(_source, target):
        with wave.open(str(target), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0\x40" * 16000)

    class FakeModel:
        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, audio, **kwargs):
            assert isinstance(audio, np.ndarray)
            assert audio.dtype == np.float32 and audio.shape == (16000,)
            assert np.all(audio == .5)
            assert kwargs["language"] == "en"
            assert kwargs["word_timestamps"] is True
            row = types.SimpleNamespace(text="Hello", start=0, end=1,
                                        avg_logprob=0, no_speech_prob=0)
            return iter([row]), types.SimpleNamespace(duration=1)

    monkeypatch.setattr(providers, "_has_module", lambda _: True)
    monkeypatch.setattr(providers, "_WHISPER_MODELS", {})
    monkeypatch.setattr(providers.media, "extract_audio", extract)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    source = tmp_path / "source.mp4"
    source.write_bytes(b"fixture")
    result = providers.transcribe(source, tmp_path,
                                  {"asr_provider": "local"}, lambda *_: None)
    assert result["segments"][0]["text"] == "Hello"
    assert result["segments"][0]["speaker_id"] == "narrator"


def local_item(text, words, start=None, end=None):
    return types.SimpleNamespace(
        text=text, start=words[0][0] if start is None else start,
        end=words[-1][1] if end is None else end,
        words=[types.SimpleNamespace(start=a, end=b, word=token) for a, b, token in words],
        avg_logprob=0, no_speech_prob=0,
    )


def test_local_asr_splits_sentences_at_word_boundaries_and_silent_gaps():
    item = local_item("Hello there. Listen to this scene now", [
        (0.2, 0.5, " Hello"), (.5, .9, " there."),
        (1.1, 1.4, " Listen"), (1.4, 1.6, " to"), (1.6, 1.8, " this"),
        (1.8, 2.2, " scene"), (3.2, 3.6, " now"),
    ])
    rows = list(providers._local_utterances(providers._local_spans([item])))
    assert [(s["text"], s["start_ms"], s["end_ms"]) for s in rows] == [
        ("Hello there.", 200, 900), ("Listen to this scene", 1100, 2200), ("now", 3200, 3600),
    ]
    assert all(any("非强制对齐" in f for f in row["flags"]) for row in rows)


def test_local_asr_groups_continuation_across_decoder_segment_boundary():
    first = local_item("Hello. Listen", [(0, .5, " Hello."), (2, 2.5, " Listen")])
    second = local_item("to this scene.", [(2.6, 2.8, " to"), (2.8, 3, " this"), (3, 3.5, " scene.")])
    rows = list(providers._local_utterances(providers._local_spans([first, second])))
    assert [(s["text"], s["start_ms"], s["end_ms"]) for s in rows] == [
        ("Hello.", 0, 500), ("Listen to this scene.", 2000, 3500),
    ]


def test_local_asr_keeps_abbreviation_and_attached_contraction_in_sentence():
    item = local_item("Dr. Green can't come. Why?", [
        (0, .2, " Dr."), (.2, .5, " Green"), (.5, .7, " can"), (.7, .8, "'t"),
        (.8, 1, " come."), (1.2, 1.5, " Why?"),
    ])
    assert [row["text"] for row in providers._local_utterances(providers._local_spans([item]))] == [
        "Dr. Green can't come.", "Why?",
    ]


@pytest.mark.parametrize("words", [
    [(0, .4, "Hello")],  # A partial words list must not delete the rest.
    [(0, .4, "Hello"), (None, 1, "again.")],
    [(0, .4, "Hello"), (float("nan"), 1, "again.")],
    [(0, .4, "Hello"), (.8, .7, "again.")],
    [(0, .4, "Hello"), (.5, 20, "again.")],
])
def test_local_asr_invalid_word_metadata_falls_back_without_losing_text(words):
    item = local_item("Hello again.", words, start=0, end=1)
    rows = list(providers._local_utterances(providers._local_spans([item])))
    assert len(rows) == 1
    assert (rows[0]["text"], rows[0]["start_ms"], rows[0]["end_ms"]) == ("Hello again.", 0, 1000)
    assert not any("非强制对齐" in f for f in rows[0]["flags"])


@pytest.mark.parametrize("channels,width,rate", [(2, 2, 16000), (1, 1, 16000), (1, 2, 24000)])
def test_local_asr_rejects_unexpected_wave_format(tmp_path, channels, width, rate):
    target = tmp_path / "bad.wav"
    with wave.open(str(target), "wb") as wav:
        wav.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0" * channels * width * rate)
    with pytest.raises(providers.ProviderError, match="16 kHz"):
        next(providers._local_wave_chunks(target))


def test_local_asr_stitches_overlapping_windows_without_duplicate_words(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "_LOCAL_CORE_SECONDS", 2)
    monkeypatch.setattr(providers, "_LOCAL_OVERLAP_SECONDS", 1)
    monkeypatch.setattr(providers, "_has_module", lambda _: True)
    monkeypatch.setattr(providers, "_WHISPER_MODELS", {})

    def extract(_source, target):
        with wave.open(str(target), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * 64000)

    calls = []

    class FakeModel:
        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, audio, **_kwargs):
            calls.append(len(audio))
            offset = len(calls) - 1
            words = [(1.7 - offset, 2.01 - offset, " Hello"),
                     (2.04 - offset, 2.4 - offset, " there.")]
            return iter([local_item("Hello there.", words)]), None

    monkeypatch.setattr(providers.media, "extract_audio", extract)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    completions = []
    source = tmp_path / "source.mp4"
    source.write_bytes(b"fixture")
    result = providers.transcribe(source, tmp_path,
                                  {"asr_provider": "local"}, lambda done, _: completions.append(done))
    assert calls == [48000, 48000]
    assert [(s["start_ms"], s["end_ms"], s["text"]) for s in result["segments"]] == [
        (1700, 2400, "Hello there."),
    ]
    assert completions == sorted(completions)
    assert (providers._asr_resume_dir(tmp_path) / "chunk-0001.json").is_file()
    providers.clear_local_asr_checkpoints(tmp_path)
    assert not list((tmp_path / "work").iterdir())


@pytest.mark.parametrize("change", ["none", "source", "model", "corrupt_chunk"])
def test_local_asr_resumes_complete_windows_and_validates_checkpoints(monkeypatch, tmp_path, change):
    monkeypatch.setattr(providers, "_LOCAL_CORE_SECONDS", 2)
    monkeypatch.setattr(providers, "_LOCAL_OVERLAP_SECONDS", 1)
    monkeypatch.setattr(providers, "_has_module", lambda _: True)
    monkeypatch.setattr(providers, "_WHISPER_MODELS", {})
    calls, extracts = [], []
    fail_second = True
    source = tmp_path / "source.mp4"
    source.write_bytes(b"fixture")

    def extract(_source, target):
        extracts.append(target)
        with wave.open(str(target), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * 16000 + b"\0\x40" * 48000)

    class FakeModel:
        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, audio, **_kwargs):
            nonlocal fail_second
            marker = float(audio[0])
            calls.append(marker)
            if marker and fail_second:
                fail_second = False
                raise RuntimeError("interrupted during the second chunk")
            start, end, text = (1.4, 1.8, "Second.") if marker else (.4, .8, "First.")
            return iter([types.SimpleNamespace(text=text, start=start, end=end)]), None

    monkeypatch.setattr(providers.media, "extract_audio", extract)
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    settings = {"asr_provider": "local"}
    with pytest.raises(providers.ProviderError, match="本地识别失败"):
        providers.transcribe(source, tmp_path, settings, lambda *_: None)
    cached_file = providers._asr_resume_dir(tmp_path) / "chunk-0000.json"
    assert cached_file.is_file()
    assert not cached_file.with_name("chunk-0001.json").exists()

    if change == "source":
        source.write_bytes(b"changed fixture")
    elif change == "model":
        settings["whisper_model"] = "tiny.en"
    elif change == "corrupt_chunk":
        cached_file.write_text('{"key":', encoding="utf-8")

    providers._WHISPER_MODELS.clear()  # Simulate a fresh backend process.
    result = providers.transcribe(source, tmp_path, settings, lambda *_: None)
    assert [(s["start_ms"], s["text"]) for s in result["segments"]] == [(400, "First."), (2400, "Second.")]
    assert calls == ([0, .5, .5] if change == "none" else [0, .5, 0, .5])
    assert len(extracts) == (2 if change in {"source", "model"} else 1)

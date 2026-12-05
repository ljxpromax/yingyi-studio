# 影译 Studio — implementation contract

Local Windows application, FastAPI backend, vanilla JS frontend.
Only listen on 127.0.0.1. No frontend build step, no CDN dependencies.

## Project JSON

`id`, `name`, `source_name`, `created_at`, `updated_at`, `revision` (integer),
`target_language` ("zh-CN"), `video_url`,
`media`: {duration_ms, width, height, fps, has_audio},
`segments`: [{id, start_ms, end_ms, speaker_id, text, translation, status, flags, audio_url, generated_duration_ms}],
`speakers`: [{id, name, color, voice_provider, voice_id, authorization}],
`outputs`: [{name, url, kind, size}],
`job`: {status: "idle"|"running"|"completed"|"failed", action, progress:0..100, message, error}.
Segment status: draft | review | ready. Flags are user-facing Chinese strings.
Voice provider: system | openai | custom | cosyvoice. For cloned voices authorization:
{confirmed:bool, holder:string, scope:string, expires_at:"YYYY-MM-DD", consent_id:string}.
Always include narrator speaker `{id:"narrator",name:"旁白",color:"#94a3b8",voice_provider:"system",voice_id:"Microsoft Huihui Desktop",authorization:null}`.

## HTTP endpoints

- GET /api/health -> {ok, ffmpeg, ffprobe, system_voices:[{id,name,language}], local_asr, local_translation}
- GET /api/settings -> {base_url, translation_model, transcription_model, tts_model, asr_provider, translation_provider, whisper_model, has_api_key, cosyvoice_url, cosyvoice_sample_rate}. Defaults OpenAI /v1, gpt-4o-mini, gpt-4o-transcribe-diarize, gpt-4o-mini-tts, local, local, base.en, http://127.0.0.1:50000, 24000. Optional asr_provider whisperx requires its separate dependencies and HF_TOKEN.
- PUT /api/settings accepts above plus optional api_key. Key held in process memory only; never returned.
- GET /api/projects -> array of full public projects in descending updated order. Add `?summary=true` for compact entries with identity, timestamps, revision, language, duration, cue count, and job status.
- POST /api/projects multipart file, target_language, optional name, rights_confirmed="true" -> Project
- POST /api/projects/demo -> Project (real locally generated sample, clearly marked demo)
- GET /api/projects/{id} -> Project. Add `?summary=true` for the same compact entry used in the project list.
- GET /api/projects/{id}/job -> {status,action,progress,message,error,stage?}
- PUT /api/projects/{id} JSON {revision, name?,target_language?,segments?,speakers?} -> Project (409 if stale or job running)
- PATCH /api/projects/{id}/segments JSON {revision,segments} -> {revision,updated_at,segments}. Updates only the supplied existing cues and returns their saved state. Uses the same revision and job checks as PUT.
- POST /api/projects/{id}/transcribe JSON {provider?} -> Project (starts job)
- POST /api/projects/{id}/translate -> Project (starts job)
- POST /api/projects/{id}/synthesize JSON {segment_ids?:[]} -> Project (starts job, all if omitted)
- POST /api/projects/{id}/export JSON {format:"wav"|"m4a"|"mp3"|"mp4",stems:bool} -> Project (starts job; also JSON/SRT/VTT/report and ZIP)
- POST /api/projects/{id}/subtitles multipart file, mode:"source"|"target" -> Project. Source replaces segments, target requires matching source count and timings.
- POST /api/projects/{id}/timeline multipart file -> Project; imports segment JSON from WhisperX / SoniTranslate or our exported timeline; replaces segments, assigns safe system voices, ignores foreign authorization/audio paths.
- POST /api/projects/{id}/voices/clone multipart speaker_id,name,holder,scope,expires_at,confirmed="true",consent_recording,audio_sample,provider=cloud|cosyvoice -> Project (starts job). Local references and consent remain private; registry is never sent to client.
- GET /api/projects/{id}/files/{filename} -> validated project file, supports Range

All errors are JSON {detail:string}. While a job runs, poll its status endpoint every 1–2s. Reload the project after the job finishes to get the final content. The job start, workflow checkpoints, and terminal result are persisted in the project.
Changing translations, times or voice binding invalidates affected audio and outputs on backend.
Uploading source/references to cloud happens only when user explicitly selects cloud actions in UI; explain data transfer and paid API in settings.

## Backend modules owned by agents

Root owns app/main.py, app/store.py, app/models.py, tests, scripts, README, requirements.
Frontend agent owns app/static/index.html, styles.css, app.js only.
Media agent owns app/media.py and app/speech.ps1 only.
Provider agent owns app/providers.py only.

Media module interface:
- probe(path:Path)->dict (media shape)
- system_voices()->list[dict] (id,name,language)
- synthesize_system(text:str, voice_id:str, output:Path, rate:int=0)->None
- extract_audio(source:Path, output:Path)->None (16k mono wav)
- render_segment(raw:Path, output:Path, window_ms:int)->dict {duration_ms,flags} (48k pcm24; no truncation; speed at most 1.25)
- render_exports(project:dict, folder:Path, format:str, stems:bool=True)->list[dict] (files relative names/name/kind/size, root adds URLs). New clips use segment.clip_file = clips/{generation}/{segment_id}.wav; old projects default to clips/{segment_id}.wav. The browser cannot manufacture or edit clip_file. Generated actual duration stored in segment. Source path folder/source{suffix} from project["source_file"].
- ensure_preview(source:Path, folder:Path)->str; safe browser preview file name, preserves original video timing.
- create_demo(folder:Path)->dict {source_file,media,segments,speakers} (20–30 second generated visual slate and English system voice, Chinese translations pre-authored and explicitly demo, no fictional AI results).

Providers module interface:
- capabilities()->dict {local_asr:bool,local_translation:bool}
- transcribe(source:Path,folder:Path,settings:dict,progress:Callable[[int,str],None])->dict {segments,speakers}; source original video; local faster-whisper fallback narrator with flags, cloud diarized with stable IDs per full recording, no fabricated cross-chunk speaker continuity.
- translate(segments:list[dict],target_language:str,settings:dict,progress:Callable)->dict[str,str] mapping segment id to translation, all IDs strictly checked
- synthesize_cloud(text:str,speaker:dict,output:Path,settings:dict)->None
- clone_voice(name:str,consent_recording:Path,audio_sample:Path,settings:dict)->dict {voice_id,consent_id}; actual consent+sample APIs, validate samples <=30s and 10MiB; only called after root authorization checks.
- ProviderError exception with safe user-facing messages.

Cloud credentials passed inside settings["api_key"], do not log or expose.
HTTP requests with explicit timeout, safe errors; no request URLs containing credentials.

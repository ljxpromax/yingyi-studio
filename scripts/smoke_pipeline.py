"""Run a real offline ASR → MT → Windows TTS → review → delivery smoke test."""
import json
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8767"
client = httpx.Client(base_url=BASE, timeout=60, trust_env=False)


def post(path, body=None):
    response = client.post(path, json=body)
    response.raise_for_status()
    return response.json()


def wait(project):
    started = time.monotonic()
    while project["job"]["status"] == "running":
        if time.monotonic() - started > 900:
            raise TimeoutError("pipeline stage exceeded 15 minutes")
        time.sleep(1)
        project = client.get(f"/api/projects/{project['id']}").json()
    if project["job"]["status"] != "completed":
        raise RuntimeError(project["job"].get("error"))
    print(project["job"]["action"], "completed", flush=True)
    return project


project = wait(post("/api/projects/demo"))
base = f"/api/projects/{project['id']}"
settings = client.get("/api/settings").json()
settings.update(asr_provider="local", translation_provider="local", whisper_model="base.en")
client.put("/api/settings", json=settings).raise_for_status()
project = wait(post(base + "/transcribe", {"provider": "local"}))
assert project["segments"] and all(s["text"].strip() for s in project["segments"])
project = wait(post(base + "/translate"))
assert all(s["translation"].strip() for s in project["segments"])
project = wait(post(base + "/synthesize", {}))
oversize = [s for s in project["segments"] if s["generated_duration_ms"] > s["end_ms"] - s["start_ms"]]
if oversize:
    print("Time window review required:", json.dumps(oversize, ensure_ascii=False), flush=True)
    raise RuntimeError("Translation exceeds original window; human edit needed, no silent truncation")
for segment in project["segments"]:
    segment["status"] = "ready"
response = client.put(base, json={"revision": project["revision"], "segments": project["segments"]})
response.raise_for_status()
for format in ("wav", "m4a", "mp3", "mp4"):
    project = wait(post(base + "/export", {"format": format, "stems": True}))
    for output in project["outputs"]:
        result = client.get(output["url"])
        result.raise_for_status()
        assert len(result.content) == output["size"]
    print("download verified", format, flush=True)
report = {"project_id": project["id"], "segment_count": len(project["segments"]),
          "duration_ms": project["media"]["duration_ms"], "segments": project["segments"],
          "outputs": project["outputs"], "pipeline": "real local ASR + Argos + Windows SAPI + FFmpeg"}
target = Path(__file__).resolve().parents[1] / "artifacts" / "smoke-report.json"
target.parent.mkdir(exist_ok=True)
target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("PASS", target, flush=True)

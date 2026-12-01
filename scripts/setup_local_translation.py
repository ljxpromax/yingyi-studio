"""Install the official Argos en->zh model into this application's data folder.

Run using .venv/Scripts/python.exe. --install-deps installs the small runtime
requirements first. This script downloads models only, never user documents.
Model license and metadata files are preserved inside the installed package.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "data" / "argos-models"
CACHE_DIR = ROOT / "data" / "argos-cache"
INDEX_URL = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"


def download(url: str, destination: Path) -> str:
    import httpx
    if urlsplit(url).scheme != "https":
        raise RuntimeError("Only HTTPS model download URLs are allowed.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    digest = hashlib.sha256()
    last_notice = time.monotonic()
    received = 0
    try:
        with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, read=180),
                          headers={"Accept-Encoding": "identity"}) as client:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                if response.url.scheme != "https":
                    raise RuntimeError("A model download redirected to an insecure URL.")
                expected = int(response.headers.get("content-length", "0"))
                with temporary.open("wb") as handle:
                    for chunk in response.iter_bytes(1024 * 1024):
                        handle.write(chunk)
                        digest.update(chunk)
                        received += len(chunk)
                        if time.monotonic() - last_notice >= 3:
                            print(f"Downloaded {received / 1048576:.1f} MiB"
                                  + (f" / {expected / 1048576:.1f} MiB" if expected else ""),
                                  flush=True)
                            last_notice = time.monotonic()
        if received == 0 or (expected and received != expected):
            raise RuntimeError("Model download was empty or incomplete.")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return digest.hexdigest()


def validate_archive(path: Path) -> None:
    root = MODEL_DIR.resolve()
    with zipfile.ZipFile(path) as archive:
        for item in archive.infolist():
            target = (root / item.filename).resolve()
            if not target.is_relative_to(root) or item.filename.startswith(("/", "\\")):
                raise RuntimeError("The downloaded model has an invalid archive path.")
            if ((item.external_attr >> 16) & 0o170000) == 0o120000:
                raise RuntimeError("Symbolic links are not supported in model archives.")
        if not any(item.endswith("/metadata.json") for item in archive.namelist()):
            raise RuntimeError("The downloaded archive is not an Argos model package.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-deps", action="store_true")
    args = parser.parse_args()
    if args.install_deps:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--only-binary=:all:",
             "-r", str(ROOT / "requirements-local-translation.txt")],
            check=True,
        )
    os.environ["ARGOS_PACKAGES_DIR"] = str(MODEL_DIR)
    os.environ["ARGOS_DEVICE_TYPE"] = "cpu"
    os.environ["ARGOS_COMPUTE_TYPE"] = "int8"
    os.environ["ARGOS_CHUNK_TYPE"] = "MINISBD"
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    from argostranslate import package
    installed = [
        item for item in package.get_installed_packages()
        if item.from_code == "en" and item.to_code == "zh"
    ]
    if not installed:
        print("Fetching official Argos package index...", flush=True)
        index_file = CACHE_DIR / "index.json"
        download(INDEX_URL, index_file)
        index = json.loads(index_file.read_text(encoding="utf-8"))
        candidates = [
            item for item in index
            if item.get("from_code") == "en" and item.get("to_code") == "zh"
            and item.get("type", "translate") == "translate"
        ]
        if not candidates:
            raise RuntimeError("The official index contains no English-to-Chinese package.")
        from packaging.version import Version
        selected = max(candidates, key=lambda row: Version(str(row.get("package_version", "0"))))
        links = selected.get("links") or []
        url = next((link for link in links if urlsplit(link).scheme == "https"), None)
        if not url:
            raise RuntimeError("The official package has no HTTPS download link.")
        print(f"Downloading Argos en->zh {selected['package_version']} from {urlsplit(url).hostname}...",
              flush=True)
        archive = CACHE_DIR / "translate-en_zh.argosmodel"
        digest = download(url, archive)
        validate_archive(archive)
        package.install_from_path(archive)
        (CACHE_DIR / "installation.json").write_text(json.dumps({
            "index_url": INDEX_URL, "package_url": url, "sha256": digest,
            "metadata": selected, "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Translation package installed; original license files preserved.", flush=True)
    else:
        print("English-to-Chinese package already installed.", flush=True)
    # MiniSBD is a small, offline sentence splitter; fetch it explicitly during setup.
    from minisbd import models
    sbd_file = CACHE_DIR / "minisbd" / "en.onnx"
    if not sbd_file.is_file():
        print("Downloading the official MiniSBD English sentence model...", flush=True)
        download(models.REPO_URL + models.MODELS["en"], sbd_file)
    sys.path.insert(0, str(ROOT))
    from app.providers import translate
    samples = [
        {"id": "setup_1", "text": "Hello, welcome to our film dubbing studio.",
         "start_ms": 0, "end_ms": 4000, "speaker_id": "narrator"},
        {"id": "setup_2", "text": "Do not open the door. We must leave now.",
         "start_ms": 4000, "end_ms": 8000, "speaker_id": "narrator"},
    ]
    result = translate(samples, "zh-CN", {"translation_provider": "local"},
                       lambda _percent, message: print(message, flush=True))
    for item in samples:
        print(f"{item['text']} -> {result[item['id']]}", flush=True)
    if set(result) != {item["id"] for item in samples} or not all(result.values()):
        raise RuntimeError("The local translation smoke test did not return complete text.")
    print(f"SUCCESS: local translation ready. Models: {MODEL_DIR}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Setup failed: {error}", file=sys.stderr, flush=True)
        raise SystemExit(1)

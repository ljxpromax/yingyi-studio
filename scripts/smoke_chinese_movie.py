"""Real offline upload -> one-click Chinese MP4 check, isolated from user projects."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import media


def main():
    source = Path(sys.argv[1]).resolve()
    run = ROOT / 'artifacts' / ('chinese-movie-' + time.strftime('%Y%m%d-%H%M%S'))
    run.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = dict(os.environ, YINGYI_DESKTOP_TOKEN=token, YINGYI_DATA_DIR=str(run / 'data'), PYTHONUTF8='1')
    child = subprocess.Popen(
        [sys.executable, '-X', 'utf8', '-m', 'app.desktop_service', '--port', str(port),
         '--parent-pid', str(os.getpid()), '--log-file', str(run / 'backend.log')],
        cwd=ROOT, env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    client = httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=60,
                         headers={'X-Yingyi-Desktop-Token': token})
    report = {'ok': False, 'input': str(source), 'data_dir': str(run / 'data')}
    try:
        for _ in range(120):
            if child.poll() is not None:
                raise RuntimeError('Owned test service exited before startup')
            try:
                response = client.get('/api/desktop/status')
                response.raise_for_status()
                break
            except httpx.TransportError:
                time.sleep(0.5)
        else:
            raise TimeoutError('Service startup timed out')
        with source.open('rb') as video:
            response = client.post('/api/projects', files={'file': ('英文影片.mp4', video, 'video/mp4')},
                                   data={'rights_confirmed': 'true', 'name': '一键中文版 · 实际离线流程'})
        response.raise_for_status()
        project = response.json()
        assert not project['segments']  # Upload supplied no transcript or translation.
        base = f"/api/projects/{project['id']}"
        response = client.post(base + '/chinese-movie')
        response.raise_for_status()
        project = response.json()
        deadline = time.monotonic() + 900
        previous = ''
        while project['job']['status'] == 'running':
            message = project['job'].get('message', '')
            if message != previous:
                print(message, flush=True)
                previous = message
            if time.monotonic() >= deadline:
                raise TimeoutError('One-click Chinese movie exceeded 15 minutes')
            time.sleep(1)
            response = client.get(base)
            response.raise_for_status()
            project = response.json()
        if project['job']['status'] != 'completed':
            raise RuntimeError(project['job'].get('error'))
        assert project['target_language'] == 'zh-CN'
        assert all(s['translation'].strip() and s['status'] != 'ready' for s in project['segments'])
        assert all(s['voice_provider'] == 'system' for s in project['speakers'])
        output = next(o for o in project['outputs'] if o['kind'] == 'video')
        response = client.get(output['url'])
        response.raise_for_status()
        assert len(response.content) == output['size']
        movie = run / '中文版电影.mp4'
        movie.write_bytes(response.content)
        details = media._probe_details(movie)
        assert any(s['codec_type'] == 'video' for s in details['streams'])
        assert any(s['codec_type'] == 'audio' for s in details['streams'])
        assert any(s['codec_type'] == 'subtitle' and s['codec_name'] == 'mov_text' for s in details['streams'])
        assert abs(media.probe(movie)['duration_ms'] - media.probe(source)['duration_ms']) <= 40
        report.update(ok=True, project_id=project['id'], output=str(movie),
                      duration_ms=media.probe(movie)['duration_ms'], segments=project['segments'],
                      streams=[{'type': s['codec_type'], 'codec': s['codec_name'], 'tags': s.get('tags', {})}
                               for s in details['streams']],
                      pipeline='upload -> local ASR -> Argos EN-ZH -> Windows Chinese TTS -> MP4')
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        try:
            response = client.post('/api/desktop/shutdown')
            response.raise_for_status()
            child.wait(timeout=20)
            report['owned_service_stopped'] = child.returncode == 0
        finally:
            client.close()
            (run / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
            print('REPORT', run / 'report.json', flush=True)


if __name__ == '__main__':
    main()

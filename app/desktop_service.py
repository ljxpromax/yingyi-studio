"""Private desktop-owned uvicorn process; never stops an unrelated server."""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import hmac
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

log = logging.getLogger("yingyi.desktop")


def has_running_jobs() -> bool:
    from . import store

    return any(project.get("job", {}).get("status") == "running" for project in store.listing())


def attach_lifecycle(
    app: FastAPI,
    server,
    token: str,
    *,
    busy_checker: Callable[[], bool] = has_running_jobs,
) -> None:
    """Attach token-protected controls before starting this app's server.

    The desktop token travels in a header only. Serializing writes closes the
    gap between checking for jobs and accepting shutdown: a later job request
    cannot be accepted after shutdown has already been acknowledged.
    """
    if not token or not token.strip():
        raise ValueError("YINGYI_DESKTOP_TOKEN must not be empty")
    if getattr(app.state, "desktop_lifecycle_attached", False):
        raise ValueError("Desktop lifecycle has already been attached")
    expected = token.encode("utf-8")
    app.state.desktop_lifecycle_attached = True
    app.state.desktop_shutdown_requested = False
    write_lock = asyncio.Lock()

    def authorize(request: Request) -> None:
        supplied = request.headers.get("X-Yingyi-Desktop-Token", "").encode("utf-8")
        if not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(403, "桌面服务凭据无效")

    @app.middleware("http")
    async def stop_new_work(request: Request, call_next):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return await call_next(request)
        async with write_lock:
            if app.state.desktop_shutdown_requested:
                return JSONResponse({"detail": "软件正在退出，请稍后重新启动"}, status_code=503)
            return await call_next(request)

    @app.get("/api/desktop/status", include_in_schema=False)
    def status(request: Request):
        authorize(request)
        return {"owned": True, "busy": bool(busy_checker()), "pid": os.getpid()}

    async def exit_after_response() -> None:
        # Starlette invokes this after the response body is sent. A short delay
        # lets the desktop's HTTP client receive the acknowledgement as well.
        await asyncio.sleep(0.05)
        server.should_exit = True

    @app.post("/api/desktop/shutdown", include_in_schema=False)
    def shutdown(request: Request):
        authorize(request)
        if busy_checker():
            raise HTTPException(409, "仍有项目正在处理，请等待完成后退出")
        app.state.desktop_shutdown_requested = True
        return JSONResponse({"ok": True, "shutting_down": True},
                            background=BackgroundTask(exit_after_response))


def _watch_parent_windows(parent_pid: int, server, stop: threading.Event) -> None:
    """Wait on a process handle, preserving 64-bit HANDLE values on Windows."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x00100000, False, parent_pid)  # SYNCHRONIZE only
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER: parent no longer exists
            log.info("Desktop parent already exited; stopping owned service")
            server.should_exit = True
        else:
            log.error("Cannot monitor desktop parent (Windows error %s)", error)
            # Fail closed at startup; this service must remain owned by its shell.
            server.should_exit = True
        return
    try:
        while not stop.is_set():
            result = kernel32.WaitForSingleObject(handle, 500)
            if result == 0:  # WAIT_OBJECT_0
                log.info("Desktop parent exited; draining owned service")
                server.should_exit = True
                return
            if result != 258:  # WAIT_TIMEOUT
                log.error("Parent process wait failed (result %s)", result)
                server.should_exit = True
                return
    finally:
        kernel32.CloseHandle(handle)


def watch_parent(parent_pid: int, server, stop: threading.Event) -> None:
    if os.name == "nt":
        _watch_parent_windows(parent_pid, server, stop)
        return
    # Portability for development; signal 0 checks existence and sends no signal.
    while not stop.wait(0.5):
        try:
            os.kill(parent_pid, 0)
        except ProcessLookupError:
            server.should_exit = True
            return
        except PermissionError:
            log.error("Cannot monitor desktop parent permissions")
            server.should_exit = True
            return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="影译 Studio 桌面专用后台服务")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--parent-pid", required=True, type=int)
    parser.add_argument("--log-file", required=True, type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or args.parent_pid <= 0:
        parser.error("port must be 1–65535 and parent-pid must be positive")
    if not args.log_file.is_absolute():
        parser.error("log-file must be an absolute path")
    args.log_file.parent.mkdir(parents=True, exist_ok=True)
    previous_stdout, previous_stderr = sys.stdout, sys.stderr
    with args.log_file.open("a", encoding="utf-8", errors="backslashreplace", buffering=1) as stream:
        sys.stdout = sys.stderr = stream
        logging.basicConfig(level=logging.INFO, stream=stream, force=True,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        stop = threading.Event()
        watcher = None
        app_module = None
        try:
            token = os.environ.get("YINGYI_DESKTOP_TOKEN", "")
            if not token or not token.strip():
                raise ValueError("Missing YINGYI_DESKTOP_TOKEN; refusing unowned desktop service")
            import uvicorn
            from . import main as app_module

            server = uvicorn.Server(uvicorn.Config(
                app_module.app, host="127.0.0.1", port=args.port,
                log_config=None, access_log=False, use_colors=False,
            ))
            attach_lifecycle(app_module.app, server, token)
            watcher = threading.Thread(target=watch_parent, args=(args.parent_pid, server, stop),
                                       daemon=True, name="yingyi-desktop-parent")
            watcher.start()
            log.info("Starting owned desktop service on 127.0.0.1:%s", args.port)
            server.run()
            return 0
        except Exception:
            log.exception("Desktop service failed")
            return 1
        finally:
            stop.set()
            if watcher:
                watcher.join(timeout=2)
            if app_module is not None:
                # The media jobs run outside uvicorn's request tasks. Preserve
                # their work even if the parent window unexpectedly disappears.
                log.info("Waiting for existing media work to finish")
                app_module.POOL.shutdown(wait=True, cancel_futures=False)
            log.info("Owned desktop service exited")
            for handler in logging.getLogger().handlers:
                handler.flush()
            sys.stdout, sys.stderr = previous_stdout, previous_stderr


if __name__ == "__main__":
    raise SystemExit(main())

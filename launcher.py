"""Packaged entry point for the Windows build (板砖漫剧工坊.exe).

The shipped executable is built without a console window, so this module is
responsible for everything a double-click needs:

* reuse an instance that is already serving the same app,
* otherwise start the local server on a free port,
* let :mod:`server` open the dedicated Edge/Chrome app window (and stop the
  server again when that window closes),
* report fatal startup problems with a native message box and in
  ``%LOCALAPPDATA%\\PromptDarkroom\\launcher.log``.

Running ``python launcher.py`` from a source checkout behaves the same way.
"""

from __future__ import annotations

import ctypes
import os
import socket
import sys
import time
import traceback
import webbrowser
from pathlib import Path

APP_TITLE = "板砖漫剧工坊 · Banzhuan Drama Studio"
DEFAULT_PORT = 8765
PORT_SPAN = 20
INSTANCE_MUTEX = "Local\\PromptDarkroom-Launcher"
ERROR_ALREADY_EXISTS = 183
INSTANCE_WAIT_SECONDS = 40


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _log_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "PromptDarkroom"
    try:
        base.mkdir(parents=True, exist_ok=True)
    except OSError:
        base = _app_dir()
    return base


def _log(message: str) -> None:
    try:
        with (_log_dir() / "launcher.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
    except OSError:
        pass


def _message(text: str, error: bool = True) -> None:
    _log(("ERROR: " if error else "INFO: ") + text.replace("\n", " | "))
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, 0x10 if error else 0x40)
            return
        except Exception:
            pass
    stream = sys.stderr or sys.stdout
    if stream is not None:
        try:
            print(text, file=stream)
        except Exception:
            pass


# ----------------------------------------------------------------------
# ports
# ----------------------------------------------------------------------
def _listening(port: int) -> bool:
    """True when something already accepts TCP connections on this port.

    Windows SO_REUSEADDR lets two sockets bind the same port, so binding is
    not a reliable occupancy test — connecting is.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _health_ok(port: int) -> bool:
    """Raw HTTP check (no proxy handling, no extra libraries)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.8) as sock:
            sock.sendall(
                b"GET /api/health HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Connection: close\r\n\r\n"
            )
            sock.settimeout(1.5)
            body = b""
            while len(body) < 4096:
                chunk = sock.recv(1024)
                if not chunk:
                    break
                body += chunk
    except OSError:
        return False
    text = body.decode("utf-8", "replace")
    return '"ok": true' in text and "板砖漫剧工坊 · Banzhuan Drama Studio" in text


def _choose_port(preferred: int) -> int:
    for port in range(preferred, preferred + PORT_SPAN):
        if not _listening(port):
            return port
    raise RuntimeError(f"没有可用的本地端口（{preferred}–{preferred + PORT_SPAN - 1}）")


def _find_instance(preferred: int) -> int | None:
    for port in range(preferred, preferred + PORT_SPAN):
        if _listening(port) and _health_ok(port):
            return port
    return None


def _wait_for_instance(preferred: int, timeout: float = INSTANCE_WAIT_SECONDS) -> int | None:
    """Wait for an instance that is still starting up (first run can be slow)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        port = _find_instance(preferred)
        if port is not None:
            return port
        time.sleep(0.5)
    return None


def _lock_instance() -> tuple[bool, int | None]:
    """Named-mutex single-instance guard (per Windows session).

    Returns ``(is_first, handle)``.  The handle stays referenced for the life
    of the process, so the mutex is released when the app exits.
    """
    if os.name != "nt":
        return True, None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetLastError(0)
        handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX)
        if not handle:
            return True, None
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False, None
        return True, handle
    except Exception as exc:
        _log(f"instance mutex failed: {exc}")
        return True, None


def _app_windows() -> list[int]:
    """Handles of visible 工坊 app windows (same idea as server.py)."""
    if os.name != "nt":
        return []
    found: list[int] = []
    try:
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def callback(hwnd, _lparam):
            try:
                length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buffer = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(hwnd, buffer, length + 1)
                title = buffer.value.strip()
                if title.startswith("板砖漫剧工坊 ·") or title == APP_TITLE:
                    found.append(int(hwnd))
            except Exception:
                pass
            return True

        ctypes.windll.user32.EnumWindows(enum_proc(callback), 0)
    except Exception:
        pass
    return found


def _reuse_instance(port: int, no_browser: bool) -> int:
    """Point the user at the instance that is already running."""
    url = f"http://127.0.0.1:{port}/"
    if no_browser:
        return 0
    if _app_windows():
        _log(f"app window already open for port {port}")
        return 0
    if not _open_app_window(url):
        try:
            webbrowser.open(url, new=2)
        except Exception:
            pass
    return 0


# ----------------------------------------------------------------------
# app window
# ----------------------------------------------------------------------
def _browser_candidates() -> list[Path]:
    program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    program_files_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    local_app_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    return [
        program_files_x86 / "Microsoft/Edge/Application/msedge.exe",
        program_files / "Microsoft/Edge/Application/msedge.exe",
        program_files / "Google/Chrome/Application/chrome.exe",
        program_files_x86 / "Google/Chrome/Application/chrome.exe",
        local_app_data / "Google/Chrome/Application/chrome.exe",
    ]


def _open_app_window(url: str) -> bool:
    """Open the dedicated frameless app window, mirroring server.py."""
    if os.name != "nt":
        return False
    profile = _log_dir() / "window-profile"
    try:
        profile.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _log(f"window profile dir failed: {exc}")
        return False
    import subprocess

    for browser in _browser_candidates():
        if not browser.is_file():
            continue
        try:
            subprocess.Popen(
                [
                    str(browser),
                    f"--app={url}",
                    f"--user-data-dir={profile}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--new-window",
                    "--window-position=80,80",
                    "--window-size=1600,1000",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _log(f"app window requested via {browser}")
            return True
        except Exception as exc:
            _log(f"app window failed via {browser}: {exc}")
    return False


# ----------------------------------------------------------------------
# arguments
# ----------------------------------------------------------------------
def _split_port(argv: list[str]) -> tuple[int | None, list[str]]:
    """Pull ``--port`` out of the argument list so we can pick a free one."""
    preferred: int | None = None
    rest: list[str] = []
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--port" and index + 1 < len(argv):
            try:
                preferred = int(argv[index + 1])
            except ValueError:
                rest.extend([item, argv[index + 1]])
            index += 2
            continue
        if item.startswith("--port="):
            try:
                preferred = int(item.split("=", 1)[1])
            except ValueError:
                rest.append(item)
            index += 1
            continue
        rest.append(item)
        index += 1
    return preferred, rest


def _vault_hint(argv: list[str]) -> Path | None:
    for index, item in enumerate(argv):
        if item == "--vault" and index + 1 < len(argv):
            return Path(argv[index + 1])
        if item.startswith("--vault="):
            return Path(item.split("=", 1)[1])
    return None


# ----------------------------------------------------------------------
# entry
# ----------------------------------------------------------------------
def main() -> int:
    argv = list(sys.argv[1:])
    preferred, forwarded = _split_port(argv)
    preferred = preferred or DEFAULT_PORT
    no_browser = "--no-browser" in forwarded

    is_first, _lock = _lock_instance()
    if not is_first:
        # Another copy owns the mutex: wait until it answers, then hand over.
        existing = _wait_for_instance(preferred)
        if existing is not None:
            _log(f"reusing instance on {existing}")
            return _reuse_instance(existing, no_browser)
        _log("mutex held but no healthy instance answered; starting a new server")

    existing = _find_instance(preferred)
    if existing is not None:
        _log(f"reusing instance on {existing}")
        return _reuse_instance(existing, no_browser)

    try:
        port = _choose_port(preferred)
    except RuntimeError as exc:
        _message(str(exc))
        return 1

    _log(f"starting server on {preferred} -> {port}, frozen={getattr(sys, 'frozen', False)}")
    try:
        from server import main as server_main

        code = server_main([*forwarded, "--port", str(port)])
    except Exception:
        detail = traceback.format_exc()
        _log("server bootstrap failed:\n" + detail)
        _message("板砖漫剧工坊启动失败。\n\n" + detail.strip().splitlines()[-1] + f"\n\n日志：{_log_dir() / 'launcher.log'}")
        return 1

    if code != 0:
        vault = _vault_hint(forwarded)
        hint = ""
        if vault is not None:
            hint = f"\n数据：{vault}\n日志：{vault / 'logs' / 'server.log'}"
        _message(
            "板砖漫剧工坊没有启动成功。\n\n"
            "常见原因：本地端口被占用，或数据目录无法写入。\n"
            f"日志：{_log_dir() / 'launcher.log'}{hint}"
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())

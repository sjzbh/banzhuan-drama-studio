"""Desktop shell for Banzhuan Drama Studio.

The packaged executable runs this module:
  - starts the existing local HTTP server as a hidden child process
  - opens a native WebView2 window with pywebview
  - closes the child server when the window closes

No default browser or visible URL is required.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
from pathlib import Path


APP_TITLE = "板砖漫剧工坊 · Banzhuan Drama Studio"


def _log_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "PromptDarkroom"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _log(message: str) -> None:
    try:
        with (_log_dir() / "desktop.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
    except OSError:
        pass


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--server-child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--no-window", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8765, help=argparse.SUPPRESS)
    parser.add_argument("--vault", default="", help=argparse.SUPPRESS)
    return parser.parse_args()


def _port_free(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


def _choose_port(preferred: int) -> int:
    for port in range(preferred, preferred + 20):
        if _port_free(port):
            return port
    raise RuntimeError("没有可用的本地端口（8765–8784）")


def _message_error(title: str, text: str) -> None:
    try:
        if os.name == "nt":
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
        else:
            print(f"{title}: {text}", file=sys.stderr)
    except Exception:
        pass


def _wait_health(port: int, child: subprocess.Popen) -> bool:
    url = f"http://127.0.0.1:{port}/api/health"
    for _ in range(120):
        if child.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def _child_command(port: int, vault: str) -> list[str]:
    args = ["--server-child", "--no-browser", "--port", str(port)]
    if vault:
        args.extend(["--vault", vault])
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).resolve()), *args]


def _run_server_child(args: argparse.Namespace) -> int:
    from server import main as server_main

    server_args = ["--no-browser", "--port", str(args.port)]
    if args.vault:
        server_args.extend(["--vault", args.vault])
    return server_main(server_args)


def main() -> int:
    args = _parse_args()
    if os.name == "nt" and getattr(sys, "frozen", False) and not args.server_child:
        # The executable is built as a console binary because windowed
        # PyInstaller bootloaders are unreliable here; hide the console once
        # the native WebView2 window is about to take over.
        try:
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass
    if args.server_child:
        _log("server child starting")
        try:
            return _run_server_child(args)
        except Exception:
            _log("server child failed:\n" + traceback.format_exc())
            raise

    try:
        port = _choose_port(int(args.port or 8765))
        _log(f"desktop starting on port {port}, frozen={getattr(sys, 'frozen', False)}")
        log_dir = _log_dir()
        child_out = (log_dir / "server-child.out.log").open("ab")
        child_err = (log_dir / "server-child.err.log").open("ab")
        child = subprocess.Popen(
            _child_command(port, args.vault),
            stdout=child_out,
            stderr=child_err,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _log(f"server child pid={child.pid}")
        if not _wait_health(port, child):
            _log(f"server health failed, child code={child.poll()}")
            child.terminate()
            _message_error(
                APP_TITLE,
                "本地服务没有启动成功。\n\n"
                f"请查看 {log_dir / 'server-child.err.log'} 与 "
                f"{log_dir / 'desktop.log'}；也可以关闭旧实例后重试。",
            )
            return 1
        _log("server health OK")
        if args.no_window:
            child.terminate()
            _log("no-window check complete")
            return 0
        try:
            import webview
        except Exception as exc:
            _log("webview import failed:\n" + traceback.format_exc())
            _message_error(APP_TITLE, f"无法加载桌面窗口组件：\n{exc}")
            return 1
        url = f"http://127.0.0.1:{port}/"
        try:
            webview.create_window(
                APP_TITLE,
                url,
                width=1600,
                height=1000,
                min_size=(1100, 700),
                background_color="#100f0c",
            )
            _log("webview.start")
            webview.start(gui="edgechromium", debug=False)
            _log("webview closed")
            return 0
        except Exception as exc:
            _log("webview failed:\n" + traceback.format_exc())
            _message_error(APP_TITLE, f"无法打开工坊窗口：\n{exc}")
            return 1
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except Exception:
                    child.kill()
    except Exception as exc:
        _log("desktop failed:\n" + traceback.format_exc())
        _message_error(APP_TITLE, f"工坊启动失败：\n{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

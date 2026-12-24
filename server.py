"""Start the local Banzhuan Drama Studio server.

    python server.py
    python server.py --port 8765 --vault .\\vault --no-browser

The app binds to 127.0.0.1 by default.  There is deliberately no account
system: treat it as a private local tool, not a public web service.
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from darkroom import APP_NAME, __version__
from darkroom.config import Config, DEFAULT_VAULT, local_data_root
from darkroom.http_api import AppContext, make_handler
from darkroom.seed import seed_characters, seed_vault
from darkroom.store import Library

LOGGER = logging.getLogger("darkroom")


def _safe_console() -> None:
    """Never let a decorative startup glyph crash a GBK Windows console.

    Changing the encoding of an attached Windows console can make Chinese log
    lines unreadable; only switch errors to ``replace`` and keep the console's
    own encoding.  The startup banner itself is ASCII now.
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, OSError):
            pass


def _prepare_frozen_runtime() -> None:
    """Expose bundled ffmpeg/ffprobe and keep console output UTF-8 safe."""
    if not getattr(sys, "frozen", False):
        return
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    roots = [Path(sys.executable).resolve().parent / "bin"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass) / "bin")
    for root in roots:
        if root.is_dir():
            os.environ["PATH"] = str(root) + os.pathsep + os.environ.get("PATH", "")
            break


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} — 本地提示词与影像工作台")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认仅本机 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765, help="端口，默认 8765")
    parser.add_argument("--vault", default=os.environ.get("BANZHUAN_VAULT"), help="数据目录")
    parser.add_argument(
        "--profile",
        choices=["private", "delivery"],
        help="物理隔离 profile：未指定 --vault 时使用 vault-private / vault-delivery",
    )
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--no-seed", action="store_true", help="不生成示例数据（空库启动）")
    return parser.parse_args(argv)


def port_in_use(host: str, port: int) -> bool:
    """端口上是否已经有东西在监听。

    Windows 上 ``allow_reuse_address = True`` 会让第二个进程**静默**绑上同一个
    端口（SO_REUSEADDR 语义和 Linux 不同），结果是两个工坊同时“在跑”，界面
    命中的实例取决于哪一个最后绑定。所以启动前先探一次，占着就别起。
    """
    import socket

    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.6)
            return probe.connect_ex((probe_host, port)) == 0
    except OSError:
        return False


def setup_logging(config: Config) -> None:
    LOGGER.setLevel(logging.INFO)
    LOGGER.handlers.clear()
    formatter = logging.Formatter("%(asctime)s  %(levelname)-7s  %(name)s  %(message)s", "%H:%M:%S")
    if sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        LOGGER.addHandler(console)
    try:
        file_handler = RotatingFileHandler(
            config.logs_dir / "server.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        LOGGER.addHandler(file_handler)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    _prepare_frozen_runtime()
    args = parse_args(argv)
    vault_arg = args.vault
    if args.profile and not vault_arg:
        base = Path(DEFAULT_VAULT)
        vault_arg = base.parent / f"{base.name}-{args.profile}"
    config = Config(vault_arg)
    config.profile = str(args.profile or "")
    setup_logging(config)
    try:
        if not args.no_seed:
            seed_vault(config)
        library = Library(config)
        if not args.no_seed:
            try:
                if seed_characters(config, library):
                    library.reload(force=True)
            except Exception:
                LOGGER.exception("示例人物卡生成失败，继续使用当前档案")
    except Exception:
        LOGGER.exception("初始化数据目录失败")
        return 1

    context = AppContext(config, library)
    try:
        context.start_jobs()
    except Exception as exc:  # noqa: BLE001 - queue must not block startup
        LOGGER.warning("持久任务 Worker 启动失败：%s", exc)
    handler = make_handler(context)
    from http.server import ThreadingHTTPServer

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    try:
        if port_in_use(args.host, args.port):
            LOGGER.error("")
            LOGGER.error("  端口 %s:%s 上已经有一个服务在跑（多半是另一个工坊实例）。", args.host, args.port)
            LOGGER.error("  为了不出现「两个工坊、两套数据」，这次直接停下，不做第二个实例。")
            LOGGER.error("  要么先关掉旧的那个，要么换一个端口：--port 8766")
            LOGGER.error("  仓库根目录的「开一个工坊.ps1」会复用已经在跑的实例，不会重复启动。")
            LOGGER.error("")
            return 1
        server = Server((args.host, args.port), handler)
    except OSError as exc:
        LOGGER.error("无法监听 %s:%s — %s", args.host, args.port, exc)
        LOGGER.error("端口可能被占用，试试 --port 8766")
        return 1
    server.context = context  # type: ignore[attr-defined]

    display_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{display_host}:{args.port}/"
    stats = library.stats()
    LOGGER.info("")
    LOGGER.info("  [BZ]  %s  v%s", APP_NAME, __version__)
    LOGGER.info("  ─────────────────────────────────────────────")
    LOGGER.info("  地址    %s", url)
    LOGGER.info("  数据    %s", config.vault_dir)
    try:
        LOGGER.info("  Profile %s", context.profile.summary()["label"])
    except Exception:
        pass
    LOGGER.info("  档案    %s 条提示词 / %s 张影像 / %s 段视频", stats["prompts"], stats["images"], stats["videos"])
    if stats["errors"]:
        LOGGER.warning("  读取警告  %s 个文件未能载入，详见 /api/stats", len(stats["errors"]))
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        LOGGER.warning("  注意    当前监听非本机地址，局域网内其他人可访问；本应用没有登录系统。")
    LOGGER.info("  停止    Ctrl+C")
    LOGGER.info("")

    def browser_candidates() -> list[Path]:
        return [
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]

    def open_app_window() -> subprocess.Popen | None:
        """Open a dedicated frameless app window, not a browser tab."""
        if os.name != "nt":
            return None
        profile = local_data_root() / "window-profile"
        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            LOGGER.warning("应用窗口配置目录创建失败：%s", exc)
            return None
        edge_log = os.environ.get("BANZHUAN_EDGE_LOG")
        edge_out: object = subprocess.DEVNULL
        if edge_log:
            try:
                edge_out = open(edge_log, "ab")
            except OSError:
                edge_out = subprocess.DEVNULL
        for browser in browser_candidates():
            if not browser.is_file():
                continue
            try:
                browser_args = [
                    str(browser),
                    f"--app={url}",
                    f"--user-data-dir={profile}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--new-window",
                    "--window-position=80,80",
                    "--window-size=1600,1000",
                ]
                process = subprocess.Popen(
                    browser_args,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL if edge_out is subprocess.DEVNULL else edge_out,
                    stderr=subprocess.DEVNULL if edge_out is subprocess.DEVNULL else edge_out,
                )
                LOGGER.info("  应用窗口进程 %s (pid=%s)", browser.name, process.pid)
                return process
            except Exception as exc:
                LOGGER.warning("应用窗口启动失败：%s", exc)
        LOGGER.warning("没有找到可用的 Edge/Chrome 可执行文件")
        return None

    if not args.no_browser:
        def open_browser() -> None:
            time.sleep(0.7)
            opened = False
            # Packaged builds use a dedicated app window first.  This avoids
            # default-browser associations entirely and has no address bar.
            app_process = open_app_window()
            opened = app_process is not None
            if app_process is not None:
                LOGGER.info("  应用窗口已打开 %s", url)

                def darkroom_windows() -> list[int]:
                    if os.name != "nt":
                        return []
                    found: list[int] = []
                    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

                    def callback(hwnd, _lparam):
                        try:
                            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
                            if length <= 0:
                                return True
                            buffer = ctypes.create_unicode_buffer(length + 1)
                            ctypes.windll.user32.GetWindowTextW(hwnd, buffer, length + 1)
                            title = buffer.value.strip()
                            # Do not match Explorer folder windows whose path
                            # happens to contain "板砖漫剧工坊".  The real app
                            # window title is "板砖漫剧工坊 · ...".
                            if (
                                title.startswith("板砖漫剧工坊 ·")
                                or title.endswith("· 板砖漫剧工坊")
                                or title == APP_NAME
                            ):
                                found.append(int(hwnd))
                        except Exception:
                            pass
                        return True

                    ctypes.windll.user32.EnumWindows(enum_proc(callback), 0)
                    return found

                def focus_window(hwnd: int) -> None:
                    try:
                        user32 = ctypes.windll.user32
                        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                        # Temporarily topmost so the window cannot stay behind
                        # the console or an existing Edge window.
                        user32.SetWindowPos(hwnd, -1, 80, 80, 1600, 1000, 0x0040)  # HWND_TOPMOST
                        user32.SetForegroundWindow(hwnd)
                        user32.SetWindowPos(hwnd, -2, 80, 80, 1600, 1000, 0x0040)  # HWND_NOTOPMOST
                    except Exception:
                        pass

                def watch_app_window() -> None:
                    # Packaged builds have no console to fall back on, so give
                    # a cold browser start plenty of time to show its window.
                    deadline = time.time() + 45
                    seen = False
                    known: list[int] = []
                    while time.time() < deadline:
                        windows = darkroom_windows()
                        if windows:
                            for hwnd in windows:
                                focus_window(hwnd)
                            known = windows
                            seen = True
                            break
                        time.sleep(0.4)
                    if not seen:
                        LOGGER.info("  未检测到应用窗口标题，服务继续运行；关闭窗口后重新启动即可。")
                        return
                    LOGGER.info("  应用窗口已前置到桌面")

                    def window_alive(hwnd: int) -> bool:
                        try:
                            return bool(ctypes.windll.user32.IsWindow(hwnd))
                        except Exception:
                            return False

                    # Track the concrete window handle, not its title: the
                    # in-app navigation to /shorts changes the document title
                    # for a moment, and a title-only check would mistake that
                    # for "window closed" and stop the service.
                    while True:
                        alive = [hwnd for hwnd in known if window_alive(hwnd)]
                        if alive:
                            known = alive
                            time.sleep(0.8)
                            continue
                        # The window may have been recreated during a
                        # navigation; give the title check a short grace period
                        # before treating it as closed.
                        grace_deadline = time.time() + 12
                        replacement: list[int] = []
                        while time.time() < grace_deadline:
                            replacement = darkroom_windows()
                            if replacement:
                                break
                            time.sleep(0.8)
                        if replacement:
                            known = replacement
                            continue
                        break
                    LOGGER.info("应用窗口已关闭，正在停止本地服务 …")
                    server.shutdown()

                threading.Thread(target=watch_app_window, daemon=True).start()
            if not opened:
                try:
                    opened = bool(webbrowser.open(url, new=2))
                except Exception as exc:
                    LOGGER.warning("浏览器自动打开失败（webbrowser）：%s", exc)
            if not opened and os.name == "nt":
                try:
                    os.startfile(url)  # type: ignore[attr-defined]
                    opened = True
                except Exception as exc:
                    LOGGER.warning("浏览器自动打开失败（Windows Shell）：%s", exc)
            if not opened and os.name == "nt":
                for browser in browser_candidates():
                    if browser.is_file():
                        try:
                            subprocess.Popen(
                                [str(browser), url],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                            opened = True
                            break
                        except Exception:
                            continue
            if not opened and os.name == "nt":
                try:
                    subprocess.Popen(
                        ["rundll32", "url.dll,FileProtocolHandler", url],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    opened = True
                except Exception as exc:
                    LOGGER.warning("浏览器自动打开失败（rundll32）：%s", exc)
            if opened:
                LOGGER.info("  前端窗口已请求打开 %s", url)
            else:
                LOGGER.warning("  前端窗口没有自动打开，请手动访问 %s", url)

        threading.Thread(target=open_browser, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("正在停止 …")
    finally:
        try:
            context.stop_jobs()
        except Exception:  # noqa: BLE001
            pass
        try:
            context.stop_previs()
        except Exception:  # noqa: BLE001
            pass
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""出图通道回归：假方舟 + 假 ComfyUI。

这个文件不依赖 pytest，可以直接 ``python tests/test_comfy_provider.py`` 跑，
装了 pytest 之后也会被正常收集。

验的是三件事：
1. 默认配置下 ``ImageGenerationService`` 仍然走方舟（零回归）。
2. 把 ``image_provider`` 改成 comfy 之后，同一个调用走本地通道并把图存进库。
3. ``controls``（seed / 姿势 / LoRA / ControlNet 强度）确实进了送出去的图。
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from darkroom.config import Config  # noqa: E402
from darkroom.providers import ImageGenerationService, build_image_provider  # noqa: E402
from darkroom.store import Library  # noqa: E402


def _png_bytes(color=(200, 120, 60), size=(64, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


# ----------------------------------------------------------------------
# 假方舟
# ----------------------------------------------------------------------
class _ArkHandler(BaseHTTPRequestHandler):
    png = _png_bytes((10, 200, 10))
    image_calls = 0

    def log_message(self, *args):  # noqa: D401 - 静音
        return

    def _send(self, code: int, body: bytes, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/img.png"):
            self._send(200, self.png, "image/png")
            return
        self._send(404, b"{}")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        host = f"http://127.0.0.1:{self.server.server_address[1]}"
        if self.path.endswith("/images/generations"):
            type(self).image_calls += 1
            body = {
                "model": "doubao-seedream-5-5-261028",
                "created": 1,
                "data": [{"url": f"{host}/img.png", "size": "1024x1024"}],
                "usage": {"output_tokens": 1},
            }
            self._send(200, json.dumps(body).encode())
            return
        self._send(404, b"{}")


# ----------------------------------------------------------------------
# 假 ComfyUI
# ----------------------------------------------------------------------
class _ComfyHandler(BaseHTTPRequestHandler):
    png = _png_bytes((60, 60, 200))
    graphs: list[dict] = []

    def log_message(self, *args):
        return

    def _send(self, code: int, body: bytes, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/system_stats":
            body = {"devices": [{"name": "FakeGPU 12GB", "vram_free": 8 * 1024**3}]}
            self._send(200, json.dumps(body).encode())
            return
        if path.startswith("/object_info/"):
            name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
            body = {
                name: {
                    "input": {
                        "required": {
                            "ckpt_name": [["sd_xl_base_1.0.safetensors"]],
                        }
                    }
                }
            }
            self._send(200, json.dumps(body).encode())
            return
        if path.startswith("/history/"):
            prompt_id = urllib.parse.unquote(path.rsplit("/", 1)[-1])
            body = {
                prompt_id: {
                    "status": {"status_str": "success"},
                    "outputs": {
                        "10": {
                            "images": [
                                {"filename": "darkroom_out.png", "subfolder": "", "type": "output"}
                            ]
                        }
                    },
                }
            }
            self._send(200, json.dumps(body).encode())
            return
        if path == "/view":
            self._send(200, self.png, "image/png")
            return
        self._send(404, b"{}")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path == "/prompt":
            try:
                payload = json.loads(raw.decode("utf-8"))
                graph = payload.get("prompt") or {}
                self.__class__.graphs.append(graph)
            except Exception:  # noqa: BLE001
                self.__class__.graphs.append({})
            self._send(200, json.dumps({"prompt_id": "pid-1"}).encode())
            return
        self._send(404, b"{}")


def _serve(handler) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


# ----------------------------------------------------------------------
# 用例
# ----------------------------------------------------------------------
def _make_env() -> tuple[Config, Library, str, str]:
    vault = Path(tempfile.mkdtemp(prefix="darkroom-test-"))
    config = Config(vault_dir=vault)
    config.save_api_key("test-ark-key")
    ark, ark_url = _serve(_ArkHandler)
    comfy, comfy_url = _serve(_ComfyHandler)
    input_dir = Path(tempfile.mkdtemp(prefix="comfy-input-"))
    config.save_settings(
        {
            "base_url": ark_url,
            "prefer_plan": False,
            "image_provider": "ark",
            "comfy_host": comfy_url,
            "comfy_input_dir": str(input_dir),
            "comfy_ckpt": "sd_xl_base_1.0.safetensors",
            "comfy_controlnet": "controlnet-openpose-sdxl.safetensors",
            # 测试里绝不能真的拉起 ComfyUI：会污染机器、还会白等 120 秒超时。
            "comfy_autostart": False,
        }
    )
    library = Library(config)
    _ArkHandler.png = _png_bytes((10, 200, 10))
    _ArkHandler.image_calls = 0
    _ComfyHandler.png = _png_bytes((60, 60, 200))
    _ComfyHandler.graphs = []
    return config, library, ark_url, comfy_url


def test_default_is_ark() -> None:
    config, library, _ark, _comfy = _make_env()
    try:
        assert build_image_provider(config).name == "seedream"
        result = ImageGenerationService(library, config).generate(
            prompt="一个红衣少女站在城墙下",
            prompt_id=None,
            model="doubao-seedream-5-5-261028",
            size="1024x1024",
        )
        assert result["provider"] == "seedream", result["provider"]
        assert result["count"] == 1
        assert result["images"][0]["source"] == "seedream"
    finally:
        config.save_settings({"image_provider": "ark"})


def test_switch_to_comfy() -> None:
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy"})
    try:
        client = build_image_provider(config)
        assert client.name == "comfyui", client.name
        result = ImageGenerationService(library, config).generate(
            prompt="a girl in a red hanfu standing under the city wall, cinematic lighting",
            prompt_id=None,
            model="sd_xl_base_1.0.safetensors",
            size="768x1344",
            controls={"seed": 424242},
        )
        assert result["provider"] == "comfyui", result["provider"]
        assert result["count"] == 1
        assert result["images"][0]["source"] == "comfyui"
        assert _ComfyHandler.graphs, "没有向 ComfyUI 提交工作流"
        graph = _ComfyHandler.graphs[-1]
        assert graph["8"]["inputs"]["seed"] == 424242, graph["8"]["inputs"]
        assert graph["7"]["inputs"]["width"] == 768
        assert graph["7"]["inputs"]["height"] == 1344
    finally:
        config.save_settings({"image_provider": "ark"})


def test_controls_pose_and_lora() -> None:
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy"})
    try:
        ImageGenerationService(library, config).generate(
            prompt="a girl pointing at the moon",
            prompt_id=None,
            model="sd_xl_base_1.0.safetensors",
            size="832x1216",
            controls={
                "seed": 7,
                "control_pose": {"nose": [0.5, 0.2], "left_shoulder": [0.4, 0.35]},
                "control_strength": 0.85,
                "lora_name": "character_c1.safetensors",
                "lora_weight": 0.8,
            },
        )
        graph = _ComfyHandler.graphs[-1]
        assert graph["5"]["class_type"] == "LoadImage", graph.get("5")
        assert graph["6"]["inputs"]["strength"] == 0.85
        assert graph["11"]["class_type"] == "LoraLoader"
        assert graph["11"]["inputs"]["strength_model"] == 0.8
        assert graph["8"]["inputs"]["model"] == ["11", 0]
    finally:
        config.save_settings({"image_provider": "ark"})


def test_comfy_offline_is_readable() -> None:
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy", "comfy_host": "http://127.0.0.1:9"})
    try:
        try:
            ImageGenerationService(library, config).generate(
                prompt="anything",
                prompt_id=None,
                model="sd_xl_base_1.0.safetensors",
                size="1024x1024",
            )
        except Exception as exc:  # noqa: BLE001
            message = getattr(exc, "message", str(exc))
            assert "ComfyUI" in message, message
        else:
            raise AssertionError("ComfyUI 离线时应当报错")
    finally:
        config.save_settings({"image_provider": "ark"})


def test_regenerate_reuses_seed() -> None:
    """同种子重画：只改提示词，采样参数沿用原图。"""
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy"})
    try:
        service = ImageGenerationService(library, config)
        first = service.generate(
            prompt="a girl in a red hanfu under the city wall",
            prompt_id=None,
            model="sd_xl_base_1.0.safetensors",
            size="768x1344",
            controls={"seed": 987, "steps": 24, "cfg": 6.0},
        )
        image_id = first["images"][0]["id"]

        # 种子必须已经落进图片记录里，否则重画无从谈起
        record = library.get_image(image_id)
        assert record is not None
        assert record.provider_meta.get("seed") == 987, record.provider_meta

        controls = service.controls_from_image(record)
        assert controls.get("seed") == 987
        assert controls.get("steps") == 24
        assert controls.get("cfg") == 6.0

        second = service.regenerate_from(
            image_id,
            prompt="a girl in a white hanfu under the city wall",
            model="doubao-seedream-5-5-261028",  # 云端模型 ID，本地应自动退回底模
        )
        assert second["provider"] == "comfyui"
        assert second["controls"]["seed"] == 987
        assert second["sourceImageId"] == image_id

        graph = _ComfyHandler.graphs[-1]
        assert graph["8"]["inputs"]["seed"] == 987, graph["8"]["inputs"]
        assert graph["8"]["inputs"]["steps"] == 24
        assert graph["1"]["inputs"]["ckpt_name"] == "sd_xl_base_1.0.safetensors"
    finally:
        config.save_settings({"image_provider": "ark"})


def test_controls_from_ark_image_is_empty() -> None:
    """云端图没有种子，重画要能明确拒绝而不是瞎编一个。"""
    config, library, _ark, _comfy = _make_env()
    try:
        service = ImageGenerationService(library, config)
        result = service.generate(
            prompt="一个红衣少女",
            prompt_id=None,
            model="doubao-seedream-5-5-261028",
            size="1024x1024",
        )
        record = library.get_image(result["images"][0]["id"])
        assert service.controls_from_image(record) == {}
    finally:
        config.save_settings({"image_provider": "ark"})


def test_ensure_running_when_already_up() -> None:
    """服务已经在跑时不应该去拉进程。"""
    config, _library, _ark, _comfy = _make_env()
    from darkroom.comfy import ComfyClient

    client = ComfyClient(config)
    health = client.ensure_running()
    assert health.get("available") is True, health
    assert health.get("device") == "FakeGPU 12GB"
    assert "launch" not in health, "已经在跑却走了拉起分支"


def test_ensure_running_no_launch_when_down() -> None:
    """autostart 关掉时只探活，不试图拉进程。"""
    config, _library, _ark, _comfy = _make_env()
    config.save_settings({"comfy_host": "http://127.0.0.1:9"})
    from darkroom.comfy import ComfyClient

    client = ComfyClient(config)
    health = client.ensure_running(launch=False)
    assert health.get("available") is False
    assert "launch" not in health


def test_launch_missing_bat_is_readable() -> None:
    """启动脚本路径写错要给人话，而不是 FileNotFoundError。"""
    config, _library, _ark, _comfy = _make_env()
    config.save_settings({"comfy_launch_bat": r"G:\不存在的目录\启动ComfyUI.bat"})
    from darkroom.comfy import ComfyClient

    client = ComfyClient(config)
    try:
        client.launch()
    except Exception as exc:  # noqa: BLE001
        message = getattr(exc, "message", str(exc))
        assert "启动脚本" in message, message
        assert "不存在" in message, message
    else:
        raise AssertionError("启动脚本不存在时应当报错")


def test_launcher_dying_fast_fails_fast() -> None:
    """启动脚本秒退时，不能干等 120 秒——要立刻报出退出码和日志尾巴。"""
    import time as _time

    from darkroom import comfy as comfy_mod

    config, _library, _ark, _comfy = _make_env()
    workdir = Path(tempfile.mkdtemp(prefix="darkroom-launcher-"))
    bat = workdir / "fake_launch.bat"
    bat.write_text("@echo off\necho fake comfy exploded 1>&2\nexit /b 1\n", encoding="utf-8")
    # 换个没被别的用例占过的端口，避免 30 秒冷却期把拉起跳过去
    config.save_settings(
        {
            "comfy_host": "http://127.0.0.1:8187",
            "comfy_autostart": True,
            "comfy_launch_bat": str(bat),
            "comfy_launch_timeout": 120,
        }
    )
    comfy_mod._LAST_PROCESS = None
    started = _time.time()
    health = comfy_mod.ComfyClient(config).ensure_running()
    elapsed = _time.time() - started
    assert health.get("available") is False, health
    assert elapsed < 30, f"秒退却等了 {elapsed:.1f}s"
    assert health.get("launchError"), health
    assert "exit 1" in str(health.get("launchError")), health.get("launchError")
    assert "exploded" in str(health.get("logTail") or ""), health.get("logTail")


def test_gate_stops_when_threshold_met() -> None:
    """达标就停：第三条过了，就不该再渲第四第五条。"""
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy"})
    try:
        scores = [0.2, 0.55, 0.93, 0.99, 0.99]
        seen: list[str] = []

        def score_fn(image_id: str) -> float:
            seen.append(image_id)
            return scores[len(seen) - 1]

        report = ImageGenerationService(library, config).generate_best(
            prompt="a girl under the ancient city wall",
            prompt_id=None,
            model="sd_xl_base_1.0.safetensors",
            size="768x1344",
            rounds=5,
            threshold=0.9,
            seed=100,
            score_fn=score_fn,
        )
        assert report["stopped"] == "threshold", report
        assert report["rounds"] == 3, report
        assert report["metThreshold"] is True
        assert report["chosen"]["score"] == 0.93
        assert report["localFree"] is True
        assert len(report["images"]) == 1
        assert len(seen) == 3
    finally:
        config.save_settings({"image_provider": "ark"})


def test_gate_keeps_best_when_nothing_passes() -> None:
    """全都不达标：跑满轮数，留下分数最高的那条。"""
    config, library, _ark, _comfy = _make_env()
    config.save_settings({"image_provider": "comfy"})
    try:
        scores = iter([0.11, 0.42, 0.27])
        report = ImageGenerationService(library, config).generate_best(
            prompt="a girl under the ancient city wall",
            prompt_id=None,
            model="sd_xl_base_1.0.safetensors",
            size="768x1344",
            rounds=3,
            threshold=0.9,
            seed=7,
            score_fn=lambda image_id: next(scores),
        )
        assert report["stopped"] == "rounds", report
        assert report["rounds"] == 3
        assert report["metThreshold"] is False
        assert report["chosen"]["score"] == 0.42
    finally:
        config.save_settings({"image_provider": "ark"})


def test_gate_clamps_paid_rounds() -> None:
    """云端通道下 rounds=6 必须被压成 1 次调用——这是省钱闸，不能靠自觉。"""
    config, library, _ark, _comfy = _make_env()
    try:
        assert _ArkHandler.image_calls == 0
        report = ImageGenerationService(library, config).generate_best(
            prompt="一个红衣少女",
            prompt_id=None,
            model="doubao-seedream-5-5-261028",
            size="1024x1024",
            rounds=6,
            seed=1,
            score_fn=lambda image_id: 0.0,
        )
        assert _ArkHandler.image_calls == 1, f"云端被调了 {_ArkHandler.image_calls} 次"
        assert report["rounds"] == 1
        assert report["localFree"] is False
    finally:
        config.save_settings({"image_provider": "ark"})


def main() -> int:
    cases = [
        ("默认走方舟", test_default_is_ark),
        ("切到本地 ComfyUI", test_switch_to_comfy),
        ("姿势 + LoRA 进图", test_controls_pose_and_lora),
        ("离线报错可读", test_comfy_offline_is_readable),
        ("同种子重画", test_regenerate_reuses_seed),
        ("云端图无种子", test_controls_from_ark_image_is_empty),
        ("已在跑不重复拉起", test_ensure_running_when_already_up),
        ("关掉自动启动只探活", test_ensure_running_no_launch_when_down),
        ("启动脚本缺失可读", test_launch_missing_bat_is_readable),
        ("秒退要秒报", test_launcher_dying_fast_fails_fast),
        ("达标就停", test_gate_stops_when_threshold_met),
        ("不达标留最好的", test_gate_keeps_best_when_nothing_passes),
        ("云端轮数被压", test_gate_clamps_paid_rounds),
    ]
    failed = 0
    for name, case in cases:
        try:
            case()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"ok    {name}")
    print(f"\n{len(cases) - failed}/{len(cases)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

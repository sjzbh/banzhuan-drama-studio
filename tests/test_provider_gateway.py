"""Provider error classification, backoff and primary/backup routing."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.errors import (  # noqa: E402
    AuthError,
    ContentBlocked,
    ProviderError,
    ProviderTimeout,
    QuotaExhausted,
    UpstreamUnavailable,
    classify_provider_error,
)
from darkroom.providers import (  # noqa: E402
    ImageProviderRouter,
    TextProviderRouter,
    with_backoff,
)


class ClassificationTests(unittest.TestCase):
    def test_quota_message_becomes_quota_exhausted_even_with_http_400(self):
        error = classify_provider_error(
            400,
            "Agent Plan 调用失败",
            detail="You have exceeded the monthly usage quota. It will reset at 2026-12-24",
        )
        self.assertIsInstance(error, QuotaExhausted)
        self.assertEqual(error.code, "quota_exhausted")
        self.assertFalse(error.retryable)

    def test_content_block_and_auth_and_timeout(self):
        self.assertIsInstance(
            classify_provider_error(400, "copyright content blocked"), ContentBlocked
        )
        self.assertIsInstance(classify_provider_error(401, "bad key"), AuthError)
        self.assertIsInstance(
            classify_provider_error(502, "SSL read timed out"), ProviderTimeout
        )
        self.assertIsInstance(
            classify_provider_error(503, "server unavailable"), UpstreamUnavailable
        )


class BackoffTests(unittest.TestCase):
    def test_retryable_error_retries_with_jittered_sleep_then_succeeds(self):
        attempts = {"n": 0}
        sleeps: list[float] = []

        def fn():
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise ProviderTimeout("timeout", status=504)
            return "ok"

        with mock.patch("darkroom.providers.time.sleep", side_effect=sleeps.append):
            with mock.patch("darkroom.providers.random.uniform", return_value=1.0):
                result = with_backoff(
                    fn, settings={"retry_max_attempts": 3, "retry_base_delay": 1.0}
                )
        self.assertEqual(result, "ok")
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(sleeps, [1.0, 2.0])

    def test_non_retryable_error_fails_fast(self):
        attempts = {"n": 0}

        def fn():
            attempts["n"] += 1
            raise QuotaExhausted("quota gone", status=429)

        with self.assertRaises(QuotaExhausted):
            with_backoff(fn, settings={"retry_max_attempts": 3, "retry_base_delay": 0})
        self.assertEqual(attempts["n"], 1)


class _FakeImageClient:
    def __init__(self, name: str, result=None, error=None):
        self.name = name
        self.result = result
        self.error = error
        self.calls = 0

    def generate_image(self, prompt, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result or [{"bytes": b"x", "meta": {"provider": self.name}}]


class _FakeTextClient:
    def __init__(self, provider: str, result=None, error=None):
        self.provider = provider
        self.result = result
        self.error = error
        self.calls = 0
        self.models: list[str] = []

    def chat_json(self, messages, **kwargs):
        self.calls += 1
        self.models.append(str(kwargs.get("model") or ""))
        if self.error is not None:
            raise self.error
        return self.result or {"provider": self.provider}


class RouterTests(unittest.TestCase):
    def test_image_router_switches_on_quota_and_keeps_primary_name(self):
        primary = _FakeImageClient("seedream", error=QuotaExhausted("quota"))
        backup = _FakeImageClient("comfyui")
        router = ImageProviderRouter(primary, backup)
        result = router.generate_image("x", model="m", size="1x1")
        self.assertEqual(router.name, "seedream")
        self.assertEqual(router.last_provider, "comfyui")
        self.assertEqual(result[0]["meta"]["provider"], "comfyui")
        self.assertEqual((primary.calls, backup.calls), (1, 1))

    def test_image_router_does_not_failover_on_invalid_request(self):
        primary = _FakeImageClient(
            "seedream",
            error=ProviderError("bad prompt", status=400, code="invalid_request"),
        )
        backup = _FakeImageClient("comfyui")
        router = ImageProviderRouter(primary, backup)
        with self.assertRaises(ProviderError):
            router.generate_image("x", model="m", size="1x1")
        self.assertEqual(backup.calls, 0)

    def test_text_router_uses_backup_model_and_provider(self):
        primary = _FakeTextClient("deepseek", error=ProviderTimeout("timeout"))
        backup = _FakeTextClient("ark", result={"ok": True})
        router = TextProviderRouter(
            [("deepseek", primary, "deepseek-flash"), ("ark", backup, "ark-text")]
        )
        result = router.chat_json([{"role": "user", "content": "x"}], model="deepseek-flash")
        self.assertEqual(result, {"ok": True})
        self.assertEqual(router.last_provider, "ark")
        self.assertEqual(primary.models, ["deepseek-flash"])
        self.assertEqual(backup.models, ["ark-text"])

    def test_config_normalizes_fallback_equal_to_primary(self):
        with tempfile.TemporaryDirectory(prefix="darkroom-router-") as tmp:
            config = Config(Path(tmp) / "vault")
            config.save_settings(
                {
                    "text_provider": "deepseek",
                    "text_fallback_provider": "deepseek",
                    "image_provider": "ark",
                    "image_fallback_provider": "ark",
                }
            )
            settings = config.load_settings()
            self.assertEqual(settings["text_fallback_provider"], "")
            self.assertEqual(settings["image_fallback_provider"], "")
            config.save_settings(
                {
                    "text_fallback_provider": "ark",
                    "image_fallback_provider": "comfy",
                }
            )
            public = config.public_settings()
            self.assertEqual(public["textFallbackProvider"], "ark")
            self.assertEqual(public["imageFallbackProvider"], "comfy")


if __name__ == "__main__":
    unittest.main(verbosity=2)

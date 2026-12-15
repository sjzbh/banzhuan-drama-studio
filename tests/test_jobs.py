"""Persistent job queue tests (no network, no real Ark)."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from darkroom.config import Config  # noqa: E402
from darkroom.errors import ProviderError  # noqa: E402
from darkroom.jobs import JobStore, JobWorker, backoff_delay  # noqa: E402


class JobStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-jobs-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.store = JobStore(self.config)

    def test_uses_registry_sqlite_in_wal_and_required_columns(self):
        self.assertTrue(self.store.db_path.name == "registry.sqlite")
        conn = sqlite3.connect(self.store.db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
        finally:
            conn.close()
        self.assertEqual(str(mode).lower(), "wal")
        for column in (
            "job_id",
            "idempotency_key",
            "status",
            "provider_task_id",
            "retry_count",
            "payload",
            "error_code",
        ):
            self.assertIn(column, columns)

    def test_enqueue_is_idempotent_and_persists_payload(self):
        first = self.store.enqueue(
            "episode_scene",
            {"episodeId": "ep0001", "sceneId": "S.01"},
            idempotency_key="ep:1:S.01:task-1",
            provider_task_id="task-1",
        )
        second = self.store.enqueue(
            "episode_scene",
            {"episodeId": "ep0001", "sceneId": "S.01"},
            idempotency_key="ep:1:S.01:task-1",
            provider_task_id="task-1",
        )
        self.assertEqual(first["job_id"], second["job_id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["payload"]["sceneId"], "S.01")
        self.assertEqual(first["provider_task_id"], "task-1")

        reopened = JobStore(self.config)
        again = reopened.get(first["job_id"])
        self.assertEqual(again["payload"]["episodeId"], "ep0001")
        self.assertEqual(reopened.list(status="queued")[0]["job_id"], first["job_id"])

    def test_claim_defer_retry_and_complete(self):
        job = self.store.enqueue("demo", {"x": 1}, idempotency_key="demo:1")
        claimed = self.store.claim_due(now=time.time() + 1)
        self.assertEqual([item["job_id"] for item in claimed], [job["job_id"]])
        self.assertEqual(self.store.get(job["job_id"])["status"], "running")
        self.store.defer(job["job_id"], 0)
        self.assertEqual(self.store.get(job["job_id"])["poll_count"], 1)
        self.store.claim_due(now=time.time() + 1)
        retried = self.store.fail(
            job["job_id"],
            "SSL read timed out",
            error_code="timeout",
            retryable=True,
            delay=0,
        )
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["retry_count"], 1)
        self.store.claim_due(now=time.time() + 1)
        finished = self.store.fail(
            job["job_id"],
            "content policy",
            error_code="content_blocked",
            retryable=False,
        )
        self.assertEqual(finished["status"], "failed")
        self.assertEqual(finished["error_code"], "content_blocked")

    def test_recover_running_and_summary(self):
        job = self.store.enqueue("demo", {}, idempotency_key="demo:recover")
        self.store.claim_due(now=time.time() + 1)
        self.assertEqual(self.store.recover_running(), 1)
        self.assertEqual(self.store.get(job["job_id"])["status"], "queued")
        summary = self.store.summary()
        self.assertEqual(summary["pending"], 1)

    def test_backoff_is_exponential_and_jittered(self):
        self.assertGreater(backoff_delay(1.0, 3), backoff_delay(1.0, 1))
        self.assertEqual(backoff_delay(0, 5), 0.0)


class JobWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="darkroom-worker-")
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(Path(self.tmp.name) / "vault")
        self.config.save_settings({"retry_base_delay": 0, "retry_max_attempts": 1})
        self.store = JobStore(self.config)
        self.worker = JobWorker(self.store, poll_interval=0.2)

    def _wait_state(self, job_id: str, state: str, timeout: float = 2.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            current = self.store.get(job_id)
            if current and current["status"] == state:
                return current
            time.sleep(0.02)
        self.fail(f"job {job_id} did not reach {state}: {self.store.get(job_id)}")

    def test_worker_runs_pending_then_succeeds_in_background(self):
        calls = {"n": 0}

        def handler(job):
            calls["n"] += 1
            if calls["n"] < 2:
                return {"status": "pending", "delay": 0.01, "result": {"step": calls["n"]}}
            return {"status": "succeeded", "result": {"step": calls["n"]}}

        self.worker.register("demo", handler)
        job = self.store.enqueue("demo", {"x": 1}, idempotency_key="demo:worker")
        self.worker.start(recover=False)
        self.addCleanup(self.worker.stop)
        finished = self._wait_state(job["job_id"], "succeeded")
        self.assertGreaterEqual(finished["poll_count"], 1)
        self.assertEqual(finished["result"]["step"], 2)
        self.assertEqual(calls["n"], 2)

    def test_retryable_provider_error_is_requeued(self):
        calls = {"n": 0}

        def handler(job):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderError(
                    "SSL read timed out",
                    status=504,
                    code="timeout",
                    retryable=True,
                )
            return {"status": "succeeded", "result": {"ok": True}}

        self.worker.register("demo", handler)
        job = self.store.enqueue("demo", {}, idempotency_key="demo:retry")
        self.worker.start(recover=False)
        self.addCleanup(self.worker.stop)
        finished = self._wait_state(job["job_id"], "succeeded")
        self.assertEqual(finished["retry_count"], 1)
        self.assertEqual(calls["n"], 2)

    def test_unknown_kind_fails_without_spinning(self):
        job = self.store.enqueue("missing-handler", {}, idempotency_key="demo:unknown")
        self.worker.run_once()
        current = self.store.get(job["job_id"])
        self.assertEqual(current["status"], "failed")
        self.assertEqual(current["error_code"], "unknown_kind")
        self.assertEqual(current["retry_count"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

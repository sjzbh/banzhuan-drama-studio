"""Persistent task queue on top of ``registry.sqlite``.

This is deliberately a small SQLite queue, not a Temporal/Redis deployment:

* the database is the same local ``registry.sqlite`` the app already owns;
* ``jobs`` stores enough to resume a Seedance / Short-video poll after a
  browser refresh or a server restart;
* one background worker thread (owned by ``server.py``) drives due jobs;
* the browser only reads persisted state, so closing the page loses nothing.

The queue does not store API keys or media.  Payloads only carry local IDs.
"""

from __future__ import annotations

import json
import logging
import random
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .errors import ProviderError
from .utils import now_iso

LOGGER = logging.getLogger("darkroom.jobs")

JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
ACTIVE_STATUSES = ("queued", "running")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
    provider_task_id TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 8,
    poll_count INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL DEFAULT '{}',
    result TEXT NOT NULL DEFAULT '{}',
    error_code TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    next_run_at REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(status, next_run_at);
CREATE INDEX IF NOT EXISTS jobs_kind ON jobs(kind, status);
"""


def _utc_now() -> float:
    return time.time()


def _decode(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _encode(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, separators=(",", ":"))


def backoff_delay(
    base: float,
    attempt: int,
    *,
    cap: float = 60.0,
    jitter: float = 0.35,
) -> float:
    """Exponential backoff with full-ish jitter (never zero unless base is zero)."""
    raw = min(cap, max(0.0, float(base)) * (2 ** max(0, int(attempt))))
    if raw <= 0:
        return 0.0
    return max(0.05, raw * random.uniform(1.0 - jitter, 1.0 + jitter))


class JobStore:
    """SQLite-backed persistent job state."""

    def __init__(self, config: Any, db_path: str | Path | None = None) -> None:
        self.config = config
        vault = Path(getattr(config, "vault_dir", None) or ".").resolve()
        self.db_path = Path(db_path or (vault / "registry.sqlite")).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._guard = threading.RLock()
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def initialize(self) -> None:
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    conn.executescript(SCHEMA)
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # writes
    # ------------------------------------------------------------------
    def enqueue(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        idempotency_key: str = "",
        provider_task_id: str = "",
        max_retries: int | None = None,
        delay: float = 0.0,
    ) -> dict[str, Any]:
        """Insert a job once.  Same idempotency_key is a no-op."""
        key = str(idempotency_key or "").strip() or f"{kind}:{uuid.uuid4().hex}"
        now = _utc_now()
        stamp = now_iso()
        retries = 8 if max_retries is None else max(0, min(30, int(max_retries)))
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO jobs(
                            job_id, kind, idempotency_key, status, provider_task_id,
                            max_retries, payload, next_run_at, created_at, updated_at
                        ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            job_id,
                            str(kind),
                            key,
                            str(provider_task_id or ""),
                            retries,
                            _encode(payload or {}),
                            now + max(0.0, float(delay or 0)),
                            stamp,
                            stamp,
                        ),
                    )
                row = conn.execute(
                    "SELECT * FROM jobs WHERE idempotency_key=?", (key,)
                ).fetchone()
            finally:
                conn.close()
        return self._row(row)

    def claim_due(self, limit: int = 10, *, now: float | None = None) -> list[dict[str, Any]]:
        moment = _utc_now() if now is None else float(now)
        claimed: list[dict[str, Any]] = []
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    rows = conn.execute(
                        """
                        SELECT * FROM jobs
                        WHERE status='queued' AND next_run_at <= ?
                        ORDER BY next_run_at ASC, created_at ASC
                        LIMIT ?
                        """,
                        (moment, max(1, int(limit))),
                    ).fetchall()
                    stamp = now_iso()
                    for row in rows:
                        conn.execute(
                            "UPDATE jobs SET status='running', started_at=?, updated_at=?, error='' WHERE job_id=?",
                            (stamp, stamp, row["job_id"]),
                        )
                        current = conn.execute(
                            "SELECT * FROM jobs WHERE job_id=?", (row["job_id"],)
                        ).fetchone()
                        if current is not None:
                            claimed.append(self._row(current))
            finally:
                conn.close()
        return claimed

    def complete(self, job_id: str, result: dict[str, Any] | None = None) -> dict[str, Any] | None:
        stamp = now_iso()
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status='succeeded', result=?, error='', error_code='',
                            updated_at=?, finished_at=?
                        WHERE job_id=?
                        """,
                        (_encode(result or {}), stamp, stamp, job_id),
                    )
                row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            finally:
                conn.close()
        return self._row(row) if row else None

    def fail(
        self,
        job_id: str,
        error: str,
        *,
        error_code: str = "worker_error",
        retryable: bool = False,
        delay: float = 0.0,
    ) -> dict[str, Any] | None:
        stamp = now_iso()
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                    if row is None:
                        return None
                    can_retry = bool(retryable) and int(row["retry_count"]) < int(row["max_retries"])
                    if can_retry:
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status='queued', retry_count=retry_count+1, error=?,
                                error_code=?, next_run_at=?, updated_at=?
                            WHERE job_id=?
                            """,
                            (str(error)[:1000], str(error_code), _utc_now() + max(0.0, delay), stamp, job_id),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status='failed', error=?, error_code=?,
                                updated_at=?, finished_at=?
                            WHERE job_id=?
                            """,
                            (str(error)[:1000], str(error_code), stamp, stamp, job_id),
                        )
                current = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            finally:
                conn.close()
        return self._row(current) if current else None

    def defer(
        self,
        job_id: str,
        delay: float,
        *,
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Keep an unfinished job queued, checking again later."""
        stamp = now_iso()
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    if result is None:
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status='queued', poll_count=poll_count+1,
                                next_run_at=?, updated_at=?
                            WHERE job_id=?
                            """,
                            (_utc_now() + max(0.0, delay), stamp, job_id),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE jobs
                            SET status='queued', poll_count=poll_count+1, result=?,
                                next_run_at=?, updated_at=?
                            WHERE job_id=?
                            """,
                            (_encode(result), _utc_now() + max(0.0, delay), stamp, job_id),
                        )
                current = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            finally:
                conn.close()
        return self._row(current) if current else None

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        stamp = now_iso()
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET status='cancelled', updated_at=?, finished_at=?
                        WHERE job_id=? AND status IN ('queued','running')
                        """,
                        (stamp, stamp, job_id),
                    )
                row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            finally:
                conn.close()
        return self._row(row) if row else None

    def recover_running(self) -> int:
        """After a restart, work that was mid-flight becomes due again."""
        stamp = now_iso()
        with self._guard:
            conn = self._connect()
            try:
                with conn:
                    cursor = conn.execute(
                        """
                        UPDATE jobs SET status='queued', next_run_at=?, updated_at=?
                        WHERE status='running'
                        """,
                        (_utc_now(), stamp),
                    )
                    return int(cursor.rowcount or 0)
            finally:
                conn.close()

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def get(self, job_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (str(job_id),)).fetchone()
        finally:
            conn.close()
        return self._row(row) if row else None

    def get_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key=?", (str(idempotency_key),)
            ).fetchone()
        finally:
            conn.close()
        return self._row(row) if row else None

    def list(
        self,
        *,
        status: str = "",
        kind: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status=?")
            params.append(str(status))
        if kind:
            clauses.append("kind=?")
            params.append(str(kind))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM jobs{where} ORDER BY updated_at DESC, job_id DESC LIMIT ? OFFSET ?",
                (*params, max(1, min(500, int(limit))), max(0, int(offset))),
            ).fetchall()
        finally:
            conn.close()
        return [self._row(row) for row in rows]

    def summary(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
            ).fetchall()
            pending = conn.execute(
                "SELECT COUNT(*) AS count FROM jobs WHERE status IN ('queued','running')"
            ).fetchone()
            latest = conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        counts = {key: 0 for key in JOB_STATUSES}
        for row in rows:
            counts[str(row["status"])] = int(row["count"] or 0)
        return {
            "counts": counts,
            "pending": int(pending["count"] or 0) if pending else 0,
            "latest": self._row(latest) if latest else None,
        }

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["payload"] = _decode(data.get("payload") or "{}")
        data["result"] = _decode(data.get("result") or "{}")
        return data


class JobWorker:
    """Single background worker thread.  Handlers return an outcome dict."""

    def __init__(
        self,
        store: JobStore,
        handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] | None = None,
        *,
        poll_interval: float = 2.0,
        batch: int = 10,
    ) -> None:
        self.store = store
        self.handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = dict(handlers or {})
        self.poll_interval = max(0.2, float(poll_interval))
        self.batch = max(1, min(50, int(batch)))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error = ""

    def register(self, kind: str, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self.handlers[str(kind)] = handler

    def start(self, *, recover: bool = True) -> None:
        if self._thread and self._thread.is_alive():
            return
        if recover:
            restored = self.store.recover_running()
            if restored:
                LOGGER.info("恢复 %s 个上次中断时仍在运行的任务", restored)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="darkroom-jobs")
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                processed = self.run_once()
            except Exception as exc:  # noqa: BLE001 - worker must survive one bad row
                self.last_error = str(exc)[:500]
                LOGGER.exception("任务队列循环异常：%s", exc)
                processed = 0
            if not processed:
                self._stop.wait(self.poll_interval)

    def run_once(self) -> int:
        jobs = self.store.claim_due(self.batch)
        for job in jobs:
            self._execute(job)
        return len(jobs)

    def _execute(self, job: dict[str, Any]) -> None:
        kind = str(job.get("kind") or "")
        job_id = str(job.get("job_id") or "")
        handler = self.handlers.get(kind)
        if handler is None:
            self.store.fail(
                job_id,
                f"没有注册任务处理器：{kind}",
                error_code="unknown_kind",
                retryable=False,
            )
            return
        try:
            outcome = handler(job) or {}
        except ProviderError as exc:
            self._fail_from_error(job, exc)
            return
        except TimeoutError as exc:
            self.store.fail(
                job_id,
                str(exc) or "任务超时",
                error_code="timeout",
                retryable=True,
                delay=backoff_delay(float(getattr(self.store.config, "retry_base_delay", 0.8)), int(job.get("retry_count") or 0)),
            )
            return
        except Exception as exc:  # noqa: BLE001
            LOGGER.exception("任务处理失败 %s (%s)：%s", job_id, kind, exc)
            self.store.fail(
                job_id,
                f"{type(exc).__name__}: {exc}",
                error_code="worker_error",
                retryable=False,
            )
            return
        state = str(outcome.get("status") or "succeeded").lower()
        result = outcome.get("result") if isinstance(outcome.get("result"), dict) else outcome
        if state in {"succeeded", "done", "ok"}:
            self.store.complete(job_id, result)
        elif state in {"queued", "pending", "running", "waiting"}:
            raw_delay = outcome.get("delay")
            self.store.defer(
                job_id,
                self.poll_interval if raw_delay is None else float(raw_delay),
                result=result,
            )
        elif state in {"failed", "error"}:
            self.store.fail(
                job_id,
                str(outcome.get("error") or "任务失败"),
                error_code=str(outcome.get("error_code") or "job_failed"),
                retryable=bool(outcome.get("retryable")),
                delay=float(outcome.get("delay") or 0.0),
            )
        elif state == "cancelled":
            self.store.cancel(job_id)
        else:
            self.store.fail(
                job_id,
                f"无法识别的任务结果状态：{state}",
                error_code="bad_outcome",
                retryable=False,
            )

    def _fail_from_error(self, job: dict[str, Any], exc: ProviderError) -> None:
        retry = bool(exc.retryable)
        delay = 0.0
        if retry:
            base = 0.8
            try:
                base = float(self.store.config.load_settings().get("retry_base_delay", 0.8))
            except Exception:  # noqa: BLE001
                pass
            delay = backoff_delay(base, int(job.get("retry_count") or 0))
        self.store.fail(
            str(job.get("job_id") or ""),
            exc.message,
            error_code=exc.code,
            retryable=retry,
            delay=delay,
        )

    # ------------------------------------------------------------------
    # optional helper used by tests / manual maintenance
    # ------------------------------------------------------------------
    @staticmethod
    def in_future(delay: float) -> float:
        return _utc_now() + max(0.0, delay)

    @staticmethod
    def iso(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()

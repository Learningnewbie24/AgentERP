"""Standalone durable worker runner for AgentERP background jobs with periodic heartbeats."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from .worker import Worker

LOGGER = logging.getLogger("agent-erp.worker")


def run_once(
    session_factory: sessionmaker[Session],
    handler: Callable[[str, dict[str, Any]], None],
    *,
    worker_id: str | None = None,
    heartbeat_interval: float = 15.0,
) -> bool:
    """Recover expired leases, claim one queued job, emit heartbeats, and execute it safely."""
    with session_factory() as session:
        worker = Worker(session, worker_id=worker_id)
        worker.recover_expired_leases()
        job = worker.claim_next()
        if job is None:
            return False
        job_id = job.id
        job_type = job.job_type
        job_cls = type(job)
        payload = dict(job.payload or {})

    stop_event = threading.Event()

    def _heartbeat_loop() -> None:
        while not stop_event.wait(heartbeat_interval):
            try:
                with session_factory() as hb_session:
                    row = hb_session.get(job_cls, job_id)
                    if row is not None and row.status == "RUNNING":
                        Worker(hb_session, worker_id=worker_id).heartbeat(row)
            except Exception:
                LOGGER.warning("Heartbeat failed for job_id=%s", job_id)

    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    hb_thread.start()

    try:
        handler(job_type, payload)
        stop_event.set()
        hb_thread.join(timeout=2.0)
        with session_factory() as session:
            worker = Worker(session, worker_id=worker_id)
            row = session.get(job_cls, job_id)
            if row is not None:
                worker.complete(row)
        return True
    except Exception:
        stop_event.set()
        hb_thread.join(timeout=2.0)
        LOGGER.exception("Worker job failed job_id=%s job_type=%s", job_id, job_type)
        with session_factory() as session:
            worker = Worker(session, worker_id=worker_id)
            row = session.get(job_cls, job_id)
            if row is not None:
                worker.fail(row, retryable=True)
        return True


def run_forever(
    session_factory: sessionmaker[Session],
    handler: Callable[[str, dict[str, Any]], None],
    *,
    poll_interval: float = 1.0,
    max_idle_cycles: int | None = None,
) -> None:
    idle = 0
    while True:
        processed = run_once(session_factory, handler)
        if processed:
            idle = 0
            continue
        idle += 1
        if max_idle_cycles is not None and idle >= max_idle_cycles:
            return
        time.sleep(poll_interval)

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_erp.database.models import Job


class Worker:
    def __init__(
        self,
        session: Session,
        worker_id: str | None = None,
        lease_seconds: int = 60,
    ) -> None:
        self.session = session
        self.worker_id = worker_id or str(uuid.uuid4())
        self.lease_seconds = lease_seconds

    def enqueue(self, *, execution_id: str, job_type: str, payload: dict, max_attempts: int = 5) -> Job:
        job = Job(
            execution_id=execution_id,
            job_type=job_type,
            status="QUEUED",
            payload=payload,
            attempts=0,
            max_attempts=max_attempts,
            available_at=datetime.now(UTC),
        )
        self.session.add(job)
        self.session.commit()
        self.session.refresh(job)
        return job

    def recover_expired_leases(self) -> int:
        now = datetime.now(UTC)
        jobs = list(
            self.session.execute(
                select(Job).where(
                    Job.status == "RUNNING",
                    Job.lease_expires_at.is_not(None),
                    Job.lease_expires_at < now,
                )
            ).scalars()
        )
        for job in jobs:
            if job.attempts >= job.max_attempts:
                job.status = "FAILED"
            else:
                job.status = "QUEUED"
                job.available_at = now
            job.worker_id = None
            job.lease_expires_at = None
            job.heartbeat_at = None
        self.session.commit()
        return len(jobs)

    def claim_next(self) -> Job | None:
        now = datetime.now(UTC)
        query = (
            select(Job)
            .where(Job.status == "QUEUED", Job.available_at <= now)
            .order_by(Job.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = self.session.execute(query).scalars().first()
        if job is None:
            self.session.commit()
            return None
        job.status = "RUNNING"
        job.worker_id = self.worker_id
        job.lease_expires_at = now + timedelta(seconds=self.lease_seconds)
        job.heartbeat_at = now
        job.attempts += 1
        self.session.commit()
        self.session.refresh(job)
        return job

    def heartbeat(self, job: Job) -> None:
        now = datetime.now(UTC)
        job.heartbeat_at = now
        job.lease_expires_at = now + timedelta(seconds=self.lease_seconds)
        self.session.commit()

    def complete(self, job: Job) -> None:
        job.status = "SUCCEEDED"
        job.worker_id = None
        job.lease_expires_at = None
        self.session.commit()

    def fail(self, job: Job, retryable: bool = True) -> None:
        if retryable and job.attempts < job.max_attempts:
            job.status = "QUEUED"
            job.available_at = datetime.now(UTC) + timedelta(seconds=min(300, 2**job.attempts))
        else:
            job.status = "FAILED"
        job.worker_id = None
        job.lease_expires_at = None
        self.session.commit()

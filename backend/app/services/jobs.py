from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

from pydantic import ValidationError

from app.models import JobState

_VALID_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


class ActiveJobError(Exception):
    """Raised when attempting to delete a job with queued or running tasks."""


class JobNotFoundError(Exception):
    """Raised when a requested job does not exist on disk."""


class JobStore:
    """Thread-safe atomic job persistence and single-worker task queue."""

    def __init__(self, data_dir: Path, max_workers: int = 1) -> None:
        self.data_dir = Path(data_dir)
        self.jobs_dir = self.data_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="podclip-worker",
        )
        self._state_lock = threading.Lock()
        self._job_locks: dict[str, threading.RLock] = {}
        self._active_counts: dict[str, int] = {}
        self._pending_count = 0

    def _validate_id(self, identifier: str) -> str:
        if not identifier or not _VALID_ID_RE.fullmatch(identifier):
            raise JobNotFoundError(f"Invalid identifier: {identifier}")
        return identifier

    def _lock_for(self, job_id: str) -> threading.RLock:
        self._validate_id(job_id)
        with self._state_lock:
            lock = self._job_locks.get(job_id)
            if lock is None:
                lock = threading.RLock()
                self._job_locks[job_id] = lock
            return lock

    def job_dir(self, job_id: str) -> Path:
        """Return directory path for a job."""
        return self.jobs_dir / self._validate_id(job_id)

    def clip_dir(self, job_id: str, clip_id: str) -> Path:
        """Return directory path for a specific clip within a job."""
        return self.job_dir(job_id) / "clips" / self._validate_id(clip_id)

    def create_job(self, youtube_url: str) -> JobState:
        """Create and persist a new queued JobState."""
        job = JobState(job_id=uuid.uuid4().hex[:12], youtube_url=youtube_url)
        self.save_job(job)
        return job

    def get_job(self, job_id: str) -> JobState:
        """Load JobState from disk or raise JobNotFoundError."""
        with self._lock_for(job_id):
            job_file = self.job_dir(job_id) / "job.json"
            if not job_file.is_file():
                raise JobNotFoundError(f"Job not found: {job_id}")
            return JobState.model_validate_json(job_file.read_text(encoding="utf-8"))

    def _write_atomic(self, job: JobState) -> None:
        target_dir = self.job_dir(job.job_id)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "job.json"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=target_dir,
                prefix=".job-",
                suffix=".tmp",
                delete=False,
                mode="w",
                encoding="utf-8",
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(job.model_dump_json(indent=2))
                tmp.flush()
                os.fsync(tmp.fileno())
            # Close handle before os.replace; Windows rejects replacing an open file.
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)

    def save_job(self, job: JobState) -> None:
        """Atomically persist JobState to data/jobs/{job_id}/job.json."""
        with self._lock_for(job.job_id):
            self._write_atomic(job)

    def update_job(self, job_id: str, mutator: Callable[[JobState], None]) -> JobState:
        """Read-modify-write JobState atomically under the per-job lock."""
        with self._lock_for(job_id):
            job = self.get_job(job_id)
            mutator(job)
            self._write_atomic(job)
            return job

    def list_jobs(self) -> list[JobState]:
        """Return all persisted jobs ordered newest first."""
        if not self.jobs_dir.exists():
            return []
        jobs: list[JobState] = []
        for entry in self.jobs_dir.iterdir():
            if not entry.is_dir() or not (entry / "job.json").is_file():
                continue
            try:
                jobs.append(self.get_job(entry.name))
            except (JobNotFoundError, ValidationError, OSError):
                continue
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def is_active(self, job_id: str) -> bool:
        """Return True if the job has queued or running tasks."""
        with self._state_lock:
            return self._active_counts.get(job_id, 0) > 0

    def pending_count(self) -> int:
        """Return total queued and running tasks across all jobs."""
        with self._state_lock:
            return self._pending_count

    def _decrement_active(self, job_id: str) -> None:
        with self._state_lock:
            remaining = self._active_counts.get(job_id, 0) - 1
            if remaining <= 0:
                self._active_counts.pop(job_id, None)
            else:
                self._active_counts[job_id] = remaining
            self._pending_count = max(0, self._pending_count - 1)

    def submit(self, job_id: str, fn: Callable[..., Any], *args: Any) -> Future:
        """Queue a task for a job on the single-worker executor."""
        self._validate_id(job_id)
        with self._state_lock:
            self._active_counts[job_id] = self._active_counts.get(job_id, 0) + 1
            self._pending_count += 1

        def _run() -> Any:
            try:
                return fn(*args)
            finally:
                self._decrement_active(job_id)

        try:
            return self._executor.submit(_run)
        except Exception:
            self._decrement_active(job_id)
            raise

    def delete_job(self, job_id: str) -> None:
        """Delete a job directory from disk unless it has active tasks."""
        target_dir = self.job_dir(job_id)
        with self._lock_for(job_id):
            with self._state_lock:
                if self._active_counts.get(job_id, 0) > 0:
                    raise ActiveJobError(f"Job {job_id} has active tasks")
                if not target_dir.exists():
                    raise JobNotFoundError(f"Job not found: {job_id}")
                shutil.rmtree(target_dir)
                self._job_locks.pop(job_id, None)

    def cleanup_old_jobs(self, older_than_hours: int, now: float | None = None) -> list[str]:
        """Remove inactive job directories whose job.json is older than older_than_hours."""
        cutoff = (time.time() if now is None else now) - (older_than_hours * 3600)
        deleted: list[str] = []
        if not self.jobs_dir.exists():
            return deleted
        for entry in sorted(self.jobs_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            job_id = entry.name
            job_file = entry / "job.json"
            try:
                mtime = job_file.stat().st_mtime if job_file.exists() else entry.stat().st_mtime
            except FileNotFoundError:
                continue
            if mtime <= cutoff:
                try:
                    self.delete_job(job_id)
                    deleted.append(job_id)
                except (ActiveJobError, JobNotFoundError):
                    continue
        return deleted

    def shutdown(self, wait: bool = True) -> None:
        """Shut down the worker executor."""
        self._executor.shutdown(wait=wait)

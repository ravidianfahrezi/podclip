import json
import os
import threading
import time
import pytest
from app.services.jobs import ActiveJobError, JobNotFoundError, JobStore


def test_atomic_save_leaves_no_tmp_files_and_valid_json(tmp_path):
    store = JobStore(tmp_path)
    job = store.create_job("https://youtube.com/watch?v=abc12345678")
    job_dir = tmp_path / "jobs" / job.job_id
    assert (job_dir / "job.json").exists()
    assert [p.name for p in job_dir.iterdir()] == ["job.json"]
    loaded = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    assert loaded["job_id"] == job.job_id


def test_delete_active_job_raises_409_equivalent_and_tracks_queue(tmp_path):
    store = JobStore(tmp_path, max_workers=1)
    job = store.create_job("https://youtube.com/watch?v=abc12345678")
    started = threading.Event()
    release = threading.Event()

    def slow_task():
        started.set()
        release.wait(timeout=2.0)

    store.submit(job.job_id, slow_task)
    assert started.wait(timeout=2.0)
    assert store.pending_count() >= 1
    with pytest.raises(ActiveJobError):
        store.delete_job(job.job_id)
    release.set()
    store.shutdown(wait=True)
    assert store.pending_count() == 0
    store.delete_job(job.job_id)
    with pytest.raises(JobNotFoundError):
        store.get_job(job.job_id)


def test_cleanup_old_jobs_removes_only_expired_inactive(tmp_path):
    store = JobStore(tmp_path)
    old_job = store.create_job("https://youtube.com/watch?v=old12345678")
    new_job = store.create_job("https://youtube.com/watch?v=new12345678")
    old_file = tmp_path / "jobs" / old_job.job_id / "job.json"
    past = time.time() - (73 * 3600)
    os.utime(old_file, (past, past))
    deleted = store.cleanup_old_jobs(older_than_hours=72)
    assert deleted == [old_job.job_id]
    assert not (tmp_path / "jobs" / old_job.job_id).exists()
    assert (tmp_path / "jobs" / new_job.job_id).exists()


def test_update_list_and_cleanup_skips_active(tmp_path):
    store = JobStore(tmp_path, max_workers=1)
    job = store.create_job("https://youtube.com/watch?v=act12345678")

    def mutate(state):
        state.progress_pct = 55.0
        state.stage_message = "working"

    updated = store.update_job(job.job_id, mutate)
    assert updated.progress_pct == 55.0
    assert [j.job_id for j in store.list_jobs()] == [job.job_id]

    old_file = store.job_dir(job.job_id) / "job.json"
    past = time.time() - (100 * 3600)
    os.utime(old_file, (past, past))

    started = threading.Event()
    release = threading.Event()

    def hold():
        started.set()
        release.wait(timeout=2.0)

    store.submit(job.job_id, hold)
    assert started.wait(timeout=2.0)
    assert store.is_active(job.job_id)
    assert store.cleanup_old_jobs(older_than_hours=72) == []
    release.set()
    store.shutdown(wait=True)
    assert not store.is_active(job.job_id)
    assert store.clip_dir(job.job_id, "clip-1") == store.job_dir(job.job_id) / "clips" / "clip-1"


def test_validate_id_rejects_windows_invalid_chars_and_traversal(tmp_path):
    store = JobStore(tmp_path)
    for bad_id in ("", "C:foo", "bad:id", "bad*id", "bad?id", "<bad>", "a/b", "a\\b", "..", "."):
        with pytest.raises(JobNotFoundError):
            store.get_job(bad_id)


def test_list_jobs_skips_corrupted_job_json_and_invalid_dirs(tmp_path):
    store = JobStore(tmp_path)
    valid = store.create_job("https://youtube.com/watch?v=abc12345678")

    corrupt_dir = store.jobs_dir / "corrupt-job"
    corrupt_dir.mkdir(parents=True)
    (corrupt_dir / "job.json").write_text("{not valid json", encoding="utf-8")

    bad_schema_dir = store.jobs_dir / "bad-schema"
    bad_schema_dir.mkdir(parents=True)
    (bad_schema_dir / "job.json").write_text('{"job_id": "bad-schema"}', encoding="utf-8")

    listed = store.list_jobs()
    assert [j.job_id for j in listed] == [valid.job_id]

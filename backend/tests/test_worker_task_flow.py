"""The transcription task against the real database and Redis: a job runs from
queued to succeeded with its progress, artifacts and transcript; each end (cancel,
size cap, storage outage, time limit) is recorded with its fixed text; the
delivery counter, the completion e-mail and the cleanup of the worker's keys and
temporary copy. Storage, ffprobe and the WhisperX pipeline are fakes."""

from __future__ import annotations

import json
import os
import sys
import types
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select, update

from app.config import settings
from app.db import SyncSessionLocal
from app.models import Job, JobStatus, TranscriptArtifact, User
from app.redis_client import CANCEL_PREFIX, request_cancel_sync, sync_control_redis
from app.storage import minio_client
from app.transcription import tasks
from app.transcription.celery_app import MAX_DELIVERIES
from app.transcription.lease import lease_key

UPLOADS = settings.minio_bucket_uploads
TRANSCRIPTS = settings.minio_bucket_transcripts
_RECORDING = b"RIFF-fake-recording"


def _job(job_id) -> Job:
    with SyncSessionLocal() as db:
        return db.get(Job, uuid.UUID(str(job_id)))


def _set_job(job_id, **values) -> None:
    with SyncSessionLocal() as db:
        db.execute(update(Job).where(Job.id == uuid.UUID(str(job_id))).values(**values))
        db.commit()


def _artifacts(job_id) -> list[tuple[str, str, int]]:
    with SyncSessionLocal() as db:
        rows = db.execute(
            select(TranscriptArtifact).where(TranscriptArtifact.job_id == uuid.UUID(str(job_id)))
        ).scalars()
        return sorted((a.kind.value, a.object_key, a.bytes) for a in rows)


def _worker_keys(job_id: str) -> int:
    """How many of the job's control keys (delivery counter, cancel flag, lease) exist."""
    return sync_control_redis().exists(
        f"deliv:{job_id}", f"{CANCEL_PREFIX}{job_id}", lease_key(job_id)
    )


@pytest.fixture
def worker(monkeypatch, tmp_path, fake_minio):
    """The task's surroundings. Real: database, Redis, run lease, writers (txt).
    Fake: the storage download and upload, ffprobe, the WhisperX pipeline."""
    w = SimpleNamespace(
        job_id=None,
        tmpdir=tmp_path / "worker-tmp",
        downloads=[],
        download_errors=[],  # raised by the next downloads, in order
        sleeps=[],
        probed=[],
        on_probe=None,  # callback(job_id) while the copy is being validated
        on_pipeline=None,  # callback(job_id) while the pipeline runs, between two stages
        pipeline_calls=[],
        pipeline_error=None,
        seen={},
    )
    w.tmpdir.mkdir()
    monkeypatch.setenv("TMPDIR", str(w.tmpdir))

    def _fget(bucket, key, dest, max_bytes):
        w.downloads.append((bucket, key, max_bytes))
        if w.download_errors:
            raise w.download_errors.pop(0)
        with open(dest, "wb") as fh:
            fh.write(_RECORDING)
        return len(_RECORDING)

    def _put(bucket, key, data, content_type="application/octet-stream"):
        fake_minio.put_object(bucket, key, data)
        return len(data)

    monkeypatch.setattr(minio_client, "fget_capped", _fget)
    monkeypatch.setattr(minio_client, "put_bytes", _put)
    monkeypatch.setattr(tasks, "time", SimpleNamespace(sleep=w.sleeps.append))

    def _probe(path):
        with open(path, "rb") as fh:
            w.probed.append((path, fh.read()))
        if w.on_probe is not None:
            w.on_probe(w.job_id)
        return 12.5

    monkeypatch.setattr(tasks.validate, "probe_duration", _probe)

    def _pipeline(path, params, *, progress, cancel):
        job = _job(w.job_id)
        w.pipeline_calls.append((path, params))
        w.seen["start"] = (job.status, job.stage, job.progress)
        w.seen["deliveries"] = sync_control_redis().get(f"deliv:{w.job_id}")
        w.seen["lease_held"] = bool(sync_control_redis().exists(lease_key(w.job_id)))
        progress(20, "transcribe")
        job = _job(w.job_id)
        w.seen["after_progress"] = (job.stage, job.progress)
        if w.on_pipeline is not None:
            w.on_pipeline(w.job_id)
        # Like pipeline.run: asks the task's callback between two stages and stops.
        w.seen["cancel"] = cancel()
        if w.seen["cancel"]:
            raise tasks.pipeline.Cancelled()
        if w.pipeline_error is not None:
            raise w.pipeline_error
        segments = [{"start": 1.0, "end": 2.0, "text": " Hallo Welt", "speaker": "SPEAKER_00"}]
        return {"language": "de", "segments": segments}, "de"

    monkeypatch.setattr(tasks.pipeline, "run", _pipeline)

    # write_and_upload imports whisperx.utils; .txt is rendered without a WhisperX writer.
    def _no_writer(fmt, outdir):
        pytest.fail(f"no WhisperX writer expected for {fmt}")

    utils = types.ModuleType("whisperx.utils")
    utils.get_writer = _no_writer
    monkeypatch.setitem(sys.modules, "whisperx", types.ModuleType("whisperx"))
    monkeypatch.setitem(sys.modules, "whisperx.utils", utils)
    return w


@pytest.fixture
def queued_job(create_user, create_job, worker):
    user = create_user()
    job = create_job(user, status=JobStatus.queued)
    worker.job_id = job.id_str
    return SimpleNamespace(user=user, job=job)


# ---- a whole run ----------------------------------------------------------------------
def test_job_runs_from_queued_to_succeeded(queued_job, worker, fake_minio):
    user, job = queued_job.user, queued_job.job

    assert tasks.transcribe.run(job.id_str) == "succeeded"

    # Downloaded with the size cap, validated and transcribed from the same copy.
    assert worker.downloads == [(UPLOADS, job.input_key, settings.max_upload_bytes)]
    [(copy, data)] = worker.probed
    assert data == _RECORDING
    assert copy.startswith(str(worker.tmpdir)) and copy.endswith(".wav")
    assert worker.pipeline_calls == [(copy, _job(job.id).params)]
    # While it ran: running, the validation stage recorded, the delivery counted, the
    # lease held; the pipeline's progress lands in the job row.
    assert worker.seen == {
        "start": (JobStatus.running, "validate", 10),
        "deliveries": "1",
        "lease_held": True,
        "after_progress": ("transcribe", 20),
        "cancel": False,
    }

    row = _job(job.id)
    key = f"transcripts/{user.id}/{job.id}/result.txt"
    transcript = b"[00:01] SPEAKER_00: Hallo Welt\n"
    assert (row.status, row.stage, row.progress, row.error) == (
        JobStatus.succeeded,
        "done",
        100,
        None,
    )
    assert row.started_at is not None and row.finished_at >= row.started_at
    assert row.detected_language == "de"
    assert row.output_keys == {"txt": key}
    assert _artifacts(job.id) == [("txt", key, len(transcript))]
    assert fake_minio.objects[(TRANSCRIPTS, key)] == transcript
    # Nothing of the job is left on the worker: keys, lease and the recording's copy.
    assert _worker_keys(job.id_str) == 0
    assert list(worker.tmpdir.iterdir()) == []


def test_missing_job_is_skipped_without_counting_a_delivery(worker):
    job_id = str(uuid.uuid4())
    assert tasks.transcribe.run(job_id) == "skipped"
    assert worker.downloads == []
    assert _worker_keys(job_id) == 0


# ---- the ends of a job ----------------------------------------------------------------
def test_cancel_during_validation_ends_the_job_before_the_pipeline(queued_job, worker):
    job = queued_job.job
    worker.on_probe = request_cancel_sync  # the owner clicks "cancel" meanwhile

    assert tasks.transcribe.run(job.id_str) == "canceled"

    assert worker.pipeline_calls == []
    row = _job(job.id)
    assert (row.status, row.stage, row.error) == (JobStatus.canceled, "canceled", None)
    assert row.finished_at is not None
    assert _artifacts(job.id) == []
    assert _worker_keys(job.id_str) == 0  # the cancel flag is consumed
    assert list(worker.tmpdir.iterdir()) == []


def test_cancel_while_the_pipeline_runs_ends_the_job_between_stages(queued_job, worker, fake_minio):
    job = queued_job.job
    worker.on_pipeline = request_cancel_sync  # the owner clicks "cancel" while it transcribes

    assert tasks.transcribe.run(job.id_str) == "canceled"

    # The callback the task hands the pipeline sees this job's cancel flag.
    assert worker.seen["cancel"] is True
    row = _job(job.id)
    assert (row.status, row.stage, row.error) == (JobStatus.canceled, "canceled", None)
    assert row.finished_at is not None
    assert row.output_keys is None
    assert _artifacts(job.id) == []
    assert fake_minio.keys(TRANSCRIPTS) == []
    assert _worker_keys(job.id_str) == 0  # the cancel flag is consumed
    assert list(worker.tmpdir.iterdir()) == []


@pytest.mark.parametrize(
    "params",
    [{"model": "tiny"}, {"model": "tiny", "output_formats": []}],
    ids=["no-formats", "empty-formats"],
)
def test_job_without_output_formats_gets_a_json_transcript(
    create_user, create_job, worker, fake_minio, monkeypatch, params
):
    user = create_user()
    job = create_job(user, status=JobStatus.queued, params=params)
    worker.job_id = job.id_str
    asked: list[str] = []

    def _get_writer(fmt, outdir):  # WhisperX's writer: <stem>.<fmt> in outdir
        asked.append(fmt)

        def _write(result, audio_path, options):
            stem = os.path.splitext(os.path.basename(audio_path))[0]
            with open(os.path.join(outdir, f"{stem}.{fmt}"), "w", encoding="utf-8") as fh:
                json.dump(result, fh)

        return _write

    monkeypatch.setattr(sys.modules["whisperx.utils"], "get_writer", _get_writer)

    assert tasks.transcribe.run(job.id_str) == "succeeded"

    key = f"transcripts/{user.id}/{job.id}/result.json"
    assert asked == ["json"]
    assert _job(job.id).output_keys == {"json": key}
    data = fake_minio.objects[(TRANSCRIPTS, key)]
    assert json.loads(data)["segments"][0]["text"] == " Hallo Welt"
    assert _artifacts(job.id) == [("json", key, len(data))]


def test_upload_over_the_size_cap_fails_without_a_retry(queued_job, worker):
    job = queued_job.job
    worker.download_errors = [minio_client.ObjectTooLarge("object exceeds 5 bytes")]

    assert tasks.transcribe.run(job.id_str) == "failed"

    assert len(worker.downloads) == 1 and worker.sleeps == []
    row = _job(job.id)
    assert (row.status, row.stage) == (JobStatus.failed, "failed")
    assert row.error == "Datei überschreitet das Größenlimit."
    assert worker.probed == []
    assert list(worker.tmpdir.iterdir()) == []


def test_storage_outage_is_retried_with_backoff_then_fails(queued_job, worker):
    job = queued_job.job
    worker.download_errors = [ConnectionError("minio:9000 refused")] * 3

    assert tasks.transcribe.run(job.id_str) == "failed"

    assert len(worker.downloads) == 3
    assert worker.sleeps == [2, 4, 6]
    row = _job(job.id)
    # The owner sees the fixed text, never the endpoint from the exception.
    assert row.error == tasks._ERR_STORAGE
    assert "minio" not in row.error
    assert list(worker.tmpdir.iterdir()) == []


def test_transient_download_error_is_retried_and_the_job_succeeds(queued_job, worker):
    worker.download_errors = [ConnectionError("reset by peer")]
    assert tasks.transcribe.run(queued_job.job.id_str) == "succeeded"
    assert len(worker.downloads) == 2 and worker.sleeps == [2]


def test_soft_time_limit_fails_the_job_with_a_fixed_text(queued_job, worker):
    job = queued_job.job
    worker.pipeline_error = SoftTimeLimitExceeded()

    assert tasks.transcribe.run(job.id_str) == "failed"

    row = _job(job.id)
    assert (row.status, row.stage, row.error) == (
        JobStatus.failed,
        "failed",
        "Zeitlimit überschritten.",
    )
    assert _artifacts(job.id) == []
    assert _worker_keys(job.id_str) == 0
    assert list(worker.tmpdir.iterdir()) == []


# ---- delivery counter (poison-pill guard) -------------------------------------------
def test_first_delivery_starts_the_job_and_counts_for_a_day(create_user, create_job):
    user = create_user()
    job = create_job(user, status=JobStatus.queued, params={"model": "tiny", "diarize": False})
    _set_job(job.id, error="from an earlier attempt", progress=40)

    began = tasks._begin(job.id_str)

    assert began == {
        "params": {"model": "tiny", "diarize": False},
        "user_id": str(user.id),
        "input_key": job.input_key,
    }
    row = _job(job.id)
    assert (row.status, row.stage, row.progress, row.error) == (
        JobStatus.running,
        "download",
        5,
        None,
    )
    assert row.started_at is not None and row.finished_at is None
    r = sync_control_redis()
    assert r.get(f"deliv:{job.id_str}") == "1"
    assert 86400 - 5 <= r.ttl(f"deliv:{job.id_str}") <= 86400


def test_redelivery_counts_on_without_extending_the_deadline(create_user, create_job):
    user = create_user()
    job = create_job(user, status=JobStatus.queued)
    r = sync_control_redis()
    r.set(f"deliv:{job.id_str}", 1, ex=600)  # first delivery ten minutes before expiry

    assert tasks._begin(job.id_str) is not None

    assert r.get(f"deliv:{job.id_str}") == "2"
    assert r.ttl(f"deliv:{job.id_str}") <= 600
    assert _job(job.id).status == JobStatus.running


def test_last_allowed_delivery_still_runs_the_job(create_user, create_job):
    # E.g. a third delivery after two broker reconnects.
    user = create_user()
    job = create_job(user, status=JobStatus.queued)
    r = sync_control_redis()
    r.set(f"deliv:{job.id_str}", MAX_DELIVERIES - 1, ex=600)

    assert tasks._begin(job.id_str) is not None

    assert r.get(f"deliv:{job.id_str}") == str(MAX_DELIVERIES)
    row = _job(job.id)
    assert (row.status, row.stage, row.error) == (JobStatus.running, "download", None)


def test_delivery_after_the_last_allowed_one_fails_the_job(create_user, create_job):
    # A job whose worker keeps dying (segfault, OOM kill) must not loop forever.
    user = create_user()
    job = create_job(user, status=JobStatus.queued)
    r = sync_control_redis()
    r.set(f"deliv:{job.id_str}", MAX_DELIVERIES, ex=600)

    assert tasks._begin(job.id_str) is None

    assert r.get(f"deliv:{job.id_str}") == str(MAX_DELIVERIES + 1)
    row = _job(job.id)
    assert (row.status, row.stage, row.error) == (
        JobStatus.failed,
        "failed",
        "Job wiederholt abgebrochen (möglicher Worker-Absturz).",
    )
    assert row.started_at is None and row.finished_at is not None


def test_job_runs_when_the_delivery_counter_is_unavailable(create_user, create_job, monkeypatch):
    class _DownRedis:
        def incr(self, key):
            raise ConnectionError("redis unreachable")

    monkeypatch.setattr(tasks, "sync_control_redis", lambda: _DownRedis())
    user = create_user()
    job = create_job(user, status=JobStatus.queued)

    assert tasks._begin(job.id_str) is not None  # fail open: counted as the first delivery
    assert _job(job.id).status == JobStatus.running


# ---- recording the end ------------------------------------------------------------------
def test_success_replaces_artifacts_of_an_earlier_run(create_user, create_job):
    user = create_user()
    old = f"transcripts/{user.id}/old/result.json"
    job = create_job(user, status=JobStatus.running, artifacts=[("json", old, 3)])
    produced = [
        ("txt", f"transcripts/{user.id}/{job.id}/result.txt", 5),
        ("srt", f"transcripts/{user.id}/{job.id}/result.srt", 7),
    ]

    assert tasks._finalize_success(job.id_str, "de-x-a-very-long-tag", produced) is True

    assert _artifacts(job.id) == sorted(produced)
    row = _job(job.id)
    assert row.output_keys == {kind: key for kind, key, _ in produced}
    assert row.detected_language == "de-x-a-very-long"  # the column holds 16 characters


@pytest.mark.parametrize("language", [None, ""])
def test_success_without_a_language_stores_none(create_user, create_job, language):
    user = create_user()
    job = create_job(user, status=JobStatus.running)
    assert tasks._finalize_success(job.id_str, language, []) is True
    row = _job(job.id)
    assert row.status == JobStatus.succeeded and row.detected_language is None
    assert row.output_keys == {}


def test_end_of_a_deleted_job_is_a_no_op(create_user, create_job, monkeypatch):
    # The job was deleted while it ran: its id matches no row any more.
    other = create_job(create_user(), status=JobStatus.running)
    _set_job(other.id, progress=30, stage="transcribe")
    purged: list = []
    monkeypatch.setattr(tasks, "_purge_media", purged.append)

    tasks._finalize(str(uuid.uuid4()), JobStatus.failed, "x")
    tasks._update(str(uuid.uuid4()), progress=50, stage="align")

    assert purged == []
    row = _job(other.id)  # no other job is touched
    assert (row.status, row.stage, row.progress, row.error, row.finished_at) == (
        JobStatus.running,
        "transcribe",
        30,
        None,
        None,
    )


# ---- completion e-mail ----------------------------------------------------------------
@pytest.fixture
def mails(monkeypatch) -> list[tuple]:
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    monkeypatch.setattr(settings, "notify_min_seconds", 120)
    sent: list[tuple] = []
    monkeypatch.setattr(
        tasks, "send_job_done_email", lambda to, **kw: sent.append((to, kw["status"], kw))
    )
    return sent


def _running_job(create_user, create_job, *, ran_for: timedelta, original_filename="talk.m4a"):
    user = create_user()
    job = create_job(user, status=JobStatus.running, original_filename=original_filename)
    _set_job(job.id, started_at=datetime.now(UTC) - ran_for)
    return user, job


def test_long_job_mails_its_owner_on_success(create_user, create_job, mails):
    user, job = _running_job(create_user, create_job, ran_for=timedelta(minutes=30))
    tasks._finalize_success(job.id_str, "de", [])
    assert mails == [
        (
            user.email,
            "succeeded",
            {"job_id": job.id_str, "filename": "talk.m4a", "status": "succeeded"},
        )
    ]


def test_long_job_mails_its_owner_on_failure(create_user, create_job, mails):
    user, job = _running_job(create_user, create_job, ran_for=timedelta(minutes=30))
    tasks._finalize(job.id_str, JobStatus.failed, tasks._ERR_INTERNAL)
    assert [(to, status) for to, status, _ in mails] == [(user.email, "failed")]


def test_short_job_sends_no_mail(create_user, create_job, mails):
    # The owner is probably still watching the page.
    _, job = _running_job(create_user, create_job, ran_for=timedelta(seconds=30))
    tasks._finalize_success(job.id_str, "de", [])
    assert mails == []


@pytest.mark.parametrize(("offset", "mailed"), [(0, True), (-1, False)], ids=["at", "below"])
def test_mail_needs_a_run_of_at_least_notify_min_seconds(
    create_user, create_job, mails, monkeypatch, offset, mailed
):
    user, job = _running_job(create_user, create_job, ran_for=timedelta(0))
    started = _job(job.id).started_at
    ran = timedelta(seconds=settings.notify_min_seconds + offset)
    monkeypatch.setattr(tasks, "_now", lambda: started + ran)

    tasks._finalize_success(job.id_str, "de", [])

    assert _job(job.id).finished_at - started == ran
    assert [to for to, _, _ in mails] == ([user.email] if mailed else [])


def test_canceled_job_sends_no_mail(create_user, create_job, mails):
    _, job = _running_job(create_user, create_job, ran_for=timedelta(minutes=30))
    tasks._finalize(job.id_str, JobStatus.canceled)
    assert mails == []


def test_account_without_an_address_gets_no_mail(create_user, create_job, mails):
    user, job = _running_job(create_user, create_job, ran_for=timedelta(minutes=30))
    with SyncSessionLocal() as db:
        db.execute(update(User).where(User.id == user.id).values(email=""))
        db.commit()
    tasks._finalize_success(job.id_str, "de", [])
    assert mails == []


def test_no_mail_while_notifications_are_off(create_user, create_job, mails, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "")
    _, job = _running_job(create_user, create_job, ran_for=timedelta(minutes=30))
    tasks._finalize_success(job.id_str, "de", [])
    assert mails == []

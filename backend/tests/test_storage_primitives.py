"""Strict storage primitives (app/storage/minio_client.py): deletion that raises
instead of swallowing errors, retries of transient failures, idempotency (missing
objects count as deleted), a guard against deleting whole buckets, listing by
age, and the lifecycle rule Skriptor owns. Driven against a fake minio-py client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from minio.commonconfig import Filter
from minio.datatypes import Object
from minio.deleteobjects import DeleteError
from minio.error import S3Error
from minio.lifecycleconfig import Expiration, LifecycleConfig, Rule

from app.storage import minio_client as mc

pytestmark = pytest.mark.unit

# The module functions as written; the autouse fake_minio fixture replaces some
# of them with in-memory fakes for the integration tests.
_REAL = {
    name: getattr(mc, name)
    for name in (
        "remove_prefix_strict",
        "remove_object",
        "iter_objects",
        "get_lifecycle_status",
        "reconcile_lifecycle",
        "object_exists",
        "open_object",
        "presigned_get",
        "ensure_buckets",
    )
}
_T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _s3(code: str) -> S3Error:
    return S3Error(
        response=None, code=code, message="test", resource=None, request_id=None, host_id=None
    )


class FakeClient:
    """Just enough of minio.Minio for the strict helpers."""

    def __init__(self) -> None:
        self.objects: dict[str, datetime | None] = {}
        self.list_errors: list[Exception] = []  # raised by the next list calls
        self.fail_listing_after: int | None = None  # raise once after N objects
        self.delete_errors: list[list[DeleteError]] = []  # per remove_objects call
        self.remove_object_errors: list[Exception] = []
        self.appear_on_delete: list[str] = []  # written "concurrently" by each delete
        self.lifecycle: LifecycleConfig | None = None
        self.lifecycle_error: Exception | None = None
        self.calls: list[str] = []

    def list_objects(self, bucket, prefix=None, recursive=False, start_after=None):
        self.calls.append("list")
        if self.list_errors:
            raise self.list_errors.pop(0)
        for n, key in enumerate(k for k in sorted(self.objects) if k > (start_after or "")):
            if not key.startswith(prefix or ""):
                continue
            if self.fail_listing_after is not None and n >= self.fail_listing_after:
                self.fail_listing_after = None
                raise _s3("InternalError")
            yield Object(bucket, key, last_modified=self.objects[key], size=10)

    def remove_objects(self, bucket, delete_object_list):
        self.calls.append("remove_objects")
        names = [d.name for d in delete_object_list]
        errors = self.delete_errors.pop(0) if self.delete_errors else []
        failed = {e.name for e in errors if e.code != "NoSuchKey"}
        for name in names:
            if name not in failed:
                self.objects.pop(name, None)
        for key in self.appear_on_delete:
            self.objects[key] = _T0
        return iter(errors)

    def remove_object(self, bucket, key):
        self.calls.append("remove_object")
        if self.remove_object_errors:
            raise self.remove_object_errors.pop(0)
        if key not in self.objects:
            raise _s3("NoSuchKey")
        del self.objects[key]

    def stat_object(self, bucket, key):
        self.calls.append("stat")
        if self.remove_object_errors:
            raise self.remove_object_errors.pop(0)
        if key not in self.objects:
            raise _s3("NoSuchKey")
        return Object(bucket, key, size=10)

    def get_object(self, bucket, key):
        if key not in self.objects:
            raise _s3("NoSuchKey")
        return "response"

    def get_bucket_lifecycle(self, bucket):
        if self.lifecycle_error is not None:
            raise self.lifecycle_error
        return self.lifecycle

    def set_bucket_lifecycle(self, bucket, config):
        self.calls.append("set_lifecycle")
        self.lifecycle = config

    def delete_bucket_lifecycle(self, bucket):
        self.calls.append("delete_lifecycle")
        self.lifecycle = None


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    for name, fn in _REAL.items():
        monkeypatch.setattr(mc, name, fn)
    monkeypatch.setattr(mc, "internal_client", lambda: fake)
    monkeypatch.setattr(mc, "_BACKOFF_SECONDS", 0)
    return fake


# ---- remove_prefix_strict ---------------------------------------------------------
def test_removes_everything_under_the_prefix_and_nothing_else(client):
    client.objects = {
        "uploads/u1/a/source.wav": _T0,
        "uploads/u1/b/source.mp3": _T0,
        "uploads/u10/c/source.wav": _T0,  # a different user whose id starts alike
        "uploads/u2/d/source.wav": _T0,
    }
    assert mc.remove_prefix_strict("uploads", "uploads/u1/") == 2
    assert sorted(client.objects) == ["uploads/u10/c/source.wav", "uploads/u2/d/source.wav"]


def test_is_idempotent_nothing_left_counts_as_done(client):
    assert mc.remove_prefix_strict("uploads", "uploads/u1/") == 0
    client.list_errors = [_s3("NoSuchBucket")]
    assert mc.remove_prefix_strict("uploads", "uploads/u1/") == 0


@pytest.mark.parametrize(
    "prefix",
    ["", "/", "uploads", "uploads/", "uploads/u1", "uploads//", "uploads/../", "transcripts/./"],
)
def test_refuses_prefixes_wider_than_one_user_or_job(client, prefix):
    client.objects = {"uploads/u1/a/source.wav": _T0}
    with pytest.raises(ValueError):
        mc.remove_prefix_strict("uploads", prefix)
    assert client.objects  # untouched


def test_retries_transient_errors(client):
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    client.list_errors = [_s3("InternalError"), OSError("connection reset")]
    assert mc.remove_prefix_strict("transcripts", "transcripts/u1/") == 1
    assert client.objects == {}


def test_raises_after_the_retries_are_used_up(client):
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    client.list_errors = [_s3("SlowDown")] * 3
    with pytest.raises(mc.StorageError):
        mc.remove_prefix_strict("transcripts", "transcripts/u1/")
    assert client.objects  # nothing was deleted


def test_permanent_errors_are_not_retried(client):
    client.list_errors = [_s3("AccessDenied")]
    with pytest.raises(mc.StorageError, match="AccessDenied"):
        mc.remove_prefix_strict("transcripts", "transcripts/u1/")
    assert client.calls == ["list"]


def test_per_object_delete_errors_are_retried_and_then_raised(client):
    client.objects = {"uploads/u1/a/source.wav": _T0, "uploads/u1/b/source.wav": _T0}
    failure = DeleteError("InternalError", "busy", "uploads/u1/b/source.wav", None)
    client.delete_errors = [[failure]]  # first call fails one object, the retry works
    assert mc.remove_prefix_strict("uploads", "uploads/u1/") == 2
    assert client.objects == {}

    client.objects = {"uploads/u1/c/source.wav": _T0}
    stuck = DeleteError("InternalError", "busy", "uploads/u1/c/source.wav", None)
    client.delete_errors = [[stuck]] * 3
    with pytest.raises(mc.StorageError):
        mc.remove_prefix_strict("uploads", "uploads/u1/")


def test_missing_objects_reported_by_the_delete_count_as_deleted(client):
    client.objects = {"uploads/u1/a/source.wav": _T0}
    gone = DeleteError("NoSuchKey", "gone", "uploads/u1/a/source.wav", None)
    client.delete_errors = [[gone]]  # deleted meanwhile by someone else
    assert mc.remove_prefix_strict("uploads", "uploads/u1/") == 1
    assert client.calls.count("remove_objects") == 1  # no retry


def test_objects_written_during_the_deletion_are_caught_by_a_second_pass(client):
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    client.appear_on_delete = ["transcripts/u1/j1/result.srt"]  # a worker uploads meanwhile
    with pytest.raises(mc.StorageError, match="keep appearing"):
        mc.remove_prefix_strict("transcripts", "transcripts/u1/")

    client.appear_on_delete = []
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    original = client.remove_objects

    def _late_upload(bucket, objs):
        result = original(bucket, objs)
        client.objects.setdefault("transcripts/u1/j1/late.vtt", _T0)
        client.remove_objects = original  # only once
        return result

    client.remove_objects = _late_upload
    assert mc.remove_prefix_strict("transcripts", "transcripts/u1/") == 2
    assert client.objects == {}


# ---- remove_object ------------------------------------------------------------------
def test_remove_object_is_idempotent_and_retries(client):
    client.objects = {"uploads/u1/a/source.wav": _T0}
    mc.remove_object("uploads", "uploads/u1/a/source.wav")
    mc.remove_object("uploads", "uploads/u1/a/source.wav")  # already gone: fine
    client.remove_object_errors = [_s3("InternalError"), _s3("NoSuchBucket")]
    mc.remove_object("uploads", "uploads/u1/a/source.wav")
    client.remove_object_errors = [_s3("AccessDenied")]
    with pytest.raises(mc.StorageError):
        mc.remove_object("uploads", "uploads/u1/a/source.wav")


# ---- iter_objects -----------------------------------------------------------------
def test_iter_objects_filters_by_age_and_skips_unknown_ages(client):
    client.objects = {
        "uploads/u1/a/source.wav": _T0 - timedelta(days=2),
        "uploads/u1/b/source.wav": _T0,  # not older than the cutoff
        "uploads/u1/c/source.wav": None,  # age unknown: never selected by age
        "uploads/u2/d/source.wav": _T0 - timedelta(days=9),
    }
    old = list(mc.iter_objects("uploads", "uploads/", older_than=_T0 - timedelta(days=1)))
    assert [o.key for o in old] == ["uploads/u1/a/source.wav", "uploads/u2/d/source.wav"]
    assert len(list(mc.iter_objects("uploads", "uploads/u1/"))) == 3


def test_iter_objects_resumes_after_a_failed_listing(client):
    client.objects = {f"uploads/u1/{n}/source.wav": _T0 for n in "abcde"}
    client.fail_listing_after = 2
    keys = [o.key for o in mc.iter_objects("uploads", "uploads/")]
    assert keys == sorted(client.objects)  # every key exactly once


def test_iter_objects_missing_bucket_and_permanent_errors(client):
    client.list_errors = [_s3("NoSuchBucket")]
    assert list(mc.iter_objects("uploads", "uploads/")) == []
    client.list_errors = [_s3("AccessDenied")]
    with pytest.raises(mc.StorageError):
        list(mc.iter_objects("uploads", "uploads/"))
    client.list_errors = [OSError("down")] * 3
    with pytest.raises(mc.StorageError):
        list(mc.iter_objects("uploads", "uploads/"))


# ---- lifecycle ------------------------------------------------------------------------
def test_lifecycle_rules_are_prefix_scoped_with_our_ids():
    config = mc.lifecycle_config({"uploads/": 10})
    (rule,) = config.rules
    assert rule.rule_id == "skriptor-retention-uploads"
    assert rule.rule_filter.prefix == "uploads/"
    assert rule.expiration.days == 10
    assert mc.lifecycle_state(config, {"uploads/": 10}) == "ok"
    with pytest.raises(ValueError):
        mc.lifecycle_config({"uploads/": 0})
    with pytest.raises(ValueError):
        mc.lifecycle_config({})


def test_lifecycle_state_detects_missing_and_drift():
    ours = mc.lifecycle_config({"transcripts/": 37})
    assert mc.lifecycle_state(None, {"transcripts/": 37}) == "missing"
    assert mc.lifecycle_state(ours, {"transcripts/": 30}) == "drift"  # other period
    assert mc.lifecycle_state(ours, {"uploads/": 37}) == "drift"  # other prefix
    assert mc.lifecycle_state(ours, {}) == "drift"  # should be gone
    assert mc.lifecycle_state(None, {}) == "ok"
    # A rule added by hand (e.g. the former minio-init 30-day rule) is drift.
    by_hand = LifecycleConfig(
        [
            Rule(
                "Enabled",
                rule_filter=Filter(prefix=""),
                rule_id="abc123",
                expiration=Expiration(days=30),
            )
        ]
    )
    assert mc.lifecycle_state(by_hand, {"transcripts/": 37}) == "drift"
    assert mc.lifecycle_state(by_hand, {}) == "drift"
    two = LifecycleConfig([*ours.rules, *by_hand.rules])
    assert mc.lifecycle_state(two, {"transcripts/": 37}) == "drift"


def test_one_bucket_can_hold_both_areas():
    # MINIO_BUCKET_UPLOADS = MINIO_BUCKET_TRANSCRIPTS: one configuration, two rules.
    wanted = {"uploads/": 11, "transcripts/": 37}
    both = mc.lifecycle_config(wanted)
    assert {r.rule_id for r in both.rules} == {
        "skriptor-retention-uploads",
        "skriptor-retention-transcripts",
    }
    assert mc.lifecycle_state(both, wanted) == "ok"
    assert mc.lifecycle_state(both, {"transcripts/": 37}) == "drift"


def test_reconcile_replaces_foreign_rules_and_removes_for_none(client):
    client.lifecycle = LifecycleConfig(
        [
            Rule(
                "Enabled",
                rule_filter=Filter(prefix=""),
                rule_id="by-hand",
                expiration=Expiration(days=3),
            )
        ]
    )
    assert mc.get_lifecycle_status("uploads", {"uploads/": 10}) == "drift"
    assert mc.reconcile_lifecycle("uploads", {"uploads/": 10}) == "ok"
    assert mc.get_lifecycle_status("uploads", {"uploads/": 10}) == "ok"
    calls = list(client.calls)
    assert mc.reconcile_lifecycle("uploads", {"uploads/": 10}) == "ok"
    assert client.calls == calls  # already right: nothing written
    assert mc.reconcile_lifecycle("uploads", {}) == "ok"
    assert client.lifecycle is None
    assert client.calls[-1] == "delete_lifecycle"


# Valid lifecycle XML that minio-py 7.2 cannot parse (it raises ValueError): the
# legacy form without <Filter>, and an empty <Filter/> (aws-cli "Filter": {}).
_NS = 'xmlns="http://s3.amazonaws.com/doc/2006-03-01/"'
_UNPARSABLE_RULES = [
    f"<LifecycleConfiguration {_NS}><Rule><ID>old</ID><Prefix>uploads/</Prefix>"
    "<Status>Enabled</Status><Expiration><Days>3</Days></Expiration></Rule>"
    "</LifecycleConfiguration>",
    f"<LifecycleConfiguration {_NS}><Rule><ID>old</ID><Filter></Filter>"
    "<Status>Enabled</Status><Expiration><Days>3</Days></Expiration></Rule>"
    "</LifecycleConfiguration>",
]


@pytest.mark.parametrize("xml", _UNPARSABLE_RULES)
@pytest.mark.parametrize("wanted", [{}, {"uploads/": 10}])
def test_rules_minio_py_cannot_parse_are_replaced(client, monkeypatch, xml, wanted):
    from minio.xml import unmarshal

    def _parse(bucket):
        if client.lifecycle is None:
            return unmarshal(LifecycleConfig, xml)  # raises ValueError
        return client.lifecycle

    monkeypatch.setattr(client, "get_bucket_lifecycle", _parse)
    # Such a rule expires objects in preview and "off" too: it is drift, not a crash.
    assert mc.get_lifecycle_status("uploads", wanted) == "drift"
    assert mc.reconcile_lifecycle("uploads", wanted) == "ok"
    assert client.calls[-1] == ("set_lifecycle" if wanted else "delete_lifecycle")
    if wanted:
        assert mc.get_lifecycle_status("uploads", wanted) == "ok"


def test_lifecycle_status_error_is_reported_not_raised(client):
    client.lifecycle_error = _s3("AccessDenied")
    assert mc.get_lifecycle_status("uploads", {"uploads/": 10}) == "error"


# ---- Reading objects that may be gone (410 Gone for downloads) ----------------------
def test_object_exists_tells_gone_from_unreachable(client):
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    assert mc.object_exists("transcripts", "transcripts/u1/j1/result.txt") is True
    assert mc.object_exists("transcripts", "transcripts/u1/j1/other.txt") is False
    # Transient errors are retried; permanent ones are not "gone" but a failure.
    client.remove_object_errors = [_s3("InternalError")]
    assert mc.object_exists("transcripts", "transcripts/u1/j1/result.txt") is True
    client.remove_object_errors = [_s3("AccessDenied")]
    with pytest.raises(mc.StorageError):
        mc.object_exists("transcripts", "transcripts/u1/j1/result.txt")


def test_open_object_raises_object_gone(client):
    client.objects = {"transcripts/u1/j1/result.txt": _T0}
    assert mc.open_object("transcripts", "transcripts/u1/j1/result.txt") == "response"
    with pytest.raises(mc.ObjectGone):
        mc.open_object("transcripts", "transcripts/u1/j1/other.txt")


def test_presigned_downloads_are_not_cached_by_the_browser(monkeypatch):
    seen: dict = {}

    class _Signer:
        def presigned_get_object(self, bucket, key, expires, response_headers):
            seen.update(response_headers)
            return "https://s3.example.com/signed"

    monkeypatch.setattr(mc, "presign_client", lambda: _Signer())
    presigned_get = _REAL["presigned_get"]
    presigned_get("transcripts", "transcripts/u/j/result.txt", download_name="a.txt")
    assert seen["response-cache-control"] == "no-store"
    assert seen["response-content-disposition"] == 'attachment; filename="a.txt"'
    seen.clear()
    presigned_get("transcripts", "transcripts/u/j/result.txt")
    assert seen == {"response-cache-control": "no-store"}


# ---- ensure_buckets ---------------------------------------------------------------
class _Buckets:
    """bucket_exists and a make_bucket the app's service user may not call."""

    def __init__(self, existing, error=None):
        self.existing, self.error, self.made = set(existing), error, []

    def bucket_exists(self, bucket):
        if self.error is not None:
            raise self.error
        return bucket in self.existing

    def make_bucket(self, bucket):
        self.made.append(bucket)


class _Log:
    def __init__(self):
        self.events = []

    def error(self, event, **kw):
        self.events.append(("error", event, kw))

    def warning(self, event, **kw):
        self.events.append(("warning", event, kw))


def test_a_missing_bucket_points_to_minio_init_and_is_never_created(monkeypatch):
    # The service user may not create buckets (minio-init does): a make_bucket would
    # only fail with AccessDenied and hide the cause.
    uploads, transcripts = mc.settings.minio_bucket_uploads, mc.settings.minio_bucket_transcripts
    client, log = _Buckets({uploads}), _Log()
    monkeypatch.setattr(mc, "internal_client", lambda: client)
    monkeypatch.setattr(mc, "log", log)
    _REAL["ensure_buckets"]()
    assert client.made == []
    ((level, event, kw),) = log.events
    assert (level, event, kw["bucket"]) == ("error", "bucket_missing", transcripts)
    assert "minio-init" in kw["hint"]


def test_bucket_check_errors_are_logged_not_raised(monkeypatch):
    client, log = _Buckets(set(), error=_s3("AccessDenied")), _Log()
    monkeypatch.setattr(mc, "internal_client", lambda: client)
    monkeypatch.setattr(mc, "log", log)
    _REAL["ensure_buckets"]()
    assert [e[:2] for e in log.events] == [("warning", "bucket_check_failed")] * 2
    assert client.made == []

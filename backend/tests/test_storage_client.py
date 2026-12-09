"""Object-storage helpers the API and the worker read and write through
(app/storage/minio_client.py): the clients and where their URLs point, size checks,
whole-object reads, capped downloads that always hand the connection back, and
uploads. Driven against a fake minio-py client; presigning is offline, so the real
clients sign URLs without a network."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from minio.datatypes import Object
from minio.error import S3Error

from app.storage import minio_client as mc

pytestmark = pytest.mark.unit

# The module functions as written; the autouse fake_minio fixture replaces some of
# them with in-memory fakes for the integration tests.
_REAL = {
    name: getattr(mc, name)
    for name in (
        "presigned_put",
        "presigned_get",
        "stat_size",
        "fput",
        "open_object",
        "iter_objects",
    )
}
_T0 = datetime(2026, 11, 1, tzinfo=UTC)


def _s3(code: str) -> S3Error:
    return S3Error(
        response=None, code=code, message="test", resource=None, request_id=None, host_id=None
    )


class _Response:
    """The urllib3 response minio-py's get_object returns."""

    def __init__(self, data: bytes, *, fail_read: Exception | None = None) -> None:
        self.data = data
        self.fail_read = fail_read
        self.closed = False
        self.released = False

    def read(self) -> bytes:
        if self.fail_read is not None:
            raise self.fail_read
        return self.data

    def stream(self, amt: int):
        for i in range(0, len(self.data), 4):  # small pieces: the cap is checked per piece
            yield self.data[i : i + 4]

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


class FakeClient:
    """Just enough of minio.Minio for the read/write helpers."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.errors: list[Exception] = []  # raised by the next stat/get calls
        self.responses: list[_Response] = []
        self.calls: list[tuple] = []
        self.listing: list[Object] = []

    def _raise_injected(self) -> None:
        if self.errors:
            raise self.errors.pop(0)

    def stat_object(self, bucket, key):
        self._raise_injected()
        if key not in self.objects:
            raise _s3("NoSuchKey")
        return Object(bucket, key, size=len(self.objects[key]))

    def get_object(self, bucket, key):
        self._raise_injected()
        if key not in self.objects:
            raise _s3("NoSuchKey")
        resp = _Response(self.objects[key])
        self.responses.append(resp)
        return resp

    def fget_object(self, bucket, key, path):
        self.calls.append(("fget_object", bucket, key, path))

    def fput_object(self, bucket, key, path, content_type):
        self.calls.append(("fput_object", bucket, key, path, content_type))

    def put_object(self, bucket, key, data, length, content_type):
        self.calls.append(("put_object", bucket, key, data.read(), length, content_type))

    def list_objects(self, bucket, prefix=None, recursive=False, start_after=None):
        return iter(self.listing)


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    for name, fn in _REAL.items():
        monkeypatch.setattr(mc, name, fn)
    monkeypatch.setattr(mc, "internal_client", lambda: fake)
    return fake


@pytest.fixture
def real_clients(monkeypatch):
    """The real (cached) clients, built from the settings each test sets."""
    for name, fn in _REAL.items():
        monkeypatch.setattr(mc, name, fn)
    mc.internal_client.cache_clear()
    mc.presign_client.cache_clear()
    yield
    mc.internal_client.cache_clear()
    mc.presign_client.cache_clear()


# ---- clients and the URLs they sign ----------------------------------------------
@pytest.mark.parametrize(
    ("endpoint", "scheme", "host"),
    [
        ("https://s3.example.com", "https", "s3.example.com"),
        ("http://localhost:9000", "http", "localhost:9000"),
    ],
)
def test_browser_urls_are_signed_for_the_public_endpoint(
    monkeypatch, real_clients, endpoint, scheme, host
):
    monkeypatch.setattr(mc.settings, "minio_public_endpoint", endpoint)
    monkeypatch.setattr(mc.settings, "minio_endpoint_internal", "minio:9000")
    assert mc._public_host() == (host, scheme == "https")

    put = urlsplit(mc.presigned_put("uploads", "uploads/u/p/source.wav"))
    assert (put.scheme, put.netloc, put.path) == (scheme, host, "/uploads/uploads/u/p/source.wav")
    query = parse_qs(put.query)
    assert query["X-Amz-Expires"] == [str(mc.settings.upload_url_ttl)]
    # Signed for the configured region: no bucket-location lookup over the network.
    access_key, _date, region, service, _ = query["X-Amz-Credential"][0].split("/")
    assert (access_key, region, service) == (
        mc.settings.minio_access_key,
        mc.settings.minio_region,
        "s3",
    )
    # An explicit lifetime wins over the setting.
    assert parse_qs(urlsplit(mc.presigned_put("uploads", "k", expires=60)).query)[
        "X-Amz-Expires"
    ] == ["60"]

    get = urlsplit(
        mc.presigned_get("transcripts", "transcripts/u/j/out.txt", download_name="a.txt")
    )
    assert (get.scheme, get.netloc) == (scheme, host)
    assert parse_qs(get.query)["X-Amz-Expires"] == [str(mc.settings.download_url_ttl)]
    # The same client for every signature (one connection pool per process).
    assert mc.presign_client() is mc.presign_client()


@pytest.mark.parametrize(
    ("download_name", "filename"),
    [
        # The name comes from the user's original filename: no header injection.
        ('a"\r\nSet-Cookie: x=1;.txt', "a_Set-Cookie_ x_1_.txt"),
        ("Grüße 2026.srt", "Gr__e 2026.srt"),
        ("x" * 300 + ".txt", "x" * 200),
        ("\r\n", "transcript"),
    ],
    ids=["header-injection", "non-ascii", "overlong", "nothing-left"],
)
def test_the_download_name_becomes_a_safe_attachment_filename(
    monkeypatch, real_clients, download_name, filename
):
    monkeypatch.setattr(mc.settings, "minio_public_endpoint", "https://s3.example.com")
    url = mc.presigned_get("transcripts", "transcripts/u/j/out.txt", download_name=download_name)
    query = parse_qs(urlsplit(url).query)
    assert query["response-content-disposition"] == [f'attachment; filename="{filename}"']
    # Not kept in the browser's disk cache past the transcript's deletion.
    assert query["response-cache-control"] == ["no-store"]


def test_a_url_without_a_download_name_is_not_an_attachment(monkeypatch, real_clients):
    monkeypatch.setattr(mc.settings, "minio_public_endpoint", "https://s3.example.com")
    query = parse_qs(urlsplit(mc.presigned_get("transcripts", "transcripts/u/j/out.txt")).query)
    assert "response-content-disposition" not in query
    assert query["response-cache-control"] == ["no-store"]


@pytest.mark.parametrize("secure", [False, True])
def test_server_side_client_talks_to_the_internal_endpoint(monkeypatch, real_clients, secure):
    monkeypatch.setattr(mc.settings, "minio_public_endpoint", "https://s3.example.com")
    monkeypatch.setattr(mc.settings, "minio_endpoint_internal", "minio:9000")
    monkeypatch.setattr(mc.settings, "minio_secure_internal", secure)
    client = mc.internal_client()
    assert client is mc.internal_client()
    # Signing is offline: the URL shows where the client sends its requests.
    url = urlsplit(client.presigned_get_object("uploads", "k"))
    assert (url.scheme, url.netloc) == ("https" if secure else "http", "minio:9000")
    assert mc.presign_client() is not client


# ---- stat_size ---------------------------------------------------------------------
def test_stat_size_is_the_size_or_none_when_the_object_is_missing(client):
    client.objects = {"uploads/u/p/source.wav": b"x" * 2048}
    assert mc.stat_size("uploads", "uploads/u/p/source.wav") == 2048
    assert mc.stat_size("uploads", "uploads/u/p/other.wav") is None
    # Other storage errors (access denied, unavailable) are deliberately not pinned:
    # stat_size reports them as a missing upload too (400 at POST /api/jobs), while
    # object_exists raises StorageError (503). Which one is meant is still open.


# ---- get_bytes ---------------------------------------------------------------------
def test_get_bytes_reads_the_object_and_returns_the_connection(client):
    client.objects = {"transcripts/u/j/out.json": b'{"segments": []}'}
    assert mc.get_bytes("transcripts", "transcripts/u/j/out.json") == b'{"segments": []}'
    (resp,) = client.responses
    assert resp.closed and resp.released


def test_get_bytes_returns_the_connection_when_the_read_fails(client, monkeypatch):
    broken = _Response(b"", fail_read=OSError("connection reset"))
    monkeypatch.setattr(client, "get_object", lambda bucket, key: broken)
    with pytest.raises(OSError, match="connection reset"):
        mc.get_bytes("transcripts", "transcripts/u/j/out.json")
    assert broken.closed and broken.released


# ---- fget / fget_capped ------------------------------------------------------------
def test_fget_downloads_to_the_given_path(client, tmp_path):
    dest = str(tmp_path / "in.wav")
    mc.fget("uploads", "uploads/u/p/source.wav", dest)
    assert client.calls == [("fget_object", "uploads", "uploads/u/p/source.wav", dest)]


@pytest.mark.parametrize("size", [0, 10, 12])
def test_fget_capped_writes_objects_up_to_the_cap(client, tmp_path, size):
    data = bytes(range(size))
    client.objects = {"uploads/u/p/source.wav": data}
    dest = tmp_path / "in.wav"
    assert mc.fget_capped("uploads", "uploads/u/p/source.wav", str(dest), max_bytes=12) == size
    assert dest.read_bytes() == data
    (resp,) = client.responses
    assert resp.closed and resp.released


def test_fget_capped_stops_at_the_first_piece_past_the_cap(client, tmp_path):
    # A re-upload after the API's size check: the worker must not take it.
    client.objects = {"uploads/u/p/source.wav": b"a" * 4 + b"b" * 4 + b"c" * 4 + b"d" * 4}
    dest = tmp_path / "in.wav"
    with pytest.raises(mc.ObjectTooLarge, match="exceeds 10 bytes"):
        mc.fget_capped("uploads", "uploads/u/p/source.wav", str(dest), max_bytes=10)
    # Nothing past the cap reached the disk; the connection went back to the pool.
    assert dest.read_bytes() == b"aaaabbbb"
    (resp,) = client.responses
    assert resp.closed and resp.released


def test_fget_capped_missing_object_raises_the_storage_error(client, tmp_path):
    with pytest.raises(S3Error):
        mc.fget_capped("uploads", "uploads/u/p/gone.wav", str(tmp_path / "x"), max_bytes=10)
    assert not (tmp_path / "x").exists()


# ---- fput / put_bytes ---------------------------------------------------------------
def test_fput_uploads_the_file_with_its_content_type(client, tmp_path):
    src = str(tmp_path / "blob")
    mc.fput("uploads", "uploads/u/p/source.wav", src)
    mc.fput("transcripts", "transcripts/u/j/out.vtt", src, content_type="text/vtt")
    assert client.calls == [
        ("fput_object", "uploads", "uploads/u/p/source.wav", src, "application/octet-stream"),
        ("fput_object", "transcripts", "transcripts/u/j/out.vtt", src, "text/vtt"),
    ]


def test_put_bytes_uploads_the_data_with_its_length(client):
    data = "Grüße\n".encode()
    assert mc.put_bytes("transcripts", "transcripts/u/j/out.txt", data, "text/plain") == len(data)
    assert mc.put_bytes("transcripts", "transcripts/u/j/empty.json", b"") == 0
    assert client.calls == [
        ("put_object", "transcripts", "transcripts/u/j/out.txt", data, len(data), "text/plain"),
        (
            "put_object",
            "transcripts",
            "transcripts/u/j/empty.json",
            b"",
            0,
            "application/octet-stream",
        ),
    ]


# ---- open_object -----------------------------------------------------------------
@pytest.mark.parametrize("code", ["NoSuchKey", "NoSuchBucket"])
def test_open_object_reports_a_missing_object_or_bucket_as_gone(client, code):
    client.objects = {"transcripts/u/j/out.txt": b"x"}
    client.errors = [_s3(code)]
    with pytest.raises(mc.ObjectGone):
        mc.open_object("transcripts", "transcripts/u/j/out.txt")


def test_open_object_passes_other_storage_errors_on(client):
    # Access denied is not "gone": the caller must not answer 410 for it.
    client.objects = {"transcripts/u/j/out.txt": b"x"}
    client.errors = [_s3("AccessDenied")]
    with pytest.raises(S3Error) as exc:
        mc.open_object("transcripts", "transcripts/u/j/out.txt")
    assert exc.value.code == "AccessDenied"


# ---- iter_objects ------------------------------------------------------------------
def test_iter_objects_skips_folder_markers_and_nameless_entries(client):
    client.listing = [
        Object("uploads", "uploads/u1/", last_modified=_T0, size=0),  # a "folder"
        Object("uploads", None, last_modified=_T0, size=0),
        Object("uploads", "uploads/u1/a/source.wav", last_modified=_T0, size=7),
        Object("uploads", "uploads/u1/b/source.wav", last_modified=None, size=None),
    ]
    assert list(mc.iter_objects("uploads", "uploads/u1/")) == [
        mc.StoredObject("uploads/u1/a/source.wav", 7, _T0),
        mc.StoredObject("uploads/u1/b/source.wav", 0, None),
    ]

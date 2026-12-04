"""Storage proxy mode (STORAGE_PROXY_MODE, used by subpath installs): uploads and
downloads go through the API (PUT /api/uploads/blob, GET /api/jobs/{id}/artifact/{kind})
instead of presigned MinIO URLs."""

from __future__ import annotations

import uuid
from urllib.parse import quote

import pytest
import redis
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.models import AppRole, JobStatus
from tests.fakes import handle_path

pytestmark = pytest.mark.asyncio

HOST = "http://testserver"
TRANSCRIPTS = settings.minio_bucket_transcripts
CONTENT = b"hello world"


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setattr(settings, "storage_proxy_mode", True)


def _finished_job(create_job, fake_minio, user, original_filename="audio.wav"):
    """A succeeded job with a txt and an srt transcript in (fake) object storage."""
    keys = {kind: f"transcripts/{user.id}/{uuid.uuid4()}/out.{kind}" for kind in ("txt", "srt")}
    for key in keys.values():
        fake_minio.set_object(TRANSCRIPTS, key, CONTENT)
        fake_minio.set_size(TRANSCRIPTS, key, len(CONTENT))
    job = create_job(
        user,
        status=JobStatus.succeeded,
        original_filename=original_filename,
        artifacts=[(kind, key, len(CONTENT)) for kind, key in keys.items()],
    )
    return job, keys


async def _upload_url(client, csrf_headers) -> str:
    r = await client.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf_headers(client))
    assert r.status_code == 200, r.text
    return r.json()["upload_url"]


# ---- Without proxy mode ----------------------------------------------------
async def test_proxy_routes_are_off_without_proxy_mode(
    client, create_user, create_job, login, csrf_headers, fake_minio
):
    user = create_user()
    job, _ = _finished_job(create_job, fake_minio, user)
    await login(client, user)
    key = f"uploads/{user.id}/{uuid.uuid4()}/source.wav"
    r = await client.put(
        "/api/uploads/blob", params={"key": key}, content=b"x", headers=csrf_headers(client)
    )
    assert (r.status_code, r.json()["detail"]) == (404, "Nicht aktiv")
    r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
    assert (r.status_code, r.json()["detail"]) == (404, "Nicht aktiv")
    assert fake_minio.fput_calls == []
    assert fake_minio.opened == []


@pytest.mark.parametrize("proxy_mode", [True, False], ids=["proxy", "presigned"])
async def test_download_link_follows_the_storage_mode(
    client, create_user, create_job, login, fake_minio, monkeypatch, proxy_mode
):
    monkeypatch.setattr(settings, "storage_proxy_mode", proxy_mode)
    user = create_user()
    job, keys = _finished_job(create_job, fake_minio, user, original_filename="Interview.mp3")
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}/download/srt")
    assert r.status_code == 200, r.text
    if proxy_mode:
        assert r.json() == {"url": f"/api/jobs/{job.id_str}/artifact/srt", "expires_in": 0}
        assert fake_minio.presigned_gets == []
        streamed = await client.get(r.json()["url"])
        assert (streamed.status_code, streamed.content) == (200, CONTENT)
    else:
        assert r.json()["expires_in"] == settings.download_url_ttl
        assert fake_minio.presigned_gets == [(TRANSCRIPTS, keys["srt"], "Interview.srt")]


# ---- Upload: PUT /api/uploads/blob ------------------------------------------
async def test_blob_upload_is_capped_and_leaves_no_temp_file(
    client, create_user, login, csrf_headers, fake_minio, monkeypatch, tmp_path, proxy
):
    from app.jobs import routes

    monkeypatch.setattr(routes, "_UPLOAD_TMPDIR", str(tmp_path))
    monkeypatch.setattr(settings, "max_upload_bytes", 1024)
    await login(client, create_user())
    url = await _upload_url(client, csrf_headers)

    r = await client.put(url, content=b"x" * 1025, headers=csrf_headers(client))
    assert (r.status_code, r.json()["detail"]) == (413, "Datei überschreitet das Größenlimit")
    assert fake_minio.fput_calls == []
    r = await client.put(url, content=b"x" * 1024, headers=csrf_headers(client))
    assert r.status_code == 204, r.text
    assert len(fake_minio.fput_calls) == 1
    assert list(tmp_path.iterdir()) == []  # both temp files are gone


async def test_blob_upload_needs_session_csrf_and_an_own_key(
    client, create_user, login, csrf_headers, fake_minio, proxy
):
    alice, bob = create_user(), create_user()
    await login(client, alice)
    url = await _upload_url(client, csrf_headers)

    r = await client.put(url, content=b"x", headers={"Origin": HOST})  # no CSRF token
    assert (r.status_code, r.json()["detail"]) == (403, "CSRF-Prüfung fehlgeschlagen")
    r = await client.put(
        url, content=b"x", headers=csrf_headers(client, origin="https://evil.example.com")
    )
    assert (r.status_code, r.json()["detail"]) == (403, "CSRF-Prüfung fehlgeschlagen")

    # Bob cannot write into the key issued to Alice, although it is still valid.
    await login(client, bob)
    r = await client.put(url, content=b"x", headers=csrf_headers(client))
    assert (r.status_code, r.json()["detail"]) == (403, "Ungültiger Objekt-Key")

    client.cookies.clear()
    r = await client.put(url, content=b"x", headers={"Origin": HOST})
    assert r.status_code == 401
    assert fake_minio.fput_calls == []


# ---- Download: GET /api/jobs/{id}/artifact/{kind} ----------------------------
async def test_artifact_stream_is_for_the_owner_and_admins_only(
    client, create_user, create_job, login, fake_minio, proxy
):
    alice, bob = create_user(), create_user()
    job, _ = _finished_job(create_job, fake_minio, alice)
    url = f"/api/jobs/{job.id_str}/artifact/txt"

    assert (await client.get(url)).status_code == 401
    await login(client, bob)
    r = await client.get(url)
    assert (r.status_code, r.json()["detail"]) == (404, "Job nicht gefunden")
    r = await client.get("/api/jobs/not-a-job-id/artifact/txt")
    assert (r.status_code, r.json()["detail"]) == (404, "Job nicht gefunden")
    await login(client, alice)
    r = await client.get(f"/api/jobs/{job.id_str}/artifact/vtt")  # not produced
    assert (r.status_code, r.json()["detail"]) == (404, "Artefakt nicht gefunden")
    assert fake_minio.opened == []

    await login(client, create_user(role=AppRole.admin))
    r = await client.get(url)
    assert (r.status_code, r.content) == (200, CONTENT)


@pytest.mark.parametrize(
    ("kind", "content_type"),
    [("txt", "text/plain; charset=utf-8"), ("srt", "application/x-subrip")],
)
async def test_artifact_stream_headers(
    client, create_user, create_job, login, fake_minio, proxy, kind, content_type
):
    user = create_user()
    job, _ = _finished_job(create_job, fake_minio, user, original_filename="Interview.mp3")
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}/artifact/{kind}")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == content_type
    assert r.headers["content-disposition"] == f'attachment; filename="Interview.{kind}"'
    # A user's transcript must never be sniffed into HTML or cached on the way.
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("original_filename", "download_name"),
    [
        ('Mein "Meeting"\r\nSet-Cookie: x=1.mp3', "Mein _Meeting___Set-Cookie_ x_1.txt"),
        ("Übersicht März.wav", "_bersicht M_rz.txt"),
        ("x" * 300 + ".wav", "x" * 200 + ".txt"),
        (".wav", "transcript.txt"),
        (None, "transcript.txt"),
    ],
)
async def test_artifact_download_name_is_sanitised(
    client, create_user, create_job, login, fake_minio, proxy, original_filename, download_name
):
    user = create_user()
    job, _ = _finished_job(create_job, fake_minio, user, original_filename=original_filename)
    await login(client, user)
    r = await client.get(f"/api/jobs/{job.id_str}/artifact/txt")
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"] == f'attachment; filename="{download_name}"'
    assert "set-cookie" not in r.headers


# ---- Subpath install ---------------------------------------------------------
async def test_subpath_round_trip(client, create_user, create_job, login, fake_minio, monkeypatch):
    """The subpath layout: the browser sees /whisperx URLs, the inner Caddy strips the
    prefix, cookies are scoped to /whisperx, storage goes through the API."""
    from app.main import create_app

    monkeypatch.setattr(settings, "storage_proxy_mode", True)
    monkeypatch.setattr(settings, "base_path", "/whisperx")
    monkeypatch.setattr(settings, "app_public_url", f"{HOST}/whisperx")
    user = create_user()
    job, _ = _finished_job(create_job, fake_minio, user)
    app = handle_path(create_app(), "/whisperx")
    async with AsyncClient(transport=ASGITransport(app=app), base_url=f"{HOST}/whisperx") as c:
        assert (await login(c, user)).status_code == 200
        csrf = {"Origin": HOST, "X-CSRF-Token": c.cookies[settings.effective_csrf_cookie_name]}

        r = await c.post("/api/uploads", json={"filename": "a.wav"}, headers=csrf)
        assert r.status_code == 200, r.text
        body = r.json()
        key = body["object_key"]
        assert body["proxy"] is True
        assert body["upload_url"] == f"/whisperx/api/uploads/blob?key={quote(key)}"
        # The key may be PUT for as long as a presigned URL would be valid.
        marker_ttl = redis.from_url(settings.redis_url(settings.redis_db_ratelimit)).ttl(
            f"upl:{key}"
        )
        assert 0 < marker_ttl <= settings.upload_url_ttl
        r = await c.put(f"{HOST}{body['upload_url']}", content=b"RIFF", headers=csrf)
        assert r.status_code == 204, r.text
        assert [k for _, k, _ in fake_minio.fput_calls] == [key]

        r = await c.get(f"/api/jobs/{job.id_str}/download/txt")
        assert r.json() == {"url": f"/whisperx/api/jobs/{job.id_str}/artifact/txt", "expires_in": 0}
        r = await c.get(f"{HOST}{r.json()['url']}")
        assert (r.status_code, r.content) == (200, CONTENT)
        assert r.headers["cache-control"] == "no-store"

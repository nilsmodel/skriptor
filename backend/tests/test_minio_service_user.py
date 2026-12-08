"""MinIO least privilege: the app's bucket-scoped service user and minio-init.

* static guards on docker-compose.yml, scripts/gen-secrets.sh and the S3 Caddy site;
* the real minio-init script against a fake ``mc`` (error handling, no Docker);
* with Docker and the image both services use (built from minio/Dockerfile, as
  compose does): minio and minio-init as compose runs them, and the service
  user's permissions checked through minio-py.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import re
import secrets
import subprocess  # nosec B404  # test harness: fixed argv lists, no shell
import tarfile
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from minio import Minio
from minio.credentials import StaticProvider
from minio.deleteobjects import DeleteObject
from minio.error import MinioAdminException, S3Error
from minio.minioadmin import MinioAdmin

from app.storage.minio_client import lifecycle_config, lifecycle_rule_id

yaml = pytest.importorskip("yaml")  # PyYAML comes with uvicorn[standard]

REPO = pathlib.Path(__file__).resolve().parents[2]
SERVICES = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
INIT_SCRIPT = SERVICES["minio-init"]["command"][0]
APP_SERVICES = ("api", "migrate", "maintenance", "worker", "worker-gpu")
ROOT_SECRETS = {"minio_access_key", "minio_secret_key"}

# Compose interpolation of the only two forms the scripts may use.
_INTERP = re.compile(r"\$\$|\$\{(\w+):-([^}]*)\}")


def _interpolate(text: str, env: dict[str, str] | None = None) -> str:
    env = env or {}
    return _INTERP.sub(lambda m: "$" if m[0] == "$$" else env.get(m[1]) or m[2], text)


def _secret_sources(service: dict) -> set[str]:
    return {s if isinstance(s, str) else s["source"] for s in service.get("secrets", [])}


# --------------------------------------------------------------------------- #
# Static guards
# --------------------------------------------------------------------------- #
@pytest.mark.unit
@pytest.mark.parametrize("name", APP_SERVICES)
def test_app_services_mount_the_service_user_not_root(name):
    service_secrets = SERVICES[name]["secrets"]
    # The short syntax would mount the root credentials under the names the app reads.
    assert not ROOT_SECRETS & {s for s in service_secrets if isinstance(s, str)}
    mapped = {
        s["target"]: s["source"]
        for s in service_secrets
        if isinstance(s, dict) and s["target"].startswith("minio_")
    }
    secret = "minio_app_secret_key"  # nosec B105  # names a compose secret, not a value
    assert mapped == {"minio_access_key": "minio_app_access_key", "minio_secret_key": secret}


@pytest.mark.unit
def test_only_minio_and_minio_init_get_the_root_credentials():
    holders = {n for n, svc in SERVICES.items() if ROOT_SECRETS & _secret_sources(svc)}
    assert holders == {"minio", "minio-init"}
    assert {"minio_app_access_key", "minio_app_secret_key"} <= _secret_sources(
        SERVICES["minio-init"]
    )


@pytest.mark.unit
def test_minio_init_script_does_not_swallow_errors():
    assert INIT_SCRIPT.startswith("set -e\n")
    assert "|| true" not in INIT_SCRIPT
    # The old wait loop hid every mc error (`>/dev/null 2>&1`).
    assert "/dev/null" not in INIT_SCRIPT
    # The lifecycle rules belong to the maintenance service (app/privacy/retention.py).
    assert "mc ilm" not in INIT_SCRIPT
    # Any other `$` would be interpolated by Compose instead of the shell.
    assert "$" not in _INTERP.sub("", INIT_SCRIPT)


@pytest.mark.unit
def test_gen_secrets_creates_the_service_user_within_minio_limits():
    text = (REPO / "scripts" / "gen-secrets.sh").read_text()
    sizes = dict(re.findall(r"^gen (minio_app_\w+)\s+rand_hex (\d+)$", text, re.M))
    # Hex doubles the byte count. MinIO's stated range for user keys: access key 3
    # to 20, secret key 8 to 40 characters (the root password may be longer).
    assert 3 <= 2 * int(sizes["minio_app_access_key"]) <= 20
    assert 8 <= 2 * int(sizes["minio_app_secret_key"]) <= 40


@pytest.mark.unit
def test_s3_site_blocks_minio_internal_api():
    text = (REPO / "caddy" / "Caddyfile").read_text()
    s3_site = text.split("https://{$S3_HOSTNAME:s3.localhost} {", 1)[1]
    assert "@minio_api path /minio /minio/*" in s3_site
    assert s3_site.index("respond @minio_api 403") < s3_site.index("reverse_proxy minio:9000")


@pytest.mark.unit
def test_s3_site_refuses_the_request_forms_of_minios_unfixed_advisories():
    # scripts/test-s3-minio-block.sh checks the behaviour against a real Caddy.
    text = (REPO / "caddy" / "Caddyfile").read_text()
    s3_site = text.split("https://{$S3_HOSTNAME:s3.localhost} {", 1)[1]
    proxy = s3_site.index("reverse_proxy minio:9000")
    for rule in (
        "@minio_unsigned_trailer header_regexp X-Amz-Content-Sha256 (?i)UNSIGNED-PAYLOAD-TRAILER",
        "@minio_unsigned_trailer_query query X-Amz-Content-Sha256=STREAMING-UNSIGNED-PAYLOAD-TRAILER",
        "@minio_select query select=*",
        "@minio_select_type query select-type=*",
    ):
        assert rule in s3_site
        name = rule.split()[0]
        assert s3_site.index(f"respond {name} 403") < proxy
    assert "header_up -X-Minio-*" in s3_site[proxy:]


# --------------------------------------------------------------------------- #
# minio-init against a fake mc (logic and error handling, no Docker)
# --------------------------------------------------------------------------- #
_ROOT_SECRET = "root-secret-0123456789"  # nosec B105  # fake secret for a fake mc
_FAKE_APP_SECRET = "app-secret-0123456789"  # nosec B105  # fake secret for a fake mc
_SECRETS = {
    "minio_access_key": "root-key",
    "minio_secret_key": _ROOT_SECRET,
    "minio_app_access_key": "app-key",
    "minio_app_secret_key": _FAKE_APP_SECRET,
}
# Outputs as the image's mc prints them (--json errors carry the S3/admin error code).
_FAKE_MC = r"""#!/bin/sh
printf '%s\n' "$*" >> "$MC_DIR/argv.log"
err() { echo "{\"status\":\"error\",\"error\":{\"cause\":{\"error\":{\"Code\":\"$1\"}}}}"; exit 1; }
user() { echo "{\"status\":\"success\",\"accessKey\":\"app-key\",$1}"; }
case "$*" in
  "alias set"*)
    cat > "$MC_DIR/alias.txt"
    case "$MC_ALIAS" in
      ok) echo "Added local successfully." ;;
      down) echo 'mc: <ERROR> Unable to initialize new alias. dial tcp: connect: connection refused.' >&2; exit 1 ;;
      leak) echo "mc: <ERROR> Invalid secret key \`$(tail -n 1 "$MC_DIR/alias.txt")\`." >&2; exit 1 ;;
    esac ;;
  "mb --ignore-existing"*)
    case "$MC_BUCKETS" in
      ok) echo "Bucket created successfully \`${3}\`." ;;
      *) echo "mc: <ERROR> Unable to make bucket \`${3}\`. Access Denied." >&2; exit 1 ;;
    esac ;;
  "admin policy create"*) cat > "$MC_DIR/policy.json" ;;
  "admin user add"*) cat > "$MC_DIR/user.txt" ;;
  "admin policy attach"*) exit "$MC_ATTACH_RC" ;;
  "admin user info"*)
    # MC_USER: state of the service user before minio-init touches it.
    [ "$MC_USER" = new ] && [ ! -e "$MC_DIR/user.txt" ] && err XMinioAdminNoSuchUser
    case "$MC_USER" in
      new|enabled) user '"policyName":"skriptor-app","userStatus":"enabled"' ;;
      disabled) user '"policyName":"skriptor-app","userStatus":"disabled"' ;;
      extra) user '"policyName":"readwrite,skriptor-app","userStatus":"enabled"' ;;
      group) user '"policyName":"skriptor-app","userStatus":"enabled","memberOf":[{"name":"ops","policies":["readwrite"]}]' ;;
      *) err AccessDenied ;;
    esac ;;
esac
"""


def _run_with_fake_mc(
    tmp_path: pathlib.Path,
    *,
    alias: str = "ok",
    buckets: str = "ok",
    user: str = "new",
    attach_rc: int = 0,
    secret_values: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, str]:
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    for name, value in {**_SECRETS, **(secret_values or {})}.items():
        (secret_dir / name).write_text(value)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "mc").write_text(_FAKE_MC)
    (bin_dir / "sleep").write_text("#!/bin/sh\n")  # the wait loop must not slow the test
    for tool in ("mc", "sleep"):
        (bin_dir / tool).chmod(0o755)
    script = _interpolate(INIT_SCRIPT, env).replace("/run/secrets/", f"{secret_dir}/")
    proc = subprocess.run(  # nosec B603  # test: repo minio-init script with a stub mc
        ["/bin/sh", "-c", script],
        env={
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "MC_DIR": str(tmp_path),
            "MC_ALIAS": alias,
            "MC_BUCKETS": buckets,
            "MC_USER": user,
            "MC_ATTACH_RC": str(attach_rc),
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    argv_log = tmp_path / "argv.log"
    return proc, argv_log.read_text() if argv_log.exists() else ""


def _calls(argv: str, prefix: str) -> list[str]:
    return [line for line in argv.splitlines() if line.startswith(prefix)]


@pytest.mark.unit
def test_init_creates_the_buckets_and_leaves_their_lifecycle_alone(tmp_path):
    # The maintenance service owns the lifecycle rules (retention settings).
    proc, argv = _run_with_fake_mc(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "minio init done" in proc.stdout
    assert _calls(argv, "mb") == [
        "mb --ignore-existing local/uploads",
        "mb --ignore-existing local/transcripts",
    ]
    assert _calls(argv, "ilm") == []


@pytest.mark.unit
def test_init_fails_when_a_bucket_cannot_be_created(tmp_path):
    proc, argv = _run_with_fake_mc(tmp_path, buckets="denied")
    assert proc.returncode != 0
    assert "Access Denied" in proc.stderr
    assert _calls(argv, "mb") == ["mb --ignore-existing local/uploads"]
    assert _calls(argv, "admin") == []
    assert "minio init done" not in proc.stdout


@pytest.mark.unit
def test_init_fails_when_the_policy_cannot_be_attached(tmp_path):
    proc, _ = _run_with_fake_mc(tmp_path, attach_rc=1)
    assert proc.returncode != 0
    assert "minio init done" not in proc.stdout


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(_SECRETS))
def test_init_refuses_an_empty_secret(tmp_path, name):
    proc, argv = _run_with_fake_mc(tmp_path, secret_values={name: ""})
    assert proc.returncode != 0
    assert "make secrets" in proc.stderr
    assert argv == ""  # stops before touching MinIO


@pytest.mark.unit
def test_init_passes_all_keys_on_stdin(tmp_path):
    proc, argv = _run_with_fake_mc(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "alias.txt").read_text() == f"root-key\n{_ROOT_SECRET}\n"
    assert (tmp_path / "user.txt").read_text() == f"app-key\n{_FAKE_APP_SECRET}\n"
    assert _ROOT_SECRET not in argv
    assert _FAKE_APP_SECRET not in argv
    assert "admin policy attach local skriptor-app --user app-key" in argv


@pytest.mark.unit
def test_init_gives_up_on_minio_and_says_why(tmp_path):
    proc, argv = _run_with_fake_mc(tmp_path, alias="down")
    assert proc.returncode != 0
    assert len(_calls(argv, "alias set")) == 60
    assert "connection refused" in proc.stdout  # each wait shows the reason
    assert "giving up on minio" in proc.stderr
    assert "connection refused" in proc.stderr
    assert _calls(argv, "mb") == []


@pytest.mark.unit
def test_init_withholds_an_mc_error_that_contains_the_root_secret(tmp_path):
    proc, _ = _run_with_fake_mc(tmp_path, alias="leak")
    assert proc.returncode != 0
    assert _ROOT_SECRET not in proc.stdout + proc.stderr
    assert "withheld" in proc.stderr


@pytest.mark.unit
def test_init_leaves_a_disabled_service_user_disabled(tmp_path):
    # `mc admin user add` would enable it again.
    proc, argv = _run_with_fake_mc(tmp_path, user="disabled")
    assert proc.returncode != 0
    assert "is disabled" in proc.stderr
    assert _calls(argv, "admin user add") == []
    assert "minio init done" not in proc.stdout


@pytest.mark.unit
def test_init_fails_when_the_service_user_cannot_be_read(tmp_path):
    proc, argv = _run_with_fake_mc(tmp_path, user="denied")
    assert proc.returncode != 0
    assert "AccessDenied" in proc.stderr
    assert _calls(argv, "admin user add") == []


@pytest.mark.unit
def test_init_updates_an_existing_service_user(tmp_path):
    proc, argv = _run_with_fake_mc(tmp_path, user="enabled")
    assert proc.returncode == 0, proc.stderr
    assert _calls(argv, "admin user add") == ["admin user add local"]
    assert "minio init done" in proc.stdout


@pytest.mark.unit
@pytest.mark.parametrize("user", ["extra", "group"])
def test_init_refuses_a_service_user_with_more_than_its_policy(tmp_path, user):
    proc, _ = _run_with_fake_mc(tmp_path, user=user)
    assert proc.returncode != 0
    assert "holds more than the policy skriptor-app" in proc.stderr
    assert "minio init done" not in proc.stdout


@pytest.mark.unit
def test_service_user_policy_is_limited_to_the_two_buckets(tmp_path):
    env = {"MINIO_BUCKET_UPLOADS": "up-x", "MINIO_BUCKET_TRANSCRIPTS": "tr-x"}
    proc, _ = _run_with_fake_mc(tmp_path, env=env)
    assert proc.returncode == 0, proc.stderr
    policy = json.loads((tmp_path / "policy.json").read_text())
    buckets, objects = policy["Statement"]
    assert {buckets["Effect"], objects["Effect"]} == {"Allow"}
    # Bucket level: listing (also HEAD bucket) and the lifecycle the app manages.
    assert set(buckets["Action"]) == {
        "s3:ListBucket",
        "s3:GetLifecycleConfiguration",
        "s3:PutLifecycleConfiguration",
    }
    assert buckets["Resource"] == ["arn:aws:s3:::up-x", "arn:aws:s3:::tr-x"]
    assert set(objects["Action"]) == {
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:AbortMultipartUpload",
    }
    assert objects["Resource"] == ["arn:aws:s3:::up-x/*", "arn:aws:s3:::tr-x/*"]


# --------------------------------------------------------------------------- #
# minio and minio-init from docker-compose.yml against a real MinIO
# --------------------------------------------------------------------------- #
UPLOADS, TRANSCRIPTS = "uploads", "transcripts"


def _secrets_tar(values: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, value in values.items():
            data = value.encode()
            info = tarfile.TarInfo(f"run/secrets/{name}")
            info.size = len(data)
            info.mode = 0o444
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


MINIO_TEST_IMAGE = "skriptor/minio:test"


@pytest.mark.unit
def test_minio_and_minio_init_build_the_same_image():
    # The fixture below builds that image once for both services, as compose does.
    builds = {name: SERVICES[name]["build"] for name in ("minio", "minio-init")}
    assert builds["minio"] == builds["minio-init"]
    assert builds["minio"]["context"] == "./minio"
    assert SERVICES["minio"]["image"] == SERVICES["minio-init"]["image"]


def _build_minio_image() -> str:
    # Built from the repository like compose does (`skriptor/*` is never pulled);
    # the build cache makes later runs cheap.
    try:
        proc = subprocess.run(  # nosec B603 B607  # test: docker build of the repo's minio/
            ["docker", "build", "-q", "-t", MINIO_TEST_IMAGE, str(REPO / "minio")],
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker build failed: {exc}"
    return "" if proc.returncode == 0 else f"docker build failed: {proc.stderr[-2000:]}"


@pytest.fixture(scope="module")
def real_minio(_infra):
    import docker

    client = docker.from_env()
    images = {
        "minio": os.environ.get("TEST_MINIO_IMAGE", ""),
        "minio-init": os.environ.get("TEST_MC_IMAGE", ""),
    }
    if not all(images.values()):
        if error := _build_minio_image():
            reason = (
                f"{MINIO_TEST_IMAGE} not available (set TEST_MINIO_IMAGE/TEST_MC_IMAGE): {error}"
            )
            # CI must not lose the only end-to-end check of policy and rerun.
            if os.environ.get("TEST_REQUIRE_DOCKER", "").lower() == "true":
                pytest.fail(reason)
            pytest.skip(reason)
        images = {name: ref or MINIO_TEST_IMAGE for name, ref in images.items()}

    state = SimpleNamespace(
        root_key=secrets.token_hex(8),
        root_secret=secrets.token_hex(24),
        app_key=secrets.token_hex(8),
        app_secret=secrets.token_hex(20),
    )
    net = client.networks.create(f"skriptor-test-{uuid.uuid4().hex[:8]}")
    containers = []

    def start(service: str, **kwargs):
        cmd = SERVICES[service]
        c = client.containers.create(
            images[service],
            entrypoint=cmd["entrypoint"],
            command=[_interpolate(cmd["command"][0])],
            **kwargs,
        )
        containers.append(c)
        c.put_archive(
            "/",
            _secrets_tar(
                {
                    "minio_access_key": state.root_key,
                    "minio_secret_key": state.root_secret,
                    "minio_app_access_key": state.app_key,
                    "minio_app_secret_key": state.app_secret,
                }
            ),
        )
        return c

    def run_init() -> tuple[int, str]:
        c = start("minio-init", network=net.name)
        c.start()
        code = c.wait(timeout=120)["StatusCode"]
        return code, c.logs().decode()

    try:
        server = start("minio", ports={"9000/tcp": ("127.0.0.1", None)})
        net.connect(server, aliases=["minio"])
        server.start()
        server.reload()
        state.endpoint = f"127.0.0.1:{server.ports['9000/tcp'][0]['HostPort']}"
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx.get(f"http://{state.endpoint}/minio/health/live").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < deadline, server.logs().decode()
            time.sleep(0.5)
        state.run_init = run_init
        state.root = Minio(
            state.endpoint, access_key=state.root_key, secret_key=state.root_secret, secure=False
        )
        code, logs = run_init()
        assert code == 0, logs
        yield state
    finally:
        for c in containers:
            try:
                c.remove(force=True, v=True)
            except Exception:  # noqa: BLE001 — best-effort teardown  # nosec B110
                pass
        net.remove()


def _app(state, secret: str | None = None) -> Minio:
    # Same client options as app/storage/minio_client.py.
    return Minio(
        state.endpoint,
        access_key=state.app_key,
        secret_key=secret or state.app_secret,
        secure=False,
        region="us-east-1",
    )


def _expiry_days(client: Minio, bucket: str) -> list[tuple[str, int]]:
    return [(r.rule_id, r.expiration.days) for r in client.get_bucket_lifecycle(bucket).rules]


def test_service_user_can_do_what_the_app_needs(real_minio):
    app = _app(real_minio)
    for bucket in (UPLOADS, TRANSCRIPTS):
        key = f"{uuid.uuid4()}/{uuid.uuid4()}/result.txt"
        assert app.bucket_exists(bucket)
        app.put_object(bucket, key, io.BytesIO(b"hello"), length=5)
        assert app.stat_object(bucket, key).size == 5
        resp = app.get_object(bucket, key)
        try:
            assert resp.read() == b"hello"
        finally:
            resp.close()
            resp.release_conn()
        listed = app.list_objects(bucket, prefix=key.split("/")[0] + "/", recursive=True)
        assert [o.object_name for o in listed] == [key]
        app.remove_object(bucket, key)

    # Presigned PUT and GET, as the browser uses them.
    url = app.presigned_put_object(UPLOADS, "u/p/source.wav", expires=timedelta(minutes=5))
    assert httpx.put(url, content=b"audio").status_code == 200
    url = app.presigned_get_object(
        UPLOADS,
        "u/p/source.wav",
        response_headers={"response-content-disposition": 'attachment; filename="a.wav"'},
    )
    assert httpx.get(url).content == b"audio"

    # Multipart upload (fput_object of large proxy-mode uploads) and its abort.
    data = os.urandom(6 * 1024 * 1024)
    app.put_object(UPLOADS, "u/m/source.wav", io.BytesIO(data), len(data), part_size=5 << 20)
    upload_id = app._create_multipart_upload(UPLOADS, "u/m/aborted.wav", {})
    app._abort_multipart_upload(UPLOADS, "u/m/aborted.wav", upload_id)

    # Bulk delete (remove_objects).
    doomed = [DeleteObject("u/p/source.wav"), DeleteObject("u/m/source.wav")]
    assert list(app.remove_objects(UPLOADS, doomed)) == []
    assert list(app.list_objects(UPLOADS, prefix="u/", recursive=True)) == []

    # The bucket lifecycle: minio-init sets none, the maintenance service reads,
    # sets and removes the rules (app/storage/minio_client.py).
    for bucket, area in ((UPLOADS, "uploads/"), (TRANSCRIPTS, "transcripts/")):
        assert app.get_bucket_lifecycle(bucket) is None
        app.set_bucket_lifecycle(bucket, lifecycle_config({area: 3}))
        assert _expiry_days(app, bucket) == [(lifecycle_rule_id(area), 3)]
        app.delete_bucket_lifecycle(bucket)
        assert app.get_bucket_lifecycle(bucket) is None


def test_service_user_cannot_leave_its_two_buckets(real_minio):
    root = real_minio.root
    root.make_bucket("foreign")
    root.put_object("foreign", "secret.txt", io.BytesIO(b"x"), 1)
    app = _app(real_minio)
    public = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"AWS": ["*"]},
                "Action": ["s3:GetObject"],
                "Resource": [f"arn:aws:s3:::{UPLOADS}/*"],
            }
        ],
    }
    # Without s3:ListAllMyBuckets, MinIO lists only the buckets the user may access.
    assert {b.name for b in app.list_buckets()} == {UPLOADS, TRANSCRIPTS}
    denied = {
        "make_bucket": lambda: app.make_bucket("new-bucket"),
        "remove_bucket": lambda: app.remove_bucket(TRANSCRIPTS),
        "set_bucket_policy": lambda: app.set_bucket_policy(UPLOADS, json.dumps(public)),
        "foreign get": lambda: app.get_object("foreign", "secret.txt"),
        "foreign put": lambda: app.put_object("foreign", "x", io.BytesIO(b"x"), 1),
        "foreign list": lambda: list(app.list_objects("foreign")),
        "foreign lifecycle": lambda: app.get_bucket_lifecycle("foreign"),
    }
    for name, call in denied.items():
        with pytest.raises(S3Error) as exc:
            call()
        assert exc.value.code == "AccessDenied", name
    with pytest.raises(MinioAdminException) as exc:
        MinioAdmin(
            endpoint=real_minio.endpoint,
            credentials=StaticProvider(real_minio.app_key, real_minio.app_secret),
            secure=False,
        ).user_list()
    assert "403" in str(exc.value)
    assert root.bucket_exists(TRANSCRIPTS)


def _root_admin(state) -> MinioAdmin:
    return MinioAdmin(
        endpoint=state.endpoint,
        credentials=StaticProvider(state.root_key, state.root_secret),
        secure=False,
    )


def test_rerun_leaves_the_lifecycle_alone_and_rotates_the_secret(real_minio):
    app = _app(real_minio)
    # What the maintenance service does: set one area's rule, none for the other
    # (mode not "on", or a period of 0 = keep).
    app.set_bucket_lifecycle(TRANSCRIPTS, lifecycle_config({"transcripts/": 37}))
    app.delete_bucket_lifecycle(UPLOADS)
    old_secret = real_minio.app_secret
    real_minio.app_secret = secrets.token_hex(20)

    code, logs = real_minio.run_init()
    assert code == 0, logs

    root = real_minio.root
    assert _expiry_days(root, TRANSCRIPTS) == [(lifecycle_rule_id("transcripts/"), 37)]
    assert root.get_bucket_lifecycle(UPLOADS) is None
    info = json.loads(_root_admin(real_minio).user_info(real_minio.app_key))
    assert info["policyName"] == "skriptor-app"
    assert info["status"] == "enabled"
    with pytest.raises(S3Error):
        _app(real_minio, secret=old_secret).put_object(UPLOADS, "x", io.BytesIO(b"x"), 1)
    assert _app(real_minio).bucket_exists(UPLOADS)


def test_rerun_leaves_a_disabled_service_user_disabled(real_minio):
    admin = _root_admin(real_minio)
    admin.user_disable(real_minio.app_key)
    try:
        code, logs = real_minio.run_init()
        assert code != 0
        assert "is disabled" in logs
        assert json.loads(admin.user_info(real_minio.app_key))["status"] == "disabled"
    finally:
        admin.user_enable(real_minio.app_key)


@pytest.mark.parametrize("via", ["user", "group"])
def test_rerun_refuses_a_service_user_with_more_than_its_policy(real_minio, via):
    admin = _root_admin(real_minio)
    key = real_minio.app_key
    if via == "user":
        admin.policy_set("readwrite", user=key)  # replaces skriptor-app
    else:
        admin.group_add("skriptor-ops", [key])  # the admin API wants a list
        admin.policy_set("readwrite", group="skriptor-ops")
    try:
        code, logs = real_minio.run_init()
        assert code != 0
        assert "holds more than the policy skriptor-app" in logs
    finally:
        if via == "user":
            admin.policy_set("skriptor-app", user=key)
        else:
            admin.group_remove("skriptor-ops", [key])
    code, logs = real_minio.run_init()
    assert code == 0, logs

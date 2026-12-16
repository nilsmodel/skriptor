"""E-mail notifications: TLS to the SMTP relay verifies certificate and hostname.

Drives the real smtplib code path (completion mails of the worker, approval mails
of the API) against a tiny SMTP relay on 127.0.0.1 that speaks STARTTLS or
implicit TLS with certificates from a throwaway CA. The client trust store is
pointed at that CA via SSL_CERT_FILE/SSL_CERT_DIR (OpenSSL reads them when
ssl.create_default_context() loads the default CAs), so the production TLS context
is tested unchanged. The log names the error type only (app/notifications.py), so
the reason of a refusal is checked on the exception of ``_send``.
"""

from __future__ import annotations

import datetime as dt
import smtplib
import socket
import ssl
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app import notifications
from app.config import settings

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Throwaway PKI (RFC 5280 extensions, so Python 3.13's VERIFY_X509_STRICT passes).
# P-384 keys: Semgrep (insufficient-ec-key-size) blocks P-256. Neither TLS context
# pins curves or signature algorithms: OpenSSL's defaults accept P-384 certificates.
# ---------------------------------------------------------------------------
def _cert(subject: str, issuer: x509.Name | None, key, signing_key, *extensions):
    now = dt.datetime.now(dt.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer or name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
    )
    for ext, critical in extensions:
        builder = builder.add_extension(ext, critical)
    return builder.sign(signing_key, hashes.SHA256())


def _make_ca(cn: str):
    key = ec.generate_private_key(ec.SECP384R1())
    usage = x509.KeyUsage(
        digital_signature=False,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=True,
        crl_sign=True,
        encipher_only=False,
        decipher_only=False,
    )
    ca = x509.BasicConstraints(ca=True, path_length=None)
    return key, _cert(cn, None, key, key, (ca, True), (usage, True))


def _write_leaf(directory, ca_key, ca_cert: x509.Certificate, dns_name: str):
    """Server certificate for `dns_name`, signed by the CA: (cert file, key file)."""
    key = ec.generate_private_key(ec.SECP384R1())
    cert = _cert(
        dns_name,
        ca_cert.subject,
        key,
        ca_key,
        (x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False),
        (x509.BasicConstraints(ca=False, path_length=None), True),
        (x509.SubjectAlternativeName([x509.DNSName(dns_name)]), False),
        (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False),
    )
    cert_file, key_file = directory / f"{dns_name}.pem", directory / f"{dns_name}.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("smtp-pki")
    ca_key, ca_cert = _make_ca("Skriptor Test Relay CA")
    _, other_ca_cert = _make_ca("Unrelated Test CA")
    (d / "ca.pem").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    (d / "other-ca.pem").write_bytes(other_ca_cert.public_bytes(serialization.Encoding.PEM))
    return {
        "trusted_ca": d / "ca.pem",
        "other_ca": d / "other-ca.pem",
        "no_ca_dir": tmp_path_factory.mktemp("empty-capath"),
        # Server certificates, both issued by the trusted CA:
        "localhost": _write_leaf(d, ca_key, ca_cert, "localhost"),
        "other_name": _write_leaf(d, ca_key, ca_cert, "smtp.example.com"),
    }


@pytest.fixture
def trust(pki, monkeypatch):
    """Make the CA `name` from `pki` the only CA the client trusts."""

    def _trust(name: str) -> None:
        monkeypatch.setenv("SSL_CERT_FILE", str(pki[name]))
        monkeypatch.setenv("SSL_CERT_DIR", str(pki["no_ca_dir"]))

    return _trust


# ---------------------------------------------------------------------------
# Minimal SMTP relay (one session at a time) that records what it receives
# ---------------------------------------------------------------------------
class _Relay:
    def __init__(self, cert_and_key, *, implicit_tls: bool, offer_starttls: bool):
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(*map(str, cert_and_key))
        self._implicit_tls = implicit_tls
        self._offer_starttls = offer_starttls
        self.commands: list[tuple[bool, str]] = []  # (inside TLS?, SMTP verb)
        self.messages: list[bytes] = []
        self._stop = threading.Event()
        self._lsock = socket.create_server(("127.0.0.1", 0))
        self._lsock.settimeout(0.1)
        self.port = self._lsock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._lsock.close()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._lsock.accept()
            except TimeoutError:
                continue
            conn.settimeout(5)
            try:
                self._session(conn)
            except OSError:  # incl. ssl.SSLError: the client rejected the certificate
                pass
            finally:
                conn.close()

    def _session(self, conn: socket.socket) -> None:
        tls = self._implicit_tls
        if tls:
            conn = self._ctx.wrap_socket(conn, server_side=True)
        rfile = conn.makefile("rb")

        def reply(code: int, *texts: str) -> None:
            *head, last = texts
            lines = [f"{code}-{t}\r\n" for t in head] + [f"{code} {last}\r\n"]
            conn.sendall("".join(lines).encode())

        try:
            reply(220, "relay.test ESMTP")
            while raw := rfile.readline():
                verb = raw.split(b" ", 1)[0].strip().decode().upper()
                self.commands.append((tls, verb))
                if verb in ("EHLO", "HELO"):
                    ext = ["STARTTLS"] if self._offer_starttls and not tls else []
                    # AUTH is offered before TLS too, so a client logging in early shows up.
                    reply(250, "relay.test", *ext, "AUTH PLAIN")
                elif verb == "STARTTLS":
                    reply(220, "ready to start TLS")
                    rfile.close()
                    conn = self._ctx.wrap_socket(conn, server_side=True)
                    rfile = conn.makefile("rb")
                    tls = True
                elif verb == "AUTH":
                    reply(235, "authenticated")
                elif verb in ("MAIL", "RCPT"):
                    reply(250, "ok")
                elif verb == "DATA":
                    reply(354, "go ahead")
                    data = []
                    while (line := rfile.readline()) not in (b".\r\n", b""):
                        data.append(line)
                    self.messages.append(b"".join(data))
                    reply(250, "queued")
                elif verb == "QUIT":
                    reply(221, "bye")
                    return
                else:
                    reply(502, "not implemented")
        finally:
            rfile.close()
            conn.close()


@pytest.fixture
def relay(pki, monkeypatch):
    started: list[_Relay] = []

    def _start(cert: str, *, implicit_tls: bool, offer_starttls: bool = True) -> _Relay:
        r = _Relay(pki[cert], implicit_tls=implicit_tls, offer_starttls=offer_starttls)
        started.append(r)
        monkeypatch.setattr(settings, "smtp_port", r.port)
        monkeypatch.setattr(settings, "smtp_ssl", implicit_tls)
        return r

    monkeypatch.setattr(settings, "smtp_host", "localhost")
    monkeypatch.setattr(settings, "smtp_from", "skriptor@example.com")
    monkeypatch.setattr(settings, "smtp_user", "relay-user")
    monkeypatch.setattr(settings, "smtp_password", "relay-password")
    monkeypatch.setattr(settings, "smtp_starttls", True)  # compose default, also with SMTP_SSL
    yield _start
    for r in started:
        r.close()


class _LogRecorder:
    def __init__(self):
        self.events: list[tuple[str, str, dict]] = []

    def info(self, event: str, **kw) -> None:
        self.events.append(("info", event, kw))

    def warning(self, event: str, **kw) -> None:
        self.events.append(("warning", event, kw))


@pytest.fixture
def log(monkeypatch) -> _LogRecorder:
    rec = _LogRecorder()
    monkeypatch.setattr(notifications, "log", rec)
    return rec


def _send() -> None:
    # Best-effort: returns normally whatever the relay does.
    notifications.send_job_done_email(
        "owner@example.com", job_id="job-1", filename="a.mp3", status="succeeded"
    )


def _send_raising() -> None:
    # The transport underneath, which raises instead of logging the error type.
    msg = notifications.build_message(
        "owner@example.com", job_id="job-1", filename=None, status="succeeded"
    )
    notifications._send([msg])


def _logged_error(log: _LogRecorder) -> str:
    level, event, kw = log.events[-1]
    assert (level, event) == ("warning", "notification_failed")
    return kw["error"]


def _assert_nothing_sent(r: _Relay) -> None:
    assert r.messages == []
    assert not {"AUTH", "MAIL"} & {verb for _, verb in r.commands}


_MODES = pytest.mark.parametrize("implicit_tls", [False, True], ids=["starttls", "implicit-tls"])


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_tls_context_requires_certificate_and_hostname():
    ctx = notifications._tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2


@_MODES
def test_trusted_certificate_delivers_and_logs_in_only_over_tls(relay, trust, log, implicit_tls):
    trust("trusted_ca")
    r = relay("localhost", implicit_tls=implicit_tls)
    _send()
    assert len(r.messages) == 1
    assert b"To: owner@example.com" in r.messages[0]
    assert log.events[-1][:2] == ("info", "notification_sent")
    assert [tls for tls, verb in r.commands if verb == "AUTH"] == [True]
    assert ((False, "STARTTLS") in r.commands) is not implicit_tls


@_MODES
def test_untrusted_certificate_is_rejected(relay, trust, log, implicit_tls):
    trust("other_ca")  # the relay's certificate does not chain to a trusted CA
    r = relay("localhost", implicit_tls=implicit_tls)
    _send()
    _assert_nothing_sent(r)
    assert _logged_error(log) == "SSLCertVerificationError"
    with pytest.raises(ssl.SSLCertVerificationError, match="CERTIFICATE_VERIFY_FAILED") as exc:
        _send_raising()
    assert "Hostname mismatch" not in str(exc.value)
    _assert_nothing_sent(r)


@_MODES
def test_hostname_mismatch_is_rejected(relay, trust, log, implicit_tls):
    trust("trusted_ca")
    r = relay("other_name", implicit_tls=implicit_tls)  # valid chain, issued for another host
    _send()
    _assert_nothing_sent(r)
    assert _logged_error(log) == "SSLCertVerificationError"
    with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
        _send_raising()
    _assert_nothing_sent(r)


def test_starttls_not_offered_aborts_instead_of_sending_in_plaintext(relay, trust, log):
    trust("trusted_ca")
    r = relay("localhost", implicit_tls=False, offer_starttls=False)
    _send()
    _assert_nothing_sent(r)
    assert _logged_error(log) == "SMTPNotSupportedError"
    with pytest.raises(smtplib.SMTPNotSupportedError, match="STARTTLS"):
        _send_raising()
    _assert_nothing_sent(r)


@_MODES
def test_approval_mails_use_the_verified_tls_too(relay, trust, log, implicit_tls):
    # Pilot mode: the API mails the admins through the same transport.
    trust("other_ca")
    r = relay("localhost", implicit_tls=implicit_tls)
    assert notifications.send_approval_request_emails(["admin@example.com"], pending=1) == 0
    _assert_nothing_sent(r)
    assert log.events[-1] == (
        "warning",
        "approval_notification_failed",
        {"error": "SSLCertVerificationError"},
    )

    trust("trusted_ca")
    assert notifications.send_approval_request_emails(["admin@example.com"], pending=1) == 1
    assert len(r.messages) == 1
    assert b"To: admin@example.com" in r.messages[0]
    assert [tls for tls, verb in r.commands if verb == "AUTH"] == [True]

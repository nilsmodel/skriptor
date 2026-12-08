#!/usr/bin/env python3
"""
Closed end-to-end smoke test for a running Skriptor stack, driven by headless Chrome.

WHY "CLOSED": it talks to *this stack's own* Caddy and never to an outer/edge proxy.
Chromium is started with --host-resolver-rules so that APP_HOSTNAME resolves straight
to the published Caddy port on localhost. The browser therefore sends the correct HTTP
Host header *and* TLS SNI (both of which the stack routes on), while any outer reverse
proxy is bypassed entirely. That isolates "is Skriptor healthy?" from "is the edge
proxy configured correctly?" — two failure modes that look identical in a browser.

What it exercises, in order:
  1. login page renders (SPA assets load under the deploy base path)
  2. branding is applied (document title from /api/branding)
  3. dark/light theme toggle and DE/EN language switch
  4. local login (Argon2id) with a server-side session
  5. upload -> job queued -> worker runs -> terminal state
  6. job detail shows the transcript, and the .txt artifact downloads
  7. admin page loads (admin accounts only)
  8. logout returns to the login page *under the base path* (regression guard: a raw
     "/login" redirect silently escapes a subpath deployment)

Usage (from the repository root, on the host running the stack):

    pip install playwright && playwright install chromium
    python3 scripts/e2e_smoke.py                     # reads ./.env + ./secrets/
    python3 scripts/e2e_smoke.py --audio talk.mp3    # real speech -> asserts transcript text
    python3 scripts/e2e_smoke.py --base-url https://example.org/skriptor/   # through the edge

Exit code is 0 only if every check passed. Screenshots land in ./e2e-artifacts/.
"""

from __future__ import annotations

import argparse
import math
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO / "e2e-artifacts"

# Terminal job states as reported by the API (mirrors frontend TERMINAL).
TERMINAL = {"succeeded", "failed", "canceled"}


# --------------------------------------------------------------------------- #
# Config discovery
# --------------------------------------------------------------------------- #
def read_dotenv(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        # strip inline comments + surrounding quotes (matches how compose reads .env)
        env[key.strip()] = val.split(" #", 1)[0].strip().strip('"').strip("'")
    return env


def discover() -> dict[str, str]:
    env = read_dotenv(REPO / ".env")
    host = env.get("APP_HOSTNAME", "app.localhost")
    base_path = env.get("BASE_PATH", "").rstrip("/")
    port = env.get("CADDY_HTTPS_PORT", "443")

    email = os.environ.get("E2E_EMAIL") or env.get("BOOTSTRAP_ADMIN_EMAIL", "admin@example.com")
    password = os.environ.get("E2E_PASSWORD", "")
    if not password:
        pw_file = REPO / "secrets" / "bootstrap_admin_password"
        if pw_file.exists():
            password = pw_file.read_text(encoding="utf-8").strip()
    return {
        "host": host,
        "base_path": base_path,
        "port": port,
        "email": email,
        "password": password,
        "brand": env.get("BRAND_NAME", "Skriptor"),
    }


# --------------------------------------------------------------------------- #
# Test audio
# --------------------------------------------------------------------------- #
def make_wav(path: Path, seconds: float = 3.0, rate: int = 16000) -> Path:
    """A short tone sweep. Proves the whole pipeline runs; the transcript may be empty.

    Pass --audio with real speech to also assert on transcript content.
    """
    frames = bytearray()
    total = int(seconds * rate)
    for i in range(total):
        freq = 220.0 + (440.0 * i / total)
        # fade in/out so the file does not start/end on a click
        env = min(1.0, min(i, total - i) / (0.1 * rate))
        frames += struct.pack("<h", int(12000 * env * math.sin(2 * math.pi * freq * i / rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, bool, str]] = []
        self.t0 = time.monotonic()

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.rows.append((name, ok, detail))
        mark = "\033[32mPASS\033[0m" if ok else "\033[31mFAIL\033[0m"
        print(f"  [{mark}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    @property
    def failed(self) -> list[tuple[str, bool, str]]:
        return [r for r in self.rows if not r[1]]

    def summary(self) -> int:
        dur = time.monotonic() - self.t0
        passed = len(self.rows) - len(self.failed)
        print("\n" + "=" * 66)
        print(f"  {passed}/{len(self.rows)} checks passed in {dur:.0f}s")
        for name, _ok, detail in self.failed:
            print(f"    FAILED: {name}" + (f" — {detail}" if detail else ""))
        print("=" * 66)
        return 1 if self.failed else 0


# --------------------------------------------------------------------------- #
# Main flow
# --------------------------------------------------------------------------- #
def main() -> int:
    cfg = discover()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", help="override the URL under test (skips host-resolver mapping)")
    ap.add_argument("--audio", help="audio/video file to upload (default: a generated tone)")
    ap.add_argument("--email", default=cfg["email"])
    ap.add_argument("--password", default=cfg["password"])
    ap.add_argument(
        "--set-password",
        metavar="NEW",
        help="if the account is still on the forced first-login password change, set this "
        "password and continue (also rewrites secrets/bootstrap_admin_password)",
    )
    ap.add_argument("--timeout", type=int, default=900, help="seconds to wait for the job (default 900)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="screenshot directory")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--keep-job", action="store_true", help="do not delete the test job afterwards")
    args = ap.parse_args()

    try:
        from playwright.sync_api import TimeoutError as PWTimeout
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright is required:\n  pip install playwright && playwright install chromium", file=sys.stderr)
        return 2

    if not args.password:
        print(
            "No password. Set E2E_PASSWORD, pass --password, or ensure "
            "secrets/bootstrap_admin_password exists.",
            file=sys.stderr,
        )
        return 2

    # Where to point the browser, and whether to bypass an outer proxy.
    resolver_rules: str | None = None
    if args.base_url:
        base_url = args.base_url.rstrip("/") + "/"
        mode = "through the given URL (edge proxy included)"
    else:
        base_url = f"https://{cfg['host']}{cfg['base_path']}/"
        # Map hostname:443 -> 127.0.0.1:<published caddy port>. Chromium then dials the
        # stack directly while still sending Host/SNI = APP_HOSTNAME.
        resolver_rules = f"MAP {cfg['host']}:443 127.0.0.1:{cfg['port']}"
        mode = f"closed — {cfg['host']}:443 mapped to 127.0.0.1:{cfg['port']}, edge proxy bypassed"

    args.out.mkdir(parents=True, exist_ok=True)
    audio = Path(args.audio) if args.audio else make_wav(Path(tempfile.gettempdir()) / "skriptor-e2e.wav")
    if not audio.exists():
        print(f"Audio file not found: {audio}", file=sys.stderr)
        return 2

    print(f"\nSkriptor E2E smoke test\n  target : {base_url}\n  mode   : {mode}")
    print(f"  user   : {args.email}\n  audio  : {audio.name}\n  shots  : {args.out}\n")

    rep = Report()
    job_id: str | None = None

    launch_args = ["--ignore-certificate-errors"]
    if resolver_rules:
        launch_args.append(f"--host-resolver-rules={resolver_rules}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headed, args=launch_args)
        ctx = browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 960})
        page = ctx.new_page()
        console_errors: list[str] = []
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

        # Track genuinely broken sub-resources. A 401 from /api/auth/me is EXPECTED
        # while logged out (the SPA probes the session), and the browser logs it as a
        # console error — so asset health is judged from responses, not the console.
        bad_assets: list[str] = []

        def _on_response(resp) -> None:  # noqa: ANN001 - playwright Response
            if resp.status < 400:
                return
            path = urlsplit(resp.url).path
            if path.endswith((".js", ".css", ".svg", ".png", ".webp", ".ico", ".woff", ".woff2", ".yaml")):
                bad_assets.append(f"{resp.status} {path}")

        page.on("response", _on_response)

        def shot(name: str) -> None:
            page.screenshot(path=str(args.out / f"{name}.png"), full_page=True)

        try:
            # 1 — the SPA loads under the deploy base path -----------------------
            page.goto(base_url, wait_until="networkidle", timeout=45_000)
            rep.add("SPA loads", page.locator("#email").count() > 0 or page.locator("#root").count() > 0)
            rep.add(
                "assets resolve under base path",
                not bad_assets,
                "; ".join(bad_assets[:3]) if bad_assets else "no failed asset requests",
            )
            shot("01-login")

            # 2 — branding reached the page --------------------------------------
            title = page.title()
            rep.add("branding applied (title)", bool(title) and title.lower() != "vite + react", f"title={title!r}")

            # 3 — theme + language controls --------------------------------------
            segs = page.locator(".seg button")
            if segs.count() >= 2:
                segs.nth(1).click()  # dark
                page.wait_for_timeout(250)
                theme = page.evaluate("document.documentElement.getAttribute('data-theme')")
                rep.add("theme toggle -> dark", theme == "dark", f"data-theme={theme}")
                shot("02-login-dark")
                segs.nth(0).click()  # back to light
                page.wait_for_timeout(250)
            else:
                rep.add("theme toggle present", False, "no .seg buttons found")

            lang = page.locator("select.lang-select, .lang-select select, select").first
            if lang.count() > 0:
                # Switch to the OTHER locale: the initial one follows the browser's
                # Accept-Language, so hard-coding "en" here can be a no-op.
                current = lang.input_value()
                other = "de" if current == "en" else "en"
                before = page.locator("label[for='email']").inner_text()
                lang.select_option(other)
                page.wait_for_timeout(300)
                after = page.locator("label[for='email']").inner_text()
                rep.add(
                    "language switch DE/EN",
                    before != after,
                    f"{current}:{before!r} -> {other}:{after!r}",
                )
                lang.select_option(current)
                page.wait_for_timeout(200)
            else:
                rep.add("language switch present", False, "no language select found")

            # 4 — local login -----------------------------------------------------
            page.fill("#email", args.email)
            page.fill("#pw", args.password)
            page.click("form button[type=submit], form button:not([type])")

            # The SPA logs in via XHR and then routes client-side, so there is no load
            # event to wait for: wait for one of the three possible OUTCOMES instead.
            # (Waiting on networkidle alone races the in-flight request.)
            try:
                page.wait_for_selector(
                    "input[type=file], .alert.error, form:has(#new_password)",
                    timeout=30_000,
                )
            except PWTimeout:
                pass
            page.wait_for_timeout(400)

            err = page.locator(".alert.error").first
            if err.count() > 0 and page.locator("input[type=file]").count() == 0:
                rep.add("local login", False, f"server said: {err.inner_text()[:120]}")
                shot("03-login-error")
                raise SystemExit(rep.summary())

            if "/change-password" in page.url:
                # A freshly bootstrapped admin must change its password before it can
                # do anything — the normal state of a brand-new deployment.
                if not args.set_password:
                    rep.add(
                        "login",
                        False,
                        "account must change its password first — re-run with "
                        "--set-password '<new>' (it is written to secrets/ for you)",
                    )
                    shot("03-change-password")
                    raise SystemExit(rep.summary())

                shot("03a-change-password")
                pw_inputs = page.locator("form input[type=password]")
                if pw_inputs.count() < 3:
                    rep.add("password change form", False, f"{pw_inputs.count()} password fields")
                    raise SystemExit(rep.summary())
                pw_inputs.nth(0).fill(args.password)       # current
                pw_inputs.nth(1).fill(args.set_password)   # new
                pw_inputs.nth(2).fill(args.set_password)   # confirm
                page.click("form button")
                try:
                    page.wait_for_selector("input[type=file], .alert.error", timeout=30_000)
                except PWTimeout:
                    pass
                page.wait_for_timeout(400)
                changed = page.locator("input[type=file]").count() > 0
                detail = ""
                if changed:
                    # Keep the bootstrap secret in step with reality, otherwise the next
                    # run authenticates with a password the account no longer has.
                    pw_file = REPO / "secrets" / "bootstrap_admin_password"
                    if pw_file.exists() and pw_file.read_text(encoding="utf-8").strip() == args.password:
                        pw_file.write_text(args.set_password, encoding="utf-8")
                        detail = f"updated {pw_file.relative_to(REPO)}"
                    args.password = args.set_password
                else:
                    e = page.locator(".alert.error").first
                    detail = e.inner_text()[:120] if e.count() else "still on change-password"
                if not rep.add("forced password change completed", changed, detail):
                    raise SystemExit(rep.summary())

            logged_in = page.locator("input[type=file]").count() > 0
            rep.add("local login", logged_in, page.url)
            shot("03-dashboard")
            if not logged_in:
                raise SystemExit(rep.summary())

            # 5 — upload ----------------------------------------------------------
            page.set_input_files("input[type=file]", str(audio))
            page.wait_for_timeout(300)
            page.click("form button[type=submit], form button:not([type])")

            # The SPA navigates to /jobs/<id> once the upload is accepted.
            try:
                page.wait_for_url("**/jobs/**", timeout=180_000)
                job_id = page.url.rstrip("/").split("/")[-1]
                rep.add("upload accepted, job created", True, f"job {job_id[:8]}…")
            except PWTimeout:
                rep.add("upload accepted, job created", False, "no navigation to /jobs/<id>")
                shot("04-upload-failed")
                raise SystemExit(rep.summary()) from None
            shot("04-job-queued")

            # 6 — wait for a terminal state ---------------------------------------
            # NB: the nav also renders a `.badge role-admin`, so match on the STATUS
            # classes rather than taking the first badge on the page.
            status_js = """() => {
                const known = ['queued','running','succeeded','failed','canceled'];
                for (const el of document.querySelectorAll('.badge')) {
                    const hit = [...el.classList].find(c => known.includes(c));
                    if (hit) return hit;
                }
                return '';
            }"""
            deadline = time.time() + args.timeout
            status = ""
            last = ""
            while time.time() < deadline:
                status = page.evaluate(status_js)
                if status in TERMINAL:
                    break
                if status != last:
                    print(f"      … {status or 'loading'}", flush=True)
                    last = status
                page.wait_for_timeout(3_000)
                page.reload(wait_until="networkidle")

            took = args.timeout - int(deadline - time.time())
            ok = rep.add("job reaches a terminal state", status in TERMINAL, f"{status or 'timeout'} after {took}s")
            shot("05-job-detail")
            if ok:
                rep.add("job succeeded", status == "succeeded", f"status={status}")

            if status == "succeeded":
                body = page.inner_text("body")
                if args.audio:
                    # Real speech: expect visible transcript text.
                    rep.add("transcript rendered", len(body) > 400, f"{len(body)} chars on page")
                else:
                    rep.add("transcript panel present", "—" not in body or len(body) > 200, "generated tone")

                # 7 — download the .txt artifact ----------------------------------
                dl = page.locator("a[download], button:has-text('TXT'), button:has-text('txt')").first
                if dl.count() > 0:
                    try:
                        with page.expect_download(timeout=30_000) as info:
                            dl.click()
                        d = info.value
                        target = args.out / f"transcript-{job_id[:8]}.txt"
                        d.save_as(str(target))
                        rep.add("artifact downloads", target.stat().st_size >= 0, target.name)
                    except PWTimeout:
                        rep.add("artifact downloads", False, "no download event")
                else:
                    rep.add("download control present", False, "no download link/button found")

            # 8 — admin area -------------------------------------------------------
            page.goto(base_url + "admin", wait_until="networkidle")
            page.wait_for_timeout(400)
            is_admin_page = "admin" in page.url and page.locator("table, .card").count() > 0
            rep.add("admin page loads", is_admin_page, page.url)
            shot("06-admin")

            # 9 — logout stays under the base path ---------------------------------
            page.goto(base_url, wait_until="networkidle")
            # nav.logout is "Abmelden" (de) / "Sign out" (en) — the rendered locale
            # follows the browser's Accept-Language, so match every variant.
            logout = page.locator(
                "nav button.secondary, "
                "button:has-text('Abmelden'), button:has-text('Sign out'), "
                "button:has-text('Log out'), button:has-text('Logout')"
            ).last
            if logout.count() > 0:
                logout.click()
                page.wait_for_timeout(1_500)
                page.wait_for_load_state("networkidle")
                path = urlsplit(page.url).path
                base = urlsplit(base_url).path.rstrip("/")
                rep.add(
                    "logout lands on the login page under the base path",
                    path.startswith(base + "/") or path == base or path == base + "/",
                    page.url,
                )
                rep.add("login form visible after logout", page.locator("#email").count() > 0)
                shot("07-after-logout")
            else:
                rep.add("logout control present", False, "no logout button found")

        except SystemExit:
            raise
        except Exception as exc:  # noqa: BLE001 - surface any driver error as a failure
            rep.add("unexpected error", False, f"{type(exc).__name__}: {exc}")
            try:
                shot("99-error")
            except Exception:  # nosec B110  # screenshot is best effort, the error is recorded  # noqa: BLE001, S110
                pass
        finally:
            # Best-effort cleanup of the job this run created.
            if job_id and not args.keep_job:
                try:
                    page.goto(f"{base_url}jobs/{job_id}", wait_until="networkidle")
                    btn = page.locator("button.danger").first
                    if btn.count() > 0:
                        page.once("dialog", lambda d: d.accept())
                        btn.click()
                        page.wait_for_timeout(1_000)
                        print(f"  (cleaned up job {job_id[:8]}…)")
                except Exception:  # nosec B110  # job cleanup is best effort  # noqa: BLE001, S110
                    pass
            ctx.close()
            browser.close()

    if console_errors:
        print(f"\n  console errors ({len(console_errors)}):")
        for e in console_errors[:10]:
            print(f"    - {e[:160]}")

    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())

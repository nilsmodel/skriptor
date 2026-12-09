import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { useEffect } from "react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import type { AuthConfig, Me } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import Login from "./Login";

// The auth state is driven per test; branding, theme and the header controls are stubbed.
const auth = vi.hoisted(() => ({
  me: null as Me | null,
  config: null as AuthConfig | null,
  loading: false,
  setMe: vi.fn(),
}));
vi.mock("../auth", () => ({
  useAuth: () => ({ me: auth.me, config: auth.config, loading: auth.loading, setMe: auth.setMe }),
}));
vi.mock("../branding", () => ({
  useBranding: () => ({ branding: { name: "Skriptor", org_short: "Skriptor" }, logoSrc: () => "" }),
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));

const ME: Me = {
  id: "u1",
  email: "person@example.com",
  display_name: null,
  role: "user",
  auth_method: "local",
  must_change_password: false,
  totp_enabled: false,
};

const requests: { method: string; path: string; body: unknown }[] = [];
let responses: (() => Promise<Response>)[];
// Every location the router showed, in order.
const visited: string[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  visited.length = 0;
  auth.me = null;
  auth.config = { oidc_enabled: false, oidc_display_name: "", local_login_enabled: true };
  auth.loading = false;
  auth.setMe.mockReset();
  responses = [async () => json(ME)];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      requests.push({
        method: (init.method || "GET").toUpperCase(),
        path: url.replace(/^.*\/api/, ""),
        body: init.body ? JSON.parse(String(init.body)) : null,
      });
      return (responses.length > 1 ? responses.shift()! : responses[0])();
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// Records the locations and offers the browser's Back button.
function History() {
  const location = useLocation();
  const navigate = useNavigate();
  useEffect(() => {
    visited.push(location.pathname + location.search);
  }, [location]);
  return <button onClick={() => navigate(-1)}>Back</button>;
}

// `earlier`: the pages in the history before the login page.
function renderLogin(
  entry: string | { pathname: string; search?: string; state: unknown } = "/login",
  earlier: string[] = [],
) {
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={[...earlier, entry]}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/" element={<p>Start page</p>} />
          <Route path="/admin" element={<p>Admin page</p>} />
          <Route path="/change-password" element={<p>Password page</p>} />
          <Route path="/retention" element={<p>Retention page</p>} />
        </Routes>
        <History />
      </MemoryRouter>
    </I18nProvider>,
  );
}

function signIn(email = "person@example.com", password = "my-password") {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("Login: password sign-in", () => {
  it("signs in and returns to the page that asked for it", async () => {
    renderLogin({ pathname: "/login", state: { from: "/admin?approval=pending" } });
    signIn();
    expect(await screen.findByText("Admin page")).toBeInTheDocument();
    expect(requests).toEqual([
      {
        method: "POST",
        path: "/auth/login",
        body: { email: "person@example.com", password: "my-password" },
      },
    ]);
    expect(auth.setMe).toHaveBeenCalledWith(ME);
  });

  it("replaces the login page in the history, so Back does not return to the form", async () => {
    renderLogin({ pathname: "/login", state: { from: "/admin" } }, ["/retention"]);
    signIn();
    expect(await screen.findByText("Admin page")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByText("Retention page")).toBeInTheDocument();
    expect(visited).toEqual(["/login", "/admin", "/retention"]);
  });

  it.each(["//evil.example.com/x", "https://evil.example.com/x", "evil"])(
    "goes to the start page instead of another host or a relative path (%s)",
    async (from) => {
      renderLogin({ pathname: "/login", state: { from } });
      signIn();
      expect(await screen.findByText("Start page")).toBeInTheDocument();
      expect(visited).toEqual(["/login", "/"]);
    },
  );

  it("sends an account with a forced password change to that page first", async () => {
    responses = [async () => json({ ...ME, must_change_password: true })];
    renderLogin({ pathname: "/login", state: { from: "/admin" } });
    signIn();
    expect(await screen.findByText("Password page")).toBeInTheDocument();
  });

  it("asks for the 2FA code when the server requires it and sends it along", async () => {
    responses = [
      async () =>
        new Response(JSON.stringify({ detail: "TOTP code required" }), {
          status: 401,
          headers: { "X-Reason": "totp-required" },
        }),
      async () => json(ME),
    ];
    renderLogin();
    expect(screen.queryByLabelText("Verification code (authenticator app)")).toBeNull();
    signIn();

    const code = await screen.findByLabelText("Verification code (authenticator app)");
    // Announced, and the new field takes the focus from the submit button.
    expect(screen.getByRole("alert")).toHaveTextContent("Please enter the code from your authenticator app.");
    expect(code).toHaveFocus();
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    fireEvent.change(code, { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Start page")).toBeInTheDocument();
    expect(requests.map((r) => r.body)).toEqual([
      { email: "person@example.com", password: "my-password" },
      { email: "person@example.com", password: "my-password", totp_code: "123456" },
    ]);
  });

  it("shows the server's refusal, in German, and stays on the page", async () => {
    responses = [async () => json({ detail: "E-Mail oder Passwort ungültig" }, 401)];
    renderLogin();
    signIn("person@example.com", "wrong");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("E-Mail oder Passwort ungültig");
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(screen.queryByLabelText("Verification code (authenticator app)")).toBeNull();
    expect(auth.setMe).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });

  it("shows a failed sign-in's error instead of the notice", async () => {
    responses = [async () => json({ detail: "Invalid email or password" }, 401)];
    renderLogin("/login?notice=account_deleted");
    expect(screen.getByText("Your account and your data have been deleted.")).toHaveClass("alert", "success");
    signIn("person@example.com", "wrong");
    expect(await screen.findByText("Invalid email or password")).toHaveClass("alert", "error");
    expect(screen.queryByText("Your account and your data have been deleted.")).toBeNull();
  });

  it("shows a generic error when the server cannot be reached", async () => {
    responses = [
      async () => {
        throw new TypeError("Failed to fetch");
      },
    ];
    renderLogin();
    signIn();
    expect(await screen.findByText("Unexpected error.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
  });

  // Starlette answers an unhandled exception in English plain text.
  it("does not mark the plain text of a server crash as German", async () => {
    responses = [async () => new Response("Internal Server Error", { status: 500 })];
    renderLogin();
    signIn();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Internal Server Error$/);
    expect(alert).not.toHaveAttribute("lang");
  });

  it("shows that it is signing in and blocks a second submit", async () => {
    let release: (r: Response) => void = () => {};
    responses = [() => new Promise<Response>((resolve) => (release = resolve))];
    renderLogin();
    signIn();
    expect(await screen.findByRole("button", { name: "Signing in …" })).toBeDisabled();
    release(json(ME));
    expect(await screen.findByText("Start page")).toBeInTheDocument();
  });
});

describe("Login: already signed in", () => {
  it("goes on to the page that asked for the sign-in", async () => {
    auth.me = ME;
    renderLogin({ pathname: "/login", state: { from: "/admin" } });
    expect(await screen.findByText("Admin page")).toBeInTheDocument();
    expect(requests).toEqual([]);
  });

  it("never returns to the login page itself", async () => {
    auth.me = ME;
    renderLogin({ pathname: "/login", state: { from: "/login?notice=account_deleted" } });
    expect(await screen.findByText("Start page")).toBeInTheDocument();
    // Straight to the start page, not through the login page named in `from`.
    expect(visited).toEqual(["/login", "/"]);
  });

  it("waits until the session is known", () => {
    auth.me = ME;
    auth.loading = true;
    renderLogin({ pathname: "/login", state: { from: "/admin" } });
    expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("Admin page")).toBeNull();
  });
});

describe("Login: errors from the SSO sign-in", () => {
  it("explains a known error code", () => {
    renderLogin("/login?error=rate");
    expect(screen.getByRole("alert")).toHaveTextContent("Too many sign-in attempts. Please try again in a minute.");
  });

  it("shows the generic error for an unknown code instead of the URL's text", () => {
    renderLogin("/login?error=Call%20us%20at%20555-0100");
    expect(screen.getByText("Sign-in failed.")).toBeInTheDocument();
    expect(screen.queryByText(/555-0100/)).toBeNull();
    expect(screen.queryByText(/login\.errors/)).toBeNull();
  });
});

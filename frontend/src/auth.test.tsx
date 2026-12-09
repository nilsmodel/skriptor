import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import type { AuthConfig, Me } from "./api";
import { AuthProvider, useAuth } from "./auth";
import { json } from "./test/retentionFixtures";

const ME: Me = {
  id: "u1",
  email: "ada@example.com",
  display_name: "Ada",
  role: "user",
  auth_method: "local",
  must_change_password: false,
  totp_enabled: false,
};
const CONFIG: AuthConfig = { oidc_enabled: true, oidc_display_name: "Example SSO", local_login_enabled: true };

type Reply = () => Response | Promise<Response>;
let replies: Record<string, Reply>;
const calls: string[] = [];

beforeEach(() => {
  calls.length = 0;
  replies = {
    "GET /auth/config": () => json(CONFIG),
    "GET /auth/me": () => json(ME),
    "POST /auth/logout": () => json({ logout_url: null }),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const key = `${init.method} ${url.replace(/^.*\/api/, "")}`;
      calls.push(key);
      const reply = replies[key];
      if (!reply) throw new Error(`unexpected request ${key}`);
      return reply();
    }),
  );
  // The redirects after a logout are same-document URLs here (jsdom performs only
  // fragment navigations), so the final location shows where the browser was sent.
  window.history.replaceState(null, "", "/login#before");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  window.history.replaceState(null, "", "/");
});

function Probe() {
  const { me, config, loading, refresh, logout, setMe } = useAuth();
  // Counts finished refreshes, so a test knows when one that changes nothing is done.
  const [refreshed, setRefreshed] = useState(0);
  return (
    <div>
      <span data-testid="state">{loading ? "loading" : (me?.email ?? "signed out")}</span>
      <span data-testid="config">{config ? config.oidc_display_name : "no config"}</span>
      <span data-testid="refreshed">{refreshed}</span>
      <button onClick={() => void refresh().then(() => setRefreshed((n) => n + 1))}>refresh</button>
      <button onClick={() => void logout()}>logout</button>
      <button onClick={() => setMe(null)}>forget</button>
    </div>
  );
}

function renderProbe() {
  render(
    <AuthProvider>
      <Probe />
    </AuthProvider>,
  );
}

const state = () => screen.getByTestId("state").textContent;
const config = () => screen.getByTestId("config").textContent;

async function signedIn() {
  renderProbe();
  await waitFor(() => expect(state()).toBe("ada@example.com"));
}

describe("AuthProvider start-up", () => {
  it("is loading until the sign-in config and the account are known", async () => {
    let answer!: (r: Response) => void;
    replies["GET /auth/me"] = () => new Promise<Response>((r) => (answer = r));
    renderProbe();
    expect(state()).toBe("loading");
    await waitFor(() => expect(config()).toBe("Example SSO"));
    expect(state()).toBe("loading");
    answer(json(ME));
    await waitFor(() => expect(state()).toBe("ada@example.com"));
    expect(calls).toEqual(["GET /auth/config", "GET /auth/me"]);
  });

  it("is signed out when the session is not valid", async () => {
    replies["GET /auth/me"] = () => json({ detail: "not authenticated" }, 401);
    renderProbe();
    await waitFor(() => expect(state()).toBe("signed out"));
    expect(config()).toBe("Example SSO");
  });

  it("still loads the account when the sign-in config fails", async () => {
    replies["GET /auth/config"] = () => json({ detail: "down" }, 500);
    await signedIn();
    expect(config()).toBe("no config");
  });
});

describe("refresh", () => {
  it("takes the server's current account", async () => {
    await signedIn();
    replies["GET /auth/me"] = () => json({ ...ME, email: "ada.lovelace@example.com" });
    fireEvent.click(screen.getByText("refresh"));
    await waitFor(() => expect(state()).toBe("ada.lovelace@example.com"));
  });

  it("signs out on 401 only, and keeps the account on other failures", async () => {
    await signedIn();
    replies["GET /auth/me"] = () => json({ detail: "boom" }, 500);
    fireEvent.click(screen.getByText("refresh"));
    await waitFor(() => expect(screen.getByTestId("refreshed")).toHaveTextContent("1"));
    expect(state()).toBe("ada@example.com");

    replies["GET /auth/me"] = () => {
      throw new TypeError("Failed to fetch");
    };
    fireEvent.click(screen.getByText("refresh"));
    await waitFor(() => expect(screen.getByTestId("refreshed")).toHaveTextContent("2"));
    expect(state()).toBe("ada@example.com");
    expect(calls.filter((c) => c === "GET /auth/me")).toHaveLength(3);

    replies["GET /auth/me"] = () => json({ detail: "expired" }, 401);
    fireEvent.click(screen.getByText("refresh"));
    await waitFor(() => expect(state()).toBe("signed out"));
  });

  it("lets a page replace the account", async () => {
    await signedIn();
    fireEvent.click(screen.getByText("forget"));
    expect(state()).toBe("signed out");
  });
});

describe("logout", () => {
  it("continues to the identity provider's logout when the server names one", async () => {
    replies["POST /auth/logout"] = () => json({ logout_url: `${window.location.origin}/login#idp-logout` });
    await signedIn();
    fireEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(state()).toBe("signed out"));
    expect(calls).toContain("POST /auth/logout");
    // Not followed by the redirect to the login page (that would drop the fragment).
    expect(window.location.href).toBe(`${window.location.origin}/login#idp-logout`);
  });

  it("goes to the login page without an identity provider logout", async () => {
    await signedIn();
    fireEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(window.location.href).toBe(`${window.location.origin}/login`));
    expect(state()).toBe("signed out");
  });

  it("goes to the login page on 204", async () => {
    replies["POST /auth/logout"] = () => new Response(null, { status: 204 });
    await signedIn();
    fireEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(window.location.href).toBe(`${window.location.origin}/login`));
    expect(state()).toBe("signed out");
  });

  it("forgets the account and goes to the login page when the logout request fails", async () => {
    replies["POST /auth/logout"] = () => json({ detail: "csrf" }, 403);
    await signedIn();
    fireEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(window.location.href).toBe(`${window.location.origin}/login`));
    expect(state()).toBe("signed out");
    expect(calls).toContain("POST /auth/logout");
  });

  it("keeps the deploy base path in the login URL", async () => {
    vi.stubEnv("BASE_URL", "/whisperx/");
    window.history.replaceState(null, "", "/whisperx/login#before");
    await signedIn();
    fireEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(window.location.href).toBe(`${window.location.origin}/whisperx/login`));
  });
});

describe("useAuth", () => {
  it("refuses to work outside the provider", () => {
    const quiet = (e: ErrorEvent) => e.preventDefault();
    window.addEventListener("error", quiet);
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      expect(() => render(<Probe />)).toThrow("useAuth outside provider");
    } finally {
      window.removeEventListener("error", quiet);
      consoleError.mockRestore();
    }
  });
});

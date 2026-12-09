import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import type * as ReactDomClient from "react-dom/client";
import { json } from "./test/retentionFixtures";

// The real react-dom/client, with createRoot recorded so the test can check the
// target element and unmount the app afterwards.
const roots = vi.hoisted(() => ({ targets: [] as Element[], mounted: [] as { unmount(): void }[] }));
vi.mock("react-dom/client", async (importOriginal) => {
  const actual = await importOriginal<typeof ReactDomClient>();
  const createRoot: typeof actual.createRoot = (container, options) => {
    const root = actual.createRoot(container, options);
    roots.targets.push(container as Element);
    roots.mounted.push(root);
    return root;
  };
  return { ...actual, createRoot, default: { ...actual, createRoot } };
});

const calls: string[] = [];

beforeEach(() => {
  // A visitor without a language of their own: nothing stored, and a browser
  // language the interface does not offer.
  localStorage.clear();
  vi.spyOn(navigator, "language", "get").mockReturnValue("ja-JP");
  document.body.innerHTML = '<div id="root"></div>';
  window.history.replaceState(null, "", "/account");
  calls.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      const key = `${init.method} ${url.replace(/^.*\/api/, "")}`;
      calls.push(key);
      if (key === "GET /branding")
        return json({
          name: "Acme Transcribe",
          org: "Acme Inc.",
          org_short: "Acme",
          org_url: "",
          logo_light: "acme.svg",
          logo_dark: "acme-dark.svg",
          primary: "#ff0000",
          primary_dark: "#880000",
          support_email: "",
          default_locale: "en",
        });
      if (key === "GET /auth/config")
        return json({ oidc_enabled: false, oidc_display_name: "", local_login_enabled: true });
      if (key === "GET /auth/me") return json({ detail: "not authenticated" }, 401);
      return json({ detail: `unexpected ${key}` }, 500);
    }),
  );
});

afterEach(() => {
  act(() => roots.mounted.forEach((r) => r.unmount()));
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("entry point", () => {
  it("mounts the app with its providers into #root", async () => {
    await act(async () => {
      await import("./main");
    });
    const container = document.getElementById("root")!;
    expect(roots.targets).toEqual([container]);

    // Signed out: the router sends the visitor from /account to the login page,
    // which is rendered inside #root with the server's branding, in the
    // operator's default language (default_locale "en"), which is not stored.
    await waitFor(() => expect(window.location.pathname).toBe("/login"));
    const title = await screen.findByRole("heading", { name: "Sign in" });
    expect(container).toContainElement(title);
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe("Sign in – Acme Transcribe"));
    expect(document.documentElement).toHaveAttribute("lang", "en");
    expect(localStorage.getItem("skriptor.locale")).toBeNull();
    expect(document.documentElement.style.getPropertyValue("--brand")).toBe("#ff0000");
    expect(calls).toEqual(expect.arrayContaining(["GET /branding", "GET /auth/config", "GET /auth/me"]));
  });
});

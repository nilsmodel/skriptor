import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { I18nProvider } from "../i18n";
import { adminSettings, json } from "../test/retentionFixtures";
import PilotSettings from "./PilotSettings";

const requests: { method: string; path: string; body: unknown }[] = [];
let pilot = false;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  requests.length = 0;
  pilot = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      const method = (init.method || "GET").toUpperCase();
      const body = init.body ? JSON.parse(String(init.body)) : null;
      requests.push({ method, path, body });
      if (method === "PUT") pilot = Boolean(body?.pilot_mode);
      return json({ ...adminSettings(), pilot_mode: pilot, pilot_mode_env: false });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Admin: pilot mode card", () => {
  it("switches pilot mode at runtime, and only pilot mode", async () => {
    render(
      <I18nProvider>
        <PilotSettings />
      </I18nProvider>,
    );
    const box = await screen.findByRole("checkbox", { name: "Neue SSO-Konten erst nach Freigabe zulassen" });
    expect(box).not.toBeChecked();
    expect(screen.getByText("Startwert aus der .env (PILOT_MODE): aus")).toBeInTheDocument();

    fireEvent.click(box);
    expect(await screen.findByText("Pilotbetrieb eingeschaltet.")).toBeInTheDocument();
    expect(box).toBeChecked();
    // The retention policy is not sent along (it may be locked to .env).
    expect(requests).toContainEqual({ method: "PUT", path: "/admin/settings", body: { pilot_mode: true } });

    fireEvent.click(box);
    await waitFor(() => expect(box).not.toBeChecked());
    expect(screen.getByText("Pilotbetrieb ausgeschaltet.")).toBeInTheDocument();
  });

  it("says that pilot mode has no effect without SSO", async () => {
    render(
      <I18nProvider>
        <PilotSettings ssoEnabled={false} />
      </I18nProvider>,
    );
    expect(await screen.findByText(/Single Sign-on ist nicht eingerichtet/)).toBeInTheDocument();
  });

  it("shows an error when the settings cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "kaputt" }, 500)));
    render(
      <I18nProvider>
        <PilotSettings />
      </I18nProvider>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("kaputt");
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});

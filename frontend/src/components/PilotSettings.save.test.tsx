import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { I18nProvider } from "../i18n";
import { adminSettings, json } from "../test/retentionFixtures";
import PilotSettings from "./PilotSettings";

let saved: () => Promise<Response>;
let envOn: boolean;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  envOn = false;
  saved = async () => json({ ...adminSettings(), pilot_mode: true, pilot_mode_env: envOn });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init: RequestInit = {}) =>
      init.method === "PUT" ? saved() : json({ ...adminSettings(), pilot_mode: false, pilot_mode_env: envOn }),
    ),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderCard() {
  render(
    <I18nProvider>
      <PilotSettings ssoEnabled />
    </I18nProvider>,
  );
}

const box = () => screen.findByRole("checkbox", { name: "Admit new SSO accounts only after approval" });

describe("Admin: saving pilot mode", () => {
  it("names the start value from .env when it is on", async () => {
    envOn = true;
    renderCard();
    expect(await screen.findByText("Initial value from .env (PILOT_MODE): on")).toBeInTheDocument();
    // SSO is set up: no note that pilot mode has no effect.
    expect(screen.queryByText(/Single sign-on is not set up/)).toBeNull();
  });

  it("describes the switch with what it does to mail and waiting accounts", async () => {
    renderCard();
    expect(await box()).toHaveAccessibleDescription(
      /^If e-mail \(SMTP\) is set up, the admins get an e-mail .* keeps waiting accounts waiting until they are approved or rejected\.$/,
    );
  });

  it("blocks the switch while saving", async () => {
    let release: (r: Response) => void = () => {};
    saved = () => new Promise<Response>((resolve) => (release = resolve));
    renderCard();
    const checkbox = await box();
    // A live region inserted together with its text is not announced reliably:
    // the message goes into one that is already there.
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox).toBeDisabled());
    release(json({ ...adminSettings(), pilot_mode: true, pilot_mode_env: false }));
    expect(await screen.findByText("Pilot mode switched on.")).toHaveClass("alert", "success");
    expect(screen.getByRole("status")).toBe(status);
    expect(status).toHaveTextContent(/^Pilot mode switched on\.$/);
    expect(checkbox).toBeEnabled();
  });

  it("shows the API's reason when the switch is refused and keeps the state", async () => {
    saved = async () => json({ detail: [{ msg: "Value error, pilot mode is fixed here" }] }, 422);
    renderCard();
    const checkbox = await box();
    fireEvent.click(checkbox);
    expect(await screen.findByText("pilot mode is fixed here")).toHaveClass("alert", "error");
    // Focus stays on the unchanged checkbox: the reason must be announced.
    expect(screen.getByRole("alert")).toHaveTextContent("pilot mode is fixed here");
    expect(checkbox).not.toBeChecked();
    expect(checkbox).toBeEnabled();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    // Request validation: Pydantic's messages are English, so no German lang.
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
  });

  it("marks the server's own refusal as German", async () => {
    saved = async () => json({ detail: "CSRF-Prüfung fehlgeschlagen" }, 403);
    renderCard();
    fireEvent.click(await box());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("CSRF-Prüfung fehlgeschlagen");
    // German on the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
  });

  it("shows a generic error when the server cannot be reached", async () => {
    saved = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderCard();
    fireEvent.click(await box());
    expect(await screen.findByText("Action failed.")).toHaveClass("alert", "error");
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
  });
});

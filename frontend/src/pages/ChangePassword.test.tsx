import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import type { Me } from "../api";
import { I18nProvider } from "../i18n";
import { json } from "../test/retentionFixtures";
import ChangePassword from "./ChangePassword";

const auth = vi.hoisted(() => ({ me: null as Me | null, setMe: vi.fn() }));
vi.mock("../auth", () => ({ useAuth: () => ({ me: auth.me, setMe: auth.setMe }) }));

const ME: Me = {
  id: "u1",
  email: "person@example.com",
  display_name: null,
  role: "user",
  auth_method: "local",
  must_change_password: true,
  totp_enabled: false,
};

const requests: { method: string; path: string; body: unknown }[] = [];
let respond: () => Promise<Response>;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  requests.length = 0;
  auth.me = { ...ME };
  auth.setMe.mockReset();
  respond = async () => json({ ...ME, must_change_password: false });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      requests.push({
        method: (init.method || "GET").toUpperCase(),
        path,
        body: init.body ? JSON.parse(String(init.body)) : null,
      });
      return respond();
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// The browser's Back button.
function Back() {
  const navigate = useNavigate();
  return <button onClick={() => navigate(-1)}>Back</button>;
}

function renderPage() {
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={["/account", "/change-password"]}>
        <Routes>
          <Route path="/change-password" element={<ChangePassword />} />
          <Route path="/" element={<p>Start page</p>} />
          <Route path="/account" element={<p>Account page</p>} />
        </Routes>
        <Back />
      </MemoryRouter>
    </I18nProvider>,
  );
}

// Password fields have no role: find them by their label, as a screen reader names them.
const input = (label: string) => screen.getByLabelText(label);

function fill(current: string, next: string, confirm: string) {
  fireEvent.change(input("Current password"), { target: { value: current } });
  fireEvent.change(input("New password"), { target: { value: next } });
  fireEvent.change(input("Confirm new password"), { target: { value: confirm } });
}

const submit = () => fireEvent.click(screen.getByRole("button", { name: "Change password" }));

describe("Change password", () => {
  it("asks for a new password before continuing when the change is forced", () => {
    renderPage();
    expect(screen.getByRole("heading", { name: "Change password" })).toBeInTheDocument();
    expect(screen.getByText("Please set a new password before continuing.")).toBeInTheDocument();
    expect(input("Current password")).toHaveAttribute("autocomplete", "current-password");
    expect(input("New password")).toHaveAttribute("autocomplete", "new-password");
  });

  it("names each password field by its label and the new one by its rule", () => {
    renderPage();
    const fields = ["Current password", "New password", "Confirm new password"].map(input);
    expect(new Set(fields).size).toBe(3);
    expect(input("New password")).toHaveAccessibleDescription("At least 12 characters.");
  });

  it("uses the plain subtitle for a voluntary change", () => {
    auth.me = { ...ME, must_change_password: false };
    renderPage();
    expect(screen.getByText("Choose a new password.")).toBeInTheDocument();
    expect(screen.queryByText(/before continuing/)).toBeNull();
  });

  it("refuses different new passwords without asking the server", () => {
    renderPage();
    fill("old-pw", "new-password-1", "new-password-2");
    submit();
    expect(screen.getByRole("alert")).toHaveTextContent("The new passwords do not match.");
    expect(requests).toEqual([]);
  });

  it("announces the same mismatch again on the next try", () => {
    renderPage();
    fill("old-pw", "new-password-1", "new-password-2");
    submit();
    const first = screen.getByRole("alert");
    submit();
    // A new alert node: an unchanged one would stay silent.
    expect(first).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("The new passwords do not match.");
  });

  it("changes the password, updates the session and goes to the start page", async () => {
    renderPage();
    fill("old-pw", "new-password-1", "new-password-1");
    submit();
    expect(await screen.findByText("Start page")).toBeInTheDocument();
    expect(requests).toEqual([
      {
        method: "POST",
        path: "/auth/change-password",
        body: { current_password: "old-pw", new_password: "new-password-1" },
      },
    ]);
    expect(auth.setMe).toHaveBeenCalledWith(expect.objectContaining({ must_change_password: false }));

    // The form was replaced in the history: Back leads to the page before it.
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(await screen.findByText("Account page")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Change password" })).toBeNull();
  });

  it("shows that it is saving and blocks a second submit", async () => {
    let release: (r: Response) => void = () => {};
    respond = () => new Promise<Response>((resolve) => (release = resolve));
    renderPage();
    fill("old-pw", "new-password-1", "new-password-1");
    submit();
    const busy = await screen.findByRole("button", { name: "Saving …" });
    expect(busy).toBeDisabled();
    release(json({ detail: "Current password is wrong" }, 400));
    expect(await screen.findByRole("button", { name: "Change password" })).toBeEnabled();
  });

  it("shows the server's message, in German, and stays on the page", async () => {
    respond = async () => json({ detail: "Aktuelles Passwort ist falsch" }, 400);
    renderPage();
    fill("bad-pw", "new-password-1", "new-password-1");
    submit();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Aktuelles Passwort ist falsch");
    // The server writes German also to the English page (WCAG 3.1.2).
    expect(alert).toHaveAttribute("lang", "de");
    expect(screen.queryByText("Start page")).toBeNull();
    expect(auth.setMe).not.toHaveBeenCalled();
  });

  it("joins the reasons of a refused password, the server's German", async () => {
    const rules = ["Passwort muss mindestens 12 Zeichen lang sein.", "Dieses Passwort taucht in Datenlecks auf."];
    respond = async () => json({ detail: rules }, 422);
    renderPage();
    fill("old-pw", "short", "short");
    submit();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Passwort muss mindestens 12 Zeichen lang sein. Dieses Passwort taucht in Datenlecks auf.",
    );
    expect(alert).toHaveAttribute("lang", "de");
  });

  // A field over the server's length limit: Pydantic's English, not German.
  it("shows the messages of a request validation error without marking them German", async () => {
    const msg = "String should have at most 1024 characters";
    respond = async () => json({ detail: [{ type: "string_too_long", loc: ["body", "new_password"], msg }] }, 422);
    renderPage();
    fill("old-pw", "new-password-1", "new-password-1");
    submit();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("String should have at most 1024 characters");
    expect(alert).not.toHaveAttribute("lang");
  });

  it("falls back to a generic message when the request fails", async () => {
    respond = async () => {
      throw new TypeError("Failed to fetch");
    };
    renderPage();
    fill("old-pw", "new-password-1", "new-password-1");
    submit();
    expect(await screen.findByText("Unexpected error.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).not.toHaveAttribute("lang");
    await waitFor(() => expect(screen.getByRole("button", { name: "Change password" })).toBeEnabled());
  });
});

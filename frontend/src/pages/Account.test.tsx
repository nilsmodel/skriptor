import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Me } from "../api";
import { I18nProvider } from "../i18n";
import Account from "./Account";

const { me, setMe } = vi.hoisted(() => ({
  me: {
    id: "u1",
    email: "user@example.com",
    display_name: null,
    role: "user",
    auth_method: "local",
    must_change_password: false,
    totp_enabled: false,
  } as Me,
  setMe: vi.fn(),
}));

vi.mock("../auth", () => ({ useAuth: () => ({ me, setMe }) }));

const requests: { path: string; body: unknown }[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "de");
  requests.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      const path = url.replace(/^.*\/api/, "");
      requests.push({ path, body: init.body ? JSON.parse(String(init.body)) : null });
      const payload =
        path === "/auth/totp/setup"
          ? { secret: "JBSWY3DPEHPK3PXP", provisioning_uri: "otpauth://totp/example" }
          : { ...me, totp_enabled: true };
      return new Response(JSON.stringify(payload), { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Account: enabling 2FA", () => {
  it("re-authenticates with the password together with the code", async () => {
    render(
      <I18nProvider>
        <MemoryRouter>
          <Account />
        </MemoryRouter>
      </I18nProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Zwei-Faktor-Anmeldung einrichten" }));
    const password = await screen.findByPlaceholderText("Passwort");
    expect(password).toHaveAttribute("type", "password");
    fireEvent.change(password, { target: { value: "my-account-password" } });
    fireEvent.change(screen.getByPlaceholderText("6-stelliger Code"), { target: { value: "123456" } });
    fireEvent.click(screen.getByRole("button", { name: "Aktivieren" }));

    await waitFor(() => expect(setMe).toHaveBeenCalled());
    expect(requests.at(-1)).toEqual({
      path: "/auth/totp/enable",
      body: { password: "my-account-password", code: "123456" },
    });
  });
});

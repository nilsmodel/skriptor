import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { AuthConfig } from "../api";
import { I18nProvider } from "../i18n";
import Login from "./Login";

// Only the auth state matters here; branding, theme and the header controls are stubbed.
const auth = vi.hoisted(() => ({
  state: { config: null as AuthConfig | null, loading: false },
}));

vi.mock("../auth", () => ({
  useAuth: () => ({ me: null, setMe: () => {}, ...auth.state }),
}));
vi.mock("../branding", () => ({
  useBranding: () => ({ branding: { name: "Skriptor", org_short: "Skriptor" }, logoSrc: () => "" }),
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));

function renderLogin(config: AuthConfig | null, loading = false, path = "/login") {
  auth.state = { config, loading };
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={[path]}>
        <Login />
      </MemoryRouter>
    </I18nProvider>,
  );
}

const SSO = { oidc_enabled: true, oidc_display_name: "Example SSO" };

describe("Login page", () => {
  beforeEach(() => localStorage.setItem("skriptor.locale", "en"));

  it("shows the password form and the SSO button when both are enabled", () => {
    renderLogin({ ...SSO, local_login_enabled: true });
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    expect(screen.getByText("or")).toBeInTheDocument();
    const sso = screen.getByRole("button", { name: "Sign in with Example SSO" });
    expect(sso).toHaveClass("secondary");
  });

  it("hides the password form and the divider in SSO-only operation", () => {
    renderLogin({ ...SSO, local_login_enabled: false });
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Email")).not.toBeInTheDocument();
    expect(screen.queryByText("or")).not.toBeInTheDocument();
    // The only way in, so it gets the primary style.
    const sso = screen.getByRole("button", { name: "Sign in with Example SSO" });
    expect(sso).not.toHaveClass("secondary");
  });

  it("keeps the password form when the auth config could not be loaded", () => {
    renderLogin(null);
    expect(screen.getByLabelText("Password")).toBeInTheDocument();
    expect(screen.queryByText("or")).not.toBeInTheDocument();
  });

  it("confirms a deleted account, and ignores unknown notices", () => {
    renderLogin(null, false, "/login?notice=account_deleted");
    expect(screen.getByText("Your account and your data have been deleted.")).toBeInTheDocument();
  });

  it("explains a refused SSO sign-in without the required role", () => {
    renderLogin({ ...SSO, local_login_enabled: false }, false, "/login?error=role");
    expect(screen.getByText(/lacks the role for this application/)).toBeInTheDocument();
  });

  it("shows no text for an unknown notice", () => {
    renderLogin(null, false, "/login?notice=<b>hi</b>");
    expect(document.querySelector(".alert")).toBeNull();
  });

  it("renders no password form while the auth config is still loading", () => {
    renderLogin(null, true);
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  });
});

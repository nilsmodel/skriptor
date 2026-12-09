import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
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
const brand = vi.hoisted(() => ({ privacy_url: "", imprint_url: "" }));
vi.mock("../branding", () => ({
  useBranding: () => ({ branding: { name: "Skriptor", org_short: "Skriptor", ...brand }, logoSrc: () => "" }),
}));
vi.mock("../theme", () => ({ useTheme: () => ({ resolved: "light" }) }));
vi.mock("../components/Controls", () => ({ Controls: () => null }));
// The SSO button leaves the SPA for the identity provider.
const nav = vi.hoisted(() => ({ goTo: vi.fn() }));
vi.mock("../navigation", () => nav);

function renderLogin(config: AuthConfig | null, loading = false, path = "/login", from?: string) {
  auth.state = { config, loading };
  render(
    <I18nProvider>
      <MemoryRouter initialEntries={[from ? { pathname: path, state: { from } } : path]}>
        <Login />
      </MemoryRouter>
    </I18nProvider>,
  );
}

const SSO = { oidc_enabled: true, oidc_display_name: "Example SSO" };

describe("Login page", () => {
  beforeEach(() => {
    localStorage.setItem("skriptor.locale", "en");
    nav.goTo.mockReset();
  });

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

  it("offers the SSO sign-in as one control, not a button inside a link", () => {
    renderLogin({ ...SSO, local_login_enabled: false });
    const sso = screen.getByRole("button", { name: "Sign in with Example SSO" });
    expect(sso.closest("a")).toBeNull();
    expect(screen.queryByRole("link", { name: "Sign in with Example SSO" })).toBeNull();
    fireEvent.click(sso);
    expect(nav.goTo).toHaveBeenCalledWith("/api/auth/oidc/login?return_to=%2F");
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

  it("shows a notice kept across the identity provider's logout, once", () => {
    sessionStorage.setItem("skriptor.login_notice", "account_deleted");
    renderLogin({ ...SSO, local_login_enabled: false });
    expect(screen.getByText("Your account and your data have been deleted.")).toBeInTheDocument();
    expect(sessionStorage.getItem("skriptor.login_notice")).toBeNull();
  });

  it("returns to the page that asked for the sign-in (e.g. the admins' mail link)", () => {
    renderLogin({ ...SSO, local_login_enabled: false }, false, "/login", "/admin?approval=pending");
    fireEvent.click(screen.getByRole("button", { name: "Sign in with Example SSO" }));
    expect(nav.goTo).toHaveBeenCalledWith(expect.stringMatching(/return_to=%2Fadmin%3Fapproval%3Dpending$/));
  });

  it.each(["//evil.example.com/x", "https://evil.example.com/x", "evil"])(
    "never returns to another host or a path that is not absolute (%s)",
    (from) => {
      renderLogin({ ...SSO, local_login_enabled: false }, false, "/login", from);
      fireEvent.click(screen.getByRole("button", { name: "Sign in with Example SSO" }));
      expect(nav.goTo).toHaveBeenCalledWith(expect.stringMatching(/return_to=%2F$/));
    },
  );

  it("shows no text for an unknown notice", () => {
    renderLogin(null, false, "/login?notice=<b>hi</b>");
    expect(document.querySelector(".alert")).toBeNull();
  });

  it("links the operator's privacy notice, imprint and the retention periods (D15)", () => {
    brand.privacy_url = "https://example.com/privacy";
    brand.imprint_url = "https://example.com/imprint";
    try {
      renderLogin({ ...SSO, local_login_enabled: true });
      expect(screen.getByRole("link", { name: "Privacy notice" })).toHaveAttribute("href", "https://example.com/privacy");
      expect(screen.getByRole("link", { name: "Legal notice" })).toHaveAttribute("href", "https://example.com/imprint");
      expect(screen.getByRole("link", { name: "Retention periods" })).toHaveAttribute("href", "/retention");
    } finally {
      brand.privacy_url = "";
      brand.imprint_url = "";
    }
  });

  it("shows only the retention link when no notice is configured", () => {
    renderLogin(null);
    expect(screen.queryByRole("link", { name: "Privacy notice" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Retention periods" })).toBeInTheDocument();
  });

  it("renders no password form while the auth config is still loading", () => {
    renderLogin(null, true);
    expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  });
});

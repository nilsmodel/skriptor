import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate, useParams } from "react-router-dom";
import type { Me } from "./api";
import App from "./App";
import { announcePending } from "./approval";
import { I18nProvider } from "./i18n";
import { json } from "./test/retentionFixtures";

// The routing and the navigation bar are under test; the pages are markers.
const auth = vi.hoisted(() => ({
  me: null as Me | null,
  loading: false,
  logout: vi.fn(),
}));
vi.mock("./auth", () => ({
  useAuth: () => ({ me: auth.me, loading: auth.loading, logout: auth.logout, config: null, setMe: () => {} }),
}));
vi.mock("./branding", () => ({
  useBranding: () => ({
    branding: { name: "Skriptor", org: "Acme Inc.", org_short: "Acme", privacy_url: "", imprint_url: "" },
    logoSrc: (resolved: string) => `/logo-${resolved}.svg`,
  }),
  // The real hook appends the brand name (branding.test.tsx); here: the page's part.
  usePageTitle: (title: string) => {
    document.title = title;
  },
}));
vi.mock("./theme", () => ({ useTheme: () => ({ resolved: "dark" }) }));
vi.mock("./components/Controls", () => ({ Controls: () => <div data-testid="controls" /> }));

vi.mock("./pages/Login", () => ({
  default: function Login() {
    const { state } = useLocation();
    return <h1>Login page{state?.from ? ` from ${state.from}` : ""}</h1>;
  },
}));
vi.mock("./pages/ChangePassword", () => ({ default: () => <h1>Change password page</h1> }));
vi.mock("./pages/Dashboard", () => ({ default: () => <h1>Dashboard page</h1> }));
vi.mock("./pages/JobDetail", () => ({
  default: function JobDetail() {
    return <h1>Job page {useParams().id}</h1>;
  },
}));
vi.mock("./pages/Admin", () => ({ default: () => <h1>Admin page</h1> }));
vi.mock("./pages/Account", () => ({ default: () => <h1>Account page</h1> }));
vi.mock("./pages/PendingApproval", () => ({ default: () => <h1>Waiting page</h1> }));
vi.mock("./pages/RetentionInfo", () => ({ default: () => <h1>Retention page</h1> }));

const USER: Me = {
  id: "u1",
  email: "ada@example.com",
  display_name: "Ada",
  role: "user",
  auth_method: "local",
  must_change_password: false,
  totp_enabled: false,
  approval_status: "approved",
};
const ADMIN: Me = { ...USER, id: "a1", email: "root@example.com", role: "admin" };

let pendingReply: () => Promise<Response>;
const calls: string[] = [];

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
  auth.me = USER;
  auth.loading = false;
  auth.logout.mockReset();
  calls.length = 0;
  pendingReply = async () => json({ pending: 0, pilot_mode: true });
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      const path = url.replace(/^.*\/api/, "");
      calls.push(path);
      if (path === "/admin/users/pending-count") return pendingReply();
      return Promise.resolve(json({ detail: "unexpected" }, 500));
    }),
  );
});

afterEach(() => vi.unstubAllGlobals());

// Where the router is, and a navigation that does not come from the menu.
function Where() {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="where">{pathname + search}</output>
      <button onClick={() => navigate("/account")}>go to account</button>
    </>
  );
}

function renderAt(path: string) {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={[path]}>
        <App />
        <Where />
      </MemoryRouter>
    </I18nProvider>,
  );
}

const where = () => screen.getByTestId("where").textContent;
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
const nav = () => document.querySelector("nav.nav") as HTMLElement | null;
const pendingCalls = () => calls.filter((c) => c === "/admin/users/pending-count").length;

describe("public routes", () => {
  it("show the login page and the retention periods without an account", () => {
    auth.me = null;
    const { unmount } = renderAt("/login");
    expect(heading()).toBe("Login page");
    expect(nav()).toBeNull();
    unmount();
    renderAt("/retention");
    expect(heading()).toBe("Retention page");
    expect(nav()).toBeNull();
  });
});

describe("protected routes", () => {
  it("show a spinner and no page while the account is loading", () => {
    auth.me = null;
    auth.loading = true;
    renderAt("/account");
    expect(document.querySelector(".center-page .spinner")).not.toBeNull();
    // A screen reader found an empty page: the spinner says what it shows.
    const status = within(document.querySelector(".center-page") as HTMLElement).getByRole("status");
    expect(status).toHaveClass("spinner");
    expect(status).toHaveTextContent("Loading …");
    expect(within(status).getByText("Loading …")).toHaveClass("sr-only");
    expect(screen.queryByRole("heading")).toBeNull();
    expect(nav()).toBeNull();
    expect(where()).toBe("/account");
  });

  it("send a visitor to the login page, which returns to the page asked for", () => {
    auth.me = null;
    renderAt("/admin?approval=pending");
    expect(where()).toBe("/login");
    expect(heading()).toBe("Login page from /admin?approval=pending");
  });

  it("show only the waiting page to an account awaiting approval", () => {
    auth.me = { ...USER, approval_status: "pending" };
    renderAt("/account");
    expect(heading()).toBe("Waiting page");
    expect(nav()).toBeNull();
    expect(where()).toBe("/account");
  });

  it("send an account with a temporary password to the password change, and show it", () => {
    auth.me = { ...USER, must_change_password: true };
    renderAt("/jobs/job-1");
    expect(where()).toBe("/change-password");
    expect(heading()).toBe("Change password page");
    expect(nav()).not.toBeNull();
  });

  it("show the password change to any account that opens it", () => {
    renderAt("/change-password");
    expect(where()).toBe("/change-password");
    expect(heading()).toBe("Change password page");
  });

  it("send a user away from the administration", () => {
    renderAt("/admin");
    expect(where()).toBe("/");
    expect(heading()).toBe("Dashboard page");
  });

  it("show the administration to an admin", () => {
    auth.me = ADMIN;
    renderAt("/admin");
    expect(where()).toBe("/admin");
    expect(heading()).toBe("Admin page");
  });

  it("show a job, the account page and the dashboard at their paths", () => {
    const { unmount } = renderAt("/jobs/job-7");
    expect(heading()).toBe("Job page job-7");
    unmount();
    const second = renderAt("/account");
    expect(heading()).toBe("Account page");
    second.unmount();
    renderAt("/");
    expect(heading()).toBe("Dashboard page");
  });

  it("send an unknown path to the dashboard", () => {
    renderAt("/no/such/page");
    expect(where()).toBe("/");
    expect(heading()).toBe("Dashboard page");
  });
});

// Every page had the brand name alone as its title: tabs, the history and
// screen readers could not tell the pages apart.
describe("page titles", () => {
  beforeEach(() => {
    document.title = "";
  });

  it("name each page", () => {
    const pages: [string, Me | null, string][] = [
      ["/login", null, "Sign in"],
      ["/retention", null, "Retention periods"],
      ["/", USER, "Transcriptions"],
      ["/jobs/job-1", USER, "Transcription"],
      ["/account", USER, "Account"],
      ["/admin", ADMIN, "Administration"],
      ["/change-password", USER, "Change password"],
    ];
    for (const [path, me, title] of pages) {
      auth.me = me;
      const { unmount } = renderAt(path);
      expect(document.title, path).toBe(title);
      unmount();
    }
  });

  it("name the waiting page while the account awaits approval", () => {
    auth.me = { ...USER, approval_status: "pending" };
    renderAt("/account");
    expect(heading()).toBe("Waiting page");
    expect(document.title).toBe("Approval pending");
  });

  it("name the page a redirect leads to, and follow the interface language", () => {
    localStorage.setItem("skriptor.locale", "de");
    renderAt("/admin");
    expect(where()).toBe("/");
    expect(document.title).toBe("Transkriptionen");
  });
});

describe("navigation bar", () => {
  it("shows the brand, the user's links, the controls, the email and the footer", () => {
    renderAt("/");
    const bar = nav()!;
    const logo = within(bar).getByRole("img", { name: "Acme" });
    expect(logo).toHaveAttribute("src", "/logo-dark.svg");
    expect(bar.querySelector(".brand")).toHaveTextContent("Skriptor");
    expect(within(bar).getByRole("link", { name: "Transcriptions" })).toHaveClass("active");
    expect(within(bar).getByRole("link", { name: "Account" })).toHaveAttribute("href", "/account");
    expect(within(bar).queryByRole("link", { name: /Administration/ })).toBeNull();
    expect(within(bar).getByTestId("controls")).toBeInTheDocument();
    expect(within(bar).getByTitle("ada@example.com")).toHaveTextContent("ada@example.com");
    expect(bar.querySelector(".role-admin")).toBeNull();
    const footer = document.querySelector("footer.footer")!;
    expect(footer).toHaveTextContent("Skriptor · Acme Inc. · Speech to text with speaker recognition");
    expect(within(footer as HTMLElement).getByRole("link", { name: "Retention periods" })).toBeInTheDocument();
  });

  it("does not ask a user's browser for the approval count, and ignores announcements", () => {
    // The badge sits inside the admin-only link, so this holds even if the hook
    // returned the announced number for a user: usePendingApprovals' own
    // `isAdmin ? count : 0` is a second guard that no rendering can observe.
    renderAt("/");
    act(() => announcePending(4));
    expect(pendingCalls()).toBe(0);
    expect(document.querySelector(".nav-count")).toBeNull();
  });

  it("signs out", () => {
    renderAt("/");
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(auth.logout).toHaveBeenCalledTimes(1);
  });
});

describe("approval counter for admins", () => {
  beforeEach(() => {
    auth.me = ADMIN;
  });

  const badge = () => document.querySelector(".nav-count") as HTMLElement | null;

  it("shows the number of accounts awaiting approval on the admin link", async () => {
    pendingReply = async () => json({ pending: 3, pilot_mode: true });
    renderAt("/");
    const admin = screen.getByRole("link", { name: /Administration/ });
    expect(admin).toHaveAttribute("href", "/admin");
    expect(document.querySelector(".role-admin")).toHaveTextContent("Admin");
    await waitFor(() => expect(badge()).not.toBeNull());
    expect(badge()).toHaveAttribute("title", "3 awaiting approval");
    expect(within(badge()!).getByText("3")).toHaveAttribute("aria-hidden", "true");
    expect(within(badge()!).getByText("3 awaiting approval")).toHaveClass("sr-only");
  });

  it("uses the singular for one account", async () => {
    pendingReply = async () => json({ pending: 1, pilot_mode: true });
    renderAt("/");
    await waitFor(() => expect(badge()).toHaveAttribute("title", "1 awaiting approval"));
  });

  it("shows no badge without open requests or when the count fails", async () => {
    const { unmount } = renderAt("/");
    await waitFor(() => expect(pendingCalls()).toBe(1));
    await act(async () => {});
    expect(badge()).toBeNull();
    unmount();

    pendingReply = async () => json({ detail: "boom" }, 500);
    renderAt("/");
    await waitFor(() => expect(pendingCalls()).toBe(2));
    await act(async () => {});
    expect(badge()).toBeNull();
    expect(heading()).toBe("Dashboard page");
  });

  it("takes the number the user management announces", async () => {
    renderAt("/admin");
    await waitFor(() => expect(pendingCalls()).toBe(1));
    act(() => announcePending(5));
    expect(badge()).toHaveAttribute("title", "5 awaiting approval");
    act(() => announcePending(0));
    expect(badge()).toBeNull();
  });

  it("reads the count again on every page change", async () => {
    pendingReply = async () => json({ pending: 2, pilot_mode: true });
    renderAt("/");
    await waitFor(() => expect(badge()).toHaveAttribute("title", "2 awaiting approval"));
    pendingReply = async () => json({ pending: 1, pilot_mode: true });
    fireEvent.click(screen.getByRole("link", { name: "Account" }));
    expect(heading()).toBe("Account page");
    await waitFor(() => expect(badge()).toHaveAttribute("title", "1 awaiting approval"));
    expect(pendingCalls()).toBe(2);
  });

  it("ignores a count that arrives after the page changed", async () => {
    let first!: (r: Response) => void;
    pendingReply = () => new Promise<Response>((r) => (first = r));
    renderAt("/");
    await waitFor(() => expect(pendingCalls()).toBe(1));

    pendingReply = async () => json({ pending: 1, pilot_mode: true });
    fireEvent.click(screen.getByRole("link", { name: "Account" }));
    await waitFor(() => expect(badge()).toHaveAttribute("title", "1 awaiting approval"));

    await act(async () => first(json({ pending: 7, pilot_mode: true })));
    expect(badge()).toHaveAttribute("title", "1 awaiting approval");
  });
});

describe("menu on small screens", () => {
  const toggle = () => screen.getByRole("button", { name: /menu/ });

  it("opens and closes with the toggle, and says what the toggle does", () => {
    renderAt("/");
    expect(nav()).toHaveClass("nav");
    expect(nav()).not.toHaveClass("open");
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(toggle()).toHaveAccessibleName("Open menu");
    expect(toggle()).toHaveAttribute("aria-controls", "nav-menu");

    fireEvent.click(toggle());
    expect(nav()).toHaveClass("open");
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    expect(toggle()).toHaveAccessibleName("Close menu");

    fireEvent.click(toggle());
    expect(nav()).not.toHaveClass("open");
  });

  it("closes on Escape only", () => {
    renderAt("/");
    fireEvent.click(toggle());
    fireEvent.keyDown(window, { key: "Enter" });
    expect(nav()).toHaveClass("open");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(nav()).not.toHaveClass("open");
  });

  // The closed menu is hidden (display: none): focus left in it dropped to the
  // page's start, and keyboard and screen reader users lost their place.
  it("returns focus from the menu to the toggle when Escape closes it", () => {
    renderAt("/");
    fireEvent.click(toggle());
    const account = screen.getByRole("link", { name: "Account" });
    act(() => account.focus());
    fireEvent.keyDown(window, { key: "Escape" });
    expect(nav()).not.toHaveClass("open");
    expect(toggle()).toHaveFocus();
  });

  it("leaves focus outside the menu where it is when Escape closes it", () => {
    renderAt("/");
    fireEvent.click(toggle());
    const outside = screen.getByRole("button", { name: "go to account" });
    act(() => outside.focus());
    fireEvent.keyDown(window, { key: "Escape" });
    expect(nav()).not.toHaveClass("open");
    expect(outside).toHaveFocus();
  });

  // The open panel stayed open when Tab left it and covered the focused
  // control below the bar.
  it("closes when focus leaves the navigation, not when it moves within it", () => {
    renderAt("/");
    fireEvent.click(toggle());
    act(() => screen.getByRole("link", { name: "Account" }).focus());
    act(() => toggle().focus());
    expect(nav()).toHaveClass("open");
    // Focus lost to nothing (a click on the page's background, another window).
    act(() => toggle().blur());
    expect(nav()).toHaveClass("open");

    act(() => screen.getByRole("link", { name: "Account" }).focus());
    act(() => screen.getByRole("button", { name: "go to account" }).focus());
    expect(nav()).not.toHaveClass("open");
  });

  it("closes when a link is followed, not on a click elsewhere in the menu", () => {
    renderAt("/");
    fireEvent.click(toggle());
    fireEvent.click(screen.getByTitle("ada@example.com"));
    expect(nav()).toHaveClass("open");

    fireEvent.click(screen.getByRole("link", { name: "Account" }));
    expect(where()).toBe("/account");
    expect(nav()).not.toHaveClass("open");
  });

  it("closes when the link to the current page is followed", () => {
    // The path does not change, so only the menu's own click handler can close it.
    renderAt("/");
    fireEvent.click(toggle());
    fireEvent.click(screen.getByRole("link", { name: "Transcriptions" }));
    expect(where()).toBe("/");
    expect(nav()).not.toHaveClass("open");
  });

  it("closes when the page changes by other means", () => {
    renderAt("/");
    fireEvent.click(toggle());
    // e.g. a page that navigates after an action (outside the menu).
    fireEvent.click(screen.getByRole("button", { name: "go to account" }));
    expect(where()).toBe("/account");
    expect(nav()).not.toHaveClass("open");
  });
});

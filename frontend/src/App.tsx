import { Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "./api";
import { PENDING_EVENT } from "./approval";
import { useAuth } from "./auth";
import { useBranding, usePageTitle } from "./branding";
import { useTheme } from "./theme";
import { useI18n } from "./i18n";
import { Controls } from "./components/Controls";
import { Footer } from "./components/Footer";
import Login from "./pages/Login";
import ChangePassword from "./pages/ChangePassword";
import Dashboard from "./pages/Dashboard";
import JobDetail from "./pages/JobDetail";
import Admin from "./pages/Admin";
import Account from "./pages/Account";
import PendingApproval from "./pages/PendingApproval";
import RetentionInfo from "./pages/RetentionInfo";

// Admins: accounts waiting for approval (pilot mode), shown on the nav link. Read on
// every page change; the user management also announces the number it loaded.
function usePendingApprovals(isAdmin: boolean, pathname: string): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!isAdmin) return;
    let alive = true;
    api
      .adminPendingCount()
      .then((r) => alive && setCount(r.pending))
      .catch(() => {
        /* the badge is optional */
      });
    return () => {
      alive = false;
    };
  }, [isAdmin, pathname]);
  useEffect(() => {
    const onCount = (e: Event) => setCount((e as CustomEvent<number>).detail);
    window.addEventListener(PENDING_EVENT, onCount);
    return () => window.removeEventListener(PENDING_EVENT, onCount);
  }, []);
  return isAdmin ? count : 0;
}

function Nav() {
  const { me, logout } = useAuth();
  const { branding, logoSrc } = useBranding();
  const { resolved } = useTheme();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const pending = usePendingApprovals(me?.role === "admin", pathname);
  const pendingText = t(pending === 1 ? "admin.pending_count_one" : "admin.pending_count_other", { n: pending });
  // Small screens: the menu collapses behind a toggle (CSS decides when).
  const [open, setOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      // The closed menu is hidden: focus in it would drop to the page's start,
      // so it goes back to the toggle (WCAG 2.4.3).
      if (menuRef.current!.contains(document.activeElement)) toggleRef.current!.focus();
      setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <nav
      className={open ? "nav open" : "nav"}
      // Focus leaving the bar closes the menu: the open panel would cover the
      // focused control below it (WCAG 2.4.11).
      onBlur={(e) => {
        const to = e.relatedTarget as Node | null;
        if (to && !e.currentTarget.contains(to)) setOpen(false);
      }}
    >
      <div className="brand">
        <img className="brand-logo" src={logoSrc(resolved)} alt={branding.org_short} />
        {branding.name}
      </div>
      <button
        ref={toggleRef}
        type="button"
        className="nav-toggle ghost"
        aria-expanded={open}
        aria-controls="nav-menu"
        aria-label={open ? t("nav.close_menu") : t("nav.open_menu")}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden="true" className="nav-toggle-icon" />
      </button>
      <div
        ref={menuRef}
        id="nav-menu"
        className="nav-menu"
        onClick={(e) => (e.target as HTMLElement).closest("a") && setOpen(false)}
      >
        <NavLink to="/" end>
          {t("nav.transcriptions")}
        </NavLink>
        <NavLink to="/account">{t("nav.account")}</NavLink>
        {me?.role === "admin" && (
          <NavLink to="/admin">
            {t("nav.admin")}
            {pending > 0 && (
              <span className="badge running nav-count" title={pendingText}>
                <span aria-hidden="true">{pending}</span>
                <span className="sr-only">{pendingText}</span>
              </span>
            )}
          </NavLink>
        )}
        <div className="spacer" />
        <Controls />
        <span className="user">
          <span className="user-email" title={me?.email}>
            {me?.email}
          </span>
          {me?.role === "admin" && <span className="badge role-admin">{t("nav.admin_badge")}</span>}
        </span>
        <button className="secondary small" onClick={logout}>
          {t("nav.logout")}
        </button>
      </div>
    </nav>
  );
}

// Every page names itself in the tab title (the i18n key `title`, WCAG 2.4.2).
function Titled({ title, children }: { title: string; children: ReactNode }) {
  const { t } = useI18n();
  usePageTitle(t(title));
  return <>{children}</>;
}

function Protected({ children, title, adminOnly }: { children: ReactNode; title: string; adminOnly?: boolean }) {
  const { me, loading } = useAuth();
  const { t } = useI18n();
  const loc = useLocation();
  // The page's title, or the waiting page's while the account awaits approval.
  usePageTitle(t(me?.approval_status === "pending" ? "pending.title" : title));
  // The spinner alone left screen readers an empty page (WCAG 1.1.1, 4.1.3).
  if (loading)
    return (
      <div className="center-page">
        <span className="spinner" role="status">
          <span className="sr-only">{t("common.loading")}</span>
        </span>
      </div>
    );
  // The login page returns there afterwards (e.g. the admins' mail link /admin?approval=pending).
  if (!me) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />;
  // Pilot mode: until an admin approves the account, every page is the waiting page.
  if (me.approval_status === "pending") return <PendingApproval />;
  if (me.must_change_password && loc.pathname !== "/change-password")
    return <Navigate to="/change-password" replace />;
  if (adminOnly && me.role !== "admin") return <Navigate to="/" replace />;
  return (
    <>
      <Nav />
      <div className="container">{children}</div>
      <Footer />
    </>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Titled title="login.title"><Login /></Titled>} />
      {/* Public: the retention periods, also before the sign-in (decision D15). */}
      <Route path="/retention" element={<Titled title="retention_page.title"><RetentionInfo /></Titled>} />
      <Route path="/change-password" element={<Protected title="changepw.title"><ChangePassword /></Protected>} />
      <Route path="/" element={<Protected title="nav.transcriptions"><Dashboard /></Protected>} />
      <Route path="/jobs/:id" element={<Protected title="job.page_title"><JobDetail /></Protected>} />
      <Route path="/account" element={<Protected title="nav.account"><Account /></Protected>} />
      <Route path="/admin" element={<Protected title="nav.admin" adminOnly><Admin /></Protected>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

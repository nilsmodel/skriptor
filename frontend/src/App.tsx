import { Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { useEffect, useState, type ReactNode } from "react";
import { useAuth } from "./auth";
import { useBranding } from "./branding";
import { useTheme } from "./theme";
import { useI18n } from "./i18n";
import { Controls } from "./components/Controls";
import Login from "./pages/Login";
import ChangePassword from "./pages/ChangePassword";
import Dashboard from "./pages/Dashboard";
import JobDetail from "./pages/JobDetail";
import Admin from "./pages/Admin";
import Account from "./pages/Account";

function Nav() {
  const { me, logout } = useAuth();
  const { branding, logoSrc } = useBranding();
  const { resolved } = useTheme();
  const { t } = useI18n();
  const { pathname } = useLocation();
  // Small screens: the menu collapses behind a toggle (CSS decides when).
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [pathname]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <nav className={open ? "nav open" : "nav"}>
      <div className="brand">
        <img className="brand-logo" src={logoSrc(resolved)} alt={branding.org_short} />
        {branding.name}
      </div>
      <button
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
        id="nav-menu"
        className="nav-menu"
        onClick={(e) => (e.target as HTMLElement).closest("a") && setOpen(false)}
      >
        <NavLink to="/" end>
          {t("nav.transcriptions")}
        </NavLink>
        <NavLink to="/account">{t("nav.account")}</NavLink>
        {me?.role === "admin" && <NavLink to="/admin">{t("nav.admin")}</NavLink>}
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

function Footer() {
  const { branding } = useBranding();
  const { t } = useI18n();
  const parts = [branding.name, branding.org, t("footer.tagline")].filter(Boolean);
  return <footer className="footer">{parts.join(" · ")}</footer>;
}

function Protected({ children, adminOnly }: { children: ReactNode; adminOnly?: boolean }) {
  const { me, loading } = useAuth();
  const loc = useLocation();
  if (loading)
    return (
      <div className="center-page">
        <span className="spinner" />
      </div>
    );
  if (!me) return <Navigate to="/login" replace />;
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
      <Route path="/login" element={<Login />} />
      <Route path="/change-password" element={<Protected><ChangePassword /></Protected>} />
      <Route path="/" element={<Protected><Dashboard /></Protected>} />
      <Route path="/jobs/:id" element={<Protected><JobDetail /></Protected>} />
      <Route path="/account" element={<Protected><Account /></Protected>} />
      <Route path="/admin" element={<Protected adminOnly><Admin /></Protected>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

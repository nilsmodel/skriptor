import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "./api";

export interface Branding {
  name: string;
  org: string;
  org_short: string;
  org_url: string;
  logo_light: string;
  logo_dark: string;
  primary: string;
  primary_dark: string;
  support_email: string;
  default_locale: string;
  // The operator's privacy notice and imprint (admin area, initially PRIVACY_URL /
  // IMPRINT_URL); "" = none.
  privacy_url?: string;
  imprint_url?: string;
}

const DEFAULT: Branding = {
  name: "Skriptor",
  org: "",
  org_short: "Skriptor",
  org_url: "",
  logo_light: "logo.svg",
  logo_dark: "logo-dark.svg",
  primary: "#2563eb",
  primary_dark: "#5b7cfa",
  support_email: "",
  default_locale: "de",
  privacy_url: "",
  imprint_url: "",
};

// The tab title is per page, see usePageTitle.
function apply(b: Branding) {
  const root = document.documentElement;
  root.style.setProperty("--brand", b.primary);
  root.style.setProperty("--brand-dark", b.primary_dark);

  // Point the tab icon at the configured logo too, so a white-label deployment is
  // branded in the browser tab and not just on the page. index.html ships a static
  // fallback for the moment before /api/branding resolves.
  const href = `${import.meta.env.BASE_URL}${b.logo_light.replace(/^\/+/, "")}`;
  let link = document.querySelector<HTMLLinkElement>("link[rel='icon']");
  if (!link) {
    link = document.createElement("link");
    link.rel = "icon";
    document.head.appendChild(link);
  }
  // Compare the attribute: the href property is the resolved absolute URL.
  if (link.getAttribute("href") !== href) link.href = href;
}

interface BrandingState {
  branding: Branding;
  logoSrc: (resolved: "light" | "dark") => string;
}

const Ctx = createContext<BrandingState | null>(null);

// The admin area saved something the branding carries (the legal links): the
// provider fetches it again, so the footer and the login page link the new
// targets without a reload.
export const BRANDING_EVENT = "skriptor:branding-changed";

export function refreshBranding(): void {
  window.dispatchEvent(new Event(BRANDING_EVENT));
}

export function BrandingProvider({ children }: { children: ReactNode }) {
  const [branding, setBranding] = useState<Branding>(DEFAULT);

  useEffect(() => {
    apply(DEFAULT);
    let active = true;
    const load = async () => {
      try {
        const b = await api.branding();
        if (!active) return;
        setBranding(b);
        apply(b);
      } catch {
        /* keep what is shown (the defaults at first) */
      }
    };
    load();
    window.addEventListener(BRANDING_EVENT, load);
    return () => {
      active = false;
      window.removeEventListener(BRANDING_EVENT, load);
    };
  }, []);

  const value = useMemo<BrandingState>(
    () => ({
      branding,
      // BASE_URL always ends in "/", so strip a leading slash from the configured
      // filename — otherwise BRAND_LOGO_LIGHT=/logo.svg yields "/whisperx//logo.svg".
      logoSrc: (resolved) =>
        `${import.meta.env.BASE_URL}${(resolved === "dark" ? branding.logo_dark : branding.logo_light).replace(/^\/+/, "")}`,
    }),
    [branding],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useBranding(): BrandingState {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useBranding must be used within BrandingProvider");
  return ctx;
}

// The browser tab's title for a page, "<page> – <brand name>": every page has its
// own, so tabs, the history and screen readers tell the pages apart (WCAG 2.4.2).
export function usePageTitle(title: string): void {
  const { branding } = useBranding();
  useEffect(() => {
    document.title = `${title} – ${branding.name}`;
  }, [title, branding.name]);
}

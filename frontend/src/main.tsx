import React, { type ReactNode } from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { AuthProvider } from "./auth";
import { BrandingProvider, useBranding } from "./branding";
import { ThemeProvider } from "./theme";
import { I18nProvider } from "./i18n";
import "./styles.css";

const basename = import.meta.env.BASE_URL.replace(/\/$/, "");

// The interface's language falls back to the operator's DEFAULT_LOCALE, which
// comes with the branding.
function I18nWithOperatorDefault({ children }: { children: ReactNode }) {
  const { branding } = useBranding();
  return <I18nProvider defaultLocale={branding.default_locale}>{children}</I18nProvider>;
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ThemeProvider>
      <BrandingProvider>
        <I18nWithOperatorDefault>
          <BrowserRouter basename={basename}>
            <AuthProvider>
              <App />
            </AuthProvider>
          </BrowserRouter>
        </I18nWithOperatorDefault>
      </BrandingProvider>
    </ThemeProvider>
  </React.StrictMode>,
);

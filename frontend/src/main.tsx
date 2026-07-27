import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { AuthProvider } from "./auth";
import { BrandingProvider } from "./branding";
import { ThemeProvider } from "./theme";
import { I18nProvider } from "./i18n";
import "./styles.css";

const basename = import.meta.env.BASE_URL.replace(/\/$/, "");

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ThemeProvider>
      <BrandingProvider>
        <I18nProvider>
          <BrowserRouter basename={basename}>
            <AuthProvider>
              <App />
            </AuthProvider>
          </BrowserRouter>
        </I18nProvider>
      </BrandingProvider>
    </ThemeProvider>
  </React.StrictMode>,
);

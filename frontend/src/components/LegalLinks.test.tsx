import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { I18nProvider } from "../i18n";
import { Footer } from "./Footer";
import { LegalLinks, safeLink } from "./LegalLinks";

// Transparency links (decision D15): only the branding matters here.
const brand = vi.hoisted(() => ({
  value: { name: "Skriptor", org: "Example Org", org_short: "Skriptor", privacy_url: "", imprint_url: "" },
}));

vi.mock("../branding", () => ({
  useBranding: () => ({ branding: brand.value, logoSrc: () => "" }),
}));

function renderIn(node: React.ReactNode) {
  render(
    <I18nProvider>
      <MemoryRouter>{node}</MemoryRouter>
    </I18nProvider>,
  );
}

describe("LegalLinks", () => {
  beforeEach(() => {
    localStorage.setItem("skriptor.locale", "de");
    brand.value = { ...brand.value, privacy_url: "", imprint_url: "" };
  });

  it("links the operator's privacy notice and imprint in a new tab", () => {
    brand.value = { ...brand.value, privacy_url: "https://example.com/datenschutz", imprint_url: "/impressum.html" };
    renderIn(<LegalLinks />);
    const privacy = screen.getByRole("link", { name: "Datenschutzhinweise" });
    expect(privacy).toHaveAttribute("href", "https://example.com/datenschutz");
    expect(privacy).toHaveAttribute("target", "_blank");
    expect(privacy).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.getByRole("link", { name: "Impressum" })).toHaveAttribute("href", "/impressum.html");
    expect(screen.getByRole("link", { name: "Aufbewahrungsfristen" })).toHaveAttribute("href", "/retention");
  });

  it("shows only the retention periods when nothing is configured", () => {
    renderIn(<LegalLinks />);
    expect(screen.queryByRole("link", { name: "Datenschutzhinweise" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Impressum" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Aufbewahrungsfristen" })).toBeInTheDocument();
  });

  it("renders nothing without any link", () => {
    renderIn(<LegalLinks retention={false} />);
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
  });

  it("never renders an unsafe target", () => {
    brand.value = { ...brand.value, privacy_url: "javascript:alert(1)", imprint_url: "//evil.example/x" };
    renderIn(<LegalLinks />);
    expect(screen.queryByRole("link", { name: "Datenschutzhinweise" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Impressum" })).not.toBeInTheDocument();
  });

  it("is part of the footer of signed-in pages", () => {
    brand.value = { ...brand.value, privacy_url: "https://example.com/privacy" };
    localStorage.setItem("skriptor.locale", "en");
    renderIn(<Footer />);
    expect(screen.getByText(/Skriptor · Example Org/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Privacy notice" })).toHaveAttribute("href", "https://example.com/privacy");
    expect(screen.getByRole("link", { name: "Retention periods" })).toBeInTheDocument();
  });
});

describe("safeLink", () => {
  it("accepts http(s) URLs and local paths only", () => {
    expect(safeLink("https://example.com/a")).toBe("https://example.com/a");
    expect(safeLink(" http://example.com ")).toBe("http://example.com");
    expect(safeLink("/datenschutz")).toBe("/datenschutz");
    for (const bad of ["", undefined, "javascript:x", "data:text/html,x", "//host/x", "/\\host", "ftp://x", "https://", "a b"]) {
      expect(safeLink(bad)).toBeNull();
    }
  });
});

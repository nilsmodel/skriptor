import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { I18nProvider, LOCALE_NAMES } from "../i18n";
import { ThemeProvider } from "../theme";
import { Controls } from "./Controls";

function renderControls() {
  render(
    <I18nProvider>
      <ThemeProvider>
        <Controls />
      </ThemeProvider>
    </I18nProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("skriptor.locale", "en");
  document.documentElement.removeAttribute("data-theme");
});

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("lang");
});

describe("Theme toggle", () => {
  it("marks the stored theme and applies it to the page", () => {
    localStorage.setItem("skriptor.theme", "dark");
    renderControls();
    const group = screen.getByRole("group", { name: "Appearance" });
    expect(within(group).getByRole("button", { name: "Dark" })).toHaveAttribute("aria-pressed", "true");
    expect(within(group).getByRole("button", { name: "Dark" })).toHaveClass("on");
    expect(within(group).getByRole("button", { name: "Light" })).toHaveAttribute("aria-pressed", "false");
    expect(within(group).getByRole("button", { name: "Light" })).not.toHaveClass("on");
    expect(document.documentElement).toHaveAttribute("data-theme", "dark");
  });

  it("switches the theme and remembers the choice", () => {
    renderControls();
    const group = screen.getByRole("group", { name: "Appearance" });
    // Nothing stored: follow the system.
    expect(within(group).getByRole("button", { name: "Automatic" })).toHaveAttribute("aria-pressed", "true");
    expect(document.documentElement).not.toHaveAttribute("data-theme");

    fireEvent.click(within(group).getByRole("button", { name: "Light" }));
    expect(within(group).getByRole("button", { name: "Light" })).toHaveAttribute("aria-pressed", "true");
    expect(within(group).getByRole("button", { name: "Automatic" })).toHaveAttribute("aria-pressed", "false");
    expect(document.documentElement).toHaveAttribute("data-theme", "light");
    expect(localStorage.getItem("skriptor.theme")).toBe("light");

    fireEvent.click(within(group).getByRole("button", { name: "Automatic" }));
    expect(document.documentElement).not.toHaveAttribute("data-theme");
    expect(localStorage.getItem("skriptor.theme")).toBe("auto");
  });
});

describe("Language select", () => {
  it("lists the languages by name and switches the interface", () => {
    renderControls();
    const select = screen.getByRole("combobox", { name: "Language" }) as HTMLSelectElement;
    expect(select.value).toBe("en");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Deutsch",
      "English",
      "Français",
    ]);

    fireEvent.change(select, { target: { value: "de" } });
    expect(select.value).toBe("de");
    expect(screen.getByRole("group", { name: "Darstellung" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Hell" })).toBeInTheDocument();
    expect(localStorage.getItem("skriptor.locale")).toBe("de");
    expect(document.documentElement).toHaveAttribute("lang", "de");
  });

  it("offers French and switches the interface to it", () => {
    renderControls();
    const select = screen.getByRole("combobox", { name: "Language" }) as HTMLSelectElement;
    expect(within(select).getByRole("option", { name: "Français" })).toHaveAttribute("lang", "fr");

    fireEvent.change(select, { target: { value: "fr" } });
    expect(select.value).toBe("fr");
    expect(document.documentElement).toHaveAttribute("lang", "fr");
    expect(screen.getByRole("combobox", { name: "Langue" })).toBe(select);
    expect(screen.getByRole("group", { name: "Apparence" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clair" })).toBeInTheDocument();
    expect(localStorage.getItem("skriptor.locale")).toBe("fr");
  });

  // A German page read "Language" with a German voice; each language's own
  // name is read with that language's voice.
  it("is named in the page's language, and each option in its own", () => {
    localStorage.setItem("skriptor.locale", "de");
    renderControls();
    const select = screen.getByRole("combobox", { name: "Sprache" });
    expect(screen.queryByRole("combobox", { name: "Language" })).toBeNull();
    expect(within(select).getByRole("option", { name: "Deutsch" })).toHaveAttribute("lang", "de");
    expect(within(select).getByRole("option", { name: "English" })).toHaveAttribute("lang", "en");
  });

  // Coverage of a defensive branch: every dictionary has a name today. Removing
  // English's name for the test stands in for a dictionary added without one.
  it("names a language without a display name by its code", () => {
    const english = LOCALE_NAMES.en;
    delete LOCALE_NAMES.en;
    try {
      renderControls();
      const select = screen.getByRole("combobox", { name: "Language" });
      expect(within(select).getByRole("option", { name: "en" })).toHaveValue("en");
    } finally {
      LOCALE_NAMES.en = english;
    }
  });
});

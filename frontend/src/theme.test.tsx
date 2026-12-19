import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ThemeProvider, useTheme } from "./theme";

const KEY = "skriptor.theme";

// A controllable prefers-color-scheme query (jsdom's own matchMedia, since 31.1,
// always prefers light and never changes).
function fakeMatchMedia(dark: boolean, { listeners = true } = {}) {
  const handlers = new Set<() => void>();
  const mq = {
    matches: dark,
    media: "(prefers-color-scheme: dark)",
    ...(listeners && {
      addEventListener: vi.fn((_: string, h: () => void) => handlers.add(h)),
      removeEventListener: vi.fn((_: string, h: () => void) => handlers.delete(h)),
    }),
  };
  const matchMedia = vi.fn(() => mq);
  vi.stubGlobal("matchMedia", matchMedia);
  return {
    mq,
    matchMedia,
    handlers,
    change(next: boolean) {
      mq.matches = next;
      act(() => handlers.forEach((h) => h()));
    },
  };
}

function Probe() {
  const { theme, resolved, setTheme } = useTheme();
  return (
    <div>
      <span data-testid="theme">{theme}</span>
      <span data-testid="resolved">{resolved}</span>
      <button onClick={() => setTheme("light")}>light</button>
      <button onClick={() => setTheme("dark")}>dark</button>
      <button onClick={() => setTheme("auto")}>auto</button>
    </div>
  );
}

function renderProbe() {
  return render(
    <ThemeProvider>
      <Probe />
    </ThemeProvider>,
  );
}

const shown = () => [screen.getByTestId("theme").textContent, screen.getByTestId("resolved").textContent];
const dataTheme = () => document.documentElement.getAttribute("data-theme");

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});
afterEach(() => vi.unstubAllGlobals());

describe("ThemeProvider", () => {
  it("follows the system by default and leaves the page attribute unset", () => {
    fakeMatchMedia(true);
    renderProbe();
    expect(shown()).toEqual(["auto", "dark"]);
    expect(dataTheme()).toBeNull();
  });

  it("is light in auto mode without a matchMedia API", () => {
    vi.stubGlobal("matchMedia", undefined);
    renderProbe();
    expect(shown()).toEqual(["auto", "light"]);
  });

  it("restores a stored choice and ignores an unknown stored value", () => {
    fakeMatchMedia(false);
    localStorage.setItem(KEY, "dark");
    const { unmount } = renderProbe();
    expect(shown()).toEqual(["dark", "dark"]);
    expect(dataTheme()).toBe("dark");
    unmount();

    localStorage.setItem(KEY, "purple");
    renderProbe();
    expect(shown()).toEqual(["auto", "light"]);
  });

  it("stores a new choice and applies it to the page", () => {
    fakeMatchMedia(false);
    renderProbe();
    fireEvent.click(screen.getByText("dark"));
    expect(shown()).toEqual(["dark", "dark"]);
    expect(localStorage.getItem(KEY)).toBe("dark");
    expect(dataTheme()).toBe("dark");

    fireEvent.click(screen.getByText("light"));
    expect(shown()).toEqual(["light", "light"]);
    expect(dataTheme()).toBe("light");

    fireEvent.click(screen.getByText("auto"));
    expect(shown()).toEqual(["auto", "light"]);
    expect(localStorage.getItem(KEY)).toBe("auto");
    expect(dataTheme()).toBeNull();
  });

  it("follows a change of the system preference in auto mode only", () => {
    const sys = fakeMatchMedia(false);
    const { unmount } = renderProbe();
    expect(shown()).toEqual(["auto", "light"]);
    sys.change(true);
    expect(shown()).toEqual(["auto", "dark"]);

    fireEvent.click(screen.getByText("light"));
    sys.change(false);
    sys.change(true);
    expect(shown()).toEqual(["light", "light"]);

    // The listener goes with the provider.
    expect(sys.handlers.size).toBe(1);
    unmount();
    expect(sys.handlers.size).toBe(0);
  });

  it("works with a media query that has no change events (older Safari)", () => {
    fakeMatchMedia(true, { listeners: false });
    const { unmount } = renderProbe();
    expect(shown()).toEqual(["auto", "dark"]);
    expect(() => unmount()).not.toThrow();
  });
});

describe("useTheme", () => {
  it("refuses to work outside the provider", () => {
    // React reports the render error before rethrowing it; keep that out of the output.
    const quiet = (e: ErrorEvent) => e.preventDefault();
    window.addEventListener("error", quiet);
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      expect(() => render(<Probe />)).toThrow("useTheme must be used within ThemeProvider");
    } finally {
      window.removeEventListener("error", quiet);
      consoleError.mockRestore();
    }
  });
});

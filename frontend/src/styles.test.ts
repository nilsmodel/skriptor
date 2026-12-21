import { describe, expect, it } from "vitest";
import { color, contrast, declared, paint, parseCss, position, readStyles, tokens, type Theme } from "./test/css";

// The rules of styles.css that accessibility depends on, checked in both themes
// with the default brand colours (BRAND_PRIMARY, BRAND_PRIMARY_DARK).
const rules = parseCss(readStyles());
const THEMES: Theme[] = ["light", "dark"];

function theme(name: Theme) {
  const vars = tokens(rules, name);
  const c = (value: string) => color(value, vars);
  const decl = (selector: string, prop: string) => {
    const value = declared(rules, selector, prop);
    if (value === undefined) throw new Error(`${selector} declares no ${prop}`);
    return value;
  };
  return { c, decl, surfaces: { bg: c("var(--bg)"), surface: c("var(--surface)"), surface2: c("var(--surface-2)") } };
}

// The colour of a box-shadow's first shadow, e.g. "inset 0 0 0 1px var(--muted)".
const shadowColor = (shadow: string) => /^inset (?:-?\d+(?:px)? ){3,4}(var\(--[\w-]+\))/.exec(shadow)![1];

describe("the dark palette", () => {
  it("is the same for the manual choice and for the system's", () => {
    const manual = rules.find((r) => r.media === null && r.selectors.includes(':root[data-theme="dark"]'))!;
    const system = rules.find(
      (r) => r.media === "@media (prefers-color-scheme: dark)" && r.selectors.includes(":root:not([data-theme])"),
    )!;
    expect(system.decls).toEqual(manual.decls);
  });
});

// Text below 18.66px bold or 24px needs 4.5:1 (WCAG 1.4.3); all of it here is
// 12 to 15px.
describe("text contrast", () => {
  // Dark theme: white on the light accent was 3.68:1, hovered 2.96:1, on the
  // red of the danger buttons 2.94:1.
  it.each(THEMES)("of the filled buttons, also hovered (%s)", (name) => {
    const { c, decl } = theme(name);
    const text = decl("button", "color");
    const buttons: [string, string][] = [
      ["button", text],
      ["button:hover:not(:disabled)", text],
      ["button.danger", text],
      ["button.danger:hover:not(:disabled)", text],
      [".seg button:hover:not(:disabled)", decl(".seg button:hover:not(:disabled)", "color")],
    ];
    for (const [selector, fg] of buttons) {
      expect(contrast(c(fg), c(decl(selector, "background"))), selector).toBeGreaterThanOrEqual(4.5);
    }
  });

  // The chips were the status colour on its own tint: 2.38:1 for "canceled"
  // and 2.81:1 for "done" in the light theme.
  it.each(THEMES)("of the status badges on the card, a hovered row, the page and the bar (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    const bar = paint(surfaces.bg, c(decl(".nav", "background")));
    const backdrops = { ...surfaces, bar };
    for (const badge of ["pending", "queued", "running", "succeeded", "failed", "canceled", "role-admin"]) {
      const selector = `.badge.${badge}`;
      const tint = c(decl(selector, "background"));
      for (const [where, backdrop] of Object.entries(backdrops)) {
        expect(contrast(c(decl(selector, "color")), paint(backdrop, tint)), `${badge} on ${where}`).toBeGreaterThanOrEqual(
          4.5,
        );
      }
    }
  });

  // Light: errors 3.92:1 and successes 2.78:1 on the page; dark: the info
  // alert with the 2FA secret 4.26:1 on the card.
  it.each(THEMES)("of the alerts on the card, the page and a subcard (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    for (const kind of ["error", "info", "success"]) {
      const selector = `.alert.${kind}`;
      const tint = c(decl(selector, "background"));
      for (const [where, backdrop] of Object.entries(surfaces)) {
        expect(contrast(c(decl(selector, "color")), paint(backdrop, tint)), `${kind} on ${where}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  // The file name in the job list is a link, and the row under the mouse turns
  // surface-2: the plain accent was 4.33:1 there in the dark theme.
  it.each(THEMES)("of a link in a table cell, also on a hovered row (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    for (const [where, bg] of Object.entries(surfaces)) {
      expect(contrast(c(decl("td a", "color")), bg), where).toBeGreaterThanOrEqual(4.5);
    }
  });

  it.each(THEMES)("of the dropzone while a file is dragged over it (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    const tint = c(decl(".dropzone.drag", "background"));
    expect(contrast(c(decl(".dropzone.drag", "color")), paint(surfaces.surface, tint))).toBeGreaterThanOrEqual(4.5);
  });

  // Light: 4.49:1 on surface-2 (the dropzone's instructions, hints in a
  // subcard, the unselected theme options, hovered table rows).
  it.each(THEMES)("of muted text on every surface (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    for (const selector of [".muted", ".hint", ".seg button", ".dropzone"]) {
      for (const [where, bg] of Object.entries(surfaces)) {
        expect(contrast(c(decl(selector, "color")), bg), `${selector} on ${where}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });
});

// Boundaries and states of controls need 3:1 against what is next to them
// (WCAG 1.4.11), and a state must not be told by colour alone (1.4.1).
describe("non-text contrast", () => {
  // The fields have the card's fill; their border was 1.40:1 (dark 1.52:1).
  it.each(THEMES)("of the fields' border on the card, the page and a subcard (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    expect(decl("select", "border")).toBe(decl("input", "border"));
    const border = decl("input", "border").replace(/^1px solid /, "");
    for (const [where, bg] of Object.entries(surfaces)) {
      expect(contrast(c(border), bg), where).toBeGreaterThanOrEqual(3);
    }
  });

  // Against the darker grey border, red is little more than another hue.
  it("marks an invalid field with a border of twice the width", () => {
    expect(declared(rules, 'input[aria-invalid="true"]', "border-color")).toBe("var(--danger)");
    expect(declared(rules, 'input[aria-invalid="true"]', "box-shadow")).toBe("inset 0 0 0 1px var(--danger)");
  });

  // Dark: the chosen pill was 1.09:1 against the track, its text 2.35:1
  // against the others'.
  it.each(THEMES)("of the ring around a segmented control's chosen option (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    const ring = c(shadowColor(decl(".seg button.on", "box-shadow")));
    expect(contrast(ring, c(decl(".seg button.on", "background"))), "pill").toBeGreaterThanOrEqual(3);
    expect(contrast(ring, c(decl(".seg", "background"))), "track").toBeGreaterThanOrEqual(3);
    expect(contrast(ring, surfaces.surface2)).toBeGreaterThanOrEqual(3);
  });

  // Dark: the current page's pill was 1.11:1 against the bar, its text 2.35:1
  // against the other links'.
  it.each(THEMES)("of the bar under the current page's link (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    const bar = c(shadowColor(decl(".nav a.active", "box-shadow")));
    expect(decl(".nav a.active", "box-shadow")).toMatch(/^inset 0 -2px 0 /);
    expect(contrast(bar, c(decl(".nav a.active", "background"))), "link").toBeGreaterThanOrEqual(3);
    expect(contrast(bar, paint(surfaces.bg, c(decl(".nav", "background")))), "navigation").toBeGreaterThanOrEqual(3);
  });
});

describe("keyboard focus", () => {
  // `outline: none` on every field took the browser's ring away; checkboxes
  // ignore border-color, so a ring of 1.35:1 was all that showed.
  it("is never taken away by `outline: none`", () => {
    expect(rules.filter((r) => r.decls.outline === "none").flatMap((r) => r.selectors)).toEqual([]);
  });

  it("keeps a transparent outline on focused fields, which forced-colors mode shows", () => {
    expect(declared(rules, "input:focus", "outline")).toBe("2px solid transparent");
    expect(declared(rules, "select:focus", "outline")).toBe("2px solid transparent");
  });

  // The transcript is a focusable scroll area (tabIndex 0): the browser's own
  // ring there differed from the fields' one.
  it.each(THEMES)("shows fields, the dropzone and the transcript with a solid outline of 3:1 (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    // Later than input:focus, which has the same specificity.
    expect(position(rules, "input:focus-visible")).toBeGreaterThan(position(rules, "input:focus"));
    const outlines = [
      decl("input:focus-visible", "outline-color"),
      decl("select:focus-visible", "outline-color"),
      decl(".dropzone:focus-visible", "outline").split(" ")[2],
      decl(".transcript:focus-visible", "outline").split(" ")[2],
    ];
    expect(decl(".dropzone:focus-visible", "outline")).toMatch(/^2px solid /);
    expect(decl(".transcript:focus-visible", "outline")).toBe(decl(".dropzone:focus-visible", "outline"));
    expect(decl(".transcript:focus-visible", "outline-offset")).toBe(decl(".dropzone:focus-visible", "outline-offset"));
    for (const outline of outlines) {
      for (const [where, bg] of Object.entries(surfaces)) {
        expect(contrast(c(outline), bg), `${outline} on ${where}`).toBeGreaterThanOrEqual(3);
      }
    }
  });

  // The sticky bar is about 59px tall, 67px at most (44px menu toggle, 0.7rem
  // padding above and below, 1px border); a control scrolled to the top edge
  // was hidden behind it.
  it("is not scrolled under the sticky navigation bar", () => {
    const padding = declared(rules, "html", "scroll-padding-top")!;
    expect(padding).toMatch(/rem$/);
    expect(parseFloat(padding) * 16).toBeGreaterThanOrEqual(44 + 2 * 0.7 * 16 + 1);
    expect(declared(rules, ".nav", "position")).toBe("sticky");
  });
});

// #root holds the sticky bar. At `height: 100%` it was one screen tall, so
// after the first screen the bar, and with it the menu button, scrolled away.
describe("the sticky navigation bar", () => {
  const MENU = "@media (max-width: 1180px)";
  const rem = (value: string) => parseFloat(value) * 16;

  it("sticks on the whole page", () => {
    expect(declared(rules, "#root", "height")).toBeUndefined();
    expect(declared(rules, "#root", "min-height")).toBe("100%");
    // A percentage of #root's height would come to nothing now.
    expect(declared(rules, "#root > .center-page", "min-height")).toBe("100dvh");
    // Inside the layout (change password) a screen's height comes on top of
    // the bar: the page scrolled and the footer fell out of view.
    expect(declared(rules, ".center-page", "min-height")).toBeUndefined();
  });

  // Once the bar stays on screen, a panel taller than the screen (a phone held
  // sideways) can only be scrolled on its own: "Sign out" was out of reach.
  it("lets its open menu scroll, below the bar's row, with the links' focus ring inside", () => {
    const maxHeight = declared(rules, ".nav.open .nav-menu", "max-height", MENU)!;
    expect(maxHeight).toMatch(/^calc\(100dvh - [\d.]+rem\)$/);
    const row =
      2 * rem(declared(rules, ".nav", "padding")!.split(" ")[0]) +
      parseFloat(declared(rules, ".nav .nav-toggle", "height", MENU)!) +
      rem(declared(rules, ".nav-menu", "margin-top", MENU)!) +
      1;
    expect(rem(/- ([\d.]+rem)\)$/.exec(maxHeight)![1])).toBeGreaterThanOrEqual(row);
    expect(declared(rules, ".nav.open .nav-menu", "overflow-y", MENU)).toBe("auto");
    expect(declared(rules, ".nav-menu a:focus-visible", "outline-offset", MENU)).toBe("-2px");
  });
});

// Up to 1180px, where the touch layout starts, targets are at least 44x44px
// (WCAG 2.5.5). Buttons were 31 to 39px tall, fields 39px, a checkbox with
// its label 24px, the theme switch's options 24 to 32px and the links that
// stand alone 15 to 18px.
describe("touch targets", () => {
  const TOUCH = "@media (max-width: 1180px)";
  const atLeast44 = (selector: string, prop: string) => {
    const value = declared(rules, selector, prop, TOUCH);
    expect(value, `${selector} ${prop}`).toMatch(/px$/);
    expect(parseFloat(value!), `${selector} ${prop}`).toBeGreaterThanOrEqual(44);
  };

  it("give buttons, fields, selects and checkbox labels 44px of height", () => {
    for (const selector of ["button", "select", 'input:not([type="checkbox"]):not([type="radio"])', ".check"]) {
      atLeast44(selector, "min-height");
    }
    // The options of the theme switch and of the approval filter.
    atLeast44(".seg button", "min-width");
  });

  it("give the links that stand alone 44px of height", () => {
    for (const selector of [".legal-links a", ".touch-link"]) {
      atLeast44(selector, "min-height");
      expect(declared(rules, selector, "display", TOUCH)).toBe("inline-flex");
      expect(declared(rules, selector, "align-items", TOUCH)).toBe("center");
    }
  });

  it("leave the desktop layout as it is", () => {
    for (const selector of ["button", "select", ".check", ".touch-link"]) {
      expect(declared(rules, selector, "min-height"), selector).toBeUndefined();
    }
  });
});

// A group of controls is named by a <legend> (WCAG 1.3.1); it looks like the
// fields' labels, in the retention form's grid and anywhere else.
describe("group labels", () => {
  it("look like a field's label, also on a legend", () => {
    for (const prop of ["display", "font-weight", "margin-bottom", "font-size"]) {
      expect(declared(rules, ".label", prop), prop).toBe(declared(rules, "label", prop));
    }
    expect(declared(rules, ".label", "padding")).toBe("0");
    expect(rules.flatMap((r) => r.selectors).filter((s) => s.endsWith(" .label"))).toEqual([]);
  });
});

// At 320 CSS px (400 % zoom), the sign-in, waiting and retention pages leave
// 272px for the language select and the theme switch; in German the row is
// about 285 to 308px, so the page scrolled sideways (WCAG 1.4.10 Reflow).
describe("reflow", () => {
  it("lets the language and theme controls wrap, aligned to the right on the public pages", () => {
    expect(declared(rules, ".login-controls .controls", "flex-wrap")).toBe("wrap");
    expect(declared(rules, ".login-controls .controls", "justify-content")).toBe("flex-end");
    // Not in the desktop bar: a full bar (an admin's long e-mail address, just
    // above 1180px) broke them into two rows and grew taller.
    expect(declared(rules, ".controls", "flex-wrap")).toBeUndefined();
  });

  // A file name or an e-mail address without spaces has nowhere to break. At
  // 320px the job's title, the waiting page's text, the account's address,
  // the delete form's label and the chosen file ran up to 600px wide; from
  // 641px up a single such name pushed the job list's and the user table's
  // other columns out of their card.
  it("lets file names and e-mail addresses break anywhere", () => {
    const boxes = [".card .between > h2", ".login-card", ".kv > *", "label", ".dropzone", ".alert", ".table-cards td:first-child"];
    for (const selector of boxes) {
      expect(declared(rules, selector, "overflow-wrap"), selector).toBe("anywhere");
    }
    // Flex and grid items are otherwise at least as wide as their longest word.
    for (const selector of [".card .between > h2", ".login-card", ".kv > *"]) {
      expect(declared(rules, selector, "min-width"), selector).toBe("0");
    }
    // Outside the phone layout too, with a width the column keeps.
    expect(declared(rules, ".table-cards td:first-child", "min-width")).toBe("9rem");
    expect(declared(rules, ".table-cards td:first-child", "overflow-wrap", "@media (max-width: 640px)")).toBeUndefined();
  });

  it("keeps the job's status badge on one line beside a wrapping title", () => {
    expect(declared(rules, ".between > .badge", "flex-shrink")).toBe("0");
    expect(declared(rules, ".between > .badge", "white-space")).toBe("nowrap");
  });
});

// Labels of one line that broke into two: "In Warteschlange" in the job list
// from 768px up, the admin link before its count and "Sign out" just above
// 1180px (the bar grew from 59 to 83px), the approval filter's halves on
// phones.
describe("one-line labels", () => {
  it("keep a badge alone in its cell and the bar's links and sign-out on one line", () => {
    expect(declared(rules, "td > .badge", "white-space")).toBe("nowrap");
    expect(declared(rules, ".nav a", "white-space")).toBe("nowrap");
    expect(declared(rules, ".nav-menu > button", "white-space")).toBe("nowrap");
    // In the table layout the user table's badges beside a hint may wrap, or
    // the French table grows past its card at 768px; a phone's card has room.
    expect(rules.flatMap((r) => r.selectors).filter((s) => /\.cell-lines .*\.badge/.test(s))).toEqual([]);
    expect(declared(rules, ".table-cards .badge", "white-space")).toBeUndefined();
    expect(declared(rules, ".table-cards .badge", "white-space", "@media (max-width: 640px)")).toBe("nowrap");
  });

  it("give the approval filter's wrapping halves rounded corners, not a pill's ends", () => {
    const PHONE = "@media (max-width: 640px)";
    for (const selector of [".approval-filter", ".approval-filter button"]) {
      expect(declared(rules, selector, "border-radius", PHONE), selector).toBe("var(--radius-sm)");
    }
    // Later than .seg's pill, which has the same specificity.
    expect(position(rules, ".approval-filter button")).toBeGreaterThan(position(rules, ".seg button"));
  });
});

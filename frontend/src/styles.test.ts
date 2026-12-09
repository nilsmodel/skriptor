import { describe, expect, it } from "vitest";
import { color, contrast, declared, parseCss, position, readStyles, tokens, type Theme } from "./test/css";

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

  it.each(THEMES)("shows fields and the dropzone with a solid outline of 3:1 (%s)", (name) => {
    const { c, decl, surfaces } = theme(name);
    // Later than input:focus, which has the same specificity.
    expect(position(rules, "input:focus-visible")).toBeGreaterThan(position(rules, "input:focus"));
    const outlines = [
      decl("input:focus-visible", "outline-color"),
      decl("select:focus-visible", "outline-color"),
      decl(".dropzone:focus-visible", "outline").split(" ")[2],
    ];
    expect(decl(".dropzone:focus-visible", "outline")).toMatch(/^2px solid /);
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

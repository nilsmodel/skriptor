// styles.css as far as the specs in styles.test.ts need it: its rules in source
// order, the colour tokens of each theme, and the colours they resolve to (hex,
// transparent, color-mix in srgb), for WCAG contrast ratios.
// @ts-expect-error -- the project has no @types/node; vitest runs the specs in Node.
import { readFileSync } from "node:fs";

export interface Rule {
  media: string | null;
  selectors: string[];
  decls: Record<string, string>;
}

export type Theme = "light" | "dark";

// vitest hands every CSS import to the specs as "" (?raw included), so the file
// is read from disk.
export function readStyles(): string {
  const { dirname } = import.meta as ImportMeta & { dirname: string };
  return readFileSync(`${dirname}/../styles.css`, "utf8");
}

// Splits at `sep` outside parentheses and brackets.
function splitTop(s: string, sep: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (c === "(" || c === "[") depth++;
    else if (c === ")" || c === "]") depth--;
    else if (c === sep && depth === 0) {
      parts.push(s.slice(start, i));
      start = i + 1;
    }
  }
  parts.push(s.slice(start));
  return parts.map((p) => p.trim()).filter(Boolean);
}

function closing(text: string, open: number): number {
  let depth = 0;
  for (let i = open; i < text.length; i++) {
    if (text[i] === "{") depth++;
    else if (text[i] === "}" && --depth === 0) return i;
  }
  throw new Error("unbalanced braces in styles.css");
}

function declarations(body: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of splitTop(body, ";")) {
    const colon = part.indexOf(":");
    out[part.slice(0, colon).trim()] = part.slice(colon + 1).trim().replace(/\s+/g, " ");
  }
  return out;
}

function walk(text: string, media: string | null, out: Rule[]) {
  let pos = 0;
  for (let open = text.indexOf("{"); open >= 0; open = text.indexOf("{", pos)) {
    const prelude = text.slice(pos, open).trim().replace(/\s+/g, " ");
    const close = closing(text, open);
    const body = text.slice(open + 1, close);
    if (prelude.startsWith("@media")) walk(body, prelude, out);
    else if (!prelude.startsWith("@")) out.push({ media, selectors: splitTop(prelude, ","), decls: declarations(body) });
    pos = close + 1;
  }
}

export function parseCss(css: string): Rule[] {
  const rules: Rule[] = [];
  walk(css.replace(/\/\*[\s\S]*?\*\//g, ""), null, rules);
  return rules;
}

// What the last rule for exactly this selector (in this media query, or none)
// declares for the property.
export function declared(rules: Rule[], selector: string, prop: string, media: string | null = null) {
  const hits = rules.filter((r) => r.media === media && r.selectors.includes(selector) && prop in r.decls);
  return hits.length ? hits[hits.length - 1].decls[prop] : undefined;
}

// Position of the last rule for the selector, for the cascade between rules of
// the same specificity.
export function position(rules: Rule[], selector: string): number {
  return rules.map((r) => r.selectors.includes(selector)).lastIndexOf(true);
}

// The custom properties of a theme: :root, and for dark its override.
export function tokens(rules: Rule[], theme: Theme): Record<string, string> {
  const vars: Record<string, string> = {};
  const take = (selector: string) =>
    rules
      .filter((r) => r.media === null && r.selectors.includes(selector))
      .forEach((r) => Object.entries(r.decls).forEach(([k, v]) => k.startsWith("--") && (vars[k] = v)));
  take(":root");
  if (theme === "dark") take(':root[data-theme="dark"]');
  return vars;
}

// sRGB components 0..1, alpha 0..1.
export interface Rgba {
  r: number;
  g: number;
  b: number;
  a: number;
}

function hex(h: string): Rgba {
  const d = h.length === 4 ? [...h.slice(1)].map((c) => c + c) : [h.slice(1, 3), h.slice(3, 5), h.slice(5, 7)];
  const [r, g, b] = d.map((x) => parseInt(x, 16) / 255);
  return { r, g, b, a: 1 };
}

// color-mix(in srgb, A p%, B q%): premultiplied interpolation (CSS Color 5).
function mix(args: string, vars: Record<string, string>): Rgba {
  const [space, ...stops] = splitTop(args, ",");
  if (space !== "in srgb" || stops.length !== 2) throw new Error(`color-mix(${args}) not supported`);
  const parsed = stops.map((s) => {
    const m = /^(.*\S)\s+(\d+(?:\.\d+)?)%$/.exec(s);
    return m ? { c: color(m[1], vars), p: Number(m[2]) / 100 } : { c: color(s, vars), p: undefined };
  });
  const [x, y] = parsed;
  let p1 = x.p ?? (y.p === undefined ? 0.5 : 1 - y.p);
  let p2 = y.p ?? 1 - p1;
  const sum = p1 + p2;
  p1 /= sum;
  p2 /= sum;
  const a = x.c.a * p1 + y.c.a * p2;
  const ch = (k: "r" | "g" | "b") => (a === 0 ? 0 : (x.c[k] * x.c.a * p1 + y.c[k] * y.c.a * p2) / a);
  return { r: ch("r"), g: ch("g"), b: ch("b"), a: a * Math.min(sum, 1) };
}

// A colour value as styles.css writes them, with the theme's tokens.
export function color(value: string, vars: Record<string, string>): Rgba {
  const v = value.trim();
  const ref = /^var\((--[\w-]+)\)$/.exec(v);
  if (ref) {
    if (!(ref[1] in vars)) throw new Error(`unknown token ${ref[1]}`);
    return color(vars[ref[1]], vars);
  }
  if (v === "transparent") return { r: 0, g: 0, b: 0, a: 0 };
  if (/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(v)) return hex(v);
  const fn = /^color-mix\((.*)\)$/.exec(v);
  if (fn) return mix(fn[1], vars);
  throw new Error(`colour ${v} not supported`);
}

// Paints the layers from the bottom up; the bottom one must be opaque.
export function paint(...layers: Rgba[]): Rgba {
  if (layers[0].a !== 1) throw new Error("the bottom layer must be opaque");
  return layers.slice(1).reduce(
    (bg, fg) => ({
      r: fg.r * fg.a + bg.r * (1 - fg.a),
      g: fg.g * fg.a + bg.g * (1 - fg.a),
      b: fg.b * fg.a + bg.b * (1 - fg.a),
      a: 1,
    }),
    layers[0],
  );
}

function luminance({ r, g, b, a }: Rgba): number {
  if (a !== 1) throw new Error("contrast needs opaque colours: paint() them first");
  const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

// WCAG contrast ratio, not rounded (4.49:1 fails 4.5:1).
export function contrast(x: Rgba, y: Rgba): number {
  const [hi, lo] = [luminance(x), luminance(y)].sort((p, q) => q - p);
  return (hi + 0.05) / (lo + 0.05);
}

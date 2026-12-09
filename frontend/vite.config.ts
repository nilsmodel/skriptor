/// <reference types="vitest/config" />
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { load } from "js-yaml";

// Loads the i18n dictionaries (*.yaml, *.yml) as plain objects. Replaces
// @modyfi/vite-plugin-yaml (unmaintained, pins a vulnerable js-yaml) and emits
// the same module shape. js-yaml 5 uses the YAML 1.2 core schema (plain data, no
// timestamps, no merge keys); aliases are rejected, so a `<<: *base` merge fails
// the build instead of becoming a literal "<<" key.
function yaml(): Plugin {
  return {
    name: "skriptor:yaml",
    transform(code, id) {
      if (!/\.ya?ml$/.test(id)) return null;
      const data = load(code, { filename: id, maxAliases: 0 });
      return {
        code: `const data = ${JSON.stringify(data)};\nexport default data;`,
        map: { mappings: "" },
      };
    },
  };
}

// SPA build. In prod the bundle is served by Caddy from the same origin as /api,
// so no runtime API base URL is needed. The dev proxy is only for `npm run dev`.
export default defineConfig({
  // Base path for subpath deployments (e.g. "/whisperx/" behind an outer proxy).
  base: process.env.VITE_BASE_PATH || "/",
  plugins: [react(), yaml()],
  // Keep the license headers of bundled packages (React, React Router) in the
  // bundle, as Vite 5 did; Vite 6+ strips legal comments by default.
  esbuild: { legalComments: "inline" },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    // `npm run test:coverage`: line and branch coverage of the app code (v8).
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/**/*.d.ts"],
      reporter: ["text", "json-summary"],
      // CI fails below these (T92: at least 95 % of lines and of branches).
      thresholds: { lines: 95, branches: 95 },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    // Vite 5's default browser target ("modules"). Vite 7 defaults to newer
    // browsers (Chrome/Edge 107, Firefox 104, Safari 16); raising the floor is
    // a separate decision, not part of a toolchain update.
    target: ["es2020", "edge88", "firefox78", "chrome87", "safari14"],
  },
  server: {
    proxy: {
      "/api": {
        target: "https://app.localhost",
        changeOrigin: true,
        secure: false,
      },
    },
  },
});

/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import yaml from "@modyfi/vite-plugin-yaml";

// SPA build. In prod the bundle is served by Caddy from the same origin as /api,
// so no runtime API base URL is needed. The dev proxy is only for `npm run dev`.
export default defineConfig({
  // Base path for subpath deployments (e.g. "/whisperx/" behind an outer proxy).
  base: process.env.VITE_BASE_PATH || "/",
  plugins: [react(), yaml()],
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
  },
  build: {
    outDir: "dist",
    sourcemap: false,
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

/// <reference types="vitest" />
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => ({
  plugins: [
    react(),
    mode === "paper-exchange" && {
      name: "local-paper-exchange-entry",
      // Keep all exchange-only assets out of the default and classic builds.
      transformIndexHtml: {
        order: "pre",
        handler: html => html.replace('src="/src/main.tsx"', 'src="/src/exchange/main.tsx"')
          .replace('<html lang="en">', '<html lang="zh-CN">')
          .replace("<title>fd-paper-trading</title>", "<title>FD Paper · 多市场模拟交易</title>"),
      },
    },
  ],
  server: {
    port: 5173,
    proxy: {
      // Forward API and WebSocket requests to the FastAPI backend in dev so the
      // SPA and API share one effective origin (no CORS).
      "/api": { target: mode === "paper-exchange" ? "http://127.0.0.1:38981" : "http://localhost:8000", changeOrigin: true, ws: true },
      "/ws": { target: mode === "paper-exchange" ? "ws://127.0.0.1:38981" : "ws://localhost:8000", ws: true },
      "/v1": { target: "http://localhost:4100", changeOrigin: true },
    },
  },
  build: {
    outDir: mode === "paper-exchange" ? "dist-exchange" : "dist",
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./vitest.setup.ts"],
    // Exclude the Playwright e2e suite (run via `npx playwright test`, not vitest).
    exclude: [
      "**/node_modules/**",
      "**/dist/**",
      "**/.{idea,git,cache,output,temp}/**",
      "e2e/**",
      "playwright.config.ts",
    ],
  },
}));

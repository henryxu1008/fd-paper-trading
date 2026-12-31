/// <reference types="vitest" />
import { readFileSync } from "node:fs";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => ({
  plugins: [
    react(),
    mode === "paper-exchange" && {
      name: "local-paper-exchange-entry",
      // Keep all exchange-only assets out of the default and classic builds.
      generateBundle() {
        for (const fileName of ["device-notifications.js", "offline.html", "fd-paper-180.png", "fd-paper-192.png", "fd-paper-512.png"]) {
          const source = readFileSync(new URL("./src/exchange/pwa/" + fileName, import.meta.url));
          this.emitFile({ type: "asset", fileName, source });
        }
      },
      transformIndexHtml: {
        order: "pre",
        handler: html => html.replace('src="/src/main.tsx"', 'src="/src/exchange/main.tsx"')
          .replace('<html lang="en">', '<html lang="zh-CN">')
          .replace("</head>", `<meta name="theme-color" content="#0b0e11">
    <link rel="apple-touch-icon" href="/fd-paper-180.png">
    <link rel="icon" href="/fd-paper-192.png">
  </head>`)
          .replace("<title>fd-paper-trading</title>", "<title>FD Paper · 多市场交易工作台</title>"),
      },
    },
    mode === "paper-exchange" && VitePWA({
      injectRegister: false,
      includeManifestIcons: false,
      manifest: {
        id: "/", start_url: "/", scope: "/", display: "standalone",
        name: "FD Paper", short_name: "FD Paper", description: "市场行情与交易工作台 · Markets and trading workspace",
        lang: "zh-CN", background_color: "#0b0e11", theme_color: "#0b0e11",
        shortcuts: [
          { name: "快捷交易", url: "/quick" },
          { name: "消息中心", url: "/messages" },
        ],
        icons: [
          { src: "/fd-paper-192.png", sizes: "192x192", type: "image/png" },
          { src: "/fd-paper-512.png", sizes: "512x512", type: "image/png", purpose: "any maskable" },
        ],
      },
      workbox: {
        // Never put HTML for a live session, API responses or orders in a
        // service worker cache. An offline reload only shows a reconnect page.
        cacheId: "fd-paper", inlineWorkboxRuntime: true,
        importScripts: ["/device-notifications.js"],
        clientsClaim: true, skipWaiting: true,
        navigateFallback: null,
        globPatterns: ["offline.html", "fd-paper-*.png"],
        runtimeCaching: [{
          urlPattern: ({ sameOrigin, request, url }) => sameOrigin && request.mode === "navigate" &&
            !/^\/(?:api|classic|health|ws|mcp|\.well-known)(?:\/|$)/.test(url.pathname),
          handler: "NetworkOnly",
          options: { precacheFallback: { fallbackURL: "/offline.html" } },
        }],
      },
    }),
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

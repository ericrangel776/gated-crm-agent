import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

const PAGES = {
  live: {
    title: "Approval queue",
    about: "This page lists CRM changes waiting for approval. It needs JavaScript.",
  },
  demo: {
    title: "gated-crm-agent: replay demo",
    about:
      "This page replays recorded runs of a CRM agent whose every write waits for a person " +
      "to approve it. It needs JavaScript.",
  },
};

// The browser itself then blocks every request a script could make.
const DEMO_CSP = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data:",
  "connect-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
].join("; ");

function pageText(mode: "live" | "demo"): Plugin {
  return {
    name: "page-text",
    transformIndexHtml: (html) =>
      html.replace("__TITLE__", PAGES[mode].title).replace("__ABOUT__", PAGES[mode].about),
  };
}

/** Build only: the dev server needs a web socket and inline scripts. */
function demoCsp(): Plugin {
  return {
    name: "demo-csp",
    apply: "build",
    transformIndexHtml: () => [
      {
        tag: "meta",
        attrs: { "http-equiv": "Content-Security-Policy", content: DEMO_CSP },
        injectTo: "head-prepend",
      },
    ],
  };
}

export default defineConfig(({ mode }) => {
  // Vitest runs with mode "test" and never loads an entry.
  const app = mode === "demo" ? "demo" : "live";
  return {
    base: "./", // the demo must work in a subfolder
    plugins: [react(), pageText(app), app === "demo" && demoCsp()],
    publicDir: app === "demo" ? "public-demo" : false, // holds _headers, for Cloudflare
    resolve: { alias: { "@entry": `/src/main.${app}.tsx` } },
    build: {
      outDir: `dist/${app}`,
      modulePreload: { polyfill: false }, // that polyfill calls fetch
    },
    server: {
      host: "localhost", // never the network: approvals have no login
      cors: false,
      proxy:
        app === "live"
          ? {
              "/api": {
                target: "http://localhost:8080",
                rewrite: (path) => path.replace(/^\/api/, ""),
              },
            }
          : undefined,
    },
    preview: { host: "localhost", cors: false },
    test: { environment: "jsdom", include: ["src/**/*.test.{ts,tsx}"] },
  };
});

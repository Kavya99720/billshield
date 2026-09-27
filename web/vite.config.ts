/// <reference types="vitest/config" />
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// FR-35: dev-only proxy so the browser talks to the FastAPI backend same-origin
// (the SameSite=Strict session cookie needs that) without ever holding an API key.
// The target is overridable via BILLSHIELD_API_PROXY_TARGET so the NFR-08 Playwright
// run can point this same dev server at its own throwaway backend on :8001 instead of
// the developer's normal :8000 instance -- loadEnv also reads process.env, so no
// @types/node import is needed here.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "BILLSHIELD_");
  const proxyTarget = env.BILLSHIELD_API_PROXY_TARGET || "http://localhost:8000";

  return {
    plugins: [react()],
    server: {
      proxy: {
        "/api": {
          target: proxyTarget,
          changeOrigin: false,
          rewrite: (path) => path.replace(/^\/api/, ""),
        },
      },
    },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});

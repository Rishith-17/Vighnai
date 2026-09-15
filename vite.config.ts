import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const LOCAL_BACKEND_URL = "http://127.0.0.1:8741";

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    // Keep personal and AI-backed proxy routes loopback-only by default.
    // Set VITE_LAN_PREVIEW=1 explicitly for trusted private-network UI review.
    host: process.env.VITE_LAN_PREVIEW === "1" ? "0.0.0.0" : "127.0.0.1",
    port: 1420,
    strictPort: true,
    proxy: {
      "/api": { target: LOCAL_BACKEND_URL, changeOrigin: true },
      "/health": { target: LOCAL_BACKEND_URL, changeOrigin: true },
    },
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    target: "esnext",
    minify: !process.env.TAURI_DEBUG ? "esbuild" : false,
    sourcemap: !!process.env.TAURI_DEBUG,
    outDir: "dist",
  },
});

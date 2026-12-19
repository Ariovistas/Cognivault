import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Builds into the Python package so `pip install .` ships the web app.
export default defineConfig({
  plugins: [react()],
  base: "/",
  build: { outDir: "../cognivault/static", emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: 600 },
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
});

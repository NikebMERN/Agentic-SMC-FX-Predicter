import { defineConfig, loadEnv } from "vite";

// Flask API port: API_PORT from the shell, else from the repo-root .env, else 5000.
const rootEnv = loadEnv("", "..", "API_");
const API = `http://127.0.0.1:${process.env.API_PORT || rootEnv.API_PORT || 5000}`;
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/admin/",
  build: {
    outDir: "../static/admin",
    emptyOutDir: true,
  },
  server: {
    port: 5174,
    strictPort: false,
    proxy: {
      "/admin/api": API,
    },
  },
});

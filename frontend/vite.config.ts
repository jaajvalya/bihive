import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API serves the built files, so the application and the API share one origin.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../backend/bihive/static/app",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
  },
  server: { port: 5173, proxy: { "/api": "http://localhost:8000" } },
});

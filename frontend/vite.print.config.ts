import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// One self-contained script for PDF export. It uses the same chart code as the screen.
export default defineConfig({
  plugins: [react()],
  define: { "process.env.NODE_ENV": '"production"' },
  publicDir: false,
  build: {
    outDir: "../backend/bihive/static/print",
    emptyOutDir: true,
    chunkSizeWarningLimit: 1200,
    lib: {
      entry: "src/print/main.tsx",
      formats: ["iife"],
      name: "BIHivePrint",
      fileName: () => "print.js",
      cssFileName: "print",
    },
  },
});

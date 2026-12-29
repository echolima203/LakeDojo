import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // Keep small images as files: the server's security policy blocks inline ones.
  build: { assetsInlineLimit: 0 },
  server: { proxy: { "/api": "http://localhost:8080" } },
});

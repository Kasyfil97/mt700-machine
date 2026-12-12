import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api/kb": process.env.VITE_KB_TARGET ?? "http://localhost:8081",
      "/api": process.env.VITE_API_TARGET ?? "http://localhost:8080",
    },
  },
});

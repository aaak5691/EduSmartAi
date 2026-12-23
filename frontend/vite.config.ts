import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // The browser sees one origin, which the strict session cookie needs. Hosting must do the same.
  server: { proxy: { "/api": "http://localhost:8000" } },
});

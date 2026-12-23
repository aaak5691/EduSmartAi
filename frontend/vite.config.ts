import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// If a stranger's script ever got into the page, the browser would refuse to run it or to send
// anything elsewhere. Only in the build, because the development server needs inline scripts.
const POLICY = [
  "default-src 'self'",
  "img-src 'self' data: blob:",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");

export default defineConfig({
  plugins: [
    react(),
    {
      name: "content-security-policy",
      apply: "build",
      transformIndexHtml: () => [
        { tag: "meta", attrs: { "http-equiv": "Content-Security-Policy", content: POLICY }, injectTo: "head-prepend" },
      ],
    },
  ],
  // The browser sees one origin, which the strict session cookie needs. Hosting must do the same.
  server: { proxy: { "/api": "http://localhost:8000" } },
  preview: { proxy: { "/api": "http://localhost:8000" } },
});

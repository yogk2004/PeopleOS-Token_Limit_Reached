import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// Ports come from the repository .env (WEB_PORT, API_PORT); the dev server binds to 127.0.0.1 only.
export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, "..", ""), ...process.env };
  const webPort = Number(env.WEB_PORT || 5173);
  const apiPort = Number(env.API_PORT || 8000);
  return {
    plugins: [react(), tailwindcss()],
    server: {
      host: "127.0.0.1",
      port: webPort,
      strictPort: true,
      proxy: { "/api": { target: `http://127.0.0.1:${apiPort}`, changeOrigin: false } },
    },
    preview: { host: "127.0.0.1", port: webPort, strictPort: true, proxy: { "/api": { target: `http://127.0.0.1:${apiPort}` } } },
    build: { sourcemap: false, target: "es2022" },
  };
});

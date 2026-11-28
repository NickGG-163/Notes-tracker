import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const settings = loadEnv(mode, ".", "NOTES_");
  return {
    plugins: [react()],
    server: {
      host: "127.0.0.1",
      proxy: { "/api": settings.NOTES_DEV_API_URL || "http://127.0.0.1:8000" },
    },
  };
});

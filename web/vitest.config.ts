import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Run tests under a non-IST zone so the IST formatting tests prove the conversion.
process.env.TZ = "America/New_York";

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": new URL("./src", import.meta.url).pathname } },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    env: { TZ: "America/New_York" },
  },
});

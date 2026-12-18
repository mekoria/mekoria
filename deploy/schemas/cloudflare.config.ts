import { defineConfig } from "cf/config";

// A Cloudflare Worker with no code, which serves the files of public/.
export default defineConfig({
  worker: {
    name: "mekoria-schemas",
    compatibilityDate: "2026-12-18",
    domains: ["mekoria.dev"],
    workersDev: false,
    previewUrls: false,
  },
});

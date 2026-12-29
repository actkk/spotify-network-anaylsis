import { defineConfig } from "vite";

// The built app is served by `spotify-graph serve`; `npm run dev` proxies the API to it.
export default defineConfig({
  build: { outDir: "../src/spotify_graph/server/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:8765" } },
});

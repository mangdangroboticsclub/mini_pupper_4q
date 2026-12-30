import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

// Build identity, logged by src/main.js. Asset names are stable across builds
// (web_speed.py and sw.js expect fixed names), so this stamp tells a cached
// bundle from a new one. Override with MPX_BUILD=<label> npm run build.
const buildId =
  process.env.MPX_BUILD || new Date().toISOString().replace(/[-:TZ.]/g, "").slice(0, 12);

// Fixed chunk filenames, with the shared Three chunk stamped by build ID so a
// newly loaded viewer cannot link against an older m-three.module.js already
// evaluated in the browser's module map.
const versionedThreeChunk = {
  name: "mpx-versioned-three-chunk",
  renderChunk(code) {
    const url = `./m-three.module.js?v=${encodeURIComponent(buildId)}`;
    const stamped = code.replace(/(["'])\.\/m-three\.module\.js\1/g, JSON.stringify(url));
    return stamped === code ? null : { code: stamped, map: null };
  },
};

const robotTarget =
  process.env.ROBOT_URL ||
  `http://${process.env.ROBOT_HOST || "192.168.1.103"}:7000`;

export default defineConfig({
  plugins: [svelte(), versionedThreeChunk],

  define: {
    __MPX_BUILD__: JSON.stringify(buildId),
  },

  root: "src",
  publicDir: "../public",
  base: "/",

  build: {
    outDir: "../dist",
    emptyOutDir: true,
    minify: "terser",
    terserOptions: {
      compress: {
        drop_console: false,
        drop_debugger: true,
      },
    },
    rollupOptions: {
      output: {
        entryFileNames: "m.js",
        chunkFileNames: "m-[name].js",
        assetFileNames: (assetInfo) => {
          if (assetInfo.name?.endsWith(".css")) return "index.css";
          if (assetInfo.name?.endsWith(".svg")) return "[name][extname]";
          return "[name][extname]";
        },
      },
    },
  },

  server: {
    host: "0.0.0.0",
    port: 5173,
    strictPort: true,
    // Forward robot API + WebSocket calls to a live 4Q during development:
    //   npm run dev                    -> http://192.168.1.103:7000
    //   ROBOT_HOST=192.168.x.x npm run dev
    //   ROBOT_URL=http://mangdang-unoq.local:7000 npm run dev
    proxy: {
      "/v1": {
        target: robotTarget,
        changeOrigin: true,
        ws: true,
      },
      "/unoq": {
        target: robotTarget,
        changeOrigin: true,
      },
      "/api": {
        target: robotTarget,
        changeOrigin: true,
      },
    },
  },

  preview: {
    host: "0.0.0.0",
    port: 8080,
    strictPort: true,
  },
});

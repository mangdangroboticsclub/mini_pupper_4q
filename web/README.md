# Mini Pupper 4q Svelte web application

This directory contains the source for the 4q web app. It was initially imported from [`mpx-dog/pwa-claw`](https://github.com/mangdangroboticsclub/mpx-dog/tree/143dbb5f561a78e7f757b90d595250a4b1d69a97/pwa-claw) at upstream commit `143dbb5f561a78e7f757b90d595250a4b1d69a97` (2026-12-08).

The 86 imported upstream files were verified byte-for-byte. Uno Q-specific adaptation happens here; `../assets/` is deployment output, not a source tree to edit.

## Develop

Requires Node.js and npm. The imported toolchain uses Svelte 5 and Vite 6.

```bash
cd web
npm ci
npm test
```

Run against a robot from the host computer:

```bash
ROBOT_HOST=192.168.1.114:7000 npm run dev
```

Vite listens on `0.0.0.0:5173` and proxies `/v1` and `/api`, including WebSocket upgrades, to `http://$ROBOT_HOST`. The current Uno Q app serves those routes on port 7000, so include `:7000` in `ROBOT_HOST` as shown above; an unqualified IP would target port 80.

## Build

```bash
npm run build
```

Vite writes the production app directly to `../assets/`; `gzip-assets.mjs` then writes compressed variants beside it. This replaces the old compiled app with the current 4q source build. `node_modules/`, `www/`, and accidental intermediate `web/assets/` output are ignored.

Deploy the resulting `assets/` directory with the normal Uno Q app update process.

# Mini Pupper 4Q web frontend (`web/`)

The browser app for Mini Pupper 4Q: a Svelte 5 + Vite project based on the ESP32 firmware's
`pwa-claw` (commit `a2eb0eb` on `firmware-dev`, merged from `415600e`), kept separate from the Python backend in `../python/`.

`npm run build` writes static files to `web/dist/` (and copies `public/` into it).
`python/main.py` serves `web/dist/` (`WebUI(assets_dir_path=...)` plus `web_speed.py` for gzip and ETag/304).
`web/dist/` is committed so `tools/setup_board.sh` can install on a board that has no Node.js.
Never edit `web/dist/` directly — edit `src/` or `public/` and rebuild.

## Commands (run on a PC)

```bash
npm ci
npm run build            # outputs dist/
npm test                 # node --test tests/*.test.js
ROBOT_HOST=192.168.1.103 npm run dev
```

`npm run dev` serves Vite on port 5173 and proxies `/v1` (including WebSockets), `/unoq` and `/api`
to `http://$ROBOT_HOST:7000` (default `192.168.1.103`). Set `ROBOT_URL=http://...` to override the
full target. During dev the service worker is unregistered so cached code never hides changes.

## Layout and where 4Q changes live

- `src/app.svelte`, `src/lib/`: Svelte pages and components from `pwa-claw`, with the 4Q changes directly in source:
  - `src/lib/rlSkills.js`: the 4Q RL cards (4Q RL Walk, 4Q RL Sprint, 4Q Gallop · Steady/Fluid, 4Q Frog Hop).
  - `src/lib/RLSkillSheet.svelte`: per-skill speeds, run durations and `cmd_max` defaults.
  - `src/lib/RLWalkPage.svelte`: `POLICY_LABEL` names for the 4Q policies.
  - `src/lib/Controller.svelte`: retries `/v1/robot/moves` until it succeeds and knows one-shot gaits meanwhile.
- `src/unoq/`: UNO Q extensions bundled into `m.js` via `src/main.js` (`import "./unoq/index.js"`).
  - `camera_ui.js` also provides the shared UI helpers (`window.mpxUI`, `window.mpxCamera`) and must load first.
  - `voice_ui.js` (hold-to-talk and voice sheet), `home_ui.js` (home "Camera & voice" card),
    `skills_ui.js` (Skills tab backflip test card), `qwiic_ui.js` (Settings tab Qwiic card).
  - These files attach to Svelte-rendered DOM via MutationObservers and call the existing `/v1/...` API routes;
    Python does not serve them or inject `<script>` tags into `index.html`.
- `public/`: static files copied verbatim to `dist/` (`sw.js`, `manifest.json`, icons, `pupper_model.json`).

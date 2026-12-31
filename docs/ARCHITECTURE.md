# Architecture

How Mini Pupper 4Q is built: what runs on the UNO Q's microcontroller and on its Linux side, how they talk, and how the code is ported from firmware-dev.
Install and use: [GUIDE.md](GUIDE.md). Overview: [README](../README.md).


## System overview

```mermaid
flowchart TB
    USER(["Phone / PC browser"])

    subgraph LNX["Linux &middot; Qualcomm QRB2210 &middot; Debian &middot; python/"]
        direction LR
        WEB["Web server :7000<br/>web app + REST API"]
        NN["RL networks<br/>numpy, full weights"]
        NVS[("Settings<br/>nvs.json")]
        TJ[("Move tables<br/>tj_tables.bin")]
        GIFS[("GIF library")]
        WIFI["Wi-Fi client /<br/>access point"]
    end

    subgraph MCU["MCU &middot; STM32U585 &middot; Zephyr &middot; sketch/"]
        direction LR
        API["HTTP handlers<br/>robot &middot; studio &middot; policy"]
        CORE["Robot core<br/>gaits, moves, 200 Hz"]
        RL["RL runner<br/>guards &amp; stops"]
        UI["LCD face<br/>LVGL 9.5, GIFs"]
        SENS["IMU &amp; battery<br/>drivers"]
        CACHE[("Settings copy<br/>in flash")]
    end

    subgraph HW["UNO Q daughterboard"]
        direction LR
        SERVO["4 servo boards<br/>CN2 - CN5 &middot; SPI2"]
        LCD["ST7789 LCD<br/>J1 &middot; SPI1"]
        IMU["BMI270 + BMM150<br/>I2C2"]
        BAT["Battery VBat<br/>read via servo boards"]
    end

    WEB ~~~ NN ~~~ NVS ~~~ TJ ~~~ GIFS ~~~ WIFI
    API ~~~ CORE ~~~ RL ~~~ UI ~~~ SENS ~~~ CACHE
    SERVO ~~~ LCD ~~~ IMU ~~~ BAT

    USER -- "HTTP :7000" --> LNX
    LNX <-- "Bridge &middot; MsgPack RPC &middot; UART 460 800 Bd" --> MCU
    MCU -- "SPI &middot; I2C &middot; GPIO" --> HW
```

The two processors share no memory and no bus to the robot: **the MCU owns all
hardware**, Linux reaches it only through the Bridge. Anything with a deadline
stays on the MCU, so the robot stays safe when Linux is slow, busy or down.

## Responsibilities

| Concern | MCU - STM32U585 (`sketch/`) | Linux - QRB2210 (`python/`) |
|---|---|---|
| Motion | gaits, moves, 200 Hz servo frames, power / rest, look, joystick | streams TrajOpt / Character move rows |
| Servos | AT32 protocol on SPI2 (4 MHz), boot check, Servo Studio | - |
| Sensors | BMI270 + BMM150 IMU (remapped to the ESP board frame), battery voltage (read through the servo boards) | - |
| Display | ST7789 face, emotions, text, boot screens, GIF playback from RAM | GIF files, Display page settings |
| RL | 200 Hz ticks, observations, history, decoder, guards, stops, get-up, keep up, stairs | network evaluation (numpy, float weights) |
| HTTP | the ESP's `/v1/robot`, `/v1/studio`, `/v1/policy` handlers | web server, static app, Wi-Fi, system, display, diagnostics routes |
| Settings | a copy in flash, so the robot stands up before Linux boots | `nvs.json` (calibration, config, current caps, display) |
| Network | - | Wi-Fi client, fallback access point `MPX-Dog-XXXXXX` |
| Startup | starts at power-on from flash | App Lab app + `tools/mpx_start.sh` (re-flashes the MCU if unreachable) |

## Timing

| Loop | Period | Runs on |
|---|---|---|
| Servo frame / robot tick | 5 ms (200 Hz) | MCU |
| RL policy step | 20 ms (50 Hz) | MCU, network on Linux |
| RL network round trip | a few ms of the 20 ms step | Bridge + Linux |
| Settings sync | at start, then on change | Bridge |

## Software components

**MCU - STM32U585, Zephyr** (built with arduino-cli in *static* link mode: ~400 KB of
code run from the 768 KB flash partition). `shim_esp.cpp` maps the ESP-IDF APIs
(FreeRTOS tasks, `esp_timer`, NVS) onto Zephyr threads, so firmware-dev's code
compiles unchanged.

| Module | Files | Role |
|---|---|---|
| Robot core | `robot.cpp`, `moves_mpe_inc.h`, `stanford_gait.cpp`, `stanford_kinematics.cpp` | gaits, moves, servo frames, calibration offsets |
| Servo bus | `driver_board.c`, `spi_port.cpp` | AT32 servo boards, boot check, Servo Studio |
| IMU | `imu.cpp`, `imu_remap.cpp`, `bmi270.c`, `bmm150.c` | IMU readout and mount map |
| Power | `battery.cpp` | battery voltage, read from the AT32 servo boards |
| Display | `cap_display*.c`, `display_hw.cpp`, `mcu_display.cpp`, `gif_store.cpp` | face, emotions, GIFs (LVGL 9.5) |
| HTTP | `mcu_http.cpp`, `mcu_http_routes_inc.h`, `mcu_http_policy_inc.h` | robot, Studio and RL handlers |
| RL | `policy_run.cpp`, `policy_core.c`, `policy_files.c`, `policy_remote.cpp` | RL runner; policy files without weights; remote network call |
| Move streaming | `tj_stream.cpp` | receives move rows during a move |
| Settings cache | `nvs_cache.cpp` | settings copy in the MCU's flash |
| ESP-IDF shim | `shim_esp.cpp`, `shim_i2c.cpp` | ESP-IDF API on Zephyr |
| Skill host | `skill_host.cpp` | a Marketplace skill's robot calls (move, pose, display ...), batched from Linux; its dead-man |
| Agent tools | `agent_tools.cpp` | the Local brain's robot tools (robot_move, robot_pose, display_* ...) |

**Linux - QRB2210, Debian** (an App Lab app, brick `arduino:web_ui`, port 7000).

| Module | Files | Role |
|---|---|---|
| Web server | `main.py`, `esp_api.py`, `web_speed.py` | serves the built Svelte app `web/dist/` (gzipped + ETag via `web_speed.py`), routes the API |
| MCU link | `mcu_link.py` | Bridge supervisor: hello, settings, IP, log, move rows |
| Settings | `nvs_store.py` | `nvs.json` |
| Display | `display_api.py` | `/v1/display`, GIF library and transfer |
| RL networks | `policy_net.py`, `policies/*.mpxp` | numpy evaluation |
| Wi-Fi | `tools/mpx_wifi.py`, `tools/mpx-wifi.service` | client and fallback AP |
| Local name | `tools/setup_localname.sh`, `tools/mpx_localname.py` (`mpx-localname.service`), `tools/mpx_port80.py` (`mpx-port80.service`) | publishes `MP4-<last 3 MAC bytes>.local` via one persistent `avahi-publish-address` child and forwards TCP 80 -> `127.0.0.1:7000` in userspace (no NAT rules, works without kernel REDIRECT module); `setup_board.sh` step 4 installs it once and skips it when already active; screen label from `$APP/.mdns_name` |
| Autostart | `tools/mpx_start.sh` | starts the app at boot |
| Camera | `camera.py`, `web/src/unoq/camera_ui.js`, `tools/setup_camera.sh` | live view, picture settings, photos; the CAMERA0 device-tree fix |
| Look at me | `face_track.py`, `face/` (YuNet, MIT) | the head follows the face it sees |
| On-demand packages | `pylibs.py` | installs vosk / onnxruntime into `.pylibs/` when first needed |
| Voice and sounds | `voice.py`, `web/src/unoq/voice_ui.js` | headset sounds, voice commands (Vosk), Hold to talk |
| Board setup | `tools/setup_board.sh`, `tools/mpx_start.sh`, `tools/mpx_wifi.py` | a new board in one command, `--check`; start at power-on; Wi-Fi |
| Web frontend | `web/` (Svelte 5 + Vite, `pwa-claw` `a2eb0eb` + 4Q changes in `src/`), `web/src/unoq/` | browser app; built to `web/dist/` on a PC (`cd web && npm ci && npm run build`). `web/src/unoq/` holds the UNO Q cards/windows (`camera_ui.js`, `voice_ui.js`, `home_ui.js`, `skills_ui.js`, `qwiic_ui.js`), bundled into `m.js` |
| Headset | `tools/setup_bt_audio.sh`, `tools/mpx_bt_reconnect.sh`, `tools/mpx-bt.service` | Bluetooth audio setup, pairing, reconnect |
| Qwiic | `qwiic.py`, `web/src/unoq/qwiic_ui.js` (MCU: `qwiic.cpp`) | the Qwiic connector: Modulino LED Matrix, Buzzer, Distance (`mpx_wall_vx`: the walks' forward speed before a wall), the Settings card |
| Cloud identity | `identity.py`, `certs/` | the robot's ID from the MCU's hardware UID, enrollment, `/v1/gateway/config` |
| Cloud chat | `cloud_chat.py`, `claw/hub.py` | the Pupper chat: the cloud gateway (encrypted websocket) or the Local brain |
| Marketplace | `marketplace.py` | the Store's proxy (browse, buy, download) |
| Skills | `claw/sandbox.py`, `claw/mcu.py`, `claw/mpxe.py`, `claw/registry.py`, `claw/perms.py` | runs WebAssembly skills (wasmtime, ABI v10 incl. `mpx_rl_*` policy control on MCU); libc builtins; `.mpxe` decryption; permissions |
| Robot files, Lua | `claw/fs.py`, `claw/lua_rt.py`, `claw/api.py` | the ESP's LittleFS as `fs/`; Lua scripts (the Store's installs); `/v1/skills`, `/v1/fs`, `/v1/lua` |
| Local brain | `claw/agent.py`, `claw/llm.py`, `claw/tools.py`, `claw/skills/` | ESP-Claw's agent: the model, the robot tools, the skill docs |
| RL upload | `claw/rl_upload.py` | `mpx rl upload`: the uploaded walk "custom" |

## Inter-processor interface (Bridge)

Arduino Router Bridge: MsgPack RPC over the internal UART `/dev/ttyHS1`, set to
**460 800 Bd** ([Install, step 1](GUIDE.md#install--update)).

| Function | Direction | Purpose |
|---|---|---|
| `mp_hello` | Linux &rarr; MCU | sketch version, servo boards, SPI, IMU, LCD, GIF, free RAM |
| `mp_nvs`, `mp_nvs_done` | Linux &rarr; MCU | settings at start |
| `mp_nvs_save` | MCU &rarr; Linux | a setting changed on the robot |
| `mp_http`, `mp_http_more` | Linux &rarr; MCU | forwarded HTTP request; reply in chunks |
| `mp_net` | Linux &rarr; MCU | IP and Wi-Fi state for the screen |
| `mp_tj_want` / `mp_tj_push` | MCU &rarr; Linux / Linux &rarr; MCU | request / deliver move rows |
| `mp_gif_want` / `mp_gif_begin`, `mp_gif_put`, `mp_gif_end` | MCU &rarr; Linux / Linux &rarr; MCU | request / deliver a GIF into RAM |
| `pol_obs_put`, `pol_fwd` | MCU &rarr; Linux | RL step: observation in, 12 actions out |
| `mp_spi`, `mp_imu`, `mp_imu_map` | Linux &rarr; MCU | diagnostics: servo bus, IMU, IMU mount map |
| `mp_qw_put`, `mp_qw_show`, `mp_qw_tune`, `mp_qw_guard`, `mp_qw_state` | Linux &rarr; MCU | the Qwiic connector: matrix pictures, buzzer notes, "Stop before walls", what is plugged in and the distance |
| `mp_log` | MCU &rarr; Linux | robot log lines (`/unoq/log`) |
| `mp_hw_id` | Linux &rarr; MCU | the MCU's hardware UID (the robot's cloud identity) |
| `mp_sk` | Linux &rarr; MCU | a skill's robot calls, batched (binary, at most 168 B a request) |
| `mp_tool_put`, `mp_tool`, `mp_tool_more` | Linux &rarr; MCU | a Local brain tool call; reply in chunks |
| `mp_pol_begin`, `mp_pol_put`, `mp_pol_end`, `mp_pol_clear`, `mp_pol_crc` | Linux &rarr; MCU | an uploaded walk (without its weights) into the MCU's RAM |

## Fault behaviour

| Event | Result |
|---|---|
| Linux still booting | the robot stands up from the MCU's settings copy; the web app follows ~1 min later |
| New board, no settings copy yet | servos stay limp until Linux sends the settings (never stands on default calibration) |
| RL step not answered | the run stops as for a bad network output (graceful stop, or limp in a get-up) |
| App cannot reach the MCU at boot | `mpx_start.sh` re-flashes the MCU after one minute |
| Servo board missing at boot | shown on the screen for 30 s and in `/unoq/log` |

## Updating from firmware-dev

On the PC: `python tools/port_from_esp.py C:\esp\projects\firmware-dev` (robot,
display, RL, routes, Bosch drivers from its `managed_components`, cJSON kept as it
is in `sketch/`, the policies into `python/policies/`), and when LVGL
changes `python tools/vendor_lvgl.py C:\esp\projects\firmware-dev\lvgl`
(needs gcc).

The web frontend is a Svelte app in `web/` (from `pwa-claw`). To pull newer `pwa-claw` changes, merge its
`src/` and `public/` into `web/` and keep the 4Q source changes (RL skills in `src/lib/rlSkills.js`,
`RLSkillSheet.svelte`, `POLICY_LABEL` in `RLWalkPage.svelte`, the move retry in `Controller.svelte`,
and `import "./unoq/index.js"` in `src/main.js`). Build on the PC with `cd web && npm ci && npm run build`:
it writes `web/dist/`, which is committed and copied to the board by `setup_board.sh` — the board needs
no Node. Do not edit `web/dist/` by hand. Current base: `pwa-claw` at `a2eb0eb` (ESP `firmware-dev` tip, merged 3-way from `415600e`).

4Q adaptations for the merged PWA (`a2eb0eb`):
- `/v1/skills/registry` reports `abi_version` (10, `claw/sandbox.py` `ABI_VERSION`) and per-skill `abi`/`compatible`/`timeout_ms`, so `skillCompatibility.js` runs ABI <= 10 skills and gates newer-ABI skills with a clear message. Manifest `timeout_ms` overrides the 60 s watchdog (`0` = unlimited, legacy `behaviour: true` default). `skills.status()` (`/v1/skills/status`) reports `infinite_skill_running` (`timeout_ms == 0` running skill), `rl_policy_running` (`policy_net.running`) and `stop_required` for `GlobalStopFab.svelte` + `stopActions.js`.
- **WASM ABI v10**: `mpx_rl_select`/`start`/`cmd`/`stop`/`status` (`sandbox.py` → `mcu.py` ops 65-69 → `sketch/skill_host.cpp` on MCU) call `mpx_policy_*` directly on the MCU. `skill_host.cpp` calls `mpx_policy_start_from_skill` (`from_skill` flag in `policy_run.cpp`/`mpx_policy.h` and `robot::host::begin(preserve_skill=true)` in `robot.cpp`), sets `deadman_ms=0` for local skill runs, and `end_run` calls `stop_skill_policy()` before restoring gains so any policy started by the skill stops on return, stop, trap, or MCU deadman. MCU `MPX_FW_VERSION` = 7 (`mcu_link.FW_EXPECTED` = 7). Also provides C library builtins (`strlen`, `memcpy`, `memmove`, `memset`, `memcmp`, `strcmp`, `strncmp`, `strcpy`, `strncpy`) that clang emits and ESP's WAMR provides natively.
- `/v1/policy/store_install` is not served (404): `rlStore.js` falls back to browser download through `/v1/marketplace/skills/{id}/versions/{v}/artifact`, pure-JS SHA-256 check (`sha256.js`, works on plain HTTP), and `/v1/policy/upload` (`claw/rl_upload.py`).
- `/v1/voice` (custom ESP voice gateway) stays 404: `AISettings.svelte` hides that card by design (`/v1/voice/status` etc. from `voice.py` are unaffected).


# Install and user guide

Installing Mini Pupper 4Q on the Arduino UNO Q, and using its features. How it is built: [ARCHITECTURE.md](ARCHITECTURE.md). Overview: [README](../README.md).

## Install / update

**The easy way, on the board:** clone the repository and run the setup. It does steps 1 to 5 below, can be run
again at any time (that is also the update), and never touches the robot's own files.

    git clone --depth 1 https://github.com/mangdangroboticsclub/mini_pupper_4q.git ~/mini_pupper_4q
    bash ~/mini_pupper_4q/tools/setup_board.sh

    cd ~/mini_pupper_4q && git pull && bash tools/setup_board.sh      # update later
    bash ~/mini_pupper_4q/tools/setup_board.sh --check                # look only: what is missing?

`--no-wifi` leaves step 5 out. When something goes wrong: [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

### By hand

1. **Once: the Bridge at 460800 baud.** The face's GIFs and the RL policy need
   more than the router's default 115200. On the board:

       sudo systemctl edit arduino-router

   and put in the editor that opens:

       [Service]
       ExecStart=
       ExecStart=/usr/bin/arduino-router --unix-port /var/run/arduino-router.sock --serial-port /dev/ttyHS1 --serial-baudrate 460800

   then `sudo systemctl restart arduino-router`. (Without this the screen stays on
   "Linux is starting" and after 100 s says the router is not at 460800.)
   Check the line first with `systemctl cat arduino-router`: keep its own options
   and only add `--serial-baudrate 460800`.
2. **The MCU sketch is flashed with arduino-cli, not App Lab.** App Lab builds
   sketches in the core's "dynamic" mode, where the code is loaded into the
   MCU's 256 KB sketch RAM; this sketch (~400 KB of code: robot, LVGL, RL) does
   not fit there. The core must be 1.1.0 or newer (a new board has 0.51.0): `arduino-cli core update-index`,
   then `arduino-cli core install arduino:zephyr@1.1.0`. In "static" mode it runs from the 768 KB flash partition.
   The app folder therefore has no `sketch/`: App Lab runs only the Python side
   and leaves the MCU alone. On the board:

       mkdir -p ~/mpx_mcu
       # copy the PC's mpx_unoq\sketch folder to ~/mpx_mcu/sketch (scp -r ... arduino@<IP>:/home/arduino/mpx_mcu/)
       cd ~/mpx_mcu/sketch && arduino-cli compile --upload .

   (`sketch.yaml` picks `link_mode=static,wait_linux_boot=no`: from flash, and
   starting at power-on.) Run this again whenever `sketch/` changes.
3. The Linux side: copy `python`, `assets`, `tools`, `app.yaml` to
   `~/ArduinoApps/mpx_unoq/` (and no `sketch` folder there), then
   `arduino-app-cli app restart ~/ArduinoApps/mpx_unoq` (if it then says "Is Running" and the page is refused:
   `app stop`, ten seconds, `app start`). Restart it the same way after
   copying any Python file: the app reads its code only when it starts. The first start
   installs `python/requirements.txt` (numpy, cryptography, websockets, wasmtime, lupa):
   the board needs internet then.
4. Make it start by itself at power-on (the start script is in `tools/`):

       cp ~/ArduinoApps/mpx_unoq/tools/mpx_start.sh ~/ && chmod +x ~/mpx_start.sh
       (crontab -l 2>/dev/null | grep -v mpx_start; echo "@reboot /home/arduino/mpx_start.sh > /home/arduino/app_autostart.log 2>&1") | crontab -

   It starts the app, waits until the app reaches the MCU, and only if it does
   not within a minute flashes the MCU again (`~/app_autostart.log` ends with
   "ready after start" when all went well). The face is up ~1 min after power-on.
5. Wi-Fi like the ESP (once): the robot opens its own network when it has none,
   and the web app's Wi-Fi page can scan / join / forget networks:

       sudo apt install -y dnsmasq-base      # usually there already
       sudo cp ~/ArduinoApps/mpx_unoq/tools/mpx-wifi.service /etc/systemd/system/
       sudo systemctl daemon-reload && sudo systemctl enable --now mpx-wifi

   With no saved Wi-Fi a minute after power-on (or when it drops for 30 s) the
   board opens the open network **MPX-Dog-XXXXXX** (XXXXXX: the board's machine-id, the same every boot) at 192.168.2.1;
   the screen shows "join MPX-Dog-XXXXXX 192.168.2.1". Join it with a phone, open
   http://192.168.2.1, and pick your Wi-Fi in Settings -> Wi-Fi. The AP goes down
   while the board joins (your phone drops off it); once joined, the screen shows
   the new address. A wrong password brings the AP back. With nobody on the AP for
   3 minutes it tries the saved networks again. Logs: `journalctl -u mpx-wifi`.
6. Calibration and settings live on the board, in `~/ArduinoApps/mpx_unoq/nvs.json`.
   Keep a copy on the PC (`scp arduino@<IP>:/home/arduino/ArduinoApps/mpx_unoq/nvs.json .`)
   and copy it back to a new board before the first start.
7. Camera (optional, UNO Media Carrier + IMX219 on CAMERA0): see [Camera](#camera-uno-media-carrier-camera0).
8. Bluetooth headset (optional): see [Headset](#headset-sounds-and-voice-commands).

## Power-on: the screen and the web app

The robot stands up first: the MCU keeps a copy of the saved settings in its own
flash (`sketch/nvs_cache.cpp`, the core's storage partition), so a few seconds
after power-on the servos come up and the eyes appear, while Linux is still
booting. When the app connects it sends Linux's settings; a difference is written
to that copy and used from the next start. A new board has no copy yet: there the
servos wait for Linux the first time, and stand up at once from then on. The web
app and RL need Linux, so they are there about a minute later, as before.


The sketch is in the MCU's flash, so the screen comes up at once, before Linux:
"Mini Pupper / Linux is starting" with the seconds counting. Then:

1. "Linux is up - waiting for the robot app" (the router answered),
2. "Linux is up: 192.168.1.113:7000 ..." (the app's Python runs: the web app is
   being served from now on),
3. "Loading the saved settings" -> "Starting the servos" -> the eyes, with the
   address under them.

So the address under the eyes is the moment the web app is ready. The UNO Q's
Linux and App Lab's Docker take about a minute after the Arduino logo; that part
is the board's, the app cannot start earlier, but with step 4 it starts as soon
as App Lab can.

## Daughterboard

| | pins |
|---|---|
| Servo bus (SPI2) | D13 SCK, D11 MOSI, D12 MISO, **4 MHz** (`sketch/shim_esp.h` CONFIG_APP_SERVO_SPI_KHZ; the ESP runs 12) |
| Servo connectors | **CN2 = FL** (D10), **CN3 = FR** (D9), **CN5 = RR** (D7), **CN4 = RL** (D8) |
| LCD (ST7789, J1) | SPI1: A1 SCK, A3 MOSI, A0 CS; D5 DC, D4 RESET, D6 backlight (P-FET, low = on), 40 MHz |
| IMU | BMI270 + BMM150 on I2C2: D20 SDA, D21 SCL (address 0x68, or 0x69 if only that answers) |

Plug the legs into the connectors as in the table (the same legs as the wiring
before). "Current": the servo boards take their power straight from VBat on the
connectors now, so a weak supply no longer limits them through thin wires - there
is nothing to set in software for it.

At boot the ESP's boot check runs (each board's replies, the SPI line): a problem
shows on the screen for 30 s and in `/unoq/log`.

## Qwiic: LED Matrix, Buzzer, Distance

The UNO Q's own Qwiic connector is a free I2C bus of the microcontroller (`Wire1`, 3.3 V); the robot's
IMU is on the other one (`Wire`). Plug a **Modulino LED Matrix** in with its Qwiic cable, at any time: the
web app's **Settings -> Qwiic** card shows it, and puts a text, an icon or your drawing on it. It comes
back by itself after a restart. "Upside down" is for how it is mounted.

From a program: `POST http://<board>:7000/v1/qwiic/matrix` with `{"text": "HELLO"}`, `{"icon": "heart"}`,
`{"pixels": [8 rows of 12, "#" = on]}` or `{"off": true}`; `GET /v1/qwiic?scan=1` lists what is plugged in.

**Modulino Buzzer:** six tunes on the card; `POST /v1/qwiic/buzzer` with `{"tune": "happy"}` or your own
`{"notes": [[440, 200], [0, 50], [880, 200]]}` (Hz, ms). It also beeps at a wall and plays after each flip of the
Backflip test (the card's "Sounds" switch).

**Modulino Distance:** the live distance (up to about 1.2 m) on the card and in `GET /v1/qwiic?live=1`. With
**Stop before walls** on (off by default), the walks lose their forward speed when something is nearer than
20 / 30 / 50 cm, and earlier when the robot is fast: stick, walk buttons, voice, RL walks. Turning, sideways and
backing up still work; the matrix shows "!". Mount it at the front, level, with nothing in its view (it sees a
cone of about 18 degrees: too low or tilted down, it sees the floor). Tricks, jumps and skills that move the
joints themselves do not ask. It is a comfort, not a safety device: it can miss glass, very dark or thin things,
and with the sensor unplugged the robot walks on (the card says so).

- `sketch/qwiic.cpp` owns the bus (a low-priority task, started when first used); `python/qwiic.py` makes
  the pictures. New icons go into `ICONS` there: no new sketch.
- Other modules can be chained on the same cable. They are listed by name but do nothing yet: to add one, read
  or write it in `sketch/qwiic.cpp`'s task (never from a Bridge function or a walk), report it in
  `mpx_qwiic_state`, and give it a route in `python/qwiic.py` and a part of the card in `web/src/unoq/qwiic_ui.js`
  (then rebuild the web app on a PC: `cd web && npm run build`).
  `tools/claw_test/test_qwiic.py` runs all of it on a PC with pretend modules. Two of the same kind need different addresses (Arduino_Modulino's AddressChanger).
- The matrix draws up to 200 mA with every LED on, from the board's 3.3 V.

## Display page

As on the ESP: brightness, flip / mirror / shift, colours, emotions, text, and the
GIFs (blink, smile, sleepy, and your own up to 200 KB, 320 x 240). The GIF files
stay on Linux (`python/display_gifs/`, your uploads in `<app>/display/`); the
chosen one is sent into the MCU's RAM (a few seconds) and played from there.

## RL

The 4Q's own policies are built in: its recovery walker (`sku4q_recovery_walker`, in the
slots "walk" (`default.mpxp`) and `sku1v2_recovery`, the RL page's Balance + get up / keep up)
and its get-up (`sku4q_recovery_getup`, `getup_sku1.mpxp`). The 4Q runs as an "sku1" robot
(the SKU1's legs and IMU frame). The RL page works as on the ESP.

Four more of the 4Q's own (from mini_pupper_4_rl), each with its card in Store -> RL skills:

| Slot | Card | What it is |
|---|---|---|
| `sprint` | 4Q RL Sprint | a fast walk, Sprint 0.5 / 0.6 / 0.7 m/s, runs of 2 / 3 / 5 s |
| `gallop_fdb` | 4Q Gallop · Steady | a gallop on a 3.5 Hz stride clock, 0.4 / 0.45 / 0.5 m/s, runs of 3 / 5 / 8 s |
| `gallop_k3da` | 4Q Gallop · Fluid | the smoother-looking gallop; it drifts left: give it room |
| `frog_hop` | 4Q Frog Hop | the KAIST hop, forward only, 0.4 / 0.5 / 0.6 m/s, runs of 2 / 3 / 5 s |

The gallops are format 2 files: their input carries the stride clock (sin / cos of 2 pi 3.5 Hz t, t from when the
network starts driving). The runner reads a format 2 walk's input blocks as firmware-dev does (its policy_core.c,
port_from_esp.py hook_format2_runner); Linux (policy_net.py) and the Bridge (policy_remote.cpp) take the input layout
from the file. Format 1 files run exactly as before.

The networks themselves (0.13 - 0.77 MB of weights each) do not fit the MCU: it
keeps the files without their weights (`sketch/policy_files.c`) and, at every
20 ms policy step, sends the observation to Linux, which evaluates the network
(`python/policy_net.py`, numpy, the full files in `python/policies/`) and answers
the 12 actions. Everything with a deadline stays on the MCU: the 5 ms ticks, the
servo exchange, the IMU, the tilt / current / temperature guards and the stops.
The RL page's "network" time is that round trip (a few ms; the step allows 20).
The recovery walker's 10-step history is kept on both sides; only the newest
observation goes over the Bridge.

- Needs the 460800 baud of [Install, step 1](#install--update), and numpy (`python/requirements.txt`:
  App Lab installs it when the app starts the first time - the board needs
  internet then).
- Weights are always the file's floats (no 8 / 16-bit: Linux has the room). The
  size test (bench) measures the MCU, which has no room for big networks.
- The run and get-up logs cannot be saved as files (no file system on the MCU);
  the RL page shows them from memory. "Run without Wi-Fi" changes nothing here.
- If Linux does not answer a step, the runner stops the run as on the ESP for a
  bad network output (graceful stop, or limp in a get-up).

### Uploaded walks (`mpx rl upload`)

A walk exported with the SDK (or bought in the Store) is loaded as the policy "custom":

    mpx rl upload my_walk.mpxp --ip <board IP> --port 7000
    mpx rl run --vx 0.05 --seconds 5 --ip <board IP> --port 7000     # robot on a stand first
    mpx rl remove --ip <board IP> --port 7000

Linux keeps the full file (`fs/rl/custom.mpxp`) and runs its network; the MCU gets the file
without its weights, in RAM (`mp_pol_*`). After a reset the robot is on its built-in walk
again and the copy is handed over, not selected (`mpx rl use custom` selects it).

- **Taken:** walks for "sku1" ("sku4q" is relabelled), format 1, and format 2 walks whose skill
  block is a continuous walk with the format 1 inputs (gyro, gravity, command, joint pos,
  joint vel, previous action), e.g. the KAIST bound. The block is dropped on the robot, which
  gives the same file as `mpx rl export --format 1`. What it said that format 1 cannot carry
  is kept in `fs/rl/custom.json` and applied while "custom" drives: **forward only** (the
  stick's backward, sideways and turn are held at 0; the heading is held) and a run limit.
  A format 2 walk with other inputs (a stride clock like the gallops, the heading error) is
  kept as format 2 and runs as it is.
- **Refused, with the reason:** get-ups, one-shot skills (jumps, tricks, anything with a
  phase input), SKU2 policies. The previous "custom" stays.
- A name that clashes with a built-in gets `~up` (e.g. `sku4q_recovery_walker~up`).

## Cloud, skills and the Local brain

From the `cloud-integration` branch, merged into `main`, plus a port of firmware-dev's
skills runtime and ESP-Claw:

- **Identity:** the robot's ID (`MPX-...`) comes from the MCU's hardware UID; the key is in
  `.identity/` (never in git). Check: `http://<board>:7000/v1/gateway/config`.
- **Enrollment** (the robot's key, sealed, to the cloud) is on by default, as on the ESP: a new
  board enrolls by itself at its first start with internet. The Store needs it to sell to and
  install on this robot; without it, buying fails with 502 and the Store's error says why.
  `enrollment_state` in `/v1/gateway/config` should be `activated`. To turn it off:
  `"cloud": {"enroll": false}` in the app folder's `settings.json`, or `MPX_ENROLL=0`.
- **Marketplace skills:** the Store installs skills as on the ESP (its Lua deploy scripts,
  `.mpxe` encrypted for this robot); they run on Linux in wasmtime and move the robot through
  the MCU (`mp_sk`), with the ESP's dead-man (3 s) and watchdog (60 s). A skill's movement
  name works from the web app's move buttons.
- **SDK:** the `mpx` commands talk to port 7000: `--ip <board IP> --port 7000` (a space
  before 7000), or `MPX_HOST` / `MPX_PORT`. `mpx move build / upload / run`, `mpx rl ...`.
- **Pupper chat:** the Local brain (ESP-Claw's agent: the model through the MangDang gateway,
  or your own OpenAI- / Anthropic-compatible key; robot tools and skill docs), or the cloud
  chat. The microphone needs a secure page: over plain http, in Chrome set
  `chrome://flags/#unsafely-treat-insecure-origin-as-secure` to `http://<board IP>:7000`.
- **Not here yet:** subagents, scheduler and memory; a skill's music and microphone;
  OpenClaw's cloud Lua commands; `display_draw` draws at most 48 shapes.
- **Tests:** `tools/claw_test/run.sh` (Linux or WSL: g++, clang + wasm-ld, pytest) runs the
  real `skill_host.cpp` / `agent_tools.cpp` over a fake robot, real WebAssembly skills and the
  RL upload; `python/test_*.py` are the cloud code's own tests.

## Where things are kept

- `nvs.json` (app folder): what the ESP kept in NVS - calibration, config, current
  caps, rest timer, the display settings (`display.*`), controller scheme.
- `python/tj_tables.bin`: the TrajOpt / Character tables, streamed to the MCU while
  a move plays.
- `camera.json`: the picture settings (turn 180 degrees, white balance, colour ...).
- `photos/`: the photos taken from the web app or by voice.
- `face.json`: Look at me's flip settings.
- `voice.json`: voice and sound settings. `sounds/`: your own sounds (optional).
- `.pylibs/`, `models/`: the speech engine (vosk) and its model, and the face engine
  (onnxruntime), installed from the web app when first used.

- `.identity/`: the robot's cloud identity (its key). `fs/`: the robot's own files, as the
  ESP's LittleFS - installed skills, the Local brain's sessions (`fs/agent/`), the uploaded
  walk (`fs/rl/custom.mpxp`, `custom.json`).

None of these are in git (`.gitignore`): they are the board's own.

## Diagnostics

- `http://<board>:7000/unoq/hello` - the sketch: version, boards, SPI, IMU, LCD, GIF, free RAM.
- `http://<board>:7000/unoq/log` - the robot's log lines (the ESP's serial log).
- `http://<board>:7000/unoq/spi?edge=1&khz=4000` - servo bus clock / edge, live.
- `http://<board>:7000/unoq/imu` - the IMU: the mounting map, raw and mapped accel, and a check
  ("reads upright" when the robot stands flat). The robot reads the IMU in firmware-dev's ESP
  board frame; if the daughterboard holds the chip another way, teach it the map with two poses:
  `/unoq/imu/learn?pose=flat` (standing flat, still), then `/unoq/imu/learn?pose=nose_down`
  (back lifted, nose down 30-45 deg). It is saved (`imu.map`); `/unoq/imu/map?m=1,2,3` sets it by hand.
- `http://<board>:7000/v1/camera/status` - the camera: on/off, frame rate, the last error.
- `http://<board>:7000/v1/voice/status` - headset, microphone, what it heard, the robot's last answer.
- `http://<board>:7000/v1/face/status` - Look at me: on, sees a face, the head's yaw / pitch, detections per second.
- `http://<board>:7000/v1/gateway/config` - the cloud identity and enrollment.
- `http://<board>:7000/v1/skills/list` - installed skills. `http://<board>:7000/v1/policy` - RL: the policies, "custom" included.
- `bash tools/setup_camera.sh --check` and `bash tools/setup_bt_audio.sh status` - on the board.

## Camera (UNO Media Carrier, CAMERA0)

An IMX219 camera (Raspberry Pi Camera v2 type) on the Media Carrier's **CAMERA0**.

**Set up once, on the board:**

1. Enable the camera the official way: `sudo arduino-linux-config`, then
   UNO Media Carrier, IMX219 on CSI0, 2 lanes. Now `cam -l` lists the imx219, but
   every capture fails (`dmesg`: `imx219 0-0010: Error writing reg 0x0100: -6`).
2. Fix the device tree: `bash ~/ArduinoApps/mpx_unoq/tools/setup_camera.sh`.
   The sensor's reset line (on the carrier's I/O expander) is released too late and
   its power switch is off while it streams; the script removes the sensor's
   `reset-gpios` and keeps `cam-pwr-csi0` on (`regulator-always-on`,
   `regulator-boot-on`) in `/boot/efi/dtb/qcom/qrb2210-arduino-imola.dtb`. It keeps
   a backup (`.dtb.orig`; `--restore` puts it back) and `--check` tells whether the
   fix is in.
3. **Power the board off and on** (unplug it; a reboot can keep the sensor's bad
   state). Then `cam -c1 -C5` captures 5 frames.

Running `arduino-linux-config` again, or changing the carrier in App Lab, writes the
device tree again: run `setup_camera.sh` again after it.

**In the web app** (home screen, **Camera & voice** card):

- **Camera** opens the live window: drag it by its title; S / M / L size; the arrow
  turns the picture 180 degrees (on by default: the camera sits upside down in the
  head); the gear opens the picture settings (auto white balance, brightness,
  contrast, colour, warmth, gamma), kept on the robot in `camera.json`.
- **Photo** takes a picture, kept on the robot in `photos/`; the gallery (View in the
  message, or Photos in the camera settings) shows, downloads and deletes them.
- The camera runs only while the window is open (or for a photo) and stops 10 s
  later: its colour processing runs on the CPU, next to the RL networks.

**Look at me** (the tile, or say "look at me" / "watch me"): the robot turns its
head (body yaw up to 30 degrees, pitch up to 20) to the face it sees and keeps it in
the middle of the picture; move around and it follows. No face for 1.5 s: it looks
straight ahead again. It lets go at once when anything else moves the robot (the
sticks, a Quick action, a voice command, "stop"). Open Camera to see the face it
follows (yellow box). If the head turns away from your face, tick "flip left/right"
or "flip up/down" under the camera's gear. `python/face_track.py` runs YuNet, OpenCV's
small face detector (`python/face/`, MIT licence, ~230 KB), on a 320x240 copy of the
picture about 10 times a second, and steers the same look as the web app's POSE
stick (`/v1/robot/look`). The UNO Q's OpenCV has no dnn module, so YuNet runs through
onnxruntime, installed into `.pylibs/` the first time Look at me starts (~25 MB, once;
the tile says "Setting up..."); where OpenCV has dnn it is used directly.

`python/camera.py` reads `csi:CAMERA0` at 640x480, 15 fps through Arduino's camera
class (or the same GStreamer `libcamerasrc` pipeline) and encodes one JPEG per frame
for all viewers: `/v1/camera/stream.mjpg` also plays in VLC or a browser tab, and
`/v1/camera/snapshot.jpg` is one frame. Only one program can use the camera: stop
`cam` before opening the window. Bright windows burn out: the settings cannot bring
that back (that needs the sensor's exposure, not done).

## Headset: sounds and voice commands

The robot plays its sounds on a Bluetooth headset (or the board's jacks) and obeys
voice commands.

**Set up once, on the board** (as `arduino`, not with sudo):

    bash ~/ArduinoApps/mpx_unoq/tools/setup_bt_audio.sh            # the board, once
    bash ~/ArduinoApps/mpx_unoq/tools/setup_bt_audio.sh pair       # headset in pairing mode: lists it
    bash ~/ArduinoApps/mpx_unoq/tools/setup_bt_audio.sh pair <address>

The first line fixes what kept the headset from working on the UNO Q: WirePlumber
only gives Bluetooth audio to a user with a screen session; the HDMI login screen
(lightdm) runs its own sound system that takes the headset first; App Lab turns the
sound system off whenever the robot app stops (the headset dropped at every restart).
It also installs `mpx-bt`, a service that reconnects the paired headset whenever it
is switched on. `pair` keeps the pairing key (bonded) and trusts the headset, so no
pairing mode is needed after that. `status` shows what the board sees.

**In the web app** (home screen, **Camera & voice** card):

- **Hold to talk**: hold the tile, say a command, let go. The phone records it and
  the robot recognises it. Chrome allows the microphone only on secure pages: once
  per phone, open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add
  `http://<board>:7000`, set Enabled, Relaunch.
- **Voice** opens the sheet: the headset, what it heard and what the robot answered,
  the sound board, the settings, and **Set up speech** (once: installs the speech
  engine, Vosk, into `.pylibs/` and its English model, ~45 MB, into `models/`).
- The headset dot on the card is green while the headset is connected.

| Say | The robot |
|---|---|
| stop, halt, freeze, enough, wait | stops walking, a move or an RL run |
| forward, go, come here / back | walks forward 3 s / back 2 s |
| left, turn left / right, turn right | turns 2 s |
| stand, stand up / lie down, down, sleep | stands up / lies down (servos off) |
| sit, paw, give paw / sit up | sits and gives a paw / sits up and claps |
| dance, shake, bow, dig, look, scratch, scared, jump, spin, push up, wake up | that move |
| picture, photo, take picture, cheese | takes a photo |
| look at me, watch me | the head follows your face (Look at me) |
| speak, hello, good boy, good dog | barks |

A resting robot stands up first. Sounds play on commands, on Quick actions, on low
battery and from the sound board; your own `sounds/bark.wav`, `happy.wav`,
`chirp.wav`, `ok.wav`, `confused.wav`, `whine.wav`, `ready.wav`, `whee.wav`,
`shutter.wav` replace the built-in ones.

**Always listening** (no button, "puppy, sit") needs a microphone on the board, e.g.
a USB microphone, and the wake word first (puppy, doggy, buddy or robot). The
headset's own microphone does not work on the UNO Q: in headset mode (HFP) the
Bluetooth chip sends the call audio to its PCM pins, not to Linux, so there is no
sound and no microphone. The app keeps the headset in music mode (A2DP), where
sound works.

`python/voice.py`; settings in `voice.json`; routes under `/v1/voice/`
(`/v1/voice/test?text=puppy sit` runs a command without a microphone). Moves are
sent as the web app sends them (compact JSON: the sketch's parser wants
`"mode":"x"` with no space).

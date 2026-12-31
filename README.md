<h1 align="center">Mini Pupper 4Q</h1>

<p align="center">
  <b>An open-source robot dog on the Arduino UNO Q.</b><br>
  Real-time control on the microcontroller, AI on Linux, and RL policies you can train and upload yourself.
</p>

<p align="center">
  <a href="https://www.kickstarter.com/projects/mdrobotkits/mini-pupper-4-from-learning-to-earning-with-3dof-motors"><img alt="Kickstarter" src="https://img.shields.io/badge/Kickstarter-Mini%20Pupper%204-05CE78?logo=kickstarter&logoColor=white"></a>
  <img alt="Arduino UNO Q" src="https://img.shields.io/badge/board-Arduino%20UNO%20Q-00878F?logo=arduino&logoColor=white">
  <img alt="Python 3" src="https://img.shields.io/badge/python-3-3776AB?logo=python&logoColor=white">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-blue"></a>
</p>

<p align="center">
  <img src="docs/media/backflip.gif" width="800" alt="Mini Pupper 4Q doing a backflip">
</p>

<p align="center">
  <a href="#what-it-can-do">What it can do</a> ·
  <a href="#get-one">Get one</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#add-ons-qwiic-modules">Add-ons</a> ·
  <a href="#program-it-with-the-sdk">SDK</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

## What it can do

<table>
  <tr>
    <td width="50%"><img src="docs/media/sideflip.gif" alt="Side flip"></td>
    <td width="50%"><img src="docs/media/stairs.gif" alt="Climbing steps"></td>
  </tr>
  <tr>
    <td valign="top">
      <b>Acrobatics</b><br>
      Side flips and backflips, with the face on its screen reacting to each move. Walk, trot and turn
      with the joystick in the web app.
    </td>
    <td valign="top">
      <b>Reinforcement learning</b><br>
      Climbs steps, keeps its balance when pushed and gets back up after a fall, driven by neural
      networks trained in simulation. Train your own and load it with one command.
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/media/web-app.gif" alt="The web app on a phone next to the robot"></td>
    <td valign="top">
      <b>Camera and web app</b><br>
      Everything runs from a web page on your phone or PC: no app to install. Watch the live camera,
      take photos, and turn on <i>Look at me</i> so the head follows your face.<br><br>
      <sub>The camera is optional.</sub>
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top">
      <b>Talk to it</b><br>
      Ask Pupper to do something, by text or voice. It answers and acts: walks, poses, shows faces.
      The agent runs on the robot with MangDang's model or your own API key. With a Bluetooth headset
      it also follows spoken commands offline.
    </td>
    <td width="50%" valign="top">
      <b>Marketplace skills</b><br>
      Install moves and behaviours from the Store, or write your own in C and upload them with the SDK.
      Skills run in a sandbox; the robot's safety limits always stay in charge.
    </td>
  </tr>
</table>

## Get one

<p align="center">
  <img src="docs/media/mini-pupper-4q.jpg" width="440" alt="Mini Pupper 4Q with its camera">
</p>

The robot is **Mini Pupper 4** by MangDang:
**[back it on Kickstarter](https://www.kickstarter.com/projects/mdrobotkits/mini-pupper-4-from-learning-to-earning-with-3dof-motors)**.

This repository runs it on an **Arduino UNO Q** mounted on the Mini Pupper UNO Q daughterboard.

## Quick start

**1. Hardware.** Mini Pupper 4, an Arduino UNO Q and the Mini Pupper UNO Q daughterboard.

**2. First start of the board.** Connect the UNO Q to your PC with USB-C, open
[Arduino App Lab](https://www.arduino.cc/en/software/) and follow it once: name, password, Wi-Fi.
Then close App Lab.

**3. Install.** Put the robot on a stand, log in to the board and run two commands. They do everything:
the settings, the microcontroller, the app, the start at power-on and the Wi-Fi.

```bash
ssh arduino@<board name>.local
```
```bash
git clone --depth 1 https://github.com/mangdangroboticsclub/mini_pupper_4q.git ~/mini_pupper_4q
```
```bash
bash ~/mini_pupper_4q/tools/setup_board.sh
```

It takes 10 to 20 minutes the first time and ends with the robot's address. (`git: command not found`?
`sudo apt install -y git` first.)

**4. Open the web app.** Go to `http://<robot IP>:7000` on your phone or PC (the address is also on the
robot's screen), or `http://MP4-<MAC>.local` with no port (setup derives the last 3 MAC bytes, e.g.
`MP4-F566E7.local`, and shows it on screen). Do **Settings → Calibration** first, still on the stand. With no Wi-Fi, the robot opens
its own network `MPX-Dog-XXXXXX`: join it and open `http://192.168.2.1:7000`.

**Update later:**

```bash
cd ~/mini_pupper_4q && git pull && bash tools/setup_board.sh
```

**Something wrong?** `bash ~/mini_pupper_4q/tools/setup_board.sh --check` says what to fix, and
[Troubleshooting](docs/TROUBLESHOOTING.md) has the problems we ran into ourselves.
Camera, headset and the steps by hand: [the install guide](docs/GUIDE.md#install--update).

## Add-ons: Qwiic modules

<table>
  <tr>
    <td width="38%"><img src="docs/media/qwiic-card.png" alt="The Qwiic card in the web app: distance, stop before walls, buzzer tunes and LED matrix icons"></td>
    <td valign="top">
      The UNO Q has a Qwiic connector. Plug a module in, chain more behind it, and it appears in the web
      app under <b>Settings → Qwiic</b>. No soldering, no code. All of them are optional.<br><br>
      <b><a href="https://store.arduino.cc/products/modulino-led-matrix">Modulino LED Matrix</a></b><br>
      Scrolling text, icons, animations or your own drawing.<br><br>
      <b>Modulino Distance</b><br>
      Shows the distance ahead. Turn on <i>Stop before walls</i> and the robot stops walking forward in
      front of an obstacle.<br><br>
      <b>Modulino Buzzer</b><br>
      Tunes and beeps: at a wall, and after each flip of the backflip test.<br><br>
      <sub>Stop before walls is a comfort, not a safety device: it can miss glass and dark objects, and
      tricks do not use it.</sub>
    </td>
  </tr>
</table>

Use them from your own program too:

```bash
curl -X POST http://<robot IP>:7000/v1/qwiic/matrix -d '{"text": "HELLO"}'
curl -X POST http://<robot IP>:7000/v1/qwiic/buzzer -d '{"tune": "happy"}'
curl "http://<robot IP>:7000/v1/qwiic?live=1"
```

Mounting, all commands and how to add another module: [Qwiic guide](docs/GUIDE.md#qwiic-led-matrix-buzzer-distance).

## Program it with the SDK

The [Mini Pupper 4 SDK](https://github.com/mangdangroboticsclub/mini_pupper_4_sdk) (`mpx`) builds and
uploads skills and RL policies. On the UNO Q, add `--port 7000` to every command.

```bash
pip install "mpx[all] @ https://github.com/mangdangroboticsclub/mini_pupper_4_sdk/archive/refs/heads/main.zip"
mpx doctor

# a Move skill in C
mpx move init hello --lang c --yes
cd hello
mpx move build src/hello.c --validate
mpx move upload build/hello.wasm --ip <robot IP> --port 7000
mpx move run hello.wasm --ip <robot IP> --port 7000

# your own RL walk (start with the robot on a stand)
mpx rl upload my_walk.mpxp --ip <robot IP> --port 7000
mpx rl run --vx 0.2 --seconds 5 --ip <robot IP> --port 7000
```

## How it works

<p align="center">
  <img src="docs/media/inside.gif" width="520" alt="Inside Mini Pupper 4Q: Arduino UNO Q, expansion board, battery, camera and Media Carrier">
</p>

The UNO Q has two processors. The microcontroller does everything with a deadline; the Linux side
does everything that needs memory, networking or AI.

| | Microcontroller (real time) | Linux |
|---|---|---|
| **Movement** | Gaits and moves, servo control 200 times a second | Streams long moves to the microcontroller |
| **Balance (RL)** | Sensors, safety limits and stops, 50 control steps a second | Runs the neural network for each step |
| **Screen** | Face, emotions and animations | GIF library and display settings |
| **Talking** | Carries out the robot actions the agent asks for | Chat, voice commands and the agent |
| **Skills** | Executes a skill's moves within the robot's limits | Runs Marketplace skills in a sandbox |
| **Camera** | - | Live view, photos and face tracking |
| **Web app** | - | Web server on port 7000, Wi-Fi and settings |

The microcontroller owns every motor and sensor. Linux reaches it only through the Arduino Bridge,
so the robot stays safe when Linux is busy or restarting.

More: [Architecture](docs/ARCHITECTURE.md) · [Install and user guide](docs/GUIDE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

## Roadmap

- [x] Movements, tricks, face and web app
- [x] RL walker and get-up; upload your own walks with `mpx rl upload`
- [x] Marketplace skills, cloud identity and the Pupper chat with an on-robot agent
- [x] Camera, *Look at me* and voice commands
- [x] Qwiic add-ons: LED Matrix, Distance and Buzzer
- [x] One-command board setup and self-check
- [ ] Upload your own get-ups and one-shot skills (jumps, tricks)
- [ ] More Qwiic modules (buttons, knob, light, temperature)
- [ ] Agent memory, scheduler and sub-agents
- [ ] Skills that play music and listen through the microphone
- [ ] OpenClaw cloud commands
- [ ] HTTPS, so the microphone works without a browser setting

## Contributing

Issues and pull requests are welcome, and the open roadmap items are a good place to start.
Before opening a pull request, run the tests with `tools/claw_test/run.sh` (Linux or WSL).
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains how the code is laid out.

The browser frontend is a Svelte app in its own directory, `web/`. Its built output is `web/dist/`,
which `python/main.py` serves. After changing anything in `web/src/` (or `web/public/`), rebuild it
on a PC and commit `web/dist/` so the board can update without Node:

```bash
cd web
npm ci
npm run build
npm test
```


## Credits

- [Arduino](https://www.arduino.cc/): the UNO Q board, App Lab and the Router Bridge.
- [ESP-Claw](https://github.com/espressif/esp-claw) by Espressif: the agent behind the Pupper chat.
- [LVGL](https://lvgl.io/): the robot's screen.
- [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (MIT): face detection for *Look at me*.

## License

[Apache License 2.0](LICENSE)

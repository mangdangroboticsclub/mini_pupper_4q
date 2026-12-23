# Troubleshooting

Most of these happened to us on a real board. Start with the check: it changes nothing and says what to fix.

```bash
bash ~/mini_pupper_4q/tools/setup_board.sh --check
```

No SSH yet? Open a terminal on your PC and type `ssh arduino@<board name>.local`, or use the
address on the robot's screen. The name and password are the ones you chose in Arduino App Lab.

**Jump to:** [Before you start](#before-you-start) · [Setup and flashing](#setup-and-flashing) ·
[Web app does not open](#the-web-app-does-not-open) · [Screen and Wi-Fi](#screen-and-wi-fi) ·
[Moving](#moving) · [RL](#rl-policies) · [Store](#store) · [Qwiic](#qwiic-add-ons) · [Camera and headset](#camera-and-headset)

## Before you start

- **Your PC or the board?** `C:\...` paths and `scp` belong in PowerShell on your PC. A prompt like
  `arduino@name:~$` is the board, which has no `C:` drive.
- **Paste one command at a time.** Several pasted at once can run into each other.
- **Close Arduino App Lab** before copying files or flashing.
- **The board's address can change.** Use the one on the robot's screen.
- **The password shows nothing while you type it.** That is normal.

## Setup and flashing

| What you see | Why | Fix |
|---|---|---|
| The compile stops at `wait_linux_boot` (invalid option) | A new board comes with an old Arduino core (0.51.0) | `arduino-cli core update-index`, then `arduino-cli core install arduino:zephyr@1.1.0` |
| `Arduino_RouterBridge.h: No such file` | From core 1.1.0 the Bridge is a separate library | Use this repository's `sketch/sketch.yaml`: it lists the right versions |
| App Lab cannot build the sketch, or it does not fit | App Lab builds it for the 256 KB sketch RAM; it needs the 768 KB flash | Flash with `arduino-cli`, and keep no `sketch` folder in `~/ArduinoApps/mpx_unoq` |
| `Warn : Adding extra erase range` while flashing | Normal | Nothing to do |
| The screen stays on "Linux is starting" | The Bridge is at 115200 baud, the robot needs 460800 | Run `setup_board.sh`, or [step 1 by hand](GUIDE.md#by-hand) |
| You copied new files, but nothing changed | The app reads its code only when it starts; the sketch runs only once flashed | Restart the app after Python files, flash after `sketch/` files |
| Not sure the copy arrived | | Compare `md5sum <file>` on the board with `certutil -hashfile <file> MD5` on Windows |

## The web app does not open

| What you see | Why | Fix |
|---|---|---|
| `ERR_CONNECTION_REFUSED` | The port is missing, or the app is stopped | Open `http://<address>:7000`, with the `:7000`. Still refused: start the app (below) |
| `App "Mini Pupper UNO Q" Is Running` after a restart, and then nothing answers | `app restart` stopped the app, then thought it was still running | Stop, wait, start (below) |
| It starts but the page stays refused | The app crashed, often because only some files were copied | `docker logs --tail 40 mpx_unoq-main-1` says why |
| `app ps` ends with "not implemented" | This version of `arduino-app-cli` does not have it | Harmless |
| The page still looks old | The browser kept it | Close the tab and open it again |

```bash
arduino-app-cli app stop ~/ArduinoApps/mpx_unoq
sleep 10
arduino-app-cli app start ~/ArduinoApps/mpx_unoq
```

## Screen and Wi-Fi

| What you see | Why | Fix |
|---|---|---|
| No address on the screen | The Wi-Fi helper is not installed | Run `setup_board.sh`. Its log: `journalctl -u mpx-wifi -n 80` |
| The robot does not start by itself at power-on | The start entry is missing | Run `setup_board.sh`. Its log: `~/app_autostart.log`, ending in "ready after start" |
| The screen says "join MPX-Dog-..." | The robot has no Wi-Fi (or you forgot it in the app) and opened its own | Join it with your phone, open `http://192.168.2.1:7000`, then Settings -> Wi-Fi |
| Your phone joins MPX-Dog but the page does not open | The phone uses mobile data, because this network has no internet | Turn mobile data off and choose "stay connected" |
| MPX-Dog disappears for half a minute | With nobody on it, the robot looks for its saved Wi-Fi every 3 minutes | Wait and join again |

## Moving

| What you see | Why | Fix |
|---|---|---|
| "Sketch not answering" when an RL policy starts, then nothing moves | Older versions could block the Bridge | Update both the sketch and the app |
| A button does nothing or stops at once; the app feels slow | Older versions sent "stop" when you lifted your finger, and let commands wait behind status requests | Update. `http://<address>:7000/unoq/timing` shows where the time goes |
| A backflip is refused or falls short | The battery is low | Charge it fully. The Backflip test shows the voltage |
| The wrong leg moves | The legs are on other connectors | [Connector table](GUIDE.md#daughterboard) |
| It leans or walks crooked | Not calibrated on this board | Settings -> Calibration. To keep it for another board, copy `nvs.json` |

## RL policies

| What you see | Why | Fix |
|---|---|---|
| `mpx` cannot find the robot | The UNO Q uses port 7000 | Add `--port 7000` to every command |
| A format 2 walk is refused although you updated | The app still runs the old code | Stop and start the app |
| An upload is refused with a reason | Get-ups, jumps and SKU2 policies cannot be uploaded yet | [What is taken](GUIDE.md#uploaded-walks-mpx-rl-upload) |
| "Network" time is high, or the run stops | The Bridge is slow or Linux is busy | Check the Bridge speed with `--check`; close the camera window |

Try every new policy with the robot on a stand first.

## Store

| What you see | Why | Fix |
|---|---|---|
| "Couldn't reach the Store" | The robot itself has no internet (your phone's does not help) | Connect the robot to a Wi-Fi with internet |
| Buying fails with error 502 | The robot is not registered with the cloud yet | `http://<address>:7000/v1/gateway/config` should say `"enrollment_state": "activated"`. New boards register at their first start with internet; older versions had this off |

## Qwiic add-ons

| What you see | Why | Fix |
|---|---|---|
| "Nothing plugged in" | The cable, or the module was not seen | Push both plugs in fully, then press **Scan again** |
| "Compile and upload it again" | The sketch is older than the app | Flash the sketch |
| Your own sketch finds nothing on Qwiic | The connector is `Wire1`, not `Wire` | Use `Wire1.begin()` |
| "The Qwiic lines are held down" | A module hangs or a plug is crooked | Unplug the cable and plug it in again |
| The robot stops with nothing in front | The Distance sees the floor or a part of the robot | Mount it higher, level, with a free view |
| It does not stop at glass | The sensor cannot see it | Do not rely on it for safety |
| Two of the same module do not work together | They have the same address | Give one another address with Arduino_Modulino's AddressChanger |

## Camera and headset

| What you see | Why | Fix |
|---|---|---|
| The camera is listed but every picture fails (`Error writing reg 0x0100: -6`) | The carrier holds the sensor in reset | `bash ~/ArduinoApps/mpx_unoq/tools/setup_camera.sh`, then unplug the board and plug it in again |
| The camera stopped after `arduino-linux-config` | It wrote the device tree again | Run `setup_camera.sh` again |
| The browser blocks the microphone | It needs a secure page | The Chrome setting under [Pupper chat](GUIDE.md#cloud-skills-and-the-local-brain) |
| The headset drops or does not connect | | `bash ~/ArduinoApps/mpx_unoq/tools/setup_bt_audio.sh status` |

## Still stuck?

Open an issue with:

1. what `setup_board.sh --check` printed;
2. the last lines of `docker logs --tail 40 mpx_unoq-main-1`;
3. what `http://<address>:7000/unoq/log` shows;
4. a photo of the robot's screen.

Never post the `.identity` folder: it holds your robot's private key.

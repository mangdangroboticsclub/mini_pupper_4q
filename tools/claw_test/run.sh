#!/bin/sh
# Build the MCU emulator and the test skills, then run the tests.
#   needs: g++, clang (wasm32 target) + wasm-ld, python3 with fastapi httpx pytest wasmtime lupa cryptography websockets
set -e
cd "$(dirname "$0")"
SK=../../sketch
mkdir -p build/stub/arduino
printf '' > build/stub/arduino/__init__.py
cat > build/stub/arduino/app_utils.py <<'EOF'
class _B:
    def provide(self, *a, **k): pass
    def call(self, *a, **k): raise RuntimeError("no bridge in tests")
Bridge = _B()
class App:
    @staticmethod
    def run(): pass
EOF
g++ -std=gnu++17 -fPIC -shared -I$SK -o build/libemu.so glue.cpp fake_robot.cpp $SK/skill_host.cpp $SK/agent_tools.cpp -x c $SK/cJSON.c
for f in a b c d e; do
  clang --target=wasm32 -O2 -nostdlib -Wl,--no-entry -Wl,--allow-undefined -o build/$f.wasm skills/$f.c
done
python3 - <<'EOF'
import json
def leb(n):
    out = bytearray()
    while True:
        b = n & 0x7f; n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n: return bytes(out)
def add(f, m):   # the "mpx" manifest section, as mpx-cli embeds it
    w = open(f, "rb").read()
    body = leb(3) + b"mpx" + json.dumps(m).encode()
    open(f, "wb").write(w + b"\x00" + leb(len(body)) + body)
add("build/a.wasm", {"slug": "abitest", "title": "ABI test", "description": "exercises the host functions", "tags": ["test", "abi"], "abi": 9})
add("build/b.wasm", {"slug": "spinner", "behaviour": True})
add("build/c.wasm", {"slug": "moonwalk", "title": "Moonwalk", "description": "Slides backwards like Michael Jackson", "provides_gait": "moonwalk", "tags": ["dance", "moon walk"], "abi": 9})
add("build/e.wasm", {"slug": "rl10test", "title": "RL ABI v10 test", "tags": ["test", "rl", "abi"], "abi": 10})
EOF
python3 -m pytest -q -p no:cacheprovider -W ignore test_claw.py test_rl_upload.py test_web.py test_qwiic.py test_setup_board.py "$@"

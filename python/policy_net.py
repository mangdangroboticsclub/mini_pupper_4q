"""policy_net.py -- the RL networks, for the sketch's runner (policy_run.cpp).

firmware-dev runs omniRL's policies on the ESP32-S3 (policy_core.c pol_forward:
dense layers, ELU between them). The UNO Q's MCU has no room for their weights
(0.13 to 0.77 MB each), so it keeps the files without them (port_from_esp.py)
and asks here at every policy step (policy_remote.cpp):

  pol_fwd(id, seq, flag, obs)  -> 12 float32 (the raw action)
      id    FNV-1a of the policy's name (the header's)
      flag  0: obs is this step's observation (one frame), pushed on the history
            1: the same, a fresh start: every slot of the history is it
            2: the whole stacked input came first (pol_obs_put pieces)
  pol_obs_put(offset, bytes)   -> True

The history (contract.py HistoryStacker, policy_core.c pol_hist_stack_prog): each
input block's frames oldest to newest, the blocks concatenated. The blocks are the
file's: a version 2 file's SKL1 inputs (e.g. the gallop's 47 floats with its stride
clock), a version 1 file's 45 (gyro, gravity, command, joint pos, joint vel,
previous action)."""
import glob
import os
import struct
import threading
import time

import numpy as np

from arduino.app_utils import Bridge

HERE = os.path.dirname(os.path.abspath(__file__))
ACT = 12
FIXTURE_TOL = 1e-3                                 # the file's own fixtures, reproduced to this (raw action units)
V1_BLOCKS = (3, 3, 3, 12, 12, 12)                 # policy_core.c pol_program_v1
SKL_MAGIC = 0x314C4B53                            # "SKL1", the last 340 bytes of a version 2 file
IN_SIZE = {1: 3, 2: 3, 3: 3, 4: 3, 5: 2, 6: 12, 7: 12, 8: 12, 9: 1}   # POL_IN_*; 10 (ZERO): its parameter


def input_blocks(data):
    """the sizes of one observation's input blocks, in order"""
    if struct.unpack_from("<I", data, 4)[0] < 2:
        return V1_BLOCKS
    s = len(data) - 340
    if s < 640 or struct.unpack_from("<III", data, s) != (SKL_MAGIC, 1, 85):
        raise ValueError("a version 2 file without its skill block")
    n = struct.unpack_from("<I", data, s + 176)[0]
    blocks = []
    for i in range(n):
        k, param = struct.unpack_from("<If", data, s + 180 + 8 * i)
        blocks.append(int(round(param)) if k == 10 else IN_SIZE.get(k, 0))
        if blocks[-1] <= 0:
            raise ValueError("unknown input block %d" % k)
    return tuple(blocks)

_last_fwd = [0.0]


def running(within=1.0):
    """True while an RL run is going (a pol_fwd in the last second): the 3 s background jobs
    (mcu_link's mp_hello check, voice's headset scan) wait, so no 20 ms step is answered late"""
    return time.monotonic() - _last_fwd[0] < within


def fnv1a(name):
    x = 2166136261
    for c in name.encode():
        x = ((x ^ c) * 16777619) & 0xFFFFFFFF
    return x


def to_i32(u):
    return u - (1 << 32) if u >= (1 << 31) else u


class Net:
    def __init__(self, path):
        data = open(path, "rb").read()
        magic, ver = struct.unpack_from("<II", data, 0)
        if magic != 0x5058504D:
            raise ValueError("not an MPXP file")
        self.name = data[16:64].split(b"\0")[0].decode()
        n_layers = struct.unpack_from("<I", data, 80)[0]
        dims = struct.unpack_from("<9I", data, 84)[:n_layers + 1]
        self.history = max(1, struct.unpack_from("<I", data, 132)[0])
        self.blocks = input_blocks(data)
        self.frame = sum(self.blocks)
        if dims[0] != self.frame * self.history:
            raise ValueError("%d inputs for %d x %d" % (dims[0], self.frame, self.history))
        self.starts = [sum(self.blocks[:t]) for t in range(len(self.blocks) + 1)]
        self.layers = []
        off = 640
        for l in range(n_layers):
            i, o = dims[l], dims[l + 1]
            W = np.frombuffer(data, dtype="<f4", count=i * o, offset=off).reshape(o, i)
            off += 4 * i * o
            b = np.frombuffer(data, dtype="<f4", count=o, offset=off)
            off += 4 * o
            self.layers.append((W.astype(np.float32), b.astype(np.float32)))
        self.frames = np.zeros((self.history, self.frame), dtype=np.float32)
        self.dims = dims
        # the file's fixtures: this network must reproduce them. The MCU's self-test answers them from the file
        # (policy_remote.cpp), so this is where the network itself is checked
        n_fix = struct.unpack_from("<I", data, 128)[0]
        if n_fix:
            obs = np.frombuffer(data, dtype="<f4", count=n_fix * dims[0], offset=off).reshape(n_fix, dims[0])
            act = np.frombuffer(data, dtype="<f4", count=n_fix * ACT, offset=off + 4 * n_fix * dims[0])
            act = act.reshape(n_fix, ACT)
            worst = max(float(np.abs(self.forward(obs[k]) - act[k]).max()) for k in range(n_fix))
            if not worst <= FIXTURE_TOL:
                raise ValueError("its network misses its own fixtures (%.3g)" % worst)
            self.fixture_err = worst

    def forward(self, x):
        x = x.astype(np.float32)
        last = len(self.layers) - 1
        for l, (W, b) in enumerate(self.layers):
            x = W @ x + b
            if l < last:
                x = np.where(x > 0, x, np.expm1(np.minimum(x, 0))).astype(np.float32)   # ELU
        return x

    def stacked(self):
        S = self.starts
        return np.concatenate([self.frames[:, S[t]:S[t + 1]].reshape(-1) for t in range(len(self.blocks))])

    def unstack(self, x):
        L, S = self.history, self.starts
        o = 0
        for t in range(len(self.blocks)):
            n = S[t + 1] - S[t]
            self.frames[:, S[t]:S[t + 1]] = x[o:o + n * L].reshape(L, n)
            o += n * L


class Policies:
    def __init__(self, log):
        self.log = log
        self.nets = {}
        self.lock = threading.Lock()
        self.staging = bytearray()
        for p in sorted(glob.glob(os.path.join(HERE, "policies", "*.mpxp"))):
            try:
                n = Net(p)
                self.nets[to_i32(fnv1a(n.name))] = n
                self.nets[fnv1a(n.name)] = n
            except Exception as e:
                log("policy %s not loaded: %s" % (os.path.basename(p), e))
        names = sorted({n.name for n in self.nets.values()})
        log("RL networks on Linux: %s" % (", ".join(names) or "none"))
        Bridge.provide("pol_fwd", self.fwd)
        Bridge.provide("pol_obs_put", self.obs_put)

    def add(self, path):
        """an uploaded policy (claw/rl_upload.py, the slot "custom"): its network, under its name's id"""
        n = Net(path)
        with self.lock:
            self.nets[to_i32(fnv1a(n.name))] = n
            self.nets[fnv1a(n.name)] = n
        self.log("RL network added on Linux: %s" % n.name)
        return n.name

    def obs_put(self, offset, data):
        data = bytes(data)
        with self.lock:
            offset = int(offset)
            if offset == 0:
                self.staging = bytearray()
            if offset != len(self.staging):
                return False
            self.staging += data
        return True

    def fwd(self, net_id, seq, flag, obs):
        _last_fwd[0] = time.monotonic()
        net = self.nets.get(int(net_id))
        if net is None:
            return b""
        flag = int(flag)
        with self.lock:
            if net.history <= 1:
                x = np.frombuffer(bytes(obs), dtype="<f4")
                if x.size != net.dims[0]:
                    return b""
            else:
                if flag == 2:
                    x = np.frombuffer(bytes(self.staging), dtype="<f4")
                    if x.size != net.dims[0]:
                        return b""
                    net.unstack(x)
                else:
                    f = np.frombuffer(bytes(obs), dtype="<f4")
                    if f.size != net.frame:
                        return b""
                    if flag == 1:
                        net.frames[:] = f
                    else:
                        net.frames[:-1] = net.frames[1:]
                        net.frames[-1] = f
                x = net.stacked()
            return net.forward(x).astype("<f4").tobytes()

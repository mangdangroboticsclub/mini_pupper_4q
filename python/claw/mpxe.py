"""claw/mpxe.py -- encrypted marketplace skills (.mpxe), as main/wasm/wasm_decrypt.cc.

  0  "MPXE"            4  version (1)        5  wrap IV (12)
  17 wrapped skill key (32 + 16 tag)          65 key algo (0)
  66 skill id hash (8) 74 WASM IV (12)        86 encrypted WASM ... 16-byte tag

The robot key (identity.py, the same derivation as the ESP's mpx_identity)
unwraps the skill key with AAD "wasm-wrap:v1:<robot id>", so a blob bought for
another robot does not open here; the skill key opens the WASM with AAD
"wasm-skill:v1:<hex of the id hash>". Like the ESP, a frame with one stray byte
appended is retried one byte shorter (still fully authenticated).
"""
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"MPXE"
HEADER = 86
TAG = 16
MIN_SIZE = HEADER + 1 + TAG


class MpxeError(Exception):
    """code: truncated / version / no_key / unwrap / decrypt"""

    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def is_mpxe(data):
    return bytes(data[:4]) == MAGIC


def decrypt(data, robot_key, robot_id):
    data = bytes(data)
    if len(data) < MIN_SIZE:
        raise MpxeError("truncated", "encrypted skill is too small")
    if data[4] != 1:
        raise MpxeError("version", "unsupported MPXE version %d" % data[4])
    if not robot_key or not robot_id:
        raise MpxeError("no_key", "this robot has no identity yet (cloud enrollment)")
    wrap_iv = data[5:17]
    wrapped = data[17:65]
    id_hash = data[66:74]
    wasm_iv = data[74:86]
    try:
        skill_key = AESGCM(bytes(robot_key)).decrypt(wrap_iv, wrapped,
                                                     ("wasm-wrap:v1:%s" % robot_id).encode("ascii"))
    except (InvalidTag, ValueError):
        raise MpxeError("unwrap", "this skill was bought for a different robot (or is damaged)")
    aad = ("wasm-skill:v1:%s" % id_hash.hex()).encode("ascii")
    body = data[HEADER:]
    for cut in (0, 1):                       # the ESP's one-stray-byte retry
        frame = body[:len(body) - cut] if cut else body
        if len(frame) <= TAG:
            break
        try:
            return AESGCM(skill_key).decrypt(wasm_iv, frame, aad)
        except (InvalidTag, ValueError):
            continue
    raise MpxeError("decrypt", "encrypted skill failed authentication")


def encrypt(wasm, robot_key, robot_id, skill_id="test", skill_key=None, iv1=None, iv2=None):
    """the marketplace's side, for tests and for a developer's own robot"""
    import hashlib
    import os
    skill_key = skill_key or os.urandom(32)
    iv1 = iv1 or os.urandom(12)
    iv2 = iv2 or os.urandom(12)
    id_hash = hashlib.sha256(skill_id.encode()).digest()[:8]
    wrapped = AESGCM(bytes(robot_key)).encrypt(iv1, skill_key, ("wasm-wrap:v1:%s" % robot_id).encode())
    body = AESGCM(skill_key).encrypt(iv2, bytes(wasm), ("wasm-skill:v1:%s" % id_hash.hex()).encode())
    return MAGIC + b"\x01" + iv1 + wrapped + b"\x00" + id_hash + iv2 + body

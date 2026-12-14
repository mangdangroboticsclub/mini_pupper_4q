"""claw/mcu_tool.py -- calling a robot tool in sketch/agent_tools.cpp over the Bridge.

The arguments go up in pieces (mp_tool_put), the tool runs (mp_tool -> "total|inline"),
and a reply too long to come back inline is fetched in pieces (mp_tool_more).
One tool call at a time: the sketch keeps one argument buffer and one reply.
"""
import json
import threading

PIECE = 160


class ToolLink:
    def __init__(self, bridge_call):
        """bridge_call(name, *args) -> result, e.g. lambda n, *a: Bridge.call(n, *a, timeout=5)"""
        self.call = bridge_call
        self.lock = threading.Lock()

    def run(self, name, args=None):
        """(ok, reply_text): ok False when the sketch could not be reached"""
        data = json.dumps(args or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.lock:
            try:
                for off in range(0, max(len(data), 1), PIECE):
                    if not self.call("mp_tool_put", off, data[off:off + PIECE]):
                        return False, "the robot's tool call was refused (arguments too large?)"
                head = str(self.call("mp_tool", name))
                total_s, _, inline = head.partition("|")
                total = int(total_s or 0)
                if inline or total == 0:
                    return True, inline
                buf = bytearray()
                while len(buf) < total:
                    piece = bytes(self.call("mp_tool_more", len(buf)) or b"")
                    if not piece:
                        break
                    buf += piece
                return True, buf.decode("utf-8", "replace")
            except Exception as e:
                return False, "the sketch is not answering: %s" % e

    def json(self, name, args=None):
        """the reply as a dict ({} when it is not JSON or the call failed)"""
        ok, text = self.run(name, args)
        if not ok:
            return {}
        try:
            j = json.loads(text)
            return j if isinstance(j, dict) else {}
        except ValueError:
            return {}

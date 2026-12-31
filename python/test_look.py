import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gesture  # noqa: E402


class FakeClock:
    def __init__(self, t=100.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += float(s)


class FakeLookRobot:
    def __init__(self, clock, power_state="holding"):
        self.clock = clock
        self.power_state = power_state
        self.gait_mode = "none"
        self.calls = []
        self.rl_running = False

    def http(self, method, uri, body_str=""):
        assert ": " not in body_str, "non-compact JSON: %r" % body_str
        body = json.loads(body_str) if body_str else {}
        self.calls.append((method, uri, body_str))
        if method == "GET" and uri == "/v1/robot/status":
            return 200, {"mode": self.gait_mode}
        if method == "POST" and uri == "/v1/robot/gait":
            mode = body.get("mode", "")
            if mode and mode != "none":
                self.gait_mode = mode
            else:
                self.gait_mode = "none"
            return 200, {"ok": True, "mode": mode}
        if method == "GET" and uri == "/v1/robot/power":
            return 200, {"ok": True, "state": self.power_state}
        if method == "POST" and uri == "/v1/robot/power":
            if body.get("action") == "wake":
                self.power_state = "holding"
            return 200, {"ok": True, "state": self.power_state}
        raise AssertionError("unexpected %s %s" % (method, uri))

    def gait_posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1] == "/v1/robot/gait"]


def make_look(clk, rob, follow_driving_ref):
    cfg = gesture._clean_cfg({"look_execute": True, "look_reset_s": 0.5, "look_event_ttl_s": 0.6})

    def can_look():
        if follow_driving_ref[0]:
            return False, "follow driving"
        if rob.rl_running:
            return False, "RL running"
        return True, ""

    lc = gesture.LookController(rob.http, is_rl_fn=lambda: rob.rl_running, can_look_fn=can_look,
                                clock=clk, sleep_fn=lambda s: setattr(clk, "t", clk.t + s))
    lc.set_state(True, True, cfg)
    return lc, cfg


class LookControllerTests(unittest.TestCase):
    def test_disabled_sends_zero_robot_posts(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        lc, cfg = make_look(clk, rob, [False])
        lc.set_state(True, True, dict(cfg, look_execute=False))
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 1.0})
        lc.run_once()
        self.assertEqual(rob.gait_posts(), [])
        self.assertEqual(rob.calls, [])

    def test_executes_event_once_and_dedupes(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        lc, cfg = make_look(clk, rob, [False])
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 10.0})
        lc.run_once()
        self.assertEqual(len(rob.gait_posts()), 1)
        self.assertEqual(json.loads(rob.gait_posts()[0][2]), {"mode": "lookup"})
        self.assertEqual(lc.owned_mode, "lookup")

        # Run many more ticks with point active: never resend same event
        for _ in range(10):
            clk.sleep(0.1)
            lc.set_state(True, True, cfg)
            lc.run_once()
        self.assertEqual(len(rob.gait_posts()), 1)
        self.assertEqual(lc.exec_count, 1)

    def test_latest_only_pending_replaces_stale_queued(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        lc, cfg = make_look(clk, rob, [False])
        # Two events arrive before worker runs -> only newest mode executes
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 1.0})
        lc.offer_event({"kind": "look", "label": "LOOK LEFT", "mode": "lookleft", "time": 1.1})
        lc.run_once()
        posts = rob.gait_posts()
        self.assertEqual(len(posts), 1)
        self.assertEqual(json.loads(posts[0][2])["mode"], "lookleft")

    def test_waits_during_follow_driving_then_executes_within_ttl_and_drops_stale(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        follow = [True]
        lc, cfg = make_look(clk, rob, follow)

        lc.offer_event({"kind": "look", "label": "LOOK RIGHT", "mode": "lookright", "time": 5.0})
        lc.run_once()
        self.assertEqual(rob.gait_posts(), [], "must not look while follow driving")

        # Follow stops after 0.2s -> pending still fresh (<0.6s TTL) -> executes
        follow[0] = False
        clk.sleep(0.2)
        lc.set_state(True, True, cfg)
        lc.run_once()
        self.assertEqual(len(rob.gait_posts()), 1)
        self.assertEqual(json.loads(rob.gait_posts()[0][2])["mode"], "lookright")

        # Another event while follow blocks and never clears within TTL -> dropped without firing
        follow[0] = True
        lc.offer_event({"kind": "look", "label": "LOOK DOWN", "mode": "lookdown", "time": 9.0})
        for _ in range(10):
            clk.sleep(0.1)
            lc.run_once()
        follow[0] = False
        clk.sleep(0.2)
        lc.run_once()
        modes = [json.loads(p[2])["mode"] for p in rob.gait_posts()]
        self.assertNotIn("lookdown", modes)

    def test_auto_reset_on_release_and_never_cancels_external_mode(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        lc, cfg = make_look(clk, rob, [False])
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 2.0})
        lc.run_once()
        self.assertEqual(rob.gait_mode, "lookup")

        # Still pointing -> hold
        clk.sleep(1.0)
        lc.set_state(True, True, cfg)
        lc.run_once()
        self.assertEqual(rob.gait_mode, "lookup")

        # Finger released (point_active=False): before reset_s nothing, after reset_s sends mode none
        lc.set_state(False, True, cfg)
        n0 = len(rob.gait_posts())
        lc.run_once()
        self.assertEqual(len(rob.gait_posts()), n0)
        clk.sleep(0.7)
        lc.run_once()
        self.assertEqual(json.loads(rob.gait_posts()[-1][2]), {"mode": "none"})
        self.assertEqual(rob.gait_mode, "none")

        # New look -> if mode externally changes to a trick, auto-reset must NOT touch it
        lc.offer_event({"kind": "look", "label": "LOOK LEFT", "mode": "lookleft", "time": 20.0})
        lc.set_state(True, True, cfg)
        lc.run_once()
        self.assertEqual(rob.gait_mode, "lookleft")
        rob.gait_mode = "bow"  # external action took over directly
        lc.set_state(False, True, cfg)
        clk.sleep(1.0)
        n_before = len(rob.gait_posts())
        lc.run_once()
        self.assertEqual(len(rob.gait_posts()), n_before, "must not send gait none over external mode")
        self.assertEqual(rob.gait_mode, "bow")

    def test_external_web_move_drops_pending_and_blocks_auto_reset(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        lc, cfg = make_look(clk, rob, [False])
        # Point active but pending event queued, human touches web before worker executes
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 3.0})
        lc.external_stop("web gait")
        lc.run_once()
        self.assertEqual(rob.gait_posts(), [], "pending look dropped on external human move")

        # Also after a look was active, external human trick is never neutralized
        clk.sleep(1.6)
        lc.offer_event({"kind": "look", "label": "LOOK RIGHT", "mode": "lookright", "time": 4.0})
        lc.set_state(True, True, cfg)
        lc.run_once()
        self.assertEqual(rob.gait_mode, "lookright")
        lc.external_stop("web move")
        rob.gait_mode = "trot"
        lc.set_state(False, True, cfg)
        clk.sleep(2.0)
        n = len(rob.gait_posts())
        lc.run_once()
        self.assertEqual(len(rob.gait_posts()), n)
        self.assertEqual(rob.gait_mode, "trot")

    def test_resting_wake_before_look(self):
        clk = FakeClock()
        rob = FakeLookRobot(clk, power_state="resting (servos off)")
        lc, cfg = make_look(clk, rob, [False])
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 7.0})
        lc.run_once()
        self.assertEqual(rob.power_state, "holding")
        self.assertEqual(rob.gait_mode, "lookup")
        # Power wake called exactly once
        wake_posts = [c for c in rob.calls if c[1] == "/v1/robot/power" and c[0] == "POST"]
        self.assertEqual(len(wake_posts), 1)

    def test_busy_trick_not_interrupted_by_look(self):
        clk, rob = FakeClock(), FakeLookRobot(FakeClock())
        rob.clock = clk
        rob.gait_mode = "backflip2"
        lc, cfg = make_look(clk, rob, [False])
        lc.offer_event({"kind": "look", "label": "LOOK UP", "mode": "lookup", "time": 8.0})
        for _ in range(5):
            clk.sleep(0.05)
            lc.run_once()
        self.assertEqual(rob.gait_posts(), [])
        self.assertEqual(rob.gait_mode, "backflip2")


if __name__ == "__main__":
    unittest.main()

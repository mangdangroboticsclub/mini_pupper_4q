import json
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gesture  # noqa: E402


class FakeClock:
    def __init__(self, start=100.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += float(s)


class FakeRobot:
    """Simulates the sketch's power/gait/joy endpoints behind link.http."""

    def __init__(self, clock, power_state="holding", wake_after_polls=0):
        self.clock = clock
        self.power_state = power_state
        self.wake_after_polls = wake_after_polls
        self.wake_polls = 0
        self.wake_pending = False
        self.gait_mode = "none"
        self.calls = []
        self.rl_running = False

    def http(self, method, uri, body_str=""):
        assert ": " not in body_str, "non-compact JSON sent to sketch: %r" % body_str
        body = json.loads(body_str) if body_str else {}
        self.calls.append((method, uri, body_str, self.clock.t))

        if method == "GET" and uri == "/v1/robot/power":
            return 200, {"ok": True, "state": self.power_state, "holding": False}
        if method == "POST" and uri == "/v1/robot/power":
            if body.get("action") == "wake":
                if self.wake_after_polls > 0:
                    self.wake_pending = True
                else:
                    self.power_state = "holding"
            elif body.get("action") == "rest":
                self.power_state = "resting (servos off)"
            return 200, {"ok": True, "state": self.power_state}
        if method == "GET" and uri == "/v1/robot/status":
            return 200, {"mode": self.gait_mode}
        if method == "POST" and uri == "/v1/robot/gait":
            mode = body.get("mode", "")
            self.gait_mode = "none" if mode == "none" else mode
            return 200, {"ok": True, "mode": self.gait_mode}
        if method == "POST" and uri == "/v1/robot/joy":
            f, s = float(body.get("f", 0)), float(body.get("s", 0))
            if (abs(f) > 0.08 or abs(s) > 0.08) and self.gait_mode in ("none", "init"):
                self.gait_mode = "stanford"
            return 200, {"ok": True}
        raise AssertionError("unexpected call %s %s" % (method, uri))

    def tick_time(self, dt):
        self.clock.sleep(dt)
        if self.wake_pending:
            self.wake_polls += 1
            if self.wake_polls >= self.wake_after_polls:
                self.wake_pending = False
                self.power_state = "holding"

    def posts(self, uri=None):
        return [c for c in self.calls if c[0] == "POST" and (uri is None or c[1] == uri)]


def make_actuator(clock, robot, stop_face_calls=None):
    cfg = gesture._clean_cfg({"follow_execute": True})

    def rl():
        return robot.rl_running

    def sleep_fn(s):
        robot.tick_time(s)

    act = gesture.FollowActuator(robot.http, rl, (lambda: stop_face_calls.append(1)) if stop_face_calls is not None else None,
                                 clock=clock, sleep_fn=sleep_fn)
    act.set_cfg(cfg)
    return act, cfg


class FollowActuatorTests(unittest.TestCase):
    def test_disabled_follow_sends_no_motion(self):
        clk, rob = FakeClock(), FakeRobot(FakeClock(), power_state="holding")
        clk2 = FakeClock()
        rob.clock = clk2
        act, cfg = make_actuator(clk2, rob)
        cfg_off = dict(cfg, follow_execute=False)
        for _ in range(5):
            act.set_intent(True, 0.2, 0.3, False, True, cfg_off, "ready")
            act.run_once()
            clk2.sleep(0.1)
        self.assertEqual(rob.posts(), [], "no robot POSTs allowed when follow_execute=False")
        self.assertFalse(act.driving)

    def test_resting_wake_then_stream_then_clean_idempotent_stop(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="resting (servos off)", wake_after_polls=2)
        faces = []
        act, cfg = make_actuator(clk, rob, faces)

        # Wake blocks inside run_once while robot.tick_time advances via sleep_fn during power polling
        act.set_intent(True, 0.2, -0.25, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving, "should start driving after waking")
        self.assertEqual(rob.power_state, "holding")
        self.assertEqual(len(faces), 1, "face tracker stopped once on follow start")

        joy_posts = rob.posts("/v1/robot/joy")
        self.assertGreaterEqual(len(joy_posts), 1)
        last_joy = json.loads(joy_posts[-1][2])
        self.assertAlmostEqual(last_joy["f"], 0.2, places=3)
        self.assertAlmostEqual(last_joy["s"], -0.25, places=3)
        self.assertEqual(last_joy["t"], 0.0)

        # 5 ticks over 0.5 s -> ~5 more joy refreshes at 10 Hz
        n0 = len(rob.posts("/v1/robot/joy"))
        for _ in range(5):
            clk.sleep(0.1)
            act.set_intent(True, 0.2, -0.25, False, True, cfg, "ready")
            act.run_once()
        self.assertGreaterEqual(len(rob.posts("/v1/robot/joy")) - n0, 4)

        # Hand lost (want=False): stop sends final zero joy + gait none ONCE, then goes quiet
        n_before_stop = len(rob.posts())
        act.set_intent(False, 0, 0, True, True, cfg, "pose lost")
        act.run_once()
        self.assertFalse(act.driving)
        stop_posts = rob.posts()[n_before_stop:]
        self.assertEqual(len(stop_posts), 2, "exactly joy(0) + gait(none) on stop, got %s" % stop_posts)
        self.assertEqual(stop_posts[0][1], "/v1/robot/joy")
        self.assertEqual(json.loads(stop_posts[0][2]), {"f": 0.0, "s": 0.0, "t": 0.0})
        self.assertEqual(stop_posts[1][1], "/v1/robot/gait")
        self.assertEqual(json.loads(stop_posts[1][2]), {"mode": "none"})
        self.assertEqual(rob.gait_mode, "none")

        n_after = len(rob.posts())
        for _ in range(10):
            clk.sleep(0.1)
            act.run_once()
        self.assertEqual(len(rob.posts()), n_after, "idle stopped actuator must not spam Bridge")

    def test_stale_intent_stops_walk(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="holding")
        act, cfg = make_actuator(clk, rob)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving)
        clk.sleep(0.7)  # vision stopped updating intent (>0.45 s)
        act.run_once()
        self.assertFalse(act.driving)
        self.assertEqual(rob.gait_mode, "none")

    def test_external_move_inhibits_until_pose_released(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="holding")
        act, cfg = make_actuator(clk, rob)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving)

        act.external_stop("web joy")
        act.run_once()
        self.assertFalse(act.driving)
        self.assertTrue(act.inhibited)

        # Hand still held in follow pose -> never restarts
        for _ in range(10):
            clk.sleep(0.1)
            act.set_intent(True, 0.25, 0.1, False, True, cfg, "ready")
            act.run_once()
        self.assertFalse(act.driving)

        # Put hand down (pose_clear=True) -> clears inhibition; re-show hand -> drives again
        act.set_intent(False, 0, 0, True, True, cfg, "hand down")
        act.run_once()
        self.assertFalse(act.inhibited)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving)

    def test_rl_start_and_unexpected_gait_mode_stop_follow(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="holding")
        act, cfg = make_actuator(clk, rob)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving)

        # RL policy starts -> follow stops immediately and does not send joy during RL
        rob.rl_running = True
        n_joy_before = len(rob.posts("/v1/robot/joy"))
        clk.sleep(0.05)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertFalse(act.driving)
        joy_after = rob.posts("/v1/robot/joy")[n_joy_before:]
        for jp in joy_after:
            self.assertEqual(json.loads(jp[2]), {"f": 0.0, "s": 0.0, "t": 0.0}, "only zero stop-joy allowed under RL")

    def test_busy_trick_mode_blocks_start_and_external_mode_stops_running_follow(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="holding", )
        rob.gait_mode = "backflip2"
        act, cfg = make_actuator(clk, rob)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertFalse(act.driving)
        self.assertEqual(rob.posts("/v1/robot/joy"), [], "never interrupt a trick with joystick input")

        # Now trick ends -> follow starts; later another external mode appears -> stops
        rob.gait_mode = "none"
        clk.sleep(1.1)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertTrue(act.driving)
        rob.gait_mode = "bow"
        clk.sleep(1.1)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertFalse(act.driving)
        self.assertTrue(act.inhibited)

    def test_wake_timeout_inhibits_without_looping_wake(self):
        clk = FakeClock()
        rob = FakeRobot(clk, power_state="resting (servos off)", wake_after_polls=999)
        act, cfg = make_actuator(clk, rob)
        act.set_intent(True, 0.2, 0.0, False, True, cfg, "ready")
        act.run_once()
        self.assertFalse(act.driving)
        self.assertTrue(act.inhibited)
        wake_calls = [c for c in rob.posts("/v1/robot/power") if "wake" in c[2]]
        self.assertEqual(len(wake_calls), 1, "must not repeatedly wake-storm on failure")


class FollowCommandTests(unittest.TestCase):
    def test_deadband_gains_and_clamps(self):
        cfg = gesture._clean_cfg({})
        span = cfg["target_span_px"]
        cmd = gesture.follow_command((320.0, 240.0), span, 640, 480, cfg)
        self.assertEqual((cmd["f"], cmd["s"]), (0.0, 0.0))

        # Hand on image right -> robot strafes right (s < 0); image left -> s > 0
        right = gesture.follow_command((500.0, 240.0), span, 640, 480, cfg)
        left = gesture.follow_command((140.0, 240.0), span, 640, 480, cfg)
        self.assertLess(right["s"], -0.1)
        self.assertGreater(left["s"], 0.1)
        self.assertLessEqual(abs(right["s"]), cfg["follow_s_max"] + 1e-6)

        # Extreme far hand clamps forward within f_fwd cap and never below floor when outside deadband
        far = gesture.follow_command((320.0, 240.0), span * 0.3, 640, 480, cfg)
        self.assertLessEqual(far["f"], cfg["follow_f_fwd"] + 1e-6)
        self.assertGreater(far["f"], 0.08)


if __name__ == "__main__":
    unittest.main()

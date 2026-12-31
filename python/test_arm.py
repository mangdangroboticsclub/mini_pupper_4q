import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gesture  # noqa: E402


def feed_arm(fsm, kind, n, t_start, cfg, roll=0.0, dt=0.1):
    t = t_start
    out = None
    for _ in range(n):
        t += dt
        out = fsm.update(kind, roll, t, cfg)
    return out, t


def armed_active(cfg, roll=5.0):
    fsm = gesture.FollowArmFSM()
    out, t = feed_arm(fsm, "fist", 5, 0.0, cfg, dt=0.1)
    out, t = feed_arm(fsm, "open_palm", 36, t, cfg, roll=roll, dt=0.1)
    return fsm, out, t


class FollowArmTests(unittest.TestCase):
    def setUp(self):
        self.cfg = gesture._clean_cfg({})
        self.assertTrue(self.cfg["follow_arm_enabled"])
        self.assertEqual(self.cfg["follow_arm_countdown_s"], 3.0)

    def test_open_palm_alone_never_arms_or_counts_down(self):
        fsm = gesture.FollowArmFSM()
        for k in range(80):
            out = fsm.update("open_palm", 0.0, k * 0.1, self.cfg)
            self.assertEqual(out["state"], "DISARMED")
            self.assertFalse(out["want_drive"])
        for k in range(20):
            out = fsm.update("follow", 0.0, 10.0 + k * 0.1, self.cfg)
            self.assertEqual(out["state"], "DISARMED")

    def test_brief_fist_flick_does_not_arm(self):
        fsm = gesture.FollowArmFSM()
        feed_arm(fsm, "fist", 2, 0.0, self.cfg, dt=0.05)  # ~0.05s < 0.3s hold
        out, _ = feed_arm(fsm, "open_palm", 5, 0.2, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "DISARMED")
        self.assertFalse(out["want_drive"])

    def test_full_fist_palm_3s_sequence_and_no_motion_during_countdown(self):
        fsm = gesture.FollowArmFSM()
        out, t = feed_arm(fsm, "fist", 5, 0.0, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "WAIT_PALM")

        out, t = feed_arm(fsm, "open_palm", 1, t, self.cfg, roll=5.0)
        self.assertEqual(out["state"], "COUNTDOWN")
        self.assertFalse(out["want_drive"])

        out, t = feed_arm(fsm, "open_palm", 20, t, self.cfg, roll=5.0, dt=0.1)
        self.assertEqual(out["state"], "COUNTDOWN")
        self.assertFalse(out["want_drive"])
        self.assertGreater(out["remaining"], 0.8)

        out, t = feed_arm(fsm, "open_palm", 15, t, self.cfg, roll=5.0, dt=0.1)
        self.assertEqual(out["state"], "ACTIVE")
        self.assertTrue(out["armed"])
        self.assertTrue(out["want_drive"])
        self.assertAlmostEqual(out["roll0"], 5.0, delta=1.5)

    def test_window_expiry_and_countdown_abort_require_fist_again(self):
        fsm = gesture.FollowArmFSM()
        out, t = feed_arm(fsm, "fist", 5, 0.0, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "WAIT_PALM")
        out, t = feed_arm(fsm, "other", 75, t, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "DISARMED")

        out, t = feed_arm(fsm, "fist", 5, t + 0.5, self.cfg, dt=0.1)
        out, t = feed_arm(fsm, "open_palm", 10, t, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "COUNTDOWN")
        out, t = feed_arm(fsm, "other", 8, t, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "DISARMED")
        out, _ = feed_arm(fsm, "open_palm", 5, t, self.cfg)
        self.assertEqual(out["state"], "DISARMED")

    def test_fist_during_countdown_cancels_immediately(self):
        fsm = gesture.FollowArmFSM()
        out, t = feed_arm(fsm, "fist", 5, 0.0, self.cfg)
        out, t = feed_arm(fsm, "open_palm", 10, t, self.cfg)
        self.assertEqual(out["state"], "COUNTDOWN")
        out = fsm.update("fist", 0.0, t + 0.1, self.cfg)
        self.assertEqual(out["state"], "DISARMED")
        self.assertFalse(out["want_drive"])

    def test_active_immediate_stop_on_fist_and_fist_lock_prevents_rearm_loop(self):
        fsm, out, t = armed_active(self.cfg)
        self.assertEqual(out["state"], "ACTIVE")

        out = fsm.update("fist", 0.0, t + 0.1, self.cfg)  # first fist frame
        self.assertFalse(out["want_drive"])
        out, t = feed_arm(fsm, "fist", 15, t + 0.1, self.cfg)
        self.assertEqual(out["state"], "DISARMED")
        self.assertTrue(out["fist_lock"])
        self.assertFalse(out["want_drive"])

        out, t = feed_arm(fsm, "other", 3, t, self.cfg)
        self.assertFalse(out["fist_lock"])
        out, t = feed_arm(fsm, "fist", 5, t, self.cfg)
        self.assertEqual(out["state"], "WAIT_PALM")

    def test_active_brief_hiccup_pauses_then_recovers_then_long_loss_disarms(self):
        fsm, out, t = armed_active(self.cfg)
        out, t = feed_arm(fsm, None, 4, t, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "ACTIVE")
        self.assertFalse(out["want_drive"])

        out, t = feed_arm(fsm, "open_palm", 3, t, self.cfg)
        self.assertTrue(out["want_drive"])

        out, t = feed_arm(fsm, None, 12, t, self.cfg, dt=0.1)
        self.assertEqual(out["state"], "DISARMED")
        self.assertFalse(out["want_drive"])


if __name__ == "__main__":
    unittest.main()

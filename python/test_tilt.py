import math
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gesture  # noqa: E402


def hand_xyz(roll_deg=0.0, pitch_deg=0.0):
    """Minimal 21x3 xyz with wrist at origin and knuckles at rotated/tilted position (~90 units)."""
    r = math.radians(roll_deg)
    p = math.radians(pitch_deg)
    # Start knuckle centroid at (0, -90, 0); rotate around Z by roll then around X by pitch
    v = np.array([0.0, -90.0, 0.0])
    # roll clockwise in image: (x,y) -> (x cos + y sin? use rotation matrix standard)
    cr, sr = math.cos(r), math.sin(r)
    x1 = v[0] * cr - v[1] * sr
    y1 = v[0] * sr + v[1] * cr
    v1 = np.array([x1, y1, 0.0])
    cp, sp = math.cos(p), math.sin(p)
    y2 = v1[1] * cp - v1[2] * sp
    z2 = v1[1] * sp + v1[2] * cp
    kn = np.array([x1, y2, z2])
    # Set knuckles offsets symmetric around kn so mean of (5,9,13,17) is exactly kn
    offs = {5: (-15.0, 0.0, 0.0), 9: (-5.0, -3.0, 0.0), 13: (5.0, -2.0, 0.0), 17: (15.0, 5.0, 0.0)}
    # Force mean of offsets to zero
    mean_off = np.mean(list(offs.values()), axis=0)
    xyz = np.zeros((21, 3), np.float64)
    for idx, off in offs.items():
        xyz[idx] = kn + (np.array(off) - mean_off)
    return xyz, kn


class TiltGeometryTests(unittest.TestCase):
    def test_compute_tilt_roll_and_pitch_signs(self):
        xyz, _ = hand_xyz(0.0, 0.0)
        r0, p0, l2, ok = gesture.compute_tilt(xyz)
        self.assertTrue(ok)
        self.assertAlmostEqual(r0, 0.0, places=4)
        self.assertAlmostEqual(p0, 0.0, places=4)

        # Roll left: knuckles move toward image left (x negative relative wrist)
        xyz_l, kn_l = hand_xyz(-20.0, 0.0)
        self.assertLess(kn_l[0], 0.0)
        rl, _, _, _ = gesture.compute_tilt(xyz_l)
        self.assertAlmostEqual(rl, -20.0, places=3)

        # Knuckles toward camera (negative z) -> negative pitch angle
        xyz_c, kn_c = hand_xyz(0.0, 0.0)
        xyz_c[[5, 9, 13, 17], 2] -= 45.0
        _, pc, _, _ = gesture.compute_tilt(xyz_c)
        self.assertLess(pc, -20.0)

    def test_too_foreshortened_hand_invalid(self):
        xyz, _ = hand_xyz(0.0, 0.0)
        # Collapse projected xy length below 22 px by pulling knuckles toward wrist in x,y
        xyz[[5, 9, 13, 17], 0] = xyz[0][0] + 2.0
        xyz[[5, 9, 13, 17], 1] = xyz[0][1] - 3.0
        _, _, l2, ok = gesture.compute_tilt(xyz)
        self.assertFalse(ok)
        self.assertLess(l2, 22.0)


class TiltCommandTests(unittest.TestCase):
    def setUp(self):
        self.cfg = gesture._clean_cfg({"roll_dead_deg": 7.0})

    def test_neutral_and_deadzones(self):
        c = gesture.tilt_drive_command(10.0, -5.0, 10.0, -5.0, self.cfg)
        self.assertEqual((c["f"], c["s"], c["t"]), (0.0, 0.0, 0.0))
        # Within deadzones (5 deg roll < 7, 6 deg pitch < 10)
        c = gesture.tilt_drive_command(15.0, 1.0, 10.0, -5.0, self.cfg)
        self.assertEqual((c["f"], c["s"], c["t"]), (0.0, 0.0, 0.0))

    def test_roll_steers_turn_direction_and_cap(self):
        # Roll hand left of neutral (roll smaller by 20 deg) -> turn left (t > 0)
        cl = gesture.tilt_drive_command(-10.0, 0.0, 10.0, 0.0, self.cfg)
        self.assertGreater(cl["t"], 0.1)
        self.assertEqual(cl["s"], 0.0)
        # Roll hand right of neutral -> turn right (t < 0)
        cr = gesture.tilt_drive_command(30.0, 0.0, 10.0, 0.0, self.cfg)
        self.assertLess(cr["t"], -0.1)
        # Huge roll capped at tilt_t_max
        cbig = gesture.tilt_drive_command(-80.0, 0.0, 10.0, 0.0, self.cfg)
        self.assertAlmostEqual(cbig["t"], self.cfg["tilt_t_max"], places=3)

    def test_pitch_drives_forward_back_and_invert_flags(self):
        # Fingertips tilted toward camera (pitch decreases relative neutral) -> forward f > 0
        f_fwd = gesture.tilt_drive_command(0.0, -30.0, 0.0, 0.0, self.cfg)
        self.assertGreater(f_fwd["f"], 0.1)
        # Fingertips away (pitch increases) -> backward f < 0
        f_back = gesture.tilt_drive_command(0.0, 28.0, 0.0, 0.0, self.cfg)
        self.assertLess(f_back["f"], -0.1)

        cfg_inv = gesture._clean_cfg({"invert_turn": True, "invert_pitch": True, "roll_dead_deg": 7.0})
        ci = gesture.tilt_drive_command(0.0, -30.0, 0.0, 0.0, cfg_inv)
        self.assertLess(ci["f"], 0.0)
        ct = gesture.tilt_drive_command(-20.0, 0.0, 0.0, 0.0, cfg_inv)
        self.assertLess(ct["t"], 0.0)


class NeutralTrackerTests(unittest.TestCase):
    def test_captures_once_only_after_still_window_and_recalibrates_on_release(self):
        tr = gesture.TiltNeutralTracker()
        w = 0.4
        # Move hand during window (roll changing by 30 deg/s) -> never captures
        t = 0.0
        for i in range(10):
            t += 0.05
            ready, _, _, prog = tr.update(i * 3.0, 0.0, t, True, w)
            self.assertFalse(ready)
        # Now hold still at roll ~ -10, pitch ~ 4 for 0.45 s
        for i in range(10):
            t += 0.05
            ready, r0, p0, prog = tr.update(-10.0 + (0.1 if i % 2 else -0.1), 4.0, t, True, w)
            if i < 8:
                self.assertFalse(ready)
        self.assertTrue(ready)
        self.assertAlmostEqual(r0, -10.0, delta=0.5)
        self.assertAlmostEqual(p0, 4.0, delta=0.5)

        # Once ready, tilting hand away does NOT recapture or drop ready
        for i in range(10):
            t += 0.05
            ready2, r0b, p0b, _ = tr.update(-10.0 - i * 4.0, 4.0 + i * 3.0, t, True, w)
            self.assertTrue(ready2)
            self.assertAlmostEqual(r0b, r0, places=6)

        # Releasing pose (valid=False) resets so next presentation recaptures fresh neutral
        # Brief hiccup (<0.45 s) retains neutral reference but does not recapture
        ready_h, r0h, _, _ = tr.update(0.0, 0.0, t + 0.15, False, w)
        self.assertTrue(ready_h)
        self.assertAlmostEqual(r0h, r0, places=6)

        # Longer release (>0.45 s) resets so next presentation recaptures fresh neutral
        ready3, r0c, _, _ = tr.update(0.0, 0.0, t + 0.6, False, w)
        self.assertFalse(ready3)
        self.assertIsNone(r0c)

        t2 = t + 0.6
        for i in range(12):
            t2 += 0.05
            ready4, r0d, p0d, _ = tr.update(25.0, -8.0, t2, True, w)
        self.assertTrue(ready4)
        self.assertAlmostEqual(r0d, 25.0, delta=0.5)
        self.assertAlmostEqual(p0d, -8.0, delta=0.5)




class SteerSizeTests(unittest.TestCase):
    def test_roll_steers_size_drives_pitch_ignored(self):
        cfg = gesture._clean_cfg({"target_span_px": 80.0, "follow_span_db": 0.10, "roll_dead_deg": 7.0})
        c0 = gesture.steer_size_command(10.0, 10.0, 80.0, cfg)
        self.assertEqual((c0["f"], c0["s"], c0["t"]), (0.0, 0.0, 0.0))

        cl = gesture.steer_size_command(-2.0, 10.0, 80.0, cfg)
        self.assertGreater(cl["t"], 0.1)
        self.assertEqual(cl["f"], 0.0)

        cf = gesture.steer_size_command(10.0, 10.0, 80.0 * 0.6, cfg)
        cb = gesture.steer_size_command(10.0, 10.0, 80.0 * 1.4, cfg)
        self.assertGreater(cf["f"], 0.1)
        self.assertLess(cb["f"], -0.1)
        self.assertEqual((cf["s"], cb["s"]), (0.0, 0.0))

    def test_hybrid_invert_turn(self):
        cfg = gesture._clean_cfg({"invert_turn": True, "target_span_px": 80.0, "roll_dead_deg": 7.0})
        c = gesture.steer_size_command(-20.0, 0.0, 80.0, cfg)
        self.assertLess(c["t"], -0.1)



class UniversalControllerTests(unittest.TestCase):
    def test_combines_strafe_steer_and_size_without_toggle(self):
        cfg = gesture._clean_cfg({"target_span_px": 80.0, "roll_dead_deg": 20.0, "follow_span_db": 0.10})
        self.assertEqual(cfg["follow_mode"], "universal")
        # Mode toggle requests are ignored (universal forced)
        cfg2 = gesture._clean_cfg({"follow_mode": "position"})
        self.assertEqual(cfg2["follow_mode"], "universal")

        # 1) Hand moved right in image, roll unchanged (within deadzone): strafes right (s<0) with NO turn (t=0)
        c_strafe = gesture.universal_command((490.0, 240.0), 12.0, 10.0, 80.0, 640, 480, cfg)
        self.assertLess(c_strafe["s"], -0.1)
        self.assertEqual(c_strafe["t"], 0.0)
        self.assertEqual(c_strafe["f"], 0.0)

        # 2) Hand rolls left past 20 deg deadzone, position centered: turns left (t>0) with NO strafe (s=0)
        c_steer = gesture.universal_command((320.0, 240.0), -20.0, 10.0, 80.0, 640, 480, cfg)
        self.assertGreater(c_steer["t"], 0.05)
        self.assertEqual(c_steer["s"], 0.0)

        # 3) Both at once: hand moved left in image + wrist rolled right + smaller span
        c_all = gesture.universal_command((160.0, 240.0), 45.0, 10.0, 60.0, 640, 480, cfg)
        self.assertGreater(c_all["s"], 0.1)   # hand image left -> strafe left (s>0)
        self.assertLess(c_all["t"], -0.05)    # roll right (+35 deg dRoll) -> turn right (t<0)
        self.assertGreater(c_all["f"], 0.1)   # smaller span -> forward (f>0)

    def test_invert_flags_independent(self):
        cfg = gesture._clean_cfg({"target_span_px": 80.0, "roll_dead_deg": 20.0, "invert_turn": True, "invert_strafe": True})
        c = gesture.universal_command((490.0, 240.0), -30.0, 0.0, 80.0, 640, 480, cfg)
        self.assertGreater(c["s"], 0.0)  # inverted strafe
        self.assertLess(c["t"], 0.0)     # inverted turn (roll left normally +t, inverted -t)



class RelativeTurnScaleTests(unittest.TestCase):
    def test_turn_ramps_relative_to_deadzone_width(self):
        self.assertEqual(gesture.roll_turn_t(18.0, 20.0, 0.4), 0.0)
        self.assertAlmostEqual(gesture.roll_turn_t(30.0, 20.0, 0.4), -0.2, places=5)
        self.assertAlmostEqual(gesture.roll_turn_t(40.0, 20.0, 0.4), -0.4, places=5)
        self.assertAlmostEqual(gesture.roll_turn_t(55.0, 20.0, 0.4), -0.4, places=5)
        self.assertAlmostEqual(gesture.roll_turn_t(-30.0, 20.0, 0.4), 0.2, places=5)

    def test_deadzone_change_rescales_turn_and_roll_full_ignored(self):
        cfg1 = gesture._clean_cfg({"roll_dead_deg": 20.0, "tilt_t_max": 0.4, "roll_full_deg": 99.0})
        cfg2 = gesture._clean_cfg({"roll_dead_deg": 30.0, "tilt_t_max": 0.4, "roll_full_deg": 25.0})
        # Same 1.5x-dead ratio (30 for dead20, 45 for dead30) yields equal half-ramp turn speed
        t1 = gesture.universal_command((320.0, 240.0), 10.0 + 30.0, 10.0, 80.0, 640, 480, cfg1)["t"]
        t2 = gesture.universal_command((320.0, 240.0), 10.0 + 45.0, 10.0, 80.0, 640, 480, cfg2)["t"]
        self.assertAlmostEqual(t1, t2, places=5)
        self.assertAlmostEqual(t1, -0.2, places=5)

    def test_zero_deadzone_safe_and_caller_invert_once(self):
        self.assertEqual(gesture.roll_turn_t(0.0, 0.0, 0.4), 0.0)
        self.assertTrue(math.isfinite(gesture.roll_turn_t(0.2, 0.0, 0.4)))
        ci = gesture._clean_cfg({"roll_dead_deg": 20.0, "tilt_t_max": 0.4, "invert_turn": True})
        t_base = gesture.universal_command((320.0, 240.0), -30.0, 0.0, 80.0, 640, 480,
                                           gesture._clean_cfg({"roll_dead_deg": 20.0, "tilt_t_max": 0.4}))["t"]
        t_inv = gesture.universal_command((320.0, 240.0), -30.0, 0.0, 80.0, 640, 480, ci)["t"]
        self.assertAlmostEqual(t_inv, -t_base, places=5)

if __name__ == "__main__":
    unittest.main()

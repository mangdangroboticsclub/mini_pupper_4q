import math
import os
import sys
import tempfile
import unittest
import zipfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gesture  # noqa: E402

CAM_DIR = np.array([0.03, -0.06, -0.997], np.float64)
CAM_DIR = CAM_DIR / np.linalg.norm(CAM_DIR)


def _b3(base):
    b = np.asarray(base, np.float64).reshape(-1)
    out = np.zeros(3, np.float64)
    out[:len(b)] = b
    return out


def straight_seg(base, d, lengths=(40.0, 25.0, 20.0)):
    u = np.asarray(d, np.float64) / np.linalg.norm(d)
    p0 = _b3(base)
    p1 = p0 + u * lengths[0]
    p2 = p1 + u * lengths[1]
    p3 = p2 + u * lengths[2]
    return p0, p1, p2, p3


def folded_seg(base, s=1.0):
    p0 = _b3(base)
    return (p0, p0 + np.array([0.0, -22.0, -40.0]) * s,
            p0 + np.array([2.0, 2.0, -30.0]) * s, p0 + np.array([3.0, 20.0, -18.0]) * s)


def straight_thumb(u_dir, scale=1.0):
    # CMC -> MCP -> IP -> TIP all collinear along u_dir
    u = np.asarray(u_dir, np.float64) / np.linalg.norm(u_dir)
    cmc = np.array([-18.0, -28.0, 0.0]) * scale
    mcp = cmc + u * (20.0 * scale)
    ip = mcp + u * (24.0 * scale)
    tip = ip + u * (23.0 * scale)
    return cmc, mcp, ip, tip


def folded_thumb(scale=1.0):
    cmc = np.array([-18.0, -28.0, 0.0]) * scale
    mcp = np.array([-28.0, -44.0, -6.0]) * scale
    ip = np.array([-32.0, -64.0, -22.0]) * scale
    tip = np.array([-14.0, -60.0, -30.0]) * scale
    return cmc, mcp, ip, tip


def synth_hand(kind, vec=None, thumb_dir=None, center=(320.0, 240.0), scale=1.0):
    """Kinds: point_cam, point_dir, gun_cam, gun_side, gun_parallel_thumb_cam, follow_palm, follow_3, fist."""
    pts = np.zeros((21, 3), np.float64)
    pts[0] = (0.0, 0.0, 0.0)

    bases = {"index": (-28.0, -85.0, 0.0), "middle": (-9.0, -90.0, 0.0), "ring": (10.0, -88.0, 0.0), "pinky": (28.0, -78.0, 0.0)}
    idx0 = {"index": 5, "middle": 9, "ring": 13, "pinky": 17}

    if kind in ("point_cam", "point_dir"):
        idx_d = CAM_DIR if kind == "point_cam" else np.asarray(vec, np.float64)
        f_dirs = {"index": idx_d, "middle": None, "ring": None, "pinky": None}
        t_pts = folded_thumb(scale) if thumb_dir is None else straight_thumb(thumb_dir, scale)
    elif kind == "gun_cam":
        u_th = np.asarray(thumb_dir, np.float64) if thumb_dir is not None else np.array([-0.88, -0.4, -0.12])
        f_dirs = {"index": CAM_DIR, "middle": None, "ring": None, "pinky": None}
        t_pts = straight_thumb(u_th, scale)
    elif kind == "gun_side":
        u_th = np.asarray(thumb_dir, np.float64) if thumb_dir is not None else np.array([0.05, -0.95, -0.1])
        f_dirs = {"index": np.asarray(vec, np.float64), "middle": None, "ring": None, "pinky": None}
        t_pts = straight_thumb(u_th, scale)
    elif kind == "gun_parallel_thumb_cam":
        # Thumb extended forward roughly parallel to index (angle ~25 deg < gun_angle_min 50)
        u_th = np.array([-0.42, -0.15, -0.89]) if thumb_dir is None else np.asarray(thumb_dir, np.float64)
        f_dirs = {"index": CAM_DIR, "middle": None, "ring": None, "pinky": None}
        t_pts = straight_thumb(u_th, scale)
    elif kind == "follow_palm":
        d = np.array([0.0, -0.97, -0.24])
        f_dirs = {k: d for k in bases}
        t_pts = straight_thumb((-0.85, -0.45, -0.1), scale)
    elif kind == "follow_3":
        d = np.array([0.0, -0.97, -0.24])
        f_dirs = {"index": d, "middle": d, "ring": d, "pinky": None}
        t_pts = straight_thumb((-0.85, -0.45, -0.1), scale)
    elif kind == "fist":
        f_dirs = {k: None for k in bases}
        t_pts = folded_thumb(scale)
    else:
        raise ValueError(kind)

    for name, fd in f_dirs.items():
        b = idx0[name]
        if fd is not None:
            lengths = (40.0, 25.0, 20.0) if name == "index" else (44.0, 27.0, 21.0) if name == "middle" else (40.0, 25.0, 20.0)
            p = straight_seg(bases[name], fd, lengths)
        else:
            p = folded_seg(bases[name], 0.85 if name == "pinky" else 1.0)
        for j in range(4):
            pts[b + j] = p[j] * scale

    pts[1], pts[2], pts[3], pts[4] = t_pts
    pts[:, 0] += center[0]
    pts[:, 1] += center[1]
    return pts


def feed(fsm, feat_or_fn, n, t_start, cfg, dt=0.12):
    t = t_start
    last = None
    events = []
    for _ in range(n):
        t += dt
        feat = feat_or_fn() if callable(feat_or_fn) else feat_or_fn
        last = fsm.update(feat, t, cfg, 640, 480, wall=1700000000.0 + t)
        if last["event"] is not None:
            events.append(last["event"])
    return last, t, events


class ShapeFeatureTests(unittest.TestCase):
    def test_gun_l_shape_vs_single_index_separation(self):
        cfg = gesture._clean_cfg({})
        gun = gesture.compute_features(synth_hand("gun_cam"), cfg=cfg)
        self.assertTrue(gun["thumb_ext"])
        self.assertTrue(gun["ext"]["index"])
        self.assertEqual(gun["family"], "gun")
        self.assertTrue(gun["gun_cam"])
        self.assertTrue(cfg["gun_angle_min"] <= gun["gun_angle"] <= cfg["gun_angle_max"], gun["gun_angle"])

        # Folded thumb -> single index
        single = gesture.compute_features(synth_hand("point_cam"), cfg=cfg)
        self.assertFalse(single["thumb_ext"])
        self.assertEqual(single["family"], "single")
        self.assertTrue(single["idx_cam"])

        # Thumb extended parallel-ish to index (angle < 50 deg) -> still single index, not gun
        par = gesture.compute_features(synth_hand("gun_parallel_thumb_cam"), cfg=cfg)
        self.assertTrue(par["thumb_ext"])
        self.assertLess(par["gun_angle"], cfg["gun_angle_min"])
        self.assertEqual(par["family"], "single")

    def test_thumb_extension_rotation_scale_invariant(self):
        for scale in (0.7, 1.0, 1.5):
            f = gesture.compute_features(synth_hand("gun_cam", scale=scale), cfg=gesture._clean_cfg({}))
            self.assertTrue(f["thumb_ext"])
            self.assertTrue(f["ext"]["index"])
            f2 = gesture.compute_features(synth_hand("point_cam", scale=scale), cfg=gesture._clean_cfg({}))
            self.assertFalse(f2["thumb_ext"])

    def test_thumb_out_open_angle_range(self):
        # Thumb too wide relative to index (angle ~150 deg > 125) -> single, not gun
        wide_th = np.array([-0.65, 0.75, -0.05])  # index points up, thumb splayed down-left -> obtuse L-angle
        f = gesture.compute_features(synth_hand("gun_side", (0.0, -1.0, -0.05), thumb_dir=wide_th), cfg=gesture._clean_cfg({}))
        self.assertTrue(f["thumb_ext"])
        self.assertGreater(f["gun_angle"], 125.0)
        self.assertEqual(f["family"], "single")


class GunAndPointMotionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = gesture._clean_cfg({})

    def test_gun_at_cam_then_side_sideflip_once_and_rearm(self):
        fsm = gesture.MotionFSM()
        gun_cam = gesture.compute_features(synth_hand("gun_cam"), cfg=self.cfg)
        view, t, evs = feed(fsm, gun_cam, 3, 0.0, self.cfg)
        self.assertEqual(view["state"], "GUN_ARMED")
        self.assertEqual(evs, [])

        # Point gun barrel to image left (thumb stays up making L relative to left-pointing index)
        left = gesture.compute_features(synth_hand("gun_side", (-1.0, 0.03, -0.2)), cfg=self.cfg)
        self.assertEqual(left["family"], "gun", "side gun angle %.1f" % left["gun_angle"])
        self.assertEqual(left["gun_target"], "LEFT")

        view, t, evs = feed(fsm, left, 2, t, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["kind"], "flip")
        self.assertEqual(evs[0]["mode"], "sideflip")
        self.assertEqual(view["state"], "GUN_LATCHED")

        # Holding side does not re-fire
        _, t, evs = feed(fsm, left, 5, t, self.cfg)
        self.assertEqual(evs, [])

        # Return gun to camera re-arms; then point gun right
        view, t, evs = feed(fsm, gun_cam, 2, t, self.cfg)
        self.assertEqual(view["state"], "GUN_ARMED")

        right = gesture.compute_features(synth_hand("gun_side", (1.0, 0.03, -0.2)), cfg=self.cfg)
        self.assertEqual(right["gun_target"], "RIGHT")
        _, t, evs = feed(fsm, right, 2, t, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "sideflip_right")
        self.assertEqual(len(fsm.events), 2)

    def test_single_index_no_arming_direct_and_camera_flows(self):
        fsm = gesture.MotionFSM()
        # Starting already pointing UP fires LOOK UP without pointing at camera first
        up = gesture.compute_features(synth_hand("point_dir", (0.0, -1.0, -0.15)), cfg=self.cfg)
        view, t, evs = feed(fsm, up, 2, 0.0, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "lookup")
        self.assertEqual(view["label"], "LOOK UP")

        # Holding UP does not repeat
        _, t, evs = feed(fsm, up, 5, t, self.cfg)
        self.assertEqual(evs, [])

        # Direct change UP -> LEFT (no camera needed) fires LOOK LEFT
        left = gesture.compute_features(synth_hand("point_dir", (-1.0, 0.03, -0.15)), cfg=self.cfg)
        _, t, evs = feed(fsm, left, 2, t, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "lookleft")

        # Pointing at camera = neutral, then UP again works too
        cam = gesture.compute_features(synth_hand("point_cam"), cfg=self.cfg)
        view, t, evs = feed(fsm, cam, 2, t, self.cfg)
        self.assertEqual(view["label"], "POINT (AT CAM)")
        self.assertEqual(evs, [])
        _, t, evs = feed(fsm, up, 2, t, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "lookup")

    def test_gun_up_fires_backflip(self):
        self.assertTrue(self.cfg["gun_up_backflip"])
        fsm = gesture.MotionFSM()
        gun_cam = gesture.compute_features(synth_hand("gun_cam"), cfg=self.cfg)
        _, t, _ = feed(fsm, gun_cam, 3, 0.0, self.cfg)
        self.assertEqual(fsm.state, "GUN_ARMED")

        # Gun barrel UP (index up, thumb horizontal left -> L-angle ~90 deg)
        up_gun = gesture.compute_features(synth_hand("gun_side", (0.0, -1.0, -0.2), thumb_dir=(-0.95, 0.05, -0.1)), cfg=self.cfg)
        self.assertEqual(up_gun["family"], "gun", "gun angle %.1f" % up_gun["gun_angle"])
        self.assertEqual(up_gun["gun_target"], "UP")
        view, t, evs = feed(fsm, up_gun, 2, t, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "backflip")
        self.assertEqual(evs[0]["kind"], "flip")
        self.assertEqual(view["state"], "GUN_LATCHED")

        # No repeat while holding up
        _, t, evs = feed(fsm, up_gun, 5, t, self.cfg)
        self.assertEqual(evs, [])

    def test_index_and_gun_modes_do_not_crossfire(self):
        fsm = gesture.MotionFSM()
        cam_point = gesture.compute_features(synth_hand("point_cam"), cfg=self.cfg)
        feed(fsm, cam_point, 3, 0.0, self.cfg)
        self.assertEqual(fsm.state, "POINT_NEUTRAL")

        # Thumb pops out into L for a few frames while pointing sideways: must NOT fire sideflip from POINT_ARMED
        gun_side = gesture.compute_features(synth_hand("gun_side", (-1.0, 0.03, -0.2)), cfg=self.cfg)
        view, t, evs = feed(fsm, gun_side, 2, 1.0, self.cfg)
        self.assertEqual(evs, [])
        self.assertTrue(view["state"].startswith("POINT"), view["state"])
        # Sustained gun shape after grace exits point mode and needs fresh GUN_AT_CAM entry
        view, t, evs = feed(fsm, gun_side, 6, t, self.cfg)
        self.assertEqual(evs, [])

    def test_point_cam_to_up_still_works_alongside_gun(self):
        fsm = gesture.MotionFSM()
        cam = gesture.compute_features(synth_hand("point_cam"), cfg=self.cfg)
        up = gesture.compute_features(synth_hand("point_dir", (0.0, -1.0, -0.15)), cfg=self.cfg)
        feed(fsm, cam, 3, 0.0, self.cfg)
        _, t, evs = feed(fsm, up, 2, 0.5, self.cfg)
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["mode"], "lookup")

        # After hand released, gun cam arms gun mode cleanly
        feed(fsm, None, 1, t, self.cfg)
        self.assertEqual(fsm.state, "IDLE")
        gun_cam = gesture.compute_features(synth_hand("gun_cam"), cfg=self.cfg)
        view, t, _ = feed(fsm, gun_cam, 3, t, self.cfg)
        self.assertEqual(view["state"], "GUN_ARMED")

    def test_hand_loss_clears_gun_armed(self):
        fsm = gesture.MotionFSM()
        gun_cam = gesture.compute_features(synth_hand("gun_cam"), cfg=self.cfg)
        feed(fsm, gun_cam, 3, 0.0, self.cfg)
        self.assertEqual(fsm.state, "GUN_ARMED")
        view = fsm.update(None, 1.0, self.cfg)
        self.assertEqual(view["state"], "IDLE")


class FollowAndSelectionTests(unittest.TestCase):
    def test_follow_position_signs_and_no_overlap_with_gun(self):
        cfg = gesture._clean_cfg({"target_span_px": 90.0})
        fsm = gesture.MotionFSM()
        palm = gesture.compute_features(synth_hand("follow_palm"), cfg=cfg)
        self.assertEqual(palm["family"], "follow_palm")
        view = fsm.update(palm, 0.1, cfg, 640, 480)
        self.assertEqual(view["state"], "FOLLOW")

        left_palm = gesture.compute_features(synth_hand("follow_palm", center=(170.0, 240.0)), cfg=cfg)
        s_left = gesture.follow_command(left_palm["center_px"], left_palm["span_px"], 640, 480, cfg)
        self.assertGreater(s_left["s"], 0.08)

        smaller = gesture.follow_command((320.0, 240.0), cfg["target_span_px"] * 0.7, 640, 480, cfg)
        self.assertGreater(smaller["f"], 0.08)

    def test_right_hand_only_selection_and_models(self):
        cfg = gesture._clean_cfg({})
        left = {"palm_score": 0.95, "right_score": 0.05, "presence": 0.99, "center_px": np.array([500.0, 200.0])}
        right = {"palm_score": 0.7, "right_score": 0.97, "presence": 0.95, "center_px": np.array([200.0, 200.0])}
        self.assertIs(gesture.pick_right_hand([left, right], cfg, now=100.0), right)
        self.assertEqual(gesture.gen_palm_anchors().shape, (2016, 4))

        with tempfile.TemporaryDirectory() as td:
            bundle = os.path.join(td, "hand_landmarker.task")
            tdir = os.path.join(td, "tflite")
            with zipfile.ZipFile(bundle, "w") as z:
                z.writestr("hand_detector.tflite", b"palm-bytes")
                z.writestr("hand_landmarks_detector.tflite", b"lm-bytes")
            old_tdir, old_bundle = gesture.TFLITE_DIR, gesture.TASK_BUNDLE
            gesture.TFLITE_DIR, gesture.TASK_BUNDLE = tdir, bundle
            try:
                gesture.ensure_models()
                with open(os.path.join(tdir, "hand_detector.tflite"), "rb") as f:
                    self.assertEqual(f.read(), b"palm-bytes")
            finally:
                gesture.TFLITE_DIR, gesture.TASK_BUNDLE = old_tdir, old_bundle


if __name__ == "__main__":
    unittest.main()

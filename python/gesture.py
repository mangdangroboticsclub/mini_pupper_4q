"""gesture.py -- Stage 1 right-hand motion/pose preview on the UNO Q camera (NO robot motion).

Runs MediaPipe's palm + hand-landmark TFLite models directly through ai-edge-litert
(XNNPACK CPU), because MediaPipe's Python Tasks runtime (libmediapipe.so) uses ARMv8.1
LSE atomics not present on QRB2210's Cortex-A53 cores.

Semantics (view-only preview with on-screen labels and event log):
  * Right hand only (handedness output[0] = subject's Right on unmirrored input).
  * Single index: must START pointing at the camera; subsequent aim into a direction
    emits one LOOK_* event (point at camera again to re-arm).
  * Two fingers TOGETHER (index+middle extended, tips close): must START pointing at
    the camera; subsequent point to LEFT/RIGHT side emits one SIDE FLIP event.
    Fingertips far apart (spread V) are rejected.
  * Following (open palm or index-middle-ring): tracks hand POSITION (center error
    -> strafe preview s, knuckle-span size -> forward/back preview f).

Never touches link / motion APIs.
"""
import json
import math
import os
import sys
import threading
import time
import zipfile

import numpy as np

try:
    import cv2
except Exception:
    cv2 = None

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)
SETTINGS = os.path.join(APP_DIR, "gesture.json")
MODEL_DIR = os.path.join(APP_DIR, "models")
TFLITE_DIR = os.path.join(MODEL_DIR, "tflite")
TASK_BUNDLE = os.path.join(MODEL_DIR, "hand_landmarker.task")
LITERT_VENDOR = os.path.join(APP_DIR, ".vendor_litert")


def _model_path(name):
    return os.path.join(TFLITE_DIR, name)


CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (0, 17), (17, 18), (18, 19), (19, 20),
]

FINGERS = {
    "index": (5, 6, 7, 8),
    "middle": (9, 10, 11, 12),
    "ring": (13, 14, 15, 16),
    "pinky": (17, 18, 19, 20),
}

TRACK_ROI_INDICES = [0, 1, 2, 3, 5, 6, 9, 10, 13, 14, 17, 18]

FAMILY_LABELS = {
    "none": "NO RIGHT HAND",
    "single": "INDEX ONLY",
    "gun": "GUN (L SHAPE)",
    "follow_palm": "OPEN PALM",
    "follow_3": "THREE FINGERS",
    "fist": "FIST",
    "other": "OTHER POSE",
}

LOOK_HUMAN = {
    "N": "LOOK UP",
    "NE": "LOOK UP-RIGHT",
    "E": "LOOK RIGHT",
    "SE": "LOOK DOWN-RIGHT",
    "S": "LOOK DOWN",
    "SW": "LOOK DOWN-LEFT",
    "W": "LOOK LEFT",
    "NW": "LOOK UP-LEFT",
}

DEFAULTS = {
    "num_hands": 1,
    "threads": 2,
    "min_palm_score": 0.5,
    "min_presence": 0.5,
    "min_right_score": 0.6,
    "min_right_exit": 0.3,
    "min_palm_px": 22.0,
    "invert_handedness": False,
    "gun_angle_min": 50.0,
    "gun_angle_max": 125.0,
    "cam_z_ratio": -0.62,
    "point_eight_way": True,
    "side_angle_deg": 32.0,
    "dir_confirm_frames": 2,
    "release_s": 0.45,
    "follow_three": True,
    "target_span_px": 80.0,
    "swap_sideflip": False,
    "gun_up_backflip": True,
    "follow_execute": False,
    "follow_auto_wake": True,
    "follow_enter_s": 0.4,
    "min_follow_span_px": 36.0,
    "follow_center_db": 0.08,
    "follow_span_db": 0.12,
    "follow_f_fwd": 0.38,
    "follow_f_back": 0.30,
    "follow_s_max": 0.40,
    "follow_kp_s": 1.8,
    "follow_kp_f": 1.5,
    "invert_strafe": False,
    "follow_mode": "tilt",
    "roll_dead_deg": 20.0,
    "roll_full_deg": 32.0,
    "pitch_dead_deg": 10.0,
    "pitch_full_deg": 32.0,
    "tilt_t_max": 0.50,
    "tilt_f_fwd": 0.36,
    "tilt_f_back": 0.28,
    "invert_turn": False,
    "invert_pitch": False,
    "follow_arm_enabled": True,
    "follow_arm_countdown_s": 3.0,
    "follow_arm_fist_hold_s": 0.3,
    "follow_arm_window_s": 6.0,
    "follow_disarm_lost_s": 0.8,
    "look_execute": True,
    "look_auto_wake": True,
    "look_reset_s": 0.6,
    "look_hold_on_release": False,
    "look_event_ttl_s": 0.6,
}


def _clean_cfg(d):
    out = dict(DEFAULTS)
    d = d if isinstance(d, dict) else {}
    try:
        out["threads"] = max(1, min(4, int(d.get("threads", out["threads"]))))
        out["min_palm_score"] = max(0.2, min(0.9, float(d.get("min_palm_score", out["min_palm_score"]))))
        out["min_presence"] = max(0.2, min(0.95, float(d.get("min_presence", out["min_presence"]))))
        out["min_right_score"] = max(0.5, min(0.98, float(d.get("min_right_score", out["min_right_score"]))))
        out["min_right_exit"] = max(0.05, min(out["min_right_score"], float(d.get("min_right_exit", out["min_right_exit"]))))
        out["min_palm_px"] = max(8.0, min(120.0, float(d.get("min_palm_px", out["min_palm_px"]))))
        out["invert_handedness"] = bool(d.get("invert_handedness", out["invert_handedness"]))
        out["gun_angle_min"] = max(20.0, min(80.0, float(d.get("gun_angle_min", out["gun_angle_min"]))))
        out["gun_angle_max"] = max(out["gun_angle_min"] + 10.0, min(170.0, float(d.get("gun_angle_max", out["gun_angle_max"]))))
        out["cam_z_ratio"] = max(-0.95, min(-0.3, float(d.get("cam_z_ratio", out["cam_z_ratio"]))))
        out["point_eight_way"] = bool(d.get("point_eight_way", out["point_eight_way"]))
        out["side_angle_deg"] = max(15.0, min(60.0, float(d.get("side_angle_deg", out["side_angle_deg"]))))
        out["dir_confirm_frames"] = max(1, min(4, int(d.get("dir_confirm_frames", out["dir_confirm_frames"]))))
        out["release_s"] = max(0.2, min(2.0, float(d.get("release_s", out["release_s"]))))
        out["follow_three"] = bool(d.get("follow_three", out["follow_three"]))
        out["target_span_px"] = max(20.0, min(300.0, float(d.get("target_span_px", out["target_span_px"]))))
        out["swap_sideflip"] = bool(d.get("swap_sideflip", out["swap_sideflip"]))
        out["gun_up_backflip"] = bool(d.get("gun_up_backflip", out["gun_up_backflip"]))
        out["follow_execute"] = bool(d.get("follow_execute", out["follow_execute"]))
        out["follow_auto_wake"] = bool(d.get("follow_auto_wake", out["follow_auto_wake"]))
        out["follow_enter_s"] = max(0.15, min(1.5, float(d.get("follow_enter_s", out["follow_enter_s"]))))
        out["min_follow_span_px"] = max(15.0, min(120.0, float(d.get("min_follow_span_px", out["min_follow_span_px"]))))
        out["follow_center_db"] = max(0.0, min(0.25, float(d.get("follow_center_db", out["follow_center_db"]))))
        out["follow_span_db"] = max(0.0, min(0.30, float(d.get("follow_span_db", out["follow_span_db"]))))
        out["follow_f_fwd"] = max(0.1, min(0.6, float(d.get("follow_f_fwd", out["follow_f_fwd"]))))
        out["follow_f_back"] = max(0.05, min(0.5, float(d.get("follow_f_back", out["follow_f_back"]))))
        out["follow_s_max"] = max(0.1, min(0.6, float(d.get("follow_s_max", out["follow_s_max"]))))
        out["follow_kp_s"] = max(0.4, min(4.0, float(d.get("follow_kp_s", out["follow_kp_s"]))))
        out["follow_kp_f"] = max(0.4, min(3.5, float(d.get("follow_kp_f", out["follow_kp_f"]))))
        out["invert_strafe"] = bool(d.get("invert_strafe", out["invert_strafe"]))
        out["follow_mode"] = str(d.get("follow_mode", out["follow_mode"])).lower()
        if out["follow_mode"] not in ("tilt", "position"):
            out["follow_mode"] = "tilt"
        out["roll_dead_deg"] = max(0.0, min(40.0, float(d.get("roll_dead_deg", out["roll_dead_deg"]))))
        out["roll_full_deg"] = max(out["roll_dead_deg"] + 5.0, min(90.0, float(d.get("roll_full_deg", out["roll_full_deg"]))))
        out["pitch_dead_deg"] = max(2.0, min(30.0, float(d.get("pitch_dead_deg", out["pitch_dead_deg"]))))
        out["pitch_full_deg"] = max(out["pitch_dead_deg"] + 5.0, min(90.0, float(d.get("pitch_full_deg", out["pitch_full_deg"]))))
        out["tilt_t_max"] = max(0.1, min(0.8, float(d.get("tilt_t_max", out["tilt_t_max"]))))
        out["tilt_f_fwd"] = max(0.1, min(0.6, float(d.get("tilt_f_fwd", out["tilt_f_fwd"]))))
        out["tilt_f_back"] = max(0.1, min(0.5, float(d.get("tilt_f_back", out["tilt_f_back"]))))
        out["invert_turn"] = bool(d.get("invert_turn", out["invert_turn"]))
        out["invert_pitch"] = bool(d.get("invert_pitch", out["invert_pitch"]))
        out["follow_arm_enabled"] = bool(d.get("follow_arm_enabled", out["follow_arm_enabled"]))
        out["follow_arm_countdown_s"] = max(1.0, min(10.0, float(d.get("follow_arm_countdown_s", out["follow_arm_countdown_s"]))))
        out["follow_arm_fist_hold_s"] = max(0.1, min(1.0, float(d.get("follow_arm_fist_hold_s", out["follow_arm_fist_hold_s"]))))
        out["follow_arm_window_s"] = max(2.0, min(15.0, float(d.get("follow_arm_window_s", out["follow_arm_window_s"]))))
        out["follow_disarm_lost_s"] = max(0.3, min(3.0, float(d.get("follow_disarm_lost_s", out["follow_disarm_lost_s"]))))
        out["look_execute"] = bool(d.get("look_execute", out["look_execute"]))
        out["look_auto_wake"] = bool(d.get("look_auto_wake", out["look_auto_wake"]))
        out["look_reset_s"] = max(0.2, min(3.0, float(d.get("look_reset_s", out["look_reset_s"]))))
        out["look_hold_on_release"] = bool(d.get("look_hold_on_release", out["look_hold_on_release"]))
        out["look_event_ttl_s"] = max(0.2, min(2.0, float(d.get("look_event_ttl_s", out["look_event_ttl_s"]))))
    except (TypeError, ValueError):
        pass
    out["num_hands"] = 1
    out["follow_mode"] = "universal"
    return out


def _p3(v):
    a = np.asarray(v, np.float64).reshape(-1)
    out = np.zeros(3, np.float64)
    n = min(3, len(a))
    out[:n] = a[:n]
    return out


def _unit(v):
    n = float(np.linalg.norm(v))
    return np.asarray(v, np.float64) / n if n > 1e-9 else np.zeros(3, np.float64)


def _angle3(a, b, c):
    u, v = _p3(a) - _p3(b), _p3(c) - _p3(b)
    nu, nv = np.linalg.norm(u), np.linalg.norm(v)
    if nu < 1e-6 or nv < 1e-6:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(u, v) / (nu * nv))))))


def _norm_angle(a):
    return a - 2.0 * math.pi * math.floor((a + math.pi) / (2.0 * math.pi))


def raw_finger_scores(pts):
    scores = {}
    for name, (mcp, pip, dip, tip) in FINGERS.items():
        pm, pp, pd, pt = (_p3(pts[i]) for i in (mcp, pip, dip, tip))
        chain = (np.linalg.norm(pp - pm) + np.linalg.norm(pd - pp) + np.linalg.norm(pt - pd))
        chord = float(np.linalg.norm(pt - pm) / max(chain, 1e-6))
        pip_ang = _angle3(pm, pp, pt)
        dip_ang = _angle3(pp, pd, pt)
        a_sc = max(0.0, min(1.0, (pip_ang - 115.0) / 45.0))
        d_sc = max(0.0, min(1.0, (dip_ang - 110.0) / 40.0))
        c_sc = max(0.0, min(1.0, (chord - 0.70) / 0.22))
        scores[name] = 0.45 * a_sc + 0.20 * d_sc + 0.35 * c_sc
    return scores


def finger_extension(pts, prev=None, prev_scores=None, alpha=0.5):
    prev = prev or {}
    raw = raw_finger_scores(pts)
    bools, ema, rounded = {}, {}, {}
    for name, sc in raw.items():
        was_on = bool(prev.get(name, False))
        val = alpha * sc + (1.0 - alpha) * prev_scores[name] if (prev_scores and name in prev_scores) else sc
        thresh = 0.45 if was_on else 0.62
        bools[name] = bool(val >= thresh)
        ema[name] = val
        rounded[name] = round(float(val), 3)
    return bools, rounded, ema


def thumb_extension(pts, prev_on=False, prev_ema=None, alpha=0.5):
    """Thumb extension from 3D IP straightness, chain ratio, and tip distance from index knuckle."""
    p0, p1, p2, p3, p4, p5, p9 = (_p3(pts[i]) for i in (0, 1, 2, 3, 4, 5, 9))
    ip_ang = _angle3(p1, p3, p4)
    chain = np.linalg.norm(p2 - p1) + np.linalg.norm(p3 - p2) + np.linalg.norm(p4 - p3)
    chord = float(np.linalg.norm(p4 - p1) / max(chain, 1e-6))
    palm_size = float(np.linalg.norm(p9 - p0))
    reach = float(np.linalg.norm(p4 - p5) / max(palm_size, 1.0))

    a_sc = max(0.0, min(1.0, (ip_ang - 105.0) / 50.0))
    c_sc = max(0.0, min(1.0, (chord - 0.80) / 0.16))
    r_sc = max(0.0, min(1.0, (reach - 0.32) / 0.28))
    raw = 0.45 * a_sc + 0.20 * c_sc + 0.35 * r_sc
    val = alpha * raw + (1.0 - alpha) * prev_ema if prev_ema is not None else raw
    on = bool(val >= (0.45 if prev_on else 0.62))
    return on, round(float(val), 3), float(val)


def point_sector_from_vec(vx, vy, eight_way=True):
    if math.hypot(vx, vy) < 1e-6:
        return None
    ang = math.degrees(math.atan2(vy, vx))
    if not eight_way:
        if -45.0 < ang <= 45.0:
            return ("E", "lookright", "LOOK RIGHT")
        if 45.0 < ang <= 135.0:
            return ("S", "lookdown", "LOOK DOWN")
        if ang > 135.0 or ang <= -135.0:
            return ("W", "lookleft", "LOOK LEFT")
        return ("N", "lookup", "LOOK UP")
    if -22.5 < ang <= 22.5:
        code, mode = "E", "lookright"
    elif 22.5 < ang <= 67.5:
        code, mode = "SE", "looklr"
    elif 67.5 < ang <= 112.5:
        code, mode = "S", "lookdown"
    elif 112.5 < ang <= 157.5:
        code, mode = "SW", "lookll"
    elif ang > 157.5 or ang <= -157.5:
        code, mode = "W", "lookleft"
    elif -157.5 < ang <= -112.5:
        code, mode = "NW", "lookul"
    elif -112.5 < ang <= -67.5:
        code, mode = "N", "lookup"
    else:
        code, mode = "NE", "lookur"
    return code, mode, LOOK_HUMAN[code]


def side_target_from_vec(vx, vy, z_unit, side_angle_deg, cam_z_ratio, is_cam):
    if is_cam:
        return None
    xy_norm = math.hypot(vx, vy)
    if xy_norm < 0.45 or z_unit < cam_z_ratio:
        return None
    ang = math.degrees(math.atan2(vy, vx))
    sa = side_angle_deg
    if -sa <= ang <= sa:
        return "RIGHT"
    if ang >= 180.0 - sa or ang <= -(180.0 - sa):
        return "LEFT"
    if abs(ang + 90.0) <= sa:
        return "UP"
    return None


def compute_features(xyz, prev_ext=None, prev_ema=None, cfg=None):
    cfg = cfg or DEFAULTS
    cam_z = float(cfg.get("cam_z_ratio", DEFAULTS["cam_z_ratio"]))
    eight = bool(cfg.get("point_eight_way", True))
    sa_deg = float(cfg.get("side_angle_deg", 32.0))
    gamin = float(cfg.get("gun_angle_min", DEFAULTS["gun_angle_min"]))
    gamax = float(cfg.get("gun_angle_max", DEFAULTS["gun_angle_max"]))

    ext, ext_scores, ema = finger_extension(xyz, prev_ext, prev_ema)
    th_on, th_round, th_ema = thumb_extension(
        xyz, bool((prev_ext or {}).get("thumb", False)), (prev_ema or {}).get("thumb"))
    ext["thumb"] = th_on
    ext_scores["thumb"] = th_round
    ema["thumb"] = th_ema

    i, m, r, p = ext["index"], ext["middle"], ext["ring"], ext["pinky"]

    dir_i = _unit(_unit(_p3(xyz[6]) - _p3(xyz[5])) + _unit(_p3(xyz[8]) - _p3(xyz[6])))
    dir_th = _unit(_unit(_p3(xyz[3]) - _p3(xyz[2])) + _unit(_p3(xyz[4]) - _p3(xyz[3])))
    idx_cam = bool(dir_i[2] < cam_z and math.hypot(dir_i[0], dir_i[1]) < 0.8)

    if np.linalg.norm(dir_i) > 0.5 and np.linalg.norm(dir_th) > 0.5:
        gun_angle = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(dir_i, dir_th))))))
    else:
        gun_angle = 0.0

    gun_ok = bool(i and th_on and not m and not r and not p and gamin <= gun_angle <= gamax)

    p_sec = None
    if not idx_cam and math.hypot(dir_i[0], dir_i[1]) >= 0.42:
        p_sec = point_sector_from_vec(dir_i[0], dir_i[1], eight)

    gun_target = side_target_from_vec(dir_i[0], dir_i[1], dir_i[2], sa_deg, cam_z, idx_cam) if gun_ok else None

    if i and not m and not r and not p:
        family = "gun" if gun_ok else "single"
    elif i and m and r and p:
        family = "follow_palm"
    elif i and m and r and not p:
        family = "follow_3"
    elif not i and not m and not r and not p:
        family = "fist"
    else:
        family = "other"

    gun_cam = bool(family == "gun" and idx_cam)
    center = np.mean(np.asarray(xyz)[[5, 9, 13, 17], :2], axis=0)
    span_px = math.hypot(float(xyz[5][0] - xyz[17][0]), float(xyz[5][1] - xyz[17][1]))
    return {
        "family": family,
        "family_label": FAMILY_LABELS[family],
        "ext": ext,
        "ext_scores": ext_scores,
        "ema_scores": ema,
        "thumb_ext": th_on,
        "thumb_score": th_round,
        "gun_angle": gun_angle,
        "gun_ok": gun_ok,
        "gun_cam": gun_cam,
        "gun_target": gun_target if family == "gun" else None,
        "idx_cam": idx_cam,
        "idx_z": float(dir_i[2]),
        "point_code": (p_sec[0] if p_sec else None),
        "point_mode": (p_sec[1] if p_sec else None),
        "point_label": (p_sec[2] if p_sec else None),
        "dir_i": dir_i,
        "center_px": center,
        "span_px": span_px,
    }


def _min_cmd(val, floor=0.10):
    if val == 0.0:
        return 0.0
    if abs(val) < floor:
        return math.copysign(floor, val)
    return val


def _min_cmd(val, floor=0.11):
    if val == 0.0:
        return 0.0
    if abs(val) < floor:
        return math.copysign(floor, val)
    return val


def follow_command(center_px, span_px, w_img, h_img, cfg, ema_state=None, dt=0.12):
    """Position-based follow: s strafes toward hand's horizontal position, f from knuckle-span size."""
    ex = (float(center_px[0]) / max(w_img, 1.0)) - 0.5
    span = max(float(span_px), 1.0)
    target = max(float(cfg.get("target_span_px", 80.0)), 1.0)
    span_err = (target - span) / target
    if ema_state is not None:
        alpha = 1.0 - math.exp(-max(float(dt), 0.02) / 0.18)
        ex = alpha * ex + (1.0 - alpha) * ema_state.get("ex", ex)
        span_err = alpha * span_err + (1.0 - alpha) * ema_state.get("span_err", span_err)
        ema_state["ex"], ema_state["span_err"] = ex, span_err

    cdb = float(cfg.get("follow_center_db", 0.08))
    sdb = float(cfg.get("follow_span_db", 0.12))
    smax = float(cfg.get("follow_s_max", 0.40))
    if abs(ex) <= cdb:
        s = 0.0
    else:
        s = -math.copysign(min(smax, float(cfg.get("follow_kp_s", 1.8)) * (abs(ex) - cdb)), ex)
        if cfg.get("invert_strafe"):
            s = -s
        s = _min_cmd(s, 0.11)

    if abs(span_err) <= sdb:
        f = 0.0
    else:
        cap = float(cfg.get("follow_f_fwd", 0.38)) if span_err > 0 else float(cfg.get("follow_f_back", 0.30))
        f = math.copysign(min(cap, float(cfg.get("follow_kp_f", 1.5)) * (abs(span_err) - sdb)), span_err)
        f = _min_cmd(f, 0.11)
    return {"f": round(f, 2), "s": round(s, 2), "t": 0.0, "ex": round(ex, 3), "span_err": round(span_err, 3)}


def wrap_deg(a):
    return (float(a) + 180.0) % 360.0 - 180.0


def compute_tilt(xyz):
    """Palm roll (2D angle of wrist->knuckle centroid from vertical, deg CW in image)
    and pitch (3D elevation angle out of image plane: negative = knuckles/fingertips toward camera).

    Returns (roll_deg, pitch_deg, proj_len_px, ok). ok False when hand is too foreshortened.
    """
    p0 = _p3(xyz[0])
    kn = np.mean([_p3(xyz[i]) for i in (5, 9, 13, 17)], axis=0)
    v = kn - p0
    dx, dy, dz = float(v[0]), float(v[1]), float(v[2])
    l2 = math.hypot(dx, dy)
    if l2 < 1.0:
        return 0.0, 0.0, l2, False
    roll = math.degrees(math.atan2(dx, -dy))
    pitch = math.degrees(math.atan2(dz, l2))
    return wrap_deg(roll), float(pitch), l2, l2 >= 22.0


def _ramp_abs(delta, dead, full, cap):
    d = abs(float(delta))
    if d <= dead:
        return 0.0
    frac = min(1.0, (d - dead) / max(full - dead, 1.0))
    val = min(cap, frac * cap)
    return math.copysign(_min_cmd(val, 0.11), delta)


def roll_turn_t(d_roll, dead, cap):
    """Pure turn rate relative to deadzone width (before caller invert_turn):
    0 inside +-dead; linear ramp of span = max(dead, 1 deg); full at 2x dead; capped at cap.
    Nonzero magnitude floored at min(0.11, cap) (above firmware's 0.08 moving threshold).
    d_roll < 0 (roll left) -> positive t (turn left).
    """
    dead = max(0.0, float(dead))
    cap = float(cap)
    d = abs(float(d_roll))
    if d <= dead:
        return 0.0
    frac = min(1.0, (d - dead) / max(dead, 1.0))
    mag = min(cap, max(min(0.11, cap), frac * cap))
    return -math.copysign(mag, float(d_roll))


def tilt_drive_command(roll_deg, pitch_deg, roll0, pitch0, cfg):
    """Steer + drive: wrist roll -> turn t (roll left -> t>0 turn left), palm pitch -> speed f
    (fingertips toward camera/dog -> f>0 forward). Strafe s=0."""
    d_roll = wrap_deg(roll_deg - roll0)
    d_pitch = float(pitch_deg - pitch0)
    t = roll_turn_t(d_roll, float(cfg.get("roll_dead_deg", 20.0)), float(cfg.get("tilt_t_max", 0.5)))
    f = -_ramp_abs(d_pitch, float(cfg.get("pitch_dead_deg", 10.0)), float(cfg.get("pitch_full_deg", 32.0)),
                   float(cfg.get("tilt_f_fwd", 0.36)) if d_pitch < 0 else float(cfg.get("tilt_f_back", 0.28)))
    if cfg.get("invert_turn"):
        t = -t
    if cfg.get("invert_pitch"):
        f = -f
    return {"f": round(f, 3), "s": 0.0, "t": round(t, 3),
            "d_roll": round(d_roll, 1), "d_pitch": round(d_pitch, 1)}


def steer_size_command(roll_deg, roll0, span_px, cfg, ema_state=None, dt=0.12):
    """Hybrid: wrist roll relative to neutral -> turn t; hand knuckle span vs target -> speed f. s = 0."""
    d_roll = wrap_deg(roll_deg - roll0)
    t = roll_turn_t(d_roll, float(cfg.get("roll_dead_deg", 20.0)), float(cfg.get("tilt_t_max", 0.5)))
    if cfg.get("invert_turn"):
        t = -t

    span = max(float(span_px), 1.0)
    target = max(float(cfg.get("target_span_px", 80.0)), 1.0)
    span_err = (target - span) / target
    if ema_state is not None:
        alpha = 1.0 - math.exp(-max(float(dt), 0.02) / 0.18)
        span_err = alpha * span_err + (1.0 - alpha) * ema_state.get("span_err", span_err)
        ema_state["span_err"] = span_err

    sdb = float(cfg.get("follow_span_db", 0.12))
    if abs(span_err) <= sdb:
        f = 0.0
    else:
        cap = float(cfg.get("follow_f_fwd", 0.38)) if span_err > 0 else float(cfg.get("follow_f_back", 0.30))
        f = math.copysign(min(cap, float(cfg.get("follow_kp_f", 1.5)) * (abs(span_err) - sdb)), span_err)
        f = _min_cmd(f, 0.11)

    return {"f": round(f, 2), "s": 0.0, "t": round(t, 3), "d_roll": round(d_roll, 1),
            "span_err": round(span_err, 3), "span_px": round(span, 1)}


def universal_command(center_px, roll_deg, roll0, span_px, w_img, h_img, cfg, ema_state=None, dt=0.12):
    """Single universal 3-axis controller:
      s = strafe from horizontal hand position (ex)
      f = forward/back from knuckle-span size vs target span
      t = turn from wrist roll relative to locked neutral roll0 (generous deadzone)
    """
    ex = (float(center_px[0]) / max(w_img, 1.0)) - 0.5
    span = max(float(span_px), 1.0)
    target = max(float(cfg.get("target_span_px", 80.0)), 1.0)
    span_err = (target - span) / target
    d_roll = wrap_deg(roll_deg - roll0)

    if ema_state is not None:
        alpha = 1.0 - math.exp(-max(float(dt), 0.02) / 0.18)
        ex = alpha * ex + (1.0 - alpha) * ema_state.get("ex", ex)
        span_err = alpha * span_err + (1.0 - alpha) * ema_state.get("span_err", span_err)
        ema_state["ex"], ema_state["span_err"] = ex, span_err

    cdb = float(cfg.get("follow_center_db", 0.08))
    smax = float(cfg.get("follow_s_max", 0.40))
    if abs(ex) <= cdb:
        s_val = 0.0
    else:
        s_val = -math.copysign(min(smax, float(cfg.get("follow_kp_s", 1.8)) * (abs(ex) - cdb)), ex)
        if cfg.get("invert_strafe"):
            s_val = -s_val
        s_val = _min_cmd(s_val, 0.11)

    sdb = float(cfg.get("follow_span_db", 0.12))
    if abs(span_err) <= sdb:
        f_val = 0.0
    else:
        cap = float(cfg.get("follow_f_fwd", 0.38)) if span_err > 0 else float(cfg.get("follow_f_back", 0.30))
        f_val = math.copysign(min(cap, float(cfg.get("follow_kp_f", 1.5)) * (abs(span_err) - sdb)), span_err)
        f_val = _min_cmd(f_val, 0.11)

    t_val = roll_turn_t(d_roll, float(cfg.get("roll_dead_deg", 20.0)), float(cfg.get("tilt_t_max", 0.5)))
    if cfg.get("invert_turn"):
        t_val = -t_val

    return {"f": round(f_val, 3), "s": round(s_val, 3), "t": round(t_val, 3),
            "ex": round(ex, 3), "span_err": round(span_err, 3), "d_roll": round(d_roll, 1),
            "span_px": round(span, 1)}


class TiltNeutralTracker:
    """Sliding-window stillness detector that captures neutral roll/pitch once per hold.

    Brief tracking hiccups (< invalid_forget_s) retain the reference; driving is separately
    gated by fresh valid hand frames in GesturePreview.
    """

    def __init__(self, alpha=0.45, invalid_forget_s=0.45):
        self.alpha = alpha
        self.invalid_forget_s = invalid_forget_s
        self.reset()

    def reset(self):
        self.samples = []
        self.neutral = None
        self.sm_roll = None
        self.sm_pitch = None
        self.last_valid_t = None

    def _prog(self, now, window_s):
        if not self.samples:
            return 0.0
        return min(window_s, max(0.0, now - self.samples[0][0]))

    def update(self, roll, pitch, now, valid, window_s, still_roll_deg=8.0, still_pitch_deg=10.0):
        if not valid:
            if self.last_valid_t is None or now - self.last_valid_t > self.invalid_forget_s:
                self.reset()
                return False, None, None, 0.0
            if self.neutral is not None:
                return True, self.neutral[0], self.neutral[1], window_s
            return False, None, None, self._prog(now, window_s)

        self.last_valid_t = now
        if self.sm_roll is None:
            self.sm_roll, self.sm_pitch = roll, pitch
        else:
            self.sm_roll += self.alpha * wrap_deg(roll - self.sm_roll)
            self.sm_pitch += self.alpha * (pitch - self.sm_pitch)

        self.samples.append((now, roll, pitch))
        cutoff = now - window_s - 0.05
        self.samples = [s for s in self.samples if s[0] >= cutoff]

        if self.neutral is None:
            if self.samples and now - self.samples[0][0] >= window_s - 1e-6:
                rs = [s[1] for s in self.samples]
                ps = [s[2] for s in self.samples]
                unwrapped_r = [self.samples[0][1] + wrap_deg(s[1] - self.samples[0][1]) for s in self.samples]
                r_spread = max(unwrapped_r) - min(unwrapped_r)
                p_spread = max(ps) - min(ps)
                if r_spread <= still_roll_deg and p_spread <= still_pitch_deg:
                    angles = [math.radians(r) for r in rs]
                    mean_r = math.degrees(math.atan2(sum(math.sin(a) for a in angles), sum(math.cos(a) for a in angles)))
                    self.neutral = (wrap_deg(mean_r), sum(ps) / len(ps))
            if self.neutral is not None:
                return True, self.neutral[0], self.neutral[1], window_s
            return False, None, None, self._prog(now, window_s)

        return True, self.neutral[0], self.neutral[1], window_s


class FollowActuator:
    """10 Hz position-follow driver. Pure Python with injected HTTP/clock so unit tests need no robot.

    Uses link.http directly (bypasses esp_api MOVE_LISTENERS so its own joy commands never self-cancel),
    and external web moves reach it via external_stop(). Safety stops are idempotent.
    """

    def __init__(self, http_fn, is_rl_fn=None, stop_face_fn=None, clock=None, sleep_fn=None):
        self.http_fn = http_fn
        self.is_rl_fn = is_rl_fn or (lambda: False)
        self.stop_face_fn = stop_face_fn or (lambda: None)
        self.clock = clock or time.monotonic
        self.sleep_fn = sleep_fn or time.sleep
        self.lock = threading.RLock()
        self.wake_ev = threading.Event()
        self.intent = {"want": False, "f": 0.0, "s": 0.0, "t": 0.0, "pose_clear": True,
                       "tracking_on": False, "time": 0.0, "why": "init"}
        self.cfg = _clean_cfg({})
        self.inhibited = False
        self.driving = False
        self.last_mode_check = 0.0
        self.retry_after = 0.0
        self.stop_count = 0
        self.phase = "off"
        self.reason = ""
        self.sent_f = 0.0
        self.sent_s = 0.0
        self.sent_t = 0.0

    def set_cfg(self, cfg):
        with self.lock:
            self.cfg = _clean_cfg(cfg)

    def set_intent(self, want, f, s, pose_clear, tracking_on, cfg, why="", t=0.0):
        with self.lock:
            self.intent = {"want": bool(want), "f": float(f), "s": float(s), "t": float(t), "pose_clear": bool(pose_clear),
                           "tracking_on": bool(tracking_on), "time": self.clock(), "why": why}
            self.cfg = _clean_cfg(cfg)
        if not tracking_on or not want:
            self.wake_ev.set()

    def wake(self):
        self.wake_ev.set()

    def wait(self, timeout):
        self.wake_ev.wait(timeout)
        self.wake_ev.clear()

    def external_stop(self, why="external control"):
        with self.lock:
            self.inhibited = True
            self.reason = "paused by " + str(why)
        self.wake_ev.set()

    def status(self):
        with self.lock:
            return {"phase": self.phase, "reason": self.reason, "inhibited": self.inhibited,
                    "driving": self.driving, "sent_f": round(self.sent_f, 3), "sent_s": round(self.sent_s, 3),
                    "sent_t": round(self.sent_t, 3), "stops": self.stop_count, "mode": self.cfg.get("follow_mode", "tilt")}

    def _still_requested(self):
        with self.lock:
            it, c = self.intent, self.cfg
            return bool(it["want"] and it["tracking_on"] and c.get("follow_execute") and not self.inhibited)

    def _post(self, path, payload):
        body = json.dumps(payload, separators=(",", ":"))
        return self.http_fn("POST", path, body)

    def _send_joy(self, f, s, t=0.0):
        f = max(-0.45, min(0.45, float(f)))
        s = max(-0.5, min(0.5, float(s)))
        t = max(-0.7, min(0.7, float(t)))
        self._post("/v1/robot/joy", {"f": round(f, 3), "s": round(s, 3), "t": round(t, 3)})
        self.sent_f, self.sent_s, self.sent_t = f, s, t

    def _stop_walk(self, reason):
        if not self.driving:
            return
        try:
            self._send_joy(0.0, 0.0, 0.0)
        except Exception:
            pass
        try:
            self._post("/v1/robot/gait", {"mode": "none"})
        except Exception:
            pass
        self.driving = False
        self.sent_f = self.sent_s = self.sent_t = 0.0
        self.stop_count += 1
        self.phase, self.reason = "stopped", reason

    def run_once(self):
        now = self.clock()
        with self.lock:
            it = dict(self.intent)
            cfg = dict(self.cfg)
            if self.inhibited and it["pose_clear"]:
                self.inhibited = False

        block, normal = "", False
        if not it["tracking_on"]:
            block, normal = "tracker off", True
        elif not cfg.get("follow_execute"):
            block, normal = "follow motion OFF (preview only)", True
        elif self.inhibited:
            block = "disarmed - drop hand and re-show follow pose"
        elif not it["want"]:
            block, normal = it.get("why") or "show follow hand pose", True
        elif now - it["time"] > 0.45:
            block = "vision intent stale (>0.45 s)"
        elif self.is_rl_fn():
            block = "RL policy running"

        if block:
            self._stop_walk(block)
            self.phase = "preview" if normal else ("inhibited" if self.inhibited and not normal else "waiting")
            if normal:
                self.reason = block
            return

        if not self.driving:
            if now < self.retry_after:
                self.phase, self.reason = "waiting", "retry cooldown"
                return
            try:
                self._start_walk(cfg)
            except Exception as e:
                self.driving = False
                self.retry_after = self.clock() + 1.0
                self.phase, self.reason = "error", "start failed: %s" % e
            return

        # Already driving: periodic check that an external trick/policy did not take over.
        if now - self.last_mode_check >= 1.0:
            self.last_mode_check = now
            try:
                st, j = self.http_fn("GET", "/v1/robot/status", "")
                mode = str(j.get("mode", "")) if st == 200 else ""
            except Exception as e:
                mode = ""
            if mode and mode not in ("none", "init", "stanford"):
                self._stop_walk("robot mode changed externally: %s" % mode)
                with self.lock:
                    self.inhibited = True
                return

        try:
            self._send_joy(it["f"], it["s"], it.get("t", 0.0))
            self.phase = "following"
            self.reason = "tilt speed+turn" if cfg.get("follow_mode") == "tilt" else "position strafe+distance"
        except Exception as e:
            self._stop_walk("joy send failed")
            with self.lock:
                self.inhibited = True
            self.phase, self.reason = "error", "joy failed: %s" % e

    def _start_walk(self, cfg):
        st, j = self.http_fn("GET", "/v1/robot/status", "")
        mode = str(j.get("mode", "none")) if st == 200 else ""
        if mode and mode not in ("none", "init", "stanford"):
            self.retry_after = self.clock() + 1.0
            self.phase, self.reason = "blocked", "robot busy in gait mode %s" % mode
            return

        st, pwr = self.http_fn("GET", "/v1/robot/power", "")
        pstate = pwr.get("state") if st == 200 else None
        if pstate != "holding":
            if not cfg.get("follow_auto_wake"):
                self.retry_after = self.clock() + 1.0
                self.phase, self.reason = "blocked", "robot not standing (state=%s)" % pstate
                return
            self.phase, self.reason = "waking", "standing robot up before follow"
            self._post("/v1/robot/power", {"action": "wake"})
            t0 = self.clock()
            ok = False
            while self.clock() - t0 < 5.0:
                self.sleep_fn(0.2)
                if not self._still_requested():
                    self.phase, self.reason = "off", "follow request withdrawn during wake"
                    return
                st, pwr = self.http_fn("GET", "/v1/robot/power", "")
                if st == 200 and pwr.get("state") == "holding":
                    ok = True
                    break
            if not ok:
                self.driving = False
                with self.lock:
                    self.inhibited = True
                self.phase, self.reason = "error", "wake timed out (not standing after 5 s)"
                return
            self.sleep_fn(0.3)

        if not self._still_requested():
            self.phase, self.reason = "off", "follow request withdrawn"
            return
        try:
            self.stop_face_fn()
        except Exception:
            pass
        self.driving = True
        self.last_mode_check = self.clock()
        with self.lock:
            it = dict(self.intent)
        self._send_joy(it["f"], it["s"], it.get("t", 0.0))
        self.phase, self.reason = "following", "starting 3-axis position control"


def right_score_of(handed_raw, invert=False):
    return float(1.0 - handed_raw) if invert else float(handed_raw)


def pick_right_hand(cands, cfg, now, last_center=None, last_seen_t=0.0):
    ok = [c for c in cands if c["presence"] >= cfg["min_presence"] and c["right_score"] >= cfg["min_right_score"]]
    if not ok:
        return None
    if last_center is not None and (now - last_seen_t) <= 2.0:
        near = [c for c in ok if np.linalg.norm(c["center_px"] - last_center) <= 220.0]
        if near:
            return min(near, key=lambda c: float(np.linalg.norm(c["center_px"] - last_center)))
    return max(ok, key=lambda c: c["palm_score"] * c["right_score"])


class MotionFSM:
    """Pure motion/position state machine for index (POINT) and index+thumb L (GUN)."""

    MOTION_STATES = ("POINT_ACTIVE", "POINT_NEUTRAL", "POINT_TRACK", "GUN_ARMED", "GUN_LATCHED", "FOLLOW")

    def __init__(self):
        self.events = []
        self.reset()

    def reset(self):
        self.state = "IDLE"
        self.bad_since = None
        self.active_token = None
        self._reset_streaks()
        self.last_action_label = ""
        self.follow_ema = None

    def _reset_streaks(self):
        self.cam_n = 0
        self.p_cand, self.p_n = None, 0
        self.g_cand, self.g_n = None, 0

    def _push_event(self, kind, label, mode, wall):
        ev = {"time": float(wall), "kind": kind, "label": label, "mode": mode}
        self.events.append(ev)
        self.events = self.events[-10:]
        return ev

    def _point_streak(self, code):
        if code != self.p_cand:
            self.p_cand, self.p_n = code, 1
        else:
            self.p_n += 1
        return self.p_n

    def _gun_streak(self, tgt):
        if tgt != self.g_cand:
            self.g_cand, self.g_n = tgt, 1
        else:
            self.g_n += 1
        return self.g_n

    def _state_mode(self):
        if self.state in ("POINT_ACTIVE", "POINT_NEUTRAL", "POINT_TRACK"):
            return "point"
        if self.state in ("GUN_ARMED", "GUN_LATCHED"):
            return "gun"
        return None

    def update(self, feat, now, cfg, w_img=640.0, h_img=480.0, wall=None):
        wall = time.time() if wall is None else wall
        confirm = int(cfg.get("dir_confirm_frames", 2))
        release_s = float(cfg.get("release_s", 0.45))

        if feat is None:
            self.reset()
            return {"state": "IDLE", "label": "NO RIGHT HAND", "detail": "Show right hand", "event": None, "follow": None}

        fam = feat["family"]
        is_follow = fam == "follow_palm" or (fam == "follow_3" and bool(cfg.get("follow_three", True)))

        if is_follow:
            was_follow = self.state == "FOLLOW"
            self.state = "FOLLOW"
            self._reset_streaks()
            if not was_follow or self.follow_ema is None:
                self.follow_ema = {}
            cmd = follow_command(feat["center_px"], feat["span_px"], w_img, h_img, cfg, self.follow_ema)
            detail = "pos x=%.2f span=%dpx (target %d) -> f=%.2f s=%.2f" % (
                feat["center_px"][0] / w_img, feat["span_px"], int(cfg["target_span_px"]), cmd["f"], cmd["s"])
            return {"state": self.state, "label": "FOLLOW (POSITION)", "detail": detail, "event": None, "follow": cmd}

        if self.state == "FOLLOW":
            self.state = "IDLE"
            self.follow_ema = None

        # Guard cross-switching between armed POINT and armed GUN modes on one noisy thumb frame.
        want_mode = "point" if fam == "single" else ("gun" if fam == "gun" else None)
        cur_mode = self._state_mode()
        if want_mode and cur_mode and want_mode != cur_mode:
            if self.bad_since is None:
                self.bad_since = now
            if now - self.bad_since <= release_s:
                return self._view(self.state, "Hold flat hand briefly to switch between INDEX and GUN", None, None)
            self.reset()

        if fam in ("fist", "other"):
            if self.state in self.MOTION_STATES:
                if self.bad_since is None:
                    self.bad_since = now
                if now - self.bad_since <= release_s:
                    return self._view(self.state, "Gesture briefly unclear - holding state...", None, None)
                self.reset()
            return {"state": "IDLE", "label": FAMILY_LABELS.get(fam, "OTHER POSE"),
                    "detail": "Thumb tucked: index gesture. Thumb out at L: gun. Palm: follow.",
                    "event": None, "follow": None}

        self.bad_since = None

        if fam == "single":
            if self.state not in ("POINT_ACTIVE", "POINT_NEUTRAL", "POINT_TRACK"):
                self._reset_streaks()
                self.active_token = None
                self.state = "POINT_TRACK"

            token = feat["point_code"] if feat["point_code"] else ("CAM" if feat["idx_cam"] else None)
            if token is None:
                self.p_cand, self.p_n = None, 0
                lbl = self.last_action_label if self.state == "POINT_ACTIVE" else (
                    "POINT (AT CAM)" if self.active_token == "CAM" else "POINTING INDEX")
                return self._view(self.state, "Turn index clearly into a direction or at the camera (z=%.2f)" % feat["idx_z"], None, None,
                                  label_override=lbl)

            self.p_cand, self.p_n = (token, 1) if token != self.p_cand else (token, self.p_n + 1)
            if self.p_n < confirm:
                cur_lbl = self.last_action_label if self.state == "POINT_ACTIVE" else (
                    "POINT (AT CAM)" if self.active_token == "CAM" else "POINTING INDEX")
                return self._view(self.state, "Direction %s (%d/%d)" % ("CAM" if token == "CAM" else token, self.p_n, confirm), None, None,
                                  label_override=cur_lbl)

            if token == "CAM":
                changed = self.active_token != "CAM"
                self.active_token = "CAM"
                self.state = "POINT_NEUTRAL"
                return self._view(self.state, "Neutral (at camera) - aim index in a direction for look", None, None,
                                  label_override="POINT (AT CAM)")

            if token != self.active_token:
                ev = self._push_event("look", feat["point_label"], feat["point_mode"], wall)
                self.active_token = token
                self.state = "POINT_ACTIVE"
                self.last_action_label = feat["point_label"]
                return self._view(self.state, "Pointing %s - change direction (or point at cam) for next look" % token, ev, None,
                                  label_override=feat["point_label"])

            return self._view(self.state, "Holding %s - change direction for another look" % token, None, None,
                              label_override=self.last_action_label or feat["point_label"])

        if fam == "gun":
            if self.state not in ("GUN_ARMED", "GUN_LATCHED"):
                self._reset_streaks()
                if feat["gun_cam"]:
                    self.state = "GUN_ARMED"
                    self.cam_n = 1
                    return self._view(self.state, "L/gun at camera (barrel at cam) - now point gun LEFT or RIGHT", None, None,
                                      label_override="GUN ARMED (AT CAM)")
                self.state = "NEED_REF_GUN"
                return {"state": self.state, "label": "POINT GUN AT CAMERA TO ARM",
                        "detail": "Make L shape (angle %.0f°) and point index barrel at the camera (z=%.2f)" % (feat["gun_angle"], feat["idx_z"]),
                        "event": None, "follow": None}

            self.cam_n = self.cam_n + 1 if feat["gun_cam"] else 0
            if self.cam_n >= 2:
                self.state = "GUN_ARMED"
                self.g_cand, self.g_n = None, 0
                return self._view(self.state, "Ready: point gun barrel sideways to sideflip", None, None,
                                  label_override="GUN ARMED (AT CAM)")

            allowed = ("LEFT", "RIGHT", "UP") if cfg.get("gun_up_backflip") else ("LEFT", "RIGHT")
            if self.state == "GUN_ARMED" and not feat["gun_cam"] and feat["gun_target"] in allowed:
                tgt = feat["gun_target"]
                if self._gun_streak(tgt) >= confirm:
                    ev = self._gun_event_for_target(tgt, cfg, wall)
                    self.state = "GUN_LATCHED"
                    self.last_action_label = ev["label"]
                    self.g_cand, self.g_n = None, 0
                    return self._view(self.state, "Motion detected! Point gun at camera to re-arm (or flat hand to exit)", ev, None,
                                      label_override=ev["label"])
                return self._view(self.state, "Side target %s (%d/%d)" % (tgt, self.g_n, confirm), None, None,
                                  label_override="POINTING " + tgt)

            if self.state == "GUN_LATCHED":
                return self._view(self.state, "Latched - point gun at camera to re-arm (or flat hand to exit)", None, None,
                                  label_override=self.last_action_label)
            self.g_cand, self.g_n = None, 0
            tgt = feat["gun_target"] or "rotate gun barrel sideways"
            return self._view(self.state, "Next: %s (L-angle %.0f°, z=%.2f)" % (tgt, feat["gun_angle"], feat["idx_z"]), None, None)

        self.reset()
        return {"state": "IDLE", "label": feat["family_label"], "detail": "", "event": None, "follow": None}

    def _gun_event_for_target(self, tgt, cfg, wall):
        swap = bool(cfg.get("swap_sideflip", False))
        if tgt == "UP":
            return self._push_event("flip", "BACKFLIP", "backflip", wall)
        if tgt == "LEFT":
            mode = "sideflip_right" if swap else "sideflip"
            return self._push_event("flip", "SIDE FLIP LEFT", mode, wall)
        mode = "sideflip" if swap else "sideflip_right"
        return self._push_event("flip", "SIDE FLIP RIGHT", mode, wall)

    def _view(self, state, detail, event, follow, label_override=None):
        labels = {
            "POINT_ACTIVE": self.last_action_label or "POINTING",
            "POINT_NEUTRAL": "POINT (AT CAM)",
            "POINT_TRACK": "POINTING INDEX",
            "GUN_ARMED": "GUN ARMED (AT CAM)",
            "GUN_LATCHED": self.last_action_label or "SIDE FLIP",
        }
        return {"state": state, "label": label_override or labels.get(state, state),
                "detail": detail, "event": event, "follow": follow}


class HandEngine:
    """Right-hand-only ROI landmark tracker (returns one hand's 3D xyz or none)."""

    HOLD_S = 0.22

    def __init__(self, log=lambda m: None):
        self.log = log
        self.det = None
        self.lnd = None
        self.det_in = None
        self.lnd_in = None
        self._cfg_key = None
        self.reset()

    def reset(self):
        self.prev_xyz = None
        self.misses = 0
        self.last_good = None
        self.last_good_t = 0.0
        self.last_center = None
        self.last_seen_t = 0.0

    def ensure_loaded(self, cfg):
        key = int(cfg["threads"])
        if self.det is not None and self._cfg_key == key:
            return
        ensure_models()
        if LITERT_VENDOR not in sys.path:
            sys.path.insert(0, LITERT_VENDOR)
        from ai_edge_litert import interpreter as litert
        self.log("gesture: loading LiteRT hand models (threads=%d)" % key)
        self.det = litert.Interpreter(model_path=_model_path("hand_detector.tflite"), num_threads=key)
        self.lnd = litert.Interpreter(model_path=_model_path("hand_landmarks_detector.tflite"), num_threads=key)
        self.det.allocate_tensors()
        self.lnd.allocate_tensors()
        self.det_in = self.det.get_input_details()[0]["index"]
        self.lnd_in = self.lnd.get_input_details()[0]["index"]
        self._cfg_key = key
        self.reset()

    def _warp_rgb(self, bgr, rect_norm, size):
        h_img, w_img = bgr.shape[:2]
        P = norm_to_px_mat(rect_norm, w_img, h_img)
        T = P @ np.array([[1.0 / size, 0.0, 0.0], [0.0, 1.0 / size, 0.0], [0.0, 0.0, 1.0]])
        crop = cv2.warpAffine(bgr, T[:2].astype(np.float32), (size, size),
                              flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        return rgb, P

    def detect_palms(self, bgr, min_score):
        h_img, w_img = bgr.shape[:2]
        side = float(max(w_img, h_img))
        rect = (0.5, 0.5, side / w_img, side / h_img, 0.0)
        rgb, P = self._warp_rgb(bgr, rect, 192)
        self.det.set_tensor(self.det_in, np.expand_dims(rgb, 0))
        self.det.invoke()
        raw_box, raw_score = None, None
        for o in self.det.get_output_details():
            val = self.det.get_tensor(o["index"])
            if val.shape[-1] == 18:
                raw_box = val[0]
            elif val.shape[-1] == 1:
                raw_score = val[0, :, 0]
        scores = 1.0 / (1.0 + np.exp(-np.clip(raw_score, -100.0, 100.0)))
        a = _anchors()
        xc = raw_box[:, 0] / 192.0 + a[:, 0]
        yc = raw_box[:, 1] / 192.0 + a[:, 1]
        w, h = raw_box[:, 2] / 192.0, raw_box[:, 3] / 192.0
        kps = raw_box[:, 4:].reshape(-1, 7, 2)
        kx = kps[:, :, 0] / 192.0 + a[:, 0:1]
        ky = kps[:, :, 1] / 192.0 + a[:, 1:2]
        dets = np.concatenate([
            np.stack([xc - w / 2, yc - h / 2, xc + w / 2, yc + h / 2], axis=-1),
            np.stack([kx, ky], axis=-1).reshape(-1, 14),
        ], axis=1)
        keep = scores >= min_score
        if not np.any(keep):
            return []
        results = []
        for vec, sc in nms_weighted(dets[keep], scores[keep], 0.3)[:8]:
            box_n, kp_n = vec[:4], vec[4:].reshape(7, 2)
            corners_t = np.array([
                [box_n[0], box_n[1], 1.0],
                [box_n[2], box_n[3], 1.0],
            ], np.float64)
            pts_px = (P @ corners_t.T).T
            xc_px, yc_px = (pts_px[0][0] + pts_px[1][0]) * 0.5, (pts_px[0][1] + pts_px[1][1]) * 0.5
            w_px, h_px = abs(pts_px[1][0] - pts_px[0][0]), abs(pts_px[1][1] - pts_px[0][1])
            kps_px = (np.hstack([kp_n, np.ones((7, 1))]) @ P.T)[:, :2]
            results.append((sc, (xc_px, yc_px, w_px, h_px), kps_px))
        return results

    def run_landmark(self, roi, bgr):
        rgb, P = self._warp_rgb(bgr, roi, 224)
        self.lnd.set_tensor(self.lnd_in, np.expand_dims(rgb, 0))
        self.lnd.invoke()
        vals = [self.lnd.get_tensor(o["index"])[0] for o in self.lnd.get_output_details()]
        raw = vals[0].reshape(21, 3)
        presence = float(vals[1][0])
        handed_raw = float(vals[2][0])
        lx, ly = raw[:, 0] / 224.0, raw[:, 1] / 224.0
        pts_px = (np.hstack([lx[:, None], ly[:, None], np.ones((21, 1))]) @ P.T)[:, :2]
        z_px = (raw[:, 2] / 224.0 / 0.4) * (roi[2] * bgr.shape[1])
        return np.hstack([pts_px, z_px[:, None]]), presence, handed_raw

    def _hand_dict(self, xyz, presence, right_score, tracked, holding=False):
        return {"xyz": xyz, "presence": presence, "right_score": right_score,
                "tracked": tracked, "holding": holding}

    def step(self, bgr, cfg):
        if self.det is None or cv2 is None:
            return [], 0.0, 0.0
        h_img, w_img = bgr.shape[:2]
        palm_ms, lm_ms = 0.0, 0.0

        if self.prev_xyz is not None:
            roi = roi_from_landmarks(self.prev_xyz, w_img, h_img)
            if roi is not None:
                t1 = time.monotonic()
                xyz, presence, handed_raw = self.run_landmark(roi, bgr)
                lm_ms = (time.monotonic() - t1) * 1000.0
                r_score = right_score_of(handed_raw, cfg["invert_handedness"])
                if presence >= cfg["min_presence"] and r_score >= cfg["min_right_exit"] and np.all(np.isfinite(xyz)):
                    sm = 0.55 * xyz + 0.45 * self.prev_xyz
                    self.prev_xyz = sm
                    self.misses = 0
                    self.last_center = np.mean(sm[[5, 9, 13, 17], :2], axis=0)
                    self.last_seen_t = time.monotonic()
                    out = self._hand_dict(sm, presence, r_score, True)
                    self.last_good = out
                    self.last_good_t = time.monotonic()
                    return [out], 0.0, lm_ms

        t0 = time.monotonic()
        palms = self.detect_palms(bgr, cfg["min_palm_score"])
        palm_ms = (time.monotonic() - t0) * 1000.0
        cands = []
        for p in palms[:5]:
            if p[1][2] < cfg["min_palm_px"] or p[1][3] < cfg["min_palm_px"]:
                continue
            roi = roi_from_palm(p, w_img, h_img)
            t1 = time.monotonic()
            xyz, presence, handed_raw = self.run_landmark(roi, bgr)
            lm_ms += (time.monotonic() - t1) * 1000.0
            if presence < cfg["min_presence"] or not np.all(np.isfinite(xyz)):
                continue
            r_score = right_score_of(handed_raw, cfg["invert_handedness"])
            center = np.mean(xyz[[5, 9, 13, 17], :2], axis=0)
            cands.append({"xyz": xyz, "presence": presence, "right_score": r_score,
                          "palm_score": p[0], "center_px": center})

        chosen = pick_right_hand(cands, cfg, time.monotonic(), self.last_center, self.last_seen_t)
        if chosen is not None:
            self.prev_xyz = chosen["xyz"].copy()
            self.misses = 0
            self.last_center = chosen["center_px"].copy()
            self.last_seen_t = time.monotonic()
            out = self._hand_dict(chosen["xyz"], chosen["presence"], chosen["right_score"], True)
            self.last_good = out
            self.last_good_t = time.monotonic()
            return [out], palm_ms, lm_ms

        self.misses += 1
        now = time.monotonic()
        if self.misses >= 3:
            self.prev_xyz = None
        if self.last_good and (now - self.last_good_t) < self.HOLD_S:
            hh = dict(self.last_good)
            hh["holding"] = True
            return [hh], palm_ms, lm_ms
        return [], palm_ms, lm_ms


def gen_palm_anchors():
    strides = (8, 16, 16, 16)
    min_s, max_s = 0.1484375, 0.75
    n = len(strides)

    def calc_scale(k):
        return min_s + (max_s - min_s) * k / (n - 1.0)

    anchors = []
    lid = 0
    while lid < n:
        last = lid
        n_anchors = 0
        while last < n and strides[last] == strides[lid]:
            n_anchors += 2
            last += 1
        stride = strides[lid]
        fh, fw = math.ceil(192.0 / stride), math.ceil(192.0 / stride)
        for y in range(fh):
            for x in range(fw):
                xc, yc = (x + 0.5) / fw, (y + 0.5) / fh
                for _ in range(n_anchors):
                    anchors.append((xc, yc, 1.0, 1.0))
        lid = last
    arr = np.array(anchors, np.float32)
    if arr.shape != (2016, 4):
        raise RuntimeError("unexpected palm anchor count: %s" % (arr.shape,))
    return arr


ANCHORS = None


def _anchors():
    global ANCHORS
    if ANCHORS is None:
        ANCHORS = gen_palm_anchors()
    return ANCHORS


def norm_to_px_mat(rect_norm, w_img, h_img):
    xc, yc, wn, hn, rot = rect_norm
    a, b = wn * w_img, hn * h_img
    e, f = xc * w_img, yc * h_img
    c, s = math.cos(rot), math.sin(rot)
    m = np.array([
        [a * c / w_img, -b * s / w_img, (-0.5 * a * c + 0.5 * b * s + e) / w_img],
        [a * s / h_img, b * c / h_img, (-0.5 * b * c - 0.5 * a * s + f) / h_img],
        [0.0, 0.0, 1.0],
    ], np.float64)
    return np.diag([w_img, h_img, 1.0]) @ m


def transform_rect_norm(rect_norm, w_img, h_img, scale_x, scale_y, shift_x, shift_y, square_long):
    xc, yc, wn, hn, rot = rect_norm
    if rot == 0.0:
        xc_n = xc + wn * shift_x
        yc_n = yc + hn * shift_y
    else:
        x_shift = (w_img * wn * shift_x * math.cos(rot) - h_img * hn * shift_y * math.sin(rot)) / w_img
        y_shift = (w_img * wn * shift_x * math.sin(rot) + h_img * hn * shift_y * math.cos(rot)) / h_img
        xc_n, yc_n = xc + x_shift, yc + y_shift
    if square_long:
        long_px = max(wn * w_img, hn * h_img)
        wn, hn = long_px / w_img, long_px / h_img
    return (xc_n, yc_n, wn * scale_x, hn * scale_y, rot)


def roi_from_palm(palm, w_img, h_img):
    _, (cx_px, cy_px, w_px, h_px), kps_px = palm
    xc, yc = cx_px / w_img, cy_px / h_img
    wn, hn = w_px / w_img, h_px / h_img
    x0, y0 = kps_px[0]
    x1, y1 = kps_px[2]
    rot = _norm_angle(math.pi / 2.0 - math.atan2(-(y1 - y0), x1 - x0))
    return transform_rect_norm((xc, yc, wn, hn, rot), w_img, h_img, 2.6, 2.6, 0.0, -0.5, True)


def roi_from_landmarks(xyz_px, w_img, h_img):
    pts = np.asarray(xyz_px, np.float64)[:21, :2]
    part = pts[TRACK_ROI_INDICES]
    x0, y0 = part[0]
    x1 = (0.5 * (part[4][0] + part[8][0]) + part[6][0]) * 0.5
    y1 = (0.5 * (part[4][1] + part[8][1]) + part[6][1]) * 0.5
    rot = _norm_angle(math.pi / 2.0 - math.atan2(-(y1 - y0), x1 - x0))
    rev = _norm_angle(-rot)

    cx_a, cy_a = (part[:, 0].min() + part[:, 0].max()) * 0.5, (part[:, 1].min() + part[:, 1].max()) * 0.5
    dx, dy = part[:, 0] - cx_a, part[:, 1] - cy_a
    c, s = math.cos(rev), math.sin(rev)
    rx, ry = dx * c - dy * s, dx * s + dy * c
    pcx, pcy = (rx.min() + rx.max()) * 0.5, (ry.min() + ry.max()) * 0.5

    cr, sr = math.cos(rot), math.sin(rot)
    cx_px = pcx * cr - pcy * sr + cx_a
    cy_px = pcx * sr + pcy * cr + cy_a
    w_px, h_px = float(rx.max() - rx.min()), float(ry.max() - ry.min())
    if w_px < 2.0 or h_px < 2.0:
        return None
    rect_n = (cx_px / w_img, cy_px / h_img, w_px / w_img, h_px / h_img, rot)
    return transform_rect_norm(rect_n, w_img, h_img, 2.0, 2.0, 0.0, -0.1, True)


def nms_weighted(dets, scores, iou_thresh=0.3):
    order = np.argsort(-scores)
    used = np.zeros(len(dets), bool)
    kept = []
    for seed in order:
        if used[seed]:
            continue
        used[seed] = True
        b = dets[seed, :4]
        overlap = []
        for j in order:
            if used[j]:
                continue
            c = dets[j, :4]
            x1, y1 = max(b[0], c[0]), max(b[1], c[1])
            x2, y2 = min(b[2], c[2]), min(b[3], c[3])
            inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
            area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
            area_c = max(0.0, c[2] - c[0]) * max(0.0, c[3] - c[1])
            iou = inter / (area_b + area_c - inter + 1e-9)
            if iou > iou_thresh:
                overlap.append(j)
                used[j] = True
        idx = np.array([seed] + overlap, dtype=int)
        w = scores[idx][:, None]
        kept.append(((dets[idx] * w).sum(axis=0) / w.sum(), float(scores[seed])))
    kept.sort(key=lambda kv: -kv[1])
    return kept


def ensure_models():
    os.makedirs(TFLITE_DIR, exist_ok=True)
    names = ("hand_detector.tflite", "hand_landmarks_detector.tflite")
    missing = [n for n in names if not os.path.isfile(os.path.join(TFLITE_DIR, n))]
    if missing:
        if not os.path.isfile(TASK_BUNDLE):
            raise RuntimeError("missing hand model bundle (%s)" % TASK_BUNDLE)
        with zipfile.ZipFile(TASK_BUNDLE) as z:
            for n in missing:
                tmp = os.path.join(TFLITE_DIR, n + ".part")
                with open(tmp, "wb") as f:
                    f.write(z.read(n))
                os.replace(tmp, os.path.join(TFLITE_DIR, n))
    for n in names:
        if not os.path.isfile(_model_path(n)):
            raise RuntimeError("missing model file (%s)" % _model_path(n))


LOOK_GAIT_MODES = frozenset(("lookup", "lookdown", "lookleft", "lookright", "lookul", "lookur", "lookll", "looklr"))
LOOK_SAFE_BASE_MODES = frozenset(("none", "init", "stanford")) | LOOK_GAIT_MODES


class LookController:
    """Executes single-index LOOK_* events via /v1/robot/gait (discrete hold gaits).

    Pure Python with injected http_fn/is_rl_fn/can_look_fn/clock/sleep_fn so unit tests need no robot.
    Latest-only event buffering (overwrites stale pending), one-shot per event key, safe auto-neutral
    on finger release that never cancels another gait/trick or a human's manual move.
    """

    def __init__(self, http_fn, is_rl_fn=None, can_look_fn=None, clock=None, sleep_fn=None):
        self.http_fn = http_fn
        self.is_rl_fn = is_rl_fn or (lambda: False)
        self.can_look_fn = can_look_fn or (lambda: (True, ""))
        self.clock = clock or time.monotonic
        self.sleep_fn = sleep_fn or time.sleep
        self.lock = threading.RLock()
        self.wake_ev = threading.Event()
        self.cfg = _clean_cfg({})
        self.tracking_on = False
        self.point_active = False
        self.last_point_t = 0.0
        self.pending = None  # dict event with 'mode', 'label', 'key', 'mono'
        self.last_exec_key = None
        self.owned_mode = None
        self.external_hold_until = 0.0
        self.last_mode_check_t = 0.0
        self.exec_count = 0
        self.phase = "off"
        self.reason = ""

    def set_cfg(self, cfg):
        with self.lock:
            self.cfg = _clean_cfg(cfg)

    def set_state(self, point_active, tracking_on, cfg):
        with self.lock:
            was_point = self.point_active
            self.point_active = bool(point_active)
            self.tracking_on = bool(tracking_on)
            self.cfg = _clean_cfg(cfg)
            now = self.clock()
            if point_active and not was_point:
                self.last_point_t = now
            elif point_active:
                self.last_point_t = now
        if point_active or tracking_on:
            self.wake_ev.set()

    def offer_event(self, ev):
        """Called by vision thread for a freshly emitted MotionFSM look event."""
        if not ev or ev.get("kind") != "look" or ev.get("mode") not in LOOK_GAIT_MODES:
            return
        with self.lock:
            self.pending = dict(ev, mono=self.clock(), key=(float(ev.get("time", 0.0)), str(ev["mode"])))
        self.wake_ev.set()

    def external_stop(self, why="web move"):
        """Human used web controls: drop pending, stop auto-neutralizing, hold briefly."""
        with self.lock:
            self.pending = None
            self.owned_mode = None
            self.external_hold_until = self.clock() + 1.5
            self.phase = "paused"
            self.reason = "external control: " + str(why)
        self.wake_ev.set()

    def clear_owned(self, stop_look=True):
        """Clean up on tracker stop (best effort; never cancels non-look gaits)."""
        with self.lock:
            self.pending = None
            owned = self.owned_mode
            self.owned_mode = None
            self.tracking_on = False
        if stop_look and owned:
            try:
                st, j = self.http_fn("GET", "/v1/robot/status", "")
                mode = str(j.get("mode", "")) if st == 200 else ""
                if mode in LOOK_GAIT_MODES:
                    self._post_gait("none")
            except Exception:
                pass
        self.wake_ev.set()

    def wake(self):
        self.wake_ev.set()

    def wait(self, timeout):
        self.wake_ev.wait(timeout)
        self.wake_ev.clear()

    def status(self):
        with self.lock:
            return {"phase": self.phase, "reason": self.reason, "owned_mode": self.owned_mode,
                    "tracking_on": self.tracking_on, "exec_count": self.exec_count,
                    "pending": (self.pending or {}).get("label")}

    def _post_gait(self, mode):
        return self.http_fn("POST", "/v1/robot/gait", json.dumps({"mode": mode}, separators=(",", ":")))

    def _still_wants_look(self, key):
        with self.lock:
            if not self.pending or self.pending["key"] != key:
                return False
            if not self.tracking_on or not self.cfg.get("look_execute"):
                return False
            if self.clock() < self.external_hold_until:
                return False
        return not self.is_rl_fn()

    def _ensure_standing(self, cfg):
        st, pwr = self.http_fn("GET", "/v1/robot/power", "")
        pstate = pwr.get("state") if st == 200 else None
        if pstate == "holding":
            return True, ""
        if not cfg.get("look_auto_wake", True):
            return False, "robot not standing (power state=%s)" % pstate
        self.phase, self.reason = "waking", "standing robot up for look"
        self.http_fn("POST", "/v1/robot/power", '{"action":"wake"}')
        t0 = self.clock()
        while self.clock() - t0 < 5.0:
            self.sleep_fn(0.2)
            if not self._still_wants_look(self.pending["key"] if self.pending else None):
                return False, "look canceled during wake"
            st, pwr = self.http_fn("GET", "/v1/robot/power", "")
            if st == 200 and pwr.get("state") == "holding":
                self.sleep_fn(0.25)
                return True, ""
        return False, "wake timed out for look"

    def run_once(self):
        now = self.clock()
        with self.lock:
            cfg = dict(self.cfg)
            tracking_on = self.tracking_on
            point_active = self.point_active
            last_point_t = self.last_point_t
            ev = dict(self.pending) if self.pending else None
            owned = self.owned_mode

        if not tracking_on:
            self.clear_owned(stop_look=True)
            self.phase, self.reason = "off", "tracker off"
            return

        if not cfg.get("look_execute"):
            if owned and not point_active:
                self.clear_owned(stop_look=True)
                with self.lock:
                    self.owned_mode = None
            self.phase, self.reason = "preview", "look motion OFF (events previewed only)"
            # Keep latest event briefly? No: when disabled drop so turning on doesn't replay old events.
            with self.lock:
                self.pending = None
            return

        # Execute pending look event if one is queued and fresh.
        if ev is not None:
            key = ev["key"]
            if key == self.last_exec_key:
                with self.lock:
                    self.pending = None
            elif now - ev["mono"] > float(cfg.get("look_event_ttl_s", 0.6)):
                with self.lock:
                    if self.pending and self.pending["key"] == key:
                        self.pending = None
                self.phase, self.reason = "expired", "dropped stale look event (%s)" % ev.get("label", "")
            elif now < self.external_hold_until:
                with self.lock:
                    self.pending = None
                self.phase, self.reason = "paused", "held after external control"
            elif self.is_rl_fn():
                # Keep briefly in case RL finishes inside TTL; check next tick.
                self.phase, self.reason = "blocked", "RL policy running"
            else:
                ok, why = self.can_look_fn()
                if ok:
                    st_mode, jm = self.http_fn("GET", "/v1/robot/status", "")
                    mode_now = str(jm.get("mode", "")) if st_mode == 200 else ""
                    if mode_now and mode_now not in LOOK_SAFE_BASE_MODES:
                        ok, why = False, "robot busy in mode %s" % mode_now
                if not ok:
                    self.phase, self.reason = "blocked", why or "blocked"
                    # Retry on next tick while inside TTL
                else:
                    ok_pw, why_pw = self._ensure_standing(cfg)
                    if ok_pw and self._still_wants_look(key):
                        st_g, jg = self._post_gait(ev["mode"])
                        if st_g == 200 and jg.get("ok", True) is not False:
                            with self.lock:
                                self.last_exec_key = key
                                self.owned_mode = ev["mode"]
                                if self.pending and self.pending["key"] == key:
                                    self.pending = None
                                self.exec_count += 1
                            self.phase, self.reason = "sent", "%s -> %s" % (ev.get("label", ""), ev["mode"])
                        else:
                            with self.lock:
                                if self.pending and self.pending["key"] == key:
                                    self.pending = None
                            self.phase = "error"
                            self.reason = "gait %s refused: %s" % (ev["mode"], str(jg.get("error") or jg.get("text") or st_g))
                    elif self._still_wants_look(key):
                        self.phase, self.reason = "waiting", why_pw

        if ev is None and not owned and now >= self.external_hold_until and self.phase != "waking":
            self.phase = "ready"
            self.reason = "point index in a direction to look"

        # Auto-neutral on finger release (only if current gait is still one of the look modes).
        with self.lock:
            owned = self.owned_mode
            last_point_t = self.last_point_t
            point_active = self.point_active
        if owned and not point_active and not cfg.get("look_hold_on_release"):
            reset_s = float(cfg.get("look_reset_s", 0.6))
            if now - last_point_t >= reset_s and now >= self.external_hold_until:
                try:
                    st_m, jm = self.http_fn("GET", "/v1/robot/status", "")
                    mode_now = str(jm.get("mode", "")) if st_m == 200 else ""
                    if mode_now in LOOK_GAIT_MODES:
                        st_g, jg = self._post_gait("none")
                        self.phase, self.reason = "reset", "index released -> look back to stand (mode none)" if st_g == 200 else "reset refused"
                    else:
                        self.phase, self.reason = "idle", "look ownership cleared (mode changed externally to %s)" % mode_now
                except Exception as e:
                    self.phase, self.reason = "idle", "reset error: %s" % e
                with self.lock:
                    if self.owned_mode == owned:
                        self.owned_mode = None
        elif owned and self.phase != "sent":
            self.phase, self.reason = "holding", "holding look %s" % owned


class FollowArmFSM:
    """Follow arming interlock: FIST (confirmed) -> OPEN PALM -> 3s countdown -> ACTIVE.

    kind argument (already freshness-filtered by caller):
      'fist'       fresh fist frame
      'open_palm'  fresh open-palm frame (valid hand span/presence for follow)
      'follow'     fresh follow-family frame (3-finger pose during sustain)
      'other'      fresh non-follow pose frame
      None         no fresh hand frame (hiccup / hand out of view)
    """

    def __init__(self, alpha=0.45):
        self.alpha = alpha
        self.last_now = None
        self.reset()

    def reset(self):
        self.state = "DISARMED"
        self.fist_held = 0.0
        self.palm_held = 0.0
        self.bad_t = 0.0
        self.state_t = 0.0
        self.roll0 = None
        self.sm_roll = None
        self.roll_win = []
        self.fist_lock = False
        self.fist_held_active = 0.0
        self.remaining = 0.0
        self.label = "ARM: show FIST"
        self.detail = "Close hand into FIST to start arming follow"

    def _enter_disarmed(self, label, detail, lock_fist=False):
        self.state = "DISARMED"
        self.fist_held = 0.0
        self.palm_held = 0.0
        self.bad_t = 0.0
        self.roll_win = []
        self.remaining = 0.0
        self.fist_held_active = 0.0
        if lock_fist:
            self.fist_lock = True
        self.label = label
        self.detail = detail

    def _out(self, want_drive):
        return {
            "state": self.state,
            "armed": self.state == "ACTIVE",
            "want_drive": bool(want_drive),
            "roll0": self.roll0,
            "sm_roll": self.sm_roll,
            "remaining": round(self.remaining, 2),
            "label": self.label,
            "detail": self.detail,
            "fist_lock": self.fist_lock,
            "fist_held": round(self.fist_held, 3),
            "palm_held": round(self.palm_held, 3),
        }

    def update(self, kind, roll, now, cfg):
        dt = 0.0 if self.last_now is None else max(0.0, min(0.25, now - self.last_now))
        self.last_now = now

        if kind is not None and roll is not None:
            if self.sm_roll is None:
                self.sm_roll = float(roll)
            else:
                self.sm_roll += self.alpha * wrap_deg(float(roll) - self.sm_roll)

        release_s = float(cfg.get("release_s", 0.45))
        cd_s = float(cfg.get("follow_arm_countdown_s", 3.0))

        if self.state == "DISARMED":
            self.remaining = 0.0
            if kind != "fist":
                self.fist_lock = False
            if self.fist_lock:
                self.label = "DISARMED - release FIST to reset"
                self.detail = "Fist disarmed follow; show a non-fist pose before re-arming"
                return self._out(False)

            if kind == "fist":
                self.fist_held += dt
                need = float(cfg.get("follow_arm_fist_hold_s", 0.3))
                if self.fist_held >= need:
                    self.state = "WAIT_PALM"
                    self.state_t = now
                    self.fist_held = 0.0
                    self.bad_t = 0.0
                    win_s = float(cfg.get("follow_arm_window_s", 6.0))
                    self.label = "FIST OK - show OPEN PALM"
                    self.detail = "Step 1 done. Open palm within %.0fs to start 3s timer" % win_s
                    return self._out(False)
                self.label = "ARM: FIST confirmed %.1f/%.1fs" % (self.fist_held, need)
                self.detail = "Hold fist briefly..."
                return self._out(False)

            self.fist_held = max(0.0, self.fist_held - 2.0 * dt)
            self.label = "FOLLOW DISARMED - show FIST"
            self.detail = "Sequence: FIST -> open palm -> 3s hold before moving"
            return self._out(False)

        if self.state == "WAIT_PALM":
            win_s = float(cfg.get("follow_arm_window_s", 6.0))
            if now - self.state_t > win_s:
                self._enter_disarmed("FIST step expired", "Show FIST again to restart arming")
                return self._out(False)
            if kind == "open_palm":
                self.state = "COUNTDOWN"
                self.state_t = now
                self.palm_held = 0.0
                self.bad_t = 0.0
                self.remaining = cd_s
                self.roll_win = [(now, self.sm_roll if self.sm_roll is not None else float(roll or 0.0))]
                self.label = "STARTING FOLLOW IN %.1fs" % cd_s
                self.detail = "Hold open palm through the 3 second countdown"
                return self._out(False)
            if kind == "fist":
                self.state_t = now  # keeping fist open refreshes window
                self.bad_t = 0.0
            elif kind is None:
                self.bad_t += dt
                if self.bad_t > 0.8:
                    self._enter_disarmed("FIST step lost", "Hand lost before open palm - show FIST again")
                    return self._out(False)
            self.remaining = 0.0
            self.label = "WAITING FOR OPEN PALM"
            self.detail = "Fist confirmed - open into OPEN PALM to start 3s countdown"
            return self._out(False)

        if self.state == "COUNTDOWN":
            if kind == "fist":
                self._enter_disarmed("COUNTDOWN CANCELED (fist)", "Closed to fist during countdown - show FIST to re-arm")
                return self._out(False)
            if kind in ("open_palm", "follow"):
                self.palm_held += min(dt, 0.2)
                self.bad_t = 0.0
                self.roll_win.append((now, self.sm_roll if self.sm_roll is not None else float(roll or 0.0)))
                self.roll_win = [s for s in self.roll_win if s[0] >= now - 0.4]
            else:
                self.bad_t += dt
                if self.bad_t > release_s:
                    self._enter_disarmed("COUNTDOWN ABORTED", "Open palm dropped during countdown - show FIST again")
                    return self._out(False)

            self.remaining = max(0.0, cd_s - self.palm_held)
            if self.palm_held >= cd_s - 1e-9:
                if self.roll_win:
                    angs = [math.radians(s[1]) for s in self.roll_win]
                    r0 = wrap_deg(math.degrees(math.atan2(sum(math.sin(a) for a in angs), sum(math.cos(a) for a in angs))))
                else:
                    r0 = self.sm_roll if self.sm_roll is not None else float(roll or 0.0)
                self.roll0 = r0
                self.state = "ACTIVE"
                self.remaining = 0.0
                self.bad_t = 0.0
                self.fist_held_active = 0.0
                self.label = "FOLLOW ACTIVE (armed)"
                self.detail = "Armed - universal strafe + steer + size follow active"
                return self._out(True)

            self.label = "STARTING FOLLOW IN %.1fs" % max(0.1, self.remaining)
            self.detail = "Keep open palm up... starting in %.1f s" % self.remaining
            return self._out(False)

        # ACTIVE
        if kind == "fist":
            self.fist_held_active += min(dt, 0.2)
            if self.fist_held_active >= 0.25:
                self._enter_disarmed("DISARMED by FIST", "Follow disarmed - release fist before re-arming", lock_fist=True)
                return self._out(False)
            self.label = "STOP (fist closing)..."
            self.detail = "Closing fist disarms follow"
            return self._out(False)

        self.fist_held_active = 0.0
        if kind in ("open_palm", "follow"):
            self.bad_t = 0.0
            self.label = "FOLLOW ACTIVE (armed)"
            self.detail = "Universal follow running (position strafe + size speed + roll turn)"
            return self._out(True)

        self.bad_t += min(dt, 0.25)
        lost_lim = float(cfg.get("follow_disarm_lost_s", 0.8))
        if self.bad_t > lost_lim:
            self._enter_disarmed("DISARMED (hand lost)", "Hand/pose absent too long - show FIST to re-arm")
            return self._out(False)

        self.label = "PAUSED (tracking hand)"
        self.detail = "Velocity stopped; disarms if lost > %.1fs" % lost_lim
        return self._out(False)


class GesturePreview:
    def __init__(self, cam, link, log):
        self.cam = cam
        self.link = link
        self.log = log or (lambda m: None)
        self.cfg = self._load_cfg()
        self._on = False
        self._thread = None
        self._lock = threading.Lock()
        self.engine = HandEngine(self.log)
        self.fsm = MotionFSM()
        self.prev_ext = {}
        self.prev_ema = None
        self.last_feat_t = 0.0
        self.follow_pose_since = None
        self.follow_clear_since = None
        self.tilt_tracker = TiltNeutralTracker()
        self.arm_fsm = FollowArmFSM()
        self.size_ema = {}
        self.univ_ema = {}
        self._snap = None
        self.actuator = FollowActuator(self._http_robot, self._rl_running, self._stop_face_tracker)
        self._act_stop = threading.Event()
        self._act_thread = threading.Thread(target=self._act_loop, name="follow-act", daemon=True)
        self._act_thread.start()
        self.look_ctrl = LookController(self._http_robot, self._rl_running, self._look_can_exec)
        self._look_thread = threading.Thread(target=self._look_loop, name="look-exec", daemon=True)
        self._look_thread.start()
        self.state = {
            "on": False, "hand": False, "holding": False, "family": "none", "label": "NO RIGHT HAND",
            "detail": "", "fsm_state": "IDLE", "event_count": 0, "events": [], "follow": None,
            "follow_mode": self.cfg["follow_mode"], "tilt": {},
            "arm": {"state": "DISARMED", "label": "FOLLOW DISARMED - show FIST", "remaining": 0.0,
                    "cd_total": self.cfg["follow_arm_countdown_s"], "progress": 0.0, "armed": False},
            "follow_execute": self.cfg["follow_execute"], "follow_drive": self.actuator.status(),
            "look_execute": self.cfg["look_execute"], "look": self.look_ctrl.status(),
            "gun_angle": 0.0, "gun_min": self.cfg["gun_angle_min"], "gun_max": self.cfg["gun_angle_max"],
            "thumb_ext": False, "thumb_score": 0.0, "idx_z": 0.0, "presence": 0.0, "right_score": 0.0,
            "right_hand_only": True, "ext": {}, "ext_scores": {}, "fps": 0.0, "cam_fps": 0.0, "ms": 0.0,
            "palm_ms": 0.0, "lm_ms": 0.0, "track_frames": 0, "lost_events": 0,
            "engine": "ai-edge-litert/XNNPACK (LiteRT, position follow + view-only point/gun, right-hand)",
            "error": "", "resolution": [640, 480], "config": self.cfg,
        }
        self._draw_err_t = 0.0
        cam.overlays.append(self._draw_safe)

    def _http_robot(self, method, uri, body_str=""):
        st, _, txt = self.link.http(method, uri, body_str or "")
        try:
            j = json.loads(txt) if txt else {}
        except ValueError:
            j = {"text": txt}
        return st, (j if isinstance(j, dict) else {"value": j})

    def _rl_running(self):
        try:
            import policy_net
            return bool(policy_net.running())
        except Exception:
            return False

    def _stop_face_tracker(self):
        try:
            import face_track
            face_track.stop_for_move("gesture follow")
        except Exception:
            pass

    def _look_can_exec(self):
        if self.actuator.status().get("driving"):
            return False, "follow actuator driving"
        return True, ""

    def _look_loop(self):
        while not self._act_stop.is_set():
            try:
                self.look_ctrl.run_once()
            except Exception as e:
                self.log("gesture: look controller error: %s" % e)
            self.look_ctrl.wait(0.08)

    def _act_loop(self):
        while not self._act_stop.is_set():
            try:
                self.actuator.run_once()
            except Exception as e:
                self.log("gesture: follow actuator error: %s" % e)
            self.actuator.wait(0.1)

    def on_external_move(self, why):
        self.arm_fsm.reset()
        self.actuator.external_stop(why or "web control")
        self.look_ctrl.external_stop(why or "web control")

    def _load_cfg(self):
        try:
            with open(SETTINGS) as f:
                return _clean_cfg(json.load(f))
        except (OSError, ValueError):
            return dict(DEFAULTS)

    def _save_cfg(self):
        try:
            tmp = SETTINGS + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.cfg, f, indent=1)
            os.replace(tmp, SETTINGS)
        except OSError as e:
            self.log("gesture: settings not saved: %s" % e)

    def set(self, changes):
        body = changes if isinstance(changes, dict) else {}
        new_cfg = dict(self.cfg)
        for k in DEFAULTS:
            if k in body:
                new_cfg[k] = body[k]
        if body.get("calibrate_span"):
            with self._lock:
                snap = self._snap
            if snap and snap[0]:
                xyz = snap[0][0]["xyz"]
                span = float(np.hypot(xyz[5][0] - xyz[17][0], xyz[5][1] - xyz[17][1]))
                if span > 5.0:
                    new_cfg["target_span_px"] = round(span, 1)
        prev_mode = self.cfg.get("follow_mode")
        prev_arm_on = bool(self.cfg.get("follow_arm_enabled", True))
        self.cfg = _clean_cfg(new_cfg)
        if body.get("reset_arm") or (self.cfg["follow_mode"] != prev_mode):
            self.arm_fsm.reset()
        if "follow_arm_enabled" in body and bool(self.cfg["follow_arm_enabled"]) != prev_arm_on:
            self.arm_fsm.reset()
        if "follow_execute" in body and not self.cfg["follow_execute"]:
            self.arm_fsm.reset()
        if "look_execute" in body and not self.cfg["look_execute"]:
            self.look_ctrl.clear_owned(stop_look=True)
        if self.cfg["follow_mode"] != prev_mode:
            self.tilt_tracker.reset()
            self.size_ema = {}
        self.univ_ema = {}
        self._save_cfg()
        if body.get("clear_events"):
            self.fsm.events = []
        if "on" in body:
            if body["on"]:
                self.start()
            else:
                self.stop("off")
        self.state["config"] = dict(self.cfg)
        self.state["follow_execute"] = self.cfg["follow_execute"]
        self.state["look_execute"] = self.cfg["look_execute"]
        self.state["follow_mode"] = self.cfg["follow_mode"]
        self.state["gun_min"] = self.cfg["gun_angle_min"]
        self.state["gun_max"] = self.cfg["gun_angle_max"]

    def start(self):
        if self._on and self._thread and self._thread.is_alive():
            return
        self._on = True
        self.state.update(on=True, error="")
        self._thread = threading.Thread(target=self._run, name="gesture", daemon=True)
        self._thread.start()

    def stop(self, why="off"):
        self._on = False
        self.state.update(on=False, hand=False, label="OFF", fsm_state="IDLE")
        self.fsm.reset()
        self.arm_fsm.reset()
        self.tilt_tracker.reset()
        self.look_ctrl.clear_owned(stop_look=True)
        self.size_ema = {}
        self.univ_ema = {}
        self.actuator.set_intent(False, 0.0, 0.0, False, False, self.cfg, "tracker off")
        self.actuator.wake()
        with self._lock:
            self._snap = None

    def _run(self):
        st = self.state
        try:
            self.engine.ensure_loaded(self.cfg)
            self.engine.reset()
        except Exception as e:
            st.update(error="%s: %s" % (type(e).__name__, e), on=False)
            self._on = False
            self.log("gesture: engine failed: %s" % e)
            return

        self.log("gesture: tracking started (position follow supported, right hand)")
        seq = -1
        times = []
        last_had_hand = False
        while self._on:
            t_step = time.monotonic()
            try:
                self.cam.want()
                new_seq, frame = self.cam.frame_newer(seq, 1.0)
                if not self._on:
                    break
                if frame is None or new_seq == seq:
                    seq = new_seq
                    continue
                seq = new_seq
                cfg = dict(self.cfg)
                if int(cfg["threads"]) != self.engine._cfg_key:
                    self.engine.ensure_loaded(cfg)
                t0 = time.monotonic()
                hands, palm_ms, lm_ms = self.engine.step(frame, cfg)
                h_img, w_img = frame.shape[:2]
                now = time.monotonic()

                if hands:
                    h0 = hands[0]
                    if now - self.last_feat_t > 0.6:
                        self.prev_ext, self.prev_ema = {}, None
                    feat = compute_features(h0["xyz"], self.prev_ext, self.prev_ema, cfg)
                    self.prev_ext, self.prev_ema = feat["ext"], feat["ema_scores"]
                    self.last_feat_t = now
                    view = self.fsm.update(feat, now, cfg, w_img, h_img)
                else:
                    h0 = None
                    feat = None
                    view = self.fsm.update(None, now, cfg, w_img, h_img)
                    self.prev_ext, self.prev_ema = {}, None
                # Wire single-index look events to LookController (independent of follow arming).
                ev_l = view.get("event")
                if ev_l and ev_l.get("kind") == "look":
                    self.look_ctrl.offer_event(ev_l)
                point_now = bool(hands and feat is not None and not hands[0].get("holding", False)
                                 and feat["family"] == "single")
                self.look_ctrl.set_state(point_now, self._on, cfg)
                total_ms = (time.monotonic() - t0) * 1000.0
            except Exception as e:
                st["error"] = "%s: %s" % (type(e).__name__, e)
                self.log("gesture: loop error: %s" % e)
                self.actuator.set_intent(False, 0.0, 0.0, False, False, self.cfg, "vision error")
                self.actuator.wake()
                time.sleep(0.5)
                continue

            follow_fams = ("follow_palm", "follow_3") if cfg.get("follow_three", True) else ("follow_palm",)
            follow_fam = bool(feat and feat["family"] in follow_fams)
            fresh = bool(h0 and not h0.get("holding", False))
            span_ok = bool(follow_fam and feat["span_px"] >= cfg["min_follow_span_px"])
            pres_ok = bool(h0 and h0["presence"] >= max(cfg["min_presence"], 0.55))
            basic_ok = bool(follow_fam and fresh and span_ok and pres_ok)

            if basic_ok:
                if self.follow_pose_since is None:
                    self.follow_pose_since = now
                self.follow_clear_since = None
            else:
                self.follow_pose_since = None
                if self.follow_clear_since is None:
                    self.follow_clear_since = now

            pose_clear = self.follow_clear_since is not None and (now - self.follow_clear_since >= cfg["release_s"])
            tilt_info = {}
            roll_c = compute_tilt(h0["xyz"])[0] if (h0 and feat is not None) else 0.0
            cd_total = float(cfg.get("follow_arm_countdown_s", 3.0))

            if cfg.get("follow_arm_enabled", True):
                if not fresh or not feat:
                    pose_kind = None
                elif feat["family"] == "fist":
                    pose_kind = "fist"
                elif feat["family"] == "follow_palm" and basic_ok:
                    pose_kind = "open_palm"
                elif follow_fam and basic_ok:
                    pose_kind = "follow"
                else:
                    pose_kind = "other"

                arm_out = self.arm_fsm.update(pose_kind, roll_c, now, cfg)
                ast = arm_out["state"]
                if ast == "COUNTDOWN":
                    arm_prog = min(1.0, max(0.0, arm_out["palm_held"] / cd_total if cd_total > 0 else 1.0))
                elif ast == "ACTIVE":
                    arm_prog = 1.0
                else:
                    arm_prog = 0.0
                arm_info = dict(arm_out, cd_total=cd_total, progress=round(arm_prog, 3))

                # Tracking, pose labels and follow preview always run regardless of arming state.
                if basic_ok:
                    roll_use = arm_out["sm_roll"] if arm_out["sm_roll"] is not None else roll_c
                    r0 = arm_out["roll0"] if arm_out["roll0"] is not None else roll_use
                    preview_cmd = universal_command(feat["center_px"], roll_use, r0, feat["span_px"], w_img, h_img, cfg, self.univ_ema)
                    view["follow"] = preview_cmd
                    cmd = preview_cmd
                else:
                    if ast != "ACTIVE":
                        self.univ_ema = {}
                    view["follow"] = {"f": 0.0, "s": 0.0, "t": 0.0}
                    cmd = {"f": 0.0, "s": 0.0, "t": 0.0}
                # Arming gates ONLY robot motion (want_drive to actuator); never gates hand tracking.
                want_drive = bool(ast == "ACTIVE" and arm_out["want_drive"] and basic_ok)
                why = arm_out["label"]
            else:
                self.arm_fsm.reset()
                arm_info = {"state": "BYPASS", "label": "Arming disabled (pose hold)", "remaining": 0.0,
                            "cd_total": cd_total, "progress": 1.0 if basic_ok else 0.0, "armed": basic_ok, "want_drive": basic_ok}
                ready_n, r0, _, _ = self.tilt_tracker.update(roll_c, 0.0, now, basic_ok, cfg["follow_enter_s"])
                if ready_n and basic_ok:
                    roll_use = self.tilt_tracker.sm_roll if self.tilt_tracker.sm_roll is not None else roll_c
                    cmd = universal_command(feat["center_px"], roll_use, r0, feat["span_px"], w_img, h_img, cfg, self.univ_ema)
                    want_drive = True
                    why = "arming bypass active"
                else:
                    want_drive, cmd, why = False, {"f": 0.0, "s": 0.0, "t": 0.0}, "hold follow pose"
                view["follow"] = cmd

            self.actuator.set_intent(want_drive, cmd["f"], cmd["s"], pose_clear, self._on, cfg, why, t=cmd.get("t", 0.0))

            try:
                had_hand = bool(hands)
                lost = last_had_hand and not had_hand
                last_had_hand = had_hand
                times.append(now)
                times = [t for t in times if now - t < 2.0]
                win_fps = round((len(times) - 1) / (now - times[0]), 1) if len(times) > 1 and now > times[0] else 0.0
                cam_fps = float(self.cam.status().get("fps", 0.0) or 0.0)
                with self._lock:
                    self._snap = (hands, feat, now)

                if not tilt_info:
                    tilt_info = {"ready": arm_info.get("armed", False), "active": want_drive,
                                 "prog": round(arm_info.get("progress", 0.0) * float(cfg.get("follow_arm_countdown_s", 3.0)), 2),
                                 "roll0": arm_info.get("roll0"), "span_px": round(feat["span_px"], 1) if feat else 0.0,
                                 "target_span_px": cfg["target_span_px"]}
                base = dict(
                    arm=arm_info, tilt=tilt_info, look=self.look_ctrl.status(),
                    label=view["label"], detail=view["detail"], fsm_state=view["state"],
                    event_count=len(self.fsm.events), events=list(self.fsm.events[-8:]),
                    follow=view["follow"], fps=win_fps, cam_fps=cam_fps, ms=round(total_ms, 1),
                    palm_ms=round(palm_ms, 1), lm_ms=round(lm_ms, 1),
                    lost_events=st["lost_events"] + (1 if lost else 0), error="",
                    resolution=[int(w_img), int(h_img)],
                )
                if hands and feat is not None:
                    st.update(
                        hand=True, holding=bool(h0.get("holding", False)), family=feat["family"],
                        gun_angle=round(feat["gun_angle"], 1), thumb_ext=feat["thumb_ext"],
                        thumb_score=feat["thumb_score"], idx_z=round(feat["idx_z"], 3),
                        presence=round(h0["presence"], 3), right_score=round(h0["right_score"], 3),
                        ext=feat["ext"], ext_scores=feat["ext_scores"],
                        track_frames=st["track_frames"] + (1 if h0.get("tracked") else 0), **base
                    )
                else:
                    st.update(
                        hand=False, holding=False, family="none", gun_angle=0.0, thumb_ext=False,
                        thumb_score=0.0, idx_z=0.0, presence=0.0, right_score=0.0, ext={}, ext_scores={}, **base
                    )
            except Exception as e:
                st["error"] = "state update: %s" % e
                now_e = time.monotonic()
                if now_e - getattr(self, "_state_err_log_t", 0.0) > 5.0:
                    self._state_err_log_t = now_e
                    self.log("gesture: state update error (loop kept alive): %r" % e)
                    try:
                        import traceback
                        self.log(traceback.format_exc(limit=4))
                    except Exception:
                        pass
                time.sleep(0.05)
        self.actuator.set_intent(False, 0.0, 0.0, False, False, self.cfg, "tracker loop ended")
        self.actuator.wake()
        with self._lock:
            self._snap = None

    def _draw(self, frame):
        if not self._on:
            return
        st = self.state
        with self._lock:
            snap = self._snap
        h, w = frame.shape[:2]
        bh = 92
        y0 = max(0, h - bh)
        if snap and time.monotonic() - snap[2] < 0.45:
            hands, feat_now, _ = snap
            for hd in hands:
                pts = hd["xyz"][:, :2]
                holding = hd.get("holding", False)
                bone_col = (90, 190, 110) if holding else (0, 235, 120)
                for a, b in CONNECTIONS:
                    p1 = (int(round(pts[a][0])), int(round(pts[a][1])))
                    p2 = (int(round(pts[b][0])), int(round(pts[b][1])))
                    cv2.line(frame, p1, p2, bone_col, 2, cv2.LINE_AA)
                for idx in (2, 4):
                    on = bool(feat_now and feat_now["ext"]["thumb"])
                    col = (0, 255, 100) if on else (130, 130, 150)
                    if idx == 4 and feat_now and feat_now["family"] == "gun":
                        col = (0, 255, 255)
                    cv2.circle(frame, (int(round(pts[idx][0])), int(round(pts[idx][1]))), 6, col, -1, cv2.LINE_AA)
                    cv2.circle(frame, (int(round(pts[idx][0])), int(round(pts[idx][1]))), 6, (20, 20, 20), 1, cv2.LINE_AA)
                for name, (mcp, _, _, tip) in FINGERS.items():
                    ext = feat_now["ext"][name] if feat_now else False
                    col = (0, 255, 100) if ext else (130, 130, 150)
                    if holding:
                        col = (120, 180, 140) if ext else (100, 100, 115)
                    p1 = (int(round(pts[mcp][0])), int(round(pts[mcp][1])))
                    p2 = (int(round(pts[tip][0])), int(round(pts[tip][1])))
                    cv2.circle(frame, p1, 4, (255, 180, 60), -1, cv2.LINE_AA)
                    cv2.circle(frame, p2, 6, col, -1, cv2.LINE_AA)
                    cv2.circle(frame, p2, 6, (20, 20, 20), 1, cv2.LINE_AA)
                wrist = (int(round(pts[0][0])), int(round(pts[0][1])))
                cv2.circle(frame, wrist, 6, (255, 255, 255), -1, cv2.LINE_AA)

                if feat_now:
                    fam = feat_now["family"]
                    if fam == "gun":
                        cv2.line(frame, (int(round(pts[4][0])), int(round(pts[4][1]))),
                                 (int(round(pts[5][0])), int(round(pts[5][1]))), (255, 220, 0), 1, cv2.LINE_AA)
                    if fam in ("single", "gun") and not feat_now["idx_cam"] and math.hypot(pts[8][0] - pts[5][0], pts[8][1] - pts[5][1]) > 12.0:
                        p5, p8 = pts[5], pts[8]
                        dx, dy = p8[0] - p5[0], p8[1] - p5[1]
                        p_end = (int(round(p8[0] + dx * 1.2)), int(round(p8[1] + dy * 1.2)))
                        cv2.arrowedLine(frame, (int(round(p5[0])), int(round(p5[1]))), p_end,
                                        (0, 255, 255), 3, cv2.LINE_AA, tipLength=0.22)
                    elif fam in ("single", "gun"):
                        p8 = (int(round(pts[8][0])), int(round(pts[8][1])))
                        cv2.circle(frame, p8, 13, (0, 255, 255), 2, cv2.LINE_AA)
                    if st.get("follow") and fam in ("follow_palm", "follow_3"):
                        c = feat_now["center_px"]
                        cx, cy = int(round(c[0])), int(round(c[1]))
                        cv2.circle(frame, (w // 2, h // 2), 10, (255, 255, 255), 2, cv2.LINE_AA)
                        cv2.line(frame, (w // 2, h // 2), (cx, cy), (255, 220, 0), 3, cv2.LINE_AA)
                        cv2.circle(frame, (cx, cy), 9, (255, 220, 0), -1, cv2.LINE_AA)
                        cv2.circle(frame, (w // 2, h // 2), max(8, int(self.cfg["target_span_px"] / 2.0)), (0, 220, 180), 1, cv2.LINE_AA)
                        cdb = float(self.cfg.get("follow_center_db", 0.08))
                        for gx in (int((0.5 - cdb) * w), int((0.5 + cdb) * w)):
                            if 0 <= gx < w:
                                cv2.line(frame, (gx, 8), (gx, y0 - 4), (90, 150, 120), 1, cv2.LINE_AA)
                        if st.get("follow"):
                            jx, jy = w - 62, y0 - 42
                            cv2.circle(frame, (jx, jy), 32, (0, 200, 220), 2, cv2.LINE_AA)
                            cv2.line(frame, (jx - 32, jy), (jx + 32, jy), (0, 130, 150), 1, cv2.LINE_AA)
                            cv2.line(frame, (jx, jy - 32), (jx, jy + 32), (0, 130, 150), 1, cv2.LINE_AA)
                            tv = st["follow"].get("t", 0.0) / max(0.1, self.cfg.get("tilt_t_max", 0.5))
                            fv = st["follow"].get("f", 0.0) / max(0.1, self.cfg.get("tilt_f_fwd", 0.36))
                            dot = (int(round(jx + tv * 24)), int(round(jy - fv * 24)))
                            cv2.circle(frame, dot, 7, (0, 255, 220), -1, cv2.LINE_AA)

        # Top arming status strip + big countdown during 3s countdown
        arm = st.get("arm") or {}
        if self.cfg.get("follow_arm_enabled", True) and arm:
            astate = arm.get("state", "DISARMED")
            top_labels = {
                "DISARMED": ("TRACKING ON | Motion disarmed (fist->palm arms)" if not arm.get("fist_lock") else "TRACKING ON | Release fist"),
                "WAIT_PALM": "TRACKING ON | Motion arm 1/2: FIST OK -> open palm",
                "COUNTDOWN": "TRACKING ON | Motion arm countdown (hold palm)",
                "ACTIVE": "TRACKING ON | Motion ARMED (fist or drop hand stops)",
            }
            top_txt = top_labels.get(astate, "ARM: " + astate)
            tcol = (80, 255, 120) if astate == "ACTIVE" else ((0, 230, 255) if astate == "COUNTDOWN" else (200, 220, 255))
            strip = frame[0:34, :].copy()
            cv2.rectangle(strip, (0, 0), (w, 34), (0, 0, 0), -1)
            frame[0:34, :] = cv2.addWeighted(strip, 0.35, frame[0:34, :], 0.65, 0)
            cv2.putText(frame, top_txt[:56], (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5, tcol, 2, cv2.LINE_AA)
            if astate == "COUNTDOWN":
                rem = float(arm.get("remaining", 0.0))
                big = "%.1f" % max(0.0, rem)
                bx, by = int(w / 2) - 75, int(h / 2) + 25
                cv2.putText(frame, big, (bx, by), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (0, 0, 0), 9, cv2.LINE_AA)
                cv2.putText(frame, big, (bx, by), cv2.FONT_HERSHEY_SIMPLEX, 2.4, (0, 230, 255), 4, cv2.LINE_AA)
                cv2.putText(frame, "HOLD OPEN PALM", (int(w / 2) - 110, by - 65), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
                ctot = max(0.1, float(arm.get("cd_total", 3.0)))
                frac = max(0.0, min(1.0, 1.0 - rem / ctot))
                bw_px = int((w - 24) * frac)
                cv2.rectangle(frame, (12, y0 - 12), (w - 12, y0 - 2), (60, 60, 60), -1)
                cv2.rectangle(frame, (12, y0 - 12), (12 + bw_px, y0 - 2), (0, 230, 255), -1)

        banner_text = st["label"]
        fd = self.actuator.status()
        if st["family"] in ("follow_palm", "follow_3") and fd.get("driving"):
            banner_text = "UNIV f=%+.2f s=%+.2f t=%+.2f" % (fd.get("sent_f", 0.0), fd.get("sent_s", 0.0), fd.get("sent_t", 0.0))
        elif st["holding"]:
            banner_text = "~ " + banner_text
        sub = "proc %.1f | cam %.1f | %dms | R %.2f | pres %.2f" % (
            st["fps"], st.get("cam_fps", 0.0), int(st["ms"]), st.get("right_score", 0.0), st["presence"])
        ext = st["ext"]
        order = (("thumb", "T"), ("index", "I"), ("middle", "M"), ("ring", "R"), ("pinky", "P"))

        context = ""
        if st.get("follow") and st["family"] in ("follow_palm", "follow_3"):
            context = "f%.2f s%.2f t%.2f" % (st["follow"].get("f", 0.0), st["follow"].get("s", 0.0), st["follow"].get("t", 0.0))
        elif st["family"] in ("single", "gun") or st["thumb_ext"]:
            context = "L %.0f z %.2f" % (st["gun_angle"], st["idx_z"])

        overlay = frame.copy()
        cv2.rectangle(overlay, (0, y0), (w, h), (0, 0, 0), -1)
        frame[:] = cv2.addWeighted(overlay, 0.68, frame, 0.32, 0)
        col = (0, 255, 200) if st["hand"] else (120, 220, 255)
        if fd.get("driving"):
            col = (60, 255, 90)
        cv2.putText(frame, banner_text[:38], (12, y0 + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.72, col, 2, cv2.LINE_AA)
        cv2.putText(frame, sub, (12, y0 + 55), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (235, 235, 235), 1, cv2.LINE_AA)
        x0 = 12
        for key, short in order:
            on = bool(ext.get(key, False))
            cv2.rectangle(frame, (x0, y0 + 64), (x0 + 34, y0 + 85), (30, 185, 70) if on else (55, 55, 65), -1)
            cv2.putText(frame, short, (x0 + 12, y0 + 80), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1, cv2.LINE_AA)
            x0 += 42
        if context:
            cv2.putText(frame, context, (x0 + 6, y0 + 82), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 230, 120), 1, cv2.LINE_AA)

    def _draw_safe(self, frame):
        try:
            self._draw(frame)
        except Exception as e:
            now = time.monotonic()
            if now - self._draw_err_t > 5.0:
                self._draw_err_t = now
                self.log("gesture: overlay draw error: %r" % e)

    def status(self):
        s = dict(self.state)
        s["thread_alive"] = bool(self._thread and self._thread.is_alive())
        s["ext"] = dict(self.state["ext"])
        s["ext_scores"] = dict(self.state["ext_scores"])
        s["config"] = dict(self.cfg)
        s["follow_execute"] = self.cfg["follow_execute"]
        s["follow_drive"] = self.actuator.status()
        s["look"] = self.look_ctrl.status()
        s["look_execute"] = self.cfg["look_execute"]
        return s


PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Universal Follow Controller + Deadzones</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; font-family: system-ui, sans-serif; background: #121518; color: #eef3f5; }
  header { padding: 12px 18px; background: #1b2228; display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  h1 { font-size: 18px; margin: 0; }
  .badge { background: #134b43; color: #5df2d0; padding: 4px 10px; border-radius: 999px; font-size: 12px; }
  main { display: grid; grid-template-columns: minmax(0, 1fr) 385px; gap: 16px; padding: 16px; }
  @media (max-width: 980px) { main { grid-template-columns: 1fr; } }
  .card { background: #1b2228; border-radius: 12px; padding: 14px; }
  img#stream { width: 100%; border-radius: 10px; background: #000; display: block; }
  #pose { font-size: 24px; font-weight: 800; margin: 6px 0 4px; color: #5df2d0; line-height: 1.15; }
  #detail { font-size: 13px; color: #ffd166; min-height: 32px; margin-bottom: 8px; line-height: 1.35; }
  #fdrive { font-size: 13px; border-radius: 8px; padding: 9px; margin-top: 10px; background: #13181c; line-height: 1.45; }
  #fdrive.on { background: #123d27; color: #7dffab; }
  #fdrive.off { color: #b8c4ce; }
  #tiltbox { font-size: 12px; background: #13181c; border-radius: 8px; padding: 9px; margin-top: 8px; line-height: 1.5; color: #cfe8ff; }
  .fingers { display: grid; grid-template-columns: repeat(5, 1fr); gap: 5px; margin: 10px 0; }
  .finger { text-align: center; padding: 7px 1px; border-radius: 8px; background: #2b333b; font-weight: 700; font-size: 11px; }
  .finger small { display: block; font-weight: 400; font-size: 10px; color: #c7d0d8; margin-top: 2px; }
  .finger.on { background: #1c7c4c; color: #fff; }
  .stats { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 12px; margin-top: 10px; }
  .stat { background: #13181c; border-radius: 8px; padding: 8px; }
  .stat b { display: block; font-size: 16px; margin-top: 2px; }
  button { font-size: 13px; padding: 8px 10px; border: 0; border-radius: 8px; cursor: pointer; font-weight: 600; }
  button.go { background: #14907F; color: white; }
  button.stop { background: #3a424b; color: white; }
  button.cal { background: #4a3d16; color: #ffd166; width: 100%; margin-top: 10px; }
  button.fmove { width: 100%; margin-top: 10px; padding: 12px 10px; font-size: 14px; }
  button.fmove.on { background: #1f8f4e; color: white; }
  button.fmove.off { background: #5a2d2d; color: #ffd0d0; }
  #armbox { font-size: 16px; font-weight: 800; border-radius: 9px; padding: 10px; margin-top: 10px; line-height: 1.35; background: #262d35; color: #e2eaf2; }
  #armbox.st_DISARMED { background: #262d35; color: #e2eaf2; }
  #armbox.st_WAIT_PALM { background: #4a3b12; color: #ffd97a; }
  #armbox.st_COUNTDOWN { background: #5c3d0a; color: #ffd166; font-size: 22px; }
  #armbox.st_ACTIVE { background: #134b2c; color: #8dffb6; }
  .modebox { margin-top: 10px; padding: 9px; border-radius: 8px; background: #123c3a; color: #8ef5e2; font-size: 12px; font-weight: 700; line-height: 1.4; }
  .dzcard { background: #13181c; border: 1px solid #2c3b45; border-radius: 10px; padding: 11px; margin-top: 12px; }
  .dzrow { margin-bottom: 10px; }
  .dzrow:last-of-type { margin-bottom: 6px; }
  .dzlabel { font-size: 12px; color: #d7e3ec; display: flex; justify-content: space-between; margin-bottom: 4px; }
  .dzctl { display: flex; align-items: center; gap: 8px; }
  .dzctl input[type=range] { flex: 1; accent-color: #14907F; }
  .dzctl input[type=number] { width: 64px; background: #0d1216; color: #fff; border: 1px solid #3a4752; border-radius: 6px; padding: 4px 5px; font-size: 13px; }
  .unit { font-size: 12px; color: #9aa7b2; width: 22px; }
  button.dzreset { width: 100%; background: #283640; color: #bfe9df; margin-top: 6px; font-size: 12px; }
  .warn { color: #ffb36b; font-size: 12px; line-height: 1.4; margin-top: 6px; }
  .checks { display: flex; gap: 16px; font-size: 13px; margin-top: 10px; }
  .checks label { cursor: pointer; }
  .muted { color: #9aa7b2; font-size: 12px; line-height: 1.45; margin-top: 12px; }
  .err { color: #ff8080; font-size: 13px; white-space: pre-wrap; }
  #events { list-style: none; padding: 0; margin: 8px 0 0; font-size: 12px; max-height: 90px; overflow-y: auto; }
  #events li { background: #13181c; padding: 6px 8px; border-radius: 6px; margin-bottom: 4px; border-left: 3px solid #14907F; }
  #events li.flip { border-left-color: #ff9f43; }
  #events li span { color: #9aa7b2; margin-right: 6px; }
  .section-title { font-size: 12px; color: #9aa7b2; margin-top: 12px; }
</style>
</head>
<body>
<header>
  <h1>Universal Follow Controller</h1>
  <span class="badge">RIGHT HAND ONLY &middot; STRAFE + STEER + SIZE</span>
</header>
<main>
  <div class="card">
    <img id="stream" alt="Camera stream">
  </div>
  <div class="card">
    <div style="font-size:12px;color:#9aa7b2">Live gesture / state label</div>
    <div id="pose">STARTING...</div>
    <div id="detail"></div>
    <div class="fingers">
      <div class="finger" id="f_thumb">Thumb<small id="s_t">-</small></div>
      <div class="finger" id="f_index">Index<small id="s_i">-</small></div>
      <div class="finger" id="f_middle">Middle<small id="s_m">-</small></div>
      <div class="finger" id="f_ring">Ring<small id="s_r">-</small></div>
      <div class="finger" id="f_pinky">Pinky<small id="s_p">-</small></div>
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap">
      <button class="go" onclick="post({on:true})">Start tracker</button>
      <button class="stop" onclick="post({on:false, follow_execute:false})">Stop + disarm</button>
      <button class="stop" onclick="location.reload()">Reset feed</button>
    </div>
    <div id="armbox">Follow arming: -</div>
    <div class="checks">
      <label><input type="checkbox" id="chkArm" onchange="post({follow_arm_enabled:this.checked})"> Require FIST &rarr; open palm &rarr; 3s arming</label>
    </div>
    <button class="stop" style="width:100%;margin-top:6px" onclick="post({reset_arm:true})">Disarm / reset follow arm</button>
    <div class="modebox">UNIVERSAL 3-AXIS FOLLOW (no mode switch)<br>Position X &rarr; strafe s &bull; Wrist roll &rarr; turn t &bull; Size &rarr; f</div>
    <div class="checks">
      <label><input type="checkbox" id="chkInvT" onchange="post({invert_turn:this.checked})"> Invert turn (t)</label>
      <label><input type="checkbox" id="chkInvS" onchange="post({invert_strafe:this.checked})"> Invert strafe (s)</label>
    </div>
    <button class="fmove off" id="btnLook" onclick="toggleLook()">LOOK MOTION: OFF</button>
    <div id="lookbox" style="font-size:12px;background:#13181c;border-radius:8px;padding:8px;margin-top:8px;color:#cfe8ff;line-height:1.45">Look status: -</div>
    <div class="checks">
      <label><input type="checkbox" id="chkLookHold" onchange="post({look_hold_on_release:this.checked})"> Hold look pose after finger release (no auto-center)</label>
    </div>
    <button class="fmove off" id="btnFollow" onclick="toggleFollow()">FOLLOW MOTION: OFF</button>
    <div class="warn">Put the dog on a CLEAR FLOOR before enabling follow motion. Hold open palm (or 3-finger pose) ~0.4 s still to lock roll neutral.</div>
    <div id="fdrive" class="off">Drive status: -</div>
    <div id="tiltbox">Signals: -</div>

    <div class="dzcard">
      <div style="font-size:13px;font-weight:700;color:#8ef5e2;margin-bottom:8px">Deadzone configurator <span id="dzSaved" style="font-weight:400;color:#9aa7b2;font-size:11px">(live &amp; saved)</span></div>
      <div class="dzrow">
        <div class="dzlabel"><span>Turn / wrist roll deadzone (&plusmn; degrees)</span></div>
        <div class="dzctl">
          <input type="range" id="slRoll" min="0" max="40" step="0.5">
          <input type="number" id="numRoll" min="0" max="40" step="0.5">
          <span class="unit">deg</span>
        </div>
      </div>
      <div class="dzrow">
        <div class="dzlabel"><span>Strafe position deadzone (&plusmn; % frame width)</span></div>
        <div class="dzctl">
          <input type="range" id="slStrafe" min="0" max="25" step="0.5">
          <input type="number" id="numStrafe" min="0" max="25" step="0.5">
          <span class="unit">%</span>
        </div>
      </div>
      <div class="dzrow">
        <div class="dzlabel"><span>Back/forth size deadzone (&plusmn; % target span)</span></div>
        <div class="dzctl">
          <input type="range" id="slSize" min="0" max="30" step="1">
          <input type="number" id="numSize" min="0" max="30" step="1">
          <span class="unit">%</span>
        </div>
      </div>
      <button class="dzreset" onclick="resetDz()">Reset deadzones to defaults (20&deg; / 8% / 12%)</button>
    </div>

    <button class="cal" onclick="post({calibrate_span:true})">Set target span from current hand</button>
    <div class="stats">
      <div class="stat">Pipeline / cam fps<b id="s_fps">-</b></div>
      <div class="stat">Step ms<b id="s_ms">-</b></div>
      <div class="stat">Right-hand score<b id="s_rs">-</b></div>
      <div class="stat">Lost events<b id="s_lost">-</b></div>
    </div>
    <div class="section-title">Preview-only motion events (point &amp; gun do NOT move robot)</div>
    <ul id="events"></ul>
    <div class="err" id="err"></div>
    <div class="muted">
      <b>Point to look (no arming):</b> index finger out (thumb relaxed/tucked, not an L) pointing up/down/left/right/diagonals triggers robot look in that direction once per direction change when LOOK MOTION is ON. Pointing at camera = neutral <code>POINT (AT CAM)</code>. Release/close finger returns to stand after ~0.6s unless hold checkbox ticked.<br><br>
      Turn speed scales relative to deadzone: 0 inside &plusmn;deadzone, ramp width = deadzone (full turn at 2&times;deadzone angle, independent of roll_full_deg). Inside each deadzone that axis stays at 0 while the others still work (e.g. a wide turn deadzone lets you strafe without accidental turning). Two dim vertical lines on the video show the strafe deadzone band; center circle shows target size reference. Settings apply immediately and persist in <code>gesture.json</code>.
    </div>
  </div>
</main>
<script>
let lastS = null;
const dzBusy = {slRoll: false, slStrafe: false, slSize: false};
const dzSpecs = [
  {sl: 'slRoll', num: 'numRoll', key: 'roll_dead_deg', scale: 1, decimals: 1},
  {sl: 'slStrafe', num: 'numStrafe', key: 'follow_center_db', scale: 100, decimals: 1},
  {sl: 'slSize', num: 'numSize', key: 'follow_span_db', scale: 100, decimals: 0}
];

function post(obj) {
  return fetch('/v1/gesture', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(obj)})
    .then(r => r.json()).then(() => poll());
}
function toggleLook() { post({on: true, look_execute: !(lastS && lastS.look_execute)}); }
function toggleFollow() { post({on: true, follow_execute: !(lastS && lastS.follow_execute)}); }
function resetDz() {
  post({roll_dead_deg: 20.0, follow_center_db: 0.08, follow_span_db: 0.12});
}

function bindDz() {
  for (const sp of dzSpecs) {
    const sl = document.getElementById(sp.sl);
    const nm = document.getElementById(sp.num);
    sl.addEventListener('pointerdown', () => { dzBusy[sp.sl] = true; });
    sl.addEventListener('input', () => { dzBusy[sp.sl] = true; nm.value = sl.value; });
    sl.addEventListener('change', () => {
      const v = parseFloat(sl.value);
      post({[sp.key]: v / sp.scale}).finally(() => { dzBusy[sp.sl] = false; });
    });
    sl.addEventListener('blur', () => { if (!sl.matches(':active')) dzBusy[sp.sl] = false; });
    nm.addEventListener('focus', () => { dzBusy[sp.sl] = true; });
    nm.addEventListener('input', () => { dzBusy[sp.sl] = true; if (nm.value !== '') sl.value = nm.value; });
    nm.addEventListener('change', () => {
      let v = parseFloat(nm.value);
      if (isNaN(v)) { dzBusy[sp.sl] = false; poll(); return; }
      v = Math.max(parseFloat(sl.min), Math.min(parseFloat(sl.max), v));
      nm.value = v;
      sl.value = v;
      post({[sp.key]: v / sp.scale}).finally(() => { dzBusy[sp.sl] = false; nm.blur(); });
    });
  }
}
bindDz();

function poll() {
  fetch('/v1/gesture/status', {cache: 'no-store'})
    .then(r => r.json())
    .then(s => {
      lastS = s;
      document.getElementById('chkInvT').checked = !!(s.config && s.config.invert_turn);
      document.getElementById('chkInvS').checked = !!(s.config && s.config.invert_strafe);
      document.getElementById('pose').textContent = s.label || (s.on ? 'TRACKING...' : 'OFF');
      document.getElementById('detail').textContent = s.detail || '';
      const es = s.ext_scores || {};
      for (const [k, sh] of [['thumb','t'], ['index','i'], ['middle','m'], ['ring','r'], ['pinky','p']]) {
        document.getElementById('f_' + k).className = 'finger' + (s.ext && s.ext[k] ? ' on' : '');
        document.getElementById('s_' + sh).textContent = es[k] !== undefined ? Number(es[k]).toFixed(2) : '-';
      }
      document.getElementById('chkArm').checked = !s.config || s.config.follow_arm_enabled !== false;
      const ab = s.arm || {};
      const abd = document.getElementById('armbox');
      abd.className = 'st_' + (ab.state || 'DISARMED');
      const abLabel = ab.state === 'COUNTDOWN' ? ('STARTING FOLLOW IN ' + (ab.remaining ?? 0).toFixed(1) + 's') : (ab.label || '-');
      abd.innerHTML = '<div>' + abLabel + '</div><div style="font-weight:400;font-size:12px;margin-top:3px">' + (ab.detail || '') + '</div>';
      const lb = document.getElementById('btnLook');
      lb.className = 'fmove ' + (s.look_execute ? 'on' : 'off');
      lb.textContent = s.look_execute ? 'LOOK MOTION: ON (point index to look)' : 'LOOK MOTION: OFF (click to enable)';
      document.getElementById('chkLookHold').checked = !!(s.config && s.config.look_hold_on_release);
      const lk = s.look || {};
      document.getElementById('lookbox').innerHTML = '<b>Look exec:</b> ' + (lk.phase || '-') + ' &mdash; ' + (lk.reason || '') +
        '<br>last owned: ' + (lk.owned_mode || 'none') + ' | sent looks: ' + (lk.exec_count || 0) + (lk.pending ? (' | queued: ' + lk.pending) : '');
      const fb = document.getElementById('btnFollow');
      fb.className = 'fmove ' + (s.follow_execute ? 'on' : 'off');
      fb.textContent = s.follow_execute ? 'FOLLOW MOTION: ON (click to turn OFF)' : 'FOLLOW MOTION: OFF (click to enable on clear floor)';
      const fd = s.follow_drive || {};
      const fdiv = document.getElementById('fdrive');
      fdiv.className = fd.driving ? 'on' : 'off';
      fdiv.innerHTML = '<b>Drive:</b> ' + (fd.phase || '-') + ' &mdash; ' + (fd.reason || '') +
        '<br>sent f=' + (fd.sent_f ?? 0) + ' s=' + (fd.sent_s ?? 0) + ' t=' + (fd.sent_t ?? 0) + ' | stops=' + (fd.stops ?? 0) + (fd.inhibited ? ' | <b>DISARMED (re-show hand)</b>' : '');
      const tb = s.tilt || {};
      document.getElementById('tiltbox').innerHTML =
        '<b>Roll neutral:</b> ' + (tb.ready ? (tb.roll0 + '°' + (tb.active ? ' <b>[ACTIVE]</b>' : ' [stopped]')) : ('capturing ' + (tb.prog || 0) + 's...')) +
        '<br><b>Strafe input (ex):</b> ' + (tb.ex !== undefined && tb.ex !== null ? tb.ex : '-') +
        ' &nbsp; <b>Turn input (dRoll):</b> ' + (tb.d_roll !== undefined && tb.d_roll !== null ? tb.d_roll : '-') + '°' +
        '<br><b>Size input:</b> span ' + (tb.span_px || 0) + ' / target ' + (tb.target_span_px || '-') + 'px';

      if (s.config) {
        for (const sp of dzSpecs) {
          const sl = document.getElementById(sp.sl);
          const nm = document.getElementById(sp.num);
          if (s.config[sp.key] === undefined) continue;
          if (!dzBusy[sp.sl] && document.activeElement !== nm && document.activeElement !== sl) {
            const disp = Number((s.config[sp.key] * sp.scale).toFixed(sp.decimals));
            sl.value = disp;
            nm.value = disp;
          }
        }
      }

      document.getElementById('s_fps').textContent = (s.fps ?? '-') + ' / ' + (s.cam_fps ?? '-');
      document.getElementById('s_ms').textContent = s.ms ?? '-';
      document.getElementById('s_rs').textContent = s.right_score ? Number(s.right_score).toFixed(3) : '-';
      document.getElementById('s_lost').textContent = s.lost_events ?? '-';
      const ul = document.getElementById('events');
      ul.innerHTML = '';
      (s.events || []).slice().reverse().forEach(ev => {
        const li = document.createElement('li');
        if (ev.kind === 'flip') li.className = 'flip';
        const t = new Date(ev.time * 1000).toLocaleTimeString([], {hour12: false});
        li.innerHTML = '<span>' + t + '</span><b>' + ev.label + '</b> &rarr; ' + ev.mode;
        ul.appendChild(li);
      });
      document.getElementById('err').textContent = s.error || '';
    }).catch(() => {});
}
document.getElementById('stream').src = '/v1/camera/stream.mjpg';
setInterval(poll, 300);
poll();
</script>
</body>
</html>
"""



PREVIEW = None


def register(app, cam, link, log):
    from fastapi import Request
    from fastapi.responses import HTMLResponse, JSONResponse

    global PREVIEW
    PREVIEW = t = GesturePreview(cam, link, log)
    try:
        import esp_api
        if t.on_external_move not in esp_api.MOVE_LISTENERS:
            esp_api.MOVE_LISTENERS.append(t.on_external_move)
    except Exception as e:
        log("gesture: could not hook MOVE_LISTENERS: %s" % e)

    @app.get("/gesture")
    async def gesture_page():
        return HTMLResponse(PAGE_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/v1/gesture/status")
    async def gesture_status():
        return JSONResponse(t.status(), headers={"Cache-Control": "no-store"})

    @app.post("/v1/gesture")
    async def gesture_set(request: Request):
        import asyncio
        try:
            body = await request.json()
        except Exception:
            body = {}
        await asyncio.to_thread(t.set, body)
        return JSONResponse(dict(t.status(), ok=True))

    return t

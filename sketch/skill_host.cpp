/* skill_host.cpp -- the MCU half of the WebAssembly skill runtime (UNO Q).
 *
 * On the ESP32 a marketplace skill (.wasm / .mpxe) runs in WAMR on the robot and
 * calls ~110 host functions (main/sdk/wasm_host_functions.cc). On the UNO Q the
 * module runs on Linux (python/claw/sandbox.py, wasmtime) and every host
 * function that touches the robot arrives here as one opcode of a batch:
 *
 *   Bin mp_sk(Bin request)   request = op op op ...    reply = flags result result ...
 *
 * (mp_sk itself is in sketch.ino: this file stays free of the Arduino headers, whose
 * PI macro breaks robot.h, like every other file ported from the ESP.)
 *
 * Bridge messages are ~256 bytes, so python/claw/mcu.py keeps a request and its
 * reply under 170 bytes and splits longer batches. The opcode table is shared
 * with python/claw/mcu.py (OPS): change both together.
 *
 * Reply byte 0 (flags): bit 0 = the robot asked the skill to stop (the Pi took
 * the robot, a gait from the app ...), bit 1 = a skill is running here.
 *
 * Each handler is the ESP host function's body without the WAMR plumbing: the
 * same robot:: / driver_board_ / cap_display_ calls, the same guards. What only
 * Linux can do (the clock, delays, parameters, files, HTTP, audio, control-
 * domain bookkeeping for the return codes) stays in Python.
 *
 * The skill also gets the robot hooks robot.cpp has had a seam for since the
 * port (mpx_robot_set_skill_hooks): while one runs the gait does not flush the
 * neutral stand over its servo writes, an ordinary RL run refuses to start (v10: skill-started policy via OP_RL_* coexists).
 * A deadman ends the run here if Linux goes quiet for 3 s (python sends a ping
 * every 0.5 s while a skill runs), so a crashed app cannot leave the bus locked.
 */
#include <cmath>
#include <cstring>
#include <cstdint>
#include <vector>

#include "shim_esp.h"
#include "robot.h"
#include "mpx_policy.h"
#include "imu.h"
#include "mpx_robot.h"
#include "cap_display.h"
extern "C" {
#include "driver_board.h"
}

using Bin = std::vector<uint8_t>;

static const char *TAG = "skill_host";

namespace {

/* ── Opcodes (python/claw/mcu.py OPS) ───────────────────────────────── */
enum Op : uint8_t {
    OP_BEGIN = 0, OP_END, OP_PING, OP_GAIT, OP_GET_MODE, OP_BODY_POSE, OP_ATT_SPEED,
    OP_ATT_SPEED_XYZ, OP_SET_CONFIG, OP_GET_CONFIG, OP_SET_ANGLE, OP_FLUSH, OP_SET_SPEED,
    OP_SET_CURRENT, OP_GET_CURRENT, OP_READ, OP_SET_OFFSET, OP_GET_OFFSET, OP_PING_SERVO,
    OP_IK, OP_IMU_READ, OP_IMU_PRINT, OP_LOCK, OP_UNLOCK, OP_IS_LOCKED, OP_SET_GAIN,
    OP_GET_GAIN, OP_SAVE_CONFIG, OP_RESTORE_CONFIG, OP_STAGE, OP_COMMIT, OP_SERVO_READ,
    OP_SERVO_READ6, OP_POLL, OP_DIRECT, OP_SCAN, OP_DRIVE, OP_DRIVE_STOP, OP_SET_WALK_SPEED,
    OP_GET_WALK_SPEED, OP_SET_ALL_SPEED, OP_RESET_OFFSETS, OP_TEMP_C, OP_SCALE_DD,
    OP_OVERLAY, OP_OVERLAY_GET, OP_OVERLAY_CLEAR, OP_GET_GAIT, OP_IS_GAIT, OP_DISP_WH,
    OP_DISP_FILL, OP_DISP_PIXEL, OP_DISP_RECT, OP_DISP_CIRCLE, OP_DISP_LINE, OP_DISP_ARC,
    OP_DISP_TEXT, OP_DISP_SHOW, OP_DISP_FACE, OP_DISP_SHOW_TEXT, OP_DISP_EMOTION,
    OP_DISP_COLORS, OP_DISP_BRIGHTNESS, OP_DISP_BLIT, OP_CONTROL,
    OP_RL_SELECT, OP_RL_START, OP_RL_CMD, OP_RL_STOP, OP_RL_STATUS,
    OP_COUNT
};

/* The ABI's return codes (wasm_host_functions.h) */
constexpr int8_t MPX_OK = 0, MPX_ERR_ARG = -1, MPX_ERR_NOT_LOCKED = -2, MPX_ERR_NO_REPLY = -3,
                 MPX_ERR_READONLY = -4, MPX_ERR_STATE = -6, MPX_ERR_BUSY = -7;
constexpr int32_t MPX_CTRL_NONE = 0, MPX_CTRL_FEET = 2, MPX_CTRL_JOINTS = 3;

constexpr size_t REPLY_MAX = 176;
constexpr uint32_t DEADMAN_MS = 3000;

volatile bool     s_running = false;
volatile bool     s_stop_req = false;
volatile uint32_t s_last_ms = 0;
volatile int32_t  s_control = MPX_CTRL_NONE;

/* ── the ESP's gain bookkeeping (restored when the skill ends) ───────── */
float s_gain_before[12][DB_PARAM_COUNT];
bool  s_gain_saved[12][DB_PARAM_COUNT];

void forget_gains() { std::memset(s_gain_saved, 0, sizeof(s_gain_saved)); }

void remember_gain(int id, int param)
{
    const int i = id - 1;
    if (i < 0 || i >= 12 || param < 0 || param >= DB_PARAM_COUNT || s_gain_saved[i][param]) return;
    float before = 0.0f;
    if (!driver_board_get_param(id, param, &before)) return;
    s_gain_before[i][param] = before;
    s_gain_saved[i][param] = true;
}

void restore_gains()
{
    for (int i = 0; i < 12; ++i)
        for (int p = 0; p < DB_PARAM_COUNT; ++p)
            if (s_gain_saved[i][p]) {
                driver_board_set_param(i + 1, p, s_gain_before[i][p]);
                s_gain_saved[i][p] = false;
            }
}

bool param_is_read_only(int param)
{
    return param == DB_PARAM_MIN_POSITION_ADC || param == DB_PARAM_MAX_POSITION_ADC ||
           param == DB_PARAM_RANGE_POSITION_DEG || param == DB_PARAM_REVERSE_MOTOR ||
           param == DB_PARAM_REVERSE_POSITION_SENSOR || param == DB_PARAM_PCAL_SCALE_LO ||
           param == DB_PARAM_PCAL_SCALE_HI;
}

/* ── the ESP's SDK v2 servo frame (wasm_host_functions.cc) ───────────── */
constexpr float SDK_CENTRE_DEG = 135.0f;
float sdk_deg_to_at32_deg(float q) { return driver_board_get_scale_dd() / 20.0f - (q - SDK_CENTRE_DEG); }
float at32_raw_to_sdk_deg(uint16_t raw)
{
    return SDK_CENTRE_DEG + ((1024.0f - (float)raw) - 511.0f) * driver_board_get_scale_dd() / 10240.0f;
}
int16_t stage_current_ma(float tau) { return tau > 0.0f ? (int16_t)tau : (int16_t)robot::SERVO_CURRENT_MAX_MA; }
bool servo_id_ok(int id) { return id >= 1 && id <= 12; }

int8_t from_esp_err(esp_err_t e)
{
    if (e == ESP_OK) return MPX_OK;
    if (e == ESP_ERR_INVALID_ARG || e == ESP_ERR_NOT_FOUND) return MPX_ERR_ARG;
    return MPX_ERR_STATE;
}

/* ── the end of a run: what wasm_sandbox.cc does after on_stop() ────── */
// ABI v10 teardown hook: stop a policy started by this skill before gains are restored and bus released.
void stop_skill_policy()
{
    if (!mpx_policy_skill_active()) return;
    mpx_policy_stop("the owning WASM skill ended");
    const int64_t deadline = esp_timer_get_time() + 5000000;
    while (mpx_policy_active() && esp_timer_get_time() < deadline) vTaskDelay(pdMS_TO_TICKS(20));
    if (mpx_policy_active()) ESP_LOGW(TAG, "skill-owned policy is still stopping after 5 s");
}

void end_run(const char *why)
{
    if (!s_running) return;
    stop_skill_policy();
    if (robot::servo_owned_by_skill()) {
        restore_gains();
    } else if (robot::servo_lock()) {
        restore_gains();
        robot::servo_unlock();
    } else {
        forget_gains();
    }
    robot::release_skill_bus_lock();
    robot::clear_overlay();
    s_control = MPX_CTRL_NONE;
    s_running = false;
    s_stop_req = false;
    ESP_LOGI(TAG, "skill ended (%s)", why);
}

/* ── the robot.cpp seam ──────────────────────────────────────────────── */
const mpx_robot_skill_hooks_t s_hooks = {
    [] { return (bool)s_running; },
    [] { return s_running && (s_control == MPX_CTRL_FEET || s_control == MPX_CTRL_JOINTS); },
    [] { if (s_running) s_stop_req = true; },
};

/* ── reading the request ─────────────────────────────────────────────── */
struct Reader {
    const uint8_t *p, *end;
    bool ok = true;
    bool need(size_t n) { if ((size_t)(end - p) < n) ok = false; return ok; }
    uint8_t  u8()  { if (!need(1)) return 0; return *p++; }
    int8_t   i8()  { return (int8_t)u8(); }
    int16_t  i16() { if (!need(2)) return 0; int16_t v; std::memcpy(&v, p, 2); p += 2; return v; }
    uint16_t u16() { return (uint16_t)i16(); }
    int32_t  i32() { if (!need(4)) return 0; int32_t v; std::memcpy(&v, p, 4); p += 4; return v; }
    float    f32() { if (!need(4)) return 0; float v; std::memcpy(&v, p, 4); p += 4; return v; }
    /* u8 length + bytes, copied NUL-terminated into out (cap bytes) */
    const char *str(char *out, size_t cap)
    {
        const uint8_t n = u8();
        if (!need(n)) { out[0] = 0; return out; }
        const size_t k = n < cap - 1 ? n : cap - 1;
        std::memcpy(out, p, k);
        out[k] = 0;
        p += n;
        return out;
    }
};

struct Writer {
    Bin &b;
    bool full = false;
    void put(const void *v, size_t n)
    {
        if (b.size() + n > REPLY_MAX) { full = true; return; }
        const uint8_t *s = static_cast<const uint8_t *>(v);
        for (size_t i = 0; i < n; ++i) b.push_back(s[i]);
    }
    void i8(int8_t v)   { put(&v, 1); }
    void i16(int16_t v) { put(&v, 2); }
    void i32(int32_t v) { put(&v, 4); }
    void f32(float v)   { put(&v, 4); }
    void str(const char *s)
    {
        const size_t n = s ? std::strlen(s) : 0;
        const uint8_t k = (uint8_t)(n > 60 ? 60 : n);
        put(&k, 1);
        put(s, k);
    }
};

void servo_quad(Writer &w, int id)
{
    const uint16_t raw = driver_board_present_position(id);
    const float t = driver_board_present_temperature(id);
    w.f32(at32_raw_to_sdk_deg(raw));
    w.f32((float)driver_board_present_current(id));
    w.f32(t > DB_TEMP_INVALID ? t : NAN);
    w.f32((float)raw);
}

/* One opcode. False: the request is malformed from here on (the rest is dropped). */
bool run_op(Reader &r, Writer &w)
{
    const uint8_t op = r.u8();
    if (!r.ok || op >= OP_COUNT) return false;
    char s[72];
    switch (op) {
    case OP_BEGIN:
        if (s_running) { w.i8(MPX_ERR_BUSY); break; }
        if (robot::master_active() || robot::host::active()) { w.i8(MPX_ERR_BUSY); break; }
        forget_gains();
        s_control = MPX_CTRL_NONE;
        s_stop_req = false;
        s_running = true;
        ESP_LOGI(TAG, "skill started");
        w.i8(MPX_OK);
        break;
    case OP_END:      end_run("finished"); w.i8(MPX_OK); break;
    case OP_PING:     w.i8(s_running ? MPX_OK : MPX_ERR_STATE); break;
    case OP_GAIT: {
        r.str(s, sizeof s);
        robot::GaitCmd cmd = robot::GaitCmd::None;
        if (!s[0] || !robot::gait_from_name(s, cmd)) { w.i8(MPX_ERR_ARG); break; }
        robot::send_gait_cmd(cmd);
        w.i8(MPX_OK);
        break;
    }
    case OP_GET_MODE: w.i32((int32_t)robot::current_gait_cmd()); break;
    case OP_BODY_POSE: { float a = r.f32(), b = r.f32(), c = r.f32(); robot::set_body_attitude(a, b, c); w.i8(MPX_OK); break; }
    case OP_ATT_SPEED: robot::set_attitude_speed(r.f32()); w.i8(MPX_OK); break;
    case OP_ATT_SPEED_XYZ: { float a = r.f32(), b = r.f32(), c = r.f32(); robot::set_attitude_speed_xyz(a, b, c); w.i8(MPX_OK); break; }
    case OP_SET_CONFIG: {
        robot::Config cfg = robot::get_config();
        cfg.period = r.i16(); cfg.height = r.i16(); cfg.up_height = r.i16(); cfg.stride = r.i16(); cfg.tilt = r.i16();
        robot::set_config(cfg);
        w.i8(MPX_OK);
        break;
    }
    case OP_GET_CONFIG: {
        const robot::Config c = robot::get_config();
        w.i16(c.period); w.i16(c.height); w.i16(c.up_height); w.i16(c.stride); w.i16(c.tilt); w.i16(c.sg_speed);
        break;
    }
    case OP_SET_ANGLE: { int id = r.i8(); int16_t cd = r.i16(); if (servo_id_ok(id)) robot::set_servo_angle(id, cd / 100.0f); w.i8(servo_id_ok(id) ? MPX_OK : MPX_ERR_ARG); break; }
    case OP_FLUSH: robot::flush(); w.i8(MPX_OK); break;
    case OP_SET_SPEED: { int id = r.i8(); uint16_t v = r.u16(); if (servo_id_ok(id)) robot::set_servo_speed(id, v); w.i8(servo_id_ok(id) ? MPX_OK : MPX_ERR_ARG); break; }
    case OP_SET_CURRENT: { int id = r.i8(); uint16_t v = r.u16(); if (servo_id_ok(id)) robot::set_servo_current(id, v); w.i8(servo_id_ok(id) ? MPX_OK : MPX_ERR_ARG); break; }
    case OP_GET_CURRENT: { int id = r.i8(); w.i32(servo_id_ok(id) ? (int32_t)robot::get_servo_current(id) : 0); break; }
    case OP_READ: {
        const int kind = r.i8(), id = r.i8();
        int32_t v = -1;
        if (servo_id_ok(id)) {
            switch (kind) {
            case 0: v = (int32_t)robot::read_position(id); break;
            case 1: v = robot::read_angle_cdeg(id); break;
            case 2: v = (int32_t)robot::read_speed(id); break;
            case 3: v = (int32_t)robot::read_load(id); break;
            case 4: v = (int32_t)robot::read_voltage(id); break;
            case 5: v = (int32_t)robot::read_temperature(id); break;
            case 6: v = (int32_t)robot::read_moving(id); break;
            case 7: v = (int32_t)robot::read_current(id); break;
            default: break;
            }
        } else if (kind == 1) {
            v = INT32_MIN;
        }
        w.i32(v);
        break;
    }
    case OP_SET_OFFSET: { int id = r.i8(); int16_t cd = r.i16(); if (servo_id_ok(id)) robot::set_offset(id, cd / 100.0f); w.i8(servo_id_ok(id) ? MPX_OK : MPX_ERR_ARG); break; }
    case OP_GET_OFFSET: { int id = r.i8(); w.i32(servo_id_ok(id) ? (int32_t)(robot::get_offset(id) * 100.0f) : 0); break; }
    case OP_PING_SERVO: { int id = r.i8(); w.i32(servo_id_ok(id) ? (int32_t)robot::ping_servo(id) : -1); break; }
    case OP_IK: {
        const int leg = r.i8();
        const float x = r.f32(), th0 = r.f32(), z = r.f32();
        switch (leg) {
        case 0: robot::front_right_ik(x, th0, z); w.i8(MPX_OK); break;
        case 1: robot::front_left_ik(x, th0, z);  w.i8(MPX_OK); break;
        case 2: robot::rear_right_ik(x, th0, z);  w.i8(MPX_OK); break;
        case 3: robot::rear_left_ik(x, th0, z);   w.i8(MPX_OK); break;
        default: w.i8(MPX_ERR_ARG); break;
        }
        break;
    }
    case OP_IMU_READ: {
        const robot::ImuData d = robot::imu_read();
        w.f32(d.ax); w.f32(d.ay); w.f32(d.az); w.f32(d.gx); w.f32(d.gy); w.f32(d.gz);
        break;
    }
    case OP_IMU_PRINT: robot::imu_print(); w.i8(MPX_OK); break;
    case OP_LOCK:      w.i8(robot::servo_lock() ? MPX_OK : MPX_ERR_BUSY); break;
    case OP_UNLOCK:    robot::servo_unlock(); w.i8(MPX_OK); break;
    case OP_IS_LOCKED: w.i8(robot::servo_owned_by_skill() ? 1 : 0); break;
    case OP_SET_GAIN: {
        const int id = r.i8(), param = r.i8();
        const float v = r.f32();
        if (!servo_id_ok(id) || param < 0 || param >= DB_PARAM_COUNT) { w.i8(MPX_ERR_ARG); break; }
        if (param_is_read_only(param)) { w.i8(MPX_ERR_READONLY); break; }
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        remember_gain(id, param);
        w.i8(driver_board_set_param(id, param, v) ? MPX_OK : MPX_ERR_NO_REPLY);
        break;
    }
    case OP_GET_GAIN: {
        const int id = r.i8(), param = r.i8();
        float v = 0.0f;
        int8_t rc = MPX_OK;
        if (!servo_id_ok(id) || param < 0 || param >= DB_PARAM_COUNT) rc = MPX_ERR_ARG;
        else if (!robot::servo_owned_by_skill()) rc = MPX_ERR_NOT_LOCKED;
        else if (!driver_board_get_param(id, param, &v)) rc = MPX_ERR_NO_REPLY;
        w.i8(rc);
        w.f32(v);
        break;
    }
    case OP_SAVE_CONFIG:
    case OP_RESTORE_CONFIG: {
        const int id = r.i8();
        int board = -1;
        if (id != 0) {
            if (!servo_id_ok(id)) { w.i8(MPX_ERR_ARG); break; }
            board = (id - 1) / 3;
        }
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        const bool ok = op == OP_SAVE_CONFIG ? driver_board_save_config(board) : driver_board_factory_restore(board);
        w.i8(ok ? MPX_OK : MPX_ERR_NO_REPLY);
        break;
    }
    case OP_STAGE: {
        const int id = r.i8();
        const float q = r.f32(), tau = r.f32(), kp = r.f32(), kd = r.f32();
        if (!servo_id_ok(id)) { w.i8(MPX_ERR_ARG); break; }
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        driver_board_stage(id, DB_MODE_POSITION, sdk_deg_to_at32_deg(q), stage_current_ma(tau),
                           (uint16_t)(kp < 0 ? 0 : kp), (uint16_t)(kd < 0 ? 0 : kd));
        w.i8(MPX_OK);
        break;
    }
    case OP_COMMIT:
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        w.i8(driver_board_commit() ? MPX_OK : MPX_ERR_NO_REPLY);
        break;
    case OP_SERVO_READ: { const int id = r.i8(); if (servo_id_ok(id)) servo_quad(w, id); else for (int i = 0; i < 4; ++i) w.f32(NAN); break; }
    case OP_SERVO_READ6: { const int first = r.i8() == 7 ? 7 : 1; for (int id = first; id < first + 6; ++id) servo_quad(w, id); break; }
    case OP_POLL: {
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        bool ok = true;
        for (int b = 0; b < 4; ++b) ok &= driver_board_poll_board(b);
        w.i8(ok ? MPX_OK : MPX_ERR_NO_REPLY);
        break;
    }
    case OP_DIRECT: {
        const int id = r.i8(), mode = r.i8();
        const float q = r.f32(), tau = r.f32();
        if (!servo_id_ok(id)) { w.i8(MPX_ERR_ARG); break; }
        if (!robot::servo_owned_by_skill()) { w.i8(MPX_ERR_NOT_LOCKED); break; }
        const uint16_t m = mode == 1 ? DB_MODE_POSITION : mode == 2 ? DB_MODE_TORQUE : DB_MODE_IDLE;
        const float at32 = m == DB_MODE_POSITION ? sdk_deg_to_at32_deg(q) : q;
        const int16_t ma = m == DB_MODE_POSITION ? stage_current_ma(tau) : (int16_t)tau;
        w.i8(driver_board_direct(id, m, at32, ma) ? MPX_OK : MPX_ERR_NO_REPLY);
        break;
    }
    case OP_SCAN: {
        if (!robot::servo_owned_by_skill()) { w.i32(MPX_ERR_NOT_LOCKED); break; }
        int32_t mask = 0;
        for (int id = 1; id <= 12; ++id) {
            float v;
            if (driver_board_get_param(id, DB_PARAM_KP_POSITION, &v)) mask |= (1 << (id - 1));
        }
        w.i32(mask);
        break;
    }
    case OP_DRIVE: {
        auto c = [](float v) { return v < -1.0f ? -1.0f : (v > 1.0f ? 1.0f : v); };
        const float f = r.f32(), st = r.f32(), t = r.f32();
        robot::joy_input(c(f), c(st), c(t));
        w.i8(MPX_OK);
        break;
    }
    case OP_DRIVE_STOP: robot::joy_input(0.0f, 0.0f, 0.0f); w.i8(MPX_OK); break;
    case OP_SET_WALK_SPEED: { robot::Config cfg = robot::get_config(); cfg.sg_speed = r.i16(); robot::set_config(cfg); w.i8(MPX_OK); break; }
    case OP_GET_WALK_SPEED: w.i32(robot::get_config().sg_speed); break;
    case OP_SET_ALL_SPEED: { const uint16_t v = r.u16(); if (v > 2047) { w.i8(MPX_ERR_ARG); break; } robot::set_all_servo_speed(v); w.i8(MPX_OK); break; }
    case OP_RESET_OFFSETS: robot::reset_offsets(); w.i8(MPX_OK); break;
    case OP_TEMP_C: { const int id = r.i8(); w.f32(servo_id_ok(id) ? robot::read_temperature_c(id) : -1.0f); break; }
    case OP_SCALE_DD: w.f32(driver_board_probe_answered() ? driver_board_get_scale_dd() : 0.0f); break;
    case OP_OVERLAY: { const int id = r.i8(); const float d = r.f32(); if (servo_id_ok(id)) robot::set_overlay(id, d); w.i8(servo_id_ok(id) ? MPX_OK : MPX_ERR_ARG); break; }
    case OP_OVERLAY_GET: { const int id = r.i8(); w.f32(servo_id_ok(id) ? robot::get_overlay(id) : 0.0f); break; }
    case OP_OVERLAY_CLEAR: robot::clear_overlay(); w.i8(MPX_OK); break;
    case OP_GET_GAIT: { const char *n = robot::gait_to_name(robot::current_gait_cmd()); w.str(n ? n : "none"); break; }
    case OP_IS_GAIT: { r.str(s, sizeof s); robot::GaitCmd cmd; w.i8(s[0] && robot::gait_from_name(s, cmd) ? 1 : 0); break; }
    case OP_DISP_WH: w.i16((int16_t)cap_display_draw_width()); w.i16((int16_t)cap_display_draw_height()); break;
    case OP_DISP_FILL: w.i8(from_esp_err(cap_display_draw_fill((uint32_t)r.i32() & 0xFFFFFFu))); break;
    case OP_DISP_PIXEL: { int x = r.i16(), y = r.i16(); uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu; w.i8(from_esp_err(cap_display_draw_pixel(x, y, c))); break; }
    case OP_DISP_RECT: {
        int x = r.i16(), y = r.i16(), ww = r.i16(), h = r.i16();
        uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu;
        int rad = r.i16(), bd = r.i16();
        w.i8(from_esp_err(cap_display_draw_rect(x, y, ww, h, c, rad, bd)));
        break;
    }
    case OP_DISP_CIRCLE: { int x = r.i16(), y = r.i16(), rr = r.i16(); uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu; int bd = r.i16(); w.i8(from_esp_err(cap_display_draw_circle(x, y, rr, c, bd))); break; }
    case OP_DISP_LINE: { int a = r.i16(), b = r.i16(), cc = r.i16(), d = r.i16(); uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu; int wd = r.i16(); w.i8(from_esp_err(cap_display_draw_line(a, b, cc, d, c, wd))); break; }
    case OP_DISP_ARC: {
        int x = r.i16(), y = r.i16(), rr = r.i16(), a0 = r.i16(), a1 = r.i16();
        uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu;
        int wd = r.i16();
        w.i8(from_esp_err(cap_display_draw_arc(x, y, rr, a0, a1, c, wd)));
        break;
    }
    case OP_DISP_TEXT: {
        int x = r.i16(), y = r.i16();
        uint32_t c = (uint32_t)r.i32() & 0xFFFFFFu;
        int size = r.i8(), align = r.i8(), maxw = r.i16();
        r.str(s, sizeof s);
        w.i8(from_esp_err(cap_display_draw_text(x, y, s, c, size, align, maxw)));
        break;
    }
    case OP_DISP_SHOW: { const int32_t hold = r.i32(); w.i8(from_esp_err(cap_display_draw_show(hold < 0 ? 0u : (uint32_t)hold))); break; }
    case OP_DISP_FACE: w.i8(from_esp_err(cap_display_clear())); break;
    case OP_DISP_SHOW_TEXT: r.str(s, sizeof s); w.i8(from_esp_err(cap_display_show_text(s))); break;
    case OP_DISP_EMOTION: r.str(s, sizeof s); w.i8(from_esp_err(cap_display_show_emotion(s))); break;
    case OP_DISP_COLORS: { int32_t bg = r.i32(), eyes = r.i32(); w.i8(from_esp_err(cap_display_set_colors(bg, eyes))); break; }
    case OP_DISP_BRIGHTNESS: { int p = r.i8(); if (p < 0) p = 0; if (p > 100) p = 100; w.i8(from_esp_err(cap_display_set_brightness(p))); break; }
    case OP_DISP_BLIT: {
        /* one strip: x y w h then w*h*2 bytes of RGB565 (python splits images) */
        int x = r.i16(), y = r.i16(), ww = r.i16(), h = r.i16();
        const size_t need = (ww > 0 && h > 0) ? (size_t)ww * (size_t)h * 2 : 0;
        if (!need || !r.need(need)) { w.i8(MPX_ERR_ARG); return false; }
        w.i8(from_esp_err(cap_display_draw_blit(x, y, ww, h, r.p, need)));
        r.p += need;
        break;
    }
    case OP_CONTROL: s_control = r.i8(); w.i8(MPX_OK); break;
    case OP_RL_SELECT: {
        r.str(s, sizeof s);
        if (!r.ok) return false;
        char why[96] = "";
        esp_err_t e = s[0] ? mpx_policy_select(s, why, sizeof why) : ESP_ERR_INVALID_ARG;
        if (e == ESP_OK) e = mpx_policy_init();
        w.i8(from_esp_err(e));
        break;
    }
    case OP_RL_START: {
        const float sec = r.f32(), hold = r.f32();
        if (!r.ok) return false;
        const esp_err_t ie = mpx_policy_init();
        if (ie != ESP_OK) { w.i8(from_esp_err(ie)); break; }
        mpx_policy_set_deadman_ms(0);   /* local skill caller: no network keepalive needed */
        char why[96] = "";
        const esp_err_t st = mpx_policy_start_from_skill(sec, hold, why, sizeof why);
        if (st != ESP_OK) {
            mpx_policy_stop("skill policy start refused");
            w.i8(from_esp_err(st));
            break;
        }
        mpx_policy_set_cmd(0.0f, 0.0f, 0.0f);
        w.i8(MPX_OK);
        break;
    }
    case OP_RL_CMD: {
        const float vx = r.f32(), vy = r.f32(), wz = r.f32();
        if (!r.ok) return false;
        if (!mpx_policy_skill_active() || !mpx_policy_active()) { w.i8(MPX_ERR_STATE); break; }
        mpx_policy_set_cmd(vx, vy, wz);
        mpx_policy_keepalive();
        w.i8(MPX_OK);
        break;
    }
    case OP_RL_STOP: mpx_policy_stop("stopped by the WASM skill"); w.i8(MPX_OK); break;
    case OP_RL_STATUS: {
        mpx_policy_status_t st;
        mpx_policy_get_status(&st);
        w.i32((int32_t)st.state);
        break;
    }
    default: return false;
    }
    return r.ok;
}

}  // namespace

/* sketch.ino's mp_sk(Bin) (Bridge.provide, the Bridge's thread): one batch of opcodes */
void mpx_skill_host_run(const uint8_t *data, size_t len, uint32_t now_ms, Bin &out)
{
    s_last_ms = now_ms;
    Bin req(data, data + len);
    out.clear();
    out.reserve(REPLY_MAX);
    out.push_back(0);                                   /* flags, filled in last */
    Writer w{out};
    Reader r{req.data(), req.data() + req.size()};
    while (r.p < r.end && !w.full) {
        if (!run_op(r, w)) break;
    }
    out[0] = (uint8_t)((s_stop_req ? 1 : 0) | (s_running ? 2 : 0));
}

/* setup(): the robot asks its questions about skills here from now on */
void mpx_skill_host_init()
{
    mpx_robot_set_skill_hooks(&s_hooks);
}

/* loop(): end a run whose Linux side went quiet (app stopped, crashed) */
void mpx_skill_host_poll(uint32_t now_ms)
{
    if (s_running && now_ms - s_last_ms > DEADMAN_MS) end_run("Linux stopped answering");
}

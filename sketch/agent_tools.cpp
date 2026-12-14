/* agent_tools.cpp -- the robot half of the Local brain's tools (UNO Q).
 *
 * On the ESP the on-device agent (ESP-Claw) calls main/agent/robot_tools.cc
 * in-process. Here the agent runs on Linux (python/claw/agent.py) and the tools
 * that drive the robot or the screen run here, as the ESP wrote them, with the
 * same JSON replies:
 *
 *   robot_move     a built-in movement (timed when continuous) or an analog drive
 *   robot_pose     body attitude
 *   robot_get_state, robot_set_config
 *   display_show_text / show_emotion / clear / draw / set_colors / set_brightness
 *   gait_names     the built-in movement names (for robot_discover_motion)
 *
 * Linux adds what lives there: discovery, installed skills (a movement a skill
 * provides is started by Linux when robot_move answers "builtin":false), the
 * intent cache, music and the LLM.
 *
 * Bridge messages are ~256 bytes, so the call is chunked both ways:
 *   mp_tool_put(offset, Bin)   the JSON arguments, in pieces (offset 0 starts over)
 *   mp_tool(name) -> "total|inline"   runs it; the reply inline when it is short ASCII
 *   mp_tool_more(offset) -> Bin       the rest of the reply
 * (those three are in sketch.ino: this file stays free of the Arduino headers, whose PI
 * macro breaks robot.h, like every other file ported from the ESP.)
 */
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "shim_esp.h"
#include "cJSON.h"
#include "mpx_robot.h"
#include "battery.h"
#include "cap_display.h"

namespace {

constexpr size_t ARGS_MAX = 6144;
constexpr size_t CHUNK = 180;
constexpr size_t DRAW_MAX = 48;          /* shapes after expanding lines (the ESP allows 200; RAM) */
constexpr float kMaxRollDeg = 25.0f, kMaxPitchDeg = 20.0f, kMaxYawDeg = 30.0f;
constexpr int kDefaultDriveMs = 3000, kMaxDriveMs = 10000;

std::string s_args;
std::string s_reply;

float clampf(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }

float num(const cJSON *o, const char *k, float d)
{
    const cJSON *v = o ? cJSON_GetObjectItem(o, k) : nullptr;
    return cJSON_IsNumber(v) ? (float)v->valuedouble : d;
}

const char *str(const cJSON *o, const char *k)
{
    const cJSON *v = o ? cJSON_GetObjectItem(o, k) : nullptr;
    return (cJSON_IsString(v) && v->valuestring[0]) ? v->valuestring : nullptr;
}

std::string print_and_free(cJSON *o)
{
    char *s = cJSON_PrintUnformatted(o);
    std::string out = s ? s : "{}";
    cJSON_free(s);
    cJSON_Delete(o);
    return out;
}

std::string fail(const char *error)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", false);
    cJSON_AddStringToObject(o, "error", error);
    return print_and_free(o);
}

/* {"error_text": ...}: the ESP's Reply{text, error=true} (a tool error the model sees) */
std::string tool_error(const std::string &text)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "error_text", text.c_str());
    return print_and_free(o);
}

std::string pi_refuses()
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", false);
    cJSON_AddStringToObject(o, "error", "pi_in_control");
    cJSON_AddStringToObject(o, "detail",
        "The Raspberry Pi (ROS) is controlling the robot right now, so it cannot "
        "move on request. It goes back to normal when the Pi releases control.");
    return print_and_free(o);
}

std::string not_ready()
{
    return tool_error("Error: the robot did not initialise. The servo driver boards may be "
                      "unpowered or unplugged.");
}

std::string drive_reply(float f, float s, float t, int duration)
{
    mpx_robot_drive_for(f, s, t, (uint32_t)duration);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON *d = cJSON_AddObjectToObject(o, "driving");
    cJSON_AddNumberToObject(d, "forward", f);
    cJSON_AddNumberToObject(d, "strafe", s);
    cJSON_AddNumberToObject(d, "turn", t);
    if (duration > 0) {
        cJSON_AddNumberToObject(o, "stops_after_ms", duration);
        cJSON_AddStringToObject(o, "after", "none");
    }
    return print_and_free(o);
}

std::string robot_move(const cJSON *args)
{
    if (!mpx_robot_ready()) return not_ready();
    if (mpx_robot_pi_in_control()) return pi_refuses();
    int duration = (int)num(args, "duration_ms", (float)kDefaultDriveMs);
    if (duration < 0) duration = 0;
    if (duration > kMaxDriveMs) duration = kMaxDriveMs;
    if (const char *movement = str(args, "movement")) {
        if (!std::strcmp(movement, "turnL")) return drive_reply(0.0f, 0.0f, 0.5f, duration);
        if (!std::strcmp(movement, "turnR")) return drive_reply(0.0f, 0.0f, -0.5f, duration);
        if (!std::strncmp(movement, "backflip", 8)) {
            char why[128];
            if (mpx_battery_backflip_refusal(why, sizeof(why), true)) {
                return tool_error(std::string("Refused: ") + why + ". Tell the user; it is a safety rule, not a fault.");
            }
        }
        const bool continuous = mpx_robot_gait_is_continuous(movement);
        if (mpx_robot_gait_by_name_for(movement, (uint32_t)duration) == ESP_OK) {
            cJSON *o = cJSON_CreateObject();
            cJSON_AddBoolToObject(o, "ok", true);
            cJSON_AddStringToObject(o, "movement", movement);
            if (duration > 0 && continuous) {
                cJSON_AddNumberToObject(o, "stops_after_ms", duration);
                cJSON_AddStringToObject(o, "after", "none");
            }
            return print_and_free(o);
        }
        mpx_robot_cancel_timed_move();
        cJSON *o = cJSON_CreateObject();             /* Linux tries the installed skills next */
        cJSON_AddBoolToObject(o, "ok", false);
        cJSON_AddBoolToObject(o, "builtin", false);
        cJSON_AddStringToObject(o, "movement", movement);
        return print_and_free(o);
    }
    const float f = clampf(num(args, "forward", 0.0f), -1.0f, 1.0f);
    const float s = clampf(num(args, "strafe", 0.0f), -1.0f, 1.0f);
    const float t = clampf(num(args, "turn", 0.0f), -1.0f, 1.0f);
    if (std::fabs(f) < 0.08f && std::fabs(s) < 0.08f && std::fabs(t) < 0.08f) {
        return tool_error("Error: give either a movement name, or forward/strafe/turn past the 0.08 dead zone.");
    }
    return drive_reply(f, s, t, duration);
}

std::string robot_pose(const cJSON *args)
{
    if (!mpx_robot_ready()) return not_ready();
    if (mpx_robot_pi_in_control()) return pi_refuses();
    const float roll = clampf(num(args, "roll", 0.0f), -kMaxRollDeg, kMaxRollDeg);
    const float pitch = clampf(num(args, "pitch", 0.0f), -kMaxPitchDeg, kMaxPitchDeg);
    const float yaw = clampf(num(args, "yaw", 0.0f), -kMaxYawDeg, kMaxYawDeg);
    const float speed = num(args, "speed_dps", 0.0f);
    mpx_robot_set_attitude_speed(speed < 0.0f ? 0.0f : speed);
    mpx_robot_set_body_attitude(roll, pitch, yaw);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON_AddNumberToObject(o, "roll", roll);
    cJSON_AddNumberToObject(o, "pitch", pitch);
    cJSON_AddNumberToObject(o, "yaw", yaw);
    return print_and_free(o);
}

void add_builtin_movements(cJSON *arr)
{
    for (int k = 0; k < mpx_robot_gait_name_count(); k++) {
        const char *name = mpx_robot_gait_name_at(k);
        if (name && std::strcmp(name, "none") != 0) cJSON_AddItemToArray(arr, cJSON_CreateString(name));
    }
}

std::string robot_get_state(const cJSON *)
{
    if (!mpx_robot_ready()) return fail("robot not initialised");
    mpx_robot_config_t cfg;
    mpx_robot_imu_t imu;
    mpx_robot_get_config(&cfg);
    mpx_robot_imu_read(&imu);
    int hottest_id = 0;
    float hottest = -300.0f;
    for (int id = 1; id <= 12; id++) {
        const float c = mpx_robot_read_temperature_c(id);
        if (!std::isnan(c) && c > hottest) { hottest = c; hottest_id = id; }
    }
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON_AddStringToObject(o, "movement", mpx_robot_current_gait_name());
    cJSON *c = cJSON_AddObjectToObject(o, "config");
    cJSON_AddNumberToObject(c, "period", cfg.period);
    cJSON_AddNumberToObject(c, "height", cfg.height);
    cJSON_AddNumberToObject(c, "up_height", cfg.up_height);
    cJSON_AddNumberToObject(c, "stride", cfg.stride);
    cJSON_AddNumberToObject(c, "tilt", cfg.tilt);
    cJSON_AddNumberToObject(c, "speed_mm_s", cfg.sg_speed);
    cJSON *i = cJSON_AddObjectToObject(o, "imu");
    const double accel[3] = { imu.ax, imu.ay, imu.az };
    const double gyro[3] = { imu.gx, imu.gy, imu.gz };
    cJSON_AddItemToObject(i, "accel_g", cJSON_CreateDoubleArray(accel, 3));
    cJSON_AddItemToObject(i, "gyro_dps", cJSON_CreateDoubleArray(gyro, 3));
    if (hottest_id) {
        cJSON *h = cJSON_AddObjectToObject(o, "hottest_servo");
        cJSON_AddNumberToObject(h, "id", hottest_id);
        cJSON_AddNumberToObject(h, "celsius", hottest);
    }
    cJSON_AddStringToObject(o, "servos", mpx_robot_power_state());
    mpx_battery_t bat;
    if (mpx_battery_get(&bat)) {
        cJSON *b = cJSON_AddObjectToObject(o, "battery");
        cJSON_AddNumberToObject(b, "volts", std::round(bat.volts * 100.0f) / 100.0);
        cJSON_AddNumberToObject(b, "percent", bat.percent);
    }
    add_builtin_movements(cJSON_AddArrayToObject(o, "movements"));   /* Linux adds the skills' */
    return print_and_free(o);
}

std::string robot_set_config(const cJSON *args)
{
    if (!mpx_robot_ready()) return not_ready();
    if (mpx_robot_pi_in_control()) return pi_refuses();
    mpx_robot_config_t cfg;
    mpx_robot_get_config(&cfg);
    cfg.period = (int)clampf(num(args, "period", (float)cfg.period), 1.0f, 200.0f);
    cfg.height = (int)clampf(num(args, "height", (float)cfg.height), 0.0f, 150.0f);
    cfg.up_height = (int)clampf(num(args, "up_height", (float)cfg.up_height), 0.0f, 50.0f);
    cfg.stride = (int)clampf(num(args, "stride", (float)cfg.stride), 0.0f, 50.0f);
    cfg.tilt = (int)clampf(num(args, "tilt", (float)cfg.tilt), -30.0f, 30.0f);
    cfg.sg_speed = (int)clampf(num(args, "speed_mm_s", (float)cfg.sg_speed), 0.0f, 200.0f);
    mpx_robot_set_config(&cfg);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON_AddNumberToObject(o, "period", cfg.period);
    cJSON_AddNumberToObject(o, "height", cfg.height);
    cJSON_AddNumberToObject(o, "up_height", cfg.up_height);
    cJSON_AddNumberToObject(o, "stride", cfg.stride);
    cJSON_AddNumberToObject(o, "tilt", cfg.tilt);
    cJSON_AddNumberToObject(o, "speed_mm_s", cfg.sg_speed);
    return print_and_free(o);
}

std::string gait_names(const cJSON *)
{
    cJSON *o = cJSON_CreateObject();
    cJSON *arr = cJSON_AddArrayToObject(o, "names");
    cJSON *cont = cJSON_AddArrayToObject(o, "continuous");
    for (int k = 0; k < mpx_robot_gait_name_count(); k++) {
        const char *name = mpx_robot_gait_name_at(k);
        if (!name) continue;
        cJSON_AddItemToArray(arr, cJSON_CreateString(name));
        if (mpx_robot_gait_is_continuous(name)) cJSON_AddItemToArray(cont, cJSON_CreateString(name));
    }
    cJSON_AddBoolToObject(o, "ready", mpx_robot_ready());
    cJSON_AddBoolToObject(o, "pi", mpx_robot_pi_in_control());
    return print_and_free(o);
}

/* ── the screen ───────────────────────────────────────────────────────── */
std::string display_result(esp_err_t err)
{
    if (err == ESP_OK) return "{\"ok\":true}";
    if (err == ESP_ERR_NOT_SUPPORTED) return fail("this robot has no screen");
    return tool_error(std::string("Error: ") + esp_err_to_name(err));
}

std::string display_show_text(const cJSON *a)
{
    const char *t = str(a, "text");
    return t ? display_result(cap_display_show_text(t)) : tool_error("Error: 'text' is required");
}

std::string display_show_emotion(const cJSON *a)
{
    const char *n = str(a, "emotion");
    if (!n) return tool_error("Error: 'emotion' is required");
    const esp_err_t err = cap_display_show_emotion(n);
    if (err == ESP_ERR_NOT_FOUND) return fail("no such emotion");
    return display_result(err);
}

int16_t clamp16(float v) { return (int16_t)clampf(v, -2000.0f, 2000.0f); }

bool point_at(const cJSON *pts, int i, int16_t out[2])
{
    const cJSON *pt = cJSON_GetArrayItem(pts, i);
    if (!cJSON_IsArray(pt) || cJSON_GetArraySize(pt) < 2) return false;
    const cJSON *x = cJSON_GetArrayItem(pt, 0), *y = cJSON_GetArrayItem(pt, 1);
    if (!cJSON_IsNumber(x) || !cJSON_IsNumber(y)) return false;
    out[0] = clamp16((float)x->valuedouble);
    out[1] = clamp16((float)y->valuedouble);
    return true;
}

std::string display_draw(const cJSON *args)
{
    const cJSON *shapes = args ? cJSON_GetObjectItem(args, "shapes") : nullptr;
    if (!cJSON_IsArray(shapes)) return tool_error("Error: 'shapes' (an array) is required");
    uint32_t bg = 0x000000;
    if (const char *b = str(args, "background")) {
        const int32_t v = cap_display_parse_color(b);
        if (v < 0) return fail("unreadable background colour");
        bg = (uint32_t)v;
    }
    const float secs = clampf(num(args, "seconds", 20.0f), 0.0f, 600.0f);
    std::vector<cap_draw_shape_t> out;
    out.reserve(16);
    int index = -1;
    const cJSON *it = nullptr;
    auto err_at = [&](const char *what) { return tool_error("Error: shape " + std::to_string(index) + ": " + what); };
    cJSON_ArrayForEach(it, shapes) {
        index++;
        const char *type = str(it, "type");
        if (!type) return err_at("has no 'type'");
        cap_draw_shape_t sh = {};
        int32_t col = 0xFFFFFF;
        if (const char *cs = str(it, "color")) {
            col = cap_display_parse_color(cs);
            if (col < 0) return err_at("unreadable color");
        }
        sh.color = (uint32_t)col;
        sh.border_color = -1;
        if (const char *bs = str(it, "border")) sh.border_color = cap_display_parse_color(bs);
        const cJSON *fill = cJSON_GetObjectItem(it, "fill");
        sh.filled = !cJSON_IsBool(fill) || cJSON_IsTrue(fill);
        sh.width = clamp16(num(it, "width", 0.0f));
        sh.x = clamp16(num(it, "x", 0.0f));
        sh.y = clamp16(num(it, "y", 0.0f));
        const cJSON *pts = cJSON_GetObjectItem(it, "points");
        const int npts = cJSON_IsArray(pts) ? cJSON_GetArraySize(pts) : 0;
        if (!std::strcmp(type, "rect")) {
            sh.kind = CAP_DRAW_RECT;
            sh.w = clamp16(num(it, "w", 10.0f));
            sh.h = clamp16(num(it, "h", 10.0f));
            sh.r = clamp16(num(it, "radius", 0.0f));
            out.push_back(sh);
        } else if (!std::strcmp(type, "circle") || !std::strcmp(type, "oval")) {
            sh.kind = CAP_DRAW_CIRCLE;
            const float r = num(it, "r", 10.0f);
            sh.w = clamp16(2.0f * num(it, "rx", r));
            sh.h = clamp16(2.0f * num(it, "ry", r));
            out.push_back(sh);
        } else if (!std::strcmp(type, "arc")) {
            sh.kind = CAP_DRAW_ARC;
            sh.r = clamp16(num(it, "r", 20.0f));
            sh.start = clamp16(num(it, "start", 0.0f));
            sh.end = clamp16(num(it, "end", 180.0f));
            out.push_back(sh);
        } else if (!std::strcmp(type, "text")) {
            sh.kind = CAP_DRAW_TEXT;
            const char *t = str(it, "text");
            if (!t) return err_at("text needs 'text'");
            std::snprintf(sh.text, sizeof(sh.text), "%s", t);
            const char *size = str(it, "size");
            sh.size = (size && !std::strcmp(size, "large")) ? 2 : (size && !std::strcmp(size, "medium")) ? 1 : 0;
            out.push_back(sh);
        } else if (!std::strcmp(type, "line") || !std::strcmp(type, "polyline")) {
            if (npts < 2) return err_at("a line needs 2+ points");
            sh.kind = CAP_DRAW_LINE;
            for (int i = 0; i + 1 < npts; i++) {
                if (!point_at(pts, i, sh.p[0]) || !point_at(pts, i + 1, sh.p[1])) return err_at("points are [x,y] pairs");
                out.push_back(sh);
            }
        } else if (!std::strcmp(type, "triangle") || !std::strcmp(type, "polygon")) {
            if (npts < 3) return err_at("needs 3+ points");
            sh.kind = CAP_DRAW_TRIANGLE;
            if (!point_at(pts, 0, sh.p[0])) return err_at("points are [x,y] pairs");
            for (int i = 1; i + 1 < npts; i++) {
                if (!point_at(pts, i, sh.p[1]) || !point_at(pts, i + 1, sh.p[2])) return err_at("points are [x,y] pairs");
                out.push_back(sh);
            }
        } else {
            return tool_error("Error: shape " + std::to_string(index) + ": unknown type '" + type +
                              "' (rect, circle, oval, line, polyline, triangle, polygon, arc, text)");
        }
        if (out.size() > DRAW_MAX) {
            return fail("too many shapes for this robot (max 48 after expanding lines and polygons)");
        }
    }
    const esp_err_t err = cap_display_draw(out.data(), out.size(), bg, (uint32_t)(secs * 1000.0f));
    if (err != ESP_OK) return display_result(err);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddBoolToObject(o, "ok", true);
    cJSON_AddNumberToObject(o, "primitives", (double)out.size());
    cJSON_AddNumberToObject(o, "seconds", secs);
    return print_and_free(o);
}

std::string display_set_colors(const cJSON *a)
{
    const char *bg = str(a, "background"), *eyes = str(a, "eyes");
    if (!bg && !eyes) return tool_error("Error: give 'background' and/or 'eyes'");
    const int32_t bg_rgb = bg ? cap_display_parse_color(bg) : -1;
    const int32_t eye_rgb = eyes ? cap_display_parse_color(eyes) : -1;
    if ((bg && bg_rgb < 0) || (eyes && eye_rgb < 0)) return fail("unreadable colour; use a name like blue or hex like #00ff00");
    return display_result(cap_display_set_colors(bg_rgb, eye_rgb));
}

std::string display_set_brightness(const cJSON *a)
{
    const cJSON *p = a ? cJSON_GetObjectItem(a, "percent") : nullptr;
    if (!cJSON_IsNumber(p)) return tool_error("Error: 'percent' is required");
    return display_result(cap_display_set_brightness((int)clampf((float)p->valuedouble, 0.0f, 100.0f)));
}

struct Tool { const char *name; std::string (*run)(const cJSON *); };
const Tool kTools[] = {
    { "robot_move", robot_move },
    { "robot_pose", robot_pose },
    { "robot_get_state", robot_get_state },
    { "robot_set_config", robot_set_config },
    { "gait_names", gait_names },
    { "display_show_text", display_show_text },
    { "display_show_emotion", display_show_emotion },
    { "display_clear", [](const cJSON *) { return display_result(cap_display_clear()); } },
    { "display_draw", display_draw },
    { "display_set_colors", display_set_colors },
    { "display_set_brightness", display_set_brightness },
};

}  // namespace

/* sketch.ino's mp_tool_put / mp_tool / mp_tool_more (Bridge.provide) */
bool mpx_tool_put(int offset, const uint8_t *data, size_t len)
{
    if (offset == 0) s_args.clear();
    if (offset < 0 || (size_t)offset != s_args.size() || s_args.size() + len > ARGS_MAX) return false;
    s_args.append(reinterpret_cast<const char *>(data), len);
    return true;
}

/* runs it; returns "total|inline" */
std::string mpx_tool_run(const char *name)
{
    cJSON *args = s_args.empty() ? nullptr : cJSON_ParseWithLength(s_args.data(), s_args.size());
    s_args.clear();
    s_args.shrink_to_fit();
    s_reply = tool_error(std::string("unknown tool '") + name + "'");
    for (const Tool &t : kTools) {
        if (std::strcmp(name, t.name) == 0) {
            s_reply = t.run(cJSON_IsObject(args) ? args : nullptr);
            break;
        }
    }
    cJSON_Delete(args);
    bool ascii = s_reply.size() <= CHUNK;
    for (size_t i = 0; ascii && i < s_reply.size(); ++i) ascii = (unsigned char)s_reply[i] < 0x80 && s_reply[i] != '|';
    std::string out = std::to_string(s_reply.size()) + "|";
    if (ascii) out += s_reply;
    return out;
}

/* up to cap bytes of the reply from offset; how many were copied */
size_t mpx_tool_more(int offset, uint8_t *out, size_t cap)
{
    if (offset < 0 || (size_t)offset >= s_reply.size()) return 0;
    size_t n = s_reply.size() - (size_t)offset;
    if (n > CHUNK) n = CHUNK;
    if (n > cap) n = cap;
    std::memcpy(out, s_reply.data() + offset, n);
    if ((size_t)offset + n >= s_reply.size()) { s_reply.clear(); s_reply.shrink_to_fit(); }
    return n;
}

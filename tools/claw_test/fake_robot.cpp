#include <cstdio>
#include <cstdarg>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <string>
#include "shim_esp.h"
#include "robot.h"
#include "imu.h"
#include "mpx_robot.h"
#include "cap_display.h"
#include "battery.h"
#include "mpx_policy.h"
extern "C" {
#include "driver_board.h"
}
static std::string g_log;
static void L(const char *fmt, ...) { char b[256]; va_list ap; va_start(ap, fmt); vsnprintf(b, sizeof b, fmt, ap); va_end(ap); g_log += b; g_log += "\n"; }
static const mpx_robot_skill_hooks_t *g_hooks = nullptr;
static bool g_locked = false;
static robot::Config g_cfg;
static robot::GaitCmd g_gait = robot::GaitCmd::None;
static const char *kNames[] = {"none","init","stanford","advance","back","left","right","step","sit","backflip2","sideflip_right"};
extern "C" {
int emu_log(char *out, int cap) { int n = (int)g_log.size(); snprintf(out, cap, "%s", g_log.c_str()); g_log.clear(); return n; }
int emu_hook_running() { return g_hooks && g_hooks->skill_is_running ? g_hooks->skill_is_running() : -1; }
int emu_hook_pose() { return g_hooks && g_hooks->skill_owns_pose ? g_hooks->skill_owns_pose() : -1; }
void emu_request_stop() { if (g_hooks && g_hooks->request_stop) g_hooks->request_stop(); }
static int g_master = 0; void emu_set_master(int v) { g_master = v; }
void mpx_robot_set_skill_hooks(const mpx_robot_skill_hooks_t *h) { g_hooks = h; }
void mpx_log(char, const char *, const char *fmt, ...) { (void)fmt; }
const char *esp_err_to_name(esp_err_t e) { return e == ESP_OK ? "ESP_OK" : "ESP_FAIL"; }
float driver_board_get_scale_dd(void) { return 2700.0f; }
bool driver_board_probe_answered(void) { return true; }
int16_t driver_board_present_current(int ch) { return (int16_t)(100 + ch); }
uint16_t driver_board_present_position(int ch) { return (uint16_t)(500 + ch); }
float driver_board_present_temperature(int ch) { return ch == 3 ? DB_TEMP_INVALID : 30.0f + ch; }
bool driver_board_poll_board(int) { return true; }
bool driver_board_set_param(int s, int p, float v) { L("set_param %d %d %.3f", s, p, v); return true; }
bool driver_board_get_param(int s, int p, float *o) { *o = 10.0f * s + p; return true; }
bool driver_board_save_config(int b) { L("save_config %d", b); return true; }
bool driver_board_factory_restore(int b) { L("factory_restore %d", b); return true; }
bool driver_board_direct(int s, uint16_t m, float d, int16_t ma) { L("direct %d %u %.2f %d", s, m, d, ma); return true; }
void driver_board_stage(int s, uint16_t m, float d, int16_t ma, uint16_t kp, uint16_t kd) { L("stage %d %u %.2f %d %u %u", s, m, d, ma, kp, kd); }
bool driver_board_commit(void) { L("commit"); return true; }
esp_err_t cap_display_clear(void) { L("disp_face"); return ESP_OK; }
int32_t cap_display_parse_color(const char *t) { if (!strcmp(t,"red")) return 0xFF0000; if (!strcmp(t,"black")) return 0; if (t[0]=='#') return (int32_t)strtol(t+1,nullptr,16); return -1; }
esp_err_t cap_display_set_brightness(int p) { L("brightness %d", p); return ESP_OK; }
esp_err_t cap_display_set_colors(int32_t a, int32_t b) { L("colors %d %d", a, b); return ESP_OK; }
esp_err_t cap_display_show_emotion(const char *n) { L("emotion %s", n); return strcmp(n,"happy") && strcmp(n,"neutral") ? ESP_ERR_NOT_FOUND : ESP_OK; }
esp_err_t cap_display_show_text(const char *t) { L("text %s", t); return ESP_OK; }
int cap_display_draw_width(void) { return 320; }
int cap_display_draw_height(void) { return 240; }
esp_err_t cap_display_draw_fill(uint32_t c) { L("fill %06x", c); return ESP_OK; }
esp_err_t cap_display_draw_pixel(int x, int y, uint32_t c) { L("pixel %d %d %06x", x, y, c); return ESP_OK; }
esp_err_t cap_display_draw_rect(int x, int y, int w, int h, uint32_t c, int r, int b) { L("rect %d %d %d %d %06x %d %d", x,y,w,h,c,r,b); return ESP_OK; }
esp_err_t cap_display_draw_circle(int x, int y, int r, uint32_t c, int b) { L("circle %d %d %d %06x %d",x,y,r,c,b); return ESP_OK; }
esp_err_t cap_display_draw_line(int a, int b, int c, int d, uint32_t col, int w) { L("line %d %d %d %d %06x %d",a,b,c,d,col,w); return ESP_OK; }
esp_err_t cap_display_draw_arc(int x, int y, int r, int s, int e, uint32_t c, int w) { L("arc %d %d %d %d %d %06x %d",x,y,r,s,e,c,w); return ESP_OK; }
esp_err_t cap_display_draw_text(int x, int y, const char *t, uint32_t c, int s, int a, int m) { L("dtext %d %d %s %06x %d %d %d",x,y,t,c,s,a,m); return ESP_OK; }
esp_err_t cap_display_draw_blit(int x, int y, int w, int h, const uint8_t *d, size_t n) { L("blit %d %d %d %d %zu first=%02x%02x", x,y,w,h,n,d[0],d[1]); return ESP_OK; }
esp_err_t cap_display_draw_show(uint32_t h) { L("show %u", h); return ESP_OK; }
esp_err_t cap_display_draw(const cap_draw_shape_t *s, size_t n, uint32_t bg, uint32_t hold) { L("draw %zu bg=%06x hold=%u kind0=%d", n, bg, hold, n ? (int)s[0].kind : -1); return ESP_OK; }
bool mpx_battery_get(mpx_battery_t *o) { memset(o,0,sizeof *o); o->valid = true; o->volts = 8.123f; o->percent = 77; return true; }
const char *mpx_battery_backflip_refusal(char *b, int n, bool) { (void)b; (void)n; return nullptr; }
bool mpx_robot_ready(void) { return true; }
bool mpx_robot_pi_in_control(void) { return false; }
const char *mpx_robot_current_gait_name(void) { return "none"; }
int mpx_robot_gait_name_count(void) { return (int)(sizeof kNames / sizeof kNames[0]); }
const char *mpx_robot_gait_name_at(int i) { return kNames[i]; }
bool mpx_robot_gait_is_continuous(const char *n) { return !strcmp(n,"stanford") || !strcmp(n,"advance") || !strcmp(n,"back"); }
esp_err_t mpx_robot_gait_by_name_for(const char *n, uint32_t d) { for (const char *k : kNames) if (!strcmp(k,n)) { L("gait_for %s %u", n, d); return ESP_OK; } return ESP_ERR_NOT_FOUND; }
void mpx_robot_drive_for(float f, float s, float t, uint32_t d) { L("drive_for %.2f %.2f %.2f %u", f, s, t, d); }
void mpx_robot_cancel_timed_move(void) { L("cancel_timed"); }
void mpx_robot_set_body_attitude(float r, float p, float y) { L("attitude %.1f %.1f %.1f", r, p, y); }
void mpx_robot_set_attitude_speed(float d) { L("att_speed %.1f", d); }
void mpx_robot_get_config(mpx_robot_config_t *o) { o->period=80;o->height=70;o->up_height=10;o->stride=10;o->tilt=10;o->sg_speed=100; }
void mpx_robot_set_config(const mpx_robot_config_t *c) { L("mpx_set_config %d %d %d %d %d %d", c->period,c->height,c->up_height,c->stride,c->tilt,c->sg_speed); }
const char *mpx_robot_power_state(void) { return "holding"; }
void mpx_robot_imu_read(mpx_robot_imu_t *o) { memset(o,0,sizeof *o); o->az = 1.0f; }
float mpx_robot_read_temperature_c(int id) { return id == 5 ? 41.5f : 30.0f; }
}
namespace robot {
Config get_config() { return g_cfg; }
void set_config(const Config &c) { g_cfg = c; L("set_config %d %d %d %d %d %d", c.period,c.height,c.up_height,c.stride,c.tilt,c.sg_speed); }
float get_offset(int id) { return id * 0.5f; }
int ping_servo(int id) { return id; }
int read_speed(int id) { return id + 100; }
bool servo_lock() { if (g_master) return false; g_locked = true; L("lock"); return true; }
void servo_unlock() { g_locked = false; L("unlock"); }
bool servo_owned_by_skill() { return g_locked; }
void release_skill_bus_lock() { g_locked = false; L("release_bus"); }
void set_offset(int id, float d) { L("set_offset %d %.2f", id, d); }
float get_overlay(int id) { return id * 1.5f; }
void set_overlay(int id, float d) { L("overlay %d %.2f", id, d); }
void clear_overlay() { L("clear_overlay"); }
int read_moving(int) { return 0; }
int read_current(int id) { return id * 10; }
int read_voltage(int) { return 8000; }
int read_position(int id) { return 500 + id; }
int read_angle_cdeg(int id) { return id * 100; }
int read_temperature(int id) { return 30 + id; }
int read_load(int id) { return id; }
uint16_t get_servo_current(int id) { return (uint16_t)(1000 + id); }
float read_temperature_c(int id) { return 30.0f + id; }
void front_right_ik(float x, float t, float z) { L("ik fr %.1f %.1f %.1f", x, t, z); }
void front_left_ik(float x, float t, float z) { L("ik fl %.1f %.1f %.1f", x, t, z); }
void rear_right_ik(float x, float t, float z) { L("ik rr %.1f %.1f %.1f", x, t, z); }
void rear_left_ik(float x, float t, float z) { L("ik rl %.1f %.1f %.1f", x, t, z); }
bool master_active() { return g_master != 0; }
namespace host { bool active() { return false; } }
void reset_offsets() { L("reset_offsets"); }
void send_gait_cmd(GaitCmd c) { g_gait = c; L("gait %s", gait_to_name(c)); }
const char *gait_to_name(GaitCmd c) { int i = (int)c; return i >= 0 && i < (int)(sizeof kNames/sizeof kNames[0]) ? kNames[i] : "?"; }
bool gait_from_name(const char *n, GaitCmd &out) { for (int i = 0; i < (int)(sizeof kNames/sizeof kNames[0]); ++i) if (!strcmp(kNames[i], n)) { out = (GaitCmd)i; return true; } return false; }
GaitCmd current_gait_cmd() { return g_gait; }
void set_servo_angle(int id, float d) { L("angle %d %.2f", id, d); }
void set_servo_speed(int id, uint16_t v) { L("speed %d %u", id, v); }
void set_servo_current(int id, uint16_t v) { L("current %d %u", id, v); }
void set_all_servo_speed(uint16_t v) { L("all_speed %u", v); }
void set_body_attitude(float r, float p, float y) { L("body %.1f %.1f %.1f", r, p, y); }
void set_attitude_speed(float d) { L("attspeed %.1f", d); }
void set_attitude_speed_xyz(float a, float b, float c) { L("attspeedxyz %.1f %.1f %.1f", a, b, c); }
void flush() { L("flush"); }
ImuData imu_read() { ImuData d; d.ax = 0.1f; d.ay = 0.2f; d.az = 0.98f; d.gx = 1; d.gy = 2; d.gz = 3; return d; }
void imu_print() { L("imu_print"); }
void joy_input(float f, float s, float t) { L("joy %.2f %.2f %.2f", f, s, t); }
}

static mpx_policy_state_t g_pol_state = MPX_POLICY_IDLE;
static bool g_pol_skill = false;
static uint32_t g_pol_deadman = 999999;
static char g_pol_name[48] = "walk";
static float g_pol_v[3] = {0, 0, 0};
extern "C" {
esp_err_t mpx_policy_init(void) { L("pol_init"); return ESP_OK; }
esp_err_t mpx_policy_select(const char *id, char *why, int why_len) {
    if (!id || !strcmp(id, "nope") || !*id) {
        snprintf(why, why_len, "unknown policy");
        L("pol_select_fail %s", id ? id : "");
        return ESP_ERR_NOT_FOUND;
    }
    snprintf(g_pol_name, sizeof g_pol_name, "%s", id);
    L("pol_select %s", id);
    return ESP_OK;
}
void mpx_policy_set_deadman_ms(uint32_t ms) { g_pol_deadman = ms; L("pol_deadman %u", ms); }
esp_err_t mpx_policy_start_from_skill(float seconds, float hold_s, char *why, int why_len) {
    if (g_pol_state != MPX_POLICY_IDLE) { snprintf(why, why_len, "busy"); return ESP_ERR_INVALID_STATE; }
    g_pol_state = MPX_POLICY_RUN; g_pol_skill = true;
    g_pol_v[0] = g_pol_v[1] = g_pol_v[2] = 0.0f;
    L("pol_start_from_skill %.2f %.2f", (double)seconds, (double)hold_s);
    return ESP_OK;
}
void mpx_policy_set_cmd(float vx, float vy, float wz) { g_pol_v[0]=vx; g_pol_v[1]=vy; g_pol_v[2]=wz; L("pol_cmd %.2f %.2f %.2f", (double)vx, (double)vy, (double)wz); }
void mpx_policy_keepalive(void) { L("pol_keepalive"); }
void mpx_policy_stop(const char *reason) { L("pol_stop %s", reason ? reason : ""); g_pol_state = MPX_POLICY_IDLE; g_pol_skill = false; }
bool mpx_policy_skill_active(void) { return g_pol_skill; }
bool mpx_policy_active(void) { return g_pol_state != MPX_POLICY_IDLE; }
void mpx_policy_get_status(mpx_policy_status_t *out) { memset(out, 0, sizeof *out); out->state = g_pol_state; snprintf(out->name, sizeof out->name, "%s", g_pol_name); }
}
extern "C" {
static int64_t g_fake_time_us = 1000000;
int64_t esp_timer_get_time(void) { return g_fake_time_us; }
void vTaskDelay(TickType_t ticks) { g_fake_time_us += (int64_t)ticks * 1000; }
}

/* host.cpp -- runs sketch/qwiic.cpp on the PC: the shim's threads and mutexes, and a Qwiic bus with a Modulino LED
 * Matrix (its protocol as in Arduino_Modulino 0.10.0), a Buzzer and a Distance (the VL53L4CD's registers, as ST's
 * driver uses them) that can be plugged, unplugged or held down. test_qwiic.py. */
#include <array>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <set>
#include <thread>
#include "Wire.h"
#include "shim_esp.h"
#include "qwiic.h"

FakeWire Wire1;
static std::mutex g_mu;
static std::set<int> g_devs;
static bool g_stuck = false, g_grey = false, g_begun = false;
static uint8_t g_leds[12];
static int g_frames = 0, g_bad = 0, g_mode_set = 0, g_threads = 0;
static uint32_t g_hz = 0;

/* ── the Distance's sensor: 16-bit register addresses, big-endian ── */
struct Tof {
    uint8_t r[0x200]; uint16_t ptr = 0; bool ranging = false, once = false, ready = false; int64_t due = 0;
    int mm = 4000, status = 9, id = 0xEBAA, writes = 0; bool configured = false, frozen = false;
    std::set<int> seen;
    void reset() { memset(r, 0, sizeof r); r[0xE5] = 3; r[0x06] = 0xC0; r[0x07] = 0x00; r[0x30] = 0x11; ranging = ready = once = false;
                   seen.clear(); configured = false; writes = 0; }
    static int64_t us() { return esp_timer_get_time(); }
    int period() const { return configured ? 33000 : 20000; }
    void tick() { if (ranging && !ready && !frozen && us() >= due) { ready = true;
                  r[0x89] = uint8_t(0x40 | status); r[0x8C] = 0x30; r[0x8D] = 0; r[0x96] = uint8_t(mm >> 8); r[0x97] = uint8_t(mm); } 
                  /* polarity bit set = active low: 0 means ready */
                  const bool low = r[0x30] & 0x10; r[0x31] = uint8_t((ready ? !low : low) | 2); }
    void write(const std::vector<uint8_t> &t)
    {
        ptr = uint16_t(t[0] << 8 | t[1]);
        for (size_t i = 2; i < t.size(); ++i) {
            const int a = ptr + int(i) - 2;
            if (a >= 0x200) { ++g_bad; return; }
            r[a] = t[i]; ++writes; seen.insert(a);
            if (a == 0x86 && (t[i] & 1)) { ready = false; due = us() + period(); }
            if (a == 0x87) { ranging = t[i] == 0x40 || t[i] == 0x21; ready = false; due = us() + period();
                             if (t[i] == 0x21) configured = seen.count(0x5E) && seen.count(0x61) && seen.count(0x24) && seen.count(0x0B); }
        }
    }
};
static Tof g_tof;
static std::vector<std::array<int, 3>> g_notes;      /* ms since start, Hz, length */

static bool there(int a)
{
    if (!g_begun) { ++g_bad; return false; }
    if (g_stuck) { std::this_thread::sleep_for(std::chrono::milliseconds(120)); return false; }
    return g_devs.count(a) != 0;
}
void FakeWire::begin() { g_begun = true; }
void FakeWire::setClock(uint32_t hz) { g_hz = hz; }
void FakeWire::beginTransmission(uint8_t a) { addr = a; tx.clear(); }
size_t FakeWire::write(const uint8_t *b, size_t n) { tx.insert(tx.end(), b, b + n); return n; }
uint8_t FakeWire::endTransmission()
{
    std::lock_guard<std::mutex> l(g_mu);
    if (!there(addr)) return 1;
    if (addr == 0x29 && !tx.empty()) { if (tx.size() < 2) ++g_bad; else { g_tof.tick(); g_tof.write(tx); } return 0; }
    if (addr == 0x1E && !tx.empty()) {
        if (tx.size() != 8 || tx[2] || tx[3] || tx[6] || tx[7]) { ++g_bad; return 0; }
        g_notes.push_back({ int(esp_timer_get_time() / 1000), tx[0] | tx[1] << 8, tx[4] | tx[5] << 8 });
        return 0;
    }
    if (addr != 0x39 || tx.empty()) return 0;
    if (tx.size() != (g_grey ? 48u : 12u)) { ++g_bad; return 0; }       /* the module wants one whole frame */
    if (!memcmp(tx.data(), "MON", 3)) { g_grey = false; ++g_mode_set; return 0; }
    if (!g_mode_set) ++g_bad;                                            /* a picture before the mode */
    memcpy(g_leds, tx.data(), 12);
    ++g_frames;
    return 0;
}
size_t FakeWire::requestFrom(uint8_t a, size_t n)
{
    std::lock_guard<std::mutex> l(g_mu);
    rx.clear();
    if (!there(a)) return 0;
    if (a == 0x29) {
        g_tof.r[0x10F] = uint8_t(g_tof.id >> 8); g_tof.r[0x110] = uint8_t(g_tof.id);
        g_tof.tick();
        for (size_t i = 0; i < n; ++i) rx.push_back(g_tof.r[(g_tof.ptr + i) & 0x1FF]);
        return n;
    }
    const uint8_t id[4] = { 0x72, uint8_t(g_grey ? 'G' : 'M'), uint8_t(g_grey ? 'S' : 'O'), uint8_t(g_grey ? '4' : 'N') };
    for (size_t i = 0; i < n; ++i) rx.push_back(i < 4 ? id[i] : 0);
    return n;
}
int FakeWire::read() { if (rx.empty()) return -1; const int v = rx.front(); rx.erase(rx.begin()); return v; }

extern "C" {
/* the shim (sketch/shim_esp.cpp) */
struct mpx_sem { std::mutex m; };
void mpx_log(char l, const char *tag, const char *fmt, ...)
{
    va_list ap; va_start(ap, fmt); fprintf(stderr, "[%c %s] ", l, tag); vfprintf(stderr, fmt, ap); fputc('\n', stderr); va_end(ap);
}
int64_t esp_timer_get_time(void)
{
    return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}
void vTaskDelay(TickType_t t) { std::this_thread::sleep_for(std::chrono::milliseconds(t)); }
BaseType_t xTaskCreatePinnedToCore(TaskFunction_t fn, const char *, uint32_t, void *arg, UBaseType_t, TaskHandle_t *, BaseType_t)
{
    ++g_threads; std::thread(fn, arg).detach(); return pdPASS;
}
SemaphoreHandle_t xSemaphoreCreateMutex(void) { return new mpx_sem; }
BaseType_t xSemaphoreTake(SemaphoreHandle_t m, TickType_t) { m->m.lock(); return pdTRUE; }
BaseType_t xSemaphoreGive(SemaphoreHandle_t m) { m->m.unlock(); return pdTRUE; }

/* the test's hands */
void sim_plug(int a, int on) { std::lock_guard<std::mutex> l(g_mu); if (on) g_devs.insert(a); else g_devs.erase(a);
                               if (a == 0x39) { memset(g_leds, 0, 12); g_mode_set = 0; }
                               if (a == 0x29) g_tof.reset(); }
void sim_tof(int mm, int status) { std::lock_guard<std::mutex> l(g_mu); g_tof.mm = mm; g_tof.status = status; }
void sim_tof_id(int id) { std::lock_guard<std::mutex> l(g_mu); g_tof.id = id; }
void sim_tof_freeze(int on) { std::lock_guard<std::mutex> l(g_mu); g_tof.frozen = on; }
int sim_tof_reg(int a) { std::lock_guard<std::mutex> l(g_mu); return g_tof.r[a]; }
int sim_notes(int *out, int max) { std::lock_guard<std::mutex> l(g_mu); int n = 0;
    for (auto &x : g_notes) { if (n < max) memcpy(out + 3 * n, x.data(), 12); ++n; } g_notes.clear(); return n; }
void sim_stuck(int on) { std::lock_guard<std::mutex> l(g_mu); g_stuck = on; }
void sim_grey(int on) { std::lock_guard<std::mutex> l(g_mu); g_grey = on; }
void sim_leds(uint8_t *out) { std::lock_guard<std::mutex> l(g_mu); memcpy(out, g_leds, 12); }
int sim_get(int what) { std::lock_guard<std::mutex> l(g_mu);
                        return what == 0 ? g_frames : what == 1 ? g_bad : what == 2 ? g_threads : (int)g_hz; }
}

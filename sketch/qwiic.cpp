/* qwiic.cpp -- see qwiic.h.
 *
 * Modulino LED Matrix (ABX00152), as Arduino_Modulino 0.10.0's Modulino_LED_Matrix.h talks to it:
 *   address 0x39; a read of 4 bytes = its own address, then its mode ("GS4" = grey levels, else on/off)
 *   on/off mode: write "MON" padded to one frame of the mode it is in now (48 bytes for GS4, else 12)
 *   a frame: 12 bytes, one per column from the left, bit 0 = the top row
 * That is all of it, so the library is not used: it would add eight sensor libraries to this sketch.
 *
 * Modulino Buzzer, address 0x1E: write pitch (Hz) and length (ms), 4 bytes each, little-endian.
 * Modulino Distance: qwiic_tof.h. */
#include <Arduino.h>
#include <Wire.h>
#include <stdio.h>
#include <string.h>
#include <atomic>
#include "shim_esp.h"
#include "qwiic.h"
#include "qwiic_tof.h"

namespace {
constexpr uint8_t MATRIX_ADDR = 0x39;
constexpr uint8_t BUZZER_ADDR = 0x1E;
constexpr int MX_W = 12;
constexpr uint32_t BUS_HZ = 100000;        /* what the Modulino library uses: right for a chain of modules */
constexpr uint32_t PROBE_MS = 2000;        /* nothing there: look again this often (plug it in at any time) */
constexpr uint32_t PROBE_STUCK_MS = 15000; /* ... and this often when the bus itself does not work */
constexpr uint32_t REFRESH_MS = 1000;      /* a still picture is sent again: notices an unplugged matrix */
constexpr int64_t  STUCK_US = 80000;       /* one address answers or not in ~0.2 ms; the driver's timeout is 500 ms */

constexpr uint32_t TOF_FRESH_MS = 500;     /* an older distance is not believed */
constexpr float STOP_TIME_S = 0.35f;       /* seeing it (0.1 s), and the steps until the robot stands */
constexpr int WALL_MARGIN_MM = 40;         /* once held, this much further away before it goes on */

SemaphoreHandle_t s_mu = nullptr;          /* the strip and the state; never held during a transfer */
bool s_running = false;

/* under s_mu */
uint8_t s_in[MPX_QW_MAX_COLS];             /* the strip being sent by Linux */
uint8_t s_strip[MPX_QW_MAX_COLS];          /* the one on show */
int  s_cols = 0, s_step = 0, s_ms = 100;
bool s_loop = true, s_flip = false;
uint32_t s_show_id = 0;                    /* +1 for every mpx_qwiic_show */
bool s_scan_req = false;
bool s_matrix = false, s_stuck = false;
uint32_t s_scans = 0, s_frames = 0, s_lost = 0;
uint32_t s_found[4] = { 0, 0, 0, 0 };      /* a bit per address */
uint8_t s_id[4] = { 0, 0, 0, 0 };          /* the matrix's own answer (diagnosis) */
bool s_buzzer = false, s_sounds = true;
uint8_t s_notes[MPX_QW_MAX_NOTES * 4];
int s_n_notes = 0;
uint32_t s_tune_id = 0;

/* the distance: written by the task, read by the walks without a lock */
std::atomic<bool> s_tof{ false };
std::atomic<bool> s_guard{ false };
std::atomic<int> s_stop_mm{ 300 };
std::atomic<int> s_mm{ tof::CLEAR_MM };    /* the last one, for the app */
std::atomic<int> s_near_mm{ tof::CLEAR_MM };   /* the nearest thing seen twice in a row in the last 0.2 s */
std::atomic<uint32_t> s_mm_ms{ 0 };
std::atomic<bool> s_blocked{ false };
std::atomic<uint32_t> s_held_ms{ 0 };      /* when a walk was last held back (0 = never) */

struct Lock {
    Lock()  { xSemaphoreTake(s_mu, portMAX_DELAY); }
    ~Lock() { xSemaphoreGive(s_mu); }
};

uint32_t now_ms() { return static_cast<uint32_t>(esp_timer_get_time() / 1000); }

/* ── Wire1: only the task below calls these ──────────────────────────── */
bool ack(uint8_t addr, bool *stuck)
{
    const int64_t t0 = esp_timer_get_time();
    Wire1.beginTransmission(addr);
    const bool ok = Wire1.endTransmission() == 0;
    if (!ok && esp_timer_get_time() - t0 > STUCK_US) *stuck = true;
    return ok;
}

bool mx_send(const uint8_t *b, size_t n)
{
    Wire1.beginTransmission(MATRIX_ADDR);
    Wire1.write(b, n);
    return Wire1.endTransmission() == 0;
}

/* found and in on/off mode? */
bool matrix_begin(bool *stuck)
{
    if (!ack(MATRIX_ADDR, stuck)) return false;
    uint8_t id[4] = { 0, 0, 0, 0 };
    const size_t got = Wire1.requestFrom(MATRIX_ADDR, sizeof id);
    for (size_t i = 0; i < got && i < sizeof id; ++i) id[i] = static_cast<uint8_t>(Wire1.read());
    uint8_t mode[48] = { 'M', 'O', 'N' };
    if (!mx_send(mode, memcmp(id + 1, "GS4", 3) == 0 ? 48 : MX_W)) return false;
    vTaskDelay(2);                         /* the library gives it 1 ms to switch */
    Lock l;
    memcpy(s_id, id, sizeof s_id);
    return true;
}

void scan()
{
    uint32_t found[4] = { 0, 0, 0, 0 };
    bool stuck = false;
    for (int a = 0x02; a < 0x78 && !stuck; ++a) {      /* 0x02: the Modulino Latch Relay sits below the usual 0x08 */
        if (a > 0x02 && a < 0x08) continue;
        if (ack(static_cast<uint8_t>(a), &stuck)) found[a >> 5] |= 1u << (a & 31);
        if ((a & 7) == 7) vTaskDelay(1);
    }
    Lock l;
    memcpy(s_found, found, sizeof s_found);
    s_stuck = stuck;
    ++s_scans;
}

/* ── the Buzzer ──────────────────────────────────────────────────────── */
bool buzz(uint16_t hz, uint16_t ms)
{
    const uint8_t b[8] = { static_cast<uint8_t>(hz), static_cast<uint8_t>(hz >> 8), 0, 0,
                           static_cast<uint8_t>(ms), static_cast<uint8_t>(ms >> 8), 0, 0 };
    Wire1.beginTransmission(BUZZER_ADDR);
    Wire1.write(b, sizeof b);
    return Wire1.endTransmission() == 0;
}

struct Buzzer {
    bool present = false;
    uint32_t next_probe = 0, next_note = 0, id = 0;
    uint8_t notes[MPX_QW_MAX_NOTES * 4] = { 0 };
    int n = 0, i = 0;

    void play(const uint8_t *src, int count, uint32_t now)
    {
        memcpy(notes, src, static_cast<size_t>(count) * 4);
        n = count;
        i = 0;
        next_note = now;
        if (count == 0 && present) buzz(0, 0);
    }
    void gone()
    {
        present = false;
        n = i = 0;
        Lock l;
        s_buzzer = false;
    }
    void run(uint32_t now, bool look)
    {
        const bool idle = i >= n && static_cast<int32_t>(now - next_note) >= 0;
        if (look || (idle && static_cast<int32_t>(now - next_probe) >= 0)) {
            bool stuck = false;
            const bool there = ack(BUZZER_ADDR, &stuck);
            next_probe = now_ms() + (stuck ? PROBE_STUCK_MS : PROBE_MS);
            if (there != present) ESP_LOGI("qwiic", "Buzzer %s", there ? "found" : "gone");
            if (!there) gone();
            else { present = true; Lock l; s_buzzer = true; }
        }
        {
            Lock l;
            if (id != s_tune_id) { id = s_tune_id; play_locked(now); }
        }
        if (stop_now) { stop_now = false; if (present) buzz(0, 0); }
        if (!present) { n = i = 0; return; }
        if (i < n && static_cast<int32_t>(now - next_note) >= 0) {
            const uint8_t *q = notes + 4 * i++;
            const uint16_t hz = static_cast<uint16_t>(q[0] | q[1] << 8), ms = static_cast<uint16_t>(q[2] | q[3] << 8);
            next_note = now + ms;
            if (hz && !buzz(hz, ms)) gone();
        }
    }

private:
    bool stop_now = false;
    void play_locked(uint32_t now)         /* under s_mu: takes the notes, the bus comes after */
    {
        memcpy(notes, s_notes, static_cast<size_t>(s_n_notes) * 4);
        n = s_n_notes;
        i = 0;
        next_note = now;
        stop_now = true;                   /* cut what is sounding */
    }
};

/* ── the Distance ────────────────────────────────────────────────────── */
struct Distance {
    static constexpr int N = 6;            /* 0.2 s at 30 a second */
    bool present = false;
    uint32_t next_probe = 0, last = 0;
    int hist[N + 1] = { 0 };

    void reset() { for (int &h : hist) h = tof::CLEAR_MM; }
    void gone(const char *why)
    {
        present = false;
        s_tof = false;
        s_mm = s_near_mm = tof::CLEAR_MM;
        ESP_LOGW("qwiic", "Distance: %s", why);
    }
    void run(uint32_t now, bool look)
    {
        if (!present) {
            if (!look && static_cast<int32_t>(now - next_probe) < 0) return;
            bool stuck = false;
            if (ack(tof::ADDR, &stuck)) {
                present = tof::begin();
                if (present) {
                    reset();
                    last = now_ms();
                    s_tof = true;
                    ESP_LOGI("qwiic", "Distance found");
                }
            }
            next_probe = now_ms() + (stuck ? PROBE_STUCK_MS : PROBE_MS);
            return;
        }
        int mm = 0;
        const int r = tof::poll(&mm);
        if (r < 0) { next_probe = now_ms() + PROBE_MS; gone("does not answer any more: unplugged?"); return; }
        if (r == 0) {
            if (now - last > 1000) { next_probe = now; gone("stopped measuring: starting it again"); }
            return;
        }
        last = now;
        for (int i = N; i > 0; --i) hist[i] = hist[i - 1];
        hist[0] = mm;
        int near_mm = tof::CLEAR_MM;       /* one odd measurement neither stops the robot nor lets it go */
        for (int i = 0; i < N; ++i) {
            const int pair = hist[i] > hist[i + 1] ? hist[i] : hist[i + 1];
            if (pair < near_mm) near_mm = pair;
        }
        s_mm = mm;
        s_near_mm = near_mm;
        s_mm_ms = now;
    }
};

uint8_t rev8(uint8_t b)
{
    b = static_cast<uint8_t>((b & 0xF0) >> 4 | (b & 0x0F) << 4);
    b = static_cast<uint8_t>((b & 0xCC) >> 2 | (b & 0x33) << 2);
    return static_cast<uint8_t>((b & 0xAA) >> 1 | (b & 0x55) << 1);
}

/* the window at `pos`; under s_mu */
void mx_window(int pos, uint8_t out[MX_W])
{
    for (int i = 0; i < MX_W; ++i) {
        int c = pos + i;
        if (s_loop && s_step && s_cols > MX_W) c %= s_cols;
        const uint8_t v = c < s_cols ? s_strip[c] : 0;
        if (s_flip) out[MX_W - 1 - i] = rev8(v);
        else out[i] = v;
    }
}

/* "!" on the matrix and two beeps while a walk is held back */
constexpr uint8_t WALL_PIC[MX_W] = { 0, 0, 0, 0, 0, 0xDF, 0xDF, 0, 0, 0, 0, 0 };
constexpr uint8_t WALL_NOTES[] = { 0x70, 0x08, 80, 0, 0, 0, 60, 0, 0x70, 0x08, 80, 0 };   /* 2160 Hz, twice */
constexpr uint32_t WALL_SHOW_MS = 700, WALL_BEEP_MS = 1500;

struct Matrix {
    bool present = false;
    uint32_t next_probe = 0, next_step = 0, last_send = 0, id = 0;
    int pos = 0, fails = 0;
    uint8_t last[MX_W] = { 0 };

    void run(uint32_t now, bool look, bool wall)
    {
        if (!present) {
            if (!look && static_cast<int32_t>(now - next_probe) < 0) return;
            bool stuck = false;
            present = matrix_begin(&stuck);
            next_probe = now_ms() + (stuck ? PROBE_STUCK_MS : PROBE_MS);
            { Lock l; s_matrix = present; s_stuck = stuck; }
            if (!present) return;
            ESP_LOGI("qwiic", "LED Matrix found at 0x%02x", MATRIX_ADDR);
            fails = 0;
            now = now_ms();
            last_send = now - REFRESH_MS;                      /* show the picture now */
        }
        uint8_t f[MX_W];
        {
            Lock l;
            if (id != s_show_id) { id = s_show_id; pos = 0; next_step = now + s_ms; }
            else if (s_step && s_cols > MX_W && static_cast<int32_t>(now - next_step) >= 0) {
                next_step = now + s_ms;
                pos += s_step;
                if (s_loop) pos %= s_cols;
                else if (pos > s_cols - MX_W) pos = s_cols - MX_W;
            }
            mx_window(pos, f);
            if (wall) for (int i = 0; i < MX_W; ++i) f[s_flip ? MX_W - 1 - i : i] = s_flip ? rev8(WALL_PIC[i]) : WALL_PIC[i];
        }
        if (memcmp(f, last, MX_W) == 0 && now - last_send < REFRESH_MS) return;
        const bool ok = mx_send(f, MX_W);
        last_send = now;
        if (ok) {
            memcpy(last, f, MX_W);
            fails = 0;
            Lock l;
            ++s_frames;
        } else if (++fails >= 3) {
            present = false;
            next_probe = now_ms() + PROBE_MS;
            { Lock l; s_matrix = false; ++s_lost; }
            ESP_LOGW("qwiic", "LED Matrix does not answer any more: unplugged?");
        } else {
            last_send = now - REFRESH_MS;                      /* again at once */
        }
    }
};

Matrix t_matrix;                           /* the task's own (not on its stack) */
Buzzer t_buzzer;
Distance t_distance;

void task(void *)
{
    Wire1.begin();
    Wire1.setClock(BUS_HZ);
    uint32_t next_beep = 0;
    for (;;) {
        bool look, sounds;
        { Lock l; look = s_scan_req; s_scan_req = false; sounds = s_sounds; }
        if (look) scan();
        t_distance.run(now_ms(), look);

        const uint32_t held = s_held_ms, now = now_ms();
        const bool wall = held != 0 && now - held < WALL_SHOW_MS;
        if (wall && sounds && static_cast<int32_t>(now - next_beep) >= 0) {
            next_beep = now + WALL_BEEP_MS;
            t_buzzer.play(WALL_NOTES, sizeof WALL_NOTES / 4, now);
        }
        t_buzzer.run(now, look);
        t_matrix.run(now_ms(), look, wall);
        vTaskDelay(10);
    }
}

bool start()
{
    if (s_running) return true;
    if (!s_mu) s_mu = xSemaphoreCreateMutex();
    if (!s_mu) return false;
    /* priority 2 -> below the gait, the policy and the Bridge */
    s_running = xTaskCreatePinnedToCore(task, "qwiic", 3072, nullptr, 2, nullptr, 0) == pdPASS;
    return s_running;
}
}  // namespace

extern "C" {

bool mpx_qwiic_put(int offset, const uint8_t *cols, size_t n)
{
    if (!start() || offset < 0 || n > MPX_QW_MAX_COLS || static_cast<size_t>(offset) + n > MPX_QW_MAX_COLS) return false;
    Lock l;
    memcpy(s_in + offset, cols, n);
    return true;
}

bool mpx_qwiic_show(int cols, int step, int ms, bool loop, bool flip)
{
    if (!start() || cols < 1 || cols > MPX_QW_MAX_COLS || step < 0 || step > MX_W) return false;
    Lock l;
    memcpy(s_strip, s_in, static_cast<size_t>(cols));
    s_cols = cols;
    s_step = step;
    s_ms = ms < 20 ? 20 : ms > 10000 ? 10000 : ms;
    s_loop = loop;
    s_flip = flip;
    ++s_show_id;
    return true;
}

void mpx_qwiic_state(bool scan_again, char *out, size_t n)
{
    if (!start()) { snprintf(out, n, "error=no memory for the Qwiic task"); return; }
    Lock l;
    if (scan_again) s_scan_req = true;
    const uint32_t held = s_held_ms;
    int k = snprintf(out, n, "matrix=%d;bus=%s;scans=%lu;frames=%lu;lost=%lu;id=%02x%02x%02x%02x;buzz=%d;tof=%d;mm=%d;"
                     "guard=%d;wall=%d;devs=",
                     s_matrix ? 1 : 0, s_stuck ? "stuck" : "ok", (unsigned long)s_scans,
                     (unsigned long)s_frames, (unsigned long)s_lost, s_id[0], s_id[1], s_id[2], s_id[3],
                     s_buzzer ? 1 : 0, s_tof.load() ? 1 : 0, s_mm.load(), s_guard.load() ? 1 : 0,
                     held != 0 && now_ms() - held < WALL_SHOW_MS ? 1 : 0);
    const char *sep = "";
    for (int a = 0; a < 128 && k > 0 && static_cast<size_t>(k) + 5 < n; ++a) {
        if (!(s_found[a >> 5] & (1u << (a & 31)))) continue;
        k += snprintf(out + k, n - static_cast<size_t>(k), "%s%02x", sep, a);
        sep = ",";
    }
}

bool mpx_qwiic_tune(const uint8_t *notes, size_t n)
{
    if (!start() || n % 4 || n > sizeof s_notes) return false;
    Lock l;
    memcpy(s_notes, notes, n);
    s_n_notes = static_cast<int>(n / 4);
    ++s_tune_id;
    return true;
}

bool mpx_qwiic_guard(bool on, int stop_mm, bool sounds)
{
    if (!start() || stop_mm < 50 || stop_mm > 1000) return false;
    s_stop_mm = stop_mm;
    s_guard = on;
    if (!on) s_blocked = false;
    Lock l;
    s_sounds = sounds;
    return true;
}

float mpx_wall_vx(float vx)
{
    if (!(vx > 0.0f) || !s_guard.load(std::memory_order_relaxed)) return vx;
    const uint32_t now = now_ms();
    if (!s_tof.load(std::memory_order_relaxed) || now - s_mm_ms.load(std::memory_order_relaxed) > TOF_FRESH_MS) {
        s_blocked = false;
        return vx;
    }
    const float stop = static_cast<float>(s_stop_mm.load(std::memory_order_relaxed)) + vx * STOP_TIME_S +
                       (s_blocked.load(std::memory_order_relaxed) ? WALL_MARGIN_MM : 0);
    const bool hold = static_cast<float>(s_near_mm.load(std::memory_order_relaxed)) < stop;
    s_blocked = hold;
    if (!hold) return vx;
    s_held_ms = now ? now : 1;
    return 0.0f;
}

}  // extern "C"

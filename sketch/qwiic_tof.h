/* qwiic_tof.h -- the Modulino Distance's sensor (ST VL53L4CD, or VL53L4ED on newer ones), for qwiic.cpp only.
 *
 * The steps are ST's own driver's (vl53l4cd_config.h has its notice): boot, start-up table, one measurement for the
 * reference, then continuous ranging, 30 a second. Nothing here waits longer than a few ms at a time: the task
 * sleeps between two looks. */
#ifndef QWIIC_TOF_H
#define QWIIC_TOF_H
#include <Wire.h>
#include "shim_esp.h"
#include "vl53l4cd_config.h"

namespace tof {
constexpr uint8_t ADDR = 0x29;
constexpr int CLEAR_MM = 4000;             /* nothing in range: the sensor sees up to about 1.2 m */

inline bool rd(uint16_t reg, uint8_t *b, size_t n)
{
    const uint8_t r[2] = { static_cast<uint8_t>(reg >> 8), static_cast<uint8_t>(reg) };
    Wire1.beginTransmission(ADDR);
    Wire1.write(r, 2);
    if (Wire1.endTransmission() != 0) return false;
    if (Wire1.requestFrom(ADDR, n) != n) return false;
    for (size_t i = 0; i < n; ++i) b[i] = static_cast<uint8_t>(Wire1.read());
    return true;
}
inline bool rd16(uint16_t reg, uint16_t *v)
{
    uint8_t b[2];
    if (!rd(reg, b, 2)) return false;
    *v = static_cast<uint16_t>(b[0] << 8 | b[1]);
    return true;
}
inline bool wr(uint16_t reg, const uint8_t *b, size_t n)      /* n <= 4 */
{
    uint8_t t[6] = { static_cast<uint8_t>(reg >> 8), static_cast<uint8_t>(reg) };
    for (size_t i = 0; i < n && i < 4; ++i) t[2 + i] = b[i];
    Wire1.beginTransmission(ADDR);
    Wire1.write(t, 2 + n);
    return Wire1.endTransmission() == 0;
}
inline bool wr8(uint16_t reg, uint8_t v) { return wr(reg, &v, 1); }
inline bool wr16(uint16_t reg, uint16_t v)
{
    const uint8_t b[2] = { static_cast<uint8_t>(v >> 8), static_cast<uint8_t>(v) };
    return wr(reg, b, 2);
}

/* a measurement is waiting? (bit 0 of 0x31, against the polarity in 0x30) */
inline bool ready(bool *yes)
{
    uint8_t pol, st;
    if (!rd(0x0030, &pol, 1) || !rd(0x0031, &st, 1)) return false;
    *yes = (st & 1) == ((pol & 0x10) ? 0 : 1);
    return true;
}
inline bool wait_ready(int ms)
{
    for (int t = 0; t < ms; t += 5) {
        bool yes = false;
        if (!ready(&yes)) return false;
        if (yes) return true;
        vTaskDelay(5);
    }
    return false;
}

/* ST's SetRangeTiming for continuous ranging */
inline bool timing(uint32_t budget_ms)
{
    uint16_t osc = 0;
    if (!rd16(0x0006, &osc) || osc == 0) return false;
    const uint32_t macro = (2304u * (0x40000000u / osc)) >> 6;
    const uint32_t us = (budget_ms * 1000u - 2500u) << 12;
    const uint8_t zero[4] = { 0, 0, 0, 0 };
    if (!wr(0x006C, zero, 4)) return false;
    static const struct { uint16_t reg; uint32_t mul; } R[2] = { { 0x005E, 16 }, { 0x0061, 12 } };
    for (const auto &r : R) {
        const uint32_t d = (macro * r.mul) >> 6;
        if (d == 0) return false;
        uint32_t ls = (us + (d >> 1)) / d - 1u;
        uint16_t ms = 0;
        while (ls & 0xFFFFFF00u) { ls >>= 1; ++ms; }
        if (!wr16(r.reg, static_cast<uint16_t>(ms << 8 | (ls & 0xFFu)))) return false;
    }
    return true;
}

/* ADDR answers: is it this sensor, and does it start? */
inline bool begin()
{
    uint16_t id = 0;
    if (!rd16(0x010F, &id) || (id != 0xEBAA && id != 0xECAA)) return false;
    uint8_t boot = 0;
    for (int t = 0; t < 500 && boot != 3; t += 5) {
        if (!rd(0x00E5, &boot, 1)) return false;
        if (boot != 3) vTaskDelay(5);
    }
    if (boot != 3) return false;
    for (int r = 0x2D; r <= 0x87; ++r) {
        if (!wr8(static_cast<uint16_t>(r), VL53L4CD_CONFIG[r - 0x2D])) return false;
        if ((r & 15) == 0) vTaskDelay(1);
    }
    return wr8(0x0087, 0x40) && wait_ready(1000) && wr8(0x0086, 0x01) && wr8(0x0087, 0x00) &&
           wr8(0x0008, 0x09) && wr8(0x000B, 0x00) && wr16(0x0024, 0x0500) &&
           timing(33) && wr8(0x0087, 0x21);
}

/* 1 = a new distance in *mm (CLEAR_MM when nothing is in range), 0 = not yet, -1 = does not answer */
inline int poll(int *mm)
{
    bool yes = false;
    if (!ready(&yes)) return -1;
    if (!yes) return 0;
    uint8_t st = 0;
    uint16_t spads = 0, d = 0;
    if (!rd(0x0089, &st, 1) || !rd16(0x008C, &spads) || !rd16(0x0096, &d) || !wr8(0x0086, 0x01)) return -1;
    /* 9 = a good measurement (ST's status 0); the others: too weak, out of range, wrapped round */
    *mm = ((st & 0x1F) == 9 && (spads >> 8) != 0 && d < CLEAR_MM) ? d : CLEAR_MM;
    return 1;
}
}  // namespace tof
#endif

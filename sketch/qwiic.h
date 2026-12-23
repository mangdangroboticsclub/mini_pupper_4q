/* qwiic.h -- the UNO Q's Qwiic connector (Wire1): what is plugged in, and the Modulino LED Matrix, Buzzer
 * and Distance.
 *
 * The IMU is on the other bus (Wire, shim_i2c.cpp), so nothing here can hold it up. All Wire1 traffic is on one
 * low-priority task of its own, started the first time Linux asks (python/qwiic.py): a robot with nothing on the
 * connector never starts it. The functions below only leave a request or read the state: they are safe on the
 * Bridge's thread. */
#ifndef QWIIC_H
#define QWIIC_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#ifdef __cplusplus
extern "C" {
#endif

#define MPX_QW_MAX_COLS 512      /* the longest picture strip: ~83 letters, or 42 pictures */

/* The matrix shows a 12-column window onto a strip of columns (one byte each, bit 0 = the top LED). Every `ms` the
 * window moves `step` columns: 0 = one still picture, 1 = scrolling text, 12 = an animation. */
bool mpx_qwiic_put(int offset, const uint8_t *cols, size_t n);         /* a piece of the next strip */
bool mpx_qwiic_show(int cols, int step, int ms, bool loop, bool flip); /* show it; flip = mounted upside down */

/* scan = look for every device again. "matrix=1;bus=ok;scans=2;devs=39,6b;..." */
void mpx_qwiic_state(bool scan, char *out, size_t n);

/* the Buzzer: notes of 4 bytes, pitch (Hz, 0 = a rest) and length (ms), little-endian; n = 0 stops */
#define MPX_QW_MAX_NOTES 40
bool mpx_qwiic_tune(const uint8_t *notes, size_t n);

/* "Stop before walls": no forward speed when the Distance sees something nearer than stop_mm (plus what the robot
 * needs to stop from its speed). sounds: the Buzzer says so. */
bool mpx_qwiic_guard(bool on, int stop_mm, bool sounds);

/* What the walks ask at every step (robot.cpp, policy_run.cpp): the forward speed they may use, mm/s. Only reads two
 * numbers, never the bus. Backwards, sideways and turning are never held. With the switch off, no sensor or no
 * recent measurement it gives vx back: a comfort, not a safety device. */
float mpx_wall_vx(float vx_mm_s);

#ifdef __cplusplus
}
#endif
#endif

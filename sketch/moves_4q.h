/* moves_4q.h - what the Mini Pupper 4Q knows about its own moves (hand-written, not ported).
 *
 * tools/port_from_esp.py hooks this into the generated robot.cpp and mcu_http.cpp includes it, so it survives
 * a re-port. The presets themselves are in moves_4q_inc.h.
 */
#pragma once

#include <cstring>

/* Backflips that NEED a full battery. The 12.0 V limit (CONFIG_APP_BACKFLIP_MAX_MV, battery.cpp) is there for
 * the K7 flips, which over-rotate on a full battery; these ones turn over only on a full one, so the limit
 * does not refuse them. Plain "backflip" is the alias for backflip2 on the 4Q (robot.cpp BACKFLIP_DEFAULT,
 * set by port_from_esp.py), so it is one of them too. */
static inline bool mpx_4q_full_battery_move(const char *name)
{
    return name && (std::strcmp(name, "backflip2") == 0 || std::strcmp(name, "backflip") == 0);
}

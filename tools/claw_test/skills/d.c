#include "abi.h"
EXP(on_start) void on_start(void){ say("slow"); for (int i=0;i<200;i++){ if (robot_delay_ms(50) < 0) { say("cancelled"); return; } } }

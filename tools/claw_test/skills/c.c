#include "abi.h"
__attribute__((section(".custom_section.mpx"),used)) static const char manifest[] =
 "{\"slug\":\"moonwalk\",\"title\":\"Moonwalk\",\"description\":\"Slides backwards like Michael Jackson\",\"provides_gait\":\"moonwalk\",\"tags\":[\"dance\",\"moon walk\"],\"abi\":9}";
EXP(on_start) void on_start(void){ say("moonwalking"); robot_gait("init"); robot_delay_ms(50); }

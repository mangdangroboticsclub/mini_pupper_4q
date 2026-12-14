#include "abi.h"
__attribute__((section(".custom_section.mpx"),used)) static const char manifest[] = "{\"slug\":\"spinner\",\"behaviour\":true}";
volatile int x;
EXP(on_start) void on_start(void){ say("spinning"); for(;;){ x++; } }
EXP(on_stop) void on_stop(int reason){ sayi("stop_reason", reason); }

#include "abi.h"
__attribute__((section(".custom_section.mpx"),used)) static const char manifest[] =
 "{\"slug\":\"rl10test\",\"title\":\"RL ABI v10 test\",\"tags\":[\"test\",\"rl\",\"abi\"],\"abi\":10}";
EXP(on_start) void on_start(void){
  sayi("abi", mpx_abi_version());
  sayi("cmd_idle", mpx_rl_cmd(0.1f, 0.0f, 0.0f));
  sayi("sel_nope", mpx_rl_select("nope"));
  sayi("sel_empty", mpx_rl_select(""));
  sayi("sel", mpx_rl_select("walk"));
  sayi("start", mpx_rl_start(0.0f, 1.5f));
  sayi("start_twice", mpx_rl_start(0.0f, 1.0f));
  sayi("status_after_refused", mpx_rl_status());
  sayi("start_again", mpx_rl_start(0.0f, 1.0f));
  sayi("status", mpx_rl_status());
  sayi("cmd", mpx_rl_cmd(0.2f, 0.0f, 0.1f));
  if (mpx_param_i("do_stop", 0)) {
    sayi("stop_ret", mpx_rl_stop());
    sayi("status_after_stop", mpx_rl_status());
  }
  /* with do_stop=0: leave policy running so skill teardown must stop it */
}

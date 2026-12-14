#include "abi.h"
__attribute__((section(".custom_section.mpx"),used)) static const char manifest[] =
 "{\"slug\":\"abitest\",\"title\":\"ABI test\",\"description\":\"exercises the host functions\",\"tags\":[\"test\",\"abi\"],\"abi\":9}";
static float cmd[48]; static float rd[48]; static int ticks; static unsigned short px[200];
EXP(on_start) void on_start(void){
  sayi("abi", mpx_abi_version());
  sayi("n", mpx_param_i("n", 7));
  sayi("speed100", (int)(mpx_param_f("speed", 0.25f)*100));
  sayi("missing", mpx_param_i("missing", 42));
  robot_gait("init");
  sayi("badgait", robot_gait("nope"));
  for (int i=1;i<=12;i++) robot_set_servo_angle(i, i*100);
  robot_flush();
  float imu[6]; sayi("imu_rc", robot_imu_read(imu)); sayi("az100", (int)(imu[2]*100));
  int cfg[6]; robot_get_config(cfg); sayi("height", cfg[1]);
  char g[16]; int n = robot_get_gait(g, 16); g[n]=0; say(g);
  sayi("t3", robot_read_temperature(3));
  sayi("tc5", (int)mpx_read_temperature_c(5));
  sayi("stage_unlocked", servo_write_all(cmd, 12));
  sayi("lock", servo_lock());
  for (int i=0;i<12;i++){cmd[i*4]=135.0f+i; cmd[i*4+1]=0; cmd[i*4+2]=10; cmd[i*4+3]=1;}
  sayi("write_all", servo_write_all(cmd, 12));
  sayi("read_all", servo_read_all(rd)); sayi("rd0x100", (int)(rd[0]*100)); sayi("rd47", (int)rd[47]);
  sayi("gain", servo_set_gain(2, 5, 1.5f));
  servo_unlock();
  sayi("take_joints", mpx_control_take(3));
  sayi("ik_busy", robot_ik_fr(1,2,3));
  sayi("pose_busy", robot_set_body_pose(1,2,3));
  display_text(10,20,"hello",0xFFFFFF,1,0,0);
  for (int i=0;i<200;i++) px[i]=0x1234;
  sayi("blit", display_blit(0,0,100,2,px,400));
  display_show(500);
  sayi("emotion_bad", display_show_emotion("grumpy"));
  sayi("fs_w", fs_write("/data/x.txt", "abc", 3));
  char b[8]; sayi("fs_r", fs_read("/data/x.txt", b, 8));
  robot_delay_ms(30);
  mpx_overlay(4, 2.5f);
  mpx_tick_every(20);
}
EXP(on_tick) void on_tick(int period){ if (++ticks >= 5) { sayi("ticks", ticks); mpx_tick_stop(); } }
EXP(on_stop) void on_stop(int reason){ sayi("stop_reason", reason); }

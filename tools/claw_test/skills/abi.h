#define IMP(n) __attribute__((import_module("env"),import_name(#n)))
#define EXP(n) __attribute__((export_name(#n)))
IMP(robot_gait) int robot_gait(const char*);
IMP(robot_set_servo_angle) int robot_set_servo_angle(int,int);
IMP(robot_flush) int robot_flush(void);
IMP(robot_delay_ms) int robot_delay_ms(int);
IMP(print) int print(const char*, int);
IMP(mpx_param_f) float mpx_param_f(const char*, float);
IMP(mpx_param_i) int mpx_param_i(const char*, int);
IMP(robot_imu_read) int robot_imu_read(float*);
IMP(robot_get_config) int robot_get_config(int*);
IMP(robot_get_gait) int robot_get_gait(char*, int);
IMP(servo_lock) int servo_lock(void);
IMP(servo_write_all) int servo_write_all(const float*, int);
IMP(servo_read_all) int servo_read_all(float*);
IMP(servo_unlock) int servo_unlock(void);
IMP(servo_set_gain) int servo_set_gain(int,int,float);
IMP(mpx_control_take) int mpx_control_take(int);
IMP(mpx_tick_every) int mpx_tick_every(int);
IMP(mpx_tick_stop) int mpx_tick_stop(void);
IMP(mpx_overlay) int mpx_overlay(int,float);
IMP(mpx_millis) int mpx_millis(void);
IMP(display_text) int display_text(int,int,const char*,int,int,int,int);
IMP(display_show) int display_show(int);
IMP(display_blit) int display_blit(int,int,int,int,const void*,int);
IMP(fs_write) int fs_write(const char*, const void*, int);
IMP(fs_read) int fs_read(const char*, void*, int);
IMP(mpx_abi_version) int mpx_abi_version(void);
IMP(mpx_rl_select) int mpx_rl_select(const char*);
IMP(mpx_rl_start) int mpx_rl_start(float,float);
IMP(mpx_rl_cmd) int mpx_rl_cmd(float,float,float);
IMP(mpx_rl_stop) int mpx_rl_stop(void);
IMP(mpx_rl_status) int mpx_rl_status(void);
IMP(robot_ik_fr) int robot_ik_fr(float,float,float);
IMP(robot_set_body_pose) int robot_set_body_pose(float,float,float);
IMP(robot_read_temperature) int robot_read_temperature(int);
IMP(mpx_read_temperature_c) float mpx_read_temperature_c(int);
IMP(display_show_emotion) int display_show_emotion(const char*);
static int slen(const char*s){int n=0;while(s[n])n++;return n;}
static void say(const char*s){print(s,slen(s));}
static void sayi(const char*k,int v){char b[64];int n=0;while(*k)b[n++]=*k++;b[n++]='=';if(v<0){b[n++]='-';v=-v;}char t[12];int m=0;do{t[m++]='0'+v%10;v/=10;}while(v);while(m)b[n++]=t[--m];b[n]=0;say(b);}

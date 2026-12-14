/* tools/claw_test: the C entry points the Python tests call (sketch.ino's mp_sk / mp_tool* wrappers) */
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <string>
#include <vector>
void mpx_skill_host_init();
void mpx_skill_host_poll(uint32_t now_ms);
void mpx_skill_host_run(const uint8_t *data, size_t len, uint32_t now_ms, std::vector<uint8_t> &out);
bool mpx_tool_put(int offset, const uint8_t *data, size_t len);
std::string mpx_tool_run(const char *name);
size_t mpx_tool_more(int offset, uint8_t *out, size_t cap);
static uint32_t g_ms = 0;
extern "C" {
int emu_sk(const uint8_t *req, int n, uint8_t *out, int cap) { std::vector<uint8_t> o; mpx_skill_host_run(req, (size_t)n, g_ms, o); int k = (int)o.size() < cap ? (int)o.size() : cap; memcpy(out, o.data(), k); return (int)o.size(); }
void emu_init() { mpx_skill_host_init(); }
void emu_poll(uint32_t ms) { g_ms = 0; mpx_skill_host_poll(ms); }
int emu_tool_put(int off, const uint8_t *d, int n) { return mpx_tool_put(off, d, (size_t)n); }
int emu_tool(const char *name, char *out, int cap) { std::string s = mpx_tool_run(name); snprintf(out, cap, "%s", s.c_str()); return (int)s.size(); }
int emu_tool_more(int off, uint8_t *out, int cap) { return (int)mpx_tool_more(off, out, (size_t)cap); }
}

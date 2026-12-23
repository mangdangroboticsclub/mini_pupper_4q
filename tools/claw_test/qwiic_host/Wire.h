/* host stand-in for the core's Wire.h: Wire1 with a simulated Modulino LED Matrix on it (host.cpp) */
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <vector>
struct FakeWire {
    void begin();
    void setClock(uint32_t hz);
    void beginTransmission(uint8_t a);
    size_t write(const uint8_t *b, size_t n);
    uint8_t endTransmission();
    size_t requestFrom(uint8_t a, size_t n);
    int read();
    uint8_t addr = 0;
    std::vector<uint8_t> tx, rx;
};
extern FakeWire Wire1;

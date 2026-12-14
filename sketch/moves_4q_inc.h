/* moves_4q_inc.h - frame presets of the Mini Pupper 4Q only (hand-written, not ported).
 *
 * Included by the generated moves_mpe_inc.h just before BF_PRESETS (tools/port_from_esp.py), whose last row is
 * MOVES_4Q_BF_PRESETS: the same format and the same player (bf_play) as the presets there.
 */
#pragma once

/* Backflip 2 ("backflip2"): a maker's backflip table (Japanese keyframe tool, "バク転"), imported from
 * backflip_maker.wasm / backflip_maker.c (2026-12-08). The maker gave paw positions from the hip; the .c turned
 * them into servo ticks from the stand with the firmware's leg IK (frames 5-6 put the front paws over the
 * shoulders). Same 9-frame shape as K7 405 L2D3: frame f+1 starts move[f] + hold[f] after frame f, straight
 * ramps, the last frame is the stand. The wasm's frame 0 (the stand, +-1 tick of noise) is the exact stand here.
 * L2D3's +6 ms after frame 5 is already in hold[5] (100 ms), so no extra shift.
 * Maker's MuJoCo results: 12.0 V 1/4 upright, 12.6 V 2/4, 13.2 V 4/4, 14.5 V 4/4; on the Normal servo setting
 * (~11.1 V) it never turns over (~210 deg, lands on its back). So: Strong (bf_play pushes it) AND a full
 * battery - which is why moves_4q.h exempts it from the 12.0 V backflip limit. */
static const uint16_t BF_4Q1_REF[13] =
    {    0,  425,  514,  658,  495,  507,  367,  504,  590,  455,  499,  512,  603 };
static const int16_t BF_4Q1_DELTA[8][13] = {
    {   0,    0,  -91, -229,    0,   93,  229,    0, -138,  -72,    0,  137,   71},
    {   0,    0, -150,   63,    0,  150,  -64,    0, -144,  -46,    0,  143,   45},
    {   0,    0, -200,    9,    0,  200,   -9,    0, -239,   -6,    0,  238,    6},
    {   0,    0, -395, -448,    0,  396,  447,    0,  182,  388,    0, -182, -389},
    {   0,    0, -361, -447,    0,  361,  460,    0, -243,  -34,    0,  243,   33},
    {   0,    0,   74,  -40,    0,  -73,   40,    0,  227,  120,    0, -228, -122},
    {   0,    0,  149,   -9,    0, -147,    9,    0,  227,  118,    0, -227, -119},
    {   0,    0,    0,    0,    0,    1,   -1,    0,   -1,   -1,    0,    0,    0},
};
static const uint16_t BF_4Q1_MOVE [9] = {  1000,   600,    16,    20,    61,    67,    33,   109,   600 };
static const uint16_t BF_4Q1_DELAY[9] = {   500,   300,    20,    52,    41,   100,    44,   162,   300 };
static const uint8_t  BF_4Q1_BLEND[9] = {   100,   100,   100,   100,   100,   100,   100,   100,   100 };

/* Side flip ("sideflip") and Side flip right ("sideflip_right"), from minipupperesp (2026-12-09 / 12-10):
 * a full sideways roll back onto the paws. "sideflip" rolls over the robot's LEFT side (minipupperesp BF_T81,
 * firmware-dev BF_T15): crouch with the feet in, the right legs push (it rolls up onto its left legs), the left
 * legs push (flight, upside down), tuck, reach splayed, the left legs kick the last 90 deg onto the paws.
 * Sim upright 24/24 (6 servo models x 11.5-13.2 V); real robot 3 of 4 on Strong. "sideflip_right" is the same
 * table mirrored left <-> right (minipupperesp BF_T99): each leg takes its partner's values, all three joints
 * negated, so it rolls over its RIGHT side. Same timing, Strong (bf_play pushes it). Unlike the backflips these
 * MOVE THE HIPS (<= 71 ticks) - bf_play plays every joint of the table, so nothing to unlock here.
 * Not under the 12.0 V backflip limit (the name does not start with "backflip"): the sim lands it from 11.5 V. */
static const int16_t BF_4Q2_DELTA[7][13] = {
    {   0,    28,    83,   -32,   -17,   -83,    32,   -28,    83,   -32,    17,   -83,    32},
    {   0,     8,   -31,    98,   -57,   -42,    15,    -8,   -31,    98,    57,   -42,    15},
    {   0,     0,   117,   -39,    81,   105,   -92,     0,   117,   -39,   -81,   105,   -92},
    {   0,     0,   178,   -27,     0,  -178,    28,     0,   178,   -27,     0,  -178,    28},
    {   0,   -71,    69,   -27,    71,   -69,    27,    71,    69,   -27,   -71,   -69,    27},
    {   0,   -61,     8,     6,    35,   -37,    12,    61,     8,     6,   -35,   -37,    12},
    {   0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0},
};
static const int16_t BF_4Q3_DELTA[7][13] = {
    {   0,    17,    83,   -32,   -28,   -83,    32,   -17,    83,   -32,    28,   -83,    32},
    {   0,    57,    42,   -15,    -8,    31,   -98,   -57,    42,   -15,     8,    31,   -98},
    {   0,   -81,  -105,    92,     0,  -117,    39,    81,  -105,    92,     0,  -117,    39},
    {   0,     0,   178,   -28,     0,  -178,    27,     0,   178,   -28,     0,  -178,    27},
    {   0,   -71,    69,   -27,    71,   -69,    27,    71,    69,   -27,   -71,   -69,    27},
    {   0,   -35,    37,   -12,    61,    -8,    -6,    35,    37,   -12,   -61,    -8,    -6},
    {   0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0,     0},
};
static const uint16_t BF_4Q2_MOVE [8] = {  1000,   500,    75,    43,   100,    24,   158,   600 };
static const uint16_t BF_4Q2_DELAY[8] = {   500,   300,    22,   136,   166,   170,   152,   300 };
static const uint8_t  BF_4Q2_BLEND[8] = {   100,   100,   100,   100,   100,   100,   100,   100 };

#define MOVES_4Q_BF_PRESETS \
    { "backflip2", "Backflip 2: a maker's table (backflip_maker.wasm), Strong + a FULL battery " \
                   "(sim 4/4 from 13.2 V; on a low battery it lands on its back)", 9, \
      BF_4Q1_REF, &BF_4Q1_DELTA[0][0], BF_4Q1_MOVE, BF_4Q1_DELAY, BF_4Q1_BLEND, 0, 0 }, \
    { "sideflip", "Side flip: a full sideways roll over its left side, back onto its paws (minipupperesp, Strong)", 8, \
      BF_4Q1_REF, &BF_4Q2_DELTA[0][0], BF_4Q2_MOVE, BF_4Q2_DELAY, BF_4Q2_BLEND, 0, 0 }, \
    { "sideflip_right", "Side flip right: the side flip mirrored, rolls over its right side (minipupperesp, Strong)", 8, \
      BF_4Q1_REF, &BF_4Q3_DELTA[0][0], BF_4Q2_MOVE, BF_4Q2_DELAY, BF_4Q2_BLEND, 0, 0 },

import assert from "node:assert/strict";
import test from "node:test";
import { DEFAULT_RL_PINNED, RL_ACTIONS, normalizeRlPins } from "../src/lib/rlActions.js";

test("RL home defaults preserve Balance and Stairs", () => {
  assert.deepEqual(normalizeRlPins(null), ["rl_balance", "rl_stairs"]);
  assert.deepEqual(DEFAULT_RL_PINNED, ["rl_balance", "rl_stairs"]);
});

test("saved RL pins keep their order and allow an empty section", () => {
  assert.deepEqual(normalizeRlPins(["rl_stairs", "rl_balance"]), ["rl_stairs", "rl_balance"]);
  assert.deepEqual(normalizeRlPins([]), []);
});

test("saved RL pins discard duplicates and unknown actions", () => {
  assert.deepEqual(normalizeRlPins(["rl_stairs", "rl_climb", "rl_stairs"]), ["rl_stairs"]);
});

test("every pinnable RL action has a distinct home tile and run", () => {
  assert.equal(new Set(RL_ACTIONS.map((action) => action.id)).size, RL_ACTIONS.length);
  assert.equal(new Set(RL_ACTIONS.map((action) => action.run)).size, RL_ACTIONS.length);
  assert.deepEqual(RL_ACTIONS.map((action) => action.run), ["balance", "stairs"]);
});

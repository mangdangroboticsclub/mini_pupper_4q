import assert from "node:assert/strict";
import test from "node:test";
import { hasStopTarget, stopIndefiniteActivities, stopTargetLabel } from "../src/lib/stopActions.js";

const ok = () => ({ ok: true, status: 200 });

test("the Stop FAB only has a target for an unlimited skill or active RL policy", () => {
  assert.equal(hasStopTarget({}), false);
  assert.equal(hasStopTarget({ stop_required: true }), false);
  assert.equal(hasStopTarget({ infinite_skill_running: true }), true);
  assert.equal(hasStopTarget({ rl_policy_running: true }), true);
  assert.equal(stopTargetLabel({ infinite_skill_running: true }), "skill");
  assert.equal(stopTargetLabel({ rl_policy_running: true }), "RL policy");
  assert.equal(stopTargetLabel({ infinite_skill_running: true, rl_policy_running: true }), "skill and RL policy");
});

test("an unlimited WASM skill is stopped through the skill endpoint", async () => {
  const calls = [];
  const count = await stopIndefiniteActivities(
    { infinite_skill_running: true },
    async (url, options) => { calls.push({ url, options }); return ok(); },
  );
  assert.equal(count, 1);
  assert.deepEqual(calls, [{ url: "/v1/skills/stop", options: { method: "POST" } }]);
});

test("an active RL policy is stopped through the policy endpoint", async () => {
  const calls = [];
  await stopIndefiniteActivities(
    { rl_policy_running: true },
    async (url, options) => { calls.push({ url, options }); return ok(); },
  );
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/v1/policy");
  assert.deepEqual(JSON.parse(calls[0].options.body), { action: "stop" });
});

test("a skill-owned RL run stops both the policy and its skill", async () => {
  const urls = [];
  const count = await stopIndefiniteActivities(
    { infinite_skill_running: true, rl_policy_running: true },
    async (url) => { urls.push(url); return ok(); },
  );
  assert.equal(count, 2);
  assert.deepEqual(urls, ["/v1/policy", "/v1/skills/stop"]);
});

test("stop failures are surfaced and no empty request is sent", async () => {
  let calls = 0;
  assert.equal(await stopIndefiniteActivities({}, async () => { calls++; return ok(); }), 0);
  assert.equal(calls, 0);
  await assert.rejects(
    stopIndefiniteActivities({ infinite_skill_running: true }, async () => ({ ok: false, status: 503 })),
    /Couldn't stop the skill \(503\)/,
  );
});

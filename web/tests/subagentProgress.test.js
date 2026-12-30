import assert from "node:assert/strict";
import test from "node:test";

import {
  applySubagentEvent,
  finishSubagentReporting,
} from "../src/lib/chat/subagentProgress.js";

function event(phase, extra = {}) {
  return {
    type: "subagent",
    session_id: "conversation-1",
    agent_id: "conversation-1:subagent_00",
    phase,
    status: phase === "complete" ? "completed" : "running",
    ...extra,
  };
}

test("spawn and working updates create one persistent transcript item", () => {
  const original = [{ role: "user", text: "Make a sound skill" }];
  let messages = applySubagentEvent(original, event("spawn", {
    agent_type: "skill_creator",
    task: "Create and verify a sound skill",
  }), 1000);
  assert.notEqual(messages, original);
  assert.equal(original.length, 1);
  assert.equal(messages[1].role, "subagent");
  assert.equal(messages[1].task, "Create and verify a sound skill");
  assert.equal(messages[1].agentType, "skill_creator");

  messages = applySubagentEvent(messages, event("step", { text: "[Round 1] Creating skill files" }), 2000);
  messages = applySubagentEvent(messages, event("step", { text: "[Round 2] Verifying the WASM module" }), 3000);
  assert.equal(messages.length, 2);
  assert.equal(messages[1].steps.length, 2);
  assert.equal(messages[1].status, "running");
  assert.deepEqual(messages[1].steps.map((step) => step.seq), [1, 2]);
});

test("completion retains the final report and ignores late working steps", () => {
  let messages = applySubagentEvent([], event("spawn", { task: "Build skill" }), 1000);
  messages = applySubagentEvent(messages, event("step", { text: "Writing /skills/beep.wasm" }), 2000);
  messages = applySubagentEvent(messages, event("complete", {
    text: "Created /skills/beep.wasm and verified that it starts.",
  }), 3000);
  assert.equal(messages[0].status, "completed");
  assert.match(messages[0].result, /verified/);
  const terminal = applySubagentEvent(messages, event("step", { text: "Late duplicate" }), 4000);
  assert.equal(terminal, messages);
  assert.equal(messages[0].steps.length, 1);
});

test("main-agent review state closes when its final reply arrives", () => {
  let messages = applySubagentEvent([], event("complete", { text: "Skill ready" }), 1000);
  messages = applySubagentEvent(messages, event("reporting", {
    status: "reporting",
    text: "Pupper is reviewing the result.",
  }), 2000);
  assert.equal(messages[0].status, "reporting");
  assert.equal(messages[0].result, "Skill ready");
  const finished = finishSubagentReporting(messages);
  assert.equal(finished[0].status, "completed");
  assert.equal(finishSubagentReporting(finished), finished);
});

test("completion can arrive after reporting without losing its result", () => {
  let messages = applySubagentEvent([], event("reporting", { status: "reporting" }), 1000);
  messages = applySubagentEvent(messages, event("complete", { text: "Created the requested skill" }), 2000);
  assert.equal(messages[0].status, "completed");
  assert.equal(messages[0].result, "Created the requested skill");
});

test("errors and independent subagents retain separate state", () => {
  let messages = applySubagentEvent([], event("spawn", { task: "First" }), 1000);
  messages = applySubagentEvent(messages, event("spawn", {
    agent_id: "conversation-1:subagent_01",
    task: "Second",
  }), 1100);
  messages = applySubagentEvent(messages, event("complete", {
    status: "error",
    text: "WASM verification failed",
  }), 2000);
  assert.equal(messages[0].status, "error");
  assert.equal(messages[0].result, "WASM verification failed");
  assert.equal(messages[1].status, "running");
});

test("invalid or unrelated frames do not change the transcript", () => {
  const messages = [{ role: "user", text: "Hello" }];
  assert.equal(applySubagentEvent(messages, { type: "step", text: "Main step" }), messages);
  assert.equal(applySubagentEvent(messages, event("step", { agent_id: "" })), messages);
});

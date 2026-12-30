import assert from "node:assert/strict";
import test from "node:test";
import {
  deleteSkillFiles,
  installMotionSkill,
  installOnlyScripts,
  skillIconUrl,
  isSkillMove,
  marketplaceSkillType,
  normalizeDeployedSkills,
  prettySkillName,
  reconcileDeployedSkills,
  registryEntryForSkill,
  registryRunName,
  runActionMove,
  runSkill,
  skillActionId,
  skillActionsFromInstalled,
  skillActionsFromRegistry,
  skillPathsFromScripts,
  skillRunNameFromPaths,
  waitForSkillFiles,
} from "../src/lib/skillActions.js";

test("registry entries become distinct runnable quick actions", () => {
  const actions = skillActionsFromRegistry([
    { slug: "moonwalk", file: "/moonwalk.wasm" },
    { slug: "broken", file: "/broken.mpxe", valid: false },
    { file: "/spin-fast.wasm" },
    { slug: "moonwalk", file: "/duplicate.wasm" },
    {},
  ]);
  assert.deepEqual(actions, [
    { id: "skill:moonwalk.wasm", label: "Moonwalk", emoji: "⚡", category: "skill", runName: "moonwalk.wasm" },
    { id: "skill:spin-fast.wasm", label: "Spin Fast", emoji: "⚡", category: "skill", runName: "spin-fast.wasm" },
    { id: "skill:duplicate.wasm", label: "Duplicate", emoji: "⚡", category: "skill", runName: "duplicate.wasm" },
  ]);
  assert.notEqual(skillActionId("paw"), "paw");
});

test("fresh deployments are pinnable before the next registry scan", () => {
  const actions = skillActionsFromInstalled(
    [{ slug: "paw", file: "/paw.mpxe" }],
    { first: ["/paw.mpxe"], second: ["/notes.txt", "/spin.wasm"] },
  );
  assert.deepEqual(actions.map((action) => action.runName), ["paw", "spin.wasm"]);
  assert.equal(actions[1].id, "skill:spin.wasm");
});

test("only documented Web and Move marketplace types are classified", () => {
  assert.equal(marketplaceSkillType({ skill_type: "awa" }), "awa");
  assert.equal(marketplaceSkillType({ skill_type: "WASM" }), "wasm");
  assert.equal(marketplaceSkillType({ skill_type: "lua" }), null);
  assert.equal(marketplaceSkillType({}), null);
});

test("registry names and display labels handle files and slugs", () => {
  assert.equal(registryRunName({ file: "/give_paw.wasm" }), "give_paw.wasm");
  assert.equal(registryRunName({ slug: "paw", file: "/give_paw.wasm" }), "paw");
  assert.equal(registryRunName({}), null);
  assert.equal(prettySkillName("give_paw.wasm"), "Give Paw");
});

test("quick actions start skills through the skill API", async () => {
  let request;
  const response = await runSkill("moonwalk", async (url, options) => {
    request = { url, options };
    return { ok: true, status: 200 };
  });
  assert.equal(response.ok, true);
  assert.equal(request.url, "/v1/skills/run");
  assert.equal(request.options.method, "POST");
  assert.deepEqual(JSON.parse(request.options.body), { skill: "moonwalk" });
});

test("skill execution reports conflicts and other HTTP failures", async () => {
  await assert.rejects(
    runSkill("moonwalk", async () => ({ ok: false, status: 409 })),
    /Another skill is running/,
  );
  await assert.rejects(
    runSkill("moonwalk", async () => ({ ok: false, status: 500 })),
    /Couldn't start skill \(500\)/,
  );
  await assert.rejects(runSkill(null), /not installed/);
});

test("deployment paths support fs.write and legacy file_write", () => {
  const paths = skillPathsFromScripts([
    'fs.write("/moonwalk.mpxe", bytes)',
    "fs . write( '/spin.wasm', bytes )",
    'file_write("/moonwalk.mpxe", bytes)',
    'fs.write(dynamic_path, bytes)',
  ]);
  assert.deepEqual(paths, ["/moonwalk.mpxe", "/spin.wasm"]);
  assert.equal(skillRunNameFromPaths(["/notes.txt", "/spin.wasm"]), "spin.wasm");
  assert.equal(skillRunNameFromPaths([]), null);
});

test("skill runner waits for asynchronously deployed files", async () => {
  let polls = 0;
  await waitForSkillFiles(["/moonwalk.mpxe"], {
    fetchImpl: async (url) => {
      assert.equal(url, "/v1/skills/registry");
      polls += 1;
      return {
        ok: true,
        json: async () => ({ skills: polls < 2 ? [] : [{ file: "/moonwalk.mpxe" }] }),
      };
    },
    attempts: 3,
    intervalMs: 0,
    sleep: async () => {},
  });
  assert.equal(polls, 2);
});

test("skill install rejects files that fail firmware authentication", async () => {
  await assert.rejects(
    waitForSkillFiles(["/wrong-robot.mpxe"], {
      fetchImpl: async () => ({
        ok: true,
        json: async () => ({ skills: [{ file: "/wrong-robot.mpxe", valid: false, error: "encrypted skill failed authentication" }] }),
      }),
    }),
    /failed authentication/,
  );
});

test("skill runner reports missing or timed-out deployments", async () => {
  await assert.rejects(
    waitForSkillFiles(["/readme.txt"], { fetchImpl: async () => assert.fail("should not poll") }),
    /did not include a motion skill file/,
  );
  await assert.rejects(
    waitForSkillFiles(["/moonwalk.mpxe"], {
      fetchImpl: async () => ({ ok: true, json: async () => ({ skills: [] }) }),
      attempts: 2,
      intervalMs: 0,
      sleep: async () => {},
    }),
    /did not index the skill/,
  );
});

test("boot reconciliation keeps installed packages and drops stale browser state", () => {
  const deployed = {
    installed: ["moonwalk.mpxe", "/notes.txt", "/notes.txt"],
    deleted: ["/old.mpxe"],
    invalid: "not-a-path-list",
  };
  assert.deepEqual(
    reconcileDeployedSkills(deployed, [{ file: "/moonwalk.mpxe" }]),
    { installed: ["/moonwalk.mpxe", "/notes.txt"] },
  );
  assert.deepEqual(reconcileDeployedSkills(deployed, []), {});
  assert.deepEqual(normalizeDeployedSkills(null), {});
  assert.deepEqual(normalizeDeployedSkills({ bad: null, alsoBad: [null], good: ["spin.wasm"] }), {
    good: ["/spin.wasm"],
  });
});

test("Store packages match exact registry files instead of filename prefixes", () => {
  const registry = [
    { slug: "paw", file: "/paw.mpxe" },
    { slug: "other", file: "/paw-advanced.mpxe" },
  ];
  assert.equal(registryEntryForSkill(registry, "vendor~paw-advanced").file, "/paw-advanced.mpxe");
  assert.equal(registryEntryForSkill(registry, "vendor~renamed", ["paw.mpxe"]).slug, "paw");
  assert.equal(registryEntryForSkill(registry, "vendor~pa"), null);
  assert.equal(registryEntryForSkill([
    { slug: "same", file: "/one.mpxe" },
    { slug: "same", file: "/two.mpxe" },
  ], "vendor~same"), null);
});

test("install scripts run only file writes and never wasm.run from deploy steps", () => {
  const storeSteps = [
    "local i = fs.info(); print('FS: ' .. i.used .. '/' .. i.total)",
    'do local raw = "x"; local ok = fs.write("/moonwalk.mpxe", raw) end',
    "if fs.exists('/moonwalk.mpxe') then print('ok'); wasm.run('/moonwalk.mpxe', 'on_start') else print('bad') end",
  ];
  const kept = installOnlyScripts(storeSteps);
  assert.equal(kept.length, 1);
  assert.match(kept[0], /fs\.write/);
  assert.doesNotMatch(kept.join("\n"), /wasm\.run/);
  assert.deepEqual(installOnlyScripts(['fs.write("/a.wasm", x); wasm.run("/a.wasm", "on_start")']), ['fs.write("/a.wasm", x)']);
});

test("skill icon url allows http(s) or root-relative URLs and rejects unsafe schemes", () => {
  assert.equal(skillIconUrl({ icon_url: " https://media.mangdang.org/icon.webp " }), "https://media.mangdang.org/icon.webp");
  assert.equal(skillIconUrl("/icons/moonwalk.png"), "/icons/moonwalk.png");
  assert.equal(skillIconUrl("http://192.168.1.112/icon.png"), "http://192.168.1.112/icon.png");
  assert.equal(skillIconUrl("javascript:alert(1)"), "");
  assert.equal(skillIconUrl({ icon_url: "data:text/html,x" }), "");
  assert.equal(skillIconUrl({}), "");
});

test("Move install records paths, runs only file-write steps, and waits for indexing", async () => {
  const events = [];
  const scripts = [
    'fs.write("/notes.txt", "x")',
    'fs.write("/moonwalk.mpxe", bytes)',
  ];
  const result = await installMotionSkill("vendor~moonwalk", {
    deploySkill: async () => ({ skills: [{ version: "1.4.0", commands: scripts.map((script) => ({ script })) }] }),
    onPaths: (paths) => events.push(["paths", paths]),
    enqueueLua: async (script) => events.push(["enqueue", script]),
    fetchImpl: async () => ({
      ok: true,
      json: async () => ({ skills: [{ file: "/moonwalk.mpxe" }] }),
    }),
    attempts: 1,
  });
  assert.deepEqual(result.paths, ["/notes.txt", "/moonwalk.mpxe"]);
  assert.equal(result.version, "1.4.0");
  assert.deepEqual(events.map((event) => event[0]), ["paths", "enqueue", "enqueue"]);
});

test("Move install from a Store deploy payload downloads the file without running it", async () => {
  const queued = [];
  const b64 = "AAAA";
  const scripts = [
    "local i = fs.info(); print('FS: ' .. i.used .. '/' .. i.total)",
    `do\n  local b64 = [[${b64}]]\n  local raw = crypto.base64_decode(b64)\n  local ok = fs.write("/glitch_reboot.wasm", raw)\n  print("write=" .. tostring(ok))\nend`,
    "if fs.exists('/glitch_reboot.wasm') then print('deployed'); wasm.run('/glitch_reboot.wasm', 'on_start') else print('failed') end",
  ];
  const result = await installMotionSkill("vendor~glitch_reboot", {
    deploySkill: async () => ({ skills: [{ version: "1.2.0", commands: scripts.map((script) => ({ script })) }] }),
    enqueueLua: async (script) => { queued.push(script); },
    fetchImpl: async () => ({ ok: true, json: async () => ({ skills: [{ file: "/glitch_reboot.wasm" }] }) }),
    attempts: 1,
  });
  assert.deepEqual(queued, [scripts[1]]);
  assert.deepEqual(result.paths, ["/glitch_reboot.wasm"]);
  assert.equal(result.version, "1.2.0");
});

test("Move install rejects payloads without a skill before queueing Lua", async () => {
  let queued = false;
  await assert.rejects(
    installMotionSkill("bad", {
      deploySkill: async () => ({ skills: [{ commands: [{ script: 'fs.write("/notes.txt", "x")' }] }] }),
      enqueueLua: async () => { queued = true; },
    }),
    /did not include a motion skill file/,
  );
  assert.equal(queued, false);
});

test("skill deletion checks every response and stops on the first failure", async () => {
  const deleted = [];
  await assert.rejects(
    deleteSkillFiles(["moonwalk.mpxe", "/notes.txt"], {
      fetchImpl: async (_url, options) => {
        const path = JSON.parse(options.body).path;
        deleted.push(path);
        return path === "/moonwalk.mpxe"
          ? { ok: false, status: 500, text: async () => "flash error" }
          : { ok: true };
      },
    }),
    /Couldn't delete \/moonwalk.mpxe \(500\): flash error/,
  );
  assert.deepEqual(deleted, ["/notes.txt", "/moonwalk.mpxe"]);
});

test("failed auxiliary deletion leaves the skill file for a complete retry", async () => {
  const deleted = [];
  await assert.rejects(
    deleteSkillFiles(["moonwalk.mpxe", "/notes.txt"], {
      fetchImpl: async (_url, options) => {
        const path = JSON.parse(options.body).path;
        deleted.push(path);
        return path === "/notes.txt"
          ? { ok: false, status: 500, text: async () => "flash error" }
          : { ok: true };
      },
    }),
    /Couldn't delete \/notes.txt/,
  );
  assert.deepEqual(deleted, ["/notes.txt"]);
});

test("isSkillMove tells skills and file moves from built-in gaits", () => {
  assert.equal(isSkillMove({ id: "jump", category: "gait" }), false);
  assert.equal(isSkillMove({ id: "skill:moonwalk", category: "skill", runName: "moonwalk" }), true);
  assert.equal(isSkillMove({ id: "custom_1", category: "skill", filePath: "/dance.lua" }), true);
  assert.equal(isSkillMove(undefined), false);
});

test("runActionMove runs skills, wasm files and Lua files on the right endpoint", async () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push([url, JSON.parse(options.body)]); return { ok: true }; };
  await runActionMove({ category: "skill", runName: "moonwalk" }, fetchImpl);
  await runActionMove({ category: "skill", filePath: "/skills/hop.mpxe", fileType: "mpxe" }, fetchImpl);
  await runActionMove({ category: "skill", filePath: "/dance.lua", fileType: "lua" }, fetchImpl);
  assert.deepEqual(calls, [
    ["/v1/skills/run", { skill: "moonwalk" }],
    ["/v1/skills/run", { skill: "skills/hop.mpxe" }],
    ["/v1/lua/run", { path: "/dance.lua", async: true }],
  ]);
  await assert.rejects(
    runActionMove({ filePath: "/dance.lua" }, async () => ({ ok: false, status: 409 })),
    /Another script is running/,
  );
});

test("a Store download's files are approved ahead on the robot, then the approval is cleared", async () => {
  const events = [];
  await installMotionSkill("vendor~moonwalk", {
    deploySkill: async () => ({ skills: [{ commands: [{ script: 'fs.write("/moonwalk.mpxe", "x")' }] }] }),
    grantWrites: async (paths) => { events.push(["grant", paths]); return true; },
    enqueueLua: async () => events.push(["enqueue"]),
    fetchImpl: async () => ({ ok: true, json: async () => ({ skills: [{ file: "/moonwalk.mpxe" }] }) }),
    attempts: 1,
  });
  assert.deepEqual(events, [["grant", ["/moonwalk.mpxe"]], ["enqueue"], ["grant", []]]);
});

test("an older robot without the approval route still installs (it prompts)", async () => {
  const events = [];
  await installMotionSkill("vendor~moonwalk", {
    deploySkill: async () => ({ skills: [{ commands: [{ script: 'fs.write("/moonwalk.mpxe", "x")' }] }] }),
    grantWrites: async (paths) => { events.push(["grant", paths]); return false; },
    enqueueLua: async () => events.push(["enqueue"]),
    fetchImpl: async () => ({ ok: true, json: async () => ({ skills: [{ file: "/moonwalk.mpxe" }] }) }),
    attempts: 1,
  });
  assert.deepEqual(events, [["grant", ["/moonwalk.mpxe"]], ["enqueue"]]);
});

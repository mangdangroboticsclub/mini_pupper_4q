import test from "node:test";
import assert from "node:assert/strict";

import {
  abiCompatibility,
  abiVersion,
  fetchHostAbi,
  hostAbiFromPayload,
  readEmbeddedMpxManifest,
} from "../src/lib/skillCompatibility.js";
import {
  runSkill,
  skillActionsFromInstalled,
  skillActionsFromRegistry,
} from "../src/lib/skillActions.js";

function uleb(value) {
  const out = [];
  do {
    let byte = value & 0x7f;
    value >>>= 7;
    if (value) byte |= 0x80;
    out.push(byte);
  } while (value);
  return out;
}

function customSection(name, payloadBytes) {
  const nameBytes = [...Buffer.from(name, "utf8")];
  const body = [...uleb(nameBytes.length), ...nameBytes, ...payloadBytes];
  return [0, ...uleb(body.length), ...body];
}

function wasmWithSections(sections) {
  return new Uint8Array([0, 0x61, 0x73, 0x6d, 1, 0, 0, 0, ...sections.flat()]);
}

test("abiCompatibility compares skill abi against firmware abi_version", () => {
  assert.equal(abiCompatibility(10, 10).ok, true);
  assert.equal(abiCompatibility({ abi: 9 }, 10).ok, true);
  assert.deepEqual(abiCompatibility({ abi: 11 }, 10).ok, false);
  assert.match(abiCompatibility({ abi: 11 }, 10).reason, /Requires Move ABI v11.*firmware has ABI v10/);

  // Legacy skills without embedded abi and older firmware without abi_version stay permissive.
  for (const [skillAbi, hostAbi] of [[0, 10], [undefined, 10], [10, null], [10, undefined]]) {
    const check = abiCompatibility(skillAbi, hostAbi);
    assert.equal(check.ok, true);
    assert.equal(check.unknown, true);
  }
  assert.equal(abiVersion("9"), 9);
  assert.equal(abiVersion(-1), null);
  assert.equal(abiVersion(1.5), null);
});

test("hostAbiFromPayload and fetchHostAbi read registry abi_version", async () => {
  assert.equal(hostAbiFromPayload({ abi_version: 10 }), 10);
  assert.equal(hostAbiFromPayload({ skills: [] }), null);

  let requested = null;
  const abi = await fetchHostAbi(async (url, opts) => {
    requested = [url, opts.cache];
    return { ok: true, json: async () => ({ abi_version: 10, skills: [] }) };
  });
  assert.equal(abi, 10);
  assert.deepEqual(requested, ["/v1/skills/registry", "no-store"]);

  assert.equal(await fetchHostAbi(async () => ({ ok: false })), null);
  assert.equal(await fetchHostAbi(async () => { throw new Error("offline"); }), null);
});

test("readEmbeddedMpxManifest reads multi-byte-length custom sections and ignores bad modules", () => {
  const readme = "wave ".repeat(60); // pushes the section size past 127 bytes (two-byte ULEB)
  const meta = { slug: "wave", abi: 10, timeout_ms: 0, readme };
  const bytes = wasmWithSections([
    customSection("name", [1, 2, 3]),
    customSection("mpx", Buffer.from(JSON.stringify(meta), "utf8")),
  ]);
  assert.deepEqual(readEmbeddedMpxManifest(bytes), meta);
  assert.deepEqual(readEmbeddedMpxManifest(bytes.buffer), meta);

  assert.equal(readEmbeddedMpxManifest(wasmWithSections([])), null);
  assert.equal(readEmbeddedMpxManifest(new Uint8Array([0, 0x61, 0x73])), null);
  assert.equal(readEmbeddedMpxManifest(new Uint8Array([0, 0x61, 0x73, 0x6d, 1, 0, 0, 0, 0, 200])), null);
  const badJson = wasmWithSections([customSection("mpx", Buffer.from("{nope", "utf8"))]);
  assert.equal(readEmbeddedMpxManifest(badJson), null);
});

test("quick action lists omit ABI-incompatible skills only when firmware ABI is known", () => {
  const entries = [
    { slug: "old-ok", file: "/old-ok.wasm", abi: 9, valid: true },
    { slug: "too-new", file: "/too-new.wasm", abi: 11, valid: true },
    { slug: "legacy", file: "/legacy.wasm", abi: 0, valid: true },
  ];
  assert.deepEqual(skillActionsFromRegistry(entries, 10).map((a) => a.runName), ["old-ok", "legacy"]);
  assert.deepEqual(skillActionsFromRegistry(entries, null).map((a) => a.runName), ["old-ok", "too-new", "legacy"]);
  assert.deepEqual(skillActionsFromInstalled(entries, {}, 9).map((a) => a.runName), ["old-ok", "legacy"]);
});

test("runSkill surfaces the robot's error reason when provided", async () => {
  await assert.rejects(
    runSkill("too-new", async () => ({
      ok: false,
      status: 422,
      json: async () => ({ ok: false, err: "Skill requires Move host ABI v11" }),
    })),
    /Skill requires Move host ABI v11/,
  );
  await assert.rejects(
    runSkill("broken", async () => ({ ok: false, status: 500 })),
    /Couldn't start skill \(500\)/,
  );
});

import assert from "node:assert/strict";
import test from "node:test";
import { apiJson, floatChunksToPcm16, photoUrl, sendPttAudio } from "../src/lib/unoq/api.js";

test("Uno Q JSON API preserves method, path, and body", async (t) => {
  t.mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/v1/face");
    assert.equal(init.method, "POST");
    assert.equal(init.cache, "no-store");
    assert.deepEqual(JSON.parse(init.body), { on: true });
    return { ok: true, json: async () => ({ ok: true, on: true }) };
  });
  assert.deepEqual(await apiJson("/v1/face", { method: "POST", body: { on: true } }), { ok: true, on: true });
});

test("Uno Q JSON API surfaces backend errors", async (t) => {
  t.mock.method(globalThis, "fetch", async () => ({
    ok: false,
    status: 503,
    json: async () => ({ ok: false, error: "camera unavailable" }),
  }));
  await assert.rejects(apiJson("/v1/camera/status"), /camera unavailable/);
});

test("photo URLs accept only the backend's photo names", () => {
  assert.equal(photoUrl("photo_2026_12_10_01_02_03.jpg"), "/v1/camera/photos/photo_2026_12_10_01_02_03.jpg");
  assert.equal(photoUrl("photo_2026_12_10_01_02_03.jpg", true), "/v1/camera/photos/photo_2026_12_10_01_02_03.jpg?download=1");
  assert.throws(() => photoUrl("../settings.json"), /invalid photo name/);
});

test("PTT conversion produces 16 kHz signed PCM and clips safely", () => {
  const pcm = floatChunksToPcm16([new Float32Array([-1, 0, 0.5, 2])], 16000);
  assert.deepEqual([...pcm], [-32767, 0, 16384, 32767]);
  const downsampled = floatChunksToPcm16([new Float32Array([0, 0.25, 0.5, 0.75])], 48000);
  assert.equal(downsampled.length, 1);
});

test("PTT upload uses the voice route and raw PCM content type", async (t) => {
  t.mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/v1/voice/ptt");
    assert.equal(init.headers["Content-Type"], "application/octet-stream");
    assert.equal(init.body.byteLength, 4);
    return { ok: true, json: async () => ({ ok: true, text: "sit", command: "sit" }) };
  });
  const result = await sendPttAudio(new Int16Array([1, 2]));
  assert.equal(result.command, "sit");
});

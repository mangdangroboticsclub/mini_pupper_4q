import assert from "node:assert/strict";
import test from "node:test";
import {
  compareSemver,
  forgetSkillVersion,
  readSkillVersions,
  rememberSkillVersion,
  updateForVersions,
  versionLabel,
} from "../src/lib/skillUpdates.js";

test("version label formats a single v prefix and tolerates blanks", () => {
  assert.equal(versionLabel("1.2.0"), "v1.2.0");
  assert.equal(versionLabel("v2.0.1"), "v2.0.1");
  assert.equal(versionLabel(" v3.0.0-rc.1 "), "v3.0.0-rc.1");
  assert.equal(versionLabel(null), "");
  assert.equal(versionLabel("  "), "");
});

function memoryStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
}

test("semver comparison handles numeric segments, prereleases, and build metadata", () => {
  assert.equal(compareSemver("10.0.0", "2.0.0"), 1);
  assert.equal(compareSemver("1.0.0", "v1.0.0+build.7"), 0);
  assert.equal(compareSemver("1.0.0+new", "1.0.0+old"), 0);
  assert.equal(compareSemver("1.0.0", "1.0.0-rc.1"), 1);
  assert.equal(compareSemver("1.0.0-rc.10", "1.0.0-rc.2"), 1);
  assert.equal(compareSemver("1.0.0-alpha.beta", "1.0.0-alpha.1"), 1);
  assert.equal(compareSemver("1.0.0-alpha.1", "1.0.0-alpha"), 1);
});

test("invalid or incomplete versions never produce an update", () => {
  for (const version of ["", "1.0", "1.0.0.0", "01.0.0", "1.0.0-01", null, undefined]) {
    assert.equal(compareSemver(version, "1.0.0"), null, String(version));
    assert.equal(updateForVersions(version, "2.0.0"), null, String(version));
  }
  assert.equal(updateForVersions("1.0.0", "latest"), null);
});

test("updates are offered only for a strictly newer published semver", () => {
  assert.deepEqual(updateForVersions("v1.2.3", "v1.3.0"), {
    installedVersion: "1.2.3",
    latestVersion: "1.3.0",
  });
  assert.equal(updateForVersions("1.3.0", "1.3.0+rebuilt"), null);
  assert.equal(updateForVersions("2.0.0", "1.9.9"), null);
  assert.ok(updateForVersions("2.0.0-rc.1", "2.0.0"));
});

test("installed version records survive reloads and ignore malformed storage", () => {
  const storage = memoryStorage({
    mpx_installed_skill_versions: JSON.stringify({ good: "1.0.0", bad: "latest", nested: { version: "2.0.0" } }),
  });
  assert.deepEqual(readSkillVersions(storage), { good: "1.0.0" });
  assert.deepEqual(rememberSkillVersion("vendor~dance", "v1.2.3", storage), {
    good: "1.0.0",
    "vendor~dance": "1.2.3",
  });
  assert.deepEqual(readSkillVersions(storage), { good: "1.0.0", "vendor~dance": "1.2.3" });
  assert.deepEqual(forgetSkillVersion("good", storage), { "vendor~dance": "1.2.3" });
});

test("version records still work when browser storage is unavailable", () => {
  const storage = {
    getItem: () => { throw new Error("private mode"); },
    setItem: () => { throw new Error("private mode"); },
  };
  assert.deepEqual(readSkillVersions(storage), {});
  assert.deepEqual(rememberSkillVersion("vendor~dance", "1.2.3", storage), { "vendor~dance": "1.2.3" });
});

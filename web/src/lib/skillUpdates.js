const VERSIONS_KEY = "mpx_installed_skill_versions";
const SEMVER = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?$/;

function parseSemver(value) {
  const normalized = String(value ?? "").trim().replace(/^v(?=\d)/, "");
  const match = SEMVER.exec(normalized);
  if (!match) return null;
  return {
    normalized,
    core: match.slice(1, 4),
    prerelease: match[4] ? match[4].split(".") : [],
  };
}

function compareNumeric(a, b) {
  return a.length !== b.length ? (a.length < b.length ? -1 : 1) : (a === b ? 0 : a < b ? -1 : 1);
}

/** SemVer precedence, including prereleases; build metadata does not affect it. */
export function compareSemver(a, b) {
  const left = parseSemver(a);
  const right = parseSemver(b);
  if (!left || !right) return null;
  for (let i = 0; i < 3; i += 1) {
    const order = compareNumeric(left.core[i], right.core[i]);
    if (order) return order;
  }
  if (!left.prerelease.length || !right.prerelease.length) {
    if (left.prerelease.length === right.prerelease.length) return 0;
    return left.prerelease.length ? -1 : 1;
  }
  const count = Math.min(left.prerelease.length, right.prerelease.length);
  for (let i = 0; i < count; i += 1) {
    const aPart = left.prerelease[i];
    const bPart = right.prerelease[i];
    if (aPart === bPart) continue;
    const aNumeric = /^\d+$/.test(aPart);
    const bNumeric = /^\d+$/.test(bPart);
    if (aNumeric && bNumeric) return compareNumeric(aPart, bPart);
    if (aNumeric !== bNumeric) return aNumeric ? -1 : 1;
    return aPart < bPart ? -1 : 1;
  }
  return left.prerelease.length === right.prerelease.length ? 0 : (left.prerelease.length < right.prerelease.length ? -1 : 1);
}

export function versionLabel(version) {
  const clean = String(version ?? "").trim().replace(/^v(?=\d)/, "");
  return clean ? `v${clean}` : "";
}

export function updateForVersions(installedVersion, latestVersion) {
  return compareSemver(latestVersion, installedVersion) === 1
    ? { installedVersion: String(installedVersion).trim().replace(/^v(?=\d)/, ""), latestVersion: String(latestVersion).trim().replace(/^v(?=\d)/, "") }
    : null;
}

export function readSkillVersions(storage = globalThis.localStorage) {
  try {
    const value = JSON.parse(storage?.getItem(VERSIONS_KEY) || "{}");
    if (!value || typeof value !== "object" || Array.isArray(value)) return {};
    return Object.fromEntries(Object.entries(value).filter(([, version]) => parseSemver(version)));
  } catch {
    return {};
  }
}

export function rememberSkillVersion(skillId, version, storage = globalThis.localStorage) {
  const parsed = parseSemver(version);
  const all = readSkillVersions(storage);
  if (!skillId || !parsed) return all;
  all[skillId] = parsed.normalized;
  try { storage?.setItem(VERSIONS_KEY, JSON.stringify(all)); } catch {}
  return all;
}

export function forgetSkillVersion(skillId, storage = globalThis.localStorage) {
  const all = readSkillVersions(storage);
  delete all[skillId];
  try { storage?.setItem(VERSIONS_KEY, JSON.stringify(all)); } catch {}
  return all;
}

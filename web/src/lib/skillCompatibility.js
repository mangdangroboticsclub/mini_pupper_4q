/** Move host ABI compatibility checks against the firmware-reported abi_version.
 *
 * Firmware reports its MPX_ABI_VERSION as `abi_version` in GET /v1/skills/registry.
 * Move manifests/embedded registry entries carry `abi` (0 or missing = unspecified).
 * When either side is unknown (older firmware or legacy skill without an embedded
 * manifest) we stay permissive and let the runtime's import resolution decide.
 */

export function abiVersion(value) {
  const n = typeof value === "number" ? value : (typeof value === "string" && value.trim() !== "" ? Number(value) : NaN);
  return Number.isInteger(n) && n > 0 ? n : null;
}

export function hostAbiFromPayload(payload) {
  return abiVersion(payload?.abi_version);
}

export function abiCompatibility(skillOrAbi, hostAbi) {
  const skillAbi = abiVersion(
    skillOrAbi && typeof skillOrAbi === "object" ? skillOrAbi.abi : skillOrAbi,
  );
  const fwAbi = abiVersion(hostAbi);

  if (!fwAbi || !skillAbi) {
    return { ok: true, unknown: true, skillAbi, hostAbi: fwAbi, reason: "" };
  }
  if (skillAbi > fwAbi) {
    return {
      ok: false,
      unknown: false,
      skillAbi,
      hostAbi: fwAbi,
      reason: `Requires Move ABI v${skillAbi}, but this robot's firmware has ABI v${hostAbi}. Update the robot firmware to run it.`,
    };
  }
  return { ok: true, unknown: false, skillAbi, hostAbi: fwAbi, reason: "" };
}

export async function fetchHostAbi(fetchImpl = globalThis.fetch) {
  try {
    const res = await fetchImpl("/v1/skills/registry", { cache: "no-store" });
    if (!res.ok) return null;
    return hostAbiFromPayload(await res.json());
  } catch {
    return null;
  }
}

/** Read the JSON custom section named "mpx" from a .wasm binary (null if absent). */
export function readEmbeddedMpxManifest(buffer) {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  if (bytes.length < 8 || bytes[0] !== 0 || bytes[1] !== 0x61 || bytes[2] !== 0x73 || bytes[3] !== 0x6d) return null;

  function uleb(pos, end) {
    let value = 0;
    let shift = 0;
    while (pos < end && shift <= 28) {
      const byte = bytes[pos++];
      value += (byte & 0x7f) * (2 ** shift);
      if (!(byte & 0x80)) return { value, pos };
      shift += 7;
    }
    return null;
  }

  let pos = 8;
  while (pos < bytes.length) {
    const id = bytes[pos++];
    const size = uleb(pos, bytes.length);
    if (!size || size.value > bytes.length - size.pos) return null;
    const end = size.pos + size.value;
    if (id === 0) {
      const nameLen = uleb(size.pos, end);
      if (nameLen && nameLen.value <= end - nameLen.pos) {
        const start = nameLen.pos;
        const stop = start + nameLen.value;
        if (nameLen.value === 3 && bytes[start] === 0x6d && bytes[start + 1] === 0x70 && bytes[start + 2] === 0x78) {
          try {
            const parsed = JSON.parse(new TextDecoder().decode(bytes.subarray(stop, end)));
            return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
          } catch {
            return null;
          }
        }
      }
    }
    pos = end;
  }
  return null;
}

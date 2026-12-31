/* Pure helpers for the Camera window's gesture panel (unit-tested with node --test). */

export const DEFAULT_DEADZONE_PATCH = Object.freeze({
  roll_dead_deg: 20.0,
  follow_center_db: 0.08,
  follow_span_db: 0.12,
});

export const DEADZONE_FIELDS = Object.freeze([
  Object.freeze({ key: "roll_dead_deg", label: "Turn deadzone", unit: "°", min: 0, max: 40, step: 0.5, scale: 1, decimals: 1 }),
  Object.freeze({ key: "follow_center_db", label: "Strafe deadzone", unit: "%", min: 0, max: 25, step: 0.5, scale: 100, decimals: 1 }),
  Object.freeze({ key: "follow_span_db", label: "Size speed deadzone", unit: "%", min: 0, max: 30, step: 1, scale: 100, decimals: 0 }),
]);

function fieldFor(key) {
  return DEADZONE_FIELDS.find((f) => f.key === key) || null;
}

export function deadzoneUiValue(key, cfg) {
  const f = fieldFor(key);
  if (!f || !cfg) return null;
  const v = Number(cfg[key]);
  if (!Number.isFinite(v)) return null;
  return Number((v * f.scale).toFixed(f.decimals));
}

export function deadzonePatchFromUi(key, uiValue) {
  const f = fieldFor(key);
  if (!f) return {};
  const n = Number(uiValue);
  if (!Number.isFinite(n)) return {};
  const clamped = Math.max(f.min, Math.min(f.max, n));
  return { [key]: Number((clamped / f.scale).toFixed(5)) };
}

export function fingerBadges(ext) {
  const e = ext || {};
  return [
    ["thumb", "T"], ["index", "I"], ["middle", "M"], ["ring", "R"], ["pinky", "P"],
  ].map(([key, short]) => ({ key, short, on: !!e[key] }));
}

export function armTone(state) {
  const s = String(state || "");
  if (s === "ACTIVE") return "active";
  if (s === "COUNTDOWN") return "count";
  if (s === "WAIT_PALM") return "wait";
  return "off";
}

export function armDisplayLabel(arm) {
  const a = arm || {};
  if (a.state === "COUNTDOWN") {
    const r = Number(a.remaining);
    return "Starting follow in " + (Number.isFinite(r) ? Math.max(0, r).toFixed(1) : "0.0") + "s";
  }
  return String(a.label || "Show FIST to arm follow");
}

export function armProgressPct(arm) {
  const p = Number(arm && arm.progress);
  if (!Number.isFinite(p)) return 0;
  return Math.round(Math.min(1, Math.max(0, p)) * 100);
}

export function poseStatusLabel(state) {
  if (!state || !state.on) return "Gestures off";
  if (state.thread_alive === false) return "Tracker thread stopped";
  return String(state.label || "Tracking");
}

export const RL_ACTIONS = [
  { id: "rl_balance", run: "balance", label: "Balance and get up", short: "Balance + get up", emoji: "⚖️" },
  { id: "rl_stairs", run: "stairs", label: "Stairs", emoji: "🪜" },
];

export const DEFAULT_RL_PINNED = ["rl_balance", "rl_stairs"];

export function normalizeRlPins(value) {
  if (!Array.isArray(value)) return [...DEFAULT_RL_PINNED];
  const known = new Set(RL_ACTIONS.map((action) => action.id));
  return [...new Set(value.filter((id) => known.has(id)))];
}

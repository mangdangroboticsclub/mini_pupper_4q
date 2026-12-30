export function hasStopTarget(activity) {
  return !!(activity?.infinite_skill_running || activity?.rl_policy_running);
}

export function stopTargetLabel(activity) {
  if (activity?.infinite_skill_running && activity?.rl_policy_running) return "skill and RL policy";
  if (activity?.rl_policy_running) return "RL policy";
  return "skill";
}

/** Stop the policy as well as its owning skill when both flags are present. */
export async function stopIndefiniteActivities(activity, fetchImpl = globalThis.fetch) {
  const targets = [];
  if (activity?.rl_policy_running) {
    targets.push({
      name: "RL policy",
      url: "/v1/policy",
      options: {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "stop" }),
      },
    });
  }
  if (activity?.infinite_skill_running) {
    targets.push({ name: "skill", url: "/v1/skills/stop", options: { method: "POST" } });
  }

  for (const target of targets) {
    const response = await fetchImpl(target.url, target.options);
    if (!response.ok) throw new Error(`Couldn't stop the ${target.name} (${response.status})`);
  }
  return targets.length;
}

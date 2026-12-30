const TERMINAL = new Set(["completed", "error"]);

export function applySubagentEvent(messages, event, now = Date.now()) {
  if (!event || event.type !== "subagent" || typeof event.agent_id !== "string" || !event.agent_id) {
    return messages;
  }

  const index = messages.findIndex((message) =>
    message.role === "subagent" && message.agentId === event.agent_id);
  const previous = index >= 0 ? messages[index] : null;
  if (previous && TERMINAL.has(previous.status) && (event.phase === "step" || event.phase === "spawn")) {
    return messages;
  }

  const agent = previous ? {
    ...previous,
    agentType: event.agent_type || previous.agentType,
    task: event.task || previous.task,
    updatedAt: now,
  } : {
    role: "subagent",
    kind: "subagent",
    agentId: event.agent_id,
    agentType: event.agent_type || "subagent",
    task: event.task || "Working on the delegated request",
    status: "running",
    steps: [],
    result: "",
    startedAt: now,
    updatedAt: now,
    ts: now,
  };

  if (event.phase === "spawn") {
    agent.status = "running";
  } else if (event.phase === "step" && typeof event.text === "string" && event.text.trim()) {
    agent.status = "running";
    const step = {
      seq: agent.steps.length + 1,
      total: agent.steps.length + 1,
      text: event.text,
      ts: now,
    };
    agent.steps = [...agent.steps, step].slice(-200);
  } else if (event.phase === "reporting") {
    agent.status = "reporting";
    const text = event.text || "Pupper is reviewing the result.";
    if (agent.steps[agent.steps.length - 1]?.text !== text) {
      agent.steps = [...agent.steps, {
        seq: agent.steps.length + 1,
        total: agent.steps.length + 1,
        text,
        ts: now,
      }].slice(-200);
    }
  } else if (event.phase === "complete") {
    agent.status = event.status === "error" ? "error" : "completed";
    agent.result = typeof event.text === "string" ? event.text : "";
  } else if (event.status) {
    agent.status = event.status;
  }

  if (index < 0) return [...messages, agent];
  const next = [...messages];
  next[index] = agent;
  return next;
}

export function finishSubagentReporting(messages) {
  let changed = false;
  const next = messages.map((message) => {
    if (message.role !== "subagent" || message.status !== "reporting") return message;
    changed = true;
    return { ...message, status: "completed", updatedAt: Date.now() };
  });
  return changed ? next : messages;
}

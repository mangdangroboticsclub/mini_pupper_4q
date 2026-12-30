<script>
  let { agent, onclick } = $props();

  let active = $derived(agent.status === "running" || agent.status === "reporting");
  let latest = $derived(agent.steps?.[agent.steps.length - 1]);
  let statusLabel = $derived.by(() => {
    if (agent.status === "completed") return "Completed";
    if (agent.status === "error") return "Needs attention";
    if (agent.status === "reporting") return "Returning result";
    return "Working";
  });
</script>

<button type="button" class="subagent-card" class:active onclick={onclick}
        aria-label={`View subagent progress: ${agent.task}`}>
  <span class="agent-icon" aria-hidden="true">
    {#if active}
      <span class="spinner small"></span>
    {:else}
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
        {#if agent.status === "error"}
          <circle cx="12" cy="12" r="9"/><path d="M12 7v6M12 17h.01"/>
        {:else}
          <polyline points="4 12.5 10 18 20 6"/>
        {/if}
      </svg>
    {/if}
  </span>
  <span class="content">
    <span class="heading">
      <strong>Subagent</strong>
      <span class="status" class:error={agent.status === "error"}>{statusLabel}</span>
    </span>
    <span class="task">{agent.task}</span>
    <span class="latest">{agent.status === "completed" && agent.result ? agent.result : latest?.text || "Starting work…"}</span>
  </span>
  <svg class="open-icon" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <polyline points="9 5 16 12 9 19"/>
  </svg>
</button>

<style>
  .subagent-card {
    flex-shrink: 0;
    width: calc(100% - 32px);
    max-width: 620px;
    margin: 4px 16px;
    padding: 13px 14px;
    display: flex;
    align-items: flex-start;
    gap: 11px;
    border: 1px solid var(--line);
    border-radius: 18px;
    background: #fff;
    color: var(--ink);
    text-align: left;
    cursor: pointer;
    transition: border-color var(--dur-med), box-shadow var(--dur-med);
  }
  .subagent-card.active { border-color: var(--mpx-yellow); box-shadow: 0 0 0 3px var(--mpx-yellow-tint); }
  .subagent-card:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }
  .agent-icon {
    width: 30px;
    height: 30px;
    flex-shrink: 0;
    display: grid;
    place-items: center;
    border-radius: 50%;
    background: var(--ink);
    color: var(--mpx-yellow);
  }
  .active .agent-icon { background: var(--mpx-yellow); color: var(--ink); }
  .content { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
  .heading { display: flex; align-items: center; gap: 8px; }
  strong { font-size: 14px; }
  .status { padding: 2px 7px; border-radius: 9px; background: var(--ground); color: var(--sub); font-size: 10px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.05em; }
  .status.error { color: var(--danger, #b3261e); }
  .task { font-size: 14px; line-height: 1.4; font-weight: 650; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .latest { color: var(--sub); font-size: 12px; line-height: 1.4; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .open-icon { flex-shrink: 0; align-self: center; color: var(--sub); }
</style>

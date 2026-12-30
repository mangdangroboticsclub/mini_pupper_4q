<script>
  import { onMount } from "svelte";

  let { agent, onClose } = $props();
  let closeButton = $state(null);
  let timeline = $state(null);
  let active = $derived(agent.status === "running" || agent.status === "reporting");
  let statusLabel = $derived.by(() => {
    if (agent.status === "completed") return "Completed";
    if (agent.status === "error") return "Failed";
    if (agent.status === "reporting") return "Main agent is reviewing the result";
    return "Working";
  });

  onMount(() => closeButton?.focus());

  $effect(() => {
    const count = agent.steps?.length || 0;
    if (timeline && count) timeline.scrollTop = timeline.scrollHeight;
  });

  function fmtTime(ts) {
    return ts ? new Date(ts).toLocaleTimeString([], {
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    }) : "";
  }
</script>

<svelte:window onkeydown={(event) => event.key === "Escape" && onClose()} />

<button type="button" class="backdrop" aria-label="Close subagent progress" onclick={onClose}></button>
<div class="modal" role="dialog" aria-modal="true" aria-labelledby="subagent-title">
  <header class="head">
    <div class="head-copy">
      <span class="kicker">DELEGATED TASK</span>
      <h2 id="subagent-title">Subagent progress</h2>
    </div>
    <button bind:this={closeButton} type="button" class="close" aria-label="Close" onclick={onClose}>
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true">
        <path d="M6 6l12 12M18 6L6 18"/>
      </svg>
    </button>
  </header>

  <div class="task-block">
    <span class="label">Task</span>
    <p>{agent.task}</p>
  </div>

  <div class="status-line" class:error={agent.status === "error"}>
    <span class="status-dot" class:active></span>
    <span>{statusLabel}</span>
    <span class="step-count">{agent.steps?.length || 0} {(agent.steps?.length || 0) === 1 ? "update" : "updates"}</span>
  </div>

  <!-- Keyboard focus keeps a long activity history scrollable without a pointer. -->
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="timeline" bind:this={timeline} role="log" aria-live="polite" aria-label="Subagent activity" tabindex="0">
    {#if !agent.steps?.length}
      <div class="empty">
        {#if active}<span class="spinner"></span>{/if}
        <p>{agent.status === "running" ? "Waiting for the first work update…" : "No working steps were published."}</p>
      </div>
    {:else}
      <ol>
        {#each agent.steps as step, index (step.seq)}
          <li class:current={active && index === agent.steps.length - 1}>
            <span class="rail" aria-hidden="true"><span class="node"></span>{#if index < agent.steps.length - 1}<span class="line"></span>{/if}</span>
            <div class="step-body">
              <div class="step-meta"><span>UPDATE {step.seq}</span><time>{fmtTime(step.ts)}</time></div>
              <p>{step.text}</p>
            </div>
          </li>
        {/each}
      </ol>
    {/if}
  </div>

  {#if agent.result}
    <div class="result" class:error={agent.status === "error"}>
      <span class="label">{agent.status === "error" ? "Error report" : "Final report"}</span>
      <p>{agent.result}</p>
    </div>
  {/if}

  <footer>
    <span>{agent.agentType}</span>
    <code title={agent.agentId}>{agent.agentId}</code>
  </footer>
</div>

<style>
  .backdrop { position: fixed; inset: 0; z-index: 80; width: 100%; height: 100%; border: 0; background: rgba(20,20,18,.48); backdrop-filter: blur(3px); cursor: default; }
  .modal {
    position: fixed;
    z-index: 81;
    left: 50%;
    bottom: max(16px, var(--safe-bottom));
    transform: translateX(-50%);
    width: min(580px, calc(100vw - 24px));
    max-height: calc(100dvh - 32px - var(--safe-top));
    box-sizing: border-box;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 22px;
    overflow: hidden;
    border: 1px solid var(--line);
    border-radius: 28px;
    background: var(--page);
    color: var(--ink);
    box-shadow: 0 24px 80px rgba(0,0,0,.25);
  }
  .head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-shrink: 0; }
  .head-copy { min-width: 0; }
  .kicker, .label { color: var(--sub); font-size: 10px; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; }
  h2 { margin: 4px 0 0; font-size: 24px; line-height: 1.2; }
  .close { width: 40px; height: 40px; flex-shrink: 0; display: grid; place-items: center; border: 0; border-radius: 50%; background: var(--ground); color: var(--ink); cursor: pointer; }
  .close:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }
  .task-block { flex-shrink: 0; padding: 13px 14px; border-radius: 16px; background: var(--ground); }
  .task-block p { margin: 5px 0 0; font-size: 14px; line-height: 1.5; overflow-wrap: anywhere; }
  .status-line { display: flex; align-items: center; gap: 8px; flex-shrink: 0; font-size: 13px; font-weight: 700; }
  .status-line.error { color: var(--danger, #b3261e); }
  .status-dot { width: 8px; height: 8px; flex-shrink: 0; border-radius: 50%; background: #929087; }
  .status-dot.active { background: #1e7b34; box-shadow: 0 0 0 4px rgba(30,123,52,.12); }
  .step-count { margin-left: auto; color: var(--sub); font-size: 11px; font-weight: 650; }
  .timeline { flex: 1; min-height: 130px; overflow-y: auto; overscroll-behavior: contain; padding: 12px; border: 1px solid var(--line); border-radius: 18px; background: #fff; scrollbar-width: thin; }
  .timeline:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }
  ol { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; }
  li { display: flex; gap: 10px; }
  .rail { width: 14px; flex-shrink: 0; display: flex; flex-direction: column; align-items: center; }
  .node { width: 10px; height: 10px; box-sizing: border-box; margin-top: 5px; border: 2px solid var(--hair); border-radius: 50%; background: var(--ground); }
  li.current .node { border-color: var(--mpx-yellow); background: var(--mpx-yellow); box-shadow: 0 0 0 4px var(--mpx-yellow-tint); }
  .line { flex: 1; width: 2px; min-height: 10px; margin: 3px 0; background: var(--line); }
  .step-body { flex: 1; min-width: 0; padding-bottom: 15px; }
  li:last-child .step-body { padding-bottom: 2px; }
  .step-meta { display: flex; justify-content: space-between; gap: 8px; color: var(--sub); font-size: 10px; font-weight: 750; letter-spacing: .05em; }
  .step-meta time { font-weight: 500; letter-spacing: 0; }
  .step-body p { margin: 4px 0 0; color: var(--ink); font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; white-space: pre-wrap; }
  .empty { min-height: 130px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; color: var(--sub); text-align: center; }
  .empty p { margin: 0; font-size: 13px; }
  .result { flex-shrink: 0; max-height: 180px; overflow-y: auto; padding: 13px 14px; border: 1px solid var(--line); border-radius: 16px; background: #fff; }
  .result.error { border-color: var(--danger, #b3261e); }
  .result p { margin: 5px 0 0; font-size: 13px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; }
  footer { display: flex; justify-content: space-between; gap: 12px; flex-shrink: 0; color: var(--sub); font-size: 10px; }
  code { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  @media (max-width: 480px) { .modal { padding: 18px; border-radius: 24px; } h2 { font-size: 21px; } }
</style>

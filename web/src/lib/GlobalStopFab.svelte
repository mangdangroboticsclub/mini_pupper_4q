<script>
  import { hasStopTarget, stopIndefiniteActivities, stopTargetLabel } from "./stopActions.js";

  let { online = true } = $props();

  let activity = $state({});
  let busy = $state(false);
  let error = $state("");
  let polling = false;
  let abort = null;

  async function poll() {
    if (polling || !online || document.visibilityState === "hidden") return;
    polling = true;
    const ctrl = new AbortController();
    abort = ctrl;
    const timeout = setTimeout(() => ctrl.abort(), 4000);
    try {
      const response = await fetch("/v1/skills/status", { cache: "no-store", signal: ctrl.signal });
      if (!response.ok) throw new Error(`Status (${response.status})`);
      activity = await response.json();
      if (!hasStopTarget(activity)) error = "";
    } catch {
      // Keep the last confirmed activity while the robot is unreachable.
    } finally {
      clearTimeout(timeout);
      if (abort === ctrl) abort = null;
      polling = false;
    }
  }

  $effect(() => {
    if (!online) return;
    poll();
    const timer = setInterval(poll, 1000);
    const onVisible = () => poll();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      abort?.abort();
    };
  });

  async function stop() {
    if (busy) return;
    busy = true;
    error = "";
    try {
      await stopIndefiniteActivities(activity);
      await poll();
    } catch (err) {
      error = err?.message || "Couldn't reach the robot";
    } finally {
      busy = false;
    }
  }
</script>

{#if hasStopTarget(activity)}
  <div class="stop-dock">
    {#if error}<div class="stop-error" role="alert">{error}</div>{/if}
    <button
      type="button"
      class="stop-fab"
      class:busy
      disabled={busy}
      onclick={stop}
      aria-label={`Stop ${stopTargetLabel(activity)}`}
      title={`Stop ${stopTargetLabel(activity)}`}
    >
      <span class="stop-icon" aria-hidden="true"></span>
      <span>{busy ? "Stopping…" : "Stop"}</span>
    </button>
  </div>
{/if}

<style>
  .stop-dock {
    position: fixed;
    z-index: 80;
    top: 50%;
    right: 0;
    transform: translateY(-50%);
  }
  .stop-fab {
    min-width: 82px;
    min-height: 64px;
    padding: 12px calc(18px + env(safe-area-inset-right, 0px)) 12px 18px;
    border: 0;
    border-radius: var(--r-pill) 0 0 var(--r-pill);
    background: var(--mpx-red);
    color: var(--ink);
    box-shadow: var(--shadow-float);
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 9px;
    font-size: 16px;
    font-weight: 800;
    letter-spacing: 0.01em;
    cursor: pointer;
    touch-action: manipulation;
  }
  .stop-fab:hover:not(:disabled) { filter: brightness(0.96); }
  .stop-fab:active:not(:disabled) { box-shadow: var(--shadow-press); }
  .stop-fab:focus-visible { outline: 3px solid var(--mpx-yellow); outline-offset: -3px; }
  .stop-fab:disabled { cursor: wait; opacity: 0.82; }
  .stop-fab.busy .stop-icon { animation: stop-pulse 900ms ease-in-out infinite alternate; }
  .stop-icon {
    width: 15px;
    height: 15px;
    flex: 0 0 15px;
    border-radius: 2px;
    background: currentColor;
  }
  .stop-error {
    position: absolute;
    right: calc(100% + 10px);
    top: 50%;
    transform: translateY(-50%);
    width: max-content;
    max-width: min(280px, calc(100vw - 112px));
    padding: 10px 12px;
    border: 1px solid var(--line);
    border-radius: var(--r-md);
    background: var(--page);
    box-shadow: var(--shadow-card);
    color: var(--ink);
    font-size: 13px;
    line-height: 1.35;
  }
  @keyframes stop-pulse { to { opacity: 0.35; } }
  @media (prefers-reduced-motion: reduce) {
    .stop-fab.busy .stop-icon { animation: none; }
  }
</style>

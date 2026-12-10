<script>
  import { onMount } from "svelte";
  import { apiJson } from "./api.js";

  let {
    online = false,
    cameraOpen = false,
    onCamera = () => {},
    onPhoto = () => {},
    onVoice = () => {},
    onPttStart = () => {},
    onPttStop = () => {},
  } = $props();

  let face = $state(null);
  let voice = $state(null);
  let recording = $state(false);
  let message = $state("");

  async function refresh() {
    if (document.visibilityState !== "visible") return;
    try { face = await apiJson("/v1/face/status"); } catch {}
    try { voice = await apiJson("/v1/voice/status"); } catch {}
  }

  async function toggleFace() {
    const want = !face?.on;
    try {
      face = await apiJson("/v1/face", { method: "POST", body: { on: want } });
      message = want
        ? face.error ? `Look at me: ${face.error}` : "Looking at faces — open Camera to see what it sees"
        : "Stopped looking at faces";
      if (want) setTimeout(refresh, 1500);
    } catch (error) {
      message = error.message;
    }
  }

  function startTalk(event) {
    event.preventDefault();
    recording = true;
    onPttStart();
  }

  function stopTalk() {
    if (!recording) return;
    recording = false;
    onPttStop();
  }

  onMount(() => {
    refresh();
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  });
</script>

<section class="quick unoq-home" aria-labelledby="unoq-home-title">
  <div class="quick-head">
    <h2 id="unoq-home-title">Camera &amp; voice</h2>
    <span class="headset">
      <i class:connected={voice?.headset?.state === "connected"}></i>
      {voice?.headset?.state === "connected" ? voice.headset.name || "headset" : voice?.headset?.state === "no_pipewire" ? "sound off" : "no headset"}
    </span>
  </div>
  <ul class="quick-grid">
    <li>
      <button type="button" class="qa" class:on={cameraOpen} disabled={!online} onclick={onCamera} aria-label="Camera">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8.5A2.5 2.5 0 0 1 6.5 6h1.7l1.3-2h5l1.3 2h1.7A2.5 2.5 0 0 1 20 8.5v8a2.5 2.5 0 0 1-2.5 2.5h-11A2.5 2.5 0 0 1 4 16.5z"/><circle cx="12" cy="12.5" r="3.6"/></svg>
        <span>Camera</span>
      </button>
    </li>
    <li>
      <button type="button" class="qa" disabled={!online} onclick={onPhoto} aria-label="Photo">
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="5" width="17" height="14" rx="2.5"/><circle cx="9" cy="10" r="1.8"/><path d="M20.5 15.5l-4.8-4.8L6 19"/></svg>
        <span>Photo</span>
      </button>
    </li>
    <li>
      <button
        type="button"
        class="qa talk"
        class:recording
        disabled={!online}
        onpointerdown={startTalk}
        onpointerup={stopTalk}
        onpointerleave={stopTalk}
        onpointercancel={stopTalk}
        oncontextmenu={(event) => event.preventDefault()}
        aria-label="Hold to talk"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/></svg>
        <span>Hold to talk</span>
      </button>
    </li>
    <li>
      <button type="button" class="qa" disabled={!online} onclick={onVoice} aria-label="Voice and sounds">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="3" y="13.5" width="4.5" height="6.5" rx="2"/><rect x="16.5" y="13.5" width="4.5" height="6.5" rx="2"/></svg>
        <span>Voice</span>
      </button>
    </li>
    <li>
      <button type="button" class="qa" class:on={face?.on} disabled={!online} onclick={toggleFace} aria-label="Look at me">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2"/><circle cx="9.5" cy="10.5" r=".9"/><circle cx="14.5" cy="10.5" r=".9"/><path d="M9.5 14.5a3.5 3.5 0 0 0 5 0"/></svg>
        <span>{face?.on ? face.face ? "Sees you" : face.error?.startsWith("installing") ? "Setting up…" : "Looking…" : "Look at me"}</span>
      </button>
    </li>
  </ul>
  {#if message}<p class="message" role="status">{message}</p>{/if}
</section>

<style>
  .unoq-home { margin-top: 0; }
  .quick-head { display: flex; align-items: center; justify-content: space-between; }
  .quick-head h2 { margin-left: 4px; font-size: 16px; font-weight: 800; }
  .headset { display: flex; align-items: center; gap: 6px; color: var(--sub); font-size: 12px; font-weight: 600; }
  .headset i { width: 8px; height: 8px; border-radius: 50%; background: #d4d2cc; }
  .headset i.connected { background: #22a447; }
  .quick-grid { list-style: none; display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 8px; margin-top: 10px; }
  .qa { width: 100%; height: 72px; border: none; border-radius: 16px; background: var(--ground); color: var(--ink); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; cursor: pointer; }
  .qa:disabled { opacity: .5; cursor: default; }
  .qa.on { background: var(--mpx-yellow); }
  .qa svg { width: 30px; height: 30px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
  .qa svg circle[r=".9"] { fill: currentColor; }
  .qa span { max-width: 100%; padding: 0 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11px; font-weight: 700; }
  .talk { touch-action: none; user-select: none; }
  .talk.recording { background: var(--ink); color: #fff; }
  .message { margin-top: 8px; color: var(--sub); font-size: 12px; }
  @media (max-width: 420px) {
    .quick-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  }
</style>

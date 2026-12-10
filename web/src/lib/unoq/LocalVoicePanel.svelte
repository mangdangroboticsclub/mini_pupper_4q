<script>
  import { onMount } from "svelte";
  import { apiJson, floatChunksToPcm16, sendPttAudio } from "./api.js";

  let visible = $state(false);
  let status = $state(null);
  let note = $state("Hold, say “sit” or “picture”, let go");
  let toast = $state("");
  let recordingUi = $state(false);
  let headsetMessage = $state("");
  let recorder = null;
  let pollTimer;
  let settingsTimer;

  function showToast(text) {
    toast = text;
  }

  async function refresh() {
    try {
      status = await apiJson("/v1/voice/status");
    } catch {}
  }

  export function open() {
    visible = true;
    refresh();
  }

  export function close() {
    visible = false;
    if (recorder) pttStop();
  }

  export async function pttStart() {
    if (recorder) return;
    const current = { chunks: [], stopping: false, ctx: null };
    recorder = current;
    recordingUi = true;
    note = "Listening…";
    try {
      if (!window.isSecureContext || !navigator.mediaDevices) {
        throw new Error(`Chrome blocks the microphone on http pages. Open chrome://flags/#unsafely-treat-insecure-origin-as-secure, add ${location.origin}, set Enabled, Relaunch.`);
      }
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      });
      if (recorder !== current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const AudioCtor = globalThis.AudioContext || globalThis.webkitAudioContext;
      if (!AudioCtor) throw new Error("This browser has no Web Audio support");
      let ctx;
      try { ctx = new AudioCtor({ sampleRate: 16000 }); } catch { ctx = new AudioCtor(); }
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (event) => {
        if (recorder === current) current.chunks.push(new Float32Array(event.inputBuffer.getChannelData(0)));
      };
      source.connect(processor);
      processor.connect(ctx.destination);
      Object.assign(current, { stream, ctx, source, processor });
      if (current.stopping) await pttStop();
    } catch (error) {
      if (recorder === current) recorder = null;
      recordingUi = false;
      note = error.message || String(error);
      showToast(note.startsWith("Chrome") ? "Microphone blocked: open Voice for instructions" : `Microphone: ${note}`);
    }
  }

  export async function pttStop() {
    const current = recorder;
    if (!current) return;
    if (!current.ctx) {
      current.stopping = true;
      return;
    }
    recorder = null;
    recordingUi = false;
    await new Promise((resolve) => setTimeout(resolve, 300));
    try { current.source.disconnect(); current.processor.disconnect(); } catch {}
    current.stream?.getTracks().forEach((track) => track.stop());
    const inputRate = current.ctx.sampleRate;
    await current.ctx.close().catch(() => {});
    const pcm = floatChunksToPcm16(current.chunks, inputRate);
    if (pcm.length < 16000 * 0.3) {
      note = "Too short: hold while you speak";
      showToast(note);
      return;
    }
    note = "Thinking…";
    try {
      const result = await sendPttAudio(pcm);
      const text = result.ok
        ? result.command ? `✔ ${result.command}` : `Heard “${result.text || "nothing"}”: not a command`
        : result.error || "error";
      note = text;
      showToast(text);
    } catch (error) {
      note = error.message || "Robot not reachable";
      showToast(note);
    }
    refresh();
  }

  export function recording() {
    return !!recorder;
  }

  async function playSound(name) {
    try {
      await apiJson(`/v1/voice/say?s=${encodeURIComponent(name)}`, { method: "POST", body: {} });
    } catch (error) {
      showToast(error.message);
    }
  }

  function changeSetting(key, value, debounce = false) {
    if (!status) return;
    status = { ...status, settings: { ...status.settings, [key]: value } };
    clearTimeout(settingsTimer);
    settingsTimer = setTimeout(async () => {
      try {
        const result = await apiJson("/v1/voice/settings", { method: "POST", body: { [key]: value } });
        if (result.settings) status = { ...status, settings: result.settings };
      } catch (error) {
        showToast(error.message);
      }
    }, debounce ? 200 : 0);
  }

  async function toggleListening() {
    if (!status) return;
    await changeSetting("listen", !status.settings.listen);
    refresh();
  }

  async function setupSpeech() {
    try {
      await apiJson("/v1/voice/model", { method: "POST", body: {} });
      refresh();
    } catch (error) {
      showToast(error.message);
    }
  }

  async function headsetMode(mode) {
    try {
      const result = await apiJson(`/v1/voice/${mode}`, { method: "POST", body: {} });
      headsetMessage = result.ok ? `${mode === "a2dp" ? "Music" : "Headset"} mode on` : result.error || "Failed";
      refresh();
    } catch (error) {
      headsetMessage = error.message;
    }
  }

  onMount(() => {
    refresh();
    const poll = () => {
      if (visible || document.visibilityState === "visible") refresh();
      pollTimer = setTimeout(poll, visible ? 700 : 5000);
    };
    poll();
    return () => {
      clearTimeout(pollTimer);
      clearTimeout(settingsTimer);
      if (recorder) pttStop();
    };
  });
</script>

{#if visible}
  <div class="sheet-bg" role="presentation" onclick={close}></div>
  <div class="voice-sheet" role="dialog" aria-modal="true" aria-label="Voice and sounds">
    <header><h2>Voice &amp; sounds</h2><button type="button" onclick={close} aria-label="Close voice">✕</button></header>

    <div class="card">
      {#if status}
        {@const headset = status.headset || {}}
        <div class="headset">
          <i class:connected={headset.state === "connected"}></i>
          <strong>{headset.state === "connected" ? `${headset.name || "Headset"} connected` : headset.state === "no_pipewire" ? "Sound system not reachable" : "No Bluetooth headset connected"}</strong>
        </div>
        <p class="muted">{headset.state === "connected" ? headset.mic ? "Headset mode" : "Music mode · sounds play here" : "Sounds play on the board's jacks"}</p>
      {:else}
        <p class="muted">Checking the headset…</p>
      {/if}
    </div>

    <button type="button" class="ptt" class:recording={recordingUi} onpointerdown={(event) => { event.preventDefault(); pttStart(); }} onpointerup={pttStop} onpointerleave={() => recorder && pttStop()} onpointercancel={() => recorder && pttStop()} oncontextmenu={(event) => event.preventDefault()}>
      Hold to talk
    </button>
    <p class="ptt-note">{note}</p>

    {#if status}
      <h3>Heard</h3>
      <div class="card heard">
        {#each (status.heard || []).slice(-3) as item}
          <p>“{item.text}”</p>
        {/each}
        {#if status.last_command}<strong>→ {status.last_command}</strong>{/if}
        {#if !(status.heard || []).length && !status.last_command}<span class="muted">Nothing yet</span>{/if}
      </div>
      {#if status.robot}<p class="muted">Robot: {status.robot}</p>{/if}

      <h3>Sounds</h3>
      <div class="sounds">
        {#each [...new Set([...(status.sound_names || []), ...(status.custom_sounds || [])])] as name}
          <button type="button" onclick={() => playSound(name)}>{name}</button>
        {/each}
      </div>

      <h3>Settings</h3>
      <div class="card settings">
        <div class="setting-row checks">
          <label><input type="checkbox" checked={!!status.settings.sounds} onchange={(e) => changeSetting("sounds", e.currentTarget.checked)} /> Sounds</label>
          <label><input type="checkbox" checked={!!status.settings.action_sounds} onchange={(e) => changeSetting("action_sounds", e.currentTarget.checked)} /> on Quick actions</label>
          <label><input type="checkbox" checked={!!status.settings.battery_sound} onchange={(e) => changeSetting("battery_sound", e.currentTarget.checked)} /> low battery</label>
        </div>
        <label class="setting-row"><input type="checkbox" checked={!!status.settings.moves} onchange={(e) => changeSetting("moves", e.currentTarget.checked)} /> Voice commands move the robot</label>
        <div class="setting-row volume">
          <span>Volume</span>
          <input type="range" min="0" max="1" step="0.05" value={status.settings.volume ?? 0.5} oninput={(e) => changeSetting("volume", Number(e.currentTarget.value), true)} />
          <select value={status.settings.output || "auto"} onchange={(e) => changeSetting("output", e.currentTarget.value)}>
            <option value="auto">Headset if connected</option>
            <option value="bluetooth">Headset only</option>
            <option value="default">Board jacks</option>
          </select>
        </div>
        <div class="setting-row wake">
          <label><input type="checkbox" checked={!!status.settings.need_wake} onchange={(e) => changeSetting("need_wake", e.currentTarget.checked)} /> Wake word</label>
          <select value={status.settings.wake_word || "puppy"} onchange={(e) => changeSetting("wake_word", e.currentTarget.value)}>
            {#each status.wake_words || [] as word}<option value={word}>{word}</option>{/each}
          </select>
          <span class="muted">for always-listening; Hold to talk does not need it</span>
        </div>
        <div class="setting-row">
          <button type="button" class:primary={status.settings.listen} onclick={toggleListening}>{status.settings.listen ? "Stop always listening" : "Always listening"}</button>
          <span class="muted">needs a microphone on the board (USB)</span>
        </div>
        {#if status.settings.listen && status.error}<p class="warning">{status.error}</p>{/if}
        {#if status.model !== "ready" || !status.vosk || status.download?.busy}
          <div class="setting-row setup">
            <button type="button" class="primary" disabled={status.download?.busy} onclick={setupSpeech}>Set up speech (~45 MB, once)</button>
            {#if status.download}<span class="muted">{status.download.error || status.download.step || "Working…"}{status.download.total ? ` ${Math.round(100 * status.download.done / status.download.total)}%` : ""}</span>{/if}
          </div>
        {/if}
      </div>

      <details class="card">
        <summary>Headset modes</summary>
        <p class="muted">Music mode plays sounds. Headset mode opens its microphone, but on the Uno Q that audio does not reach Linux.</p>
        <div class="setting-row"><button type="button" onclick={() => headsetMode("a2dp")}>Music mode</button><button type="button" onclick={() => headsetMode("hfp")}>Headset mode</button></div>
        {#if headsetMessage}<p class="muted">{headsetMessage}</p>{/if}
      </details>

      <details class="card">
        <summary>What it understands</summary>
        <p class="muted commands">{(status.commands || []).join(" · ")}</p>
        <p class="muted">Walking: forward 3 s, back and turns 2 s; “stop” stops at once. The robot stands first if resting.</p>
      </details>
    {/if}
  </div>
{/if}

{#if toast}
  <div class="toast" role="status"><span>{toast}</span><button type="button" onclick={() => (toast = "")} aria-label="Dismiss">✕</button></div>
{/if}

<style>
  .sheet-bg { position: fixed; inset: 0; z-index: 90; background: #0005; }
  .voice-sheet { position: fixed; z-index: 91; left: 50%; bottom: 0; transform: translateX(-50%); width: min(560px, 100%); max-height: 82vh; overflow: auto; padding: 12px 16px calc(18px + var(--safe-bottom)); border-radius: 26px 26px 0 0; background: #fff; }
  .voice-sheet > header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
  .voice-sheet h2 { font-size: 18px; }
  .voice-sheet h3 { margin: 16px 2px 6px; color: var(--sub); font-size: 12px; letter-spacing: .06em; text-transform: uppercase; }
  .voice-sheet button { border: none; border-radius: 14px; padding: 10px 14px; background: var(--ground); color: var(--ink); cursor: pointer; font-weight: 600; }
  .voice-sheet button.primary { background: var(--ink); color: #fff; }
  .voice-sheet button:disabled { opacity: .5; }
  .card { margin: 8px 0; padding: 12px; border: 1px solid var(--line); border-radius: 18px; background: #fff; }
  .headset { display: flex; align-items: center; gap: 8px; }
  .headset i { width: 10px; height: 10px; border-radius: 50%; background: #e0a100; }
  .headset i.connected { background: #22a447; }
  .muted { color: var(--sub); font-size: 13px; line-height: 1.45; }
  .ptt { width: 100%; padding: 16px !important; background: var(--mpx-yellow) !important; font-size: 16px; touch-action: none; user-select: none; }
  .ptt.recording { background: var(--ink) !important; color: #fff !important; }
  .ptt-note { margin: 8px 0; color: var(--sub); text-align: center; font-size: 13px; }
  .heard p, .heard strong { margin: 4px 0; font-size: 14px; }
  .sounds { display: flex; flex-wrap: wrap; gap: 6px; }
  .setting-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin: 10px 0; font-size: 14px; }
  .checks label, .setting-row label { display: flex; align-items: center; gap: 6px; }
  .settings input { accent-color: var(--ink); }
  .settings select { border: none; border-radius: 12px; padding: 7px 10px; background: var(--ground); }
  .volume input { flex: 1; min-width: 90px; accent-color: var(--ink); }
  .wake .muted { flex-basis: 100%; }
  .setup { align-items: flex-start; }
  .warning { color: #b45309; font-size: 13px; }
  details summary { color: var(--sub); cursor: pointer; font-size: 13px; }
  details .muted { margin-top: 8px; }
  .commands { overflow-wrap: anywhere; }
  .toast { position: fixed; z-index: 110; left: 50%; bottom: 88px; transform: translateX(-50%); display: flex; align-items: center; gap: 10px; max-width: 90vw; padding: 10px 14px; border-radius: 18px; background: var(--ink); color: #fff; box-shadow: var(--shadow-float); font-size: 13px; }
  .toast button { border: none; background: transparent; color: var(--mpx-yellow); cursor: pointer; }
</style>

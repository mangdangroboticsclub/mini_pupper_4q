<script>
  import { onMount } from "svelte";
  import { apiJson, photoUrl } from "./api.js";

  let { onChange = () => {} } = $props();

  const WIDTH = { S: 200, M: 320, L: 480 };
  const SLIDERS = [
    { key: "brightness", label: "Brightness", min: -50, max: 50, step: 1 },
    { key: "contrast", label: "Contrast", min: 0.5, max: 2, step: 0.05 },
    { key: "saturation", label: "Colour", min: 0, max: 2.5, step: 0.05 },
    { key: "warmth", label: "Warmth", min: -50, max: 50, step: 1 },
    { key: "gamma", label: "Gamma", min: 0.5, max: 2, step: 0.05 },
  ];

  let visible = $state(false);
  let streamUrl = $state("");
  let statusMessage = $state("");
  let notice = $state("");
  let noticeName = $state("");
  let size = $state("M");
  let x = $state(12);
  let y = $state(70);
  let settingsOpen = $state(false);
  let settings = $state({});
  let flips = $state({ flip_x: false, flip_y: false });
  let windowEl = $state(null);
  let statusTimer;
  let retryTimer;
  let saveTimer;
  let drag = null;
  let busy = $state(false);
  let pendingSettings = {};

  let galleryOpen = $state(false);
  let photos = $state([]);
  let selectedPhoto = $state("");
  let galleryMessage = $state("");

  function savePrefs() {
    try {
      localStorage.setItem("mpx.camera", JSON.stringify({ open: visible, x, y, size }));
    } catch {}
  }

  function place() {
    if (!windowEl) return;
    const width = Math.min(WIDTH[size] || WIDTH.M, window.innerWidth - 16);
    x = Math.min(Math.max(4, x), Math.max(4, window.innerWidth - width - 4));
    y = Math.min(Math.max(4, y), Math.max(4, window.innerHeight - windowEl.offsetHeight - 4));
  }

  function setNotice(text, name = "") {
    notice = text;
    noticeName = name;
  }

  async function loadSettings() {
    try {
      const result = await apiJson("/v1/camera/settings");
      settings = result.settings || {};
    } catch (error) {
      statusMessage = error.message;
    }
  }

  async function loadFlips() {
    try {
      const result = await apiJson("/v1/face/status");
      flips = { flip_x: !!result.flip_x, flip_y: !!result.flip_y };
    } catch {}
  }

  function scheduleSettings(changes, immediate = false) {
    pendingSettings = { ...pendingSettings, ...changes };
    settings = { ...settings, ...changes };
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      const body = pendingSettings;
      pendingSettings = {};
      try {
        const result = await apiJson("/v1/camera/settings", { method: "POST", body });
        if (!Object.keys(pendingSettings).length) settings = result.settings || {};
      } catch (error) {
        statusMessage = error.message;
      }
    }, immediate ? 0 : 120);
  }

  async function checkStatus() {
    try {
      const status = await apiJson("/v1/camera/status");
      if (status.state === "error") statusMessage = `Camera: ${status.error || "not available"}`;
      else if (status.state === "starting") statusMessage = "Starting the camera…";
      else if (status.state !== "off") statusMessage = "";
    } catch {
      statusMessage = "Robot not reachable";
    }
  }

  export function open() {
    visible = true;
    streamUrl = `/v1/camera/stream.mjpg?t=${Date.now()}`;
    statusMessage = "Starting the camera…";
    savePrefs();
    loadSettings();
    checkStatus();
    clearInterval(statusTimer);
    statusTimer = setInterval(checkStatus, 2000);
    onChange(true);
  }

  export function close() {
    visible = false;
    streamUrl = "";
    statusMessage = "";
    clearInterval(statusTimer);
    clearTimeout(retryTimer);
    savePrefs();
    onChange(false);
  }

  export function toggle() {
    if (visible) close();
    else open();
  }

  export function isOpen() {
    return visible;
  }

  export async function photo() {
    if (busy) return;
    busy = true;
    setNotice("Taking a photo…");
    try {
      const result = await apiJson("/v1/camera/photo", { method: "POST" });
      setNotice("Photo saved on the robot", result.name || "");
    } catch (error) {
      setNotice(`Photo: ${error.message}`);
    } finally {
      busy = false;
    }
  }

  export async function gallery(name = "") {
    galleryOpen = true;
    selectedPhoto = "";
    galleryMessage = "Loading…";
    try {
      const result = await apiJson("/v1/camera/photos");
      photos = result.photos || [];
      galleryMessage = photos.length ? "" : "No photos yet. Take one with the camera or Photo button.";
      if (name && photos.includes(name)) selectedPhoto = name;
    } catch (error) {
      photos = [];
      galleryMessage = error.message;
    }
  }

  async function deleteSelected() {
    const name = selectedPhoto;
    try {
      await apiJson(`/v1/camera/photos/${name}/delete`, { method: "POST" });
      photos = photos.filter((photoName) => photoName !== name);
      selectedPhoto = "";
    } catch (error) {
      galleryMessage = error.message;
    }
  }

  function streamFailed() {
    if (!visible) return;
    checkStatus();
    clearTimeout(retryTimer);
    retryTimer = setTimeout(() => {
      if (visible) streamUrl = `/v1/camera/stream.mjpg?t=${Date.now()}`;
    }, 3000);
  }

  function dragStart(event) {
    if (event.target.closest("button")) return;
    drag = { dx: event.clientX - x, dy: event.clientY - y };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function dragMove(event) {
    if (!drag) return;
    x = event.clientX - drag.dx;
    y = event.clientY - drag.dy;
    place();
  }

  function dragEnd() {
    if (!drag) return;
    drag = null;
    savePrefs();
  }

  function cycleSize() {
    size = { S: "M", M: "L", L: "S" }[size] || "M";
    place();
    savePrefs();
  }

  async function resetSettings() {
    try {
      const result = await apiJson("/v1/camera/settings", { method: "POST", body: { reset: true } });
      settings = result.settings || {};
    } catch (error) {
      statusMessage = error.message;
    }
  }

  async function setFlip(key, value) {
    flips = { ...flips, [key]: value };
    try {
      await apiJson("/v1/face", { method: "POST", body: { [key]: value } });
    } catch (error) {
      statusMessage = error.message;
    }
  }

  onMount(() => {
    try {
      const prefs = JSON.parse(localStorage.getItem("mpx.camera") || "{}");
      if (Number.isFinite(prefs.x)) x = prefs.x;
      if (Number.isFinite(prefs.y)) y = prefs.y;
      if (WIDTH[prefs.size]) size = prefs.size;
      if (prefs.open) open();
    } catch {}
    const resize = () => visible && place();
    window.addEventListener("resize", resize);
    return () => {
      window.removeEventListener("resize", resize);
      clearInterval(statusTimer);
      clearTimeout(retryTimer);
      clearTimeout(saveTimer);
    };
  });
</script>

{#if visible}
  <section
    class="camera-window"
    bind:this={windowEl}
    style={`left:${x}px;top:${y}px;width:min(${WIDTH[size]}px, calc(100vw - 16px))`}
    aria-label="Live robot camera"
  >
    <header class="camera-bar" role="group" aria-label="Camera controls" onpointerdown={dragStart} onpointermove={dragMove} onpointerup={dragEnd} onpointercancel={dragEnd}>
      <strong>Camera</strong>
      <button type="button" onclick={photo} disabled={busy} aria-label="Take a photo" title="Take a photo">Photo</button>
      <button type="button" onclick={cycleSize} aria-label="Change camera size" title="Size">{size}</button>
      <button type="button" class:on={settings.rotate180} onclick={() => scheduleSettings({ rotate180: !settings.rotate180 }, true)} aria-label="Turn picture 180 degrees" title="Turn 180°">↻</button>
      <button type="button" class:on={settingsOpen} onclick={() => { settingsOpen = !settingsOpen; if (settingsOpen) loadFlips(); }} aria-label="Picture settings" title="Settings">⚙</button>
      <button type="button" onclick={close} aria-label="Close camera">✕</button>
    </header>
    <div class="camera-view">
      {#if streamUrl}<img src={streamUrl} alt="Live view from the robot" onload={() => (statusMessage = "")} onerror={streamFailed} />{/if}
      {#if statusMessage}<p>{statusMessage}</p>{/if}
    </div>
    {#if settingsOpen}
      <div class="camera-settings">
        <div class="checks">
          <label><input type="checkbox" checked={!!settings.auto_wb} onchange={(e) => scheduleSettings({ auto_wb: e.currentTarget.checked }, true)} /> Auto white balance</label>
          <label><input type="checkbox" checked={!!settings.rotate180} onchange={(e) => scheduleSettings({ rotate180: e.currentTarget.checked }, true)} /> Turn 180°</label>
        </div>
        {#each SLIDERS as slider}
          <label class="slider">
            <span>{slider.label}</span>
            <input type="range" min={slider.min} max={slider.max} step={slider.step} value={settings[slider.key] ?? slider.min} oninput={(e) => scheduleSettings({ [slider.key]: Number(e.currentTarget.value) })} />
            <output>{Number(settings[slider.key] ?? slider.min).toFixed(slider.step < 1 ? 2 : 0)}</output>
          </label>
        {/each}
        <div class="checks">
          <span>Look at me</span>
          <label><input type="checkbox" checked={flips.flip_x} onchange={(e) => setFlip("flip_x", e.currentTarget.checked)} /> flip left/right</label>
          <label><input type="checkbox" checked={flips.flip_y} onchange={(e) => setFlip("flip_y", e.currentTarget.checked)} /> flip up/down</label>
        </div>
        <div class="settings-actions">
          <button type="button" onclick={resetSettings}>Reset</button>
          <button type="button" onclick={() => gallery()}>Photos</button>
        </div>
      </div>
    {/if}
  </section>
{/if}

{#if notice}
  <div class="toast" role="status">
    <span>{notice}</span>
    {#if noticeName}<button type="button" onclick={() => gallery(noticeName)}>View</button>{/if}
    <button type="button" aria-label="Dismiss" onclick={() => setNotice("")}>✕</button>
  </div>
{/if}

{#if galleryOpen}
  <div class="sheet-bg" role="presentation" onclick={() => (galleryOpen = false)}></div>
  <div class="photo-sheet" role="dialog" aria-modal="true" aria-label="Photos on the robot">
    <header><h2>Photos</h2><button type="button" onclick={() => (galleryOpen = false)} aria-label="Close photos">✕</button></header>
    {#if selectedPhoto}
      <img class="photo-large" src={photoUrl(selectedPhoto)} alt={selectedPhoto} />
      <p class="photo-name">{selectedPhoto}</p>
      <div class="photo-actions">
        <button type="button" onclick={() => (selectedPhoto = "")}>All photos</button>
        <a href={photoUrl(selectedPhoto, true)} download={selectedPhoto}>Download</a>
        <button type="button" onclick={deleteSelected}>Delete</button>
      </div>
    {:else}
      <div class="photo-grid">
        {#each photos as name}
          <button type="button" onclick={() => (selectedPhoto = name)} aria-label={`View ${name}`}>
            <img src={photoUrl(name)} alt={name} loading="lazy" />
          </button>
        {/each}
      </div>
      {#if galleryMessage}<p class="muted">{galleryMessage}</p>{/if}
    {/if}
  </div>
{/if}

<style>
  .camera-window { position: fixed; z-index: 80; overflow: hidden; border: 1px solid var(--line); border-radius: 18px; background: #000; box-shadow: var(--shadow-float); user-select: none; }
  .camera-bar { display: flex; align-items: center; gap: 5px; padding: 6px 8px; background: #fff; cursor: move; touch-action: none; }
  .camera-bar strong { flex: 1; font-size: 14px; }
  .camera-bar button { min-width: 30px; height: 30px; padding: 0 6px; border: none; border-radius: 15px; background: var(--ground); cursor: pointer; font-size: 11px; font-weight: 700; }
  .camera-bar button.on { background: var(--mpx-yellow); }
  .camera-view { position: relative; }
  .camera-view img { display: block; width: 100%; min-height: 60px; background: #000; }
  .camera-view p { position: absolute; inset: auto 0 0; padding: 6px 10px; background: #000b; color: var(--mpx-yellow); font-size: 12px; }
  .camera-settings { padding: 8px 12px 12px; background: #fff; font-size: 12px; }
  .checks { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin: 6px 0; }
  .checks label { display: flex; align-items: center; gap: 5px; }
  .camera-settings input { accent-color: var(--ink); }
  .slider { display: flex; align-items: center; gap: 8px; margin: 6px 0; }
  .slider span { width: 76px; flex: none; }
  .slider input { flex: 1; min-width: 0; accent-color: var(--ink); }
  .slider output { width: 34px; text-align: right; color: var(--sub); }
  .settings-actions, .photo-actions { display: flex; gap: 8px; margin-top: 8px; }
  .settings-actions button, .photo-actions button, .photo-actions a, .photo-sheet header button { border: none; border-radius: 12px; padding: 8px 12px; background: var(--ground); color: var(--ink); text-decoration: none; cursor: pointer; }
  .toast { position: fixed; z-index: 110; left: 50%; bottom: 88px; transform: translateX(-50%); display: flex; align-items: center; gap: 10px; max-width: 90vw; padding: 10px 14px; border-radius: 18px; background: var(--ink); color: #fff; box-shadow: var(--shadow-float); font-size: 13px; }
  .toast button { border: none; background: transparent; color: var(--mpx-yellow); cursor: pointer; font-weight: 700; }
  .sheet-bg { position: fixed; inset: 0; z-index: 90; background: #0005; }
  .photo-sheet { position: fixed; z-index: 91; left: 50%; bottom: 0; transform: translateX(-50%); width: min(560px, 100%); max-height: 82vh; overflow: auto; padding: 12px 16px calc(18px + var(--safe-bottom)); border-radius: 26px 26px 0 0; background: #fff; }
  .photo-sheet header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
  .photo-sheet h2 { font-size: 18px; }
  .photo-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
  .photo-grid button { padding: 0; border: none; border-radius: 12px; overflow: hidden; background: var(--ground); cursor: pointer; }
  .photo-grid img { display: block; width: 100%; aspect-ratio: 4 / 3; object-fit: cover; }
  .photo-large { display: block; width: 100%; border-radius: 16px; }
  .photo-name { margin: 8px 0; color: var(--sub); font-family: var(--mono); font-size: 12px; overflow-wrap: anywhere; }
  .muted { color: var(--sub); font-size: 13px; margin: 8px 0; }
</style>

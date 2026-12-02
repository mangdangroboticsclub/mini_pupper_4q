/* voice_ui.js -- the robot's ears and voice in the web app (python/voice.py serves it)
 *
 * window.mpxVoice: open() the Voice sheet (headset, what it heard, sound board,
 * settings), and Hold to talk -- pttStart()/pttStop(): the phone's microphone,
 * recognised on the robot (POST /v1/voice/ptt). home_ui.js puts both on the home
 * screen. Uses the look of camera_ui.js (window.mpxUI). Settings live on the robot.
 */
(() => {
  "use strict";
  if (window.mpxVoice) return;
  const UI = window.mpxUI;

  let st = null;
  const listeners = new Set();
  async function api(path, body) {
    const r = await fetch(path, body === undefined ? { cache: "no-store" } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    return r.json();
  }
  async function refresh() {
    try { st = await api("/v1/voice/status"); } catch { return; }
    listeners.forEach((fn) => { try { fn(st); } catch {} });
  }

  // ── Hold to talk ──────────────────────────────────────────────────────
  let mic = null, rec = null;
  const pttNote = (t) => listeners.forEach((fn) => { try { fn(st, t); } catch {} });
  async function micStream() {
    if (mic && mic.active) return mic;
    if (!window.isSecureContext || !navigator.mediaDevices) {
      throw new Error("Chrome blocks the microphone on http pages. Open chrome://flags/#unsafely-treat-insecure-origin-as-secure, add " +
        location.origin + ", set Enabled, Relaunch.");
    }
    mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
    return mic;
  }
  async function pttStart() {
    if (rec) return;
    rec = { chunks: [], stopping: false };
    pttNote("Listening…");
    try {
      const stream = await micStream();
      if (!rec) return;
      let ctx;
      try { ctx = new AudioContext({ sampleRate: 16000 }); } catch { ctx = new AudioContext(); }
      const src = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      proc.onaudioprocess = (ev) => { if (rec && rec.ctx === ctx) rec.chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0))); };
      src.connect(proc); proc.connect(ctx.destination);
      Object.assign(rec, { ctx, src, proc });
      if (rec.stopping) pttStop();
    } catch (err) {
      rec = null;
      pttNote(err.message || String(err));
      UI.toast(err.message && err.message.startsWith("Chrome") ? "Microphone blocked: see the Voice sheet" : "Microphone: " + (err.message || err));
    }
  }
  async function pttStop() {
    if (!rec) return "";
    if (!rec.ctx) { rec.stopping = true; return ""; }
    const r = rec;
    await new Promise((res) => setTimeout(res, 300));        // the end of the last word
    rec = null;
    try { r.src.disconnect(); r.proc.disconnect(); } catch {}
    const rate = r.ctx.sampleRate;
    r.ctx.close();
    let n = 0; for (const c of r.chunks) n += c.length;
    const all = new Float32Array(n); let o = 0; for (const c of r.chunks) { all.set(c, o); o += c.length; }
    const m = Math.floor(n * 16000 / rate), pcm = new Int16Array(m);
    for (let i = 0; i < m; i++) {
      const x = all[Math.min(n - 1, Math.floor(i * rate / 16000))];
      pcm[i] = Math.max(-32768, Math.min(32767, Math.round(x * 32767)));
    }
    if (m < 16000 * 0.3) { pttNote("Too short: hold while you speak"); UI.toast("Hold while you speak"); return ""; }
    pttNote("Thinking…");
    try {
      const j = await (await fetch("/v1/voice/ptt", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: pcm.buffer })).json();
      const t = j.ok ? (j.command ? "✔ " + j.command : "Heard “" + (j.text || "nothing") + "”: not a command") : (j.error || "error");
      pttNote(t); UI.toast(t);
      refresh();
      return t;
    } catch { pttNote("Robot not reachable"); return ""; }
  }
  const recording = () => !!rec;

  // ── the Voice sheet ───────────────────────────────────────────────────
  let sheet = null, lastHeard = "";
  function open() {
    if (sheet) return;
    sheet = UI.sheet("Voice & sounds", () => { sheet = null; });
    const b = sheet.body;
    b.innerHTML = `
      <div class="mpx-card"><div class="mpx-row" style="margin:2px 0">
        <span data-f="dot" style="width:10px;height:10px;border-radius:50%;background:#ccc;flex:none"></span>
        <b data-f="hs" style="flex:1">Checking the headset…</b></div>
        <div class="mpx-note" data-f="devs"></div></div>
      <div class="mpx-row"><button class="mpx-btn yellow" data-a="ptt" style="flex:1;padding:16px;font-size:16px;touch-action:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none">\u{1F3A4}  Hold to talk</button></div>
      <div class="mpx-note" data-f="ptt" style="text-align:center">Hold, say “sit” or “picture”, let go</div>
      <div class="mpx-label">Heard</div>
      <div class="mpx-card" data-f="heard" style="min-height:24px"><span class="mpx-note">Nothing yet</span></div>
      <div class="mpx-note" data-f="robot"></div>
      <div class="mpx-label">Sounds</div>
      <div class="mpx-row" data-f="sb" style="gap:6px"></div>
      <div class="mpx-label">Settings</div>
      <div class="mpx-card">
        <div class="mpx-row"><label><input type="checkbox" data-k="sounds"> Sounds</label>
          <label><input type="checkbox" data-k="action_sounds"> on Quick actions</label>
          <label><input type="checkbox" data-k="battery_sound"> low battery</label></div>
        <div class="mpx-row"><label><input type="checkbox" data-k="moves"> Voice commands move the robot</label></div>
        <div class="mpx-row"><span>Volume</span><input type="range" min="0" max="1" step="0.05" data-k="volume" style="flex:1">
          <select data-k="output"><option value="auto">Headset if connected</option>
            <option value="bluetooth">Headset only</option><option value="default">Board jacks</option></select></div>
        <div class="mpx-row"><label><input type="checkbox" data-k="need_wake"> Wake word</label><select data-k="wake_word"></select>
          <span class="mpx-note">for always-listening; Hold to talk does not need it</span></div>
        <div class="mpx-row"><button class="mpx-btn" data-a="listen">Always listening</button>
          <span class="mpx-note" style="flex:1">needs a microphone on the board (USB)</span></div>
        <div class="mpx-warn" data-f="err"></div>
        <div class="mpx-row" data-f="setup" style="display:none"><button class="mpx-btn primary" data-a="setup">Set up speech (~45 MB, once)</button>
          <span class="mpx-note" data-f="dl"></span></div>
      </div>
      <details class="mpx-card"><summary class="mpx-note" style="cursor:pointer">Headset modes</summary>
        <div class="mpx-note">Music mode plays the sounds (the app keeps it). Headset mode would open the headset's microphone, but on the UNO Q its audio does not reach Linux.</div>
        <div class="mpx-row"><button class="mpx-btn" data-a="a2dp">Music mode</button><button class="mpx-btn" data-a="hfp">Headset mode</button>
          <span class="mpx-note" data-f="hfp"></span></div></details>
      <details class="mpx-card"><summary class="mpx-note" style="cursor:pointer">What it understands</summary>
        <div class="mpx-note" data-f="cmds"></div>
        <div class="mpx-note" style="margin-top:6px">Walking: forward 3 s, back and turns 2 s; “stop” stops at once. The robot stands up first if it is resting. Your own sounds: bark.wav, happy.wav … in the app's sounds folder.</div></details>`;
    const $ = (s) => b.querySelector(s);
    if (st) {
      $('[data-k="wake_word"]').innerHTML = st.wake_words.map((w) => `<option value="${w}">${w}</option>`).join("");
      $('[data-f="sb"]').innerHTML = st.sound_names.concat(st.custom_sounds.filter((x) => !st.sound_names.includes(x)))
        .map((x) => `<button class="mpx-btn" data-s="${x}" style="padding:8px 12px">${x}</button>`).join("");
      $('[data-f="cmds"]').textContent = st.commands.join(" · ");
    }
    const ptt = $('[data-a="ptt"]');
    ptt.addEventListener("pointerdown", (e) => { e.preventDefault(); ptt.style.background = "#111"; ptt.style.color = "#fff"; pttStart(); });
    const up = () => { ptt.style.background = ""; ptt.style.color = ""; if (rec) pttStop(); };
    ptt.addEventListener("pointerup", up); ptt.addEventListener("pointerleave", up); ptt.addEventListener("pointercancel", up);
    ptt.addEventListener("contextmenu", (e) => e.preventDefault());
    b.addEventListener("click", async (e) => {
      const t = e.target.closest("[data-s],[data-a]");
      if (!t) return;
      if (t.dataset.s) { api("/v1/voice/say?s=" + encodeURIComponent(t.dataset.s), {}); return; }
      const a = t.dataset.a;
      if (a === "listen") { await api("/v1/voice/settings", { listen: !st.settings.listen }); refresh(); }
      if (a === "setup") { await api("/v1/voice/model", {}); refresh(); }
      if (a === "a2dp" || a === "hfp") {
        const r = await api("/v1/voice/" + a, {});
        $('[data-f="hfp"]').textContent = r.ok ? (a === "a2dp" ? "music mode on" : "headset mode on") : (r.error || "");
        refresh();
      }
    });
    let tmr = null;
    b.addEventListener("input", (e) => {
      const el = e.target, k = el.dataset.k;
      if (!k || !st) return;
      const v = el.type === "checkbox" ? el.checked : el.type === "range" ? Number(el.value) : el.value;
      st.settings[k] = v;
      clearTimeout(tmr);
      tmr = setTimeout(() => api("/v1/voice/settings", { [k]: v }).then(refresh), el.type === "range" ? 200 : 0);
    });
    lastHeard = "";
    render(st);
    refresh();
  }
  function render(s, note) {
    if (!sheet || !s) return;
    const b = sheet.body, $ = (q) => b.querySelector(q);
    if (note !== undefined) { $('[data-f="ptt"]').textContent = note; return; }
    const hs = s.headset || {};
    const ok = hs.state === "connected";
    $('[data-f="dot"]').style.background = ok ? "#22a447" : "#e0a100";
    $('[data-f="hs"]').textContent = ok ? (hs.name || "Headset") + " connected" :
      hs.state === "none" ? "No Bluetooth headset connected" :
      hs.state === "no_pipewire" ? "Sound system not reachable: restart the robot app" : "Checking the headset…";
    $('[data-f="devs"]').textContent = ok ? (hs.mic ? "headset mode" : "music mode · sounds play here") : "Sounds play on the board's jacks";
    const set = s.settings;
    $('[data-a="listen"]').textContent = set.listen ? "Stop always listening" : "Always listening";
    $('[data-a="listen"]').className = "mpx-btn" + (set.listen ? " primary" : "");
    $('[data-f="err"]').textContent = set.listen ? (s.error || "") : "";
    const dl = s.download;
    $('[data-f="setup"]').style.display = s.model !== "ready" || !s.vosk || (dl && dl.busy) ? "flex" : "none";
    $('[data-f="dl"]').textContent = dl ? (dl.error ? dl.error : dl.busy ? (dl.step || "") + (dl.total ? " " + Math.round(100 * dl.done / dl.total) + "%" : "") : dl.step || "") : "";
    for (const el of b.querySelectorAll("[data-k]")) {
      if (document.activeElement === el) continue;
      if (el.type === "checkbox") el.checked = !!set[el.dataset.k]; else el.value = set[el.dataset.k];
    }
    const h = s.heard || [];
    const key = h.map((x) => x.t).join() + s.last_command;
    if (key !== lastHeard) {
      lastHeard = key;
      const hb = $('[data-f="heard"]');
      hb.innerHTML = "";
      for (const x of h.slice(-3)) { const d = document.createElement("div"); d.className = "mpx-note"; d.textContent = "“" + x.text + "”"; hb.appendChild(d); }
      if (s.last_command) { const d = document.createElement("div"); d.style.fontWeight = "700"; d.textContent = "→ " + s.last_command; hb.appendChild(d); }
      if (!hb.children.length) hb.innerHTML = '<span class="mpx-note">Nothing yet</span>';
    }
    $('[data-f="robot"]').textContent = s.robot ? "Robot: " + s.robot : "";
  }
  listeners.add(render);

  window.mpxVoice = {
    open, pttStart, pttStop, recording, refresh,
    status: () => st, onChange: (fn) => listeners.add(fn),
  };
  // the status: often while the sheet is open, now and then for the home card's headset dot
  (function tick() {
    if (sheet || document.visibilityState === "visible") refresh();
    setTimeout(tick, sheet ? 700 : 3000);
  })();
})();

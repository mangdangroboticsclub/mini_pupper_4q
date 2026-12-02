/* camera_ui.js -- the robot's camera in the web app (python/camera.py serves it)
 *
 * Also the look shared by the added parts (window.mpxUI): bottom sheets, buttons
 * and short messages in the web app's own style (white cards, Inter, grey tiles).
 * home_ui.js puts the Camera / Photo / Hold to talk / Voice tiles on the home screen.
 *
 * window.mpxCamera: open()/close()/toggle() the live window, photo() takes a picture
 * (kept on the robot, photos/), gallery() shows them. The window can be dragged,
 * resized (S / M / L) and turned 180 degrees; the gear opens the picture settings
 * (kept on the robot, camera.json). The stream runs only while the window is open.
 */
(() => {
  "use strict";
  if (window.mpxCamera) return;

  // ── the shared look ───────────────────────────────────────────────────
  const FONT = 'Inter, "SF Pro Display", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
  const css = `
  .mpx-sheet-bg{position:fixed;inset:0;z-index:9990;background:#0004;opacity:0;transition:opacity .2s}
  .mpx-sheet-bg.show{opacity:1}
  .mpx-sheet{position:fixed;left:0;right:0;bottom:0;z-index:9991;max-height:82vh;overflow:auto;background:#fff;
    border-radius:26px 26px 0 0;box-shadow:0 -8px 30px #0002;font:15px/1.4 ${FONT};color:#111;
    padding:10px 16px calc(18px + env(safe-area-inset-bottom));transform:translateY(100%);transition:transform .22s ease-out;
    max-width:560px;margin:0 auto}
  .mpx-sheet.show{transform:none}
  .mpx-sheet .grab{width:40px;height:5px;border-radius:3px;background:#e2e1de;margin:0 auto 8px}
  .mpx-sheet .sh-head{display:flex;align-items:center;gap:10px;margin-bottom:8px}
  .mpx-sheet .sh-head h3{flex:1;margin:0;font:800 18px/26px ${FONT}}
  .mpx-round{width:40px;height:40px;border-radius:50%;border:none;background:rgb(243,243,241);color:#111;
    display:inline-flex;align-items:center;justify-content:center;cursor:pointer;font:600 15px ${FONT};flex:none}
  .mpx-btn{border:none;border-radius:16px;background:rgb(243,243,241);color:#111;padding:10px 14px;
    font:600 14px/20px ${FONT};cursor:pointer;-webkit-tap-highlight-color:transparent}
  .mpx-btn.primary{background:#111;color:#fff}
  .mpx-btn.yellow{background:#FFE100;color:#111}
  .mpx-btn:disabled{opacity:.5}
  .mpx-card{background:#fff;border:1px solid rgb(234,233,230);border-radius:20px;padding:10px 12px;margin:8px 0}
  .mpx-label{font:700 12px/16px ${FONT};letter-spacing:.06em;text-transform:uppercase;color:#77756f;margin:14px 2px 6px}
  .mpx-note{font:13px/18px ${FONT};color:#77756f}
  .mpx-warn{font:13px/18px ${FONT};color:#b45309}
  .mpx-row{display:flex;align-items:center;gap:10px;margin:8px 0;flex-wrap:wrap}
  .mpx-row label{display:flex;align-items:center;gap:8px}
  .mpx-sheet input[type=range]{accent-color:#111}
  .mpx-sheet input[type=checkbox]{accent-color:#111;width:18px;height:18px}
  .mpx-sheet select{border:none;border-radius:12px;background:rgb(243,243,241);padding:7px 10px;font:600 14px ${FONT};color:#111}
  .mpx-toast{position:fixed;left:50%;bottom:96px;z-index:10000;transform:translate(-50%,20px);opacity:0;
    background:#111;color:#fff;border-radius:999px;padding:10px 16px;font:600 14px ${FONT};
    transition:all .2s;max-width:86vw;text-align:center;pointer-events:none}
  .mpx-toast.show{opacity:1;transform:translate(-50%,0)}
  .mpx-toast a{color:#FFE100;pointer-events:auto;margin-left:8px;text-decoration:none}

  .mpxcam{position:fixed;z-index:9980;background:#000;border-radius:18px;overflow:hidden;
    box-shadow:0 8px 28px #0005;user-select:none;-webkit-user-select:none;border:1px solid rgb(234,233,230)}
  .mpxcam-bar{display:flex;align-items:center;gap:6px;padding:6px 8px;background:#fff;color:#111;
    font:800 14px ${FONT};cursor:move;touch-action:none}
  .mpxcam-bar b{flex:1;font-weight:800}
  .mpxcam-bar button{width:30px;height:30px;border-radius:50%;border:none;background:rgb(243,243,241);color:#111;
    font:700 13px ${FONT};cursor:pointer;display:inline-flex;align-items:center;justify-content:center;padding:0}
  .mpxcam-bar button.on{background:#FFE100}
  .mpxcam-view{position:relative}
  .mpxcam img{display:block;width:100%;height:auto;background:#000;min-height:60px}
  .mpxcam-msg{position:absolute;left:0;right:0;bottom:0;padding:6px 10px;background:#000b;color:#FFE100;
    font:13px ${FONT};display:none}
  .mpxcam-set{display:none;padding:6px 12px 10px;background:#fff;font:13px ${FONT};color:#111}
  .mpxcam-set.open{display:block}
  .mpxcam-set .r{display:flex;align-items:center;gap:8px;margin:6px 0}
  .mpxcam-set .r span{width:76px;flex:none;color:#55534e}
  .mpxcam-set .r input[type=range]{flex:1;min-width:0;accent-color:#111}
  .mpxcam-set .r output{width:38px;text-align:right;flex:none;color:#77756f}
  .mpxcam-set label{display:flex;align-items:center;gap:6px;margin-right:12px}
  .mpx-gal{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}
  .mpx-gal img{width:100%;aspect-ratio:4/3;object-fit:cover;border-radius:12px;background:rgb(243,243,241);cursor:pointer}
  .mpx-big img{width:100%;border-radius:16px;display:block}`;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  let toastEl = null, toastTimer = null;
  function toast(text, link) {
    if (!toastEl) { toastEl = document.createElement("div"); toastEl.className = "mpx-toast"; document.body.appendChild(toastEl); }
    toastEl.textContent = text;
    if (link) {
      const a = document.createElement("a");
      a.href = "#"; a.textContent = link.label;
      a.addEventListener("click", (e) => { e.preventDefault(); link.fn(); });
      toastEl.appendChild(a);
    }
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), link ? 4000 : 2500);
  }

  function sheet(title, onClose) {
    const bg = document.createElement("div");
    bg.className = "mpx-sheet-bg";
    const el = document.createElement("div");
    el.className = "mpx-sheet";
    el.innerHTML = `<div class="grab"></div><div class="sh-head"><h3></h3><button class="mpx-round" aria-label="Close">✕</button></div><div class="sh-body"></div>`;
    el.querySelector("h3").textContent = title;
    const body = el.querySelector(".sh-body");
    function close() {
      el.classList.remove("show"); bg.classList.remove("show");
      setTimeout(() => { el.remove(); bg.remove(); }, 230);
      onClose && onClose();
    }
    el.querySelector(".sh-head button").addEventListener("click", close);
    bg.addEventListener("click", close);
    document.body.appendChild(bg); document.body.appendChild(el);
    requestAnimationFrame(() => { bg.classList.add("show"); el.classList.add("show"); });
    return { el, body, close };
  }

  const listeners = new Set();
  window.mpxUI = { toast, sheet, FONT, onChange: (fn) => listeners.add(fn) };
  const changed = () => listeners.forEach((fn) => { try { fn(); } catch {} });

  // ── the live window ───────────────────────────────────────────────────
  const KEY = "mpx.camera";
  const load = () => { try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch { return {}; } };
  const save = (p) => { try { localStorage.setItem(KEY, JSON.stringify(p)); } catch { /* private mode */ } };
  const prefs = Object.assign({ open: false, x: 12, y: 70, size: "M" }, load());
  delete prefs.rot;
  const WIDTH = { S: 200, M: 320, L: 480 };
  const SLIDERS = [
    ["brightness", "Brightness", -50, 50, 1, (v) => (v > 0 ? "+" : "") + Math.round(v)],
    ["contrast", "Contrast", 0.5, 2.0, 0.05, (v) => v.toFixed(2)],
    ["saturation", "Colour", 0, 2.5, 0.05, (v) => v.toFixed(2)],
    ["warmth", "Warmth", -50, 50, 1, (v) => (v > 0 ? "+" : "") + Math.round(v)],
    ["gamma", "Gamma", 0.5, 2.0, 0.05, (v) => v.toFixed(2)],
  ];

  const win = document.createElement("div");
  win.className = "mpxcam";
  win.innerHTML = `
    <div class="mpxcam-bar"><b>Camera</b>
      <button data-a="photo" title="Take a photo (kept on the robot)">\u{1F4F8}</button>
      <button data-a="size" title="Size">M</button>
      <button data-a="rot" title="Turn the picture 180°">↻</button>
      <button data-a="set" title="Picture settings">⚙</button>
      <button data-a="close" title="Close">✕</button></div>
    <div class="mpxcam-view"><img alt=""><div class="mpxcam-msg"></div></div>
    <div class="mpxcam-set">
      <div class="r"><label><input type="checkbox" data-k="auto_wb"> Auto white balance</label>
        <label><input type="checkbox" data-k="rotate180"> Turn 180°</label></div>
      ${SLIDERS.map(([k, label, lo, hi, step]) => `
      <div class="r"><span>${label}</span><input type="range" data-k="${k}" min="${lo}" max="${hi}" step="${step}"><output data-o="${k}"></output></div>`).join("")}
      <div class="r"><span>Look at me</span><label><input type="checkbox" data-f="flip_x"> flip left/right</label>
        <label><input type="checkbox" data-f="flip_y"> flip up/down</label></div>
      <div class="r"><button class="mpx-btn" data-a="reset">Reset</button><button class="mpx-btn" data-a="gallery">Photos</button></div>
    </div>`;
  const img = win.querySelector("img");
  const msg = win.querySelector(".mpxcam-msg");
  const sizeBtn = win.querySelector('[data-a="size"]');
  const rotBtn = win.querySelector('[data-a="rot"]');
  const setBtn = win.querySelector('[data-a="set"]');
  const panel = win.querySelector(".mpxcam-set");

  function place() {
    const w = WIDTH[prefs.size] || 320;
    win.style.width = Math.min(w, window.innerWidth - 16) + "px";
    const maxX = Math.max(0, window.innerWidth - win.offsetWidth - 4);
    const maxY = Math.max(0, window.innerHeight - win.offsetHeight - 4);
    prefs.x = Math.min(Math.max(4, prefs.x), maxX);
    prefs.y = Math.min(Math.max(4, prefs.y), maxY);
    win.style.left = prefs.x + "px";
    win.style.top = prefs.y + "px";
    sizeBtn.textContent = prefs.size;
  }

  let tune = {};
  function showTune(s) {
    tune = s || tune;
    for (const el of panel.querySelectorAll("[data-k]")) {
      const k = el.dataset.k;
      if (!(k in tune)) continue;
      if (el.type === "checkbox") el.checked = !!tune[k];
      else if (document.activeElement !== el) el.value = tune[k];
    }
    for (const [k, , , , , fmt] of SLIDERS) {
      const o = panel.querySelector(`[data-o="${k}"]`);
      if (o && k in tune) o.textContent = fmt(Number(tune[k]));
    }
    rotBtn.classList.toggle("on", !!tune.rotate180);
  }
  async function getTune() {
    try { const j = await (await fetch("/v1/camera/settings", { cache: "no-store" })).json(); if (j.ok) showTune(j.settings); } catch {}
  }
  let sendTimer = null, pending = {};
  function setTune(changes, now) {
    Object.assign(pending, changes); Object.assign(tune, changes); showTune();
    clearTimeout(sendTimer);
    sendTimer = setTimeout(async () => {
      const body = pending; pending = {};
      try {
        const j = await (await fetch("/v1/camera/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })).json();
        if (j.ok && !Object.keys(pending).length) showTune(j.settings);
      } catch { showMsg("Could not save the setting"); }
    }, now ? 0 : 120);
  }
  // "Look at me" (face_track.py): if the head turns away from the face, flip that axis
  async function getFlips() {
    try {
      const f = await (await fetch("/v1/face/status", { cache: "no-store" })).json();
      for (const k of ["flip_x", "flip_y"]) panel.querySelector(`[data-f="${k}"]`).checked = !!f[k];
    } catch {}
  }
  panel.addEventListener("change", (e) => {
    const k = e.target.dataset && e.target.dataset.f;
    if (!k) return;
    fetch("/v1/face", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ [k]: e.target.checked }) }).catch(() => {});
  });
  panel.addEventListener("input", (e) => {
    const el = e.target;
    if (!el.dataset || !el.dataset.k) return;
    setTune({ [el.dataset.k]: el.type === "checkbox" ? el.checked : Number(el.value) }, el.type === "checkbox");
  });

  let poll = null;
  function showMsg(t) { msg.textContent = t || ""; msg.style.display = t ? "block" : "none"; }
  async function checkStatus() {
    try {
      const s = await (await fetch("/v1/camera/status", { cache: "no-store" })).json();
      if (s.state === "error") showMsg("Camera: " + (s.error || "not available"));
      else if (s.state === "starting") showMsg("Starting the camera…");
      else showMsg("");
    } catch { showMsg("Robot not reachable"); }
  }
  function open() {
    prefs.open = true; save(prefs);
    if (!win.isConnected) document.body.appendChild(win);
    img.src = "/v1/camera/stream.mjpg?t=" + Date.now();
    place(); showMsg("Starting the camera…"); getTune();
    clearInterval(poll); poll = setInterval(checkStatus, 2000);
    changed();
  }
  function close() {
    prefs.open = false; save(prefs);
    img.removeAttribute("src"); img.src = "";
    win.remove(); clearInterval(poll);
    changed();
  }
  img.addEventListener("load", () => showMsg(""));
  img.addEventListener("error", () => {
    if (!prefs.open) return;
    checkStatus();
    setTimeout(() => prefs.open && (img.src = "/v1/camera/stream.mjpg?t=" + Date.now()), 3000);
  });

  // ── photos (kept on the robot) ────────────────────────────────────────
  let busy = false;
  async function photo() {
    if (busy) return;
    busy = true;
    toast("Taking a photo…");
    try {
      const r = await fetch("/v1/camera/photo", { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || "no picture");
      toast("Photo saved on the robot", { label: "View", fn: () => gallery(j.name) });
    } catch (e) { toast("Photo: " + (e.message || "failed")); }
    busy = false;
  }
  async function gallery(show) {
    const sh = sheet("Photos");
    sh.body.innerHTML = `<div class="mpx-note">Loading…</div>`;
    let names = [];
    try { names = (await (await fetch("/v1/camera/photos", { cache: "no-store" })).json()).photos || []; } catch {}
    function grid() {
      if (!names.length) { sh.body.innerHTML = `<div class="mpx-note">No photos yet. Take one with the \u{1F4F8} button, the Photo tile or say "puppy, picture".</div>`; return; }
      sh.body.innerHTML = `<div class="mpx-note" style="margin-bottom:8px">${names.length} photo${names.length > 1 ? "s" : ""} on the robot</div><div class="mpx-gal"></div>`;
      const g = sh.body.querySelector(".mpx-gal");
      for (const n of names) {
        const im = document.createElement("img");
        im.loading = "lazy"; im.src = "/v1/camera/photos/" + n; im.alt = n;
        im.addEventListener("click", () => big(n));
        g.appendChild(im);
      }
    }
    function big(n) {
      const t = n.replace("photo_", "").replace(".jpg", "");
      const when = t.length >= 15 ? `${t.slice(6, 8)}/${t.slice(4, 6)} ${t.slice(9, 11)}:${t.slice(11, 13)}:${t.slice(13, 15)}` : n;
      sh.body.innerHTML = `<div class="mpx-big"><img src="/v1/camera/photos/${n}"></div>
        <div class="mpx-row"><span class="mpx-note" style="flex:1">${when}</span>
        <button class="mpx-btn" data-b="back">All photos</button>
        <a class="mpx-btn primary" style="text-decoration:none" href="/v1/camera/photos/${n}?download=1" download="${n}">Download</a>
        <button class="mpx-btn" data-b="del">Delete</button></div>`;
      sh.body.querySelector('[data-b="back"]').onclick = grid;
      sh.body.querySelector('[data-b="del"]').onclick = async () => {
        try { await fetch(`/v1/camera/photos/${n}/delete`, { method: "POST" }); } catch {}
        names = names.filter((x) => x !== n); grid();
      };
    }
    if (show && names.includes(show)) big(show); else grid();
  }

  win.addEventListener("click", async (e) => {
    const a = e.target && e.target.closest && e.target.closest("[data-a]") && e.target.closest("[data-a]").dataset.a;
    if (!a) return;
    e.stopPropagation();
    if (a === "close") close();
    if (a === "size") { prefs.size = { S: "M", M: "L", L: "S" }[prefs.size] || "M"; place(); save(prefs); }
    if (a === "rot") setTune({ rotate180: !tune.rotate180 }, true);
    if (a === "set") { panel.classList.toggle("open"); setBtn.classList.toggle("on", panel.classList.contains("open")); place(); getFlips(); }
    if (a === "photo") photo();
    if (a === "gallery") gallery();
    if (a === "reset") {
      try {
        const j = await (await fetch("/v1/camera/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reset: true }) })).json();
        if (j.ok) showTune(j.settings);
      } catch { showMsg("Could not reset"); }
    }
  });

  const bar = win.querySelector(".mpxcam-bar");
  let drag = null;
  bar.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button")) return;
    drag = { dx: e.clientX - prefs.x, dy: e.clientY - prefs.y };
    bar.setPointerCapture(e.pointerId);
  });
  bar.addEventListener("pointermove", (e) => { if (!drag) return; prefs.x = e.clientX - drag.dx; prefs.y = e.clientY - drag.dy; place(); });
  const end = () => { if (drag) { drag = null; save(prefs); } };
  bar.addEventListener("pointerup", end);
  bar.addEventListener("pointercancel", end);
  window.addEventListener("resize", () => win.isConnected && place());

  window.mpxCamera = { open, close, toggle: () => (prefs.open ? close() : open()), isOpen: () => !!prefs.open, photo, gallery };
  function start() { if (prefs.open) open(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

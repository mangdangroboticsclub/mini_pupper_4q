/* home_ui.js -- "Camera & voice" on the web app's home screen (python/camera.py serves it)
 *
 * A card under Quick actions / RL actions, built with the web app's own classes
 * (copied from its Quick actions card at run time, so it matches the app and keeps
 * matching after an update): Camera (the live window), Photo (a picture kept on
 * the robot), Hold to talk (the phone's microphone, recognised on the robot) and
 * Voice (headset, sounds, settings). It is put back whenever the app redraws its
 * home screen. Needs camera_ui.js (window.mpxCamera, mpxUI) and voice_ui.js (mpxVoice).
 */
(() => {
  "use strict";
  if (window.__mpxHome) return;
  window.__mpxHome = true;

  const ICON = {
    cam: '<path d="M4 8.5A2.5 2.5 0 0 1 6.5 6h1.7l1.3-2h5l1.3 2h1.7A2.5 2.5 0 0 1 20 8.5v8A2.5 2.5 0 0 1 17.5 19h-11A2.5 2.5 0 0 1 4 16.5z"/><circle cx="12" cy="12.5" r="3.6"/>',
    photo: '<rect x="3.5" y="5" width="17" height="14" rx="2.5"/><circle cx="9" cy="10" r="1.8"/><path d="M20.5 15.5l-4.8-4.8L6 19"/>',
    talk: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/>',
    voice: '<path d="M4 14v-2a8 8 0 0 1 16 0v2"/><rect x="3" y="13.5" width="4.5" height="6.5" rx="2"/><rect x="16.5" y="13.5" width="4.5" height="6.5" rx="2"/>',
  };
  const svg = (k) => `<svg viewBox="0 0 24 24" width="34" height="34" fill="none" stroke="#111" stroke-width="1.8"
    stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[k]}</svg>`;
  const TILES = [
    { id: "cam", label: "Camera", icon: "cam" },
    { id: "photo", label: "Photo", icon: "photo" },
    { id: "talk", label: "Hold to talk", icon: "talk" },
    { id: "voice", label: "Voice", icon: "voice" },
  ];

  const style = document.createElement("style");
  style.textContent = `
    .mpx-home .mpx-status{font:600 12px/16px ${(window.mpxUI || {}).FONT || "sans-serif"};color:#77756f;display:flex;align-items:center;gap:6px}
    .mpx-home .mpx-status i{width:8px;height:8px;border-radius:50%;background:#ccc;display:inline-block}
    .mpx-home button.mpx-on{background:#FFE100 !important}
    .mpx-home button.mpx-rec{background:#111 !important}
    .mpx-home button.mpx-rec svg{stroke:#fff}
    .mpx-home button.mpx-rec span:last-child{color:#fff}
    .mpx-home button[data-t="talk"]{touch-action:none;user-select:none;-webkit-user-select:none;-webkit-touch-callout:none}`;
  document.head.appendChild(style);

  let card = null;

  function build(tpl) {
    // the app's classes, from its own Quick actions card
    const cls = (sel, drop) => {
      const el = tpl.querySelector(sel);
      return el ? (el.getAttribute("class") || "").split(/\s+/).filter((c) => c && c !== drop).join(" ") : "";
    };
    const sec = document.createElement("section");
    sec.className = (tpl.getAttribute("class") || "").split(/\s+/).filter((c) => c && c !== "rl").join(" ") + " mpx-home";
    const head = document.createElement("div");
    head.className = cls('[class*="quick-head"]');
    const h2 = document.createElement("h2");
    h2.className = cls("h2");
    h2.textContent = "Camera & voice";
    const status = document.createElement("span");
    status.className = "mpx-status";
    status.innerHTML = "<i></i><span>headset</span>";
    head.append(h2, status);
    const ul = document.createElement("ul");
    ul.className = cls("ul", "rl-grid");
    const btnCls = cls("li button"), icoCls = cls("li button > span"), lblCls = cls('li button > span:last-child');
    for (const t of TILES) {
      const li = document.createElement("li");
      const b = document.createElement("button");
      b.className = btnCls;
      b.dataset.t = t.id;
      b.setAttribute("aria-label", t.label);
      b.innerHTML = `<span class="${icoCls}">${svg(t.icon)}</span><span class="${lblCls}">${t.label}</span>`;
      li.appendChild(b);
      ul.appendChild(li);
    }
    sec.append(head, ul);
    wire(sec);
    return sec;
  }

  function wire(sec) {
    sec.querySelector('[data-t="cam"]').addEventListener("click", () => window.mpxCamera && window.mpxCamera.toggle());
    sec.querySelector('[data-t="photo"]').addEventListener("click", () => window.mpxCamera && window.mpxCamera.photo());
    sec.querySelector('[data-t="voice"]').addEventListener("click", () => window.mpxVoice && window.mpxVoice.open());
    const talk = sec.querySelector('[data-t="talk"]');
    talk.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      if (!window.mpxVoice) return;
      talk.classList.add("mpx-rec");
      window.mpxVoice.pttStart();
    });
    const up = () => {
      if (!talk.classList.contains("mpx-rec")) return;
      talk.classList.remove("mpx-rec");
      window.mpxVoice && window.mpxVoice.pttStop();
    };
    talk.addEventListener("pointerup", up);
    talk.addEventListener("pointerleave", up);
    talk.addEventListener("pointercancel", up);
    talk.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  function update() {
    if (!card || !card.isConnected) return;
    const camOn = window.mpxCamera && window.mpxCamera.isOpen();
    card.querySelector('[data-t="cam"]').classList.toggle("mpx-on", !!camOn);
    const s = window.mpxVoice && window.mpxVoice.status();
    const hs = (s && s.headset) || {};
    const i = card.querySelector(".mpx-status i"), t = card.querySelector(".mpx-status span");
    if (hs.state === "connected") { i.style.background = "#22a447"; t.textContent = hs.name || "headset"; }
    else { i.style.background = "#d4d2cc"; t.textContent = hs.state === "no_pipewire" ? "sound off" : "no headset"; }
  }

  // put the card on the home screen, and back whenever the app redraws it
  function ensure() {
    const scroll = document.querySelector('[class*="home-scroll"]');
    if (!scroll) return;
    if (card && card.isConnected && card.parentElement === scroll && scroll.lastElementChild === card) return;
    const tpl = [...scroll.querySelectorAll('section[class*="quick"]')].filter((s) => !s.classList.contains("mpx-home"))[0];
    if (!tpl) return;
    if (!card || !card.isConnected) card = build(tpl);
    scroll.appendChild(card);
    update();
  }
  let pending = false;
  new MutationObserver(() => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; ensure(); });
  }).observe(document.body, { childList: true, subtree: true });
  window.mpxUI && window.mpxUI.onChange(update);
  window.mpxVoice && window.mpxVoice.onChange(() => update());
  setInterval(update, 2000);
  ensure();
})();

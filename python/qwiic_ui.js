/* qwiic_ui.js -- "Qwiic" on the web app's Settings tab (python/qwiic.py serves it)
 *
 * What is plugged into the UNO Q's Qwiic connector; the Modulino Distance (live, "Stop before walls"), the Buzzer
 * (tunes) and the LED Matrix (a text, an icon or a drawing). Each part shows only when its module is there.
 * Put back whenever the app redraws its Settings screen.
 */
(() => {
  "use strict";
  if (window.__mpxQwiic) return;
  window.__mpxQwiic = true;

  const FONT = (window.mpxUI || {}).FONT || "sans-serif";
  const style = document.createElement("style");
  style.textContent = `
    .mpx-qw{background:#fff;border:1px solid #e9e7e1;border-radius:20px;padding:16px;margin:18px 0 14px;font-family:${FONT};color:#111}
    .mpx-qw [hidden]{display:none !important}
    .mpx-qw .top{display:flex;align-items:center;justify-content:space-between;gap:12px}
    .mpx-qw h3{margin:0;font-size:17px;font-weight:700}
    .mpx-qw h4{margin:16px 0 8px;font-size:13px;font-weight:700}
    .mpx-qw p{margin:4px 0 0;font-size:13px;line-height:18px;color:#6b6963}
    .mpx-qw p.bad{color:#b3261e;font-weight:600}
    .mpx-qw ul.dev{list-style:none;margin:10px 0 0;padding:0;font-size:14px;line-height:20px}
    .mpx-qw ul.dev li{display:flex;justify-content:space-between;gap:12px;padding:4px 0}
    .mpx-qw ul.dev span:last-child{color:#6b6963;font-variant-numeric:tabular-nums}
    .mpx-qw button{font:600 14px ${FONT};color:#111;border:0;border-radius:12px;background:#f1f0ec;min-height:44px;padding:0 14px;cursor:pointer}
    .mpx-qw button:disabled{opacity:.5}
    .mpx-qw button:focus-visible,.mpx-qw input:focus-visible{outline:3px solid #2D6BCB;outline-offset:2px}
    .mpx-qw button.on{background:#111;color:#fff}
    .mpx-qw button.go{background:#FFE100;font-weight:700}
    .mpx-qw .line{display:flex;gap:8px}
    .mpx-qw input[type=text]{flex:1;min-width:0;height:44px;box-sizing:border-box;border:1px solid #d9d6ce;border-radius:12px;padding:0 12px;font:500 16px ${FONT};color:#111;background:#fff}
    .mpx-qw .chips{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
    .mpx-qw .mm{display:flex;align-items:baseline;gap:6px;font-variant-numeric:tabular-nums}
    .mpx-qw .mm b{font-size:40px;line-height:44px;font-weight:800}
    .mpx-qw .bar{height:8px;border-radius:4px;background:#f1f0ec;overflow:hidden;margin:4px 0 12px}
    .mpx-qw .bar i{display:block;height:100%;width:0;background:#111;border-radius:4px;transition:width .2s}
    .mpx-qw .wall .bar i{background:#b3261e}
    .mpx-qw button.sw{display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;text-align:left;background:none;padding:0}
    .mpx-qw .sw i{flex:none;width:46px;height:28px;border-radius:14px;background:#d4d2cc;position:relative;transition:background .15s}
    .mpx-qw .sw i::after{content:"";position:absolute;left:3px;top:3px;width:22px;height:22px;border-radius:50%;background:#fff;transition:left .15s}
    .mpx-qw .sw[aria-checked=true] i{background:#22a447}
    .mpx-qw .sw[aria-checked=true] i::after{left:21px}
    @media (prefers-reduced-motion:reduce){.mpx-qw *,.mpx-qw *::after{transition:none !important}}
    .mpx-qw .icons{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
    .mpx-qw .icons button{display:flex;flex-direction:column;align-items:center;gap:6px;padding:8px 4px;background:#111;color:#fff;font-size:12px}
    .mpx-qw .icons button.on{outline:3px solid #FFE100;outline-offset:-3px}
    .mpx-qw .icons svg{width:60px;height:40px;display:block}
    .mpx-qw .pad{display:grid;grid-template-columns:repeat(12,1fr);gap:2px;background:#111;border-radius:12px;padding:8px;touch-action:none;user-select:none;-webkit-user-select:none;cursor:crosshair}
    .mpx-qw .pad i{aspect-ratio:1;border-radius:50%;background:#2c2c2c}
    .mpx-qw .pad i.on{background:#6db4ff}`;
  document.head.appendChild(style);

  let card = null, state = null, busy = false, note = "", bad = false, speed = "normal", seen = false;
  const px = Array.from({ length: 96 }, () => false);
  const $ = (q) => card.querySelector(q);

  const svg = (rows) => `<svg viewBox="0 0 12 8" aria-hidden="true">` + rows.map((r, y) => [...r].map((c, x) =>
    `<circle cx="${x + .5}" cy="${y + .5}" r=".38" fill="${c === "#" ? "#6db4ff" : "#2c2c2c"}"/>`).join("")).join("") + `</svg>`;

  function build() {
    const el = document.createElement("section");
    el.className = "mpx-qw";
    el.innerHTML = `
      <div class="top"><h3>Qwiic</h3><button type="button" class="scan">Scan again</button></div>
      <p class="st" role="status">Looking…</p>
      <ul class="dev"></ul>
      <div class="ds" hidden>
        <h4>Distance</h4>
        <div class="mm"><b></b><span></span></div>
        <div class="bar"><i></i></div>
        <button type="button" class="sw guard" role="switch" aria-checked="false"><span>Stop before walls</span><i></i></button>
        <p>Point the sensor forward. The robot stops walking forward when something is this close. Turning and
          backing up still work. Tricks and jumps don't check. It can miss glass and very dark things.</p>
        <div class="chips cm" role="group" aria-label="How close"><button type="button" data-cm="20">20 cm</button
          ><button type="button" data-cm="30">30 cm</button><button type="button" data-cm="50">50 cm</button></div>
      </div>
      <div class="bz" hidden>
        <h4>Buzzer</h4>
        <div class="chips tunes"></div>
        <button type="button" class="sw snd" role="switch" aria-checked="true"><span>Sounds for walls and the backflip test</span><i></i></button>
      </div>
      <div class="mx" hidden>
        <h4>Text on the LED Matrix</h4>
        <div class="line"><input type="text" maxlength="80" placeholder="HELLO" aria-label="Text for the LED Matrix"
          autocomplete="off"><button type="button" class="go txt">Show</button></div>
        <div class="chips sp" role="group" aria-label="Scrolling speed">
          <button type="button" data-s="slow">Slow</button><button type="button" data-s="normal" class="on">Normal</button
          ><button type="button" data-s="fast">Fast</button></div>
        <h4>Icons</h4>
        <div class="icons"></div>
        <h4>Draw</h4>
        <div class="pad" aria-label="Drawing, 12 by 8 dots">${"<i></i>".repeat(96)}</div>
        <div class="chips"><button type="button" class="go draw">Show drawing</button
          ><button type="button" class="clr">Clear</button></div>
        <h4>Matrix</h4>
        <div class="chips"><button type="button" class="off">Turn off</button
          ><button type="button" class="flip" aria-pressed="false">Upside down</button></div>
      </div>`;
    card = el;
    $(".scan").addEventListener("click", () => refresh(true));
    $(".txt").addEventListener("click", sendText);
    $("input").addEventListener("keydown", (e) => { e.stopPropagation(); if (e.key === "Enter") sendText(); });
    $("input").addEventListener("keyup", (e) => e.stopPropagation());
    el.querySelectorAll(".sp button").forEach((b) => b.addEventListener("click", () => {
      speed = b.dataset.s;
      el.querySelectorAll(".sp button").forEach((x) => x.classList.toggle("on", x === b));
      if (state && state.show && state.show.text) post({ text: state.show.text, speed });
    }));
    $(".draw").addEventListener("click", () => post({
      pixels: Array.from({ length: 8 }, (_, y) => px.slice(y * 12, y * 12 + 12).map((v) => (v ? "#" : ".")).join("")) }));
    $(".clr").addEventListener("click", () => { px.fill(false); paint(); });
    $(".off").addEventListener("click", () => post({ off: true }));
    $(".flip").addEventListener("click", () => post({ flip: !(state && state.flip) }));
    $(".guard").addEventListener("click", () => post({ guard: !(state && state.guard) }, "settings"));
    $(".snd").addEventListener("click", () => post({ sounds: !(state && state.sounds) }, "settings"));
    el.querySelectorAll(".cm button").forEach((b) => b.addEventListener("click", () => post({ stop_cm: +b.dataset.cm }, "settings")));
    drawing($(".pad"));
    // asked only while the card is on the screen
    new IntersectionObserver((e) => { seen = e[e.length - 1].isIntersecting; if (seen) refresh(false); }).observe(el);
    return el;
  }

  function drawing(pad) {
    let pen = null, last = null;
    // the dot nearest to the finger, by position: the gaps between the dots count too
    const at = (e) => {
      const a = pad.firstElementChild.getBoundingClientRect(), b = pad.lastElementChild.getBoundingClientRect();
      const x = Math.floor(((e.clientX - a.left) / (b.right - a.left)) * 12);
      const y = Math.floor(((e.clientY - a.top) / (b.bottom - a.top)) * 8);
      return { x: Math.max(0, Math.min(11, x)), y: Math.max(0, Math.min(7, y)) };
    };
    // a quick stroke skips dots between two events: fill the line
    const line = (p, q) => {
      const n = Math.max(Math.abs(q.x - p.x), Math.abs(q.y - p.y), 1);
      for (let i = 0; i <= n; i++) px[Math.round(p.y + ((q.y - p.y) * i) / n) * 12 + Math.round(p.x + ((q.x - p.x) * i) / n)] = pen;
      paint();
    };
    pad.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      last = at(e);
      pen = !px[last.y * 12 + last.x];
      line(last, last);
    });
    pad.addEventListener("pointermove", (e) => {
      if (pen === null) return;
      const p = at(e);
      line(last, p);
      last = p;
    });
    for (const n of ["pointerup", "pointercancel"]) window.addEventListener(n, () => { pen = null; });
  }
  const paint = () => [...$(".pad").children].forEach((d, i) => d.classList.toggle("on", px[i]));

  function sendText() {
    const text = $("input").value.trim();
    if (text) post({ text, speed });
    else say("Type a text first", true);
  }

  function say(t, isBad) { note = t; bad = !!isBad; draw(); }

  function draw() {
    if (!card) return;
    const s = state;
    const st = $(".st");
    let text = note;
    if (!text && s) text = s.message || "Connected";
    if (!text && !s) text = "Looking…";
    if (!note && s && s.ok && !s.devices.length && !s.guard && s.bus !== "stuck" && !busy)
      text = "Nothing plugged in. Connect a module to the Qwiic connector: it shows up here by itself.";
    st.textContent = text ? text[0].toUpperCase() + text.slice(1) : "";
    st.classList.toggle("bad", note ? bad : !!(s && (!s.ok || s.bus === "stuck" || (s.guard && !s.distance && s.message))));
    $(".dev").replaceChildren(...((s && s.devices) || []).map((d) => {
      const li = document.createElement("li"), a = document.createElement("span"), b = document.createElement("span");
      a.textContent = d.name;
      b.textContent = d.address;
      li.append(a, b);
      return li;
    }));
    $(".mx").hidden = !(s && s.matrix);
    $(".ds").hidden = !(s && s.distance);
    $(".bz").hidden = !(s && s.buzzer);
    if (s && s.distance) {
      const mm = s.distance.mm, far = mm === null || mm === undefined;
      $(".mm b").textContent = far ? "Clear" : (mm / 10).toFixed(mm < 1000 ? 1 : 0);
      $(".mm span").textContent = far ? "" : s.wall ? "cm · stopped" : "cm";
      $(".bar i").style.width = (far ? 100 : Math.max(2, Math.min(100, mm / 12))) + "%";
      $(".ds").classList.toggle("wall", !far && mm < s.stop_cm * 10);
    }
    if (s) {
      $(".guard").setAttribute("aria-checked", String(!!s.guard));
      $(".snd").setAttribute("aria-checked", String(!!s.sounds));
      card.querySelectorAll(".cm button").forEach((b) => b.classList.toggle("on", +b.dataset.cm === s.stop_cm));
    }
    if (s && s.tunes && !$(".tunes").childElementCount) {
      for (const t of s.tunes) {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = t.name;
        b.addEventListener("click", () => post({ tune: t.id }, "buzzer"));
        $(".tunes").appendChild(b);
      }
    }
    if (s && s.icons && !$(".icons").childElementCount) {
      for (const ic of s.icons) {
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.i = ic.id;
        b.innerHTML = svg(ic.pixels) + "<span></span>";
        b.lastChild.textContent = ic.name;
        b.addEventListener("click", () => post({ icon: ic.id }));
        $(".icons").appendChild(b);
      }
    }
    const show = (s && s.show) || {};
    card.querySelectorAll(".icons button").forEach((b) => b.classList.toggle("on", show.icon === b.dataset.i));
    const f = $(".flip");
    f.classList.toggle("on", !!(s && s.flip));
    f.setAttribute("aria-pressed", String(!!(s && s.flip)));
    card.querySelectorAll("button").forEach((b) => { b.disabled = busy; });
  }

  async function refresh(scan) {
    if (busy) return;
    if (scan) { busy = true; say("Looking at every address…"); }
    try {
      const r = await fetch("/v1/qwiic" + (scan ? "?scan=1" : state && state.icons ? "?live=1" : ""), { cache: "no-store" });
      const j = r.ok ? await r.json() : null;
      if (busy && !scan) return;                      // a button was pressed meanwhile: its answer counts
      if (j) state = { ...(state || {}), ...j };
      note = "";
    } catch { note = "The robot did not answer."; bad = true; }
    if (scan) busy = false;
    draw();
  }

  async function post(body, what) {
    if (busy) return;
    busy = true;
    draw();
    try {
      const r = await fetch("/v1/qwiic/" + (what || "matrix"), { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) });
      const j = await r.json().catch(() => null);
      busy = false;
      if (j && j.ok) { delete j.ok; Object.assign(state || {}, j); say(""); }
      else say((j && j.error) || "The robot did not answer.", true);
    } catch { busy = false; say("The robot did not answer.", true); }
  }

  function place() {
    const inner = document.querySelector('.settings [class*="inner"]');
    if (!inner || (card && inner.contains(card))) return;
    inner.appendChild(card || build());
  }
  new MutationObserver(place).observe(document.body, { childList: true, subtree: true });
  let tick = 0;
  setInterval(() => {              // the distance once a second, the rest every four; an error stays readable
    if (++tick % 4 && !(state && state.distance && !note)) return;
    if (seen && card && card.isConnected && !busy && document.visibilityState === "visible") refresh(false);
  }, 1000);
  place();
})();

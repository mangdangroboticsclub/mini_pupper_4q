/* skills_ui.js -- "Backflip test" at the top of the web app's Skills tab (python/backflip_test.py serves it)
 *
 * A backflip, a pause (5 s), again, until Stop, counting the landings and the falls (the robot checks its IMU
 * after each flip). After a fall it waits for someone to stand it up, then goes on. Put back whenever the app
 * redraws its Skills screen.
 */
(() => {
  "use strict";
  if (window.__mpxSkills) return;
  window.__mpxSkills = true;

  const API = "/v1/test/backflip";
  const FONT = (window.mpxUI || {}).FONT || "inherit";
  const style = document.createElement("style");
  style.textContent = `
    .mpx-bft{background:#fff;border:1px solid #e9e7e1;border-radius:20px;padding:16px;margin:0 0 14px;font-family:${FONT}}
    .mpx-bft h3{margin:0;font-size:17px;font-weight:700;color:#111}
    .mpx-bft .d{margin:4px 0 12px;font-size:13px;line-height:18px;color:#77756f}
    .mpx-bft .row{display:flex;align-items:flex-end;gap:22px}
    .mpx-bft .k{display:flex;flex-direction:column;gap:4px}
    .mpx-bft .n.f{color:#b3261e}.mpx-bft .n.s{font-size:28px;line-height:30px}
    .mpx-bft .n{font-size:46px;line-height:46px;font-weight:800;color:#111;font-variant-numeric:tabular-nums}
    .mpx-bft .nl{font-size:13px;color:#77756f}
    .mpx-bft .st{margin:10px 0 12px;font-size:13px;line-height:18px;color:#111;min-height:18px}
    .mpx-bft .st.bad{color:#b3261e;font-weight:600}
    .mpx-bft .chips{display:flex;gap:8px;margin-bottom:12px}
    .mpx-bft .chips button{border:0;border-radius:12px;padding:8px 12px;background:#f1f0ec;font:600 13px ${FONT};color:#111}
    .mpx-bft .chips button.on{background:#111;color:#fff}
    .mpx-bft .go{width:100%;border:0;border-radius:16px;padding:14px;font:700 16px ${FONT};background:#FFE100;color:#111}
    .mpx-bft .go.stop{background:#111;color:#fff}
    .mpx-bft .go:disabled{opacity:.5}`;
  document.head.appendChild(style);

  let card = null, pause = 5, timer = null, last = null, busy = false;

  const PHASE = {
    starting: "Starting…", flipping: "Flipping…", checking: "Checking the landing…",
    pause: "Landed. Next flip in a few seconds", stopping: "Stopping…",
    fallen: "Fell. Stand it up and let go: it flips again a few seconds later",
    resume: "Standing again. Next flip in a few seconds",
  };

  function build() {
    const el = document.createElement("section");
    el.className = "mpx-bft";
    el.innerHTML = `
      <h3>Backflip test</h3>
      <p class="d">Backflips, waits, and flips again until you press Stop. The robot checks its balance after
        every flip. If it falls, stand it up and it carries on. Give it space all around.</p>
      <div class="row">
        <div class="k"><span class="n l">0</span><span class="nl">landed</span></div>
        <div class="k"><span class="n f">0</span><span class="nl">fell</span></div>
        <div class="k"><span class="n s">0</span><span class="nl">best in a row</span></div>
      </div>
      <p class="st"></p>
      <div class="chips" role="radiogroup" aria-label="Pause between flips">
        <button type="button" data-p="5" class="on">5 s pause</button>
        <button type="button" data-p="10">10 s</button>
        <button type="button" data-p="20">20 s</button>
      </div>
      <button type="button" class="go">Start backflip test</button>`;
    el.querySelectorAll(".chips button").forEach((b) => b.addEventListener("click", () => {
      pause = +b.dataset.p;
      el.querySelectorAll(".chips button").forEach((x) => x.classList.toggle("on", x === b));
    }));
    el.querySelector(".go").addEventListener("click", onGo);
    return el;
  }

  function show(s) {
    last = s;
    if (!card || !s) return;
    card.querySelector(".n.l").textContent = String(s.landed || 0);
    card.querySelector(".n.f").textContent = String(s.fell || 0);
    card.querySelector(".n.s").textContent = String(s.best_streak || 0);
    const st = card.querySelector(".st");
    let text = s.running ? (PHASE[s.phase] || "Running…") : (s.message || "");
    if (s.running && s.phase === "fallen" && s.message) text = s.message[0].toUpperCase() + s.message.slice(1) +
      ". Stand it up and let go: it flips again a few seconds later";
    if (s.running && s.attempts) text = `Flip ${s.attempts} · ` + text;
    if (s.volts) text += `${text ? " · " : ""}battery ${s.volts.toFixed(2)} V`;
    st.textContent = text;
    st.classList.toggle("bad", s.phase === "failed" || (s.running && s.phase === "fallen"));
    const go = card.querySelector(".go");
    go.textContent = s.running ? (s.phase === "stopping" ? "Stopping…" : "Stop") : "Start backflip test";
    go.classList.toggle("stop", !!s.running);
    go.disabled = busy || s.phase === "stopping";
    card.querySelectorAll(".chips button").forEach((b) => (b.disabled = !!s.running));
    poll(!!s.running);
  }

  async function refresh() {
    try {
      const r = await fetch(API, { cache: "no-store" });
      if (r.ok) show(await r.json());
    } catch { /* the robot is busy or away: keep what is shown */ }
  }

  function poll(on) {
    if (on && !timer) timer = setInterval(refresh, 1000);
    if (!on && timer) { clearInterval(timer); timer = null; }
  }

  async function onGo() {
    const running = last && last.running;
    busy = true;
    show(last || {});
    try {
      const r = await fetch(API, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(running ? { action: "stop" } : { action: "start", pause }),
      });
      const j = await r.json().catch(() => null);
      busy = false;
      if (j) show(j.error ? { ...(last || {}), running: false, phase: "failed", message: j.error } : j);
    } catch {
      busy = false;
      show({ ...(last || {}), message: "The robot did not answer." });
    }
  }

  function place() {
    const inner = document.querySelector('.skills [class*="inner"]');
    if (!inner) return;
    if (!card || !inner.contains(card)) {
      card = card || build();
      inner.insertBefore(card, inner.firstChild);
      refresh();
    }
  }

  new MutationObserver(place).observe(document.body, { childList: true, subtree: true });
  place();
})();

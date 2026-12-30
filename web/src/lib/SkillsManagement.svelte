<script>
  import {
    listSkills,
    listRobotSkills,
    toggleSkill,
    deploySkill,
    enqueueLua,
    grantWrites,
  } from "./marketplaceApi.js";
  import {
    deleteSkillFiles,
    installMotionSkill,
    marketplaceSkillType,
    normalizeDeployedSkills,
    prettySkillName,
    reconcileDeployedSkills,
    registryEntryForSkill,
    registryRunName,
    runSkill,
    skillActionId,
    skillIconUrl,
  } from "./skillActions.js";
  import RLSkillSheet from "./RLSkillSheet.svelte";
  import { skillCardTags } from "./marketplaceTags.js";
  import { abiCompatibility, hostAbiFromPayload } from "./skillCompatibility.js";
  import { RL_SKILLS, ROBOT_NAME } from "./rlSkills.js";
  import { installRlSkill, readRlInstalls, rlIsInstalled } from "./rlStore.js";
  import {
    forgetSkillVersion,
    readSkillVersions,
    rememberSkillVersion,
    updateForVersions,
    versionLabel,
  } from "./skillUpdates.js";

  /**
   * Web skills run in the Agent and are switched on or off. Move skills are
   * files installed into the robot's storage. The firmware registry is the
   * installed-source-of-truth, so manually installed and encrypted skills
   * survive reboots and appear even when the Store cannot be reached. RL skills
   * are walk policies built into the firmware (rlSkills.js, /v1/policy): the RL
   * tab lists the ones this robot has and opens RLSkillSheet to run one.
   *
   * @prop onNavigate — ("store", { skillId, title } | null) => void
   * @prop pinned — Quick action ids
   * @prop onTogglePin — (quickActionId) => void
   * @prop onRegistryChange — (registryEntries, hostAbi) => void
   * @prop onDeployedChange — (browser-known deployed paths by skill id) => void
   */
  let { onNavigate, online = true, pinned = [], onTogglePin, onRegistryChange, onDeployedChange } = $props();

  let tab = $state("web");              // "web" (Agent) | "move" (robot) | "rl" (policies in the firmware)
  let rlOpen = $state(null);            // the RL skill whose sheet is open
  let rlBuiltins = $state(null);        // GET /v1/policy "builtins"; [] = no RL walk, null = not read yet
  let rlInfo = $state(null);            // the rest of GET /v1/policy (which policy is loaded, its robot)
  let rlInstalls = $state(readRlInstalls());
  async function loadRl() {
    try {
      const r = await fetch("/v1/policy", { cache: "no-store" });
      const j = r.ok ? await r.json() : null;
      rlBuiltins = j && j.available !== false && Array.isArray(j.builtins) ? j.builtins : [];
      rlInfo = j;
      rlInstalls = readRlInstalls();
    } catch { rlBuiltins = null; }
  }
  $effect(() => { if (online) loadRl(); });
  // A skill uploaded with the SDK (mpx rl upload -> POST /v1/policy/upload) is the policy "custom"; the robot
  // says what it is (GET /v1/policy "skill": its title, a walk or a one-shot) once it has been loaded.
  const KIND_TEXT = { continuous: "Runs until you stop it", oneshot: "A motion, once", after_fall: "A get-up" };
  // Installed from the Store (rlStore.js keeps a note on this phone): said so, rather than "uploaded with the SDK"
  const fromStore = (slot, name) => {
    const note = rlInstalls[slot];
    return !!note && (!name || !note.policy_name || note.policy_name === name);
  };
  const customRl = (info) => {
    const sk = info?.builtin === "custom" && info?.skill ? info.skill : null;
    const store = fromStore("custom", info?.name);
    const how = store ? "from the Store" : "uploaded with the SDK";
    return {
      id: "rl_custom",
      policy: "custom",
      title: sk?.title || (store ? "Your RL skill from the Store" : "Your uploaded policy"),
      tagline: sk ? `${KIND_TEXT[sk.mode] || "RL skill"} · ${how}` : (store ? "Installed from the Store" : "Uploaded with the SDK (mpx rl upload)"),
      description: sk?.summary || (store
        ? "The RL skill you installed from the Store. It runs on the robot's own chip at 50 Hz. Start it lifted on a stand the first time."
        : "The policy you uploaded with the Mini Pupper 4 SDK. It runs on the robot's own chip at 50 Hz. " +
          "Start it lifted on a stand the first time."),
      robot: (info?.builtin === "custom" && info?.robot) || "your robot",
      modes: ["omni", "forward"],
      tags: ["custom"],
      author: store ? "Store" : "You",
      price: "Free",
    };
  };
  // An uploaded get-up (a skill that runs after a fall) becomes the robot's get-up, not "custom".
  const customGetupRl = (info) => ({
    id: "rl_custom_getup",
    kind: "getup",
    policy: "getup",
    title: fromStore("getup", info?.getup_name) ? "Your get-up from the Store" : "Your uploaded get-up",
    tagline: `Gets the robot up · ${fromStore("getup", info?.getup_name) ? "from the Store" : "uploaded with the SDK"}`,
    description:
      "The get-up you uploaded with the Mini Pupper 4 SDK. It replaces the built-in one: the Get up button, " +
      "\"never stays down\" and \"always gets back up\" use it.",
    robot: info?.this_robot || "your robot",
    modes: [],
    tags: ["custom", "getup"],
    author: "You",
    price: "Free",
  });
  const rlSkills = $derived([
    ...RL_SKILLS.filter((r) => rlBuiltins?.includes(r.policy)),
    ...(rlBuiltins?.includes("custom") ? [customRl(rlInfo)] : []),
    ...(rlInfo?.getup_custom ? [customGetupRl(rlInfo)] : []),
  ]);
  let owned = $state([]);               // /v1/marketplace/robot/skills
  let catalog = $state({});             // skill id -> Store listing
  let registry = $state([]);            // /v1/skills/registry skills
  let hostAbi = $state(null);           // /v1/skills/registry abi_version (robot firmware ABI)
  let installedVersions = $state(readSkillVersions());
  let running = $state(null);           // name of the skill running now
  let loading = $state(true);
  let slow = $state(false);   // still loading after 8 s: say why
  let storeError = $state(false);
  let robotError = $state(false);
  let refreshGeneration = 0;
  let busy = $state(null);
  let toast = $state(null);
  let toastTimer = null;
  let confirmAction = $state(null);      // { key, kind: "remove" | "update" }
  let failedIcons = $state(new Set());

  function iconFailed(url) {
    if (url && !failedIcons.has(url)) failedIcons = new Set(failedIcons).add(url);
  }

  function clearConfirm() {
    confirmAction = null;
  }

  $effect(() => {
    if (!confirmAction) return;
    const timer = setTimeout(clearConfirm, 6000);
    const onKey = (event) => { if (event.key === "Escape") clearConfirm(); };
    const onDown = (event) => {
      if (!event.target?.closest?.(".confirm-bar, .remove-btn, .version-btn")) clearConfirm();
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown);
    };
  });

  function openSkillStore(skillId, title) {
    onNavigate?.("store", skillId ? { skillId, title } : null);
  }

  function say(text, tone = "ok") {
    toast = { text, tone };
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toast = null), 2600);
  }

  // Motion skills installed from the store: file paths written on install,
  // so Remove can delete them again.
  const DEPLOYED_KEY = "mpx_deployed_skills";
  let deployed = $state({});
  try {
    const raw = localStorage.getItem(DEPLOYED_KEY);
    if (raw) deployed = normalizeDeployedSkills(JSON.parse(raw));
  } catch {}
  function saveDeployed() { try { localStorage.setItem(DEPLOYED_KEY, JSON.stringify(deployed)); } catch {} }
  $effect(() => { onDeployedChange?.(deployed); });

  function rememberVersion(skillId, version) {
    installedVersions = rememberSkillVersion(skillId, version);
  }

  function seedMissingVersions() {
    for (const skill of owned) {
      const type = marketplaceSkillType(skill);
      const reg = type === "wasm"
        ? registryEntryForSkill(registry, skill.skill_id, deployed[skill.skill_id])
        : null;
      if ((type !== "awa" && !reg) || installedVersions[skill.skill_id] || reg?.version) continue;
      rememberVersion(skill.skill_id, skill.installed_version || skill.version || skill.current_version);
    }
  }

  async function refresh({ quiet = false } = {}) {
    const generation = ++refreshGeneration;
    if (!quiet) loading = true;
    const slowTimer = setTimeout(() => { if (generation === refreshGeneration && loading) slow = true; }, 8000);
    const [ownedRes, catRes, regRes, statRes] = await Promise.allSettled([
      listRobotSkills(),
      listSkills(),
      fetch("/v1/skills/registry", { cache: "no-store" }).then(async (r) => {
        if (!r.ok) throw new Error(`Registry (${r.status})`);
        return r.json();
      }),
      fetch("/v1/skills/status", { cache: "no-store" }).then(async (r) => {
        if (!r.ok) throw new Error(`Skill status (${r.status})`);
        return r.json();
      }),
    ]);
    clearTimeout(slowTimer);
    if (generation !== refreshGeneration) return;
    slow = false;

    storeError = ownedRes.status !== "fulfilled";
    if (ownedRes.status === "fulfilled" && Array.isArray(ownedRes.value)) owned = ownedRes.value;
    if (catRes.status === "fulfilled" && Array.isArray(catRes.value)) {
      catalog = Object.fromEntries(catRes.value.map((s) => [s.id, s]));
    }
    robotError = regRes.status !== "fulfilled" || !Array.isArray(regRes.value?.skills);
    if (!robotError) {
      const reportedAbi = hostAbiFromPayload(regRes.value);
      if (reportedAbi !== null) hostAbi = reportedAbi;
      registry = regRes.value.skills;
      const reconciled = reconcileDeployedSkills(deployed, registry);
      if (JSON.stringify(reconciled) !== JSON.stringify(deployed)) {
        deployed = reconciled;
        saveDeployed();
      }
      onRegistryChange?.(registry, hostAbi);
    }
    if (ownedRes.status === "fulfilled") seedMissingVersions();
    if (statRes.status === "fulfilled") {
      running = statRes.value?.running ? statRes.value.name || "" : null;
      announceResult(statRes.value);
    }
    loading = false;
  }

  // A failed run is reported once per run, not on every reconnect or poll.
  let announcedResult = null;
  function announceResult(status) {
    if (!status || status.running) {
      announcedResult = null;
      return;
    }
    if (!status.result) return;
    const key = `${status.result}:${status.result_code}`;
    if (key === announcedResult) return;
    announcedResult = key;
    if (status.result === "failed") say("Skill stopped because it failed to load or execute", "err");
  }
  $effect(() => {
    if (online) refresh();
    return () => clearTimeout(toastTimer);
  });

  // Reflect completion and externally started skills without a manual reload.
  $effect(() => {
    if (!running) return;
    const timer = setInterval(async () => {
      try {
        const response = await fetch("/v1/skills/status", { cache: "no-store" });
        if (response.ok) {
          const status = await response.json();
          running = status.running ? status.name || "" : null;
          announceResult(status);
        }
      } catch { /* Keep the last known state until the robot answers. */ }
    }, 1000);
    return () => clearInterval(timer);
  });

  const isMotion = (s) => marketplaceSkillType(s) === "wasm";
  const tail = (id) => (id || "").split("~").pop();
  const pretty = prettySkillName;

  const items = $derived.by(() => {
    const list = owned.filter((s) => marketplaceSkillType(s)).map((s) => {
      const motion = isMotion(s);
      const reg = motion ? registryEntryForSkill(registry, s.skill_id, deployed[s.skill_id]) : null;
      const installedVersion = reg?.version || s.installed_version || s.version || installedVersions[s.skill_id];
      const latestVersion = catalog[s.skill_id]?.current_version || s.current_version;
      const abiCheck = motion ? abiCompatibility(reg?.abi, hostAbi) : { ok: true, reason: "" };
      return {
        key: s.skill_id,
        iconUrl: skillIconUrl(catalog[s.skill_id]) || skillIconUrl(s),
        name: s.title || pretty(tail(s.skill_id)),
        desc: reg?.valid === false ? (reg.error || "Skill failed validation") : (catalog[s.skill_id]?.description || ""),
        tags: skillCardTags(
          { tags: [...(catalog[s.skill_id]?.tags || []), ...(s.tags || [])] },
          motion ? "Move skill · Robot" : "Web skill · Agent",
        ),
        motion,
        installed: !!reg,
        enabled: !!s.enabled,
        runName: registryRunName(reg, registry),
        file: reg?.file || null,
        valid: reg?.valid !== false,
        error: reg?.error || "",
        abiOk: abiCheck.ok,
        abiReason: abiCheck.reason,
        version: installedVersion || null,
        update: motion && !reg ? null : updateForVersions(installedVersion, latestVersion),
        src: s,
      };
    });
    // Files on the robot that no owned Store package accounts for.
    const claimed = new Set(list.map((item) => item.file).filter(Boolean));
    for (const entry of registry) {
      const runName = registryRunName(entry, registry);
      if (!runName || claimed.has(entry.file)) continue;
      const abiCheck = abiCompatibility(entry.abi, hostAbi);
      list.push({
        key: "local:" + entry.file,
        iconUrl: skillIconUrl(entry.icon_url),
        name: pretty(runName),
        desc: entry.valid === false ? (entry.error || "Skill failed validation") : "Installed on the robot",
        tags: "Move skill · Robot",
        motion: true,
        installed: true,
        runName,
        file: entry.file,
        valid: entry.valid !== false,
        error: entry.error || "",
        abiOk: abiCheck.ok,
        abiReason: abiCheck.reason,
        version: entry.version || null,
        update: null,
        src: null,
      });
    }
    return list;
  });
  const webSkills = $derived(items.filter((item) => !item.motion));
  const moveSkills = $derived(items.filter((item) => item.motion));
  const shown = $derived(tab === "web" ? webSkills : moveSkills);
  const rlDisplaySkills = $derived(rlSkills.map((skill) => {
    const slot = skill.policy === "getup" ? "getup" : "custom";
    const note = rlInstalls[slot];
    const src = note?.id ? owned.find((s) => s.skill_id === note.id) : null;
    const store = catalog[note?.id] || src;
    const latestVersion = store?.current_version;
    const installed = src && rlIsInstalled(src, rlInfo, rlInstalls);
    const update = installed ? updateForVersions(note?.version, latestVersion) : null;
    return { ...skill, store, update, version: note?.version || update?.installedVersion || null, iconUrl: skillIconUrl(store) };
  }));
  const updateCounts = $derived({
    web: webSkills.filter((item) => item.update).length,
    move: moveSkills.filter((item) => item.update).length,
    rl: rlDisplaySkills.filter((item) => item.update).length,
  });

  // ── Actions ──
  async function setEnabled(item, on) {
    busy = item.key;
    try {
      await toggleSkill(item.key, on);
      await refresh({ quiet: true });
      say(`${item.name} ${on ? "is on" : "is off"}`);
    } catch (error) { say(error.message || "Couldn't change that skill", "err"); }
    busy = null;
  }

  async function updateWebSkill(item) {
    if (!item.update) return;
    clearConfirm();
    busy = item.key;
    rememberVersion(item.key, item.update.latestVersion);
    await refresh({ quiet: true });
    say(`${item.name} will use v${item.update.latestVersion} in new sessions`);
    busy = null;
  }

  async function updateRlSkill(item) {
    if (!item.update) return;
    clearConfirm();
    busy = item.id;
    try {
      await installRlSkill(item.store, { version: item.update.latestVersion });
      rlInstalls = readRlInstalls();
      await loadRl();
      say(`${item.title} updated to v${item.update.latestVersion}`);
    } catch (error) {
      say(error.message || "Update failed", "err");
    }
    busy = null;
  }

  async function install(item, updating = false) {
    busy = item.key;
    try {
      const result = await installMotionSkill(item.key, {
        deploySkill,
        enqueueLua,
        grantWrites,
        onPaths: (paths) => {
          // Keep auxiliary paths even if a later step fails, so Remove can
          // clean up a partial deployment instead of leaving orphan files.
          deployed = { ...deployed, [item.key]: paths };
          saveDeployed();
        },
      });
      rememberVersion(item.key, result.version || catalog[item.key]?.current_version || item.src?.current_version);
      await refresh({ quiet: true });
      say(updating ? `${item.name} updated on the robot` : `${item.name} is on the robot`);
    } catch (error) {
      say(error.message || "Install failed", "err");
    }
    busy = null;
  }

  function requestUpdate(key, item) {
    if (!item.update) return;
    if (item.motion && running && running === item.runName) {
      say("Stop the skill before updating it", "err");
      return;
    }
    confirmAction = { key, kind: "update", latest: item.update.latestVersion };
  }

  async function updateMotionSkill(item) {
    if (!item.update) return;
    if (running && running === item.runName) {
      say("Stop the skill before updating it", "err");
      return;
    }
    clearConfirm();
    await install(item, true);
  }

  async function remove(item) {
    if (running && running === item.runName) {
      say("Stop the skill before removing it", "err");
      return;
    }
    clearConfirm();
    busy = item.key;
    try {
      await deleteSkillFiles([...(deployed[item.key] || []), item.file]);
      const next = { ...deployed };
      delete next[item.key];
      deployed = next;
      saveDeployed();
      installedVersions = forgetSkillVersion(item.key);
      await refresh({ quiet: true });
      say(`${item.name} removed from the robot`);
    } catch (error) {
      // Keep the package mapping unless every file was deleted successfully.
      say(error.message || "Couldn't remove it", "err");
    }
    busy = null;
  }

  async function run(item) {
    busy = item.key;
    try {
      if (running && running === item.runName) {
        const response = await fetch("/v1/skills/stop", { method: "POST" });
        if (!response.ok) throw new Error(`Couldn't stop skill (${response.status})`);
        // Stop is cooperative; keep showing Stop until status confirms exit.
        say(`Stopping ${item.name}`);
      } else {
        await runSkill(item.runName);
        running = item.runName;
        say(`Running ${item.name}`);
      }
    } catch (error) {
      say(error.message || "Couldn't reach the robot", "err");
    }
    busy = null;
  }
</script>

{#snippet versionBadge(itemKey, label, source)}
  {@const cur = versionLabel(source.update?.installedVersion || source.version)}
  {#if source.update}
    <button type="button" class="version-btn" disabled={busy === itemKey} onclick={() => requestUpdate(itemKey, source)} aria-label="Update {label} to version {source.update.latestVersion}" title="{versionLabel(source.update.installedVersion)} → {versionLabel(source.update.latestVersion)}">
      {#if cur}<span>{cur}</span>{/if}
      <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>
    </button>
  {:else if cur}
    <span class="version-label">{cur}</span>
  {/if}
{/snippet}

{#snippet confirmBar(itemKey, label, onConfirm)}
  {#if confirmAction?.key === itemKey}
    <div class="confirm-bar" role="group" aria-label="{confirmAction?.kind === 'remove' ? 'Confirm remove' : 'Confirm update'} {label}">
      <span class="confirm-text" class:update-text={confirmAction?.kind === "update"}>
        {confirmAction?.kind === "remove" ? "Remove from robot?" : `Update to ${versionLabel(confirmAction?.latest)}?`}
      </span>
      <div class="confirm-actions">
        <button type="button" class="cancel-btn" onclick={clearConfirm}>Cancel</button>
        <button type="button" class="confirm-pill" class:update-pill={confirmAction?.kind === "update"} disabled={busy === itemKey} onclick={onConfirm} aria-label="{confirmAction?.kind === 'remove' ? 'Confirm remove' : 'Confirm update'} {label}">
          <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true"><path d="M2.8 7.2l2.7 2.7 5.7-5.8" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" /></svg>
          <span>{busy === itemKey ? (confirmAction?.kind === "remove" ? "Removing…" : "Updating…") : "Confirm"}</span>
        </button>
      </div>
    </div>
  {/if}
{/snippet}

<div class="skills">
  <header class="head">
    <h1>Skills</h1>
    <div class="seg" role="tablist" aria-label="Skill type">
      <button type="button" role="tab" aria-selected={tab === "web"} class:on={tab === "web"} onclick={() => (tab = "web")}>
        <span>Web skills{loading ? "" : ` · ${webSkills.length}`}</span>
        {#if updateCounts.web}<span class="update-dot" aria-hidden="true"></span><span class="sr">{updateCounts.web} {updateCounts.web === 1 ? "update" : "updates"} available</span>{/if}
      </button>
      <button type="button" role="tab" aria-selected={tab === "move"} class:on={tab === "move"} onclick={() => (tab = "move")}>
        <span>Move skills{loading ? "" : ` · ${moveSkills.length}`}</span>
        {#if updateCounts.move}<span class="update-dot" aria-hidden="true"></span><span class="sr">{updateCounts.move} {updateCounts.move === 1 ? "update" : "updates"} available</span>{/if}
      </button>
      <button type="button" role="tab" aria-selected={tab === "rl"} class:on={tab === "rl"} onclick={() => (tab = "rl")}>
        <span>RL skills{rlBuiltins === null ? "" : ` · ${rlDisplaySkills.length}`}</span>
        {#if updateCounts.rl}<span class="update-dot" aria-hidden="true"></span><span class="sr">{updateCounts.rl} {updateCounts.rl === 1 ? "update" : "updates"} available</span>{/if}
      </button>
    </div>
  </header>

  <div class="scroll">
    <div class="inner">
      {#if storeError && !loading}
        <p class="note">Couldn't reach the Store. Owned Web skills may be unavailable; installed Move skills still appear.</p>
      {/if}
      {#if robotError && !loading}
        <p class="note">Couldn't read the robot's skill index. Showing the last known list; install and run may be unavailable.</p>
      {/if}

      {#if tab === "rl"}
        {#if rlBuiltins === null}
          <p class="note">Reading the robot's RL policies…</p>
        {:else if rlSkills.length === 0}
          <div class="empty">
            <p class="empty-title">No RL skills on this robot</p>
            <p class="empty-desc">RL skills are built into the firmware, installed from the Store (Store → RL skills) or uploaded with the SDK (mpx rl upload).</p>
            <button type="button" class="ghost" onclick={() => onNavigate?.("store")}>Go to the Store</button>
          </div>
        {:else}
          <ul class="list">
            {#each rlDisplaySkills as r (r.id)}
              <li class="card" class:busy={busy === r.id}>
                <div class="icon-wrap">
                  <span class="ico rl" class:has-img={!!r.iconUrl && !failedIcons.has(r.iconUrl)} aria-hidden="true">
                    {#if r.iconUrl && !failedIcons.has(r.iconUrl)}
                      <img class="ico-img" src={r.iconUrl} alt="" loading="lazy" referrerpolicy="no-referrer" onerror={() => iconFailed(r.iconUrl)} />
                    {:else}
                      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="2"/><circle cx="18" cy="6" r="2"/><circle cx="12" cy="18" r="2"/><path d="M7.5 7.5l3.5 8.5M16.5 7.5L13 16M8 6h8"/></svg>
                    {/if}
                  </span>
                </div>
                <div class="info">
                  <button type="button" class="name title-btn" onclick={() => openSkillStore(r.store?.id || null, r.title)} aria-label="Open {r.title} in the Store" title="Open in Store">{r.title}</button>
                  <span class="tags">{r.tagline} · for {ROBOT_NAME[r.robot] || r.robot}</span>
                </div>
                <div class="acts">
                  {@render versionBadge(r.id, r.title, r)}
                  <button type="button" class="btn dark" disabled={busy === r.id} onclick={() => (rlOpen = r)} aria-label="Open {r.title}">Open</button>
                </div>
                {@render confirmBar(r.id, r.title, () => updateRlSkill(r))}
              </li>
            {/each}
          </ul>
        {/if}
      {:else if loading}
        {#if slow}<p class="note">The MangDang Store is slow to answer: after a quiet period it can take up to a minute. Your robot is fine, the controller and the other pages keep working.</p>{/if}
        {#each [0, 1, 2] as _}<div class="card sk" aria-hidden="true"><span class="sk-ico"></span><div class="sk-lines"><span class="sk-line"></span><span class="sk-line short"></span></div><span class="sk-btn"></span></div>{/each}
      {:else if shown.length === 0}
        <div class="empty">
          <p class="empty-title">{tab === "web" ? "No Web skills yet" : "No Move skills yet"}</p>
          <p class="empty-desc">
            {tab === "web"
              ? "Web skills you own appear here and run in the Agent when turned on."
              : "Move skills you own appear here. Install one to run it on the robot."}
          </p>
          <button type="button" class="ghost" onclick={() => onNavigate?.("store")}>Go to the Store</button>
        </div>
      {:else}
        <ul class="list">
          {#each shown as item (item.key)}
            {@const isRunning = running && running === item.runName}
            {@const canRun = item.installed && item.valid !== false && item.abiOk}
            {@const canPin = canRun && !!item.runName}
            {@const isConfirmingRemove = confirmAction?.key === item.key && confirmAction?.kind === "remove"}
            {@const hasIconImg = !!item.iconUrl && !failedIcons.has(item.iconUrl)}
            <li class="card" class:busy={busy === item.key}>
              <div class="left">
                <div class="icon-wrap">
                  <span class="ico" class:motion={item.motion} class:has-img={hasIconImg} aria-hidden="true">
                    {#if hasIconImg}
                      <img class="ico-img" src={item.iconUrl} alt="" loading="lazy" referrerpolicy="no-referrer" onerror={() => iconFailed(item.iconUrl)} />
                    {:else if item.motion}
                      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 18c3-8 5-12 8-12s5 4 8 12"/><circle cx="12" cy="6" r="2"/></svg>
                    {:else}
                      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.8 4.6L18.5 9l-4.7 1.4L12 15l-1.8-4.6L5.5 9l4.7-1.4z"/><path d="M18 15l.9 2.1L21 18l-2.1.9L18 21l-.9-2.1L15 18l2.1-.9z"/></svg>
                    {/if}
                  </span>
                </div>
                {#if canPin}
                  {@const quickId = skillActionId(item.runName)}
                  {@const isPinned = pinned.includes(quickId)}
                  <button
                    type="button"
                    class="pin-badge family-motion"
                    class:on={isPinned}
                    aria-pressed={isPinned}
                    aria-label="{isPinned ? 'Remove' : 'Add'} {item.name} {isPinned ? 'from' : 'to'} Quick actions"
                    title={isPinned ? "Remove from Quick actions" : "Pin to Quick actions"}
                    onclick={() => onTogglePin?.(quickId)}
                  >
                    <svg width="13" height="13" viewBox="1.2 -0.2 9.3 13.2" aria-hidden="true"><path d="M2.25 0.75 C2.25 0.34 2.59 0.00 3.00 0.00 L9.00 0.00 C9.41 0.00 9.75 0.34 9.75 0.75 C9.75 1.16 9.41 1.50 9.00 1.50 L8.31 1.50 L8.55 4.64 C9.42 5.14 10.09 5.96 10.38 6.98 L10.47 7.29 C10.54 7.52 10.49 7.76 10.35 7.95 C10.21 8.14 9.98 8.25 9.75 8.25 L2.25 8.25 C2.02 8.25 1.79 8.14 1.65 7.95 C1.51 7.76 1.46 7.52 1.53 7.29 L1.62 6.98 C1.91 5.96 2.58 5.14 3.45 4.64 L3.69 1.50 L3.00 1.50 C2.59 1.50 2.25 1.16 2.25 0.75 Z M5.25 9.38 L6.75 9.38 L6.75 12.00 C6.75 12.41 6.41 12.75 6.00 12.75 C5.59 12.75 5.25 12.41 5.25 12.00 Z" fill="currentColor" /></svg>
                  </button>
                {/if}
                {#if item.motion && item.installed && !isConfirmingRemove}
                  <button type="button" class="remove-btn" disabled={busy === item.key || isRunning} onclick={() => (confirmAction = { key: item.key, kind: "remove" })} aria-label="Remove {item.name} from the robot" title="Remove from robot">
                    <svg width="16" height="16" viewBox="-0.3 -0.6 14.6 15.2" aria-hidden="true"><path d="M4.61 0.16 C4.73 -0.20 5.07 -0.44 5.44 -0.44 L8.56 -0.44 C8.94 -0.44 9.27 -0.20 9.39 0.16 L9.62 0.88 L12.25 0.88 C12.73 0.88 13.12 1.27 13.12 1.75 C13.12 2.23 12.73 2.62 12.25 2.62 L1.75 2.62 C1.27 2.62 0.88 2.23 0.88 1.75 C0.88 1.27 1.27 0.88 1.75 0.88 L4.38 0.88 L4.61 0.16 Z M1.75 3.94 L12.25 3.94 L12.25 12.25 C12.25 13.22 11.47 14.00 10.50 14.00 L3.50 14.00 C2.53 14.00 1.75 13.22 1.75 12.25 L1.75 3.94 Z M4.16 5.69 C3.79 5.69 3.50 5.98 3.50 6.34 L3.50 11.59 C3.50 11.96 3.79 12.25 4.16 12.25 C4.52 12.25 4.81 11.96 4.81 11.59 L4.81 6.34 C4.81 5.98 4.52 5.69 4.16 5.69 Z M7.00 5.69 C6.64 5.69 6.34 5.98 6.34 6.34 L6.34 11.59 C6.34 11.96 6.64 12.25 7.00 12.25 C7.36 12.25 7.66 11.96 7.66 11.59 L7.66 6.34 C7.66 5.98 7.36 5.69 7.00 5.69 Z M9.84 5.69 C9.48 5.69 9.19 5.98 9.19 6.34 L9.19 11.59 C9.19 11.96 9.48 12.25 9.84 12.25 C10.21 12.25 10.50 11.96 10.50 11.59 L10.50 6.34 C10.50 5.98 10.21 5.69 9.84 5.69 Z" fill="#C93434" fill-rule="evenodd" /></svg>
                  </button>
                {/if}
              </div>
              <div class="info">
                <button type="button" class="name title-btn" onclick={() => openSkillStore(item.src?.skill_id || null, item.name)} aria-label="Open {item.name} in the Store" title="Open in Store">{item.name}</button>
                {#if item.valid === false && item.desc}
                  <span class="desc error">{item.desc}</span>
                {/if}
                {#if !item.abiOk}
                  <span class="desc error">{item.abiReason}</span>
                {/if}
                <span class="tags" title={item.tags}>{item.tags}</span>
              </div>
              <div class="acts">
                {@render versionBadge(item.key, item.name, item)}
                {#if !item.motion}
                  <button type="button" class="btn" class:dark={item.enabled} disabled={busy === item.key} onclick={() => setEnabled(item, !item.enabled)} aria-label="{item.enabled ? 'Turn off' : 'Turn on'} {item.name}">
                    {item.enabled ? "Turn off" : "Turn on"}
                  </button>
                {:else if item.installed}
                  {#if canRun}
                    <button type="button" class="round-btn" class:stop-btn={isRunning} class:run-btn={!isRunning} disabled={busy === item.key || (!!running && !isRunning)} onclick={() => run(item)} aria-label="{isRunning ? 'Stop' : 'Run'} {item.name}" title="{isRunning ? 'Stop' : 'Run'}">
                      <svg width="20" height="20" viewBox="0 0 16 16" aria-hidden="true">
                        {#if isRunning}<rect x="3" y="3" width="10" height="10" rx="2.2" fill="#C93434" />{:else}<path d="M3.85 1.15 C3.46 0.94 2.99 0.95 2.61 1.17 C2.23 1.40 2.00 1.81 2.00 2.25 L2.00 13.75 C2.00 14.19 2.23 14.60 2.61 14.82 C2.99 15.05 3.46 15.06 3.85 14.85 L14.35 9.10 C14.75 8.88 15.00 8.46 15.00 8.00 C15.00 7.54 14.75 7.12 14.35 6.90 L3.85 1.15 Z" fill="#14181F" />{/if}
                      </svg>
                    </button>
                  {/if}
                {:else}
                  <button type="button" class="btn" disabled={busy === item.key} onclick={() => install(item)} aria-label="Install {item.name}">
                    {busy === item.key ? "…" : "Install"}
                  </button>
                  {#if deployed[item.key]?.length}
                    <button type="button" class="link" disabled={busy === item.key} onclick={() => remove(item)} aria-label="Clean up partial {item.name} install">Clean up</button>
                  {/if}
                {/if}
              </div>
              {@render confirmBar(item.key, item.name, () => (confirmAction?.kind === "update" ? (item.motion ? updateMotionSkill(item) : updateWebSkill(item)) : remove(item)))}
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  </div>

  {#if toast}
    <div class="toast" class:err={toast.tone === "err"} role="status">{toast.text}</div>
  {/if}

  {#if rlOpen}
    <RLSkillSheet skill={rlOpen} onClose={() => { rlOpen = null; loadRl(); }} />
  {/if}
</div>

<style>
  .skills { position: absolute; inset: 0; display: flex; flex-direction: column; background: var(--page); color: var(--ink); }
  .head { flex-shrink: 0; width: 100%; max-width: var(--page-max); margin: 0 auto; padding: calc(26px + var(--safe-top)) 20px 8px; display: flex; flex-direction: column; gap: 16px; }
  h1 { font-size: 34px; font-weight: 800; letter-spacing: -0.02em; }
  .seg { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); background: var(--hair); border-radius: 16px; padding: 4px; gap: 4px; }
  .seg button { height: 44px; padding: 0 4px; border: none; border-radius: 12px; background: transparent; color: #4F4C46; font-size: 14px; font-weight: 700; cursor: pointer; white-space: nowrap; display: flex; align-items: center; justify-content: center; gap: 5px; }
  .seg button > span:first-child { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .seg button.on { background: #fff; color: var(--ink); box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12); }
  .seg button:focus-visible { outline: 3px solid var(--ink); outline-offset: 1px; }
  .update-dot { width: 7px; height: 7px; border-radius: 50%; background: #1F5FBF; flex-shrink: 0; }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }

  .scroll { flex: 1; min-height: 0; overflow-y: auto; }
  .inner { max-width: var(--page-max); margin: 0 auto; padding: 8px 20px 20px; display: flex; flex-direction: column; gap: 10px; }
  .note { font-size: 13px; color: #4F4C46; background: var(--ground); border-radius: 14px; padding: 10px 12px; }

  .list { list-style: none; display: flex; flex-direction: column; gap: 10px; }
  .card { min-height: 154px; background: #fff; border: 1px solid var(--line); border-radius: 20px; padding: 16px; display: grid; grid-template-columns: auto minmax(0, 1fr) auto; column-gap: 12px; align-items: center; transition: opacity var(--dur-fast); }
  .card.busy { opacity: 0.6; }
  .left { position: relative; display: flex; flex-direction: column; align-items: flex-start; justify-content: center; gap: 8px; padding-top: 28px; flex-shrink: 0; }
  .icon-wrap { position: relative; width: 56px; height: 56px; flex-shrink: 0; }
  .ico { width: 56px; height: 56px; border-radius: 14px; display: grid; place-items: center; background: var(--mpx-yellow); color: var(--ink); overflow: hidden; }
  .ico.motion { background: #E7EEFB; color: #14181F; }
  .ico.rl { background: var(--ink); color: var(--mpx-yellow); }
  .ico.has-img { background: var(--ground); }
  .ico-img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .pin-badge { position: absolute; left: -11px; top: 0; width: 28px; height: 28px; border-radius: 50%; border: 1px solid var(--line); background: #fff; color: #6F6F6A; display: grid; place-items: center; cursor: pointer; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06); padding: 0; z-index: 1; --pin-bg: #E7EEFB; --pin-ink: #1F5FBF; --pin-border: #9CC4FA; }
  .pin-badge.family-motion { --pin-bg: #CFE3FF; --pin-ink: #1F5FBF; --pin-border: #8EB8FA; }
  .pin-badge.family-web { --pin-bg: var(--mpx-yellow); --pin-ink: var(--ink); --pin-border: var(--mpx-yellow-deep); }
  .pin-badge svg { transform: rotate(-40deg); transition: transform var(--dur-fast); }
  .pin-badge::after { content: ""; position: absolute; inset: -6px; border-radius: 50%; }
  .pin-badge.on { background: var(--pin-bg); border-color: var(--pin-border); color: var(--pin-ink); }
  .pin-badge.on svg { transform: rotate(0deg); }
  .info { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
  .name { font-size: 17px; font-weight: 700; line-height: 22px; color: #141414; overflow-wrap: break-word; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .title-btn { border: none; background: transparent; padding: 0; text-align: left; cursor: pointer; }
  .title-btn:hover { text-decoration: underline; text-underline-offset: 3px; }
  .desc { font-size: 12px; line-height: 16px; color: var(--sub); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .desc.error { color: #9B2C20; }
  .tags { font-size: 11px; font-weight: 400; line-height: 14px; color: #ADACA5; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .acts { display: flex; flex-direction: column; align-items: flex-end; justify-content: center; gap: 6px; flex-shrink: 0; }
  .version-label { font-size: 11px; font-weight: 500; line-height: 14px; color: #ADACA5; padding: 3px 2px; margin-bottom: -2px; }
  .version-btn { height: 26px; padding: 0 8px; border-radius: 13px; border: none; background: #E7EEFB; color: #1F4F99; font-size: 11px; font-weight: 700; line-height: 1; display: inline-flex; align-items: center; justify-content: center; gap: 4px; cursor: pointer; white-space: nowrap; }
  .remove-btn { width: 32px; height: 30px; margin-left: -4px; border: none; background: transparent; border-radius: 16px; display: grid; place-items: center; cursor: pointer; }
  .remove-btn:hover:not(:disabled) { background: #FDF1F1; }
  .confirm-bar { grid-column: 1 / -1; margin-top: 12px; padding-top: 12px; border-top: 1px solid #F2F1EE; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .confirm-text { font-size: 12px; font-weight: 600; color: #9B2C20; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .confirm-text.update-text { color: #1F4F99; }
  .confirm-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .cancel-btn { min-height: 32px; padding: 0 6px; border: none; border-radius: 8px; background: transparent; color: var(--sub); font-size: 12px; font-weight: 600; cursor: pointer; }
  .confirm-pill { height: 32px; padding: 0 11px; border-radius: 16px; border: none; background: #C93434; color: #fff; font-size: 12px; font-weight: 600; display: inline-flex; align-items: center; gap: 4px; cursor: pointer; white-space: nowrap; }
  .round-btn { width: 50px; height: 50px; border-radius: 25px; border: none; display: grid; place-items: center; cursor: pointer; flex-shrink: 0; transition: transform var(--dur-fast); }
  .round-btn:active:not(:disabled) { transform: scale(0.95); }
  .round-btn.run-btn { background: #E7EEFB; }
  .round-btn.stop-btn { background: #fff; border: 2px solid #C93434; }
  .btn { height: 38px; min-width: 78px; padding: 0 13px; border-radius: 19px; border: none; background: var(--ground); color: var(--ink); font-size: 13px; font-weight: 700; cursor: pointer; white-space: nowrap; }
  .btn.dark { background: var(--ink); color: var(--mpx-yellow); }
  .confirm-pill.update-pill { background: #1F4F99; }
  .btn:disabled, .round-btn:disabled, .remove-btn:disabled, .version-btn:disabled, .confirm-pill:disabled, .link:disabled, .cancel-btn:disabled { opacity: 0.6; cursor: default; }
  .link { min-height: 28px; border: none; background: transparent; color: #9B2C20; font-size: 12px; font-weight: 700; cursor: pointer; padding: 0 4px; }
  button:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }

  .empty { background: var(--ground); border-radius: 20px; padding: 28px 20px; display: flex; flex-direction: column; align-items: center; gap: 8px; text-align: center; }
  .empty-title { font-size: 17px; font-weight: 800; }
  .empty-desc { font-size: 14px; line-height: 1.45; color: var(--sub); max-width: 300px; }
  .ghost { margin-top: 6px; height: 44px; padding: 0 18px; border-radius: 22px; border: none; background: var(--ink); color: #fff; font-size: 15px; font-weight: 700; cursor: pointer; }

  .sk-ico { width: 56px; height: 56px; border-radius: 14px; background: var(--hair); }
  .sk-lines { display: flex; flex-direction: column; gap: 8px; }
  .sk-line { height: 14px; width: 70%; border-radius: 7px; background: var(--hair); }
  .sk-line.short { width: 45%; }
  .sk-btn { width: 50px; height: 50px; border-radius: 25px; background: var(--hair); }

  .toast {
    position: absolute; left: 50%; bottom: 16px; transform: translateX(-50%);
    background: var(--ink); color: #fff; padding: 10px 16px; border-radius: 14px;
    font-size: 14px; font-weight: 600; box-shadow: var(--shadow-float); max-width: calc(100% - 40px);
  }
  .toast.err { background: #9B2C20; }
</style>

(() => {
  const SESSION_KEY = "cap_command_session";
  const OPERATOR_KEY = "cap_command_operator";
  const LEGACY_TOKEN_KEY = "cap_command_edge_token";

  const pageLock = (() => {
    try {
      return new URLSearchParams(location.search).get("page") || "";
    } catch (e) {
      return "";
    }
  })();

  const urlGrant = (() => {
    try {
      return (new URLSearchParams(location.search).get("grant") || "").trim();
    } catch (e) {
      return "";
    }
  })();

  const els = {
    gate: document.getElementById("gate"),
    app: document.getElementById("app"),
    usernameInput: document.getElementById("usernameInput"),
    passwordInput: document.getElementById("passwordInput"),
    assistInput: document.getElementById("assistInput"),
    unlockBtn: document.getElementById("unlockBtn"),
    gateError: document.getElementById("gateError"),
    siteName: document.getElementById("siteName"),
    connPill: document.getElementById("connPill"),
    agentVer: document.getElementById("agentVer"),
    userLabel: document.getElementById("userLabel"),
    userAvatar: document.getElementById("userAvatar"),
    userChip: document.getElementById("userChip"),
    editBtn: document.getElementById("editBtn"),
    fullscreenBtn: document.getElementById("fullscreenBtn"),
    lockSessionBtn: document.getElementById("lockSessionBtn"),
    pageTabs: document.getElementById("pageTabs"),
    editBar: document.getElementById("editBar"),
    gridEditControls: document.getElementById("gridEditControls"),
    mapEditControls: document.getElementById("mapEditControls"),
    tray: document.getElementById("tray"),
    trayTitle: document.getElementById("trayTitle"),
    trayCount: document.getElementById("trayCount"),
    trayShowAll: document.getElementById("trayShowAll"),
    trayHint: document.getElementById("trayHint"),
    trayList: document.getElementById("trayList"),
    board: document.getElementById("board"),
    grid: document.getElementById("grid"),
    mapBoard: document.getElementById("mapBoard"),
    mapStage: document.getElementById("mapStage"),
    mapBg: document.getElementById("mapBg"),
    mapEmpty: document.getElementById("mapEmpty"),
    mapMarkers: document.getElementById("mapMarkers"),
    gridPreset: document.getElementById("gridPreset"),
    customSize: document.getElementById("customSize"),
    rowsInput: document.getElementById("rowsInput"),
    colsInput: document.getElementById("colsInput"),
    applyGridBtn: document.getElementById("applyGridBtn"),
    bgFileInput: document.getElementById("bgFileInput"),
    clearBgBtn: document.getElementById("clearBgBtn"),
    renamePageBtn: document.getElementById("renamePageBtn"),
    deletePageBtn: document.getElementById("deletePageBtn"),
    pageMenu: document.getElementById("pageMenu"),
    newPageModal: document.getElementById("newPageModal"),
    newPageName: document.getElementById("newPageName"),
    newPageGrid: document.getElementById("newPageGrid"),
    newPageMap: document.getElementById("newPageMap"),
    newPageCancel: document.getElementById("newPageCancel"),
    newPageCreate: document.getElementById("newPageCreate"),
    saveLayoutBtn: document.getElementById("saveLayoutBtn"),
    popover: document.getElementById("popover"),
    popTitle: document.getElementById("popTitle"),
    popSub: document.getElementById("popSub"),
    popClose: document.getElementById("popClose"),
    popRecent: document.getElementById("popRecent"),
    popOpenBtn: document.getElementById("popOpenBtn"),
    popHeldBtn: document.getElementById("popHeldBtn"),
    popSyncPinsBtn: document.getElementById("popSyncPinsBtn"),
    popAuditPinsBtn: document.getElementById("popAuditPinsBtn"),
    popRepairPinsBtn: document.getElementById("popRepairPinsBtn"),
    popPinsHint: document.getElementById("popPinsHint"),
    popDenyAll: document.getElementById("popDenyAll"),
    popCamera: document.getElementById("popCamera"),
    popFraudCompare: document.getElementById("popFraudCompare"),
    popFraudAccount: document.getElementById("popFraudAccount"),
    popFraudGrant: document.getElementById("popFraudGrant"),
    popFraudAccountEmpty: document.getElementById("popFraudAccountEmpty"),
    popFraudGrantEmpty: document.getElementById("popFraudGrantEmpty"),
    popFraudMeta: document.getElementById("popFraudMeta"),
    popFraudDownload: document.getElementById("popFraudDownload"),
    liveModal: document.getElementById("liveModal"),
    liveTitle: document.getElementById("liveTitle"),
    liveSub: document.getElementById("liveSub"),
    liveClose: document.getElementById("liveClose"),
    liveGoLive: document.getElementById("liveGoLive"),
    liveImg: document.getElementById("liveImg"),
    liveOverlayTitle: document.getElementById("liveOverlayTitle"),
    liveOverlayTime: document.getElementById("liveOverlayTime"),
    eventStillModal: document.getElementById("eventStillModal"),
    eventStillTitle: document.getElementById("eventStillTitle"),
    eventStillSub: document.getElementById("eventStillSub"),
    eventStillClose: document.getElementById("eventStillClose"),
    eventStillImg: document.getElementById("eventStillImg"),
    busyModal: document.getElementById("busyModal"),
    busySpinner: document.getElementById("busySpinner"),
    busyTitle: document.getElementById("busyTitle"),
    busyDetail: document.getElementById("busyDetail"),
    busyResult: document.getElementById("busyResult"),
    busyOkBtn: document.getElementById("busyOkBtn"),
    busyCancelBtn: document.getElementById("busyCancelBtn"),
  };

  let busyDismissCleanup = null;

  try { sessionStorage.removeItem(LEGACY_TOKEN_KEY); } catch (e) {}

  if (pageLock) {
    document.body.classList.add("is-popout");
  }

  let mapScaleObserver = null;
  let mapScaleRaf = 0;

  const state = {
    token: sessionStorage.getItem(SESSION_KEY) || "",
    rights: { command_view: false, command_interact: false, command_edit: false },
    user: null,
    operatorPhoto: { apiUrl: null, objectUrl: null, ok: false },
    edit: false,
    doors: new Map(),
    layouts: {
      version: 1,
      active_page_id: "p_default",
      pages: [{
        id: "p_default",
        name: "Main",
        type: "grid",
        rows: 2,
        cols: 2,
        slots: {},
        user_arranged: false,
      }],
    },
    pageLock: pageLock,
    timezone: null,
    siteName: null,
    dragDoorId: null,
    saveTimer: null,
    tickTimer: null,
    coverPollTimer: null,
    trayShowAll: false,
    layoutSeq: 0,
    saveInFlight: 0,
    saveChain: Promise.resolve(),
    popDoorId: null,
    liveDoorId: null,
    mapDrag: null,
    newPageType: "grid",
  };

  function token() {
    return state.token;
  }

  function canEdit() {
    return !!state.rights.command_edit;
  }

  function canInteract() {
    return !!state.rights.command_interact;
  }

  function activePage() {
    const pages = state.layouts.pages || [];
    const id = state.pageLock || state.layouts.active_page_id;
    return pages.find((p) => p.id === id) || pages[0];
  }

  function applyRightsChrome() {
    if (els.editBtn) els.editBtn.classList.toggle("hidden", !canEdit());
    const name = (state.user && (state.user.name || state.user.username)) || "";
    if (els.userLabel) els.userLabel.textContent = name;
    if (els.userChip) {
      els.userChip.title = name
        ? `Signed in as ${name}`
        : "Signed-in operator";
    }
    if (els.userAvatar) {
      setAvatar(els.userAvatar, name || "?", operatorPhotoSrc());
    }
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (token()) headers.Authorization = `Bearer ${token()}`;
    if (opts.body && !headers["Content-Type"] && !(opts.body instanceof ArrayBuffer) && !(opts.body instanceof Blob)) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, { ...opts, headers });
    if (res.status === 401) {
      clearSession();
      showGate("Session expired — sign in again.");
      throw new Error("Unauthorized");
    }
    const ct = res.headers.get("Content-Type") || "";
    if (ct.includes("application/json") || path.includes("/api/")) {
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      return data;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res;
  }

  function clearSession() {
    state.token = "";
    state.user = null;
    state.rights = { command_view: false, command_interact: false, command_edit: false };
    if (state.operatorPhoto && state.operatorPhoto.objectUrl) {
      try {
        URL.revokeObjectURL(state.operatorPhoto.objectUrl);
      } catch (_) {}
    }
    state.operatorPhoto = { apiUrl: null, objectUrl: null, ok: false };
    sessionStorage.removeItem(SESSION_KEY);
    sessionStorage.removeItem(OPERATOR_KEY);
  }

  function showGate(msg) {
    els.app.classList.add("hidden");
    els.gate.classList.remove("hidden");
    if (msg) {
      els.gateError.hidden = false;
      els.gateError.textContent = msg;
    } else {
      els.gateError.hidden = true;
    }
  }

  function showApp() {
    els.gate.classList.add("hidden");
    els.app.classList.remove("hidden");
    applyRightsChrome();
  }

  function setConn(kind, label) {
    els.connPill.className = `pill ${kind}`;
    els.connPill.textContent = label;
  }

  function setBusyVisible(el, show) {
    if (!el) return;
    el.hidden = !show;
    el.classList.toggle("hidden", !show);
  }

  function closeBusyModal() {
    if (busyDismissCleanup) {
      busyDismissCleanup();
      busyDismissCleanup = null;
    }
    setBusyVisible(els.busyModal, false);
    setBusyVisible(els.busyOkBtn, false);
    setBusyVisible(els.busyCancelBtn, false);
    setBusyVisible(els.busySpinner, false);
    setBusyVisible(els.busyResult, false);
    setBusyVisible(els.busyDetail, false);
  }

  function bindBusyDismiss(onDismiss) {
    if (busyDismissCleanup) busyDismissCleanup();
    const handler = () => {
      closeBusyModal();
      if (onDismiss) onDismiss();
    };
    const onBackdrop = (ev) => {
      if (ev.target === els.busyModal) handler();
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") handler();
    };
    els.busyOkBtn.addEventListener("click", handler);
    if (els.busyCancelBtn) els.busyCancelBtn.addEventListener("click", handler);
    els.busyModal.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKey);
    busyDismissCleanup = () => {
      els.busyOkBtn.removeEventListener("click", handler);
      if (els.busyCancelBtn) els.busyCancelBtn.removeEventListener("click", handler);
      els.busyModal.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKey);
    };
    return handler;
  }

  function openBusyModal(title, detail) {
    closeBusyModal();
    els.busyTitle.textContent = title;
    els.busyDetail.textContent = detail || "";
    setBusyVisible(els.busyDetail, !!detail);
    setBusyVisible(els.busyResult, false);
    els.busyResult.textContent = "";
    setBusyVisible(els.busySpinner, true);
    setBusyVisible(els.busyOkBtn, false);
    setBusyVisible(els.busyCancelBtn, true);
    if (els.busyCancelBtn) els.busyCancelBtn.textContent = "Cancel (Esc)";
    setBusyVisible(els.busyModal, true);
    bindBusyDismiss(null);
  }

  function showBusyResult(title, resultText, kind) {
    if (busyDismissCleanup) busyDismissCleanup();
    els.busyTitle.textContent = title;
    setBusyVisible(els.busySpinner, false);
    setBusyVisible(els.busyDetail, false);
    setBusyVisible(els.busyCancelBtn, false);
    setBusyVisible(els.busyResult, true);
    els.busyResult.textContent = resultText;
    els.busyResult.className = `busy-result ${kind === "bad" ? "bad" : kind === "warn" ? "warn" : "ok"}`;
    setBusyVisible(els.busyOkBtn, true);
    els.busyOkBtn.textContent = "Close";
    els.busyOkBtn.focus();
    return new Promise((resolve) => {
      bindBusyDismiss(resolve);
    });
  }

  function formatUsercodeAuditParts(data) {
    const a = data.audit || data.usercode_audit || {};
    const lines = [];
    if (a.error) {
      lines.push(String(a.error).slice(0, 200));
      if (a.note) lines.push(String(a.note).slice(0, 160));
      return { lines, kind: "bad", audit: a };
    }
    if (a.ok) {
      lines.push(`All slots match (${Number(a.matched || 0)}/${Number(a.desired || 0)}).`);
    } else {
      lines.push(`Slots match ${Math.round(Number(a.match_pct) || 0)}%.`);
      if (a.matched != null) lines.push(`Matched: ${a.matched}/${a.desired || 0}`);
      if (a.mismatched) lines.push(`Mismatch on lock: ${a.mismatched}`);
      if (a.pending_settle) {
        lines.push(
          `Settling on lock (RF/Yale lag): ${a.pending_settle} — Check again in ~60s; auto-retries when Alive`
        );
      }
      if (a.missing_on_lock) lines.push(`Missing on lock (readback): ${a.missing_on_lock}`);
      if (a.extra_on_lock) lines.push(`Extra codes on lock: ${a.extra_on_lock}`);
      if (a.unverifiable) lines.push(`Could not verify: ${a.unverifiable}`);
      if (a.unassigned) {
        lines.push(`No site slot assigned: ${a.unassigned} (cloud migration + phone-home)`);
      }
      if (a.blocked_by_slot_1) {
        lines.push(
          `Blocked by slot 1 duplicate: ${a.blocked_by_slot_1} (delete on keypad with programming code — Z-Wave clear often fails on Schlage)`
        );
      }
      const problems = (a.users || []).filter(
        (u) => u.status && u.status !== "match"
      );
      if (problems.length) {
        lines.push("");
        lines.push("Users not matching:");
        problems.forEach((u) => {
          const slot = u.site_slot != null ? `slot ${u.site_slot}` : "no site slot";
          const hint = u.hint ? ` — ${u.hint}` : "";
          lines.push(`• ${u.name || `User ${u.user_id}`} (id ${u.user_id}, ${slot}): ${u.status}${hint}`);
        });
      }
    }
    if (data.repair && data.repair.skipped !== "already_ok") {
      const r = data.repair || {};
      const bits = [];
      if (r.set) bits.push(`set ${r.set}`);
      if (r.verified) bits.push(`verified ${r.verified}`);
      if (r.pending_settle) bits.push(`pending settle ${r.pending_settle}`);
      if (r.verify_failed) bits.push(`verify failed ${r.verify_failed}`);
      if (r.cleared) bits.push(`cleared ${r.cleared}`);
      if (r.queued) bits.push(`queued ${r.queued} (lock Dead — retry on Alive)`);
      if (r.rewrite_mode === "set_overwrite" || r.rewrite_mode === "set_overwrite_stale") {
        bits.push(r.rewrite_mode === "set_overwrite_stale" ? "stale-only overwrite" : "overwrite mode (no bulk clear)");
      }
      if (r.rewrite_cleared) bits.push(`cleared ${r.rewrite_cleared} slots first`);
      if (r.slot1_cleared) bits.push(`cleared slot 1 duplicate`);
      if (r.slot1_clear_error) bits.push(`slot 1 clear failed: ${String(r.slot1_clear_error).slice(0, 80)}`);
      if (r.ha_lock_entity_id) bits.push(`entity ${r.ha_lock_entity_id}`);
      if (r.error === "ha_lock_unavailable") bits.push(`lock unavailable: ${String(r.ha_lock_state || r.last_error || "").slice(0, 80)}`);
      if (r.errors) bits.push(`errors ${r.errors}`);
      if (r.no_site_slot) bits.push(`${r.no_site_slot} skipped (no site slot)`);
      if (r.last_error) bits.push(String(r.last_error).slice(0, 120));
      if (bits.length) lines.push(`Rewrite: ${bits.join(", ")}.`);
    }
    // Soft warn when only pending settle remains (RF lag), else bad if hard errors.
    let kind = a.error ? "bad" : a.ok ? "ok" : "warn";
    if (
      !a.ok
      && !a.error
      && Number(a.pending_settle || 0) > 0
      && !Number(a.mismatched || 0)
      && !Number(a.missing_on_lock || 0)
      && !Number(a.blocked_by_slot_1 || 0)
    ) {
      kind = "warn";
    }
    return { lines, kind, audit: a };
  }

  function initials(name) {
    let s = String(name || "").trim();
    // "Command · Ada Lovelace" → use the person part for initials
    if (s.includes("·")) s = s.split("·").slice(1).join("·").trim();
    const parts = s.split(/\s+/).filter(Boolean);
    if (!parts.length) return "?";
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function loadStoredOperator() {
    try {
      const raw = sessionStorage.getItem(OPERATOR_KEY);
      if (!raw) return null;
      const o = JSON.parse(raw);
      if (!o || (o.user_id == null && !o.photo_url)) return null;
      return o;
    } catch (_) {
      return null;
    }
  }

  function persistOperator(user) {
    if (!user) return;
    const payload = {
      user_id: user.user_id != null ? user.user_id : null,
      photo_url: user.photo_url || null,
      name: user.name || user.username || null,
    };
    if (payload.user_id == null && !payload.photo_url) return;
    try {
      sessionStorage.setItem(OPERATOR_KEY, JSON.stringify(payload));
    } catch (_) {}
  }

  function adoptOperator(userId, displayName) {
    if (userId == null || userId === "") return false;
    if (!state.user) state.user = {};
    const uid = userId;
    const changed = state.user.user_id != uid;
    state.user.user_id = uid;
    state.user.photo_url = `/api/command/user_photos/${uid}`;
    if (displayName && !state.user.name) state.user.name = displayName;
    persistOperator(state.user);
    if (changed) applyRightsChrome();
    return changed;
  }

  function maybeAdoptOperatorFromSummary(summary) {
    if (!summary || summary.last_user_id == null || summary.last_user_id === "") {
      return;
    }
    const actor = String(
      summary.last_actor_short || summary.last_actor || ""
    )
      .replace(/^command\s*[·•.\-]?\s*/i, "")
      .trim();
    const my = String(
      (state.user && (state.user.name || state.user.username)) || ""
    ).trim();
    if (!actor || !my) return;
    const norm = (s) =>
      String(s)
        .toLowerCase()
        .replace(/,/g, " ")
        .split(/\s+/)
        .filter(Boolean)
        .sort()
        .join(" ");
    const a = norm(actor);
    const m = norm(my);
    if (a === m || a.includes(m) || m.includes(a)) {
      if (adoptOperator(summary.last_user_id, actor)) {
        refreshOperatorPhotoCache();
      }
    }
  }

  function loggedInPhotoUrl() {
    const u = state.user;
    if (u) {
      if (u.photo_url) return u.photo_url;
      if (u.user_id != null && u.user_id !== "") {
        return `/api/command/user_photos/${u.user_id}`;
      }
    }
    const stored = loadStoredOperator();
    if (stored) {
      if (stored.photo_url) return stored.photo_url;
      if (stored.user_id != null && stored.user_id !== "") {
        return `/api/command/user_photos/${stored.user_id}`;
      }
    }
    return null;
  }

  function operatorPhotoSrc() {
    if (state.operatorPhoto && state.operatorPhoto.ok && state.operatorPhoto.objectUrl) {
      return state.operatorPhoto.objectUrl;
    }
    return loggedInPhotoUrl();
  }

  async function refreshOperatorPhotoCache() {
    const apiUrl = loggedInPhotoUrl();
    if (!apiUrl || !state.token) {
      if (state.operatorPhoto.objectUrl) {
        try {
          URL.revokeObjectURL(state.operatorPhoto.objectUrl);
        } catch (_) {}
      }
      state.operatorPhoto = { apiUrl: null, objectUrl: null, ok: false };
      return false;
    }
    if (
      state.operatorPhoto.apiUrl === apiUrl &&
      state.operatorPhoto.ok &&
      state.operatorPhoto.objectUrl
    ) {
      return true;
    }
    try {
      const res = await fetch(apiUrl, {
        headers: { Authorization: `Bearer ${state.token}`, Accept: "image/*" },
      });
      if (!res.ok) {
        state.operatorPhoto = { apiUrl, objectUrl: null, ok: false };
        return false;
      }
      const blob = await res.blob();
      if (state.operatorPhoto.objectUrl) {
        try {
          URL.revokeObjectURL(state.operatorPhoto.objectUrl);
        } catch (_) {}
      }
      state.operatorPhoto = {
        apiUrl,
        objectUrl: URL.createObjectURL(blob),
        ok: true,
      };
      applyRightsChrome();
      return true;
    } catch (_) {
      state.operatorPhoto = { apiUrl, objectUrl: null, ok: false };
      applyRightsChrome();
      return false;
    }
  }

  function isCommandActor(summary) {
    const s = summary || {};
    const actor = String(s.last_actor || "").trim();
    const kind = String(s.kind || "").toLowerCase();
    const source = String(s.source || "").toLowerCase();
    if (kind === "remote_open") return true;
    if (source.includes("command")) return true;
    if (/^command\b/i.test(actor)) return true;
    if (/command\s*[·•.\-]/i.test(actor)) return true;
    return false;
  }

  function stampCommandSummary(summary, person) {
    const s = summary || {};
    const name = String(
      person ||
        (state.user && (state.user.name || state.user.username)) ||
        "Command operator"
    ).trim();
    s.last_actor = `Command · ${name}`;
    s.last_actor_short = name;
    s.kind = "remote_open";
    s.source = "CAP Command";
    if (state.user && state.user.user_id != null && state.user.user_id !== "") {
      s.last_user_id = state.user.user_id;
    }
    const mine = loggedInPhotoUrl();
    if (mine) s.photo_url = mine;
    return s;
  }

  function avatarPhotoForSummary(summary) {
    const s = summary || {};
    // Header operator photo is the source of truth for Command remote opens.
    if (isCommandActor(s)) {
      const op = operatorPhotoSrc();
      if (op) return op;
      if (s.photo_url) return s.photo_url;
      if (s.last_user_id != null && s.last_user_id !== "") {
        return `/api/command/user_photos/${s.last_user_id}`;
      }
      return loggedInPhotoUrl();
    }
    if (s.photo_url) return s.photo_url;
    if (s.last_user_id != null && s.last_user_id !== "") {
      return `/api/command/user_photos/${s.last_user_id}`;
    }
    return null;
  }

  async function setAvatar(el, displayName, photoUrl) {
    if (!el) return;
    const label = displayName || "?";
    const key = photoUrl || "";
    el.title = photoUrl ? label : "No photo enrolled";
    // Same photo already showing (or in-flight) — do not flash initials.
    if (
      el.dataset.photoUrl === key &&
      (el.querySelector("img") || (key && el.dataset.avatarLoading === "1"))
    ) {
      return;
    }
    // Never wipe a loaded photo with a null update (SSE status-only churn).
    if (!photoUrl && el.querySelector("img")) {
      return;
    }
    const gen = (Number(el.dataset.avatarGen) || 0) + 1;
    el.dataset.avatarGen = String(gen);
    el.dataset.photoUrl = key;
    el.dataset.avatarLoading = key ? "1" : "";
    el.innerHTML = "";
    el.textContent = initials(label);
    if (!photoUrl) return;

    // Cached operator blob — no auth fetch, no race.
    if (String(photoUrl).startsWith("blob:")) {
      // Detached tiles (full board re-render) must not keep initials on a dead node.
      if (!el.isConnected) return;
      if (el.dataset.avatarGen !== String(gen)) return;
      el.textContent = "";
      const img = document.createElement("img");
      img.alt = "";
      img.src = photoUrl;
      img.addEventListener("error", () => {
        if (!el.isConnected || el.dataset.avatarGen !== String(gen)) return;
        el.dataset.avatarLoading = "";
        el.dataset.photoUrl = "";
        el.innerHTML = "";
        el.textContent = initials(label);
      });
      el.appendChild(img);
      el.dataset.avatarLoading = "";
      return;
    }

    if (!state.token) return;
    try {
      const res = await fetch(photoUrl, {
        headers: { Authorization: `Bearer ${state.token}`, Accept: "image/*" },
      });
      if (!res.ok) {
        if (el.isConnected && el.dataset.avatarGen === String(gen)) {
          el.dataset.avatarLoading = "";
          el.dataset.photoUrl = "";
        }
        return;
      }
      if (!el.isConnected || el.dataset.avatarGen !== String(gen)) return;
      const blob = await res.blob();
      if (!el.isConnected || el.dataset.avatarGen !== String(gen)) return;
      const objUrl = URL.createObjectURL(blob);
      el.textContent = "";
      const img = document.createElement("img");
      img.alt = "";
      img.src = objUrl;
      img.addEventListener("error", () => {
        if (!el.isConnected || el.dataset.avatarGen !== String(gen)) return;
        el.dataset.avatarLoading = "";
        el.dataset.photoUrl = "";
        el.innerHTML = "";
        el.textContent = initials(label);
      });
      el.appendChild(img);
      el.dataset.avatarLoading = "";
    } catch (_) {
      if (el.isConnected && el.dataset.avatarGen === String(gen)) {
        el.dataset.avatarLoading = "";
        el.dataset.photoUrl = "";
      }
    }
  }

  function ensureCommandActorPhoto(summary) {
    if (!summary) return summary;
    if (!isCommandActor(summary)) return summary;
    return stampCommandSummary(summary);
  }

  function applyDoorUpdate(door) {
    if (!door || !door.door_id) return;
    setDoor(door);
    // Prefer in-place patch — full renderBoard destroys avatars and flashes initials.
    const root = activePage()?.type === "map" ? els.mapMarkers : els.grid;
    const tile =
      root &&
      root.querySelector(`.door-tile[data-door-id="${cssEscape(String(door.door_id))}"]`);
    if (tile) patchDoorTile(door);
    else renderBoard();
  }

  function formatSiteTime(ts) {
    if (ts == null) return "—";
    const d = new Date(Number(ts) * (Number(ts) < 1e12 ? 1000 : 1));
    try {
      return d.toLocaleString(undefined, {
        timeZone: state.timezone || undefined,
        month: "short",
        day: "numeric",
        hour: "numeric",
        minute: "2-digit",
      });
    } catch (e) {
      return d.toLocaleString();
    }
  }

  function isCoverDoor(door) {
    if (!door) return false;
    if (door.is_cover) return true;
    const t = String(door.door_type || "").toUpperCase();
    if (t === "COVER") return true;
    const st = door.status || {};
    return !!(door.ha_cover_entity_id || st.ha_cover_entity_id || st.is_cover);
  }

  function isLockDoor(door) {
    if (!door) return false;
    if (door.is_lock) return true;
    const t = String(door.door_type || "").toUpperCase();
    if (t === "ZWAVE" || t === "ZIGBEE") return true;
    const st = door.status || {};
    return !!(door.ha_lock_entity_id || st.ha_lock_entity_id || st.is_lock);
  }

  function coverHaState(st) {
    return String((st && st.ha_cover_state) || "").toLowerCase();
  }

  function lockHaState(st) {
    return String((st && st.ha_lock_state) || "").toLowerCase();
  }

  function coverIsOpenish(st) {
    const s = coverHaState(st);
    return s === "open" || s === "opening" || !!(st && st.contact_open && s !== "closing");
  }

  function lockIsUnlockedish(st) {
    const s = lockHaState(st);
    return s === "unlocked" || s === "unlocking" || s === "open" || !!(st && st.unlocked && s !== "locking");
  }

  function effectiveStatus(st) {
    if (!st) return {};
    const now = Date.now() / 1000;
    const until = st.unlock_until != null ? Number(st.unlock_until) : null;
    const momentary = !!(until && until > now);
    const held = !!st.held_unlocked;
    return {
      ...st,
      momentary_unlock: momentary,
      unlocked: held || momentary
        || coverHaState(st) === "open" || coverHaState(st) === "opening"
        || lockHaState(st) === "unlocked" || lockHaState(st) === "unlocking",
    };
  }

  function doorVisual(st, door) {
    const s = effectiveStatus(st);
    if (isLockDoor(door) || s.is_lock) {
      const ha = lockHaState(s);
      const unlocked = lockIsUnlockedish(s);
      const hasContact = !!(
        s.ha_contact_entity_id ||
        (door && door.ha_contact_entity_id)
      );
      const contactOpen = hasContact ? !!s.contact_open : null;
      const open = hasContact ? !!contactOpen : unlocked;
      if (s.deny_all) {
        const parts = [];
        if (hasContact) parts.push(contactOpen ? "Open" : "Closed");
        parts.push(unlocked ? "Unlocked · Deny all" : "Locked · Deny all");
        return {
          open,
          unlocked,
          contactOpen,
          hasContact,
          label: parts.join(" · "),
          lock: true,
          haState: ha,
        };
      }
      const labels = {
        locked: "Locked",
        unlocked: "Unlocked",
        locking: "Locking…",
        unlocking: "Unlocking…",
        jammed: "Jammed",
        unavailable: "Unavailable",
        unknown: "Unknown",
      };
      let lockLabel =
        labels[ha] || (unlocked ? "Unlocked" : ha ? ha : (s.online ? "Locked" : "HA offline"));
      if (hasContact) {
        lockLabel = (contactOpen ? "Open" : "Closed") + " · " + lockLabel;
      }
      if (s.usercode_sync_stale) {
        const sync = s.usercode_sync || {};
        lockLabel +=
          Number(sync.missing_wrap || 0) > 0
            ? " · PIN sync needs re-enter"
            : " · PIN sync stale";
      }
      return {
        open,
        unlocked,
        contactOpen,
        hasContact,
        label: lockLabel,
        lock: true,
        haState: ha,
      };
    }
    if (isCoverDoor(door) || s.is_cover) {
      const ha = coverHaState(s);
      const openish = coverIsOpenish(s);
      const hasContact = !!(
        s.ha_contact_entity_id ||
        (door && door.ha_contact_entity_id)
      );
      if (s.deny_all) {
        return {
          open: openish,
          unlocked: openish,
          contactOpen: hasContact ? !!s.contact_open : null,
          hasContact,
          label: openish ? "Open · Deny all" : "Closed · Deny all",
          cover: true,
          haState: ha,
        };
      }
      const labels = {
        open: "Open",
        closed: "Closed",
        opening: "Opening…",
        closing: "Closing…",
        unavailable: "Unavailable",
        unknown: "Unknown",
      };
      const label = labels[ha] || (openish ? "Open" : ha ? ha : (s.online ? "Closed" : "HA offline"));
      return {
        open: openish,
        unlocked: openish,
        contactOpen: hasContact ? !!s.contact_open : null,
        hasContact,
        label,
        cover: true,
        haState: ha,
      };
    }
    const contactOpen = !!s.contact_open;
    const unlocked = !!s.unlocked;
    if (s.deny_all) {
      return {
        open: contactOpen,
        unlocked,
        label: contactOpen ? "Door open · Deny all" : "Closed · Deny all",
      };
    }
    if (contactOpen && unlocked) {
      return { open: true, unlocked: true, label: "Door open · Unlocked" };
    }
    if (contactOpen) return { open: true, unlocked, label: "Door open" };
    if (s.held_unlocked) return { open: false, unlocked: true, label: "Closed · Held unlocked" };
    if (s.momentary_unlock) {
      const left = Math.max(0, Math.ceil(Number(s.unlock_until) - Date.now() / 1000));
      return { open: false, unlocked: true, label: `Closed · Unlocked ${left}s` };
    }
    return { open: false, unlocked: false, label: "Closed" };
  }

  function doorGlyphHtml(className, opts) {
    const cls = className || "door-glyph";
    const kind = typeof opts === "object" && opts ? opts : { cover: !!opts };
    // Z-Wave / Zigbee locks use the same door glyph as ESP32 doors (not padlock).
    if (kind.cover) {
      return `<div class="${cls}" aria-hidden="true"><div class="rollup-frame"><div class="rollup-barrel"></div><div class="rollup-curtain"><span class="rollup-slat"></span><span class="rollup-slat"></span><span class="rollup-slat"></span><span class="rollup-slat"></span><span class="rollup-slat"></span></div></div></div>`;
    }
    return `<div class="${cls}" aria-hidden="true"><div class="door-frame"><div class="door-leaf"><span class="door-inset"></span><span class="door-knob"></span></div></div></div>`;
  }

  function doorGlyphClass(vis, st) {
    const cover = !!(vis && vis.cover);
    const lock = !!(vis && vis.lock);
    const ha = (vis && vis.haState) || (lock ? lockHaState(st) : coverHaState(st));
    return [
      "door-glyph",
      cover ? "rollup" : "",
      vis.open ? "open" : "",
      vis.unlocked ? "unlocked" : "",
      ha === "opening" || ha === "unlocking" ? "opening" : "",
      ha === "closing" || ha === "locking" ? "closing" : "",
      st && st.deny_all ? "deny" : "",
    ].filter(Boolean).join(" ");
  }

  function footConnectivityHtml(door, st, vis) {
    if (isLockDoor(door) || (vis && vis.lock)) {
      const online = st.online !== false && lockHaState(st) !== "unavailable";
      const ha = lockHaState(st);
      let contactBit = "";
      if (st.ha_contact_entity_id || (door && door.ha_contact_entity_id)) {
        if (st.contact_open === true) contactBit = " · Open";
        else if (st.contact_open === false) contactBit = " · Closed";
      }
      const title = online
        ? (ha ? `HA · ${ha}${contactBit}` : `HA connected${contactBit}`)
        : "HA offline / unavailable";
      const text = online
        ? (ha ? ha.charAt(0).toUpperCase() + ha.slice(1) : "HA") + contactBit
        : "Offline";
      return {
        html: `<span class="dot ${online ? "on" : "off"}"></span>${text}`,
        title,
        online,
      };
    }
    if (isCoverDoor(door) || (vis && vis.cover)) {
      const online = st.online !== false && coverHaState(st) !== "unavailable";
      const ha = coverHaState(st);
      let contactBit = "";
      if (st.ha_contact_entity_id || (door && door.ha_contact_entity_id)) {
        if (st.contact_open === true) contactBit = " · Open";
        else if (st.contact_open === false) contactBit = " · Closed";
      }
      const title = online
        ? (ha ? `HA · ${ha}${contactBit}` : `HA connected${contactBit}`)
        : "HA offline / unavailable";
      const text = online
        ? (ha ? ha.charAt(0).toUpperCase() + ha.slice(1) : "HA") + contactBit
        : "Offline";
      return {
        html: `<span class="dot ${online ? "on" : "off"}"></span>${text}`,
        title,
        online,
      };
    }
    const online = st.online !== false;
    return {
      html: `<span class="dot ${online ? "on" : "off"}"></span>${online ? "Online" : "Offline"}`,
      title: online ? "Online" : "Offline",
      online,
    };
  }

  function cssEscape(id) {
    if (window.CSS && CSS.escape) return CSS.escape(id);
    return String(id).replace(/["\\]/g, "\\$&");
  }

  function isFullscreen() {
    return !!(
      document.fullscreenElement ||
      document.webkitFullscreenElement
    );
  }

  function syncFullscreenChrome() {
    const on = isFullscreen();
    document.body.classList.toggle("is-fullscreen", on);
    if (els.fullscreenBtn) {
      els.fullscreenBtn.textContent = on ? "Exit full screen" : "Full screen";
      els.fullscreenBtn.title = on ? "Exit full screen" : "Full screen";
    }
    scheduleMapScale();
  }

  async function toggleFullscreen() {
    try {
      if (isFullscreen()) {
        if (document.exitFullscreen) await document.exitFullscreen();
        else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      } else {
        const root = document.documentElement;
        if (root.requestFullscreen) await root.requestFullscreen();
        else if (root.webkitRequestFullscreen) root.webkitRequestFullscreen();
      }
    } catch (e) {
      console.warn("Fullscreen unavailable", e);
    }
  }

  function scheduleMapScale() {
    if (mapScaleRaf) cancelAnimationFrame(mapScaleRaf);
    mapScaleRaf = requestAnimationFrame(() => {
      mapScaleRaf = 0;
      syncMapOverlayScale();
    });
  }

  function syncMapOverlayScale() {
    const page = activePage();
    if (!page || page.type !== "map" || !els.mapStage || !els.mapBg || !els.mapMarkers) {
      return;
    }
    const stage = els.mapStage;
    const img = els.mapBg;
    if (!img.getAttribute("src") && !img.src) {
      els.mapMarkers.style.left = "0";
      els.mapMarkers.style.top = "0";
      els.mapMarkers.style.width = "100%";
      els.mapMarkers.style.height = "100%";
      return;
    }
    const sr = stage.getBoundingClientRect();
    const ir = img.getBoundingClientRect();
    if (!sr.width || !ir.width) return;

    const left = ir.left - sr.left;
    const top = ir.top - sr.top;
    els.mapMarkers.style.left = `${left}px`;
    els.mapMarkers.style.top = `${top}px`;
    els.mapMarkers.style.width = `${ir.width}px`;
    els.mapMarkers.style.height = `${ir.height}px`;

    // ~24% of floor-plan width, clamped — tiles grow/shrink with the image.
    const tileW = Math.max(120, Math.min(300, ir.width * 0.24));
    stage.style.setProperty("--map-img-w", String(Math.round(ir.width)));
    stage.style.setProperty("--map-tile-w", `${Math.round(tileW)}px`);
  }

  function ensureMapScaleObserver() {
    if (mapScaleObserver || typeof ResizeObserver === "undefined") return;
    mapScaleObserver = new ResizeObserver(() => scheduleMapScale());
    if (els.mapStage) mapScaleObserver.observe(els.mapStage);
    if (els.mapBg) mapScaleObserver.observe(els.mapBg);
    if (els.mapBoard) mapScaleObserver.observe(els.mapBoard);
    window.addEventListener("resize", scheduleMapScale);
  }

  function bumpLayoutSeq() {
    state.layoutSeq += 1;
    const page = activePage();
    if (page) page.user_arranged = true;
    return state.layoutSeq;
  }

  function scheduleSave() {
    if (state.saveTimer) clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(() => {
      state.saveTimer = null;
      saveLayouts().catch((e) => {
        setConn("bad", "Save failed");
        console.error(e);
      });
    }, 450);
  }

  async function flushSave() {
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    await saveLayouts();
  }

  function doorsOnPage(page) {
    const set = new Set();
    if (!page) return set;
    if (page.type === "map") {
      Object.keys(page.placements || {}).forEach((id) => set.add(String(id)));
    } else {
      Object.values(page.slots || {}).forEach((id) => {
        if (id) set.add(String(id));
      });
    }
    return set;
  }

  function doorsOnAnyPage() {
    const set = new Set();
    (state.layouts.pages || []).forEach((p) => {
      doorsOnPage(p).forEach((id) => set.add(id));
    });
    return set;
  }

  function pageFilledCount(page) {
    return doorsOnPage(page).size;
  }

  function refreshUnlockVisuals() {
    const now = Date.now() / 1000;
    const root = activePage()?.type === "map" ? els.mapMarkers : els.grid;
    if (!root) return;
    state.doors.forEach((d) => {
      if (isCoverDoor(d) || isLockDoor(d)) return;
      const st = d.status;
      if (!st || st.held_unlocked || st.contact_open) return;
      const tile = root.querySelector(`.door-tile[data-door-id="${cssEscape(d.door_id)}"]`);
      if (!tile) return;
      const labelEl = tile.querySelector(".foot-status");
      const until = st.unlock_until != null ? Number(st.unlock_until) : null;
      const glyph = tile.querySelector(".door-glyph");
      if (until && until > now) {
        const left = Math.max(0, Math.ceil(until - now));
        tile.classList.add("unlocked");
        if (glyph) {
          glyph.classList.add("unlocked");
          glyph.classList.remove("open");
        }
        if (labelEl && !st.deny_all) {
          labelEl.textContent = `Closed · Unlocked ${left}s`;
          labelEl.classList.remove("ajar");
        }
      } else if (until && until <= now) {
        st.unlock_until = null;
        st.unlocked = false;
        st.momentary_unlock = false;
        tile.classList.remove("unlocked");
        if (glyph && !st.contact_open && !st.held_unlocked) {
          glyph.classList.remove("open", "unlocked");
        }
        if (labelEl && !st.deny_all) {
          labelEl.textContent = "Closed";
          labelEl.classList.remove("ajar");
        }
      }
    });
  }

  function doorScaleForCols(cols) {
    const c = Math.max(1, Number(cols) || 1);
    return Math.max(1.05, Math.min(2.15, 5.2 / c));
  }

  function parsePreset(v) {
    if (v === "custom") return null;
    const m = /^(\d+)x(\d+)$/.exec(v);
    if (!m) return null;
    return { rows: Number(m[1]), cols: Number(m[2]) };
  }

  function syncPresetSelect() {
    const page = activePage();
    if (!page || page.type !== "grid") return;
    const key = `${page.rows}x${page.cols}`;
    const opt = [...els.gridPreset.options].find((o) => o.value === key);
    if (opt) {
      els.gridPreset.value = key;
      els.customSize.classList.add("hidden");
    } else {
      els.gridPreset.value = "custom";
      els.customSize.classList.remove("hidden");
      els.rowsInput.value = page.rows;
      els.colsInput.value = page.cols;
    }
  }

  function syncEditChrome() {
    const page = activePage();
    const isMap = page && page.type === "map";
    els.gridEditControls.classList.toggle("hidden", !!isMap);
    els.mapEditControls.classList.toggle("hidden", !isMap);
    if (els.trayHint) {
      els.trayHint.textContent = isMap
        ? "Drag a door onto the floor plan. Double-click a marker to remove it."
        : "Drag a door onto a cell. Double-click a placed door to remove it.";
    }
  }

  function renderPageTabs() {
    closePageMenu();
    els.pageTabs.innerHTML = "";
    const pages = state.layouts.pages || [];
    const activeId = activePage()?.id;
    pages.forEach((p) => {
      const wrap = document.createElement("div");
      wrap.className = `page-tab${p.id === activeId ? " active" : ""}`;
      wrap.title = `${p.name} (${p.type})`;
      if (state.pageLock && p.id !== state.pageLock) {
        wrap.classList.add("locked-out");
      }

      const label = document.createElement("button");
      label.type = "button";
      label.className = "page-tab-label";
      label.textContent = p.name || p.id;
      label.disabled = !!(state.pageLock && p.id !== state.pageLock);
      label.addEventListener("click", () => switchPage(p.id));
      wrap.appendChild(label);

      if (!state.pageLock) {
        const menuBtn = document.createElement("button");
        menuBtn.type = "button";
        menuBtn.className = "page-tab-menu";
        menuBtn.setAttribute("aria-label", `Page menu for ${p.name || p.id}`);
        menuBtn.title = "Page options";
        menuBtn.textContent = "⋮";
        menuBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          openPageMenu(p.id, menuBtn);
        });
        wrap.appendChild(menuBtn);
      }

      els.pageTabs.appendChild(wrap);
    });

    if (!state.pageLock && canEdit()) {
      const add = document.createElement("button");
      add.type = "button";
      add.className = "page-tab add";
      add.textContent = "+";
      add.title = "New page";
      add.addEventListener("click", () => createPagePrompt());
      els.pageTabs.appendChild(add);
    } else if (state.pageLock) {
      const lock = document.createElement("span");
      lock.className = "page-lock muted";
      lock.textContent = "Pop-out";
      els.pageTabs.appendChild(lock);
    }
  }

  function closePageMenu() {
    if (!els.pageMenu) return;
    els.pageMenu.classList.add("hidden");
    els.pageMenu.hidden = true;
    els.pageMenu.dataset.pageId = "";
  }

  function openPageMenu(pageId, anchor) {
    if (!els.pageMenu) return;
    const page = (state.layouts.pages || []).find((p) => p.id === pageId);
    if (!page) return;
    if (els.pageMenu.dataset.pageId === pageId && !els.pageMenu.hidden) {
      closePageMenu();
      return;
    }
    els.pageMenu.dataset.pageId = pageId;
    const canMutate = canEdit() && !state.pageLock;
    const delBtn = els.pageMenu.querySelector('[data-action="delete"]');
    const renameBtn = els.pageMenu.querySelector('[data-action="rename"]');
    if (renameBtn) renameBtn.disabled = !canMutate;
    if (delBtn) {
      delBtn.disabled = !canMutate || (state.layouts.pages || []).length <= 1;
    }
    els.pageMenu.classList.remove("hidden");
    els.pageMenu.hidden = false;
    const rect = anchor.getBoundingClientRect();
    const menuW = els.pageMenu.offsetWidth || 160;
    const left = Math.min(
      window.innerWidth - menuW - 8,
      Math.max(8, rect.right - menuW)
    );
    els.pageMenu.style.left = `${left}px`;
    els.pageMenu.style.top = `${rect.bottom + 6}px`;
  }

  function popOutPage(pageId) {
    const page = (state.layouts.pages || []).find((p) => p.id === pageId) || activePage();
    if (!page) return;
    window.open(
      `${location.pathname}?page=${encodeURIComponent(page.id)}`,
      `cap-command-${page.id}`,
      "noopener,noreferrer"
    );
  }

  async function renamePage(pageId) {
    if (!canEdit()) {
      alert("You do not have permission to edit layouts.");
      return;
    }
    const page = (state.layouts.pages || []).find((p) => p.id === pageId);
    if (!page) return;
    const name = (prompt("Page name", page.name || "") || "").trim();
    if (!name || name === page.name) return;
    page.name = name;
    bumpLayoutSeq();
    renderPageTabs();
    scheduleSave();
  }

  async function deletePage(pageId) {
    if (!canEdit()) {
      alert("You do not have permission to edit layouts.");
      return;
    }
    const page = (state.layouts.pages || []).find((p) => p.id === pageId);
    if (!page) return;
    if ((state.layouts.pages || []).length <= 1) {
      alert("Cannot delete the last page.");
      return;
    }
    if (!confirm(`Delete page “${page.name}”?`)) return;
    try {
      if (state.edit) await flushSave();
      const data = await api(`/api/command/layouts/pages/${encodeURIComponent(page.id)}`, {
        method: "DELETE",
      });
      if (data.layouts) state.layouts = data.layouts;
      bumpLayoutSeq();
      syncPresetSelect();
      syncEditChrome();
      renderPageTabs();
      renderBoard();
      renderTray();
    } catch (e) {
      alert(e.message || "Could not delete page");
    }
  }

  async function switchPage(pageId) {
    if (state.pageLock && pageId !== state.pageLock) return;
    if (activePage()?.id === pageId) return;
    if (state.edit) {
      try {
        await flushSave();
      } catch (e) {
        alert(e.message || "Could not save before switching");
        return;
      }
    }
    state.layouts.active_page_id = pageId;
    bumpLayoutSeq();
    if (canEdit() && !state.pageLock) {
      try {
        await api(`/api/command/layouts/pages/${encodeURIComponent(pageId)}`, {
          method: "PATCH",
          body: JSON.stringify({ active: true }),
        });
      } catch (e) {
        /* local switch still ok */
      }
    }
    syncPresetSelect();
    syncEditChrome();
    renderPageTabs();
    renderBoard();
    renderTray();
  }

  async function createPagePrompt() {
    if (!canEdit()) return;
    openNewPageModal();
  }

  function openNewPageModal() {
    if (!els.newPageModal) return;
    state.newPageType = "grid";
    if (els.newPageName) els.newPageName.value = "New page";
    syncNewPageTypePicks();
    els.newPageModal.classList.remove("hidden");
    els.newPageModal.hidden = false;
    setTimeout(() => {
      if (els.newPageName) {
        els.newPageName.focus();
        els.newPageName.select();
      }
    }, 0);
  }

  function closeNewPageModal() {
    if (!els.newPageModal) return;
    els.newPageModal.classList.add("hidden");
    els.newPageModal.hidden = true;
  }

  function syncNewPageTypePicks() {
    const t = state.newPageType || "grid";
    if (els.newPageGrid) els.newPageGrid.classList.toggle("selected", t === "grid");
    if (els.newPageMap) els.newPageMap.classList.toggle("selected", t === "map");
  }

  async function submitNewPage() {
    if (!canEdit()) return;
    const name = ((els.newPageName && els.newPageName.value) || "").trim() || "New page";
    const type = state.newPageType === "map" ? "map" : "grid";
    try {
      if (state.edit) await flushSave();
      const data = await api("/api/command/layouts/pages", {
        method: "POST",
        body: JSON.stringify({ name, type }),
      });
      if (data.layouts) state.layouts = data.layouts;
      bumpLayoutSeq();
      closeNewPageModal();
      syncPresetSelect();
      syncEditChrome();
      renderPageTabs();
      renderBoard();
      renderTray();
      if (type === "map" && !state.edit) {
        await setEdit(true);
      }
    } catch (e) {
      alert(e.message || "Could not create page");
    }
  }

  function renderTray() {
    const page = activePage();
    const onThis = doorsOnPage(page);
    const onAny = doorsOnAnyPage();
    const showAll = !!state.trayShowAll;
    const all = [...state.doors.values()].sort((a, b) =>
      String(a.name || a.door_id).localeCompare(String(b.name || b.door_id), undefined, {
        sensitivity: "base",
      })
    );
    const list = showAll ? all : all.filter((d) => !onAny.has(d.door_id));
    const unassignedCount = all.filter((d) => !onAny.has(d.door_id)).length;

    if (els.trayShowAll) els.trayShowAll.checked = showAll;
    if (els.trayTitle) {
      els.trayTitle.textContent = showAll ? "All site doors" : "Unassigned doors";
    }
    if (els.trayCount) {
      els.trayCount.textContent = showAll
        ? `${list.length} door${list.length === 1 ? "" : "s"} · ${unassignedCount} unassigned · ${onThis.size} on this page`
        : `${list.length} ready to place · ${onThis.size} on this page`;
    }

    els.trayList.innerHTML = "";
    if (!all.length) {
      els.trayList.innerHTML = `<div class="tray-empty">No doors on this site yet. They appear here after the edge replica syncs.</div>`;
      return;
    }
    if (!list.length) {
      els.trayList.innerHTML = `<div class="tray-empty">All doors are placed on a page. Turn on “Show all” to move one.</div>`;
      return;
    }

    list.forEach((d) => {
      const onPage = onThis.has(d.door_id);
      const assigned = onAny.has(d.door_id);
      const chip = document.createElement("div");
      chip.className = `tray-chip${assigned ? " assigned" : ""}`;
      chip.draggable = state.edit;
      chip.dataset.doorId = d.door_id;
      chip.setAttribute("role", "listitem");
      chip.innerHTML = `<span class="tray-chip-name"></span><span class="tray-chip-meta"></span>`;
      chip.querySelector(".tray-chip-name").textContent = d.name || d.door_id;
      chip.querySelector(".tray-chip-meta").textContent = onPage
        ? "On this page — drag to move"
        : assigned
          ? "On another page"
          : d.is_active === false
            ? "Inactive"
            : "Drag onto layout";
      chip.addEventListener("dragstart", (e) => {
        state.dragDoorId = d.door_id;
        e.dataTransfer.setData("text/plain", d.door_id);
        e.dataTransfer.effectAllowed = "move";
        chip.classList.add("dragging");
      });
      chip.addEventListener("dragend", () => {
        state.dragDoorId = null;
        chip.classList.remove("dragging");
      });
      els.trayList.appendChild(chip);
    });
  }

  async function refreshDoors() {
    const doorsRes = await api("/api/doors");
    state.doors = new Map(
      (doorsRes.doors || []).map((d) => {
        const id = String(d.door_id);
        d.door_id = id;
        return [id, d];
      })
    );
  }

  let tileCamRefreshBusy = false;
  function snapshotUrlAgeMs(url) {
    if (!url) return Infinity;
    try {
      const u = new URL(url, window.location.origin);
      const t = u.searchParams.get("t") || u.searchParams.get("_");
      if (!t) return Infinity;
      const n = Number(t);
      if (!Number.isFinite(n) || n <= 0) return Infinity;
      // t is unix seconds from Edge mtime, or ms from Date.now() bust.
      const ms = n > 1e12 ? n : n * 1000;
      return Math.max(0, Date.now() - ms);
    } catch (e) {
      return Infinity;
    }
  }

  async function refreshStaleTileCameras() {
    if (tileCamRefreshBusy || !token()) return;
    const staleMs = 10 * 60 * 1000;
    const candidates = [...state.doors.values()].filter((d) => {
      if (!d || (!d.has_camera && !d.camera_provider)) return false;
      return snapshotUrlAgeMs(d.camera_snapshot_url) > staleMs;
    });
    if (!candidates.length) return;
    tileCamRefreshBusy = true;
    const batch = candidates.slice(0, 4);
    try {
      await Promise.all(
        batch.map(async (d) => {
          try {
            await api(`/api/doors/${encodeURIComponent(d.door_id)}/camera/snapshot`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: "{}",
            });
            d._camBust = Date.now();
            d.camera_snapshot_url =
              `/api/doors/${encodeURIComponent(d.door_id)}/camera/snapshot?t=${d._camBust}`;
            d.has_camera = true;
            refreshTileCamera(d);
          } catch (e) {
            /* keep prior still */
          }
        })
      );
    } finally {
      tileCamRefreshBusy = false;
    }
  }

  function placeDoorOnGrid(slotIndex, doorId) {
    const page = activePage();
    if (!page || page.type !== "grid") return;
    const slots = { ...(page.slots || {}) };
    Object.keys(slots).forEach((k) => {
      if (slots[k] === doorId) slots[k] = null;
    });
    slots[String(slotIndex)] = doorId || null;
    page.slots = slots;
    bumpLayoutSeq();
    renderBoard();
    renderTray();
    scheduleSave();
  }

  function placeDoorOnMap(doorId, x, y) {
    const page = activePage();
    if (!page || page.type !== "map") return;
    const placements = { ...(page.placements || {}) };
    placements[doorId] = { x: Math.max(0, Math.min(100, x)), y: Math.max(0, Math.min(100, y)) };
    page.placements = placements;
    bumpLayoutSeq();
    renderBoard();
    renderTray();
    scheduleSave();
  }

  function removeDoorFromMap(doorId) {
    const page = activePage();
    if (!page || page.type !== "map") return;
    const placements = { ...(page.placements || {}) };
    delete placements[doorId];
    page.placements = placements;
    bumpLayoutSeq();
    renderBoard();
    renderTray();
    scheduleSave();
  }

  function bgUrl(backgroundId) {
    if (!backgroundId) return "";
    return `/api/command/layouts/backgrounds/${encodeURIComponent(backgroundId)}`;
  }

  function renderBoard() {
    const page = activePage();
    if (!page) return;
    const isMap = page.type === "map";
    els.grid.classList.toggle("hidden", isMap);
    els.mapBoard.classList.toggle("hidden", !isMap);
    if (isMap) renderMap(page);
    else renderGrid(page);
  }

  function renderGrid(page) {
    const { rows, cols, slots } = page;
    els.grid.innerHTML = "";
    els.grid.classList.toggle("edit-mode", !!state.edit);
    els.grid.style.justifyContent = "stretch";
    els.grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
    els.grid.style.gridTemplateRows = `repeat(${rows}, auto)`;
    els.grid.style.setProperty("--door-scale", String(doorScaleForCols(cols)));

    const total = rows * cols;
    let placed = 0;
    for (let i = 0; i < total; i++) {
      const cell = document.createElement("div");
      cell.className = `cell${state.edit ? " edit" : ""}`;
      cell.dataset.slot = String(i);
      const doorId = (slots || {})[String(i)];
      if (doorId && state.doors.has(doorId)) {
        placed += 1;
        cell.appendChild(buildTile(state.doors.get(doorId), { mode: "grid" }));
      } else if (state.edit) {
        cell.innerHTML = `<div class="cell-empty"><img class="cell-logo" src="brand/favicon-32.png" alt="" /><span>Drop door</span></div>`;
      } else {
        cell.innerHTML = `<div class="cell-empty live"><img class="cell-logo" src="brand/favicon-32.png" alt="" /></div>`;
      }
      if (state.edit) {
        cell.addEventListener("dragover", (e) => {
          e.preventDefault();
          cell.classList.add("drag-over");
        });
        cell.addEventListener("dragleave", () => cell.classList.remove("drag-over"));
        cell.addEventListener("drop", (e) => {
          e.preventDefault();
          cell.classList.remove("drag-over");
          const id = e.dataTransfer.getData("text/plain") || state.dragDoorId;
          if (id) placeDoorOnGrid(i, id);
        });
      }
      els.grid.appendChild(cell);
    }
    if (!placed && !state.edit) {
      els.grid.innerHTML = `<div class="board-empty">No doors on this page yet. Tap <strong>Edit layout</strong> to place doors.</div>`;
    }
  }

  let mapBgObjectUrl = null;

  async function loadMapBackground(backgroundId) {
    if (mapBgObjectUrl) {
      try { URL.revokeObjectURL(mapBgObjectUrl); } catch (e) {}
      mapBgObjectUrl = null;
    }
    if (!backgroundId) {
      els.mapBg.removeAttribute("src");
      els.mapBg.style.display = "none";
      scheduleMapScale();
      return;
    }
    try {
      const res = await fetch(bgUrl(backgroundId), {
        headers: { Authorization: `Bearer ${token()}` },
      });
      if (!res.ok) throw new Error("bg");
      const blob = await res.blob();
      mapBgObjectUrl = URL.createObjectURL(blob);
      els.mapBg.onload = () => scheduleMapScale();
      els.mapBg.src = mapBgObjectUrl;
      els.mapBg.style.display = "block";
      if (els.mapBg.complete) scheduleMapScale();
    } catch (e) {
      els.mapBg.removeAttribute("src");
      els.mapBg.style.display = "none";
      scheduleMapScale();
    }
  }

  function renderMap(page) {
    const hasBg = !!page.background_id;
    els.mapEmpty.classList.toggle("hidden", hasBg);
    loadMapBackground(page.background_id);

    els.mapStage.classList.toggle("edit-mode", !!state.edit);
    els.mapMarkers.innerHTML = "";
    const placements = page.placements || {};
    Object.entries(placements).forEach(([doorId, pos]) => {
      const door = state.doors.get(doorId);
      if (!door) return;
      const wrap = document.createElement("div");
      wrap.className = "map-marker";
      wrap.style.left = `${Number(pos.x) || 50}%`;
      wrap.style.top = `${Number(pos.y) || 50}%`;
      wrap.dataset.doorId = doorId;
      wrap.appendChild(buildTile(door, { mode: "map" }));
      if (state.edit) {
        wrap.addEventListener("pointerdown", (e) => {
          if (e.button !== 0) return;
          e.preventDefault();
          e.stopPropagation();
          beginMapMarkerDrag(doorId, e);
        });
        wrap.addEventListener("dblclick", (e) => {
          e.stopPropagation();
          removeDoorFromMap(doorId);
        });
      }
      els.mapMarkers.appendChild(wrap);
    });

    if (state.edit) {
      els.mapStage.ondragover = (e) => {
        e.preventDefault();
      };
      els.mapStage.ondrop = (e) => {
        e.preventDefault();
        const id = e.dataTransfer.getData("text/plain") || state.dragDoorId;
        if (!id) return;
        const pct = mapEventToPct(e);
        if (pct) placeDoorOnMap(id, pct.x, pct.y);
      };
    } else {
      els.mapStage.ondragover = null;
      els.mapStage.ondrop = null;
    }
    ensureMapScaleObserver();
    scheduleMapScale();
  }

  function mapEventToPct(e) {
    // Percentages are relative to the floor-plan image overlay, not letterbox chrome.
    const rect = els.mapMarkers.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const x = ((e.clientX - rect.left) / rect.width) * 100;
    const y = ((e.clientY - rect.top) / rect.height) * 100;
    return {
      x: Math.max(0, Math.min(100, x)),
      y: Math.max(0, Math.min(100, y)),
    };
  }

  function beginMapMarkerDrag(doorId, e) {
    state.mapDrag = { doorId, pointerId: e.pointerId };
    const onMove = (ev) => {
      if (!state.mapDrag || state.mapDrag.doorId !== doorId) return;
      const pct = mapEventToPct(ev);
      if (!pct) return;
      const marker = els.mapMarkers.querySelector(`.map-marker[data-door-id="${cssEscape(doorId)}"]`);
      if (marker) {
        marker.style.left = `${pct.x}%`;
        marker.style.top = `${pct.y}%`;
      }
    };
    const onUp = (ev) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      if (!state.mapDrag || state.mapDrag.doorId !== doorId) return;
      state.mapDrag = null;
      const pct = mapEventToPct(ev);
      if (pct) placeDoorOnMap(doorId, pct.x, pct.y);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  function doorBadgeHtml(door, st, vis, summary, { cover, lock }) {
    const lockBadge = (() => {
      if (!lock) return "";
      const t = String(door.door_type || "").toUpperCase();
      return `<span class="badge ha">${t === "ZIGBEE" ? "Zigbee" : "Z-Wave"}</span>`;
    })();
    const bat = st.battery_pct != null && st.battery_pct !== "" ? Number(st.battery_pct) : null;
    const batBadge =
      lock && Number.isFinite(bat)
        ? `<span class="badge ${bat <= 20 ? "yellow" : "ha"}">${Math.round(bat)}%</span>`
        : "";
    return [
      lock && vis.unlocked ? `<span class="badge yellow contact">Unlocked</span>` : "",
      lock && vis.hasContact && vis.contactOpen
        ? `<span class="badge yellow contact">Open</span>`
        : "",
      !lock && vis.open ? `<span class="badge yellow contact">Open</span>` : "",
      !cover && !lock && st.door_forced ? `<span class="badge red">Forced</span>` : "",
      !cover && !lock && st.door_stuck ? `<span class="badge red">Stuck</span>` : "",
      lock && st.lock_jammed ? `<span class="badge red">Jammed</span>` : "",
      st.deny_all ? `<span class="badge red">Deny all</span>` : "",
      lock && st.usercode_sync_stale ? `<span class="badge yellow">PINs stale</span>` : "",
      (() => {
        if (!lock) return "";
        const a = st.usercode_audit;
        if (!a || a.audited_at == null) return "";
        if (a.error) return `<span class="badge yellow">Slots err</span>`;
        if (a.ok) return `<span class="badge ha">Slots 100%</span>`;
        const pct = Math.round(Number(a.match_pct) || 0);
        return `<span class="badge yellow">Slots ${pct}%</span>`;
      })(),
      summary.badge === "unknown" ? `<span class="badge red">Unknown tag</span>` : "",
      summary.badge === "denied" ? `<span class="badge yellow">Denied</span>` : "",
      cover ? `<span class="badge ha">HA</span>` : "",
      lockBadge,
      batBadge,
      !cover && !lock && st.virtual ? `<span class="badge virtual">Virtual</span>` : "",
    ].join("");
  }

  function patchDoorTile(door) {
    const root = activePage()?.type === "map" ? els.mapMarkers : els.grid;
    const tile = root && root.querySelector(`.door-tile[data-door-id="${cssEscape(door.door_id)}"]`);
    if (!tile) return;
    const st = effectiveStatus(door.status || {});
    const summary = door.summary || {};
    const vis = doorVisual(st, door);
    const cover = isCoverDoor(door);
    const lock = isLockDoor(door);
    const foot = footConnectivityHtml(door, st, vis);
    tile.classList.toggle("offline", !foot.online);
    tile.classList.toggle("unlocked", !!vis.unlocked);
    tile.classList.toggle("contact-open", !!vis.open);
    tile.classList.toggle("cover", cover);
    tile.classList.toggle("ha-lock", lock);
    tile.classList.toggle("deny", !!st.deny_all);
    const footOnline = tile.querySelector(".foot-online");
    const footLabel = tile.querySelector(".foot-status");
    if (footOnline) {
      footOnline.innerHTML = foot.html;
      footOnline.title = foot.title;
    }
    if (footLabel) {
      footLabel.textContent = vis.label;
      footLabel.classList.toggle("ajar", !!vis.open);
    }
    const glyph = tile.querySelector(".door-glyph");
    if (glyph) {
      const nextClass = doorGlyphClass(vis, st);
      if (glyph.className !== nextClass) {
        const wrap = document.createElement("div");
        wrap.innerHTML = doorGlyphHtml(nextClass, { cover, lock });
        glyph.replaceWith(wrap.firstChild);
      } else {
        glyph.className = nextClass;
      }
    }
    const stack = tile.querySelector(".badge-stack");
    if (stack) {
      // Rebuild from live status — do not "keep" old chips (PIN sync / Deny all
      // used to stick forever after a successful sync cleared stale).
      stack.innerHTML = doorBadgeHtml(door, st, vis, summary, { cover, lock });
    }
    const actor = summary.last_actor || "—";
    const actorName = tile.querySelector(".actor-name");
    const actorMeta = tile.querySelector(".actor-meta");
    const avatar = tile.querySelector(".avatar");
    if (actorName) actorName.textContent = actor === "—" ? "No recent activity" : actor;
    if (actorMeta) {
      actorMeta.textContent = summary.last_at ? formatSiteTime(summary.last_at) : "\u00a0";
    }
    if (avatar) {
      if (isCommandActor(summary)) {
        paintDoorOperatorAvatar(avatar, summary.last_actor_short || actor);
      } else {
        setAvatar(
          avatar,
          summary.last_actor_short || actor,
          actor === "—" ? null : avatarPhotoForSummary(summary)
        );
      }
    }
    // Reload tile still when snapshot URL / bust token changed (door.camera SSE).
    refreshTileCamera(door, tile);
  }

  function tileCameraUrl(door) {
    const base =
      (door && door.camera_snapshot_url) ||
      (door
        ? `/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot`
        : "");
    if (!base) return "";
    const bust = door && door._camBust;
    if (!bust) return base;
    const join = base.includes("?") ? "&" : "?";
    return `${base}${join}_=${encodeURIComponent(String(bust))}`;
  }

  function refreshTileCamera(door, tileEl) {
    if (!door || (!door.has_camera && !door.camera_provider)) return;
    const root = tileEl || (activePage()?.type === "map" ? els.mapMarkers : els.grid);
    const tile =
      tileEl && tileEl.classList && tileEl.classList.contains("door-tile")
        ? tileEl
        : root && root.querySelector(`.door-tile[data-door-id="${cssEscape(door.door_id)}"]`);
    if (!tile) return;
    let camImg = tile.querySelector(".tile-cam-img");
    let camWrap = tile.querySelector(".tile-cam");
    if (!camWrap && activePage()?.type !== "map") {
      // Camera bound after tile was built — add strip.
      const body = tile.querySelector(".tile-body");
      const foot = tile.querySelector(".tile-foot");
      if (body && foot) {
        camWrap = document.createElement("div");
        camWrap.className = "tile-cam";
        camWrap.title = "Enlarge camera";
        camWrap.innerHTML = `<img alt="" class="tile-cam-img" />`;
        body.insertBefore(camWrap, foot);
        camWrap.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          openCameraPreview(getDoor(door.door_id) || door, { live: false });
        });
        camImg = camWrap.querySelector(".tile-cam-img");
      }
    }
    if (!camImg) return;
    const url = tileCameraUrl(door);
    if (!url) return;
    if (camImg.dataset.loadedUrl === url) return;
    camImg.dataset.loadedUrl = url;
    loadAuthImage(camImg, url);
  }

  function buildTile(door, { mode }) {
    const st = effectiveStatus(door.status || {});
    const summary = door.summary || {};
    const vis = doorVisual(st, door);
    const cover = isCoverDoor(door);
    const lock = isLockDoor(door);
    const foot = footConnectivityHtml(door, st, vis);
    const tile = document.createElement("div");
    tile.className = `door-tile${mode === "map" ? " map-tile" : ""}${foot.online ? "" : " offline"}${vis.unlocked ? " unlocked" : ""}${vis.open ? " contact-open" : ""}${cover ? " cover" : ""}${lock ? " ha-lock" : ""}${st.deny_all ? " deny" : ""}`;
    tile.dataset.doorId = door.door_id;
    if (state.edit && mode === "grid") tile.draggable = true;

    const actor = summary.last_actor || "—";
    const badgeHtml = doorBadgeHtml(door, st, vis, summary, { cover, lock });

    // Menu first on map tiles so ⋮ is never clipped behind badges / overflow.
    const actionsHtml =
      mode === "map"
        ? `<button type="button" class="btn icon menu-btn" title="Door menu" aria-label="Door menu">⋮</button>
            <div class="badge-stack">${badgeHtml}</div>`
        : `<div class="badge-stack">${badgeHtml}</div>
            <button type="button" class="btn icon menu-btn" title="Door menu" aria-label="Door menu">⋮</button>`;

    tile.innerHTML = `
      ${doorGlyphHtml(doorGlyphClass(vis, st), { cover, lock })}
      <div class="tile-body">
        <div class="tile-top">
          <div class="door-name"></div>
          <div class="tile-actions">
            ${actionsHtml}
          </div>
        </div>
        <div class="tile-mid">
          <div class="avatar" title="Last actor"></div>
          <div class="actor-line">
            <div class="actor-name"></div>
            <div class="actor-meta"></div>
          </div>
        </div>
        ${(door.has_camera || door.camera_provider) && mode !== "map"
          ? `<div class="tile-cam" title="Enlarge camera"><img alt="" class="tile-cam-img" /></div>`
          : ""}
        <div class="tile-foot">
          <span class="foot-online" title="${escapeHtml(foot.title)}">${foot.html}</span>
          <span class="foot-status">${escapeHtml(vis.label)}</span>
        </div>
      </div>
    `;
    tile.querySelector(".door-name").textContent = door.name || door.door_id;
    const camImg = tile.querySelector(".tile-cam-img");
    const camWrap = tile.querySelector(".tile-cam");
    if (camImg) {
      const snap = tileCameraUrl(door) ||
        `/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot`;
      camImg.dataset.loadedUrl = snap;
      loadAuthImage(camImg, snap);
    }
    if (camWrap) {
      camWrap.addEventListener("click", (e) => {
        e.stopPropagation();
        e.preventDefault();
        openCameraPreview(getDoor(door.door_id) || door, { live: false });
      });
    }
    if (isCommandActor(summary)) {
      paintDoorOperatorAvatar(
        tile.querySelector(".avatar"),
        summary.last_actor_short || actor
      );
    } else {
      setAvatar(
        tile.querySelector(".avatar"),
        summary.last_actor_short || actor,
        actor === "—" ? null : avatarPhotoForSummary(summary)
      );
    }
    tile.querySelector(".actor-name").textContent = actor === "—" ? "No recent activity" : actor;
    tile.querySelector(".actor-meta").textContent = summary.last_at
      ? formatSiteTime(summary.last_at)
      : "\u00a0";

    const menuBtn = tile.querySelector(".menu-btn");
    menuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openPopover(door.door_id);
    });

    if (state.edit && mode === "grid") {
      tile.addEventListener("dragstart", (e) => {
        state.dragDoorId = door.door_id;
        e.dataTransfer.setData("text/plain", door.door_id);
      });
      tile.addEventListener("dblclick", (e) => {
        e.stopPropagation();
        const slot = tile.closest(".cell")?.dataset.slot;
        if (slot != null) placeDoorOnGrid(Number(slot), null);
      });
    } else if (!state.edit) {
      tile.addEventListener("click", () => {
        const live = getDoor(door.door_id) || door;
        const stNow = effectiveStatus(live.status || {});
        const footNow = footConnectivityHtml(live, stNow, doorVisual(stNow, live));
        if (!footNow.online || !live.is_active) return;
        if (!canInteract()) {
          alert("You do not have permission to open doors.");
          return;
        }
        if (isCoverDoor(live)) {
          controlCover(live.door_id, coverIsOpenish(stNow) ? "close" : "open", tile);
        } else if (isLockDoor(live)) {
          // Re-read status each click — patchDoorTile does not rebuild this handler.
          controlLock(
            live.door_id,
            lockIsUnlockedish(stNow) ? "lock" : "unlock",
            tile
          );
        } else {
          openDoor(live.door_id, tile);
        }
      });
    }
    return tile;
  }

  async function openDoor(doorId, tileEl) {
    if (!canInteract()) {
      alert("You do not have permission to open doors.");
      return;
    }
    const door = getDoor(doorId);
    if (!door) return;
    if (isCoverDoor(door)) {
      await controlCover(doorId, "open", tileEl);
      return;
    }
    if (isLockDoor(door)) {
      const stNow = effectiveStatus(door.status || {});
      await controlLock(
        doorId,
        lockIsUnlockedish(stNow) ? "lock" : "unlock",
        tileEl
      );
      return;
    }
    if (door.status && door.status.deny_all) {
      alert("Deny all access is on — turn it off in the door menu first.");
      return;
    }
    try {
      setConn("warn", "Opening…");
      const actor =
        (state.user && (state.user.name || state.user.username)) || "command";
      const data = await api(`/api/doors/${encodeURIComponent(doorId)}/open`, {
        method: "POST",
        body: JSON.stringify({
          actor: "command",
          user_hint: actor,
          username: state.user && state.user.username,
          user_id: state.user && state.user.user_id,
        }),
      });
      if (data.status) {
        door.status = data.status;
      }
      let summary = mergeDoorSummary(door.summary, data.summary || {});
      if (data.user_id != null && data.user_id !== "") {
        summary.last_user_id = data.user_id;
        adoptOperator(data.user_id, summary.last_actor_short || summary.last_actor);
      }
      // Always stamp Command identity from the signed-in operator (header photo).
      summary = stampCommandSummary(summary, actor);
      door.summary = summary;
      setDoor(door);
      if (tileEl) {
        tileEl.classList.add("flash", "unlocked");
        setTimeout(() => tileEl.classList.remove("flash"), 700);
      }
      const liveTile =
        tileEl ||
        (activePage()?.type === "map" ? els.mapMarkers : els.grid)?.querySelector(
          `.door-tile[data-door-id="${cssEscape(String(doorId))}"]`
        );
      if (liveTile) {
        const actorName = summary.last_actor_short || summary.last_actor || actor;
        const actorEl = liveTile.querySelector(".actor-name");
        const metaEl = liveTile.querySelector(".actor-meta");
        const av = liveTile.querySelector(".avatar");
        if (actorEl) actorEl.textContent = summary.last_actor || actorName;
        if (metaEl) {
          metaEl.textContent = summary.last_at ? formatSiteTime(summary.last_at) : "\u00a0";
        }
        paintDoorOperatorAvatar(av, actorName);
        liveTile.classList.add("unlocked");
      }
      applyDoorUpdate(door);
      setConn("ok", "Live");
    } catch (e) {
      setConn("bad", "Error");
      alert(e.message || "Open failed");
    }
  }

  async function controlCover(doorId, action, tileEl) {
    if (!canInteract()) {
      alert("You do not have permission to control doors.");
      return;
    }
    const door = getDoor(doorId);
    if (!door) return;
    if (door.status && door.status.deny_all) {
      alert("Deny all access is on — turn it off in the door menu first.");
      return;
    }
    const act = action === "close" ? "close" : "open";
    try {
      setConn("warn", act === "open" ? "Opening…" : "Closing…");
      const actor =
        (state.user && (state.user.name || state.user.username)) || "command";
      const data = await api(`/api/doors/${encodeURIComponent(doorId)}/control`, {
        method: "POST",
        body: JSON.stringify({
          cover_action: act,
          actor: "command",
          user_hint: actor,
          username: state.user && state.user.username,
          user_id: state.user && state.user.user_id,
        }),
      });
      if (data.status) door.status = data.status;
      if (data.summary) door.summary = mergeDoorSummary(door.summary, data.summary);
      door.summary = stampCommandSummary(door.summary || {}, actor);
      setDoor(door);
      if (tileEl) {
        tileEl.classList.add("flash");
        setTimeout(() => tileEl.classList.remove("flash"), 700);
      }
      applyDoorUpdate(door);
      if (state.popDoorId === doorId) syncPopoverControls(door);
      setConn("ok", "Live");
    } catch (e) {
      setConn("bad", "Error");
      alert(e.message || "Cover control failed");
    }
  }

  async function controlLock(doorId, action, tileEl) {
    if (!canInteract()) {
      alert("You do not have permission to control doors.");
      return;
    }
    const door = getDoor(doorId);
    if (!door) return;
    if (door.status && door.status.deny_all) {
      alert("Deny all access is on — turn it off in the door menu first.");
      return;
    }
    const act = action === "lock" ? "lock" : "unlock";
    try {
      setConn("warn", act === "unlock" ? "Unlocking…" : "Locking…");
      const actor =
        (state.user && (state.user.name || state.user.username)) || "command";
      const data = await api(`/api/doors/${encodeURIComponent(doorId)}/control`, {
        method: "POST",
        body: JSON.stringify({
          lock_action: act,
          actor: "command",
          user_hint: actor,
          username: state.user && state.user.username,
          user_id: state.user && state.user.user_id,
        }),
      });
      if (data.status) door.status = data.status;
      if (data.summary) door.summary = mergeDoorSummary(door.summary, data.summary);
      door.summary = stampCommandSummary(door.summary || {}, actor);
      setDoor(door);
      if (tileEl) {
        tileEl.classList.add("flash");
        setTimeout(() => tileEl.classList.remove("flash"), 700);
      }
      applyDoorUpdate(door);
      if (state.popDoorId === doorId) syncPopoverControls(door);
      setConn("ok", "Live");
    } catch (e) {
      setConn("bad", "Error");
      alert(e.message || "Lock control failed");
    }
  }

  function syncPopoverControls(door) {
    const st = effectiveStatus(door.status || {});
    const cover = isCoverDoor(door);
    const lock = isLockDoor(door);
    const vis = doorVisual(st, door);
    if (els.popHeldBtn) {
      if (cover) {
        els.popHeldBtn.textContent = coverIsOpenish(st) ? "Close" : "Open";
        els.popHeldBtn.dataset.mode = "cover";
      } else if (lock) {
        els.popHeldBtn.textContent = lockIsUnlockedish(st) ? "Lock" : "Unlock";
        els.popHeldBtn.dataset.mode = "ha-lock";
      } else {
        els.popHeldBtn.textContent = st.held_unlocked ? "Lock" : "Unlock";
        els.popHeldBtn.dataset.mode = "held";
      }
    }
    if (els.popSyncPinsBtn) {
      if (lock && canInteract()) {
        els.popSyncPinsBtn.classList.remove("hidden");
        const sync = st.usercode_sync || {};
        const desired = Number(sync.desired || 0);
        const synced = Number(sync.synced || 0);
        const missing = Number(sync.missing_wrap || 0);
        if (st.usercode_sync_stale) {
          els.popSyncPinsBtn.textContent =
            missing > 0
              ? `Push PINs (${missing} need re-enter in Admin)`
              : "Push PINs to lock (stale)";
        } else if (desired || synced) {
          els.popSyncPinsBtn.textContent = `Push PINs to lock (${synced}/${desired || synced})`;
        } else {
          els.popSyncPinsBtn.textContent = "Push PINs to lock";
        }
      } else {
        els.popSyncPinsBtn.classList.add("hidden");
      }
    }
    if (els.popAuditPinsBtn) {
      if (lock && canInteract()) {
        els.popAuditPinsBtn.classList.remove("hidden");
        const a = st.usercode_audit || {};
        if (a.audited_at != null && !a.error) {
          els.popAuditPinsBtn.textContent = a.ok
            ? "Check lock slots (100%)"
            : `Check lock slots (${Math.round(Number(a.match_pct) || 0)}%)`;
        } else {
          els.popAuditPinsBtn.textContent = "Check lock slots";
        }
      } else {
        els.popAuditPinsBtn.classList.add("hidden");
      }
    }
    if (els.popRepairPinsBtn) {
      const a = st.usercode_audit || {};
      const showRepair =
        lock &&
        canInteract() &&
        a.audited_at != null &&
        !a.ok &&
        !a.error;
      if (showRepair) {
        els.popRepairPinsBtn.classList.remove("hidden");
        els.popRepairPinsBtn.textContent = "Force rewrite CAP slots";
      } else if (els.popRepairPinsBtn) {
        els.popRepairPinsBtn.classList.add("hidden");
      }
    }
    if (els.popPinsHint) {
      const showHint =
        lock &&
        canInteract() &&
        !(els.popSyncPinsBtn && els.popSyncPinsBtn.classList.contains("hidden"));
      els.popPinsHint.classList.toggle("hidden", !showHint);
    }
    if (els.popDenyAll) {
      els.popDenyAll.checked = !!st.deny_all;
    }
    const sec = door.open_seconds || 5;
    if (els.popOpenBtn) {
      if (cover || lock) {
        els.popOpenBtn.classList.add("hidden");
      } else {
        els.popOpenBtn.classList.remove("hidden");
        els.popOpenBtn.textContent = `Open briefly (${sec}s)`;
      }
    }
    if (els.popSub) {
      if (cover) {
        const ha = coverHaState(st) || (footConnectivityHtml(door, st, vis).online ? "connected" : "offline");
        const entity = door.ha_cover_entity_id || st.ha_cover_entity_id || "";
        els.popSub.textContent = entity
          ? `${vis.label} · HA ${ha} · ${entity}`
          : `${vis.label} · HA ${ha}`;
      } else if (lock) {
        const ha = lockHaState(st) || (footConnectivityHtml(door, st, vis).online ? "connected" : "offline");
        const entity = door.ha_lock_entity_id || st.ha_lock_entity_id || "";
        const sync = st.usercode_sync || {};
        let line = entity
          ? `${vis.label} · HA ${ha} · ${entity}`
          : `${vis.label} · HA ${ha}`;
        if (sync.supported !== false && (sync.desired != null || sync.synced != null)) {
          line += ` · PINs ${Number(sync.synced || 0)}/${Number(sync.desired || 0)}`;
          if (Number(sync.missing_wrap || 0) > 0) {
            line += ` · ${sync.missing_wrap} need re-enter`;
          }
          if (
            sync.site_slots != null &&
            sync.desired != null &&
            Number(sync.site_slots) < Number(sync.desired)
          ) {
            line += ` · ${Number(sync.desired) - Number(sync.site_slots)} need site slot`;
          }
        }
        const audit = st.usercode_audit || {};
        if (audit.audited_at != null) {
          if (audit.error) {
            line += " · Audit unavailable";
          } else if (audit.ok) {
            line += " · Audit 100%";
          } else {
            line += ` · Audit ${Math.round(Number(audit.match_pct) || 0)}%`;
            if (Number(audit.unassigned || 0) > 0) {
              line += ` (${audit.unassigned} unassigned)`;
            }
          }
        }
        if (st.battery_pct != null && st.battery_pct !== "") {
          line += ` · ${Math.round(Number(st.battery_pct))}%`;
        }
        if (st.lock_jammed) {
          line += " · Jammed";
        }
        els.popSub.textContent = line;
      } else {
        const online = st.online !== false ? "Online" : "Offline";
        els.popSub.textContent = `${vis.label} · ${online} · timer ${sec}s`;
      }
    }
    renderPopoverCamera(door);
    renderFraudCompare(door);
  }

  function clearFraudCompare() {
    const box = els.popFraudCompare;
    if (!box) return;
    box.classList.add("hidden");
    [els.popFraudAccount, els.popFraudGrant].forEach((img) => {
      if (!img) return;
      img.removeAttribute("src");
      if (img._blobUrl) {
        try { URL.revokeObjectURL(img._blobUrl); } catch (e) { /* ignore */ }
        img._blobUrl = null;
      }
      const pane = img.closest(".fraud-pane");
      if (pane) pane.classList.remove("has-image");
    });
    if (els.popFraudMeta) els.popFraudMeta.textContent = "";
    if (els.popFraudDownload) els.popFraudDownload.classList.add("hidden");
  }

  async function downloadAuthBlob(url, filename) {
    if (!url || !token()) return;
    const res = await fetch(url, {
      headers: { Authorization: `Bearer ${token()}`, Accept: "image/*" },
    });
    if (!res.ok) throw new Error("Download failed");
    const blob = await res.blob();
    const a = document.createElement("a");
    const obj = URL.createObjectURL(blob);
    a.href = obj;
    a.download = filename || "grant_still.jpg";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(obj), 2000);
  }

  async function renderFraudCompare(door) {
    const box = els.popFraudCompare;
    if (!box) return;
    if (!door || (!door.has_camera && !door.camera_provider)) {
      clearFraudCompare();
      return;
    }
    box.classList.remove("hidden");
    try {
      const data = await api(
        `/api/doors/${encodeURIComponent(door.door_id)}/camera/grant_compare`
      );
      const acct = els.popFraudAccount;
      const grant = els.popFraudGrant;
      if (acct) {
        const pane = acct.closest(".fraud-pane");
        if (data.has_account_photo && data.account_photo_url) {
          const ok = await loadAuthImage(acct, data.account_photo_url);
          if (pane) pane.classList.toggle("has-image", !!ok);
        } else {
          if (acct._blobUrl) {
            try { URL.revokeObjectURL(acct._blobUrl); } catch (e) { /* ignore */ }
            acct._blobUrl = null;
          }
          acct.removeAttribute("src");
          if (pane) pane.classList.remove("has-image");
        }
      }
      if (grant) {
        const pane = grant.closest(".fraud-pane");
        if (data.has_grant_still && data.grant_still_url) {
          const url = `${data.grant_still_url}${data.grant_still_url.includes("?") ? "&" : "?"}t=${Date.now()}`;
          const ok = await loadAuthImage(grant, url);
          if (pane) pane.classList.toggle("has-image", !!ok);
        } else {
          if (grant._blobUrl) {
            try { URL.revokeObjectURL(grant._blobUrl); } catch (e) { /* ignore */ }
            grant._blobUrl = null;
          }
          grant.removeAttribute("src");
          if (pane) pane.classList.remove("has-image");
        }
      }
      if (els.popFraudDownload) {
        if (data.has_grant_still && data.grant_still_url) {
          els.popFraudDownload.classList.remove("hidden");
          const dl =
            data.download_url ||
            `${data.grant_still_url}${data.grant_still_url.includes("?") ? "&" : "?"}download=1`;
          els.popFraudDownload.onclick = (e) => {
            e.stopPropagation();
            downloadAuthBlob(dl, `grant_${door.door_id}.jpg`).catch((err) =>
              alert(err.message || "Download failed")
            );
          };
        } else {
          els.popFraudDownload.classList.add("hidden");
        }
      }
      if (els.popFraudMeta) {
        const who = data.user_hint || (data.user_id != null ? `User ${data.user_id}` : "");
        const when = data.at ? formatSiteTime(data.at) : "";
        const bits = [];
        if (who) bits.push(who);
        if (when) bits.push(when);
        if (!data.has_grant_still) bits.push("Waiting for next grant still");
        els.popFraudMeta.textContent = bits.join(" · ");
      }
    } catch (e) {
      clearFraudCompare();
    }
  }

  function renderPopoverCamera(door) {
    const slot = els.popCamera;
    if (!slot) return;
    if (!door || (!door.has_camera && !door.camera_provider)) {
      slot.className = "camera-slot muted";
      slot.textContent = "No camera";
      clearFraudCompare();
      return;
    }
    const snap =
      door.camera_snapshot_url ||
      `/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot`;
    slot.className = "camera-slot";
    slot.innerHTML = `
      <img alt="Snapshot" data-cam-src="${escapeHtml(snap)}" />
      <div class="cam-actions">
        <button type="button" class="btn ghost" data-cam-live="1">Live view</button>
        <button type="button" class="btn ghost" data-cam-snap="1">Snapshot</button>
      </div>
    `;
    const img = slot.querySelector("img");
    loadAuthImage(img, snap);
    if (img) {
      img.title = "Enlarge camera";
      img.addEventListener("click", (e) => {
        e.stopPropagation();
        openCameraPreview(door, { live: false });
      });
    }
    const liveBtn = slot.querySelector("[data-cam-live]");
    const snapBtn = slot.querySelector("[data-cam-snap]");
    if (liveBtn) {
      liveBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openCameraPreview(door, { live: true });
      });
    }
    if (snapBtn) {
      snapBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        try {
          await api(`/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: "{}",
          });
          const url = `/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot?t=${Date.now()}`;
          door.camera_snapshot_url = url;
          loadAuthImage(img, url);
        } catch (err) {
          alert(err.message || "Snapshot failed");
        }
      });
    }
  }

  async function loadAuthImage(img, url) {
    if (!img || !url || !token()) return false;
    const wrap = img.closest(".tile-cam");
    try {
      const res = await fetch(url, {
        headers: { Authorization: `Bearer ${token()}`, Accept: "image/*" },
      });
      if (!res.ok) {
        if (wrap) wrap.classList.remove("has-image");
        return false;
      }
      const blob = await res.blob();
      if (!blob || blob.size < 32 || !(blob.type || "").startsWith("image/")) {
        if (wrap) wrap.classList.remove("has-image");
        return false;
      }
      if (img._blobUrl) URL.revokeObjectURL(img._blobUrl);
      img._blobUrl = URL.createObjectURL(blob);
      img.src = img._blobUrl;
      if (wrap) wrap.classList.add("has-image");
      return true;
    } catch (e) {
      if (wrap) wrap.classList.remove("has-image");
      return false;
    }
  }

  let liveOverlayTimer = null;
  function stopLiveOverlayClock() {
    if (liveOverlayTimer) {
      clearInterval(liveOverlayTimer);
      liveOverlayTimer = null;
    }
  }
  function startLiveOverlayClock(doorLabel) {
    stopLiveOverlayClock();
    if (els.liveOverlayTitle) {
      els.liveOverlayTitle.textContent = doorLabel || "Camera";
    }
    const tick = () => {
      if (els.liveOverlayTime) {
        els.liveOverlayTime.textContent = new Date().toLocaleString(undefined, {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
        });
      }
    };
    tick();
    liveOverlayTimer = setInterval(tick, 1000);
  }

  async function openCameraPreview(door, opts) {
    if (!door || !els.liveModal) return;
    const live = !!(opts && opts.live);
    state.liveDoorId = door.door_id;
    if (els.liveTitle) els.liveTitle.textContent = door.name || door.door_id;
    if (els.liveSub) {
      els.liveSub.textContent = live ? "Live view" : "Camera still";
    }
    if (els.liveGoLive) {
      els.liveGoLive.classList.toggle("hidden", live);
    }
    if (els.liveImg) {
      els.liveImg.removeAttribute("src");
      if (els.liveImg._blobUrl) {
        try { URL.revokeObjectURL(els.liveImg._blobUrl); } catch (e) { /* ignore */ }
        els.liveImg._blobUrl = null;
      }
    }
    startLiveOverlayClock(door.name || door.door_id);
    els.liveModal.classList.remove("hidden");
    if (live) {
      const streamUrl = `/api/doors/${encodeURIComponent(door.door_id)}/camera/stream`;
      // MJPEG must stream into <img>; fetch().blob() never finishes on multipart.
      if (els.liveImg) {
        const t = token();
        const join = streamUrl.includes("?") ? "&" : "?";
        els.liveImg.src = `${streamUrl}${join}access_token=${encodeURIComponent(t)}&t=${Date.now()}`;
      }
      return;
    }
    const snap =
      door.camera_snapshot_url ||
      `/api/doors/${encodeURIComponent(door.door_id)}/camera/snapshot`;
    await loadAuthImage(els.liveImg, snap);
  }

  async function openLiveView(door) {
    return openCameraPreview(door, { live: true });
  }

  async function openPopover(doorId) {
    const door = state.doors.get(doorId);
    if (!door) return;
    state.popDoorId = doorId;
    els.popTitle.textContent = door.name || doorId;
    syncPopoverControls(door);
    els.popRecent.innerHTML = `<li class="muted">Loading…</li>`;
    els.popover.classList.remove("hidden");
    try {
      const [recent, statusRes] = await Promise.all([
        api(`/api/doors/${encodeURIComponent(doorId)}/recent`),
        api(`/api/doors/${encodeURIComponent(doorId)}/status`),
      ]);
      if (statusRes.status) {
        door.status = statusRes.status;
        door.open_seconds = statusRes.open_seconds || door.open_seconds;
        if (statusRes.is_cover != null) door.is_cover = statusRes.is_cover;
        if (statusRes.is_lock != null) door.is_lock = statusRes.is_lock;
        if (statusRes.ha_cover_entity_id) door.ha_cover_entity_id = statusRes.ha_cover_entity_id;
        if (statusRes.ha_lock_entity_id) door.ha_lock_entity_id = statusRes.ha_lock_entity_id;
        if (statusRes.ha_contact_entity_id) door.ha_contact_entity_id = statusRes.ha_contact_entity_id;
        if (statusRes.door_type) door.door_type = statusRes.door_type;
        state.doors.set(doorId, door);
        syncPopoverControls(door);
      }
      renderRecentEvents(door, recent.events || []);
      if (recent.summary) {
        door.summary = recent.summary;
        state.doors.set(doorId, door);
      }
      renderFraudCompare(door);
    } catch (e) {
      els.popRecent.innerHTML = `<li class="muted">${escapeHtml(e.message)}</li>`;
    }
  }

  function renderRecentEvents(door, events) {
    if (!els.popRecent) return;
    if (!events.length) {
      els.popRecent.innerHTML = `<li class="muted">No scans yet</li>`;
      return;
    }
    els.popRecent.innerHTML = events.map((ev) => {
      const who = ev.user_hint || (ev.kind === "remote_open" ? "Command" : "—");
      const cls = ev.granted ? "ok" : "bad";
      const still = (ev.still_url || "").trim();
      const stillHtml = still
        ? `<img class="recent-still" role="button" tabindex="0" data-still-url="${escapeHtml(still)}" data-still-who="${escapeHtml(who)}" data-still-at="${escapeHtml(formatSiteTime(ev.at))}" alt="Entry still" title="Open entry still" />`
        : `<span class="recent-still-empty" aria-hidden="true"></span>`;
      return `<li>
        <span class="${cls}">${ev.granted ? "OK" : "DENY"}</span>
        <span>${escapeHtml(who)}<div class="muted">${escapeHtml(ev.reason || "")}</div></span>
        <span class="muted">${escapeHtml(formatSiteTime(ev.at))}</span>
        ${stillHtml}
      </li>`;
    }).join("");
    els.popRecent.querySelectorAll("img.recent-still").forEach((img) => {
      const url = img.getAttribute("data-still-url");
      if (url) loadAuthImage(img, url).catch(() => {});
      const open = (e) => {
        e.preventDefault();
        e.stopPropagation();
        openEventStillPreview({
          door,
          url: img.getAttribute("data-still-url"),
          who: img.getAttribute("data-still-who") || "",
          at: img.getAttribute("data-still-at") || "",
        });
      };
      img.addEventListener("click", open);
      img.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") open(e);
      });
    });
  }

  function closeEventStillPreview() {
    if (!els.eventStillModal) return;
    els.eventStillModal.classList.add("hidden");
    document.body.classList.remove("event-still-locked");
    if (els.eventStillImg) {
      els.eventStillImg.removeAttribute("src");
      if (els.eventStillImg._blobUrl) {
        try { URL.revokeObjectURL(els.eventStillImg._blobUrl); } catch (e) { /* ignore */ }
        els.eventStillImg._blobUrl = null;
      }
    }
  }

  async function openEventStillPreview({ door, url, who, at }) {
    if (!els.eventStillModal || !url) return;
    if (els.eventStillTitle) {
      els.eventStillTitle.textContent = who ? `Entry still · ${who}` : "Entry still";
    }
    if (els.eventStillSub) {
      const doorName = (door && (door.name || door.door_id)) || "";
      els.eventStillSub.textContent = [doorName, at].filter(Boolean).join(" · ") || "Camera";
    }
    document.body.classList.add("event-still-locked");
    els.eventStillModal.classList.remove("hidden");
    await loadAuthImage(els.eventStillImg, url);
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function setEdit(on) {
    if (on && !canEdit()) {
      alert("You do not have permission to edit the layout.");
      return;
    }
    const leaving = state.edit && !on;
    const entering = !state.edit && !!on;
    if (entering) {
      state.trayShowAll = false;
      if (els.trayShowAll) els.trayShowAll.checked = false;
      try {
        await refreshDoors();
      } catch (e) { /* keep */ }
    }
    if (leaving) {
      try {
        await flushSave();
      } catch (e) {
        alert(e.message || "Could not save layout");
        return;
      }
    }
    state.edit = !!on;
    els.editBtn.textContent = state.edit ? "Done editing" : "Edit layout";
    els.editBar.classList.toggle("hidden", !state.edit);
    els.tray.classList.toggle("hidden", !state.edit);
    document.body.classList.toggle("editing-layout", !!state.edit);
    syncEditChrome();
    renderPageTabs();
    renderBoard();
    renderTray();
  }

  async function saveLayouts() {
    const run = async () => {
      const page = activePage();
      if (page) page.user_arranged = true;
      const seq = state.layoutSeq;
      const snapshot = JSON.parse(JSON.stringify(state.layouts));
      state.saveInFlight += 1;
      try {
        const data = await api("/api/command/layouts", {
          method: "PUT",
          body: JSON.stringify({ layouts: snapshot }),
        });
        if (seq !== state.layoutSeq) {
          scheduleSave();
          return;
        }
        const saved = data && data.layouts;
        if (saved) {
          const savedPage = (saved.pages || []).find((p) => p.id === page?.id);
          if (savedPage && pageFilledCount(savedPage) < pageFilledCount(page)) {
            throw new Error("Layout save rejected or truncated — try Save again");
          }
        }
        setConn("ok", "Saved");
      } finally {
        state.saveInFlight = Math.max(0, state.saveInFlight - 1);
      }
    };
    const next = state.saveChain.then(run, run);
    state.saveChain = next.catch(() => {});
    await next;
  }

  async function startFetchSse() {
    setConn("warn", "Connecting");
    try {
      const res = await fetch("/api/events/stream", {
        headers: { Authorization: `Bearer ${token()}`, Accept: "text/event-stream" },
      });
      if (res.status === 401) {
        clearSession();
        showGate("Session expired — sign in again.");
        return;
      }
      if (!res.ok || !res.body) {
        setConn("bad", "SSE error");
        setTimeout(startFetchSse, 3000);
        return;
      }
      setConn("ok", "Live");
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const part of parts) {
          const line = part.split("\n").find((l) => l.startsWith("data: "));
          if (!line) continue;
          try {
            handleSse(JSON.parse(line.slice(6)));
          } catch (e) {}
        }
      }
      setConn("warn", "Reconnecting");
      setTimeout(startFetchSse, 1500);
    } catch (e) {
      setConn("bad", "Offline");
      setTimeout(startFetchSse, 2500);
    }
  }

  function paintDoorOperatorAvatar(av, label) {
    if (!av) return false;
    const name = label || "Command";
    // Prefer the exact image already proven in the header chip.
    const headerImg = els.userAvatar && els.userAvatar.querySelector("img");
    if (headerImg && headerImg.src) {
      const gen = (Number(av.dataset.avatarGen) || 0) + 1;
      av.dataset.avatarGen = String(gen);
      av.dataset.photoUrl = operatorPhotoSrc() || loggedInPhotoUrl() || headerImg.src;
      av.dataset.avatarLoading = "";
      av.title = name;
      av.innerHTML = "";
      const img = document.createElement("img");
      img.alt = "";
      img.src = headerImg.src;
      av.appendChild(img);
      return true;
    }
    const src = operatorPhotoSrc() || loggedInPhotoUrl();
    if (!src) return false;
    setAvatar(av, name, src);
    return true;
  }

  function getDoor(doorId) {
    if (doorId == null || doorId === "") return null;
    return (
      state.doors.get(doorId) ||
      state.doors.get(String(doorId)) ||
      null
    );
  }

  function setDoor(door) {
    if (!door || door.door_id == null) return;
    const id = String(door.door_id);
    door.door_id = id;
    state.doors.set(id, door);
  }

  function mergeDoorSummary(prev, next) {
    const out = Object.assign({}, prev || {});
    const n = next || {};
    Object.keys(n).forEach((k) => {
      const val = n[k];
      // JSON nulls from SSE must not clobber a good Command actor/photo.
      if (val == null || val === "") {
        if (out[k] == null || out[k] === "") out[k] = val;
        return;
      }
      out[k] = val;
    });
    if (!out.photo_url && prev && prev.photo_url) out.photo_url = prev.photo_url;
    if (
      (out.last_user_id == null || out.last_user_id === "") &&
      prev &&
      prev.last_user_id != null &&
      prev.last_user_id !== ""
    ) {
      out.last_user_id = prev.last_user_id;
    }
    if (!out.kind && prev && prev.kind) out.kind = prev.kind;
    if (!out.source && prev && prev.source) out.source = prev.source;
    return ensureCommandActorPhoto(out);
  }

  function handleSse(evt) {
    if (!evt || !evt.type) return;
    if (evt.type === "hello") {
      setConn("ok", "Live");
      return;
    }
    const p = evt.payload || {};
    if (evt.type === "door.status" || evt.type === "door.open" || evt.type === "door.event") {
      const door = getDoor(p.door_id);
      if (door) {
        if (p.status) {
          if (isCoverDoor(door) && !p.status.ha_cover_state) {
            const prev = door.status || {};
            door.status = {
              ...p.status,
              is_cover: true,
              virtual: false,
              door_forced: false,
              door_stuck: false,
              ha_cover_state: prev.ha_cover_state,
              ha_cover_entity_id: prev.ha_cover_entity_id || door.ha_cover_entity_id,
              ha_contact_entity_id: prev.ha_contact_entity_id || door.ha_contact_entity_id,
              ha_contact_state: prev.ha_contact_state,
              online: prev.online,
              contact_open: prev.contact_open,
              unlocked: prev.unlocked,
            };
          } else if (isLockDoor(door) && !p.status.ha_lock_state) {
            const prev = door.status || {};
            door.status = {
              ...p.status,
              is_lock: true,
              virtual: false,
              door_forced: false,
              door_stuck: false,
              ha_lock_state: prev.ha_lock_state,
              ha_lock_entity_id: prev.ha_lock_entity_id || door.ha_lock_entity_id,
              ha_contact_entity_id: prev.ha_contact_entity_id || door.ha_contact_entity_id,
              ha_contact_state: prev.ha_contact_state,
              usercode_sync_stale: prev.usercode_sync_stale,
              usercode_sync: prev.usercode_sync,
              usercode_audit: prev.usercode_audit,
              battery_pct:
                p.status.battery_pct != null ? p.status.battery_pct : prev.battery_pct,
              lock_jammed:
                p.status.lock_jammed != null
                  ? p.status.lock_jammed
                  : prev.lock_jammed,
              online: prev.online,
              contact_open: prev.contact_open,
              unlocked: prev.unlocked,
            };
          } else {
            door.status = p.status;
          }
        }
        if (p.summary) {
          door.summary = mergeDoorSummary(door.summary, p.summary);
          maybeAdoptOperatorFromSummary(door.summary);
        } else ensureCommandActorPhoto(door.summary);
        applyDoorUpdate(door);
      }
    }
    if (evt.type === "door.camera") {
      const p = evt.payload || {};
      const door = p.door_id ? state.doors.get(p.door_id) : null;
      if (door) {
        door.camera_snapshot_url = p.snapshot_url || door.camera_snapshot_url;
        door.has_camera = true;
        if (p.at != null) door._camBust = p.at;
        else door._camBust = Date.now();
        if (state.popDoorId === door.door_id) {
          renderPopoverCamera(door);
          if ((p.kind || "") === "grant" || p.grant_still_url) {
            renderFraudCompare(door);
          }
          if (p.event_still_url || p.event_id) {
            // Still attached to a Last-5 row — refresh list.
            api(`/api/doors/${encodeURIComponent(door.door_id)}/recent`)
              .then((recent) => renderRecentEvents(door, recent.events || []))
              .catch(() => {});
          }
        }
        patchDoorTile(door);
      }
      return;
    }
    if (evt.type === "command.layout" || evt.type === "command.layouts") {
      return;
    }
  }

  function maybeAutofillGrid(page) {
    if (!page || page.type !== "grid" || page.user_arranged) return;
    const slots = { ...(page.slots || {}) };
    const filled = Object.values(slots).filter(Boolean).length;
    if (filled) return;
    const ids = [...state.doors.keys()];
    const capacity = page.rows * page.cols;
    ids.slice(0, capacity).forEach((id, i) => {
      slots[String(i)] = id;
    });
    page.slots = slots;
  }

  async function boot() {
    const me = await api("/api/command/me");
    state.rights = me.rights || state.rights;
    const prev = state.user || {};
    const storedOp = loadStoredOperator() || {};
    const uid =
      me.user_id != null && me.user_id !== ""
        ? me.user_id
        : prev.user_id != null && prev.user_id !== ""
          ? prev.user_id
          : storedOp.user_id != null && storedOp.user_id !== ""
            ? storedOp.user_id
            : null;
    state.user = {
      user_id: uid,
      username: me.username || prev.username || storedOp.name,
      name: me.name || me.username || prev.name || storedOp.name,
      photo_url:
        me.photo_url ||
        prev.photo_url ||
        storedOp.photo_url ||
        (uid != null && uid !== "" ? `/api/command/user_photos/${uid}` : null),
    };
    persistOperator(state.user);

    const health = await api("/health");
    state.siteName = health.site_name || "Site";
    state.timezone = health.timezone || null;
    els.siteName.textContent = state.siteName;
    els.agentVer.textContent = health.agent_version ? `v${health.agent_version}` : "";

    const [doorsRes, layoutsRes] = await Promise.all([
      api("/api/doors"),
      api("/api/command/layouts"),
    ]);
    state.doors = new Map(
      (doorsRes.doors || []).map((d) => {
        const id = String(d.door_id);
        d.door_id = id;
        return [id, d];
      })
    );
    if (layoutsRes.layouts) state.layouts = layoutsRes.layouts;

    if (state.pageLock) {
      const exists = (state.layouts.pages || []).some((p) => p.id === state.pageLock);
      if (!exists) {
        throw new Error("That page is not on this edge");
      }
      state.layouts.active_page_id = state.pageLock;
    }

    maybeAutofillGrid(activePage());
    syncPresetSelect();
    syncEditChrome();
    syncFullscreenChrome();
    ensureMapScaleObserver();
    showApp();
    await setEdit(false);
    renderPageTabs();
    await refreshOperatorPhotoCache();
    renderBoard();
    renderTray();
    startFetchSse();
    refreshStaleTileCameras().catch(() => {});
    if (state.tickTimer) clearInterval(state.tickTimer);
    state.tickTimer = setInterval(refreshUnlockVisuals, 1000);
    if (state.coverPollTimer) clearInterval(state.coverPollTimer);
    state.coverPollTimer = setInterval(async () => {
      const hasHa = [...state.doors.values()].some(
        (d) =>
          isCoverDoor(d) ||
          isLockDoor(d) ||
          !!(d.ha_contact_entity_id || (d.status && d.status.ha_contact_entity_id))
      );
      if (!hasHa) return;
      try {
        await refreshDoors();
        state.doors.forEach((d) => {
          if (
            isCoverDoor(d) ||
            isLockDoor(d) ||
            !!(d.ha_contact_entity_id || (d.status && d.status.ha_contact_entity_id))
          ) {
            applyDoorUpdate(d);
          }
        });
        if (state.popDoorId) {
          const d = state.doors.get(state.popDoorId);
          if (
            d &&
            (isCoverDoor(d) ||
              isLockDoor(d) ||
              !!(d.ha_contact_entity_id || (d.status && d.status.ha_contact_entity_id)))
          ) {
            syncPopoverControls(d);
          }
        }
      } catch (e) { /* keep last */ }
    }, 5000);
  }

  els.unlockBtn.addEventListener("click", async () => {
    const assist = (els.assistInput && els.assistInput.value || "").trim();
    const username = (els.usernameInput.value || "").trim();
    const password = els.passwordInput.value || "";
    if (!assist && (!username || !password)) {
      showGate("Enter username and password, or paste an Assist code.");
      els.gate.classList.remove("hidden");
      return;
    }
    await loginWithCredentials({ assist, username, password });
  });

  async function loginWithCredentials({ assist, username, password }) {
    try {
      setConn("warn", "Signing in…");
      const body = assist
        ? { grant: assist }
        : { username, password };
      const res = await fetch("/api/command/login", {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showGate(data.error || "Sign-in failed");
        return false;
      }
      state.token = data.token;
      state.rights = data.rights || {};
      const loginUser = data.user || { username: username || "assist" };
      if (
        loginUser.user_id != null &&
        loginUser.user_id !== "" &&
        !loginUser.photo_url
      ) {
        loginUser.photo_url = `/api/command/user_photos/${loginUser.user_id}`;
      }
      state.user = loginUser;
      persistOperator(loginUser);
      sessionStorage.setItem(SESSION_KEY, state.token);
      if (els.passwordInput) els.passwordInput.value = "";
      if (els.assistInput) els.assistInput.value = "";
      // Drop grant from URL so refresh does not re-consume / leak in history.
      try {
        if (urlGrant && window.history && window.history.replaceState) {
          const u = new URL(location.href);
          u.searchParams.delete("grant");
          window.history.replaceState({}, "", u.pathname + u.search + u.hash);
        }
      } catch (e) { /* ignore */ }
      await refreshOperatorPhotoCache();
      await boot();
      return true;
    } catch (e) {
      clearSession();
      showGate(e.message || "Unable to sign in");
      return false;
    }
  }

  els.passwordInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") els.unlockBtn.click();
  });
  els.usernameInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") els.passwordInput.focus();
  });

  els.lockSessionBtn.addEventListener("click", () => {
    clearSession();
    showGate();
  });

  els.editBtn.addEventListener("click", () => setEdit(!state.edit));
  if (els.fullscreenBtn) {
    els.fullscreenBtn.addEventListener("click", () => toggleFullscreen());
  }
  document.addEventListener("fullscreenchange", syncFullscreenChrome);
  document.addEventListener("webkitfullscreenchange", syncFullscreenChrome);
  if (els.trayShowAll) {
    els.trayShowAll.addEventListener("change", () => {
      state.trayShowAll = !!els.trayShowAll.checked;
      renderTray();
    });
  }

  els.gridPreset.addEventListener("change", () => {
    const custom = els.gridPreset.value === "custom";
    els.customSize.classList.toggle("hidden", !custom);
  });

  els.applyGridBtn.addEventListener("click", () => {
    const page = activePage();
    if (!page || page.type !== "grid") return;
    let rows = page.rows;
    let cols = page.cols;
    const preset = parsePreset(els.gridPreset.value);
    if (preset) {
      rows = preset.rows;
      cols = preset.cols;
    } else {
      rows = Math.max(1, Math.min(12, Number(els.rowsInput.value) || 2));
      cols = Math.max(1, Math.min(12, Number(els.colsInput.value) || 2));
    }
    const capacity = rows * cols;
    const slots = {};
    Object.entries(page.slots || {}).forEach(([k, v]) => {
      if (Number(k) < capacity) slots[k] = v;
    });
    page.rows = rows;
    page.cols = cols;
    page.slots = slots;
    page.user_arranged = true;
    bumpLayoutSeq();
    syncPresetSelect();
    renderBoard();
    renderTray();
    scheduleSave();
  });

  els.bgFileInput.addEventListener("change", async () => {
    const file = els.bgFileInput.files && els.bgFileInput.files[0];
    els.bgFileInput.value = "";
    const page = activePage();
    if (!file || !page || page.type !== "map") return;
    try {
      setConn("warn", "Uploading…");
      const buf = await file.arrayBuffer();
      const data = await api(
        `/api/command/layouts/pages/${encodeURIComponent(page.id)}/background`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${token()}`,
            Accept: "application/json",
            "Content-Type": file.type || "application/octet-stream",
          },
          body: buf,
        }
      );
      if (data.layouts) state.layouts = data.layouts;
      else if (data.page) {
        const i = state.layouts.pages.findIndex((p) => p.id === page.id);
        if (i >= 0) state.layouts.pages[i] = data.page;
      }
      bumpLayoutSeq();
      renderBoard();
      setConn("ok", "Saved");
    } catch (e) {
      alert(e.message || "Upload failed");
      setConn("bad", "Upload failed");
    }
  });

  els.clearBgBtn.addEventListener("click", async () => {
    const page = activePage();
    if (!page || page.type !== "map" || !page.background_id) return;
    if (!confirm("Clear the floor-plan image?")) return;
    try {
      const data = await api(
        `/api/command/layouts/pages/${encodeURIComponent(page.id)}/background`,
        { method: "DELETE" }
      );
      if (data.layouts) state.layouts = data.layouts;
      bumpLayoutSeq();
      renderBoard();
    } catch (e) {
      alert(e.message || "Could not clear image");
    }
  });

  els.renamePageBtn?.addEventListener?.("click", async () => {
    await renamePage(activePage()?.id);
  });

  els.deletePageBtn?.addEventListener?.("click", async () => {
    await deletePage(activePage()?.id);
  });

  if (els.pageMenu) {
    els.pageMenu.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const pageId = els.pageMenu.dataset.pageId;
      const action = btn.getAttribute("data-action");
      closePageMenu();
      if (!pageId) return;
      if (action === "rename") await renamePage(pageId);
      else if (action === "delete") await deletePage(pageId);
      else if (action === "popout") popOutPage(pageId);
    });
    document.addEventListener("click", (e) => {
      if (!els.pageMenu || els.pageMenu.hidden) return;
      if (e.target.closest(".page-menu") || e.target.closest(".page-tab-menu")) return;
      closePageMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closePageMenu();
        closeNewPageModal();
      }
    });
  }

  if (els.newPageGrid) {
    els.newPageGrid.addEventListener("click", () => {
      state.newPageType = "grid";
      syncNewPageTypePicks();
    });
  }
  if (els.newPageMap) {
    els.newPageMap.addEventListener("click", () => {
      state.newPageType = "map";
      syncNewPageTypePicks();
    });
  }
  if (els.newPageCancel) {
    els.newPageCancel.addEventListener("click", () => closeNewPageModal());
  }
  if (els.newPageCreate) {
    els.newPageCreate.addEventListener("click", () => submitNewPage());
  }
  if (els.newPageName) {
    els.newPageName.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitNewPage();
      }
    });
  }
  if (els.newPageModal) {
    els.newPageModal.addEventListener("click", (e) => {
      if (e.target === els.newPageModal) closeNewPageModal();
    });
  }

  els.saveLayoutBtn.addEventListener("click", async () => {
    try {
      await flushSave();
    } catch (e) {
      alert(e.message || "Save failed");
    }
  });

  els.popClose.addEventListener("click", () => {
    els.popover.classList.add("hidden");
    state.popDoorId = null;
  });
  if (els.liveClose) {
    els.liveClose.addEventListener("click", () => {
      if (els.liveModal) els.liveModal.classList.add("hidden");
      stopLiveOverlayClock();
      state.liveDoorId = null;
    });
  }
  if (els.eventStillClose) {
    els.eventStillClose.addEventListener("click", () => closeEventStillPreview());
  }
  if (els.eventStillModal) {
    // Locked: outside click / Esc do not dismiss — only ✕.
    els.eventStillModal.addEventListener("click", (e) => {
      e.stopPropagation();
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (els.eventStillModal && !els.eventStillModal.classList.contains("hidden")) {
      e.preventDefault();
      e.stopPropagation();
    }
  }, true);
  if (els.liveGoLive) {
    els.liveGoLive.addEventListener("click", () => {
      const door = state.liveDoorId ? state.doors.get(state.liveDoorId) : null;
      if (door) openCameraPreview(door, { live: true });
    });
  }
  if (els.liveModal) {
    els.liveModal.addEventListener("click", (e) => {
      if (e.target === els.liveModal) {
        els.liveModal.classList.add("hidden");
        stopLiveOverlayClock();
        state.liveDoorId = null;
      }
    });
  }
  els.popover.addEventListener("click", (e) => {
    if (e.target === els.popover) {
      els.popover.classList.add("hidden");
      state.popDoorId = null;
    }
  });
  els.popOpenBtn.addEventListener("click", async () => {
    if (!state.popDoorId) return;
    await openDoor(state.popDoorId);
    els.popover.classList.add("hidden");
  });

  if (els.popHeldBtn) {
    els.popHeldBtn.addEventListener("click", async () => {
      if (!state.popDoorId) return;
      if (!canInteract()) {
        alert("You do not have permission to control doors.");
        return;
      }
      const door = state.doors.get(state.popDoorId);
      if (!door) return;
      if (isCoverDoor(door) || els.popHeldBtn.dataset.mode === "cover") {
        const st = effectiveStatus(door.status || {});
        await controlCover(
          state.popDoorId,
          coverIsOpenish(st) ? "close" : "open"
        );
        return;
      }
      if (isLockDoor(door) || els.popHeldBtn.dataset.mode === "ha-lock") {
        const st = effectiveStatus(door.status || {});
        await controlLock(
          state.popDoorId,
          lockIsUnlockedish(st) ? "lock" : "unlock"
        );
        return;
      }
      const held = !effectiveStatus(door.status || {}).held_unlocked;
      try {
        const actor =
          (state.user && (state.user.name || state.user.username)) || "command";
        const data = await api(
          `/api/doors/${encodeURIComponent(state.popDoorId)}/control`,
          {
            method: "POST",
            body: JSON.stringify({ held_unlocked: held, actor, user_hint: actor }),
          }
        );
        if (data.status) {
          door.status = data.status;
          syncPopoverControls(door);
          applyDoorUpdate(door);
        }
      } catch (e) {
        alert(e.message || "Control failed");
      }
    });
  }

  if (els.popSyncPinsBtn) {
    els.popSyncPinsBtn.addEventListener("click", async () => {
      if (!state.popDoorId) return;
      if (!canInteract()) {
        alert("You do not have permission to push PINs.");
        return;
      }
      const doorId = state.popDoorId;
      const door = state.doors.get(doorId);
      if (!door || !isLockDoor(door)) return;
      const entity =
        door.ha_lock_entity_id ||
        (door.status || {}).ha_lock_entity_id ||
        "lock";
      try {
        setConn("warn", "Pushing PINs…");
        els.popSyncPinsBtn.disabled = true;
        openBusyModal(
          `Pushing ${door.name || "lock"} PINs…`,
          `Writing only CAP slots that need updates on ${entity}.\n\nUsually faster than a full rewrite.`
        );
        const data = await api(
          `/api/doors/${encodeURIComponent(doorId)}/usercode_sync`,
          { method: "POST", body: "{}" }
        );
        if (data.status) door.status = data.status;
        setDoor(door);
        syncPopoverControls(door);
        applyDoorUpdate(door);
        const s = (data.summary || {});
        const sync = data.usercode_sync || {};
        const lines = [];
        if (s.set) lines.push(`Set on lock: ${s.set}`);
        if (s.cleared) lines.push(`Cleared: ${s.cleared}`);
        if (s.unchanged) lines.push(`Already OK: ${s.unchanged}`);
        if (s.errors) lines.push(`Errors: ${s.errors}`);
        if (s.last_error) lines.push(String(s.last_error).slice(0, 160));
        if (Number(sync.missing_wrap || 0) > 0) {
          lines.push(`${sync.missing_wrap} PIN(s) need re-enter in Admin`);
        }
        setConn("ok", "Live");
        const kind = s.errors ? "warn" : "ok";
        await showBusyResult(
          "Push PINs finished",
          lines.length ? lines.join("\n") : "Nothing to change.",
          kind
        );
      } catch (e) {
        setConn("bad", "Error");
        await showBusyResult("Push PINs failed", e.message || "Request failed.", "bad");
      } finally {
        els.popSyncPinsBtn.disabled = false;
      }
    });
  }

  async function runUsercodeAudit(doorId, { repair }) {
    const door = state.doors.get(doorId);
    if (!door || !isLockDoor(door)) return;
    const label = repair ? "Force rewriting…" : "Checking slots…";
    setConn("warn", label);
    if (els.popAuditPinsBtn) els.popAuditPinsBtn.disabled = true;
    if (els.popRepairPinsBtn) els.popRepairPinsBtn.disabled = true;
    const entity =
      door.ha_lock_entity_id ||
      (door.status || {}).ha_lock_entity_id ||
      "lock";
    const doorLabel = door.name || "Lock";
    if (repair) {
      openBusyModal(
        `Rewriting ${doorLabel} PINs…`,
        `Retrying stale/pending CAP slots on ${entity} (set-overwrite; slot 1 left alone).\n\n`
          + `Yale/S0 can take ~60s per slot under weak RF. Keep this page open until you see the result.`
      );
    } else {
      openBusyModal(
        `Checking ${doorLabel} slots…`,
        `Reading keypad slots from ${entity} and comparing fingerprints to CAP.\n\n`
          + `Codes are never shown. If RF is weak, empty slots may still be settling — Check again in ~60s.`
      );
    }
    try {
      const data = await api(
        `/api/doors/${encodeURIComponent(doorId)}/usercode_audit`,
        {
          method: "POST",
          body: JSON.stringify({ repair: !!repair }),
        }
      );
      if (data.status) door.status = data.status;
      setDoor(door);
      syncPopoverControls(door);
      applyDoorUpdate(door);
      const { lines, kind } = formatUsercodeAuditParts(data);
      setConn("ok", "Live");
      await showBusyResult(
        repair ? "Force rewrite finished" : "Slot check finished",
        lines.join("\n") || "Finished.",
        kind
      );
    } catch (e) {
      setConn("bad", "Error");
      await showBusyResult("Lock slot check failed", e.message || "Request failed.", "bad");
    } finally {
      if (els.popAuditPinsBtn) els.popAuditPinsBtn.disabled = false;
      if (els.popRepairPinsBtn) els.popRepairPinsBtn.disabled = false;
    }
  }

  if (els.popAuditPinsBtn) {
    els.popAuditPinsBtn.addEventListener("click", async () => {
      if (!state.popDoorId) return;
      if (!canInteract()) {
        alert("You do not have permission to check lock slots.");
        return;
      }
      await runUsercodeAudit(state.popDoorId, { repair: false });
    });
  }

  if (els.popRepairPinsBtn) {
    els.popRepairPinsBtn.addEventListener("click", async () => {
      if (!state.popDoorId) return;
      if (!canInteract()) {
        alert("You do not have permission to force-rewrite lock slots.");
        return;
      }
      if (
        !confirm(
          "Retry stale / pending CAP keypad slots from current rights/schedules?\n\n"
          + "Only slots that failed or are still settling are rewritten (RF-friendly). "
          + "Master / slot 1 is left alone. Codes are never shown."
        )
      ) {
        return;
      }
      await runUsercodeAudit(state.popDoorId, { repair: true });
    });
  }

  if (els.popDenyAll) {
    els.popDenyAll.addEventListener("change", async () => {
      if (!state.popDoorId) return;
      if (!canInteract()) {
        els.popDenyAll.checked = !els.popDenyAll.checked;
        alert("You do not have permission to control doors.");
        return;
      }
      const door = state.doors.get(state.popDoorId);
      if (!door) return;
      const deny = !!els.popDenyAll.checked;
      try {
        const actor =
          (state.user && (state.user.name || state.user.username)) || "command";
        const data = await api(
          `/api/doors/${encodeURIComponent(state.popDoorId)}/control`,
          {
            method: "POST",
            body: JSON.stringify({ deny_all: deny, actor, user_hint: actor }),
          }
        );
        if (data.status) {
          door.status = data.status;
          syncPopoverControls(door);
          applyDoorUpdate(door);
        }
      } catch (e) {
        els.popDenyAll.checked = !deny;
        alert(e.message || "Control failed");
      }
    });
  }

  async function checkCommandLicense() {
    try {
      const r = await fetch("/health");
      const h = await r.json();
      if (h && h.command === false) {
        // CAP Open Edge Command handoff is already Command-tier gated in cloud —
        // don't block auto-login when the local replica tier is stale.
        if (urlGrant) {
          return true;
        }
        clearSession();
        showGate(
          "CAP Command is not licensed for this site — set deployment tier to Command in Admin."
        );
        if (els.unlockBtn) els.unlockBtn.disabled = true;
        if (els.usernameInput) els.usernameInput.disabled = true;
        if (els.passwordInput) els.passwordInput.disabled = true;
        if (els.assistInput) els.assistInput.disabled = true;
        return false;
      }
    } catch (e) {
      /* offline / starting — allow login attempt; server enforces */
    }
    return true;
  }

  checkCommandLicense().then((ok) => {
    if (!ok) return;
    if (token()) {
      boot().catch((e) => {
        clearSession();
        showGate(e.message || "Unable to unlock");
      });
    } else if (urlGrant) {
      if (els.assistInput) els.assistInput.value = urlGrant;
      showGate("Signing in with CAP handoff…");
      loginWithCredentials({ assist: urlGrant, username: "", password: "" });
    } else {
      showGate();
    }
  });
})();

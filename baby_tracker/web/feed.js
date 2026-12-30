/* Feed / pump sheet: side (L/R), start time, duration stepper, optional pump ml.
 *
 * Opened from the Breast and Pump L/R tiles (instead of the old instant log)
 * and from a journal row ("Side & length"). Time rule: the START is what you
 * set (date · hour · minute, -1h/-10m/-1m/+1m/+10m/+1h); the duration is set on its own
 * stepper, and "Ended now" makes duration = now - start. A new sheet opens
 * with start = now - your usual duration, so saving right after a feed is one
 * tap.
 *
 * "Start now" saves an open breast feed (side, no duration) or an open bottle
 * (no side; the ml is set when it is stopped). The Breast / Bottle tile then
 * shows a running "L 07:32" / "07:32" chip; tapping it opens the sheet in stop
 * mode.
 *
 * Pause (SDD-012): a running tile carries a one-tap Pause / Continue button, and the
 * sheet's Start now button becomes the same thing in stop mode. The server keeps
 * the pause, so every phone sees it. The clock counts active time only; the end
 * of a feed is start + active + pauses.
 *
 * Loaded before app.js; it only touches window.BT (helpers app.js exposes)
 * at call time, never at load.
 */
(function () {
  "use strict";

  var DUR_STEPS = [-10, -5, -1, 1, 5, 10];   // minus row, value, plus row
  var SHIFT_STEPS = [-60, -10, -1, 1, 10, 60];  // start-time nudges (minutes)
  var ML_STEPS = [-30, -10, 10, 30];
  var MAX_MIN = 90, WARN_MIN = 60;
  var SIDE_MEMORY_H = 6;    // older than this: don't guess the side
  var TOAST_MS = 6000;
  var CAN_RUN = { breast: true, bottle: true };   // kinds with "Start now"

  var st = null;            // the open sheet's state
  var last = null;          // /api/feed/last
  var chipTimer = null;
  var toastTimer = null;
  var discardArmed = false;
  var opener = null;        // element focused before the sheet opened

  function $(id) { return document.getElementById(id); }
  function BT() { return window.BT; }
  function clampDur(v) { return Math.max(0, Math.min(MAX_MIN * 4, Math.round(v))); }
  function store(k, v) { try { localStorage.setItem(k, String(v)); } catch (e) {} }
  function recall(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }

  function fmtClock(ms) { return BT().fmtClock(ms); }
  function mmss(ms) {
    var s = Math.max(0, Math.floor(ms / 1000));
    var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, sec = s % 60;
    var mm = (m < 10 ? "0" : "") + m + ":" + (sec < 10 ? "0" : "") + sec;
    return h ? h + ":" + mm : mm;
  }
  // Active time of a running feed so far: a paused one stands still.
  function activeMs(r) {
    var until = r.paused_at ? new Date(r.paused_at).getTime() : Date.now();
    return Math.max(0, until - new Date(r.logged_at).getTime() - (r.pause_min || 0) * 60000);
  }
  function pauseExtra(min) { return Math.round(min || 0) >= 1 ? t("feed.pauseExtra", { min: Math.round(min) }) : ""; }
  function runHint(kind, side, startMs, pause, pausedAt) {
    var v = { side: side ? sideWord(side) : "", time: fmtClock(pausedAt || startMs) };
    var s = pausedAt ? (kind === "bottle" ? t("feed.pausedSinceBottle", v) : t("feed.pausedSince", v))
      : (kind === "bottle" ? t("feed.runningSinceBottle", v) : t("feed.runningSince", v));
    return s + (pauseExtra(pause) ? " · " + pauseExtra(pause) : "");
  }
  function sideWord(s) { return s === "L" ? t("feed.sideL") : t("feed.sideR"); }
  function roundMin(ms) { return Math.round(ms / 60000) * 60000; }

  // --- stepper widget -------------------------------------------------------
  function buildStepper(el, steps, unit, onStep, onType) {
    el.textContent = "";
    var minus = document.createElement("div"); minus.className = "fs-row";
    var plus = document.createElement("div"); plus.className = "fs-row";
    var mid = document.createElement("label"); mid.className = "fs-val";
    var inp = document.createElement("input");
    inp.type = "number"; inp.inputMode = "numeric"; inp.min = "0";
    inp.setAttribute("aria-label", unit);
    var u = document.createElement("span"); u.className = "fs-unit"; u.textContent = unit;
    mid.appendChild(inp); mid.appendChild(u);
    inp.addEventListener("input", function () { onType(inp.value === "" ? null : +inp.value); });
    steps.forEach(function (d) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "fs-step";
      b.textContent = (d > 0 ? "+" : "−") + Math.abs(d);
      b.setAttribute("aria-label", (d > 0 ? "+" : "-") + Math.abs(d) + " " + unit);
      b.addEventListener("click", function () { onStep(d); });
      (d < 0 ? minus : plus).appendChild(b);
    });
    el.appendChild(minus); el.appendChild(mid); el.appendChild(plus);
    return inp;
  }

  // --- state -> view ----------------------------------------------------------
  function render() {
    if (!st) return;
    var sides = document.querySelectorAll("#fs-sheet .fs-side");
    for (var i = 0; i < sides.length; i++) {
      var on = sides[i].getAttribute("data-side") === st.side;
      sides[i].setAttribute("aria-pressed", on ? "true" : "false");
      sides[i].classList.toggle("on", on);
    }
    if (document.activeElement !== st.durInp) st.durInp.value = st.dur === null ? "" : st.dur;
    st.durInp.placeholder = "—";
    if (st.mlInp) st.mlInp.placeholder = "—";
    $("fs-warn").hidden = !(st.dur > WARN_MIN);
    if (st.mlInp && document.activeElement !== st.mlInp) st.mlInp.value = st.ml === null ? "" : st.ml;
    $("fs-start").value = BT().toLocalInput(new Date(st.startMs));
    var endMs = st.dur === null ? null : st.startMs + (st.dur + st.pause) * 60000;
    var future = endMs !== null && endMs > Date.now() + 60000;
    $("fs-ends").textContent = endMs === null ? t("feed.noLength")
      : t(future ? "feed.endsAtFuture" : "feed.endsAt", { time: fmtClock(endMs) });
    $("fs-ends").classList.toggle("warn", future);
    $("fs-pause-block").hidden = !(st.pauseTouched || Math.round(st.pause) >= 1);
    if (document.activeElement !== st.pauseInp) st.pauseInp.value = Math.round(st.pause);
    if (st.mode === "stop") {
      $("fs-hint").textContent = runHint(st.kind, st.before.side, st.startMs, st.pause, st.pausedAt);
      $("fs-startnow").textContent = st.pausedAt ? t("feed.resume") : t("feed.pause");
    } else {
      $("fs-startnow").textContent = t("feed.startNow");
    }
    // A new feed needs a side; editing an old untagged row may keep it blank.
    var ok = !!st.side || st.mode === "edit" || st.kind === "bottle";
    $("fs-save").disabled = !ok;
    $("fs-startnow").disabled = st.mode !== "stop" && !st.side && st.kind !== "bottle";
    $("fs-save").textContent = ok ? saveLabel() : t("feed.pickSide");
  }
  function saveLabel() {
    if (st.mode === "stop") return t("feed.stopSave", { min: st.dur });
    if (st.dur === null) return t("feed.save");
    return t("feed.saveMin", { min: st.dur });
  }
  function baseDur() { return st.dur !== null ? st.dur : +(recall("bt_dur_" + st.kind) || 15); }

  function setDirty() { st.dirty = true; resetDiscard(); }

  // --- open / close -----------------------------------------------------------
  function open(cfg) {
    opener = document.activeElement;
    st = cfg;
    st.dirty = false;
    st.pause = st.pause || 0;
    resetDiscard();
    var isPump = st.kind === "pump", isBottle = st.kind === "bottle";
    var TITLES = {
      breast: ["feed.titleBreast", "feed.titleEditBreast"],
      pump: ["feed.titlePump", "feed.titleEditPump"],
      bottle: ["feed.titleBottle", "feed.titleEditBottle"],
    };
    $("fs-title").textContent = t(st.mode === "stop" ? "feed.titleStop"
      : TITLES[st.kind][st.mode === "edit" ? 1 : 0]);
    // A bottle has no side; pump and bottle carry an amount in ml.
    $("fs-sheet").querySelector(".fs-sides").hidden = isBottle;
    st.durInp = buildStepper($("fs-dur"), DUR_STEPS, t("unit.min"),
      function (d) { st.dur = clampDur(baseDur() + d); st.durTouched = true; setDirty(); render(); },
      function (v) { st.dur = v === null ? null : clampDur(v); st.durTouched = true; setDirty(); render(); });
    function setPause(v) { st.pause = clampDur(v); st.pauseTouched = true; setDirty(); render(); }
    st.pauseInp = buildStepper($("fs-pause"), [-5, -1, 1, 5], t("unit.min"),
      function (d) { setPause(Math.round(st.pause) + d); }, function (v) { setPause(v || 0); });
    $("fs-ml-block").hidden = !(isPump || isBottle);
    st.mlInp = (isPump || isBottle) ? buildStepper($("fs-ml"), ML_STEPS, "ml",
      function (d) { st.ml = Math.max(0, (st.ml || 0) + d); setDirty(); render(); },
      function (v) { st.ml = v === null ? null : Math.max(0, Math.round(v)); setDirty(); render(); }) : null;
    buildShift();
    $("fs-hint").textContent = st.hint || "";
    $("fs-hint").hidden = !st.hint;
    $("fs-note").value = st.note || "";
    $("fs-startnow").hidden = !(CAN_RUN[st.kind] && (st.mode === "stop" || (st.mode === "new" && !st.backfill)));
    $("fs-delete").hidden = st.mode === "new";
    $("toast").hidden = true;   // never cover the sheet's Save button
    $("fs-backdrop").hidden = false;
    document.body.classList.add("fs-open");
    render();
    $("fs-sheet").scrollTop = 0;
    var first = st.side ? $("fs-save") : document.querySelector("#fs-sheet .fs-side");
    if (first) first.focus({ preventScroll: true });
  }
  function close() {
    st = null;
    $("fs-backdrop").hidden = true;
    document.body.classList.remove("fs-open");
    // Give focus back to the tile / row the sheet was opened from.
    if (opener && document.body.contains(opener)) opener.focus({ preventScroll: true });
    opener = null;
  }
  function resetDiscard() {
    discardArmed = false;
    $("fs-cancel").textContent = t("journal.cancel");
    $("fs-cancel").classList.remove("warn");
  }
  // Cancel / backdrop / Esc: with unsaved changes, the first press only asks.
  function tryClose() {
    if (!st) return;
    if (st.dirty && !discardArmed) {
      discardArmed = true;
      $("fs-cancel").textContent = t("feed.discard");
      $("fs-cancel").classList.add("warn");
      $("fs-cancel").focus();
      return;
    }
    close();
  }

  function buildShift() {
    var box = $("fs-shift");
    box.textContent = "";
    SHIFT_STEPS.forEach(function (d) {
      var b = document.createElement("button");
      b.type = "button"; b.className = "fs-step fs-step-sm";
      var a = Math.abs(d);
      b.textContent = (d > 0 ? "+" : "−") + (a >= 60 ? a / 60 + t("unit.h") : a + t("unit.m"));
      b.setAttribute("aria-label", t("feed.startAria") + " " + (d > 0 ? "+" : "-") + a + " " + t("unit.min"));
      b.addEventListener("click", function () {
        st.startMs = Math.min(Date.now(), st.startMs + d * 60000); setDirty(); render();
      });
      box.appendChild(b);
    });
  }

  // --- entry points -----------------------------------------------------------
  function lastHint(kind) {
    if (kind === "bottle") return null;
    var r = last && (kind === "pump" ? last.pump : last.breast);
    if (!r || !r.side) return null;
    var min = Math.round((Date.now() - new Date(r.logged_at).getTime()) / 60000);
    return { side: r.side, min: min,
             text: t("feed.lastHint", { side: sideWord(r.side), ago: BT().fmtAgo(min) }) };
  }

  // opts (backfill card): {startMs, note, backfill: true, onSaved}
  function openNew(payload, tileEl, opts) {
    opts = opts || {};
    if (tileEl) {
      tileEl.classList.add("pressed");
      setTimeout(function () { tileEl.classList.remove("pressed"); }, 150);
    }
    var kind = payload.event_type === "pump" ? "pump"
      : payload.event_subtype === "bottle" ? "bottle" : "breast";
    var running = !opts.backfill && CAN_RUN[kind] && runningOf(kind);
    if (running) { openStop(running); return; }
    var h = lastHint(kind);
    var side = null;
    if (kind === "pump") side = payload.event_subtype === "right" ? "R" : "L";
    else if (h && h.min <= SIDE_MEMORY_H * 60) side = h.side === "L" ? "R" : "L";
    var durKey = "bt_dur_" + kind;
    var dur = +(recall(durKey) || 15);
    var ml = null;
    if (kind === "pump" || kind === "bottle") {
      var lm = recall("bt_ml_" + kind);
      ml = lm !== null && lm !== "" ? +lm : (last && last[kind] && last[kind].ml) || null;
    }
    var startMs = opts.startMs ? Math.min(Date.now(), opts.startMs) : roundMin(Date.now() - dur * 60000);
    open({ mode: "new", kind: kind, side: side, dur: dur, ml: ml, startMs: startMs,
           backfill: !!opts.backfill, onSaved: opts.onSaved || null,
           hint: h ? h.text : null, note: opts.note || "" });
  }

  function openStop(r) {
    var started = new Date(r.logged_at).getTime();
    var kind = r.kind === "bottle" ? "bottle" : "breast";
    var isBottle = kind === "bottle";
    var ml = null;
    if (isBottle) {   // the amount is known at the end: offer the usual one
      ml = r.ml !== null && r.ml !== undefined ? r.ml : null;
      var lm = recall("bt_ml_bottle");
      if (ml === null && lm !== null && lm !== "") ml = +lm;
    }
    open({ mode: "stop", kind: kind, id: r.id, side: isBottle ? null : r.side,
           before: { logged_at: r.logged_at, side: isBottle ? null : r.side, duration_min: null,
                     running: true, pause_min: r.pause_min || null, paused_at: r.paused_at || null, value: isBottle ? (r.ml === undefined ? null : r.ml) : undefined,
                     value_unit: isBottle ? (r.ml !== null && r.ml !== undefined ? "ml" : null) : undefined },
           row: { event_type: "feed", event_subtype: kind, note: r.note || null,
                  logged_at: r.logged_at, side: isBottle ? null : r.side,
                  running: true, pause_min: r.pause_min || null, paused_at: r.paused_at || null },
           dur: clampDur(activeMs(r) / 60000), ml: ml,
           pause: r.pause_min || 0, pausedAt: r.paused_at || null,
           startMs: started, hint: " ",   // render() writes it: it changes with a pause
           note: "" });
  }
  function runningOf(kind) {
    var rs = (last && last.running) || [];
    for (var i = 0; i < rs.length; i++) if ((rs[i].kind || "breast") === kind) return rs[i];
    return null;
  }

  function openEdit(e) {
    if (e.event_type === "feed" && e.running && (e.duration_min === null || e.duration_min === undefined) &&
        Date.now() - new Date(e.logged_at).getTime() < 3 * 3600000) {
      openStop({ id: e.id, kind: e.event_subtype, side: e.side, logged_at: e.logged_at, note: e.note,
                 ml: e.value_unit === "ml" ? e.value : null,
                 pause_min: e.pause_min, paused_at: e.paused_at });
      return;
    }
    var started = new Date(e.logged_at).getTime();
    // Unknown length stays unknown: saving a note fix must not invent "15 min".
    var dur = e.duration_min !== null && e.duration_min !== undefined ? clampDur(e.duration_min)
      // Paused and never finished: what was fed before the pause is known.
      : e.running && e.paused_at ? clampDur(activeMs(e) / 60000) : null;
    var open3h = { running: !!e.running, pause_min: e.pause_min || null, paused_at: e.paused_at || null };
    var side = e.side || (e.event_subtype === "left" ? "L" : e.event_subtype === "right" ? "R" : null);
    open({ mode: "edit", id: e.id, pause: e.pause_min || 0,
           kind: e.event_type === "pump" ? "pump" : e.event_subtype === "bottle" ? "bottle" : "breast",
           side: side, dur: dur,
           ml: e.value_unit === "ml" && e.value !== null ? e.value : null,
           startMs: started, hint: null, note: e.note || "",
           row: { event_type: e.event_type, event_subtype: e.event_subtype, note: e.note || null,
                  logged_at: e.logged_at, side: e.side || null,
                  duration_min: e.duration_min === undefined ? null : e.duration_min,
                  value: e.value === undefined ? null : e.value, value_unit: e.value_unit || null,
                  running: open3h.running, pause_min: open3h.pause_min, paused_at: open3h.paused_at },
           before: { logged_at: e.logged_at, side: e.side || null, event_subtype: e.event_subtype || null,
                     duration_min: e.duration_min === undefined ? null : e.duration_min,
                     note: e.note || null, value: e.value === undefined ? null : e.value,
                     value_unit: e.value_unit || null,
                     running: open3h.running, pause_min: open3h.pause_min, paused_at: open3h.paused_at } });
  }

  // --- save -------------------------------------------------------------------
  function summaryText(kind, side, dur, ml) {
    var bits = [kind === "pump" ? t("journal.pump") : kind === "bottle" ? t("journal.bottleFeed")
      : t("journal.breastFeed")];
    if (side) bits.push(sideWord(side));
    if (dur !== null) bits.push(dur + " " + t("unit.min"));
    if (ml) bits.push(ml + " ml");
    return bits.join(" · ");
  }

  function save() {
    if (!st || (!st.side && st.mode !== "edit" && st.kind !== "bottle")) return;
    var s = st;
    var startIso = new Date(s.startMs).toISOString();
    var note = $("fs-note").value.trim();
    if (s.mode === "new") {   // only fresh logs teach the defaults
      if (s.dur !== null) store("bt_dur_" + s.kind, s.dur);
      if (s.kind !== "breast" && s.ml !== null) store("bt_ml_" + s.kind, s.ml);
    }
    var body = { logged_at: startIso };
    if (s.side) body.side = s.side;
    if (s.dur !== null) body.duration_min = s.dur;
    if (s.pauseTouched) body.pause_min = s.pause;   // else the server's own total stands
    // Stop mode doesn't know the running row's note: only send one if typed.
    if (s.mode !== "stop" || note) body.note = note || null;
    if (s.kind !== "breast") { body.value = s.ml; body.value_unit = s.ml !== null ? "ml" : null; }
    var req, undo;
    if (s.mode === "new") {
      body.event_type = s.kind === "pump" ? "pump" : "feed";
      body.event_subtype = s.kind === "pump" ? (s.side === "L" ? "left" : "right")
        : s.kind === "bottle" ? "bottle" : "breast";
      if (s.kind === "bottle") delete body.side;
      body.live = !s.backfill;   // a backfilled past feed never arms reminders
      req = BT().apiPost("api/event", body);
      // Undo also removes the sleep end this feed created (SDD-010).
      undo = function (row) {
        var gone = BT().apiDelete("api/event/" + row.id);
        return row.sleep_ended
          ? gone.then(function () { return BT().apiDelete("api/event/" + row.sleep_ended.id); })
          : gone;
      };
    } else {
      req = BT().apiPatch("api/event/" + s.id, body);
      var before = s.before;
      undo = function () { return BT().apiPatch("api/event/" + s.id, before); };
    }
    close();
    req.then(function (res) {
      if (s.onSaved) s.onSaved();
      toast(BT().withSleepEnded(t("feed.logged", { what: summaryText(s.kind, s.side, s.dur, s.kind !== "breast" ? s.ml : null) }), res),
            function () { return undo(res.event); });
      return BT().refresh();
    }).catch(function (err) { BT().setStatus(t("err.failedLog", { msg: err.message }), true); });
  }

  function del() {
    if (!st || st.mode === "new") return;
    var s = st;
    close();
    var snapshot = s.row;
    BT().apiDelete("api/event/" + s.id).then(function () {
      toast(t("status.deleted"), snapshot ? function () {
        return BT().apiPost("api/event", snapshot);
      } : null);
      return BT().refresh();
    }).catch(function (err) { BT().setStatus(t("err.failed", { msg: err.message }), true); });
  }

  function setPaused(id, on) {
    return BT().apiPost("api/event/" + id + (on ? "/pause" : "/resume"));
  }
  // The sheet stays open, so a typed note or amount isn't lost.
  function pauseFromSheet() {
    var s = st, btn = $("fs-startnow");
    btn.disabled = true;
    setPaused(s.id, !s.pausedAt).then(function (res) {
      var e = res.event;
      s.pausedAt = e.paused_at || null;
      if (!s.pauseTouched) s.pause = e.pause_min || 0;
      [s.before, s.row].forEach(function (x) { x.pause_min = e.pause_min || null; x.paused_at = e.paused_at || null; });
      if (!s.durTouched) s.dur = clampDur(activeMs(e) / 60000);
      if (st === s) render();
      return BT().refresh();
    }).catch(function (err) {
      if (st === s) render();
      BT().setStatus(t("err.failed", { msg: err.message }), true);
    });
  }

  function startNow() {
    if (st && st.mode === "stop") { pauseFromSheet(); return; }
    if (!st || !CAN_RUN[st.kind]) return;
    var isBottle = st.kind === "bottle";
    if (!isBottle && !st.side) return;
    var side = st.side, note = $("fs-note").value.trim();
    var body = { event_type: "feed", event_subtype: st.kind, running: true, note: note || null };
    if (isBottle) {
      if (st.ml !== null && st.ml !== undefined) { body.value = st.ml; body.value_unit = "ml"; }
    } else {
      body.side = side;
    }
    close();
    BT().apiPost("api/event", body)
      .then(function (res) {
        toast(isBottle ? t("feed.startedToastBottle") : t("feed.startedToast", { side: sideWord(side) }),
              function () { return BT().apiDelete("api/event/" + res.event.id); });
        return BT().refresh();
      })
      .catch(function (err) { BT().setStatus(t("err.failedLog", { msg: err.message }), true); });
  }

  // --- toast with undo --------------------------------------------------------
  function toast(msg, undoFn) {
    var el = $("toast");
    $("toast-msg").textContent = msg;
    var btn = $("toast-undo");
    btn.hidden = !undoFn;
    btn.onclick = function () {
      el.hidden = true;
      clearTimeout(toastTimer);
      undoFn().then(function () { BT().setStatus(t("feed.undone")); return BT().refresh(); })
        .catch(function (err) { BT().setStatus(t("err.failed", { msg: err.message }), true); });
    };
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.hidden = true; }, TOAST_MS);
  }

  // --- running chip on the Breast tile ----------------------------------------
  function paintChip() {
    for (var kind in CAN_RUN) paintChipFor(kind);
  }
  function paintChipFor(kind) {
    var tile = document.querySelector('[data-sheet="' + kind + '"]');
    if (!tile) return;
    var chip = tile.querySelector(".tile-chip");
    var r = runningOf(kind);
    paintPauseBar(tile, kind, r);
    tile.classList.toggle("paused", !!(r && r.paused_at));
    if (!r) { if (chip) chip.remove(); tile.classList.remove("running"); return; }
    if (!chip) {
      chip = document.createElement("span");
      chip.className = "tile-chip";
      tile.appendChild(chip);
    }
    tile.classList.add("running");
    var ago = mmss(activeMs(r));
    chip.textContent = (kind === "bottle" ? "🍼 " : "🤱 ") + (kind === "bottle" || !r.side ? "" : r.side + " ") + ago;
  }
  // One-tap Pause / Continue drawn on top of a running tile (a sibling in the
  // markup: a button can't sit inside the tile's own button).
  function paintPauseBar(tile, kind, r) {
    var wrap = tile.parentNode;
    var bar = wrap.querySelector(".tile-pause");
    if (!r) { if (bar) bar.remove(); return; }
    if (!bar) {
      bar = document.createElement("button");
      bar.type = "button";
      bar.className = "tile-pause";
      bar.addEventListener("click", function () {
        var cur = runningOf(kind);
        if (!cur) return;
        bar.disabled = true;
        setPaused(cur.id, !cur.paused_at).then(function (res) {
          cur.paused_at = res.event.paused_at; cur.pause_min = res.event.pause_min;
        }).catch(function (err) {
          BT().setStatus(t("err.failed", { msg: err.message }), true);
        }).then(function () { bar.disabled = false; paintChip(); return BT().refresh(); });
      });
      wrap.appendChild(bar);
    }
    var label = r.paused_at ? t("feed.resume") : t("feed.pause");
    if (bar.textContent !== label) bar.textContent = label;
    bar.classList.toggle("on", !!r.paused_at);
  }
  function onRefresh() {
    BT().apiGet("api/feed/last").then(function (d) {
      last = d;
      paintChip();
      clearInterval(chipTimer);
      if (d.running && d.running.length) chipTimer = setInterval(paintChip, 1000);
    }).catch(function () {});
  }

  // --- wiring -------------------------------------------------------------------
  function wire() {
    var sides = document.querySelectorAll("#fs-sheet .fs-side");
    for (var i = 0; i < sides.length; i++) {
      (function (b) {
        b.addEventListener("click", function () {
          st.side = b.getAttribute("data-side"); setDirty(); render();
        });
      })(sides[i]);
    }
    $("fs-save").addEventListener("click", save);
    $("fs-startnow").addEventListener("click", startNow);
    $("fs-delete").addEventListener("click", del);
    $("fs-cancel").addEventListener("click", tryClose);
    $("fs-backdrop").addEventListener("click", function (e) {
      if (e.target === $("fs-backdrop")) tryClose();
    });
    $("fs-start").addEventListener("change", function () {
      var iso = BT().localInputToIso($("fs-start").value);
      if (!iso || !st) return;
      st.startMs = Math.min(Date.now(), new Date(iso).getTime());
      setDirty(); render();
    });
    $("fs-endnow").addEventListener("click", function () {
      if (!st) return;
      // Active time up to now, or up to the pause when paused.
      var until = st.pausedAt ? new Date(st.pausedAt).getTime() : Date.now();
      st.dur = clampDur((until - st.startMs) / 60000 - st.pause); setDirty(); render();
    });
    $("fs-note").addEventListener("input", setDirty);
    document.addEventListener("keydown", function (e) {
      if (!st) return;
      if (e.key === "Escape") { e.preventDefault(); tryClose(); return; }
      if (e.key !== "Tab") return;
      // Keep focus inside the sheet.
      var f = $("fs-sheet").querySelectorAll("button:not([hidden]):not(:disabled), input, select");
      var list = Array.prototype.filter.call(f, function (x) { return x.offsetParent !== null; });
      if (!list.length) return;
      var first = list[0], lastEl = list[list.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); lastEl.focus(); }
      else if (!e.shiftKey && document.activeElement === lastEl) { e.preventDefault(); first.focus(); }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();

  window.BTFeed = {
    openNew: openNew, openEdit: openEdit, pauseExtra: pauseExtra, onRefresh: onRefresh, toast: toast,
  };
})();

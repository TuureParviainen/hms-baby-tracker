/* Stats tab: feeding / sleep / pumping patterns (day, week, month).
 *
 * Data comes from GET api/stats (app/analytics.py). The main chart is a
 * "pattern" chart: one row per day, x = 24 h starting at the chosen day-start
 * hour (06:00 by default, so a night's sleep is not cut in two). Sleep fills
 * the row, feeds are inner bars coloured by side (blue = Left, orange = Right,
 * grey hatched = untagged), pumps are diamonds, bottles are dots. Week and
 * month add per-day bars for feeding minutes and sleep hours with the average.
 * Tap any mark: its details show in the readout line (phones have no hover).
 * Crying (SDD-013) is a strip on the top edge of the row, or the whole row when it
 * is the only kind shown; hatched = the detector could not hear. Below the rows,
 * bars on the same time axis give the average crying per hour of the day.
 * Hand-built SVG like the Growth sparkline: no chart library, no CDN.
 */
(function () {
  "use strict";

  var NS = "http://www.w3.org/2000/svg";
  var C = {
    L: "#5B9BF0", R: "#F0A04B", sleep: "#6E62A8", sleepOpen: "#6E62A8", open: "#F2EFF7",
    diaper: "#C8B89A",
    untagged: "#8A8597", bottle: "#5BD6A0", pump: "#D98CE0", now: "#FFB877",
    cry: "#FF5C6C", cryOff: "#5E596C", grid: "#2E2B38", text: "#9A95A8", feedBar: "#BDB6CC",
  };
  var STEP = { day: 1, week: 7, month: 30 };

  // Which kinds the charts draw (filter chips). Stored per browser.
  var KINDS = ["breast", "bottle", "pump", "sleep", "diaper"];
  var CRY = "cry";        // its chip shows only when there is cry data
  var KIND_ICON = { breast: "🤱", bottle: "🍼", pump: "🥛", sleep: "😴", diaper: "🧷", cry: "😢" };
  var KIND_KEY = { breast: "btn.breast", bottle: "btn.bottle", pump: "journal.pump",
                   sleep: "stats.sleep", diaper: "journal.diaper", cry: "stats.cry" };
  var shown = (function () {
    var s = recall("bt_st_show"), o = {};
    KINDS.forEach(function (k) { o[k] = !s || s.split(",").indexOf(k) >= 0; });
    // Own key: a list stored before crying existed must not hide it.
    o.cry = recall("bt_st_cry") !== "0";
    return o;
  })();
  function cryOn() { return !!(data && data.has_cry && shown.cry); }
  function onlyCry() { return cryOn() && !KINDS.some(function (k) { return shown[k]; }); }
  function cryLen(m) { return m > 0 && m < 1 ? "<1 " + t("unit.min") : fmtMin(m); }
  function kindOf(it) {
    if (it.type === "sleep" || it.type === "pump" || it.type === "diaper") return it.type;
    return it.sub === "breast" ? "breast" : "bottle";   // bottle + solid share a chip
  }
  function isShown(it) { return shown[kindOf(it)]; }

  var view = recall("bt_st_view") || "day";
  var startHour = +(recall("bt_st_hour") || 6);
  var anchor = null;      // "YYYY-MM-DD" of the last day shown; null = today
  // Custom window (view "custom"): inclusive from/to dates, max 92 days.
  var custom = { from: recall("bt_st_from"), to: recall("bt_st_to") };
  function nDays() { return data ? data.days.length : (STEP[view] || 7); }
  function dayDiff(a, b) {
    var pa = a.split("-"), pb = b.split("-");
    return Math.round((Date.UTC(+pb[0], +pb[1] - 1, +pb[2]) - Date.UTC(+pa[0], +pa[1] - 1, +pa[2])) / 86400000);
  }
  var data = null;
  var marks = [];

  function $(id) { return document.getElementById(id); }
  function BT() { return window.BT; }
  function store(k, v) { try { localStorage.setItem(k, String(v)); } catch (e) {} }
  function recall(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function loc() { return (window.I18N && I18N.locale) || "en"; }
  function h12() { return BT().timeFmt() === "12h"; }

  function el(tag, attrs, parent) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(n);
    return n;
  }
  function fmtClock(ms) { return BT().fmtClock(ms); }
  function fmtDay(iso, long) {
    var p = iso.split("-");
    var d = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2], 12));
    try {
      return new Intl.DateTimeFormat(loc(), long
        ? { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }
        : { weekday: "short", day: "numeric", timeZone: "UTC" }).format(d);
    } catch (e) { return iso; }
  }
  function fmtMin(m) {
    if (m === null || m === undefined) return "—";
    m = Math.round(m);
    if (m < 60) return m + " " + t("unit.min");
    var h = Math.floor(m / 60), r = m % 60;
    return h + t("unit.h") + (r ? " " + (r < 10 ? "0" : "") + r + t("unit.m") : "");
  }
  function hourLabel(h) {
    if (!h12()) return (h < 10 ? "0" : "") + h;
    try {
      return new Intl.DateTimeFormat(loc(), { hour: "numeric", hour12: true, timeZone: "UTC" })
        .format(new Date(Date.UTC(2026, 0, 1, h))).replace(/\s/g, "");
    } catch (e) { return String(h % 12 === 0 ? 12 : h % 12); }
  }
  function weekday(iso) {
    var p = iso.split("-");
    try {
      return new Intl.DateTimeFormat(loc(), { weekday: "short", timeZone: "UTC" })
        .format(new Date(Date.UTC(+p[0], +p[1] - 1, +p[2], 12)));
    } catch (e) { return iso.slice(8); }
  }
  function num(v) {
    try { return new Intl.NumberFormat(loc(), { maximumFractionDigits: 1 }).format(v); }
    catch (e) { return String(Math.round(v * 10) / 10); }
  }
  // Local wall-clock hour (fractional) of an instant in the add-on's timezone,
  // so the day clock stays right on 23 h / 25 h DST days.
  var hourFmt = null;
  function localHour(ms) {
    try {
      if (!hourFmt) hourFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit",
        hour12: false, timeZone: BT().tz() || undefined });
      var p = hourFmt.format(new Date(ms)).split(":");
      return (+p[0] % 24) + (+p[1]) / 60;
    } catch (e) { var dd = new Date(ms); return dd.getHours() + dd.getMinutes() / 60; }
  }
  function addDays(iso, n) {
    var p = iso.split("-");
    var d = new Date(Date.UTC(+p[0], +p[1] - 1, +p[2] + n, 12));
    return d.toISOString().slice(0, 10);
  }
  function sideWord(s) { return s === "L" ? t("feed.sideL") : s === "R" ? t("feed.sideR") : ""; }

  // --- load -------------------------------------------------------------------
  var reqSeq = 0;
  function load() {
    if (!BT()) return;
    var my = ++reqSeq;
    var q = "api/stats?view=" + view + "&start_hour=" + startHour;
    if (view === "custom") {
      if (!custom.from || !custom.to) {
        var end = todayIso || new Date().toISOString().slice(0, 10);
        custom.to = end; custom.from = addDays(end, -13);
      }
      q += "&start=" + custom.from + "&end=" + custom.to;
    } else if (anchor) {
      q += "&date=" + anchor;
    }
    BT().apiGet(q).then(function (d) {
      if (my !== reqSeq) return;   // a newer view/date was asked for meanwhile
      data = d;
      if (d.today) todayIso = d.today;
      if (!anchor) data._today = d.date;
      render();
    }).catch(function (err) {
      BT().setStatus(t("err.failed", { msg: err.message }), true);
    });
  }
  var todayIso = null;
  function onRefresh() { if (!anchor) load(); }

  // --- render -----------------------------------------------------------------
  function render() {
    if (!data) return;
    $("st-custom").hidden = view !== "custom";
    if (view === "custom") { $("st-from").value = custom.from; $("st-to").value = custom.to; }
    $("st-date").value = data.date;
    if (todayIso) { $("st-date").max = todayIso; $("st-from").max = todayIso; $("st-to").max = todayIso; }
    var segs = document.querySelectorAll(".st-views .seg-btn");
    for (var i = 0; i < segs.length; i++) {
      var on = segs[i].getAttribute("data-view") === view;
      segs[i].classList.toggle("on", on);
      segs[i].setAttribute("aria-pressed", on ? "true" : "false");
    }
    var days = data.days;
    $("st-range").textContent = days.length === 1 ? fmtDay(days[0].date, true)
      : fmtDay(days[0].date, true) + " – " + fmtDay(days[days.length - 1].date, true);
    $("st-next").disabled = view === "custom" ? !!(todayIso && custom.to >= todayIso)
      : (!anchor || (todayIso && anchor >= todayIso));
    $("st-start-hour").value = String(startHour);
    renderKpis();
    renderFilters();
    if (view === "day") renderClock(); else renderPattern();
    renderCryHours();
    renderLegend();
    $("st-bars-wrap").hidden = view === "day";
    if (view !== "day") renderBars();
    $("st-readout").textContent = t("stats.tapHint");
  }

  function tile(box, label, value, sub, cls) {
    var d = document.createElement("div");
    d.className = "st-kpi" + (cls ? " " + cls : "");
    var v = document.createElement("div"); v.className = "st-kpi-v"; v.textContent = value;
    var l = document.createElement("div"); l.className = "st-kpi-l"; l.textContent = label;
    d.appendChild(v); d.appendChild(l);
    if (sub) { var s = document.createElement("div"); s.className = "st-kpi-s"; s.textContent = sub; d.appendChild(s); }
    box.appendChild(d);
  }

  function renderKpis() {
    var box = $("st-kpis");
    box.textContent = "";
    var single = view === "day";
    var k = single ? data.days[0].kpi : data.avg;
    var note = single ? (data.days[0].partial ? t("stats.soFar") : "") :
      t("stats.avgOver", { n: data.avg_days }, data.avg_days);
    if (!k || (!single && !data.avg_days)) {
      var p = document.createElement("div"); p.className = "st-empty";
      p.textContent = t("stats.noData"); box.appendChild(p); return;
    }
    var lr = (k.L_min || 0) + (k.R_min || 0);
    tile(box, t("stats.feeds"), num(k.feeds), note);
    tile(box, t("stats.fedTime"), fmtMin(k.feed_min));
    tile(box, t("stats.leftRight"), lr ? Math.round(100 * k.L_min / lr) + " / " + Math.round(100 * k.R_min / lr) + " %" : "—",
         lr ? fmtMin(k.L_min) + " · " + fmtMin(k.R_min) : "");
    tile(box, t("stats.sleep"), fmtMin(k.sleep_min));
    var untag = data.days.reduce(function (a, d) { return a + (d.kpi.untagged_feeds || 0); }, 0);
    tile(box, t("stats.longestSleep"), fmtMin(k.longest_sleep_min));
    if (single) {
      tile(box, t("stats.pumps"), String(k.pumps), k.pump_ml ? Math.round(k.pump_ml) + " ml" : "");
      if (k.longest_feed_gap_min !== null) tile(box, t("stats.longestGap"), fmtMin(k.longest_feed_gap_min));

    } else {
      tile(box, t("stats.pumps"), num(k.pumps), k.pump_ml ? Math.round(k.pump_ml) + " ml" : "");
    }
    if (data.has_cry) tile(box, t("stats.cry"), cryLen(k.cry_min),
      k.cries === null || k.cries === undefined ? "" : t("stats.cries", { n: num(k.cries) }, k.cries));
    if (untag) tile(box, t("stats.untagged"), String(untag), t("stats.untaggedHint"), "warn");
  }

  // --- pattern chart ------------------------------------------------------------
  function hatch(svg, id, color) {
    var defs = svg.querySelector("defs") || el("defs", {}, svg);
    var p = el("pattern", { id: id, width: 5, height: 5, patternUnits: "userSpaceOnUse",
                            patternTransform: "rotate(45)" }, defs);
    el("rect", { width: 5, height: 5, fill: "transparent" }, p);
    el("line", { x1: 0, y1: 0, x2: 0, y2: 5, stroke: color, "stroke-width": 2 }, p);
  }

  function renderPattern() {
    var box = $("st-pattern");
    box.textContent = "";
    marks = [];
    var days = data.days;
    var W = 360, LBL = view === "day" ? 4 : 50, X0 = LBL, X1 = W - 4, AX = 18;
    var few = days.length <= 10;   // week-like: roomy rows, every day labelled
    var rowH = view === "day" ? 64 : few ? 26 : days.length <= 45 ? 12 : 7;
    var gap = few ? 4 : days.length <= 45 ? 2 : 1;
    var H = AX + days.length * (rowH + gap);
    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, class: "st-svg", role: "img" });
    el("title", {}, svg).textContent = t("stats.patternTitle");
    hatch(svg, "st-h-untag", C.untagged);
    hatch(svg, "st-h-nodata", "#2A2733");
    hatch(svg, "st-h-cryoff", C.cryOff);
    // Hour axis
    var stepH = few ? 3 : 6;
    for (var h = 0; h <= 24; h += stepH) {
      var x = X0 + (X1 - X0) * h / 24;
      el("line", { x1: x, x2: x, y1: AX - 3, y2: H, stroke: C.grid, "stroke-width": 1 }, svg);
      if (h < 24) {
        var tx = el("text", { x: x + 2, y: 11, fill: C.text, "font-size": 11 }, svg);
        tx.textContent = hourLabel((startHour + h) % 24);
      }
    }
    days.forEach(function (d, i) {
      var y = AX + i * (rowH + gap);
      var span = d.end_ms - d.start_ms;
      var X = function (ms) { return X0 + (X1 - X0) * (ms - d.start_ms) / span; };
      if (LBL > 10 && (few || i % 7 === (days.length - 1) % 7)) {
        var lt = el("text", { x: 0, y: y + Math.min(rowH, 16) - 3, fill: C.text, "font-size": 10.5 }, svg);
        lt.textContent = fmtDay(d.date, false);
        lt.setAttribute("data-day", d.date);
        lt.style.cursor = "pointer";
      }
      if (d.future) return;
      el("rect", { x: X0, y: y, width: X1 - X0, height: rowH, rx: 3,
                   fill: d.has_data ? "#1A1822" : "url(#st-h-nodata)" }, svg);
      var clip = function (a, b) { return [Math.max(a, d.start_ms), Math.min(b, d.end_ms)]; };
      // sleep first (background band)
      data.intervals.forEach(function (it) {
        if (it.type !== "sleep" || !shown.sleep) return;
        var c = clip(it.start_ms, it.end_ms);
        if (c[1] <= c[0]) return;
        var r = el("rect", { x: X(c[0]), y: y, width: Math.max(1, X(c[1]) - X(c[0])), height: rowH,
                             fill: it.open ? C.sleepOpen : C.sleep, rx: 2 }, svg);
        if (it.open) { r.setAttribute("stroke", C.open); r.setAttribute("stroke-dasharray", "3 2"); }
        addMark(r, it);
      });
      var inner = Math.max(4, Math.round(rowH * 0.55)), iy = y + (rowH - inner) / 2;
      data.intervals.forEach(function (it) {
        if (it.type === "sleep" || !isShown(it)) return;
        var c = clip(it.start_ms, it.end_ms);
        if (c[1] <= c[0]) return;
        var x0 = X(c[0]), w = Math.max(2, X(c[1]) - x0);
        if (it.type === "pump") {
          var py = y + rowH - Math.max(3, rowH * 0.18);
          var line = el("rect", { x: x0, y: py, width: w, height: Math.max(2, rowH * 0.14), fill: C.pump, rx: 1 }, svg);
          addMark(line, it);
          diamond(svg, x0, y + rowH / 2, Math.min(5, rowH / 3), it);
          return;
        }
        var fill = it.sub === "bottle" ? C.bottle : it.untagged ? "url(#st-h-untag)" : (C[it.side] || C.untagged);
        var r = el("rect", { x: x0, y: iy, width: w, height: inner, fill: fill, rx: 2 }, svg);
        if (it.open) { r.setAttribute("stroke", C.open); r.setAttribute("stroke-dasharray", "3 2"); }
        addMark(r, it);
        if (w > 14 && inner >= 10 && it.side) {
          var lt2 = el("text", { x: x0 + w / 2, y: iy + inner / 2 + 4, fill: "#14131A", "font-size": 10,
                                 "font-weight": 700, "text-anchor": "middle" }, svg);
          lt2.textContent = it.side;
          lt2.style.pointerEvents = "none";
        }
      });
      data.points.forEach(function (it) {
        if (it.start_ms < d.start_ms || it.start_ms >= d.end_ms || !isShown(it)) return;
        var x = X(it.start_ms);
        if (it.type === "feed" && it.sub === "breast") {
          addMark(el("rect", { x: x - 1.5, y: iy, width: 3, height: inner, fill: C.untagged }, svg), it);
        } else if (it.type === "feed") {
          addMark(el("circle", { cx: x, cy: y + rowH / 2, r: Math.min(4, rowH / 3), fill: C.bottle }, svg), it);
        } else if (it.type === "pump") {
          diamond(svg, x, y + rowH / 2, Math.min(5, rowH / 3), it);
        } else if (it.type === "diaper") {
          var dh = Math.max(2, Math.round(rowH * 0.25));
          addMark(el("rect", { x: x - 1, y: y + rowH - dh, width: 2, height: dh, fill: C.diaper }, svg), it);
        }
      });
      if (cryOn()) {
        var ch = onlyCry() ? rowH : Math.max(3, Math.round(rowH * 0.23));
        crySpans(d).forEach(function (s) {
          addMark(el("rect", { x: X(s.a), y: y, width: Math.max(s.off ? 1 : 2, X(s.b) - X(s.a)), height: ch,
                               fill: s.off ? "url(#st-h-cryoff)" : C.cry, rx: s.off ? 0 : 1 }, svg), s.it);
        });
      }
      if (d.partial && data.now_ms >= d.start_ms && data.now_ms < d.end_ms) {
        var nx = X(data.now_ms);
        el("line", { x1: nx, x2: nx, y1: y - 2, y2: y + rowH + 2, stroke: C.now, "stroke-width": 1.5 }, svg);
      }
      // Dense rows: marks are too thin to hit, so the whole row opens that day.
      if (!few) {
        var hit = el("rect", { x: 0, y: y - gap / 2, width: W, height: rowH + gap, fill: "transparent",
                               "data-day": d.date }, svg);
        hit.style.cursor = "pointer";
      }
    });
    svg.addEventListener("click", function (e) {
      var day = e.target.getAttribute && e.target.getAttribute("data-day");
      if (day) { openDay(day); return; }
      var i = e.target.getAttribute && e.target.getAttribute("data-m");
      if (i !== null && i !== undefined && marks[+i]) showMark(marks[+i]);
    });
    box.appendChild(svg);
    $("st-summary").textContent = summaryText();
  }
  // Detector-off stretches and crying spells of one day, clipped to it.
  function crySpans(d) {
    var out = [];
    [data.cry_gaps, data.cry].forEach(function (list, i) {
      list.forEach(function (it) {
        var a = Math.max(it.start_ms, d.start_ms), b = Math.min(it.end_ms, d.end_ms);
        if (b > a) out.push({ a: a, b: b, off: !i, it: i ? it : { type: "cry_off", start_ms: a, end_ms: b } });
      });
    });
    return out;
  }

  // Average crying per hour of the day, on the same time axis as the rows above.
  function renderCryHours() {
    var box = $("st-cryhours");
    box.textContent = "";
    if (view === "day" || !cryOn()) return;
    var W = 360, H = 78, X0 = 50, X1 = W - 4, top = 20, bot = H - 14;
    var v = data.cry_hours, max = Math.max.apply(null, v.concat([0.5])), bw = (X1 - X0) / 24;
    var svg = el("svg", { viewBox: "0 0 " + W + " " + H, class: "st-svg", role: "img" });
    el("title", {}, svg).textContent = t("stats.cryByHour");
    el("text", { x: X0, y: 11, fill: C.text, "font-size": 11 }, svg).textContent = t("stats.cryByHour");
    el("text", { x: X0 - 4, y: top + 7, fill: C.text, "font-size": 9, "text-anchor": "end" }, svg)
      .textContent = num(max) + " " + t("unit.min");
    el("line", { x1: X0, x2: X1, y1: top, y2: top, stroke: C.grid, "stroke-width": 1 }, svg);
    el("line", { x1: X0, x2: X1, y1: bot, y2: bot, stroke: C.grid, "stroke-width": 1 }, svg);
    v.forEach(function (m, i) {
      var h = (startHour + i) % 24, hgt = m ? Math.max(1.5, (bot - top) * m / max) : 0;
      if (hgt) el("rect", { x: X0 + i * bw + 1, y: bot - hgt, width: bw - 2, height: hgt, rx: 2, fill: C.cry }, svg);
      if (i % 3 === 0) el("text", { x: X0 + i * bw + 2, y: H - 2, fill: C.text, "font-size": 10 }, svg)
        .textContent = hourLabel(h);
      var hit = el("rect", { x: X0 + i * bw, y: top, width: bw, height: bot - top, fill: "transparent" }, svg);
      hit.style.cursor = "pointer";
      hit.addEventListener("click", function () {
        $("st-readout").textContent = "😢 " + hourLabel(h) + "–" + hourLabel((h + 1) % 24) + " · " +
          (m === null ? t("stats.cryOff") : t("stats.avg") + " " + num(m) + " " + t("unit.min"));
      });
    });
    box.appendChild(svg);
  }

  // --- filter chips -------------------------------------------------------------
  function renderFilters() {
    var box = $("st-filters");
    box.textContent = "";
    KINDS.concat(data.has_cry ? [CRY] : []).forEach(function (k) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "st-filter" + (shown[k] ? " on" : "");
      b.setAttribute("aria-pressed", shown[k] ? "true" : "false");
      b.textContent = KIND_ICON[k] + " " + t(KIND_KEY[k]);
      b.addEventListener("click", function () {
        shown[k] = !shown[k];
        if (k === CRY) store("bt_st_cry", shown.cry ? "1" : "0");
        else store("bt_st_show", KINDS.filter(function (x) { return shown[x]; }).join(","));
        render();
      });
      box.appendChild(b);
    });
  }

  // --- day view: 24 h clock ---------------------------------------------------------
  // Midnight at the top, clockwise. Outer ring = sleep, middle ring = feeds
  // (arcs coloured by side, dots for bottles), inner ring = pumps, innermost
  // ticks = diapers. The centre shows fed time and sleep for the day.
  function renderClock() {
    var box = $("st-pattern");
    box.textContent = "";
    marks = [];
    var d = data.days[0];
    var S = 372, cx = S / 2, cy = S / 2;
    var svg = el("svg", { viewBox: "0 0 " + S + " " + S, class: "st-svg st-clock", role: "img" });
    el("title", {}, svg).textContent = t("stats.patternTitle");
    hatch(svg, "st-h-untag", C.untagged);
    function ang(ms) { return localHour(ms) / 24 * 2 * Math.PI; }
    function pt(a, r) { return [cx + r * Math.sin(a), cy - r * Math.cos(a)]; }
    function arc(a0, a1, r0, r1) {
      if (a1 - a0 < 0.012) a1 = a0 + 0.012;
      if (a1 - a0 >= 2 * Math.PI) a1 = a0 + 2 * Math.PI - 0.0001;
      var big = (a1 - a0) > Math.PI ? 1 : 0;
      var p0 = pt(a0, r1), p1 = pt(a1, r1), p2 = pt(a1, r0), p3 = pt(a0, r0);
      return "M" + p0 + " A" + r1 + " " + r1 + " 0 " + big + " 1 " + p1 +
        " L" + p2 + " A" + r0 + " " + r0 + " 0 " + big + " 0 " + p3 + " Z";
    }
    function seg(ms0, ms1) {
      var a0 = ang(ms0), a1 = a0 + (ms1 - ms0) / 3600000 / 24 * 2 * Math.PI;
      return [a0, a1];
    }
    var R = { sleep: [128, 150], feed: [96, 122], pump: [78, 90], diaper: [66, 72] };
    // rings + hour ticks
    [R.sleep, R.feed, R.pump].forEach(function (r) {
      el("circle", { cx: cx, cy: cy, r: (r[0] + r[1]) / 2, fill: "none", stroke: "#1F1D27",
                     "stroke-width": r[1] - r[0] }, svg);
    });
    for (var h = 0; h < 24; h++) {
      var a = h / 24 * 2 * Math.PI, major = h % 3 === 0;
      var p1 = pt(a, 153), p2 = pt(a, major ? 160 : 156);
      el("line", { x1: p1[0], y1: p1[1], x2: p2[0], y2: p2[1], stroke: C.text, "stroke-width": 1 }, svg);
      if (major) {
        var lp = pt(a, 172);
        var tx = el("text", { x: lp[0], y: lp[1] + 3, fill: C.text, "font-size": 10, "text-anchor": "middle" }, svg);
        tx.textContent = hourLabel(h);
      }
    }
    var clip = function (a0, b0) { return [Math.max(a0, d.start_ms), Math.min(b0, d.end_ms)]; };
    data.intervals.forEach(function (it) {
      if (!isShown(it)) return;
      var c = clip(it.start_ms, it.end_ms);
      if (c[1] <= c[0]) return;
      var s = seg(c[0], c[1]), r, fill;
      if (it.type === "sleep") { r = R.sleep; fill = it.open ? C.sleepOpen : C.sleep; }
      else if (it.type === "pump") { r = R.pump; fill = C.pump; }
      else { r = R.feed; fill = it.sub === "bottle" ? C.bottle : it.untagged ? "url(#st-h-untag)" : (C[it.side] || C.untagged); }
      var p = el("path", { d: arc(s[0], s[1], r[0], r[1]), fill: fill }, svg);
      if (it.open) { p.setAttribute("stroke", C.open); p.setAttribute("stroke-dasharray", "3 2"); }
      addMark(p, it);
    });
    data.points.forEach(function (it) {
      if (it.start_ms < d.start_ms || it.start_ms >= d.end_ms || !isShown(it)) return;
      var a = ang(it.start_ms);
      if (it.type === "diaper") {
        var q1 = pt(a, R.diaper[0]), q2 = pt(a, R.diaper[1]);
        addMark(el("line", { x1: q1[0], y1: q1[1], x2: q2[0], y2: q2[1], stroke: "#C8B89A",
                             "stroke-width": 3, "stroke-linecap": "round" }, svg), it);
      } else if (it.type === "pump") {
        var pp = pt(a, (R.pump[0] + R.pump[1]) / 2);
        diamond(svg, pp[0], pp[1], 5, it);
      } else if (it.sub === "breast") {
        addMark(el("path", { d: arc(a, a + 0.02, R.feed[0], R.feed[1]), fill: C.untagged }, svg), it);
      } else {
        var bp = pt(a, (R.feed[0] + R.feed[1]) / 2);
        addMark(el("circle", { cx: bp[0], cy: bp[1], r: 5, fill: C.bottle }, svg), it);
      }
    });
    if (cryOn()) {
      hatch(svg, "st-h-cryoff", C.cryOff);
      crySpans(d).forEach(function (s) {
        var q = seg(s.a, s.b);
        addMark(el("path", { d: arc(q[0], Math.max(q[1], q[0] + 0.02), 144, 152),
                             fill: s.off ? "url(#st-h-cryoff)" : C.cry }, svg), s.it);
      });
    }
    if (d.partial && data.now_ms >= d.start_ms && data.now_ms < d.end_ms) {
      var fs = seg(data.now_ms, d.end_ms);
      el("path", { d: arc(fs[0], fs[1], 62, 152), fill: "#0F0E14", opacity: 0.6 }, svg);
      var na = ang(data.now_ms), n1 = pt(na, 60), n2 = pt(na, 152);
      el("line", { x1: n1[0], y1: n1[1], x2: n2[0], y2: n2[1], stroke: C.now, "stroke-width": 1.5 }, svg);
    }
    if (startHour !== 0) {   // the seam where this day's window begins/ends
      var sa = startHour / 24 * 2 * Math.PI, s1 = pt(sa, 60), s2 = pt(sa, 152);
      el("line", { x1: s1[0], y1: s1[1], x2: s2[0], y2: s2[1], stroke: C.text,
                   "stroke-width": 1, "stroke-dasharray": "2 3" }, svg);
    }
    var k = d.kpi;
    var c1 = el("text", { x: cx, y: cy - 6, fill: "#F2EFF7", "font-size": 20, "font-weight": 800,
                          "text-anchor": "middle" }, svg);
    c1.textContent = fmtMin(k.feed_min);
    var c2 = el("text", { x: cx, y: cy + 10, fill: C.text, "font-size": 10, "text-anchor": "middle" }, svg);
    c2.textContent = t("stats.fedTime");
    var c3 = el("text", { x: cx, y: cy + 28, fill: "#A9A0D8", "font-size": 12, "text-anchor": "middle" }, svg);
    c3.textContent = "😴 " + fmtMin(k.sleep_min);
    svg.addEventListener("click", function (e) {
      var i = e.target.getAttribute && e.target.getAttribute("data-m");
      if (i !== null && i !== undefined && marks[+i]) showMark(marks[+i]);
    });
    box.appendChild(svg);
    $("st-summary").textContent = summaryText();
  }

  function diamond(svg, x, y, r, it) {
    addMark(el("path", { d: "M" + x + " " + (y - r) + " L" + (x + r) + " " + y + " L" + x + " " + (y + r) +
                         " L" + (x - r) + " " + y + " Z", fill: C.pump }, svg), it);
  }
  function addMark(node, it) {
    node.setAttribute("data-m", marks.length);
    node.style.cursor = "pointer";
    marks.push(it);
  }
  function showMark(it) {
    if (it.type === "cry" || it.type === "cry_off") {
      var span = fmtClock(it.start_ms) + "–" + fmtClock(it.end_ms);
      $("st-readout").textContent = it.type === "cry_off" ? t("stats.cryOff") + " " + span
        : "😢 " + span + " · " + t("stats.cries", { n: it.n }, it.n) + " · " + cryLen(it.cry_min);
      return;
    }
    var s = fmtClock(it.start_ms), txt;
    var range = it.end_ms ? s + "–" + (it.open && !it.paused ? t("stats.now") : fmtClock(it.end_ms)) : s;
    var len = it.end_ms ? fmtMin(it.active_min !== undefined ? it.active_min : (it.end_ms - it.start_ms) / 60000) : "";
    var extra = window.BTFeed.pauseExtra(it.pause_min);
    if (len && extra) len += " (" + extra + ")";
    if (it.type === "sleep") txt = "😴 " + t("stats.sleep") + " " + range + " · " + len;
    else if (it.type === "pump") txt = "🥛 " + t("journal.pump") + " " + range + (sideWord(it.side) ? " · " + sideWord(it.side) : "") +
      (len ? " · " + len : "") + (it.ml ? " · " + Math.round(it.ml) + " ml" : "");
    else if (it.type === "feed" && it.sub === "breast")
      txt = "🤱 " + range + " · " + (it.side ? sideWord(it.side) : t("stats.noSide")) +
        (it.end_ms ? " · " + len : " · " + t("stats.noLength"));
    else if (it.type === "feed") txt = (it.sub === "solid" ? "🍎 " : "🍼 ") + range + (len ? " · " + len : "") +
      (it.ml ? " · " + Math.round(it.ml) + " ml" : "");
    else txt = "🧷 " + s;
    $("st-readout").textContent = txt;
  }

  function openDay(iso) {
    view = "day"; store("bt_st_view", view);
    anchor = (todayIso && iso >= todayIso) ? null : iso;
    load();
  }

  function renderLegend() {
    var box = $("st-legend");
    box.textContent = "";
    [["sleep", t("stats.sleep"), "sleep"], ["L", t("feed.sideL"), "breast"], ["R", t("feed.sideR"), "breast"],
     ["untagged", t("stats.untagged"), "breast"], ["bottle", t("btn.bottle"), "bottle"],
     ["pump", t("journal.pump"), "pump"], ["diaper", t("journal.diaper"), "diaper"],
     ["cry", t("stats.cry"), "cry"], ["cryOff", t("stats.cryOff"), "cry"]]
      .forEach(function (x) {
        if (!shown[x[2]] || (x[2] === "cry" && !data.has_cry)) return;
        if (x[0] === "cryOff" && !data.cry_gaps.length) return;
        var s = document.createElement("span"); s.className = "st-key";
        var sw = document.createElement("i"); sw.className = "st-sw st-sw-" + x[0];
        sw.style.background = x[0] === "untagged" || x[0] === "cryOff"
          ? "repeating-linear-gradient(45deg," + C[x[0]] + " 0 2px,transparent 2px 4px)" : C[x[0]];
        s.appendChild(sw); s.appendChild(document.createTextNode(x[1]));
        box.appendChild(s);
      });
  }

  // --- per-day bars (week / month) -----------------------------------------------
  function renderBars() {
    var box = $("st-bars");
    box.textContent = "";
    var days = data.days.filter(function (d) { return !d.future; });
    [["feed_min", t("stats.fedPerDay"), C.feedBar, function (v) { return fmtMin(v); }],
     ["sleep_min", t("stats.sleepPerDay"), C.sleepOpen, function (v) { return fmtMin(v); }]]
      .concat(cryOn() ? [["cry_min", t("stats.cryPerDay"), C.cry, cryLen]] : [])
      .forEach(function (spec) {
        var key = spec[0];
        var W = 360, H = 86, X0 = 4, X1 = W - 4, top = 14, bot = H - 14;
        var vals = days.map(function (d) { return d.has_data || key === "cry_min" ? d.kpi[key] : null; });
        var max = Math.max.apply(null, vals.map(function (v) { return v || 0; }).concat([1]));
        var svg = el("svg", { viewBox: "0 0 " + W + " " + H, class: "st-svg st-bars", role: "img" });
        el("title", {}, svg).textContent = spec[1];
        var head = el("text", { x: 4, y: 11, fill: C.text, "font-size": 11 }, svg);
        var avg = data.avg && data.avg[key];
        head.textContent = spec[1] + (avg !== undefined ? " · " + t("stats.avg") + " " + spec[3](avg) : "");
        var bw = (X1 - X0) / days.length;
        days.forEach(function (d, i) {
          var v = vals[i];
          var x = X0 + i * bw + bw * 0.15, w = bw * 0.7;
          if (v === null) {
            el("rect", { x: x, y: bot - 2, width: w, height: 2, fill: C.grid }, svg);
          } else {
            var hgt = (bot - top) * v / max;
            var r = el("rect", { x: x, y: bot - hgt, width: w, height: Math.max(1, hgt), rx: 2,
                                 fill: spec[2], opacity: d.partial ? 0.45 : 0.9 }, svg);
            r.setAttribute("data-m", marks.length);
            r.style.cursor = "pointer";
            marks.push({ type: "_bar", label: fmtDay(d.date, true) + " · " + spec[1] + ": " + spec[3](v) +
                         (d.partial ? " (" + t("stats.soFar") + ")" : "") });
          }
          var fewBars = days.length <= 10;
          if (fewBars || i % 7 === (days.length - 1) % 7) {
            var lt = el("text", { x: X0 + i * bw + bw / 2, y: H - 2, fill: C.text, "font-size": 10,
                                  "text-anchor": "middle" }, svg);
            lt.textContent = fewBars ? weekday(d.date) : d.date.slice(8);
          }
        });
        if (avg) {
          var ay = bot - (bot - top) * avg / max;
          el("line", { x1: X0, x2: X1, y1: ay, y2: ay, stroke: C.text, "stroke-dasharray": "4 3",
                       "stroke-width": 1 }, svg);
        }
        svg.addEventListener("click", function (e) {
          var i = e.target.getAttribute && e.target.getAttribute("data-m");
          var m = i !== null && i !== undefined ? marks[+i] : null;
          if (m && m.type === "_bar") $("st-readout").textContent = m.label;
        });
        box.appendChild(svg);
      });
  }

  function summaryText() {
    var k = view === "day" ? data.days[0].kpi : data.avg;
    if (!k || !k.feeds) return t("stats.noData");
    return t("stats.srSummary", { feeds: k.feeds, fed: fmtMin(k.feed_min), sleep: fmtMin(k.sleep_min) });
  }

  // --- old-note backfill ------------------------------------------------------------
  var previewIds = [];
  function backfill(apply) {
    var box = $("st-backfill-box");
    box.hidden = false;
    box.textContent = t("stats.backfillLoading");
    BT().apiPost("api/backfill/notes" + (apply ? "?apply=true" : ""),
                 apply ? { ids: previewIds } : {}).then(function (r) {
      box.textContent = "";
      var p = document.createElement("p");
      p.textContent = apply ? t("stats.backfillDone", { n: r.applied })
        : t("stats.backfillPreview", { n: r.fillable, flagged: r.flagged });
      box.appendChild(p);
      if (!apply) {
        previewIds = r.candidates.filter(function (c) { return c.fill && Object.keys(c.fill).length; })
          .map(function (c) { return c.id; });
        var ul = document.createElement("ul");
        r.candidates.slice(0, 12).forEach(function (c) {
          var li = document.createElement("li");
          var fill = [];
          if (c.fill.side) fill.push(sideWord(c.fill.side));
          if (c.fill.duration_min !== undefined) fill.push(c.fill.duration_min + " " + t("unit.min"));
          li.textContent = c.note + " → " + (c.flag ? "⚠ " + c.flag : fill.join(" · "));
          if (c.flag) li.className = "flag";
          ul.appendChild(li);
        });
        box.appendChild(ul);
        if (r.fillable) {
          var b = document.createElement("button");
          b.type = "button"; b.className = "btn-save";
          b.textContent = t("stats.backfillApply", { n: r.fillable });
          b.addEventListener("click", function () { backfill(true); });
          box.appendChild(b);
        }
      } else {
        load();
        BT().refresh();
      }
    }).catch(function (err) { box.textContent = t("err.failed", { msg: err.message }); });
  }

  // --- wiring -----------------------------------------------------------------------
  function wire() {
    var segs = document.querySelectorAll(".st-views .seg-btn");
    for (var i = 0; i < segs.length; i++) {
      (function (b) {
        b.addEventListener("click", function () {
          view = b.getAttribute("data-view"); store("bt_st_view", view); load();
        });
      })(segs[i]);
    }
    $("st-prev").addEventListener("click", function () {
      if (view === "custom") { shiftCustom(-nDays()); return; }
      anchor = addDays(anchor || todayIso || data.date, -STEP[view]); load();
    });
    $("st-next").addEventListener("click", function () {
      if (view === "custom") { shiftCustom(nDays()); return; }
      if (!anchor) return;
      var n = addDays(anchor, STEP[view]);
      anchor = (todayIso && n >= todayIso) ? null : n;
      load();
    });
    $("st-start-hour").addEventListener("change", function () {
      startHour = +$("st-start-hour").value; store("bt_st_hour", startHour); anchor = null; load();
    });
    $("st-backfill").addEventListener("click", function () { backfill(false); });
    // Jump to a date: it becomes the last day shown (custom keeps its length).
    window.BTTime.openOnClick($("st-date"));
    $("st-date").addEventListener("change", function () {
      var v = $("st-date").value;
      if (!v) return;
      if (todayIso && v > todayIso) v = todayIso;
      if (view === "custom") { shiftCustom(dayDiff(custom.to, v)); return; }
      anchor = (todayIso && v >= todayIso) ? null : v;
      load();
    });
    ["st-from", "st-to"].forEach(function (id) {
      $(id).addEventListener("change", function () {
        var f = $("st-from").value, to = $("st-to").value;
        if (!f || !to) return;
        if (f > to) { var x = f; f = to; to = x; }
        if (dayDiff(f, to) > 91) f = addDays(to, -91);
        setCustom(f, to);
      });
    });
  }
  function setCustom(f, to) {
    custom.from = f; custom.to = to;
    store("bt_st_from", f); store("bt_st_to", to);
    load();
  }
  function shiftCustom(n) {
    var to = addDays(custom.to, n);
    if (todayIso && to > todayIso) { n -= dayDiff(todayIso, to); to = todayIso; }
    setCustom(addDays(custom.from, n), to);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", wire);
  else wire();

  window.BTStats = { load: load, onRefresh: onRefresh };
})();

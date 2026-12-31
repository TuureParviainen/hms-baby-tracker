/* <bt-time>: the one date/time field of the app (SDD-006 §9).
 *
 * The native datetime-local / time / date widgets are drawn by each browser in
 * the DEVICE's locale, so the same field read "21:30" on a phone and "09:30 PM"
 * on a PC whatever the app's `time_format` said. This element shows the same
 * date · hour · minute parts everywhere and follows `time_format`.
 *
 *   <bt-time kind="datetime">  value "YYYY-MM-DDTHH:MM"
 *   <bt-time kind="time">      value "HH:MM"
 *   <bt-time kind="date">      value "YYYY-MM-DD"
 *
 * `value` has the same wire format as the native input it replaces, "" when
 * blank; `clearable` allows blank. It fires "change" on a user edit only.
 *
 * Phone (touch): one button with our own text over a transparent native input,
 * so a tap opens the device's date + time picker in one go.
 * PC: the date opens the calendar; the clock is a text field to type in
 * ("2130", "21.30", "9:30 pm", arrow keys = one minute) with a quarter-hour
 * list next to it.
 *
 * Loaded before app.js; reads window.BT (time format) when it paints.
 */
(function () {
  "use strict";

  var RE = {
    datetime: /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})/,
    time: /^()(\d{2}):(\d{2})/,
    date: /^(\d{4}-\d{2}-\d{2})/,
  };
  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function h12() { return !(window.BT && window.BT.timeFmt() === "24h"); }

  function fmtDate(iso) {
    var p = iso.split("-");
    var loc = (window.I18N && window.I18N.locale) || "en";
    try {
      return new Intl.DateTimeFormat(loc === "en" ? "en-GB" : loc,
        { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" })
        .format(new Date(Date.UTC(+p[0], +p[1] - 1, +p[2], 12)));
    } catch (e) { return iso; }
  }
  // Desktop browsers only open the calendar from its (here invisible) icon.
  function openOnClick(inp) {
    inp.addEventListener("click", function () {
      try { inp.showPicker(); } catch (e) { /* old browser: typing still works */ }
    });
  }
  function touch() { return !!window.matchMedia && window.matchMedia("(pointer: coarse)").matches; }
  function fmtClock(h, m) {
    return h12() ? (h % 12 || 12) + ":" + pad(m) + (h >= 12 ? " PM" : " AM") : pad(h) + ":" + pad(m);
  }
  // A typed clock -> [hour, minute], or null. `was` = the hour before: under 12h
  // a bare "9:30" stays in the same half of the day.
  function parseClock(text, was) {
    var m = /^(\d{1,2})(?:\s*[:.,h ]?\s*(\d{2}))?\s*(?:([ap])\.?\s*m?\.?)?$/i.exec(String(text).trim());
    if (!m) return null;
    var h = +m[1], min = +(m[2] || 0), half = (m[3] || "").toLowerCase();
    if (h > 23 || min > 59 || (half && (h < 1 || h > 12))) return null;
    if (half) h = h % 12 + (half === "p" ? 12 : 0);
    else if (h12() && h >= 1 && h <= 12 && was !== null) h = h % 12 + (was >= 12 ? 12 : 0);
    return [h, min];
  }

  class BtTime extends HTMLElement {
    constructor() { super(); this._d = ""; this._h = null; this._m = null; this._max = ""; this._typing = false; }
    get kind() { return this.getAttribute("kind") || "datetime"; }
    connectedCallback() { this.rebuild(); }

    get max() { return this._max; }
    set max(v) { this._max = v || ""; if (this._date) this._date.max = this._max; }

    get value() {
      var k = this.kind;
      if (k === "date") return this._d;
      if (this._h === null || (k === "datetime" && !this._d)) return "";
      var clock = pad(this._h) + ":" + pad(this._m);
      return k === "time" ? clock : this._d + "T" + clock;
    }
    set value(v) {
      var m = RE[this.kind].exec(v || "");
      this._d = m ? m[1] : "";
      this._h = m && m[2] !== undefined ? +m[2] : null;
      this._m = m && m[3] !== undefined ? +m[3] : null;
      this._paint();
    }

    // Build the parts; run again when the language or time format changes.
    rebuild() {
      var self = this, k = this.kind;
      this.textContent = "";
      this.setAttribute("role", "group");
      this._date = this._native = this._text = this._clock = this._clear = null;
      this._typing = false;
      if (touch() && k !== "date") this._buildNative();
      else {
        if (k !== "time") this._buildDate();
        if (k !== "date") this._buildClock();
      }
      if (this.hasAttribute("clearable")) {
        this._clear = document.createElement("button");
        this._clear.type = "button";
        this._clear.className = "btt-clear";
        this._clear.textContent = "×";
        this._clear.setAttribute("aria-label", t("time.clear"));
        this._clear.addEventListener("click", function (ev) {
          ev.preventDefault(); self.value = ""; self._changed();
        });
        this.appendChild(this._clear);
      }
      this._paint();
    }

    // Our own text over a transparent native input: the device's picker opens on
    // a tap, while what is shown follows `time_format`.
    _overlay(type) {
      var lab = document.createElement("label"), inp = document.createElement("input");
      lab.className = "btt-date";
      this._text = document.createElement("span");
      inp.type = type;
      openOnClick(inp);
      lab.appendChild(this._text); lab.appendChild(inp);
      this.appendChild(lab);
      return inp;
    }
    _buildDate() {
      var self = this;
      this._date = this._overlay("date");
      this._date.setAttribute("aria-label", t("time.date"));
      if (this._max) this._date.max = this._max;
      this._date.addEventListener("change", function (ev) {
        ev.stopPropagation();
        self._pickDate(self._date.value);
      });
    }
    _buildNative() {
      var self = this;
      this._native = this._overlay(this.kind === "time" ? "time" : "datetime-local");
      this._native.setAttribute("aria-label", this.getAttribute("aria-label") || t("time.clock"));
      this._native.addEventListener("change", function (ev) {
        ev.stopPropagation();
        var v = self._native.value;
        if (!v && !self.hasAttribute("clearable")) { self._paint(); return; }   // the picker's own "Clear"
        self.value = v; self._changed();
      });
    }
    _buildClock() {
      var self = this, box = document.createElement("span"), txt = document.createElement("input"),
        pick = document.createElement("span"), list = document.createElement("select");
      box.className = "btt-clock" + (h12() ? " h12" : "");
      txt.type = "text"; txt.autocomplete = "off"; txt.spellcheck = false;
      txt.placeholder = "--:--";
      txt.setAttribute("aria-label", t("time.clock"));
      // Any click or Enter selects the whole time, so typing replaces it.
      function all() { if (!self._typing) txt.select(); }
      txt.addEventListener("focus", all);
      txt.addEventListener("mousedown", function (ev) {
        if (self._typing || ev.button) return;      // while typing, a click places the cursor as usual
        ev.preventDefault();                        // or the browser clears the selection after the click
        txt.focus(); all();
      });
      txt.addEventListener("input", function () { self._typing = true; txt.classList.remove("bad"); });
      txt.addEventListener("change", function (ev) { ev.stopPropagation(); self._commit(); });
      txt.addEventListener("blur", function () { self._commit(); });
      txt.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") { self._commit(); all(); return; }
        if (ev.key === "Escape" && self._typing) { ev.stopPropagation(); self._typing = false; self._paint(); return; }
        if (ev.key !== "ArrowUp" && ev.key !== "ArrowDown") return;
        ev.preventDefault();
        self._commit();
        if (self._h === null) return;
        var n = (self._h * 60 + self._m + (ev.key === "ArrowUp" ? 1 : 1439)) % 1440;
        self._setClock(Math.floor(n / 60), n % 60);
      });
      // Quarter hours, plus the current time so that the list opens there.
      list.tabIndex = -1;
      list.setAttribute("aria-label", t("time.pick"));
      function fill() {
        var now = self._h === null ? -1 : self._h * 60 + self._m;
        list.textContent = "";
        for (var i = 0; i < 1440; i++) {
          if (i % 15 && i !== now) continue;
          var o = document.createElement("option");
          o.value = String(i); o.textContent = fmtClock(Math.floor(i / 60), i % 60);
          list.appendChild(o);
        }
        list.value = now < 0 ? "" : String(now);
      }
      list.addEventListener("pointerdown", function () { self._commit(); fill(); });
      list.addEventListener("change", function (ev) {
        ev.stopPropagation();
        self._setClock(Math.floor(+list.value / 60), +list.value % 60);
      });
      fill();
      pick.className = "btt-pick"; pick.appendChild(list);
      box.appendChild(txt); box.appendChild(pick);
      this._clock = txt;
      this.appendChild(box);
    }

    _pickDate(v) {
      if (!v) {   // the calendar's own "Clear"
        if (this.hasAttribute("clearable")) { this.value = ""; this._changed(); } else this._paint();
        return;
      }
      this._d = v;
      if (this.kind === "datetime" && this._h === null) {   // blank until now
        var now = this._now();
        this._h = +now.slice(11, 13) || 0; this._m = +now.slice(14, 16) || 0;
      }
      this._paint(); this._changed();
    }
    _now() { return window.BT ? window.BT.nowLocalInput() : new Date().toISOString().slice(0, 16); }
    // Take over what was typed; anything that is no time goes back to the old one.
    _commit() {
      if (!this._typing) return;
      this._typing = false;
      var text = this._clock.value.trim(), c = parseClock(text, this._h);
      if (c) { this._setClock(c[0], c[1]); return; }
      if (!text && this.hasAttribute("clearable")) { this.value = ""; this._changed(); return; }
      this._paint();
      this._clock.classList.add("bad");
    }
    _setClock(h, m) {
      var same = h === this._h && m === this._m;
      this._h = h; this._m = m;
      if (this.kind === "datetime" && !this._d) this._d = this._now().slice(0, 10);   // blank until now
      this._paint();
      if (!same) this._changed();
    }
    _changed() { this.dispatchEvent(new Event("change", { bubbles: true })); }

    _paint() {
      if (this._text) {
        var parts = [];
        if (this._d) parts.push(fmtDate(this._d));
        if (this._native && this._h !== null) parts.push(fmtClock(this._h, this._m));
        this._text.textContent = parts.join(", ") || t("time.notSet");
        this._text.classList.toggle("blank", !parts.length);
      }
      if (this._date && this._date.value !== this._d) this._date.value = this._d;
      if (this._native && this._native.value !== this.value) this._native.value = this.value;
      if (this._clock && !this._typing) {      // never overwrite a half-typed time
        this._clock.value = this._h === null ? "" : fmtClock(this._h, this._m);
        this._clock.classList.remove("bad");
      }
      if (this._clear) this._clear.hidden = !this.value;
    }
  }
  customElements.define("bt-time", BtTime);

  window.BTTime = {
    openOnClick: openOnClick,
    refresh: function () {
      var all = document.querySelectorAll("bt-time");
      for (var i = 0; i < all.length; i++) all[i].rebuild();
    },
  };
})();

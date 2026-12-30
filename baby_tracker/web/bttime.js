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
 * blank; `clearable` allows blank. It fires "change" on a user edit only. Hour
 * and minute are plain <select>s (a scroll list on a phone, a dropdown on a
 * PC). The date is our own text over a transparent native date input, so the
 * calendar popup still comes from the device.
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
  function select(cls, label, from, to, text) {
    var s = document.createElement("select");
    s.className = cls;
    s.setAttribute("aria-label", label);
    for (var i = from; i <= to; i++) {
      var o = document.createElement("option");
      o.value = String(i); o.textContent = text(i);
      s.appendChild(o);
    }
    return s;
  }

  class BtTime extends HTMLElement {
    constructor() { super(); this._d = ""; this._h = null; this._m = null; this._max = ""; }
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
      this._date = this._hour = this._min = this._ap = this._clear = null;
      if (k !== "time") {
        var lab = document.createElement("label");
        lab.className = "btt-date";
        this._text = document.createElement("span");
        this._date = document.createElement("input");
        this._date.type = "date";
        this._date.setAttribute("aria-label", t("time.date"));
        if (this._max) this._date.max = this._max;
        openOnClick(this._date);
        this._date.addEventListener("change", function (ev) {
          ev.stopPropagation();
          self._pickDate(self._date.value);
        });
        lab.appendChild(this._text); lab.appendChild(this._date);
        this.appendChild(lab);
      }
      if (k !== "date") {
        var box = document.createElement("span");
        box.className = "btt-clock";
        var twelve = h12();
        this._hour = select("btt-hour", t("time.hour"), 0, twelve ? 11 : 23,
          twelve ? function (h) { return String(h || 12); } : pad);
        this._min = select("btt-min", t("time.minute"), 0, 59, pad);
        var colon = document.createElement("i");
        colon.textContent = ":";
        box.appendChild(this._hour); box.appendChild(colon); box.appendChild(this._min);
        if (twelve) {
          this._ap = select("btt-ap", "AM/PM", 0, 1, function (i) { return i ? "PM" : "AM"; });
          box.appendChild(this._ap);
        }
        [this._hour, this._min, this._ap].forEach(function (s) {
          if (s) s.addEventListener("change", function (ev) { ev.stopPropagation(); self._pickClock(); });
        });
        this.appendChild(box);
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

    _pickDate(v) {
      if (!v) {   // the calendar's own "Clear"
        if (this.hasAttribute("clearable")) { this.value = ""; this._changed(); } else this._paint();
        return;
      }
      this._d = v;
      if (this.kind === "datetime" && this._h === null) {   // blank until now
        var now = window.BT ? window.BT.nowLocalInput() : "T12:00";
        this._h = +now.slice(11, 13) || 0; this._m = +now.slice(14, 16) || 0;
      }
      this._paint(); this._changed();
    }
    _pickClock() {
      this._h = +this._hour.value + (this._ap ? 12 * +this._ap.value : 0);
      this._m = +this._min.value;
      this._changed();
    }
    _changed() { this.dispatchEvent(new Event("change", { bubbles: true })); }

    _paint() {
      if (this._date) {
        if (this._date.value !== this._d) this._date.value = this._d;
        this._text.textContent = this._d ? fmtDate(this._d) : t("time.notSet");
        this._text.classList.toggle("blank", !this._d);
      }
      if (this._hour) {
        var none = this._h === null;
        this._hour.value = none ? "" : String(this._ap ? this._h % 12 : this._h);
        this._min.value = none ? "" : String(this._m);
        if (this._ap) this._ap.value = none ? "" : String(this._h >= 12 ? 1 : 0);
        // Nothing to time until a day is picked.
        this._hour.disabled = this._min.disabled = none && this.kind === "datetime";
        if (this._ap) this._ap.disabled = this._hour.disabled;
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

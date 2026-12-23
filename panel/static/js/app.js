/* ISP RADIUS Panel - small UI behaviours, no dependencies. */
(function () {
  "use strict";
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } }

  /* theme (topbar button and sidebar button both work) */
  $$("[data-theme-toggle]").forEach(function (themeBtn) {
    themeBtn.addEventListener("click", function () {
      var next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      store("isp-theme", next);
      document.dispatchEvent(new Event("themechange"));
    });
  });

  /* panel colour: the buttons at the bottom of the dashboard */
  function markColor() {
    $$("[data-color-set]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.colorSet === document.documentElement.dataset.color)); });
  }
  $$("[data-color-set]").forEach(function (b) {
    b.addEventListener("click", function () {
      document.documentElement.dataset.color = b.dataset.colorSet;
      store("isp-color", b.dataset.colorSet);
      markColor();
      document.dispatchEvent(new Event("themechange"));
    });
  });
  markColor();

  /* desktop: hide the menu for a full-width page (remembered) */
  $$("[data-side-toggle]").forEach(function (b) {
    b.addEventListener("click", function () {
      var off = document.documentElement.classList.toggle("side-off");
      try { localStorage.setItem("isp-side", off ? "off" : "on"); } catch (e) {}
    });
  });
  /* mobile sidebar */
  $$("[data-nav-toggle]").forEach(function (b) { b.addEventListener("click", function () { document.body.classList.toggle("nav-open"); }); });
  document.addEventListener("click", function (e) {
    if (document.body.classList.contains("nav-open") && !e.target.closest(".side") && !e.target.closest("[data-nav-toggle]")) document.body.classList.remove("nav-open");
  });

  /* toasts */
  $$(".toast").forEach(function (t) {
    var close = $("button", t);
    if (close) close.addEventListener("click", function () { t.remove(); });
    if (!t.classList.contains("error")) setTimeout(function () { t.remove(); }, 7000);
  });

  /* dialogs */
  $$("[data-open]").forEach(function (b) {
    b.addEventListener("click", function () {
      var dlg = document.getElementById(b.dataset.open);
      if (!dlg) return;
      var form = $("form", dlg);
      if (b.hasAttribute("data-new") && form) {
        form.reset();
        $$("[name=id]", form).forEach(function (i) { i.value = ""; });
        $$("[data-new-hide]", dlg).forEach(function (n) { n.classList.add("hide"); });
        $$("[data-new-only]", dlg).forEach(function (n) { n.classList.remove("hide"); });
        $$("[data-title]", dlg).forEach(function (n) { n.textContent = n.dataset.titleNew || n.textContent; });
      }
      if (b.dataset.edit && form) {
        var data = JSON.parse(b.dataset.edit);
        form.reset();
        Object.keys(data).forEach(function (k) {
          var f = form.elements[k];
          if (!f || data[k] === null || f.type === "file") return;
          if (f.multiple) { var want = [].concat(data[k]).map(String); $$("option", f).forEach(function (o) { o.selected = want.indexOf(o.value) >= 0; }); }
          else if (f.type === "checkbox") f.checked = !!data[k] && data[k] !== "0";
          else f.value = data[k];
        });
        $$("[data-new-hide]", dlg).forEach(function (n) { n.classList.remove("hide"); });
        $$("[data-new-only]", dlg).forEach(function (n) { n.classList.add("hide"); });
        $$("[data-title]", dlg).forEach(function (n) { n.textContent = n.dataset.titleEdit || n.textContent; });
        $$("[data-lock-on-edit]", dlg).forEach(function (n) { n.readOnly = true; });
      } else {
        $$("[data-lock-on-edit]", dlg).forEach(function (n) { n.readOnly = false; });
      }
      if (b.dataset.fill && form) {
        var fill = JSON.parse(b.dataset.fill);
        Object.keys(fill).forEach(function (k) { if (form.elements[k]) form.elements[k].value = fill[k]; });
      }
      /* one drawer serves every row: the button gives the form its address and the heading its name */
      if (b.dataset.action && form) form.action = b.dataset.action;
      if (b.dataset.label) $$("[data-label-slot]", dlg).forEach(function (n) { n.textContent = b.dataset.label; });
      if (form) form.dispatchEvent(new Event("filled"));
      dlg.showModal();
      var first = $("input:not([type=hidden]):not([readonly]), select", dlg);
      if (first) first.focus();
      dlg.dispatchEvent(new Event("opened"));
    });
  });
  $$("dialog").forEach(function (d) {
    d.addEventListener("click", function (e) { if (e.target === d) d.close(); });
    $$("[data-close]", d).forEach(function (b) { b.addEventListener("click", function () { d.close(); }); });
  });

  /* confirm before destructive actions: styled dialog, native confirm only as fallback */
  var confirmDlg = document.getElementById("confirm-dlg"), pendingSubmit = null;
  function openConfirm(msg, alertOnly) {
    if (!confirmDlg) return false;
    $("[data-confirm-msg]", confirmDlg).textContent = msg;
    var cancel = $("[data-confirm-cancel]", confirmDlg), yes = $("[data-confirm-yes]", confirmDlg);
    if (cancel) cancel.hidden = !!alertOnly;
    if (yes) yes.textContent = alertOnly ? "OK" : "Confirm";
    confirmDlg.showModal();
    return true;
  }
  window.panelAlert = function (msg) { pendingSubmit = null; if (!openConfirm(msg, true)) window.alert(msg); };
  /* Cancel, the X and Esc all close the dialog: forget the form, so a later "OK" can never submit it */
  if (confirmDlg) confirmDlg.addEventListener("close", function () { pendingSubmit = null; });
  if (confirmDlg) $("[data-confirm-yes]", confirmDlg).addEventListener("click", function () {
    var p = pendingSubmit;
    confirmDlg.close();
    if (p) {
      p.form.dataset.confirmed = "1";
      if (p.form.requestSubmit) p.form.requestSubmit(p.submitter || undefined); else p.form.submit();
    }
  });
  document.addEventListener("submit", function (e) {
    var msg = e.target.dataset.confirm || (e.submitter && e.submitter.dataset.confirm);
    if (!msg || e.target.dataset.confirmed) { delete e.target.dataset.confirmed; return; }
    e.preventDefault();
    var opened = openConfirm(msg, false);
    if (opened) pendingSubmit = { form: e.target, submitter: e.submitter };
    else if (window.confirm(msg)) {
      e.target.dataset.confirmed = "1";
      if (e.target.requestSubmit) e.target.requestSubmit(e.submitter || undefined); else e.target.submit();
    }
  });

  /* busy state: stop double-submits (Pay, Renew, Activate...) */
  document.addEventListener("submit", function (e) {
    if (e.defaultPrevented) return;
    var b = e.submitter;
    if (!b || b.disabled) return;
    b.classList.add("busy"); b.setAttribute("aria-busy", "true");
    /* disable only after the browser has read the form: a button disabled during "submit" drops its own
       name=value (e.g. "Remove photo" would quietly become "Save"); .busy already blocks a second click */
    setTimeout(function () { b.disabled = true; }, 0);
    setTimeout(function () { b.classList.remove("busy"); b.disabled = false; b.removeAttribute("aria-busy"); }, 4000);
  });
  window.addEventListener("pageshow", function () {
    $$("button.busy").forEach(function (b) { b.classList.remove("busy"); b.disabled = false; b.removeAttribute("aria-busy"); });
  });

  /* Subscribers list: the ticked customers are kept (this browser tab only) across search, other pages and filters,
     until a bulk / mass action is sent or they are cleared. Bulk Apply and the Mass windows act on all of them; the
     server still drops any customer this person may not touch. */
  (function () {
    var form = document.getElementById("bulkForm"); if (!form) return;
    var KEY = "subs.sel", picked = {};
    var master = $("[data-check-all]"), counter = $("[data-selected]", form), chips = $("[data-sel-chips]", form);
    var extra = $("[data-sel-extra]", form), applyBtn = $("[data-bulk-apply]", form), action = $("[data-bulk-action]", form);
    var hint = $("#massHint");
    var boxes = function () { return $$(".row-check"); };
    var load = function () {
      picked = {};
      try {
        var o = JSON.parse(sessionStorage.getItem(KEY) || "{}") || {};
        Object.keys(o).forEach(function (k) { if (/^\d{1,9}$/.test(k)) picked[k] = String(o[k] || k).slice(0, 64); });
      } catch (e) {}
    };
    var save = function () { try { sessionStorage.setItem(KEY, JSON.stringify(picked)); } catch (e) {} };
    var has = function (k) { return Object.prototype.hasOwnProperty.call(picked, k); };
    var list = function () { return Object.keys(picked).map(function (k) { return { value: k, u: picked[k] }; }); };
    var SHOW = 15;
    var paint = function () {
      var vis = boxes(), on = 0, n = Object.keys(picked).length;
      vis.forEach(function (b) { b.checked = has(b.value); if (b.checked) on++; });
      form.classList.toggle("show", n > 0);
      if (counter) counter.textContent = n;
      if (master) { master.checked = on > 0 && on === vis.length; master.indeterminate = on > 0 && on < vis.length; }
      if (chips) {
        chips.textContent = "";
        list().slice(0, SHOW).forEach(function (c) {
          var b = document.createElement("button");
          b.type = "button"; b.className = "sel-chip"; b.dataset.id = c.value;
          b.title = "Remove " + c.u + " from the selection"; b.setAttribute("aria-label", b.title);
          b.textContent = c.u + " ×";
          chips.appendChild(b);
        });
        if (n > SHOW) { var m = document.createElement("span"); m.className = "muted"; m.textContent = "+" + (n - SHOW) + " more"; chips.appendChild(m); }
      }
      if (applyBtn && action) {
        var label = action.options[action.selectedIndex].textContent.trim();
        applyBtn.dataset.confirm = "Apply \"" + label + "\" to " + n + (n === 1 ? " subscriber" : " subscribers") + "?";
      }
    };
    var sync = function () {          // the extra boxes the chosen action needs (plan, days, transfer to ...)
      if (!action) return;
      $$("[data-for]", form).forEach(function (x) { x.classList.toggle("hide", x.dataset["for"].split(" ").indexOf(action.value) < 0); });
    };
    document.addEventListener("change", function (e) {
      var t = e.target;
      if (t.classList && t.classList.contains("row-check")) {
        if (t.checked) picked[t.value] = t.dataset.u || t.value; else delete picked[t.value];
      } else if (t === master) {
        boxes().forEach(function (b) { if (master.checked) picked[b.value] = b.dataset.u || b.value; else delete picked[b.value]; });
      } else if (t === action) { sync(); paint(); return; }
      else return;
      save(); paint();
    });
    if (chips) chips.addEventListener("click", function (e) {
      var b = e.target.closest(".sel-chip"); if (!b) return;
      delete picked[b.dataset.id]; save(); paint();
    });
    var clr = $("[data-sel-clear]", form);
    if (clr) clr.addEventListener("click", function () { picked = {}; save(); paint(); });
    /* the ticked customers that are not on this page go with the form as hidden ids */
    form.addEventListener("submit", function () {
      if (hint) hint.classList.add("hide");
      if (!extra) return;
      extra.textContent = "";
      var here = {};
      boxes().forEach(function (b) { here[b.value] = 1; });
      Object.keys(picked).forEach(function (k) {
        if (here[k]) return;
        var i = document.createElement("input"); i.type = "hidden"; i.name = "ids"; i.value = k; extra.appendChild(i);
      });
    });
    var none = function () { if (hint) { hint.classList.remove("hide"); hint.scrollIntoView({ block: "nearest" }); } };
    /* Mass Activation / Payment / Delete: open the window with every ticked customer (their ids go in hidden inputs) */
    $$("[data-mass-open]").forEach(function (b) {
      b.addEventListener("click", function () {
        var dlg = document.getElementById(b.dataset.massOpen); if (!dlg) return;
        var all = list();
        if (!all.length) { none(); return; }
        if (hint) hint.classList.add("hide");
        var f = $("form", dlg); f.reset();
        var box = $("[data-ids-box]", dlg); box.innerHTML = "";
        all.forEach(function (c) { var i = document.createElement("input"); i.type = "hidden"; i.name = "ids"; i.value = c.value; box.appendChild(i); });
        $("[data-ids-label]", dlg).value = all.length + " selected: " + all.map(function (c) { return c.u; }).join(", ");
        var cf = $("[data-custom-fields]", dlg); if (cf) cf.hidden = true;
        dlg.showModal();
      });
    });
    var msb = $("#massSetBtn"), msd = $("#mass-dlg");
    if (msb && msd) msb.addEventListener("click", function () {
      var ids = list().map(function (c) { return c.value; });
      if (!ids.length) { none(); return; }
      if (hint) hint.classList.add("hide");
      $("#massForm").reset();
      $("#massIds").value = ids.join(",");
      var mb = $("#massIdsBox"); mb.innerHTML = "";
      ids.forEach(function (v) { var i = document.createElement("input"); i.type = "hidden"; i.name = "ids"; i.value = v; mb.appendChild(i); });
      msd.showModal();
    });
    /* sent (past the confirm window): the selection is used up, so a later action never picks up old customers */
    document.addEventListener("submit", function (e) {
      if (e.defaultPrevented) return;
      var f = e.target;
      if (f === form || f.id === "massForm" || $("[data-ids-box]", f)) { picked = {}; save(); }
    });
    window.addEventListener("pageshow", function (e) { if (e.persisted) { load(); paint(); } });   // the back button
    load(); sync(); paint();
  })();

  /* reveal / copy / generate */
  $$("[data-reveal]").forEach(function (b) {
    b.addEventListener("click", function () {
      var t = document.getElementById(b.dataset.reveal);
      var shown = t.dataset.shown === "1";
      t.textContent = shown ? "••••••••" : t.dataset.value;
      t.dataset.shown = shown ? "0" : "1";
      b.setAttribute("aria-pressed", shown ? "false" : "true");
    });
  });
  $$("[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var el = document.getElementById(b.dataset.copy);
      var text = el.dataset.value || el.value || el.textContent;
      var done = function () { var o = b.innerHTML; b.textContent = "Copied"; setTimeout(function () { b.innerHTML = o; }, 1200); };
      if (navigator.clipboard) navigator.clipboard.writeText(text).then(done); else { done(); }
    });
  });
  $$("[data-gen]").forEach(function (b) {
    b.addEventListener("click", function () {
      var chars = "abcdefghjkmnpqrstuvwxyzACDEFGHJKLMNPQRTUVWXY2346789", out = "", buf = new Uint32Array(10);
      crypto.getRandomValues(buf);
      for (var i = 0; i < 10; i++) out += chars[buf[i] % chars.length];
      var t = document.getElementById(b.dataset.gen); t.value = out; t.type = "text";
    });
  });

  /* expiry quick buttons */
  $$("[data-add-days]").forEach(function (b) {
    b.addEventListener("click", function () {
      var t = document.getElementById(b.dataset.target), n = b.dataset.addDays;
      if (n === "none") { t.value = ""; return; }
      var base = new Date(); base.setHours(12, 0, 0, 0);
      if (t.value) { var cur = new Date(t.value + "T12:00:00"); if (cur > base) base = cur; }
      base.setDate(base.getDate() + parseInt(n, 10));
      t.value = base.toISOString().slice(0, 10);
    });
  });

  /* plan form: live rate string */
  var plan = $("#plan-form");
  if (plan) {
    var out = $("[data-rate-preview]", plan);
    var upd = function () {
      var custom = plan.elements.rate_custom.value.trim();
      if (out) out.textContent = custom || "?";
    };
    plan.addEventListener("input", upd);
    var pdlg = plan.closest("dialog");
    if (pdlg) pdlg.addEventListener("opened", upd); else upd();
    /* a switch enables the field(s) that depend on it */
    $$("[data-switch]", plan).forEach(function (sw) {
      var deps = $$("[data-dep=" + sw.dataset["switch"] + "]", plan);
      var apply = function () { deps.forEach(function (d) { d.disabled = !sw.checked; }); };
      sw.addEventListener("change", apply); apply();
    });
    /* every switch on the form says On / Off as it is ticked (Auto Renew included, not only the ones with fields) */
    $$(".pk-sw input[type=checkbox]", plan).forEach(function (sw) {
      var l = sw.closest(".pk-sw").querySelector("[data-sw-text]");
      sw.addEventListener("change", function () { if (l) l.textContent = sw.checked ? "On" : "Off"; });
    });
    /* quota "switch to policy" shows the policy picker */
    $$("[data-action-for]", plan).forEach(function (sel) {
      var tgt = $("[data-policy-for=" + sel.dataset.actionFor + "]", plan);
      var apply = function () { tgt.disabled = sel.value !== "policy"; };
      sel.addEventListener("change", apply); apply();
    });
  }

  /* auto refresh (live lists) */
  var auto = $("[data-autorefresh]");
  if (auto) {
    var secs = parseInt(auto.dataset.interval || "30", 10) || 30;
    auto.checked = (store("isp-auto") || (auto.dataset.interval ? "1" : "0")) === "1";   // the Online page starts switched on; the choice is remembered
    var timer;
    var arm = function () {
      clearInterval(timer);
      if (auto.checked) timer = setInterval(function () { if (!$("dialog[open]") && !document.hidden) location.reload(); }, secs * 1000);
    };
    auto.addEventListener("change", function () { store("isp-auto", auto.checked ? "1" : "0"); arm(); });
    arm();
  }

  /* dashboard live numbers */
  var live = $$("[data-live]");
  if (live.length) {
    setInterval(function () {
      if (document.hidden) return;
      fetch("/api/live", { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          live.forEach(function (n) { var v = d[n.dataset.live]; if (v !== undefined) n.textContent = (typeof v === "number") ? v.toLocaleString() : v; });
        }).catch(function () { /* offline: keep old numbers */ });
    }, 30000);
  }

  /* sidebar groups
     Desktop with the menu collapsed to icons (the << button, or a tablet-width screen): a group's submenu opens when
     the mouse is over it and stays while the mouse is on it; 5 s after the mouse leaves it closes again. Pages open
     with every group closed (the current group's icon stays highlighted).
     Desktop with the full menu shown: as before, groups open and close by click and the current group stays open.
     Phone (menu drawer): the menu stays open while it is being used and hides by itself 5 s after the last touch,
     scroll or key press in it. Picking an item opens that page, which starts with the menu hidden. */
  var MENU_WAIT = 5000;
  var hoverMenu = window.matchMedia && matchMedia("(hover: hover) and (pointer: fine) and (min-width: 768px)");
  var railWidth = window.matchMedia && matchMedia("(max-width: 1023px)");
  var wideScreen = window.matchMedia && matchMedia("(min-width: 768px)");
  function rail() {             /* the menu shows icons only and groups open as flyouts (mouse or touch) */
    return !!(wideScreen && wideScreen.matches) &&
      (document.documentElement.classList.contains("side-off") || !!(railWidth && railWidth.matches));
  }
  function desktop() {          /* hover mode: a mouse, and the menu shows icons only */
    return !!(hoverMenu && hoverMenu.matches) && rail();
  }
  var groups = $$(".nav-group");
  groups.forEach(function (d) { d.dataset.wasOpen = d.open ? "1" : ""; });   /* the server's choice (current group) */
  function closeOthers(d) { groups.forEach(function (o) { if (o !== d && o.open) o.open = false; }); }
  function placeSub(d) {        /* a flyout of a low group would run off the bottom of the screen: lift it up */
    var sub = $(".nav-sub", d);
    if (!sub) return;
    sub.style.top = "";
    if (getComputedStyle(sub).position !== "absolute" || getComputedStyle(sub).display === "none") return;
    var r = sub.getBoundingClientRect(), over = r.bottom - (window.innerHeight - 8);
    if (over > 0) sub.style.top = -Math.min(over, Math.max(r.top - 8, 0)) + "px";
  }
  function applyMode() {        /* icons-only menu: all closed (a flyout would cover the page); full menu: current group open */
    document.documentElement.classList.toggle("hover-menu", desktop());
    var closed = rail();
    groups.forEach(function (d) { d.open = closed ? false : d.dataset.wasOpen === "1"; });
  }
  applyMode();
  document.documentElement.classList.add("menu-ready");
  $$("[data-side-toggle]").forEach(function (b) { b.addEventListener("click", function () { setTimeout(applyMode, 0); }); });
  if (railWidth && railWidth.addEventListener) railWidth.addEventListener("change", applyMode);
  if (wideScreen && wideScreen.addEventListener) wideScreen.addEventListener("change", applyMode);
  /* icons-only menu on a touch screen (a phone in desktop view): a tap anywhere outside the open flyout closes it */
  document.addEventListener("pointerdown", function (e) {
    if (!rail() || desktop()) return;
    var inGroup = e.target.closest && e.target.closest(".nav-group");
    groups.forEach(function (o) { if (o.open && o !== inGroup) o.open = false; });
  });
  groups.forEach(function (d) {
    var timer = null, intent = null;
    function stop() { if (timer) { clearTimeout(timer); timer = null; } }
    d.addEventListener("mouseenter", function () {
      if (!desktop()) return;
      stop();
      placeSub(d);
      /* a short pause first, so sliding the mouse past a group on the way to another does not open it */
      intent = setTimeout(function () { intent = null; closeOthers(d); d.open = true; }, 150);
    });
    d.addEventListener("mouseleave", function () {
      if (!desktop()) return;
      if (intent) { clearTimeout(intent); intent = null; }
      stop(); timer = setTimeout(function () { timer = null; d.open = false; }, MENU_WAIT);
    });
    d.addEventListener("toggle", function () {
      if (!d.open) { stop(); return; }
      placeSub(d);
      if (rail()) closeOthers(d);          /* icons only: one flyout at a time, mouse or touch */
      else groups.forEach(function (o) { if (o !== d && o.open && !$(".on", o)) o.open = false; });
    });
  });
  var navTimer = null;
  function navIdle() {
    if (navTimer) clearTimeout(navTimer);
    navTimer = document.body.classList.contains("nav-open")
      ? setTimeout(function () { navTimer = null; document.body.classList.toggle("nav-open", false); }, MENU_WAIT) : null;
  }
  $$("[data-nav-toggle]").forEach(function (b) { b.addEventListener("click", function () { setTimeout(navIdle, 0); }); });
  var side = $(".side");
  if (side) {
    var idleAt = 0;                    /* scroll fires every frame: restart the 5 s wait at most every 200 ms */
    ["touchstart", "pointerdown", "scroll", "wheel", "keydown", "toggle"].forEach(function (ev) {
      side.addEventListener(ev, function () {
        if (!document.body.classList.contains("nav-open")) return;
        var now = Date.now();
        if (ev === "scroll" && now - idleAt < 200) return;
        idleAt = now;
        navIdle();
      }, { passive: true, capture: true });
    });
    side.addEventListener("click", function (e) {      /* an item was picked: keep the menu until the next page shows */
      if (e.target.closest(".nav a[href]") && navTimer) { clearTimeout(navTimer); navTimer = null; }
    });
  }
  window.addEventListener("pageshow", function (e) {    /* back button from the bfcache: start with the menu hidden */
    if (!e.persisted) return;
    document.body.classList.toggle("nav-open", false);
    if (desktop()) groups.forEach(function (d) { d.open = false; });
    else groups.forEach(function (d) { d.open = d.dataset.wasOpen === "1"; });
  });

  /* compose pages (SMS / email) */
  var comp = $("#compose-form");
  if (comp) {
    var body = comp.elements.body, subject = comp.elements.subject, count = $("[data-sms-count]", comp);
    var gsm = /^[\n\r\x20-\x7e£¥èéùìòÇØøÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ¤¡ÄÖÑÜ§¿äöñüà]*$/;
    var tally = function () {
      if (!count) return;
      var t = body.value, uni = !gsm.test(t), per = uni ? 70 : 160, multi = uni ? 67 : 153;
      var parts = t.length <= per ? (t.length ? 1 : 0) : Math.ceil(t.length / multi);
      count.textContent = t.length + " characters · " + parts + " SMS" + (uni ? " (Unicode)" : "");
    };
    body.addEventListener("input", tally); tally();
    var picker = $("[data-template]", comp);
    if (picker) picker.addEventListener("change", function () {
      var o = picker.options[picker.selectedIndex];
      if (!o.value) return;
      body.value = o.dataset.body || ""; if (subject) subject.value = o.dataset.subject || ""; tally();
    });
    $$("[data-var]", comp).forEach(function (b) {
      b.addEventListener("click", function () {
        var tgt = document.activeElement === subject ? subject : body, a = tgt.selectionStart || tgt.value.length, e = tgt.selectionEnd || a;
        tgt.value = tgt.value.slice(0, a) + "{" + b.dataset.var + "}" + tgt.value.slice(e);
        tgt.focus(); tally();
      });
    });
    var aud = $$("[name=audience]", comp), box = $("[data-audience-count]", comp);
    var showAud = function () {
      var v = (aud.filter(function (r) { return r.checked; })[0] || {}).value;
      $$("[data-aud]", comp).forEach(function (n) { n.classList.toggle("hide", n.dataset.aud !== v); });
      if (v === "filter") recount();
    };
    var recount = function () {
      if (!box) return;
      var p = new URLSearchParams({ channel: comp.dataset.channel });
      ["plan", "area", "status"].forEach(function (k) { if (comp.elements[k] && comp.elements[k].value) p.set(k, comp.elements[k].value); });
      fetch("/api/recipients?" + p, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d) box.textContent = d.count.toLocaleString() + " recipient" + (d.count === 1 ? "" : "s"); });
    };
    aud.forEach(function (r) { r.addEventListener("change", showAud); });
    ["plan", "area", "status"].forEach(function (k) { if (comp.elements[k]) comp.elements[k].addEventListener("change", recount); });
    showAud();
  }

  /* print buttons */
  $$("[data-print]").forEach(function (b) { b.addEventListener("click", function () { window.print(); }); });

  /* Policy editor: repeatable attribute rows */
  (function () {
    var dlg = $("#policy-dlg"); if (!dlg) return;
    var rows = $("#policy-rows"), tpl = $("#policy-row-tpl"), form = $("form", dlg);
    var addRow = function (d) {
      var n = tpl.content.firstElementChild.cloneNode(true);
      if (d) { Object.keys(d).forEach(function (k) { var f = $("[name=" + k + "]", n); if (f) f.value = d[k]; }); }
      rows.appendChild(n);
    };
    var open = function (name, list) {
      rows.innerHTML = ""; form.elements.group.value = name || ""; form.elements.orig.value = name || "";
      (list && list.length ? list : [null]).forEach(addRow);
      $("[data-title]", dlg).textContent = name ? "Edit policy" : "Add policy";
      dlg.showModal();
    };
    $$("[data-policy-new]").forEach(function (b) { b.addEventListener("click", function () { open("", null); }); });
    $$("[data-policy-edit]").forEach(function (b) { b.addEventListener("click", function () { var d = JSON.parse(b.dataset.policyEdit); open(d.name, d.rows); }); });
    $("[data-policy-add]", dlg).addEventListener("click", function () { addRow(null); });
    rows.addEventListener("click", function (e) {
      var b = e.target.closest("[data-policy-del]"); if (!b) return;
      if (rows.children.length > 1) b.closest(".prow").remove(); else $$("input", b.closest(".prow")).forEach(function (i) { i.value = ""; });
    });
  })();

  /* Policy table: search, page size, export */
  (function () {
    var tbl = $("#policy-table"); if (!tbl) return;
    var q = $("#policy-q"), size = $("#policy-size"), info = $("#policy-info");
    var all = $$("tbody.pgrp", tbl);
    var apply = function () {
      var t = q.value.toLowerCase(), lim = parseInt(size.value, 10), shown = 0, match = 0;
      all.forEach(function (r) {
        var ok = !t || r.textContent.toLowerCase().indexOf(t) >= 0;
        if (ok) match++;
        var vis = ok && (lim === 0 || match <= lim);
        r.classList.toggle("hide", !vis); if (vis) shown++;
      });
      info.textContent = "Showing " + (shown ? 1 : 0) + " to " + shown + " of " + match + " records";
    };
    q.addEventListener("input", apply); size.addEventListener("change", apply); apply();
    var text = function (sep) {
      var rows = []; all.filter(function (g) { return !g.classList.contains("hide"); }).forEach(function (g) { rows = rows.concat($$("tr", g)); });
      return rows.map(function (r) {
        return $$("td", r).filter(function (c) { return !c.classList.contains("act"); }).map(function (c) {
          var v = c.textContent.trim().replace(/\s+/g, " "); return sep === "," ? '"' + v.replace(/"/g, '""') + '"' : v;
        }).join(sep);
      }).join("\n");
    };
    $$("[data-export]").forEach(function (b) {
      b.addEventListener("click", function () {
        var k = b.dataset.export;
        if (k === "print") return window.print();
        if (k === "copy") { try { navigator.clipboard.writeText(text("\t")); b.textContent = "Copied"; } catch (e) {} return; }
        var blob = new Blob([text(",")], { type: "text/csv" }), a = document.createElement("a");
        a.href = URL.createObjectURL(blob); a.download = "policies.csv"; a.click();
      });
    });
  })();

  /* Page exports shared by the subscriber list and the .xpanel tables.
     xSafe: text starting with = + - @ (not a number) gets a leading ' so Excel never runs it as a formula (as core._SafeCsv).
     Excel: every cell is text (mso-number-format "@"), so 01712... phones and 0012 passwords keep their leading zeros.
     The file is an HTML table named .xls: Excel may say the format and extension do not match; Yes opens it. */
  function xSafe(v) { return /^[=+\-@\t\r]/.test(v) && !/^-?[0-9]/.test(v) ? "'" + v : v; }
  function xSave(name, type, text) {
    var a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: type })); a.download = name; a.click();
  }
  function tableExport(b, k, g, base) {
    g[0] = g[0].map(function (h) { return h.replace(/\s*[\u2191\u2193]$/, ""); });      /* no sort arrow in the headings */
    if (k === "print" || k === "pdf") return window.print();
    var o = b.dataset.label || b.textContent; b.dataset.label = o;
    var flash = function (t) { b.textContent = t; setTimeout(function () { b.textContent = o; }, 1500); };
    if (k === "copy") {
      var txt = g.map(function (r) { return r.join("\t"); }).join("\n");
      try { navigator.clipboard.writeText(txt).then(function () { flash("Copied"); }, function () { flash("Not copied"); }); } catch (e) { flash("Not copied"); }
      return;
    }
    if (k === "csv") return xSave(base + ".csv", "text/csv", "\ufeff" + g.map(function (r) { return r.map(function (v) { return '"' + xSafe(v).replace(/"/g, '""') + '"'; }).join(","); }).join("\r\n"));
    var esc = function (v) { return v.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); };
    xSave(base + ".xls", "application/vnd.ms-excel", "<html><head><meta charset='utf-8'><style>td{mso-number-format:\"\\@\";}</style></head><body><table>" +
      g.map(function (r) { return "<tr>" + r.map(function (v) { return "<td>" + esc(xSafe(v)) + "</td>"; }).join("") + "</tr>"; }).join("") + "</table></body></html>");
  }

  /* Subscribers list: toolbar shortcuts, compact view, column picker, page exports */
  (function () {
    var tbl = $("#subsTable"); if (!tbl) return;
    $$("[data-custom-toggle]").forEach(function (t) {
      t.addEventListener("change", function () {
        var cf = $("[data-custom-fields]", t.closest("form")); if (!cf) return;
        cf.hidden = !t.checked;
        $$("input", cf).forEach(function (i) { i.required = t.checked && i.type === "date"; });
      });
    });
    var cb = $("#compactBtn");
    var setCompact = function (on) { tbl.classList.toggle("compact", on); cb.setAttribute("aria-pressed", on ? "true" : "false"); store("subs.compact", on ? "1" : "0"); };
    if (cb) { cb.addEventListener("click", function () { setCompact(!tbl.classList.contains("compact")); }); var sc = store("subs.compact"); if (sc === "1") setCompact(true); else if (sc === "0") setCompact(false); else if (tbl.classList.contains("compact")) cb.setAttribute("aria-pressed", "true"); }
    var hidden = ["area", "phone"]; try { var sv = store("subs.hidden"); if (sv) hidden = JSON.parse(sv); } catch (e) {}
    /* IP / MAC is shown by default now: once, take it off a list saved while it was hidden by default */
    if (store("subs.ipmac") !== "1") { hidden = hidden.filter(function (k) { return k !== "mac"; }); store("subs.hidden", JSON.stringify(hidden)); store("subs.ipmac", "1"); }
    var applyCols = function () {
      $$("[data-c]", tbl).forEach(function (c) { c.classList.toggle("col-off", hidden.indexOf(c.dataset.c) >= 0); });
      $$("[data-col]").forEach(function (i) { i.checked = hidden.indexOf(i.dataset.col) < 0; });
    };
    applyCols();
    var vb = $("#viewBtn"), vp = $("#viewPop");
    if (vb) {
      vb.addEventListener("click", function (e) { e.stopPropagation(); vp.classList.toggle("hide"); });
      document.addEventListener("click", function (e) { if (!vp.contains(e.target)) vp.classList.add("hide"); });
      $$("[data-col]").forEach(function (i) {
        i.addEventListener("change", function () {
          hidden = hidden.filter(function (k) { return k !== i.dataset.col; });
          if (!i.checked) hidden.push(i.dataset.col);
          store("subs.hidden", JSON.stringify(hidden)); applyCols();
        });
      });
    }
    var grid = function () {
      var head = $$("thead th", tbl), keep = [];
      /* the columns on screen, plus Phone always: it is hidden on screen by default, but a file needs the mobile number */
      head.forEach(function (h, i) { if (i > 2 && (!h.classList.contains("col-off") || h.dataset.c === "phone")) keep.push(i); });
      keep.unshift(0);
      var rows = [keep.map(function (i) { return head[i].textContent.trim(); })];
      $$("tbody tr", tbl).forEach(function (r) {
        var td = $$("td", r);
        rows.push(keep.map(function (i) { return td[i].textContent.replace(/\s+/g, " ").trim(); }));
      });
      return rows;
    };
    $$("[data-tx]").forEach(function (b) {
      b.addEventListener("click", function () { tableExport(b, b.dataset.tx, grid(), "subscribers-page"); });
    });
  })();

  /* generic table exports (Print / Copy / PDF / Excel / CSV) and action dropdowns */
  (function () {
    $$(".xpanel").forEach(function (panel) {
      var tbl = $(".xtable", panel); if (!tbl) return;
      var grid = function () {
        var skip = [], head = $$("thead th", tbl);
        head.forEach(function (h, i) { if (h.classList.contains("no-x")) skip.push(i); });
        var pick = function (cells) { return cells.filter(function (c, i) { return skip.indexOf(i) < 0; }).map(function (c) { return c.textContent.replace(/\s+/g, " ").trim(); }); };
        return [pick(head)].concat($$("tbody tr", tbl).map(function (r) { return pick($$("td", r)); }));
      };
      $$("[data-xt]", panel).forEach(function (b) {
        b.addEventListener("click", function () { tableExport(b, b.dataset.xt, grid(), "export"); });
      });
    });
    document.addEventListener("click", function (e) {
      $$("details.dd[open]").forEach(function (d) { if (!d.contains(e.target) || e.target.closest(".dd-menu a, .dd-menu button")) d.removeAttribute("open"); });
    });
  })();

  /* Dropdown menus open toward the side that has room. They hang from the button's right edge, so a button near the
     left edge (the Actions button on a phone card) pushed the menu off the screen; then it hangs from the left edge. */
  document.addEventListener("toggle", function (e) {
    var d = e.target;
    if (!d.matches || !d.matches("details.dd") || !d.open) return;
    var m = d.querySelector(".dd-menu");
    if (!m) return;
    m.classList.remove("dd-left");
    if (m.getBoundingClientRect().left < 8) m.classList.add("dd-left");
  }, true);

  /* ONU pages: link dialog, column chooser, signal chart */
  (function () {
    var mf = document.getElementById("map-form");
    $$("[data-open=map-dlg]").forEach(function (b) {
      b.addEventListener("click", function () {
        var d = JSON.parse(b.dataset.fill || "{}"); if (!mf) return;
        mf.action = d.action || ""; mf.elements.next.value = d.next || "";
      });
    });
    $$("[data-col]").forEach(function (c) {
      c.addEventListener("change", function () {
        var n = c.dataset.col;
        $$(".onu-tbl tr").forEach(function (r) { var cell = r.children[n - 1]; if (cell) cell.style.display = c.checked ? "" : "none"; });
      });
    });
    var host = document.getElementById("onu-chart"), src = document.getElementById("onu-chart-data");
    if (host && src) {
      var NS = "http://www.w3.org/2000/svg", d = JSON.parse(src.textContent), n = d.t.length;
      if (n < 2) { host.innerHTML = '<div class="chart-empty"><div>No history yet.<br>Samples are saved every 5 minutes while the OLT is polled.</div></div>'; return; }
      var W = Math.max(host.clientWidth, 320), H = 280, pl = 44, pr = 44, pt = 14, pb = 28, iw = W - pl - pr, ih = H - pt - pb;
      var s = document.createElementNS(NS, "svg"); s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H); host.innerHTML = ""; host.appendChild(s);
      var mk = function (tag, a, p) { var e = document.createElementNS(NS, tag); for (var k in a) e.setAttribute(k, a[k]); (p || s).appendChild(e); return e; };
      var rng = function (arrs) { var v = [].concat.apply([], arrs).filter(function (x) { return x !== null; }); if (!v.length) return [0, 1]; var lo = Math.min.apply(null, v), hi = Math.max.apply(null, v); if (hi - lo < 1) { hi += .5; lo -= .5; } var pad = (hi - lo) * .1; return [lo - pad, hi + pad]; };
      var pw = rng([d.rx, d.tx]), tp = rng([d.temp]);
      var X = function (i) { return pl + iw * i / (n - 1); };
      var YP = function (v) { return pt + ih * (1 - (v - pw[0]) / (pw[1] - pw[0])); };
      var YT = function (v) { return pt + ih * (1 - (v - tp[0]) / (tp[1] - tp[0])); };
      for (var g = 0; g <= 5; g++) {
        var y = pt + ih * g / 5;
        mk("line", { x1: pl, x2: W - pr, y1: y, y2: y, stroke: "currentColor", "stroke-opacity": ".12" });
        var l = mk("text", { x: pl - 6, y: y + 4, "text-anchor": "end", "font-size": 11, fill: "currentColor", "fill-opacity": ".6" }); l.textContent = (pw[1] - (pw[1] - pw[0]) * g / 5).toFixed(1);
        var r = mk("text", { x: W - pr + 6, y: y + 4, "font-size": 11, fill: "currentColor", "fill-opacity": ".6" }); r.textContent = (tp[1] - (tp[1] - tp[0]) * g / 5).toFixed(0);
      }
      var step = Math.ceil(n / 6);
      for (var i = 0; i < n; i += step) { var tx = mk("text", { x: X(i), y: H - 8, "text-anchor": "middle", "font-size": 11, fill: "currentColor", "fill-opacity": ".6" }); tx.textContent = d.t[i]; }
      var cv = function (n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); };
      var series = [["rx", "RX Power (dBm)", cv("--online"), YP], ["tx", "TX Power (dBm)", cv("--accent"), YP], ["temp", "Temperature (°C)", cv("--offline"), YT]];
      var legend = document.getElementById("onu-legend"); if (legend) legend.innerHTML = "";
      series.forEach(function (sr) {
        var pts = [], seg = [];
        d[sr[0]].forEach(function (v, i) { if (v === null) { if (seg.length) pts.push(seg); seg = []; } else seg.push(X(i).toFixed(1) + "," + sr[3](v).toFixed(1)); });
        if (seg.length) pts.push(seg);
        pts.forEach(function (p) { mk("path", { d: "M" + p.join(" L"), fill: "none", stroke: sr[2], "stroke-width": 2 }); });
        if (legend) { var li = document.createElement("span"); li.innerHTML = '<i style="background:' + sr[2] + '"></i>' + sr[1]; legend.appendChild(li); }
      });
      var tip = document.createElement("div"); tip.className = "chart-tip"; host.appendChild(tip);
      s.addEventListener("pointermove", function (e) {
        var bb = s.getBoundingClientRect(), x = (e.clientX - bb.left) * W / bb.width, i = Math.min(Math.max(Math.round((x - pl) / iw * (n - 1)), 0), n - 1);
        var f = function (v, u) { return v === null ? "—" : v + " " + u; };
        tip.innerHTML = "<b>" + d.full[i] + "</b><br>RX " + f(d.rx[i], "dBm") + "<br>TX " + f(d.tx[i], "dBm") + "<br>Temp " + f(d.temp[i], "°C");
        tip.style.display = "block"; tip.style.left = Math.min(X(i) * bb.width / W + 10, bb.width - 150) + "px"; tip.style.top = "10px";
      });
      s.addEventListener("pointerleave", function () { tip.style.display = "none"; });
    }
  })();

  /* live table filter: <input data-filter="#tableId"> */
  (function () {
    $$("[data-filter]").forEach(function (i) {
      i.addEventListener("input", function () {
        var t = $(i.dataset.filter), v = i.value.toLowerCase(); if (!t) return;
        $$("tbody tr", t).forEach(function (r) { r.style.display = r.textContent.toLowerCase().indexOf(v) < 0 ? "none" : ""; });
      });
    });
  })();
  /* v3: bandwidth chart time range (1H / 24H / 7D / 30D). 1H and 24H refresh every 5 minutes, like the samples. */
  $$("[data-traffic-tabs]").forEach(function (box) {
    var host = document.getElementById(box.dataset.target);
    if (!host) return;
    var src = document.getElementById(host.dataset.src), current = "24h";
    function load(rng, btn) {
      if (btn) btn.setAttribute("aria-busy", "true");
      fetch(box.dataset.url + "?range=" + encodeURIComponent(rng), { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d && rng === current) { src.textContent = JSON.stringify(d); if (window.IspCharts) window.IspCharts.draw(host); } })
        .catch(function () { /* offline: keep the chart that is showing */ })
        .then(function () { if (btn) btn.removeAttribute("aria-busy"); });
    }
    $$("button[data-range]", box).forEach(function (b) {
      b.addEventListener("click", function () {
        $$("button[data-range]", box).forEach(function (o) { o.setAttribute("aria-selected", o === b ? "true" : "false"); });
        current = b.dataset.range;
        load(current, b);
      });
    });
    /* arrow keys move between the range tabs (they are role="tab", so they must be keyboard-operable) */
    box.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      var btns = $$("button[data-range]", box), i = btns.indexOf(document.activeElement);
      if (i < 0) return;
      e.preventDefault();
      var next = btns[(i + (e.key === "ArrowRight" ? 1 : -1) + btns.length) % btns.length];
      next.focus(); next.click();
    });
    setInterval(function () { if (!document.hidden && (current === "1h" || current === "24h")) load(current); }, 300000);
  });

  /* Home > This server (administrators): live CPU / memory / disk / load every 5 seconds, and a chart of the last
     5 minutes kept in the browser only. CPU % is the difference of two /proc/stat answers. Paused while the tab is hidden
     or the panel is collapsed. Straight lines, and a gap where samples are missing: the chart never invents values. */
  (function () {
    var box = $("[data-srv-live]"); if (!box) return;
    var url = box.dataset.srvLive, host = $("[data-srv-chart]", box), state = $("[data-srv-state]", box);
    var WINDOW = 300000, GAP = 15000, EVERY = 5000, pts = [], prev = null, timer = null, hoverX = null, answers = 0;
    var NS = "http://www.w3.org/2000/svg", W = 0, H = 210, pl = 40, pr = 64, pt = 12, pb = 26;
    var bytes = function (v) {
      var u = ["B", "KB", "MB", "GB", "TB"], i = 0; v = +v || 0;
      while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
      return i ? v.toFixed(1) + " " + u[i] : Math.floor(v) + " B";
    };
    var set = function (k, v) { $$('[data-srv="' + k + '"]', box).forEach(function (e) { e.textContent = v; }); };
    var meter = function (k, pct, warn, bad) {
      var m = $('[data-srv-meter="' + k + '"]', box); if (!m) return;
      m.classList.toggle("warn", pct > warn && pct <= bad); m.classList.toggle("bad", pct > bad);
      $("i", m).style.width = Math.max(0, Math.min(pct, 100)) + "%";
    };
    var setState = function (word, cls) { if (state) { state.textContent = word; state.className = "badge srv-state " + cls; } };
    var hhmmss = function (t) { var d = new Date(t); return [d.getHours(), d.getMinutes(), d.getSeconds()].map(function (n) { return (n < 10 ? "0" : "") + n; }).join(":"); };
    var cv = function (n) { return getComputedStyle(box).getPropertyValue(n).trim(); };

    function apply(d) {
      var now = Date.now(), cpu = null, mem = null;
      answers++;
      if (d.cpu_total !== undefined && prev && d.cpu_total > prev.total) {
        cpu = Math.max(0, Math.min(100, 100 * (1 - (d.cpu_idle - prev.idle) / (d.cpu_total - prev.total))));
      }
      if (d.cpu_total !== undefined) prev = { total: d.cpu_total, idle: d.cpu_idle };
      if (d.mem_total) {
        mem = 100 * d.mem_used / d.mem_total;
        set("mem", Math.round(mem) + "%"); set("mem-of", bytes(d.mem_used) + " of " + bytes(d.mem_total)); meter("mem", mem, 80, 92);
      }
      if (d.disk_total) {
        var disk = 100 * d.disk_used / d.disk_total;
        set("disk", Math.round(disk) + "%"); set("disk-of", bytes(d.disk_used) + " of " + bytes(d.disk_total)); meter("disk", disk, 75, 90);
      }
      if (d.load) {
        set("load", d.load[0].toFixed(2)); set("load-more", "5m " + d.load[1].toFixed(2) + " · 15m " + d.load[2].toFixed(2));
        meter("load", 100 * d.load[0] / (d.cpus || +box.dataset.cores || 1), 70, 90);
      }
      if (cpu !== null) { set("cpu", Math.round(cpu) + "%"); meter("cpu", cpu, 70, 90); }
      if (cpu !== null || mem !== null) pts.push({ t: now, cpu: cpu, mem: mem });
      pts = pts.filter(function (p) { return now - p.t <= WINDOW; });
      var peak = pts.reduce(function (m, p) { return p.cpu !== null && p.cpu > m ? p.cpu : m; }, -1);
      set("cpu-peak", peak < 0 ? "—" : Math.round(peak) + "%");
      host.setAttribute("aria-label", "CPU and memory of this server, last 5 minutes. Now: CPU " + (cpu === null ? "not measured yet" : Math.round(cpu) + "%") +
        ", memory " + (mem === null ? "unknown" : Math.round(mem) + "%") + (peak < 0 ? "" : ", CPU peak " + Math.round(peak) + "%") + ".");
      draw();
    }

    function draw() {
      if (pts.length < 2 || !host.clientWidth) return;
      W = Math.max(host.clientWidth, 320);
      var end = pts[pts.length - 1].t, start = end - WINDOW, iw = W - pl - pr, ih = H - pt - pb;
      var X = function (t) { return pl + iw * (t - start) / WINDOW; }, Y = function (v) { return pt + ih * (1 - v / 100); };
      var s = document.createElementNS(NS, "svg"); s.setAttribute("viewBox", "0 0 " + W + " " + H); s.setAttribute("height", H);
      var mk = function (tag, a, p) { var e = document.createElementNS(NS, tag); for (var k in a) e.setAttribute(k, a[k]); (p || s).appendChild(e); return e; };
      for (var v = 0; v <= 100; v += 25) {
        mk("line", { x1: pl, x2: W - pr, y1: Y(v), y2: Y(v), stroke: "currentColor", "stroke-opacity": v ? ".08" : ".2" });
        mk("text", { x: pl - 6, y: Y(v) + 4, "text-anchor": "end", "font-size": 11, fill: "currentColor", "fill-opacity": ".6" }).textContent = v + "%";
      }
      for (var k = 0; k <= 5; k++) {
        var tt = start + WINDOW * k / 5;
        mk("text", { x: X(tt), y: H - 6, "text-anchor": k === 0 ? "start" : (k === 5 ? "end" : "middle"), "font-size": 11, fill: "currentColor", "fill-opacity": ".6" }).textContent = hhmmss(tt);
      }
      var series = [["cpu", "CPU", cv("--accent")], ["mem", "Memory", cv("--online")]], ends = [];
      series.forEach(function (sr) {
        var seg = [], last = null;
        var flush = function () { if (seg.length > 1) mk("path", { d: "M" + seg.join(" L"), fill: "none", stroke: sr[2], "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }); else if (seg.length === 1) { var xy = seg[0].split(","); mk("circle", { cx: xy[0], cy: xy[1], r: 2, fill: sr[2] }); } seg = []; };
        pts.forEach(function (p) {
          if (p[sr[0]] === null) { flush(); last = null; return; }
          if (last && p.t - last.t > GAP) flush();           // a missed sample: a gap, not a made-up line
          seg.push(X(p.t).toFixed(1) + "," + Y(p[sr[0]]).toFixed(1)); last = p;
        });
        flush();
        var lp = pts.slice().reverse().filter(function (p) { return p[sr[0]] !== null; })[0];
        if (lp) ends.push({ y: Y(lp[sr[0]]), label: sr[1] + " " + Math.round(lp[sr[0]]) + "%", color: sr[2], x: X(lp.t) });
      });
      if (ends.length === 2 && Math.abs(ends[0].y - ends[1].y) < 14) {   // direct labels never sit on top of each other
        var hi = ends[0].y < ends[1].y ? ends[0] : ends[1], lo = hi === ends[0] ? ends[1] : ends[0], mid = (hi.y + lo.y) / 2;
        hi.ly = mid - 7; lo.ly = mid + 7;
      }
      ends.forEach(function (e) {
        mk("circle", { cx: e.x, cy: e.y, r: 4, fill: e.color, stroke: cv("--surface") || "#fff", "stroke-width": 2 });
        mk("text", { x: W - pr + 8, y: (e.ly || e.y) + 4, "font-size": 11, "font-weight": 600, fill: "currentColor" }).textContent = e.label;
      });
      var cross = mk("line", { y1: pt, y2: pt + ih, stroke: "currentColor", "stroke-opacity": ".35", "stroke-dasharray": "3 3", visibility: "hidden" });
      var tip = $(".srv-tip", host) || document.createElement("div"); tip.className = "srv-tip chart-tip";
      host.innerHTML = ""; host.appendChild(s); host.appendChild(tip);
      var show = function (clientX) {
        var bb = s.getBoundingClientRect(), x = (clientX - bb.left) * W / bb.width;
        if (x < pl || x > W - pr) { hide(); return; }
        var t = start + (x - pl) / iw * WINDOW, best = null;
        pts.forEach(function (p) { if (!best || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p; });
        if (!best) return;
        hoverX = clientX;
        cross.setAttribute("x1", X(best.t)); cross.setAttribute("x2", X(best.t)); cross.setAttribute("visibility", "visible");
        var f = function (v) { return v === null ? "—" : Math.round(v) + "%"; };
        tip.innerHTML = "<b>" + hhmmss(best.t) + "</b><br>CPU " + f(best.cpu) + "<br>Memory " + f(best.mem);
        tip.style.display = "block";
        tip.style.left = Math.min(X(best.t) * bb.width / W + 12, bb.width - 130) + "px"; tip.style.top = "8px";
      };
      var hide = function () { hoverX = null; cross.setAttribute("visibility", "hidden"); tip.style.display = "none"; };
      s.addEventListener("pointermove", function (e) { show(e.clientX); });
      s.addEventListener("pointerleave", hide);
      if (hoverX !== null) show(hoverX);              // keep the tooltip where the pointer is across redraws
    }

    function next(ms) { clearTimeout(timer); timer = setTimeout(tick, ms); }
    function tick() {
      if (document.hidden || box.classList.contains("collapsed")) { setState("Paused", "mute"); return next(EVERY); }
      fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) { if (d) { setState("Live", "ok live"); apply(d); } else setState("Offline", "bad"); })
        .catch(function () { setState("Offline", "bad"); })
        .then(function () { next(answers === 1 ? 1000 : EVERY); });    // the second answer comes after 1 s: CPU % at once
    }
    document.addEventListener("visibilitychange", function () { if (!document.hidden) next(0); });
    window.addEventListener("resize", function () { draw(); });
    document.addEventListener("themechange", function () { draw(); });
    tick();
  })();

  /* dashboard: collapsible panels, remembered per panel (like the sidebar toggle) */
  $$("[data-panel-toggle]").forEach(function (btn) {
    var key = btn.dataset.panelToggle, sec = btn.closest("section.panel");
    if (!sec) return;
    var label = btn.dataset.label || "section";
    function apply(closed) {
      sec.classList.toggle("collapsed", closed);
      btn.setAttribute("aria-expanded", closed ? "false" : "true");
      btn.setAttribute("aria-label", (closed ? "Expand " : "Collapse ") + label);
    }
    apply(store("isp-dash-" + key) === "0");
    btn.addEventListener("click", function () {
      var closed = !sec.classList.contains("collapsed");
      apply(closed);
      store("isp-dash-" + key, closed ? "0" : "1");
      /* a chart drawn while its panel was hidden measured 0 wide: redraw it now that it shows */
      if (!closed && window.IspCharts) window.IspCharts.redraw();
    });
  });

  /* settings nav: a long list above the form on phones, so it starts collapsed there (open on desktop) */
  var setNav = document.querySelector(".set-nav-d");
  if (setNav) {
    var setNavMq = window.matchMedia("(max-width: 900px)");
    var syncSetNav = function () {
      if (setNavMq.matches) setNav.removeAttribute("open");
      else setNav.setAttribute("open", "");
    };
    if (setNavMq.addEventListener) setNavMq.addEventListener("change", syncSetNav);
    else if (setNavMq.addListener) setNavMq.addListener(syncSetNav);
    syncSetNav();
  }

  /* moved here from settings.html / settings_logs.html (their inline scripts are gone, CSP step):
     the logo/favicon file input submits its form on change; the log-engine token eye toggles show/hide */
  $$("[data-autosubmit]").forEach(function (i) {
    i.addEventListener("change", function () { if (i.files.length) i.form.submit(); });
  });
  var tokEye = document.getElementById("tok-eye");
  if (tokEye) tokEye.addEventListener("click", function () {
    var tok = document.getElementById("s-tok");
    if (tok) tok.type = tok.type === "password" ? "text" : "password";
  });

  /* v3: tables become cards on phones. Every cell gets its column name as data-label; tables without
     data-card hints get them here (first cell = title, next three = key facts, last action cell = buttons).
     The other cells fold away behind a details button. data-cards="off" opts a table out. */
  function cardify(t) {
    if (t.dataset.cards === "off" || t.dataset.cardified) return;
    t.dataset.cardified = "1";
    var heads = $$("thead th", t).map(function (th) { return th.textContent.replace(/[↑↓]/g, "").trim(); });
    var hinted = !!t.querySelector("td[data-card]");
    $$("tbody > tr", t).forEach(function (tr) {
      var cells = Array.prototype.slice.call(tr.children), keys = 0;
      cells.forEach(function (td, i) {
        if (!td.hasAttribute("data-label") && heads[i]) td.setAttribute("data-label", heads[i]);
        if (hinted) return;
        if (td.colSpan > 1 || cells.length === 1) { td.dataset.card = "title"; return; }
        if (td.classList.contains("sel")) td.dataset.card = "select";
        else if (td.classList.contains("act") || (i === cells.length - 1 && td.querySelector("form, a.btn, button"))) td.dataset.card = "actions";
        else if (!tr.querySelector("td[data-card=title]")) td.dataset.card = "title";
        else if (keys < 3) { td.dataset.card = "key"; keys++; }
      });
      var folded = cells.filter(function (td) { return !td.dataset.card && td.textContent.trim(); });
      var title = tr.querySelector("td[data-card=title]");
      if (!folded.length || !title) return;
      var b = document.createElement("button");
      b.type = "button"; b.className = "card-toggle"; b.setAttribute("aria-expanded", "false"); b.setAttribute("aria-label", "Show details");
      b.innerHTML = '<svg class="i" aria-hidden="true"><use href="#i-chevron-down"/></svg>';
      b.addEventListener("click", function (e) {
        e.preventDefault(); e.stopPropagation();
        var open = tr.classList.toggle("open");
        b.setAttribute("aria-expanded", open ? "true" : "false");
        b.setAttribute("aria-label", open ? "Hide details" : "Show details");
      });
      title.appendChild(b);
    });
  }
  $$("table.tbl").forEach(cardify);

  /* Phase 2 shell: keyboard shortcuts (DESIGN.md B10) and bottom-nav scroll behaviour */
  document.addEventListener("keydown", function (e) {
    var t = e.target, typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
    if (e.key === "Escape") { document.body.classList.remove("nav-open"); return; }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    /* "/" jumps to the page's own search box (the top-bar search is gone, Dec 2026) */
    if (e.key === "/") { var s = $(".main input[type=search]"); if (s) { e.preventDefault(); s.focus(); } }
    else if (e.key === "[") { var b = $("[data-side-toggle]"); if (b) b.click(); }
  });
  /* filter dialogs (Payments, Cashflow): a second list that follows the first (data-follows="name of the first"),
     only filled fields go in the address, and Copy URL gives the filtered page's link */
  $$("form[data-filter-form]").forEach(function (form) {
    $$("select[data-follows]", form).forEach(function (sel) {
      var lead = form.elements[sel.dataset.follows];
      if (!lead) return;
      var sync = function () {
        var any = false;
        $$("option", sel).forEach(function (o) {
          if (!o.value) return;
          var show = o.dataset.tier === lead.value;
          o.hidden = !show; o.disabled = !show; if (show) any = true;
          if (!show && o.selected) sel.value = "";
        });
        sel.disabled = !any;
      };
      lead.addEventListener("change", function () { sel.value = ""; sync(); });
      form.addEventListener("synced", sync);
      sync();
    });
    window.addEventListener("pageshow", function () {     /* Back button: the fields switched off on submit come back */
      $$("[name]", form).forEach(function (el) { el.disabled = false; });
      form.dispatchEvent(new Event("synced"));
    });
    form.addEventListener("submit", function () {
      $$("[name]", form).forEach(function (el) { if (!el.value) el.disabled = true; });
    });
    $$("[data-copy-url]", form).forEach(function (b) {
      b.addEventListener("click", function () {
        var p = new URLSearchParams();
        $$("[name]", form).forEach(function (el) { if (el.value && !el.disabled) p.append(el.name, el.value); });
        var url = location.origin + form.getAttribute("action") + (p.toString() ? "?" + p.toString() : "");
        var o = b.innerHTML, done = function () { b.textContent = "Copied"; setTimeout(function () { b.innerHTML = o; }, 1200); };
        if (navigator.clipboard) navigator.clipboard.writeText(url).then(done, done); else done();
      });
    });
  });
  /* a text box whose suggestions follow another field (Cashflow: the categories of the chosen type) */
  $$("input[data-list-by]").forEach(function (inp) {
    var form = inp.form, lead = form && form.elements[inp.dataset.listBy];
    if (!lead) return;
    var sync = function () { inp.setAttribute("list", inp.dataset.listPrefix + lead.value); };
    lead.addEventListener("change", sync);
    form.addEventListener("filled", sync);
    sync();
  });
  /* Cashflow: compact rows, remembered on this browser */
  $$("[data-compact-for]").forEach(function (b) {
    var tbl = document.getElementById(b.dataset.compactFor), key = "compact." + b.dataset.compactFor;
    if (!tbl) return;
    var set = function (on) { tbl.classList.toggle("compact", on); b.setAttribute("aria-pressed", on ? "true" : "false"); store(key, on ? "1" : "0"); };
    b.addEventListener("click", function () { set(!tbl.classList.contains("compact")); });
    if (store(key) === "1") set(true);
  });
  var bn = $(".bottom-nav"), lastY = window.scrollY || 0;
  var bnTick = false;                 /* at most once per frame: smooth scrolling on phones */
  if (bn) window.addEventListener("scroll", function () {
    if (bnTick) return;
    bnTick = true;
    requestAnimationFrame(function () {
      bnTick = false;
      var y = window.scrollY || 0;
      if (Math.abs(y - lastY) > 8) { bn.classList.toggle("bn-hidden", y > lastY && y > 120); lastY = y; }
    });
  }, { passive: true });
})();

/* subscriber page > Address Information > Location: "Use my location" fills the box from this phone's GPS
   (the technician standing at the connection); the person still presses Save */
(function () {
  var say = function (m) { (window.panelAlert || alert)(m); };
  function howToAllow() {
    var host = location.host, app = window.matchMedia && matchMedia("(display-mode: standalone)").matches;
    var ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
    if (ios) return "Location is blocked for this panel. On the iPhone open Settings > Privacy & Security > Location Services, " +
      "turn it on, then Safari Websites > While Using the App. Reopen the panel and press Use my location again.";
    return "Location is blocked for this panel, so the phone will not ask again by itself. To allow it:\n" +
      (app ? "• Installed app: touch and hold the app icon > App info > Permissions > Location > Allow.\n" : "") +
      "• Chrome: ⋮ > Settings > Site settings > Location > " + host + " > Allow (or tap the icon left of the address).\n" +
      "• Also check the phone's own Location (GPS) switch is on.\nThen press Use my location again, or paste a Google Maps link.";
  }
  function find(b, box) {
    var label = b.innerHTML, best = null, watch = null, done = false, hint = b.parentNode.querySelector("[data-loc-acc]");
    if (!hint) { hint = document.createElement("small"); hint.className = "muted loc-acc"; hint.setAttribute("data-loc-acc", ""); b.parentNode.appendChild(hint); }
    b.disabled = true; b.textContent = "Finding…"; hint.textContent = "Asking the phone for its position…";
    function finish(err) {
      if (done) return; done = true;
      if (watch !== null) navigator.geolocation.clearWatch(watch);
      b.disabled = false; b.innerHTML = label;
      if (best) {
        box.value = best.latitude.toFixed(6) + ", " + best.longitude.toFixed(6);
        hint.textContent = "Accuracy about ±" + Math.round(best.accuracy) + " m" + (best.accuracy > 50 ? " (weak: step outside and try again for a better fix)" : "") + ". Press Save to keep it.";
        box.dispatchEvent(new Event("input", { bubbles: true })); box.focus();
      } else {
        hint.textContent = "";
        say(err && err.code === 1 ? howToAllow()
          : "Could not read the location (" + (err && err.message || "no GPS signal") + "). Turn on the phone's Location (GPS), step outside and try again, or paste a Google Maps link.");
      }
    }
    // keep listening for a few seconds: the first fix is often from Wi-Fi / mobile towers, the GPS one comes after
    watch = navigator.geolocation.watchPosition(function (p) {
      if (!best || p.coords.accuracy < best.accuracy) best = p.coords;
      hint.textContent = "Found, ±" + Math.round(best.accuracy) + " m. Improving…";
      if (best.accuracy <= 20) finish();
    }, function (err) { if (err.code === 1 || !best) finish(err); }, { enableHighAccuracy: true, timeout: 25000, maximumAge: 0 });
    setTimeout(function () { finish(best ? null : { message: "timed out" }); }, 15000);
  }
  document.querySelectorAll("[data-loc-here]").forEach(function (b) {
    b.addEventListener("click", function () {
      var box = (b.form || document).querySelector("[data-loc-input]");
      if (!box) return;
      if (!window.isSecureContext) { say("The phone gives its location only to a panel opened over https://. Open the panel with its https address."); return; }
      if (!navigator.geolocation) { say("This browser cannot read the location. Paste a Google Maps link instead."); return; }
      // the browser shows its "Allow location?" question on the first press; once blocked it never asks again,
      // so say how to unblock it instead of failing silently
      if (navigator.permissions && navigator.permissions.query) {
        navigator.permissions.query({ name: "geolocation" }).then(function (st) {
          if (st.state === "denied") say(howToAllow()); else find(b, box);
        }, function () { find(b, box); });
      } else find(b, box);
    });
  });
})();

/* jobs: "I'm here" adds the phone's position when it can (a few seconds at most); a #done-12 / #upd-12 address
   opens that job's box again (after "Send code" or a wrong code) */
(function () {
  document.querySelectorAll("form[data-arrive]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (f.dataset.sent || !navigator.geolocation || !window.isSecureContext) return;
      e.preventDefault();
      var b = f.querySelector("button"); if (b) { b.disabled = true; b.textContent = "Finding…"; }
      var go = function () { f.dataset.sent = "1"; f.submit(); };
      var timer = setTimeout(go, 8000);
      navigator.geolocation.getCurrentPosition(function (p) {
        clearTimeout(timer);
        f.querySelector("[name=lat]").value = p.coords.latitude.toFixed(6);
        f.querySelector("[name=lng]").value = p.coords.longitude.toFixed(6);
        go();
      }, function () { clearTimeout(timer); go(); }, { enableHighAccuracy: true, timeout: 7000, maximumAge: 60000 });
    });
  });
  /* Alarms: rebuild the open-alarm rows and counters every 30 seconds (ticked rows stay ticked); paused while the
     tab is hidden or while somebody is typing an acknowledgement note */
  (function () {
    var body = document.querySelector("[data-al-body][data-al-live]");
    if (!body || !window.fetch) return;
    var edit = body.dataset.alEdit === "1", timer = null;
    var e = function (t) { return String(t === null || t === undefined ? "" : t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); };
    var sev = { critical: ["bad", "Critical"], warning: ["warn", "Warning"], info: ["info", "Information"] };
    function row(a, ticked) {
      var s = sev[a.severity] || sev.info, links = "";
      if (a.onu_id) links += ' <a class="muted" href="/onus/' + a.onu_id + '">ONU</a>';
      if (a.pon_id) links += ' <a class="muted" href="/pon-traffic/' + a.pon_id + '">PON</a>';
      return "<tr>" +
        '<td class="no-x">' + (!a.ack_at && edit ? '<input type="checkbox" name="id" value="' + a.id + '"' + (ticked[a.id] ? " checked" : "") + ' aria-label="Select alarm ' + a.id + '">' : "") + "</td>" +
        '<td><span class="pill ' + s[0] + '">' + s[1] + "</span></td><td><b>" + e(a.rule_label) + "</b></td>" +
        "<td>" + e(a.message) + links + "</td>" +
        "<td>" + (a.olt_id ? '<a href="/olts/' + a.olt_id + '">' + e(a.olt) + "</a>" : "—") + "</td>" +
        "<td><small>" + e(a.raised) + "</small></td><td>" + e(a.for) + "</td>" +
        "<td>" + (a.ack_at ? "<small>" + e(a.ack_by) + " · " + e(a.ack_at) + (a.ack_note ? '<br><span class="muted">' + e(a.ack_note) + "</span>" : "") + "</small>" : '<span class="muted">—</span>') + "</td></tr>";
    }
    function load() {
      var note = document.querySelector("#al-form [name=note]");
      if (note && document.activeElement === note) return;
      fetch(body.dataset.alSrc, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          var ticked = {};
          $$("input[name=id]:checked", body).forEach(function (c) { ticked[c.value] = 1; });
          body.innerHTML = d.alarms.length ? d.alarms.map(function (a) { return row(a, ticked); }).join("")
            : '<tr><td colspan="8"><div class="empty"><h3>No open alarms</h3><p>Everything the checks watch is fine right now.</p></div></td></tr>';
          Object.keys(d.counts).forEach(function (k) { var el = document.querySelector('[data-al-count="' + k + '"]'); if (el) el.textContent = d.counts[k]; });
          var clock = document.querySelector("[data-al-clock]"); if (clock) clock.textContent = "Updated " + d.time + ", every 30 seconds.";
        })
        .catch(function () { /* the next round tries again */ });
    }
    var all = document.querySelector("[data-al-all]");
    if (all) all.addEventListener("change", function () { $$("input[name=id]", body).forEach(function (c) { c.checked = all.checked; }); });
    function start() { if (!timer) timer = setInterval(load, 30000); }
    function stop() { if (timer) { clearInterval(timer); timer = null; } }
    document.addEventListener("visibilitychange", function () { if (document.hidden) stop(); else { load(); start(); } });
    start();
  })();
  /* PON Traffic: refresh the live numbers (list) or numbers + graphs (one port) every sampling interval; stops while
     the tab is hidden and resumes when it is shown again */
  (function () {
    var list = document.querySelector("[data-pt-table]"), port = document.querySelector("[data-pt-port]");
    var box = list || port;
    if (!box || !window.fetch) return;
    var every = Math.max(parseInt(box.dataset.ptEvery, 10) || 30, 15) * 1000, timer = null;
    var bps = function (v) { return v === null || v === undefined ? "—" : (window.IspCharts ? window.IspCharts.fmtBps(v) : Math.round(v) + " bps"); };
    var pct = function (v) { return v === null || v === undefined ? "—" : (Math.round(v * 10) / 10) + "%"; };
    function setCells(scope, l) {
      var put = function (k, text) { var el = scope.querySelector('[data-pt="' + k + '"]'); if (el) el.textContent = text; };
      put("down", bps(l.down)); put("up", bps(l.up)); put("util_down", pct(l.util_down)); put("util_up", pct(l.util_up));
      if (l.at) put("at", l.at);
      var st = scope.querySelector('[data-pt="status"]');
      if (st) { st.textContent = l.status.charAt(0).toUpperCase() + l.status.slice(1); st.className = "pill " + ({ up: "ok", down: "bad" }[l.status] || "gray"); }
      var u = scope.querySelector('[data-pt="util_down"]');
      if (u && u.classList.contains("util")) u.classList.toggle("busy", !!l.busy);
    }
    function load() {
      fetch(box.dataset.ptSrc, { credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          if (list) {
            d.ports.forEach(function (l) { var row = list.querySelector('[data-pt-row="' + l.id + '"]'); if (row) setCells(row, l); });
            Object.keys(d.summary).forEach(function (k) {
              var el = document.querySelector('[data-pt-sum="' + k + '"]');
              if (el) el.textContent = /^total_/.test(k) ? bps(d.summary[k]) : d.summary[k];
            });
          } else {
            setCells(port, d.live);
            var pk = port.querySelector('[data-pt="peak"]'); if (pk) pk.textContent = bps(d.peak.down);
            [["pt-traffic", d.traffic], ["pt-util", d.util]].forEach(function (c) {
              var src = document.getElementById(c[0]), host = document.getElementById(c[0] + "-chart");
              if (src && host && c[1] && window.IspCharts) { src.textContent = JSON.stringify(c[1]); window.IspCharts.draw(host); }
            });
          }
        })
        .catch(function () { /* the next round tries again */ });
    }
    function start() { stop(); timer = setInterval(load, every); }
    function stop() { if (timer) { clearInterval(timer); timer = null; } }
    document.addEventListener("visibilitychange", function () { if (document.hidden) stop(); else { load(); start(); } });
    start();
  })();
  var id = (location.hash || "").slice(1);
  if (/^(done|upd)-\d+$/.test(id)) {
    var d = document.getElementById(id);
    if (d && d.showModal) { try { d.showModal(); } catch (e) {} }
  }
})();

/* many-choice dropdown: a <select multiple data-msel="Select ..."> shows as one dropdown with ticks, a search box and
   Select all / Clear. The hidden select keeps the real value, so the form posts exactly what is ticked. */
(function () {
  function build(sel) {
    if (sel.dataset.mselDone) return;
    sel.dataset.mselDone = "1";
    var wrap = document.createElement("div"); wrap.className = "msel";
    var btn = document.createElement("button"); btn.type = "button"; btn.className = "msel-btn";
    btn.setAttribute("aria-haspopup", "true"); btn.setAttribute("aria-expanded", "false");
    if (sel.id) {
      var lab = document.querySelector('label[for="' + sel.id + '"]');
      btn.id = sel.id + "-btn";
      if (lab) lab.htmlFor = btn.id;
    }
    var pop = document.createElement("div"); pop.className = "msel-pop"; pop.hidden = true;
    var q = null;
    if (sel.options.length > 6) {
      q = document.createElement("input"); q.type = "search"; q.className = "msel-q"; q.placeholder = "Search...";
      q.setAttribute("aria-label", "Search"); pop.appendChild(q);
    }
    var tools = document.createElement("div"); tools.className = "msel-tools";
    var all = document.createElement("button"); all.type = "button"; all.textContent = "Select all";
    var none = document.createElement("button"); none.type = "button"; none.textContent = "Clear";
    tools.appendChild(all); tools.appendChild(none);
    var list = document.createElement("div"); list.className = "msel-list";
    var boxes = [];
    Array.prototype.forEach.call(sel.options, function (o) {
      var l = document.createElement("label"), c = document.createElement("input");
      c.type = "checkbox";
      c.addEventListener("change", function () { o.selected = c.checked; paint(); });
      l.appendChild(c); l.appendChild(document.createTextNode(o.text));
      list.appendChild(l); boxes.push({ o: o, c: c, l: l });
    });
    if (!boxes.length) { var e = document.createElement("p"); e.className = "muted msel-empty"; e.textContent = "Nothing to pick."; list.appendChild(e); }
    else pop.appendChild(tools);
    pop.appendChild(list);
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel); wrap.appendChild(btn); wrap.appendChild(pop);

    function paint() {
      var picked = [];
      boxes.forEach(function (b) { b.c.checked = b.o.selected; if (b.o.selected) picked.push(b.o.text); });
      btn.classList.toggle("placeholder", !picked.length);
      btn.textContent = !picked.length ? (sel.dataset.msel || "All") : picked.length <= 2 ? picked.join(", ") : picked.length + " selected";
      btn.title = picked.join(", ");
    }
    function shown(b) { return !b.l.hidden; }
    function open(on) {
      pop.hidden = !on; btn.setAttribute("aria-expanded", on ? "true" : "false");
      wrap.classList.remove("up");
      if (on) {
        // near the bottom of a dialog (or the screen) the list opens upward, so it is not cut off
        var box = wrap.closest(".modal-body"), r = btn.getBoundingClientRect();
        var lo = box ? box.getBoundingClientRect().bottom : window.innerHeight;
        var hi = box ? box.getBoundingClientRect().top : 0;
        var below = lo - r.bottom, above = r.top - hi;
        if (below < pop.offsetHeight + 8 && above > below) wrap.classList.add("up");
        if (q) { q.value = ""; filter(); q.focus(); } else if (boxes[0]) boxes[0].c.focus();
      }
    }
    function filter() {
      var t = q ? q.value.trim().toLowerCase() : "";
      boxes.forEach(function (b) { b.l.hidden = !!t && b.o.text.toLowerCase().indexOf(t) < 0; });
    }
    btn.addEventListener("click", function () { open(pop.hidden); });
    if (q) q.addEventListener("input", filter);
    all.addEventListener("click", function () { boxes.forEach(function (b) { if (shown(b)) b.o.selected = true; }); paint(); });
    none.addEventListener("click", function () { boxes.forEach(function (b) { b.o.selected = false; }); paint(); });
    document.addEventListener("click", function (ev) { if (!pop.hidden && !wrap.contains(ev.target)) open(false); });
    wrap.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !pop.hidden) { ev.preventDefault(); ev.stopPropagation(); open(false); btn.focus(); }
    });
    if (sel.form) {
      sel.form.addEventListener("filled", paint);
      sel.form.addEventListener("reset", function () { setTimeout(paint, 0); });
    }
    paint();
  }
  Array.prototype.forEach.call(document.querySelectorAll("select[multiple][data-msel]"), build);
})();

/* S5b: the bKash TrxID box of a payment form is shown (and required) only while the chosen method is bKash. The server checks it anyway. */
(function () {
  "use strict";
  function sync(form) {
    var box = form.querySelector("[data-trx-box]");
    if (!box) { return; }
    var sel = form.querySelector("select[name=method]"), val = "", usable = true;
    if (sel) { val = sel.value; usable = !sel.disabled; }
    else { var r = form.querySelector("input[name=method]:checked"); val = r ? r.value : ""; }
    var fp = form.querySelector("input[name=from_parent]");           /* a seller giving from their own balance is a transfer: no TrxID */
    var fromSeller = !!(fp && fp.checked && !fp.closest(".hide"));
    var on = usable && String(val).toLowerCase() === "bkash" && !fromSeller;
    box.hidden = !on;
    var inp = box.querySelector("input");
    if (inp) { inp.required = on; inp.disabled = !on; }
  }
  document.addEventListener("change", function (e) {
    var f = e.target.closest && e.target.closest("form");
    if (f && (e.target.name === "method" || e.target.name === "from_parent")) { sync(f); }
  });
  document.addEventListener("click", function (e) {            /* dialogs opened by a button: re-check once they are open */
    var f = e.target.closest && e.target.closest("[data-open],[data-mass-open]");
    if (f) { window.setTimeout(function () { Array.prototype.forEach.call(document.querySelectorAll("form"), sync); }, 0); }
  });
  Array.prototype.forEach.call(document.querySelectorAll("form"), sync);
})();

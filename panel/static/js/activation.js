/* Subscriber Activation window: search the customer, pick the package, show profile and package details. */
(function () {
  var form = document.getElementById("act-form");
  if (!form) return;
  var $ = function (id) { return document.getElementById(id); };
  var user = $("act-user"), plan = $("act-plan"), amt = $("act-amt");
  var chosen = null, timer = null, seq = 0, quote = null;   // quote: {price, balance} for the chosen customer + package
  var leaves = 0;                                           // what leaves the seller's balance in all, as shown (showCost)
  var cost = null;                                          // what the seller pays for it (server: mod_subs.charge_info)
  var cur = form.dataset.currency || "";

  function money(n) { return Number(n || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function plural(n, w) { return n + " " + w + (n === 1 ? "" : "s"); }
  // a date as yyyy-mm-dd in the browser's own time zone (toISOString is UTC: before 6 AM in Dhaka it gave yesterday)
  function ymd(d) { return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2); }

  // --- toggles
  function syncToggles() {
    var custom = !!($("act-custom") && $("act-custom").checked), paying = $("act-paytog").checked;
    $("act-exp-box").hidden = !custom;
    $("act-exp").disabled = !custom; $("act-exp").required = custom;
    var t = $("act-exp-time");
    if (t) t.disabled = !custom;
    if (custom) setDefaultExpiry();
    if (t && custom && !t.value) { var d = new Date(); t.value = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2); }
    $("act-pay").hidden = !paying;
    ["act-method", "act-amt", "act-note"].forEach(function (i) { $(i).disabled = !paying; });
    var fromBal = fromBalance();
    var was = amt.disabled;
    amt.disabled = !paying || fromBal;            // paid from the balance: nothing is received
    amt.required = paying && !fromBal;
    // the box opens again (Subscriber balance -> cash, Payment back on): the price, not a left-over 0 that would
    // quietly take the whole price from the customer's balance
    if (was && !amt.disabled && quote && !(Number(amt.value) > 0)) amt.value = Number(quote.price).toFixed(2);
    showMoney();
  }
  function fromBalance() { return !$("act-paytog").checked || $("act-method").value === "balance"; }
  // Custom Expiry starts on the customer's current expiry date and time (while it has not passed). Keeping that date and
  // changing only the time costs nothing; a later date is charged pro rata (server: mod_subs._time_only)
  var expAuto = false;
  function setDefaultExpiry() {
    var e = $("act-exp"), t = $("act-exp-time");
    if (!chosen || !chosen.time_only_ok || !chosen.expiry_iso) { if (expAuto) { e.value = ""; expAuto = false; } return; }
    if (e.value && !expAuto) return;                       // a date the person picked stays
    e.value = chosen.expiry_iso; expAuto = true;
    if (t && chosen.expiry_time) t.value = chosen.expiry_time;
  }
  // bKash the administrator books for a reseller's customer is on the company's number (server: core.company_bkash)
  function companyBkash() { return form.dataset.adminFree === "1" && !fromBalance() && $("act-method").value === "bKash" && !!cost && !cost.mine; }
  function timeOnly() { return !!(quote && quote.timeOnly); }
  // the administrator's custom expiry with Payment off: only the date moves (server: mod_subs.subscriber_activate)
  function adminFree() { return form.dataset.adminFree === "1" && !!($("act-custom") && $("act-custom").checked) && !$("act-paytog").checked; }

  // --- what the customer pays and how their balance changes (server rules: mod_subs.subscriber_activate)
  function showMoney() {
    showCost();
    var box = $("act-money");
    box.classList.remove("bad");
    if ($("act-end-help")) $("act-end-help").hidden = !!(quote && quote.sw);     // a package change keeps the expiry
    if (!quote || quote.price === null) { box.hidden = true; return; }
    var p = Number(quote.price), b = Number(quote.balance), txt, after;
    // another package while the present one runs: only the difference for the days left (server: mod_subs.plan_switch)
    var what = quote.sw ? "Price difference for the " + plural(quote.sw, "day") + " left " : "Package price ";
    if (timeOnly()) {
      box.textContent = "Same date: only the expiry time changes. Nothing is charged; the subscriber balance stays " + cur + " " + money(b) + ".";
      box.hidden = false; return;
    }
    if (adminFree()) {
      box.textContent = "Custom expiry by the administrator: the customer is not charged. Subscriber balance stays " + cur + " " + money(b) + ".";
      box.hidden = false; return;
    }
    if (fromBalance()) {
      after = b - p;
      txt = what + cur + " " + money(p) + " is taken from the subscriber balance (" + cur + " " + money(b) + " → " + cur + " " + money(after) + ").";
      if (quote.cover && after < -0.005) {      // the seller puts in what is missing (server: mod_subs.activate_one, cover)
        after = 0; b = Math.max(0, b);
        txt = what + cur + " " + money(p) + ": " + cur + " " + money(b) + " from the subscriber balance, the missing " + cur + " " + money(p - b) + " from " +
          (cost && cost.mine ? "your" : quote.cover + "'s") + " balance.";
      }
    } else {
      var diff = Number(amt.value || 0) - p;
      after = b + diff;
      if (Math.abs(diff) < 0.005) txt = what + cur + " " + money(p) + ". Subscriber balance stays " + cur + " " + money(b) + ".";
      else if (diff > 0) txt = what + cur + " " + money(p) + ". The extra " + cur + " " + money(diff) + " goes to the subscriber balance (" + cur + " " + money(b) + " → " + cur + " " + money(after) + ")" +
        (quote.extra && !companyBkash() ? " and is taken from " + (cost && cost.mine ? "your" : quote.extra + "'s") + " balance." : ".");
      else txt = what + cur + " " + money(p) + ". The missing " + cur + " " + money(-diff) + " is taken from the subscriber balance (" + cur + " " + money(b) + " → " + cur + " " + money(after) + ").";
    }
    if (after < -0.005) { txt += " The balance is too low: take more cash or add balance first."; box.classList.add("bad"); }
    if (quote.sw) txt += " Only the package changes, the expiry stays." + (p ? "" : " Nothing is returned for a cheaper package.");
    box.textContent = txt;
    box.hidden = false;
  }
  // what the seller pays: their package cost, less what they already paid as this customer's balance (mod_subs.charge_seller)
  function showCost() {
    leaves = 0;
    if (!cost || !quote) return;
    var box = $("act-charge"), c = cost, p = Number(quote.price || 0), used = 0;
    if (!timeOnly() && !adminFree()) used = fromBalance() ? Math.min(p, Math.max(0, Number(quote.balance || 0))) : Math.max(0, p - Number(amt.value || 0));
    var held = !timeOnly() && companyBkash() ? Math.min(p, Number(amt.value || 0)) : 0;
    var paid = Math.min(Number(c.given || 0), used) + held, net = Math.round((paid - c.cost) * 100) / 100;
    var bal = " (balance " + cur + " " + money(c.balance) + ").", low = net < 0 && c.balance < -net, txt;
    var short = quote.cover && fromBalance() && !timeOnly() && !adminFree() ? Math.max(0, p - used) : 0, gain = Math.round((net + short) * 100) / 100;
    if (short > 0.005 && net < 0) txt = "In all " + cur + " " + money(-net) + " leaves " + (c.mine ? "your" : c.who + "'s") + " balance: the missing " + cur + " " + money(short) +
      (gain > 0 ? " less " + cur + " " + money(gain) + " profit" : gain < 0 ? " and " + cur + " " + money(-gain) + " for the package cost" : "") + bal;
    else if (paid <= 0) txt = (c.mine ? "Takes " : c.who + " pays ") + cur + " " + money(c.cost) + (c.mine ? " from your balance" : " from their balance") + bal;
    else {
      txt = cur + " " + money(paid) + (held ? " is with the company (bKash)" : " of the subscriber balance is already paid to the company (top-ups, bKash SMS)") + ", so the package cost (" +
        cur + " " + money(c.cost) + ") is not taken again. ";
      if (net > 0) txt += (c.mine ? "You get " : c.who + " gets ") + cur + " " + money(net) + " back as profit" + bal;
      else if (net < 0) txt += (c.mine ? "You pay" : c.who + " pays") + " only the rest, " + cur + " " + money(-net) + bal;
    }
    leaves = Math.max(0, -net);
    box.textContent = txt + (low ? " Balance is too low." : "");
    box.classList.toggle("bad", low);
    box.hidden = false;
  }
  if ($("act-custom")) $("act-custom").addEventListener("change", syncToggles);
  $("act-paytog").addEventListener("change", syncToggles);

  // --- profile card
  function showProfile() {
    var s = chosen;
    if ($("act-info")) $("act-info").hidden = !s;
    $("inf-avatar").textContent = s ? s.username.charAt(0).toUpperCase() : "?";
    $("inf-user").textContent = s ? s.username : "—";
    $("inf-id").textContent = s ? "ID " + (s.code || s.id) : "";
    var st = $("inf-state");
    st.textContent = "";
    if (s) {
      var b = document.createElement("span");
      b.className = "badge " + (s.state === "active" ? "ok" : s.state === "expired" ? "warn" : "bad");
      b.textContent = s.state.charAt(0).toUpperCase() + s.state.slice(1);
      st.appendChild(b);
    } else st.textContent = "—";
    $("inf-exp").textContent = s ? (s.expiry ? "Expires " + s.expiry : "No expiry date") : "Account Status";
  }

  // --- package card, amount and what the seller pays
  function showPackage() {
    var o = plan.options[plan.selectedIndex];
    var has = o && o.value;
    $("pk-name").textContent = has ? o.dataset.name : "Package";
    if (!has) { $("pk-dur").textContent = "—"; $("pk-time").textContent = "—"; return; }
    var days = parseInt(o.dataset.days, 10) || 0, n = parseInt(o.dataset.dur, 10) || 0, t = o.dataset.dtype;
    var words = { day: "Day", week: "Week", month: "Month", year: "Year" };
    $("pk-dur").textContent = (n && words[t]) ? plural(n, words[t]) : plural(days, "Day");
    showEnds();
    // the amount waits for this customer's own price (showCharge asks the server): never the package's list price, which
    // is not what a reseller's customer pays
    if (!amt.disabled && !quote) amt.value = "";
  }
  // "New expiry": when the account ends after this activation, as the server works it out (calendar months, the
  // package's fixed day / time, counted from the current expiry while it is still running)
  var ends = null;
  function showEnds() {
    var el = $("pk-time");
    var customOn = !!($("act-custom") && $("act-custom").checked);
    if (!chosen) el.textContent = "Pick a subscriber";
    else if (customOn && !$("act-exp").value) el.textContent = "Pick the expiry date";
    else el.textContent = ends ? ends.text + (ends.sw ? " (stays the same)" : ends.days === 0 ? " (only the time changes)" : " (" + plural(ends.days, "day") + ")") : "—";
  }
  function showCharge() {
    var box = $("act-charge");
    box.hidden = true; box.classList.remove("bad");
    quote = null; ends = null; cost = null; showMoney(); showEnds();
    if (!chosen || !plan.value) return;
    var my = ++seq;
    var custom = $("act-custom") && $("act-custom").checked && $("act-exp").value;
    var tm = $("act-exp-time");
    fetch(form.dataset.charge + "?u=" + encodeURIComponent(chosen.username) + "&plan=" + encodeURIComponent(plan.value) +
          (custom ? "&exp=" + encodeURIComponent($("act-exp").value) + (tm && tm.value ? "&t=" + encodeURIComponent(tm.value) : "") : ""),
          { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (my !== seq) return;
        ends = d.ends ? { text: d.ends, days: d.days, sw: d["switch"] || 0 } : null;
        showEnds();
        if (d.price !== null && d.price !== undefined) {
          quote = { price: d.price, balance: d.balance || 0, timeOnly: !!d.time_only, sw: d["switch"] || 0, cover: d.cover || "", extra: d.extra || "" };
          if (!amt.disabled) amt.value = Number(d.price).toFixed(2);
          showMoney();
        }
        if (d.error) { box.textContent = d.error; box.classList.add("bad"); box.hidden = false; return; }
        if (!d.charge) return;
        cost = d.charge;
        showMoney();
      }).catch(function () {});
  }
  function minExpiry() {
    if (chosen && chosen.time_only_ok && chosen.expiry_iso) { $("act-exp").min = chosen.expiry_iso; return; }   // same date = time only
    var d = new Date(); d.setDate(d.getDate() + 1);
    if (chosen && chosen.expiry_iso) {
      var p = chosen.expiry_iso.split("-"), e = new Date(+p[0], +p[1] - 1, +p[2] + 1);   // local date, not UTC midnight
      if (e > d) d = e;
    }
    $("act-exp").min = ymd(d);
  }

  function choose(s) {
    chosen = s;
    var seen = $("act-seen");       // the expiry this page showed for the chosen customer: the server refuses the form if it moved meanwhile
    if (seen) { seen.value = s ? (s.expiry_iso || "") : ""; seen.disabled = !s; }
    var seenPlan = $("act-seen-plan");     // and the package, for the same reason
    if (seenPlan) { seenPlan.value = s ? (s.plan_id || "") : ""; seenPlan.disabled = !s; }
    if (s && s.plan_id) {
      for (var i = 0; i < plan.options.length; i++) if (plan.options[i].value === String(s.plan_id)) { plan.selectedIndex = i; break; }
    }
    if (expAuto) { $("act-exp").value = ""; expAuto = false; }
    if ($("act-custom") && $("act-custom").checked) setDefaultExpiry();
    showProfile(); showPackage(); showCharge(); minExpiry();
  }

  // --- search as you type (a list under the box: username, name, phone, status)
  var box = $("act-list"), items = [], hi = -1;
  function open(on) { box.hidden = !on; user.setAttribute("aria-expanded", on ? "true" : "false"); }
  function row(text, cls) { var li = document.createElement("li"); li.className = cls || "none"; li.textContent = text; return li; }
  function render(rows, msg) {
    items = rows; hi = rows.length ? 0 : -1; box.textContent = "";
    if (!rows.length) box.appendChild(row(msg || "No subscriber found."));
    rows.forEach(function (s, i) {
      var li = document.createElement("li"), g = document.createElement("span"), b = document.createElement("b"), sm = document.createElement("small"), bd = document.createElement("span");
      li.setAttribute("role", "option"); g.className = "grow"; b.textContent = s.username;
      sm.textContent = [s.name, s.phone].filter(Boolean).join(" \u00b7 ");
      bd.className = "badge " + (s.state === "active" ? "ok" : s.state === "expired" ? "warn" : "bad");
      bd.textContent = s.state.charAt(0).toUpperCase() + s.state.slice(1);
      g.appendChild(b); if (sm.textContent) g.appendChild(sm); li.appendChild(g); li.appendChild(bd);
      li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(s); });
      box.appendChild(li);
    });
    mark(); open(true);
    var typed = user.value.trim().toLowerCase();
    var exact = rows.filter(function (s) { return s.username.toLowerCase() === typed; })[0];
    if (exact && !chosen) choose(exact);
  }
  function mark() {
    Array.prototype.forEach.call(box.querySelectorAll("li[role=option]"), function (li, i) {
      li.classList.toggle("on", i === hi); li.setAttribute("aria-selected", i === hi ? "true" : "false");
      if (i === hi && li.scrollIntoView) li.scrollIntoView({ block: "nearest" });
    });
  }
  function pick(s) { user.value = s.username; user.setCustomValidity(""); open(false); choose(s); }
  function search(v) {
    var my = ++seq2;
    return fetch(form.dataset.lookup + "?q=" + encodeURIComponent(v), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) { return my === seq2 ? (d.items || []) : null; });
  }
  var seq2 = 0;
  user.addEventListener("input", function () {
    user.setCustomValidity("");
    if (chosen && user.value.trim().toLowerCase() !== chosen.username.toLowerCase()) choose(null);
    clearTimeout(timer);
    var v = user.value.trim();
    if (v.length < 2) { open(false); return; }
    timer = setTimeout(function () {
      search(v).then(function (rows) { if (rows) render(rows); })
        .catch(function () { render([], "Search failed. Reload the page and try again."); });
    }, 200);
  });
  user.addEventListener("keydown", function (e) {
    if (box.hidden || !items.length) return;
    if (e.key === "ArrowDown") { hi = (hi + 1) % items.length; mark(); e.preventDefault(); }
    else if (e.key === "ArrowUp") { hi = (hi - 1 + items.length) % items.length; mark(); e.preventDefault(); }
    else if (e.key === "Enter" && hi >= 0) { e.preventDefault(); pick(items[hi]); }
    else if (e.key === "Escape") { open(false); }
  });
  user.addEventListener("blur", function () { setTimeout(function () { open(false); }, 120); });
  user.addEventListener("focus", function () { if (items.length && !chosen && user.value.trim().length >= 2) open(true); });
  plan.addEventListener("change", function () { showPackage(); showCharge(); });

  // Activate: a username that was typed in full (not picked from the list) is looked up first, then the form is sent.
  var submitting = false;
  var printing = false;
  // the balance is short and a seller puts in the rest: ask first, and tell the server which amount was agreed to
  function shortBy() {
    if (!quote || !quote.cover || quote.price === null || !fromBalance() || timeOnly() || adminFree()) return 0;
    return Math.max(0, Math.round((Number(quote.price) - Math.max(0, Number(quote.balance || 0))) * 100) / 100);
  }
  function send() {
    var short = shortBy(), who = cost && cost.mine ? "your" : quote && quote.cover + "'s";
    $("act-cover").value = "";
    if (short < 0.01) { go(); return; }
    var text = "The subscriber balance is " + cur + " " + money(short) + " short. The rest is taken from " + who + " balance" +
      (leaves > 0 ? ": " + cur + " " + money(leaves) + " leaves it in all (after the profit)" : "") + ". The customer will owe " + cur + " " + money(short) + " (Customer Baki). Continue?";
    var run = function () { $("act-cover").value = short.toFixed(2); go(); };
    if (window.panelConfirm) window.panelConfirm(text, run); else if (window.confirm(text)) run();
  }
  function go() {
    $("act-print").disabled = !printing; submitting = true;
    Array.prototype.forEach.call(form.querySelectorAll("button[type=submit]"), function (b) { b.disabled = true; b.classList.add("busy"); });
    form.submit();
  }
  window.addEventListener("pageshow", function () {     // back button: the page comes back from the cache usable again
    submitting = false;
    Array.prototype.forEach.call(form.querySelectorAll("button[type=submit]"), function (b) { b.disabled = false; b.classList.remove("busy"); });
  });
  function needPackage() {
    if (plan.value) return false;
    plan.setCustomValidity("Select a package."); plan.reportValidity(); return true;
  }
  plan.addEventListener("change", function () { plan.setCustomValidity(""); });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    if (submitting) return;
    printing = !!(e.submitter && e.submitter.name === "print");
    if (chosen) { if (!needPackage()) send(); return; }
    var v = user.value.trim();
    if (!v) { user.reportValidity(); return; }
    search(v).then(function (rows) {
      var hit = (rows || []).filter(function (s) { return s.username.toLowerCase() === v.toLowerCase(); })[0];
      if (!hit) { user.setCustomValidity("No subscriber with that username. Pick one from the list."); user.reportValidity(); return; }
      pick(hit);
      if (!needPackage()) send();
    }).catch(function () { user.setCustomValidity("Could not check the username. Reload the page and try again."); user.reportValidity(); });
  });
  $("act-paytog").addEventListener("change", function () { if (this.checked) showPackage(); showMoney(); });
  $("act-method").addEventListener("change", syncToggles);
  amt.addEventListener("input", showMoney);
  $("act-exp").addEventListener("change", function () { expAuto = !!(chosen && this.value === chosen.expiry_iso); showCharge(); });
  if ($("act-exp-time")) $("act-exp-time").addEventListener("change", showCharge);
  if ($("act-custom")) $("act-custom").addEventListener("change", showCharge);

  syncToggles();
  if (user.value) {
    search(user.value.trim()).then(function (rows) {
      var h = (rows || []).filter(function (s) { return s.username.toLowerCase() === user.value.trim().toLowerCase(); })[0];
      if (h) choose(h);
    }).catch(function () {});
  } else showProfile();
  showPackage();
})();

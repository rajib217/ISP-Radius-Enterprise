/* Migration window (customer page): shows what the change costs before it is sent. The server works out the same sum again
   (mod_subs.migration_terms, change_package) and refuses the form when it is no longer the one shown here. */
(function () {
  "use strict";
  var form = document.getElementById("migrate-form");
  if (!form) { return; }
  var field = function (n) { return form.querySelector("[name=" + n + "]"); };
  var mg = function (n) { return form.querySelector('[data-mg="' + n + '"]'); };
  var plan = field("plan_id"), method = field("method"), exp = field("expiry"), at = field("expiry_time");
  var seen = field("seen_price"), cover = field("cover_ok"), note = mg("note"), send = form.querySelector("button[type=submit]");
  var cur = form.dataset.currency + " ", quote = null, asked = 0;
  function money(n) { return Number(n || 0).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
  function r2(n) { return Math.round(n * 100) / 100; }
  function days(n) { return n + " day" + (n === 1 ? "" : "s"); }
  function row(name, text, value) {
    var el = mg(name);
    el.hidden = !text;
    el.children[0].textContent = text || ""; el.children[1].textContent = value || "";
  }
  function per(p, n) { return money(p.price) + " \u00f7 " + p.days + " \u00d7 " + n; }
  function clear(text) {
    mg("line").hidden = mg("sum").hidden = true;
    note.textContent = text; send.disabled = true;
  }
  function show() {
    seen.value = ""; cover.value = "";
    if (plan.value === form.dataset.plan) {
      mg("name").textContent = "Choose one above"; mg("full").textContent = ""; mg("for").textContent = "\u00a0";
      clear("This is the present package: choose another one."); return;
    }
    if (!quote) { return; }
    if (quote.error) { clear(quote.error); return; }
    var left = quote.switch, extra = quote.extra, total = Number(quote.price || 0), n = quote.new, o = quote.old;
    seen.value = total.toFixed(2);
    send.disabled = false;
    mg("name").textContent = n.name; mg("full").textContent = money(n.price);
    mg("for").textContent = n.days + " days" + (left + extra ? ", for the " + days(left + extra) + " ahead" : "");
    if (!left && !extra) {
      clear("No days are left to charge for, so only the package changes and nothing is paid now. The next activation costs the full price." +
        (exp ? " Pick an expiry date to pay for those days now." : ""));
      send.disabled = false; return;
    }
    mg("line").hidden = mg("sum").hidden = false;
    mg("days").textContent = days(left + extra) + " on " + n.name;
    mg("ends").textContent = quote.ends;
    // the difference is rounded once, so the old package's line is what is left of it: the lines always add up
    var part = r2(n.price / n.days * left), cheaper = !!(left && o && quote.diff <= 0);
    row("row-new", left ? n.name + ", " + days(left) + " left: " + per(n, left) : "", money(part));
    row("row-old", left && o ? o.name + ", " + days(left) + " left: " + per(o, left) : "",
      "\u2212 " + money(cheaper && o ? o.price / o.days * left : part - quote.diff));
    row("row-extra", extra ? n.name + ", " + days(extra) + (left ? " more: " : ": ") + per(n, extra) : "", (left ? "+ " : "") + money(total - quote.diff));
    mg("total").textContent = cur + money(total);
    row("row-cost", quote.charge ? "Package cost of " + quote.charge.who : "", quote.charge ? money(quote.charge.cost) : "");
    var text = cheaper ? "The new package is not dearer: the days left cost nothing and nothing is returned. " : "";
    if (method.value === "balance" && total > 0) {
      var have = Number(quote.balance || 0), short = r2(total - Math.max(have, 0));
      text += "Subscriber balance: " + cur + money(have) + ". ";
      if (short > 0 && quote.cover) {
        cover.value = short.toFixed(2);
        text += "It is " + cur + money(short) + " short: Migrate takes that from the balance of " + quote.cover + ", and the customer owes it (Customer Baki). ";
      } else if (short > 0) { text += "It is " + cur + money(short) + " short: add balance first, or choose Cash received. "; send.disabled = true; }
    }
    note.textContent = text + "The new speed applies at the customer's next login.";
  }
  function ask() {
    var n = ++asked;
    quote = null; show();
    if (plan.value === form.dataset.plan) { return; }
    note.textContent = "Working out the price..."; send.disabled = true;
    fetch(form.dataset.charge + "?u=" + encodeURIComponent(form.dataset.u) + "&mig=1&plan=" + encodeURIComponent(plan.value) +
        "&exp=" + encodeURIComponent(exp ? exp.value : "") + "&t=" + encodeURIComponent(at ? at.value : ""), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) { throw new Error(r.status); } return r.json(); })
      .then(function (j) { if (n === asked) { quote = j; show(); } })
      .catch(function () { if (n === asked) { clear("The price could not be read. Reload the page and try again."); } });
  }
  [plan, exp, at].forEach(function (el) { if (el) { el.addEventListener("change", ask); } });
  method.addEventListener("change", show);
  form.addEventListener("filled", ask);
  ask();
})();

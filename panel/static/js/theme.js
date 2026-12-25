/* Settings > Theme Settings: keep the colour wheel and the hex box the same, and show the choice on this page before it is saved. */
(function () {
  "use strict";
  var form = document.getElementById("theme-form"), out = document.getElementById("theme-css");
  if (!form || !out) return;
  var root = document.documentElement, own = form.querySelector("[data-th-side-own]"), timer, turn = 0;
  function full(v) {
    v = v.trim().replace(/^#/, "");
    if (/^[0-9a-f]{3}$/i.test(v)) v = v.replace(/./g, "$&$&");
    return /^[0-9a-f]{6}$/i.test(v) ? "#" + v.toUpperCase() : "";
  }
  function sideOwn() { own.hidden = form.elements.theme_side.value !== "custom"; }
  function preview() {
    sideOwn();
    clearTimeout(timer);
    timer = setTimeout(function () {
      var mine = ++turn, ask = new URLSearchParams();
      new FormData(form).forEach(function (v, k) { if (k.indexOf("theme_") === 0) ask.append(k, v); });
      fetch(form.dataset.preview + "?" + ask, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
        if (!d || mine !== turn) return;
        out.textContent = d.css;
        root.dataset.color = d.name;
        document.dispatchEvent(new Event("themechange"));
      }).catch(function () {});
    }, 120);
  }
  function set(key, hex) {
    form.elements[key].value = hex;
    form.querySelector('[data-th-wheel="' + key + '"]').value = hex.toLowerCase();
    preview();
  }
  form.querySelectorAll("[data-th-wheel]").forEach(function (w) {
    var key = w.dataset.thWheel, box = form.elements[key];
    w.addEventListener("input", function () { set(key, w.value.toUpperCase()); });
    box.addEventListener("input", function () { var h = full(box.value); if (h) { w.value = h.toLowerCase(); preview(); } });
  });
  form.querySelectorAll("[data-th-ready]").forEach(function (b) { b.addEventListener("click", function () { set("theme_accent", b.dataset.thReady); }); });
  form.addEventListener("change", function (e) { if (e.target.type === "radio") preview(); });
  /* the side menu moves only when its own choice is clicked: a colour must not undo what the collapse button did in this browser */
  form.querySelectorAll('[name="theme_sidebar"]').forEach(function (r) {
    r.addEventListener("change", function () {
      root.classList.toggle("side-off", r.value === "collapsed");
      document.dispatchEvent(new Event("sidechange"));
    });
  });
  sideOwn();
})();

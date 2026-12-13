/* Logs > RADIUS logins: every 5 seconds asks for the logins newer than the last one seen, with the same filters. */
(function () {
  "use strict";
  var body = document.getElementById("rl-rows"), btn = document.getElementById("rl-pause"), state = document.getElementById("rl-state");
  if (!body || !body.dataset.liveUrl) return;
  var last = body.dataset.last, paused = false, stopped = false, busy = false, KEEP = 300;
  var url = body.dataset.liveUrl;
  function say(t) { if (state && state.textContent !== t) state.textContent = t; }
  function tick() {
    if (paused || stopped || busy || document.hidden) return;
    busy = true;
    fetch(url + (url.indexOf("?") < 0 ? "?" : "&") + "after=" + last, { credentials: "same-origin" })
      .then(function (r) {
        var id = r.headers.get("X-Last-Id");
        if (r.redirected || r.status === 403) { stopped = true; say("Stopped: reload the page to sign in again"); return null; }
        if (!r.ok || !id) throw new Error("no answer");
        return r.text().then(function (html) {
          last = id;
          if (html.trim()) {
            body.insertAdjacentHTML("afterbegin", html);
            while (body.rows.length > KEEP) body.deleteRow(-1);
            document.getElementById("rl-wrap").hidden = false;
            document.getElementById("rl-empty").hidden = true;
          }
          if (!paused) say("Live: new logins appear by themselves");
        });
      })
      .catch(function () { say("No answer from the panel, trying again"); })
      .then(function () { busy = false; });
  }
  if (btn) btn.addEventListener("click", function () {
    paused = !paused;
    btn.setAttribute("aria-pressed", paused ? "true" : "false");
    btn.querySelector("span").textContent = paused ? "Resume" : "Pause";
    if (stopped) return;
    say(paused ? "Paused" : "Live: new logins appear by themselves");
    tick();
  });
  document.addEventListener("visibilitychange", tick);
  setInterval(tick, 5000);
})();

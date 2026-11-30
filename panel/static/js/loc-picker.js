/* Pick a customer's location on a free map (OpenStreetMap tiles, no library, no API key).
   "Pick on map" opens the map under the location box; tapping the house puts the pin there and writes
   "lat, lng" into the box. Typing or pasting a position (or "Use my location") moves the pin. The person still
   presses Save. Tiles load only once the map is opened. */
(function () {
  "use strict";
  var TILE = 256, MINZ = 3, MAXZ = 19;
  function tileUrl(z, x, y) { return "https://tile.openstreetmap.org/" + z + "/" + x + "/" + y + ".png"; }
  function project(lat, lng, z) {
    var s = TILE * Math.pow(2, z), sin = Math.sin(Math.max(Math.min(lat, 85), -85) * Math.PI / 180);
    return { x: (lng + 180) / 360 * s, y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * s };
  }
  function unproject(x, y, z) {
    var s = TILE * Math.pow(2, z), n = Math.PI - 2 * Math.PI * y / s;
    return { lat: 180 / Math.PI * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n))), lng: x / s * 360 - 180 };
  }
  function parse(text) {             // "23.8103, 90.4125" or a link holding "@23.81,90.41" / "q=23.81,90.41"
    var m = /(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)/.exec(text || "");
    if (!m) return null;
    var lat = +m[1], lng = +m[2];
    return (lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180 && !(lat === 0 && lng === 0)) ? { lat: lat, lng: lng } : null;
  }
  function json(v) { try { return JSON.parse(v || "null"); } catch (e) { return null; } }

  function start(el, box) {
    var tiles = document.createElement("div"), pinEl = document.createElement("span");
    tiles.className = "cmap-tiles"; pinEl.className = "lmap-pin"; pinEl.hidden = true;
    el.insertBefore(pinEl, el.firstChild); el.insertBefore(tiles, pinEl);
    var pin = parse(box.value) || (function (p) { return p ? { lat: p[0], lng: p[1] } : null; })(json(el.dataset.pin));
    var c = json(el.dataset.centre);
    var view = pin ? { lat: pin.lat, lng: pin.lng, z: 17 } : (c ? { lat: c[0], lng: c[1], z: 14 } : { lat: 23.8103, lng: 90.4125, z: 12 });
    var cache = {};

    function size() { return { w: el.clientWidth, h: el.clientHeight }; }
    function origin() { var p = project(view.lat, view.lng, view.z), s = size(); return { x: p.x - s.w / 2, y: p.y - s.h / 2 }; }
    function draw() {
      var o = origin(), s = size(), z = view.z, n = Math.pow(2, z), want = {};
      var x0 = Math.floor(o.x / TILE), y0 = Math.floor(o.y / TILE), x1 = Math.floor((o.x + s.w) / TILE), y1 = Math.floor((o.y + s.h) / TILE);
      for (var tx = x0; tx <= x1; tx++) {
        for (var ty = Math.max(y0, 0); ty <= Math.min(y1, n - 1); ty++) {
          var key = z + "/" + tx + "/" + ty, img = cache[key];
          if (!img) {
            img = document.createElement("img");
            img.alt = ""; img.draggable = false; img.decoding = "async"; img.referrerPolicy = "strict-origin-when-cross-origin";
            img.onerror = function () { this.style.visibility = "hidden"; };
            img.src = tileUrl(z, ((tx % n) + n) % n, ty);
            cache[key] = img; tiles.appendChild(img);
          }
          img.style.transform = "translate(" + Math.round(tx * TILE - o.x) + "px," + Math.round(ty * TILE - o.y) + "px)";
          want[key] = 1;
        }
      }
      for (var k in cache) { if (!want[k]) { tiles.removeChild(cache[k]); delete cache[k]; } }
      pinEl.hidden = !pin;
      if (pin) { var q = project(pin.lat, pin.lng, z); pinEl.style.transform = "translate(" + Math.round(q.x - o.x) + "px," + Math.round(q.y - o.y) + "px)"; }
    }
    function zoomAt(dz, px, py) {
      var nz = Math.max(MINZ, Math.min(MAXZ, view.z + dz));
      if (nz === view.z) return;
      var s = size(); px = px == null ? s.w / 2 : px; py = py == null ? s.h / 2 : py;
      var o = origin(), at = unproject(o.x + px, o.y + py, view.z), a2 = project(at.lat, at.lng, nz);
      var cc = unproject(a2.x - px + s.w / 2, a2.y - py + s.h / 2, nz);
      view = { lat: cc.lat, lng: cc.lng, z: nz }; draw();
    }
    function setPin(lat, lng) {
      pin = { lat: lat, lng: lng };
      box.value = lat.toFixed(6) + ", " + lng.toFixed(6);
      box.dispatchEvent(new Event("change", { bubbles: true }));
      draw();
    }

    var pts = {}, last = null, pinch = null, moved = 0;
    el.addEventListener("pointerdown", function (e) {
      if (e.target.closest(".cmap-zoom, .cmap-attr")) return;
      el.setPointerCapture(e.pointerId); pts[e.pointerId] = { x: e.clientX, y: e.clientY };
      var ids = Object.keys(pts);
      if (ids.length === 1) moved = 0;
      if (ids.length === 2) { var a = pts[ids[0]], b = pts[ids[1]]; pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), z: view.z }; moved = 99; }
      last = { x: e.clientX, y: e.clientY };
    });
    el.addEventListener("pointermove", function (e) {
      if (!pts[e.pointerId]) return;
      pts[e.pointerId] = { x: e.clientX, y: e.clientY };
      var ids = Object.keys(pts);
      if (ids.length === 2 && pinch) {
        var a = pts[ids[0]], b = pts[ids[1]], d = Math.hypot(a.x - b.x, a.y - b.y), r = el.getBoundingClientRect();
        var want = Math.round(pinch.z + Math.log(d / pinch.d) / Math.LN2);
        if (want !== view.z) zoomAt(want - view.z, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top);
        return;
      }
      var dx = e.clientX - last.x, dy = e.clientY - last.y; last = { x: e.clientX, y: e.clientY }; moved += Math.abs(dx) + Math.abs(dy);
      var p = project(view.lat, view.lng, view.z), n = unproject(p.x - dx, p.y - dy, view.z);
      view.lat = n.lat; view.lng = n.lng; draw();
    });
    function up(e) {
      var tap = pts[e.pointerId] && Object.keys(pts).length === 1 && moved < 6 && e.type === "pointerup";
      delete pts[e.pointerId]; if (Object.keys(pts).length < 2) pinch = null; if (!Object.keys(pts).length) last = null;
      if (tap) {                       // a tap (not a drag) puts the pin there
        var r = el.getBoundingClientRect(), o = origin(), at = unproject(o.x + e.clientX - r.left, o.y + e.clientY - r.top, view.z);
        setPin(at.lat, at.lng);
      }
    }
    el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up);
    el.addEventListener("wheel", function (e) {
      e.preventDefault(); var r = el.getBoundingClientRect();
      zoomAt(e.deltaY < 0 ? 1 : -1, e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    el.addEventListener("keydown", function (e) {
      var step = { ArrowLeft: [-80, 0], ArrowRight: [80, 0], ArrowUp: [0, -80], ArrowDown: [0, 80] }[e.key];
      if (step) { e.preventDefault(); var p = project(view.lat, view.lng, view.z), n = unproject(p.x + step[0], p.y + step[1], view.z); view.lat = n.lat; view.lng = n.lng; draw(); }
      else if (e.key === "+" || e.key === "=") zoomAt(1); else if (e.key === "-") zoomAt(-1);
      else if (e.key === "Enter") { e.preventDefault(); setPin(view.lat, view.lng); }     // keyboard: pin at the centre
    });
    el.querySelectorAll("[data-lmap-zoom]").forEach(function (b) { b.addEventListener("click", function () { zoomAt(+b.dataset.lmapZoom); }); });
    box.addEventListener("input", function () {            // typed, pasted or "Use my location": move the pin
      var p = parse(box.value);
      if (!p) return;
      pin = p; view = { lat: p.lat, lng: p.lng, z: Math.max(view.z, 17) }; draw();
    });
    window.addEventListener("resize", draw);
    draw();
  }

  document.querySelectorAll("[data-loc-map]").forEach(function (btn) {
    var scope = btn.closest("form") || document, el = scope.querySelector("[data-loc-picker]"), box = scope.querySelector("[data-loc-input]");
    if (!el || !box) return;
    btn.setAttribute("aria-expanded", "false");
    btn.addEventListener("click", function () {
      el.hidden = !el.hidden;
      btn.setAttribute("aria-expanded", el.hidden ? "false" : "true");
      if (!el.hidden && !el._started) { el._started = true; start(el, box); }
    });
  });
})();

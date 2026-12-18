// The sky simulator page: a sky map, the tours, point and trajectory.
// All sky positions are J2000 degrees. The map uses a stereographic
// projection with north up and east to the left, as on the sky.
(function () {
  "use strict";

  var T = window.SKYSIM_TEXT;
  var RAD = Math.PI / 180;
  var canvas = document.getElementById("sky-map");
  var ctx = canvas.getContext("2d");

  var chart = null;
  var tours = [];
  var state = null;
  var stateAt = 0; // performance.now() of the last state
  var view = { ra: 0, dec: 0, scale: 0 };
  var viewSet = false;
  var clickMode = "none"; // what a click on the map does
  var pendingGoto = null; // a GoTo target that waits for the confirmation
  var waypoints = [];
  var preview = null; // {name, points: [{ra, dec}]}
  var trail = [];
  var TRAIL_MAX = 300;
  // Two waypoints closer than this are one stop (acos is not exact near 1).
  var SAME_DEG = 1e-4;
  var lastRunning = null; // the name of the running simulator, for the tour rows
  var pendingStart = null; // {name, at} from a start until the simulator runs

  // Sky math

  function gmstDeg(ms) {
    var days = (ms - Date.UTC(2000, 0, 1, 12)) / 86400000;
    return mod(280.46061837 + 360.98564736629 * days, 360);
  }

  function mod(a, n) {
    return ((a % n) + n) % n;
  }

  function deviceTime() {
    if (!state) return Date.now();
    return Date.parse(state.utc) + (performance.now() - stateAt);
  }

  function lstDeg() {
    return mod(gmstDeg(deviceTime()) + state.location.lon, 360);
  }

  function altaz(ra, dec, lat, lst) {
    var ha = (lst - ra) * RAD, d = dec * RAD, l = lat * RAD;
    var sinAlt = Math.sin(d) * Math.sin(l) + Math.cos(d) * Math.cos(l) * Math.cos(ha);
    var alt = Math.asin(clamp(sinAlt));
    var az = Math.atan2(-Math.sin(ha) * Math.cos(d),
      Math.sin(d) * Math.cos(l) - Math.cos(d) * Math.sin(l) * Math.cos(ha));
    return { alt: alt / RAD, az: mod(az / RAD, 360) };
  }

  function radecOfAltaz(alt, az, lat, lst) {
    var a = alt * RAD, z = az * RAD, l = lat * RAD;
    var sinDec = Math.sin(a) * Math.sin(l) + Math.cos(a) * Math.cos(l) * Math.cos(z);
    var dec = Math.asin(clamp(sinDec));
    var ha = Math.atan2(-Math.sin(z) * Math.cos(a) * Math.cos(l),
      Math.sin(a) - Math.sin(l) * sinDec);
    return { ra: mod(lst - ha / RAD, 360), dec: dec / RAD };
  }

  function clamp(v) {
    return Math.max(-1, Math.min(1, v));
  }

  function vec(ra, dec) {
    var r = ra * RAD, d = dec * RAD;
    return [Math.cos(d) * Math.cos(r), Math.cos(d) * Math.sin(r), Math.sin(d)];
  }

  function distance(a, b) {
    var va = vec(a.ra, a.dec), vb = vec(b.ra, b.dec);
    return Math.acos(clamp(va[0] * vb[0] + va[1] * vb[1] + va[2] * vb[2])) / RAD;
  }

  // The point at a fraction of the way from a to b on a great circle,
  // as the simulator moves (normalized linear interpolation).
  function between(a, b, f) {
    var va = vec(a.ra, a.dec), vb = vec(b.ra, b.dec);
    var v = [0, 1, 2].map(function (i) { return va[i] + (vb[i] - va[i]) * f; });
    var n = Math.hypot(v[0], v[1], v[2]) || 1;
    return { ra: mod(Math.atan2(v[1], v[0]) / RAD, 360), dec: Math.asin(clamp(v[2] / n)) / RAD };
  }

  // Projection

  function size() {
    return { w: canvas.clientWidth, h: canvas.clientHeight };
  }

  function project(ra, dec, v) {
    v = v || view;
    var d0 = v.dec * RAD, d = dec * RAD, da = (ra - v.ra) * RAD;
    var cosc = Math.sin(d0) * Math.sin(d) + Math.cos(d0) * Math.cos(d) * Math.cos(da);
    if (cosc < -0.6) return null;
    var k = 2 / (1 + cosc);
    var x = k * Math.cos(d) * Math.sin(da);
    var y = k * (Math.cos(d0) * Math.sin(d) - Math.sin(d0) * Math.cos(d) * Math.cos(da));
    var s = size();
    return { x: s.w / 2 - x * v.scale, y: s.h / 2 - y * v.scale };
  }

  function unproject(px, py, v) {
    v = v || view;
    var s = size();
    var x = (s.w / 2 - px) / v.scale, y = (s.h / 2 - py) / v.scale;
    var rho = Math.hypot(x, y);
    if (rho < 1e-9) return { ra: v.ra, dec: v.dec };
    var c = 2 * Math.atan(rho / 2), d0 = v.dec * RAD;
    var dec = Math.asin(clamp(Math.cos(c) * Math.sin(d0) + y * Math.sin(c) * Math.cos(d0) / rho));
    var ra = v.ra * RAD + Math.atan2(x * Math.sin(c),
      rho * Math.cos(d0) * Math.cos(c) - y * Math.sin(d0) * Math.sin(c));
    return { ra: mod(ra / RAD, 360), dec: dec / RAD };
  }

  function fullSkyScale() {
    var s = size();
    // 90 degrees from the center is 2 projection units.
    return Math.min(s.w, s.h) / 2 / 2 * 0.95;
  }

  // Drawing

  var drawPending = false;

  function requestDraw() {
    if (drawPending) return;
    drawPending = true;
    window.requestAnimationFrame(function () {
      drawPending = false;
      draw();
    });
  }

  function resize() {
    var dpr = window.devicePixelRatio || 1;
    canvas.width = canvas.clientWidth * dpr;
    canvas.height = canvas.clientHeight * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (!view.scale) view.scale = fullSkyScale();
    requestDraw();
  }

  function polyline(points, style, width) {
    ctx.strokeStyle = style;
    ctx.lineWidth = width || 1;
    ctx.beginPath();
    var last = null;
    points.forEach(function (p) {
      var q = project(p.ra, p.dec);
      if (q && last && Math.hypot(q.x - last.x, q.y - last.y) < 400) {
        ctx.lineTo(q.x, q.y);
      } else if (q) {
        ctx.moveTo(q.x, q.y);
      }
      last = q;
    });
    ctx.stroke();
  }

  function greatCircle(a, b) {
    var n = Math.max(2, Math.ceil(distance(a, b) / 2));
    var out = [];
    for (var i = 0; i <= n; i++) out.push(between(a, b, i / n));
    return out;
  }

  function drawGrid() {
    var step = view.scale > fullSkyScale() * 3 ? 15 : 30;
    for (var dec = -75; dec <= 75; dec += step / 2) {
      var ring = [];
      for (var ra = 0; ra <= 360; ra += 2) ring.push({ ra: ra, dec: dec });
      polyline(ring, "rgba(255,255,255,0.07)");
    }
    for (var r = 0; r < 360; r += step) {
      var meridian = [];
      for (var d = -88; d <= 88; d += 2) meridian.push({ ra: r, dec: d });
      polyline(meridian, "rgba(255,255,255,0.07)");
    }
  }

  function drawHorizon(lst) {
    var lat = state.location.lat;
    var line = [];
    for (var az = 0; az <= 360; az += 2) line.push(radecOfAltaz(0, az, lat, lst));
    polyline(line, "rgba(129,199,132,0.8)", 1.5);
    ctx.fillStyle = "rgba(129,199,132,0.9)";
    ctx.font = "bold 13px sans-serif";
    [["N", 0], ["E", 90], ["S", 180], ["W", 270]].forEach(function (c) {
      var p = radecOfAltaz(3, c[1], lat, lst);
      var q = project(p.ra, p.dec);
      if (q) ctx.fillText(c[0], q.x - 4, q.y + 4);
    });
  }

  function drawChart(lst) {
    var lat = state && state.location ? state.location.lat : null;
    var below = function (ra, dec) {
      return lat !== null && altaz(ra, dec, lat, lst).alt < 0;
    };
    var zoom = view.scale / fullSkyScale();

    ctx.lineWidth = 1;
    chart.lines.forEach(function (l) {
      var a = project(l[0], l[1]), b = project(l[2], l[3]);
      if (!a || !b || Math.hypot(a.x - b.x, a.y - b.y) > 400) return;
      ctx.strokeStyle = below(l[0], l[1]) ? "rgba(90,120,170,0.2)" : "rgba(90,120,170,0.6)";
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    });

    chart.stars.forEach(function (s) {
      var q = project(s[0], s[1]);
      if (!q) return;
      var r = Math.max(0.5, (6 - s[2]) * 0.55 * Math.min(2, Math.sqrt(zoom)));
      ctx.fillStyle = below(s[0], s[1]) ? "rgba(255,255,255,0.3)" : "#fff";
      ctx.beginPath();
      ctx.arc(q.x, q.y, r, 0, 2 * Math.PI);
      ctx.fill();
    });

    ctx.font = "11px sans-serif";
    if (zoom > 1.8) {
      ctx.fillStyle = "rgba(200,200,200,0.7)";
      chart.named.forEach(function (n) {
        var q = project(n[0], n[1]);
        if (q) ctx.fillText(n[2], q.x + 5, q.y - 3);
      });
    }
    chart.messier.forEach(function (m) {
      var q = project(m[0], m[1]);
      if (!q) return;
      ctx.strokeStyle = "rgba(229,115,115,0.9)";
      ctx.beginPath();
      ctx.arc(q.x, q.y, 3, 0, 2 * Math.PI);
      ctx.stroke();
      if (zoom > 1.4) {
        ctx.fillStyle = "rgba(229,115,115,0.9)";
        ctx.fillText(m[2], q.x + 5, q.y + 4);
      }
    });
  }

  // A point with a "name" gets the name as its label, else its number.
  function drawPoints(points, color, numbered) {
    for (var i = 1; i < points.length; i++) {
      polyline(greatCircle(points[i - 1], points[i]), color, 2);
    }
    ctx.font = "bold 12px sans-serif";
    points.forEach(function (p, i) {
      var q = project(p.ra, p.dec);
      if (!q) return;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(q.x, q.y, 4, 0, 2 * Math.PI);
      ctx.fill();
      if (p.name) ctx.fillText(p.name, q.x + 6, q.y - 6);
      else if (numbered) ctx.fillText(String(i + 1), q.x + 6, q.y - 6);
    });
  }

  // The running tour

  // The waypoints of the running simulator: [{t, ra, dec, name}], or null.
  function runWaypoints() {
    if (!state || !state.sim || !state.run || !state.run.settings) return null;
    var settings = state.run.settings;
    var where = state.location;
    var lst = where ? lstDeg() : 0;
    var toRadec = function (p) {
      if ("ra" in p) return { ra: p.ra, dec: p.dec };
      return where ? radecOfAltaz(p.alt, p.az, where.lat, lst) : null;
    };
    var points = [];
    if (settings.source === "path") {
      settings.path.forEach(function (p) {
        var q = toRadec(p);
        if (!q) return;
        q.t = p.t;
        q.name = p.name || null;
        points.push(q);
      });
    } else if (settings.source === "fixed_radec") {
      points.push({ t: 0, ra: settings.ra_deg, dec: settings.dec_deg, name: null });
    } else if (settings.source === "fixed_altaz") {
      var q = toRadec({ alt: settings.alt_deg, az: settings.az_deg });
      if (q) { q.t = 0; q.name = null; points.push(q); }
    }
    return points.length ? points : null;
  }

  function runElapsed() {
    return state.now - state.sim.started + (performance.now() - stateAt) / 1000;
  }

  // The time on the path: a path that loops starts again at its end.
  function pathElapsed() {
    var elapsed = runElapsed();
    var duration = state.sim.duration;
    var repeats = state.sim.at_end === "loop" || state.sim.at_end === "bounce";
    return repeats && duration ? elapsed % duration : elapsed;
  }

  // Where the telescope is on the path at a time, as the simulator moves
  // it: a straight line between two waypoints, then on the last one.
  function plannedAt(points, elapsed) {
    if (elapsed <= points[0].t) return { at: points[0], index: 0 };
    for (var i = 1; i < points.length; i++) {
      var a = points[i - 1], b = points[i];
      if (elapsed < b.t) {
        var f = (elapsed - a.t) / (b.t - a.t);
        var p = between(a, b, f);
        var still = distance(a, b) < SAME_DEG;
        return { at: p, index: i, still: still, from: a, to: b };
      }
    }
    return { at: points[points.length - 1], index: points.length - 1, end: true };
  }

  // The waypoints without the repeat of a stop, for the line and labels.
  function distinctPoints(points) {
    return points.filter(function (p, i) {
      var q = points[i - 1];
      return !(q && distance(p, q) < SAME_DEG);
    });
  }

  // The name of the waypoint that the simulator says the telescope is at
  // or moves to.
  function targetLabel(target) {
    if (!target) return "";
    return target.name || "#" + (target.stop + 1);
  }

  function progressText() {
    var sim = state.sim;
    var t = pathElapsed();
    var text = Math.round(Math.min(t, sim.duration)) + " / " + Math.round(sim.duration) + " s";
    if (!sim.target) return text;
    return text + ", " + (sim.moving ? T.to : T.at).replace("{name}", targetLabel(sim.target));
  }

  function drawRun() {
    var points = runWaypoints();
    if (!points) points = [];
    if (!points.length && !(state && state.sim && state.sim.position)) return;
    if (points.length) {
      var stops = distinctPoints(points);
      drawPoints(stops, "#ffb74d", true);
      // A loop slews back from the last stop to the first one.
      if (state.sim.at_end === "loop" && stops.length > 1) {
        ctx.setLineDash([6, 5]);
        polyline(greatCircle(stops[stops.length - 1], stops[0]), "#ffb74d", 2);
        ctx.setLineDash([]);
      }
    }
    // The simulator publishes where its telescope is; the plan is the
    // fallback before the first solve.
    var at = state.sim.position
      ? { ra: state.sim.position[0], dec: state.sim.position[1] }
      : plannedAt(points, pathElapsed()).at;
    var q = project(at.ra, at.dec);
    if (!q) return;
    ctx.strokeStyle = "#ffb74d";
    ctx.lineWidth = 2;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.arc(q.x, q.y, 9, 0, 2 * Math.PI);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#ffb74d";
    ctx.font = "11px sans-serif";
    ctx.fillText(T.telescope, q.x + 11, q.y + 14);
  }

  function drawScope() {
    ctx.fillStyle = "rgba(255,171,64,0.7)";
    trail.forEach(function (p) {
      var q = project(p.ra, p.dec);
      if (!q) return;
      ctx.fillRect(q.x - 1, q.y - 1, 2, 2);
    });
    if (!state || !state.pointing) return;
    var q = project(state.pointing.ra, state.pointing.dec);
    if (!q) return;
    ctx.strokeStyle = "#ff5252";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(q.x, q.y, 10, 0, 2 * Math.PI);
    ctx.moveTo(q.x - 16, q.y); ctx.lineTo(q.x - 6, q.y);
    ctx.moveTo(q.x + 6, q.y); ctx.lineTo(q.x + 16, q.y);
    ctx.moveTo(q.x, q.y - 16); ctx.lineTo(q.x, q.y - 6);
    ctx.moveTo(q.x, q.y + 6); ctx.lineTo(q.x, q.y + 16);
    ctx.stroke();
  }

  // The mount position (green diamond) and a GoTo target that waits for
  // the confirmation (purple ring).
  function drawMount() {
    var mount = state && state.mount;
    if (mount && mount.ra !== null) {
      var q = project(mount.ra, mount.dec);
      if (q) {
        ctx.strokeStyle = "#69f0ae";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(q.x, q.y - 9); ctx.lineTo(q.x + 9, q.y);
        ctx.lineTo(q.x, q.y + 9); ctx.lineTo(q.x - 9, q.y);
        ctx.closePath();
        ctx.stroke();
        ctx.fillStyle = "#69f0ae";
        ctx.font = "11px sans-serif";
        ctx.fillText(T.mount, q.x + 11, q.y + 4);
      }
    }
    if (pendingGoto) {
      var g = project(pendingGoto.ra, pendingGoto.dec);
      if (g) {
        ctx.strokeStyle = "#ce93d8";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(g.x, g.y, 12, 0, 2 * Math.PI);
        ctx.stroke();
      }
    }
  }

  function draw() {
    var s = size();
    ctx.clearRect(0, 0, s.w, s.h);
    if (!chart) return;
    var lst = state && state.location ? lstDeg() : null;
    drawGrid();
    drawChart(lst);
    if (lst !== null) drawHorizon(lst);
    var running = state && state.sim ? state.sim.name : null;
    if (preview && preview.name !== running) drawPoints(preview.points, "#fff176", true);
    drawRun();
    if (waypoints.length || clickMode === "waypoint") drawPoints(waypoints, "#4dd0e1", true);
    drawMount();
    drawScope();
  }

  // Formats

  function pad(n) {
    return (n < 10 ? "0" : "") + n;
  }

  function fmtRa(ra) {
    var m = Math.round(mod(ra, 360) / 15 * 60);
    return pad(Math.floor(m / 60) % 24) + "h" + pad(m % 60) + "m";
  }

  function fmtDec(dec) {
    var m = Math.round(Math.abs(dec) * 60);
    return (dec < 0 ? "-" : "+") + pad(Math.floor(m / 60)) + "°" + pad(m % 60) + "'";
  }

  function parseSexagesimal(text) {
    var parts = text.trim().replace(/[hms°'":dD]/g, " ").trim().split(/\s+/);
    if (!parts.length || parts[0] === "") return NaN;
    var negative = parts[0].charAt(0) === "-";
    var value = 0;
    for (var i = 0; i < parts.length && i < 3; i++) {
      var v = Math.abs(parseFloat(parts[i]));
      if (isNaN(v)) return NaN;
      value += v / Math.pow(60, i);
    }
    return negative ? -value : value;
  }

  // "05h35m", "5 35 17", "5:35" are hours; "83.8" is degrees.
  function parseRa(text) {
    if (/[hms:\s]/.test(text.trim())) return parseSexagesimal(text) * 15;
    return parseFloat(text);
  }

  function parseDec(text) {
    return parseSexagesimal(text);
  }

  // The server

  function api(method, url, body) {
    var options = { method: method, headers: {}, credentials: "same-origin" };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    return fetch(url, options).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        if (!r.ok) throw new Error(data.error || r.statusText);
        return data;
      });
    });
  }

  function showError(text) {
    document.getElementById("sim-error").textContent = text || "";
    if (text) M.toast({ html: text, classes: "red darken-2" });
  }

  function start(body) {
    showError("");
    trail = [];
    pendingStart = { name: body.name || "custom", at: performance.now() };
    if (state) renderState();
    return api("POST", "/dev/skysim/api/start", body)
      .then(function () { window.setTimeout(pollState, 600); })
      .catch(function (e) { showError(e.message); });
  }

  // A tour from an observing list: the PiFinder loads the list, and the
  // simulator visits its objects with the stop time and the slew speed.
  function startTour(tour) {
    showError("");
    trail = [];
    pendingStart = { name: tour.name, at: performance.now() };
    if (state) renderState();
    var dwell = parseFloat(document.getElementById("set-dwell").value);
    var settings = settingsValues();
    settings.select_objects = document.getElementById("select-objects").checked;
    api("POST", "/dev/skysim/api/start_tour", {
      tour: tour.id,
      settings: settings,
      dwell_s: isNaN(dwell) ? 20 : Math.max(0, dwell),
      slew_deg_s: slewSpeed()
    })
      .then(function () { window.setTimeout(pollState, 600); })
      .catch(function (e) { pendingStart = null; showError(e.message); });
  }

  // What the Run button at the top starts: {name, run}, or null.
  var loaded = null;

  function setLoaded(name, run) {
    loaded = { name: name, run: run };
    renderTours();
    renderRunButton();
  }

  // One button for all runs: Stop while the simulator runs, else Run of
  // what is loaded, else a grey Run.
  function renderRunButton() {
    var el = document.getElementById("sim-run");
    var running = Boolean(state && state.sim);
    el.classList.toggle("red", running);
    el.classList.toggle("darken-2", running);
    el.classList.toggle("disabled", !running && !loaded);
    el.title = !running && !loaded ? T.loadFirst : "";
    el.textContent = running
      ? "■ " + T.stop
      : "▶ " + (loaded ? T.runName.replace("{name}", loaded.name) : T.run);
  }

  function stopSim() {
    api("POST", "/dev/skysim/api/stop")
      .then(function () { window.setTimeout(pollState, 600); })
      .catch(function (e) { showError(e.message); });
  }

  function settingsValues() {
    var num = function (id) { return parseFloat(document.getElementById(id).value); };
    return {
      tracking: !document.getElementById("earth-turns").checked,
      at_end: document.querySelector('input[name="at-end"]:checked').value,
      rate_hz: num("set-rate") || 1,
      noise_arcsec: num("set-noise") || 0,
      failure_rate: Math.max(0, Math.min(1, num("set-failure") || 0)),
      offset_ra_deg: num("set-offset-ra") || 0,
      offset_dec_deg: num("set-offset-dec") || 0,
      blur_deg_s: num("set-blur") || 0
    };
  }

  function slewSpeed() {
    return Math.max(0.1, parseFloat(document.getElementById("set-slew").value) || 1);
  }

  function pointMove() {
    return document.querySelector('input[name="point-move"]:checked').value;
  }

  // Jump: a tracking telescope on the point. Slew: a path from the
  // pointing to the point at the slew speed, then it stays there.
  function pointAt(ra, dec) {
    var target = { ra: ra, dec: dec };
    var from = state && state.pointing;
    var settings = settingsValues();
    if (pointMove() === "slew" && from && distance(from, target) > 0.01) {
      var seconds = distance(from, target) / slewSpeed();
      settings.source = "path";
      settings.description = "Slew to " + fmtRa(ra) + " " + fmtDec(dec);
      settings.path = [
        { t: 0, ra: round4(from.ra), dec: round4(from.dec) },
        { t: round2(seconds), ra: round4(ra), dec: round4(dec) }
      ];
      preview = { name: "point", points: [from, target] };
    } else {
      settings.source = "fixed_radec";
      settings.description = "Point " + fmtRa(ra) + " " + fmtDec(dec);
      settings.ra_deg = round4(ra);
      settings.dec_deg = round4(dec);
      preview = { name: "point", points: [target] };
    }
    start({ name: "point", settings: settings });
    requestDraw();
  }

  // GoTo

  function gotoConfirm() {
    return document.getElementById("goto-confirm").checked;
  }

  function sendGoto(target) {
    pendingGoto = null;
    renderGoto();
    api("POST", "/dev/skysim/api/goto", { ra: round4(target.ra), dec: round4(target.dec) })
      .then(function () { showError(""); })
      .catch(function (e) { showError(e.message); });
  }

  function renderGoto() {
    var bar = document.getElementById("goto-bar");
    bar.classList.toggle("hide", clickMode !== "goto");
    var waiting = pendingGoto !== null;
    document.getElementById("goto-pending").textContent = waiting
      ? T.gotoAsk.replace("{position}", fmtRa(pendingGoto.ra) + " " + fmtDec(pendingGoto.dec))
      : "";
    document.getElementById("goto-yes").classList.toggle("hide", !waiting);
    document.getElementById("goto-no").classList.toggle("hide", !waiting);
    requestDraw();
  }

  // Tours

  function tourPoints(settings) {
    var where = state && state.location;
    var lst = where ? lstDeg() : 0;
    var fromAltaz = function (alt, az) {
      return where ? radecOfAltaz(alt, az, where.lat, lst) : null;
    };
    var points = [];
    if (settings.source === "fixed_radec") {
      points.push({ ra: settings.ra_deg, dec: settings.dec_deg });
    } else if (settings.source === "fixed_altaz") {
      points.push(fromAltaz(settings.alt_deg, settings.az_deg));
    } else if (settings.source === "path") {
      settings.path.forEach(function (p) {
        points.push("ra" in p ? { ra: p.ra, dec: p.dec } : fromAltaz(p.alt, p.az));
      });
    }
    // Drop unknown points and a point that repeats the one before.
    return points.filter(function (p, i) {
      if (!p) return false;
      var q = points[i - 1];
      return !(q && q.ra === p.ra && q.dec === p.dec);
    });
  }

  function showTour(tour) {
    var points = tour.kind === "tour" ? tour.objects : tourPoints(tour.sky_sim);
    preview = { name: tour.name, points: points };
    if (points.length) {
      view.ra = points[0].ra;
      view.dec = points[0].dec;
    }
    renderTours();
    requestDraw();
  }

  function cell(row, text, cls) {
    var td = document.createElement("td");
    if (cls) td.className = cls;
    if (text !== undefined) td.textContent = text;
    row.appendChild(td);
    return td;
  }

  function button(parent, text, cls, onClick) {
    var a = document.createElement("a");
    a.className = "btn-small " + (cls || "");
    a.textContent = text;
    a.addEventListener("click", onClick);
    parent.appendChild(a);
    parent.appendChild(document.createTextNode(" "));
  }

  function heading(body, text) {
    var row = document.createElement("tr");
    var td = cell(row, text, "skysim-heading");
    td.colSpan = 2;
    body.appendChild(row);
  }

  // The "sky_sim" settings of a tour, which win over the page.
  function simNote(sim) {
    if (!sim || !Object.keys(sim).length) return "";
    var parts = [];
    if ("slew_deg_s" in sim) parts.push(sim.slew_deg_s + " °/s");
    if ("dwell_s" in sim) parts.push(sim.dwell_s + " s");
    var others = Object.keys(sim).filter(function (k) {
      return ["slew_deg_s", "dwell_s", "description"].indexOf(k) < 0;
    });
    if (others.length) parts.push(others.join(", "));
    return " " + T.simNote.replace("{values}", parts.join(", "));
  }

  function renderTours() {
    var body = document.getElementById("tour-list");
    body.innerHTML = "";
    var ordered = tours.filter(function (t) { return t.kind === "tour"; })
      .concat(tours.filter(function (t) { return t.kind !== "tour"; }));
    var lastKind = null;
    ordered.forEach(function (tour) {
      if (tour.kind !== lastKind) {
        lastKind = tour.kind;
        heading(body, tour.kind === "tour" ? T.toursHeading : T.scenariosHeading);
      }
      var row = document.createElement("tr");
      var running = Boolean(state && state.sim && state.sim.name === tour.name);
      var isLoaded = loaded && loaded.name === tour.name;
      if (running || isLoaded) row.className = "selected";
      var info = cell(row);
      var title = document.createElement("div");
      title.textContent = tour.name + (tour.origin === "repo" ? "" : " (" + T.origins[tour.origin] + ")");
      info.appendChild(title);
      var desc = document.createElement("div");
      desc.className = "tour-desc";
      desc.textContent = tour.error || (tour.kind === "tour"
        ? (tour.objects.length === 1 ? T.listTourOne : T.listTour.replace("{n}", tour.objects.length)) +
          (tour.description ? " " + tour.description : "") + simNote(tour.sky_sim)
        : tour.description || tour.source);
      info.appendChild(desc);
      var actions = cell(row);
      actions.style.whiteSpace = "nowrap";
      if (!tour.error) {
        // Load: draw it on the map and make it what Run (at the top) starts.
        button(actions, T.load, isLoaded ? "" : "grey darken-1", function () {
          showTour(tour);
          setLoaded(tour.name, function () {
            if (tour.kind === "tour") startTour(tour);
            else start({ name: tour.name, tracking: !document.getElementById("earth-turns").checked });
          });
        });
      }
      if (tour.deletable) {
        button(actions, T.del, "grey darken-3", function () {
          if (!window.confirm(T.deleteAsk + " " + tour.name)) return;
          api("DELETE", "/dev/skysim/api/tours/" + encodeURIComponent(tour.name))
            .then(loadTours)
            .catch(function (e) { showError(e.message); });
        });
      }
      body.appendChild(row);
    });
  }

  function loadTours() {
    return api("GET", "/dev/skysim/api/tours").then(function (data) {
      tours = data;
      renderTours();
    }).catch(function (e) { showError(e.message); });
  }

  // Trajectory

  // The path waypoints: the moving time goes to each leg by its length.
  function buildPath() {
    if (waypoints.length < 2) throw new Error(T.needTwo);
    var total = parseFloat(document.getElementById("path-duration").value);
    var dwell = Math.max(0, parseFloat(document.getElementById("path-dwell").value) || 0);
    var legs = [];
    var length = 0;
    for (var i = 1; i < waypoints.length; i++) {
      legs.push(distance(waypoints[i - 1], waypoints[i]));
      length += legs[i - 1];
    }
    var moving = total - dwell * waypoints.length;
    if (!(moving > 0)) throw new Error(T.tooShort);
    if (!(length > 0)) throw new Error(T.needTwo);
    var path = [];
    var t = 0;
    waypoints.forEach(function (p, i) {
      if (i > 0) t += moving * legs[i - 1] / length;
      var point = { ra: round4(p.ra), dec: round4(p.dec) };
      path.push(Object.assign({ t: round2(t) }, point));
      if (dwell > 0) {
        t += dwell;
        path.push(Object.assign({ t: round2(t) }, point));
      }
    });
    return { path: path, length: length, speed: length / moving };
  }

  function round4(v) { return Math.round(v * 1e4) / 1e4; }
  function round2(v) { return Math.round(v * 100) / 100; }

  function pathSettings() {
    var built = buildPath();
    var settings = settingsValues();
    settings.source = "path";
    settings.description = waypoints.length + " points, " +
      Math.round(built.length) + "°, " + document.getElementById("path-duration").value + " s";
    settings.path = built.path;
    return settings;
  }

  function renderWaypoints() {
    var body = document.getElementById("waypoints");
    body.innerHTML = "";
    waypoints.forEach(function (p, i) {
      var row = document.createElement("tr");
      cell(row, String(i + 1));
      cell(row, fmtRa(p.ra));
      cell(row, fmtDec(p.dec));
      var actions = cell(row);
      button(actions, "×", "grey darken-3", function () {
        waypoints.splice(i, 1);
        renderWaypoints();
      });
      body.appendChild(row);
    });
    var info = document.getElementById("path-info");
    info.textContent = "";
    if (waypoints.length >= 2) {
      try {
        var built = buildPath();
        var blur = settingsValues().blur_deg_s;
        info.textContent = Math.round(built.length * 10) / 10 + "°, " +
          Math.round(built.speed * 100) / 100 + " °/s" +
          (blur > 0 && built.speed > blur ? ". " + T.tooFast : "");
      } catch (e) {
        info.textContent = e.message;
      }
    }
    renderHelp();
    requestDraw();
  }

  // What a click does now

  function mountReady() {
    var mount = state && state.mount;
    return Boolean(mount && mount.connected && !mount.parked);
  }

  function helpText() {
    var sim = state && state.sim;
    var lines = [];
    if (clickMode === "point") {
      if (pointMove() === "slew") {
        lines.push(T.helpSlew.replace("{speed}", slewSpeed()));
        if (!(state && state.pointing)) lines.push(T.helpNoPointing);
        var blur = settingsValues().blur_deg_s;
        if (blur > 0 && slewSpeed() > blur) lines.push(T.helpSlewBlur);
      } else {
        lines.push(T.helpJump);
      }
      if (document.getElementById("earth-turns").checked) lines.push(T.helpDrift);
      if (sim) lines.push(T.helpReplaces.replace("{name}", sim.name));
    } else if (clickMode === "waypoint") {
      lines.push(T.helpWaypoint.replace("{n}", waypoints.length + 1));
    } else if (clickMode === "goto") {
      var mount = state && state.mount;
      if (!mount || !mount.connected) {
        lines.push(T.helpGotoNoMount);
      } else if (mount.parked) {
        lines.push(T.helpGotoParked);
      } else {
        lines.push(T.helpGoto);
        lines.push(gotoConfirm() ? T.helpGotoConfirm : T.helpGotoNow);
        if (!sim) lines.push(T.helpGotoCamera);
        else if (sim.source !== "mount") lines.push(T.helpGotoNotFollowed);
      }
    } else {
      lines.push(T.helpNone);
    }
    lines.push(T.helpMap);
    return lines.join(" ");
  }

  function setClickMode(value) {
    clickMode = value;
    var radio = document.querySelector('input[name="click-mode"][value="' + value + '"]');
    if (radio) radio.checked = true;
    if (value !== "goto") pendingGoto = null;
    canvas.style.cursor = value === "none" ? "grab" : "crosshair";
    renderHelp();
    renderGoto();
  }

  function renderHelp() {
    var gotoRadio = document.querySelector('input[name="click-mode"][value="goto"]');
    var connected = Boolean(state && state.mount && state.mount.connected);
    gotoRadio.disabled = !connected && clickMode !== "goto";
    document.getElementById("map-hint").textContent = helpText();
  }

  // Status

  // The status of a running simulator: what runs, where on the path, and
  // what happens at the end.
  function statusText(sim) {
    var points = runWaypoints();
    var name = sim.name;
    if (sim.done) {
      return T.done.replace("{name}", name).replace("{object}", targetLabel(sim.target)) +
        " " + (sim.tracking ? T.doneTracks : T.doneDrifts);
    }
    if (points && points.length >= 2 && sim.duration) {
      return T.running.replace("{name}", name) + ": " + progressText() + ". " +
        T.atEnd[sim.at_end];
    }
    var seconds = Math.max(0, Math.round(state.now - sim.started));
    return T.running.replace("{name}", name) + " (" + sim.source + "), t = " + seconds + " s";
  }

  function renderState() {
    var stateEl = document.getElementById("sim-state");
    var sim = state.sim;
    if (sim && pendingStart && sim.name === pendingStart.name) pendingStart = null;
    if (pendingStart && performance.now() - pendingStart.at > 8000) pendingStart = null;
    if (pendingStart) {
      stateEl.textContent = T.starting.replace("{name}", pendingStart.name);
      stateEl.className = "sim-on";
    } else if (sim) {
      stateEl.textContent = statusText(sim);
      stateEl.className = "sim-on";
    } else {
      stateEl.textContent = T.off;
      stateEl.className = "sim-off";
    }
    renderRunButton();
    var p = state.pointing;
    var pointing = p ? fmtRa(p.ra) + " " + fmtDec(p.dec) : T.noPointing;
    if (p && state.location) {
      var h = altaz(p.ra, p.dec, state.location.lat, lstDeg());
      pointing += ", alt " + Math.round(h.alt) + "° az " + Math.round(h.az) + "°";
    }
    document.getElementById("sim-pointing").textContent = pointing;
    renderHelp();
    document.getElementById("sim-time").textContent =
      new Date(deviceTime()).toISOString().slice(0, 16).replace("T", " ") + " UTC";
    document.getElementById("sim-location").textContent = state.location
      ? state.location.lat.toFixed(2) + "°, " + state.location.lon.toFixed(2) + "°"
      : T.noLocation;
  }

  function pollState() {
    return api("GET", "/dev/skysim/api/state").then(function (data) {
      if (!data || !data.utc) return;
      state = data;
      stateAt = performance.now();
      var p = state.pointing;
      if (p) {
        var last = trail[trail.length - 1];
        if (!last || last.ra !== p.ra || last.dec !== p.dec) {
          trail.push(p);
          if (trail.length > TRAIL_MAX) trail.shift();
        }
      }
      if (!viewSet) {
        viewSet = true;
        centerDefault();
      } else if (document.getElementById("follow").checked && p) {
        view.ra = p.ra;
        view.dec = p.dec;
      }
      var runningName = state.sim ? state.sim.name : null;
      if (runningName !== lastRunning) {
        lastRunning = runningName;
        renderTours();
      }
      renderState();
      requestDraw();
    }).catch(function () {});
  }

  // A running tour first, then the zenith, then the pointing.
  function centerDefault() {
    var points = runWaypoints();
    if (points) {
      var plan = plannedAt(points, pathElapsed());
      view.ra = plan.at.ra;
      view.dec = plan.at.dec;
      view.scale = fullSkyScale() * 1.5;
    } else if (state.location) {
      centerZenith();
    } else if (state.pointing) {
      view.ra = state.pointing.ra;
      view.dec = state.pointing.dec;
    }
  }

  function centerZenith() {
    if (!state || !state.location) return;
    view.ra = lstDeg();
    view.dec = state.location.lat;
    view.scale = fullSkyScale();
    requestDraw();
  }

  // Map input

  var pointers = {};
  var drag = null;

  function local(e) {
    var r = canvas.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  function zoomBy(factor) {
    var full = fullSkyScale();
    view.scale = Math.max(full * 0.5, Math.min(full * 60, view.scale * factor));
    requestDraw();
  }

  canvas.addEventListener("pointerdown", function (e) {
    canvas.setPointerCapture(e.pointerId);
    pointers[e.pointerId] = local(e);
    var ids = Object.keys(pointers);
    if (ids.length === 1) {
      drag = { start: local(e), view: Object.assign({}, view), moved: false };
    } else if (ids.length === 2) {
      var a = pointers[ids[0]], b = pointers[ids[1]];
      drag = { pinch: Math.hypot(a.x - b.x, a.y - b.y), scale: view.scale, moved: true };
    }
  });

  canvas.addEventListener("pointermove", function (e) {
    var p = local(e);
    if (pointers[e.pointerId]) pointers[e.pointerId] = p;
    var ids = Object.keys(pointers);
    if (drag && drag.pinch && ids.length === 2) {
      var a = pointers[ids[0]], b = pointers[ids[1]];
      var full = fullSkyScale();
      view.scale = Math.max(full * 0.5, Math.min(full * 60,
        drag.scale * Math.hypot(a.x - b.x, a.y - b.y) / drag.pinch));
      requestDraw();
      return;
    }
    if (drag && drag.start) {
      var dx = p.x - drag.start.x, dy = p.y - drag.start.y;
      if (drag.moved || Math.hypot(dx, dy) > 5) {
        drag.moved = true;
        var s = size();
        var c = unproject(s.w / 2 - dx, s.h / 2 - dy, drag.view);
        view.ra = c.ra;
        view.dec = Math.max(-89.9, Math.min(89.9, c.dec));
        document.getElementById("follow").checked = false;
        requestDraw();
      }
      return;
    }
    var sky = unproject(p.x, p.y);
    var text = fmtRa(sky.ra) + " " + fmtDec(sky.dec);
    if (state && state.location) {
      var h = altaz(sky.ra, sky.dec, state.location.lat, lstDeg());
      text += "  alt " + h.alt.toFixed(1) + "° az " + h.az.toFixed(1) + "°";
    }
    var action = { point: T.cursorPoint, waypoint: T.cursorWaypoint,
      goto: mountReady() ? T.cursorGoto : "" }[clickMode];
    if (action) text += "  · " + action;
    document.getElementById("cursor").textContent = text;
  });

  function pointerEnd(e) {
    var wasClick = drag && drag.start && !drag.moved && Object.keys(pointers).length === 1;
    delete pointers[e.pointerId];
    if (Object.keys(pointers).length === 0) {
      if (wasClick && e.type === "pointerup") skyClick(unproject(local(e).x, local(e).y));
      drag = null;
    }
  }

  canvas.addEventListener("pointerup", pointerEnd);
  canvas.addEventListener("pointercancel", pointerEnd);

  canvas.addEventListener("wheel", function (e) {
    e.preventDefault();
    zoomBy(Math.exp(-e.deltaY * 0.0015));
  }, { passive: false });

  function skyClick(sky) {
    if (clickMode === "point") {
      pointAt(sky.ra, sky.dec);
    } else if (clickMode === "waypoint") {
      waypoints.push(sky);
      renderWaypoints();
    } else if (clickMode === "goto" && mountReady()) {
      if (gotoConfirm()) {
        pendingGoto = sky;
        renderGoto();
      } else {
        sendGoto(sky);
      }
    }
  }

  // Controls

  // The Point and Trajectory tabs select their click mode. The radio
  // buttons under the map change it at any time.
  function tabShown(id) {
    if (id === "tab-point") setClickMode("point");
    if (id === "tab-path") setClickMode("waypoint");
  }

  function on(id, handler) {
    document.getElementById(id).addEventListener("click", handler);
  }

  on("zoom-in", function () { zoomBy(1.5); });
  on("zoom-out", function () { zoomBy(1 / 1.5); });
  on("center-zenith", centerZenith);
  on("center-scope", function () {
    if (!state || !state.pointing) return;
    view.ra = state.pointing.ra;
    view.dec = state.pointing.dec;
    requestDraw();
  });
  on("sim-run", function () {
    if (state && state.sim) stopSim();
    else if (loaded) loaded.run();
  });
  on("point-go", function () {
    var ra = parseRa(document.getElementById("point-ra").value);
    var dec = parseDec(document.getElementById("point-dec").value);
    if (isNaN(ra) || isNaN(dec) || Math.abs(dec) > 90) {
      showError(T.badCoord);
      return;
    }
    view.ra = mod(ra, 360);
    view.dec = dec;
    pointAt(mod(ra, 360), dec);
  });
  // Load the trajectory: Run (at the top) starts it with the points and
  // the timing that the tab has then.
  on("path-run", function () {
    try {
      pathSettings();
    } catch (e) {
      showError(e.message);
      return;
    }
    showError("");
    setLoaded("trajectory", function () {
      try {
        var settings = pathSettings();
        preview = { name: "trajectory", points: waypoints.slice() };
        start({ name: "trajectory", settings: settings });
      } catch (e) {
        showError(e.message);
      }
    });
  });
  on("path-undo", function () { waypoints.pop(); renderWaypoints(); });
  on("path-clear", function () { waypoints = []; renderWaypoints(); });
  on("path-save", function () {
    var name = document.getElementById("path-name").value.trim();
    try {
      if (waypoints.length < 2) throw new Error(T.needTwo);
      var objects = waypoints.map(function (p, i) {
        return { name: "Point " + (i + 1), ra: round4(p.ra), dec: round4(p.dec) };
      });
      // One speed for all legs is the same timing as the total duration.
      var built = buildPath();
      var dwell = Math.max(0, parseFloat(document.getElementById("path-dwell").value) || 0);
      var sim = { slew_deg_s: round4(built.speed), dwell_s: dwell };
      api("POST", "/dev/skysim/api/tours", { name: name, objects: objects, sky_sim: sim })
        .then(function () {
          showError("");
          M.toast({ html: T.savedOk });
          return loadTours();
        })
        .catch(function (e) { showError(e.message); });
    } catch (e) {
      showError(e.message);
    }
  });
  ["path-duration", "path-dwell", "set-blur"].forEach(function (id) {
    document.getElementById(id).addEventListener("input", renderWaypoints);
  });

  M.Tabs.init(document.getElementById("skysim-tabs"), {
    onShow: function (el) { tabShown(el.id); }
  });
  Array.prototype.forEach.call(document.querySelectorAll('input[name="click-mode"]'), function (r) {
    r.addEventListener("change", function () { setClickMode(r.value); });
  });
  Array.prototype.forEach.call(document.querySelectorAll('input[name="point-move"]'), function (r) {
    r.addEventListener("change", renderHelp);
  });
  ["set-slew", "set-blur", "goto-confirm", "earth-turns"].forEach(function (id) {
    document.getElementById(id).addEventListener("input", renderHelp);
    document.getElementById(id).addEventListener("change", renderHelp);
  });
  on("goto-yes", function () { if (pendingGoto) sendGoto(pendingGoto); });
  on("goto-no", function () { pendingGoto = null; renderGoto(); });
  on("mount-stop", function () {
    pendingGoto = null;
    renderGoto();
    api("POST", "/dev/skysim/api/mount_stop").catch(function (e) { showError(e.message); });
  });
  setClickMode("none");
  renderRunButton();

  window.addEventListener("resize", resize);
  resize();

  api("GET", "/dev/api/sky").then(function (data) {
    chart = data;
    requestDraw();
  }).catch(function (e) { showError(e.message); });
  loadTours();
  pollState();
  window.setInterval(pollState, 1000);
  window.setInterval(function () {
    if (state && state.sim) requestDraw();
  }, 250);
})();

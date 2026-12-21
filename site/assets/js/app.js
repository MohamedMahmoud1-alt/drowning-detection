/* NAJA console — replay, pool view, incident log, escalation drill.
   Everything runs in the page. No network calls, no external service. */
(function (N) {
  'use strict';
  var D = window.RUN_DATA;
  var T = function (k) { return N.t(k); };
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

  var APP = {};
  window.APP = APP;

  /* ---------------- navigation ---------------- */
  var SCREENS = ['detection', 'pool', 'incidents', 'chain', 'model'];
  var TITLES = { detection: 'app.nav.det', pool: 'app.nav.pool', incidents: 'app.nav.inc', chain: 'app.nav.chain', model: 'app.nav.model' };
  var EN_TITLES = { detection: 'Detection', pool: 'Pool view', incidents: 'Incidents', chain: 'Escalation', model: 'Detector' };
  var ready = false;

  function go(name, push) {
    if (SCREENS.indexOf(name) < 0) name = 'detection';
    if (name !== 'detection' && typeof stopCamera === 'function') stopCamera();
    $$('.screen').forEach(function (s) { s.classList.toggle('is-on', s.getAttribute('data-screen') === name); });
    $$('.side-link').forEach(function (b) {
      if (b.getAttribute('data-go') === name) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    var titleEl = $('[data-screen-title]');
    if (titleEl) {
      titleEl.setAttribute('data-ar-key', TITLES[name]);
      titleEl.innerHTML = N.lang === 'ar' && N.ar[TITLES[name]] ? N.ar[TITLES[name]] : EN_TITLES[name];
    }
    if (push !== false && location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
    window.scrollTo(0, 0);
  }
  $$('.side-link').forEach(function (b) {
    b.addEventListener('click', function () { go(b.getAttribute('data-go')); });
  });

  /* ---------------- replay ---------------- */
  var run = D.run;
  var telemetry = D.telemetry;          // [t, latency, active, submerged]
  var events = D.events.slice().sort(function (a, b) { return a.t - b.t; });
  var state = { frame: 240, playing: false, speed: 1, last: 0, shown: -1 };

  var clockEl = $('[data-clock]'), timeEl = $('[data-time]'), frameEl = $('[data-frame]');
  var progressEl = $('[data-progress]'), trackEl = $('[data-track]');
  var playBtn = $('[data-play]'), speedBtn = $('[data-speed]');
  var streamEl = $('[data-stream]');

  function fmtClock(t) {
    var m = Math.floor(t / 60), s = t - m * 60;
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s.toFixed(1);
  }

  function eventLabel(type) {
    if (type === 'SUBMERSION_START') return T('app.ev.start');
    if (type === 'BOUNDARY_EXIT') return T('app.ev.exit');
    if (type === 'SURFACED_RECOVERY') return T('app.ev.rec');
    return type;
  }
  function eventClass(type) {
    if (type === 'SUBMERSION_START') return 'chip-warn';
    if (type === 'SURFACED_RECOVERY') return 'chip-ok';
    return '';
  }

  function renderFrame() {
    var i = Math.min(telemetry.length - 1, Math.round(state.frame));
    var row = telemetry[i];
    var t = row[0];
    $('[data-v-active]').textContent = row[2];
    $('[data-v-sub]').textContent = row[3];
    $('[data-v-lat]').textContent = row[1].toFixed(1);
    var fps = row[1] > 0 ? (1000 / row[1]) : 0;
    $('[data-v-fps]').textContent = fps.toFixed(1);
    if (clockEl) clockEl.textContent = fmtClock(t);
    if (timeEl) timeEl.textContent = t.toFixed(2) + ' s';
    if (frameEl) frameEl.textContent = T('app.frame') + ' ' + i;
    if (progressEl) progressEl.style.width = (100 * i / (telemetry.length - 1)) + '%';
    if (trackEl) trackEl.setAttribute('aria-valuenow', String(i));
    if (i !== state.shown) {
      state.shown = i;
      var due = events.filter(function (e) { return e.t <= t + 0.001; });
      renderStream(due);
    }
  }

  var lastStreamCount = -1;
  function renderStream(list) {
    if (!streamEl) return;
    if (list.length === lastStreamCount && streamEl.getAttribute('data-lang') === N.lang) return;
    lastStreamCount = list.length;
    streamEl.setAttribute('data-lang', N.lang);
    if (!list.length) {
      streamEl.innerHTML = '<div class="stream-empty">' + T('app.stream.empty') + '</div>';
      return;
    }
    var rows = list.slice().reverse().slice(0, 40).map(function (e) {
      var prior = /drown_prior=([0-9.]+)/.exec(e.detail || '');
      var detail = prior ? 'drown prior ' + prior[1] : '';
      return '<div class="stream-row">' +
        '<span class="t">' + e.t.toFixed(2) + ' s</span>' +
        '<span><span class="chip ' + eventClass(e.type) + '">' + eventLabel(e.type) + '</span></span>' +
        '<span class="d">' + T('app.swimmer') + ' #' + e.id + (detail ? ' · ' + detail : '') + '</span>' +
        '</div>';
    }).join('');
    streamEl.innerHTML = rows;
  }

  function tick(ts) {
    if (!state.playing) return;
    if (!state.last) state.last = ts;
    var dt = (ts - state.last) / 1000;
    state.last = ts;
    state.frame += dt * 30 * state.speed;
    if (state.frame >= telemetry.length - 1) {
      state.frame = telemetry.length - 1;
      setPlaying(false);
    }
    renderFrame();
    if (state.playing) requestAnimationFrame(tick);
  }

  function setPlaying(on) {
    state.playing = on;
    state.last = 0;
    if (playBtn) {
      playBtn.setAttribute('data-ar-key', on ? 'app.det.pause' : 'app.det.play');
      playBtn.textContent = on ? T('app.det.pause') : T('app.det.play');
    }
    if (on) {
      var restart = state.frame >= telemetry.length - 2;
      if (restart) state.frame = 0;
      syncReplayVideo(restart);
      requestAnimationFrame(tick);
    } else {
      syncReplayVideo(false);
    }
  }

  /* the recorded run has real footage behind it: play it with the timeline so the
     picture moves, and pause it whenever the replay is paused or another mode opens */
  var replayVideo = $('[data-replay-video]');
  function syncReplayVideo(restart) {
    if (!replayVideo) return;
    replayVideo.playbackRate = state.speed;
    if (state.playing) {
      if (restart) { try { replayVideo.currentTime = 0; } catch (e) {} }
      var pr = replayVideo.play();
      if (pr && pr.catch) pr.catch(function () {});
    } else {
      try { replayVideo.pause(); } catch (e) {}
    }
  }

  if (playBtn) playBtn.addEventListener('click', function () { setPlaying(!state.playing); });
  if (speedBtn) speedBtn.addEventListener('click', function () {
    state.speed = state.speed === 1 ? 2 : state.speed === 2 ? 4 : 1;
    speedBtn.textContent = state.speed + '×';
    if (replayVideo) replayVideo.playbackRate = state.speed;
  });
  if (trackEl) {
    var seek = function (clientX) {
      var r = trackEl.getBoundingClientRect();
      var frac = (clientX - r.left) / r.width;
      if (document.dir === 'rtl') frac = 1 - frac;
      frac = Math.max(0, Math.min(1, frac));
      state.frame = frac * (telemetry.length - 1);
      renderFrame();
    };
    trackEl.addEventListener('click', function (e) { seek(e.clientX); });
    trackEl.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowRight') { state.frame = Math.min(telemetry.length - 1, state.frame + 20); renderFrame(); }
      if (e.key === 'ArrowLeft') { state.frame = Math.max(0, state.frame - 20); renderFrame(); }
    });
  }

  function buildTicks() {
    if (!trackEl) return;
    events.forEach(function (e) {
      var d = document.createElement('div');
      d.className = 'tl-tick ' + (e.type === 'SUBMERSION_START' ? 'start' : e.type === 'SURFACED_RECOVERY' ? 'recovery' : 'exit');
      d.style.insetInlineStart = (100 * e.t / run.durationSec) + '%';
      d.title = eventLabel(e.type) + ' · #' + e.id + ' · ' + e.t.toFixed(2) + ' s';
      trackEl.appendChild(d);
    });
  }

  /* ---------------- pool ---------------- */
  var POOL_IDS = [28, 23, 15, 20, 19, 1, 37, 32, 39, 3, 9, 41];
  var byId = {};
  D.swimmers.forEach(function (s) { byId[s.id] = s; });
  var selected = 28;

  function stateKey(s) {
    if (s.status === 'ACTIVE') return 'active';
    if (s.status === 'SUBMERGED_NORMAL') return 'sub';
    return 'out';
  }
  function stateLabel(s) {
    if (s.status === 'ACTIVE') return T('app.state.active');
    if (s.status === 'SUBMERGED_NORMAL') return T('app.state.sub');
    if (s.status === 'EXITED') return T('app.state.exited');
    if (s.status === 'OCCLUDED') return T('app.state.occluded');
    return s.status;
  }

  function buildPool() {
    var svg = $('[data-pool]');
    if (!svg) return;
    var NS = 'http://www.w3.org/2000/svg';
    var mk = function (tag, attrs, parent) {
      var e = document.createElementNS(NS, tag);
      for (var k in attrs) if (attrs.hasOwnProperty(k)) e.setAttribute(k, attrs[k]);
      (parent || svg).appendChild(e);
      return e;
    };
    svg.innerHTML = '';
    mk('rect', { x: 4, y: 4, width: 632, height: 292, rx: 10, class: 'deck' });
    mk('rect', { x: 56, y: 22, width: 566, height: 256, rx: 6, class: 'water' });
    for (var l = 1; l <= 5; l++) {
      var y = 22 + l * (256 / 6);
      mk('line', { x1: 56, x2: 622, y1: y, y2: y, class: 'lane' });
    }
    for (var n = 0; n < 6; n++) {
      var t = mk('text', { x: 34, y: 22 + n * (256 / 6) + 26, class: 'lane-n', 'text-anchor': 'middle' });
      t.textContent = 'L' + (n + 1);
    }
    POOL_IDS.forEach(function (id, idx) {
      var s = byId[id];
      if (!s) return;
      var lane = idx % 6;
      var cy = 22 + lane * (256 / 6) + (256 / 12);
      var cx = 96 + ((id * 67) % 480);
      var g = mk('g', { class: 'swim s-' + stateKey(s), tabindex: '0', role: 'button' });
      g.setAttribute('aria-pressed', id === selected ? 'true' : 'false');
      g.setAttribute('data-swim', id);
      mk('circle', { cx: cx, cy: cy, r: 11 }, g);
      var label = mk('text', { x: cx, y: cy + 3, 'text-anchor': 'middle' }, g);
      label.textContent = id;
      g.addEventListener('click', function () { select(id); });
      g.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(id); } });
    });
  }

  function bar(v, max, mark) {
    var pct = Math.max(0, Math.min(100, 100 * v / max));
    var over = v > mark;
    return '<div class="bar"><i class="' + (over ? 'over' : '') + '" style="width:' + pct.toFixed(1) + '%"></i>' +
      '<span class="bar-mark" style="left:' + (100 * mark / max).toFixed(1) + '%"></span></div>';
  }

  function select(id) {
    selected = id;
    var s = byId[id];
    $$('[data-swim]').forEach(function (g) {
      g.setAttribute('aria-pressed', String(Number(g.getAttribute('data-swim')) === id));
    });
    var body = $('[data-detail-body]'), idEl = $('[data-detail-id]');
    if (!body || !s) return;
    if (idEl) idEl.textContent = '#' + id;
    body.innerHTML =
      '<div class="who"><span class="id">#' + id + '</span><span class="chip ' + (stateKey(s) === 'sub' ? 'chip-warn' : stateKey(s) === 'active' ? 'chip-ok' : '') + '">' + stateLabel(s) + '</span></div>' +
      '<div class="row"><span class="k">' + T('app.d.longest') + '</span><span class="v">' + s.maxSub.toFixed(2) + ' s</span></div>' +
      bar(s.maxSub, 6, 5) +
      '<div class="row"><span class="k">' + T('app.d.ema') + '</span><span class="v">' + s.peakEma.toFixed(3) + '</span></div>' +
      bar(s.peakEma, 0.4, 0.35) +
      '<div class="row"><span class="k">' + T('app.d.visible') + '</span><span class="v">' + s.visibleSec.toFixed(1) + ' s</span></div>' +
      '<div class="row"><span class="k">' + T('app.d.drown') + '</span><span class="v">' + s.drownFrames + '</span></div>' +
      '<div class="row"><span class="k">' + T('app.d.episodes') + '</span><span class="v">' + s.episodes + '</span></div>' +
      '<div class="row"><span class="k">' + T('app.d.raw') + '</span><span class="v">' + (s.raw || []).join(', ') + '</span></div>' +
      '<div class="row"><span class="k">' + T('app.d.reason') + '</span><span class="v" style="font-size:11px">' + s.reason.replace(/_/g, ' ').toLowerCase() + '</span></div>' +
      '<div class="panel-foot" style="border:0;padding:10px 0 0">' + T('app.d.thresholds') + '</div>';
  }

  function renderSwimmerTable() {
    var tbody = $('[data-swimmers] tbody');
    if (!tbody) return;
    var rows = D.swimmers.slice().sort(function (a, b) { return b.maxSub - a.maxSub; });
    tbody.innerHTML = rows.map(function (s) {
      var cls = stateKey(s) === 'sub' ? 'chip-warn' : stateKey(s) === 'active' ? 'chip-ok' : '';
      return '<tr><td class="id">#' + s.id + '</td>' +
        '<td class="n">' + s.maxSub.toFixed(2) + ' s</td>' +
        '<td class="n">' + s.peakEma.toFixed(3) + '</td>' +
        '<td class="n">' + s.drownFrames + '</td>' +
        '<td class="n">' + s.visibleSec.toFixed(1) + ' s</td>' +
        '<td><span class="chip ' + cls + '">' + stateLabel(s) + '</span></td></tr>';
    }).join('');
  }

  /* ---------------- incidents ---------------- */
  function episodes() {
    var open = {}, out = [], n = 0;
    events.forEach(function (e) {
      if (e.type === 'SUBMERSION_START') {
        if (open[e.id]) return;
        n++;
        open[e.id] = { id: 'EP-' + String(n).padStart(3, '0'), swimmer: e.id, start: e.t, end: null };
        out.push(open[e.id]);
      } else if (e.type === 'SURFACED_RECOVERY' && open[e.id]) {
        open[e.id].end = e.t;
        delete open[e.id];
      }
    });
    return out;
  }

  function renderEpisodes() {
    var tbody = $('[data-episodes] tbody');
    if (!tbody) return;
    var eps = episodes();
    tbody.innerHTML = eps.map(function (ep) {
      var s = byId[ep.swimmer] || {};
      var dur = ep.end ? ep.end - ep.start : (s.maxSub || 0);
      var outcome = ep.end ? T('app.out.surfaced') : (s.status === 'SUBMERGED_NORMAL' ? T('app.out.under') : T('app.out.lost'));
      return '<tr><td class="id">' + ep.id + '</td>' +
        '<td class="id">#' + ep.swimmer + '</td>' +
        '<td class="n">' + ep.start.toFixed(2) + ' s</td>' +
        '<td class="n">' + dur.toFixed(2) + ' s</td>' +
        '<td>' + outcome + '</td>' +
        '<td><span class="chip">' + T('app.alarm.none') + '</span></td>' +
        '<td class="n">—</td></tr>';
    }).join('');
  }

  $$('[data-inc-tab]').forEach(function (b) {
    b.addEventListener('click', function () {
      var which = b.getAttribute('data-inc-tab');
      $$('[data-inc-tab]').forEach(function (x) { x.setAttribute('aria-pressed', String(x === b)); });
      $$('[data-inc-panel]').forEach(function (p) { p.hidden = p.getAttribute('data-inc-panel') !== which; });
    });
  });

  /* ---------------- drill ---------------- */
  var WINDOW = 15, RATE = 3;
  var drill = { phase: 'idle', t0: 0, timer: null, response: null, count: 0 };
  var clockD = $('[data-drill-clock]'), badge = $('[data-drill-badge]'), msg = $('[data-drill-msg]');
  var logEl = $('[data-drill-log]'), startBtn = $('[data-drill-start]'), ackBtn = $('[data-drill-ack]'), resetBtn = $('[data-drill-reset]');

  function log(line, cls) {
    if (!logEl) return;
    var d = document.createElement('div');
    var tt = document.createElement('span'); tt.className = 'tt'; tt.textContent = line.t;
    var body = document.createElement('span'); if (cls) body.className = cls; body.textContent = line.m;
    d.appendChild(tt); d.appendChild(body);
    logEl.insertBefore(d, logEl.firstChild);
  }

  function setBadge(key, cls) {
    if (!badge) return;
    badge.className = 'chip ' + (cls || '');
    badge.textContent = T(key);
  }

  function drillTick() {
    var elapsed = (performance.now() - drill.t0) / 1000 * RATE;
    var left = Math.max(0, WINDOW - elapsed);
    if (clockD) clockD.textContent = left.toFixed(1);
    if (left <= 0 && drill.phase === 'dispatched') {
      drill.phase = 'escalated';
      setBadge('app.drill.escalated', 'chip-alert');
      if (msg) msg.textContent = T('app.drill.escalatedmsg');
      log({ t: '+' + WINDOW.toFixed(1) + ' s', m: T('app.drill.l3') }, 'al');
    }
    if (drill.phase !== 'closed') drill.timer = requestAnimationFrame(drillTick);
  }

  function startDrill() {
    if (drill.timer) cancelAnimationFrame(drill.timer);
    drill.phase = 'dispatched';
    drill.t0 = performance.now();
    drill.response = null;
    drill.count++;
    if (clockD) clockD.textContent = WINDOW.toFixed(1);
    if (logEl) logEl.innerHTML = '';
    setBadge('app.drill.dispatched', 'chip-warn');
    if (msg) msg.textContent = T('app.drill.dispatchedmsg');
    if (ackBtn) ackBtn.disabled = false;
    log({ t: '+0.0 s', m: T('app.drill.l1') });
    log({ t: '+0.0 s', m: T('app.drill.l2') });
    drill.timer = requestAnimationFrame(drillTick);
  }

  function ackDrill() {
    if (drill.phase !== 'dispatched' && drill.phase !== 'escalated') return;
    var elapsed = (performance.now() - drill.t0) / 1000 * RATE;
    drill.response = elapsed;
    var late = drill.phase === 'escalated';
    drill.phase = 'closed';
    if (drill.timer) cancelAnimationFrame(drill.timer);
    if (clockD) clockD.textContent = Math.max(0, WINDOW - elapsed).toFixed(1);
    setBadge(late ? 'app.drill.late' : 'app.drill.acked', late ? 'chip-alert' : 'chip-ok');
    if (msg) msg.textContent = (late ? T('app.drill.latemsg') : T('app.drill.ackedmsg')) + ' ' + elapsed.toFixed(1) + ' s';
    log({ t: '+' + elapsed.toFixed(1) + ' s', m: (late ? T('app.drill.l4') : T('app.drill.l4b')) }, late ? 'al' : 'ok');
    if (ackBtn) ackBtn.disabled = true;
    addDrillIncident(elapsed, late);
  }

  function resetDrill() {
    if (drill.timer) cancelAnimationFrame(drill.timer);
    drill.phase = 'idle';
    drill.response = null;
    if (clockD) clockD.textContent = WINDOW.toFixed(1);
    setBadge('app.drill.idle', '');
    if (msg) msg.textContent = T('app.drill.idlemsg');
    if (ackBtn) ackBtn.disabled = true;
    if (logEl) logEl.innerHTML = '<div><span class="tt">—</span><span>' + T('app.drill.log0') + '</span></div>';
  }

  var drillRows = [];
  function addDrillIncident(resp, late) {
    drillRows.unshift({ id: 'DEMO-' + String(drillRows.length + 1).padStart(4, '0'), resp: resp, late: late, n: drill.count });
    var tbody = $('[data-drill-table] tbody');
    if (!tbody) return;
    tbody.innerHTML = drillRows.map(function (r) {
      return '<tr><td class="id">' + r.id + '</td>' +
        '<td class="id">' + T('app.drill.swimmer') + '</td>' +
        '<td class="n">0.00 s</td>' +
        '<td class="n">—</td>' +
        '<td><span class="chip ' + (r.late ? 'chip-alert' : 'chip-ok') + '">' + T(r.late ? 'app.drill.late' : 'app.drill.acked') + '</span></td>' +
        '<td><span class="chip">' + T('app.alarm.demo') + '</span></td>' +
        '<td class="n">' + r.resp.toFixed(1) + ' s</td></tr>';
    }).join('');
  }

  if (startBtn) startBtn.addEventListener('click', startDrill);
  if (ackBtn) ackBtn.addEventListener('click', ackDrill);
  if (resetBtn) resetBtn.addEventListener('click', resetDrill);

  /* ---------------- confusion matrix ---------------- */
  function renderMatrix() {
    var mount = $('[data-matrix]');
    if (!mount) return;
    var c = D.confusion.cells;
    var cols = [T('chart.swim'), T('chart.drown'), T('app.m.bg')];
    var rows = cols;
    var max = 0;
    c.forEach(function (r) { r.forEach(function (v) { if (v != null && v > max) max = v; }); });
    var html = '<div class="matrix-grid"><div></div>';
    cols.forEach(function (x) { html += '<div class="mh">' + x + '</div>'; });
    c.forEach(function (row, i) {
      html += '<div class="mh">' + rows[i] + '</div>';
      row.forEach(function (v, j) {
        var a = v == null ? 0 : Math.max(0.06, Math.pow(v / max, 0.55));
        var diag = i === j;
        html += '<div class="mc' + (diag ? ' diag' : '') + '" style="--a:' + a.toFixed(3) + '">' + (v == null ? '—' : v.toLocaleString('en-US')) + '</div>';
      });
    });
    html += '</div>';
    mount.innerHTML = html;
  }

  /* ---------------- detection modes: replay / your clip / device camera ---------------- */
  var modeBtns = $$('[data-modes] [data-mode]');
  var modePanels = $$('[data-mode-panel]');
  var clipInput = $('[data-clip-input]'), clipVideo = $('[data-clip-video]');
  var clipEmpty = $('[data-clip-empty]'), clipTag = $('[data-clip-tag]');
  var clipMeta = $('[data-clip-meta]'), clipClear = $('[data-clip-clear]');
  var clipPick = $('[data-clip-pick]'), dropEl = $('[data-drop]');
  var camVideo = $('[data-cam-video]'), camEmpty = $('[data-cam-empty]'), camTag = $('[data-cam-tag]');
  var camStatus = $('[data-cam-status]'), camStart = $('[data-cam-start]'), camStop = $('[data-cam-stop]');

  var clip = { url: null, name: '', size: 0, w: 0, h: 0, dur: 0, err: '' };
  var cam = { stream: null, state: 'idle' };
  var mode = 'replay';

  function setMode(m) {
    mode = m;
    if (m !== 'camera') stopCamera();
    detToggles.forEach(function (t) { if (t.checked) t.checked = false; });
    if (N.DET) N.DET.stop();
    ['clip', 'camera'].forEach(function (k) {
      var e = detEls(k);
      if (e.canvas) { e.canvas.hidden = true; if (N.DET) N.DET.clear(e.canvas); }
      if (e.chip) { e.chip.hidden = true; e.chip.textContent = ''; }
    });
    if (m !== 'replay' && state.playing) setPlaying(false);
    if (m !== 'replay' && replayVideo) { try { replayVideo.pause(); } catch (e) {} }
    modeBtns.forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-mode') === m ? 'true' : 'false');
    });
    modePanels.forEach(function (p) { p.hidden = p.getAttribute('data-mode-panel') !== m; });
  }
  modeBtns.forEach(function (b) {
    b.addEventListener('click', function () { setMode(b.getAttribute('data-mode')); });
  });

  function setCamEmpty(el, empty) {
    var c = el && el.closest ? el.closest('.cam') : null;
    if (c) c.classList.toggle('is-empty', !!empty);
  }
  function fmtSize(b) {
    if (!b) return '';
    return b >= 1048576 ? (b / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1024)) + ' KB';
  }
  function esc(t) {
    return String(t).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function fmtDur(sec) {
    if (!sec || !isFinite(sec)) return '';
    var m = Math.floor(sec / 60), r = Math.round(sec - m * 60);
    if (r === 60) { m += 1; r = 0; }
    return (m ? m + ' min ' : '') + r + ' s';
  }
  function renderClipMeta() {
    if (!clipMeta) return;
    if (clip.err) { clipMeta.textContent = T('app.clip.' + clip.err); return; }
    if (!clip.url) { clipMeta.textContent = T('app.clip.none'); return; }
    var bits = [clip.name];
    if (clip.w && clip.h) bits.push(clip.w + '\u00d7' + clip.h);
    var d = fmtDur(clip.dur); if (d) bits.push(d);
    var sz = fmtSize(clip.size); if (sz) bits.push(sz);
    // file facts are Latin/numeric: keep them in one LTR run so RTL does not reorder them
    clipMeta.innerHTML = '<span dir="ltr">' + bits.map(esc).join(' \u00b7 ') + '</span>';
  }
  function clearClip() {
    if (typeof detOff === 'function') detOff('clip');
    if (clip.url) URL.revokeObjectURL(clip.url);
    clip = { url: null, name: '', size: 0, w: 0, h: 0, dur: 0, err: '' };
    if (clipVideo) {
      try { clipVideo.pause(); } catch (e) {}
      clipVideo.removeAttribute('src');
      try { clipVideo.load(); } catch (e) {}
      clipVideo.hidden = true;
    }
    if (clipEmpty) clipEmpty.hidden = false;
    if (clipTag) clipTag.hidden = true;
    if (clipClear) clipClear.hidden = true;
    setCamEmpty(clipVideo, true);
    renderClipMeta();
  }
  function attachClip() {
    if (clipEmpty) clipEmpty.hidden = true;
    setCamEmpty(clipVideo, false);
    if (clipVideo) {
      clipVideo.hidden = false;
      clipVideo.src = clip.url;
      clipVideo.onloadedmetadata = function () {
        clip.w = clipVideo.videoWidth; clip.h = clipVideo.videoHeight; clip.dur = clipVideo.duration;
        renderClipMeta();
      };
      clipVideo.onerror = function () { clip.err = 'errplay'; renderClipMeta(); };
      var pr = clipVideo.play();
      if (pr && pr.catch) pr.catch(function () {});
    }
    if (clipTag) clipTag.hidden = false;
    if (clipClear) clipClear.hidden = false;
    renderClipMeta();
  }
  function loadClip(file) {
    if (!file) return;
    var okType = /^video\//.test(file.type || '') || /\.(mp4|webm|mov|m4v|ogv|ogg)$/i.test(file.name || '');
    if (!okType) { clearClip(); clip.err = 'errtype'; renderClipMeta(); return; }
    if (clip.url) URL.revokeObjectURL(clip.url);
    clip = { url: URL.createObjectURL(file), name: file.name, size: file.size, w: 0, h: 0, dur: 0, err: '' };
    attachClip();
  }
  if (clipPick && clipInput) clipPick.addEventListener('click', function () { clipInput.click(); });
  if (clipInput) clipInput.addEventListener('change', function () {
    loadClip(clipInput.files && clipInput.files[0]);
    clipInput.value = '';
  });
  if (clipClear) clipClear.addEventListener('click', clearClip);
  if (dropEl) {
    ['dragenter', 'dragover'].forEach(function (ev) {
      dropEl.addEventListener(ev, function (e) {
        e.preventDefault();
        if (clipEmpty && !clipEmpty.hidden) clipEmpty.classList.add('is-over');
      });
    });
    ['dragleave', 'dragend'].forEach(function (ev) {
      dropEl.addEventListener(ev, function () { if (clipEmpty) clipEmpty.classList.remove('is-over'); });
    });
    dropEl.addEventListener('drop', function (e) {
      e.preventDefault();
      if (clipEmpty) clipEmpty.classList.remove('is-over');
      var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) { setMode('clip'); loadClip(f); }
    });
  }

  function renderCamStatus() {
    if (!camStatus) return;
    camStatus.textContent = T('app.cam.' + cam.state);
  }
  function camIdleUi() {
    setCamEmpty(camVideo, true);
    if (camVideo) { try { camVideo.pause(); } catch (e) {} camVideo.srcObject = null; camVideo.hidden = true; }
    if (camEmpty) camEmpty.hidden = false;
    if (camTag) camTag.hidden = true;
    if (camStop) camStop.hidden = true;
    if (camStart) camStart.hidden = false;
  }
  function stopCamera() {
    if (typeof detOff === 'function') detOff('camera');
    if (cam.stream) {
      cam.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
      cam.stream = null;
    }
    camIdleUi();
    if (cam.state === 'on' || cam.state === 'starting') cam.state = 'stopped';
    renderCamStatus();
  }
  function camErrName(e) {
    var n = (e && e.name) || '';
    if (n === 'NotAllowedError' || n === 'SecurityError' || n === 'PermissionDeniedError') return 'denied';
    if (n === 'NotFoundError' || n === 'DevicesNotFoundError' || n === 'OverconstrainedError') return 'nocam';
    if (n === 'NotReadableError' || n === 'TrackStartError' || n === 'AbortError') return 'busy';
    return 'other';
  }
  function startCamera() {
    var md = navigator.mediaDevices;
    if (!md || !md.getUserMedia) { cam.state = 'insecure'; renderCamStatus(); return; }
    cam.state = 'starting';
    renderCamStatus();
    md.getUserMedia({ video: true, audio: false }).then(function (s) {
      cam.stream = s;
      cam.state = 'on';
      if (camVideo) {
        camVideo.srcObject = s;
        camVideo.hidden = false;
        var pr = camVideo.play();
        if (pr && pr.catch) pr.catch(function () {});
      }
      if (camEmpty) camEmpty.hidden = true;
      if (camTag) camTag.hidden = false;
      if (camStart) camStart.hidden = true;
      setCamEmpty(camVideo, false);
      if (camStop) camStop.hidden = false;
      renderCamStatus();
      var track = s.getVideoTracks && s.getVideoTracks()[0];
      if (track && track.addEventListener) {
        track.addEventListener('ended', function () {
          if (cam.state !== 'on') return;
          cam.stream = null;
          cam.state = 'stopped';
          camIdleUi();
          renderCamStatus();
        });
      }
    }).catch(function (e) {
      cam.state = camErrName(e);
      renderCamStatus();
    });
  }
  if (camStart) camStart.addEventListener('click', startCamera);
  if (camStop) camStop.addEventListener('click', function () { stopCamera(); });
  window.addEventListener('pagehide', function () { if (cam.stream) stopCamera(); });

  /* ---------------- in-browser detector (off by default) ---------------- */
  var detToggles = $$('[data-det-toggle]');
  var detLast = { clip: { key: '', err: false }, camera: { key: '', err: false } };

  var detOrig = new Map();
  $$('[data-det-head]').forEach(function (el) { detOrig.set(el, { key: el.getAttribute('data-ar-key'), text: el.textContent }); });
  $$('[data-det-note]').forEach(function (el) { detOrig.set(el, { key: el.getAttribute('data-ar-key'), text: el.textContent }); });
  /* Copy that names the model. Each checkpoint has its own honesty line, its
     own gap line and its own wording for the clip and camera notes, so a
     switched selector never leaves the other model's name on screen. */
  var MODEL_KEYS = {
    project: {
      note: { clip: 'app.clip.note', camera: 'app.cam.note' },
      honest: 'app.det.honest',
      gap: 'app.det.gap',
      provenance: 'app.det.model.provenance.project'
    },
    uddd: {
      note: { clip: 'app.clip.note.uddd', camera: 'app.cam.note.uddd' },
      honest: 'app.det.uddd.honest',
      gap: 'app.det.uddd.gap',
      provenance: 'app.det.model.provenance.uddd'
    }
  };
  function modelKeys() {
    return MODEL_KEYS[(N.DET && N.DET.model) || 'project'] || MODEL_KEYS.project;
  }
  function setCopy(el, key) {
    el.setAttribute('data-ar-key', key);
    el.textContent = T(key);
  }
  function setDetCopy(kind, on) {
    /* the clip's own "not analysed" flag is true only while the detector is off */
    if (kind === 'clip' && clipTag) clipTag.hidden = on || !clip.url;
    var head = $('[data-det-head="' + kind + '"]');
    if (head) {
      var o = detOrig.get(head);
      if (o) setCopy(head, on ? o.key + '.on' : o.key);
    }
    var note = $('[data-det-note="' + kind + '"]');
    if (note) setCopy(note, modelKeys().note[kind] + (on ? '.on' : ''));
  }
  /* The honesty copy names the backend that is actually running: the recorded
     run was PyTorch on a T4, this is the same weights through WebGPU or WASM. */
  function setBackendCopy(kind, backend) {
    var gpu = backend === 'webgpu';
    var k = modelKeys();
    [['honest', k.honest], ['gap', k.gap]].forEach(function (pair) {
      var el = $('[data-det-' + pair[0] + '="' + kind + '"]');
      if (!el) return;
      setCopy(el, gpu ? pair[1] + '.gpu' : pair[1]);
    });
  }
  /* One pass over every model-dependent line: run it after a model switch and
     after a language switch, since the language layer restores its own
     originals for English and would otherwise leave the old wording. */
  function modelCopy() {
    ['clip', 'camera'].forEach(function (kind) {
      var st = detLast[kind] || {};
      setDetCopy(kind, !!st.on);
      if (st.backend) setBackendCopy(kind, st.backend);
    });
    var k = modelKeys();
    $$('[data-model-note]').forEach(function (el) { setCopy(el, k.provenance); });
  }
  var LOAD_HINT_MS = 45000;
  var detLoadHint = { clip: 0, camera: 0 };
  function detEls(kind) {
    return {
      video: kind === 'clip' ? clipVideo : camVideo,
      canvas: $(kind === 'clip' ? '[data-clip-canvas]' : '[data-cam-canvas]'),
      chip: $('[data-det-chip="' + kind + '"]'),
      status: $('[data-det-status="' + kind + '"]')
    };
  }
  function detStatus(kind, key, isError) {
    if (detLoadHint[kind] && key && !/^app\.det\.st\.loading/.test(key)) {
      clearTimeout(detLoadHint[kind]); detLoadHint[kind] = 0;
    }
    detLast[kind] = Object.assign({}, detLast[kind], { key: key || '', err: !!isError });
    var el = $('[data-det-status="' + kind + '"]');
    if (!el) return;
    el.textContent = key ? T(key) : '';
    el.classList.toggle('is-error', !!isError);
  }
  function detOff(kind, keepStatus) {
    var e = detEls(kind);
    if (N.DET) N.DET.stop();
    if (e.canvas) { e.canvas.hidden = true; if (N.DET) N.DET.clear(e.canvas); }
    if (e.chip) { e.chip.hidden = true; e.chip.textContent = ''; }
    var t = $('[data-det-toggle="' + kind + '"]');
    if (t) t.checked = false;
    detLast[kind].on = false;
    setDetCopy(kind, false);
    if (!keepStatus) detStatus(kind, '', false);
  }
  function detOn(kind) {
    var e = detEls(kind);
    if (!N.DET) return;
    if (kind === 'clip' && !clip.url) { detOff(kind); detStatus(kind, 'app.det.st.noclip', true); return; }
    if (kind === 'camera' && !cam.stream) { detOff(kind); detStatus(kind, 'app.det.st.nocam', true); return; }
    if (!e.video || !e.canvas) return;
    var loadKey = N.DET.model === 'uddd' ? 'app.det.st.loading.uddd' : 'app.det.st.loading';
    detStatus(kind, loadKey, false);
    /* a slow connection should not look like a hang: say it is still going */
    clearTimeout(detLoadHint[kind]);
    detLoadHint[kind] = setTimeout(function () {
      if (detLast[kind] && detLast[kind].key === loadKey) {
        detStatus(kind, loadKey === 'app.det.st.loading' ? 'app.det.st.loading2' : 'app.det.st.loading2.uddd', false);
      }
    }, LOAD_HINT_MS);
    detLast[kind].on = true;
    setDetCopy(kind, true);
    e.canvas.hidden = false;
    N.DET.start({
      video: e.video,
      canvas: e.canvas,
      onStats: function (d) {
        if (d.backend && d.backend !== detLast[kind].backend) {
          detLast[kind].backend = d.backend;
          setBackendCopy(kind, d.backend);
        }
        if (e.chip) {
          e.chip.hidden = false;
          e.chip.textContent = (d.backend ? d.backend + ' \u00b7 ' : '') + d.fps.toFixed(1) + ' fps \u00b7 ' + d.ms.toFixed(0) + ' ms \u00b7 ' + d.dets + ' ' + T('app.det.boxes');
        }
        if (/^app\.det\.st\.loading/.test(detLast[kind].key)) detStatus(kind, '', false);
      },
      onStatus: function (key) { detStatus(kind, key, false); },
      onError: function (code) {
        if (code === 'slow') detStatus(kind, 'app.det.st.slow', false);
        else if (N.DET && N.DET.error === 'gpufail') detStatus(kind, 'app.det.st.gpufail', true);
        else detStatus(kind, 'app.det.st.run', true);
      }
    }).catch(function () {
      var code = N.DET.error;
      if (e.canvas) e.canvas.hidden = true;
      detLast[kind].on = false;
      var t = $('[data-det-toggle="' + kind + '"]');
      if (t) t.checked = false;
      /* the second checkpoint is optional: if it will not load, the console
         goes back to the shipped detector instead of leaving a dead one */
      if (N.DET && N.DET.model !== 'project' && code !== 'nowasm' && code !== 'nogpu') {
        modelApply('project', false);
        setDetCopy(kind, false);
        detStatus(kind, 'app.det.st.modelfail', true);
        return;
      }
      setDetCopy(kind, false);
      detStatus(kind, code === 'nowasm' ? 'app.det.st.nowasm'
        : code === 'nogpu' ? 'app.det.st.nogpu'
        : 'app.det.st.err', true);
    });
  }
  detToggles.forEach(function (t) {
    t.addEventListener('change', function () {
      var kind = t.getAttribute('data-det-toggle');
      if (t.checked) detOn(kind);
      else detOff(kind);
    });
  });

  /* ---------------- backend choice: auto | cpu | gpu ---------------- */
  var BE_KEY = 'naja-det-backend';
  function beButtons() {
    return Array.prototype.slice.call(document.querySelectorAll('[data-be]'));
  }
  function beRender() {
    var pref = (N.DET && N.DET.pref) || 'auto';
    beButtons().forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-be') === pref ? 'true' : 'false');
    });
  }
  function beApply(pref, persist) {
    if (!N.DET) return;
    var was = N.DET.pref;
    N.DET.setBackend(pref);
    beRender();
    if (persist) { try { localStorage.setItem(BE_KEY, pref); } catch (e) {} }
    if (was === pref) return;
    /* restart whatever is running so the new backend takes effect */
    ['clip', 'camera'].forEach(function (kind) {
      var t = $('[data-det-toggle="' + kind + '"]');
      if (t && t.checked) { detOff(kind); t.checked = true; detOn(kind); }
    });
  }
  beButtons().forEach(function (b) {
    b.addEventListener('click', function () { beApply(b.getAttribute('data-be'), true); });
  });

  /* ---------------- which checkpoint runs: project | uddd ---------------- */
  var MODEL_KEY = 'naja-det-model';
  function modelButtons() { return $$('[data-model]'); }
  function modelRender() {
    var id = (N.DET && N.DET.model) || 'project';
    modelButtons().forEach(function (b) {
      var on = b.getAttribute('data-model') === id;
      b.checked = on;
      var card = b.parentNode;
      if (card && card.classList) card.classList.toggle('is-on', on);
    });
  }
  function modelApply(id, persist) {
    if (!N.DET) return;
    var changed = N.DET.setModel(id);
    modelRender();
    if (persist) { try { localStorage.setItem(MODEL_KEY, id); } catch (e) {} }
    if (!changed) return;
    modelCopy();
    /* restart whatever is running so the new checkpoint takes effect; detOff
       drops the boxes and the track ids the other model left behind */
    ['clip', 'camera'].forEach(function (kind) {
      var t = $('[data-det-toggle="' + kind + '"]');
      if (t && t.checked) { detOff(kind); t.checked = true; detOn(kind); }
    });
  }
  modelButtons().forEach(function (b) {
    b.addEventListener('change', function () { modelApply(b.getAttribute('data-model'), true); });
  });

  /* ---------------- boot ---------------- */
  function init() {
    if (N.DET) {
      var storedBe = '', storedModel = '';
      try {
        storedBe = localStorage.getItem(BE_KEY) || '';
        storedModel = localStorage.getItem(MODEL_KEY) || '';
      } catch (e) {}
      if (storedBe === 'cpu' || storedBe === 'gpu' || storedBe === 'auto') N.DET.pref = storedBe;
      if (storedModel === 'project' || storedModel === 'uddd') N.DET.setModel(storedModel);
    }
    beRender();
    modelRender();
    /* GPU pinned on a browser without WebGPU: say it before the visitor tries */
    if (N.DET && N.DET.pref === 'gpu' && !(navigator.gpu && navigator.gpu.requestAdapter)) {
      detStatus('clip', 'app.det.st.nogpu', true);
      detStatus('camera', 'app.det.st.nogpu', true);
    }
    var qm = /[?&]mode=(replay|clip|camera)/.exec(location.search);
    setMode(qm ? qm[1] : 'replay');
    setCamEmpty(clipVideo, true);
    setCamEmpty(camVideo, true);
    renderClipMeta();
    renderCamStatus();
    buildTicks();
    buildPool();
    select(selected);
    renderSwimmerTable();
    renderEpisodes();
    renderMatrix();
    renderFrame();
    if (window.NAJA && NAJA.sparkline) {
      var mount = $('[data-spark]');
      if (mount) NAJA.sparkline(mount, telemetry.map(function (r) { return r[1]; }), { max: 40, ref: 33.3, h: 56 });
    }
    ready = true;
    var h = (location.hash || '').replace('#', '');
    go(SCREENS.indexOf(h) >= 0 ? h : 'detection', false);
  }

  APP.onLang = function () {
    if (!ready) return;
    modelCopy();
    /* a status line written before the switch is still in the old language */
    ['clip', 'camera'].forEach(function (kind) {
      var st = detLast[kind];
      if (st && st.key) detStatus(kind, st.key, st.err);
    });
    // re-render everything that is built in JS
    lastStreamCount = -1;
    state.shown = -1;
    buildTicks2();
    buildPool();
    select(selected);
    renderSwimmerTable();
    renderEpisodes();
    renderMatrix();
    renderFrame();
    if (drill.phase === 'idle') resetDrill();
    renderClipMeta();
    renderCamStatus();
    var mount = $('[data-spark]');
    if (mount && NAJA.sparkline) NAJA.sparkline(mount, telemetry.map(function (r) { return r[1]; }), { max: 40, ref: 33.3, h: 56 });
    go($$('.screen').filter(function (s) { return s.classList.contains('is-on'); })[0].getAttribute('data-screen'), false);
  };

  function buildTicks2() {
    if (!trackEl) return;
    $$('.tl-tick', trackEl).forEach(function (t) { t.remove(); });
    buildTicks();
  }

  window.addEventListener('hashchange', function () {
    var h = (location.hash || '').replace('#', '');
    if (SCREENS.indexOf(h) >= 0) go(h, false);
  });

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})(window.NAJA);

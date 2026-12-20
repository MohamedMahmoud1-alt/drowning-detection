/* NAJAT — charts. Hand-built SVG, no libraries, no build step.
   Every series is read from window.RUN_DATA, which is generated from the
   repository's own result files (see assets/js/data.js for the sources). */
(function (N) {
  'use strict';
  var D = window.RUN_DATA;
  var SVGNS = 'http://www.w3.org/2000/svg';

  function el(tag, attrs, parent) {
    var e = document.createElementNS(SVGNS, tag);
    for (var k in attrs) if (attrs.hasOwnProperty(k)) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function txt(parent, x, y, s, cls, anchor) {
    var t = el('text', { x: x, y: y, class: cls || '' }, parent);
    if (anchor) t.setAttribute('text-anchor', anchor);
    t.textContent = s;
    return t;
  }
  function frame(w, h) {
    var svg = el('svg', { viewBox: '0 0 ' + w + ' ' + h, class: 'chart', role: 'img' });
    return svg;
  }
  function gridY(svg, x0, x1, y, cls) {
    var g = svg.querySelector('.grid') || el('g', { class: 'grid' }, svg);
    el('line', { x1: x0, x2: x1, y1: y, y2: y }, g);
  }

  /* ---- 1. training curve ---- */
  function training(mount) {
    var data = D.training;
    var w = 660, h = 300, L = 52, R = 16, T = 18, B = 40;
    var svg = frame(w, h);
    var iw = w - L - R, ih = h - T - B;
    var maxY = 0.4;
    var x = function (i) { return L + (i / (data.length - 1)) * iw; };
    var y = function (v) { return T + ih - (v / maxY) * ih; };

    var g = el('g', { class: 'grid' }, svg);
    for (var v = 0; v <= 0.4; v += 0.1) {
      el('line', { x1: L, x2: L + iw, y1: y(v), y2: y(v) }, g);
      txt(svg, L - 8, y(v) + 3, v.toFixed(1), '', 'end');
    }
    var ax = el('g', { class: 'axis' }, svg);
    el('line', { x1: L, x2: L + iw, y1: T + ih, y2: T + ih }, ax);
    data.forEach(function (d, i) { txt(svg, x(i), T + ih + 16, String(d.epoch), '', 'middle'); });
    txt(svg, L + iw / 2, h - 4, N.t('chart.epoch'), 'lbl', 'middle');

    var path = function (key) {
      return data.map(function (d, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(d[key]).toFixed(1); }).join(' ');
    };
    el('path', { d: path('map5095'), class: 'line-b' }, svg);
    el('path', { d: path('map50'), class: 'line-a' }, svg);
    data.forEach(function (d, i) {
      el('circle', { cx: x(i), cy: y(d.map50), r: 2.6, class: 'dot' }, svg);
    });

    var best = data.reduce(function (a, b) { return b.map50 > a.map50 ? b : a; });
    var bi = data.indexOf(best);
    el('circle', { cx: x(bi), cy: y(best.map50), r: 6, fill: 'none', stroke: 'var(--accent)', 'stroke-width': 1.2, opacity: .55 }, svg);
    txt(svg, x(bi) + 10, y(best.map50) - 10, best.map50.toFixed(3) + ' · ' + N.t('chart.best'), 'val');

    // legend
    var lg = el('g', {}, svg);
    el('line', { x1: L, x2: L + 16, y1: T + 6, y2: T + 6, class: 'line-a' }, lg);
    txt(svg, L + 22, T + 9, 'mAP@50', 'lbl');
    el('line', { x1: L + 92, x2: L + 108, y1: T + 6, y2: T + 6, class: 'line-b' }, lg);
    txt(svg, L + 114, T + 9, 'mAP@50-95', 'lbl');
    return svg;
  }

  /* ---- 2. per class precision / recall ---- */
  function perclass(mount) {
    var c = D.confusion.cells; // rows predicted, cols true: swim, drown, background
    var tpSwim = c[0][0], tpDrown = c[1][1];
    var predSwim = c[0][0] + c[0][1] + c[0][2];
    var predDrown = c[1][0] + c[1][1] + c[1][2];
    var trueSwim = c[0][0] + c[1][0] + c[2][0];
    var trueDrown = c[0][1] + c[1][1] + c[2][1];
    var series = [
      { k: 'drown', m: 'precision', v: 100 * tpDrown / predDrown },
      { k: 'drown', m: 'recall', v: 100 * tpDrown / trueDrown },
      { k: 'swim', m: 'precision', v: 100 * tpSwim / predSwim },
      { k: 'swim', m: 'recall', v: 100 * tpSwim / trueSwim }
    ];
    var w = 660, h = 280, L = 44, R = 16, T = 20, B = 58;
    var svg = frame(w, h);
    var iw = w - L - R, ih = h - T - B;
    var maxY = 50;
    var y = function (v) { return T + ih - (v / maxY) * ih; };
    var g = el('g', { class: 'grid' }, svg);
    for (var v = 0; v <= 50; v += 10) {
      el('line', { x1: L, x2: L + iw, y1: y(v), y2: y(v) }, g);
      txt(svg, L - 8, y(v) + 3, v + '%', '', 'end');
    }
    var bw = iw / series.length;
    series.forEach(function (s, i) {
      var bx = L + i * bw + bw * 0.18, bwd = bw * 0.64;
      var cls = s.k === 'drown' ? (s.m === 'precision' ? 'bar-alert' : 'bar-a') : 'bar-c';
      el('rect', { x: bx, y: y(s.v), width: bwd, height: T + ih - y(s.v), class: cls, rx: 2 }, svg);
      txt(svg, bx + bwd / 2, y(s.v) - 6, s.v.toFixed(1) + '%', 'val', 'middle');
      txt(svg, bx + bwd / 2, T + ih + 15, N.t('chart.' + s.k), 'lbl', 'middle');
      txt(svg, bx + bwd / 2, T + ih + 29, N.t('chart.' + s.m), '', 'middle');
    });
    // baseline: every box called drown -> precision = true drown / all true boxes
    var baseline = 100 * trueDrown / (trueSwim + trueDrown + 0);
    var by = y(baseline);
    el('line', { x1: L, x2: L + iw, y1: by, y2: by, class: 'ref' }, svg);
    el('line', { x1: L, x2: L + iw, y1: T + ih, y2: T + ih, class: 'axis' }, svg);
    var key = document.createElement('div');
    key.className = 'chart-key';
    key.innerHTML = '<span><i></i>' + N.t('chart.baseline') + '</span>';
    mount.appendChild(key);
    return svg;
  }

  /* ---- 3. latency distribution ---- */
  function latency(mount) {
    var buckets = [['<14', 0, 14], ['14–18', 14, 18], ['18–22', 18, 22], ['22–26', 22, 26], ['26–33.3', 26, 33.3], ['>33.3', 33.3, 1e9]];
    var counts = buckets.map(function () { return 0; });
    D.telemetry.forEach(function (row) {
      var ms = row[1];
      for (var i = 0; i < buckets.length; i++) {
        if (ms >= buckets[i][1] && ms < buckets[i][2]) { counts[i]++; break; }
      }
    });
    var w = 660, h = 292, L = 48, R = 16, T = 22, B = 74;
    var svg = frame(w, h);
    var iw = w - L - R, ih = h - T - B;
    var maxY = 400;
    var y = function (v) { return T + ih - (v / maxY) * ih; };
    var g = el('g', { class: 'grid' }, svg);
    for (var v = 0; v <= 400; v += 100) {
      el('line', { x1: L, x2: L + iw, y1: y(v), y2: y(v) }, g);
      txt(svg, L - 8, y(v) + 3, String(v), '', 'end');
    }
    var bw = iw / buckets.length;
    counts.forEach(function (n, i) {
      var bx = L + i * bw + bw * 0.16, bwd = bw * 0.68;
      var over = i === buckets.length - 1;
      el('rect', { x: bx, y: y(n), width: bwd, height: T + ih - y(n), class: over ? 'bar-alert' : 'bar-a', rx: 2 }, svg);
      txt(svg, bx + bwd / 2, y(n) - 6, String(n), 'val', 'middle');
      txt(svg, bx + bwd / 2, T + ih + 15, buckets[i][0], '', 'middle');
    });
    txt(svg, L + iw / 2, h - 10, N.t('chart.latency'), 'lbl', 'middle');
    el('line', { x1: L, x2: L + iw, y1: T + ih, y2: T + ih, class: 'axis' }, svg);
    var key = document.createElement('div');
    key.className = 'chart-key';
    key.innerHTML = '<span><i class="alert"></i>' + N.t('chart.over') + ' · ' + N.t('chart.budget') + '</span>';
    mount.appendChild(key);
    return svg;
  }

  /* ---- 4. transfer ---- */
  function transfer(mount) {
    var E = D.external;
    var rows = [
      { label: N.t('chart.uddd'), v: E.uddd, note: E.uddd.toFixed(3) },
      { label: N.t('chart.full'), v: E.full, note: E.full.toFixed(3) },
      { label: N.t('chart.crop'), v: E.crop, note: E.crop.toFixed(3) }
    ];
    var w = 660, h = 246, L = 156, R = 62, T = 26, B = 40;
    var svg = frame(w, h);
    var iw = w - L - R;
    var maxY = 0.8;
    var x = function (v) { return L + (v / maxY) * iw; };
    var rh = 34, gap = 22;
    var g = el('g', { class: 'grid' }, svg);
    for (var v = 0; v <= 0.8; v += 0.2) {
      el('line', { x1: x(v), x2: x(v), y1: T - 6, y2: T + rows.length * (rh + gap) - gap + 6 }, g);
      txt(svg, x(v), T + rows.length * (rh + gap) - gap + 22, v.toFixed(1), '', 'middle');
    }
    rows.forEach(function (r, i) {
      var yy = T + i * (rh + gap);
      txt(svg, L - 14, yy + rh / 2 + 4, r.label, 'lbl', 'end');
      var bw = Math.max(x(r.v) - L, 1.2);
      el('rect', { x: L, y: yy, width: bw, height: rh, class: i === 0 ? 'bar-a' : 'bar-alert', rx: 2 }, svg);
      txt(svg, L + bw + 10, yy + rh / 2 + 4, r.note, 'val');
    });
    el('line', { x1: L, x2: L, y1: T - 6, y2: T + rows.length * (rh + gap) - gap + 6, class: 'axis' }, svg);
    txt(svg, L + iw / 2, h - 6, N.t('chart.map'), 'lbl', 'middle');
    return svg;
  }

  var renderers = { training: training, perclass: perclass, latency: latency, transfer: transfer };

  N.renderCharts = function (root) {
    (root || document).querySelectorAll('[data-chart]').forEach(function (mount) {
      var kind = mount.getAttribute('data-chart');
      if (!renderers[kind] || !D) return;
      mount.innerHTML = '';
      try { mount.appendChild(renderers[kind](mount)); } catch (e) { /* leave empty rather than break the page */ }
    });
  };

  /* ---- sparkline used by the console ---- */
  N.sparkline = function (mount, values, opts) {
    opts = opts || {};
    var w = opts.w || 220, h = opts.h || 44, pad = 2;
    var svg = frame(w, h);
    svg.setAttribute('preserveAspectRatio', 'none');
    var max = opts.max || Math.max.apply(null, values);
    var min = opts.min != null ? opts.min : 0;
    var pts = values.map(function (v, i) {
      var x = pad + (i / (values.length - 1)) * (w - pad * 2);
      var y = h - pad - ((v - min) / (max - min || 1)) * (h - pad * 2);
      return [x, y];
    });
    var d = pts.map(function (p, i) { return (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1); }).join(' ');
    el('path', { d: d + ' L' + pts[pts.length - 1][0].toFixed(1) + ' ' + (h - pad) + ' L' + pts[0][0].toFixed(1) + ' ' + (h - pad) + ' Z', class: 'area' }, svg);
    el('path', { d: d, class: 'line-a', 'stroke-width': 1.6 }, svg);
    if (opts.ref != null) {
      var ry = h - pad - ((opts.ref - min) / (max - min || 1)) * (h - pad * 2);
      el('line', { x1: 0, x2: w, y1: ry, y2: ry, class: 'ref' }, svg);
    }
    mount.innerHTML = '';
    mount.appendChild(svg);
  };
})(window.NAJAT);

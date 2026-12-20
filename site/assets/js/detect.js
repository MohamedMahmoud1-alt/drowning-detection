/* NAJA — in-browser detection.
   The project's own YOLO26n detector, exported to ONNX, run locally with
   onnxruntime-web. Nothing is sent anywhere: the model, the WASM runtime and
   the frames all stay in this tab. Off by default. */
window.NAJA = window.NAJA || {};
(function (N) {
  'use strict';

  var ORT_DIR = 'assets/ort/';
  /* the webgpu build carries both the WebGPU and the WebAssembly execution
     providers, so one script serves every backend choice */
  var ORT_SCRIPT = 'ort.webgpu.min.js';
  var MODEL_URL = 'assets/model/best.onnx';
  var SIZE = 640;           // the input size the pipeline ran at
  var GPU_FIRST_MS = 4000;  // a GPU that cannot finish one frame in this long is not usable here
  var CONF = 0.25;          // the threshold the reported metrics were measured at
  var IOU = 0.45;
  var NAMES = ['swim', 'drown'];

  var DET = N.DET = {
    state: 'off',           // off | loading | running | error | unavailable
    pref: 'auto',           // auto | cpu | gpu  (what the visitor asked for)
    backend: '',            // webgpu | wasm    (what actually ran)
    fps: 0,
    ms: 0,
    frames: 0,
    dets: 0,
    error: ''
  };

  var ort = null, session = null, loading = null;
  var work = document.createElement('canvas');
  work.width = SIZE; work.height = SIZE;
  var wctx = work.getContext('2d', { willReadFrequently: true });

  var target = null;   // { video, canvas, ctx, onStats, onError }
  var raf = 0, busy = false, lastTime = -1;
  var times = [], lastDets = [], nextId = 1, slowWarned = false;

  function loadScript(src) {
    return new Promise(function (res, rej) {
      var s = document.createElement('script');
      s.src = src;
      s.onload = res;
      s.onerror = function () { rej(new Error('script')); };
      document.head.appendChild(s);
    });
  }

  function createWasm() {
    var opts = { executionProviders: ['wasm'], graphOptimizationLevel: 'all' };
    return ort.InferenceSession.create(MODEL_URL, opts).catch(function (err) {
      /* a threaded build can fail where the page is not cross-origin isolated
         or the device cannot spawn workers: fall back to one thread rather
         than losing the detector */
      if (ort.env.wasm.numThreads <= 1) throw err;
      ort.env.wasm.numThreads = 1;
      return ort.InferenceSession.create(MODEL_URL, opts);
    }).then(function (s) {
      DET.backend = 'wasm';
      return s;
    });
  }

  /* Resolves with a WebGPU session, or null if WebGPU is not usable here for
     any reason. Never rejects: the caller decides what a null means. */
  function createGpu() {
    return Promise.resolve().then(function () {
      if (typeof navigator === 'undefined' || !navigator.gpu || !navigator.gpu.requestAdapter) return null;
      return navigator.gpu.requestAdapter().then(function (adapter) {
        if (!adapter) return null;
        return ort.InferenceSession.create(MODEL_URL, {
          executionProviders: ['webgpu'],
          graphOptimizationLevel: 'all'
        }).then(function (s) {
          DET.backend = 'webgpu';
          return s;
        }).catch(function () { return null; });
      }).catch(function () { return null; });
    }).catch(function () { return null; });
  }

  DET.load = function () {
    if (session) return Promise.resolve(session);
    if (loading) return loading;
    loading = (function () {
      if (typeof WebAssembly === 'undefined') {
        DET.state = 'unavailable'; DET.error = 'nowasm';
        return Promise.reject(new Error('nowasm'));
      }
      return loadScript(ORT_DIR + ORT_SCRIPT).then(function () {
        ort = window.ort;
        if (!ort || !ort.InferenceSession) throw new Error('noort');
        /* 1.19+ resolves the wasm loader as a module, so this must be absolute */
        ort.env.wasm.wasmPaths = new URL(ORT_DIR, document.baseURI).href;
        var threads = (typeof SharedArrayBuffer !== 'undefined' && self.crossOriginIsolated)
          ? Math.max(1, Math.min(4, navigator.hardwareConcurrency || 1)) : 1;
        ort.env.wasm.numThreads = threads;
        ort.env.wasm.simd = true;
        DET.backend = '';
        if (DET.pref === 'cpu') return createWasm();
        return createGpu().then(function (gpuSession) {
          if (gpuSession) return gpuSession;
          /* GPU pinned by the visitor: do not quietly run on the CPU instead */
          if (DET.pref === 'gpu') throw new Error('nogpu');
          return createWasm();
        });
      }).then(function (s) {
        session = s;
        return s;
      }).catch(function (e) {
        DET.state = 'error';
        DET.backend = '';
        DET.error = (e && (e.message === 'nowasm' || e.message === 'nogpu')) ? e.message : 'load';
        throw e;
      });
    })();
    return loading;
  };

  /* Switching backend drops the loaded session; the next start rebuilds it. */
  DET.setBackend = function (pref) {
    if (pref !== 'auto' && pref !== 'cpu' && pref !== 'gpu') return;
    if (DET.pref === pref) return;
    DET.pref = pref;
    session = null; loading = null;
  };

  function letterbox(video) {
    var vw = video.videoWidth, vh = video.videoHeight;
    var scale = Math.min(SIZE / vw, SIZE / vh);
    var dw = Math.round(vw * scale), dh = Math.round(vh * scale);
    var dx = Math.round((SIZE - dw) / 2), dy = Math.round((SIZE - dh) / 2);
    wctx.fillStyle = '#727272';
    wctx.fillRect(0, 0, SIZE, SIZE);
    wctx.drawImage(video, dx, dy, dw, dh);
    return { scale: scale, dx: dx, dy: dy, vw: vw, vh: vh };
  }

  function tensorFrom(meta) {
    var img = wctx.getImageData(0, 0, SIZE, SIZE).data;
    var f = new Float32Array(3 * SIZE * SIZE);
    var area = SIZE * SIZE;
    for (var i = 0, p = 0; i < area; i++, p += 4) {
      f[i] = img[p] / 255;
      f[i + area] = img[p + 1] / 255;
      f[i + area * 2] = img[p + 2] / 255;
    }
    return new ort.Tensor('float32', f, [1, 3, SIZE, SIZE]);
  }

  function iou(a, b) {
    var x1 = Math.max(a.x1, b.x1), y1 = Math.max(a.y1, b.y1);
    var x2 = Math.min(a.x2, b.x2), y2 = Math.min(a.y2, b.y2);
    var w = Math.max(0, x2 - x1), h = Math.max(0, y2 - y1);
    var inter = w * h;
    if (!inter) return 0;
    var ua = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1) - inter;
    return inter / ua;
  }

  function nms(boxes) {
    boxes.sort(function (a, b) { return b.score - a.score; });
    var keep = [];
    for (var i = 0; i < boxes.length; i++) {
      var ok = true;
      for (var j = 0; j < keep.length; j++) {
        if (iou(boxes[i], keep[j]) > IOU) { ok = false; break; }
      }
      if (ok) keep.push(boxes[i]);
    }
    return keep;
  }

  function decode(out, meta) {
    var d = out.data, n = out.dims[2], stride = out.dims[1];
    var boxes = [];
    for (var i = 0; i < n; i++) {
      var cx = d[i], cy = d[n + i], w = d[2 * n + i], h = d[3 * n + i];
      var best = 0, cls = 0;
      for (var c = 0; c < stride - 4; c++) {
        var s = d[(4 + c) * n + i];
        if (s > best) { best = s; cls = c; }
      }
      if (best < CONF) continue;
      var x1 = (cx - w / 2 - meta.dx) / meta.scale;
      var y1 = (cy - h / 2 - meta.dy) / meta.scale;
      var x2 = (cx + w / 2 - meta.dx) / meta.scale;
      var y2 = (cy + h / 2 - meta.dy) / meta.scale;
      boxes.push({
        x1: Math.max(0, x1), y1: Math.max(0, y1),
        x2: Math.min(meta.vw, x2), y2: Math.min(meta.vh, y2),
        score: best, cls: cls
      });
    }
    return nms(boxes);
  }

  /* greedy IoU tracking so a box keeps its number between frames */
  function track(boxes) {
    var prev = lastDets, used = {};
    boxes.forEach(function (b) {
      var bestI = -1, bestV = 0.3;
      for (var i = 0; i < prev.length; i++) {
        if (used[i]) continue;
        var v = iou(b, prev[i]);
        if (v > bestV) { bestV = v; bestI = i; }
      }
      if (bestI >= 0) { used[bestI] = 1; b.id = prev[bestI].id; }
      else { b.id = nextId++; }
    });
    lastDets = boxes;
    return boxes;
  }

  function css(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v && v.trim()) || fallback;
  }

  function labelFor(b) {
    var state = b.cls === 1 ? N.t('app.det.state.drown') : N.t('app.det.state.swim');
    return state + ' ' + b.score.toFixed(2);
  }

  function draw(boxes, video, canvas) {
    var ctx = canvas.getContext('2d');
    var w = video.videoWidth, h = video.videoHeight;
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    ctx.clearRect(0, 0, w, h);
    var cSwim = css('--mark-active', '#2F7A4E');
    var cDrown = css('--mark-sub', '#B57A12');
    var cInk = css('--paper', '#F4F2EC');
    var fs = Math.max(10, Math.min(15, Math.round(w / 84)));
    ctx.lineWidth = Math.max(1.5, w / 640);
    ctx.font = '600 ' + fs + 'px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    ctx.direction = 'ltr';   /* the canvas inherits the page's RTL direction otherwise */
    boxes.forEach(function (b) {
      var col = b.cls === 1 ? cDrown : cSwim;
      ctx.strokeStyle = col;
      ctx.strokeRect(b.x1, b.y1, b.x2 - b.x1, b.y2 - b.y1);
      var text = labelFor(b);
      var tw = ctx.measureText(text).width;
      var padX = fs * 0.45, padY = fs * 0.34;
      var bw = tw + padX * 2, bh = fs + padY * 2;
      var bx = Math.max(0, Math.min(b.x1, w - bw - 1));
      var by = b.y1 - bh - 2;
      if (by < 0) by = Math.min(h - bh - 1, b.y1 + 2);
      ctx.globalAlpha = 0.92;
      ctx.fillStyle = col;
      ctx.fillRect(bx, by, bw, bh);
      ctx.globalAlpha = 1;
      ctx.fillStyle = cInk;
      ctx.fillText(text, bx + padX, by + bh / 2 + 0.5);
    });
  }

  /* One inference, with a single rescue when the GPU provider fails or stalls.
     A WebGPU session can be created and still never finish a frame on a given
     device, so the first GPU frame is on a clock: past it, Auto drops to the
     CPU and says so, and a pinned GPU reports the failure instead of hanging. */
  var gpuRescued = false;
  function runOnce(meta) {
    var feeds = { images: tensorFrom(meta) };
    var run = session.run(feeds);
    if (DET.backend === 'webgpu' && DET.frames === 0) {
      run = Promise.race([run, new Promise(function (_, rej) {
        setTimeout(function () { rej(new Error('gpu-timeout')); }, GPU_FIRST_MS);
      })]);
    }
    return run.catch(function (err) {
      if (DET.backend !== 'webgpu' || DET.pref === 'gpu' || gpuRescued) {
        if (DET.backend === 'webgpu' && DET.pref === 'gpu') DET.error = 'gpufail';
        throw err;
      }
      gpuRescued = true;
      return createWasm().then(function (s) {
        session = s;
        if (target && target.onStatus) target.onStatus('app.det.st.gpufellback');
        return session.run({ images: tensorFrom(meta) });
      });
    });
  }

  function tick() {
    if (!target) return;
    raf = requestAnimationFrame(tick);
    if (busy || !session) return;
    var v = target.video;
    if (!v.videoWidth || v.readyState < 2) return;
    if (v.paused && v.currentTime === lastTime) return;   // nothing new to look at
    lastTime = v.currentTime;
    busy = true;
    var meta = letterbox(v);
    var t0 = performance.now();
    runOnce(meta).then(function (res) {
      var out = res[session.outputNames[0]];
      var boxes = decode(out, meta);
      draw(boxes, v, target.canvas);
      var dt = performance.now() - t0;
      times.push(dt);
      if (times.length > 15) times.shift();
      var mean = times.reduce(function (a, b) { return a + b; }, 0) / times.length;
      DET.ms = mean;
      DET.fps = 1000 / mean;
      DET.frames += 1;
      DET.dets = boxes.length;
      if (target.onStats) target.onStats(DET);
      if (!slowWarned && DET.frames === 20 && DET.fps < 1.5) {
        slowWarned = true;
        if (target.onError) target.onError('slow');
      }
      busy = false;
    }).catch(function (e) {
      busy = false;
      DET.state = 'error'; DET.error = 'run';
      if (target.onError) target.onError('run', e);
    });
  }

  DET.start = function (opts) {
    gpuRescued = false;
    target = opts;
    DET.state = 'loading';
    DET.error = '';
    times = []; lastDets = []; nextId = 1; slowWarned = false; DET.frames = 0;
    return DET.load().then(function () {
      DET.state = 'running';
      if (!raf) raf = requestAnimationFrame(tick);
      return DET;
    }).catch(function (e) {
      DET.state = DET.error === 'nowasm' ? 'unavailable' : 'error';
      throw e;
    });
  };

  DET.stop = function () {
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    target = null;
    DET.state = 'off';
    DET.fps = 0; DET.ms = 0; DET.frames = 0; DET.dets = 0;
    lastTime = -1;
    lastDets = [];
  };

  DET.clear = function (canvas) {
    if (!canvas) return;
    var ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  };
})(window.NAJA);

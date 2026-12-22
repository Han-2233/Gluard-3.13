/* live-flv-wc-render.js — ① HTTP-FLV：WebCodecs 直解 + Canvas 渲染（零点击播放路径）。

   为什么需要这条路径（2026-11-16 微信端实测结论）：
     · 微信 XWEB（Chromium 内核的 WebView）默认开启 mediaPlaybackRequiresUserGesture，
       <video> + MSE(blob:) 的静音自动播放在【策略层】被拒，play() 抛 NotAllowedError；
       即使用户真的点了屏幕，前两次 play() 仍会被拒。
     · ③ WebRTC 能零点击，是因为 Chromium 对 srcObject=MediaStream 有自动播放豁免。
     · Canvas 绘制完全不在自动播放策略管辖范围内 —— 所以「同一路 HTTP-FLV、同一路 H.264、
       不重编码、不加服务器」的前提下，本模块用 WebCodecs 在浏览器内解 H.264 并直接画到 canvas，
       就能做到微信端零点击出画面。

   职能边界：只服务 ①；不改 ②③④、不改服务端、不改后台配置。
   失败语义（与 ② 对齐）：canvas 失败绝不跨引擎回退 MSE（微信死路）；无 WebCodecs 属能力探测
   → 正常选 MSE；canvas 运行期首帧超时/断流/解码失败 → 按播放链走 L.recover('flv')。*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var ctl = null;
  var FIRST_FRAME_DEADLINE = 9000;   /* 起播首帧上限（毫秒） */
  var STALL_LIMIT = 8000;             /* 已出帧后允许的最大断流 */

  L.flvWebCodecsSupported = function () {
    try {
      return !!(window.VideoDecoder && window.EncodedVideoChunk && window.VideoFrame);
    } catch (e) { return false; }
  };

  L.flvCanvasStop = function () {
    if (!ctl) return;
    ctl.stopped = true;
    try { if (ctl.timer) clearInterval(ctl.timer); } catch (e) {}
    try { if (ctl.abort) ctl.abort.abort(); } catch (e) {}
    try { if (ctl.reader && ctl.reader.cancel) ctl.reader.cancel(); } catch (e) {}
    try { if (ctl.dec && ctl.dec.state && ctl.dec.state !== 'closed') ctl.dec.close(); } catch (e) {}
    try {
      if (ctl.canvas && ctl.canvas.parentNode) ctl.canvas.parentNode.removeChild(ctl.canvas);
    } catch (e) {}
    ctl = null;
  };

  /* 启动 ① 的 WebCodecs 直解路径。url 必须是绝对地址（Worker/iframe 同源均可）。 */
  L.startFlvCanvas = function (videoEl, myGen, url) {
    L.flvCanvasStop();
    /* WebCodecs 不可用 = 能力探测阶段（还没真正进 canvas 路径）→ 正常选 MSE，不算回退。 */
    if (!L.flvWebCodecsSupported()) {
      L.clog('flv canvas unsupported -> startFlv(mse)');
      L.flvEngine = 'mse';
      if (videoEl) { L.startFlv(videoEl, myGen); }
      else { L.recover('flv', 'canvas-unsupported-no-el'); }
      return;
    }
    var box = L.ensureBox();
    if (!box) {
      L.clog('flv canvas no-box -> chain recover');
      L.recover('flv', 'canvas-no-box');
      return;
    }

    var c = {
      myGen: myGen, stopped: false, url: url,
      canvas: null, ctx: null, dec: null, reader: null, abort: null,
      w: 0, h: 0, drawn: 0, lastFrameAt: 0, startedAt: Date.now(),
      firstAnnounced: false, timer: null, needKey: true, videoRoute: 'unknown'
    };
    ctl = c;

    function alive() { return !c.stopped && c.myGen === L.gen; }

    /* 运行期失败：按播放链走，绝不跨引擎回退 MSE（微信死路，与 ② 对齐）。 */
    function fail(reason) {
      if (!alive()) return;
      L.clog('flv canvas fail reason=' + reason + ' -> chain recover');
      L.log('① WebCodecs 直解失败（' + reason + '）· 按播放链处理，不回退 MSE', 'fail');
      L.flvCanvasStop();
      L.recover('flv', reason);
    }

    /* ---- 画面呈现：canvas 为主；若内核允许 MediaStream 自动播放，则改由 <video> 呈现 ---- */
    function ensureCanvas(w, h) {
      if (!c.canvas) {
        var cv = document.createElement('canvas');
        cv.id = 'gluard-flv-canvas';
        cv.style.cssText = 'display:block;width:100%;height:100%;object-fit:contain;background:#000';
        box.appendChild(cv);
        c.canvas = cv;
        c.ctx = cv.getContext('2d', { alpha: false });
      }
      if (w && h && (c.canvas.width !== w || c.canvas.height !== h)) {
        c.canvas.width = w;
        c.canvas.height = h;
      }
      return c.canvas;
    }

    function showCanvasOnly() {
      if (c.videoEl && c.videoEl.style) c.videoEl.style.display = 'none';
      if (c.canvas && c.canvas.style) c.canvas.style.display = 'block';
    }

    /* canvas.captureStream() → <video srcObject>：若内核对 MediaStream 豁免自动播放，
       就让 <video> 继续当显示面（后台性能探针/远程截图仍能取到视频元素）。 */
    function tryVideoRoute() {
      try {
        if (!c.canvas || !c.videoEl || !c.canvas.captureStream) return;
        var stream = c.canvas.captureStream(30);
        c.videoEl.srcObject = stream;
        c.videoEl.setAttribute('autoplay', '');
        c.videoEl.setAttribute('muted', '');
        c.videoEl.setAttribute('playsinline', '');
        c.videoEl.autoplay = true; c.videoEl.muted = true; c.videoEl.playsInline = true;
        var p = c.videoEl.play();
        if (!p || typeof p.then !== 'function') { showCanvasOnly(); return; }
        p.then(function () {
          if (!alive()) return;
          c.videoRoute = 'video';
          c.videoEl.style.display = '';
          c.canvas.style.opacity = '0';      /* 保留在 DOM 里，captureStream 仍能取到帧 */
          L.clog('flv canvas display=video(srcObject)');
        }).catch(function () {
          if (!alive()) return;
          c.videoRoute = 'canvas';
          showCanvasOnly();
          L.clog('flv canvas display=canvas');
        });
      } catch (e) {
        showCanvasOnly();
      }
    }

    /* ---- 解码器 ---- */
    function onDecoded(frame) {
      if (!alive()) { try { frame.close(); } catch (e) {} return; }
      try {
        var w = frame.codedWidth || c.w || 640;
        var h = frame.codedHeight || c.h || 480;
        ensureCanvas(w, h);
        c.w = w; c.h = h;
        if (c.ctx) c.ctx.drawImage(frame, 0, 0, w, h);
        c.drawn++;
        c.lastFrameAt = Date.now();
        if (!c.firstAnnounced) {
          c.firstAnnounced = true;
          L.clog('flv canvas first frame ' + w + 'x' + h + ' via=webcodecs');
          L.log('① WebCodecs 直解已出画面 ' + w + 'x' + h + '（零点击路径）', 'check');
          tryVideoRoute();
          if (L.onFirstFrame) L.onFirstFrame('flv');
        }
      } catch (e) {
        /* 画一帧失败不算致命，继续下一帧 */
      }
      try { frame.close(); } catch (e) {}
    }

    function makeDecoder(cfg) {
      var dec = new window.VideoDecoder({
        output: onDecoded,
        error: function (err) { fail('decoder:' + ((err && err.message) || err)); }
      });
      dec.configure({
        codec: cfg.codec,
        description: cfg.description,
        codedWidth: cfg.width,
        codedHeight: cfg.height,
        optimizeForLatency: true,
        hardwareAcceleration: 'no-preference'
      });
      c.dec = dec;
      c.decoderReady = true;
      L.clog('flv canvas codec=' + cfg.codec + ' ' + cfg.width + 'x' + cfg.height);
    }

    /* ---- FLV 解包 → 解码 ---- */
    var demux = L.flvDemux({
      onSequenceHeader: function (avcC) {
        if (!alive() || c.decoderReady) return;
        var cfg = L.flvParseAvcC(avcC);
        if (!cfg) { fail('bad-avcc'); return; }
        if (!(cfg.width > 0 && cfg.height > 0)) {
          /* SPS 解析不出来时用 640x480 兜底（本服务器固定 baseline 640x480） */
          cfg.width = 640; cfg.height = 480;
          L.clog('flv canvas sps-dim-fallback 640x480');
        }
        try { makeDecoder(cfg); }
        catch (e) { fail('configure:' + ((e && e.message) || e)); }
      },
      onFrame: function (f) {
        if (!alive() || !c.decoderReady) return;
        try {
          if (c.needKey) {
            if (!f.key) return;      /* 解码器必须从关键帧起步 */
            c.needKey = false;
          }
          var chunk = new window.EncodedVideoChunk({
            type: f.key ? 'key' : 'delta',
            timestamp: f.ts * 1000,   /* FLV 毫秒 → WebCodecs 微秒 */
            data: f.data
          });
          c.dec.decode(chunk);
        } catch (e) {
          fail('decode:' + ((e && e.message) || e));
        }
      },
      onError: function (msg) { fail('demux:' + msg); }
    });

    /* ---- 拉流 ---- */
    function pump() {
      if (!alive()) return;
      c.reader.read().then(function (r) {
        if (!alive()) return;
        if (r.done) { fail('stream-ended'); return; }
        demux.push(r.value);
        pump();
      }).catch(function (e) {
        if (alive()) fail('read:' + ((e && e.message) || e));
      });
    }

    try {
      c.abort = new AbortController();
      c.videoEl = videoEl;
      showCanvasOnly();
      fetch(url, { signal: c.abort.signal, cache: 'no-store' })
        .then(function (res) {
          if (!res.ok) throw new Error('http-' + res.status);
          if (!res.body || !res.body.getReader) throw new Error('no-stream');
          return res.body.getReader();
        })
        .then(function (reader) {
          if (!alive()) return;
          c.reader = reader;
          pump();
        })
        .catch(function (e) {
          if (alive()) fail('fetch:' + ((e && e.message) || e));
        });
    } catch (e) {
      fail('start:' + ((e && e.message) || e));
      return;
    }

    /* ---- 看门狗：首帧超时 / 断流 → 按链走（不回退 MSE） ---- */
    c.timer = setInterval(function () {
      if (!alive()) { L.flvCanvasStop(); return; }
      var now = Date.now();
      if (!c.firstAnnounced) {
        if (now - c.startedAt > FIRST_FRAME_DEADLINE) fail('no-first-frame');
        return;
      }
      if (now - c.lastFrameAt > STALL_LIMIT) fail('stall');
    }, 500);
  };
})(window.__LIVE__);

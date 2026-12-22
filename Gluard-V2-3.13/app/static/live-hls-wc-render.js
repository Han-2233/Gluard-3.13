/* live-hls-wc-render.js — ② HLS：WebCodecs 直解 + Canvas 渲染（② 内部零点击特例路径）。

   背景：微信 XWEB 在策略层拒绝 <video>+MSE 自动播放（readyState=4 数据全到但 paused=true，
   play() 反复被拒）；② 的 hls.js 最终也喂 MSE，故同一呈现层问题。本模块保持 ② 传输层完全
   不变（仍拉 m3u8 + .ts 分片），只把呈现层换成 WebCodecs 解码 + Canvas 绘制（不受自动播放策略管辖）。
   职能边界：只服务 ②；不改 ①③④、不改链、不改服务端、不改后台配置。
   失败语义：canvas 失败绝不跨引擎回退 MSE（微信死路）；WebCodecs 不可用属能力探测 → 选 MSE；
             运行期首帧超时/断流 → 按链走 L.recover。

   呈现时钟 v3（修正「先播晚画面、时间倒退」）：
     v1「收到就画」→ 微信突发快闪；v2 用 PTS 队列修掉快闪，但起播仍倒退，根因三条叠加：
       ① 起播并行下载 2 片（谁先解完谁抢画首帧）；② 队列按到达顺序 push（跨片乱序直接倒放）；
       ③ presentLoop 对 pts < 基准 的旧帧无丢弃保护。
     线上实测服务端跨片 PTS 严格单调（5020.388→5023.305→5025.813s），问题纯在呈现层。
     v3 四点修复（传输层/PTS 解算/服务端全不变）：
       ① START_SEGMENTS=1 + 分片串行下载（一次只拉一片，源头杜绝乱序）；
       ② 首帧也入队，由 presentLoop 按 PTS 统一出队（谁先解码不再抢跑）；
       ③ enqueueFrame 按 PTS 升序插入（非到达顺序）；
       ④ 单调闸门：pts < 已呈现最大 PTS 一律丢弃，画面时间绝不倒退。
     分片失败仍有限重试（单次抖动不判整路失败）。*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var ctl = null;
  var PLAYLIST_POLL_MS = 1000;    /* 服务端 1s 一片，轮询间隔对齐 */
  var FIRST_FRAME_DEADLINE = 12000; /* 首帧上限（比 ① 的 9s 略宽：多一层播放列表轮询） */
  var STALL_LIMIT = 10000;          /* 已出帧后允许的最大断流 */
  var START_SEGMENTS = 1;           /* 起播只抓 1 片：多片并行下载乱序 = 「先播晚画面」根因 */
  /* ---- PTS 呈现调度 ---- */
  /* 服务端实测：源 ≈15fps（PTS 间隔 66.7ms）、gop=30 → 每分片约 30 帧 / 2 秒；
     队列须容纳完整分片，否则「丢最旧」会把每批前 20+ 帧丢掉，退化成「每 2 秒跳一小批」。
     上限 90 帧（≈6s，够 3 片），正常只稳定在 1~2 片；真落后靠 reanchor/stale 追平。 */
  var FRAME_Q_MAX = 90;             /* 待呈现帧队列硬上限（防异常积压，正常远低于此） */
  var PRESENT_TICK_MS = 16;         /* 呈现调度 tick（≈60Hz，足够覆盖 66.7ms 帧间隔） */
  var STALE_MS = 250;               /* 落后超过 250ms 的帧直接丢弃追平（不积压、不快闪） */
  var REANCHOR_MS = 800;            /* 队首 PTS 相对基准跨度过大 = 严重积压，重锚定到队首追帧 */
  var FRAME_PTS_FALLBACK_US = 66000;/* 帧无可靠 PTS 时的虚拟步距（66ms，对齐实测源帧率） */
  var SEG_FAIL_LIMIT = 3;           /* 单个分片连续下载失败上限，超过才判失败 */

  function wcSupported() {
    if (L.flvWebCodecsSupported) return L.flvWebCodecsSupported();
    try {
      return !!(window.VideoDecoder && window.EncodedVideoChunk && window.VideoFrame);
    } catch (e) { return false; }
  }
  L.hlsWebCodecsSupported = wcSupported;

  /* 极简 m3u8 解析：只取 .ts 分片名（本服务端播放列表无EXT-X-MAP/加密/多码率） */
  function parsePlaylist(text) {
    var out = [];
    var lines = String(text || '').split('\n');
    for (var i = 0; i < lines.length; i++) {
      var s = lines[i].replace(/^\s+|\s+$/g, '');
      if (!s || s.charAt(0) === '#') continue;
      if (/\.ts(\?|$)/i.test(s)) out.push(s);
    }
    return out;
  }

  function playlistUrl() {
    try { return new URL(L.cfg.hls_url, location.href).href; }
    catch (e) { return L.cfg.hls_url; }
  }

  L.hlsWcStop = function () {
    if (!ctl) return;
    ctl.stopped = true;
    try { if (ctl.timer) clearInterval(ctl.timer); } catch (e) {}
    try { if (ctl.presentTimer) clearInterval(ctl.presentTimer); } catch (e) {}
    try { if (ctl.poll) clearTimeout(ctl.poll); } catch (e) {}
    try { if (ctl.abort) ctl.abort.abort(); } catch (e) {}
    try {
      if (ctl.frameQ) {
        while (ctl.frameQ.length) { try { ctl.frameQ.shift().close(); } catch (e) {} }
      }
    } catch (e) {}
    try { if (ctl.dec && ctl.dec.state && ctl.dec.state !== 'closed') ctl.dec.close(); } catch (e) {}
    try {
      if (ctl.canvas && ctl.canvas.parentNode) ctl.canvas.parentNode.removeChild(ctl.canvas);
    } catch (e) {}
    ctl = null;
  };

  /* 启动 ② 的 WebCodecs 直解路径（拉流仍是 HLS 的 m3u8 + .ts 分片）。 */
  L.startHlsCanvas = function (videoEl, myGen) {
    L.hlsWcStop();
    /* WebCodecs 不可用 = 能力探测阶段（未真正进 canvas 路径）→ 正常选 MSE，不算回退。 */
    if (!wcSupported()) {
      L.clog('hls canvas unsupported -> startHlsMse');
      L.startHlsMse(videoEl, myGen);
      return;
    }
    var box = L.ensureBox();
    if (!box) {
      L.clog('hls canvas no-box -> chain recover');
      L.recover('hls', 'canvas-no-box');
      return;
    }

    var c = {
      myGen: myGen, stopped: false, base: playlistUrl(),
      canvas: null, ctx: null, dec: null,
      w: 0, h: 0, drawn: 0, lastFrameAt: 0, startedAt: Date.now(),
      firstAnnounced: false, timer: null, poll: null,
      loaded: {},                       /* 已下载分片集合（去重/失败重试用） */
      segFails: {},                     /* 每片连续下载失败次数（有限重试） */
      lastKnown: '',                    /* 已见到的最新分片名；只取它之后的新片 */
      cfgKey: '',                       /* 当前解码器 codec 配置标识 */
      videoRoute: 'unknown', needKey: true,
      /* ---- 串行下载（v3）：一次只拉一片，解完再拉下一片 ---- */
      fetchQueue: [],                   /* 待下载分片名（严格按分片序号排队） */
      fetching: false,                  /* 串行互斥：当前是否有分片在下载 */
      /* ---- PTS 呈现调度状态 ---- */
      frameQ: [],                       /* 待呈现解码帧（按 PTS 升序） */
      presentTimer: null,               /* 呈现调度定时器 */
      basePtsUs: -1,                    /* 呈现基准 PTS（微秒） */
      lastPresentAt: 0,                 /* 上一次出队的墙钟（用于按 PTS 差推进） */
      lastPresentedPts: -1,             /* 已呈现的最大 PTS（微秒）——单调闸门，绝不倒退 */
      virtualPtsUs: 0                    /* 帧无 PTS 时的虚拟时钟累加器 */
    };
    ctl = c;

    function alive() { return !c.stopped && c.myGen === L.gen; }

    /* 运行期失败：按播放链走，绝不跨引擎回退 MSE（那是微信的死路）。 */
    function fail(reason) {
      if (!alive()) return;
      L.clog('hls canvas fail reason=' + reason + ' -> chain recover');
      L.log('② WebCodecs 直解失败（' + reason + '）· 按播放链处理，不回退 MSE', 'fail');
      L.hlsWcStop();
      L.recover('hls', reason);
    }

    /* ---- 画面呈现：canvas 为主；内核对 MediaStream 豁免时改由 <video> 呈现 ---- */
    function ensureCanvas(w, h) {
      if (!c.canvas) {
        var cv = document.createElement('canvas');
        cv.id = 'gluard-hls-canvas';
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

    /* canvas.captureStream() → <video srcObject>：后台性能探针/远程截图仍取视频元素 */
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
          c.canvas.style.opacity = '0';    /* 保留在 DOM 里，captureStream 仍能取帧 */
          L.clog('hls canvas display=video(srcObject)');
        }).catch(function () {
          if (!alive()) return;
          c.videoRoute = 'canvas';
          showCanvasOnly();
          L.clog('hls canvas display=canvas');
        });
      } catch (e) {
        showCanvasOnly();
      }
    }

    function drawFrame(frame) {
      var w = frame.codedWidth || c.w || 640;
      var h = frame.codedHeight || c.h || 480;
      ensureCanvas(w, h);
      c.w = w; c.h = h;
      if (c.ctx) c.ctx.drawImage(frame, 0, 0, w, h);
      c.drawn++;
      c.lastFrameAt = Date.now();
    }

    function announceFirst(frame) {
      c.firstAnnounced = true;
      L.clog('hls canvas first frame ' + (frame.codedWidth || c.w || 640) + 'x' +
        (frame.codedHeight || c.h || 480) + ' via=webcodecs');
      L.log('② WebCodecs 直解已出画面（零点击特例）', 'check');
      tryVideoRoute();
      if (L.onFirstFrame) L.onFirstFrame('hls');
    }

    function framePtsUs(frame) {
      var t = 0;
      try { t = frame.timestamp || 0; } catch (e) {}
      if (t > 0) return t;                       /* 真 PTS（微秒，来自 PES PTS×1000） */
      c.virtualPtsUs += FRAME_PTS_FALLBACK_US;   /* 帧无 PTS：虚拟时钟按源帧率推进 */
      return c.virtualPtsUs;
    }

    /* ---- 呈现时钟：独占所有绘制（首帧也在此出队，杜绝「谁先解码谁抢跑」） ---- */
    function presentLoop() {
      if (!alive()) return;
      var now = Date.now();
      var q = c.frameQ;
      while (q.length) {
        var head = q[0];
        var pts = head.pts;
        /* 单调闸门（v3 ④）：比已呈现最大 PTS 更早 = 倒退帧，直接丢，绝不画回过去 */
        if (c.lastPresentedPts >= 0 && pts < c.lastPresentedPts) {
          L.clog('hls canvas drop old frame pts=' + pts + ' last=' + c.lastPresentedPts);
          q.shift();
          try { head.frame.close(); } catch (e) {}
          continue;
        }
        /* 基准尚未建立 → 以首帧时刻为基准 */
        if (c.basePtsUs < 0) { c.basePtsUs = pts; c.lastPresentAt = now; }
        var spanMs = (pts - c.basePtsUs) / 1000;
        /* 严重积压重锚定：队首 PTS 跨度 >800ms，把队首当新基准从当前墙钟起算 */
        if (spanMs > REANCHOR_MS) {
          c.basePtsUs = pts; c.lastPresentAt = now; spanMs = 0;
          L.clog('hls canvas reanchor q=' + q.length);
        }
        var due = c.lastPresentAt + spanMs;
        if (now < due - 8) break;                /* 还没轮到它（8ms 容差） */
        q.shift();
        c.basePtsUs = pts;
        c.lastPresentAt = now;
        if (now - due > STALE_MS) {              /* 落后太多 → 丢帧追平，不快闪 */
          L.clog('hls canvas drop stale frame lag=' + (now - due) + 'ms q=' + q.length);
          try { head.frame.close(); } catch (e) {}
          continue;
        }
        try {
          drawFrame(head.frame);
          if (!c.firstAnnounced) announceFirst(head.frame);
          if (pts > c.lastPresentedPts) c.lastPresentedPts = pts;   /* 推进单调闸门 */
          try { head.frame.close(); } catch (e) {}
        } catch (e) { try { head.frame.close(); } catch (e2) {} }
      }
      if (!q.length && c.presentTimer) { clearInterval(c.presentTimer); c.presentTimer = null; }
    }

    /* v3 ③：按 PTS 升序插入（不是到达顺序 push），跨片乱序也能正确排序 */
    function enqueueFrame(frame) {
      try {
        var pts = framePtsUs(frame);
        /* 入队即闸门：远晚于已呈现帧的旧片（如失败重试片）直接丢，不占队列 */
        if (c.lastPresentedPts >= 0 && pts < c.lastPresentedPts) {
          L.clog('hls canvas drop old frame (enqueue) pts=' + pts);
          try { frame.close(); } catch (e) {}
          return;
        }
        var q = c.frameQ;
        var item = { frame: frame, pts: pts };
        var pos = q.length;
        while (pos > 0 && q[pos - 1].pts > pts) pos--;
        q.splice(pos, 0, item);
        while (q.length > FRAME_Q_MAX) {
          var old = q.shift();
          try { old.frame.close(); } catch (e) {}
        }
        if (!c.presentTimer) c.presentTimer = setInterval(presentLoop, PRESENT_TICK_MS);
      } catch (e) { try { frame.close(); } catch (e2) {} }
    }

    /* v3 ②：首帧也入队，由 presentLoop 取 PTS 最小者起播，不再「先解出就画」 */
    function onDecoded(frame) {
      if (!alive()) { try { frame.close(); } catch (e) {} return; }
      enqueueFrame(frame);
    }

    function closeDecoder() {
      try { if (c.dec && c.dec.state && c.dec.state !== 'closed') c.dec.close(); } catch (e) {}
      c.dec = null;
    }

    function configure(avcC) {
      var cfg = L.flvParseAvcC(avcC);
      if (!cfg) { fail('bad-avcc'); return; }
      if (!(cfg.width > 0 && cfg.height > 0)) {
        cfg.width = 640; cfg.height = 480;
        L.clog('hls canvas sps-dim-fallback 640x480');
      }
      var key = cfg.codec + '@' + cfg.width + 'x' + cfg.height;
      if (key === c.cfgKey) return;              /* 同配置不重建 */
      closeDecoder();
      var dec = new window.VideoDecoder({
        output: onDecoded,
        error: function (err) { fail('decoder:' + ((err && err.message) || err)); }
      });
      dec.configure({
        codec: cfg.codec,
        description: avcC,
        codedWidth: cfg.width,
        codedHeight: cfg.height,
        optimizeForLatency: true,
        hardwareAcceleration: 'no-preference'
      });
      c.dec = dec;
      c.cfgKey = key;
      L.clog('hls canvas codec=' + cfg.codec + ' ' + cfg.width + 'x' + cfg.height);
    }

    /* ---- 单个 .ts 分片：独立 demux 实例 → 共享解码器 ---- */
    function feedSegment(bytes) {
      var demux = L.hlsTsDemux({
        onSequenceHeader: function (avcC) {
          if (!alive()) return;
          try { configure(avcC); }
          catch (e) { fail('configure:' + ((e && e.message) || e)); }
        },
        onFrame: function (f) {
          if (!alive() || !c.dec) return;
          try {
            if (c.needKey) {
              if (!f.key) return;              /* 解码器必须从关键帧起步 */
              c.needKey = false;
            }
            var chunk = new window.EncodedVideoChunk({
              type: f.key ? 'key' : 'delta',
              timestamp: (f.ts || 0) * 1000,   /* PES PTS 毫秒 → WebCodecs 微秒 */
              data: f.data
            });
            c.dec.decode(chunk);
          } catch (e) {
            fail('decode:' + ((e && e.message) || e));
          }
        },
        onError: function (msg) { fail('demux:' + msg); }
      });
      demux.push(bytes);
      demux.end();
    }

    function segUrl(name) {
      /* 分片名相对 m3u8 所在目录（本服务端同目录，直接拼路径） */
      try { return new URL(name, c.base).href; } catch (e) { return name; }
    }

    /* v3 ①：分片串行下载——一次只拉一片，解完（含 demux + decode 入队）再拉下一片。
       从源头保证送进解码器的分片顺序 = PTS 时间顺序，杜绝「晚分片先到先画」。 */
    function pumpFetch() {
      if (!alive() || c.fetching || !c.fetchQueue.length) return;
      var name = c.fetchQueue.shift();
      c.fetching = true;
      fetch(segUrl(name), { cache: 'no-store' })
        .then(function (res) {
          if (!res.ok) throw new Error('http-' + res.status);
          return res.arrayBuffer();
        })
        .then(function (buf) {
          if (!alive()) return;
          c.segFails[name] = 0;                /* 成功即清零连续失败计数 */
          feedSegment(new Uint8Array(buf));
        })
        .catch(function (e) {
          if (!alive()) return;
          c.loaded[name] = false;              /* 允许下次轮询重试该分片 */
          var n = (c.segFails[name] || 0) + 1;
          c.segFails[name] = n;
          if (n < SEG_FAIL_LIMIT) {            /* 有限重试：单次抖动不判整路失败 */
            L.clog('hls canvas seg retry ' + name + ' ' + n + '/' + SEG_FAIL_LIMIT);
            return;
          }
          fail('seg:' + name + ':' + ((e && e.message) || e));
        })
        .then(function () {
          c.fetching = false;
          if (alive()) pumpFetch();            /* 串行取下片 */
        });
    }

    function queueSegment(name) {
      if (!name || c.loaded[name] || c.fetchQueue.indexOf(name) >= 0) return;
      c.loaded[name] = true;
      c.fetchQueue.push(name);
      pumpFetch();
    }

    /* ---- 播放列表轮询：发现新分片即入串行队列（不再并行 fetch） ---- */
    function pollPlaylist() {
      if (!alive()) return;
      c.poll = null;
      fetch(c.base, { cache: 'no-store' })
        .then(function (res) {
          if (!res.ok) throw new Error('http-' + res.status);
          return res.text();
        })
        .then(function (text) {
          if (!alive()) return;
          var segs = parsePlaylist(text);
          if (!segs.length) throw new Error('empty-playlist');
          /* 只取「已知最新分片」之后的新片：
             · 首次进入（无 lastKnown）→ 只回放最近 START_SEGMENTS(=1) 片；
             · lastKnown 还在列表里 → 从它后面开始（绝不回抓旧片）；
             · lastKnown 已被轮换出列表 → 全部视为新分片（正常追帧）。 */
          var from = 0;
          if (c.lastKnown) {
            var idx = segs.indexOf(c.lastKnown);
            if (idx >= 0) from = idx + 1;
          } else {
            from = Math.max(0, segs.length - START_SEGMENTS);
          }
          /* 先重试「上次下载失败」的旧片（loaded[name]===false）→ 再排新片；
             串行队列按分片顺序执行，失败旧片即使补回来也会被单调闸门按 PTS 丢弃。 */
          for (var j = 0; j < from && j < segs.length; j++) {
            if (c.loaded[segs[j]] === false) queueSegment(segs[j]);
          }
          for (var i = from; i < segs.length; i++) {
            if (!c.loaded[segs[i]]) queueSegment(segs[i]);
          }
          c.lastKnown = segs[segs.length - 1];
        })
        .catch(function (e) {
          if (alive()) fail('playlist:' + ((e && e.message) || e));
        })
        .then(function () {
          /* 无论成败（fail 内部已停表），活着就继续轮询 */
          if (alive() && !c.poll) {
            c.poll = setTimeout(pollPlaylist, PLAYLIST_POLL_MS);
          }
        });
    }

    try {
      c.abort = new AbortController();
      c.videoEl = videoEl;
      showCanvasOnly();
      L.clog('hls canvas start url=' + c.base);
      pollPlaylist();
    } catch (e) {
      fail('start:' + ((e && e.message) || e));
      return;
    }

    /* ---- 看门狗：首帧超时 / 断流 → 按播放链处理（不回退 MSE）；换代自清 ---- */
    c.timer = setInterval(function () {
      if (!alive()) { L.hlsWcStop(); return; }
      var now = Date.now();
      if (!c.firstAnnounced) {
        if (now - c.startedAt > FIRST_FRAME_DEADLINE) fail('no-first-frame');
        return;
      }
      if (now - c.lastFrameAt > STALL_LIMIT) fail('stall');
    }, 500);
  };
})(window.__LIVE__);

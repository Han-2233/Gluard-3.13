/* live-flv.js — ① 主路径：mpegts.js 播放器生命周期（建连 / 事件 / 挂载 / 清理）。
   按职能拆分：本文件只管「播放器」；起播策略见 live-flv-autoplay.js，
   MSE 诊断采样见 live-flv-mse.js；共享的 tryPlay / 手势 / JSBridge 保留在本文件末尾，
   ② 与 L.watch 仍在用，行为一律不变。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  /* ① 的播放引擎：'mse' = mpegts.js + MediaSource + <video>（桌面等允许自动播放的内核）
                  'canvas' = WebCodecs 直解 H.264 + Canvas 绘制（内核禁止自动播放时的零点击路径）
     flvCanvasTried 记录 canvas 路径是否已试过一次，避免 mse↔canvas 无限互切。 */
  L.flvEngine = 'mse';
  L.flvCanvasTried = false;

  function flvAbsUrl() {
    var u = L.cfg.flv_url;
    try { u = new URL(L.cfg.flv_url, location.href).href; } catch (e) {}
    return u;
  }

  L.startFlv = function (videoEl, myGen) {
    // 【2026-11-15 23:40 · 方案①专用】autoplay/muted 必须在 attachMediaElement
    // 给 <video> 赋 src=blob: 之前以 attribute 形式存在：微信 XWEB 认 attribute，
    // 只设 property（live-core.js:147）在部分内核不豁免自动播放策略。
    // 只作用于本次 ① 传入的元素，不改共享 L.createVideoEl，②③④ 原样。
    try {
      videoEl.setAttribute('autoplay', '');
      videoEl.setAttribute('muted', '');
      videoEl.setAttribute('playsinline', '');
      videoEl.autoplay = true; videoEl.muted = true; videoEl.defaultMuted = true;
      videoEl.playsInline = true;
    } catch (e) {}

    // 【2026-11-16】内核明确禁止 <video> 自动播放时（微信 XWEB），
    // 直接走 WebCodecs 直解 + Canvas —— 不依赖 <video> 的 autoplay，天然零点击。
    var pref = (L.flvEnginePref && L.flvEnginePref()) || 'mse';
    if (pref === 'canvas' && !L.flvCanvasTried &&
        L.flvWebCodecsSupported && L.flvWebCodecsSupported()) {
      L.flvCanvasTried = true;
      L.flvEngine = 'canvas';
      L.log('能力探测：内核禁止 <video> 自动播放 → ① 改用 WebCodecs 直解（零点击）', 'stage');
      L.startFlvCanvas(videoEl, myGen, flvAbsUrl());
      return;
    }
    L.flvEngine = 'mse';
    L.log('能力探测：MSE 可用 → 选择 ① HTTP-FLV（主路径）', 'stage');
    L.loadMpegts(function (ok) {
      if (myGen !== L.gen) return;
      if (!ok || !window.mpegts || typeof window.mpegts.isSupported !== 'function' ||
          !window.mpegts.isSupported()) {
        L.log('mpegts.js 不可用 → 按播放链尝试下一条', 'fail');
        // 链模式 → 按后台顺序试下一条 / 链走完停住；非链模式 → 原来的 ①→② 降级。
        // 两条路径都不会启动任何未开启的方案。
        L.recover('flv', 'mpegts-unsupported');
        return;
      }
      // 【2026-11-15 根因修复】mpegts.js 开了 enableWorker 后，fetch 发生在 Web Worker
      // 里，Worker 无法解析相对 URL —— 实测报
      // "WorkerGlobalScope.fetch: /live/flv is not a valid URL."（NetworkError/Exception），
      // 请求根本发不出去。此前被误判为「iPhone/云加速不支持 fetch 流」。
      // 传绝对 URL 即可，Worker 与主线程都能解析。
      var flvUrl = L.cfg.flv_url;
      try { flvUrl = new URL(L.cfg.flv_url, location.href).href; } catch (e) {}
      try {
        var player = window.mpegts.createPlayer({
          type: 'flv', isLive: true, url: flvUrl,
          hasAudio: false, hasVideo: true, cors: false
        }, {
          enableWorker: true,
          enableStashBuffer: false,           // 关掉默认 384KB IO 暂存：来多少播多少
          stashInitialSize: 128,
          liveBufferLatencyChasing: true,      // 播放位置滞后时自动追帧
          liveBufferLatencyMaxLatency: 1.5,
          liveBufferLatencyMinRemain: 0.3,
          lazyLoad: false,                    // 持续拉流，不因缓冲足够而断连
          deferLoadAfterSourceOpen: false,
          autoCleanupSourceBuffer: true,
          fixAudioTimestampGap: false
        });
        L.player = player;
        player.attachMediaElement(videoEl);

        player.on(window.mpegts.Events.ERROR, function (type, detail, info) {
          if (myGen !== L.gen) return;
          // 第三个参数才带真实原因（msg/code）；旧日志只打了前两个，故一直只看到 "Exception"
          var why = '';
          try {
            why = info ? (' info=' + JSON.stringify(info)) : '';
          } catch (e) {}
          L.log('FLV 错误: ' + type + ' / ' + detail + why, 'fail');
          L.clog('FLV error type=' + type + ' detail=' + detail + why);
          if (L.frameTimer) { clearInterval(L.frameTimer); L.frameTimer = null; }
          L.recover('flv', type + ':' + detail);
        });
        player.on(window.mpegts.Events.MEDIA_INFO, function (info) {
          if (myGen !== L.gen) return;
          L.log('FLV 媒体信息 ✓ ' + (info && info.width ? info.width + 'x' + info.height : '') +
            ' · 长连接已建立', 'check');
          // 【2026-11-16】真实 FLV 数据已到达：通知 ① 起播策略发起唯一一次串行 play()。
          // 这次 play() 是启动 MSE 加载/解码管线的必要动作（被拒也有副作用），
          // 但绝不在 player.load() 同步栈里调、绝不并发第二次。
          if (L.flvAutoPlayKick) L.flvAutoPlayKick('media-info');
        });
        player.on(window.mpegts.Events.STATISTICS_INFO, function () {});

        player.load();
        // 只注册状态机，本同步栈内不发起任何 play()；详见 live-flv-autoplay.js。
        L.flvAutoPlay(videoEl, myGen);
        L.watch(videoEl, myGen, 'flv');
        L.clog('FLV player created url=' + L.cfg.flv_url);
      } catch (e) {
        L.log('FLV 初始化异常: ' + (e && e.message ? e.message : e), 'fail');
        L.recover('flv', 'init-exception');
      }
    });
  };

  /* ---- 引擎切换（只在 ① 内部发生；②③④ 与后台配置完全不受影响） ----
     mse → canvas : 内核拒绝 <video> 自动播放时的零点击救援。
     canvas → mse : 不设回退——微信正是因 MSE 被策略拒才走 canvas，回退 MSE = 死路；
                    canvas 运行期失败一律按播放链走 L.recover（与 ② 对齐）。 */
  L.flvSwitchToCanvas = function (videoEl, myGen, reason) {
    if (L.flvEngine === 'canvas') return;
    if (L.flvCanvasTried) { L.clog('flv canvas already tried, skip'); return; }
    if (!L.flvWebCodecsSupported || !L.flvWebCodecsSupported()) {
      L.clog('flv canvas unavailable, keep mse');
      return;
    }
    L.flvCanvasTried = true;
    L.flvEngine = 'canvas';
    L.log('① 改用 WebCodecs 直解（原因：' + reason + '）· 零点击路径', 'stage');
    L.clog('flv engine switch -> canvas reason=' + reason);
    try { if (L.player && L.player.destroy) L.player.destroy(); } catch (e) {}
    L.player = null;
    /* MSE 的帧看门狗/手势提示/手势监听在新引擎下全部失效，必须一并停掉：
       否则它会盯着那个永远 paused 的 <video>，12s 后按「自动播放被拒」降级到链的下一项。 */
    try { if (L.frameTimer) { clearInterval(L.frameTimer); L.frameTimer = null; } } catch (e) {}
    if (L.clearGestureHint) { try { L.clearGestureHint(); } catch (e) {} }
    if (L.disarmGesturePlay) { try { L.disarmGesturePlay(); } catch (e) {} }
    if (L.flvAutoPlayDisarm) L.flvAutoPlayDisarm();
    if (L.flvCanvasStop) L.flvCanvasStop();
    var el = videoEl || L.videoEl;
    if (!el) { L.recover('flv', 'canvas-switch-no-el'); return; }
    L.startFlvCanvas(el, (myGen === undefined || myGen === null) ? L.gen : myGen, flvAbsUrl());
  };

  /* ① 的起播策略与 MSE 诊断已按职能外置，本文件不再堆放状态机代码：
       · live-flv-autoplay.js  L.flvAutoPlay / L.flvAutoPlayKick / L.flvAutoPlayDisarm
       · live-flv-mse.js       L.flvMseProbe（只观测，不参与判活）
     加载顺序见 index.html：live-core → live-chain → flv-mse → flv-autoplay → flv。
     以下共享函数保持原样：② 的 startHls 与 L.watch 仍在调用，属于链内既有行为。 */

  L.tryPlay = function (el, myGen, attempt) {
    attempt = attempt || 0;
    try {
      var pr = el.play();
      if (pr && typeof pr.then === 'function') {
        pr.then(function () {
          if (myGen === L.gen) L.log('video.play() ✓', 'dim');
        }).catch(function (e) {
          if (myGen !== L.gen) return;
          var name = (e && e.name) || '';
          // Android WebView / 小米浏览器常在无用户手势时直接拒绝自动播放，
          // 单纯重试 2 次必失败。改为挂一次性手势监听，用户一碰屏幕就地恢复。
          if (name === 'NotAllowedError' || name === 'NotSupportedError') {
            L.log('video.play() 被自动播放策略拒绝，等待首次用户手势后重试', 'dim');
            L.armGesturePlay(el, myGen);
            return;
          }
          if (attempt < 2) {
            L.log('video.play() 被拒绝（' + (name || e) + '），0.8s 后重试', 'dim');
            setTimeout(function () { if (myGen === L.gen) L.tryPlay(el, myGen, attempt + 1); }, 800);
          } else {
            L.log('video.play() 仍被拒绝', 'fail');
          }
        });
      }
    } catch (e) {
      L.log('video.play() 异常: ' + e, 'fail');
    }
  };
  // 【2026-11-15 修复】旧实现有三处硬伤：
  //   · L.gestureArmed 一旦 true 就永不重挂，L.clear() 又不重置它；
  //   · go() 绑死旧 myGen，①→② 切换后点击会被 `myGen !== L.gen` 直接吞掉；
  //   · 监听是「一次性消费」，play() 失败后用户再点也没用。
  // 现在：监听可跨代重建、成功后才移除、失败保留供再点，且由 L.clear() 精确清理。
  var GESTURE_EVENTS = ['touchstart', 'touchend', 'click', 'pointerdown'];
  L.disarmGesturePlay = function () {
    if (L.gestureHandler) {
      for (var i = 0; i < GESTURE_EVENTS.length; i++) {
        try { document.removeEventListener(GESTURE_EVENTS[i], L.gestureHandler, true); } catch (e) {}
      }
    }
    if (L.wxBridgeHandler) {
      try { document.removeEventListener('WeixinJSBridgeReady', L.wxBridgeHandler, false); } catch (e) {}
      L.wxBridgeHandler = null;
    }
    L.disarmWxRetry();
    L.gestureHandler = null;
    L.gestureArmed = false;
    L.gestureGen = -1;
  };

  // 微信有限次自动重试的定时器：跨代/链切换时必须全部清掉，不能留下旧代回调。
  L.disarmWxRetry = function () {
    if (L.wxRetryTimers && L.wxRetryTimers.length) {
      for (var k = 0; k < L.wxRetryTimers.length; k++) {
        try { clearTimeout(L.wxRetryTimers[k]); } catch (e) {}
      }
    }
    L.wxRetryTimers = [];
  };

  // 微信内置浏览器自动播放兜底（2026-11-15 加强）。
  // 实测 XWEB 里只在 WeixinJSBridgeReady 事件里 play() 仍会返回 NotAllowedError，
  // 常见可行做法是在 WeixinJSBridge.invoke 的回调上下文里再次 play()。
  // 另加 12s 手势宽限期内的有限次重试：首帧解码完成后策略可能放宽。
  // 全程不引入微信 JS-SDK、不需要签名、不新建连接、不改链配置；普通浏览器无副作用。
  L.armWeixinBridgePlay = function (el, myGen) {
    if (L.wxBridgeHandler) {
      try { document.removeEventListener('WeixinJSBridgeReady', L.wxBridgeHandler, false); } catch (e) {}
      L.wxBridgeHandler = null;
    }
    L.disarmWxRetry();

    function alive() {
      return myGen === L.gen && !!el && el.paused === true;
    }
    function attempt(tag) {
      if (!alive()) return;
      L.log('微信 JSBridge ' + tag + ' → 重试 video.play()', 'dim');
      L.clog('weixin jsbridge retry play ' + tag);
      L.tryPlay(el, myGen, 0);
    }
    function viaInvoke() {
      if (!alive()) return;
      try {
        if (window.WeixinJSBridge && typeof window.WeixinJSBridge.invoke === 'function') {
          window.WeixinJSBridge.invoke('getNetworkType', {}, function () {
            attempt('invoke-cb');
          });
        }
      } catch (e) {}
      attempt('direct');   // invoke 不回调 / 不可用时仍有直接重试机会
    }
    function go() { viaInvoke(); }
    L.wxBridgeHandler = go;
    if (window.WeixinJSBridge) go();
    else document.addEventListener('WeixinJSBridgeReady', go, false);

    // 有限 4 次，全部落在 12s 宽限内；起播成功后 alive() 自动短路
    var delays = [1800, 4000, 7000, 10000];
    for (var i = 0; i < delays.length; i++) {
      (function (ms) {
        L.wxRetryTimers.push(setTimeout(function () {
          if (alive()) viaInvoke();
        }, ms));
      })(delays[i]);
    }
  };
  L.armGesturePlay = function (el, myGen) {
    if (L.gestureArmed && L.gestureGen === myGen && L.gestureHandler) return;
    if (L.gestureHandler) L.disarmGesturePlay();
    L.gestureArmed = true;
    L.gestureGen = myGen;
    function go() {
      if (myGen !== L.gen) return;      // 旧代监听：不消费，等 L.clear() 统一移除
      try {
        var p = el.play();
        if (p && typeof p.then === 'function') {
          p.then(function () {
            if (myGen !== L.gen) return;
            L.disarmGesturePlay();
            L.log('用户手势后 video.play() ✓ 自动播放已恢复', 'check');
            L.clog('gesture play ok method=' + (L.method || '?'));
          }).catch(function (e) {
            if (myGen !== L.gen) return;
            L.log('用户手势后 play() 仍被拒绝：' + ((e && e.name) || e), 'fail');
            L.clog('gesture play rejected ' + ((e && e.name) || e));
            // 故意不移除监听：用户可再次点击，避免「点一次就永久失效」
          });
        } else {
          L.disarmGesturePlay();
          L.log('用户手势后 video.play() ✓（无 Promise）', 'check');
        }
      } catch (e) {
        L.log('用户手势 play() 异常: ' + e, 'fail');
      }
    }
    L.gestureHandler = go;
    for (var j = 0; j < GESTURE_EVENTS.length; j++) {
      document.addEventListener(GESTURE_EVENTS[j], go, true);
    }
  };
})(window.__LIVE__);

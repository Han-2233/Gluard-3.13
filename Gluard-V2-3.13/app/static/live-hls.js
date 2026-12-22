/* live-hls.js — ② 兜底：iOS 原生 <video src=m3u8>（零 JS）/ 其余 hls.js + MSE。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  // ② 自身失败：一律交给 L.recover。
  // 链模式 → 按后台顺序试下一条（可能是 ③ / ④，也可能链走完停住）；
  // 非链模式 → 原样重试 ②。两条路径都不会再「偷偷」启动未开启的 MJPEG。
  function fail(reason) { L.recover('hls', reason); }

  // 原生 <video src=m3u8> 只在「没有 MSE」时才用。
  // Chromium 系（小米浏览器 / Android WebView）的 canPlayType('application/vnd.apple.mpegurl')
  // 常返回 "maybe"（truthy）但实际支持不完整，且这条路径没有 ERROR 事件、
  // 没有 totalVideoFrames，出问题既不可观测也不可恢复。有 MSE 一律优先 hls.js。
  L.startNativeHls = function (videoEl, myGen) {
    videoEl.addEventListener('error', function () {
      if (myGen !== L.gen) return;
      var code = videoEl.error ? videoEl.error.code : '?';
      L.log('原生 HLS <video> error code=' + code, 'fail');
      L.clog('native HLS error code=' + code);
    });
    videoEl.src = L.cfg.hls_url;
    L.tryPlay(videoEl, myGen, 0);
    L.watch(videoEl, myGen, 'hls');
    L.clog('HLS native url=' + L.cfg.hls_url);
  };

  /* ---- 引擎分流（2026-11-17）：② 的传输层永远是 m3u8 + .ts 分片；呈现层按设备选。----
     默认   → startHlsMse（hls.js + <video>+MSE，兼容面最广、可观测可恢复）；
     特例   → startHlsCanvas（WebCodecs 直解 + Canvas，微信零点击特例，见 live-hls-policy.js）。
     特例命中即直走，不再先试 MSE 被拒后再切（省掉整段被拒流程）。
     【2026-11-17 v2】删除 canvas → MSE 的跨引擎回退：微信正是因 MSE 被策略拒才走 canvas，
     回退 MSE = 回到死路；canvas 运行期失败只在本引擎内恢复，看门狗超时按链走 L.recover。 */
  L.startHls = function (videoEl, myGen) {
    var pref = (L.hlsEnginePref && L.hlsEnginePref()) || 'mse';
    if (pref === 'canvas') {
      L.log('② 命中设备特例 → WebCodecs 直解 + Canvas（零点击，仍拉 HLS 分片）', 'stage');
      L.startHlsCanvas(videoEl, myGen);
      return;
    }
    L.startHlsMse(videoEl, myGen);
  };

  L.startHlsMse = function (videoEl, myGen) {
    if (L.canNativeHls() && !L.canMSE()) {
      L.log('能力探测：无 MSE 且原生 HLS 可用 → 零 JS 原生 HLS', 'stage');
      L.startNativeHls(videoEl, myGen);
      return;
    }
    L.log('能力探测：可用 MSE → 选择 hls.js + MSE（② 兜底，可观测可恢复）', 'stage');
    L.loadHls(function (ok) {
      if (myGen !== L.gen) return;
      if (!ok || !window.Hls || !window.Hls.isSupported()) {
        if (L.canNativeHls()) {
          L.log('hls.js 不可用 → 回退原生 HLS', 'fail');
          L.startNativeHls(videoEl, myGen);
          return;
        }
        L.log('hls.js 不可用 → 按播放链尝试下一条', 'fail');
        fail('hlsjs-unavailable');
        return;
      }
      try {
        var hls = new window.Hls({
          lowLatencyMode: true,
          liveSyncDurationCount: 2,
          /* 【2026-11-17 v2】内置追帧：低延迟模式默认把 maxLiveSyncPlaybackRate=1
             （禁止加速）/ liveMaxLatencyDurationCount=null（从不 seek）→ 客户端一旦落后
             （弱机解码慢/网络抖动）既不能加速也不 seek，会永久停在旧时间点。这里放开
             hls.js 自带的 latency controller：落后 1~3s 内最多 2× 平滑追平，落后 >4 片
             才内置 seek 到 live edge。纯配置、不新增定时器、不手动碰 currentTime。 */
          maxLiveSyncPlaybackRate: 2,
          liveMaxLatencyDurationCount: 4,
          maxBufferLength: 6,
          backBufferLength: 10,
          enableWorker: true,
          fragLoadingMaxRetry: 4,
          manifestLoadingMaxRetry: 4
        });
        L.player = hls;
        hls.loadSource(L.cfg.hls_url);
        hls.attachMedia(videoEl);
        hls.on(window.Hls.Events.MANIFEST_PARSED, function () {
          if (myGen !== L.gen) return;
          L.log('HLS 播放列表解析 ✓', 'check');
          L.tryPlay(videoEl, myGen, 0);
        });
        hls.on(window.Hls.Events.ERROR, function (evt, data) {
          if (myGen !== L.gen) return;
          if (!data || !data.fatal) return;
          L.log('HLS 致命错误: ' + (data.type || '') + '/' + (data.details || ''), 'fail');
          if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
            try { hls.recoverMediaError(); return; } catch (e) {}
          }
          fail('fatal:' + (data.details || ''));
        });
        L.watch(videoEl, myGen, 'hls');
        L.clog('HLS hls.js created url=' + L.cfg.hls_url);
      } catch (e) {
        L.log('HLS 初始化异常: ' + (e && e.message ? e.message : e), 'fail');
        fail('init-exception');
      }
    });
  };

  // ④ MJPEG：链中的一个普通开关项（默认关闭），只由 L.setup('mjpeg') 调用。
  // 不再是「链走完自动兜底」——没开这个开关就绝不会执行到这里。
  // 【2026-11-15 修正】旧实现创建 <img> 后立刻点亮阶段 4/4（实测 +3ms），
  // 属于「假成功」：图片还没解出任何一帧就宣告视频就绪。现改为等 onload 且
  // naturalWidth>0 才报首帧；8s 无首帧 / 图片报错才按链交回调度（链走完停住）。
  L.startMjpeg = function (myGen) {
    if (myGen !== L.gen) return;
    if (L.frameTimer) { clearInterval(L.frameTimer); L.frameTimer = null; }
    L.destroyPlayer();
    var box = L.ensureBox();
    var img = document.createElement('img');
    img.alt = '实时视频流';
    img.style.width = '100%'; img.style.height = '100%'; img.style.objectFit = 'contain';
    var started = false, poll = null, deadline = Date.now() + 8000;

    function hasFrame() {
      // 以「图片确实解出了尺寸」为准，不依赖 onload 事件：部分内核对
      // multipart/x-mixed-replace 不触发 load，只靠事件会把活的流误判成失败。
      try { return !!(img.complete && img.naturalWidth > 0); } catch (e) { return false; }
    }
    function firstFrame() {
      if (started || myGen !== L.gen || L.method !== 'mjpeg') return;
      if (!hasFrame()) return;
      started = true;
      if (poll) { clearInterval(poll); poll = null; }
      L.clog('mjpeg first frame ' + img.naturalWidth + 'x' + img.naturalHeight);
      L.onFirstFrame('mjpeg');                // 真正点亮阶段 4/4 + 隐藏遮罩
    }
    function giveUp(reason) {
      if (started || myGen !== L.gen || L.method !== 'mjpeg') return;
      if (hasFrame()) { firstFrame(); return; }   // 超时但实际已有画面 → 认成功，不误杀
      started = true;
      if (poll) { clearInterval(poll); poll = null; }
      L.log('④ MJPEG 不可用（' + reason + '）→ 按链尝试下一条', 'fail');
      if (L.chainMode && L.advance) L.advance('mjpeg', reason);
      else L.onFail('④ MJPEG 不可用（' + reason + '）', 'mjpeg');
    }
    img.onload = firstFrame;
    img.onerror = function () { giveUp('img-error'); };
    box.appendChild(img);
    img.src = '/video/stream';
    try { window.__VIDEO_METHOD__ = 'mjpeg'; } catch (e) {}
    L.method = 'mjpeg';
    L.log('④ MJPEG 已启动（零 JS · img 长响应）· 等待首帧', 'stage');
    L.clog('method=mjpeg started');
    // 与 ①② 的 8s 首帧看门狗同一口径：只判「有没有出过首帧」，不数帧、不掐连接
    poll = setInterval(function () {
      if (started || myGen !== L.gen || L.method !== 'mjpeg') {
        if (poll) { clearInterval(poll); poll = null; }
        return;
      }
      if (hasFrame()) firstFrame();
      else if (Date.now() > deadline) giveUp('no-first-frame-8s');
    }, 250);
  };
})(window.__LIVE__);

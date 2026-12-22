/* live-core.js — ①② 直播方案：共享状态 / 能力探测 / 视频元素 / 帧看门狗 / 日志复用。
   复用 window.__VS__ 已有的四阶段连接遮罩、connLogLine 与 __CLOG__ 上报，不改动 WebRTC(③) 逻辑。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  L.cfg = { backend: 'flv', flv_url: '/live/flv', hls_url: '/live/hls/live.m3u8' };
  L.method = null;          // flv | hls | webrtc | mjpeg
  L.videoEl = null;
  L.player = null;          // mpegts / hls.js 实例
  L.gen = 0;
  L.pollTimer = null;
  L.frameTimer = null;
  L.retryTimer = null;
  L.retryCount = 0;
  L.fallbackDone = false;
  L.gestureArmed = false;
  L.gestureGen = -1;        // 手势监听绑定的代次，切方案后必须能重新挂
  L.gestureHandler = null;  // 当前挂着的 DOM 监听，供 L.clear() 精确移除
  L.gestureHintEl = null;   // 「请点击屏幕开始播放」提示层
  L.box = null;

  // ---- 播放方案链（后台「视频设置」下发：四个方案各自开关 + 顺序）----
  L.chain = null;            // [{id,on}] 有序 4 项，前面的不行自动试下一个；链之外无隐式兜底
  L.chainMode = false;       // 服务端下发了链 → 由 live-chain.js 统一调度
  L.chainSig = '';           // 已启动链的签名，用于检测后台配置变化
  L.chainIdx = -1;           // 当前方案在「启用链」中的位置
  L.chainDone = false;       // 链已走完（全失败 / 全关），10s poll 不应擅自重启
  L.chainRetrying = false;   // 定时重试已排期，10s poll 不应打断
  L.retryOn = false;         // 后台「定时从链首重试」开关，默认关闭
  L.retrySec = 60;           // 后台重试间隔（秒），默认 60
  L.chainWebrtcTimer = null; // ③ 的链级超时看门狗
  L.advanceAt = 0;           // 降级防抖：同一轮多次失败只处理一次
  // 【2026-11-26 单链就地容错】曾成功连上过的方案再次中断，多为网络抖动而非方案不可用：
  // 不拆播放器（保留 MSE 长连接），按间隔就地 play 恢复；连续失败到上限才重走链路。
  // 只对"曾点亮过首帧"的方案生效；首次起播失败仍走原来的快速降级路径。
  L.localRecoverMax = 3;     // 连续就地恢复失败上限（可用后台/测试覆盖）
  L.localRecoverGap = 2000;  // 就地恢复间隔 ms（可用后台/测试覆盖）

  function V() { return window.__VS__ || {}; }

  L.log = function (msg, kind) {
    var v = V();
    if (v.connLogLine) v.connLogLine(msg, kind || 'info');
    else console.log('[live] ' + msg);
  };
  L.clog = function (msg) {
    try { if (window.__CLOG__) window.__CLOG__.push('video', 'info', msg); } catch (e) {}
  };
  L.stage = function (s, title, sub, idx) {
    var v = V();
    if (v.setConnStage) v.setConnStage(s, title, sub, idx);
  };

  // ---- 能力探测：iPhone 无标准 MSE，必须走 HLS；其余优先 FLV ----
  L.isIOS = function () {
    var u = navigator.userAgent || '';
    if (/iPad|iPhone|iPod/.test(u)) return true;
    // iPadOS 13+ 默认伪装成 Mac，需靠触控点数识别
    return /Macintosh/.test(u) && navigator.maxTouchPoints > 1;
  };
  // 「真 iOS WebKit」= UA 声称 iOS 且确实没有标准 MediaSource。
  // 只看 UA 会误伤：服务器常连客户端把 UA 改成 iPhone，但 mse=true / nativeHls=false /
  // 有 RTCPeerConnection，实际是桌面 Chromium，完全能跑 ① HTTP-FLV。旧判定把它当 iPhone，
  // 于是后台「只开 ①」时能力探测直接跳过，开关形同虚设。以实际能力为准可同时保住
  // 「真 iPhone 一律走 ②」这条既有决策（真 iOS Safari 无标准 MSE）。
  L.isIOSWebkit = function () {
    return L.isIOS() && !L.canMSE();
  };
  L.canNativeHls = function () {
    try {
      var v = document.createElement('video');
      return !!(v.canPlayType && v.canPlayType('application/vnd.apple.mpegurl'));
    } catch (e) { return false; }
  };
  L.canMSE = function () {
    try {
      return !!(window.MediaSource && window.MediaSource.isTypeSupported &&
        window.MediaSource.isTypeSupported('video/mp4; codecs="avc1.42E01F"'));
    } catch (e) { return false; }
  };
  L.pick = function (forced) {
    if (forced === 'hls') return 'hls';
    if (forced === 'webrtc' || forced === 'mjpeg') return forced;
    // iOS/WebKit 一律走 ②：fetch 流式响应（HTTP-FLV 的前提）在真 iPhone 上
    // 并不可靠，实测会直接抛 NetworkError:Exception。用实际能力判定，避免误伤伪装 UA。
    if (L.isIOSWebkit()) return 'hls';
    if (!L.canMSE()) return 'hls';
    return 'flv';
  };

  // ---- 播放方案链工具（链模式由 live-chain.js 调度，此处只提供数据与能力判定）----
  L.enabledChain = function () {
    var out = [], c = L.chain || [];
    for (var i = 0; i < c.length; i++) if (c[i] && c[i].on) out.push(c[i].id);
    return out;
  };
  L.nameOf = function (id) {
    return ({ flv: '① HTTP-FLV', hls: '② HLS', webrtc: '③ WebRTC', mjpeg: '④ MJPEG' })[id] || String(id);
  };
  // 本设备「根本不可能用」的方案直接跳过，不必白跑一次起播；
  // 运行时失败（如小米云加速不支持 fetch 流）仍由链在失败后自动尝试下一个。
  // ④ MJPEG 用 <img> 长响应，所有浏览器都可用；但它默认关闭，只有开关打开才会进链。
  L.usable = function (id) {
    if (id === 'flv') return !L.isIOSWebkit() && L.canMSE();
    if (id === 'hls') return L.canMSE() || L.canNativeHls();
    if (id === 'webrtc') return !!(window.__VS__ && window.__VS__.WEBRTC_OK);
    if (id === 'mjpeg') return true;
    return false;
  };

  // ---- 第三方库懒加载：本地优先（no-transform 保护），失败回退 CDN ----
  L.build = function () { return window.__BUILD__ || 'dev'; };
  L.loadScript = function (localUrl, cdnUrl, cb) {
    var s = document.createElement('script');
    var done = false;
    function finish(ok) {
      if (done) return;
      done = true;
      cb(ok);
    }
    s.src = localUrl + '?v=' + encodeURIComponent(L.build());
    s.onload = function () { finish(true); };
    s.onerror = function () {
      if (cdnUrl && !s.dataset.cdnTried) {
        s.dataset.cdnTried = '1';
        s.src = cdnUrl;
        L.log('本地播放器库加载失败，回退 CDN', 'dim');
      } else finish(false);
    };
    document.head.appendChild(s);
  };
  L.loadMpegts = function (cb) {
    if (window.mpegts) { cb(true); return; }
    L.loadScript('/static/vendor/mpegts.min.js',
      'https://cdn.jsdelivr.net/npm/mpegts.js@1.7.3/dist/mpegts.min.js',
      function (ok) { cb(ok && !!window.mpegts); });
  };
  L.loadHls = function (cb) {
    if (window.Hls) { cb(true); return; }
    L.loadScript('/static/vendor/hls.min.js',
      'https://cdn.jsdelivr.net/npm/hls.js@1.5.17/dist/hls.min.js',
      function (ok) { cb(ok && !!window.Hls); });
  };

  // ---- 视频元素与清理 ----
  L.ensureBox = function () {
    if (!L.box) L.box = document.getElementById('videoBox');
    return L.box;
  };
  L.createVideoEl = function () {
    var box = L.ensureBox();
    var v = document.createElement('video');
    v.autoplay = true; v.muted = true; v.playsInline = true;
    v.setAttribute('playsinline', ''); v.setAttribute('webkit-playsinline', '');
    v.style.width = '100%'; v.style.height = '100%'; v.style.objectFit = 'contain';
    box.appendChild(v);
    L.videoEl = v;
    return v;
  };
  L.destroyPlayer = function () {
    if (L.player) {
      try { if (L.player.destroy) L.player.destroy(); }
      catch (e) { L.log('播放器销毁异常: ' + e, 'dim'); }
      L.player = null;
    }
    if (L.videoEl) {
      try { L.videoEl.pause(); } catch (e) {}
      try { L.videoEl.removeAttribute('src'); L.videoEl.load(); } catch (e) {}
      try { if (L.videoEl.parentNode) L.videoEl.parentNode.removeChild(L.videoEl); } catch (e) {}
      L.videoEl = null;
    }
  };
  L.clear = function () {
    L.gen++;
    if (L.frameTimer) { clearInterval(L.frameTimer); L.frameTimer = null; }
    if (L.retryTimer) { clearTimeout(L.retryTimer); L.retryTimer = null; }
    if (L.chainWebrtcTimer) { clearTimeout(L.chainWebrtcTimer); L.chainWebrtcTimer = null; }
    // 旧代的手势监听绑的是即将被销毁的 <video>，必须一并移除并允许新一代重新挂。
    // 2026-11-15 微信端 bug：L.clear() 不重置 gestureArmed，回调又绑旧 gen，
    // ①→② 切换后用户点屏幕会直接被 `if (myGen !== L.gen) return` 吞掉。
    if (L.disarmGesturePlay) { try { L.disarmGesturePlay(); } catch (e) {} }
    L.clearGestureHint();
    L.destroyPlayer();
    var v = V();
    if (v.clearVideo) v.clearVideo();
  };

  // 真实解码帧数。注意：部分浏览器（小米浏览器 / 部分 Android WebView 的原生 HLS）
  // 不提供 totalVideoFrames 或恒为 0 —— 它只能作为「辅助进度信号」，绝不能当判活依据。
  L.frames = function (el) {
    if (!el) return 0;
    try {
      var q = el.getVideoPlaybackQuality && el.getVideoPlaybackQuality();
      if (q && q.totalVideoFrames) return q.totalVideoFrames;
    } catch (e) {}
    try { if (el.webkitDecodedFrameCount) return el.webkitDecodedFrameCount; } catch (e) {}
    try { if (el.mozDecodedFrames) return el.mozDecodedFrames; } catch (e) {}
    return 0;
  };
  L.timeMs = function (el) {
    try { return Math.floor(((el && el.currentTime) || 0) * 1000); } catch (e) { return 0; }
  };
  // 「当前有可显示的画面」——不依赖任何帧计数 API：
  // readyState>=2 = HAVE_CURRENT_DATA（当前帧已解码可用），videoWidth>0 = 视频轨已解出尺寸。
  // 2026-11-14 小米机故障根因：旧版只靠 totalVideoFrames 判活，而原生 HLS 路径该值恒 0，
  // 于是明明 readyState=4 / 640x480 / 分片持续 200，仍被判「8s 无首帧」并无限重建播放器。
  L.hasPicture = function (el) {
    try {
      return !!(el && el.readyState >= 2 && el.videoWidth > 0 && !el.ended);
    } catch (e) { return false; }
  };
  // 「确实在播且有画面」= hasPicture + 未暂停。
  // 2026-11-15 微信 XWEB 黑屏根因：自动播放被拒后 readyState=4 / 640x480 /
  // 已解出 4 帧，hasPicture() 恒真，但 video.paused=true 且帧数不再增长 —— 画面是静止黑屏。
  // 后续所有「首帧 / 阶段 4/4 / 判活」都必须用这个口径，不能再用裸 hasPicture()。
  L.hasLivePicture = function (el) {
    if (!L.hasPicture(el)) return false;
    try { return !el.paused; } catch (e) { return false; }
  };

  // 自动播放被浏览器阻止时的功能性兜底。
  // 【2026-11-16 用户要求删除「请点击屏幕开始播放」提示窗】不再弹任何 UI：
  //   · ① 在微信走 WebCodecs 直解零点击路径，根本到不了这里；
  //   · ② 被拒时靠下面的手势监听 + 微信 JSBridge 静默恢复（用户点一下屏幕仍能恢复，只是无提示）；
  //   · 视觉信息只保留在诊断日志（clog），连接遮罩上不再出现提示。
  L.needGesture = function (el, myGen) {
    L.clog('autoplay blocked paused=true method=' + (L.method || '?'));
    // tryPlay 被拒时已挂过；这里再兜一次，保证跨方案/跨 gen 后监听仍在。
    if (L.armGesturePlay) { try { L.armGesturePlay(el, myGen); } catch (e) {} }
    // 微信内置浏览器在 WeixinJSBridge 就绪后常允许静音播放，此时无需用户手势。
    if (L.armWeixinBridgePlay) { try { L.armWeixinBridgePlay(el, myGen); } catch (e) {} }
  };
  L.clearGestureHint = function () {
    if (L.gestureHintEl && L.gestureHintEl.parentNode) {
      try { L.gestureHintEl.parentNode.removeChild(L.gestureHintEl); } catch (e) {}
    }
    L.gestureHintEl = null;
  };
  L.onFirstFrame = function (method) {
    L.clearGestureHint();
    L.retryCount = 0;
    try { window.__VIDEO_METHOD__ = method; } catch (e) {}
    L.clog('视频首帧到达 method=' + method);
    L.log('✓ 视频首帧已到达（' + method.toUpperCase() + '）', 'check');
    L.stage('connected', '连接成功', '视频已就绪', 3);
    setTimeout(function () { var v = V(); if (v.hideConnOverlay) v.hideConnOverlay(); }, 700);
  };
  L.onFail = function (reason, method) {
    L.log('✗ ' + reason, 'fail');
    var v = V();
    if (v.setConnError) v.setConnError(reason);
  };

  // ---- 帧看门狗 ----
  // 判活原则（沿用 WebRTC consent 误杀的教训）：有可靠信号才判死，没有就不主动拆连接。
  //  · 首帧：以 hasPicture（readyState/videoWidth）为准，帧计数只作辅助；
  //  · 停滞：仅用来判断是否「就地恢复」，画面还在时绝不重建播放器；
  //  · 只有真的没画面了才走 recover（①→② 或重试）。
  L.watch = function (el, myGen, method) {
    if (L.frameTimer) clearInterval(L.frameTimer);
    var started = false, lastProg = -1, lastGrow = Date.now(), src = null, soft = 0;
    var pauseAt = 0, hinted = false;
    var lastFrames = 0;   // 帧增长旁路专用：独立于 lastProg，避免量纲混用
    // 【2026-11-26 单链就地容错】只对「曾点亮过首帧」的方案生效的状态：
    //   localFails  = 连续就地恢复失败次数，成功一次即清零；
    //   localNextAt = 下一次就地 play 的最早时间（节流间隔）。
    // 换代（L.clear/setup）时本闭包销毁，计数自然归零。
    var localFails = 0, localNextAt = 0;
    var LOCAL_MAX = Math.max(1, Number(L.localRecoverMax) || 3);
    var LOCAL_GAP = Math.max(200, Number(L.localRecoverGap) || 2000);
    var PAUSE_GRACE = 12000;   // 留出「点击屏幕」的时间；超时按链判定该方案起播失败

    // 曾成功连上 → 短时中断判为网络抖动：不拆播放器，按间隔就地 play。
    // 连续 LOCAL_MAX 次仍未恢复才走 recover（链模式 → advance 下一条）。
    function localRecover(now, why) {
      if (now < localNextAt) return;    // 间隔未到，继续观察（不重复 play）
      localNextAt = now + LOCAL_GAP;
      localFails++;
      L.log(L.nameOf(method) + ' 曾成功连上 · 短时中断（' + why + '）→ 就地恢复 ' +
        localFails + '/' + LOCAL_MAX + '（不拆播放器）', 'stage');
      L.clog('local-recover try=' + localFails + '/' + LOCAL_MAX + ' method=' + method +
        ' why=' + why + ' ready=' + (el.readyState || 0) + ' paused=' + el.paused +
        ' vw=' + (el.videoWidth || 0) + ' ended=' + !!el.ended + ' frames=' + L.frames(el) +
        ' vis=' + (document.visibilityState || '?'));
      try { L.tryPlay(el, myGen, 0); } catch (e) {}
      if (localFails >= LOCAL_MAX) {
        clearInterval(L.frameTimer); L.frameTimer = null;
        L.log('就地恢复连续 ' + LOCAL_MAX + ' 次未成功 → 重走播放链', 'fail');
        L.recover(method, 'local-recover-exhausted:' + why);
      }
    }

    L.frameTimer = setInterval(function () {
      if (myGen !== L.gen) { clearInterval(L.frameTimer); L.frameTimer = null; return; }
      var now = Date.now();
      var pic = L.hasPicture(el);        // 有可显示的帧（元数据层）
      var live = L.hasLivePicture(el);  // 且确实在播（未暂停）
      var f = L.frames(el);
      if (f > 0) src = 'frames';
      else if (src === null) src = 'time';
      var prog = (src === 'frames') ? f : L.timeMs(el);

      // 【2026-11-26 帧增长旁路】Firefox 在 hidden 时会把 videoWidth 报成 0，
      // 使 hasPicture/hasLivePicture 误判为无画面（readyState 仍 >=2、未暂停、
      // 且 totalVideoFrames 持续增长，实测 401→408→415）。此时画面在正常解码，
      // 绝不能按 stall 触发就地恢复/走链。帧计数只用作「证明没死」的旁路信号：
      //  · 真黑屏（paused=true）→ 被 !el.paused 挡住，不误放行；
      //  · 真断流（帧不增长）→ 不刷新 lastGrow，仍照常走 stall 判定。
      if (started && !live && !el.paused && !el.ended && f > 0 && f > lastFrames) {
        lastFrames = f; lastGrow = now; soft = 0;
      }

      // ---- 自动播放被拒：绝不点亮首帧、绝不宣布「连接成功」 ----
      // 旧实现在这里用 pic 判活，于是微信 XWEB 解出 4 帧后永远走
      // 「进度计数未增长但画面仍在 · 保持连接」，不降级、不重试、永久黑屏。
      // 【2026-11-26】曾成功连上过 → 网络抖动，交给就地恢复；不走 12s 手势宽限，
      // 也不拆播放器。从未成功过的首次起播仍按原逻辑判失败。
      if (pic && !live) {
        if (started) { localRecover(now, 'paused'); return; }
        if (!hinted) { hinted = true; L.needGesture(el, myGen); }
        if (!pauseAt) pauseAt = now;
        if (now - pauseAt > PAUSE_GRACE) {
          clearInterval(L.frameTimer); L.frameTimer = null;
          L.log('video.paused 持续 ' + Math.round(PAUSE_GRACE / 1000) +
            's 且无用户手势 → 按链判定起播失败', 'fail');
          L.recover(method, 'autoplay-paused');
          return;
        }
        return;   // 等用户点击；期间保持手势监听，不拆连接
      }
      // 手势生效 / 自动播放本来就被允许
      if (pauseAt || hinted) {
        pauseAt = 0; hinted = false;
        L.clearGestureHint();
        L.log('自动播放已恢复（video.paused=false）', 'check');
        L.clog('autoplay resumed method=' + (L.method || '?'));
        lastGrow = now;
      }

      // 画面在播且有进展 = 本次链路真正成功 → 重置单链内部就地恢复计数
      if (live && prog > lastProg) {
        if (localFails > 0) {
          L.log(L.nameOf(method) + ' 已恢复播放 · 重置就地恢复计数（' +
            localFails + ' → 0）', 'check');
          L.clog('local-recover reset method=' + method + ' from=' + localFails);
          localFails = 0; localNextAt = 0;
        }
      }
      if (live && prog > lastProg) { lastProg = prog; lastGrow = now; soft = 0; }


      if (!started && live) {
        started = true; lastGrow = now;
        lastFrames = f;   // 以首帧时的帧数为旁路基线，避免把已有帧数误判成「刚增长」
        L.onFirstFrame(method);
        return;
      }
      if (!started && now - lastGrow > 8000) {
        clearInterval(L.frameTimer); L.frameTimer = null;
        L.log('8s 仍无画面 · 触发降级', 'fail');
        L.recover(method, 'no-first-frame');
        return;
      }
      if (started && now - lastGrow > 6000) {
        if (live) {
          // 画面在且未暂停：只是进度计数器不动，只就地恢复，绝不拆连接重建
          if (!soft) L.log('进度计数未增长但画面仍在 · 保持连接', 'dim');
          soft = 1;
          try { if (el.paused) L.tryPlay(el, myGen, 0); } catch (e) {}
          lastGrow = now;
          return;
        }
        // 【2026-11-26】曾成功 + 无有效画面 → 网络抖动，走就地恢复；
        // 达到上限由 localRecover 内部 recover 重走链路，不再立即拆播放器。
        localRecover(now, 'no-picture');
        return;
      }
    }, 500);
  };
  L.recover = function (method, reason) {
    // 链模式：由 live-chain.js 按后台配置的「开关 + 顺序」找下一个方案。
    // 这同时让 ③ WebRTC 真正可参与（原来写死 flv→hls，③ 永远进不来）。
    if (L.chainMode && L.advance) { L.advance(method, reason); return; }
    if (method === 'flv' && !L.fallbackDone) {
      L.fallbackDone = true;
      L.log('① FLV 不可用（' + reason + '）→ 自动切换 ② HLS 兜底', 'stage');
      L.clog('FLV -> HLS fallback reason=' + reason);
      L.setup('hls', true);
      return;
    }
    L.onFail('视频中断（' + reason + '），正在重试…', method);
    L.scheduleRetry(method);
  };
  L.scheduleRetry = function (method) {
    if (L.retryTimer) return;
    L.retryCount++;
    var delay = Math.min(3000 * Math.pow(1.5, L.retryCount - 1), 15000);
    L.log('↻ 第 ' + L.retryCount + ' 次重试排期（' + Math.round(delay / 1000) + 's）', 'check');
    L.retryTimer = setTimeout(function () {
      L.retryTimer = null;
      L.setup(method === 'hls' ? 'hls' : 'flv', true);
    }, delay);
  };
})(window.__LIVE__);

/* live-boot.js — 播放启动引导：能力探测 → 选择方法 → 建立播放 → 帧看门狗。
   唯一的启动入口仍是 video-boot.js 的 V.poll()；本文件只定义 L.setup，不自作主张启动。
   链模式下严格按后台 4 项开关 + 顺序启动指定方案（含 ④ MJPEG），链之外无隐式兜底。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  L.setup = function (mode, isFallback) {
    var V = window.__VS__ || {};
    // 链模式：能力探测已在 startChain / chainAt 做过，这里严格按链指定的方案启动，
    // 不能再用旧的 L.pick 强制改选——那会绕过后台配置的顺序。
    var chosen = L.chainMode ? mode : L.pick(mode);
    // 10s 一次的 poll 不应把正在播放的流反复拆掉重建，也不应重复打日志
    if (!isFallback && !L.chainMode && L.method === chosen && L.player) {
      if (V.current !== undefined) V.current = chosen;
      return;
    }
    if (chosen !== mode) {
      L.log('能力探测：' + mode.toUpperCase() + ' 不适合本设备 → 改选 ② HLS', 'stage');
      mode = chosen;
    }
    L.clear();
    L.method = mode;
    try { window.__VIDEO_METHOD__ = mode; } catch (e) {}
    if (V.current !== undefined) V.current = mode;

    if (V.showConnOverlay) V.showConnOverlay();
    L.stage('init', '正在连接视频…', '能力探测 · 连接直播流…', 0);
    L.log((isFallback ? '↻ 恢复播放' : '▶ 启动视频') + ' · 方法 ' + L.nameOf(mode) +
      ' · UA=' + (navigator.userAgent || '').slice(0, 90), 'stage');
    L.clog('setup method=' + mode + ' chain=' + (L.enabledChain().join('>') || 'none') +
      ' ios=' + L.isIOS() + ' mse=' + L.canMSE() + ' nativeHls=' + L.canNativeHls() +
      ' webrtc=' + (V.WEBRTC_OK ? 'yes' : 'no'));

    var myGen = L.gen;
    if (mode === 'mjpeg') { L.startMjpeg(myGen); return; }
    if (mode === 'webrtc') {
      // ③ 保留方法：直接调用原 WebRTC 启动流程（四阶段状态机 / STUN 全部原样不动），
      // 只额外挂链级超时看门狗，失败由 V.scheduleRetry 的可选钩子交回链调度。
      var rv = L.createVideoEl();
      if (L.chainWatchWebrtc) L.chainWatchWebrtc(myGen);
      if (V.startWebRTC) V.startWebRTC(rv);
      else L.advance('webrtc', 'startWebRTC 未加载');
      return;
    }
    var el = L.createVideoEl();
    if (mode === 'hls') L.startHls(el, myGen);
    else L.startFlv(el, myGen);
  };

  // 由 video-boot.js 在拉到 /api/video/stream-info 后调用，保持配置与后端一致。
  L.applyConfig = function (d) {
    if (!d) return;
    L.cfg.backend = d.backend || 'flv';
    if (d.flv_url) L.cfg.flv_url = d.flv_url;
    if (d.hls_url) L.cfg.hls_url = d.hls_url;
    if (d.width && d.height && L.ensureBox()) {
      L.ensureBox().style.aspectRatio = d.width + '/' + d.height;
    }
    // 后台「视频设置」下发的链：四个方案各自开关 + 顺序（含 ④ MJPEG）。
    // 链之外不再有任何隐式兜底；定时重试由这两个独立开关项控制，默认关 / 60s。
    if (d.chain_mode && d.chain && d.chain.length) {
      L.chainMode = true;
      L.chain = d.chain;
      L.retryOn = (d.chain_retry_on === true || d.chain_retry_on === 1 ||
                   d.chain_retry_on === '1' || d.chain_retry_on === 'true');
      var sec = Number(d.chain_retry_sec);
      L.retrySec = (isFinite(sec) && sec > 0) ? Math.max(5, Math.min(3600, sec)) : 60;
    }
  };
})(window.__LIVE__);

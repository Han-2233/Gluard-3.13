/* live-flv-mse.js — ① HTTP-FLV 专用：MSE / <video> 层诊断采样。
   职能边界：只观测、只上报，不参与首帧判定、不拆连接、不改播放链。

   背景（2026-11-16 微信 XWEB 实测，client_logs id 25061~25133）：
   IO 层已有 FLV 数据（FLV 媒体信息 ✓ 640x480），video.readyState 却恒为 0，
   连出 6 条 wait-data。当时没有任何「MediaSource 是否推进」的证据，
   故把采样按功能独立成模块，供 client_logs.db 远程判读。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var SAMPLE_MS = 250;      // 低频采样，避免刷屏
  var MAX_LOGS = 16;        // 单代最多上报条数
  var MAX_MS = 9000;        // 单代最长采样时长

  function num(v) { try { return Number(v) || 0; } catch (e) { return 0; } }

  function readState(el) {
    var err = 0;
    try { if (el.error && el.error.code) err = el.error.code; } catch (e) {}
    return {
      ready: num(el.readyState),
      net: num(el.networkState),
      w: num(el.videoWidth),
      paused: el.paused !== false,
      err: err
    };
  }

  function same(a, b) {
    return !!a && !!b && a.ready === b.ready && a.net === b.net &&
      a.w === b.w && a.paused === b.paused && a.err === b.err;
  }

  function textOf(s) {
    return 'ready=' + s.ready + ' net=' + s.net + ' paused=' + (s.paused ? 1 : 0) +
      ' w=' + s.w + (s.err ? ' err=' + s.err : '');
  }

  /* 返回 stop()。换代（L.gen 变化）或起播状态机退出时必须调用，
     否则会留下指向旧 <video> 的定时器。 */
  L.flvMseProbe = function (el, myGen) {
    if (!el) return function () {};
    var last = null, count = 0, t0 = Date.now(), timer = null, stopped = false;

    function stop() {
      if (stopped) return;
      stopped = true;
      if (timer) { try { clearInterval(timer); } catch (e) {} }
      timer = null;
    }

    function sample(tag) {
      if (stopped) return;
      if (myGen !== L.gen) { stop(); return; }
      if (Date.now() - t0 > MAX_MS || count >= MAX_LOGS) { stop(); return; }
      var s = readState(el);
      if (same(s, last)) return;
      last = s;
      count++;
      try { L.clog('flv mse ' + tag + ' ' + textOf(s)); } catch (e) {}
    }

    try { sample('start'); } catch (e) {}
    try { timer = setInterval(function () { sample('poll'); }, SAMPLE_MS); } catch (e) {}
    return stop;
  };
})(window.__LIVE__);

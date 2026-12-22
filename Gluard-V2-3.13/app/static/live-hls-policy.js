/* live-hls-policy.js — ② HLS：播放引擎选择（默认 hls.js+MSE；设备特例 → WebCodecs+Canvas）。

   设计（2026-11-17 用户确定的架构模式）：与 ① 的 live-flv-policy.js 同一套思路——
     · 默认走 hls.js + MSE（兼容面最广、可观测可恢复，② 的设计价值全在传输层）；
     · 命中设备特例（当前仅微信 XWEB）→ ② 内部改走 WebCodecs 直解 + Canvas 呈现，
       绕过 <video> 自动播放策略，但仍拉 m3u8/.ts 分片 —— ② 的传输层保持不变；
     · 以后新增特例：在 HLS_ENGINE_SPECIAL_CASES 表里追加一行即可，
       不碰主路径、不碰链调度、不碰 ①③④、不碰服务端；
     · URL 开关 ?hls_engine=canvas|mse 优先级最高（真机 A/B 对照用）。

   依据（微信端 ② 日志 15:06 实测）：readyState=4 数据全到、paused=true、
   JSBridge 反复重试 play() 全被拒 —— 与 ① 同一呈现层根因，传输层无关。*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  /* 设备特例表（与 live-flv-policy.js 的 ENGINE_SPECIAL_CASES 平级，各自独立维护） */
  var HLS_ENGINE_SPECIAL_CASES = [
    {
      id: 'wechat',
      /* 微信内置浏览器（XWEB / UA 带 MicroMessenger） */
      test: function () {
        if (L.isWeChat) return L.isWeChat();
        return /MicroMessenger/i.test(navigator.userAgent || '');
      },
      engine: 'canvas',
      why: '微信 XWEB 拒绝 <video>+MSE 静音自动播放（11-16 ② 日志：readyState=4 全被策略挡住、JSBridge 重试全拒）；WebCodecs+Canvas 不受自动播放策略管辖'
    }
  ];

  L.isWeChat = L.isWeChat || function () {
    return /MicroMessenger/i.test(navigator.userAgent || '');
  };

  /* 起始引擎：默认 'mse'（hls.js 主路径）；命中特例 → 'canvas'（零点击特例路径）。 */
  L.hlsEnginePref = function () {
    var wc = !!(L.hlsWebCodecsSupported && L.hlsWebCodecsSupported());
    L.clog('hls engine pref webcodecs=' + (wc ? 1 : 0) +
      ' wechat=' + (L.isWeChat() ? 1 : 0));
    try {
      var q = (location.search || '') + (location.hash || '');
      if (/hls_engine=canvas/.test(q)) { L.clog('hls engine forced=canvas'); return 'canvas'; }
      if (/hls_engine=mse/.test(q)) { L.clog('hls engine forced=mse'); return 'mse'; }
    } catch (e) {}
    if (wc) {
      for (var i = 0; i < HLS_ENGINE_SPECIAL_CASES.length; i++) {
        var sc = HLS_ENGINE_SPECIAL_CASES[i];
        var hit = false;
        try { hit = !!sc.test(); } catch (e) { hit = false; }
        if (hit) {
          L.clog('hls engine special-case=' + sc.id + ' -> ' + sc.engine);
          return sc.engine;
        }
      }
    }
    return 'mse';
  };
})(window.__LIVE__);

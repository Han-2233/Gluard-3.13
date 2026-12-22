/* live-flv-policy.js — ① HTTP-FLV：自动播放策略探测 + 播放引擎选择。

   2026-11-16 微信 XWEB 实测结论（决定本模块存在的理由）：
     · 微信是 Chromium 内核的 WebView，默认开启 mediaPlaybackRequiresUserGesture，
       <video> + MediaSource(blob:) 的静音自动播放在【策略层】被拒 → play() 抛 NotAllowedError；
       即使用户真的点了屏幕，前两次 play() 仍被拒（要第 3、4 次才过）。
     · ③ WebRTC 之所以能零点击，是因为 srcObject=MediaStream 在 Chromium 里有自动播放豁免；
       ①/② 走的是 <video> + MSE，没有豁免 → 全库 60 条自动播放拒绝记录全部来自微信端。
     · 因此：内核判定「不允许自动播放」时，① 必须换一条不依赖 <video> 自动播放的呈现路径
       （WebCodecs 直解 + Canvas），而不是继续在 <video> 上反复 play()。

   本模块只做「探测 + 选引擎」，不建连接、不解码、不碰链、不碰 ②③④。*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  /* 返回 'allowed' | 'allowed-muted' | 'disallowed' | 'unknown'
     注意：必须带 { allowMuted: true } —— 问的是「静音自动播放是否放行」。
     不带该参数时 Chromium 一律返回 'disallowed'（不考慮静音豁免），
     会把桌面浏览器也误判成「禁止自动播放」，白白切到 canvas 路径。
     （2026-11-16 整页端到端实测发现并修正） */
  L.flvAutoplayPolicy = function () {
    try {
      if (navigator && typeof navigator.getAutoplayPolicy === 'function') {
        var p = navigator.getAutoplayPolicy('mediaelement', { allowMuted: true });
        if (p === 'allowed' || p === 'allowed-muted' || p === 'disallowed') return p;
      }
    } catch (e) {}
    return 'unknown';
  };

  /* ---- 设备特例表（2026-11-16 用户确定的扩展模式）----
     命中即改走指定引擎；以后新增特例在这里追加一行即可，不影响主路径、
     不碰链调度、不碰 ②③④、不碰服务端。 */
  var ENGINE_SPECIAL_CASES = [
    {
      id: 'wechat',
      /* 微信内置浏览器（XWEB / UA 带 MicroMessenger） */
      test: function () { return /MicroMessenger/i.test(navigator.userAgent || ''); },
      engine: 'canvas',
      why: '微信 XWEB 默认要求用户手势，<video>+MSE 静音自动播放被策略层拒绝（11-16 实测 play() 连拒 6 次、真手势下仍拒 2 次）'
    }
  ];

  L.isWeChat = function () { return /MicroMessenger/i.test(navigator.userAgent || ''); };

  /* 起始引擎：默认 MSE（兼容面最广、功能最全）；命中设备特例 → 改走指定引擎。
     URL 开关 ?flv_engine=canvas|mse 优先级最高（真机 A/B 对照用）。 */
  L.flvEnginePref = function () {
    var policy = L.flvAutoplayPolicy();
    var wc = !!(L.flvWebCodecsSupported && L.flvWebCodecsSupported());
    L.clog('flv autoplay policy=' + policy + ' webcodecs=' + (wc ? 1 : 0) +
      ' wechat=' + (L.isWeChat() ? 1 : 0));
    try {
      var q = (location.search || '') + (location.hash || '');
      if (/flv_engine=canvas/.test(q)) { L.clog('flv engine forced=canvas'); return 'canvas'; }
      if (/flv_engine=mse/.test(q)) { L.clog('flv engine forced=mse'); return 'mse'; }
    } catch (e) {}
    if (wc) {
      for (var i = 0; i < ENGINE_SPECIAL_CASES.length; i++) {
        var sc = ENGINE_SPECIAL_CASES[i];
        var hit = false;
        try { hit = !!sc.test(); } catch (e) { hit = false; }
        if (hit) {
          L.clog('flv engine special-case=' + sc.id + ' -> ' + sc.engine);
          return sc.engine;
        }
      }
    }
    return 'mse';
  };
})(window.__LIVE__);

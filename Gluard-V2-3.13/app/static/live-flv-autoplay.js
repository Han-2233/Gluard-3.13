/* live-flv-autoplay.js — ① HTTP-FLV 专用：起播策略。
   职能边界：只负责「让 <video> 进入播放态」，不建连接、不判首帧、不改链。

   【2026-11-15 23:46 的回归】删掉全部显式 play()、只靠 <video autoplay muted>
   隐式起播，并把 readyState>=2 设为补播前提。微信 XWEB 上隐式起播不生效 →
   MediaSource 不推进 → readyState 恒 0 → 补播永远不发起 → 8s 降级到 ②（零 play）。
   【2026-11-16 10:21 的反向教训】改成「MEDIA_INFO 立刻主动 play()」后，
   桌面 192.168.1.105 反而被这次 play() 打断了 MSE 加载（net 3→2、readyState 恒 0），
   同样 8s 降级到 ②。即：允许隐式起播的内核不能干预，不允许的内核必须补一次 play()。

   因此本模块按「观察 → 补救」两段工作：
     1) kick（MEDIA_INFO 或 600ms 兜底）后先观察 1.2s：只要 video.paused 变 false，
        说明浏览器自己静音起播成功 → 立即退出，全程零 play()，不打断 MSE；
     2) 观察窗内持续 paused=true（微信 XWEB）→ 发起唯一一次串行 play()，
        即便被 NotAllowedError 拒绝也会触发媒体加载管线（11-15 旧版实证 readyState 可到 >=2）；
        之后按有限延时补播，总跨度落在 L.watch 的 8s 无首帧阈值之前；
     3) 成功短路、换代退出；重试耗尽只挂点击兜底，绝不主动 recover / 降级；
     4) 首帧一律交给 L.watch 的 hasLivePicture 判定，本模块不宣布「播放成功」。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var FALLBACK_KICK_MS = 600;                          // MEDIA_INFO 不来时的防死锁兜底
  var OBSERVE_MS = 1200;                               // 留给浏览器隐式静音起播的窗口
  var OBSERVE_STEP_MS = 100;                           // 观察采样间隔
  var RETRY_DELAYS = [400, 1100, 2000, 3000, 4000];    // 相对首次 play，总跨度 4s
  var GIVEUP_GAP_MS = 300;                             // 最后一次补播后再判耗尽
  var ctl = null;

  function clearTimers(c) {
    if (!c) return;
    for (var i = 0; i < c.timers.length; i++) {
      try { clearTimeout(c.timers[i]); } catch (e) {}
    }
    c.timers = [];
    if (c.probeStop) { try { c.probeStop(); } catch (e) {} c.probeStop = null; }
  }

  function alive(c) { return !!c && !c.stopped && c.myGen === L.gen; }

  L.flvAutoPlayDisarm = function () {
    if (ctl) { ctl.stopped = true; clearTimers(ctl); ctl = null; }
    L.flvPlayBusy = false;
  };

  /* 状态机收尾：只说明「起播调用已处理」，绝不代替帧看门狗宣布首帧成功。 */
  function settle(c, how) {
    if (!alive(c)) return;
    c.stopped = true;
    clearTimers(c);
    ctl = null;
    if (how === 'implicit') {
      L.log('① 浏览器隐式静音起播已生效 · 不干预（零 play 调用）', 'dim');
      L.clog('flv autoplay implicit ok plays=0 kick=' + (c.kickReason || '-'));
    } else {
      L.log('① 起播调用已完成 · 首帧以帧看门狗判定', 'check');
      L.clog('flv autoplay settled plays=' + c.plays + ' kick=' + (c.kickReason || '-'));
    }
  }

  /* 首次被拒时把「自动播放相关状态」完整打出来，方便事后判因（只观测，不改行为）。 */
  function dumpState(c) {
    var el = c.el;
    var s = {
      muted: null, defaultMuted: null, attrMuted: null, autoplay: null,
      attrAutoplay: null, playsInline: null, ready: 0, net: 0,
      vis: '', focus: false, policy: 'unknown'
    };
    try {
      s.muted = el.muted; s.defaultMuted = el.defaultMuted;
      s.attrMuted = el.hasAttribute('muted');
      s.autoplay = el.autoplay; s.attrAutoplay = el.hasAttribute('autoplay');
      s.playsInline = el.playsInline;
      s.ready = el.readyState; s.net = el.networkState;
    } catch (e) {}
    try { s.vis = document.visibilityState; } catch (e) {}
    try { s.focus = document.hasFocus(); } catch (e) {}
    try { s.policy = L.flvAutoplayPolicy ? L.flvAutoplayPolicy() : 'unknown'; } catch (e) {}
    L.clog('flv autoplay state ' + JSON.stringify(s));
  }

  function giveUp(c) {
    if (!alive(c)) return;
    c.stopped = true;
    clearTimers(c);
    ctl = null;
    // 【2026-11-16】救援：内核不让 <video> 自动播放（微信 XWEB）→ 换 WebCodecs 直解，
    // 该路径不依赖 <video> 的 autoplay，可做到零点击出画面；服务端/链配置完全不变。
    if (!L.flvCanvasTried && L.flvSwitchToCanvas &&
        L.flvWebCodecsSupported && L.flvWebCodecsSupported()) {
      L.log('① 自动起播多次未获允许 → 改用 WebCodecs 直解（零点击路径）', 'dim');
      L.clog('flv autoplay giveup plays=' + c.plays + ' → switch canvas');
      L.flvSwitchToCanvas(c.el, c.myGen, 'giveup');
      return;
    }
    L.log('① 自动起播多次未获允许 → 保留点击屏幕兜底（不改播放链）', 'dim');
    L.clog('flv autoplay giveup plays=' + c.plays + ' ready=' + (c.el.readyState || 0));
    if (L.armGesturePlay) { try { L.armGesturePlay(c.el, c.myGen); } catch (e) {} }
  }

  function attempt(c, tag) {
    if (!alive(c)) return;
    if (c.el.paused === false) { settle(c, 'play'); return; }
    if (L.flvPlayBusy) return;            // 串行：上一条 play() 未决，不发第二条
    L.flvPlayBusy = true;
    c.plays++;
    var pr;
    try { pr = c.el.play(); }
    catch (e) { L.flvPlayBusy = false; return; }
    L.clog('flv autoplay play #' + c.plays + ' tag=' + tag +
      ' ready=' + (c.el.readyState || 0));
    if (!pr || typeof pr.then !== 'function') {
      L.flvPlayBusy = false;
      if (c.el.paused === false) settle(c, 'play');
      return;
    }
    pr.then(function () {
      L.flvPlayBusy = false;
      if (alive(c) && c.el.paused === false) settle(c, 'play');
    }).catch(function (e) {
      L.flvPlayBusy = false;
      if (!alive(c)) return;
      if (c.el.paused === false) { settle(c, 'play'); return; }
      var name = (e && e.name) || String(e);
      L.log('① play() 被拒（' + name + '）· 有限重试中 ' + c.plays, 'dim');
      L.clog('flv autoplay rejected ' + name + ' ready=' + (c.el.readyState || 0));
      if (name === 'NotAllowedError') {
        if (!c.dumped) { c.dumped = true; dumpState(c); }
        /* 内核拒绝 <video> 自动播放 → 交给零点击的 WebCodecs 直解路径。
           判据就是「浏览器真的拒了」这一事实本身：策略 API 在部分内核会误报，
           所以不再依赖它。能自动播放的内核根本不会走到这里（隐式静音起播成功 → 零 play()）。 */
        if (L.flvSwitchToCanvas) {
          L.flvSwitchToCanvas(c.el, c.myGen, 'play-rejected');
        }
      }
    });
  }

  function scheduleRetries(c) {
    for (var i = 0; i < RETRY_DELAYS.length; i++) {
      (function (ms) {
        c.timers.push(setTimeout(function () {
          if (!alive(c)) return;
          attempt(c, 'retry');
        }, ms));
      })(RETRY_DELAYS[i]);
    }
    c.timers.push(setTimeout(function () {
      if (alive(c) && c.el.paused !== false) giveUp(c);
    }, RETRY_DELAYS[RETRY_DELAYS.length - 1] + GIVEUP_GAP_MS));
  }

  /* 观察窗：允许隐式起播的内核在这里自己把 paused 置 false，全程不干预。 */
  function observe(c) {
    var waited = 0;
    function check() {
      if (!alive(c)) return;
      if (c.el.paused === false) { settle(c, 'implicit'); return; }
      waited += OBSERVE_STEP_MS;
      if (waited >= OBSERVE_MS) {
        L.clog('flv autoplay implicit-fail → fallback play ready=' + (c.el.readyState || 0));
        attempt(c, 'kick');               // 首次 play：不看 readyState
        if (alive(c)) scheduleRetries(c);
        return;
      }
      c.timers.push(setTimeout(check, OBSERVE_STEP_MS));
    }
    c.timers.push(setTimeout(check, OBSERVE_STEP_MS));
  }

  function start(c, reason) {
    if (!alive(c) || c.started) return;
    c.started = true;
    c.kickReason = reason;
    L.clog('flv autoplay kick ' + reason + ' ready=' + (c.el.readyState || 0));
    observe(c);
  }

  /* 由 live-flv.js 的 MEDIA_INFO 回调调用，幂等。 */
  L.flvAutoPlayKick = function (reason) {
    if (ctl) start(ctl, reason || 'event');
  };

  /* 由 live-flv.js 在 player.load() 之后调用；本函数自身不发起 play()。 */
  L.flvAutoPlay = function (el, myGen) {
    L.flvAutoPlayDisarm();
    if (!el) return;
    var c = {
      el: el, myGen: myGen, stopped: false, started: false,
      plays: 0, timers: [], probeStop: null, kickReason: '', dumped: false
    };
    ctl = c;
    if (L.flvMseProbe) {
      try { c.probeStop = L.flvMseProbe(el, myGen); } catch (e) {}
    }
    if (el.paused === false) { settle(c, 'implicit'); return; }
    c.timers.push(setTimeout(function () {
      if (alive(c) && !c.started) start(c, 'fallback-no-media-info');
    }, FALLBACK_KICK_MS));
  };
})(window.__LIVE__);

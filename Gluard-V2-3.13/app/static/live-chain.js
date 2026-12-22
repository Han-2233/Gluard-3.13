/* live-chain.js — 播放方案链调度（后台「视频设置」下发的 4 项开关 + 顺序）。
   核心语义：数组顺序即优先级，从第一条启用方案开始；该方案起播失败 / 本设备不支持，
   就自动尝试下一条启用的方案，以此类推。

   【2026-11-15 修正】链之外不再有任何隐式兜底：
     · ④ MJPEG 是链中一个普通开关项（默认关闭），只有打开开关才会被启动；
     · 链走完 = 停在「全部方案失败」，不再偷偷回退 MJPEG；
     · 四个开关全关 = 不启动任何播放方案；
   · 「定时重试」由后台独立开关 chain_retry_on 控制（默认关闭），
     间隔由 chain_retry_sec 决定（默认 60s）：开启时链走完 60s 后【页面内从链首重走】。
     绝不整页刷新：服务器重启期间刷新会拿到空页面、JS 全丢、永久卡在初始化；
     页面内重走保留 JS/DOM，服务未起时连接会再次失败并排期下一轮，服务恢复后自然连上。
   ③ WebRTC 通过 V.scheduleRetry 的可选钩子接进链，WebRTC 保留代码本身不改流程。 */
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  function V() { return window.__VS__ || {}; }

  // 从启用链的第 fromIdx 项起，找第一个本设备可用的方案并启动。
  L.chainAt = function (fromIdx, why) {
    var list = L.enabledChain();
    for (var i = fromIdx; i < list.length; i++) {
      var id = list[i];
      if (!L.usable(id)) {
        L.log('能力探测：' + L.nameOf(id) + ' 本设备不支持 → 跳过，试下一条', 'dim');
        L.clog('chain skip ' + id + ' unsupported');
        continue;
      }
      L.chainIdx = i;
      L.setup(id, false);        // setup 内部会 L.clear() 拆掉上一个方案
      return;
    }
    L.chainExhausted(why || 'no-next-method', list);
  };

  // 自动播放被浏览器阻止会同时打掉所有依赖 <video> 的方案（①②③ 都要 play()）。
  // 链走完后留一个「点一下屏幕从头重试」的入口：手势已发生，重跑链首的 play() 才可能成功。
  // 重试严格按后台开关链从第一条开始，绝不启动任何链外方案。
  var CHAIN_GESTURE_EVENTS = ['touchstart', 'touchend', 'click', 'pointerdown'];
  L.disarmChainGestureRetry = function () {
    if (!L.chainGestureHandler) return;
    for (var i = 0; i < CHAIN_GESTURE_EVENTS.length; i++) {
      try { document.removeEventListener(CHAIN_GESTURE_EVENTS[i], L.chainGestureHandler, true); } catch (e) {}
    }
    L.chainGestureHandler = null;
  };
  L.armChainGestureRetry = function () {
    if (L.chainGestureHandler) return;
    function go() {
      L.disarmChainGestureRetry();
      if (!L.chainDone) return;
      L.log('用户手势 → 从链首重新尝试播放', 'check');
      L.clog('chain gesture retry');
      L.startChain(true);
    }
    L.chainGestureHandler = go;
    for (var j = 0; j < CHAIN_GESTURE_EVENTS.length; j++) {
      document.addEventListener(CHAIN_GESTURE_EVENTS[j], go, true);
    }
  };

  // 链走完 / 全关：拆掉当前播放器，停在失败状态；是否定时重来完全看后台开关。
  L.chainExhausted = function (reason, list) {
    L.clear();
    L.chainDone = true;
    L.chainRetrying = false;
    L.method = null;
    var why = list.length ? '最后一条也失败' : '四个开关全部关闭';
    L.log('播放链已走完（' + why + '）· 不启动任何未开启的方案', 'fail');
    L.clog('chain exhausted reason=' + reason + ' retry_on=' + L.retryOn +
      ' retry_sec=' + L.retrySec);
    L.onFail('全部播放方案均不可用（' + reason + '）', 'chain');

    if (reason === 'autoplay-paused' && list.length) {
      L.log('浏览器阻止自动播放 · 点击屏幕可从头重试（不启动链外方案）', 'stage');
      L.armChainGestureRetry();
    }

    if (!L.retryOn) {
      L.log('定时重试开关为关闭 → 停在当前状态（可在后台开启重试或调整链）', 'stage');
      return;
    }
    if (!list.length) {
      L.log('四个开关全部关闭，没有链首可重试 → 不排期', 'stage');
      return;
    }
    var sec = Math.max(5, Math.min(3600, Number(L.retrySec) || 60));
    L.chainRetrying = true;
    L.retryCount++;
    L.log('↻ 定时重试已开启：' + sec + 's 后页面内从链首重走（第 ' +
      L.retryCount + ' 次，不刷新页面）', 'check');
    L.retryTimer = setTimeout(function () {
      L.retryTimer = null;
      L.chainRetrying = false;
      // 【绝不整页刷新】服务器关机/重启期间刷新会拿到空页面，JS 全丢后永久卡在初始化。
      // 改为页面内从链首重走：重新拉配置 + 重建播放链，页面 DOM/JS 全部保留。
      // 服务还没起时重连会再次失败 → 再次走完链 → 再次排期，形成直到恢复为止的重试循环。
      L.clog('self-heal restart: chain exhausted -> in-page startChain(true)');
      L.startChain(true);
    }, sec * 1000);
  };

  // 统一失败入口：任何方案失败都走这里，按后台顺序找下一条。
  L.advance = function (method, reason) {
    if (L.method !== method) return;                 // 滞后回调（已切走）忽略
    var now = Date.now();
    if (now - (L.advanceAt || 0) < 800) return;      // 同一轮多次报错只降级一次
    L.advanceAt = now;
    var list = L.enabledChain();
    var idx = (L.chainIdx >= 0) ? L.chainIdx : list.indexOf(method);
    L.log(L.nameOf(method) + ' 失败（' + reason + '）→ 按链尝试下一条', 'stage');
    L.clog('chain advance from=' + method + ' reason=' + reason + ' idx=' + idx);
    L.chainAt(idx + 1, reason);
  };

  // video-conn.js 的 V.scheduleRetry 在链模式下委托到这里（非链模式行为完全不变）。
  L.onWebrtcFail = function (reason) {
    if (L.method !== 'webrtc') return;
    L.log('③ WebRTC 连接失败（' + reason + '）→ 按链尝试下一条', 'stage');
    L.clog('webrtc chain fail reason=' + reason);
    L.advance('webrtc', reason);
  };

  // ③ 没有 L.watch 帧看门狗（它有自己的四阶段检查点），这里补一个链级超时：
  // 12s 内 V.CHK.media 仍为 false 就按链继续，避免链永久卡在 ③。
  L.chainWatchWebrtc = function (myGen) {
    if (L.chainWebrtcTimer) clearTimeout(L.chainWebrtcTimer);
    L.chainWebrtcTimer = setTimeout(function () {
      L.chainWebrtcTimer = null;
      if (myGen !== L.gen || L.method !== 'webrtc') return;
      var v = V();
      if (v.CHK && v.CHK.media) return;
      L.advance('webrtc', '12s 未建立媒体');
    }, 12000);
  };

  // 由 video-boot.js 每 10s 的 V.poll() 调用：链没变且正在播链中方案就不打断；
  // 链已走完 / 重试排期中也不打断；后台改了链（开关/顺序）则立刻从头启动。
  // 后台保存配置会 bump BUILD → 大屏整页重载，因此重试开关/时间的变化无需在此重建播放器。
  L.startChain = function (force) {
    if (L.disarmChainGestureRetry) L.disarmChainGestureRetry();
    var list = L.enabledChain();
    var sig = list.join('>');
    var changed = (sig !== L.chainSig);
    if (!force && !changed) {
      if (L.chainDone || L.chainRetrying) return;
      if (L.method && list.indexOf(L.method) >= 0) return;
    }
    L.chainSig = sig;
    L.chainDone = false;
    L.chainRetrying = false;
    L.chainIdx = -1;
    L.retryCount = 0;
    if (L.retryTimer) { clearTimeout(L.retryTimer); L.retryTimer = null; }
    L.log((force ? '↻ 从链首重试' : '▶ 启动播放链') + '：' +
      (list.length ? list.map(L.nameOf).join(' → ') : '（四个开关全部关闭）'), 'stage');
    L.clog('chain start=' + (list.join('>') || 'none') +
      ' retry_on=' + L.retryOn + ' retry_sec=' + L.retrySec);
    L.clear();
    L.chainAt(0, list.length ? 'chain-start' : 'all-off');
  };
})(window.__LIVE__);

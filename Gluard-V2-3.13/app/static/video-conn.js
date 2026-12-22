/* video-conn.js — 四阶段连接状态机+日志过程 (按过程拆分自 video.js，共享 window.__VS__) */
window.__VS__ = window.__VS__ || {};
(function (V) {
  // ---- 失败处理：就地报错，保持当前阶段，绝不 reset 成「到视频了又跳回初始化」 ----
V.handleFailure = function(reason) {
    V.setConnError(reason);
    V.connLogLine('✗ 失败 · 停在「' + V.stageName(Math.max(0, V.stageReached)) + '」：' + reason, 'fail');
    console.warn('[webrtc] FAILED at stage ' + V.stageName(Math.max(0, V.stageReached)) + ': ' + reason);
  }
  // ---- 自动重试（不判死刑）：只排队 + 说明；阶段重置推迟到新轮次真正开始时 ----
V.scheduleRetry = function(reason) {
    // 链模式：③ WebRTC 失败不再自己无限重试，交给播放链按后台「开关 + 顺序」尝试下一条。
    // 非链模式（旧版服务端 / ③ 独立使用）保持原行为完全不变。
    var CL = window.__LIVE__;
    if (CL && CL.chainMode && CL.onWebrtcFail) { CL.onWebrtcFail(reason); return; }
    if (V.retryTimer) return;            // 已有重试在排队
    V.retryCount++;
    const delay = Math.min(3000 * Math.pow(1.5, V.retryCount - 1), 15000);
    V.connLogLine('↻ 第 ' + V.retryCount + ' 次重试排期（' + Math.round(delay / 1000) +
      's 后），届时才重新从「初始化」开始 · ' + (reason || ''), 'check');
    V.retryTimer = setTimeout(function () {
      V.retryTimer = null;
      if (V.current === 'webrtc' && V.currentVideoEl) V.startWebRTC(V.currentVideoEl);
    }, delay);
  }
  // ---- 检查点日志：每个阶段的「真实通过证据」，不是本地动作完成 ----
V.checkpoint = function(ok, n, text) {
    var label = (ok ? '✓ 检查点 ' : '✗ 检查点 ') + n + ' · ' + text;
    V.connLogLine(label, ok ? 'check' : 'fail');
    console.log('%c' + label, ok
      ? 'color:#34d399;font-weight:700'
      : 'color:#f87171;font-weight:700');
  }
  // 函数化：部分 Android/浏览器会拒绝 autoplay。原来 .catch(()=>{}) 静默吞掉，
  // 画面停在首帧却查不到原因；这里显式重试并留日志（不改连接流程）。
V.ensureVideoPlaying = function(videoEl, myGen, attempt) {
    attempt = attempt || 0;
    try {
      var pr = videoEl.play();
      if (pr && typeof pr.then === 'function') {
        pr.then(function () {
          if (myGen === V.gen) V.connLogLine('视频 play() ✓ 已开始播放');
        }).catch(function (e) {
          if (myGen !== V.gen) return;
          V.connLogLine('视频 play() 被拒绝：' + (e && e.name ? e.name : e) +
            (attempt < 2 ? '，0.8s 后重试' : '（请检查自动播放策略）'), 'fail');
          if (attempt < 2) {
            setTimeout(function () {
              if (myGen === V.gen) V.ensureVideoPlaying(videoEl, myGen, attempt + 1);
            }, 800);
          }
        });
      }
    } catch (e) {
      V.connLogLine('视频 play() 抛异常：' + e, 'fail');
    }
  }
  // ---- 首帧检测：只有真正有画面，才允许点亮「视频」 ----
V.onMediaTrack = function(myGen, videoEl, tStart) {
    V.checkpoint(true, 4, '收到视频轨道（ontrack）');
    if (V.mediaWatchTimer) { clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null; }
    var tries = 0;
    V.mediaWatchTimer = setInterval(function () {
      if (myGen !== V.gen) { clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null; return; }
      tries++;
      var ready = 0, frames = 0;
      try { ready = videoEl.readyState || 0; } catch (x) {}
      try {
        var q = videoEl.getVideoPlaybackQuality && videoEl.getVideoPlaybackQuality();
        if (q) frames = q.totalVideoFrames || 0;
      } catch (x) {}
      if (ready >= 2 || frames > 0) {
        clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null;
        if (!V.CHK.media) {
          V.CHK.media = true;
          V.checkpoint(true, 4, '视频首帧已到达 ✓ (readyState=' + ready + ', frames=' + frames + ')');
          V.tryFinish(myGen, tStart);
        }
        return;
      }
      if (tries > 25) {
        clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null;
        V.checkpoint(false, 4, '5s 内仍无视频帧：若 ICE 已连通，更像编码/解码或本机性能问题');
      }
    }, 200);
  }
V.markIceConfirmed = function(state, myGen, tStart) {
    if (V.CHK.ice) return;             // ice + connectionState 都会到，只记一次
    V.CHK.ice = true;
    V.checkpoint(true, 3, 'ICE 连通性确认 ✓ ' + state);
    V.tryFinish(myGen, tStart);
  }
  // ---- 统一收口：四个检查点全通过才点亮「视频」，缺一不可 ----
V.tryFinish = function(myGen, tStart) {
    if (myGen !== V.gen) return;
    if (!(V.CHK.candidates && V.CHK.signaling && V.CHK.ice && V.CHK.media)) return;
    if (V.stageReached >= 3) return;
    V.setConnStage('connected', '连接成功', '视频已就绪', 3);
    const total = Math.round(performance.now() - tStart);
    V.connLogLine('连接成功 ✓ ' + total + 'ms（4/4 检查点全部通过）');
    console.log('[webrtc] 连接成功, 总耗时 ' + total + 'ms');
    setTimeout(function () { if (myGen === V.gen) V.hideConnOverlay(); }, 700);
  }
V.connLogLine = function(msg, kind) {
    if (!V.connLogEl) return;
    const d = new Date(), z = function (n) { return ('0' + n).slice(-2); };
    const line = document.createElement('div');
    // kind: 'stage' 阶段高亮 / 'stage-done' 终态高亮 / 'dim' 弱化说明 / 默认普通
    line.className = 'conn-log-line' +
      (kind === 'stage' ? ' conn-log-stage' : '') +
      (kind === 'stage-done' ? ' conn-log-stage conn-log-stage-done' : '') +
      (kind === 'check' ? ' conn-log-check' : '') +
      (kind === 'fail' ? ' conn-log-fail' : '') +
      (kind === 'dim' ? ' conn-log-dim' : '');
    const t = document.createElement('span');
    t.className = 'conn-log-t';   // 小时间戳，精确到秒
    t.textContent = z(d.getHours()) + ':' + z(d.getMinutes()) + ':' + z(d.getSeconds());
    line.appendChild(t);
    line.appendChild(document.createTextNode(msg));
    V.connLogEl.insertBefore(line, V.connLogEl.firstChild);   // 逆序：最新日志显示在最前面
    V.connLogEl.scrollTop = 0;                              // 新日志在顶部，视图固定回到最新
    const C2 = window.__CLOG__;
    const maxLines = C2 ? C2.cap() : 100;                 // 后台可配，默认 100
    while (V.connLogEl.children.length > maxLines) V.connLogEl.removeChild(V.connLogEl.lastChild);
    if (C2) C2.push('conn', kind || 'info', msg);          // 连接阶段日志同样上报
  }
V.showConnOverlay = function() { if (V.connOverlay) V.connOverlay.classList.add('show'); }
V.hideConnOverlay = function() { if (V.connOverlay) V.connOverlay.classList.remove('show'); }
  // stage -> 步骤点索引：初始化(0) / 连通STUN(1) / 握手(2) / 视频(3)
  V.STAGE_INDEX = { init: 0, stun: 1, handshake: 2, connected: 3 };
  V.STAGE_LABEL = { init: '初始化', stun: '连通 STUN', handshake: '握手', connected: '视频' };
  V.stageReached = -1;       // 本次连接已点亮到的最高阶段
  V.stageT0 = 0;             // 本次连接计时起点
  V.stageIgnored = '';       // 被忽略的回退事件去重
V.stageName = function(idx) {
    for (var k in V.STAGE_INDEX) if (V.STAGE_INDEX[k] === idx) return V.STAGE_LABEL[k];
    return '阶段' + idx;
  }
  // 每次全新连接/重试都要重置，否则重试会卡在上一轮的最高阶段
V.resetConnStage = function() {
    V.stageReached = -1; V.stageIgnored = ''; V.stageT0 = performance.now();
    V.CHK = { env: false, candidates: false, signaling: false, ice: false, media: false };
    try { window.__CONN_STAGE__ = '初始化'; } catch (e) {}   // 供日志上报/后台卡片读取
  }
V.setConnStage = function(stage, title, sub, stepIdx) {
    var idx = (stage in V.STAGE_INDEX) ? V.STAGE_INDEX[stage] : stepIdx;
    if (idx == null) idx = 0;
    // 关键修复：ICE 各状态事件是异步派发且可能滞后（典型是 setLocalDescription 之后
    // 才到达的 iceGatheringState=gathering）。阶段只能单调前进，不允许被滞后事件拉回去，
    // 否则会出现「握手 → 又跳回连通 STUN → 握手 → 视频」的视觉倒退。
    if (idx < V.stageReached) {
      if (V.stageIgnored !== stage) {
        V.stageIgnored = stage;
        V.connLogLine('· 忽略滞后事件「' + (V.STAGE_LABEL[stage] || stage) + '」，保持「' + V.stageName(V.stageReached) + '」', 'dim');
      }
      console.log('[stage] 忽略回退: ' + stage + '(' + idx + ') < ' + V.stageReached);
      return;   // 连标题/副标题都不改，避免文案与点亮阶段互相矛盾
    }
    var forward = idx > V.stageReached;
    if (forward) {
      V.stageReached = idx; V.stageIgnored = '';
      try { window.__CONN_STAGE__ = V.STAGE_LABEL[stage] || stage; } catch (e) {}
      try { if (window.__PERF__) window.__PERF__.stage(V.STAGE_LABEL[stage] || stage, V.stageT0 ? (performance.now() - V.stageT0) : 0); } catch (e) {}
    }
    if (V.connTitleEl && title) V.connTitleEl.textContent = title;
    if (V.connSubEl && sub != null) V.connSubEl.textContent = sub;
    if (V.connSteps.length) {
      V.connSteps.forEach(function (d, i) { d.classList.toggle('on', i === V.stageReached); });
    }
    if (forward) {
      // 大流程高亮日志：遮罩内和控制台都能看到实际走到哪一步（带相对耗时）
      var dt = V.stageT0 ? '  +' + Math.round(performance.now() - V.stageT0) + 'ms' : '';
      var label = '▶ 阶段 ' + (idx + 1) + '/4 · ' + (V.STAGE_LABEL[stage] || stage) + dt;
      V.connLogLine(label, idx === 3 ? 'stage-done' : 'stage');
      console.log('%c' + label + '%c  ' + (sub || ''),
        'color:#38bdf8;font-weight:700;font-size:13px;background:#0a1322;padding:2px 6px;border-radius:4px',
        'color:inherit');
    }
  }
V.setConnError = function(reason) {
    if (V.connOverlay) V.connOverlay.classList.add('show', 'is-error');
    var at = Math.max(0, V.stageReached);
    try { window.__CONN_STAGE__ = '失败·停在「' + V.stageName(at) + '」'; } catch (e) {}
    // 关键：不 reset、不回退。失败就停在真正卡住的那个阶段（该点会变红）。
    if (V.connTitleEl) V.connTitleEl.textContent = (V.stageReached >= 3 ? '视频中断' : '连接失败');
    if (V.connSubEl) V.connSubEl.textContent = '停在「' + V.stageName(at) + '」· ' + (reason || '请检查网络或刷新重试');
    if (V.connSteps.length) {
      V.connSteps.forEach(function (d, i) { d.classList.toggle('on', i === at); });
    }
  }
})(window.__VS__);

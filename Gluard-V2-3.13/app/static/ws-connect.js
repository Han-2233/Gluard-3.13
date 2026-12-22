/* ws-connect.js — WebSocket 连接生命周期 + 自启动初始化（拆分自 ws.js，按功能） */
function clearWatchdog() { if (connWatchdog) { clearTimeout(connWatchdog); connWatchdog = null; } }
function scheduleReconnect() {
  clearWatchdog();
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(function () { reconnectTimer = null; retryCount++; connect(); }, 2000);
}
function connect() {
  clearWatchdog();
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  WS_URL = proto + '://' + location.host + '/ws/live';
  connectAt = Date.now(); attempt++;
  wsLog('info', '发起连接 #' + attempt + ' → ' + WS_URL);
  try {
    ws = new WebSocket(WS_URL);
  } catch (e) {
    lastErr = String(e && e.message ? e.message : e); lastErrAt = Date.now();
    wsLog('err', 'new WebSocket 抛异常: ' + lastErr);
    statusEl.textContent = '连接异常·点我看';
    statusEl.className = 'text-sm px-3 py-1 rounded-full bg-red-700';
    ws = null;
    scheduleReconnect();
    return;
  }
  connWatchdog = setTimeout(function () {
    if (ws && ws.readyState === 0) {
      wsLog('warn', '握手挂起 6s：仍 CONNECTING，主动 close 触发重连');
      try { ws.close(); } catch (e) { scheduleReconnect(); }
    }
  }, 6000);
  ws.onopen = function () {
    clearWatchdog();
    wsLog('ok', 'onopen · 101 握手成功');
    statusEl.textContent = '实时连接';
    statusEl.className = 'text-sm px-3 py-1 rounded-full bg-emerald-600';
    // 断线后重连成功 = 服务端刚恢复过。视频流与 WS 同时被服务重启打断，
    // 此刻强制让视频链从链首重跑一次（等价局部刷新），避免链走完停住后只能手动刷新。
    // 首次连接（没断过）不触发，交给 video-boot 自己起链。
    if (window.__WS_DROPPED__) {
      window.__WS_DROPPED__ = false;
      wsLog('ok', 'WS 断线重连成功 → 重新拉起视频播放链');
      try {
        var VS = window.__VS__;
        if (VS && typeof VS.poll === 'function') VS.poll(true);
        else if (window.__LIVE__ && typeof window.__LIVE__.startChain === 'function') {
          window.__LIVE__.startChain(true);
        }
      } catch (e) { wsLog('err', '重连后重拉视频链异常: ' + e); }
    }
  };
  ws.onmessage = function (ev) {
    frameCount++;
    const nowMs = Date.now();
    if (!lastFrameAt) wsLog('ok', '收到首个数据帧');
    lastFrameAt = nowMs;
    noteFrame(nowMs);          // 每帧都记一条带时间戳的事件，并立即更新心跳区
    try {
      const d = JSON.parse(ev.data);
      // 数据帧约 6Hz，原先每帧都全量 innerHTML 重建人员卡片；大屏 2Hz
      // 完全够用。节流用 trailing 保证最后一帧不丢，显示内容不变。
      window.__UI_WORK__.throttle('room+cards', 500, function () {
        renderRoom(d.room || {});
        renderCards(d.persons || []);
      });
    } catch (e) { wsLog('err', '数据帧解析失败: ' + e); }
  };
  ws.onerror = function () {
    lastErr = 'WebSocket error 事件（握手失败或传输错误）'; lastErrAt = Date.now();
    wsLog('err', 'onerror · 准备 close 触发重连');
    try { ws.close(); } catch (e) {}
  };
  ws.onclose = function (ev) {
    clearWatchdog();
    window.__WS_DROPPED__ = true;   // 供重连 onopen 判断是否要重跑视频链
    wsLog('warn', 'onclose code=' + (ev && ev.code) + ' clean=' + (ev && ev.wasClean));
    statusEl.textContent = '断线重连中…';
    statusEl.className = 'text-sm px-3 py-1 rounded-full bg-amber-600';
    scheduleReconnect();
  };
}

// ---- WS 段初始化（自启动）----
window.__INIT_PHASE__ = 'ws-init';     // 进入 WebSocket 初始化段
wsLog('info', '页面脚本执行到 WebSocket 段，开始初始化');
connect();
// 把本机状态快照交给日志总线：后台卡片可直接看到每台设备的 WS 状态 /
// 帧率 / 最近帧距今 / 连接阶段 / 原因推断，不必再让用户复制日志回传。
if (window.__CLOG__) {
  window.__CLOG__.setStatsProvider(function () {
    return {
      ws_state: ws ? (RS_NAME[ws.readyState] || String(ws.readyState)) : '未创建',
      frames: frameCount,
      last_frame_ago_s: lastFrameAt ? Math.round((Date.now() - lastFrameAt) / 1000) : null,
      frame_rate: Number(frameRate()),
      video_frames: vidFrameTotal,
      video_frame_src: vidFrameSrc,
      stage: window.__CONN_STAGE__ || '—',
      reason: computeReason().slice(0, 200),
      perf: window.__PERF__ ? window.__PERF__.snapshot() : null,
      ui_work: window.__UI_WORK__ ? window.__UI_WORK__.stats() : null
    };
  });
  window.__CLOG_ON_CFG__ = function (cfg) {
    if (!cfg.enabled) WS_LOGS.length = 0;
    else while (WS_LOGS.length > (cfg.client_max || 100)) WS_LOGS.shift();
    if (diagIsOpen()) renderDiag();
  };
  try { window.__CLOG_ON_CFG__(window.__CLOG__.cfg); } catch (e) {}
  window.__CLOG__.push('clog', 'ok', '诊断日志总线就绪 · 客户端 ' + window.__CLOG__.id);
  window.__INIT_PHASE__ = 'stats-ready';   // 日志快照/统计已挂接
}

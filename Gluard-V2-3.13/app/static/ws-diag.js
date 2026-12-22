/* ws-diag.js — 连接诊断面板渲染 + 交互（拆分自 ws.js，按功能） */
function kvPairs() {
  const now = Date.now(), st = ws ? ws.readyState : -1;
  return [
    ['状态', ws ? (RS_NAME[st] || String(st)) : '未创建'],
    ['目标', WS_URL || '—'],
    ['连接尝试', attempt + ' 次 / 重连 ' + retryCount + ' 次'],
    ['数据帧', frameCount + ' 帧' + (lastFrameAt ? '（最后 ' + Math.round((now - lastFrameAt) / 1000) + 's 前）' : '')],
    ['画面帧(视频)', vidFrameSrc === 'quality'
      ? (vidFrameTotal + ' 帧' + (vidFrameAt ? '（最后变化 ' + Math.round((now - vidFrameAt) / 1000) + 's 前）' : ''))
      : (vidFrameSrc === 'mjpeg' ? 'MJPEG 图片流（该模式无帧计数）'
        : vidFrameSrc === 'none' ? '当前无视频元素' : '该浏览器不支持画面帧计数')],
    ['本次等待', connectAt ? Math.round((now - connectAt) / 1000) + 's' : '—'],
    ['距上次事件', Math.round((now - lastEventAt) / 1000) + 's'],
    ['页面脚本', window.__APP_TAIL_OK__ ? '完整执行' : '未执行到末尾（已中断）'],
    ['客户端 ID', window.__CLOG__ ? window.__CLOG__.id : '—'],
    ['主线程卡顿', (window.__PERF__ && window.__PERF__.detail) ? window.__PERF__.detail()[0] : '—'],
    ['长任务 / 画面', (window.__PERF__ && window.__PERF__.detail)
      ? (window.__PERF__.detail()[1] + ' · ' + window.__PERF__.detail()[2]) : '—']
  ];
}
function envPairs() {
  const ua = navigator.userAgent || '';
  return [
    ['页面协议', location.protocol + (window.isSecureContext ? '（安全上下文）' : '（非安全上下文）')],
    ['host', location.host],
    ['WebSocket', typeof WebSocket],
    ['RTCPeerConnection', typeof window.RTCPeerConnection + ' / webkit ' + typeof window.webkitRTCPeerConnection],
    ['secureContext', String(window.isSecureContext)],
    ['UA', ua.length > 110 ? ua.slice(0, 110) + '…' : ua]
  ];
}
function computeReason() {
  const now = Date.now(), st = ws ? ws.readyState : -1;
  if (lastErr && now - lastErrAt < 15000) {
    return 'WebSocket 创建/握手报错：' + lastErr + '。多为浏览器安全策略或代理拦截了 Upgrade 请求。代码已做异常保护，不会因此中断页面其它功能；可点「手动重连」复测。';
  }
  if (typeof WebSocket === 'undefined') {
    return '当前浏览器未暴露 WebSocket 全局对象，实时数据通道无法建立。请用系统 Chrome/Safari 打开。';
  }
  if (!window.__APP_TAIL_OK__) {
    return '页面脚本没有执行到末尾：说明在 WebSocket 段之后发生了未捕获异常，后面的轮播/配置初始化全部没跑 —— 这正是「卡住、初始化过程都不显示」的直接原因。请查看下方事件日志与浏览器 Console。';
  }
  if (st === 0) {
    return '已发起连接但 ' + Math.round((now - connectAt) / 1000) + 's 仍处于 CONNECTING（既没有 onopen 也没有 onclose）：Upgrade 握手请求没得到响应。常见于浏览器的省流量/云加速/极速代理或网络中间设备不支持 WebSocket Upgrade，而微信 WebView 不走该代理所以正常。建议关闭浏览器的省流/云加速后重试；6s 无响应会自动 close 并触发重连。';
  }
  if (st === 1) {
    if (!lastFrameAt || now - lastFrameAt > 10000) {
      return '通道已连上（101 握手成功），但 ' + (lastFrameAt ? Math.round((now - lastFrameAt) / 1000) + 's 没有数据帧' : '还没收到任何数据帧') + '。说明握手没问题，问题在服务端未推数据（pipeline/摄像头未运行）或数据帧被中间设备丢弃。注意：绿灯只代表这条数据通道，与视频能否播放无关。';
    }
    const lastGap = FRAME_EVENTS.length ? FRAME_EVENTS[0].gap : null;
    if (lastGap && lastGap > 2000) {
      return '通道连着，但最近一帧与上帧间隔 ' + (lastGap / 1000).toFixed(1) + 's（正常应 ≤1s）：「画面很久才更新」更像服务端推送变慢 / 网络拥塞 / 该设备被节流，而不是握手问题。请对照下方「数据帧心跳」逐帧时间戳，看是不是规律性大间隔；若心跳正常而画面仍不动，再看「画面帧(视频)」是否在涨 —— 不涨就是本机解码/性能问题。';
    }
    return '通道正常：101 握手成功且持续收到数据帧（最近 ' + Math.round((now - lastFrameAt) / 1000) + 's 前）。右上角绿灯只代表实时数据通道，与视频 WebRTC / STUN / ICE 完全独立。';
  }
  if (st === 3) {
    return '连接已关闭，2 秒后自动重连（已重连 ' + retryCount + ' 次）。若一直循环，检查服务端 /ws/live 及反向代理是否正确转发 Upgrade 头。';
  }
  return '正在初始化连接…';
}
function fillKv(el, pairs) {
  if (!el) return;
  el.textContent = '';
  pairs.forEach(function (p) {
    const a = document.createElement('span'), b = document.createElement('span');
    a.textContent = p[0]; b.textContent = p[1];
    el.appendChild(a); el.appendChild(b);
  });
}
function renderDiag() {
  sampleVideoFrames();
  const C = window.__CLOG__, capN = C ? C.cap() : 100, on = C ? C.enabled() : true;
  const originEl = document.getElementById('ws-origin');
  if (originEl) {
    const st = C ? C.status() : null;
    originEl.textContent = '';
    const l1 = document.createElement('div'); l1.className = 'ws-origin-main';
    l1.textContent = '本客户端浏览器本地生成（非服务器读取）· ID ' + (C ? C.id : '—');
    const l2 = document.createElement('div'); l2.className = 'ws-origin-sub';
    l2.textContent = '采集 ' + (on ? '开启' : '已由后台关闭') + ' · 本地保留最近 ' + capN +
      ' 条 · 上报 ' + (st && st.lastPushOk ? '正常' : (st && st.pushFails ? '失败重试中' : '等待中')) +
      (st ? '（已上传 ' + st.sent + ' 条）' : '');
    originEl.appendChild(l1); originEl.appendChild(l2);
  }
  const titleEl = document.getElementById('ws-log-title');
  if (titleEl) titleEl.textContent = '事件日志（最近 ' + capN + ' 条 · 本机生成）';
  if (reasonEl) reasonEl.textContent = computeReason();
  fillKv(kvEl, kvPairs());
  fillKv(envEl, envPairs());
  renderFramePanel();          // 每秒也刷一次，保证「距今 Xs」在没新帧时仍在走
  if (logEl) {
    logEl.textContent = '';
    if (!on) {
      const li = document.createElement('li');
      const m = document.createElement('span'); m.className = 'ws-warn';
      m.textContent = '日志采集已在后台关闭；上方状态/心跳仍为本机实时数据';
      li.appendChild(m); logEl.appendChild(li);
    } else {
      WS_LOGS.slice().reverse().forEach(function (l) {   // 逆序：最新事件显示在最前面
        const li = document.createElement('li');
        const t = document.createElement('span'); t.className = 'ws-t'; t.textContent = '[' + l.t + '] ';
        const m = document.createElement('span'); m.className = 'ws-' + l.level; m.textContent = l.msg;
        li.appendChild(t); li.appendChild(m); logEl.appendChild(li);
      });
    }
    logEl.scrollTop = 0;   // 逆序后最新在顶部，固定停在顶部
  }
}
function diagIsOpen() {
  return !!(backdropEl && backdropEl.classList.contains('show'));
}
function showDiag() {
  if (!backdropEl) return;
  backdropEl.classList.add('show'); renderDiag();
  if (!diagTimer) diagTimer = setInterval(renderDiag, 1000);
}
function hideDiag() {
  if (backdropEl) backdropEl.classList.remove('show');
  if (diagTimer) { clearInterval(diagTimer); diagTimer = null; }
}
if (statusEl && backdropEl) {
  statusEl.addEventListener('click', function (e) {
    e.stopPropagation();
    if (diagIsOpen()) hideDiag(); else showDiag();
  });
  backdropEl.addEventListener('click', function (e) {
    if (e.target === backdropEl) hideDiag();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && diagIsOpen()) hideDiag();
  });
  const closeBtn = document.getElementById('ws-diag-close');
  if (closeBtn) closeBtn.addEventListener('click', function (e) {
    e.stopPropagation(); hideDiag();
  });
}
function copyDiagText() {
  const lines = ['=== 连接诊断（当前客户端本地生成，非服务器读取） ===',
    '客户端 ID: ' + (window.__CLOG__ ? window.__CLOG__.id : '—'),
    '日志来源: 本机浏览器 · 采集 ' + (window.__CLOG__ && window.__CLOG__.enabled() ? '开启' : '关闭'),
    '导出时间: ' + new Date().toLocaleString(), '', '[原因]', computeReason(), '', '[当前状态]'];
  kvPairs().forEach(function (p) { lines.push(p[0] + ': ' + p[1]); });
  lines.push('', '[运行环境]');
  envPairs().forEach(function (p) { lines.push(p[0] + ': ' + p[1]); });
  lines.push('', '[数据帧心跳]');
  lines.push('累计: ' + frameCount + ' 帧');
  lines.push('最近一帧: ' + (FRAME_EVENTS.length
    ? FRAME_EVENTS[0].t + '（距今 ' + ((Date.now() - FRAME_EVENTS[0].at) / 1000).toFixed(1) + 's）'
    : '无'));
  lines.push('近10s帧率: ' + frameRate() + ' 帧/s');
  FRAME_EVENTS.forEach(function (e) {
    lines.push('  #' + e.seq + ' [' + e.t + '] ' + (e.gap == null ? '首帧' : '+' + (e.gap / 1000).toFixed(3) + 's'));
  });
  lines.push('', '[事件日志]');
  WS_LOGS.forEach(function (l) { lines.push('[' + l.t + '] ' + l.level + ' ' + l.msg); });
  return lines.join('\n');
}
const copyBtn = document.getElementById('ws-copy');
if (copyBtn) copyBtn.addEventListener('click', function () {
  const text = copyDiagText();
  function fallback() {
    try {
      const ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.focus(); ta.select();
      const ok = document.execCommand('copy'); document.body.removeChild(ta);
      wsLog(ok ? 'ok' : 'warn', ok ? '日志已复制' : '复制被拒绝，请长按选择文本');
    } catch (e) { wsLog('err', '复制失败: ' + e); }
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(function () { wsLog('ok', '日志已复制'); }).catch(fallback);
  } else fallback();
});
const reconBtn = document.getElementById('ws-reconnect');
if (reconBtn) reconBtn.addEventListener('click', function () {
  wsLog('info', '用户点击手动重连');
  if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
  try { if (ws) { ws.onclose = null; ws.close(); } } catch (e) {}
  connect();
});

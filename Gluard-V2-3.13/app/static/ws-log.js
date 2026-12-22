/* ws-log.js — WebSocket 状态 + 日志 + 数据帧心跳 + 画面帧采样（拆分自 ws.js，classic script 共享全局作用域，按功能拆分） */
const statusEl = document.getElementById('status');

const WS_LOGS = [];
// WS 是否发生过断线（本次页面生命周期内）。onclose 置位，重连 onopen 时消费：
// 服务端重启会同时打断 WS 与视频流，重连成功即代表服务端已恢复 → 让视频链重跑一次。
window.__WS_DROPPED__ = false;
let ws = null, WS_URL = '', connectAt = 0, attempt = 0, retryCount = 0;
let frameCount = 0, lastFrameAt = 0, lastEventAt = Date.now();
let lastErr = '', lastErrAt = 0, reconnectTimer = null, connWatchdog = null;
let diagTimer = null;
// 数据帧心跳：只保留最近 12 条事件 + 近 10s 时间戳，面板关闭时零 DOM / 零定时器
const FRAME_EVENTS = [], FRAME_EVENT_MAX = 12, FRAME_TS = [];
let frameLastAtMs = 0;
let vidFrameTotal = 0, vidFrameAt = 0, vidFrameSrc = 'none';

const backdropEl = document.getElementById('ws-backdrop');
const reasonEl = document.getElementById('ws-reason');
const kvEl = document.getElementById('ws-kv');
const envEl = document.getElementById('ws-env');
const logEl = document.getElementById('ws-log');

function wsNow() {
  const d = new Date(), z = function (n, w) { return ('000' + n).slice(-w); };
  return z(d.getHours(), 2) + ':' + z(d.getMinutes(), 2) + ':' + z(d.getSeconds(), 2) + '.' + z(d.getMilliseconds(), 3);
}
function wsLog(level, msg) {
  const C = window.__CLOG__;
  if (C && C.enabled()) {
    const t = wsNow();
    WS_LOGS.push({ t: t, level: level, msg: msg });
    const max = C.cap();                       // 后台可配，默认 100
    while (WS_LOGS.length > max) WS_LOGS.shift();
    C.push('ws', level, msg, t);              // 同时进入上报队列
  }
  lastEventAt = Date.now();
  if (diagIsOpen()) renderDiag();
}
const RS_NAME = { 0: 'CONNECTING', 1: 'OPEN', 2: 'CLOSING', 3: 'CLOSED' };

// ---- 每收到一个 WS 数据帧就记一条事件（毫秒时间戳 + 与上帧间隔），并立即刷新面板 ----
function noteFrame(nowMs) {
  const gap = frameLastAtMs ? (nowMs - frameLastAtMs) : null;
  frameLastAtMs = nowMs;
  FRAME_EVENTS.unshift({ seq: frameCount, t: wsNow(), at: nowMs, gap: gap });
  if (FRAME_EVENTS.length > FRAME_EVENT_MAX) FRAME_EVENTS.pop();
  FRAME_TS.push(nowMs);
  while (FRAME_TS.length && nowMs - FRAME_TS[0] > 10000) FRAME_TS.shift();
  while (FRAME_TS.length > 300) FRAME_TS.shift();
  // 逐帧事件不上报（避免洪流），但异常大间隔要留证据到服务器，便于定位「画面很久才更新」
  if (gap != null && gap > 3000 && window.__CLOG__) {
    window.__CLOG__.push('frame', 'warn', '数据帧间隔 ' + (gap / 1000).toFixed(2) +
      's（累计 ' + frameCount + ' 帧）');
  }
  if (diagIsOpen()) { renderFramePanel(); framePulse(); }   // 有帧就更新一次，不等 1s 定时器
}
function frameRate() {
  const now = Date.now();
  while (FRAME_TS.length && now - FRAME_TS[0] > 10000) FRAME_TS.shift();
  return (FRAME_TS.length / 10).toFixed(1);
}
function framePulse() {
  const el = document.getElementById('ws-pulse');
  if (!el) return;
  el.classList.remove('beat');
  void el.offsetWidth;        // 强制重排以重启动画（仅面板打开时、≤10Hz）
  el.classList.add('beat');
}
function renderFramePanel() {
  const now = Date.now();
  const lastEl = document.getElementById('ws-frame-last');
  const metaEl = document.getElementById('ws-frame-meta');
  const listEl = document.getElementById('ws-frame-list');
  const pulseEl = document.getElementById('ws-pulse');
  const last = FRAME_EVENTS.length ? FRAME_EVENTS[0] : null;
  const ago = last ? Math.max(0, now - last.at) : 0;   // 系统时间回跳时不显示负数
  if (lastEl) {
    lastEl.textContent = last ? ('最近一帧  ' + last.t) : '— 尚未收到任何数据帧 —';
    lastEl.style.color = (!last || ago > 10000) ? '#f87171' : (ago > 3000 ? '#fbbf24' : '#7dd3fc');
  }
  if (metaEl) {
    const gapTxt = last && last.gap != null ? (last.gap / 1000).toFixed(3) + 's' : '—';
    metaEl.textContent = '距今 ' + (last ? (ago / 1000).toFixed(1) : '—') + 's · 与上帧间隔 ' + gapTxt +
      ' · 累计 ' + frameCount + ' 帧 · 近10s ' + frameRate() + ' 帧/s';
  }
  if (pulseEl) pulseEl.classList.toggle('stale', !last || ago > 10000);
  if (listEl) {
    listEl.textContent = '';
    FRAME_EVENTS.slice(0, 8).forEach(function (e) {
      const row = document.createElement('div'); row.className = 'ws-frame-row';
      const a = document.createElement('span'); a.textContent = '#' + e.seq + '  ' + e.t;
      const b = document.createElement('span'); b.className = 'fg';
      if (e.gap == null) b.textContent = '首帧';
      else {
        b.textContent = '+' + (e.gap / 1000).toFixed(3) + 's';
        if (e.gap > 3000) b.className = 'fg very-slow';
        else if (e.gap > 1000) b.className = 'fg slow';
      }
      row.appendChild(a); row.appendChild(b); listEl.appendChild(row);
    });
  }
}
// 只读采样 <video> 已解码/呈现的帧数：用来区分「没帧来」与「帧来了但画面不动」
function sampleVideoFrames() {
  try {
    const v = document.querySelector('#videoBox video');
    if (!v) {
      vidFrameSrc = document.querySelector('#videoBox img') ? 'mjpeg' : 'none';
      return;
    }
    if (typeof v.getVideoPlaybackQuality === 'function') {
      const total = v.getVideoPlaybackQuality().totalVideoFrames || 0;
      if (total !== vidFrameTotal) { vidFrameTotal = total; vidFrameAt = Date.now(); }
      vidFrameSrc = 'quality';
    } else vidFrameSrc = 'unsupported';
  } catch (e) { vidFrameSrc = 'error'; }
}

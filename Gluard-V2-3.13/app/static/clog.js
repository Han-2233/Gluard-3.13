/* =====================================================================
 * clog.js — 诊断基础设施（必须排在最前，defer 顺序第一）
 *   · installGlobalErrorCapture：捕获 window.onerror / unhandledrejection，
 *     把真实报错打到 #status（大屏可见）与诊断日志总线（后台可见）。
 *   · window.__CLOG__：客户端诊断日志总线，本地生成、批量上报服务器。
 * 该文件必须早于任何业务脚本加载，才能第一时间暴露崩溃。
 * ===================================================================== */

/* ---- 全局错误捕获（最先安装，第一时间暴露任何崩溃，便于排障）----
   以往任何浏览器上的脚本异常都会被静默吞掉，后台只看到一个
   script_ok:false，无法定位真因。这里把 window.onerror / unhandledrejection
   统一收集，打到 #status（大屏可见）与诊断日志总线（后台可见）。 */
(function installGlobalErrorCapture() {
  var captured = [];
  function phase() { return window.__INIT_PHASE__ || 'unknown'; }
  function report(kind, msg, detail) {
    try {
      var line = '[全局' + kind + '] ' + (msg || '');
      if (detail) line += ' | ' + detail;
      line += ' | 阶段=' + phase()
            + ' | UA=' + (navigator.userAgent || '').slice(0, 140);
      if (window.__CLOG__) window.__CLOG__.push('crash', 'err', line);
      try {
        var s = document.getElementById('status');
        if (s) {
          s.textContent = '⚠ 脚本错误: ' + String(msg).slice(0, 72);
          s.style.color = '#f87171';
          s.title = line;
        }
      } catch (e2) {}
      captured.push(line);
    } catch (e) {}
  }
  window.addEventListener('error', function (ev) {
    // 资源加载失败（script/img/link）在捕获阶段触发，target 非 window
    if (ev && ev.target && ev.target !== window && (ev.target.src || ev.target.href)) {
      report('res-error',
        '资源加载失败: ' + (ev.target.tagName || '') + ' ' + (ev.target.src || ev.target.href || ''), '');
      return;
    }
    var m = (ev && (ev.message || (ev.error && ev.error.message))) || 'unknown error';
    var loc = (ev && ev.filename ? ev.filename : '') + ':'
            + (ev && ev.lineno != null ? ev.lineno : '?') + ':'
            + (ev && ev.colno != null ? ev.colno : '?');
    var stack = ev && ev.error && ev.error.stack ? String(ev.error.stack).slice(0, 500) : '';
    report('error', m, loc + (stack ? (' | ' + stack) : ''));
  }, true);
  window.addEventListener('unhandledrejection', function (ev) {
    var r = ev && ev.reason;
    var m = (r && (r.message || r.reason)) ? (r.message || r.reason) : String(r);
    var stack = r && r.stack ? String(r.stack).slice(0, 500) : '';
    report('unhandledrejection', m, stack || '');
  });
  window.__GLOBAL_ERRORS__ = captured;
  window.__INIT_PHASE__ = 'boot';
})();

/* ===== 客户端诊断日志总线（独立脚本，先于主脚本执行）=====
   日志 100% 由【当前这个浏览器】本地生成；这里只负责按后台配置暂存、
   裁剪并批量上报到服务器。主脚本即使中途异常，本脚本仍可上报线索。     */
window.__CLOG__ = (function () {
  var CFG = { enabled: true, client_max: 100, push_interval_ms: 5000, build: '' };
  var ID = '';
  try {
    ID = localStorage.getItem('gluard_client_id') || '';
    if (!ID) {
      ID = 'c-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
      localStorage.setItem('gluard_client_id', ID);
    }
  } catch (e) { ID = 'c-tmp-' + Math.random().toString(36).slice(2, 10); }
  var QUEUE = [], statsProvider = null;
  var lastPushOk = false, lastPushAt = 0, pushFails = 0, sent = 0;

  function nowStr() {
    var d = new Date(), z = function (n, w) { return ('000' + n).slice(-w); };
    return z(d.getHours(),2)+':'+z(d.getMinutes(),2)+':'+z(d.getSeconds(),2)+'.'+z(d.getMilliseconds(),3);
  }
  function enabled() { return !!CFG.enabled; }
  function cap() { return Math.max(20, Math.min(1000, CFG.client_max || 100)); }
  function push(source, level, msg, t) {
    if (!CFG.enabled || !msg) return;
    QUEUE.push({ t: t || nowStr(), level: String(level || 'info').slice(0, 20),
                 source: String(source || 'app').slice(0, 20),
                 msg: String(msg).slice(0, 500) });
    while (QUEUE.length > cap() * 2) QUEUE.shift();   // 断网时最多缓存两轮
    if (QUEUE.length >= cap()) flush(false);          // 攒够一批立即上报
  }
  function currentStats() {
    var st = {};
    try { if (statsProvider) st = statsProvider() || {}; } catch (e) {}
    st.client_id = ID;
    st.build = window.__BUILD || CFG.build || '';
    st.script_ok = !!window.__APP_TAIL_OK__;
    st.queued = QUEUE.length;
    return st;
  }
  function payload(logs) {
    return JSON.stringify({ client_id: ID, build: window.__BUILD || CFG.build || '',
      ua: navigator.userAgent || '', logs: logs, stats: currentStats() });
  }
  function flush(useBeacon) {
    if (!CFG.enabled) return;
    var logs = QUEUE.splice(0, 100), body = payload(logs);
    if (useBeacon && navigator.sendBeacon) {
      try { navigator.sendBeacon('/api/client-log/push',
              new Blob([body], { type: 'application/json' })); } catch (e) {}
      return;
    }
    fetch('/api/client-log/push', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: body, keepalive: true, cache: 'no-store'
    }).then(function (r) { return r.json(); }).then(function (d) {
      lastPushOk = !!(d && d.ok); lastPushAt = Date.now(); sent += logs.length; pushFails = 0;
      if (d && d.client_max) CFG.client_max = d.client_max;
      if (d && d.disabled) CFG.enabled = false;
      // push 响应顺路带回截图指令（与 /poll 双通道，__SHOT__ 内部按 id 去重）
      if (d && d.commands && window.__SHOT__) {
        try { window.__SHOT__.handle(d.commands); } catch (e) {}
      }
    }).catch(function () {
      lastPushOk = false; pushFails++;
      QUEUE = logs.concat(QUEUE);                       // 失败放回队首，下次重试
      while (QUEUE.length > cap() * 2) QUEUE.shift();
    });
  }
  function pullConfig() {
    fetch('/api/client-log/config', { cache: 'no-store' })
      .then(function (r) { return r.json(); }).then(function (d) {
        if (!d || !d.ok) return;
        var wasOn = CFG.enabled;
        CFG.enabled = !!d.enabled;
        CFG.client_max = d.client_max || 100;
        CFG.push_interval_ms = d.push_interval_ms || 5000;
        CFG.build = d.build || '';
        if (!CFG.enabled) QUEUE.length = 0;
        if (window.__CLOG_ON_CFG__) { try { window.__CLOG_ON_CFG__(CFG); } catch (e) {} }
        if (!wasOn && CFG.enabled) push('clog', 'ok', '后台已重新开启日志采集');
      }).catch(function () {});
  }
  pullConfig();
  setInterval(pullConfig, 30000);
  (function tick() {
    try { flush(false); } catch (e) {}
    setTimeout(tick, Math.max(2000, CFG.push_interval_ms || 5000));
  })();
  window.addEventListener('pagehide', function () { flush(true); });
  window.addEventListener('beforeunload', function () { flush(true); });
  return {
    id: ID, cfg: CFG, enabled: enabled, cap: cap, push: push, flush: flush,
    setStatsProvider: function (fn) { statsProvider = fn; },
    status: function () { return { lastPushOk: lastPushOk, lastPushAt: lastPushAt,
      pushFails: pushFails, sent: sent, queued: QUEUE.length }; },
    nowStr: nowStr
  };
})();

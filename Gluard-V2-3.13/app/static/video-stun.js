/* video-stun.js — STUN探测+环境诊断过程 (按过程拆分自 video.js，共享 window.__VS__) */
window.__VS__ = window.__VS__ || {};
(function (V) {

  // ---- 单个 STUN 探测：返回 {ok, ms, err}。err: 'timeout' | 'no-srflx' | 'no-webrtc' | 其它字符串 ----
V.probeOneStun = function(url) {
    return new Promise(function (resolve) {
      if (!V.RTC) { resolve({ ok: false, ms: 0, err: 'no-webrtc' }); return; }
      const t0 = performance.now();
      try {
        const tp = new V.RTC({ iceServers: [{ urls: url }] });
        tp.createDataChannel('p');
        let done = false;
        const fin = function (ok, err) {
          if (done) return; done = true;
          try { tp.close(); } catch (x) {}
          resolve({ ok: ok, ms: Math.round(performance.now() - t0), err: err || null });
        };
        tp.onicecandidate = function (e) {
          if (!e.candidate) { fin(false, 'no-srflx'); return; }
          if (e.candidate.candidate.indexOf('typ srflx') >= 0) fin(true);
        };
        tp.createOffer().then(function (o) { return tp.setLocalDescription(o); })
          .catch(function (err) { fin(false, String(err)); });
        setTimeout(function () { fin(false, 'timeout'); }, 3000);
      } catch (e) { resolve({ ok: false, ms: Math.round(performance.now() - t0), err: String(e) }); }
    });
  }

  // ---- 实时 STUN 监控面板：持续刷新每个 STUN 的连通性/响应时间，让用户看清真相（不再一次性刷掉） ----
  V.stunMonitorEl = document.getElementById('stun-monitor');
  V.stunMonitorServers = [];
V.refreshStunMonitor = async function() {
    if (!V.stunMonitorEl) return;
    try {
      const r = await fetch('/api/webrtc/stun', { cache: 'no-store' });
      const sd = await r.json();
      if (sd && sd.ok && sd.servers) V.stunMonitorServers = sd.servers.map(function (s) { return s.urls; });
    } catch (e) {}
    if (!V.WEBRTC_OK) {
      V.stunMonitorEl.innerHTML = '<span class="stun-chip stun-bad">浏览器不支持 WebRTC</span>';
      return;
    }
    if (!V.stunMonitorServers.length) { V.stunMonitorEl.innerHTML = ''; return; }
    const results = await Promise.all(V.stunMonitorServers.map(async function (u) {
      const res = await V.probeOneStun(u); return { url: u, res: res };
    }));
    V.stunMonitorEl.innerHTML = results.map(function (r) {
      const tag = r.url.replace('stun:', '');
      const ok = r.res.ok;
      const txt = ok ? ('✓' + r.res.ms + 'ms')
        : (r.res.err === 'timeout' ? '✗超时' : (r.res.err === 'no-srflx' ? '✗无反射' : '✗'));
      return '<span class="stun-chip ' + (ok ? 'stun-ok' : 'stun-bad') + '">' + tag + ' ' + txt + '</span>';
    }).join('');
  }

  // ---- 环境能力诊断：连通 STUN 之前先检测，便于看清"为什么连不上" ----
V.diagnoseEnv = function() {
    const info = {
      ua: navigator.userAgent || '?',
      secure: window.isSecureContext,
      RTCPeerConnection: typeof window.RTCPeerConnection,
      webkitRTCPeerConnection: typeof window.webkitRTCPeerConnection,
      mozRTCPeerConnection: typeof window.mozRTCPeerConnection,
      mediaDevices: !!navigator.mediaDevices
    };
    console.warn('[env]', JSON.stringify(info));
    return info;
  }
V.renderEnvDiag = function(info) {
    if (!V.stunMonitorEl) return;
    V.stunMonitorEl.innerHTML =
      '<div class="stun-label">初始化环境检测</div>' +
      '<span class="stun-chip stun-bad">RTCPeerConnection: ' + info.RTCPeerConnection + '</span>' +
      '<span class="stun-chip stun-bad">webkit: ' + info.webkitRTCPeerConnection + '</span>' +
      '<span class="stun-chip stun-bad">secure: ' + info.secure + '</span>';
  }
  // 实时 STUN 监控：仅在"连通 STUN"阶段轮询，视频播放后停止（避免后台空转）
  V.stunMonitorInterval = null;
V.startStunMonitor = function() {
    if (V.stunMonitorInterval) clearInterval(V.stunMonitorInterval);
    V.refreshStunMonitor();
    V.stunMonitorInterval = setInterval(V.refreshStunMonitor, 10000);
  }
V.stopStunMonitor = function() {
    if (V.stunMonitorInterval) { clearInterval(V.stunMonitorInterval); V.stunMonitorInterval = null; }
    if (V.stunMonitorEl) V.stunMonitorEl.innerHTML = '';
  }

  // 客户端侧逐 STUN 响应时间探测：复用 probeOneStun，结果打印到控制台与遮罩日志（区分 超时/异常/无反射）
V.probeStunLatency = function(servers) {
    if (!servers || !servers.length) return;
    console.log('[STUN] 开始探测 ' + servers.length + ' 个 STUN 响应时间（客户端视角）');
    servers.forEach(async function (s) {
      const url = s.urls || '';
      if (url.indexOf('stun:') !== 0) return; // 仅测 STUN（TURN 不含 srflx 概念）
      const res = await V.probeOneStun(url);
      const tag = url.replace('stun:', '');
      let label;
      if (res.ok) label = '✓ ' + tag + ' ' + res.ms + 'ms';
      else if (res.err === 'timeout') label = '✗ ' + tag + ' 超时';
      else if (res.err === 'no-srflx') label = '✗ ' + tag + ' 无反射地址';
      else label = '✗ ' + tag + ' 异常';
      console.log('[STUN] ' + url + (res.ok ? ' ✓ ' + res.ms + 'ms' : ' ✗ ' + (res.err || '失败')));
      V.connLogLine(label);
    });
  }
})(window.__VS__);

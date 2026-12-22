/* webrtc-test.js — 独立 WebRTC 能力探测 · 核心（UI / 上报 / 环境 / 流程调度）
   网络探测部分见 webrtc-test-net.js；两文件通过 window.__WT__ 共享，各自保持小体积，
   避免被小米云加速代理过度压缩而改写（测试页自身的可信度依赖脚本完整）。 */
(function () {
  'use strict';
  var W = window.__WT__ = window.__WT__ || {};
  W.LOADED = true;                       // 文件头标记

  var $ = function (id) { return document.getElementById(id); };
  var out = $('wt-out'), stepsEl = $('wt-steps'), boot = $('wt-boot'), verdict = $('wt-verdict');
  var LINES = [];
  var TAG = 'wan';
  try {
    var mt = /[?&]tag=([A-Za-z0-9_-]{1,16})/.exec(location.search);
    if (mt) TAG = mt[1];
  } catch (e) {}
  var CID = 'wt-' + TAG + '-';
  try {
    var saved = localStorage.getItem('gluard_wt_id');
    if (!saved) {
      saved = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      localStorage.setItem('gluard_wt_id', saved);
    }
    CID += saved;
  } catch (e) { CID += Math.random().toString(36).slice(2, 10); }
  W.TAG = TAG; W.CID = CID; W.$ = $;

  function nowStr() {
    var d = new Date(), z = function (n) { return ('0' + n).slice(-2); };
    return z(d.getHours()) + ':' + z(d.getMinutes()) + ':' + z(d.getSeconds());
  }
  function line(s) {
    LINES.push(s);
    if (out) { out.value = LINES.join('\n'); out.scrollTop = out.scrollHeight; }
  }
  function setVerdict(text, cls) {
    if (!verdict) return;
    verdict.textContent = text;
    verdict.className = 'verdict' + (cls ? ' ' + cls : '');
  }
  function push(level, msg) {
    var body = JSON.stringify({
      client_id: CID, build: 'webrtc-test-v1', ua: navigator.userAgent,
      logs: [{ t: nowStr(), level: level, source: 'wt',
               msg: '[' + TAG + '] ' + String(msg).slice(0, 460) }],
      stats: { stage: 'probe', script_ok: !!W.TAIL_OK, tag: TAG, cid: CID }
    });
    try {
      fetch('/api/client-log/push', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: body, keepalive: true, cache: 'no-store'
      }).catch(function () {});
    } catch (e) {}
  }
  function step(n, name, ok, detail) {
    var cls = ok === null ? 'run' : (ok ? 'ok' : 'bad');
    var mark = ok === null ? '…' : (ok ? '✓' : '✗');
    if (stepsEl) {
      var div = document.createElement('div');
      div.className = 'step ' + cls;
      div.innerHTML = '<div class="sh"><b>步骤 ' + n + ' · ' + name + '</b><span>' + mark + '</span></div><pre></pre>';
      div.querySelector('pre').textContent = String(detail);
      stepsEl.appendChild(div);
    }
    var txt = 'STEP ' + n + ' [' + name + '] ' + mark + ' :: ' +
              String(detail).replace(/\s+/g, ' ').slice(0, 400);
    line(txt);
    push(ok === false ? 'fail' : (ok === true ? 'ok' : 'info'), txt);
  }
  function getRTC() {
    return window.RTCPeerConnection || window.webkitRTCPeerConnection ||
           window.mozRTCPeerConnection || null;
  }
  function withTimeout(p, ms, label) {
    return Promise.race([
      p,
      new Promise(function (_, rej) {
        setTimeout(function () { rej(new Error(label + ' timeout')); }, ms);
      })
    ]);
  }
  function envInfo() {
    var found = [];
    try {
      Object.getOwnPropertyNames(window).forEach(function (k) {
        if (/rtc|peer|mediastream/i.test(k)) found.push(k);
      });
    } catch (e) { found.push('getOwnPropertyNames失败:' + e); }
    return {
      href: location.href,
      secure: String(window.isSecureContext),
      inIframe: String(window.top !== window.self),
      ua: navigator.userAgent,
      rtcNames: found.sort().join(', ') || '(无)',
      tpRTC: typeof window.RTCPeerConnection,
      tpWebkit: typeof window.webkitRTCPeerConnection,
      tpMoz: typeof window.mozRTCPeerConnection,
      mediaDevices: typeof navigator.mediaDevices,
      gum: (navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia) || 'n/a'
    };
  }
  function reportMjpeg(mj) {
    W.step(4, 'MJPEG 兜底可行性 (/video/stream)', mj.frames > 0,
      '3.5s 采样: bytes=' + mj.bytes + ' | JPEG帧=' + mj.frames +
      ' | 首帧=' + mj.firstAt + 'ms | 结束=' + mj.reason + ' | 耗时=' + mj.ms + 'ms\n' +
      '(0 帧 = 当前 backend=webrtc，服务端未编码 JPEG，兜底需后端配合)');
    W.line('=== 自动测试完成 ===');
    W.line('若步骤 2/3 通过，可点「连接真实视频」做端到端验证。');
  }

  function run() {
    LINES.length = 0;
    if (stepsEl) stepsEl.innerHTML = '';
    if (boot) boot.style.display = 'none';
    var e = envInfo();
    W.line('=== WebRTC 能力探测 v1 ===');
    W.line('时间=' + new Date().toLocaleString() + '  tag=' + TAG + '  cid=' + CID);

    W.step(0, '页面环境与脚本完整性', true,
      'href=' + e.href + '\nsecure=' + e.secure + ' | 被嵌 iframe=' + e.inIframe +
      '\nUA=' + e.ua +
      '\n脚本标记 core=' + !!W.LOADED + ' net=' + !!W.NET_OK + ' tail=' + !!W.TAIL_OK +
      '\n（三项全 true = 两份测试脚本完整执行到文件末尾，未被代理截断）');

    var hasRTC = (e.tpRTC === 'function' || e.tpWebkit === 'function' || e.tpMoz === 'function');
    W.step(1, '全局 WebRTC API 清单', hasRTC,
      'typeof RTCPeerConnection=' + e.tpRTC + ' | webkit=' + e.tpWebkit + ' | moz=' + e.tpMoz +
      '\nmediaDevices=' + e.mediaDevices + ' | getUserMedia=' + e.gum +
      '\nwindow 上含 rtc/peer/mediastream 的属性: ' + e.rtcNames);

    var RTC = getRTC();
    if (!RTC) {
      W.setVerdict('❌ 此浏览器/访问链路确实没有暴露 RTCPeerConnection（typeof=' + e.tpRTC + '）', 'bad');
      W.push('fail', 'CONCLUSION: NO_WEBRTC | typeof=' + e.tpRTC + ' | rtcNames=' + e.rtcNames);
      W.step(2, '构造 PeerConnection', false, '三个构造器均不可用 → 跳过步骤 2 / 3 / 5');
      W.probeMjpeg().then(function (mj) {
        reportMjpeg(mj);
        W.push('ok', 'AUTO DONE | rtc=false | mjpeg_frames=' + mj.frames);
      });
      return;
    }

    W.setVerdict('✅ 已暴露 RTCPeerConnection，可继续点「连接真实视频」', 'ok');
    W.push('ok', 'CONCLUSION: RTC_AVAILABLE | typeof=' + e.tpRTC);
    var pc2;
    try {
      pc2 = new RTC({ iceServers: [] });
      W.step(2, '构造 PeerConnection', true,
        'new 成功 | iceGatheringState=' + pc2.iceGatheringState +
        ' | connectionState=' + pc2.connectionState +
        ' | signalingState=' + pc2.signalingState);
      pc2.close();
    } catch (err2) {
      W.step(2, '构造 PeerConnection', false, 'new 抛异常: ' + err2);
    }
    W.localGather(RTC).then(function (res) {
      var host = res.cands.some(function (c) { return c.indexOf('typ host') >= 0; });
      var mdns = res.cands.some(function (c) { return c.indexOf('.local') >= 0; });
      W.step(3, '本地 ICE 收集（不连服务器）', res.ok,
        'reason=' + res.reason + ' | 候选数=' + res.cands.length +
        ' | 含 host=' + host + ' | 含 .local=' + mdns +
        '\n' + (res.cands.slice(0, 3).join('\n') || '(无候选)'));
      return W.probeMjpeg();
    }).then(function (mj) {
      reportMjpeg(mj);
      W.push('ok', 'AUTO DONE | rtc=true | mjpeg_frames=' + mj.frames);
    });
  }

  function bind() {
    var b = W.$('wt-btn-real');
    if (b) b.onclick = function () { W.realOffer(); };
    b = W.$('wt-btn-again');
    if (b) b.onclick = function () { W.run(); };
    b = W.$('wt-btn-copy');
    if (b) b.onclick = function () {
      if (!out) return;
      try {
        out.focus(); out.select(); out.setSelectionRange(0, 999999);
        document.execCommand('copy');
        b.textContent = '已复制 ✓';
      } catch (e) { b.textContent = '请长按手动复制'; }
    };
  }

  W.line = line; W.push = push; W.step = step; W.setVerdict = setVerdict;
  W.withTimeout = withTimeout; W.reportMjpeg = reportMjpeg;
  W.run = run; W.bind = bind;
  W.READY = true;
})();

/* webrtc-test-net.js — 独立 WebRTC 能力探测 · 网络过程（按功能拆分，独立于 webrtc-test.js）
   步骤 3 本地 ICE 收集 / 步骤 4 MJPEG 采样 / 步骤 5 真实 offer。共享 window.__WT__。 */
(function () {
  'use strict';
  var W = window.__WT__ || {};
  W.NET_LOADED = true;                  // 文件头标记

  /* ---- 步骤 3：纯本地 ICE 收集（不连服务器） ---- */
  W.localGather = function (RTC) {
    return new Promise(function (resolve) {
      var pc, cands = [], done = false;
      try {
        pc = new RTC({ iceServers: [] });
        pc.createDataChannel('t');
        pc.onicecandidate = function (ev) {
          if (ev.candidate) cands.push(ev.candidate.candidate);
          else fin('gather-complete');
        };
        pc.createOffer().then(function (o) { return pc.setLocalDescription(o); })
          .catch(function (err) { fin('offer-err:' + err); });
      } catch (e) {
        resolve({ ok: false, cands: [], reason: 'construct-err:' + e });
        return;
      }
      var timer = setTimeout(function () { fin('timeout'); }, 3500);
      function fin(reason) {
        if (done) return;
        done = true; clearTimeout(timer);
        try { pc.close(); } catch (x) {}
        resolve({ ok: cands.length > 0, cands: cands, reason: reason });
      }
    });
  };

  /* ---- 步骤 4：MJPEG 兜底可行性（3.5s 采样 /video/stream） ---- */
  W.probeMjpeg = function () {
    return new Promise(function (resolve) {
      var t0 = performance.now(), bytes = 0, frames = 0, firstAt = 0;
      var done = false, ctrl = null;
      try { ctrl = new AbortController(); } catch (e) {}
      var opt = { cache: 'no-store' };
      if (ctrl) opt.signal = ctrl.signal;
      var timer = setTimeout(function () {
        try { if (ctrl) ctrl.abort(); } catch (e) {}
        fin('3.5s采样结束');
      }, 3500);
      function fin(reason) {
        if (done) return;
        done = true; clearTimeout(timer);
        resolve({ bytes: bytes, frames: frames, firstAt: firstAt,
                  ms: Math.round(performance.now() - t0), reason: reason });
      }
      fetch('/video/stream?wt=' + Date.now(), opt).then(function (r) {
        if (!r.body || !r.body.getReader) { fin('无可读流 status=' + r.status); return; }
        var reader = r.body.getReader();
        function pump() {
          reader.read().then(function (x) {
            if (x.done) { fin('stream-end'); return; }
            if (x.value && x.value.length) {
              bytes += x.value.length;
              for (var i = 0; i < x.value.length - 1; i++) {
                if (x.value[i] === 0xFF && x.value[i + 1] === 0xD8) frames++;
              }
              if (!firstAt && frames > 0) firstAt = Math.round(performance.now() - t0);
            }
            pump();
          }).catch(function (e) { fin('read-err:' + (e && e.name ? e.name : e)); });
        }
        pump();
      }).catch(function (e) { fin('fetch-err:' + (e && e.name ? e.name : e)); });
    });
  };

  /* ---- 步骤 5（手动按钮）：真实连一次服务器 offer ---- */
  function waitGather(pc, ms) {
    if (pc.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise(function (res) {
      var done = false;
      function onst() { if (pc.iceGatheringState === 'complete') fin(); }
      function fin() {
        if (done) return;
        done = true;
        try { pc.removeEventListener('icegatheringstatechange', onst); } catch (e) {}
        res();
      }
      pc.addEventListener('icegatheringstatechange', onst);
      setTimeout(fin, ms);
    });
  }
  W.realOffer = function () {
    var RTC = window.RTCPeerConnection || window.webkitRTCPeerConnection ||
              window.mozRTCPeerConnection || null;
    if (!RTC) { W.step(5, '连接真实视频', false, '无 RTCPeerConnection，无法执行'); return; }
    W.step(5, '连接真实视频', null, '开始：创建 offer → POST /api/webrtc/offer → 等 ICE/首帧（最多约 8s）');
    var pc, v = W.$('wt-video'), t0 = performance.now();
    var stateLog = [], tracks = 0, frames = -1;
    try {
      pc = new RTC({ iceServers: [] });
      pc.addTransceiver('video', { direction: 'recvonly' });
      pc.ontrack = function (e) {
        tracks++;
        try {
          if (!v.srcObject) v.srcObject = new MediaStream();
          v.srcObject.addTrack(e.track);
          var pr = v.play();
          if (pr && pr.catch) pr.catch(function () {});
        } catch (x) {}
      };
      pc.addEventListener('iceconnectionstatechange', function () {
        stateLog.push('ice:' + pc.iceConnectionState);
      });
      pc.addEventListener('connectionstatechange', function () {
        stateLog.push('conn:' + pc.connectionState);
      });
    } catch (e) {
      W.step(5, '连接真实视频', false, '构造失败: ' + e);
      return;
    }
    (async function () {
      try {
        var offer = await pc.createOffer();
        await pc.setLocalDescription(offer);
        await waitGather(pc, 3000);
        var r = await W.withTimeout(fetch('/api/webrtc/offer', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sdp: pc.localDescription.sdp, peer_id: W.CID })
        }), 10000, 'offer');
        var d = await r.json();
        if (!d.ok) throw new Error(d.msg || ('HTTP ' + r.status));
        await pc.setRemoteDescription({ type: 'answer', sdp: d.sdp });
        await new Promise(function (res) { setTimeout(res, 5000); });
        try {
          var q = v.getVideoPlaybackQuality && v.getVideoPlaybackQuality();
          frames = q ? (q.totalVideoFrames || 0) : -1;
        } catch (x) { frames = -2; }
        var ok = tracks > 0 && frames > 0;
        W.step(5, '连接真实视频', ok,
          'answer=OK | ontrack=' + tracks + ' | totalVideoFrames=' + frames +
          ' | iceConnectionState=' + pc.iceConnectionState +
          ' | connectionState=' + pc.connectionState +
          ' | 状态轨迹=' + stateLog.join(',') +
          ' | 耗时=' + Math.round(performance.now() - t0) + 'ms');
      } catch (e) {
        W.step(5, '连接真实视频', false,
          '异常: ' + (e && e.message ? e.message : e) + ' | 状态轨迹=' + stateLog.join(','));
      } finally {
        try { pc.close(); } catch (x) {}
        try {
          fetch('/api/webrtc/hangup', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ peer_id: W.CID })
          }).catch(function () {});
        } catch (x) {}
      }
    })();
  };

  W.NET_OK = true;                      // 文件尾标记：证明整份网络脚本未被截断
  W.TAIL_OK = true;
  W.bind();
  W.run();
})();

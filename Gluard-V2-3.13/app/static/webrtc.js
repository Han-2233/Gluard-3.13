/* webrtc.js — 视频模块②：startWebRTC + waitGather（WebRTC 握手/ICE/四阶段检查点核心流程）。 */
window.__VS__ = window.__VS__ || {};
(function (V) {
V.waitGather = function(p) {
    if (p.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise(function (res) {
      function onstate() {
        if (p.iceGatheringState === 'complete') {
          p.removeEventListener('icegatheringstatechange', onstate);
          res();
        }
      }
      p.addEventListener('icegatheringstatechange', onstate);
      setTimeout(res, 3000); // 兜底，避免个别浏览器卡在 gathering
    });
  }
V.startWebRTC = async function(videoEl) {
    V.gen++;                          // 作废旧 V.pc 的全部异步回调
    const myGen = V.gen;
    // 重连（元素已有流）时换一个全新 <video>：既避免 ended 轨道累积，
    // 也绕开低端 WebView "srcObject 置空后不再加载" 的黑屏坑。
    // 首次连接 srcObject 为空，不替换，保持原有可出首帧的行为。
    if (videoEl && videoEl.srcObject) videoEl = V.replaceVideoEl(videoEl);
    V.resetConnStage();
    if (V.watchdogTimer) { clearTimeout(V.watchdogTimer); V.watchdogTimer = null; }
    if (V.mediaWatchTimer) { clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null; }
    if (V.pc) { try { V.pc.close(); } catch (e) {} V.pc = null; }
    V.currentVideoEl = videoEl;
    if (V.connOverlay) V.connOverlay.classList.remove('is-error');
    V.showConnOverlay();
    // 阶段0：初始化环境检测（先于 STUN 执行，能看清卡在哪一步）
    V.setConnStage('init', '正在连接视频…', '初始化环境检测…', 0);
    if (V.retryCount > 0) V.connLogLine('↻ 第 ' + V.retryCount + ' 次重连开始：重新从「初始化」走完整流程', 'check');
    const env = V.diagnoseEnv();
    V.connLogLine('环境: RTCPeerConnection=' + env.RTCPeerConnection + ' webkit=' + env.webkitRTCPeerConnection + ' secure=' + env.secure);
    // 阶段1：连通 STUN（此时才开启实时监控，视频播放后停止）
    V.startStunMonitor();
    const tStart = performance.now();
    // 看门狗：超过 15s 仍未连上，给一句温和提示（不误报失败；成功/失败分支会清掉它）
    V.watchdogTimer = setTimeout(function () {
      if (V.connOverlay && V.connOverlay.classList.contains('show') &&
          V.connTitleEl && V.connTitleEl.textContent === '正在连接视频…') {
        console.warn('[webrtc] 连接超过 15s 仍未成功，请检查 STUN / 网络（详见控制台 [STUN] 计时）');
        if (V.connSubEl) V.connSubEl.textContent = '连接较慢，仍在尝试…（详见控制台）';
      }
    }, 15000);
    try {
      // STUN 列表由后台动态下发（/api/webrtc/stun），可在后台实时增删、无需重启；
      // 拉取失败时回退内置兜底（与后台当前列表一致），确保不至于黑屏。
      let iceServers;
      const tFetch0 = performance.now();
      try {
        const resp = await fetch('/api/webrtc/stun', { cache: 'no-store' });
        const sd = await resp.json();
        const dt = Math.round(performance.now() - tFetch0);
        if (sd && sd.ok && Array.isArray(sd.servers)) {
          // 后端已按访问来源选好配置：内网=[]（直连，无需 STUN），外网=后台 STUN 列表。
          // 尊重后端返回的空列表，不要回退到内置兜底，否则内网又会被重新拉起 STUN。
          iceServers = sd.servers;
          const lanDirect = iceServers.length === 0;
          console.log('[STUN] 配置获取成功: ' + iceServers.length + ' 个, 耗时 ' + dt + 'ms' + (lanDirect ? '（内网直连，无需 STUN）' : ''));
          V.connLogLine(lanDirect ? ('内网直连 · 无需 STUN ✓ ' + dt + 'ms') : ('STUN 配置 ✓ ' + dt + 'ms'));
          V.probeStunLatency(iceServers); // 空数组时直接 return，不发起任何 STUN 探测
        } else {
          console.warn('[STUN] 配置为空, 回退内置兜底 (耗时 ' + dt + 'ms)');
          V.connLogLine('STUN 配置为空, 走兜底');
        }
      } catch (e) {
        console.warn('[STUN] 配置获取失败, 回退内置兜底:', e);
        V.connLogLine('STUN 配置获取失败, 走兜底');
      }
      if (!iceServers) {
        iceServers = [
          { urls: "stun:stun.douyucdn.cn:18000" },
          { urls: "stun:stun.miwifi.com:3478" },
          { urls: "stun:global.stun.twilio.com:3478" },
          { urls: "stun:stun.l.google.com:19302" },
        ];
      }

      // 拿到 /api/webrtc/stun 的配置 ≠ STUN 已连通，此处绝不点亮「连通 STUN」。
      // 真实证据是下面 waitGather 后收集到的候选（检查点 1）。
      V.connLogLine('准备创建 PeerConnection（阶段仍停在「初始化」）');
      console.log('[webrtc] 创建 PeerConnection, ICE 服务器: ' +
        iceServers.map(function (s) { return s.urls; }).join(', '));
      const p = new V.RTC({ iceServers: iceServers }); // 公网穿透需 STUN（V.RTC=RTCPeerConnection，已做前缀兼容）
      V.pc = p;
      const tGather0 = performance.now();
      p.addTransceiver('video', { direction: 'recvonly' });
      // 关键修复：aiortc 应答的轨道未必挂在 MediaStream 上，必须用 e.track 直接挂载，
      // 否则 e.streams[0] 为 undefined，<video> 永远收不到流 → 黑屏。
      p.ontrack = function (e) {
        if (myGen !== V.gen) return;
        console.log('[webrtc] ontrack', e.track.kind);
        if (!videoEl.srcObject) videoEl.srcObject = new MediaStream();
        // 防御：清掉任何残留 ended 轨道（正常已被 resetVideoStream 清空），
        // 只清 ended，不影响同轮次可能存在的其它有效轨道。
        try {
          var st0 = videoEl.srcObject;
          if (st0 && st0.getTracks) st0.getTracks().forEach(function (t) {
            if (t.readyState === 'ended') { try { st0.removeTrack(t); } catch (x) {} }
          });
        } catch (x) {}
        videoEl.srcObject.addTrack(e.track);
        V.ensureVideoPlaying(videoEl, myGen);
        if (e.track.kind === 'video') V.onMediaTrack(myGen, videoEl, tStart);
      };
      p.onicegatheringstatechange = function () {
        if (myGen !== V.gen) return;
        console.log('[webrtc] iceGatheringState', p.iceGatheringState);
        if (p.iceGatheringState === 'gathering') V.connLogLine('ICE 开始收集候选');
        if (p.iceGatheringState === 'complete') {
          const g = Math.round(performance.now() - tGather0);
          console.log('[webrtc] ICE 收集完成, 耗时 ' + g + 'ms');
          V.connLogLine('ICE 收集 ✓ ' + g + 'ms');
        }
      };
      p.oniceconnectionstatechange = function () {
        if (myGen !== V.gen) return;
        const st = p.iceConnectionState;
        console.log('[webrtc] iceConnectionState', st);
        if (st === 'checking') V.connLogLine('ICE 开始连通性检查（checking）');
        // connected 事件不再单独把阶段推到「视频」：ICE 通了不等于有画面，
        // 统一交给 V.tryFinish() 在 4 个检查点全部通过后点亮。
        if (st === 'connected' || st === 'completed') V.markIceConfirmed('ice=' + st, myGen, tStart);
        if (st === 'disconnected') V.connLogLine('· ICE 临时断开，等待恢复…', 'dim');
        if (st === 'failed') {
          clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
          V.handleFailure('ICE 连接失败（候选不可达；若候选含 .local，说明服务端无法解析 mDNS）');
          V.scheduleRetry('iceConnectionState=failed');
        }
      };
      p.onconnectionstatechange = function () {
        if (myGen !== V.gen) return;
        const st = p.connectionState;
        console.log('[webrtc] connectionState', st);
        if (st === 'connecting') V.connLogLine('连接状态：connecting（等待 ICE 完成）');
        if (st === 'connected' || st === 'completed') {
          clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
          V.retryCount = 0;
          V.stopStunMonitor();   // 已连上：停止 STUN 轮询，避免后台空转
          V.markIceConfirmed('V.pc=' + st, myGen, tStart);
        }
        if (st === 'failed') {
          clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
          V.handleFailure('连接失败（服务端/网络）· 检查点 ' +
            (V.CHK.candidates ? '1✓' : '1✗') + ' ' + (V.CHK.signaling ? '2✓' : '2✗'));
          V.scheduleRetry('connectionState=failed');
        }
      };
      p.onsignalingstatechange = function () {
        if (myGen !== V.gen) return;
        console.log('[webrtc] signalingState', p.signalingState);
      };

      V.CHK.env = true;
      V.checkpoint(true, 0, '环境可用 ✓ RTCPeerConnection / secure=' + env.secure);

      const offer = await p.createOffer();
      await p.setLocalDescription(offer);
      if (myGen !== V.gen) return;
      await V.waitGather(p);
      if (myGen !== V.gen) return;

      // ===== 检查点 1：候选收集，才是「连通 STUN」的真实证据 =====
      const localSdp = p.localDescription.sdp || '';
      const candLines = localSdp.match(/^a=candidate:.*$/gm) || [];
      const nHost = candLines.filter(function (l) { return /\btyp host\b/.test(l); }).length;
      const nSrflx = candLines.filter(function (l) { return /\btyp srflx\b/.test(l); }).length;
      const nMdns = candLines.filter(function (l) { return /\.local\s/.test(l); }).length;
      const g = Math.round(performance.now() - tGather0);
      V.connLogLine('候选收集 ✓ host=' + nHost + ' srflx=' + nSrflx +
        ' mDNS=' + nMdns + '，耗时 ' + g + 'ms');
      if (nMdns > 0) V.connLogLine('· 检测到 mDNS 混淆候选(.local)：需服务端能解析，否则 ICE 组不出候选对', 'dim');
      const isLan = iceServers.length === 0;
      const candOK = isLan ? (nHost > 0) : (nHost + nSrflx > 0);
      if (!candOK) {
        V.checkpoint(false, 1, '未收集到任何 ICE 候选，停在「初始化」，不进入握手');
        clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
        V.handleFailure('无法收集 ICE 候选（浏览器权限 / 无可用网卡 / STUN 全不可达）');
        V.scheduleRetry('no-candidates');
        return;
      }
      V.CHK.candidates = true;
      V.checkpoint(true, 1, isLan
        ? '内网直连：host 候选已就绪，无需 STUN'
        : 'STUN 连通：host=' + nHost + ' srflx=' + nSrflx);
      V.setConnStage('stun', '正在连接视频…',
        isLan ? '内网直连 ✓ 候选已就绪' : 'STUN ✓ 候选已就绪', 1);

      // ===== 检查点 2：信令握手，answer 必须真的带服务端候选 =====
      const resp = await fetch('/api/webrtc/offer', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sdp: localSdp, type: 'offer' })
      });
      const ans = await resp.json();
      if (myGen !== V.gen) return;
      if (!ans || !ans.ok) {
        console.warn('[webrtc] offer failed', ans);
        clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
        V.checkpoint(false, 2, '服务端未接受 offer，停在「连通 STUN」');
        V.handleFailure('信令交换失败（服务端无响应 / pipeline 未就绪）');
        V.scheduleRetry('signaling-rejected');
        return;
      }
      const ansSdp = ans.sdp || '';
      const ansCands = (ansSdp.match(/^a=candidate:.*$/gm) || []).length;
      if (ansCands === 0) {
        V.checkpoint(false, 2, 'answer 里没有任何 ICE 候选（服务端 ICE 收集超时），停在「连通 STUN」');
        clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
        V.handleFailure('服务端未下发候选地址，连接不可能建立');
        V.scheduleRetry('answer-no-candidate');
        return;
      }
      await p.setRemoteDescription(new RTCSessionDescription({ type: 'answer', sdp: ansSdp }));
      if (myGen !== V.gen) return;
      V.CHK.signaling = true;
      V.checkpoint(true, 2, '信令握手 ✓ answer 已应用，服务端候选 ' + ansCands + ' 条');
      V.setConnStage('handshake', '正在连接视频…', '握手完成 ✓ 等待 ICE 与首帧…', 2);
      // 检查点 3（ICE 连通）与 4（首帧）由上面的状态回调完成，V.tryFinish() 统一收口。
    } catch (e) {
      if (myGen !== V.gen) return;
      console.warn('[webrtc] init error', e);
      clearTimeout(V.watchdogTimer); V.watchdogTimer = null;
      V.handleFailure('初始化异常: ' + (e && e.message ? e.message : e));
      V.scheduleRetry('init-exception');
    }
  }
})(window.__VS__);

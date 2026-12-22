/* video-boot.js — 视频模块③：唯一启动引导（拉后端配置 → 交给播放方案链）。
   ①②③④ 全部由后台「视频设置」的开关 + 顺序决定，链之外无隐式兜底；
   链走完就停住，是否定时从链首重试也由后台开关控制（默认关 / 60s）。
   关键改动：不再以 WEBRTC_OK 作为启动门槛——小米机等缺失 RTCPeerConnection
   的浏览器同样会启动 ①/②，这正是原先「卡在初始化」的根因。 */
window.__VS__ = window.__VS__ || {};
(function (V) {
V.setup = async function(mode) {
    var L = window.__LIVE__;
    // ① 已失败并降级到 ② 后，后台配置仍为 flv 时不强行切回，避免每 10s 反复重建
    if (L && L.fallbackDone && mode === 'flv') mode = 'hls';
    if (V.current === mode) return;       // 已是该模式，不重建
    V.current = mode;
    if (L && (mode === 'flv' || mode === 'hls')) {
      L.setup(mode, false);               // ①② 由 live-* 模块负责（内部自行清理）
      return;
    }
    V.clearVideo();
    if (mode === 'webrtc') {
      // ③ 保留方法：仅后台显式把 stream_backend 切到 webrtc 才会走到这里
      const v = document.createElement('video');
      v.autoplay = true; v.muted = true; v.playsInline = true;
      v.style.width = '100%'; v.style.height = '100%'; v.style.objectFit = 'contain';
      V.box.appendChild(v);
      await V.startWebRTC(v);
    } else if (mode === 'mjpeg') {
      // 仅旧版服务端「非链模式」且显式指定 mjpeg 时才会走到这里；
      // 链模式下 ④ MJPEG 由 L.setup('mjpeg') 按开关启动，不走此分支。
      const img = document.createElement('img');
      img.src = '/video/stream';
      img.alt = '实时视频流';
      img.style.width = '100%'; img.style.height = '100%'; img.style.objectFit = 'contain';
      V.box.appendChild(img);
    } else {
      // 链之外不再有任何隐式兜底：未识别的模式不启动任何播放方案。
      if (L && L.log) L.log('未识别的播放模式 ' + mode + ' → 不启动任何播放', 'fail');
    }
  }
V.poll = async function(force) {
    try {
      const d = await (await fetch('/api/video/stream-info', { cache: 'no-store' })).json();
      if (d && d.ok) {
        const L = window.__LIVE__;
        if (L) L.applyConfig(d);
        // 后台下发了链 → 由链调度器按「开关 + 顺序」启动，并负责失败后逐级切换。
        // 旧版服务端没有 chain_mode 时仍走原来的单选逻辑，平滑兼容。
        // force=true 用于 WS 断线重连后强制从链首重跑（等价局部刷新）：
        // 普通调用在 chainDone 时被 startChain 忽略，force 能绕过该保护重新起链。
        if (L && L.chainMode && L.startChain) L.startChain(!!force);
        else V.setup(d.backend, !!force);
      }
    } catch (e) { /* 网络抖动忽略 */ }
  }
  // 无 WebRTC 能力不再「判死刑」：①② 不依赖 RTCPeerConnection，所有浏览器一律启动
  if (V.box) {
    V.poll();
    V.pollTimer = setInterval(V.poll, 10000);
  }
})(window.__VS__);

/* video-core.js — 状态/元素引用/WebRTC可用性检测 (按过程拆分自 video.js，共享 window.__VS__) */
window.__VS__ = window.__VS__ || {};
(function (V) {
// ===== 视频推流双模式（MJPEG <img> / WebRTC <video> 硬件解码）=====

  V.box = document.getElementById('videoBox');
  if (!V.box) return;
  V.current = null;   // 当前渲染模式 mjpeg|webrtc
  V.pc = null;        // RTCPeerConnection
  V.pollTimer = null;
  V.currentVideoEl = null;   // 当前 <video> 元素（供重试重建用）
  V.watchdogTimer = null;    // 共享看门狗（跨重试）
  V.retryTimer = null;       // 重试排期
  V.retryCount = 0;
  // 连接代次：每次 startWebRTC 递增，所有异步回调开头校验，
  // 彻底隔离上一轮 V.pc 的滞后事件（典型：旧 V.pc 的 connected 冲掉新一轮遮罩）
  V.gen = 0;
  V.mediaWatchTimer = null;  // 首帧轮询（成功后立即清除，不常驻）
  // 各阶段真实检查点：四个全为 true 才允许点亮「视频」，杜绝假进度
  V.CHK = { env: false, candidates: false, signaling: false, ice: false, media: false };

  // ===== WebRTC 连接状态遮罩 + 客户端 STUN 计时（调试用）=====
  V.connOverlay = document.getElementById('conn-overlay');
  V.connTitleEl = document.getElementById('conn-title');
  V.connSubEl = document.getElementById('conn-sub');
  V.connLogEl = document.getElementById('conn-log');
  V.connSteps = Array.prototype.slice.call(document.querySelectorAll('#conn-overlay .conn-step-dot'));

  // ===== WebRTC 可用性检测（兼容 webkit/moz 前缀）：缺则明确提示，不抛异常、不误标超时 =====
  V.RTC = window.RTCPeerConnection || window.webkitRTCPeerConnection || window.mozRTCPeerConnection;
  V.WEBRTC_OK = !!V.RTC;
})(window.__VS__);

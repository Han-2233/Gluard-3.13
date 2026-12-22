/* video-el.js — 视频元素替换/清理过程 (按过程拆分自 video.js，共享 window.__VS__) */
window.__VS__ = window.__VS__ || {};
(function (V) {
  /* 函数化：为一次新的 WebRTC 尝试准备全新的 <video> 元素。
     低端广告牌 WebView 实测：把 srcObject 置 null 再重新赋值后会停在
     "no source"（track muted / videoWidth=0x0 / play() Promise 永不
     resolve），而全新元素首次挂载 srcObject 必然触发资源选择与解码。
     旧元素断开流、暂停、移除，旧轨道随之释放 → 轨道数恒为 1。*/
V.replaceVideoEl = function(oldEl) {
    try {
      var st = oldEl.srcObject;
      if (st && st.getTracks) st.getTracks().forEach(function (t) {
        try { st.removeTrack(t); } catch (e) {}
      });
      oldEl.srcObject = null;
      try { oldEl.pause(); } catch (e) {}
    } catch (e) {}
    try { if (oldEl.parentNode) oldEl.parentNode.removeChild(oldEl); } catch (e) {}
    const v = document.createElement('video');
    v.autoplay = true; v.muted = true; v.playsInline = true;
    v.style.width = '100%'; v.style.height = '100%'; v.style.objectFit = 'contain';
    V.box.appendChild(v);
    return v;
  }
V.clearVideo = function() {
    V.gen++;                       // 作废在途的旧轮次回调
    V.resetConnStage();
    if (V.retryTimer) { clearTimeout(V.retryTimer); V.retryTimer = null; }
    if (V.mediaWatchTimer) { clearInterval(V.mediaWatchTimer); V.mediaWatchTimer = null; }
    V.retryCount = 0;
    V.stopStunMonitor();
    if (V.pc) { try { V.pc.close(); } catch (e) {} V.pc = null; }
    // 模式切换移除元素前，同样断开旧流，避免解码器/轨道残留继续占资源
    if (window.__UI_WORK__ && V.currentVideoEl) {
      window.__UI_WORK__.resetVideoStream(V.currentVideoEl);
    }
    // 仅移除视频/图片，保留 conn-overlay 遮罩（它现在是 videoBox 的子元素）
    V.box.querySelectorAll('video, img').forEach(function (el) { el.remove(); });
    if (V.connOverlay) V.connOverlay.classList.remove('is-error');
    V.hideConnOverlay();
  }
})(window.__VS__);

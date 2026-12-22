/* =====================================================================
 * uiwork.js — 前端基础设施（在业务模块前加载）
 *   · applyOrientation：竖/横屏自适应（给 body 打 portrait 标记）。
 *   · window.__UI_WORK__：UI 重活调度器（指纹去重 / 重活计时 / 节流 /
 *     <video> MediaStream 重置），避免低端广告牌主线程被周期性占满。
 *   · versionWatch：轮询 /api/version，部署版本变化则自动整页刷新
 *     （__BUILD 占位符由服务端注入，见 index.html 头部内联脚本）。
 * ===================================================================== */

// 竖/横屏自适应：按实际视口高宽给 body 打 portrait 标记（竖屏广告机置顶视频）。
(function applyOrientation() {
  const set = () => document.body.classList.toggle('portrait', window.innerHeight > window.innerWidth);
  set();
  window.addEventListener('resize', set);
  window.addEventListener('orientationchange', set);
})();

/* =======================================================================
   UI 重活调度器（独立模块 / 函数化 API / 不改业务输出）
   -----------------------------------------------------------------------
   用途：低端广告牌实测每 60s 出现 8~11s 主线程阻塞，来自轮播配置复查时
         无条件重建 DOM + 强制重绘 SVG + 强制重排。主线程一卡，WebRTC
         解码与 STUN keepalive 一起停摆（只解 1 帧 / consent 30s 过期）。
   API：
     sig(obj)                  生成稳定指纹
     shouldRebuild(key, sig)    指纹未变返回 false（跳过重建）
     measure(name, fn)         重活计时；>200ms 自动上报日志总线
     throttle(key, ms, fn)      高频 UI 更新节流（带 trailing 保证不丢末帧）
     same(key, s)              内容指纹去重：未变化返回 true（调用方直接跳过）
     resetVideoStream(el)      彻底重置 <video> 的 MediaStream（重连复用同元素必做）
     stats()                   最近一次各重活耗时，随客户端快照上报
   ======================================================================= */
window.__UI_WORK__ = (function () {
  var sigs = {}, lastRun = {}, timers = {}, pending = {}, costs = {};
  function sig(obj) {
    try { return JSON.stringify(obj); } catch (e) { return 'x' + Math.random(); }
  }
  function shouldRebuild(key, s) {
    if (sigs[key] === s) return false;
    sigs[key] = s;
    return true;
  }
  function measure(name, fn) {
    var t0 = performance.now();
    try { return fn(); }
    finally {
      var dt = Math.round(performance.now() - t0);
      costs[name] = dt;
      if (dt > 200 && window.__CLOG__) {
        window.__CLOG__.push('uiwork', dt > 1000 ? 'warn' : 'info',
          '重活 ' + name + ' 耗时 ' + dt + 'ms');
      }
    }
  }
  function throttle(key, ms, fn) {
    var now = Date.now(), elapsed = now - (lastRun[key] || 0);
    if (elapsed >= ms) {
      lastRun[key] = now;
      if (timers[key]) { clearTimeout(timers[key]); timers[key] = null; }
      return fn();
    }
    pending[key] = fn;
    if (!timers[key]) {
      timers[key] = setTimeout(function () {
        timers[key] = null;
        lastRun[key] = Date.now();
        var f = pending[key]; pending[key] = null;
        if (f) { try { f(); } catch (e) {} }
      }, Math.max(1, ms - elapsed));
    }
  }
  /* 内容指纹去重：与 shouldRebuild 语义相反，未变化返回 true（调用方直接跳过）。
     跳过次数随 stats() 上报，后台可直接确认「确实没做无谓重建」。*/
  var skips = {};
  function same(key, s) {
    if (sigs[key] === s) { skips[key] = (skips[key] || 0) + 1; return true; }
    sigs[key] = s;
    return false;
  }
  /* 彻底重置 <video> 的 MediaStream（重连复用同一元素时必做）。
     BUG：旧实现只 pc.close()，旧轨道变 ended 却仍留在 srcObject 中；每轮
     ontrack 再 addTrack，实测广告牌累积 5 条轨道、videoWidth 变 2x2、
     只解出 1 帧 → 画面黑。这里移除并 stop 旧轨道、断开流、重置解码状态。*/
  function resetVideoStream(videoEl) {
    if (!videoEl) return;
    try {
      var st = videoEl.srcObject;
      if (st && st.getTracks) {
        st.getTracks().forEach(function (t) {
          try { st.removeTrack(t); } catch (e) {}
          try { if (t.readyState !== 'ended') t.stop(); } catch (e) {}
        });
      }
      videoEl.srcObject = null;
    } catch (e) {}
    // 【不要】在这里调用 videoEl.load()：低端广告牌 WebView 在 srcObject 模式
    // 下 load() 后会停在 "no source"，之后 ontrack 再设 srcObject 也不会自动
    // 恢复（实测 track muted / videoWidth=0x0 / 5s 内无首帧）。清空 srcObject
    // 与旧轨道已经足够触发浏览器重新做资源选择。
  }
  function stats() {
    var out = {}, a, b;
    for (a in costs) if (Object.prototype.hasOwnProperty.call(costs, a)) out[a] = costs[a];
    for (b in skips) if (Object.prototype.hasOwnProperty.call(skips, b)) out['skip:' + b] = skips[b];
    return out;
  }
  return { sig: sig, shouldRebuild: shouldRebuild, same: same,
           resetVideoStream: resetVideoStream, measure: measure,
           throttle: throttle, stats: stats };
})();

// 部署版本号占位符由服务端注入（见 index.html 头部内联脚本）。前端据此判断是否需要自动刷新，
// 避免大屏长期驻留旧版页面、导致"功能已部署但界面没变"的假象。
(function versionWatch() {
  if (location.protocol.indexOf('http') !== 0) return; // 仅 http(s) 下轮询，file:// 直接跳过
  let last = window.__BUILD;
  function check() {
    fetch('/api/version', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok && d.build && last && d.build !== last) {
          location.reload(true);
        }
      })
      .catch(function () { /* 网络抖动忽略，下次轮询重试 */ });
  }
  // 加载后 5s 先核一次（及时纠正已驻留的旧版），之后每 30s 轮询
  setTimeout(check, 5000);
  setInterval(check, 30000);
})();

window.__INIT_PHASE__ = 'dom-ready';   // 基础设施已加载，关键 DOM 已可访问

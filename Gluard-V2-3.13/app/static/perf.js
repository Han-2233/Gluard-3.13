/* =====================================================================
 * perf.js — 客户端性能探针 window.__PERF__
 *   回答「这台设备到底是 JS 执行慢，还是视频/网络问题」，并通过
 *   __CLOG__ 日志总线把证据上报到服务器，在后台「客户端情况」里逐台对比。
 *   依赖 window.__CLOG__（clog.js 已先加载）。
 * ===================================================================== */

window.__PERF__ = (function () {
  var C = window.__CLOG__;
  var STAGES = [], STALLS = [], LONGTASKS = [];
  var maxStall = 0, stallCount = 0, longTaskCount = 0, longTaskMax = 0;
  var lastBeat = 0, beatTicks = 0, lastWarnAt = 0, lastSampleAt = 0;
  var visibility = '?';
  var vid = {
    exists: false, state: 'none', frames: 0, frameAt: 0, stalledSec: 0,
    ready: 0, paused: null, ended: null, size: '', tracks: 0, muted: 0,
    trackReady: '', display: '', lastChange: ''
  };

  function now() {
    return (window.performance && performance.now) ? performance.now() : Date.now();
  }
  function tstr() { return C && C.nowStr ? C.nowStr() : ''; }
  function push(level, msg) { if (C && C.push) C.push('perf', level, msg); }

  /* ---- API 1：阶段耗时（由 setConnStage 在阶段真正前进时调用一次）---- */
  function stage(name, elapsedMs) {
    STAGES.push({ name: String(name), ms: Math.round(elapsedMs || 0), t: tstr() });
    if (STAGES.length > 24) STAGES.shift();
  }

  /* ---- 内部：记录一次主线程卡顿 ---- */
  function noteStall(ms, src) {
    if (ms > maxStall) maxStall = ms;
    stallCount++;
    STALLS.unshift({ ms: Math.round(ms), src: src, t: tstr() });
    if (STALLS.length > 12) STALLS.pop();
    // >1s 的卡顿才上报，且 10s 内最多一条，避免日志刷屏
    var t = Date.now();
    if (ms > 1000 && t - lastWarnAt > 10000) {
      lastWarnAt = t;
      push('warn', '主线程卡顿 ' + (ms / 1000).toFixed(2) + 's（' + src + '）');
    }
  }

  /* ---- 内部：长任务观察器（浏览器不支持则静默跳过）---- */
  function observeLongTasks() {
    try {
      if (!window.PerformanceObserver) return;
      var types = PerformanceObserver.supportedEntryTypes || [];
      if (types.indexOf('longtask') < 0) return;
      var po = new PerformanceObserver(function (list) {
        var es = list.getEntries() || [];
        for (var i = 0; i < es.length; i++) {
          var d = Math.round(es[i].duration || 0);
          if (d < 50) continue;
          longTaskCount++;
          if (d > longTaskMax) longTaskMax = d;
          LONGTASKS.unshift({ ms: d, t: tstr() });
          if (LONGTASKS.length > 12) LONGTASKS.pop();
        }
      });
      po.observe({ entryTypes: ['longtask'] });
    } catch (e) { /* 不支持/被策略禁用时忽略 */ }
  }

  /* ---- 内部：采样 <video> 画面状态（>=2s 节流，避免强制重排）---- */
  function sampleVideo(force) {
    var t = Date.now();
    if (!force && t - lastSampleAt < 2000) return vid;
    lastSampleAt = t;
    var s = {
      exists: false, state: 'none', ready: 0, paused: null, ended: null, frames: 0,
      w: 0, h: 0, display: '', tracks: 0, muted: 0, trackReady: '', srcObj: false
    };
    try {
      var v = document.querySelector('#videoBox video');
      if (!v) {
        // ④ MJPEG 用 <img> 长响应，没有 <video> 帧计数 API。用图片自身解码尺寸
        // 作为「有画面」的可观测信号，避免后台显示 0x0 / no-frame 造成误判。
        var im = document.querySelector('#videoBox img');
        s.state = im ? 'mjpeg' : 'none';
        if (im) {
          s.w = im.naturalWidth || 0; s.h = im.naturalHeight || 0;
          s.complete = !!im.complete;
          s.ready = s.w > 0 ? 4 : 0;
          s.paused = false;
        }
      } else {
        s.exists = true;
        s.ready = v.readyState || 0;
        s.paused = !!v.paused;
        s.ended = !!v.ended;
        s.srcObj = !!v.srcObject;
        s.w = v.videoWidth || 0; s.h = v.videoHeight || 0;
        try {
          var cs = window.getComputedStyle ? getComputedStyle(v) : null;
          s.display = cs ? (cs.display + '/' + cs.visibility + '/' + cs.opacity) : '';
        } catch (e) {}
        try {
          s.frames = v.getVideoPlaybackQuality
            ? (v.getVideoPlaybackQuality().totalVideoFrames || 0) : 0;
        } catch (e) {}
        try {
          var ts = (v.srcObject && v.srcObject.getVideoTracks)
            ? v.srcObject.getVideoTracks() : [];
          s.tracks = ts.length;
          var rs = [];
          for (var k = 0; k < ts.length; k++) {
            if (ts[k].muted) s.muted++;
            rs.push(ts[k].readyState || '?');
          }
          s.trackReady = rs.join(',');
        } catch (e) {}
        // ③ WebRTC 的 srcObject 视频轨在部分内核下 totalVideoFrames 恒 0，
        // 但 readyState>=2 + videoWidth>0 + 未暂停已经证明画面在解码/显示。
        // 这里只修「观测口径」，不参与任何判活/拆连接决策（沿用 consent 误杀教训）。
        // 【2026-11-15 修正】paused 时哪怕已解出 4 帧也不是「在播」。
        // 旧口径只要 frames>0 就判 playing，把微信端静止黑屏误报成正常播放。
        s.state = s.paused ? 'paused'
          : (s.frames > 0 || (s.srcObj && s.ready >= 2 && s.w > 0))
            ? 'playing' : 'no-frame';
      }
    } catch (e) { s.state = 'error'; }

    if (s.exists && s.frames > 0 && s.frames !== vid.frames) vid.frameAt = t;
    vid.stalledSec = (s.exists && s.frames > 0 && vid.frameAt)
      ? Math.round((t - vid.frameAt) / 1000) : 0;

    var desc = s.state + '|r' + s.ready + '|f' + s.frames + '|p' + (s.paused ? 1 : 0);
    if (desc !== vid.lastChange) {
      if (vid.lastChange && vid.lastChange.indexOf('playing') === 0 && s.state !== 'playing') {
        push('warn', '视频画面中断：' + vid.lastChange + ' → ' + desc);
      }
      vid.lastChange = desc;
    }
    vid.exists = s.exists; vid.state = s.state; vid.frames = s.frames;
    vid.ready = s.ready; vid.paused = s.paused; vid.ended = s.ended;
    vid.trackReady = s.trackReady;
    vid.size = s.w + 'x' + s.h; vid.tracks = s.tracks;
    vid.muted = s.muted; vid.display = s.display;

    // 帧停滞 >5s：画面没再前进，但 WS 数据帧可能仍在来 —— 正是"日志有帧、画面黑了"
    if (vid.stalledSec === 5 || (vid.stalledSec > 5 && vid.stalledSec % 10 === 0)) {
      push('warn', '视频画面停滞 ' + vid.stalledSec + 's（已解码帧 ' + vid.frames +
        ' 未增长，readyState=' + vid.ready + '）');
    }
    return vid;
  }

  /* ---- API 2：聚合快照（由 __CLOG__ 的 statsProvider 每 5s 调用一次）---- */
  function snapshot() {
    sampleVideo(false);
    return {
      max_stall_ms: Math.round(maxStall),
      stall_count: stallCount,
      longtask_count: longTaskCount,
      longtask_max_ms: longTaskMax,
      visibility: visibility,
      video_state: vid.state,
      video_frames: vid.frames,
      video_stall_s: vid.stalledSec,
      video_ready: vid.ready,
      video_paused: vid.paused,
      video_ended: vid.ended,
      video_size: vid.size,
      video_tracks: vid.tracks,
      track_ready: vid.trackReady,
      track_muted: vid.muted,
      stages: STAGES.slice(-8),
      recent_stalls: STALLS.slice(0, 5),
      recent_longtasks: LONGTASKS.slice(0, 5)
    };
  }

  /* ---- API 3：面向人的摘要（只读缓存，不触发 DOM 采样）---- */
  function detail() {
    var lines = [];
    lines.push('最大卡顿 ' + Math.round(maxStall) + 'ms · 卡顿 ' + stallCount + ' 次');
    lines.push('长任务 ' + longTaskCount + ' 次 / 最长 ' + longTaskMax + 'ms');
    lines.push('画面 ' + vid.state + ' · 帧 ' + vid.frames + ' · 停滞 ' +
      vid.stalledSec + 's · 尺寸 ' + (vid.size || '—'));
    lines.push('页面可见性 ' + visibility + ' · video.paused=' + vid.paused +
      ' · 轨道 ' + vid.tracks + ' (' + (vid.trackReady || '—') + ')');
    if (STAGES.length) {
      lines.push('阶段耗时 ' + STAGES.slice(-4).map(function (s) {
        return s.name + ' ' + s.ms + 'ms';
      }).join(' → '));
    }
    return lines;
  }

  /* ---- 1s 心跳：纯计时，零 DOM；每 5 拍才采一次视频状态 ---- */
  lastBeat = now();
  setInterval(function () {
    try {
      var t = now(), drift = t - lastBeat - 1000;
      lastBeat = t;
      if (drift > 250) noteStall(drift, 'timer-drift');
      if (++beatTicks % 5 === 0) sampleVideo(false);
    } catch (e) { /* 探针绝不影响主流程 */ }
  }, 1000);
  observeLongTasks();
  try {
    visibility = document.visibilityState || '?';
    document.addEventListener('visibilitychange', function () {
      visibility = document.visibilityState || '?';
      push('warn', '页面可见性变化 → ' + visibility + '（非 visible 时浏览器可能暂停 WebRTC 解码/keepalive）');
    });
    if (visibility !== 'visible') {
      push('warn', '页面加载时即非可见状态：' + visibility + '（WebRTC 可能被浏览器节流）');
    }
  } catch (e) { /* 老内核无 visibilityState */ }
  sampleVideo(true);
  push('info', '性能探针就绪（1s 心跳漂移 + longtask + 视频帧停滞 + 可见性）');

  return {
    stage: stage, snapshot: snapshot, detail: detail,
    sampleVideo: sampleVideo, noteStall: noteStall
  };
})();

/* =====================================================================
 * shot.js — 远程截图客户端 window.__SHOT__
 *   后台「截一张」指令下发后，截取当前浏览器真实画面并回传，用于
 *   「人不在设备旁边」的排障。HTML2Canvas 按需懒加载，全程 try/catch，
 *   任何异常都不影响连接、视频与日志主链路。
 *   依赖 window.__CLOG__（clog.js 已先加载）。
 *   对外 API：capture / upload / handle / tick / status / collectInfo
 * ===================================================================== */

window.__SHOT__ = (function () {
  'use strict';
  var ID = '';
  try {
    ID = (window.__CLOG__ && window.__CLOG__.id) ||
         localStorage.getItem('gluard_client_id') || '';
  } catch (e) { ID = ''; }

  var CFG = { enabled: true, max_kb: 800 };
  var POLL_MS = 5000;
  var seen = {}, shotCount = 0, lastShotAt = 0, lastError = '';

  function num(v, dflt) { v = Number(v); return isFinite(v) && v > 0 ? v : dflt; }
  function clampInt(v, lo, hi, dflt) {
    v = Number(v);
    if (!isFinite(v)) return dflt;
    return Math.max(lo, Math.min(hi, Math.round(v)));
  }
  function pad(n, w) { return ('000' + String(n)).slice(-w); }
  function stamp() {
    var d = new Date();
    return d.getFullYear() + '-' + pad(d.getMonth() + 1, 2) + '-' + pad(d.getDate(), 2) + ' ' +
           pad(d.getHours(), 2) + ':' + pad(d.getMinutes(), 2) + ':' + pad(d.getSeconds(), 2);
  }
  function safe(fn, dflt) { try { return fn(); } catch (e) { return dflt; } }
  function textOf(id) {
    return safe(function () {
      var el = document.getElementById(id);
      return el ? (el.textContent || '').trim() : '';
    }, '');
  }

  /* ---- API 1：聚合当前真实状态（只读，不触发任何业务动作）---- */
  function collectInfo() {
    var p = safe(function () {
      return window.__PERF__ && window.__PERF__.snapshot ?
             window.__PERF__.snapshot() : null;
    }, null) || {};
    var logs = [];
    safe(function () {
      var el = document.getElementById('conn-log');
      if (!el) return;
      for (var i = 0; i < el.children.length && logs.length < 3; i++) {
        var s = (el.children[i].textContent || '').replace(/\s+/g, ' ').trim();
        if (s) logs.push(s.slice(0, 120));
      }
    });
    return {
      stage: safe(function () { return window.__CONN_STAGE__ || ''; }, '') || '—',
      ws: textOf('status') || '—',
      frames: p.video_frames != null ? p.video_frames : '—',
      size: p.video_size || '—',
      muted: p.track_muted != null ? p.track_muted : '—',
      vstate: p.video_state || '—',
      stall: p.max_stall_ms != null ? Math.round(p.max_stall_ms / 100) / 10 : '—',
      longtasks: p.longtask_count != null ? p.longtask_count : '—',
      vis: p.visibility || '—',
      overlay: safe(function () {
        var o = document.getElementById('conn-overlay');
        return !!(o && o.classList && o.classList.contains('show'));
      }, false),
      logs: logs
    };
  }

  /* ---- 懒加载 html2canvas：截图时才从 /static 拉一次，不拖累首屏 ---- */
  function ensureH2C() {
    if (window.html2canvas) return Promise.resolve(window.html2canvas);
    return new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      // 加 ?v=BUILD 强制刷新：BUILD 每次部署都变，避免浏览器/代理缓存旧版 html2canvas
      s.src = '/static/html2canvas.min.js?v=' + (window.__BUILD || '');
      s.onload = function () {
        window.html2canvas ? resolve(window.html2canvas)
                           : reject(new Error('html2canvas 未导出全局'));
      };
      s.onerror = function () { reject(new Error('html2canvas 加载失败')); };
      document.head.appendChild(s);
    });
  }

  /* 找到视频/图片元素（WebRTC 用 <video>，MJPEG 回退用 <img>） */
  function findMedia() {
    return safe(function () {
      var box = document.getElementById('videoBox');
      return (box && box.querySelector('video')) || document.querySelector('video') ||
             (box && box.querySelector('img')) || document.querySelector('#videoBox img');
    }, null);
  }

  /* 把当前实时画面画进克隆文档里的占位元素：html2canvas 不会渲染 <video>
     的当前帧，故在 onclone 阶段把实时帧绘制到一张 canvas 上替换它，
     从而得到与站在设备旁看到的一致的真实画面（无任何诊断叠加文字）。 */
  function paintLiveFrameIntoClone(media, clonedDoc) {
    if (!media) return;
    var cm = clonedDoc.querySelector('#videoBox video') || clonedDoc.querySelector('video') ||
             clonedDoc.querySelector('#videoBox img') || clonedDoc.querySelector('img');
    if (!cm) return;
    var w = media.tagName === 'VIDEO' ? media.videoWidth : media.naturalWidth;
    var h = media.tagName === 'VIDEO' ? media.videoHeight : media.naturalHeight;
    if (!w || !h) return;
    var c = clonedDoc.createElement('canvas');
    c.width = w; c.height = h;
    try { c.getContext('2d').drawImage(media, 0, 0, w, h); }
    catch (e) { return; }
    var cs = getComputedStyle(media);
    c.style.width = cs.width; c.style.height = cs.height;
    c.style.objectFit = cs.objectFit;
    c.className = media.className; c.id = media.id;
    if (cm.parentNode) cm.parentNode.replaceChild(c, cm);
  }

  /* html2canvas 克隆 DOM 时不会复制 canvas 的像素；把已绘制的饮食/轮播图 canvas
     逐个 drawImage 到克隆节点，否则后台截图里这些位置会变空白。 */
  function paintImageCanvasesIntoClone(clonedDoc) {
    var srcList = document.querySelectorAll('canvas[data-img-done]');
    var dstList = clonedDoc.querySelectorAll('canvas[data-img-done]');
    for (var i = 0; i < srcList.length && i < dstList.length; i++) {
      try {
        if (!srcList[i].width || !srcList[i].height) continue;
        dstList[i].width = srcList[i].width;
        dstList[i].height = srcList[i].height;
        dstList[i].getContext('2d').drawImage(srcList[i], 0, 0);
      } catch (e) {}
    }
  }

  function makeCanvas(w, h) {
    var c = document.createElement('canvas');
    c.width = w; c.height = h;
    var g = c.getContext('2d');
    if (!g) throw new Error('canvas 2d context 不可用');
    return { c: c, g: g };
  }

  // 诊断辅助：截图时记录当前轮播页，便于后台确认截到了哪一页（不影响任何业务/加载逻辑）
  function activeSlideLabel() {
    var active = null;
    try { active = document.querySelector('#slides .slide.active'); } catch (e) {}
    if (!active) return '未知';
    if (active.querySelector('[data-glucose="1"]')) return '血糖';
    if (active.querySelector('[data-diet="1"]')) return '饮食';
    if (active.querySelector('[data-exercise="1"]')) return '运动';
    if (active.getAttribute('data-slide') === 'persons') return '在场人员';
    var h = active.querySelector('h2');
    var t = h ? (h.textContent || '').trim() : '';
    return t ? t.slice(0, 12) : '自定义';
  }

  /* ---- API 2：截一张真实浏览器画面（无诊断叠加，与站在设备旁一致）---- */
  function capture() {
    var info = collectInfo();
    var target = safe(function () {
      return document.querySelector('.page') || document.body;
    }, document.body);
    var media = findMedia();
    return ensureH2C().then(function (h2c) {
      return h2c(target, {
        backgroundColor: '#0f172a',
        scale: 1,
        useCORS: true,
        logging: false,
        width: target.scrollWidth,
        height: target.scrollHeight,
        windowWidth: document.documentElement.clientWidth,
        windowHeight: document.documentElement.clientHeight,
        onclone: function (clonedDoc) {
          paintLiveFrameIntoClone(media, clonedDoc);
          paintImageCanvasesIntoClone(clonedDoc);
        }
      });
    }).then(function (canvas) {
      var data;
      try { data = canvas.toDataURL('image/jpeg', 0.82); }
      catch (e) { data = ''; }
      /* 体积保护：dataURL 约为字节数的 4/3，超限时降一档质量 */
      if (data && data.length > CFG.max_kb * 1024 * 1.35) {
        try { data = canvas.toDataURL('image/jpeg', 0.5); } catch (e) {}
      }
      if (!data) throw new Error('截图编码失败');
      var note = [stamp(), 'ID=' + ID, '页=' + activeSlideLabel(),
                  '阶段=' + info.stage, 'WS=' + info.ws,
                  '视频帧=' + info.frames,
                  '画面=' + (media ? '已抓取' : '无媒体元素')].join(' | ');
      return { data: data, width: canvas.width, height: canvas.height,
               note: note, info: info, drawn: !!media };
    });
  }

  function fallbackShot(reason) {
    var cv = makeCanvas(640, 160), g = cv.g;
    g.fillStyle = '#0b1020'; g.fillRect(0, 0, 640, 160);
    g.fillStyle = '#ff9b9b'; g.font = 'bold 16px sans-serif';
    g.fillText('截图失败：' + String(reason).slice(0, 64), 12, 40, 616);
    g.fillStyle = '#cdd5e6'; g.font = '13px sans-serif';
    g.fillText(stamp() + '   ' + ID, 12, 72, 616);
    g.fillText('该设备 canvas 或视频元素异常，请查看后台客户端日志', 12, 98, 616);
    return { data: cv.c.toDataURL('image/jpeg', 0.7), width: 640, height: 160,
             note: '截图失败：' + reason, info: collectInfo(), drawn: false };
  }

  /* ---- API 3：回传一张 ---- */
  function upload(shot, cmdId) {
    var body = JSON.stringify({
      client_id: ID, cmd_id: cmdId || 0, mime: 'image/jpeg',
      width: shot.width, height: shot.height,
      note: String(shot.note || '').slice(0, 500), data: shot.data
    });
    return fetch('/api/client-log/shot', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: body, cache: 'no-store'
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (d && d.ok) { shotCount++; lastShotAt = Date.now(); }
      else lastError = (d && d.msg) || '服务端拒收';
      return !!(d && d.ok);
    }).catch(function (e) { lastError = 'upload: ' + e.message; return false; });
  }

  function ack(cmdId, status, result) {
    if (!cmdId) return;
    safe(function () {
      fetch('/api/client-log/command/ack', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cmd_id: cmdId, status: status,
                               result: String(result).slice(0, 300) }),
        cache: 'no-store'
      }).catch(function () {});
    });
  }

  function runCommand(cmd) {
    if (!cmd || !cmd.id || seen[cmd.id]) return;
    seen[cmd.id] = 1;
    ack(cmd.id, 'running', '0/1 开始截图');
    Promise.resolve(capture()).then(function (shot) {
      return Promise.resolve(upload(shot, cmd.id)).then(function (ok) {
        ack(cmd.id, 'done', '1/1 已上传' + (ok ? '成功' :
            ('失败·' + (lastError || '').slice(0, 60))));
      });
    }).catch(function (e) {
      try {
        var f = fallbackShot((e && e.message) || 'capture failed');
        return Promise.resolve(upload(f, cmd.id)).then(function () {
          ack(cmd.id, 'done', '截图异常已回报：' + String((e && e.message) || '').slice(0, 60));
        });
      } catch (e2) {
        ack(cmd.id, 'failed', '截图完全失败：' + String((e && e.message) || ''));
      }
    });
  }

  /* ---- API 4：处理后台指令（poll 与 push 双通道，按 id 去重）---- */
  function handle(list) {
    if (!CFG.enabled || !list || !list.length) return;
    for (var i = 0; i < list.length; i++) {
      try { runCommand(list[i]); } catch (e) {}
    }
  }

  /* ---- API 5：领取指令（独立于日志开关；日志关闭时截图仍可用）---- */
  function tick() {
    if (!ID) return;
    safe(function () {
      fetch('/api/client-log/poll?client_id=' + encodeURIComponent(ID) +
            '&_=' + Date.now(), { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (!d || !d.ok) return;
          CFG.enabled = d.shot_enabled !== false;
          CFG.max_kb = num(d.shot_max_kb, CFG.max_kb);
          handle(d.commands);
        }).catch(function () {});
    });
  }

  setTimeout(tick, 1500);
  setInterval(tick, POLL_MS);

  return {
    id: ID, cfg: CFG,
    capture: capture, upload: upload, handle: handle, tick: tick,
    collectInfo: collectInfo,
    status: function () {
      return { id: ID, enabled: CFG.enabled, shots: shotCount,
               lastShotAt: lastShotAt, lastError: lastError,
               commandsSeen: Object.keys(seen).length };
    }
  };
})();

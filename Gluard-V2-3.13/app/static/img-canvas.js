/* img-canvas.js — 图片呈现层：用 fetch→createImageBitmap→canvas 替代 <img>
 *
 * 背景（广告机 2026-11-17 实证）：
 *   老 Android 7.1.2 内核浏览器的 <img> 解码位图长跑后坏掉 → 图片变绿，
 *   且状态写进 profile（重启无效、清数据才好）；而 <video>/<canvas> 走另一条
 *   渲染路径，同样长跑不绿。故饮食缩略图、轮播自定义图改走 canvas 2D。
 *
 * 关键约束：云端饮食图是外链且无 CORS 头，浏览器 fetch 会被拦 →
 *   统一经同源代理 /api/carousel/image?u=<原url> 取字节，再 createImageBitmap 解码。
 *   全程不创建 <img> HTMLImageElement（降级路径的 new Image() 不插入 DOM）。
 *
 * 边界：只处理 <canvas data-img-src>，不碰视频/截图/其它 canvas。
 *   失败时保留 canvas 占位背景（显示灰块而非绿图），不入 DOM、不刷屏。
 */
(function () {
  'use strict';

  var PROXY = '/api/carousel/image?u=';
  var MAX_PARALLEL = 4;
  var stat = { ok: 0, fail: 0, queued: 0, running: 0 };
  var queue = [];
  var running = 0;

  function clog(msg) {
    try { window.__CLOG__ && window.__CLOG__.log && window.__CLOG__.log('[img2canvas] ' + msg); }
    catch (e) {}
  }

  /* 按图片原始比例设置 canvas 尺寸（轮播自定义图用，避免拉伸/裁剪） */
  function sizeByBitmap(cv, bmp) {
    if (cv.getAttribute('data-img-size') !== '1') return;
    var w = Math.max(1, bmp.width || 640);
    var h = Math.max(1, bmp.height || 360);
    var scale = Math.min(1, 800 / w);   // 上限 800px，防止超大图把 canvas 撑爆
    cv.width = Math.round(w * scale);
    cv.height = Math.round(h * scale);
  }

  /* cover 裁剪：与 <img object-fit:cover> 视觉一致（缩略图用） */
  function drawCover(ctx, bmp, w, h) {
    var iw = Math.max(1, bmp.width || w);
    var ih = Math.max(1, bmp.height || h);
    var scale = Math.max(w / iw, h / ih);
    var sw = w / scale, sh = h / scale;
    ctx.drawImage(bmp, (iw - sw) / 2, (ih - sh) / 2, sw, sh, 0, 0, w, h);
  }

  function paint(cv, bmp) {
    var ctx = cv.getContext('2d');
    if (!ctx) throw new Error('no 2d context');
    sizeByBitmap(cv, bmp);
    var w = cv.width, h = cv.height;
    ctx.clearRect(0, 0, w, h);
    if (cv.getAttribute('data-img-size') === '1') {
      ctx.drawImage(bmp, 0, 0, w, h);   // 完整比例显示
    } else {
      drawCover(ctx, bmp, w, h);        // 缩略图 cover
    }
    cv.setAttribute('data-img-done', '1');
    stat.ok++;
  }

  /* 主路径：createImageBitmap(blob) —— 完全不创建 <img> 元素 */
  function decodeBitmap(blob) {
    if (typeof createImageBitmap === 'function') return createImageBitmap(blob);
    // 降级：老浏览器无 createImageBitmap 时用不插入 DOM 的 Image 对象 + ObjectURL。
    // 注意这条仍走解码器，只是绕开 DOM <img> 的合成路径；仅作为能力兜底。
    return new Promise(function (resolve, reject) {
      var url;
      try { url = URL.createObjectURL(blob); }
      catch (e) { reject(e); return; }
      var im = new Image();
      im.onload = function () { resolve(im); };
      im.onerror = function () { reject(new Error('image decode failed')); };
      im.src = url;
    });
  }

  function process(job) {
    var cv = job.cv, src = job.src;
    return fetch(PROXY + encodeURIComponent(src), { cache: 'force-cache' })
      .then(function (r) {
        if (!r.ok) throw new Error('proxy HTTP ' + r.status);
        return r.blob();
      })
      .then(function (blob) { return decodeBitmap(blob); })
      .then(function (bmp) {
        try { paint(cv, bmp); }
        finally { if (bmp && typeof bmp.close === 'function') bmp.close(); }
      })
      .catch(function (e) {
        stat.fail++;
        cv.setAttribute('data-img-err', String((e && e.message) || e).slice(0, 80));
        clog('fail ' + cv.getAttribute('data-img-err') + ' src=' + String(src).slice(0, 90));
      });
  }

  function pump() {
    while (running < MAX_PARALLEL && queue.length) {
      var job = queue.shift();
      running++;
      process(job).then(function () { running--; pump(); });
    }
    stat.queued = queue.length;
    stat.running = running;
  }

  window.__IMG_CANVAS__ = {
    /* 扫描 root 下所有待绘制的图片 canvas；返回新入队数量 */
    hydrate: function (root) {
      var scope = root || document;
      if (!scope || !scope.querySelectorAll) return 0;
      var list = scope.querySelectorAll('canvas[data-img-src]:not([data-img-done]):not([data-img-err])');
      var added = 0;
      for (var i = 0; i < list.length; i++) {
        var cv = list[i], src = cv.getAttribute('data-img-src');
        if (!src) continue;
        queue.push({ cv: cv, src: src });
        added++;
      }
      if (added) pump();
      return added;
    },
    status: function () {
      return { ok: stat.ok, fail: stat.fail, queued: queue.length, running: running };
    }
  };
})();

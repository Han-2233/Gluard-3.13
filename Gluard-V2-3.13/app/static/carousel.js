/* carousel.js — 轮播核心 + 启动引导
 * carouselCfg / escHtml / loadCarouselCfg / buildSlides（幻灯片由 /api/carousel 驱动），
 * showSlide / nextSlide / restartCarousel，以及页面底部启动引导。
 * 依赖：glucose-core/chart/render/page/data.js、diet.js、exercise.js 已先加载
 *       （提供 loadXxx / renderXxx / startXxxPoll；glucose 已按功能拆成多个 <20K 文件）。
 */

// ---------- info-col 定时轮播 ----------
// 设计要点：只切换 .slide 的显示/隐藏，绝不重建 #cards，
// 因此 renderCards() 由 WebSocket 驱动的实时刷新完全不受影响（隐藏时也在更新）。
const carouselCfg = { enabled: true, interval_ms: 10000, poll_ms: 60000, slides: [] };
let carouselTimer = null, carouselIdx = 0, carouselEls = [];
const slidesHost = document.getElementById('slides-extra');
const dotsHost = document.getElementById('carousel-dots');

function escHtml(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
  });
}

async function loadCarouselCfg() {
  var U = window.__UI_WORK__, cfgSig = '';
  try {
    const resp = await fetch('/api/carousel');
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const d = await resp.json();
    if (!d || !d.ok) throw new Error('bad payload');
    carouselCfg.enabled = !!d.enabled;
    carouselCfg.interval_ms = d.interval_ms || 10000;
    carouselCfg.slides = d.slides || [];
    // 云端三接口数据拉取间隔（后台可改，默认 60s；这是「间隔」不是一次性延时）。
    // 注意：故意不把 poll_ms 计入 cfgSig —— 改间隔只需重建定时器，不必重建整页 DOM。
    const cfgPoll = parseInt(d.poll_ms, 10);
    if (!isNaN(cfgPoll) && cfgPoll >= 5000 && cfgPoll <= 3600000) {
      carouselCfg.poll_ms = cfgPoll;
    }
    // 列表条数以后台配置为准（默认 10，合法区间 1~50，异常值用兜底）
    const cfgLimit = parseInt(d.list_limit, 10);
    if (!isNaN(cfgLimit) && cfgLimit >= 1 && cfgLimit <= 50) {
      LIST_MAX = cfgLimit;
    }
    cfgSig = U.sig([d.enabled, d.interval_ms, d.list_limit, d.slides]);
  } catch (e) {
    // 拉取失败 → 降级为「不轮播，只显示在场人员」，页面不白屏
    carouselCfg.enabled = false;
    carouselCfg.slides = [];
    cfgSig = 'error';
  }
  // 关键优化：60s 复查时配置通常完全没变。原实现每次都重建 DOM、强制重绘
  // 大 SVG、4 次强制重排，实测让低端广告牌主线程阻塞 8~11s，连带拖垮
  // WebRTC 解码与 STUN keepalive。指纹未变就什么都不做；三组云数据由
  // 各自轮询负责（间隔后台可配，默认 60s），这里也不重复拉取。配置真变化时仍完整重建。
  if (!U.shouldRebuild('carouselCfg', cfgSig)) {
    // 配置未变，也要校正轮询间隔：poll_ms 故意不计入 cfgSig（改间隔不该重建整页），
    // 故每次复查都把后台间隔喂给三个 start；内部幂等，间隔没变则不会重置定时器计时。
    startBloodPoll(carouselCfg.poll_ms);
    startDietPoll(carouselCfg.poll_ms);
    startExercisePoll(carouselCfg.poll_ms);
    return;
  }
  await loadBlood();     // 先取血糖数据（失败仅降级，不阻断轮播）——首次立即拉取，与轮询间隔无关
  await loadDiet();      // 再取饮食数据（与血糖共用同一监测对象；失败仅降级）
  await loadExercise();  // 运动数据（与血糖/饮食共用同一监测对象；失败仅降级）
  U.measure('buildSlides', function () { buildSlides(); });
  U.measure('restartCarousel', function () { restartCarousel(); });
  startBloodPoll(carouselCfg.poll_ms);      // 启动血糖轮询（间隔由后台下发，默认 60s；内部幂等）
  startDietPoll(carouselCfg.poll_ms);       // 饮食页同样按后台间隔拉取
  startExercisePoll(carouselCfg.poll_ms);   // 运动页同样按后台间隔拉取
  // 幻灯片建完后做一次整页高度兜底（此时 DOM 才完整，尺寸可测）
  U.measure('fitPageHeight', function () { fitPageHeightLoop(4); });
}

function buildSlides() {
  // 说明：/api/carousel 只返回「已启用」的幻灯片，所以不在列表里的页一律隐藏，
  // 后台在「轮播设置」里点开关即可单独启用/停用某一页。
  const list = carouselCfg.slides || [];
  // 只构建非 persons 的幻灯片；persons 页沿用 DOM 中已有节点（保证实时不断流）
  const extra = list.filter(s => s.type !== 'persons');
  if (slidesHost) {
    slidesHost.innerHTML = extra.map(function (s) {
      // 血糖页：容器固定，内容由 bloodData 渲染（已有缓存则立刻填充，避免 60s 复查时闪「加载中」）
      if (s.type === 'glucose') {
        return '<section class="slide" data-slide-id="' + escHtml(s.id) + '">' +
          '<div class="glucose-box" data-glucose="1">' + glucoseBoxHtml() + '</div></section>';
      }
      // 饮食页：与血糖同款（监测对象 + 同步时间 + 实时轮询），内容由 dietData 渲染
      if (s.type === 'diet') {
        return '<section class="slide" data-slide-id="' + escHtml(s.id) + '">' +
          '<div class="diet-box" data-diet="1">' + dietBoxHtml() + '</div></section>';
      }
      // 运动页：与血糖/饮食同款，内容由 exerciseData 渲染
      if (s.type === 'exercise') {
        return '<section class="slide" data-slide-id="' + escHtml(s.id) + '">' +
          '<div class="exercise-box" data-exercise="1">' + exerciseBoxHtml() + '</div></section>';
      }
      // 图片改 canvas 呈现（同饮食缩略图：绕开老浏览器 <img> 变绿）；
      // data-img-size=1 → img-canvas.js 按原图比例设置 canvas 尺寸，完整显示不裁剪
      const img = s.image_url
        ? '<canvas data-img-src="' + escHtml(s.image_url) + '" data-img-size="1" width="640" height="360" class="w-full h-auto rounded-lg mb-2 bg-slate-700"></canvas>' : '';
      const body = String(s.body || '').split('\n')
        .map(function (l) { return '<p class="text-sm text-slate-300 leading-relaxed">' + escHtml(l) + '</p>'; })
        .join('');
      return '<section class="slide" data-slide-id="' + escHtml(s.id) + '">' +
        '<div class="rounded-lg bg-slate-800 p-4 border border-slate-700">' +
        '<h2 class="text-sm font-semibold text-slate-400 mb-2">' + escHtml(s.title) + '</h2>' +
        img + body + '</div></section>';
    }).join('');
  }
  // 「在场人员」是 DOM 固定节点：后台停用（列表里不含 persons）时整页隐藏
  const personsOn = list.some(function (s) { return s.type === 'persons'; });
  const enabledIds = {};
  list.forEach(function (s) { enabledIds[String(s.id)] = 1; });
  const all = Array.prototype.slice.call(document.querySelectorAll('#slides .slide'));
  all.forEach(function (el) {
    const isPersons = el.getAttribute('data-slide') === 'persons';
    const on = isPersons ? personsOn : !!enabledIds[String(el.getAttribute('data-slide-id'))];
    el.classList.toggle('slide-off', !on);
  });
  carouselEls = all.filter(function (el) { return !el.classList.contains('slide-off'); });
  // 兜底：全部停用时不要白屏 —— 固定显示在场人员页
  if (!carouselEls.length) {
    const p = all.filter(function (el) { return el.getAttribute('data-slide') === 'persons'; })[0];
    if (p) { p.classList.remove('slide-off'); carouselEls = [p]; }
  }
  if (dotsHost) {
    dotsHost.innerHTML = carouselEls.length > 1
      ? carouselEls.map(function () { return '<i></i>'; }).join('') : '';
  }
  // 幻灯片容器刚被重建 → 强制重绘血糖图表，并重新挂尺寸监听
  drawGlucoseCharts(true);
  bindChartResize();
  // 新重建的图片 canvas 需要重新喂图（innerHTML 会丢弃已绘制像素）
  if (window.__IMG_CANVAS__) window.__IMG_CANVAS__.hydrate(slidesHost);
}

// ---------- 轮播切换 + 启动引导 ----------

function showSlide(i) {
  carouselEls.forEach(function (el, k) { el.classList.toggle('active', k === i); });
  if (dotsHost) {
    Array.prototype.forEach.call(dotsHost.children, function (d, k) {
      d.classList.toggle('on', k === i);
    });
  }
  // 从隐藏切到可见时容器尺寸才 > 0，此时才需要补画血糖图表。
  // 原先每 10s 切页都 force 重绘整个 SVG（绕过尺寸签名缓存），是低端设备
  // 主线程阻塞的主要来源之一；现按尺寸变化决策，内容不变就不重绘。
  window.__UI_WORK__.measure('chartRedraw', function () { drawGlucoseCharts(false); });
}

function nextSlide() {
  if (carouselEls.length < 2) return;
  carouselIdx = (carouselIdx + 1) % carouselEls.length;
  showSlide(carouselIdx);
}

function restartCarousel() {
  if (carouselTimer) { clearInterval(carouselTimer); carouselTimer = null; }
  if (!carouselEls.length) return;
  // 停用或索引越界则回到第 1 页；否则保持当前页，避免每分钟复查时跳回开头
  if (!carouselCfg.enabled || carouselIdx >= carouselEls.length) carouselIdx = 0;
  showSlide(carouselIdx);
  // 关闭轮播 或 只有 1 页 → 停在当前页不切换
  if (!carouselCfg.enabled || carouselEls.length < 2) return;
  carouselTimer = setInterval(nextSlide, Math.max(3000, carouselCfg.interval_ms));
}

loadCarouselCfg();
setInterval(loadCarouselCfg, 60000);   // 每 60s 复查：后台改间隔后免刷新自动生效
window.__INIT_PHASE__ = 'complete';    // 整个脚本块执行完毕
window.__APP_TAIL_OK__ = true;   // 诊断探针：标记整个脚本块完整执行完毕

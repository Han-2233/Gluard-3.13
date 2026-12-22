/* glucose-page.js — 图表重绘调度 + 整页高度兜底（拆分自 glucose.js，按功能） */
// ---- 图表绘制调度 ----
// 图表按容器真实像素绘制，所以容器尺寸一变（含浏览器缩放、横竖屏切换）就必须重绘。
let _chartRO = null, _chartSig = '', _chartTimer = null;

function drawGlucoseCharts(force) {
  if (!bloodData) return;
  const hosts = document.querySelectorAll('.glucose-chart[data-chart="1"]');
  if (!hosts.length) return;
  const low = (bloodData.thresholds && bloodData.thresholds.low) || 3.9;
  const high = (bloodData.thresholds && bloodData.thresholds.high) || 7.8;
  const sizes = [];
  Array.prototype.forEach.call(hosts, function (el) {
    const w = el.clientWidth, h = el.clientHeight;
    if (w && h) sizes.push([el, w, h]);   // 尺寸为 0 = 该页处于隐藏态，等切到时再画
  });
  if (!sizes.length) return;
  const sig = sizes.map(function (s) { return s[1] + 'x' + s[2]; }).join(';');
  // 尺寸未变且非强制 → 跳过（同时避免 ResizeObserver 自触发死循环）
  if (!force && sig === _chartSig) return;
  _chartSig = sig;
  sizes.forEach(function (s) {
    s[0].innerHTML = buildGlucoseChart(bloodData.records, bloodData.prev_records, low, high, s[1], s[2]);
  });
}

function bindChartResize() {
  if (_chartRO) { try { _chartRO.disconnect(); } catch (e) { /* noop */ } _chartRO = null; }
  const hosts = document.querySelectorAll('.glucose-chart[data-chart="1"]');
  if (!hosts.length || typeof ResizeObserver === 'undefined') return;
  // 用 force=false：只有尺寸真的变了才重绘，避免"改 innerHTML → 触发观察 → 再改"的循环
  _chartRO = new ResizeObserver(function () { drawGlucoseCharts(false); });
  Array.prototype.forEach.call(hosts, function (el) { _chartRO.observe(el); });
}

/* ---- 整页高度兜底：任何视口下圆点必须在屏幕内 ----
   CSS 高度链（body→page→main-grid→video/info-col→#slides）已保证常规场景收敛，
   但仍有兜底场景：旧内核不支持 flex 子项 min-height:0、flex 链上的硬底
   （#slides min-height、图片 max-height）叠加超出小视口、100vh 在带工具条的
   浏览器里偏大等。这里做最后一道保险：检测整页是否被拉长（docScroll>0），
   是则按溢出量线性压缩视频图片高度、并清掉 #slides 的 min-height 硬底，
   直到整页一屏装下（最多迭代几次，必然收敛——图片压到 60px 时剩余全是
   固定高度的头部/概览条/圆点，任何 ≥300px 高的视口都装得下）。
   不溢出时清除所有兜底样式，恢复正常高度策略。 */
function fitPageHeight() {
  const doc = document.documentElement;
  const img = document.querySelector('.video-col img');
  const slides = document.getElementById('slides');
  let over = doc.scrollHeight - doc.clientHeight;
  if (over <= 0) {
    if (img) img.style.maxHeight = '';
    if (slides) slides.style.minHeight = '';
    return;
  }
  if (slides) slides.style.minHeight = '0px';
  if (img) {
    const h = img.getBoundingClientRect().height;
    if (h > 60) {
      img.style.maxHeight = Math.max(60, Math.round(h - over - 8)) + 'px';
    }
  }
}
// 连续迭代几次，压缩图片后布局变化可能还有残留溢出
function fitPageHeightLoop(n) {
  fitPageHeight();
  if (n > 1 && document.documentElement.scrollHeight > document.documentElement.clientHeight + 1) {
    if (window.requestAnimationFrame) requestAnimationFrame(function () { fitPageHeightLoop(n - 1); });
    else setTimeout(function () { fitPageHeightLoop(n - 1); }, 50);
  }
}

// 浏览器缩放 / 窗口尺寸变化 → 防抖重绘 + 高度兜底
window.addEventListener('resize', function () {
  if (_chartTimer) clearTimeout(_chartTimer);
  _chartTimer = setTimeout(function () {
    drawGlucoseCharts(true);
    fitPageHeightLoop(4);
  }, 150);
});
// 视频流首帧到达 / 页面加载完成 → 图片高度可能变化，补一次兜底
(function () {
  const vimg = document.querySelector('.video-col img');
  if (vimg) vimg.addEventListener('load', function () { fitPageHeightLoop(4); });
})();
window.addEventListener('load', function () { fitPageHeightLoop(4); });

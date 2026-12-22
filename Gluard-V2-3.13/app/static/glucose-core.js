/* glucose-core.js — 血糖页：状态变量 + 辅助函数（拆分自 glucose.js，classic script 共享全局作用域，按功能拆分） */
function glucoseLevel(v, low, high) {
  if (v == null || isNaN(v)) return { cls: 'none', text: '暂无数据' };
  if (v < low)  return { cls: 'low',    text: '偏低' };
  if (v > high) return { cls: 'high',   text: '偏高' };
  return { cls: 'normal', text: '正常' };
}

function fmtClock(dt) {
  function p(n) { return ('0' + n).slice(-2); }
  return p(dt.getHours()) + ':' + p(dt.getMinutes()) + ':' + p(dt.getSeconds());
}

// 仅刷新「同步时间」文案与状态点，不重绘整张图表（数据未变时使用，避免闪烁/重绘浪费）
function updateGlucoseSync() {
  const txt = bloodRefreshing ? '更新中…'
    : (bloodSyncAt ? ('同步 ' + fmtClock(bloodSyncAt)) : '同步中…');
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-glucose="1"] .glucose-sync-time'),
    function (el) { el.textContent = txt; }
  );
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-glucose="1"] .glucose-sync'),
    function (el) {
      el.classList.toggle('is-err', false);
      el.classList.toggle('is-refresh', !!bloodRefreshing);
    }
  );
}

// 数据缓存：容器可能尚未生成（首屏）或每 60s 被重建，缓存后随时可重渲染，不会闪「加载中」
var bloodData = null;
var bloodErr = '';
var bloodSyncAt = null;   // 最近一次成功同步的时间（用于「同步时间」展示）
var bloodSig = '';        // 数据指纹：未变化时不重绘图表，仅刷新同步时间
var bloodLoading = false; // 防止轮询与复查并发重叠请求
var bloodRefreshing = false; // 刷新中（仅用于"更新中…"角标，绝不据此判失败）

// 记录时间 → 当日分钟数（0~1440）：把「当日 / 前一日」两条曲线对齐到同一条 24h 时间轴
function timeToMinutes(t) {
  const m = String(t || '').match(/(\d{1,2}):(\d{2})/);
  if (!m) return null;
  const v = parseInt(m[1], 10) * 60 + parseInt(m[2], 10);
  return (isNaN(v) || v < 0 || v > 1440) ? null : v;
}

/* diet.js — 饮食页（云端 gluard 数据，实时轮询） */

// ---------- 饮食页（云端 gluard 数据，实时轮询）----------
// 说明：数据来自 /api/carousel/diet（后端代理云端 /external/diet），
// 与血糖页共用同一个「监测对象」；按后台间隔拉取（默认 60s）并显示「同步时间」。
// 数据指纹未变时不重建列表 DOM，仅刷新同步时间，避免滚动位置跳动与闪烁。
var dietData = null;
var dietErr = '';
var dietSyncAt = null;    // 最近一次成功同步的时间
var dietSig = '';         // 数据指纹：日期 + 记录 ids；未变化则只刷新同步时间
var dietLoading = false;  // 防止轮询与复查并发重叠请求
var dietRefreshing = false; // 刷新中（仅用于"更新中…"角标，绝不据此判失败）

// 记录时间（2026-10-25 07:30:00）→ HH:MM
function fmtHm(t) {
  const s = String(t || '');
  const m = s.match(/(\d{1,2}):(\d{2})/);
  if (!m) return (s.slice(0, 10) || '--');
  return ('0' + m[1]).slice(-2) + ':' + m[2];
}

// 饮食/运动列表固定显示「最近 N 条」记录（N 由后台「轮播设置 → 饮食/运动列表条数」
// 配置，随 /api/carousel 下发，默认 10；此处为接口未就绪时的兜底值）。
// 条数不随屏幕高度变化，容器放不下时由列表自身滚动查看
// （.diet-list / .exercise-list 均为 overflow:auto），保证大小屏看到的内容一致。
var LIST_MAX = 10;

// 记录时间（2026-10-25 07:30:00）→ 10-25 07:30
// 列表取「最近有数据的若干条」时会跨天，必须带上具体日期才看得出是哪天
function fmtMdHm(t) {
  const s = String(t || '');
  const d = s.slice(0, 10);
  const hm = fmtHm(s);
  if (!d) return hm;
  const md = d.length >= 10 ? d.slice(5) : d;
  return md + (hm && hm !== '--' ? ' ' + hm : '');
}

// 仅刷新「同步时间」文案与状态点，不重建列表
function updateDietSync() {
  const txt = dietRefreshing ? '更新中…'
    : (dietSyncAt ? ('同步 ' + fmtClock(dietSyncAt)) : '同步中…');
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-diet="1"] .diet-sync-time'),
    function (el) { el.textContent = txt; }
  );
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-diet="1"] .diet-sync'),
    function (el) {
      el.classList.toggle('is-err', false);
      el.classList.toggle('is-refresh', !!dietRefreshing);
    }
  );
}

// 饮食页 HTML：监测对象 + 同步时间 → 总热量 → 最近若干条餐次列表
function renderDietHtml(d) {
  const st = (d && d.stats) || {};
  // 固定取「最近有数据的 LIST_MAX 条」（可跨天），不随屏幕高度增减；
  // 数据不足 5 条时按实际条数显示，顶部徽标同步标注
  const records = ((d && d.records) || []).slice(0, LIST_MAX);
  const uname = (d.user_name && String(d.user_name).trim())
    ? d.user_name : ('用户 #' + (d.user_id != null ? d.user_id : '?'));
  const syncTxt = dietRefreshing ? '更新中…'
    : (dietSyncAt ? ('同步 ' + fmtClock(dietSyncAt)) : '同步中…');

  const total = Number(st.total_energy) || 0;
  // 列表固定「最近 N 条」（N = LIST_MAX，数据不足时按实际条数），徽标标注条数而非单日日期
  const badgeTxt = records.length ? ('最近 ' + records.length + ' 次') : '暂无记录';
  const listTitle = '最近餐次记录';

  const items = records.length ? records.map(function (r) {
    const foods = r.food_summary
      || ((r.foods || []).map(function (f) { return f.name; }).join('、'))
      || '未记录食材';
    const en = Number(r.energy_intake) || 0;
    // 图片改 canvas 呈现（老广告机 <img> 解码位图长跑会变绿，canvas 走另一条路径不绿）。
    // data-img-src 由 img-canvas.js 用 fetch→createImageBitmap→canvas 绘制，全程不建 <img>。
    const img = r.image_url
      ? '<canvas class="diet-thumb" width="54" height="54" data-img-src="' + escHtml(r.image_url) + '"></canvas>'
      : '<div class="diet-thumb is-ph">无图</div>';
    const remark = r.remark
      ? '<div class="diet-remark">' + escHtml(r.remark) + '</div>' : '';
    return [
      '<div class="diet-item">',
      img,
      '<div class="diet-body">',
      '  <div class="diet-row1">',
      '    <span class="diet-mealtype">' + escHtml(r.meal_type || '未分类') + '</span>',
      '    <span class="diet-time">' + escHtml(fmtMdHm(r.meal_time)) + '</span>',
      '  </div>',
      '  <div class="diet-foods">' + escHtml(foods) + '</div>',
      remark,
      '</div>',
      '<div class="diet-energy">',
      '  <div class="e">' + (en ? Math.round(en) : '--') + '</div>',
      '  <div class="u">kcal</div>',
      '</div>',
      '</div>',
    ].join('');
  }).join('') : '<div class="diet-empty">暂无饮食记录</div>';

  return [
    '<div class="diet-head">',
    '  <div class="diet-toprow">',
    '    <span class="diet-user"><b>监测对象</b>' + escHtml(uname) + '</span>',
    '    <span class="diet-sync' + (dietErr ? ' is-err' : '') + (dietRefreshing ? ' is-refresh' : '') + '">',
    '      <i class="dot"></i><span class="diet-sync-time">' + escHtml(syncTxt) + '</span>',
    '    </span>',
    '  </div>',
    '  <div class="diet-valuerow">',
    '    <span class="diet-value">' + Math.round(total) + '</span>',
    '    <span class="diet-unit">kcal</span>',
    '    <span class="diet-badge">' + escHtml(badgeTxt) + '</span>',
    '  </div>',
    '</div>',
    '<div class="diet-card">',
    '  <div class="diet-card-title">' + escHtml(listTitle) + '</div>',
    '  <div class="diet-list">' + items + '</div>',
    '</div>',
  ].join('');
}

// 供 buildSlides 生成容器时直接调用：有缓存就渲染，没有则显示占位
function dietBoxHtml() {
  if (dietData) return renderDietHtml(dietData);
  if (dietErr) return '<div class="diet-empty">' + escHtml(dietErr) + '</div>';
  return '<div class="diet-empty">饮食数据加载中…</div>';
}

function renderDietIntoAll() {
  const boxes = document.querySelectorAll('[data-diet="1"]');
  if (!boxes.length) return;
  const html = dietBoxHtml();
  Array.prototype.forEach.call(boxes, function (b) {
    b.innerHTML = html;
    // 新重建的 canvas 需要重新喂图（innerHTML 会丢弃已绘制像素）
    if (window.__IMG_CANVAS__) window.__IMG_CANVAS__.hydrate(b);
  });
}

async function loadDiet() {
  if (dietLoading) return;
  dietLoading = true;
  const hadData = !!dietData;
  dietRefreshing = hadData;            // 有数据时本次刷新显示"更新中…"角标
  if (dietRefreshing) updateDietSync();   // 立即把同步时间切到"更新中…"（不重建列表）
  try {
    const resp = await fetch('/api/carousel/diet?limit=' + LIST_MAX, { cache: 'no-store' });
    let d = null;
    if (resp.ok) { try { d = await resp.json(); } catch (_) { d = null; } }  // 非 JSON（502/504 HTML）不抛异常
    if (d && d.ok) {
      dietData = d;
      dietErr = '';
      dietSyncAt = new Date();
      dietRefreshing = false;          // 即将重绘，收起"更新中…"
      // 指纹：日期 + 各记录 id/时间；未变化则只刷新同步时间，避免列表被重建
      const nsig = (d.date || '') + '|' + (d.start_date || '') + '|' + (d.mode || '') + '|' +
        ((d.records || []).map(function (r) {
          return (r.id || '') + '@' + (r.meal_time || '');
        }).join(','));
      if (nsig === dietSig) {
        updateDietSync();
      } else {
        dietSig = nsig;
        renderDietIntoAll();
      }
    } else {
      // 后端 ok:false / 非 200 / 非 JSON：视为瞬时异常，不判失败、不清已有数据
      dietRefreshing = false;
      if (!dietData) dietErr = '';     // 首次未成功：保持"加载中…"，绝不显示"失败"
      else updateDietSync();           // 有数据：仅恢复同步时间，画面不翻"失败"
    }
  } catch (e) {
    // 网络错误 / 解析失败：一律当瞬时，保持加载态，不清数据（不再主动超时断开）
    dietRefreshing = false;
    if (!dietData) dietErr = '';       // 首次失败也不显示"失败"
    else updateDietSync();             // 有数据则保留，屏幕不翻"失败"
  } finally {
    dietRefreshing = false;
    dietLoading = false;
  }
}

// 饮食实时轮询：这是「间隔」语义——首次拉取由 carousel.js 的 loadCarouselCfg()
// 里 await loadDiet() 立即完成；这里只负责之后的周期性拉取。间隔由后台「轮播设置」
// 下发（默认 60s），改间隔后 startDietPoll 会按新值重建定时器；该页未启用时不发请求。
const DEFAULT_DIET_POLL_MS = 60000;
var DIET_POLL_MS = DEFAULT_DIET_POLL_MS;
var _dietTimer = null;      // 轮询定时器句柄
var _dietPollMs = 0;    // 当前定时器实际使用的间隔，用于判断是否需要重建
function startDietPoll(ms) {
  const want = (typeof ms === 'number' && ms >= 5000 && ms <= 3600000)
    ? ms : DEFAULT_DIET_POLL_MS;
  if (_dietTimer && _dietPollMs === want) return;   // 间隔未变：不重建，避免重置计时
  if (_dietTimer) { clearInterval(_dietTimer); _dietTimer = null; } // 间隔变了：按新值重建
  DIET_POLL_MS = want;
  _dietPollMs = want;
  _dietTimer = setInterval(function () {
    if (!document.querySelector('[data-diet="1"]')) return;
    loadDiet();
  }, DIET_POLL_MS);
}

/* exercise.js — 运动页（云端 gluard 数据，实时轮询） */

// ---------- 运动页（云端 gluard 数据，实时轮询）----------
// 数据来源 /api/carousel/exercise（后端代理云端 /external/exercise），
// 与血糖、饮食共用同一个「监测对象」；按后台间隔拉取（默认 60s）并显示「同步时间」。
// 数据指纹未变时不重建列表 DOM，仅刷新同步时间，避免滚动位置跳动与闪烁。
var exerciseData = null;
var exerciseErr = '';
var exerciseSyncAt = null;    // 最近一次成功同步的时间
var exerciseSig = '';         // 数据指纹：日期 + 记录 ids
var exerciseLoading = false;  // 防止轮询与复查并发重叠请求
var exerciseRefreshing = false; // 刷新中（仅用于"更新中…"角标，绝不据此判失败）

// 仅刷新「同步时间」文案与状态点，不重建列表
function updateExerciseSync() {
  const txt = exerciseRefreshing ? '更新中…'
    : (exerciseSyncAt ? ('同步 ' + fmtClock(exerciseSyncAt)) : '同步中…');
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-exercise="1"] .exercise-sync-time'),
    function (el) { el.textContent = txt; }
  );
  Array.prototype.forEach.call(
    document.querySelectorAll('[data-exercise="1"] .exercise-sync'),
    function (el) {
      el.classList.toggle('is-err', false);
      el.classList.toggle('is-refresh', !!exerciseRefreshing);
    }
  );
}

// 运动页 HTML：监测对象 + 同步时间 → 总消耗 → 统计三卡 → 运动记录列表
function renderExerciseHtml(d) {
  const st = (d && d.stats) || {};
  // 与饮食页一致：固定取「最近有数据的 LIST_MAX 条」（可跨天），不随高度增减
  const records = ((d && d.records) || []).slice(0, LIST_MAX);
  const uname = (d.user_name && String(d.user_name).trim())
    ? d.user_name : ('用户 #' + (d.user_id != null ? d.user_id : '?'));
  const syncTxt = exerciseRefreshing ? '更新中…'
    : (exerciseSyncAt ? ('同步 ' + fmtClock(exerciseSyncAt)) : '同步中…');

  const totalCalories = Number(st.total_calories) || 0;
  // 与饮食页一致：固定「最近 N 条」（N = LIST_MAX，数据不足时按实际条数），徽标标注条数
  const badgeTxt = records.length ? ('最近 ' + records.length + ' 次') : '暂无记录';
  const listTitle = '最近运动记录';
  const totalDuration = Number(st.total_duration) || 0;
  const recCount = Number(st.record_count) || records.length;
  const byProject = st.by_project || {};
  // 项目分布：名称过长时退化成「N 种」，避免三卡里挤成一团
  const projKeys = Object.keys(byProject);
  let projTxt = '暂无';
  if (projKeys.length) {
    const brief = projKeys.slice(0, 3).map(function (k) {
      return k.length > 4 ? k.slice(0, 4) + '…' : k;
    }).join('/') + (projKeys.length > 3 ? (' 等' + projKeys.length + '种') : '');
    projTxt = brief.length > 12 ? (projKeys.length + ' 种') : brief;
  }

  const items = records.length ? records.map(function (r) {
    const list = r.exercises || [];
    const name = r.sport_summary
      || list.map(function (x) { return x.name; }).join('、')
      || '未记录项目';
    // 时长文案：各项可能单位不同，单位一致才合并显示总数
    const units = list.map(function (x) { return x.unit || '分钟'; });
    const sameUnit = units.length && units.every(function (u) { return u === units[0]; });
    const durTxt = sameUnit
      ? (Math.round(sumDuration(list) * 10) / 10) + ' ' + units[0]
      : list.map(function (x) { return (x.duration || 0) + ' ' + (x.unit || '分钟'); }).join(' + ');
    const hr = r.heart_rate || null;
    const hrTxt = hr && (hr.avg || hr.max)
      ? '<div class="exercise-meta">心率 ' + (hr.avg || '--') + ' bpm（最高 ' + (hr.max || '--') + '）</div>'
      : '';
    const remark = r.remark
      ? '<div class="exercise-remark">' + escHtml(r.remark) + '</div>' : '';
    const kcal = Number(r.total_calories) || 0;
    // 左侧用项目首字做图标块：与饮食页缩略图同尺寸，保证各行左边界对齐
    const firstChar = String(name).charAt(0) || '运';
    return [
      '<div class="exercise-item">',
      '<div class="exercise-icon">' + escHtml(firstChar) + '</div>',
      '<div class="exercise-body">',
      '  <div class="exercise-row1">',
      '    <span class="exercise-time">' + escHtml(fmtMdHm(r.exercise_time)) + '</span>',
      '  </div>',
      '  <div class="exercise-name">' + escHtml(name) + '</div>',
      '  <div class="exercise-meta">时长 ' + escHtml(durTxt) + '</div>',
      hrTxt,
      remark,
      '</div>',
      '<div class="exercise-energy">',
      '  <div class="e">' + (kcal ? Math.round(kcal) : '--') + '</div>',
      '  <div class="u">kcal</div>',
      '</div>',
      '</div>',
    ].join('');
  }).join('') : '<div class="exercise-empty">暂无运动记录</div>';

  return [
    '<div class="exercise-head">',
    '  <div class="exercise-toprow">',
    '    <span class="exercise-user"><b>监测对象</b>' + escHtml(uname) + '</span>',
    '    <span class="exercise-sync' + (exerciseErr ? ' is-err' : '') + (exerciseRefreshing ? ' is-refresh' : '') + '">',
    '      <i class="dot"></i><span class="exercise-sync-time">' + escHtml(syncTxt) + '</span>',
    '    </span>',
    '  </div>',
    '  <div class="exercise-valuerow">',
    '    <span class="exercise-value">' + Math.round(totalCalories) + '</span>',
    '    <span class="exercise-unit">kcal</span>',
    '    <span class="exercise-badge">' + escHtml(badgeTxt) + '</span>',
    '  </div>',
    '</div>',
    '<div class="exercise-stats">',
    '  <div class="exercise-stat c-plain"><div class="k">' + recCount + '</div><div class="l">运动次数</div></div>',
    '  <div class="exercise-stat c-cyan"><div class="k">' + Math.round(totalDuration) + '</div><div class="l">总时长</div><div class="s">分钟</div></div>',
    '  <div class="exercise-stat c-green"><div class="k">' + projTxt + '</div><div class="l">项目分布</div></div>',
    '</div>',
    '<div class="exercise-card">',
    '  <div class="exercise-card-title">' + escHtml(listTitle) + '</div>',
    '  <div class="exercise-list">' + items + '</div>',
    '</div>',
  ].join('');
}

// 一条记录内所有运动项的时长合计（单位一致时才有意义，调用前已判断）
function sumDuration(list) {
  let s = 0;
  list.forEach(function (x) { s += Number(x.duration) || 0; });
  return s;
}

// 供 buildSlides 生成容器时直接调用：有缓存就渲染，没有则显示占位
function exerciseBoxHtml() {
  if (exerciseData) return renderExerciseHtml(exerciseData);
  if (exerciseErr) return '<div class="exercise-empty">' + escHtml(exerciseErr) + '</div>';
  return '<div class="exercise-empty">运动数据加载中…</div>';
}

function renderExerciseIntoAll() {
  const boxes = document.querySelectorAll('[data-exercise="1"]');
  if (!boxes.length) return;
  const html = exerciseBoxHtml();
  Array.prototype.forEach.call(boxes, function (b) {
    b.innerHTML = html;
  });
}

async function loadExercise() {
  if (exerciseLoading) return;
  exerciseLoading = true;
  const hadData = !!exerciseData;
  exerciseRefreshing = hadData;            // 有数据时本次刷新显示"更新中…"角标
  if (exerciseRefreshing) updateExerciseSync();   // 立即把同步时间切到"更新中…"（不重建列表）
  try {
    const resp = await fetch('/api/carousel/exercise?limit=' + LIST_MAX, { cache: 'no-store' });
    let d = null;
    if (resp.ok) { try { d = await resp.json(); } catch (_) { d = null; } }  // 非 JSON（502/504 HTML）不抛异常
    if (d && d.ok) {
      exerciseData = d;
      exerciseErr = '';
      exerciseSyncAt = new Date();
      exerciseRefreshing = false;          // 即将重绘，收起"更新中…"
      // 指纹：日期 + 各记录 id/时间；未变化则只刷新同步时间，避免列表被重建
      const nsig = (d.date || '') + '|' + (d.start_date || '') + '|' + (d.mode || '') + '|' +
        ((d.records || []).map(function (r) {
          return (r.id || '') + '@' + (r.exercise_time || '');
        }).join(','));
      if (nsig === exerciseSig) {
        updateExerciseSync();
      } else {
        exerciseSig = nsig;
        renderExerciseIntoAll();
      }
    } else {
      // 后端 ok:false / 非 200 / 非 JSON：视为瞬时异常，不判失败、不清已有数据
      exerciseRefreshing = false;
      if (!exerciseData) exerciseErr = '';  // 首次未成功：保持"加载中…"，绝不显示"失败"
      else updateExerciseSync();            // 有数据：仅恢复同步时间，画面不翻"失败"
    }
  } catch (e) {
    // 网络错误 / 解析失败：一律当瞬时，保持加载态，不清数据（不再主动超时断开）
    exerciseRefreshing = false;
    if (!exerciseData) exerciseErr = '';    // 首次失败也不显示"失败"
    else updateExerciseSync();              // 有数据则保留，屏幕不翻"失败"
  } finally {
    exerciseRefreshing = false;
    exerciseLoading = false;
  }
}

// 运动实时轮询：这是「间隔」语义——首次拉取由 carousel.js 的 loadCarouselCfg()
// 里 await loadExercise() 立即完成；这里只负责之后的周期性拉取。间隔由后台「轮播设置」
// 下发（默认 60s），改间隔后 startExercisePoll 会按新值重建定时器；该页未启用时不发请求。
const DEFAULT_EXERCISE_POLL_MS = 60000;
var EXERCISE_POLL_MS = DEFAULT_EXERCISE_POLL_MS;
var _exerciseTimer = null;  // 轮询定时器句柄
var _exercisePollMs = 0;    // 当前定时器实际使用的间隔，用于判断是否需要重建
function startExercisePoll(ms) {
  const want = (typeof ms === 'number' && ms >= 5000 && ms <= 3600000)
    ? ms : DEFAULT_EXERCISE_POLL_MS;
  if (_exerciseTimer && _exercisePollMs === want) return;   // 间隔未变：不重建，避免重置计时
  if (_exerciseTimer) { clearInterval(_exerciseTimer); _exerciseTimer = null; } // 间隔变了：按新值重建
  EXERCISE_POLL_MS = want;
  _exercisePollMs = want;
  _exerciseTimer = setInterval(function () {
    if (!document.querySelector('[data-exercise="1"]')) return;
    loadExercise();
  }, EXERCISE_POLL_MS);
}

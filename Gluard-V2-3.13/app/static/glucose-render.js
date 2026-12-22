/* glucose-render.js — 血糖页 HTML 渲染 + 注入容器（拆分自 glucose.js，按功能） */
// 血糖页 HTML（纯血糖信息：监测对象 + 同步时间 → 数值 → 24h 曲线 → 全天统计）
function renderGlucoseHtml(d) {
  const low = (d.thresholds && d.thresholds.low) || 3.9;
  const high = (d.thresholds && d.thresholds.high) || 7.8;
  const latest = d.latest || null;
  const lv = latest ? Number(latest.value) : null;
  const lvl = glucoseLevel(lv, low, high);
  const st = d.stats || {};
  const valTxt = (lv == null || isNaN(lv)) ? '--' : lv.toFixed(1);
  const uname = (d.user_name && String(d.user_name).trim())
    ? d.user_name : ('用户 #' + (d.user_id != null ? d.user_id : '?'));
  const syncTxt = bloodRefreshing ? '更新中…'
    : (bloodSyncAt ? ('同步 ' + fmtClock(bloodSyncAt)) : '同步中…');

  const stat = function (cls, k, l, s) {
    return '<div class="glucose-stat ' + cls + '">' +
      '<div class="k">' + k + '</div>' +
      '<div class="l">' + l + '</div>' +
      (s ? '<div class="s">' + s + '</div>' : '') + '</div>';
  };

  return [
    '<div class="glucose-head">',
    '  <div class="glucose-toprow">',
    '    <span class="glucose-user"><b>监测对象</b>' + escHtml(uname) + '</span>',
    '    <span class="glucose-sync' + (bloodErr ? ' is-err' : '') + (bloodRefreshing ? ' is-refresh' : '') + '">',
    '      <i class="dot"></i><span class="glucose-sync-time">' + escHtml(syncTxt) + '</span>',
    '    </span>',
    '  </div>',
    '  <div class="glucose-valuerow">',
    '    <span class="glucose-value is-' + lvl.cls + '">' + valTxt + '</span>',
    '    <span class="glucose-unit">mmol/L</span>',
    '    <span class="glucose-badge ' + lvl.cls + '">' + lvl.text + '</span>',
    '  </div>',
    '</div>',
    '<div class="glucose-card">',
    '  <div class="glucose-legend">',
    '    <span><i style="background:#64748b"></i>前日</span>',
    '    <span><i style="background:#2dd4bf"></i>当日</span>',
    '    <span><i style="background:#fb923c"></i>范围外</span>',
    '  </div>',
    '  <div class="glucose-chart" data-chart="1"></div>',
    '  <div class="glucose-range-note">健康范围 ' + low + '~' + high + ' mmol/L</div>',
    '</div>',
    '<div class="glucose-stats-title">全天统计</div>',
    '<div class="glucose-stats">',
    stat('c-teal', st.in_range_percent == null ? '--' : st.in_range_percent + '%', '达标时间', '占全天记录'),
    stat('c-plain', st.max_fluctuation == null ? '--' : st.max_fluctuation, '最大波动', 'mmol/L'),
    stat('c-orange', st.max_blood_sugar == null ? '--' : st.max_blood_sugar, '最高血糖', 'mmol/L'),
    stat('c-teal', st.min_blood_sugar == null ? '--' : st.min_blood_sugar, '最低血糖', 'mmol/L'),
    '</div>',
  ].join('');
}

// 供 buildSlides 生成容器时直接调用：有缓存就渲染，没有则显示占位
function glucoseBoxHtml() {
  if (bloodData) return renderGlucoseHtml(bloodData);
  if (bloodErr) return '<div class="glucose-empty">' + escHtml(bloodErr) + '</div>';
  return '<div class="glucose-empty">血糖数据加载中…</div>';
}

function renderBloodIntoAll() {
  const boxes = document.querySelectorAll('[data-glucose="1"]');
  if (!boxes.length) return;
  const html = glucoseBoxHtml();
  Array.prototype.forEach.call(boxes, function (b) { b.innerHTML = html; });
  drawGlucoseCharts(true);
  bindChartResize();   // 重建容器后旧的 .glucose-chart 已失效，重新挂尺寸监听
}

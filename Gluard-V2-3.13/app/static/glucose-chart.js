/* glucose-chart.js — 24h 血糖曲线 SVG 绘制（拆分自 glucose.js，按功能） */
/**
 * 24 小时血糖曲线（版式参照 gluard 用户端「监测」页）
 * - X 轴固定 00:00~24:00，因此前一日曲线可与当日重叠对比
 * - Y 轴 0~12 mmol/L（超出时向上取整到 5 的倍数），6 档刻度
 * - 3.9~7.8 为浅绿健康区间带；当日曲线按段着色：范围内青绿、超出范围橙
 */
// 关键：按容器的「真实 CSS 像素」1:1 绘制（viewBox 与 width/height 完全一致，不做等比缩放）。
// 旧版用固定 viewBox 680×250 + preserveAspectRatio=meet，容器宽高比一变就被居中缩放留白，
// 浏览器缩放 / 大屏不同分辨率下刻度标签会偏离网格线、甚至跑到坐标系外。
function buildGlucoseChart(records, prevRecords, low, high, w, h) {
  const cur = (records || []).filter(function (r) {
    return timeToMinutes(r.record_time) != null && !isNaN(Number(r.val));
  });
  if (cur.length < 2) {
    return '<div class="glucose-empty">暂无足够记录绘制趋势（需 ≥2 条）</div>';
  }

  const W = Math.max(260, Math.round(w || 640));
  const H = Math.max(130, Math.round(h || 210));

  // ---- Y 轴上下限随数据自适应（这是折线「偏下」的根因：旧版写死 0~12，
  //      而真实血糖多在 2.6~10.4，0 轴把整条线压在绘图区下半部）----
  // 自适应后折线更贴满绘图区、视觉上整体靠上；刻度自动吸附到整齐数值。
  const prevVals = (prevRecords || []).filter(function (r) {
    return timeToMinutes(r.record_time) != null && !isNaN(Number(r.val));
  }).map(function (r) { return Number(r.val); });
  const allV = cur.map(function (r) { return Number(r.val); }).concat(prevVals);
  const dMin = Math.min.apply(null, allV);
  const dMax = Math.max.apply(null, allV);
  const niceScale = function (lo, hi, n) {
    let range = (hi - lo) || 1;
    if (range < 4) { hi = lo + 4; range = 4; }            // 最小跨度，避免近平数据把图拉爆
    const rawStep = range / n;
    const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const norm = rawStep / mag;
    let step;
    if (norm < 1.5) step = 1 * mag;
    else if (norm < 3) step = 2 * mag;
    else if (norm < 7) step = 5 * mag;
    else step = 10 * mag;
    if (step < 0.5) step = 0.5;
    let nlo = Math.floor(lo / step) * step;
    let nhi = Math.ceil(hi / step) * step;
    if (nlo < 0) nlo = 0;                                  // 血糖无负值，下限不为负（保留低血糖可见性）
    return { min: nlo, max: nhi, step: step };
  };
  const sc = niceScale(dMin - 0.5, dMax + 0.5, H >= 180 ? 5 : (H >= 140 ? 4 : 3));
  const vmin = sc.min, vmax = sc.max;

  const fmtY = function (v) {
    return Math.abs(v - Math.round(v)) < 1e-6 ? String(Math.round(v)) : v.toFixed(1);
  };

  // ---- 边距按像素实算：左侧宽度取决于 Y 轴最长标签，保证标签一定在图内 ----
  const FS = 11;                                  // 刻度字号（真实 px，1:1 不再被缩放）
  const yTicks = [];
  for (let v = vmin; v <= vmax + 1e-6; v += sc.step) yTicks.push(Math.round(v * 100) / 100);
  const maxChars = Math.max.apply(null, yTicks.map(function (v) { return fmtY(v).length; }));
  const PL = Math.min(58, Math.max(26, Math.round(maxChars * FS * 0.62) + 10));
  const PR = 14, PT = 12, PB = 20;
  const plotW = Math.max(10, W - PL - PR);
  const plotH = Math.max(10, H - PT - PB);

  const px = function (min) { return PL + (min / 1440) * plotW; };
  const py = function (v) { return PT + plotH * (1 - (v - vmin) / (vmax - vmin)); };

  const svg = [];
  svg.push('<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img">');

  // 健康区间带（3.9~7.8）
  svg.push('<rect x="' + PL + '" y="' + py(high).toFixed(1) + '" width="' + plotW +
           '" height="' + Math.max(1, py(low) - py(high)).toFixed(1) +
           '" fill="#22c55e" opacity="0.10"/>');

  // Y 轴刻度线 + 标签
  yTicks.forEach(function (v) {
    const y = py(v).toFixed(1);
    svg.push('<line x1="' + PL + '" y1="' + y + '" x2="' + (PL + plotW) + '" y2="' + y +
             '" stroke="#1e293b" stroke-width="1"/>');
    svg.push('<text x="' + (PL - 6) + '" y="' + (py(v) + FS * 0.35).toFixed(1) +
             '" text-anchor="end" font-size="' + FS + '" fill="#94a3b8">' + fmtY(v) + '</text>');
  });

  // 阈值虚线（3.9 / 7.8）+ 右侧标注
  [low, high].forEach(function (t) {
    const y = py(t).toFixed(1);
    svg.push('<line x1="' + PL + '" y1="' + y + '" x2="' + (PL + plotW) + '" y2="' + y +
             '" stroke="#64748b" stroke-width="1" stroke-dasharray="5 4"/>');
    svg.push('<text x="' + (PL + plotW - 2) + '" y="' + (py(t) - 4).toFixed(1) +
             '" text-anchor="end" font-size="10" fill="#94a3b8">' + t + '</text>');
  });

  // 坐标轴（左边 + 下边），让"坐标系"边界明确
  svg.push('<line x1="' + PL + '" y1="' + PT + '" x2="' + PL + '" y2="' + (PT + plotH) +
           '" stroke="#334155" stroke-width="1"/>');
  svg.push('<line x1="' + PL + '" y1="' + (PT + plotH) + '" x2="' + (PL + plotW) + '" y2="' + (PT + plotH) +
           '" stroke="#334155" stroke-width="1"/>');

  // 前一日曲线（灰色，虚线感更弱，仅作对比）
  const prev = (prevRecords || []).filter(function (r) {
    return timeToMinutes(r.record_time) != null && !isNaN(Number(r.val));
  });
  if (prev.length >= 2) {
    const ppts = prev.map(function (r) {
      return px(timeToMinutes(r.record_time)).toFixed(1) + ',' + py(Number(r.val)).toFixed(1);
    }).join(' ');
    svg.push('<polyline points="' + ppts + '" fill="none" stroke="#64748b" stroke-width="1.6" ' +
             'stroke-linejoin="round" stroke-linecap="round" opacity="0.75"/>');
  }

  // 当日曲线：按「是否在正常范围」分段着色（范围内青绿 / 超出橙）
  const pts = cur.map(function (r) {
    return [px(timeToMinutes(r.record_time)), py(Number(r.val))];
  });
  const segs = [];
  let seg = null;
  for (let i = 0; i < pts.length; i++) {
    const v = Number(cur[i].val);
    const cls = (v < low || v > high) ? 'out' : 'in';
    if (!seg) { seg = { cls: cls, pts: [pts[i]] }; continue; }
    if (seg.cls === cls) {
      seg.pts.push(pts[i]);
    } else {
      seg.pts.push(pts[i]);                 // 上一段收尾到分界点
      segs.push(seg);
      seg = { cls: cls, pts: [pts[i]] };    // 新段自分界点起，保证曲线连续
    }
  }
  if (seg) segs.push(seg);
  segs.forEach(function (s) {
    const color = s.cls === 'out' ? '#fb923c' : '#2dd4bf';
    if (s.pts.length >= 2) {
      svg.push('<polyline points="' + s.pts.map(function (p) {
        return p[0].toFixed(1) + ',' + p[1].toFixed(1);
      }).join(' ') + '" fill="none" stroke="' + color + '" stroke-width="2.6" ' +
               'stroke-linejoin="round" stroke-linecap="round"/>');
    } else {
      svg.push('<circle cx="' + s.pts[0][0].toFixed(1) + '" cy="' + s.pts[0][1].toFixed(1) +
               '" r="2.6" fill="' + color + '" stroke="#0b1220" stroke-width="1.6"/>');
    }
  });

  // 末点强调（当前最新值）
  const lastV = Number(cur[cur.length - 1].val);
  const lastColor = (lastV < low || lastV > high) ? '#fb923c' : '#2dd4bf';
  const lpt = pts[pts.length - 1];
  svg.push('<circle cx="' + lpt[0].toFixed(1) + '" cy="' + lpt[1].toFixed(1) +
           '" r="4.2" fill="' + lastColor + '" stroke="#0b1220" stroke-width="1.6"/>');

  // X 轴刻度：00:00 / 06:00 / 12:00 / 18:00 / 24:00
  // 窄容器只标 4 档，避免时间标签互相重叠
  const xTicks = (plotW < 320) ? [0, 480, 960, 1440] : [0, 360, 720, 1080, 1440];
  xTicks.forEach(function (min, i) {
    const hh = ('0' + Math.floor(min / 60)).slice(-2);
    const anchor = i === 0 ? 'start' : (i === xTicks.length - 1 ? 'end' : 'middle');
    svg.push('<text x="' + px(min).toFixed(1) + '" y="' + (PT + plotH + 14) + '" text-anchor="' + anchor +
             '" font-size="' + FS + '" fill="#94a3b8">' + hh + ':00</text>');
  });
  svg.push('</svg>');
  return svg.join('');
}

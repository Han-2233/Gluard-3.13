/* =====================================================================
 * people.js — 在场人员卡片 + 注册归户 / 待认领 弹窗
 *   依赖 window.__UI_WORK__（throttle/same/measure）。本模块状态（cardsEl /
 *   ovCount / pending* 等）与其它模块互不共享，仅函数被 ws 的 onmessage 调用。
 * ===================================================================== */

const cardsEl = document.getElementById('cards');
const ovCount = document.getElementById('ov-count');
const ovCal = document.getElementById('ov-cal');
const ovDur = document.getElementById('ov-dur');
const pendingBadge = document.getElementById('pending-badge');
let currentPage = 1;   // 待认领当前页：只有打开弹窗才按页加载

const TYPE_ZH = {
  squat: '深蹲', pushup: '俯卧撑', jumping_jack: '开合跳',
  lunge: '弓步', bicep_curl: '弯举', situp: '仰卧起坐', other: '自由活动',
};

function fmtDur(sec) {
  const m = Math.floor(sec / 60), s = sec % 60;
  return String(m).padStart(2,'0') + ':' + String(s).padStart(2,'0');
}

function renderRoom(room) {
  ovCount.textContent = room.person_count ?? 0;
  ovCal.textContent = (room.total_calories ?? 0).toFixed(1);
  ovDur.textContent = fmtDur(room.session_duration_sec ?? 0);
}

const _renderCardsImpl = function (persons) {
  if (!persons || persons.length === 0) {
    cardsEl.innerHTML = '<div class="text-sm text-slate-500">暂无人员，检测到运动者后自动显示…</div>';
    return;
  }
  cardsEl.innerHTML = persons.map(p => {
    const ti = (p.track_id - 1) % 8;
    const m = p.motion || {};
    const type = TYPE_ZH[m.exercise_type] || m.exercise_type || '—';
    const intensity = Math.round((m.intensity_score || 0) * 100);
    const who = p.recognized && p.name ? p.name : ('未识别 #' + p.track_id);
    const tag = p.recognized
      ? '<span class="text-[10px] px-2 py-0.5 rounded bg-emerald-700 text-emerald-100">会员</span>'
      : (p.guest_id
          ? `<button onclick="openRegister(${p.guest_id},'${p.name || ''}')" class="text-[10px] px-2 py-0.5 rounded bg-indigo-600 hover:bg-indigo-500">注册为会员</button>`
          : '<span class="text-[10px] px-2 py-0.5 rounded bg-slate-700 text-slate-300">待识别</span>');
    return `
    <div class="card track-${ti} rounded-lg bg-slate-800 p-3">
      <div class="flex items-center justify-between">
        <div class="font-semibold">${who}</div>
        ${tag}
      </div>
      <div class="mt-1 flex items-center justify-between text-sm">
        <span class="text-slate-300">${type}</span>
        <span class="font-mono">×${m.rep_count || 0}</span>
      </div>
      <div class="mt-2">
        <div class="flex justify-between text-[11px] text-slate-400"><span>强度</span><span>${intensity}%</span></div>
        <div class="h-1.5 rounded bg-slate-700 mt-0.5"><div class="h-1.5 rounded" style="width:${intensity}%;background:var(--c,#64748b)"></div></div>
      </div>
      <div class="mt-2 flex items-center justify-between">
        <span class="text-emerald-400 font-bold">${(p.calories||0).toFixed(1)} kcal</span>
        <span class="text-[11px] text-slate-500">置信 ${Math.round((m.confidence||0)*100)}%</span>
      </div>
    </div>`;
  }).join('');
};

/* 人员数据未变化时不做全量 innerHTML 重建。
   广告牌实测长任务 437 次且 50~70ms 密集，主线程被周期性占满会
   连带拖住 WebRTC 解码与 STUN keepalive。数据一致时画面本就相同，
   跳过不改变任何业务输出；数据一变立即重建，耗时/跳过数随快照上报。*/
function renderCards(persons) {
  const U = window.__UI_WORK__;
  if (!U) return _renderCardsImpl(persons);
  if (U.same('cards', U.sig(persons || []))) return;
  U.measure('renderCards', function () { _renderCardsImpl(persons); });
}

// ---------- 注册归户 ----------
const regModal = document.getElementById('reg-modal');
const regMsg = document.getElementById('reg-msg');
let regTargetGuest = null;
function openRegister(guestId, name) {
  regTargetGuest = guestId;
  document.getElementById('reg-sub').textContent =
    `陌生人 guest#${guestId}：填写信息后，其本次及历史运动数据将归入此会员名下。`;
  document.getElementById('reg-name').value = '';
  document.getElementById('reg-weight').value = 70;
  document.getElementById('reg-height').value = 170;
  regMsg.textContent = '';
  regModal.classList.add('open');
}
document.getElementById('reg-cancel').onclick = () => regModal.classList.remove('open');
document.getElementById('reg-submit').onclick = async () => {
  const name = document.getElementById('reg-name').value.trim();
  if (!name) { regMsg.textContent = '请填写姓名'; return; }
  const weight = parseFloat(document.getElementById('reg-weight').value) || 70;
  const height = parseFloat(document.getElementById('reg-height').value) || 170;
  regMsg.textContent = '提交中…';
  try {
    const resp = await fetch(`/api/pending/${regTargetGuest}/register`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, weight_kg: weight, height_cm: height }),
    });
    const j = await resp.json();
    if (!resp.ok) { regMsg.textContent = (j.detail || '注册失败'); return; }
    regMsg.textContent = `已注册为 ${j.name}（回填 ${j.backfilled_records} 条记录）`;
    setTimeout(() => { regModal.classList.remove('open'); loadPendingPage(currentPage); }, 1200);
  } catch (e) { regMsg.textContent = '请求错误: ' + e; }
};

async function mergeGuest(guestId, userId) {
  if (!confirm(`确认将 guest#${guestId} 并入该会员？其历史运动数据将一并归入。`)) return;
  try {
    const resp = await fetch(`/api/pending/${guestId}/merge_into/${userId}`, { method: 'POST' });
    const j = await resp.json();
    if (!resp.ok) { alert((j && j.detail) || '并入失败'); return; }
    loadPendingPage(currentPage);
  } catch (e) { alert('请求错误: ' + e); }
}

async function deleteGuest(guestId) {
  if (!confirm(`移除 guest#${guestId}？其尚未归户的运动记录也会一并删除（不可恢复）。`)) return;
  try {
    const resp = await fetch(`/api/pending/${guestId}`, { method: 'DELETE' });
    const j = await resp.json();
    if (!resp.ok) { alert((j && j.detail) || '删除失败'); return; }
    loadPendingPage(currentPage);
  } catch (e) { alert('请求错误: ' + e); }
}

// ---------- 人脸图专用 canvas 呈现（独立于 img-canvas.js，同源直取） ----------
// 老广告机（Android 7.1.2 内核）<img> 解码位图长跑会变绿；canvas 2d 走另一条
// 渲染路径不绿（饮食/轮播已真机验证）。这里复用 img-canvas.js 已验证的
// fetch → createImageBitmap → drawCover 逻辑，但人脸图是同源 /api/pending/{id}/face，
// 直接 fetch 即可，绝不经过 /api/carousel/image 代理（其白名单只放行云端外链）。
// 选择器严格用 data-face-src，与 img-canvas.js 的 data-img-src 完全隔离，互不 hydrate。
const FACE_MAX_PARALLEL = 4;
const faceStat = { ok: 0, fail: 0 };
let faceQueue = [], faceRunning = 0;

function faceClog(msg) {
  try { window.__CLOG__ && window.__CLOG__.log && window.__CLOG__.log('[face-canvas] ' + msg); }
  catch (e) {}
}

// cover 裁剪：与 <img object-fit:cover> 视觉一致（56×56 缩略图）
function faceDrawCover(ctx, bmp, w, h) {
  const iw = Math.max(1, bmp.width || w), ih = Math.max(1, bmp.height || h);
  const scale = Math.max(w / iw, h / ih);
  const sw = w / scale, sh = h / scale;
  ctx.drawImage(bmp, (iw - sw) / 2, (ih - sh) / 2, sw, sh, 0, 0, w, h);
}

function faceDecode(blob) {
  if (typeof createImageBitmap === 'function') return createImageBitmap(blob);
  // 降级：不插入 DOM 的 Image 对象 + ObjectURL（仅能力兜底，绕开 DOM <img> 合成路径）
  return new Promise(function (resolve, reject) {
    let url;
    try { url = URL.createObjectURL(blob); } catch (e) { reject(e); return; }
    const im = new Image();
    im.onload = function () { resolve(im); };
    im.onerror = function () { reject(new Error('image decode failed')); };
    im.src = url;
  });
}

function faceProcess(job) {
  const cv = job.cv, src = job.src;
  // 同源直取：人脸图 /api/pending/{id}/face 本就同源，无 CORS 问题，无需代理。
  // 服务端 ETag + max-age=300 照常生效（304 由浏览器透明处理，r.ok 仍为真）。
  return fetch(src, { cache: 'force-cache' })
    .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.blob(); })
    .then(function (blob) { return faceDecode(blob); })
    .then(function (bmp) {
      try {
        const ctx = cv.getContext('2d');
        if (!ctx) throw new Error('no 2d context');
        const w = cv.width, h = cv.height;
        ctx.clearRect(0, 0, w, h);
        faceDrawCover(ctx, bmp, w, h);
        cv.setAttribute('data-face-done', '1');
        faceStat.ok++;
      } finally {
        if (bmp && typeof bmp.close === 'function') bmp.close();
      }
    })
    .catch(function (e) {
      faceStat.fail++;
      const err = String((e && e.message) || e).slice(0, 80);
      cv.setAttribute('data-face-err', err);
      faceClog('fail ' + err + ' src=' + String(src).slice(0, 90));
    });
}

function facePump() {
  while (faceRunning < FACE_MAX_PARALLEL && faceQueue.length) {
    const job = faceQueue.shift();
    faceRunning++;
    faceProcess(job).then(function () { faceRunning--; facePump(); });
  }
}

/* 扫描 root 下所有待绘制的人脸 canvas；返回新入队数量。
   幂等：已 done / 已 err 的节点不会被重复入队。 */
function faceCanvasHydrate(root) {
  const scope = root || document;
  if (!scope || !scope.querySelectorAll) return 0;
  const list = scope.querySelectorAll('canvas[data-face-src]:not([data-face-done]):not([data-face-err])');
  let added = 0;
  for (let i = 0; i < list.length; i++) {
    const cv = list[i], src = cv.getAttribute('data-face-src');
    if (!src) continue;
    faceQueue.push({ cv: cv, src: src });
    added++;
  }
  if (added) facePump();
  return added;
}
// 暴露给诊断/测试（业务不依赖它）
window.__FACE_CANVAS__ = {
  hydrate: faceCanvasHydrate,
  status: function () { return { ok: faceStat.ok, fail: faceStat.fail, queued: faceQueue.length, running: faceRunning }; }
};

// ---------- 待认领数据池 ----------
const pendingModal = document.getElementById('pending-modal');
const pendingList = document.getElementById('pending-list');
document.getElementById('btn-pending').onclick = () => {
  currentPage = 1;
  loadPendingPage(1);          // 只有打开弹窗才拉第一页，初始态绝不拉图
  pendingModal.classList.add('open');
};
document.getElementById('pending-close').onclick = () => pendingModal.classList.remove('open');

// 角标刷新：只取一个数字，零图片、零 DB 压力
async function refreshBadge() {
  try {
    const r = await (await fetch('/api/pending/count', { cache: 'no-store' })).json();
    if (typeof r.total === 'number') pendingBadge.textContent = r.total;
  } catch (e) { /* 忽略 */ }
}

const PAGE_SIZE = 5;   // 待认领每页条数：调小以降低广告牌前端负担（每页仅 5 张人脸图）
function renderPendingPager(total, page, size) {
  const pages = Math.max(1, Math.ceil(total / size));
  currentPage = Math.min(Math.max(1, page), pages);
  document.getElementById('pending-page-info').textContent = `第 ${currentPage} / ${pages} 页 · 共 ${total} 人`;
  document.getElementById('pending-prev').disabled = currentPage <= 1;
  document.getElementById('pending-next').disabled = currentPage >= pages;
}
document.getElementById('pending-prev').onclick = () => { if (currentPage > 1) loadPendingPage(currentPage - 1); };
document.getElementById('pending-next').onclick = () => { loadPendingPage(currentPage + 1); };

async function loadPendingPage(page) {
  try {
    const r = await (await fetch(`/api/pending?page=${page}&page_size=${PAGE_SIZE}`, { cache: 'no-store' })).json();
    const rows = r.items || [];
    const total = typeof r.total === 'number' ? r.total : rows.length;
    pendingBadge.textContent = total;
    // 删除/注册后若当前页已空且不是第一页，自动回退一页，避免停在空白页
    if (!rows.length && page > 1 && total > 0) { loadPendingPage(page - 1); return; }
    renderPendingPager(total, page, r.page_size || PAGE_SIZE);
    if (!rows.length) {
      pendingList.innerHTML = '<div class="text-sm text-slate-500">暂无待认领的陌生人数据。</div>';
      return;
    }
    pendingList.innerHTML = rows.map(p => {
      const faceUrl = `/api/pending/${p.id}/face`;   // 去掉 ?t=：依赖服务端 ETag/304 复用缓存
      // 人脸图改 canvas 专用呈现（老广告机 <img> 长跑变绿）；data-face-src
      // 由上面的 faceCanvasHydrate 同源直取绘制，全程不建 <img> 元素。
      const img = p.has_crop
        ? `<a href="${faceUrl}" target="_blank" title="点击查看大图"><canvas width="56" height="56" data-face-src="${faceUrl}" class="w-14 h-14 rounded object-cover bg-slate-700 ring-1 ring-slate-600 hover:ring-indigo-400"></canvas></a>`
        : '<div class="w-14 h-14 rounded bg-slate-700 flex items-center justify-center text-[10px] text-slate-500">无脸图</div>';
      const sug = p.suggest_user;
      const action = sug
        ? `<div class="flex flex-col items-end gap-1">
             <div class="text-[10px] text-amber-400">疑似已注册：${sug.name} (${sug.sim})</div>
             <button onclick="mergeGuest(${p.id},${sug.user_id})" class="text-xs px-3 py-1 rounded bg-emerald-600 hover:bg-emerald-500">并入 ${sug.name}</button>
             <button onclick="openRegister(${p.id});pendingModal.classList.remove('open')" class="text-[10px] px-2 py-0.5 rounded bg-slate-600 hover:bg-slate-500">不是他→新注册</button>
           </div>`
        : `<button onclick="openRegister(${p.id});pendingModal.classList.remove('open')" class="text-xs px-3 py-1.5 rounded bg-indigo-600 hover:bg-indigo-500">注册归户</button>`;
      return `
      <div class="flex items-center gap-3 rounded-lg bg-slate-700/50 p-2">
        ${img}
        <div class="flex-1 text-sm">
          <div class="font-semibold">guest #${p.id}</div>
          <div class="text-xs text-slate-400">样本 ${p.sample_count} · 累计 ${p.total_calories} kcal</div>
          <div class="text-[11px] text-slate-500">最近 ${p.last_seen ? new Date(p.last_seen+'Z').toLocaleTimeString() : '—'}</div>
        </div>
        ${action}
        <button onclick="deleteGuest(${p.id})" title="删除该待认领人脸" class="self-stretch text-xs px-3 rounded bg-red-600/80 hover:bg-red-500 text-white whitespace-nowrap">删除</button>
      </div>`;
    }).join('');
    // 渲染完列表后绘制人脸 canvas（同源直取；只认 data-face-src，不影响轮播/饮食）
    if (window.__FACE_CANVAS__) window.__FACE_CANVAS__.hydrate(pendingList);
  } catch (e) { /* 忽略 */ }
}
// 初始态：只轮询总数角标（~20B），不拉任何列表与人脸图
refreshBadge();
setInterval(refreshBadge, 8000);

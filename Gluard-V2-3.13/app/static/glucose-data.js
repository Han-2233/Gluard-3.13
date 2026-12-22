/* glucose-data.js — 云端数据拉取 + 实时轮询（拆分自 glucose.js，按功能） */
async function loadBlood() {
  if (bloodLoading) return;
  bloodLoading = true;
  const hadData = !!bloodData;
  bloodRefreshing = hadData;            // 有数据时本次刷新显示"更新中…"角标
  if (bloodRefreshing) updateGlucoseSync();   // 立即把同步时间切到"更新中…"（不重绘图表）
  try {
    const resp = await fetch('/api/carousel/blood', { cache: 'no-store' });
    let d = null;
    if (resp.ok) { try { d = await resp.json(); } catch (_) { d = null; } }  // 非 JSON（502/504 HTML）不抛异常
    if (d && d.ok) {
      bloodData = d;
      bloodErr = '';
      bloodSyncAt = new Date();
      bloodRefreshing = false;          // 即将重绘，收起"更新中…"
      // 指纹：日期 + 最新值 + 记录条数；未变化则只刷新同步时间，不重绘图表
      const nsig = (d.date || '') + '|' +
        (d.latest ? (d.latest.value + '@' + d.latest.record_time) : '') + '|' +
        ((d.records || []).length);
      if (nsig === bloodSig) {
        updateGlucoseSync();
      } else {
        bloodSig = nsig;
        renderBloodIntoAll();
      }
    } else {
      // 后端 ok:false / 非 200 / 非 JSON：视为瞬时异常，不判失败、不清已有数据
      bloodRefreshing = false;
      if (!bloodData) bloodErr = '';    // 首次未成功：保持"加载中…"，绝不显示"失败"
      else updateGlucoseSync();         // 有数据：仅恢复同步时间，画面不翻"失败"
    }
  } catch (e) {
    // 网络错误 / 解析失败：一律当瞬时，保持加载态，不清数据（不再主动超时断开）
    bloodRefreshing = false;
    if (!bloodData) bloodErr = '';      // 首次失败也不显示"失败"
    else updateGlucoseSync();           // 有数据则保留，屏幕不翻"失败"
  } finally {
    bloodRefreshing = false;
    bloodLoading = false;
  }
}

// 血糖实时轮询：这是「间隔」语义——首次拉取由 carousel.js 的 loadCarouselCfg()
// 里 await loadBlood() 立即完成；这里只负责之后的周期性拉取。间隔由后台「轮播设置」
// 下发（默认 60s），改间隔后 startBloodPoll 会按新值重建定时器；该页未启用时不发请求。
const DEFAULT_BLOOD_POLL_MS = 60000;
let BLOOD_POLL_MS = DEFAULT_BLOOD_POLL_MS;
let _bloodTimer = null;
let _bloodPollMs = 0;    // 当前定时器实际使用的间隔，用于判断是否需要重建
function startBloodPoll(ms) {
  const want = (typeof ms === 'number' && ms >= 5000 && ms <= 3600000)
    ? ms : DEFAULT_BLOOD_POLL_MS;
  if (_bloodTimer && _bloodPollMs === want) return;   // 间隔未变：不重建，避免重置计时
  if (_bloodTimer) { clearInterval(_bloodTimer); _bloodTimer = null; } // 间隔变了：按新值重建
  BLOOD_POLL_MS = want;
  _bloodPollMs = want;
  _bloodTimer = setInterval(function () {
    if (!document.querySelector('[data-glucose="1"]')) return;
    loadBlood();
  }, BLOOD_POLL_MS);
}

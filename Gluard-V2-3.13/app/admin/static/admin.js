(function () {
  "use strict";

  // ===== 登录页逻辑 =====
  const loginForm = document.getElementById("loginForm");
  if (loginForm) {
    loginForm.addEventListener("submit", async function (e) {
      e.preventDefault();
      const msg = document.getElementById("msg");
      msg.textContent = "";
      const username = document.getElementById("username").value;
      const password = document.getElementById("password").value;
      try {
        const resp = await fetch("/admin/api/login", {
          method: "POST",
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ username: username, password: password }),
        });
        if (resp.ok) {
          window.location.href = "/admin";
        } else {
          const data = await resp.json().catch(function () { return {}; });
          msg.textContent = data.msg || "登录失败";
        }
      } catch (err) {
        msg.textContent = "网络错误，请重试";
      }
    });
    return;
  }

  // ===== 后台主页逻辑 =====
  const userEl = document.getElementById("curUser");
  if (userEl) userEl.textContent = "admin";

  function setText(id, v) {
    const el = document.getElementById(id);
    if (el) el.textContent = v;
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  async function api(url, opts) {
    const r = await fetch(url, opts);
    const d = await r.json().catch(function () { return {}; });
    if (!r.ok) throw new Error(d.msg || ("请求失败 " + r.status));
    return d;
  }

  // 状态卡片
  async function loadStatus() {
    try {
      const d = await (await fetch("/api/status")).json();
      setText("camState", d.camera_connected ? "已连接" : "断开");
      setText("pipeState", d.pipeline_running ? "运行中" : "停止");
      setText("faceState", d.face_available ? "可用" : "不可用");
      setText("wsClients", d.ws_clients);
    } catch (e) {
      setText("camState", "获取失败");
    }
  }

  // ===== 本地会员（分页，每页 10）=====
  let memPage = 1, memTotal = 1;
  let membersCache = [];
  let allMembersCache = [];   // 弹窗用全量
  async function loadAllMembers() {
    try {
      const d = await api("/admin/api/members?page=1&page_size=10000");
      allMembersCache = d.list || [];
    } catch (e) { /* 弹窗时再提示 */ }
  }
  async function loadMembers(page) {
    if (page) memPage = page;
    try {
      const d = await api("/admin/api/members?page=" + memPage + "&page_size=10");
      memTotal = d.total_pages || 1;
      membersCache = d.list || [];
      renderMembers();
      updateMemPager();
    } catch (e) { alert(e.message); }
  }
  function renderMembers() {
    const tb = document.getElementById("memberTableBody");
    if (!tb) return;
    if (!membersCache.length) {
      tb.innerHTML = '<tr><td colspan="6" class="muted">暂无会员数据</td></tr>';
      return;
    }
    tb.innerHTML = membersCache.map(function (m) {
      const bound = m.bound_user_id
        ? '<span class="tag tag-ok">已绑定 ' + esc(m.bound_user_id) + "</span>"
        : '<span class="tag">未绑定</span>';
      const op = m.bound_user_id
        ? '<button class="btn-sm" data-unbind-member="' + m.id + '">解绑</button>'
        : '<button class="btn-sm btn-primary" data-bind-member="' + m.id + '">绑定</button>';
      return "<tr><td>" + m.id + "</td><td>" + esc(m.name) + "</td><td>" +
        m.weight_kg + "</td><td>" + m.height_cm + "</td><td>" + bound + "</td><td>" + op + "</td></tr>";
    }).join("");
  }
  function updateMemPager() {
    setText("memPageInfo", "第 " + memPage + " / " + memTotal + " 页");
    const prev = document.getElementById("memPrev");
    const next = document.getElementById("memNext");
    if (prev) prev.disabled = memPage <= 1;
    if (next) next.disabled = memPage >= memTotal;
  }

  // ===== 云端用户（分页，每页 10）=====
  let cloudPage = 1, cloudTotal = 1;
  let cloudCache = [];
  let allCloudCache = [];
  async function loadAllCloud() {
    try {
      const d = await api("/admin/api/cloud-users?page=1&page_size=10000");
      allCloudCache = (d.ok && d.list) ? d.list : [];
    } catch (e) { /* 弹窗时再提示 */ }
  }
  async function loadCloud(page) {
    if (page) cloudPage = page;
    const hint = document.getElementById("cloudHint");
    if (hint) hint.textContent = "拉取中…";
    try {
      const d = await api("/admin/api/cloud-users?page=" + cloudPage + "&page_size=10");
      if (!d.ok) { if (hint) hint.textContent = "云端：" + (d.msg || "错误"); return; }
      cloudTotal = d.total_pages || 1;
      cloudCache = d.list || [];
      if (hint) hint.textContent = "共 " + (d.total || cloudCache.length) + " 条，第 " + cloudPage + " / " + cloudTotal + " 页";
      renderCloud();
      updateCloudPager();
    } catch (e) {
      if (hint) hint.textContent = "拉取失败：" + e.message;
    }
  }
  function renderCloud() {
    const tb = document.getElementById("cloudTableBody");
    if (!tb) return;
    if (!cloudCache.length) {
      tb.innerHTML = '<tr><td colspan="5" class="muted">暂无用户数据</td></tr>';
      return;
    }
    tb.innerHTML = cloudCache.map(function (c) {
      let op;
      if (c.bound_local_id) {
        const nm = c.bound_local_name ? ("（" + esc(c.bound_local_name) + "）") : ("（本地会员#" + c.bound_local_id + "）");
        op = '<span class="tag tag-ok">已绑定' + nm + '</span> <button class="btn-sm" data-unbind-cloud="' + esc(c.userid) + '">解绑</button>';
      } else {
        op = '<button class="btn-sm btn-primary" data-bind-cloud="' + esc(c.userid) + '">绑定</button>';
      }
      const name = c.name ? esc(c.name) : '<span class="muted">-</span>';
      return "<tr><td>" + esc(c.userid) + "</td><td>" + name + "</td><td>" +
        (esc(c.nickname) || "-") + "</td><td>" + (esc(c.phone) || "-") + "</td><td>" + op + "</td></tr>";
    }).join("");
  }
  function updateCloudPager() {
    setText("cloudPageInfo", "第 " + cloudPage + " / " + cloudTotal + " 页");
    const prev = document.getElementById("cloudPrev");
    const next = document.getElementById("cloudNext");
    if (prev) prev.disabled = cloudPage <= 1;
    if (next) next.disabled = cloudPage >= cloudTotal;
  }

  // ===== 弹窗：会员列表 → 选云端用户 =====
  let cloudPickPage = 1, cloudPickTotal = 1, currentMemberId = null;
  const PICK = 10;
  function openCloudPick(memberId) {
    currentMemberId = memberId;
    document.getElementById("cloudPickModal").classList.remove("hidden");
    document.getElementById("cloudPickSearch").value = "";
    cloudPickPage = 1;
    renderCloudPick();
  }
  function closeCloudPick() {
    document.getElementById("cloudPickModal").classList.add("hidden");
    currentMemberId = null;
  }
  function renderCloudPick() {
    const kw = (document.getElementById("cloudPickSearch").value || "").trim().toLowerCase();
    const list = (allCloudCache || []).filter(function (c) {
      if (!kw) return true;
      return (String(c.userid).toLowerCase().indexOf(kw) >= 0)
          || (String(c.name || "").toLowerCase().indexOf(kw) >= 0)
          || (String(c.nickname || "").toLowerCase().indexOf(kw) >= 0)
          || (String(c.phone || "").indexOf(kw) >= 0);
    });
    cloudPickTotal = Math.max(1, Math.ceil(list.length / PICK));
    if (cloudPickPage > cloudPickTotal) cloudPickPage = cloudPickTotal;
    const start = (cloudPickPage - 1) * PICK;
    const slice = list.slice(start, start + PICK);
    const tb = document.getElementById("cloudPickBody");
    if (!tb) return;
    if (!slice.length) {
      tb.innerHTML = '<tr><td colspan="5" class="muted">无匹配用户</td></tr>';
    } else {
      tb.innerHTML = slice.map(function (c) {
        const name = c.name ? esc(c.name) : '<span class="muted">-</span>';
        return "<tr><td>" + esc(c.userid) + "</td><td>" + name + "</td><td>" +
          (esc(c.nickname) || "-") + "</td><td>" + (esc(c.phone) || "-") +
          '</td><td><button class="btn-sm btn-primary" data-cloud-pick="' + esc(c.userid) + '">进行绑定</button></td></tr>';
      }).join("");
    }
    setText("cloudPickPageInfo", "第 " + cloudPickPage + " / " + cloudPickTotal + " 页");
    const p = document.getElementById("cloudPickPrev"), n = document.getElementById("cloudPickNext");
    if (p) p.disabled = cloudPickPage <= 1;
    if (n) n.disabled = cloudPickPage >= cloudPickTotal;
  }

  // ===== 弹窗：用户列表 → 选本地会员 =====
  let memberPickPage = 1, memberPickTotal = 1, currentCloudId = null;
  function openMemberPick(cloudUserId) {
    currentCloudId = cloudUserId;
    document.getElementById("memberPickModal").classList.remove("hidden");
    document.getElementById("memberPickSearch").value = "";
    memberPickPage = 1;
    renderMemberPick();
  }
  function closeMemberPick() {
    document.getElementById("memberPickModal").classList.add("hidden");
    currentCloudId = null;
  }
  function renderMemberPick() {
    const kw = (document.getElementById("memberPickSearch").value || "").trim().toLowerCase();
    const list = (allMembersCache || []).filter(function (m) {
      if (!kw) return true;
      return (String(m.name || "").toLowerCase().indexOf(kw) >= 0);
    });
    memberPickTotal = Math.max(1, Math.ceil(list.length / PICK));
    if (memberPickPage > memberPickTotal) memberPickPage = memberPickTotal;
    const start = (memberPickPage - 1) * PICK;
    const slice = list.slice(start, start + PICK);
    const tb = document.getElementById("memberPickBody");
    if (!tb) return;
    if (!slice.length) {
      tb.innerHTML = '<tr><td colspan="3" class="muted">无匹配会员</td></tr>';
    } else {
      tb.innerHTML = slice.map(function (m) {
        return "<tr><td>" + m.id + "</td><td>" + esc(m.name) + "</td>" +
          '<td><button class="btn-sm btn-primary" data-member-pick="' + m.id + '">进行绑定</button></td></tr>';
      }).join("");
    }
    setText("memberPickPageInfo", "第 " + memberPickPage + " / " + memberPickTotal + " 页");
    const p = document.getElementById("memberPickPrev"), n = document.getElementById("memberPickNext");
    if (p) p.disabled = memberPickPage <= 1;
    if (n) n.disabled = memberPickPage >= memberPickTotal;
  }

  function getMemberName(id) {
    const m = (allMembersCache || []).find(function (x) { return x.id === id; });
    return m ? m.name : ("#" + id);
  }
  function getCloudName(userid) {
    const c = (allCloudCache || []).find(function (x) { return String(x.userid) === String(userid); });
    return c ? (c.name || c.nickname || c.userid) : userid;
  }
  async function refreshAll() {
    await loadAllMembers();
    await loadAllCloud();
    await loadMembers(memPage);
    await loadCloud(cloudPage);
  }

  // ===== 事件委托 =====
  document.addEventListener("click", async function (e) {
    const t = e.target;
    // 轮播设置：幻灯片启用开关（点到内部圆点/文字也要命中按钮）
    const sw = t.closest ? t.closest("[data-slide-toggle]") : null;
    if (sw) { await toggleSlide(sw); return; }
    // 会员列表：打开云端用户弹窗
    if (t.dataset.bindMember) { openCloudPick(Number(t.dataset.bindMember)); return; }
    // 用户列表：打开本地会员弹窗
    if (t.dataset.bindCloud) { openMemberPick(String(t.dataset.bindCloud)); return; }
    // 解绑（按会员）
    if (t.dataset.unbindMember) {
      if (!confirm("确定解绑该本地会员的绑定？")) return;
      try {
        await api("/admin/api/unbind", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ local_user_id: Number(t.dataset.unbindMember) }) });
        await refreshAll();
      } catch (err) { alert(err.message); }
      return;
    }
    // 解绑（按云端用户）
    if (t.dataset.unbindCloud) {
      if (!confirm("确定解绑该云端用户的绑定？")) return;
      try {
        await api("/admin/api/unbind", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cloud_user_id: String(t.dataset.unbindCloud) }) });
        await refreshAll();
      } catch (err) { alert(err.message); }
      return;
    }
    // 弹窗内：会员 → 选云端用户 进行绑定
    if (t.dataset.cloudPick) {
      const memberId = currentMemberId;
      const memberName = getMemberName(memberId);
      const cloudName = getCloudName(t.dataset.cloudPick);
      if (!confirm("确定将本地会员【" + memberName + "】与云端用户【" + cloudName + "】绑定？")) return;
      try {
        await api("/admin/api/bind", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cloud_user_id: String(t.dataset.cloudPick), local_user_id: memberId }) });
        closeCloudPick();
        await refreshAll();
      } catch (err) { alert(err.message); }
      return;
    }
    // 弹窗内：用户 → 选本地会员 进行绑定
    if (t.dataset.memberPick) {
      const cloudId = currentCloudId;
      const memberName = getMemberName(Number(t.dataset.memberPick));
      const cloudName = getCloudName(cloudId);
      if (!confirm("确定将云端用户【" + cloudName + "】与本地会员【" + memberName + "】绑定？")) return;
      try {
        await api("/admin/api/bind", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ cloud_user_id: String(cloudId), local_user_id: Number(t.dataset.memberPick) }) });
        closeMemberPick();
        await refreshAll();
      } catch (err) { alert(err.message); }
      return;
    }
  });

  // ===== 轮播设置（实时主页 info-col）=====
  const SLIDE_TYPE_TEXT = {
    persons: "在场人员", glucose: "实时血糖", notice: "公告", diet: "今日饮食",
    exercise: "今日运动",
    tip: "小贴士", rank: "排行榜", ad: "广告", custom: "自定义",
  };
  let carouselRows = [];          // 当前幻灯片列表缓存（切换开关后据此刷新统计）

  function slideTypeText(t) {
    return SLIDE_TYPE_TEXT[t] || t || "-";
  }

  function renderCarouselHint() {
    const hint = document.getElementById("carouselHint");
    if (!hint) return;
    const sec = Math.round((Number(document.getElementById("carouselInterval").value) || 10000) / 1000);
    const on = carouselRows.filter(function (s) { return s.enabled; }).length;
    let txt = "当前：间隔 " + sec + " 秒 · 共 " + carouselRows.length + " 页（启用 " + on + " 页）";
    if (!carouselRows.length) txt = "暂无幻灯片";
    else if (on === 0) txt += " · 全部停用，实时主页将固定显示在场人员页";
    hint.textContent = txt;
    hint.classList.toggle("sw-warn", carouselRows.length > 0 && on === 0);
  }

  function slideSwitchHtml(s) {
    const on = !!s.enabled;
    return '<button type="button" class="sw' + (on ? " on" : "") + '"' +
      ' data-slide-toggle="' + s.id + '" data-on="' + (on ? 1 : 0) + '"' +
      ' title="点击' + (on ? "停用" : "启用") + '该幻灯片">' +
      '<span class="sw-dot"></span><span class="sw-txt">' + (on ? "启用" : "停用") + "</span></button>";
  }

  async function toggleSlide(btn) {
    const id = Number(btn.dataset.slideToggle);
    if (!id || btn.disabled) return;
    const next = btn.dataset.on === "1" ? 0 : 1;
    const txt = btn.querySelector(".sw-txt");
    btn.disabled = true;
    if (txt) txt.textContent = "…";
    try {
      const d = await api("/admin/api/carousel/slide/toggle", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ slide_id: id, enabled: next === 1 }),
      });
      const on = !!d.enabled;
      btn.dataset.on = on ? "1" : "0";
      btn.classList.toggle("on", on);
      btn.title = "点击" + (on ? "停用" : "启用") + "该幻灯片";
      if (txt) txt.textContent = on ? "启用" : "停用";
      const row = carouselRows.find(function (x) { return x.id === id; });
      if (row) row.enabled = on ? 1 : 0;
      renderCarouselHint();
    } catch (e) {
      if (txt) txt.textContent = btn.dataset.on === "1" ? "启用" : "停用";
      alert("切换失败：" + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function loadCarouselCfg() {
    const hint = document.getElementById("carouselHint");
    try {
      const d = await api("/admin/api/carousel/config");
      document.getElementById("carouselEnabled").checked = !!d.enabled;
      const sec = Math.round((d.interval_ms || 10000) / 1000);
      document.getElementById("carouselInterval").value = sec;
      const buid = document.getElementById("bloodUserId");
      if (buid) buid.value = d.blood_user_id || 3;
      const lim = document.getElementById("listLimit");
      if (lim) lim.value = d.list_limit || 10;
      const pollEl = document.getElementById("dataPollSec");
      if (pollEl) pollEl.value = Math.round((d.poll_ms || 60000) / 1000);
      carouselRows = (d.slides || []).map(function (s) {
        return { id: s.id, type: s.type, title: s.title, enabled: s.enabled, sort_order: s.sort_order };
      });
      const tb = document.getElementById("carouselSlideBody");
      if (tb) {
        tb.innerHTML = carouselRows.length
          ? carouselRows.map(function (s) {
              return "<tr><td>" + s.sort_order + "</td><td>" + esc(slideTypeText(s.type)) + "</td><td>" +
                esc(s.title) + "</td><td>" + slideSwitchHtml(s) + "</td></tr>";
            }).join("")
          : '<tr><td colspan="4" class="muted">暂无幻灯片</td></tr>';
      }
      renderCarouselHint();
    } catch (e) {
      if (hint) hint.textContent = "读取失败：" + e.message;
    }
  }

  async function saveCarouselCfg() {
    const msg = document.getElementById("carouselMsg");
    const sec = parseInt(document.getElementById("carouselInterval").value, 10);
    if (isNaN(sec) || sec < 3 || sec > 300) {
      if (msg) msg.textContent = "间隔需在 3 ~ 300 秒之间";
      return;
    }
    const buidEl = document.getElementById("bloodUserId");
    const buid = buidEl ? parseInt(buidEl.value, 10) : 3;
    if (isNaN(buid) || buid < 1) {
      if (msg) msg.textContent = "血糖页云端用户 ID 必须是不小于 1 的整数";
      return;
    }
    const limEl = document.getElementById("listLimit");
    const lim = limEl ? parseInt(limEl.value, 10) : 10;
    if (isNaN(lim) || lim < 1 || lim > 50) {
      if (msg) msg.textContent = "饮食/运动列表条数必须是 1 ~ 50 的整数";
      return;
    }
    const pollEl = document.getElementById("dataPollSec");
    const pollSec = pollEl ? parseInt(pollEl.value, 10) : 60;
    if (isNaN(pollSec) || pollSec < 5 || pollSec > 3600) {
      if (msg) msg.textContent = "数据拉取间隔必须是 5 ~ 3600 秒的整数";
      return;
    }
    if (msg) msg.textContent = "保存中…";
    try {
      await api("/admin/api/carousel/interval", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          enabled: document.getElementById("carouselEnabled").checked,
          interval_ms: sec * 1000,
        }),
      });
      await api("/admin/api/carousel/blood-user", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ blood_user_id: buid }),
      });
      await api("/admin/api/carousel/list-limit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ list_limit: lim }),
      });
      await api("/admin/api/carousel/poll", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ poll_ms: pollSec * 1000 }),
      });
      if (msg) msg.textContent = "已保存（实时主页 60 秒内自动生效）";
      await loadCarouselCfg();
    } catch (e) {
      if (msg) msg.textContent = "保存失败：" + e.message;
    }
  }

  const intervalInput = document.getElementById("carouselInterval");
  if (intervalInput) intervalInput.addEventListener("input", renderCarouselHint);
  const saveCarouselBtn = document.getElementById("saveCarousel");
  if (saveCarouselBtn) saveCarouselBtn.addEventListener("click", saveCarouselCfg);
  const refreshCarouselBtn = document.getElementById("refreshCarousel");
  if (refreshCarouselBtn) refreshCarouselBtn.addEventListener("click", loadCarouselCfg);

  // ===== 视频设置：低延迟采集开关（默认关闭 = 原逻辑，热切换、无需重启） =====
  const captureBox = document.getElementById("captureLowLatency");
  const captureMsg = document.getElementById("captureMsg");
  const captureHint = document.getElementById("captureHint");

  function fmtCaptureTs(ts) {
    if (!ts) return "-";
    try { return new Date(ts * 1000).toLocaleTimeString("zh-CN", { hour12: false }); }
    catch (e) { return String(ts); }
  }

  async function loadCaptureCfg() {
    try {
      const d = await api("/admin/api/capture/config");
      if (captureBox) captureBox.checked = !!d.low_latency;
      const a = d.actual || {};
      const rows = [
        ["后台设置", d.low_latency ? "开启（低延迟）" : "关闭（原逻辑）"],
        ["采集线程实际模式", a.low_latency === undefined ? "-" : (a.low_latency ? "开启（低延迟）" : "关闭（原逻辑）")],
        ["最近一次热读取", fmtCaptureTs(a.mode_checked_at)],
        ["最近一次切换", fmtCaptureTs(a.mode_switched_at)],
        ["累计读取帧数", a.frames_read === undefined ? "-" : a.frames_read],
      ];
      const tb = document.getElementById("captureStateBody");
      if (tb) tb.innerHTML = rows.map(function (r) {
        return "<tr><td>" + esc(r[0]) + "</td><td>" + esc(r[1]) + "</td></tr>";
      }).join("");
      if (captureHint) captureHint.textContent = d.low_latency
        ? "当前：低延迟采集已开启（全速抽干队列，只留最新帧）。"
        : "当前：原采集逻辑（按 FPS_TARGET 节流），未启用低延迟模式。";
      loadFrameSizeCfg();
      loadStreamBackend();
      loadStreamEncoder();
    } catch (e) {
      if (captureHint) captureHint.textContent = "读取失败：" + e.message;
    }
  }

  // 输出分辨率（推流画面尺寸）：读取并回填当前实际分辨率
  async function loadFrameSizeCfg() {
    const wEl = document.getElementById("frameWidth");
    const hEl = document.getElementById("frameHeight");
    if (!wEl || !hEl) return;
    try {
      const d = await api("/admin/api/capture/frame-size");
      const cur = d.active || d.configured || d.default;
      if (cur && cur.length === 2) {
        wEl.value = cur[0];
        hEl.value = cur[1];
      }
    } catch (e) { /* 静默，随视频设置读取失败提示 */ }
  }

  async function saveFrameSizeCfg() {
    const wEl = document.getElementById("frameWidth");
    const hEl = document.getElementById("frameHeight");
    const msg = document.getElementById("frameSizeMsg");
    if (!wEl || !hEl) return;
    const w = parseInt(wEl.value, 10), h = parseInt(hEl.value, 10);
    if (isNaN(w) || isNaN(h) || w < 160 || w > 1920 || h < 120 || h > 1080) {
      if (msg) msg.textContent = "分辨率需在 160×120 ~ 1920×1080 之间";
      return;
    }
    if (msg) msg.textContent = "保存中…";
    try {
      const d = await api("/admin/api/capture/frame-size", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ width: w, height: h }),
      });
      if (msg) msg.textContent = "已保存（采集线程约 1 秒后生效，无需重启）。";
      setTimeout(loadFrameSizeCfg, 1500);
    } catch (e) {
      if (msg) msg.textContent = "保存失败：" + e.message;
    }
  }

  async function saveCaptureCfg(on) {
    if (captureMsg) captureMsg.textContent = "保存中…";
    try {
      const d = await api("/admin/api/capture/low-latency", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ low_latency: on }),
      });
      if (captureMsg) captureMsg.textContent = d.low_latency
        ? "已开启，采集线程约 1 秒后切换为低延迟模式（无需重启）。"
        : "已关闭，采集线程约 1 秒后回到原采集逻辑（无需重启）。";
      setTimeout(loadCaptureCfg, 1600);   // 等热读取完成后回填实际生效状态
    } catch (e) {
      if (captureMsg) captureMsg.textContent = "保存失败：" + e.message;
      if (captureBox) captureBox.checked = !on;
    }
  }

  if (captureBox) captureBox.addEventListener("change", function () { saveCaptureCfg(captureBox.checked); });
  const refreshCaptureBtn = document.getElementById("refreshCapture");
  if (refreshCaptureBtn) refreshCaptureBtn.addEventListener("click", loadCaptureCfg);

  // 输出分辨率：保存 + 预设
  const saveFrameSizeBtn = document.getElementById("saveFrameSize");
  if (saveFrameSizeBtn) saveFrameSizeBtn.addEventListener("click", saveFrameSizeCfg);
  document.querySelectorAll("[data-fs-preset]").forEach(function (b) {
    b.addEventListener("click", function () {
      const p = (b.dataset.fsPreset || "640x480").split("x");
      const wEl = document.getElementById("frameWidth");
      const hEl = document.getElementById("frameHeight");
      if (wEl && hEl && p.length === 2) {
        const w = parseInt(p[0], 10), h = parseInt(p[1], 10);
        if (!isNaN(w)) wEl.value = w;
        if (!isNaN(h)) hEl.value = h;
      }
    });
  });

  // ===== 性能监控（定位服务器不定期卡死）=====
  const monitorHint = document.getElementById("monitorHint");
  let monitorTimer = null;
  let currentBackend = null;   // 采集解码后端当前实际生效值（gpu/cpu/null）

  function drawSpark(canvasId, data, opts) {
    const c = document.getElementById(canvasId);
    if (!c) return;
    const ctx = c.getContext("2d");
    const w = c.width, h = c.height;
    ctx.clearRect(0, 0, w, h);
    if (!data || !data.length) return;
    const vals = data.filter(function (v) { return v !== null && v !== undefined; });
    if (!vals.length) return;
    let min = (opts && opts.min !== undefined) ? opts.min : Math.min.apply(null, vals);
    let max = (opts && opts.max !== undefined) ? opts.max : Math.max.apply(null, vals);
    if (max - min < 1e-6) { max = min + 1; }
    const n = data.length;
    const xstep = w / Math.max(1, n - 1);
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < n; i++) {
      const v = data[i];
      if (v === null || v === undefined) { started = false; continue; }
      const x = i * xstep;
      const y = h - ((v - min) / (max - min)) * (h - 4) - 2;
      if (!started) { ctx.moveTo(x, y); started = true; }
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = (opts && opts.color) || "#4f8cff";
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  function fmtSec(s) {
    if (s === null || s === undefined) return "-";
    return Number(s).toFixed(1) + "s";
  }

  async function loadMonitor() {
    try {
      const d = await api("/admin/api/metrics");
      if (!d.ok) { if (monitorHint) monitorHint.textContent = "读取失败：" + (d.msg || ""); return; }
      if (monitorHint) monitorHint.textContent = d.available
        ? ("已采集 " + d.history_len + " 个采样点（约 " + Math.round(d.history_len / 60) + " 分钟历史）；卡顿事件 " + d.freeze_events.length + " 条。")
        : "当前系统不支持 /proc 监控（仅本机心跳卡顿侦探可用）。";
      const snap = d.snapshot || {};

      // 卡片
      const cpu = snap.cpu || {};
      setText("mCpu", cpu.percent == null ? "N/A" : cpu.percent + "%");
      const mem = snap.mem || {};
      setText("mMem", mem.percent == null ? "N/A"
        : (mem.percent + "% (" + mem.used_mb + " / " + mem.total_mb + " MB)"));
      const load = snap.load;
      setText("mLoad", load ? (load[0] + " / " + load[1] + " / " + load[2]) : "N/A");
      const disks = snap.disks || [];
      setText("mDisk", disks.length ? (disks[0].percent + "% (" + disks[0].used_gb + " / " + disks[0].total_gb + " GB)") : "N/A");
      const cam = snap.cam || {};
      setText("mCam", cam.available === false ? "N/A"
        : (cam.connected ? ("已连接（" + fmtSec(cam.stale_sec) + " 前掉线）")
                         : ("断开（" + fmtSec(cam.stale_sec) + " 前还在线）")));
      const gpu = snap.gpu || {};
      setText("mGpuName", gpu.name ? "· " + gpu.name : "");
      if (gpu.available === false) {
        setText("mGpu", "N/A（无 GPU 监控通道）");
      } else {
        let t = (gpu.gpu_percent == null ? "-" : gpu.gpu_percent + "%");
        t += " · " + (gpu.temp_c == null ? "-" : gpu.temp_c + "°C");
        if (gpu.mem_total_mb) t += " · " + gpu.mem_used_mb + "/" + gpu.mem_total_mb + "MB";
        if (gpu.dec_percent != null || gpu.enc_percent != null)
          t += " · 编" + (gpu.enc_percent == null ? "-" : gpu.enc_percent) +
               "%/解" + (gpu.dec_percent == null ? "-" : gpu.dec_percent) + "%";
        setText("mGpu", t);
      }

      // 采集解码后端（实时）
      setText("mBackend", cam.decode_backend === "gpu" ? "GPU（NVDEC 硬解）"
        : cam.decode_backend === "cpu" ? "CPU（软解）"
        : "未知");
      currentBackend = cam.decode_backend || null;

      // 折线
      drawSpark("sparkCpu", d.series.cpu, { min: 0, max: 100, color: "#4f8cff" });
      drawSpark("sparkMem", d.series.mem, { min: 0, max: 100, color: "#8fb6ff" });
      drawSpark("sparkCam", d.series.cam_stale, { min: 0, color: "#ff9b9b" });
      drawSpark("sparkGpu", d.series.gpu_util, { min: 0, max: 100, color: "#76d275" });

      // 本服务自身
      const self = snap.self || {};
      const selfRows = [
        ["进程 PID", self.pid == null ? "-" : self.pid],
        ["本进程 CPU", self.cpu_pct == null ? "-" : self.cpu_pct + "%"],
        ["本进程内存", self.rss_mb == null ? "-" : self.rss_mb + " MB"],
        ["线程数", self.threads == null ? "-" : self.threads],
        ["低延迟采集", cam.low_latency === undefined ? "-" : (cam.low_latency ? "开启" : "关闭")],
        ["解码后端(实际)", cam.decode_backend === "gpu" ? "GPU（NVDEC 硬解）"
          : cam.decode_backend === "cpu" ? "CPU（已移除）"
          : "-"],
        ["GPU 解码占用", (snap.gpu || {}).dec_percent == null ? "-"
          : (snap.gpu.dec_percent + "%")],
        ["采集累计帧数", cam.frames_read == null ? "-" : cam.frames_read],
        ["在线 WS 客户端", cam.ws_clients == null ? "-" : cam.ws_clients],
        ["Pipeline 运行", cam.running === undefined ? "-" : (cam.running ? "运行中" : "停止")],
      ];
      const sb = document.getElementById("monitorSelfBody");
      if (sb) sb.innerHTML = selfRows.map(function (r) {
        return "<tr><td>" + esc(r[0]) + "</td><td>" + esc(r[1]) + "</td></tr>";
      }).join("");

      // 进程 Top
      const pb = document.getElementById("monitorProcBody");
      const procs = d.top_procs || [];
      if (pb) {
        if (!procs.length) {
          pb.innerHTML = '<tr><td colspan="6" class="muted">暂无进程数据</td></tr>';
        } else {
          pb.innerHTML = procs.map(function (p) {
            const tag = p.is_self ? ' <span class="tag tag-ok">本服务</span>' : "";
            const cpu = p.cpu_pct == null ? "-" : p.cpu_pct;
            return "<tr><td>" + p.pid + "</td><td>" + esc(p.name) + tag + "</td><td>" +
              cpu + "</td><td>" + p.rss_mb + "</td><td>" + p.threads + "</td><td>" +
              esc(p.state) + "</td></tr>";
          }).join("");
        }
      }

      // 卡顿事件
      const fb = document.getElementById("monitorFreezeBody");
      const fz = d.freeze_events || [];
      if (fb) {
        if (!fz.length) {
          fb.innerHTML = '<tr><td colspan="6" class="muted">暂无卡顿记录（将持续自动累计）</td></tr>';
        } else {
          fb.innerHTML = fz.slice().reverse().map(function (e) {
            const t = fmtCaptureTs(e.start);
            const dur = e.duration;
            const sp = e.suspect
              ? ('<span class="frz-suspect">' + esc(e.suspect.name) + " (PID " + e.suspect.pid +
                 ", 占用 " + e.suspect.cpu_sec + "s CPU)</span>")
              : '<span class="muted">无（非 CPU 型）</span>';
            const cpuBA = (e.system_cpu_before == null ? "-" : e.system_cpu_before + "%") + " → " +
                          (e.system_cpu_after == null ? "-" : e.system_cpu_after + "%");
            const camTxt = e.cam_connected === true ? "在线"
                         : e.cam_connected === false ? "掉线" : "-";
            const noteCls = e.suspect ? "tag-bad" : (e.cam_connected === false ? "tag-warn" : "");
            return "<tr><td>" + t + "</td><td>" + dur + "</td><td>" + sp + "</td><td>" +
              cpuBA + "</td><td>" + camTxt + '</td><td><span class="' + noteCls + '">' +
              esc(e.note) + "</span></td></tr>";
          }).join("");
        }
      }
    } catch (e) {
      if (monitorHint) monitorHint.textContent = "读取失败：" + e.message;
    }
  }

  function startMonitorAuto() {
    if (!monitorTimer) { monitorTimer = setInterval(loadMonitor, 2000); loadMonitor(); }
  }
  function stopMonitorAuto() {
    if (monitorTimer) { clearInterval(monitorTimer); monitorTimer = null; }
  }
  const refreshMonitorBtn = document.getElementById("refreshMonitor");
  if (refreshMonitorBtn) refreshMonitorBtn.addEventListener("click", loadMonitor);

  // ===== 采集解码后端一键切换（GPU/CPU）=====
  let backendSwitching = false;
  const backendToggleBtn = document.getElementById("backendToggle");
  const backendMsg = document.getElementById("backendMsg");
  if (backendToggleBtn) backendToggleBtn.addEventListener("click", async function () {
    if (backendSwitching) return;
    const target = currentBackend === "gpu" ? "cpu" : "gpu";
    if (!confirm("确认把采集解码后端切换为 " + target.toUpperCase() +
        "？\n切换会短暂断开视频流（约 2~6 秒），AI 检测同步短暂中断。")) return;
    backendSwitching = true;
    backendToggleBtn.disabled = true;
    if (backendMsg) backendMsg.textContent = "切换中…（写入配置并触发采集重连）";
    try {
      const r = await api("/admin/api/capture/backend", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ backend: target }),
      });
      if (backendMsg) backendMsg.textContent = (r.ok ? "已切换到 " + target.toUpperCase() +
        "，等待生效（约 2~6 秒）…" : "切换失败：" + (r.msg || ""));
      if (r.ok) {
        // 等 reconnect + GPU 自校验完成后再刷新状态
        setTimeout(loadMonitor, 3000);
        setTimeout(loadMonitor, 6000);
        setTimeout(function () {
          if (backendMsg) backendMsg.textContent =
            "当前实际生效见上方「采集解码后端」；GPU 连接失败会自动降级 CPU";
        }, 6500);
      }
    } catch (e) {
      if (backendMsg) backendMsg.textContent = "切换失败：" + e.message;
    } finally {
      backendSwitching = false;
      backendToggleBtn.disabled = false;
    }
  });

  // ===== 标签切换 =====
  document.querySelectorAll(".tab").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll(".tab").forEach(function (b) { b.classList.remove("active"); });
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      document.getElementById("panel-members").classList.toggle("hidden", tab !== "members");
      document.getElementById("panel-cloud").classList.toggle("hidden", tab !== "cloud");
      document.getElementById("panel-carousel").classList.toggle("hidden", tab !== "carousel");
      document.getElementById("panel-video").classList.toggle("hidden", tab !== "video");
      document.getElementById("panel-monitor").classList.toggle("hidden", tab !== "monitor");
      document.getElementById("panel-stun").classList.toggle("hidden", tab !== "stun");
      document.getElementById("panel-clients").classList.toggle("hidden", tab !== "clients");
      if (tab === "cloud" && !cloudCache.length) loadCloud(1);
      if (tab === "carousel") loadCarouselCfg();
      if (tab === "video") loadCaptureCfg();
      if (tab === "monitor") startMonitorAuto(); else stopMonitorAuto();
      if (tab === "stun") loadStun();
      if (tab === "clients") startClientsAuto(); else stopClientsAuto();
    });
  });

  const logoutBtn = document.getElementById("logoutBtn");
  if (logoutBtn) logoutBtn.addEventListener("click", function () { window.location.href = "/admin/logout"; });
  const rm = document.getElementById("refreshMembers");
  if (rm) rm.addEventListener("click", function () { loadMembers(memPage); });
  const rc = document.getElementById("refreshCloud");
  if (rc) rc.addEventListener("click", function () { loadCloud(cloudPage); });

  // 弹窗：关闭 / 搜索 / 翻页 / 点击遮罩关闭
  const cpClose = document.getElementById("cloudPickClose");
  if (cpClose) cpClose.addEventListener("click", closeCloudPick);
  const mpClose = document.getElementById("memberPickClose");
  if (mpClose) mpClose.addEventListener("click", closeMemberPick);
  const cpSearch = document.getElementById("cloudPickSearch");
  if (cpSearch) cpSearch.addEventListener("input", function () { cloudPickPage = 1; renderCloudPick(); });
  const mpSearch = document.getElementById("memberPickSearch");
  if (mpSearch) mpSearch.addEventListener("input", function () { memberPickPage = 1; renderMemberPick(); });
  const cpModal = document.getElementById("cloudPickModal");
  if (cpModal) cpModal.addEventListener("click", function (e) { if (e.target.id === "cloudPickModal") closeCloudPick(); });
  const mpModal = document.getElementById("memberPickModal");
  if (mpModal) mpModal.addEventListener("click", function (e) { if (e.target.id === "memberPickModal") closeMemberPick(); });
  const cpPrev = document.getElementById("cloudPickPrev");
  if (cpPrev) cpPrev.addEventListener("click", function () { if (cloudPickPage > 1) { cloudPickPage--; renderCloudPick(); } });
  const cpNext = document.getElementById("cloudPickNext");
  if (cpNext) cpNext.addEventListener("click", function () { if (cloudPickPage < cloudPickTotal) { cloudPickPage++; renderCloudPick(); } });
  const mpPrev = document.getElementById("memberPickPrev");
  if (mpPrev) mpPrev.addEventListener("click", function () { if (memberPickPage > 1) { memberPickPage--; renderMemberPick(); } });
  const mpNext = document.getElementById("memberPickNext");
  if (mpNext) mpNext.addEventListener("click", function () { if (memberPickPage < memberPickTotal) { memberPickPage++; renderMemberPick(); } });

  const memPrev = document.getElementById("memPrev");
  if (memPrev) memPrev.addEventListener("click", function () { if (memPage > 1) loadMembers(memPage - 1); });
  const memNext = document.getElementById("memNext");
  if (memNext) memNext.addEventListener("click", function () { if (memPage < memTotal) loadMembers(memPage + 1); });
  const cloudPrev = document.getElementById("cloudPrev");
  if (cloudPrev) cloudPrev.addEventListener("click", function () { if (cloudPage > 1) loadCloud(cloudPage - 1); });
  const cloudNext = document.getElementById("cloudNext");
  if (cloudNext) cloudNext.addEventListener("click", function () { if (cloudPage < cloudTotal) loadCloud(cloudPage + 1); });

  loadStatus();
  loadAllMembers();
  loadAllCloud();
  loadMembers(1);

  // ===== 推流方式（MJPEG / WebRTC）后台切换 =====
  const saveStreamBackendBtn = document.getElementById("saveStreamBackend");
  const streamBackendMsg = document.getElementById("streamBackendMsg");
  async function loadStreamBackend() {
    try {
      const d = await api("/admin/api/stream/backend");
      document.querySelectorAll('input[name="streamBackend"]').forEach(function (rb) {
        rb.checked = (rb.value === d.backend);
      });
    } catch (e) { /* 静默 */ }
  }
  if (saveStreamBackendBtn) {
    saveStreamBackendBtn.addEventListener("click", async function () {
      const sel = document.querySelector('input[name="streamBackend"]:checked');
      if (!sel) return;
      if (streamBackendMsg) streamBackendMsg.textContent = "保存中…";
      try {
        const d = await api("/admin/api/stream/backend", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ backend: sel.value }),
        });
        if (streamBackendMsg) streamBackendMsg.textContent = d.msg || "已保存。";
      } catch (e) {
        if (streamBackendMsg) streamBackendMsg.textContent = "保存失败：" + e.message;
      }
    });
  }

  // ===== 编码方式（NVENC / libx264）后台切换 =====
  const saveStreamEncoderBtn = document.getElementById("saveStreamEncoder");
  const streamEncoderMsg = document.getElementById("streamEncoderMsg");
  async function loadStreamEncoder() {
    try {
      const d = await api("/admin/api/stream/encoder");
      document.querySelectorAll('input[name="streamEncoder"]').forEach(function (rb) {
        rb.checked = (rb.value === d.encoder);
      });
      if (streamEncoderMsg) {
        streamEncoderMsg.textContent = d.nvenc_supported
          ? "（本机 NVENC 可用，推荐 GPU 编码）"
          : "（本机 NVENC 不可用，已自动回退 libx264）";
      }
    } catch (e) { /* 静默 */ }
  }
  if (saveStreamEncoderBtn) {
    saveStreamEncoderBtn.addEventListener("click", async function () {
      const sel = document.querySelector('input[name="streamEncoder"]:checked');
      if (!sel) return;
      if (streamEncoderMsg) streamEncoderMsg.textContent = "保存中…";
      try {
        const d = await api("/admin/api/stream/encoder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ encoder: sel.value }),
        });
        if (streamEncoderMsg) streamEncoderMsg.textContent = d.msg || "已保存。";
      } catch (e) {
        if (streamEncoderMsg) streamEncoderMsg.textContent = "保存失败：" + e.message;
      }
    });
  }

  // ===== STUN 配置（动态增删，无需重启）=====
  let stunCache = [];
  async function loadStun() {
    const hint = document.getElementById("stunHint");
    try {
      const d = await api("/admin/api/stun/list");
      stunCache = d.list || [];
      renderStun();
      if (hint) hint.textContent = "共 " + stunCache.length + " 条，启用中的将参与 NAT 穿透（实时生效，无需重启）。";
    } catch (e) {
      if (hint) hint.textContent = "读取失败：" + e.message;
    }
  }
  function renderStun() {
    const tb = document.getElementById("stunTableBody");
    if (!tb) return;
    if (!stunCache.length) {
      tb.innerHTML = '<tr><td colspan="6" class="muted">暂无 STUN 配置（默认列表会在首次启动时自动写入）</td></tr>';
      return;
    }
    // 按 sort_order 升序渲染，保证界面顺序与优先级一致
    const arr = stunCache.slice().sort(function (a, b) {
      return (a.sort_order - b.sort_order) || (a.id - b.id);
    });
    tb.innerHTML = arr.map(function (s, i) {
      const on = !!s.enabled;
      const sw = '<button type="button" class="sw' + (on ? " on" : "") +
        '" data-stun-toggle="' + s.id + '" data-on="' + (on ? 1 : 0) + '"' +
        ' title="点击' + (on ? "停用" : "启用") + '">' +
        '<span class="sw-dot"></span><span class="sw-txt">' + (on ? "启用" : "停用") + "</span></button>";
      const up = i === 0 ? "disabled" : "";
      const down = i === arr.length - 1 ? "disabled" : "";
      return "<tr>" +
        '<td><button class="btn-sm" ' + up + ' data-stun-up="' + s.id + '" title="上移（提高优先级）">↑</button>' +
        ' <button class="btn-sm" ' + down + ' data-stun-down="' + s.id + '" title="下移（降低优先级）">↓</button>' +
        ' <span class="muted">#' + (i + 1) + "</span></td>" +
        "<td>" + esc(s.url) + "</td>" +
        "<td>" + (esc(s.note) || '<span class="muted">-</span>') + "</td>" +
        '<td><span id="stun-health-' + s.id + '" class="muted">未测</span></td>' +
        "<td>" + sw + "</td>" +
        '<td><button class="btn-sm" data-stun-test="' + s.id + '" data-url="' + esc(s.url) + '">测试</button> ' +
        '<button class="btn-sm" data-stun-delete="' + s.id + '">删除</button></td></tr>';
    }).join("");
  }

  // 上移 / 下移：交换相邻项优先级后整体保存
  async function moveStun(id, dir) {
    const arr = stunCache.slice().sort(function (a, b) {
      return (a.sort_order - b.sort_order) || (a.id - b.id);
    });
    const i = arr.findIndex(function (x) { return x.id === id; });
    const j = i + dir;
    if (i < 0 || j < 0 || j >= arr.length) return;
    const tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
    const order = arr.map(function (x) { return x.id; });
    arr.forEach(function (x, idx) { x.sort_order = idx + 1; });
    stunCache = arr;
    renderStun();
    try {
      await api("/admin/api/stun/reorder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ order: order }),
      });
    } catch (e) { alert("排序保存失败：" + e.message); loadStun(); }
  }

  // 测试单个 STUN/TURN 地址连通性
  async function testStun(id, url) {
    const cell = document.getElementById("stun-health-" + id);
    if (cell) { cell.textContent = "测试中…"; cell.className = "muted"; }
    try {
      const d = await api("/admin/api/stun/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: id, url: url }),
      });
      const r = d.result || {};
      if (cell) {
        if (r.ok) {
          cell.textContent = "✓ 可达" + (r.latency_ms != null ? " " + r.latency_ms + "ms" : "");
          cell.className = "stun-ok";
        } else {
          cell.textContent = "✗ " + (r.error || "失败");
          cell.className = "stun-bad";
        }
      }
    } catch (e) {
      if (cell) { cell.textContent = "测试出错"; cell.className = "stun-bad"; }
    }
  }

  const addStunBtn = document.getElementById("addStun");
  if (addStunBtn) addStunBtn.addEventListener("click", async function () {
    const urlEl = document.getElementById("stunUrl");
    const noteEl = document.getElementById("stunNote");
    const url = (urlEl.value || "").trim();
    const note = (noteEl.value || "").trim();
    if (!url) { alert("请输入 STUN 地址（形如 stun:host:port）"); return; }
    try {
      await api("/admin/api/stun/add", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url, note: note }),
      });
      urlEl.value = "";
      noteEl.value = "";
      await loadStun();
    } catch (e) { alert("添加失败：" + e.message); }
  });

  const testStunInputBtn = document.getElementById("testStunInput");
  if (testStunInputBtn) testStunInputBtn.addEventListener("click", async function () {
    const urlEl = document.getElementById("stunUrl");
    const url = (urlEl.value || "").trim();
    if (!url) { alert("请先输入要测试的 STUN 地址（形如 stun:host:port）"); return; }
    const old = testStunInputBtn.textContent;
    testStunInputBtn.disabled = true;
    testStunInputBtn.textContent = "测试中…";
    try {
      const d = await api("/admin/api/stun/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url }),
      });
      const r = d.result || {};
      alert(r.ok ? ("✓ 可达" + (r.latency_ms != null ? "，" + r.latency_ms + "ms" : "") + (r.note ? "（" + r.note + "）" : ""))
                 : ("✗ 不可达：" + (r.error || "未知原因")));
    } catch (e) { alert("测试失败：" + e.message); }
    finally {
      testStunInputBtn.disabled = false;
      testStunInputBtn.textContent = old;
    }
  });

  const refreshStunBtn = document.getElementById("refreshStun");
  if (refreshStunBtn) refreshStunBtn.addEventListener("click", loadStun);

  // 一键测试全部：并行探测所有 STUN，在「连通性」列显示各自响应时间（延迟），并在提示区汇总
  const testAllStunBtn = document.getElementById("testAllStun");
  if (testAllStunBtn) testAllStunBtn.addEventListener("click", async function () {
    const hint = document.getElementById("stunHint");
    const old = testAllStunBtn.textContent;
    testAllStunBtn.disabled = true;
    testAllStunBtn.textContent = "测试中…";
    // 先把每行健康单元格置为测试中
    stunCache.forEach(function (s) {
      const cell = document.getElementById("stun-health-" + s.id);
      if (cell) { cell.textContent = "测试中…"; cell.className = "muted"; }
    });
    try {
      const d = await api("/admin/api/stun/test_all", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      if (!d || !d.results) throw new Error("无返回结果");
      let okCount = 0, best = null;
      d.results.forEach(function (r) {
        const cell = document.getElementById("stun-health-" + r.id);
        if (!cell) return;
        if (r.ok) {
          okCount++;
          cell.textContent = "✓ " + (r.latency_ms != null ? r.latency_ms + "ms" : "可达");
          cell.className = "stun-ok";
          if (r.latency_ms != null && (best === null || r.latency_ms < best.latency_ms)) best = r;
        } else {
          cell.textContent = "✗ " + (r.error || "失败");
          cell.className = "stun-bad";
        }
      });
      if (hint) {
        let msg = "已测 " + d.results.length + " 个，可达 " + okCount + " 个。";
        if (best) msg += " 最快：" + best.url + " " + best.latency_ms + "ms（排在前面的优先被使用）。";
        msg += " 可据此用「启用/停用」只保留响应快的。";
        hint.textContent = msg;
      }
    } catch (e) {
      if (hint) hint.textContent = "批量测试失败：" + e.message;
    } finally {
      testAllStunBtn.disabled = false;
      testAllStunBtn.textContent = old;
    }
  });

  // STUN 开关 / 优先级 / 测试 / 删除（事件委托，不干扰其它面板的点击处理）
  document.addEventListener("click", async function (e) {
    const t = e.target;
    const up = t.closest ? t.closest("[data-stun-up]") : null;
    if (up) { await moveStun(Number(up.dataset.stunUp), -1); return; }
    const down = t.closest ? t.closest("[data-stun-down]") : null;
    if (down) { await moveStun(Number(down.dataset.stunDown), +1); return; }
    const testBtn = t.closest ? t.closest("[data-stun-test]") : null;
    if (testBtn) { await testStun(Number(testBtn.dataset.stunTest), testBtn.dataset.url); return; }
    const tog = t.closest ? t.closest("[data-stun-toggle]") : null;
    if (tog) {
      const id = Number(tog.dataset.stunToggle);
      const next = tog.dataset.on === "1" ? 0 : 1;
      const txt = tog.querySelector(".sw-txt");
      tog.disabled = true;
      if (txt) txt.textContent = "…";
      try {
        const d = await api("/admin/api/stun/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: id, enabled: next === 1 }),
        });
        const on = !!d.enabled;
        tog.dataset.on = on ? "1" : "0";
        tog.classList.toggle("on", on);
        tog.title = "点击" + (on ? "停用" : "启用");
        if (txt) txt.textContent = on ? "启用" : "停用";
        const row = stunCache.find(function (x) { return x.id === id; });
        if (row) row.enabled = on ? 1 : 0;
      } catch (err) {
        if (txt) txt.textContent = tog.dataset.on === "1" ? "启用" : "停用";
        alert("切换失败：" + err.message);
      } finally {
        tog.disabled = false;
      }
      return;
    }
    const del = t.closest ? t.closest("[data-stun-delete]") : null;
    if (del) {
      if (!confirm("确定删除该 STUN 服务器？")) return;
      const id = Number(del.dataset.stunDelete);
      try {
        await api("/admin/api/stun/delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: id }),
        });
        await loadStun();
      } catch (err) { alert("删除失败：" + err.message); }
      return;
    }
  });

  // ===== 客户端情况 / 诊断日志 =====
  // 日志由客户端本地生成并上报；这里只展示「已存到服务器」的那部分。
  let clogCfg = null, clogAuto = null;
  let clogLog = { client_id: "", list: [], has_more: false, before_id: 0 };
  let clogClientStats = {};   // client_id -> 最近一次完整客户端记录（含 perf 快照）
  let shotClient = "", shotAuto = null, shotCurrentId = 0;   // 远程截图弹窗状态

  function clogFmtTime(ts) {
    if (!ts) return "—";
    const d = new Date(ts * 1000), z = function (n) { return ("0" + n).slice(-2); };
    return z(d.getMonth() + 1) + "-" + z(d.getDate()) + " " +
      z(d.getHours()) + ":" + z(d.getMinutes()) + ":" + z(d.getSeconds());
  }
  function clogShortUa(ua) {
    if (!ua) return "未知浏览器";
    if (/MicroMessenger/i.test(ua)) return "微信 WebView";
    if (/MiuiBrowser/i.test(ua)) return "小米浏览器";
    if (/Edg\//i.test(ua)) return "Edge";
    if (/Chrome\//i.test(ua)) return "Chrome";
    if (/Firefox\//i.test(ua)) return "Firefox";
    if (/Safari\//i.test(ua)) return "Safari";
    return ua.slice(0, 26);
  }
  function clogOverviewText(ov, extra) {
    if (!ov) return "";
    return "已存日志 " + (ov.total_logs || 0) + " 条 · 客户端 " + (ov.total_clients || 0) +
      " 个 · 日志库 " + ((ov.db_size || 0) / 1048576).toFixed(2) + " MB" + (extra || "");
  }
  function clogStatLine(s) {
    if (!s || typeof s !== "object") return "—";
    const p = [];
    if (s.ws_state) p.push("WS " + s.ws_state);
    if (s.stage) p.push("阶段 " + s.stage);
    if (s.frames != null) p.push("累计 " + s.frames + " 帧");
    if (s.frame_rate != null) p.push("近10s " + s.frame_rate + " 帧/s");
    if (s.last_frame_ago_s != null) p.push("最近帧 " + s.last_frame_ago_s + "s 前");
    return p.join(" · ") || "—";
  }

  /* ---- 性能诊断视图（数据来自客户端 __PERF__ 快照，随 stats 每 5s 上报）---- */
  function clogPerfLine(s) {
    const p = s && s.perf;
    if (!p) return "未上报（需加载新版大屏且日志开启）";
    const bits = [
      "卡顿 " + (p.max_stall_ms || 0) + "ms/" + (p.stall_count || 0) + "次",
      "长任务 " + (p.longtask_count || 0) + "/" + (p.longtask_max_ms || 0) + "ms",
      "画面 " + (p.video_state || "—") + " 帧" + (p.video_frames || 0)
    ];
    if (p.video_stall_s > 2) bits.push("停滞 " + p.video_stall_s + "s");
    return bits.join(" · ");
  }

  function renderClogPerf(cid) {
    const box = document.getElementById("clogPerfBox");
    if (!box) return;
    const c = clogClientStats[cid], p = c && c.stats && c.stats.perf;
    if (!p) {
      box.innerHTML = '<span class="muted">该客户端尚未上报性能快照：需加载新版大屏页面，' +
        '且日志采集处于开启状态。性能数据由客户端本地采样，非服务器推测。</span>';
      return;
    }
    function kv(title, pairs) {
      return '<div class="clog-perf-sec"><h4>' + esc(title) + '</h4>' +
        '<div class="clog-perf-kv">' + pairs.map(function (x) {
          return '<span>' + esc(x[0]) + '</span><b>' + esc(String(x[1])) + '</b>';
        }).join("") + '</div></div>';
    }
    let html = kv("性能总览 · 本客户端本地采样", [
      ["最大主线程卡顿", (p.max_stall_ms || 0) + " ms"],
      ["卡顿次数 (>250ms)", p.stall_count || 0],
      ["长任务 / 最长", (p.longtask_count || 0) + " 次 / " + (p.longtask_max_ms || 0) + " ms"],
      ["页面可见性", p.visibility || "—"],
      ["视频画面状态", p.video_state || "—"],
      ["已解码帧 / 帧停滞", (p.video_frames || 0) + " 帧 / " + (p.video_stall_s || 0) + " s"],
      ["video.paused / ended", String(p.video_paused) + " / " + String(p.video_ended)],
      ["视频轨道 readyState", p.track_ready || "—"],
      ["视频轨道数 / muted", (p.video_tracks || 0) + " 条 / " + (p.track_muted || 0)],
      ["尺寸 / readyState", (p.video_size || "—") + " / " + (p.video_ready || 0)]
    ]);
    const uw = (c && c.stats && c.stats.ui_work) || null;
    if (uw && Object.keys(uw).length) {
      html += kv("UI 重活耗时 (ms)", Object.keys(uw).map(function (k) {
        return [k, uw[k]];
      }));
    }
    if (p.stages && p.stages.length) {
      html += kv("四阶段耗时（最近一轮）", p.stages.slice(-4).map(function (x) {
        return [(x.t || "") + " " + (x.name || ""), (x.ms || 0) + " ms"];
      }));
    }
    if (p.recent_stalls && p.recent_stalls.length) {
      html += kv("最近主线程卡顿", p.recent_stalls.map(function (x) {
        return [x.t || "", (x.ms || 0) + " ms · " + (x.src || "")];
      }));
    }
    if (p.recent_longtasks && p.recent_longtasks.length) {
      html += kv("最近长任务", p.recent_longtasks.map(function (x) {
        return [x.t || "", (x.ms || 0) + " ms"];
      }));
    }
    box.innerHTML = html;
  }

  async function loadClogCfg() {
    try {
      const d = await api("/admin/api/client-log/config");
      clogCfg = d;
      const en = document.getElementById("clogEnabled");
      if (en) en.checked = !!d.enabled;
      const sh = document.getElementById("clogShotEnabled");
      if (sh) sh.checked = d.shot_enabled !== false;
      const fields = { clogClientMax: "client_max", clogServerMax: "server_max",
        clogRetention: "retention_days", clogShotMax: "shot_max", clogShotMaxKb: "shot_max_kb" };
      Object.keys(fields).forEach(function (id) {
        const el = document.getElementById(id);
        if (el) el.value = d[fields[id]];
      });
      setText("clogOverview", clogOverviewText(d.overview,
        " · 采集" + (d.enabled ? "已开启" : "已关闭") + " · 大屏版本 " + (d.build || "—")));
    } catch (e) { setText("clogOverview", "读取配置失败：" + e.message); }
  }

  async function saveClogCfg() {
    const msg = document.getElementById("clogCfgMsg");
    if (msg) msg.textContent = "保存中…";
    const body = {
      enabled: !!(document.getElementById("clogEnabled") || {}).checked,
      client_max: Number((document.getElementById("clogClientMax") || {}).value),
      server_max: Number((document.getElementById("clogServerMax") || {}).value),
      retention_days: Number((document.getElementById("clogRetention") || {}).value),
      shot_enabled: !!(document.getElementById("clogShotEnabled") || {}).checked,
      shot_max: Number((document.getElementById("clogShotMax") || {}).value),
      shot_max_kb: Number((document.getElementById("clogShotMaxKb") || {}).value)
    };
    try {
      await api("/admin/api/client-log/config", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      });
      await loadClogCfg();
      if (msg) msg.textContent = "已保存，客户端 30 秒内自动跟随";
    } catch (e) { if (msg) msg.textContent = "保存失败：" + e.message; }
  }

  function renderClogCard(c) {
    const st = c.stats || {}, online = !!c.online;
    const kv = [
      ["状态", online ? "在线（心跳正常）" : "离线 " + c.idle_sec + "s"],
      ["来源 IP", c.ip || "—"],
      ["浏览器", clogShortUa(c.ua)],
      ["大屏版本", c.build || "—"],
      ["首次 / 最近", clogFmtTime(c.first_seen) + " / " + clogFmtTime(c.last_seen)],
      ["已存日志", c.log_count + " 条"],
      ["实时状态", clogStatLine(st)],
      ["性能诊断", clogPerfLine(st)]
    ];
    return '<div class="clog-card' + (online ? " online" : "") + '">' +
      '<div class="clog-card-head"><span class="clog-card-id">' + esc(c.client_id) + '</span>' +
      '<span class="clog-badge ' + (online ? "on" : "off") + '">' +
      (online ? "● 当前连接" : "历史连接") + '</span></div>' +
      '<div class="clog-kv">' + kv.map(function (p) {
        return "<span>" + esc(p[0]) + "</span><b>" + esc(p[1]) + "</b>";
      }).join("") + '</div>' +
      (c.last_msg ? '<div class="clog-last" title="' + esc(c.last_msg) + '">最近：' + esc(c.last_msg) + '</div>' : "") +
      (st.reason ? '<div class="clog-last" title="' + esc(st.reason) + '">诊断：' + esc(st.reason) + '</div>' : "") +
      '<div class="clog-card-actions">' +
      '<button class="btn-sm btn-primary" data-clog-view="' + esc(c.client_id) + '">查看日志</button>' +
      '<button class="btn-sm" data-clog-clear="' + esc(c.client_id) + '">清空日志</button>' +
      '</div>' +
      '<div class="clog-card-actions">' +
      '<button class="btn-sm" data-shot-view="' + esc(c.client_id) + '">查看截图</button>' +
      '<button class="btn-sm" data-shot-one="' + esc(c.client_id) + '">截一张</button>' +
      '</div></div>';
  }

  async function loadClients() {
    try {
      const d = await api("/admin/api/client-log/clients");
      const list = d.clients || [];
      clogClientStats = {};
      list.forEach(function (c) { clogClientStats[c.client_id] = c; });
      const on = list.filter(function (c) { return c.online; });
      const off = list.filter(function (c) { return !c.online; });
      setText("clogOnlineCount", on.length);
      setText("clogHistoryCount", off.length);
      const a = document.getElementById("clogOnlineCards"), b = document.getElementById("clogHistoryCards");
      if (a) a.innerHTML = on.length ? on.map(renderClogCard).join("")
        : '<div class="clog-empty">暂无在线客户端（需打开新版大屏页面，且日志采集处于开启状态）</div>';
      if (b) b.innerHTML = off.length ? off.map(renderClogCard).join("")
        : '<div class="clog-empty">暂无历史连接</div>';
      setText("clogOverview", clogOverviewText(d.overview,
        " · 在线 " + (d.online || 0) + " / 历史 " + (d.history || 0) +
        " · 大屏版本 " + (d.build || "—")));
    } catch (e) { setText("clogOverview", "读取客户端失败：" + e.message); }
  }

  function startClientsAuto() {
    loadClogCfg(); loadClients();
    if (!clogAuto) clogAuto = setInterval(loadClients, 8000);
  }
  function stopClientsAuto() {
    if (clogAuto) { clearInterval(clogAuto); clogAuto = null; }
  }

  function clogModalOpen() { const m = document.getElementById("clogModal"); if (m) m.classList.remove("hidden"); }
  function clogModalClose() { const m = document.getElementById("clogModal"); if (m) m.classList.add("hidden"); }

  function renderClogLogs() {
    const ul = document.getElementById("clogLogList");
    if (!ul) return;
    if (!clogLog.list.length) {
      ul.innerHTML = '<li class="muted">该客户端还没有上传任何日志</li>';
      return;
    }
    ul.innerHTML = clogLog.list.map(function (l) {
      return '<li><span class="lt">' + esc(l.t || clogFmtTime(l.recv_ts)) + '</span>' +
        '<span class="src">' + esc(l.source || "-") + '</span>' +
        '<span class="lv-' + esc(l.level || "info") + ' msg">' + esc(l.msg) + '</span></li>';
    }).join("");
  }
  async function loadClogLogs(append) {
    if (!clogLog.client_id) return;
    try {
      const d = await api("/admin/api/client-log/logs?client_id=" +
        encodeURIComponent(clogLog.client_id) + "&limit=200&before_id=" +
        (append ? clogLog.before_id : 0));
      const rows = d.list || [];
      clogLog.list = append ? clogLog.list.concat(rows) : rows;
      clogLog.has_more = !!d.has_more;
      if (clogLog.list.length) clogLog.before_id = clogLog.list[clogLog.list.length - 1].id;
      renderClogLogs();
      renderClogPerf(clogLog.client_id);
      setText("clogModalMeta", "已显示 " + clogLog.list.length + " 条（最新在前）" +
        (clogLog.has_more ? " · 还有更早日志" : " · 已到最早"));
      const more = document.getElementById("clogModalMore");
      if (more) more.disabled = !clogLog.has_more;
    } catch (e) { setText("clogModalMeta", "读取失败：" + e.message); }
  }
  function openClogLogs(cid) {
    clogLog = { client_id: cid, list: [], has_more: false, before_id: 0 };
    setText("clogModalId", cid);
    clogModalOpen();
    renderClogPerf(cid);
    loadClogLogs(false);
  }
  async function clearClogLogs(cid) {
    if (!confirm("确定清空" + (cid ? "客户端 " + cid : "全部客户端") +
      "已上传服务端的日志？不影响客户端本地日志与任何业务数据。")) return;
    try {
      const d = await api("/admin/api/client-log/clear", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cid ? { client_id: cid } : {})
      });
      await loadClients();
      if (clogLog.client_id && (!cid || cid === clogLog.client_id)) await loadClogLogs(false);
      alert("已清空 " + (d.deleted || 0) + " 条日志");
    } catch (e) { alert("清空失败：" + e.message); }
  }

  const refreshClientsBtn = document.getElementById("refreshClients");
  if (refreshClientsBtn) refreshClientsBtn.addEventListener("click", function () { loadClogCfg(); loadClients(); });
  const saveClogCfgBtn = document.getElementById("saveClogCfg");
  if (saveClogCfgBtn) saveClogCfgBtn.addEventListener("click", saveClogCfg);
  const clearAllClogBtn = document.getElementById("clearAllClientLogs");
  if (clearAllClogBtn) clearAllClogBtn.addEventListener("click", function () { clearClogLogs(null); });
  const clogPanel = document.getElementById("panel-clients");
  if (clogPanel) clogPanel.addEventListener("click", function (e) {
    const t = e.target;
    if (!t || !t.closest) return;
    const v = t.closest("[data-clog-view]");
    if (v) { openClogLogs(v.dataset.clogView); return; }
    const c = t.closest("[data-clog-clear]");
    if (c) clearClogLogs(c.dataset.clogClear);
  });
  const cmClose = document.getElementById("clogModalClose");
  if (cmClose) cmClose.addEventListener("click", clogModalClose);
  const cmMask = document.getElementById("clogModal");
  if (cmMask) cmMask.addEventListener("click", function (e) { if (e.target.id === "clogModal") clogModalClose(); });
  const cmRefresh = document.getElementById("clogModalRefresh");
  if (cmRefresh) cmRefresh.addEventListener("click", function () { loadClogLogs(false); });
  const cmMore = document.getElementById("clogModalMore");
  if (cmMore) cmMore.addEventListener("click", function () { loadClogLogs(true); });
  const cmClear = document.getElementById("clogModalClear");
  if (cmClear) cmClear.addEventListener("click", function () { if (clogLog.client_id) clearClogLogs(clogLog.client_id); });

  /* =====================================================================
     远程截图模块：后台下发 -> 客户端回传 -> 网格查看 / 大图 / 删除
     仅在弹窗打开时每 5s 自动刷新；关闭即停定时器，不做常驻请求。
     ===================================================================== */
  const SHOT_STATUS = {
    pending: "等待客户端领取（客户端需在线，5 秒内自动领取）",
    taken: "客户端已领取，正在截图", running: "正在截图", done: "已完成",
    failed: "客户端截图失败", expired: "已过期（客户端 10 分钟内未领取）"
  };

  function shotModalOpen() {
    const m = document.getElementById("shotModal");
    if (m) m.classList.remove("hidden");
  }
  function shotModalClose() {
    const m = document.getElementById("shotModal");
    if (m) m.classList.add("hidden");
    if (shotAuto) { clearInterval(shotAuto); shotAuto = null; }
    shotClient = "";
    shotLightboxClose();
  }
  function shotImgUrl(id) {
    return "/admin/api/client-log/shot/" + id + "?_=" + Date.now();
  }
  function shotFmtSize(n) {
    n = Number(n) || 0;
    return n >= 1024 ? (n / 1024).toFixed(1) + " KB" : n + " B";
  }

  async function loadShotCommands() {
    if (!shotClient) return;
    try {
      const d = await api("/admin/api/client-log/commands?client_id=" +
        encodeURIComponent(shotClient) + "&limit=5");
      const list = d.list || [];
      const last = list[0];
      let txt = "尚无截图指令";
      if (last) {
        txt = "最近指令 #" + last.id + " · " +
          "单张" + " · " +
          (SHOT_STATUS[last.status] || last.status) +
          (last.result ? " · " + last.result : "") +
          " · 下发于 " + clogFmtTime(last.created_at);
      }
      const cfg = clogCfg || {};
      txt += " · 服务端保留 " + (cfg.shot_max || 60) + " 张/客户端" +
        (cfg.shot_enabled === false ? " · 截图已关闭" : "");
      setText("shotCmdMeta", txt);
    } catch (e) { setText("shotCmdMeta", "读取指令状态失败：" + e.message); }
  }

  function renderShots(list) {
    const grid = document.getElementById("shotGrid");
    if (!grid) return;
    if (!list.length) {
      grid.innerHTML = '<div class="shot-empty">该客户端还没有回传截图。' +
        '点上方「截一张」，客户端在线时会在 5 秒内领取指令并回传画面。</div>';
      return;
    }
    grid.innerHTML = list.map(function (s) {
      return '<div class="shot-item">' +
        '<img src="' + shotImgUrl(s.id) + '" alt="客户端截图 ' + s.id +
        '" data-shot-open="' + s.id + '">' +
        '<div class="shot-item-meta">' +
        '<b>' + esc(clogFmtTime(s.ts)) + '</b> · #' + s.id + ' · ' +
        esc((s.width || 0) + "x" + (s.height || 0)) + ' · ' + esc(shotFmtSize(s.size)) +
        (s.note ? '<div class="shot-note-line">' + esc(s.note) + '</div>' : "") +
        '</div>' +
        '<div class="shot-item-actions">' +
        '<button class="btn-sm" data-shot-open="' + s.id + '">查看大图</button>' +
        '<button class="btn-sm" data-shot-del="' + s.id + '">删除</button>' +
        '</div></div>';
    }).join("");
  }

  async function loadShots() {
    if (!shotClient) return;
    try {
      const d = await api("/admin/api/client-log/shots?client_id=" +
        encodeURIComponent(shotClient) + "&limit=60");
      renderShots(d.list || []);
    } catch (e) {
      const grid = document.getElementById("shotGrid");
      if (grid) grid.innerHTML = '<div class="shot-empty">读取截图失败：' + esc(e.message) + '</div>';
    }
  }

  async function requestShot(mode) {
    if (!shotClient) return;
    const meta = document.getElementById("shotCmdMeta");
    try {
      const d = await api("/admin/api/client-log/shot/request", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_id: shotClient, mode: "one" })
      });
      if (meta) meta.textContent = "指令 #" + d.id + " 已下发 · " + (d.msg || "");
      await loadShotCommands();
      setTimeout(loadShots, 2500);
    } catch (e) {
      if (meta) meta.textContent = "下发失败：" + e.message;
    }
  }

  function openShots(cid) {
    shotClient = cid;
    setText("shotModalId", cid);
    shotModalOpen();
    loadShots();
    loadShotCommands();
    if (shotAuto) clearInterval(shotAuto);
    shotAuto = setInterval(function () { loadShots(); loadShotCommands(); }, 5000);
  }

  function shotLightboxClose() {
    const m = document.getElementById("shotLightbox");
    if (m) m.classList.add("hidden");
    shotCurrentId = 0;
  }
  function shotLightboxOpen(id, meta) {
    shotCurrentId = id;
    const img = document.getElementById("shotLightboxImg");
    if (img) img.src = shotImgUrl(id);
    setText("shotLightboxMeta", meta || ("截图 #" + id));
    const m = document.getElementById("shotLightbox");
    if (m) m.classList.remove("hidden");
  }

  async function deleteShot(id) {
    try {
      await api("/admin/api/client-log/shot/" + id, { method: "DELETE" });
      if (shotCurrentId === id) shotLightboxClose();
      await loadShots();
    } catch (e) { alert("删除失败：" + e.message); }
  }

  async function clearShots() {
    if (!shotClient) return;
    if (!confirm("确定清空客户端 " + shotClient + " 的全部截图？只影响服务端截图，不影响日志与业务数据。")) return;
    try {
      const d = await api("/admin/api/client-log/shots/clear", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ client_id: shotClient })
      });
      shotLightboxClose();
      await loadShots();
      alert("已清空 " + (d.deleted || 0) + " 张截图");
    } catch (e) { alert("清空失败：" + e.message); }
  }

  const clogPanelForShot = document.getElementById("panel-clients");
  if (clogPanelForShot) clogPanelForShot.addEventListener("click", function (e) {
    const t = e.target;
    if (!t || !t.closest) return;
    const v = t.closest("[data-shot-view]");
    if (v) { openShots(v.dataset.shotView); return; }
    const one = t.closest("[data-shot-one]");
    if (one) { openShots(one.dataset.shotOne); requestShot("one"); return; }
  });

  const shotModalEl = document.getElementById("shotModal");
  if (shotModalEl) shotModalEl.addEventListener("click", function (e) {
    if (e.target.id === "shotModal") { shotModalClose(); return; }
    const t = e.target;
    if (!t || !t.closest) return;
    const open = t.closest("[data-shot-open]");
    if (open) {
      shotLightboxOpen(Number(open.dataset.shotOpen),
        "截图 #" + open.dataset.shotOpen + " · 客户端 " + shotClient);
      return;
    }
    const del = t.closest("[data-shot-del]");
    if (del) { deleteShot(Number(del.dataset.shotDel)); }
  });
  const shotCloseBtn = document.getElementById("shotModalClose");
  if (shotCloseBtn) shotCloseBtn.addEventListener("click", shotModalClose);
  const shotRefreshBtn = document.getElementById("shotRefresh");
  if (shotRefreshBtn) shotRefreshBtn.addEventListener("click", function () { loadShots(); loadShotCommands(); });
  const shotOneBtn = document.getElementById("shotOne");
  if (shotOneBtn) shotOneBtn.addEventListener("click", function () { requestShot("one"); });
  const shotClearBtn = document.getElementById("shotClear");
  if (shotClearBtn) shotClearBtn.addEventListener("click", clearShots);
  const shotLbClose = document.getElementById("shotLightboxClose");
  if (shotLbClose) shotLbClose.addEventListener("click", shotLightboxClose);
  const shotLbDel = document.getElementById("shotLightboxDelete");
  if (shotLbDel) shotLbDel.addEventListener("click", function () { if (shotCurrentId) deleteShot(shotCurrentId); });
  const shotLbMask = document.getElementById("shotLightbox");
  if (shotLbMask) shotLbMask.addEventListener("click", function (e) { if (e.target.id === "shotLightbox") shotLightboxClose(); });
})();

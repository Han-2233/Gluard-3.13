/* stream-chain.js — 后台「视频设置」播放方案链：4 个方案各自开关 + ↑↓ 调顺序，
   外加「链用尽后定时从链首重试」开关与重试间隔（秒）。
   独立模块，不依赖 admin.js 内部作用域；只调用 /admin/api/stream/chain。
   数组顺序 = 优先级（前面的不行自动试下一个），on = 是否参与。
   链之外没有任何隐式兜底：④ MJPEG 默认关闭，链走完就停在失败；
   4 个开关全关则不启动任何播放方案。重试默认关闭，间隔默认 60s。
   保存后服务端 bump BUILD，驻留大屏数秒内自动重载并从头按新链启动。 */
(function () {
  "use strict";

  var IDS = ["flv", "hls", "webrtc", "mjpeg"];
  var META = {
    flv: {
      label: "① HTTP-FLV", tag: "主路径", cls: "tag-ok",
      desc: "一条 HTTP 长连接持续推 H.264，服务端只编码一次、所有端共用；需要 MSE + fetch 流式响应（iOS 会自动跳过）。"
    },
    hls: {
      label: "② HLS", tag: "兜底", cls: "tag-warn",
      desc: "m3u8 + TS 分片；iOS 可原生 <video> 零 JS，其余用 hls.js + MSE，兼容性最好。"
    },
    webrtc: {
      label: "③ WebRTC", tag: "保留", cls: "",
      desc: "DTLS-SRTP 逐端会话，代码完整保留。缺 RTCPeerConnection 的浏览器会自动跳过；打开开关才加入链。"
    },
    mjpeg: {
      label: "④ MJPEG", tag: "兼容·默认关", cls: "",
      desc: "原 <img> 长响应逻辑，零 JS、所有浏览器可用，但每客户端需单独压 JPEG。只有打开这个开关才会被启动；不会再作为链外的隐式兜底。"
    }
  };

  var box = document.getElementById("streamChainBox");
  if (!box) return;
  var retryBox = document.getElementById("streamRetryBox");
  var msgEl = document.getElementById("streamChainMsg");
  var stateEl = document.getElementById("streamChainState");
  var saveBtn = document.getElementById("saveStreamChain");

  var chain = [];            // 当前编辑中的链
  var savedChain = [];       // 服务端已生效的链（展示用，不把未保存改动说成「已生效」）
  var savedSig = "";
  var retryOn = false, retrySec = 60;
  var savedRetryOn = false, savedRetrySec = 60, savedFullSig = "";
  var secMin = 5, secMax = 3600;

  function clone(c) { return c.map(function (x) { return { id: x.id, on: x.on }; }); }
  function sig(c) {
    return c.map(function (x) { return x.id + ":" + (x.on ? "1" : "0"); }).join(">");
  }
  function fullSig() { return sig(chain) + "|" + (retryOn ? "1" : "0") + "|" + retrySec; }
  function isDirty() { return savedFullSig !== "" && fullSig() !== savedFullSig; }
  function human(c) {
    var a = c.filter(function (x) { return x.on; }).map(function (x) { return META[x.id].label; });
    return a.length ? a.join(" → ") : "（全部关闭）不启动任何播放方案";
  }
  function retryHuman(on, sec) {
    return on ? ("开启，每 " + sec + "s 从链首重试") : "关闭（链走完即停住）";
  }
  function setMsg(t, bad) {
    if (!msgEl) return;
    msgEl.textContent = t || "";
    msgEl.style.color = bad ? "#ff9b9b" : "#8b95ad";
  }
  function updateState() {
    var dirty = isDirty();
    if (stateEl) {
      stateEl.textContent = "服务端当前生效：" +
        (savedChain.length ? human(savedChain) : "读取中…") +
        "　|　定时重试：" + (savedFullSig ? retryHuman(savedRetryOn, savedRetrySec) : "读取中…") +
        (dirty ? "　⚠ 有未保存的改动，必须点「保存链设置」才会生效" : "");
      stateEl.style.color = dirty ? "#ff9b9b" : "";
      stateEl.style.fontWeight = dirty ? "700" : "";
    }
    // 【2026-11-15】三次出现「拨了开关以为已生效、其实没点保存」。
    // 脏状态时把保存按钮做成醒目主按钮，视觉上无法忽略。
    if (saveBtn) {
      saveBtn.style.background = dirty ? "#c2410c" : "";
      saveBtn.style.color = dirty ? "#fff" : "";
      saveBtn.style.boxShadow = dirty ? "0 0 0 2px rgba(194,65,12,.35)" : "";
    }
  }
  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function renderRetry() {
    if (!retryBox) return;
    retryBox.innerHTML =
      '<div style="border:1px solid #e2e8f0;border-radius:8px;padding:.6rem .75rem;' +
      'display:flex;align-items:center;gap:.9rem;flex-wrap:wrap;line-height:1.7">' +
        '<label style="display:flex;align-items:center;gap:.4rem;cursor:pointer">' +
          '<input type="checkbox" id="streamRetryOn"' + (retryOn ? " checked" : "") + '> ' +
          '<b>链走完后定时从链首重试</b>' +
        '</label>' +
        '<label style="display:flex;align-items:center;gap:.35rem">重试间隔 ' +
          '<input type="number" id="streamRetrySec" min="' + secMin + '" max="' + secMax +
            '" step="1" value="' + retrySec + '" style="width:82px"> 秒' +
        '</label>' +
        '<span class="hint">默认关闭、默认 60 秒（范围 ' + secMin + '~' + secMax +
          '）。关闭时链走完就停住，不再自动重试；开启后按间隔周期从第一条启用方案重来。</span>' +
      '</div>';
  }

  function render() {
    var rows = chain.map(function (item, i) {
      var m = META[item.id];
      return '<tr data-chain-row="' + item.id + '">' +
        '<td style="width:64px"><b style="font-size:16px">' + (i + 1) + '</b></td>' +
        '<td style="width:170px"><b>' + m.label + '</b> <span class="tag ' + m.cls + '">' +
          m.tag + '</span></td>' +
        '<td style="color:#8b95ad;font-size:13px;line-height:1.6">' + esc(m.desc) + '</td>' +
        '<td style="width:100px"><label style="display:flex;align-items:center;gap:.35rem;cursor:pointer">' +
          '<input type="checkbox" data-chain-toggle="' + item.id + '"' + (item.on ? " checked" : "") + '> ' +
          (item.on ? '<span style="color:#8fb6ff">启用</span>' : '<span style="color:#8b95ad">关闭</span>') +
        '</label></td>' +
        '<td style="width:110px;white-space:nowrap">' +
          '<button class="btn-sm" data-chain-move="up" data-chain-id="' + item.id + '"' +
            (i === 0 ? " disabled" : "") + ' title="上移（更早被尝试）">↑</button> ' +
          '<button class="btn-sm" data-chain-move="down" data-chain-id="' + item.id + '"' +
            (i === chain.length - 1 ? " disabled" : "") + ' title="下移（更晚被尝试）">↓</button>' +
        '</td></tr>';
    }).join("");
    box.innerHTML = '<table class="tbl"><thead><tr>' +
      '<th>顺序</th><th>方案</th><th>说明</th><th>开关</th><th>调整顺序</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table>';
    renderRetry();
    updateState();
  }

  function preset(name) {
    if (name === "default") {
      return [{ id: "flv", on: true }, { id: "hls", on: true },
              { id: "webrtc", on: false }, { id: "mjpeg", on: false }];
    }
    if (name === "all") return IDS.map(function (id) { return { id: id, on: true }; });
    if (name === "reverse") {
      return [{ id: "mjpeg", on: true }, { id: "webrtc", on: true },
              { id: "hls", on: true }, { id: "flv", on: true }];
    }
    if (name === "none") return IDS.map(function (id) { return { id: id, on: false }; });
    if (IDS.indexOf(name) >= 0) {
      return IDS.map(function (id) { return { id: id, on: (id === name) }; });
    }
    return null;
  }

  async function api(url, opt) {
    var r = await fetch(url, opt || {});
    var d = await r.json().catch(function () { return {}; });
    if (!r.ok || d.ok === false) throw new Error(d.msg || ("HTTP " + r.status));
    return d;
  }

  function commitSaved(d) {
    chain = d.chain && d.chain.length ? d.chain : preset("default");
    savedChain = clone(chain);
    savedSig = sig(chain);
    retryOn = !!d.retry_on;
    retrySec = Number(d.retry_sec) || 60;
    if (Number(d.retry_sec_min)) secMin = Number(d.retry_sec_min);
    if (Number(d.retry_sec_max)) secMax = Number(d.retry_sec_max);
    savedRetryOn = retryOn;
    savedRetrySec = retrySec;
    savedFullSig = fullSig();
  }

  async function load() {
    try {
      var d = await api("/admin/api/stream/chain");
      commitSaved(d);
      render();
      setMsg("");
    } catch (e) {
      setMsg("读取链配置失败：" + e.message, true);
    }
  }

  async function save() {
    if (!saveBtn) return;
    setMsg("保存中…");
    saveBtn.disabled = true;
    try {
      var d = await api("/admin/api/stream/chain", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chain: chain, retry_on: retryOn, retry_sec: retrySec })
      });
      commitSaved(d);
      render();
      setMsg(d.msg || "已保存。");
    } catch (e) {
      setMsg("保存失败：" + e.message, true);
    } finally {
      saveBtn.disabled = false;
    }
  }

  box.addEventListener("change", function (e) {
    var t = e.target;
    var id = t && t.getAttribute && t.getAttribute("data-chain-toggle");
    if (!id) return;
    chain.forEach(function (x) { if (x.id === id) x.on = !!t.checked; });
    render();
  });

  box.addEventListener("click", function (e) {
    var btn = e.target;
    while (btn && btn !== box && !(btn.getAttribute && btn.getAttribute("data-chain-move"))) {
      btn = btn.parentNode;
    }
    if (!btn || btn === box) return;
    var dir = btn.getAttribute("data-chain-move");
    var id = btn.getAttribute("data-chain-id");
    var i = -1;
    chain.forEach(function (x, k) { if (x.id === id) i = k; });
    var j = dir === "up" ? i - 1 : i + 1;
    if (i < 0 || j < 0 || j >= chain.length) return;
    var tmp = chain[i]; chain[i] = chain[j]; chain[j] = tmp;
    render();
  });

  if (retryBox) {
    retryBox.addEventListener("change", function (e) {
      var t = e.target;
      if (!t || !t.id) return;
      if (t.id === "streamRetryOn") { retryOn = !!t.checked; updateState(); }
      if (t.id === "streamRetrySec") {
        var v = parseInt(t.value, 10);
        if (!isFinite(v)) v = 60;
        retrySec = Math.max(secMin, Math.min(secMax, v));
        t.value = retrySec;
        updateState();
      }
    });
  }

  document.querySelectorAll("[data-chain-preset]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var p = preset(btn.getAttribute("data-chain-preset"));
      if (!p) return;
      chain = p;
      render();
      setMsg("已套用预设（尚未保存），点「保存链设置」后大屏自动刷新。");
    });
  });

  if (saveBtn) saveBtn.addEventListener("click", save);

  // 有未保存改动时离开页面拦一下，避免「以为改了、其实没保存」再次发生。
  window.addEventListener("beforeunload", function (e) {
    if (!isDirty()) return;
    e.preventDefault();
    e.returnValue = "";
  });

  load();
})();

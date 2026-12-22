/* live-hls-wc-demux.js — ② HLS：MPEG-TS 容器解包（.ts 分片字节 → H.264 NALU → AVCC 帧）。
   职能边界：只做字节解析，不解码、不渲染、不拉流、不碰播放链、不碰 ①③④。
   用途：为 ② 的 WebCodecs 直解路径提供 avcC 序列头与 AVCC 帧负载（微信零点击特例）。

   MPEG-TS（本服务端由 PyAV mux，188 字节包，H.264 Annex-B）：
     TS 包  : sync(0x47) + flags/PID(3) → payload；PUSI=1 表示新 PES/section 起点
     PAT(0) : program_number → PMT 的 PID
     PMT    : stream_type 0x1b(AVC) → 视频 ESPID
     PES    : 00 00 01 + stream_id + len + header → payload(Annex-B NALU)
     NALU   : 00 00 01 / 00 00 00 01 分隔；type 7=SPS 8=PPS 5=IDR 1=非关键帧

   对外接口（对齐 live-flv-wc-demux.js 的 flvDemux）：
     L.hlsTsDemux({ onSequenceHeader, onFrame, onError }) → { push(Uint8Array), broken() }
     L.hlsBuildAvcC(sps, pps) → AVCDecoderConfigurationRecord（喂 L.flvParseAvcC）
*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var TS_PKT = 188, SYNC = 0x47;

  function nalType(n) { return n.length ? (n[0] & 0x1F) : 0; }

  /* Annex-B → NALU 列表（跳过起始码与尾部 0） */
  function splitAnnexB(buf) {
    var starts = [], i = 0;
    while (i + 2 < buf.length) {
      if (buf[i] === 0 && buf[i + 1] === 0 && buf[i + 2] === 1) {
        starts.push(i + 3);
        i += 3;
      } else {
        i++;
      }
    }
    var out = [];
    for (var k = 0; k < starts.length; k++) {
      var s = starts[k];
      var e = (k + 1 < starts.length) ? (starts[k + 1] - 1) : buf.length;
      while (e > s && buf[e - 1] === 0) e--;
      if (e > s) out.push(buf.subarray(s, e));
    }
    return out;
  }

  /* NALU 列表 → AVCC（每个 NALU 前 4 字节大端长度），WebCodecs EncodedVideoChunk 需要 */
  function toAvcc(nals) {
    var total = 0, i;
    for (i = 0; i < nals.length; i++) total += 4 + nals[i].length;
    var out = new Uint8Array(total), o = 0;
    for (i = 0; i < nals.length; i++) {
      var n = nals[i];
      out[o++] = (n.length >>> 24) & 0xFF;
      out[o++] = (n.length >>> 16) & 0xFF;
      out[o++] = (n.length >>> 8) & 0xFF;
      out[o++] = n.length & 0xFF;
      out.set(n, o);
      o += n.length;
    }
    return out;
  }

  /* SPS + PPS → avcC。复用本服务器既有的 SPS（Main profile 640x480）。 */
  L.hlsBuildAvcC = function (sps, pps) {
    if (!sps || !pps || sps.length < 4 || pps.length < 1) return null;
    var out = new Uint8Array(6 + 2 + sps.length + 1 + 2 + pps.length);
    out[0] = 1;
    out[1] = sps[1]; out[2] = sps[2]; out[3] = sps[3];
    out[4] = 0xFF;                      /* lengthSizeMinusOne = 3 (4 字节) */
    out[5] = 0xE1;                      /* numOfSPS = 1 */
    out[6] = (sps.length >>> 8) & 0xFF; out[7] = sps.length & 0xFF;
    out.set(sps, 8);
    var o = 8 + sps.length;
    out[o++] = 1;                       /* numOfPPS = 1 */
    out[o++] = (pps.length >>> 8) & 0xFF; out[o++] = pps.length & 0xFF;
    out.set(pps, o);
    return out;
  };

  /* 从 PES 头解析 PTS（90kHz → 毫秒）；解析不到返回 null */
  function pesPts(d) {
    if (!d || d.length < 14 || (d[7] & 0x80) === 0) return null;
    try {
      var v = ((d[9] >>> 1) & 0x07) * 1073741824 +
              d[10] * 4194304 +
              ((d[11] >>> 1) & 0x7F) * 32768 +
              d[12] * 128 +
              ((d[13] >>> 1) & 0x7F);
      return Math.round(v / 90);
    } catch (e) { return null; }
  }

  /* TS demuxer：push(chunk) 增量喂入。一个实例服务一个分片；跨分片的 SPS/PPS
     由渲染层缓存，某分片缺带内序列头时用缓存 avcC 配置解码器。 */
  L.hlsTsDemux = function (opts) {
    opts = opts || {};
    var onSeq = opts.onSequenceHeader || function () {};
    var onFrame = opts.onFrame || function () {};
    var onError = opts.onError || function () {};

    var buf = new Uint8Array(0);
    var syncLost = false;
    var patPid = 0, videoPid = -1;
    var patSec = null, pmtSec = null;
    var pes = null;                     /* 当前 PES：{ pid, data:[] } */
    var seenSeq = false;
    var broken = false;

    function fail(msg) {
      if (broken) return;
      broken = true;
      try { onError(msg); } catch (e) {}
    }

    /* section 收集：PUSI=1 开新 section（跳过 pointer_field），否则续接 */
    function section(cur, payload, pusi) {
      if (pusi) {
        if (!payload.length) return null;
        var ptr = payload[0];
        return { data: Array.prototype.slice.call(payload.subarray(1 + ptr)) };
      }
      if (!cur) return null;
      for (var i = 0; i < payload.length; i++) cur.data.push(payload[i]);
      return cur;
    }
    function takeSection(cur) {
      if (!cur || cur.data.length < 3) return null;
      var len = ((cur.data[1] & 0x0F) << 8) | cur.data[2];
      if (cur.data.length < 3 + len) return null;
      var sec = cur.data.slice(0, 3 + len);
      cur.data = cur.data.slice(3 + len);
      return sec;
    }
    function parsePat(sec) {
      if (!sec || sec[0] !== 0x00) return;
      var len = ((sec[1] & 0x0F) << 8) | sec[2];
      var end = 3 + len - 4;             /* 去掉 CRC */
      for (var i = 8; i + 4 <= end; i += 4) {
        var prog = (sec[i] << 8) | sec[i + 1];
        var pid = ((sec[i + 2] & 0x1F) << 8) | sec[i + 3];
        if (prog !== 0 && pid > 0) { patPid = pid; return; }
      }
    }
    function parsePmt(sec) {
      if (!sec || sec[0] !== 0x02) return;
      var len = ((sec[1] & 0x0F) << 8) | sec[2];
      var end = 3 + len - 4;
      if (sec.length < 12) return;
      var pil = ((sec[10] & 0x0F) << 8) | sec[11];
      var i = 12 + pil;
      while (i + 5 <= end) {
        var stype = sec[i];
        var pid = ((sec[i + 1] & 0x1F) << 8) | sec[i + 2];
        var esil = ((sec[i + 3] & 0x0F) << 8) | sec[i + 4];
        if ((stype === 0x1B || stype === 0x24) && pid > 0) { videoPid = pid; return; }
        i += 5 + esil;
      }
    }

    /* 一个 PES 收齐：拆 NALU → 提 SPS/PPS → 组 avcC → 送 AVCC 帧 */
    function flushPes() {
      if (!pes || !pes.data || pes.data.length < 9) { pes = null; return; }
      var d = new Uint8Array(pes.data);
      var pid = pes.pid;
      pes = null;
      if (videoPid >= 0 && pid !== videoPid) return;
      if (!(d[0] === 0 && d[1] === 0 && d[2] === 1)) return;
      var hdl = d[8];
      var start = 9 + hdl;
      if (start > d.length) return;
      var pts = pesPts(d);
      var nals = splitAnnexB(d.subarray(start));
      var sps = null, pps = null, vcl = [];
      for (var i = 0; i < nals.length; i++) {
        var t = nalType(nals[i]);
        if (t === 7) sps = nals[i];
        else if (t === 8) pps = nals[i];
        else if (t === 1 || t === 5) vcl.push({ nal: nals[i], key: t === 5 });
      }
      if (sps && pps) {
        var avcC = L.hlsBuildAvcC(sps, pps);
        if (avcC) { seenSeq = true; try { onSeq(avcC, pts); } catch (e) { fail('seq-cb:' + e); } }
      }
      if (!vcl.length) return;
      var key = false;
      for (var k = 0; k < vcl.length; k++) if (vcl[k].key) { key = true; break; }
      var only = [];
      for (var m = 0; m < vcl.length; m++) only.push(vcl[m].nal);
      try { onFrame({ key: key, ts: pts, data: toAvcc(only) }); }
      catch (e) { fail('frame-cb:' + e); }
    }

    function handlePacket(pkt) {
      if (pkt.length < 4 || pkt[0] !== SYNC) return;
      var pusi = !!(pkt[1] & 0x40);
      var pid = ((pkt[1] & 0x1F) << 8) | pkt[2];
      var afc = (pkt[3] >>> 4) & 0x03;
      var off = 4;
      if (afc & 0x02) {                  /* 有 adaptation field */
        if (pkt.length < 5) return;
        off = 4 + 1 + pkt[4];
        if (off > pkt.length) return;
      }
      if (!(afc & 0x01)) return;         /* 仅 adaptation，无 payload */
      var payload = pkt.subarray(off);
      if (!payload.length) return;

      if (pid === 0x00) {
        patSec = section(patSec, payload, pusi);
        var s1 = takeSection(patSec);
        if (s1) parsePat(s1);
        return;
      }
      /* PMT：优先用 PAT 解析出的 patPid；PyAV 默认 0x1000，作为未解析到时的兜底 */
      if ((patPid > 0 && pid === patPid) || (videoPid < 0 && pid === 0x1000)) {
        pmtSec = section(pmtSec, payload, pusi);
        var s2 = takeSection(pmtSec);
        if (s2) parsePmt(s2);
        return;
      }
      /* 视频 PES：videoPid 已确定则只收它；未确定时先收首个带 PES 起始码的包试探 */
      if (videoPid < 0 || pid === videoPid) {
        if (pusi) { flushPes(); pes = { pid: pid, data: [] }; }
        if (pes) for (var i = 0; i < payload.length; i++) pes.data.push(payload[i]);
      }
    }

    function parse() {
      while (buf.length >= TS_PKT) {
        /* 找 sync：正常从 0 开始；丢步时向后重新同步（最多一个包） */
        if (buf[0] !== SYNC) {
          var moved = false;
          for (var j = 1; j < TS_PKT && j < buf.length; j++) {
            if (buf[j] === SYNC) { buf = buf.subarray(j); moved = true; break; }
          }
          if (!moved) { buf = buf.subarray(TS_PKT); syncLost = true; }
          continue;
        }
        handlePacket(buf.subarray(0, TS_PKT));
        if (broken) return;
        buf = buf.subarray(TS_PKT);
      }
    }

    return {
      push: function (chunk) {
        if (broken || !chunk || !chunk.length) return;
        var merged = new Uint8Array(buf.length + chunk.length);
        merged.set(buf, 0);
        merged.set(chunk, buf.length);
        buf = merged;
        parse();
      },
      /* 分片末尾调用：收齐最后一个 PES */
      end: function () { if (!broken) flushPes(); },
      hasSequence: function () { return seenSeq; },
      videoPid: function () { return videoPid; },
      broken: function () { return broken; }
    };
  };
})(window.__LIVE__);

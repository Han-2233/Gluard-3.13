/* live-flv-wc-demux.js — ① HTTP-FLV：FLV 容器解包（字节流 → 标签 / 视频帧）。
   职能边界：只做字节解析，不解码、不渲染、不碰播放链、不碰 ②③④。
   用途：为「WebCodecs 直解」路径提供 avcC 序列头与 AVCC 帧负载。

   FLV 结构（本服务器产出，video-only）：
     Header : 'FLV'(3) + version(1) + flags(1) + dataOffset(4) + PrevTagSize0(4) = 13 字节
     Tag    : type(1) + dataSize(3) + timestamp(3) + timestampExt(1) + streamId(3) = 11 字节
              + data(dataSize) + PrevTagSize(4)
     Video  : frameType(4b)+codecId(4b) + avcPacketType(1) + compositionTime(3) + payload
              avcPacketType=0 → AVCDecoderConfigurationRecord（即 avcC）
              avcPacketType=1 → AVCC 负载（4 字节长度前缀的 NALU）
*/
window.__LIVE__ = window.__LIVE__ || {};
(function (L) {
  var TAG_AUDIO = 8, TAG_VIDEO = 9, TAG_SCRIPT = 18;

  /* FLV 解包器：push(chunk) 增量喂入，命中即回调。 */
  L.flvDemux = function (opts) {
    opts = opts || {};
    var onSeq = opts.onSequenceHeader || function () {};
    var onFrame = opts.onFrame || function () {};
    var onAudio = opts.onAudio || function () {};
    var onError = opts.onError || function () {};

    var buf = new Uint8Array(0);
    var state = 'header';
    var tagType = 0, tagSize = 0, tagTs = 0;
    var broken = false;

    function fail(msg) {
      if (broken) return;
      broken = true;
      try { onError(msg); } catch (e) {}
    }

    function parse() {
      for (;;) {
        if (state === 'header') {
          if (buf.length < 13) return;
          if (buf[0] !== 0x46 || buf[1] !== 0x4C || buf[2] !== 0x56) {
            fail('bad-flv-signature');
            return;
          }
          buf = buf.subarray(13);
          state = 'taghead';
          continue;
        }
        if (state === 'taghead') {
          if (buf.length < 11) return;
          tagType = buf[0];
          tagSize = (buf[1] << 16) | (buf[2] << 8) | buf[3];
          tagTs = ((buf[4] << 16) | (buf[5] << 8) | buf[6]) + (buf[7] * 16777216);
          buf = buf.subarray(11);
          state = 'tagdata';
          continue;
        }
        /* tagdata */
        if (buf.length < tagSize + 4) return;
        var data = buf.subarray(0, tagSize);
        buf = buf.subarray(tagSize + 4);
        state = 'taghead';
        handle(tagType, tagTs, data);
        if (broken) return;
      }
    }

    function handle(type, ts, data) {
      if (type === TAG_VIDEO) {
        if (data.length < 5) return;
        var frameType = (data[0] & 0xF0) >> 4;   /* 1 = 关键帧 */
        var codecId = data[0] & 0x0F;             /* 7 = AVC */
        var avcType = data[1];                    /* 0 = 序列头, 1 = NALU 帧 */
        if (codecId !== 7) { fail('flv-codec-' + codecId); return; }
        var payload = data.subarray(5);
        if (avcType === 0) {
          try { onSeq(payload, ts); } catch (e) { fail('seq-cb:' + e); }
          return;
        }
        if (avcType === 1) {
          try {
            onFrame({ key: frameType === 1, ts: ts, data: payload });
          } catch (e) { fail('frame-cb:' + e); }
        }
        return;
      }
      if (type === TAG_AUDIO) {
        try { onAudio(ts, data); } catch (e) {}
        return;
      }
      if (type === TAG_SCRIPT) return;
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
      broken: function () { return broken; }
    };
  };

  /* ---- avcC / SPS 解析：供 WebCodecs 组装 VideoDecoderConfig ---- */

  function BitReader(bytes) {
    this.b = bytes || new Uint8Array(0);
    this.pos = 0;
  }
  BitReader.prototype.u = function (n) {
    var v = 0;
    for (var i = 0; i < n; i++) {
      if ((this.pos >> 3) >= this.b.length) return v;
      var bit = (this.b[this.pos >> 3] >> (7 - (this.pos & 7))) & 1;
      v = v * 2 + bit;
      this.pos++;
    }
    return v;
  };
  BitReader.prototype.ue = function () {
    var zeros = 0;
    while (this.u(1) === 0) {
      zeros++;
      if (zeros > 32) return 0;
    }
    var rest = this.u(zeros);
    return Math.pow(2, zeros) - 1 + rest;
  };
  BitReader.prototype.se = function () {
    var k = this.ue();
    return (k % 2) ? ((k + 1) / 2) : (-k / 2);
  };

  /* SPS 的 RBSP：去掉 1 字节 NAL 头 + 去掉防竞争字节（00 00 03 → 00 00）。
     不做这一步会解析出错误的宽高（本项目曾解析成 16x32，实际 640x480）。 */
  function spsRbsp(sps) {
    var b = (sps && sps.length > 1) ? sps.subarray(1) : new Uint8Array(0);
    var out = [];
    var zeros = 0;
    for (var i = 0; i < b.length; i++) {
      /* 防竞争字节：连续两个 0x00 后的 0x03，且其后一个字节 <= 0x03 时才是转义字节 */
      if (zeros >= 2 && b[i] === 3 && i + 1 < b.length && b[i + 1] <= 3) {
        zeros = 0; continue;                     /* 丢弃 0x03 */
      }
      out.push(b[i]);
      zeros = (b[i] === 0) ? zeros + 1 : 0;
    }
    return new Uint8Array(out);
  }

  /* SPS → { width, height }（baseline/main 精确；高 profile 走通用分支） */
  L.flvParseSps = function (sps) {
    try {
      var r = new BitReader(spsRbsp(sps));
      var profile = r.u(8);
      r.u(8);                    /* constraint flags */
      r.u(8);                    /* level_idc */
      r.ue();                    /* sps id */
      var chroma = 1;
      if (profile === 100 || profile === 110 || profile === 122 || profile === 244 ||
          profile === 44 || profile === 83 || profile === 86 || profile === 118 ||
          profile === 128 || profile === 138 || profile === 139 || profile === 134 ||
          profile === 135) {
        chroma = r.ue();
        if (chroma === 3) r.u(1);
        r.ue(); r.ue();
        r.u(1);
        var scaling = r.u(1);
        if (scaling) {
          var n = (chroma !== 3) ? 8 : 12;
          for (var i = 0; i < n; i++) {
            if (r.u(1)) {
              var last = 8, next = 8;
              for (var j = 0; j < (i < 6 ? 16 : 64); j++) {
                if (next !== 0) { var d = r.se(); next = (last + d + 256) % 256; }
                last = (next === 0) ? last : next;
              }
            }
          }
        }
      }
      r.ue();                    /* log2_max_frame_num_minus4 */
      var pocType = r.ue();
      if (pocType === 0) { r.ue(); }
      else if (pocType === 1) {
        r.u(1);
        r.se(); r.se();
        var cyc = r.ue();
        for (var k = 0; k < cyc; k++) r.se();
      }
      r.ue();                    /* max_num_ref_frames */
      r.u(1);                    /* gaps_in_frame_num_value_allowed */
      var wMbs = r.ue() + 1;
      var hMap = r.ue() + 1;
      var frameMbsOnly = r.u(1);
      if (!frameMbsOnly) r.u(1);  /* mb_adaptive_frame_field_flag */
      r.u(1);                    /* direct_8x8_inference_flag */
      var crop = r.u(1);
      var cl = 0, cr = 0, ct = 0, cb = 0;
      if (crop) { cl = r.ue(); cr = r.ue(); ct = r.ue(); cb = r.ue(); }
      var width = wMbs * 16;
      var height = (2 - frameMbsOnly) * hMap * 16;
      var subW = (chroma === 3) ? 1 : 2;
      var subH = (chroma === 1) ? 2 : 1;
      var cropX = subW, cropY = subH * (2 - frameMbsOnly);
      width -= (cl + cr) * cropX;
      height -= (ct + cb) * cropY;
      if (!(width > 0 && height > 0)) return null;
      return { width: width, height: height };
    } catch (e) {
      return null;
    }
  };

  /* avcC → { codec, description, width, height }
     description = 原始 AVCDecoderConfigurationRecord（WebCodecs 需要它） */
  L.flvParseAvcC = function (avcC) {
    if (!avcC || avcC.length < 7) return null;
    try {
      var profile = avcC[1], compat = avcC[2], level = avcC[3];
      var codec = 'avc1.' + hex2(profile) + hex2(compat) + hex2(level);
      var sps = null;
      var nSps = avcC[5] & 0x1F;
      if (nSps > 0 && avcC.length >= 8) {
        var spsLen = (avcC[6] << 8) | avcC[7];
        if (8 + spsLen <= avcC.length) {
          sps = avcC.subarray(8, 8 + spsLen);
        }
      }
      var dim = sps ? L.flvParseSps(sps) : null;
      return {
        codec: codec,
        description: avcC,
        width: dim ? dim.width : 0,
        height: dim ? dim.height : 0
      };
    } catch (e) {
      return null;
    }
  };

  function hex2(v) {
    var s = (v & 0xFF).toString(16);
    return s.length < 2 ? '0' + s : s;
  }
})(window.__LIVE__);

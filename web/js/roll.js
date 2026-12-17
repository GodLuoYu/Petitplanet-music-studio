/* ==========================================================================
   星布谷地 · 乐坊 — 可视化 Piano-Roll 时间轴画布（缩放、平移、跟随与命中交互）
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, fmtTimeMs, toast } = SV;

  const ROLL_PAD_L = 44;
  const ROLL_PAD_R = 12;

  function getRollTotalMeta(arr) {
    const speed = (arr && arr.playback && arr.playback.speed) || 1.0;
    const totalMs = arr
      ? Math.max(1000, arr.flute.duration_ms || 0, arr.uke.duration_ms || 0)
      : 1000;
    const totalPlayMs = totalMs / speed;
    const maxZoom = Math.max(6, Math.min(48, totalPlayMs / 5000));
    return { speed, totalMs, totalPlayMs, maxZoom };
  }

  function clampRollViewport(arr) {
    const meta = getRollTotalMeta(arr);
    const zoom = Math.max(1.0, Math.min(meta.maxZoom, Number(state.rollZoom) || 1.0));
    const viewSpanMs = meta.totalMs / zoom;
    const maxStartMs = Math.max(0, meta.totalMs - viewSpanMs);
    const viewStartMs = Math.max(0, Math.min(maxStartMs, Number(state.rollViewStartMs) || 0));
    state.rollZoom = zoom;
    state.rollViewStartMs = viewStartMs;
    return {
      ...meta,
      zoom,
      viewStartMs,
      viewSpanMs,
      viewEndMs: viewStartMs + viewSpanMs,
      maxStartMs,
    };
  }

  function fmtRollTickMs(ms, showTenths = false) {
    const sec = Math.max(0, ms / 1000);
    const m = Math.floor(sec / 60);
    if (showTenths) {
      const rem = (sec - m * 60).toFixed(1).padStart(4, '0');
      return `${m}:${rem}`;
    }
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function updateRollViewportUI(vp, playMs = -1) {
    const rangeEl = $('roll-view-range');
    const zoomLabel = $('roll-zoom-label');
    const slider = $('range-roll-zoom');
    const btnOut = $('btn-roll-zoom-out');
    const btnIn = $('btn-roll-zoom-in');
    const btnFit = $('btn-roll-zoom-fit');
    const track = $('roll-scrollbar-track');
    const thumb = $('roll-scrollbar-thumb');
    const playMarker = $('roll-sb-playhead');
    const selMarker = $('roll-sb-selected');

    if (!vp || !state.arranged) {
      if (rangeEl) rangeEl.textContent = '0:00 ~ 0:00';
      if (zoomLabel) zoomLabel.textContent = '1.0×';
      if (slider) { slider.value = '0'; slider.disabled = true; }
      if (btnOut) btnOut.disabled = true;
      if (btnIn) btnIn.disabled = true;
      if (btnFit) btnFit.disabled = true;
      if (track) track.classList.add('is-full');
      if (thumb) { thumb.style.left = '0px'; thumb.style.width = '100%'; }
      if (playMarker) playMarker.style.display = 'none';
      if (selMarker) selMarker.style.display = 'none';
      return;
    }

    const isZoomed = vp.zoom > 1.001;
    const startPlayMs = vp.viewStartMs / vp.speed;
    const endPlayMs = vp.viewEndMs / vp.speed;
    const spanSec = (endPlayMs - startPlayMs) / 1000;
    const tenths = spanSec < 12;

    if (rangeEl) {
      rangeEl.textContent = isZoomed
        ? `${fmtRollTickMs(startPlayMs, tenths)} ~ ${fmtRollTickMs(endPlayMs, tenths)} / ${fmtTimeMs(vp.totalPlayMs)}`
        : `0:00 ~ ${fmtTimeMs(vp.totalPlayMs)}`;
    }
    if (zoomLabel) {
      zoomLabel.textContent = vp.zoom >= 10 ? `${vp.zoom.toFixed(0)}×` : `${vp.zoom.toFixed(1)}×`;
      zoomLabel.className = `tag roll-zoom-badge mono${isZoomed ? ' sage' : ''}`;
    }
    if (slider) {
      slider.disabled = false;
      const sliderVal = vp.maxZoom > 1.001
        ? Math.round((Math.log(vp.zoom) / Math.log(vp.maxZoom)) * 100)
        : 0;
      slider.value = String(Math.max(0, Math.min(100, sliderVal)));
    }
    if (btnOut) btnOut.disabled = !isZoomed;
    if (btnIn) btnIn.disabled = vp.zoom >= vp.maxZoom - 0.01;
    if (btnFit) btnFit.disabled = !isZoomed;

    if (track && thumb) {
      track.classList.toggle('is-full', !isZoomed);
      const trackW = track.clientWidth || 1;
      if (!isZoomed) {
        thumb.style.left = '0px';
        thumb.style.width = '100%';
      } else {
        const thumbW = Math.max(26, Math.min(trackW, Math.round((1 / vp.zoom) * trackW)));
        const travelW = Math.max(0, trackW - thumbW);
        const progress = vp.maxStartMs > 0 ? (vp.viewStartMs / vp.maxStartMs) : 0;
        thumb.style.width = `${thumbW}px`;
        thumb.style.left = `${Math.round(progress * travelW)}px`;
      }
    }

    if (playMarker) {
      if (playMs >= 0 && vp.totalPlayMs > 0) {
        const pct = Math.max(0, Math.min(100, (playMs / vp.totalPlayMs) * 100));
        playMarker.style.left = `${pct.toFixed(2)}%`;
        playMarker.style.display = 'block';
        playMarker.classList.toggle('is-paused', Boolean(state.previewPaused && state.previewSource === 'workbench'));
      } else {
        playMarker.style.display = 'none';
        playMarker.classList.remove('is-paused');
      }
    }

    if (selMarker) {
      const selInst = state.selectedNoteInst === 'uke' ? 'uke' : 'flute';
      const primarySet = (state.selectedNotes && state.selectedNotes[selInst]) || new Set();
      const otherInst = selInst === 'uke' ? 'flute' : 'uke';
      const activeInst = primarySet.size > 0 ? selInst : otherInst;
      const activeSet = (state.selectedNotes && state.selectedNotes[activeInst]) || new Set();
      const evList = (state.arranged[activeInst] && state.arranged[activeInst].events) || [];
      const selEvs = activeSet.size > 0 ? evList.filter((x) => activeSet.has(x.id)) : [];
      if (selEvs.length && vp.totalMs > 0) {
        let minMs = Infinity;
        let maxMs = -Infinity;
        for (const ev of selEvs) {
          if (ev.ms < minMs) minMs = ev.ms;
          const endM = ev.ms + (ev.dur || 0);
          if (endM > maxMs) maxMs = endM;
        }
        const leftPct = Math.max(0, Math.min(100, (minMs / vp.totalMs) * 100));
        const rightPct = Math.max(leftPct, Math.min(100, (maxMs / vp.totalMs) * 100));
        selMarker.style.left = `${leftPct.toFixed(2)}%`;
        selMarker.style.width = selEvs.length > 1
          ? `max(3px, ${(rightPct - leftPct).toFixed(2)}%)`
          : '2px';
        selMarker.style.opacity = selEvs.length > 1 ? '0.65' : '1';
        selMarker.style.display = 'block';
      } else {
        selMarker.style.display = 'none';
      }
    }
  }

  function setRollZoom(nextZoom, anchorRatio = 0.5) {
    if (!state.arranged) return;
    const prev = clampRollViewport(state.arranged);
    const clampedZoom = Math.max(1.0, Math.min(prev.maxZoom, nextZoom));
    const ratio = Math.max(0, Math.min(1, anchorRatio));
    const anchorScoreMs = prev.viewStartMs + ratio * prev.viewSpanMs;
    const nextSpanMs = prev.totalMs / clampedZoom;
    const nextMaxStart = Math.max(0, prev.totalMs - nextSpanMs);
    state.rollZoom = clampedZoom;
    state.rollViewStartMs = Math.max(0, Math.min(nextMaxStart, anchorScoreMs - ratio * nextSpanMs));
    drawRollCanvas();
  }

  function panRollByScoreMs(deltaMs) {
    if (!state.arranged) return;
    const vp = clampRollViewport(state.arranged);
    if (vp.maxStartMs <= 0) return;
    state.rollViewStartMs = Math.max(0, Math.min(vp.maxStartMs, vp.viewStartMs + deltaMs));
    drawRollCanvas();
  }

  function ensureRollTimeVisible(scoreMs, preferRatio = 0.35) {
    if (!state.arranged) return;
    const vp = clampRollViewport(state.arranged);
    if (vp.zoom <= 1.001) return;
    const margin = vp.viewSpanMs * 0.06;
    if (scoreMs < vp.viewStartMs + margin || scoreMs > vp.viewEndMs - margin) {
      state.rollViewStartMs = Math.max(0, Math.min(vp.maxStartMs, scoreMs - vp.viewSpanMs * preferRatio));
    }
  }

  /** 计算笛子各音符在当前高级播放参数下的实际按下时刻与按住时长（用于时间轴所见即所得绘制与提示） */
  function computeRollEffectiveFluteMap(arr) {
    const map = new Map();
    if (!arr || !arr.flute || !arr.flute.events || !arr.flute.events.length) return map;
    const pb = arr.playback || {};
    const speed = Math.max(0.25, Number(pb.speed) || 1.0);
    const minPress = Math.max(15, Number(pb.min_press_ms ?? 35));
    const maxPress = Math.max(minPress, Number(pb.max_press_ms ?? 1200));
    const useNoteLen = pb.use_note_len !== undefined ? Boolean(pb.use_note_len) : true;
    const stagger = Math.max(0, Number(pb.chord_stagger_ms ?? 0));
    const retriggerGap = Math.max(0, Number(pb.retrigger_gap_ms ?? 20));

    const active = arr.flute.events
      .filter((e) => !e.skipped)
      .map((e) => {
        const msPlay = (Number(e.ms) || 0) / speed;
        const rawDurPlay = (Number(e.dur) || minPress) / speed;
        let durPlay;
        if (!useNoteLen) {
          durPlay = minPress;
        } else if (e.has_dur_ov) {
          durPlay = Math.max(15, rawDurPlay);
        } else {
          durPlay = Math.max(minPress, Math.min(maxPress, rawDurPlay));
        }
        return { idx: e.idx, key: e.key, msPlay, durPlay, rawDurPlay };
      })
      .sort((a, b) => a.msPlay - b.msPlay || a.idx - b.idx);

    let prevGroupMs = -1e9;
    let chordIdx = 0;
    const lastByKey = {};
    for (const item of active) {
      if (Math.abs(item.msPlay - prevGroupMs) < 1.0) {
        chordIdx += 1;
      } else {
        prevGroupMs = item.msPlay;
        chordIdx = 0;
      }
      const onPlay = item.msPlay + chordIdx * stagger;
      const rec = {
        idx: item.idx,
        onPlay,
        offPlay: onPlay + item.durPlay,
        durPlay: item.durPlay,
        rawDurPlay: item.rawDurPlay,
      };
      const prev = lastByKey[item.key];
      if (prev && prev.offPlay > rec.onPlay - retriggerGap) {
        prev.offPlay = Math.max(prev.onPlay + 15, rec.onPlay - retriggerGap);
        prev.durPlay = Math.max(15, prev.offPlay - prev.onPlay);
      }
      lastByKey[item.key] = rec;
      map.set(item.idx, rec);
    }

    // 同步转回 score-ms 坐标供画布直接绘制
    for (const rec of map.values()) {
      rec.effMs = rec.onPlay * speed;
      rec.effDur = rec.durPlay * speed;
    }
    return map;
  }

  function getWorkbenchPlayheadMs() {
    if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'workbench' && state.previewTotalMs > 0) {
      return state.previewCurMs;
    }
    const pb = state.sync && state.sync.playback;
    if (pb && pb.state === 'playing' && state.arrangedKey && pb.score_key === state.arrangedKey) {
      return pb.elapsed_ms;
    }
    return -1;
  }

  function roundRect(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.arcTo(x + w, y, x + w, y + h, rr);
    ctx.arcTo(x + w, y + h, x, y + h, rr);
    ctx.arcTo(x, y + h, x, y, rr);
    ctx.arcTo(x, y, x + w, y, rr);
    ctx.closePath();
  }

  function drawRollCanvas() {
    const wrap = $('roll-canvas-wrap');
    const canvas = $('roll-canvas');
    if (!wrap || !canvas) return;
    const rect = wrap.getBoundingClientRect();
    if (rect.width <= 10 || rect.height <= 10) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(rect.width * dpr);
    canvas.height = Math.floor(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    const W = rect.width;
    const H = rect.height;
    const padL = ROLL_PAD_L;
    const padR = ROLL_PAD_R;
    const padT = 10;
    const padB = 18;
    const plotW = Math.max(20, W - padL - padR);
    const fluteH = H - padT - padB - 34;
    const rowH = fluteH / 7;
    const ukeTop = padT + fluteH + 8;
    const ukeH = 22;
    state._rollUkeTop = ukeTop;

    ctx.fillStyle = '#fbf8f0';
    ctx.fillRect(0, 0, W, H);

    const arr = state.arranged;
    if (!arr) {
      state.rollNoteRects = [];
      ctx.fillStyle = '#a69179';
      ctx.font = '13px "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('选择或拖入 MIDI 后，这里将实时呈现笛子 1~7 音轨与尤克里里和弦时间轴', W / 2, H / 2);
      updateRollViewportUI(null, -1);
      return;
    }

    const playMs = getWorkbenchPlayheadMs();
    const isPausedHead = Boolean(state.previewPaused && !state.previewPlaying && state.previewSource === 'workbench');
    let vp = clampRollViewport(arr);

    // 试听/演奏自动跟随：仅正在播放（非暂停）且放大视图下播放头接近右边缘或移出视野时平滑翻页
    const followChk = $('chk-roll-follow');
    if (
      playMs >= 0
      && !isPausedHead
      && vp.zoom > 1.001
      && (!followChk || followChk.checked)
      && !state.rollPanDragging
      && !state.rollThumbDragging
    ) {
      const playScoreMs = playMs * vp.speed;
      if (playScoreMs > vp.viewEndMs - vp.viewSpanMs * 0.10 || playScoreMs < vp.viewStartMs) {
        state.rollViewStartMs = Math.max(0, Math.min(vp.maxStartMs, playScoreMs - vp.viewSpanMs * 0.14));
        vp = clampRollViewport(arr);
      }
    }

    const { speed, totalPlayMs, viewStartMs, viewSpanMs, viewEndMs } = vp;
    const msToX = (scoreMs) => padL + ((scoreMs - viewStartMs) / viewSpanMs) * plotW;

    // 7 行背景与左侧固定唱名标签 (7 ti 在上 -> 1 do 在下)
    const rowLabels = ['7 ti', '6 la', '5 so', '4 fa', '3 mi', '2 re', '1 do'];
    for (let i = 0; i < 7; i++) {
      const y = padT + i * rowH;
      ctx.fillStyle = i % 2 === 0 ? '#f7f2e6' : '#fffdf8';
      ctx.fillRect(padL, y, plotW, rowH);
      ctx.strokeStyle = '#ece3d2';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y + rowH);
      ctx.lineTo(W - padR, y + rowH);
      ctx.stroke();

      ctx.fillStyle = '#7e6852';
      ctx.font = '600 10.5px Consolas, "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      ctx.fillText(rowLabels[i], padL - 7, y + rowH / 2);
    }

    // 尤克里里行背景与固定标签
    ctx.fillStyle = '#f5ecd9';
    ctx.fillRect(padL, ukeTop, plotW, ukeH);
    ctx.fillStyle = '#a6621a';
    ctx.font = '700 10.5px "Microsoft YaHei UI", sans-serif';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    ctx.fillText('和弦', padL - 7, ukeTop + ukeH / 2);

    // 动态适配缩放倍率的时间刻度步长
    const viewStartPlaySec = (viewStartMs / speed) / 1000;
    const viewEndPlaySec = (viewEndMs / speed) / 1000;
    const viewSpanPlaySec = Math.max(0.5, viewEndPlaySec - viewStartPlaySec);
    const stepCandidates = [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60];
    let stepSec = 60;
    for (const c of stepCandidates) {
      if ((c / viewSpanPlaySec) * plotW >= 68) {
        stepSec = c;
        break;
      }
    }
    const showTenths = stepSec < 1;
    const firstTick = Math.ceil(viewStartPlaySec / stepSec - 1e-6) * stepSec;

    // 裁剪绘图区域（确保左右滚动时音符与刻度线绝不溢出到左侧唱名区）
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL, padT - 4, plotW, ukeTop + ukeH - padT + 8);
    ctx.clip();

    // 网格竖线
    for (let sec = firstTick; sec <= viewEndPlaySec + 1e-6; sec += stepSec) {
      const x = msToX(sec * 1000 * speed);
      ctx.strokeStyle = 'rgba(155, 134, 107, 0.24)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, ukeTop + ukeH);
      ctx.stroke();
    }

    // 绘制视口内可见的尤克里里和弦块（同步支持微调/新增/跳过/多选与命中编辑）
    state.rollNoteRects = [];
    const selUkeSet = (state.selectedNotes && state.selectedNotes.uke) || new Set();
    const selFluteSet = (state.selectedNotes && state.selectedNotes.flute) || new Set();
    for (const ev of arr.uke.events) {
      if (ev.ms + ev.dur < viewStartMs || ev.ms > viewEndMs) continue;
      const x = msToX(ev.ms);
      const rawW = (ev.dur / viewSpanMs) * plotW;
      const w = Math.max(5, rawW - 1.5);
      const y = ukeTop + 2;
      const h = ukeH - 4;
      const visL = Math.max(padL, x);
      const visR = Math.min(padL + plotW, x + w);
      if (visR > visL) {
        state.rollNoteRects.push({
          inst: 'uke',
          id: ev.id,
          idx: ev.idx,
          x: visL,
          y,
          w: visR - visL,
          h,
          ev,
          effDurPlay: ev.dur / speed,
          rawDurPlay: ev.dur / speed,
        });
      }

      if (ev.skipped) {
        ctx.strokeStyle = 'rgba(150, 135, 118, 0.6)';
        ctx.lineWidth = 1.2;
        ctx.setLineDash([3, 2]);
        roundRect(ctx, x, y, w, h, 4);
        ctx.stroke();
        ctx.setLineDash([]);
      } else {
        if (ev.is_added) {
          ctx.fillStyle = 'rgba(45, 138, 138, 0.28)';
          ctx.strokeStyle = '#2d8a8a';
        } else if (ev.has_override || ev.override) {
          ctx.fillStyle = 'rgba(75, 140, 163, 0.28)';
          ctx.strokeStyle = '#4b8ca3';
        } else {
          ctx.fillStyle = 'rgba(214, 138, 56, 0.28)';
          ctx.strokeStyle = '#d68a38';
        }
        ctx.lineWidth = 1;
        roundRect(ctx, x, y, w, h, 4);
        ctx.fill();
        ctx.stroke();
        if (visR - visL >= 18) {
          ctx.fillStyle = ev.is_added ? '#1e5e5e' : (ev.has_override ? '#245466' : '#78450f');
          ctx.font = '700 10px Consolas, sans-serif';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(ev.chord, (visL + visR) / 2, ukeTop + ukeH / 2);
        }
      }

      const isUkeSelected = selUkeSet.has(ev.id);
      const isUkeHovered = state.hoverNoteKey === `uke:${ev.id}`;
      if (isUkeSelected) {
        ctx.save();
        if (selUkeSet.size <= 6) {
          ctx.strokeStyle = 'rgba(214, 138, 56, 0.35)';
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.moveTo(x + w / 2, padT);
          ctx.lineTo(x + w / 2, ukeTop + ukeH);
          ctx.stroke();
        }
        ctx.strokeStyle = '#4c3927';
        ctx.lineWidth = 2;
        roundRect(ctx, x - 1.5, y - 1.5, w + 3, h + 3, 5);
        ctx.stroke();
        ctx.restore();
      } else if (isUkeHovered) {
        ctx.save();
        ctx.strokeStyle = '#6b5237';
        ctx.lineWidth = 1.6;
        roundRect(ctx, x - 1, y - 1, w + 2, h + 2, 4.5);
        ctx.stroke();
        ctx.restore();
      }
    }

    // 绘制视口内可见的笛子音符块（按实际生效的最短/最长按住、短按模式、同拍错开与重按间隙所见即所得绘制）
    const effFluteMap = computeRollEffectiveFluteMap(arr);
    for (const ev of arr.flute.events) {
      const eff = effFluteMap.get(ev.idx);
      const drawMs = eff ? eff.effMs : ev.ms;
      const drawDur = eff ? eff.effDur : ev.dur;
      const maxSpanEnd = Math.max(ev.ms + ev.dur, drawMs + drawDur);
      const minSpanStart = Math.min(ev.ms, drawMs);
      if (maxSpanEnd < viewStartMs || minSpanStart > viewEndMs) continue;

      const rowIdx = 7 - ev.deg; // deg 7 -> 0, deg 1 -> 6
      const x = msToX(drawMs);
      const y = padT + rowIdx * rowH + 2.5;
      const rawW = (drawDur / viewSpanMs) * plotW;
      const w = Math.max(4, rawW - 1);
      const h = Math.max(5, rowH - 5);

      const origX = msToX(ev.ms);
      const origW = Math.max(4, (ev.dur / viewSpanMs) * plotW - 1);

      const visL = Math.max(padL, x);
      const visR = Math.min(padL + plotW, x + w);
      const hitL = Math.max(padL, Math.min(x, origX));
      const hitR = Math.min(padL + plotW, Math.max(x + w, origX + origW));
      if (hitR > hitL) {
        state.rollNoteRects.push({
          inst: 'flute',
          id: ev.id,
          idx: ev.idx,
          x: hitL,
          y,
          w: hitR - hitL,
          h,
          ev,
          effDurPlay: eff ? eff.durPlay : (ev.dur / speed),
          rawDurPlay: eff ? eff.rawDurPlay : (ev.dur / speed),
        });
      }

      if (ev.skipped) {
        ctx.strokeStyle = 'rgba(150, 135, 118, 0.55)';
        ctx.lineWidth = 1.2;
        ctx.setLineDash([3, 2]);
        roundRect(ctx, origX, y, origW, h, 3);
        ctx.stroke();
        ctx.setLineDash([]);
      } else {
        // 若该音符被「最长按住 / 取消按实际时值 / 重按间隙」截短，在背后用淡虚框保留原谱时值方便直观对比
        if (eff && ev.dur - drawDur > 12 && origW > w + 2) {
          ctx.save();
          ctx.fillStyle = 'rgba(155, 134, 107, 0.13)';
          ctx.strokeStyle = 'rgba(138, 118, 92, 0.42)';
          ctx.lineWidth = 1;
          ctx.setLineDash([2.5, 2]);
          roundRect(ctx, origX, y + 0.5, origW, Math.max(4, h - 1), 3);
          ctx.fill();
          ctx.stroke();
          ctx.restore();
        }

        if (ev.is_added) {
          ctx.fillStyle = '#2d8a8a';
        } else if (ev.has_override || ev.override) {
          ctx.fillStyle = '#4b8ca3';
        } else if (ev.wrap_dir) {
          ctx.fillStyle = '#d45d4a';
        } else if (ev.action) {
          ctx.fillStyle = '#e09b3d';
        } else {
          ctx.fillStyle = '#4a8c6f';
        }
        roundRect(ctx, x, y, w, h, 3.5);
        ctx.fill();

        // 放大后在较宽音符块中央显示唱名数字 (1~7)，一眼看清旋律走向
        if (visR - visL >= 18 && h >= 13) {
          ctx.fillStyle = 'rgba(255, 253, 248, 0.94)';
          ctx.font = '700 10px Consolas, "Microsoft YaHei UI", sans-serif';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(String(ev.deg), (visL + visR) / 2, y + h / 2 + 0.5);
        }
      }

      const isSelected = selFluteSet.has(ev.id);
      const isHovered = state.hoverNoteKey === `flute:${ev.id}`;
      if (isSelected) {
        ctx.save();
        if (selFluteSet.size <= 6) {
          ctx.strokeStyle = 'rgba(74, 140, 111, 0.28)';
          ctx.lineWidth = 1.5;
          ctx.beginPath();
          ctx.moveTo(x + w / 2, padT);
          ctx.lineTo(x + w / 2, ukeTop + ukeH);
          ctx.stroke();
        }
        ctx.strokeStyle = '#4c3927';
        ctx.lineWidth = 2;
        roundRect(ctx, x - 1.5, y - 1.5, w + 3, h + 3, 4.5);
        ctx.stroke();
        ctx.restore();
      } else if (isHovered) {
        ctx.save();
        ctx.strokeStyle = '#6b5237';
        ctx.lineWidth = 1.6;
        roundRect(ctx, x - 1, y - 1, w + 2, h + 2, 4);
        ctx.stroke();
        ctx.restore();
      }
    }

    // 播放头（仅当前试听、暂停或真实演奏的就是本工坊当前谱面时才显示）
    canvas.dataset.playheadMs = playMs >= 0 ? String(Math.round(playMs)) : '';
    canvas.dataset.playheadState = playMs >= 0 ? (isPausedHead ? 'paused' : 'playing') : 'idle';
    if (playMs >= 0) {
      const clampedPlayMs = Math.max(0, Math.min(totalPlayMs, playMs));
      const px = msToX(clampedPlayMs * speed);
      if (px >= padL - 2 && px <= padL + plotW + 2) {
        ctx.save();
        ctx.strokeStyle = isPausedHead ? '#d68a38' : '#d45d4a';
        ctx.lineWidth = 2;
        if (isPausedHead) {
          ctx.setLineDash([4, 3]);
        }
        ctx.beginPath();
        ctx.moveTo(px, padT - 2);
        ctx.lineTo(px, ukeTop + ukeH + 2);
        ctx.stroke();
        ctx.setLineDash([]);
        // 顶部小三角/暂停标记，便于一眼辨别暂停位置
        ctx.fillStyle = isPausedHead ? '#d68a38' : '#d45d4a';
        ctx.beginPath();
        ctx.moveTo(px - 4.5, padT - 4);
        ctx.lineTo(px + 4.5, padT - 4);
        ctx.lineTo(px, padT + 3);
        ctx.closePath();
        ctx.fill();
        ctx.restore();
      }
    }
    ctx.restore();

    // 底部时间刻度标签（允许边缘微超 plotW，但不侵入左侧唱名列）
    ctx.save();
    ctx.beginPath();
    ctx.rect(padL - 14, ukeTop + ukeH, plotW + padR + 14, padB + 4);
    ctx.clip();
    ctx.font = '10px Consolas, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ctx.fillStyle = '#a69179';
    for (let sec = firstTick; sec <= viewEndPlaySec + 1e-6; sec += stepSec) {
      const x = msToX(sec * 1000 * speed);
      ctx.fillText(fmtRollTickMs(sec * 1000, showTenths), x, ukeTop + ukeH + 3);
    }
    ctx.restore();

    // 更新底部滑块与缩放倍率显示
    updateRollViewportUI(vp, playMs);
  }

  function hitTestRollNote(mx, my, allowBroadFallback = false) {
    const rects = state.rollNoteRects;
    if (!rects || !rects.length) return null;

    // 1. 精确命中（带 3px 容差）
    let best = null;
    let bestDist = Infinity;
    for (const r of rects) {
      if (mx >= r.x - 3 && mx <= r.x + r.w + 3 && my >= r.y - 3 && my <= r.y + r.h + 3) {
        const cx = r.x + r.w / 2;
        const cy = r.y + r.h / 2;
        const d = Math.hypot(mx - cx, my - cy);
        if (d < bestDist) {
          bestDist = d;
          best = r;
        }
      }
    }
    if (best) return best;

    // 2. 适度容差命中（方便点中很窄的短音符）
    for (const r of rects) {
      const dx = mx < r.x ? r.x - mx : (mx > r.x + r.w ? mx - (r.x + r.w) : 0);
      const dy = my < r.y ? r.y - my : (my > r.y + r.h ? my - (r.y + r.h) : 0);
      if (dx <= 10 && dy <= 8) {
        const d = dx + dy * 1.4;
        if (d < bestDist) {
          bestDist = d;
          best = r;
        }
      }
    }
    if (best || !allowBroadFallback) return best;

    // 3. Ctrl/Shift+点击空隙时按所在声部轨就近吸附到水平时间最近的音符/和弦
    const ukeTop = state._rollUkeTop || 9999;
    const preferInst = my >= ukeTop - 4 ? 'uke' : 'flute';
    for (const r of rects) {
      if (r.inst !== preferInst) continue;
      const cx = r.x + r.w / 2;
      const d = Math.abs(mx - cx);
      if (d < bestDist) {
        bestDist = d;
        best = r;
      }
    }
    return bestDist <= 32 ? best : null;
  }

  function showRollTooltip(hit, mx, my, wrapRect) {
    const tip = $('roll-tooltip');
    if (!tip) return;
    if (!hit) {
      tip.classList.remove('show');
      return;
    }
    const ev = hit.ev;
    const speed = (state.arranged && state.arranged.playback && state.arranged.playback.speed) || 1.0;
    const sec = (ev.ms / 1000 / speed).toFixed(2);
    const gapTxt = ev.is_last ? `尾空 ${Math.round(ev.gap_ms)}ms` : `空闲 ${Math.round(ev.gap_ms)}ms`;
    const addTag = ev.is_added ? ' [新增]' : '';
    if (hit.inst === 'uke') {
      tip.textContent =
        `🎸 和弦 #${ev.idx + 1}${addTag} · ${sec}s · 第${ev.bar}小节 · ${ev.chord} (${ev.key}) · 按住 ${Math.round(ev.dur)}ms · ${gapTxt}（Ctrl+点击/右键编辑 · Shift+点击连选）`;
    } else {
      const effDurMs = Math.round(hit.effDurPlay !== undefined ? hit.effDurPlay : (ev.dur / speed));
      const rawDurMs = Math.round(hit.rawDurPlay !== undefined ? hit.rawDurPlay : (ev.dur / speed));
      const durTxt = !ev.skipped && Math.abs(effDurMs - rawDurMs) >= 5
        ? `实按 ${effDurMs}ms (原 ${rawDurMs}ms)`
        : `按住 ${Math.round(ev.dur)}ms`;
      tip.textContent =
        `🪈 #${ev.idx + 1}${addTag} · ${sec}s · 第${ev.bar}小节 · ${ev.label}` +
        `${ev.note_name ? ` (${ev.note_name})` : ''} · ${durTxt} · ${gapTxt}（Ctrl+点击/右键编辑 · Shift+点击连选）`;
    }
    tip.classList.add('show');
    const tw = tip.offsetWidth || 260;
    const th = tip.offsetHeight || 26;
    const left = Math.max(8, Math.min(wrapRect.width - tw - 8, mx + 12));
    const top = my > th + 14 ? my - th - 10 : my + 14;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }

  function bindEvents() {
    // Piano-Roll 悬停提示、拖拽平移、Ctrl+滚轮缩放、Shift+滚轮滑动、点击试听、Ctrl+点击/右键编辑、Shift+点击连选
    const rollWrap = $('roll-canvas-wrap');
    rollWrap.addEventListener('mousemove', (e) => {
      if (!state.arranged || state.rollPanDragging) return;
      const rect = rollWrap.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const hit = hitTestRollNote(mx, my, false);
      const nextKey = hit ? `${hit.inst}:${hit.id}` : null;
      if (hit && (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey)) {
        rollWrap.style.cursor = 'crosshair';
      } else if (!hit && state.rollZoom > 1.001 && mx >= ROLL_PAD_L && mx <= rect.width - ROLL_PAD_R) {
        rollWrap.style.cursor = 'grab';
      } else {
        rollWrap.style.cursor = 'pointer';
      }
      if (nextKey !== state.hoverNoteKey) {
        state.hoverNoteKey = nextKey;
        drawRollCanvas();
      }
      showRollTooltip(hit, mx, my, rect);
    });

    rollWrap.addEventListener('mouseleave', () => {
      if (state.hoverNoteKey !== null) {
        state.hoverNoteKey = null;
        drawRollCanvas();
      }
      showRollTooltip(null);
    });

    // 放大状态下在画布内左右拖拽平移（拖动超过 4px 才触发平移，不干扰普通单击跳转试听与 Shift 连选）
    rollWrap.addEventListener('mousedown', (e) => {
      if (!state.arranged) return;
      const isLeftPan = e.button === 0 && !(e.ctrlKey || e.metaKey || e.altKey || e.shiftKey);
      const isMidPan = e.button === 1;
      if (!isLeftPan && !isMidPan) return;
      const vp = clampRollViewport(state.arranged);
      if (vp.zoom <= 1.001) return;

      const rect = rollWrap.getBoundingClientRect();
      const plotW = Math.max(20, rect.width - ROLL_PAD_L - ROLL_PAD_R);
      const startX = e.clientX;
      const startViewMs = vp.viewStartMs;
      let didPan = false;
      if (isMidPan) e.preventDefault();

      const onMove = (ev) => {
        const dx = ev.clientX - startX;
        if (!didPan && Math.abs(dx) <= 4) return;
        if (!didPan) {
          didPan = true;
          state.rollPanDragging = true;
          rollWrap.classList.add('is-panning');
          showRollTooltip(null);
        }
        const curVp = clampRollViewport(state.arranged);
        const nextMs = startViewMs - (dx / plotW) * curVp.viewSpanMs;
        state.rollViewStartMs = Math.max(0, Math.min(curVp.maxStartMs, nextMs));
        drawRollCanvas();
      };

      const onUp = () => {
        window.removeEventListener('mousemove', onMove);
        window.removeEventListener('mouseup', onUp);
        if (didPan) {
          state.rollPanDragging = false;
          state.rollSuppressClickUntil = performance.now() + 90;
          rollWrap.classList.remove('is-panning');
        }
      };

      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    });

    // 画布滚轮：Ctrl/Meta+滚轮以鼠标位置为锚点缩放；Shift+滚轮或横向触控板滑动平移
    rollWrap.addEventListener('wheel', (e) => {
      if (!state.arranged) return;
      const rect = rollWrap.getBoundingClientRect();
      const plotW = Math.max(20, rect.width - ROLL_PAD_L - ROLL_PAD_R);
      const mx = e.clientX - rect.left;
      const anchorRatio = Math.max(0, Math.min(1, (mx - ROLL_PAD_L) / plotW));

      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const vp = clampRollViewport(state.arranged);
        const factor = e.deltaY < 0 ? 1.28 : (1 / 1.28);
        setRollZoom(vp.zoom * factor, anchorRatio);
        return;
      }

      const horizDelta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : (e.shiftKey ? e.deltaY : 0);
      if (horizDelta !== 0 && state.rollZoom > 1.001) {
        e.preventDefault();
        const vp = clampRollViewport(state.arranged);
        panRollByScoreMs((horizDelta / plotW) * vp.viewSpanMs * 0.9);
      }
    }, { passive: false });

    rollWrap.addEventListener('click', (e) => {
      if (!state.arranged) return;
      if (performance.now() < state.rollSuppressClickUntil) return;
      const rect = rollWrap.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;

      // Shift+点击 -> 时间轴区间连选（Ctrl+Shift+点击 为逐个加选/减选）
      if (e.shiftKey) {
        const hit = hitTestRollNote(mx, my, true);
        if (hit) {
          if (e.ctrlKey || e.metaKey) {
            SV.inspector.toggleSelectFromTimeline(hit.inst, hit.id);
          } else {
            SV.inspector.rangeSelectFromTimeline(hit.inst, hit.id);
          }
        } else {
          toast('附近没有音符或和弦，请对准色块后 Shift+点击连选', 'warn', 2200);
        }
        return;
      }

      // Ctrl / Alt / Meta + 点击 -> 跳转到下方对应声部编辑行
      if (e.ctrlKey || e.metaKey || e.altKey) {
        const hit = hitTestRollNote(mx, my, true);
        if (hit) {
          SV.inspector.jumpToNoteEditor(hit.id, hit.inst);
        } else {
          toast('附近没有笛子音符或尤克里里和弦，请对准色块后 Ctrl+点击', 'warn', 2200);
        }
        return;
      }

      const vp = clampRollViewport(state.arranged);
      const plotW = Math.max(20, rect.width - ROLL_PAD_L - ROLL_PAD_R);
      const ratio = Math.max(0, Math.min(1, (mx - ROLL_PAD_L) / plotW));
      const targetPlayMs = (vp.viewStartMs + ratio * vp.viewSpanMs) / vp.speed;
      SV.preview.startWorkbenchPreview(Math.max(0, Math.min(vp.totalPlayMs, targetPlayMs)));
    });

    rollWrap.addEventListener('contextmenu', (e) => {
      if (!state.arranged) return;
      e.preventDefault();
      const rect = rollWrap.getBoundingClientRect();
      const hit = hitTestRollNote(e.clientX - rect.left, e.clientY - rect.top, true);
      if (hit) {
        SV.inspector.jumpToNoteEditor(hit.id, hit.inst);
      }
    });

    // 底部水平滑块拖动、点击跳转与直接滚轮平移
    const sbTrack = $('roll-scrollbar-track');
    const sbThumb = $('roll-scrollbar-thumb');
    if (sbTrack && sbThumb) {
      sbTrack.addEventListener('pointerdown', (e) => {
        if (!state.arranged || e.button !== 0) return;
        const vp = clampRollViewport(state.arranged);
        if (vp.zoom <= 1.001 || vp.maxStartMs <= 0) return;
        e.preventDefault();

        const trackRect = sbTrack.getBoundingClientRect();
        const thumbW = Math.max(26, Math.min(trackRect.width, Math.round((1 / vp.zoom) * trackRect.width)));
        const travelW = Math.max(1, trackRect.width - thumbW);
        const onThumb = e.target === sbThumb || sbThumb.contains(e.target);

        const startX = e.clientX;
        let startProgress = vp.viewStartMs / vp.maxStartMs;

        if (!onThumb) {
          const clickX = e.clientX - trackRect.left;
          startProgress = Math.max(0, Math.min(1, (clickX - thumbW / 2) / travelW));
          state.rollViewStartMs = startProgress * vp.maxStartMs;
          drawRollCanvas();
        }

        state.rollThumbDragging = true;
        sbThumb.classList.add('dragging');
        if (sbTrack.setPointerCapture) sbTrack.setPointerCapture(e.pointerId);

        const onMove = (ev) => {
          const dx = ev.clientX - startX;
          const nextProg = Math.max(0, Math.min(1, startProgress + dx / travelW));
          const curVp = clampRollViewport(state.arranged);
          state.rollViewStartMs = nextProg * curVp.maxStartMs;
          drawRollCanvas();
        };
        const onUp = () => {
          state.rollThumbDragging = false;
          sbThumb.classList.remove('dragging');
          sbTrack.removeEventListener('pointermove', onMove);
          sbTrack.removeEventListener('pointerup', onUp);
          sbTrack.removeEventListener('pointercancel', onUp);
        };
        sbTrack.addEventListener('pointermove', onMove);
        sbTrack.addEventListener('pointerup', onUp);
        sbTrack.addEventListener('pointercancel', onUp);
      });

      sbTrack.addEventListener('wheel', (e) => {
        if (!state.arranged) return;
        const vp = clampRollViewport(state.arranged);
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          const factor = e.deltaY < 0 ? 1.28 : (1 / 1.28);
          setRollZoom(vp.zoom * factor, 0.5);
        } else if (vp.zoom > 1.001) {
          e.preventDefault();
          const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
          panRollByScoreMs((delta / 120) * vp.viewSpanMs * 0.25);
        }
      }, { passive: false });
    }

    // 缩放控制栏按钮与滑动条
    if ($('btn-roll-zoom-in')) {
      $('btn-roll-zoom-in').addEventListener('click', () => {
        if (!state.arranged) return;
        const vp = clampRollViewport(state.arranged);
        setRollZoom(vp.zoom * 1.45, 0.5);
      });
    }
    if ($('btn-roll-zoom-out')) {
      $('btn-roll-zoom-out').addEventListener('click', () => {
        if (!state.arranged) return;
        const vp = clampRollViewport(state.arranged);
        setRollZoom(vp.zoom / 1.45, 0.5);
      });
    }
    if ($('btn-roll-zoom-fit')) {
      $('btn-roll-zoom-fit').addEventListener('click', () => {
        if (!state.arranged) return;
        state.rollZoom = 1.0;
        state.rollViewStartMs = 0;
        drawRollCanvas();
      });
    }
    if ($('range-roll-zoom')) {
      $('range-roll-zoom').addEventListener('input', (e) => {
        if (!state.arranged) return;
        const meta = getRollTotalMeta(state.arranged);
        const pct = Math.max(0, Math.min(100, Number(e.target.value) || 0)) / 100;
        const nextZoom = pct <= 0 ? 1.0 : Math.pow(meta.maxZoom, pct);
        setRollZoom(nextZoom, 0.5);
      });
    }
    if ($('chk-roll-follow')) {
      $('chk-roll-follow').addEventListener('change', () => drawRollCanvas());
    }

    window.addEventListener('resize', () => {
      if (state.activeTab === 'workbench') drawRollCanvas();
    });

    // 监听时间轴容器尺寸变化，拉伸卡片或调栏宽时实时重绘 Piano-Roll
    if (rollWrap && typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => {
        if (state.activeTab === 'workbench') {
          requestAnimationFrame(drawRollCanvas);
        }
      });
      ro.observe(rollWrap);
    }
  }

  SV.roll = {
    ROLL_PAD_L,
    ROLL_PAD_R,
    getRollTotalMeta,
    clampRollViewport,
    fmtRollTickMs,
    updateRollViewportUI,
    setRollZoom,
    panRollByScoreMs,
    ensureRollTimeVisible,
    computeRollEffectiveFluteMap,
    getWorkbenchPlayheadMs,
    drawRollCanvas,
    hitTestRollNote,
    showRollTooltip,
    bindEvents,
  };
})(window.SV);

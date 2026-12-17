/* ==========================================================================
   星布谷地 · 乐坊 — Web Audio 试听调度与多来源进度隔离
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, fmtTimeMs, toast } = SV;

  function clearPreviewMeta() {
    state.previewSource = null;
    state.previewPaused = false;
    state.previewOriginTag = '';
    state.previewTitle = '';
    state.previewLibPath = '';
    state.duetPreviewScore = null;
    state.previewCurMs = 0;
    state.previewTotalMs = 0;
  }

  function updateRollPlayheadBadge() {
    const badge = $('roll-playhead-badge');
    if (!badge) return;
    const wbPlaying = Boolean(state.previewPlaying && state.previewSource === 'workbench');
    const wbPaused = Boolean(state.previewPaused && state.previewSource === 'workbench');
    if (!wbPlaying && !wbPaused) {
      badge.style.display = 'none';
      return;
    }
    const prefix = wbPaused ? '⏸ ' : '▶ ';
    badge.textContent = `${prefix}${fmtTimeMs(state.previewCurMs)} / ${fmtTimeMs(state.previewTotalMs)}`;
    badge.className = `tag roll-playhead-badge mono ${wbPaused ? 'honey' : 'sage'}`;
    badge.style.display = 'inline-flex';
  }

  function updateDuetPreviewBar() {
    const bar = $('duet-preview-bar');
    if (!bar) return;
    const active = Boolean(state.previewPlaying && state.previewSource === 'duet');
    bar.style.display = active ? 'block' : 'none';
    if (!active) return;

    const lbl = $('duet-preview-label');
    const timeEl = $('duet-preview-time');
    const fillEl = $('duet-preview-fill');
    if (lbl) lbl.textContent = `♪ 正在试听${state.previewOriginTag || '本机声部'}`;
    if (timeEl) timeEl.textContent = `${fmtTimeMs(state.previewCurMs)} / ${fmtTimeMs(state.previewTotalMs)}`;
    if (fillEl) {
      const pct = state.previewTotalMs > 0
        ? Math.max(0, Math.min(100, (state.previewCurMs / state.previewTotalMs) * 100))
        : 0;
      fillEl.style.width = `${pct}%`;
    }
  }

  function updatePreviewControls() {
    const wbPlaying = Boolean(state.previewPlaying && state.previewSource === 'workbench');
    const wbPaused = Boolean(state.previewPaused && state.previewSource === 'workbench');
    const wbActive = wbPlaying || wbPaused;
    const wbHasNotes = Boolean(
      state.arranged &&
      ((state.arranged.flute && state.arranged.flute.count > 0) ||
        (state.arranged.uke && state.arranged.uke.count > 0))
    );

    const wbBtn = $('btn-preview-toggle');
    if (wbBtn) {
      wbBtn.textContent = wbActive ? '■ 停止试听' : '▶ 试听编排';
      wbBtn.classList.toggle('btn-danger', wbActive);
      wbBtn.classList.toggle('btn-primary', !wbActive);
    }

    const rollPlayBtn = $('btn-roll-play-pause');
    if (rollPlayBtn) {
      rollPlayBtn.disabled = !wbHasNotes;
      rollPlayBtn.classList.remove('btn-soft-sage', 'btn-primary', 'btn-honey');
      if (wbPlaying) {
        rollPlayBtn.textContent = '⏸ 暂停';
        rollPlayBtn.classList.add('btn-honey');
        rollPlayBtn.title = '暂停时间轴试听（快捷键：空格 Space）';
      } else if (wbPaused) {
        rollPlayBtn.textContent = '▶ 继续';
        rollPlayBtn.classList.add('btn-primary');
        rollPlayBtn.title = '从当前暂停位置继续播放（快捷键：空格 Space）';
      } else {
        rollPlayBtn.textContent = '▶ 播放';
        rollPlayBtn.classList.add('btn-soft-sage');
        rollPlayBtn.title = '播放时间轴试听（快捷键：空格 Space）';
      }
    }

    const rollStopBtn = $('btn-roll-stop');
    if (rollStopBtn) {
      rollStopBtn.style.display = wbActive ? 'inline-flex' : 'none';
    }
    updateRollPlayheadBadge();

    const duetPlaying = Boolean(state.previewPlaying && state.previewSource === 'duet');
    const duetBtn = $('btn-preview-bound');
    if (duetBtn) {
      duetBtn.textContent = duetPlaying ? '■ 停止试听' : '▶ 试听本机声部';
      duetBtn.classList.toggle('btn-danger', duetPlaying);
      duetBtn.classList.toggle('btn-primary', !duetPlaying);
    }
    updateDuetPreviewBar();

    document.querySelectorAll('#lib-script-grid [data-ps1-preview]').forEach((btn) => {
      const active = Boolean(
        state.previewPlaying &&
        state.previewSource === 'library' &&
        state.previewLibPath === btn.dataset.ps1Preview
      );
      btn.textContent = active ? '■ 停止' : '▶ 试听';
      btn.classList.toggle('btn-danger', active);
      btn.classList.toggle('btn-soft-sage', !active);
    });
  }

  async function startWorkbenchPreview(startAtMs = 0) {
    if (!state.arranged) return;
    const arr = state.arranged;
    if (
      window.StarValleyAudio &&
      typeof window.StarValleyAudio.isReadyForMode === 'function' &&
      !window.StarValleyAudio.isReadyForMode(state.previewMode)
    ) {
      await window.StarValleyAudio.waitReady(state.previewMode, 2000);
      if (!state.arranged) return;
    }
    state.previewSource = 'workbench';
    state.previewPaused = false;
    state.previewOriginTag = '工坊';
    state.previewTitle = (arr.summary && arr.summary.song_name) || '工坊编排';
    state.previewLibPath = '';
    state.duetPreviewScore = null;
    state.previewCurMs = Math.max(0, Number(startAtMs) || 0);

    const ok = window.StarValleyAudio.startTimeline({
      fluteEvents: arr.flute.events,
      ukeEvents: arr.uke.events,
      speed: arr.playback.speed || 1.0,
      playback: arr.playback,
      flutePlayback: (arr.flute.score_payload && arr.flute.score_payload.playback) || arr.playback,
      ukePlayback: (arr.uke.score_payload && arr.uke.score_payload.playback) || arr.playback,
      mode: state.previewMode,
      startAtMs,
    });
    if (!ok) {
      state.previewPlaying = false;
      clearPreviewMeta();
      updatePreviewControls();
      SV.dock.updateDockTransport();
      SV.roll.drawRollCanvas();
      toast('当前选定声部没有可试听的音符', 'warn');
      return;
    }
    if (state.previewMode === 'uke') SV.dock.setDockInst('uke');
    else SV.dock.setDockInst('flute');
  }

  async function startScorePayloadPreview(scorePayload, opts = {}) {
    if (!scorePayload || !scorePayload.notes || !scorePayload.notes.length) {
      toast('没有可试听的乐谱音符', 'warn');
      return false;
    }
    const evs = scorePayload.notes.map((n) => ({
      ms: Number(n[0]),
      key: String(n[1]).toUpperCase(),
      dur: Number(n[2] || 150),
    }));
    const inst = scorePayload.instrument === 'uke' ? 'uke' : 'flute';
    if (
      window.StarValleyAudio &&
      typeof window.StarValleyAudio.isReadyForMode === 'function' &&
      !window.StarValleyAudio.isReadyForMode(inst)
    ) {
      await window.StarValleyAudio.waitReady(inst, 2000);
    }
    const speed = (scorePayload.playback && scorePayload.playback.speed) || 1.0;
    const source = opts.source || 'duet';

    state.previewSource = source;
    state.previewPaused = false;
    state.previewOriginTag = opts.originTag || (source === 'library' ? '曲库' : '合奏谱');
    state.previewTitle = scorePayload.title || scorePayload.song_name || '未命名乐谱';
    state.previewLibPath = source === 'library' ? (opts.libPath || '') : '';
    state.duetPreviewScore = source === 'duet' ? scorePayload : null;
    state.previewCurMs = Math.max(0, Number(opts.startAtMs) || 0);

    SV.dock.setDockInst(inst);
    const ok = window.StarValleyAudio.startTimeline({
      fluteEvents: inst === 'flute' ? evs : [],
      ukeEvents: inst === 'uke' ? evs : [],
      speed,
      playback: scorePayload.playback || null,
      mode: inst,
      startAtMs: Math.max(0, Number(opts.startAtMs) || 0),
    });
    if (!ok) {
      state.previewPlaying = false;
      clearPreviewMeta();
      updatePreviewControls();
      SV.dock.updateDockTransport();
      SV.roll.drawRollCanvas();
      toast('没有可试听的乐谱音符', 'warn');
      return false;
    }
    return true;
  }

  function pauseWorkbenchPreview() {
    if (!(state.previewPlaying && state.previewSource === 'workbench')) return false;
    return window.StarValleyAudio.pause();
  }

  async function resumeWorkbenchPreview() {
    if (!(state.previewPaused && state.previewSource === 'workbench' && state.arranged)) return false;
    const meta = SV.roll.getRollTotalMeta(state.arranged);
    let resumeMs = Math.max(0, Number(state.previewCurMs) || 0);
    if (meta.totalPlayMs > 0 && resumeMs >= meta.totalPlayMs - 30) {
      resumeMs = 0;
    }
    await startWorkbenchPreview(resumeMs);
    return true;
  }

  async function toggleWorkbenchPlayPause() {
    if (!state.arranged) return;
    const noNotes = (state.arranged.flute.count === 0 && state.arranged.uke.count === 0);
    if (noNotes) return;
    if (state.previewPlaying && state.previewSource === 'workbench') {
      pauseWorkbenchPreview();
    } else if (state.previewPaused && state.previewSource === 'workbench') {
      await resumeWorkbenchPreview();
    } else {
      await startWorkbenchPreview(0);
    }
  }

  function stopAudioPreview() {
    window.StarValleyAudio.stop(false);
    if (state.previewPaused || state.previewPlaying || state.previewSource) {
      state.previewPlaying = false;
      clearPreviewMeta();
      updatePreviewControls();
      SV.dock.updateDockTransport();
      if (state.activeTab === 'workbench') SV.roll.drawRollCanvas();
    }
  }

  function stopDuetPreviewIfActive() {
    if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'duet') {
      stopAudioPreview();
    }
  }

  function setupAudioCallbacks() {
    window.StarValleyAudio.setCallbacks({
      onStateChange: (playing, _mode, meta = {}) => {
        state.previewPlaying = playing;
        if (playing) {
          state.previewPaused = false;
          state.previewTotalMs = window.StarValleyAudio.totalMs || 0;
        } else if (meta && meta.paused) {
          state.previewPaused = true;
          if (typeof meta.curMs === 'number') {
            state.previewCurMs = meta.curMs;
          }
          if (!state.previewTotalMs) {
            state.previewTotalMs = window.StarValleyAudio.totalMs || 0;
          }
        } else {
          clearPreviewMeta();
        }
        updatePreviewControls();
        SV.dock.updateDockTransport();
        if (state.activeTab === 'workbench') {
          SV.roll.drawRollCanvas();
        }
      },
      onProgress: (curMs, totalMs) => {
        state.previewCurMs = curMs;
        state.previewTotalMs = totalMs;
        SV.dock.updateDockTransport();
        if (state.previewSource === 'duet') {
          updateDuetPreviewBar();
        }
        if (state.previewSource === 'workbench') {
          updateRollPlayheadBadge();
          if (state.activeTab === 'workbench') {
            SV.roll.drawRollCanvas();
          }
        }
      },
      onActiveKeys: (fluteKeys, ukeKeys) => {
        state.previewFluteKeys = new Set(fluteKeys);
        state.previewUkeKeys = new Set(ukeKeys);
        SV.dock.syncMedallionHighlights();
      },
    });
  }

  function bindEvents() {
    document.querySelectorAll('#seg-preview-mode .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        state.previewMode = btn.dataset.pmode;
        document.querySelectorAll('#seg-preview-mode .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
        if (state.previewPlaying && state.previewSource === 'workbench') {
          startWorkbenchPreview(state.previewCurMs);
        }
      });
    });

    $('btn-preview-toggle').addEventListener('click', () => {
      if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'workbench') {
        stopAudioPreview();
      } else {
        startWorkbenchPreview(0);
      }
    });

    const rollPlayBtn = $('btn-roll-play-pause');
    if (rollPlayBtn) {
      rollPlayBtn.addEventListener('click', () => {
        toggleWorkbenchPlayPause();
      });
    }

    const rollStopBtn = $('btn-roll-stop');
    if (rollStopBtn) {
      rollStopBtn.addEventListener('click', () => {
        stopAudioPreview();
      });
    }

    // 空格键快捷暂停 / 继续时间轴播放（仅工坊页、非输入框聚焦且无弹窗打开时生效）
    window.addEventListener('keydown', (e) => {
      if (e.code !== 'Space' && e.key !== ' ') return;
      if (e.repeat || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
      if (state.activeTab !== 'workbench' || !state.arranged) return;
      if (document.querySelector('.modal-backdrop.open')) return;
      const target = e.target;
      const tag = (target && target.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || (target && target.isContentEditable)) {
        return;
      }
      if (tag === 'button' && target.id !== 'btn-roll-play-pause') {
        return;
      }
      e.preventDefault();
      toggleWorkbenchPlayPause();
    });
  }

  SV.preview = {
    clearPreviewMeta,
    updateDuetPreviewBar,
    updateRollPlayheadBadge,
    updatePreviewControls,
    startWorkbenchPreview,
    pauseWorkbenchPreview,
    resumeWorkbenchPreview,
    toggleWorkbenchPlayPause,
    startScorePayloadPreview,
    stopAudioPreview,
    stopDuetPreviewIfActive,
    setupAudioCallbacks,
    bindEvents,
  };
})(window.SV);

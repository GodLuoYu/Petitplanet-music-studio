/* ==========================================================================
   星布谷地 · 乐坊 — 底部仿真 7 键圆盘键盘、音量与传输状态栏
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, KEYS, FLUTE_META, UKE_META, api, fmtTimeMs } = SV;

  function renderMedallions() {
    const stage = $('medallion-stage');
    stage.querySelectorAll('.medallion-wrap').forEach((el) => el.remove());
    const metaList = state.dockInst === 'uke' ? UKE_META : FLUTE_META;

    for (const item of metaList) {
      const wrap = document.createElement('div');
      wrap.className = `medallion-wrap ${state.dockInst === 'uke' ? 'uke-mode' : ''}`;
      wrap.dataset.key = item.key;
      wrap.innerHTML = `
        <div class="medallion">
          <div class="medallion-main">${item.main}</div>
          <div class="medallion-sub">${item.sub}</div>
        </div>
        <div class="keycap">${item.key}</div>
      `;
      wrap.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        triggerManualMedallion(item.key);
      });
      wrap.addEventListener('pointerup', () => releaseManualMedallion(item.key));
      wrap.addEventListener('pointerleave', () => releaseManualMedallion(item.key));
      wrap.addEventListener('pointercancel', () => releaseManualMedallion(item.key));
      stage.appendChild(wrap);
    }
    syncMedallionHighlights();
  }

  function triggerManualMedallion(key) {
    if (state.manualKeys.has(key)) return;
    state.manualKeys.add(key);
    if (window.StarValleyAudio && typeof window.StarValleyAudio.noteOn === 'function') {
      window.StarValleyAudio.noteOn(state.dockInst, key);
    } else if (window.StarValleyAudio) {
      window.StarValleyAudio.playInteractive(state.dockInst, key);
    }
    syncMedallionHighlights();
  }

  function releaseManualMedallion(key) {
    if (state.manualKeys.delete(key)) {
      if (window.StarValleyAudio && typeof window.StarValleyAudio.noteOff === 'function') {
        window.StarValleyAudio.noteOff(state.dockInst, key);
      }
      syncMedallionHighlights();
    }
  }

  function releaseAllManualKeys() {
    if (state.manualKeys.size > 0) {
      state.manualKeys.clear();
      syncMedallionHighlights();
    }
    if (window.StarValleyAudio && typeof window.StarValleyAudio.releaseAllHeld === 'function') {
      window.StarValleyAudio.releaseAllHeld();
    }
  }

  function syncMedallionHighlights() {
    const active = new Set(state.manualKeys);
    if (state.liveKeys.size > 0) {
      for (const k of state.liveKeys) active.add(k);
    } else if (state.previewPlaying) {
      const src = state.dockInst === 'uke' ? state.previewUkeKeys : state.previewFluteKeys;
      for (const k of src) active.add(k);
    }
    document.querySelectorAll('.medallion-wrap').forEach((el) => {
      el.classList.toggle('active', active.has(el.dataset.key));
    });
  }

  function setDockInst(inst) {
    if (inst !== 'flute' && inst !== 'uke') return;
    if (state.dockInst === inst) return;
    releaseAllManualKeys();
    state.dockInst = inst;
    document.querySelectorAll('#seg-dock-inst .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.dock === inst);
    });
    renderMedallions();
  }

  function updateDockTransport() {
    const pb = state.sync && state.sync.playback;
    const statusEl = $('dock-status-text');
    const stopBtn = $('btn-dock-stop');

    if (pb && pb.state === 'countdown') {
      statusEl.textContent = `倒计时 ${pb.countdown_rem.toFixed(1)}s · 切游戏窗口`;
      statusEl.title = pb.label || '';
      statusEl.style.color = 'var(--honey)';
      stopBtn.style.display = 'inline-flex';
      return;
    }
    if (pb && pb.state === 'playing') {
      const tot = pb.total_ms > 0 ? ` / ${fmtTimeMs(pb.total_ms)}` : '';
      statusEl.textContent = `自动演奏中 ${fmtTimeMs(pb.elapsed_ms)}${tot}`;
      statusEl.title = pb.label || '';
      statusEl.style.color = 'var(--sage)';
      stopBtn.style.display = 'inline-flex';
      return;
    }
    if (state.previewPlaying) {
      const tag = state.previewOriginTag || '';
      statusEl.textContent = `试听${tag} ${fmtTimeMs(state.previewCurMs)} / ${fmtTimeMs(state.previewTotalMs)}`;
      statusEl.title = state.previewTitle ? `正在试听（${tag || '乐谱'}）：${state.previewTitle}` : '';
      statusEl.style.color = 'var(--sky)';
      stopBtn.style.display = 'inline-flex';
      return;
    }
    if (state.previewPaused) {
      const tag = state.previewOriginTag || '';
      statusEl.textContent = `已暂停${tag} ${fmtTimeMs(state.previewCurMs)} / ${fmtTimeMs(state.previewTotalMs)}`;
      statusEl.title = state.previewTitle ? `已暂停（${tag || '乐谱'}）：${state.previewTitle}，按空格或点继续恢复播放` : '';
      statusEl.style.color = 'var(--honey)';
      stopBtn.style.display = 'inline-flex';
      return;
    }
    statusEl.textContent = '就绪 · 按 F8 随时急停';
    statusEl.title = '';
    statusEl.style.color = 'var(--text-secondary)';
    stopBtn.style.display = 'none';
  }

  function bindEvents() {
    document.querySelectorAll('#seg-dock-inst .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => setDockInst(btn.dataset.dock));
    });

    $('dock-volume').addEventListener('input', (e) => {
      window.StarValleyAudio.setVolume(e.target.value);
    });

    $('btn-dock-stop').addEventListener('click', async () => {
      if (SV.preview) SV.preview.stopAudioPreview();
      await api().stop_local_play();
    });

    // 电脑键盘 A S D F J K L 直接互动试音（输入框聚焦时不拦截）
    window.addEventListener('keydown', (e) => {
      if (e.repeat || e.ctrlKey || e.altKey || e.metaKey) return;
      const tag = (e.target && e.target.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      const k = e.key.toUpperCase();
      if (KEYS.includes(k)) {
        triggerManualMedallion(k);
      }
    });
    window.addEventListener('keyup', (e) => {
      const k = e.key.toUpperCase();
      if (KEYS.includes(k)) releaseManualMedallion(k);
    });
    window.addEventListener('blur', releaseAllManualKeys);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) releaseAllManualKeys();
    });
  }

  SV.dock = {
    renderMedallions,
    triggerManualMedallion,
    releaseManualMedallion,
    releaseAllManualKeys,
    syncMedallionHighlights,
    setDockInst,
    updateDockTransport,
    bindEvents,
  };
})(window.SV);

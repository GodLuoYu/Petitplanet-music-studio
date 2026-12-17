/* ==========================================================================
   星布谷地 · 乐坊 — 实验性纯音频（MP3/WAV等）主旋律提取弹窗
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, AUDIO_EXT_RE, api, fmtTimeMs, toast } = SV;

  function isAudioFileName(pathOrName) {
    return AUDIO_EXT_RE.test(String(pathOrName || '').trim());
  }

  function syncAudioExtractModalUI() {
    const caps = state.audioCaps || { ffmpeg_ok: true, ai_ok: true, dsp_ok: true };
    const aiDisabled = !caps.ai_ok;
    const dspDisabled = !caps.dsp_ok;

    if (aiDisabled && state.audioExtractMode !== 'dsp') {
      state.audioExtractMode = 'dsp';
    }

    const cardAi = $('ae-card-ai');
    const cardDsp = $('ae-card-dsp');
    const cardBoth = $('ae-card-both');
    if (cardAi) cardAi.disabled = aiDisabled;
    if (cardBoth) cardBoth.disabled = aiDisabled;
    if (cardDsp) cardDsp.disabled = dspDisabled;

    document.querySelectorAll('#ae-mode-grid .audio-mode-card').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.aeMode === state.audioExtractMode);
    });
    document.querySelectorAll('#seg-ae-sens .seg-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.aeSens === state.audioExtractSens);
    });

    const hint = $('ae-caps-hint');
    if (hint) {
      if (!caps.ffmpeg_ok) {
        hint.style.display = 'block';
        hint.textContent = `⚠️ ${caps.error || '未检测到 ffmpeg，无法解码纯音频。'}`;
      } else if (aiDisabled) {
        hint.style.display = 'block';
        hint.textContent = `⚠️ AI 模型当前不可用（${caps.ai_note || '未就绪'}），已自动切换为方案 A（DSP 纯旋律）。`;
      } else {
        hint.style.display = 'none';
      }
    }
    const confirmBtn = $('btn-confirm-audio-extract');
    if (confirmBtn) {
      confirmBtn.disabled = state.audioExtractBusy || !caps.ffmpeg_ok;
    }
  }

  async function openAudioExtractModal(path, displayName = '', presetOpts = null) {
    if (!path) return;
    if ($('quick-midi-select')) $('quick-midi-select').value = '';
    if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'workbench') {
      SV.preview.stopAudioPreview();
    }
    const res = await api().probe_audio_file(path);
    if (!res || !res.ok) {
      toast(res ? res.error : '读取音频信息失败', 'error');
      return;
    }
    if (res.caps) state.audioCaps = res.caps;
    const info = res.info || {};
    state.audioExtractTarget = {
      path: info.path || path,
      name: displayName || info.name || path.split(/[\\/]/).pop(),
      duration_sec: info.duration_sec || 0,
      size_kb: info.size_kb || 0,
      sample_rate: info.sample_rate || 0,
    };

    if (presetOpts) {
      if (presetOpts.mode_used) state.audioExtractMode = presetOpts.mode_used;
      if (presetOpts.sensitivity) state.audioExtractSens = presetOpts.sensitivity;
      $('ae-start-sec').value = presetOpts.start_sec != null ? String(presetOpts.start_sec) : '';
      $('ae-end-sec').value = presetOpts.end_sec != null ? String(presetOpts.end_sec) : '';
      $('chk-ae-quantize').checked = Boolean(presetOpts.quantize);
    } else {
      $('ae-start-sec').value = '';
      $('ae-end-sec').value = '';
      $('chk-ae-quantize').checked = false;
    }

    $('ae-file-name').textContent = `🎧 ${state.audioExtractTarget.name}`;
    const metaTags = [];
    if (state.audioExtractTarget.duration_sec > 0) {
      metaTags.push(`<span class="tag sage">时长 ${fmtTimeMs(state.audioExtractTarget.duration_sec * 1000)}</span>`);
    }
    if (state.audioExtractTarget.size_kb > 0) {
      const sz = state.audioExtractTarget.size_kb >= 1024
        ? `${(state.audioExtractTarget.size_kb / 1024).toFixed(2)} MB`
        : `${state.audioExtractTarget.size_kb.toFixed(1)} KB`;
      metaTags.push(`<span class="tag">${sz}</span>`);
    }
    if (state.audioExtractTarget.sample_rate > 0) {
      metaTags.push(`<span class="tag">${(state.audioExtractTarget.sample_rate / 1000).toFixed(1)} kHz</span>`);
    }
    $('ae-file-meta').innerHTML = metaTags.join('');

    const stBox = $('ae-status-box');
    stBox.style.display = 'none';
    stBox.classList.remove('error');
    stBox.textContent = '';

    state.audioExtractBusy = false;
    $('btn-confirm-audio-extract').textContent = '✨ 开始提取并载入时间轴';
    syncAudioExtractModalUI();
    $('modal-audio-extract').classList.add('open');
  }

  async function runAudioExtraction() {
    const tgt = state.audioExtractTarget;
    if (!tgt || state.audioExtractBusy) return;
    const startRaw = $('ae-start-sec').value.trim();
    const endRaw = $('ae-end-sec').value.trim();
    const startSec = startRaw !== '' ? Number(startRaw) : null;
    const endSec = endRaw !== '' ? Number(endRaw) : null;
    if (startSec !== null && endSec !== null && endSec <= startSec) {
      toast('结束时间必须大于开始时间', 'warn');
      return;
    }

    state.audioExtractBusy = true;
    const btn = $('btn-confirm-audio-extract');
    const stBox = $('ae-status-box');
    btn.disabled = true;
    btn.textContent = '⏳ 正在提取主旋律...';
    stBox.style.display = 'block';
    stBox.classList.remove('error');
    const modeName = state.audioExtractMode === 'both'
      ? '方案 A+B（AI + DSP）'
      : (state.audioExtractMode === 'dsp' ? '方案 A（DSP 纯旋律）' : '方案 B（AI 精准扒谱）');
    stBox.textContent = `⏳ 正在使用 ${modeName} 解码并分析《${tgt.name}》，请稍候...`;

    try {
      const opts = {
        mode: state.audioExtractMode,
        sensitivity: state.audioExtractSens,
        start_sec: startSec,
        end_sec: endSec,
        quantize: $('chk-ae-quantize').checked,
        save_midi: $('chk-ae-save-midi').checked,
      };
      const res = await api().extract_audio_to_midi(tgt.path, opts, tgt.name);
      if (!res || !res.ok) {
        const msg = (res && res.error) || '提取主旋律失败';
        stBox.classList.add('error');
        stBox.textContent = `❌ ${msg}`;
        toast(msg, 'error');
        return;
      }

      $('modal-audio-extract').classList.remove('open');
      SV.workbench.applyAnalysis(res.analysis);
      const ae = res.analysis && res.analysis.audio_extract;
      if (ae) {
        let msg = `✅ 已提取《${tgt.name}》（${ae.mode_label} · ~${ae.bpm} BPM · ${ae.elapsed_sec}s）`;
        if (ae.mode_used === 'both') {
          msg += '，可在左下角「轨道来源」一键切换对比 AI 与 DSP 主旋律！';
        }
        toast(msg, 'info', 4800);
        if (ae.fallback_note) toast(ae.fallback_note, 'warn', 5000);
        if (ae.saved_midi_path) {
          toast(`💾 已另存 MIDI：${ae.saved_midi_path.split(/[\\/]/).pop()}`);
          const libRes = await api().scan_library();
          if (libRes && libRes.ok) SV.library.renderLibrary(libRes.library, state.boot.config.extra_dirs);
        }
      }
    } catch (err) {
      const msg = err && err.message ? err.message : String(err);
      stBox.classList.add('error');
      stBox.textContent = `❌ 提取异常：${msg}`;
      toast(`提取异常：${msg}`, 'error');
    } finally {
      state.audioExtractBusy = false;
      btn.textContent = '✨ 开始提取并载入时间轴';
      syncAudioExtractModalUI();
    }
  }

  function bindEvents() {
    const closeAudioExtract = () => {
      if (state.audioExtractBusy) return;
      $('modal-audio-extract').classList.remove('open');
    };
    $('btn-close-audio-extract').addEventListener('click', closeAudioExtract);
    $('btn-cancel-audio-extract').addEventListener('click', closeAudioExtract);
    $('modal-audio-extract').addEventListener('click', (e) => {
      if (e.target === $('modal-audio-extract')) closeAudioExtract();
    });
    document.querySelectorAll('#ae-mode-grid .audio-mode-card').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled || state.audioExtractBusy) return;
        state.audioExtractMode = btn.dataset.aeMode;
        syncAudioExtractModalUI();
      });
    });
    document.querySelectorAll('#seg-ae-sens .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (state.audioExtractBusy) return;
        state.audioExtractSens = btn.dataset.aeSens;
        syncAudioExtractModalUI();
      });
    });
    $('btn-confirm-audio-extract').addEventListener('click', runAudioExtraction);
  }

  SV.audioExtract = {
    isAudioFileName,
    syncAudioExtractModalUI,
    openAudioExtractModal,
    runAudioExtraction,
    bindEvents,
  };
})(window.SV);

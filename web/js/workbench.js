/* ==========================================================================
   星布谷地 · 乐坊 — 编排工坊（MIDI 加载、片段小节条、参数联调与导出）
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, api, escapeHtml, toast, arrayBufferToBase64 } = SV;

  const TONIC_DISPLAY_MAP = {
    'C#': 'C# / Db',
    'D#': 'Eb / D#',
    'F#': 'F# / Gb',
    'G#': 'Ab / G#',
    'A#': 'Bb / A#',
  };

  function formatTonicDisplay(name) {
    const key = String(name || '').trim();
    return TONIC_DISPLAY_MAP[key] || key;
  }

  function renderBorrowBanner(b) {
    const borrowEl = $('borrow-banner');
    if (!borrowEl) return;
    if (!b || !b.improved) {
      borrowEl.style.display = 'none';
      return;
    }
    const tonicDisp = formatTonicDisplay(b.tonic_name);
    borrowEl.style.display = 'block';
    if (b.applied) {
      borrowEl.innerHTML = `✅ <strong>已启用自动借调：</strong>借 <b>${escapeHtml(b.do_name)} 大调</b>指法（do=${b.do_deg}/${b.do_key}，键1=${escapeHtml(tonicDisp)}），当前片段折返率已从 <b>${b.orig_wrap_raw}% 降至 ${b.wrap_eff}%</b>（错音 ${b.acc}%）。`;
    } else {
      borrowEl.innerHTML = `✨ <strong>发现更优借调指法：</strong>当前片段借 <b>${escapeHtml(b.do_name)} 大调</b>指法（do=${b.do_deg}/${b.do_key}，键1=${escapeHtml(tonicDisp)}）可将折返率从 <b>${b.orig_wrap_raw}% 降至 ${b.wrap_eff}%</b>（错音 ${b.acc}%）。建议先在下方「原曲调性」手动切换为 <b>${escapeHtml(tonicDisp)} 大调</b>，也可勾选「自动借调降折返」自动应用。`;
    }
  }

  async function loadMidiPath(path) {
    if (!path) return;
    if (SV.audioExtract.isAudioFileName(path)) {
      await SV.audioExtract.openAudioExtractModal(path);
      return;
    }
    if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'workbench') {
      SV.preview.stopAudioPreview();
    }
    const res = await api().analyze_midi(path);
    if (!res || !res.ok) {
      toast(res ? res.error : '解析 MIDI 失败', 'error');
      return;
    }
    applyAnalysis(res.analysis);
  }

  async function handleMidiFileDrop(file) {
    if (!file) return;
    const isMid = /\.midi?$/i.test(file.name);
    const isAud = SV.audioExtract.isAudioFileName(file.name);
    if (!isMid && !isAud) {
      toast('请拖入 .mid/.midi 或 .mp3/.wav/.flac/.ogg/.m4a 音频文件', 'warn');
      return;
    }
    if ((state.previewPlaying || state.previewPaused) && state.previewSource === 'workbench') {
      SV.preview.stopAudioPreview();
    }
    try {
      const buf = await file.arrayBuffer();
      const b64 = arrayBufferToBase64(buf);
      if (isAud) {
        const res = await api().upload_audio_bytes(file.name, b64);
        if (!res || !res.ok) {
          toast(res ? res.error : '读取音频失败', 'error');
          return;
        }
        if (res.caps) state.audioCaps = res.caps;
        await SV.audioExtract.openAudioExtractModal(res.info.path, file.name);
        return;
      }
      const res = await api().upload_midi_bytes(file.name, b64);
      if (!res || !res.ok) {
        toast(res ? res.error : '读取 MIDI 失败', 'error');
        return;
      }
      applyAnalysis(res.analysis);
      toast(`已载入：${file.name}`);
    } catch (err) {
      toast(`读取文件失败：${err.message}`, 'error');
    }
  }

  function applyAnalysis(a) {
    state.analysis = a;
    state.overrides = { flute: {}, uke: {} };
    state.addedNotes = { flute: [], uke: [] };
    state.addedNoteSeq = 0;
    state.selectedNotes = { flute: new Set(), uke: new Set() };
    state.selectionAnchor = { flute: null, uke: null };
    state.selectedNoteInst = 'flute';
    state.barAnchor = null;
    state.rollNoteRects = [];
    state.hoverNoteKey = null;
    state.selectedNoteIdx = null;
    state.addNotePanelOpen = false;
    state.pendingJumpNote = null;
    state.rollZoom = 1.0;
    state.rollViewStartMs = 0;
    state.rollScopeKey = '';

    $('wb-file-label').textContent = a.filename;
    $('song-meta-area').style.display = 'block';

    // 基础信息胶囊
    const wrapCls = a.wrap_raw < 12 ? 'sage' : a.wrap_raw < 25 ? 'honey' : 'coral';

    const aeMeta = a.audio_extract;
    const aeExtraHtml = aeMeta
      ? `<span class="tag honey" title="纯音频自动扒谱为实验性功能，复杂混音可结合下方音符微调优化">🧪 实验性 · ${escapeHtml(aeMeta.mode_label)}</span><button type="button" class="pill-reextract-btn" id="btn-reextract-audio" title="切换 AI / DSP 方案或调整灵敏度重新提取">🎛 重新提取</button>`
      : '';

    const modExtraHtml = (a.modulations && a.modulations.length > 1)
      ? `<span class="tag sky" title="检测到全曲存在明显转调段落，可按需勾选「自动跟随转调」分段跟踪主音">含转调 ${escapeHtml(a.modulations.map((m) => m.tonic_name).join('→'))}</span>`
      : '';

    $('song-meta-pills').innerHTML = `
      <span class="tag sage">原调 ${escapeHtml(a.detected_tonic)} 大调</span>
      <span class="tag">~${a.bpm} BPM · ${escapeHtml(a.time_sig)}</span>
      <span class="tag">${a.total_label} · ${a.total_bars} 小节</span>
      <span class="tag">${a.note_count} 音符</span>
      <span class="tag ${wrapCls}">折返 ${a.wrap_raw}%</span>
      ${modExtraHtml}
      ${aeExtraHtml}
    `;
    const reBtn = $('btn-reextract-audio');
    if (reBtn && aeMeta) {
      reBtn.addEventListener('click', () => {
        SV.audioExtract.openAudioExtractModal(aeMeta.source_audio_path, aeMeta.source_name, aeMeta);
      });
    }

    // 载入新曲目时重置「原曲调性」为自动检测，避免上一首的手动选调静默屏蔽新曲借调/转调
    const tonicSel = $('select-tonic');
    if (tonicSel) tonicSel.value = 'auto';
    syncTonicOptionStates();

    // 自动借调发现提示（初始展示，后续随每次 arrange() 实时同步当前片段结果）
    const fit = a.fit_short && a.fit_short.improved ? a.fit_short : (a.fit_full && a.fit_full.improved ? a.fit_full : null);
    const chkFit = $('chk-auto-fit');
    renderBorrowBanner(fit ? { ...fit, applied: Boolean(chkFit && chkFit.checked && !chkFit.disabled) } : null);

    // 填充笛子主旋律轨道下拉框
    const trkSel = $('select-track');
    trkSel.innerHTML = '';
    const autoLabel = a.auto_track !== null
      ? `自动识别主旋律轨 (Track ${a.auto_track})`
      : '自动模式（单轨高音提取）';
    trkSel.add(new Option(autoLabel, 'auto'));
    trkSel.add(new Option('合并全部轨道提取', 'all'));
    for (const t of a.tracks) {
      const mark = t.is_auto ? ' ★推荐' : '';
      const txt = `Track ${t.index}: ${t.name} (${t.count}音, ${t.min_pitch_name}~${t.max_pitch_name}, 单音${t.mono_ratio}%)${mark}`;
      trkSel.add(new Option(txt, String(t.index)));
    }
    trkSel.value = (aeMeta && aeMeta.default_flute_track) ? String(aeMeta.default_flute_track) : 'auto';

    // 填充尤克里里和弦识别轨道下拉框
    const ukeTrkSel = $('select-uke-track');
    ukeTrkSel.innerHTML = '';
    ukeTrkSel.add(new Option('全部轨道综合识别（推荐）', 'all'));
    if (a.tracks.length >= 2) {
      ukeTrkSel.add(new Option('仅伴奏轨（自动排除笛子主旋律轨）', 'accompaniment'));
    }
    for (const t of a.tracks) {
      const mark = t.is_accomp_hint ? ' ★伴奏参考' : (t.is_auto ? ' · 主旋律' : '');
      const txt = `Track ${t.index}: ${t.name} (${t.count}音, ${t.min_pitch_name}~${t.max_pitch_name})${mark}`;
      ukeTrkSel.add(new Option(txt, String(t.index)));
    }
    ukeTrkSel.value = (aeMeta && aeMeta.default_uke_track) ? String(aeMeta.default_uke_track) : 'all';
    refreshUkeAccompLabel();

    // 填充高级参数里的 MIDI 通道下拉框，并在多通道 MIDI 时高亮提示用途
    const chSel = $('select-channel');
    const ukeChSel = $('select-uke-channel');
    chSel.innerHTML = '<option value="all">全部通道</option>';
    ukeChSel.innerHTML = '<option value="all">全部通道</option>';
    for (const ch of a.channels) {
      chSel.add(new Option(`通道 ${ch}`, String(ch)));
      ukeChSel.add(new Option(`通道 ${ch}`, String(ch)));
    }
    chSel.value = 'all';
    ukeChSel.value = 'all';

    const isMultiCh = a.channels.length >= 2;
    const chBox = $('adv-channel-box');
    const chHint = $('adv-channel-hint');
    const chBadge = $('adv-multi-ch-badge');
    const advToggle = $('btn-toggle-adv');
    if (chBox) chBox.classList.toggle('is-multi', isMultiCh);
    if (advToggle) advToggle.classList.toggle('has-highlight', isMultiCh);
    if (chBadge) {
      chBadge.style.display = isMultiCh ? 'inline-flex' : 'none';
      chBadge.textContent = `检测到 ${a.channels.length} 个通道`;
    }
    if (chHint) {
      if (isMultiCh) {
        chHint.textContent = `✨ 当前 MIDI 含 ${a.channels.length} 个通道（通道 ${a.channels.join('、')}）：仅当多件乐器混在同一条轨道里时，才需要在此按通道为笛子和尤克里里单独分流。`;
      } else {
        const onlyCh = a.channels.length === 1 ? `（仅通道 ${a.channels[0]}）` : '';
        chHint.textContent = `当前 MIDI 无多通道分流${onlyCh}；轨道是按乐器分轨，日常直接调整上方「轨道来源」即可，无需设置通道。`;
      }
    }

    // 初始化小节与导出表单默认值
    $('input-bar-start').max = a.total_bars;
    $('input-bar-end').max = a.total_bars;
    $('input-bar-start').value = 1;
    $('input-bar-end').value = a.preset_hints.short_end_bar || Math.min(16, a.total_bars);
    $('exp-song-name').value = a.song_guess;
    $('exp-out-dir').value = a.default_out_dir || '';

    // 同步快速下拉框选中项
    const qSel = $('quick-midi-select');
    const matched = Array.from(qSel.options).find((o) => o.value === a.path);
    if (matched) qSel.value = a.path;

    renderBarStrip();
    scheduleArrange(10);
  }

  function renderBarStrip() {
    const a = state.analysis;
    if (!a) return;
    $('bar-strip-wrap').style.display = 'block';

    // 8 小节分段快捷按钮
    const secWrap = $('section-chips');
    secWrap.innerHTML = '';
    for (const s of a.sections) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'section-chip';
      btn.textContent = `${s.start_bar}-${s.end_bar} (${s.start_label})`;
      btn.title = `第 ${s.start_bar}~${s.end_bar} 小节 (${s.start_label}~${s.end_label}) · ${s.note_count}音 · 和弦: ${s.chords_preview || '无'}`;
      btn.addEventListener('click', (e) => {
        setSliceModeUI('bars');
        if (e.shiftKey && state.arranged) {
          const curStart = Number($('input-bar-start').value) || 1;
          const b0 = Math.min(curStart, s.start_bar);
          const b1 = Math.max(Number($('input-bar-end').value) || s.end_bar, s.end_bar);
          $('input-bar-start').value = b0;
          $('input-bar-end').value = b1;
        } else {
          $('input-bar-start').value = s.start_bar;
          $('input-bar-end').value = s.end_bar;
        }
        state.barAnchor = null;
        highlightBarStrip();
        scheduleArrange(20);
      });
      secWrap.appendChild(btn);
    }

    // 逐小节交互格
    const strip = $('bar-strip');
    strip.innerHTML = '';
    for (const b of a.bars) {
      const cell = document.createElement('div');
      cell.className = 'bar-cell';
      cell.dataset.bar = String(b.bar);
      const hPx = Math.max(2, Math.round(b.density * 16));
      const ch = b.chords.length ? b.chords[0] : '·';
      cell.title = `第 ${b.bar} 小节 (${b.start_label}~${b.end_label})\n旋律(${b.note_count}音): ${b.melody_preview || '空'}\n和弦: ${b.chords.join(' ') || '无'}`;
      cell.innerHTML = `
        <span class="bar-num">${b.bar}</span>
        <div class="bar-meter"><div class="bar-meter-fill" style="height:${hPx}px;"></div></div>
        <span class="bar-chord">${escapeHtml(ch)}</span>
      `;
      cell.addEventListener('click', () => onBarCellClick(b.bar));
      strip.appendChild(cell);
    }
    highlightBarStrip();
  }

  function onBarCellClick(barNo) {
    setSliceModeUI('bars');
    if (state.barAnchor === null) {
      state.barAnchor = barNo;
      $('input-bar-start').value = barNo;
      $('input-bar-end').value = Math.min(state.analysis.total_bars, barNo + 7);
      $('bar-strip-range-hint').textContent = `已设起点第 ${barNo} 小节，请点终点小节`;
    } else {
      const b0 = Math.min(state.barAnchor, barNo);
      const b1 = Math.max(state.barAnchor, barNo);
      state.barAnchor = null;
      $('input-bar-start').value = b0;
      $('input-bar-end').value = b1;
      $('bar-strip-range-hint').textContent = `已选 第 ${b0}~${b1} 小节`;
    }
    highlightBarStrip();
    scheduleArrange(20);
  }

  function highlightBarStrip() {
    if (!state.analysis) return;
    let b0 = 1;
    let b1 = state.analysis.total_bars;
    if (state.sliceMode === 'bars') {
      b0 = Math.max(1, Number($('input-bar-start').value) || 1);
      b1 = Math.max(b0, Number($('input-bar-end').value) || b0);
    } else if (state.arranged && state.arranged.summary) {
      b0 = state.arranged.summary.start_bar;
      b1 = state.arranged.summary.end_bar;
    }

    document.querySelectorAll('#bar-strip .bar-cell').forEach((cell) => {
      const n = Number(cell.dataset.bar);
      const inRange = n >= b0 && n <= b1;
      const isEdge = n === b0 || n === b1 || n === state.barAnchor;
      cell.classList.toggle('selected', inRange);
      cell.classList.toggle('edge', isEdge);
    });
    if (state.barAnchor === null) {
      $('bar-strip-range-hint').textContent = `当前范围：第 ${b0}~${b1} 小节`;
    }
  }

  function setSliceModeUI(mode, preset) {
    state.sliceMode = mode;
    if (preset) state.preset = preset;
    document.querySelectorAll('#seg-slice-mode .seg-btn').forEach((btn) => {
      const match = mode === 'preset'
        ? (btn.dataset.mode === 'preset' && btn.dataset.preset === state.preset)
        : (btn.dataset.mode === mode);
      btn.classList.toggle('active', match);
    });
    $('bars-inputs-row').style.display = mode === 'bars' ? 'grid' : 'none';
    $('time-inputs-row').style.display = mode === 'time' ? 'grid' : 'none';
    $('max-sec-row').style.display = mode === 'preset' ? 'block' : 'none';
  }

  function refreshUkeAccompLabel() {
    const opt = $('select-uke-track') && $('select-uke-track').querySelector('option[value="accompaniment"]');
    if (!opt || !state.analysis) return;
    const val = $('select-track').value;
    let excl = state.analysis.auto_track;
    if (val !== 'auto' && val !== 'all' && val !== '') {
      excl = Number(val);
    }
    opt.textContent = excl !== null && !Number.isNaN(excl)
      ? `仅伴奏轨（自动排除笛子 Track ${excl}）`
      : '仅伴奏轨（自动排除笛子主旋律轨）';
  }

  function syncInstrumentVisibilityUI(autoSwitchMode = false) {
    const showFlute = state.inst !== 'uke';
    const showUke = state.inst !== 'flute';
    const isDual = state.inst === 'all';

    // 乐器专属参数分区与通道选择显隐联动
    const fluteGroup = $('group-flute-params');
    const ukeGroup = $('group-uke-params');
    if (fluteGroup) fluteGroup.style.display = showFlute ? 'block' : 'none';
    if (ukeGroup) ukeGroup.style.display = showUke ? 'block' : 'none';

    const chFlute = $('wrap-ch-flute');
    const chUke = $('wrap-ch-uke');
    if (chFlute) chFlute.style.display = showFlute ? 'block' : 'none';
    if (chUke) chUke.style.display = showUke ? 'block' : 'none';

    // 顶部模式徽章
    const badge = $('param-inst-badge');
    if (badge) {
      if (isDual) {
        badge.className = 'tag sage';
        badge.textContent = '双乐器合奏';
      } else if (state.inst === 'flute') {
        badge.className = 'tag sage';
        badge.textContent = '仅笛子独奏';
      } else {
        badge.className = 'tag honey';
        badge.textContent = '仅尤克里里';
      }
    }

    // 通用开关按适用范围启用/置灰
    const chkDuet = $('chk-duet');
    const wrapDuet = $('wrap-duet');
    if (chkDuet) chkDuet.disabled = !isDual;
    if (wrapDuet) wrapDuet.classList.toggle('is-disabled', !isDual);

    syncTonicOptionStates();

    // 联动右侧试听模式与本机演奏乐器下拉框
    if (autoSwitchMode) {
      if (state.inst === 'flute') state.previewMode = 'flute';
      else if (state.inst === 'uke') state.previewMode = 'uke';
      else state.previewMode = 'duet';
    } else {
      if (state.inst === 'flute' && state.previewMode !== 'flute') state.previewMode = 'flute';
      if (state.inst === 'uke' && state.previewMode !== 'uke') state.previewMode = 'uke';
    }

    document.querySelectorAll('#seg-preview-mode .seg-btn').forEach((b) => {
      const m = b.dataset.pmode;
      const allowed = isDual || m === state.inst;
      b.disabled = !allowed;
      b.classList.toggle('active', m === state.previewMode);
    });

    const soloSel = $('select-solo-inst');
    if (soloSel) {
      const optFlute = soloSel.querySelector('option[value="flute"]');
      const optUke = soloSel.querySelector('option[value="uke"]');
      if (optFlute) optFlute.disabled = !showFlute;
      if (optUke) optUke.disabled = !showUke;
      if (state.inst === 'flute') soloSel.value = 'flute';
      else if (state.inst === 'uke') soloSel.value = 'uke';
    }

    if (autoSwitchMode) {
      if (state.inst === 'flute') {
        SV.dock.setDockInst('flute');
        if (state.inspectorTab === 'uke') SV.inspector.switchInspectorTab('flute');
      } else if (state.inst === 'uke') {
        SV.dock.setDockInst('uke');
        if (state.inspectorTab === 'flute') SV.inspector.switchInspectorTab('uke');
      }
    }
  }

  function syncTonicOptionStates() {
    const showFlute = state.inst !== 'uke';
    const tonicSel = $('select-tonic');
    const isManual = tonicSel ? tonicSel.value !== 'auto' : false;

    const chkAutoFit = $('chk-auto-fit');
    const wrapAutoFit = $('wrap-auto-fit');
    const fitDisabled = !showFlute || state.poly || isManual;
    if (chkAutoFit) chkAutoFit.disabled = fitDisabled;
    if (wrapAutoFit) wrapAutoFit.classList.toggle('is-disabled', fitDisabled);

    const chkMod = $('chk-auto-modulate');
    const wrapMod = $('wrap-auto-modulate');
    const modDisabled = state.poly || isManual;
    if (chkMod) chkMod.disabled = modDisabled;
    if (wrapMod) wrapMod.classList.toggle('is-disabled', modDisabled);
  }

  // ---------------- 收集参数 & 触发后端实时编排 ----------------

  function collectArrangeParams() {
    if (!state.analysis) return null;
    return {
      path: state.analysis.path,
      song_name: $('exp-song-name').value.trim() || state.analysis.song_guess,
      suffix: $('exp-suffix').value.trim(),
      inst: state.inst,
      slice_mode: state.sliceMode,
      preset: state.preset,
      bar_start: Number($('input-bar-start').value) || 1,
      bar_end: Number($('input-bar-end').value) || state.analysis.total_bars,
      time_start: $('input-time-start').value.trim(),
      time_end: $('input-time-end').value.trim(),
      max_sec: $('input-max-sec').value.trim(),
      track_mode: $('select-track').value,
      channel: $('select-channel').value,
      uke_track_mode: $('select-uke-track').value,
      uke_channel: $('select-uke-channel').value,
      tonic: $('select-tonic').value,
      auto_fit: $('chk-auto-fit').checked,
      auto_modulate: $('chk-auto-modulate') ? $('chk-auto-modulate').checked : false,
      poly: state.poly,
      max_poly: Number($('input-max-poly').value) || 4,
      melody_gap: Number($('input-melody-gap').value) || 12,
      range_mode: 'wrap',
      uke_style: $('select-uke-style').value,
      duet: $('chk-duet').checked,
      speed: Number($('input-speed').value) || 1.0,
      countdown: Number($('input-countdown').value) || 3,
      min_press_ms: Number($('input-min-press').value) || 35,
      max_press_ms: Number($('input-max-press').value) || 2000,
      use_note_len: $('chk-use-note-len').checked,
      chord_stagger_ms: Number($('input-chord-stagger').value) || 0,
      retrigger_gap_ms: Number($('input-retrigger-gap').value) || 20,
      flute_overrides: state.overrides.flute || {},
      flute_added: state.addedNotes.flute || [],
      uke_overrides: state.overrides.uke || {},
      uke_added: state.addedNotes.uke || [],
    };
  }

  function scheduleArrange(delayMs = 110) {
    if (!state.analysis) return;
    clearTimeout(state.arrangeTimer);
    state.arrangeTimer = setTimeout(runArrange, delayMs);
  }

  async function runArrange() {
    const params = collectArrangeParams();
    if (!params) return;
    const res = await api().arrange_midi(params);
    if (!res || !res.ok) {
      toast(res ? res.error : '编排失败', 'error');
      return;
    }
    state.arranged = res.result;
    state.arrangedSeq += 1;
    state.arrangedKey = `wb-${state.arrangedSeq}`;

    // 切换曲目或片段范围时（如切换到「全曲」）自动设置舒适缩放；同片段内微调音符则保持当前视野不跳动
    const scopeKey = [
      params.path || '',
      params.slice_mode || '',
      params.preset || '',
      params.bar_start ?? '',
      params.bar_end ?? '',
      params.time_start ?? '',
      params.time_end ?? '',
      params.max_sec ?? '',
    ].join('|');
    if (scopeKey !== state.rollScopeKey) {
      state.rollScopeKey = scopeKey;
      const meta = SV.roll.getRollTotalMeta(state.arranged);
      const totalPlaySec = meta.totalPlayMs / 1000;
      if (totalPlaySec > 75) {
        state.rollZoom = Math.max(1.0, Math.min(meta.maxZoom, totalPlaySec / 48.0));
        state.rollViewStartMs = 0;
      } else {
        state.rollZoom = 1.0;
        state.rollViewStartMs = 0;
      }
    } else {
      SV.roll.clampRollViewport(state.arranged);
    }

    renderArrangedResult();
  }

  function renderArrangedResult() {
    const arr = state.arranged;
    if (!arr) return;
    const s = arr.summary;

    $('slice-summary-tag').textContent = `${s.slice_desc} · ${s.total_label}`;
    const summaryParts = [s.key_summary];
    if (s.inst !== 'uke') {
      summaryParts.push(`笛子 ${arr.flute.count} 音`);
    }
    if (s.inst !== 'flute') {
      const ukeNote = s.uke_track_desc && s.uke_track_desc !== '全部轨道综合' && s.uke_track_desc !== '未启用'
        ? `（${s.uke_track_desc}）`
        : '';
      summaryParts.push(`尤克里里 ${arr.uke.count} 扫${ukeNote}`);
    }
    summaryParts.push(`时长 ${s.total_label}`);
    $('arranged-summary').textContent =
      summaryParts.join(' ｜ ') +
      (s.duet ? `（合奏前奏：笛子 +${s.flute_lead_sec}s / 尤克里里 +${s.uke_lead_sec}s）` : '');

    // 与当前实际编排严格同步借调提示横幅
    renderBorrowBanner(s.borrow_info);

    // 启用操作按钮
    const noNotes = (arr.flute.count === 0 && arr.uke.count === 0);
    $('btn-preview-toggle').disabled = noNotes;
    $('btn-play-solo').disabled = noNotes;
    $('btn-send-duet').disabled = noNotes;
    $('btn-open-text-score').disabled = noNotes;
    $('btn-open-export').disabled = noNotes;

    // 同步合奏台一键推送按钮状态
    SV.duet.updatePushButtons();

    highlightBarStrip();
    SV.roll.drawRollCanvas();
    SV.inspector.renderInspector();
    if ($('modal-text-score') && $('modal-text-score').classList.contains('open')) {
      SV.textScore.renderTextScorePreview();
    }
    // 若用户正在工坊试听中调整参数（如最长按住、短按模式、速度等），自动平滑续播使修改立即听见；
    // 若当前处于暂停状态，则保持暂停在当前位置（并按新总时长收束）
    if (state.previewPlaying && state.previewSource === 'workbench' && !noNotes) {
      const resumeMs = Math.max(0, state.previewCurMs || 0);
      SV.preview.startWorkbenchPreview(resumeMs);
    } else if (state.previewPaused && state.previewSource === 'workbench') {
      if (noNotes) {
        SV.preview.stopAudioPreview();
      } else {
        const meta = SV.roll.getRollTotalMeta(arr);
        state.previewTotalMs = meta.totalPlayMs;
        state.previewCurMs = Math.max(0, Math.min(meta.totalPlayMs, state.previewCurMs || 0));
        SV.preview.updatePreviewControls();
        SV.dock.updateDockTransport();
        SV.roll.drawRollCanvas();
      }
    } else {
      SV.preview.updatePreviewControls();
    }
  }

  function bindEvents() {
    // MIDI 拖放与选择
    const dz = $('midi-dropzone');
    dz.addEventListener('click', async () => {
      const pick = await api().pick_midi_file();
      if (pick && pick.ok && !pick.cancelled && pick.path) {
        await loadMidiPath(pick.path);
      }
    });
    ['dragenter', 'dragover'].forEach((evName) => {
      dz.addEventListener(evName, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dz.classList.add('dragover');
      });
    });
    ['dragleave', 'drop'].forEach((evName) => {
      dz.addEventListener(evName, (e) => {
        e.preventDefault();
        e.stopPropagation();
        dz.classList.remove('dragover');
      });
    });
    dz.addEventListener('drop', (e) => {
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (file) handleMidiFileDrop(file);
    });

    $('btn-browse-midi').addEventListener('click', async () => {
      const pick = await api().pick_midi_file();
      if (pick && pick.ok && !pick.cancelled && pick.path) {
        await loadMidiPath(pick.path);
      }
    });

    $('quick-midi-select').addEventListener('change', (e) => {
      if (e.target.value) loadMidiPath(e.target.value);
    });

    // 片段裁剪模式按钮
    document.querySelectorAll('#seg-slice-mode .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.barAnchor = null;
        setSliceModeUI(btn.dataset.mode, btn.dataset.preset);
        scheduleArrange(20);
      });
    });

    ['input-bar-start', 'input-bar-end', 'input-time-start', 'input-time-end', 'input-max-sec'].forEach((id) => {
      $(id).addEventListener('change', () => scheduleArrange(40));
    });

    // 目标乐器（与界面分区、试听声部、生成结果同步联动）
    document.querySelectorAll('#seg-inst .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.inst = btn.dataset.inst;
        document.querySelectorAll('#seg-inst .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
        if (state.previewPlaying && state.previewSource === 'workbench') {
          SV.preview.stopAudioPreview();
        }
        syncInstrumentVisibilityUI(true);
        scheduleArrange(20);
      });
    });

    // 笛子单音 / 复调切换
    document.querySelectorAll('#seg-flute-mode .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.poly = btn.dataset.poly === 'true';
        document.querySelectorAll('#seg-flute-mode .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
        $('wrap-max-poly').style.display = state.poly ? 'block' : 'none';
        syncTonicOptionStates();
        scheduleArrange(20);
      });
    });

    // 其余编排参数实时重算
    [
      'select-track', 'select-channel', 'select-uke-track', 'select-uke-channel',
      'select-tonic', 'select-uke-style', 'chk-auto-fit', 'chk-auto-modulate',
      'chk-duet', 'input-speed', 'input-max-poly', 'input-melody-gap',
      'input-countdown', 'input-min-press', 'input-max-press',
      'input-chord-stagger', 'input-retrigger-gap', 'chk-use-note-len',
    ].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.addEventListener('change', () => {
        if (id === 'select-track') refreshUkeAccompLabel();
        if (id === 'select-tonic') syncTonicOptionStates();
        scheduleArrange(40);
      });
    });

    // 折叠高级参数
    $('btn-toggle-adv').addEventListener('click', () => {
      const open = $('adv-panel').classList.toggle('open');
      $('adv-arrow').textContent = open ? '▴' : '▾';
    });

    // 本机直接演奏（免导出）
    $('btn-play-solo').addEventListener('click', async () => {
      if (!state.arranged) return;
      SV.preview.stopAudioPreview();
      const which = $('select-solo-inst').value;
      const score = which === 'uke' ? state.arranged.uke.score_payload : state.arranged.flute.score_payload;
      if (!score || !score.notes || !score.notes.length) {
        toast('所选乐器没有可演奏音符', 'warn');
        return;
      }
      const cd = Number($('input-countdown').value) || 3;
      const dry = $('chk-solo-dryrun').checked;
      const res = await api().play_score_solo(score, cd, dry, 'workbench', state.arrangedKey);
      if (res && res.ok) {
        toast(`已启动 ${cd}s 倒计时，请切到星布谷地游戏窗口！(按 F8 急停)`);
      } else {
        toast(res ? res.error : '启动演奏失败', 'error');
      }
    });

    // 一键载入双人合奏台
    $('btn-send-duet').addEventListener('click', async () => {
      if (!state.arranged) return;
      const myChoice = $('select-solo-inst').value;
      const score = myChoice === 'uke' ? state.arranged.uke.score_payload : state.arranged.flute.score_payload;
      if (!score || !score.notes || !score.notes.length) {
        toast('当前所选声部没有音符', 'warn');
        return;
      }
      SV.preview.stopDuetPreviewIfActive();
      const res = await api().bind_score(score, 'workbench', state.arrangedKey);
      if (res && res.ok) {
        SV.duet.renderSyncSnapshot(res.sync);
        SV.nav.switchTab('duet');
        toast(`已将【${myChoice === 'uke' ? '尤克里里' : '笛子'}】绑定到我方演出席，右侧可一键推送另一声部给好友！`);
      }
    });

    // 导出弹窗
    $('btn-open-export').addEventListener('click', () => {
      $('exp-result-box').style.display = 'none';
      $('btn-open-exp-folder').style.display = 'none';
      $('modal-export').classList.add('open');
    });
    const closeExport = () => $('modal-export').classList.remove('open');
    $('btn-close-export').addEventListener('click', closeExport);
    $('btn-cancel-export').addEventListener('click', closeExport);
    $('btn-pick-exp-dir').addEventListener('click', async () => {
      const res = await api().pick_folder($('exp-out-dir').value.trim());
      if (res && res.ok && !res.cancelled && res.path) {
        $('exp-out-dir').value = res.path;
      }
    });
    $('btn-confirm-export').addEventListener('click', async () => {
      const params = collectArrangeParams();
      if (!params) return;
      const opts = {
        song_name: $('exp-song-name').value.trim(),
        suffix: $('exp-suffix').value.trim(),
        out_dir: $('exp-out-dir').value.trim(),
        flat: $('exp-flat').checked,
        no_bat: $('exp-no-bat').checked,
      };
      const res = await api().export_scripts(params, opts);
      if (res && res.ok) {
        state.lastExportDir = res.export.out_dir;
        const names = res.export.files.map((f) => f.split(/[\\/]/).pop()).join('、');
        $('exp-result-box').style.display = 'block';
        $('exp-result-box').innerHTML = `✅ <strong>导出成功！</strong><br/>目录：${escapeHtml(res.export.out_dir)}<br/>文件：${escapeHtml(names)}`;
        $('btn-open-exp-folder').style.display = 'inline-flex';
        toast('乐谱脚本导出成功！');
        // 顺手刷新曲库
        const libRes = await api().scan_library();
        if (libRes && libRes.ok) SV.library.renderLibrary(libRes.library, state.boot.config.extra_dirs);
      } else {
        toast(res ? res.error : '导出失败', 'error');
      }
    });
    $('btn-open-exp-folder').addEventListener('click', () => {
      if (state.lastExportDir) api().open_folder_in_explorer(state.lastExportDir);
    });
  }

  SV.workbench = {
    loadMidiPath,
    handleMidiFileDrop,
    applyAnalysis,
    renderBarStrip,
    onBarCellClick,
    highlightBarStrip,
    setSliceModeUI,
    refreshUkeAccompLabel,
    syncInstrumentVisibilityUI,
    collectArrangeParams,
    scheduleArrange,
    runArrange,
    renderArrangedResult,
    bindEvents,
  };
})(window.SV);

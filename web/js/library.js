/* ==========================================================================
   星布谷地 · 乐坊 — 本地曲库扫描、筛选与操作
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, api, escapeHtml, toast } = SV;

  function renderLibrary(lib, extraDirs) {
    state.library = lib || { midis: [], audios: [], scripts: [] };
    if (!state.library.audios) state.library.audios = [];

    // 更新工坊快速选择下拉框（分组展示 MIDI 与纯音频）
    const qSel = $('quick-midi-select');
    const curVal = qSel.value;
    qSel.innerHTML = '<option value="">从本地曲库快速选择 MIDI 或纯音频（实验性）...</option>';
    if (state.library.midis.length) {
      const ogMid = document.createElement('optgroup');
      ogMid.label = `🎼 MIDI 乐谱 (${state.library.midis.length})`;
      for (const m of state.library.midis) {
        ogMid.appendChild(new Option(`${m.name}  [${m.folder}]`, m.path));
      }
      qSel.appendChild(ogMid);
    }
    if (state.library.audios.length) {
      const ogAud = document.createElement('optgroup');
      ogAud.label = `🎧 纯音频（实验性 · 提取主旋律 · ${state.library.audios.length}）`;
      for (const a of state.library.audios) {
        ogAud.appendChild(new Option(`🎧 ${a.name}  [${a.folder}]`, a.path));
      }
      qSel.appendChild(ogAud);
    }
    if (curVal) qSel.value = curVal;

    // 渲染额外扫描目录标签
    const dirWrap = $('extra-dirs-list');
    dirWrap.innerHTML = (extraDirs || []).map((d) => `
      <span class="tag">
        📁 ${escapeHtml(d)}
        <button type="button" data-rm-dir="${escapeHtml(d)}" style="border:none;background:none;cursor:pointer;color:var(--coral);font-weight:700;">×</button>
      </span>
    `).join('');

    filterAndDrawLibrary();
  }

  function filterAndDrawLibrary() {
    const lib = state.library || { midis: [], audios: [], scripts: [] };
    const q = ($('lib-search').value || '').trim().toLowerCase();

    const midis = (lib.midis || []).filter((m) => !q || m.name.toLowerCase().includes(q) || m.rel.toLowerCase().includes(q));
    const audios = (lib.audios || []).filter((a) => !q || a.name.toLowerCase().includes(q) || a.rel.toLowerCase().includes(q));
    const scripts = (lib.scripts || []).filter((s) => !q || s.name.toLowerCase().includes(q) || s.rel.toLowerCase().includes(q));

    $('lib-midi-count').textContent = String(midis.length);
    if ($('lib-audio-count')) $('lib-audio-count').textContent = String(audios.length);
    $('lib-script-count').textContent = String(scripts.length);

    const mGrid = $('lib-midi-grid');
    mGrid.innerHTML = midis.length ? midis.map((m) => `
      <div class="lib-item">
        <div>
          <div class="lib-name">🎼 ${escapeHtml(m.name)}</div>
          <div class="lib-path">${escapeHtml(m.rel)} · ${(m.size / 1024).toFixed(1)} KB</div>
        </div>
        <div class="action-group">
          <button class="btn btn-sm btn-primary" data-open-midi="${escapeHtml(m.path)}">打开编排</button>
        </div>
      </div>
    `).join('') : '<div class="empty-hint" style="grid-column:1/-1;">没有匹配的 MIDI 文件</div>';

    const aGrid = $('lib-audio-grid');
    if (aGrid) {
      aGrid.innerHTML = audios.length ? audios.map((a) => `
        <div class="lib-item">
          <div>
            <div class="lib-name">🎧 ${escapeHtml(a.name)}</div>
            <div class="lib-path">${escapeHtml(a.rel)} · ${a.size >= 1048576 ? (a.size / 1048576).toFixed(2) + ' MB' : (a.size / 1024).toFixed(1) + ' KB'}</div>
          </div>
          <div class="action-group">
            <button class="btn btn-sm btn-sky" data-extract-audio="${escapeHtml(a.path)}">✨ 提取主旋律</button>
          </div>
        </div>
      `).join('') : '<div class="empty-hint" style="grid-column:1/-1;">没有匹配的纯音频文件（支持 .mp3 / .wav / .flac / .ogg / .m4a）</div>';
    }

    const sGrid = $('lib-script-grid');
    sGrid.innerHTML = scripts.length ? scripts.map((s) => `
      <div class="lib-item">
        <div>
          <div class="lib-name">${s.instrument === 'uke' ? '🎸' : '🪈'} ${escapeHtml(s.name)}</div>
          <div class="lib-path">${escapeHtml(s.rel)}</div>
        </div>
        <div class="action-group">
          <button class="btn btn-sm btn-soft-sage" data-ps1-preview="${escapeHtml(s.path)}">▶ 试听</button>
          <button class="btn btn-sm btn-soft-honey" data-ps1-play="${escapeHtml(s.path)}">🎹 演奏</button>
          <button class="btn btn-sm" data-ps1-bind="${escapeHtml(s.path)}">🤝 绑定</button>
          <button class="btn btn-sm btn-sky" data-ps1-push="${escapeHtml(s.path)}">📤 推给好友</button>
        </div>
      </div>
    `).join('') : '<div class="empty-hint" style="grid-column:1/-1;">没有匹配的 .ps1 演奏脚本</div>';
    SV.preview.updatePreviewControls();
  }

  function bindEvents() {
    $('lib-search').addEventListener('input', filterAndDrawLibrary);
    $('btn-rescan-lib').addEventListener('click', async () => {
      const res = await api().scan_library();
      if (res && res.ok) {
        renderLibrary(res.library, state.boot.config.extra_dirs);
        toast('已重新扫描曲库');
      }
    });
    $('btn-add-lib-dir').addEventListener('click', async () => {
      const res = await api().add_library_dir();
      if (res && res.ok && !res.cancelled) {
        state.boot.config.extra_dirs = res.extra_dirs;
        renderLibrary(res.library, res.extra_dirs);
        toast('已添加扫描目录');
      }
    });
    $('extra-dirs-list').addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-rm-dir]');
      if (!btn) return;
      const res = await api().remove_library_dir(btn.dataset.rmDir);
      if (res && res.ok) {
        state.boot.config.extra_dirs = res.extra_dirs;
        renderLibrary(res.library, res.extra_dirs);
      }
    });

    $('lib-midi-grid').addEventListener('click', async (e) => {
      const btn = e.target.closest('[data-open-midi]');
      if (!btn) return;
      SV.nav.switchTab('workbench');
      await SV.workbench.loadMidiPath(btn.dataset.openMidi);
    });

    if ($('lib-audio-grid')) {
      $('lib-audio-grid').addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-extract-audio]');
        if (!btn) return;
        SV.nav.switchTab('workbench');
        await SV.audioExtract.openAudioExtractModal(btn.dataset.extractAudio);
      });
    }

    $('lib-script-grid').addEventListener('click', async (e) => {
      const pPrev = e.target.closest('[data-ps1-preview]');
      if (pPrev) {
        const ps1Path = pPrev.dataset.ps1Preview;
        if (state.previewPlaying && state.previewSource === 'library' && state.previewLibPath === ps1Path) {
          SV.preview.stopAudioPreview();
          return;
        }
        const res = await api().load_ps1_score(ps1Path);
        if (res && res.ok) {
          SV.preview.startScorePayloadPreview(res.score, {
            source: 'library',
            originTag: '曲库',
            libPath: ps1Path,
          });
        } else {
          toast(res ? res.error : '无法试听', 'warn');
        }
        return;
      }
      const pPlay = e.target.closest('[data-ps1-play]');
      if (pPlay) {
        SV.preview.stopAudioPreview();
        const res = await api().load_ps1_score(pPlay.dataset.ps1Play);
        if (res && res.ok) {
          const r = await api().play_score_solo(res.score, 3, false, 'library', '');
          if (r && r.ok) toast('3 秒后开始本机演奏，请切到游戏窗口！(F8 急停)');
        } else {
          toast(res ? res.error : '解析失败', 'warn');
        }
        return;
      }
      const pBind = e.target.closest('[data-ps1-bind]');
      if (pBind) {
        SV.preview.stopDuetPreviewIfActive();
        const res = await api().bind_script(pBind.dataset.ps1Bind, false);
        if (res && res.ok) {
          SV.duet.renderSyncSnapshot(res.sync);
          SV.nav.switchTab('duet');
          toast(`已绑定到合奏台：${res.desc}`);
        }
        return;
      }
      const pPush = e.target.closest('[data-ps1-push]');
      if (pPush) {
        const res = await api().load_ps1_score(pPush.dataset.ps1Push);
        if (res && res.ok) {
          await SV.duet.pushScore(res.score);
        } else {
          toast(res ? res.error : '该脚本无法解析为可推送乐谱', 'warn');
        }
      }
    });
  }

  SV.library = {
    renderLibrary,
    filterAndDrawLibrary,
    bindEvents,
  };
})(window.SV);

/* ==========================================================================
   星布谷地 · 乐坊 — 前端启动入口（装配各功能模块并初始化应用）
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, api, svLog, toast } = SV;

  async function init() {
    SV.dock.renderMedallions();
    SV.preview.setupAudioCallbacks();

    SV.nav.bindEvents();
    SV.dock.bindEvents();
    SV.preview.bindEvents();
    SV.roll.bindEvents();
    SV.inspector.bindEvents();
    SV.textScore.bindEvents();
    SV.audioExtract.bindEvents();
    SV.workbench.bindEvents();
    SV.duet.bindEvents();
    SV.library.bindEvents();
    SV.logs.bindEvents();

    SV.layout.initLayoutCustomization();
    SV.workbench.syncInstrumentVisibilityUI(false);

    // pywebview API 就绪后补齐可能因早期未就绪而未完成的采样加载与清单校验
    if (window.StarValleyAudio && typeof window.StarValleyAudio.preloadSamples === 'function') {
      window.StarValleyAudio.preloadSamples('app-init');
    }

    svLog('info', 'app', '前端 init 开始');
    const boot = await api().get_boot_info();
    if (!boot || !boot.ok) {
      svLog('error', 'app', 'get_boot_info 失败', boot);
      toast('初始化后端失败', 'error');
      return;
    }
    state.boot = boot;
    if (boot.audio_caps) state.audioCaps = boot.audio_caps;
    svLog('info', 'app', 'boot_info 就绪', {
      is_admin: boot.is_admin,
      midis: (boot.library && boot.library.midis && boot.library.midis.length) || 0,
      log_file: boot.log_file,
    });

    SV.nav.renderAdminAndTop(boot.is_admin, boot.on_top);
    state.uiLayout = SV.layout.normalizeUiLayout(boot.config && boot.config.ui_layout);
    SV.layout.applyUiLayout();

    // 回填联机配置
    $('sync-name').value = boot.sync.name || '';
    $('sync-peer').value = boot.sync.peer || '';
    $('sync-port').value = boot.sync.port || 18765;
    $('chk-f8-both').checked = Boolean(boot.sync.f8_stop_both);

    SV.duet.renderSyncSnapshot(boot.sync);
    SV.duet.applyIpMaskUI();
    SV.duet.renderChats(boot.sync.chats);
    SV.library.renderLibrary(boot.library, boot.config.extra_dirs);

    // 如果曲库里有 MIDI 且有上次记录或自带曲目，自动帮用户加载第一首方便开箱体验
    const recent = (boot.config.recent_midis || []).find((p) =>
      boot.library.midis.some((m) => m.path.toLowerCase() === p.toLowerCase())
    );
    const firstMidi = recent || (boot.library.midis[0] && boot.library.midis[0].path);
    if (firstMidi) {
      SV.workbench.loadMidiPath(firstMidi);
    } else {
      SV.roll.drawRollCanvas();
    }

    SV.duet.pollOnce();
  }

  let _booted = false;
  function tryBoot() {
    if (_booted) return;
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.get_boot_info === 'function') {
      _booted = true;
      init().catch((err) => {
        svLog('error', 'app', 'init 初始化异常', err);
        console.error('init failed:', err);
        toast(`初始化异常：${err && err.message ? err.message : err}`, 'error', 6000);
      });
    }
  }

  window.addEventListener('pywebviewready', tryBoot);
  tryBoot();
})(window.SV);

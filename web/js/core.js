/* ==========================================================================
   星布谷地 · 乐坊 — 前端核心命名空间、共享状态、通用工具与顶部导航
   ========================================================================== */
(function (global) {
  'use strict';

  const SV = (global.SV = global.SV || {});

  SV.KEYS = ['A', 'S', 'D', 'F', 'J', 'K', 'L'];
  SV.AUDIO_EXT_RE = /\.(mp3|wav|flac|ogg|m4a|aac|wma|opus)$/i;
  SV.FLUTE_META = [
    { key: 'A', main: '1', sub: 'do' },
    { key: 'S', main: '2', sub: 're' },
    { key: 'D', main: '3', sub: 'mi' },
    { key: 'F', main: '4', sub: 'fa' },
    { key: 'J', main: '5', sub: 'so' },
    { key: 'K', main: '6', sub: 'la' },
    { key: 'L', main: '7', sub: 'ti' },
  ];
  SV.UKE_META = [
    { key: 'A', main: 'C', sub: '' },
    { key: 'S', main: 'Dm', sub: '' },
    { key: 'D', main: 'Em', sub: '' },
    { key: 'F', main: 'F', sub: '' },
    { key: 'J', main: 'G', sub: '' },
    { key: 'K', main: 'Am', sub: '' },
    { key: 'L', main: 'G7', sub: '' },
  ];

  const $ = (id) => document.getElementById(id);
  SV.$ = $;

  const state = {
    boot: null,
    activeTab: 'workbench',
    inspectorTab: 'flute', // 'flute' | 'uke' | 'bars'
    dockInst: 'flute',
    previewMode: 'duet',
    analysis: null,
    arranged: null,
    overrides: { flute: {}, uke: {} }, // { flute: { origIdxStr: {...} }, uke: { origIdxStr: {...} } }
    addedNotes: { flute: [], uke: [] }, // { flute: [addedNote], uke: [addedNote] }
    addedNoteSeq: 0,

    // 时间轴交互命中、缩放、平移与多选态
    rollNoteRects: [],
    hoverNoteKey: null, // `${inst}:${id}`
    selectedNotes: { flute: new Set(), uke: new Set() },
    selectionAnchor: { flute: null, uke: null },
    selectedNoteInst: 'flute',
    selectedNoteIdx: null,
    addNotePanelOpen: false,
    addNoteDraftKey: { flute: 'A', uke: 'A' },
    pendingJumpNote: null, // { inst, id } 新增音符后自动滚动并闪烁定位
    rollZoom: 1.0,
    rollViewStartMs: 0,
    rollScopeKey: '',
    rollPanDragging: false,
    rollThumbDragging: false,
    rollSuppressClickUntil: 0,

    // 编排参数
    sliceMode: 'preset', // 'preset' | 'bars' | 'time'
    preset: 'short',
    inst: 'all',
    poly: false,
    barAnchor: null,
    arrangedSeq: 0,
    arrangedKey: '',
    wasLivePlaying: false,

    // 试听状态（按来源严格隔离：'workbench' | 'duet' | 'library' | null）
    previewPlaying: false,
    previewPaused: false,
    previewSource: null,
    previewOriginTag: '',
    previewTitle: '',
    previewLibPath: '',
    duetPreviewScore: null,
    previewCurMs: 0,
    previewTotalMs: 0,

    // 同步状态
    sync: null,
    lastSeq: 0,
    logs: [],
    unreadDuet: 0,
    showIps: false,
    autoPingTimer: null,
    pollTimer: null,
    arrangeTimer: null,

    // 键盘交互高亮集合
    manualKeys: new Set(),
    previewFluteKeys: new Set(),
    previewUkeKeys: new Set(),
    liveKeys: new Set(),

    // 导出结果目录与纯按键简谱状态
    lastExportDir: '',
    textScoreInst: 'flute',
    textScoreMode: 'keys', // 'keys' | 'tones' | 'pair' | 'split_bar' | 'split_block'

    // 纯音频提取弹窗状态
    audioCaps: null,
    audioExtractTarget: null, // { path, name, duration_sec, size_kb }
    audioExtractMode: 'ai',   // 'ai' | 'dsp' | 'both'
    audioExtractSens: 'standard',
    audioExtractBusy: false,

    // 自定义布局状态（工坊 + 双人合奏）
    layoutEditMode: false,
    uiLayout: null,
    dragCardId: null,
    dragCardPage: null,
  };
  SV.state = state;

  function api() {
    return global.pywebview && global.pywebview.api;
  }

  function svLog(level, mod, msg, extra) {
    if (global.StarValleyLog && typeof global.StarValleyLog[level] === 'function') {
      global.StarValleyLog[level](mod, msg, extra);
    }
  }

  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtTimeMs(ms) {
    const sec = Math.max(0, ms / 1000);
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  function toast(msg, kind = 'info', duration = 3400) {
    const stack = $('toast-stack');
    const el = document.createElement('div');
    el.className = `toast ${kind === 'warn' ? 'warn' : kind === 'error' ? 'error' : ''}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transform = 'translateY(-6px)';
      el.style.transition = 'all 0.2s ease';
      setTimeout(() => el.remove(), 220);
    }, duration);
  }

  function copyText(text, customToast) {
    const msg = customToast || `已复制：${text}`;
    const fallbackCopy = () => {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      toast(msg);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast(msg)).catch(fallbackCopy);
    } else {
      fallbackCopy();
    }
  }

  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  SV.api = api;
  SV.svLog = svLog;
  SV.escapeHtml = escapeHtml;
  SV.fmtTimeMs = fmtTimeMs;
  SV.toast = toast;
  SV.copyText = copyText;
  SV.arrayBufferToBase64 = arrayBufferToBase64;

  // ---------------- 顶部导航 & 权限/置顶 ----------------

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll('.nav-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.tab === tab);
    });
    document.querySelectorAll('.tab-view').forEach((v) => {
      v.classList.toggle('active', v.id === `view-${tab}`);
    });
    if (tab === 'duet') {
      state.unreadDuet = 0;
      renderUnreadBadge();
    }
    if (tab === 'workbench' && SV.roll) {
      requestAnimationFrame(SV.roll.drawRollCanvas);
    }
    if (SV.layout) SV.layout.syncLayoutBarForTab();
  }

  function renderUnreadBadge() {
    const badge = $('duet-unread-badge');
    if (!badge) return;
    if (state.unreadDuet > 0) {
      badge.textContent = state.unreadDuet > 9 ? '9+' : String(state.unreadDuet);
      badge.style.display = 'inline-block';
    } else {
      badge.style.display = 'none';
    }
  }

  function renderAdminAndTop(isAdmin, onTop) {
    const pill = $('pill-admin');
    const dot = $('pill-admin-dot');
    const txt = $('pill-admin-text');
    if (isAdmin) {
      pill.className = 'status-pill ok';
      dot.className = 'dot green';
      txt.textContent = '管理员就绪';
      pill.title = '当前已以管理员身份运行，可稳定向管理员权限游戏发送按键';
    } else {
      pill.className = 'status-pill warn clickable';
      dot.className = 'dot amber';
      txt.textContent = '普通权限 · 点此提权';
      pill.title = '若星布谷地以管理员运行，请点击此处以管理员身份重启乐坊';
    }
    $('pill-ontop').classList.toggle('pinned', !!onTop);
  }

  function bindNavEvents() {
    document.querySelectorAll('.nav-tab').forEach((btn) => {
      btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    $('pill-peer').addEventListener('click', async () => {
      switchTab('duet');
      if ($('sync-peer').value.trim() && SV.duet) {
        await SV.duet.doPingPeer(false);
      }
    });

    $('pill-admin').addEventListener('click', async () => {
      if (state.boot && state.boot.is_admin) return;
      const res = await api().request_admin_restart();
      if (!res.ok) toast(res.error || '未能切换为管理员权限', 'warn');
    });

    $('pill-ontop').addEventListener('click', async () => {
      const next = !$('pill-ontop').classList.contains('pinned');
      const res = await api().set_on_top(next);
      if (res && res.ok) {
        $('pill-ontop').classList.toggle('pinned', res.on_top);
        toast(res.on_top ? '窗口已设为始终置顶' : '已取消窗口置顶');
      }
    });
  }

  SV.nav = {
    switchTab,
    renderUnreadBadge,
    renderAdminAndTop,
    bindEvents: bindNavEvents,
  };
})(window);

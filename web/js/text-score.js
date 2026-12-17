/* ==========================================================================
   星布谷地 · 乐坊 — 纯按键简谱生成与复制弹窗
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, toast, copyText } = SV;

  function collectTextScoreBars(arr, inst) {
    const barMap = new Map();
    const pushToken = (barNo, keyStr, toneStr) => {
      if (!barMap.has(barNo)) barMap.set(barNo, []);
      barMap.get(barNo).push({ key: keyStr, tone: toneStr });
    };

    if (inst === 'uke') {
      for (const ev of ((arr.uke && arr.uke.events) || []).filter((e) => !e.skipped)) {
        pushToken(ev.bar, ev.key, ev.chord || ev.key);
      }
    } else {
      const active = ((arr.flute && arr.flute.events) || []).filter((ev) => !ev.skipped);
      let curMs = -1e9;
      let curBar = 1;
      let curGrp = [];
      const flush = () => {
        if (!curGrp.length) return;
        curGrp.sort((a, b) => a.deg - b.deg);
        if (curGrp.length === 1) {
          pushToken(curBar, curGrp[0].key, String(curGrp[0].deg));
        } else {
          pushToken(
            curBar,
            `[${curGrp.map((x) => x.key).join('+')}]`,
            `[${curGrp.map((x) => String(x.deg)).join('+')}]`
          );
        }
        curGrp = [];
      };
      for (const ev of active) {
        if (curGrp.length && Math.abs(ev.ms - curMs) <= 15.0 && ev.bar === curBar) {
          if (!curGrp.some((x) => x.key === ev.key)) curGrp.push(ev);
        } else {
          flush();
          curMs = ev.ms;
          curBar = ev.bar;
          curGrp = [ev];
        }
      }
      flush();
    }

    const barNums = Array.from(barMap.keys()).sort((a, b) => a - b);
    return barNums.map((bar) => ({ bar, tokens: barMap.get(bar) }));
  }

  function buildTextScore(arr, inst, mode, includeMeta) {
    if (!arr) return { text: '', barCount: 0, noteCount: 0 };
    const bars = collectTextScoreBars(arr, inst);
    const noteCount = bars.reduce((sum, b) => sum + b.tokens.length, 0);
    if (!bars.length) return { text: '', barCount: 0, noteCount: 0 };

    const s = arr.summary || {};
    const instCn = inst === 'uke' ? '尤克里里' : '笛子';
    const toneTitle = inst === 'uke' ? '和弦' : '音调';
    const lines = [];

    if (includeMeta) {
      const songTitle = ($('exp-song-name').value || '').trim() || s.song_name || '未命名乐谱';
      lines.push(`《${songTitle}》 · ${instCn} · ${s.key_summary || ''} · ${s.slice_desc || ''}`);
    }

    const fmtBarPrefix = (barNo) => (includeMeta ? `第${barNo}小节: ` : '');

    if (mode === 'keys') {
      for (const b of bars) {
        lines.push(`${fmtBarPrefix(b.bar)}${b.tokens.map((t) => t.key).join(' ')}`);
      }
    } else if (mode === 'tones') {
      for (const b of bars) {
        lines.push(`${fmtBarPrefix(b.bar)}${b.tokens.map((t) => t.tone).join(' ')}`);
      }
    } else if (mode === 'pair') {
      for (const b of bars) {
        lines.push(`${fmtBarPrefix(b.bar)}${b.tokens.map((t) => `${t.key}(${t.tone})`).join(' ')}`);
      }
    } else if (mode === 'split_bar') {
      bars.forEach((b, idx) => {
        if (idx > 0) lines.push('');
        if (includeMeta) lines.push(`第${b.bar}小节:`);
        const kCells = [];
        const tCells = [];
        for (const t of b.tokens) {
          const w = Math.max(t.key.length, t.tone.length);
          kCells.push(t.key.padEnd(w, ' '));
          tCells.push(t.tone.padEnd(w, ' '));
        }
        lines.push(kCells.join(' ').trimEnd());
        lines.push(tCells.join(' ').trimEnd());
      });
    } else if (mode === 'split_block') {
      if (includeMeta) lines.push('【按键】');
      for (const b of bars) {
        lines.push(`${fmtBarPrefix(b.bar)}${b.tokens.map((t) => t.key).join(' ')}`);
      }
      lines.push('');
      if (includeMeta) lines.push(`【${toneTitle}】`);
      for (const b of bars) {
        lines.push(`${fmtBarPrefix(b.bar)}${b.tokens.map((t) => t.tone).join(' ')}`);
      }
    }

    return { text: lines.join('\n'), barCount: bars.length, noteCount };
  }

  function renderTextScorePreview() {
    const arr = state.arranged;
    if (!arr) return;
    const hasFlute = arr.flute && arr.flute.count > 0;
    const hasUke = arr.uke && arr.uke.count > 0;

    if (state.textScoreInst === 'flute' && !hasFlute && hasUke) state.textScoreInst = 'uke';
    if (state.textScoreInst === 'uke' && !hasUke && hasFlute) state.textScoreInst = 'flute';

    document.querySelectorAll('#seg-ts-inst .seg-btn').forEach((b) => {
      const inst = b.dataset.tsInst;
      b.disabled = inst === 'flute' ? !hasFlute : !hasUke;
      b.classList.toggle('active', inst === state.textScoreInst);
    });

    const isUke = state.textScoreInst === 'uke';
    const tonesBtn = $('btn-ts-mode-tones');
    const pairBtn = $('btn-ts-mode-pair');
    if (tonesBtn) tonesBtn.textContent = isUke ? '仅和弦名' : '仅音调数字';
    if (pairBtn) pairBtn.textContent = isUke ? '紧凑配对 A(C)' : '紧凑配对 A(1)';

    document.querySelectorAll('#seg-ts-mode .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.tsMode === state.textScoreMode);
    });

    const includeMeta = $('chk-ts-meta').checked;
    const res = buildTextScore(arr, state.textScoreInst, state.textScoreMode, includeMeta);
    $('text-score-output').value = res.text;
    $('ts-stats-label').textContent = res.noteCount > 0
      ? `共 ${res.barCount} 小节 · ${res.noteCount} ${isUke ? '次扫弦' : '个音符'}`
      : '当前声部无音符';
    $('btn-copy-text-score').disabled = !res.text;
  }

  function openTextScoreModal() {
    if (!state.arranged) return;
    const pref = $('select-solo-inst').value === 'uke' ? 'uke' : 'flute';
    state.textScoreInst = pref;
    renderTextScorePreview();
    $('modal-text-score').classList.add('open');
  }

  function bindEvents() {
    $('btn-open-text-score').addEventListener('click', openTextScoreModal);
    const closeTextScore = () => $('modal-text-score').classList.remove('open');
    $('btn-close-text-score').addEventListener('click', closeTextScore);
    $('btn-cancel-text-score').addEventListener('click', closeTextScore);
    document.querySelectorAll('#seg-ts-inst .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        state.textScoreInst = btn.dataset.tsInst;
        renderTextScorePreview();
      });
    });
    document.querySelectorAll('#seg-ts-mode .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.textScoreMode = btn.dataset.tsMode;
        renderTextScorePreview();
      });
    });
    $('chk-ts-meta').addEventListener('change', renderTextScorePreview);
    $('btn-copy-text-score').addEventListener('click', () => {
      const txt = $('text-score-output').value;
      if (!txt) {
        toast('没有可复制的简谱内容', 'warn');
        return;
      }
      copyText(txt, '✅ 纯按键简谱已复制到剪贴板！');
    });
  }

  SV.textScore = {
    collectTextScoreBars,
    buildTextScore,
    renderTextScorePreview,
    openTextScoreModal,
    bindEvents,
  };
})(window.SV);

/* ==========================================================================
   星布谷地 · 乐坊 — 双乐器（笛子/尤克里里）逐音微调、添加音符与多选批量编辑
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, KEYS, FLUTE_META, UKE_META, escapeHtml, toast } = SV;

  function getActiveEditInst() {
    return state.inspectorTab === 'uke' ? 'uke' : 'flute';
  }

  function getInstMeta(inst) {
    return inst === 'uke' ? UKE_META : FLUTE_META;
  }

  function getInstLabel(inst) {
    return inst === 'uke' ? '尤克里里和弦' : '笛子音符';
  }

  function getTrackEvents(inst) {
    const arr = state.arranged;
    if (!arr || !arr[inst] || !Array.isArray(arr[inst].events)) return [];
    return arr[inst].events;
  }

  function getVisibleItems(inst) {
    const events = getTrackEvents(inst);
    const onlyIssues = Boolean($('chk-only-issues') && $('chk-only-issues').checked);
    if (!onlyIssues) return events;
    return events.filter((ev) => {
      if (inst === 'flute') {
        return Boolean(ev.wrap_dir || ev.has_override || ev.skipped || ev.is_added);
      }
      return Boolean(ev.has_override || ev.skipped || ev.is_added);
    });
  }

  function getPrimarySelectedEv(inst) {
    const events = getTrackEvents(inst);
    const selSet = state.selectedNotes[inst];
    const anchor = state.selectionAnchor[inst];
    if (anchor && selSet.has(anchor)) {
      const found = events.find((e) => e.id === anchor);
      if (found) return found;
    }
    if (selSet.size > 0) {
      for (const ev of events) {
        if (selSet.has(ev.id)) return ev;
      }
    }
    return null;
  }

  function syncLegacySelectedIdx(inst) {
    state.selectedNoteInst = inst;
    const primary = getPrimarySelectedEv(inst);
    state.selectedNoteIdx = primary ? primary.idx : null;
  }

  function pruneSelections(arr) {
    for (const inst of ['flute', 'uke']) {
      const validIds = new Set(((arr && arr[inst] && arr[inst].events) || []).map((e) => e.id));
      const selSet = state.selectedNotes[inst];
      for (const id of Array.from(selSet)) {
        if (!validIds.has(id)) selSet.delete(id);
      }
      if (state.selectionAnchor[inst] && !validIds.has(state.selectionAnchor[inst])) {
        state.selectionAnchor[inst] = selSet.size > 0 ? Array.from(selSet)[0] : null;
      }
    }
    syncLegacySelectedIdx(getActiveEditInst());
  }

  function switchInspectorTab(tabRaw) {
    const tab = tabRaw === 'notes' ? 'flute' : tabRaw;
    if (tab !== 'flute' && tab !== 'uke' && tab !== 'bars') return;
    state.inspectorTab = tab;
    document.querySelectorAll('#seg-inspector .seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.itab === tab);
    });
    const isNotes = tab === 'flute' || tab === 'uke';
    $('panel-inspector-notes').style.display = isNotes ? 'block' : 'none';
    $('panel-inspector-bars').style.display = tab === 'bars' ? 'block' : 'none';
    $('inspector-controls').style.display = isNotes ? 'flex' : 'none';

    if (isNotes) {
      state.selectedNoteInst = tab;
      syncLegacySelectedIdx(tab);
      const lblOnly = $('lbl-only-issues');
      if (lblOnly) {
        lblOnly.textContent = tab === 'uke' ? '仅看微调与新增' : '仅看折返与微调点';
      }
      const addToggle = $('btn-toggle-add-note');
      if (addToggle) {
        addToggle.textContent = tab === 'uke' ? '＋ 添加和弦' : '＋ 添加音符';
      }
      const durInput = $('add-note-dur');
      if (durInput) delete durInput.dataset.userEdited;
      renderAddNotePanel();
      renderBatchKeyButtons(tab);
      renderInspector({ preserveScroll: false });
      SV.roll.drawRollCanvas();
    }
  }

  // ---------------- 添加音符面板渲染与默认时间联动 ----------------

  function renderAddNoteKeyButtons(inst) {
    const wrap = $('add-note-key-btns');
    if (!wrap) return;
    const meta = getInstMeta(inst);
    const curKey = state.addNoteDraftKey[inst] || 'A';
    wrap.innerHTML = meta.map((item) => {
      const label = inst === 'uke' ? `${item.main} (${item.key})` : `${item.main} ${item.sub}`;
      return `<button type="button" class="note-add-key-btn ${curKey === item.key ? 'active' : ''}" data-add-key="${item.key}" title="选择 ${label}">${label}</button>`;
    }).join('');
  }

  function syncAddNoteFormDefaults(forceTime = true) {
    const inst = getActiveEditInst();
    const posSel = $('add-note-pos');
    const timeInput = $('add-note-time-sec');
    const durInput = $('add-note-dur');
    const shiftChk = $('chk-add-note-shift');
    const wrapTime = $('wrap-add-time');
    const wrapGap = $('wrap-add-gap');
    if (!posSel || !timeInput || !durInput || !shiftChk) return;

    const events = getTrackEvents(inst);
    const selEv = getPrimarySelectedEv(inst);
    const speed = (state.arranged && state.arranged.playback && state.arranged.playback.speed) || 1.0;

    // 动态更新位置选项文案，直接标出当前选中音序号
    const optAfter = posSel.querySelector('option[value="after_sel"]');
    const optBefore = posSel.querySelector('option[value="before_sel"]');
    const optPlay = posSel.querySelector('option[value="playhead"]');
    if (optAfter) {
      optAfter.textContent = selEv ? `选中项 #${selEv.idx + 1} 之后` : '选中项之后（当前默认曲末）';
    }
    if (optBefore) {
      optBefore.textContent = selEv ? `选中项 #${selEv.idx + 1} 之前` : '选中项之前（当前默认曲首）';
    }
    const playMs = SV.roll ? SV.roll.getWorkbenchPlayheadMs() : -1;
    if (optPlay) {
      optPlay.textContent = playMs >= 0 ? `播放头位置 (${(playMs / 1000).toFixed(2)}s)` : '当前播放头位置';
    }

    const pos = posSel.value;
    const shiftAfter = shiftChk.checked;
    if (wrapTime) {
      const timeLocked = shiftAfter && pos !== 'custom' && pos !== 'playhead';
      wrapTime.classList.toggle('is-muted', timeLocked);
      timeInput.disabled = timeLocked;
    }
    if (wrapGap) {
      wrapGap.classList.toggle('is-muted', !shiftAfter);
    }

    if (!forceTime || pos === 'custom') return;

    const durMs = Math.max(15, Number(durInput.value) || (inst === 'uke' ? 360 : 240));
    let targetScoreMs = 0;

    if (pos === 'playhead') {
      targetScoreMs = playMs >= 0 ? playMs * speed : 0;
    } else if (pos === 'start') {
      targetScoreMs = 0;
    } else if (pos === 'end') {
      const last = events.length ? events[events.length - 1] : null;
      targetScoreMs = last ? (last.ms + last.dur + 80) : 0;
    } else if (pos === 'before_sel') {
      if (selEv) {
        const prev = selEv.idx > 0 ? events[selEv.idx - 1] : null;
        if (prev) {
          const gap = selEv.ms - (prev.ms + prev.dur);
          targetScoreMs = gap >= durMs + 20
            ? Math.max(prev.ms + prev.dur + 10, selEv.ms - durMs - Math.min(20, Math.floor((gap - durMs) / 2)))
            : Math.max(0, prev.ms + prev.dur + Math.max(0, Math.floor(gap / 2)));
        } else {
          targetScoreMs = Math.max(0, selEv.ms - durMs - 20);
        }
      } else {
        targetScoreMs = 0;
      }
    } else {
      // after_sel
      if (selEv) {
        const next = selEv.idx + 1 < events.length ? events[selEv.idx + 1] : null;
        if (next) {
          const gap = next.ms - (selEv.ms + selEv.dur);
          if (gap >= 40) {
            targetScoreMs = selEv.ms + selEv.dur + Math.min(20, Math.floor(gap / 4));
          } else {
            targetScoreMs = selEv.ms + selEv.dur + Math.max(0, Math.floor(gap / 2));
          }
        } else {
          targetScoreMs = selEv.ms + selEv.dur + 80;
        }
      } else {
        const last = events.length ? events[events.length - 1] : null;
        targetScoreMs = last ? (last.ms + last.dur + 80) : 0;
      }
    }

    const sec = Math.max(0, targetScoreMs / 1000 / speed);
    timeInput.value = sec.toFixed(2);
  }

  function renderAddNotePanel() {
    const panel = $('note-add-panel');
    const toggleBtn = $('btn-toggle-add-note');
    if (!panel) return;
    const inst = getActiveEditInst();
    const isOpen = Boolean(state.addNotePanelOpen);
    panel.style.display = isOpen ? 'block' : 'none';
    panel.classList.toggle('uke-theme', inst === 'uke');
    if (toggleBtn) {
      toggleBtn.classList.toggle('btn-primary', isOpen);
      toggleBtn.classList.toggle('btn-soft-sage', !isOpen);
    }
    if (!isOpen) return;

    const titleEl = $('note-add-title');
    if (titleEl) {
      titleEl.textContent = inst === 'uke' ? '＋ 添加尤克里里和弦' : '＋ 添加笛子音符';
    }
    const durInput = $('add-note-dur');
    if (durInput && !durInput.dataset.userEdited) {
      durInput.value = inst === 'uke' ? '360' : '240';
    }
    renderAddNoteKeyButtons(inst);
    syncAddNoteFormDefaults(true);
  }

  /** 将当前片段内的相对 score-ms 换算为全曲绝对坐标与锚点，确保切换裁剪区间不串位、不锁死 */
  function resolveFullSongPosition(inst, targetRelMs, preferredAnchorEv = null, excludeIds = null) {
    const events = getTrackEvents(inst);
    const ex = excludeIds instanceof Set ? excludeIds : new Set(excludeIds || []);
    let refEv = (preferredAnchorEv && !ex.has(preferredAnchorEv.id)) ? preferredAnchorEv : null;
    if (!refEv) {
      for (const ev of events) {
        if (ex.has(ev.id)) continue;
        if (ev.ms <= targetRelMs) refEv = ev;
        else break;
      }
      if (!refEv) {
        refEv = events.find((ev) => !ex.has(ev.id)) || null;
      }
    }
    if (refEv && typeof refEv.orig_abs_ms === 'number') {
      const offsetMs = Math.round(targetRelMs - refEv.ms);
      return {
        anchor_id: refEv.id,
        anchor_offset_ms: offsetMs,
        abs_ms: Math.max(0, Math.round(refEv.orig_abs_ms + offsetMs)),
      };
    }
    const originMs = Number(state.arranged && state.arranged[inst] && state.arranged[inst].origin_ms) || 0;
    return {
      anchor_id: null,
      anchor_offset_ms: null,
      abs_ms: Math.max(0, Math.round(originMs + targetRelMs)),
    };
  }

  function confirmAddNote() {
    if (!state.arranged) {
      toast('请先加载一个 MIDI 乐谱', 'warn');
      return;
    }
    const inst = getActiveEditInst();
    if ((inst === 'flute' && state.inst === 'uke') || (inst === 'uke' && state.inst === 'flute')) {
      toast(`当前左侧「目标乐器」未启用${inst === 'uke' ? '尤克里里' : '笛子'}，请先启用后再添加`, 'warn');
      return;
    }

    const events = getTrackEvents(inst);
    const selEv = getPrimarySelectedEv(inst);
    const speed = (state.arranged.playback && state.arranged.playback.speed) || 1.0;
    const key = state.addNoteDraftKey[inst] || 'A';
    const pos = ($('add-note-pos') && $('add-note-pos').value) || 'after_sel';
    const timeSec = Math.max(0, Number($('add-note-time-sec').value) || 0);
    const durMs = Math.max(15, Math.min(10000, Math.round(Number($('add-note-dur').value) || (inst === 'uke' ? 360 : 240))));
    const gapMs = Math.max(0, Math.min(10000, Math.round(Number($('add-note-gap').value) || 60)));
    const shiftAfter = Boolean($('chk-add-note-shift') && $('chk-add-note-shift').checked);

    const id = `add_${++state.addedNoteSeq}`;
    const targetScoreMs = Math.max(0, Math.round(timeSec * 1000 * speed));
    const originMs = Number(state.arranged[inst] && state.arranged[inst].origin_ms) || 0;
    const rec = {
      id,
      key,
      dur_ms: durMs,
      gap_ms: null,
      abs_ms: Math.max(0, Math.round(originMs + targetScoreMs)),
      anchor_id: null,
      anchor_pos: 'after',
      anchor_offset_ms: null,
      shift_after: shiftAfter,
      skip: false,
    };

    if (shiftAfter) {
      rec.gap_ms = gapMs;
      if (pos === 'start') {
        if (events.length > 0) {
          rec.anchor_id = events[0].id;
          rec.anchor_pos = 'before';
          rec.abs_ms = Math.max(0, Math.round(events[0].orig_abs_ms));
        } else {
          rec.anchor_id = '__start__';
          rec.anchor_pos = 'before';
        }
      } else if (pos === 'end') {
        if (events.length > 0) {
          const lastEv = events[events.length - 1];
          rec.anchor_id = lastEv.id;
          rec.anchor_pos = 'after';
          rec.abs_ms = Math.max(0, Math.round(lastEv.orig_abs_ms + lastEv.orig_dur));
        } else {
          rec.anchor_id = '__end__';
          rec.anchor_pos = 'after';
        }
      } else if (pos === 'before_sel' && selEv) {
        rec.anchor_id = selEv.id;
        rec.anchor_pos = 'before';
        rec.abs_ms = Math.max(0, Math.round(selEv.orig_abs_ms));
      } else if (pos === 'after_sel' && selEv) {
        rec.anchor_id = selEv.id;
        rec.anchor_pos = 'after';
        rec.abs_ms = Math.max(0, Math.round(selEv.orig_abs_ms + selEv.orig_dur));
      } else {
        // playhead / custom 勾选顺延：按时间点寻找前驱音符作为全曲锚点
        let prevEv = null;
        for (const ev of events) {
          if (ev.ms <= targetScoreMs) prevEv = ev;
          else break;
        }
        if (prevEv) {
          rec.anchor_id = prevEv.id;
          rec.anchor_pos = 'after';
          rec.abs_ms = Math.max(0, Math.round(prevEv.orig_abs_ms + prevEv.orig_dur));
        } else if (events.length > 0) {
          rec.anchor_id = events[0].id;
          rec.anchor_pos = 'before';
          rec.abs_ms = Math.max(0, Math.round(events[0].orig_abs_ms));
        } else {
          rec.anchor_id = '__start__';
          rec.anchor_pos = 'before';
        }
      }
    } else {
      // 默认填隙不顺延：记录全曲绝对坐标与锚点，切换裁剪起止时间时精确跟随原曲位置
      const prefAnc = (pos === 'after_sel' || pos === 'before_sel') ? selEv : null;
      const fullPos = resolveFullSongPosition(inst, targetScoreMs, prefAnc);
      rec.anchor_id = fullPos.anchor_id;
      rec.anchor_pos = pos === 'before_sel' ? 'before' : 'after';
      rec.anchor_offset_ms = fullPos.anchor_offset_ms;
      rec.abs_ms = fullPos.abs_ms;

      // 若前驱音符此前已有手工「空闲」覆盖，自动将该空闲拆分到新音符前后，既尊重前音空闲又不推后后续音符
      let prevIdx = -1;
      for (let i = 0; i < events.length; i++) {
        if (events[i].ms <= targetScoreMs) prevIdx = i;
        else break;
      }
      if (prevIdx >= 0 && events[prevIdx].has_gap_ov) {
        const prevEv = events[prevIdx];
        const nextEv = prevIdx + 1 < events.length ? events[prevIdx + 1] : null;
        const newPrevGap = Math.max(0, Math.round(targetScoreMs - (prevEv.ms + prevEv.dur)));
        mutateNote(inst, prevEv, { gap_ms: newPrevGap }, { schedule: false });
        if (nextEv) {
          rec.gap_ms = Math.max(0, Math.round(nextEv.ms - (targetScoreMs + durMs)));
        }
      }
    }

    state.addedNotes[inst].push(rec);
    state.selectedNotes[inst] = new Set([id]);
    state.selectionAnchor[inst] = id;
    state.pendingJumpNote = { inst, id };
    SV.workbench.scheduleArrange(10);

    const metaItem = getInstMeta(inst).find((m) => m.key === key);
    const nameStr = metaItem ? (inst === 'uke' ? metaItem.main : `${metaItem.main} ${metaItem.sub}`) : key;
    toast(`已添加${getInstLabel(inst)} ${nameStr}${shiftAfter ? '（顺延后续）' : '（填隙不顺延）'}`, 'info', 2200);
  }

  // ---------------- 批量编辑条渲染与执行 ----------------

  function renderBatchKeyButtons(inst) {
    const wrap = $('batch-key-btns');
    const pitchLbl = $('batch-pitch-lbl');
    if (pitchLbl) pitchLbl.textContent = inst === 'uke' ? '统一和弦' : '统一音高';
    if (!wrap) return;
    const meta = getInstMeta(inst);
    wrap.innerHTML = meta.map((item) => {
      const txt = inst === 'uke' ? item.main : item.main;
      const cls = inst === 'uke' ? 'ov-btn uke-key-btn' : 'ov-btn';
      return `<button type="button" class="${cls}" data-batch-key="${item.key}" title="将所有选中项统一改为 ${item.main} (${item.key})">${txt}</button>`;
    }).join('');
  }

  function updateBatchBarUI(inst) {
    const bar = $('note-batch-bar');
    if (!bar) return;
    const selSet = state.selectedNotes[inst];
    const count = selSet.size;
    if (count < 2) {
      bar.style.display = 'none';
      return;
    }
    bar.style.display = 'flex';
    const events = getTrackEvents(inst);
    const selEvs = events.filter((e) => selSet.has(e.id));
    const addedCount = selEvs.filter((e) => e.is_added).length;
    const origEditedCount = selEvs.filter((e) => !e.is_added && e.has_override).length;

    const lbl = $('batch-count-label');
    if (lbl) {
      lbl.textContent = `已选中 ${selEvs.length} 个${getInstLabel(inst)}${addedCount > 0 ? `（含 ${addedCount} 新增）` : ''}`;
    }
    const delBtn = $('btn-batch-delete-added');
    if (delBtn) {
      delBtn.style.display = addedCount > 0 ? 'inline-flex' : 'none';
      delBtn.textContent = `删除新增 (${addedCount})`;
    }
    const resetBtn = $('btn-batch-reset');
    if (resetBtn) {
      resetBtn.disabled = origEditedCount === 0;
    }
  }

  function syncSelectionUI(inst) {
    syncLegacySelectedIdx(inst);
    const listEl = $('note-inspector-list');
    const selSet = state.selectedNotes[inst];
    if (listEl) {
      listEl.querySelectorAll('.note-row[data-note-id]').forEach((row) => {
        const isSel = selSet.has(row.dataset.noteId);
        row.classList.toggle('is-selected', isSel);
        const chk = row.querySelector('.note-chk');
        if (chk) chk.checked = isSel;
      });
    }
    updateBatchBarUI(inst);
    if (state.addNotePanelOpen && getActiveEditInst() === inst) {
      syncAddNoteFormDefaults(true);
    }
    SV.roll.drawRollCanvas();
  }

  // ---------------- 逐音与批量底层修改 ----------------

  function getNoteOverrideObj(inst, noteKey) {
    const raw = (state.overrides[inst] || {})[String(noteKey)];
    if (!raw) return {};
    if (typeof raw === 'string') {
      return raw === 'skip' ? { skip: true } : { key: raw };
    }
    return { ...raw };
  }

  function mutateNote(inst, ev, patch, opts = {}) {
    if (!ev) return;
    if (ev.is_added) {
      const rec = state.addedNotes[inst].find((x) => x.id === ev.id);
      if (!rec) return;
      if (patch.key !== undefined && KEYS.includes(patch.key)) {
        rec.key = patch.key;
      }
      if (patch.skip !== undefined) {
        rec.skip = Boolean(patch.skip);
      }
      if (patch.dur_ms !== undefined && !Number.isNaN(Number(patch.dur_ms))) {
        rec.dur_ms = Math.max(15, Math.min(10000, Math.round(Number(patch.dur_ms))));
      }
      if (patch.gap_ms !== undefined) {
        if (patch.gap_ms === null || patch.gap_ms === '' || Number.isNaN(Number(patch.gap_ms))) {
          rec.gap_ms = null;
        } else {
          rec.gap_ms = Math.max(0, Math.min(10000, Math.round(Number(patch.gap_ms))));
        }
      }
      if (patch.lead_ms !== undefined) {
        if (patch.lead_ms === null || patch.lead_ms === '' || Number.isNaN(Number(patch.lead_ms))) {
          rec.lead_ms = null;
        } else {
          rec.lead_ms = Math.max(0, Math.min(30000, Math.round(Number(patch.lead_ms))));
        }
      }
      if (patch.ms !== undefined && !Number.isNaN(Number(patch.ms))) {
        const targetRelMs = Math.max(0, Math.min(3600000, Math.round(Number(patch.ms))));
        const events = getTrackEvents(inst);
        const prevEv = ev.idx > 0 ? events[ev.idx - 1] : null;
        // 若直接调整新增音符的起始时间且前音已有手工空闲覆盖，同步更新前音空闲使其不冲突
        if (prevEv && prevEv.has_gap_ov) {
          if (targetRelMs >= prevEv.ms + prevEv.dur) {
            mutateNote(inst, prevEv, { gap_ms: Math.round(targetRelMs - (prevEv.ms + prevEv.dur)) }, { schedule: false });
          } else {
            mutateNote(inst, prevEv, { gap_ms: null }, { schedule: false });
          }
        }
        const fullPos = resolveFullSongPosition(inst, targetRelMs, null, new Set([ev.id]));
        rec.abs_ms = fullPos.abs_ms;
        rec.anchor_id = fullPos.anchor_id;
        rec.anchor_offset_ms = fullPos.anchor_offset_ms;
        delete rec.ms;
      }
    } else {
      // 使用全曲稳定 ID (`m_<abs_ms>_<slot>`) 作为覆盖键，切换裁剪区间不串位
      const stableKey = String(ev.id);
      const ov = getNoteOverrideObj(inst, stableKey);
      Object.assign(ov, patch);

      if (!ov.skip) delete ov.skip;
      if (!ov.key || ov.key === ev.orig_key) delete ov.key;
      if (ov.dur_ms === undefined || ov.dur_ms === null || ov.dur_ms === '' || Number.isNaN(Number(ov.dur_ms))) {
        delete ov.dur_ms;
      } else {
        ov.dur_ms = Math.max(15, Math.min(10000, Math.round(Number(ov.dur_ms))));
        if (Math.abs(ov.dur_ms - Math.round(ev.orig_dur)) === 0 && ov.gap_ms === undefined) {
          delete ov.dur_ms;
        }
      }
      if (ov.gap_ms === undefined || ov.gap_ms === null || ov.gap_ms === '' || Number.isNaN(Number(ov.gap_ms))) {
        delete ov.gap_ms;
      } else {
        ov.gap_ms = Math.max(0, Math.min(10000, Math.round(Number(ov.gap_ms))));
      }
      if (ov.lead_ms === undefined || ov.lead_ms === null || ov.lead_ms === '' || Number.isNaN(Number(ov.lead_ms))) {
        delete ov.lead_ms;
      } else {
        ov.lead_ms = Math.max(0, Math.min(30000, Math.round(Number(ov.lead_ms))));
      }

      if (Object.keys(ov).length === 0) {
        delete state.overrides[inst][stableKey];
      } else {
        state.overrides[inst][stableKey] = ov;
      }
    }

    if (opts.schedule !== false) {
      SV.workbench.scheduleArrange(15);
    }
  }

  function deleteAddedNotes(inst, idsToDelete) {
    const delSet = idsToDelete instanceof Set ? idsToDelete : new Set(idsToDelete);
    if (!delSet.size) return 0;
    const events = getTrackEvents(inst);
    const evById = new Map(events.map((e) => [e.id, e]));

    // 若其他保留的新增音符锚定在被删音符上，重新按全曲坐标锚定到附近保留音符避免跳位
    for (const rec of state.addedNotes[inst]) {
      if (!delSet.has(rec.id) && rec.anchor_id && delSet.has(rec.anchor_id)) {
        const curEv = evById.get(rec.id);
        if (curEv) {
          const fullPos = resolveFullSongPosition(inst, curEv.ms, null, new Set([...delSet, rec.id]));
          rec.abs_ms = fullPos.abs_ms;
          rec.anchor_id = fullPos.anchor_id;
          rec.anchor_offset_ms = fullPos.anchor_offset_ms;
          delete rec.ms;
        } else {
          rec.anchor_id = null;
          rec.anchor_offset_ms = null;
        }
      }
    }

    const before = state.addedNotes[inst].length;
    state.addedNotes[inst] = state.addedNotes[inst].filter((x) => !delSet.has(x.id));
    const removed = before - state.addedNotes[inst].length;
    for (const id of delSet) {
      state.selectedNotes[inst].delete(id);
      if (state.selectionAnchor[inst] === id) state.selectionAnchor[inst] = null;
    }
    if (removed > 0) {
      SV.workbench.scheduleArrange(10);
    }
    return removed;
  }

  function applyBatchEdit(action, payload = {}) {
    const inst = getActiveEditInst();
    const selSet = state.selectedNotes[inst];
    const events = getTrackEvents(inst);
    const targets = events.filter((e) => selSet.has(e.id));
    if (!targets.length) return;

    if (action === 'set_key') {
      const k = payload.key;
      if (!KEYS.includes(k)) return;
      for (const ev of targets) {
        mutateNote(inst, ev, { key: k, skip: false }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      const m = getInstMeta(inst).find((x) => x.key === k);
      toast(`已将 ${targets.length} 项统一改为 ${m ? m.main : k}`);
      return;
    }

    if (action === 'shift_deg') {
      const delta = Number(payload.delta) || 0;
      if (!delta) return;
      let changed = 0;
      let clamped = 0;
      for (const ev of targets) {
        const nextDeg = Math.max(1, Math.min(7, ev.deg + delta));
        if (nextDeg !== ev.deg) {
          mutateNote(inst, ev, { key: KEYS[nextDeg - 1], skip: false }, { schedule: false });
          changed += 1;
        } else {
          clamped += 1;
        }
      }
      if (changed > 0) SV.workbench.scheduleArrange(15);
      const dirTxt = delta > 0 ? '升一音' : '降一音';
      toast(`已批量${dirTxt} ${changed} 项${clamped > 0 ? `（${clamped} 项已达边界）` : ''}`);
      return;
    }

    if (action === 'set_dur') {
      const v = Number(payload.value);
      if (Number.isNaN(v)) {
        toast('请输入有效的按住时长（毫秒）', 'warn');
        return;
      }
      const clamped = Math.max(15, Math.min(10000, Math.round(v)));
      for (const ev of targets) {
        mutateNote(inst, ev, { dur_ms: clamped }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      toast(`已将 ${targets.length} 项按住时长统一设为 ${clamped}ms`);
      return;
    }

    if (action === 'delta_dur') {
      const d = Number(payload.value);
      if (Number.isNaN(d) || d === 0) {
        toast('请输入非零的按住时长增减值（如 50 或 -30）', 'warn');
        return;
      }
      for (const ev of targets) {
        const next = Math.max(15, Math.min(10000, Math.round(ev.dur + d)));
        mutateNote(inst, ev, { dur_ms: next }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      toast(`已将 ${targets.length} 项按住时长整体${d > 0 ? `+${d}` : d}ms`);
      return;
    }

    if (action === 'set_gap') {
      const v = Number(payload.value);
      if (Number.isNaN(v)) {
        toast('请输入有效的空闲时长（毫秒）', 'warn');
        return;
      }
      const clamped = Math.max(0, Math.min(10000, Math.round(v)));
      for (const ev of targets) {
        mutateNote(inst, ev, { gap_ms: clamped }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      toast(`已将 ${targets.length} 项空闲时长统一设为 ${clamped}ms`);
      return;
    }

    if (action === 'delta_gap') {
      const d = Number(payload.value);
      if (Number.isNaN(d) || d === 0) {
        toast('请输入非零的空闲时长增减值（如 40 或 -20）', 'warn');
        return;
      }
      for (const ev of targets) {
        const next = Math.max(0, Math.min(10000, Math.round(ev.gap_ms + d)));
        mutateNote(inst, ev, { gap_ms: next }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      toast(`已将 ${targets.length} 项空闲时长整体${d > 0 ? `+${d}` : d}ms`);
      return;
    }

    if (action === 'set_skip') {
      const skipFlag = Boolean(payload.skip);
      for (const ev of targets) {
        mutateNote(inst, ev, { skip: skipFlag }, { schedule: false });
      }
      SV.workbench.scheduleArrange(15);
      toast(skipFlag ? `已批量跳过 ${targets.length} 项` : `已取消跳过 ${targets.length} 项`);
      return;
    }

    if (action === 'reset_orig') {
      let n = 0;
      for (const ev of targets) {
        if (!ev.is_added) {
          const stableKey = String(ev.id);
          if (state.overrides[inst][stableKey]) {
            delete state.overrides[inst][stableKey];
            n += 1;
          }
          if (ev.orig_idx !== null && state.overrides[inst][String(ev.orig_idx)]) {
            delete state.overrides[inst][String(ev.orig_idx)];
            n += 1;
          }
        }
      }
      if (n > 0) {
        SV.workbench.scheduleArrange(15);
        toast(`已恢复 ${n} 个原始音符为默认编排`);
      } else {
        toast('选中项中没有需要恢复的微调记录', 'info', 2000);
      }
      return;
    }

    if (action === 'delete_added') {
      const addedIds = targets.filter((e) => e.is_added).map((e) => e.id);
      const removed = deleteAddedNotes(inst, addedIds);
      if (removed > 0) {
        toast(`已批量删除 ${removed} 个手动新增项`);
      }
    }
  }

  // ---------------- 时间轴与编辑区跳转、连选联动 ----------------

  function ensureNoteVisibleInList(inst, ev) {
    const chk = $('chk-only-issues');
    const isIssue = inst === 'flute'
      ? Boolean(ev.wrap_dir || ev.has_override || ev.skipped || ev.is_added)
      : Boolean(ev.has_override || ev.skipped || ev.is_added);
    if (chk && chk.checked && !isIssue) {
      chk.checked = false;
      return true;
    }
    return false;
  }

  function scrollAndPulseRow(noteId) {
    const listEl = $('note-inspector-list');
    if (!listEl) return;
    const row = listEl.querySelector(`.note-row[data-note-id="${noteId}"]`);
    if (row) {
      row.scrollIntoView({ behavior: 'smooth', block: 'center' });
      row.classList.remove('pulse-jump');
      void row.offsetWidth;
      row.classList.add('pulse-jump');
    }
  }

  function jumpToNoteEditor(noteIdOrIdx, instOpt = 'flute') {
    const inst = instOpt === 'uke' ? 'uke' : 'flute';
    const events = getTrackEvents(inst);
    const ev = typeof noteIdOrIdx === 'number'
      ? events.find((x) => x.idx === noteIdOrIdx)
      : events.find((x) => x.id === String(noteIdOrIdx));
    if (!ev) return;

    state.selectedNotes[inst] = new Set([ev.id]);
    state.selectionAnchor[inst] = ev.id;
    syncLegacySelectedIdx(inst);

    const expandedAll = ensureNoteVisibleInList(inst, ev);
    if (state.inspectorTab !== inst) {
      switchInspectorTab(inst);
    } else {
      renderInspector({ preserveScroll: false });
    }
    SV.roll.ensureRollTimeVisible(ev.ms, 0.4);
    SV.roll.drawRollCanvas();
    scrollAndPulseRow(ev.id);

    if (expandedAll) {
      toast(`已自动展开全部并定位到 #${ev.idx + 1}（${ev.label}）`, 'info', 2200);
    }
  }

  function rangeSelectFromTimeline(instOpt, noteId) {
    const inst = instOpt === 'uke' ? 'uke' : 'flute';
    const events = getTrackEvents(inst);
    const targetIdx = events.findIndex((x) => x.id === noteId);
    if (targetIdx < 0) return;

    const anchorId = state.selectionAnchor[inst];
    const anchorIdx = anchorId ? events.findIndex((x) => x.id === anchorId) : -1;
    if (anchorIdx < 0) {
      state.selectedNotes[inst] = new Set([noteId]);
      state.selectionAnchor[inst] = noteId;
      ensureNoteVisibleInList(inst, events[targetIdx]);
      if (state.inspectorTab !== inst) switchInspectorTab(inst);
      else syncSelectionUI(inst);
      scrollAndPulseRow(noteId);
      toast(`已设为连选起点 #${targetIdx + 1}，按住 Shift 点击另一色块即可连选区间`, 'info', 2600);
      return;
    }

    const lo = Math.min(anchorIdx, targetIdx);
    const hi = Math.max(anchorIdx, targetIdx);
    const nextSet = new Set();
    let expandedAll = false;
    for (let i = lo; i <= hi; i++) {
      nextSet.add(events[i].id);
      if (ensureNoteVisibleInList(inst, events[i])) expandedAll = true;
    }
    state.selectedNotes[inst] = nextSet;
    syncLegacySelectedIdx(inst);

    if (state.inspectorTab !== inst || expandedAll) {
      switchInspectorTab(inst);
    } else {
      syncSelectionUI(inst);
    }
    scrollAndPulseRow(noteId);
    toast(`已连选 #${lo + 1} ~ #${hi + 1}（共 ${nextSet.size} 个${getInstLabel(inst)}），上方可批量编辑`, 'info', 2400);
  }

  function toggleSelectFromTimeline(instOpt, noteId) {
    const inst = instOpt === 'uke' ? 'uke' : 'flute';
    const events = getTrackEvents(inst);
    const ev = events.find((x) => x.id === noteId);
    if (!ev) return;

    const selSet = state.selectedNotes[inst];
    if (selSet.has(noteId)) {
      selSet.delete(noteId);
    } else {
      selSet.add(noteId);
      state.selectionAnchor[inst] = noteId;
    }
    const expandedAll = ensureNoteVisibleInList(inst, ev);
    if (state.inspectorTab !== inst || expandedAll) {
      switchInspectorTab(inst);
    } else {
      syncSelectionUI(inst);
    }
    scrollAndPulseRow(noteId);
  }

  // ---------------- 主渲染函数 ----------------

  function renderInspector(opts = {}) {
    const arr = state.arranged;
    if (!arr) return;
    pruneSelections(arr);

    const s = arr.summary;
    const inst = getActiveEditInst();
    const isUke = inst === 'uke';
    const selSet = state.selectedNotes[inst];

    if (isUke) {
      const uOv = s.uke_override_count || 0;
      const uAdd = s.uke_added_count || 0;
      $('wrap-stats').innerHTML = `
        <span class="tag honey">尤克里里 ${arr.uke.count} 扫</span>
        <span class="tag">${escapeHtml(s.uke_track_desc || '全部轨道综合')}</span>
        ${uOv > 0 ? `<span class="tag sky">微调 ${uOv} 处</span>` : ''}
        ${uAdd > 0 ? `<span class="tag sage">新增 ${uAdd} 扫</span>` : ''}
      `;
      const hasEdits = uOv > 0 || uAdd > 0 || Object.keys(state.overrides.uke || {}).length > 0 || (state.addedNotes.uke || []).length > 0;
      $('btn-reset-overrides').style.display = hasEdits ? 'inline-flex' : 'none';
    } else {
      const fOv = s.flute_override_count ?? s.override_count ?? 0;
      const fAdd = s.flute_added_count || 0;
      $('wrap-stats').innerHTML = `
        <span class="tag sage">笛子 ${arr.flute.count} 音</span>
        <span class="tag ${s.wrap_count > 0 ? 'coral' : 'sage'}">八度折返 ${s.wrap_count} 处</span>
        ${fOv > 0 ? `<span class="tag sky">微调 ${fOv} 处</span>` : ''}
        ${fAdd > 0 ? `<span class="tag sage">新增 ${fAdd} 音</span>` : ''}
      `;
      const hasEdits = fOv > 0 || fAdd > 0 || Object.keys(state.overrides.flute || {}).length > 0 || (state.addedNotes.flute || []).length > 0;
      $('btn-reset-overrides').style.display = hasEdits ? 'inline-flex' : 'none';
    }

    renderBatchKeyButtons(inst);
    updateBatchBarUI(inst);
    renderAddNotePanel();

    // 1. 当前声部逐音微调列表
    const onlyIssues = $('chk-only-issues').checked;
    const listEl = $('note-inspector-list');
    const prevScrollTop = opts.preserveScroll === false ? 0 : listEl.scrollTop;
    const items = getVisibleItems(inst);

    if (!items.length) {
      const instDisabled = (isUke && state.inst === 'flute') || (!isUke && state.inst === 'uke');
      if (instDisabled) {
        listEl.innerHTML = `<div class="empty-hint">当前左侧「目标乐器」已设为「仅${isUke ? '笛子' : '尤克里里'}」模式；如需编辑${isUke ? '尤克里里和弦' : '笛子音符'}，请先在左侧切换目标乐器。</div>`;
      } else if (onlyIssues) {
        listEl.innerHTML = `<div class="empty-hint">🎉 当前片段没有${isUke ? '微调或新增的和弦' : '折返、微调或新增点'}。取消勾选「${isUke ? '仅看微调与新增' : '仅看折返与微调点'}」，或点右上角 <b>＋ 添加${isUke ? '和弦' : '音符'}</b>。</div>`;
      } else {
        listEl.innerHTML = `<div class="empty-hint">当前片段没有${getInstLabel(inst)}，可点击右上角 <b>＋ 添加${isUke ? '和弦' : '音符'}</b> 手动插入。</div>`;
      }
    } else {
      const cap = 1500;
      let startSlice = 0;
      const primaryEv = getPrimarySelectedEv(inst);
      if (items.length > cap && primaryEv) {
        const selPos = items.findIndex((x) => x.id === primaryEv.id);
        if (selPos >= cap) {
          startSlice = Math.max(0, selPos - Math.floor(cap / 2));
        }
      }
      const sliced = items.slice(startSlice, startSlice + cap);
      const speed = arr.playback.speed || 1.0;
      const metaList = getInstMeta(inst);

      listEl.innerHTML = sliced.map((ev) => {
        const sec = (ev.ms / 1000 / speed).toFixed(2);
        const isSel = selSet.has(ev.id);
        const cls = [
          'note-row',
          isUke ? 'is-uke' : '',
          ev.is_added ? 'is-added' : '',
          ev.skipped ? 'is-skipped' : '',
          (!isUke && ev.wrap_dir) ? 'is-wrap' : ((!isUke && ev.action) ? 'is-adj' : ''),
          isSel ? 'is-selected' : '',
        ].filter(Boolean).join(' ');

        const badges = [];
        if (ev.is_added) {
          badges.push(`<span class="tag sage">新增${ev.shift_after ? '·顺延' : '·填隙'}</span>`);
        }
        if (!isUke && ev.wrap_dir === 'down') {
          badges.push(`<span class="tag coral">折返↓ 原音↑+${ev.dp}半音 (${ev.prev_deg}→${ev.deg})</span>`);
        } else if (!isUke && ev.wrap_dir === 'up') {
          badges.push(`<span class="tag coral">折返↑ 原音↓${ev.dp}半音 (${ev.prev_deg}→${ev.deg})</span>`);
        }
        if (ev.has_key_ov) {
          badges.push(`<span class="tag sky">${isUke ? `改和弦→${ev.chord}` : `改键→${ev.deg}`}</span>`);
        }
        if (!ev.is_added && ev.has_dur_ov) {
          badges.push('<span class="tag sky">改按住</span>');
        }
        if (ev.has_gap_ov || ev.has_lead_ov) {
          badges.push('<span class="tag sky">改空闲</span>');
        }
        if (ev.skipped) {
          badges.push('<span class="tag">已跳过</span>');
        }

        const keyBtns = metaList.map((m) => {
          const isCur = !ev.skipped && ev.key === m.key;
          const btnCls = isUke ? 'ov-btn uke-key-btn' : 'ov-btn';
          return `<button type="button" class="${btnCls} ${isCur ? 'active' : ''}" data-note-id="${ev.id}" data-set="${m.key}" title="改为 ${m.main} (${m.key})">${m.main}</button>`;
        }).join('');

        const leadChip = ev.idx === 0
          ? `<label class="ms-chip ${ev.has_lead_ov ? 'is-edited' : ''}" title="首音开始前的空闲/前奏留白时长（毫秒）">
               <span>前空</span>
               <input class="ms-input" type="number" min="0" max="30000" step="10" value="${Math.round(ev.ms)}" data-lead-id="${ev.id}" />
               <span>ms</span>
             </label>`
          : '';

        const freeTimeChip = (ev.is_added && !ev.shift_after)
          ? `<label class="ms-chip" title="微调该新增音符在当前片段中的出现时间（秒）；修改前一音符「空闲」时优先跟随前音空闲，切换裁剪起止时间会自动跟随原曲位置">
               <span>起始</span>
               <input class="ms-input" type="number" min="0" max="3600" step="0.05" value="${sec}" data-time-sec-id="${ev.id}" />
               <span>s</span>
             </label>`
          : '';

        const gapLabel = ev.is_last ? '尾空' : '空闲';
        const gapTitle = ev.is_last
          ? '最后一音结束后的尾部空闲时长（毫秒）'
          : `松开此音后到下一音按下前的空闲时长（默认 ${Math.round(ev.orig_gap_ms)}ms；修改后自动顺延后续音符）`;

        const pitchDisplay = isUke
          ? `${escapeHtml(ev.chord)} <small style="color:var(--text-muted)">(${escapeHtml(ev.key)})</small>`
          : `${escapeHtml(ev.label)} ${ev.note_name ? `<small style="color:var(--text-muted)">(${escapeHtml(ev.note_name)})</small>` : ''}`;

        const tailActionBtn = ev.is_added
          ? `<button type="button" class="ov-btn delete-btn" data-delete-id="${ev.id}" title="删除此手动新增音符">✕</button>`
          : (ev.has_override ? `<button type="button" class="ov-btn reset-btn" data-reset-id="${ev.id}" title="恢复该音符的默认音高与时长">↺</button>` : '');

        return `
          <div class="${cls}" data-note-id="${ev.id}" data-note-idx="${ev.idx}">
            <div class="note-left">
              <input type="checkbox" class="note-chk" data-chk-id="${ev.id}" ${isSel ? 'checked' : ''} title="勾选加入多选批量编辑" />
              <button type="button" class="ov-btn" data-seek-ms="${(ev.ms / speed).toFixed(1)}" title="从此位置附近试听">▶</button>
              <span class="note-idx">#${ev.idx + 1}</span>
              <span class="note-time">${sec}s</span>
              <span class="tag">第${ev.bar}小节</span>
              <span class="note-pitch">${pitchDisplay}</span>
              ${badges.join('')}
            </div>
            <div class="note-controls">
              <div class="note-timing-group">
                ${leadChip}
                ${freeTimeChip}
                <label class="ms-chip ${!ev.is_added && ev.has_dur_ov ? 'is-edited' : ''}" title="按住持续时长（默认 ${Math.round(ev.orig_dur)}ms）">
                  <span>按住</span>
                  <input class="ms-input" type="number" min="15" max="10000" step="10" value="${Math.round(ev.dur)}" data-dur-id="${ev.id}" />
                  <span>ms</span>
                </label>
                <label class="ms-chip ${ev.has_gap_ov ? 'is-edited' : ''}" title="${gapTitle}">
                  <span>${gapLabel}</span>
                  <input class="ms-input" type="number" min="0" max="10000" step="10" value="${Math.round(ev.gap_ms)}" data-gap-id="${ev.id}" />
                  <span>ms</span>
                </label>
              </div>
              <div class="note-override-btns">
                ${keyBtns}
                <button type="button" class="ov-btn skip-btn ${ev.skipped ? 'active' : ''}" data-note-id="${ev.id}" data-set="skip" title="临时静音跳过">跳过</button>
                ${tailActionBtn}
              </div>
            </div>
          </div>
        `;
      }).join('') + (items.length > cap ? `<div class="empty-hint" style="padding:10px;">当前窗口显示 ${sliced.length} / ${items.length} 条，可在时间轴上 Ctrl+点击任意色块直达编辑。</div>` : '');

      if (opts.preserveScroll !== false && prevScrollTop > 0) {
        listEl.scrollTop = prevScrollTop;
      }
    }

    // 新增音符后自动滚入视野并闪烁定位
    if (state.pendingJumpNote && state.pendingJumpNote.inst === inst) {
      const targetId = state.pendingJumpNote.id;
      state.pendingJumpNote = null;
      const targetEv = getTrackEvents(inst).find((x) => x.id === targetId);
      if (targetEv) {
        SV.roll.ensureRollTimeVisible(targetEv.ms, 0.4);
        SV.roll.drawRollCanvas();
        scrollAndPulseRow(targetId);
        if (state.addNotePanelOpen) syncAddNoteFormDefaults(true);
      }
    }

    // 2. 小节简谱对照表
    const tbody = $('bar-preview-tbody');
    if (!arr.bar_preview || !arr.bar_preview.length) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty-hint">暂无小节简谱</td></tr>';
    } else {
      tbody.innerHTML = arr.bar_preview.map((row) => `
        <tr>
          <td><strong>第 ${row.bar} 小节</strong></td>
          <td class="mono">${escapeHtml(row.flute || '—')}</td>
          <td class="mono" style="color:#a6621a; font-weight:600;">${escapeHtml(row.uke || '—')}</td>
        </tr>
      `).join('');
    }
  }

  function commitTimingInput(inputEl) {
    if (!state.arranged) return;
    const inst = getActiveEditInst();
    const events = getTrackEvents(inst);
    const val = Number(inputEl.value);
    if (Number.isNaN(val)) return;

    if (inputEl.dataset.durId) {
      const ev = events.find((x) => x.id === inputEl.dataset.durId);
      if (ev) mutateNote(inst, ev, { dur_ms: val });
    } else if (inputEl.dataset.gapId) {
      const ev = events.find((x) => x.id === inputEl.dataset.gapId);
      if (ev) mutateNote(inst, ev, { gap_ms: val });
    } else if (inputEl.dataset.leadId) {
      const ev = events.find((x) => x.id === inputEl.dataset.leadId);
      if (ev) mutateNote(inst, ev, { lead_ms: val });
    } else if (inputEl.dataset.timeSecId) {
      const ev = events.find((x) => x.id === inputEl.dataset.timeSecId);
      const speed = (state.arranged.playback && state.arranged.playback.speed) || 1.0;
      if (ev) mutateNote(inst, ev, { ms: Math.max(0, Math.round(val * 1000 * speed)) });
    }
  }

  // ---------------- 事件绑定 ----------------

  function bindEvents() {
    document.querySelectorAll('#seg-inspector .seg-btn').forEach((btn) => {
      btn.addEventListener('click', () => switchInspectorTab(btn.dataset.itab));
    });

    $('chk-only-issues').addEventListener('change', () => renderInspector({ preserveScroll: false }));

    $('btn-reset-overrides').addEventListener('click', () => {
      const inst = getActiveEditInst();
      state.overrides[inst] = {};
      state.addedNotes[inst] = [];
      state.selectedNotes[inst].clear();
      state.selectionAnchor[inst] = null;
      syncLegacySelectedIdx(inst);
      SV.workbench.scheduleArrange(10);
      toast(`已恢复全部${getInstLabel(inst)}为默认编排`);
    });

    // 添加音符面板交互
    $('btn-toggle-add-note').addEventListener('click', () => {
      state.addNotePanelOpen = !state.addNotePanelOpen;
      renderAddNotePanel();
    });

    $('btn-cancel-add-note').addEventListener('click', () => {
      state.addNotePanelOpen = false;
      renderAddNotePanel();
    });

    $('btn-confirm-add-note').addEventListener('click', () => confirmAddNote());

    $('add-note-key-btns').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-add-key]');
      if (!btn) return;
      const inst = getActiveEditInst();
      const k = btn.dataset.addKey;
      state.addNoteDraftKey[inst] = k;
      renderAddNoteKeyButtons(inst);
      if (window.StarValleyAudio && typeof window.StarValleyAudio.playInteractive === 'function') {
        window.StarValleyAudio.playInteractive(inst, k);
      }
    });

    $('add-note-pos').addEventListener('change', () => syncAddNoteFormDefaults(true));
    $('chk-add-note-shift').addEventListener('change', () => syncAddNoteFormDefaults(false));
    $('add-note-dur').addEventListener('input', (e) => {
      e.target.dataset.userEdited = '1';
    });
    $('add-note-time-sec').addEventListener('input', () => {
      const posSel = $('add-note-pos');
      if (posSel && posSel.value !== 'custom' && !$('chk-add-note-shift').checked) {
        posSel.value = 'custom';
      }
    });
    $('note-add-panel').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.tagName !== 'BUTTON') {
        e.preventDefault();
        confirmAddNote();
      }
    });

    // 批量编辑条事件
    $('btn-batch-select-all').addEventListener('click', () => {
      const inst = getActiveEditInst();
      const vis = getVisibleItems(inst);
      state.selectedNotes[inst] = new Set(vis.map((x) => x.id));
      if (vis.length) state.selectionAnchor[inst] = vis[0].id;
      syncSelectionUI(inst);
    });

    $('btn-batch-invert').addEventListener('click', () => {
      const inst = getActiveEditInst();
      const vis = getVisibleItems(inst);
      const cur = state.selectedNotes[inst];
      const next = new Set();
      for (const ev of vis) {
        if (!cur.has(ev.id)) next.add(ev.id);
      }
      state.selectedNotes[inst] = next;
      state.selectionAnchor[inst] = next.size > 0 ? Array.from(next)[0] : null;
      syncSelectionUI(inst);
    });

    $('btn-batch-clear').addEventListener('click', () => {
      const inst = getActiveEditInst();
      state.selectedNotes[inst].clear();
      state.selectionAnchor[inst] = null;
      syncSelectionUI(inst);
    });

    $('batch-key-btns').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-batch-key]');
      if (!btn) return;
      applyBatchEdit('set_key', { key: btn.dataset.batchKey });
    });

    $('btn-batch-shift-down').addEventListener('click', () => applyBatchEdit('shift_deg', { delta: -1 }));
    $('btn-batch-shift-up').addEventListener('click', () => applyBatchEdit('shift_deg', { delta: +1 }));
    $('btn-batch-dur-set').addEventListener('click', () => applyBatchEdit('set_dur', { value: $('batch-dur-val').value }));
    $('btn-batch-dur-delta').addEventListener('click', () => applyBatchEdit('delta_dur', { value: $('batch-dur-val').value }));
    $('btn-batch-gap-set').addEventListener('click', () => applyBatchEdit('set_gap', { value: $('batch-gap-val').value }));
    $('btn-batch-gap-delta').addEventListener('click', () => applyBatchEdit('delta_gap', { value: $('batch-gap-val').value }));
    $('batch-dur-val').addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const raw = String(e.target.value || '').trim();
      applyBatchEdit(/^[+-]/.test(raw) ? 'delta_dur' : 'set_dur', { value: raw });
    });
    $('batch-gap-val').addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const raw = String(e.target.value || '').trim();
      applyBatchEdit(/^[+-]/.test(raw) ? 'delta_gap' : 'set_gap', { value: raw });
    });
    $('btn-batch-skip').addEventListener('click', () => applyBatchEdit('set_skip', { skip: true }));
    $('btn-batch-unskip').addEventListener('click', () => applyBatchEdit('set_skip', { skip: false }));
    $('btn-batch-reset').addEventListener('click', () => applyBatchEdit('reset_orig'));
    $('btn-batch-delete-added').addEventListener('click', () => applyBatchEdit('delete_added'));

    // 列表区交互（单选 / Ctrl 加选 / Shift 连选 / 复选框 / 单音微调）
    const noteListEl = $('note-inspector-list');
    noteListEl.addEventListener('mousedown', (e) => {
      // Shift+点击行时阻止浏览器默认拖选文字，保持干净连选体验
      if (e.shiftKey && e.target.closest('.note-row[data-note-id]') && !e.target.closest('input')) {
        e.preventDefault();
      }
    });

    noteListEl.addEventListener('click', (e) => {
      const inst = getActiveEditInst();
      const events = getTrackEvents(inst);

      const chk = e.target.closest('.note-chk[data-chk-id]');
      if (chk) {
        const id = chk.dataset.chkId;
        if (chk.checked) {
          state.selectedNotes[inst].add(id);
          state.selectionAnchor[inst] = id;
        } else {
          state.selectedNotes[inst].delete(id);
        }
        syncSelectionUI(inst);
        return;
      }

      const seekBtn = e.target.closest('[data-seek-ms]');
      if (seekBtn) {
        const ms = Math.max(0, Number(seekBtn.dataset.seekMs) - 350);
        SV.preview.startWorkbenchPreview(ms);
        return;
      }

      const delBtn = e.target.closest('[data-delete-id]');
      if (delBtn) {
        deleteAddedNotes(inst, [delBtn.dataset.deleteId]);
        toast('已删除该手动新增项', 'info', 1800);
        return;
      }

      const resetBtn = e.target.closest('[data-reset-id]');
      if (resetBtn) {
        const ev = events.find((x) => x.id === resetBtn.dataset.resetId);
        if (ev && !ev.is_added) {
          delete state.overrides[inst][String(ev.id)];
          if (ev.orig_idx !== null) delete state.overrides[inst][String(ev.orig_idx)];
          state.selectedNotes[inst] = new Set([ev.id]);
          state.selectionAnchor[inst] = ev.id;
          SV.workbench.scheduleArrange(10);
        }
        return;
      }

      const ovBtn = e.target.closest('[data-set]');
      if (ovBtn) {
        const id = ovBtn.dataset.noteId;
        const val = ovBtn.dataset.set;
        const curEv = events.find((x) => x.id === id);
        if (!curEv) return;
        state.selectedNotes[inst] = new Set([id]);
        state.selectionAnchor[inst] = id;
        if (val === 'skip') {
          mutateNote(inst, curEv, { skip: !curEv.skipped });
        } else {
          mutateNote(inst, curEv, { key: val, skip: false });
        }
        return;
      }

      if (e.target.closest('input')) return;

      const row = e.target.closest('.note-row[data-note-id]');
      if (!row) return;
      const id = row.dataset.noteId;
      const curEv = events.find((x) => x.id === id);
      const selSet = state.selectedNotes[inst];

      if (e.shiftKey) {
        const vis = getVisibleItems(inst);
        const targetPos = vis.findIndex((x) => x.id === id);
        const anchorId = state.selectionAnchor[inst];
        const anchorPos = anchorId ? vis.findIndex((x) => x.id === anchorId) : -1;
        if (targetPos >= 0 && anchorPos >= 0) {
          const lo = Math.min(anchorPos, targetPos);
          const hi = Math.max(anchorPos, targetPos);
          if (!(e.ctrlKey || e.metaKey)) selSet.clear();
          for (let i = lo; i <= hi; i++) {
            selSet.add(vis[i].id);
          }
        } else {
          if (!(e.ctrlKey || e.metaKey)) selSet.clear();
          selSet.add(id);
          state.selectionAnchor[inst] = id;
        }
      } else if (e.ctrlKey || e.metaKey) {
        if (selSet.has(id)) {
          selSet.delete(id);
        } else {
          selSet.add(id);
          state.selectionAnchor[inst] = id;
        }
      } else {
        selSet.clear();
        selSet.add(id);
        state.selectionAnchor[inst] = id;
        if (curEv) SV.roll.ensureRollTimeVisible(curEv.ms, 0.4);
      }

      syncSelectionUI(inst);
    });

    noteListEl.addEventListener('change', (e) => {
      if (e.target && e.target.classList.contains('ms-input')) {
        commitTimingInput(e.target);
      }
    });

    noteListEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target && e.target.classList.contains('ms-input')) {
        e.target.blur();
      }
    });

    // 全局快捷键：Ctrl+A 全选当前可见音符/和弦，Esc 取消多选或关闭添加表单
    window.addEventListener('keydown', (e) => {
      if (state.activeTab !== 'workbench' || !state.arranged) return;
      if (document.querySelector('.modal-backdrop.open')) return;
      const target = e.target;
      const tag = (target && target.tagName || '').toLowerCase();
      const inInput = tag === 'input' || tag === 'textarea' || tag === 'select' || (target && target.isContentEditable);

      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a') {
        if (inInput || state.inspectorTab === 'bars') return;
        const inst = getActiveEditInst();
        const vis = getVisibleItems(inst);
        if (!vis.length) return;
        e.preventDefault();
        state.selectedNotes[inst] = new Set(vis.map((x) => x.id));
        state.selectionAnchor[inst] = vis[0].id;
        syncSelectionUI(inst);
        toast(`已全选 ${vis.length} 个${getInstLabel(inst)}（可批量编辑或按 Esc 取消）`, 'info', 2200);
        return;
      }

      if (e.key === 'Escape' && !inInput) {
        if (state.addNotePanelOpen) {
          state.addNotePanelOpen = false;
          renderAddNotePanel();
          return;
        }
        const inst = getActiveEditInst();
        if (state.selectedNotes[inst].size > 0) {
          state.selectedNotes[inst].clear();
          state.selectionAnchor[inst] = null;
          syncSelectionUI(inst);
        }
      }
    });
  }

  SV.inspector = {
    getActiveEditInst,
    switchInspectorTab,
    jumpToNoteEditor,
    rangeSelectFromTimeline,
    toggleSelectFromTimeline,
    renderAddNotePanel,
    syncAddNoteFormDefaults,
    confirmAddNote,
    applyBatchEdit,
    mutateNote,
    deleteAddedNotes,
    syncSelectionUI,
    renderInspector,
    bindEvents,
  };
})(window.SV);

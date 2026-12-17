/* ==========================================================================
   星布谷地 · 乐坊 — 自定义布局与卡片大小调整（工坊 + 双人合奏）
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, api, escapeHtml, toast } = SV;

  const WB_DEFAULT_COLS = {
    left: ['wb-source', 'wb-slice', 'wb-params'],
    right: ['wb-toolbar', 'wb-roll', 'wb-inspector'],
  };
  const DUET_DEFAULT_ZONES = {
    top: ['duet-conn'],
    stage: ['duet-my', 'duet-peer'],
    middle: ['duet-master'],
    bottom: ['duet-chat', 'duet-log'],
  };

  function makeDefaultUiLayout() {
    return {
      version: 1,
      workbench: {
        leftWidth: 440,
        singleCol: false,
        cols: {
          left: [...WB_DEFAULT_COLS.left],
          right: [...WB_DEFAULT_COLS.right],
        },
        heights: {},
        collapsed: [],
      },
      duet: {
        stageLeftPct: 50,
        bottomLeftPct: 50,
        zones: {
          top: [...DUET_DEFAULT_ZONES.top],
          stage: [...DUET_DEFAULT_ZONES.stage],
          middle: [...DUET_DEFAULT_ZONES.middle],
          bottom: [...DUET_DEFAULT_ZONES.bottom],
        },
        heights: {},
        collapsed: [],
      },
    };
  }

  function normalizeZoneMap(rawMap, defaultMap) {
    const validIds = new Set(Object.values(defaultMap).flat());
    const used = new Set();
    const out = {};
    for (const zName of Object.keys(defaultMap)) {
      const src = rawMap && Array.isArray(rawMap[zName]) ? rawMap[zName] : [];
      out[zName] = [];
      for (const id of src) {
        if (validIds.has(id) && !used.has(id)) {
          out[zName].push(id);
          used.add(id);
        }
      }
    }
    // 补全遗漏的默认卡片，防止升级后卡片丢失
    for (const [zName, ids] of Object.entries(defaultMap)) {
      for (const id of ids) {
        if (!used.has(id)) {
          out[zName].push(id);
          used.add(id);
        }
      }
    }
    return out;
  }

  function normalizeHeights(rawHeights, validIds) {
    const out = {};
    if (!rawHeights || typeof rawHeights !== 'object') return out;
    for (const [id, val] of Object.entries(rawHeights)) {
      if (!validIds.has(id)) continue;
      const n = Math.round(Number(val));
      if (!Number.isNaN(n) && n >= 120 && n <= 960) {
        out[id] = n;
      }
    }
    return out;
  }

  function normalizeCollapsed(rawList, validIds) {
    if (!Array.isArray(rawList)) return [];
    const seen = new Set();
    const out = [];
    for (const id of rawList) {
      if (validIds.has(id) && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
    return out;
  }

  function normalizeUiLayout(raw) {
    const def = makeDefaultUiLayout();
    if (!raw || typeof raw !== 'object') return def;

    const wbValid = new Set(Object.values(WB_DEFAULT_COLS).flat());
    const duetValid = new Set(Object.values(DUET_DEFAULT_ZONES).flat());

    const rWb = raw.workbench && typeof raw.workbench === 'object' ? raw.workbench : {};
    const lw = Math.round(Number(rWb.leftWidth));
    def.workbench.leftWidth = Number.isNaN(lw) ? 440 : Math.max(300, Math.min(680, lw));
    def.workbench.singleCol = Boolean(rWb.singleCol);
    def.workbench.cols = normalizeZoneMap(rWb.cols, WB_DEFAULT_COLS);
    def.workbench.heights = normalizeHeights(rWb.heights, wbValid);
    def.workbench.collapsed = normalizeCollapsed(rWb.collapsed, wbValid);

    const rDuet = raw.duet && typeof raw.duet === 'object' ? raw.duet : {};
    const sp = Math.round(Number(rDuet.stageLeftPct));
    const bp = Math.round(Number(rDuet.bottomLeftPct));
    def.duet.stageLeftPct = Number.isNaN(sp) ? 50 : Math.max(30, Math.min(70, sp));
    def.duet.bottomLeftPct = Number.isNaN(bp) ? 50 : Math.max(30, Math.min(70, bp));
    def.duet.zones = normalizeZoneMap(rDuet.zones, DUET_DEFAULT_ZONES);
    def.duet.heights = normalizeHeights(rDuet.heights, duetValid);
    def.duet.collapsed = normalizeCollapsed(rDuet.collapsed, duetValid);

    return def;
  }

  function getCardPage(cardId) {
    return String(cardId || '').startsWith('duet-') ? 'duet' : 'workbench';
  }

  function getZoneContainer(page, zoneName) {
    return document.querySelector(`.layout-dropzone[data-zone-page="${page}"][data-zone-name="${zoneName}"]`);
  }

  function getPageZoneMap(page) {
    return page === 'duet' ? state.uiLayout.duet.zones : state.uiLayout.workbench.cols;
  }

  function syncLayoutBarForTab() {
    const wbCtrl = $('layout-wb-controls');
    const duetCtrl = $('layout-duet-controls');
    const tip = $('layout-bar-tip');
    if (!wbCtrl || !duetCtrl) return;
    if (state.activeTab === 'workbench') {
      wbCtrl.style.display = 'flex';
      duetCtrl.style.display = 'none';
      if (tip) tip.textContent = '拖拽卡片顶部手柄排序或跨栏，拖动中间分隔条调栏宽，拖动卡片底边调高度';
    } else if (state.activeTab === 'duet') {
      wbCtrl.style.display = 'none';
      duetCtrl.style.display = 'flex';
      if (tip) tip.textContent = '拖拽卡片顶部手柄在合奏台各区域间移动排序，拖动卡片底边调高度';
    } else {
      wbCtrl.style.display = 'none';
      duetCtrl.style.display = 'none';
      if (tip) tip.textContent = '当前在本地曲库，请切回「编排工坊」或「双人合奏」自定义布局与卡片大小';
    }
  }

  function setLayoutEditMode(enabled) {
    state.layoutEditMode = Boolean(enabled);
    document.body.classList.toggle('layout-edit-mode', state.layoutEditMode);
    const pill = $('pill-layout');
    if (pill) {
      pill.classList.toggle('pinned', state.layoutEditMode);
      pill.textContent = state.layoutEditMode ? '📐 布局中' : '📐 布局';
    }
    if (state.layoutEditMode && state.activeTab === 'library') {
      SV.nav.switchTab('workbench');
    } else {
      syncLayoutBarForTab();
    }
    if (state.activeTab === 'workbench') {
      requestAnimationFrame(SV.roll.drawRollCanvas);
    }
  }

  async function persistUiLayout(silent = true) {
    if (!state.uiLayout || !api() || typeof api().save_ui_layout !== 'function') return;
    const res = await api().save_ui_layout(state.uiLayout);
    if (!silent) {
      if (res && res.ok) toast('✅ 自定义布局与卡片大小已保存！');
      else toast(res ? res.error : '保存布局失败', 'error');
    }
  }

  function applyUiLayout() {
    if (!state.uiLayout) return;
    const wb = state.uiLayout.workbench;
    const duet = state.uiLayout.duet;

    // 1. 编排工坊栏宽、单双栏与卡片归属
    const wbGrid = $('wb-grid');
    if (wbGrid) {
      wbGrid.style.setProperty('--wb-left-w', `${wb.leftWidth}px`);
      wbGrid.classList.toggle('single-col', Boolean(wb.singleCol));
    }
    for (const [zName, ids] of Object.entries(wb.cols)) {
      const zone = getZoneContainer('workbench', zName);
      if (!zone) continue;
      for (const id of ids) {
        const card = document.querySelector(`.layout-card[data-card-id="${id}"]`);
        if (card) zone.appendChild(card);
      }
      zone.classList.toggle('zone-empty', ids.length === 0);
    }

    // 2. 双人合奏比例与卡片归属
    const stageZone = $('duet-zone-stage');
    const bottomZone = $('duet-zone-bottom');
    if (stageZone) stageZone.style.setProperty('--duet-stage-left', `${duet.stageLeftPct}%`);
    if (bottomZone) bottomZone.style.setProperty('--duet-bottom-left', `${duet.bottomLeftPct}%`);
    for (const [zName, ids] of Object.entries(duet.zones)) {
      const zone = getZoneContainer('duet', zName);
      if (!zone) continue;
      for (const id of ids) {
        const card = document.querySelector(`.layout-card[data-card-id="${id}"]`);
        if (card) zone.appendChild(card);
      }
      zone.classList.toggle('zone-empty', ids.length === 0);
      if (zName === 'stage' || zName === 'bottom') {
        zone.classList.toggle('single-item', ids.length <= 1);
      }
    }

    // 3. 应用各卡片自定义高度与折叠状态
    document.querySelectorAll('.layout-card[data-card-id]').forEach((card) => {
      const id = card.dataset.cardId;
      const page = getCardPage(id);
      const cfg = state.uiLayout[page];
      const h = cfg.heights[id];
      const isCollapsed = cfg.collapsed.includes(id);

      card.classList.toggle('is-collapsed', isCollapsed);
      if (h && !isCollapsed) {
        card.style.height = `${h}px`;
        card.classList.add('has-custom-height');
      } else {
        card.style.height = '';
        card.classList.remove('has-custom-height');
      }

      const resetBtn = card.querySelector('[data-card-act="reset-h"]');
      if (resetBtn) resetBtn.style.display = h ? 'inline-block' : 'none';

      const collapseBtn = card.querySelector('[data-card-act="collapse"]');
      if (collapseBtn) collapseBtn.textContent = isCollapsed ? '▾ 展开' : '▴ 折叠';

      const sizeLbl = card.querySelector('.resize-size-label');
      if (sizeLbl) sizeLbl.textContent = h ? `${h}px` : '拖动调高';
    });

    // 4. 同步工具条滑块与按钮状态
    if ($('range-wb-left-w')) $('range-wb-left-w').value = String(wb.leftWidth);
    if ($('val-wb-left-w')) $('val-wb-left-w').textContent = `${wb.leftWidth}px`;
    if ($('btn-wb-toggle-col')) {
      $('btn-wb-toggle-col').textContent = wb.singleCol ? '▥ 恢复双栏' : '▤ 切换单栏';
    }
    if ($('range-duet-stage-pct')) $('range-duet-stage-pct').value = String(duet.stageLeftPct);
    if ($('val-duet-stage-pct')) $('val-duet-stage-pct').textContent = `${duet.stageLeftPct}%`;
    if ($('range-duet-bottom-pct')) $('range-duet-bottom-pct').value = String(duet.bottomLeftPct);
    if ($('val-duet-bottom-pct')) $('val-duet-bottom-pct').textContent = `${duet.bottomLeftPct}%`;

    syncLayoutBarForTab();
    if (state.activeTab === 'workbench') {
      requestAnimationFrame(SV.roll.drawRollCanvas);
    }
  }

  function moveCardInLayout(cardId, targetZone, targetIdx = null) {
    const page = getCardPage(cardId);
    const map = getPageZoneMap(page);
    if (!map[targetZone]) return;
    for (const ids of Object.values(map)) {
      const idx = ids.indexOf(cardId);
      if (idx >= 0) ids.splice(idx, 1);
    }
    const list = map[targetZone];
    if (targetIdx === null || targetIdx < 0 || targetIdx > list.length) {
      list.push(cardId);
    } else {
      list.splice(targetIdx, 0, cardId);
    }
    applyUiLayout();
    persistUiLayout(true);
  }

  function shiftCardOrder(cardId, delta) {
    const page = getCardPage(cardId);
    const map = getPageZoneMap(page);
    const zoneNames = Object.keys(map);
    for (let zi = 0; zi < zoneNames.length; zi++) {
      const list = map[zoneNames[zi]];
      const idx = list.indexOf(cardId);
      if (idx < 0) continue;
      const next = idx + delta;
      if (next >= 0 && next < list.length) {
        [list[idx], list[next]] = [list[next], list[idx]];
      } else if (delta < 0 && zi > 0) {
        list.splice(idx, 1);
        map[zoneNames[zi - 1]].push(cardId);
      } else if (delta > 0 && zi + 1 < zoneNames.length) {
        list.splice(idx, 1);
        map[zoneNames[zi + 1]].unshift(cardId);
      }
      applyUiLayout();
      persistUiLayout(true);
      return;
    }
  }

  function swapCardColumn(cardId) {
    const page = getCardPage(cardId);
    if (page !== 'workbench') return;
    const cols = state.uiLayout.workbench.cols;
    const inLeft = cols.left.includes(cardId);
    moveCardInLayout(cardId, inLeft ? 'right' : 'left');
  }

  function clearDropIndicators() {
    document.querySelectorAll('.layout-dropzone.drag-over').forEach((z) => z.classList.remove('drag-over'));
    document.querySelectorAll('.layout-card.drop-before, .layout-card.drop-after').forEach((c) => {
      c.classList.remove('drop-before', 'drop-after');
    });
  }

  function initLayoutCustomization() {
    // 1. 给每张可定制卡片注入顶部拖拽条与底部调高条
    document.querySelectorAll('.layout-card[data-card-id]').forEach((card) => {
      const id = card.dataset.cardId;
      const page = getCardPage(id);
      const title = card.dataset.cardTitle || id;

      const bar = document.createElement('div');
      bar.className = 'card-layout-bar';
      bar.innerHTML = `
        <div class="card-drag-label">
          <span class="card-drag-grip" aria-hidden="true">⠿</span>
          <span>${escapeHtml(title)}</span>
        </div>
        <div class="card-layout-actions">
          <button type="button" class="card-mini-btn edit-only-btn" data-card-act="up" title="上移卡片">↑</button>
          <button type="button" class="card-mini-btn edit-only-btn" data-card-act="down" title="下移卡片">↓</button>
          ${page === 'workbench' ? '<button type="button" class="card-mini-btn edit-only-btn" data-card-act="swap-col" title="移到另一栏">⇄</button>' : ''}
          <button type="button" class="card-mini-btn edit-only-btn" data-card-act="reset-h" title="恢复此卡片默认高度" style="display:none;">↺高</button>
          <button type="button" class="card-mini-btn" data-card-act="collapse" title="折叠或展开此卡片">▴ 折叠</button>
        </div>
      `;
      card.insertBefore(bar, card.firstChild);

      const resizer = document.createElement('div');
      resizer.className = 'card-resize-handle';
      resizer.title = '按住上下拖动调整此卡片高度';
      resizer.innerHTML = '<span class="resize-size-label">拖动调高</span>';
      card.appendChild(resizer);

      // 顶部小按钮事件
      bar.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-card-act]');
        if (!btn) return;
        e.stopPropagation();
        const act = btn.dataset.cardAct;
        const cfg = state.uiLayout[page];
        if (act === 'up') {
          shiftCardOrder(id, -1);
        } else if (act === 'down') {
          shiftCardOrder(id, 1);
        } else if (act === 'swap-col') {
          swapCardColumn(id);
        } else if (act === 'reset-h') {
          delete cfg.heights[id];
          applyUiLayout();
          persistUiLayout(true);
        } else if (act === 'collapse') {
          const idx = cfg.collapsed.indexOf(id);
          if (idx >= 0) cfg.collapsed.splice(idx, 1);
          else cfg.collapsed.push(id);
          applyUiLayout();
          persistUiLayout(true);
        }
      });

      // 仅在编辑模式按住顶部手柄时开启 HTML5 拖拽，避免影响表单输入
      bar.addEventListener('mousedown', (e) => {
        if (!state.layoutEditMode || e.target.closest('button')) return;
        card.draggable = true;
      });
      bar.addEventListener('mouseup', () => {
        card.draggable = false;
      });

      card.addEventListener('dragstart', (e) => {
        if (!state.layoutEditMode) {
          e.preventDefault();
          return;
        }
        state.dragCardId = id;
        state.dragCardPage = page;
        card.classList.add('is-dragging');
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', id);
        }
      });

      card.addEventListener('dragend', () => {
        card.draggable = false;
        card.classList.remove('is-dragging');
        state.dragCardId = null;
        state.dragCardPage = null;
        clearDropIndicators();
      });

      // 底部高度拖拽调节
      resizer.addEventListener('pointerdown', (e) => {
        if (!state.layoutEditMode) return;
        e.preventDefault();
        resizer.setPointerCapture(e.pointerId);
        const startY = e.clientY;
        const startH = card.getBoundingClientRect().height;
        card.classList.add('is-resizing');
        const cfg = state.uiLayout[page];
        // 若当前折叠，拉高时自动展开
        const cIdx = cfg.collapsed.indexOf(id);
        if (cIdx >= 0) {
          cfg.collapsed.splice(cIdx, 1);
          card.classList.remove('is-collapsed');
        }
        const sizeLbl = resizer.querySelector('.resize-size-label');

        const onMove = (ev) => {
          const nextH = Math.max(120, Math.min(960, Math.round(startH + (ev.clientY - startY))));
          card.style.height = `${nextH}px`;
          card.classList.add('has-custom-height');
          cfg.heights[id] = nextH;
          if (sizeLbl) sizeLbl.textContent = `${nextH}px`;
          if (id === 'wb-roll') requestAnimationFrame(SV.roll.drawRollCanvas);
        };
        const onUp = () => {
          card.classList.remove('is-resizing');
          resizer.removeEventListener('pointermove', onMove);
          resizer.removeEventListener('pointerup', onUp);
          resizer.removeEventListener('pointercancel', onUp);
          applyUiLayout();
          persistUiLayout(true);
        };
        resizer.addEventListener('pointermove', onMove);
        resizer.addEventListener('pointerup', onUp);
        resizer.addEventListener('pointercancel', onUp);
      });
    });

    // 2. 放置区拖拽接收
    document.querySelectorAll('.layout-dropzone').forEach((zone) => {
      const zPage = zone.dataset.zonePage;
      const zName = zone.dataset.zoneName;

      const isHorizontalZone = zPage === 'duet' && (zName === 'stage' || zName === 'bottom');
      const findInsertInfo = (clientX, clientY) => {
        const cards = Array.from(zone.querySelectorAll(':scope > .layout-card[data-card-id]'))
          .filter((c) => c.dataset.cardId !== state.dragCardId);
        for (let i = 0; i < cards.length; i++) {
          const r = cards[i].getBoundingClientRect();
          const before = isHorizontalZone
            ? (clientX < r.left + r.width / 2 && clientY <= r.bottom + 24)
            : (clientY < r.top + r.height / 2);
          if (before) {
            return { idx: i, card: cards[i], pos: 'before' };
          }
        }
        return {
          idx: cards.length,
          card: cards.length ? cards[cards.length - 1] : null,
          pos: 'after',
        };
      };

      zone.addEventListener('dragover', (e) => {
        if (!state.layoutEditMode || !state.dragCardId || state.dragCardPage !== zPage) return;
        e.preventDefault();
        if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
        clearDropIndicators();
        zone.classList.add('drag-over');
        const info = findInsertInfo(e.clientX, e.clientY);
        if (info.card) {
          info.card.classList.add(info.pos === 'before' ? 'drop-before' : 'drop-after');
        }
      });

      zone.addEventListener('dragleave', (e) => {
        if (!zone.contains(e.relatedTarget)) {
          zone.classList.remove('drag-over');
        }
      });

      zone.addEventListener('drop', (e) => {
        if (!state.layoutEditMode || !state.dragCardId || state.dragCardPage !== zPage) return;
        e.preventDefault();
        const info = findInsertInfo(e.clientX, e.clientY);
        const movingId = state.dragCardId;
        clearDropIndicators();
        moveCardInLayout(movingId, zName, info.idx);
      });
    });

    // 3. 编排工坊左右栏分隔条拖拽（常态悬停和编辑模式均可丝滑拖动）
    const splitter = $('wb-col-splitter');
    if (splitter) {
      splitter.addEventListener('pointerdown', (e) => {
        if (state.uiLayout && state.uiLayout.workbench.singleCol) return;
        e.preventDefault();
        splitter.setPointerCapture(e.pointerId);
        splitter.classList.add('dragging');
        const startX = e.clientX;
        const startW = state.uiLayout.workbench.leftWidth;

        const onMove = (ev) => {
          const nextW = Math.max(300, Math.min(680, Math.round(startW + (ev.clientX - startX))));
          state.uiLayout.workbench.leftWidth = nextW;
          $('wb-grid').style.setProperty('--wb-left-w', `${nextW}px`);
          if ($('range-wb-left-w')) $('range-wb-left-w').value = String(nextW);
          if ($('val-wb-left-w')) $('val-wb-left-w').textContent = `${nextW}px`;
          requestAnimationFrame(SV.roll.drawRollCanvas);
        };
        const onUp = () => {
          splitter.classList.remove('dragging');
          splitter.removeEventListener('pointermove', onMove);
          splitter.removeEventListener('pointerup', onUp);
          splitter.removeEventListener('pointercancel', onUp);
          persistUiLayout(true);
        };
        splitter.addEventListener('pointermove', onMove);
        splitter.addEventListener('pointerup', onUp);
        splitter.addEventListener('pointercancel', onUp);
      });
    }

    // 4. 顶部「📐 布局」开关与工具条控件
    $('pill-layout').addEventListener('click', () => {
      setLayoutEditMode(!state.layoutEditMode);
    });

    $('range-wb-left-w').addEventListener('input', (e) => {
      const w = Math.max(300, Math.min(680, Math.round(Number(e.target.value) || 440)));
      state.uiLayout.workbench.leftWidth = w;
      $('wb-grid').style.setProperty('--wb-left-w', `${w}px`);
      $('val-wb-left-w').textContent = `${w}px`;
      requestAnimationFrame(SV.roll.drawRollCanvas);
    });
    $('range-wb-left-w').addEventListener('change', () => persistUiLayout(true));

    $('btn-wb-swap-cols').addEventListener('click', () => {
      const c = state.uiLayout.workbench.cols;
      const tmp = c.left;
      c.left = c.right;
      c.right = tmp;
      applyUiLayout();
      persistUiLayout(true);
    });

    $('btn-wb-toggle-col').addEventListener('click', () => {
      state.uiLayout.workbench.singleCol = !state.uiLayout.workbench.singleCol;
      applyUiLayout();
      persistUiLayout(true);
    });

    $('range-duet-stage-pct').addEventListener('input', (e) => {
      const p = Math.max(30, Math.min(70, Math.round(Number(e.target.value) || 50)));
      state.uiLayout.duet.stageLeftPct = p;
      $('duet-zone-stage').style.setProperty('--duet-stage-left', `${p}%`);
      $('val-duet-stage-pct').textContent = `${p}%`;
    });
    $('range-duet-stage-pct').addEventListener('change', () => persistUiLayout(true));

    $('range-duet-bottom-pct').addEventListener('input', (e) => {
      const p = Math.max(30, Math.min(70, Math.round(Number(e.target.value) || 50)));
      state.uiLayout.duet.bottomLeftPct = p;
      $('duet-zone-bottom').style.setProperty('--duet-bottom-left', `${p}%`);
      $('val-duet-bottom-pct').textContent = `${p}%`;
    });
    $('range-duet-bottom-pct').addEventListener('change', () => persistUiLayout(true));

    $('btn-layout-save').addEventListener('click', async () => {
      await persistUiLayout(false);
      setLayoutEditMode(false);
    });

    $('btn-layout-reset').addEventListener('click', async () => {
      const scope = state.activeTab === 'duet' ? 'duet' : (state.activeTab === 'workbench' ? 'workbench' : 'all');
      const fresh = makeDefaultUiLayout();
      if (scope === 'workbench') {
        state.uiLayout.workbench = fresh.workbench;
      } else if (scope === 'duet') {
        state.uiLayout.duet = fresh.duet;
      } else {
        state.uiLayout = fresh;
      }
      applyUiLayout();
      await api().reset_ui_layout(scope);
      const label = scope === 'duet' ? '双人合奏' : (scope === 'workbench' ? '编排工坊' : '全部页面');
      toast(`已恢复「${label}」默认布局与卡片大小`);
    });
  }

  SV.layout = {
    makeDefaultUiLayout,
    normalizeUiLayout,
    syncLayoutBarForTab,
    setLayoutEditMode,
    persistUiLayout,
    applyUiLayout,
    moveCardInLayout,
    shiftCardOrder,
    swapCardColumn,
    initLayoutCustomization,
  };
})(window.SV);

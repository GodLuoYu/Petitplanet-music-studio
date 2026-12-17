/* ==========================================================================
   星布谷地 · 乐坊 — 双人合奏同步、状态轮询、IP 脱敏与聊天日志
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, state, api, escapeHtml, fmtTimeMs, toast, copyText } = SV;

  function maskIp(ip) {
    const s = String(ip || '').trim();
    if (!s) return '';
    return s.replace(/\d/g, '•');
  }

  function applyIpMaskUI() {
    const show = Boolean(state.showIps);
    const peerInput = $('sync-peer');
    if (peerInput) {
      peerInput.type = show ? 'text' : 'password';
    }
    const btn = $('btn-toggle-ip-mask');
    if (btn) {
      btn.textContent = show ? '🙈 隐藏 IP' : '👁 显示 IP';
      btn.classList.toggle('btn-soft-sage', show);
    }
    renderLocalIps(state.sync ? state.sync.local_ips : null, true);
  }

  function renderLocalIps(ipsRaw, force = false) {
    const ipWrap = $('local-ip-list');
    if (!ipWrap) return;
    const ips = ipsRaw && ipsRaw.length ? ipsRaw : ['127.0.0.1'];
    const sig = `${state.showIps ? '1' : '0'}|${ips.join(',')}`;
    if (!force && ipWrap.dataset.sig === sig) return;
    ipWrap.dataset.sig = sig;
    ipWrap.innerHTML = ips.map((ip) => {
      const isZT = ip.startsWith('192.168.192.');
      const displayIp = state.showIps ? escapeHtml(ip) : escapeHtml(maskIp(ip));
      const tip = state.showIps ? '点击复制本机 IP' : '已打码隐藏，点击仍可复制真实 IP';
      return `<span class="ip-chip ${isZT ? 'zerotier' : ''}" data-copy="${escapeHtml(ip)}" title="${tip}">${displayIp}${isZT ? ' · ZeroTier' : ''}</span>`;
    }).join('');
  }

  function updatePushButtons() {
    const arr = state.arranged;
    const hasFlute = Boolean(arr && arr.flute && arr.flute.count > 0);
    const hasUke = Boolean(arr && arr.uke && arr.uke.count > 0);
    const hasBound = Boolean(state.sync && state.sync.action_type === 'score');
    $('btn-push-uke').disabled = !hasUke;
    $('btn-push-flute').disabled = !hasFlute;
    $('btn-push-bound').disabled = !hasBound;
  }

  function renderSyncSnapshot(sync) {
    if (!sync) return;
    state.sync = sync;

    // 顶部好友连接徽章
    const ps = sync.peer_status || {};
    const pPill = $('pill-peer');
    const pDot = $('pill-peer-dot');
    const pText = $('pill-peer-text');
    if (ps.online) {
      pPill.className = 'status-pill ok clickable';
      pDot.className = 'dot green';
      pText.textContent = `${ps.name || '好友'} · ${ps.rtt_ms ?? '?'}ms`;
      $('duet-rtt-badge').className = 'tag sage';
      $('duet-rtt-badge').textContent = `在线 · RTT ${ps.rtt_ms ?? '?'}ms（单程补偿约 ${((ps.rtt_ms || 0) / 2).toFixed(1)}ms）`;
    } else {
      pPill.className = 'status-pill clickable';
      pDot.className = 'dot';
      pText.textContent = sync.peer ? '未连好友' : '未设好友 IP';
      $('duet-rtt-badge').className = 'tag';
      $('duet-rtt-badge').textContent = ps.error ? `离线 (${ps.error.slice(0, 26)})` : '尚未测速连接';
    }

    // 本机 IP 芯片
    renderLocalIps(sync.local_ips, false);

    // 我方演出席
    $('my-action-title').textContent = sync.action_summary || '尚未绑定乐谱或脚本';
    const myMeta = $('my-action-meta');
    if (sync.score_meta) {
      const m = sync.score_meta;
      const instTag = m.instrument === 'uke'
        ? '<span class="tag honey">🎸 尤克里里</span>'
        : '<span class="tag sage">🪈 笛子</span>';
      const srcTag = m.source === 'pushed'
        ? `<span class="tag sky">📨 来自好友 ${escapeHtml(m.sender || '')}</span>`
        : m.source === 'workbench'
          ? '<span class="tag">🎼 来自编排工坊</span>'
          : '<span class="tag">📜 本地脚本</span>';
      myMeta.innerHTML = `
        ${instTag}
        ${srcTag}
        <span class="tag">${m.note_count} 音 · ${m.duration_sec}s</span>
        ${m.lead_sec >= 0.1 ? `<span class="tag">前奏留白 +${m.lead_sec}s</span>` : ''}
      `;
    } else {
      myMeta.innerHTML = sync.action_type === 'script'
        ? '<span class="tag">📂 外部脚本</span>'
        : '<span class="tag">请在工坊点「载入合奏台」或等待好友一键推谱</span>';
    }

    const rBtn = $('btn-toggle-ready');
    if (sync.ready) {
      rBtn.textContent = '✓ 已就绪（点击取消）';
      rBtn.className = 'btn btn-sm btn-primary';
    } else {
      rBtn.textContent = '○ 点击标记就绪';
      rBtn.className = 'btn btn-sm btn-soft-sage';
    }

    // 好友演出席
    $('peer-name-label').textContent = ps.online ? `（${ps.name}）` : '（未连接）';
    const prPill = $('peer-ready-pill');
    if (ps.online && ps.ready) {
      prPill.className = 'tag sage';
      prPill.textContent = '✓ 好友已就绪';
    } else if (ps.online) {
      prPill.className = 'tag honey';
      prPill.textContent = '在线 · 准备中';
    } else {
      prPill.className = 'tag';
      prPill.textContent = '未连接';
    }

    $('peer-action-title').textContent = ps.online
      ? (ps.action_summary || '好友尚未绑定乐谱')
      : '点击上方「测速连接」同步好友状态';
    const pmWrap = $('peer-action-meta');
    if (ps.online && ps.score_meta) {
      const m = ps.score_meta;
      pmWrap.innerHTML = `
        <span class="tag ${m.instrument === 'uke' ? 'honey' : 'sage'}">${m.instrument === 'uke' ? '🎸 尤克里里' : '🪈 笛子'}</span>
        <span class="tag">${m.note_count} 音 · ${m.duration_sec}s</span>
        ${m.lead_sec >= 0.1 ? `<span class="tag">前奏留白 +${m.lead_sec}s</span>` : ''}
      `;
    } else if (ps.online) {
      pmWrap.innerHTML = `<span class="tag">状态：${escapeHtml(ps.playback_state || 'idle')}</span>`;
    } else {
      pmWrap.innerHTML = '<span class="tag">可直接使用下方按钮一键推送声部</span>';
    }

    updatePushButtons();

    // 实时倒计时与演奏横幅 + 底部 7 键实时联动
    const pb = sync.playback || {};
    const banner = $('duet-live-banner');
    if (pb.state === 'countdown') {
      banner.classList.add('show');
      $('live-big-num').textContent = `${pb.countdown_rem.toFixed(1)}s`;
      $('live-banner-title').textContent = `倒计时中：${pb.label}（请迅速切换到游戏窗口！按 F8 取消）`;
      $('live-progress-fill').style.width = `${Math.max(5, Math.min(100, (1 - pb.countdown_rem / 3.5) * 100))}%`;
    } else if (pb.state === 'playing') {
      banner.classList.add('show');
      $('live-big-num').textContent = fmtTimeMs(pb.elapsed_ms);
      $('live-banner-title').textContent = `正在自动演奏：${pb.label}${pb.dry_run ? ' [演练模式]' : ''}（按 F8 随时急停）`;
      const pct = pb.total_ms > 0 ? Math.min(100, (pb.elapsed_ms / pb.total_ms) * 100) : 50;
      $('live-progress-fill').style.width = `${pct}%`;
    } else {
      banner.classList.remove('show');
    }

    // 真实演奏期间自动停止网页试听，并自动切换圆盘乐器与点亮按键
    if ((pb.state === 'countdown' || pb.state === 'playing') && (state.previewPlaying || state.previewPaused)) {
      SV.preview.stopAudioPreview();
    }
    const isPlayingLive = pb.state === 'playing';
    if (isPlayingLive) {
      if (pb.instrument === 'uke' || pb.instrument === 'flute') {
        SV.dock.setDockInst(pb.instrument);
      }
      state.liveKeys = new Set(pb.active_keys || []);
      SV.dock.syncMedallionHighlights();
      if (state.activeTab === 'workbench' && state.arrangedKey && pb.score_key === state.arrangedKey) {
        SV.roll.drawRollCanvas();
      }
    } else {
      if (state.liveKeys.size > 0) {
        state.liveKeys.clear();
        SV.dock.syncMedallionHighlights();
      }
      if (state.wasLivePlaying && state.activeTab === 'workbench') {
        SV.roll.drawRollCanvas();
      }
    }
    state.wasLivePlaying = isPlayingLive;

    SV.dock.updateDockTransport();
  }

  function appendLog(time, level, text) {
    state.logs.push({ time, level, text });
    if (state.logs.length > 150) state.logs.shift();
    const el = $('log-stream');
    const row = document.createElement('div');
    row.className = `log-line ${level || 'info'}`;
    row.innerHTML = `<span class="log-time">[${escapeHtml(time)}]</span><span>${escapeHtml(text)}</span>`;
    el.appendChild(row);
    el.scrollTop = el.scrollHeight;
  }

  function renderChats(chats) {
    const el = $('chat-stream');
    if (!chats || !chats.length) {
      el.innerHTML = '<div class="empty-hint" style="padding:20px;">连上好友后可在此快捷沟通</div>';
      return;
    }
    el.innerHTML = chats.map((c) => `
      <div class="chat-bubble ${c.self ? 'self' : ''}">
        <div class="chat-meta">${escapeHtml(c.sender)} · ${escapeHtml(c.time)}</div>
        <div>${escapeHtml(c.msg)}</div>
      </div>
    `).join('');
    el.scrollTop = el.scrollHeight;
  }

  async function pollOnce() {
    try {
      const res = await api().poll_state(state.lastSeq);
      if (res && res.ok) {
        state.lastSeq = res.seq;
        renderSyncSnapshot(res.sync);

        let chatUpdated = false;
        for (const ev of res.events || []) {
          if (ev.kind === 'log') {
            appendLog(ev.time, ev.payload.level, ev.payload.text);
          } else if (ev.kind === 'chat') {
            chatUpdated = true;
            if (!ev.payload.self) {
              toast(`💬 ${ev.payload.sender}：${ev.payload.msg}`);
              if (state.activeTab !== 'duet') {
                state.unreadDuet++;
                SV.nav.renderUnreadBadge();
              }
            }
          } else if (ev.kind === 'score_pushed') {
            const p = ev.payload;
            SV.preview.stopDuetPreviewIfActive();
            const instCn = p.instrument === 'uke' ? '尤克里里' : '笛子';
            toast(`📨 收到好友「${p.from}」推送的乐谱：《${p.title}》（${instCn} · ${p.note_count} 音），已自动绑定！`, 'info', 5200);
            if (!$('sync-peer').value.trim() && p.from_ip) {
              $('sync-peer').value = p.from_ip;
            }
            if (state.activeTab !== 'duet') {
              state.unreadDuet++;
              SV.nav.renderUnreadBadge();
            }
          }
        }
        if (chatUpdated) {
          renderChats(res.sync.chats);
        }
      }
    } catch (_) {
      // 忽略关闭窗口瞬间轮询报错
    } finally {
      const busy = state.sync && state.sync.playback && state.sync.playback.state !== 'idle';
      state.pollTimer = setTimeout(pollOnce, busy ? 75 : 220);
    }
  }

  async function saveSyncConfig(silent = false) {
    const res = await api().update_sync_settings(
      $('sync-name').value.trim(),
      $('sync-peer').value.trim(),
      Number($('sync-port').value) || 18765,
      $('chk-f8-both').checked
    );
    if (res && res.ok) {
      renderSyncSnapshot(res.sync);
      if (!silent) toast('联机配置已保存');
    } else {
      toast(res ? res.error : '保存失败', 'error');
    }
  }

  async function doPingPeer(silent = false) {
    await saveSyncConfig(true);
    const res = await api().ping_peer(silent);
    if (res && res.ok) {
      if (!silent) toast(`已连上 ${res.peer_status.name}（RTT ${res.peer_status.rtt_ms}ms）`);
    } else if (!silent) {
      toast(res ? res.error : '连接好友失败', 'error');
    }
  }

  async function pushScore(scorePayload) {
    await saveSyncConfig(true);
    const res = await api().push_score_to_peer(scorePayload);
    if (res && res.ok) {
      renderSyncSnapshot(res.sync);
      toast(`📤 已推送《${scorePayload.title}》给好友，对方已自动绑定！`);
    } else {
      toast(res ? res.error : '推送失败，请确认好友已打开乐坊并连通网络', 'error');
    }
  }

  function bindEvents() {
    $('btn-toggle-ip-mask').addEventListener('click', () => {
      state.showIps = !state.showIps;
      applyIpMaskUI();
    });

    $('local-ip-list').addEventListener('click', (e) => {
      const chip = e.target.closest('[data-copy]');
      if (chip) {
        const ip = chip.dataset.copy;
        copyText(ip, state.showIps ? `已复制：${ip}` : '已复制本机 IP（当前已打码隐藏）');
      }
    });

    $('btn-save-sync').addEventListener('click', () => saveSyncConfig(false));
    $('btn-ping-peer').addEventListener('click', () => doPingPeer(false));
    $('chk-f8-both').addEventListener('change', () => saveSyncConfig(true));

    $('chk-auto-ping').addEventListener('change', (e) => {
      if (state.autoPingTimer) {
        clearInterval(state.autoPingTimer);
        state.autoPingTimer = null;
      }
      if (e.target.checked) {
        doPingPeer(true);
        state.autoPingTimer = setInterval(() => {
          if ($('sync-peer').value.trim()) doPingPeer(true);
        }, 4500);
      }
    });

    $('btn-toggle-ready').addEventListener('click', async () => {
      await saveSyncConfig(true);
      const next = !(state.sync && state.sync.ready);
      await api().toggle_ready(next);
    });

    $('btn-preview-bound').addEventListener('click', async () => {
      if (state.previewPlaying && state.previewSource === 'duet') {
        SV.preview.stopAudioPreview();
        return;
      }
      const res = await api().get_bound_score();
      if (res && res.ok && res.score) {
        const isPushed = Boolean(state.sync && state.sync.score_meta && state.sync.score_meta.source === 'pushed');
        SV.preview.startScorePayloadPreview(res.score, {
          source: 'duet',
          originTag: isPushed ? '好友谱' : '合奏谱',
        });
      } else {
        toast('当前未绑定可试听的乐谱（外部脚本无法试听）', 'warn');
      }
    });

    $('duet-preview-track').addEventListener('click', (e) => {
      if (!state.previewPlaying || state.previewSource !== 'duet' || !state.duetPreviewScore || state.previewTotalMs <= 0) {
        return;
      }
      const rect = e.currentTarget.getBoundingClientRect();
      if (rect.width <= 0) return;
      const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
      SV.preview.startScorePayloadPreview(state.duetPreviewScore, {
        source: 'duet',
        originTag: state.previewOriginTag || '合奏谱',
        startAtMs: ratio * state.previewTotalMs,
      });
    });

    $('btn-play-bound-solo').addEventListener('click', async () => {
      SV.preview.stopAudioPreview();
      const res = await api().get_bound_score();
      if (!res || !res.ok || !res.score) {
        toast('请先绑定一个乐谱', 'warn');
        return;
      }
      const cd = Number($('duet-countdown').value) || 3;
      const dry = $('chk-duet-dryrun').checked;
      const boundKey = (state.sync && state.sync.bound_score_key) || '';
      const r = await api().play_score_solo(res.score, cd, dry, 'duet', boundKey);
      if (r && r.ok) toast(`本机单人试弹倒计时 ${cd}s，请切到游戏窗口`);
      else toast(r ? r.error : '启动失败', 'error');
    });

    $('btn-swap-parts').addEventListener('click', async () => {
      if (!state.arranged || !state.arranged.flute.count || !state.arranged.uke.count) {
        toast('请先在编排工坊加载包含笛子和尤克里里的曲目', 'warn');
        return;
      }
      const curInst = state.sync && state.sync.score_meta ? state.sync.score_meta.instrument : 'flute';
      const nextScore = curInst === 'flute' ? state.arranged.uke.score_payload : state.arranged.flute.score_payload;
      SV.preview.stopDuetPreviewIfActive();
      const res = await api().bind_score(nextScore, 'workbench', state.arrangedKey);
      if (res && res.ok) {
        renderSyncSnapshot(res.sync);
        toast(`我方已切换为【${nextScore.instrument === 'uke' ? '尤克里里' : '笛子'}】`);
      }
    });

    $('btn-bind-script').addEventListener('click', async () => {
      const pick = await api().pick_script_file();
      if (pick && pick.ok && !pick.cancelled && pick.path) {
        SV.preview.stopDuetPreviewIfActive();
        const res = await api().bind_script(pick.path, false);
        if (res && res.ok) {
          renderSyncSnapshot(res.sync);
          toast(`已绑定：${res.desc}`);
        } else {
          toast(res ? res.error : '绑定脚本失败', 'error');
        }
      }
    });

    // 一键推谱给好友
    $('btn-push-uke').addEventListener('click', () => {
      if (state.arranged && state.arranged.uke.count) pushScore(state.arranged.uke.score_payload);
    });
    $('btn-push-flute').addEventListener('click', () => {
      if (state.arranged && state.arranged.flute.count) pushScore(state.arranged.flute.score_payload);
    });
    $('btn-push-bound').addEventListener('click', async () => {
      const r = await api().get_bound_score();
      if (r && r.ok && r.score) pushScore(r.score);
      else toast('当前没有可推送的乐谱', 'warn');
    });

    // 快捷倒计时按钮
    document.querySelectorAll('[data-cd]').forEach((btn) => {
      btn.addEventListener('click', () => {
        $('duet-countdown').value = btn.dataset.cd;
      });
    });

    // 双向同步起拍 / 双向急停
    $('btn-sync-go').addEventListener('click', async () => {
      SV.preview.stopAudioPreview();
      await saveSyncConfig(true);
      const cd = Number($('duet-countdown').value) || 3;
      const dry = $('chk-duet-dryrun').checked;
      const res = await api().sync_go(cd, '双人同步合奏', dry);
      if (res && res.ok) {
        toast(`✨ 同步起拍已发起！RTT ${res.result.rtt_ms}ms，请切到游戏窗口！`);
      } else {
        toast(res ? res.error : '发起同步失败', 'error');
      }
    });

    const doStopBoth = async () => {
      SV.preview.stopAudioPreview();
      await api().sync_stop_both();
    };
    $('btn-sync-stop').addEventListener('click', doStopBoth);
    $('btn-banner-stop').addEventListener('click', doStopBoth);

    // 快捷聊天与日志
    async function sendChatText(msg) {
      if (!msg.trim()) return;
      await saveSyncConfig(true);
      const res = await api().send_chat(msg.trim());
      if (res && res.ok) {
        $('chat-input').value = '';
      } else {
        toast(res ? res.error : '发送失败', 'error');
      }
    }
    $('btn-send-chat').addEventListener('click', () => sendChatText($('chat-input').value));
    $('chat-input').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') sendChatText($('chat-input').value);
    });
    document.querySelectorAll('[data-quick-chat]').forEach((btn) => {
      btn.addEventListener('click', () => sendChatText(btn.dataset.quickChat));
    });
    $('btn-clear-logs').addEventListener('click', () => {
      state.logs = [];
      $('log-stream').innerHTML = '';
    });
  }

  SV.duet = {
    maskIp,
    applyIpMaskUI,
    renderLocalIps,
    updatePushButtons,
    renderSyncSnapshot,
    appendLog,
    renderChats,
    pollOnce,
    saveSyncConfig,
    doPingPeer,
    pushScore,
    bindEvents,
  };
})(window.SV);

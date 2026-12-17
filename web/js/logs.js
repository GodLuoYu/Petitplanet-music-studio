/* ==========================================================================
   星布谷地 · 乐坊 — 运行诊断日志弹窗
   ========================================================================== */
(function (SV) {
  'use strict';

  const { $, api, svLog, escapeHtml, toast, copyText } = SV;

  function updateLogErrorDot(count) {
    const dot = $('pill-logs-dot');
    if (!dot) return;
    if (count > 0) {
      dot.style.display = 'inline-block';
      dot.className = 'dot err';
    } else {
      dot.style.display = 'none';
    }
  }

  async function refreshRuntimeLogs() {
    const box = $('runtime-log-list');
    if (!box) return;
    if (window.StarValleyLog && typeof window.StarValleyLog.flush === 'function') {
      await window.StarValleyLog.flush();
    }
    const source = $('log-filter-source') ? $('log-filter-source').value : 'all';
    const level = $('log-filter-level') ? $('log-filter-level').value : 'ALL';
    const res = api() && typeof api().get_runtime_logs === 'function'
      ? await api().get_runtime_logs(350, source, level)
      : null;

    if (!res || !res.ok) {
      box.innerHTML = `<div class="log-row lvl-error">读取日志失败：${escapeHtml((res && res.error) || '后端未就绪')}</div>`;
      return;
    }

    if ($('log-file-path-label')) {
      $('log-file-path-label').textContent = `日志文件：${res.log_file || '(未知)'}`;
      $('log-file-path-label').title = res.log_file || '';
    }
    if ($('log-count-label')) {
      $('log-count-label').textContent = `显示 ${res.entries.length} / 缓冲 ${res.total_buffered} 条`;
    }
    updateLogErrorDot(res.error_count || 0);

    if (!res.entries.length) {
      box.innerHTML = '<div class="log-row">当前筛选条件下暂无日志记录。</div>';
      return;
    }

    box.innerHTML = res.entries
      .map((e) => {
        const lvl = String(e.level || 'INFO').toLowerCase();
        const tag = e.source === 'frontend' ? `FE:${e.module}` : `BE:${e.module}`;
        const extraHtml = e.extra ? `<span class="log-row-extra">| ${escapeHtml(e.extra)}</span>` : '';
        return `<div class="log-row lvl-${escapeHtml(lvl)}"><span class="log-row-ts">${escapeHtml(e.ts)}</span><span class="log-row-lvl">[${escapeHtml(e.level)}]</span><span class="log-row-tag">[${escapeHtml(tag)}]</span><span>${escapeHtml(e.message)}</span>${extraHtml}</div>`;
      })
      .join('');
    box.scrollTop = box.scrollHeight;
  }

  function bindEvents() {
    const modal = $('modal-logs');
    if (!modal) return;
    const openModal = async () => {
      modal.classList.add('open');
      await refreshRuntimeLogs();
    };
    const closeModal = () => modal.classList.remove('open');

    $('pill-logs').addEventListener('click', openModal);
    $('btn-close-logs').addEventListener('click', closeModal);
    modal.addEventListener('click', (e) => {
      if (e.target === modal) closeModal();
    });
    $('log-filter-source').addEventListener('change', refreshRuntimeLogs);
    $('log-filter-level').addEventListener('change', refreshRuntimeLogs);
    $('btn-refresh-logs').addEventListener('click', refreshRuntimeLogs);
    $('btn-clear-runtime-logs').addEventListener('click', async () => {
      if (api() && typeof api().clear_runtime_logs === 'function') {
        await api().clear_runtime_logs();
      }
      updateLogErrorDot(0);
      await refreshRuntimeLogs();
      toast('已清空日志视图（磁盘日志文件保留）');
    });
    $('btn-open-log-dir').addEventListener('click', async () => {
      if (api() && typeof api().open_log_folder === 'function') {
        const r = await api().open_log_folder();
        if (!r || !r.ok) toast((r && r.error) || '无法打开日志目录', 'error');
      }
    });
    $('btn-copy-diag-logs').addEventListener('click', async () => {
      if (window.StarValleyAudio && typeof window.StarValleyAudio.getDiagnostics === 'function') {
        svLog('info', 'audio', '诊断快照', window.StarValleyAudio.getDiagnostics());
      }
      if (window.StarValleyLog && typeof window.StarValleyLog.flush === 'function') {
        await window.StarValleyLog.flush();
      }
      if (api() && typeof api().export_log_text === 'function') {
        const r = await api().export_log_text(400, false);
        if (r && r.ok && r.text) {
          copyText(r.text, '已复制运行诊断日志到剪贴板');
        } else {
          toast((r && r.error) || '导出诊断日志失败', 'error');
        }
      }
    });

    if (window.StarValleyLog && typeof window.StarValleyLog.onRecord === 'function') {
      window.StarValleyLog.onRecord((entry, errCount) => {
        if (errCount > 0) updateLogErrorDot(errCount);
      });
      if (window.StarValleyLog.getErrorCount() > 0) {
        updateLogErrorDot(window.StarValleyLog.getErrorCount());
      }
    }
  }

  SV.logs = {
    updateLogErrorDot,
    refreshRuntimeLogs,
    bindEvents,
  };
})(window.SV);

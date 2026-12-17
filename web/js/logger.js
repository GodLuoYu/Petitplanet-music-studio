/* ==========================================================================
   星布谷地 · 乐坊 — 前端统一日志采集与上报模块
   职责：
     1. 提供 window.StarValleyLog.{debug, info, warn, error, flush} 统一接口；
     2. 自动缓冲 pywebviewready 之前的早期日志，桥接就绪后按时间顺序批量上报后端落盘；
     3. 自动捕获未处理 JS 异常 (window error)、资源加载失败、Promise 拒绝 (unhandledrejection)
        及 console.warn / console.error。
   ========================================================================== */
(function (global) {
  'use strict';

  const MAX_QUEUE = 250;
  const MAX_LOCAL = 300;
  const FLUSH_INTERVAL_MS = 350;

  function formatTs(d) {
    const pad = (n, w = 2) => String(n).padStart(w, '0');
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}`;
  }

  function safeSerializeExtra(extra) {
    if (extra === undefined || extra === null || extra === '') return undefined;
    if (typeof extra === 'string' || typeof extra === 'number' || typeof extra === 'boolean') {
      return extra;
    }
    if (extra instanceof Error) {
      return {
        name: extra.name,
        message: extra.message,
        stack: String(extra.stack || '').slice(0, 600),
      };
    }
    try {
      const json = JSON.stringify(extra);
      if (json && json.length > 800) {
        return json.slice(0, 800) + '...(truncated)';
      }
      return extra;
    } catch (_) {
      return String(extra);
    }
  }

  function argsToText(args) {
    return Array.from(args || [])
      .map((a) => {
        if (a instanceof Error) return `${a.name}: ${a.message}`;
        if (typeof a === 'object' && a !== null) {
          try {
            return JSON.stringify(a);
          } catch (_) {
            return String(a);
          }
        }
        return String(a);
      })
      .join(' ');
  }

  class FrontendLogger {
    constructor() {
      this._queue = [];
      this._local = [];
      this._flushTimer = null;
      this._flushing = false;
      this._inHook = false;
      this._errorCount = 0;
      this._listeners = [];
      this._origConsole = {
        warn: console.warn ? console.warn.bind(console) : () => {},
        error: console.error ? console.error.bind(console) : () => {},
      };
    }

    onRecord(fn) {
      if (typeof fn === 'function') this._listeners.push(fn);
    }

    getErrorCount() {
      return this._errorCount;
    }

    _push(level, moduleName, message, extra) {
      const lvl = String(level || 'INFO').toUpperCase();
      const mod = String(moduleName || 'ui');
      const msg = String(message || '').slice(0, 1200);
      const safeExtra = safeSerializeExtra(extra);

      const entry = {
        ts: formatTs(new Date()),
        level: lvl,
        source: 'frontend',
        module: mod,
        message: msg,
        extra: safeExtra,
      };

      this._local.push(entry);
      if (this._local.length > MAX_LOCAL) {
        this._local.splice(0, this._local.length - MAX_LOCAL);
      }

      if (lvl === 'ERROR') {
        this._errorCount += 1;
      }

      this._queue.push({
        level: lvl,
        module: mod,
        message: msg,
        extra: safeExtra,
      });
      if (this._queue.length > MAX_QUEUE) {
        this._queue.splice(0, this._queue.length - MAX_QUEUE);
      }

      for (const fn of this._listeners) {
        try {
          fn(entry, this._errorCount);
        } catch (_) {}
      }

      if (lvl === 'ERROR') {
        this.flush();
      } else {
        this._scheduleFlush();
      }
    }

    debug(mod, msg, extra) {
      this._push('DEBUG', mod, msg, extra);
    }

    info(mod, msg, extra) {
      this._push('INFO', mod, msg, extra);
    }

    warn(mod, msg, extra) {
      this._push('WARN', mod, msg, extra);
    }

    error(mod, msg, extra) {
      this._push('ERROR', mod, msg, extra);
    }

    _scheduleFlush() {
      if (this._flushTimer) return;
      this._flushTimer = setTimeout(() => {
        this._flushTimer = null;
        this.flush();
      }, FLUSH_INTERVAL_MS);
    }

    async flush() {
      if (this._flushing || !this._queue.length) return;
      const pyApi = global.pywebview && global.pywebview.api;
      if (!pyApi) return;

      const hasBatch = typeof pyApi.log_frontend_batch === 'function';
      const hasSingle = typeof pyApi.log_frontend === 'function';
      if (!hasBatch && !hasSingle) return;

      this._flushing = true;
      const batch = this._queue.splice(0, 80);
      try {
        if (hasBatch) {
          await pyApi.log_frontend_batch(batch);
        } else {
          for (const item of batch) {
            await pyApi.log_frontend(item.level, item.module, item.message, item.extra);
          }
        }
      } catch (_) {
        // 桥接暂时不可用时放回队列头部，避免丢失
        this._queue = batch.concat(this._queue).slice(-MAX_QUEUE);
      } finally {
        this._flushing = false;
        if (this._queue.length) {
          this._scheduleFlush();
        }
      }
    }

    installGlobalHooks() {
      // 1. 捕获未处理同步异常与静态资源加载失败
      global.addEventListener(
        'error',
        (ev) => {
          if (ev && ev.target && ev.target !== global) {
            const tag = (ev.target.tagName || '').toLowerCase();
            const url = ev.target.src || ev.target.href || '';
            if (tag) {
              this.error('resource', `资源加载失败: <${tag}> ${url}`);
            }
            return;
          }
          const err = ev && ev.error;
          this.error('window', (ev && ev.message) || '未捕获脚本异常', {
            file: ev && ev.filename,
            line: ev && ev.lineno,
            col: ev && ev.colno,
            stack: err && err.stack ? String(err.stack).slice(0, 600) : undefined,
          });
        },
        true
      );

      // 2. 捕获未处理 Promise 拒绝
      global.addEventListener('unhandledrejection', (ev) => {
        const reason = ev && ev.reason;
        const msg = reason instanceof Error ? `${reason.name}: ${reason.message}` : String(reason || 'Promise rejected');
        this.error('promise', `未处理 Promise 异常: ${msg}`, reason instanceof Error ? reason : undefined);
      });

      // 3. 桥接就绪时立即冲刷早期缓冲日志
      global.addEventListener('pywebviewready', () => {
        this.info('boot', 'pywebviewready 事件触发', {
          href: global.location ? global.location.href : '',
        });
        this.flush();
      });

      global.addEventListener('pagehide', () => {
        this.flush();
      });

      // 4. 镜像 console.warn / console.error（防递归）
      const self = this;
      console.warn = function () {
        self._origConsole.warn.apply(console, arguments);
        if (self._inHook) return;
        self._inHook = true;
        try {
          self.warn('console', argsToText(arguments));
        } finally {
          self._inHook = false;
        }
      };

      console.error = function () {
        self._origConsole.error.apply(console, arguments);
        if (self._inHook) return;
        self._inHook = true;
        try {
          self.error('console', argsToText(arguments));
        } finally {
          self._inHook = false;
        }
      };
    }
  }

  const logger = new FrontendLogger();
  logger.installGlobalHooks();
  logger.info('boot', '前端日志模块已加载', {
    ua: (global.navigator && global.navigator.userAgent) || '',
    href: (global.location && global.location.href) || '',
  });
  global.StarValleyLog = logger;
})(window);

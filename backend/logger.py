# -*- coding: utf-8 -*-
"""
星布谷地 · 乐坊 — 前后端统一日志模块

职责：
  1. 维护按体积轮转的 UTF-8 日志文件（优先保存在本地程序目录 <workspace_dir>/logs/app.log，只读环境自动回退至 %LOCALAPPDATA%），支持多实例并发容错。
  2. 在 pythonw.exe / PyInstaller console=False 下安全接管缺失的 stdout/stderr，避免静默闪退。
  3. 安装 sys.excepthook 与 threading.excepthook，捕获所有未处理主线程/后台线程异常。
  4. 提供线程安全内存环形缓冲，支持前端通过 pywebview API 批量上报日志并在界面内直接查看、筛选与一键复制诊断信息。
"""
from collections import deque
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import sys
import tempfile
import threading
import time
import traceback


_LOCK = threading.RLock()
_INITIALIZED = False
_LOG_DIR = ''
_LOG_FILE = ''
_SEQ = 0
_RING = deque(maxlen=800)
_ERROR_COUNT = 0
_ENV_META = {}

_LEVEL_MAP = {
    'DEBUG': logging.DEBUG,
    'INFO': logging.INFO,
    'WARN': logging.WARNING,
    'WARNING': logging.WARNING,
    'ERROR': logging.ERROR,
    'CRITICAL': logging.CRITICAL,
}

_LEVEL_LABEL = {
    logging.DEBUG: 'DEBUG',
    logging.INFO: 'INFO',
    logging.WARNING: 'WARN',
    logging.ERROR: 'ERROR',
    logging.CRITICAL: 'ERROR',
}


def _default_local_root():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _resolve_log_dir(explicit_dir=None):
    """优先使用本地程序目录下的 logs/，不可写时自动回退至 LOCALAPPDATA / TEMP。"""
    candidates = []
    if explicit_dir:
        candidates.append(os.path.join(os.path.abspath(explicit_dir), 'logs'))
    else:
        candidates.append(os.path.join(_default_local_root(), 'logs'))
    if os.environ.get('LOCALAPPDATA'):
        candidates.append(os.path.join(os.environ['LOCALAPPDATA'], 'StarValleyMusicStudio', 'logs'))
    candidates.append(os.path.join(tempfile.gettempdir(), 'StarValleyMusicStudio', 'logs'))

    for log_dir in candidates:
        try:
            os.makedirs(log_dir, exist_ok=True)
            probe_file = os.path.join(log_dir, 'app.log')
            with open(probe_file, 'a', encoding='utf-8'):
                pass
            return log_dir
        except OSError:
            continue
    return tempfile.gettempdir()


def _sanitize_extra(extra, max_len=600):
    if extra is None or extra == '' or extra == {}:
        return ''
    try:
        if isinstance(extra, str):
            text = extra
        else:
            text = json.dumps(extra, ensure_ascii=False, default=str, separators=(',', ':'))
    except Exception:
        text = str(extra)
    text = text.replace('\r\n', ' ').replace('\n', ' ').strip()
    if len(text) > max_len:
        text = text[:max_len] + '...(truncated)'
    return text


def _normalize_level(level):
    if isinstance(level, int):
        return level
    s = str(level or 'INFO').strip().upper()
    return _LEVEL_MAP.get(s, logging.INFO)


def _append_ring(ts_str, level_name, source, module, message, extra_str=''):
    global _SEQ, _ERROR_COUNT
    with _LOCK:
        _SEQ += 1
        if level_name == 'ERROR':
            _ERROR_COUNT += 1
        entry = {
            'seq': _SEQ,
            'ts': ts_str,
            'level': level_name,
            'source': source,  # 'backend' | 'frontend'
            'module': module,
            'message': message,
            'extra': extra_str,
        }
        _RING.append(entry)
        return entry


class SafeRotatingFileHandler(RotatingFileHandler):
    """Windows 多开进程同时写同一日志时，轮转重命名可能报 PermissionError，容错忽略继续追加。"""

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            try:
                if self.stream is None:
                    self.stream = self._open()
            except OSError:
                pass


class _RingBufferHandler(logging.Handler):
    """将后端 logging 记录同步写入内存环形缓冲，供前端日志查看弹窗实时展示。"""

    def emit(self, record):
        try:
            source = getattr(record, 'sv_source', 'backend')
            module = getattr(record, 'sv_module', '') or record.name
            if module.startswith('starvalley.'):
                module = module[len('starvalley.'):]
            ts_str = time.strftime('%H:%M:%S', time.localtime(record.created)) + f'.{int(record.msecs):03d}'
            level_name = _LEVEL_LABEL.get(record.levelno, 'INFO')
            msg = record.getMessage()
            if record.exc_info:
                tb = ''.join(traceback.format_exception(*record.exc_info)).strip()
                msg = f'{msg}\n{tb}' if msg else tb
            extra_str = getattr(record, 'sv_extra', '')
            _append_ring(ts_str, level_name, source, module, msg, extra_str)
        except Exception:
            pass


class _StdioToLogger:
    """在 pythonw.exe / console=False 下接管缺失的 stdout/stderr，避免底层库打印时崩溃。"""

    def __init__(self, logger_name, level):
        self._logger_name = logger_name
        self._level = level
        self._buf = ''
        self._lock = threading.Lock()
        self.encoding = 'utf-8'

    def write(self, data):
        if not data:
            return 0
        text = str(data)
        with self._lock:
            self._buf += text
            while '\n' in self._buf:
                line, self._buf = self._buf.split('\n', 1)
                line = line.rstrip('\r')
                if line.strip():
                    logging.getLogger(self._logger_name).log(self._level, line)
        return len(text)

    def flush(self):
        with self._lock:
            if self._buf.strip():
                logging.getLogger(self._logger_name).log(self._level, self._buf.rstrip('\r\n'))
            self._buf = ''

    def isatty(self):
        return False


class _UnifiedFormatter(logging.Formatter):
    def format(self, record):
        ts = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(record.created)) + f'.{int(record.msecs):03d}'
        lvl = _LEVEL_LABEL.get(record.levelno, record.levelname).ljust(5)
        source = getattr(record, 'sv_source', 'backend')
        mod = getattr(record, 'sv_module', '') or record.name
        if mod.startswith('starvalley.'):
            mod = mod[len('starvalley.'):]
        tag = f'FE:{mod}' if source == 'frontend' else f'BE:{mod}'
        msg = record.getMessage()
        extra_str = getattr(record, 'sv_extra', '')
        line = f'{ts} [{lvl}] [{tag}] {msg}'
        if extra_str:
            line += f' | {extra_str}'
        if record.exc_info:
            line += '\n' + self.formatException(record.exc_info)
        return line


def init_logging(data_dir=None, level='INFO', env_meta=None):
    """初始化全局日志系统（幂等，返回主日志文件路径）。"""
    global _INITIALIZED, _LOG_DIR, _LOG_FILE, _ENV_META
    with _LOCK:
        if env_meta and isinstance(env_meta, dict):
            _ENV_META.update(env_meta)
        if _INITIALIZED:
            return _LOG_FILE

        log_dir = _resolve_log_dir(data_dir)
        log_file = os.path.join(log_dir, 'app.log')

        _LOG_DIR = log_dir
        _LOG_FILE = log_file

        root = logging.getLogger('starvalley')
        root.setLevel(_normalize_level(level))
        root.propagate = False
        root.handlers.clear()

        formatter = _UnifiedFormatter()

        try:
            fh = SafeRotatingFileHandler(
                log_file,
                maxBytes=2 * 1024 * 1024,
                backupCount=5,
                encoding='utf-8',
                delay=False,
            )
            fh.setLevel(logging.DEBUG)
            fh.setFormatter(formatter)
            root.addHandler(fh)
        except OSError:
            pass

        ring_handler = _RingBufferHandler()
        ring_handler.setLevel(logging.DEBUG)
        root.addHandler(ring_handler)

        # 在 pythonw.exe / PyInstaller console=False 下接管缺失的 stdout/stderr
        if sys.stdout is None:
            sys.stdout = _StdioToLogger('starvalley.stdout', logging.INFO)
        if sys.stderr is None:
            sys.stderr = _StdioToLogger('starvalley.stderr', logging.WARNING)

        _INITIALIZED = True
        root.info(
            '========== 会话启动 (pid=%d, python=%s, os=%s) ==========',
            os.getpid(),
            platform.python_version(),
            f'{platform.system()} {platform.release()}',
        )
        return _LOG_FILE


def update_env_meta(**kwargs):
    with _LOCK:
        for k, v in kwargs.items():
            if v is not None:
                _ENV_META[k] = v


def get_logger(name):
    if not _INITIALIZED:
        init_logging()
    clean = str(name or 'app').strip()
    if not clean.startswith('starvalley.'):
        clean = f'starvalley.{clean}'
    return logging.getLogger(clean)


def get_log_dir():
    if not _INITIALIZED:
        init_logging()
    return _LOG_DIR


def get_log_file_path():
    if not _INITIALIZED:
        init_logging()
    return _LOG_FILE


def install_global_excepthooks():
    """捕获主线程与所有后台线程未处理异常，统一落盘。"""
    if not _INITIALIZED:
        init_logging()
    orig_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            orig_sys_hook(exc_type, exc_value, exc_tb)
            return
        get_logger('crash').critical(
            '主线程未捕获异常',
            exc_info=(exc_type, exc_value, exc_tb),
        )
        orig_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, 'excepthook'):
        orig_thread_hook = threading.excepthook

        def _thread_hook(args):
            if issubclass(args.exc_type, SystemExit):
                return
            tname = args.thread.name if args.thread else 'unknown'
            get_logger('crash').error(
                '后台线程未捕获异常 (thread=%s)',
                tname,
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            try:
                orig_thread_hook(args)
            except Exception:
                pass

        threading.excepthook = _thread_hook


def log_frontend_event(level='INFO', module='ui', message='', extra=None):
    """接收前端上报的单条日志并写入统一文件与内存缓冲。"""
    if not _INITIALIZED:
        init_logging()
    lvl_num = _normalize_level(level)
    mod = str(module or 'ui').strip()[:48] or 'ui'
    msg = str(message or '').strip()
    if len(msg) > 1200:
        msg = msg[:1200] + '...(truncated)'
    extra_str = _sanitize_extra(extra)
    logger = logging.getLogger(f'starvalley.fe.{mod}')
    logger.log(
        lvl_num,
        '%s',
        msg,
        extra={'sv_source': 'frontend', 'sv_module': mod, 'sv_extra': extra_str},
    )


def log_frontend_batch(entries):
    """批量接收前端日志，降低 JS<->Python IPC 频次。"""
    if not isinstance(entries, list):
        return 0
    count = 0
    for item in entries[:100]:
        if not isinstance(item, dict):
            continue
        log_frontend_event(
            level=item.get('level', 'INFO'),
            module=item.get('module', 'ui'),
            message=item.get('message', ''),
            extra=item.get('extra'),
        )
        count += 1
    return count


def get_recent_logs(limit=250, source='all', level='ALL'):
    """返回内存缓冲中的最近日志条目与元信息。"""
    if not _INITIALIZED:
        init_logging()
    lim = max(1, min(800, int(limit or 250)))
    src_filter = str(source or 'all').lower()
    lvl_filter = str(level or 'ALL').upper()
    min_level = _LEVEL_MAP.get(lvl_filter, 0) if lvl_filter != 'ALL' else 0

    with _LOCK:
        items = list(_RING)
        err_cnt = _ERROR_COUNT
        meta = dict(_ENV_META)

    out = []
    for e in items:
        if src_filter in ('backend', 'frontend') and e['source'] != src_filter:
            continue
        if min_level and _normalize_level(e['level']) < min_level:
            continue
        out.append(e)

    if len(out) > lim:
        out = out[-lim:]

    return {
        'log_file': _LOG_FILE,
        'log_dir': _LOG_DIR,
        'error_count': err_cnt,
        'total_buffered': len(items),
        'env': meta,
        'entries': out,
    }


def clear_recent_logs():
    """清空界面内存日志视图（不删除磁盘持久化日志文件）。"""
    global _ERROR_COUNT
    with _LOCK:
        _RING.clear()
        _ERROR_COUNT = 0


def read_log_file_tail(max_lines=300):
    """读取磁盘主日志文件末尾内容，便于排查历史会话与崩溃记录。"""
    if not _INITIALIZED:
        init_logging()
    if not _LOG_FILE or not os.path.isfile(_LOG_FILE):
        return ''
    try:
        with open(_LOG_FILE, 'r', encoding='utf-8', errors='replace') as f:
            lines = deque(f, maxlen=max(10, min(2000, int(max_lines or 300))))
        return ''.join(lines)
    except OSError:
        return ''


def export_diagnostic_text(limit=400, include_file_tail=False):
    """生成带运行环境摘要的纯文本诊断日志，方便用户一键复制排查。"""
    snap = get_recent_logs(limit=limit, source='all', level='ALL')
    header = [
        '=== 星布谷地 · 乐坊 运行诊断日志 ===',
        f'导出时间: {time.strftime("%Y-%m-%d %H:%M:%S")}',
        f'Python: {platform.python_version()} | 系统: {platform.system()} {platform.release()} ({platform.machine()})',
        f'日志文件: {snap["log_file"]}',
    ]
    for k, v in snap.get('env', {}).items():
        header.append(f'{k}: {v}')
    header.append('----------------------------------------')

    body = []
    for e in snap['entries']:
        tag = f'FE:{e["module"]}' if e['source'] == 'frontend' else f'BE:{e["module"]}'
        line = f'{e["ts"]} [{e["level"]:<5}] [{tag}] {e["message"]}'
        if e.get('extra'):
            line += f' | {e["extra"]}'
        body.append(line)

    text = '\n'.join(header + body)
    if include_file_tail:
        tail = read_log_file_tail(200)
        if tail:
            text += '\n\n=== 磁盘日志尾部 (app.log) ===\n' + tail
    return text

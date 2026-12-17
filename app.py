# -*- coding: utf-8 -*-
"""
星布谷地 · 乐坊 (StarValley Music Studio)
集成 MIDI 智能编排、可视化小节裁剪、折返微调、Web Audio 仿真试听、
零落地高精度自动演奏与局域网/ZeroTier 双人远程合奏同步（含一键推谱）。
"""
import argparse
import ctypes
import mimetypes
import msvcrt
import os
import socket
import sys
import tempfile
import traceback


def _show_error_dialog(title, message):
    if os.name == 'nt':
        try:
            ctypes.windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
            return
        except Exception:
            pass
    print(f'[{title}] {message}', file=sys.stderr)


def get_paths():
    """区分源码运行与 PyInstaller 打包运行时的资源路径和工作区路径。"""
    if getattr(sys, 'frozen', False):
        resource_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        workspace_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        resource_dir = os.path.dirname(os.path.abspath(__file__))
        workspace_dir = resource_dir
    return resource_dir, workspace_dir


RESOURCE_DIR, WORKSPACE_DIR = get_paths()
if RESOURCE_DIR not in sys.path:
    sys.path.insert(0, RESOURCE_DIR)

from backend.logger import (  # noqa: E402
    get_logger,
    init_logging,
    install_global_excepthooks,
    update_env_meta,
)

LOG_PATH = init_logging(
    data_dir=WORKSPACE_DIR,
    env_meta={
        'frozen': bool(getattr(sys, 'frozen', False)),
        'resource_dir': RESOURCE_DIR,
        'workspace_dir': WORKSPACE_DIR,
    },
)
install_global_excepthooks()
logger = get_logger('app')

# 修正部分 Windows 注册表对 .js / .css / 音频 MIME 识别异常导致前端加载失败的问题
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('image/svg+xml', '.svg')
mimetypes.add_type('image/png', '.png')
mimetypes.add_type('image/x-icon', '.ico')
mimetypes.add_type('audio/ogg', '.ogg')
mimetypes.add_type('audio/mpeg', '.mp3')
mimetypes.add_type('audio/wav', '.wav')

from backend.win_clr_fix import install_ascii_clr_patch, patch_webview_interop  # noqa: E402
install_ascii_clr_patch()

import bottle  # noqa: E402
import webview  # noqa: E402
patch_webview_interop()


def install_no_cache_static_patch():
    """修复 pywebview 内置 bottle.static_file 丢弃 Cache-Control 导致 WebView2 加载旧缓存 JS/CSS/音频的问题。"""
    if getattr(bottle.static_file, '_sv_no_cache_patched', False):
        return
    orig_static_file = bottle.static_file

    def _no_cache_static_file(filename, root, mimetype=True, download=False, charset='UTF-8', etag=None, headers=None):
        # 清除条件缓存请求头，防止返回 304 复用陈旧磁盘缓存
        env = getattr(bottle.request, 'environ', None)
        if isinstance(env, dict):
            env.pop('HTTP_IF_MODIFIED_SINCE', None)
            env.pop('HTTP_IF_NONE_MATCH', None)
        merged = dict(headers) if headers else {}
        merged['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        merged['Pragma'] = 'no-cache'
        merged['Expires'] = '0'
        return orig_static_file(
            filename,
            root,
            mimetype=mimetype,
            download=download,
            charset=charset,
            etag=False,
            headers=merged,
        )

    _no_cache_static_file._sv_no_cache_patched = True
    bottle.static_file = _no_cache_static_file


def pick_free_local_port():
    """每次启动分配随机空闲本地端口，彻底避开 WebView2 历史端口 42001 的旧缓存与多开冲突。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


install_no_cache_static_patch()

from backend.api import AppAPI  # noqa: E402
from backend.player_engine import is_admin  # noqa: E402


def acquire_webview_storage(base_dirs, prefix):
    """分配互斥且可写的 WebView2 缓存目录，避免多开、UAC 权限切换或目录无权限导致启动失败。"""
    if isinstance(base_dirs, (str, os.PathLike)):
        candidates = [str(base_dirs)]
    else:
        candidates = [str(d) for d in base_dirs if d]

    seen = set()
    for base_dir in candidates:
        norm = os.path.normcase(os.path.abspath(base_dir))
        if norm in seen:
            continue
        seen.add(norm)

        parent_denied = False
        for slot in range(1, 10):
            cand = os.path.join(base_dir, f'{prefix}_{slot}')
            fh = None
            try:
                os.makedirs(cand, exist_ok=True)
                lock_path = os.path.join(cand, '.instance.lock')
                fh = open(lock_path, 'a+b')
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return cand, fh
            except PermissionError as e:
                if fh:
                    try:
                        fh.close()
                    except Exception:
                        pass
                if not os.path.isdir(cand):
                    logger.warning('WebView2 缓存目录无写入权限，切换备选位置 (%s): %s', cand, e)
                    parent_denied = True
                    break
            except OSError:
                if fh:
                    try:
                        fh.close()
                    except Exception:
                        pass

        if parent_denied:
            continue

        fallback = os.path.join(base_dir, f'{prefix}_{os.getpid()}')
        try:
            os.makedirs(fallback, exist_ok=True)
            probe = os.path.join(fallback, '.instance.lock')
            with open(probe, 'a+b'):
                pass
            return fallback, None
        except OSError as e:
            logger.warning('WebView2 备选目录不可写 (%s): %s', fallback, e)
            continue

    last_resort = tempfile.mkdtemp(prefix=f'sv_{prefix}_')
    logger.warning('所有默认缓存目录均不可写，已回退至临时目录: %s', last_resort)
    return last_resort, None


def main():
    ap = argparse.ArgumentParser(description='星布谷地 · 乐坊 (pywebview 桌面版)')
    ap.add_argument('--debug', action='store_true', help='开启 WebView2 DevTools 调试模式')
    ap.add_argument('--port', type=int, help='覆盖合奏同步监听端口')
    ap.add_argument('--peer', type=str, help='覆盖默认好友 IP')
    args = ap.parse_args()

    api = AppAPI(WORKSPACE_DIR)
    if args.port or args.peer:
        api.update_sync_settings(port=args.port, peer=args.peer)

    web_index = os.path.join(RESOURCE_DIR, 'web', 'index.html')
    if not os.path.isfile(web_index):
        raise FileNotFoundError(f'找不到前端页面资源: {web_index}')

    samples_dir = os.path.join(RESOURCE_DIR, 'web', 'samples')
    flute_cnt = sum(1 for k in 'ASDFJKL' if os.path.isfile(os.path.join(samples_dir, f'flute_{k}.ogg')))
    uke_cnt = sum(1 for k in 'ASDFJKL' if os.path.isfile(os.path.join(samples_dir, f'uke_{k}.ogg')))

    # 区分管理员与普通权限的 WebView2 缓存目录，默认保存在项目 data/ 内（只读时自动回退）
    admin_flag = is_admin()
    wv_prefix = 'webview2_admin' if admin_flag else 'webview2_user'
    role_tag = 'admin' if admin_flag else 'user'
    storage_bases = [
        api._data_dir,
        os.path.join(WORKSPACE_DIR, 'data'),
        os.path.join(tempfile.gettempdir(), f'StarValleyMusicStudio_wv_{role_tag}'),
    ]
    if os.environ.get('LOCALAPPDATA'):
        storage_bases.append(os.path.join(os.environ['LOCALAPPDATA'], f'StarValleyMusicStudio_{role_tag}'))
    storage_path, lock_fh = acquire_webview_storage(storage_bases, wv_prefix)
    http_port = pick_free_local_port()
    update_env_meta(
        is_admin=admin_flag,
        data_dir=api._data_dir,
        webview_storage=storage_path,
        http_port=http_port,
        audio_samples=f'flute={flute_cnt}/7, uke={uke_cnt}/7',
        debug=bool(args.debug),
    )
    logger.info(
        '准备启动窗口 | admin=%s frozen=%s debug=%s http_port=%d samples=(flute=%d/7,uke=%d/7) storage=%s',
        admin_flag,
        bool(getattr(sys, 'frozen', False)),
        bool(args.debug),
        http_port,
        flute_cnt,
        uke_cnt,
        storage_path,
    )

    window = webview.create_window(
        title='星布谷地 · 乐坊 — MIDI 编排与双人合奏同步',
        url=web_index,
        js_api=api,
        width=1320,
        height=860,
        min_size=(1060, 700),
        background_color='#F7F3EA',
        text_select=True,
        on_top=api._get_on_top(),
    )
    api._attach_window(window)

    def _on_closed():
        logger.info('主窗口已关闭，执行清理')
        api._shutdown()

    window.events.closed += _on_closed

    # 设置独立的 Windows AppUserModelID，确保任务栏显示自定义图标而非通用 Python 图标
    if os.name == 'nt':
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('StarValleyMusicStudio.App')
        except Exception:
            pass

    icon_cand = os.path.join(RESOURCE_DIR, 'web', 'assets', 'logo.ico')
    icon_path = icon_cand if os.path.isfile(icon_cand) else None

    try:
        webview.start(
            gui='edgechromium',
            http_server=True,
            http_port=http_port,
            debug=args.debug,
            private_mode=False,
            storage_path=storage_path,
            icon=icon_path,
        )
    finally:
        logger.info('应用退出完成')
        api._shutdown()
        if lock_fh:
            try:
                lock_fh.close()
            except Exception:
                pass


if __name__ == '__main__':
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        logger.critical('应用启动失败:\n%s', tb)
        _show_error_dialog(
            '星布谷地 · 乐坊 启动失败',
            f'启动时发生错误：\n\n{tb}\n\n日志路径：{LOG_PATH or "(无)"}',
        )
        sys.exit(1)

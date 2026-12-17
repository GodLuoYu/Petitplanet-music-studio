# -*- coding: utf-8 -*-
"""
Windows 下 pythonnet / clr_loader / pywebview 的中文路径与 Mark-of-the-Web 兼容补丁:
  1. 中文路径补丁: 工程或解压目录含中文时，clr_loader.netfx 无法解析 Python.Runtime.dll，
     且 .NET Assembly.LoadFrom 在部分 Windows 环境下对非 ASCII / 外部下载目录会报 0x80131515。
  2. 统一将 pythonnet/runtime 与 webview/lib 的原生/托管 DLL 镜像到纯 ASCII 且无 Zone.Identifier 标记的
     本机缓存目录中加载，确保源码版和 PyInstaller 打包版放到任意中文目录或发给好友解压即用。
  3. 当普通权限进程被系统/安全软件拦截 C 盘写入（导致 tempfile.gettempdir() 回退到中文当前目录）时，
     优先零写入直接复用已有可读的纯 ASCII 镜像，避免重复触发 WinError 5。
"""
import ctypes
import hashlib
import logging
import os
import shutil
import tempfile
import threading

_log = logging.getLogger('starvalley.clr_fix')


def _is_ascii(s):
    try:
        s.encode('ascii')
        return True
    except UnicodeEncodeError:
        return False


def _short_path(path):
    if os.name != 'nt':
        return path
    try:
        buf = ctypes.create_unicode_buffer(512)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, 512)
        if 0 < n < 512 and buf.value:
            return buf.value
    except Exception:
        pass
    return path


def _has_zone_identifier(path):
    if os.name != 'nt' or not os.path.isfile(path):
        return False
    return os.path.exists(f'{path}:Zone.Identifier')


def _iter_ascii_cache_candidates():
    """枚举所有可能的纯 ASCII 缓存根目录（直接读取环境变量，避免 tempfile.gettempdir() 只读时回退中文 cwd）。"""
    raw = []
    for env_key in ('TEMP', 'TMP'):
        val = os.environ.get(env_key)
        if val:
            raw.append(os.path.join(val, 'StarValleyMusicStudio_clr'))
    la = os.environ.get('LOCALAPPDATA')
    if la:
        raw.append(os.path.join(la, 'Temp', 'StarValleyMusicStudio_clr'))
    try:
        raw.append(os.path.join(tempfile.gettempdir(), 'StarValleyMusicStudio_clr'))
    except Exception:
        pass
    raw.extend([
        r'C:\Users\Public\StarValleyMusicStudio\clr',
        r'C:\ProgramData\StarValleyMusicStudio\clr',
    ])

    seen = set()
    for cand in raw:
        sp = _short_path(cand)
        if not _is_ascii(sp):
            continue
        key = os.path.normcase(os.path.abspath(sp))
        if key not in seen:
            seen.add(key)
            yield sp


def _is_dir_writable(path):
    probe = os.path.join(path, f'.__clr_probe_{os.getpid()}_{threading.get_ident()}.tmp')
    try:
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
        with open(probe, 'wb') as f:
            f.write(b'ok')
        os.remove(probe)
        return True
    except OSError:
        try:
            if os.path.exists(probe):
                os.remove(probe)
        except OSError:
            pass
        return False


def _get_writable_ascii_cache_dir():
    for sp in _iter_ascii_cache_candidates():
        if _is_dir_writable(sp):
            return sp
    return None


def _copy_if_needed(src, dst):
    """按内容字节复制（不携带 NTFS Zone.Identifier 网络来源流），避免 0x80131515。"""
    parent = os.path.dirname(dst)
    if not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
        return
    with open(src, 'rb') as rf, open(dst, 'wb') as wf:
        shutil.copyfileobj(rf, wf, length=256 * 1024)


def _tags_for_base(base_dir):
    """生成目录哈希候选（始终优先盘符大写规范哈希，同时兼容盘符小写历史缓存）。"""
    variants = []
    if len(base_dir) >= 2 and base_dir[1] == ':':
        variants.append(base_dir[0].upper() + base_dir[1:])
        variants.append(base_dir[0].lower() + base_dir[1:])
    variants.append(base_dir)
    seen = set()
    out = []
    for v in variants:
        t = hashlib.md5(v.encode('utf-8')).hexdigest()[:10]
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _resolve_base_and_rel(ap):
    """确定镜像根目录：仅对 webview/lib 向上取 lib 根（绝不误匹配 .venv/Lib 导致整库复制）。"""
    if os.path.isdir(ap):
        base_dir = ap
        rel_target = ''
    else:
        base_dir = os.path.dirname(ap)
        rel_target = os.path.basename(ap)

    parts = ap.replace('\\', '/').split('/')
    for i in range(len(parts) - 1, 0, -1):
        if parts[i].lower() == 'lib' and parts[i - 1].lower() == 'webview':
            cand_base = os.sep.join(parts[:i + 1])
            if os.path.isdir(cand_base):
                base_dir = cand_base
                rel_target = os.path.relpath(ap, base_dir)
                if rel_target == '.':
                    rel_target = ''
            break
    return base_dir, rel_target


def _find_existing_mirror(ap, tags, rel_target):
    """零写入查找已存在且完整可读的纯 ASCII 镜像（普通权限受限时可直接加载）。"""
    is_dir = os.path.isdir(ap)
    src_size = None
    if not is_dir:
        try:
            src_size = os.path.getsize(ap)
        except OSError:
            return None

    for root in _iter_ascii_cache_candidates():
        if not os.path.isdir(root):
            continue
        for tag in tags:
            dst_root = os.path.join(root, tag)
            dst_target = os.path.join(dst_root, rel_target) if rel_target else dst_root
            try:
                if is_dir:
                    if os.path.isdir(dst_target) and any(
                        fn.lower().endswith('.dll') for fn in os.listdir(dst_target)
                    ):
                        return dst_target
                else:
                    if os.path.isfile(dst_target) and os.path.getsize(dst_target) == src_size:
                        return dst_target
            except OSError:
                continue
    return None


def _mirror_tree_to_ascii(target_path):
    """
    将目标文件或目录所属的组件根目录（pythonnet/runtime 或 webview/lib）镜像到纯 ASCII 本地缓存，
    保留 runtimes/win-x64/native 等相对目录结构。
    """
    ap = os.path.abspath(str(target_path))
    needs_mirror = (not _is_ascii(ap)) or _has_zone_identifier(ap)
    if not needs_mirror or not os.path.exists(ap):
        return ap

    base_dir, rel_target = _resolve_base_and_rel(ap)
    tags = _tags_for_base(base_dir)

    # 1. 优先零写入直接复用已有可读的纯 ASCII 镜像（规避普通权限对 C 盘写入拦截）
    existing = _find_existing_mirror(ap, tags, rel_target)
    if existing:
        _log.debug('复用已有纯 ASCII CLR 镜像: %s', existing)
        return existing

    # 2. 尚无可用镜像时，选择首个可写的纯 ASCII 缓存目录进行镜像复制
    cache_root = _get_writable_ascii_cache_dir()
    if not cache_root:
        _log.warning(
            '未找到可写的纯 ASCII 缓存目录，且无已有镜像可复用 (target=%s, candidates=%s)',
            ap,
            list(_iter_ascii_cache_candidates()),
        )
        return ap

    preferred_tag = tags[0]
    dst_root = os.path.join(cache_root, preferred_tag)
    try:
        if not os.path.isdir(dst_root):
            os.makedirs(dst_root, exist_ok=True)
    except OSError as e:
        _log.warning('创建纯 ASCII 镜像目录失败 (%s): %s', dst_root, e)
        return ap

    for dirpath, _, filenames in os.walk(base_dir):
        rel_dir = os.path.relpath(dirpath, base_dir)
        for fn in filenames:
            if fn.lower().endswith(('.dll', '.config', '.json', '.xml')):
                s_fp = os.path.join(dirpath, fn)
                d_fp = os.path.join(dst_root, rel_dir, fn) if rel_dir != '.' else os.path.join(dst_root, fn)
                try:
                    _copy_if_needed(s_fp, d_fp)
                except OSError:
                    pass

    dst_target = os.path.join(dst_root, rel_target) if rel_target else dst_root
    return dst_target if os.path.exists(dst_target) else ap


def install_ascii_clr_patch():
    """在 import webview / clr 前调用，解决 pythonnet 中文路径加载问题。"""
    if os.name != 'nt':
        return
    try:
        from clr_loader import netfx
    except Exception:
        return

    if getattr(netfx.NetFx, '_sv_ascii_patched', False):
        return

    orig_get_callable = netfx.NetFx._get_callable

    def _patched_get_callable(self, assembly_path, typename, function):
        safe_path = _mirror_tree_to_ascii(assembly_path)
        try:
            return orig_get_callable(self, safe_path, typename, function)
        except RuntimeError as e:
            if not _is_ascii(str(safe_path)):
                raise RuntimeError(
                    f'{e}\n\n'
                    '原因：当前项目路径含中文，且普通权限进程未能向 C 盘临时目录写入纯英文兼容缓存（可能受安全软件/系统防护限制）。\n'
                    '解决方式（任选其一）：\n'
                    '  1. 先用管理员权限成功启动一次以生成只读兼容缓存，之后普通权限即可直接复用；\n'
                    '  2. 或将项目文件夹移动到纯英文路径（例如 E:\\Code\\StarValleyMusic），即可彻底无需 C 盘兼容缓存。'
                ) from e
            raise

    netfx.NetFx._get_callable = _patched_get_callable
    netfx.NetFx._sv_ascii_patched = True


def patch_webview_interop():
    """在 import webview 之后、webview.start 之前调用，确保 WebView2 DLL 从干净本地 ASCII 路径加载。"""
    if os.name != 'nt':
        return
    try:
        from webview import util as wv_util
    except Exception:
        return

    if getattr(wv_util, '_sv_interop_patched', False):
        return

    orig_interop = wv_util.interop_dll_path

    def _patched_interop_dll_path(dll_name):
        p = orig_interop(dll_name)
        return _mirror_tree_to_ascii(p)

    wv_util.interop_dll_path = _patched_interop_dll_path
    wv_util._sv_interop_patched = True

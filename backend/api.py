# -*- coding: utf-8 -*-
"""
pywebview JS <-> Python 桥接 API 与本地配置持久化。
注意: pywebview 会递归检查 js_api 上所有非下划线开头属性，
因此内部对象 (_window, _midi, _sync, _config 等) 必须使用下划线前缀！
"""
import json
import os
import tempfile
import threading

import webview

from backend.audio_to_midi import get_audio_capabilities, probe_audio_info
from backend.logger import (
    clear_recent_logs,
    export_diagnostic_text,
    get_log_dir,
    get_log_file_path,
    get_logger,
    get_recent_logs,
    log_frontend_batch,
    log_frontend_event,
)
from backend.midi_service import MidiService
from backend.player_engine import (
    is_admin,
    load_ps1_as_score_payload,
    relaunch_as_admin,
)
from backend.sync_service import DEFAULT_PEER, DEFAULT_PORT, DuetSyncService

_log = get_logger('api')


def _is_dir_writable(path):
    """实际探测目录是否可创建子目录与写入文件，避免 exist_ok=True 放行无写权限的管理员目录。"""
    tag = f'.__sv_probe_{os.getpid()}_{threading.get_ident()}'
    probe_dir = os.path.join(path, tag)
    probe_file = os.path.join(probe_dir, 't')
    try:
        os.makedirs(path, exist_ok=True)
        os.makedirs(probe_dir, exist_ok=True)
        with open(probe_file, 'wb') as f:
            f.write(b'ok')
        os.remove(probe_file)
        os.rmdir(probe_dir)
        return True
    except OSError:
        for target, fn in ((probe_file, os.remove), (probe_dir, os.rmdir)):
            try:
                if os.path.exists(target):
                    fn(target)
            except OSError:
                pass
        return False


def get_app_data_dir(workspace_dir=None):
    """配置与 WebView2 缓存目录：默认全部保存在项目目录 data/ 内，仅程序目录只读时自动回退。"""
    role = 'admin' if is_admin() else 'user'
    preferred = None
    candidates = []
    if workspace_dir:
        preferred = os.path.join(os.path.abspath(workspace_dir), 'data')
        candidates.append(preferred)
    if os.environ.get('LOCALAPPDATA'):
        candidates.append(os.path.join(os.environ['LOCALAPPDATA'], 'StarValleyMusicStudio'))
        candidates.append(os.path.join(os.environ['LOCALAPPDATA'], f'StarValleyMusicStudio_{role}'))
    candidates.append(os.path.join(tempfile.gettempdir(), f'StarValleyMusicStudio_{role}'))
    candidates.append(tempfile.gettempdir())

    seen = set()
    for d in candidates:
        norm = os.path.normcase(os.path.abspath(d))
        if norm in seen:
            continue
        seen.add(norm)
        if _is_dir_writable(d):
            if preferred and norm != os.path.normcase(os.path.abspath(preferred)):
                _log.info('项目数据目录不可写，已自动回退至: %s', d)
            return d
    return tempfile.mkdtemp(prefix=f'StarValleyMusicStudio_{role}_')


class AppAPI:
    """暴露给前端 window.pywebview.api 的全部方法。"""

    def __init__(self, workspace_dir):
        self._workspace_dir = os.path.abspath(workspace_dir)
        self._data_dir = get_app_data_dir(self._workspace_dir)
        self._config_path = os.path.join(self._data_dir, 'config.json')
        self._window = None

        self._config = self._load_config()
        self._midi = MidiService(self._workspace_dir, data_dir=self._data_dir)
        self._sync = DuetSyncService(
            port=self._config.get('port', DEFAULT_PORT),
            peer=self._config.get('peer', DEFAULT_PEER),
            name=self._config.get('name', ''),
        )
        self._sync.f8_stop_both = bool(self._config.get('f8_stop_both', True))
        self._sync.start_server()

    def _attach_window(self, window):
        self._window = window

    def _shutdown(self):
        self._sync.player.stop(quiet=True)
        self._sync.stop_server()
        self._midi.cleanup()

    def _get_on_top(self):
        return bool(self._config.get('on_top', False))

    # ---------- 配置持久化 ----------

    def _load_config(self):
        defaults = {
            'name': '',
            'peer': DEFAULT_PEER,
            'port': DEFAULT_PORT,
            'f8_stop_both': True,
            'extra_dirs': [],
            'recent_midis': [],
            'default_out_dir': '',
            'on_top': False,
            'ui_layout': {},
        }
        cfg_source = self._config_path
        migrated_from = None
        if not os.path.isfile(cfg_source) and os.environ.get('LOCALAPPDATA'):
            legacy_cfg = os.path.join(os.environ['LOCALAPPDATA'], 'StarValleyMusicStudio', 'config.json')
            if os.path.isfile(legacy_cfg):
                cfg_source = legacy_cfg
                migrated_from = legacy_cfg
        if os.path.isfile(cfg_source):
            try:
                with open(cfg_source, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    defaults.update(loaded)
                    if migrated_from:
                        try:
                            os.makedirs(os.path.dirname(self._config_path), exist_ok=True)
                            with open(self._config_path, 'w', encoding='utf-8') as wf:
                                json.dump(defaults, wf, ensure_ascii=False, indent=2)
                            _log.info('已自动将旧配置迁移至项目数据目录: %s', self._config_path)
                        except OSError as me:
                            _log.warning('迁移旧配置到项目数据目录失败: %s', me)
            except Exception as e:
                _log.warning('读取本地配置失败，已使用默认值: %s', e)
        return defaults

    def _save_config(self):
        try:
            os.makedirs(os.path.dirname(self._config_path), exist_ok=True)
            with open(self._config_path, 'w', encoding='utf-8') as f:
                json.dump(self._config, f, ensure_ascii=False, indent=2)
        except Exception as e:
            _log.warning('保存本地配置失败 (%s): %s', self._config_path, e)

    def _remember_midi(self, path):
        if not path or not os.path.isfile(path):
            return
        rec = [p for p in self._config.get('recent_midis', []) if os.path.normcase(p) != os.path.normcase(path)]
        rec.insert(0, path)
        self._config['recent_midis'] = rec[:12]
        self._save_config()

    # ---------- 系统与窗口控制 ----------

    def get_boot_info(self):
        _log.info('前端请求 boot_info | workspace=%s admin=%s', self._workspace_dir, is_admin())
        return {
            'ok': True,
            'is_admin': is_admin(),
            'workspace_dir': self._workspace_dir,
            'log_file': get_log_file_path(),
            'on_top': bool(self._config.get('on_top', False)),
            'config': self._config,
            'sync': self._sync.get_local_snapshot(),
            'library': self._midi.scan_library(self._config.get('extra_dirs')),
            'audio_caps': get_audio_capabilities(),
        }

    # ---------- 统一日志与诊断 ----------

    def log_frontend(self, level='INFO', module='ui', message='', extra=None):
        try:
            log_frontend_event(level=level, module=module, message=message, extra=extra)
            return {'ok': True}
        except Exception:
            return {'ok': False}

    def log_frontend_batch(self, entries):
        try:
            n = log_frontend_batch(entries)
            return {'ok': True, 'count': n}
        except Exception:
            return {'ok': False, 'count': 0}

    def get_runtime_logs(self, limit=250, source='all', level='ALL'):
        try:
            data = get_recent_logs(limit=limit, source=source, level=level)
            return {'ok': True, **data}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def clear_runtime_logs(self):
        clear_recent_logs()
        _log.info('已清空界面日志视图缓冲')
        return {'ok': True}

    def export_log_text(self, limit=400, include_file_tail=False):
        try:
            text = export_diagnostic_text(limit=limit, include_file_tail=bool(include_file_tail))
            return {'ok': True, 'text': text, 'log_file': get_log_file_path()}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def open_log_folder(self):
        log_dir = get_log_dir()
        if log_dir and os.path.isdir(log_dir):
            try:
                os.startfile(log_dir)
                return {'ok': True, 'path': log_dir}
            except OSError as e:
                return {'ok': False, 'error': str(e)}
        return {'ok': False, 'error': f'日志目录不存在: {log_dir}'}

    def request_admin_restart(self):
        if is_admin():
            return {'ok': True, 'already_admin': True}
        ok = relaunch_as_admin()
        if ok and self._window:
            self._shutdown()
            self._window.destroy()
        return {'ok': ok, 'error': '' if ok else '用户取消了管理员权限请求或重启失败。'}

    def set_on_top(self, flag):
        val = bool(flag)
        self._config['on_top'] = val
        self._save_config()
        if self._window:
            try:
                self._window.on_top = val
            except Exception:
                pass
        return {'ok': True, 'on_top': val}

    def save_ui_layout(self, layout):
        try:
            if not isinstance(layout, dict):
                return {'ok': False, 'error': '布局配置格式无效。'}
            self._config['ui_layout'] = layout
            self._save_config()
            return {'ok': True, 'ui_layout': layout}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def reset_ui_layout(self, scope='all'):
        try:
            cur = dict(self._config.get('ui_layout') or {})
            if scope in ('workbench', 'duet'):
                cur.pop(scope, None)
            else:
                cur = {}
            self._config['ui_layout'] = cur
            self._save_config()
            return {'ok': True, 'ui_layout': cur}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def open_folder_in_explorer(self, path):
        target = os.path.abspath(path)
        if os.path.isfile(target):
            target = os.path.dirname(target)
        if os.path.isdir(target):
            os.startfile(target)
            return {'ok': True}
        return {'ok': False, 'error': f'目录不存在: {target}'}

    # ---------- 文件对话框 ----------

    def pick_midi_file(self):
        if not self._window:
            return {'ok': False, 'cancelled': True}
        mid_dir = os.path.join(self._workspace_dir, 'Music-Mid')
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=mid_dir if os.path.isdir(mid_dir) else self._workspace_dir,
            allow_multiple=False,
            file_types=(
                'MIDI 与音频 (*.mid;*.midi;*.mp3;*.wav;*.flac;*.ogg;*.m4a;*.aac;*.opus)',
                'MIDI 乐谱 (*.mid;*.midi)',
                '纯音频文件 (*.mp3;*.wav;*.flac;*.ogg;*.m4a;*.aac;*.opus)',
                '所有文件 (*.*)',
            ),
        )
        if not res:
            return {'ok': True, 'cancelled': True}
        path = res[0] if isinstance(res, (list, tuple)) else str(res)
        return {'ok': True, 'cancelled': False, 'path': path}

    def pick_script_file(self):
        if not self._window:
            return {'ok': False, 'cancelled': True}
        res = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=self._workspace_dir,
            allow_multiple=False,
            file_types=('乐谱或脚本 (*.ps1;*.bat;*.cmd;*.py;*.exe)', '所有文件 (*.*)'),
        )
        if not res:
            return {'ok': True, 'cancelled': True}
        path = res[0] if isinstance(res, (list, tuple)) else str(res)
        return {'ok': True, 'cancelled': False, 'path': path}

    def pick_folder(self, initial_dir=''):
        if not self._window:
            return {'ok': False, 'cancelled': True}
        d = initial_dir if (initial_dir and os.path.isdir(initial_dir)) else self._workspace_dir
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=d)
        if not res:
            return {'ok': True, 'cancelled': True}
        folder = res[0] if isinstance(res, (list, tuple)) else str(res)
        return {'ok': True, 'cancelled': False, 'path': folder}

    # ---------- 曲库与 MIDI 工坊 ----------

    def scan_library(self):
        return {'ok': True, 'library': self._midi.scan_library(self._config.get('extra_dirs'))}

    def add_library_dir(self):
        pick = self.pick_folder()
        if not pick.get('ok') or pick.get('cancelled'):
            return {'ok': True, 'cancelled': True}
        folder = pick['path']
        dirs = list(self._config.get('extra_dirs') or [])
        if folder not in dirs:
            dirs.append(folder)
            self._config['extra_dirs'] = dirs
            self._save_config()
        return {'ok': True, 'cancelled': False, 'library': self._midi.scan_library(dirs), 'extra_dirs': dirs}

    def remove_library_dir(self, folder):
        dirs = [d for d in (self._config.get('extra_dirs') or []) if d != folder]
        self._config['extra_dirs'] = dirs
        self._save_config()
        return {'ok': True, 'library': self._midi.scan_library(dirs), 'extra_dirs': dirs}

    def upload_midi_bytes(self, filename, b64_data):
        try:
            tmp_path = self._midi.save_uploaded_midi(filename, b64_data)
            analysis = self._midi.analyze_midi(tmp_path, display_name=filename)
            _log.info('上传并解析 MIDI 成功: %s (bars=%s)', filename, analysis.get('total_bars'))
            return {'ok': True, 'analysis': analysis}
        except Exception as e:
            _log.exception('上传解析 MIDI 失败 (%s)', filename)
            return {'ok': False, 'error': str(e)}

    def probe_audio_file(self, path):
        try:
            info = probe_audio_info(path)
            return {'ok': True, 'info': info, 'caps': get_audio_capabilities()}
        except Exception as e:
            _log.warning('探测音频文件失败 (%s): %s', path, e)
            return {'ok': False, 'error': str(e)}

    def upload_audio_bytes(self, filename, b64_data):
        try:
            tmp_path = self._midi.save_uploaded_audio(filename, b64_data)
            info = probe_audio_info(tmp_path)
            info['name'] = filename
            _log.info('接收拖拽音频成功: %s (%.1fs)', filename, info.get('duration_sec', 0))
            return {'ok': True, 'info': info, 'caps': get_audio_capabilities()}
        except Exception as e:
            _log.exception('接收拖拽音频失败 (%s)', filename)
            return {'ok': False, 'error': str(e)}

    def extract_audio_to_midi(self, audio_path, opts=None, display_name=''):
        try:
            analysis = self._midi.extract_audio_and_analyze(
                audio_path,
                opts=opts or {},
                display_name=display_name or None,
            )
            saved_mid = (analysis.get('audio_extract') or {}).get('saved_midi_path')
            if saved_mid:
                self._remember_midi(saved_mid)
            return {'ok': True, 'analysis': analysis}
        except Exception as e:
            _log.exception('纯音频提取主旋律失败 (%s)', audio_path)
            return {'ok': False, 'error': str(e)}

    def analyze_midi(self, path):
        try:
            analysis = self._midi.analyze_midi(path)
            self._remember_midi(path)
            _log.info('解析 MIDI 成功: %s (bars=%s)', os.path.basename(path), analysis.get('total_bars'))
            return {'ok': True, 'analysis': analysis}
        except Exception as e:
            _log.exception('解析 MIDI 失败 (%s)', path)
            return {'ok': False, 'error': str(e)}

    def arrange_midi(self, params):
        try:
            result = self._midi.arrange(params)
            result.pop('_export_ctx', None)
            _log.debug(
                '编排完成 | inst=%s flute=%d uke=%d',
                (params or {}).get('inst', 'all'),
                (result.get('flute') or {}).get('count', 0),
                (result.get('uke') or {}).get('count', 0),
            )
            return {'ok': True, 'result': result}
        except Exception as e:
            _log.exception('编排 MIDI 失败')
            return {'ok': False, 'error': str(e)}

    def export_scripts(self, params, export_opts):
        try:
            res = self._midi.export_scripts(params, export_opts)
            if export_opts.get('out_dir'):
                self._config['default_out_dir'] = export_opts['out_dir']
                self._save_config()
            _log.info('导出脚本成功: %s (%d 个文件)', res.get('out_dir'), len(res.get('files') or []))
            return {'ok': True, 'export': res}
        except Exception as e:
            _log.exception('导出脚本失败')
            return {'ok': False, 'error': str(e)}

    def load_ps1_score(self, path):
        try:
            payload = load_ps1_as_score_payload(path)
            if not payload:
                _log.warning('无法作为 midi2game 乐谱解析: %s', path)
                return {'ok': False, 'error': '该文件不是可解析的 midi2game 乐谱格式，将作为外部脚本运行。'}
            return {'ok': True, 'score': payload}
        except Exception as e:
            _log.exception('解析 .ps1 乐谱失败 (%s)', path)
            return {'ok': False, 'error': str(e)}

    # ---------- 本机直接演奏 ----------

    def play_score_solo(self, score_payload, countdown=3.0, dry_run=False, origin='solo', score_key=''):
        try:
            _log.info(
                '调度本机独奏: title=%s inst=%s countdown=%s dry_run=%s origin=%s',
                (score_payload or {}).get('title', '独奏'),
                (score_payload or {}).get('instrument', ''),
                countdown,
                dry_run,
                origin,
            )
            self._sync.player.schedule_score(
                score_payload,
                delay_sec=float(countdown),
                label=score_payload.get('title', '独奏'),
                dry_run=bool(dry_run),
                origin=str(origin or 'solo'),
                score_key=str(score_key or ''),
            )
            return {'ok': True}
        except Exception as e:
            _log.exception('启动本机独奏失败')
            return {'ok': False, 'error': str(e)}

    def stop_local_play(self):
        self._sync.player.stop()
        return {'ok': True}

    # ---------- 双人合奏同步 ----------

    def poll_state(self, last_seq=0):
        seq, events = self._sync.get_events_since(int(last_seq or 0))
        return {
            'ok': True,
            'seq': seq,
            'events': events,
            'sync': self._sync.get_local_snapshot(),
        }

    def update_sync_settings(self, name=None, peer=None, port=None, f8_stop_both=None):
        try:
            ok, err = self._sync.update_config(name=name, peer=peer, port=port, f8_stop_both=f8_stop_both)
            self._config['name'] = self._sync.name
            self._config['peer'] = self._sync.peer
            self._config['port'] = self._sync.port
            self._config['f8_stop_both'] = self._sync.f8_stop_both
            self._save_config()
            return {'ok': ok, 'error': err, 'sync': self._sync.get_local_snapshot()}
        except Exception as e:
            _log.warning('更新联机配置失败: %s', e)
            return {'ok': False, 'error': str(e)}

    def bind_score(self, score_payload, source='workbench', score_key=''):
        try:
            desc = self._sync.bind_score(score_payload, source=source, score_key=score_key)
            return {'ok': True, 'desc': desc, 'sync': self._sync.get_local_snapshot()}
        except Exception as e:
            _log.warning('绑定乐谱失败: %s', e)
            return {'ok': False, 'error': str(e)}

    def bind_script(self, path, force_external=False):
        try:
            desc = self._sync.bind_script_file(path, force_external=bool(force_external))
            return {'ok': True, 'desc': desc, 'sync': self._sync.get_local_snapshot()}
        except Exception as e:
            _log.warning('绑定脚本失败 (%s): %s', path, e)
            return {'ok': False, 'error': str(e)}

    def get_bound_score(self):
        sc = self._sync.get_bound_score_payload()
        return {'ok': sc is not None, 'score': sc}

    def ping_peer(self, silent=False):
        try:
            snap = self._sync.ping_peer(samples=2 if silent else 4, silent=bool(silent))
            return {'ok': True, 'peer_status': snap}
        except Exception as e:
            if not silent:
                _log.warning('连接好友测速失败: %s', e)
            return {'ok': False, 'error': str(e)}

    def push_score_to_peer(self, score_payload):
        try:
            resp = self._sync.push_score_to_peer(score_payload)
            return {'ok': True, 'resp': resp, 'sync': self._sync.get_local_snapshot()}
        except Exception as e:
            _log.warning('推送乐谱失败: %s', e)
            return {'ok': False, 'error': str(e)}

    def toggle_ready(self, ready):
        val = self._sync.send_ready(bool(ready))
        return {'ok': True, 'ready': val}

    def sync_go(self, countdown=3.0, label='', dry_run=False):
        try:
            res = self._sync.send_sync_go(
                countdown=float(countdown),
                label=label,
                dry_run=bool(dry_run),
            )
            return {'ok': True, 'result': res}
        except Exception as e:
            _log.warning('同步起拍失败: %s', e)
            return {'ok': False, 'error': str(e)}

    def sync_stop_both(self):
        res = self._sync.send_stop_both()
        return {'ok': True, 'result': res}

    def send_chat(self, msg):
        try:
            entry = self._sync.send_chat(msg)
            return {'ok': True, 'entry': entry}
        except Exception as e:
            _log.warning('发送合奏消息失败: %s', e)
            return {'ok': False, 'error': str(e)}

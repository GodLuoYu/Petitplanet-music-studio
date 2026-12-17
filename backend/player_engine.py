# -*- coding: utf-8 -*-
"""
Windows 高精度硬件扫描码演奏引擎 + 管理员权限检测与重启。
支持:
  1. 内存 ScorePayload 零落地原生演奏 (<1ms 精度自旋对齐)
  2. 已有 midi2game .ps1/.bat 乐谱原生解析零延迟演奏
  3. 任意外部脚本 (.ps1/.bat/.py/.exe) 运行
  4. 全局 F8 急停 + 实时按键状态上报 (供前端 7 键圆盘同步高亮)
"""
import ctypes
from ctypes import wintypes
import os
import re
import subprocess
import sys
import threading
import time

from backend.logger import get_logger

_log = get_logger('player')


ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', wintypes.DWORD),
        ('wParamL', wintypes.WORD),
        ('wParamH', wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ('mi', MOUSEINPUT),
        ('ki', KEYBDINPUT),
        ('hi', HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ('type', wintypes.DWORD),
        ('u', _INPUT_UNION),
    ]


INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_F8 = 0x77

SCAN_MAP = {
    'ESC': (0x01, False), 'ESCAPE': (0x01, False),
    '1': (0x02, False), '2': (0x03, False), '3': (0x04, False), '4': (0x05, False),
    '5': (0x06, False), '6': (0x07, False), '7': (0x08, False), '8': (0x09, False),
    '9': (0x0A, False), '0': (0x0B, False), '-': (0x0C, False), '=': (0x0D, False),
    'BACKSPACE': (0x0E, False), 'TAB': (0x0F, False),
    'Q': (0x10, False), 'W': (0x11, False), 'E': (0x12, False), 'R': (0x13, False),
    'T': (0x14, False), 'Y': (0x15, False), 'U': (0x16, False), 'I': (0x17, False),
    'O': (0x18, False), 'P': (0x19, False), '[': (0x1A, False), ']': (0x1B, False),
    'ENTER': (0x1C, False), 'RETURN': (0x1C, False),
    'LCTRL': (0x1D, False), 'CTRL': (0x1D, False),
    'A': (0x1E, False), 'S': (0x1F, False), 'D': (0x20, False), 'F': (0x21, False),
    'G': (0x22, False), 'H': (0x23, False), 'J': (0x24, False), 'K': (0x25, False),
    'L': (0x26, False), ';': (0x27, False), "'": (0x28, False), '`': (0x29, False),
    'LSHIFT': (0x2A, False), 'SHIFT': (0x2A, False), '\\': (0x2B, False),
    'Z': (0x2C, False), 'X': (0x2D, False), 'C': (0x2E, False), 'V': (0x2F, False),
    'B': (0x30, False), 'N': (0x31, False), 'M': (0x32, False), ',': (0x33, False),
    '.': (0x34, False), '/': (0x35, False), 'RSHIFT': (0x36, False),
    'ALT': (0x38, False), 'LALT': (0x38, False),
    'SPACE': (0x39, False), 'CAPSLOCK': (0x3A, False),
    'F1': (0x3B, False), 'F2': (0x3C, False), 'F3': (0x3D, False), 'F4': (0x3E, False),
    'F5': (0x3F, False), 'F6': (0x40, False), 'F7': (0x41, False), 'F8': (0x42, False),
    'F9': (0x43, False), 'F10': (0x44, False), 'F11': (0x57, False), 'F12': (0x58, False),
    'UP': (0x48, True), 'DOWN': (0x50, True), 'LEFT': (0x4B, True), 'RIGHT': (0x4D, True),
    'INSERT': (0x52, True), 'DELETE': (0x53, True), 'HOME': (0x47, True),
    'END': (0x4F, True), 'PGUP': (0x49, True), 'PGDN': (0x51, True),
}

INSTRUMENT_KEYS = tuple('ASDFJKL')
INSTRUMENT_SCANS = [SCAN_MAP[k][0] for k in INSTRUMENT_KEYS]
SCAN_TO_INST_KEY = {SCAN_MAP[k][0]: k for k in INSTRUMENT_KEYS}

_IS_WIN = (os.name == 'nt')
if _IS_WIN:
    _user32 = ctypes.WinDLL('user32', use_last_error=True)
    _winmm = ctypes.WinDLL('winmm', use_last_error=True)
    _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    _user32.SendInput.restype = wintypes.UINT
    _user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _winmm.timeBeginPeriod(1)


def is_admin():
    if not _IS_WIN:
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """请求 UAC 以管理员权限重新启动当前应用。"""
    if not _IS_WIN:
        return False
    if getattr(sys, 'frozen', False):
        exe = sys.executable
        params = ' '.join(f'"{a}"' for a in sys.argv[1:])
    else:
        exe = sys.executable
        script = os.path.abspath(sys.argv[0])
        rest = [script] + sys.argv[1:]
        params = ' '.join(f'"{a}"' for a in rest)
    ret = ctypes.windll.shell32.ShellExecuteW(None, 'runas', exe, params, os.getcwd(), 1)
    return ret > 32


def is_f8_pressed():
    if not _IS_WIN:
        return False
    return bool(_user32.GetAsyncKeyState(VK_F8) & 0x8000)


def send_scan_batch(items, dry_run=False):
    """items: [(scan_code, is_up, is_ext)]"""
    if dry_run or not _IS_WIN or not items:
        return
    n = len(items)
    arr = (INPUT * n)()
    for i, (sc, is_up, is_ext) in enumerate(items):
        flags = KEYEVENTF_SCANCODE
        if is_ext:
            flags |= KEYEVENTF_EXTENDEDKEY
        if is_up:
            flags |= KEYEVENTF_KEYUP
        arr[i].type = INPUT_KEYBOARD
        arr[i].u.ki.wVk = 0
        arr[i].u.ki.wScan = sc
        arr[i].u.ki.dwFlags = flags
    _user32.SendInput(n, arr, ctypes.sizeof(INPUT))


def release_instrument_keys(dry_run=False):
    send_scan_batch([(sc, True, False) for sc in INSTRUMENT_SCANS], dry_run=dry_run)


def compile_score_payload(score_payload):
    """
    将标准 ScorePayload 编译为零延迟可执行批次:
      score_payload: {
        title, instrument ('flute'|'uke'), notes: [[ms, key, dur], ...],
        playback: {speed, min_press_ms, max_press_ms, use_note_len, chord_stagger_ms, retrigger_gap_ms}
      }
    """
    pb = score_payload.get('playback') or {}
    speed = max(0.1, float(pb.get('speed', 1.0)))
    min_press = float(pb.get('min_press_ms', 35.0))
    max_press = float(pb.get('max_press_ms', 1200.0))
    use_len = bool(pb.get('use_note_len', True))
    stagger = float(pb.get('chord_stagger_ms', 0.0))
    retrigger_gap = float(pb.get('retrigger_gap_ms', 20.0))

    raw_notes = []
    for item in (score_payload.get('notes') or []):
        if len(item) < 2:
            continue
        ms = float(item[0]) / speed
        key = str(item[1]).upper()
        if key not in SCAN_MAP:
            continue
        dur = (float(item[2]) / speed) if len(item) >= 3 else min_press
        if not use_len:
            dur = min_press
        dur = max(min_press, min(max_press, dur))
        raw_notes.append((ms, key, dur))

    if not raw_notes:
        return None

    raw_notes.sort(key=lambda x: x[0])

    # 同拍多音错开
    notes = []
    prev_ms = -1e9
    chord_idx = 0
    for ms, key, dur in raw_notes:
        if abs(ms - prev_ms) < 1.0:
            chord_idx += 1
        else:
            prev_ms = ms
            chord_idx = 0
        notes.append((ms + chord_idx * stagger, key, dur))

    # 独立按键 Down / Up 时间线
    last_by_key = {}
    timeline = []
    for t_on, key, dur in notes:
        t_off = t_on + dur
        if key in last_by_key:
            prev = last_by_key[key]
            if prev[1] > t_on - retrigger_gap:
                prev[1] = max(prev[0] + 15.0, t_on - retrigger_gap)
        rec = [t_on, t_off, key]
        last_by_key[key] = rec
        timeline.append(rec)

    actions = []
    for t_on, t_off, key in timeline:
        sc, is_ext = SCAN_MAP[key]
        actions.append((t_on, 1, sc, False, is_ext))  # Down
        actions.append((t_off, 0, sc, True, is_ext))  # Up (同时刻先 Up 再 Down)
    actions.sort(key=lambda x: (x[0], x[1]))

    batches = []
    for t_ms, _, sc, is_up, is_ext in actions:
        if batches and abs(t_ms - batches[-1][0]) < 1.0:
            batches[-1][1].append((sc, is_up, is_ext))
        else:
            batches.append((t_ms, [(sc, is_up, is_ext)]))

    end_ms = max(t_off for _, t_off, _ in timeline)
    return {
        'title': score_payload.get('title') or '未命名乐谱',
        'instrument': score_payload.get('instrument', 'flute'),
        'batches': batches,
        'note_count': len(notes),
        'lead_ms': notes[0][0],
        'end_ms': end_ms,
        'payload': score_payload,
    }


def resolve_score_ps1(path):
    p = os.path.abspath(path)
    if p.lower().endswith('.bat'):
        cand = p[:-4] + '.ps1'
        if os.path.isfile(cand):
            return cand
    return p


def load_ps1_as_score_payload(path):
    """读取 midi2game.py 生成的 .ps1/.bat，转为标准 ScorePayload（也可直接供前端试听与推送）。"""
    ps1_path = resolve_score_ps1(path)
    if not ps1_path.lower().endswith('.ps1') or not os.path.isfile(ps1_path):
        return None
    try:
        with open(ps1_path, 'r', encoding='utf-8-sig', errors='replace') as f:
            text = f.read()
    except OSError:
        return None

    m_data = re.search(r'\$DATA\s*=\s*@"\s*(.*?)\s*"@', text, re.S)
    if not m_data:
        return None
    cleaned_lines = [line.split('#', 1)[0] for line in m_data.group(1).splitlines()]
    tokens = ' '.join(cleaned_lines).split()
    if not tokens or ':' not in tokens[0]:
        return None

    def _num(var, default):
        m = re.search(rf'\${var}\s*=\s*([0-9.]+)', text)
        return float(m.group(1)) if m else default

    def _bool(var, default):
        m = re.search(rf'\${var}\s*=\s*\$(true|false)', text, re.I)
        return (m.group(1).lower() == 'true') if m else default

    playback = {
        'speed': max(0.1, _num('SPEED', 1.0)),
        'countdown': _num('COUNTDOWN', 3.0),
        'min_press_ms': _num('MIN_PRESS_MS', 35.0),
        'max_press_ms': _num('MAX_PRESS_MS', 1200.0),
        'use_note_len': _bool('USE_NOTE_LEN', True),
        'chord_stagger_ms': _num('CHORD_STAGGER_MS', 0.0),
        'retrigger_gap_ms': _num('RETRIGGER_GAP_MS', 20.0),
    }

    first_line = text.splitlines()[0].lstrip('#').strip() if text.splitlines() else os.path.basename(ps1_path)
    low_title = (first_line + ' ' + os.path.basename(ps1_path)).lower()
    instrument = 'uke' if ('尤克里里' in low_title or 'uke' in low_title) else 'flute'

    notes = []
    for tok in tokens:
        parts = tok.split(':')
        if len(parts) < 2:
            continue
        ms = float(parts[0])
        key = parts[1].upper()
        if key not in SCAN_MAP:
            continue
        dur = float(parts[2]) if len(parts) >= 3 else playback['min_press_ms']
        notes.append([ms, key, dur])

    if not notes:
        return None

    return {
        'title': first_line,
        'song_name': os.path.splitext(os.path.basename(ps1_path))[0],
        'instrument': instrument,
        'duet': '合奏' in first_line,
        'source_path': ps1_path,
        'notes': notes,
        'playback': playback,
    }


class PlaybackEngine:
    """管理本机的精确倒计时、原生演奏、外部脚本执行、F8 急停与实时状态反馈。"""

    def __init__(self, on_log=None, on_f8_stop=None):
        self._lock = threading.RLock()
        self._on_log = on_log or (lambda level, msg: None)
        self._on_f8_stop = on_f8_stop

        self._stop_ev = threading.Event()
        self._thread = None
        self._proc = None

        self.state = 'idle'  # 'idle' | 'countdown' | 'playing'
        self.label = ''
        self.instrument = 'flute'
        self.origin = ''
        self.score_key = ''
        self.dry_run = False
        self.target_mono = 0.0
        self.play_start_mono = 0.0
        self.total_ms = 0.0
        self.active_keys = set()
        self.note_count = 0

    def get_snapshot(self):
        with self._lock:
            now = time.perf_counter()
            rem_sec = max(0.0, self.target_mono - now) if self.state == 'countdown' else 0.0
            elapsed_ms = max(0.0, (now - self.play_start_mono) * 1000.0) if self.state == 'playing' else 0.0
            return {
                'state': self.state,
                'label': self.label,
                'instrument': self.instrument,
                'origin': self.origin,
                'score_key': self.score_key,
                'dry_run': self.dry_run,
                'countdown_rem': round(rem_sec, 2),
                'elapsed_ms': round(elapsed_ms, 1),
                'total_ms': round(self.total_ms, 1),
                'active_keys': sorted(self.active_keys),
                'note_count': self.note_count,
            }

    def stop(self, quiet=False):
        with self._lock:
            self._stop_ev.set()
            proc = self._proc
            self._proc = None
            was_busy = (self.state != 'idle')
            self.state = 'idle'
            self.active_keys.clear()
            dry = self.dry_run
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        release_instrument_keys(dry_run=dry)
        if was_busy and not quiet:
            self._on_log('warn', '已停止当前演奏/倒计时并释放全部按键。')

    def _precise_wait(self, target_mono, stop_ev, track_f8=True):
        while True:
            if stop_ev.is_set():
                return False, False
            if track_f8 and is_f8_pressed():
                stop_ev.set()
                return False, True
            rem = target_mono - time.perf_counter()
            if rem <= 0:
                return True, False
            if rem > 0.015:
                time.sleep(min(0.01, rem - 0.005))
            elif rem > 0.002:
                time.sleep(0.001)

    def schedule_score(self, score_payload, delay_sec=3.0, label='', dry_run=False, origin='', score_key=''):
        compiled = compile_score_payload(score_payload)
        if not compiled:
            raise ValueError('乐谱没有任何可演奏的音符。')
        self.stop(quiet=True)

        stop_ev = threading.Event()
        target_mono = time.perf_counter() + max(0.0, float(delay_sec))
        lbl = label or compiled['title']

        with self._lock:
            self._stop_ev = stop_ev
            self.state = 'countdown' if delay_sec > 0.05 else 'playing'
            self.label = lbl
            self.instrument = compiled['instrument']
            self.origin = str(origin or '')
            self.score_key = str(score_key or '')
            self.dry_run = bool(dry_run)
            self.target_mono = target_mono
            self.play_start_mono = target_mono
            self.total_ms = compiled['end_ms']
            self.note_count = compiled['note_count']
            self.active_keys.clear()

        def _worker():
            f8_triggered = False
            try:
                ok, f8_triggered = self._precise_wait(target_mono, stop_ev)
                if not ok:
                    if f8_triggered:
                        self._on_log('warn', f'检测到 F8，已取消倒计时：{lbl}')
                    return

                with self._lock:
                    if stop_ev.is_set():
                        return
                    self.state = 'playing'
                    self.play_start_mono = target_mono

                tag = ' [演练 DryRun]' if dry_run else ''
                self._on_log('info', f'开始演奏：{lbl}（{compiled["note_count"]} 音）{tag}')

                for t_ms, batch in compiled['batches']:
                    target = target_mono + (t_ms / 1000.0)
                    ok, f8_triggered = self._precise_wait(target, stop_ev)
                    if not ok:
                        if f8_triggered:
                            self._on_log('warn', f'检测到 F8，已中断演奏：{lbl}')
                        return
                    send_scan_batch(batch, dry_run=dry_run)
                    with self._lock:
                        for sc, is_up, _ in batch:
                            k = SCAN_TO_INST_KEY.get(sc)
                            if k:
                                if is_up:
                                    self.active_keys.discard(k)
                                else:
                                    self.active_keys.add(k)

                self._on_log('success', f'演奏完成：{lbl}')
            except Exception as e:
                _log.exception('演奏线程异常 (%s)', lbl)
                self._on_log('error', f'演奏异常中断：{e}')
            finally:
                release_instrument_keys(dry_run=dry_run)
                with self._lock:
                    if self._stop_ev is stop_ev:
                        self.state = 'idle'
                        self.active_keys.clear()
                if f8_triggered and self._on_f8_stop:
                    self._on_f8_stop()

        t = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._thread = t
        t.start()
        return target_mono

    def schedule_external_script(self, script_path, delay_sec=3.0, label='', dry_run=False):
        p = os.path.abspath(script_path)
        if not os.path.isfile(p):
            raise FileNotFoundError(f'找不到外部脚本: {p}')
        self.stop(quiet=True)

        stop_ev = threading.Event()
        target_mono = time.perf_counter() + max(0.0, float(delay_sec))
        lbl = label or os.path.basename(p)

        with self._lock:
            self._stop_ev = stop_ev
            self.state = 'countdown' if delay_sec > 0.05 else 'playing'
            self.label = lbl
            self.instrument = 'flute'
            self.origin = 'external'
            self.score_key = ''
            self.dry_run = bool(dry_run)
            self.target_mono = target_mono
            self.play_start_mono = target_mono
            self.total_ms = 0.0
            self.note_count = 0
            self.active_keys.clear()

        def _worker():
            f8_triggered = False
            try:
                ok, f8_triggered = self._precise_wait(target_mono, stop_ev)
                if not ok:
                    return
                with self._lock:
                    self.state = 'playing'
                if dry_run:
                    self._on_log('success', f'准点触发外部脚本（演练模式未实际运行）：{lbl}')
                    return
                ext = os.path.splitext(p)[1].lower()
                if ext == '.ps1':
                    cmd = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', p]
                elif ext in ('.bat', '.cmd'):
                    cmd = ['cmd', '/c', p]
                elif ext == '.py':
                    cmd = [sys.executable, p]
                else:
                    cmd = [p]
                self._on_log('info', f'启动外部脚本：{lbl}')
                proc = subprocess.Popen(cmd, cwd=os.path.dirname(p) or None)
                with self._lock:
                    self._proc = proc
                while proc.poll() is None:
                    if stop_ev.is_set() or is_f8_pressed():
                        if is_f8_pressed():
                            f8_triggered = True
                        stop_ev.set()
                        proc.terminate()
                        self._on_log('warn', f'已停止外部脚本：{lbl}')
                        return
                    time.sleep(0.05)
                self._on_log('success', f'外部脚本执行结束：{lbl}（退出码 {proc.returncode}）')
            except Exception as e:
                self._on_log('error', f'外部脚本运行失败：{e}')
            finally:
                with self._lock:
                    self._proc = None
                    if self._stop_ev is stop_ev:
                        self.state = 'idle'
                if f8_triggered and self._on_f8_stop:
                    self._on_f8_stop()

        t = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._thread = t
        t.start()
        return target_mono

# -*- coding: utf-8 -*-
"""
星布谷地乐坊 · 局域网 / ZeroTier 双人合奏双向 HTTP 同步服务。
新软件统一 JSON 协议:
  - GET  /api/ping       测速与状态交换 (昵称、就绪状态、当前绑定声部/动作)
  - POST /api/push_score 一键推送乐谱给好友并自动绑定 (免手动传文件)
  - POST /api/trigger    RTT 延迟补偿双向精准同步起拍 (乐谱 / 外部脚本)
  - POST /api/stop       双向急停
  - POST /api/ready      同步就绪状态灯
  - POST /api/chat       合奏快捷消息 / 聊天
"""
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socket
import statistics
import threading
import time
import urllib.error
import urllib.request

from backend.logger import get_logger
from backend.player_engine import (
    PlaybackEngine,
    load_ps1_as_score_payload,
)

_log = get_logger('sync')


APP_ID = 'starvalley-music-studio'
APP_VERSION = '1.0.0'
DEFAULT_PORT = 18765
DEFAULT_PEER = ''


def normalize_peer(peer_str, default_port=DEFAULT_PORT):
    s = str(peer_str or '').strip()
    if not s:
        return ''
    s = re.sub(r'^https?://', '', s, flags=re.I).rstrip('/')
    if ':' not in s:
        return f'{s}:{default_port}'
    return s


def get_local_ips():
    ips = set()
    try:
        for res in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = res[4][0]
            if not ip.startswith('127.'):
                ips.add(ip)
    except OSError:
        pass
    # 优先把 ZeroTier 常见网段 192.168.192.x 排在第一位
    return sorted(ips, key=lambda x: (0 if x.startswith('192.168.192.') else 1, x))


class DuetSyncService:
    """管理本机绑定动作、HTTP 监听服务端、对端通信与同步事件日志。"""

    def __init__(self, port=DEFAULT_PORT, peer=DEFAULT_PEER, name=''):
        self.lock = threading.RLock()
        self.port = int(port or DEFAULT_PORT)
        self.peer = normalize_peer(peer, self.port) if peer else ''
        self.name = (name or '').strip() or socket.gethostname()
        self.ready = False
        self.f8_stop_both = True

        # 本机当前绑定动作: 'none' | 'score' | 'script'
        self.action_type = 'none'
        self.bound_score = None      # ScorePayload dict
        self.bound_source = ''       # 'workbench' | 'pushed' | 'file'
        self.bound_sender = ''       # 若为好友推送，记录发送者昵称
        self.bound_score_key = ''    # 若来自工坊编排，记录对应工坊版本键
        self.script_path = ''

        # 对端最近一次已知状态
        self.peer_status = {
            'online': False,
            'name': '',
            'ready': False,
            'action_summary': '未连接',
            'score_meta': None,
            'playback_state': 'idle',
            'rtt_ms': None,
            'min_rtt_ms': None,
            'max_rtt_ms': None,
            'last_seen': 0.0,
            'error': '',
        }

        # 事件流 & 聊天记录 (线程安全环形缓冲)
        self._event_seq = 0
        self._events = deque(maxlen=150)
        self._chats = deque(maxlen=80)

        self._server = None
        self._server_thread = None
        self.server_error = ''

        self.player = PlaybackEngine(
            on_log=self._add_log,
            on_f8_stop=self._handle_local_f8_stop,
        )

    # ---------- 日志与事件 ----------

    def _now_str(self):
        return time.strftime('%H:%M:%S')

    def _push_event(self, kind, payload):
        with self.lock:
            self._event_seq += 1
            ev = {
                'seq': self._event_seq,
                'time': self._now_str(),
                'kind': kind,
                'payload': payload,
            }
            self._events.append(ev)
            return ev

    def _add_log(self, level, text):
        self._push_event('log', {'level': level, 'text': text})
        lvl = str(level or 'info').lower()
        if lvl == 'error':
            _log.error('%s', text)
        elif lvl == 'warn':
            _log.warning('%s', text)
        else:
            _log.info('%s', text)

    def _handle_local_f8_stop(self):
        with self.lock:
            should_broadcast = self.f8_stop_both and bool(self.peer)
        if should_broadcast:
            threading.Thread(target=self._notify_peer_stop_silent, daemon=True).start()

    def _notify_peer_stop_silent(self):
        with self.lock:
            peer = self.peer
            name = self.name
        if not peer:
            return
        try:
            self._http_json(peer, 'POST', '/api/stop', {'from': name, 'reason': 'F8'}, timeout=1.2)
            self._add_log('warn', 'F8 急停已同步通知好友停止。')
        except Exception:
            pass

    def get_events_since(self, last_seq=0):
        with self.lock:
            items = [e for e in self._events if e['seq'] > last_seq]
            return self._event_seq, items

    # ---------- 本机动作绑定 ----------

    def bind_score(self, score_payload, source='workbench', sender='', score_key=''):
        if not score_payload or not score_payload.get('notes'):
            raise ValueError('乐谱数据为空，无法绑定。')
        with self.lock:
            self.action_type = 'score'
            self.bound_score = score_payload
            self.bound_source = source
            self.bound_sender = sender
            self.bound_score_key = str(score_key or '') if source == 'workbench' else ''
            self.script_path = score_payload.get('source_path', '')
        desc = self.describe_action()
        self._add_log('info', f'已绑定本机声部：{desc}')
        return desc

    def bind_script_file(self, path, force_external=False):
        ap = os.path.abspath(path)
        if not os.path.isfile(ap):
            raise FileNotFoundError(f'找不到脚本文件: {ap}')
        if not force_external:
            parsed = load_ps1_as_score_payload(ap)
            if parsed is not None:
                return self.bind_score(parsed, source='file')
        with self.lock:
            self.action_type = 'script'
            self.bound_score = None
            self.bound_source = 'external'
            self.bound_sender = ''
            self.bound_score_key = ''
            self.script_path = ap
        desc = self.describe_action()
        self._add_log('info', f'已绑定外部脚本：{desc}')
        return desc

    def get_bound_score_meta(self):
        with self.lock:
            if self.action_type != 'score' or not self.bound_score:
                return None
            sc = self.bound_score
            notes = sc.get('notes') or []
            speed = max(0.1, float((sc.get('playback') or {}).get('speed', 1.0)))
            lead_ms = float(notes[0][0]) / speed if notes else 0.0
            end_ms = max((float(n[0]) + (float(n[2]) if len(n) >= 3 else 35.0) for n in notes), default=0.0) / speed
            return {
                'title': sc.get('title', '未命名乐谱'),
                'instrument': sc.get('instrument', 'flute'),
                'note_count': len(notes),
                'lead_sec': round(lead_ms / 1000.0, 2),
                'duration_sec': round(end_ms / 1000.0, 1),
                'duet': bool(sc.get('duet', False)),
                'source': self.bound_source,
                'sender': self.bound_sender,
                'key_summary': sc.get('key_summary', ''),
                'slice_desc': sc.get('slice_desc', ''),
            }

    def describe_action(self):
        with self.lock:
            atype = self.action_type
            sc = self.bound_score
            spath = self.script_path
            source = self.bound_source
            sender = self.bound_sender
        if atype == 'score' and sc:
            notes = sc.get('notes') or []
            inst_cn = '尤克里里' if sc.get('instrument') == 'uke' else '笛子'
            tag = f' [来自 {sender}]' if (source == 'pushed' and sender) else ''
            return f'{sc.get("title", "未命名")}（{inst_cn} · {len(notes)} 音）{tag}'
        if atype == 'script' and spath:
            return f'外部脚本：{os.path.basename(spath)}'
        return '尚未绑定乐谱或脚本'

    def get_local_snapshot(self):
        pb = self.player.get_snapshot()
        score_meta = self.get_bound_score_meta()
        action_summary = self.describe_action()
        with self.lock:
            return {
                'name': self.name,
                'port': self.port,
                'peer': self.peer,
                'ready': self.ready,
                'f8_stop_both': self.f8_stop_both,
                'local_ips': get_local_ips(),
                'server_running': self._server is not None,
                'server_error': self.server_error,
                'action_type': self.action_type,
                'action_summary': action_summary,
                'score_meta': score_meta,
                'bound_score_key': self.bound_score_key,
                'script_path': self.script_path,
                'peer_status': dict(self.peer_status),
                'playback': pb,
                'chats': list(self._chats),
            }

    def get_bound_score_payload(self):
        with self.lock:
            return self.bound_score if self.action_type == 'score' else None

    # ---------- HTTP 服务端生命周期 ----------

    def start_server(self, port=None):
        if port is not None:
            self.port = int(port)
        self.stop_server()
        try:
            srv = ThreadingHTTPServer(('0.0.0.0', self.port), self._make_handler())
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            with self.lock:
                self._server = srv
                self._server_thread = t
                self.server_error = ''
            self._add_log('info', f'合奏同步服务已监听端口 {self.port}')
            return True, ''
        except OSError as e:
            err = f'端口 {self.port} 监听失败：{e}'
            with self.lock:
                self.server_error = err
            self._add_log('error', err)
            return False, err

    def stop_server(self):
        with self.lock:
            srv = self._server
            self._server = None
            self._server_thread = None
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass

    def update_config(self, name=None, peer=None, port=None, f8_stop_both=None):
        restart_needed = False
        with self.lock:
            if name is not None and str(name).strip():
                self.name = str(name).strip()
            if peer is not None:
                new_peer = normalize_peer(peer, int(port or self.port)) if str(peer).strip() else ''
                if new_peer != self.peer:
                    self.peer = new_peer
                    self.peer_status['online'] = False
                    self.peer_status['error'] = ''
            if f8_stop_both is not None:
                self.f8_stop_both = bool(f8_stop_both)
            if port is not None:
                p = int(port)
                if 1024 <= p <= 65535 and p != self.port:
                    self.port = p
                    restart_needed = True
        if restart_needed:
            return self.start_server(self.port)
        return True, ''

    # ---------- 执行本地动作 ----------

    def execute_local_action(self, delay_sec=3.0, label='', dry_run=False):
        with self.lock:
            atype = self.action_type
            score = self.bound_score
            spath = self.script_path
            bsource = self.bound_source
            bkey = self.bound_score_key

        if atype == 'score' and score:
            self.player.schedule_score(
                score,
                delay_sec=delay_sec,
                label=label or score.get('title', '演奏'),
                dry_run=dry_run,
                origin=f'duet:{bsource or "score"}',
                score_key=bkey if bsource == 'workbench' else '',
            )
            return True
        if atype == 'script' and spath:
            self.player.schedule_external_script(spath, delay_sec=delay_sec, label=label, dry_run=dry_run)
            return True

        self._add_log('warn', '倒计时启动失败：本机尚未绑定乐谱或脚本。')
        return False

    # ---------- HTTP 客户端 (向好友发送指令) ----------

    def _http_json(self, peer_addr, method, endpoint, payload=None, timeout=2.8):
        url = f'http://{peer_addr}{endpoint}'
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={'Content-Type': 'application/json; charset=utf-8'} if data is not None else {},
        )
        # 绕过 Clash/V2Ray 等系统代理，保证局域网 / ZeroTier 直连
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        t0 = time.perf_counter()
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode('utf-8', errors='replace')
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            return (json.loads(body) if body else {}), rtt_ms

    def ping_peer(self, samples=4, silent=False):
        with self.lock:
            peer = self.peer
        if not peer:
            raise ValueError('请先填写好友的局域网 / ZeroTier IP 地址。')
        rtts = []
        info = {}
        try:
            for i in range(max(1, samples)):
                info, rtt = self._http_json(peer, 'GET', '/api/ping', timeout=2.0)
                rtts.append(rtt)
                if i + 1 < samples:
                    time.sleep(0.015)
        except Exception as e:
            with self.lock:
                self.peer_status['online'] = False
                self.peer_status['error'] = str(e)
            if not silent:
                self._add_log('error', f'连接好友 ({peer}) 失败：{e}')
            raise

        med_rtt = statistics.median(rtts)
        mn_rtt = min(rtts)
        mx_rtt = max(rtts)
        with self.lock:
            self.peer_status = {
                'online': True,
                'name': info.get('name', peer),
                'ready': bool(info.get('ready', False)),
                'action_summary': info.get('action_summary', '?'),
                'score_meta': info.get('score_meta'),
                'playback_state': info.get('playback_state', 'idle'),
                'rtt_ms': round(med_rtt, 1),
                'min_rtt_ms': round(mn_rtt, 1),
                'max_rtt_ms': round(mx_rtt, 1),
                'last_seen': time.time(),
                'error': '',
            }
            snap = dict(self.peer_status)

        if not silent:
            self._add_log(
                'success',
                f'好友 {snap["name"]} 在线 | RTT={med_rtt:.1f}ms (单程约 {med_rtt/2:.1f}ms) | 声部：{snap["action_summary"]}',
            )
        return snap

    def push_score_to_peer(self, score_payload, auto_bind=True):
        with self.lock:
            peer = self.peer
            my_name = self.name
        if not peer:
            raise ValueError('请先设置好友 IP 地址。')
        if not score_payload or not score_payload.get('notes'):
            raise ValueError('要推送的乐谱为空。')

        payload = {
            'from': my_name,
            'auto_bind': bool(auto_bind),
            'score': score_payload,
        }
        resp, rtt = self._http_json(peer, 'POST', '/api/push_score', payload=payload, timeout=5.0)
        with self.lock:
            self.peer_status['online'] = True
            self.peer_status['name'] = resp.get('name', self.peer_status.get('name') or peer)
            self.peer_status['action_summary'] = resp.get('action_summary', score_payload.get('title', ''))
            self.peer_status['score_meta'] = resp.get('score_meta')
            self.peer_status['rtt_ms'] = round(rtt, 1)
            self.peer_status['last_seen'] = time.time()
            self.peer_status['error'] = ''

        inst_cn = '尤克里里' if score_payload.get('instrument') == 'uke' else '笛子'
        self._add_log(
            'success',
            f'已推送乐谱给 {resp.get("name", peer)}：{score_payload.get("title")}（{inst_cn} · {len(score_payload["notes"])} 音，{rtt:.0f}ms）',
        )
        return resp

    def send_ready(self, ready):
        with self.lock:
            self.ready = bool(ready)
            peer = self.peer
            my_name = self.name
        if peer:
            try:
                self._http_json(peer, 'POST', '/api/ready', {'from': my_name, 'ready': self.ready}, timeout=1.5)
            except Exception:
                pass
        self._add_log('info', '本机已切换为：已就绪 ✓' if self.ready else '已取消就绪状态')
        return self.ready

    def send_sync_go(self, countdown=3.0, label='', dry_run=False):
        with self.lock:
            peer = self.peer
            my_name = self.name
            local_ready_action = (self.action_type != 'none')
        if not peer:
            raise ValueError('请先填写好友 IP 地址。')
        if not local_ready_action:
            raise ValueError('本机尚未绑定乐谱或脚本，请先在工坊载入或绑定一个乐谱。')

        # 发起前实测 3 次 RTT 以获得准确单程延迟补偿
        snap = self.ping_peer(samples=3, silent=True)
        med_rtt = snap['rtt_ms'] or 0.0
        one_way_ms = med_rtt / 2.0
        cd = max(0.5, min(30.0, float(countdown)))
        sync_label = label or '双人同步合奏'

        payload = {
            'from': my_name,
            'countdown': cd,
            'one_way_ms': round(one_way_ms, 2),
            'label': sync_label,
            'dry_run': bool(dry_run),
        }

        t_send = time.perf_counter()
        resp, _ = self._http_json(peer, 'POST', '/api/trigger', payload=payload, timeout=2.5)
        elapsed = time.perf_counter() - t_send
        local_delay = max(0.0, cd - elapsed)

        self._add_log(
            'success',
            f'发起双向同步：{resp.get("name", peer)} 已确认（RTT={med_rtt:.1f}ms，单程补偿 {one_way_ms:.1f}ms），{cd:.1f} 秒后起拍！',
        )
        self.execute_local_action(
            delay_sec=local_delay,
            label=sync_label,
            dry_run=dry_run,
        )
        return {
            'ok': True,
            'peer_name': resp.get('name', peer),
            'rtt_ms': med_rtt,
            'one_way_ms': round(one_way_ms, 1),
            'local_delay': round(local_delay, 3),
        }

    def send_stop_both(self):
        self.player.stop(quiet=True)
        with self.lock:
            peer = self.peer
            my_name = self.name
        peer_ok = False
        if peer:
            try:
                resp, rtt = self._http_json(peer, 'POST', '/api/stop', {'from': my_name}, timeout=1.5)
                peer_ok = True
                self._add_log('warn', f'双向急停：本机与 {resp.get("name", peer)} 均已停止（{rtt:.0f}ms）。')
            except Exception as e:
                self._add_log('warn', f'本机已停止（通知好友失败：{e}）。')
        else:
            self._add_log('warn', '已停止本机演奏。')
        return {'ok': True, 'peer_stopped': peer_ok}

    def send_chat(self, text):
        msg = str(text or '').strip()
        if not msg:
            return None
        with self.lock:
            peer = self.peer
            my_name = self.name
        if not peer:
            raise ValueError('请先填写好友 IP 地址。')
        resp, rtt = self._http_json(peer, 'POST', '/api/chat', {'from': my_name, 'msg': msg}, timeout=2.0)
        entry = {
            'time': self._now_str(),
            'sender': my_name,
            'self': True,
            'msg': msg,
            'rtt_ms': round(rtt, 0),
        }
        with self.lock:
            self._chats.append(entry)
        self._push_event('chat', entry)
        return entry

    # ---------- HTTP 请求处理器 ----------

    def _make_handler(self):
        svc = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, code, obj):
                raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self):
                ln = int(self.headers.get('Content-Length', '0') or '0')
                if ln <= 0:
                    return {}
                raw = self.rfile.read(ln).decode('utf-8', errors='replace')
                return json.loads(raw) if raw.strip() else {}

            def do_GET(self):
                route = self.path.split('?')[0]
                if route == '/api/ping':
                    pb = svc.player.get_snapshot()
                    self._send_json(200, {
                        'ok': True,
                        'app': APP_ID,
                        'version': APP_VERSION,
                        'name': svc.name,
                        'ready': svc.ready,
                        'action_summary': svc.describe_action(),
                        'score_meta': svc.get_bound_score_meta(),
                        'playback_state': pb['state'],
                        'port': svc.port,
                    })
                    return
                self._send_json(404, {'ok': False, 'error': 'not found'})

            def do_POST(self):
                route = self.path.split('?')[0]
                try:
                    body = self._read_json()
                except Exception as e:
                    self._send_json(400, {'ok': False, 'error': f'invalid json: {e}'})
                    return

                sender = body.get('from') or self.client_address[0]

                if route == '/api/push_score':
                    score = body.get('score')
                    if not score or not score.get('notes'):
                        self._send_json(400, {'ok': False, 'error': 'empty score'})
                        return
                    svc.bind_score(score, source='pushed', sender=sender)
                    # 若尚未填好友 IP，可方便提示发送方 IP
                    svc._push_event('score_pushed', {
                        'from': sender,
                        'from_ip': self.client_address[0],
                        'title': score.get('title', '未命名乐谱'),
                        'instrument': score.get('instrument', 'flute'),
                        'note_count': len(score.get('notes') or []),
                        'score': score,
                    })
                    self._send_json(200, {
                        'ok': True,
                        'name': svc.name,
                        'action_summary': svc.describe_action(),
                        'score_meta': svc.get_bound_score_meta(),
                    })
                    return

                if route == '/api/trigger':
                    cd = float(body.get('countdown', 3.0))
                    one_way_ms = float(body.get('one_way_ms', 0.0))
                    label = body.get('label', '双人同步合奏')
                    dry = bool(body.get('dry_run', False))
                    adj_delay = max(0.0, cd - one_way_ms / 1000.0)
                    svc._add_log(
                        'success',
                        f'收到 {sender} 的同步信号：{cd:.1f}s 倒计时（已补偿单程 -{one_way_ms:.1f}ms -> {adj_delay:.3f}s）',
                    )
                    svc.execute_local_action(
                        delay_sec=adj_delay,
                        label=label,
                        dry_run=dry,
                    )
                    self._send_json(200, {
                        'ok': True,
                        'name': svc.name,
                        'action_summary': svc.describe_action(),
                        'adjusted_delay': round(adj_delay, 4),
                    })
                    return

                if route == '/api/stop':
                    svc.player.stop(quiet=True)
                    reason = body.get('reason', '')
                    suffix = f'（{reason}）' if reason else ''
                    svc._add_log('warn', f'收到 {sender} 的远程急停信号{suffix}，已停止并释放按键。')
                    self._send_json(200, {'ok': True, 'name': svc.name})
                    return

                if route == '/api/ready':
                    r = bool(body.get('ready', False))
                    with svc.lock:
                        svc.peer_status['online'] = True
                        svc.peer_status['name'] = sender
                        svc.peer_status['ready'] = r
                        svc.peer_status['last_seen'] = time.time()
                    svc._add_log('info', f'好友 {sender} {"已就绪 ✓" if r else "取消了就绪状态"}')
                    self._send_json(200, {'ok': True, 'name': svc.name})
                    return

                if route == '/api/chat':
                    msg = str(body.get('msg', '')).strip()
                    entry = {
                        'time': svc._now_str(),
                        'sender': sender,
                        'self': False,
                        'msg': msg,
                    }
                    with svc.lock:
                        svc._chats.append(entry)
                    svc._push_event('chat', entry)
                    self._send_json(200, {'ok': True, 'name': svc.name})
                    return

                self._send_json(404, {'ok': False, 'error': 'not found'})

        return Handler

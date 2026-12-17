# -*- coding: utf-8 -*-
"""
MIDI -> 星布谷地游戏乐器自动弹奏脚本生成器 (仅使用 Python 标准库, 无需 pip)

用法示例:
    python midi2game.py "<MIDI路径>" [输出曲名] [选项]          # 默认自动导出约 40s 精华短版 + 自动借调降折返
    python midi2game.py "<MIDI路径>" --info                     # 查看轨道、分段、折返与最佳借调建议
    python midi2game.py "<MIDI路径>" -I                         # 交互式向导选择导出
    python midi2game.py "<MIDI路径>" 天空之城 --full            # 导出整首全曲
    python midi2game.py "<MIDI路径>" 天空之城 --bars 1-17 -i flute --suffix 主歌

默认会自动创建 <输出曲名> 文件夹，并在其中生成可直接双击运行的 .bat / .ps1 脚本:
    <曲名>/<曲名>_笛子.ps1 / .bat     -> 1~7 笛子单音旋律 (自动识别主旋律轨并过滤伴奏干扰)
    <曲名>/<曲名>_尤克里里.ps1 / .bat -> 尤克里里和弦伴奏 (A S D F J K L = C Dm Em F G Am G7)
"""
import argparse
import bisect
import os
import re
import struct
import sys
from collections import defaultdict


# ---------------- MIDI 解析 ----------------

def _vlq(d, p):
    v = 0
    while True:
        b = d[p]
        p += 1
        v = (v << 7) | (b & 0x7F)
        if not (b & 0x80):
            return v, p


def _decode_midi_text(payload):
    """解码 MIDI 轨名等文本元事件，兼容 UTF-8 / GB18030 / Shift-JIS。"""
    if not payload:
        return ''
    for enc in ('utf-8', 'gb18030', 'shift_jis'):
        try:
            return payload.decode(enc).strip('\x00 \t\r\n')
        except UnicodeDecodeError:
            pass
    return payload.decode('utf-8', 'replace').strip('\x00 \t\r\n')


def _compute_track_stats(trk_notes, trk_idx, name, programs, div, total_ticks):
    pitches = [n[2] for n in trk_notes]
    vels = [n[5] if len(n) >= 6 else 80 for n in trk_notes]
    by_t = defaultdict(list)
    for n in trk_notes:
        by_t[n[0]].append(n[2])
    mono_ratio = sum(1 for ps in by_t.values() if len(ps) == 1) / max(1, len(by_t))

    # 轨内 25ms 级 (约 div//16) 合并顶音后计算级进比例 (1..5 半音)
    sorted_t = sorted(by_t)
    grp_tol = max(1, div // 16)
    tops = []
    last_t = -10**9
    cur_max = -1
    for t in sorted_t:
        mx = max(by_t[t])
        if t - last_t <= grp_tol:
            if mx > cur_max:
                cur_max = mx
                tops[-1] = mx
        else:
            tops.append(mx)
            last_t = t
            cur_max = mx
    if len(tops) >= 2:
        step_cnt = sum(1 for i in range(1, len(tops)) if 1 <= abs(tops[i] - tops[i - 1]) <= 5)
        stepwise_ratio = step_cnt / (len(tops) - 1)
    else:
        stepwise_ratio = 0.0

    # 全曲分 64 桶计算轨道真实时间覆盖率与重叠掩码
    buckets = 64
    span_total = max(1, total_ticks)
    covered = set()
    bucket_mask = 0
    for n in trk_notes:
        b0 = min(buckets - 1, max(0, int(n[0] * buckets // span_total)))
        b1 = min(buckets - 1, max(0, int(max(n[0], n[1] - 1) * buckets // span_total)))
        for b in range(b0, b1 + 1):
            covered.add(b)
            bucket_mask |= (1 << b)
    active_ratio = len(covered) / buckets

    return {
        'index': trk_idx,
        'name': name,
        'channels': sorted(set(n[3] for n in trk_notes)),
        'programs': sorted(programs),
        'count': len(trk_notes),
        'min_pitch': min(pitches),
        'max_pitch': max(pitches),
        'avg_pitch': sum(pitches) / len(pitches),
        'avg_vel': sum(vels) / len(vels),
        'vel_spread': max(vels) - min(vels),
        'mono_ratio': mono_ratio,
        'stepwise_ratio': stepwise_ratio,
        'active_ratio': active_ratio,
        'active_buckets': bucket_mask,
        'start_tick': min(n[0] for n in trk_notes),
        'end_tick': max(n[1] for n in trk_notes),
    }


def _track_zero_vel_is_note_on(d, q, end):
    """部分 MIDI (如部分钢琴扒谱导出) 用 0x90 vel=0 表示 NoteOn, 配对 0x80 表示 NoteOff。"""
    st = 0
    c90_pos = c90_zero = c80 = 0
    while q < end:
        _, q = _vlq(d, q)
        if q >= end:
            break
        b = d[q]
        if b == 0xFF:
            if q + 2 > end:
                break
            q += 2
            ln, q = _vlq(d, q)
            q += ln
            continue
        if b in (0xF0, 0xF7):
            q += 1
            ln, q = _vlq(d, q)
            q += ln
            continue
        if b >= 0x80:
            st = b
            q += 1
        hi = st & 0xF0
        if hi in (0xC0, 0xD0):
            q += 1
            continue
        if q + 2 > end:
            break
        q += 1
        a2 = d[q]
        q += 1
        if hi == 0x90:
            if a2 > 0:
                c90_pos += 1
            else:
                c90_zero += 1
        elif hi == 0x80:
            c80 += 1
    return c80 > 0 and c90_zero > c90_pos


def read_midi_ex(path):
    """
    解析 MIDI, 返回 dict:
      div: ticks_per_beat
      tempos: [(tick, us_per_beat)]
      time_sigs: [(tick, numerator, denominator)]
      key_sigs: [(tick, sf, mi, rel_major)]
      notes: [(start_tick, end_tick, pitch, ch, track_idx, vel)]  (已去除打击乐通道 9)
      tracks: [{index, name, channels, programs, count, min_pitch, max_pitch, avg_pitch,
                avg_vel, vel_spread, mono_ratio, stepwise_ratio, active_ratio, start_tick, end_tick}]
    """
    with open(path, 'rb') as f:
        d = f.read()
    if len(d) < 14 or d[:4] != b'MThd':
        raise ValueError(f'不是有效的 MIDI 文件: {path}')
    _, _, div = struct.unpack('>HHH', d[8:14])
    p = 8 + struct.unpack('>I', d[4:8])[0]
    tempos, time_sigs, key_sigs, notes = [], [], [], []
    raw_tracks = []
    trk_idx = 0
    while p + 8 <= len(d):
        tag = d[p:p + 4]
        ln = struct.unpack('>I', d[p + 4:p + 8])[0]
        q, end = p + 8, min(len(d), p + 8 + ln)
        p = p + 8 + ln
        if tag != b'MTrk':
            continue
        zero_is_on = _track_zero_vel_is_note_on(d, q, end)
        tick, st = 0, 0
        on = {}
        pedal_down = defaultdict(bool)
        sustained = defaultdict(list)  # (ch, pitch) -> [(start_tick, vel, raw_off_tick)]
        trk_notes = []
        trk_name = ''
        inst_name = ''
        programs = set()
        while q < end:
            dt, q = _vlq(d, q)
            tick += dt
            if q >= end:
                break
            b = d[q]
            if b == 0xFF:
                if q + 2 > end:
                    break
                ty = d[q + 1]
                q += 2
                l, q = _vlq(d, q)
                payload = d[q:q + l]
                if ty == 0x51 and l >= 3:
                    tempos.append((tick, int.from_bytes(payload[:3], 'big')))
                elif ty == 0x58 and l >= 2:
                    num, den = payload[0], 1 << payload[1]
                    time_sigs.append((tick, num, max(1, den)))
                elif ty == 0x59 and l >= 2:
                    sf = struct.unpack('b', payload[0:1])[0]
                    mi = payload[1]
                    rel_major = (sf * 7) % 12
                    key_sigs.append((tick, sf, mi, rel_major))
                elif ty == 0x03 and not trk_name:
                    trk_name = _decode_midi_text(payload)
                elif ty == 0x04 and not inst_name:
                    inst_name = _decode_midi_text(payload)
                q += l
                if ty == 0x2F:
                    break
                continue
            if b in (0xF0, 0xF7):
                q += 1
                l, q = _vlq(d, q)
                q += l
                continue
            if b >= 0x80:
                st = b
                q += 1
            hi, ch = st & 0xF0, st & 15
            if hi == 0xC0:
                if q < end and ch != 9:
                    programs.add(d[q])
                q += 1
                continue
            if hi == 0xD0:
                q += 1
                continue
            if q + 2 > end:
                break
            a1, a2 = d[q], d[q + 1]
            q += 2
            if hi == 0xB0:
                if a1 == 64 and ch != 9:
                    if a2 >= 64:
                        pedal_down[ch] = True
                    else:
                        pedal_down[ch] = False
                        to_flush = [k for k in sustained if k[0] == ch]
                        for k in to_flush:
                            for s, vel, raw_off in sustained.pop(k):
                                end_t = min(tick, raw_off + div * 4)
                                trk_notes.append((s, max(end_t, s + 1), k[1], ch, trk_idx, vel))
                continue
            if hi == 0x90 and (a2 > 0 or zero_is_on):
                vel = a2 if a2 > 0 else 80
                if ch != 9 and (ch, a1) in sustained:
                    for s, p_vel, raw_off in sustained.pop((ch, a1)):
                        end_t = min(tick, raw_off + div * 4)
                        trk_notes.append((s, max(end_t, s + 1), a1, ch, trk_idx, p_vel))
                on.setdefault((ch, a1), []).append((tick, vel))
            elif hi == 0x80 or (hi == 0x90 and a2 == 0):
                if on.get((ch, a1)):
                    s, vel = on[(ch, a1)].pop(0)
                    if ch != 9:
                        if pedal_down[ch]:
                            sustained[(ch, a1)].append((s, vel, tick))
                        else:
                            trk_notes.append((s, max(tick, s + 1), a1, ch, trk_idx, vel))
        # 处理未松开的踏板延音与未闭合音符
        for (ch, a1), items in sustained.items():
            if ch == 9:
                continue
            for s, vel, raw_off in items:
                end_t = min(tick, raw_off + div * 2)
                trk_notes.append((s, max(end_t, s + 1), a1, ch, trk_idx, vel))
        for (ch, a1), starts in on.items():
            if ch == 9:
                continue
            for s, vel in starts:
                trk_notes.append((s, max(tick, s + div // 2), a1, ch, trk_idx, vel))
        if trk_notes:
            raw_tracks.append((trk_idx, trk_name or inst_name, programs, trk_notes))
            notes.extend(trk_notes)
        trk_idx += 1

    # Format 0 单轨多通道：自动按 channel 拆分为虚拟轨道，便于按通道区分主旋律与伴奏
    if len(raw_tracks) == 1:
        _, only_name, only_progs, only_notes = raw_tracks[0]
        chs = sorted(set(n[3] for n in only_notes))
        if len(chs) >= 2:
            raw_tracks = []
            notes = []
            for new_idx, ch in enumerate(chs):
                ch_notes = [(n[0], n[1], n[2], n[3], new_idx, n[5]) for n in only_notes if n[3] == ch]
                if ch_notes:
                    ch_label = f'{only_name} (ch{ch})' if only_name else f'Channel {ch}'
                    raw_tracks.append((new_idx, ch_label, set(only_progs), ch_notes))
                    notes.extend(ch_notes)

    total_ticks = max((n[1] for n in notes), default=1)
    tracks = [
        _compute_track_stats(trk_notes, idx, name, progs, div, total_ticks)
        for idx, name, progs, trk_notes in raw_tracks
    ]

    tempos.sort()
    if not tempos or tempos[0][0] > 0:
        tempos.insert(0, (0, 500000))
    time_sigs.sort()
    if not time_sigs or time_sigs[0][0] > 0:
        time_sigs.insert(0, (0, 4, 4))
    key_sigs.sort()
    notes.sort()
    return {
        'div': div,
        'tempos': tempos,
        'time_sigs': time_sigs,
        'key_sigs': key_sigs,
        'notes': notes,
        'tracks': tracks,
    }


def tick_to_ms(tick, div, tempos):
    ms, last, us = 0.0, 0, tempos[0][1]
    for t, u in tempos:
        if t > tick:
            break
        ms += (t - last) * us / div / 1000.0
        last, us = t, u
    return ms + (tick - last) * us / div / 1000.0


def ms_to_tick(target_ms, div, tempos):
    if target_ms <= 0:
        return 0
    ms, last, us = 0.0, 0, tempos[0][1]
    for t, u in tempos[1:]:
        seg_ms = (t - last) * us / div / 1000.0
        if ms + seg_ms >= target_ms:
            return int(round(last + (target_ms - ms) * 1000.0 * div / us))
        ms += seg_ms
        last, us = t, u
    return int(round(last + (target_ms - ms) * 1000.0 * div / us))


def bar_ticks_of(div, time_sigs):
    """主拍号下每小节的 tick 数 (默认 4/4 -> div * 4)。"""
    _, num, den = time_sigs[0]
    return max(div, int(round(div * num * (4.0 / den))))


def parse_time_sec(text):
    """解析 '45' / '45.5' / '1:20' / '0:42.5' 为秒数。"""
    s = str(text).strip()
    if ':' in s:
        parts = s.split(':')
        if len(parts) == 2:
            return float(parts[0]) * 60.0 + float(parts[1])
        if len(parts) == 3:
            return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
    return float(s)


def fmt_sec(sec):
    sec = max(0.0, sec)
    m, s = divmod(int(round(sec)), 60)
    return f'{m}:{s:02d}'


# ---------------- 乐理与键位 ----------------

# 相对主音的半音数 -> 首调唱名 1~7 (调外升降音归入相邻音)
# 注意: 半音 8 (#5 / 小调导音如 G# in Am) 归入 5 (so), 避免 6 7 #5 6 塌缩成 6 7 6 6
SEMI_DEGREE = [1, 2, 2, 3, 3, 4, 5, 5, 5, 6, 7, 7]
WHITE_SEMIS = {0, 2, 4, 5, 7, 9, 11}
NAMES = 'C C# D D# E F F# G G# A A# B'.split()
NAME_ALIASES = {
    'C': 0, 'B#': 0,
    'C#': 1, 'DB': 1,
    'D': 2,
    'D#': 3, 'EB': 3,
    'E': 4, 'FB': 4,
    'F': 5, 'E#': 5,
    'F#': 6, 'GB': 6,
    'G': 7,
    'G#': 8, 'AB': 8,
    'A': 9,
    'A#': 10, 'BB': 10,
    'B': 11, 'CB': 11,
}
KEYS = 'ASDFJKL'  # 两种乐器共用的 7 个键

# 尤克里里和弦(按首调唱名表示): 键 -> (名称, 根音唱名, 和弦音集合)
UKE = {
    'A': ('C',  1, {1, 3, 5}),
    'S': ('Dm', 2, {2, 4, 6}),
    'D': ('Em', 3, {3, 5, 7}),
    'F': ('F',  4, {4, 6, 1}),
    'J': ('G',  5, {5, 7, 2}),
    'K': ('Am', 6, {6, 1, 3}),
    'L': ('G7', 5, {5, 7, 2, 4}),
}


def parse_tonic(name):
    key = name.strip().upper()
    if key in NAME_ALIASES:
        return NAME_ALIASES[key]
    raise ValueError(f'无法识别的调名: {name} (示例: C, D, Eb, F#, Bb)')


# Krumhansl-Schmuckler 12 维大小调调性认知剖面
KS_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
KS_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
BLACK_NEIGHBOR_DEGS = {1: (1, 2), 3: (2, 3), 6: (4, 5), 8: (5, 6), 10: (6, 7)}


def _pearson_corr(x, y):
    n = len(x)
    mx = sum(x) / n
    my = sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = sum((a - mx) ** 2 for a in x)
    dy = sum((b - my) ** 2 for b in y)
    den = (dx * dy) ** 0.5
    return (num / den) if den > 1e-12 else 0.0


def _build_tonic_hist(notes):
    hist = [0.0] * 12
    if not notes:
        return hist
    max_t = max(n[1] for n in notes)
    min_t = min(n[0] for n in notes)
    cadence_start = min_t + (max_t - min_t) * 0.88
    for n in notes:
        s, e, p = n[0], n[1], n[2]
        w = float(max(1, e - s))
        if p < 55:
            w *= 1.4
        if s >= cadence_start:
            w *= 1.5
        hist[p % 12] += w
    return hist


def _score_tonic_hist(hist, tonic, ks_prior_tonic=None):
    total_w = sum(hist)
    if total_w <= 0:
        return 0.0, False
    rot_maj = [hist[(tonic + i) % 12] for i in range(12)]
    m_root = (tonic + 9) % 12
    rot_min = [hist[(m_root + i) % 12] for i in range(12)]
    corr_maj = _pearson_corr(rot_maj, KS_MAJOR)
    corr_min = _pearson_corr(rot_min, KS_MINOR)
    is_minor = corr_min > corr_maj
    corr = corr_min if is_minor else corr_maj
    dia = sum(hist[(tonic + i) % 12] for i in WHITE_SEMIS) / total_w
    sc = 0.60 * corr + 0.40 * dia
    if ks_prior_tonic is not None and tonic == ks_prior_tonic and dia >= 0.80:
        sc += 0.06
    return sc, is_minor


def detect_tonic_with_mode(notes, key_sigs=None):
    """基于 Krumhansl-Schmuckler 调性剖面 + 低音/终止式权重 + MIDI 调号先验识别关系大调主音与大小调倾向。"""
    if not notes:
        return 0, False
    hist = _build_tonic_hist(notes)
    ks_prior = None
    if key_sigs:
        # 统计各调号跨度选择主导调号作先验
        end_t = max(n[1] for n in notes)
        ks_dur = defaultdict(int)
        for i, ks in enumerate(key_sigs):
            t0 = ks[0]
            t1 = key_sigs[i + 1][0] if i + 1 < len(key_sigs) else end_t
            rel_maj = ks[3] if len(ks) >= 4 else (ks[1] * 7) % 12
            ks_dur[rel_maj] += max(1, t1 - t0)
        if ks_dur:
            ks_prior = max(ks_dur, key=ks_dur.get)

    best_sc, best_t, best_minor = -1e9, 0, False
    for t in range(12):
        sc, is_min = _score_tonic_hist(hist, t, ks_prior_tonic=ks_prior)
        if sc > best_sc:
            best_sc, best_t, best_minor = sc, t, is_min
    return best_t, best_minor


def detect_tonic(notes, key_sigs=None):
    tonic, _ = detect_tonic_with_mode(notes, key_sigs=key_sigs)
    return tonic


def tonic_at_ms(ms, tonic_segments, fallback_tonic):
    if not tonic_segments:
        return fallback_tonic
    for s_ms, e_ms, t in tonic_segments:
        if s_ms <= ms < e_ms:
            return t
    if ms < tonic_segments[0][0]:
        return tonic_segments[0][2]
    return tonic_segments[-1][2]


def detect_tonic_segments(notes, div, tempos, bar_ticks, base_tonic=None, key_sigs=None, time_sigs=None):
    """
    自动检测全曲/片段内的显式或隐式转调分段 [(start_ms, end_ms, tonic), ...]。
    单调曲稳定返回 1 段 [(0.0, end_ms, base_tonic)]；仅当多段方案显著降低黑键率 (>=5%) 时才拆分。
    """
    if not notes:
        return [(0.0, 1e9, base_tonic if base_tonic is not None else 0)]
    if base_tonic is None:
        base_tonic = detect_tonic(notes, key_sigs=key_sigs)

    min_tick = min(n[0] for n in notes)
    max_tick = max(n[1] for n in notes)
    min_ms = tick_to_ms(min_tick, div, tempos)
    max_ms = tick_to_ms(max_tick, div, tempos)
    step_ticks = max(div * 4, bar_ticks * 4)

    # 切分点: 每 4 小节 + 显式 key_sigs 转调点
    split_ticks = {min_tick, max_tick}
    t = min_tick + step_ticks
    while t < max_tick:
        split_ticks.add(t)
        t += step_ticks
    ks_map = {}
    if key_sigs:
        for ks in key_sigs:
            kt = ks[0]
            rel_maj = ks[3] if len(ks) >= 4 else (ks[1] * 7) % 12
            ks_map[kt] = rel_maj
            if min_tick < kt < max_tick:
                split_ticks.add(kt)

    bounds = sorted(split_ticks)
    raw_chunks = []
    for i in range(len(bounds) - 1):
        lo, hi = bounds[i], bounds[i + 1]
        c_notes = [n for n in notes if lo <= n[0] < hi]
        if not c_notes:
            continue
        raw_chunks.append([lo, hi, c_notes, ks_map.get(lo)])

    # 合并过短音符块 (<12 音)
    chunks = []
    for ch in raw_chunks:
        if chunks and (len(ch[2]) < 12 or len(chunks[-1][2]) < 12):
            chunks[-1][1] = ch[1]
            chunks[-1][2].extend(ch[2])
            if chunks[-1][3] is None:
                chunks[-1][3] = ch[3]
        else:
            chunks.append(ch)

    if len(chunks) < 2:
        return [(0.0, max_ms + 1e6, base_tonic)]

    # 12 状态 Viterbi 平滑搜索转调轨迹
    k_cnt = len(chunks)
    dp = [[-1e18] * 12 for _ in range(k_cnt)]
    back = [[0] * 12 for _ in range(k_cnt)]

    for idx, (_, _, c_notes, ks_t) in enumerate(chunks):
        hist = _build_tonic_hist(c_notes)
        for t_cur in range(12):
            emit, _ = _score_tonic_hist(hist, t_cur, ks_prior_tonic=ks_t)
            if idx == 0:
                dp[0][t_cur] = emit
            else:
                sw_pen = 0.08 if ks_t is not None else 0.28
                best_v, best_p = -1e18, 0
                for t_prev in range(12):
                    pen = 0.0 if t_prev == t_cur else sw_pen
                    val = dp[idx - 1][t_prev] - pen + emit
                    if val > best_v:
                        best_v, best_p = val, t_prev
                dp[idx][t_cur] = best_v
                back[idx][t_cur] = best_p

    best_last = max(range(12), key=lambda t_c: dp[-1][t_c])
    path = [0] * k_cnt
    cur_t = best_last
    for idx in range(k_cnt - 1, -1, -1):
        path[idx] = cur_t
        cur_t = back[idx][cur_t]

    # 合并相邻同调块
    merged = []
    for (lo, hi, c_notes, _), t_val in zip(chunks, path):
        if merged and merged[-1][2] == t_val:
            merged[-1][1] = hi
            merged[-1][3].extend(c_notes)
        else:
            merged.append([lo, hi, t_val, list(c_notes)])

    # 仅保留真实降低黑键率 >= 5% 的显著转调 (防止单调曲因短暂离调和弦乱切调)
    valid_segs = [m for m in merged if len(m[3]) >= 12]
    if len(merged) < 2 or len(valid_segs) < 2:
        return [(0.0, max_ms + 1e6, base_tonic)]

    total_n = len(notes)
    base_acc = sum(1 for n in notes if (n[2] - base_tonic) % 12 not in WHITE_SEMIS) / max(1, total_n)
    seg_acc_cnt = 0
    for _, _, t_val, c_notes in merged:
        seg_acc_cnt += sum(1 for n in c_notes if (n[2] - t_val) % 12 not in WHITE_SEMIS)
    seg_acc = seg_acc_cnt / max(1, total_n)
    if base_acc - seg_acc < 0.05:
        return [(0.0, max_ms + 1e6, base_tonic)]

    segs_ms = []
    for idx, (lo, hi, t_val, _) in enumerate(merged):
        s_ms = 0.0 if idx == 0 else tick_to_ms(lo, div, tempos)
        e_ms = (max_ms + 1e6) if idx == len(merged) - 1 else tick_to_ms(hi, div, tempos)
        segs_ms.append((s_ms, e_ms, t_val))
    return segs_ms


def degree(pitch, tonic):
    return SEMI_DEGREE[(pitch - tonic) % 12]


def _track_is_melody_candidate_name(name_low):
    pos_kw = (
        'melody', 'vocal', 'voice', 'lead', '主旋律', '主旋', '人声', '旋律',
        '主音', 'right', 'soprano', 'flute', 'violin', 'solo', 'theme',
    )
    neg_kw = (
        'bass', 'drum', 'perc', 'chord', 'accomp', '伴奏', 'left', '低音',
        '贝斯', '和弦', 'pad', 'arp', 'rhythm', 'bg',
    )
    score = 0.0
    if any(k in name_low for k in pos_kw) or re.search(r'\b(rh|mel)\b', name_low):
        score += 25.0
    if any(k in name_low for k in neg_kw) or re.search(r'\b(lh|acc)\b', name_low):
        score -= 25.0
    if any(k in name_low for k in ('前奏', 'intro', 'fx', 'sub')):
        score -= 12.0
    return score


def _track_program_score(programs):
    if not programs:
        return 0.0
    best = -100.0
    for pg in programs:
        if pg in (40, 41, 52, 53, 54, 56, 57, 58, 59, 60) or (64 <= pg <= 87):
            best = max(best, 12.0)   # 独奏管弦/人声/Lead
        elif (0 <= pg <= 7) or (24 <= pg <= 31):
            best = max(best, 4.0)    # 钢琴/吉他
        elif 32 <= pg <= 39:
            best = max(best, -30.0)  # 贝斯
        elif (48 <= pg <= 51) or (88 <= pg <= 127):
            best = max(best, -10.0)  # 铺底弦乐/Pad/FX
        else:
            best = max(best, 0.0)
    return 0.0 if best < -90.0 else best


def detect_melody_track(tracks, total_notes, total_ticks, notes=None):
    """
    对于多轨 MIDI (如钢琴左右手分轨/多乐器编曲), 基于多特征评分自动识别主旋律轨道编号。
    若单轨、或存在互补分段双旋律轨、或无法明确区分主旋律与伴奏, 返回 None (走多轨合并高音提取)。
    """
    if len(tracks) < 2:
        return None
    # 放宽初筛门槛, 避免多轨编曲中占 5%~11% 的人声主旋律轨被过滤
    substantial = [
        t for t in tracks
        if t['count'] >= max(12, total_notes * 0.04)
        and (
            (t['end_tick'] - t['start_tick']) >= total_ticks * 0.25
            or t.get('active_ratio', 1.0) >= 0.20
        )
    ]
    if len(substantial) < 2:
        return None

    # 仅在合理音高上限 (<=86) 内评估最低实质伴奏轨基准
    normal_reg = [t for t in substantial if t['avg_pitch'] <= 86.0]
    min_avg_pitch = min((t['avg_pitch'] for t in (normal_reg or substantial)), default=60.0)

    scored = []
    for t in substantial:
        name_low = (t.get('name') or '').lower()
        avg_p = t['avg_pitch']
        mono = t.get('mono_ratio', 0.5)
        step = t.get('stepwise_ratio', 0.5)
        act = t.get('active_ratio', (t['end_tick'] - t['start_tick']) / max(1, total_ticks))

        sc = 0.0
        sc += _track_is_melody_candidate_name(name_low)
        sc += _track_program_score(t.get('programs') or [])

        # 音域先验: 黄金旋律区 60..84 (峰值 70..76); <55 为低音伴奏; >88 为高音八音盒/铃铛装饰
        if 60.0 <= avg_p <= 84.0:
            sc += 15.0 - abs(avg_p - 72.0) * 0.25
        elif avg_p < 55.0:
            sc -= 25.0 + min(15.0, (55.0 - avg_p) * 1.2)
        elif avg_p < 60.0:
            sc -= (60.0 - avg_p) * 1.5
        elif avg_p > 88.0:
            sc -= min(22.0, (avg_p - 86.0) * 1.6)

        sc += 14.0 * mono + 12.0 * step + 10.0 * act
        if avg_p <= 86.0 and avg_p - min_avg_pitch >= 8.0:
            sc += 10.0
        scored.append((sc, t))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_sc, top = scored[0]
    sec_sc, sec = scored[1]
    low_sc = scored[-1][0]

    if top['avg_pitch'] < 55.0:
        return None

    # 互补分段双旋律保护 (如 前奏轨 + 主歌主旋律轨 实际音符时间高度互补): 合并保留完整曲式
    m1 = top.get('active_buckets', 0)
    m2 = sec.get('active_buckets', 0)
    if m1 and m2:
        ov_ratio = bin(m1 & m2).count('1') / max(1, min(bin(m1).count('1'), bin(m2).count('1')))
    else:
        ov_lo = max(top['start_tick'], sec['start_tick'])
        ov_hi = min(top['end_tick'], sec['end_tick'])
        ov_len = max(0, ov_hi - ov_lo)
        min_span = max(1, min(top['end_tick'] - top['start_tick'], sec['end_tick'] - sec['start_tick']))
        ov_ratio = ov_len / min_span

    if (
        ov_ratio < 0.45
        and top.get('mono_ratio', 0.0) >= 0.85
        and sec.get('mono_ratio', 0.0) >= 0.85
        and top['avg_pitch'] >= 55.0
        and sec['avg_pitch'] >= 55.0
    ):
        return None

    # 齐奏重复轨去重: 若前两名同音域且时间高度重叠, 择覆盖率更高/得分更高者并剔除低音伴奏轨
    is_unison_dup = (
        abs(top['avg_pitch'] - sec['avg_pitch']) <= 4.0
        and ov_ratio >= 0.65
        and len(scored) >= 3
        and top_sc - low_sc >= 10.0
    )
    if is_unison_dup:
        cand = max((top, sec), key=lambda x: (x.get('active_ratio', 0.0), x['mono_ratio'], x['count']))
        return cand['index']

    # 明显分出主旋律与伴奏 (得分差 >= 6.0 或 典型高出 >= 8 半音)
    if (top_sc - sec_sc >= 6.0) or (top['avg_pitch'] - sec['avg_pitch'] >= 8.0 and top['avg_pitch'] >= 60.0):
        return top['index']
    return None


def filter_notes(notes, track=None, channel=None, start_tick=None, end_tick=None):
    out = []
    for n in notes:
        s, e, p, ch = n[0], n[1], n[2], n[3]
        trk = n[4] if len(n) >= 5 else 0
        vel = n[5] if len(n) >= 6 else 80
        if track is not None and trk != track:
            continue
        if channel is not None and ch != channel:
            continue
        if start_tick is not None and s < start_tick:
            continue
        if end_tick is not None and s >= end_tick:
            continue
        if end_tick is not None and e > end_tick:
            e = end_tick
        out.append((s, max(e, s + 1), p, ch, trk, vel))
    return out


# ---------------- 笛子 (主旋律 / 可选复调编排) ----------------

def pitch_name(pitch):
    return f'{NAMES[pitch % 12]}{pitch // 12 - 1}'


def _beat_ms_at(tick, tempos):
    us = tempos[0][1]
    for t, u in tempos:
        if t > tick:
            break
        us = u
    return max(220.0, min(950.0, us / 1000.0))


def _collapse_rolled_chords(groups):
    """将 28~75ms 阶梯递增、且前音仍在延音的重叠琶音滚奏和弦折叠为同一组，避免吹成碎音。"""
    if len(groups) < 2:
        return groups
    out = []
    i = 0
    n = len(groups)
    while i < n:
        j = i
        span_start = groups[i][0]
        cur_top = max(x[2] for x in groups[i][1])
        cur_end = max(x[1] for x in groups[i][1])
        while j + 1 < n and (j - i) < 3:
            nxt_s = groups[j + 1][0]
            nxt_top = max(x[2] for x in groups[j + 1][1])
            nxt_end = max(x[1] for x in groups[j + 1][1])
            gap = nxt_s - groups[j][0]
            step = nxt_top - cur_top
            if (
                25.0 < gap <= 75.0
                and (nxt_s - span_start) <= 120.0
                and 2 <= step <= 7
                and cur_end > nxt_s + 15.0
            ):
                j += 1
                cur_top = nxt_top
                cur_end = max(cur_end, nxt_end)
            else:
                break
        if j > i:
            merged_items = []
            for k in range(i, j + 1):
                merged_items.extend(groups[k][1])
            # 保留顶音所属组的起始时刻, 使落点贴近滚奏主拍顶音
            out.append([groups[j][0], merged_items])
            i = j + 1
        else:
            out.append(groups[i])
            i += 1
    return out


def _extract_flute_melody_notes(
    notes,
    div,
    tempos,
    is_dedicated_track=False,
    melody_gap=12,
    track_mono_ratio=None,
):
    """提取单音笛子主旋律候选音符 [(s_ms, e_ms, pitch)] (基于滚奏折叠 + Viterbi DP 连续性跟踪)。"""
    if not notes:
        return []

    timed = []
    for n in notes:
        s, e, p = n[0], n[1], n[2]
        trk = n[4] if len(n) >= 5 else 0
        vel = n[5] if len(n) >= 6 else 80
        s_ms = tick_to_ms(s, div, tempos)
        e_ms = tick_to_ms(e, div, tempos)
        timed.append((s_ms, e_ms, p, vel, s, trk))
    timed.sort(key=lambda x: (x[0], x[2]))

    groups = []
    for item in timed:
        if groups and item[0] - groups[-1][0] <= 28.0:
            groups[-1][1].append(item)
        else:
            groups.append([item[0], [item]])

    # 计算实际单音率 (真单音专轨或严格纯单音互补轨才直通, 复调右手轨与交替伴奏仍走 DP)
    actual_mono = sum(1 for _, grp in groups if len(grp) == 1) / max(1, len(groups))
    eff_mono = track_mono_ratio if track_mono_ratio is not None else actual_mono

    if is_dedicated_track and eff_mono >= 0.90:
        return [(x[0], x[1], x[2]) for _, grp in groups for x in (max(grp, key=lambda it: it[2]),)]

    ov_cnt = 0
    max_end = -1.0
    for s_ms, e_ms, _, _, _, _ in timed:
        if s_ms < max_end - 35.0:
            ov_cnt += 1
        if e_ms > max_end:
            max_end = e_ms
    time_ov_rate = ov_cnt / max(1, len(timed))
    raw_tops = [max(grp, key=lambda it: it[2]) for _, grp in groups]
    if len(raw_tops) >= 3:
        zz_cnt = sum(
            1 for i in range(1, len(raw_tops) - 1)
            if abs(raw_tops[i][2] - raw_tops[i - 1][2]) >= 10
            and abs(raw_tops[i + 1][2] - raw_tops[i][2]) >= 10
            and (raw_tops[i][2] - raw_tops[i - 1][2]) * (raw_tops[i + 1][2] - raw_tops[i][2]) < 0
        )
        zz_rate = zz_cnt / (len(raw_tops) - 2)
    else:
        zz_rate = 0.0
    same_trk_pairs = [
        (raw_tops[i - 1][2], raw_tops[i][2])
        for i in range(1, len(raw_tops))
        if raw_tops[i][5] == raw_tops[i - 1][5]
    ]
    same_trk_leap12 = (
        sum(1 for a, b in same_trk_pairs if abs(b - a) >= 12) / len(same_trk_pairs)
        if same_trk_pairs else 0.0
    )
    if actual_mono >= 0.92 and time_ov_rate <= 0.15 and zz_rate <= 0.03 and same_trk_leap12 <= 0.08:
        return [(x[0], x[1], x[2]) for x in raw_tops]

    # 对复调/单轨合并源折叠钢琴琶音滚奏
    groups = _collapse_rolled_chords(groups)
    m = len(groups)
    if m == 0:
        return []

    group_tops = [max(grp, key=lambda x: (x[2], x[1] - x[0], x[3])) for _, grp in groups]
    group_lows = [min(x[2] for x in grp) for _, grp in groups]
    top_pitches = sorted(x[2] for x in group_tops)
    p50 = top_pitches[m // 2]
    p75 = top_pitches[min(m - 1, int(m * 0.75))]

    all_vels = [x[3] for _, grp in groups for x in grp]
    mean_vel = sum(all_vels) / len(all_vels)
    var_vel = sum((v - mean_vel) ** 2 for v in all_vels) / len(all_vels)
    std_vel = max(10.0, var_vel ** 0.5)
    vel_spread = (max(all_vels) - min(all_vels)) if all_vels else 0
    use_vel = vel_spread >= 10

    # 计算局部天际线最高音 (支持跨乐句下移切换保护, 并排除孤立极短 <60ms 装饰尖刺干扰)
    beat_ms_list = [_beat_ms_at(x[4], tempos) for x in group_tops]
    local_mx = [0] * m
    for i in range(m):
        s_i = groups[i][0]
        p_i = group_tops[i][2]
        dur_i0 = group_tops[i][1] - group_tops[i][0]
        win_ms = beat_ms_list[i] * 1.15
        prev_mx = p_i
        prev_sust_mx = p_i
        j = i - 1
        while j >= 0 and s_i - groups[j][0] <= win_ms:
            dur_j = group_tops[j][1] - group_tops[j][0]
            pj = group_tops[j][2]
            if dur_j >= 55.0 or abs(pj - prev_mx) <= 7:
                prev_mx = max(prev_mx, pj)
                if group_tops[j][1] > s_i + 25.0:
                    prev_sust_mx = max(prev_sust_mx, pj)
            j -= 1
        next_mx_win = p_i
        j = i + 1
        while j < m and groups[j][0] - s_i <= win_ms:
            dur_j = group_tops[j][1] - group_tops[j][0]
            pj = group_tops[j][2]
            if dur_j >= 55.0 or abs(pj - next_mx_win) <= 7:
                next_mx_win = max(next_mx_win, pj)
            j += 1
        orig_mx = max(prev_mx, next_mx_win)
        if dur_i0 >= 110.0 and prev_mx > next_mx_win and prev_sust_mx - p_i < melody_gap and (next_mx_win - p_i) <= 7:
            fwd_cnt = 0
            fwd_mx = p_i
            fwd_pitches = {p_i}
            j = i + 1
            while j < m and groups[j][0] - s_i <= beat_ms_list[i] * 1.5:
                pj = group_tops[j][2]
                fwd_mx = max(fwd_mx, pj)
                if (group_tops[j][1] - group_tops[j][0]) >= 110.0:
                    fwd_cnt += 1
                    fwd_pitches.add(pj)
                j += 1
            if fwd_cnt >= 2 and len(fwd_pitches) >= 2 and (fwd_mx - p_i) <= 7:
                local_mx[i] = min(orig_mx, max(prev_sust_mx, next_mx_win))
            else:
                local_mx[i] = orig_mx
        else:
            local_mx[i] = orig_mx

    # 每组生成 1~3 个候选音 (最高音 + 次高音 + 可选同唱名低八度叠音)
    cands = []
    for i, (g_ms, grp) in enumerate(groups):
        # 同音高取最长时值与最大力度合并
        by_p = {}
        for s_ms, e_ms, p, vel, s_tick, _ in grp:
            prev = by_p.get(p)
            if prev is None or (e_ms - s_ms) > (prev[1] - prev[0]):
                by_p[p] = (g_ms, e_ms, p, vel, s_tick)
        sorted_p = sorted(by_p.values(), key=lambda x: x[2], reverse=True)
        top0 = sorted_p[0]
        dur0 = max(1.0, top0[1] - top0[0])
        cand_list = [(top0, 'top')]
        if len(sorted_p) >= 2:
            top1 = sorted_p[1]
            dur1 = max(1.0, top1[1] - top1[0])
            if (top0[2] - top1[2]) <= 7 and ((use_vel and top1[3] >= top0[3] + 12) or dur1 >= dur0 * 1.65):
                cand_list.append((top1, 'sub'))
        oct_low = by_p.get(top0[2] - 12)
        if oct_low is not None and oct_low[2] >= 55:
            dur_oct = max(1.0, oct_low[1] - oct_low[0])
            if dur_oct >= dur0 * 0.70 and (not use_vel or oct_low[3] >= top0[3] - 25):
                cand_list.append((oct_low, 'oct'))
        cands.append(cand_list)

    # 预计算每组发射分
    div_safe = max(1, div)
    emits = []
    for i in range(m):
        row = []
        lmx = local_mx[i]
        grp_low = group_lows[i]
        top_p = group_tops[i][2]
        for (s_ms, e_ms, p, vel, s_tick), role in cands[i]:
            dur = max(1.0, e_ms - s_ms)
            role_bonus = 1.6 if role == 'top' else (0.6 if role == 'oct' else -1.5)
            sc = 3.6 + role_bonus
            if use_vel:
                z = max(-1.0, min(1.0, (vel - mean_vel) / std_vel))
                sc += 2.2 * z
            if dur < 65.0:
                sc -= 2.0
            elif dur >= 350.0:
                sc += 1.2
            elif dur >= 180.0:
                sc += 0.7

            # 节拍强弱位置 (正拍/半拍)
            pos_in_beat = (s_tick % div_safe) / div_safe
            dist_beat = min(pos_in_beat, 1.0 - pos_in_beat)
            if dist_beat <= 0.10:
                sc += 0.9
            elif abs(pos_in_beat - 0.5) <= 0.10:
                sc += 0.4

            # 局部天际线落差 (>= melody_gap 时重罚, 修复 12 半音八度伴奏漏音)
            ref_p = top_p if role == 'oct' else p
            drop = lmx - ref_p
            if drop >= melody_gap:
                sc -= 6.8 + 0.8 * (drop - melody_gap)
            elif drop >= max(4, melody_gap - 3):
                sc -= 2.0

            # 纯低音伴奏过滤 (非独立主旋律轨且非双手宽跨度和弦顶音时过滤低音区纯伴奏)
            has_wide_bass_under = (role == 'top') and (p - grp_low) >= 15
            if (not is_dedicated_track) and (not has_wide_bass_under) and role != 'oct' and p < 60 and p < (p50 - 8) and p <= (p75 - melody_gap):
                sc -= 7.2
                if p < 55:
                    sc -= 3.2
            row.append(sc)
        emits.append(row)

    # Viterbi DP (回看窗口 W=28 组, 覆盖长音延音期间的密集 16/32 分音符左手分解伴奏)
    W = 28
    dp = [[-1e18] * len(cands[i]) for i in range(m)]
    back = [[None] * len(cands[i]) for i in range(m)]

    # 边界起音代价: 允许跳过纯伴奏前奏 (发射分 <= 0 时零代价跳过), 防止跳过真正旋律开头
    prefix_skip_pen = [0.0] * (m + 1)
    for k in range(m):
        best_k = max(emits[k])
        pen = max(0.0, best_k - 1.5) * 0.8 if best_k > 1.5 else 0.0
        prefix_skip_pen[k + 1] = prefix_skip_pen[k] + pen

    for i in range(m):
        beat_i = beat_ms_list[i]
        for ci, (cur_item, _) in enumerate(cands[i]):
            s_i, e_i, p_i, vel_i, _ = cur_item
            dur_i = max(1.0, e_i - s_i)
            emit_i = emits[i][ci]

            # 选项 1: 作为整曲第一个入选旋律音
            best_sc = emit_i - prefix_skip_pen[i]
            best_prev = None

            # 选项 2: 从前 W 组内的前驱转移而来
            lo_prev = max(0, i - W)
            for prev_i in range(i - 1, lo_prev - 1, -1):
                for pi, (prev_item, _) in enumerate(cands[prev_i]):
                    prev_dp = dp[prev_i][pi]
                    if prev_dp < -1e17:
                        continue
                    s_p, e_p, p_p, vel_p, _ = prev_item
                    trans = 0.0

                    # 延音覆盖屏蔽: 主旋律仍在延音时严禁下方伴奏音反客为主, 同时保护长连奏与高音踏板旋律峰
                    if s_i < e_p - 40.0:
                        ov_ms = e_p - s_i
                        is_legato_outlast = (e_i > e_p + 250.0 and dur_i >= ov_ms * 2.5 and (p_p - p_i) <= 9)
                        if p_i <= p_p - 5:
                            if is_legato_outlast:
                                trans -= 1.5
                            elif p_i >= p75 - 2 and dur_i >= beat_i * 0.75 and (s_i - s_p) >= beat_i * 0.45 and (p_p - p_i) <= 10:
                                trans -= 2.5
                            else:
                                trans -= 8.5
                        elif p_i <= p_p - 3 and (not is_legato_outlast) and dur_i < ov_ms * 0.65 and (not use_vel or vel_i <= vel_p + 5):
                            trans -= 4.5

                    # 音高连续性打分
                    abs_dp = abs(p_i - p_p)
                    is_phrase_break = (s_i - s_p) > beat_i * 1.6
                    if abs_dp <= 5:
                        trans += 2.0
                    elif abs_dp <= 7:
                        trans += 0.9
                    elif abs_dp <= 9:
                        trans += 0.0
                    elif abs_dp <= 12:
                        trans -= 1.1 if is_phrase_break else 2.8
                    else:
                        leap_pen = 5.0 + 0.5 * (abs_dp - 12)
                        trans -= leap_pen * (0.45 if is_phrase_break else 1.0)

                    # 被跳过中间组 k in (prev_i+1 .. i-1) 的漏音代价
                    skip_cost = 0.0
                    for k in range(prev_i + 1, i):
                        top_k = group_tops[k]
                        dur_k = max(1.0, top_k[1] - top_k[0])
                        best_ek = max(emits[k])
                        if dur_k >= 110.0 and best_ek > 1.5 and (local_mx[k] - top_k[2]) < max(4, melody_gap - 2):
                            if top_k[0] >= e_p - 35.0 and abs(top_k[2] - p_p) <= 6:
                                skip_cost += 3.6
                            elif (
                                top_k[2] > p_p
                                and (local_mx[k] - top_k[2]) <= 2
                                and (
                                    ((top_k[2] - p_p) <= 12 and best_ek >= 3.5)
                                    or (top_k[0] >= e_p - 35.0 and dur_k >= 180.0 and best_ek >= 5.0)
                                )
                            ):
                                skip_cost += 4.2 if (top_k[2] - p_p) <= 12 else 6.0

                    cand_sc = prev_dp + trans - skip_cost + emit_i
                    if cand_sc > best_sc:
                        best_sc = cand_sc
                        best_prev = (prev_i, pi)

            dp[i][ci] = best_sc
            back[i][ci] = best_prev

    # 在末尾寻找最优终点 (跳过尾部伴奏音不扣分, 跳过尾部真旋律扣分)
    suffix_skip_pen = [0.0] * (m + 1)
    for k in range(m - 1, -1, -1):
        best_k = max(emits[k])
        pen = max(0.0, best_k - 1.5) * 0.8 if best_k > 1.5 else 0.0
        suffix_skip_pen[k] = suffix_skip_pen[k + 1] + pen

    best_end_sc = -1e18
    end_state = None
    for i in range(m):
        for ci in range(len(cands[i])):
            tot = dp[i][ci] - suffix_skip_pen[i + 1]
            if tot > best_end_sc:
                best_end_sc = tot
                end_state = (i, ci)

    if end_state is None:
        return [(x[0], x[1], x[2]) for x in group_tops]

    picked = []
    cur = end_state
    while cur is not None:
        ii, cc = cur
        item = cands[ii][cc][0]
        picked.append((item[0], item[1], item[2]))
        cur = back[ii][cc]
    picked.reverse()

    # 后处理: 清理孤立极短 (<50ms) 且前后均往返大跳 (>=7 半音) 的杂音尖刺
    if len(picked) >= 3:
        cleaned = [picked[0]]
        for idx in range(1, len(picked) - 1):
            s_m, e_m, p_m = picked[idx]
            prev_p = cleaned[-1][2]
            next_p = picked[idx + 1][2]
            if (
                (e_m - s_m) < 50.0
                and abs(p_m - prev_p) >= 7
                and abs(next_p - p_m) >= 7
                and abs(next_p - prev_p) <= 5
            ):
                continue
            cleaned.append((s_m, e_m, p_m))
        cleaned.append(picked[-1])
        picked = cleaned

    return picked


def _apply_flute_range_mode(selected, tonic, range_mode='wrap', tonic_segments=None):
    """
    将旋律音按首调唱名折返映射到单八度 1~7:
    - 支持转调分段 tonic_segments 局部对齐主音;
    - 调外黑键使用「上下文旋律轮廓感知量化」, 避免 5->#4->5 塌缩成 5->5->5。
    返回 [(out_deg, meta_dict), ...]
    """
    n = len(selected)
    result = []
    for i, (s_ms, _, p) in enumerate(selected):
        cur_tonic = tonic_at_ms(s_ms, tonic_segments, tonic)
        semi = (p - cur_tonic) % 12
        default_deg = SEMI_DEGREE[semi]

        if semi in WHITE_SEMIS:
            deg = default_deg
        else:
            lo_deg, hi_deg = BLACK_NEIGHBOR_DEGS[semi]
            prev_p = selected[i - 1][2] if i > 0 else None
            prev_deg = result[-1][0] if i > 0 else None
            next_p = selected[i + 1][2] if i + 1 < n else None
            if next_p is not None:
                nxt_tonic = tonic_at_ms(selected[i + 1][0], tonic_segments, tonic)
                next_deg = degree(next_p, nxt_tonic)
            else:
                next_deg = None

            def _cand_score(c_deg):
                sc = 0.0
                if prev_p is not None and prev_deg is not None and abs(p - prev_p) <= 7:
                    dp = p - prev_p
                    dd = c_deg - prev_deg
                    if dp != 0:
                        if c_deg == prev_deg:
                            sc -= 2.8
                        elif (dp > 0 and dd > 0) or (dp < 0 and dd < 0):
                            sc += 2.2
                if next_p is not None and next_deg is not None and abs(next_p - p) <= 7:
                    dp = next_p - p
                    dd = next_deg - c_deg
                    if dp != 0:
                        if c_deg == next_deg:
                            sc -= 2.8
                        elif (dp > 0 and dd > 0) or (dp < 0 and dd < 0):
                            sc += 2.2
                if c_deg == default_deg:
                    sc += 0.1
                return sc

            deg = lo_deg if _cand_score(lo_deg) >= _cand_score(hi_deg) else hi_deg

        meta = {
            'pitch': p,
            'note_name': pitch_name(p),
            'raw_deg': deg,
            'deg': deg,
            'tonic': cur_tonic,
            'action': None,
            'over_dir': 0,
            'wrap_dir': None,
            'dp': 0,
            'prev_deg': None,
        }
        result.append((deg, meta))
    return result


def arrange_flute_melody(
    notes,
    div,
    tempos,
    tonic,
    same_deg_dedup_ms=25.0,
    melody_gap=12,
    is_dedicated_track=False,
    range_mode='wrap',
    return_meta=False,
    track_mono_ratio=None,
    tonic_segments=None,
):
    """
    只保留主旋律的笛子编排 [(ms, key, dur_ms)]。
    特点:
      1. 滚动和弦折叠 + Viterbi DP 连续性主旋律跟踪 (长音延音屏蔽下方伴奏与低音前奏);
      2. 收紧局部低音过滤阈值 (默认 12 半音, 防止漏进左手和弦高音);
      3. 单音模式下裁剪前音时值, 使其在下一旋律音之前干净松开, 避免单音笛子按键打架;
      4. 严格按首调唱名原样折返 (wrap) 至单八度 1~7，支持转调分段与上下文半音量化。
    """
    selected = _extract_flute_melody_notes(
        notes,
        div,
        tempos,
        is_dedicated_track=is_dedicated_track,
        melody_gap=melody_gap,
        track_mono_ratio=track_mono_ratio,
    )
    if not selected:
        return ([], []) if return_meta else []

    mapped = _apply_flute_range_mode(
        selected, tonic, range_mode=range_mode, tonic_segments=tonic_segments
    )

    # 生成按键事件并去重
    raw_events = []
    last_deg_ms = {}
    for (s_ms, e_ms, p), (dg, meta) in zip(selected, mapped):
        if dg in last_deg_ms and s_ms - last_deg_ms[dg] < same_deg_dedup_ms:
            continue
        last_deg_ms[dg] = s_ms
        raw_events.append([s_ms, KEYS[dg - 1], max(35.0, e_ms - s_ms), meta])

    # 计算相邻输出音符间的实际折返方向 (供 .ps1 标注, 跨转调边界不计入折返)
    for i in range(1, len(raw_events)):
        prev_m = raw_events[i - 1][3]
        cur_m = raw_events[i][3]
        if prev_m.get('tonic') != cur_m.get('tonic'):
            continue
        dp = cur_m['pitch'] - prev_m['pitch']
        dd = cur_m['deg'] - prev_m['deg']
        if dp != 0 and dd != 0:
            if dp > 0 and dd < 0:
                cur_m['wrap_dir'] = 'down'
                cur_m['dp'] = dp
                cur_m['prev_deg'] = prev_m['deg']
            elif dp < 0 and dd > 0:
                cur_m['wrap_dir'] = 'up'
                cur_m['dp'] = dp
                cur_m['prev_deg'] = prev_m['deg']

    # 单音模式: 裁剪前一音符时长, 确保在下一音符按下前松开(留 18ms 干净换气/释放间隙, 极快连奏留 12ms 防止重叠打架)
    events = []
    metas = []
    for i, (s_ms, k, dur, meta) in enumerate(raw_events):
        if i + 1 < len(raw_events):
            gap = raw_events[i + 1][0] - s_ms
            if gap > 0:
                if gap >= 53.0:
                    dur = min(dur, gap - 18.0)
                else:
                    dur = min(dur, max(18.0, gap - 12.0))
        events.append((s_ms, k, dur))
        metas.append(meta)
    return (events, metas) if return_meta else events


def measure_octave_wrap_rate(
    notes,
    div,
    tempos,
    tonic,
    is_dedicated_track=False,
    melody_gap=12,
    range_mode='wrap',
    track_mono_ratio=None,
    tonic_segments=None,
):
    """估算主旋律在单八度笛子上的旋律走向折返率 (0.0~1.0)。"""
    selected = _extract_flute_melody_notes(
        notes,
        div,
        tempos,
        is_dedicated_track=is_dedicated_track,
        melody_gap=melody_gap,
        track_mono_ratio=track_mono_ratio,
    )
    if not selected:
        return 0.0
    mapped = _apply_flute_range_mode(
        selected, tonic, range_mode=range_mode, tonic_segments=tonic_segments
    )
    moves = wraps = 0
    for i in range(1, len(selected)):
        if mapped[i - 1][1].get('tonic') != mapped[i][1].get('tonic'):
            continue
        dp = selected[i][2] - selected[i - 1][2]
        dd = mapped[i][0] - mapped[i - 1][0]
        if dp != 0 and dd != 0:
            moves += 1
            if (dp > 0 and dd < 0) or (dp < 0 and dd > 0):
                wraps += 1
    return wraps / moves if moves else 0.0


def find_best_flute_tonic(selected, orig_tonic, range_mode='wrap', max_extra_acc=0.06, min_gain=0.04, allow_g_mode=True):
    """
    在白键大调可用指法中搜索单八度折返率更低且不引入明显错音的借调映射:
      - 原调 C 指法 (do=1/A)
      - 借 F 大调指法 (do=4/F, 等价 tonic-5; 无 4/fa 的五声/民谣曲如《团子大家族》零错音)
      - 借 G 大调指法 (do=5/J, 等价 tonic-7; 无 7/ti 的曲子零错音, 仅在 allow_g_mode=True 时参与)
    使用时长与跳进加权的折返代价函数, 兼顾借调收益与错音控制。
    """
    n = len(selected)
    if n < 4:
        return {
            'tonic': orig_tonic, 'orig_tonic': orig_tonic, 'improved': False,
            'do_deg': 1, 'do_key': 'A', 'do_name': 'C',
            'orig_acc': 0.0, 'acc': 0.0,
            'orig_wrap_raw': 0.0, 'wrap_raw': 0.0,
            'orig_wrap_eff': 0.0, 'wrap_eff': 0.0,
        }

    def _eval(t):
        acc = sum(1 for _, _, p in selected if (p - t) % 12 not in WHITE_SEMIS) / n
        mapped = _apply_flute_range_mode(selected, t, range_mode=range_mode)
        adj = sum(1 for _, meta in mapped if meta['action']) / n
        mv = wr_raw = wr_eff = 0
        w_sum = w_wrap = 0.0
        for i in range(1, n):
            dp = selected[i][2] - selected[i - 1][2]
            dd_r = mapped[i][1]['raw_deg'] - mapped[i - 1][1]['raw_deg']
            dd_e = mapped[i][0] - mapped[i - 1][0]
            if dp != 0 and dd_r != 0:
                dur_i = max(50.0, selected[i][1] - selected[i][0])
                w = max(0.3, min(3.0, dur_i / 300.0)) * (1.0 + 0.08 * min(12, abs(dp)))
                mv += 1
                w_sum += w
                if (dp > 0 and dd_r < 0) or (dp < 0 and dd_r > 0):
                    wr_raw += 1
                if dd_e != 0 and ((dp > 0 and dd_e < 0) or (dp < 0 and dd_e > 0)):
                    wr_eff += 1
                    w_wrap += w
        wr_r = wr_raw / max(1, mv)
        wr_e = wr_eff / max(1, mv)
        wr_w = w_wrap / max(1e-6, w_sum)
        # 相同条件下微弱偏好 F 大调指法(do=4, 集中在 1~6 更温暖, 避免高频尖锐 7)
        do_semi = (orig_tonic - t) % 12
        tie = 0.0 if t == orig_tonic else (0.005 if do_semi == 5 else 0.015)
        cost = acc * 2.5 + wr_w * 1.0 + adj * 0.45 + wr_r * 0.25 + tie
        return cost, acc, wr_r, wr_e, adj

    orig_eval = _eval(orig_tonic)
    best_t, best_eval = orig_tonic, orig_eval
    candidates = [(orig_tonic - 5) % 12]
    if allow_g_mode:
        candidates.append((orig_tonic - 7) % 12)
    for t in candidates:
        ev = _eval(t)
        if ev[1] <= orig_eval[1] + max_extra_acc and ev[0] < best_eval[0]:
            best_t, best_eval = t, ev

    improved = (best_t != orig_tonic) and (best_eval[0] < orig_eval[0] - min_gain)
    if not improved:
        best_t, best_eval = orig_tonic, orig_eval

    do_semi = (orig_tonic - best_t) % 12
    do_deg = degree(orig_tonic, best_t)
    return {
        'tonic': best_t,
        'orig_tonic': orig_tonic,
        'improved': improved,
        'do_deg': do_deg,
        'do_key': KEYS[do_deg - 1],
        'do_name': NAMES[do_semi],
        'orig_acc': orig_eval[1],
        'acc': best_eval[1],
        'orig_wrap_raw': orig_eval[2],
        'wrap_raw': best_eval[2],
        'orig_wrap_eff': orig_eval[3],
        'wrap_eff': best_eval[3],
    }


def _pick_poly_degrees(group, tonic, max_poly):
    """从一个同时起音组中筛选要按下的键: 保留旋律最高音 + 低音 + 和弦内音, 并按音高从低到高排序。"""
    by_deg = {}
    for s_ms, e_ms, pitch in group:
        dg = degree(pitch, tonic)
        dur = max(35.0, e_ms - s_ms)
        if dg not in by_deg:
            by_deg[dg] = [pitch, pitch, dur]
        else:
            by_deg[dg][0] = min(by_deg[dg][0], pitch)
            by_deg[dg][1] = max(by_deg[dg][1], pitch)
            by_deg[dg][2] = max(by_deg[dg][2], dur)

    if len(by_deg) <= max_poly:
        items = [(v[0], dg, v[2]) for dg, v in by_deg.items()]
        items.sort()
        return [(dg, dur) for _, dg, dur in items]

    top_deg = max(by_deg, key=lambda dg: by_deg[dg][1])
    low_deg = min(by_deg, key=lambda dg: by_deg[dg][0])
    chosen = {top_deg, low_deg}
    candidates = [dg for dg in by_deg if dg not in chosen]
    while len(chosen) < max_poly and candidates:
        best_dg = max(
            candidates,
            key=lambda dg: (
                min(min((dg - c) % 7, (c - dg) % 7) for c in chosen),
                by_deg[dg][2],
                by_deg[dg][1],
            ),
        )
        chosen.add(best_dg)
        candidates.remove(best_dg)

    items = [(by_deg[dg][0], dg, by_deg[dg][2]) for dg in chosen]
    items.sort()
    return [(dg, dur) for _, dg, dur in items]


def arrange_flute(notes, div, tempos, tonic, chord_window_ms=12.0, same_deg_dedup_ms=25.0, max_poly=4):
    """生成笛子复调事件列表 [(ms, key, dur_ms)]。保留同时多音、错开音符和交错时值。"""
    timed = []
    for n in notes:
        s_ms = tick_to_ms(n[0], div, tempos)
        e_ms = tick_to_ms(n[1], div, tempos)
        timed.append((s_ms, e_ms, n[2]))
    timed.sort()

    groups = []
    for item in timed:
        if groups and item[0] - groups[-1][0] <= chord_window_ms:
            groups[-1][1].append(item)
        else:
            groups.append([item[0], [item]])

    events = []
    last_deg_ms = {}
    for g_ms, grp in groups:
        picked = _pick_poly_degrees(grp, tonic, max_poly)
        for dg, dur in picked:
            if dg in last_deg_ms and g_ms - last_deg_ms[dg] < same_deg_dedup_ms:
                continue
            last_deg_ms[dg] = g_ms
            events.append((g_ms, KEYS[dg - 1], dur))
    return events


# ---------------- 尤克里里 (12 半音和声进行 + Viterbi 解码 + 多拍号扫弦) ----------------

UKE_CHORD_TEMPLATES = {
    # 键: (相对主音根音半音, {半音: 权重}, 归一化除数)
    'A': (0,  {0: 1.20, 4: 1.00, 7: 1.00}, 3.2),            # C
    'S': (2,  {2: 1.20, 5: 1.00, 9: 1.00}, 3.2),            # Dm
    'D': (4,  {4: 1.20, 7: 1.00, 11: 1.00}, 3.2),           # Em (兼顾 E7 副属)
    'F': (5,  {5: 1.20, 9: 1.00, 0: 1.00}, 3.2),            # F
    'J': (7,  {7: 1.20, 11: 1.00, 2: 1.00}, 3.2),           # G
    'K': (9,  {9: 1.20, 0: 1.00, 4: 1.00}, 3.2),            # Am
    'L': (7,  {7: 1.10, 11: 0.90, 2: 0.85, 5: 0.75}, 3.6),  # G7
}

UKE_TRANS_BONUS = {
    ('J', 'A'): 0.14,
    ('L', 'A'): 0.24,
    ('F', 'J'): 0.14,
    ('S', 'J'): 0.14,
    ('S', 'L'): 0.14,
    ('K', 'F'): 0.12,
    ('A', 'J'): 0.10,
    ('A', 'K'): 0.10,
    ('A', 'F'): 0.10,
    ('D', 'K'): 0.12,
    ('D', 'F'): 0.10,
    ('J', 'K'): 0.10,
    ('F', 'A'): 0.12,
    ('K', 'S'): 0.10,
    ('F', 'S'): 0.08,
}


def build_bar_grid(time_sigs, div, start_tick, end_tick):
    """
    依据完整 time_sigs 变拍事件构建精确的小节网格与和声识别窗口:
      bars:    [(bar_start, bar_end, num, den, beat_ticks)]
      windows: [(win_lo, win_hi, bar_idx, is_bar_start)]
    3/4 拍保持整小节 1 窗 (避免 1.5 拍劈断), 4/4 按 2+2 拍切分, 6/8 按 3+3 八分音符切分。
    """
    ts_list = sorted(time_sigs) if time_sigs else [(0, 4, 4)]
    if ts_list[0][0] > 0:
        ts_list.insert(0, (0, 4, 4))
    bars = []
    windows = []
    t = 0
    ts_idx = 0
    while t < end_tick:
        while ts_idx + 1 < len(ts_list) and ts_list[ts_idx + 1][0] <= t:
            ts_idx += 1
        _, num, den = ts_list[ts_idx]
        bar_len = max(div, int(round(div * num * (4.0 / max(1, den)))))
        b_end = t + bar_len
        if ts_idx + 1 < len(ts_list) and t < ts_list[ts_idx + 1][0] < b_end:
            b_end = ts_list[ts_idx + 1][0]
        if b_end > start_tick:
            bar_idx = len(bars)
            beat_t = max(1, int(round(div * (4.0 / max(1, den)))))
            bars.append((t, b_end, num, den, beat_t))
            cur_len = b_end - t
            if num == 3 and den == 4:
                windows.append((t, b_end, bar_idx, True))
            elif num == 6 and den == 8 and cur_len >= div * 2:
                mid = t + cur_len // 2
                windows.append((t, mid, bar_idx, True))
                windows.append((mid, b_end, bar_idx, False))
            elif num >= 4 and cur_len >= div * 3:
                mid = t + cur_len // 2
                windows.append((t, mid, bar_idx, True))
                windows.append((mid, b_end, bar_idx, False))
            else:
                windows.append((t, b_end, bar_idx, True))
        t = b_end
    return bars, windows


def _score_chord_window_scores(notes, lo, hi, div, tonic, is_leading_empty):
    """在 12 半音空间内评估 7 个游戏和弦的归一化得分字典 (消除 G7 四音偏置, 按低音持续时长找根音)。"""
    pc_w = defaultdict(float)
    bass_cand = []
    span = max(1, hi - lo)
    active_count = 0
    has_low = False
    fa_accomp_w = 0.0
    total_raw_ov = 0.0

    for n in notes:
        s, e, p = n[0], n[1], n[2]
        if s >= hi:
            break
        ov = min(e, hi) - max(s, lo)
        if ov <= 0:
            continue
        active_count += 1
        total_raw_ov += ov
        if p < 62:
            has_low = True
        pc = (p - tonic) % 12
        w = float(ov)
        if p < 62:
            w *= 1.5
        elif p >= 72 and (e - s) < div * 0.5:
            w *= 0.55
        pc_w[pc] += w
        if pc == 5 and (p < 72 or ov >= span * 0.35):
            fa_accomp_w += ov
        bass_cand.append((p, s, ov, pc))

    if not pc_w:
        return None
    # 开头空拍/极短无低音弱起 (如 2 个单音引子) 不强行硬塞和弦
    if is_leading_empty and not has_low and active_count <= 2 and total_raw_ov < span * 0.65:
        return None

    # 时长加权低音根音 (过滤 32 分经过低音干扰)
    min_p = min(x[0] for x in bass_cand)
    bass_w = defaultdict(float)
    for p, s, ov, pc in bass_cand:
        if p < 62 or p <= min_p + 7:
            bw = float(ov)
            if s < lo + span / 3.0:
                bw *= 1.5
            if p <= min_p + 2:
                bw *= 1.3
            bass_w[pc] += bw
    bass_pc = max(bass_w, key=bass_w.get) if bass_w else None

    total_w = max(1.0, sum(pc_w.values()))
    scores = {}
    for k, (root_pc, tmpl, norm_div) in UKE_CHORD_TEMPLATES.items():
        hit = sum(pc_w[pc] * coef for pc, coef in tmpl.items())
        if k == 'L' and fa_accomp_w < span * 0.30:
            hit -= pc_w[5] * 0.75
        if k == 'D' and bass_pc == 4 and pc_w[8] > 0:
            hit += 0.55 * pc_w[8]
        miss = sum(
            w for pc, w in pc_w.items()
            if pc not in tmpl and not (k == 'D' and bass_pc == 4 and pc == 8)
        )
        sc = (hit - 0.55 * miss) / norm_div / total_w
        if bass_pc == root_pc:
            sc += 0.30
        if k == 'L':
            sc -= 0.03
        scores[k] = sc
    return scores


def _score_chord_window(notes, lo, hi, tonic, prev_key):
    """兼容旧调用签名: 返回最佳和弦键。"""
    scores = _score_chord_window_scores(notes, lo, hi, 480, tonic, prev_key is None)
    if not scores:
        return None
    if prev_key in scores:
        scores[prev_key] += 0.20
    return max(scores, key=scores.get)


def _bpm_at(tick, tempos):
    us = tempos[0][1]
    for t, u in tempos:
        if t > tick:
            break
        us = u
    return 60_000_000.0 / max(1, us)


def arrange_ukulele(
    notes,
    div,
    tempos,
    tonic,
    style='pop',
    bar_ticks=None,
    time_sigs=None,
    tonic_segments=None,
):
    """
    生成尤克里里事件列表 [(ms, key, dur_ms)]。
    基于精确多拍号小节网格 + 12 半音和弦模板 + Viterbi 和声平滑 + 局部 BPM 扫弦生成。
    """
    if not notes:
        return []
    if bar_ticks is None:
        bar_ticks = div * 4
    if time_sigs is None:
        beats_guess = max(2, int(round(bar_ticks / max(1, div))))
        time_sigs = [(0, beats_guess, 4)]

    first_tick = min(n[0] for n in notes)
    end_tick = max(n[1] for n in notes)
    bars, windows = build_bar_grid(time_sigs, div, first_tick, end_tick)
    if not windows:
        return []

    # 1. 按窗口计算 7 和弦发射分, 再运行 Viterbi 全局解码
    win_scores = []
    seen_nonempty = False
    for lo, hi, bar_idx, is_bar_start in windows:
        mid_ms = tick_to_ms((lo + hi) * 0.5, div, tempos)
        cur_tonic = tonic_at_ms(mid_ms, tonic_segments, tonic)
        sc_dict = _score_chord_window_scores(
            notes, lo, hi, div, cur_tonic, is_leading_empty=(not seen_nonempty)
        )
        if sc_dict is not None:
            seen_nonempty = True
        win_scores.append((lo, hi, bar_idx, is_bar_start, sc_dict))

    uke_keys = list(UKE_CHORD_TEMPLATES.keys())
    chord_map = [None] * len(win_scores)
    nonempty_indices = [idx for idx, item in enumerate(win_scores) if item[4] is not None]
    if nonempty_indices:
        k_n = len(nonempty_indices)
        dp = [{} for _ in range(k_n)]
        back = [{} for _ in range(k_n)]
        first_sc = win_scores[nonempty_indices[0]][4]
        for k in uke_keys:
            dp[0][k] = first_sc[k]

        for step in range(1, k_n):
            idx_cur = nonempty_indices[step]
            idx_prev = nonempty_indices[step - 1]
            same_bar = (win_scores[idx_cur][2] == win_scores[idx_prev][2])
            cur_sc = win_scores[idx_cur][4]
            for ck in uke_keys:
                best_v, best_pk = -1e18, 'A'
                for pk in uke_keys:
                    trans = 0.0
                    if pk == ck:
                        trans += 0.30 if same_bar else 0.08
                    else:
                        trans += UKE_TRANS_BONUS.get((pk, ck), 0.0)
                        if pk == 'L' and ck not in ('A', 'K', 'L'):
                            trans -= 0.08
                    val = dp[step - 1][pk] + trans + cur_sc[ck]
                    if val > best_v:
                        best_v, best_pk = val, pk
                dp[step][ck] = best_v
                back[step][ck] = best_pk

        cur_k = max(uke_keys, key=lambda k: dp[-1][k])
        for step in range(k_n - 1, -1, -1):
            chord_map[nonempty_indices[step]] = cur_k
            if step > 0:
                cur_k = back[step][cur_k]

    win_starts = [w[0] for w in windows]

    def chord_at(tick):
        idx = bisect.bisect_right(win_starts, tick) - 1
        if idx < 0 or idx >= len(chord_map):
            return None
        return chord_map[idx]

    def has_sound(tick, tol):
        return any(s <= tick + tol and e >= tick - tol for s, e, *_ in notes)

    # 2. 按风格与局部拍号/速度生成扫弦触发点
    triggers = []  # [(tick, chord_key)]
    if style == 'change':
        last_k = None
        for idx, (wt, _, _, is_bar_start, _) in enumerate(win_scores):
            k = chord_map[idx]
            if k is None:
                last_k = None
                continue
            if k != last_k or is_bar_start:
                triggers.append((wt, k))
                last_k = k
    elif style == 'half':
        for idx, (wt, _, _, _, _) in enumerate(win_scores):
            k = chord_map[idx]
            if k is not None and has_sound(wt, div // 2):
                triggers.append((wt, k))
    elif style == 'pop':
        for bar_t, bar_end, num, den, beat_t in bars:
            bpm = _bpm_at(bar_t, tempos)
            if num == 3 and den == 4:
                offsets = [0, div, div * 2] if bpm >= 105 else [0, div * 2]
            elif num == 6 and den == 8:
                offsets = [0, beat_t * 3]
            elif num == 2 and den == 4:
                offsets = [0, div] if bpm >= 105 else [0]
            elif bpm < 105:
                offsets = [0, div * 2, div * 3]
            else:
                offsets = [0, int(div * 1.5), div * 2, div * 3]
            for off in offsets:
                tt = bar_t + off
                if tt >= bar_end or tt >= end_tick:
                    break
                k = chord_at(tt)
                if k is not None and has_sound(tt, div // 3):
                    triggers.append((tt, k))
    else:  # 'beat'
        by_t = defaultdict(list)
        for n in notes:
            by_t[n[0]].append(n)
        beat_tol = div // 6
        sorted_t = sorted(by_t)
        raw_t = []
        for bar_t, bar_end, _, _, beat_t in bars:
            step_t = max(div // 2, beat_t)
            tt = bar_t
            while tt < bar_end and tt < end_tick:
                i = bisect.bisect_left(sorted_t, tt - beat_tol)
                if i < len(sorted_t) and sorted_t[i] <= tt + beat_tol:
                    raw_t.append(sorted_t[i])
                elif any(s < tt < e for s, e, *_ in notes):
                    raw_t.append(tt)
                tt += step_t
        for tt in sorted_t:
            if len(by_t[tt]) >= 2:
                raw_t.append(tt)
        raw_t.sort()
        min_gap = div // 3
        dedup = []
        for tt in raw_t:
            if not dedup or tt - dedup[-1] >= min_gap:
                dedup.append(tt)
        for tt in dedup:
            k = chord_at(tt)
            if k is not None:
                triggers.append((tt, k))

    uke_events = []
    for idx, (tt, k) in enumerate(triggers):
        ms = tick_to_ms(tt, div, tempos)
        next_ms = tick_to_ms(triggers[idx + 1][0], div, tempos) if idx + 1 < len(triggers) else tick_to_ms(end_tick, div, tempos)
        dur = max(60.0, min(800.0, next_ms - ms - 25.0))
        uke_events.append((ms, k, dur))
    return uke_events


# ---------------- 结构分析与智能裁剪 ----------------

def choose_preset_end_tick(notes, div, tempos, bar_ticks, start_tick, end_tick, max_sec):
    """在不超过 max_sec (+2.5s 容差) 的前提下, 自动对齐到完整小节尾并裁掉末尾悬空的弱起引子。"""
    start_ms = tick_to_ms(start_tick, div, tempos)
    target_ms = start_ms + max_sec * 1000.0
    raw_tick = ms_to_tick(target_ms, div, tempos)
    rel = max(bar_ticks, raw_tick - start_tick)
    bars_floor = max(1, rel // bar_ticks)
    bars_ceil = bars_floor + 1
    cand_floor = start_tick + bars_floor * bar_ticks
    cand_ceil = min(end_tick, start_tick + bars_ceil * bar_ticks)
    cut = cand_ceil if (tick_to_ms(cand_ceil, div, tempos) - target_ms <= 2500.0 and cand_ceil <= end_tick) else min(end_tick, cand_floor)

    # 若最后一小节前半拍有长落音、最后 1 拍内出现短弱起(指向下一段的引子), 截在弱起之前避免悬空结尾
    last_bar_start = cut - bar_ticks
    if last_bar_start >= start_tick:
        bar_notes = [n for n in notes if last_bar_start <= n[0] < cut]
        tail_zone = cut - div
        early = [n for n in bar_notes if n[0] < tail_zone]
        tail = [n for n in bar_notes if n[0] >= tail_zone]
        if early and tail:
            # 确认前半拍有落音且末尾弱起都是短音 (<= 0.6 拍) 且与前一个落音之间留有明显间距
            last_early_start = max(n[0] for n in early)
            first_tail_start = min(n[0] for n in tail)
            if first_tail_start - last_early_start >= div * 1.5 and all((n[1] - n[0]) <= div * 0.65 for n in tail):
                cut = first_tail_start
    return cut


def print_song_info(path, info, tonic, auto_track):
    div, tempos, notes, tracks = info['div'], info['tempos'], info['notes'], info['tracks']
    bar_ticks = bar_ticks_of(div, info['time_sigs'])
    end_tick = max(n[1] for n in notes)
    total_sec = tick_to_ms(end_tick, div, tempos) / 1000.0
    total_bars = int((end_tick + bar_ticks - 1) // bar_ticks)
    bpm = 60_000_000.0 / tempos[0][1]
    _, ts_n, ts_d = info['time_sigs'][0]

    print(f'文件: {os.path.basename(path)}')
    print(f'基础信息: 音符 {len(notes)} 个 | 调性 {NAMES[tonic]} 大调 (do={NAMES[tonic]}) | 拍号 {ts_n}/{ts_d} | 速度 ~{bpm:.0f} BPM')
    print(f'时长与小节: 全曲 {fmt_sec(total_sec)} ({total_sec:.1f}s) | 共 {total_bars} 小节 (每小节约 {tick_to_ms(bar_ticks, div, tempos)/1000:.2f}s)')

    print('\n轨道列表:')
    for t in tracks:
        tag = ' <-- [自动选中为主旋律轨]' if auto_track == t['index'] else ''
        nm = t['name'] or '(未命名)'
        print(
            f"  Track {t['index']:2d}: {nm:<22s} ch={t['channels']}  "
            f"音符={t['count']:4d}  音域={NAMES[t['min_pitch']%12]}{t['min_pitch']//12-1}~{NAMES[t['max_pitch']%12]}{t['max_pitch']//12-1} "
            f"(均={t['avg_pitch']:.1f}, 单音率={t['mono_ratio']*100:.0f}%){tag}"
        )

    mel_notes = filter_notes(notes, track=auto_track) if auto_track is not None else notes
    auto_mono = None
    if auto_track is not None:
        for t in tracks:
            if t['index'] == auto_track:
                auto_mono = t['mono_ratio']
                break

    tonic_segs = detect_tonic_segments(
        notes, div, tempos, bar_ticks, base_tonic=tonic,
        key_sigs=info.get('key_sigs'), time_sigs=info['time_sigs'],
    )
    if len(tonic_segs) > 1:
        mod_txt = ' -> '.join(NAMES[s[2]] for s in tonic_segs)
        print(f'转调检测: 共 {len(tonic_segs)} 段 ({mod_txt}) [默认启用自动跟随转调]')

    wrap_raw = measure_octave_wrap_rate(
        mel_notes, div, tempos, tonic,
        is_dedicated_track=(auto_track is not None),
        range_mode='wrap',
        track_mono_ratio=auto_mono,
        tonic_segments=tonic_segs if len(tonic_segs) > 1 else None,
    )
    wrap_tip = '低(非常适合单八度笛子)' if wrap_raw < 0.12 else ('中等(偶有八度折返)' if wrap_raw < 0.25 else '偏高(受单八度限制, 旋律跨 7↔1 折返较多)')
    print(f'\n单八度笛子折返率评估: {wrap_raw*100:.1f}% — {wrap_tip}')

    # 检查精华短版 (~40s) 与全曲是否存在更优的单八度白键借调指法
    short_cut = choose_preset_end_tick(mel_notes, div, tempos, bar_ticks, 0, end_tick, 42.0)
    short_mel_sel = _extract_flute_melody_notes(
        filter_notes(mel_notes, start_tick=0, end_tick=short_cut),
        div, tempos, is_dedicated_track=(auto_track is not None), track_mono_ratio=auto_mono,
    )
    fit_short = find_best_flute_tonic(short_mel_sel, tonic, range_mode='wrap')
    if fit_short['improved']:
        print(
            f"最佳单八度借调发现(精华段): 借 {fit_short['do_name']} 大调指法 "
            f"(do={fit_short['do_deg']}/{fit_short['do_key']}, 等价 --tonic {NAMES[fit_short['tonic']]}), "
            f"折返率 {fit_short['orig_wrap_raw']*100:.1f}% -> {fit_short['wrap_eff']*100:.1f}% "
            f"(错音 {fit_short['acc']*100:.1f}%) [默认导出会自动启用]"
        )

    # 每 8 小节分段概览
    print('\n分段概览 (每 8 小节, 方便用 --bars 挑选片段):')
    step = 8
    for b0 in range(1, total_bars + 1, step):
        b1 = min(total_bars, b0 + step - 1)
        lo, hi = (b0 - 1) * bar_ticks, b1 * bar_ticks
        seg_mel = filter_notes(mel_notes, start_tick=lo, end_tick=hi)
        seg_all = filter_notes(notes, start_tick=lo, end_tick=hi)
        t0_s = tick_to_ms(lo, div, tempos) / 1000.0
        t1_s = tick_to_ms(min(hi, end_tick), div, tempos) / 1000.0
        fl_ev = arrange_flute_melody(
            seg_mel, div, tempos, tonic,
            is_dedicated_track=(auto_track is not None),
            range_mode='wrap',
            track_mono_ratio=auto_mono,
            tonic_segments=tonic_segs if len(tonic_segs) > 1 else None,
        )
        uk_ev = arrange_ukulele(
            seg_all, div, tempos, tonic, style='change',
            bar_ticks=bar_ticks, time_sigs=info['time_sigs'],
            tonic_segments=tonic_segs if len(tonic_segs) > 1 else None,
        )
        mel_preview = ' '.join(str(KEYS.index(k) + 1) for _, k, _ in fl_ev[:16])
        if len(fl_ev) > 16:
            mel_preview += ' ...'
        uke_preview = ' '.join(UKE[k][0] for _, k, _ in uk_ev[:8])
        print(f'  小节 {b0:2d}-{b1:2d} ({fmt_sec(t0_s)}~{fmt_sec(t1_s)}): 笛子 {len(fl_ev):3d}音 [{mel_preview}] | 和弦 [{uke_preview}]')

    song_demo = sanitize_filename(os.path.splitext(os.path.basename(path))[0].split('.')[0])
    print('\n推荐导出示例:')
    print(f'  默认精华短版 (~40s): python midi2game.py "{path}" "{song_demo}"')
    print(f'  主题+副歌 (~65s):    python midi2game.py "{path}" "{song_demo}" --preset medium --suffix 主题')
    print(f'  整首全曲导出:        python midi2game.py "{path}" "{song_demo}" --full --suffix 全曲')
    print(f'  双人合奏同步导出:    python midi2game.py "{path}" "{song_demo}" --duet --uke-style change --suffix 合奏')
    print(f'  仅导出前 16 小节:    python midi2game.py "{path}" "{song_demo}" --bars 1-16 -i flute --suffix 主歌')


def sanitize_filename(name):
    cleaned = re.sub(r'[<>:"/\\|?*]+', '_', name).strip(' .')
    return cleaned or 'output'


# ---------------- PowerShell 复调/错开播放器模板 ----------------

PLAYER = r'''# {title}
# 由 midi2game.py 根据 MIDI 自动生成 (支持多键同时按、错开按与独立时长控制)
# {desc}
# 用法: 双击同名 .bat, 3 秒内切到游戏窗口; 按 F8 随时停止
# 若游戏以管理员运行, 请右键 bat -> 以管理员身份运行
param([switch]$DryRun, [string]$StartAt = "")

# ================= 可调参数 =================
$SPEED            = {speed}    # 速度倍率, 1.2 = 快 20%
$COUNTDOWN        = 3      # 倒计时(秒)
$START_AT         = ""     # 双人精准对表定时启动, 如 "20:30:00" (留空则使用 $COUNTDOWN 倒计时)
$MIN_PRESS_MS     = 35     # 最短按住时长(毫秒), 防止游戏漏音 (可调 25~60)
$MAX_PRESS_MS     = 2000   # 最长按住时长(毫秒), 防止超长延音占住按键
$USE_NOTE_LEN     = $true  # $true = 按乐谱时值按住(支持叠音/长音); $false = 固定短按 $MIN_PRESS_MS
$CHORD_STAGGER_MS = 0      # 同拍多音错开间隔(毫秒): 0 = 真正同时按下; 15~25 = 柔和琶音错开
$RETRIGGER_GAP_MS = 20     # 同一按键连续再次按下前, 提前松开的最小间隙(毫秒)

# ================= 曲谱数据 (开始毫秒:按键:时长毫秒; 行尾 # 为注释, 开头加 # 可临时跳过该音) =================
{data_header}$DATA = @"
{data}
"@

# ================= 播放器 (非阻塞独立时间轴 + SendInput 批量同按) =================
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class KB {{
    [StructLayout(LayoutKind.Sequential)] struct MOUSEINPUT {{ public int dx, dy; public uint data, flags, time; public IntPtr extra; }}
    [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT {{ public ushort vk, scan; public uint flags, time; public IntPtr extra; }}
    [StructLayout(LayoutKind.Explicit)] struct UNION {{ [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }}
    [StructLayout(LayoutKind.Sequential)] struct INPUT {{ public uint type; public UNION u; }}
    [DllImport("user32.dll")] static extern uint SendInput(uint n, INPUT[] inputs, int size);
    [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int vk);
    [DllImport("winmm.dll")] public static extern uint timeBeginPeriod(uint p);
    public static void SendBatch(ushort[] scans, bool[] ups) {{
        int n = scans.Length;
        INPUT[] arr = new INPUT[n];
        for (int k = 0; k < n; k++) {{
            arr[k].type = 1;
            arr[k].u.ki.scan = scans[k];
            arr[k].u.ki.flags = 0x0008u | (ups[k] ? 0x0002u : 0u);
        }}
        SendInput((uint)n, arr, Marshal.SizeOf(typeof(INPUT)));
    }}
}}
"@
[void][KB]::timeBeginPeriod(1)
$SCAN  = @{{ "A" = 0x1E; "S" = 0x1F; "D" = 0x20; "F" = 0x21; "J" = 0x24; "K" = 0x25; "L" = 0x26 }}
$NAMES = @{{ {names} }}

$cleanData = ($DATA -split "`r?`n" | ForEach-Object {{ $_ -replace '#.*$', '' }}) -join ' '
$rawNotes = foreach ($tok in ($cleanData -split '\s+' | Where-Object {{ $_ }})) {{
    $parts = $tok -split ':'
    $ms  = [double]$parts[0] / $SPEED
    $key = $parts[1]
    $dur = if ($parts.Count -ge 3) {{ [double]$parts[2] / $SPEED }} else {{ [double]$MIN_PRESS_MS }}
    if (-not $USE_NOTE_LEN) {{ $dur = [double]$MIN_PRESS_MS }}
    $dur = [Math]::Max([double]$MIN_PRESS_MS, [Math]::Min([double]$MAX_PRESS_MS, $dur))
    ,@($ms, $key, $dur)
}}

# 同拍多音错开($CHORD_STAGGER_MS > 0 时按原顺序从低到高依次错开; 0 时真正同时)
$notes = New-Object System.Collections.Generic.List[object]
$prevGroupMs = -1e9
$chordIdx = 0
foreach ($n in $rawNotes) {{
    $ms = $n[0]
    if ([Math]::Abs($ms - $prevGroupMs) -lt 1.0) {{
        $chordIdx++
    }} else {{
        $prevGroupMs = $ms
        $chordIdx = 0
    }}
    $adjMs = $ms + ($chordIdx * $CHORD_STAGGER_MS)
    $notes.Add(@($adjMs, $n[1], $n[2]))
}}

# 为每个按键生成独立的 Down / Up 时间线, 保证同键不会未松开就重按
$lastByKey = @{{}}
$timeline = New-Object System.Collections.Generic.List[object]
foreach ($n in $notes) {{
    $tOn = $n[0]
    $k   = $n[1]
    $dur = $n[2]
    $tOff = $tOn + $dur
    if ($lastByKey.ContainsKey($k)) {{
        $prev = $lastByKey[$k]
        if ($prev[1] -gt ($tOn - $RETRIGGER_GAP_MS)) {{
            $prev[1] = [Math]::Max($prev[0] + 15.0, $tOn - $RETRIGGER_GAP_MS)
        }}
    }}
    $rec = @($tOn, $tOff, $k)
    $lastByKey[$k] = $rec
    $timeline.Add($rec)
}}

$actions = New-Object System.Collections.Generic.List[object]
foreach ($rec in $timeline) {{
    $sc = [uint16]$SCAN[$rec[2]]
    $actions.Add(@([double]$rec[0], $false, $sc, $rec[2]))
    $actions.Add(@([double]$rec[1], $true,  $sc, $rec[2]))
}}
# 按时间排序; 同一时刻先松开(Up)再按下(Down)
$sortedActions = $actions | Sort-Object @{{Expression = {{ $_[0] }}}}, @{{Expression = {{ if ($_[1]) {{ 0 }} else {{ 1 }} }}}}

# 把 <1ms 的动作合并为同一批次 SendInput(同时按多键)
$batches = New-Object System.Collections.Generic.List[object]
foreach ($a in $sortedActions) {{
    if ($batches.Count -gt 0 -and ([Math]::Abs($a[0] - $batches[-1][0]) -lt 1.0)) {{
        $batches[-1][1].Add($a)
    }} else {{
        $lst = New-Object System.Collections.Generic.List[object]
        $lst.Add($a)
        $batches.Add(@($a[0], $lst))
    }}
}}

if ($DryRun) {{
    $shown = 0
    $i = 0
    while ($i -lt $notes.Count -and $shown -lt 30) {{
        $t = $notes[$i][0]
        $grp = @()
        while ($i -lt $notes.Count -and [Math]::Abs($notes[$i][0] - $t) -lt 1.0) {{
            $grp += "$($notes[$i][1])($($NAMES[$notes[$i][1]]))"
            $i++
        }}
        "{{0,8:N0}} ms  {{1}}" -f $t, ($grp -join ' + ')
        $shown++
    }}
    $leadSec = if ($notes.Count -gt 0) {{ [Math]::Round($notes[0][0] / 1000.0, 2) }} else {{ 0 }}
    Write-Host "共 $($notes.Count) 个音符, $($batches.Count) 步动作, 首音 $leadSec 秒, 总时长 $([int]($notes[-1][0] / 1000)) 秒"
    return
}}

$syncTime = if ($StartAt) {{ $StartAt }} else {{ $START_AT }}
$stopped = $false
if ($syncTime) {{
    $targetTime = [DateTime]::ParseExact($syncTime.Trim(), "HH:mm:ss", $null)
    if ($targetTime -lt (Get-Date)) {{ $targetTime = $targetTime.AddDays(1) }}
    Write-Host "合奏定时同步: 将于 $($targetTime.ToString('HH:mm:ss')) 准时起拍, 请切到游戏窗口... (F8 取消)"
    $lastSec = -1
    while ($true) {{
        if ([KB]::GetAsyncKeyState(0x77) -band 0x8000) {{ $stopped = $true; break }}
        $rem = ($targetTime - (Get-Date)).TotalMilliseconds
        if ($rem -le 0) {{ break }}
        $sec = [int][Math]::Ceiling($rem / 1000.0)
        if ($sec -ne $lastSec -and ($sec -le 10 -or ($sec % 5 -eq 0))) {{
            Write-Host "距离同步起拍还有 $sec 秒..."
            $lastSec = $sec
        }}
        if ($rem -gt 15) {{ Start-Sleep -Milliseconds 10 }}
    }}
    if ($stopped) {{ Write-Host "已取消。"; return }}
}} else {{
    for ($i = $COUNTDOWN; $i -gt 0; $i--) {{ Write-Host "$i 秒后开始, 请切到游戏窗口... (F8 停止)"; Start-Sleep 1 }}
}}
Write-Host "开始演奏: {title}  ($($notes.Count) 个音)"
if ($notes.Count -gt 0 -and $notes[0][0] -ge 150) {{
    Write-Host ("合奏同步: 前奏留白 {{0:N2}} 秒后本声部进入..." -f ($notes[0][0] / 1000.0))
}}

$sw = [Diagnostics.Stopwatch]::StartNew()
try {{
    foreach ($b in $batches) {{
        $target = 300.0 + $b[0]
        while ($sw.Elapsed.TotalMilliseconds -lt $target) {{
            if ([KB]::GetAsyncKeyState(0x77) -band 0x8000) {{ $stopped = $true; break }}
            if ($target - $sw.Elapsed.TotalMilliseconds -gt 3.0) {{ Start-Sleep -Milliseconds 1 }}
        }}
        if ($stopped) {{ break }}
        $lst = $b[1]
        $scans = [uint16[]]@($lst | ForEach-Object {{ $_[2] }})
        $ups   = [bool[]]@($lst | ForEach-Object {{ $_[1] }})
        [KB]::SendBatch($scans, $ups)
    }}
}} finally {{
    # 无论正常结束还是 F8 中断, 释放全部 7 个键防止卡键
    $allScans = [uint16[]]@($SCAN.Values | ForEach-Object {{ [uint16]$_ }})
    $allUps   = [bool[]]@($allScans | ForEach-Object {{ $true }})
    [KB]::SendBatch($allScans, $allUps)
}}
if ($stopped) {{ Write-Host "已停止。" }} else {{ Write-Host "演奏结束。" }}
'''

BAT = (
    '@echo off\r\n'
    'set "SELF=%~f0"\r\n'
    'net session >nul 2>&1\r\n'
    'if errorlevel 1 (\r\n'
    '    powershell -NoProfile -Command "Start-Process -FilePath $env:SELF -Verb RunAs"\r\n'
    '    exit /b\r\n'
    ')\r\n'
    'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dpn0.ps1"\r\n'
    'pause\r\n'
)


def write_script(out_dir, name, title, desc, events, names, speed=1.0, write_bat=True, origin_ms=None, meta_list=None):
    if not events:
        raise ValueError(f'{name} 没有可输出的音符事件')
    os.makedirs(out_dir, exist_ok=True)
    t0 = events[0][0] if origin_ms is None else origin_ms
    norm = [(max(0.0, ms - t0), k, dur) for ms, k, dur in events]
    data_lines = []
    header_lines = []

    if meta_list and len(meta_list) == len(norm):
        wrap_locs = []
        for (ms, k, dur), meta in zip(norm, meta_list):
            tok = f'{int(round(ms))}:{k}:{int(round(dur))}'
            sec = ms / 1000.0 / max(0.1, speed)
            label = names.get(k, k)
            tags = []
            if meta.get('wrap_dir') == 'down':
                tags.append(f"[折返↓ 原音↑+{meta['dp']}半音, 笛子骤降 {meta['prev_deg']}->{meta['deg']}]")
                wrap_locs.append(f"{sec:.2f}s({meta['prev_deg']}->{meta['deg']})")
            elif meta.get('wrap_dir') == 'up':
                tags.append(f"[折返↑ 原音↓{meta['dp']}半音, 笛子骤升 {meta['prev_deg']}->{meta['deg']}]")
                wrap_locs.append(f"{sec:.2f}s({meta['prev_deg']}->{meta['deg']})")

            # 注意: 行尾注释故意不包含冒号 ':', 保证旧版 duet_sync 也能兼容解析
            note_info = f"# {sec:6.2f}s  {label:<5s} ({meta['note_name']:<3s})"
            if tags:
                note_info += '  <<< ' + ' '.join(tags)
            data_lines.append(f'{tok:<14s} {note_info}')

        header_lines.append(
            f'# 单八度标注统计: 折返点 {len(wrap_locs)} 处 (Ctrl+F 搜索 "折返" 可快速定位微调)'
        )
        if wrap_locs:
            preview_w = ', '.join(wrap_locs[:12]) + (' ...' if len(wrap_locs) > 12 else '')
            header_lines.append(f'# 折返点速查: {preview_w}')
    else:
        line = []
        for ms, k, dur in norm:
            line.append(f'{int(round(ms))}:{k}:{int(round(dur))}')
            if len(line) == 12:
                data_lines.append(' '.join(line))
                line = []
        if line:
            data_lines.append(' '.join(line))

    data_header = ('\n'.join(header_lines) + '\n') if header_lines else ''
    names_ps = '; '.join(f'"{k}" = "{v}"' for k, v in names.items())
    text = PLAYER.format(
        title=title,
        desc=desc,
        data_header=data_header,
        data='\n'.join(data_lines),
        names=names_ps,
        speed=f'{speed:g}',
    )
    ps1_path = os.path.join(out_dir, name + '.ps1')
    with open(ps1_path, 'w', encoding='utf-8-sig', newline='\r\n') as f:
        f.write(text)
    if write_bat:
        bat_path = os.path.join(out_dir, name + '.bat')
        with open(bat_path, 'w', encoding='ascii', newline='') as f:
            f.write(BAT)
    return ps1_path


# ---------------- 交互式向导 ----------------

def run_interactive(args, info, tonic, auto_track):
    print_song_info(args.midi, info, tonic, auto_track)
    print('\n================ 交互式选择导出 ================')

    default_song = args.song or sanitize_filename(os.path.splitext(os.path.basename(args.midi))[0].split('.')[0])
    inp = input(f'1. 输出曲名/文件夹名 [默认: {default_song}]: ').strip()
    args.song = sanitize_filename(inp) if inp else default_song

    inp = input('2. 选择导出乐器 (1=全部, 2=仅笛子, 3=仅尤克里里) [默认: 1]: ').strip()
    args.inst = {'2': 'flute', '3': 'uke'}.get(inp, 'all')

    inp = input('3. 选择片段 (1=精华短版~40s, 2=主题+副歌~65s, 3=全曲, 4=按小节如 1-16, 5=按时间如 0:00-0:45) [默认: 1]: ').strip()
    if inp in ('', '1'):
        args.preset = 'short'
        args.suffix = args.suffix or '精华'
    elif inp == '2':
        args.preset = 'medium'
        args.suffix = args.suffix or '主题'
    elif inp == '3':
        args.preset = 'full'
    elif inp == '4':
        args.bars = input('   请输入小节范围 (例如 1-16 或 17-26): ').strip()
        if not args.suffix and args.bars:
            args.suffix = f'{args.bars}小节'
    elif inp == '5':
        tr = input('   请输入时间范围 (例如 0:00-0:45 或 40-85): ').strip()
        if '-' in tr:
            a, b = tr.split('-', 1)
            args.start = a.strip() or None
            args.end = b.strip() or None

    if args.inst in ('all', 'flute'):
        inp = input('4. 笛子模式 (1=纯净主旋律, 2=复调多音) [默认: 1]: ').strip()
        args.poly = (inp == '2')
        if not args.poly:
            inp_f = input('   是否自动借调找最低折返白键指法 (如五声曲借F调)? (1=是/默认, 2=否/固定do=1) [默认: 1]: ').strip()
            args.no_auto_fit = (inp_f == '2')
    if args.inst in ('all', 'uke'):
        inp = input('5. 尤克里里扫弦风格 (1=pop流行切分, 2=change换和弦轻扫, 3=half半小节轻扫, 4=beat每拍) [默认: 1]: ').strip()
        args.uke_style = {'2': 'change', '3': 'half', '4': 'beat'}.get(inp, 'pop')

    inp = input('6. 是否启用双人合奏同步时间轴? (1=否/各自从0秒开始, 2=是/共用起拍时间轴对齐前奏) [默认: 1]: ').strip()
    args.duet = (inp == '2') or args.duet

    inp = input(f'7. 文件名后缀 (留空则无后缀) [当前: {args.suffix or "无"}]: ').strip()
    if inp:
        args.suffix = inp
    print('================================================\n')


# ---------------- 主流程 ----------------

def main():
    ap = argparse.ArgumentParser(
        description='MIDI -> 星布谷地笛子/尤克里里自动弹奏脚本生成器 (支持自动建文件夹与选择性裁剪导出)'
    )
    ap.add_argument('midi', help='MIDI 文件路径')
    ap.add_argument('song', nargs='?', help='输出曲名前缀与默认子文件夹名 (默认取 MIDI 文件名)')

    # 查看与交互
    ap.add_argument('--info', action='store_true', help='仅分析 MIDI 轨道/分段/折返率, 不导出文件')
    ap.add_argument('-I', '--interactive', action='store_true', help='进入交互式向导逐步选择导出项')
    ap.add_argument('--preview', action='store_true', help='按小节打印导出结果的笛子简谱与尤克里里和弦')

    # 输出位置与文件选择
    ap.add_argument('-o', '--out-dir', help='自定义输出目录 (默认自动在 MIDI 同级目录下创建 <曲名> 文件夹)')
    ap.add_argument('--flat', action='store_true', help='不自动创建曲名子文件夹, 直接输出到目标目录')
    ap.add_argument('--suffix', default='', help='给导出文件名附加后缀 (例如 --suffix 精华 -> 曲名_精华_笛子.bat)')
    ap.add_argument('--no-bat', action='store_true', help='只生成 .ps1, 不生成 .bat 启动器')
    ap.add_argument('-i', '--inst', choices=['all', 'flute', 'uke'], default='all', help='选择导出乐器: all(默认) / flute(仅笛子) / uke(仅尤克里里)')

    # 片段裁剪 (默认导出约 40s 精华短版, 避免整首过长)
    ap.add_argument('--preset', choices=['short', 'medium', 'full'], default=None,
                    help='快捷时长预设: short(约40s精华短版, 默认) / medium(约65s主题+副歌) / full(全曲)')
    ap.add_argument('--full', action='store_true', help='导出整首全曲 (等价于 --preset full)')
    ap.add_argument('--bars', help='按小节范围裁剪 (1-based, 例如 1-16 或 17-26)')
    ap.add_argument('--start', help='起始时间 (秒或 mm:ss, 例如 0:40 或 40)')
    ap.add_argument('--end', help='结束时间 (秒或 mm:ss, 例如 1:25 或 85)')
    ap.add_argument('--max-sec', type=float, help='限制最长时长(秒), 自动向最近小节尾对齐')

    # 轨道与乐理参数
    ap.add_argument('--track', type=int, help='手动指定笛子主旋律轨道编号 (可用 --info 查看)')
    ap.add_argument('--channel', type=int, help='手动指定笛子主旋律 MIDI 通道 (0~15)')
    ap.add_argument('--all-tracks', action='store_true', help='强制合并所有轨道提取笛子主旋律 (关闭自动分轨识别)')
    ap.add_argument('--tonic', help='手动覆盖检测调性/白键映射起点 (例如 C, D, Eb, F#, B; 手动指定时自动关闭借调搜索)')
    ap.add_argument('--no-auto-fit', action='store_true', help='关闭自动单八度白键借调优化 (强制按原曲主音 do=1/A 映射)')
    ap.add_argument('--no-modulate', action='store_true', help='关闭自动转调分段跟踪 (全程锁定单一调性)')
    ap.add_argument('--speed', type=float, default=1.0, help='写入脚本的默认播放速度倍率 (默认 1.0)')
    ap.add_argument('--poly', action='store_true', help='笛子启用复调多音模式 (默认纯净主旋律)')
    ap.add_argument('--max-poly', type=int, default=4, help='复调模式下同时最多保留几个不同音阶键 (默认 4)')
    ap.add_argument('--melody-gap', type=int, default=12, help='单轨提取主旋律时的低音过滤半音差 (默认 12)')
    ap.add_argument('--uke-style', choices=['pop', 'change', 'half', 'beat'], default='pop',
                    help='尤克里里扫弦风格: pop(默认流行律动) / change(换和弦轻扫) / half(半小节) / beat(每拍)')
    ap.add_argument('--duet', action='store_true',
                    help='合奏同步模式: 笛子与尤克里里共用同一 0ms 起拍时间轴(保留前奏/弱起留白), 适合双人同时启动合奏')
    args = ap.parse_args()

    path = args.midi
    info = read_midi_ex(path)
    div, tempos, all_notes, tracks = info['div'], info['tempos'], info['notes'], info['tracks']
    if not all_notes:
        print('错误: 未从 MIDI 中解析到任何音符。')
        sys.exit(1)

    bar_ticks = bar_ticks_of(div, info['time_sigs'])
    end_tick_all = max(n[1] for n in all_notes)
    tonic = parse_tonic(args.tonic) if args.tonic else detect_tonic(all_notes, key_sigs=info.get('key_sigs'))
    auto_track = None if args.all_tracks else detect_melody_track(tracks, len(all_notes), end_tick_all, notes=all_notes)

    if args.info:
        print_song_info(path, info, tonic, auto_track)
        return

    if args.interactive:
        run_interactive(args, info, tonic, auto_track)

    song = sanitize_filename(args.song if args.song else os.path.splitext(os.path.basename(path))[0].split('.')[0])
    suffix = f'_{sanitize_filename(args.suffix)}' if args.suffix else ''

    # 输出目录: 默认自动创建 <MIDI目录>/<曲名>/
    if args.out_dir:
        out_dir = os.path.abspath(args.out_dir)
    else:
        base_dir = os.path.dirname(os.path.abspath(path))
        out_dir = base_dir if args.flat else os.path.join(base_dir, song)
    os.makedirs(out_dir, exist_ok=True)

    # 计算裁剪范围 (tick)
    total_sec_all = tick_to_ms(end_tick_all, div, tempos) / 1000.0
    slice_start = 0
    slice_end = end_tick_all
    slice_desc = '全曲'

    has_explicit_range = any(x is not None for x in (args.bars, args.start, args.end, args.max_sec))
    effective_preset = 'full' if args.full else args.preset
    used_default_short = False
    if effective_preset is None:
        if has_explicit_range:
            effective_preset = 'full'
        else:
            effective_preset = 'short'
            used_default_short = True

    if args.bars:
        m_bar = re.match(r'^\s*(\d+)\s*[-:~]\s*(\d+)\s*$', args.bars)
        if not m_bar:
            print(f'错误: --bars 格式应为 起-止 (如 1-16), 当前: {args.bars}')
            sys.exit(1)
        b0, b1 = int(m_bar.group(1)), int(m_bar.group(2))
        if b0 < 1 or b1 < b0:
            print('错误: --bars 小节范围无效。')
            sys.exit(1)
        slice_start = (b0 - 1) * bar_ticks
        slice_end = min(end_tick_all, b1 * bar_ticks)
        slice_desc = f'第 {b0}~{b1} 小节'
    else:
        if args.start is not None:
            slice_start = ms_to_tick(parse_time_sec(args.start) * 1000.0, div, tempos)
        if args.end is not None:
            slice_end = min(end_tick_all, ms_to_tick(parse_time_sec(args.end) * 1000.0, div, tempos))
        if args.start is not None or args.end is not None:
            slice_desc = f'{fmt_sec(tick_to_ms(slice_start, div, tempos)/1000)}~{fmt_sec(tick_to_ms(slice_end, div, tempos)/1000)}'

    max_sec = args.max_sec
    if max_sec is None and effective_preset == 'short':
        if total_sec_all > 45.0:
            max_sec = 42.0
            slice_desc = '精华短版'
        else:
            slice_desc = '全曲(本身较短)'
    elif max_sec is None and effective_preset == 'medium':
        if total_sec_all > 72.0:
            max_sec = 68.0
            slice_desc = '主题+副歌中版'
        else:
            slice_desc = '全曲'
    if max_sec is not None:
        mel_ref = filter_notes(all_notes, track=auto_track) if auto_track is not None else all_notes
        slice_end = min(slice_end, choose_preset_end_tick(mel_ref, div, tempos, bar_ticks, slice_start, end_tick_all, max_sec))
        if effective_preset == 'full':
            slice_desc = f'前 {fmt_sec(tick_to_ms(slice_end, div, tempos)/1000)}'

    sliced_all = filter_notes(all_notes, start_tick=slice_start, end_tick=slice_end)
    if not sliced_all:
        print('错误: 选定的片段范围内没有任何音符, 请用 --info 查看小节分布。')
        sys.exit(1)

    # 确定笛子主旋律轨道来源
    chosen_track = args.track if args.track is not None else auto_track
    is_dedicated = (chosen_track is not None or args.channel is not None) and not args.poly
    flute_source = filter_notes(
        sliced_all,
        track=chosen_track if not args.poly else args.track,
        channel=args.channel,
    )
    if not flute_source:
        flute_source = sliced_all
        is_dedicated = False

    track_mono_ratio = None
    if chosen_track is not None:
        for t in tracks:
            if t['index'] == chosen_track:
                track_mono_ratio = t['mono_ratio']
                break

    # 片段重定调 + 转调分段跟踪 (未手动 --tonic 且片段音符足够时优先基于裁剪片段定调)
    if not args.tonic and len(sliced_all) >= 16:
        sliced_ks = [ks for ks in (info.get('key_sigs') or []) if slice_start <= ks[0] < slice_end]
        tonic = detect_tonic(sliced_all, key_sigs=sliced_ks or info.get('key_sigs'))

    tonic_segments = None
    if not args.tonic and not args.no_modulate and not args.poly:
        cand_segs = detect_tonic_segments(
            sliced_all, div, tempos, bar_ticks, base_tonic=tonic,
            key_sigs=info.get('key_sigs'), time_sigs=info['time_sigs'],
        )
        if len(cand_segs) > 1:
            tonic_segments = cand_segs

    # 自动搜索最佳单八度白键借调指法 (未手动 --tonic、未检测到分段转调且未 --no-auto-fit 时默认启用)
    orig_tonic = tonic
    fit_info = None
    if not args.tonic and not args.no_auto_fit and not args.poly and not tonic_segments and (args.inst in ('all', 'flute') or args.duet):
        mel_sel = _extract_flute_melody_notes(
            flute_source, div, tempos, is_dedicated_track=is_dedicated,
            melody_gap=args.melody_gap, track_mono_ratio=track_mono_ratio,
        )
        fit_info = find_best_flute_tonic(
            mel_sel,
            orig_tonic,
            range_mode='wrap',
            allow_g_mode=(args.inst == 'flute' and not args.duet),
        )
        if fit_info['improved']:
            tonic = fit_info['tonic']

    seg_sec = (tick_to_ms(max(n[1] for n in sliced_all), div, tempos) - tick_to_ms(min(n[0] for n in sliced_all), div, tempos)) / 1000.0
    trk_msg = f'自动选中主旋律轨 Track {chosen_track}' if (args.track is None and auto_track is not None) else (
        f'指定 Track {args.track}' if args.track is not None else '单轨高音提取'
    )
    if tonic_segments:
        mod_chain = ' → '.join(NAMES[s[2]] for s in tonic_segments)
        key_summary = f'{NAMES[tonic]} 大调 · 自动跟随转调 ({mod_chain})'
        print(f'调性: {key_summary} | 片段: {slice_desc} ({fmt_sec(seg_sec)}) | 旋律源: {trk_msg}')
    elif fit_info and fit_info['improved']:
        key_summary = (
            f"原曲 {NAMES[orig_tonic]} 大调 -> 自动借 {fit_info['do_name']} 大调指法 "
            f"(do={fit_info['do_deg']}/{fit_info['do_key']}, 键1={NAMES[tonic]})"
        )
        print(f'调性: {key_summary} | 片段: {slice_desc} ({fmt_sec(seg_sec)}) | 旋律源: {trk_msg}')
        print(
            f"自动借调优化: 折返率 {fit_info['orig_wrap_raw']*100:.1f}% -> {fit_info['wrap_eff']*100:.1f}% "
            f"(错音 {fit_info['acc']*100:.1f}%, 笛子与尤克里里同步移调; 如需关闭请加 --no-auto-fit)"
        )
    else:
        key_summary = f'{NAMES[tonic]} 大调, do={NAMES[tonic]}'
        print(f'调性: {NAMES[tonic]} 大调 (do={NAMES[tonic]}) | 片段: {slice_desc} ({fmt_sec(seg_sec)}) | 旋律源: {trk_msg}')
    print(f'输出目录: {out_dir}')

    generated = []
    flute_events, flute_metas, uke_events = [], None, []
    flute_mode_desc = ''

    # 先计算两件乐器事件, 以便 --duet 合奏模式计算共享起拍原点 shared_t0
    if args.inst in ('all', 'flute') or args.duet:
        if args.poly:
            flute_events = arrange_flute(flute_source, div, tempos, tonic, max_poly=args.max_poly)
            flute_mode_desc = '复调多音模式'
        else:
            flute_events, flute_metas = arrange_flute_melody(
                flute_source,
                div,
                tempos,
                tonic,
                melody_gap=args.melody_gap,
                is_dedicated_track=is_dedicated,
                range_mode='wrap',
                return_meta=True,
                track_mono_ratio=track_mono_ratio,
                tonic_segments=tonic_segments,
            )
            flute_mode_desc = f'纯净主旋律模式 ({trk_msg}, 原样折返)'

    if args.inst in ('all', 'uke') or args.duet:
        uke_events = arrange_ukulele(
            sliced_all, div, tempos, tonic, style=args.uke_style,
            bar_ticks=bar_ticks, time_sigs=info['time_sigs'], tonic_segments=tonic_segments,
        )

    shared_t0 = None
    if args.duet:
        starts = [ev[0][0] for ev in (flute_events, uke_events) if ev]
        if starts:
            shared_t0 = min(starts)
            fl_off = (flute_events[0][0] - shared_t0) / 1000.0 / args.speed if flute_events else 0.0
            uk_off = (uke_events[0][0] - shared_t0) / 1000.0 / args.speed if uke_events else 0.0
            print(f'合奏同步模式: 已对齐共同时间轴 (笛子 +{fl_off:.2f}s 进入 | 尤克里里 +{uk_off:.2f}s 进入)')

    duet_tag = ' [合奏同步]' if args.duet else ''

    # 1. 笛子
    if args.inst in ('all', 'flute'):
        flute_names = {KEYS[i]: f'{i + 1} {s}' for i, s in enumerate('do re mi fa so la ti'.split())}
        fname = f'{song}{suffix}_笛子'
        write_script(
            out_dir,
            fname,
            f'{song}{suffix} (笛子 1~7){duet_tag}',
            f'按键: A=1do S=2re D=3mi F=4fa J=5so K=6la L=7ti   {key_summary}; 片段: {slice_desc}; {flute_mode_desc}{duet_tag}',
            flute_events,
            flute_names,
            speed=args.speed,
            write_bat=not args.no_bat,
            origin_ms=shared_t0,
            meta_list=flute_metas,
        )
        t_ref = shared_t0 if shared_t0 is not None else flute_events[0][0]
        fl_dur = (flute_events[-1][0] - t_ref) / 1000.0 / args.speed if flute_events else 0.0
        extra_stat = ''
        if flute_metas:
            n_wrap = sum(1 for m in flute_metas if m.get('wrap_dir'))
            extra_stat = f', 折返 {n_wrap} 处'
        generated.append(f'{fname}.ps1 ({len(flute_events)} 音, {fmt_sec(fl_dur)}{extra_stat})')

    # 2. 尤克里里
    if args.inst in ('all', 'uke'):
        if uke_events:
            uke_names = {k: v[0] for k, v in UKE.items()}
            uname = f'{song}{suffix}_尤克里里'
            write_script(
                out_dir,
                uname,
                f'{song}{suffix} (尤克里里){duet_tag}',
                f'按键: A=C S=Dm D=Em F=F J=G K=Am L=G7   {key_summary}; 片段: {slice_desc}; 扫弦风格: {args.uke_style}{duet_tag}',
                uke_events,
                uke_names,
                speed=args.speed,
                write_bat=not args.no_bat,
                origin_ms=shared_t0,
            )
            t_ref = shared_t0 if shared_t0 is not None else uke_events[0][0]
            uk_dur = (uke_events[-1][0] - t_ref) / 1000.0 / args.speed if uke_events else 0.0
            generated.append(f'{uname}.ps1 ({len(uke_events)} 扫, {fmt_sec(uk_dur)}, 风格={args.uke_style})')
        else:
            print('提示: 当前片段未检测到有效和声, 已跳过尤克里里导出。')

    print('已生成: ' + ' | '.join(generated))

    if used_default_short and total_sec_all > 45.0:
        print(f'提示: 默认已裁剪为约 40s 精华短版 (全曲 {fmt_sec(total_sec_all)}), 如需导出更长片段可加 --preset medium (~65s) / --full (全曲) / --bars 起-止。')
    elif seg_sec > 90.0 and effective_preset == 'full' and not args.bars and args.max_sec is None and args.end is None:
        print(f'提示: 全曲较长 ({fmt_sec(seg_sec)}), 可去掉 --full 使用默认约 40s 精华短版, 或加 --preset medium / --bars 1-16。')

    if args.preview:
        flute_groups = defaultdict(list)
        cur_t, cur_grp = -1e9, []
        bar_ms = tick_to_ms(bar_ticks, div, tempos) or 2000.0
        for ms, k, _ in flute_events:
            if abs(ms - cur_t) <= 12.0:
                cur_grp.append(str(KEYS.index(k) + 1))
            else:
                if cur_grp:
                    flute_groups[int(cur_t // bar_ms) + 1].append('+'.join(cur_grp) if len(cur_grp) > 1 else cur_grp[0])
                cur_t, cur_grp = ms, [str(KEYS.index(k) + 1)]
        if cur_grp:
            flute_groups[int(cur_t // bar_ms) + 1].append('+'.join(cur_grp) if len(cur_grp) > 1 else cur_grp[0])

        uke_bars = defaultdict(list)
        for ms, k, _ in uke_events:
            uke_bars[int(ms // bar_ms) + 1].append(UKE[k][0])

        print('\n小节预览 (最多前 30 小节):')
        for b in sorted(set(flute_groups) | set(uke_bars))[:30]:
            print(f'{b:3d}: {" ".join(flute_groups[b]):48s} | {" ".join(uke_bars[b])}')


if __name__ == '__main__':
    main()

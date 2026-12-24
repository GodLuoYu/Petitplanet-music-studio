# -*- coding: utf-8 -*-
"""
MIDI 分析、编排、音符微调与脚本导出服务。
直接复用根目录 midi2game.py 的全部核心乐理与编排算法。
"""
import base64
from collections import defaultdict
import os
import re
import tempfile
import uuid

import midi2game as m2g
from backend.audio_to_midi import (
    AUDIO_EXTS,
    convert_audio_to_midi,
)


FLUTE_KEY_LABELS = {
    'A': '1 do',
    'S': '2 re',
    'D': '3 mi',
    'F': '4 fa',
    'J': '5 so',
    'K': '6 la',
    'L': '7 ti',
}

UKE_KEY_LABELS = {k: v[0] for k, v in m2g.UKE.items()}

DEFAULT_PLAYBACK_CFG = {
    'speed': 1.0,
    'countdown': 3,
    'min_press_ms': 35,
    'max_press_ms': 2000,
    'use_note_len': True,
    'chord_stagger_ms': 0,
    'retrigger_gap_ms': 20,
}


def _safe_float(val, default):
    try:
        if val is None or val == '':
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val, default):
    try:
        if val is None or val == '':
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def _normalize_note_override(raw):
    """兼容旧版字符串覆盖 ('A'..'L'|'skip') 与新版结构化逐音覆盖 ({key, skip, dur_ms, gap_ms, lead_ms})。"""
    if not raw:
        return {}
    if isinstance(raw, str):
        s = raw.strip()
        if s == 'skip':
            return {'skip': True}
        if s.upper() in m2g.KEYS:
            return {'key': s.upper()}
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    if raw.get('skip'):
        out['skip'] = True
    k = str(raw.get('key') or '').strip().upper()
    if k in m2g.KEYS:
        out['key'] = k
    if raw.get('dur_ms') not in (None, ''):
        d = _safe_float(raw.get('dur_ms'), None)
        if d is not None:
            out['dur_ms'] = max(15.0, min(10000.0, d))
    if raw.get('gap_ms') not in (None, ''):
        g = _safe_float(raw.get('gap_ms'), None)
        if g is not None:
            out['gap_ms'] = max(0.0, min(10000.0, g))
    if raw.get('lead_ms') not in (None, ''):
        ld = _safe_float(raw.get('lead_ms'), None)
        if ld is not None:
            out['lead_ms'] = max(0.0, min(30000.0, ld))
    return out


_normalize_flute_override = _normalize_note_override


def _normalize_added_note(raw, default_dur=240.0):
    """标准化前端新增音符结构（支持全曲绝对坐标 abs_ms、不顺延填隙与顺延后续音符）。"""
    if not isinstance(raw, dict):
        return None
    nid = str(raw.get('id') or '').strip()
    if not nid:
        return None
    k = str(raw.get('key') or 'A').strip().upper()
    if k not in m2g.KEYS:
        k = 'A'
    d = _safe_float(raw.get('dur_ms'), default_dur)
    dur_ms = max(15.0, min(10000.0, d if d is not None else default_dur))
    gap_ms = None
    if raw.get('gap_ms') not in (None, ''):
        g = _safe_float(raw.get('gap_ms'), None)
        if g is not None:
            gap_ms = max(0.0, min(10000.0, g))
    lead_ms = None
    if raw.get('lead_ms') not in (None, ''):
        ld = _safe_float(raw.get('lead_ms'), None)
        if ld is not None:
            lead_ms = max(0.0, min(30000.0, ld))
    abs_ms_val = None
    if raw.get('abs_ms') not in (None, ''):
        am = _safe_float(raw.get('abs_ms'), None)
        if am is not None:
            abs_ms_val = max(0.0, min(3_600_000.0, am))
    ms_val = None
    if raw.get('ms') not in (None, ''):
        m = _safe_float(raw.get('ms'), None)
        if m is not None:
            ms_val = max(0.0, min(3_600_000.0, m))
    anchor_offset_ms = None
    if raw.get('anchor_offset_ms') not in (None, ''):
        off = _safe_float(raw.get('anchor_offset_ms'), None)
        if off is not None:
            anchor_offset_ms = max(-3_600_000.0, min(3_600_000.0, off))
    anchor_id = str(raw.get('anchor_id') or '').strip() or None
    anchor_pos = str(raw.get('anchor_pos') or 'after').strip().lower()
    if anchor_pos not in ('after', 'before', 'time'):
        anchor_pos = 'after'
    return {
        'id': nid,
        'key': k,
        'dur_ms': dur_ms,
        'gap_ms': gap_ms,
        'lead_ms': lead_ms,
        'abs_ms': abs_ms_val,
        'ms': ms_val,
        'anchor_id': anchor_id,
        'anchor_pos': anchor_pos,
        'anchor_offset_ms': anchor_offset_ms,
        'shift_after': bool(raw.get('shift_after', False)),
        'skip': bool(raw.get('skip', False)),
    }


def _apply_track_edits(
    base_events,
    base_metas,
    track_t0,
    overrides_raw,
    added_raw,
    *,
    is_flute,
    poly,
    slice_start_ms,
    slice_end_ms=None,
    bar_ms_approx,
    start_bar_num,
    playback,
):
    """
    统一对笛子或尤克里里声部应用逐音覆盖 (overrides) 与手工新增音符 (added)：
    1. 每个原始 MIDI 音符使用全曲绝对坐标稳定标识 `m_<abs_ms>_<slot>`，切换裁剪起止时间或小节段时
       修改始终精确跟随原音符，绝不串位；同时向后兼容旧版片内序号字符串键。
    2. 新增音符同样基于全曲绝对坐标 abs_ms / 全曲锚点过滤与定位，切换片段起止时间时保持真实乐曲位置。
    3. 所有原始音符、填隙新增音符与顺延新增音符先合成基线序列，再执行统一单遍时间轴计算：
       - 未修改前音空闲时，填隙新增音符不移动后续原始音符；
       - 修改任意前驱音符的「空闲时长」时，前音空闲优先级最高，紧随其后的新增音符会准确跟随顺延，不再被起始时间锁死。
    """
    norm_ov_map = {}
    if isinstance(overrides_raw, dict):
        for k_str, raw_v in overrides_raw.items():
            nv = _normalize_note_override(raw_v)
            if nv:
                norm_ov_map[str(k_str)] = nv

    default_add_dur = 240.0 if is_flute else 360.0
    shift_added = []
    free_added = []
    if isinstance(added_raw, list):
        for raw_a in added_raw:
            na = _normalize_added_note(raw_a, default_dur=default_add_dur)
            if not na:
                continue
            if na['shift_after']:
                shift_added.append(na)
            else:
                free_added.append(na)

    # 1. 为当前片段内每个原始 MIDI 音符生成基于全曲绝对毫秒的稳定 ID
    seen_t_counts = defaultdict(int)
    base_nodes = []
    for i, (orig_abs_ms, key, orig_dur) in enumerate(base_events):
        t_int = int(round(float(orig_abs_ms)))
        slot = seen_t_counts[t_int]
        seen_t_counts[t_int] = slot + 1
        stable_id = f'm_{t_int}_{slot}'
        # 优先匹配全曲稳定 ID；兼容旧版片内序号 ('0', '1', ...) 与 'orig_0'
        ov = (
            norm_ov_map.get(stable_id)
            or norm_ov_map.get(f'orig_{i}')
            or norm_ov_map.get(str(i))
            or {}
        )
        base_nodes.append({
            'id': stable_id,
            'orig_idx': i,
            'is_added': False,
            'shift_after': False,
            'orig_key': key,
            'orig_abs_ms': float(orig_abs_ms),
            'orig_ms': max(0.0, float(orig_abs_ms) - track_t0),
            'orig_dur': float(orig_dur),
            'orig_step': 0.0,
            'orig_gap': 0.0,
            'ov': dict(ov),
            'meta': dict(base_metas[i]) if (base_metas and i < len(base_metas)) else None,
            'forced_step': None,
            'default_tail_gap': 0.0,
            'order': i,
        })

    # 辅助映射：支持通过全曲 stable_id、旧版 orig_<i> 查锚点
    node_by_id = {}
    for nd in base_nodes:
        node_by_id[nd['id']] = nd
        node_by_id[f"orig_{nd['orig_idx']}"] = nd

    eff_slice_lo = float(slice_start_ms) if slice_start_ms is not None else 0.0
    if slice_end_ms is not None:
        eff_slice_hi = float(slice_end_ms)
    elif base_nodes:
        eff_slice_hi = max(nd['orig_abs_ms'] + nd['orig_dur'] for nd in base_nodes) + 500.0
    else:
        eff_slice_hi = float('inf')

    def _in_slice_window(abs_val):
        if abs_val is None:
            return True
        if not base_nodes:
            return True
        return (eff_slice_lo - 250.0) <= abs_val <= (eff_slice_hi + 250.0)

    def _build_added_override(a):
        ov = {'key': a['key'], 'dur_ms': a['dur_ms']}
        if a['gap_ms'] is not None:
            ov['gap_ms'] = a['gap_ms']
        if a['lead_ms'] is not None:
            ov['lead_ms'] = a['lead_ms']
        if a['skip']:
            ov['skip'] = True
        return ov

    # 2. 先将属于当前片段的「填隙不顺延」新增音符按全曲绝对坐标并入基线序列
    free_nodes = []
    for ord_i, a in enumerate(free_added):
        anc_id = a['anchor_id']
        anc_node = node_by_id.get(anc_id) if anc_id else None

        if anc_id and anc_id not in ('__start__', '__end__'):
            if anc_node is not None:
                if a['anchor_offset_ms'] is not None:
                    base_abs = max(0.0, anc_node['orig_abs_ms'] + a['anchor_offset_ms'])
                elif a['abs_ms'] is not None:
                    base_abs = max(0.0, a['abs_ms'])
                elif a['anchor_pos'] == 'before':
                    base_abs = max(0.0, anc_node['orig_abs_ms'] - a['dur_ms'] - 20.0)
                else:
                    base_abs = anc_node['orig_abs_ms'] + anc_node['orig_dur'] + 20.0
            else:
                # 锚点音符不在当前片段内：仅当显式全曲 abs_ms 落在当前片段内时才保留
                if a['abs_ms'] is not None and _in_slice_window(a['abs_ms']):
                    base_abs = max(0.0, a['abs_ms'])
                else:
                    continue
        else:
            if a['abs_ms'] is not None:
                if not _in_slice_window(a['abs_ms']):
                    continue
                base_abs = max(0.0, a['abs_ms'])
            elif a['ms'] is not None:
                base_abs = max(0.0, track_t0 + a['ms'])
            elif anc_id == '__start__':
                base_abs = base_nodes[0]['orig_abs_ms'] if base_nodes else track_t0
            elif anc_id == '__end__':
                base_abs = (base_nodes[-1]['orig_abs_ms'] + base_nodes[-1]['orig_dur'] + 80.0) if base_nodes else track_t0
            else:
                base_abs = track_t0

        ov = _build_added_override(a)

        fnode = {
            'id': a['id'],
            'orig_idx': None,
            'is_added': True,
            'shift_after': False,
            'orig_key': a['key'],
            'orig_abs_ms': base_abs,
            'orig_ms': max(0.0, base_abs - track_t0),
            'orig_dur': a['dur_ms'],
            'orig_step': 0.0,
            'orig_gap': 0.0,
            'ov': ov,
            'meta': None,
            'forced_step': None,
            'default_tail_gap': a['gap_ms'] if a['gap_ms'] is not None else 0.0,
            'order': 2_000_000 + ord_i,
        }
        node_by_id[fnode['id']] = fnode
        free_nodes.append(fnode)

    seq = base_nodes + free_nodes
    seq.sort(key=lambda it: (it['orig_abs_ms'], 1 if it['is_added'] else 0, it['order']))

    # 基于合并后的基线序列计算每对相邻音符的自然步距（填隙音符与前后音符之和正好等于原步距，不推动后续音符）
    for k, it in enumerate(seq):
        if k + 1 < len(seq):
            step = max(0.0, seq[k + 1]['orig_abs_ms'] - it['orig_abs_ms'])
            it['orig_step'] = step
            it['orig_gap'] = max(0.0, step - it['orig_dur'])
        else:
            it['orig_step'] = 0.0
            it['orig_gap'] = 0.0

    # 3. 将属于当前片段的「顺延后续音符」新增音符按锚点插入序列
    for ord_i, a in enumerate(shift_added):
        anc_id = a['anchor_id']
        anc_in_seq = None
        if anc_id and anc_id not in ('__start__', '__end__'):
            anc_in_seq = next((k for k, it in enumerate(seq) if it['id'] == anc_id or (it['orig_idx'] is not None and f"orig_{it['orig_idx']}" == anc_id)), None)
            if anc_in_seq is None:
                if a['abs_ms'] is not None and not _in_slice_window(a['abs_ms']):
                    continue
                if a['abs_ms'] is None and a['ms'] is None:
                    continue
        elif a['abs_ms'] is not None and not _in_slice_window(a['abs_ms']):
            continue

        add_gap = a['gap_ms'] if a['gap_ms'] is not None else 60.0
        ov = _build_added_override(a)

        init_abs = a['abs_ms'] if a['abs_ms'] is not None else (track_t0 + (a['ms'] if a['ms'] is not None else 0.0))
        node = {
            'id': a['id'],
            'orig_idx': None,
            'is_added': True,
            'shift_after': True,
            'orig_key': a['key'],
            'orig_abs_ms': max(0.0, init_abs),
            'orig_ms': max(0.0, init_abs - track_t0),
            'orig_dur': a['dur_ms'],
            'orig_step': a['dur_ms'] + add_gap,
            'orig_gap': add_gap,
            'ov': ov,
            'meta': None,
            'forced_step': a['dur_ms'] + add_gap,
            'default_tail_gap': a['gap_ms'] if a['gap_ms'] is not None else 0.0,
            'order': 1_000_000 + ord_i,
        }

        if not seq:
            seq.append(node)
        elif anc_id == '__start__':
            node['orig_abs_ms'] = seq[0]['orig_abs_ms']
            node['orig_ms'] = seq[0]['orig_ms']
            seq.insert(0, node)
        elif anc_id == '__end__' or (anc_id is None and a['abs_ms'] is None and a['ms'] is None):
            prev = seq[-1]
            if prev['orig_step'] <= 0 and prev['forced_step'] is None:
                prev['orig_step'] = prev['orig_dur'] + 80.0
                prev['orig_gap'] = 80.0
            node['orig_abs_ms'] = prev['orig_abs_ms'] + prev['orig_step']
            node['orig_ms'] = max(0.0, node['orig_abs_ms'] - track_t0)
            seq.append(node)
        elif anc_in_seq is not None:
            if a['anchor_pos'] == 'before':
                node['orig_abs_ms'] = seq[anc_in_seq]['orig_abs_ms']
                node['orig_ms'] = seq[anc_in_seq]['orig_ms']
                seq.insert(anc_in_seq, node)
            else:
                prev = seq[anc_in_seq]
                if anc_in_seq == len(seq) - 1 and prev['orig_step'] <= 0 and prev['forced_step'] is None:
                    prev['orig_step'] = prev['orig_dur'] + 80.0
                    prev['orig_gap'] = 80.0
                node['orig_abs_ms'] = prev['orig_abs_ms'] + prev['orig_step']
                node['orig_ms'] = max(0.0, node['orig_abs_ms'] - track_t0)
                seq.insert(anc_in_seq + 1, node)
        else:
            ins = next((k for k, it in enumerate(seq) if it['orig_abs_ms'] >= node['orig_abs_ms']), len(seq))
            if ins == len(seq) and seq:
                prev = seq[-1]
                if prev['orig_step'] <= 0 and prev['forced_step'] is None:
                    prev['orig_step'] = prev['orig_dur'] + 80.0
                    prev['orig_gap'] = 80.0
            seq.insert(ins, node)

    # 4. 统一单遍顺序时间轴计算：任意前驱音符的显式「空闲时长」优先级最高，紧随其后的新增音符自动顺延
    cur_ms = seq[0]['orig_ms'] if seq else 0.0
    if seq and 'lead_ms' in seq[0]['ov']:
        cur_ms = seq[0]['ov']['lead_ms']

    n_seq = len(seq)
    for k, item in enumerate(seq):
        ov = item['ov']
        skipped = bool(ov.get('skip'))
        has_orig_dur_ov = ('dur_ms' in ov) and (not item['is_added'])
        dur_k = ov['dur_ms'] if 'dur_ms' in ov else item['orig_dur']
        item['eff_ms'] = cur_ms
        item['eff_dur'] = dur_k

        if k + 1 < n_seq:
            if 'gap_ms' in ov:
                gap_k = ov['gap_ms']
                next_ms = cur_ms + dur_k + gap_k
            elif item['forced_step'] is not None:
                next_ms = cur_ms + item['forced_step']
                gap_k = max(0.0, next_ms - (cur_ms + dur_k))
            else:
                natural_next = cur_ms + item['orig_step']
                # 仅单音原始音符手动拉长按住超过下一音起点时自动顺延，避免填隙新增音符意外推后后续原始音符
                if is_flute and (not poly) and (not skipped) and has_orig_dur_ov and (cur_ms + dur_k > natural_next):
                    next_ms = cur_ms + dur_k + 18.0
                else:
                    next_ms = natural_next
                gap_k = max(0.0, next_ms - (cur_ms + dur_k))
            item['eff_gap'] = gap_k
            cur_ms = next_ms
        else:
            item['eff_gap'] = ov['gap_ms'] if 'gap_ms' in ov else item['default_tail_gap']

    merged = seq
    n_merged = n_seq

    # 统计自定义按住时长极值，用于导出与试听保护不被全局上限截断
    max_custom_dur = 0.0
    min_custom_dur = None
    for it in merged:
        skipped = bool(it['ov'].get('skip'))
        if (not skipped) and (it['is_added'] or 'dur_ms' in it['ov']):
            d_val = it['eff_dur']
            max_custom_dur = max(max_custom_dur, d_val)
            min_custom_dur = d_val if min_custom_dur is None else min(min_custom_dur, d_val)

    items = []
    active_raw = []
    active_metas = []
    wrap_count = 0
    adj_count = 0
    orig_override_count = 0
    added_count = 0

    for idx, it in enumerate(merged):
        ov = it['ov']
        rel_ms = it['eff_ms']
        eff_dur = it['eff_dur']
        eff_gap = it['eff_gap']
        skipped = bool(ov.get('skip'))
        orig_key = it['orig_key']
        ov_key = ov.get('key')
        eff_key = ov_key if (ov_key and ov_key in m2g.KEYS) else orig_key
        eff_deg = m2g.KEYS.index(eff_key) + 1

        meta = None
        if is_flute:
            meta = dict(it['meta']) if it['meta'] is not None else {
                'pitch': None,
                'note_name': '',
                'raw_deg': m2g.KEYS.index(orig_key) + 1,
                'deg': eff_deg,
                'action': None,
                'over_dir': 0,
                'wrap_dir': None,
                'dp': 0,
                'prev_deg': None,
            }
            if eff_key != orig_key or it['is_added']:
                meta['deg'] = eff_deg
                meta['manual_override'] = True
            else:
                meta['manual_override'] = False

        if not skipped:
            if is_flute and meta:
                if meta.get('wrap_dir'):
                    wrap_count += 1
                if meta.get('action'):
                    adj_count += 1
            active_raw.append((track_t0 + rel_ms, eff_key, eff_dur))
            if is_flute and base_metas is not None:
                active_metas.append(meta)

        bar_no = start_bar_num + max(0, int(((track_t0 + rel_ms) - slice_start_ms) // bar_ms_approx))
        has_key_ov = (not it['is_added']) and bool(ov_key and ov_key != orig_key)
        has_dur_ov = it['is_added'] or ('dur_ms' in ov)
        has_gap_ov = ('gap_ms' in ov)
        has_lead_ov = (idx == 0 and 'lead_ms' in ov)
        has_orig_ov = (not it['is_added']) and bool(skipped or has_key_ov or has_dur_ov or has_gap_ov or has_lead_ov)
        if it['is_added']:
            added_count += 1
        elif has_orig_ov:
            orig_override_count += 1

        row = {
            'id': it['id'],
            'orig_idx': it['orig_idx'],
            'is_added': it['is_added'],
            'shift_after': it['shift_after'],
            'idx': idx,
            'ms': round(rel_ms, 1),
            'orig_ms': round(it['orig_ms'], 1),
            'orig_abs_ms': round(it['orig_abs_ms'], 1),
            'dur': round(eff_dur, 1),
            'orig_dur': round(it['orig_dur'], 1),
            'gap_ms': round(eff_gap, 1),
            'orig_gap_ms': round(it['orig_gap'], 1),
            'is_last': (idx == n_merged - 1),
            'key': eff_key,
            'orig_key': orig_key,
            'deg': eff_deg,
            'label': FLUTE_KEY_LABELS[eff_key] if is_flute else UKE_KEY_LABELS[eff_key],
            'bar': bar_no,
            'skipped': skipped,
            'override': ('skip' if skipped else (ov_key if has_key_ov else '')),
            'has_override': bool(it['is_added'] or has_orig_ov),
            'has_key_ov': has_key_ov,
            'has_dur_ov': has_dur_ov,
            'has_gap_ov': has_gap_ov,
            'has_lead_ov': has_lead_ov,
        }
        if is_flute:
            row.update({
                'note_name': meta.get('note_name', ''),
                'raw_deg': meta.get('raw_deg', eff_deg),
                'action': meta.get('action'),
                'over_dir': meta.get('over_dir', 0),
                'wrap_dir': meta.get('wrap_dir'),
                'dp': meta.get('dp', 0),
                'prev_deg': meta.get('prev_deg'),
            })
        else:
            row['chord'] = UKE_KEY_LABELS[eff_key]
        items.append(row)

    speed = playback['speed']
    track_playback = dict(playback)
    raised_max = (max_custom_dur > 0 and (max_custom_dur / speed) > playback['max_press_ms'])
    lowered_min = (min_custom_dur is not None and (min_custom_dur / speed) < playback['min_press_ms'])
    if raised_max:
        track_playback['max_press_ms'] = round(max_custom_dur / speed, 1)
    if lowered_min:
        track_playback['min_press_ms'] = max(15.0, round(min_custom_dur / speed, 1))

    def _payload_dur(item):
        d = item['dur']
        if item['has_dur_ov'] or not playback['use_note_len']:
            return d
        if raised_max:
            d = min(d, playback['max_press_ms'] * speed)
        if lowered_min:
            d = max(d, playback['min_press_ms'] * speed)
        return round(d, 1)

    active_items = [x for x in items if not x['skipped']]
    dur_ms = max(
        (x['ms'] + x['dur'] + (x['gap_ms'] if x['is_last'] else 0.0) for x in active_items),
        default=0.0,
    )
    payload_notes = [[x['ms'], x['key'], _payload_dur(x)] for x in active_items]
    if raised_max or lowered_min:
        active_raw = [(track_t0 + x['ms'], x['key'], _payload_dur(x)) for x in active_items]

    return {
        'items': items,
        'active_items': active_items,
        'active_raw': active_raw,
        'active_metas': active_metas if (is_flute and base_metas is not None) else None,
        'playback': track_playback,
        'payload_notes': payload_notes,
        'dur_ms': dur_ms,
        'wrap_count': wrap_count,
        'adj_count': adj_count,
        'orig_override_count': orig_override_count,
        'added_count': added_count,
        'edit_count': orig_override_count + added_count,
    }


class MidiService:
    """管理已加载的 MIDI 缓存、结构分析、实时编排与脚本导出。"""

    def __init__(self, workspace_dir, data_dir=None):
        self.workspace_dir = os.path.abspath(workspace_dir)
        self.data_dir = os.path.abspath(data_dir) if data_dir else os.path.join(self.workspace_dir, 'data')
        self._cache = {}       # path_key -> {'path': str, 'name': str, 'info': dict}
        self._temp_files = []  # 拖拽/上传字节流落地临时路径

    def _get_temp_dir(self):
        """临时上传与音频提取中间文件目录：优先留在项目 data/temp，只读时回退系统临时目录。"""
        cand = os.path.join(self.data_dir, 'temp')
        try:
            os.makedirs(cand, exist_ok=True)
            return cand
        except OSError:
            fallback = os.path.join(tempfile.gettempdir(), 'starvalley_music_studio')
            os.makedirs(fallback, exist_ok=True)
            return fallback

    def _is_temp_path(self, path):
        norm = os.path.normcase(os.path.abspath(path))
        temp_roots = (
            os.path.normcase(os.path.abspath(os.path.join(self.data_dir, 'temp'))),
            os.path.normcase(os.path.abspath(tempfile.gettempdir())),
        )
        for root in temp_roots:
            if norm == root or norm.startswith(root + os.sep):
                return True
        return False

    def cleanup(self):
        for p in self._temp_files:
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass
        self._temp_files.clear()

    def scan_library(self, extra_dirs=None):
        """扫描工作区与 Music-Mid 目录下的 MIDI 文件和已有 .ps1 乐谱。"""
        roots = [self.workspace_dir]
        if extra_dirs:
            for d in extra_dirs:
                if d and os.path.isdir(d):
                    ad = os.path.abspath(d)
                    if ad not in roots:
                        roots.append(ad)

        midis = []
        audios = []
        scripts = []
        seen_midis = set()
        seen_audios = set()
        seen_scripts = set()
        skip_dirs = {'.venv', 'venv', '__pycache__', '.git', 'build', 'dist', 'web', 'backend', 'Pic', 'node_modules', 'models', 'logs', 'data'}

        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith('.')]
                for fn in sorted(filenames):
                    low = fn.lower()
                    ext = os.path.splitext(low)[1]
                    full = os.path.join(dirpath, fn)
                    norm = os.path.normcase(os.path.abspath(full))
                    rel = os.path.relpath(full, root) if os.path.commonpath([full, root]) == root else full
                    folder = os.path.basename(dirpath)
                    if low.endswith(('.mid', '.midi')):
                        if norm not in seen_midis:
                            seen_midis.add(norm)
                            try:
                                size = os.path.getsize(full)
                                mtime = os.path.getmtime(full)
                            except OSError:
                                size, mtime = 0, 0
                            midis.append({
                                'path': full,
                                'name': fn,
                                'song_guess': m2g.sanitize_filename(os.path.splitext(fn)[0].split('.')[0]),
                                'rel': rel,
                                'folder': folder,
                                'size': size,
                                'mtime': mtime,
                            })
                    elif ext in AUDIO_EXTS:
                        if norm not in seen_audios:
                            seen_audios.add(norm)
                            try:
                                size = os.path.getsize(full)
                                mtime = os.path.getmtime(full)
                            except OSError:
                                size, mtime = 0, 0
                            audios.append({
                                'path': full,
                                'name': fn,
                                'ext': ext,
                                'song_guess': m2g.sanitize_filename(os.path.splitext(fn)[0]),
                                'rel': rel,
                                'folder': folder,
                                'size': size,
                                'mtime': mtime,
                            })
                    elif low.endswith('.ps1') and fn.lower() != 'duet_sync.ps1':
                        if norm not in seen_scripts:
                            seen_scripts.add(norm)
                            inst = 'flute' if '笛子' in fn else ('uke' if '尤克里里' in fn else 'other')
                            if inst != 'other' or 'midi2game' in fn.lower():
                                try:
                                    mtime = os.path.getmtime(full)
                                except OSError:
                                    mtime = 0
                                scripts.append({
                                    'path': full,
                                    'name': fn,
                                    'rel': rel,
                                    'folder': folder,
                                    'instrument': inst,
                                    'mtime': mtime,
                                })

        midis.sort(key=lambda x: x['name'].lower())
        audios.sort(key=lambda x: x['name'].lower())
        scripts.sort(key=lambda x: (-x['mtime'], x['name'].lower()))
        return {'midis': midis, 'audios': audios, 'scripts': scripts}

    def save_uploaded_midi(self, filename, b64_data):
        """接收前端拖拽上传的 MIDI base64 内容并写入临时文件。"""
        raw = base64.b64decode(b64_data)
        safe_name = m2g.sanitize_filename(os.path.splitext(filename)[0]) or 'uploaded'
        tmp_dir = self._get_temp_dir()
        tmp_path = os.path.join(tmp_dir, f'{safe_name}_{uuid.uuid4().hex[:6]}.mid')
        with open(tmp_path, 'wb') as f:
            f.write(raw)
        self._temp_files.append(tmp_path)
        return tmp_path

    def save_uploaded_audio(self, filename, b64_data):
        """接收前端拖拽上传的纯音频 base64 内容并写入临时文件。"""
        raw = base64.b64decode(b64_data)
        stem, ext = os.path.splitext(filename or 'audio.mp3')
        ext = ext.lower() if ext.lower() in AUDIO_EXTS else '.mp3'
        safe_name = m2g.sanitize_filename(stem) or 'uploaded_audio'
        tmp_dir = self._get_temp_dir()
        tmp_path = os.path.join(tmp_dir, f'{safe_name}_{uuid.uuid4().hex[:6]}{ext}')
        with open(tmp_path, 'wb') as f:
            f.write(raw)
        self._temp_files.append(tmp_path)
        return tmp_path

    def extract_audio_and_analyze(self, audio_path, opts=None, display_name=None):
        """将纯音频提取为多轨临时 MIDI 并完成工坊结构分析。"""
        opts = opts or {}
        ap = os.path.abspath(audio_path)
        src_name = display_name or os.path.basename(ap)
        stem = m2g.sanitize_filename(os.path.splitext(src_name)[0]) or 'audio_extract'

        mode = str(opts.get('mode') or 'ai').strip().lower()
        sensitivity = str(opts.get('sensitivity') or 'standard').strip().lower()
        start_sec = _safe_float(opts.get('start_sec'), None)
        end_sec = _safe_float(opts.get('end_sec'), None)
        bpm_override = _safe_float(opts.get('bpm_override'), None)
        quantize = bool(opts.get('quantize', False))
        save_midi = bool(opts.get('save_midi', False))

        tmp_dir = self._get_temp_dir()
        out_mid = os.path.join(tmp_dir, f'{stem}_{mode}_{uuid.uuid4().hex[:6]}.mid')
        self._temp_files.append(out_mid)

        summ = convert_audio_to_midi(
            ap,
            out_mid,
            mode=mode,
            sensitivity=sensitivity,
            start_sec=start_sec,
            end_sec=end_sec,
            bpm_override=bpm_override,
            quantize=quantize,
        )

        saved_midi_path = ''
        if save_midi:
            src_dir = os.path.dirname(ap)
            if self._is_temp_path(src_dir):
                src_dir = os.path.join(self.workspace_dir, 'Music-Mid')
            os.makedirs(src_dir, exist_ok=True)
            mode_tag = {'ai': 'AI提取', 'dsp': 'DSP提取', 'both': 'AB双轨提取'}.get(summ['mode_used'], '提取')
            cand = os.path.join(src_dir, f'{stem}_{mode_tag}.mid')
            with open(out_mid, 'rb') as rf, open(cand, 'wb') as wf:
                wf.write(rf.read())
            saved_midi_path = cand

        mode_label = {'ai': 'AI扒谱', 'dsp': 'DSP纯旋律', 'both': 'A+B双轨'}.get(summ['mode_used'], summ['mode_used'])
        shown_name = f'{src_name} [{mode_label}]'
        analysis = self.analyze_midi(out_mid, display_name=shown_name)
        analysis['song_guess'] = stem
        analysis['audio_extract'] = {
            'source_audio_path': ap,
            'source_name': src_name,
            'mode_used': summ['mode_used'],
            'mode_label': mode_label,
            'sensitivity': sensitivity,
            'start_sec': start_sec,
            'end_sec': end_sec,
            'bpm': summ['bpm'],
            'quantize': quantize,
            'elapsed_sec': summ['elapsed_sec'],
            'tracks': summ['tracks'],
            'fallback_note': summ.get('fallback_note', ''),
            'saved_midi_path': saved_midi_path,
            'default_flute_track': '1',
            'default_uke_track': '2' if summ['mode_used'] in ('ai', 'both') else 'all',
        }
        return analysis

    def _load_midi(self, path, display_name=None):
        ap = os.path.abspath(path)
        if not os.path.isfile(ap):
            raise FileNotFoundError(f'找不到 MIDI 文件: {ap}')
        mtime = os.path.getmtime(ap)
        cached = self._cache.get(ap)
        if cached and cached['mtime'] == mtime:
            return cached
        info = m2g.read_midi_ex(ap)
        if not info['notes']:
            raise ValueError('未从 MIDI 文件中解析到任何有效音符（已自动忽略打击乐通道 9）。')
        entry = {
            'path': ap,
            'name': display_name or os.path.basename(ap),
            'mtime': mtime,
            'info': info,
        }
        self._cache[ap] = entry
        return entry

    def analyze_midi(self, path, display_name=None):
        """完整分析 MIDI：基础信息、轨道、折返评估、最佳借调建议、逐小节与 8 小节分段概览。"""
        entry = self._load_midi(path, display_name=display_name)
        info = entry['info']
        div, tempos, notes, tracks = info['div'], info['tempos'], info['notes'], info['tracks']
        bar_ticks = m2g.bar_ticks_of(div, info['time_sigs'])
        end_tick = max(n[1] for n in notes)
        total_sec = m2g.tick_to_ms(end_tick, div, tempos) / 1000.0
        total_bars = max(1, int((end_tick + bar_ticks - 1) // bar_ticks))
        bpm = 60_000_000.0 / tempos[0][1]
        _, ts_n, ts_d = info['time_sigs'][0]
        bar_sec = m2g.tick_to_ms(bar_ticks, div, tempos) / 1000.0

        tonic = m2g.detect_tonic(notes, key_sigs=info.get('key_sigs'))
        auto_track = m2g.detect_melody_track(tracks, len(notes), end_tick, notes=notes)
        auto_mono = None
        if auto_track is not None:
            for t in tracks:
                if t['index'] == auto_track:
                    auto_mono = t['mono_ratio']
                    break
        mel_notes = m2g.filter_notes(notes, track=auto_track) if auto_track is not None else notes

        tonic_segs = m2g.detect_tonic_segments(
            notes, div, tempos, bar_ticks, base_tonic=tonic,
            key_sigs=info.get('key_sigs'), time_sigs=info.get('time_sigs'),
        )
        active_segs = tonic_segs if len(tonic_segs) > 1 else None

        wrap_raw = m2g.measure_octave_wrap_rate(
            mel_notes, div, tempos, tonic,
            is_dedicated_track=(auto_track is not None),
            range_mode='wrap',
            track_mono_ratio=auto_mono,
            tonic_segments=active_segs,
        )

        short_cut = m2g.choose_preset_end_tick(mel_notes, div, tempos, bar_ticks, 0, end_tick, 42.0)
        short_slice_all = m2g.filter_notes(notes, start_tick=0, end_tick=short_cut)
        short_tonic = tonic
        if len(short_slice_all) >= 16:
            short_ks = [ks for ks in (info.get('key_sigs') or []) if 0 <= ks[0] < short_cut]
            short_tonic = m2g.detect_tonic(short_slice_all, key_sigs=short_ks or info.get('key_sigs'))
        short_mel_sel = m2g._extract_flute_melody_notes(
            m2g.filter_notes(mel_notes, start_tick=0, end_tick=short_cut),
            div, tempos, is_dedicated_track=(auto_track is not None), track_mono_ratio=auto_mono,
        )
        fit_short = m2g.find_best_flute_tonic(short_mel_sel, short_tonic, range_mode='wrap', allow_g_mode=False)

        full_mel_sel = m2g._extract_flute_melody_notes(
            mel_notes, div, tempos, is_dedicated_track=(auto_track is not None), track_mono_ratio=auto_mono,
        )
        fit_full = m2g.find_best_flute_tonic(full_mel_sel, tonic, range_mode='wrap', allow_g_mode=False)

        # 一次性预计算每小节信息，供可视化小节条直接点选
        all_flute_ev = m2g.arrange_flute_melody(
            mel_notes, div, tempos, tonic,
            is_dedicated_track=(auto_track is not None),
            range_mode='wrap',
            track_mono_ratio=auto_mono,
            tonic_segments=active_segs,
        )
        all_uke_ev = m2g.arrange_ukulele(
            notes, div, tempos, tonic, style='change',
            bar_ticks=bar_ticks, time_sigs=info.get('time_sigs'), tonic_segments=active_segs,
        )

        # 建立小节起始毫秒表，支持变速与变拍曲子准确归属小节
        if len(info.get('time_sigs') or []) > 1:
            grid_bars, _ = m2g.build_bar_grid(info['time_sigs'], div, 0, end_tick)
            total_bars = max(1, len(grid_bars))
            bar_bounds_ms = [m2g.tick_to_ms(b[0], div, tempos) for b in grid_bars]
            bar_bounds_ms.append(m2g.tick_to_ms(grid_bars[-1][1], div, tempos) if grid_bars else total_sec * 1000.0)
        else:
            bar_bounds_ms = [m2g.tick_to_ms(b * bar_ticks, div, tempos) for b in range(total_bars + 1)]
        bar_flute = [[] for _ in range(total_bars)]
        bar_uke = [[] for _ in range(total_bars)]

        def _find_bar_idx(ms_val):
            lo, hi = 0, total_bars - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if bar_bounds_ms[mid] <= ms_val + 1e-6:
                    lo = mid
                else:
                    hi = mid - 1
            return max(0, min(total_bars - 1, lo))

        for ms, k, _ in all_flute_ev:
            idx = _find_bar_idx(ms)
            bar_flute[idx].append(str(m2g.KEYS.index(k) + 1))

        for ms, k, _ in all_uke_ev:
            idx = _find_bar_idx(ms)
            ch_name = m2g.UKE[k][0]
            if not bar_uke[idx] or bar_uke[idx][-1] != ch_name:
                bar_uke[idx].append(ch_name)

        bars = []
        max_bar_notes = max((len(x) for x in bar_flute), default=1) or 1
        for b in range(total_bars):
            t0_s = bar_bounds_ms[b] / 1000.0
            t1_s = min(total_sec, bar_bounds_ms[b + 1] / 1000.0)
            bars.append({
                'bar': b + 1,
                'start_sec': round(t0_s, 2),
                'end_sec': round(t1_s, 2),
                'start_label': m2g.fmt_sec(t0_s),
                'end_label': m2g.fmt_sec(t1_s),
                'note_count': len(bar_flute[b]),
                'density': round(len(bar_flute[b]) / max_bar_notes, 3),
                'melody_preview': ' '.join(bar_flute[b][:10]) + ('…' if len(bar_flute[b]) > 10 else ''),
                'chords': bar_uke[b][:4],
            })

        sections = []
        for b0 in range(1, total_bars + 1, 8):
            b1 = min(total_bars, b0 + 7)
            sub_bars = bars[b0 - 1:b1]
            sec_notes = sum(x['note_count'] for x in sub_bars)
            sec_chords = []
            for x in sub_bars:
                for c in x['chords']:
                    if not sec_chords or sec_chords[-1] != c:
                        sec_chords.append(c)
            sections.append({
                'start_bar': b0,
                'end_bar': b1,
                'start_label': sub_bars[0]['start_label'],
                'end_label': sub_bars[-1]['end_label'],
                'note_count': sec_notes,
                'chords_preview': ' '.join(sec_chords[:8]),
            })

        short_bars_end = max(1, min(total_bars, int(round(short_cut / bar_ticks))))
        med_cut = m2g.choose_preset_end_tick(mel_notes, div, tempos, bar_ticks, 0, end_tick, 68.0)
        med_bars_end = max(1, min(total_bars, int(round(med_cut / bar_ticks))))

        tracks_out = []
        channels_all = set()
        accomp_candidates = [
            t for t in tracks
            if t['index'] != auto_track and t['count'] >= max(10, len(notes) * 0.08)
        ]
        accomp_hint_track = (
            min(accomp_candidates, key=lambda t: t['avg_pitch'])['index']
            if (len(tracks) >= 2 and accomp_candidates)
            else None
        )
        for t in tracks:
            channels_all.update(t['channels'])
            tracks_out.append({
                'index': t['index'],
                'name': t['name'] or f'Track {t["index"]}',
                'channels': t['channels'],
                'count': t['count'],
                'min_pitch_name': m2g.pitch_name(t['min_pitch']),
                'max_pitch_name': m2g.pitch_name(t['max_pitch']),
                'avg_pitch': round(t['avg_pitch'], 1),
                'mono_ratio': round(t['mono_ratio'] * 100, 1),
                'is_auto': (auto_track == t['index']),
                'is_accomp_hint': (accomp_hint_track == t['index']),
            })

        song_guess = m2g.sanitize_filename(os.path.splitext(entry['name'])[0].split('.')[0])
        default_out_dir = os.path.dirname(entry['path'])
        if self._is_temp_path(default_out_dir):
            default_out_dir = os.path.join(self.workspace_dir, 'Music-Mid')

        return {
            'path': entry['path'],
            'filename': entry['name'],
            'song_guess': song_guess,
            'default_out_dir': default_out_dir,
            'note_count': len(notes),
            'bpm': round(bpm, 1),
            'tempo_changes': len(tempos),
            'time_sig': f'{ts_n}/{ts_d}',
            'total_sec': round(total_sec, 2),
            'total_label': m2g.fmt_sec(total_sec),
            'total_bars': total_bars,
            'bar_sec': round(bar_sec, 2),
            'detected_tonic': m2g.NAMES[tonic],
            'modulations': [
                {'start_sec': round(s[0] / 1000.0, 2), 'tonic_name': m2g.NAMES[s[2]]}
                for s in tonic_segs
            ] if active_segs else [],
            'auto_track': auto_track,
            'channels': sorted(channels_all),
            'tracks': tracks_out,
            'wrap_raw': round(wrap_raw * 100, 1),
            'fit_short': {
                'improved': fit_short['improved'],
                'do_name': fit_short['do_name'],
                'do_deg': fit_short['do_deg'],
                'do_key': fit_short['do_key'],
                'tonic_name': m2g.NAMES[fit_short['tonic']],
                'orig_wrap_raw': round(fit_short['orig_wrap_raw'] * 100, 1),
                'wrap_eff': round(fit_short['wrap_eff'] * 100, 1),
                'acc': round(fit_short['acc'] * 100, 1),
            },
            'fit_full': {
                'improved': fit_full['improved'],
                'do_name': fit_full['do_name'],
                'do_deg': fit_full['do_deg'],
                'do_key': fit_full['do_key'],
                'tonic_name': m2g.NAMES[fit_full['tonic']],
                'orig_wrap_raw': round(fit_full['orig_wrap_raw'] * 100, 1),
                'wrap_eff': round(fit_full['wrap_eff'] * 100, 1),
                'acc': round(fit_full['acc'] * 100, 1),
            },
            'preset_hints': {
                'short_end_bar': short_bars_end,
                'short_sec': round(m2g.tick_to_ms(short_cut, div, tempos) / 1000.0, 1),
                'medium_end_bar': med_bars_end,
                'medium_sec': round(m2g.tick_to_ms(med_cut, div, tempos) / 1000.0, 1),
            },
            'bars': bars,
            'sections': sections,
        }

    def arrange(self, params):
        """
        执行完整的 midi2game.py 编排流水线，支持全部选项 + 逐音符手工微调覆盖 (flute_overrides)。
        返回前端可直接可视化、Web Audio 试听、直接演奏、推送给好友和导出的完整结构。
        """
        path = params.get('path')
        if not path:
            raise ValueError('请先选择或拖入一个 MIDI 文件。')
        entry = self._load_midi(path)
        info = entry['info']
        div, tempos, all_notes, tracks = info['div'], info['tempos'], info['notes'], info['tracks']
        bar_ticks = m2g.bar_ticks_of(div, info['time_sigs'])
        end_tick_all = max(n[1] for n in all_notes)
        total_sec_all = m2g.tick_to_ms(end_tick_all, div, tempos) / 1000.0
        total_bars = max(1, int((end_tick_all + bar_ticks - 1) // bar_ticks))

        inst = params.get('inst', 'all')
        if inst not in ('all', 'flute', 'uke'):
            inst = 'all'
        enable_flute = inst in ('all', 'flute')
        enable_uke = inst in ('all', 'uke')

        track_mode = params.get('track_mode', 'auto')  # 'auto' | 'all' | '<track_idx>'
        channel_raw = params.get('channel')
        channel = None if (channel_raw is None or channel_raw == '' or channel_raw == 'all') else int(channel_raw)

        uke_track_mode = params.get('uke_track_mode', 'all')  # 'all' | 'accompaniment' | '<track_idx>'
        if uke_track_mode in (None, ''):
            uke_track_mode = 'all'
        uke_channel_raw = params.get('uke_channel')
        uke_channel = None if (uke_channel_raw is None or uke_channel_raw == '' or uke_channel_raw == 'all') else int(uke_channel_raw)

        tonic_raw = (params.get('tonic') or '').strip()
        manual_tonic = bool(tonic_raw and tonic_raw.lower() != 'auto')
        tonic = m2g.parse_tonic(tonic_raw) if manual_tonic else m2g.detect_tonic(all_notes, key_sigs=info.get('key_sigs'))

        auto_fit = bool(params.get('auto_fit', False))
        auto_modulate = bool(params.get('auto_modulate', False))
        poly = bool(params.get('poly', False))
        max_poly = max(1, min(7, _safe_int(params.get('max_poly'), 4)))
        melody_gap = max(1, min(36, _safe_int(params.get('melody_gap'), 12)))
        range_mode = 'wrap'
        uke_style = params.get('uke_style', 'pop')
        if uke_style not in ('pop', 'change', 'half', 'beat'):
            uke_style = 'pop'
        duet_requested = bool(params.get('duet', False))
        effective_duet = bool(duet_requested and inst == 'all')

        # 播放参数
        min_press_ms = max(15.0, min(200.0, _safe_float(params.get('min_press_ms'), 35.0)))
        max_press_ms = max(min_press_ms, min(5000.0, _safe_float(params.get('max_press_ms'), 2000.0)))
        playback = {
            'speed': max(0.25, min(3.0, _safe_float(params.get('speed'), 1.0))),
            'countdown': max(0.5, min(30.0, _safe_float(params.get('countdown'), 3.0))),
            'min_press_ms': min_press_ms,
            'max_press_ms': max_press_ms,
            'use_note_len': bool(params.get('use_note_len', True)),
            'chord_stagger_ms': max(0.0, min(150.0, _safe_float(params.get('chord_stagger_ms'), 0.0))),
            'retrigger_gap_ms': max(5.0, min(150.0, _safe_float(params.get('retrigger_gap_ms'), 20.0))),
        }

        detected_auto_track = m2g.detect_melody_track(tracks, len(all_notes), end_tick_all, notes=all_notes)
        auto_track = None if track_mode == 'all' else detected_auto_track
        manual_track = None
        if track_mode not in ('auto', 'all', None, ''):
            manual_track = int(track_mode)

        # 片段裁剪
        slice_mode = params.get('slice_mode', 'preset')  # 'preset' | 'bars' | 'time'
        preset = params.get('preset', 'short')           # 'short' | 'medium' | 'full'
        slice_start = 0
        slice_end = end_tick_all
        slice_desc = '全曲'

        if slice_mode == 'bars':
            b0 = max(1, min(total_bars, _safe_int(params.get('bar_start'), 1)))
            b1 = max(b0, min(total_bars, _safe_int(params.get('bar_end'), total_bars)))
            slice_start = (b0 - 1) * bar_ticks
            slice_end = min(end_tick_all, b1 * bar_ticks)
            slice_desc = f'第 {b0}~{b1} 小节'
        elif slice_mode == 'time':
            st_raw = params.get('time_start')
            ed_raw = params.get('time_end')
            if st_raw not in (None, ''):
                slice_start = max(0, m2g.ms_to_tick(m2g.parse_time_sec(st_raw) * 1000.0, div, tempos))
            if ed_raw not in (None, ''):
                slice_end = min(end_tick_all, m2g.ms_to_tick(m2g.parse_time_sec(ed_raw) * 1000.0, div, tempos))
            if slice_end <= slice_start:
                slice_end = end_tick_all
            t0s = m2g.tick_to_ms(slice_start, div, tempos) / 1000.0
            t1s = m2g.tick_to_ms(slice_end, div, tempos) / 1000.0
            slice_desc = f'{m2g.fmt_sec(t0s)}~{m2g.fmt_sec(t1s)}'
        else:
            max_sec_custom = params.get('max_sec')
            max_sec = _safe_float(max_sec_custom, None) if max_sec_custom not in (None, '') else None
            if max_sec is None:
                if preset == 'short':
                    if total_sec_all > 45.0:
                        max_sec = 42.0
                        slice_desc = '精华短版'
                    else:
                        slice_desc = '全曲(本身较短)'
                elif preset == 'medium':
                    if total_sec_all > 72.0:
                        max_sec = 68.0
                        slice_desc = '主题+副歌中版'
                    else:
                        slice_desc = '全曲'
                else:
                    slice_desc = '全曲'
            if max_sec is not None and max_sec > 0:
                mel_ref = m2g.filter_notes(all_notes, track=auto_track) if auto_track is not None else all_notes
                slice_end = min(
                    slice_end,
                    m2g.choose_preset_end_tick(mel_ref, div, tempos, bar_ticks, slice_start, end_tick_all, max_sec),
                )
                if preset == 'full' or max_sec_custom not in (None, ''):
                    slice_desc = f'前 {m2g.fmt_sec(m2g.tick_to_ms(slice_end, div, tempos) / 1000.0)}'

        sliced_all = m2g.filter_notes(all_notes, start_tick=slice_start, end_tick=slice_end)
        if not sliced_all:
            raise ValueError('当前选定的小节/时间范围内没有任何音符，请调整片段区间。')

        chosen_track = manual_track if manual_track is not None else auto_track
        is_dedicated = (chosen_track is not None or channel is not None) and not poly
        flute_source = m2g.filter_notes(
            sliced_all,
            track=chosen_track if not poly else manual_track,
            channel=channel,
        )
        if not flute_source:
            flute_source = sliced_all
            is_dedicated = False

        track_mono_ratio = None
        if chosen_track is not None and channel is None:
            for t in tracks:
                if t['index'] == chosen_track:
                    track_mono_ratio = t['mono_ratio']
                    break

        # 片段重定调与转调分段跟踪
        if not manual_tonic and len(sliced_all) >= 16:
            sliced_ks = [ks for ks in (info.get('key_sigs') or []) if slice_start <= ks[0] < slice_end]
            tonic = m2g.detect_tonic(sliced_all, key_sigs=sliced_ks or info.get('key_sigs'))

        tonic_segments = None
        if not manual_tonic and auto_modulate and not poly:
            cand_segs = m2g.detect_tonic_segments(
                sliced_all, div, tempos, bar_ticks, base_tonic=tonic,
                key_sigs=info.get('key_sigs'), time_sigs=info.get('time_sigs'),
            )
            if len(cand_segs) > 1:
                tonic_segments = cand_segs

        # 自动借调评估与可选应用（未手动定调且未拆分转调段时始终评估当前实际片段，以便横幅与真实状态严格一致）
        orig_tonic = tonic
        fit_info = None
        borrow_applied = False
        if not manual_tonic and not poly and not tonic_segments and enable_flute:
            mel_sel = m2g._extract_flute_melody_notes(
                flute_source, div, tempos, is_dedicated_track=is_dedicated,
                melody_gap=melody_gap, track_mono_ratio=track_mono_ratio,
            )
            fit_info = m2g.find_best_flute_tonic(
                mel_sel,
                orig_tonic,
                range_mode=range_mode,
                allow_g_mode=(inst == 'flute'),
            )
            if auto_fit and fit_info['improved']:
                tonic = fit_info['tonic']
                borrow_applied = True

        # 生成笛子与尤克里里原始事件（严格跟随目标乐器开关）
        flute_events, flute_metas, uke_events = [], None, []
        if enable_flute:
            if poly:
                flute_events = m2g.arrange_flute(flute_source, div, tempos, tonic, max_poly=max_poly)
                flute_mode_desc = f'复调多音模式 (最多 {max_poly} 音)'
            else:
                flute_events, flute_metas = m2g.arrange_flute_melody(
                    flute_source,
                    div,
                    tempos,
                    tonic,
                    melody_gap=melody_gap,
                    is_dedicated_track=is_dedicated,
                    range_mode='wrap',
                    return_meta=True,
                    track_mono_ratio=track_mono_ratio,
                    tonic_segments=tonic_segments,
                )
                trk_label = (
                    f'指定 Track {manual_track}' if manual_track is not None
                    else (f'自动主旋律轨 Track {auto_track}' if auto_track is not None else '单轨高音提取')
                )
                flute_mode_desc = f'纯净主旋律 ({trk_label}, 原样折返)'
        else:
            flute_mode_desc = '未启用'

        uke_track_desc = '未启用'
        if enable_uke:
            uke_base = m2g.filter_notes(sliced_all, channel=uke_channel) if uke_channel is not None else sliced_all
            if uke_track_mode == 'all':
                uke_source = uke_base
                uke_track_desc = '全部轨道综合'
            elif uke_track_mode == 'accompaniment':
                exclude_trk = manual_track if manual_track is not None else detected_auto_track
                if exclude_trk is not None:
                    excl_notes = [n for n in uke_base if (n[4] if len(n) >= 5 else 0) != exclude_trk]
                    if excl_notes:
                        uke_source = excl_notes
                        uke_track_desc = f'仅伴奏轨（已排除 Track {exclude_trk}）'
                    else:
                        uke_source = uke_base
                        uke_track_desc = f'全部轨道（排除 Track {exclude_trk} 后无音符，已回退全轨）'
                else:
                    uke_source = uke_base
                    uke_track_desc = '全部轨道（未指定或未识别独立主旋律轨）'
            else:
                uke_manual_track = int(uke_track_mode)
                uke_source = m2g.filter_notes(uke_base, track=uke_manual_track)
                uke_track_desc = f'指定 Track {uke_manual_track}' if uke_source else f'Track {uke_manual_track}（当前片段无音符）'
            if uke_channel is not None:
                uke_track_desc += f' · 通道 {uke_channel}'
            if uke_source:
                uke_events = m2g.arrange_ukulele(
                    uke_source, div, tempos, tonic, style=uke_style,
                    bar_ticks=bar_ticks, time_sigs=info.get('time_sigs'), tonic_segments=tonic_segments,
                )

        # 合奏同步时间轴原点（仅双乐器模式生效）
        shared_t0 = None
        if effective_duet:
            starts = [ev[0][0] for ev in (flute_events, uke_events) if ev]
            if starts:
                shared_t0 = min(starts)

        flute_t0 = shared_t0 if shared_t0 is not None else (flute_events[0][0] if flute_events else 0.0)
        uke_t0 = shared_t0 if shared_t0 is not None else (uke_events[0][0] if uke_events else 0.0)

        bar_ms_approx = m2g.tick_to_ms(bar_ticks, div, tempos) or 2000.0
        slice_start_ms = m2g.tick_to_ms(slice_start, div, tempos)
        slice_end_ms = m2g.tick_to_ms(slice_end, div, tempos)
        start_bar_num = max(1, int(round(slice_start / bar_ticks)) + 1)

        # 统一应用前端笛子与尤克里里逐音覆盖及新增音符
        flute_res = _apply_track_edits(
            flute_events,
            flute_metas,
            flute_t0,
            params.get('flute_overrides') or {},
            params.get('flute_added') or [],
            is_flute=True,
            poly=poly,
            slice_start_ms=slice_start_ms,
            slice_end_ms=slice_end_ms,
            bar_ms_approx=bar_ms_approx,
            start_bar_num=start_bar_num,
            playback=playback,
        ) if enable_flute else _apply_track_edits(
            [], None, 0.0, {}, [],
            is_flute=True, poly=poly,
            slice_start_ms=slice_start_ms, slice_end_ms=slice_end_ms, bar_ms_approx=bar_ms_approx,
            start_bar_num=start_bar_num, playback=playback,
        )

        uke_res = _apply_track_edits(
            uke_events,
            None,
            uke_t0,
            params.get('uke_overrides') or {},
            params.get('uke_added') or [],
            is_flute=False,
            poly=False,
            slice_start_ms=slice_start_ms,
            slice_end_ms=slice_end_ms,
            bar_ms_approx=bar_ms_approx,
            start_bar_num=start_bar_num,
            playback=playback,
        ) if enable_uke else _apply_track_edits(
            [], None, 0.0, {}, [],
            is_flute=False, poly=False,
            slice_start_ms=slice_start_ms, slice_end_ms=slice_end_ms, bar_ms_approx=bar_ms_approx,
            start_bar_num=start_bar_num, playback=playback,
        )

        flute_items = flute_res['items']
        flute_active_items = flute_res['active_items']
        uke_items = uke_res['items']
        uke_active_items = uke_res['active_items']

        # 小节简谱 & 和弦对照表
        bar_flute_map = defaultdict(list)
        cur_t, cur_grp, cur_bar = -1e9, [], start_bar_num
        for item in flute_items:
            if item['skipped']:
                continue
            if abs(item['ms'] - cur_t) <= 12.0:
                cur_grp.append(str(item['deg']))
            else:
                if cur_grp:
                    bar_flute_map[cur_bar].append('+'.join(cur_grp) if len(cur_grp) > 1 else cur_grp[0])
                cur_t, cur_grp, cur_bar = item['ms'], [str(item['deg'])], item['bar']
        if cur_grp:
            bar_flute_map[cur_bar].append('+'.join(cur_grp) if len(cur_grp) > 1 else cur_grp[0])

        bar_uke_map = defaultdict(list)
        for item in uke_items:
            if item['skipped']:
                continue
            bar_uke_map[item['bar']].append(item['chord'])

        bar_preview = []
        for b in sorted(set(bar_flute_map) | set(bar_uke_map)):
            bar_preview.append({
                'bar': b,
                'flute': ' '.join(bar_flute_map[b]),
                'uke': ' '.join(bar_uke_map[b]),
            })

        song_name = m2g.sanitize_filename(
            params.get('song_name') or os.path.splitext(entry['name'])[0].split('.')[0]
        )
        suffix_clean = m2g.sanitize_filename(params.get('suffix') or '') if (params.get('suffix') or '').strip() else ''
        suffix_str = f'_{suffix_clean}' if suffix_clean else ''

        if tonic_segments:
            mod_chain = ' → '.join(m2g.NAMES[s[2]] for s in tonic_segments)
            key_summary = f'{m2g.NAMES[tonic]} 大调 · 自动跟随转调 ({mod_chain})'
        elif borrow_applied and fit_info:
            key_summary = (
                f"原曲 {m2g.NAMES[orig_tonic]} 大调 -> 自动借 {fit_info['do_name']} 大调指法 "
                f"(do={fit_info['do_deg']}/{fit_info['do_key']}, 键1={m2g.NAMES[tonic]})"
            )
        else:
            key_summary = f'{m2g.NAMES[tonic]} 大调 (do={m2g.NAMES[tonic]})'

        speed = playback['speed']
        flute_dur_ms = flute_res['dur_ms']
        uke_dur_ms = uke_res['dur_ms']
        total_dur_ms = max(flute_dur_ms, uke_dur_ms)

        # 生成可直接用于内存演奏或局域网推送的标准 ScorePayload
        duet_tag = ' [合奏同步]' if effective_duet else ''
        flute_score_payload = {
            'title': f'{song_name}{suffix_str} (笛子 1~7){duet_tag}',
            'song_name': song_name,
            'instrument': 'flute',
            'duet': effective_duet,
            'key_summary': key_summary,
            'slice_desc': slice_desc,
            'notes': flute_res['payload_notes'],
            'playback': flute_res['playback'],
        }
        uke_score_payload = {
            'title': f'{song_name}{suffix_str} (尤克里里 · {uke_style}){duet_tag}',
            'song_name': song_name,
            'instrument': 'uke',
            'duet': effective_duet,
            'key_summary': key_summary,
            'slice_desc': slice_desc,
            'notes': uke_res['payload_notes'],
            'playback': uke_res['playback'],
        }

        end_bar_num = max(start_bar_num, min(total_bars, int(round(slice_end / bar_ticks))))

        return {
            'summary': {
                'inst': inst,
                'song_name': song_name,
                'suffix': suffix_clean,
                'orig_tonic': m2g.NAMES[orig_tonic],
                'effective_tonic': m2g.NAMES[tonic],
                'key_summary': key_summary,
                'modulations': [
                    {'start_sec': round(s[0] / 1000.0, 2), 'tonic_name': m2g.NAMES[s[2]]}
                    for s in tonic_segments
                ] if tonic_segments else [],
                'borrowed': bool(borrow_applied),
                'borrow_info': {
                    'improved': bool(fit_info['improved']),
                    'applied': bool(borrow_applied),
                    'orig_tonic_name': m2g.NAMES[orig_tonic],
                    'tonic_name': m2g.NAMES[fit_info['tonic']],
                    'do_name': fit_info['do_name'],
                    'do_deg': fit_info['do_deg'],
                    'do_key': fit_info['do_key'],
                    'orig_wrap_raw': round(fit_info['orig_wrap_raw'] * 100, 1),
                    'wrap_eff': round(fit_info['wrap_eff'] * 100, 1),
                    'acc': round(fit_info['acc'] * 100, 1),
                } if fit_info else None,
                'slice_desc': slice_desc,
                'start_bar': start_bar_num,
                'end_bar': end_bar_num,
                'flute_mode_desc': flute_mode_desc,
                'uke_track_desc': uke_track_desc,
                'uke_style': uke_style,
                'duet': effective_duet,
                'duet_requested': duet_requested,
                'speed': speed,
                'total_sec': round(total_dur_ms / 1000.0 / speed, 2),
                'total_label': m2g.fmt_sec(total_dur_ms / 1000.0 / speed),
                'flute_lead_sec': round((flute_active_items[0]['ms'] / 1000.0 / speed), 2) if flute_active_items else 0.0,
                'uke_lead_sec': round((uke_active_items[0]['ms'] / 1000.0 / speed), 2) if uke_active_items else 0.0,
                'wrap_count': flute_res['wrap_count'],
                'adj_count': flute_res['adj_count'],
                'override_count': flute_res['edit_count'],
                'flute_override_count': flute_res['orig_override_count'],
                'flute_added_count': flute_res['added_count'],
                'uke_override_count': uke_res['orig_override_count'],
                'uke_added_count': uke_res['added_count'],
            },
            'playback': playback,
            'flute': {
                'events': flute_items,
                'count': len(flute_active_items),
                'total_raw': len(flute_items),
                'duration_ms': round(flute_dur_ms, 1),
                'origin_ms': round(flute_t0, 1),
                'score_payload': flute_score_payload,
            },
            'uke': {
                'events': uke_items,
                'count': len(uke_active_items),
                'total_raw': len(uke_items),
                'duration_ms': round(uke_dur_ms, 1),
                'origin_ms': round(uke_t0, 1),
                'score_payload': uke_score_payload,
            },
            'bar_preview': bar_preview,
            # 供导出复用
            '_export_ctx': {
                'shared_t0': shared_t0,
                'flute_t0': flute_t0,
                'uke_t0': uke_t0,
                'flute_playback': flute_res['playback'],
                'uke_playback': uke_res['playback'],
                'flute_raw': flute_res['active_raw'],
                'flute_metas': flute_res['active_metas'],
                'uke_raw': uke_res['active_raw'],
            },
        }

    def export_scripts(self, params, export_opts):
        """将当前编排结果（含手工微调与高级播放参数）导出为 .ps1 / .bat 文件。"""
        arranged = self.arrange(params)
        summary = arranged['summary']
        playback = arranged['playback']
        ctx = arranged['_export_ctx']

        inst = params.get('inst', 'all')
        song_name = m2g.sanitize_filename(export_opts.get('song_name') or summary['song_name'])
        suffix_clean = m2g.sanitize_filename(export_opts.get('suffix') or '') if (export_opts.get('suffix') or '').strip() else ''
        suffix_str = f'_{suffix_clean}' if suffix_clean else ''
        flat = bool(export_opts.get('flat', False))
        write_bat = not bool(export_opts.get('no_bat', False))

        out_base = (export_opts.get('out_dir') or '').strip()
        if not out_base:
            midi_dir = os.path.dirname(os.path.abspath(params['path']))
            if self._is_temp_path(midi_dir):
                midi_dir = os.path.join(self.workspace_dir, 'Music-Mid')
            out_base = midi_dir

        out_dir = os.path.abspath(out_base) if flat else os.path.join(os.path.abspath(out_base), song_name)
        os.makedirs(out_dir, exist_ok=True)

        duet_tag = ' [合奏同步]' if summary['duet'] else ''
        generated_files = []

        def _patch_ps1_params(ps1_path, pb):
            with open(ps1_path, 'r', encoding='utf-8-sig') as f:
                txt = f.read()
            cd_val = round(float(pb['countdown']), 2)
            cd_str = str(int(cd_val)) if abs(cd_val - int(cd_val)) < 1e-6 else f'{cd_val:g}'
            replacements = [
                (r'\$COUNTDOWN\s*=\s*[0-9.]+', f'$COUNTDOWN        = {cd_str}'),
                (r'\$MIN_PRESS_MS\s*=\s*[0-9.]+', f'$MIN_PRESS_MS     = {int(round(pb["min_press_ms"]))}'),
                (r'\$MAX_PRESS_MS\s*=\s*[0-9.]+', f'$MAX_PRESS_MS     = {int(round(pb["max_press_ms"]))}'),
                (r'\$USE_NOTE_LEN\s*=\s*\$(?:true|false)', f'$USE_NOTE_LEN     = {"$true" if pb["use_note_len"] else "$false"}'),
                (r'\$CHORD_STAGGER_MS\s*=\s*[0-9.]+', f'$CHORD_STAGGER_MS = {int(round(pb["chord_stagger_ms"]))}'),
                (r'\$RETRIGGER_GAP_MS\s*=\s*[0-9.]+', f'$RETRIGGER_GAP_MS = {int(round(pb["retrigger_gap_ms"]))}'),
            ]
            for pat, rep in replacements:
                txt = re.sub(pat, rep, txt, count=1)
            with open(ps1_path, 'w', encoding='utf-8-sig', newline='\r\n') as f:
                f.write(txt)

        if inst in ('all', 'flute') and ctx['flute_raw']:
            fname = f'{song_name}{suffix_str}_笛子'
            ps1_path = m2g.write_script(
                out_dir,
                fname,
                f'{song_name}{suffix_str} (笛子 1~7){duet_tag}',
                f'按键: A=1do S=2re D=3mi F=4fa J=5so K=6la L=7ti   {summary["key_summary"]}; 片段: {summary["slice_desc"]}; {summary["flute_mode_desc"]}{duet_tag}',
                ctx['flute_raw'],
                FLUTE_KEY_LABELS,
                speed=playback['speed'],
                write_bat=write_bat,
                origin_ms=ctx['flute_t0'],
                meta_list=ctx['flute_metas'],
            )
            _patch_ps1_params(ps1_path, ctx['flute_playback'])
            generated_files.append(ps1_path)
            if write_bat:
                generated_files.append(os.path.splitext(ps1_path)[0] + '.bat')

        if inst in ('all', 'uke') and ctx['uke_raw']:
            uname = f'{song_name}{suffix_str}_尤克里里'
            ps1_path = m2g.write_script(
                out_dir,
                uname,
                f'{song_name}{suffix_str} (尤克里里){duet_tag}',
                f'按键: A=C S=Dm D=Em F=F J=G K=Am L=G7   {summary["key_summary"]}; 片段: {summary["slice_desc"]}; 和弦轨道: {summary["uke_track_desc"]}; 扫弦风格: {summary["uke_style"]}{duet_tag}',
                ctx['uke_raw'],
                UKE_KEY_LABELS,
                speed=playback['speed'],
                write_bat=write_bat,
                origin_ms=ctx['uke_t0'],
            )
            _patch_ps1_params(ps1_path, ctx['uke_playback'])
            generated_files.append(ps1_path)
            if write_bat:
                generated_files.append(os.path.splitext(ps1_path)[0] + '.bat')

        if not generated_files:
            raise ValueError('没有可导出的乐谱事件（请检查所选乐器或片段范围）。')

        return {
            'out_dir': out_dir,
            'files': generated_files,
        }

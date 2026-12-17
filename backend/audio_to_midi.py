# -*- coding: utf-8 -*-
"""
星布谷地 · 乐坊 — 纯音频主旋律提取与多轨 MIDI 转换引擎

支持三种用户可选模式：
  - 'ai'   (方案 B): Spotify Basic Pitch ONNX (models/nmp.onnx)，同时产出「AI 主旋律」与「AI 完整和声」两轨
  - 'dsp'  (方案 A): 纯 NumPy 向量化 YIN 基频追踪 + 起音切分，产出干净的「DSP 主旋律」单音轨
  - 'both' (方案 A+B): 一次解码同时生成 3 条轨写入同一标准 .mid，供编排工坊直接切轨试听对比，
                       并用 DSP 显著音高轮廓辅助 AI 主旋律提取提纯。
"""
import math
import os
import shutil
import struct
import subprocess
import sys
import time

import numpy as np

from backend.logger import get_logger

_log = get_logger('audio2midi')

AUDIO_EXTS = {'.mp3', '.wav', '.flac', '.ogg', '.m4a', '.aac', '.wma', '.opus'}

# Basic Pitch 官方采样率与窗口参数（与 models/nmp.onnx 张量完全对齐）
BP_SR = 22050
BP_FFT_HOP = 256
BP_WINDOW_SAMPLES = 43844
BP_WINDOW_FRAMES = 172
BP_FPS = BP_SR / BP_FFT_HOP  # 86.1328125 fps (~11.61ms/frame)
BP_TRIM_FRAMES = 16
BP_HOP_FRAMES = BP_WINDOW_FRAMES - 2 * BP_TRIM_FRAMES  # 140 帧整步进，零累积漂移
BP_HOP_SAMPLES = BP_HOP_FRAMES * BP_FFT_HOP            # 35840 样本
BP_PAD_SAMPLES = BP_TRIM_FRAMES * BP_FFT_HOP           # 4096 样本
BP_MIDI_OFFSET = 21                                    # bin 0 = A0 (MIDI 21) .. bin 87 = C8 (MIDI 108)

SENSITIVITY_PRESETS = {
    'clean': {
        'label': '防碎音',
        'bp_onset': 0.58,
        'bp_frame': 0.34,
        'bp_min_frames': 9,      # ~104ms
        'bp_min_retrigger': 11,  # ~128ms 同音去重窗
        'lead_min_ioi_ms': 125.0,
        'dsp_yin_thresh': 0.14,
        'dsp_min_ms': 115.0,
        'dsp_rel_db': -20.0,
    },
    'standard': {
        'label': '标准',
        'bp_onset': 0.50,
        'bp_frame': 0.28,
        'bp_min_frames': 7,      # ~81ms
        'bp_min_retrigger': 9,   # ~104ms 同音去重窗
        'lead_min_ioi_ms': 105.0,
        'dsp_yin_thresh': 0.18,
        'dsp_min_ms': 85.0,
        'dsp_rel_db': -22.0,
    },
    'fine': {
        'label': '精细',
        'bp_onset': 0.40,
        'bp_frame': 0.22,
        'bp_min_frames': 5,      # ~58ms
        'bp_min_retrigger': 7,   # ~81ms 同音去重窗
        'lead_min_ioi_ms': 82.0,
        'dsp_yin_thresh': 0.22,
        'dsp_min_ms': 60.0,
        'dsp_rel_db': -25.0,
    },
}

_ORT_SESSION_CACHE = {}


def _resource_root():
    if getattr(sys, 'frozen', False):
        return getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_ffmpeg():
    """查找本机 ffmpeg 可执行文件。"""
    found = shutil.which('ffmpeg')
    if found and os.path.isfile(found):
        return found
    root = _resource_root()
    candidates = [
        os.path.join(root, 'ffmpeg.exe'),
        os.path.join(root, 'bin', 'ffmpeg.exe'),
        r'C:\ffmpeg\bin\ffmpeg.exe',
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def find_ffprobe():
    found = shutil.which('ffprobe')
    if found and os.path.isfile(found):
        return found
    ff = find_ffmpeg()
    if ff:
        cand = os.path.join(os.path.dirname(ff), 'ffprobe.exe' if os.name == 'nt' else 'ffprobe')
        if os.path.isfile(cand):
            return cand
    return None


def find_basic_pitch_model():
    root = _resource_root()
    candidates = [
        os.path.join(root, 'models', 'nmp.onnx'),
        os.path.join(os.getcwd(), 'models', 'nmp.onnx'),
    ]
    for p in candidates:
        if os.path.isfile(p) and os.path.getsize(p) > 50000:
            return p
    return None


def get_audio_capabilities():
    """检测本机纯音频转 MIDI 可用引擎（供前端弹窗显示状态与可用选项）。"""
    ff = find_ffmpeg()
    model_path = find_basic_pitch_model()
    ort_ok = False
    ort_err = ''
    try:
        import onnxruntime  # noqa: F401
        ort_ok = True
    except Exception as e:
        ort_err = str(e)

    return {
        'ffmpeg_ok': bool(ff),
        'ffmpeg_path': ff or '',
        'dsp_ok': bool(ff),
        'ai_ok': bool(ff and ort_ok and model_path),
        'model_path': model_path or '',
        'onnxruntime_ok': ort_ok,
        'error': '' if ff else '未找到 ffmpeg，无法解码纯音频文件。',
        'ai_note': '' if (ort_ok and model_path) else (ort_err or '未找到 models/nmp.onnx 模型文件，仅可使用方案 A（DSP）。'),
    }


def _subprocess_kwargs():
    kw = {}
    if os.name == 'nt':
        # 防止 pythonw.exe 下弹出黑色命令行闪烁窗口
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        kw['startupinfo'] = si
        kw['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return kw


def probe_audio_info(path):
    """快速探测音频时长与格式信息。"""
    ap = os.path.abspath(path)
    if not os.path.isfile(ap):
        raise FileNotFoundError(f'找不到音频文件: {ap}')
    fp = find_ffprobe()
    duration = 0.0
    sr = 0
    channels = 0
    if fp:
        try:
            cmd = [
                fp, '-v', 'error',
                '-show_entries', 'format=duration:stream=sample_rate,channels',
                '-of', 'default=noprint_wrappers=1',
                ap,
            ]
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=10, **_subprocess_kwargs()).decode('utf-8', errors='replace')
            for line in out.splitlines():
                if '=' not in line:
                    continue
                k, v = line.split('=', 1)
                k = k.strip()
                v = v.strip()
                if k == 'duration' and v != 'N/A':
                    try:
                        duration = max(duration, float(v))
                    except ValueError:
                        pass
                elif k == 'sample_rate' and not sr:
                    try:
                        sr = int(v)
                    except ValueError:
                        pass
                elif k == 'channels' and not channels:
                    try:
                        channels = int(v)
                    except ValueError:
                        pass
        except Exception as e:
            _log.warning('ffprobe 探测失败 (%s): %s', ap, e)

    return {
        'path': ap,
        'name': os.path.basename(ap),
        'ext': os.path.splitext(ap)[1].lower(),
        'size_kb': round(os.path.getsize(ap) / 1024.0, 1),
        'duration_sec': round(duration, 2),
        'sample_rate': sr,
        'channels': channels,
    }


def decode_audio_mono(path, sr=BP_SR, start_sec=None, end_sec=None):
    """使用 ffmpeg 将任意音频解码为单声道 float32 numpy 数组 ([-1, 1])。"""
    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError('未找到 ffmpeg，请确认已安装 ffmpeg 并配置 PATH。')
    ap = os.path.abspath(path)
    if not os.path.isfile(ap):
        raise FileNotFoundError(f'找不到音频文件: {ap}')

    cmd = [ff, '-v', 'error']
    if start_sec is not None and float(start_sec) > 0.0:
        cmd += ['-ss', f'{float(start_sec):.3f}']
    if end_sec is not None and float(end_sec) > 0.0:
        if start_sec is not None and float(start_sec) > 0.0:
            dur = float(end_sec) - float(start_sec)
            if dur <= 0.1:
                raise ValueError('结束时间必须大于开始时间。')
            cmd += ['-t', f'{dur:.3f}']
        else:
            cmd += ['-to', f'{float(end_sec):.3f}']
    cmd += [
        '-i', ap,
        '-vn',
        '-af', 'highpass=f=60',
        '-ac', '1',
        '-ar', str(sr),
        '-f', 'f32le',
        '-',
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, **_subprocess_kwargs())
    if proc.returncode != 0:
        err = proc.stderr.decode('utf-8', errors='replace').strip()
        raise RuntimeError(f'ffmpeg 解码失败: {err or proc.returncode}')

    raw = proc.stdout
    n_floats = len(raw) // 4
    if n_floats < sr // 4:
        raise ValueError('音频内容过短（不足 0.25 秒），无法提取旋律。')

    audio = np.frombuffer(raw[:n_floats * 4], dtype='<f4').copy()
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-5:
        raise ValueError('音频几乎为静音，未能检测到有效音符。')
    if peak > 0.98 or peak < 0.25:
        audio *= (0.90 / peak)
    return audio


# ==========================================================================
# 通用节拍 / BPM 估测（纯 NumPy 频谱通量自相关）
# ==========================================================================

def _compute_onset_envelope(audio, sr=BP_SR, n_fft=1024, hop=BP_FFT_HOP):
    if len(audio) < n_fft:
        return np.zeros(1, dtype=np.float32)
    n_frames = 1 + (len(audio) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + (np.arange(n_frames) * hop)[:, None]
    win = np.hanning(n_fft).astype(np.float32)
    frames = audio[idx] * win[None, :]
    mag = np.abs(np.fft.rfft(frames, axis=1))
    log_mag = np.log1p(10.0 * mag)
    diff = np.maximum(0.0, np.diff(log_mag, axis=0, prepend=log_mag[:1]))
    env = diff.mean(axis=1).astype(np.float32)
    # 减去局部滑动均值，突出真正的节奏重音起音
    if len(env) > 15:
        kernel = np.ones(15, dtype=np.float32) / 15.0
        local_mean = np.convolve(env, kernel, mode='same')
        env = np.maximum(0.0, env - local_mean)
    mx = float(env.max())
    if mx > 1e-6:
        env /= mx
    return env


def estimate_bpm(audio, sr=BP_SR):
    """基于频谱通量自相关估测乐曲 BPM（68~176 范围，带常见流行速度先验）。"""
    dur = len(audio) / float(sr)
    if dur < 4.0:
        return 120.0
    env = _compute_onset_envelope(audio, sr=sr)
    fps = sr / float(BP_FFT_HOP)
    env = env - float(env.mean())
    n = len(env)
    fft_n = 1 << int(math.ceil(math.log2(max(2, 2 * n))))
    spec = np.fft.rfft(env, n=fft_n)
    ac = np.fft.irfft(spec * np.conj(spec), n=fft_n)[:n]
    if ac[0] <= 1e-9:
        return 120.0
    ac = ac / ac[0]

    min_lag = max(1, int(round(fps * 60.0 / 176.0)))
    max_lag = min(n - 1, int(round(fps * 60.0 / 68.0)))
    if max_lag <= min_lag + 2:
        return 120.0

    lags = np.arange(min_lag, max_lag + 1, dtype=np.float32)
    bpms = 60.0 * fps / lags
    # 高斯先验偏好 116 BPM 附近，避免倍速/半速误判
    prior = np.exp(-0.5 * ((np.log2(bpms / 116.0)) / 0.48) ** 2)
    # 同时考虑 2 倍拍（小节强弱拍）强化真实拍点
    scores = np.zeros_like(lags)
    for i, lag in enumerate(range(min_lag, max_lag + 1)):
        sc = float(ac[lag])
        if 2 * lag < n:
            sc += 0.45 * float(ac[2 * lag])
        if lag // 2 >= 1:
            sc += 0.2 * float(ac[lag // 2])
        scores[i] = sc * float(prior[i])

    best_i = int(np.argmax(scores))
    if scores[best_i] < 0.05:
        return 120.0
    best_lag = min_lag + best_i
    # 抛物线插值精化 lag
    if 0 < best_i < len(scores) - 1:
        y0, y1, y2 = scores[best_i - 1], scores[best_i], scores[best_i + 1]
        denom = (y0 - 2 * y1 + y2)
        if abs(denom) > 1e-9:
            delta = 0.5 * (y0 - y2) / denom
            if abs(delta) < 1.0:
                best_lag = best_lag + float(delta)
    bpm = 60.0 * fps / best_lag
    bpm = max(68.0, min(176.0, bpm))
    return float(round(bpm))


# ==========================================================================
# 方案 A：纯 NumPy 向量化 YIN 基频追踪 + 起音切分
# ==========================================================================

def _yin_pitch_track(audio, sr=BP_SR, frame_len=2048, hop=BP_FFT_HOP, fmin=110.0, fmax=1800.0, yin_thresh=0.18, energy_db=-38.0):
    """FFT 加速 YIN 基频追踪，返回 (midi_curve, confidence, rms_curve)。"""
    n_samples = len(audio)
    if n_samples < frame_len:
        pad = np.zeros(frame_len - n_samples, dtype=np.float32)
        audio = np.concatenate([audio, pad])
        n_samples = len(audio)

    n_frames = 1 + (n_samples - frame_len) // hop
    half = frame_len // 2
    tau_min = max(2, int(sr / fmax))
    tau_max = min(half - 2, int(sr / fmin))

    midi_curve = np.zeros(n_frames, dtype=np.float32)
    conf_curve = np.zeros(n_frames, dtype=np.float32)
    rms_curve = np.zeros(n_frames, dtype=np.float32)

    energy_lin = 10.0 ** (energy_db / 20.0)
    batch_size = 256
    fft_n = 1 << int(math.ceil(math.log2(frame_len + half)))
    taus = np.arange(1, tau_max + 1, dtype=np.float32)

    for b0 in range(0, n_frames, batch_size):
        b1 = min(n_frames, b0 + batch_size)
        B = b1 - b0
        starts = np.arange(b0, b1) * hop
        idx = starts[:, None] + np.arange(frame_len)[None, :]
        x = audio[idx].astype(np.float32)
        x -= x.mean(axis=1, keepdims=True)

        rms = np.sqrt(np.mean(x[:, :half] ** 2, axis=1))
        rms_curve[b0:b1] = rms

        # 差分函数 d(tau) = E0 + E(tau) - 2 * xcorr(tau)
        sq = x * x
        csum = np.concatenate([np.zeros((B, 1), dtype=np.float32), np.cumsum(sq, axis=1)], axis=1)
        e0 = csum[:, half:half + 1]  # [B, 1]
        e_tau = csum[:, half + 1:half + tau_max + 1] - csum[:, 1:tau_max + 1]  # [B, tau_max]

        fx = np.fft.rfft(x, n=fft_n, axis=1)
        fx0 = np.fft.rfft(x[:, :half], n=fft_n, axis=1)
        # 相关 sum_{j=0}^{half-1} x[j] * x[j + tau]
        ac = np.fft.irfft(fx * np.conj(fx0), n=fft_n, axis=1)[:, 1:tau_max + 1]

        d = np.maximum(0.0, e0 + e_tau - 2.0 * ac)
        running = np.cumsum(d, axis=1)
        cmnd = d * taus[None, :] / np.maximum(running, 1e-9)

        for i in range(B):
            if rms[i] < energy_lin:
                continue
            sub = cmnd[i, tau_min - 1:tau_max]
            # 找第一个低于阈值的局部极小值
            below = np.where(sub < yin_thresh)[0]
            if len(below) > 0:
                k = int(below[0])
                while k + 1 < len(sub) and sub[k + 1] < sub[k]:
                    k += 1
            else:
                k = int(np.argmin(sub))
                if sub[k] > min(0.32, yin_thresh + 0.10):
                    continue

            val = float(sub[k])
            tau_f = float(tau_min + k)
            # 抛物线插值精化基频周期
            if 0 < k < len(sub) - 1:
                y0, y1, y2 = float(sub[k - 1]), float(sub[k]), float(sub[k + 1])
                denom = y0 - 2.0 * y1 + y2
                if abs(denom) > 1e-9:
                    delta = 0.5 * (y0 - y2) / denom
                    if abs(delta) < 1.0:
                        tau_f += delta

            freq = sr / max(tau_f, 1.0)
            if fmin <= freq <= fmax:
                midi_val = 69.0 + 12.0 * math.log2(freq / 440.0)
                midi_curve[b0 + i] = midi_val
                conf_curve[b0 + i] = max(0.0, min(1.0, 1.0 - val))

    return midi_curve, conf_curve, rms_curve


def _median_smooth_nonzero(arr, radius=2):
    out = arr.copy()
    n = len(arr)
    for i in range(n):
        if arr[i] <= 0:
            continue
        seg = arr[max(0, i - radius):min(n, i + radius + 1)]
        nz = seg[seg > 0]
        if len(nz) >= 2:
            out[i] = float(np.median(nz))
        elif len(nz) == 1:
            out[i] = 0.0  # 孤立单帧毛刺
    return out


def extract_dsp_melody(audio, sr=BP_SR, sensitivity='standard'):
    """方案 A：纯 NumPy YIN 基频追踪 + 局部自适应能量门限 + 孤立低音毛刺过滤。"""
    cfg = SENSITIVITY_PRESETS.get(sensitivity, SENSITIVITY_PRESETS['standard'])
    fps = sr / float(BP_FFT_HOP)
    # 底层 YIN 使用宽松底噪门限 (-52 dB)，避免大动态曲目轻柔前奏被整段当静音裁掉
    midi_raw, conf, rms = _yin_pitch_track(
        audio,
        sr=sr,
        yin_thresh=cfg['dsp_yin_thresh'],
        energy_db=-52.0,
    )
    n_frames = len(midi_raw)
    if n_frames == 0:
        return [], midi_raw, conf

    # 按局部 6 秒滑动窗口的 90 分位响度自适应设门限，兼顾轻柔前奏与高潮段落
    blk = max(1, int(round(0.5 * fps)))
    n_blk = max(1, int(math.ceil(n_frames / float(blk))))
    blk_p90 = np.array(
        [float(np.percentile(rms[b * blk:min(n_frames, (b + 1) * blk)], 90)) for b in range(n_blk)],
        dtype=np.float32,
    )
    local_ref = np.zeros(n_frames, dtype=np.float32)
    win_b = 6  # ±3 秒
    for b in range(n_blk):
        ref = float(np.max(blk_p90[max(0, b - win_b):min(n_blk, b + win_b + 1)]))
        local_ref[b * blk:min(n_frames, (b + 1) * blk)] = ref

    global_floor = 10.0 ** (-48.0 / 20.0)
    rel_ratio = 10.0 ** (cfg.get('dsp_rel_db', -22.0) / 20.0)
    gate = np.maximum(global_floor, local_ref * rel_ratio)
    midi_gated = np.where(rms >= gate, midi_raw, 0.0)

    midi_sm = _median_smooth_nonzero(midi_gated, radius=2)
    onset_env = _compute_onset_envelope(audio, sr=sr)
    if len(onset_env) < n_frames:
        onset_env = np.pad(onset_env, (0, n_frames - len(onset_env)))
    else:
        onset_env = onset_env[:n_frames]

    pitch_int = np.where(midi_sm > 0, np.rint(midi_sm), 0).astype(np.int32)
    # 填补 1~2 帧瞬时掉音空洞
    for i in range(1, n_frames - 2):
        if pitch_int[i] == 0 and pitch_int[i - 1] > 0:
            if pitch_int[i + 1] == pitch_int[i - 1]:
                pitch_int[i] = pitch_int[i - 1]
            elif pitch_int[i + 1] == 0 and pitch_int[i + 2] == pitch_int[i - 1]:
                pitch_int[i] = pitch_int[i - 1]
                pitch_int[i + 1] = pitch_int[i - 1]

    # 检测清晰的重击起音（用于切分同音连奏）
    onset_peaks = set()
    for i in range(2, n_frames - 2):
        if onset_env[i] >= 0.34 and onset_env[i] >= onset_env[i - 1] and onset_env[i] >= onset_env[i + 1]:
            onset_peaks.add(i)

    min_frames = max(3, int(round((cfg['dsp_min_ms'] / 1000.0) * fps)))
    notes = []
    cur_p = 0
    cur_st = 0

    def _flush(st, ed, p):
        if p <= 0 or (ed - st) < min_frames:
            return
        t0 = st / fps
        t1 = ed / fps
        seg_rms = float(np.mean(rms[st:ed]))
        seg_conf = float(np.mean(conf[st:ed]))
        vel = int(max(48, min(118, round(55 + 75 * min(1.0, seg_rms * 3.5) * (0.6 + 0.4 * seg_conf)))))
        notes.append((t0, t1, int(p), vel, float(seg_conf)))

    for i in range(n_frames):
        p = int(pitch_int[i])
        if p != cur_p:
            _flush(cur_st, i, cur_p)
            cur_p = p
            cur_st = i
        elif cur_p > 0 and i in onset_peaks and (i - cur_st) >= min_frames:
            _flush(cur_st, i, cur_p)
            cur_st = i
    _flush(cur_st, n_frames, cur_p)

    # 剔除多音干扰下 YIN 偶发的短促低八度/差音下跳毛刺 (<240ms 且低于局部中位音高 >=14 半音)
    if len(notes) >= 5:
        ts = np.array([x[0] for x in notes], dtype=np.float64)
        ps = np.array([x[2] for x in notes], dtype=np.float64)
        cleaned = []
        for n in notes:
            dur = n[1] - n[0]
            mask = np.abs(ts - n[0]) <= 2.2
            med_p = float(np.median(ps[mask]))
            if dur < 0.24 and n[2] < med_p - 14:
                continue
            cleaned.append(n)
        notes = cleaned

    return notes, midi_sm, conf


# ==========================================================================
# 方案 B：Spotify Basic Pitch ONNX 推理 + 多音解码 + 主旋律提纯
# ==========================================================================

def _get_ort_session(model_path):
    ap = os.path.abspath(model_path)
    if ap in _ORT_SESSION_CACHE:
        return _ORT_SESSION_CACHE[ap]
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    sess = ort.InferenceSession(ap, sess_options=opts, providers=['CPUExecutionProvider'])
    # 自动识别输入与三个输出张量 (contour=264, note=88, onset=88)
    inp_name = sess.get_inputs()[0].name
    out_names = [o.name for o in sess.get_outputs()]
    out_shapes = [o.shape for o in sess.get_outputs()]
    idx_contour = None
    idx_88 = []
    for idx, shp in enumerate(out_shapes):
        last_d = shp[-1] if shp else None
        if last_d == 264:
            idx_contour = idx
        elif last_d == 88:
            idx_88.append(idx)
    # 实测 StatefulPartitionedCall:2 为 onset, StatefulPartitionedCall:1 为 note
    idx_onset = idx_88[0]
    idx_note = idx_88[1]
    for idx in idx_88:
        nm = out_names[idx]
        if nm.endswith(':2') or 'onset' in nm.lower():
            idx_onset = idx
        elif nm.endswith(':1') or 'note' in nm.lower():
            idx_note = idx

    meta = {
        'sess': sess,
        'inp_name': inp_name,
        'idx_note': idx_note,
        'idx_onset': idx_onset,
        'idx_contour': idx_contour,
    }
    _ORT_SESSION_CACHE[ap] = meta
    return meta


def _run_basic_pitch_inference(audio, model_path):
    """以精确整帧滑窗运行 Basic Pitch ONNX，返回 (notes_prob[T,88], onsets_prob[T,88])。"""
    meta = _get_ort_session(model_path)
    sess = meta['sess']
    inp_name = meta['inp_name']

    orig_len = len(audio)
    total_frames = int(math.ceil(orig_len / float(BP_FFT_HOP)))

    # 左侧补 16 帧静音，使每个滑窗中心 [16:156] 严格零偏移对齐 t=0.000s
    padded = np.concatenate([np.zeros(BP_PAD_SAMPLES, dtype=np.float32), audio.astype(np.float32)])
    n_windows = max(1, int(math.ceil(total_frames / float(BP_HOP_FRAMES))))
    needed_len = (n_windows - 1) * BP_HOP_SAMPLES + BP_WINDOW_SAMPLES
    if len(padded) < needed_len:
        padded = np.concatenate([padded, np.zeros(needed_len - len(padded), dtype=np.float32)])

    windows = np.zeros((n_windows, BP_WINDOW_SAMPLES, 1), dtype=np.float32)
    for w in range(n_windows):
        s0 = w * BP_HOP_SAMPLES
        windows[w, :, 0] = padded[s0:s0 + BP_WINDOW_SAMPLES]

    note_chunks = []
    onset_chunks = []
    batch_size = 8
    for b0 in range(0, n_windows, batch_size):
        batch = windows[b0:b0 + batch_size]
        outs = sess.run(None, {inp_name: batch})
        n_out = outs[meta['idx_note']][:, BP_TRIM_FRAMES:BP_TRIM_FRAMES + BP_HOP_FRAMES, :]
        o_out = outs[meta['idx_onset']][:, BP_TRIM_FRAMES:BP_TRIM_FRAMES + BP_HOP_FRAMES, :]
        note_chunks.append(n_out.reshape(-1, 88))
        onset_chunks.append(o_out.reshape(-1, 88))

    notes_prob = np.concatenate(note_chunks, axis=0)[:total_frames]
    onsets_prob = np.concatenate(onset_chunks, axis=0)[:total_frames]
    return notes_prob, onsets_prob


def _decode_basic_pitch_notes(
    notes_prob,
    onsets_prob,
    onset_thresh=0.50,
    frame_thresh=0.28,
    min_note_frames=7,
    min_retrigger_frames=9,
):
    """
    高净度 Spotify Basic Pitch 解码：
      1. 严格依赖模型真实 onsets_prob 峰值（摒弃 note_diff 伪起音，彻底消除延音踏板误连击）；
      2. 逐音高时间非极大值抑制 (NMS)，杜绝同音 40~90ms 内连发碎音；
      3. 双阈值滞回延音追踪 (attack >= frame_thresh, tail >= tail_thresh)，自然保留钢琴/人声真实时值；
      4. 高音区 (>=C6) 快速衰减钢琴音短起音保护，防止清脆高音旋律漏音；
      5. 极保守的无起音补捞 (peak >= 0.72 且持续 >= 140ms)，杜绝踏板余振幽灵音。
    返回列表元素为 7 元组: (t0, t1, midi_pitch, vel, conf, onset_p, has_onset)
    """
    n_frames, n_bins = notes_prob.shape
    if n_frames < 4:
        return []

    tail_thresh = max(0.14, frame_thresh * 0.58)
    remaining = notes_prob.copy()
    raw_notes = []

    # 1. 仅在真实 onsets_prob 上找局部极大值（支持两帧平顶峰）
    peak_mask = np.zeros_like(onsets_prob, dtype=bool)
    peak_mask[1:-1] = (
        (onsets_prob[1:-1] >= onset_thresh)
        & (
            ((onsets_prob[1:-1] >= onsets_prob[:-2]) & (onsets_prob[1:-1] > onsets_prob[2:]))
            | ((onsets_prob[1:-1] > onsets_prob[:-2]) & (onsets_prob[1:-1] >= onsets_prob[2:]))
        )
    )

    # 2. 同音高 NMS 去重（按起音强度优先，屏蔽 min_retrigger_frames 内的弱重触发）
    kept_peaks = []
    for f_idx in range(n_bins):
        ts = np.where(peak_mask[:, f_idx])[0]
        if len(ts) == 0:
            continue
        order_f = ts[np.argsort(-onsets_prob[ts, f_idx])]
        selected_t = []
        for t in order_f:
            ti = int(t)
            if any(abs(ti - prev_t) < min_retrigger_frames for prev_t in selected_t):
                continue
            selected_t.append(ti)
        for ti in selected_t:
            kept_peaks.append((ti, f_idx))

    # 按时间倒序剥离（与官方 Basic Pitch 一致，确保后音精准截断前一个同音）
    kept_peaks.sort(key=lambda x: -x[0])

    energy_tol = 3  # ~35ms，包容轻微颤音/短时能量波动
    for t_start, f_idx in kept_peaks:
        if t_start >= n_frames - 1:
            continue
        onset_p = float(onsets_prob[t_start, f_idx])
        midi_pitch = f_idx + BP_MIDI_OFFSET

        look_hi = min(n_frames, t_start + 4)
        local_n = remaining[t_start:look_hi, f_idx]
        if len(local_n) == 0:
            continue

        # 钢琴 C6 以上高音琴弦衰减快，强起音适当放宽首帧门槛与最短帧数
        is_bright_high = (midi_pitch >= 84 and onset_p >= 0.72)
        req_attack = max(0.22, frame_thresh - 0.05) if is_bright_high else frame_thresh
        if float(local_n.max()) < req_attack:
            continue

        start_off = int(np.argmax(local_n >= req_attack))
        i = t_start + start_off
        dip = 0
        core_end = i
        while i < n_frames and dip <= energy_tol:
            if remaining[i, f_idx] >= req_attack:
                dip = 0
                core_end = i + 1
            elif remaining[i, f_idx] >= tail_thresh:
                dip = 0
            else:
                dip += 1
            i += 1
        t_end = i - dip
        eff_min = max(4, min_note_frames - 2) if is_bright_high else min_note_frames
        if t_end - t_start < eff_min:
            continue

        peak_n = float(np.max(notes_prob[t_start:t_end, f_idx]))
        if peak_n < max(req_attack + 0.03, 0.28):
            continue
        amp = float(np.mean(notes_prob[t_start:max(t_start + 1, core_end), f_idx]))

        remaining[t_start:t_end, f_idx] = 0.0
        if f_idx > 0:
            remaining[t_start:t_end, f_idx - 1] *= 0.40
        if f_idx + 1 < n_bins:
            remaining[t_start:t_end, f_idx + 1] *= 0.40

        conf = float(0.45 * onset_p + 0.35 * peak_n + 0.20 * amp)
        vel = int(max(45, min(122, round(42 + 80 * min(1.0, conf)))))
        raw_notes.append((t_start / BP_FPS, t_end / BP_FPS, midi_pitch, vel, conf, onset_p, True))

    # 3. 极保守的无起音长音补捞（仅保留超强持续音，标记 has_onset=False，绝不打断真实起音旋律）
    soft_min_frames = max(min_note_frames + 5, 13)
    soft_peak_thresh = max(0.72, frame_thresh + 0.42)
    for f_idx in range(n_bins):
        col = remaining[:, f_idx]
        if float(col.max()) < soft_peak_thresh:
            continue
        i = 0
        while i < n_frames:
            if col[i] < soft_peak_thresh:
                i += 1
                continue
            t_start = i
            while t_start > 0 and col[t_start - 1] >= frame_thresh:
                t_start -= 1
            t_end = i + 1
            dip = 0
            while t_end < n_frames and dip <= 2:
                if col[t_end] >= tail_thresh:
                    dip = 0
                else:
                    dip += 1
                t_end += 1
            t_end -= dip
            i = max(i + 1, t_end)
            if t_end - t_start < soft_min_frames:
                continue
            amp = float(np.mean(notes_prob[t_start:t_end, f_idx]))
            peak_n = float(np.max(notes_prob[t_start:t_end, f_idx]))
            onset_p = float(np.max(onsets_prob[max(0, t_start - 2):min(n_frames, t_start + 3), f_idx]))
            col[t_start:t_end] = 0.0
            midi_pitch = f_idx + BP_MIDI_OFFSET
            conf = float(0.30 * onset_p + 0.40 * peak_n + 0.30 * amp)
            vel = int(max(42, min(110, round(42 + 70 * min(1.0, conf)))))
            raw_notes.append((t_start / BP_FPS, t_end / BP_FPS, midi_pitch, vel, conf, onset_p, False))

    raw_notes.sort(key=lambda x: (x[0], -x[2]))
    return raw_notes


def _extract_lead_melody_from_poly(poly_notes, dsp_midi_curve=None, dsp_conf_curve=None, min_ioi_ms=105.0):
    """
    自适应高音天际线 + 钢琴琶音滚奏折叠 + 伴奏低音抑制 + 防碎音单音提纯：
      1. 按 ±2.4s 滑动窗口动态估算局部主旋律音高天花板（自动适配女中音 C4 区间与钢琴 C6~C7 高音区）；
      2. 同拍聚合 (55ms) 优选高音主旋律，仅剔除远离旋律线的弱高八度泛音毛刺；
      3. 链式折叠向上滚奏的钢琴左手/和弦琶音装饰音，保留清晰拍点主旋律；
      4. 延音保护 + 局部天际线低音过滤（防止伴奏分解音切碎主旋律长音）；
      5. 同音重触发合并与微碎音清理，输出歌唱性强、节奏稳定的单音旋律线。
    """
    if not poly_notes:
        return []

    # 兼容 5 元组或 7 元组输入
    norm_poly = []
    for n in poly_notes:
        if len(n) >= 7:
            norm_poly.append(n)
        else:
            norm_poly.append((n[0], n[1], n[2], n[3], n[4], n[4], True))

    # 1. 过滤极低贝斯 (<C3) 及无起音弱余振
    cands = [n for n in norm_poly if 48 <= n[2] <= 98 and (n[6] or n[4] >= 0.68)]
    if not cands:
        cands = [n for n in norm_poly if 45 <= n[2] <= 100]
    if not cands:
        cands = norm_poly

    # 2. 近同时起音分组 (<= 55ms)
    groups = []
    for n in cands:
        if groups and (n[0] - groups[-1][0][0]) <= 0.055:
            groups[-1].append(n)
        else:
            groups.append([n])

    # 3. 估算滑动局部主旋律音高天花板 (±2.4s 窗口的 82 分位)
    grp_times = []
    grp_rough_top = []
    for grp in groups:
        strong = [x for x in grp if x[5] >= 0.50 and x[4] >= 0.46]
        pool = strong if strong else grp
        top_n = max(pool, key=lambda x: x[2])
        grp_times.append(grp[0][0])
        grp_rough_top.append(top_n[2])

    grp_times_arr = np.array(grp_times, dtype=np.float64)
    grp_top_arr = np.array(grp_rough_top, dtype=np.float64)
    local_anchor = np.zeros(len(groups), dtype=np.float64)
    for i in range(len(groups)):
        mask = np.abs(grp_times_arr - grp_times_arr[i]) <= 2.4
        vals = grp_top_arr[mask]
        local_anchor[i] = float(np.percentile(vals, 82)) if len(vals) >= 3 else float(np.max(vals))

    # 4. 每组挑出最佳单音候选（高音天际线优先 + 局部音域对齐，不再硬编码惩罚 6 八度！）
    step1 = []
    for i, grp in enumerate(groups):
        anc = local_anchor[i]
        filtered = []
        for n in grp:
            t0, t1, p, vel, conf, onset_p, has_onset = n
            is_overtone_ghost = False
            for m in grp:
                if m is n:
                    continue
                # 仅当高于局部旋律天花板 >=8 半音且起音显著弱于低八度基音时，视作泛音毛刺
                if p - m[2] == 12 and p > anc + 7 and onset_p < 0.58 and m[5] > onset_p + 0.22:
                    is_overtone_ghost = True
                    break
            if not is_overtone_ghost:
                filtered.append(n)
        if not filtered:
            filtered = grp

        max_p = max(x[2] for x in filtered)
        best = None
        best_sc = -1e9
        for n in filtered:
            t0, t1, p, vel, conf, onset_p, has_onset = n
            sc = conf * 2.0 + onset_p * 1.4
            if p == max_p:
                sc += 1.40
            elif max_p - p <= 3:
                sc += 0.35
            else:
                sc -= 0.08 * (max_p - p)

            # 与局部主旋律音域锚点对齐
            if anc - 6 <= p <= anc + 7:
                sc += 0.65
            elif p < anc - 10:
                sc -= 0.90
            elif p > anc + 10:
                sc -= 0.85

            if not has_onset:
                sc -= 0.85

            # 若同时运行方案 A，用精确同音高 DSP 显著度做轻度加权打破平局
            if dsp_midi_curve is not None and dsp_conf_curve is not None and len(dsp_midi_curve) > 0:
                f0 = max(0, int(t0 * BP_FPS))
                f1 = min(len(dsp_midi_curve), max(f0 + 1, int(t1 * BP_FPS)))
                seg_m = dsp_midi_curve[f0:f1]
                seg_c = dsp_conf_curve[f0:f1]
                valid = seg_m > 0
                if np.any(valid):
                    med_m = float(np.median(seg_m[valid]))
                    mean_c = float(np.mean(seg_c[valid]))
                    if abs(p - med_m) <= 0.8:
                        sc += 0.35 * mean_c

            if sc > best_sc:
                best_sc = sc
                best = n
        if best is not None:
            step1.append((best, anc))

    # 5. 钢琴滚奏/向上琶音装饰音链式折叠（如左手 F#4->A#4->C5->F5 滚入右手拍点 F6）
    n1 = len(step1)
    drop_roll = [False] * n1
    for i in range(n1):
        ni, anc_i = step1[i]
        t0, t1, p, vel, conf, onset_p, has_onset = ni
        for j in range(i + 1, min(n1, i + 7)):
            nj, _ = step1[j]
            dt = nj[0] - t0
            if dt > 0.240:
                break
            pj = nj[2]
            if pj >= p + 5 and p < anc_i - 5:
                drop_roll[i] = True
                break
            if dt <= 0.125 and pj >= p + 4 and (nj[5] >= onset_p - 0.10):
                drop_roll[i] = True
                break
    # 向前回溯折叠连续上升的 3~4 音滚奏链
    for i in range(n1 - 2, -1, -1):
        if drop_roll[i]:
            continue
        ni, anc_i = step1[i]
        nj, _ = step1[i + 1]
        if drop_roll[i + 1] and (nj[0] - ni[0]) <= 0.175 and nj[2] >= ni[2] + 2 and ni[2] < anc_i - 6:
            drop_roll[i] = True

    step2 = [step1[i] for i in range(n1) if not drop_roll[i]]
    if not step2:
        step2 = step1

    # 6. 局部天际线低音过滤 + 主旋律延音保护 + 快速同音合并
    t2 = np.array([x[0][0] for x in step2], dtype=np.float64)
    p2 = np.array([x[0][2] for x in step2], dtype=np.float64)
    selected = []
    active_p = None
    active_end = -1.0

    for i, (n, anc) in enumerate(step2):
        t0, t1, p, vel, conf, onset_p, has_onset = n
        mask = np.abs(t2 - t0) <= 1.15
        neigh_p = p2[mask]
        if len(neigh_p) >= 4:
            local_hi = float(np.sort(neigh_p)[-2])
        else:
            local_hi = float(np.max(neigh_p))

        # 独立强拍点保护（如钢琴高音八度衰减后仅低八度长鸣，避免留出空拍洞）
        prev_gap = (t0 - selected[-1][0]) if selected else 9.9
        next_gap = (t2[i + 1] - t0) if i + 1 < len(t2) else 9.9
        is_solo_beat = (prev_gap >= 0.25 and next_gap >= 0.22 and onset_p >= 0.80)
        max_drop = 13 if is_solo_beat else 11
        if p < local_hi - max_drop:
            continue

        # 当前主旋律仍在延音时，屏蔽下方伴奏填充音与低八度幽灵
        if active_p is not None and t0 < active_end - 0.045:
            if p <= active_p - 6 and (p < local_hi - 5 or onset_p < 0.78):
                continue
            if p == active_p - 12 and onset_p < 0.85:
                continue

        # 无真实起音的余振不得打断进行中的真实起音主旋律
        if not has_onset and active_p is not None and t0 < active_end + 0.05:
            continue

        # 合并 <130ms 同音连击抖动
        if selected and selected[-1][2] == p and (t0 - selected[-1][0]) < 0.130:
            pt0, pt1, pp, pvel, pconf, pon, pho = selected[-1]
            selected[-1] = (pt0, max(pt1, t1), pp, max(pvel, vel), max(pconf, conf), max(pon, onset_p), pho or has_onset)
            active_end = max(active_end, t1)
            continue

        selected.append(n)
        active_p = p
        active_end = t1

    # 7. 防碎音：剔除间距极挤 (<min_ioi_ms) 的残余杂音，保留更强/更高旋律音
    min_ioi_sec = max(0.065, float(min_ioi_ms) / 1000.0)
    cleaned = []
    for n in selected:
        t0, t1, p, vel, conf, onset_p, has_onset = n
        if cleaned:
            pt0, pt1, pp, pvel, pconf, pon, pho = cleaned[-1]
            if (t0 - pt0) < min_ioi_sec:
                if (onset_p > pon + 0.08) or (p > pp + 3 and onset_p >= pon - 0.08):
                    cleaned[-1] = n
                continue
        cleaned.append(n)

    # 8. 单音不重叠收尾：充分保留歌唱延音，在下一音前 18ms 干净松键换气
    out = []
    for i, n in enumerate(cleaned):
        t0, t1, p, vel, conf, onset_p, has_onset = n
        if i + 1 < len(cleaned):
            next_t0 = cleaned[i + 1][0]
            t1 = min(t1, max(t0 + 0.06, next_t0 - 0.018))
        out.append((t0, t1, p, vel, conf))
    return out


# ==========================================================================
# 轻度节拍网格量化与标准 MIDI Format 1 写出
# ==========================================================================

def _quantize_notes(notes, bpm, grid_div=4, strength=0.50):
    """相位自对齐的轻度 1/16 拍网格量化：先估计最优拍点相位，再轻柔微调，避免拉偏自由节奏。"""
    if not notes or bpm <= 0:
        return notes
    step_sec = (60.0 / bpm) / float(grid_div)
    if step_sec <= 0.02:
        return notes

    # 搜索最优网格相位 offset ∈ [0, step_sec)，避免盲目以 t=0.000s 为拍点拉歪整首曲子
    starts = np.array([n[0] for n in notes], dtype=np.float64)
    angles = (2.0 * math.pi / step_sec) * (starts % step_sec)
    mean_cos = float(np.mean(np.cos(angles)))
    mean_sin = float(np.mean(np.sin(angles)))
    if (mean_cos * mean_cos + mean_sin * mean_sin) > 1e-6:
        phase = (math.atan2(mean_sin, mean_cos) / (2.0 * math.pi)) * step_sec
        if phase < 0.0:
            phase += step_sec
    else:
        phase = 0.0

    tol = step_sec * 0.30
    out = []
    for item in notes:
        t0, t1, p, vel, conf = item[0], item[1], item[2], item[3], item[4]
        dur = max(0.05, t1 - t0)
        q0 = round((t0 - phase) / step_sec) * step_sec + phase
        if abs(q0 - t0) <= tol:
            nt0 = t0 + (q0 - t0) * strength
        else:
            nt0 = t0
        nt0 = max(0.0, nt0)
        out.append((nt0, nt0 + dur, p, vel, conf))
    out.sort(key=lambda x: (x[0], -x[2]))
    return out


def _vlq(val):
    val = max(0, int(val))
    buf = [val & 0x7F]
    val >>= 7
    while val:
        buf.append((val & 0x7F) | 0x80)
        val >>= 7
    buf.reverse()
    return bytes(buf)


def _encode_track(events):
    """将 (abs_tick, priority, raw_bytes) 列表编码为 SMF MTrk 块。"""
    events.sort(key=lambda e: (e[0], e[1]))
    body = bytearray()
    last_tick = 0
    for tick, _, payload in events:
        dt = max(0, tick - last_tick)
        last_tick = tick
        body.extend(_vlq(dt))
        body.extend(payload)
    body.extend(b'\x00\xFF\x2F\x00')  # End of Track
    return b'MTrk' + struct.pack('>I', len(body)) + bytes(body)


def write_multitrack_midi(out_path, bpm, tracks, ticks_per_beat=480):
    """
    写出标准 SMF Type 1 .mid 文件（100% 兼容 midi2game.py）。
    tracks: [{'name': str, 'channel': int, 'program': int, 'notes': [(t0, t1, pitch, vel, ...)]}]
    """
    bpm = max(40.0, min(240.0, float(bpm or 120.0)))
    us_per_beat = int(round(60_000_000.0 / bpm))
    ticks_per_sec = (ticks_per_beat * bpm) / 60.0

    # Track 0: Tempo & Time Signature Meta Track
    meta_events = [
        (0, 0, b'\xFF\x58\x04\x04\x02\x18\x08'),  # 4/4
        (0, 1, b'\xFF\x51\x03' + us_per_beat.to_bytes(3, 'big')),
    ]
    chunks = [_encode_track(meta_events)]

    for tr in tracks:
        ch = int(tr.get('channel', 0)) & 0x0F
        prog = int(tr.get('program', 0)) & 0x7F
        name_bytes = str(tr.get('name') or 'Track').encode('utf-8')
        evs = [
            (0, 0, b'\xFF\x03' + _vlq(len(name_bytes)) + name_bytes),
            (0, 1, bytes([0xC0 | ch, prog])),
        ]
        # 避免同音轨同音高重叠导致 MIDI 解析器提前闭合
        sorted_notes = sorted(tr.get('notes') or [], key=lambda x: (x[0], x[2]))
        last_off_by_pitch = {}
        for item in sorted_notes:
            t0, t1, pitch, vel = float(item[0]), float(item[1]), int(item[2]), int(item[3])
            pitch = max(21, min(108, pitch))
            vel = max(1, min(127, vel))
            st_tick = max(0, int(round(t0 * ticks_per_sec)))
            ed_tick = max(st_tick + 24, int(round(t1 * ticks_per_sec)))
            if pitch in last_off_by_pitch and st_tick < last_off_by_pitch[pitch]:
                st_tick = last_off_by_pitch[pitch]
                if ed_tick <= st_tick + 12:
                    continue
            last_off_by_pitch[pitch] = ed_tick
            evs.append((st_tick, 3, bytes([0x90 | ch, pitch, vel])))
            evs.append((ed_tick, 2, bytes([0x80 | ch, pitch, 0])))
        chunks.append(_encode_track(evs))

    header = b'MThd' + struct.pack('>IHHH', 6, 1, len(chunks), ticks_per_beat)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(header)
        for c in chunks:
            f.write(c)
    return out_path


# ==========================================================================
# 对外统一入口
# ==========================================================================

def convert_audio_to_midi(
    audio_path,
    out_midi_path,
    mode='ai',
    sensitivity='standard',
    start_sec=None,
    end_sec=None,
    bpm_override=None,
    quantize=False,
):
    """
    将纯音频文件提取为标准多轨 MIDI 文件。
    mode: 'ai' (方案B) | 'dsp' (方案A) | 'both' (方案A+B)
    返回转换摘要字典（耗时、BPM、各轨音符数等）。
    """
    t_begin = time.perf_counter()
    mode = str(mode or 'ai').strip().lower()
    if mode not in ('ai', 'dsp', 'both'):
        mode = 'ai'
    if sensitivity not in SENSITIVITY_PRESETS:
        sensitivity = 'standard'
    cfg = SENSITIVITY_PRESETS[sensitivity]

    caps = get_audio_capabilities()
    if not caps['ffmpeg_ok']:
        raise RuntimeError(caps['error'] or '未找到 ffmpeg。')

    actual_mode = mode
    fallback_note = ''
    if mode in ('ai', 'both') and not caps['ai_ok']:
        actual_mode = 'dsp'
        fallback_note = f'AI 引擎不可用（{caps["ai_note"]}），已自动回退为方案 A（DSP 纯旋律）。'
        _log.warning(fallback_note)

    _log.info(
        '开始音频转 MIDI | file=%s mode=%s sensitivity=%s range=[%s, %s]',
        os.path.basename(audio_path),
        actual_mode,
        sensitivity,
        start_sec,
        end_sec,
    )

    audio = decode_audio_mono(audio_path, sr=BP_SR, start_sec=start_sec, end_sec=end_sec)
    audio_dur = len(audio) / float(BP_SR)

    if bpm_override and float(bpm_override) >= 40.0:
        bpm = float(bpm_override)
    else:
        bpm = estimate_bpm(audio, sr=BP_SR)

    dsp_notes = []
    dsp_midi_curve = None
    dsp_conf_curve = None
    ai_lead_notes = []
    ai_poly_notes = []

    if actual_mode in ('dsp', 'both'):
        dsp_notes, dsp_midi_curve, dsp_conf_curve = extract_dsp_melody(audio, sr=BP_SR, sensitivity=sensitivity)
        if quantize:
            dsp_notes = _quantize_notes(dsp_notes, bpm)

    if actual_mode in ('ai', 'both'):
        notes_prob, onsets_prob = _run_basic_pitch_inference(audio, caps['model_path'])
        ai_poly_raw = _decode_basic_pitch_notes(
            notes_prob,
            onsets_prob,
            onset_thresh=cfg['bp_onset'],
            frame_thresh=cfg['bp_frame'],
            min_note_frames=cfg['bp_min_frames'],
            min_retrigger_frames=cfg['bp_min_retrigger'],
        )
        ai_lead_notes = _extract_lead_melody_from_poly(
            ai_poly_raw,
            dsp_midi_curve=dsp_midi_curve if actual_mode == 'both' else None,
            dsp_conf_curve=dsp_conf_curve if actual_mode == 'both' else None,
            min_ioi_ms=cfg['lead_min_ioi_ms'],
        )
        ai_poly_notes = [(n[0], n[1], n[2], n[3], n[4]) for n in ai_poly_raw]
        if quantize:
            ai_lead_notes = _quantize_notes(ai_lead_notes, bpm)
            ai_poly_notes = _quantize_notes(ai_poly_notes, bpm)

    tracks = []
    if actual_mode in ('ai', 'both'):
        tracks.append({
            'name': 'AI 主旋律 (方案B)',
            'channel': 0,
            'program': 73,  # Flute
            'notes': ai_lead_notes,
        })
        tracks.append({
            'name': 'AI 完整和声 (方案B)',
            'channel': 1,
            'program': 0,   # Acoustic Grand Piano (供尤克里里识别和弦)
            'notes': ai_poly_notes,
        })
    if actual_mode in ('dsp', 'both'):
        tracks.append({
            'name': 'DSP 主旋律 (方案A)',
            'channel': 2 if actual_mode == 'both' else 0,
            'program': 73,  # Flute
            'notes': dsp_notes,
        })

    total_notes = sum(len(t['notes']) for t in tracks)
    if total_notes == 0:
        raise ValueError('未能从该音频中提取到有效音符，请尝试提高灵敏度（切换为「精细」）或检查音频音量。')

    write_multitrack_midi(out_midi_path, bpm=bpm, tracks=tracks)
    elapsed = round(time.perf_counter() - t_begin, 2)
    summary = {
        'midi_path': out_midi_path,
        'mode_requested': mode,
        'mode_used': actual_mode,
        'sensitivity': sensitivity,
        'bpm': round(bpm, 1),
        'duration_sec': round(audio_dur, 2),
        'elapsed_sec': elapsed,
        'tracks': [{'name': t['name'], 'note_count': len(t['notes'])} for t in tracks],
        'fallback_note': fallback_note,
    }
    _log.info(
        '音频转 MIDI 完成 | mode=%s bpm=%.1f dur=%.1fs elapsed=%.2fs tracks=%s',
        actual_mode,
        bpm,
        audio_dur,
        elapsed,
        [(t['name'], t['note_count']) for t in summary['tracks']],
    )
    return summary

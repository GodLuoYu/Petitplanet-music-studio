/* ==========================================================================
   星布谷地 · 乐坊 — Web Audio 游戏原声采样播放与合奏试听引擎
   直接使用 web/samples/ 下录制的 14 个游戏原声 (7 音笛子 + 7 和弦尤克里里)；
   本地 HTTP 流水线预加载与按单音独立解码，全链路接入 StarValleyLog 日志，
   仅在采样文件缺失时静默回退至内置 Web Audio 合成音色。
   ========================================================================== */
(function (global) {
  'use strict';

  const SAMPLE_KEYS = ['A', 'S', 'D', 'F', 'J', 'K', 'L'];
  const FETCH_TIMEOUT_MS = 4000;

  const FLUTE_MIDI = {
    A: 72, // C5 (1 do)
    S: 74, // D5 (2 re)
    D: 76, // E5 (3 mi)
    F: 77, // F5 (4 fa)
    J: 79, // G5 (5 so)
    K: 81, // A5 (6 la)
    L: 83, // B5 (7 ti)
  };

  // 真实 4 弦高 G 调弦尤克里里常见把位音高 (兜底合成音用)
  const UKE_CHORDS = {
    A: [67, 60, 64, 72], // C
    S: [69, 62, 65, 69], // Dm
    D: [67, 64, 67, 71], // Em
    F: [69, 60, 65, 69], // F
    J: [67, 62, 67, 71], // G
    K: [69, 60, 64, 69], // Am
    L: [67, 62, 65, 71], // G7
  };

  function midiToFreq(midi) {
    return 440 * Math.pow(2, (midi - 69) / 12);
  }

  function audioLog(level, message, extra) {
    const logger = global.StarValleyLog;
    if (logger && typeof logger[level] === 'function') {
      logger[level]('audio', message, extra);
    }
  }

  function withTimeout(promise, ms, label) {
    let timer = null;
    const timeoutPromise = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} 超时 (${ms}ms)`)), ms);
    });
    return Promise.race([promise, timeoutPromise]).finally(() => {
      if (timer) clearTimeout(timer);
    });
  }

  class StarValleyAudioEngine {
    constructor() {
      this.ctx = null;
      this.masterGain = null;
      this.synthBus = null;
      this.noiseBuffer = null;
      this.volume = 0.72;

      // 原声采样缓存与按单音独立解码状态
      this.samples = { flute: {}, uke: {} };
      this._rawSampleBytes = { flute: {}, uke: {} };
      this._decoding = { flute: {}, uke: {} };
      this._preloadInFlight = null;
      this._decodeNeedsResumeRetry = false;
      this.sampleCount = { flute: 0, uke: 0 };

      // 运行诊断统计
      this._diag = {
        fallbackCounts: { flute: 0, uke: 0 },
        samplePlayCounts: { flute: 0, uke: 0 },
        lastFallbackLogTs: { flute: 0, uke: 0 },
        lastError: '',
        errors: [],
        lastPreloadMs: 0,
      };

      // 活动声音节点管理（用于急停、笛子互动长按持续吹奏与尤克里里换和弦制音）
      this._timelineVoices = [];
      this._heldFluteVoices = {}; // key -> { key, startTime, voiceGain, activeSources, timerId, released }
      this._lastUkeVoice = null;

      this.isPlaying = false;
      this.isPaused = false;
      this.mode = 'duet'; // 'duet' | 'flute' | 'uke'
      this.fluteEvents = [];
      this.ukeEvents = [];
      this.speed = 1.0;
      this.totalMs = 0;

      this._startCtxTime = 0;
      this._offsetMs = 0;
      this._pausedMs = 0;
      this._scheduledIdxFlute = 0;
      this._scheduledIdxUke = 0;
      this._schedulerTimer = null;
      this._rafId = null;
      this._activeVisuals = []; // { start, end, inst, key }
      this._callbacks = {
        onProgress: null,
        onActiveKeys: null,
        onStateChange: null,
      };
    }

    setCallbacks(cbs) {
      Object.assign(this._callbacks, cbs || {});
    }

    _recordError(msg, extra) {
      this._diag.lastError = msg;
      this._diag.errors.push(msg);
      if (this._diag.errors.length > 20) {
        this._diag.errors.splice(0, this._diag.errors.length - 20);
      }
      audioLog('warn', msg, extra);
    }

    _createCtxIfPossible() {
      if (this.ctx) return this.ctx;
      const AC = global.AudioContext || global.webkitAudioContext;
      if (!AC) {
        this._recordError('当前环境不支持 Web Audio API (AudioContext 缺失)');
        return null;
      }
      try {
        this.ctx = new AC();
      } catch (err) {
        this._recordError(`创建 AudioContext 失败: ${err && err.message ? err.message : err}`);
        return null;
      }

      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = this.volume;
      this.masterGain.connect(this.ctx.destination);

      // 兜底合成音使用柔和低通，原声采样直连 masterGain 保持原始通透音色
      this.synthBus = this.ctx.createBiquadFilter();
      this.synthBus.type = 'lowpass';
      this.synthBus.frequency.value = 5400;
      this.synthBus.connect(this.masterGain);

      const len = Math.floor(this.ctx.sampleRate * 0.3);
      this.noiseBuffer = this.ctx.createBuffer(1, len, this.ctx.sampleRate);
      const data = this.noiseBuffer.getChannelData(0);
      for (let i = 0; i < len; i++) {
        data[i] = (Math.random() * 2 - 1) * 0.35;
      }

      audioLog('info', 'AudioContext 已创建', {
        state: this.ctx.state,
        sampleRate: this.ctx.sampleRate,
      });
      return this.ctx;
    }

    _ensureCtx() {
      const ctx = this._createCtxIfPossible();
      if (!ctx) return null;
      if (ctx.state === 'suspended') {
        ctx
          .resume()
          .then(() => {
            if (this._decodeNeedsResumeRetry) {
              this._decodeNeedsResumeRetry = false;
              audioLog('info', 'AudioContext 激活后补解码此前未完成的采样');
              this._decodeAllPending();
            }
          })
          .catch((err) => {
            this._recordError(`AudioContext.resume 失败: ${err && err.message ? err.message : err}`);
          });
      }
      this._decodeAllPending();
      return ctx;
    }

    _decodeOne(inst, key) {
      if (this.samples[inst][key]) return Promise.resolve(this.samples[inst][key]);
      if (this._decoding[inst][key]) return this._decoding[inst][key];
      const raw = this._rawSampleBytes[inst][key];
      const ctx = this._createCtxIfPossible();
      if (!raw || !ctx) return Promise.resolve(null);

      const p = ctx
        .decodeAudioData(raw.slice(0))
        .then((audioBuf) => {
          this.samples[inst][key] = audioBuf;
          this.sampleCount[inst] = Object.keys(this.samples[inst]).length;
          return audioBuf;
        })
        .catch((err) => {
          if (ctx.state === 'suspended') {
            this._decodeNeedsResumeRetry = true;
          }
          this._recordError(`解码采样失败: ${inst}_${key}`, {
            bytes: raw.byteLength,
            ctxState: ctx.state,
            sampleRate: ctx.sampleRate,
            err: err ? `${err.name || 'Error'}: ${err.message || err}` : 'unknown',
          });
          return null;
        })
        .finally(() => {
          delete this._decoding[inst][key];
        });
      this._decoding[inst][key] = p;
      return p;
    }

    _decodeAllPending() {
      const ps = [];
      for (const inst of ['flute', 'uke']) {
        for (const key of SAMPLE_KEYS) {
          if (!this.samples[inst][key] && this._rawSampleBytes[inst][key]) {
            ps.push(this._decodeOne(inst, key));
          }
        }
      }
      return Promise.all(ps);
    }

    async _fetchSampleHttp(inst, key, retries = 2) {
      const url = `samples/${inst}_${key}.ogg`;
      for (let attempt = 0; attempt <= retries; attempt++) {
        let controller = null;
        let timer = null;
        try {
          if (typeof AbortController !== 'undefined') {
            controller = new AbortController();
            timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
          }
          const resp = await fetch(url, {
            cache: 'no-store',
            signal: controller ? controller.signal : undefined,
          });
          if (resp.ok) {
            const buf = await resp.arrayBuffer();
            if (buf && buf.byteLength > 64) {
              return buf;
            }
            this._recordError(`采样文件内容过短: ${url}`, {
              status: resp.status,
              ct: resp.headers.get('content-type') || '',
              bytes: buf ? buf.byteLength : 0,
              attempt,
            });
          } else {
            this._recordError(`加载采样返回异常状态: ${url}`, {
              status: resp.status,
              ct: resp.headers.get('content-type') || '',
              attempt,
            });
          }
        } catch (err) {
          this._recordError(`加载采样失败: ${url}`, {
            attempt,
            err: err ? `${err.name || 'Error'}: ${err.message || err}` : 'unknown',
          });
        } finally {
          if (timer) clearTimeout(timer);
        }
        if (attempt < retries) {
          await new Promise((r) => setTimeout(r, 60 * (attempt + 1)));
        }
      }
      return null;
    }

    /** 预加载并解码全部 14 个游戏原声采样（本地 HTTP 并发下载 + 并行解码） */
    preloadSamples(reason = 'auto') {
      if (this.hasRealSamples('flute') && this.hasRealSamples('uke')) {
        return Promise.resolve();
      }
      if (this._preloadInFlight) return this._preloadInFlight;

      const t0 = typeof performance !== 'undefined' ? performance.now() : Date.now();
      audioLog('info', '开始预加载游戏原声采样', {
        reason,
        href: global.location ? global.location.href : '',
        current: { flute: this.sampleCount.flute, uke: this.sampleCount.uke },
      });

      this._preloadInFlight = (async () => {
        const missing = [];
        for (const inst of ['flute', 'uke']) {
          for (const key of SAMPLE_KEYS) {
            if (!this.samples[inst][key] && !this._rawSampleBytes[inst][key]) {
              missing.push([inst, key]);
            }
          }
        }

        const batchSize = 4;
        const decodePromises = [];
        for (let i = 0; i < missing.length; i += batchSize) {
          const slice = missing.slice(i, i + batchSize);
          await Promise.all(
            slice.map(async ([inst, key]) => {
              const buf = await this._fetchSampleHttp(inst, key, 2);
              if (buf) {
                this._rawSampleBytes[inst][key] = buf;
                decodePromises.push(this._decodeOne(inst, key));
              }
            })
          );
        }

        await Promise.all(decodePromises);
        await this._decodeAllPending();

        const elapsedMs = Math.round((typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0);
        this._diag.lastPreloadMs = elapsedMs;
        const okAll = this.hasRealSamples('flute') && this.hasRealSamples('uke');
        audioLog(
          okAll ? 'info' : 'warn',
          okAll ? '游戏原声采样预加载全部就绪' : '游戏原声采样预加载未全部就绪（缺失音将回退合成音）',
          {
            reason,
            flute: `${this.sampleCount.flute}/7`,
            uke: `${this.sampleCount.uke}/7`,
            elapsedMs,
            ctxState: this.ctx ? this.ctx.state : 'uninitialized',
            lastError: this._diag.lastError || undefined,
          }
        );
      })().finally(() => {
        this._preloadInFlight = null;
      });

      return this._preloadInFlight;
    }

    hasRealSamples(inst) {
      return this.sampleCount[inst] === SAMPLE_KEYS.length;
    }

    isReadyForMode(mode = 'duet') {
      if (mode === 'flute') return this.hasRealSamples('flute');
      if (mode === 'uke') return this.hasRealSamples('uke');
      return this.hasRealSamples('flute') && this.hasRealSamples('uke');
    }

    /** 若采样仍在冷启动解码中，最多温和等待 timeoutMs 毫秒避免刚打开就点试听触发合成音 */
    async waitReady(mode = 'duet', timeoutMs = 2000) {
      if (this.isReadyForMode(mode)) return true;
      const p = this.preloadSamples('waitReady');
      try {
        await withTimeout(p, timeoutMs, 'waitReady');
      } catch (_) {
        // 超时不阻断试听，继续播放并在日志留痕
      }
      return this.isReadyForMode(mode);
    }

    getDiagnostics() {
      const durations = { flute: {}, uke: {} };
      for (const inst of ['flute', 'uke']) {
        for (const key of SAMPLE_KEYS) {
          const b = this.samples[inst][key];
          if (b) durations[inst][key] = Number(b.duration.toFixed(3));
        }
      }
      return {
        flute: `${this.sampleCount.flute}/7`,
        uke: `${this.sampleCount.uke}/7`,
        ctxState: this.ctx ? this.ctx.state : 'uninitialized',
        sampleRate: this.ctx ? this.ctx.sampleRate : 0,
        preloadInFlight: Boolean(this._preloadInFlight),
        samplePlayCounts: { ...this._diag.samplePlayCounts },
        fallbackCounts: { ...this._diag.fallbackCounts },
        lastPreloadMs: this._diag.lastPreloadMs,
        lastError: this._diag.lastError,
        recentErrors: this._diag.errors.slice(-6),
        durations,
      };
    }

    setVolume(v) {
      this.volume = Math.max(0, Math.min(1, Number(v)));
      if (this.masterGain && this.ctx) {
        this.masterGain.gain.setTargetAtTime(this.volume, this.ctx.currentTime, 0.02);
      }
    }

    _trackVoice(src, gainNode, isTimeline) {
      if (!isTimeline) return;
      const entry = { src, gain: gainNode };
      this._timelineVoices.push(entry);
      src.onended = () => {
        const idx = this._timelineVoices.indexOf(entry);
        if (idx >= 0) this._timelineVoices.splice(idx, 1);
      };
    }

    _silenceTimelineVoices() {
      this._lastUkeVoice = null;
      if (!this.ctx || !this._timelineVoices.length) {
        this._timelineVoices = [];
        return;
      }
      const now = this.ctx.currentTime;
      const list = this._timelineVoices;
      this._timelineVoices = [];
      for (const v of list) {
        try {
          v.gain.gain.cancelScheduledValues(now);
          v.gain.gain.setValueAtTime(Math.max(0.0001, v.gain.gain.value || 0.001), now);
          v.gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.025);
          v.src.stop(now + 0.032);
        } catch (_) {
          // 节点已停止
        }
      }
    }

    _logFallback(inst, key) {
      this._diag.fallbackCounts[inst] = (this._diag.fallbackCounts[inst] || 0) + 1;
      const now = Date.now();
      if (this._diag.fallbackCounts[inst] === 1 || now - (this._diag.lastFallbackLogTs[inst] || 0) > 4000) {
        this._diag.lastFallbackLogTs[inst] = now;
        audioLog('warn', `触发合成音兜底 (${inst}_${key})`, {
          inst,
          key,
          fallbackCount: this._diag.fallbackCounts[inst],
          hasRaw: Boolean(this._rawSampleBytes[inst][key]),
          isDecoding: Boolean(this._decoding[inst][key]),
          preloadInFlight: Boolean(this._preloadInFlight),
          sampleCount: { ...this.sampleCount },
          ctxState: this.ctx ? this.ctx.state : 'uninitialized',
          lastError: this._diag.lastError || undefined,
        });
      }
    }

    _getFluteLoopWindow(buf) {
      // 长按笛子原声约 2.92s：0~0.12s 起音，0.65~2.55s 为极平稳延音段，供超长音无缝交叉续吹
      const dur = buf.duration;
      const loopStart = Math.min(0.65, dur * 0.25);
      const loopEnd = Math.max(loopStart + 0.35, dur - 0.35);
      const xfade = Math.min(0.14, (loopEnd - loopStart) * 0.25);
      return { dur, loopStart, loopEnd, xfade, span: loopEnd - loopStart };
    }

    /** 播放笛子单音（支持按音符实际时值真实延音，超长音自动平滑交叉续吹） */
    triggerFlute(keyRaw, startTime, durSec, gainScale = 1.0, isTimeline = true) {
      const key = String(keyRaw || '').toUpperCase();
      const ctx = this._ensureCtx();
      if (!ctx) return;
      const buf = this.samples.flute[key];
      if (!buf) {
        this._logFallback('flute', key);
        this.preloadSamples('flute-fallback');
        this._triggerFluteSynth(key, startTime, durSec, gainScale);
        return;
      }
      this._diag.samplePlayCounts.flute += 1;
      const t0 = Math.max(ctx.currentTime, startTime);
      const reqDur = Math.max(0.025, Number(durSec) || 0.2);
      const targetGain = 0.92 * gainScale;
      // 短按（如取消按乐谱时值或设小最长按住）采用利落收尾；正常长音保留柔和 65ms 气声收尾
      const releaseSec = reqDur < 0.14 ? Math.max(0.032, reqDur * 0.45) : 0.065;
      const { dur: naturalDur, loopStart, loopEnd, xfade, span } = this._getFluteLoopWindow(buf);

      // 情况 1：音符时值 <= 单次原声平稳段（约 2.57s，覆盖 99% 乐谱音符），直接播真实原声并在松手点平滑收尾
      if (reqDur <= loopEnd || naturalDur < 1.0) {
        const src = ctx.createBufferSource();
        src.buffer = buf;
        const env = ctx.createGain();
        env.gain.setValueAtTime(targetGain, t0);
        src.connect(env);
        env.connect(this.masterGain);
        this._trackVoice(src, env, isTimeline);
        src.start(t0);

        // 原声前 ~35ms 为吹气起振段：极短按住（如 35ms）至少留到 42ms 再收尾，保证听清短促吐音而非静音
        const fadeStart = t0 + Math.min(Math.max(0.042, reqDur), Math.max(0.045, naturalDur - 0.02));
        const fadeEnd = Math.min(t0 + naturalDur, fadeStart + releaseSec);
        env.gain.setValueAtTime(targetGain, fadeStart);
        env.gain.exponentialRampToValueAtTime(0.0001, fadeEnd);
        src.stop(fadeEnd + 0.015);
        return;
      }

      // 情况 2：超长延音（>2.57s），用中间平稳段做 140ms 平滑交叉淡入淡出接力续吹
      const endTarget = t0 + reqDur;
      const src0 = ctx.createBufferSource();
      src0.buffer = buf;
      const env0 = ctx.createGain();
      env0.gain.setValueAtTime(targetGain, t0);
      env0.gain.setValueAtTime(targetGain, t0 + loopEnd - xfade);
      env0.gain.linearRampToValueAtTime(0.0001, t0 + loopEnd);
      src0.connect(env0);
      env0.connect(this.masterGain);
      this._trackVoice(src0, env0, isTimeline);
      src0.start(t0);
      src0.stop(t0 + loopEnd + 0.015);

      let cursor = t0 + loopEnd;
      let guard = 0;
      while (cursor - xfade < endTarget && guard < 24) {
        guard += 1;
        const segStart = cursor - xfade;
        const segMaxEnd = segStart + span;
        const isLast = segMaxEnd - xfade >= endTarget;

        const src = ctx.createBufferSource();
        src.buffer = buf;
        const env = ctx.createGain();
        env.gain.setValueAtTime(0.0001, segStart);
        env.gain.linearRampToValueAtTime(targetGain, segStart + xfade);
        src.connect(env);
        env.connect(this.masterGain);
        this._trackVoice(src, env, isTimeline);
        src.start(segStart, loopStart);

        if (isLast) {
          const relAt = Math.max(segStart + xfade + 0.01, endTarget);
          const stopAt = relAt + releaseSec;
          env.gain.setValueAtTime(targetGain, relAt);
          env.gain.exponentialRampToValueAtTime(0.0001, stopAt);
          src.stop(stopAt + 0.015);
          break;
        } else {
          env.gain.setValueAtTime(targetGain, segMaxEnd - xfade);
          env.gain.linearRampToValueAtTime(0.0001, segMaxEnd);
          src.stop(segMaxEnd + 0.015);
          cursor = segMaxEnd;
        }
      }
    }

    /** 播放尤克里里和弦扫弦（优先真实游戏原声采样，换和弦柔和制音） */
    triggerUkulele(keyRaw, startTime, durSec, gainScale = 1.0, isTimeline = true) {
      const key = String(keyRaw || '').toUpperCase();
      const ctx = this._ensureCtx();
      if (!ctx) return;
      const buf = this.samples.uke[key];
      if (!buf) {
        this._logFallback('uke', key);
        this.preloadSamples('uke-fallback');
        this._triggerUkuleleSynth(key, startTime, durSec, gainScale);
        return;
      }
      this._diag.samplePlayCounts.uke += 1;
      const t0 = Math.max(ctx.currentTime, startTime);

      // 新扫弦进来时，给上一拍仍在延音的尤克里里和弦做 80ms 柔和制音，模拟真手扫弦不浑浊
      if (this._lastUkeVoice && !this._lastUkeVoice.choked && this._lastUkeVoice.endTime > t0 + 0.04) {
        const prev = this._lastUkeVoice;
        prev.choked = true;
        try {
          const chokeAt = Math.max(ctx.currentTime, (prev.startTime || 0) + 0.02, t0);
          prev.gain.gain.cancelScheduledValues(chokeAt);
          prev.gain.gain.setValueAtTime(Math.max(0.0001, prev.peakGain), chokeAt);
          prev.gain.gain.exponentialRampToValueAtTime(0.0001, chokeAt + 0.08);
          prev.src.stop(chokeAt + 0.09);
        } catch (_) {}
      }

      const src = ctx.createBufferSource();
      src.buffer = buf;

      const env = ctx.createGain();
      const targetGain = 1.05 * gainScale;
      env.gain.setValueAtTime(targetGain, t0);

      src.connect(env);
      env.connect(this.masterGain);
      this._trackVoice(src, env, isTimeline);

      src.start(t0);
      this._lastUkeVoice = {
        src,
        gain: env,
        peakGain: targetGain,
        startTime: t0,
        endTime: t0 + buf.duration,
        choked: false,
      };
    }

    /** 兜底合成：温暖陶笛/木笛音色 */
    _triggerFluteSynth(key, startTime, durSec, gainScale = 1.0) {
      const midi = FLUTE_MIDI[key];
      if (!midi) return;
      const ctx = this._ensureCtx();
      const t0 = Math.max(ctx.currentTime, startTime);
      const dur = Math.max(0.06, Math.min(2.2, durSec));
      const freq = midiToFreq(midi);

      const env = ctx.createGain();
      const peak = 0.28 * gainScale;
      env.gain.setValueAtTime(0.0001, t0);
      env.gain.linearRampToValueAtTime(peak, t0 + 0.024);
      env.gain.exponentialRampToValueAtTime(peak * 0.78, t0 + Math.min(dur * 0.7, 0.25));
      env.gain.setValueAtTime(peak * 0.74, t0 + Math.max(0.03, dur - 0.03));
      env.gain.exponentialRampToValueAtTime(0.0001, t0 + dur + 0.08);

      const filter = ctx.createBiquadFilter();
      filter.type = 'lowpass';
      filter.frequency.setValueAtTime(2400, t0);
      filter.frequency.exponentialRampToValueAtTime(1750, t0 + dur);

      const osc1 = ctx.createOscillator();
      osc1.type = 'sine';
      osc1.frequency.setValueAtTime(freq, t0);

      const osc2 = ctx.createOscillator();
      osc2.type = 'triangle';
      osc2.frequency.setValueAtTime(freq * 2, t0);
      const g2 = ctx.createGain();
      g2.gain.value = 0.14;

      if (dur > 0.22) {
        const lfo = ctx.createOscillator();
        const lfoG = ctx.createGain();
        lfo.frequency.value = 5.2;
        lfoG.gain.value = freq * 0.006;
        lfo.connect(lfoG);
        lfoG.connect(osc1.frequency);
        lfo.start(t0 + 0.08);
        lfo.stop(t0 + dur + 0.09);
      }

      osc1.connect(filter);
      osc2.connect(g2);
      g2.connect(filter);
      filter.connect(env);
      env.connect(this.synthBus);

      if (this.noiseBuffer) {
        const noise = ctx.createBufferSource();
        noise.buffer = this.noiseBuffer;
        const bp = ctx.createBiquadFilter();
        bp.type = 'bandpass';
        bp.frequency.value = freq * 1.6;
        bp.Q.value = 3.2;
        const ng = ctx.createGain();
        ng.gain.setValueAtTime(0.0001, t0);
        ng.gain.linearRampToValueAtTime(0.045 * gainScale, t0 + 0.012);
        ng.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.06);
        noise.connect(bp);
        bp.connect(ng);
        ng.connect(this.synthBus);
        noise.start(t0);
        noise.stop(t0 + 0.07);
      }

      osc1.start(t0);
      osc2.start(t0);
      osc1.stop(t0 + dur + 0.1);
      osc2.stop(t0 + dur + 0.1);
    }

    /** 兜底合成：温暖尼龙弦尤克里里 4 弦轻扫 */
    _triggerUkuleleSynth(key, startTime, durSec, gainScale = 1.0) {
      const chord = UKE_CHORDS[key];
      if (!chord) return;
      const ctx = this._ensureCtx();
      const baseT = Math.max(ctx.currentTime, startTime);
      const decay = Math.max(0.28, Math.min(1.4, durSec + 0.22));

      chord.forEach((midi, idx) => {
        const t0 = baseT + idx * 0.013;
        const freq = midiToFreq(midi);

        const osc = ctx.createOscillator();
        osc.type = 'triangle';
        osc.frequency.setValueAtTime(freq, t0);

        const osc2 = ctx.createOscillator();
        osc2.type = 'sawtooth';
        osc2.frequency.setValueAtTime(freq, t0);
        const sawG = ctx.createGain();
        sawG.gain.value = 0.22;

        const filt = ctx.createBiquadFilter();
        filt.type = 'lowpass';
        filt.frequency.setValueAtTime(2900, t0);
        filt.frequency.exponentialRampToValueAtTime(680, t0 + decay * 0.8);

        const env = ctx.createGain();
        const peak = 0.088 * gainScale;
        env.gain.setValueAtTime(0.0001, t0);
        env.gain.linearRampToValueAtTime(peak, t0 + 0.007);
        env.gain.exponentialRampToValueAtTime(peak * 0.32, t0 + 0.14);
        env.gain.exponentialRampToValueAtTime(0.0001, t0 + decay);

        osc.connect(filt);
        osc2.connect(sawG);
        sawG.connect(filt);
        filt.connect(env);
        env.connect(this.synthBus);

        osc.start(t0);
        osc2.start(t0);
        osc.stop(t0 + decay + 0.04);
        osc2.stop(t0 + decay + 0.04);
      });
    }

    _releaseHeldVoice(voice, releaseSec = 0.075, minHoldSec = 0.095) {
      if (!voice || voice.released) return;
      voice.released = true;
      if (voice.timerId) {
        clearTimeout(voice.timerId);
        voice.timerId = null;
      }
      if (!this.ctx) return;
      const now = this.ctx.currentTime;
      const relStart = Math.max(now, (voice.startTime || 0) + minHoldSec);
      const relEnd = relStart + releaseSec;
      try {
        voice.voiceGain.gain.cancelScheduledValues(relStart);
        voice.voiceGain.gain.setValueAtTime(Math.max(0.0001, voice.peakGain || 0.92), relStart);
        voice.voiceGain.gain.exponentialRampToValueAtTime(0.0001, relEnd);
      } catch (_) {}
      for (const item of voice.activeSources || []) {
        try {
          item.src.stop(relEnd + 0.015);
        } catch (_) {}
      }
    }

    /** 互动圆盘/键盘按下：笛子进入持续吹奏（按住不松可无限无缝续吹），尤克里里立即扫弦 */
    noteOn(instrument, keyRaw) {
      const key = String(keyRaw || '').toUpperCase();
      const ctx = this._ensureCtx();
      if (!ctx) return;
      if (instrument === 'uke') {
        this.triggerUkulele(key, ctx.currentTime, 2.0, 1.0, false);
        return;
      }

      // 笛子：若同键已有未释放发声，先快速柔和淡出避免叠音泄漏
      if (this._heldFluteVoices[key]) {
        this._releaseHeldVoice(this._heldFluteVoices[key], 0.03, 0);
        delete this._heldFluteVoices[key];
      }

      const buf = this.samples.flute[key];
      if (!buf) {
        this._logFallback('flute', key);
        this.preloadSamples('flute-interactive-fallback');
        this._triggerFluteSynth(key, ctx.currentTime, 0.85, 1.0);
        return;
      }

      this._diag.samplePlayCounts.flute += 1;
      const t0 = ctx.currentTime;
      const peakGain = 0.92;
      const { loopStart, loopEnd, xfade, span } = this._getFluteLoopWindow(buf);

      const voiceGain = ctx.createGain();
      voiceGain.gain.setValueAtTime(peakGain, t0);
      voiceGain.connect(this.masterGain);

      const voice = {
        key,
        startTime: t0,
        peakGain,
        voiceGain,
        activeSources: [],
        timerId: null,
        released: false,
      };
      this._heldFluteVoices[key] = voice;

      const addSegment = (segStart, offset, fadeIn) => {
        const src = ctx.createBufferSource();
        src.buffer = buf;
        const segGain = ctx.createGain();
        if (fadeIn) {
          segGain.gain.setValueAtTime(0.0001, segStart);
          segGain.gain.linearRampToValueAtTime(1.0, segStart + xfade);
        } else {
          segGain.gain.setValueAtTime(1.0, segStart);
        }
        src.connect(segGain);
        segGain.connect(voiceGain);
        const item = { src, segGain };
        voice.activeSources.push(item);
        src.onended = () => {
          const idx = voice.activeSources.indexOf(item);
          if (idx >= 0) voice.activeSources.splice(idx, 1);
        };
        src.start(segStart, offset);
        return item;
      };

      let curSeg = addSegment(t0, 0, false);
      let nextSwitchAt = t0 + loopEnd - xfade;

      const scheduleExtend = () => {
        if (voice.released || !this.ctx) return;
        const delayMs = Math.max(40, Math.round((nextSwitchAt - this.ctx.currentTime - 0.16) * 1000));
        voice.timerId = setTimeout(() => {
          if (voice.released || !this.ctx) return;
          const sw = Math.max(this.ctx.currentTime + 0.02, nextSwitchAt);
          // 当前段平滑淡出，下一段从平稳延音区无缝淡入接棒
          try {
            curSeg.segGain.gain.setValueAtTime(1.0, sw);
            curSeg.segGain.gain.linearRampToValueAtTime(0.0001, sw + xfade);
            curSeg.src.stop(sw + xfade + 0.02);
          } catch (_) {}
          curSeg = addSegment(sw, loopStart, true);
          nextSwitchAt = sw + span - xfade;
          scheduleExtend();
        }, delayMs);
      };

      scheduleExtend();
    }

    /** 互动圆盘/键盘松开：笛子立即柔和收尾淡出，尤克里里保持自然余韵 */
    noteOff(instrument, keyRaw) {
      if (instrument === 'uke') return;
      const key = String(keyRaw || '').toUpperCase();
      const voice = this._heldFluteVoices[key];
      if (!voice) return;
      delete this._heldFluteVoices[key];
      this._releaseHeldVoice(voice, 0.075, 0.095);
    }

    /** 释放全部按住中的笛子音（切窗口、切乐器或急停时调用，防粘键） */
    releaseAllHeld() {
      const keys = Object.keys(this._heldFluteVoices);
      for (const k of keys) {
        const v = this._heldFluteVoices[k];
        delete this._heldFluteVoices[k];
        this._releaseHeldVoice(v, 0.04, 0);
      }
    }

    /** 单次点按圆盘试音（兼容旧调用） */
    playInteractive(instrument, key) {
      const ctx = this._ensureCtx();
      if (!ctx) return;
      if (instrument === 'uke') {
        this.triggerUkulele(key, ctx.currentTime, 2.0, 1.0, false);
      } else {
        this.triggerFlute(key, ctx.currentTime, 0.55, 1.0, false);
      }
    }

    /** 按与后端演奏引擎 / .ps1 完全一致的规则编译时间轴事件（生效最短/最长按住、按时值、同拍错开、重按间隙） */
    _compileTimelineTrack(rawEvents, speed, playback, isFlute) {
      const pb = playback || {};
      const minPress = Math.max(15, Number(pb.min_press_ms ?? 35));
      const maxPress = Math.max(minPress, Number(pb.max_press_ms ?? 1200));
      const useNoteLen = pb.use_note_len !== undefined ? Boolean(pb.use_note_len) : true;
      const stagger = Math.max(0, Number(pb.chord_stagger_ms ?? 0));
      const retriggerGap = Math.max(0, Number(pb.retrigger_gap_ms ?? 20));

      const raw = (rawEvents || [])
        .filter((e) => !e.skipped)
        .map((e) => {
          const ms = (Number(e.ms) || 0) / speed;
          const rawDur = (Number(e.dur) || minPress) / speed;
          let dur;
          if (!useNoteLen) {
            dur = minPress;
          } else if (e.has_dur_ov || e.is_added) {
            // 逐音手工覆盖或新增音符保留其手工时值，不被全局上限意外截断
            dur = Math.max(15, rawDur);
          } else {
            dur = Math.max(minPress, Math.min(maxPress, rawDur));
          }
          return {
            ms,
            dur,
            key: String(e.key || '').toUpperCase(),
          };
        })
        .sort((a, b) => a.ms - b.ms);

      if (!raw.length) return [];

      // 1. 同拍多音错开 (chord_stagger_ms)
      let prevGroupMs = -1e9;
      let chordIdx = 0;
      const staggered = raw.map((n) => {
        if (Math.abs(n.ms - prevGroupMs) < 1.0) {
          chordIdx += 1;
        } else {
          prevGroupMs = n.ms;
          chordIdx = 0;
        }
        return {
          ms: n.ms + chordIdx * stagger,
          dur: n.dur,
          key: n.key,
        };
      });

      // 2. 同键重按前提前松开最小间隙 (retrigger_gap_ms)
      const lastByKey = {};
      const out = [];
      for (const n of staggered) {
        const rec = { ms: n.ms, end: n.ms + n.dur, dur: n.dur, key: n.key };
        const prev = lastByKey[n.key];
        if (prev && prev.end > rec.ms - retriggerGap) {
          prev.end = Math.max(prev.ms + 15, rec.ms - retriggerGap);
          prev.dur = Math.max(15, prev.end - prev.ms);
        }
        lastByKey[n.key] = rec;
        out.push(rec);
      }
      out.sort((a, b) => a.ms - b.ms);
      return out;
    }

    /** 载入编排事件并开始时间轴试听 */
    startTimeline({
      fluteEvents = [],
      ukeEvents = [],
      speed = 1.0,
      playback = null,
      flutePlayback = null,
      ukePlayback = null,
      mode = 'duet',
      startAtMs = 0,
    }) {
      this.stop(true);
      const ctx = this._ensureCtx();
      if (!ctx) return false;
      if (!(this.hasRealSamples('flute') && this.hasRealSamples('uke'))) {
        this.preloadSamples('startTimeline');
      }

      const basePb = playback || {};
      const fPb = flutePlayback || basePb;
      const uPb = ukePlayback || basePb;
      this.speed = Math.max(0.25, Number(speed || basePb.speed) || 1.0);
      this.mode = mode;

      this.fluteEvents = this._compileTimelineTrack(fluteEvents, this.speed, fPb, true);
      this.ukeEvents = this._compileTimelineTrack(ukeEvents, this.speed, uPb, false);

      const fEnd = this.fluteEvents.length ? Math.max(...this.fluteEvents.map((e) => e.ms + e.dur)) : 0;
      const uEnd = this.ukeEvents.length ? Math.max(...this.ukeEvents.map((e) => e.ms + e.dur)) : 0;
      if (mode === 'flute') this.totalMs = fEnd;
      else if (mode === 'uke') this.totalMs = uEnd;
      else this.totalMs = Math.max(fEnd, uEnd);

      if (this.totalMs <= 0) {
        return false;
      }

      audioLog('info', '开始时间轴试听', {
        mode,
        fluteEvents: this.fluteEvents.length,
        ukeEvents: this.ukeEvents.length,
        playback: {
          speed: this.speed,
          use_note_len: fPb.use_note_len !== undefined ? Boolean(fPb.use_note_len) : true,
          min_press_ms: Number(fPb.min_press_ms ?? 35),
          max_press_ms: Number(fPb.max_press_ms ?? 1200),
          chord_stagger_ms: Number(fPb.chord_stagger_ms ?? 0),
          retrigger_gap_ms: Number(fPb.retrigger_gap_ms ?? 20),
        },
        samples: { flute: `${this.sampleCount.flute}/7`, uke: `${this.sampleCount.uke}/7` },
        ctxState: ctx.state,
      });

      const offset = Math.max(0, Math.min(this.totalMs - 10, startAtMs));
      this._offsetMs = offset;
      this._startCtxTime = ctx.currentTime - offset / 1000.0;
      this._scheduledIdxFlute = this.fluteEvents.findIndex((e) => e.ms >= offset - 5);
      if (this._scheduledIdxFlute < 0) this._scheduledIdxFlute = this.fluteEvents.length;
      this._scheduledIdxUke = this.ukeEvents.findIndex((e) => e.ms >= offset - 5);
      if (this._scheduledIdxUke < 0) this._scheduledIdxUke = this.ukeEvents.length;

      this._activeVisuals = [];
      this.isPlaying = true;
      this.isPaused = false;
      this._pausedMs = offset;
      if (this._callbacks.onStateChange) {
        this._callbacks.onStateChange(true, this.mode, { paused: false, curMs: offset });
      }

      const lookaheadMs = 160;
      const scheduleTick = () => {
        if (!this.isPlaying || !this.ctx) return;
        const curMs = (this.ctx.currentTime - this._startCtxTime) * 1000.0;
        const horizonMs = curMs + lookaheadMs;

        if (this.mode === 'duet' || this.mode === 'flute') {
          while (this._scheduledIdxFlute < this.fluteEvents.length && this.fluteEvents[this._scheduledIdxFlute].ms <= horizonMs) {
            const ev = this.fluteEvents[this._scheduledIdxFlute++];
            const when = this._startCtxTime + ev.ms / 1000.0;
            const durSec = ev.dur / 1000.0;
            this.triggerFlute(ev.key, when, durSec, this.mode === 'duet' ? 1.0 : 1.05, true);
            this._activeVisuals.push({
              start: when,
              end: when + Math.max(0.09, durSec),
              inst: 'flute',
              key: ev.key,
            });
          }
        }

        if (this.mode === 'duet' || this.mode === 'uke') {
          while (this._scheduledIdxUke < this.ukeEvents.length && this.ukeEvents[this._scheduledIdxUke].ms <= horizonMs) {
            const ev = this.ukeEvents[this._scheduledIdxUke++];
            const when = this._startCtxTime + ev.ms / 1000.0;
            const durSec = ev.dur / 1000.0;
            this.triggerUkulele(ev.key, when, durSec, this.mode === 'duet' ? 0.88 : 1.0, true);
            this._activeVisuals.push({
              start: when,
              end: when + Math.max(0.14, Math.min(0.42, durSec)),
              inst: 'uke',
              key: ev.key,
            });
          }
        }

        if (curMs >= this.totalMs + 220) {
          this.stop(false);
        }
      };

      scheduleTick();
      this._schedulerTimer = setInterval(scheduleTick, 45);

      const visualTick = () => {
        if (!this.isPlaying || !this.ctx) return;
        const now = this.ctx.currentTime;
        const curMs = Math.max(0, Math.min(this.totalMs, (now - this._startCtxTime) * 1000.0));

        this._activeVisuals = this._activeVisuals.filter((v) => v.end > now);
        const activeFlute = [];
        const activeUke = [];
        for (const v of this._activeVisuals) {
          if (v.start <= now && v.end > now) {
            if (v.inst === 'flute') activeFlute.push(v.key);
            else activeUke.push(v.key);
          }
        }
        if (this._callbacks.onProgress) {
          this._callbacks.onProgress(curMs, this.totalMs);
        }
        if (this._callbacks.onActiveKeys) {
          this._callbacks.onActiveKeys(activeFlute, activeUke);
        }
        this._rafId = requestAnimationFrame(visualTick);
      };
      this._rafId = requestAnimationFrame(visualTick);
      return true;
    }

    getCurrentMs() {
      if (this.isPlaying && this.ctx) {
        return Math.max(0, Math.min(this.totalMs, (this.ctx.currentTime - this._startCtxTime) * 1000.0));
      }
      return this.isPaused ? Math.max(0, Math.min(this.totalMs, this._pausedMs || 0)) : 0;
    }

    _haltPlaybackLoops() {
      if (this._schedulerTimer) {
        clearInterval(this._schedulerTimer);
        this._schedulerTimer = null;
      }
      if (this._rafId) {
        cancelAnimationFrame(this._rafId);
        this._rafId = null;
      }
      this._silenceTimelineVoices();
      this.releaseAllHeld();
      this._activeVisuals = [];
      if (this._callbacks.onActiveKeys) {
        this._callbacks.onActiveKeys([], []);
      }
    }

    pause() {
      if (!this.isPlaying) return false;
      const pausedMs = this.getCurrentMs();
      this.isPlaying = false;
      this.isPaused = true;
      this._pausedMs = pausedMs;
      this._haltPlaybackLoops();
      if (this._callbacks.onStateChange) {
        this._callbacks.onStateChange(false, this.mode, { paused: true, curMs: pausedMs });
      }
      return true;
    }

    stop(silent = false) {
      const wasActive = this.isPlaying || this.isPaused;
      this.isPlaying = false;
      this.isPaused = false;
      this._pausedMs = 0;
      this._haltPlaybackLoops();
      if (!silent && wasActive && this._callbacks.onStateChange) {
        this._callbacks.onStateChange(false, this.mode, { paused: false, curMs: 0 });
      }
    }
  }

  const engine = new StarValleyAudioEngine();
  global.StarValleyAudio = engine;
  // 页面就绪后立即后台预解码全部 14 个游戏原声采样
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', () => engine.preloadSamples('domcontentloaded'), { once: true });
    } else {
      engine.preloadSamples('script-defer');
    }
  }
})(window);

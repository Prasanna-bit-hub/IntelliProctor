// Microphone analysis with the Web Audio API: loudness (RMS) and how much of the energy sits in
// the human voice band. Nothing is recorded or uploaded.
import { isSpeechLike, rms, voiceBandRatio } from "../engine/signals.js";

export function createAudioMonitor(stream, det) {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  const ctx = new AudioCtx();
  const source = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 2048;
  analyser.smoothingTimeConstant = 0.3;
  source.connect(analyser); // not connected to the speakers

  const time = new Float32Array(analyser.fftSize);
  const freqDb = new Float32Array(analyser.frequencyBinCount);
  const power = new Float32Array(analyser.frequencyBinCount);
  const binHz = ctx.sampleRate / analyser.fftSize;
  let floor = 0.003;

  function sample() {
    analyser.getFloatTimeDomainData(time);
    analyser.getFloatFrequencyData(freqDb);
    for (let i = 0; i < freqDb.length; i += 1) {
      power[i] = Number.isFinite(freqDb[i]) ? 10 ** (freqDb[i] / 10) : 0;
    }
    return { level: rms(time), voiceRatio: voiceBandRatio(power, binHz, det.audio_band_hz) };
  }

  return {
    /** Browsers start audio suspended until a user gesture; call from a click handler. */
    async resume() {
      if (ctx.state === "suspended") await ctx.resume();
      return ctx.state;
    },
    sample,
    /** Measure the room's background level (median RMS) for `ms`. */
    async calibrate(ms = 2000) {
      this.resume().catch(() => {}); // never wait: resume() stays pending without a user gesture
      const levels = [];
      const end = performance.now() + ms;
      while (performance.now() < end) {
        levels.push(sample().level);
        await new Promise((r) => setTimeout(r, 50));
      }
      levels.sort((a, b) => a - b);
      floor = Math.max(levels[levels.length >> 1] ?? floor, 0.002);
      return floor;
    },
    /** Sample once and report whether the sound is sustained-speech-like (rule engine adds time). */
    check() {
      const s = sample();
      const speech = isSpeechLike(s, floor, det);
      // Track slow changes in background noise, but never learn from speech itself.
      if (!speech) floor = Math.max(0.002, floor * 0.995 + s.level * 0.005);
      return { ...s, floor, speech };
    },
    get floor() {
      return floor;
    },
    close() {
      source.disconnect();
      ctx.close();
    },
  };
}

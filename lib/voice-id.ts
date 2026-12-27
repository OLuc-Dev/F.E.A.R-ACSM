// Voice ID, the honest local version: no speaker-recognition model, no new
// dependency, nothing leaves the PC. Each sentence the microphone already
// captured is reduced, here in the browser, to a small voice fingerprint —
// median pitch, pitch spread, and how the energy sits across frequency
// bands — and compared with a profile built from the owner's own sentences
// (kept in localStorage, never the audio). It tells voices apart well
// enough to ignore another person in the room; it is NOT authentication:
// a similar voice, a recording, or a bad microphone can fool it.

const ON_KEY = "fear.voice.id";
const PROFILE_KEY = "fear.voice.profile";

/** Sentences that build the profile before it starts judging (owner speaks). */
export const ENROLL_SENTENCES = 3;
/** Cosine similarity at or above this counts as the owner's voice. */
export const VOICE_MATCH_THRESHOLD = 0.86;

export interface VoiceProfile {
  /** Mean fingerprint vector. */
  vector: number[];
  /** Sentences folded into it so far. */
  count: number;
}

export function loadVoiceId(): boolean {
  try {
    return window.localStorage.getItem(ON_KEY) === "on";
  } catch {
    return false;
  }
}

export function saveVoiceId(on: boolean): void {
  try {
    window.localStorage.setItem(ON_KEY, on ? "on" : "off");
  } catch {
    // Storage unavailable: the choice lasts for this session.
  }
}

export function loadVoiceProfile(): VoiceProfile | null {
  try {
    const raw = window.localStorage.getItem(PROFILE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as VoiceProfile;
    if (!Array.isArray(parsed.vector) || typeof parsed.count !== "number") return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveVoiceProfile(profile: VoiceProfile | null): void {
  try {
    if (profile) window.localStorage.setItem(PROFILE_KEY, JSON.stringify(profile));
    else window.localStorage.removeItem(PROFILE_KEY);
  } catch {
    // Storage unavailable: the profile lasts for this session.
  }
}

/** Samples + rate from our own mono 16-bit PCM WAV (lib/voice-stream). */
export function decodeWav(buffer: ArrayBuffer): { samples: Float32Array; sampleRate: number } | null {
  if (buffer.byteLength < 44) return null;
  const view = new DataView(buffer);
  const tag = (offset: number) =>
    String.fromCharCode(
      view.getUint8(offset),
      view.getUint8(offset + 1),
      view.getUint8(offset + 2),
      view.getUint8(offset + 3),
    );
  if (tag(0) !== "RIFF" || tag(8) !== "WAVE") return null;
  const sampleRate = view.getUint32(24, true);
  // Find the data chunk (fmt may carry extra bytes in other encoders).
  let offset = 12;
  while (offset + 8 <= buffer.byteLength) {
    const size = view.getUint32(offset + 4, true);
    if (tag(offset) === "data") {
      const count = Math.min(size, buffer.byteLength - offset - 8) >> 1;
      const samples = new Float32Array(count);
      for (let i = 0; i < count; i++) samples[i] = view.getInt16(offset + 8 + i * 2, true) / 0x8000;
      return { samples, sampleRate };
    }
    offset += 8 + size + (size % 2);
  }
  return null;
}

const BANDS = [120, 240, 480, 960, 1920, 3840];

/** Pitch of one frame by autocorrelation, or 0 when it isn't clearly voiced. */
function framePitch(frame: Float32Array, sampleRate: number): number {
  const minLag = Math.floor(sampleRate / 400);
  const maxLag = Math.min(frame.length - 1, Math.ceil(sampleRate / 65));
  let bestLag = 0;
  let best = 0;
  let energy = 0;
  for (const value of frame) energy += value * value;
  if (energy <= 0) return 0;
  for (let lag = minLag; lag <= maxLag; lag++) {
    let sum = 0;
    for (let i = 0; i + lag < frame.length; i++) sum += frame[i] * frame[i + lag];
    const score = sum / energy;
    if (score > best) {
      best = score;
      bestLag = lag;
    }
  }
  return best > 0.45 && bestLag > 0 ? sampleRate / bestLag : 0;
}

/** Energy near one frequency (Goertzel), relative and cheap. */
function bandEnergy(frame: Float32Array, sampleRate: number, freq: number): number {
  const omega = (2 * Math.PI * freq) / sampleRate;
  const coeff = 2 * Math.cos(omega);
  let s0 = 0;
  let s1 = 0;
  let s2 = 0;
  for (const value of frame) {
    s0 = value + coeff * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  return Math.max(0, s1 * s1 + s2 * s2 - coeff * s1 * s2);
}

/**
 * The fingerprint of one sentence, or null when there isn't enough voiced
 * speech to judge (too short, mostly silence/noise) — callers let those
 * through rather than locking the owner out.
 */
export function voiceFingerprint(samples: Float32Array, sampleRate: number): number[] | null {
  const frameSize = Math.round(sampleRate * 0.032);
  const pitches: number[] = [];
  const bands = BANDS.map(() => 0);
  let voiced = 0;
  let crossings = 0;
  let counted = 0;
  for (let start = 0; start + frameSize <= samples.length; start += frameSize) {
    const frame = samples.subarray(start, start + frameSize);
    let sum = 0;
    for (const value of frame) sum += value * value;
    const rms = Math.sqrt(sum / frame.length);
    if (rms < 0.015) continue; // silence between words
    const pitch = framePitch(frame, sampleRate);
    if (!pitch) continue;
    voiced++;
    pitches.push(Math.log(pitch));
    BANDS.forEach((freq, i) => {
      bands[i] += bandEnergy(frame, sampleRate, freq);
    });
    for (let i = 1; i < frame.length; i++) {
      if (frame[i - 1] < 0 !== frame[i] < 0) crossings++;
      counted++;
    }
  }
  if (voiced < 6) return null; // under ~200 ms of voiced speech
  pitches.sort((a, b) => a - b);
  const medianPitch = pitches[Math.floor(pitches.length / 2)];
  const spread = pitches[Math.floor(pitches.length * 0.75)] - pitches[Math.floor(pitches.length * 0.25)];
  const totalBand = bands.reduce((a, b) => a + b, 0) || 1;
  // Pitch carries the identity; band shape and roughness support it. Scaled
  // so no single feature drowns the others in the cosine.
  // Centered on a typical voice so the cosine measures difference from the
  // average speaker, not the large shared offset every voice has.
  return [
    (medianPitch - Math.log(140)) * 3,
    spread * 2,
    ...(counted ? [(crossings / counted - 0.08) * 6] : [0]),
    ...bands.map((energy) => (Math.max(-6, Math.log(energy / totalBand + 1e-6)) + 3) * 0.5),
  ];
}

export function voiceSimilarity(a: number[], b: number[]): number {
  if (a.length !== b.length || a.length === 0) return 0;
  let dot = 0;
  let normA = 0;
  let normB = 0;
  for (let i = 0; i < a.length; i++) {
    dot += a[i] * b[i];
    normA += a[i] * a[i];
    normB += b[i] * b[i];
  }
  if (!normA || !normB) return 0;
  return dot / (Math.sqrt(normA) * Math.sqrt(normB));
}

export type VoiceDecision =
  | { accept: true; profile: VoiceProfile; enrolled: boolean }
  | { accept: false; profile: VoiceProfile; score: number };

/**
 * Judge one sentence against the profile. While enrolling (first sentences
 * after switching it on) everything is accepted and folded in — switch it
 * on alone in the room. Once judging, a clear match is accepted and folded
 * in slowly (the voice drifts with the hour); a clear mismatch is refused
 * and never folded in, so another person can't train their way in.
 */
export function judgeVoice(profile: VoiceProfile | null, fingerprint: number[] | null): VoiceDecision {
  if (!fingerprint) {
    // Not enough voice to judge: let it through, learn nothing.
    return { accept: true, profile: profile ?? { vector: [], count: 0 }, enrolled: false };
  }
  if (!profile || profile.count < ENROLL_SENTENCES || profile.vector.length !== fingerprint.length) {
    const count = profile && profile.vector.length === fingerprint.length ? profile.count : 0;
    const vector = fingerprint.map((value, i) =>
      count ? (profile!.vector[i] * count + value) / (count + 1) : value,
    );
    return { accept: true, profile: { vector, count: count + 1 }, enrolled: true };
  }
  const score = voiceSimilarity(profile.vector, fingerprint);
  if (score < VOICE_MATCH_THRESHOLD) return { accept: false, profile, score };
  // Slow adaptation, capped weight so one odd sentence can't move it much.
  const weight = Math.min(profile.count, 20);
  const vector = fingerprint.map((value, i) => (profile.vector[i] * weight + value) / (weight + 1));
  return { accept: true, profile: { vector, count: profile.count + 1 }, enrolled: false };
}

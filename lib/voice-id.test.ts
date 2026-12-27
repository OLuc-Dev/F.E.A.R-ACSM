import { describe, expect, it } from "vitest";

import { encodeWav } from "@/lib/voice-stream";
import {
  decodeWav,
  ENROLL_SENTENCES,
  judgeVoice,
  voiceFingerprint,
  voiceSimilarity,
  type VoiceProfile,
} from "@/lib/voice-id";

const RATE = 16_000;

/** A synthetic voiced sentence: harmonics of `pitch`, gently wobbling. */
function voice(pitch: number, seconds = 1.2, bright = 0.4): Float32Array {
  const samples = new Float32Array(Math.round(RATE * seconds));
  for (let i = 0; i < samples.length; i++) {
    const t = i / RATE;
    const f = pitch * (1 + 0.03 * Math.sin(2 * Math.PI * 3 * t));
    const envelope = 0.7 + 0.3 * Math.sin(2 * Math.PI * 2.5 * t);
    samples[i] =
      envelope *
      0.35 *
      (Math.sin(2 * Math.PI * f * t) +
        bright * Math.sin(2 * Math.PI * 2 * f * t) +
        bright * 0.5 * Math.sin(2 * Math.PI * 3 * f * t));
  }
  return samples;
}

function fingerprint(pitch: number, bright?: number): number[] {
  const result = voiceFingerprint(voice(pitch, 1.2, bright), RATE);
  if (!result) throw new Error("expected a fingerprint");
  return result;
}

function enrolled(pitch: number): VoiceProfile {
  let profile: VoiceProfile | null = null;
  for (let i = 0; i < ENROLL_SENTENCES; i++) {
    const decision = judgeVoice(profile, fingerprint(pitch));
    if (!decision.accept) throw new Error("enrollment refused");
    profile = decision.profile;
  }
  return profile!;
}

describe("voice fingerprint", () => {
  it("round-trips through our WAV encoding", async () => {
    const blob = encodeWav([voice(120)], RATE);
    const decoded = decodeWav(await blob.arrayBuffer());
    expect(decoded?.sampleRate).toBe(RATE);
    expect(decoded && voiceFingerprint(decoded.samples, RATE)).not.toBeNull();
  });

  it("refuses silence and too-short audio", () => {
    expect(voiceFingerprint(new Float32Array(RATE), RATE)).toBeNull();
    expect(voiceFingerprint(voice(120, 0.05), RATE)).toBeNull();
    expect(decodeWav(new ArrayBuffer(10))).toBeNull();
  });

  it("same voice is far more similar than a different pitch", () => {
    const owner = fingerprint(115);
    expect(voiceSimilarity(owner, fingerprint(118))).toBeGreaterThan(0.95);
    expect(voiceSimilarity(owner, fingerprint(210, 0.8))).toBeLessThan(
      voiceSimilarity(owner, fingerprint(118)),
    );
  });
});

describe("judgeVoice", () => {
  it("enrolls the first sentences, then accepts the owner", () => {
    const profile = enrolled(115);
    expect(profile.count).toBe(ENROLL_SENTENCES);
    const decision = judgeVoice(profile, fingerprint(118));
    expect(decision.accept).toBe(true);
  });

  it("refuses a clearly different voice and learns nothing from it", () => {
    const profile = enrolled(110);
    const decision = judgeVoice(profile, fingerprint(230, 0.9));
    expect(decision.accept).toBe(false);
    expect(decision.profile).toBe(profile);
  });

  it("lets unjudgeable audio through without learning", () => {
    const profile = enrolled(115);
    const decision = judgeVoice(profile, null);
    expect(decision.accept).toBe(true);
    expect(decision.profile.count).toBe(profile.count);
  });
});

/**
 * Shared speech utility: speak text via Deepgram TTS (backend) with an
 * automatic fallback to the browser's free Web Speech API.
 *
 * Returns a promise that resolves when playback finishes (or fails), so
 * callers can chain "speak then start listening".
 */

import { fetchTTSAudio } from "../api";

let currentAudio: HTMLAudioElement | null = null;

/** Stop any in-progress speech (both Deepgram audio and browser TTS). */
export function stopSpeaking(): void {
  try {
    window.speechSynthesis?.cancel();
  } catch {
    /* ignore */
  }
  if (currentAudio) {
    currentAudio.pause();
    currentAudio = null;
  }
}

function speakBrowser(text: string): Promise<void> {
  return new Promise((resolve) => {
    const synth = window.speechSynthesis;
    if (!text || !synth) {
      resolve();
      return;
    }
    synth.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    const voices = synth.getVoices();
    const preferred =
      voices.find((v) => v.name.includes("Microsoft") || v.name.includes("Google")) ||
      voices.find((v) => v.lang.startsWith("en")) ||
      voices[0];
    if (preferred) utter.voice = preferred;
    utter.lang = "en-US";
    utter.onend = () => resolve();
    utter.onerror = () => resolve();
    synth.speak(utter);
  });
}

function playBase64Mp3(base64: string): Promise<void> {
  return new Promise((resolve) => {
    try {
      const audio = new Audio(`data:audio/mpeg;base64,${base64}`);
      currentAudio = audio;
      audio.onended = () => {
        if (currentAudio === audio) currentAudio = null;
        resolve();
      };
      audio.onerror = () => {
        if (currentAudio === audio) currentAudio = null;
        resolve();
      };
      audio.play().catch(() => {
        if (currentAudio === audio) currentAudio = null;
        resolve();
      });
    } catch {
      resolve();
    }
  });
}

/**
 * Speak `text`: try Deepgram (backend) first; if unavailable, use browser TTS.
 * Resolves when playback finishes.
 */
export async function speak(text: string): Promise<void> {
  const clean = (text || "").trim();
  if (!clean) return;

  const base64 = await fetchTTSAudio(clean);
  if (base64) {
    await playBase64Mp3(base64);
    return;
  }
  // Fallback: free browser voice.
  await speakBrowser(clean);
}

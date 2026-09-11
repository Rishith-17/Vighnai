/**
 * Generalized real-time voice loop (VAD-based), reusable across modes.
 *
 * Same continuous-conversation engine as useRealtimeConversation, but decoupled
 * from any specific endpoint:
 *  1. Mic stays open, VAD detects speech/silence
 *  2. After `silenceThreshold` ms of silence, the recorded audio is sent to the
 *     caller-provided `onAudio(blob)` handler
 *  3. `onAudio` may return text to speak (browser TTS); after speaking, listening
 *     resumes automatically
 *  4. Loop continues until `stop()` is called
 *
 * Callers control what happens with each audio blob (which endpoint, how to
 * update transcript, etc.), so this works for delivery, Q&A, and interviews.
 */

import { useState, useRef, useCallback, useEffect } from "react";
import { speak, stopSpeaking } from "../lib/speak";

export type VoiceState =
  | "idle"
  | "listening"
  | "recording"
  | "processing"
  | "speaking";

export interface OnAudioResult {
  /** Text for the AI to speak via browser TTS (optional). */
  speak?: string;
  /** If true, stop the loop after this turn (e.g. interview ended). */
  stop?: boolean;
}

interface UseRealtimeVoiceOptions {
  /** Handle a recorded audio segment. Return text to speak + whether to stop. */
  onAudio: (blob: Blob) => Promise<OnAudioResult | void>;
  /** ms of silence before auto-sending (default 1500). Use larger for monologues. */
  silenceThreshold?: number;
  /** minimum ms recorded before silence can trigger a send (default 600). */
  minRecordingTime?: number;
  /** speech-detection level threshold 0-1 (default 0.06). Higher = stricter. */
  speechLevel?: number;
  /** minimum ms of actual detected speech before a segment is accepted (default 400). */
  minSpeechMs?: number;
  /** whether to speak returned text via browser TTS (default true). */
  enableTTS?: boolean;
}

interface UseRealtimeVoiceReturn {
  state: VoiceState;
  audioLevel: number;
  error: string | null;
  start: () => Promise<void>;
  stop: () => void;
}

export function useRealtimeVoice({
  onAudio,
  silenceThreshold = 1500,
  minRecordingTime = 600,
  speechLevel = 0.06,
  minSpeechMs = 400,
  enableTTS = true,
}: UseRealtimeVoiceOptions): UseRealtimeVoiceReturn {
  const [state, setState] = useState<VoiceState>("idle");
  const [audioLevel, setAudioLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const streamRef = useRef<MediaStream | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const silenceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const levelFrameRef = useRef<number | null>(null);
  const recordingStartRef = useRef<number>(0);
  const isActiveRef = useRef(false);
  const onAudioRef = useRef(onAudio);
  // Tracks whether the *current* segment contained genuine speech, plus how
  // long that speech lasted — used to reject silence/noise-only segments so we
  // never send a random blip to STT when the user didn't actually speak.
  const hadSpeechRef = useRef(false);
  const speechMsRef = useRef(0);

  useEffect(() => { onAudioRef.current = onAudio; }, [onAudio]);

  const clearSilenceTimer = useCallback(() => {
    if (silenceTimerRef.current) {
      clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
  }, []);

  const stopLevelMonitoring = useCallback(() => {
    if (levelFrameRef.current) {
      cancelAnimationFrame(levelFrameRef.current);
      levelFrameRef.current = null;
    }
    setAudioLevel(0);
  }, []);

  const speakText = useCallback(async (text: string): Promise<void> => {
    if (!text || !enableTTS) return;
    setState("speaking");
    // Deepgram TTS with automatic browser-TTS fallback.
    await speak(text);
  }, [enableTTS]);

  const sendRecordedAudio = useCallback(async (blob: Blob) => {
    // Reject segments that don't contain genuine speech (silence/noise blips),
    // so we never send random input to STT when the user didn't actually speak.
    const hadSpeech = hadSpeechRef.current && speechMsRef.current >= minSpeechMs;
    if (blob.size < 2400 || !hadSpeech) {
      if (isActiveRef.current) startListening();
      return;
    }

    setState("processing");
    try {
      const result = (await onAudioRef.current(blob)) || {};
      if (result.stop) {
        return; // caller is ending the loop
      }
      if (result.speak && isActiveRef.current) {
        await speakText(result.speak);
      }
      if (isActiveRef.current) {
        setTimeout(() => startListening(), 250);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to process audio");
      if (isActiveRef.current) setTimeout(() => startListening(), 1000);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [speakText, minSpeechMs]);

  const startListening = useCallback(async () => {
    if (!isActiveRef.current) return;

    setState("listening");
    setError(null);
    chunksRef.current = [];
    // Reset per-segment speech tracking.
    hadSpeechRef.current = false;
    speechMsRef.current = 0;

    try {
      if (!streamRef.current || !streamRef.current.active) {
        streamRef.current = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      }
      const stream = streamRef.current;

      if (!audioContextRef.current || audioContextRef.current.state === "closed") {
        audioContextRef.current = new AudioContext();
      }
      const audioContext = audioContextRef.current;
      if (audioContext.state === "suspended") await audioContext.resume();

      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0.8;
      source.connect(analyser);
      analyserRef.current = analyser;

      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm";
      const recorder = new MediaRecorder(stream, { mimeType });
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = () => {
        const blob = new Blob(chunksRef.current, { type: mimeType });
        chunksRef.current = [];
        sendRecordedAudio(blob);
      };

      recorder.start(100);
      recordingStartRef.current = Date.now();

      const dataArray = new Uint8Array(analyser.frequencyBinCount);
      let speechDetected = false;
      let lastFrameTs = Date.now();

      const monitorAudio = () => {
        if (!isActiveRef.current || !analyserRef.current) return;
        analyserRef.current.getByteFrequencyData(dataArray);
        const average = dataArray.reduce((a, b) => a + b, 0) / dataArray.length;
        const normalized = average / 255;
        setAudioLevel(normalized);

        const now = Date.now();
        const dt = now - lastFrameTs;
        lastFrameTs = now;

        const isSpeaking = normalized > speechLevel;
        if (isSpeaking) {
          // Accumulate genuine speech time (require it to clear the bar).
          speechMsRef.current += dt;
          if (speechMsRef.current >= 120 && !speechDetected) {
            speechDetected = true;
            hadSpeechRef.current = true;
            setState("recording");
          }
          clearSilenceTimer();
        } else if (speechDetected) {
          if (!silenceTimerRef.current) {
            const elapsed = now - recordingStartRef.current;
            if (elapsed > minRecordingTime) {
              silenceTimerRef.current = setTimeout(() => {
                if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording") {
                  mediaRecorderRef.current.stop();
                }
                stopLevelMonitoring();
              }, silenceThreshold);
            }
          }
        }
        levelFrameRef.current = requestAnimationFrame(monitorAudio);
      };
      monitorAudio();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Microphone access failed");
      setState("idle");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [silenceThreshold, minRecordingTime, speechLevel, sendRecordedAudio, clearSilenceTimer, stopLevelMonitoring]);

  const start = useCallback(async () => {
    isActiveRef.current = true;
    setError(null);
    await startListening();
  }, [startListening]);

  const stop = useCallback(() => {
    isActiveRef.current = false;
    clearSilenceTimer();
    stopLevelMonitoring();
    if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording") {
      mediaRecorderRef.current.stop();
    }
    stopSpeaking();
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    if (audioContextRef.current) {
      audioContextRef.current.close();
      audioContextRef.current = null;
    }
    setState("idle");
  }, [clearSilenceTimer, stopLevelMonitoring]);

  useEffect(() => {
    return () => {
      isActiveRef.current = false;
      if (streamRef.current) streamRef.current.getTracks().forEach((t) => t.stop());
      if (audioContextRef.current) audioContextRef.current.close();
      clearSilenceTimer();
      stopLevelMonitoring();
    };
  }, [clearSilenceTimer, stopLevelMonitoring]);

  return { state, audioLevel, error, start, stop };
}

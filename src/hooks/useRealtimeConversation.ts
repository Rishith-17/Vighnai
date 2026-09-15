/**
 * Real-time Conversation Hook
 * 
 * Implements continuous voice conversation:
 * 1. Mic stays open after starting
 * 2. VAD (Voice Activity Detection) detects speech/silence
 * 3. After silence threshold (~1.5s), audio is automatically sent
 * 4. AI response plays via TTS
 * 5. After TTS ends, listening resumes
 * 6. Loop continues until stopped
 */

import { useState, useRef, useCallback, useEffect } from "react";
import { sendAudioMessage, type AdaptiveInterviewMessageResponse, type ConversationResponse } from "../api";
import type { ConversationalModeId } from "../modes";
import { speak } from "../lib/speak";

export type ConversationState = 
  | "idle"        // Not started
  | "listening"   // Mic open, waiting for speech
  | "recording"   // User is actively speaking
  | "processing"  // Sending audio to backend (STT → LLM → TTS)
  | "speaking"    // AI is speaking via TTS
  | "paused";     // Temporarily paused

export interface TranscriptEntry {
  role: "user" | "ai";
  text: string;
  timestamp: number;
}

interface UseRealtimeConversationOptions {
  sessionId: number | string | null;
  mode: ConversationalModeId;
  silenceThreshold?: number;  // ms of silence before sending (default 1500)
  minRecordingTime?: number;  // minimum ms to record (default 500)
  interviewAccessToken?: string;
  onResponse?: (response: ConversationResponse | AdaptiveInterviewMessageResponse) => void;
}

interface UseRealtimeConversationReturn {
  state: ConversationState;
  transcript: TranscriptEntry[];
  audioLevel: number;
  error: string | null;
  start: () => Promise<void>;
  stop: () => void;
}

export function shouldSubmitStoppedRecording(mode: ConversationalModeId, isActive: boolean): boolean {
  return isActive || mode !== "interview";
}

export function useRealtimeConversation({
  sessionId,
  mode,
  silenceThreshold = 1500,
  minRecordingTime = 500,
  interviewAccessToken,
  onResponse,
}: UseRealtimeConversationOptions): UseRealtimeConversationReturn {
  const [state, setState] = useState<ConversationState>("idle");
  const [transcript, setTranscript] = useState<TranscriptEntry[]>([]);
  const [audioLevel, setAudioLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);

  // Refs for audio management
  const streamRef = useRef<MediaStream | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const silenceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const levelFrameRef = useRef<number | null>(null);
  const recordingStartRef = useRef<number>(0);
  const isActiveRef = useRef(false);
  const stateRef = useRef<ConversationState>("idle");
  const ttsAudioRef = useRef<HTMLAudioElement | null>(null);

  // Keep stateRef in sync
  useEffect(() => { stateRef.current = state; }, [state]);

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

  // Process and send the recorded audio
  const sendRecordedAudio = useCallback(async (blob: Blob) => {
    if (blob.size < 2400) {
      // Too small, probably just noise — resume listening
      if (isActiveRef.current) startListening();
      return;
    }

    setState("processing");

    try {
      const response = await sendAudioMessage(blob, sessionId, mode, interviewAccessToken);

      // If STT heard nothing meaningful, don't treat it as a turn — just
      // resume listening. Prevents responding to silence/background noise.
      if (!response.user_text || !response.user_text.trim()) {
        if (isActiveRef.current) startListening();
        return;
      }

      onResponse?.(response);

      // Add user text to transcript
      setTranscript(prev => [...prev, {
        role: "user",
        text: response.user_text,
        timestamp: Date.now(),
      }]);

      // Add AI response to transcript
      if (response.response_text) {
        setTranscript(prev => [...prev, {
          role: "ai",
          text: response.response_text,
          timestamp: Date.now(),
        }]);
      }

      // Play TTS audio — use local speech (free) or base64 audio (if provided)
      if (response.audio_base64 && isActiveRef.current) {
        await playTTSAudio(response.audio_base64);
      } else if (response.response_text && isActiveRef.current) {
        await speakLocal(response.response_text);
      } else if (isActiveRef.current) {
        // No audio to play, resume listening
        startListening();
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Failed to process audio";
      setError(msg);
      // Resume listening despite error
      if (isActiveRef.current) {
        setTimeout(() => startListening(), 1000);
      }
    }
  }, [sessionId, mode, interviewAccessToken, onResponse]);

  // Speak text using browser's local TTS (free, no API cost)
  // Speak the AI response using Deepgram TTS (with automatic browser fallback),
  // then resume listening.
  const speakLocal = useCallback(async (text: string) => {
    setState("speaking");
    await speak(text);
    if (isActiveRef.current) {
      // Small delay before resuming to avoid picking up the tail of playback.
      setTimeout(() => startListening(), 300);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Legacy: Play TTS from base64 audio (kept as fallback if Sarvam TTS is re-enabled)
  const playTTSAudio = useCallback(async (base64Audio: string) => {
    setState("speaking");

    return new Promise<void>((resolve) => {
      const audio = new Audio(`data:audio/wav;base64,${base64Audio}`);
      ttsAudioRef.current = audio;

      audio.onended = () => {
        ttsAudioRef.current = null;
        resolve();
        if (isActiveRef.current) {
          setTimeout(() => startListening(), 300);
        }
      };

      audio.onerror = () => {
        ttsAudioRef.current = null;
        resolve();
        if (isActiveRef.current) startListening();
      };

      audio.play().catch(() => {
        resolve();
        if (isActiveRef.current) startListening();
      });
    });
  }, []);

  // Start listening (open mic, monitor audio levels, detect speech)
  const startListening = useCallback(async () => {
    if (!isActiveRef.current) return;
    
    setState("listening");
    setError(null);
    chunksRef.current = [];

    try {
      // Microphone APIs are restricted to HTTPS on phones (localhost is the
      // desktop-only exception). Guard the capability before requesting it.
      if (!globalThis.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
        throw new Error(
          "Microphone access is unavailable in this browser connection. Check microphone permission and try again.",
        );
      }
      if (!streamRef.current || !streamRef.current.active) {
        streamRef.current = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      }

      const stream = streamRef.current;

      // Set up audio analysis for VAD
      if (!audioContextRef.current || audioContextRef.current.state === 'closed') {
        audioContextRef.current = new AudioContext();
      }
      const audioContext = audioContextRef.current;
      
      if (audioContext.state === 'suspended') {
        await audioContext.resume();
      }

      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0.8;
      source.connect(analyser);
      analyserRef.current = analyser;

      // Create media recorder
      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm";

      const recorder = new MediaRecorder(stream, { mimeType });
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) {
          chunksRef.current.push(e.data);
        }
      };

      recorder.onstop = () => {
        const blob = new Blob(chunksRef.current, { type: mimeType });
        chunksRef.current = [];
        // stop() discards partial Mulaqat capture so End/Exit cannot create a
        // late protected turn. Generic modes preserve their existing flush-on-end behavior.
        if (!shouldSubmitStoppedRecording(mode, isActiveRef.current)) return;
        void sendRecordedAudio(blob);
      };

      // Start recording immediately
      recorder.start(100);
      recordingStartRef.current = Date.now();

      // Start monitoring audio level + VAD
      const dataArray = new Uint8Array(analyser.frequencyBinCount);
      let speechDetected = false;

      function monitorAudio() {
        if (!isActiveRef.current || !analyserRef.current) return;

        analyserRef.current.getByteFrequencyData(dataArray);
        const average = dataArray.reduce((a, b) => a + b, 0) / dataArray.length;
        const normalizedLevel = average / 255;
        setAudioLevel(normalizedLevel);

        const isSpeaking = normalizedLevel > 0.04; // Threshold for speech detection

        if (isSpeaking) {
          // Speech detected
          if (!speechDetected) {
            speechDetected = true;
            setState("recording");
          }
          // Clear silence timer — user is still talking
          clearSilenceTimer();
        } else if (speechDetected) {
          // Silence after speech — start silence countdown
          if (!silenceTimerRef.current) {
            const elapsed = Date.now() - recordingStartRef.current;
            if (elapsed > minRecordingTime) {
              silenceTimerRef.current = setTimeout(() => {
                // Silence threshold reached — stop recording and send
                if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording") {
                  mediaRecorderRef.current.stop();
                }
                stopLevelMonitoring();
              }, silenceThreshold);
            }
          }
        }

        levelFrameRef.current = requestAnimationFrame(monitorAudio);
      }

      monitorAudio();

    } catch (err) {
      const msg = err instanceof Error ? err.message : "Microphone access failed";
      setError(msg);
      setState("idle");
    }
  }, [silenceThreshold, minRecordingTime, sendRecordedAudio, clearSilenceTimer, stopLevelMonitoring]);

  // Start conversation
  const start = useCallback(async () => {
    isActiveRef.current = true;
    setTranscript([]);
    setError(null);
    await startListening();
  }, [startListening]);

  // Stop conversation
  const stop = useCallback(() => {
    isActiveRef.current = false;
    clearSilenceTimer();
    stopLevelMonitoring();

    // Stop recorder
    if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording") {
      mediaRecorderRef.current.stop();
    }

    // Stop local TTS
    window.speechSynthesis.cancel();

    // Stop audio element TTS
    if (ttsAudioRef.current) {
      ttsAudioRef.current.pause();
      ttsAudioRef.current = null;
    }

    // Stop mic stream
    if (streamRef.current) {
      streamRef.current.getTracks().forEach(track => track.stop());
      streamRef.current = null;
    }

    // Close audio context
    if (audioContextRef.current) {
      audioContextRef.current.close();
      audioContextRef.current = null;
    }

    setState("idle");
  }, [clearSilenceTimer, stopLevelMonitoring]);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      isActiveRef.current = false;
      if (streamRef.current) {
        streamRef.current.getTracks().forEach(track => track.stop());
      }
      if (audioContextRef.current) {
        audioContextRef.current.close();
      }
      clearSilenceTimer();
      stopLevelMonitoring();
    };
  }, [clearSilenceTimer, stopLevelMonitoring]);

  return { state, transcript, audioLevel, error, start, stop };
}

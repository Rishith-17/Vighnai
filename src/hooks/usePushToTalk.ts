/**
 * Push-to-talk recorder with a completion callback.
 *
 * Unlike useAudioRecorder (which stores the blob in state), this hook invokes
 * an onComplete(blob) callback as soon as recording stops. That makes it easy
 * for document-driven views (presentation delivery, resume interview answers)
 * to immediately upload the captured audio without extra effect wiring.
 */

import { useState, useRef, useCallback, useEffect } from "react";

export type PushToTalkStatus = "idle" | "recording" | "processing";

interface UsePushToTalkOptions {
  onComplete: (blob: Blob) => void | Promise<void>;
  minBlobBytes?: number; // ignore tiny/noise blobs (default 2500)
  minDurationMs?: number; // minimum recording length before stop is honored (default 700)
}

interface UsePushToTalkReturn {
  status: PushToTalkStatus;
  audioLevel: number;
  error: string | null;
  start: () => Promise<void>;
  stop: () => void;
  setProcessing: (processing: boolean) => void;
}

export function usePushToTalk({
  onComplete,
  minBlobBytes = 2500,
  minDurationMs = 700,
}: UsePushToTalkOptions): UsePushToTalkReturn {
  const [status, setStatus] = useState<PushToTalkStatus>("idle");
  const [audioLevel, setAudioLevel] = useState(0);
  const [error, setError] = useState<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const animFrameRef = useRef<number | null>(null);
  const startTimeRef = useRef<number>(0);
  const onCompleteRef = useRef(onComplete);

  // Keep the latest callback without re-creating start()
  useEffect(() => {
    onCompleteRef.current = onComplete;
  }, [onComplete]);

  const cleanup = useCallback(() => {
    if (animFrameRef.current) {
      cancelAnimationFrame(animFrameRef.current);
      animFrameRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    if (audioContextRef.current && audioContextRef.current.state !== "closed") {
      audioContextRef.current.close().catch(() => {});
    }
    audioContextRef.current = null;
    analyserRef.current = null;
    setAudioLevel(0);
  }, []);

  useEffect(() => cleanup, [cleanup]);

  const start = useCallback(async () => {
    try {
      setError(null);
      chunksRef.current = [];

      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      streamRef.current = stream;

      const audioContext = new AudioContext();
      audioContextRef.current = audioContext;
      const source = audioContext.createMediaStreamSource(stream);
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 256;
      source.connect(analyser);
      analyserRef.current = analyser;

      const dataArray = new Uint8Array(analyser.frequencyBinCount);
      const updateLevel = () => {
        if (!analyserRef.current) return;
        analyserRef.current.getByteFrequencyData(dataArray);
        const avg = dataArray.reduce((a, b) => a + b, 0) / dataArray.length;
        setAudioLevel(avg / 255);
        animFrameRef.current = requestAnimationFrame(updateLevel);
      };
      updateLevel();

      const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
        ? "audio/webm;codecs=opus"
        : "audio/webm";
      const recorder = new MediaRecorder(stream, { mimeType });
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) chunksRef.current.push(e.data);
      };

      recorder.onstop = async () => {
        // Give the final dataavailable event a tick to land before building.
        await new Promise((r) => setTimeout(r, 0));
        const blob = new Blob(chunksRef.current, { type: mimeType });
        chunksRef.current = [];
        cleanup();

        // eslint-disable-next-line no-console
        console.log("[usePushToTalk] segment blob size:", blob.size, "bytes");

        if (blob.size < minBlobBytes) {
          // Too small — treat as no input, return to idle
          console.warn("[usePushToTalk] blob below min size", minBlobBytes);
          setStatus("idle");
          return;
        }

        setStatus("processing");
        try {
          await onCompleteRef.current(blob);
        } finally {
          setStatus((s) => (s === "processing" ? "idle" : s));
        }
      };

      // Use a timeslice so audio data accumulates during recording. A single
      // final chunk can be lost if the stream is torn down too quickly; the
      // blob is still assembled into one complete WebM at stop().
      recorder.start(250);
      startTimeRef.current = Date.now();
      setStatus("recording");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Failed to access microphone";
      setError(message);
      setStatus("idle");
      cleanup();
    }
  }, [cleanup, minBlobBytes]);

  const stop = useCallback(() => {
    const rec = mediaRecorderRef.current;
    if (!rec || rec.state !== "recording") return;

    const elapsed = Date.now() - startTimeRef.current;
    const doStop = () => {
      if (rec.state === "recording") {
        try { rec.requestData(); } catch { /* not all browsers support */ }
        rec.stop();
      }
    };
    // Ensure a minimum capture duration so the container is complete.
    if (elapsed < minDurationMs) {
      setTimeout(doStop, minDurationMs - elapsed);
    } else {
      doStop();
    }
  }, [minDurationMs]);

  const setProcessing = useCallback((processing: boolean) => {
    setStatus(processing ? "processing" : "idle");
  }, []);

  return { status, audioLevel, error, start, stop, setProcessing };
}

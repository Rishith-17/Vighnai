/**
 * Audio playback hook.
 * Plays audio blobs or URLs from TTS responses.
 */

import { useState, useRef, useCallback } from "react";

export type PlayerStatus = "idle" | "playing" | "ended";

interface UseAudioPlayerReturn {
  status: PlayerStatus;
  play: (audioData: Blob | ArrayBuffer | string) => void;
  stop: () => void;
  error: string | null;
}

export function useAudioPlayer(): UseAudioPlayerReturn {
  const [status, setStatus] = useState<PlayerStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);

  const cleanup = useCallback(() => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.removeAttribute("src");
      audioRef.current = null;
    }
    if (urlRef.current) {
      URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
    }
  }, []);

  const play = useCallback(
    (audioData: Blob | ArrayBuffer | string) => {
      cleanup();
      setError(null);

      try {
        let url: string;

        if (typeof audioData === "string") {
          // It's already a URL or base64
          if (audioData.startsWith("data:") || audioData.startsWith("http")) {
            url = audioData;
          } else {
            // Assume base64 WAV
            url = `data:audio/wav;base64,${audioData}`;
          }
        } else if (audioData instanceof Blob) {
          url = URL.createObjectURL(audioData);
          urlRef.current = url;
        } else {
          // ArrayBuffer — wrap as blob
          const blob = new Blob([audioData], { type: "audio/wav" });
          url = URL.createObjectURL(blob);
          urlRef.current = url;
        }

        const audio = new Audio(url);
        audioRef.current = audio;

        audio.onplay = () => setStatus("playing");
        audio.onended = () => {
          setStatus("ended");
          cleanup();
        };
        audio.onerror = () => {
          setError("Failed to play audio");
          setStatus("idle");
          cleanup();
        };

        audio.play().catch((err) => {
          setError(err.message || "Playback failed");
          setStatus("idle");
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : "Audio playback error";
        setError(message);
        setStatus("idle");
      }
    },
    [cleanup]
  );

  const stop = useCallback(() => {
    cleanup();
    setStatus("idle");
  }, [cleanup]);

  return { status, play, stop, error };
}

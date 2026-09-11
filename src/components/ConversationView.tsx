/**
 * Real-time Conversation View
 * 
 * - One click to start → mic stays open
 * - VAD detects speech automatically
 * - AI responds when you pause
 * - Continuous loop: Listen → Speak → AI responds → Listen again
 * - Click End to stop
 */

import { useRef, useEffect, useState } from "react";
import { useRealtimeConversation, ConversationState } from "../hooks/useRealtimeConversation";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";

interface ConversationViewProps {
  sessionId: number | null;
  mode: string;
  onEnd: () => void;
}

export function ConversationView({ sessionId, mode, onEnd }: ConversationViewProps) {
  const { state, transcript, audioLevel, error, start, stop } = useRealtimeConversation({
    sessionId,
    mode,
    silenceThreshold: 1500,
    minRecordingTime: 600,
  });

  const [showIntro, setShowIntro] = useState(true);
  const transcriptEndRef = useRef<HTMLDivElement>(null);

  // Auto-scroll transcript
  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [transcript]);

  function handleEnd() {
    stop();
    onEnd();
  }

  const modeLabel = mode === "interview" ? "Interview" : mode === "confidence" ? "Confidence" : "Conversation";

  // Intro / "how it works" screen first.
  if (showIntro) {
    const introKey = mode === "interview" ? "interview" : mode === "confidence" ? "confidence" : "conversation";
    return (
      <ModeIntro
        content={MODE_INTROS[introKey]}
        accent={MODE_ACCENTS[introKey]}
        onExit={onEnd}
        onStart={() => {
          setShowIntro(false);
          start();
        }}
      />
    );
  }

  const hasTranscript = transcript.length > 0;

  return (
    <div className="live-view">
      {/* Header */}
      <div className="live-header">
        <div className="live-header-left">
          <h2>{modeLabel}</h2>
          <StatusIndicator state={state} />
        </div>
        <button className="end-btn" onClick={handleEnd}>End Session</button>
      </div>

      {/* Transcript (only shown once there's content) */}
      {hasTranscript && (
        <div className="live-transcript">
          {transcript.map((entry, i) => (
            <div key={i} className={`transcript-entry ${entry.role === "ai" ? "ai" : "user"}`}>
              <span className="role-label">{entry.role === "ai" ? "Coach" : "You"}</span>
              <p>{entry.text}</p>
            </div>
          ))}
          <div ref={transcriptEndRef} />
        </div>
      )}

      {/* Center stage — the live orb is always the focal point */}
      <div className={`live-stage ${hasTranscript ? "compact" : ""}`}>
        <div className={`live-orb-wrap ${state}`}>
          <span className="live-orb-ring" />
          <span className="live-orb-ring ring2" />
          <div
            className="live-orb"
            style={{ transform: `scale(${1 + audioLevel * 0.7})` }}
          >
            <div className="orb-inner" />
          </div>
        </div>
        <span className="live-stage-label">
          {state === "idle" && "Getting ready…"}
          {state === "listening" && "Listening — start speaking"}
          {state === "recording" && "Hearing you…"}
          {state === "processing" && "Thinking…"}
          {state === "speaking" && "Speaking…"}
        </span>
        {!hasTranscript && (
          <p className="live-stage-hint">Just talk naturally. I'll respond when you pause.</p>
        )}
      </div>

      {error && <div className="error-bar">{error}</div>}
    </div>
  );
}

function StatusIndicator({ state }: { state: ConversationState }) {
  const live = state !== "idle";
  return (
    <div className={`live-status-pill ${live ? "on" : ""} ${state}`}>
      <span className="live-status-dot" />
      <span>
        {state === "idle" && "Ready"}
        {state === "listening" && "Listening"}
        {state === "recording" && "Recording"}
        {state === "processing" && "Processing"}
        {state === "speaking" && "AI Speaking"}
      </span>
    </div>
  );
}

/**
 * Fundamentals Mode View.
 *
 * Free-speech practice focused on grammar, pronunciation, pace, and fluency.
 *
 * Flow:
 *  1. intro     — show the speaking prompt
 *  2. speaking  — user records free speech in segments (live metric feedback)
 *  3. scoring   — strict fundamentals report
 */

import { useState } from "react";
import {
  startFundamentals,
  sendFundamentalsSpeech,
  finishFundamentals,
  FundamentalsStartResponse,
  StrictReportData,
} from "../api";
import { usePushToTalk } from "../hooks/usePushToTalk";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";

type Stage = "intro" | "speaking" | "scoring" | "report";

interface FundamentalsViewProps {
  onExit: () => void;
}

export function FundamentalsView({ onExit }: FundamentalsViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const [session, setSession] = useState<FundamentalsStartResponse | null>(null);
  const [segments, setSegments] = useState<string[]>([]);
  const [wordCount, setWordCount] = useState(0);
  const [wpm, setWpm] = useState(0);
  const [paceVerdict, setPaceVerdict] = useState("");
  const [fillerCount, setFillerCount] = useState(0);

  const [report, setReport] = useState<StrictReportData | null>(null);

  async function handleStart() {
    setStarting(true);
    setError(null);
    try {
      const s = await startFundamentals();
      setSession(s);
      setStage("speaking");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    } finally {
      setStarting(false);
    }
  }

  const recorder = usePushToTalk({
    onComplete: async (blob) => {
      if (!session) return;
      setError(null);
      try {
        const res = await sendFundamentalsSpeech(blob, session.session_id);
        if (res.user_text) {
          setSegments((prev) => [...prev, res.user_text]);
        } else {
          setError("Didn't catch that clearly — please speak a bit longer.");
        }
        setWordCount(res.word_count);
        setWpm(res.words_per_minute);
        setPaceVerdict(res.pace_verdict);
        setFillerCount(res.filler_count);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to record");
      }
    },
  });

  async function handleFinish() {
    if (!session) return;
    recorder.stop();
    setStage("scoring");
    setError(null);
    try {
      const r = await finishFundamentals(session.session_id);
      setReport(r);
      setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("speaking");
    }
  }

  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={onExit} />;
  }

  // Intro / "how it works" screen first.
  if (stage === "intro") {
    return (
      <ModeIntro
        content={MODE_INTROS.fundamentals}
        accent={MODE_ACCENTS.fundamentals}
        onExit={onExit}
        starting={starting}
        onStart={handleStart}
      />
    );
  }

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Speaking Fundamentals</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>

      {error && <div className="error-bar">{error}</div>}

      {/* Speaking */}
      {stage === "speaking" && session && (
        <div className="delivery-panel">
          <div className="qa-question-card">
            <span className="qa-label">Talk about</span>
            <p>{session.prompt}</p>
          </div>

          <div className="live-metrics">
            <div className="metric-chip">
              <span className="metric-value">{wordCount}</span>
              <span className="metric-label">words</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{Math.round(wpm)}</span>
              <span className="metric-label">wpm {paceVerdict && `(${paceVerdict})`}</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{fillerCount}</span>
              <span className="metric-label">fillers</span>
            </div>
          </div>

          <div className="mic-controls">
            {recorder.status === "recording" ? (
              <button className="mic-btn recording" onClick={() => recorder.stop()}>
                <div
                  className="mic-orb"
                  style={{ transform: `scale(${1 + recorder.audioLevel * 0.8})` }}
                />
                Stop
              </button>
            ) : (
              <button
                className="mic-btn"
                onClick={() => recorder.start()}
                disabled={recorder.status === "processing"}
              >
                {recorder.status === "processing" ? "Analyzing..." : "Record"}
              </button>
            )}
          </div>

          {segments.length > 0 && (
            <div className="interview-transcript">
              {segments.map((seg, i) => (
                <div key={i} className="transcript-entry candidate">
                  <span className="role-label">You</span>
                  <p>{seg}</p>
                </div>
              ))}
            </div>
          )}

          <button
            className="primary-btn"
            onClick={handleFinish}
            disabled={segments.length === 0}
          >
            Finish & Get My Report
          </button>
        </div>
      )}

      {/* Scoring */}
      {stage === "scoring" && (
        <div className="scoring-panel">
          <div className="spinner" />
          <p>Analyzing your grammar, pronunciation, pace, and fluency...</p>
        </div>
      )}
    </div>
  );
}

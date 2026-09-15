/**
 * Feedback View — shows session analysis results with corrections and Try Again buttons.
 */

import { useEffect, useState } from "react";
import { type FeedbackData, prepareTryAgain } from "../api";
import type { ConversationalModeId } from "../modes";
import { trackTelemetry, trackTelemetryOnce } from "../telemetry";
import { useAudioPlayer } from "../hooks/useAudioPlayer";

interface FeedbackViewProps {
  feedback: FeedbackData;
  mode: ConversationalModeId;
  onTryAgain: (original: string, correction: string) => void;
  onDone: () => void;
}

export function FeedbackView({ feedback, mode, onTryAgain, onDone }: FeedbackViewProps) {
  const player = useAudioPlayer();
  const [playingIndex, setPlayingIndex] = useState<number | null>(null);

  useEffect(() => {
    void trackTelemetryOnce(`report:${mode}:${feedback.session_id}`, { event_name: "report_opened", mode });
  }, [feedback.session_id, mode]);

  function handleTryAgain(original: string, correction: string) {
    void trackTelemetry({ event_name: "retry_selected", mode });
    onTryAgain(original, correction);
  }

  async function handlePlayCorrection(index: number, original: string, correction: string, explanation: string) {
    try {
      setPlayingIndex(index);
      const result = await prepareTryAgain(original, correction, explanation);
      if (result.audio_base64) {
        player.play(result.audio_base64);
      }
    } catch {
      // Silently fail
    } finally {
      setTimeout(() => setPlayingIndex(null), 2000);
    }
  }

  return (
    <div className="feedback-view">
      <div className="feedback-header">
        <h2>Session Feedback</h2>
        <button className="done-btn" onClick={onDone}>Done</button>
      </div>

      {/* Score */}
      <div className="feedback-score">
        <div className="score-circle">
          <span className="score-num">{feedback.overall_score.toFixed(1)}</span>
          <span className="score-of">/10</span>
        </div>
        <div className="score-details">
          <p className="strength">Strongest: {feedback.strongest_area || "—"}</p>
          <p className="weakness">Focus on: {feedback.biggest_weakness || "—"}</p>
        </div>
      </div>

      {/* Skill Scores */}
      {Object.keys(feedback.skill_scores).length > 0 && (
        <div className="skill-scores-grid">
          {Object.entries(feedback.skill_scores).map(([skill, score]) => (
            <div key={skill} className="skill-bar">
              <span className="skill-name">{skill}</span>
              <div className="bar-track">
                <div className="bar-fill" style={{ width: `${score * 10}%` }} />
              </div>
              <span className="skill-score">{score.toFixed(1)}</span>
            </div>
          ))}
        </div>
      )}

      {/* Corrections */}
      {feedback.important_mistakes.length > 0 && (
        <div className="corrections-section">
          <h3>Corrections</h3>
          {feedback.important_mistakes.map((mistake, i) => (
            <div key={i} className="correction-card">
              <div className="correction-original">
                <span className="label">You said:</span>
                <p>{mistake.original}</p>
              </div>
              <div className="correction-better">
                <span className="label">Better:</span>
                <p>{mistake.correction}</p>
              </div>
              {mistake.explanation && (
                <p className="correction-why">{mistake.explanation}</p>
              )}
              <div className="correction-actions">
                <button
                  className="listen-btn"
                  onClick={() => handlePlayCorrection(i, mistake.original, mistake.correction, mistake.explanation)}
                  disabled={playingIndex === i}
                >
                  {playingIndex === i ? "Playing..." : "Listen"}
                </button>
                <button
                  className="try-again-btn"
                  onClick={() => handleTryAgain(mistake.original, mistake.correction)}
                >
                  Try Again
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* What improved */}
      {feedback.what_improved.length > 0 && (
        <div className="feedback-list">
          <h3>What went well</h3>
          <ul>
            {feedback.what_improved.map((item, i) => (
              <li key={i} className="positive">{item}</li>
            ))}
          </ul>
        </div>
      )}

      {/* What needs work */}
      {feedback.what_needs_work.length > 0 && (
        <div className="feedback-list">
          <h3>Areas to improve</h3>
          <ul>
            {feedback.what_needs_work.map((item, i) => (
              <li key={i} className="needs-work">{item}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Next recommendation */}
      {feedback.recommended_next_practice && (
        <div className="next-rec">
          <p>Next time: {feedback.recommended_next_practice}</p>
        </div>
      )}
    </div>
  );
}

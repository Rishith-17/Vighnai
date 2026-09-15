/**
 * SocialReportView — coached charisma report.
 *
 * The centrepiece of the rehearsal loop: objective result, 2-3 tagged MOMENTS with
 * "why it mattered" and a per-moment "Try this again" practice loop, a strongest/
 * improve skill highlight, and one real-life challenge. Falls back gracefully when
 * the backend doesn't supply the extras.
 */

import { useEffect, useState, useRef, useCallback } from "react";
import { type StrictReportData, type SocialMoment, retrySocialMoment, type SocialMomentRetry } from "../api";
import { trackTelemetry, trackTelemetryOnce } from "../telemetry";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import { speak, stopSpeaking } from "../lib/speak";

interface SocialReportViewProps {
  report: StrictReportData;
  sessionId: number;
  personaName: string;
  onDone: () => void;
  onViewProgress?: () => void;
}

const MOMENT_META: Record<string, { badge: string; label: string; cls: string }> = {
  great: { badge: "🟢", label: "Great moment", cls: "great" },
  improve: { badge: "🟡", label: "Could be stronger", cls: "improve" },
  missed: { badge: "🔴", label: "Missed opportunity", cls: "missed" },
};

function scoreClass(score: number) {
  if (score >= 75) return "good";
  if (score >= 50) return "mid";
  return "low";
}

/** Find the persona line that immediately preceded a given user line, for retry context. */
function personaLineBefore(
  transcript: { role: string; text: string }[] | undefined,
  userLine: string
): string {
  if (!transcript) return "";
  const idx = transcript.findIndex((t) => t.role === "user" && t.text.trim() === userLine.trim());
  if (idx <= 0) return "";
  for (let i = idx - 1; i >= 0; i--) {
    if (transcript[i].role === "assistant") return transcript[i].text;
  }
  return "";
}

export function SocialReportView({ report, sessionId, personaName, onDone, onViewProgress }: SocialReportViewProps) {
  const moments = report.moments || [];
  const skills = report.skills || {};
  const overall = Math.round(report.overall_score);

  useEffect(() => {
    void trackTelemetryOnce(`report:social:${sessionId}`, { event_name: "report_opened", mode: "social" });
  }, [sessionId]);

  return (
    <div className="strict-report social-report">
      <div className="report-header">
        <h2>Your Mehfil report</h2>
        <div className={`score-ring ${scoreClass(overall)}`}>
          <span className="score-num">{overall}</span>
          <span className="score-max">/100</span>
        </div>
      </div>
      {report.summary && <p className="report-summary">{report.summary}</p>}

      {/* Objective result */}
      {report.objective && (
        <div className={`objective-banner ${report.objective_met?.met ? "met" : "unmet"}`}>
          <span className="objective-badge">{report.objective_met?.met ? "🎯 Nailed it" : "🎯 Keep working on it"}</span>
          <div>
            <p className="objective-text">{report.objective}</p>
            {report.objective_met?.note && <p className="objective-note">{report.objective_met.note}</p>}
          </div>
        </div>
      )}

      {/* Moments — the core */}
      {moments.length > 0 && (
        <div className="report-section">
          <h3>Moments that mattered</h3>
          <div className="moment-list">
            {moments.map((m, i) => (
              <MomentCard
                key={i}
                moment={m}
                sessionId={sessionId}
                personaName={personaName}
                personaLine={personaLineBefore(report.transcript, m.you_said)}
              />
            ))}
          </div>
        </div>
      )}

      {/* Skill highlight */}
      {(skills.strongest || skills.improve) && (
        <div className="report-section">
          <h3>Your skills</h3>
          <div className="skill-highlight-grid">
            {skills.strongest && (
              <div className="skill-highlight strong">
                <span className="skill-tag">😄 Strongest</span>
                <div className="skill-line"><strong>{skills.strongest.name}</strong><span>{Math.round(skills.strongest.score)}</span></div>
                <p>{skills.strongest.why}</p>
              </div>
            )}
            {skills.improve && (
              <div className="skill-highlight grow">
                <span className="skill-tag">📈 To improve</span>
                <div className="skill-line"><strong>{skills.improve.name}</strong><span>{Math.round(skills.improve.score)}</span></div>
                <p>{skills.improve.why}</p>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Real-life challenge */}
      {report.real_life_challenge && (
        <div className="challenge-card">
          <span className="challenge-title">🎯 Try this in real life</span>
          <p>{report.real_life_challenge}</p>
        </div>
      )}

      {/* Category breakdown (compact) */}
      {report.category_scores && Object.keys(report.category_scores).length > 0 && (
        <div className="report-section category-breakdown">
          <h3>Skill breakdown</h3>
          {Object.entries(report.category_scores).map(([key, score]) => score === null ? null : (
            <div key={key} className="category-row">
              <span className="category-label">{key.replace(/_/g, " ")}</span>
              <div className="category-track">
                <div className={`category-fill ${scoreClass(score)}`} style={{ width: `${Math.max(0, Math.min(100, score))}%` }} />
              </div>
              <span className="category-score">{Math.round(score)}</span>
            </div>
          ))}
        </div>
      )}

      <div className="report-actions">
        {onViewProgress && <button className="secondary-btn" onClick={onViewProgress}>📈 See your growth</button>}
        <button className="report-done-btn" onClick={onDone}>Back to Home</button>
      </div>
    </div>
  );
}

// ── One moment card, with its own "try again" mini-loop ──

type RetryState = "idle" | "listening" | "processing" | "done";

function MomentCard({
  moment, sessionId, personaName, personaLine,
}: {
  moment: SocialMoment;
  sessionId: number;
  personaName: string;
  personaLine: string;
}) {
  const meta = MOMENT_META[moment.type] || MOMENT_META.improve;
  const canRetry = moment.type !== "great";
  const [retryState, setRetryState] = useState<RetryState>("idle");
  const [result, setResult] = useState<SocialMomentRetry | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const activeRef = useRef(false);

  const voice = useRealtimeVoice({
    silenceThreshold: 1600,
    enableTTS: false, // we replay the persona line manually; don't TTS the analysis
    onAudio: async (blob) => {
      if (!activeRef.current) return { stop: true };
      activeRef.current = false;
      setRetryState("processing");
      try {
        const r = await retrySocialMoment(sessionId, blob, personaLine, moment.you_said);
        if (!r.user_text) {
          setErr("Didn't catch that — try again.");
          setRetryState("idle");
          return { stop: true };
        }
        setResult(r);
        setRetryState("done");
      } catch (e) {
        setErr(e instanceof Error ? e.message : "Retry failed");
        setRetryState("idle");
      }
      return { stop: true };
    },
  });

  const startRetry = useCallback(async () => {
    setErr(null);
    setResult(null);
    void trackTelemetry({ event_name: "retry_selected", mode: "social" });
    if (personaLine) await speak(personaLine);
    activeRef.current = true;
    setRetryState("listening");
    voice.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [personaLine]);

  const stopRetry = useCallback(() => {
    activeRef.current = false;
    voice.stop();
    stopSpeaking();
    setRetryState("idle");
  }, [voice]);

  return (
    <div className={`moment-card ${meta.cls}`}>
      <div className="moment-head">
        <span className="moment-badge">{meta.badge} {meta.label}</span>
        {moment.skill && <span className="moment-skill">{moment.skill}</span>}
      </div>

      <div className="moment-quote">
        <span className="moment-quote-label">You said</span>
        <p>"{moment.you_said}"</p>
      </div>
      {moment.what_happened && <p className="moment-effect"><span>What happened:</span> {moment.what_happened}</p>}
      {moment.why && <p className="moment-why"><span>Why it mattered:</span> {moment.why}</p>}
      {moment.better && (
        <div className="moment-better">
          <span className="moment-better-label">Try instead</span>
          <p>"{moment.better}"</p>
        </div>
      )}

      {canRetry && (
        <div className="moment-retry">
          {retryState === "idle" && (
            <button className="try-again-btn" onClick={startRetry}>🔄 Try this moment again</button>
          )}
          {retryState === "listening" && (
            <div className="retry-live">
              <span className="retry-hint">
                {personaName} said: <em>"{personaLine || "…"}"</em> — your turn, say it better.
              </span>
              <div className="retry-orb-row">
                <span className="retry-orb" style={{ transform: `scale(${1 + voice.audioLevel * 0.8})` }} />
                <button className="secondary-btn small" onClick={stopRetry}>Cancel</button>
              </div>
            </div>
          )}
          {retryState === "processing" && <p className="retry-hint">Comparing…</p>}
          {retryState === "done" && result && (
            <div className="retry-result">
              <div className="retry-compare">
                <div className="retry-col original"><span>Original</span><p>"{result.original_user_line}"</p></div>
                <div className="retry-col retry"><span>Your retry</span><p>"{result.new_user_line}"</p></div>
              </div>
              <div className={`retry-verdict ${result.better ? "up" : "flat"}`}>
                <span>{result.better ? "✨ Improvement" : "Keep at it"}</span>
                <p>{result.improvement_note}</p>
              </div>
              <button className="try-again-btn ghost" onClick={startRetry}>🔄 Try once more</button>
            </div>
          )}
          {err && <p className="retry-err">{err}</p>}
        </div>
      )}
    </div>
  );
}

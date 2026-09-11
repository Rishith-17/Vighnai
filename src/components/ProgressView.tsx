/**
 * Progress View — skill trends, per-mode scores, recent scored sessions,
 * recurring weaknesses, and session stats.
 */

import { useEffect, useState } from "react";
import { getProgress, ProgressData } from "../api";

interface ProgressViewProps {
  onBack: () => void;
}

// Friendly labels for skill keys returned by the backend.
const SKILL_LABELS: Record<string, string> = {
  grammar: "Grammar",
  vocabulary: "Vocabulary",
  fluency: "Fluency",
  clarity: "Clarity",
  confidence: "Confidence",
  pronunciation: "Pronunciation",
  pace: "Pace",
  presentation_overall: "Presentation (overall)",
  resume_interview_overall: "Interview (overall)",
  fundamentals_overall: "Fundamentals (overall)",
  structure: "Structure",
  delivery_confidence: "Delivery & Confidence",
  filler_control: "Filler Control",
  slide_coverage: "Slide Coverage",
  engagement: "Engagement",
  qa_handling: "Q&A Handling",
  resume_relevance: "Resume Relevance",
  structure_star: "Structure (STAR)",
  technical_depth: "Technical Depth",
  communication: "Communication",
  professionalism: "Professionalism",
};

// Skill groupings for a readable layout.
const SKILL_GROUPS: { title: string; keys: string[] }[] = [
  { title: "Core English & Delivery", keys: ["grammar", "vocabulary", "fluency", "clarity", "confidence", "pronunciation", "pace"] },
  { title: "Presentation", keys: ["structure", "delivery_confidence", "filler_control", "slide_coverage", "engagement", "qa_handling"] },
  { title: "Interview", keys: ["resume_relevance", "structure_star", "technical_depth", "communication", "professionalism"] },
];

const MODE_LABELS: Record<string, string> = {
  conversation: "Conversation",
  interview: "Interview",
  confidence: "Confidence",
  presentation: "Presentation",
  resume_interview: "Resume Interview",
  fundamentals: "Fundamentals",
};

function labelFor(key: string): string {
  return SKILL_LABELS[key] || key.replace(/_/g, " ");
}

function scoreClass(score0to10: number): string {
  return score0to10 >= 7 ? "good" : score0to10 >= 5 ? "mid" : "low";
}

function reportModeLabel(mode: string): string {
  if (mode === "presentation") return "Presentation";
  if (mode === "resume_interview") return "Resume Interview";
  if (mode === "fundamentals") return "Fundamentals";
  return mode;
}

function scoreColorClass100(score: number): string {
  if (score >= 80) return "score-high";
  if (score >= 60) return "score-mid";
  if (score >= 40) return "score-low";
  return "score-poor";
}

function fmtDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export function ProgressView({ onBack }: ProgressViewProps) {
  const [data, setData] = useState<ProgressData | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    loadProgress();
  }, []);

  async function loadProgress() {
    try {
      const progress = await getProgress();
      setData(progress);
    } catch {
      // Silently fail
    }
    setLoading(false);
  }

  if (loading) {
    return <div className="container"><p className="loading-text">Loading progress...</p></div>;
  }

  if (!data) {
    return (
      <div className="container">
        <p>No progress data yet. Complete a session first!</p>
        <button className="back-btn" onClick={onBack}>Back</button>
      </div>
    );
  }

  const scores = data.current_scores || {};
  const trends = data.trends || {};
  const counts = data.session_counts || {};
  const reports = data.strict_reports || [];

  // Which stat cards to show (skip modes with zero sessions to reduce clutter,
  // but always show total).
  const statModes = ["conversation", "interview", "confidence", "presentation", "resume_interview", "fundamentals"]
    .filter((m) => (counts[m] || 0) > 0);

  const hasAnyScores = Object.keys(scores).length > 0;

  return (
    <div className="progress-view">
      <div className="progress-header">
        <button className="back-btn" onClick={onBack}>Back</button>
        <h2>Your Progress</h2>
      </div>

      {/* Session Stats */}
      <div className="stats-row">
        <div className="stat-card">
          <span className="stat-value">{counts.total || 0}</span>
          <span className="stat-label">Total Sessions</span>
        </div>
        {statModes.map((m) => (
          <div key={m} className="stat-card">
            <span className="stat-value">{counts[m]}</span>
            <span className="stat-label">{MODE_LABELS[m] || m}</span>
          </div>
        ))}
      </div>

      {/* Recent scored sessions (0-100 strict reports) */}
      {reports.length > 0 && (
        <div className="progress-section">
          <h3>Recent Scored Sessions</h3>
          <div className="report-history">
            {reports.map((r, i) => (
              <div key={`${r.session_id}-${i}`} className="report-history-item">
                <div className={`report-score-badge ${scoreColorClass100(r.overall_score)}`}>
                  {Math.round(r.overall_score)}
                </div>
                <div className="report-history-meta">
                  <span className="report-history-mode">{reportModeLabel(r.mode)}</span>
                  <span className="report-history-date">{fmtDate(r.created_at)}</span>
                </div>
                {r.top_actions && r.top_actions.length > 0 && (
                  <span className="report-history-action">Focus: {r.top_actions[0]}</span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Grouped skill scores */}
      {hasAnyScores && SKILL_GROUPS.map((group) => {
        const rows = group.keys.filter((k) => scores[k] !== undefined);
        if (rows.length === 0) return null;
        return (
          <div key={group.title} className="progress-section">
            <h3>{group.title}</h3>
            <div className="scores-list">
              {rows.map((skill) => {
                const score = scores[skill];
                const t = trends[skill];
                let arrow = "";
                if (t && t.length >= 2) {
                  const diff = t[t.length - 1].score - t[0].score;
                  arrow = diff > 0.2 ? " ↑" : diff < -0.2 ? " ↓" : "";
                }
                return (
                  <div key={skill} className="progress-score-row">
                    <span className="skill-name">{labelFor(skill)}{arrow}</span>
                    <div className="bar-track">
                      <div
                        className={`bar-fill ${scoreClass(score)}`}
                        style={{ width: `${Math.max(0, Math.min(100, score * 10))}%` }}
                      />
                    </div>
                    <span className="skill-score">{score.toFixed(1)}</span>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}

      {/* Recurring Weaknesses */}
      {data.recurring_weaknesses.length > 0 && (
        <div className="progress-section">
          <h3>Recurring Weaknesses</h3>
          {data.recurring_weaknesses.map((w, i) => (
            <div key={i} className="weakness-item">
              <p className="weakness-text">"{w.text}"</p>
              {w.correction && <p className="weakness-fix">Fix: {w.correction}</p>}
              <span className="weakness-freq">Appeared {w.frequency}x</span>
            </div>
          ))}
        </div>
      )}

      {/* Recent Improvements */}
      {data.recent_improvements.length > 0 && (
        <div className="progress-section">
          <h3>Recent Improvements</h3>
          <ul className="improvements-list">
            {data.recent_improvements.map((item, i) => (
              <li key={i}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      {!hasAnyScores && reports.length === 0 && (
        <div className="progress-section">
          <p className="empty-hint">Complete a practice session to start seeing your scores here.</p>
        </div>
      )}
    </div>
  );
}

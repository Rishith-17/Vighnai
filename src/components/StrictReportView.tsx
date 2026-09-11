/**
 * Strict Report View — shared 0-100 scoring report for Presentation Mode
 * and Resume Interview Mode.
 *
 * Shows overall score, per-category bars, top-3 improvement actions,
 * strengths, and a confidence upskilling note.
 */

import { StrictReportData } from "../api";

interface StrictReportViewProps {
  report: StrictReportData;
  onDone: () => void;
}

// Human-friendly labels for category keys returned by the backend.
const CATEGORY_LABELS: Record<string, string> = {
  // Presentation
  structure: "Structure",
  clarity: "Clarity",
  delivery_confidence: "Delivery & Confidence",
  filler_control: "Filler Control",
  pace: "Pace",
  slide_coverage: "Slide Coverage",
  engagement: "Engagement",
  qa_handling: "Q&A Handling",
  // Interview
  resume_relevance: "Resume Relevance",
  structure_star: "Structure (STAR)",
  technical_depth: "Technical Depth",
  communication: "Communication",
  confidence: "Confidence",
  professionalism: "Professionalism",
  // Fundamentals + shared delivery mechanics (pace already defined above)
  grammar: "Grammar",
  pronunciation: "Pronunciation",
  fluency: "Fluency",
  vocabulary: "Vocabulary",
  // Social
  warmth: "Warmth",
  humor: "Humor",
  conversation_flow: "Conversation Flow",
  active_listening: "Active Listening",
  delivery: "Delivery",
  // Project defense
  understanding_depth: "Understanding Depth",
  defense_of_decisions: "Defending Decisions",
  technical_credibility: "Technical Credibility",
  handling_pressure: "Handling Pressure",
};

function labelFor(key: string): string {
  return CATEGORY_LABELS[key] || key.replace(/_/g, " ");
}

function scoreClass(score: number): string {
  if (score >= 80) return "score-high";
  if (score >= 60) return "score-mid";
  if (score >= 40) return "score-low";
  return "score-poor";
}

function verdict(score: number): string {
  if (score >= 85) return "Excellent";
  if (score >= 70) return "Strong";
  if (score >= 55) return "Decent";
  if (score >= 40) return "Needs Work";
  return "Weak";
}

function reportTitle(mode: string): string {
  if (mode === "presentation") return "Presentation Report";
  if (mode === "resume_interview") return "Interview Report";
  if (mode === "fundamentals") return "Fundamentals Report";
  if (mode === "social") return "Social Confidence Report";
  if (mode === "project_defense") return "Project Defense Report";
  return "Score Report";
}

export function StrictReportView({ report, onDone }: StrictReportViewProps) {
  const overall = Math.round(report.overall_score);
  const categories = Object.entries(report.category_scores || {});

  return (
    <div className="strict-report-view">
      <div className="report-header">
        <h2>{reportTitle(report.mode)}</h2>
        <button className="done-btn" onClick={onDone}>Done</button>
      </div>

      {/* Overall score */}
      <div className="overall-score-block">
        <div className={`overall-ring ${scoreClass(report.overall_score)}`}>
          <span className="overall-num">{overall}</span>
          <span className="overall-of">/100</span>
        </div>
        <div className="overall-meta">
          <span className={`verdict ${scoreClass(report.overall_score)}`}>
            {verdict(report.overall_score)}
          </span>
          {report.summary && <p className="report-summary">{report.summary}</p>}
        </div>
      </div>

      {/* Category breakdown */}
      {categories.length > 0 && (
        <div className="category-breakdown">
          <h3>Score Breakdown</h3>
          {categories.map(([key, score]) => (
            <div key={key} className="category-row">
              <span className="category-label">{labelFor(key)}</span>
              <div className="category-track">
                <div
                  className={`category-fill ${scoreClass(score)}`}
                  style={{ width: `${Math.max(0, Math.min(100, score))}%` }}
                />
              </div>
              <span className="category-score">{Math.round(score)}</span>
            </div>
          ))}
        </div>
      )}

      {/* Measured delivery metrics */}
      {report.metrics && report.metrics.word_count > 0 && (
        <div className="report-section metrics-section">
          <h3>Measured Delivery</h3>
          <div className="metrics-grid">
            <div className="metric-chip">
              <span className="metric-value">{Math.round(report.metrics.words_per_minute)}</span>
              <span className="metric-label">words/min ({report.metrics.pace_verdict})</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{report.metrics.filler_count}</span>
              <span className="metric-label">filler words</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{report.metrics.stumble_count}</span>
              <span className="metric-label">stumbles</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{report.metrics.long_pause_count}</span>
              <span className="metric-label">long pauses</span>
            </div>
          </div>
          {report.metrics.filler_words_found && report.metrics.filler_words_found.length > 0 && (
            <p className="metrics-detail">
              Fillers used: {report.metrics.filler_words_found.join(", ")}
            </p>
          )}
        </div>
      )}

      {/* Corrected examples (grammar/word-choice fixes) */}
      {report.corrected_examples && report.corrected_examples.length > 0 && (
        <div className="report-section corrections-section">
          <h3>Corrections</h3>
          {report.corrected_examples.map((ex, i) => (
            <div key={i} className="correction-card">
              <div className="correction-original">
                <span className="label">You said:</span>
                <p>{ex.you_said}</p>
              </div>
              <div className="correction-better">
                <span className="label">Better:</span>
                <p>{ex.better}</p>
              </div>
              {ex.why && <p className="correction-why">{ex.why}</p>}
            </div>
          ))}
        </div>
      )}

      {/* Green flags (social) */}
      {report.green_flags && report.green_flags.length > 0 && (
        <div className="report-section flag-section">
          <h3>✅ Green Flags</h3>
          <ul className="flag-list green">
            {report.green_flags.map((f, i) => <li key={i}>{f}</li>)}
          </ul>
        </div>
      )}

      {/* Red flags (social) */}
      {report.red_flags && report.red_flags.length > 0 && (
        <div className="report-section flag-section">
          <h3>⚠️ Watch Out For</h3>
          <ul className="flag-list red">
            {report.red_flags.map((f, i) => <li key={i}>{f}</li>)}
          </ul>
        </div>
      )}

      {/* Poke holes (project defense) */}
      {report.poke_holes && report.poke_holes.length > 0 && (
        <div className="report-section flag-section">
          <h3>🎯 Weak Points a Panel Would Attack</h3>
          <ul className="flag-list red">
            {report.poke_holes.map((f, i) => <li key={i}>{f}</li>)}
          </ul>
        </div>
      )}

      {/* Top improvement actions */}
      {report.top_actions && report.top_actions.length > 0 && (
        <div className="report-section actions-section">
          <h3>Top Priorities to Improve</h3>
          <ol className="top-actions">
            {report.top_actions.map((action, i) => (
              <li key={i}>{action}</li>
            ))}
          </ol>
        </div>
      )}

      {/* Confidence upskilling note */}
      {report.confidence_note && (
        <div className="report-section confidence-note">
          <h3>Confidence Tip</h3>
          <p>{report.confidence_note}</p>
        </div>
      )}

      {/* Strengths */}
      {report.strengths && report.strengths.length > 0 && (
        <div className="report-section strengths-section">
          <h3>What You Did Well</h3>
          <ul className="strengths-list">
            {report.strengths.map((s, i) => (
              <li key={i}>{s}</li>
            ))}
          </ul>
        </div>
      )}

      <button className="report-done-btn" onClick={onDone}>Back to Home</button>
    </div>
  );
}

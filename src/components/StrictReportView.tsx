/**
 * Strict Report View — shared 0-100 scoring report for Presentation Mode
 * and Resume Interview Mode.
 *
 * Shows overall score, per-category bars, top-3 improvement actions,
 * strengths, and a confidence upskilling note.
 */

import { useEffect, useState } from "react";
import {
  saveFundamentalsVocabulary,
  type PronunciationAssessment,
  type StrictReportData,
  type VocabularyRecommendation,
} from "../api";
import { fromPersistedModeId } from "../modes";
import { trackTelemetryOnce } from "../telemetry";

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
  role_relevance: "Role Relevance",
  answer_structure: "Answer Structure",
  evidence_specificity: "Evidence Specificity",
  reasoning_depth: "Reasoning Depth",
  adaptability: "Adaptability",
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
  if (mode === "presentation") return "Prastuti report";
  if (mode === "interview") return "Mulaqat report";
  if (mode === "resume_interview") return "Parichay report";
  if (mode === "fundamentals") return "Aadhar report";
  if (mode === "social") return "Mehfil report";
  if (mode === "project_defense") return "Tark report";
  return "Practice report";
}

function azureScore(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value)}` : "Not assessed";
}

function PronunciationSection({ assessment }: { assessment: PronunciationAssessment }) {
  const includedSections = assessment.included_sections ?? [];
  const excludedSections = assessment.excluded_sections ?? [];
  const difficultWords = assessment.difficult_words ?? [];
  const isUnavailable = assessment.status === "unavailable";
  const provenance = isUnavailable
    ? "Unknown — Azure pronunciation evidence was unavailable for this attempt."
    : assessment.status === "partial"
      ? "Observed where available — excluded sections remain unknown because Azure could assess only part of the audio."
      : "Observed — these measurements come directly from Azure's analysis of the recorded audio.";

  return (
    <div className="report-section fundamentals-pronunciation-section">
      <div className="report-section-heading">
        <h3>Azure pronunciation evidence</h3>
        <span className={`assessment-status assessment-status--${assessment.status}`}>{assessment.status}</span>
      </div>
      <p className="provenance-note"><strong>Provenance:</strong> {provenance}</p>
      <p className="provenance-legend">Observed = provider measurement · Inferred = coaching interpretation · Unknown = insufficient provider evidence.</p>
      <p className="azure-locale-note">
        en-US is Azure's Prosody model locale, not a target accent. Keep your natural accent; use this as delivery evidence only.
        {assessment.locale && assessment.locale !== "en-US" ? ` Provider locale reported for this assessment: ${assessment.locale}.` : ""}
      </p>

      {isUnavailable ? (
        <div className="assessment-fallback">
          Pronunciation scores are unavailable{assessment.reason ? `: ${assessment.reason}` : " for this attempt."}
        </div>
      ) : (
        <>
          {assessment.status === "partial" && (
            <div className="assessment-fallback assessment-fallback--partial">
              Partial assessment only. Unscored audio is not treated as a pronunciation mistake.
            </div>
          )}
          <div className="azure-score-grid">
            <div className="azure-score-card">
              <span className="azure-score-value">{azureScore(assessment.accuracy_score)}</span>
              <span className="azure-score-label">Azure Accuracy</span>
            </div>
            <div className="azure-score-card">
              <span className="azure-score-value">{azureScore(assessment.fluency_score)}</span>
              <span className="azure-score-label">Azure Fluency</span>
            </div>
            <div className="azure-score-card">
              <span className="azure-score-value">{azureScore(assessment.prosody_score)}</span>
              <span className="azure-score-label">Azure Prosody</span>
            </div>
          </div>
          <p className="assessment-coverage">
            Assessed {assessment.assessed_word_count ?? 0} words and {assessment.assessed_phoneme_count ?? 0} phonemes
            {typeof assessment.assessed_duration_seconds === "number" ? ` across ${assessment.assessed_duration_seconds.toFixed(1)} seconds` : ""}.
          </p>
        </>
      )}

      {includedSections.length > 0 && <p className="assessment-sections"><strong>Observed sections:</strong> {includedSections.join(", ")}</p>}
      {excludedSections.length > 0 && <p className="assessment-sections"><strong>Unknown / excluded sections:</strong> {excludedSections.join(", ")}</p>}

      {difficultWords.length > 0 && (
        <div className="difficult-words-block">
          <h4>Difficult words observed by Azure</h4>
          <div className="difficult-words-list">
            {difficultWords.map((item, index) => (
              <div className="difficult-word" key={`${item.word}-${item.section_id ?? index}`}>
                <strong>{item.word}</strong>
                {typeof item.accuracy_score === "number" && <span>{Math.round(item.accuracy_score)} accuracy</span>}
                {item.error_type && <span>{item.error_type}</span>}
                {item.section_id && <span>Section {item.section_id}</span>}
              </div>
            ))}
          </div>
        </div>
      )}

      {assessment.azure_recognition_text && (
        <div className="azure-recognition-evidence">
          <span>Provider evidence · Azure recognition text</span>
          <p>{assessment.azure_recognition_text}</p>
          <small>This provider transcript is supporting evidence only and is never the canonical transcript.</small>
        </div>
      )}
    </div>
  );
}

type VocabularySaveState = { state: "saving" | "saved" | "error"; message?: string };

function CommunicationDimensions({ dimensions }: { dimensions: NonNullable<StrictReportData["communication_dimensions"]> }) {
  const entries = Object.entries(dimensions);
  if (entries.length === 0) return null;
  return (
    <div className="report-section communication-dimensions-section">
      <h3>Communication dimensions</h3>
      <p className="provenance-note"><strong>Provenance: Inferred</strong> — transcript-grounded coaching interpreted alongside observed speech metrics.</p>
      <div className="communication-dimension-list">
        {entries.map(([key, item]) => (
          <article className="communication-dimension" key={key}>
            <div>
              <strong>{labelFor(key)}</strong>
              <span>{Math.round(item.score)}/100</span>
            </div>
            <p>{item.feedback}</p>
          </article>
        ))}
      </div>
    </div>
  );
}

function VocabularyRecommendations({ cards }: { cards: VocabularyRecommendation[] }) {
  const [saveStates, setSaveStates] = useState<Record<string, VocabularySaveState>>({});

  const saveCard = async (card: VocabularyRecommendation, key: string) => {
    if (saveStates[key]?.state === "saving" || saveStates[key]?.state === "saved") return;
    setSaveStates((current) => ({ ...current, [key]: { state: "saving" } }));
    try {
      const result = await saveFundamentalsVocabulary(card);
      if (!result.saved && !result.already_saved) throw new Error("Vocabulary card was not saved");
      setSaveStates((current) => ({
        ...current,
        [key]: { state: "saved", message: result.already_saved ? "Already saved" : "Saved" },
      }));
    } catch (error) {
      setSaveStates((current) => ({
        ...current,
        [key]: { state: "error", message: error instanceof Error ? error.message : "Save failed" },
      }));
    }
  };

  return (
    <div className="report-section vocabulary-recommendations-section">
      <h3>Vocabulary recommendations</h3>
      <p className="provenance-note"><strong>Provenance: Inferred</strong> — coaching suggestions based on your topic and phrasing, not direct audio measurements.</p>
      <p className="vocabulary-save-note">Nothing is saved automatically. Choose each card you want to add.</p>
      <div className="vocabulary-card-grid">
        {cards.map((card, index) => {
          const key = `${card.suggested_term}-${card.original_phrase}-${index}`;
          const saveState = saveStates[key];
          return (
            <article className="vocabulary-card" key={key}>
              <div className="vocabulary-card-header">
                <h4>{card.suggested_term}</h4>
                <span>{card.source_type}</span>
              </div>
              {card.original_phrase && <p><strong>Instead of:</strong> {card.original_phrase}</p>}
              {card.simple_meaning && <p><strong>Meaning:</strong> {card.simple_meaning}</p>}
              {card.relevance && <p><strong>Why it fits:</strong> {card.relevance}</p>}
              {card.topic_example && <p className="vocabulary-example"><strong>Topic example:</strong> {card.topic_example}</p>}
              {card.usage_warning && <p className="vocabulary-warning"><strong>Use carefully:</strong> {card.usage_warning}</p>}
              <button
                className="vocabulary-save-btn"
                type="button"
                disabled={saveState?.state === "saving" || saveState?.state === "saved"}
                onClick={() => { void saveCard(card, key); }}
              >
                {saveState?.state === "saving" ? "Saving..." : saveState?.state === "saved" ? saveState.message : "Save to Vocabulary"}
              </button>
              {saveState?.state === "error" && <p className="vocabulary-save-error" role="alert">{saveState.message}</p>}
            </article>
          );
        })}
      </div>
    </div>
  );
}

function TarkDefenseSummarySection({ summary }: { summary: NonNullable<StrictReportData["defense_summary"]> }) {
  const covered = Object.values(summary.coverage).filter((status) => status === "OBSERVED").length;
  const totalCoverage = Object.keys(summary.coverage).length;
  const concerns = Object.entries(summary.defense_maturity)
    .filter(([, status]) => status === "CONCERN")
    .map(([key]) => labelFor(key));
  return (
    <div className="report-section flag-section">
      <h3>Adaptive defense evidence</h3>
      <p className="provenance-note"><strong>Provenance: Observed from your responses</strong> — this is practice evidence, not an external verification of your project.</p>
      <p>{summary.completion === "complete" ? "Completed adaptive defense" : "Partial adaptive defense"} · {summary.main_exchanges} main exchanges · {summary.cross_examination_exchanges} cross-examination challenges.</p>
      <p>Coverage observed: {covered}/{totalCoverage} required areas.</p>
      {concerns.length > 0 && <p className="report-evidence-note">Review carefully: {concerns.join(", ")} showed unsupported or overconfident claims.</p>}
    </div>
  );
}

export function StrictReportView({ report, onDone }: StrictReportViewProps) {
  const overall = Math.round(report.overall_score);
  const categories = Object.entries(report.category_scores || {});
  const canonicalMode = fromPersistedModeId(report.mode);

  useEffect(() => {
    if (canonicalMode) {
      void trackTelemetryOnce(`report:${canonicalMode}:${report.session_id}`, {
        event_name: "report_opened",
        mode: canonicalMode,
      });
    }
  }, [canonicalMode, report.session_id]);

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
          {report.mode === "fundamentals" && <span className="overall-dimension-label">Overall communication · separate from Azure pronunciation</span>}
          <span className={`verdict ${scoreClass(report.overall_score)}`}>
            {verdict(report.overall_score)}
          </span>
          {report.summary && <p className="report-summary">{report.summary}</p>}
          <p className="report-assessment-note">AI coaching assessment · compare this score only with {reportTitle(report.mode).replace(" report", "")} attempts.</p>
        </div>
      </div>

      {/* Category breakdown */}
      {categories.length > 0 && (
        <div className="category-breakdown">
          <h3>Score Breakdown</h3>
          {categories.map(([key, score]) => (
            score === null ? (
              <div key={key} className="category-row category-row--not-assessed">
                <span className="category-label">{labelFor(key)}</span>
                <span className="category-not-assessed">
                  {report.mode === "presentation" && key === "qa_handling"
                    ? "Not assessed — Q&A skipped"
                    : "Not assessed — insufficient evidence"}
                </span>
              </div>
            ) : (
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
            )
          ))}
        </div>
      )}

      {/* Evidence captured from this speaking attempt */}
      {report.metrics && report.metrics.word_count > 0 && (
        <div className="report-section metrics-section">
          <h3>Speech evidence</h3>
          <p className="report-evidence-note">Audio and transcript signals captured during this attempt. Coaching judgments below are AI-assisted, not a hiring decision.</p>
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

      {report.mode === "fundamentals" && report.pronunciation_assessment && (
        <PronunciationSection assessment={report.pronunciation_assessment} />
      )}

      {report.mode === "fundamentals" && report.communication_dimensions && (
        <CommunicationDimensions dimensions={report.communication_dimensions} />
      )}

      {report.mode === "fundamentals" && report.vocabulary_recommendations && report.vocabulary_recommendations.length > 0 && (
        <VocabularyRecommendations cards={report.vocabulary_recommendations} />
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

      {report.mode === "project_defense" && report.defense_summary && (
        <TarkDefenseSummarySection summary={report.defense_summary} />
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

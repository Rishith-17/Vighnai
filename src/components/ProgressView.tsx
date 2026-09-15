import { useEffect, useRef, useState } from "react";
import { getModeProgress, getProgress, type ModeProgressDetail, type ProgressData } from "../api";

interface ProgressViewProps {
  onBack: () => void;
}

const MODE_LABELS: Record<string, string> = {
  conversation: "Baatcheet",
  interview: "Mulaqat",
  confidence: "Honsla",
  honsla_rehearsal: "Honsla",
  presentation: "Prastuti",
  resume_interview: "Parichay",
  fundamentals: "Aadhar",
  social: "Mehfil",
  project_defense: "Tark",
};

const MODE_DESCRIPTIONS: Record<string, string> = {
  interview: "Adaptive interview rubric",
  confidence: "Legacy confidence practice",
  honsla_rehearsal: "Stage rehearsal rubric",
  presentation: "Presentation rubric",
  resume_interview: "Interview rubric",
  fundamentals: "Speaking mechanics rubric",
  social: "Social confidence rubric",
  project_defense: "Project defense rubric",
};

function modeLabel(mode: string): string {
  return MODE_LABELS[mode] || mode.replace(/_/g, " ");
}

function categoryLabel(category: string): string {
  return category.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function scoreClass(score: number): string {
  if (score >= 80) return "score-high";
  if (score >= 60) return "score-mid";
  if (score >= 40) return "score-low";
  return "score-poor";
}

function formatDate(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function recentChange(current: number, previous: number | null): string {
  if (previous === null) return "First scored assessment";
  const difference = Math.round(current - previous);
  if (difference === 0) return "Same as previous assessment";
  return `${difference > 0 ? "+" : ""}${difference} vs previous assessment`;
}

interface CategoryMetric {
  category: string;
  latest: number;
  first: number;
  change: number;
  history: number[];
}

function buildCategoryMetrics(reports: ModeProgressDetail["reports"]): CategoryMetric[] {
  if (reports.length === 0) return [];

  const latestReport = reports[reports.length - 1];
  return (Object.entries(latestReport.category_scores) as [string, number | null][])
    .filter((entry): entry is [string, number] => typeof entry[1] === "number" && Number.isFinite(entry[1]))
    .map(([category, latest]) => {
      const history = reports
        .map((report) => report.category_scores[category])
        .filter((score): score is number => typeof score === "number" && Number.isFinite(score));
      const latestScore = latest;
      const firstScore = history[0] ?? latestScore;
      return {
        category,
        latest: latestScore,
        first: firstScore,
        change: latestScore - firstScore,
        history,
      };
    })
    .sort((left, right) => right.latest - left.latest);
}

export function ProgressView({ onBack }: ProgressViewProps) {
  const [data, setData] = useState<ProgressData | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedMode, setSelectedMode] = useState<string | null>(null);
  const [modeDetail, setModeDetail] = useState<ModeProgressDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const detailRequest = useRef(0);

  useEffect(() => {
    void loadProgress();
  }, []);

  async function loadProgress() {
    try {
      setData(await getProgress());
    } finally {
      setLoading(false);
    }
  }

  async function selectMode(mode: string) {
    const requestId = detailRequest.current + 1;
    detailRequest.current = requestId;
    setSelectedMode(mode);
    setModeDetail(null);
    setDetailError(null);
    setDetailLoading(true);

    try {
      const detail = await getModeProgress(mode);
      if (detailRequest.current === requestId) setModeDetail(detail);
    } catch {
      if (detailRequest.current === requestId) {
        setDetailError("This assessment detail is unavailable right now. Please try again.");
      }
    } finally {
      if (detailRequest.current === requestId) setDetailLoading(false);
    }
  }

  if (loading) {
    return <div className="container"><p className="loading-text">Preparing your practice intelligence...</p></div>;
  }

  if (!data) {
    return (
      <div className="container">
        <p>Progress is unavailable right now. Please try again.</p>
        <button className="back-btn" onClick={onBack}>Back</button>
      </div>
    );
  }

  const counts = data.session_counts || {};
  const reports = data.strict_reports || [];
  const modeProgress = Object.entries(data.mode_progress || {})
    .sort(([, left], [, right]) => new Date(right.last_assessed_at || 0).getTime() - new Date(left.last_assessed_at || 0).getTime());
  const practicedModes = Object.entries(counts).filter(([mode, count]) => mode !== "total" && count > 0);
  const detailReports = modeDetail?.reports || [];
  const categoryMetrics = buildCategoryMetrics(detailReports);
  const strongestCategories = categoryMetrics.slice(0, 2);
  const focusCategories = [...categoryMetrics].sort((left, right) => left.latest - right.latest).slice(0, 2);
  const latestDetailReport = detailReports[detailReports.length - 1];
  const selectedModeName = selectedMode ? modeLabel(selectedMode) : "";
  const historyCountLabel = detailReports.length === 1 ? "1 completed scored attempt" : `${detailReports.length} completed scored attempts`;

  return (
    <div className="progress-view progress-intelligence-view progress-intelligence-view--phone">
      <div className="progress-header">
        <button className="back-btn" onClick={onBack}>Back</button>
        <div>
          <p className="progress-eyebrow">Practice intelligence</p>
          <h2>Your Progress</h2>
        </div>
      </div>

      <section className="progress-trust-card">
        <div>
          <p className="progress-eyebrow">Evidence first</p>
          <h3>Progress is scoped to each practice format.</h3>
          <p>We do not blend presentation, interview, social, and speaking scores into one misleading number. Select an assessment format to inspect the rubric categories behind its score.</p>
        </div>
        <span className="progress-trust-mark" aria-hidden="true">✓</span>
      </section>

      <section className="progress-section progress-volume-section">
        <div className="progress-section-heading">
          <div>
            <p className="progress-eyebrow">Completed practice</p>
            <h3>Practice volume</h3>
          </div>
          <span className="progress-section-note">Only completed sessions count</span>
        </div>
        <div className="stats-row progress-stats-row">
          <div className="stat-card stat-card-total">
            <span className="stat-value">{counts.total || 0}</span>
            <span className="stat-label">Completed sessions</span>
          </div>
          {practicedModes.map(([mode, count]) => (
            <div key={mode} className="stat-card">
              <span className="stat-value">{count}</span>
              <span className="stat-label">{modeLabel(mode)}</span>
            </div>
          ))}
        </div>
      </section>

      {modeProgress.length > 0 && (
        <section className="progress-section">
          <div className="progress-section-heading">
            <div>
              <p className="progress-eyebrow">Mode-scoped assessments</p>
              <h3>Recent assessment movement</h3>
            </div>
            <span className="progress-section-note">Select a format to inspect its rubric</span>
          </div>
          <div className="mode-assessment-grid">
            {modeProgress.map(([mode, assessment]) => {
              const isSelected = selectedMode === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  className={`mode-assessment-card mode-assessment-card--interactive${isSelected ? " is-selected" : ""}`}
                  onClick={() => void selectMode(mode)}
                  aria-pressed={isSelected}
                  aria-controls="mode-progress-detail"
                >
                  <span className="mode-assessment-topline">
                    <span>{modeLabel(mode)}</span>
                    <span>{assessment.sample_size} assessment{assessment.sample_size === 1 ? "" : "s"}</span>
                  </span>
                  <span className="mode-assessment-scoreline">
                    <strong className={scoreClass(assessment.latest_score)}>{Math.round(assessment.latest_score)}</strong>
                    <span>/100</span>
                  </span>
                  <span className="mode-assessment-description">{MODE_DESCRIPTIONS[mode] || "Mode-specific coaching rubric"}</span>
                  <span className="mode-assessment-footer">
                    <span>{recentChange(assessment.latest_score, assessment.previous_score)}</span>
                    <time>{formatDate(assessment.last_assessed_at)}</time>
                  </span>
                  <span className="mode-assessment-open">{isSelected ? "Viewing rubric detail" : "View rubric detail"}</span>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {selectedMode && (
        <section id="mode-progress-detail" className="progress-section mode-progress-detail" aria-live="polite">
          <div className="mode-detail-heading">
            <div>
              <p className="progress-eyebrow">{selectedModeName} · selected assessment format</p>
              <h3>Rubric progress detail</h3>
            </div>
            {detailReports.length > 0 && <span className="mode-detail-evidence-count">{historyCountLabel}</span>}
          </div>

          {detailLoading && <p className="mode-detail-status">Loading completed assessment evidence…</p>}
          {detailError && <p className="mode-detail-status mode-detail-status--error" role="alert">{detailError}</p>}

          {!detailLoading && !detailError && detailReports.length === 0 && (
            <p className="mode-detail-status">No completed scored assessments are available for this format yet.</p>
          )}

          {!detailLoading && !detailError && latestDetailReport && (
            <>
              <p className="mode-detail-context">
                Category scores are compared only with earlier {selectedModeName} attempts using this same rubric. {detailReports.length > 1 ? "The change shows the newest score against the earliest visible completed assessment." : "Complete another scored attempt to see category movement."}
              </p>

              <div className="mode-detail-overview">
                <div className="mode-detail-latest-score">
                  <span>Latest assessment</span>
                  <strong className={scoreClass(latestDetailReport.overall_score)}>{Math.round(latestDetailReport.overall_score)}</strong>
                  <small>/100 · {formatDate(latestDetailReport.created_at)}</small>
                </div>
                <div className="mode-detail-insight">
                  <span>Current strengths</span>
                  <strong>{strongestCategories.map(({ category }) => categoryLabel(category)).join(" · ")}</strong>
                </div>
                <div className="mode-detail-insight mode-detail-insight--focus">
                  <span>Priority focus</span>
                  <strong>{focusCategories.map(({ category }) => categoryLabel(category)).join(" · ")}</strong>
                </div>
              </div>

              <div className="category-progress-list">
                {categoryMetrics.map((metric) => (
                  <article key={metric.category} className="category-progress-row">
                    <div className="category-progress-summary">
                      <div>
                        <strong>{categoryLabel(metric.category)}</strong>
                        <span>{detailReports.length > 1 ? `${metric.change > 0 ? "+" : ""}${Math.round(metric.change)} across visible history` : "First scored assessment"}</span>
                      </div>
                      <b className={scoreClass(metric.latest)}>{Math.round(metric.latest)}<small>/100</small></b>
                    </div>
                    <div className="category-history-bars" role="img" aria-label={`${categoryLabel(metric.category)} score history: ${metric.history.map((score) => Math.round(score)).join(", ")}`}>
                      {metric.history.map((score, index) => (
                        <span key={index} className={index === metric.history.length - 1 ? "is-latest" : ""} style={{ height: `${Math.max(8, Math.min(100, score))}%` }} />
                      ))}
                    </div>
                  </article>
                ))}
              </div>

              <div className="mode-detail-evidence-grid">
                <article>
                  <p className="progress-eyebrow">Latest evidence of progress</p>
                  <h4>What the assessment noticed</h4>
                  {latestDetailReport.strengths.length > 0 ? (
                    <ul>{latestDetailReport.strengths.slice(0, 3).map((strength, index) => <li key={index}>{strength}</li>)}</ul>
                  ) : <p>No written strength notes were recorded for this attempt.</p>}
                </article>
                <article>
                  <p className="progress-eyebrow">Next deliberate practice</p>
                  <h4>Focus for the next attempt</h4>
                  {latestDetailReport.top_actions.length > 0 ? (
                    <ol>{latestDetailReport.top_actions.slice(0, 3).map((action, index) => <li key={index}>{action}</li>)}</ol>
                  ) : <p>No next-step actions were recorded for this attempt.</p>}
                </article>
              </div>
            </>
          )}
        </section>
      )}

      {reports.length > 0 && (
        <section className="progress-section">
          <div className="progress-section-heading">
            <div>
              <p className="progress-eyebrow">Assessment ledger</p>
              <h3>Recent scored sessions</h3>
            </div>
            <span className="progress-section-note">Completed attempts only</span>
          </div>
          <div className="report-history progress-report-history">
            {reports.map((report, index) => (
              <article key={`${report.session_id}-${index}`} className="report-history-item">
                <div className={`report-score-badge ${scoreClass(report.overall_score)}`}>{Math.round(report.overall_score)}</div>
                <div className="report-history-meta">
                  <span className="report-history-mode">{modeLabel(report.mode)}</span>
                  <span className="report-history-date">{formatDate(report.created_at)} · mode-specific rubric</span>
                </div>
                {report.top_actions?.[0] && <span className="report-history-action">Next: {report.top_actions[0]}</span>}
              </article>
            ))}
          </div>
        </section>
      )}

      {data.recurring_weaknesses.length > 0 && (
        <section className="progress-section">
          <div className="progress-section-heading">
            <div><p className="progress-eyebrow">Observed patterns</p><h3>Recurring language corrections</h3></div>
            <span className="progress-section-note">May span different practice formats</span>
          </div>
          {data.recurring_weaknesses.map((weakness, index) => (
            <article key={index} className="weakness-item">
              <p className="weakness-text">“{weakness.text}”</p>
              {weakness.correction && <p className="weakness-fix">Use: {weakness.correction}</p>}
              <span className="weakness-freq">Observed {weakness.frequency} times</span>
            </article>
          ))}
        </section>
      )}

      {data.recent_improvements.length > 0 && (
        <section className="progress-section">
          <div className="progress-section-heading">
            <div><p className="progress-eyebrow">Positive evidence</p><h3>What recent feedback noticed</h3></div>
            <span className="progress-section-note">May span different practice formats</span>
          </div>
          <ul className="improvements-list">
            {data.recent_improvements.map((item, index) => <li key={index}>{item}</li>)}
          </ul>
        </section>
      )}

      {counts.total === 0 && (
        <section className="progress-empty-state">
          <strong>Your evidence ledger starts after the first completed practice.</strong>
          <span>Finish a session to see format-specific coaching and assessment history here.</span>
        </section>
      )}
    </div>
  );
}

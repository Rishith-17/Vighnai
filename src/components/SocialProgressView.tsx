/**
 * SocialProgressView — "Your Growth" trend rows for charisma skills over sessions.
 * Reads the per-skill history (0-10) from /api/social/progress and draws a tiny
 * inline sparkline + first→latest delta per skill.
 */

import { SocialProgress } from "../api";

interface SocialProgressViewProps {
  progress: SocialProgress | null;
  onBack: () => void;
}

const SKILL_LABELS: Record<string, string> = {
  social_overall: "Overall charisma",
  confidence: "Confidence",
  warmth: "Warmth",
  humor: "Humor",
  conversation_flow: "Conversation flow",
  active_listening: "Active listening",
  delivery: "Delivery",
};

function label(key: string) {
  return SKILL_LABELS[key] || key.replace(/_/g, " ");
}

function Sparkline({ points }: { points: number[] }) {
  if (points.length === 0) return null;
  const w = 96, h = 28, pad = 2;
  const max = 10, min = 0;
  const step = points.length > 1 ? (w - pad * 2) / (points.length - 1) : 0;
  const y = (v: number) => h - pad - ((v - min) / (max - min)) * (h - pad * 2);
  const d = points.map((v, i) => `${i === 0 ? "M" : "L"}${(pad + i * step).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const last = points[points.length - 1];
  return (
    <svg className="spark" width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true">
      <path d={d} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={pad + (points.length - 1) * step} cy={y(last)} r="2.5" fill="currentColor" />
    </svg>
  );
}

export function SocialProgressView({ progress, onBack }: SocialProgressViewProps) {
  const history = progress?.history || {};
  // Order: overall first, then the rest alphabetically by label.
  const keys = Object.keys(history).sort((a, b) => {
    if (a === "social_overall") return -1;
    if (b === "social_overall") return 1;
    return label(a).localeCompare(label(b));
  });
  const hasData = keys.some((k) => (history[k] || []).length > 0);

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>📈 Your Growth</h2>
        <button className="end-btn" onClick={onBack}>Back</button>
      </div>

      {!hasData ? (
        <div className="progress-empty">
          <p>Practice a few conversations and your charisma skills will start trending here.</p>
        </div>
      ) : (
        <div className="growth-list">
          {keys.map((k) => {
            const series = (history[k] || []).map((p) => p.score);
            if (series.length === 0) return null;
            const first = series[0];
            const last = series[series.length - 1];
            const delta = Math.round((last - first) * 10) / 10;
            const trendCls = delta > 0.2 ? "up" : delta < -0.2 ? "down" : "flat";
            return (
              <div key={k} className={`growth-row ${k === "social_overall" ? "overall" : ""}`}>
                <div className="growth-info">
                  <span className="growth-name">{label(k)}</span>
                  <span className="growth-values">
                    {series.map((s, i) => (
                      <span key={i}>{s.toFixed(1)}{i < series.length - 1 ? " → " : ""}</span>
                    ))}
                  </span>
                </div>
                <div className={`growth-spark ${trendCls}`}><Sparkline points={series} /></div>
                <span className={`growth-delta ${trendCls}`}>
                  {delta > 0 ? "+" : ""}{delta.toFixed(1)}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

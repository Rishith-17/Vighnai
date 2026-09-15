/**
 * Consistent "how it works" screen for every practice mode.
 * Mode metadata lives in the canonical registry in ../modes.
 */

import type { ModeAccent, ModeIntroContent } from "../modes";

export { MODE_ACCENTS, MODE_INTROS } from "../modes";
export type { ModeIntroContent } from "../modes";

interface ModeIntroProps {
  content: ModeIntroContent;
  onStart: () => void;
  onExit?: () => void;
  starting?: boolean;
  accent?: ModeAccent;
  variant?: "presentation";
}

export function ModeIntro({ content, onStart, onExit, starting, accent = "mint", variant }: ModeIntroProps) {
  const [modeName, ...activityTitleParts] = content.title.split(" — ");
  const activityTitle = activityTitleParts.join(" — ") || modeName;

  return (
    <div className={`intro-screen${variant ? ` intro-screen--${variant}` : ""}`}>
      <div className="intro-topbar">
        <button className="intro-back" onClick={onExit} aria-label="Back">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M15 18l-6-6 6-6" />
          </svg>
          <span>Back</span>
        </button>
      </div>

      <div className={`intro-hero ${accent}`}>
        <div className="intro-hero-badge">{content.icon}</div>
        <div className="intro-hero-copy">
          <p className="intro-eyebrow">Practice Mode</p>
          <h1>
            <span className="intro-mode-name">{modeName}</span>
            <span className="intro-mode-title">{activityTitle}</span>
          </h1>
          <p className="intro-hero-tagline">{content.tagline}</p>
          <button className="intro-cta" onClick={onStart} disabled={starting}>
            {starting ? "Starting…" : content.startLabel || "Start"}
            {!starting && (
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                <path d="M5 12h14M13 6l6 6-6 6" />
              </svg>
            )}
          </button>
        </div>
      </div>

      <div className="intro-details">
        <div className="intro-panel">
          <span className="intro-panel-label">How it works</span>
          <ol className="intro-steps">
            {content.steps.map((step, index) => (
              <li key={step}>
                <span className="intro-step-num">{index + 1}</span>
                <span className="intro-step-text">{step}</span>
              </li>
            ))}
          </ol>
        </div>

        {content.tips && content.tips.length > 0 && (
          <div className="intro-panel intro-panel-tips">
            <span className="intro-panel-label">Tips for a great session</span>
            <ul className="intro-tips">
              {content.tips.map((tip) => (
                <li key={tip}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" className="intro-tip-check">
                    <path d="M20 6L9 17l-5-5" />
                  </svg>
                  <span>{tip}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

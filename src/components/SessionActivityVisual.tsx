import type { CSSProperties } from "react";
import type { ModeId } from "../modes";

type ActivityState = "idle" | "listening" | "recording" | "processing" | "speaking" | "paused";
type ActivityPresentation = "stage" | "indicator" | "button";

interface SessionActivityVisualProps {
  mode: ModeId;
  state: ActivityState;
  audioLevel: number;
  presentation?: ActivityPresentation;
  gain?: number;
  inactiveOpacity?: number;
}

/**
 * Visual-only voice activity signal. Parents keep ownership of microphone,
 * recording, TTS, and session state; this component only reflects that state.
 */
export function SessionActivityVisual({
  mode,
  state,
  audioLevel,
  presentation = "indicator",
  gain = 0.8,
  inactiveOpacity = 0.6,
}: SessionActivityVisualProps) {
  const visualStyle = {
    "--activity-scale": 1 + audioLevel * gain,
    "--activity-opacity": state === "recording" ? 1 : inactiveOpacity,
  } as CSSProperties;

  const Container = presentation === "button" ? "span" : "div";

  return (
    <Container
      className={`session-activity session-activity--${presentation} session-activity--${mode} session-activity--${state}`}
      style={visualStyle}
      aria-hidden="true"
    >
      <span className="session-activity-ring session-activity-ring--outer" />
      <span className="session-activity-ring session-activity-ring--inner" />
      <span className="session-activity-frame">
        <ActivityGlyph mode={mode} />
      </span>
    </Container>
  );
}

function ActivityGlyph({ mode }: { mode: ModeId }) {
  switch (mode) {
    case "conversation":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <path d="M10 16c0-6 6-10 14-10h12c8 0 14 4 14 10v8c0 6-6 10-14 10H25l-9 8v-8c-4-2-6-5-6-10V16Z" />
          <path d="M30 43h10c8 0 14-4 14-10v-6" />
          <circle cx="22" cy="20" r="1.6" /><circle cx="30" cy="20" r="1.6" /><circle cx="38" cy="20" r="1.6" />
        </svg>
      );
    case "interview":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <circle cx="32" cy="32" r="20" /><circle cx="32" cy="32" r="11" /><circle cx="32" cy="32" r="3" />
          <path d="M32 6v9M32 49v9M6 32h9M49 32h9" />
        </svg>
      );
    case "confidence":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <path d="M32 7c5 10 16 14 16 28 0 10-7 19-16 19s-16-9-16-19C16 25 27 18 32 7Z" />
          <path d="M32 29c3 4 6 6 6 11a6 6 0 1 1-12 0c0-5 3-7 6-11Z" />
        </svg>
      );
    case "presentation":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <rect x="9" y="10" width="46" height="34" rx="4" /><path d="M32 44v11M22 55h20" />
          <path d="M18 34V26M27 34V19M36 34V23M45 34V15" />
        </svg>
      );
    case "resume-interview":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <path d="M18 7h20l10 10v40H18V7Z" /><path d="M38 7v11h10M25 29h16M25 37h16M25 45h10" />
          <circle cx="48" cy="47" r="8" /><path d="M53.5 52.5 59 58" />
        </svg>
      );
    case "fundamentals":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <path d="M15 32v-5M23 42V21M31 52V12M39 43V21M47 34v-7" />
        </svg>
      );
    case "social":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph session-activity-heart" focusable="false">
          <path d="M32 53S10 40 10 23c0-7 5-12 12-12 5 0 8 3 10 7 2-4 5-7 10-7 7 0 12 5 12 12 0 17-22 30-22 30Z" />
        </svg>
      );
    case "project-defense":
      return (
        <svg viewBox="0 0 64 64" className="session-activity-glyph" focusable="false">
          <path d="M32 7 52 15v14c0 13-8 23-20 28-12-5-20-15-20-28V15l20-8Z" />
          <path d="m22 32 7 7 14-15" />
        </svg>
      );
  }
}

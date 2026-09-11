/**
 * ModeIntro — a consistent "how it works" card shown as the first step of every
 * practice mode. Explains what the mode is, what the user will do, a few tips,
 * then a Start button.
 */

export interface ModeIntroContent {
  icon: string;
  title: string;
  tagline: string;
  steps: string[];
  tips?: string[];
  startLabel?: string;
}

interface ModeIntroProps {
  content: ModeIntroContent;
  onStart: () => void;
  onExit?: () => void;
  starting?: boolean;
  /** Visual accent theme. */
  accent?: "mint" | "coral" | "blue" | "gold" | "ink";
}

export function ModeIntro({ content, onStart, onExit, starting, accent = "mint" }: ModeIntroProps) {
  return (
    <div className="intro-screen">
      <div className="intro-topbar">
        <button className="intro-back" onClick={onExit} aria-label="Back">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M15 18l-6-6 6-6" />
          </svg>
          <span>Back</span>
        </button>
      </div>

      {/* Premium hero band */}
      <div className={`intro-hero ${accent}`}>
        <div className="intro-hero-badge">{content.icon}</div>
        <div className="intro-hero-copy">
          <p className="intro-eyebrow">Practice Mode</p>
          <h1>{content.title}</h1>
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

      {/* Two-column details (stacks on mobile) */}
      <div className="intro-details">
        <div className="intro-panel">
          <span className="intro-panel-label">How it works</span>
          <ol className="intro-steps">
            {content.steps.map((s, i) => (
              <li key={i}>
                <span className="intro-step-num">{i + 1}</span>
                <span className="intro-step-text">{s}</span>
              </li>
            ))}
          </ol>
        </div>

        {content.tips && content.tips.length > 0 && (
          <div className="intro-panel intro-panel-tips">
            <span className="intro-panel-label">Tips for a great session</span>
            <ul className="intro-tips">
              {content.tips.map((t, i) => (
                <li key={i}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" className="intro-tip-check">
                    <path d="M20 6L9 17l-5-5" />
                  </svg>
                  <span>{t}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  );
}

// ── Intro content for every mode ──

export const MODE_INTROS: Record<string, ModeIntroContent> = {
  conversation: {
    icon: "💬",
    title: "Conversation",
    tagline: "Practice everyday English in a natural, flowing chat — a new topic every time.",
    steps: [
      "Press Start and the mic opens automatically.",
      "Just talk — the AI listens and replies when you pause.",
      "Keep the conversation going as long as you like.",
      "Press End Session when you're done to get feedback.",
    ],
    tips: [
      "Speak naturally, in full sentences — don't worry about mistakes.",
      "Each session picks a fresh topic, so you never repeat the same chat.",
    ],
    startLabel: "Start Conversation",
  },
  interview: {
    icon: "🎯",
    title: "Mock Interview",
    tagline: "A realistic, adaptive job interview that adjusts to your answers.",
    steps: [
      "Press Start — the interviewer greets you and begins.",
      "Answer each question out loud; it asks one at a time.",
      "It moves through phases: intro, background, projects, behavioral, problem-solving, and pressure questions.",
      "Press End Session to finish and get scored feedback.",
    ],
    tips: [
      "Use the STAR method for behavioral questions (Situation, Task, Action, Result).",
      "Be specific — give concrete examples and numbers.",
    ],
    startLabel: "Start Interview",
  },
  confidence: {
    icon: "🎤",
    title: "Confidence Practice",
    tagline: "Short speaking challenges to build fluency, delivery, and confidence.",
    steps: [
      "Press Start to receive a speaking challenge.",
      "Speak your response out loud when prompted.",
      "You'll get focused feedback on delivery and confidence.",
      "Press End Session to wrap up.",
    ],
    tips: [
      "Slow down and pause between points — it sounds more confident.",
      "Try to cut filler words like 'um', 'uh', and 'like'.",
    ],
    startLabel: "Start Practice",
  },
  presentation: {
    icon: "📊",
    title: "Presentation Practice",
    tagline: "Upload your slides, present them out loud, then handle audience Q&A.",
    steps: [
      "Upload your presentation (.pptx or .pdf).",
      "Pick the full deck or a single slide — get a suggested script for any slide.",
      "Present hands-free — your mic stays open while you speak.",
      "Answer the audience Q&A, then get a strict 0–100 report.",
    ],
    tips: [
      "Start with a clear one-line overview of your topic.",
      "Cover each slide's key points; a strong closing lifts your score.",
    ],
    startLabel: "Get Started",
  },
  "resume-interview": {
    icon: "📄",
    title: "Resume Interview",
    tagline: "Upload your resume for a professional, company-style interview tailored to your experience.",
    steps: [
      "Upload your resume (PDF, DOCX, TXT, or an image — OCR handles scans).",
      "The interviewer asks questions specific to YOUR resume.",
      "Answer hands-free; it adapts through interview phases.",
      "Ends after 5 minutes (or when you click End) with a strict 0–100 report.",
    ],
    tips: [
      "Ground your answers in real projects and results from your resume.",
      "Be ready to go deeper on anything you listed.",
    ],
    startLabel: "Get Started",
  },
  fundamentals: {
    icon: "🗣️",
    title: "Speaking Fundamentals",
    tagline: "Free-speech practice focused on grammar, pronunciation, pace, and fluency.",
    steps: [
      "Press Start to get a simple speaking prompt.",
      "Speak freely for about a minute, hands-free.",
      "Your grammar, pronunciation, pace, and fluency are measured.",
      "Finish to get a strict 0–100 report with corrections.",
    ],
    tips: [
      "Aim for a steady pace (~110–160 words/min).",
      "Speak in complete sentences to show clear grammar.",
    ],
    startLabel: "Get Started",
  },
  social: {
    icon: "💛",
    title: "Social Confidence",
    tagline: "Build charisma and connection — practice real conversations or get advice on your situation.",
    steps: [
      "Choose Practice (roleplay a conversation) or Advice (describe your situation).",
      "Practice: pick a scenario and talk hands-free with a realistic person.",
      "Advice: tell us what's going on and get concrete, kind coaching.",
      "Practice gives you a charisma report with green flags and things to improve.",
    ],
    tips: [
      "Ask genuine questions, but share about yourself too — don't interview them.",
      "Confidence is warmth + being relaxed, not trying too hard.",
    ],
    startLabel: "Get Started",
  },
  "project-defense": {
    icon: "🛡️",
    title: "Project Defense",
    tagline: "Present your project, then face a tough panel that grills you — like a real defense or pitch.",
    steps: [
      "Fill in your project details and pick a panel (investor, technical, academic, hackathon).",
      "Present your project out loud, hands-free.",
      "Face adversarial questions that probe your weakest points.",
      "Get a strict report + the 'holes' a real panel would attack.",
    ],
    tips: [
      "Know WHY you made each decision — be ready to defend it.",
      "Don't hand-wave under pressure; specifics beat buzzwords.",
    ],
    startLabel: "Get Started",
  },
};

// Accent theme per mode (matches the app's light workspace palette).
export const MODE_ACCENTS: Record<string, "mint" | "coral" | "blue" | "gold" | "ink"> = {
  conversation: "mint",
  interview: "ink",
  confidence: "coral",
  presentation: "blue",
  "resume-interview": "gold",
  fundamentals: "mint",
  social: "coral",
  "project-defense": "ink",
};

export const MODE_IDS = [
  "conversation",
  "interview",
  "confidence",
  "presentation",
  "resume-interview",
  "fundamentals",
  "social",
  "project-defense",
  "group-discussion",
] as const;

// `interview` remains in this compatibility union because recommendations,
// persistence, and the shared realtime audio hook use the canonical mode ID.
// Its transport/runtime is nevertheless dedicated; use isDedicatedRuntimeMode
// before selecting a backend route.
export const CONVERSATIONAL_MODE_IDS = ["conversation", "interview", "confidence"] as const;
export const DEDICATED_RUNTIME_MODE_IDS = ["interview"] as const;
export const SPECIALIZED_MODE_IDS = [
  "presentation",
  "resume-interview",
  "fundamentals",
  "social",
  "project-defense",
  "group-discussion",
] as const;

export type ModeId = (typeof MODE_IDS)[number];
export type ConversationalModeId = (typeof CONVERSATIONAL_MODE_IDS)[number];
export type DedicatedRuntimeModeId = (typeof DEDICATED_RUNTIME_MODE_IDS)[number];
export type SpecializedModeId = (typeof SPECIALIZED_MODE_IDS)[number];
export type PersistedModeId =
  | ConversationalModeId
  | "presentation"
  | "resume_interview"
  | "fundamentals"
  | "social"
  | "project_defense"
  | "group_discussion";
export type ModeAccent = "mint" | "coral" | "blue" | "gold" | "ink";

export interface ModeIntroContent {
  icon: string;
  title: string;
  tagline: string;
  steps: readonly string[];
  tips?: readonly string[];
  startLabel?: string;
}

interface ModeDefinition {
  id: ModeId;
  persistedId: PersistedModeId;
  label: string;
  accent: ModeAccent;
  launch: "conversation" | "screen";
  intro: ModeIntroContent;
}

export const MODE_REGISTRY = {
  conversation: {
    id: "conversation", persistedId: "conversation", label: "Baatcheet", accent: "mint", launch: "conversation",
    intro: { icon: "💬", title: "Baatcheet — Free conversation", tagline: "Practice everyday English in a natural, flowing chat — a fresh topic every time.", steps: ["Press Start and the mic opens automatically.", "Talk naturally — the AI listens and replies when you pause.", "Keep the conversation going as long as you like.", "End the session whenever you are ready for feedback."], tips: ["Speak in full sentences without worrying about mistakes.", "Every session brings a fresh topic, so the chat stays natural."], startLabel: "Start Baatcheet" },
  },
  interview: {
    id: "interview", persistedId: "interview", label: "Mulaqat", accent: "ink", launch: "screen",
    intro: { icon: "🎯", title: "Mulaqat — Interview rehearsal", tagline: "A realistic, adaptive job interview that responds to your answers.", steps: ["Press Start and your interviewer begins.", "Answer each question out loud, one at a time.", "Move through realistic interview phases and follow-ups.", "End the session for scored feedback."], tips: ["Use the STAR method for behavioral questions.", "Specific examples and numbers make your answers credible."], startLabel: "Start Mulaqat" },
  },
  confidence: {
    id: "confidence", persistedId: "confidence", label: "Honsla", accent: "coral", launch: "screen",
    intro: { icon: "🎤", title: "Honsla — Confidence practice", tagline: "Short speaking challenges to build fluency, delivery, and confidence.", steps: ["Press Start to receive a speaking challenge.", "Speak your response out loud when prompted.", "Receive focused feedback on delivery and confidence.", "End the session to wrap up."], tips: ["Slow down and pause between ideas — it sounds confident.", "Reduce filler words such as ‘um’, ‘uh’, and ‘like’."], startLabel: "Start Honsla" },
  },
  presentation: {
    id: "presentation", persistedId: "presentation", label: "Prastuti", accent: "blue", launch: "screen",
    intro: { icon: "📊", title: "Prastuti — Presentation rehearsal", tagline: "Upload your slides, present them out loud, then handle audience Q&A.", steps: ["Upload your presentation (.pptx or .pdf).", "Pick a full deck or single slide and review focus points.", "Present out loud while your delivery is captured.", "Answer audience Q&A, then receive a strict 0–100 report."], tips: ["Open with a one-line overview of your topic.", "Cover each slide’s key point and close with intention."], startLabel: "Begin Prastuti" },
  },
  "resume-interview": {
    id: "resume-interview", persistedId: "resume_interview", label: "Parichay", accent: "gold", launch: "screen",
    intro: { icon: "📄", title: "Parichay — Resume interview", tagline: "Upload your resume for a professional interview built around your experience.", steps: ["Upload your resume (PDF, DOCX, TXT, or an image).", "Receive questions specific to your background.", "Answer out loud as the interview adapts through its phases.", "Finish with a strict 0–100 report."], tips: ["Ground your answers in real projects and results.", "Prepare to go deeper on everything in your resume."], startLabel: "Begin Parichay" },
  },
  fundamentals: {
    id: "fundamentals", persistedId: "fundamentals", label: "Aadhar", accent: "mint", launch: "screen",
    intro: { icon: "🗣️", title: "Aadhar — Speaking fundamentals", tagline: "Free-speech practice for grammar, pronunciation, pace, and fluency.", steps: ["Press Start to receive a simple speaking prompt.", "Speak freely for about two minutes (or at least 220 words).", "Your grammar, pronunciation, pace, and fluency are measured.", "Finish for a strict 0–100 report with corrections."], tips: ["Aim for a steady pace of roughly 110–160 words/min.", "Complete sentences make your grammar clear."], startLabel: "Begin Aadhar" },
  },
  social: {
    id: "social", persistedId: "social", label: "Mehfil", accent: "coral", launch: "screen",
    intro: { icon: "💛", title: "Mehfil — Social confidence", tagline: "Build charisma and connection through practice or situation-specific advice.", steps: ["Choose Practice or Advice for what you need now.", "Roleplay a conversation with a realistic persona.", "Review the moments that shaped the interaction.", "Retry an important moment and see what improves."], tips: ["Ask genuine questions, and share about yourself too.", "Confidence is warmth and ease — not trying too hard."], startLabel: "Enter Mehfil" },
  },
  "project-defense": {
    id: "project-defense", persistedId: "project_defense", label: "Tark", accent: "ink", launch: "screen",
    intro: { icon: "🛡️", title: "Tark — Project defense", tagline: "Present your project, then face a tough panel that probes your decisions.", steps: ["Add your project details and choose a panel.", "Present your project out loud.", "Face questions about weak assumptions and trade-offs.", "Receive a strict report and the holes a panel may attack."], tips: ["Know why you made every important decision.", "Specific answers beat buzzwords under pressure."], startLabel: "Begin Tark" },
  },
  "group-discussion": {
    id: "group-discussion", persistedId: "group_discussion", label: "Charcha", accent: "blue", launch: "screen",
    intro: { icon: "👥", title: "Charcha — Group discussion", tagline: "Face a live panel of speakers who argue, interrupt, and build on points — enter, hold your ground, and lead.", steps: ["Pick a topic and difficulty, then meet your panel.", "The panel opens the discussion — cut in to make your point.", "Respond to others by name, counter, and stay in it.", "End for a placement-style GD evaluation."], tips: ["Enter early with a clear, structured point.", "Reference others by name and build on what they said.", "Try to summarise near the end to stand out."], startLabel: "Enter Charcha" },
  },
} satisfies Record<ModeId, ModeDefinition>;

const MODE_ID_SET = new Set<string>(MODE_IDS);
const CONVERSATIONAL_MODE_SET = new Set<string>(CONVERSATIONAL_MODE_IDS);
const DEDICATED_RUNTIME_MODE_SET = new Set<string>(DEDICATED_RUNTIME_MODE_IDS);
const PERSISTED_TO_MODE = Object.fromEntries(
  MODE_IDS.map((id) => [MODE_REGISTRY[id].persistedId, id]),
) as Record<PersistedModeId, ModeId>;

export const MODE_INTROS: Record<ModeId, ModeIntroContent> = {
  conversation: MODE_REGISTRY.conversation.intro,
  interview: MODE_REGISTRY.interview.intro,
  confidence: MODE_REGISTRY.confidence.intro,
  presentation: MODE_REGISTRY.presentation.intro,
  "resume-interview": MODE_REGISTRY["resume-interview"].intro,
  fundamentals: MODE_REGISTRY.fundamentals.intro,
  social: MODE_REGISTRY.social.intro,
  "project-defense": MODE_REGISTRY["project-defense"].intro,
  "group-discussion": MODE_REGISTRY["group-discussion"].intro,
};

export const MODE_ACCENTS: Record<ModeId, ModeAccent> = {
  conversation: MODE_REGISTRY.conversation.accent,
  interview: MODE_REGISTRY.interview.accent,
  confidence: MODE_REGISTRY.confidence.accent,
  presentation: MODE_REGISTRY.presentation.accent,
  "resume-interview": MODE_REGISTRY["resume-interview"].accent,
  fundamentals: MODE_REGISTRY.fundamentals.accent,
  social: MODE_REGISTRY.social.accent,
  "project-defense": MODE_REGISTRY["project-defense"].accent,
  "group-discussion": MODE_REGISTRY["group-discussion"].accent,
};

export function isModeId(value: unknown): value is ModeId {
  return typeof value === "string" && MODE_ID_SET.has(value);
}

export function isConversationalMode(value: unknown): value is ConversationalModeId {
  return typeof value === "string" && CONVERSATIONAL_MODE_SET.has(value);
}

export function isDedicatedRuntimeMode(value: unknown): value is DedicatedRuntimeModeId {
  return typeof value === "string" && DEDICATED_RUNTIME_MODE_SET.has(value);
}

export function toPersistedModeId(mode: ModeId): PersistedModeId {
  return MODE_REGISTRY[mode].persistedId;
}

export function fromPersistedModeId(value: unknown): ModeId | null {
  if (typeof value !== "string") return null;
  return PERSISTED_TO_MODE[value as PersistedModeId] ?? null;
}

/**
 * API client for communicating with the Python backend sidecar.
 */

const SIDECAR_URL = "http://localhost:8741";

// ── Types ──

export interface HealthResponse {
  status: string;
  message: string;
  version: string;
}

export interface HomeData {
  profile: { name: string; english_level: string; onboarding_completed: boolean };
  scores: Record<string, number>;
  daily_plan: DailyPlanItem[];
  recent_sessions: SessionSummaryItem[];
  recurring_weaknesses: { text: string; frequency: number; category: string }[];
}

export interface DailyPlanItem {
  mode: string;
  topic: string;
  duration_minutes: number;
  description: string;
}

export interface SessionSummaryItem {
  id: number;
  type: string;
  topic: string;
  duration_seconds: number;
  status: string;
  created_at: string | null;
}

export interface CoachRecommendation {
  mode: string;
  topic: string;
  reason: string;
  difficulty: number;
  duration_minutes: number;
  exercise_description: string;
}

export interface ConversationResponse {
  user_text: string;
  response_text: string;
  audio_base64: string;
}

export interface ProgressData {
  trends: Record<string, { score: number; recorded_at: string | null }[]>;
  current_scores: Record<string, number>;
  recurring_weaknesses: { text: string; correction: string; frequency: number; category: string }[];
  recent_improvements: string[];
  session_counts: Record<string, number>;
  strict_reports?: {
    session_id: number;
    mode: string;
    overall_score: number;
    category_scores: Record<string, number>;
    top_actions: string[];
    created_at: string | null;
  }[];
}

export interface FeedbackData {
  session_id: number;
  overall_score: number;
  strongest_area: string;
  biggest_weakness: string;
  important_mistakes: { original: string; correction: string; explanation: string }[];
  filler_words: string[];
  what_improved: string[];
  what_needs_work: string[];
  skill_scores: Record<string, number>;
  recommended_next_practice: string;
}

// ── Presentation & Resume Interview (document-driven modes) ──

export interface SlideInfo {
  index: number;
  title: string;
  bullets: string[];
  notes: string;
  text: string;
}

export interface PresentationPlan {
  focus_points: string[];
  opening_tip: string;
  estimated_minutes: number;
  encouragement: string;
}

export interface PresentationUploadResponse {
  artifact_id: number;
  filename: string;
  slide_count: number;
  slides: SlideInfo[];
}

export interface PresentationStartResponse {
  session_id: number;
  mode: string;
  slides_in_scope: SlideInfo[];
  total_slides: number;
  plan: PresentationPlan;
}

export interface QAQuestionResponse {
  phase: string;
  question?: string;
  question_index?: number;
  total_questions?: number;
  qa_complete?: boolean;
  user_text?: string;
}

export interface ResumeUploadResponse {
  artifact_id: number;
  filename: string;
  sections: string[];
  char_count: number;
}

export interface ResumeInterviewStartResponse {
  session_id: number;
  opening_message: string;
  phase: string;
  target_role: string;
  candidate_name: string;
}

/** Strict 0-100 scoring report shared by presentation, resume-interview, and fundamentals modes. */
export interface StrictReportData {
  session_id: number;
  mode: string;
  overall_score: number; // 0-100
  category_scores: Record<string, number>; // 0-100 each
  top_actions: string[];
  strengths: string[];
  confidence_note: string;
  summary: string;
  corrected_examples?: { you_said: string; better: string; why: string }[];
  metrics?: SpeechMetricsData;
  green_flags?: string[];   // social mode
  red_flags?: string[];     // social mode
  poke_holes?: string[];    // project-defense mode
  // Social coached-rehearsal extras
  moments?: SocialMoment[];
  objective?: string;
  objective_met?: { met: boolean; note: string };
  skills?: { strongest?: SocialSkill; improve?: SocialSkill };
  real_life_challenge?: string;
  transcript?: { role: string; text: string; timestamp?: string }[];
}

export type MomentType = "great" | "improve" | "missed";

export interface SocialMoment {
  type: MomentType;
  you_said: string;
  what_happened: string;
  why: string;
  better: string;
  skill: string;
}

export interface SocialSkill {
  name: string;
  score: number; // 0-100
  why: string;
}

export interface SocialMomentRetry {
  user_text: string;
  original_user_line: string;
  new_user_line: string;
  better: boolean;
  improvement_note: string;
  skill: string;
}

export interface SocialProgress {
  history: Record<string, { score: number; at: string | null }[]>;
}

/** Objective delivery metrics measured from the audio + transcript. */
export interface SpeechMetricsData {
  duration_seconds: number;
  word_count: number;
  words_per_minute: number;
  pace_verdict: string; // slow | good | fast | unknown
  filler_count: number;
  filler_words_found: string[];
  filler_rate_per_min: number;
  hedging_count: number;
  stumble_count: number;
  long_pause_count: number;
  total_pause_seconds: number;
  likely_mispronounced: string[];
  speaking_ratio: number;
}

// ── Fundamentals mode ──

export interface FundamentalsStartResponse {
  session_id: number;
  prompt: string;
  instruction: string;
}

export interface FundamentalsSegmentResponse {
  recorded: boolean;
  word_count: number;
  duration_seconds: number;
  words_per_minute: number;
  pace_verdict: string;
  filler_count: number;
  user_text: string;
}

// ── Slide content generation ──

export interface GeneratedSlide {
  index: number;
  title: string;
  bullets: string[];
  script: string;
}

export interface GeneratedDeck {
  title: string;
  topic: string;
  enriched: boolean;
  slide_count: number;
  slides: GeneratedSlide[];
  artifact_id: number;
}

export interface SlideScriptResponse {
  title: string;
  script: string;
  delivery_tips: string[];
  enriched: boolean;
}

// ── API Calls ──

export async function checkHealth(): Promise<HealthResponse> {
  const res = await fetch(`${SIDECAR_URL}/health`);
  if (!res.ok) throw new Error("Backend unavailable");
  return res.json();
}

export async function getHomeData(): Promise<HomeData> {
  const res = await fetch(`${SIDECAR_URL}/api/home`);
  if (!res.ok) throw new Error("Failed to load home data");
  return res.json();
}

export async function getCoachRecommendation(): Promise<CoachRecommendation> {
  const res = await fetch(`${SIDECAR_URL}/api/home/coach-me`);
  if (!res.ok) throw new Error("Failed to get recommendation");
  return res.json();
}

export async function startSession(mode: string, topic: string = ""): Promise<{ session_id: number }> {
  const res = await fetch(`${SIDECAR_URL}/api/session/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, topic }),
  });
  if (!res.ok) throw new Error("Failed to start session");
  return res.json();
}

export async function endSession(sessionId: number): Promise<unknown> {
  const res = await fetch(`${SIDECAR_URL}/api/session/${sessionId}/end`, { method: "POST" });
  if (!res.ok) throw new Error("Failed to end session");
  return res.json();
}

export async function sendAudioMessage(
  audioBlob: Blob,
  sessionId: number | null,
  mode: string = "conversation"
): Promise<ConversationResponse> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  if (sessionId !== null) formData.append("session_id", sessionId.toString());
  formData.append("mode", mode);

  const res = await fetch(`${SIDECAR_URL}/api/conversation/message`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function analyzeSession(sessionId: number): Promise<FeedbackData> {
  const res = await fetch(`${SIDECAR_URL}/api/feedback/${sessionId}/analyze`, { method: "POST" });
  if (!res.ok) throw new Error("Analysis failed");
  return res.json();
}

export async function getProgress(): Promise<ProgressData> {
  const res = await fetch(`${SIDECAR_URL}/api/progress`);
  if (!res.ok) throw new Error("Failed to load progress");
  return res.json();
}

export async function completeOnboarding(data: {
  name: string;
  career_goal: string;
  target_role: string;
  current_english_level: string;
  main_goals: string[];
  preferred_practice_duration: number;
}): Promise<{ status: string; message: string }> {
  const res = await fetch(`${SIDECAR_URL}/api/profile/onboarding`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error("Onboarding failed");
  return res.json();
}

export async function prepareTryAgain(
  original: string,
  correction: string,
  explanation: string
): Promise<{ correction: string; explanation: string; audio_base64: string; instruction: string }> {
  const res = await fetch(`${SIDECAR_URL}/api/try-again/prepare`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ original, correction, explanation }),
  });
  if (!res.ok) throw new Error("Failed to prepare correction");
  return res.json();
}

// ── Presentation Mode ──

async function extractError(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    return body?.detail || fallback;
  } catch {
    return fallback;
  }
}

export async function uploadPresentation(file: File): Promise<PresentationUploadResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  const res = await fetch(`${SIDECAR_URL}/api/presentation/upload`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to upload presentation"));
  return res.json();
}

export async function startPresentation(
  artifactId: number,
  mode: "full" | "slide",
  slideIndex?: number
): Promise<PresentationStartResponse> {
  const res = await fetch(`${SIDECAR_URL}/api/presentation/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ artifact_id: artifactId, mode, slide_index: slideIndex ?? null }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start presentation"));
  return res.json();
}

/** Send a chunk of spoken delivery (silent — no AI response). */
export async function sendPresentationDelivery(
  audioBlob: Blob,
  sessionId: number
): Promise<ConversationResponse & { delivery_word_count?: number }> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", sessionId.toString());
  const res = await fetch(`${SIDECAR_URL}/api/presentation/message`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, `Delivery failed (HTTP ${res.status})`));
  return res.json();
}

export async function startPresentationQA(sessionId: number): Promise<QAQuestionResponse> {
  const res = await fetch(`${SIDECAR_URL}/api/presentation/${sessionId}/qa/start`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start Q&A"));
  return res.json();
}

export async function answerPresentationQA(
  audioBlob: Blob,
  sessionId: number
): Promise<QAQuestionResponse> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  const res = await fetch(`${SIDECAR_URL}/api/presentation/${sessionId}/qa/answer`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, `Answer failed (HTTP ${res.status})`));
  return res.json();
}

export async function finishPresentation(sessionId: number): Promise<StrictReportData> {
  const res = await fetch(`${SIDECAR_URL}/api/presentation/${sessionId}/finish`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score presentation"));
  return res.json();
}

// ── Resume Interview Mode ──

export async function uploadResume(file: File): Promise<ResumeUploadResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  const res = await fetch(`${SIDECAR_URL}/api/resume-interview/upload`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to upload resume"));
  return res.json();
}

export async function startResumeInterview(artifactId: number): Promise<ResumeInterviewStartResponse> {
  const res = await fetch(`${SIDECAR_URL}/api/resume-interview/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ artifact_id: artifactId }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start interview"));
  return res.json();
}

/** Send a spoken answer; returns the interviewer's next question. */
export async function sendResumeInterviewMessage(
  audioBlob: Blob,
  sessionId: number
): Promise<ConversationResponse & { phase?: string; is_closing?: boolean }> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", sessionId.toString());
  const res = await fetch(`${SIDECAR_URL}/api/resume-interview/message`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, `Answer failed (HTTP ${res.status})`));
  return res.json();
}

export async function endResumeInterview(sessionId: number): Promise<StrictReportData> {
  const res = await fetch(`${SIDECAR_URL}/api/resume-interview/${sessionId}/end`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score interview"));
  return res.json();
}

// ── Fundamentals mode ──

export async function startFundamentals(): Promise<FundamentalsStartResponse> {
  const res = await fetch(`${SIDECAR_URL}/api/fundamentals/start`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start fundamentals"));
  return res.json();
}

export async function sendFundamentalsSpeech(
  audioBlob: Blob,
  sessionId: number
): Promise<FundamentalsSegmentResponse> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", sessionId.toString());
  const res = await fetch(`${SIDECAR_URL}/api/fundamentals/message`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, `Recording failed (HTTP ${res.status})`));
  return res.json();
}

export async function finishFundamentals(sessionId: number): Promise<StrictReportData> {
  const res = await fetch(`${SIDECAR_URL}/api/fundamentals/${sessionId}/finish`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score fundamentals"));
  return res.json();
}

// ── Slide content generation ──

export async function generateDeck(
  topic: string,
  numSlides: number = 6,
  enrich: boolean = false
): Promise<GeneratedDeck> {
  const res = await fetch(`${SIDECAR_URL}/api/presentation/generate-deck`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic, num_slides: numSlides, enrich }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to generate deck"));
  return res.json();
}

// ── Text-to-Speech (Deepgram, with browser fallback) ──

export interface TTSResponse {
  audio_base64: string;
  content_type: string;
  fallback: boolean;
}

/**
 * Fetch synthesized speech audio (base64 MP3) from the backend (Deepgram).
 * Returns null if the backend can't synthesize (caller should use browser TTS).
 */
export async function fetchTTSAudio(text: string, voice?: string): Promise<string | null> {
  try {
    const res = await fetch(`${SIDECAR_URL}/api/tts/speak`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice: voice ?? null }),
    });
    if (!res.ok) return null;
    const data: TTSResponse = await res.json();
    if (data.fallback || !data.audio_base64) return null;
    return data.audio_base64;
  } catch {
    return null;
  }
}

export async function generateSlideScript(
  title: string,
  bullets: string[] = [],
  text: string = "",
  enrich: boolean = false
): Promise<SlideScriptResponse> {
  const res = await fetch(`${SIDECAR_URL}/api/presentation/generate-slide-script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, bullets, text, enrich }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to generate script"));
  return res.json();
}


// ── Social Confidence ──

export interface SocialScenario {
  key: string;
  title: string;
  context: string;
}

export interface SocialRoleplayStart {
  session_id: number;
  scenario: string;
  scenario_key: string;
  persona_name: string;
  opening_message: string;
  user_visible_context: string;
  objective: string;
  persona_mood: string;
}

export type Confidence = "HIGH" | "MEDIUM" | "LOW";
export type EffortLevel = "LOW" | "MODERATE" | "HIGH";
export type DepthLevel = "SUPERFICIAL" | "CASUAL" | "PERSONAL" | "EMOTIONALLY_CONNECTED";

export interface SocialInterpretation {
  text: string;
  confidence: Confidence;
}

export interface ConversationQuality {
  summary: string;
  strengths: string[];
  improvements: string[];
}

export interface EmotionalDepth {
  current_level: DepthLevel;
  assessment: string;
  suggestion: string;
}

export interface EnergyBalance {
  assessment: string;
  user_effort: EffortLevel;
  other_person_effort: EffortLevel;
}

export interface SocialReciprocity {
  level: "HIGH" | "UNCLEAR" | "LOW";
  note: string;
  confidence: Confidence;
}

export interface Authenticity {
  assessment: string;
  suggestion: string;
}

export interface SocialAdviceExample {
  line: string;
  why: string;
}

export interface SocialNextMove {
  action: string;
  one_thing_to_do: string;
  one_thing_to_avoid: string;
  one_example: string;
}

export interface SocialAdvice {
  what_you_know: string[];
  what_you_cant_know_yet: string[];
  possible_interpretations: SocialInterpretation[];
  whats_going_well: string[];
  conversation_quality: ConversationQuality;
  connection_opportunities: string[];
  playfulness_opportunities: string[];
  emotional_depth: EmotionalDepth;
  energy_balance: EnergyBalance;
  reciprocity: SocialReciprocity;
  authenticity: Authenticity;
  how_to_do: string[];
  things_to_say: SocialAdviceExample[];
  avoid: string[];
  next_move: SocialNextMove;
  encouragement: string;
}

export async function getSocialScenarios(): Promise<SocialScenario[]> {
  const res = await fetch(`${SIDECAR_URL}/api/social/scenarios`);
  if (!res.ok) throw new Error("Failed to load scenarios");
  return (await res.json()).scenarios;
}

export async function startSocialRoleplay(scenario: string, difficulty: number = 3): Promise<SocialRoleplayStart> {
  const res = await fetch(`${SIDECAR_URL}/api/social/roleplay/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario, difficulty }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start roleplay"));
  return res.json();
}

export interface SocialMessageResponse extends ConversationResponse {
  turn_count?: number;
  engagement?: "up" | "neutral" | "down";
  persona_mood?: string;
}

export async function sendSocialMessage(
  audioBlob: Blob,
  sessionId: number
): Promise<SocialMessageResponse> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", sessionId.toString());
  const res = await fetch(`${SIDECAR_URL}/api/social/roleplay/message`, { method: "POST", body: formData });
  if (!res.ok) throw new Error(await extractError(res, `Message failed (HTTP ${res.status})`));
  return res.json();
}

export async function retrySocialMoment(
  sessionId: number,
  audioBlob: Blob,
  personaLine: string,
  originalLine: string
): Promise<SocialMomentRetry> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("persona_line", personaLine);
  formData.append("original_line", originalLine);
  const res = await fetch(`${SIDECAR_URL}/api/social/roleplay/${sessionId}/moment/retry`, { method: "POST", body: formData });
  if (!res.ok) throw new Error(await extractError(res, "Retry failed"));
  return res.json();
}

export async function getSocialProgress(): Promise<SocialProgress> {
  const res = await fetch(`${SIDECAR_URL}/api/social/progress`);
  if (!res.ok) throw new Error("Failed to load progress");
  return res.json();
}

export async function endSocialRoleplay(sessionId: number): Promise<StrictReportData> {
  const res = await fetch(`${SIDECAR_URL}/api/social/roleplay/${sessionId}/end`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score session"));
  return res.json();
}

export async function getSocialAdvice(situation: string): Promise<SocialAdvice> {
  const res = await fetch(`${SIDECAR_URL}/api/social/advice`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ situation }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to get advice"));
  return res.json();
}

// ── Project Presentation & Defense ──

export interface PanelType {
  key: string;
  title: string;
  focus: string;
}

export interface ProjectInfo {
  title: string;
  problem: string;
  solution: string;
  tech: string;
  role: string;
  results: string;
  notes: string;
}

export interface ProjectDefenseStart {
  session_id: number;
  panel_type: string;
  intensity: number;
  opening_message: string;
  project_title: string;
}

export interface GrillQuestion {
  phase: string;
  question?: string;
  question_index?: number;
  total_questions?: number;
  grill_complete?: boolean;
  user_text?: string;
}

export async function getPanelTypes(): Promise<PanelType[]> {
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/panels`);
  if (!res.ok) throw new Error("Failed to load panels");
  return (await res.json()).panels;
}

export async function startProjectDefense(
  project: ProjectInfo,
  panelType: string,
  intensity: number
): Promise<ProjectDefenseStart> {
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project, panel_type: panelType, intensity }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start"));
  return res.json();
}

export async function sendProjectPresentation(
  audioBlob: Blob,
  sessionId: number
): Promise<ConversationResponse & { presentation_word_count?: number }> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", sessionId.toString());
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/message`, { method: "POST", body: formData });
  if (!res.ok) throw new Error(await extractError(res, `Delivery failed (HTTP ${res.status})`));
  return res.json();
}

export async function startProjectGrill(sessionId: number): Promise<GrillQuestion> {
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/${sessionId}/grill/start`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start Q&A"));
  return res.json();
}

export async function answerProjectGrill(audioBlob: Blob, sessionId: number): Promise<GrillQuestion> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/${sessionId}/grill/answer`, { method: "POST", body: formData });
  if (!res.ok) throw new Error(await extractError(res, `Answer failed (HTTP ${res.status})`));
  return res.json();
}

export async function finishProjectDefense(sessionId: number): Promise<StrictReportData> {
  const res = await fetch(`${SIDECAR_URL}/api/project-defense/${sessionId}/finish`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score"));
  return res.json();
}
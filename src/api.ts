/**
 * API client for communicating with the Python backend sidecar.
 */

import {
  isConversationalMode,
  type ConversationalModeId,
  type ModeId,
  type PersistedModeId,
} from "./modes";
import { trackFirstTurn, trackTelemetry, type SessionStartSource } from "./telemetry";
import { apiFetch } from "./lib/apiClient";

// In the Vite LAN setup, requests use the same browser origin and are proxied to
// the loopback-only backend. A deployed build can explicitly supply its API URL.
const IS_TEST_RUNTIME = import.meta.env.MODE === "test";
const SIDECAR_URL = IS_TEST_RUNTIME ? "" : (import.meta.env.VITE_API_BASE_URL ?? "");

function requireValidSession<T>(data: T): T {
  const sessionId = (data as { session_id?: unknown } | null)?.session_id;
  const validNumber = Number.isInteger(sessionId) && (sessionId as number) > 0;
  const validOpaque = typeof sessionId === "string" && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(sessionId);
  if (!validNumber && !validOpaque) {
    throw new Error("Backend returned an invalid session_id");
  }
  return data;
}

function recordSessionStart<T>(mode: ModeId, source: SessionStartSource, data: T): T {
  const validData = requireValidSession(data);
  void trackTelemetry({ event_name: "session_started", mode, source });
  return validData;
}

function recordSessionCompletion<T>(mode: ModeId, data: T): T {
  void trackTelemetry({ event_name: "session_completed", mode });
  return data;
}

function recordFirstUserTurn<T extends { user_text?: string }>(mode: ModeId, sessionId: number | string, data: T): T {
  void trackFirstTurn(mode, `${mode}:${sessionId}`, data.user_text ?? "");
  return data;
}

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
  mode: ConversationalModeId;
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
  mode: ConversationalModeId;
  topic: string;
  reason: string;
  difficulty: number;
  duration_minutes: number;
  exercise_description: string;
  basis: "history" | "goal" | "baseline";
  confidence: "strong" | "limited" | "starting";
  evidence: { kind: string; label: string }[];
}

export interface ConversationResponse {
  user_text: string;
  response_text: string;
  audio_base64: string;
}

export type AdaptiveInterviewType =
  | "recruiter"
  | "behavioral"
  | "technical"
  | "hiring_manager"
  | "system_design"
  | "full";
export type AdaptiveInterviewRoleFamily =
  | "software"
  | "data"
  | "product"
  | "design"
  | "sales"
  | "marketing"
  | "finance"
  | "consulting"
  | "campus";
export type AdaptiveInterviewSeniority = "entry" | "mid" | "senior" | "lead";
export type AdaptiveInterviewDuration = 10 | 20 | 30 | 45 | 60;

export interface AdaptiveInterviewSetup {
  interview_type: AdaptiveInterviewType;
  role_family: AdaptiveInterviewRoleFamily;
  target_role: string;
  seniority: AdaptiveInterviewSeniority;
  duration: AdaptiveInterviewDuration;
  difficulty: number;
  resume_artifact_id?: number | string;
  job_description?: string;
}

export interface AdaptiveInterviewRound {
  id: string;
  label: string;
  objectives: string[];
  turn_budget: number;
  duration_minutes: number;
  max_probes: number;
}

export interface AdaptiveInterviewBlueprint {
  schema_version: number;
  interview_type: AdaptiveInterviewType;
  role_family: AdaptiveInterviewRoleFamily;
  target_role: string;
  seniority: AdaptiveInterviewSeniority;
  duration_minutes: number;
  initial_difficulty: number;
  total_turn_budget: number;
  max_probes: number;
  role_competencies: string[];
  rounds: AdaptiveInterviewRound[];
  spoken_only: boolean;
}

export interface AdaptiveInterviewStartResponse {
  session_id: string;
  access_token: string;
  opening_message: string;
  phase: string;
  round: string;
  competency: string;
  difficulty: number;
  blueprint: AdaptiveInterviewBlueprint;
}

export interface AdaptiveInterviewMessageResponse extends ConversationResponse {
  phase: string;
  round: string;
  competency: string;
  turn_count: number;
  difficulty: number;
  recommended_action: string;
  answer_summary: string;
  is_closing: boolean;
}

export interface AdaptiveInterviewTranscriptEntry {
  role: "assistant" | "user";
  text: string;
  timestamp?: string;
  round?: string;
}

export interface AdaptiveInterviewBlueprintProgress {
  current_round_number: number;
  total_rounds: number;
  completed_rounds: number;
  turns_used: number;
  total_turn_budget: number;
}

export interface AdaptiveInterviewState {
  session_id: string;
  status: string;
  current_round: string;
  current_round_label: string;
  current_competency: string;
  turn_count: number;
  difficulty: number;
  is_closing: boolean;
  blueprint_progress: AdaptiveInterviewBlueprintProgress;
  transcript: AdaptiveInterviewTranscriptEntry[];
}

export interface ModeProgressData {
  latest_score: number;
  previous_score: number | null;
  sample_size: number;
  last_assessed_at: string | null;
}

export interface ProgressData {
  trends: Record<string, { score: number; recorded_at: string | null }[]>;
  current_scores: Record<string, number>;
  mode_progress?: Record<string, ModeProgressData>;
  recurring_weaknesses: { text: string; correction: string; frequency: number; category: string }[];
  recent_improvements: string[];
  session_counts: Record<string, number>;
  strict_reports?: {
    session_id: number;
    mode: string;
    overall_score: number;
    category_scores: Record<string, number | null>;
    top_actions: string[];
    created_at: string | null;
  }[];
}

export interface ModeProgressDetail {
  mode: string;
  reports: {
    session_id: number;
    created_at: string | null;
    overall_score: number;
    category_scores: Record<string, number | null>;
    strengths: string[];
    top_actions: string[];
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
  artifact_id: number | string;
  filename: string;
  slide_count: number;
  slides: SlideInfo[];
}

export interface PresentationStartResponse {
  session_id: number | string;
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
  artifact_id: number | string;
  filename: string;
  sections: string[];
  char_count: number;
}

export interface ResumeInterviewStartResponse {
  session_id: number | string;
  opening_message: string;
  phase: string;
  target_role: string;
  candidate_name: string;
}

/** Azure pronunciation assessment returned for an individual recording or final report. */
export type PronunciationAssessmentStatus = "available" | "partial" | "unavailable";

export interface DifficultPronunciationWord {
  word: string;
  accuracy_score?: number | null;
  error_type?: string | null;
  section_id?: string | null;
}

export interface PronunciationAssessment {
  status: PronunciationAssessmentStatus;
  reason?: string | null;
  locale?: string | null;
  accuracy_score: number | null;
  fluency_score: number | null;
  prosody_score: number | null;
  pronunciation_score: number | null;
  azure_recognition_text?: string | null;
  assessed_word_count: number;
  assessed_phoneme_count: number;
  assessed_duration_seconds: number;
  included_sections: string[];
  excluded_sections: string[];
  difficult_words: DifficultPronunciationWord[];
}

export interface CommunicationDimension {
  score: number;
  feedback: string;
  provenance: "inferred";
}

export interface VocabularyRecommendation {
  source_type: "transcript_replacement" | "topic_term";
  original_phrase: string;
  suggested_term: string;
  simple_meaning: string;
  relevance: string;
  topic_example: string;
  usage_warning: string;
}

export interface SaveVocabularyResponse {
  id: number | string;
  word: string;
  saved: boolean;
  already_saved: boolean;
}

export interface TarkDefenseSummary {
  completion: "complete" | "partial";
  completion_reason: string;
  main_exchanges: number;
  cross_examination_exchanges: number;
  coverage: Record<string, "UNKNOWN" | "OBSERVED">;
  defense_maturity: Record<string, "UNKNOWN" | "OBSERVED" | "CONCERN">;
}

/** Strict 0-100 scoring report shared by presentation, resume-interview, and fundamentals modes. */
export interface StrictReportData {
  session_id: number | string;
  mode: PersistedModeId;
  overall_score: number; // 0-100
  category_scores: Record<string, number | null>; // 0-100 each; null means not assessed
  top_actions: string[];
  strengths: string[];
  confidence_note: string;
  summary: string;
  corrected_examples?: { you_said: string; better: string; why: string }[];
  metrics?: SpeechMetricsData;
  pronunciation_assessment?: PronunciationAssessment;
  communication_dimensions?: Record<string, CommunicationDimension>;
  vocabulary_recommendations?: VocabularyRecommendation[];
  green_flags?: string[];   // social mode
  red_flags?: string[];     // social mode
  poke_holes?: string[];    // project-defense mode
  defense_summary?: TarkDefenseSummary; // project-defense mode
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
  session_id: number | string;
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
  client_section_id?: string;
  replayed?: boolean;
  metrics?: SpeechMetricsData;
  pronunciation?: PronunciationAssessment;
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
  // /health is public and must not depend on an auth session. Using a plain
  // fetch avoids racing session restoration at startup and keeps the request a
  // simple CORS GET (no Authorization header, so no preflight).
  const res = await fetch(`${SIDECAR_URL}/health`);
  if (!res.ok) throw new Error("Backend unavailable");
  return res.json();
}

export async function getHomeData(): Promise<HomeData> {
  const res = await apiFetch(`${SIDECAR_URL}/api/home`);
  if (!res.ok) throw new Error("Failed to load home data");
  const data = await res.json() as HomeData;
  data.daily_plan = data.daily_plan.filter((item) => isConversationalMode(item.mode));
  return data;
}

export async function getCoachRecommendation(): Promise<CoachRecommendation> {
  const res = await apiFetch(`${SIDECAR_URL}/api/home/coach-me`);
  if (!res.ok) throw new Error("Failed to get recommendation");
  const data = await res.json() as CoachRecommendation;
  if (!isConversationalMode(data.mode)) throw new Error("Unsupported recommendation mode");
  return data;
}

const ADAPTIVE_INTERVIEW_TYPES: readonly AdaptiveInterviewType[] = [
  "recruiter", "behavioral", "technical", "hiring_manager", "system_design", "full",
];
const ADAPTIVE_ROLE_FAMILIES: readonly AdaptiveInterviewRoleFamily[] = [
  "software", "data", "product", "design", "sales", "marketing", "finance", "consulting", "campus",
];
const ADAPTIVE_SENIORITIES: readonly AdaptiveInterviewSeniority[] = ["entry", "mid", "senior", "lead"];
const ADAPTIVE_DURATIONS: readonly AdaptiveInterviewDuration[] = [10, 20, 30, 45, 60];

function normalizeInterviewSessionId(sessionId: number | string): string {
  if (typeof sessionId === "number") {
    if (Number.isInteger(sessionId) && sessionId > 0) return String(sessionId);
    throw new Error("A valid interview session_id is required");
  }
  const normalized = sessionId.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(normalized)) {
    throw new Error("A valid interview session_id is required");
  }
  return normalized;
}

function requireInterviewCapability(sessionId: number | string, accessToken: string): string {
  normalizeInterviewSessionId(sessionId);
  const token = accessToken.trim();
  if (!token) throw new Error("A nonempty interview access token is required");
  return token;
}

function validateAdaptiveInterviewSetup(setup: AdaptiveInterviewSetup): AdaptiveInterviewSetup {
  if (!ADAPTIVE_INTERVIEW_TYPES.includes(setup.interview_type)) throw new Error("Unsupported interview type");
  if (!ADAPTIVE_ROLE_FAMILIES.includes(setup.role_family)) throw new Error("Unsupported role family");
  if (!ADAPTIVE_SENIORITIES.includes(setup.seniority)) throw new Error("Unsupported seniority");
  if (!ADAPTIVE_DURATIONS.includes(setup.duration)) throw new Error("Unsupported interview duration");
  if (setup.interview_type === "full" && setup.duration < 20) {
    throw new Error("A full interview requires at least 20 minutes.");
  }
  if (!Number.isInteger(setup.difficulty) || setup.difficulty < 1 || setup.difficulty > 5) {
    throw new Error("Difficulty must be between 1 and 5.");
  }
  const targetRole = setup.target_role.trim();
  if (!targetRole || targetRole.length > 200) throw new Error("Target role is required and must be at most 200 characters.");
  if ((setup.job_description ?? "").length > 6000) throw new Error("Job description must be at most 6000 characters.");
  if (setup.resume_artifact_id !== undefined) {
    // Artifact IDs are opaque server-owned values, so they are only validated
    // for shape here and never constructed by the client.
    normalizeSessionId(setup.resume_artifact_id, "resume artifact");
  }
  return { ...setup, target_role: targetRole, job_description: setup.job_description?.trim() || undefined };
}

export async function startSession(
  mode: ConversationalModeId,
  topic: string = "",
): Promise<{ session_id: number | string }> {
  if (mode === "interview") throw new Error("Mulaqat uses the dedicated interview runtime");
  const res = await apiFetch(`${SIDECAR_URL}/api/conversation/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, topic }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start session"));
  const data = await res.json() as { session_id: number | string };
  return requireValidSession(data);
}

/** Session IDs are opaque server-owned strings; never construct or guess one. */
function normalizeSessionId(sessionId: number | string, label: string): string {
  if (typeof sessionId === "number") {
    if (Number.isInteger(sessionId) && sessionId > 0) return String(sessionId);
    throw new Error(`A valid ${label} session_id is required`);
  }
  const normalized = sessionId.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(normalized)) {
    throw new Error(`A valid ${label} session_id is required`);
  }
  return normalized;
}

export async function startAdaptiveInterview(
  setup: AdaptiveInterviewSetup,
  launchSource: SessionStartSource = "direct",
): Promise<AdaptiveInterviewStartResponse> {
  const body = validateAdaptiveInterviewSetup(setup);
  const res = await apiFetch(`${SIDECAR_URL}/api/interview/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start interview"));
  const raw = await res.json() as Omit<AdaptiveInterviewStartResponse, "session_id"> & { session_id: unknown };
  const data: AdaptiveInterviewStartResponse = {
    ...raw,
    session_id: normalizeInterviewSessionId(raw.session_id as number | string),
  };
  if (!data.access_token?.trim()) throw new Error("Backend returned an invalid interview access token");
  void trackTelemetry({ event_name: "session_started", mode: "interview", source: launchSource });
  return data;
}

export async function getAdaptiveInterviewState(
  sessionId: number | string,
  accessToken: string,
): Promise<AdaptiveInterviewState> {
  const normalizedSessionId = normalizeInterviewSessionId(sessionId);
  const token = requireInterviewCapability(normalizedSessionId, accessToken);
  const res = await apiFetch(`${SIDECAR_URL}/api/interview/${normalizedSessionId}/state`, {
    headers: { "X-Session-Capability": token },
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to recover interview"), res.status);
  return res.json();
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

export async function endAdaptiveInterview(
  sessionId: number | string,
  accessToken: string,
): Promise<StrictReportData> {
  const normalizedSessionId = normalizeInterviewSessionId(sessionId);
  const token = requireInterviewCapability(normalizedSessionId, accessToken);
  const res = await apiFetch(`${SIDECAR_URL}/api/interview/${normalizedSessionId}/end`, {
    method: "POST",
    headers: { "X-Session-Capability": token },
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score interview"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("interview", data);
}

export async function abandonAdaptiveInterview(
  sessionId: number | string,
  accessToken: string,
): Promise<unknown> {
  const normalizedSessionId = normalizeInterviewSessionId(sessionId);
  const token = requireInterviewCapability(normalizedSessionId, accessToken);
  const res = await apiFetch(`${SIDECAR_URL}/api/interview/${normalizedSessionId}/abandon`, {
    method: "POST",
    headers: { "X-Session-Capability": token },
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to abandon interview"));
  return res.json();
}

export async function endSession(sessionId: number | string): Promise<unknown> {
  const normalized = normalizeSessionId(sessionId, "conversation");
  const res = await apiFetch(`${SIDECAR_URL}/api/conversation/${encodeURIComponent(normalized)}/end`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end session"), res.status);
  return res.json();
}

export async function abandonSession(sessionId: number | string): Promise<unknown> {
  const normalized = normalizeSessionId(sessionId, "conversation");
  const res = await apiFetch(`${SIDECAR_URL}/api/conversation/${encodeURIComponent(normalized)}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end session"), res.status);
  return res.json();
}

export async function sendAudioMessage(
  audioBlob: Blob,
  sessionId: number | string | null,
  mode: ConversationalModeId = "conversation",
  interviewAccessToken?: string,
  clientTurnId?: string,
): Promise<ConversationResponse | AdaptiveInterviewMessageResponse> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");

  if (mode === "interview") {
    const normalizedSessionId = normalizeInterviewSessionId(sessionId ?? "");
    const token = requireInterviewCapability(normalizedSessionId, interviewAccessToken ?? "");
    const turnId = clientTurnId?.trim() || crypto.randomUUID();
    formData.append("session_id", normalizedSessionId);
    formData.append("client_turn_id", turnId);

    // A committed response can be lost at the transport boundary. Retry once
    // with the same turn ID so the backend replays instead of advancing twice.
    let res: Response | undefined;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        res = await apiFetch(`${SIDECAR_URL}/api/interview/message`, {
          method: "POST",
          headers: { "X-Session-Capability": token },
          body: formData,
        });
        if (res.ok || res.status < 500) break;
      } catch (requestError) {
        if (attempt === 1) throw requestError;
      }
    }
    if (!res) throw new Error("Answer failed before the interview server responded");
    if (!res.ok) throw new ApiError(await extractError(res, `Answer failed (HTTP ${res.status})`), res.status);
    const data = await res.json() as AdaptiveInterviewMessageResponse;
    return recordFirstUserTurn("interview", normalizedSessionId, data);
  }

  if (sessionId === null) throw new Error("A session_id is required for this mode");
  const normalizedSessionId = normalizeSessionId(sessionId, "conversation");
  const turnId = clientTurnId?.trim() || crypto.randomUUID();
  formData.append("session_id", normalizedSessionId);
  formData.append("client_turn_id", turnId);
  formData.append("mode", mode);

  // A committed turn can be lost at the transport boundary. Retry once with the
  // same turn ID so the backend replays instead of charging a second turn.
  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/conversation/message`, {
        method: "POST",
        body: formData,
      });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }
  if (!res) throw new Error("Message failed before the conversation server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Message failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as ConversationResponse;
  void trackFirstTurn(mode, `${mode}:${normalizedSessionId}`, data.user_text);
  return data;
}

export async function analyzeSession(
  sessionId: number | string,
  mode: ConversationalModeId,
): Promise<FeedbackData> {
  const normalized = normalizeSessionId(sessionId, "conversation");
  const res = await apiFetch(`${SIDECAR_URL}/api/feedback/${encodeURIComponent(normalized)}/analyze`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Analysis failed"), res.status);
  const data = await res.json() as FeedbackData;
  void trackTelemetry({ event_name: "session_completed", mode });
  return data;
}

export async function getProgress(): Promise<ProgressData> {
  const res = await apiFetch(`${SIDECAR_URL}/api/progress`);
  if (!res.ok) throw new Error("Failed to load progress");
  return res.json();
}

export async function getModeProgress(mode: string): Promise<ModeProgressDetail> {
  const res = await apiFetch(`${SIDECAR_URL}/api/progress/modes/${encodeURIComponent(mode)}`);
  if (!res.ok) throw new Error("Failed to load this mode's assessment details");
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
  const res = await apiFetch(`${SIDECAR_URL}/api/profile/onboarding`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  if (!res.ok) throw new Error("Onboarding failed");
  return res.json();
}

// ── Profile ──

export interface UserProfile {
  name: string;
  education: string;
  career_goal: string;
  target_role: string;
  current_english_level: string;
  main_goals: string[];
  interview_goals: string[];
  public_speaking_goals: string[];
  strengths: string[];
  weaknesses: string[];
  interests: string[];
  preferred_practice_duration: number;
  onboarding_completed: boolean;
}

export type ProfileUpdate = Partial<{
  name: string;
  education: string;
  career_goal: string;
  target_role: string;
  current_english_level: string;
  main_goals: string[];
  interests: string[];
  preferred_practice_duration: number;
}>;

export async function getProfile(): Promise<UserProfile> {
  const res = await apiFetch(`${SIDECAR_URL}/api/profile`);
  if (!res.ok) throw new Error("Failed to load your profile");
  return res.json() as Promise<UserProfile>;
}

export async function updateProfile(update: ProfileUpdate): Promise<{ status: string; updated_fields?: string[] }> {
  const res = await apiFetch(`${SIDECAR_URL}/api/profile`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(update),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to save your profile"));
  return res.json();
}

export async function prepareTryAgain(
  original: string,
  correction: string,
  explanation: string
): Promise<{ correction: string; explanation: string; audio_base64: string; instruction: string }> {
  const res = await apiFetch(`${SIDECAR_URL}/api/try-again/prepare`, {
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
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/upload`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to upload presentation"));
  return res.json();
}

export async function startPresentation(
  artifactId: number | string,
  mode: "full" | "slides",
  slideIndices?: number[],
  launchSource: SessionStartSource = "direct",
): Promise<PresentationStartResponse> {
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      artifact_id: artifactId,
      mode,
      slide_indices: mode === "slides" ? slideIndices ?? [] : null,
    }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start presentation"));
  const data = await res.json() as PresentationStartResponse;
  return recordSessionStart("presentation", launchSource, data);
}

/** Send a chunk of spoken delivery (silent — no AI response). */
export async function sendPresentationDelivery(
  audioBlob: Blob,
  sessionId: number | string,
  clientTurnId?: string,
): Promise<ConversationResponse & { delivery_word_count?: number; replayed?: boolean }> {
  const normalized = normalizeSessionId(sessionId, "presentation");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", normalized);
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());

  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/presentation/message`, { method: "POST", body: formData });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }
  if (!res) throw new Error("Delivery failed before the presentation server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Delivery failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as ConversationResponse & { delivery_word_count?: number; replayed?: boolean };
  return recordFirstUserTurn("presentation", normalized, data);
}

export async function startPresentationQA(sessionId: number | string): Promise<QAQuestionResponse> {
  const normalized = normalizeSessionId(sessionId, "presentation");
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/${encodeURIComponent(normalized)}/qa/start`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to start Q&A"), res.status);
  return res.json();
}

export async function answerPresentationQA(
  audioBlob: Blob,
  sessionId: number | string,
  clientTurnId?: string,
): Promise<QAQuestionResponse> {
  const normalized = normalizeSessionId(sessionId, "presentation");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/${encodeURIComponent(normalized)}/qa/answer`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new ApiError(await extractError(res, `Answer failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as QAQuestionResponse;
  return recordFirstUserTurn("presentation", normalized, data);
}

export async function finishPresentation(sessionId: number | string): Promise<StrictReportData> {
  const normalized = normalizeSessionId(sessionId, "presentation");
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/${encodeURIComponent(normalized)}/finish`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score presentation"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("presentation", data);
}

export async function abandonPresentation(
  sessionId: number | string,
): Promise<{ session_id: number | string; status: "abandoned"; report: null }> {
  const normalized = normalizeSessionId(sessionId, "presentation");
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/${encodeURIComponent(normalized)}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end presentation"), res.status);
  return res.json();
}

// ── Resume Interview Mode ──

export async function uploadResume(file: File): Promise<ResumeUploadResponse> {
  const formData = new FormData();
  formData.append("file", file, file.name);
  const res = await apiFetch(`${SIDECAR_URL}/api/resume-interview/upload`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to upload resume"));
  return res.json();
}

export async function startResumeInterview(
  artifactId: number | string,
  launchSource: SessionStartSource = "direct",
): Promise<ResumeInterviewStartResponse> {
  const res = await apiFetch(`${SIDECAR_URL}/api/resume-interview/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ artifact_id: artifactId }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start interview"));
  const data = await res.json() as ResumeInterviewStartResponse;
  return recordSessionStart("resume-interview", launchSource, data);
}

/** Send a spoken answer; returns the interviewer's next question. */
export async function sendResumeInterviewMessage(
  audioBlob: Blob,
  sessionId: number | string,
  clientTurnId?: string,
): Promise<ConversationResponse & { phase?: string; is_closing?: boolean; replayed?: boolean }> {
  const normalized = normalizeSessionId(sessionId, "resume interview");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", normalized);
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());

  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/resume-interview/message`, { method: "POST", body: formData });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }
  if (!res) throw new Error("Answer failed before the interview server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Answer failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as ConversationResponse & { phase?: string; is_closing?: boolean; replayed?: boolean };
  return recordFirstUserTurn("resume-interview", normalized, data);
}

export async function endResumeInterview(sessionId: number | string): Promise<StrictReportData> {
  const normalized = normalizeSessionId(sessionId, "resume interview");
  const res = await apiFetch(`${SIDECAR_URL}/api/resume-interview/${encodeURIComponent(normalized)}/end`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score interview"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("resume-interview", data);
}

export async function abandonResumeInterview(
  sessionId: number | string,
): Promise<{ session_id: number | string; status: "abandoned"; report: null }> {
  const normalized = normalizeSessionId(sessionId, "resume interview");
  const res = await apiFetch(`${SIDECAR_URL}/api/resume-interview/${encodeURIComponent(normalized)}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end interview"), res.status);
  return res.json();
}

// ── Fundamentals mode ──

export async function startFundamentals(
  launchSource: SessionStartSource = "direct",
): Promise<FundamentalsStartResponse> {
  const res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/start`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start fundamentals"));
  const data = await res.json() as FundamentalsStartResponse;
  return recordSessionStart("fundamentals", launchSource, data);
}

export async function sendFundamentalsSpeech(
  audioBlob: Blob,
  sessionId: number | string,
  clientSectionId?: string,
): Promise<FundamentalsSegmentResponse> {
  const validSessionId = requireValidSession({ session_id: sessionId }).session_id;
  const sectionId = clientSectionId?.trim() || crypto.randomUUID();
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", String(validSessionId));
  formData.append("client_section_id", sectionId);

  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/message`, {
        method: "POST",
        body: formData,
      });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }

  if (!res) throw new Error("Recording failed before the fundamentals server responded");
  if (!res.ok) throw new Error(await extractError(res, `Recording failed (HTTP ${res.status})`));
  const data = await res.json() as FundamentalsSegmentResponse;
  return recordFirstUserTurn("fundamentals", sessionId, data);
}

export async function saveFundamentalsVocabulary(
  card: VocabularyRecommendation,
): Promise<SaveVocabularyResponse> {
  const res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/vocabulary`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(card),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to save vocabulary"));
  return res.json() as Promise<SaveVocabularyResponse>;
}

export interface FundamentalsStateResponse {
  session_id: number | string;
  status: "active" | "completed" | "abandoned";
  prompt: string;
  transcript: { role: string; text: string; timestamp?: string; client_section_id?: string }[];
  metrics: SpeechMetricsData;
  pronunciation_assessment?: PronunciationAssessment;
  section_count: number;
  report?: StrictReportData | null;
}

export async function getFundamentalsState(sessionId: number | string): Promise<FundamentalsStateResponse> {
  const validSessionId = requireValidSession({ session_id: sessionId }).session_id;
  const res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/${encodeURIComponent(String(validSessionId))}/state`);
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to recover fundamentals session"), res.status);
  return requireValidSession(await res.json() as FundamentalsStateResponse);
}

export async function abandonFundamentals(sessionId: number | string): Promise<{ session_id: number | string; status: "abandoned"; report: null }> {
  const validSessionId = requireValidSession({ session_id: sessionId }).session_id;
  const res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/${encodeURIComponent(String(validSessionId))}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to abandon fundamentals session"), res.status);
  return res.json();
}

export async function finishFundamentals(sessionId: number | string): Promise<StrictReportData> {
  const validSessionId = requireValidSession({ session_id: sessionId }).session_id;
  const res = await apiFetch(`${SIDECAR_URL}/api/fundamentals/${encodeURIComponent(String(validSessionId))}/finish`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to score fundamentals"));
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("fundamentals", data);
}

// ── Slide content generation ──

export async function generateDeck(
  topic: string,
  numSlides: number = 6,
  enrich: boolean = false
): Promise<GeneratedDeck> {
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/generate-deck`, {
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
    const res = await apiFetch(`${SIDECAR_URL}/api/tts/speak`, {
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
  const res = await apiFetch(`${SIDECAR_URL}/api/presentation/generate-slide-script`, {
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
  session_id: number | string;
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
  const res = await apiFetch(`${SIDECAR_URL}/api/social/scenarios`);
  if (!res.ok) throw new Error("Failed to load scenarios");
  return (await res.json()).scenarios;
}

export async function startSocialRoleplay(
  scenario: string,
  difficulty: number = 3,
  launchSource: SessionStartSource = "direct",
): Promise<SocialRoleplayStart> {
  const res = await apiFetch(`${SIDECAR_URL}/api/social/roleplay/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scenario, difficulty }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start roleplay"));
  const data = await res.json() as SocialRoleplayStart;
  return recordSessionStart("social", launchSource, data);
}

export interface SocialMessageResponse extends ConversationResponse {
  turn_count?: number;
  engagement?: "up" | "neutral" | "down";
  persona_mood?: string;
}

export async function sendSocialMessage(
  audioBlob: Blob,
  sessionId: number | string,
  clientTurnId?: string,
): Promise<SocialMessageResponse> {
  const normalized = normalizeSessionId(sessionId, "social");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", normalized);
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());

  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/social/roleplay/message`, { method: "POST", body: formData });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }
  if (!res) throw new Error("Message failed before the social server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Message failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as SocialMessageResponse;
  return recordFirstUserTurn("social", normalized, data);
}

export async function retrySocialMoment(
  sessionId: number | string,
  audioBlob: Blob,
  personaLine: string,
  originalLine: string
): Promise<SocialMomentRetry> {
  const normalized = normalizeSessionId(sessionId, "social");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("persona_line", personaLine);
  formData.append("original_line", originalLine);
  const res = await apiFetch(`${SIDECAR_URL}/api/social/roleplay/${encodeURIComponent(normalized)}/moment/retry`, { method: "POST", body: formData });
  if (!res.ok) throw new ApiError(await extractError(res, "Retry failed"), res.status);
  const data = await res.json() as SocialMomentRetry;
  if (data.user_text.trim()) {
    void trackTelemetry({ event_name: "retry_completed", mode: "social" });
  }
  return data;
}

export async function getSocialProgress(): Promise<SocialProgress> {
  const res = await apiFetch(`${SIDECAR_URL}/api/social/progress`);
  if (!res.ok) throw new Error("Failed to load progress");
  return res.json();
}

export async function endSocialRoleplay(sessionId: number | string): Promise<StrictReportData> {
  const normalized = normalizeSessionId(sessionId, "social");
  const res = await apiFetch(`${SIDECAR_URL}/api/social/roleplay/${encodeURIComponent(normalized)}/end`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score session"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("social", data);
}

export async function abandonSocialRoleplay(
  sessionId: number | string,
): Promise<{ session_id: number | string; status: "abandoned"; report: null }> {
  const normalized = normalizeSessionId(sessionId, "social");
  const res = await apiFetch(`${SIDECAR_URL}/api/social/roleplay/${encodeURIComponent(normalized)}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end session"), res.status);
  return res.json();
}

// ── Group Discussion (Charcha) ──

export interface GDTopic { key: string; title: string; type: string; context: string; }
export interface GDParticipant { name: string; role: string; }
export interface GDPanelLine { speaker: string; text: string; }

export interface GDStart {
  session_id: number | string;
  topic: string;
  topic_key: string;
  topic_type: string;
  participants: GDParticipant[];
  opening_panel: GDPanelLine[];
  objective: string;
}

export interface GDMessageResponse extends ConversationResponse {
  panel?: GDPanelLine[];
  turn_count?: number;
}

export async function getGDTopics(): Promise<GDTopic[]> {
  const res = await apiFetch(`${SIDECAR_URL}/api/group-discussion/topics`);
  if (!res.ok) throw new Error("Failed to load topics");
  return (await res.json()).topics;
}

export async function startGroupDiscussion(
  topic: string,
  difficulty: number = 3,
  launchSource: SessionStartSource = "direct",
): Promise<GDStart> {
  const res = await apiFetch(`${SIDECAR_URL}/api/group-discussion/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ topic, difficulty }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start discussion"));
  const data = await res.json() as GDStart;
  return recordSessionStart("group-discussion", launchSource, data);
}

export async function sendGDMessage(
  audioBlob: Blob,
  sessionId: number | string,
  clientTurnId?: string,
): Promise<GDMessageResponse> {
  const normalized = normalizeSessionId(sessionId, "group discussion");
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  formData.append("session_id", normalized);
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());

  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/group-discussion/message`, { method: "POST", body: formData });
      if (res.ok || res.status < 500) break;
    } catch (requestError) {
      if (attempt === 1) throw requestError;
    }
  }
  if (!res) throw new Error("Message failed before the discussion server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Message failed (HTTP ${res.status})`), res.status);
  const data = await res.json() as GDMessageResponse;
  return recordFirstUserTurn("group-discussion", normalized, data);
}

export async function endGroupDiscussion(sessionId: number | string): Promise<StrictReportData> {
  const normalized = normalizeSessionId(sessionId, "group discussion");
  const res = await apiFetch(`${SIDECAR_URL}/api/group-discussion/${encodeURIComponent(normalized)}/end`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score session"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("group-discussion", data);
}

export async function abandonGroupDiscussion(
  sessionId: number | string,
): Promise<{ session_id: number | string; status: "abandoned"; report: null }> {
  const normalized = normalizeSessionId(sessionId, "group discussion");
  const res = await apiFetch(`${SIDECAR_URL}/api/group-discussion/${encodeURIComponent(normalized)}/abandon`, { method: "POST" });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to end session"), res.status);
  return res.json();
}

export async function getSocialAdvice(situation: string): Promise<SocialAdvice> {
  const res = await apiFetch(`${SIDECAR_URL}/api/social/advice`, {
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
  session_id: string;
  access_token: string;
  panel_type: string;
  intensity: number;
  opening_message: string;
  project_title: string;
  phase: "presentation";
}

export interface GrillQuestion {
  phase: string;
  question?: string;
  question_index?: number;
  total_questions?: number;
  grill_complete?: boolean;
  defense_stage?: "main" | "cross_examination" | "complete";
  main_exchanges?: number;
  cross_examination_exchanges?: number;
  main_exchange_range?: [number, number];
  cross_examination_range?: [number, number];
  user_text?: string;
  replayed?: boolean;
}

export interface TarkPublicState {
  session_id: string;
  status: "active" | "completed" | "abandoned";
  phase: "presentation" | "panel_review";
  panel_type: string;
  intensity: number;
  project_title: string;
  turn_count: number;
  grill: GrillQuestion | null;
  transcript: { role: "assistant" | "user"; text: string; timestamp: string; phase: string }[];
}

function tarkAuthorization(accessToken: string): HeadersInit {
  return { "X-Session-Capability": accessToken };
}

function normalizeTarkSessionId(sessionId: number | string): string {
  if (typeof sessionId === "number") {
    if (Number.isInteger(sessionId) && sessionId > 0) return String(sessionId);
    throw new Error("A valid Tark session_id is required");
  }
  const normalized = sessionId.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(normalized)) {
    throw new Error("A valid Tark session_id is required");
  }
  return normalized;
}

export async function getPanelTypes(): Promise<PanelType[]> {
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/panels`);
  if (!res.ok) throw new Error("Failed to load panels");
  return (await res.json()).panels;
}

export async function startProjectDefense(
  project: ProjectInfo,
  panelType: string,
  intensity: number,
  launchSource: SessionStartSource = "direct",
): Promise<ProjectDefenseStart> {
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project, panel_type: panelType, intensity }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start"));
  const raw = await res.json() as Omit<ProjectDefenseStart, "session_id"> & { session_id: number | string };
  const data: ProjectDefenseStart = {
    ...raw,
    session_id: normalizeTarkSessionId(raw.session_id),
  };
  return recordSessionStart("project-defense", launchSource, data);
}

export async function getProjectDefenseState(sessionId: string, accessToken: string): Promise<TarkPublicState> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/${normalizedSessionId}/state`, {
    headers: tarkAuthorization(accessToken),
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to recover Tark"), res.status);
  return res.json() as Promise<TarkPublicState>;
}

async function sendTarkAudio<T>(
  url: string,
  audioBlob: Blob,
  accessToken: string,
  clientTurnId?: string,
  sessionId?: string,
): Promise<T> {
  const formData = new FormData();
  formData.append("audio", audioBlob, "recording.webm");
  if (sessionId !== undefined) formData.append("session_id", String(sessionId));
  formData.append("client_turn_id", clientTurnId?.trim() || crypto.randomUUID());
  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(url, {
        method: "POST",
        headers: tarkAuthorization(accessToken),
        body: formData,
      });
      if (res.ok || res.status < 500) break;
    } catch (error) {
      if (attempt === 1) throw error;
    }
  }
  if (!res) throw new Error("Tark recording failed before the server responded");
  if (!res.ok) throw new ApiError(await extractError(res, `Tark recording failed (HTTP ${res.status})`), res.status);
  return res.json() as Promise<T>;
}

export async function sendProjectPresentation(
  audioBlob: Blob,
  sessionId: string,
  accessToken: string,
  clientTurnId?: string,
): Promise<ConversationResponse & { presentation_word_count?: number; replayed?: boolean }> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const data = await sendTarkAudio<ConversationResponse & { presentation_word_count?: number; replayed?: boolean }>(
    `${SIDECAR_URL}/api/project-defense/message`,
    audioBlob,
    accessToken,
    clientTurnId,
    normalizedSessionId,
  );
  return recordFirstUserTurn("project-defense", normalizedSessionId, data);
}

export async function startProjectGrill(sessionId: string, accessToken: string): Promise<GrillQuestion> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/${normalizedSessionId}/grill/start`, {
    method: "POST",
    headers: tarkAuthorization(accessToken),
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to start Q&A"), res.status);
  return res.json() as Promise<GrillQuestion>;
}

export async function answerProjectGrill(
  audioBlob: Blob,
  sessionId: string,
  accessToken: string,
  clientTurnId?: string,
): Promise<GrillQuestion> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const data = await sendTarkAudio<GrillQuestion>(
    `${SIDECAR_URL}/api/project-defense/${normalizedSessionId}/grill/answer`,
    audioBlob,
    accessToken,
    clientTurnId,
  );
  return recordFirstUserTurn("project-defense", normalizedSessionId, data);
}

export async function finishProjectDefense(sessionId: string, accessToken: string): Promise<StrictReportData> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/${normalizedSessionId}/finish`, {
    method: "POST",
    headers: tarkAuthorization(accessToken),
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to score"), res.status);
  const data = await res.json() as StrictReportData;
  return recordSessionCompletion("project-defense", data);
}

export async function abandonProjectDefense(sessionId: string, accessToken: string): Promise<unknown> {
  const normalizedSessionId = normalizeTarkSessionId(sessionId);
  const res = await apiFetch(`${SIDECAR_URL}/api/project-defense/${normalizedSessionId}/abandon`, {
    method: "POST",
    headers: tarkAuthorization(accessToken),
  });
  if (!res.ok) throw new ApiError(await extractError(res, "Failed to abandon Tark"), res.status);
  return res.json();
}


// ── Honsla stage-performance rehearsal ──

export type HonslaStageFormat = "anchoring" | "event_hosting" | "speech" | "presentation";
export type HonslaPracticePath = "own_script" | "direct_speaking" | "generate_script";

export interface HonslaLanguage {
  id: string;
  display_name: string;
}

export type HonslaRehearsalPhase = "script_review" | "practice_workspace";

export interface HonslaGuest {
  name: string;
  title_or_honorific: string;
  introduction_note: string;
}

export interface HonslaSpeakerAssignment {
  speaker_name: string;
  speaking_role: string;
  responsibility: string;
}

export interface HonslaScriptBrief {
  client_operation_id: string;
  event_title: string;
  audience: string;
  occasion: string;
  desired_duration_minutes: number;
  tone: string;
  required_details: string;
  guests: HonslaGuest[];
  speaker_assignments: HonslaSpeakerAssignment[];
}

export interface HonslaEventBrief extends Omit<HonslaScriptBrief, "client_operation_id"> {
  stage_format?: HonslaStageFormat;
  selected_language?: string;
}

export type HonslaSessionId = number | string;
export const DEFAULT_HONSLA_MAX_SCRIPT_BYTES = 16_000;

export interface HonslaStartResponse {
  session_id: HonslaSessionId;
  stage_format: HonslaStageFormat;
  selected_language: string;
  practice_path: HonslaPracticePath;
  rehearsal_phase: HonslaRehearsalPhase;
  languages: HonslaLanguage[];
  max_script_bytes: number;
}

export interface HonslaPronunciationEvidence {
  eligibility: "eligible" | "unsupported";
  status: "available" | "partial" | "unavailable" | "unsupported";
  source: "azure_speech" | null;
  reason?: string;
  pronunciation_score?: number | null;
  accuracy_score?: number | null;
  fluency_score?: number | null;
  prosody_score?: number | null;
}

export interface HonslaSectionResponse {
  recorded: boolean;
  user_text: string;
  client_section_id: string;
  replayed: boolean;
  metrics: SpeechMetricsData;
  pronunciation_evidence: HonslaPronunciationEvidence;
}

export interface HonslaReport {
  session_id: HonslaSessionId;
  mode: "honsla_rehearsal";
  report_language: string;
  stage_format: HonslaStageFormat;
  practice_path: HonslaPracticePath;
  summary: string;
  strengths: string[];
  delivery_feedback: string[];
  improvement_guidance: string[];
  stage_format_feedback: string[];
  stronger_lines: { original: string; suggestion: string; reason: string }[];
  confidence_note: string;
  scorecards: Record<string, { value: number | null; source: string | null; status: string }>;
  metrics: SpeechMetricsData;
  pronunciation_evidence: HonslaPronunciationEvidence;
  provider_status: { status: string; provider: string };
  replayed?: boolean;
}

export interface HonslaState {
  session_id: HonslaSessionId;
  status: "active" | "completed" | "abandoned";
  stage_format: HonslaStageFormat;
  selected_language: string;
  practice_path: HonslaPracticePath;
  rehearsal_phase: HonslaRehearsalPhase;
  own_script: string;
  event_brief: HonslaEventBrief;
  generated_script: string;
  sections: { client_section_id: string; status: string; transcript: string; metrics: SpeechMetricsData; pronunciation_evidence: HonslaPronunciationEvidence }[];
  transcript: { role: "user"; text: string; timestamp: string; client_section_id: string }[];
  metrics: SpeechMetricsData;
  report: HonslaReport | null;
  retention_expires_at?: string | null;
  max_script_bytes?: number;
}

export async function getHonslaLanguages(): Promise<HonslaLanguage[]> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/languages`);
  if (!res.ok) throw new Error(await extractError(res, "Failed to load rehearsal languages"));
  const data = await res.json() as { languages: HonslaLanguage[] };
  return data.languages;
}

export async function startHonsla(
  setup: { stage_format: HonslaStageFormat; selected_language: string; practice_path: HonslaPracticePath },
  launchSource: SessionStartSource = "direct",
): Promise<HonslaStartResponse> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(setup),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to start Honsla rehearsal"));
  const data = await res.json() as HonslaStartResponse;
  return recordSessionStart("confidence", launchSource, data);
}

export async function saveHonslaScript(sessionId: HonslaSessionId, text: string, clientOperationId: string): Promise<{ script: string; source: "own_script" | "generated_script" }> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, client_operation_id: clientOperationId }),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to save script"));
  return res.json();
}

export async function uploadHonslaScript(sessionId: HonslaSessionId, file: File, clientOperationId: string): Promise<{ script: string; source: "own_script" | "generated_script" }> {
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("client_operation_id", clientOperationId);
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/script/upload`, { method: "POST", body: form });
  if (!res.ok) throw new Error(await extractError(res, "Failed to upload script"));
  return res.json();
}

export async function generateHonslaScript(
  sessionId: HonslaSessionId,
  brief: HonslaScriptBrief,
): Promise<{ generated_script: string; delivery_tips: string[]; outline: Record<string, string>; provider: string; replayed: boolean }> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/generate-script`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(brief),
  });
  if (!res.ok) throw new Error(await extractError(res, "Failed to generate script"));
  return res.json();
}

export async function enterHonslaPractice(sessionId: HonslaSessionId, clientOperationId: string): Promise<HonslaState> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/enter-practice?client_operation_id=${encodeURIComponent(clientOperationId)}`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to open the rehearsal workspace"));
  return res.json();
}

export async function returnHonslaToReview(sessionId: HonslaSessionId, clientOperationId: string): Promise<HonslaState> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/return-to-review?client_operation_id=${encodeURIComponent(clientOperationId)}`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to return to script review"));
  return res.json();
}

export async function sendHonslaRecording(audioBlob: Blob, sessionId: HonslaSessionId, clientSectionId: string): Promise<HonslaSectionResponse> {
  const form = new FormData();
  form.append("audio", audioBlob, "rehearsal.webm");
  form.append("session_id", String(sessionId));
  form.append("client_section_id", clientSectionId);
  let res: Response | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      res = await apiFetch(`${SIDECAR_URL}/api/honsla/message`, { method: "POST", body: form });
      if (res.ok || res.status < 500) break;
    } catch (error) {
      if (attempt === 1) throw error;
    }
  }
  if (!res) throw new Error("Recording failed before Honsla responded");
  if (!res.ok) throw new Error(await extractError(res, `Recording failed (HTTP ${res.status})`));
  const data = await res.json() as HonslaSectionResponse;
  return recordFirstUserTurn("confidence", sessionId, data);
}

export async function getHonslaState(sessionId: HonslaSessionId): Promise<HonslaState> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/state`);
  if (!res.ok) throw new Error(await extractError(res, "Failed to recover Honsla rehearsal"));
  return res.json();
}

export async function finishHonsla(sessionId: HonslaSessionId): Promise<HonslaReport> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/finish`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to build Honsla report"));
  const data = await res.json() as HonslaReport;
  return recordSessionCompletion("confidence", data);
}

export async function abandonHonsla(sessionId: HonslaSessionId): Promise<{ session_id: HonslaSessionId; status: "abandoned"; report: null }> {
  const res = await apiFetch(`${SIDECAR_URL}/api/honsla/${sessionId}/abandon`, { method: "POST" });
  if (!res.ok) throw new Error(await extractError(res, "Failed to abandon Honsla rehearsal"));
  return res.json();
}
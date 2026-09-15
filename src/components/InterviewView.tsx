import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  abandonAdaptiveInterview,
  ApiError,
  endAdaptiveInterview,
  getAdaptiveInterviewState,
  startAdaptiveInterview,
  uploadResume,
  type AdaptiveInterviewBlueprint,
  type AdaptiveInterviewBlueprintProgress,
  type AdaptiveInterviewDuration,
  type AdaptiveInterviewMessageResponse,
  type AdaptiveInterviewRoleFamily,
  type AdaptiveInterviewSeniority,
  type AdaptiveInterviewSetup,
  type AdaptiveInterviewTranscriptEntry,
  type AdaptiveInterviewType,
  type ConversationResponse,
  type StrictReportData,
} from "../api";
import { useRealtimeConversation } from "../hooks/useRealtimeConversation";
import { speak, stopSpeaking } from "../lib/speak";
import { MODE_ACCENTS, MODE_INTROS } from "../modes";
import type { SessionStartSource } from "../telemetry";
import { ModeIntro } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";
import { StrictReportView } from "./StrictReportView";

type Stage = "recovering" | "intro" | "setup" | "interview" | "scoring" | "report";

type SetupState = AdaptiveInterviewSetup & { resume_name?: string };

interface RecoveryMetadata {
  setup: SetupState;
  blueprint: AdaptiveInterviewBlueprint;
  started_at: number;
}

interface InterviewViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

const ACTIVE_SESSION_KEY = "mulaqat:active-session-id";
const tokenKey = (sessionId: string) => `mulaqat:session:${sessionId}:access-token`;
const metadataKey = (sessionId: string) => `mulaqat:session:${sessionId}:metadata`;

const INTERVIEW_TYPES: { value: AdaptiveInterviewType; label: string; description: string }[] = [
  { value: "recruiter", label: "Recruiter", description: "Motivation, fit, and career story" },
  { value: "behavioral", label: "Behavioral", description: "Past examples, ownership, and teamwork" },
  { value: "technical", label: "Technical", description: "Spoken technical depth and reasoning" },
  { value: "hiring_manager", label: "Hiring manager", description: "Impact, execution, and judgment" },
  { value: "system_design", label: "System design", description: "Architecture discussion — no coding" },
  { value: "full", label: "Full interview", description: "A multi-round interview journey" },
];

const ROLE_FAMILIES: { value: AdaptiveInterviewRoleFamily; label: string }[] = [
  { value: "software", label: "Software engineering" },
  { value: "data", label: "Data" },
  { value: "product", label: "Product" },
  { value: "design", label: "Design" },
  { value: "sales", label: "Sales" },
  { value: "marketing", label: "Marketing" },
  { value: "finance", label: "Finance" },
  { value: "consulting", label: "Consulting" },
  { value: "campus", label: "Campus / graduate" },
];

const SENIORITIES: { value: AdaptiveInterviewSeniority; label: string }[] = [
  { value: "entry", label: "Entry" },
  { value: "mid", label: "Mid-level" },
  { value: "senior", label: "Senior" },
  { value: "lead", label: "Lead" },
];

const DURATIONS: AdaptiveInterviewDuration[] = [10, 20, 30, 45, 60];

const DEFAULT_SETUP: SetupState = {
  interview_type: "behavioral",
  role_family: "software",
  target_role: "",
  seniority: "mid",
  duration: 20,
  difficulty: 3,
  job_description: "",
};

export function parseInterviewRecoveryMetadata(raw: string): RecoveryMetadata {
  const value = JSON.parse(raw) as unknown;
  if (!value || typeof value !== "object") throw new SyntaxError("Stored interview recovery data is invalid.");
  const candidate = value as Partial<RecoveryMetadata>;
  const setup = candidate.setup as Partial<SetupState> | undefined;
  const blueprint = candidate.blueprint as Partial<AdaptiveInterviewBlueprint> | undefined;
  const validSetup = Boolean(
    setup
    && INTERVIEW_TYPES.some((item) => item.value === setup.interview_type)
    && ROLE_FAMILIES.some((item) => item.value === setup.role_family)
    && SENIORITIES.some((item) => item.value === setup.seniority)
    && DURATIONS.includes(setup.duration as AdaptiveInterviewDuration)
    && typeof setup.target_role === "string"
    && setup.target_role.trim()
    && Number.isInteger(setup.difficulty)
    && Number(setup.difficulty) >= 1
    && Number(setup.difficulty) <= 5
  );
  const validBlueprint = Boolean(
    blueprint
    && typeof blueprint.target_role === "string"
    && Number.isFinite(blueprint.duration_minutes)
    && Number.isFinite(blueprint.total_turn_budget)
    && Array.isArray(blueprint.rounds)
    && blueprint.rounds.length > 0
    && blueprint.rounds.every((round) => round && typeof round.id === "string" && typeof round.label === "string")
  );
  if (!validSetup || !validBlueprint || !Number.isFinite(candidate.started_at) || Number(candidate.started_at) <= 0) {
    throw new SyntaxError("Stored interview recovery data is invalid.");
  }
  return candidate as RecoveryMetadata;
}

export function isTerminalInterviewRecoveryFailure(error: unknown): boolean {
  const message = error instanceof Error ? error.message : "";
  return (
    (error instanceof ApiError && (error.status === 403 || error.status === 404))
    || error instanceof SyntaxError
    || message.includes("can no longer be recovered")
  );
}

function readActiveSessionId(): string | null {
  try {
    const value = sessionStorage.getItem(ACTIVE_SESSION_KEY)?.trim() || "";
    return /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(value) ? value : null;
  } catch {
    return null;
  }
}

function storeRecovery(sessionId: string, token: string, metadata: RecoveryMetadata): void {
  try {
    sessionStorage.setItem(ACTIVE_SESSION_KEY, String(sessionId));
    sessionStorage.setItem(tokenKey(sessionId), token);
    sessionStorage.setItem(metadataKey(sessionId), JSON.stringify(metadata));
  } catch {
    // The component still owns the capability in memory for this tab.
  }
}

function clearRecovery(sessionId: string | null): void {
  if (!sessionId) return;
  try {
    sessionStorage.removeItem(tokenKey(sessionId));
    sessionStorage.removeItem(metadataKey(sessionId));
    if (sessionStorage.getItem(ACTIVE_SESSION_KEY) === String(sessionId)) {
      sessionStorage.removeItem(ACTIVE_SESSION_KEY);
    }
  } catch {
    // Storage cleanup must not block navigation or report display.
  }
}

function humanize(value: string): string {
  return value.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatTime(seconds: number): string {
  const minutes = Math.floor(Math.max(0, seconds) / 60);
  const remainder = Math.max(0, seconds) % 60;
  return `${minutes}:${remainder.toString().padStart(2, "0")}`;
}

export function InterviewView({ launchSource, onExit }: InterviewViewProps) {
  const activeAtMount = useMemo(readActiveSessionId, []);
  const [stage, setStage] = useState<Stage>(activeAtMount ? "recovering" : "intro");
  const [recoveryAttempt, setRecoveryAttempt] = useState(0);
  const [setup, setSetup] = useState<SetupState>(DEFAULT_SETUP);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [accessToken, setAccessToken] = useState("");
  const [blueprint, setBlueprint] = useState<AdaptiveInterviewBlueprint | null>(null);
  const [progress, setProgress] = useState<AdaptiveInterviewBlueprintProgress | null>(null);
  const [seedTranscript, setSeedTranscript] = useState<AdaptiveInterviewTranscriptEntry[]>([]);
  const [currentRound, setCurrentRound] = useState("");
  const [currentRoundLabel, setCurrentRoundLabel] = useState("");
  const [currentCompetency, setCurrentCompetency] = useState("");
  const [difficulty, setDifficulty] = useState(3);
  const [isClosing, setIsClosing] = useState(false);
  const [needsResume, setNeedsResume] = useState(false);
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [timeLeft, setTimeLeft] = useState(DEFAULT_SETUP.duration * 60);
  const [starting, setStarting] = useState(false);
  const [pendingVoiceStart, setPendingVoiceStart] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<StrictReportData | null>(null);
  const sessionRef = useRef<string | null>(null);
  const endingRef = useRef(false);
  const transcriptEndRef = useRef<HTMLDivElement>(null);

  const handleResponse = useCallback((response: ConversationResponse | AdaptiveInterviewMessageResponse) => {
    if (!("turn_count" in response)) return;
    const adaptive = response as AdaptiveInterviewMessageResponse;
    setCurrentRound(adaptive.round || adaptive.phase);
    setCurrentCompetency(adaptive.competency);
    setDifficulty(adaptive.difficulty);
    setProgress((previous) => previous ? {
      ...previous,
      turns_used: adaptive.turn_count,
      completed_rounds: Math.max(previous.completed_rounds, blueprint?.rounds.findIndex((round) => round.id === adaptive.round) ?? 0),
      current_round_number: Math.max(1, (blueprint?.rounds.findIndex((round) => round.id === adaptive.round) ?? 0) + 1),
    } : previous);
    const round = blueprint?.rounds.find((item) => item.id === adaptive.round);
    if (round) setCurrentRoundLabel(round.label);
    if (adaptive.is_closing) setIsClosing(true);
  }, [blueprint]);

  const voice = useRealtimeConversation({
    sessionId,
    mode: "interview",
    interviewAccessToken: accessToken || undefined,
    onResponse: handleResponse,
    silenceThreshold: 1500,
    minRecordingTime: 600,
  });

  useEffect(() => { sessionRef.current = sessionId; }, [sessionId]);

  useEffect(() => {
    if (pendingVoiceStart && stage === "interview" && sessionId && accessToken && !isClosing) {
      setPendingVoiceStart(false);
      void voice.start();
    }
  }, [accessToken, isClosing, pendingVoiceStart, sessionId, stage, voice.start]);

  useEffect(() => {
    if (isClosing) {
      // Deactivate capture so the final response cannot reopen the microphone.
      // Shared response TTS is left to finish through speak.ts.
      voice.stop();
      setNeedsResume(false);
    }
  }, [isClosing, voice.stop]);

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [seedTranscript, voice.transcript]);

  useEffect(() => {
    if (!startedAt || !blueprint || stage === "report") return;
    const update = () => {
      const elapsed = Math.floor((Date.now() - startedAt) / 1000);
      setTimeLeft(Math.max(0, blueprint.duration_minutes * 60 - elapsed));
    };
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [blueprint, stage, startedAt]);

  useEffect(() => {
    if (!activeAtMount) return;
    const recoveredSessionId = activeAtMount;
    let cancelled = false;
    async function recover() {
      setError(null);
      try {
        const token = sessionStorage.getItem(tokenKey(recoveredSessionId)) ?? "";
        const rawMetadata = sessionStorage.getItem(metadataKey(recoveredSessionId));
        if (!token || !rawMetadata) throw new Error("This interview can no longer be recovered.");
        const metadata = parseInterviewRecoveryMetadata(rawMetadata);
        const state = await getAdaptiveInterviewState(recoveredSessionId, token);
        if (cancelled) return;
        if (state.status !== "active") {
          clearRecovery(recoveredSessionId);
          setError("This interview is no longer active.");
          setStage("intro");
          return;
        }
        setSessionId(recoveredSessionId);
        sessionRef.current = recoveredSessionId;
        setAccessToken(token);
        setSetup(metadata.setup);
        setBlueprint(metadata.blueprint);
        setStartedAt(metadata.started_at);
        setCurrentRound(state.current_round);
        setCurrentRoundLabel(state.current_round_label);
        setCurrentCompetency(state.current_competency);
        setDifficulty(state.difficulty);
        setProgress(state.blueprint_progress);
        setSeedTranscript(state.transcript);
        setIsClosing(state.is_closing);
        setStage("interview");
        if (!state.is_closing) setPendingVoiceStart(true);
      } catch (recoveryError) {
        const message = recoveryError instanceof Error ? recoveryError.message : "Interview recovery failed.";
        const terminalFailure = isTerminalInterviewRecoveryFailure(recoveryError);
        if (terminalFailure) clearRecovery(recoveredSessionId);
        if (!cancelled) {
          setError(message);
          setStage(terminalFailure ? "intro" : "recovering");
        }
      }
    }
    void recover();
    return () => { cancelled = true; };
  }, [activeAtMount, recoveryAttempt]);

  useEffect(() => () => {
    voice.stop();
    stopSpeaking();
  }, [voice.stop]);

  const fullDurationInvalid = setup.interview_type === "full" && setup.duration < 20;
  const targetRoleInvalid = !setup.target_role.trim();
  const combinedTranscript = useMemo(() => [
    ...seedTranscript.map((entry) => ({
      role: entry.role === "user" ? "candidate" as const : "interviewer" as const,
      text: entry.text,
    })),
    ...voice.transcript.map((entry) => ({
      role: entry.role === "user" ? "candidate" as const : "interviewer" as const,
      text: entry.text,
    })),
  ], [seedTranscript, voice.transcript]);

  async function handleResumeUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const uploaded = await uploadResume(file);
      setSetup((current) => ({ ...current, resume_artifact_id: uploaded.artifact_id, resume_name: uploaded.filename }));
    } catch (uploadError) {
      setError(uploadError instanceof Error ? uploadError.message : "Resume upload failed.");
    } finally {
      setUploading(false);
      event.target.value = "";
    }
  }

  async function handleStart(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (fullDurationInvalid || targetRoleInvalid || starting) return;
    setStarting(true);
    setError(null);
    try {
      const request: AdaptiveInterviewSetup = {
        interview_type: setup.interview_type,
        role_family: setup.role_family,
        target_role: setup.target_role,
        seniority: setup.seniority,
        duration: setup.duration,
        difficulty: setup.difficulty,
        ...(setup.resume_artifact_id ? { resume_artifact_id: setup.resume_artifact_id } : {}),
        ...(setup.job_description?.trim() ? { job_description: setup.job_description.trim() } : {}),
      };
      const started = await startAdaptiveInterview(request, launchSource);
      const timestamp = Date.now();
      setSessionId(started.session_id);
      sessionRef.current = started.session_id;
      setAccessToken(started.access_token);
      setBlueprint(started.blueprint);
      setStartedAt(timestamp);
      setTimeLeft(started.blueprint.duration_minutes * 60);
      setCurrentRound(started.round || started.phase);
      const firstRound = started.blueprint.rounds.find((round) => round.id === (started.round || started.phase));
      setCurrentRoundLabel(firstRound?.label ?? humanize(started.round || started.phase));
      setCurrentCompetency(started.competency);
      setDifficulty(started.difficulty);
      setProgress({
        current_round_number: started.blueprint.rounds.length ? 1 : 0,
        total_rounds: started.blueprint.rounds.length,
        completed_rounds: 0,
        turns_used: 0,
        total_turn_budget: started.blueprint.total_turn_budget,
      });
      setSeedTranscript([{ role: "assistant", text: started.opening_message }]);
      setIsClosing(false);
      setNeedsResume(false);
      storeRecovery(started.session_id, started.access_token, { setup, blueprint: started.blueprint, started_at: timestamp });
      setStage("interview");
      await speak(started.opening_message);
      if (sessionRef.current === started.session_id && !endingRef.current) setPendingVoiceStart(true);
    } catch (startError) {
      setError(startError instanceof Error ? startError.message : "Interview could not start.");
    } finally {
      setStarting(false);
    }
  }

  async function handleEnd() {
    if (!sessionId || !accessToken || endingRef.current) return;
    endingRef.current = true;
    voice.stop();
    stopSpeaking();
    setStage("scoring");
    setError(null);
    try {
      const completedReport = await endAdaptiveInterview(sessionId, accessToken);
      clearRecovery(sessionId);
      setReport(completedReport);
      setStage("report");
    } catch (endError) {
      const message = endError instanceof Error ? endError.message : "Report generation failed.";
      setError(message);
      setNeedsResume(endError instanceof ApiError ? endError.status === 422 : true);
      setStage("interview");
    } finally {
      endingRef.current = false;
    }
  }

  function resumeListening() {
    if (isClosing) return;
    const completedEntries = voice.transcript.map((entry) => ({
      role: entry.role === "user" ? "user" as const : "assistant" as const,
      text: entry.text,
    }));
    if (completedEntries.length > 0) {
      setSeedTranscript((current) => [...current, ...completedEntries]);
    }
    setNeedsResume(false);
    setError(null);
    void voice.start();
  }

  async function handleExit() {
    if (!sessionId || !accessToken) {
      onExit();
      return;
    }
    if (!window.confirm("Exit Mulaqat and abandon this interview? This attempt will not be scored.")) return;
    endingRef.current = true;
    voice.stop();
    stopSpeaking();
    setError(null);
    try {
      await abandonAdaptiveInterview(sessionId, accessToken);
      clearRecovery(sessionId);
      sessionRef.current = null;
      onExit();
    } catch (abandonError) {
      setError(abandonError instanceof Error ? abandonError.message : "Could not abandon the interview.");
      endingRef.current = false;
    }
  }

  if (stage === "recovering") {
    return <div className="scoring-panel mulaqat-recovery">
      {!error && <div className="spinner" />}
      <p>{error || "Recovering your Mulaqat interview…"}</p>
      {error && <button className="mulaqat-resume" type="button" onClick={() => setRecoveryAttempt((attempt) => attempt + 1)}>Retry recovery</button>}
    </div>;
  }

  if (stage === "intro") {
    return <ModeIntro content={MODE_INTROS.interview} accent={MODE_ACCENTS.interview} onExit={onExit} onStart={() => { setError(null); setStage("setup"); }} />;
  }

  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={onExit} />;
  }

  return (
    <main className="mulaqat-view">
      <header className="mulaqat-header">
        <div><span>Mulaqat</span><h1>{stage === "setup" ? "Build your interview" : "Adaptive interview"}</h1></div>
        <button className="mulaqat-exit" type="button" onClick={() => void handleExit()}>Exit</button>
      </header>

      {(error || voice.error) && <div className="error-bar mulaqat-error" role="alert">{error || voice.error}</div>}

      {stage === "setup" && (
        <form className="mulaqat-setup" onSubmit={handleStart}>
          <section className="mulaqat-setup-hero">
            <p className="mulaqat-eyebrow">Your interview, configured clearly</p>
            <h2>Choose what you want to practise.</h2>
            <p>Questions adapt to your answers while a deterministic blueprint keeps the interview focused.</p>
          </section>

          <fieldset className="mulaqat-fieldset">
            <legend>Interview format</legend>
            <div className="mulaqat-format-grid">
              {INTERVIEW_TYPES.map((item) => <label key={item.value} className={setup.interview_type === item.value ? "is-selected" : ""}>
                <input type="radio" name="interview-type" value={item.value} checked={setup.interview_type === item.value} onChange={() => setSetup((current) => ({ ...current, interview_type: item.value }))} />
                <strong>{item.label}</strong><span>{item.description}</span>
              </label>)}
            </div>
            {fullDurationInvalid && <p className="mulaqat-validation" role="alert">A full interview requires at least 20 minutes.</p>}
          </fieldset>

          <div className="mulaqat-form-grid">
            <label><span>Role family</span><select value={setup.role_family} onChange={(event) => setSetup((current) => ({ ...current, role_family: event.target.value as AdaptiveInterviewRoleFamily }))}>{ROLE_FAMILIES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
            <label><span>Target role</span><input value={setup.target_role} maxLength={200} placeholder="e.g. Frontend Engineer" required onChange={(event) => setSetup((current) => ({ ...current, target_role: event.target.value }))} /></label>
            <label><span>Seniority</span><select value={setup.seniority} onChange={(event) => setSetup((current) => ({ ...current, seniority: event.target.value as AdaptiveInterviewSeniority }))}>{SENIORITIES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
            <label><span>Duration</span><select value={setup.duration} onChange={(event) => setSetup((current) => ({ ...current, duration: Number(event.target.value) as AdaptiveInterviewDuration }))}>{DURATIONS.map((duration) => <option key={duration} value={duration}>{duration} minutes</option>)}</select></label>
          </div>

          <fieldset className="mulaqat-fieldset mulaqat-difficulty">
            <legend>Difficulty</legend>
            <div>{[1, 2, 3, 4, 5].map((level) => <label key={level} className={setup.difficulty === level ? "is-selected" : ""}><input type="radio" name="difficulty" checked={setup.difficulty === level} onChange={() => setSetup((current) => ({ ...current, difficulty: level }))} /><span>{level}</span></label>)}</div>
            <p>1 is supportive; 5 expects deeper, more precise answers.</p>
          </fieldset>

          <label className="mulaqat-textarea-label"><span>Job description <em>Optional</em></span><textarea value={setup.job_description ?? ""} maxLength={6000} rows={6} placeholder="Paste the role description to make questions more specific." onChange={(event) => setSetup((current) => ({ ...current, job_description: event.target.value }))} /></label>

          <section className="mulaqat-resume-card">
            <div><strong>Resume context <span>Optional</span></strong><p>Add your resume for more grounded questions. Uploading it will not start the interview.</p>{setup.resume_name && <small>Attached: {setup.resume_name}</small>}</div>
            <label className="mulaqat-upload">{uploading ? "Uploading…" : setup.resume_name ? "Replace resume" : "Upload resume"}<input hidden type="file" disabled={uploading} accept=".pdf,.docx,.txt,.png,.jpg,.jpeg,.webp,.bmp,.tiff" onChange={(event) => void handleResumeUpload(event)} /></label>
          </section>

          <div className="mulaqat-spoken-note"><strong>Spoken interview only</strong><span>There is no coding editor. Technical and system-design rounds are discussed out loud.</span></div>
          <button className="mulaqat-start" type="submit" disabled={starting || fullDurationInvalid || targetRoleInvalid}>{starting ? "Building your interview…" : "Start Mulaqat"}</button>
        </form>
      )}

      {stage === "scoring" && <div className="scoring-panel"><div className="spinner" /><p>Checking the evidence and preparing your report…</p></div>}

      {stage === "interview" && blueprint && (
        <section className="mulaqat-live">
          <div className="mulaqat-blueprint">
            <div className="mulaqat-blueprint-heading"><div><span>Interview blueprint</span><strong>{blueprint.target_role}</strong></div><span>{progress?.turns_used ?? 0} / {progress?.total_turn_budget ?? blueprint.total_turn_budget} turns</span></div>
            <div className="mulaqat-rounds" aria-label="Interview rounds">{blueprint.rounds.map((round, index) => {
              const currentIndex = Math.max(0, (progress?.current_round_number ?? 1) - 1);
              const state = isClosing || index < currentIndex ? "is-complete" : index === currentIndex ? "is-current" : "";
              return <div key={round.id} className={state}><span>{index + 1}</span><strong>{round.label}</strong><small>{round.turn_budget} turns · {round.duration_minutes} min</small></div>;
            })}</div>
          </div>

          <div className="mulaqat-live-meta">
            <div><span>Current round</span><strong>{currentRoundLabel || humanize(currentRound)}</strong></div>
            <div><span>Competency</span><strong>{humanize(currentCompetency || "starting")}</strong></div>
            <div><span>Difficulty</span><strong>{difficulty} / 5</strong></div>
            <div className={timeLeft <= 60 ? "is-low" : ""}><span>Time remaining</span><strong>{formatTime(timeLeft)}</strong></div>
          </div>

          <div className="mulaqat-conversation">
            <div className="interview-transcript mulaqat-transcript" aria-live="polite">
              {combinedTranscript.map((entry, index) => <div key={`${entry.role}-${index}`} className={`transcript-entry ${entry.role}`}><span className="role-label">{entry.role === "interviewer" ? "Interviewer" : "You"}</span><p>{entry.text}</p></div>)}
              <div ref={transcriptEndRef} />
            </div>
            <aside className="mulaqat-voice-stage">
              <SessionActivityVisual mode="interview" state={voice.state} audioLevel={voice.audioLevel} presentation="stage" gain={0.7} inactiveOpacity={1} />
              <strong>{isClosing ? "Interview plan complete" : voice.state === "idle" ? "Ready" : voice.state === "listening" ? "Listening — start speaking" : voice.state === "recording" ? "Hearing you…" : voice.state === "processing" ? "Thinking…" : voice.state === "speaking" ? "Interviewer speaking…" : "Paused"}</strong>
              <span>{isClosing ? "Generate your report when you are ready." : "Answer naturally. The interviewer responds after you pause."}</span>
            </aside>
          </div>

          {(needsResume || (voice.state === "idle" && !isClosing && (error || voice.error))) && <button className="mulaqat-resume" type="button" onClick={resumeListening}>Resume Listening</button>}
          <div className="mulaqat-live-actions">
            <button className="mulaqat-end" type="button" onClick={() => void handleEnd()}>{isClosing ? "Generate Report" : "End & Get Report"}</button>
            <button className="mulaqat-abandon" type="button" onClick={() => void handleExit()}>Exit</button>
          </div>
          <p className="mulaqat-live-note">Only your spoken answers and visible interview context are used during this session. No scores are shown until a report is successfully generated.</p>
        </section>
      )}
    </main>
  );
}

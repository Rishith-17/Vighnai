/**
 * Tark — durable spoken project-defense practice.
 *
 * Phase 1 preserves the existing presentation and panel-review experience while
 * adding token-gated session recovery and replay-safe audio turn submission.
 */

import { useState, useRef, useEffect, useCallback, useMemo } from "react";
import {
  abandonProjectDefense,
  answerProjectGrill,
  getPanelTypes,
  getProjectDefenseState,
  startProjectDefense,
  sendProjectPresentation,
  startProjectGrill,
  finishProjectDefense,
  type PanelType,
  type ProjectInfo,
  type ProjectDefenseStart,
  type GrillQuestion,
  type StrictReportData,
  ApiError,
} from "../api";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import type { SessionStartSource } from "../telemetry";
import { speak, stopSpeaking } from "../lib/speak";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

type Stage = "recovering" | "intro" | "setup" | "present" | "grill" | "scoring" | "report";

interface ProjectDefenseViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

interface RecoveryMetadata {
  project: ProjectInfo;
  panelType: string;
  intensity: number;
}

const ACTIVE_SESSION_KEY = "tark:active-session-id";
const tokenKey = (sessionId: string) => `tark:session:${sessionId}:access-token`;
const metadataKey = (sessionId: string) => `tark:session:${sessionId}:metadata`;

const EMPTY_PROJECT: ProjectInfo = {
  title: "", problem: "", solution: "", tech: "", role: "", results: "", notes: "",
};

const FIELDS: { key: keyof ProjectInfo; label: string; placeholder: string; rows?: number }[] = [
  { key: "title", label: "Project name", placeholder: "e.g. MediTrack — medication reminder app" },
  { key: "problem", label: "Problem it solves", placeholder: "What pain point / who has it?", rows: 2 },
  { key: "solution", label: "Your solution", placeholder: "How it works, the core idea", rows: 2 },
  { key: "tech", label: "Tech / approach", placeholder: "Stack, methods, key components" },
  { key: "role", label: "Your role", placeholder: "What YOU built or contributed" },
  { key: "results", label: "Results / impact", placeholder: "Metrics, outcomes, traction (or expected)" },
  { key: "notes", label: "Anything else (optional)", placeholder: "Constraints, tradeoffs, future work", rows: 2 },
];

interface Line { role: "panel" | "you"; text: string; }

function readActiveSessionId(): string | null {
  try {
    const value = sessionStorage.getItem(ACTIVE_SESSION_KEY)?.trim() ?? "";
    return /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(value) ? value : null;
  } catch {
    return null;
  }
}

function storeRecovery(session: ProjectDefenseStart, metadata: RecoveryMetadata): void {
  try {
    sessionStorage.setItem(ACTIVE_SESSION_KEY, String(session.session_id));
    sessionStorage.setItem(tokenKey(session.session_id), session.access_token);
    sessionStorage.setItem(metadataKey(session.session_id), JSON.stringify(metadata));
  } catch {
    // In-memory state still keeps the session usable for this tab.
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
    // Cleanup should never block the report or navigation.
  }
}

function parseRecoveryMetadata(raw: string | null): RecoveryMetadata | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as Partial<RecoveryMetadata>;
    const project = value.project;
    const intensity = value.intensity;
    if (!project || typeof value.panelType !== "string" || typeof intensity !== "number" || !Number.isInteger(intensity)) return null;
    for (const key of Object.keys(EMPTY_PROJECT) as (keyof ProjectInfo)[]) {
      if (typeof project[key] !== "string") return null;
    }
    return { project: project as ProjectInfo, panelType: value.panelType, intensity };
  } catch {
    return null;
  }
}

export function ProjectDefenseView({ launchSource, onExit }: ProjectDefenseViewProps) {
  const activeAtMount = useMemo(readActiveSessionId, []);
  const [stage, setStage] = useState<Stage>(activeAtMount ? "recovering" : "intro");
  const [error, setError] = useState<string | null>(null);
  const [panels, setPanels] = useState<PanelType[]>([]);
  const [project, setProject] = useState<ProjectInfo>(EMPTY_PROJECT);
  const [panelType, setPanelType] = useState("technical");
  const [intensity, setIntensity] = useState(3);
  const [session, setSession] = useState<ProjectDefenseStart | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [starting, setStarting] = useState(false);
  const [grill, setGrill] = useState<GrillQuestion | null>(null);
  const [report, setReport] = useState<StrictReportData | null>(null);
  const [resumeVoice, setResumeVoice] = useState<"present" | "grill" | null>(null);

  const sessionRef = useRef<ProjectDefenseStart | null>(null);
  const busyRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => { scrollRef.current?.scrollIntoView({ behavior: "smooth" }); }, [lines]);

  const deliveryVoice = useRealtimeVoice({
    silenceThreshold: 3500,
    onAudio: async (blob) => {
      const current = sessionRef.current;
      if (!current) return { stop: true };
      try {
        const result = await sendProjectPresentation(blob, current.session_id, current.access_token);
        const text = result.user_text?.trim();
        if (text) setLines((previous) => [...previous, { role: "you", text }]);
        return {};
      } catch (turnError) {
        setError(turnError instanceof Error ? turnError.message : "Delivery failed");
        return {};
      }
    },
  });

  const grillVoice = useRealtimeVoice({
    silenceThreshold: 1700,
    onAudio: async (blob) => {
      const current = sessionRef.current;
      if (!current || busyRef.current) return { stop: true };
      busyRef.current = true;
      try {
        const result = await answerProjectGrill(blob, current.session_id, current.access_token);
        const text = result.user_text?.trim();
        if (text) setLines((previous) => [...previous, { role: "you", text }]);
        setGrill(result);
        if (result.grill_complete) return { stop: true };
        if (result.question) {
          setLines((previous) => [...previous, { role: "panel", text: result.question! }]);
          return { speak: result.question };
        }
        return {};
      } catch (turnError) {
        setError(turnError instanceof Error ? turnError.message : "Answer failed");
        return {};
      } finally {
        busyRef.current = false;
      }
    },
  });

  useEffect(() => {
    if (!resumeVoice) return;
    setResumeVoice(null);
    if (resumeVoice === "present") void deliveryVoice.start();
    else void grillVoice.start();
  }, [deliveryVoice.start, grillVoice.start, resumeVoice]);

  useEffect(() => {
    if (activeAtMount === null) return;
    const sessionId = activeAtMount;
    let cancelled = false;
    async function recover() {
      const token = sessionStorage.getItem(tokenKey(sessionId)) ?? "";
      const metadata = parseRecoveryMetadata(sessionStorage.getItem(metadataKey(sessionId)));
      if (!token || !metadata) {
        clearRecovery(sessionId);
        if (!cancelled) {
          setError("This Tark session can no longer be recovered.");
          setStage("intro");
        }
        return;
      }
      try {
        const state = await getProjectDefenseState(sessionId, token);
        if (cancelled) return;
        if (state.status !== "active") {
          clearRecovery(sessionId);
          setError("This Tark session is no longer active.");
          setStage("intro");
          return;
        }
        const opening = state.transcript.find((entry) => entry.role === "assistant")?.text ?? "Welcome back to Tark.";
        const recovered: ProjectDefenseStart = {
          session_id: sessionId,
          access_token: token,
          panel_type: state.panel_type,
          intensity: state.intensity,
          opening_message: opening,
          project_title: state.project_title,
          phase: "presentation",
        };
        setProject(metadata.project);
        setPanelType(metadata.panelType);
        setIntensity(metadata.intensity);
        setSession(recovered);
        sessionRef.current = recovered;
        setLines(state.transcript.map((entry) => ({ role: entry.role === "user" ? "you" : "panel", text: entry.text })));
        setGrill(state.grill);
        const recoveredStage = state.phase === "panel_review" ? "grill" : "present";
        setStage(recoveredStage);
        setResumeVoice(recoveredStage);
      } catch (recoveryError) {
        if (recoveryError instanceof ApiError && (recoveryError.status === 403 || recoveryError.status === 404)) {
          clearRecovery(activeAtMount);
        }
        if (!cancelled) {
          setError(recoveryError instanceof Error ? recoveryError.message : "Tark recovery failed.");
          setStage("intro");
        }
      }
    }
    void recover();
    return () => { cancelled = true; };
  }, [activeAtMount]);

  useEffect(() => () => {
    deliveryVoice.stop();
    grillVoice.stop();
    stopSpeaking();
  }, [deliveryVoice.stop, grillVoice.stop]);

  async function openSetup() {
    setStage("setup");
    if (panels.length === 0) {
      try { setPanels(await getPanelTypes()); } catch { /* setup remains usable with default panel */ }
    }
  }

  const canStart = project.title.trim() && project.problem.trim() && project.solution.trim();

  async function handleStart() {
    if (!canStart) {
      setError("Fill in at least the name, problem, and solution.");
      return;
    }
    setError(null);
    setStarting(true);
    try {
      const started = await startProjectDefense(project, panelType, intensity, launchSource);
      setSession(started);
      sessionRef.current = started;
      setLines([{ role: "panel", text: started.opening_message }]);
      setGrill(null);
      storeRecovery(started, { project, panelType, intensity });
      setStage("present");
      await speak(started.opening_message);
      await deliveryVoice.start();
    } catch (startError) {
      setError(startError instanceof Error ? startError.message : "Failed to start");
    } finally {
      setStarting(false);
    }
  }

  const handleFinishPresenting = useCallback(async () => {
    deliveryVoice.stop();
    stopSpeaking();
    const current = sessionRef.current;
    if (!current) return;
    setStage("grill");
    try {
      const question = await startProjectGrill(current.session_id, current.access_token);
      setGrill(question);
      if (question.question) {
        setLines((previous) => [...previous, { role: "panel", text: question.question! }]);
        await speak(question.question);
        await grillVoice.start();
      }
    } catch (grillError) {
      setError(grillError instanceof Error ? grillError.message : "Failed to start panel review");
      setStage("present");
    }
  }, [deliveryVoice.stop, grillVoice.start]);

  const handleFinishDefense = useCallback(async () => {
    grillVoice.stop();
    stopSpeaking();
    const current = sessionRef.current;
    if (!current) { onExit(); return; }
    setStage("scoring");
    try {
      const completed = await finishProjectDefense(current.session_id, current.access_token);
      clearRecovery(current.session_id);
      setReport(completed);
      setStage("report");
    } catch (finishError) {
      setError(finishError instanceof Error ? finishError.message : "Scoring failed");
      setStage("grill");
    }
  }, [grillVoice.stop, onExit]);

  function handleExit() {
    const current = sessionRef.current;
    deliveryVoice.stop();
    grillVoice.stop();
    stopSpeaking();
    if (current) {
      void abandonProjectDefense(current.session_id, current.access_token)
        .then(() => clearRecovery(current.session_id))
        .catch(() => undefined);
    }
    onExit();
  }

  if (stage === "report" && report) return <StrictReportView report={report} onDone={onExit} />;
  if (stage === "recovering") {
    return <div className="scoring-panel"><div className="spinner" /><p>Restoring your Tark defense…</p></div>;
  }
  if (stage === "intro") {
    return <ModeIntro content={MODE_INTROS["project-defense"]} accent={MODE_ACCENTS["project-defense"]} onExit={handleExit} onStart={openSetup} />;
  }

  const statusLabel: Record<string, string> = {
    idle: "Getting ready…", listening: "Listening — go ahead", recording: "Recording…",
    processing: "Processing…", speaking: "Panel is speaking…",
  };
  const activeVoice = stage === "present" ? deliveryVoice : grillVoice;

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Tark — Project defense</h2>
        <button className="end-btn" onClick={handleExit}>Exit</button>
      </div>
      {error && <div className="error-bar">{error}</div>}

      {stage === "setup" && (
        <div className="setup-panel">
          <div className="project-form">
            {FIELDS.map((field) => (
              <div key={field.key} className="form-row">
                <label className="field-label">{field.label}</label>
                <textarea className="text-input" placeholder={field.placeholder} rows={field.rows || 1} value={project[field.key]} onChange={(event) => setProject((current) => ({ ...current, [field.key]: event.target.value }))} />
              </div>
            ))}
          </div>
          <p className="field-label">Who's on the panel?</p>
          <div className="slide-list">
            {panels.map((panel) => (
              <div key={panel.key} className={`slide-card ${panelType === panel.key ? "active" : ""}`} onClick={() => setPanelType(panel.key)}>
                <div className="slide-card-main"><span className="slide-title">{panel.title}</span><span className="slide-preview">{panel.focus}</span></div>
              </div>
            ))}
          </div>
          <p className="field-label">Grilling intensity — {intensity}/5</p>
          <input className="intensity-slider" type="range" min={1} max={5} step={1} value={intensity} onChange={(event) => setIntensity(Number(event.target.value))} />
          <div className="intensity-legend"><span>Gentle</span><span>Brutal</span></div>
          <button className="primary-btn" onClick={handleStart} disabled={starting || !canStart}>{starting ? "Setting up…" : "Start — I'll Present"}</button>
        </div>
      )}

      {(stage === "present" || stage === "grill") && session && (
        <div className="interview-panel">
          <div className="interview-meta">
            <span className="target-role">{session.project_title}</span>
            <span className="phase-badge">{stage === "present" ? "Presenting" : "Panel Review"}</span>
          </div>
          {stage === "grill" && (
            <div className="grill-progress">
              {grill?.defense_stage === "cross_examination"
                ? `Cross-examination · ${grill.cross_examination_exchanges ?? 0}/${grill.cross_examination_range?.[1] ?? 3} challenges`
                : grill?.grill_complete
                  ? "Panel review complete"
                  : `Main defense · ${grill?.main_exchanges ?? 0}/${grill?.main_exchange_range?.[1] ?? 8} exchanges`}
            </div>
          )}
          <div className="interview-transcript">
            {lines.map((line, index) => <div key={`${line.role}-${index}`} className={`transcript-entry ${line.role === "panel" ? "interviewer" : "candidate"}`}><span className="role-label">{line.role === "panel" ? "Panel" : "You"}</span><p>{line.text}</p></div>)}
            <div ref={scrollRef} />
          </div>
          <div className="live-indicator"><SessionActivityVisual mode="project-defense" state={activeVoice.state} audioLevel={activeVoice.audioLevel} /><span className="live-label">{statusLabel[activeVoice.state] || ""}</span></div>
          {stage === "present" && <button className="primary-btn" onClick={handleFinishPresenting}>Done Presenting → Face the Panel</button>}
          {stage === "grill" && <button className="primary-btn" onClick={handleFinishDefense}>{grill?.grill_complete ? "Get My Defense Report" : "End & Get Report"}</button>}
        </div>
      )}

      {stage === "scoring" && <div className="scoring-panel"><div className="spinner" /><p>Judging your defense…</p></div>}
    </div>
  );
}

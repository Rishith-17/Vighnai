/**
 * Project Presentation & Defense View.
 *
 * Flow: intro → project form + panel picker + intensity → present (hands-free monologue)
 *        → grilling Q&A (adversarial, hands-free) → strict report + poke-holes.
 */

import { useState, useRef, useEffect, useCallback } from "react";
import {
  getPanelTypes,
  startProjectDefense,
  sendProjectPresentation,
  startProjectGrill,
  answerProjectGrill,
  finishProjectDefense,
  PanelType,
  ProjectInfo,
  ProjectDefenseStart,
  GrillQuestion,
  StrictReportData,
} from "../api";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import { speak, stopSpeaking } from "../lib/speak";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";

type Stage = "intro" | "setup" | "present" | "grill" | "scoring" | "report";

interface ProjectDefenseViewProps {
  onExit: () => void;
}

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

export function ProjectDefenseView({ onExit }: ProjectDefenseViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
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

  const sessionRef = useRef<ProjectDefenseStart | null>(null);
  const busyRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => { scrollRef.current?.scrollIntoView({ behavior: "smooth" }); }, [lines]);

  // Delivery: long silence for a monologue.
  const deliveryVoice = useRealtimeVoice({
    silenceThreshold: 3500,
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s) return { stop: true };
      try {
        const res = await sendProjectPresentation(blob, s.session_id);
        const txt = res.user_text?.trim();
        if (txt) setLines((p) => [...p, { role: "you", text: txt }]);
        return {}; // keep listening; user ends manually
      } catch (err) {
        setError(err instanceof Error ? err.message : "Delivery failed");
        return {};
      }
    },
  });

  // Q&A: shorter silence for back-and-forth answers.
  const grillVoice = useRealtimeVoice({
    silenceThreshold: 1700,
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s || busyRef.current) return { stop: true };
      busyRef.current = true;
      try {
        const res = await answerProjectGrill(blob, s.session_id);
        const txt = res.user_text?.trim();
        if (txt) setLines((p) => [...p, { role: "you", text: txt }]);
        setGrill(res);
        if (res.grill_complete) {
          busyRef.current = false;
          return { stop: true };
        }
        if (res.question) {
          setLines((p) => [...p, { role: "panel", text: res.question! }]);
          busyRef.current = false;
          return { speak: res.question };
        }
        busyRef.current = false;
        return {};
      } catch (err) {
        setError(err instanceof Error ? err.message : "Answer failed");
        busyRef.current = false;
        return {};
      }
    },
  });

  async function openSetup() {
    setStage("setup");
    if (panels.length === 0) {
      try { setPanels(await getPanelTypes()); } catch { /* ignore */ }
    }
  }

  const canStart = project.title.trim() && project.problem.trim() && project.solution.trim();

  async function handleStart() {
    if (!canStart) { setError("Fill in at least the name, problem, and solution."); return; }
    setError(null); setStarting(true);
    try {
      const s = await startProjectDefense(project, panelType, intensity);
      setSession(s); sessionRef.current = s;
      setLines([{ role: "panel", text: s.opening_message }]);
      setStage("present");
      await speak(s.opening_message);
      deliveryVoice.start();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    } finally { setStarting(false); }
  }

  const handleFinishPresenting = useCallback(async () => {
    deliveryVoice.stop(); stopSpeaking();
    const s = sessionRef.current;
    if (!s) return;
    setStage("grill");
    try {
      const q = await startProjectGrill(s.session_id);
      setGrill(q);
      if (q.question) {
        setLines((p) => [...p, { role: "panel", text: q.question! }]);
        await speak(q.question);
        grillVoice.start();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start Q&A");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleFinishDefense = useCallback(async () => {
    grillVoice.stop(); stopSpeaking();
    const s = sessionRef.current;
    if (!s) { onExit(); return; }
    setStage("scoring");
    try {
      const r = await finishProjectDefense(s.session_id);
      setReport(r); setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("grill");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onExit]);

  // ── Render ──
  if (stage === "report" && report) return <StrictReportView report={report} onDone={onExit} />;

  if (stage === "intro") {
    return <ModeIntro content={MODE_INTROS["project-defense"]} accent={MODE_ACCENTS["project-defense"]} onExit={onExit} onStart={openSetup} />;
  }

  const statusLabel: Record<string, string> = {
    idle: "Getting ready…", listening: "Listening — go ahead", recording: "Recording…",
    processing: "Processing…", speaking: "Panel is speaking…",
  };
  const activeVoice = stage === "present" ? deliveryVoice : grillVoice;

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Project Defense</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>
      {error && <div className="error-bar">{error}</div>}

      {/* Setup: form + panel + intensity */}
      {stage === "setup" && (
        <div className="setup-panel">
          <div className="project-form">
            {FIELDS.map((f) => (
              <div key={f.key} className="form-row">
                <label className="field-label">{f.label}</label>
                <textarea
                  className="text-input"
                  placeholder={f.placeholder}
                  rows={f.rows || 1}
                  value={project[f.key]}
                  onChange={(e) => setProject((p) => ({ ...p, [f.key]: e.target.value }))}
                />
              </div>
            ))}
          </div>

          <p className="field-label">Who's on the panel?</p>
          <div className="slide-list">
            {panels.map((pt) => (
              <div key={pt.key}
                className={`slide-card ${panelType === pt.key ? "active" : ""}`}
                onClick={() => setPanelType(pt.key)}>
                <div className="slide-card-main">
                  <span className="slide-title">{pt.title}</span>
                  <span className="slide-preview">{pt.focus}</span>
                </div>
              </div>
            ))}
          </div>

          <p className="field-label">Grilling intensity — {intensity}/5</p>
          <input
            className="intensity-slider"
            type="range" min={1} max={5} step={1}
            value={intensity}
            onChange={(e) => setIntensity(Number(e.target.value))}
          />
          <div className="intensity-legend">
            <span>Gentle</span><span>Brutal</span>
          </div>

          <button className="primary-btn" onClick={handleStart} disabled={starting || !canStart}>
            {starting ? "Setting up…" : "Start — I'll Present"}
          </button>
        </div>
      )}

      {/* Present + Grill share the live layout */}
      {(stage === "present" || stage === "grill") && session && (
        <div className="interview-panel">
          <div className="interview-meta">
            <span className="target-role">{session.project_title}</span>
            <span className="phase-badge">{stage === "present" ? "Presenting" : "Defense Q&A"}</span>
          </div>

          {stage === "grill" && grill?.total_questions && (
            <div className="grill-progress">
              Question {(grill.question_index || 0) + 1} of {grill.total_questions}
            </div>
          )}

          <div className="interview-transcript">
            {lines.map((l, i) => (
              <div key={i} className={`transcript-entry ${l.role === "panel" ? "interviewer" : "candidate"}`}>
                <span className="role-label">{l.role === "panel" ? "Panel" : "You"}</span>
                <p>{l.text}</p>
              </div>
            ))}
            <div ref={scrollRef} />
          </div>

          <div className="live-indicator">
            <div className="live-orb" style={{ transform: `scale(${1 + activeVoice.audioLevel * 0.8})`, opacity: activeVoice.state === "recording" ? 1 : 0.6 }}>
              <div className="orb-inner" />
            </div>
            <span className="live-label">{statusLabel[activeVoice.state] || ""}</span>
          </div>

          {stage === "present" && (
            <button className="primary-btn" onClick={handleFinishPresenting}>
              Done Presenting → Face the Panel
            </button>
          )}
          {stage === "grill" && (
            <button className="primary-btn" onClick={handleFinishDefense}>
              {grill?.grill_complete ? "Get My Defense Report" : "End & Get Report"}
            </button>
          )}
        </div>
      )}

      {stage === "scoring" && (
        <div className="scoring-panel"><div className="spinner" /><p>Judging your defense…</p></div>
      )}
    </div>
  );
}

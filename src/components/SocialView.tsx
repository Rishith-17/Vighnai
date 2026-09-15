/**
 * Social Confidence View.
 *
 * Two sub-modes:
 *  - Practice: pick a scenario → hands-free voice roleplay with a persona → charisma report.
 *  - Advice: describe a real situation → structured coaching (no voice).
 */

import { useState, useRef, useEffect, useCallback } from "react";
import {
  getSocialScenarios,
  startSocialRoleplay,
  sendSocialMessage,
  endSocialRoleplay,
  getSocialAdvice,
  SocialScenario,
  SocialRoleplayStart,
  SocialAdvice,
  StrictReportData,
} from "../api";
import { getSocialProgress, SocialProgress } from "../api";
import { AdviceReport } from "./AdviceReport";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import type { SessionStartSource } from "../telemetry";
import { speak, stopSpeaking } from "../lib/speak";
import { SocialReportView } from "./SocialReportView";
import { SocialProgressView } from "./SocialProgressView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

type Stage = "intro" | "choose" | "setup" | "roleplay" | "scoring" | "report" | "advice" | "progress";

type Engagement = "up" | "neutral" | "down";

interface SocialViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

const DIFFICULTIES = [
  { v: 2, label: "Warm & easy" },
  { v: 3, label: "Realistic" },
  { v: 4, label: "Reserved / harder" },
];

interface Line { role: "them" | "you"; text: string; }

export function SocialView({ launchSource, onExit }: SocialViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [error, setError] = useState<string | null>(null);

  const [scenarios, setScenarios] = useState<SocialScenario[]>([]);
  const [selScenario, setSelScenario] = useState<string>("cafe");
  const [difficulty, setDifficulty] = useState(3);
  const [session, setSession] = useState<SocialRoleplayStart | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [report, setReport] = useState<StrictReportData | null>(null);
  const [engagement, setEngagement] = useState<Engagement>("neutral");
  const [progress, setProgress] = useState<SocialProgress | null>(null);

  // Advice sub-mode
  const [situation, setSituation] = useState("");
  const [advising, setAdvising] = useState(false);
  const [advice, setAdvice] = useState<SocialAdvice | null>(null);

  const sessionRef = useRef<SocialRoleplayStart | null>(null);
  const endingRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => { scrollRef.current?.scrollIntoView({ behavior: "smooth" }); }, [lines]);

  const voice = useRealtimeVoice({
    silenceThreshold: 1600,
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s || endingRef.current) return { stop: true };
      try {
        const res = await sendSocialMessage(blob, s.session_id);
        if (res.engagement) setEngagement(res.engagement);
        if (!res.user_text || !res.user_text.trim()) return {};
        setLines((p) => [...p, { role: "you", text: res.user_text }]);
        if (res.response_text) {
          setLines((p) => [...p, { role: "them", text: res.response_text }]);
          return { speak: res.response_text };
        }
        return {};
      } catch (err) {
        setError(err instanceof Error ? err.message : "Something went wrong");
        return {};
      }
    },
  });

  async function openChooser() {
    setStage("choose");
    if (scenarios.length === 0) {
      try { setScenarios(await getSocialScenarios()); } catch { /* ignore */ }
    }
  }

  async function handleStartRoleplay() {
    setError(null);
    try {
      const s = await startSocialRoleplay(selScenario, difficulty, launchSource);
      setSession(s); sessionRef.current = s;
      setLines([{ role: "them", text: s.opening_message }]);
      setStage("roleplay");
      speakThenListen(s.opening_message);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    }
  }

  const speakThenListen = useCallback(async (text: string) => {
    await speak(text);
    if (!endingRef.current) voice.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleEnd = useCallback(async () => {
    if (endingRef.current) return;
    endingRef.current = true;
    voice.stop(); stopSpeaking();
    const s = sessionRef.current;
    if (!s) { onExit(); return; }
    setStage("scoring");
    try {
      const r = await endSocialRoleplay(s.session_id);
      setReport(r); setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("roleplay"); endingRef.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onExit]);

  async function handleAdvise() {
    if (!situation.trim()) { setError("Please describe your situation."); return; }
    setAdvising(true); setError(null);
    try {
      setAdvice(await getSocialAdvice(situation.trim()));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to get advice");
    } finally { setAdvising(false); }
  }

  async function handleViewProgress() {
    try { setProgress(await getSocialProgress()); } catch { setProgress({ history: {} }); }
    setStage("progress");
  }

  // ── Render ──
  if (stage === "report" && report) {
    return (
      <SocialReportView
        report={report}
        sessionId={Number(report.session_id)}
        personaName={session?.persona_name || "They"}
        onDone={onExit}
        onViewProgress={handleViewProgress}
      />
    );
  }

  if (stage === "progress") {
    return <SocialProgressView progress={progress} onBack={() => setStage(report ? "report" : "choose")} />;
  }

  if (stage === "intro") {
    return <ModeIntro content={MODE_INTROS.social} accent={MODE_ACCENTS.social} onExit={onExit} onStart={openChooser} />;
  }

  const statusLabel: Record<string, string> = {
    idle: "Getting ready…", listening: "Listening — your turn", recording: "Hearing you…",
    processing: "Thinking…", speaking: `${session?.persona_name || "They"} are speaking…`,
  };

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Mehfil — Social confidence</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>
      {error && <div className="error-bar">{error}</div>}

      {/* Chooser */}
      {stage === "choose" && (
        <div className="choose-panel">
          <button className="choice-card" onClick={() => setStage("setup")}>
            <span className="choice-icon">🗣️</span>
            <span className="choice-title">Practice a conversation</span>
            <span className="choice-desc">Roleplay with a realistic person and get a charisma report</span>
          </button>
          <button className="choice-card" onClick={() => setStage("advice")}>
            <span className="choice-icon">💬</span>
            <span className="choice-title">Get advice on my situation</span>
            <span className="choice-desc">Describe what's happening — get concrete coaching</span>
          </button>
        </div>
      )}

      {/* Roleplay setup */}
      {stage === "setup" && (
        <div className="setup-panel">
          <p className="field-label">Choose a scenario</p>
          <div className="slide-list">
            {scenarios.map((sc) => (
              <div key={sc.key}
                className={`slide-card ${selScenario === sc.key ? "active" : ""}`}
                onClick={() => setSelScenario(sc.key)}>
                <div className="slide-card-main">
                  <span className="slide-title">{sc.title}</span>
                  <span className="slide-preview">{sc.context}</span>
                </div>
              </div>
            ))}
          </div>
          <p className="field-label">Difficulty</p>
          <div className="scope-choice">
            {DIFFICULTIES.map((d) => (
              <button key={d.v} className={`scope-btn ${difficulty === d.v ? "active" : ""}`} onClick={() => setDifficulty(d.v)}>
                {d.label}
              </button>
            ))}
          </div>
          <button className="primary-btn" onClick={handleStartRoleplay}>Start Conversation</button>
        </div>
      )}

      {/* Roleplay live */}
      {stage === "roleplay" && session && (
        <div className="interview-panel">
          <div className="interview-meta">
            <span className="target-role">{session.scenario}</span>
            <span className={`engagement-dot ${engagement}`} title="How the conversation feels">
              <span className="engagement-pulse" />
              {engagement === "up" ? "Warming up" : engagement === "down" ? "Cooling" : "Neutral"}
            </span>
          </div>
          {session.objective && (
            <div className="objective-strip">🎯 {session.objective}</div>
          )}
          <div className="interview-transcript">
            {lines.map((l, i) => (
              <div key={i} className={`transcript-entry ${l.role === "them" ? "interviewer" : "candidate"}`}>
                <span className="role-label">{l.role === "them" ? session.persona_name : "You"}</span>
                <p>{l.text}</p>
              </div>
            ))}
            <div ref={scrollRef} />
          </div>
          <div className="live-indicator">
            <SessionActivityVisual
              mode="social"
              state={voice.state}
              audioLevel={voice.audioLevel}
            />
            <span className="live-label">{statusLabel[voice.state] || ""}</span>
          </div>
          <button className="primary-btn" onClick={handleEnd}>End & Get My Charisma Report</button>
        </div>
      )}

      {/* Advice */}
      {stage === "advice" && (
        <div className="setup-panel">
          <p className="field-label">Describe your situation</p>
          <textarea
            className="text-input advice-textarea"
            placeholder="e.g. I like someone in my class. We text a lot and joke around, but I don't know how to move things forward without making it awkward…"
            value={situation}
            onChange={(e) => setSituation(e.target.value)}
            rows={5}
          />
          <button className="primary-btn" onClick={handleAdvise} disabled={advising}>
            {advising ? "Thinking…" : "Get Advice"}
          </button>

          {advice && <AdviceReport advice={advice} />}
        </div>
      )}

      {stage === "scoring" && (
        <div className="scoring-panel"><div className="spinner" /><p>Scoring how you came across…</p></div>
      )}
    </div>
  );
}

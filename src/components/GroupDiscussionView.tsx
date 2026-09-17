/**
 * Group Discussion (Charcha) View.
 *
 * A live, placement-style group discussion: pick a topic → the AI panel opens →
 * the user cuts in, argues, and references others by voice → a GD evaluation.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  getGDTopics,
  startGroupDiscussion,
  sendGDMessage,
  endGroupDiscussion,
  type GDTopic,
  type GDStart,
  type GDPanelLine,
  type StrictReportData,
} from "../api";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import type { SessionStartSource } from "../telemetry";
import { speak, stopSpeaking } from "../lib/speak";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

type Stage = "intro" | "setup" | "discussion" | "scoring" | "report";

interface GroupDiscussionViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

const DIFFICULTIES = [
  { v: 2, label: "Warm-up" },
  { v: 3, label: "Realistic" },
  { v: 4, label: "Competitive" },
  { v: 5, label: "High pressure" },
];

interface Line { speaker: string; text: string; you: boolean; }

function fmtTime(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${s.toString().padStart(2, "0")}`;
}

export function GroupDiscussionView({ launchSource, onExit }: GroupDiscussionViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [error, setError] = useState<string | null>(null);
  const [topics, setTopics] = useState<GDTopic[]>([]);
  const [selTopic, setSelTopic] = useState<string>("wfh");
  const [difficulty, setDifficulty] = useState(3);
  const [session, setSession] = useState<GDStart | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [report, setReport] = useState<StrictReportData | null>(null);
  const [elapsed, setElapsed] = useState(0);

  const sessionRef = useRef<GDStart | null>(null);
  const endingRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => { scrollRef.current?.scrollIntoView({ behavior: "smooth" }); }, [lines]);

  // Discussion timer.
  useEffect(() => {
    if (stage !== "discussion") return;
    const id = setInterval(() => setElapsed((e) => e + 1), 1000);
    return () => clearInterval(id);
  }, [stage]);

  const voice = useRealtimeVoice({
    silenceThreshold: 1600,
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s || endingRef.current) return { stop: true };
      try {
        const res = await sendGDMessage(blob, s.session_id);
        if (!res.user_text || !res.user_text.trim()) return {};
        setLines((p) => [...p, { speaker: "You", text: res.user_text, you: true }]);
        const panel: GDPanelLine[] = res.panel || [];
        if (panel.length) {
          setLines((p) => [...p, ...panel.map((l) => ({ speaker: l.speaker, text: l.text, you: false }))]);
          return { speak: panel.map((l) => l.text).join(" … ") };
        }
        return {};
      } catch (err) {
        setError(err instanceof Error ? err.message : "Something went wrong");
        return {};
      }
    },
  });

  async function openSetup() {
    setStage("setup");
    if (topics.length === 0) {
      try { setTopics(await getGDTopics()); } catch { /* ignore */ }
    }
  }

  const speakThenListen = useCallback(async (texts: string[]) => {
    for (const t of texts) { if (!endingRef.current) await speak(t); }
    if (!endingRef.current) voice.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleStart() {
    setError(null);
    try {
      const s = await startGroupDiscussion(selTopic, difficulty, launchSource);
      setSession(s); sessionRef.current = s;
      setLines(s.opening_panel.map((l) => ({ speaker: l.speaker, text: l.text, you: false })));
      setElapsed(0);
      setStage("discussion");
      void speakThenListen(s.opening_panel.map((l) => l.text));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    }
  }

  const handleEnd = useCallback(async () => {
    if (endingRef.current) return;
    endingRef.current = true;
    voice.stop(); stopSpeaking();
    const s = sessionRef.current;
    if (!s) { onExit(); return; }
    setStage("scoring");
    try {
      const r = await endGroupDiscussion(s.session_id);
      setReport(r); setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("discussion"); endingRef.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onExit]);

  // ── Render ──
  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={onExit} />;
  }

  if (stage === "intro") {
    return <ModeIntro content={MODE_INTROS["group-discussion"]} accent={MODE_ACCENTS["group-discussion"]} onExit={onExit} onStart={openSetup} />;
  }

  const statusLabel: Record<string, string> = {
    idle: "Getting ready…", listening: "Your turn — cut in", recording: "Hearing you…",
    processing: "The panel is reacting…", speaking: "The panel is speaking…",
  };

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Charcha — Group discussion</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>
      {error && <div className="error-bar">{error}</div>}

      {stage === "setup" && (
        <div className="setup-panel">
          <p className="field-label">Choose a topic</p>
          <div className="slide-list">
            {topics.map((t) => (
              <div key={t.key}
                className={`slide-card ${selTopic === t.key ? "active" : ""}`}
                onClick={() => setSelTopic(t.key)}>
                <div className="slide-card-main">
                  <span className="slide-title">{t.title}</span>
                  <span className="slide-preview">{t.type} · {t.context}</span>
                </div>
              </div>
            ))}
          </div>
          <p className="field-label">Panel intensity</p>
          <div className="scope-choice">
            {DIFFICULTIES.map((d) => (
              <button key={d.v} className={`scope-btn ${difficulty === d.v ? "active" : ""}`} onClick={() => setDifficulty(d.v)}>
                {d.label}
              </button>
            ))}
          </div>
          <button className="primary-btn" onClick={handleStart}>Enter the Discussion</button>
        </div>
      )}

      {stage === "discussion" && session && (
        <div className="interview-panel">
          <div className="interview-meta">
            <span className="target-role">{session.topic}</span>
            <span className="gd-timer">⏱ {fmtTime(elapsed)}</span>
          </div>
          <div className="gd-roster">
            {session.participants.map((p) => (
              <span key={p.name} className="gd-roster-chip">{p.name}</span>
            ))}
            <span className="gd-roster-chip gd-roster-you">You</span>
          </div>
          {session.objective && <div className="objective-strip">🎯 {session.objective}</div>}
          <div className="interview-transcript">
            {lines.map((l, i) => (
              <div key={i} className={`transcript-entry ${l.you ? "candidate" : "interviewer"}`}>
                <span className="role-label">{l.speaker}</span>
                <p>{l.text}</p>
              </div>
            ))}
            <div ref={scrollRef} />
          </div>
          <div className="live-indicator">
            <SessionActivityVisual mode="social" state={voice.state} audioLevel={voice.audioLevel} />
            <span className="live-label">{statusLabel[voice.state] || ""}</span>
          </div>
          <button className="primary-btn" onClick={handleEnd}>End & Get My GD Evaluation</button>
        </div>
      )}

      {stage === "scoring" && (
        <div className="scoring-panel"><div className="spinner" /><p>Evaluating your group discussion…</p></div>
      )}
    </div>
  );
}

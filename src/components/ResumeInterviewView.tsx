/**
 * Resume Interview Mode View (continuous real-time).
 *
 * Flow:
 *  1. upload    — user uploads a resume (PDF/DOCX/TXT/image), backend parses it (OCR fallback)
 *  2. interview — hands-free loop: interviewer speaks (TTS) → mic auto-listens (VAD)
 *                 → you answer → next question. Manual "End Interview" button.
 *                 Auto-ends and scores after 5 minutes.
 *  3. scoring   — strict 0-100 report
 */

import { useState, useCallback, useRef, useEffect } from "react";
import {
  uploadResume,
  startResumeInterview,
  sendResumeInterviewMessage,
  endResumeInterview,
  ResumeInterviewStartResponse,
  StrictReportData,
} from "../api";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import type { SessionStartSource } from "../telemetry";
import { speak, stopSpeaking } from "../lib/speak";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

type Stage = "intro" | "upload" | "interview" | "scoring" | "report";

interface TranscriptEntry {
  role: "interviewer" | "candidate";
  text: string;
}

interface ResumeInterviewViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

const INTERVIEW_MAX_MS = 5 * 60 * 1000; // 5 minutes

export function ResumeInterviewView({ launchSource, onExit }: ResumeInterviewViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [session, setSession] = useState<ResumeInterviewStartResponse | null>(null);
  const [transcript, setTranscript] = useState<TranscriptEntry[]>([]);
  const [currentQuestion, setCurrentQuestion] = useState<string>("");
  const [timeLeft, setTimeLeft] = useState(INTERVIEW_MAX_MS / 1000);

  const [report, setReport] = useState<StrictReportData | null>(null);

  const sessionRef = useRef<ResumeInterviewStartResponse | null>(null);
  const endingRef = useRef(false);
  const transcriptEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [transcript, currentQuestion]);

  // ── Realtime voice loop ──
  const voice = useRealtimeVoice({
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s || endingRef.current) return { stop: true };
      try {
        const res = await sendResumeInterviewMessage(blob, s.session_id);
        // If STT heard nothing meaningful, don't treat it as an answer — just
        // keep listening (no phantom turn, no AI response to silence).
        if (!res.user_text || !res.user_text.trim()) {
          return {};
        }
        setTranscript((prev) => [...prev, { role: "candidate", text: res.user_text }]);
        if (res.response_text) {
          setCurrentQuestion(res.response_text);
          setTranscript((prev) => [...prev, { role: "interviewer", text: res.response_text }]);
          return { speak: res.response_text };
        }
        return {};
      } catch (err) {
        // Transient error (e.g. STT hiccup) — surface it and keep listening
        // rather than silently losing the turn.
        setError(err instanceof Error ? err.message : "Something went wrong — please continue.");
        return {};
      }
    },
    silenceThreshold: 1800, // a touch longer — interview answers have pauses
  });

  // ── Upload + start ──
  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const uploadData = await uploadResume(file);
      const s = await startResumeInterview(uploadData.artifact_id, launchSource);
      setSession(s);
      sessionRef.current = s;
      setCurrentQuestion(s.opening_message);
      setTranscript([{ role: "interviewer", text: s.opening_message }]);
      setStage("interview");
      // Speak the opening question, then start listening.
      speakThenListen(s.opening_message);
      startTimer();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  }

  // Speak the opening question (Deepgram + browser fallback), then start listening.
  const speakThenListen = useCallback(async (text: string) => {
    await speak(text);
    if (!endingRef.current) voice.start();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ── 5-minute timer ──
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const startTimer = useCallback(() => {
    const startedAt = Date.now();
    if (timerRef.current) clearInterval(timerRef.current);
    timerRef.current = setInterval(() => {
      const elapsed = Date.now() - startedAt;
      const remaining = Math.max(0, Math.ceil((INTERVIEW_MAX_MS - elapsed) / 1000));
      setTimeLeft(remaining);
      if (remaining <= 0) {
        // Stop the interval immediately so it can't fire handleEnd repeatedly.
        if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
        handleEnd();
      }
    }, 1000);
  }, []);

  const clearTimer = useCallback(() => {
    if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
  }, []);

  const handleEnd = useCallback(async () => {
    if (endingRef.current) return;
    endingRef.current = true;
    clearTimer();
    voice.stop();
    stopSpeaking();

    const s = sessionRef.current;
    if (!s) { onExit(); return; }
    setStage("scoring");
    setError(null);
    try {
      const r = await endResumeInterview(s.session_id);
      setReport(r);
      setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("interview");
      endingRef.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clearTimer, onExit]);

  useEffect(() => () => { clearTimer(); }, [clearTimer]);

  function fmtTime(s: number): string {
    const m = Math.floor(s / 60);
    const sec = s % 60;
    return `${m}:${sec.toString().padStart(2, "0")}`;
  }

  const statusLabel: Record<string, string> = {
    idle: "Ready",
    listening: "Listening...",
    recording: "Hearing you...",
    processing: "Thinking...",
    speaking: "Interviewer speaking...",
  };

  // ── Render ──

  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={onExit} />;
  }

  // Intro / "how it works" screen first.
  if (stage === "intro") {
    return (
      <ModeIntro
        content={MODE_INTROS["resume-interview"]}
        accent={MODE_ACCENTS["resume-interview"]}
        onExit={onExit}
        onStart={() => setStage("upload")}
      />
    );
  }

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Parichay — Resume interview</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>

      {error && <div className="error-bar">{error}</div>}

      {/* Upload */}
      {stage === "upload" && (
        <div className="upload-panel">
          <div className="upload-icon">📄</div>
          <p className="upload-title">Upload your resume</p>
          <p className="upload-hint">PDF, DOCX, TXT, or an image (PNG/JPG). Image-based resumes are read with OCR.</p>
          <label className="upload-btn">
            {uploading ? "Reading resume..." : "Choose File"}
            <input
              type="file"
              accept=".pdf,.docx,.txt,.png,.jpg,.jpeg,.webp,.bmp,.tiff"
              onChange={handleFileChange}
              disabled={uploading}
              hidden
            />
          </label>
        </div>
      )}

      {/* Interview (continuous) */}
      {stage === "interview" && session && (
        <div className="interview-panel">
          <div className="interview-meta">
            {session.candidate_name && <span>{session.candidate_name}</span>}
            <span className="target-role">{session.target_role}</span>
            <span className={`interview-timer ${timeLeft <= 30 ? "low" : ""}`}>⏱ {fmtTime(timeLeft)}</span>
          </div>

          <div className="interview-transcript">
            {transcript.map((entry, i) => (
              <div key={i} className={`transcript-entry ${entry.role}`}>
                <span className="role-label">
                  {entry.role === "interviewer" ? "Interviewer" : "You"}
                </span>
                <p>{entry.text}</p>
              </div>
            ))}
            <div ref={transcriptEndRef} />
          </div>

          {/* Live status orb (hands-free — no record button) */}
          <div className="live-indicator">
            <SessionActivityVisual
              mode="resume-interview"
              state={voice.state}
              audioLevel={voice.audioLevel}
              inactiveOpacity={0.55}
            />
            <span className="live-label">{statusLabel[voice.state] || ""}</span>
          </div>

          <button className="primary-btn" onClick={handleEnd}>
            End Interview & Get Score
          </button>
          <p className="gen-hint" style={{ textAlign: "center" }}>
            Hands-free — the interviewer asks, you just answer. Ends automatically after 5 minutes.
          </p>
        </div>
      )}

      {/* Scoring */}
      {stage === "scoring" && (
        <div className="scoring-panel">
          <div className="spinner" />
          <p>Evaluating your interview...</p>
        </div>
      )}
    </div>
  );
}

/**
 * Presentation Mode View.
 *
 * Flow:
 *  1. upload    — user uploads a PPT/PDF, backend parses slides
 *  2. setup     — user picks "Full deck" or a specific slide, sees the plan
 *  3. delivery  — user presents by voice (silent judge, no AI interruption)
 *  4. qa        — audience Q&A round
 *  5. report    — strict 0-100 scoring report
 */

import { useState, useRef, useEffect, useCallback } from "react";
import {
  uploadPresentation,
  startPresentation,
  sendPresentationDelivery,
  startPresentationQA,
  answerPresentationQA,
  finishPresentation,
  generateSlideScript,
  PresentationUploadResponse,
  PresentationStartResponse,
  SlideInfo,
  StrictReportData,
} from "../api";
import { useRealtimeVoice } from "../hooks/useRealtimeVoice";
import { speak, stopSpeaking } from "../lib/speak";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";

type Stage = "intro" | "choose" | "generate" | "upload" | "setup" | "delivery" | "qa" | "scoring" | "report";

interface PresentationViewProps {
  onExit: () => void;
}

export function PresentationView({ onExit }: PresentationViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [uploadData, setUploadData] = useState<PresentationUploadResponse | null>(null);
  const [selectedSlide, setSelectedSlide] = useState<number | "full">("full");
  const [session, setSession] = useState<PresentationStartResponse | null>(null);

  // Content generation state
  // Per-slide scripts stay faithful to the slide (no invented facts).
  const enrich = false;
  // Per-slide script help (slideIndex → { script, tips, loading })
  const [scriptHelp, setScriptHelp] = useState<Record<number, { script: string; tips: string[]; loading: boolean }>>({});

  const [deliveryWordCount, setDeliveryWordCount] = useState(0);
  const [deliveryChunks, setDeliveryChunks] = useState<string[]>([]);

  const [qaQuestion, setQaQuestion] = useState<string>("");
  const [qaIndex, setQaIndex] = useState(0);
  const [qaTotal, setQaTotal] = useState(0);

  const [report, setReport] = useState<StrictReportData | null>(null);

  // Refs so the realtime voice callbacks read fresh values.
  const sessionRef = useRef<PresentationStartResponse | null>(null);
  const qaTotalRef = useRef(0);
  const finishingRef = useRef(false);
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => { qaTotalRef.current = qaTotal; }, [qaTotal]);

  // Speak a line (Deepgram + browser fallback), then run a callback (start listening).
  const speakThenListen = useCallback(async (text: string, then: () => void) => {
    if (!text) { then(); return; }
    await speak(text);
    then();
  }, []);

  // ── Upload ──
  async function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setError(null);
    try {
      const data = await uploadPresentation(file);
      setUploadData(data);
      setStage("setup");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  }

  // ── Per-slide script help (from the uploaded slide's content) ──
  async function handleSlideHelp(slide: SlideInfo) {
    setScriptHelp((prev) => ({ ...prev, [slide.index]: { script: "", tips: [], loading: true } }));
    try {
      const res = await generateSlideScript(slide.title, slide.bullets, slide.text, enrich);
      setScriptHelp((prev) => ({
        ...prev,
        [slide.index]: { script: res.script, tips: res.delivery_tips, loading: false },
      }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate script");
      setScriptHelp((prev) => ({ ...prev, [slide.index]: { script: "", tips: [], loading: false } }));
    }
  }

  // ── Start ──
  async function handleStart() {
    if (!uploadData) return;
    setError(null);
    try {
      const mode = selectedSlide === "full" ? "full" : "slide";
      const slideIndex = selectedSlide === "full" ? undefined : selectedSlide;
      const s = await startPresentation(uploadData.artifact_id, mode, slideIndex);
      setSession(s);
      setStage("delivery");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    }
  }

  // ── Delivery: continuous VAD with a LONG silence threshold (monologue) ──
  const delivery = useRealtimeVoice({
    silenceThreshold: 3500, // long pause tolerance so you're not cut off mid-thought
    minRecordingTime: 1000,
    enableTTS: false, // silent judge — no AI speech during delivery
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s) return {};
      try {
        const res = await sendPresentationDelivery(blob, s.session_id);
        // Only record when STT actually heard speech — ignore silence/noise.
        if (res.user_text && res.user_text.trim()) {
          setDeliveryChunks((prev) => [...prev, res.user_text]);
          if (typeof res.delivery_word_count === "number") {
            setDeliveryWordCount(res.delivery_word_count);
          }
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to record delivery");
      }
      return {}; // keep listening
    },
  });

  // Start/stop the delivery mic when entering/leaving the delivery stage.
  useEffect(() => {
    if (stage === "delivery") {
      delivery.start();
      return () => delivery.stop();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stage]);

  // ── Q&A: continuous loop — AI asks (TTS) → auto-listen → answer → next ──
  const qa = useRealtimeVoice({
    silenceThreshold: 1800,
    onAudio: async (blob) => {
      const s = sessionRef.current;
      if (!s || finishingRef.current) return { stop: true };
      try {
        const res = await answerPresentationQA(blob, s.session_id);
        // If STT heard nothing, don't advance — keep listening on the same question.
        if (!res.user_text || !res.user_text.trim()) {
          return {};
        }
        if (res.qa_complete) {
          finishingRef.current = true;
          await handleFinish();
          return { stop: true };
        }
        setQaQuestion(res.question || "");
        setQaIndex(res.question_index || 0);
        setQaTotal(res.total_questions || qaTotalRef.current);
        return { speak: res.question || "" }; // ask next question aloud, then listen
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to submit answer");
        return {};
      }
    },
  });

  const handleBeginQA = useCallback(async () => {
    const s = sessionRef.current;
    if (!s) return;
    delivery.stop();
    setError(null);
    setStage("qa");
    try {
      const q = await startPresentationQA(s.session_id);
      setQaQuestion(q.question || "");
      setQaIndex(q.question_index || 0);
      setQaTotal(q.total_questions || 0);
      // Speak the first question, then start the VAD loop.
      speakThenListen(q.question || "", qa.start);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start Q&A");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleFinish() {
    const s = sessionRef.current;
    if (!s) return;
    qa.stop();
    stopSpeaking();
    setStage("scoring");
    setError(null);
    try {
      const r = await finishPresentation(s.session_id);
      setReport(r);
      setStage("report");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scoring failed");
      setStage("qa");
    }
  }

  // ── Render ──

  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={onExit} />;
  }

  // Intro / "how it works" screen first.
  if (stage === "intro") {
    return (
      <ModeIntro
        content={MODE_INTROS.presentation}
        accent={MODE_ACCENTS.presentation}
        onExit={onExit}
        onStart={() => setStage("upload")}
      />
    );
  }

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <h2>Presentation Practice</h2>
        <button className="end-btn" onClick={onExit}>Exit</button>
      </div>

      {error && <div className="error-bar">{error}</div>}

      {/* Upload */}
      {stage === "upload" && (
        <div className="upload-panel">
          <div className="upload-icon">📊</div>
          <p className="upload-title">Upload your presentation</p>
          <p className="upload-hint">Supports .pptx and .pdf</p>
          <label className="upload-btn">
            {uploading ? "Uploading..." : "Choose File"}
            <input
              type="file"
              accept=".pptx,.pdf"
              onChange={handleFileChange}
              disabled={uploading}
              hidden
            />
          </label>
        </div>
      )}

      {/* Setup: choose slide/full + show slides */}
      {stage === "setup" && uploadData && (
        <div className="setup-panel">
          <div className="setup-filebar">
            <span className="file-ico">📊</span>
            <span className="file-meta">
              <span className="file-name">{uploadData.filename}</span>
              <span className="file-sub">
                {uploadData.slide_count} slide{uploadData.slide_count === 1 ? "" : "s"} · pick what to present
              </span>
            </span>
          </div>

          <div className="scope-choice">
            <button
              className={`scope-btn ${selectedSlide === "full" ? "active" : ""}`}
              onClick={() => setSelectedSlide("full")}
            >
              Full Deck
            </button>
            <span className="scope-or">or pick one slide</span>
          </div>

          <p className="slide-list-hint">
            Tip: click "Get script for this slide" on any slide to see a suggested speaking script
            you can practice with.
          </p>

          <div className="slide-list">
            {uploadData.slides.map((slide: SlideInfo) => (
              <div
                key={slide.index}
                className={`slide-card ${selectedSlide === slide.index ? "active" : ""}`}
              >
                <div className="slide-card-main" onClick={() => setSelectedSlide(slide.index)}>
                  <span className="slide-num">Slide {slide.index}</span>
                  <span className="slide-title">{slide.title}</span>
                  {slide.bullets.length > 0 && (
                    <span className="slide-preview">{slide.bullets.slice(0, 2).join(" · ")}</span>
                  )}
                </div>

                <button
                  className="slide-help-btn"
                  onClick={() => handleSlideHelp(slide)}
                  disabled={scriptHelp[slide.index]?.loading}
                >
                  {scriptHelp[slide.index]?.loading
                    ? "Writing script..."
                    : scriptHelp[slide.index]?.script
                    ? "↻ Regenerate script"
                    : "📝 Get script for this slide"}
                </button>

                {scriptHelp[slide.index]?.script && (
                  <div className="slide-script">
                    <div className="slide-script-head">
                      <span className="slide-script-label">Suggested script to present this slide</span>
                      <button
                        className="slide-script-copy"
                        onClick={() => navigator.clipboard?.writeText(scriptHelp[slide.index].script)}
                      >
                        Copy
                      </button>
                    </div>
                    <p className="slide-script-text">{scriptHelp[slide.index].script}</p>
                    {scriptHelp[slide.index].tips.length > 0 && (
                      <ul className="slide-script-tips">
                        {scriptHelp[slide.index].tips.map((t, i) => (
                          <li key={i}>{t}</li>
                        ))}
                      </ul>
                    )}
                    <p className="slide-script-note">
                      This is a suggestion to practice with — present it in your own words if you prefer.
                    </p>
                  </div>
                )}
              </div>
            ))}
          </div>

          <button className="primary-btn" onClick={handleStart}>
            {selectedSlide === "full" ? "Present Full Deck" : `Present Slide ${selectedSlide}`}
          </button>
        </div>
      )}

      {/* Delivery */}
      {stage === "delivery" && session && (
        <div className="delivery-panel">
          {session.plan && (
            <div className="plan-card">
              <p className="plan-tip">{session.plan.opening_tip}</p>
              {session.plan.focus_points.length > 0 && (
                <ul className="plan-focus">
                  {session.plan.focus_points.map((p, i) => (
                    <li key={i}>{p}</li>
                  ))}
                </ul>
              )}
              <p className="plan-encourage">{session.plan.encouragement}</p>
            </div>
          )}

          <div className="delivery-status">
            <p className="delivery-hint">
              {delivery.state === "recording"
                ? "Presenting — the audience is listening quietly."
                : delivery.state === "processing"
                ? "Capturing..."
                : "Just start presenting — your mic is live. Pause when you're done."}
            </p>
            <p className="delivery-count">Words delivered: {deliveryWordCount}</p>
          </div>

          {/* Hands-free live orb (mic stays open, VAD captures segments) */}
          <div className="live-indicator">
            <div
              className="live-orb"
              style={{
                transform: `scale(${1 + delivery.audioLevel * 0.8})`,
                opacity: delivery.state === "recording" ? 1 : 0.55,
              }}
            >
              <div className="orb-inner" />
            </div>
            <span className="live-label">
              {delivery.state === "recording" && "Hearing you..."}
              {delivery.state === "listening" && "Listening..."}
              {delivery.state === "processing" && "Capturing..."}
              {delivery.state === "idle" && "Starting mic..."}
            </span>
          </div>

          <button
            className="primary-btn"
            onClick={handleBeginQA}
            disabled={deliveryChunks.length === 0}
          >
            Done Presenting — Start Q&A
          </button>
        </div>
      )}

      {/* Q&A */}
      {stage === "qa" && session && (
        <div className="qa-panel">
          <p className="qa-progress">
            Question {qaIndex + 1}
            {qaTotal ? ` of ${qaTotal}` : ""}
          </p>
          <div className="qa-question-card">
            <span className="qa-label">Audience asks:</span>
            <p>{qaQuestion || "..."}</p>
          </div>

          {/* Hands-free: question is spoken, then mic auto-listens for your answer */}
          <div className="live-indicator">
            <div
              className="live-orb"
              style={{
                transform: `scale(${1 + qa.audioLevel * 0.8})`,
                opacity: qa.state === "recording" ? 1 : 0.55,
              }}
            >
              <div className="orb-inner" />
            </div>
            <span className="live-label">
              {qa.state === "recording" && "Hearing you..."}
              {qa.state === "listening" && "Listening..."}
              {qa.state === "processing" && "Thinking..."}
              {qa.state === "speaking" && "Audience asking..."}
              {qa.state === "idle" && ""}
            </span>
          </div>

          <button className="secondary-btn" onClick={handleFinish}>
            Skip to Score
          </button>
        </div>
      )}

      {/* Scoring */}
      {stage === "scoring" && (
        <div className="scoring-panel">
          <div className="spinner" />
          <p>Scoring your presentation...</p>
        </div>
      )}
    </div>
  );
}

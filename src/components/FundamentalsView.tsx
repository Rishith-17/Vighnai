/**
 * Fundamentals Mode View.
 *
 * Free-speech practice focused on grammar, pronunciation, pace, and fluency.
 */

import { useEffect, useRef, useState } from "react";
import {
  abandonFundamentals,
  finishFundamentals,
  getFundamentalsState,
  sendFundamentalsSpeech,
  startFundamentals,
  type FundamentalsStartResponse,
  type PronunciationAssessment,
  type StrictReportData,
  ApiError,
} from "../api";
import { usePushToTalk } from "../hooks/usePushToTalk";
import type { SessionStartSource } from "../telemetry";
import { StrictReportView } from "./StrictReportView";
import { ModeIntro, MODE_INTROS, MODE_ACCENTS } from "./ModeIntro";
import { SessionActivityVisual } from "./SessionActivityVisual";

type Stage = "intro" | "speaking" | "scoring" | "report";

interface FundamentalsViewProps {
  launchSource: SessionStartSource;
  onExit: () => void;
}

interface CompletedSection {
  clientSectionId: string;
  text: string;
  pronunciation?: PronunciationAssessment;
  replayed: boolean;
}

const WORD_TARGET = 220;
const DURATION_TARGET_SECONDS = 120;
const RECOVERY_KEY = "fundamentals.active-session";

export function isTerminalFundamentalsRecoveryFailure(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

function formatDuration(seconds: number): string {
  const safeSeconds = Math.max(0, Math.round(seconds));
  return `${Math.floor(safeSeconds / 60)}:${String(safeSeconds % 60).padStart(2, "0")}`;
}

function percentOf(value: number, target: number): number {
  return Math.min(100, Math.round((Math.max(0, value) / target) * 100));
}

function assessmentLabel(status?: PronunciationAssessment["status"]): string {
  if (status === "available") return "Pronunciation assessed";
  if (status === "partial") return "Partially assessed";
  return "Pronunciation unavailable";
}

export function FundamentalsView({ launchSource, onExit }: FundamentalsViewProps) {
  const [stage, setStage] = useState<Stage>("intro");
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const [session, setSession] = useState<FundamentalsStartResponse | null>(null);
  const [sections, setSections] = useState<CompletedSection[]>([]);
  const [latestSectionId, setLatestSectionId] = useState<string | null>(null);
  const [lastAttemptWasUnclear, setLastAttemptWasUnclear] = useState(false);
  const [wordCount, setWordCount] = useState(0);
  const [durationSeconds, setDurationSeconds] = useState(0);
  const [wpm, setWpm] = useState(0);
  const [paceVerdict, setPaceVerdict] = useState("");
  const [fillerCount, setFillerCount] = useState(0);

  const [report, setReport] = useState<StrictReportData | null>(null);
  const finalizingRef = useRef(false);

  useEffect(() => {
    const storedSessionId = sessionStorage.getItem(RECOVERY_KEY);
    if (!storedSessionId) return;
    let cancelled = false;
    void getFundamentalsState(storedSessionId).then((state) => {
      if (cancelled) return;
      if (state.status === "abandoned") {
        sessionStorage.removeItem(RECOVERY_KEY);
        return;
      }
      setSession({ session_id: state.session_id, prompt: state.prompt, instruction: "Continue your saved Fundamentals response." });
      setSections(state.transcript.map((entry, index) => ({
        clientSectionId: entry.client_section_id ?? `recovered-${index}`,
        text: entry.text,
        replayed: false,
      })));
      setWordCount(state.metrics.word_count ?? 0);
      setDurationSeconds(state.metrics.duration_seconds ?? 0);
      setWpm(state.metrics.words_per_minute ?? 0);
      setPaceVerdict(state.metrics.pace_verdict ?? "");
      setFillerCount(state.metrics.filler_count ?? 0);
      if (state.status === "completed" && state.report) {
        setReport(state.report);
        setStage("report");
        sessionStorage.removeItem(RECOVERY_KEY);
      } else {
        setStage("speaking");
      }
    }).catch((recoveryError) => {
      if (!cancelled && isTerminalFundamentalsRecoveryFailure(recoveryError)) {
        sessionStorage.removeItem(RECOVERY_KEY);
      }
    });
    return () => { cancelled = true; };
  }, []);

  async function handleExit() {
    const activeSession = session;
    if (activeSession && stage !== "report") {
      try {
        await abandonFundamentals(activeSession.session_id);
        sessionStorage.removeItem(RECOVERY_KEY);
      } catch {
        // Preserve the pointer so a failed abandon remains recoverable after navigation.
      }
    } else {
      sessionStorage.removeItem(RECOVERY_KEY);
    }
    onExit();
  }

  const latestSection = sections.find((section) => section.clientSectionId === latestSectionId);
  const latestSectionNumber = latestSection
    ? sections.findIndex((section) => section.clientSectionId === latestSection.clientSectionId) + 1
    : 0;
  const reportReady = wordCount >= WORD_TARGET || durationSeconds >= DURATION_TARGET_SECONDS;
  const wordProgress = percentOf(wordCount, WORD_TARGET);
  const timeProgress = percentOf(durationSeconds, DURATION_TARGET_SECONDS);
  const remainingWords = Math.max(0, WORD_TARGET - wordCount);
  const remainingSeconds = Math.max(0, DURATION_TARGET_SECONDS - durationSeconds);

  async function handleStart() {
    setStarting(true);
    setError(null);
    try {
      const nextSession = await startFundamentals(launchSource);
      sessionStorage.setItem(RECOVERY_KEY, String(nextSession.session_id));
      setSession(nextSession);
      setSections([]);
      setLatestSectionId(null);
      setLastAttemptWasUnclear(false);
      setWordCount(0);
      setDurationSeconds(0);
      setWpm(0);
      setPaceVerdict("");
      setFillerCount(0);
      setStage("speaking");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to start");
    } finally {
      setStarting(false);
    }
  }

  const recorder = usePushToTalk({
    onComplete: async (blob) => {
      if (!session) return;
      setError(null);
      try {
        const res = await sendFundamentalsSpeech(blob, session.session_id);
        if (res.recorded && res.user_text && res.client_section_id) {
          const completedSection: CompletedSection = {
            clientSectionId: res.client_section_id,
            text: res.user_text,
            pronunciation: res.pronunciation,
            replayed: Boolean(res.replayed),
          };
          setSections((previous) => {
            const index = previous.findIndex(
              (section) => section.clientSectionId === completedSection.clientSectionId,
            );
            if (index === -1) return [...previous, completedSection];
            return previous.map((section, sectionIndex) => (
              sectionIndex === index ? completedSection : section
            ));
          });
          setLatestSectionId(res.client_section_id);
          setLastAttemptWasUnclear(false);
        } else {
          setLatestSectionId(null);
          setLastAttemptWasUnclear(true);
          setError("Didn't catch that clearly — please speak a bit longer.");
        }
        // These are durable session totals, not latest-section-only metrics.
        setWordCount(res.word_count);
        setDurationSeconds(res.duration_seconds);
        setWpm(res.words_per_minute);
        setPaceVerdict(res.pace_verdict);
        setFillerCount(res.filler_count);
      } catch (err) {
        const uploadError = err instanceof Error ? err : new Error("Failed to record");
        setError(uploadError.message);
        throw uploadError;
      }
    },
  });

  async function handleFinish() {
    if (!session || finalizingRef.current) return;
    finalizingRef.current = true;
    setStage("scoring");
    setError(null);
    try {
      // stop() also waits for a section that is already uploading. The report
      // endpoint therefore cannot run until the final recording is committed.
      await recorder.stop();
      const nextReport = await finishFundamentals(session.session_id);
      sessionStorage.removeItem(RECOVERY_KEY);
      setReport(nextReport);
      setStage("report");
    } catch (err) {
      const message = err instanceof Error ? err.message : "Scoring failed";
      // onComplete already reports upload failures; preserve that single error
      // instead of replacing it with generic finalization noise.
      setError((current) => current ?? message);
      setStage("speaking");
    } finally {
      finalizingRef.current = false;
    }
  }

  if (stage === "report" && report) {
    return <StrictReportView report={report} onDone={() => { void handleExit(); }} />;
  }

  if (stage === "intro") {
    return (
      <ModeIntro
        content={MODE_INTROS.fundamentals}
        accent={MODE_ACCENTS.fundamentals}
        onExit={() => { void handleExit(); }}
        starting={starting}
        onStart={handleStart}
      />
    );
  }

  return (
    <div className="doc-mode-view">
      <div className="doc-mode-header">
        <div>
          <h2>Aadhar — Speaking fundamentals</h2>
          <p className="aadhar-header-note">Practice in natural sections. Your report combines your full response.</p>
        </div>
        <button className="end-btn" onClick={() => { void handleExit(); }}>Exit</button>
      </div>

      {(error || recorder.error) && <div className="error-bar">{error || recorder.error}</div>}

      {stage === "speaking" && session && (
        <div className="delivery-panel aadhar-delivery-panel">
          <div className="qa-question-card">
            <span className="qa-label">Talk about</span>
            <p>{session.prompt}</p>
          </div>

          <section className={`aadhar-progress-card${reportReady ? " aadhar-progress-card--ready" : ""}`} aria-label="Assessment progress">
            <div className="aadhar-progress-heading">
              <div>
                <span className="aadhar-eyebrow">Speaking assessment</span>
                <h3>{reportReady ? "Report ready" : "Build your speaking sample"}</h3>
              </div>
              <span className={`aadhar-readiness-badge${reportReady ? " aadhar-readiness-badge--ready" : ""}`}>
                {recorder.status === "recording" ? `Recording section ${sections.length + 1}` : `${sections.length} section${sections.length === 1 ? "" : "s"} saved`}
              </span>
            </div>

            <div className="aadhar-target-grid">
              <div className="aadhar-target">
                <div className="aadhar-target-copy">
                  <span>Words</span>
                  <strong>{wordCount} <small>/ {WORD_TARGET}</small></strong>
                </div>
                <div className="aadhar-progress-track" role="progressbar" aria-label="Words toward report target" aria-valuenow={Math.min(wordCount, WORD_TARGET)} aria-valuemin={0} aria-valuemax={WORD_TARGET}>
                  <span style={{ width: `${wordProgress}%` }} />
                </div>
              </div>
              <div className="aadhar-target">
                <div className="aadhar-target-copy">
                  <span>Speaking time</span>
                  <strong>{formatDuration(durationSeconds)} <small>/ 2:00</small></strong>
                </div>
                <div className="aadhar-progress-track" role="progressbar" aria-label="Speaking time toward report target" aria-valuenow={Math.min(durationSeconds, DURATION_TARGET_SECONDS)} aria-valuemin={0} aria-valuemax={DURATION_TARGET_SECONDS}>
                  <span style={{ width: `${timeProgress}%` }} />
                </div>
              </div>
            </div>

            <p className="aadhar-progress-message">
              {reportReady
                ? "You reached the evidence target. You can continue practicing or finish for your report."
                : `Finish unlocks at ${WORD_TARGET} words or 2:00 of speaking — ${remainingWords} words or ${formatDuration(remainingSeconds)} more.`}
            </p>
          </section>

          <div className="live-metrics" aria-label="Session totals">
            <div className="metric-chip">
              <span className="metric-value">{wordCount}</span>
              <span className="metric-label">session words</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{Math.round(wpm)}</span>
              <span className="metric-label">wpm {paceVerdict && `(${paceVerdict})`}</span>
            </div>
            <div className="metric-chip">
              <span className="metric-value">{fillerCount}</span>
              <span className="metric-label">session fillers</span>
            </div>
          </div>

          <div className="mic-controls">
            {recorder.status === "recording" ? (
              <button
                className="mic-btn recording"
                onClick={() => { void recorder.stop(); }}
              >
                <SessionActivityVisual
                  mode="fundamentals"
                  state="recording"
                  audioLevel={recorder.audioLevel}
                  presentation="button"
                  inactiveOpacity={1}
                />
                Stop & assess section
              </button>
            ) : (
              <button
                className="mic-btn"
                onClick={() => recorder.start()}
                disabled={recorder.status === "processing"}
              >
                {recorder.status === "processing" ? "Assessing your section..." : "Record a section"}
              </button>
            )}
          </div>

          {latestSection && (
            <section className="aadhar-section-feedback" aria-live="polite">
              <div className="aadhar-section-feedback-heading">
                <div>
                  <span className="aadhar-eyebrow">Latest recording</span>
                  <h3>Section {latestSectionNumber}</h3>
                </div>
                <span className={`aadhar-assessment-status aadhar-assessment-status--${latestSection.pronunciation?.status ?? "unavailable"}`}>
                  {assessmentLabel(latestSection.pronunciation?.status)}
                </span>
              </div>

              {latestSection.pronunciation?.status === "available" || latestSection.pronunciation?.status === "partial" ? (
                <>
                  <div className="aadhar-pronunciation-summary">
                    <div><span>Pronunciation</span><strong>{Math.round(latestSection.pronunciation.pronunciation_score ?? latestSection.pronunciation.accuracy_score ?? 0)}</strong></div>
                    <div><span>Azure-assessed</span><strong>{latestSection.pronunciation.assessed_word_count} words</strong></div>
                    <div><span>Prosody</span><strong>{latestSection.pronunciation.prosody_score == null ? "—" : Math.round(latestSection.pronunciation.prosody_score)}</strong></div>
                  </div>
                  {latestSection.pronunciation.difficult_words.length > 0 && (
                    <p className="aadhar-difficult-words"><strong>Practice next:</strong> {latestSection.pronunciation.difficult_words.slice(0, 4).map((word) => word.word).join(", ")}</p>
                  )}
                  {latestSection.pronunciation.status === "partial" && <p className="aadhar-section-note">Some pronunciation evidence was unavailable for this section. Your report will use the evidence that was measured.</p>}
                </>
              ) : (
                <p className="aadhar-section-note">Pronunciation evidence was unavailable for this recording. This is not counted as a low pronunciation score; your transcript and communication report can still continue.</p>
              )}
              {latestSection.replayed && <p className="aadhar-section-note">This section was safely replayed from a previous upload; it was not assessed twice.</p>}
            </section>
          )}

          {lastAttemptWasUnclear && (
            <div className="aadhar-unclear-section" role="status">
              <strong>No clear section saved yet.</strong> Try speaking for a few more seconds before stopping.
            </div>
          )}

          {sections.length > 0 && (
            <div className="interview-transcript aadhar-transcript">
              {sections.map((section, index) => (
                <div key={section.clientSectionId} className="transcript-entry candidate">
                  <span className="role-label">Your section {index + 1}</span>
                  <p>{section.text}</p>
                </div>
              ))}
            </div>
          )}

          <div className="aadhar-finish-action">
            <p>{reportReady ? "Your evidence target is met. The report will include communication coaching and Azure pronunciation evidence when available." : "You can try finishing at any time; the server will protect the report until enough speaking evidence is captured."}</p>
            <button
              className="primary-btn"
              onClick={handleFinish}
              disabled={recorder.status === "processing" || (sections.length === 0 && recorder.status !== "recording")}
            >
              {reportReady ? "Finish & Get My Report" : "Check My Report Readiness"}
            </button>
          </div>
        </div>
      )}

      {stage === "scoring" && (
        <div className="scoring-panel">
          <div className="spinner" />
          <p>Building your communication report and organizing pronunciation evidence...</p>
        </div>
      )}
    </div>
  );
}

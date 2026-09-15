import { useEffect, useRef, useState } from "react";
import {
  abandonHonsla,
  enterHonslaPractice,
  finishHonsla,
  generateHonslaScript,
  getHonslaLanguages,
  getHonslaState,
  returnHonslaToReview,
  saveHonslaScript,
  sendHonslaRecording,
  startHonsla,
  uploadHonslaScript,
  type HonslaGuest,
  type HonslaLanguage,
  type HonslaPracticePath,
  type HonslaReport,
  type HonslaSessionId,
  type HonslaSpeakerAssignment,
  type HonslaStageFormat,
  type HonslaState,
} from "../api";
import { usePushToTalk } from "../hooks/usePushToTalk";
import type { SessionStartSource } from "../telemetry";
import { SessionActivityVisual } from "./SessionActivityVisual";

interface Props {
  launchSource: SessionStartSource;
  onExit: () => void;
}

type Stage = "setup" | "review" | "practice" | "report";

const ACTIVE_SESSION_KEY = "honsla-active-session";
const DEFAULT_SCRIPT_BYTE_LIMIT = 16_000;

function scriptBytes(value: string): number {
  return new TextEncoder().encode(value).byteLength;
}
const STAGE_FORMATS: { value: HonslaStageFormat; label: string }[] = [
  { value: "anchoring", label: "Anchoring" },
  { value: "event_hosting", label: "Event hosting" },
  { value: "speech", label: "Speech" },
  { value: "presentation", label: "Presentation" },
];
const PATHS: { value: HonslaPracticePath; label: string; description: string }[] = [
  { value: "own_script", label: "Practice my script", description: "Paste or upload a script you already have." },
  { value: "direct_speaking", label: "Speak directly", description: "Rehearse an impromptu welcome, introduction, or speech." },
  { value: "generate_script", label: "Generate my script", description: "Add event details and create a custom rehearsal script." },
];

function prettyScore(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${Math.round(value)}/100` : "Not assessed";
}

/** IDs are replay keys, not credentials. Fall back on HTTP LAN previews where
 * mobile browsers may hide or reject crypto.randomUUID outside a secure context. */
function createHonslaClientId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch {
    // Some Android WebViews expose randomUUID on HTTP but reject its invocation.
  }
  return `honsla-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 14)}`;
}

export function HonslaRehearsalView({ launchSource, onExit }: Props) {
  const [stage, setStage] = useState<Stage>("setup");
  const [languages, setLanguages] = useState<HonslaLanguage[]>([]);
  const [format, setFormat] = useState<HonslaStageFormat>("anchoring");
  const [language, setLanguage] = useState("english");
  const [path, setPath] = useState<HonslaPracticePath>("own_script");
  const [sessionId, setSessionId] = useState<HonslaSessionId | null>(null);
  const [scriptByteLimit, setScriptByteLimit] = useState(DEFAULT_SCRIPT_BYTE_LIMIT);
  const [state, setState] = useState<HonslaState | null>(null);
  const [script, setScript] = useState("");
  const [eventTitle, setEventTitle] = useState("");
  const [audience, setAudience] = useState("");
  const [occasion, setOccasion] = useState("");
  const [tone, setTone] = useState("warm and confident");
  const [duration, setDuration] = useState(3);
  const [requiredDetails, setRequiredDetails] = useState("");
  const [guests, setGuests] = useState<HonslaGuest[]>([]);
  const [speakerAssignments, setSpeakerAssignments] = useState<HonslaSpeakerAssignment[]>([]);
  const [deliveryTips, setDeliveryTips] = useState<string[]>([]);
  const [report, setReport] = useState<HonslaReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generatedOperationRef = useRef(createHonslaClientId());
  const saveOperationRef = useRef<string | null>(null);
  const uploadOperationRef = useRef<{ signature: string; id: string } | null>(null);
  const enterOperationRef = useRef<string | null>(null);
  const reviewOperationRef = useRef<string | null>(null);

  function updateScript(value: string) {
    if (scriptBytes(value) > scriptByteLimit) {
      setError(`Script exceeds the ${scriptByteLimit.toLocaleString()}-byte UTF-8 limit.`);
      return;
    }
    setError(null);
    if (value !== script) {
      saveOperationRef.current = null;
      enterOperationRef.current = null;
    }
    setScript(value);
  }

  function applyRecoveredState(recovered: HonslaState) {
    setState(recovered);
    setSessionId(recovered.session_id);
    setFormat(recovered.stage_format);
    setLanguage(recovered.selected_language);
    setPath(recovered.practice_path);
    setScript(recovered.own_script || recovered.generated_script || "");
    if (recovered.max_script_bytes) setScriptByteLimit(recovered.max_script_bytes);
    const brief = recovered.event_brief;
    if (brief) {
      setEventTitle(brief.event_title || "");
      setAudience(brief.audience || "");
      setOccasion(brief.occasion || "");
      setTone(brief.tone || "warm and confident");
      setDuration(brief.desired_duration_minutes || 3);
      setRequiredDetails(brief.required_details || "");
      setGuests(brief.guests || []);
      setSpeakerAssignments(brief.speaker_assignments || []);
    }
    if (recovered.report) {
      setReport(recovered.report);
      setStage("report");
    } else if (recovered.practice_path === "generate_script" && recovered.rehearsal_phase === "script_review") {
      setStage("review");
    } else {
      setStage("practice");
    }
  }

  async function loadState(id: HonslaSessionId) {
    applyRecoveredState(await getHonslaState(id));
  }

  useEffect(() => {
    void (async () => {
      try {
        const catalog = await getHonslaLanguages();
        setLanguages(catalog);
        if (catalog.length > 0 && !catalog.some((item) => item.id === language)) setLanguage(catalog[0].id);
        const saved = sessionStorage.getItem(ACTIVE_SESSION_KEY)?.trim();
        if (saved && /^[A-Za-z0-9._:-]{1,200}$/.test(saved)) await loadState(saved);
      } catch {
        // Setup remains usable; the server will surface a concrete error at Start.
      }
    })();
    // The initial recovery must happen exactly once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function refreshState(id = sessionId) {
    if (!id) return;
    const recovered = await getHonslaState(id);
    setState(recovered);
    setScript(recovered.own_script || recovered.generated_script || "");
  }

  async function createSession() {
    setBusy(true);
    setError(null);
    try {
      const started = await startHonsla({ stage_format: format, selected_language: language, practice_path: path }, launchSource);
      setSessionId(started.session_id);
      setScriptByteLimit(started.max_script_bytes || DEFAULT_SCRIPT_BYTE_LIMIT);
      sessionStorage.setItem(ACTIVE_SESSION_KEY, String(started.session_id));
      setState(null);
      setScript("");
      setDeliveryTips([]);
      setStage(started.rehearsal_phase === "script_review" ? "review" : "practice");
      if (path === "generate_script") await generateScript(started.session_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to start Honsla");
    } finally {
      setBusy(false);
    }
  }

  async function saveScript() {
    if (!sessionId || !script.trim()) return;
    if (scriptBytes(script.trim()) > scriptByteLimit) {
      setError(`Script exceeds the ${scriptByteLimit.toLocaleString()}-byte UTF-8 limit.`);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const operationId = saveOperationRef.current || createHonslaClientId();
      saveOperationRef.current = operationId;
      const saved = await saveHonslaScript(sessionId, script, operationId);
      saveOperationRef.current = null;
      setScript(saved.script);
      await refreshState(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to save your script");
    } finally {
      setBusy(false);
    }
  }

  async function uploadScript(file: File | undefined) {
    if (!sessionId || !file) return;
    setBusy(true);
    setError(null);
    try {
      if (file.size > 3 * 1024 * 1024) throw new Error("Script file exceeds the 3 MiB upload limit.");
      const signature = `${file.name}:${file.size}:${file.lastModified}`;
      if (!uploadOperationRef.current || uploadOperationRef.current.signature !== signature) {
        uploadOperationRef.current = { signature, id: createHonslaClientId() };
      }
      const saved = await uploadHonslaScript(sessionId, file, uploadOperationRef.current.id);
      uploadOperationRef.current = null;
      setScript(saved.script);
      await refreshState(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to upload your script");
    } finally {
      setBusy(false);
    }
  }

  async function generateScript(id = sessionId, operationId = generatedOperationRef.current) {
    if (!id) return;
    if (!eventTitle.trim()) {
      setError("Add an event title before generating your script.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const generated = await generateHonslaScript(id, {
        client_operation_id: operationId,
        event_title: eventTitle,
        audience,
        occasion,
        desired_duration_minutes: duration,
        tone,
        required_details: requiredDetails,
        guests,
        speaker_assignments: speakerAssignments,
      });
      setScript(generated.generated_script);
      setDeliveryTips(generated.delivery_tips);
      await refreshState(id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to generate a script right now");
    } finally {
      setBusy(false);
    }
  }

  async function regenerateScript() {
    generatedOperationRef.current = createHonslaClientId();
    await generateScript(sessionId, generatedOperationRef.current);
  }

  async function enterPracticeWorkspace() {
    if (!sessionId || !script.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const saveId = saveOperationRef.current || createHonslaClientId();
      const enterId = enterOperationRef.current || createHonslaClientId();
      saveOperationRef.current = saveId;
      enterOperationRef.current = enterId;
      const saved = await saveHonslaScript(sessionId, script, saveId);
      setScript(saved.script);
      const nextState = await enterHonslaPractice(sessionId, enterId);
      saveOperationRef.current = null;
      enterOperationRef.current = null;
      setState(nextState);
      setScript(nextState.generated_script || saved.script);
      setStage("practice");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to open the rehearsal workspace");
    } finally {
      setBusy(false);
    }
  }

  const recorder = usePushToTalk({
    onComplete: async (blob) => {
      if (!sessionId) return;
      setError(null);
      const section = await sendHonslaRecording(blob, sessionId, createHonslaClientId());
      if (!section.recorded) setError("We could not detect clear speech. Please try a longer take.");
      await refreshState(sessionId);
    },
    minDurationMs: 900,
  });

  async function finish() {
    if (!sessionId || busy) return;
    setBusy(true);
    setError(null);
    try {
      await recorder.stop();
      const nextReport = await finishHonsla(sessionId);
      setReport(nextReport);
      setStage("report");
      sessionStorage.removeItem(ACTIVE_SESSION_KEY);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to build your report");
    } finally {
      setBusy(false);
    }
  }

  async function backToScriptReview() {
    if (!sessionId) return;
    setBusy(true);
    setError(null);
    try {
      const operationId = reviewOperationRef.current || createHonslaClientId();
      reviewOperationRef.current = operationId;
      const nextState = await returnHonslaToReview(sessionId, operationId);
      reviewOperationRef.current = null;
      setState(nextState);
      setScript(nextState.generated_script || "");
      setStage("review");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to return to script review");
    } finally {
      setBusy(false);
    }
  }

  async function startNewRehearsal() {
    if (sessionId && stage !== "report") {
      try {
        await abandonHonsla(sessionId);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Unable to abandon this rehearsal. Retry before starting another.");
        return;
      }
    }
    sessionStorage.removeItem(ACTIVE_SESSION_KEY);
    setSessionId(null);
    setState(null);
    setScript("");
    setDeliveryTips([]);
    setReport(null);
    setError(null);
    setStage("setup");
  }

  async function exit() {
    if (sessionId && stage !== "report") {
      try {
        await abandonHonsla(sessionId);
        sessionStorage.removeItem(ACTIVE_SESSION_KEY);
      } catch {
        // Preserve recovery state if abandonment could not be confirmed.
      }
    } else if (stage === "report") {
      sessionStorage.removeItem(ACTIVE_SESSION_KEY);
    }
    onExit();
  }

  if (stage === "report" && report) {
    return <HonslaReportView report={report} onDone={exit} />;
  }

  if (stage === "setup") {
    return (
      <main className="honsla-view">
        <header className="honsla-header"><button onClick={onExit}>← Back</button><span>Honsla</span><small>Stage-performance rehearsal</small></header>
        <section className="honsla-setup-card">
          <p className="honsla-eyebrow">Voice-only rehearsal</p>
          <h1>Practise for the room before you enter it.</h1>
          <p>Build a tailored stage script, review it, then open a focused workspace to practise with the script beside your recording controls.</p>
          {error && <div className="error-bar" role="alert">{error}</div>}
          <div className="honsla-form-grid">
            <label>Performance type<select value={format} onChange={(event) => setFormat(event.target.value as HonslaStageFormat)}>{STAGE_FORMATS.map((item) => <option value={item.value} key={item.value}>{item.label}</option>)}</select></label>
            <label>Rehearsal language<select value={language} onChange={(event) => setLanguage(event.target.value)}>{(languages.length ? languages : [{ id: "english", display_name: "English" }]).map((item) => <option value={item.id} key={item.id}>{item.display_name}</option>)}</select></label>
          </div>
          <div className="honsla-path-grid">{PATHS.map((item) => <button type="button" key={item.value} className={path === item.value ? "selected" : ""} onClick={() => setPath(item.value)}><strong>{item.label}</strong><span>{item.description}</span></button>)}</div>
          {path === "generate_script" && <EventBriefFields {...{ eventTitle, setEventTitle, audience, setAudience, occasion, setOccasion, tone, setTone, duration, setDuration, requiredDetails, setRequiredDetails, guests, setGuests, speakerAssignments, setSpeakerAssignments }} />}
          <button className="primary-btn" disabled={busy || (path === "generate_script" && !eventTitle.trim())} onClick={() => void createSession()}>{busy ? "Preparing script…" : path === "generate_script" ? "Generate script" : "Start rehearsal"}</button>
        </section>
      </main>
    );
  }

  if (stage === "review") {
    return (
      <main className="honsla-view">
        <header className="honsla-header"><button onClick={startNewRehearsal}>← New rehearsal</button><span>Honsla script review</span><small>Step 1 of 2 · customise before you rehearse</small></header>
        {(error || recorder.error) && <div className="error-bar" role="alert">{error || recorder.error}</div>}
        <section className="honsla-review-card">
          <p className="honsla-eyebrow">Your custom rehearsal script</p>
          <h1>Review, edit, then practise.</h1>
          <p>Edit wording, names, hand-offs, or any line before recording. The script is saved and becomes the version Honsla uses for your later feedback.</p>
          <textarea value={script} onChange={(event) => updateScript(event.target.value)} placeholder="Your generated script appears here." />
          <div className="honsla-review-actions">
            <button onClick={() => void saveScript()} disabled={busy || !script.trim()}>Save changes</button>
            <button onClick={() => void regenerateScript()} disabled={busy}>Regenerate from event details</button>
            <button className="primary-btn" onClick={() => void enterPracticeWorkspace()} disabled={busy || !script.trim()}>{busy ? "Opening rehearsal…" : "Open script & recording"}</button>
          </div>
          {deliveryTips.length > 0 && <ul className="honsla-tips">{deliveryTips.map((tip) => <li key={tip}>{tip}</li>)}</ul>}
        </section>
      </main>
    );
  }

  const canRecord = path !== "own_script" || Boolean(script.trim());
  return (
    <main className="honsla-view">
      <header className="honsla-header">{path === "generate_script" ? <button disabled={busy || recorder.status === "recording"} onClick={() => void backToScriptReview()}>← Back to script review</button> : <button onClick={startNewRehearsal}>← New rehearsal</button>}<span>Honsla rehearsal</span><small>{STAGE_FORMATS.find((item) => item.value === format)?.label} · {languages.find((item) => item.id === language)?.display_name || language} · Voice studio</small></header>
      {(error || recorder.error) && <div className="error-bar" role="alert">{error || recorder.error}</div>}
      <section className="honsla-practice-layout">
        <aside className="honsla-script-panel">
          <h2>{path === "direct_speaking" ? "Your speaking brief" : "Your rehearsal script"}</h2>
          {path === "direct_speaking" ? <p>Speak naturally for your chosen format. Use a clear opening, a focused main message, one smooth transition, and an intentional close.</p> : <>
            {path === "generate_script" && <p className="honsla-workspace-note">This is your saved script. Keep it visible while you record; return to script review for any edits.</p>}
            <textarea value={script} onChange={(event) => updateScript(event.target.value)} readOnly={path === "generate_script"} placeholder={path === "generate_script" ? "Your generated script appears here." : "Paste your script here…"} />
            {path === "own_script" && <div className="honsla-script-actions"><button onClick={() => void saveScript()} disabled={busy || !script.trim()}>Save script</button><label className="honsla-upload">Upload file<input type="file" accept=".txt,.md,.pdf,.docx" onChange={(event) => void uploadScript(event.target.files?.[0])} /></label></div>}
          </>}
        </aside>
        <section className="honsla-record-panel">
          <p className="honsla-eyebrow">Full performance take</p>
          <h2>{recorder.status === "recording" ? "You are live — keep going." : "Record without interruption."}</h2>
          <p>Honsla listens only after you finish. Your transcript, pace, pauses, fillers, and language-matched coaching appear in the final report.</p>
          <button className={`honsla-record-button ${recorder.status === "recording" ? "recording" : ""}`} disabled={busy || recorder.status === "processing" || !canRecord} onClick={() => recorder.status === "recording" ? void recorder.stop() : void recorder.start()}>
            <SessionActivityVisual mode="confidence" state={recorder.status === "recording" ? "recording" : "idle"} audioLevel={recorder.audioLevel} presentation="button" inactiveOpacity={1} />
            {recorder.status === "recording" ? "Stop & save take" : recorder.status === "processing" ? "Saving take…" : "Start recording"}
          </button>
          {!canRecord && <p className="honsla-hint">Save or upload your script before recording.</p>}
          <div className="honsla-metrics"><span>{state?.metrics.word_count || 0} words</span><span>{Math.round(state?.metrics.words_per_minute || 0)} words/min</span><span>{state?.metrics.filler_count || 0} fillers</span></div>
          <button className="primary-btn" disabled={busy || recorder.status === "processing" || !(state?.sections.length)} onClick={() => void finish()}>{busy ? "Building your report…" : "Finish & get report"}</button>
        </section>
      </section>
      {state?.sections.length ? <section className="honsla-transcript"><h2>Saved takes</h2>{state.sections.map((section, index) => <article key={section.client_section_id}><strong>Take {index + 1}</strong><p>{section.transcript || "No clear speech detected."}</p></article>)}</section> : null}
    </main>
  );
}

function EventBriefFields(props: { eventTitle: string; setEventTitle: (value: string) => void; audience: string; setAudience: (value: string) => void; occasion: string; setOccasion: (value: string) => void; tone: string; setTone: (value: string) => void; duration: number; setDuration: (value: number) => void; requiredDetails: string; setRequiredDetails: (value: string) => void; guests: HonslaGuest[]; setGuests: (value: HonslaGuest[]) => void; speakerAssignments: HonslaSpeakerAssignment[]; setSpeakerAssignments: (value: HonslaSpeakerAssignment[]) => void }) {
  const updateGuest = (index: number, field: keyof HonslaGuest, value: string) => props.setGuests(props.guests.map((guest, guestIndex) => guestIndex === index ? { ...guest, [field]: value } : guest));
  const updateSpeaker = (index: number, field: keyof HonslaSpeakerAssignment, value: string) => props.setSpeakerAssignments(props.speakerAssignments.map((speaker, speakerIndex) => speakerIndex === index ? { ...speaker, [field]: value } : speaker));
  return <div className="honsla-brief-grid">
    <label>Event title<input value={props.eventTitle} onChange={(event) => props.setEventTitle(event.target.value)} placeholder="College cultural fest opening" /></label>
    <label>Audience<input value={props.audience} onChange={(event) => props.setAudience(event.target.value)} placeholder="Students, guests, and faculty" /></label>
    <label>Occasion<input value={props.occasion} onChange={(event) => props.setOccasion(event.target.value)} placeholder="Annual function" /></label>
    <label>Tone<input value={props.tone} onChange={(event) => props.setTone(event.target.value)} /></label>
    <label>Minutes<input type="number" min={1} max={30} value={props.duration} onChange={(event) => props.setDuration(Number(event.target.value) || 1)} /></label>
    <label>Custom instructions<textarea value={props.requiredDetails} onChange={(event) => props.setRequiredDetails(event.target.value)} placeholder="Agenda, exact announcements, key messages, or lines to avoid…" /></label>
    <section className="honsla-detail-section">
      <div className="honsla-detail-heading"><div><h3>Named guests</h3><p>Add names, titles, and any exact introduction details.</p></div><button type="button" onClick={() => props.setGuests([...props.guests, { name: "", title_or_honorific: "", introduction_note: "" }])}>+ Add guest</button></div>
      {props.guests.map((guest, index) => <div className="honsla-detail-row" key={`guest-${index}`}><label>Name<input value={guest.name} onChange={(event) => updateGuest(index, "name", event.target.value)} placeholder="Dr. Anjali Rao" /></label><label>Title / honorific<input value={guest.title_or_honorific} onChange={(event) => updateGuest(index, "title_or_honorific", event.target.value)} placeholder="Chief guest" /></label><label>Introduction detail<input value={guest.introduction_note} onChange={(event) => updateGuest(index, "introduction_note", event.target.value)} placeholder="Principal, Sunrise College" /></label><button type="button" className="honsla-detail-remove" onClick={() => props.setGuests(props.guests.filter((_, guestIndex) => guestIndex !== index))}>Remove</button></div>)}
    </section>
    <section className="honsla-detail-section">
      <div className="honsla-detail-heading"><div><h3>Multi-speaker script</h3><p>Assign who speaks and the part they should handle.</p></div><button type="button" onClick={() => props.setSpeakerAssignments([...props.speakerAssignments, { speaker_name: "", speaking_role: "", responsibility: "" }])}>+ Add speaker</button></div>
      {props.speakerAssignments.map((speaker, index) => <div className="honsla-detail-row" key={`speaker-${index}`}><label>Speaker name<input value={speaker.speaker_name} onChange={(event) => updateSpeaker(index, "speaker_name", event.target.value)} placeholder="Aarav" /></label><label>Role<input value={speaker.speaking_role} onChange={(event) => updateSpeaker(index, "speaking_role", event.target.value)} placeholder="Opening host" /></label><label>Assigned part<input value={speaker.responsibility} onChange={(event) => updateSpeaker(index, "responsibility", event.target.value)} placeholder="Welcome, guest introduction, and agenda" /></label><button type="button" className="honsla-detail-remove" onClick={() => props.setSpeakerAssignments(props.speakerAssignments.filter((_, speakerIndex) => speakerIndex !== index))}>Remove</button></div>)}
    </section>
  </div>;
}

function HonslaReportView({ report, onDone }: { report: HonslaReport; onDone: () => void }) {
  return <main className="honsla-view honsla-report">
    <header className="honsla-header"><span>Honsla report</span><button onClick={onDone}>Done</button></header>
    <section className="honsla-report-hero"><p className="honsla-eyebrow">{report.stage_format.replace(/_/g, " ")} · {report.report_language}</p><h1>Your rehearsal review</h1><p>{report.summary}</p></section>
    <section className="honsla-score-grid">{Object.entries(report.scorecards).map(([key, score]) => <article key={key}><span>{key.replace(/_/g, " ")}</span><strong>{prettyScore(score.value)}</strong><small>{score.source || "Insufficient evidence"}</small></article>)}</section>
    <section className="honsla-report-grid">
      <ReportList title="What worked" items={report.strengths} />
      <ReportList title="Delivery feedback" items={report.delivery_feedback} />
      <ReportList title="Next three drills" items={report.improvement_guidance} numbered />
      <ReportList title="For this format" items={report.stage_format_feedback} />
    </section>
    {report.stronger_lines.length > 0 && <section className="honsla-lines"><h2>Sharper lines to try</h2>{report.stronger_lines.map((line, index) => <article key={`${line.suggestion}-${index}`}><p><strong>Instead of:</strong> {line.original}</p><p><strong>Try:</strong> {line.suggestion}</p><small>{line.reason}</small></article>)}</section>}
    <section className="honsla-evidence"><h2>Observed speech evidence</h2><div><span>{Math.round(report.metrics.words_per_minute)} words/min · {report.metrics.pace_verdict}</span><span>{report.metrics.filler_count} fillers</span><span>{report.metrics.long_pause_count} long pauses</span></div><p>{report.pronunciation_evidence.status === "unsupported" ? "Pronunciation scoring is not shown for this rehearsal language." : report.pronunciation_evidence.status === "unavailable" ? "English pronunciation evidence was unavailable. This is not treated as a low score." : `English pronunciation evidence: ${prettyScore(report.pronunciation_evidence.pronunciation_score)}`}</p></section>
    <section className="honsla-confidence"><strong>Confidence cue</strong><p>{report.confidence_note}</p></section>
    <button className="primary-btn" onClick={onDone}>Back to home</button>
  </main>;
}

function ReportList({ title, items, numbered = false }: { title: string; items: string[]; numbered?: boolean }) {
  if (!items.length) return null;
  const List = numbered ? "ol" : "ul";
  return <section className="honsla-report-section"><h2>{title}</h2><List>{items.map((item) => <li key={item}>{item}</li>)}</List></section>;
}

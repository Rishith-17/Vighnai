import { useEffect, useMemo, useState, type ElementType } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  BarChart3,
  BookOpenCheck,
  BrainCircuit,
  ChevronRight,
  Clock3,
  FileText,
  Heart,
  MessageSquareText,
  PanelTop,
  Play,
  ShieldCheck,
  Sparkles,
  Target,
  Trophy,
  Users,
  UserRound,
} from "lucide-react";
import { getCoachRecommendation, getHomeData, type CoachRecommendation, type HomeData } from "../api";
import {
  isConversationalMode,
  MODE_REGISTRY,
  type ConversationalModeId,
  type ModeAccent,
  type ModeId,
  type SpecializedModeId,
} from "../modes";
import { trackTelemetry, type SessionStartSource } from "../telemetry";
import interviewPractice from "../assets/interview-practice.png";

interface HomeViewProps {
  onStartSession: (mode: ConversationalModeId, topic?: string, source?: SessionStartSource) => Promise<boolean>;
  onNavigate: (screen: SpecializedModeId | "interview" | "progress" | "profile", source?: SessionStartSource) => void;
}

type FormatDefinition = {
  id: ModeId;
  descriptor: string;
  eyebrow: string;
  description: string;
  purpose: string;
  whyItHelps: string;
  bestFor: string;
  duration: string;
  points: readonly string[];
  icon: ElementType;
  accent: ModeAccent;
};

const formats: readonly FormatDefinition[] = [
  { id: "conversation", descriptor: "Free conversation", eyebrow: "Speak without a script", description: "Build a natural English rhythm in a relaxed, responsive conversation.", purpose: "Create a safe space to use English naturally, without rehearsing a fixed answer.", whyItHelps: "Regular open conversation turns vocabulary and grammar into an instinct, helping you respond with less translation and hesitation.", bestFor: "Students, graduates, and professionals who want everyday fluency, smoother small talk, or a low-pressure warm-up before another practice.", duration: "10–15 min", points: ["Talk through fresh everyday topics", "Receive a thoughtful reply after each pause", "Notice clarity and filler words as you go"], icon: MessageSquareText, accent: "mint" },
  { id: "interview", descriptor: "Interview rehearsal", eyebrow: "Show your best work", description: "Practise a realistic job interview that follows your answers and asks the questions that matter.", purpose: "Prepare you to explain your experience clearly and confidently when a role, internship, or promotion is on the line.", whyItHelps: "Realistic follow-up questions expose vague answers early, so you can improve your structure, examples, and calm under pressure.", bestFor: "Job seekers, final-year students, interns, and professionals preparing for HR, behavioral, or first-round interviews.", duration: "15 min", points: ["Answer one focused question at a time", "Use real examples and the STAR structure", "Finish with concrete delivery feedback"], icon: Target, accent: "ink" },
  { id: "confidence", descriptor: "Stage performance rehearsal", eyebrow: "Own the stage", description: "Rehearse anchoring, event hosting, speeches, or presentations in your chosen language and get a grounded delivery report.", purpose: "Help you build a complete, audience-ready performance before your real moment on stage.", whyItHelps: "Full uninterrupted takes reveal weak openings, rushed pacing, unclear transitions, and filler words before a live audience hears them.", bestFor: "Anchors, students, speakers, hosts, presenters, and anyone preparing to address a room.", duration: "5–12 min", points: ["Use your script, speak directly, or generate one from event details", "Record a complete performance without interruption", "Get language-matched feedback on structure and delivery"], icon: Trophy, accent: "coral" },
  { id: "presentation", descriptor: "Presentation rehearsal", eyebrow: "Own the room", description: "Bring your deck, refine the story, and prepare for the audience questions that follow.", purpose: "Turn your slides into a clear story that an audience can follow, remember, and trust.", whyItHelps: "Practising with your actual deck reveals weak transitions, over-explained slides, and likely questions before you present live.", bestFor: "Students with viva or seminar presentations, professionals with client decks, and founders pitching an idea or project.", duration: "20 min", points: ["Upload a PPT or PDF", "Rehearse your message slide by slide", "Finish with audience Q&A and a report"], icon: PanelTop, accent: "blue" },
  { id: "resume-interview", descriptor: "Resume interview", eyebrow: "Make experience memorable", description: "Turn the projects on your resume into clear, credible stories for a real interview.", purpose: "Help you turn every resume line into a strong, honest story about your contribution and impact.", whyItHelps: "Questions are grounded in your own background, so you practise the explanations recruiters are most likely to ask for.", bestFor: "Candidates with a resume ready who need to prepare for placements, job interviews, internships, or a career change.", duration: "15 min", points: ["Upload your resume securely", "Answer questions based on your own background", "Strengthen impact, depth, and structure"], icon: FileText, accent: "gold" },
  { id: "fundamentals", descriptor: "Speaking fundamentals", eyebrow: "Build the base", description: "Strengthen the mechanics behind confident speech: grammar, pronunciation, pace, and fluency.", purpose: "Build the speaking foundations that make every other conversation, interview, and presentation easier.", whyItHelps: "Measured feedback on pace, fillers, grammar, and pronunciation shows exactly what to practise instead of guessing.", bestFor: "Beginners rebuilding speaking confidence, learners preparing for English communication, or anyone who wants targeted basics practice.", duration: "8 min", points: ["Speak freely from a simple prompt", "Measure pace, fillers, and word count", "Get corrections you can use immediately"], icon: BookOpenCheck, accent: "mint" },
  { id: "social", descriptor: "Social confidence", eyebrow: "Connect with ease", description: "Practise warm, genuine conversation or get practical guidance for a real social situation.", purpose: "Help you build comfortable, genuine connection in social moments that can otherwise feel awkward or uncertain.", whyItHelps: "Roleplay lets you notice how your words, questions, and responses affect the flow before trying it in real life.", bestFor: "People preparing for introductions, networking, college conversations, dating, team bonding, or any situation where connection matters.", duration: "10 min", points: ["Choose a realistic situation or roleplay", "Learn which moments create connection", "Try an important moment again with coaching"], icon: Heart, accent: "coral" },
  { id: "project-defense", descriptor: "Project defense", eyebrow: "Defend your thinking", description: "Present your work to a demanding panel and learn how to stand behind every decision.", purpose: "Prepare you to explain not just what you built, but why you made every important technical or product decision.", whyItHelps: "A demanding panel surfaces assumptions and trade-offs that may be challenged in a viva, review, interview, or client meeting.", bestFor: "Final-year students facing a project viva, developers presenting work, founders, and teams preparing for a technical review.", duration: "20 min", points: ["Set up the project and your panel", "Present your approach without interruption", "Handle pressure questions and find weak spots"], icon: ShieldCheck, accent: "ink" },
  { id: "group-discussion", descriptor: "Group discussion", eyebrow: "Own the room", description: "Face a live panel that argues, interrupts, and builds on points — enter, hold your ground, and lead the discussion.", purpose: "Prepare you for the group discussion round that decides placements and MBA admissions, where getting heard matters as much as what you say.", whyItHelps: "A realistic multi-person panel forces you to practise entering under cross-talk, structuring points, referencing others, and summarising — the exact skills a GD panel scores.", bestFor: "Students in campus placements, MBA aspirants, and anyone preparing for a group discussion or panel round.", duration: "12 min", points: ["Pick a topic and meet your panel", "Cut in, make your point, and respond to others by name", "Get a placement-style GD evaluation"], icon: Users, accent: "blue" },
];

const COACH_MODE_LABELS: Record<ConversationalModeId, string> = {
  conversation: "Baatcheet conversation",
  interview: "Mulaqat interview",
  confidence: "Honsla challenge",
};

function basisCopy(recommendation: CoachRecommendation): string {
  if (recommendation.basis === "history") return "Built from completed practice, not abandoned attempts.";
  if (recommendation.basis === "goal") return "A goal-led starter until completed practice gives your coach stronger evidence.";
  return "A baseline starter. Complete it and future guidance will use your own practice evidence.";
}

export function HomeView({ onStartSession, onNavigate }: HomeViewProps) {
  const [homeData, setHomeData] = useState<HomeData | null>(null);
  const [coachRec, setCoachRec] = useState<CoachRecommendation | null>(null);
  const [selectedId, setSelectedId] = useState<ModeId | null>(null);
  const [loading, setLoading] = useState(true);
  const [coachLoading, setCoachLoading] = useState(false);
  const [coachLaunching, setCoachLaunching] = useState(false);
  const [coachError, setCoachError] = useState<string | null>(null);
  const [showCoachEvidence, setShowCoachEvidence] = useState(false);

  useEffect(() => { void loadData(); }, []);

  async function loadData() {
    try {
      setHomeData(await getHomeData());
    } catch {
      // A first-time visitor still receives the full format experience.
    } finally {
      setLoading(false);
    }
  }

  function chooseFormat(id: ModeId) {
    setSelectedId(id);
    setCoachRec(null);
    setCoachError(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function returnToFormats() {
    setSelectedId(null);
    setCoachRec(null);
    setCoachError(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  async function handleCoachMe() {
    setCoachLoading(true);
    setCoachError(null);
    setShowCoachEvidence(false);
    try {
      setCoachRec(await getCoachRecommendation());
    } catch {
      setCoachError("Your coach could not prepare a recommendation. Please try again; no practice was started.");
    } finally {
      setCoachLoading(false);
    }
  }

  async function startCoachRecommendation() {
    if (!coachRec) return;
    setCoachLaunching(true);
    setCoachError(null);
    void trackTelemetry({ event_name: "recommendation_selected", mode: coachRec.mode, source: "coach" });
    if (coachRec.mode === "interview") {
      onNavigate("interview", "coach");
      return;
    }
    const started = await onStartSession(coachRec.mode, coachRec.topic, "coach");
    if (!started) {
      setCoachLaunching(false);
      setCoachError("We could not start this practice. Your recommendation is still ready—please try again.");
    }
  }

  async function startSelectedFormat() {
    if (!selectedId) return;
    if (selectedId === "interview") {
      onNavigate("interview", "section");
      return;
    }
    if (isConversationalMode(selectedId)) {
      await onStartSession(selectedId, undefined, "section");
      return;
    }
    onNavigate(selectedId, "section");
  }

  const firstName = homeData?.profile?.name?.trim().split(" ")[0];
  const selected = selectedId ? formats.find((format) => format.id === selectedId) : null;
  const selectedMeta = selected ? MODE_REGISTRY[selected.id] : null;
  const dateLabel = useMemo(
    () => new Intl.DateTimeFormat("en", { weekday: "long", month: "short", day: "numeric" }).format(new Date()),
    [],
  );
  const hasCompletedPractice = homeData?.recent_sessions.some((session) => session.status === "completed") ?? false;

  if (loading) {
    return <div className="container"><p className="loading-text">Preparing your practice studio</p></div>;
  }

  if (selected && selectedMeta) {
    const Icon = selected.icon;
    return (
      <main className="format-detail-page">
        <header className="format-detail-header">
          <button className="format-back-button" onClick={returnToFormats}><ArrowLeft size={17} /> All formats</button>
          <span className="detail-brand"><span aria-hidden="true">V</span> Vighnai</span>
          <div className="format-header-actions">
            <button className="quiet-insight-button" onClick={() => onNavigate("progress", "section")}><BarChart3 size={17} /><span>My progress</span></button>
            <button className="profile-nav-button" aria-label="Your profile" onClick={() => onNavigate("profile", "section")}><UserRound size={17} /></button>
          </div>
        </header>
        <section className={`format-detail-hero ${selected.accent}`} aria-labelledby="selected-format-title">
          <div className="format-detail-copy">
            <span className="format-kicker">{selected.eyebrow}</span>
            <div className="format-name-line"><span className="format-detail-icon"><Icon size={25} /></span><p>{selected.descriptor}</p></div>
            <h1 id="selected-format-title">{selectedMeta.label}</h1>
            <p className="format-detail-description">{selected.description}</p>
            <div className="format-detail-meta"><span><Clock3 size={16} /> {selected.duration}</span><span>Guided practice</span></div>
            <button className="format-start-button" onClick={() => void startSelectedFormat()}><Play size={17} fill="currentColor" /> {selectedMeta.intro.startLabel || "Begin practice"}<ArrowUpRight size={17} /></button>
          </div>
          <div className="format-detail-guide">
            <p>Inside this format</p>
            <ol>{selected.points.map((point, index) => <li key={point}><span>0{index + 1}</span>{point}</li>)}</ol>
            <div className="format-detail-tip"><Sparkles size={16} /><span>{selectedMeta.intro.tips?.[0]}</span></div>
          </div>
        </section>
        <section className="format-decision-guide" aria-label={`Why choose ${selectedMeta.label}`}>
          <article><p>Purpose</p><h2>What this is for</h2><span>{selected.purpose}</span></article>
          <article><p>Why it helps</p><h2>What you will improve</h2><span>{selected.whyItHelps}</span></article>
          <article><p>Best for</p><h2>When to choose it</h2><span>{selected.bestFor}</span></article>
        </section>
        <section className="format-next-note"><span>One format. One meaningful improvement.</span><button onClick={returnToFormats}>Explore another format <ChevronRight size={16} /></button></section>
      </main>
    );
  }

  return (
    <main className="format-home-page">
      <header className="format-home-header">
        <div className="format-brand"><span className="format-brand-mark">V</span><span>Vighnai</span></div>
        <p className="format-date">{dateLabel}</p>
        <div className="format-header-actions">
          <button className="quiet-insight-button" onClick={() => onNavigate("progress", "section")}><BarChart3 size={17} /><span>My progress</span></button>
          <button className="profile-nav-button" aria-label="Your profile" onClick={() => onNavigate("profile", "section")}><UserRound size={17} /></button>
        </div>
      </header>

      <section className="format-home-hero" aria-labelledby="format-chooser-title">
        <div className="format-home-intro">
          <p className="format-kicker">Your speaking studio</p>
          <h1 id="format-chooser-title"><span>Choose a format</span><em>made for this moment.</em></h1>
          <p>Whether you are preparing for a room, a role, or a conversation, choose one clear way to practise well.</p>
        </div>
        <div className="format-home-image" aria-hidden="true"><img src={interviewPractice} alt="" /><div><Sparkles size={16} /> {firstName ? `${firstName}, your next practice is waiting.` : "Your next practice is waiting."}</div></div>
      </section>

      <section className="format-library" aria-label="Practice formats">
        <div className="format-library-heading"><div><p className="format-kicker">8 focused experiences</p><h2>Choose a format</h2></div><p className="format-library-note">Start where it matters most.</p></div>
        <div className="format-card-grid">
          {formats.map((format) => {
            const Icon = format.icon;
            const meta = MODE_REGISTRY[format.id];
            return <button className={`format-card ${format.accent}`} key={format.id} onClick={() => chooseFormat(format.id)}>
              <span className="format-card-top"><span className="format-card-icon"><Icon size={21} /></span><ArrowUpRight size={18} /></span>
              <span className="format-card-descriptor">{format.descriptor}</span>
              <strong>{meta.label}</strong>
              <span className="format-card-description">{format.description}</span>
              <span className="format-card-footer"><Clock3 size={14} /> {format.duration}</span>
            </button>;
          })}
        </div>
      </section>

      <section className={`format-coach-callout format-coach-callout--expanded${coachRec ? " is-ready" : ""}`} aria-live="polite">
        <span className="format-coach-icon"><BrainCircuit size={21} /></span>
        <div className="coach-callout-copy">
          {coachRec ? <>
            <p>Your next focused practice</p>
            <h2>{coachRec.reason}</h2>
            <span>{coachRec.exercise_description}</span>
            <div className="coach-recipe"><span>{COACH_MODE_LABELS[coachRec.mode]}</span><span>Suggested pacing: ~{coachRec.duration_minutes} min</span></div>
            <button className="coach-why-button" type="button" onClick={() => setShowCoachEvidence((shown) => !shown)} aria-expanded={showCoachEvidence}>
              {showCoachEvidence ? "Hide decision details" : "Why this practice?"}
            </button>
            {showCoachEvidence && <div className="coach-evidence-panel">
              <strong>{basisCopy(coachRec)}</strong>
              <span className="coach-confidence">Recommendation confidence: {coachRec.confidence}</span>
              <ul>{coachRec.evidence.map((item, index) => <li key={`${item.kind}-${index}`}>{item.label}</li>)}</ul>
            </div>}
          </> : <>
            <p>{hasCompletedPractice ? "Not sure where to begin?" : "Start your baseline"}</p>
            <h2>{hasCompletedPractice ? "Let your coach choose one focused next step." : "Complete one short practice, then get evidence-led guidance."}</h2>
            <span>{hasCompletedPractice ? "Your coach uses completed practice—not abandoned attempts—to suggest a direct next exercise." : "Your first recommendation is a clear starter, not a diagnosis."}</span>
          </>}
          {coachError && <span className="coach-callout-error" role="alert">{coachError}</span>}
        </div>
        {coachRec ? <button className="coach-primary-action" type="button" onClick={() => void startCoachRecommendation()} disabled={coachLaunching}>
          {coachLaunching ? "Starting practice…" : "Start focused practice"} <ArrowUpRight size={16} />
        </button> : <button className="coach-primary-action" type="button" onClick={() => void handleCoachMe()} disabled={coachLoading}>
          {coachLoading ? "Preparing your plan…" : "Guide me"} <ChevronRight size={16} />
        </button>}
      </section>
    </main>
  );
}

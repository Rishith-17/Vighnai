/**
 * Home View - the practice workspace and section navigator.
 */

import { useEffect, useMemo, useState, type ElementType } from "react";
import {
  Activity,
  ArrowUpRight,
  BarChart3,
  BookOpenCheck,
  BrainCircuit,
  ChevronRight,
  Clock3,
  FileText,
  Heart,
  LayoutDashboard,
  Layers3,
  MessageSquareText,
  Mic2,
  PanelTop,
  Play,
  ShieldCheck,
  Sparkles,
  Target,
  X,
} from "lucide-react";
import { getCoachRecommendation, getHomeData, CoachRecommendation, HomeData } from "../api";
import interviewPractice from "../assets/interview-practice.png";

interface HomeViewProps {
  onStartSession: (mode: string, topic?: string) => void;
  onNavigate: (screen: string) => void;
}

type SectionId = "overview" | "conversation" | "interview" | "resume-interview" | "presentation" | "fundamentals" | "social" | "project-defense" | "progress";
type SectionTone = "mint" | "coral" | "blue" | "gold" | "ink";

type SectionDefinition = {
  id: SectionId;
  label: string;
  eyebrow: string;
  title: string;
  description: string;
  actionLabel: string;
  sessionLabel: string;
  points: string[];
  icon: ElementType;
  tone: SectionTone;
  mode?: string;
  screen?: string;
};

const sections: SectionDefinition[] = [
  {
    id: "overview", label: "Overview", eyebrow: "Your workspace", title: "Practice with a clear head.",
    description: "One focused rehearsal can change how you show up in the room.", actionLabel: "Coach me now", sessionLabel: "Recommended next session",
    points: [], icon: LayoutDashboard, tone: "ink",
  },
  {
    id: "conversation", label: "Conversation", eyebrow: "Build fluency", title: "Find your natural rhythm.",
    description: "A relaxed, responsive space for speaking more clearly without overthinking every sentence.", actionLabel: "Start conversation", sessionLabel: "Open practice · 10 min",
    points: ["Respond naturally to a live coach", "Notice pace, filler words, and clarity", "Leave with feedback you can use"], icon: MessageSquareText, tone: "mint", mode: "conversation",
  },
  {
    id: "interview", label: "Mock interview", eyebrow: "Role-ready rehearsal", title: "Make your answers land.",
    description: "Practice the moments that matter, from your introduction through your strongest impact story.", actionLabel: "Start mock interview", sessionLabel: "Focused session · 15 min",
    points: ["Answer as you would in a real interview", "Receive targeted follow-up questions", "Review structure and delivery afterwards"], icon: Target, tone: "coral", mode: "interview",
  },
  {
    id: "resume-interview", label: "Resume interview", eyebrow: "From your experience", title: "Turn your resume into a story.",
    description: "Upload your resume and rehearse questions that connect directly to your projects and decisions.", actionLabel: "Use my resume", sessionLabel: "Personalized interview",
    points: ["Upload a PDF, DOCX, TXT, or image", "Get questions grounded in your background", "Practice clear, credible project stories"], icon: FileText, tone: "blue", screen: "resume-interview",
  },
  {
    id: "presentation", label: "Presentation lab", eyebrow: "Present with presence", title: "Rehearse the room, before the room.",
    description: "Bring your deck or an idea, build your flow, and pressure-test the questions that might follow.", actionLabel: "Open presentation lab", sessionLabel: "Deck rehearsal · 20 min",
    points: ["Upload a deck or generate slide content", "Practice delivery slide by slide", "Handle a realistic audience Q&A"], icon: PanelTop, tone: "gold", screen: "presentation",
  },
  {
    id: "fundamentals", label: "Fundamentals", eyebrow: "Core speaking skills", title: "Strengthen the mechanics.",
    description: "A focused practice loop for grammar, pronunciation, pace, and the confidence that comes with control.", actionLabel: "Practice fundamentals", sessionLabel: "Voice check-in · 8 min",
    points: ["Speak from a simple, timely prompt", "See pace and filler-word metrics live", "Get a strict score and concrete corrections"], icon: BookOpenCheck, tone: "mint", screen: "fundamentals",
  },
  {
    id: "social", label: "Social confidence", eyebrow: "Charisma & connection", title: "Speak with warmth and ease.",
    description: "Practice real conversations with a lifelike person, or describe your situation and get concrete coaching.", actionLabel: "Build social confidence", sessionLabel: "Roleplay or advice",
    points: ["Roleplay a cafe, party, or first date", "Get a charisma report with green flags", "Or just describe a situation for advice"], icon: Heart, tone: "coral", screen: "social",
  },
  {
    id: "project-defense", label: "Project defense", eyebrow: "Present & defend", title: "Survive the tough panel.",
    description: "Present your project, then face an adversarial panel that probes your weakest points, like a real defense.", actionLabel: "Defend my project", sessionLabel: "Present + Q&A grilling",
    points: ["Describe your project and pick a panel", "Present it hands-free, out loud", "Face pressure questions and get scored"], icon: ShieldCheck, tone: "ink", screen: "project-defense",
  },
  {
    id: "progress", label: "Progress", eyebrow: "Your trajectory", title: "See the change taking shape.",
    description: "Review session history, measurable strengths, and the few areas that will have the biggest impact next.", actionLabel: "Open progress", sessionLabel: "Personal performance report",
    points: ["Track every practice format in one place", "Compare your scores across core skills", "Turn patterns into your next rehearsal"], icon: BarChart3, tone: "ink", screen: "progress",
  },
];

const practiceModes = [
  { target: "interview" as const, label: "Mock interview", description: "Pressure-test your answers with an AI interviewer.", detail: "Role-ready", icon: Target, tone: "coral" as const },
  { target: "conversation" as const, label: "Free conversation", description: "Build rhythm, fluency, and natural responses.", detail: "Open practice", icon: MessageSquareText, tone: "mint" as const },
  { target: "resume-interview" as const, label: "Resume rehearsal", description: "Answer questions built from your own experience.", detail: "Upload resume", icon: FileText, tone: "blue" as const },
  { target: "presentation" as const, label: "Presentation lab", description: "Rehearse a deck, get coaching on delivery.", detail: "PPT or PDF", icon: PanelTop, tone: "gold" as const },
  { target: "social" as const, label: "Social confidence", description: "Charisma roleplay or advice on your situation.", detail: "Connect & impress", icon: Heart, tone: "coral" as const },
  { target: "project-defense" as const, label: "Project defense", description: "Present, then get grilled by a tough panel.", detail: "Present + Q&A", icon: ShieldCheck, tone: "ink" as const },
];

const fallbackPlan = [
  { mode: "Warm-up", topic: "Tell me about your current project", duration_minutes: 5 },
  { mode: "Interview", topic: "Ownership and impact questions", duration_minutes: 12 },
  { mode: "Review", topic: "Watch your pace and filler words", duration_minutes: 3 },
];

function scoreLabel(skill: string) {
  return skill.replace(/[_-]/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function HomeView({ onStartSession, onNavigate }: HomeViewProps) {
  const [homeData, setHomeData] = useState<HomeData | null>(null);
  const [coachRec, setCoachRec] = useState<CoachRecommendation | null>(null);
  const [activeSection, setActiveSection] = useState<SectionId>("overview");
  const [mobileNavigatorOpen, setMobileNavigatorOpen] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => { void loadData(); }, []);

  async function loadData() {
    try {
      setHomeData(await getHomeData());
    } catch {
      // The interface still provides a useful first-session workspace.
    } finally {
      setLoading(false);
    }
  }

  async function handleCoachMe() {
    try {
      setCoachRec(await getCoachRecommendation());
    } catch {
      onStartSession("conversation", "A confident professional introduction");
    }
  }

  function startCoachRecommendation() {
    if (!coachRec) return;
    onStartSession(coachRec.mode, coachRec.topic);
    setCoachRec(null);
  }

  function selectSection(id: SectionId) {
    setActiveSection(id);
    setMobileNavigatorOpen(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function startActiveSection() {
    const selected = sections.find((section) => section.id === activeSection) ?? sections[0];
    if (selected.id === "overview") {
      void handleCoachMe();
    } else if (selected.mode) {
      onStartSession(selected.mode);
    } else if (selected.screen) {
      onNavigate(selected.screen);
    }
  }

  const profile = homeData?.profile;
  const scores = homeData?.scores ?? {};
  const plan = homeData?.daily_plan?.length ? homeData.daily_plan : fallbackPlan;
  const scoreEntries = Object.entries(scores).slice(0, 3);
  const dateLabel = useMemo(
    () => new Intl.DateTimeFormat("en", { weekday: "long", month: "long", day: "numeric" }).format(new Date()),
    []
  );
  const firstName = profile?.name?.trim().split(" ")[0];
  const selected = sections.find((section) => section.id === activeSection) ?? sections[0];
  const SelectedIcon = selected.icon;
  const isOverview = selected.id === "overview";

  if (loading) {
    return <div className="container"><p className="loading-text">Preparing your workspace</p></div>;
  }

  return (
    <div className="workspace-shell">
      <aside className="workspace-sidebar" aria-label="Primary navigation">
        <div className="brand-lockup"><div className="brand-mark" aria-hidden="true">E</div><span>eloquence</span></div>
        <p className="side-nav-label">Practice studio</p>
        <nav className="side-nav">
          {sections.map((section) => {
            const Icon = section.icon;
            return (
              <button
                className={`side-nav-item ${activeSection === section.id ? "active" : ""}`}
                key={section.id}
                onClick={() => selectSection(section.id)}
                aria-current={activeSection === section.id ? "page" : undefined}
                title={`Explore ${section.label}`}
              >
                <Icon size={18} />
                <span>{section.label}</span>
                {activeSection === section.id && <ChevronRight size={15} />}
              </button>
            );
          })}
        </nav>
        <div className="sidebar-bottom">
          <div className="streak-chip"><Activity size={16} /><span>Keep your streak alive</span></div>
          <button className="profile-row" title="Your profile">
            <span className="profile-avatar">{firstName?.[0] ?? "Y"}</span>
            <span><strong>{firstName ?? "Your practice"}</strong><small>{profile?.english_level ?? "Personal workspace"}</small></span>
            <ChevronRight size={16} />
          </button>
        </div>
      </aside>

      <main className="workspace-main">
        <header className="workspace-topbar">
          <div><p className="eyebrow">{isOverview ? dateLabel : selected.eyebrow}</p><h1>{isOverview ? `Good to see you${firstName ? `, ${firstName}` : ""}.` : selected.label}</h1></div>
          <button className="topbar-action" onClick={() => selectSection("progress")} title="Open progress"><BarChart3 size={18} /><span>Insights</span></button>
        </header>

        {isOverview ? (
          <section className="practice-hero" aria-labelledby="hero-title">
            <img src={interviewPractice} alt="Professional preparing for an online interview" />
            <div className="practice-hero-scrim" />
            <div className="practice-hero-content">
              <span className="live-tag"><span /> Your coaching room is ready</span>
              <h2 id="hero-title">{selected.title}</h2>
              <p>{selected.description}</p>
              <button className="hero-action" onClick={handleCoachMe}><Sparkles size={18} />{selected.actionLabel}<ArrowUpRight size={17} /></button>
            </div>
            <div className="hero-session-note"><Clock3 size={16} /><span>{selected.sessionLabel}</span><strong>{coachRec ? `${coachRec.duration_minutes} min` : "12 min"}</strong></div>
          </section>
        ) : (
          <section className={`section-brief ${selected.tone}`} aria-labelledby="section-brief-title">
            <div className="section-brief-icon"><SelectedIcon size={27} /></div>
            <div className="section-brief-content">
              <p className="section-brief-eyebrow">{selected.eyebrow}</p>
              <h2 id="section-brief-title">{selected.title}</h2>
              <p>{selected.description}</p>
              <button className="section-brief-action" onClick={startActiveSection}><Play size={17} fill="currentColor" />{selected.actionLabel}<ArrowUpRight size={17} /></button>
            </div>
            <div className="section-brief-guide">
              <span>{selected.sessionLabel}</span>
              <ol>{selected.points.map((point) => <li key={point}>{point}</li>)}</ol>
            </div>
          </section>
        )}

        {coachRec && (
          <section className="coach-recommendation" aria-live="polite">
            <div className="recommendation-icon"><BrainCircuit size={20} /></div>
            <div><p className="eyebrow">Coach recommendation</p><h3>{coachRec.reason}</h3><p>{coachRec.exercise_description}</p></div>
            <div className="recommendation-meta"><span>{coachRec.topic}</span><span>{coachRec.duration_minutes} min</span></div>
            <button className="compact-primary" onClick={startCoachRecommendation}>Start practice <ArrowUpRight size={16} /></button>
            <button className="icon-dismiss" onClick={() => setCoachRec(null)} aria-label="Dismiss recommendation" title="Dismiss recommendation">×</button>
          </section>
        )}

        <div className="workspace-grid">
          <section className="today-panel" aria-labelledby="today-plan-title">
            <div className="section-heading"><div><p className="eyebrow">A focused 20 minutes</p><h2 id="today-plan-title">Today&apos;s rehearsal plan</h2></div><button className="text-button" onClick={() => selectSection("fundamentals")}>Adjust focus <ChevronRight size={16} /></button></div>
            <div className="plan-list">
              {plan.slice(0, 3).map((item, index) => (
                <button className="plan-row" key={`${item.mode}-${item.topic}-${index}`} onClick={() => onStartSession(item.mode, item.topic)}>
                  <span className="plan-index">0{index + 1}</span><span className="plan-copy"><strong>{item.mode}</strong><span>{item.topic}</span></span><span className="plan-duration">{item.duration_minutes}m</span><ChevronRight size={17} />
                </button>
              ))}
            </div>
          </section>

          <aside className="score-panel" aria-labelledby="score-title">
            <div className="section-heading compact"><div><p className="eyebrow">Your trajectory</p><h2 id="score-title">Skill pulse</h2></div><button className="icon-button" onClick={() => selectSection("progress")} aria-label="View skill progress" title="View skill progress"><ArrowUpRight size={17} /></button></div>
            {scoreEntries.length > 0 ? (
              <div className="skill-pulse-list">{scoreEntries.map(([skill, score]) => <div className="pulse-row" key={skill}><div><span>{scoreLabel(skill)}</span><strong>{score.toFixed(1)}<small>/10</small></strong></div><div className="pulse-track"><span style={{ width: `${Math.min(score * 10, 100)}%` }} /></div></div>)}</div>
            ) : (
              <div className="empty-pulse"><span className="pulse-orbit"><Mic2 size={20} /></span><p>Your first practice will unlock a personal skill baseline.</p></div>
            )}
            <button className="score-footer" onClick={() => selectSection("progress")}>See your full report <ChevronRight size={16} /></button>
          </aside>
        </div>

        <section className="practice-library" aria-labelledby="practice-library-title">
          <div className="section-heading"><div><p className="eyebrow">Choose a format</p><h2 id="practice-library-title">Start a new rehearsal</h2></div><span className="library-note">Built around real-world speaking</span></div>
          <div className="practice-grid">
            {practiceModes.map((practice) => {
              const Icon = practice.icon;
              return <button className={`practice-tile ${practice.tone}`} onClick={() => selectSection(practice.target)} key={practice.label}><span className="practice-icon"><Icon size={21} /></span><span className="practice-tile-top"><span>{practice.detail}</span><ArrowUpRight size={17} /></span><strong>{practice.label}</strong><p>{practice.description}</p></button>;
            })}
          </div>
        </section>
      </main>

      <nav className="mobile-nav" aria-label="Mobile navigation">
        <button className={activeSection === "overview" ? "active" : ""} onClick={() => selectSection("overview")} title="Overview"><LayoutDashboard size={20} /><span>Home</span></button>
        <button className={mobileNavigatorOpen ? "active" : ""} onClick={() => setMobileNavigatorOpen(true)} title="Explore practice paths"><Layers3 size={20} /><span>Paths</span></button>
        <button className="mobile-start" onClick={startActiveSection} title={selected.actionLabel}><Play size={20} fill="currentColor" /><span>Start</span></button>
        <button className={activeSection === "progress" ? "active" : ""} onClick={() => selectSection("progress")} title="Progress"><BarChart3 size={20} /><span>Progress</span></button>
      </nav>

      {mobileNavigatorOpen && (
        <div className="mobile-path-sheet" role="dialog" aria-modal="true" aria-label="Practice paths">
          <div className="mobile-path-sheet-head"><div><p className="eyebrow">Your coaching studio</p><h2>Choose a practice path</h2></div><button className="icon-button" onClick={() => setMobileNavigatorOpen(false)} aria-label="Close practice paths" title="Close practice paths"><X size={19} /></button></div>
          <div className="mobile-path-list">
            {sections.filter((section) => section.id !== "overview").map((section) => {
              const Icon = section.icon;
              return <button className={`mobile-path-row ${section.tone} ${activeSection === section.id ? "active" : ""}`} key={section.id} onClick={() => selectSection(section.id)}><span><Icon size={20} /></span><span><strong>{section.label}</strong><small>{section.eyebrow}</small></span><ChevronRight size={18} /></button>;
            })}
          </div>
        </div>
      )}
    </div>
  );
}

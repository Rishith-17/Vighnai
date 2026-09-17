import { useEffect, useState, useCallback } from "react";
import { LoginView } from "./components/LoginView";
import { OnboardingView } from "./components/OnboardingView";
import { HomeView } from "./components/HomeView";
import { ConversationView } from "./components/ConversationView";
import { FeedbackView } from "./components/FeedbackView";
import { ProgressView } from "./components/ProgressView";
import { PresentationView } from "./components/PresentationView";
import { ResumeInterviewView } from "./components/ResumeInterviewView";
import { InterviewView } from "./components/InterviewView";
import { FundamentalsView } from "./components/FundamentalsView";
import { SocialView } from "./components/SocialView";
import { ProjectDefenseView } from "./components/ProjectDefenseView";
import { HonslaRehearsalView } from "./components/HonslaRehearsalView";
import { GroupDiscussionView } from "./components/GroupDiscussionView";
import { ProfileView } from "./components/ProfileView";
import { checkHealth, startSession, endSession, analyzeSession, getHomeData, type FeedbackData } from "./api";
import type { ConversationalModeId, SpecializedModeId } from "./modes";
import type { SessionStartSource } from "./telemetry";

type Screen =
  | "loading"
  | "login"
  | "onboarding"
  | "home"
  | "conversation"
  | "honsla"
  | "interview"
  | "feedback"
  | "progress"
  | "profile"
  | SpecializedModeId;

type EntryScreen = "onboarding" | "home";

function App() {
  const [screen, setScreen] = useState<Screen>("loading");
  const [entryScreen, setEntryScreen] = useState<EntryScreen>("home");
  const [backendConnected, setBackendConnected] = useState(false);
  // Session IDs are opaque server-owned values, so they are never parsed here.
  const [sessionId, setSessionId] = useState<number | string | null>(null);
  const [sessionMode, setSessionMode] = useState<ConversationalModeId>("conversation");
  const [launchSource, setLaunchSource] = useState<SessionStartSource>("direct");
  const [feedbackData, setFeedbackData] = useState<FeedbackData | null>(null);

  // ── Startup: connect to backend and check onboarding status ──
  const initialize = useCallback(async () => {
    let retries = 0;
    const maxRetries = 8;
    const retryDelay = 1500;

    async function attempt(): Promise<boolean> {
      try {
        await checkHealth();
        return true;
      } catch {
        if (retries < maxRetries) {
          retries++;
          await new Promise((resolve) => setTimeout(resolve, retryDelay));
          return attempt();
        }
        return false;
      }
    }

    const connected = await attempt();
    setBackendConnected(connected);

    if (!connected) {
      setScreen("home"); // Preserve the existing disconnected state.
      return;
    }

    // Authentication is handled before App mounts. Continue directly to the
    // user-specific onboarding or home screen once the backend is available.
    try {
      const homeData = await getHomeData();
      const destination = homeData.profile.onboarding_completed ? "home" : "onboarding";
      setEntryScreen(destination);
      setScreen(destination);
    } catch {
      setEntryScreen("home");
      setScreen("home");
    }
  }, []);

  useEffect(() => {
    initialize();
  }, [initialize]);

  // ── Handlers ──

  async function handleStartSession(
    mode: ConversationalModeId,
    topic?: string,
    source: SessionStartSource = "direct",
  ): Promise<boolean> {
    setLaunchSource(source);
    if (mode === "confidence") {
      setSessionId(null);
      setScreen("honsla");
      return true;
    }
    try {
      const { session_id } = await startSession(mode, topic || "");
      setSessionId(session_id);
      setSessionMode(mode);
      setScreen("conversation");
      return true;
    } catch {
      setSessionId(null);
      return false;
    }
  }

  function handleNavigate(
    destination: SpecializedModeId | "interview" | "progress" | "profile",
    source: SessionStartSource = "section",
  ) {
    setLaunchSource(source);
    setScreen(destination);
  }

  async function handleEndSession() {
    if (sessionId) {
      try {
        // The conversation engine owns this exact session ID and persists the
        // transcript before feedback analysis reads it.
        await endSession(sessionId);
        const feedback = await analyzeSession(sessionId, sessionMode);
        setFeedbackData(feedback);
        setScreen("feedback");
        return;
      } catch {
        // Preserve a truthful failure state instead of showing a report for an
        // incomplete session.
      }
    }
    setScreen("home");
    setSessionId(null);
  }

  function handleFeedbackDone() {
    setFeedbackData(null);
    setSessionId(null);
    setScreen("home");
  }

  function handleTryAgain(_original: string, _correction: string) {
    setScreen("home");
  }

  function handleOnboardingComplete() {
    setScreen("home");
  }

  // ── Render ──

  if (screen === "loading") {
    return (
      <div className="container">
        <h1>English Coach</h1>
        <p className="subtitle">Connecting...</p>
        <div className="status-card checking">
          <div className="status-indicator" />
          <div className="status-text">Starting up</div>
        </div>
      </div>
    );
  }

  if (screen === "login") {
    return <LoginView onContinueAsGuest={() => setScreen(entryScreen)} />;
  }

  if (screen === "onboarding") {
    return <OnboardingView onComplete={handleOnboardingComplete} />;
  }

  if (screen === "conversation") {
    return (
      <ConversationView
        sessionId={sessionId}
        mode={sessionMode}
        launchSource={launchSource}
        onEnd={handleEndSession}
      />
    );
  }

  if (screen === "honsla") {
    return <HonslaRehearsalView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "feedback" && feedbackData) {
    return (
      <FeedbackView
        feedback={feedbackData}
        mode={sessionMode}
        onTryAgain={handleTryAgain}
        onDone={handleFeedbackDone}
      />
    );
  }

  if (screen === "progress") {
    return <ProgressView onBack={() => setScreen("home")} />;
  }

  if (screen === "profile") {
    return <ProfileView onBack={() => setScreen("home")} />;
  }

  if (screen === "presentation") {
    return <PresentationView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "interview") {
    return <InterviewView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "resume-interview") {
    return <ResumeInterviewView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "fundamentals") {
    return <FundamentalsView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "social") {
    return <SocialView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "project-defense") {
    return <ProjectDefenseView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (screen === "group-discussion") {
    return <GroupDiscussionView launchSource={launchSource} onExit={() => setScreen("home")} />;
  }

  if (!backendConnected) {
    return (
      <div className="container">
        <h1>Vighnai</h1>
        <p className="subtitle">Your Personal AI Speaking &amp; Interview Coach</p>
        <div className="status-card disconnected">
          <div className="status-indicator" />
          <div className="status-text">Backend disconnected</div>
          <p className="status-message">Make sure the backend is running</p>
        </div>
        <button className="retry-btn" onClick={initialize}>Retry Connection</button>
      </div>
    );
  }

  return <HomeView onStartSession={handleStartSession} onNavigate={handleNavigate} />;
}

export default App;

import { useEffect, useState, useCallback } from "react";
import { OnboardingView } from "./components/OnboardingView";
import { HomeView } from "./components/HomeView";
import { ConversationView } from "./components/ConversationView";
import { FeedbackView } from "./components/FeedbackView";
import { ProgressView } from "./components/ProgressView";
import { PresentationView } from "./components/PresentationView";
import { ResumeInterviewView } from "./components/ResumeInterviewView";
import { FundamentalsView } from "./components/FundamentalsView";
import { SocialView } from "./components/SocialView";
import { ProjectDefenseView } from "./components/ProjectDefenseView";
import { checkHealth, startSession, analyzeSession, getHomeData, FeedbackData } from "./api";

type Screen =
  | "loading"
  | "onboarding"
  | "home"
  | "conversation"
  | "feedback"
  | "progress"
  | "presentation"
  | "resume-interview"
  | "fundamentals"
  | "social"
  | "project-defense";

function App() {
  const [screen, setScreen] = useState<Screen>("loading");
  const [backendConnected, setBackendConnected] = useState(false);
  const [sessionId, setSessionId] = useState<number | null>(null);
  const [sessionMode, setSessionMode] = useState("conversation");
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
          await new Promise((r) => setTimeout(r, retryDelay));
          return attempt();
        }
        return false;
      }
    }

    const connected = await attempt();
    setBackendConnected(connected);

    if (!connected) {
      setScreen("home"); // Show home with disconnected state
      return;
    }

    // Check if onboarding is completed
    try {
      const homeData = await getHomeData();
      if (!homeData.profile.onboarding_completed) {
        setScreen("onboarding");
      } else {
        setScreen("home");
      }
    } catch {
      setScreen("home");
    }
  }, []);

  useEffect(() => {
    initialize();
  }, [initialize]);

  // ── Handlers ──

  async function handleStartSession(mode: string, topic?: string) {
    try {
      const { session_id } = await startSession(mode, topic || "");
      setSessionId(session_id);
    } catch {
      setSessionId(null);
    }
    setSessionMode(mode);
    setScreen("conversation");
  }

  async function handleEndSession() {
    // Try to analyze the session
    if (sessionId) {
      try {
        const feedback = await analyzeSession(sessionId);
        setFeedbackData(feedback);
        setScreen("feedback");
        return;
      } catch {
        // Analysis failed — go home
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
    // For now, go back to conversation to practice
    // In a full implementation, this would open the try-again flow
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

  if (screen === "onboarding") {
    return <OnboardingView onComplete={handleOnboardingComplete} />;
  }

  if (screen === "conversation") {
    return (
      <ConversationView
        sessionId={sessionId}
        mode={sessionMode}
        onEnd={handleEndSession}
      />
    );
  }

  if (screen === "feedback" && feedbackData) {
    return (
      <FeedbackView
        feedback={feedbackData}
        onTryAgain={handleTryAgain}
        onDone={handleFeedbackDone}
      />
    );
  }

  if (screen === "progress") {
    return <ProgressView onBack={() => setScreen("home")} />;
  }

  if (screen === "presentation") {
    return <PresentationView onExit={() => setScreen("home")} />;
  }

  if (screen === "resume-interview") {
    return <ResumeInterviewView onExit={() => setScreen("home")} />;
  }

  if (screen === "fundamentals") {
    return <FundamentalsView onExit={() => setScreen("home")} />;
  }

  if (screen === "social") {
    return <SocialView onExit={() => setScreen("home")} />;
  }

  if (screen === "project-defense") {
    return <ProjectDefenseView onExit={() => setScreen("home")} />;
  }

  // Home screen
  if (!backendConnected) {
    return (
      <div className="container">
        <h1>English Coach</h1>
        <p className="subtitle">Your Personal AI Speaking & Interview Coach</p>
        <div className="status-card disconnected">
          <div className="status-indicator" />
          <div className="status-text">Backend disconnected</div>
          <p className="status-message">Make sure the backend is running</p>
        </div>
        <button className="retry-btn" onClick={initialize}>
          Retry Connection
        </button>
      </div>
    );
  }

  return (
    <HomeView
      onStartSession={handleStartSession}
      onNavigate={(s) => setScreen(s as Screen)}
    />
  );
}

export default App;

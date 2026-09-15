/**
 * Onboarding View — shown on first launch.
 * Minimal wizard: Name → Goal → Level → Duration
 */

import { useState } from "react";
import { completeOnboarding } from "../api";
import { trackTelemetry } from "../telemetry";

interface OnboardingViewProps {
  onComplete: () => void;
}

type Step = 1 | 2 | 3 | 4;

export function OnboardingView({ onComplete }: OnboardingViewProps) {
  const [step, setStep] = useState<Step>(1);
  const [name, setName] = useState("");
  const [targetRole, setTargetRole] = useState("");
  const [careerGoal, setCareerGoal] = useState("");
  const [level, setLevel] = useState("intermediate");
  const [goals, setGoals] = useState<string[]>([]);
  const [duration, setDuration] = useState(15);
  const [loading, setLoading] = useState(false);

  function toggleGoal(goal: string) {
    setGoals((prev) =>
      prev.includes(goal) ? prev.filter((g) => g !== goal) : [...prev, goal]
    );
  }

  async function handleFinish() {
    setLoading(true);
    try {
      await completeOnboarding({
        name,
        career_goal: careerGoal,
        target_role: targetRole,
        current_english_level: level,
        main_goals: goals,
        preferred_practice_duration: duration,
      });
      void trackTelemetry({ event_name: "onboarding_completed", outcome: "persisted" });
      onComplete();
    } catch {
      void trackTelemetry({ event_name: "onboarding_completed", outcome: "offline" });
      // Still proceed even if backend fails
      onComplete();
    }
  }

  return (
    <div className="onboarding">
      <div className="onboarding-progress">
        {[1, 2, 3, 4].map((s) => (
          <div key={s} className={`progress-dot ${s <= step ? "active" : ""}`} />
        ))}
      </div>

      {step === 1 && (
        <div className="onboarding-step">
          <h2>Welcome to English Coach</h2>
          <p className="step-desc">Let's get to know you so I can personalize your coaching.</p>
          <label className="field-label">What's your name?</label>
          <input
            type="text"
            className="field-input"
            placeholder="Your name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            autoFocus
          />
          <button
            className="next-btn"
            onClick={() => setStep(2)}
            disabled={!name.trim()}
          >
            Next
          </button>
        </div>
      )}

      {step === 2 && (
        <div className="onboarding-step">
          <h2>Your Goals</h2>
          <p className="step-desc">What are you working toward, {name}?</p>
          <label className="field-label">Target role</label>
          <input
            type="text"
            className="field-input"
            placeholder="e.g. Software Engineer, Product Manager"
            value={targetRole}
            onChange={(e) => setTargetRole(e.target.value)}
          />
          <label className="field-label">Career goal</label>
          <input
            type="text"
            className="field-input"
            placeholder="e.g. Get hired at a top tech company"
            value={careerGoal}
            onChange={(e) => setCareerGoal(e.target.value)}
          />
          <button className="next-btn" onClick={() => setStep(3)}>
            Next
          </button>
        </div>
      )}

      {step === 3 && (
        <div className="onboarding-step">
          <h2>Your English Level</h2>
          <p className="step-desc">Be honest — I'll adapt to wherever you are.</p>
          <div className="level-options">
            {["beginner", "intermediate", "advanced"].map((l) => (
              <button
                key={l}
                className={`level-btn ${level === l ? "selected" : ""}`}
                onClick={() => setLevel(l)}
              >
                {l.charAt(0).toUpperCase() + l.slice(1)}
              </button>
            ))}
          </div>
          <label className="field-label" style={{ marginTop: "1.5rem" }}>
            What do you want to improve?
          </label>
          <div className="goal-chips">
            {["Fluency", "Grammar", "Vocabulary", "Interview skills", "Confidence", "Pronunciation"].map((g) => (
              <button
                key={g}
                className={`chip ${goals.includes(g) ? "selected" : ""}`}
                onClick={() => toggleGoal(g)}
              >
                {g}
              </button>
            ))}
          </div>
          <button className="next-btn" onClick={() => setStep(4)}>
            Next
          </button>
        </div>
      )}

      {step === 4 && (
        <div className="onboarding-step">
          <h2>Practice Time</h2>
          <p className="step-desc">How many minutes per day can you practice?</p>
          <div className="duration-options">
            {[5, 10, 15, 20, 30].map((d) => (
              <button
                key={d}
                className={`duration-btn ${duration === d ? "selected" : ""}`}
                onClick={() => setDuration(d)}
              >
                {d} min
              </button>
            ))}
          </div>
          <button
            className="next-btn finish"
            onClick={handleFinish}
            disabled={loading}
          >
            {loading ? "Setting up..." : "Start Coaching"}
          </button>
        </div>
      )}
    </div>
  );
}

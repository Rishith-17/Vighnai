import { useState, type FormEvent } from "react";
import { ArrowLeft, ArrowRight, Check, Eye, EyeOff, KeyRound, LockKeyhole, Mail, ShieldCheck, Sparkles } from "lucide-react";
import { useAuth } from "../auth/AuthProvider";

interface LoginViewProps {
  onContinueAsGuest?: () => void;
}

function readableAuthError(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message;
  return "Authentication failed. Please try again.";
}

type Mode = "signin" | "signup";
type Step = "form" | "verify";

export function LoginView(_props: LoginViewProps = {}) {
  const {
    configured,
    signInWithPassword,
    signUpWithPassword,
    verifySignupCode,
    resendSignupCode,
    sendPasswordReset,
    signInWithProvider,
  } = useAuth();

  const [mode, setMode] = useState<Mode>("signin");
  const [step, setStep] = useState<Step>("form");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(
    configured ? "" : "Authentication is not configured yet. Add the Supabase public environment values to continue.",
  );

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!email.trim()) {
      setNotice("Enter your email address.");
      return;
    }
    if (!password || password.length < 8) {
      setNotice("Use a password with at least 8 characters.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      if (mode === "signup") {
        const result = await signUpWithPassword(email.trim(), password);
        if (result.verificationRequired) {
          setStep("verify");
          setNotice(result.message ?? "Enter the code we emailed you.");
        } else if (result.message) {
          setNotice(result.message);
        }
      } else {
        const result = await signInWithPassword(email.trim(), password);
        if (result.message) setNotice(result.message);
      }
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleVerify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = code.trim();
    if (token.length < 6) {
      setNotice("Enter the 6-digit code from your email.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await verifySignupCode(email.trim(), token);
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleResend() {
    setBusy(true);
    setNotice("");
    try {
      const result = await resendSignupCode(email.trim());
      setNotice(result.message ?? "Code resent.");
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleForgotPassword() {
    if (!email.trim()) {
      setNotice("Enter your email address first, then request a reset.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      const result = await sendPasswordReset(email.trim());
      setNotice(result.message ?? "Password reset email sent.");
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleProvider(provider: "google" | "github") {
    setBusy(true);
    setNotice("");
    try {
      await signInWithProvider(provider);
    } catch (error) {
      setNotice(readableAuthError(error));
      setBusy(false);
    }
  }

  function switchMode(next: Mode) {
    setMode(next);
    setStep("form");
    setCode("");
    setPassword("");
    setNotice("");
  }

  const title =
    step === "verify" ? "Verify your email." : mode === "signup" ? "Create your account." : "Welcome back.";
  const subtitle =
    step === "verify"
      ? `Enter the 6-digit code we sent to ${email.trim()}.`
      : mode === "signup"
        ? "Sign up with your email and a password. We'll email a code to verify it's you."
        : "Sign in with your email and password.";

  return (
    <main className="login-page">
      <section className="login-story" aria-label="About Vighnai">
        <div className="login-brand"><span className="login-brand-mark">V</span><span>Vighnai</span></div>
        <div className="login-story-copy">
          <p className="login-eyebrow">Your speaking studio</p>
          <h1>Speak with<br /><em>presence</em></h1>
          <p>Build a voice that carries from your next conversation to your biggest opportunity.</p>
        </div>
        <div className="login-story-promise">
          <span className="login-promise-icon"><Sparkles size={18} /></span>
          <div><strong>Practice that feels personal</strong><span>Guided formats for every important moment.</span></div>
        </div>
      </section>

      <section className="login-entry" aria-labelledby="login-title">
        <div className="login-entry-top"><span className="login-entry-status"><span /> Private &amp; secure</span><span className="login-entry-step">01 / 01</span></div>
        <div className="login-card">
          <p className="login-eyebrow">Welcome to Vighnai</p>
          <h2 id="login-title">{title}</h2>
          <p className="login-subtitle">{subtitle}</p>

          {step === "verify" ? (
            <form className="login-form" onSubmit={handleVerify}>
              <label className="login-label" htmlFor="login-code">6-digit code</label>
              <div className="login-input-wrap"><KeyRound size={17} aria-hidden="true" /><input id="login-code" inputMode="numeric" autoComplete="one-time-code" placeholder="123456" maxLength={6} value={code} disabled={busy} onChange={(event) => setCode(event.target.value.replace(/[^0-9]/g, ""))} /></div>
              <button className="login-primary-action" type="submit" disabled={busy}>{busy ? "Verifying..." : "Verify & continue"} {!busy && <ArrowRight size={17} />}</button>
              <button type="button" className="login-guest-action" disabled={busy} onClick={() => void handleResend()}>Resend code <ArrowRight size={16} /></button>
              <button type="button" className="login-guest-action" disabled={busy} onClick={() => switchMode("signin")}><ArrowLeft size={16} /> Back to sign in</button>
            </form>
          ) : (
            <form className="login-form" onSubmit={handleSubmit}>
              <label className="login-label" htmlFor="login-email">Email address</label>
              <div className="login-input-wrap"><Mail size={17} aria-hidden="true" /><input id="login-email" type="email" autoComplete="email" placeholder="you@example.com" value={email} disabled={busy || !configured} onChange={(event) => setEmail(event.target.value)} /></div>

              <div className="login-password-label">
                <label className="login-label" htmlFor="login-password">Password</label>
                {mode === "signin" && (
                  <button type="button" disabled={busy || !configured} onClick={() => void handleForgotPassword()}>Forgot password?</button>
                )}
              </div>
              <div className="login-input-wrap">
                <LockKeyhole size={17} aria-hidden="true" />
                <input id="login-password" type={showPassword ? "text" : "password"} autoComplete={mode === "signup" ? "new-password" : "current-password"} placeholder={mode === "signup" ? "Create a password (8+ characters)" : "Enter your password"} value={password} minLength={8} disabled={busy || !configured} onChange={(event) => setPassword(event.target.value)} />
                <button type="button" className="login-visibility" disabled={busy} onClick={() => setShowPassword((v) => !v)} aria-label={showPassword ? "Hide password" : "Show password"}>{showPassword ? <EyeOff size={17} /> : <Eye size={17} />}</button>
              </div>

              <button className="login-primary-action" type="submit" disabled={busy || !configured}>{busy ? "Please wait..." : mode === "signup" ? "Create account" : "Sign in"} {!busy && <ArrowRight size={17} />}</button>
            </form>
          )}

          <p className="login-notice" aria-live="polite">{notice}</p>

          {step === "form" && (
            <>
              <button className="login-guest-action" type="button" disabled={busy || !configured} onClick={() => switchMode(mode === "signup" ? "signin" : "signup")}>
                {mode === "signup" ? "Already have an account? Sign in" : "New here? Create an account"} <ArrowRight size={16} />
              </button>
              <div className="login-divider"><span /> <b>or</b> <span /></div>
              <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("google")}><span className="login-provider-mark">G</span> Continue with Google</button>
              <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("github")}><span className="login-provider-mark">GH</span> Continue with GitHub</button>
            </>
          )}
        </div>
        <div className="login-trust-row"><ShieldCheck size={16} /><span>Your practice data is available only after secure sign-in.</span></div>
        <p className="login-terms">By continuing, you agree to the Terms of Use and Privacy Policy.</p>
      </section>
      <div className="login-benefit-strip" aria-label="Vighnai benefits"><span><Check size={15} /> Practice with purpose</span><span><Check size={15} /> Clear next steps</span><span><Check size={15} /> Your progress, together</span></div>
    </main>
  );
}

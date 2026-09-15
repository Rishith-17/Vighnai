import { useState, type FormEvent } from "react";
import { ArrowRight, Check, Eye, EyeOff, LockKeyhole, Mail, ShieldCheck, Sparkles } from "lucide-react";
import { useAuth } from "../auth/AuthProvider";

interface LoginViewProps {
  onContinueAsGuest?: () => void;
}

function readableAuthError(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message;
  return "Authentication failed. Please try again.";
}

export function LoginView(_props: LoginViewProps = {}) {
  const {
    configured,
    sendPasswordReset,
    signInWithPassword,
    signInWithProvider,
    signUpWithPassword,
  } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [creatingAccount, setCreatingAccount] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(
    configured ? "" : "Authentication is not configured yet. Add the Supabase public environment values to continue.",
  );

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!email.trim() || !password) {
      setNotice("Enter your email address and password.");
      return;
    }
    if (password.length < 8) {
      setNotice("Use a password with at least 8 characters.");
      return;
    }

    setBusy(true);
    setNotice("");
    try {
      const result = creatingAccount
        ? await signUpWithPassword(email.trim(), password)
        : await signInWithPassword(email.trim(), password);
      if (result.message) setNotice(result.message);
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

  async function handlePasswordReset() {
    if (!email.trim()) {
      setNotice("Enter your email address first, then request a password reset.");
      return;
    }
    setBusy(true);
    try {
      const result = await sendPasswordReset(email.trim());
      setNotice(result.message ?? "Password reset instructions sent.");
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page">
      <section className="login-story" aria-label="About Eloquence">
        <div className="login-brand"><span className="login-brand-mark">E</span><span>eloquence</span></div>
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
          <p className="login-eyebrow">Welcome to eloquence</p>
          <h2 id="login-title">{creatingAccount ? "Create your account." : "Welcome back."}</h2>
          <p className="login-subtitle">Sign in to keep your practice, reports, and progress together.</p>

          <form className="login-form" onSubmit={handleSubmit}>
            <label className="login-label" htmlFor="login-email">Email address</label>
            <div className="login-input-wrap"><Mail size={17} aria-hidden="true" /><input id="login-email" type="email" autoComplete="email" placeholder="you@example.com" value={email} disabled={busy || !configured} onChange={(event) => setEmail(event.target.value)} /></div>
            <div className="login-password-label"><label className="login-label" htmlFor="login-password">Password</label><button type="button" disabled={busy || !configured} onClick={() => void handlePasswordReset()}>Forgot password?</button></div>
            <div className="login-input-wrap"><LockKeyhole size={17} aria-hidden="true" /><input id="login-password" type={showPassword ? "text" : "password"} autoComplete={creatingAccount ? "new-password" : "current-password"} placeholder="Enter your password" value={password} minLength={8} disabled={busy || !configured} onChange={(event) => setPassword(event.target.value)} /><button type="button" className="login-visibility" disabled={busy} onClick={() => setShowPassword((visible) => !visible)} aria-label={showPassword ? "Hide password" : "Show password"}>{showPassword ? <EyeOff size={17} /> : <Eye size={17} />}</button></div>
            <button className="login-primary-action" type="submit" disabled={busy || !configured}>{busy ? "Please wait..." : creatingAccount ? "Create account" : "Continue securely"} {!busy && <ArrowRight size={17} />}</button>
          </form>

          <p className="login-notice" aria-live="polite">{notice}</p>
          <button className="login-guest-action" type="button" disabled={busy || !configured} onClick={() => { setCreatingAccount((value) => !value); setNotice(""); }}>{creatingAccount ? "Already have an account? Sign in" : "New here? Create an account"} <ArrowRight size={16} /></button>
          <div className="login-divider"><span /> <b>or</b> <span /></div>
          <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("google")}><span className="login-provider-mark">G</span> Continue with Google</button>
          <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("github")}><span className="login-provider-mark">GH</span> Continue with GitHub</button>
        </div>
        <div className="login-trust-row"><ShieldCheck size={16} /><span>Your practice data is available only after secure sign-in.</span></div>
        <p className="login-terms">By continuing, you agree to the Terms of Use and Privacy Policy.</p>
      </section>
      <div className="login-benefit-strip" aria-label="Eloquence benefits"><span><Check size={15} /> Practice with purpose</span><span><Check size={15} /> Clear next steps</span><span><Check size={15} /> Your progress, together</span></div>
    </main>
  );
}

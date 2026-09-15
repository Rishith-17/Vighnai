import { useState, type FormEvent } from "react";
import { ArrowLeft, ArrowRight, Check, KeyRound, Mail, ShieldCheck, Sparkles } from "lucide-react";
import { useAuth } from "../auth/AuthProvider";

interface LoginViewProps {
  onContinueAsGuest?: () => void;
}

function readableAuthError(error: unknown): string {
  if (error instanceof Error && error.message.trim()) return error.message;
  return "Authentication failed. Please try again.";
}

export function LoginView(_props: LoginViewProps = {}) {
  const { configured, sendEmailOtp, verifyEmailOtp, signInWithProvider } = useAuth();
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<"email" | "code">("email");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(
    configured ? "" : "Authentication is not configured yet. Add the Supabase public environment values to continue.",
  );

  async function handleSendCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!email.trim()) {
      setNotice("Enter your email address.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      const result = await sendEmailOtp(email.trim());
      setStep("code");
      if (result.message) setNotice(result.message);
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  async function handleVerifyCode(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = code.trim();
    if (token.length < 6) {
      setNotice("Enter the 6-digit code from your email.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      const result = await verifyEmailOtp(email.trim(), token);
      if (result.message) setNotice(result.message);
    } catch (error) {
      setNotice(readableAuthError(error));
    } finally {
      setBusy(false);
    }
  }

  function resetToEmail() {
    setStep("email");
    setCode("");
    setNotice("");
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
          <h2 id="login-title">{step === "email" ? "Sign in or sign up." : "Enter your code."}</h2>
          <p className="login-subtitle">
            {step === "email"
              ? "We'll email you a one-time code. No password to remember."
              : `We sent a 6-digit code to ${email.trim()}.`}
          </p>

          {step === "email" ? (
            <form className="login-form" onSubmit={handleSendCode}>
              <label className="login-label" htmlFor="login-email">Email address</label>
              <div className="login-input-wrap"><Mail size={17} aria-hidden="true" /><input id="login-email" type="email" autoComplete="email" placeholder="you@example.com" value={email} disabled={busy || !configured} onChange={(event) => setEmail(event.target.value)} /></div>
              <button className="login-primary-action" type="submit" disabled={busy || !configured}>{busy ? "Sending..." : "Send code"} {!busy && <ArrowRight size={17} />}</button>
            </form>
          ) : (
            <form className="login-form" onSubmit={handleVerifyCode}>
              <label className="login-label" htmlFor="login-code">6-digit code</label>
              <div className="login-input-wrap"><KeyRound size={17} aria-hidden="true" /><input id="login-code" inputMode="numeric" autoComplete="one-time-code" placeholder="123456" maxLength={6} value={code} disabled={busy} onChange={(event) => setCode(event.target.value.replace(/[^0-9]/g, ""))} /></div>
              <button className="login-primary-action" type="submit" disabled={busy}>{busy ? "Verifying..." : "Verify & continue"} {!busy && <ArrowRight size={17} />}</button>
              <button className="login-guest-action" type="button" disabled={busy} onClick={resetToEmail}><ArrowLeft size={16} /> Use a different email</button>
            </form>
          )}

          <p className="login-notice" aria-live="polite">{notice}</p>
          <div className="login-divider"><span /> <b>or</b> <span /></div>
          <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("google")}><span className="login-provider-mark">G</span> Continue with Google</button>
          <button className="login-provider" type="button" disabled={busy || !configured} onClick={() => void handleProvider("github")}><span className="login-provider-mark">GH</span> Continue with GitHub</button>
        </div>
        <div className="login-trust-row"><ShieldCheck size={16} /><span>Your practice data is available only after secure sign-in.</span></div>
        <p className="login-terms">By continuing, you agree to the Terms of Use and Privacy Policy.</p>
      </section>
      <div className="login-benefit-strip" aria-label="Vighnai benefits"><span><Check size={15} /> Practice with purpose</span><span><Check size={15} /> Clear next steps</span><span><Check size={15} /> Your progress, together</span></div>
    </main>
  );
}

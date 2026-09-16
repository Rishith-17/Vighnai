import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  ArrowLeft,
  Award,
  BadgeCheck,
  Briefcase,
  Check,
  GraduationCap,
  Heart,
  LogOut,
  Plus,
  Sparkles,
  Target,
  TrendingUp,
  X,
} from "lucide-react";
import { getProfile, updateProfile, type UserProfile } from "../api";
import { useAuth } from "../auth/AuthProvider";

interface ProfileViewProps {
  onBack: () => void;
}

const LEVELS = ["beginner", "intermediate", "advanced", "fluent"] as const;

function initialsFrom(name: string, email: string): string {
  const source = name.trim() || email.trim();
  if (!source) return "V";
  const parts = source.split(/[\s@.]+/).filter(Boolean);
  const letters = parts.slice(0, 2).map((p) => p[0]?.toUpperCase() ?? "");
  return letters.join("") || "V";
}

function TagField({
  label,
  icon,
  values,
  placeholder,
  disabled,
  onChange,
}: {
  label: string;
  icon: React.ReactNode;
  values: string[];
  placeholder: string;
  disabled?: boolean;
  onChange: (next: string[]) => void;
}) {
  const [draft, setDraft] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  function add() {
    const value = draft.trim();
    if (!value) return;
    if (values.some((v) => v.toLowerCase() === value.toLowerCase())) {
      setDraft("");
      return;
    }
    if (values.length >= 10) return;
    onChange([...values, value]);
    setDraft("");
  }

  function handleKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      add();
    } else if (event.key === "Backspace" && !draft && values.length) {
      onChange(values.slice(0, -1));
    }
  }

  return (
    <div className="profile-field">
      <label className="profile-label">{icon} {label}</label>
      <div className="profile-chips" onClick={() => inputRef.current?.focus()}>
        {values.map((value) => (
          <span className="profile-chip" key={value}>
            {value}
            <button type="button" aria-label={`Remove ${value}`} disabled={disabled} onClick={() => onChange(values.filter((v) => v !== value))}><X size={13} /></button>
          </span>
        ))}
        {values.length < 10 && (
          <input
            ref={inputRef}
            className="profile-chip-input"
            value={draft}
            disabled={disabled}
            placeholder={values.length ? "Add another…" : placeholder}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={handleKey}
            onBlur={add}
          />
        )}
      </div>
    </div>
  );
}

export function ProfileView({ onBack }: ProfileViewProps) {
  const { user, signOut } = useAuth();
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [form, setForm] = useState<UserProfile | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [signingOut, setSigningOut] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const data = await getProfile();
        if (!active) return;
        setProfile(data);
        setForm(data);
      } catch {
        if (active) setNotice("We couldn't load your profile. Please try again.");
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => { active = false; };
  }, []);

  const email = user?.email ?? "";
  const dirty = useMemo(() => JSON.stringify(profile) !== JSON.stringify(form), [profile, form]);

  function set<K extends keyof UserProfile>(key: K, value: UserProfile[K]) {
    setForm((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  async function handleSave() {
    if (!form) return;
    if (!form.name.trim()) {
      setNotice("Please enter your name.");
      return;
    }
    setSaving(true);
    setNotice("");
    try {
      await updateProfile({
        name: form.name.trim(),
        education: form.education.trim(),
        career_goal: form.career_goal.trim(),
        target_role: form.target_role.trim(),
        current_english_level: form.current_english_level,
        main_goals: form.main_goals,
        interests: form.interests,
        preferred_practice_duration: form.preferred_practice_duration,
      });
      setProfile(form);
      setNotice("Saved.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Failed to save.");
    } finally {
      setSaving(false);
    }
  }

  async function handleSignOut() {
    setSigningOut(true);
    try {
      await signOut();
    } catch {
      setSigningOut(false);
      setNotice("Sign out failed. Please try again.");
    }
  }

  if (loading || !form) {
    return (
      <main className="profile-page">
        <header className="profile-topbar">
          <button className="profile-back" onClick={onBack}><ArrowLeft size={18} /> Back</button>
          <span className="profile-brand"><span className="profile-brand-mark">V</span> Vighnai</span>
          <span />
        </header>
        <div className="profile-loading"><Sparkles size={18} /> Loading your profile…</div>
      </main>
    );
  }

  const initials = initialsFrom(form.name, email);
  const strengths = form.strengths ?? [];
  const weaknesses = form.weaknesses ?? [];

  return (
    <main className="profile-page">
      <header className="profile-topbar">
        <button className="profile-back" onClick={onBack}><ArrowLeft size={18} /> Back</button>
        <span className="profile-brand"><span className="profile-brand-mark">V</span> Vighnai</span>
        <button className="profile-signout-top" onClick={() => void handleSignOut()} disabled={signingOut}>
          <LogOut size={16} /> {signingOut ? "Signing out…" : "Sign out"}
        </button>
      </header>

      <section className="profile-hero">
        <div className="profile-avatar" aria-hidden="true">{initials}</div>
        <div className="profile-hero-copy">
          <span className="profile-kicker">Your profile</span>
          <h1>{form.name.trim() || "Welcome"}</h1>
          <p className="profile-email">{email}</p>
          <div className="profile-badges">
            <span className="profile-badge"><BadgeCheck size={14} /> {form.current_english_level}</span>
            <span className="profile-badge subtle"><Sparkles size={14} /> {form.preferred_practice_duration} min / day</span>
            {form.onboarding_completed && <span className="profile-badge subtle"><Check size={14} /> Onboarded</span>}
          </div>
        </div>
      </section>

      <div className="profile-body">
        <section className="profile-card">
          <div className="profile-card-head"><GraduationCap size={18} /><div><h2>About you</h2><p>Your coach uses this to personalize every session.</p></div></div>
          <div className="profile-field">
            <label className="profile-label" htmlFor="pf-name"><Award size={15} /> Full name</label>
            <input id="pf-name" className="profile-input" value={form.name} maxLength={120} placeholder="Your name" onChange={(e) => set("name", e.target.value)} />
          </div>
          <div className="profile-field">
            <label className="profile-label" htmlFor="pf-edu"><GraduationCap size={15} /> Education / background</label>
            <input id="pf-edu" className="profile-input" value={form.education} maxLength={300} placeholder="e.g. B.Tech, final year" onChange={(e) => set("education", e.target.value)} />
          </div>
          <div className="profile-field">
            <label className="profile-label" htmlFor="pf-level"><TrendingUp size={15} /> English level</label>
            <select id="pf-level" className="profile-select" value={form.current_english_level} onChange={(e) => set("current_english_level", e.target.value)}>
              {LEVELS.map((l) => <option key={l} value={l}>{l[0].toUpperCase() + l.slice(1)}</option>)}
            </select>
          </div>
        </section>

        <section className="profile-card">
          <div className="profile-card-head"><Target size={18} /><div><h2>Your goals</h2><p>What you're working toward.</p></div></div>
          <div className="profile-field">
            <label className="profile-label" htmlFor="pf-career"><Briefcase size={15} /> Career goal</label>
            <input id="pf-career" className="profile-input" value={form.career_goal} maxLength={300} placeholder="e.g. Land a product role" onChange={(e) => set("career_goal", e.target.value)} />
          </div>
          <div className="profile-field">
            <label className="profile-label" htmlFor="pf-role"><Target size={15} /> Target role</label>
            <input id="pf-role" className="profile-input" value={form.target_role} maxLength={200} placeholder="e.g. Software Engineer" onChange={(e) => set("target_role", e.target.value)} />
          </div>
          <TagField label="Focus areas" icon={<Sparkles size={15} />} values={form.main_goals} placeholder="e.g. interviews, fluency" onChange={(v) => set("main_goals", v)} disabled={saving} />
          <TagField label="Interests" icon={<Heart size={15} />} values={form.interests} placeholder="e.g. cricket, startups" onChange={(v) => set("interests", v)} disabled={saving} />
        </section>

        <section className="profile-card">
          <div className="profile-card-head"><Sparkles size={18} /><div><h2>Practice preference</h2><p>How much time you like to spend.</p></div></div>
          <div className="profile-field">
            <label className="profile-label">Daily practice: <strong>{form.preferred_practice_duration} min</strong></label>
            <input type="range" className="profile-range" min={5} max={60} step={5} value={form.preferred_practice_duration} onChange={(e) => set("preferred_practice_duration", Number(e.target.value))} />
            <div className="profile-range-scale"><span>5</span><span>30</span><span>60</span></div>
          </div>
        </section>

        {(strengths.length > 0 || weaknesses.length > 0) && (
          <section className="profile-card">
            <div className="profile-card-head"><TrendingUp size={18} /><div><h2>Coach insights</h2><p>Learned from your completed practice.</p></div></div>
            {strengths.length > 0 && <div className="profile-field"><label className="profile-label"><Check size={15} /> Strengths</label><div className="profile-chips readonly">{strengths.map((s) => <span className="profile-chip static positive" key={s}>{s}</span>)}</div></div>}
            {weaknesses.length > 0 && <div className="profile-field"><label className="profile-label"><Plus size={15} /> Areas to improve</label><div className="profile-chips readonly">{weaknesses.map((w) => <span className="profile-chip static" key={w}>{w}</span>)}</div></div>}
          </section>
        )}

        <section className="profile-card profile-account">
          <div className="profile-card-head"><BadgeCheck size={18} /><div><h2>Account</h2><p>Signed in as {email || "your account"}.</p></div></div>
          <button className="profile-signout" onClick={() => void handleSignOut()} disabled={signingOut}>
            <LogOut size={17} /> {signingOut ? "Signing out…" : "Sign out"}
          </button>
        </section>
      </div>

      <div className={`profile-savebar${dirty || notice ? " is-active" : ""}`}>
        <span className="profile-save-note" aria-live="polite">{notice || (dirty ? "You have unsaved changes." : "All changes saved.")}</span>
        <button className="profile-save" onClick={() => void handleSave()} disabled={saving || !dirty}>
          {saving ? "Saving…" : "Save changes"} <Check size={16} />
        </button>
      </div>
    </main>
  );
}

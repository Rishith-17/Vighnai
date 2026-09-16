import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type PropsWithChildren,
} from "react";
import type { Provider, Session, User } from "@supabase/supabase-js";
import { isSupabaseConfigured, requireSupabase, supabase } from "../lib/supabase";

interface AuthResult {
  message?: string;
}

interface SignUpResult {
  verificationRequired: boolean;
  message?: string;
}

interface AuthContextValue {
  configured: boolean;
  loading: boolean;
  session: Session | null;
  user: User | null;
  signInWithPassword: (email: string, password: string) => Promise<AuthResult>;
  signUpWithPassword: (email: string, password: string) => Promise<SignUpResult>;
  verifySignupCode: (email: string, token: string) => Promise<AuthResult>;
  resendSignupCode: (email: string) => Promise<AuthResult>;
  sendPasswordReset: (email: string) => Promise<AuthResult>;
  signInWithProvider: (provider: Extract<Provider, "google" | "github">) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function authRedirectUrl(): string {
  return `${window.location.origin}/auth/callback`;
}

export function AuthProvider({ children }: PropsWithChildren) {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(isSupabaseConfigured);

  useEffect(() => {
    if (!supabase) {
      setLoading(false);
      return;
    }

    let active = true;
    void supabase.auth.getSession().then(({ data, error }) => {
      if (!active) return;
      if (error) console.error("Unable to restore the authentication session.");
      setSession(data.session ?? null);
      setLoading(false);
    });

    const { data: listener } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      if (!active) return;
      setSession(nextSession);
      setLoading(false);
      if (nextSession && window.location.pathname === "/auth/callback") {
        window.history.replaceState({}, document.title, "/");
      }
    });

    return () => {
      active = false;
      listener.subscription.unsubscribe();
    };
  }, []);

  const value = useMemo<AuthContextValue>(() => ({
    configured: isSupabaseConfigured,
    loading,
    session,
    user: session?.user ?? null,
    async signInWithPassword(email, password) {
      const { error } = await requireSupabase().auth.signInWithPassword({ email, password });
      if (error) throw error;
      return {};
    },
    async signUpWithPassword(email, password) {
      // Create the account with the chosen password. When email confirmation is
      // enabled, Supabase returns no session yet and emails a 6-digit code
      // (template must include {{ .Token }}). The password is already stored, so
      // after verification the user logs in with email + password from then on.
      const { data, error } = await requireSupabase().auth.signUp({
        email,
        password,
        options: { emailRedirectTo: authRedirectUrl() },
      });
      if (error) throw error;
      if (data.session) {
        return { verificationRequired: false, message: "Account created. You're signed in." };
      }
      return {
        verificationRequired: true,
        message: "We emailed you a 6-digit code. Enter it to verify your account.",
      };
    },
    async verifySignupCode(email, token) {
      // Confirms the new account and signs the user in. Their password is now
      // active for all future logins.
      const { error } = await requireSupabase().auth.verifyOtp({ email, token, type: "signup" });
      if (error) throw error;
      return {};
    },
    async resendSignupCode(email) {
      const { error } = await requireSupabase().auth.resend({
        type: "signup",
        email,
        options: { emailRedirectTo: authRedirectUrl() },
      });
      if (error) throw error;
      return { message: "A new code is on its way to your email." };
    },
    async sendPasswordReset(email) {
      const { error } = await requireSupabase().auth.resetPasswordForEmail(email, {
        redirectTo: authRedirectUrl(),
      });
      if (error) throw error;
      return { message: "If that account exists, a password reset email was sent." };
    },
    async signInWithProvider(provider) {
      const { error } = await requireSupabase().auth.signInWithOAuth({
        provider,
        options: { redirectTo: authRedirectUrl() },
      });
      if (error) throw error;
    },
    async signOut() {
      const { error } = await requireSupabase().auth.signOut();
      if (error) throw error;
    },
  }), [loading, session]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth must be used inside AuthProvider");
  return context;
}

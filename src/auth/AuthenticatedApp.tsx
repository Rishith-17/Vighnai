import App from "../App";
import { LoginView } from "../components/LoginView";
import { useAuth } from "./AuthProvider";

export function AuthenticatedApp() {
  const { loading, session } = useAuth();

  if (loading) {
    return (
      <div className="container">
        <h1>English Coach</h1>
        <p className="subtitle">Restoring your secure session...</p>
        <div className="status-card checking">
          <div className="status-indicator" />
          <div className="status-text">Checking sign-in</div>
        </div>
      </div>
    );
  }

  return session ? <App /> : <LoginView />;
}

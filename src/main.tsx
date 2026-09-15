import React from "react";
import ReactDOM from "react-dom/client";
import { AuthenticatedApp } from "./auth/AuthenticatedApp";
import { AuthProvider } from "./auth/AuthProvider";
import "./styles.css";
import "./styles.desktop.css";
import "./styles.mobile.css";
import "./styles.login.desktop.css";
import "./styles.login.mobile.css";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <AuthProvider>
      <AuthenticatedApp />
    </AuthProvider>
  </React.StrictMode>
);

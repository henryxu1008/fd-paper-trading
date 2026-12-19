import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../store/auth";
import { PasswordForm } from "./PasswordForm";

export default function Recover() {
  const { state } = useLocation();
  const signedIn = useAuth(auth => !!auth.token);
  if (signedIn) return <Navigate to="/security" replace />;
  return <div className="auth-page"><PasswordForm recover email={state?.email} /></div>;
}

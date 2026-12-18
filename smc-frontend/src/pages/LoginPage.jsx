import { useState } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import PasswordField from "../components/PasswordField.jsx";
import { useAuth } from "../context/auth.js";
import { api, forgotPassword, resetPassword } from "../api/client.js";

export default function LoginPage() {
  const { login, isAuthenticated } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const redirectTo = location.state?.from || "/";
  const justRegistered = Boolean(location.state?.registered);
  const [email, setEmail] = useState(location.state?.email || "");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [step, setStep] = useState(location.state?.verify ? "verify" : "login");
  const [code, setCode] = useState("");
  const [newPw, setNewPw] = useState("");
  const [devCode, setDevCode] = useState(location.state?.devCode || "");
  const [info, setInfo] = useState(location.state?.message || "");
  const [busy, setBusy] = useState(false);

  async function verifyEmail(e) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const res = await api("/verify-email", { method: "POST", body: JSON.stringify({ email, code }) });
      setCode("");
      setDevCode("");
      if (password) {
        await login(email, password);
        navigate(redirectTo);
        return;
      }
      setInfo(`${res.message} Sign in to continue.`);
      setStep("login");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function resendCode() {
    setError("");
    try {
      const res = await api("/resend-verification", { method: "POST", body: JSON.stringify({ email }) });
      if (res.dev_code) setDevCode(res.dev_code);
      setInfo(res.message);
    } catch (err) {
      setError(err.message);
    }
  }

  if (isAuthenticated) return <Navigate to={redirectTo} replace />;

  async function handleLogin(e) {
    e.preventDefault();
    setError("");
    try {
      await login(email, password);
      navigate(redirectTo);
    } catch (err) {
      if (err.status === 403 && err.body?.status === "banned") {
        setError("Account suspended.");
      } else if (err.status === 403 && err.body?.status === "unverified") {
        setInfo(err.message);
        setStep("verify");
      } else {
        setError(err.message);
      }
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4">
      <div className="w-full max-w-md rounded-lg border border-slate-700 bg-slate-900 p-8">
        <h1 className="mb-2 text-xl font-semibold text-white">Sign in</h1>
        <p className="mb-6 text-sm text-slate-400">SmartFlow AI — SMC/ICT predictions</p>
        {(info || (justRegistered && step === "login")) && (
          <p className="mb-4 rounded-md border border-emerald-700/60 bg-emerald-950/40 px-3 py-2 text-sm text-emerald-200">
            {info || "Account created. Sign in to start analyzing."}
          </p>
        )}

        {step === "verify" && (
          <form onSubmit={verifyEmail}>
            <p className="mb-3 text-sm text-slate-300">
              Enter the 6-digit code we sent to <strong>{email || "your email"}</strong>. Check spam if you can&apos;t find it.
            </p>
            {!location.state?.email && (
              <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email"
                className="mb-3 w-full rounded-md border border-slate-600 bg-slate-950 px-3 py-2 text-sm" />
            )}
            {devCode && (
              <p className="mb-3 rounded bg-amber-950/50 p-2 text-sm text-amber-200">
                Dev code (SMTP off): <strong>{devCode}</strong>
              </p>
            )}
            <input value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} inputMode="numeric"
              autoComplete="one-time-code" placeholder="6-digit code" maxLength={6}
              className="mb-3 w-full rounded-md border border-slate-600 bg-slate-950 px-3 py-2 text-center text-lg tracking-[0.4em]" />
            {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
            <button type="submit" disabled={busy || code.length !== 6}
              className="w-full rounded-md bg-sky-600 py-2 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-50">
              {busy ? "Checking…" : "Confirm email"}
            </button>
            <div className="mt-3 flex justify-between text-sm">
              <button type="button" onClick={resendCode} className="text-sky-400">Send a new code</button>
              <button type="button" onClick={() => { setStep("login"); setError(""); }} className="text-slate-400">Back to sign in</button>
            </div>
          </form>
        )}

        {step === "login" && (
          <form onSubmit={handleLogin}>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="Email"
              className="mb-3 w-full rounded-md border border-slate-600 bg-slate-950 px-3 py-2 text-sm"
            />
            <PasswordField value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Password" autoComplete="current-password" />
            {error && <p className="mb-3 text-sm text-red-400">{error}</p>}
            <button type="submit" className="w-full rounded-md bg-sky-600 py-2 text-sm font-medium text-white hover:bg-sky-500">
              Sign in
            </button>
            <button type="button" onClick={() => setStep("forgot1")} className="mt-3 w-full text-sm text-sky-400">
              Forgot password?
            </button>
          <p className="mt-4 text-center text-sm text-slate-400">
            No account? <Link to="/register" className="text-sky-400">Create one</Link>
          </p>
          <p className="mt-2 text-center text-sm">
            <Link to="/" className="text-slate-500 hover:text-sky-400">← Back to currency list</Link>
          </p>
          </form>
        )}

        {step === "forgot1" && (
          <div>
            <p className="mb-3 text-sm text-slate-400">Enter your email for a 6-digit reset code.</p>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="Email"
              className="mb-3 w-full rounded-md border border-slate-600 bg-slate-950 px-3 py-2 text-sm"
            />
            <button
              type="button"
              onClick={async () => {
                setError("");
                try {
                  const res = await forgotPassword(email);
                  if (res.dev_code) setDevCode(res.dev_code);
                  setStep("forgot2");
                } catch (err) {
                  setError(err.message);
                }
              }}
              className="w-full rounded-md bg-sky-600 py-2 text-sm text-white"
            >
              Send reset code
            </button>
            <button type="button" onClick={() => setStep("login")} className="mt-3 w-full text-sm text-sky-400">
              Back
            </button>
          </div>
        )}

        {step === "forgot2" && (
          <div>
            {devCode && (
              <p className="mb-3 rounded bg-amber-950/50 p-2 text-sm text-amber-200">
                Dev code (SMTP off): <strong>{devCode}</strong>
              </p>
            )}
            <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="6-digit code" maxLength={6} className="mb-3 w-full rounded-md border border-slate-600 bg-slate-950 px-3 py-2 text-sm" />
            <PasswordField value={newPw} onChange={(e) => setNewPw(e.target.value)} placeholder="New password" autoComplete="new-password" />
            <button
              type="button"
              onClick={async () => {
                setError("");
                try {
                  await resetPassword(email, code, newPw);
                  setStep("login");
                } catch (err) {
                  setError(err.message);
                }
              }}
              className="w-full rounded-md bg-sky-600 py-2 text-sm text-white"
            >
              Reset password
            </button>
          </div>
        )}

        {error && step !== "login" && step !== "verify" && <p className="mt-3 text-sm text-red-400">{error}</p>}
      </div>
    </div>
  );
}

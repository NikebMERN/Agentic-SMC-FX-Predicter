import { useAuth } from "../context/auth.js";

/** Signed-in users with prediction access (no admin approval step). */
export default function ApprovedRoute({ children }) {
  const { profile } = useAuth();
  const status = profile?.status;

  if (status === "banned") {
    return (
      <div className="rounded-lg border border-red-800 bg-red-950/40 p-6 text-center text-red-200">
        Your account is suspended. Contact support.
      </div>
    );
  }

  return children;
}

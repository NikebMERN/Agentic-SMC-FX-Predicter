import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../context/auth.js";
import NotificationBell from "./NotificationBell.jsx";

const LINKS = [
  ["/", "Markets", true],
  ["/predict", "Analyze"],
  ["/history", "History"],
  ["/performance", "Performance"],
  ["/feedback", "My trades"],
  ["/alerts", "Alerts"],
  ["/telegram", "Telegram"],
  ["/settings", "Settings"],
];

function linkClass({ isActive }) {
  return `rounded-md px-2.5 py-1.5 transition ${
    isActive ? "bg-slate-800 text-white" : "text-slate-300 hover:bg-slate-800/60 hover:text-white"
  }`;
}

export default function PublicLayout() {
  const { isAuthenticated, profile, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [open, setOpen] = useState(false);

  useEffect(() => setOpen(false), [location.pathname]);

  async function handleLogout() {
    await logout();
    navigate("/");
  }

  const quota = profile?.signals_remaining ?? 0;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-40 border-b border-slate-800 bg-slate-900/95 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center gap-3 px-4 py-2.5">
          <Link to="/" className="text-lg font-semibold text-sky-400">
            SmartFlow AI
          </Link>
          {isAuthenticated ? (
            <>
              <nav className="ml-4 hidden items-center gap-1 text-sm lg:flex">
                {LINKS.map(([to, label, end]) => (
                  <NavLink key={to} to={to} end={end} className={linkClass}>
                    {label}
                  </NavLink>
                ))}
              </nav>
              <div className="ml-auto flex items-center gap-2 text-sm">
                <Link
                  to="/settings"
                  title="Predictions left. Ask for more in Settings."
                  className={`rounded-full border px-2.5 py-1 text-xs ${
                    quota > 3 ? "border-slate-700 text-slate-300" : "border-amber-600 text-amber-300"
                  }`}
                >
                  {quota} left
                </Link>
                <NotificationBell />
                <button type="button" onClick={handleLogout} className="hidden text-slate-400 hover:text-white lg:inline">
                  Log out
                </button>
                <button
                  type="button"
                  aria-label="Menu"
                  aria-expanded={open}
                  onClick={() => setOpen((v) => !v)}
                  className="rounded-md border border-slate-700 px-2.5 py-1 lg:hidden"
                >
                  {open ? "Close" : "Menu"}
                </button>
              </div>
            </>
          ) : (
            <nav className="ml-auto flex items-center gap-2 text-sm">
              <Link to="/login" className="rounded-md border border-slate-600 px-3 py-1 hover:border-sky-500">
                Sign in
              </Link>
              <Link to="/register" className="rounded-md bg-sky-600 px-3 py-1 text-white hover:bg-sky-500">
                Register
              </Link>
            </nav>
          )}
        </div>
        {isAuthenticated && open && (
          <nav className="border-t border-slate-800 px-4 py-2 lg:hidden">
            <div className="grid grid-cols-2 gap-1 text-sm">
              {LINKS.map(([to, label, end]) => (
                <NavLink key={to} to={to} end={end} className={linkClass}>
                  {label}
                </NavLink>
              ))}
            </div>
            <div className="mt-2 flex items-center justify-between border-t border-slate-800 pt-2 text-sm">
              <span className="text-slate-400">{profile?.username}</span>
              <button type="button" onClick={handleLogout} className="text-slate-300 hover:text-white">
                Log out
              </button>
            </div>
          </nav>
        )}
      </header>
      <Outlet />
    </div>
  );
}

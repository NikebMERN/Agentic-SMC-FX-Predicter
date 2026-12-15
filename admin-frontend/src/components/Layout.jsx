import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client.js";
import { useAuth } from "../context/AuthContext.jsx";
import NotificationBell from "./NotificationBell.jsx";

const NAV = [
  ["Overview", [["dashboard", "Dashboard"], ["performance", "Performance"]]],
  ["Users", [["users", "Users"], ["quota-requests", "Quota requests", "quota"]]],
  ["Trading", [["risk-controls", "Risk controls"], ["signals", "Signals"], ["trades", "Trades"], ["predict", "Predict"]]],
  ["AI & models", [["models", "Models & data"], ["reviews", "AI reviews"], ["training-records", "Training records"], ["thresholds", "Thresholds"], ["ml-ops", "ML operations"]]],
  ["System", [["settings", "Settings"], ["operations", "Operations"], ["logs", "Logs"], ["audit", "Audit"]]],
];

export default function Layout() {
  const { logout, username } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [pendingQuota, setPendingQuota] = useState(0);
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    let alive = true;
    const load = () =>
      api("/quota-requests?status=pending")
        .then((d) => alive && setPendingQuota((d.requests || []).length))
        .catch(() => {});
    load();
    const t = setInterval(load, 60_000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [location.pathname]);

  return (
    <div className="flex min-h-screen">
      <aside
        className={`fixed inset-y-0 left-0 z-30 flex w-56 flex-col border-r border-[#30363d] bg-[#161b22] transition-transform md:static md:translate-x-0 ${
          menuOpen ? "translate-x-0" : "-translate-x-full"
        }`}
      >
        <div className="px-4 py-5 text-sm font-bold">SmartFlow AI</div>
        <nav className="flex-1 space-y-3 overflow-y-auto pb-4">
          {NAV.map(([section, items]) => (
            <div key={section}>
              <div className="px-4 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[#6e7681]">{section}</div>
              {items.map(([path, label, badge]) => (
                <NavLink
                  key={path}
                  to={`/${path}`}
                  onClick={() => setMenuOpen(false)}
                  className={({ isActive }) =>
                    `flex items-center justify-between px-4 py-1.5 text-sm ${
                      isActive
                        ? "border-l-2 border-[#2f81f7] bg-[#21262d] text-white"
                        : "text-[#8b949e] hover:text-white"
                    }`
                  }
                >
                  {label}
                  {badge === "quota" && pendingQuota > 0 && (
                    <span className="rounded-full bg-[#da3633] px-1.5 text-[10px] font-semibold text-white">{pendingQuota}</span>
                  )}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="border-t border-[#30363d] p-4 text-xs text-[#8b949e]">
          {username && <div className="mb-2">{username}</div>}
          <button
            onClick={() => {
              logout();
              navigate("/login");
            }}
            className="rounded border border-[#30363d] px-3 py-1 text-sm text-[#e6edf3] hover:border-[#8b949e]"
          >
            Sign out
          </button>
        </div>
      </aside>
      <main className="flex flex-1 flex-col overflow-y-auto">
        <header className="sticky top-0 z-10 flex items-center justify-end gap-3 border-b border-[#30363d] bg-[#0d1117]/95 px-6 py-3 backdrop-blur">
          <button className="mr-auto rounded border border-[#30363d] px-2 py-1 text-sm md:hidden" onClick={() => setMenuOpen((v) => !v)}>
            Menu
          </button>
          <NotificationBell />
        </header>
        <div className="flex-1 p-6">
          <Outlet />
        </div>
      </main>
    </div>
  );
}

// App shell: left sidebar navigation, project switcher, theme toggle, hash routing.

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import {
  Activity, Download, FolderOpen, MessageSquareText, MessagesSquare, Moon, Settings as SettingsIcon,
  SlidersHorizontal, Sun,
} from "lucide-react";
import { get, type AISettingsView, type Project } from "./api";
import { cx, ErrorBox, ToastProvider, useLoad } from "./ui";
import { ProjectsScreen } from "./screens/Projects";
import { RunScreen } from "./screens/Run";
import { ThreadsScreen } from "./screens/Threads";
import { SignalsScreen } from "./screens/Signals";
import { ExportScreen } from "./screens/Export";
import { SettingsScreen } from "./screens/Settings";
import { ThreadScreen } from "./screens/Thread";

export type Route = "projects" | "run" | "threads" | "signals" | "export" | "thread" | "settings";

const NAV: { route: Route; label: string; icon: typeof FolderOpen }[] = [
  { route: "projects", label: "Projects", icon: FolderOpen },
  { route: "run", label: "Run", icon: Activity },
  { route: "threads", label: "Threads", icon: MessagesSquare },
  { route: "signals", label: "Signals", icon: SlidersHorizontal },
  { route: "export", label: "Export", icon: Download },
  { route: "thread", label: "Thread", icon: MessageSquareText },
  { route: "settings", label: "Settings", icon: SettingsIcon },
];

interface AppState {
  projects: Project[];
  projectsLoading: boolean;
  reloadProjects: () => void;
  current: string | null;          // the selected subreddit
  select: (subreddit: string) => void;
  go: (route: Route) => void;
}

const AppContext = createContext<AppState | null>(null);

export function useApp(): AppState {
  const value = useContext(AppContext);
  if (!value) throw new Error("useApp outside the app");
  return value;
}

function readRoute(): Route {
  const name = window.location.hash.replace(/^#\/?/, "").split("?")[0];
  return NAV.some((n) => n.route === name) ? (name as Route) : "projects";
}

function stored(key: string): string | null {
  try { return window.localStorage.getItem(key); } catch { return null; }
}

function store(key: string, value: string): void {
  try { window.localStorage.setItem(key, value); } catch { /* private mode: not remembered */ }
}

export default function App() {
  const [route, setRoute] = useState<Route>(readRoute);
  const [dark, setDark] = useState(() => stored("rm-theme") === "dark");
  const [wanted, setWanted] = useState<string | null>(() => stored("rm-project"));
  const projects = useLoad(() => get<{ projects: Project[] }>("/api/projects"), "projects");
  const [aiName, setAiName] = useState<string | null>(null);

  // in thread mode the footer names the AI provider that receives the text
  useEffect(() => {
    if (route !== "thread") return;
    let alive = true;
    get<AISettingsView>("/api/ai/settings")
      .then((ai) => { if (alive) setAiName(ai.provider_label); })
      .catch(() => { if (alive) setAiName(null); });
    return () => { alive = false; };
  }, [route]);

  useEffect(() => {
    const onHash = () => setRoute(readRoute());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    store("rm-theme", dark ? "dark" : "light");
  }, [dark]);

  const list = useMemo(() => projects.data?.projects ?? [], [projects.data]);
  const current = useMemo(() => {
    if (wanted && list.some((p) => p.subreddit === wanted)) return wanted;
    return list.length > 0 ? list[0].subreddit : wanted;
  }, [wanted, list]);

  const go = useCallback((next: Route) => { window.location.hash = `/${next}`; }, []);
  const select = useCallback((subreddit: string) => {
    setWanted(subreddit);
    store("rm-project", subreddit);
  }, []);

  const state: AppState = {
    projects: list, projectsLoading: projects.loading && projects.data === null,
    reloadProjects: projects.reload, current, select, go,
  };

  return (
    <AppContext.Provider value={state}>
      <ToastProvider>
        <div className="flex h-full">
          <aside className="flex w-60 shrink-0 flex-col border-r border-line bg-sunken">
            <div className="px-5 pb-4 pt-6">
              <div className="text-[15px] font-semibold tracking-tight text-ink">reddit-miner</div>
              <div className="text-[12px] text-faint">Local research workspace</div>
            </div>

            <div className="px-3 pb-4">
              <label htmlFor="project-switcher" className="mb-1.5 block px-2 text-[12px] font-medium uppercase tracking-wide text-faint">
                Project
              </label>
              <select
                id="project-switcher"
                className="h-9 w-full rounded-md border border-line-strong bg-surface px-2 text-sm text-ink disabled:text-faint"
                value={current ?? ""}
                disabled={list.length === 0}
                onChange={(event) => select(event.target.value)}
              >
                {list.length === 0 ? <option value="">No projects yet</option> : null}
                {list.map((p) => <option key={p.subreddit} value={p.subreddit}>r/{p.subreddit}</option>)}
              </select>
            </div>

            <nav aria-label="Main" className="flex flex-col gap-0.5 px-3">
              {NAV.map(({ route: target, label, icon: Icon }) => {
                const active = route === target;
                return (
                  <a
                    key={target}
                    href={`#/${target}`}
                    aria-current={active ? "page" : undefined}
                    className={cx(
                      "flex h-9 items-center gap-3 rounded-md px-3 text-sm font-medium transition-colors",
                      active ? "bg-surface text-ink border border-line" : "border border-transparent text-muted hover:bg-surface hover:text-ink",
                    )}
                  >
                    <Icon size={17} strokeWidth={1.75} aria-hidden="true" className={active ? "text-accent" : undefined} />
                    {label}
                  </a>
                );
              })}
            </nav>

            <div className="mt-auto flex flex-col gap-3 px-3 pb-5">
              <button
                type="button"
                onClick={() => setDark((v) => !v)}
                aria-pressed={dark}
                className="flex h-9 items-center gap-3 rounded-md px-3 text-sm font-medium text-muted hover:bg-surface hover:text-ink"
              >
                {dark ? <Sun size={17} strokeWidth={1.75} aria-hidden="true" /> : <Moon size={17} strokeWidth={1.75} aria-hidden="true" />}
                {dark ? "Light theme" : "Dark theme"}
              </button>
              {route === "thread" ? (
                <p className="px-3 text-[12px] leading-4 text-faint" data-testid="footer-ai">
                  Thread mode sends the post and comment text (never usernames) to the AI provider:{" "}
                  <span className="font-medium text-muted">{aiName ?? "the one chosen in Settings"}</span>.
                  Everything else stays on this computer.
                </p>
              ) : (
                <p className="px-3 text-[12px] leading-4 text-faint">
                  Everything stays on this computer. Only the Arctic Shift archive is contacted.
                </p>
              )}
            </div>
          </aside>

          <main className="min-w-0 flex-1 overflow-y-auto" id="main">
            {projects.error ? (
              <div className="mx-auto max-w-[1180px] px-8 pt-8">
                <ErrorBox error={projects.error} onRetry={projects.reload} />
              </div>
            ) : null}
            {route === "projects" ? <ProjectsScreen /> : null}
            {route === "run" ? <RunScreen /> : null}
            {route === "threads" ? <ThreadsScreen /> : null}
            {route === "signals" ? <SignalsScreen /> : null}
            {route === "export" ? <ExportScreen /> : null}
            {route === "thread" ? <ThreadScreen /> : null}
            {route === "settings" ? <SettingsScreen /> : null}
          </main>
        </div>
      </ToastProvider>
    </AppContext.Provider>
  );
}

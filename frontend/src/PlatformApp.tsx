import { useEffect, useState } from "react";
import { Activity, BookOpen, FolderGit2, Moon, Settings2, Sun } from "lucide-react";
import { DocumentationPage } from "./DocumentationPage";
import { Setup } from "./setup";
import { RunsPage } from "./RunsPage";
import { RepositoriesPage } from "./RepositoriesPage";
import { SignalBand } from "./SignalBand";

type Section = "runs" | "repositories" | "setup" | "documentation";

function currentSection(): Section {
  if (window.location.pathname === "/docs") return "documentation";
  if (window.location.pathname === "/setup") return "setup";
  if (window.location.pathname === "/repositories") return "repositories";
  const section = document.getElementById("root")?.getAttribute("data-section");
  if (section === "setup" || section === "repositories" || section === "documentation") return section;
  return "runs";
}

import { ConversationPage } from "./ConversationPage";

function PlatformApp() {
  const section = currentSection();
  const setupAvailable = document.getElementById("root")?.getAttribute("data-setup-available") !== "false";
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme || "light");

  useEffect(() => {
    document.body.classList.add("platform-page");
    return () => {
      document.body.classList.remove("platform-page");
    };
  }, []);

  function toggleTheme() {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", next === "dark" ? "#0e0e0e" : "#f7f7f7");
    try {
      localStorage.setItem("frog-theme", next);
    } catch {
      // Theme switching remains available when browser storage is disabled.
    }
  }

  const page = section === "setup" ? <Setup />
    : section === "documentation" ? <DocumentationPage />
    : section === "repositories" ? <RepositoriesPage />
      : new URLSearchParams(window.location.search).get("session_id")
        ? <ConversationPage sessionId={new URLSearchParams(window.location.search).get("session_id")!} /> : <RunsPage />;

  return <>
    {section !== "documentation" && <SignalBand />}
    <a className="platform-skip" href="#platform-content">Saltar al contenido</a>
    <header className="platform-header">
      <a className="platform-brand" href="/runs" aria-label="Frog Agent Platform · Inicio">
        <span className="platform-brand-image" aria-hidden="true"><img src="/ui-assets/frog-agent-mark.png" alt="" /></span>
        <span className="platform-brand-name">Frog<span className="platform-brand-secondary"> Agent Platform</span></span>
      </a>
      <span className="platform-header-label">AGENT CONTROL CENTER</span>
      <div className="platform-header-actions">
        <button className="theme-toggle" id="theme-toggle" type="button" onClick={toggleTheme} aria-label={`Activar tema ${theme === "dark" ? "claro" : "oscuro"}`} aria-pressed={theme === "dark"}>
          {theme === "dark" ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
          <span>{theme === "dark" ? "Tema claro" : "Tema oscuro"}</span>
        </button>
        <span className="platform-local"><span /> Entorno local</span>
      </div>
    </header>
    <aside className="platform-sidebar">
      <p className="platform-nav-label">PLATAFORMA</p>
      <nav className="platform-nav" aria-label="Navegación principal">
        <a href="/repositories" aria-current={section === "repositories" ? "page" : undefined}><FolderGit2 aria-hidden="true" />Repositorios<span className="platform-nav-arrow">↗</span></a>
        <a href="/runs" aria-current={section === "runs" ? "page" : undefined}><Activity aria-hidden="true" />Ejecuciones<span className="platform-nav-arrow">↗</span></a>
        <a href="/docs" aria-current={section === "documentation" ? "page" : undefined}><BookOpen aria-hidden="true" />Documentación<span className="platform-nav-arrow">↗</span></a>
        {setupAvailable && <a href="/setup" aria-current={section === "setup" ? "page" : undefined}><Settings2 aria-hidden="true" />Configuración<span className="platform-nav-arrow">↗</span></a>}
      </nav>
    </aside>
    <div id="platform-content" className="platform-content" tabIndex={-1}>{page}</div>
  </>;
}

export { PlatformApp };

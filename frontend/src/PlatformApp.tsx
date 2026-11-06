import { useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  FolderGit2,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Settings2,
  Sun,
} from "lucide-react";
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
  if (
    section === "setup" ||
    section === "repositories" ||
    section === "documentation"
  )
    return section;
  return "runs";
}

import { ConversationPage } from "./ConversationPage";

function PlatformApp() {
  const section = currentSection();
  const setupAvailable =
    document.getElementById("root")?.getAttribute("data-setup-available") !==
    "false";
  const [theme, setTheme] = useState(
    () => document.documentElement.dataset.theme || "light",
  );
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try {
      return localStorage.getItem("frog-sidebar-collapsed") === "true";
    } catch {
      return false;
    }
  });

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
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", next === "dark" ? "#0e0e0e" : "#f7f7f7");
    try {
      localStorage.setItem("frog-theme", next);
    } catch {
      // Theme switching remains available when browser storage is disabled.
    }
  }

  function toggleSidebar() {
    const next = !sidebarCollapsed;
    setSidebarCollapsed(next);
    try {
      localStorage.setItem("frog-sidebar-collapsed", String(next));
    } catch {
      // Folding remains available when browser storage is disabled.
    }
  }

  const page =
    section === "setup" ? (
      <Setup />
    ) : section === "documentation" ? (
      <DocumentationPage />
    ) : section === "repositories" ? (
      <RepositoriesPage />
    ) : new URLSearchParams(window.location.search).get("session_id") ? (
      <ConversationPage
        sessionId={new URLSearchParams(window.location.search).get(
          "session_id",
        )!}
      />
    ) : (
      <RunsPage />
    );

  return (
    <>
      {section !== "documentation" && <SignalBand />}
      <a className="platform-skip" href="#platform-content">
        Saltar al contenido
      </a>
      <header className="platform-header">
        <a
          className="platform-brand"
          href="/runs"
          aria-label="Frog Agent Platform · Inicio"
        >
          <span className="platform-brand-image" aria-hidden="true">
            <img src="/ui-assets/frog-agent-mark.png" alt="" />
          </span>
          <span className="platform-brand-name">
            Frog
            <span className="platform-brand-secondary"> Agent Platform</span>
          </span>
        </a>
        <span className="platform-header-label">AGENT CONTROL CENTER</span>
        <div className="platform-header-actions">
          <button
            className="theme-toggle"
            id="theme-toggle"
            type="button"
            onClick={toggleTheme}
            aria-label={`Activar tema ${theme === "dark" ? "claro" : "oscuro"}`}
            aria-pressed={theme === "dark"}
          >
            {theme === "dark" ? (
              <Sun aria-hidden="true" />
            ) : (
              <Moon aria-hidden="true" />
            )}
            <span>{theme === "dark" ? "Tema claro" : "Tema oscuro"}</span>
          </button>
        </div>
      </header>
      <aside className="platform-sidebar" data-collapsed={sidebarCollapsed}>
        <div className="platform-sidebar-heading">
          <p className="platform-nav-label">PLATAFORMA</p>
          <button
            className="platform-sidebar-toggle"
            type="button"
            onClick={toggleSidebar}
            aria-label={
              sidebarCollapsed ? "Expandir menú lateral" : "Plegar menú lateral"
            }
            title={
              sidebarCollapsed ? "Expandir menú lateral" : "Plegar menú lateral"
            }
            aria-expanded={!sidebarCollapsed}
            aria-controls="platform-navigation"
          >
            {sidebarCollapsed ? (
              <PanelLeftOpen aria-hidden="true" />
            ) : (
              <PanelLeftClose aria-hidden="true" />
            )}
          </button>
        </div>
        <nav
          id="platform-navigation"
          className="platform-nav"
          aria-label="Navegación principal"
        >
          <a
            href="/repositories"
            aria-label="Repositorios"
            title={sidebarCollapsed ? "Repositorios" : undefined}
            aria-current={section === "repositories" ? "page" : undefined}
          >
            <FolderGit2 aria-hidden="true" />
            <span className="platform-nav-text">Repositorios</span>
            <span className="platform-nav-arrow" aria-hidden="true">
              ↗
            </span>
          </a>
          <a
            href="/runs"
            aria-label="Ejecuciones"
            title={sidebarCollapsed ? "Ejecuciones" : undefined}
            aria-current={section === "runs" ? "page" : undefined}
          >
            <Activity aria-hidden="true" />
            <span className="platform-nav-text">Ejecuciones</span>
            <span className="platform-nav-arrow" aria-hidden="true">
              ↗
            </span>
          </a>
          <a
            href="/docs"
            aria-label="Documentación"
            title={sidebarCollapsed ? "Documentación" : undefined}
            aria-current={section === "documentation" ? "page" : undefined}
          >
            <BookOpen aria-hidden="true" />
            <span className="platform-nav-text">Documentación</span>
            <span className="platform-nav-arrow" aria-hidden="true">
              ↗
            </span>
          </a>
          {setupAvailable && (
            <a
              href="/setup"
              aria-label="Configuración"
              title={sidebarCollapsed ? "Configuración" : undefined}
              aria-current={section === "setup" ? "page" : undefined}
            >
              <Settings2 aria-hidden="true" />
              <span className="platform-nav-text">Configuración</span>
              <span className="platform-nav-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
          )}
        </nav>
      </aside>
      <div id="platform-content" className="platform-content" tabIndex={-1}>
        {page}
      </div>
    </>
  );
}

export { PlatformApp };

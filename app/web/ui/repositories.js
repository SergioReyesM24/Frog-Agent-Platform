/* Repository actions use server-resolved templates; the UI never builds agent prompts. */
(() => {
  const element = id => document.getElementById(id);
  let catalog = null;
  let repository = null;
  let selectedReport = null;
  let downloadUrl = null;
  let historySignature = null;
  let refreshing = false;
  const descriptions = {
    "code-review": "Revisa la calidad, seguridad y mantenibilidad de todo el repositorio.",
    "bug-search": "Busca defectos y casos límite, con evidencias y posibles correcciones.",
    "dead-code": "Detecta código y dependencias sin uso, verificando referencias y riesgos.",
  };

  async function api(path, method = "GET", body) {
    const response = await fetch("/api/repository-actions" + path, {
      method, headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "No se pudo completar la operación");
    return data;
  }

  function message(text, error = false) {
    const target = element("repository-message");
    target.hidden = !text;
    target.className = "repository-notice" + (error ? " error" : "");
    target.textContent = text;
  }

  function option(value, label) {
    const node = document.createElement("option");
    node.value = value;
    node.textContent = label;
    return node;
  }

  function monitorLink(job) {
    const query = new URLSearchParams({ source: "repository_action", connection_id: job.repository, issue: job.id, repository: job.repository });
    if (job.workflow_run_id != null) query.set("run_id", job.workflow_run_id);
    return "/runs?" + query;
  }

  function button(label, callback) {
    const node = document.createElement("button");
    node.type = "button";
    node.className = "repository-button secondary";
    node.textContent = label;
    node.addEventListener("click", async () => {
      node.disabled = true;
      try { await callback(); }
      catch (error) { message(error.message, true); }
      finally { node.disabled = false; }
    });
    return node;
  }

  function showEditor() {
    const common = element("prompt-scope").value === "common";
    const action = element("prompt-action").value;
    const template = (common ? catalog.templates : repository.actions).find(template => template.id === action);
    element("prompt-text").value = template.prompt;
    element("prompt-agent").value = template.agent;
    element("prompt-timeout").value = template.timeout_minutes;
    element("prompt-inheritance").textContent = common ? "Plantilla compartida" : template.overridden ? "Personalizado para este repositorio" : "Heredado de la plantilla común";
    element("prompt-reset").textContent = common ? "Restablecer plantilla base" : "Usar plantilla común";
    element("prompt-impact").textContent = common ? "Afecta a los repositorios que heredan esta plantilla. Las ejecuciones ya encoladas no cambian." : "Solo afecta a las próximas ejecuciones de este repositorio.";
  }

  function selectRepository(name, updateUrl = true) {
    repository = catalog.repositories.find(repo => repo.name === name);
    element("repository-select").value = name;
    element("repository-branch").textContent = "Rama base · " + repository.base_branch;
    element("repository-board").href = "/runs?" + new URLSearchParams({ repository: name });
    if (updateUrl) {
      const url = new URL(location.href);
      url.searchParams.set("repository", name);
      url.searchParams.delete("job");
      history.replaceState(null, "", url);
    }
    const cards = repository.actions.filter(action => action.id !== "corrections").map((action, index) => {
      const card = document.createElement("article");
      card.className = "repository-action-card";
      const number = document.createElement("span");
      number.textContent = "0" + (index + 1) + " / ANALIZAR";
      const title = document.createElement("h3");
      title.textContent = action.title;
      const description = document.createElement("p");
      description.className = "repository-muted";
      description.textContent = descriptions[action.id];
      const meta = document.createElement("small");
      meta.textContent = action.agent + " · " + action.timeout_minutes + " min máximo";
      const launch = button("Ejecutar análisis ↗", async () => {
        await api("/runs", "POST", { repository: name, action: action.id });
        message("Análisis encolado. Puedes seguirlo en el Kanban o en el historial.");
        await refreshHistory();
      });
      launch.className = "repository-button";
      card.append(number, title, description, meta, launch);
      return card;
    });
    element("repository-actions").replaceChildren(...cards);
    showEditor();
    historySignature = null;
    const loading = document.createElement("p");
    loading.className = "repository-muted";
    loading.textContent = "Cargando historial…";
    element("repository-history").replaceChildren(loading);
    refreshHistory();
  }

  async function reloadCatalog() {
    catalog = await api("");
    const name = repository?.name;
    if (name) repository = catalog.repositories.find(repo => repo.name === name);
  }

  async function saveTemplate(template) {
    const common = element("prompt-scope").value === "common";
    await api("/templates", "PUT", { action: element("prompt-action").value, repository: common ? null : repository.name, template });
    await reloadCatalog();
    selectRepository(repository.name, false);
    message(template ? "Prompt guardado para las próximas ejecuciones." : "Plantilla restablecida.");
  }

  async function refreshHistory() {
    if (!repository || refreshing) return;
    refreshing = true;
    const name = repository.name;
    try {
      const jobs = await api("/runs?" + new URLSearchParams({ repository: name }));
      if (repository.name !== name) return;
      const signature = JSON.stringify(jobs);
      if (signature === historySignature) return;
      historySignature = signature;
      const rows = jobs.map(job => {
        const row = document.createElement("div");
        row.className = "repository-history-row";
        const copy = document.createElement("div");
        copy.className = "repository-history-copy";
        const title = document.createElement("strong");
        title.textContent = job.title;
        const details = document.createElement("small");
        details.textContent = new Date(job.created_at).toLocaleString("es-ES") + " · " + job.agent + (job.error ? " · " + job.error : "");
        copy.append(title, details);
        const state = document.createElement("span");
        state.className = "repository-status";
        state.dataset.status = job.status;
        state.textContent = job.status;
        const logs = document.createElement("a");
        logs.className = "repository-button secondary";
        logs.href = monitorLink(job);
        logs.textContent = "Ver ejecución";
        row.append(copy, state, logs, button("Ver informe", () => openReport(job.id)));
        return row;
      });
      if (!rows.length) {
        const empty = document.createElement("p");
        empty.className = "repository-notice";
        empty.textContent = "Todavía no hay análisis. Ejecuta una acción para generar el primer informe.";
        rows.push(empty);
      }
      element("repository-history").replaceChildren(...rows);
      if (element("report-dialog").open && selectedReport) {
        const latest = jobs.find(job => job.id === selectedReport.id);
        if (latest && latest.status !== selectedReport.status) await openReport(latest.id);
      }
    } catch (error) { message(error.message, true); }
    finally { refreshing = false; }
  }

  async function openReport(id) {
    const report = await api("/runs/" + encodeURIComponent(id));
    selectedReport = report;
    const repo = catalog.repositories.find(repo => repo.name === report.repository);
    element("report-title").textContent = report.title + " · " + report.repository;
    element("report-revision").textContent = report.status + " · Rama " + report.base_branch + " · Revisión " + (report.base_sha || "por resolver");
    element("report-text").textContent = report.report || report.error || "El informe estará disponible cuando finalice la ejecución. Puedes seguir el progreso en los logs.";
    element("report-run").href = monitorLink(report);
    element("correct-report").hidden = report.action === "corrections";
    element("correct-report").disabled = report.status !== "SUCCESS" || !report.report || !repo.can_create_pr;
    element("report-publication-note").textContent = repo.publication_error || "La generación de PR ejecuta las correcciones y las pruebas en una rama aislada. GitHub recibe una PR en borrador; Bitbucket, una PR abierta para revisión.";
    const pr = element("report-pr");
    pr.hidden = !report.pr_url;
    if (report.pr_url) pr.href = report.pr_url;
    else pr.removeAttribute("href");
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    downloadUrl = URL.createObjectURL(new Blob([report.report || report.error || "Informe pendiente"], { type: "text/markdown;charset=utf-8" }));
    element("download-report").href = downloadUrl;
    element("download-report").download = report.action + "-" + report.id + ".md";
    element("report-message").textContent = report.error || "";
    if (!element("report-dialog").open) element("report-dialog").showModal();
  }

  element("repository-select").addEventListener("change", event => selectRepository(event.target.value));
  element("prompt-action").addEventListener("change", showEditor);
  element("prompt-scope").addEventListener("change", showEditor);
  element("refresh-repository").addEventListener("click", refreshHistory);
  element("prompt-editor").addEventListener("submit", async event => {
    event.preventDefault();
    const submit = event.submitter;
    submit.disabled = true;
    try { await saveTemplate({ prompt: element("prompt-text").value, agent: element("prompt-agent").value, timeout_minutes: Number(element("prompt-timeout").value) }); }
    catch (error) { message(error.message, true); }
    finally { submit.disabled = false; }
  });
  element("prompt-reset").addEventListener("click", async () => {
    try { await saveTemplate(null); } catch (error) { message(error.message, true); }
  });
  element("close-report").addEventListener("click", () => element("report-dialog").close());
  element("correct-report").addEventListener("click", async () => {
    const button = element("correct-report");
    button.disabled = true;
    try {
      const job = await api("/runs/" + encodeURIComponent(selectedReport.id) + "/corrections", "POST", {});
      await refreshHistory();
      await openReport(job.id);
    } catch (error) { element("report-message").textContent = error.message; }
    finally { button.disabled = false; }
  });

  async function initialize() {
    try {
      await reloadCatalog();
      if (!catalog.available || !catalog.repositories.length) {
        element("repository-empty").hidden = false;
        message("");
        return;
      }
      element("repository-select").replaceChildren(...catalog.repositories.map(repo => option(repo.name, repo.name)));
      element("prompt-action").replaceChildren(...catalog.templates.map(template => option(template.id, template.title)));
      element("prompt-agent").replaceChildren(...catalog.agents.map(agent => option(agent, agent)));
      element("repository-content").hidden = false;
      message("");
      const query = new URLSearchParams(location.search);
      const name = catalog.repositories.some(repo => repo.name === query.get("repository")) ? query.get("repository") : catalog.repositories[0].name;
      selectRepository(name, false);
      if (query.get("job")) await openReport(query.get("job"));
      setInterval(refreshHistory, 2000);
    } catch (error) { message(error.message, true); }
  }
  initialize();
})();

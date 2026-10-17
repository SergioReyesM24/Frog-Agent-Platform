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
    "dead-code": "Busca código sin uso y reúne pruebas antes de proponer su eliminación.",
    "stale-experiments": "Audita flags y experimentos obsoletos, incluidas sus dependencias y salvaguardas.",
    "flaky-tests": "Investiga tests inestables a partir del historial CI disponible y sus causas.",
    "ci-optimization": "Propone mejoras de CI con impacto medible en tiempo y recursos.",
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

  function appendInlineMarkdown(parent, source, depth = 0) {
    if (depth > 5) {
      parent.append(document.createTextNode(source));
      return;
    }
    const token = /(!?\[([^\]]+)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)|`([^`]+)`|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*]+)\*|(?<![\w])_([^_]+)_(?![\w]))/g;
    let cursor = 0;
    for (const match of source.matchAll(token)) {
      parent.append(document.createTextNode(source.slice(cursor, match.index)));
      if (match[1].startsWith("![")) {
        parent.append(document.createTextNode(match[1]));
      } else if (match[2] !== undefined) {
        const href = safeMarkdownUrl(match[3]);
        if (!href) {
          parent.append(document.createTextNode(match[1]));
        } else {
          const link = document.createElement("a");
          link.href = href;
          link.rel = "noopener noreferrer";
          link.target = "_blank";
          if (match[4]) link.title = match[4];
          appendInlineMarkdown(link, match[2], depth + 1);
          parent.append(link);
        }
      } else if (match[5] !== undefined) {
        const code = document.createElement("code");
        code.textContent = match[5];
        parent.append(code);
      } else {
        const content = match[6] ?? match[7] ?? match[8] ?? match[9] ?? match[10];
        const tag = match[6] !== undefined || match[7] !== undefined ? "strong"
          : match[8] !== undefined ? "del" : "em";
        const emphasis = document.createElement(tag);
        appendInlineMarkdown(emphasis, content, depth + 1);
        parent.append(emphasis);
      }
      cursor = match.index + match[0].length;
    }
    parent.append(document.createTextNode(source.slice(cursor)));
  }

  function safeMarkdownUrl(value) {
    const candidate = value.trim();
    if (!candidate || /^(?:javascript|data|vbscript):/i.test(candidate)) return null;
    try {
      const url = new URL(candidate, location.href);
      return ["http:", "https:", "mailto:"].includes(url.protocol) ? candidate : null;
    } catch {
      return null;
    }
  }

  function renderMarkdown(container, markdown) {
    // Build nodes explicitly so report content is never interpreted as HTML.
    const lines = markdown
      .replace(/\r\n?/g, "\n")
      .replace(/([.!?])(?=#{1,6}\s)/g, "$1\n\n")
      .split("\n");
    const blocks = document.createDocumentFragment();
    const isTableDivider = line => /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
    const isList = line => /^\s*(?:[-+*]|\d+[.)])\s+/.test(line);
    const isBlock = (line, next = "") =>
      /^\s{0,3}#{1,6}\s/.test(line) || /^\s{0,3}(?:```+|~~~+)/.test(line) ||
      /^\s{0,3}>/.test(line) || /^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line) ||
      isList(line) || (line.includes("|") && isTableDivider(next));
    const cells = line => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());

    function appendBlocks(target, start = 0, end = lines.length) {
      let index = start;

      function readList(indent, ordered) {
        const list = document.createElement(ordered ? "ol" : "ul");
        let previousItem = null;
        while (index < end) {
          const item = lines[index].match(/^(\s*)([-+*]|\d+[.)])\s+(.*)$/);
          if (!item) break;
          const itemIndent = item[1].length;
          const itemIsOrdered = /^\d/.test(item[2]);
          if (itemIndent < indent || (itemIndent === indent && itemIsOrdered !== ordered)) break;
          if (itemIndent > indent) {
            if (!previousItem) break;
            previousItem.append(readList(itemIndent, itemIsOrdered));
            continue;
          }

          const li = document.createElement("li");
          const task = item[3].match(/^\[([ xX])\]\s+(.*)$/);
          if (task) {
            const checkbox = document.createElement("input");
            checkbox.type = "checkbox";
            checkbox.disabled = true;
            checkbox.checked = task[1].toLowerCase() === "x";
            li.append(checkbox, document.createTextNode(" "));
            appendInlineMarkdown(li, task[2]);
          } else appendInlineMarkdown(li, item[3]);
          list.append(li);
          previousItem = li;
          index++;
        }
        return list;
      }

      while (index < end) {
        const line = lines[index];
        if (!line.trim()) { index++; continue; }

        const fence = line.match(/^\s{0,3}(```+|~~~+)(.*)$/);
        if (fence) {
          const codeLines = [];
          index++;
          while (index < end && !new RegExp(`^\\s{0,3}${fence[1][0]}{${fence[1].length},}\\s*$`).test(lines[index])) {
            codeLines.push(lines[index++]);
          }
          if (index < end) index++;
          const pre = document.createElement("pre");
          const code = document.createElement("code");
          const language = fence[2].trim().split(/\s+/, 1)[0];
          if (/^[\w+-]{1,32}$/.test(language)) code.dataset.language = language;
          code.textContent = codeLines.join("\n");
          pre.append(code);
          target.append(pre);
          continue;
        }

        const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
        if (heading) {
          const node = document.createElement(`h${heading[1].length}`);
          appendInlineMarkdown(node, heading[2]);
          target.append(node);
          index++;
          continue;
        }

        if (/^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
          target.append(document.createElement("hr"));
          index++;
          continue;
        }

        if (/^\s{0,3}>/.test(line)) {
          const quoted = [];
          while (index < end && /^\s{0,3}>/.test(lines[index])) quoted.push(lines[index++].replace(/^\s{0,3}>\s?/, ""));
          const quote = document.createElement("blockquote");
          const paragraph = document.createElement("p");
          appendInlineMarkdown(paragraph, quoted.join(" "));
          quote.append(paragraph);
          target.append(quote);
          continue;
        }

        if (index + 1 < end && line.includes("|") && isTableDivider(lines[index + 1])) {
          const headers = cells(line);
          const alignments = cells(lines[index + 1]).map(cell =>
            cell.startsWith(":") && cell.endsWith(":") ? "center" : cell.endsWith(":") ? "right" : cell.startsWith(":") ? "left" : ""
          );
          const table = document.createElement("table");
          const head = document.createElement("thead");
          const headerRow = document.createElement("tr");
          headers.forEach((value, column) => {
            const th = document.createElement("th");
            if (alignments[column]) th.style.textAlign = alignments[column];
            appendInlineMarkdown(th, value);
            headerRow.append(th);
          });
          head.append(headerRow);
          table.append(head);
          const body = document.createElement("tbody");
          index += 2;
          while (index < end && lines[index].includes("|") && lines[index].trim()) {
            const row = document.createElement("tr");
            cells(lines[index++]).forEach((value, column) => {
              const td = document.createElement("td");
              if (alignments[column]) td.style.textAlign = alignments[column];
              appendInlineMarkdown(td, value);
              row.append(td);
            });
            body.append(row);
          }
          table.append(body);
          const wrapper = document.createElement("div");
          wrapper.className = "repository-markdown-table";
          wrapper.append(table);
          target.append(wrapper);
          continue;
        }

        if (isList(line)) {
          const first = line.match(/^(\s*)([-+*]|\d+[.)])\s+(.*)$/);
          target.append(readList(first[1].length, /^\d/.test(first[2])));
          continue;
        }

        const paragraph = [];
        while (index < end && lines[index].trim() && !isBlock(lines[index], lines[index + 1] || "")) paragraph.push(lines[index++].trim());
        const p = document.createElement("p");
        appendInlineMarkdown(p, paragraph.join(" "));
        target.append(p);
      }
    }

    appendBlocks(blocks);
    container.replaceChildren(blocks);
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
    renderMarkdown(element("report-text"), report.report || report.error || "El informe estará disponible cuando finalice la ejecución. Puedes seguir el progreso en los logs.");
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
  element("report-dialog").addEventListener("click", event => {
    if (event.target === element("report-dialog")) element("report-dialog").close();
  });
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
      element("repository-select").replaceChildren(...catalog.repositories.map(repo => option(repo.name, repo.display_name || repo.name)));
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

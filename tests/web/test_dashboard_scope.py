import json
import re
import shutil
import subprocess

import pytest

from app.paths import PROJECT_ROOT


@pytest.mark.skipif(
    shutil.which("node") is None, reason="Node executes the dashboard JavaScript"
)
def test_dashboard_preserves_scope_in_links_and_requests():
    html = (PROJECT_ROOT / "app" / "web" / "dashboard.html").read_text(
        encoding="utf-8"
    )
    script = re.search(r"<script>(.*?)</script>", html, re.DOTALL).group(1)
    harness = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const nodes = new Map();
function node() {
  return {dataset: {}, style: {}, children: [], listeners: {}, classList: {add() {}, remove() {}},
    addEventListener(event, callback) {this.listeners[event] = callback}, append(...items) {this.children.push(...items)},
    replaceChildren(...items) {this.children = items}, removeAttribute() {}, setAttribute() {}};
}
const requests = [];
const context = vm.createContext({URL, URLSearchParams, Date, console,
  document: {getElementById(id) {if (!nodes.has(id)) nodes.set(id, node()); return nodes.get(id)},
    createElement: node},
  window: {location: {search: '?issue=TASK-1&source=custom_tracker&connection_id=tenant%2Ftwo&activity=prs'},
    setTimeout() {}},
  fetch: async (url) => {requests.push(url); return {ok: true, status: 404, json: async () =>
    url === '/api/runs' ? {current: [], recent: []} : url === '/api/workspaces' ? [] : {status: 'ok'}}}
});
vm.runInContext(fs.readFileSync(0, 'utf8'), context);
context.run = {external_id: 'TASK-1', execution_id: 'exec-1', source: 'custom_tracker', connection_id: 'tenant/two', status: 'SUCCESS'};
context.target = node();
context.grouped = {...context.run, workflow_history: [{workflow_run_id: 7, workflow_name: 'custom', status: 'SUCCESS'}]};
vm.runInContext("displayedRunId = 'exec-1'", context);
(async () => {
  await vm.runInContext("(async () => { await cancelRun(); await loadLogs(); await workspaceAction('pin', 'ok'); })()", context);
  vm.runInContext("showRuns(target, [run], 'empty')", context);
  const runLink = context.target.children[0].href;
  vm.runInContext("showRuns(target, [grouped], 'empty')", context);
  const groupLink = context.target.children[0].children[1].children[0].children[0].children[0].href;
  vm.runInContext("showWorkspaces([{...run, repository: 'repo', branch: 'main', outcome: 'completed', seconds_remaining: 3600}])", context);
  const workspaceLink = nodes.get('retained-workspaces').children[0].href;
  vm.runInContext("showWorkspaceRetention({pinned: false, active: false, seconds_remaining: 3600, sessions: {external_cli: {available: true, active: false, display_name: 'External CLI'}, unsupported: {available: false}}})", context);
  const buttons = nodes.get('resume-sessions').children;
  await buttons[0].listeners.click();
  console.log(JSON.stringify({requests, links: [runLink, groupLink, workspaceLink], buttons: buttons.map(button => button.textContent)}));
})().catch(error => {console.error(error); process.exitCode = 1});
"""
    result = subprocess.run(
        ["node", "-e", harness],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=15,
    )
    data = json.loads(result.stdout)
    from urllib.parse import parse_qs, urlsplit

    for url in data["links"] + [url for url in data["requests"] if "/TASK-1" in url]:
        query = parse_qs(urlsplit(url).query)
        assert query["source"] == ["custom_tracker"]
        assert query["connection_id"] == ["tenant/two"]
    for url in data["links"]:
        assert parse_qs(urlsplit(url).query)["activity"] == ["prs"]
    for url in data["requests"]:
        assert "activity" not in parse_qs(urlsplit(url).query)
    assert any("/api/executions/exec-1/logs" in url for url in data["requests"])
    assert any("/api/executions/exec-1/cancel" in url for url in data["requests"])
    assert any("/pin?" in url for url in data["requests"])
    assert any("/sessions/external_cli/open?" in url for url in data["requests"])
    assert data["buttons"] == ["Continuar con External CLI"]

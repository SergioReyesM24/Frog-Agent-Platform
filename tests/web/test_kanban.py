"""Board columns follow workflow outcomes, including intermediate gates."""

import json
import re
import shutil
import subprocess

import pytest

from app.paths import PROJECT_ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="Node executes dashboard behavior")
def test_board_groups_outcomes_and_moves_finished_work_without_duplicates():
    html = (PROJECT_ROOT / "app/web/dashboard.html").read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", html, re.DOTALL).group(1)
    harness = r"""
const vm = require('node:vm');
const nodes = new Map();
function node() {
  return {dataset:{}, children:[], addEventListener(){}, setAttribute(){},
    append(...items){this.children.push(...items)},
    replaceChildren(...items){this.children=items}};
}
let now = Date.parse('2026-10-17T08:00:01Z');
class Clock extends Date { static now() { return now; } }
const context = vm.createContext({URL, URLSearchParams, Date:Clock,
  document:{getElementById(id){if(!nodes.has(id)) nodes.set(id,node()); return nodes.get(id)}, createElement:node},
  window:{location:{search:''}, setTimeout(){}}, fetch:()=>new Promise(()=>{})});
vm.runInContext(require('node:fs').readFileSync(0,'utf8'),context);
context.runs = {
  current:[
    {issue_key:'queue', status:'RUNNING', phase:'QUEUED'},
    {issue_key:'tests', status:'GREEN_CONFIRMED', workflow_status:'RUNNING', phase:'RUNNING_TESTS', started_at:'2026-10-17T08:00:00Z',
     steps:[{type:'agent', status:'SUCCESS', backend:'codex'}]}
  ],
  recent:[
    {issue_key:'done', status:'SUCCESS', workflow_status:'RUNNING', finished_at:'2026-10-17T08:00:00Z'},
    {issue_key:'gate-failed', status:'FIX_FAILED', workflow_status:'RUNNING'},
    {issue_key:'workflow-failed', status:'GREEN_CONFIRMED', workflow_status:'FAILED'},
    {issue_key:'cancelled', status:'CANCELLED'},
    {issue_key:'interrupted', status:'INTERRUPTED'},
    {issue_key:'evidence', status:'NEEDS_EVIDENCE'},
    {issue_key:'unknown', status:'NEW_STATUS'},
    {issue_key:'group', status:'HISTORIAL', workflow_status:'SUCCESS', workflow_run_id:7,
     workflow_history:[{workflow_run_id:7, status:'SUCCESS'}]}
  ]
};
const groups = vm.runInContext('groupBoardRuns(runs)',context);
vm.runInContext('showBoard(runs)',context);
const agent = vm.runInContext('agentLabel(runs.current[1])',context);
const runningCard = nodes.get('running-runs').children[0];
const durationBefore = runningCard.children[0].children[4].textContent;
now += 1000;
vm.runInContext('showBoard(runs)',context);
const stableCard = runningCard === nodes.get('running-runs').children[0];
const before = Object.fromEntries(Object.keys(groups).map(lane=>[lane,nodes.get(lane+'-count').textContent]));
context.runs.recent.unshift({...context.runs.current.pop(), status:'SUCCESS', workflow_status:'SUCCESS'});
vm.runInContext('showBoard(runs)',context);
console.log(JSON.stringify({groups:Object.fromEntries(Object.entries(groups).map(([lane,runs])=>[lane,runs.map(r=>r.issue_key)])),
  before, agent, stableCard, durationBefore, durationAfter:runningCard.children[0].children[4].textContent, after:{running:nodes.get('running-count').textContent, completed:nodes.get('completed-count').textContent},
  empty:nodes.get('running-runs').children[0].textContent,
  completeCards:nodes.get('completed-runs').children.length}));
"""
    result = subprocess.run(
        ["node", "-e", harness], input=script, text=True, encoding="utf-8",
        capture_output=True, check=True, timeout=15,
    )
    data = json.loads(result.stdout)
    assert data["groups"] == {
        "queued": ["queue"], "running": ["tests"], "completed": ["done", "group"],
        "failed": ["gate-failed", "workflow-failed"],
        "attention": ["cancelled", "interrupted", "evidence", "unknown"],
    }
    assert data["before"] == {"queued": 1, "running": 1, "completed": 2, "failed": 2, "attention": 4}
    assert data["agent"] == "codex"
    assert data["stableCard"] is True
    assert data["durationBefore"].endswith("1s")
    assert data["durationAfter"].endswith("2s")
    assert data["after"] == {"running": 0, "completed": 3}
    assert data["completeCards"] == 3
    assert data["empty"] == "Sin ejecuciones en este estado"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node executes dashboard behavior")
def test_grouped_board_uses_latest_overall_result_and_keeps_each_execution_linked():
    html = (PROJECT_ROOT / "app/web/dashboard.html").read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", html, re.DOTALL).group(1)
    harness = r"""
const vm = require('node:vm');
const nodes = new Map();
function node() { return {dataset:{}, children:[], addEventListener(){}, setAttribute(){}, append(...items){this.children.push(...items)}, replaceChildren(...items){this.children=items}}; }
const context = vm.createContext({URL, URLSearchParams, Date,
  document:{getElementById(id){if(!nodes.has(id)) nodes.set(id,node()); return nodes.get(id)}, createElement:node},
  window:{location:{search:''}, setTimeout(){}}, fetch:()=>new Promise(()=>{})});
vm.runInContext(require('node:fs').readFileSync(0,'utf8'),context);
vm.runInContext("boardView='grouped'",context);
context.runs = {current:[
  {issue_key:'SER-10', external_id:'SER-10', source:'linear', connection_id:'linear-team', repository:'acme/service', execution_id:'new', status:'SUCCESS', workflow_status:'RUNNING', execution_status:'RUNNING', started_at:'2026-10-17T10:00:00Z', workflow_history:[{workflow_run_id:12, workflow_name:'implement', status:'SUCCESS'}]}
], recent:[
  {issue_key:'SER-10', external_id:'SER-10', source:'linear', connection_id:'linear-team', repository:'acme/service', execution_id:'old', status:'FAILED', workflow_status:'FAILED', execution_status:'FAILED', started_at:'2026-10-17T09:00:00Z', workflow_history:[{workflow_run_id:11, workflow_name:'implement', status:'FAILED'}]}
]};
const grouped = vm.runInContext('groupExecutions(runs)',context);
vm.runInContext('showBoard(runs)',context);
const runningCard = nodes.get('running-runs').children[0];
const initialCounts = {running:nodes.get('running-count').textContent, failed:nodes.get('failed-count').textContent};
const finished = context.runs.current[0];
context.runs.current = [];
context.runs.recent.unshift({...finished, execution_id:'new', status:'SUCCESS', workflow_status:'FAILED', execution_status:'SUCCESS', started_at:'2026-10-17T10:00:00Z'});
vm.runInContext('showBoard(runs)',context);
console.log(JSON.stringify({groups:grouped.length, history:grouped[0].execution_history.map(x=>x.execution_id), status:grouped[0].board_status,
  running:initialCounts.running, failed:initialCounts.failed,
  cardClass:runningCard.className, historyEntries:runningCard.children.filter(child=>child.className==='run-group-executions').length,
  duplicateWorkflowHistory:runningCard.children.filter(child=>child.className==='run-group-history').length,
  completedAfterSuccess:nodes.get('completed-count').textContent, failedAfterSuccess:nodes.get('failed-count').textContent}));
"""
    result = subprocess.run(
        ["node", "-e", harness], input=script, text=True, encoding="utf-8",
        capture_output=True, check=True, timeout=15,
    )
    data = json.loads(result.stdout)
    assert data["groups"] == 1
    assert data["history"] == ["new", "old"]
    assert data["status"] == "RUNNING"
    assert data["running"] == 1
    assert data["failed"] == 0
    assert data["cardClass"] == "run run-group"
    assert data["historyEntries"] == 1
    assert data["duplicateWorkflowHistory"] == 0
    assert data["completedAfterSuccess"] == 1
    assert data["failedAfterSuccess"] == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="Node executes dashboard behavior")
@pytest.mark.parametrize("requested_activity", ["prs", "__proto__"])
def test_activity_filter_updates_board_counts_links_and_retained_workspaces(requested_activity):
    html = (PROJECT_ROOT / "app/web/dashboard.html").read_text(encoding="utf-8")
    script = re.search(r"<script>(.*?)</script>", html, re.DOTALL).group(1)
    harness = r"""
const vm = require('node:vm');
const nodes = new Map();
function node() {
  return {dataset:{}, children:[], attributes:{}, listeners:{},
    setAttribute(name,value){this.attributes[name]=value},
    addEventListener(event,callback){this.listeners[event]=callback},
    append(...items){this.children.push(...items)}, replaceChildren(...items){this.children=items}};
}
const location = new URL('http://localhost/runs?activity='+process.argv[1]);
const context = vm.createContext({URL, URLSearchParams, Date,
  document:{getElementById(id){if(!nodes.has(id)) nodes.set(id,node()); return nodes.get(id)}, createElement:node},
  window:{location, history:{replaceState(state,title,url){location.href=url.href}}, setTimeout(){}},
  fetch:()=>new Promise(()=>{})});
vm.runInContext(require('node:fs').readFileSync(0,'utf8'),context);
context.runs = {current:[
  {issue_key:'PR-1', source:'github_pr', repository:'acme/service', repository_key:'service', connection_id:'github-team', workflow_run_id:1, status:'RUNNING'},
      {issue_key:'SER-1', source:'linear', repository:'service', connection_id:'linear-team', workflow_run_id:2, execution_id:'exec-linear-2', status:'RUNNING'},
  {issue_key:'OTHER', source:'custom', status:'RUNNING'}
], recent:[
  {issue_key:'PR-2', source:'bitbucket_pr', repository:'PROJ/service', repository_key:'service', workflow_family:'pr-fix', status:'SUCCESS',
   workflow_history:[{workflow_run_id:3, status:'SUCCESS'}]},
  {issue_key:'JIRA-1', source:'jira', status:'FAILED'}
]};
context.workspaces = [
  {external_id:'PR-1', source:'github_pr', repository:'service', outcome:'completed', seconds_remaining:60},
  {external_id:'SER-1', source:'linear', repository:'service', outcome:'completed', seconds_remaining:60}
];
function snapshot() {
  return {current:nodes.get('current-count').textContent, recent:nodes.get('recent-count').textContent,
    retained:nodes.get('retained-workspaces').children.map(n=>n.href),
    selected:Object.keys({all:1,prs:1,tickets:1}).filter(k=>nodes.get('filter-'+k).attributes['aria-pressed']==='true'),
    link:nodes.get('running-runs').children[0].href};
}
vm.runInContext('showMonitor(runs,workspaces)',context);
const initial = snapshot();
nodes.get('filter-tickets').listeners.click();
const tickets = snapshot();
context.runs.current.push({issue_key:'PR-3', source:'github_pr', status:'RUNNING'});
vm.runInContext('showMonitor(runs,workspaces)',context);
const refreshed = snapshot();
const counts = Object.fromEntries(['all','prs','tickets'].map(k=>[k,nodes.get('filter-count-'+k).textContent]));
nodes.get('filter-all').listeners.click();
const all = snapshot();
const allUrl = location.href;
nodes.get('filter-repository').listeners.change({target:{value:'service'}});
const repository = snapshot();
console.log(JSON.stringify({initial,tickets,refreshed,counts,all,url:allUrl,repository,repositoryBack:nodes.get('back-to-board').href}));
"""
    result = subprocess.run(
        ["node", "-e", harness, requested_activity], input=script, text=True,
        encoding="utf-8", capture_output=True, check=True, timeout=15,
    )
    data = json.loads(result.stdout)
    assert data["initial"]["selected"] == (["prs"] if requested_activity == "prs" else ["all"])
    assert data["initial"]["current"] == (1 if requested_activity == "prs" else 3)
    assert data["initial"]["recent"] == (1 if requested_activity == "prs" else 2)
    assert data["tickets"]["current"] == data["tickets"]["recent"] == 1
    assert data["tickets"] == data["refreshed"]
    assert len(data["tickets"]["retained"]) == 1
    from urllib.parse import parse_qs, urlsplit

    for link in data["tickets"]["retained"] + [data["tickets"]["link"]]:
        query = parse_qs(urlsplit(link).query)
        assert query["source"] == ["linear"]
        assert query["activity"] == ["tickets"]
    assert parse_qs(urlsplit(data["tickets"]["link"]).query)["execution_id"] == ["exec-linear-2"]
    assert data["counts"] == {"all": 6, "prs": 3, "tickets": 2}
    assert data["all"]["current"] == 4
    assert data["all"]["recent"] == 2
    assert data["repository"]["current"] == 2
    assert data["repository"]["recent"] == 1
    assert len(data["repository"]["retained"]) == 2
    assert parse_qs(urlsplit(data["repository"]["link"]).query)["repository"] == ["service"]
    assert data["repositoryBack"] == "/runs?repository=service"
    assert "activity" not in parse_qs(urlsplit(data["url"]).query)


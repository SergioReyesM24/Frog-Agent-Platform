"""Pull request publication policy and durable adoption, independent of forges."""

from dataclasses import asdict, dataclass
from typing import Protocol

from app.domain import WorkKind
from app.reviews.contracts import PullRequestIdentity
from app.storage.persistence import RunStore


@dataclass(frozen=True)
class PublishedPullRequest:
    identity: PullRequestIdentity
    url: str
    draft: bool


class PullRequestPublisherPort(Protocol):
    def ensure_pull_request(self, repository: str, base_branch: str, head_branch: str,
                            title: str, body: str, draft: bool) -> PublishedPullRequest: ...


@dataclass(frozen=True)
class PullRequestPlan:
    base_branch: str
    head_branch: str
    title: str
    body: str
    draft: bool


def plan_pull_request(execution: dict) -> PullRequestPlan | None:
    """Keep publication eligibility and validation policy in the core."""
    if execution["publication_status"] != "PUSHED":
        return None
    spec = execution["spec"]
    item = spec["work_item"]
    if item["kind"] == WorkKind.BUG.value and execution["validation_status"] != "PASS":
        return None
    head = execution["result_branch"] or spec.get("branch_name")
    if not head or not execution["result_commit_sha"]:
        raise ValueError("Published changes have no durable branch or commit identity")
    return PullRequestPlan(
        spec["base_branch"], head, f"{item['external_id']}: {item['title']}",
        f"{item['description']}\n\nValidation: {execution['validation_status']}\nCommit: {execution['result_commit_sha']}",
        execution["validation_status"] != "PASS",
    )


def ensure_execution_pull_request(store: RunStore, execution_id: str,
                                  publisher: PullRequestPublisherPort, repository: str) -> PublishedPullRequest | None:
    execution = store.get_task_execution(execution_id)
    if execution is None:
        raise ValueError("Cannot publish a pull request for an unknown execution")
    previous = execution.get("pull_request")
    if previous:
        return PublishedPullRequest(PullRequestIdentity(**previous["identity"]), previous["url"], previous["draft"])
    plan = plan_pull_request(execution)
    if plan is None:
        return None
    result = publisher.ensure_pull_request(
        repository, plan.base_branch, plan.head_branch, plan.title, plan.body, plan.draft,
    )
    store.save_execution_pull_request(execution_id, asdict(result))
    return result

"""Publish historical, informational acceptance using existing review comments."""

from urllib.parse import urlsplit

from app.reviews.contracts import PullRequestIdentity, ReviewPublisherPort, ReviewSource
from app.storage.persistence import RunStore


def publish_demo_evaluation(
    store: RunStore, evaluation_id: str, identity: PullRequestIdentity,
    source: ReviewSource, publisher: ReviewPublisherPort, dashboard_url: str,
) -> None:
    row = store.get_demo_evaluation(evaluation_id)
    if row is None or row["result"] is None:
        raise ValueError("evaluation has not finished")
    if row["request"]["repository"] != identity.repository_id:
        raise ValueError("evaluation repository does not match PR repository")
    url = urlsplit(dashboard_url)
    if url.scheme not in {"http", "https"} or not url.netloc or url.username or url.password or any(
        char in dashboard_url for char in "\r\n<>\" "
    ):
        raise ValueError("invalid dashboard URL")
    # Fetch on every retry: a successful external write may not have been acknowledged.
    snapshot = source.fetch_snapshot(identity)
    publisher.validate_snapshot(snapshot)
    sha = row["request"]["expected_sha"]
    state = row["result"]["status"] if snapshot.head_sha == sha and snapshot.state.lower() == "open" else "STALE"
    marker = f"evaluation-{evaluation_id}"
    body = (f"<!-- agent-review:v1:{marker} -->\n"
            f"Demo acceptance: {state} (informational; no approval granted).\n\n"
            f"Evaluated SHA: {sha}\nCurrent HEAD: {snapshot.head_sha}\n"
            f"Suite: {row['request']['suite']}\n"
            f"Assertions: {row['result']['passed']}/{row['result']['total']}\n\n"
            f"Historical evidence: {dashboard_url.rstrip('/')}/api/evaluations/{evaluation_id}\n")
    publisher.upsert_comment(snapshot, marker, body)

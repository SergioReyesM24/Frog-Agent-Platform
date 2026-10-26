"""Explicit GitHub publication of informational local demo acceptance."""

import argparse
import os

from app.integrations.forges.github.review import GitHubReviewProvider
from app.reviews.contracts import PullRequestIdentity
from app.reviews.evaluation_publication import publish_demo_evaluation
from app.storage.persistence import RunStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--evaluation", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--token-env", default="GITHUB_TOKEN")
    parser.add_argument("--api-url", default="https://api.github.com")
    parser.add_argument("--dashboard-url", required=True)
    args = parser.parse_args()
    token = os.environ.get(args.token_env)
    if not token:
        parser.error("configured token environment variable is missing")
    store = RunStore(args.database)
    try:
        with GitHubReviewProvider(args.owner, args.repository, token, base_url=args.api_url) as provider:
            identity = PullRequestIdentity("github_pr", provider.connection_id,
                                           f"{args.owner}/{args.repository}", str(args.pr))
            publish_demo_evaluation(store, args.evaluation, identity, provider, provider, args.dashboard_url)
    finally:
        store.close()


if __name__ == "__main__":
    main()

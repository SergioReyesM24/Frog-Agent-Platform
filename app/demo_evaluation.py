"""Deterministic, informational acceptance of the controlled HTTP demo."""

import argparse
import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from app.environments import DemoEnvironmentObserver, read_demo_json
from app.storage.persistence import RunStore

# Version changes whenever cases, oracle, budget or verdict policy change.
SUITE_VERSION = "demo-sum-v1"
EVALUATION_TIMEOUT_SECONDS = 10
CASES = (("positive", 2, 3, 5), ("zero", 0, 0, 0),
         ("negative", -2, -3, -5), ("mixed", -2, 3, 1))
SUITE = {"version": SUITE_VERSION, "cases": CASES, "repetitions": 1,
         "timeout_seconds": EVALUATION_TIMEOUT_SECONDS, "pass_threshold": 1.0, "policy": "informational"}
SUITE_HASH = hashlib.sha256(json.dumps(SUITE, sort_keys=True).encode()).hexdigest()


def evaluate_demo(store: RunStore, evaluation_id: str, observation_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", evaluation_id):
        raise ValueError("invalid evaluation id")
    observation = store.get_environment_observation(observation_id)
    if observation is None:
        raise ValueError("unknown environment observation")
    request = {"observation_id": observation_id, "repository": observation["request"]["repository"],
               "expected_sha": observation["request"]["expected_sha"],
               "suite": SUITE_VERSION, "suite_hash": SUITE_HASH, "policy": "informational"}
    admitted = store.ensure_demo_evaluation(evaluation_id, request)
    if admitted["result"] is not None:
        return admitted
    started = time.monotonic()
    assertions: list[dict[str, Any]] = []
    status, reason = "INCONCLUSIVE", "ENVIRONMENT_NOT_READY"
    observer = DemoEnvironmentObserver(store)
    deadline = min(datetime.fromisoformat(admitted["created_at"]).timestamp() + EVALUATION_TIMEOUT_SECONDS,
                   observation["snapshot"]["expires_at"])
    ready = observer.check(observation_id)
    if time.time() >= deadline:
        status, reason = "TIMEOUT", "EVALUATION_DEADLINE"
    elif ready["snapshot"]["status"] == "READY":
        status, reason = "PASS", "ALL_ASSERTIONS_PASSED"
        try:
            for case, left, right, expected in CASES:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise httpx.ReadTimeout("evaluation deadline")
                endpoint = observation["request"]["endpoint"].removesuffix("/deployment")
                payload = read_demo_json(endpoint + "/sum?" + urlencode({"left": left, "right": right}),
                                         min(2.0, remaining))
                if not isinstance(payload, dict) or payload.get("commit_sha") != request["expected_sha"] or payload.get("ready") is not True:
                    status, reason = "INCONCLUSIVE", "REVISION_OR_READINESS_UNVERIFIABLE"
                    break
                actual = payload.get("total")
                if type(actual) is not int or not -2000000 <= actual <= 2000000:
                    status, reason = "INCONCLUSIVE", "INVALID_RESPONSE_SCHEMA"
                    break
                assertions.append({"case": case, "expected": expected, "actual": actual,
                                   "passed": actual == expected})
            final = observer.check(observation_id)
            if time.time() >= deadline:
                status, reason = "TIMEOUT", "EVALUATION_DEADLINE"
            elif final["snapshot"]["status"] != "READY":
                status, reason = "INCONCLUSIVE", "ENVIRONMENT_INVALIDATED"
            elif status == "PASS" and any(not entry["passed"] for entry in assertions):
                status, reason = "FUNCTIONAL_FAILURE", "ASSERTION_FAILED"
        except httpx.TimeoutException:
            status, reason = "TIMEOUT", "HTTP_TIMEOUT"
        except httpx.HTTPError:
            status, reason = "INFRASTRUCTURE_FAILURE", "HTTP_UNAVAILABLE"
        except (ValueError, UnicodeError):
            status, reason = "INCONCLUSIVE", "INVALID_RESPONSE_SCHEMA"
    result = {"status": status, "reason": reason, "assertions": assertions,
              "passed": sum(entry["passed"] for entry in assertions), "total": len(CASES),
              "duration_seconds": round(time.monotonic() - started, 3), "finished_at": time.time()}
    store.finish_demo_evaluation(evaluation_id, result)
    saved = store.get_demo_evaluation(evaluation_id)
    assert saved is not None
    return saved


def compare_demo_results(baseline: dict, candidate: dict) -> dict:
    """Only complete observations of the identical fixed suite are comparable."""
    if any(row["request"].get("suite_hash") != SUITE_HASH for row in (baseline, candidate)):
        raise ValueError("suite or configuration differs")
    if baseline["request"]["repository"] != candidate["request"]["repository"]:
        raise ValueError("repository differs")
    results = [row["result"] for row in (baseline, candidate)]
    if any(result is None or result["status"] not in {"PASS", "FUNCTIONAL_FAILURE"}
           or len(result["assertions"]) != len(CASES) for result in results):
        return {"verdict": "INCONCLUSIVE"}
    delta = results[1]["passed"] - results[0]["passed"]
    return {"verdict": "IMPROVEMENT" if delta > 0 else "REGRESSION" if delta < 0 else "UNCHANGED",
            "delta_passed": delta, "total": len(CASES), "policy": "informational"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--environment", required=True)
    args = parser.parse_args()
    store = RunStore(args.database)
    try:
        result = evaluate_demo(store, args.id, args.environment)
        print(json.dumps(result, indent=2))
        return 0 if result["result"]["status"] == "PASS" else 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())

from copy import deepcopy

import pytest

from scripts.orders_lab_evaluation import CASES, SUITE_HASH, compare, validate_target


def result(passed, status="FUNCTIONAL_FAILURE"):
    return {"suite_hash": SUITE_HASH, "repository": "SergioReyesM24/frog-orders-lab", "status": status,
            "assertions": [{"case": str(index), "passed": index in passed} for index in range(len(CASES) + 1)]}


def test_new_passes_cannot_hide_a_regression():
    comparison = compare(result({0, 1}), result({0, 2, 3, 4}))
    assert comparison == {"verdict": "REGRESSION", "regressions": ["1"], "improvements": ["2", "3", "4"]}


def test_improvement_and_unchanged():
    assert compare(result({0}), result({0, 1}))["verdict"] == "IMPROVEMENT"
    assert compare(result({0}), result({0}))["verdict"] == "UNCHANGED"


@pytest.mark.parametrize("state", ["INCONCLUSIVE", "TIMEOUT", "INFRASTRUCTURE_FAILURE"])
def test_incomplete_evaluation_is_never_comparable(state):
    assert compare(result({0}), result({0, 1}, state)) == {"verdict": "INCONCLUSIVE"}


def test_wrong_suite_and_missing_cases():
    changed = deepcopy(result({0}))
    changed["suite_hash"] = "different"
    with pytest.raises(ValueError, match="suite"):
        compare(result({0}), changed)
    changed = result({0})
    changed["assertions"].pop()
    assert compare(result({0}), changed) == {"verdict": "INCONCLUSIVE"}


@pytest.mark.parametrize("url", ["http://example.com:8080", "http://127.0.0.1:8080/path", "http://user@127.0.0.1:8080", "http://127.0.0.1:8080?next=foo"])
def test_only_operator_loopback_targets_are_allowed(url):
    with pytest.raises(ValueError):
        validate_target(url, "a" * 40)

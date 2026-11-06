from copy import deepcopy

import pytest
from fastapi import HTTPException

from app.web.setup import _apply_jira_type_branches, _jira_type_branches
from app.workflows.router import WorkflowRouter


def test_jira_branch_edit_preserves_workflows_and_other_sources(tmp_path):
    for name in ("default", "bug", "review"):
        (tmp_path / f"{name}.yaml").write_text("name: example\nsteps: []\n")
    configuration = {
        "routing": {
            "default": "default.yaml",
            "by_source_and_type": {
                "jira": {
                    "Bug": "bug.yaml",
                    "Incidencia": {"workflow": "review.yaml", "base_branch": "old"},
                },
                "linear": {"Bug": "bug.yaml"},
            },
        }
    }
    _apply_jira_type_branches(
        configuration,
        [
            {"issue_type": "Bug", "base_branch": " develop "},
            {"issue_type": "Feature", "base_branch": "release"},
        ],
    )
    router = WorkflowRouter(tmp_path, configuration["routing"])
    assert (
        router.require_source_and_type("jira", "Bug").workflow_path
        == tmp_path / "bug.yaml"
    )
    assert router.require_source_and_type("jira", "Bug").base_branch == "develop"
    assert router.require_source_and_type("jira", "Incidencia").base_branch is None
    assert (
        router.require_source_and_type("jira", "Incidencia").workflow_path
        == tmp_path / "review.yaml"
    )
    assert (
        router.require_source_and_type("jira", "Feature").workflow_path
        == tmp_path / "default.yaml"
    )
    assert router.require_source_and_type("linear", "Bug").base_branch is None
    assert _jira_type_branches(configuration) == [
        {"issue_type": "Bug", "base_branch": "develop"},
        {"issue_type": "Feature", "base_branch": "release"},
    ]
    _apply_jira_type_branches(configuration, [])
    assert _jira_type_branches(configuration) == []
    assert router.require_source_and_type("jira", "Bug").base_branch == "develop"
    assert (
        WorkflowRouter(tmp_path, configuration["routing"])
        .require_source_and_type("jira", "Bug")
        .base_branch
        is None
    )


@pytest.mark.parametrize(
    "rules",
    [
        None,
        {},
        [{}],
        [{"issue_type": "Bug", "base_branch": ""}],
        [{"issue_type": "Bug", "base_branch": "-bad"}],
        [
            {"issue_type": "Bug", "base_branch": "one"},
            {"issue_type": " Bug ", "base_branch": "two"},
        ],
    ],
)
def test_invalid_jira_rules_do_not_mutate_configuration(rules):
    configuration = {"routing": {"default": "default.yaml"}}
    before = deepcopy(configuration)
    with pytest.raises(HTTPException):
        _apply_jira_type_branches(configuration, rules)
    assert configuration == before

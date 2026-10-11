import pytest

from app.domain import WorkItem
from app.storage.persistence import RunStore


def test_adoption_keeps_cursor_and_run_history(tmp_path):
    store = RunStore(tmp_path / "state.db")
    store.set_poll_cursor("custom_source", "task", True, "activity")
    item = WorkItem(
        "custom_source",
        "task",
        "review",
        "open",
        "title",
        "",
        "repo",
        "topic",
        tmp_path,
    )
    item_id = store.save_work_item(item)
    run_id = store.start_workflow(item_id, "review")
    assert store.adopt_legacy_connection("custom_source", "workspace-1") == 2
    assert (
        store.get_poll_cursor("custom_source", "task", connection_id="workspace-1")[
            "cursor"
        ]
        == "activity"
    )
    assert store.get_poll_cursor("custom_source", "task") is None
    assert store.get_run(run_id)["connection_id"] == "workspace-1"
    assert store.adopt_legacy_connection("custom_source", "workspace-1") == 0


def test_conflicting_adoption_rolls_back_without_overwriting(tmp_path):
    store = RunStore(tmp_path / "state.db")
    store.set_poll_cursor("custom_source", "task", True, "old")
    store.set_poll_cursor(
        "custom_source", "task", True, "new", connection_id="workspace-1"
    )
    with pytest.raises(ValueError, match="conflict"):
        store.adopt_legacy_connection("custom_source", "workspace-1")
    assert store.get_poll_cursor("custom_source", "task")["cursor"] == "old"
    assert (
        store.get_poll_cursor("custom_source", "task", connection_id="workspace-1")[
            "cursor"
        ]
        == "new"
    )

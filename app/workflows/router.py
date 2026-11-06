"""Select configured workflow files for work items from any source."""

from dataclasses import dataclass
from pathlib import Path

from app.domain import WorkItem, WorkKind
from app.paths import PROJECT_ROOT


@dataclass(frozen=True)
class WorkflowRoute:
    workflow_path: Path
    base_branch: str | None = None


class WorkflowRouter:
    def __init__(self, config_root: Path, routing: dict | None = None):
        self._config_root = config_root.resolve()
        self._by_source_and_type: dict[str, dict[str, WorkflowRoute]] = {}
        self._pull_request_review = (
            PROJECT_ROOT / "workflows" / "pr-review.yaml"
        )
        if not self._pull_request_review.is_file():
            raise FileNotFoundError(
                f"Bundled pull request workflow does not exist: {self._pull_request_review}"
            )
        self._default = WorkflowRoute(PROJECT_ROOT / "workflows" / "simple-change.yaml")
        if not self._default.workflow_path.is_file():
            raise FileNotFoundError(f"Bundled workflow file does not exist: {self._default.workflow_path}")
        if routing is None:
            return
        if not isinstance(routing, dict):
            raise TypeError("routing must be an object")
        if not routing:
            raise ValueError("routing.default must be configured, or provide explicit type routes")

        if "default" in routing:
            self._default = WorkflowRoute(
                self._workflow_path(routing["default"], "routing.default")
            )
        overrides = routing.get("by_source_and_type", {})
        if not isinstance(overrides, dict):
            raise TypeError("routing.by_source_and_type must be an object")

        for source, types in overrides.items():
            if not isinstance(source, str) or not source.strip():
                raise ValueError("routing.by_source_and_type source must be nonempty")
            if not isinstance(types, dict):
                raise TypeError(
                    f"routing.by_source_and_type.{source} must be an object"
                )
            self._by_source_and_type[source] = {}
            for item_type, path in types.items():
                if not isinstance(item_type, str) or not item_type.strip():
                    raise ValueError(
                        f"routing.by_source_and_type.{source} type must be nonempty"
                    )
                field = f"routing.by_source_and_type.{source}.{item_type}"
                self._by_source_and_type[source][item_type] = self._route(path, field)

    def _route(self, value: object, field: str) -> WorkflowRoute:
        if isinstance(value, str):
            return WorkflowRoute(self._workflow_path(value, field))
        if not isinstance(value, dict):
            raise TypeError(f"{field} must be a workflow path or an object")
        unknown = value.keys() - {"workflow", "base_branch"}
        if unknown:
            raise ValueError(
                f"{field} has unknown fields: {', '.join(sorted(unknown))}"
            )
        workflow_path = (
            self._workflow_path(value["workflow"], f"{field}.workflow")
            if "workflow" in value else self._default.workflow_path
        )
        base_branch = value.get("base_branch")
        if base_branch is not None and (
            not isinstance(base_branch, str)
            or not base_branch.strip()
            or base_branch.startswith("-")
        ):
            raise ValueError(f"{field}.base_branch must be a branch name")
        return WorkflowRoute(workflow_path, base_branch)

    def _workflow_path(self, value: object, field: str) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a nonempty relative path")
        relative_path = Path(value)
        if relative_path.is_absolute():
            raise ValueError(f"{field} must be relative to config_root")
        path = (self._config_root / relative_path).resolve()
        if not path.is_relative_to(self._config_root):
            raise ValueError(f"{field} must stay within config_root")
        if not path.is_file():
            raise FileNotFoundError(f"{field} workflow file does not exist: {path}")
        return path

    def for_item(self, item: WorkItem) -> WorkflowRoute:
        route = self.for_source_and_type(item.source, item.type)
        if route is not self._default:
            return route
        if item.kind is WorkKind.CODE_REVIEW:
            return WorkflowRoute(self._pull_request_review)
        return route

    def for_source_and_type(self, source: str, item_type: str) -> WorkflowRoute:
        configured = self._by_source_and_type.get(source, {}).get(item_type)
        if configured is not None:
            return configured
        return self._default

    def configured_types(self, source: str) -> list[str]:
        """Published aliases only; the default is not an admission permission."""
        return sorted(self._by_source_and_type.get(source, {}))

    def require_source_and_type(self, source: str, item_type: str) -> WorkflowRoute:
        """Resolve an explicit route without inheriting the default workflow."""
        configured = self._by_source_and_type.get(source, {}).get(item_type)
        if configured is None:
            raise ValueError("No explicit workflow route is configured for this source and type")
        return configured

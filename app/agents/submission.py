"""Structured results agents may submit to the orchestrator."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.policy import SubmissionMode


class PrFixSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["fixed", "already_resolved", "cannot_fix", "tests_unrelated"]
    summary: str = Field(min_length=1)

    @field_validator("summary")
    @classmethod
    def require_nonblank_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(description="Short description of the finding")
    category: str = Field(description="Finding category")
    severity: Literal["HIGH", "MEDIUM", "LOW"]
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False, strict=False)
    path: str | None = None
    line: int | None = Field(default=None, gt=0)
    evidence: list[str] = Field(default_factory=list)
    impact: str | None = None
    suggestion: str | None = None

    @field_validator("title", "category")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("confidence", mode="before")
    @classmethod
    def require_numeric_confidence(cls, value: object) -> object:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("must be a number")
        return value


class ReviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    comment_id: str | int
    text: str

    @field_validator("comment_id", mode="before")
    @classmethod
    def require_comment_identity(cls, value: object) -> object:
        if value is True or value is False:
            raise ValueError("comment identity must be a string or positive integer")
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.strip() and "\x00" not in value:
            return value
        raise ValueError("comment identity must be a nonempty string or positive integer")

    @field_validator("text")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class ReviewSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str
    findings: list[ReviewFinding]
    responses: list[ReviewResponse]

    @field_validator("summary")
    @classmethod
    def require_nonblank_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def validate_responses(self) -> "ReviewSubmission":
        ids = [str(response.comment_id) for response in self.responses]
        if len(ids) > 1:
            raise ValueError("at most one comment response is allowed")
        if len(ids) != len(set(ids)):
            raise ValueError("comment responses must have unique IDs")
        return self


class BugReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    severity: Literal["high", "medium", "low"]
    file: str | None = None
    line: int | None = Field(default=None, gt=0)
    description: str

    @field_validator("description")
    @classmethod
    def require_nonblank_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("file")
    @classmethod
    def require_nonblank_file(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value


class BugReviewSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["approved", "needs_changes"]
    summary: str
    findings: list[BugReviewFinding] = Field(default_factory=list)

    @field_validator("summary")
    @classmethod
    def require_nonblank_summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class IssueCommentSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    body: str

    @field_validator("body")
    @classmethod
    def require_nonblank_body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class InvestigationSubmission(BaseModel):
    """A code-grounded hypothesis, or a request for missing evidence."""

    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["reproducible", "needs_evidence"]
    suspected_component: str | None = None
    hypothesis: str | None = None
    evidence: list[str] = Field(default_factory=list)
    suggested_reproduction: str | None = None
    missing_evidence: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_useful_result(self) -> "InvestigationSubmission":
        if self.status == "reproducible" and (
            not self.suspected_component
            or not self.suspected_component.strip()
            or not self.hypothesis
            or not self.hypothesis.strip()
            or not self.suggested_reproduction
            or not self.suggested_reproduction.strip()
            or not self.evidence
        ):
            raise ValueError(
                "reproducible investigations need a component, hypothesis, "
                "code evidence and reproduction strategy"
            )
        if self.status == "needs_evidence" and not self.missing_evidence:
            raise ValueError("needs_evidence must identify what is missing")
        if any(not value.strip() for value in (*self.evidence, *self.missing_evidence)):
            raise ValueError("evidence entries must not be blank")
        return self


class BugFollowUpFinding(BaseModel):
    """A user-confirmed bug report that starts a follow-up workflow."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(max_length=200)
    description: str = Field(max_length=4000)
    impact: str = Field(max_length=2000)
    suggested_reproduction: str = Field(max_length=4000)
    evidence: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("title", "description", "impact", "suggested_reproduction")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("evidence")
    @classmethod
    def require_nonblank_evidence(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("evidence entries must not be blank")
        return value


def validate_submission_payload(mode: SubmissionMode, payload: object) -> dict:
    """Validate one submission payload and return its shared AgentResult shape."""
    models: dict[SubmissionMode, type[BaseModel]] = {
        SubmissionMode.REVIEW: ReviewSubmission,
        SubmissionMode.BUG_REVIEW: BugReviewSubmission,
        SubmissionMode.ISSUE_COMMENT: IssueCommentSubmission,
        SubmissionMode.INVESTIGATION: InvestigationSubmission,
        SubmissionMode.PR_FIX: PrFixSubmission,
    }
    model = models[mode].model_validate(payload)
    return {"kind": mode.value, "payload": model.model_dump(mode="json")}

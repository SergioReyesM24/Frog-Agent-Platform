import pytest
from pydantic import ValidationError

from app.agents.submission import ReviewResponse


@pytest.mark.parametrize("identity", [42, "42", "opaque:comment:abc", "github-node-id"])
def test_review_response_accepts_provider_opaque_identity(identity):
    assert ReviewResponse(comment_id=identity, text="Response").comment_id == identity


@pytest.mark.parametrize("identity", [True, False, 0, -1, "", "  ", None, 1.5])
def test_invalid_comment_identity_is_rejected(identity):
    with pytest.raises(ValidationError):
        ReviewResponse(comment_id=identity, text="Response")

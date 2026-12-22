"""One advisory storyboard pass, no loops or additional author calls."""
from typing import Literal

from .contracts import Contract


class QualityReviewResult(Contract):
    status: Literal["accepted", "revised", "unavailable"]
    reason: Literal["none", "reviewer_missing", "provider_unavailable",
                    "invalid_reply", "budget", "already_attempted", "regressed"]
    storyboard: dict

    def audit(self):
        return {"status": self.status, "reason": self.reason,
                "human_review_required": True, "second_pass": False}

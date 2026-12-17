"""Answer blocks shown in the owner's feed.

The server builds links, numbers and tables from the registry and the database. The model only
supplies words, so a wrong link or invented figure cannot reach the screen. A block that fails
validation is dropped; the owner always still has the text.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

# Pages outside Studio that a link block may open. Everything else must be a Studio path.
EXTERNAL_HOSTS = frozenset({"servgo.ru", "growth.servgo.ru"})
MAX_TOOL_FORM_FIELDS = 15


def safe_href(href: str) -> bool:
    # Browsers normalize control characters, backslashes and dot segments;
    # validate the decoded path, not only the raw prefix.
    if not href or any(ord(c) < 32 or ord(c) == 127 for c in href) or "\\" in href:
        return False
    try:
        parts = urlsplit(href)
        path = unquote(parts.path)
        if (any(ord(c) < 32 or ord(c) == 127 for c in path) or "\\" in path
                or "//" in path or any(p in {".", ".."} for p in path.split("/"))):
            return False
        if not parts.scheme and not parts.netloc:
            return href.startswith("/") and any(path == p or path.startswith(p + "/")
                                                for p in ("/studio", "/intelligence"))
        return (parts.scheme == "https" and (parts.hostname or "") in EXTERNAL_HOSTS
                and parts.username is None and parts.password is None and parts.port in (None, 443))
    except ValueError:
        return False


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextBlock(_Block):
    type: Literal["text"] = "text"
    text: str


class ClarificationBlock(_Block):
    """Model-suggested conversational answers only, never callable actions."""
    type: Literal["clarification"] = "clarification"
    options: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(min_length=2, max_length=4)


class FormOption(_Block):
    value: str = Field(max_length=60)
    label: str = Field(min_length=1, max_length=100)


class ToolFormField(_Block):
    name: str = Field(pattern=r"^[a-z][a-z_]{0,39}$")
    label: str = Field(min_length=1, max_length=100)
    kind: Literal["select", "text", "integer"]
    value: str = Field(default="", max_length=12000)
    required: bool = False
    options: list[FormOption] = Field(default_factory=list, max_length=20)
    min_length: int | None = Field(default=None, ge=0)
    max_length: int | None = Field(default=None, ge=1, le=12000)
    minimum: int | None = None
    maximum: int | None = None


class ToolFormBlock(_Block):
    type: Literal["tool_form"] = "tool_form"
    capability: Literal["list_tasks", "list_publications", "show_schedule", "show_insights", "create_post", "create_package", "whiteboard_video", "create_creative"]
    title: str = Field(min_length=1, max_length=100)
    fields: list[ToolFormField] = Field(min_length=1, max_length=MAX_TOOL_FORM_FIELDS)
    revision: int = Field(default=0, ge=0)
    submit_label: Literal["Показать результат", "Подготовить подтверждение"] = "Показать результат"


class Chip(_Block):
    """A complete request: pressing it sends the capability and parameters at once."""
    label: str = Field(min_length=1, max_length=80)
    capability: str = Field(min_length=1, max_length=60)
    params: dict[str, str] = Field(default_factory=dict)


class ChipsBlock(_Block):
    type: Literal["chips"] = "chips"
    items: list[Chip]


class Link(_Block):
    label: str = Field(min_length=1, max_length=80)
    href: str

    def model_post_init(self, __context) -> None:
        if not safe_href(self.href):
            raise ValueError("Link target is not allowed")


class LinksBlock(_Block):
    type: Literal["links"] = "links"
    items: list[Link]


class TableBlock(_Block):
    type: Literal["table"] = "table"
    columns: list[str]
    rows: list[list[str]]

    def model_post_init(self, __context) -> None:
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("Table rows must match the columns")


class ChartPoint(_Block):
    label: str = Field(min_length=1, max_length=100)
    value: float = Field(ge=0, allow_inf_nan=False)


class ChartBlock(_Block):
    """Server-computed nonnegative, comparable metrics; never model-produced data."""
    type: Literal["chart"] = "chart"
    kind: Literal["bar", "line", "donut"] = "bar"
    title: str = Field(min_length=1, max_length=120)
    unit: Literal["шт", "чел", "шт/день"]
    period: str = Field(min_length=1, max_length=100)
    source: Literal["BookingBot"] = "BookingBot"
    note: str = Field(default="", max_length=300)
    points: list[ChartPoint] = Field(min_length=2, max_length=53)

    def model_post_init(self, __context) -> None:
        if self.kind != "line" and len(self.points) > 8:
            raise ValueError("Too many categories")
        if self.kind == "donut" and (self.unit != "шт" or not any(p.value for p in self.points)):
            raise ValueError("A distribution requires nonzero counts")


class MetricsSummaryBlock(_Block):
    type: Literal["metrics_summary"] = "metrics_summary"
    title: str = Field(min_length=1, max_length=120)
    unit: Literal["шт"] = "шт"
    period: str = Field(min_length=1, max_length=100)
    source: Literal["BookingBot"] = "BookingBot"
    points: list[ChartPoint] = Field(min_length=1, max_length=4)


class CalendarDay(_Block):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    label: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=1, max_length=160)
    rows: list[list[str]] = Field(default_factory=list, max_length=100)


class CalendarBlock(_Block):
    """Read-only scoped schedule, not an availability promise or booking action."""
    type: Literal["calendar"] = "calendar"
    title: str = Field(min_length=1, max_length=120)
    source: Literal["BookingBot"] = "BookingBot"
    timezone: Literal["Europe/Moscow"] = "Europe/Moscow"
    columns: list[str] = Field(min_length=1, max_length=5)
    days: list[CalendarDay] = Field(min_length=1, max_length=7)

    def model_post_init(self, __context) -> None:
        dates = [date.fromisoformat(day.date) for day in self.days]
        if any(b - a != timedelta(days=1) for a, b in zip(dates, dates[1:])):
            raise ValueError("Calendar dates must be consecutive and ordered")
        if any(len(row) != len(self.columns) for day in self.days for row in day.rows):
            raise ValueError("Calendar rows must match columns")


class ResourceItem(_Block):
    """One clickable resource with its own status, never a detached text/link pair."""
    kind: Literal["video", "post", "plan", "material", "task", "publication"] = "material"
    video_format: Literal["whiteboard_marker", "motion_lite"] | None = None
    title: str = Field(min_length=1, max_length=140)
    status: str = Field(max_length=80)
    href: str
    detail: str = Field(default="", max_length=1000)
    link_label: str = Field(default="", max_length=80)

    def model_post_init(self, __context) -> None:
        if not safe_href(self.href):
            raise ValueError("Resource target is not allowed")


class ResourceListBlock(_Block):
    type: Literal["resource_list"] = "resource_list"
    items: list[ResourceItem] = Field(min_length=1, max_length=16)
    title: str = Field(default="", max_length=120)
    filterable: bool = False


class TaskBlock(_Block):
    type: Literal["task"] = "task"
    task_id: str
    title: str
    status: str
    href: str

    def model_post_init(self, __context) -> None:
        if not safe_href(self.href):
            raise ValueError("Link target is not allowed")


class MaterialBlock(_Block):
    """A ready material shown as a card. Its buttons are ordinary chips and links next to it."""
    type: Literal["material"] = "material"
    artifact_id: str
    kind: str = Field(max_length=40)
    video_format: Literal["whiteboard_marker", "motion_lite"] | None = None
    title: str = Field(max_length=300)
    status: str = Field(max_length=40)
    excerpt: str = Field(default="", max_length=800)
    # A real stored post body, never model-fabricated preview text.
    body: str = Field(default="", max_length=12000)
    truncated: bool = False
    can_revise: bool = False
    version: int = Field(default=1, ge=1)
    revision_of: str | None = Field(default=None, max_length=64)
    href: str

    def model_post_init(self, __context) -> None:
        if not safe_href(self.href):
            raise ValueError("Link target is not allowed")


class AdminBookingDraftBlock(_Block):
    type: Literal["admin_booking_draft"] = "admin_booking_draft"
    params: dict[str, str]
    contacts: list[dict] = Field(default_factory=list, max_length=10)
    services: list[dict] = Field(default_factory=list, max_length=50)
    resources: list[dict] = Field(default_factory=list, max_length=50)
    missing: list[str] = Field(default_factory=list, max_length=6)
    availability: Literal["incomplete", "available", "unavailable", "choose_time", "unknown"] = "incomplete"
    suggested_times: list[Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]] = Field(default_factory=list, max_length=6)


class NewBookingContactBlock(_Block):
    type: Literal["new_booking_contact"] = "new_booking_contact"


class MailCampaignBlock(_Block):
    """Opaque campaign reference for private status and controls."""
    type: Literal["mail_campaign"] = "mail_campaign"
    campaign_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class MailDraftsBlock(_Block):
    """Opaque cohort reference. Private drafts are loaded on demand, not stored in chat."""
    type: Literal["mail_drafts"] = "mail_drafts"
    campaign_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class ConfirmBlock(_Block):
    """Asks before an action with consequences. Voice 'yes' answers only the latest open card."""
    type: Literal["confirm"] = "confirm"
    confirmation_id: str
    title: str
    details: list[str] = Field(default_factory=list)
    confirm_label: str = "Подтвердить"
    cancel_label: str = "Отмена"
    # Shown on the card so nobody confirms a payment they did not understand.
    paid: bool = False
    state: Literal["pending", "confirmed", "declined"] = "pending"
    revision: int = Field(default=0, ge=0)
    editable: dict | None = None
    change_preview: dict | None = None
    booking_preview: dict | None = None
    booking_operation: str | None = None


class PlanResultStep(_Block):
    """Distinguish workflow dispatch state from a queued task's live state."""
    kind: Literal["read", "queued_post"] = "read"
    title: str = Field(min_length=1, max_length=100)
    status: Literal["pending", "waiting_approval", "completed", "no_data", "failed", "declined", "skipped"]
    task_status: Literal["queued", "running", "waiting_approval", "completed", "failed",
                         "cancelled", "unavailable"] | None = None
    # Only the server constructs this path from a product-scoped, awaiting-approval Artifact.
    review_href: str | None = None
    detail: str = Field(max_length=600)
    blocks: list[Annotated[
        TextBlock | ChipsBlock | LinksBlock | TableBlock | ChartBlock | MetricsSummaryBlock | CalendarBlock | ResourceListBlock | TaskBlock | MaterialBlock,
        Field(discriminator="type"),
    ]] = Field(default_factory=list, max_length=8)

    def model_post_init(self, __context) -> None:
        if self.review_href is not None and not safe_href(self.review_href):
            raise ValueError("Review material link target is not allowed")


class WorkflowApproval(_Block):
    """Visual proposal only; only the authenticated workflow API executes it."""
    title: str = Field(min_length=1, max_length=100)
    details: list[str] = Field(default_factory=list, max_length=8)
    confirm_label: str = Field(default="Подтвердить", max_length=60)
    paid: bool = False
    position: int = Field(ge=0, le=2)


class WorkflowTaskSummary(_Block):
    """Live status counters: dispatch completion is not content completion."""
    total: int = Field(ge=0, le=3)
    queued: int = Field(default=0, ge=0, le=3)
    running: int = Field(default=0, ge=0, le=3)
    waiting_approval: int = Field(default=0, ge=0, le=3)
    completed: int = Field(default=0, ge=0, le=3)
    failed: int = Field(default=0, ge=0, le=3)
    cancelled: int = Field(default=0, ge=0, le=3)
    unavailable: int = Field(default=0, ge=0, le=3)
    # Generated content may need review even after Task.status == completed.
    review_pending: int = Field(default=0, ge=0, le=3)


class WorkflowBlock(_Block):
    type: Literal["workflow"] = "workflow"
    workflow_id: str | None = Field(default=None, max_length=36)
    title: str = Field(min_length=1, max_length=100)
    status: Literal["running", "waiting_approval", "completed", "failed", "cancelled"] | None = None
    revision: int = Field(default=0, ge=0)
    approval: WorkflowApproval | None = None
    task_summary: WorkflowTaskSummary | None = None
    can_retry_read: bool = False
    steps: list[PlanResultStep] = Field(min_length=2, max_length=3)


Block = Annotated[
    TextBlock | ClarificationBlock | ToolFormBlock | ChipsBlock | LinksBlock | TableBlock | ChartBlock | MetricsSummaryBlock | CalendarBlock | ResourceListBlock | TaskBlock | MaterialBlock | AdminBookingDraftBlock | NewBookingContactBlock | MailDraftsBlock | MailCampaignBlock | ConfirmBlock | WorkflowBlock,
    Field(discriminator="type"),
]
_adapter: TypeAdapter[Block] = TypeAdapter(Block)


def clean_blocks(raw: list[dict]) -> list[dict]:
    """Keep only valid blocks, as plain dicts ready for JSON storage."""
    kept: list[dict] = []
    for item in raw:
        try:
            block = _adapter.validate_python(item).model_dump(mode="json")
            if block.get("type") == "confirm" and block.get("booking_preview") is None:
                block.pop("booking_preview", None)
                block.pop("booking_operation", None)
            if block.get("type") == "material" and block.get("video_format") is None:
                block.pop("video_format", None)
            if block.get("type") == "resource_list":
                for resource in block["items"]:
                    if resource.get("video_format") is None:
                        resource.pop("video_format", None)
            kept.append(block)
        except (ValidationError, ValueError, TypeError):
            continue
    return kept

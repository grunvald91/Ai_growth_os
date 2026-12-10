"""Reviewed ClaudeHub image-generation choices shared by the video entry points.

Provider readiness is checked against the authenticated catalogue before generation.
Never infer image capability from a model name or silently change an approved model.
"""
from typing import Literal
from html import escape

DEFAULT_IMAGE_MODEL = "gemini-3.1-flash-image"
GPT_IMAGE_MODEL = "gpt-image-2.5-sunburst"  # Legacy recovery and saved jobs.
VideoImageModel = Literal[
    "gemini-3.1-flash-image",
    "gpt-image-2.6",
    "gpt-image-2.6-flare",
    "gpt-image-2.6-sunburst",
    "gpt-image-2.5-sunburst",
]
IMAGE_MODEL_LABELS = {
    DEFAULT_IMAGE_MODEL: "Gemini 3.1 Flash Image",
    "gpt-image-2.6": "GPT Image 2.6",
    "gpt-image-2.6-flare": "GPT Image 2.6 Flare",
    "gpt-image-2.6-sunburst": "GPT Image 2.6 Sunburst",
    GPT_IMAGE_MODEL: "GPT Image 2.5",
}
CLAUDEHUB_IMAGE_MODELS = frozenset(IMAGE_MODEL_LABELS)
GPT_IMAGE_MODELS = frozenset(model for model in IMAGE_MODEL_LABELS if model.startswith("gpt-image-"))


def image_model_options(selected=DEFAULT_IMAGE_MODEL, *, provider=False):
    return "".join(
        f'<option value="{escape(value, quote=True)}"'
        + (" selected" if selected == value else "")
        + f'>{escape(label)}{" · ClaudeHub" if provider else ""}</option>'
        for value, label in IMAGE_MODEL_LABELS.items()
    )

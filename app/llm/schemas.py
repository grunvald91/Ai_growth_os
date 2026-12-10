from typing import Any, Literal
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator


class LLMMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class LLMTool(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    description: str = Field(max_length=4000)
    parameters: dict[str, Any]


class LLMToolCall(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    name: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    arguments: str = Field(max_length=16000)


class LLMRequest(BaseModel):
    messages: list[LLMMessage]
    system_prompt: str | None = None
    model: str | None = None
    max_tokens: int = Field(default=1024, gt=0)
    temperature: float | None = Field(default=None, ge=0, le=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    response_schema: dict[str, Any] | None = None
    tools: list[LLMTool] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def exclusive_output_contract(self):
        if self.tools and self.response_schema is not None:
            raise ValueError("Tool calls and structured response are mutually exclusive")
        if len({tool.name for tool in self.tools}) != len(self.tools):
            raise ValueError("Duplicate tool names")
        return self


class LLMUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class LLMResponse(BaseModel):
    content: str
    model: str
    usage: LLMUsage | None = None
    stop_reason: str | None = None
    tool_calls: list[LLMToolCall] = Field(default_factory=list, max_length=1)
    quality_review: dict[str, Any] | None = None
    # Router estimate using operator-entered rates, not a billed amount.
    estimated_cost_usd: Decimal | None = Field(default=None, ge=0)

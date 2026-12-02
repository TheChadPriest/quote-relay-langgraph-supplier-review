from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Scenario = Literal["normal", "retry", "fallback", "blocked"]
Mode = Literal["offline", "llm"]
Branch = Literal["cost", "delivery"]
Source = Literal["primary", "snapshot", "unavailable"]
Money = Decimal


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Quote(InputModel):
    quote_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    supplier: str = Field(min_length=1, max_length=100)
    unit_price: Money = Field(gt=0, max_digits=12, decimal_places=4)
    freight: Money = Field(ge=0, max_digits=12, decimal_places=4)
    lead_days: int | None = Field(ge=1, le=3650)


class PurchaseCase(InputModel):
    item: str = Field(min_length=1, max_length=160)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    quantity: int = Field(ge=1, le=1_000_000)
    budget: Money = Field(gt=0, max_digits=16, decimal_places=4)
    max_lead_days: int = Field(ge=1, le=3650)
    quotes: list[Quote] = Field(min_length=2, max_length=20)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({quote.quote_id for quote in self.quotes}) != len(self.quotes):
            raise ValueError("Quote IDs must be unique.")
        return self


class RunRequest(InputModel):
    scenario: Scenario = "fallback"
    mode: Mode = "offline"
    purchase: PurchaseCase | None = None

    @model_validator(mode="after")
    def demo_only_faults(self):
        if self.purchase is not None and self.scenario != "normal":
            raise ValueError("Use the normal scenario with a custom purchase case.")
        return self


class Plan(BaseModel):
    objective: str
    cost_assignment: str
    delivery_assignment: str
    review_standard: str


class AgentNote(BaseModel):
    observation: str


class BranchResult(BaseModel):
    source: Source
    attempts: int
    facts: dict[str, str | int | None]
    observation: str


class ReviewNote(BaseModel):
    planner: str
    cost: str
    delivery: str
    summary: str
    concerns: list[str]


class QuoteDecision(BaseModel):
    quote_id: str
    supplier: str
    total: Money
    lead_days: int | None
    status: Literal["eligible", "excluded", "unverified"]
    reasons: list[str]


class Review(BaseModel):
    disposition: Literal["recommend", "human_review", "no_eligible_quote"]
    recommended_id: str | None
    leading_id: str | None
    summary: str
    reasons: list[str]
    quotes: list[QuoteDecision]
    agent_review: ReviewNote

"""JSON shapes the LLM must return. Code validates them and renders Markdown; the LLM never formats documents."""
from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["BA", "Dev", "QA", "PO", "Any"]
CaseType = Literal["positive", "negative", "boundary", "security", "regression", "api"]
Prio = Literal["High", "Medium", "Low"]
Status = Literal["CONFIRMED", "ASSUMED", "BLOCKED"]


class Q(BaseModel):
    question: str
    why: str = ""
    options: list[str] = Field(default_factory=list)
    default: str = ""
    role: Role = "Any"
    blocks: list[str] = Field(default_factory=list)


# ---- planner -------------------------------------------------------------
class Req(BaseModel):
    key: str
    statement: str
    clarity: Literal["clear", "partial", "unknown"] = "clear"
    sources: list[str] = Field(default_factory=list)
    notes: str = ""


class UseCase(BaseModel):
    key: str
    name: str
    covers: list[str] = Field(default_factory=list)
    actor: str = ""
    business_role: str = ""
    business_value: str = ""
    preconditions: list[str] = Field(default_factory=list)
    main_flow: list[str] = Field(default_factory=list)
    alternate_flows: list[str] = Field(default_factory=list)
    exception_flows: list[str] = Field(default_factory=list)
    postconditions: list[str] = Field(default_factory=list)


class Assumption(BaseModel):
    key: str
    text: str


class PlannerOut(BaseModel):
    summary: str = ""
    requirements: list[Req]
    use_cases: list[UseCase] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    questions: list[Q] = Field(default_factory=list)
    needs_exploration: bool = False
    exploration_targets: list[str] = Field(default_factory=list)


# ---- designer --------------------------------------------------------------
class Step(BaseModel):
    action: str
    expected: str = ""


class TData(BaseModel):
    name: str
    value: str
    note: str = ""


class Scenario(BaseModel):
    key: str
    title: str
    use_case: str = ""
    requirement: str = ""
    business_role: str = ""
    app_role: str = ""
    type: CaseType = "positive"
    priority: Prio = "Medium"
    objective: str = ""
    preconditions: list[str] = Field(default_factory=list)
    status: Status = "CONFIRMED"
    evidence: list[str] = Field(default_factory=list)
    notes: str = ""


class Case(BaseModel):
    key: str
    scenario: str = ""
    title: str
    requirement: str = ""
    use_case: str = ""
    type: CaseType = "positive"
    priority: Prio = "Medium"
    status: Status = "CONFIRMED"
    business_role: str = ""
    app_role: str = ""
    evidence: list[str] = Field(default_factory=list)
    verification_path: str = ""
    automation_candidate: bool = False
    reusable_flows: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    test_data: list[TData] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    final_expected: str = ""
    assumptions: list[str] = Field(default_factory=list)


class DesignerOut(BaseModel):
    scenarios: list[Scenario] = Field(default_factory=list)
    cases: list[Case] = Field(default_factory=list)
    questions: list[Q] = Field(default_factory=list)


class FixOut(BaseModel):
    cases: list[Case]


# ---- validator judge -------------------------------------------------------
class JudgeIssue(BaseModel):
    rule: str
    message: str
    severity: Prio = "Medium"


class JudgeCase(BaseModel):
    case: str
    issues: list[JudgeIssue] = Field(default_factory=list)
    fix: str = ""


class JudgeOut(BaseModel):
    results: list[JudgeCase]


# ---- reviewer ----------------------------------------------------------------
class Challenge(BaseModel):
    challenge: str
    why: str = ""


class FailureIdea(BaseModel):
    idea: str
    category: str = ""
    proposed_case: str = ""
    severity: Prio = "Medium"


class Impact(BaseModel):
    area: str
    why: str = ""
    cases_at_risk: list[str] = Field(default_factory=list)
    owner: str = ""
    confidence: Literal["high", "medium", "low"] = "medium"


class ReviewerOut(BaseModel):
    challenges: list[Challenge] = Field(default_factory=list)
    failure_ideas: list[FailureIdea] = Field(default_factory=list)
    impact_map: list[Impact] = Field(default_factory=list)
    regression: list[str] = Field(default_factory=list)
    verdict: Literal["APPROVE", "APPROVE WITH CONDITIONS", "REJECT"] = "APPROVE WITH CONDITIONS"
    verdict_reason: str = ""
    new_gaps: list[Q] = Field(default_factory=list)


# ---- explorer ------------------------------------------------------------------
class NavAction(BaseModel):
    tool: str
    args: dict = Field(default_factory=dict)


class NavPlan(BaseModel):
    done: bool = False
    screen_name: str = ""
    elements: list[str] = Field(default_factory=list)
    sample_values: list[str] = Field(default_factory=list)
    notes: str = ""
    actions: list[NavAction] = Field(default_factory=list)


class LoginPlan(BaseModel):
    actions: list[NavAction]
    success_signal: str = ""


# ---- chat ------------------------------------------------------------------------
class ChatOut(BaseModel):
    answer: str
    suggests_change: bool = False
    reason: str = ""

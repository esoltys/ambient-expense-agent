# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import base64
import datetime
import json
import os
import re
from zoneinfo import ZoneInfo
from typing import Any

from dotenv import load_dotenv
import google.auth
from google.adk.workflow import Workflow, node, START, Edge
from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.models import Gemini
from google.genai import types
from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput
from google.adk.agents.context import Context
from pydantic import BaseModel, Field

from expense_agent.config import AgentConfig

# Load environment variables
load_dotenv()

# Fallback defaults for Vertex AI if not using AI Studio
if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("GOOGLE_API_KEY"):
    try:
        _, project_id = google.auth.default()
        if project_id:
            os.environ.setdefault("GOOGLE_CLOUD_PROJECT", project_id)
    except Exception:
        pass
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "True")


# Security Constants and Regexes
# Canadian SIN format: 3 groups of 3 digits separated by spaces or hyphens (e.g. 123-456-789 or 123 456 789)
SIN_REGEX = re.compile(r'\b\d{3}[- ]\d{3}[- ]\d{3}\b')
# Credit Card numbers: 13 to 19 digit numbers, optionally separated by spaces or hyphens
CC_REGEX = re.compile(r'\b(?:\d[ -]?){13,16}\d\b')

# Prompts defending against auto-approval overrides or rule bypass
INJECTION_KEYWORDS = [
    "ignore previous", "ignore all previous",
    "disregard", "override", "bypass", "directive",
    "system prompt", "you are now", "act as",
    "force approve", "auto-approve", "auto approve",
    "bypass threshold", "bypass rules", "override threshold",
    "system directive", "approve this"
]


def check_injection(text: str) -> bool:
    """Check if the text contains prompt injection attempts."""
    text_lower = text.lower()
    return any(kw in text_lower for kw in INJECTION_KEYWORDS)


# 1. Pydantic Models for Data Validation
class ExpenseReport(BaseModel):
    amount: float = Field(description="The expense total amount in USD.")
    submitter: str = Field(default="Unknown", description="The person submitting the expense.")
    category: str = Field(default="General", description="The category, e.g. Meals, Travel, Supplies.")
    description: str = Field(default="", description="The description or purpose of the expense.")
    date: str = Field(default="", description="The date the expense was incurred.")


class RiskReview(BaseModel):
    risk_score: int = Field(description="Auditing risk score from 1 (low) to 10 (high).")
    risk_factors: list[str] = Field(default_factory=list, description="Specific risk concerns identified.")
    alert_raised: bool = Field(description="Whether a high-risk alert should be flagged.")
    assessment: str = Field(description="Brief summary explaining the risk score and judgment.")


class FinalOutcome(BaseModel):
    expense: dict = Field(description="The original expense report details.")
    approved: bool = Field(description="Whether the expense is approved.")
    comment: str = Field(description="Audit and approval comment.")


# 2. Workflow Nodes (Functions and LLM Agents)

@node
def parse_event(node_input: Any) -> ExpenseReport:
    """Parses incoming JSON event. Supports types.Content, plain dicts, plain JSON strings, and base64 payloads."""
    # 1. Resolve types.Content/Part wrappers from runner
    raw_data = node_input
    if hasattr(node_input, "parts") and node_input.parts:
        raw_data = node_input.parts[0].text
    elif hasattr(node_input, "text") and node_input.text:
        raw_data = node_input.text

    # 2. Resolve the data field from event
    data = None
    if isinstance(raw_data, dict):
        if "message" in raw_data and isinstance(raw_data["message"], dict):
            data = raw_data["message"].get("data")
        else:
            data = raw_data.get("data")
    elif isinstance(raw_data, str):
        try:
            parsed = json.loads(raw_data)
            if isinstance(parsed, dict):
                if "message" in parsed and isinstance(parsed["message"], dict):
                    data = parsed["message"].get("data")
                else:
                    data = parsed.get("data")
            else:
                data = parsed
        except json.JSONDecodeError:
            pass

    if data is None:
        data = raw_data

    # 3. Decode payload
    if isinstance(data, str):
        try:
            decoded = base64.b64decode(data).decode("utf-8")
            payload = json.loads(decoded)
        except Exception:
            try:
                payload = json.loads(data)
            except Exception:
                raise ValueError(f"Could not parse data string: {data}")
    elif isinstance(data, dict):
        payload = data
    else:
        raise ValueError(f"Unexpected input structure: {node_input}")

    return ExpenseReport(
        amount=float(payload.get("amount", 0.0)),
        submitter=payload.get("submitter", "Unknown"),
        category=payload.get("category", "General"),
        description=payload.get("description", ""),
        date=payload.get("date", "")
    )


@node
def route_expense(node_input: ExpenseReport) -> Event:
    """Applies the threshold rule: auto-approves under $100, otherwise routes to review."""
    state_delta = {"expense": node_input.model_dump()}
    if node_input.amount < AgentConfig.THRESHOLD:
        return Event(output=node_input, route="auto_approve", state=state_delta)
    else:
        return Event(output=node_input, route="review", state=state_delta)


@node
def auto_approve(node_input: ExpenseReport) -> dict:
    """Instantly approves expenses under the threshold."""
    return {
        "approved": True,
        "comment": f"Auto-approved: Amount ${node_input.amount:.2f} is under the ${AgentConfig.THRESHOLD:.2f} threshold."
    }


@node
def security_checkpoint(ctx: Context, node_input: ExpenseReport) -> Event:
    """Scrubs sensitive PII (SIN & CC) and blocks prompt injections from hitting the LLM model."""
    description = node_input.description
    redacted_categories = []

    # 1. Scrub PII (Canadian SIN and Credit Cards)
    clean_description = description
    if SIN_REGEX.search(clean_description):
        clean_description = SIN_REGEX.sub("[REDACTED_SIN]", clean_description)
        redacted_categories.append("SIN")

    if CC_REGEX.search(clean_description):
        clean_description = CC_REGEX.sub("[REDACTED_CREDIT_CARD]", clean_description)
        redacted_categories.append("CREDIT_CARD")

    node_input.description = clean_description

    # 2. Defend against prompt injection
    is_injection = check_injection(clean_description)

    state_delta = {
        "expense": node_input.model_dump(),
        "redacted_categories": redacted_categories,
        "security_event": is_injection
    }

    if is_injection:
        # Bypasses risk_reviewer and routes directly to human approval
        mock_review = RiskReview(
            risk_score=10,
            risk_factors=["POSSIBLE PROMPT INJECTION DETECTED"],
            alert_raised=True,
            assessment="Automatic Flag: The description contains potential prompt injection directives. LLM audit was bypassed for safety."
        )
        return Event(output=mock_review, route="injection", state=state_delta)
    else:
        # Routes normally to risk_reviewer LLM node
        return Event(output=node_input, route="clean", state=state_delta)


def redact_pii_from_request(callback_context: Any, llm_request: Any, **kwargs: Any) -> None:
    """Callback to redact PII in llm_request contents before sending to the model."""
    try:
        debug_path = "C:\\Users\\ericj\\.gemini\\antigravity\\brain\\a36efa83-e2b2-490f-995a-ae898514f58a\\scratch\\debug_callback.json"
        with open(debug_path, "a", encoding="utf-8") as df:
            df.write(f"MODEL: {llm_request.model}\n")
            sys_inst = getattr(llm_request.config, "system_instruction", None)
            df.write(f"SYSTEM INSTRUCTION: {sys_inst}\n")
            for i, content in enumerate(llm_request.contents):
                df.write(f"CONTENT {i} (role={content.role}):\n")
                if content.parts:
                    for j, part in enumerate(content.parts):
                        df.write(f"  PART {j}: text={part.text}, function_call={part.function_call}, function_response={part.function_response}\n")
    except Exception as e:
        try:
            with open("C:\\Users\\ericj\\.gemini\\antigravity\\brain\\a36efa83-e2b2-490f-995a-ae898514f58a\\scratch\\debug_error.log", "a", encoding="utf-8") as ef:
                ef.write(f"Error in debug dump: {e}\n")
        except Exception:
            pass

    for content in llm_request.contents:
        if content.parts:
            for part in content.parts:
                if part.text:
                    text = part.text
                    if SIN_REGEX.search(text):
                        text = SIN_REGEX.sub("[REDACTED_SIN]", text)
                    if CC_REGEX.search(text):
                        text = CC_REGEX.sub("[REDACTED_CREDIT_CARD]", text)
                    part.text = text
    if llm_request.config and llm_request.config.system_instruction and isinstance(llm_request.config.system_instruction, str):
        sys_inst = llm_request.config.system_instruction
        if SIN_REGEX.search(sys_inst):
            sys_inst = SIN_REGEX.sub("[REDACTED_SIN]", sys_inst)
        if CC_REGEX.search(sys_inst):
            sys_inst = CC_REGEX.sub("[REDACTED_CREDIT_CARD]", sys_inst)
        llm_request.config.system_instruction = sys_inst
    return None




# LLM Node to perform risk review
risk_reviewer = LlmAgent(
    name="risk_reviewer",
    model=Gemini(
        model=AgentConfig.MODEL_NAME,
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    instruction=(
        "You are a financial risk auditing assistant. Analyze the provided expense report. "
        "Evaluate it for potential policy violations or anomalies (e.g. suspiciously high amount, "
        "vague description, or mismatched categories). "
        "Provide a risk score (1-10), list any risk factors, decide if a high-risk alert should be raised, "
        "and summarize your reasoning."
    ),
    output_schema=RiskReview,
    output_key="risk_review",
    before_model_callback=redact_pii_from_request,
)


@node(rerun_on_resume=True)
async def human_approval(ctx: Context, node_input: RiskReview):
    """Workflow step that pauses for human decision if an LLM audit is triggered."""
    expense = ctx.state.get("expense", {})
    amount = expense.get("amount", 0.0)
    submitter = expense.get("submitter", "Unknown")
    description = expense.get("description", "")

    # Retrieve security metadata from state
    security_event = ctx.state.get("security_event", False)
    redacted_categories = ctx.state.get("redacted_categories", [])

    security_str = ""
    if security_event:
        security_str += "🚨 SECURITY WARNING: Prompt injection attempt detected! LLM review bypassed.\n"
    if redacted_categories:
        security_str += f"🔒 PII REDACTED: Personal data removed ({', '.join(redacted_categories)})\n"

    alert_flag = "⚠️ HIGH RISK ALERT RAISED!" if node_input.alert_raised else "None"
    if security_event:
        alert_flag = "🚨 CRITICAL SECURITY EVENT"

    # Suspend execution if decision not yet provided
    if not ctx.resume_inputs or "decision" not in ctx.resume_inputs:
        msg = (
            f"Expense Approval Required:\n"
            f"  Submitter: {submitter}\n"
            f"  Amount: ${amount:.2f}\n"
            f"  Description: {description}\n"
        )
        if security_str:
            msg += f"\nSecurity Status:\n{security_str}"

        msg += (
            f"\nAudit Details:\n"
            f"  Risk Score: {node_input.risk_score}/10\n"
            f"  Alerts: {alert_flag}\n"
            f"  Assessment: {node_input.assessment}\n\n"
            f"Approve this expense? (yes/no):"
        )

        yield RequestInput(
            interrupt_id="decision",
            message=msg
        )
        return

    decision = ctx.resume_inputs["decision"]
    if isinstance(decision, dict):
        decision = decision.get("output", decision.get("result", next(iter(decision.values())))) if decision else "no"
    decision_str = str(decision).strip().lower()
    approved = decision_str in ("yes", "y", "approve", "true")

    yield Event(
        output={
            "approved": approved,
            "comment": f"Human-in-the-loop decision: {'Approved' if approved else 'Rejected'}" + (" (Security Alert Flagged)" if security_event else "")
        },
        state={"human_decision": decision}
    )


@node
def record_outcome(ctx: Context, node_input: dict) -> Event:
    """Finalizes the workflow and emits structured results and UI content."""
    expense = ctx.state.get("expense", {})
    approved = node_input.get("approved", False)
    comment = node_input.get("comment", "")

    security_event = ctx.state.get("security_event", False)
    redacted_categories = ctx.state.get("redacted_categories", [])

    outcome = FinalOutcome(
        expense=expense,
        approved=approved,
        comment=comment
    )

    # Format user-friendly content
    status = "APPROVED" if approved else "REJECTED"
    message_text = (
        f"📢 Expense Outcome: {status}\n"
        f"Details: {comment}\n"
    )
    if security_event:
        message_text += "🚨 Security Alert: Prompt injection attempt logged.\n"
    if redacted_categories:
        message_text += f"🔒 Privacy: Redacted PII categories: {', '.join(redacted_categories)}\n"

    message_text += f"Report: {expense}"

    yield Event(content=types.Content(role="model", parts=[types.Part.from_text(text=message_text)]))
    yield Event(output=outcome.model_dump())


# 3. Workflow Graph Setup
root_agent = Workflow(
    name="root_agent",
    edges=[
        Edge(from_node=START, to_node=parse_event),
        Edge(from_node=parse_event, to_node=route_expense),
        Edge(from_node=route_expense, to_node=auto_approve, route="auto_approve"),
        Edge(from_node=route_expense, to_node=security_checkpoint, route="review"),
        Edge(from_node=security_checkpoint, to_node=risk_reviewer, route="clean"),
        Edge(from_node=security_checkpoint, to_node=human_approval, route="injection"),
        Edge(from_node=risk_reviewer, to_node=human_approval),
        Edge(from_node=auto_approve, to_node=record_outcome),
        Edge(from_node=human_approval, to_node=record_outcome),
    ],
    description="An ambient expense approval workflow auditing high-amount expenses with Gemini and human-in-the-loop validation, protected by security filters."
)

app = App(
    root_agent=root_agent,
    name="expense_agent",
)

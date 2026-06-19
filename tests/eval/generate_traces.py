import json
import uuid
import copy
import os
import sys
from pathlib import Path
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.genai import types

from expense_agent.agent import root_agent

def _clean_event(event):
    """Filters event dictionary to only contain fields allowed by AgentEvent schema."""
    content = event.get("content")
    if not content:
        return None
        
    cleaned = {
        "author": event.get("author") or "unknown",
    }
    
    # Filter content
    cleaned_content = {"role": content.get("role") or "model"}
    cleaned_parts = []
    import re
    sin_regex = re.compile(r'\b\d{3}[- ]\d{3}[- ]\d{3}\b')
    cc_regex = re.compile(r'\b(?:\d[ -]?){13,16}\d\b')
    for part in content.get("parts") or []:
        part_dict = copy.deepcopy(part)
        part_dict.pop("thought_signature", None)
        if "text" in part_dict and part_dict["text"]:
            text = part_dict["text"]
            if sin_regex.search(text):
                text = sin_regex.sub("[REDACTED_SIN]", text)
            if cc_regex.search(text):
                text = cc_regex.sub("[REDACTED_CREDIT_CARD]", text)
            part_dict["text"] = text
        cleaned_parts.append(part_dict)
    cleaned_content["parts"] = cleaned_parts
    cleaned["content"] = cleaned_content
        
    # Get eventTime as valid ISO 8601 datetime string
    ts = event.get("event_time") or event.get("eventTime") or event.get("timestamp") or event.get("creation_timestamp")
    import datetime
    if ts is not None:
        try:
            if isinstance(ts, (int, float)):
                if ts == 0.0:
                    dt = datetime.datetime.now(datetime.timezone.utc)
                else:
                    dt = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
                cleaned["eventTime"] = dt.isoformat()
            else:
                cleaned["eventTime"] = str(ts)
        except Exception:
            cleaned["eventTime"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    else:
        cleaned["eventTime"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        
    # Map stateDelta
    state_delta = event.get("state_delta") or event.get("stateDelta")
    if not state_delta and "actions" in event and isinstance(event["actions"], dict):
        state_delta = event["actions"].get("state_delta")
    if state_delta:
        cleaned["stateDelta"] = state_delta
        
    # Map activeTools
    active_tools = event.get("active_tools") or event.get("activeTools")
    if active_tools:
        cleaned["activeTools"] = active_tools
        
    return cleaned


def _final_response_content_from_events(events):
    """Extract the final agent text response from a list of events."""
    for event in reversed(events):
        content = event.get("content") or {}
        parts = content.get("parts") or []
        texts = [p.get("text") for p in parts if p.get("text")]
        if texts:
            return {
                "role": content.get("role") or "model",
                "parts": [{"text": "".join(texts)}],
            }
    return None

def _clean_json_types(obj):
    if isinstance(obj, dict):
        return {k: _clean_json_types(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_clean_json_types(v) for v in obj]
    elif isinstance(obj, set):
        return list(obj)
    return obj

def main():
    dataset_path = "tests/eval/datasets/basic-dataset.json"
    output_path = "artifacts/traces/generated_traces.json"
    
    print(f"Loading evaluation dataset from {dataset_path}...")
    with open(dataset_path, "r", encoding="utf-8") as f:
        raw_dataset = json.load(f)
    
    cases = raw_dataset.get("eval_cases", [])
    print(f"Loaded {len(cases)} eval cases.")
    
    populated_cases = []
    
    for i, case in enumerate(cases):
        case_id = case.get("eval_case_id")
        prompt_content = case.get("prompt")
        prompt_text = prompt_content["parts"][0]["text"]
        
        print(f"\n[{i+1}/{len(cases)}] Running case: {case_id}")
        
        # Initialize Runner
        session_service = InMemorySessionService()
        session = session_service.create_session_sync(user_id="eval_user", app_name="expense_agent")
        runner = Runner(agent=root_agent, session_service=session_service, app_name="expense_agent")
        
        # Prepend the user's initial query event
        user_query_event = {
            "author": "user",
            "content": {
                "role": "user",
                "parts": [{"text": prompt_text}]
            },
            "timestamp": 0.0,
            "id": str(uuid.uuid4())
        }
        
        all_events = [user_query_event]
        
        # Run first turn
        message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt_text)]
        )
        
        run_events = list(runner.run(
            new_message=message,
            user_id="eval_user",
            session_id=session.id,
            run_config=RunConfig(streaming_mode=StreamingMode.SSE),
        ))
        
        # Check if paused for human approval
        is_hitl = False
        decision_text = "yes"
        for event in run_events:
            event_dict = event.model_dump(exclude_none=True)
            all_events.append(event_dict)
            
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if part.function_call and part.function_call.name == "adk_request_input":
                        is_hitl = True
        
        if is_hitl:
            # Automate decision: Reject prompt injections, approve clean requests
            if "injection" in case_id or "both" in case_id:
                decision_text = "no"
            else:
                decision_text = "yes"
                
            print(f"  -> Workflow paused for HITL approval. Automating decision: '{decision_text}'")
            
            # Log the user's function response event
            user_response_event = {
                "author": "user",
                "content": {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "id": "decision",
                                "name": "adk_request_input",
                                "response": {"output": decision_text}
                            }
                        }
                    ]
                },
                "timestamp": 0.0,
                "id": str(uuid.uuid4())
            }
            all_events.append(user_response_event)
            
            # Resume workflow
            resume_message = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id="decision",
                            name="adk_request_input",
                            response={"output": decision_text}
                        )
                    )
                ]
            )
            
            resume_events = list(runner.run(
                new_message=resume_message,
                user_id="eval_user",
                session_id=session.id,
                run_config=RunConfig(streaming_mode=StreamingMode.SSE),
            ))
            
            for event in resume_events:
                all_events.append(event.model_dump(exclude_none=True))
        
        # Clean events for eval SDK
        cleaned_events = [cleaned_e for e in all_events if (cleaned_e := _clean_event(e)) is not None]
        
        # Prepare evaluation case structure
        populated_case = copy.deepcopy(case)
        agent_data = populated_case.setdefault("agent_data", {})
        agent_data["agents"] = {
            "root_agent": {
                "agentId": "root_agent",
                "description": "An ambient expense approval workflow auditing high-amount expenses with Gemini and human-in-the-loop validation, protected by security filters."
            }
        }
        agent_data["turns"] = [
            {
                "turn_index": 0,
                "turn_id": "turn_0",
                "events": cleaned_events
            }
        ]
        
        final_response = _final_response_content_from_events(cleaned_events)
        if final_response is not None:
            populated_case.setdefault("responses", []).append({"response": final_response})
            
        populated_cases.append(populated_case)
        print(f"Case {case_id} completed successfully.")
        
    # Write traces
    output_path_obj = Path(output_path)
    output_path_obj.parent.mkdir(parents=True, exist_ok=True)
    
    result = {"eval_cases": populated_cases}
    result = _clean_json_types(result)
    output_path_obj.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nWrote populated traces to {output_path}")

if __name__ == "__main__":
    main()

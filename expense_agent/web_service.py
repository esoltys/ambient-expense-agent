import logging
import json
import uuid
import os
from fastapi import FastAPI, Request, Response
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.genai import types

from expense_agent.agent import root_agent

# Configure standard Python logging for console logs
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger("ambient_expense_service")

# Telemetry: Set otel_to_cloud=False
os.environ["OTEL_TO_CLOUD"] = "False"
# Disable other background ADK telemetry to cloud if active
os.environ["GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY"] = "false"

app = FastAPI()
session_service = InMemorySessionService()

@app.post("/")
@app.post("/pubsub")
async def handle_pubsub(request: Request):
    """Web service endpoint accepting Pub/Sub push notifications and driving the workflow."""
    try:
        body = await request.json()
        # Avoid logging raw payload to prevent leaking PII / credentials in logs
        logger.info("Received Pub/Sub notification event")

        # Extract and normalize subscription path
        subscription = body.get("subscription", "projects/unknown/subscriptions/default-sub")
        # Projects path projects/my-project/subscriptions/my-subscription -> my-subscription
        short_sub_name = subscription.split("/")[-1]

        # Extract message ID for logging/tracking
        pubsub_message = body.get("message", {})
        message_id = pubsub_message.get("messageId", str(uuid.uuid4()))

        logger.info(f"Normalized subscription short name: '{short_sub_name}', message ID: '{message_id}'")

        # Create session using the short subscription name as the app name
        session = await session_service.create_session(user_id="pubsub_trigger", app_name=short_sub_name)

        # Initialize Runner with the normalized app name
        runner = Runner(
            agent=root_agent,
            session_service=session_service,
            app_name=short_sub_name
        )

        # Build message with entire Pub/Sub envelope as JSON text
        # parse_event node will extract the base64 data correctly
        message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=json.dumps(body))]
        )

        logger.info(f"Starting workflow execution for session '{session.id}'")
        events = []
        async for event in runner.run_async(
            new_message=message,
            user_id="pubsub_trigger",
            session_id=session.id,
            run_config=RunConfig(streaming_mode=StreamingMode.SSE),
        ):
            events.append(event)

        logger.info(f"Workflow execution completed. Event count: {len(events)}")
        
        # Log only the final outcomes from the record_outcome node to prevent logging intermediate unscrubbed PII
        for event in events:
            if event.node_info and event.node_info.path and "record_outcome" in event.node_info.path:
                if event.output is not None:
                    output_val = event.output
                    if hasattr(output_val, "model_dump"):
                        output_val = output_val.model_dump()
                    try:
                        logger.info(f"Recorded Final Output: {json.dumps(output_val)}")
                    except TypeError:
                        logger.info(f"Recorded Final Output: {str(output_val)}")
                elif event.content is not None:
                    from google.adk.utils.content_utils import extract_text_from_content
                    text = extract_text_from_content(event.content)
                    if text:
                        logger.info(f"Model Outcome Message: {text}")

        return {
            "status": "success",
            "messageId": message_id,
            "subscription": short_sub_name,
            "sessionId": session.id
        }

    except Exception as e:
        logger.exception("Error processing Pub/Sub message")
        return Response(content=f"Error: {e}", status_code=500)

if __name__ == "__main__":
    import uvicorn
    # Serving on port 8080 as requested
    uvicorn.run(app, host="127.0.0.1", port=8080)

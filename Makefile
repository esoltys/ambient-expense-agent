.PHONY: install playground test

install:
	uv sync

playground:
	uv run adk web expense_agent --host 127.0.0.1 --port 8080

test:
	uv run pytest

run-service:
	uv run python expense_agent/web_service.py

generate-traces:
	uv run python tests/eval/generate_traces.py

grade:
	uv run agents-cli eval grade --traces artifacts/traces/generated_traces.json --config tests/eval/eval_config.yaml


.PHONY: install playground test

install:
	uv sync

playground:
	uv run adk web expense_agent --host 127.0.0.1 --port 8080

test:
	uv run pytest

run-service:
	uv run python expense_agent/web_service.py


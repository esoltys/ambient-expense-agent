.PHONY: install playground test

install:
	uv sync

playground:
	uv run adk web expense_agent --host 127.0.0.1 --port 8080

test:
	uv run pytest


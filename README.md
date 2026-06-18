# ambient-expense-agent

![Local Playground Interface](screenshot-01.png)

Simple ReAct agent
Agent generated with `agents-cli` version `0.5.0`

## Project Structure

```
ambient-expense-agent/
├── expense_agent/ # Core agent code
│   ├── config.py              # Configuration variables (threshold & model)
│   ├── agent.py               # Main agent logic
│   ├── agent_runtime_app.py    # Agent Runtime application logic
│   └── app_utils/             # App utilities and helpers
├── tests/                     # Unit, integration, and load tests
├── GEMINI.md                  # AI-assisted development guide
└── pyproject.toml             # Project dependencies
```

> 💡 **Tip:** Use [Gemini CLI](https://github.com/google-gemini/gemini-cli) for AI-assisted development - project context is pre-configured in `GEMINI.md`.

## Requirements

Before you begin, ensure you have:
- **uv**: Python package manager (used for all dependency management in this project) - [Install](https://docs.astral.sh/uv/getting-started/installation/) ([add packages](https://docs.astral.sh/uv/concepts/dependencies/) with `uv add <package>`)
- **agents-cli**: Agents CLI - Install with `uv tool install google-agents-cli`
- **Google Cloud SDK**: For GCP services - [Install](https://cloud.google.com/sdk/docs/install)


## Quick Start

Install `agents-cli` and its skills if not already installed:

```bash
uvx google-agents-cli setup
```

Install required packages:

```bash
agents-cli install
```

Test the agent with a local web server:

```bash
agents-cli playground
```

You can also use features from the [ADK](https://adk.dev/) CLI with `uv run adk`.

## Commands

| Command              | Description                                                                                 |
| -------------------- | ------------------------------------------------------------------------------------------- |
| `agents-cli install` | Install dependencies using uv                                                         |
| `agents-cli playground` | Launch local development environment                                                  |
| `agents-cli lint`    | Run code quality checks                                                               |
| `agents-cli eval`    | Evaluate agent behavior (generate, grade, analyze, and more — see `agents-cli eval --help`) |
| `uv run pytest tests/unit tests/integration` | Run unit and integration tests                                                        |
| `agents-cli deploy`  | Deploy agent to Agent Runtime                                                                |
| `agents-cli publish gemini-enterprise` | Register deployed agent to Gemini Enterprise                    |

## 🛠️ Project Management

| Command | What It Does |
|---------|--------------|
| `agents-cli scaffold enhance` | Add CI/CD pipelines and Terraform infrastructure |
| `agents-cli infra cicd` | One-command setup of entire CI/CD pipeline + infrastructure |
| `agents-cli scaffold upgrade` | Auto-upgrade to latest version while preserving customizations |

## Agent Workflow Architecture

The expense approval agent is implemented as a deterministic ADK 2.0 graph workflow:

```mermaid
graph TD
    START --> parse_event[parse_event]
    parse_event --> route_expense[route_expense]
    route_expense -- "auto_approve" --> auto_approve[auto_approve]
    route_expense -- "review" --> security_checkpoint[security_checkpoint]
    security_checkpoint -- "clean" --> risk_reviewer[risk_reviewer - LLM]
    security_checkpoint -- "injection" --> human_approval[human_approval]
    risk_reviewer --> human_approval
    auto_approve --> record_outcome[record_outcome]
    human_approval --> record_outcome
```

Each step handles the following logic:
1. **`parse_event`**: Ingests incoming Pub/Sub or JSON event structures, resolving base64 data and types.Content wrapping.
2. **`route_expense`**: Determines routing by comparing the amount against the threshold.
3. **`auto_approve`**: Instantly approves expenses under the threshold ($100.0).
4. **`security_checkpoint`**: Scrubs PII (SIN & CC) and evaluates potential prompt injection. Bypasses the LLM if injection is detected.
5. **`risk_reviewer`**: Audits the expense details using `gemini-3.1-flash-lite`.
6. **`human_approval`**: Pauses and queries the human reviewer for approval (injecting security alert/redaction details).
7. **`record_outcome`**: Finalizes execution, rendering the outcome structure.

---

## Development

Edit your agent logic in `expense_agent/agent.py` and test with `agents-cli playground` - it auto-reloads on save.

## Deployment

```bash
gcloud config set project <your-project-id>
agents-cli deploy
```

To add CI/CD and Terraform, run `agents-cli scaffold enhance`.
To set up your production infrastructure, run `agents-cli infra cicd`.

## Observability

Built-in telemetry exports to Cloud Trace, BigQuery, and Cloud Logging.

# LangChain Observability Demo

This example demonstrates how to report LangChain LLM and tool telemetry data to BlueKing APM with `bkm-llm-sdk`.

It supports switching between two instrumentation modes via the `INSTRUMENTATION_MODE` environment variable:

- `auto` (default): automatically instruments LangChain via `bkm_llm_sdk.init()` and attaches session/user metadata with `trace_context()`.
- `decorator`: disables LangChain auto-instrumentation (`OTEL_PYTHON_DISABLED_INSTRUMENTATIONS=langchain`) and manually instruments the workflow with `@agent`, `@llm`, `@tool`, `@task`, and `annotate()`.

It exposes:

- `GET /health`
- `POST /chat`

## Run

Build the image:

```bash
docker build -t langchain-python-apm:latest .
```

Run in auto instrumentation mode (`INSTRUMENTATION_MODE=auto`):

```bash
docker run --rm --name langchain-demo \
  -p 8080:8080 \
  -e OTLP_ENDPOINT="http://host.docker.internal:4318" \
  -e TOKEN="<your-apm-token>" \
  -e SERVICE_NAME="langchain-demo" \
  -e INSTRUMENTATION_MODE="auto" \
  -e OPENAI_API_KEY="<your-api-key>" \
  -e LLM_MODEL="gpt-4o-mini" \
  langchain-python-apm:latest
```

Run in decorator instrumentation mode (`INSTRUMENTATION_MODE=decorator`):

```bash
docker run --rm --name langchain-demo \
  -p 8080:8080 \
  -e OTLP_ENDPOINT="http://host.docker.internal:4318" \
  -e TOKEN="<your-apm-token>" \
  -e SERVICE_NAME="langchain-demo" \
  -e INSTRUMENTATION_MODE="decorator" \
  -e OPENAI_API_KEY="<your-api-key>" \
  -e LLM_MODEL="gpt-4o-mini" \
  langchain-python-apm:latest
```

> Replace `OTLP_ENDPOINT` with the HTTP OTLP endpoint provided by BlueKing APM when reporting to a remote collector. If you use a custom OpenAI-compatible gateway, add `-e OPENAI_BASE_URL="https://<your-gateway>/v1"`.

After startup, the background querier periodically calls `POST /chat` so traces and metrics can be verified immediately in BlueKing APM. Set `RUN_ONCE=true` to run a single query and exit.

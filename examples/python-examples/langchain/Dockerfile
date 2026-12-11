ARG PYTHON_VERSION=3.11

FROM python:${PYTHON_VERSION}-slim AS base

ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PATH="/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# ------------------- Stage 1: Build Stage ------------------------------
FROM base AS builder

WORKDIR /

COPY requirements.txt .

RUN set -ex && \
    python -m venv .venv && \
    pip install --no-cache-dir -r ./requirements.txt

# ------------------- Stage 2: Final Stage ------------------------------
FROM base

WORKDIR /app

COPY --from=builder /.venv /.venv
COPY src .

# ❗❗【非常重要】运行时请通过 -e TOKEN=<your-apm-token> 传入蓝鲸 APM 应用 Token，SDK 会自动写入 x-bk-token 请求头
ENV TOKEN=""
# ❗❗【非常重要】数据上报地址，请根据页面指引提供的 HTTP OTLP 接入地址进行填写
ENV OTLP_ENDPOINT="http://host.docker.internal:4318"
# 接入模式开关：auto（自动接入）或 decorator（装饰器接入）
ENV INSTRUMENTATION_MODE="auto"
ENV SERVICE_NAME="langchain-demo" \
    LLM_MODEL="gpt-4o-mini" \
    ENABLE_TRACES="true" \
    ENABLE_METRICS="true" \
    ENABLE_LOGS="true" \
    CAPTURE_CONTENT="true" \
    AUTO_QUERY="true" \
    QUERY_INTERVAL="15" \
    HTTP_ADDRESS="0.0.0.0" \
    HTTP_PORT="8080"

EXPOSE 8080

CMD ["python", "/app/main.py"]

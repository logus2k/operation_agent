# Operation Agent — the FACTORY's final stage. Injects a generic /health (liveness+uptime) endpoint
# into a project's built app, commits it, and verifies it by booting the app and polling /health.
# A thin FastAPI service like its siblings; it carries the app-runtime stack so it can boot any built app.
FROM python:3.12-slim
WORKDIR /app
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt
COPY src/ ./src/
ENV PYTHONPATH=/app/src
CMD ["python3", "-m", "uvicorn", "operation_agent.api:api", "--host", "0.0.0.0", "--port", "7808"]

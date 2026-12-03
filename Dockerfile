# The Pulsator API + job worker for Railway (deployment-plan.md §3.5). Python 3.12, as in CI.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
# pyproject.toml names README.md as its readme, so the build needs it.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .
COPY config.yaml ./
# /data is the Railway volume; storage paths come from PULSE_STORAGE__* variables, and
# PULSE_STORAGE__REQUIRE_MOUNT=/data makes `pulse serve` refuse to start without it.
# The port comes from $PORT (the --port option's env var). Exec form, so `pulse` itself
# receives Railway's SIGTERM and stops the job worker gracefully.
CMD ["pulse", "serve", "--host", "0.0.0.0"]

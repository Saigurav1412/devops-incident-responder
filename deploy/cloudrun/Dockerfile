# The diagnoser's Cloud Run image (built by deploy/cloudrun/cloudbuild.yaml from the repo root).
#
# WHAT: Python 3.12 + the project installed from uv.lock (no dev tools), run as a non-root user.
#       Cloud Run sets PORT; diagnoser/__main__.py listens on it.
# WHY the whole project: diagnoser, approval, memory, prompts, contracts and config are one
#       package (pyproject.toml); the executor's code comes along but isn't run here.
# The build context is filtered by the repo's .gcloudignore (no .env, secrets.env, .venv, results).
FROM python:3.12-slim

# uv, pinned to the version the lockfile is written with (the VM pins the same).
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH

# Dependencies first (cached while only code changes), then the project itself.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-editable
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

RUN useradd --system --uid 10001 diagnoser
USER diagnoser

CMD ["python", "-m", "diagnoser", "--host", "0.0.0.0"]

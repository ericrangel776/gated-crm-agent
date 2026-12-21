# Dev image shared by the mock-hubspot and agent compose services.
FROM python:3.12-slim AS dev
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/
WORKDIR /app
ENV UV_LINK_MODE=copy \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# Dependencies first so code edits don't reinstall packages.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY agent ./agent
COPY mock_hubspot ./mock_hubspot
ENV PATH="/app/.venv/bin:$PATH"

# lambda target goes here later (public.ecr.aws/lambda/python:3.12)

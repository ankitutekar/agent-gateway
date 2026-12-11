# The gateway image (step 1.5). Two stages:
#  1. build: uv installs the exact locked dependencies and the gateway into /app/.venv.
#  2. runtime: a fresh slim Python with only that virtual environment copied in.
# The final image has no uv, no build tools and no source tree, and runs as a non-root user.

# --- Stage 1: build ---
FROM python:3.12-slim-bookworm AS build
# uv comes from its own official image, pinned to the version used locally.
COPY --from=ghcr.io/astral-sh/uv:0.12.20 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first, on their own layer: they change rarely, so Docker reuses this layer
# when only our code changes, and rebuilds are fast.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
# Then the project itself. --no-editable copies it into the environment instead of linking
# to /app/src, so the runtime stage needs only /app/.venv.
COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

# --- Stage 2: runtime ---
FROM python:3.12-slim-bookworm
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER app
EXPOSE 8080
# 0.0.0.0 inside the container: reachable by containers on its networks. Which containers
# that is, is decided by compose.yaml, not here.
CMD ["agent-gateway", "serve", "--host", "0.0.0.0", "--port", "8080"]

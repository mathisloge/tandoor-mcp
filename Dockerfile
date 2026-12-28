FROM ghcr.io/astral-sh/uv:0.14-python3.14-trixie-slim AS build
WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

FROM ghcr.io/astral-sh/uv:0.14-python3.14-trixie-slim
LABEL org.opencontainers.image.source=https://github.com/mathisloge/tandoor-mcp \
      org.opencontainers.image.licenses=MIT
RUN useradd --uid 1000 --create-home mcp && mkdir /data && chown mcp /data
COPY --from=build --chown=mcp /app /app
USER mcp
# fastmcp keeps the OAuth proxy state (client registrations, tokens; encrypted) under $FASTMCP_HOME.
ENV PATH=/app/.venv/bin:$PATH FASTMCP_HOME=/data
EXPOSE 8000
CMD ["python", "-m", "tandoor_mcp.server"]

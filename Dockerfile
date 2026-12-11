FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_CACHE=1

COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

RUN useradd --create-home abp && mkdir /data && chown abp /data
USER abp
WORKDIR /data
ENV PATH=/app/.venv/bin:$PATH ABP_HOME=/data
EXPOSE 8000 8001
# Offline demo by default. The dashboard has no authentication: publish ports on 127.0.0.1 only.
CMD ["abp", "demo", "--host", "0.0.0.0"]

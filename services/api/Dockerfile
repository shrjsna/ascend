# Stage 1: build the Rust PyO3 native extension (`crates/ascend_core`) into a Python 3.13 wheel
FROM python:3.13-slim AS rust-builder
RUN apt-get update && apt-get install -y curl build-essential && rm -rf /var/lib/apt/lists/* \
    && curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
ENV PATH="/root/.cargo/bin:${PATH}"
RUN pip install --no-cache-dir maturin
WORKDIR /build
COPY crates/ascend_core ./crates/ascend_core
RUN maturin build --release -m crates/ascend_core/Cargo.toml -o /wheels

# Stage 2: lean Python 3.13 runtime with FastAPI + asyncpg + orjson + Rust ascend_core wheel
FROM python:3.13-slim
WORKDIR /app
COPY services/api/requirements.txt .
COPY --from=rust-builder /wheels /wheels
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
COPY services/matching /app/services/matching
COPY services/api /app/services/api
ENV PYTHONPATH=/app/services/matching:/app/services/api
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--loop", "uvloop", "--http", "httptools"]

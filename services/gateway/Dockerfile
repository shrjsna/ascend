FROM rust:1.83-slim AS builder
WORKDIR /app
COPY services/gateway/Cargo.toml .
RUN mkdir src && echo "fn main() {}" > src/main.rs && cargo build --release && rm -rf src
COPY services/gateway/src ./src
RUN touch src/main.rs && cargo build --release

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=builder /app/target/release/ascend-gateway /usr/local/bin/ascend-gateway
EXPOSE 8080
CMD ["ascend-gateway"]

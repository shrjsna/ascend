FROM python:3.13-slim
WORKDIR /app
RUN pip install --no-cache-dir httpx>=0.27 asyncpg>=0.30 "redis[hiredis]>=5.0"
COPY services/worker/worker.py .
CMD ["python", "worker.py"]

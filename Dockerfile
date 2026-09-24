# syntax = docker/dockerfile:1
ARG NODE_VERSION=22.21.1
FROM node:${NODE_VERSION}-slim AS build

WORKDIR /app
ENV NODE_ENV="production"

RUN apt-get update -qq && \
    apt-get install --no-install-recommends -y build-essential python3 python3-venv python3-pip && \
    rm -rf /var/lib/apt/lists/*

# 1. Install Node dependencies & build Next.js completely at build time (fast startup)
COPY package-lock.json package.json ./
RUN npm ci --include=dev

COPY . .
RUN npm run build

# 2. Install Python FastAPI + ascend_match dependencies into /opt/venv
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir -r services/api/requirements.txt


# Final runtime image (Next.js on :3000 + FastAPI on 127.0.0.1:8000)
FROM node:${NODE_VERSION}-slim

WORKDIR /app
ENV NODE_ENV="production"
ENV PORT="3000"
ENV HOSTNAME="0.0.0.0"
ENV PYTHONPATH="/app/services/matching:/app/services/api"
ENV CONNECT_API_INTERNAL_URL="http://127.0.0.1:8000"

RUN apt-get update -qq && \
    apt-get install --no-install-recommends -y python3 libgomp1 && \
    rm -rf /var/lib/apt/lists/*

COPY --from=build /opt/venv /opt/venv
COPY --from=build /app/.next /app/.next
COPY --from=build /app/public /app/public
COPY --from=build /app/node_modules /app/node_modules
COPY --from=build /app/package.json /app/package.json
COPY --from=build /app/next.config.ts /app/next.config.ts
COPY --from=build /app/services /app/services
COPY --from=build /app/docker-entrypoint.js /app/docker-entrypoint.js

RUN chmod +x /app/docker-entrypoint.js

EXPOSE 3000
ENTRYPOINT ["node", "/app/docker-entrypoint.js"]

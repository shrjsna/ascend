#!/usr/bin/env node
// Starts FastAPI (Ascend Connect backend on 127.0.0.1:8000) + Next.js (on 0.0.0.0:3000)

const { spawn } = require("node:child_process");

const env = {
  ...process.env,
  PYTHONPATH: "/app/services/matching:/app/services/api",
  CONNECT_API_INTERNAL_URL: "http://127.0.0.1:8000",
};

const api = spawn(
  "/opt/venv/bin/uvicorn",
  ["app.main:app", "--host", "127.0.0.1", "--port", "8000"],
  { stdio: "inherit", env }
);

const web = spawn(
  "npx",
  ["next", "start", "-H", "0.0.0.0", "-p", process.env.PORT || "3000"],
  { stdio: "inherit", env }
);

function shutdown(signal) {
  api.kill(signal);
  web.kill(signal);
}

process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));

web.on("exit", (code) => {
  api.kill("SIGTERM");
  process.exit(code ?? 0);
});

api.on("exit", (code) => {
  if (code && code !== 0) {
    console.error(`FastAPI exited with code ${code}`);
    web.kill("SIGTERM");
    process.exit(code);
  }
});

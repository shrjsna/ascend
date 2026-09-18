import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  vus: 50,
  duration: "30s",
  thresholds: {
    http_req_duration: ["p(95)<80"],
  },
};

const BASE = __ENV.API_URL || "http://127.0.0.1:8000";

export default function () {
  const lat = 12.9716 + (Math.random() - 0.5) * 0.02;
  const lng = 77.5946 + (Math.random() - 0.5) * 0.02;
  const res = http.get(`${BASE}/api/events/nearby?lat=${lat}&lng=${lng}&radius_km=25`);
  check(res, { "status 200": (r) => r.status === 200 });
  sleep(0.1);
}

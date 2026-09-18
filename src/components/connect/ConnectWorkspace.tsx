"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { Compass, Users, MessageSquare, Briefcase, Shield } from "lucide-react";

const API = process.env.NEXT_PUBLIC_CONNECT_API_URL || "http://127.0.0.1:8000";
const WS_BASE = API.replace(/^http/, "ws");

export type ConnectTab = "events" | "teams" | "chat" | "jd" | "privacy";

type EventItem = {
  id: string;
  title: string;
  description: string;
  kind: string;
  starts_at: string;
  venue_name: string;
  city: string;
  is_online: boolean;
  skills: string[];
  attendee_count: number;
  attending: boolean;
  distance_km: number | null;
  score: number;
  cache_status: string;
  reasons: string[];
};

type Suggestion = {
  user_id: string;
  username: string;
  score: number;
  delta: number;
  team_fit: number;
  candidate_fit: number;
  role: string | null;
  reasons: string[];
};

type TeamItem = {
  id: string;
  name: string;
  capacity: number;
  member_count: number;
  members: { id: string; username: string }[];
  conversation_id: string;
};

type ChatMessage = {
  id: number;
  sender_id: string;
  body: string;
  created_at: string;
};

type JdResult = {
  score: number;
  coverage: number;
  must_gate: number;
  gaps: {
    skill: string;
    cover: number;
    learn_cost: number;
    roi: number;
    path: { skill: string; known: boolean }[];
  }[];
};

type PrivacyExport = {
  user_id: string;
  username: string;
  coarse_location: [number, number] | null;
  consents: { purpose: string; granted: boolean; notice_version: string; created_at: string }[];
};

const TABS: { id: ConnectTab; label: string; icon: typeof Compass }[] = [
  { id: "events", label: "Nearby Events", icon: Compass },
  { id: "teams", label: "Team Matching", icon: Users },
  { id: "chat", label: "Live Chat", icon: MessageSquare },
  { id: "jd", label: "Graph JD Match", icon: Briefcase },
  { id: "privacy", label: "DPDP Privacy", icon: Shield },
];

export function ConnectWorkspace({
  initialTab = "events",
  userId = "u-demo",
}: {
  initialTab?: ConnectTab;
  userId?: string;
}) {
  const [tab, setTab] = useState<ConnectTab>(initialTab);
  const [radius, setRadius] = useState(25);
  const [includeOnline, setIncludeOnline] = useState(true);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [cacheInfo, setCacheInfo] = useState("");
  const [selectedEventId, setSelectedEventId] = useState("");
  const [teams, setTeams] = useState<TeamItem[]>([]);
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [activeConv, setActiveConv] = useState("team-team-blr-1");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [wsConnected, setWsConnected] = useState(false);
  const [jdText, setJdText] = useState(
    "Requirements:\n- Strong Python and PyTorch\n- Must know Docker and PostgreSQL\n- Experience with FastAPI or LLMs\nNice to have:\n- Kubernetes, AWS"
  );
  const [jdResult, setJdResult] = useState<JdResult | null>(null);
  const [privacyData, setPrivacyData] = useState<PrivacyExport | null>(null);
  const [locOptIn, setLocOptIn] = useState(true);
  const [toast, setToast] = useState("");
  const wsRef = useRef<WebSocket | null>(null);

  const authHeaders = { "Content-Type": "application/json", "X-User-Id": userId };

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(""), 3500);
  };

  const fetchEvents = useCallback(async () => {
    try {
      const url = `${API}/api/events/nearby?lat=12.9716&lng=77.5946&radius_km=${radius}&include_online=${includeOnline}`;
      const res = await fetch(url, { headers: { "X-User-Id": userId } });
      const data = await res.json();
      setEvents(data.items || []);
      setSessionId(data.session_id || "");
      const st = data.cache_stats;
      if (st) setCacheInfo(`Cache hits: ${st.hits} · misses: ${st.misses}`);
      if (!selectedEventId && data.items?.length) {
        const firstAtt = data.items.find((e: EventItem) => e.attending) || data.items[0];
        setSelectedEventId(firstAtt.id);
      }
    } catch {
      notify("Connect API not reachable on :8000");
    }
  }, [radius, includeOnline, selectedEventId, userId]);

  useEffect(() => {
    fetchEvents();
  }, [fetchEvents]);

  const loadTeamsAndSuggestions = useCallback(async (eventId: string) => {
    if (!eventId) return;
    const res = await fetch(`${API}/api/events/${eventId}/teams`, { headers: { "X-User-Id": userId } });
    if (!res.ok) {
      setTeams([]);
      setSuggestions([]);
      return;
    }
    const data = await res.json();
    const list: TeamItem[] = data.teams || [];
    setTeams(list);
    if (list.length > 0) {
      setActiveConv(list[0].conversation_id);
      const sRes = await fetch(`${API}/api/teams/${list[0].id}/suggestions`, { headers: { "X-User-Id": userId } });
      if (sRes.ok) {
        const sData = await sRes.json();
        setSuggestions(sData.suggestions || []);
      }
    } else {
      setSuggestions([]);
    }
  }, [userId]);

  useEffect(() => {
    if (tab === "teams" && selectedEventId) loadTeamsAndSuggestions(selectedEventId);
  }, [tab, selectedEventId, loadTeamsAndSuggestions]);

  useEffect(() => {
    if (tab === "privacy") {
      fetch(`${API}/api/privacy/export`, { headers: { "X-User-Id": userId } })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => d && setPrivacyData(d));
    }
  }, [tab, userId]);

  useEffect(() => {
    if (tab !== "chat" || !activeConv) return;
    fetch(`${API}/api/messages?conversation_id=${activeConv}`, { headers: { "X-User-Id": userId } })
      .then((r) => (r.ok ? r.json() : { messages: [] }))
      .then((d) => setMessages(d.messages || []));

    const ws = new WebSocket(`${WS_BASE}/ws/${activeConv}?user_id=${encodeURIComponent(userId)}`);
    wsRef.current = ws;
    ws.onopen = () => setWsConnected(true);
    ws.onclose = () => setWsConnected(false);
    ws.onmessage = (ev) => {
      try {
        const frame = JSON.parse(ev.data);
        if (frame.type === "message" && frame.message) {
          setMessages((prev) =>
            prev.some((m) => m.id === frame.message.id) ? prev : [...prev, frame.message]
          );
        }
      } catch {
        // ignore malformed frames
      }
    };
    return () => {
      ws.close();
      wsRef.current = null;
    };
  }, [tab, activeConv, userId]);

  const handleRsvp = async (eventId: string) => {
    await fetch(`${API}/api/events/${eventId}/rsvp`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ visibility: "attendees", looking_for_team: true }),
    });
    if (sessionId) {
      await fetch(`${API}/api/feedback/outcome`, {
        method: "POST",
        headers: authHeaders,
        body: JSON.stringify({ session_id: sessionId, kind: "event", item_id: eventId, outcome: "rsvped" }),
      });
    }
    notify("RSVP confirmed & feedback logged");
    setSelectedEventId(eventId);
    fetchEvents();
  };

  const handleRetrain = async () => {
    const r = await fetch(`${API}/api/feedback/retrain`, { method: "POST", headers: authHeaders });
    const d = await r.json();
    notify(`Weights updated · social=${d.event_weights.social.toFixed(2)}, skill=${d.event_weights.skill_fit.toFixed(2)}`);
    fetchEvents();
  };

  const handleSend = async () => {
    if (!draft.trim()) return;
    const body = draft.trim();
    setDraft("");
    await fetch(`${API}/api/messages`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ conversation_id: activeConv, body, client_id: crypto.randomUUID() }),
    });
  };

  const handleJdMatch = async () => {
    const r = await fetch(`${API}/api/match/jd`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ jd_text: jdText }),
    });
    setJdResult(await r.json());
  };

  const toggleLocationConsent = async (granted: boolean) => {
    setLocOptIn(granted);
    await fetch(`${API}/api/privacy/consent`, {
      method: "POST",
      headers: authHeaders,
      body: JSON.stringify({ purpose: "location", granted }),
    });
    if (granted) {
      await fetch(`${API}/api/privacy/location`, {
        method: "POST",
        headers: authHeaders,
        body: JSON.stringify({ lat: 12.9716, lng: 77.5946 }),
      });
    }
    const exp = await fetch(`${API}/api/privacy/export`, { headers: { "X-User-Id": userId } }).then((r) => r.json());
    setPrivacyData(exp);
    notify(granted ? "Location consent granted (~5.5 km coarse grid saved)" : "Location consent withdrawn & coordinates erased");
  };

  return (
    <div className="min-h-full bg-grid">
      <div className="mx-auto max-w-5xl px-4 py-8 space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-foreground">Ascend Connect</h1>
            <p className="text-sm text-muted-foreground">
              Nearby hackathons, graph-based team matching, realtime chat &amp; DPDP privacy controls
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {TABS.map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                onClick={() => setTab(id)}
                className={cn(
                  "flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition-colors border",
                  tab === id
                    ? "bg-primary/15 text-primary border-primary/30"
                    : "bg-card/60 text-muted-foreground border-border hover:text-foreground hover:bg-muted/50"
                )}
              >
                <Icon className="size-3.5" />
                {label}
              </button>
            ))}
          </div>
        </div>

        {toast && (
          <div className="rounded-xl border border-primary/30 bg-primary/10 px-4 py-2.5 text-sm text-foreground">
            {toast}
          </div>
        )}

        {tab === "events" && (
          <section className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-border bg-card/80 p-4">
              <div className="flex flex-wrap items-center gap-4">
                <label className="text-sm font-medium text-foreground">
                  Radius limit: <span className="text-primary font-semibold">{radius} km</span>
                </label>
                <input
                  type="range"
                  min={5}
                  max={150}
                  step={5}
                  value={radius}
                  onChange={(e) => setRadius(Number(e.target.value))}
                  className="w-40 accent-primary"
                />
                <label className="flex items-center gap-2 text-sm text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={includeOnline}
                    onChange={(e) => setIncludeOnline(e.target.checked)}
                  />
                  Include online
                </label>
              </div>
              <div className="flex items-center gap-3">
                <span className="text-xs text-muted-foreground">{cacheInfo}</span>
                <Button variant="outline" size="sm" onClick={handleRetrain}>
                  Retrain Weights
                </Button>
              </div>
            </div>

            <div className="grid gap-3">
              {events.map((ev) => (
                <div
                  key={ev.id}
                  className="rounded-2xl border border-border bg-card/80 p-5 flex flex-col md:flex-row md:items-center justify-between gap-4"
                >
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs uppercase tracking-wider px-2 py-0.5 rounded bg-primary/15 text-primary font-medium">
                        {ev.kind}
                      </span>
                      <span className="text-xs px-2 py-0.5 rounded bg-muted text-muted-foreground">
                        score {ev.score.toFixed(2)}
                      </span>
                      <span className="text-xs px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400">
                        cache: {ev.cache_status}
                      </span>
                    </div>
                    <h2 className="text-base font-semibold text-foreground">{ev.title}</h2>
                    <p className="text-sm text-muted-foreground">{ev.description}</p>
                    <p className="text-xs text-foreground/80">{ev.reasons.join(" · ")}</p>
                  </div>
                  <div className="flex flex-col items-end gap-2 shrink-0">
                    <span className="text-xs text-muted-foreground">
                      {ev.distance_km !== null ? `${ev.distance_km} km away` : "Online"} · {ev.attendee_count} going
                    </span>
                    <Button
                      size="sm"
                      variant={ev.attending ? "outline" : "default"}
                      onClick={() => handleRsvp(ev.id)}
                    >
                      {ev.attending ? "Attending ✓" : "RSVP"}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {tab === "teams" && (
          <section className="space-y-5">
            {teams.map((t) => (
              <div key={t.id} className="rounded-2xl border border-border bg-card/80 p-5 space-y-1.5">
                <div className="flex items-center justify-between">
                  <h2 className="text-base font-semibold text-foreground">{t.name}</h2>
                  <span className="text-xs text-muted-foreground">
                    {t.member_count}/{t.capacity} slots filled
                  </span>
                </div>
                <p className="text-sm text-muted-foreground">
                  Members: {t.members.map((m) => m.username).join(", ")}
                </p>
              </div>
            ))}

            <div className="space-y-3">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                Graph + Vector Teammate Suggestions (Marginal Gain)
              </h3>
              {suggestions.length === 0 ? (
                <p className="text-sm text-muted-foreground">RSVP to an event with an open team to view suggestions.</p>
              ) : (
                suggestions.map((s) => (
                  <div
                    key={s.user_id}
                    className="rounded-2xl border border-border bg-card/80 p-4 flex items-center justify-between gap-4"
                  >
                    <div>
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-semibold text-foreground">{s.username}</span>
                        {s.role && (
                          <span className="text-xs px-2 py-0.5 rounded bg-primary/15 text-primary">
                            best role: {s.role}
                          </span>
                        )}
                        <span className="text-xs text-emerald-400">ΔF +{s.delta.toFixed(3)}</span>
                      </div>
                      <p className="text-xs text-muted-foreground mt-1">{s.reasons.join(" · ")}</p>
                    </div>
                    <span className="text-sm font-mono text-foreground">{(s.score * 100).toFixed(0)}%</span>
                  </div>
                ))
              )}
            </div>
          </section>
        )}

        {tab === "chat" && (
          <section className="rounded-2xl border border-border bg-card/80 p-5 space-y-4">
            <div className="flex items-center justify-between border-b border-border pb-3">
              <span className="font-semibold text-foreground">Room: {activeConv}</span>
              <span className={cn("text-xs", wsConnected ? "text-emerald-400" : "text-amber-400")}>
                {wsConnected ? "● WebSocket Live" : "○ Connecting..."}
              </span>
            </div>
            <div className="space-y-2 max-h-80 overflow-y-auto pr-2">
              {messages.map((m) => (
                <div key={m.id} className="rounded-lg border border-border bg-background/60 px-3 py-2 text-sm">
                  <span className="text-xs font-semibold text-primary mr-2">{m.sender_id}</span>
                  <span className="text-foreground">{m.body}</span>
                </div>
              ))}
            </div>
            <div className="flex gap-2">
              <input
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleSend()}
                placeholder="Type a message..."
                className="flex-1 rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
              />
              <Button onClick={handleSend} size="sm">
                Send
              </Button>
            </div>
          </section>
        )}

        {tab === "jd" && (
          <section className="space-y-4">
            <textarea
              rows={6}
              value={jdText}
              onChange={(e) => setJdText(e.target.value)}
              className="w-full rounded-2xl border border-border bg-card/80 p-4 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
            />
            <Button onClick={handleJdMatch}>Run Graph Gap Analysis (No LLM)</Button>
            {jdResult && (
              <div className="rounded-2xl border border-border bg-card/80 p-5 space-y-3">
                <div className="flex flex-wrap gap-6 text-sm">
                  <span>Score: <strong className="text-primary">{(jdResult.score * 100).toFixed(0)}%</strong></span>
                  <span>Soft coverage: <strong>{(jdResult.coverage * 100).toFixed(0)}%</strong></span>
                  <span>Must-have gate: <strong>{(jdResult.must_gate * 100).toFixed(0)}%</strong></span>
                </div>
                <div className="space-y-2">
                  {jdResult.gaps.map((g) => (
                    <div
                      key={g.skill}
                      className="rounded-lg border border-border bg-background/60 px-3 py-2 text-xs flex justify-between gap-4"
                    >
                      <span>
                        <strong className="text-foreground">{g.skill}</strong> (ROI {g.roi.toFixed(2)}, cost {g.learn_cost})
                      </span>
                      <span className="text-muted-foreground">
                        Path: {g.path.map((p) => (p.known ? `[${p.skill}]` : p.skill)).join(" → ")}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </section>
        )}

        {tab === "privacy" && (
          <section className="rounded-2xl border border-border bg-card/80 p-5 space-y-4">
            <div>
              <h2 className="text-base font-semibold text-foreground">DPDP Act Privacy &amp; Consent Controls</h2>
              <p className="text-xs text-muted-foreground mt-1">
                Exact GPS coordinates are never stored. Location is snapped to a ~5.5 km grid and erased immediately on withdrawal.
              </p>
            </div>
            <div className="flex items-center justify-between rounded-xl border border-border bg-background/60 p-4">
              <div>
                <p className="text-sm font-medium text-foreground">Opt-in Coarse Location</p>
                <p className="text-xs text-muted-foreground">
                  Stored grid cell: {privacyData?.coarse_location ? privacyData.coarse_location.join(", ") : "None (erased)"}
                </p>
              </div>
              <Button size="sm" variant={locOptIn ? "outline" : "default"} onClick={() => toggleLocationConsent(!locOptIn)}>
                {locOptIn ? "Withdraw & Erase" : "Grant Consent"}
              </Button>
            </div>
            {privacyData && (
              <div className="space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                  Your Exportable Data (DPDP Right of Access)
                </p>
                <pre className="rounded-xl border border-border bg-background p-3 text-xs text-muted-foreground overflow-x-auto max-h-60">
                  {JSON.stringify(privacyData, null, 2)}
                </pre>
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  );
}

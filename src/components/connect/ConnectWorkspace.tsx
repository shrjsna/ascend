"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  Compass,
  Users,
  MessageSquare,
  Briefcase,
  Shield,
  Bell,
  Plus,
  UserPlus,
  Check,
  X,
  Ban,
  Send,
  Star,
  Sparkles,
  LogOut,
  Search,
  Copy,
} from "lucide-react";

export type ConnectTab = "events" | "teams" | "chat" | "jd" | "privacy";

type UserAccount = {
  id: string;
  handle: string;
  email: string;
  username: string;
  is_demo?: boolean;
  college: string;
  skills: Record<string, number>;
  target_skills: Record<string, number>;
  past_work_skills?: Record<string, number>;
  goals: Record<string, number>;
  level: number;
};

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

type Attendee = {
  user_id: string;
  username: string;
  college: string;
  skills: string[];
  level: number;
  looking_for_team: boolean;
};

type TeamItem = {
  id: string;
  name: string;
  owner_id: string;
  capacity: number;
  member_count: number;
  members: { id: string; username: string }[];
  conversation_id: string;
};

type JoinReqItem = {
  id: string;
  team_id: string;
  user_id: string;
  username: string;
  college: string;
  skills: string[];
  message: string;
  status: string;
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

type UserSearchHit = {
  user_id: string;
  handle: string;
  username: string;
  college: string;
  skills: string[];
  is_demo?: boolean;
  dm_id: string | null;
  dm_status: string | null;
};

type ConvItem = {
  id: string;
  kind: string;
  status: string;
  title: string;
  created_by: string;
  is_incoming_request: boolean;
  members: { id: string; username: string }[];
  last_message: string;
};

type ChatMessage = {
  id: number;
  sender_id: string;
  sender_name?: string;
  body: string;
  created_at: string;
};

type NotificationItem = {
  id: string;
  type: string;
  payload: Record<string, unknown>;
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

const QUICK_SKILLS = [
  "python", "react", "typescript", "nextjs", "fastapi", "nodejs",
  "postgresql", "docker", "kubernetes", "pytorch", "llm", "figma",
  "ui_design", "rust", "aws", "tailwind",
];

const TABS: { id: ConnectTab; label: string; icon: typeof Compass }[] = [
  { id: "events", label: "Nearby Events", icon: Compass },
  { id: "teams", label: "Teams & Matching", icon: Users },
  { id: "chat", label: "Messages", icon: MessageSquare },
  { id: "jd", label: "JD Gap Match", icon: Briefcase },
  { id: "privacy", label: "Profile & DPDP", icon: Shield },
];

const STORAGE_TOKEN = "ascend_connect_token";

function getApiBase(): string {
  if (process.env.NEXT_PUBLIC_CONNECT_API_URL) {
    return `${process.env.NEXT_PUBLIC_CONNECT_API_URL.replace(/\/$/, "")}/api`;
  }
  // Same-origin Next.js proxy (/connect-api -> FastAPI :8000/api):
  // works seamlessly on localhost, Wi-Fi LAN, Cloudflare Tunnel, localhost.run, and Vercel!
  return "/connect-api";
}

function getWsOrigin(): string | null {
  if (process.env.NEXT_PUBLIC_CONNECT_API_URL) {
    return process.env.NEXT_PUBLIC_CONNECT_API_URL.replace(/\/$/, "").replace(/^http/, "ws");
  }
  if (typeof window !== "undefined" && window.location.protocol === "http:") {
    return `ws://${window.location.hostname}:8000`;
  }
  // On a single-port HTTPS tunnel (e.g. trycloudflare / localhost.run), use cursor polling fallback
  return null;
}

export function ConnectWorkspace({ initialTab = "events" }: { initialTab?: ConnectTab }) {
  const api = useMemo(() => getApiBase(), []);
  const wsBase = useMemo(() => getWsOrigin(), []);

  // Auth / Real Multi-User state
  const [token, setToken] = useState<string>("");
  const [me, setMe] = useState<UserAccount | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [authMode, setAuthMode] = useState<"login" | "register">("register");
  const [authHandle, setAuthHandle] = useState("");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authUsername, setAuthUsername] = useState("");
  const [authCollege, setAuthCollege] = useState("");
  const [authSkills, setAuthSkills] = useState<string[]>(["python", "react"]);
  const [authError, setAuthError] = useState("");
  const [realUsersOnly, setRealUsersOnly] = useState(true);

  // Navigation & Notifications
  const [tab, setTab] = useState<ConnectTab>(initialTab);
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [notifOpen, setNotifOpen] = useState(false);
  const [toast, setToast] = useState("");

  // Events
  const [radius, setRadius] = useState(25);
  const [includeOnline, setIncludeOnline] = useState(true);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [cacheInfo, setCacheInfo] = useState("");
  const [showCreateEvent, setShowCreateEvent] = useState(false);
  const [newEvTitle, setNewEvTitle] = useState("");
  const [newEvDesc, setNewEvDesc] = useState("");
  const [newEvKind, setNewEvKind] = useState<"hackathon" | "meetup" | "workshop">("hackathon");
  const [newEvVenue, setNewEvVenue] = useState("Bengaluru");
  const [newEvOnline, setNewEvOnline] = useState(false);
  const [expandedAttendeesEvent, setExpandedAttendeesEvent] = useState<string>("");
  const [attendees, setAttendees] = useState<Attendee[]>([]);

  // Teams & Matching
  const [selectedEventId, setSelectedEventId] = useState("");
  const [teams, setTeams] = useState<TeamItem[]>([]);
  const [joinReqsByTeam, setJoinReqsByTeam] = useState<Record<string, JoinReqItem[]>>({});
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [showCreateTeam, setShowCreateTeam] = useState(false);
  const [newTeamName, setNewTeamName] = useState("");
  const [newTeamCap, setNewTeamCap] = useState(4);
  const [newTeamSkills, setNewTeamSkills] = useState<string[]>(["python", "react", "docker"]);
  const [autoFormResult, setAutoFormResult] = useState<string>("");

  // Chat & Messages
  const [conversations, setConversations] = useState<ConvItem[]>([]);
  const [chatFilter, setChatFilter] = useState<"primary" | "requests">("primary");
  const [activeConvId, setActiveConvId] = useState("");
  const [userSearchQ, setUserSearchQ] = useState("");
  const [userSearchResults, setUserSearchResults] = useState<UserSearchHit[]>([]);
  const [dmIntro, setDmIntro] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [wsConnected, setWsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);

  // JD & Privacy / Profile
  const [jdText, setJdText] = useState(
    "Requirements:\n- Strong Python and PyTorch\n- Must know Docker and PostgreSQL\n- Experience with FastAPI or LLMs\nNice to have:\n- Kubernetes, AWS"
  );
  const [jdResult, setJdResult] = useState<JdResult | null>(null);
  const [privacyData, setPrivacyData] = useState<PrivacyExport | null>(null);
  const [locOptIn, setLocOptIn] = useState(true);
  const [editSkills, setEditSkills] = useState<string[]>([]);
  const [editTargets, setEditTargets] = useState<string[]>([]);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    setTimeout(() => setToast(""), 4000);
  }, []);

  const authHeaders = useCallback(
    (json = true): Record<string, string> => {
      const h: Record<string, string> = {};
      if (json) h["Content-Type"] = "application/json";
      if (token) h["Authorization"] = `Bearer ${token}`;
      return h;
    },
    [token]
  );

  // Load saved JWT token on mount; if not signed in yet, open real account sign-in/sign-up
  useEffect(() => {
    const saved = typeof window !== "undefined" ? localStorage.getItem(STORAGE_TOKEN) : null;
    if (saved) setToken(saved);
    else setAuthModalOpen(true);
  }, []);

  // Fetch current user + notifications whenever token changes
  const fetchMeAndNotifs = useCallback(async () => {
    try {
      const [meRes, nRes] = await Promise.all([
        fetch(`${api}/auth/me`, { headers: authHeaders(false) }),
        fetch(`${api}/notifications`, { headers: authHeaders(false) }),
      ]);
      if (meRes.ok) {
        const u: UserAccount = await meRes.json();
        setMe(u);
        setEditSkills(Object.keys(u.skills || {}));
        setEditTargets(Object.keys(u.target_skills || {}));
      }
      if (nRes.ok) {
        const nd = await nRes.json();
        setNotifications(nd.notifications || []);
      }
    } catch {
      notify(`Backend not reachable at ${api}`);
    }
  }, [api, authHeaders, notify]);

  useEffect(() => {
    fetchMeAndNotifs();
    const timer = setInterval(fetchMeAndNotifs, 6000);
    return () => clearInterval(timer);
  }, [fetchMeAndNotifs]);

  // Auth submit
  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError("");
    const endpoint = authMode === "register" ? "/auth/register" : "/auth/login";
    const body =
      authMode === "register"
        ? {
            email: authEmail,
            password: authPassword,
            handle: authHandle.trim() || undefined,
            username: authUsername,
            college: authCollege,
            skills: Object.fromEntries(authSkills.map((s) => [s, 0.85])),
            target_skills: { docker: 0.8, llm: 0.8 },
          }
        : { email: authEmail, password: authPassword };
    const r = await fetch(`${api}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json();
    if (!r.ok) {
      setAuthError(data.detail || "Authentication failed");
      return;
    }
    localStorage.setItem(STORAGE_TOKEN, data.token);
    setToken(data.token);
    setMe(data.user);
    setAuthModalOpen(false);
    notify(`Signed in as ${data.user.username}`);
  };

  const quickLoginDemo = async (email: string) => {
    const r = await fetch(`${api}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password: "demo1234" }),
    });
    if (r.ok) {
      const data = await r.json();
      localStorage.setItem(STORAGE_TOKEN, data.token);
      setToken(data.token);
      setMe(data.user);
      setAuthModalOpen(false);
      notify(`Switched account to ${data.user.username}`);
    }
  };

  const handleLogoutLocal = () => {
    localStorage.removeItem(STORAGE_TOKEN);
    setToken("");
    setAuthModalOpen(true);
  };

  // Events
  const fetchEvents = useCallback(async () => {
    try {
      const url = `${api}/events/nearby?lat=12.9716&lng=77.5946&radius_km=${radius}&include_online=${includeOnline}`;
      const res = await fetch(url, { headers: authHeaders(false) });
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
      // handled in fetchMeAndNotifs
    }
  }, [api, radius, includeOnline, selectedEventId, authHeaders]);

  useEffect(() => {
    fetchEvents();
  }, [fetchEvents]);

  const handleCreateEvent = async (e: React.FormEvent) => {
    e.preventDefault();
    const starts = new Date(Date.now() + 3 * 86400_000).toISOString();
    const ends = new Date(Date.now() + 5 * 86400_000).toISOString();
    const r = await fetch(`${api}/events`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({
        title: newEvTitle,
        description: newEvDesc,
        kind: newEvKind,
        starts_at: starts,
        ends_at: ends,
        lat: newEvOnline ? null : 12.965,
        lng: newEvOnline ? null : 77.605,
        venue_name: newEvVenue,
        city: newEvOnline ? "Online" : "Bengaluru",
        is_online: newEvOnline,
      }),
    });
    if (r.ok) {
      const created = await r.json();
      await fetch(`${api}/events/${created.id}/rsvp`, {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ visibility: "attendees", looking_for_team: true }),
      });
      setNewEvTitle("");
      setNewEvDesc("");
      setShowCreateEvent(false);
      setSelectedEventId(created.id);
      notify(`Created & RSVP'd to "${created.title}"`);
      fetchEvents();
    }
  };

  const handleRsvp = async (eventId: string) => {
    await fetch(`${api}/events/${eventId}/rsvp`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ visibility: "attendees", looking_for_team: true }),
    });
    if (sessionId) {
      await fetch(`${api}/feedback/outcome`, {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ session_id: sessionId, kind: "event", item_id: eventId, outcome: "rsvped" }),
      });
    }
    notify("RSVP confirmed — you can now see attendees & join teams");
    setSelectedEventId(eventId);
    fetchEvents();
  };

  const toggleAttendees = async (eventId: string) => {
    if (expandedAttendeesEvent === eventId) {
      setExpandedAttendeesEvent("");
      return;
    }
    const r = await fetch(`${api}/events/${eventId}/attendees`, { headers: authHeaders(false) });
    if (!r.ok) {
      notify("RSVP first to view event attendees (privacy-first)");
      return;
    }
    const d = await r.json();
    setAttendees(d.attendees || []);
    setExpandedAttendeesEvent(eventId);
  };

  // Teams & Join Requests
  const loadTeamsAndSuggestions = useCallback(async () => {
    if (!selectedEventId) return;
    const res = await fetch(`${api}/events/${selectedEventId}/teams`, { headers: authHeaders(false) });
    if (!res.ok) {
      setTeams([]);
      setSuggestions([]);
      setJoinReqsByTeam({});
      return;
    }
    const data = await res.json();
    const list: TeamItem[] = data.teams || [];
    setTeams(list);

    const reqMap: Record<string, JoinReqItem[]> = {};
    for (const t of list) {
      if (me && t.owner_id === me.id) {
        const jr = await fetch(`${api}/teams/${t.id}/join-requests`, { headers: authHeaders(false) });
        if (jr.ok) reqMap[t.id] = (await jr.json()).requests || [];
      }
    }
    setJoinReqsByTeam(reqMap);

    const myTeam = list.find((t) => me && t.members.some((m) => m.id === me.id)) || list[0];
    if (myTeam) {
      const sRes = await fetch(`${api}/teams/${myTeam.id}/suggestions`, { headers: authHeaders(false) });
      if (sRes.ok) setSuggestions((await sRes.json()).suggestions || []);
    } else {
      setSuggestions([]);
    }
  }, [api, selectedEventId, authHeaders, me]);

  useEffect(() => {
    if (tab === "teams" && selectedEventId) loadTeamsAndSuggestions();
  }, [tab, selectedEventId, loadTeamsAndSuggestions]);

  const handleCreateTeam = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEventId) return;
    const skillObj = Object.fromEntries(newTeamSkills.map((s) => [s, 0.9]));
    const r = await fetch(`${api}/teams`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({
        event_id: selectedEventId,
        name: newTeamName,
        capacity: newTeamCap,
        roles: [
          { name: "builder", skills: skillObj, count: Math.max(1, Math.ceil(newTeamCap / 2)), must: [] },
          { name: "specialist", skills: { pytorch: 0.8, figma: 0.7, docker: 0.7 }, count: Math.max(1, Math.floor(newTeamCap / 2)), must: [] },
        ],
      }),
    });
    if (!r.ok) {
      notify((await r.json()).detail || "RSVP to the event before creating a team");
      return;
    }
    const created = await r.json();
    setNewTeamName("");
    setShowCreateTeam(false);
    notify(`Team "${created.name}" created with live team chat!`);
    loadTeamsAndSuggestions();
  };

  const handleRequestJoin = async (teamId: string) => {
    const r = await fetch(`${api}/teams/${teamId}/join-requests`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ message: `Hi! I'd love to contribute with ${Object.keys(me?.skills || {}).slice(0, 3).join(", ")}.` }),
    });
    if (r.ok) notify("Join request sent to the team owner!");
    else notify((await r.json()).detail || "Could not send request");
  };

  const handleRespondJoin = async (reqId: string, accept: boolean) => {
    const endpoint = accept ? `/join-requests/${reqId}/accept` : `/join-requests/${reqId}/decline`;
    const r = await fetch(`${api}${endpoint}`, { method: "POST", headers: authHeaders(false) });
    if (r.ok) {
      notify(accept ? "Member accepted atomically & added to team chat!" : "Join request declined");
      loadTeamsAndSuggestions();
    } else {
      notify((await r.json()).detail || "Action failed");
    }
  };

  const handleAutoForm = async () => {
    if (!selectedEventId) return;
    const r = await fetch(`${api}/events/${selectedEventId}/auto-form`, {
      method: "POST",
      headers: authHeaders(false),
    });
    if (r.ok) {
      const d = await r.json();
      setAutoFormResult(
        `Formed ${d.teams.length} balanced teams (objective ${d.greedy_objective} → ${d.objective}, ${d.swaps} swaps): ` +
          d.teams.map((t: { id: string; members: { username: string }[] }) => `[${t.members.map((m) => m.username).join(", ")}]`).join(" · ")
      );
    }
  };

  const handleWorkMarker = async (team: TeamItem) => {
    if (!me) return;
    const ratings: Record<string, number> = {};
    for (const m of team.members) {
      if (m.id !== me.id) ratings[`${me.id}:${m.id}`] = 5;
    }
    const r = await fetch(`${api}/feedback/work-marker`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({
        event_id: selectedEventId,
        event_kind: "hackathon",
        team_id: team.id,
        members: team.members.map((m) => m.id),
        skills_used: { [me.id]: Object.keys(me.skills) },
        ratings,
        completed: true,
      }),
    });
    if (r.ok) {
      notify("Work marker saved! Social graph & proven skills updated.");
      fetchMeAndNotifs();
    }
  };

  // Search users by @username handle / name / ID / skill
  const searchUsers = useCallback(
    async (q: string) => {
      try {
        const r = await fetch(
          `${api}/users/search?q=${encodeURIComponent(q)}&real_only=${realUsersOnly}`,
          { headers: authHeaders(false) }
        );
        if (r.ok) setUserSearchResults((await r.json()).users || []);
      } catch {
        // ignore transient errors
      }
    },
    [api, authHeaders, realUsersOnly]
  );

  useEffect(() => {
    if (tab === "chat") searchUsers(userSearchQ);
  }, [tab, userSearchQ, realUsersOnly, searchUsers]);

  // DM requests & Safety
  const handleSendDmRequest = async (targetUserId: string, username: string, customIntro?: string) => {
    const intro = (customIntro || dmIntro).trim() || `Hey ${username}! Want to connect on Ascend?`;
    const r = await fetch(`${api}/dm/requests`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ target_user_id: targetUserId, intro }),
    });
    if (r.ok) {
      const d = await r.json();
      setDmIntro("");
      notify(d.status === "active" ? `Opened chat with ${username}` : `Message request sent to ${username}`);
      setActiveConvId(d.conversation_id);
      setTab("chat");
      fetchConversations();
      searchUsers(userSearchQ);
    } else {
      notify((await r.json()).detail || "Could not send message request");
    }
  };

  const handleBlockUser = async (targetUserId: string, username: string) => {
    const r = await fetch(`${api}/safety/block/${targetUserId}`, {
      method: "POST",
      headers: authHeaders(false),
    });
    if (r.ok) {
      notify(`Blocked ${username} — hidden from attendees, teams & messages`);
      if (expandedAttendeesEvent) toggleAttendees(expandedAttendeesEvent);
      loadTeamsAndSuggestions();
    }
  };

  // Conversations & Live WebSocket Chat
  const fetchConversations = useCallback(async () => {
    const r = await fetch(`${api}/conversations`, { headers: authHeaders(false) });
    if (r.ok) {
      const list: ConvItem[] = (await r.json()).conversations || [];
      setConversations(list);
      if (!activeConvId && list.length > 0) setActiveConvId(list[0].id);
    }
  }, [api, authHeaders, activeConvId]);

  useEffect(() => {
    if (tab === "chat") {
      fetchConversations();
      const iv = setInterval(fetchConversations, 5000);
      return () => clearInterval(iv);
    }
  }, [tab, fetchConversations]);

  const activeConv = conversations.find((c) => c.id === activeConvId);

  useEffect(() => {
    if (tab !== "chat" || !activeConvId) return;
    let lastId = 0;
    const pollMessages = async () => {
      try {
        const r = await fetch(`${api}/messages?conversation_id=${activeConvId}&after=${lastId}`, {
          headers: authHeaders(false),
        });
        if (!r.ok) return;
        const d = await r.json();
        const incoming: ChatMessage[] = d.messages || [];
        if (incoming.length > 0) {
          lastId = Math.max(lastId, ...incoming.map((m) => m.id));
          setMessages((prev) => {
            const seen = new Set(prev.map((m) => m.id));
            const merged = [...prev];
            for (const m of incoming) if (!seen.has(m.id)) merged.push(m);
            return merged;
          });
        }
      } catch {
        // retry on next tick
      }
    };
    setMessages([]);
    pollMessages();
    const pollTimer = setInterval(pollMessages, 2000);

    let ws: WebSocket | null = null;
    if (wsBase) {
      const qs = token ? `token=${encodeURIComponent(token)}` : `user_id=${encodeURIComponent(me?.id || "u-demo")}`;
      ws = new WebSocket(`${wsBase}/ws/${activeConvId}?${qs}`);
      wsRef.current = ws;
      ws.onopen = () => setWsConnected(true);
      ws.onclose = () => setWsConnected(false);
      ws.onmessage = (ev) => {
        try {
          const frame = JSON.parse(ev.data);
          if (frame.type === "message" && frame.message) {
            lastId = Math.max(lastId, frame.message.id);
            setMessages((prev) =>
              prev.some((m) => m.id === frame.message.id) ? prev : [...prev, frame.message]
            );
          }
        } catch {
          // ignore
        }
      };
    } else {
      setWsConnected(true); // live cursor-sync over HTTPS
    }
    return () => {
      clearInterval(pollTimer);
      ws?.close();
      wsRef.current = null;
    };
  }, [tab, activeConvId, api, wsBase, token, me?.id, authHeaders]);

  const handleRespondDm = async (convId: string, accept: boolean) => {
    const r = await fetch(`${api}/dm/${convId}/respond`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ accept }),
    });
    if (r.ok) {
      notify(accept ? "Message request accepted — live chat is now active!" : "Message request declined");
      fetchConversations();
    }
  };

  const handleSendMessage = async () => {
    if (!draft.trim() || !activeConvId) return;
    const body = draft.trim();
    setDraft("");
    const r = await fetch(`${api}/messages`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ conversation_id: activeConvId, body, client_id: crypto.randomUUID() }),
    });
    if (!r.ok) {
      notify((await r.json()).detail || "Message rejected (DM must be accepted first)");
    } else {
      const sent: ChatMessage = await r.json();
      setMessages((prev) =>
        prev.some((m) => m.id === sent.id)
          ? prev
          : [...prev, { ...sent, sender_name: me?.username || sent.sender_id }]
      );
    }
  };

  // Profile / Privacy / JD
  useEffect(() => {
    if (tab === "privacy") {
      fetch(`${api}/privacy/export`, { headers: authHeaders(false) })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => d && setPrivacyData(d));
    }
  }, [tab, api, authHeaders]);

  const saveProfile = async () => {
    if (!me) return;
    const r = await fetch(`${api}/profile/me`, {
      method: "PUT",
      headers: authHeaders(true),
      body: JSON.stringify({
        username: me.username,
        college: me.college,
        skills: Object.fromEntries(editSkills.map((s) => [s, 0.85])),
        target_skills: Object.fromEntries(editTargets.map((s) => [s, 0.9])),
        goals: me.goals,
        level: me.level,
      }),
    });
    if (r.ok) {
      setMe(await r.json());
      notify("Profile & skills updated — rankings refreshed!");
      fetchEvents();
    }
  };

  const toggleLocationConsent = async (granted: boolean) => {
    setLocOptIn(granted);
    await fetch(`${api}/privacy/consent`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ purpose: "location", granted }),
    });
    if (granted) {
      await fetch(`${api}/privacy/location`, {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ lat: 12.9716, lng: 77.5946 }),
      });
    }
    const exp = await fetch(`${api}/privacy/export`, { headers: authHeaders(false) }).then((r) => r.json());
    setPrivacyData(exp);
    notify(granted ? "Location consent granted (~5.5 km coarse grid)" : "Location consent withdrawn & erased");
  };

  const handleJdMatch = async () => {
    const r = await fetch(`${api}/match/jd`, {
      method: "POST",
      headers: authHeaders(true),
      body: JSON.stringify({ jd_text: jdText }),
    });
    setJdResult(await r.json());
  };

  const handleRetrain = async () => {
    const r = await fetch(`${api}/feedback/retrain`, { method: "POST", headers: authHeaders(false) });
    const d = await r.json();
    notify(`Weights retrained · social=${d.event_weights.social.toFixed(2)}, skill=${d.event_weights.skill_fit.toFixed(2)}`);
    fetchEvents();
  };

  const toggleChip = (list: string[], setList: (v: string[]) => void, slug: string) => {
    setList(list.includes(slug) ? list.filter((x) => x !== slug) : [...list, slug]);
  };

  return (
    <div className="min-h-full bg-grid">
      <div className="mx-auto max-w-6xl px-4 py-6 space-y-5">
        {/* Multi-user account bar */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-card/80 px-4 py-3">
          <div className="flex items-center gap-3">
            <div className="flex size-9 items-center justify-center rounded-full bg-primary/20 border border-primary/30 text-sm font-bold text-primary">
              {(me?.username || "A")[0].toUpperCase()}
            </div>
            <div>
              <div className="flex items-center gap-2 flex-wrap">
                <p className="text-sm font-semibold text-foreground">
                  {me?.username || "Connecting..."}{" "}
                  <span className="text-xs font-normal text-muted-foreground">
                    {me?.college ? `· ${me.college}` : ""}
                  </span>
                </p>
                {me?.handle && (
                  <button
                    type="button"
                    onClick={() => {
                      navigator.clipboard?.writeText(`@${me.handle}`);
                      notify(`Copied your username: @${me.handle}`);
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-primary/30 bg-primary/10 px-2 py-0.5 text-xs font-mono text-primary hover:bg-primary/20"
                    title="Share this @username with friends so they can find you"
                  >
                    @{me.handle}
                    <Copy className="size-3" />
                  </button>
                )}
              </div>
              <p className="text-xs text-muted-foreground">
                Skills: {Object.keys(me?.skills || {}).slice(0, 5).join(", ") || "none"}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 relative">
            <Button variant="outline" size="sm" onClick={() => setAuthModalOpen((v) => !v)} className="gap-1.5">
              <UserPlus className="size-3.5" />
              Switch / New User
            </Button>
            <Button variant="ghost" size="sm" onClick={() => setNotifOpen((v) => !v)} className="relative">
              <Bell className="size-4" />
              {notifications.length > 0 && (
                <span className="ml-1 rounded-full bg-primary px-1.5 text-[10px] text-primary-foreground">
                  {notifications.length}
                </span>
              )}
            </Button>
            {token && (
              <Button variant="ghost" size="sm" onClick={handleLogoutLocal} title="Sign out of Connect account">
                <LogOut className="size-3.5" />
              </Button>
            )}

            {notifOpen && (
              <div className="absolute right-0 top-full mt-2 w-80 rounded-xl border border-border bg-card shadow-xl p-3 z-50 space-y-2">
                <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Notifications</p>
                {notifications.length === 0 ? (
                  <p className="text-xs text-muted-foreground">No notifications yet.</p>
                ) : (
                  notifications.slice(-6).reverse().map((n) => (
                    <div key={n.id} className="rounded-lg border border-border bg-background/60 p-2 text-xs">
                      <span className="font-semibold text-primary">{n.type}</span>
                      <p className="text-muted-foreground mt-0.5 truncate">{JSON.stringify(n.payload)}</p>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </div>

        {/* Auth modal for real multi-user registration / login */}
        {authModalOpen && (
          <div className="rounded-2xl border border-primary/40 bg-card p-5 space-y-4 shadow-lg">
            <div className="flex items-center justify-between">
              <div className="flex gap-2">
                <Button size="sm" variant={authMode === "register" ? "default" : "outline"} onClick={() => setAuthMode("register")}>
                  Create Real Account
                </Button>
                <Button size="sm" variant={authMode === "login" ? "default" : "outline"} onClick={() => setAuthMode("login")}>
                  Sign In
                </Button>
              </div>
              <Button size="sm" variant="ghost" onClick={() => setAuthModalOpen(false)}>
                <X className="size-4" />
              </Button>
            </div>

            <form onSubmit={handleAuthSubmit} className="grid gap-3 md:grid-cols-2">
              {authMode === "register" && (
                <>
                  <input
                    required
                    value={authHandle}
                    onChange={(e) => setAuthHandle(e.target.value)}
                    placeholder="Unique @username (e.g. shree)"
                    className="rounded-lg border border-border bg-background px-3 py-2 text-sm font-mono"
                  />
                  <input
                    required
                    value={authUsername}
                    onChange={(e) => setAuthUsername(e.target.value)}
                    placeholder="Display name (e.g. Shreesha)"
                    className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  />
                  <input
                    value={authCollege}
                    onChange={(e) => setAuthCollege(e.target.value)}
                    placeholder="College / Org (e.g. RVCE)"
                    className="md:col-span-2 rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  />
                </>
              )}
              <input
                required
                type={authMode === "register" ? "email" : "text"}
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
                placeholder={authMode === "register" ? "Email" : "Email or @username"}
                className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
              />
              <input
                required
                type="password"
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
                placeholder="Password (min 4 chars)"
                className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
              />
              {authMode === "register" && (
                <div className="md:col-span-2 space-y-1.5">
                  <p className="text-xs text-muted-foreground">Pick your skills:</p>
                  <div className="flex flex-wrap gap-1.5">
                    {QUICK_SKILLS.map((s) => (
                      <button
                        type="button"
                        key={s}
                        onClick={() => toggleChip(authSkills, setAuthSkills, s)}
                        className={cn(
                          "px-2.5 py-1 rounded-md text-xs border transition",
                          authSkills.includes(s)
                            ? "bg-primary/20 text-primary border-primary/40"
                            : "bg-background text-muted-foreground border-border"
                        )}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {authError && <p className="md:col-span-2 text-xs text-red-400">{authError}</p>}
              <div className="md:col-span-2 flex flex-wrap items-center justify-between gap-2">
                <Button type="submit" size="sm">
                  {authMode === "register" ? "Create Account & Sign In" : "Sign In"}
                </Button>
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <span>Quick test users (pw: demo1234):</span>
                  {["aarav@ascend.local", "alice@ascend.local", "rohan@ascend.local", "meera@ascend.local"].map((em) => (
                    <button
                      type="button"
                      key={em}
                      onClick={() => quickLoginDemo(em)}
                      className="underline hover:text-foreground"
                    >
                      {em.split("@")[0]}
                    </button>
                  ))}
                </div>
              </div>
            </form>
          </div>
        )}

        {/* Navigation tabs */}
        <div className="flex flex-wrap gap-1.5">
          {TABS.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={cn(
                "flex items-center gap-1.5 rounded-lg px-3.5 py-2 text-sm font-medium transition-colors border",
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

        {toast && (
          <div className="rounded-xl border border-primary/30 bg-primary/10 px-4 py-2.5 text-sm text-foreground">
            {toast}
          </div>
        )}

        {/* ========================= EVENTS TAB ========================= */}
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
                  className="w-36 accent-primary"
                />
                <label className="flex items-center gap-2 text-sm text-muted-foreground">
                  <input type="checkbox" checked={includeOnline} onChange={(e) => setIncludeOnline(e.target.checked)} />
                  Include online
                </label>
              </div>
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted-foreground hidden sm:inline">{cacheInfo}</span>
                <Button variant="outline" size="sm" onClick={handleRetrain}>
                  Retrain Weights
                </Button>
                <Button size="sm" onClick={() => setShowCreateEvent((v) => !v)} className="gap-1">
                  <Plus className="size-3.5" />
                  Post Event
                </Button>
              </div>
            </div>

            {showCreateEvent && (
              <form onSubmit={handleCreateEvent} className="rounded-2xl border border-primary/30 bg-card p-4 grid gap-3 md:grid-cols-2">
                <input
                  required
                  value={newEvTitle}
                  onChange={(e) => setNewEvTitle(e.target.value)}
                  placeholder="Event title (e.g. Weekend Rust & AI Hackathon)"
                  className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
                />
                <div className="flex gap-2">
                  <select
                    value={newEvKind}
                    onChange={(e) => setNewEvKind(e.target.value as "hackathon" | "meetup" | "workshop")}
                    className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  >
                    <option value="hackathon">Hackathon</option>
                    <option value="meetup">Meetup</option>
                    <option value="workshop">Workshop</option>
                  </select>
                  <input
                    value={newEvVenue}
                    onChange={(e) => setNewEvVenue(e.target.value)}
                    placeholder="Venue"
                    className="flex-1 rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  />
                </div>
                <textarea
                  rows={2}
                  value={newEvDesc}
                  onChange={(e) => setNewEvDesc(e.target.value)}
                  placeholder="Description & skills (e.g. Build with Python, React, FastAPI, Docker, PyTorch...)"
                  className="md:col-span-2 rounded-lg border border-border bg-background px-3 py-2 text-sm"
                />
                <div className="md:col-span-2 flex items-center justify-between">
                  <label className="flex items-center gap-2 text-xs text-muted-foreground">
                    <input type="checkbox" checked={newEvOnline} onChange={(e) => setNewEvOnline(e.target.checked)} />
                    Online event
                  </label>
                  <Button type="submit" size="sm">Publish Event</Button>
                </div>
              </form>
            )}

            <div className="grid gap-3">
              {events.map((ev) => (
                <div key={ev.id} className="rounded-2xl border border-border bg-card/80 p-5 space-y-3">
                  <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
                    <div className="space-y-1.5">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="text-xs uppercase tracking-wider px-2 py-0.5 rounded bg-primary/15 text-primary font-medium">
                          {ev.kind}
                        </span>
                        <span className="text-xs px-2 py-0.5 rounded bg-muted text-muted-foreground">
                          match {(ev.score * 100).toFixed(0)}%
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
                      <div className="flex gap-2">
                        <Button size="sm" variant="outline" onClick={() => toggleAttendees(ev.id)}>
                          Attendees
                        </Button>
                        <Button
                          size="sm"
                          variant={ev.attending ? "outline" : "default"}
                          onClick={() => handleRsvp(ev.id)}
                        >
                          {ev.attending ? "Attending ✓" : "RSVP"}
                        </Button>
                      </div>
                    </div>
                  </div>

                  {/* Event-scoped attendees drawer */}
                  {expandedAttendeesEvent === ev.id && (
                    <div className="border-t border-border pt-3 space-y-2">
                      <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                        Co-Attendees (visible only because you RSVP&apos;d)
                      </p>
                      {attendees.length === 0 ? (
                        <p className="text-xs text-muted-foreground">No other visible attendees yet.</p>
                      ) : (
                        <div className="grid gap-2 md:grid-cols-2">
                          {attendees.map((a) => (
                            <div key={a.user_id} className="rounded-xl border border-border bg-background/60 p-3 flex items-center justify-between gap-2">
                              <div>
                                <p className="text-sm font-medium text-foreground">{a.username}</p>
                                <p className="text-xs text-muted-foreground">
                                  {a.college || "Student"} · {a.skills.slice(0, 4).join(", ")}
                                </p>
                              </div>
                              <div className="flex gap-1">
                                <Button size="sm" variant="outline" onClick={() => handleSendDmRequest(a.user_id, a.username)}>
                                  DM Req
                                </Button>
                                <Button size="sm" variant="ghost" onClick={() => handleBlockUser(a.user_id, a.username)} title="Block user">
                                  <Ban className="size-3.5 text-red-400" />
                                </Button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              ))}
            </div>
          </section>
        )}

        {/* ========================= TEAMS & MATCHING TAB ========================= */}
        {tab === "teams" && (
          <section className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-card/80 p-4">
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted-foreground">Event:</span>
                <select
                  value={selectedEventId}
                  onChange={(e) => setSelectedEventId(e.target.value)}
                  className="rounded-lg border border-border bg-background px-3 py-1.5 text-sm"
                >
                  {events.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.title} {e.attending ? "(RSVP'd)" : ""}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" onClick={handleAutoForm} className="gap-1.5">
                  <Sparkles className="size-3.5" />
                  Auto-Form Teams
                </Button>
                <Button size="sm" onClick={() => setShowCreateTeam((v) => !v)} className="gap-1">
                  <Plus className="size-3.5" />
                  Create Team
                </Button>
              </div>
            </div>

            {autoFormResult && (
              <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-300">
                {autoFormResult}
              </div>
            )}

            {showCreateTeam && (
              <form onSubmit={handleCreateTeam} className="rounded-2xl border border-primary/30 bg-card p-4 space-y-3">
                <div className="grid gap-3 md:grid-cols-2">
                  <input
                    required
                    value={newTeamName}
                    onChange={(e) => setNewTeamName(e.target.value)}
                    placeholder="Team name (e.g. HyperGraph)"
                    className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  />
                  <input
                    type="number"
                    min={2}
                    max={8}
                    value={newTeamCap}
                    onChange={(e) => setNewTeamCap(Number(e.target.value))}
                    className="rounded-lg border border-border bg-background px-3 py-2 text-sm"
                  />
                </div>
                <div className="space-y-1">
                  <p className="text-xs text-muted-foreground">Skills your team needs:</p>
                  <div className="flex flex-wrap gap-1.5">
                    {QUICK_SKILLS.map((s) => (
                      <button
                        type="button"
                        key={s}
                        onClick={() => toggleChip(newTeamSkills, setNewTeamSkills, s)}
                        className={cn(
                          "px-2.5 py-1 rounded-md text-xs border",
                          newTeamSkills.includes(s)
                            ? "bg-primary/20 text-primary border-primary/40"
                            : "bg-background text-muted-foreground border-border"
                        )}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
                <Button type="submit" size="sm">Create Team</Button>
              </form>
            )}

            <div className="grid gap-4">
              {teams.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No teams yet for this event (make sure you RSVP&apos;d first). Create one above!
                </p>
              ) : (
                teams.map((t) => {
                  const isMember = Boolean(me && t.members.some((m) => m.id === me.id));
                  const isOwner = Boolean(me && t.owner_id === me.id);
                  const pendingReqs = (joinReqsByTeam[t.id] || []).filter((r) => r.status === "pending");
                  return (
                    <div key={t.id} className="rounded-2xl border border-border bg-card/80 p-5 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                          <h2 className="text-base font-semibold text-foreground">{t.name}</h2>
                          <p className="text-xs text-muted-foreground">
                            {t.member_count}/{t.capacity} slots · Members: {t.members.map((m) => m.username).join(", ")}
                          </p>
                        </div>
                        <div className="flex gap-2">
                          {isMember ? (
                            <>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => {
                                  setActiveConvId(t.conversation_id);
                                  setTab("chat");
                                }}
                              >
                                Team Chat
                              </Button>
                              <Button size="sm" variant="outline" onClick={() => handleWorkMarker(t)} className="gap-1">
                                <Star className="size-3.5 text-amber-400" />
                                Mark Done &amp; Rate 5★
                              </Button>
                            </>
                          ) : (
                            <Button
                              size="sm"
                              disabled={t.member_count >= t.capacity}
                              onClick={() => handleRequestJoin(t.id)}
                            >
                              {t.member_count >= t.capacity ? "Team Full" : "Request to Join"}
                            </Button>
                          )}
                        </div>
                      </div>

                      {isOwner && pendingReqs.length > 0 && (
                        <div className="border-t border-border pt-3 space-y-2">
                          <p className="text-xs font-semibold uppercase tracking-wider text-primary">
                            Incoming Join Requests ({pendingReqs.length})
                          </p>
                          {pendingReqs.map((rq) => (
                            <div key={rq.id} className="rounded-xl border border-primary/30 bg-primary/5 p-3 flex items-center justify-between gap-3">
                              <div>
                                <p className="text-sm font-medium text-foreground">
                                  {rq.username} <span className="text-xs text-muted-foreground">({rq.skills.slice(0, 4).join(", ")})</span>
                                </p>
                                <p className="text-xs text-muted-foreground">{rq.message}</p>
                              </div>
                              <div className="flex gap-1.5">
                                <Button size="sm" onClick={() => handleRespondJoin(rq.id, true)} className="gap-1">
                                  <Check className="size-3.5" /> Accept
                                </Button>
                                <Button size="sm" variant="outline" onClick={() => handleRespondJoin(rq.id, false)}>
                                  <X className="size-3.5" />
                                </Button>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>

            {suggestions.length > 0 && (
              <div className="space-y-3">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                  Graph + Vector Teammate Suggestions (Marginal Gain)
                </h3>
                {suggestions.map((s) => (
                  <div key={s.user_id} className="rounded-2xl border border-border bg-card/80 p-4 flex items-center justify-between gap-4">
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
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-mono text-foreground">{(s.score * 100).toFixed(0)}%</span>
                      <Button size="sm" variant="outline" onClick={() => handleSendDmRequest(s.user_id, s.username)}>
                        DM Req
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {/* ========================= MESSAGES / LIVE CHAT TAB ========================= */}
        {tab === "chat" && (() => {
          const incomingReqs = conversations.filter((c) => c.is_incoming_request);
          const primaryConvs = conversations.filter((c) => !c.is_incoming_request && c.status !== "declined");
          const visibleConvs = chatFilter === "requests" ? incomingReqs : primaryConvs;
          return (
          <section className="space-y-4">
            {/* Search by @username / Name and send a Message Request */}
            <div className="rounded-2xl border border-border bg-card/80 p-4 space-y-3">
              <div className="flex flex-col md:flex-row gap-2">
                <div className="relative flex-1">
                  <Search className="size-4 text-muted-foreground absolute left-3 top-1/2 -translate-y-1/2" />
                  <input
                    value={userSearchQ}
                    onChange={(e) => setUserSearchQ(e.target.value)}
                    placeholder="Search real users by @username (e.g. @ananya), name, or skill..."
                    className="w-full rounded-lg border border-border bg-background pl-9 pr-3 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                  />
                </div>
                <input
                  value={dmIntro}
                  onChange={(e) => setDmIntro(e.target.value)}
                  placeholder="Optional intro message..."
                  className="md:w-64 rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                />
                <label className="flex items-center gap-1.5 text-xs text-muted-foreground whitespace-nowrap px-1">
                  <input
                    type="checkbox"
                    checked={realUsersOnly}
                    onChange={(e) => setRealUsersOnly(e.target.checked)}
                  />
                  Real users only
                </label>
              </div>
              {userSearchResults.length === 0 ? (
                <p className="text-xs text-muted-foreground">
                  {realUsersOnly
                    ? "No other registered real users found yet — share your app link so a friend can create their @username!"
                    : "No matching users found."}
                </p>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {userSearchResults.slice(0, 6).map((u) => (
                    <div
                      key={u.user_id}
                      className="rounded-xl border border-border bg-background/60 p-3 flex items-center justify-between gap-2"
                    >
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-foreground truncate">{u.username}</p>
                        <p className="text-[11px] font-mono text-primary truncate">
                          @{u.handle} <span className="text-muted-foreground font-sans">{u.college ? `· ${u.college}` : ""}</span>
                        </p>
                        {u.skills.length > 0 && (
                          <p className="text-[11px] text-muted-foreground truncate">
                            {u.skills.slice(0, 3).join(", ")}
                          </p>
                        )}
                      </div>
                      {u.dm_id && u.dm_status === "active" ? (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setActiveConvId(u.dm_id!);
                            setChatFilter("primary");
                          }}
                        >
                          Chat
                        </Button>
                      ) : u.dm_id && u.dm_status === "pending" ? (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => setActiveConvId(u.dm_id!)}
                        >
                          Pending
                        </Button>
                      ) : (
                        <Button
                          size="sm"
                          onClick={() => handleSendDmRequest(u.user_id, u.username, dmIntro)}
                        >
                          Send Req
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>

          <div className="grid gap-4 md:grid-cols-3">
            {/* Sidebar: Instagram/WhatsApp-style Primary Chats vs Message Requests */}
            <div className="rounded-2xl border border-border bg-card/80 p-3 space-y-2.5 max-h-[540px] overflow-y-auto">
              <div className="grid grid-cols-2 gap-1 rounded-xl bg-background/70 p-1 border border-border">
                <button
                  onClick={() => setChatFilter("primary")}
                  className={cn(
                    "rounded-lg py-1.5 text-xs font-medium transition",
                    chatFilter === "primary" ? "bg-primary/20 text-primary" : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  Chats ({primaryConvs.length})
                </button>
                <button
                  onClick={() => setChatFilter("requests")}
                  className={cn(
                    "rounded-lg py-1.5 text-xs font-medium transition",
                    chatFilter === "requests" ? "bg-amber-500/20 text-amber-300" : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  Requests {incomingReqs.length > 0 ? `(${incomingReqs.length})` : ""}
                </button>
              </div>

              {visibleConvs.length === 0 ? (
                <p className="text-xs text-muted-foreground px-2 py-4 text-center">
                  {chatFilter === "requests"
                    ? "No pending message requests."
                    : "No chats yet — RSVP to an event or send a DM request from Attendees."}
                </p>
              ) : (
                visibleConvs.map((c) => (
                  <div
                    key={c.id}
                    onClick={() => setActiveConvId(c.id)}
                    className={cn(
                      "cursor-pointer rounded-xl border p-3 space-y-1.5 transition",
                      activeConvId === c.id
                        ? "border-primary/40 bg-primary/10"
                        : "border-border bg-background/50 hover:bg-muted/40"
                    )}
                  >
                    <div className="flex items-center gap-2.5">
                      <div className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary/15 border border-primary/25 text-xs font-bold text-primary">
                        {c.title.replace(/^(Team|Event)\s*·\s*/, "")[0]?.toUpperCase() || "?"}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="text-sm font-medium text-foreground truncate">{c.title}</span>
                          <span className={cn(
                            "text-[10px] uppercase px-1.5 py-0.5 rounded shrink-0",
                            c.status === "pending" ? "bg-amber-500/20 text-amber-300"
                              : c.kind === "dm" ? "bg-emerald-500/15 text-emerald-300"
                              : "bg-muted text-muted-foreground"
                          )}>
                            {c.status === "pending" ? "pending" : c.kind === "dm" ? "1-on-1" : c.kind}
                          </span>
                        </div>
                        {c.last_message && <p className="text-xs text-muted-foreground truncate">{c.last_message}</p>}
                      </div>
                    </div>
                    {c.is_incoming_request && (
                      <div className="flex gap-1.5 pt-1">
                        <Button
                          size="sm"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleRespondDm(c.id, true);
                            setChatFilter("primary");
                          }}
                        >
                          Accept
                        </Button>
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleRespondDm(c.id, false);
                          }}
                        >
                          Decline
                        </Button>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>

            {/* Active live WebSocket chat pane */}
            <div className="md:col-span-2 rounded-2xl border border-border bg-card/80 p-5 flex flex-col justify-between min-h-[460px] space-y-4">
              <div className="flex items-center justify-between border-b border-border pb-3">
                <div>
                  <p className="font-semibold text-foreground">{activeConv?.title || "Select a chat"}</p>
                  {activeConv && (
                    <p className="text-xs text-muted-foreground">
                      {activeConv.kind === "dm" ? "Private 1-on-1 chat" : `Group (${activeConv.members.length}): ${activeConv.members.map((m) => m.username).join(", ")}`}
                    </p>
                  )}
                </div>
                <span className={cn("text-xs", wsConnected ? "text-emerald-400" : "text-amber-400")}>
                  {wsConnected ? "● Live WebSocket" : "○ Connecting..."}
                </span>
              </div>

              <div className="flex-1 space-y-2 max-h-80 overflow-y-auto pr-2">
                {messages.map((m) => {
                  const mine = me && m.sender_id === me.id;
                  return (
                    <div
                      key={m.id}
                      className={cn(
                        "rounded-2xl border px-3.5 py-2 text-sm max-w-[80%]",
                        mine
                          ? "ml-auto rounded-br-sm border-primary/30 bg-primary/20 text-foreground"
                          : "rounded-bl-sm border-border bg-background/80 text-foreground"
                      )}
                    >
                      {!mine && (
                        <span className="block text-[11px] font-semibold text-primary mb-0.5">
                          {m.sender_name || m.sender_id}
                        </span>
                      )}
                      <span>{m.body}</span>
                    </div>
                  );
                })}
              </div>

              {activeConv?.status === "pending" ? (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300 flex items-center justify-between gap-3">
                  <span>
                    {activeConv.is_incoming_request
                      ? "Message request — accept to unlock live 1-on-1 chat."
                      : "Message request sent — waiting for them to accept."}
                  </span>
                  {activeConv.is_incoming_request && (
                    <div className="flex gap-1.5 shrink-0">
                      <Button size="sm" onClick={() => { handleRespondDm(activeConv.id, true); setChatFilter("primary"); }}>
                        Accept
                      </Button>
                      <Button size="sm" variant="outline" onClick={() => handleRespondDm(activeConv.id, false)}>
                        Decline
                      </Button>
                    </div>
                  )}
                </div>
              ) : (
                <div className="flex gap-2">
                  <input
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && handleSendMessage()}
                    placeholder="Type a message..."
                    className="flex-1 rounded-full border border-border bg-background px-4 py-2 text-sm text-foreground focus:outline-none focus:ring-1 focus:ring-primary"
                  />
                  <Button onClick={handleSendMessage} size="sm" className="rounded-full px-4 gap-1.5">
                    <Send className="size-3.5" /> Send
                  </Button>
                </div>
              )}
            </div>
          </div>
          </section>
          );
        })()}

        {/* ========================= JD GAP MATCH TAB ========================= */}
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

        {/* ========================= PROFILE & DPDP PRIVACY TAB ========================= */}
        {tab === "privacy" && (
          <section className="space-y-5">
            {me && (
              <div className="rounded-2xl border border-border bg-card/80 p-5 space-y-4">
                <h2 className="text-base font-semibold text-foreground">Your Skills &amp; Target Role Gaps</h2>
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground">Your current skills (used for team matching &amp; JD analysis):</p>
                  <div className="flex flex-wrap gap-1.5">
                    {QUICK_SKILLS.map((s) => (
                      <button
                        type="button"
                        key={s}
                        onClick={() => toggleChip(editSkills, setEditSkills, s)}
                        className={cn(
                          "px-2.5 py-1 rounded-md text-xs border",
                          editSkills.includes(s)
                            ? "bg-primary/20 text-primary border-primary/40"
                            : "bg-background text-muted-foreground border-border"
                        )}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="space-y-2">
                  <p className="text-xs text-muted-foreground">Skills you want to learn (boosts workshops &amp; hackathons teaching them):</p>
                  <div className="flex flex-wrap gap-1.5">
                    {QUICK_SKILLS.map((s) => (
                      <button
                        type="button"
                        key={s}
                        onClick={() => toggleChip(editTargets, setEditTargets, s)}
                        className={cn(
                          "px-2.5 py-1 rounded-md text-xs border",
                          editTargets.includes(s)
                            ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                            : "bg-background text-muted-foreground border-border"
                        )}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
                <Button size="sm" onClick={saveProfile}>Save Profile &amp; Refresh Matches</Button>
              </div>
            )}

            <div className="rounded-2xl border border-border bg-card/80 p-5 space-y-4">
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
                <pre className="rounded-xl border border-border bg-background p-3 text-xs text-muted-foreground overflow-x-auto max-h-56">
                  {JSON.stringify(privacyData, null, 2)}
                </pre>
              )}
            </div>
          </section>
        )}
      </div>
    </div>
  );
}

-- 004_connect_core.sql
-- Core schema for Ascend Connect: events, attendees, teams, messaging, safety, DPDP consents,
-- transactional outbox, skill/social graphs, work markers and feedback logging.

create extension if not exists postgis;
create extension if not exists vector;

-- Extend existing profiles table (remains owner-only under RLS)
alter table public.profiles
  add column if not exists bio text not null default '',
  add column if not exists college text not null default '',
  add column if not exists skills text[] not null default '{}',
  add column if not exists past_work_skills jsonb not null default '{}'::jsonb,
  add column if not exists target_skills jsonb not null default '{}'::jsonb,
  add column if not exists goals text[] not null default '{}',
  add column if not exists experience_level text not null default 'beginner'
    check (experience_level in ('beginner','intermediate','advanced','expert')),
  add column if not exists location_opt_in boolean not null default false,
  add column if not exists coarse_location geography(Point, 4326),
  add column if not exists city text,
  add column if not exists is_adult boolean not null default false,
  add column if not exists skill_embedding vector(256);

-- Events (venues are public; user locations are never stored here)
create table if not exists public.events (
  id             uuid primary key default gen_random_uuid(),
  organizer_id   uuid references public.profiles(id) on delete set null,
  title          text not null check (length(title) between 3 and 180),
  description    text not null default '',
  kind           text not null check (kind in ('hackathon','meetup','workshop')),
  starts_at      timestamptz not null,
  ends_at        timestamptz not null check (ends_at > starts_at),
  is_online      boolean not null default false,
  venue_name     text not null default '',
  city           text not null default '',
  location       geography(Point, 4326),
  url            text not null default '',
  skills         jsonb not null default '{}'::jsonb,
  sources        jsonb not null default '{}'::jsonb,
  max_team_size  int not null default 4 check (max_team_size between 1 and 10),
  attendee_count int not null default 0,
  created_at     timestamptz not null default now()
);
create index if not exists events_location_gix on public.events using gist (location);
create index if not exists events_starts_at_idx on public.events (starts_at);
create index if not exists events_kind_idx on public.events (kind);

-- Event-scoped attendance
create table if not exists public.event_attendees (
  event_id         uuid references public.events(id) on delete cascade,
  user_id          uuid references public.profiles(id) on delete cascade,
  visibility       text not null default 'attendees' check (visibility in ('attendees','hidden')),
  looking_for_team boolean not null default false,
  joined_at        timestamptz not null default now(),
  primary key (event_id, user_id)
);
create index if not exists event_attendees_user_idx on public.event_attendees (user_id);

-- Teams & capacity enforcement
create table if not exists public.teams (
  id           uuid primary key default gen_random_uuid(),
  event_id     uuid not null references public.events(id) on delete cascade,
  owner_id     uuid not null references public.profiles(id) on delete cascade,
  name         text not null check (length(name) between 2 and 80),
  looking_for  text[] not null default '{}',
  requirements jsonb not null default '{}'::jsonb,
  capacity     int not null check (capacity between 2 and 10),
  member_count int not null default 0,
  created_at   timestamptz not null default now(),
  constraint teams_member_count_le_capacity check (member_count <= capacity)
);
create index if not exists teams_event_idx on public.teams (event_id);

create table if not exists public.team_members (
  team_id   uuid references public.teams(id) on delete cascade,
  user_id   uuid references public.profiles(id) on delete cascade,
  event_id  uuid not null references public.events(id) on delete cascade,
  role      text not null default 'member' check (role in ('owner','member')),
  joined_at timestamptz not null default now(),
  primary key (team_id, user_id),
  unique (event_id, user_id)
);

create table if not exists public.team_join_requests (
  id         uuid primary key default gen_random_uuid(),
  team_id    uuid not null references public.teams(id) on delete cascade,
  user_id    uuid not null references public.profiles(id) on delete cascade,
  message    text not null default '' check (length(message) <= 500),
  status     text not null default 'pending' check (status in ('pending','accepted','declined','cancelled')),
  created_at timestamptz not null default now(),
  unique (team_id, user_id)
);

-- Messaging (event chat, team chat, message-request-gated DMs)
create table if not exists public.conversations (
  id         uuid primary key default gen_random_uuid(),
  kind       text not null check (kind in ('dm','team','event')),
  event_id   uuid references public.events(id) on delete cascade,
  team_id    uuid references public.teams(id) on delete cascade,
  status     text not null default 'active' check (status in ('pending','active','declined')),
  created_by uuid references public.profiles(id) on delete set null,
  created_at timestamptz not null default now()
);

create table if not exists public.conversation_members (
  conversation_id uuid references public.conversations(id) on delete cascade,
  user_id         uuid references public.profiles(id) on delete cascade,
  last_read_at    timestamptz,
  primary key (conversation_id, user_id)
);
create index if not exists conv_members_user_idx on public.conversation_members (user_id);

create table if not exists public.messages (
  id              bigint generated always as identity primary key,
  conversation_id uuid not null references public.conversations(id) on delete cascade,
  sender_id       uuid not null references public.profiles(id) on delete cascade,
  body            text not null check (length(body) between 1 and 4000),
  client_id       uuid not null,
  created_at      timestamptz not null default now(),
  unique (sender_id, client_id)
);
create index if not exists messages_conv_cursor_idx
  on public.messages (conversation_id, id desc) include (sender_id, created_at);

-- Safety: blocks & reports
create table if not exists public.blocks (
  blocker_id uuid references public.profiles(id) on delete cascade,
  blocked_id uuid references public.profiles(id) on delete cascade,
  created_at timestamptz not null default now(),
  primary key (blocker_id, blocked_id),
  check (blocker_id <> blocked_id)
);

create table if not exists public.reports (
  id             uuid primary key default gen_random_uuid(),
  reporter_id    uuid not null references public.profiles(id) on delete cascade,
  target_user_id uuid not null references public.profiles(id) on delete cascade,
  message_id     bigint references public.messages(id) on delete set null,
  reason         text not null check (reason in ('spam','harassment','fake','inappropriate','other')),
  details        text not null default '',
  status         text not null default 'open' check (status in ('open','reviewing','actioned','dismissed')),
  created_at     timestamptz not null default now()
);

-- DPDP Act consent audit log
create table if not exists public.consents (
  id             uuid primary key default gen_random_uuid(),
  user_id        uuid not null references public.profiles(id) on delete cascade,
  purpose        text not null check (purpose in ('location','discoverable','ai_resume','email_notifications')),
  granted        boolean not null,
  notice_version text not null,
  created_at     timestamptz not null default now()
);

-- Notifications + transactional outbox
create table if not exists public.notifications (
  id         uuid primary key default gen_random_uuid(),
  user_id    uuid not null references public.profiles(id) on delete cascade,
  type       text not null,
  source_id  text not null default '',
  payload    jsonb not null default '{}'::jsonb,
  read_at    timestamptz,
  created_at timestamptz not null default now(),
  unique (user_id, type, source_id)
);

create table if not exists public.outbox (
  id            bigint generated always as identity primary key,
  topic         text not null,
  payload       jsonb not null,
  created_at    timestamptz not null default now(),
  dispatched_at timestamptz
);
create index if not exists outbox_pending_idx on public.outbox (id) where dispatched_at is null;

-- Graph & feedback tables (who worked with whom + weight learning)
create table if not exists public.social_edges (
  u          uuid references public.profiles(id) on delete cascade,
  v          uuid references public.profiles(id) on delete cascade,
  weight     real not null,
  updated_at timestamptz not null default now(),
  primary key (u, v),
  check (u < v)
);

create table if not exists public.work_markers (
  id          uuid primary key default gen_random_uuid(),
  event_id    uuid references public.events(id) on delete set null,
  team_id     uuid references public.teams(id) on delete set null,
  members     uuid[] not null,
  skills_used jsonb not null default '{}'::jsonb,
  completed   boolean not null default true,
  created_at  timestamptz not null default now()
);

create table if not exists public.teammate_ratings (
  event_id   uuid not null references public.events(id) on delete cascade,
  rater_id   uuid not null references public.profiles(id) on delete cascade,
  ratee_id   uuid not null references public.profiles(id) on delete cascade,
  score      smallint not null check (score between 1 and 5),
  created_at timestamptz not null default now(),
  primary key (event_id, rater_id, ratee_id),
  check (rater_id <> ratee_id)
);

create table if not exists public.match_events (
  id         bigint generated always as identity primary key,
  session_id text not null,
  user_id    uuid references public.profiles(id) on delete cascade,
  kind       text not null check (kind in ('team','event')),
  item_id    text not null,
  features   jsonb not null,
  score      real not null,
  outcome    text not null default 'shown',
  created_at timestamptz not null default now()
);
create index if not exists match_events_session_idx on public.match_events (session_id);

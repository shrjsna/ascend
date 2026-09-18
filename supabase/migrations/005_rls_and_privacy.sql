-- 005_rls_and_privacy.sql
-- Privacy-first Row-Level Security across all Ascend Connect tables.

create or replace function public.is_attending(e uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from event_attendees where event_id = e and user_id = auth.uid());
$$;

create or replace function public.is_blocked_between(a uuid, b uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from blocks
    where (blocker_id = a and blocked_id = b) or (blocker_id = b and blocked_id = a)
  );
$$;

create or replace function public.is_member(c uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from conversation_members where conversation_id = c and user_id = auth.uid());
$$;

-- events
alter table public.events enable row level security;
drop policy if exists "events: public read" on public.events;
create policy "events: public read" on public.events for select using (true);
drop policy if exists "events: organiser write" on public.events;
create policy "events: organiser write" on public.events for all
  using (organizer_id = auth.uid()) with check (organizer_id = auth.uid());

-- event_attendees (event-scoped visibility + block filtering)
alter table public.event_attendees enable row level security;
drop policy if exists "attendees: read co-attendees" on public.event_attendees;
create policy "attendees: read co-attendees" on public.event_attendees for select using (
  user_id = auth.uid()
  or (
    is_attending(event_id)
    and visibility = 'attendees'
    and not is_blocked_between(auth.uid(), user_id)
  )
);
drop policy if exists "attendees: self manage" on public.event_attendees;
create policy "attendees: self manage" on public.event_attendees for all
  using (user_id = auth.uid()) with check (user_id = auth.uid());

-- teams & team_members & team_join_requests
alter table public.teams enable row level security;
drop policy if exists "teams: read if attending" on public.teams;
create policy "teams: read if attending" on public.teams for select
  using (is_attending(event_id) and not is_blocked_between(auth.uid(), owner_id));
drop policy if exists "teams: owner manage" on public.teams;
create policy "teams: owner manage" on public.teams for all
  using (owner_id = auth.uid()) with check (owner_id = auth.uid() and is_attending(event_id));

alter table public.team_members enable row level security;
drop policy if exists "team_members: read if attending" on public.team_members;
create policy "team_members: read if attending" on public.team_members for select
  using (is_attending(event_id) and not is_blocked_between(auth.uid(), user_id));
drop policy if exists "team_members: self leave" on public.team_members;
create policy "team_members: self leave" on public.team_members for delete
  using (user_id = auth.uid());

alter table public.team_join_requests enable row level security;
drop policy if exists "join_requests: requester or team owner" on public.team_join_requests;
create policy "join_requests: requester or team owner" on public.team_join_requests for select using (
  user_id = auth.uid()
  or exists (select 1 from teams t where t.id = team_id and t.owner_id = auth.uid())
);
drop policy if exists "join_requests: create own" on public.team_join_requests;
create policy "join_requests: create own" on public.team_join_requests for insert with check (
  user_id = auth.uid()
  and exists (
    select 1 from teams t
    where t.id = team_id and is_attending(t.event_id) and not is_blocked_between(auth.uid(), t.owner_id)
  )
);

-- conversations, conversation_members, messages
alter table public.conversations enable row level security;
drop policy if exists "conversations: members read" on public.conversations;
create policy "conversations: members read" on public.conversations for select
  using (is_member(id));

alter table public.conversation_members enable row level security;
drop policy if exists "conv_members: read own convs" on public.conversation_members;
create policy "conv_members: read own convs" on public.conversation_members for select
  using (is_member(conversation_id));

alter table public.messages enable row level security;
drop policy if exists "messages: members read" on public.messages;
create policy "messages: members read" on public.messages for select
  using (is_member(conversation_id));
drop policy if exists "messages: members write active" on public.messages;
create policy "messages: members write active" on public.messages for insert with check (
  sender_id = auth.uid()
  and is_member(conversation_id)
  and exists (select 1 from conversations c where c.id = conversation_id and c.status = 'active')
  and not exists (
    select 1 from conversation_members m
    where m.conversation_id = messages.conversation_id
      and is_blocked_between(auth.uid(), m.user_id)
  )
);

-- blocks, reports, consents, notifications
alter table public.blocks enable row level security;
drop policy if exists "blocks: own" on public.blocks;
create policy "blocks: own" on public.blocks for all
  using (blocker_id = auth.uid()) with check (blocker_id = auth.uid());

alter table public.reports enable row level security;
drop policy if exists "reports: own" on public.reports;
create policy "reports: own" on public.reports for select using (reporter_id = auth.uid());
drop policy if exists "reports: create own" on public.reports;
create policy "reports: create own" on public.reports for insert with check (reporter_id = auth.uid());

alter table public.consents enable row level security;
drop policy if exists "consents: own" on public.consents;
create policy "consents: own" on public.consents for select using (user_id = auth.uid());
drop policy if exists "consents: insert own" on public.consents;
create policy "consents: insert own" on public.consents for insert with check (user_id = auth.uid());

alter table public.notifications enable row level security;
drop policy if exists "notifications: own" on public.notifications;
create policy "notifications: own" on public.notifications for all
  using (user_id = auth.uid()) with check (user_id = auth.uid());

-- outbox: service_role only (RLS on, no user policies)
alter table public.outbox enable row level security;

-- social_edges, work_markers, teammate_ratings, match_events
alter table public.social_edges enable row level security;
drop policy if exists "social_edges: own" on public.social_edges;
create policy "social_edges: own" on public.social_edges for select
  using (u = auth.uid() or v = auth.uid());

alter table public.work_markers enable row level security;
drop policy if exists "work_markers: participant read" on public.work_markers;
create policy "work_markers: participant read" on public.work_markers for select
  using (auth.uid() = any(members));

alter table public.teammate_ratings enable row level security;
drop policy if exists "ratings: rater manage" on public.teammate_ratings;
create policy "ratings: rater manage" on public.teammate_ratings for all
  using (rater_id = auth.uid()) with check (rater_id = auth.uid());

alter table public.match_events enable row level security;
drop policy if exists "match_events: own" on public.match_events;
create policy "match_events: own" on public.match_events for all
  using (user_id = auth.uid()) with check (user_id = auth.uid());

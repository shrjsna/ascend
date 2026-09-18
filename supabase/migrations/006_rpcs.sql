-- 006_rpcs.sql
-- Privacy-preserving RPCs, PostGIS geo search, transactional team join, DM requests & DPDP export.

-- 1. Opt-in coarse location (~5.5 km grid snap; exact GPS is never stored)
create or replace function public.set_my_location(lat double precision, lng double precision)
returns void language plpgsql security definer set search_path = public as $$
begin
  if not (select coalesce(location_opt_in, false) from profiles where id = auth.uid()) then
    raise exception 'LOCATION_CONSENT_REQUIRED';
  end if;
  update profiles
     set coarse_location = ST_SetSRID(
       ST_MakePoint(round(lng::numeric / 0.05) * 0.05, round(lat::numeric / 0.05) * 0.05),
       4326
     )::geography
   where id = auth.uid();
end $$;

-- 2. Safe event-scoped attendee projection (profiles table stays owner-only)
create or replace function public.get_event_attendees(p_event uuid)
returns table (
  user_id uuid, username text, college text, skills text[],
  goals text[], experience_level text, looking_for_team boolean
)
language sql stable security definer set search_path = public as $$
  select p.id, p.username, p.college, p.skills, p.goals, p.experience_level, a.looking_for_team
  from event_attendees a
  join profiles p on p.id = a.user_id
  where a.event_id = p_event
    and is_attending(p_event)
    and a.visibility = 'attendees'
    and a.user_id <> auth.uid()
    and not is_blocked_between(auth.uid(), a.user_id);
$$;

-- 3. PostGIS nearby events search (GiST index + KNN distance ordering)
create or replace function public.nearby_events(
  lat double precision,
  lng double precision,
  radius_km int default 25,
  kinds text[] default array['hackathon','meetup','workshop'],
  after_ts timestamptz default now()
)
returns table (
  id uuid, title text, kind text, starts_at timestamptz, ends_at timestamptz,
  venue_name text, city text, skills jsonb, distance_km numeric
)
language sql stable as $$
  with me as (select ST_SetSRID(ST_MakePoint(lng, lat), 4326)::geography as g)
  select e.id, e.title, e.kind, e.starts_at, e.ends_at, e.venue_name, e.city, e.skills,
         round((ST_Distance(e.location, me.g) / 1000.0)::numeric, 1) as distance_km
  from events e, me
  where e.location is not null
    and ST_DWithin(e.location, me.g, least(greatest(radius_km, 1), 200) * 1000)
    and e.ends_at >= after_ts
    and e.kind = any(kinds)
  order by e.location <-> me.g
  limit 100;
$$;

-- 4. Transactional team join (row-level lock prevents two users taking the last slot)
create or replace function public.accept_join_request(p_request uuid)
returns void language plpgsql security definer set search_path = public as $$
declare
  r team_join_requests;
  t teams;
begin
  select * into r from team_join_requests
   where id = p_request and status = 'pending' for update;
  if not found then
    raise exception 'REQUEST_NOT_FOUND';
  end if;

  -- Serialise concurrent joins on this team
  select * into t from teams where id = r.team_id for update;
  if t.owner_id <> auth.uid() then
    raise exception 'FORBIDDEN';
  end if;
  if t.member_count >= t.capacity then
    raise exception 'TEAM_FULL';
  end if;
  if is_blocked_between(t.owner_id, r.user_id) then
    raise exception 'REQUEST_NOT_FOUND';
  end if;

  insert into team_members (team_id, user_id, event_id, role)
  values (t.id, r.user_id, t.event_id, 'member');

  update teams set member_count = member_count + 1 where id = t.id;
  update team_join_requests set status = 'accepted' where id = r.id;

  -- Auto-cancel requester's other pending requests for this event
  update team_join_requests set status = 'cancelled'
   where user_id = r.user_id
     and status = 'pending'
     and id <> r.id
     and team_id in (select id from teams where event_id = t.event_id);

  -- Add to team conversation if one exists
  insert into conversation_members (conversation_id, user_id)
  select c.id, r.user_id from conversations c where c.team_id = t.id and c.kind = 'team'
  on conflict do nothing;

  insert into outbox (topic, payload)
  values ('team.joined', jsonb_build_object(
    'team_id', t.id, 'event_id', t.event_id, 'user_id', r.user_id, 'team_name', t.name
  ));
exception
  when unique_violation then
    raise exception 'ALREADY_IN_A_TEAM_FOR_EVENT';
end $$;

-- 5. Message request before DM (must share an event and not be blocked)
create or replace function public.request_dm(p_target uuid, p_intro text)
returns uuid language plpgsql security definer set search_path = public as $$
declare
  cid uuid;
begin
  if p_target = auth.uid() then raise exception 'INVALID_TARGET'; end if;
  if is_blocked_between(auth.uid(), p_target) then raise exception 'FORBIDDEN'; end if;
  if not exists (
    select 1 from event_attendees a
    join event_attendees b on a.event_id = b.event_id
    where a.user_id = auth.uid() and b.user_id = p_target and b.visibility = 'attendees'
  ) then
    raise exception 'NO_SHARED_EVENT';
  end if;

  insert into conversations (kind, status, created_by)
  values ('dm', 'pending', auth.uid()) returning id into cid;

  insert into conversation_members (conversation_id, user_id)
  values (cid, auth.uid()), (cid, p_target);

  insert into messages (conversation_id, sender_id, body, client_id)
  values (cid, auth.uid(), left(p_intro, 500), gen_random_uuid());

  insert into outbox (topic, payload)
  values ('dm.requested', jsonb_build_object('conversation_id', cid, 'from', auth.uid(), 'to', p_target));

  return cid;
end $$;

create or replace function public.respond_dm_request(p_conv uuid, p_accept boolean)
returns void language plpgsql security definer set search_path = public as $$
declare c conversations;
begin
  select * into c from conversations where id = p_conv and kind = 'dm' and status = 'pending' for update;
  if not found then raise exception 'NOT_FOUND'; end if;
  if not is_member(p_conv) or c.created_by = auth.uid() then raise exception 'FORBIDDEN'; end if;

  update conversations set status = case when p_accept then 'active' else 'declined' end where id = p_conv;
  if p_accept then
    insert into outbox (topic, payload)
    values ('dm.accepted', jsonb_build_object('conversation_id', p_conv, 'by', auth.uid(), 'to', c.created_by));
  end if;
end $$;

-- 6. Block user (cascades pending requests + emits realtime revoke)
create or replace function public.block_user(p_target uuid)
returns void language plpgsql security definer set search_path = public as $$
begin
  insert into blocks (blocker_id, blocked_id) values (auth.uid(), p_target) on conflict do nothing;
  update team_join_requests set status = 'cancelled'
   where status = 'pending'
     and ((user_id = p_target and team_id in (select id from teams where owner_id = auth.uid()))
       or (user_id = auth.uid() and team_id in (select id from teams where owner_id = p_target)));
  insert into outbox (topic, payload)
  values ('user.blocked', jsonb_build_object('blocker', auth.uid(), 'blocked', p_target));
end $$;

-- 7. DPDP right of access: export all user data as JSON
create or replace function public.export_my_data()
returns jsonb language sql stable security definer set search_path = public as $$
  select jsonb_build_object(
    'profile', (select to_jsonb(p) from profiles p where p.id = auth.uid()),
    'consents', coalesce((select jsonb_agg(c) from consents c where c.user_id = auth.uid()), '[]'::jsonb),
    'attendances', coalesce((select jsonb_agg(a) from event_attendees a where a.user_id = auth.uid()), '[]'::jsonb),
    'teams', coalesce((select jsonb_agg(tm) from team_members tm where tm.user_id = auth.uid()), '[]'::jsonb),
    'notifications', coalesce((select jsonb_agg(n) from notifications n where n.user_id = auth.uid()), '[]'::jsonb)
  );
$$;

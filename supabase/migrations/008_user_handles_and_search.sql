-- 008_user_handles_and_search.sql
-- Unique @username handles on profiles, safe user search RPC, and @username DM requests.

alter table public.profiles
  add column if not exists handle text;

create unique index if not exists profiles_handle_uidx
  on public.profiles (lower(handle)) where handle is not null;

-- Safe user discovery by @handle, username, college, or skill (never exposes email or exact location)
create or replace function public.search_users(p_query text default '', p_limit int default 20)
returns table (
  user_id uuid,
  handle text,
  username text,
  college text,
  skills text[],
  dm_id uuid,
  dm_status text
)
language sql stable security definer set search_path = public as $$
  with q as (select ltrim(lower(trim(coalesce(p_query, ''))), '@') as term)
  select
    p.id as user_id,
    coalesce(p.handle, p.username) as handle,
    p.username,
    p.college,
    p.skills,
    (
      select c.id from conversations c
      join conversation_members m1 on m1.conversation_id = c.id and m1.user_id = auth.uid()
      join conversation_members m2 on m2.conversation_id = c.id and m2.user_id = p.id
      where c.kind = 'dm' and c.status <> 'declined'
      limit 1
    ) as dm_id,
    (
      select c.status from conversations c
      join conversation_members m1 on m1.conversation_id = c.id and m1.user_id = auth.uid()
      join conversation_members m2 on m2.conversation_id = c.id and m2.user_id = p.id
      where c.kind = 'dm' and c.status <> 'declined'
      limit 1
    ) as dm_status
  from profiles p, q
  where p.id <> auth.uid()
    and not is_blocked_between(auth.uid(), p.id)
    and (
      q.term = ''
      or lower(coalesce(p.handle, '')) like '%' || q.term || '%'
      or lower(p.username) like '%' || q.term || '%'
      or lower(p.college) like '%' || q.term || '%'
      or exists (select 1 from unnest(p.skills) s where lower(s) like '%' || q.term || '%')
    )
  order by (lower(coalesce(p.handle, '')) = q.term) desc, p.username asc
  limit least(greatest(p_limit, 1), 50);
$$;

-- Allow message requests to any non-blocked user (deduplicates existing 1-on-1 DM thread)
create or replace function public.request_dm(p_target uuid, p_intro text)
returns uuid language plpgsql security definer set search_path = public as $$
declare
  cid uuid;
begin
  if p_target = auth.uid() then raise exception 'INVALID_TARGET'; end if;
  if is_blocked_between(auth.uid(), p_target) then raise exception 'FORBIDDEN'; end if;

  -- Reuse existing 1-on-1 DM thread if one already exists
  select c.id into cid
  from conversations c
  join conversation_members m1 on m1.conversation_id = c.id and m1.user_id = auth.uid()
  join conversation_members m2 on m2.conversation_id = c.id and m2.user_id = p_target
  where c.kind = 'dm' and c.status <> 'declined'
  limit 1;

  if cid is not null then
    return cid;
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

-- 007_outbox_notify.sql
-- Wake up the notification relay immediately via Postgres LISTEN/NOTIFY.

create or replace function public.notify_outbox()
returns trigger language plpgsql as $$
begin
  perform pg_notify('outbox', new.id::text);
  return new;
end $$;

drop trigger if exists outbox_after_insert on public.outbox;
create trigger outbox_after_insert
  after insert on public.outbox
  for each row execute procedure public.notify_outbox();

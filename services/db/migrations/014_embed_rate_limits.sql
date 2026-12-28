-- Postgres-backed token buckets for /v1/embed session rate limiting (stateless Lambdas).

create table if not exists embed_rate_limit_buckets (
  bucket_key text primary key,
  tokens double precision not null,
  updated_at timestamptz not null default now()
);

create or replace function check_embed_rate_limit(
  p_key text,
  p_rate_per_minute double precision,
  p_burst double precision
) returns boolean
language plpgsql
security definer
set search_path = public
as $$
declare
  v_capacity double precision;
  v_refill_per_sec double precision;
  v_tokens double precision;
  v_updated_at timestamptz;
  v_now timestamptz := now();
begin
  v_capacity := greatest(coalesce(p_burst, p_rate_per_minute), 1.0);
  v_refill_per_sec := p_rate_per_minute / 60.0;

  insert into embed_rate_limit_buckets (bucket_key, tokens, updated_at)
  values (p_key, v_capacity, v_now)
  on conflict (bucket_key) do nothing;

  select b.tokens, b.updated_at
    into v_tokens, v_updated_at
  from embed_rate_limit_buckets b
  where b.bucket_key = p_key
  for update;

  v_tokens := least(
    v_capacity,
    v_tokens + extract(epoch from (v_now - v_updated_at)) * v_refill_per_sec
  );

  if v_tokens < 1.0 then
    update embed_rate_limit_buckets
    set tokens = v_tokens,
        updated_at = v_now
    where bucket_key = p_key;
    return false;
  end if;

  update embed_rate_limit_buckets
  set tokens = v_tokens - 1.0,
      updated_at = v_now
  where bucket_key = p_key;
  return true;
end;
$$;

grant execute on function check_embed_rate_limit(text, double precision, double precision) to app_user;
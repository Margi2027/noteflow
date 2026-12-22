import os

import redis

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

cache = redis.Redis.from_url(
    REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=2,
)


def analytics_cache_key(user_id: int, is_admin: bool) -> str:
    # Admins see every user's data on one dashboard, so they share one entry;
    # everyone else gets their own, keyed by id.
    return "analytics:admin" if is_admin else f"analytics:{user_id}"


def invalidate_analytics_cache(user_id: int) -> None:
    try:
        cache.delete(f"analytics:{user_id}")
        cache.delete("analytics:admin")
    except redis.RedisError:
        pass


def invalidate_all_analytics_cache() -> None:
    """Drop every user's cached dashboard, e.g. after a full ClickHouse resync."""
    try:
        keys = list(cache.scan_iter(match="analytics:*", count=500))
        if keys:
            cache.delete(*keys)
    except redis.RedisError:
        pass


def categories_cache_key(user_id: int) -> str:
    return f"categories:{user_id}"


def import_cache_key(job_id: str) -> str:
    return f"import:{job_id}"


def sync_import_job(job) -> None:
    """Mirror an ImportJob's progress into Redis so the status endpoint can
    be polled rapidly without hitting Postgres for every request. This is a
    transient, derived view — Postgres stays the source of truth."""
    try:
        cache.hset(
            import_cache_key(job.id),
            mapping={
                "status": job.status,
                "total": job.total,
                "processed": job.processed,
                "failed": job.failed,
            },
        )
        cache.expire(import_cache_key(job.id), 3600)
    except redis.RedisError:
        pass


def get_cached_import_job(job_id: str) -> dict | None:
    try:
        data = cache.hgetall(import_cache_key(job_id))
        return data or None
    except redis.RedisError:
        return None

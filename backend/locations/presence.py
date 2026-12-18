"""Redis-backed, connection-aware presence for GeoConnect.

PostgreSQL stores durable application data. Redis stores ephemeral socket
presence: a user is online in a room while at least one of their room sockets
is connected, and globally online while at least one room socket is connected.
"""

import redis
from django.conf import settings

_client = None
MEMBERSHIP_MAX = 60 * 60  # TTL also cleans up sockets lost without disconnect.


def _get_client():
    global _client
    if _client is None:
        _client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
    return _client


def _keys(room_id, user_id):
    return (
        f"presence:room:{room_id}:user:{user_id}:connections",
        f"presence:room:{room_id}",
        f"presence:user:{user_id}:connections",
    )


_MARK_ONLINE = """
redis.call('SADD', KEYS[1], ARGV[1])
redis.call('SADD', KEYS[2], ARGV[2])
redis.call('SADD', KEYS[3], ARGV[1])
for i = 1, 3 do redis.call('EXPIRE', KEYS[i], ARGV[3]) end
return {redis.call('SCARD', KEYS[1]), redis.call('SCARD', KEYS[3])}
"""

_MARK_OFFLINE = """
redis.call('SREM', KEYS[1], ARGV[1])
redis.call('SREM', KEYS[3], ARGV[1])
local room_count = redis.call('SCARD', KEYS[1])
local user_count = redis.call('SCARD', KEYS[3])
if room_count == 0 then
    redis.call('SREM', KEYS[2], ARGV[2])
    redis.call('DEL', KEYS[1])
end
if user_count == 0 then redis.call('DEL', KEYS[3]) end
return {room_count, user_count}
"""


def mark_online(room_id, user_id, channel_name):
    """Register one socket; return (room_socket_count, user_socket_count)."""
    try:
        room_count, user_count = _get_client().eval(
            _MARK_ONLINE,
            3,
            *_keys(room_id, user_id),
            channel_name,
            str(user_id),
            MEMBERSHIP_MAX,
        )
        return int(room_count), int(user_count)
    except Exception:
        # Presence is best-effort; the application must remain usable if Redis
        # is temporarily unavailable.
        return 1, 1


def mark_offline(room_id, user_id, channel_name):
    """Remove one socket; return remaining (room_socket_count, user_socket_count)."""
    try:
        room_count, user_count = _get_client().eval(
            _MARK_OFFLINE,
            3,
            *_keys(room_id, user_id),
            channel_name,
            str(user_id),
        )
        return int(room_count), int(user_count)
    except Exception:
        # Unknown is safer than claiming the user is offline when Redis fails.
        return None, None


def online_user_ids(room_id):
    """Return users with at least one active socket in the room."""
    key = f"presence:room:{room_id}"
    try:
        return {int(uid) for uid in _get_client().smembers(key)}
    except Exception:
        return set()

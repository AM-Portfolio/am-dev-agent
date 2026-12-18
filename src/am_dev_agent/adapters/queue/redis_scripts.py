"""Lua for the Redis spawn queue. The clock is Redis TIME, so pod clock skew cannot matter.

Keys: dev-agent:queue:waiting (ZSET session -> score), dev-agent:queue:running (ZSET
session -> expiry), dev-agent:queue:item:<session> (HASH repo, priority, enqueued_at).
"""

# Drops expired running members; leaves `now` (float seconds) in scope.
PRELUDE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
"""

# KEYS: waiting, running, item. ARGV: session, repo, priority, depth.
# Returns {1, repo, priority, enqueued_at} (existing or new) or {0} when full.
ADMIT = PRELUDE + """
if redis.call('ZSCORE', KEYS[1], ARGV[1]) then
  local h = redis.call('HMGET', KEYS[3], 'repo', 'priority', 'enqueued_at')
  return {1, h[1] or '', h[2] or '0', h[3] or '0'}
end
if redis.call('ZCARD', KEYS[1]) + redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[4]) then
  return {0}
end
local at = string.format('%.6f', now)
local score = string.format('%.6f', -tonumber(ARGV[3]) * 1e12 + now)
redis.call('ZADD', KEYS[1], score, ARGV[1])
redis.call('HSET', KEYS[3], 'repo', ARGV[2], 'priority', ARGV[3], 'enqueued_at', at)
return {1, ARGV[2], ARGV[3], at}
"""

# KEYS: waiting, running, item. ARGV: session, ttl, cap.
# Returns {1, repo, priority, enqueued_at} claimed, {0} cap reached, {-1} already taken.
CLAIM = PRELUDE + """
if redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[3]) then return {0} end
if redis.call('ZREM', KEYS[1], ARGV[1]) == 0 then return {-1} end
local h = redis.call('HMGET', KEYS[3], 'repo', 'priority', 'enqueued_at')
redis.call('DEL', KEYS[3])
redis.call('ZADD', KEYS[2], string.format('%.6f', now + tonumber(ARGV[2])), ARGV[1])
return {1, h[1] or '', h[2] or '0', h[3] or '0'}
"""

# KEYS: waiting, running, item. ARGV: session, ttl. A running session is not waiting.
MARK_RUNNING = PRELUDE + """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('DEL', KEYS[3])
redis.call('ZADD', KEYS[2], string.format('%.6f', now + tonumber(ARGV[2])), ARGV[1])
return 1
"""

# KEYS: waiting, running, item. ARGV: session. Leaves the queue wherever the session is.
DONE = """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('ZREM', KEYS[2], ARGV[1])
redis.call('DEL', KEYS[3])
return 1
"""

# KEYS: waiting, running. ARGV: session, ttl. 1 when held and extended, else 0.
RENEW = PRELUDE + """
if not redis.call('ZSCORE', KEYS[2], ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[2], string.format('%.6f', now + tonumber(ARGV[2])), ARGV[1])
return 1
"""

# KEYS: waiting, running. ARGV: session. 1 when waiting or holding a live running slot.
# Read-only (no prelude): an expired running member counts as absent but is not removed.
CONTAINS = """
if redis.call('ZSCORE', KEYS[1], ARGV[1]) then return 1 end
local exp = redis.call('ZSCORE', KEYS[2], ARGV[1])
if not exp then return 0 end
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
if tonumber(exp) > now then return 1 end
return 0
"""

# KEYS: waiting, running. Returns {waiting, live running}.
COUNTS = PRELUDE + """
return {redis.call('ZCARD', KEYS[1]), redis.call('ZCARD', KEYS[2])}
"""

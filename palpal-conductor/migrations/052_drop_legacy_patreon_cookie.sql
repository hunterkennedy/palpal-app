-- Migration 052: migration 013 inserted a 'patreon_session_cookie' settings
-- row, but migration 034 deleted the misspelled key 'patreon_cookies' instead.
-- Session cookies must never be stored by conductor; remove any legacy value.
DELETE FROM settings
WHERE key IN ('patreon_session_cookie', 'patreon_cookies', 'youtube_cookies');

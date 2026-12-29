-- Restore DB-backed What's New entries (now displayed on the About page).
-- 050 dropped the original table; recreate it with the admin-live notify
-- trigger and seed the entries that existed before the drop.
CREATE TABLE IF NOT EXISTS whats_new (
    id        SERIAL PRIMARY KEY,
    content   TEXT        NOT NULL,
    posted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

DROP TRIGGER IF EXISTS trg_admin_notify_whats_new ON whats_new;
CREATE TRIGGER trg_admin_notify_whats_new
    AFTER INSERT OR UPDATE OR DELETE ON whats_new
    FOR EACH STATEMENT EXECUTE FUNCTION notify_admin_change();

INSERT INTO whats_new (content, posted_at)
SELECT seed.content, seed.posted_at
FROM (VALUES
    ('Added Those Good Old Fashioned Values. Episodes should begin in soon.',
     '2026-10-30 21:58:55.761239+00'::timestamptz),
    ('Added some analytics to the search and logging so I can see what needs improvement. I do not capture any PII, but please see the <a href="https://palpal.app/pp">Privacy Policy</a> for more info.',
     '2026-10-30 20:02:31.619248+00'::timestamptz),
    ('Added Pendejo Time',
     '2026-07-21 23:54:01.128609+00'::timestamptz),
    (E'Site has not been updated in a while - sorry! Got the auto updating working again.<br>\nPods should begin flowing again. Going to add some new pods once I confirm it''s working.',
     '2026-07-21 20:43:57.37268+00'::timestamptz),
    (E'Updated Node version <br>\nFixed some random crashes <br>',
     '2026-04-06 19:35:45.319529+00'::timestamptz),
    (E'V3.0 is here! <br>\n- app has been redesigned for hands-off automatic transcription <br>\n- palpal is now open source (see About page) <br>\n- more pods have been added with more on the way <br>',
     '2026-03-26 15:38:06.449918+00'::timestamptz)
) AS seed(content, posted_at)
WHERE NOT EXISTS (SELECT 1 FROM whats_new);

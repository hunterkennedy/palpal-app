-- What's New is now folded into the About page as static content; drop the
-- dedicated table and its admin-live notify trigger.
DROP TRIGGER IF EXISTS trg_admin_notify_whats_new ON whats_new;
DROP TABLE IF EXISTS whats_new;

-- Remove historical feature-usage counters for retired features (notes,
-- watchlist) and the standalone What's New page. Other analytics remain.
DELETE FROM analytics_feature_daily
WHERE feature IN ('notes', 'watchlist')
   OR (feature = 'page' AND action = 'whats-new');

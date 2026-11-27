-- ADR 0028 step 3: forecast copies the forecaster posts to the API (POST /api/inbox?kind=forecasts) instead of
-- committing them to git. Each post is kept as sent, never changed; the feed applies the newest one at a scanner
-- cycle boundary, outside the trading windows, under the same rules as a copy read from the data branch.

CREATE TABLE forecast_posts (
    id          INTEGER PRIMARY KEY,
    posted_at   TEXT NOT NULL,
    review_at   TEXT NOT NULL,                                -- last_review.at, ISO
    blob        TEXT NOT NULL CHECK (length(blob) = 40),      -- git's blob id of forecasts, as on the data branch
    forecasts   TEXT NOT NULL CHECK (json_valid(forecasts) AND json_type(forecasts) = 'array'),
    last_review TEXT NOT NULL CHECK (json_valid(last_review) AND json_type(last_review) = 'object')
) STRICT;

CREATE TRIGGER forecast_posts_no_update BEFORE UPDATE ON forecast_posts
BEGIN SELECT RAISE(ABORT, 'forecast posts are append-only'); END;
CREATE TRIGGER forecast_posts_no_delete BEFORE DELETE ON forecast_posts
BEGIN SELECT RAISE(ABORT, 'forecast posts are append-only'); END;

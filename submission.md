# Codebase Map

## Main Files

| File | Role |
|---|---|
| `app.py` | App factory — initializes Flask, SQLAlchemy, and registers blueprints |
| `models.py` | All database models and association tables |
| `routes/` | Four blueprints (`songs`, `playlists`, `users`, `feed`) — parse requests, call services, return JSON |
| `services/` | All business logic — one file per domain area |
| `seed_data.py` | Populates the DB with test users, songs, playlists, and events |

## Models (`models.py`)

- **User** — username, email, streak count, last listened timestamp
- **Song** — title, artist, genre, plus `shared_by` (FK to User)
- **Tag** — a label like "hip-hop"; linked to songs via the `song_tags` join table
- **ListeningEvent** — one row per play, with a timestamp; drives both streaks and the feed
- **Rating** — a 1–5 score per user/song pair; unique constraint prevents double-rating
- **Playlist** — named collection with an `is_collaborative` flag
- **Notification** — an inbox message with a `type`, `body`, and `read` flag

The `playlist_entries` join table is notable: unlike simple join tables, it carries extra columns (`position`, `added_by`, `added_at`), so songs in a playlist have an explicit order, not just insertion order.

## Data Flow: User Rates a Song

1. `POST /songs/<id>/rate` → `routes/songs.py` parses `user_id` and `score`
2. Calls `notification_service.rate_song()`
3. Service writes a `Rating` row (or updates the existing one)
4. Service reads `song.shared_by` to find the original sharer, then writes a `Notification` row for them
5. Route returns the rating as JSON

## Patterns

- **Routes are thin** — every route immediately delegates to a service function; no logic lives in routes
- **Services handle side effects** — one action (rating a song) can write to multiple tables (`Rating` + `Notification`) in a single service call
- **Models self-serialize** — every model has `to_dict()`, so JSON shape is defined in one place

# Issue 1 — My listening streak keeps resetting

**How I reproduced it:**
The test suite includes `test_streak_increments_on_sunday` in `tests/test_streaks.py`. Running `pytest tests/test_streaks.py -v` showed it failing — the test listens on Saturday, then again on Sunday, and asserts the streak goes from 1 to 2. Instead the streak stayed at 1, confirming the bug without touching any service code.

**How I found the root cause:**
I opened `services/streak_service.py` and read `update_listening_streak()`, which is the only function that modifies `user.listening_streak`. The logic has three branches: same day (no change), consecutive day (increment), and anything else (reset to 1). I focused on the consecutive-day branch because the test uses Saturday → Sunday, which is exactly one day apart. That line had an extra condition that immediately stood out as suspicious.

**Root cause:**
Python's `datetime.weekday()` returns `6` for Sunday. The consecutive-day branch in `update_listening_streak()` reads:

```python
elif days_since_last == 1 and today.weekday() != 6:
    user.listening_streak += 1
```

The `and today.weekday() != 6` guard means: "only increment if today is not Sunday." So on any Sunday — even after a valid consecutive listen on Saturday — the condition evaluates to `False` and execution falls through to the `else` branch, resetting the streak to 1. Sunday was being treated the same as a skipped day.

**Fix and side-effect check:**
Removed the `today.weekday() != 6` guard, leaving only the day-gap check:

```python
elif days_since_last == 1:
    user.listening_streak += 1
```

After the fix, `pytest tests/test_streaks.py -v` shows all 5 streak tests passing, including the Sunday test and the existing tests for same-day, consecutive-day, and skipped-day behavior — confirming no regressions in the other branches.


# Issue 2 — Friends Listening Now shows people from yesterday

**How I reproduced it:**
I hit `GET /feed/<nova_id>/listening-now` after seeding the database. The response included darius, whose most recent `ListeningEvent` had a `listened_at` timestamp from over 24 hours ago. Since the feed is supposed to show only friends who listened within the last 24 hours, darius should not have appeared. I then queried all listening events for nova's friends directly and printed each timestamp alongside whether it passed the 24-hour cutoff — 4 out of 8 events were stale but still appearing in the feed.

**How I found the root cause:**
I opened `services/feed_service.py` and looked at `get_friends_listening_now()`. The filter compares `ListeningEvent.listened_at` against a `cutoff` value. I checked how `cutoff` was built and how `listened_at` was stored. `cutoff` uses `datetime.now(timezone.utc)`, which produces a timezone-aware datetime. But `ListeningEvent.listened_at` is stored in SQLite, which strips timezone information — so when SQLAlchemy reads it back, it returns a naive datetime (no timezone). Comparing a naive and an aware datetime in Python causes the comparison to behave incorrectly, allowing stale events through.

**Root cause:**
`datetime.now(timezone.utc)` returns a timezone-aware datetime (it knows it is UTC). SQLite does not store timezone information, so `ListeningEvent.listened_at` is read back by SQLAlchemy as a naive datetime. When SQLAlchemy evaluates `ListeningEvent.listened_at >= cutoff` at the database layer, SQLite receives a cutoff string that includes UTC offset info while the stored timestamps have none — the comparison silently fails to filter correctly, and events from days ago pass through as if they were recent.

**Fix and side-effect check:**
Stripped the timezone from `cutoff` so both sides of the comparison are naive, matching what SQLite stores:

```python
# Before
cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD

# After
cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - RECENT_THRESHOLD
```

After the fix, re-running the direct Python query showed that 4 stale events (from July 4–5) were correctly excluded, while the 3 recent events (from the past few hours) still appeared. The `get_activity_feed()` function in the same file intentionally has no time filter, so it was not affected by this change.


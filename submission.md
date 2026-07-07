# AI Usage

I used Claude Code as a paired debugger and explainer throughout this project, not as a code generator. Here is specifically what I used it for and where I relied on my own judgment.

**Understanding the codebase:** I asked Claude to explain the SQLAlchemy association tables (`friendships`, `song_tags`, `playlist_entries`) and the `db.relationship()` declarations on the `User` model. I hadn't seen self-referential many-to-many relationships before, and Claude traced how `primaryjoin` and `secondaryjoin` work when both foreign keys point to the same table.

**Reproducing bugs:** For bugs 1, 3, and 5, I ran the existing pytest suite and read the failure output myself. For bugs 2 and 4, there were no pre-written tests, so I asked Claude to help me run HTTP requests in the terminal. Claude corrected my PowerShell syntax (`FLASK_APP=app:create_app flask run` doesn't work on Windows — it needs `$env:FLASK_APP = "..."`) and generated the `Invoke-WebRequest` commands. For bug 3, the HTTP endpoint appeared to work (returned count=1) due to SQLAlchemy's identity map masking the issue. I asked Claude to find another way to reproduce it; it ran a raw SQL query that bypassed the ORM and showed 3 duplicate rows for "Crown Heights Anthem."

**Finding root causes:** I identified the suspicious lines myself by reading each service file. Claude helped me confirm my understanding — for example, I spotted `songs[:-1]` in `playlist_service.py` and knew it was wrong, and Claude confirmed that `[:-1]` drops the last element in Python. For bug 2, Claude explained the naive vs. timezone-aware datetime distinction in SQLite/SQLAlchemy, which I wasn't familiar with.

**Fixing bugs:** I wrote or directed each fix. Claude checked that `.distinct()` must be called before `.all()` (not after, which would crash) and verified that the notification fix in `rate_song()` matched the existing pattern in `add_to_playlist()`.

**Writing submission entries:** I drafted the submission.md like root cause explanations and asked Claude to refine the language to meet the precision standard in the rubric (naming exact functions, return values, and failure conditions).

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

# Issue 3 — The same song keeps showing up twice in search

**How I reproduced it:**
I ran a raw SQL query directly against the database to bypass the ORM layer:

```sql
SELECT song.title, tag.name
FROM song
JOIN song_tags ON song.id = song_tags.song_id
JOIN tag ON tag.id = song_tags.tag_id
```

Filtering for "Crown Heights Anthem" returned 3 rows — one per tag (`rap`, `hip-hop`, `boom bap`) — for the same song. This confirmed the underlying SQL was producing duplicates. The HTTP endpoint appeared to return count=1 because SQLAlchemy's identity map collapses duplicate ORM objects by primary key at the Python level, masking the issue at the surface.

**How I found the root cause:**
I opened `services/search_service.py` and read `search_songs()`. The query does an `outerjoin` against the `song_tags` association table — but it never calls `.distinct()`. A SQL outer join produces one result row per matching joined row, so a song with 3 tags generates 3 rows in the result set. I confirmed this by running the raw SQL and counting 3 rows for "Crown Heights Anthem".

**Root cause:**
`db.session.query(Song).outerjoin(song_tags, Song.id == song_tags.c.song_id)` joins each song against every tag it has. Without `.distinct()`, the SQL engine returns one row per `(song, tag)` pair. "Crown Heights Anthem" has 3 tags, so it appears 3 times in the raw results. The test `test_search_no_duplicates_multi_tag_song` catches this — it asserts the song appears exactly once, and it was failing before the fix.

**Fix and side-effect check:**
Added `.distinct()` to the query chain before `.all()`, so each song appears at most once regardless of how many tags it has:

```python
# Before
.all().distinct()   # wrong — .distinct() on a Python list crashes at runtime

# After
.distinct()
.all()
```

After the fix, `pytest tests/test_search.py -v` shows all 5 tests passing, including `test_search_no_duplicates_multi_tag_song`. Songs with 0 or 1 tag were also verified and remain unaffected. I also run the raw SQL again to make sure it works.

# Issue 4 — I got notified when a friend added my song to a playlist but not when they rated it

**How I reproduced it:**
I seeded the database, then had darius rate a song shared by nova via `rate_song(darius.id, song.id, 5)`. I then queried all notifications for nova and filtered for `notification_type == "song_rated"` — the result was empty. Nova had a `song_added_to_playlist` notification from the seed data, proving notifications work in general, but nothing arrived for the rating.

**How I found the root cause:**
The issue was about notifications, so I went directly to `services/notification_service.py` — the only file responsible for creating notifications. I looked for every function that performs a social action and checked whether each one notified the affected user. There were two: `add_to_playlist()` and `rate_song()`. I read them side by side and compared their structure. `add_to_playlist()` ends with a `create_notification()` call; `rate_song()` did not — it saved the `Rating` row and committed, then returned. That missing call was the moment I was confident I'd found the root cause, not just a suspicious area.

**Root cause:**
`rate_song()` in `services/notification_service.py` saves the rating to the database but never calls `create_notification()`. The function has all the information it needs — it already looks up both the `song` and the `rater` — but the step to notify `song.shared_by` was never written. `add_to_playlist()` in the same file does notify correctly, so the omission was specific to the rating path.

**Fix and side-effect check:**
Added a `create_notification()` call at the end of `rate_song()`, before `db.session.commit()`, mirroring the same guard used in `add_to_playlist()` (only notify if the rater is not the original sharer):

```python
if song.shared_by != user_id:
    create_notification(
        user_id=song.shared_by,
        notification_type="song_rated",
        body=f"{rater.username} rated your song '{song.title}' {score}/5.",
    )
```

After the fix, running the same test showed nova receiving a `song_rated` notification with the message `"darius rated your song 'Midnight Drive' 4/5."` The existing `song_added_to_playlist` notification was unaffected, and the rating itself was still saved correctly.

# Issue 5 — The last song in a playlist never shows up

**How I reproduced it:**
I ran `pytest tests/test_playlists.py -v`. Two tests failed immediately:

- `test_playlist_returns_all_songs` — asserts `len(songs) == 5`, got `4`
- `test_playlist_returns_songs_in_order` — asserts titles match `["Track 1"..."Track 5"]`, got only `["Track 1"..."Track 4"]`

Both failures pointed to the same cause: the last song was missing from the returned list regardless of playlist size or song order.

**How I found the root cause:**
I opened `services/playlist_service.py` and read `get_playlist_songs()`. The function queries songs ordered by `playlist_entries.position` and then builds the return value. The final line immediately stood out:

```python
return [song.to_dict() for song in songs[:-1]]
```

`songs` is a Python list, and `[:-1]` is a slice that means "everything except the last element." For a 5-song playlist this returns 4 songs, for a 3-song playlist it returns 2, and for a 1-song playlist it returns an empty list.

**Root cause:**
`songs[:-1]` in `get_playlist_songs()` unconditionally drops the last element of the result list before returning. The SQL query correctly fetches all songs in order — the truncation happens entirely in Python on the last line of the function. This would affect every playlist regardless of size.

**Fix and side-effect check:**
Removed the `[:-1]` slice so the full list is returned:

```python
# Before
return [song.to_dict() for song in songs[:-1]]

# After
return [song.to_dict() for song in songs]
```

After the fix, `pytest tests/test_playlists.py -v` shows all 3 tests passing, including `test_empty_playlist_returns_empty_list` which was already passing — confirming that an empty list `[:]` and `[]` behave the same and nothing broke for the edge case.

# Regression Tests

Regression tests for bugs 1, 3, and 5 are in `tests/test_regressions.py`. Each test is named after the bug it guards against and includes a comment describing what the original broken behavior was.

| Test | Bug guarded |
|---|---|
| `test_regression_streak_full_week_through_sunday` | Bug 1 — streak resets on Sunday mid-week |
| `test_regression_streak_sunday_to_monday_continues` | Bug 1 — streak broken across Sun→Mon boundary |
| `test_regression_search_song_with_many_tags_appears_once` | Bug 3 — song with 5 tags appears 5× instead of once |
| `test_regression_search_result_count_matches_unique_songs` | Bug 3 — total count inflated by tag count |
| `test_regression_single_song_playlist_returns_that_song` | Bug 5 — `songs[:-1]` on 1-element list returns `[]` |
| `test_regression_last_song_is_included` | Bug 5 — last song always dropped from any playlist |

Run with: `pytest tests/test_regressions.py -v`

# Commit Log
![alt text](image.png)
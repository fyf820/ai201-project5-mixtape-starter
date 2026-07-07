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


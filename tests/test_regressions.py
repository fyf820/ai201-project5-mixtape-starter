"""
tests/test_regressions.py — Mixtape

Regression tests for bugs fixed in this project.
Each test is named after the bug it guards against and includes a comment
explaining what the original broken behavior was.
"""

import pytest
from datetime import datetime, timezone
from app import create_app, db
from models import User, Song, Tag, Playlist, song_tags, playlist_entries
from services.streak_service import update_listening_streak
from services.search_service import search_songs
from services.playlist_service import get_playlist_songs


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def user(app):
    with app.app_context():
        u = User(username="testuser", email="test@example.com")
        db.session.add(u)
        db.session.commit()
        yield u


# ---------------------------------------------------------------------------
# Bug 1 — Streak reset on Sunday
# Original bug: `today.weekday() != 6` blocked the increment branch on Sunday,
# causing the streak to reset to 1 instead of incrementing.
# ---------------------------------------------------------------------------

def test_regression_streak_full_week_through_sunday(app, user):
    """
    A streak built Mon–Sat should continue to increment on Sunday, not reset.
    Before the fix, Sunday would reset the streak to 1.
    """
    with app.app_context():
        u = db.session.get(User, user.id)
        days = [
            datetime(2024, 6, 10, 12, 0, 0, tzinfo=timezone.utc),  # Monday
            datetime(2024, 6, 11, 12, 0, 0, tzinfo=timezone.utc),  # Tuesday
            datetime(2024, 6, 12, 12, 0, 0, tzinfo=timezone.utc),  # Wednesday
            datetime(2024, 6, 13, 12, 0, 0, tzinfo=timezone.utc),  # Thursday
            datetime(2024, 6, 14, 12, 0, 0, tzinfo=timezone.utc),  # Friday
            datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc),  # Saturday
            datetime(2024, 6, 16, 12, 0, 0, tzinfo=timezone.utc),  # Sunday
        ]
        for day in days:
            update_listening_streak(u, day)

        assert u.listening_streak == 7  # Before fix: would reset to 1 on Sunday


def test_regression_streak_sunday_to_monday_continues(app, user):
    """
    A streak that spans Sunday into Monday should keep incrementing.
    Before the fix, Sunday reset the streak so Monday would start at 2, not 3.
    """
    with app.app_context():
        u = db.session.get(User, user.id)
        saturday = datetime(2024, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        sunday   = datetime(2024, 6, 16, 12, 0, 0, tzinfo=timezone.utc)
        monday   = datetime(2024, 6, 17, 12, 0, 0, tzinfo=timezone.utc)

        update_listening_streak(u, saturday)
        update_listening_streak(u, sunday)
        update_listening_streak(u, monday)

        assert u.listening_streak == 3  # Before fix: Sunday reset streak, Monday gave 2


# ---------------------------------------------------------------------------
# Bug 3 — Duplicate songs in search results
# Original bug: outerjoin on song_tags without .distinct() returned one row
# per tag, so a song with N tags appeared N times in results.
# ---------------------------------------------------------------------------

def test_regression_search_song_with_many_tags_appears_once(app):
    """
    A song with 5 tags should appear exactly once in search results.
    Before the fix, it would appear 5 times.
    """
    with app.app_context():
        user = User(username="sharer", email="sharer@example.com")
        db.session.add(user)
        db.session.flush()

        tags = [Tag(name=f"genre-{i}") for i in range(5)]
        db.session.add_all(tags)
        db.session.flush()

        song = Song(title="Heavy Tag Song", artist="Test Artist", shared_by=user.id)
        db.session.add(song)
        db.session.flush()

        for tag in tags:
            db.session.execute(
                song_tags.insert().values(song_id=song.id, tag_id=tag.id)
            )
        db.session.commit()

        results = search_songs("Heavy Tag")
        matching = [r for r in results if r["title"] == "Heavy Tag Song"]
        assert len(matching) == 1  # Before fix: would return 5


def test_regression_search_result_count_matches_unique_songs(app):
    """
    Total search results should equal the number of distinct matching songs,
    regardless of how many tags each song has.
    Before the fix, result count was inflated by tag count.
    """
    with app.app_context():
        user = User(username="sharer2", email="sharer2@example.com")
        db.session.add(user)
        db.session.flush()

        tag_a = Tag(name="tag-a")
        tag_b = Tag(name="tag-b")
        tag_c = Tag(name="tag-c")
        db.session.add_all([tag_a, tag_b, tag_c])
        db.session.flush()

        song1 = Song(title="Searchable One", artist="Artist", shared_by=user.id)
        song2 = Song(title="Searchable Two", artist="Artist", shared_by=user.id)
        db.session.add_all([song1, song2])
        db.session.flush()

        # song1 gets 3 tags, song2 gets 1
        for tag in [tag_a, tag_b, tag_c]:
            db.session.execute(song_tags.insert().values(song_id=song1.id, tag_id=tag.id))
        db.session.execute(song_tags.insert().values(song_id=song2.id, tag_id=tag_a.id))
        db.session.commit()

        results = search_songs("Searchable")
        assert len(results) == 2  # Before fix: would return 4 (3 + 1)


# ---------------------------------------------------------------------------
# Bug 5 — Last song in playlist never returned
# Original bug: get_playlist_songs returned songs[:-1], dropping the last
# element of the ordered list regardless of playlist size.
# ---------------------------------------------------------------------------

def test_regression_single_song_playlist_returns_that_song(app):
    """
    A playlist with exactly one song should return that song, not an empty list.
    Before the fix, songs[:-1] on a 1-element list returns [], so the only song
    would be silently dropped.
    """
    with app.app_context():
        user = User(username="dj", email="dj@example.com")
        db.session.add(user)
        db.session.flush()

        song = Song(title="Only Song", artist="Solo Artist", shared_by=user.id)
        db.session.add(song)
        db.session.flush()

        playlist = Playlist(name="One Track", created_by=user.id)
        db.session.add(playlist)
        db.session.flush()

        db.session.execute(
            playlist_entries.insert().values(
                playlist_id=playlist.id,
                song_id=song.id,
                position=1,
                added_by=user.id,
            )
        )
        db.session.commit()

        songs = get_playlist_songs(playlist.id)
        assert len(songs) == 1             # Before fix: would return 0
        assert songs[0]["title"] == "Only Song"


def test_regression_last_song_is_included(app):
    """
    The last song (highest position) in a playlist must always be included.
    Before the fix, it was always dropped by the songs[:-1] slice.
    """
    with app.app_context():
        user = User(username="dj2", email="dj2@example.com")
        db.session.add(user)
        db.session.flush()

        songs = [
            Song(title=f"Track {i}", artist="Artist", shared_by=user.id)
            for i in range(1, 4)
        ]
        db.session.add_all(songs)
        db.session.flush()

        playlist = Playlist(name="Three Tracks", created_by=user.id)
        db.session.add(playlist)
        db.session.flush()

        for i, song in enumerate(songs):
            db.session.execute(
                playlist_entries.insert().values(
                    playlist_id=playlist.id,
                    song_id=song.id,
                    position=i + 1,
                    added_by=user.id,
                )
            )
        db.session.commit()

        result = get_playlist_songs(playlist.id)
        titles = [s["title"] for s in result]
        assert "Track 3" in titles   # Before fix: last song was always missing
        assert len(result) == 3

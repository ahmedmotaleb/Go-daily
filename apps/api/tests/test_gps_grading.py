"""Speed grading of a shift's points (G1: one wrong fix must not poison the track)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from app.services.gps_grading import GradePoint, grade_after, grade_speed

T0 = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)
STEP = 0.0009  # ~100 m of latitude; every 10 s that is 36 km/h


def _track(n: int, *, start: int = 0, lat0: float = 30.0) -> list[GradePoint]:
    return [
        GradePoint(T0 + timedelta(seconds=10 * (start + i)), lat0 + STEP * i, 31.0)
        for i in range(n)
    ]


def _grade(points: list[GradePoint], confirm: int = 3) -> list[bool]:
    return grade_speed(points, max_speed_kmh=200, confirm_points=confirm)


def test_a_clean_track_is_all_valid() -> None:
    assert _grade(_track(20)) == [True] * 20


def test_a_single_jump_inside_a_good_track_stays_flagged() -> None:
    pts = _track(10)
    pts[5] = GradePoint(pts[5].recorded_at, 30.3, 31.0)  # ~33 km away for one fix
    assert _grade(pts) == [True] * 5 + [False] + [True] * 4


def test_a_wrong_first_fix_is_flagged_and_the_real_track_kept() -> None:
    outlier = GradePoint(T0 - timedelta(seconds=5), 30.3, 31.0)
    assert _grade([outlier, *_track(60)]) == [False] + [True] * 60


def test_two_wrong_fixes_at_the_start_lose_to_a_longer_real_run() -> None:
    bad = [
        GradePoint(T0 - timedelta(seconds=20), 30.3, 31.0),
        GradePoint(T0 - timedelta(seconds=10), 30.3, 31.0),
    ]
    assert _grade([*bad, *_track(10)]) == [False, False] + [True] * 10


def test_an_established_track_is_not_overturned_by_a_short_bad_cluster() -> None:
    good = _track(20)
    cluster = [
        GradePoint(T0 + timedelta(seconds=200 + i), 30.3, 31.0 + 0.00001 * i) for i in range(1, 4)
    ]
    after = _track(5, start=21, lat0=30.0 + STEP * 21)
    assert _grade([*good, *cluster, *after]) == [True] * 20 + [False] * 3 + [True] * 5


def test_the_confirmation_count_is_respected() -> None:
    outlier = GradePoint(T0 - timedelta(seconds=5), 30.3, 31.0)
    # With 5 needed, a 4-point real run cannot yet replace the outlier...
    assert _grade([outlier, *_track(4)], confirm=5) == [True] + [False] * 4
    # ...and a 5-point run does.
    assert _grade([outlier, *_track(5)], confirm=5) == [False] + [True] * 5


def test_points_at_the_same_instant_are_not_called_jumps() -> None:
    a = GradePoint(T0, 30.0, 31.0)
    b = GradePoint(T0, 30.0005, 31.0)
    assert _grade([a, b]) == [True, True]


def test_empty_input() -> None:
    assert _grade([]) == []


def test_resuming_after_stored_points_equals_a_full_replay() -> None:
    """The ingest fast path: grade only the new points after the last VALID one,
    starting from the stored segment. Must give exactly the full replay's grades."""
    rnd = random.Random(7)  # noqa: S311 - reproducible test data, not security
    for _ in range(400):
        n = rnd.randint(1, 40)
        pts: list[GradePoint] = []
        lat = 30.0
        for i in range(n):
            r = rnd.random()
            if r < 0.15:
                lat_i = lat + rnd.choice([-1, 1]) * rnd.uniform(0.1, 0.4)  # a wrong fix
            elif r < 0.2:
                lat = lat + rnd.choice([-1, 1]) * rnd.uniform(0.1, 0.4)  # a lasting jump
                lat_i = lat
            else:
                lat += STEP * rnd.uniform(0, 1.5)
                lat_i = lat
            pts.append(GradePoint(T0 + timedelta(seconds=10 * i), lat_i, 31.0))
        confirm = rnd.choice([2, 3, 4])
        full = grade_speed(pts, max_speed_kmh=200, confirm_points=confirm)
        k = rnd.randint(0, n)
        stored = grade_speed(pts[:k], max_speed_kmh=200, confirm_points=confirm)
        valid_idx = [i for i, ok in enumerate(stored) if ok]
        last = valid_idx[-1] if valid_idx else -1
        window = pts[last + 1 :]
        grades, prefix_demoted = grade_after(
            pts[last] if valid_idx else None,
            min(len(valid_idx), len(window) + 1),  # capped, as ingest does
            window,
            max_speed_kmh=200,
            confirm_points=confirm,
        )
        resumed = [ok and not prefix_demoted for ok in stored[: last + 1]] + grades
        assert resumed == full, (confirm, k)

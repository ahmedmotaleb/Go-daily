"""Speed grading of a shift's GPS points: which ones are VALID, which are impossible jumps.

A point is an impossible jump when reaching it from the previous VALID point
needs more than `GPS_MAX_SPEED_KMH`. Taken alone, that rule trusts whatever
point came first: one wrong fix at the start of a shift (a cold-start or
cached position that still claims good accuracy) made every real point after
it look like a jump, until enough time had passed for the distance to look
reachable. The shift's GPS distance was then lost (G1).

So the chain of VALID points (the "segment") can be overruled. Points that
each fail against the segment but agree with one another form a "run". When
a run has at least `GPS_JUMP_CONFIRM_POINTS` points AND more points than the
segment, the run becomes the segment and the old, shorter segment is graded
as jumps instead. A single bad fix inside a good track is still a jump, and
an established track is never overturned by a shorter cluster of bad fixes.

Nothing is moved, smoothed or estimated: every point keeps its recorded
position and only its VALID / IMPLAUSIBLE_SPEED grade is decided here. The
result depends only on the points (in time order), never on the order in
which batches arrived.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.core.geo import haversine_m


@dataclass(frozen=True)
class GradePoint:
    recorded_at: datetime
    latitude: float
    longitude: float


def _reachable(a: GradePoint, b: GradePoint, max_speed_kmh: float) -> bool:
    seconds = (b.recorded_at - a.recorded_at).total_seconds()
    if seconds <= 0:
        return True  # same instant: no speed can be measured, as before
    meters = haversine_m(a.latitude, a.longitude, b.latitude, b.longitude)
    return meters / seconds * 3.6 <= max_speed_kmh


def grade_speed(
    points: Sequence[GradePoint], *, max_speed_kmh: float, confirm_points: int
) -> list[bool]:
    """For points in time order, True = VALID, False = impossible jump."""
    grades, _ = grade_after(
        None, 0, points, max_speed_kmh=max_speed_kmh, confirm_points=confirm_points
    )
    return grades


def grade_after(
    anchor: GradePoint | None,
    anchor_segment_len: int,
    points: Sequence[GradePoint],
    *,
    max_speed_kmh: float,
    confirm_points: int,
) -> tuple[list[bool], bool]:
    """Grade `points` (time order) that follow an already graded segment.

    The VALID points of a graded shift are exactly its current segment, so a
    batch that only adds later points can resume from the last VALID point
    (`anchor`) and the number of VALID points (`anchor_segment_len`); `points`
    must then be every point after the anchor, including stored jumps. With no
    anchor this is a full replay. Returns (grades of `points`, whether the
    earlier segment was overruled and must become jumps).
    """
    valid = [False] * len(points)
    prefix_len = anchor_segment_len if anchor is not None else 0
    prefix_demoted = False
    segment: list[int] = []
    run: list[int] = []

    def segment_last() -> GradePoint | None:
        if segment:
            return points[segment[-1]]
        return anchor if prefix_len else None

    for i, p in enumerate(points):
        last = segment_last()
        if last is None:
            segment, valid[i] = [i], True
            continue
        if _reachable(last, p, max_speed_kmh):
            segment.append(i)
            valid[i] = True
            run = []  # the points that broke away stay jumps
            continue
        if run and not _reachable(points[run[-1]], p, max_speed_kmh):
            run = [i]  # disagrees with the run too: a new run starts here
        else:
            run.append(i)
        if len(run) >= confirm_points and len(run) > prefix_len + len(segment):
            if prefix_len:
                prefix_demoted, prefix_len = True, 0
            for j in segment:
                valid[j] = False
            for j in run:
                valid[j] = True
            segment, run = run, []
    return valid, prefix_demoted

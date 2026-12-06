from zoneinfo import ZoneInfo

from worktime import intervals as iv


def test_merge_joins_within_gap_and_keeps_far_apart():
    pts = [0, 60, 600, 1300, 5000]  # seconds
    blocks = iv.merge_points(pts, gap=600)
    assert blocks == [(0, 600), (1300, 1300), (5000, 5000)]


def test_gap_exactly_equal_is_continuous():
    assert iv.merge_points([0, 600], gap=600) == [(0, 600)]
    assert iv.merge_points([0, 601], gap=600) == [(0, 0), (601, 601)]


def test_merge_overlapping_union_not_sum():
    assert iv.merge([(0, 100), (50, 150), (150, 200)]) == [(0, 200)]
    assert iv.total(iv.merge([(0, 100), (50, 150)])) == 150


def test_intersect_and_clip():
    assert iv.intersect([(0, 10), (20, 30)], [(5, 25)]) == [(5, 10), (20, 25)]
    assert iv.clip([(0, 10), (12, 20)], 5, 15) == [(5, 10), (12, 15)]


def test_anchored_merge_extras_never_create_time():
    anchors = [(100, 200)]
    extras = [(210, 300), (5000, 5100)]
    assert iv.anchored_merge(anchors, extras, gap=60) == [(100, 300)]


def test_split_by_day_cuts_at_local_midnight():
    tz = ZoneInfo("Europe/Warsaw")
    from datetime import datetime
    s = datetime(2026, 1, 10, 22, 30, tzinfo=tz).timestamp()
    e = datetime(2026, 1, 11, 0, 30, tzinfo=tz).timestamp()
    out = iv.split_by_day([(s, e)], tz)
    assert out == {"2026-01-10": 5400.0, "2026-01-11": 1800.0}

"""Aiming at pool: the geometry, and reading the game's own line, on drawn tables."""

from __future__ import annotations

import math
import random

import pymupdf
import pytest

from core.reach import cue

POCKETS = [(300.0, 150.0), (720.0, 150.0), (1140.0, 150.0), (300.0, 560.0), (720.0, 560.0), (1140.0, 560.0)]


def table(balls: dict[tuple[float, float], tuple[int, int, int]], lines: list[tuple[cue.Point, cue.Point, tuple[int, int, int]]]) -> cue.Picture:
    wide, tall = 1440, 648
    px = bytearray(bytes((0, 190, 200)) * (wide * tall))

    def dot(x: float, y: float, r: float, colour: tuple[int, int, int]) -> None:
        for py in range(int(y - r) - 1, int(y + r) + 2):
            for qx in range(int(x - r) - 1, int(x + r) + 2):
                if math.dist((qx, py), (x, y)) <= r:
                    px[(py * wide + qx) * 3:(py * wide + qx) * 3 + 3] = bytes(colour)

    for a, b, colour in lines:
        for k in range(int(math.dist(a, b) * 2)):
            t = k / (math.dist(a, b) * 2)
            dot(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), 1.2, colour)
    for (x, y), colour in balls.items():
        dot(x, y, 8.5, colour)
    return cue.Picture(pymupdf.Pixmap(pymupdf.csRGB, wide, tall, bytes(px), False).tobytes("png"))


@pytest.mark.parametrize("colour", [(250, 250, 250), (220, 30, 30)])  # red: at a ball one may not hit
@pytest.mark.parametrize("deg", [0.0, 37.3, -121.8, 170.25])
@pytest.mark.parametrize("into_ring", [True, False])
def test_the_line_is_read_to_a_fraction_of_a_degree_and_not_past_the_other_ball(
    deg: float, colour: tuple[int, int, int], into_ring: bool
) -> None:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    at = (700.0, 340.0)
    ring = (at[0] + 180 * c, at[1] + 180 * s)  # where the cue ball will be when they meet
    away = math.cos(math.radians(deg + 25)), math.sin(math.radians(deg + 25))
    other = (ring[0] + 17 * away[0], ring[1] + 17 * away[1])
    round_it = [(ring[0] + 8.5 * math.cos(k / 8 * math.pi), ring[1] + 8.5 * math.sin(k / 8 * math.pi)) for k in range(17)]
    stop = 180 if into_ring else 171.5  # one game draws it to the middle of the ring
    pic = table({at: (245, 245, 240), other: (240, 180, 20)}, [
        (at, (at[0] + stop * c, at[1] + stop * s), colour), *((p, q, colour) for p, q in zip(round_it, round_it[1:], strict=False)),
        (other, (other[0] + 90 * away[0], other[1] + 90 * away[1]), colour),
    ])
    centre, radius = cue.ball(pic, (at[0] + 6, at[1] - 5), 14)
    assert math.dist(centre, at) < 0.8 and 7.5 < radius < 9.6
    seen = cue.line(pic, centre, radius)
    assert seen is not None and abs(cue.turn(seen, deg)) < 0.25


def test_no_ball_and_no_line_are_said() -> None:
    pic = table({(700.0, 340.0): (245, 245, 240)}, [])
    assert cue.line(pic, (700.0, 340.0), 8.5) is None
    with pytest.raises(cue.CannotAim, match="no ball"):
        cue.ball(pic, (500, 300), 14)


def test_the_easiest_open_shot_is_chosen() -> None:
    at = (720.0, 450.0)
    straight, thin = (720.0, 300.0), (420.0, 440.0)
    shot = cue.choose(at, [thin, straight], [], POCKETS, 8.5)
    assert shot.ball == straight and shot.pocket == (720.0, 150.0) and shot.cut < 1
    assert shot.touch == pytest.approx((720.0, 317.0))
    blocked = cue.choose(at, [straight], [(720.0, 220.0)], POCKETS, 8.5)
    assert blocked.pocket != (720.0, 150.0)
    rack = cue.choose((1000.0, 356.0), [(513.0, 356.0)], [(497.0, 347.0), (497.0, 365.0)], [], 8.5)
    assert rack.pocket is None and rack.ball == (513.0, 356.0)  # what is behind it is not in the way
    with pytest.raises(cue.CannotAim, match="directly"):
        cue.choose(at, [straight], [(720.0, 400.0)], POCKETS, 8.5)


@pytest.mark.parametrize("start", [61.9, -38.0, 4.0, 0.5, -0.3, 120.0])
@pytest.mark.parametrize("game", ["follows the finger", "speeds up"])
def test_the_cue_is_turned_right_in_either_kind_of_game(game: str, start: float) -> None:
    rng = random.Random(7)
    for _ in range(40):
        at = start

        def drag(far: float) -> float:
            nonlocal at
            far = math.copysign(min(abs(far), 430), far)
            native = max(0.0, abs(far) * 1.67 - 8)  # the first bit only tells a drag from a tap
            by = math.degrees(math.atan(native / 670)) if game == "follows the finger" else 1.65e-4 * (abs(far) * 1.67) ** 2
            at -= math.copysign(by * rng.uniform(0.93, 1.07), far)
            return at + rng.gauss(0, 0.02)

        assert abs(cue.settle(start, 400.0, drag)) < 0.35

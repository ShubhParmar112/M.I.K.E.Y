"""Aiming in a game seen from above: pool, snooker, carrom.

The model says roughly where things are and which balls it may hit. This finds them exactly
in the picture, chooses the shot by geometry, and reads the aim line the game draws, so that
the cue can be turned until the line is where it should be. No game is known by name here.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import pymupdf

Point = tuple[float, float]
#: A thinner cut than this (degrees off straight) rarely goes in.
THINNEST = 72.0


class CannotAim(RuntimeError):
    """Why there is no aiming here, in words for the model."""


class Picture:
    def __init__(self, data: bytes) -> None:
        pix = pymupdf.Pixmap(data)
        self.wide, self.tall, self._n, self._px = pix.width, pix.height, pix.n, pix.samples

    def at(self, x: float, y: float) -> tuple[int, int, int]:
        i = (min(max(round(y), 0), self.tall - 1) * self.wide + min(max(round(x), 0), self.wide - 1)) * self._n
        return self._px[i], self._px[i + 1], self._px[i + 2]


def _apart(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def angle(a: Point, b: Point) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def turn(now: float, to: float) -> float:
    """The shortest way round, -180 to 180."""
    return (to - now + 180) % 360 - 180


def ball(pic: Picture, near: Point, reach: float) -> tuple[Point, float]:
    """The ball around a rough point: its centre and radius. `reach` is how far off the point may be."""
    ring = [pic.at(near[0] + 2 * reach * math.cos(t / 8 * math.pi), near[1] + 2 * reach * math.sin(t / 8 * math.pi)) for t in range(16)]
    cloth = tuple(sorted(c[i] for c in ring)[8] for i in range(3))
    size = range(-round(1.6 * reach), round(1.6 * reach) + 1)
    other = {(dx, dy) for dx in size for dy in size if _apart(pic.at(near[0] + dx, near[1] + dy), cloth) > 110}  # type: ignore[arg-type]
    best: set[tuple[int, int]] = set()
    while other:
        todo = [other.pop()]
        blob = set(todo)
        while todo:
            x, y = todo.pop()
            for n in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if n in other:
                    other.remove(n)
                    blob.add(n)
                    todo.append(n)
        if len(blob) > len(best):
            best = blob
    if len(best) < 12:
        raise CannotAim(f"there is no ball at {near[0]:.0f},{near[1]:.0f}")
    # Where it is thickest: an aim line or a cue touching it is thin.
    def depth(p: tuple[int, int]) -> int:
        d = 0
        while all((p[0] + sx * (d + 1), p[1] + sy * (d + 1)) in best for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1))):
            d += 1
        return d
    deep = {p: depth(p) for p in best}
    most = max(deep.values())
    core = [p for p, d in deep.items() if d >= most - 1]
    x, y, radius = sum(p[0] for p in core) / len(core), sum(p[1] for p in core) / len(core), most + 0.5
    for _ in range(6):  # then by the disc alone, so that a line coming out of it does not pull it along
        disc = [p for p in best if math.dist(p, (x, y)) <= radius]
        x, y = sum(p[0] for p in disc) / len(disc), sum(p[1] for p in disc) / len(disc)
    return (near[0] + x, near[1] + y), radius


def _drawn(c: tuple[int, int, int]) -> bool:
    """White, or the red some games turn it when it points at a ball that may not be hit."""
    return min(c) > 130 or (c[0] > 150 and max(c[1], c[2]) < 110)


def line(pic: Picture, cue: Point, radius: float) -> float | None:
    """Which way the aim line runs from the cue ball, in degrees. None when none is drawn."""
    def score(deg: float) -> float:
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        hit = 0
        for k in range(24):
            r = radius * (1.7 + k * 0.16)
            here = pic.at(cue[0] + r * c, cue[1] + r * s)
            beside = [pic.at(cue[0] + r * c - q * s, cue[1] + r * s + q * c) for q in (radius * 0.7, -radius * 0.7)]
            if _drawn(here) and all(_apart(here, b) > 90 for b in beside):
                hit += 1
        return hit
    rough = max((score(d / 2), d / 2) for d in range(720))
    if rough[0] < 7:  # short when the next ball is near
        return None
    # As far as it goes, and by its middle: a pixel near the ball is a whole degree. Past the ring
    # where the balls meet it is the other ball's line, so the gap inside the ring ends it.
    c, sn = math.cos(math.radians(rough[1])), math.sin(math.radians(rough[1]))
    along: list[Point] = []
    r, missed = radius * 1.7, 0
    while missed < 4 and 0 < cue[0] + r * c < pic.wide and 0 < cue[1] + r * sn < pic.tall:
        side = [q / 2 for q in range(-round(1.6 * radius), round(1.6 * radius) + 1)]
        across = [pic.at(cue[0] + r * c - q * sn, cue[1] + r * sn + q * c) for q in side]
        cloth = tuple(sorted(c[i] for c in across)[len(across) // 2] for i in range(3))
        bright = [max(0, _apart(v, cloth) - 60) for v in across]  # type: ignore[arg-type]
        wide = sum(1 for v in bright if v > 60) / 2
        q = sum(q * v for q, v in zip(side, bright, strict=True)) / max(1, sum(bright))
        # Lit in its own middle, unlike the two sides of the ring, and where the line was just before.
        if 0 < wide < radius and bright[round(2 * (q - side[0]))] > 60 and abs(q - (along[-1][1] if along else q)) < 1.5:
            along.append((r, q))
            missed = 0
        else:
            missed += 1
        r += 1.5
    along = [p for p in along if p[0] < along[-1][0] - 1.5 * radius]  # the ring is not the line
    if len(along) < 6:
        return rough[1]
    mean_r, mean_q = (sum(p[i] for p in along) / len(along) for i in (0, 1))
    slope = sum((r - mean_r) * (q - mean_q) for r, q in along) / sum((r - mean_r) ** 2 for r, _ in along)
    far = along[-1][0]  # where it ends, seen from the ball, which may be found half a pixel off
    return rough[1] + math.degrees(math.atan((mean_q + slope * (far - mean_r)) / far))


@dataclass(frozen=True)
class Shot:
    ball: Point
    pocket: Point | None  # None: nothing goes in, so it is only a fair hit
    touch: Point  # where the cue ball is when it meets the ball
    cut: float  # degrees off straight

    def __str__(self) -> str:
        at = f"the ball at {self.ball[0]:.0f},{self.ball[1]:.0f}"
        if self.pocket is None:
            return f"{at}, only to hit it fairly: no pocket is open to any of them"
        return f"{at} into the pocket at {self.pocket[0]:.0f},{self.pocket[1]:.0f}, {self.cut:.0f} degrees off straight"


def _clear(a: Point, b: Point, balls: list[Point], room: float) -> bool:
    """Whether a ball can go from `a` to `b` without touching another."""
    far = math.dist(a, b)
    if not far:
        return True
    for p in balls:
        t = max(0.0, min(1.0, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / far**2))
        if math.dist(p, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))) < room:
            return False
    return True


def choose(cue: Point, balls: list[Point], others: list[Point], pockets: list[Point], radius: float) -> Shot:
    """The shot that forgives the most: short, straight, and into a pocket that faces it."""
    middle = (sum(p[0] for p in pockets) / len(pockets), sum(p[1] for p in pockets) / len(pockets)) if pockets else cue
    wide = max((abs(p[0] - middle[0]) for p in pockets), default=0.0)
    best: tuple[float, Shot] | None = None
    for b in balls:
        rest = [o for o in balls + others if o is not b]
        for p in pockets:
            far = math.dist(b, p)
            if far < radius:
                continue
            touch = (b[0] + 2 * radius * (b[0] - p[0]) / far, b[1] + 2 * radius * (b[1] - p[1]) / far)
            cut = abs(turn(angle(cue, touch), angle(b, p)))
            # A middle pocket opens straight across the table, a corner one towards its middle.
            side = len(pockets) > 4 and abs(p[0] - middle[0]) < 0.3 * wide
            opens = 90.0 if p[1] < middle[1] else -90.0
            faces = math.cos(math.radians(turn(angle(p, b), opens if side else angle(p, middle))))
            if cut > THINNEST or faces < (0.5 if side else 0.3):
                continue
            if not (_clear(cue, touch, rest, 1.95 * radius) and _clear(b, p, rest, 1.95 * radius)):
                continue
            # However near the ball, where it was found is off by part of a pixel: hence the 35.
            forgives = faces * math.cos(math.radians(cut)) / (far * (math.dist(cue, touch) + 35 * radius))
            if best is None or forgives > best[0]:
                best = forgives, Shot(b, p, touch, cut)
    if best is not None:
        return best[1]
    for b in sorted(balls, key=lambda b: math.dist(cue, b)):
        far = max(math.dist(cue, b), 1e-6)
        touch = (b[0] - 2 * radius * (b[0] - cue[0]) / far, b[1] - 2 * radius * (b[1] - cue[1]) / far)
        # Up to where they meet: what lies behind it, as in a rack, is not in the way.
        if _clear(cue, touch, [o for o in balls + others if o is not b], 1.95 * radius):
            return Shot(b, None, b, 0.0)
    raise CannotAim("none of those balls can be hit directly: aim with `drag` at a cushion, to come back off it")


def settle(off: float, arm: float, drag: Callable[[float], float | None], tries: int = 10) -> float:
    """Turn the cue until it is right, and say how many degrees are left. `drag` moves the finger
    that far across (its sign is the way) and gives back what is then left, or None if unseen.

    In some games the cue follows the finger, in others a longer drag turns it ever faster, and the
    first bit of any drag does nothing. So each is judged by what the one most like it did."""
    did: list[tuple[float, float]] = []  # how far, and how much it turned
    for n in range(tries):
        want = abs(off)
        if want < (0.1 if n < 5 else 0.2):  # finer than a finger can be asked to go on trying
            break
        worked = [w for w in did if w[1] > 0.04]
        if not worked:
            far = max(60.0, arm * math.tan(math.radians(min(want, 50))), 2 * max((d for d, _ in did), default=0))
        else:
            below = max((w for w in worked if w[1] <= want), key=lambda w: w[1], default=None)
            above = min((w for w in worked if w[1] > want), key=lambda w: w[1], default=None)
            if below and above and above[0] > below[0]:  # between two that are known
                far = below[0] + (above[0] - below[0]) * math.sqrt((want - below[1]) / (above[1] - below[1]))
            else:
                d, t = above or below or worked[0]
                far = d * (want / t) ** (0.6 if want < t else 0.8)
        far = min(420.0, max(8.0, far))
        left = drag(math.copysign(far, off))
        if left is None:
            raise CannotAim("the aim line went away; look again")
        turned = (off - left) if off > 0 else (left - off)
        did = [w for w in did if abs(w[0] - far) > 2] + [(far, turned)]
        off = left
    return off


def same(a: Picture, b: Picture, way: tuple[Point, Point]) -> bool:
    """Whether both look alike along a line, such as the power bar that is only there on one's turn."""
    points = [(way[0][0] + k / 30 * (way[1][0] - way[0][0]), way[0][1] + k / 30 * (way[1][1] - way[0][1])) for k in range(31)]
    return sum(_apart(a.at(*p), b.at(*p)) < 90 for p in points) >= 25

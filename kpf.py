import random

from psycopg2.extras import RealDictCursor

from db import connection, fetch_all, run
from draw import parse_score

STAGES = ["R32", "R16", "QF", "SF", "F"]        # main draw rounds
BACK_STAGES = ["R16", "QF", "SF", "F"]          # back draw rounds (16 pairs)
COUNTS = {"R32": 16, "R16": 8, "QF": 4, "SF": 2, "F": 1}
PREV = {"R16": "R32", "QF": "R16", "SF": "QF", "F": "SF"}
NEXT = {"R32": "R16", "R16": "QF", "QF": "SF", "SF": "F"}
SIZE = 32


def seed_lines(size=SIZE):
    """Standard bracket order: {seed number: line number (1-based)}."""
    order, n = [1], 1
    while n < size:
        n *= 2
        order = [x for s in order for x in (s, n + 1 - s)]
    return {s: order.index(s) + 1 for s in range(1, 9)}


def build_lines(teams, rng=random):
    """teams: list of (team_id, seed or None), 16 to 32 pairs.
    Top 8 seeds go to fixed lines, everyone else is random.
    Byes go to the top seeds first, then to random unseeded matches.
    Returns 32 entries: a team id or 'BYE'."""
    n = len(teams)
    if not 16 <= n <= SIZE:
        raise ValueError(f"{n} pairs: a 32-pair draw needs 16 to 32 pairs")
    lines: list[int | str | None] = [None] * SIZE
    seeded = sorted((t for t in teams if t[1] is not None), key=lambda t: t[1])[:8]
    pos = seed_lines()
    for rank, (tid, _) in enumerate(seeded, 1):
        lines[pos[rank] - 1] = tid
    seeded_ids = {t[0] for t in seeded}
    others = [t[0] for t in teams if t[0] not in seeded_ids]
    rng.shuffle(others)

    byes = SIZE - n
    for rank in range(1, len(seeded) + 1):
        if byes <= 0:
            break
        lines[(pos[rank] - 1) ^ 1] = "BYE"      # the seed's opponent line
        byes -= 1
    if byes > 0:
        free = [m for m in range(SIZE // 2)
                if lines[2 * m] is None and lines[2 * m + 1] is None]
        rng.shuffle(free)
        for m in free[:byes]:
            lines[2 * m + 1] = "BYE"
    empty = [i for i, v in enumerate(lines) if v is None]
    for i, t in zip(empty, others):
        lines[i] = t
    return lines


def build_matches(lines):
    """Bracket rows: main draw (round of 32 filled in) and an empty back draw."""
    rows = []
    for i in range(1, 17):
        a, b = lines[2 * i - 2], lines[2 * i - 1]
        if a == "BYE":
            a, b = b, a
        bye = b == "BYE"
        rows.append(dict(draw="main", stage="R32", slot=f"R32-{i}", team1_id=a,
                         team2_id=None if bye else b,
                         status="bye" if bye else "scheduled"))
    for stage in STAGES[1:]:
        for i in range(1, COUNTS[stage] + 1):
            rows.append(dict(draw="main", stage=stage, slot=f"{stage}-{i}",
                             team1_id=None, team2_id=None, status="scheduled"))
    for stage in BACK_STAGES:
        for i in range(1, COUNTS[stage] + 1):
            rows.append(dict(draw="back", stage=stage, slot=f"{stage}-{i}",
                             team1_id=None, team2_id=None, status="scheduled"))
    return rows


def _winner_loser(m):
    s1, s2, g1, g2 = parse_score(m["score"])
    if (s1, g1) == (s2, g2):
        return None, None
    if (s1, g1) > (s2, g2):
        return m["team1_id"], m["team2_id"]
    return m["team2_id"], m["team1_id"]


def compute_settle(rows):
    """Moves winners forward, drops main-draw round-1 losers into the back
    draw, and handles byes. Changes rows in place; returns the changed ids."""
    ms = {(r["draw"], r["stage"], int(r["slot"].split("-")[1])): r for r in rows}
    original = {r["id"]: (r["team1_id"], r["team2_id"], r["status"]) for r in rows}

    def sources(draw, stage, i):
        if draw == "main" and stage == "R32":
            return None
        if draw == "main":
            return (("win", ("main", PREV[stage], 2 * i - 1)),
                    ("win", ("main", PREV[stage], 2 * i)))
        if stage == "R16":
            return (("lose", ("main", "R32", 2 * i - 1)),
                    ("lose", ("main", "R32", 2 * i)))
        return (("win", ("back", PREV[stage], 2 * i - 1)),
                ("win", ("back", PREV[stage], 2 * i)))

    def dead(src):          # True if that side can never receive a pair
        kind, key = src
        f = ms.get(key)
        if f is None or f["status"] == "void":
            return True
        return kind == "lose" and f["status"] == "bye"

    def put(key, side, team):
        t = ms.get(key)
        if t and t["status"] != "finished" and t[f"team{side}_id"] != team:
            t[f"team{side}_id"] = team

    order = [("main", s) for s in STAGES] + [("back", s) for s in BACK_STAGES]
    for draw, stage in order:
        for i in range(1, COUNTS[stage] + 1):
            m = ms.get((draw, stage, i))
            if m is None:
                continue
            src = sources(draw, stage, i)
            winner = loser = None
            if src is None:                                  # main round of 32
                if m["status"] == "bye":
                    winner = m["team1_id"]
            else:
                d1, d2 = dead(src[0]), dead(src[1])
                if m["status"] not in ("finished", "live"):
                    if d1 and d2:
                        m["status"] = "void"
                        m["team1_id"] = m["team2_id"] = None
                    elif d1 or d2:
                        m["status"] = "bye"
                    else:
                        m["status"] = "scheduled"
                if m["status"] == "bye":
                    winner = m["team2_id"] if d1 else m["team1_id"]
            if m["status"] == "finished":
                winner, loser = _winner_loser(m)
            if winner is not None and stage in NEXT:
                put((draw, NEXT[stage], (i + 1) // 2), 1 if i % 2 else 2, winner)
            if loser is not None and draw == "main" and stage == "R32":
                put(("back", "R16", (i + 1) // 2), 1 if i % 2 else 2, loser)
    return {r["id"] for r in rows
            if (r["team1_id"], r["team2_id"], r["status"]) != original[r["id"]]}


def settle(level_id):
    rows = fetch_all(
        "SELECT id, draw, stage, slot, team1_id, team2_id, score, status "
        "FROM matches WHERE level_id = %s AND stage IN ('R32','R16','QF','SF','F')",
        (level_id,))
    for rid in compute_settle(rows):
        r = next(x for x in rows if x["id"] == rid)
        run("UPDATE matches SET team1_id = %s, team2_id = %s, status = %s WHERE id = %s",
            (r["team1_id"], r["team2_id"], r["status"], rid))


def make_kpf_draw(level_id):
    """Creates the 32-pair main draw and the 16-pair back draw for one category."""
    with connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT 1 FROM matches WHERE level_id = %s "
                    "AND status = 'finished'", (level_id,))
        if cur.fetchone():
            raise RuntimeError("Matches have been played. The draw was not changed.")
        cur.execute("SELECT tournament_id FROM levels WHERE id = %s", (level_id,))
        level = cur.fetchone()
        if level is None:
            raise ValueError(f"Level {level_id} not found")
        tid = level["tournament_id"]
        cur.execute("SELECT id, seed FROM teams WHERE level_id = %s", (level_id,))
        teams = [(t["id"], t["seed"]) for t in cur.fetchall()]
        lines = build_lines(teams)
        cur.execute("DELETE FROM matches WHERE level_id = %s", (level_id,))
        for m in build_matches(lines):
            cur.execute(
                "INSERT INTO matches (tournament_id, level_id, stage, draw, slot, "
                "team1_id, team2_id, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (tid, level_id, m["stage"], m["draw"], m["slot"],
                 m["team1_id"], m["team2_id"], m["status"]))
    settle(level_id)


def record_result(match_id, score):
    """Saves a score, moves the winner on and drops round-1 losers to the back draw."""
    rows = fetch_all("SELECT level_id, team1_id, team2_id FROM matches WHERE id = %s",
                     (match_id,))
    if not rows:
        raise ValueError("No such match")
    m = rows[0]
    if not (m["team1_id"] and m["team2_id"]):
        raise ValueError("Both pairs must be known before a score can be entered")
    w, _ = _winner_loser({**m, "score": score})
    if w is None:
        raise ValueError("Score has no winner. Use e.g. '6-4 3-6 10-8'")
    run("UPDATE matches SET score = %s, status = 'finished' WHERE id = %s",
        (score, match_id))
    settle(m["level_id"])

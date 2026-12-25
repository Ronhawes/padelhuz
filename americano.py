"""Americano: partners and opponents rotate every round, points are individual."""
import random
import time
from itertools import combinations

from psycopg2.extras import RealDictCursor

from db import connection

MIN_PLAYERS, MAX_PLAYERS, MAX_ROUNDS = 4, 40, 40

# First round of a perfectly balanced schedule, as (a1, a2, b1, b2). Adding 1 to
# every number gives the next round. Over the full schedule everybody partners
# everybody else once and faces them twice. With 4k players the last number stays
# fixed; with 4k + 1 players a different player rests each round.
BASES = {
    4: [(3, 0, 2, 1)],
    5: [(1, 4, 2, 3)],
    8: [(7, 0, 3, 2), (1, 5, 4, 6)],
    12: [(11, 0, 7, 6), (1, 10, 3, 9), (2, 5, 4, 8)],
    13: [(1, 11, 5, 12), (2, 10, 3, 7), (4, 6, 8, 9)],
    16: [(15, 0, 8, 1), (2, 3, 12, 14), (4, 13, 6, 9), (5, 10, 7, 11)],
    17: [(1, 3, 8, 12), (2, 10, 4, 5), (6, 11, 7, 14), (9, 15, 13, 16)],
    20: [(19, 0, 1, 11), (2, 6, 15, 18), (3, 10, 5, 7), (4, 17, 12, 13),
         (8, 16, 9, 14)],
    21: [(1, 13, 5, 10), (2, 4, 12, 18), (3, 14, 17, 20), (6, 19, 7, 8),
         (9, 16, 11, 15)],
    24: [(23, 0, 12, 9), (1, 16, 3, 17), (2, 14, 6, 19), (4, 10, 7, 8),
         (5, 21, 15, 20), (11, 13, 18, 22)],
}


def default_rounds(n, courts=None):
    """Enough rounds for everyone to play the same number of matches."""
    return n - 1 if n % 4 == 0 and courts in (None, n // 4) else n


def _balanced(n, rounds):
    m = n - 1 if n % 4 == 0 else n
    return [[tuple(p if p == m else (p + r) % m for p in table) for table in BASES[n]]
            for r in range(rounds)]


def _swap_cost(tables, partners, opponents):
    """Repeats a round would add. Repeating a partner is much worse."""
    cost = 0
    for a, b, c, d in tables:
        for x, y in ((a, b), (c, d)):
            cost += 20 * partners[x][y]
        for x, y in ((a, c), (a, d), (b, c), (b, d)):
            cost += opponents[x][y] ** 2 + opponents[x][y]
    return cost


def _spread(n, courts, rounds, rng, budget=1.0):
    """For the other sizes: rest whoever has played most, then keep swapping
    players while that lowers the number of repeated partners and opponents."""
    partners = [[0] * n for _ in range(n)]
    opponents = [[0] * n for _ in range(n)]
    played, rested = [0] * n, [-1] * n
    schedule = []
    for r in range(rounds):
        order = sorted(range(n), key=lambda p: (played[p], rested[p] != r - 1, rng.random()))
        active = order[:courts * 4]
        for p in order[courts * 4:]:
            rested[p] = r
        best, best_cost = None, None
        deadline = time.monotonic() + budget / rounds
        while best is None or (best_cost and time.monotonic() < deadline):
            seats = active[:]
            rng.shuffle(seats)

            def tables():
                return [tuple(seats[i:i + 4]) for i in range(0, len(seats), 4)]

            cost, better = _swap_cost(tables(), partners, opponents), True
            while better and cost:
                better = False
                for i, j in combinations(range(len(seats)), 2):
                    seats[i], seats[j] = seats[j], seats[i]
                    new = _swap_cost(tables(), partners, opponents)
                    if new < cost:
                        cost, better = new, True
                    else:
                        seats[i], seats[j] = seats[j], seats[i]
                    if best is not None and time.monotonic() > deadline:
                        better = False
                        break
            if best is None or cost < best_cost:
                best, best_cost = tables(), cost
        for a, b, c, d in best:
            for x, y in ((a, b), (c, d)):
                partners[x][y] += 1
                partners[y][x] += 1
            for x, y in ((a, c), (a, d), (b, c), (b, d)):
                opponents[x][y] += 1
                opponents[y][x] += 1
            for p in (a, b, c, d):
                played[p] += 1
        schedule.append(best)
    return schedule


def make_schedule(players, courts=None, rounds=None, rng=random):
    """[[(a1, a2, b1, b2), ...one per court], ...one per round]"""
    players = list(players)
    n = len(players)
    if not MIN_PLAYERS <= n <= MAX_PLAYERS:
        raise ValueError(f"An Americano needs {MIN_PLAYERS} to {MAX_PLAYERS} players")
    courts = n // 4 if courts is None else courts
    rounds = default_rounds(n, courts) if rounds is None else rounds
    if not 1 <= courts <= n // 4:
        raise ValueError(f"{n} players can fill 1 to {n // 4} court(s)")
    if not 1 <= rounds <= MAX_ROUNDS:
        raise ValueError(f"Choose 1 to {MAX_ROUNDS} rounds")
    if n in BASES and courts == n // 4 and rounds <= default_rounds(n):
        plan = _balanced(n, rounds)
    else:
        plan = _spread(n, courts, rounds, rng)
    rng.shuffle(players)
    return [[tuple(players[i] for i in table) for table in tables] for tables in plan]


def make_team_schedule(teams, courts=None, rounds=None, rng=random):
    """Fixed pairs: every team meets every other team once before any repeat.
    Without a number of rounds it stops when all have met. Same shape as
    make_schedule; the last round of a cycle can use fewer courts."""
    n = len(teams)
    if not MIN_PLAYERS <= n * 2 <= MAX_PLAYERS:
        raise ValueError(f"A team Americano needs {MIN_PLAYERS // 2} to "
                         f"{MAX_PLAYERS // 2} teams")
    courts = n // 2 if courts is None else courts
    if not 1 <= courts <= n // 2:
        raise ValueError(f"{n} teams can fill 1 to {n // 2} court(s)")
    if rounds is not None and not 1 <= rounds <= MAX_ROUNDS:
        raise ValueError(f"Choose 1 to {MAX_ROUNDS} rounds")
    # circle method: one seat stays, the others move around it (None = rest)
    seats = list(range(n)) + ([None] if n % 2 else [])
    cycle = []
    for _ in range(len(seats) - 1):
        half = len(seats) // 2
        cycle.append([(a, b) for a, b in zip(seats[:half], reversed(seats[half:]))
                      if a is not None and b is not None])
        seats = [seats[0], seats[-1], *seats[1:-1]]
    if courts < n // 2:                 # fewer courts: spread the same matches out
        left, cycle = [m for tables in cycle for m in tables], []
        played, last = [0] * n, [-1] * n
        while left:
            tables, busy = [], set()
            left.sort(key=lambda m: (played[m[0]] + played[m[1]], last[m[0]] + last[m[1]]))
            for m in left:
                if len(tables) < courts and not busy & set(m):
                    tables.append(m)
                    busy.update(m)
            left = [m for m in left if m not in tables]
            for t in busy:
                played[t] += 1
                last[t] = len(cycle)
            cycle.append(tables)
    rounds = min(len(cycle), MAX_ROUNDS) if rounds is None else rounds
    teams = list(teams)
    rng.shuffle(teams)
    return [[(*teams[a], *teams[b]) for a, b in cycle[r % len(cycle)]]
            for r in range(rounds)]


def group_teams(players):
    """Players of a team Americano -> [(player, player), ...] in team order."""
    teams = {}
    for p in sorted(players, key=lambda p: (p["team_no"] or 0, p["id"])):
        teams.setdefault(p["team_no"], []).append(p)
    return [tuple(t) for t in teams.values()]


def make_rounds(level_id, courts=None, rounds=None, team=False):
    """Creates every match of the category. Returns (rounds, matches)."""
    with connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        # the lock stops a double click from making two schedules
        cur.execute("SELECT id FROM levels WHERE id = %s FOR UPDATE", (level_id,))
        cur.execute("SELECT 1 FROM americano_matches WHERE level_id = %s LIMIT 1",
                    (level_id,))
        if cur.fetchone():
            raise ValueError("Rounds already exist. Reset them first")
        cur.execute("SELECT id, team_no FROM americano_players WHERE level_id = %s",
                    (level_id,))
        players = cur.fetchall()
        if team:
            plan = make_team_schedule([(a["id"], b["id"]) for a, b in group_teams(players)],
                                      courts, rounds)
        else:
            plan = make_schedule([p["id"] for p in players], courts, rounds)
        rows = [(level_id, rn, f"Court {c}", *table)
                for rn, tables in enumerate(plan, 1)
                for c, table in enumerate(tables, 1)]
        marks = ", ".join(["(%s, %s, %s, %s, %s, %s, %s)"] * len(rows))
        cur.execute("INSERT INTO americano_matches (level_id, round_no, court, "
                    f"a1, a2, b1, b2) VALUES {marks}", [x for r in rows for x in r])
    return len(plan), len(rows)


def parse_points(a, b, total=None):
    """Two form fields -> (int, int), or (None, None) when both are empty.
    total is the number of points per match, if the Americano has one."""
    a, b = a.strip(), b.strip()
    if not a and not b:
        return None, None
    if not all(x.isascii() and x.isdigit() and len(x) <= 3 for x in (a, b)):
        raise ValueError("Enter both teams' points as whole numbers, e.g. 14 and 10")
    if int(a) + int(b) == 0:
        raise ValueError("At least one point must have been played")
    if total and int(a) + int(b) != total:
        raise ValueError(f"The points must add up to {total}, "
                         f"but {int(a)} + {int(b)} = {int(a) + int(b)}")
    return int(a), int(b)


def leaderboard(players, matches, team=False):
    """Ranked rows, one per player (or per team), from already-fetched rows."""
    units = group_teams(players) if team else [(p,) for p in players]
    rows = {}
    for unit in units:
        row = {"name": " / ".join(p["name"] for p in unit),
               "played": 0, "wins": 0, "diff": 0, "points": 0}
        for p in unit:
            rows[p["id"]] = row
    for m in matches:
        a, b = m["score_a"], m["score_b"]
        if a is None or b is None:
            continue
        for ids, own, other in (((m["a1"], m["a2"]), a, b), ((m["b1"], m["b2"]), b, a)):
            # a team is one row, so its two players count once
            for row in {id(rows[i]): rows[i] for i in ids}.values():
                row["played"] += 1
                row["wins"] += own > other
                row["diff"] += own - other
                row["points"] += own
    return rank_board({id(r): r for r in rows.values()}.values())


def rank_board(rows):
    """Orders by points, wins, then point difference. Full ties share a rank."""
    def key(r):
        return -r["points"], -r["wins"], -r["diff"]
    rows = sorted(rows, key=lambda r: (*key(r), r["name"].lower()))
    for i, r in enumerate(rows):
        tied = i and key(r) == key(rows[i - 1])
        r["rank"] = rows[i - 1]["rank"] if tied else i + 1
    return rows

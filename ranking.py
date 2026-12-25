"""KPF rankings, worked out from the scores of KPF tournaments.

Every score rebuilds the tournament's rows in kpf_results. The official ranking adds
up the finished tournaments; the live ranking also counts those being played."""
import re
from datetime import date

from psycopg2.extras import RealDictCursor

from db import FINAL_TOURNAMENTS, connection, fetch_all
from draw import score_winner

# rankings started afresh with the 2027 season; earlier tournaments never count
RANKING_START = date(2027, 1, 1)

# "2027 Ranking Points Tables", https://app.kenyapadelfederation.com/rules
MAIN_STAGES = ("R32", "R16", "QF", "SF", "F", "W")
BACK_STAGES = ("R16", "QF", "SF", "F", "W")
POINTS = {
    "2K": {
        "main": {1: (200, 400, 800, 1200, 1500, 2000), 2: (80, 160, 320, 480, 600, 800),
                 3: (32, 64, 128, 192, 240, 320), 4: (13, 26, 51, 77, 96, 128),
                 5: (5, 10, 20, 31, 38, 51)},
        "back": {1: (200, 320, 480, 600, 800), 2: (80, 128, 192, 240, 320),
                 3: (32, 51, 77, 96, 128), 4: (13, 20, 31, 38, 51),
                 5: (5, 8, 12, 15, 20)}},
    "5K": {
        "main": {1: (500, 1000, 2000, 3000, 3750, 5000),
                 2: (200, 400, 800, 1200, 1500, 2000), 3: (80, 160, 320, 480, 600, 800),
                 4: (32, 64, 128, 192, 240, 320), 5: (13, 26, 51, 77, 96, 128)},
        "back": {1: (500, 800, 1200, 1500, 2000), 2: (200, 320, 480, 600, 800),
                 3: (80, 128, 192, 240, 320), 4: (32, 51, 77, 96, 128),
                 5: (13, 20, 31, 38, 51)}},
    "10K": {
        "main": {1: (1000, 2000, 4000, 6000, 7500, 10000),
                 2: (400, 800, 1600, 2400, 3000, 4000),
                 3: (160, 320, 640, 960, 1200, 1600), 4: (64, 128, 256, 384, 480, 640),
                 5: (26, 51, 102, 154, 192, 256)},
        "back": {1: (1000, 1600, 2400, 3000, 4000), 2: (400, 640, 960, 1200, 1600),
                 3: (160, 256, 384, 480, 640), 4: (64, 102, 154, 192, 256),
                 5: (26, 41, 62, 77, 102)}},
}
STAGE_NAMES = {"R32": "Round of 32", "R16": "Round of 16", "QF": "Quarter-final",
               "SF": "Semi-final", "F": "Final", "W": "Winner"}


def level_class(name):
    """'M1 - Elite' -> ('men', 1), 'F3 - ...' -> ('women', 3), otherwise None."""
    m = re.match(r"\s*([MF])\s*([1-5])(?!\d)", name or "", re.I)
    return ("men" if m[1].upper() == "M" else "women", int(m[2])) if m else None


def stage_points(tier, level, draw, stage):
    stages = MAIN_STAGES if draw == "main" else BACK_STAGES
    return POINTS[tier][draw][level][stages.index(stage)]


def team_results(matches, tier, level):
    """{team_id: (points, stage reached)} for one category. A pair counts once it has
    a finished match, and gets the points of the best stage it reached, not a sum."""
    played, best = set(), {}
    for m in matches:
        if m["stage"] not in STAGE_NAMES or m["draw"] not in ("main", "back"):
            continue
        ids = m["team1_id"], m["team2_id"]
        winner = None
        if m["status"] == "finished":
            played.update(i for i in ids if i)
            if m["stage"] == "F":
                winner = {1: ids[0], 2: ids[1]}.get(score_winner(m["score"]))
        for i in ids:
            if not i:
                continue
            stage = "W" if i == winner else m["stage"]
            points = stage_points(tier, level, m["draw"], stage)
            label = STAGE_NAMES[stage] + (" (Back Draw)" if m["draw"] == "back" else "")
            # on equal points the Back Draw is the later stage
            if i not in best or (points, m["draw"] == "back") > best[i][:2]:
                best[i] = (points, m["draw"] == "back", label)
    return {i: (p, label) for i, (p, _, label) in best.items() if i in played}


def update_results(tournament_id):
    """Rebuilds the ranking points of one tournament from its matches."""
    with connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        # the lock makes two scores saved together count one after the other
        cur.execute("SELECT format, tier, kind, start_date FROM tournaments "
                    "WHERE id = %s FOR UPDATE", (tournament_id,))
        t = cur.fetchone()
        if not t:
            return
        rows = []
        if (t["kind"] == "tournament" and t["format"] == "kpf" and t["tier"] in POINTS
                and t["start_date"] >= RANKING_START):
            cur.execute(
                "SELECT m.level_id, l.name AS level_name, m.stage, m.draw, m.status, "
                "m.score, m.team1_id, m.team2_id, a.player1 AS a1, a.player2 AS a2, "
                "b.player1 AS b1, b.player2 AS b2 "
                "FROM matches m JOIN levels l ON l.id = m.level_id "
                "LEFT JOIN teams a ON a.id = m.team1_id "
                "LEFT JOIN teams b ON b.id = m.team2_id "
                "WHERE m.tournament_id = %s", (tournament_id,))
            levels, players = {}, {}
            for m in cur.fetchall():
                levels.setdefault((m["level_id"], m["level_name"]), []).append(m)
                players[m["team1_id"]] = (m["a1"], m["a2"])
                players[m["team2_id"]] = (m["b1"], m["b2"])
            for (lid, name), matches in levels.items():
                cls = level_class(name)
                if not cls:
                    continue
                for team, (points, reached) in team_results(matches, t["tier"],
                                                            cls[1]).items():
                    for player in players[team]:
                        rows.append((tournament_id, lid, cls[0],
                                     " ".join(player.split()), reached, points))
        cur.execute("DELETE FROM kpf_results WHERE tournament_id = %s", (tournament_id,))
        if rows:
            marks = ", ".join(["(%s, %s, %s, %s, %s, %s)"] * len(rows))
            cur.execute("INSERT INTO kpf_results (tournament_id, level_id, category, "
                        f"player, reached, points) VALUES {marks}",
                        [x for r in rows for x in r])


def ranked(results):
    """results: one row per player and category. Best result per tournament counts,
    tournaments add up, and equal points share a rank."""
    best = {}
    for r in results:
        key = r["player"].lower(), r["tournament_id"]
        if key not in best or r["points"] > best[key]["points"]:
            best[key] = r
    table = {}
    for (name, _), r in sorted(best.items(), key=lambda x: x[0][1]):
        row = table.setdefault(name, {"points": 0, "tournaments": 0, "gain": 0,
                                      "reached": []})
        row["player"] = r["player"]
        row["points"] += r["points"]
        row["tournaments"] += 1
        if not r["final"]:
            row["gain"] += r["points"]
            row["reached"].append(f"{r['level_name'].split(' - ')[0]} · {r['reached']}")
    rows = sorted(table.values(), key=lambda r: (-r["points"], r["player"].lower()))
    for i, r in enumerate(rows):
        r["rank"] = rows[i - 1]["rank"] if i and rows[i - 1]["points"] == r["points"] \
            else i + 1
    return rows


def live_ranking(category):
    """Ranking including tournaments still being played. 'move' is the number of
    places gained since the official ranking, or None for a new player."""
    results = fetch_all(
        "SELECT k.*, l.name AS level_name, "
        f"k.tournament_id IN ({FINAL_TOURNAMENTS}) AS final "
        "FROM kpf_results k JOIN levels l ON l.id = k.level_id WHERE k.category = %s",
        (category,))
    before = {r["player"].lower(): r["rank"]
              for r in ranked([r for r in results if r["final"]])}
    rows = ranked(results)
    for r in rows:
        old = before.get(r["player"].lower())
        r["move"] = None if old is None else old - r["rank"]
    return rows


def live_tournaments():
    """KPF tournaments that give points and are being played now."""
    return fetch_all(
        "SELECT t.id, t.name, t.tier FROM tournaments t WHERE t.kind = 'tournament' "
        "AND t.format = 'kpf' AND t.tier IS NOT NULL AND t.start_date >= %s "
        "AND (t.start_date <= (now() AT TIME ZONE 'Africa/Nairobi')::date "
        "  OR EXISTS (SELECT 1 FROM kpf_results k WHERE k.tournament_id = t.id)) "
        f"AND t.id NOT IN ({FINAL_TOURNAMENTS}) ORDER BY t.start_date", (RANKING_START,))

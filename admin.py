import re
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

from psycopg2 import Binary, errors as pg_errors
from flask import (Blueprint, abort, flash, redirect, render_template,
                   request, session, url_for)

from db import connection, fetch_all, run
from draw import finish_match, make_draw, parse_score
from images import image_type
from kpf import make_kpf_draw, record_result

admin = Blueprint("admin", __name__, url_prefix="/admin")
NAIROBI = ZoneInfo("Africa/Nairobi")


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@admin.app_context_processor
def _inject():
    return {"csrf_token": csrf_token, "news_categories": NEWS_CATEGORIES}


@admin.before_request
def guard():
    email = session.get("email")
    if not email:
        return redirect(url_for("dashboard", auth="login"))
    rows = fetch_all("SELECT is_admin FROM app_users WHERE email = %s", (email,))
    if not rows or not rows[0]["is_admin"]:
        abort(403)
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not secrets.compare_digest(sent, session.get("csrf", "")):
            abort(400)


def parse_pairs(text):
    """One pair per line: 'Player 1 / Player 2' or 'Player 1 / Player 2, 3' (3 = seed)."""
    out = []
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        seed = None
        if "," in raw:
            raw, s = raw.rsplit(",", 1)
            if not s.strip().isdigit():
                raise ValueError(f"Seed must be a number: {raw}")
            seed = int(s)
        if "/" not in raw:
            raise ValueError(f"Use 'Player 1 / Player 2': {raw}")
        p1, p2 = (x.strip() for x in raw.split("/", 1))
        if not p1 or not p2:
            raise ValueError(f"Both players are needed: {raw}")
        out.append((p1, p2, seed))
    return out


def level_info(lid):
    rows = fetch_all(
        "SELECT l.id, l.name, t.id AS tid, t.name AS tname, t.format, t.kind "
        "FROM levels l JOIN tournaments t ON t.id = l.tournament_id WHERE l.id = %s",
        (lid,))
    if not rows:
        abort(404)
    return rows[0]


def has_matches(lid):
    return bool(fetch_all("SELECT 1 FROM matches WHERE level_id = %s LIMIT 1", (lid,)))


def back(lid):
    return redirect(url_for("admin.level", lid=lid))


# ---------- tournaments ----------

KINDS = {"tournament": "Tournament", "americano": "Americano"}
FORMATS = {"groups": "Groups + knockout", "kpf": "KPF main + back draw"}
TIERS = ("2K", "5K", "10K")
STATUSES = {"live": "Live now", "upcoming": "Upcoming", "finished": "Finished"}
# starting points offered on the "new tournament" form
LEVEL_PRESETS = {
    "Club levels": ["Level 2.5 - 2.9", "Level 3 - 3.4", "Level 3.5 - 3.9",
                    "Level 4 - 4.4", "Level 4.5+", "Mixed Intermediate Advanced",
                    "Ladies Combo"],
    "KPF categories": ["M1 - Elite", "M2 - Advanced", "M3 - Intermediate / Advanced",
                       "M4 - Intermediate", "M5 - Developing", "F1 - Elite",
                       "F2 - Advanced", "F3 - Intermediate / Advanced",
                       "F4 - Intermediate", "F5 - Developing"],
}
TOUR_FIELDS = ("name", "kind", "format", "tier", "start_date", "end_date", "venue",
               "entry_fee", "image_url", "description")

TOUR_SQL = (
    "SELECT t.*, "
    "(SELECT count(*) FROM levels l WHERE l.tournament_id = t.id) AS levels, "
    "(SELECT count(*) FROM teams x JOIN levels l ON l.id = x.level_id "
    "   WHERE l.tournament_id = t.id) AS pairs, "
    "(SELECT count(*) FROM americano_players p JOIN levels l ON l.id = p.level_id "
    "   WHERE l.tournament_id = t.id) AS players, "
    "(SELECT count(*) FROM matches m WHERE m.tournament_id = t.id) AS matches, "
    "(SELECT count(*) FROM registrations r WHERE r.tournament_id = t.id) "
    "   AS registrations FROM tournaments t ")


def tour_status(t):
    now = datetime.now(NAIROBI).date()
    if t["start_date"] > now:
        return "upcoming"
    return "finished" if t["end_date"] < now else "live"


def get_tour(tid):
    rows = fetch_all(TOUR_SQL + "WHERE t.id = %s", (tid,))
    if not rows:
        abort(404)
    t = rows[0]
    t["status"] = tour_status(t)
    # changing these later would hide pairs or break an existing draw
    t["kind_locked"] = bool(t["pairs"] or t["players"] or t["matches"])
    t["format_locked"] = bool(t["matches"])
    return t


def clean_line(text):
    return " ".join(text.split())


def tour_form(tour=None):
    """Reads the tournament form; returns (values, error)."""
    v = {f: request.form.get(f, "").strip() for f in TOUR_FIELDS}
    v["name"] = clean_line(v["name"])
    if tour and tour["kind_locked"]:
        v["kind"] = tour["kind"]
    if tour and tour["format_locked"]:
        v["format"] = tour["format"]
    if v["kind"] == "americano":        # draw formats only apply to tournaments
        v["format"] = "groups"
    if v["format"] != "kpf":
        v["tier"] = ""
    if not v["name"]:
        return v, "The tournament needs a name."
    if len(v["name"]) > 120:
        return v, "Keep the name under 120 characters."
    if v["kind"] not in KINDS or v["format"] not in FORMATS:
        return v, "Pick a type and a format from the list."
    if v["tier"] and v["tier"] not in TIERS:
        return v, "Pick a KPF tier from the list."
    try:
        start = date.fromisoformat(v["start_date"])
        end = date.fromisoformat(v["end_date"])
    except ValueError:
        return v, "Enter a start and an end date."
    if end < start:
        return v, "The end date can't be before the start date."
    if v["image_url"]:
        if not v["image_url"].startswith(("https://", "http://", "/")):
            return v, "The poster link must start with https:// (or / for this site)."
        # the public pages put this link inside a CSS url('...')
        if any(c in v["image_url"] for c in "'\"()\\ \n\r\t"):
            return v, "The poster link can't contain spaces, quotes or brackets."
    return v, None


def poster_upload():
    """Reads the uploaded poster; returns ((data, mime) or None, error)."""
    f = request.files.get("poster")
    if not f or not f.filename:
        return None, None
    data = f.read()
    mime = image_type(data)
    if not mime:
        return None, "The poster must be a PNG, JPG, GIF or WebP image."
    return (data, mime), None


def save_poster(cur, upload):
    """Stores the image and returns its link on this site."""
    cur.execute("INSERT INTO posters (data, mime) VALUES (%s, %s) RETURNING id",
                (Binary(upload[0]), upload[1]))
    return url_for("poster", pid=cur.fetchone()[0])


def drop_poster(cur, url):
    """Deletes an uploaded poster once no tournament or news post uses it."""
    m = re.fullmatch(r"/poster/(\d+)", url or "")
    if m:
        cur.execute(
            "DELETE FROM posters WHERE id = %s "
            "AND NOT EXISTS (SELECT 1 FROM tournaments WHERE image_url = %s) "
            "AND NOT EXISTS (SELECT 1 FROM news WHERE image_url = %s)",
            (int(m[1]), url, url))


def tour_params(v):
    return tuple(v[f] or None for f in TOUR_FIELDS)


def parse_levels(text):
    """One category per line, keeping the order and skipping repeats."""
    out = {}
    for raw in text.splitlines():
        name = clean_line(raw)
        if len(name) > 80:
            raise ValueError(f"Keep category names under 80 characters: {name[:40]}…")
        if name:
            out.setdefault(name.lower(), name)
    return list(out.values())


def render_tour_form(**ctx):
    return render_template("admin/tournament_form.html", kinds=KINDS, formats=FORMATS,
                           tiers=TIERS, presets=LEVEL_PRESETS, **ctx)


@admin.route("/")
def index():
    tours = fetch_all(TOUR_SQL + "ORDER BY t.start_date DESC, t.id DESC")
    for t in tours:
        t["status"] = tour_status(t)
    return render_template("admin/index.html", tours=tours, kinds=KINDS,
                           formats=FORMATS, statuses=STATUSES,
                           q=request.args.get("q", "").strip()[:60])


@admin.route("/tournament/new", methods=["GET", "POST"])
def tour_add():
    if request.method == "GET":
        return render_tour_form(form={}, levels_text="")
    v, err = tour_form()
    upload, upload_err = poster_upload()
    err = err or upload_err
    levels_text = request.form.get("levels", "")
    levels = []
    if not err:
        try:
            levels = parse_levels(levels_text)
        except ValueError as e:
            err = str(e)
    if err:
        if upload:      # browsers don't keep a chosen file when the form reloads
            err += " Then choose the poster again."
        flash(err, "error")
        return render_tour_form(form=v, levels_text=levels_text)
    # one transaction: the tournament and its categories, or nothing
    with connection() as conn, conn.cursor() as cur:
        if upload:
            v["image_url"] = save_poster(cur, upload)
        cur.execute(f"INSERT INTO tournaments ({', '.join(TOUR_FIELDS)}) "
                    f"VALUES ({', '.join(['%s'] * len(TOUR_FIELDS))}) RETURNING id",
                    tour_params(v))
        tid = cur.fetchone()[0]
        for i, name in enumerate(levels, 1):
            cur.execute("INSERT INTO levels (tournament_id, name, sort_order) "
                        "VALUES (%s, %s, %s)", (tid, name, i))
    flash("Tournament created. It is now on the public site.", "ok")
    return redirect(url_for("admin.tour", tid=tid))


@admin.route("/tournament/<int:tid>")
def tour(tid):
    t = get_tour(tid)
    levels = fetch_all(
        "SELECT l.id, l.name, "
        "(SELECT count(*) FROM teams x WHERE x.level_id = l.id) AS pairs, "
        "(SELECT count(*) FROM americano_players p WHERE p.level_id = l.id) AS players, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status IN ('scheduled', 'live', 'finished')) AS total, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status = 'finished') AS done "
        "FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order, l.id", (tid,))
    return render_template("admin/tournament.html", tour=t, levels=levels,
                           kinds=KINDS, formats=FORMATS, statuses=STATUSES)


@admin.route("/tournament/<int:tid>/edit", methods=["GET", "POST"])
def tour_edit(tid):
    t = get_tour(tid)
    if request.method == "GET":
        return render_tour_form(tour=t, form=t)
    v, err = tour_form(t)
    upload, upload_err = poster_upload()
    err = err or upload_err
    if err:
        if upload:      # browsers don't keep a chosen file when the form reloads
            err += " Then choose the poster again."
        flash(err, "error")
        return render_tour_form(tour=t, form=v)
    with connection() as conn, conn.cursor() as cur:
        if upload:
            v["image_url"] = save_poster(cur, upload)
        cur.execute(
            f"UPDATE tournaments SET {', '.join(f + ' = %s' for f in TOUR_FIELDS)} "
            "WHERE id = %s", tour_params(v) + (tid,))
        if v["image_url"] != t["image_url"]:
            drop_poster(cur, t["image_url"])
    flash("Tournament updated.", "ok")
    return redirect(url_for("admin.tour", tid=tid))


@admin.post("/tournament/<int:tid>/delete")
def tour_delete(tid):
    t = get_tour(tid)
    # deleting cascades, so never take entries, payments or results with it
    if t["pairs"] or t["players"] or t["matches"] or t["registrations"]:
        flash("This tournament has pairs, players, matches or registrations, "
              "so it can't be deleted.", "error")
        return redirect(url_for("admin.tour", tid=tid))
    with connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM tournaments WHERE id = %s", (tid,))
        drop_poster(cur, t["image_url"])
    flash(f"Deleted {t['name']}.", "ok")
    return redirect(url_for("admin.index"))


# ---------- categories ----------

@admin.post("/tournament/<int:tid>/levels/add")
def levels_add(tid):
    get_tour(tid)
    try:
        names = parse_levels(request.form.get("levels", ""))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("admin.tour", tid=tid))
    have = fetch_all("SELECT name, sort_order FROM levels WHERE tournament_id = %s", (tid,))
    taken = {r["name"].lower() for r in have}
    new = [n for n in names if n.lower() not in taken]
    if not new:
        flash("Nothing to add: enter at least one new category.", "error")
        return redirect(url_for("admin.tour", tid=tid))
    start = max((r["sort_order"] for r in have), default=0) + 1
    with connection() as conn, conn.cursor() as cur:
        for i, name in enumerate(new, start):
            cur.execute("INSERT INTO levels (tournament_id, name, sort_order) "
                        "VALUES (%s, %s, %s)", (tid, name, i))
    flash(f"Added {len(new)} categor{'y' if len(new) == 1 else 'ies'}.", "ok")
    return redirect(url_for("admin.tour", tid=tid))


@admin.post("/level/<int:lid>/rename")
def level_rename(lid):
    info = level_info(lid)
    name = clean_line(request.form.get("name", ""))
    if not name or len(name) > 80:
        flash("A category needs a name of up to 80 characters.", "error")
    elif fetch_all("SELECT 1 FROM levels WHERE tournament_id = %s AND id <> %s "
                   "AND lower(name) = lower(%s)", (info["tid"], lid, name)):
        flash("Another category already has that name.", "error")
    else:
        try:
            with connection() as conn, conn.cursor() as cur:
                cur.execute("UPDATE levels SET name = %s WHERE id = %s", (name, lid))
                # registrations store the category by name
                cur.execute("UPDATE registrations SET level_name = %s "
                            "WHERE tournament_id = %s AND level_name = %s",
                            (name, info["tid"], info["name"]))
            flash("Category renamed.", "ok")
        except pg_errors.UniqueViolation:
            flash("Another category already has that name.", "error")
    return redirect(url_for("admin.tour", tid=info["tid"]))


@admin.post("/level/<int:lid>/delete")
def level_delete(lid):
    info = level_info(lid)
    if fetch_all(
            "SELECT 1 FROM teams WHERE level_id = %s "
            "UNION ALL SELECT 1 FROM matches WHERE level_id = %s "
            "UNION ALL SELECT 1 FROM americano_players WHERE level_id = %s "
            "UNION ALL SELECT 1 FROM registrations WHERE tournament_id = %s "
            "  AND level_name = %s LIMIT 1", (lid, lid, lid, info["tid"], info["name"])):
        flash("That category has pairs, players, matches or registrations, "
              "so it can't be deleted.", "error")
    else:
        run("DELETE FROM levels WHERE id = %s", (lid,))
        flash("Category deleted.", "ok")
    return redirect(url_for("admin.tour", tid=info["tid"]))


@admin.route("/level/<int:lid>")
def level(lid):
    info = level_info(lid)
    teams = fetch_all("SELECT * FROM teams WHERE level_id = %s ORDER BY "
                      "seed NULLS LAST, player1", (lid,))
    matches = fetch_all(
        "SELECT * FROM match_details WHERE level_id = %s ORDER BY draw, "
        "array_position(ARRAY['group','R32','R16','QF','SF','F']::text[], stage::text), "
        "length(slot), slot, id", (lid,))
    for m in matches:
        m["when_input"] = (m["scheduled_at"].astimezone(NAIROBI)
                           .strftime("%Y-%m-%dT%H:%M") if m["scheduled_at"] else "")
        m["ready"] = bool(m["team1_id"] and m["team2_id"])
    return render_template("admin/level.html", info=info, teams=teams,
                           matches=matches, drawn=bool(matches))


# ---------- pairs ----------

@admin.post("/level/<int:lid>/teams/add")
def teams_add(lid):
    level_info(lid)
    if has_matches(lid):
        flash("A draw already exists. Reset the draw before adding pairs.", "error")
        return back(lid)
    try:
        pairs = parse_pairs(request.form.get("pairs", ""))
    except ValueError as e:
        flash(str(e), "error")
        return back(lid)
    if not pairs:
        flash("Nothing to add.", "error")
        return back(lid)
    # one transaction: either every pair is added or none
    with connection() as conn, conn.cursor() as cur:
        for p1, p2, seed in pairs:
            cur.execute("INSERT INTO teams (level_id, player1, player2, seed) "
                        "VALUES (%s, %s, %s, %s)", (lid, p1, p2, seed))
    flash(f"Added {len(pairs)} pair(s).", "ok")
    return back(lid)


@admin.post("/team/<int:tid>/edit")
def team_edit(tid):
    rows = fetch_all("SELECT level_id FROM teams WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    p1 = request.form.get("player1", "").strip()
    p2 = request.form.get("player2", "").strip()
    seed = request.form.get("seed", "").strip()
    if not p1 or not p2 or (seed and not seed.isdigit()):
        flash("Both players are needed, and the seed must be a number.", "error")
    else:
        run("UPDATE teams SET player1 = %s, player2 = %s, seed = %s WHERE id = %s",
            (p1, p2, int(seed) if seed else None, tid))
        flash("Pair updated.", "ok")
    return back(rows[0]["level_id"])


@admin.post("/team/<int:tid>/delete")
def team_delete(tid):
    rows = fetch_all("SELECT level_id FROM teams WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    lid = rows[0]["level_id"]
    if has_matches(lid):
        flash("A draw already exists. Reset the draw before removing a pair.", "error")
    else:
        run("DELETE FROM teams WHERE id = %s", (tid,))
        flash("Pair removed.", "ok")
    return back(lid)


# ---------- draw ----------

@admin.post("/level/<int:lid>/draw")
def draw_make(lid):
    info = level_info(lid)
    try:
        if info["format"] == "kpf":
            make_kpf_draw(lid)
        else:
            make_draw(lid, request.form.get("groups", type=int) or 4)
        flash("Draw created.", "ok")
    except Exception as e:                      # shows the real reason on the page
        flash(f"Could not make the draw: {e}", "error")
    return back(lid)


@admin.post("/level/<int:lid>/reset")
def draw_reset(lid):
    level_info(lid)
    if fetch_all("SELECT 1 FROM matches WHERE level_id = %s AND status = 'finished' "
                 "LIMIT 1", (lid,)):
        flash("Scores have been entered, so the draw can't be reset.", "error")
    else:
        run("DELETE FROM matches WHERE level_id = %s", (lid,))
        flash("Draw reset. You can now edit pairs.", "ok")
    return back(lid)


# ---------- matches ----------

def get_match(mid):
    rows = fetch_all(
        "SELECT m.id, m.level_id, m.team1_id, m.team2_id, t.format "
        "FROM matches m JOIN tournaments t ON t.id = m.tournament_id WHERE m.id = %s",
        (mid,))
    if not rows:
        abort(404)
    return rows[0]


@admin.post("/match/<int:mid>/score")
def match_score(mid):
    m = get_match(mid)
    score = request.form.get("score", "").strip()
    try:
        if not (m["team1_id"] and m["team2_id"]):
            raise ValueError("Both pairs must be known first")
        s1, s2, g1, g2 = parse_score(score)
        if (s1, g1) == (s2, g2):
            raise ValueError("That score has no winner. Use e.g. 6-4 3-6 10-8")
        if m["format"] == "kpf":
            record_result(mid, score)
        else:
            finish_match(mid, score)
        flash("Score saved.", "ok")
    except Exception as e:
        flash(f"Score not saved: {e}", "error")
    return back(m["level_id"])


@admin.post("/match/<int:mid>/schedule")
def match_schedule(mid):
    m = get_match(mid)
    court = request.form.get("court", "").strip() or None
    when = request.form.get("when", "").strip()
    run("UPDATE matches SET court = %s, scheduled_at = %s WHERE id = %s",
        (court, (when + "+03") if when else None, mid))
    flash("Court and time saved.", "ok")
    return back(m["level_id"])


# ---------- news ----------

NEWS_FIELDS = ("title", "body", "image_url", "link_url", "category")
NEWS_CATEGORIES = {"announcement": "Announcement", "match-report": "Match report",
                   "tournament": "Tournament", "fip": "FIP update",
                   "general": "General"}


def news_form():
    """Reads the post form; returns (values, error)."""
    v = {f: request.form.get(f, "").strip() for f in NEWS_FIELDS}
    if not v["title"] or not v["body"]:
        return v, "A post needs a title and some text."
    if v["category"] not in NEWS_CATEGORIES:
        return v, "Pick a category."
    if len(v["title"]) > 150:
        return v, "Keep the title under 150 characters."
    for f in ("image_url", "link_url"):
        # only web links or site paths: blocks javascript: and data: URLs
        if v[f] and not v[f].startswith(("https://", "http://", "/")):
            return v, "Links must start with https:// (or / for a page on this site)."
    return v, None


def get_post(nid):
    rows = fetch_all("SELECT * FROM news WHERE id = %s", (nid,))
    if not rows:
        abort(404)
    return rows[0]


@admin.route("/news")
def news():
    posts = fetch_all("SELECT * FROM news ORDER BY created_at DESC, id DESC")
    return render_template("admin/news.html", posts=posts, post=None)


@admin.post("/news/add")
def news_add():
    v, err = news_form()
    if err:
        flash(err, "error")
        posts = fetch_all("SELECT * FROM news ORDER BY created_at DESC, id DESC")
        return render_template("admin/news.html", posts=posts, post=None, form=v)
    run("INSERT INTO news (title, body, image_url, link_url, category) "
        "VALUES (%s, %s, %s, %s, %s)",
        (v["title"], v["body"], v["image_url"] or None, v["link_url"] or None,
         v["category"]))
    flash("Post published.", "ok")
    return redirect(url_for("admin.news"))


@admin.route("/news/<int:nid>/edit", methods=["GET", "POST"])
def news_edit(nid):
    post = get_post(nid)
    if request.method == "GET":
        return render_template("admin/news.html", posts=None, post=post, form=post)
    v, err = news_form()
    if err:
        flash(err, "error")
        return render_template("admin/news.html", posts=None, post=post, form=v)
    run("UPDATE news SET title = %s, body = %s, image_url = %s, link_url = %s, "
        "category = %s WHERE id = %s",
        (v["title"], v["body"], v["image_url"] or None, v["link_url"] or None,
         v["category"], nid))
    flash("Post updated.", "ok")
    return redirect(url_for("admin.news"))


@admin.post("/news/<int:nid>/delete")
def news_delete(nid):
    get_post(nid)
    run("DELETE FROM news WHERE id = %s", (nid,))
    flash("Post deleted.", "ok")
    return redirect(url_for("admin.news"))

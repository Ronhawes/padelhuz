import secrets
from zoneinfo import ZoneInfo

from flask import (Blueprint, abort, flash, redirect, render_template,
                   request, session, url_for)

from db import connection, fetch_all, run
from draw import finish_match, make_draw, parse_score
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
        "SELECT l.id, l.name, t.id AS tid, t.name AS tname, t.format "
        "FROM levels l JOIN tournaments t ON t.id = l.tournament_id WHERE l.id = %s",
        (lid,))
    if not rows:
        abort(404)
    return rows[0]


def has_matches(lid):
    return bool(fetch_all("SELECT 1 FROM matches WHERE level_id = %s LIMIT 1", (lid,)))


def back(lid):
    return redirect(url_for("admin.level", lid=lid))


@admin.route("/")
def index():
    tours = fetch_all("SELECT * FROM tournaments ORDER BY start_date DESC")
    for t in tours:
        t["levels"] = fetch_all(
            "SELECT l.id, l.name, (SELECT count(*) FROM teams x WHERE x.level_id = l.id) "
            "AS teams FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order",
            (t["id"],))
    return render_template("admin/index.html", tours=tours)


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

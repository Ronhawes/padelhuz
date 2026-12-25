from dotenv import load_dotenv
load_dotenv(override=True)

import os
import re
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import psycopg2
from authlib.integrations.flask_client import OAuth
from flask import (Flask, Response, abort, flash, redirect, render_template,
                   request, session, url_for)
from db import (OFFICIAL_RANKING, auto_link, check_login_email, create_user, delete_account,
                ensure_americano_columns, ensure_kpf_results_table,
                ensure_news_table, ensure_posters_table,
                ensure_profile_columns, fetch_all,
                get_avatar, get_my_ranking, get_user, google_user, latest_news,
                link_ranking, run, search_rankings, set_avatar, unlink_ranking,
                update_profile, username_taken)
from draw import group_standings, parse_score, score_winner, tournament_standings
from kpf import BACK_STAGES, STAGES
from admin import LEVEL_PRESETS, admin
from americano import leaderboard
from clubs import CLUB_CITIES, CLUBS
from images import image_type
from ranking import live_ranking, live_tournaments

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"]
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# 3 MB images (profile photos, posters) plus room for the other form fields
app.config["MAX_CONTENT_LENGTH"] = 3 * 1024 * 1024 + 64 * 1024
app.register_blueprint(admin)
TZ = ZoneInfo("Africa/Nairobi")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

oauth = OAuth(app)
oauth.register(
    name="google",
    client_id=os.environ.get("GOOGLE_CLIENT_ID"),
    client_secret=os.environ.get("GOOGLE_CLIENT_SECRET"),
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)

RULES = ("Groups + knockout · 1 set to 6 · at 5-5 play to 7 · "
         "at 6-6 tie-break (7 points) · advantage at deuce")
# used when a tournament has no levels in the database yet
DEFAULT_LEVELS = LEVEL_PRESETS["Club levels"]
TSHIRT_SIZES = ["XS", "S", "M", "L", "XL", "XXL"]
PHONE_RE = re.compile(r"^\+?[\d\s-]{9,16}$")
LEVEL_COLORS = ["#4caf50", "#3b82f6", "#a855f7", "#f97316",
                "#ef4444", "#14b8a6", "#ec4899"]


# ---------- helpers ----------
def today():
    return datetime.now(TZ).date()


def fmt_range(s, e):
    if s == e:
        return f"{s.day} {s.strftime('%b %Y')}"
    if s.month == e.month and s.year == e.year:
        return f"{s.day}–{e.day} {e.strftime('%b %Y')}"
    return f"{s.day} {s.strftime('%b')} – {e.day} {e.strftime('%b %Y')}"


app.jinja_env.globals["fmt_range"] = fmt_range


def ago(dt):
    s = int((datetime.now(dt.tzinfo) - dt).total_seconds())
    if s < 60:
        return "just now"
    m = s // 60
    if m < 60:
        return f"{m}m ago"
    h = m // 60
    if h < 24:
        return f"{h}h ago"
    return f"{h // 24}d ago"


app.jinja_env.globals["ago"] = ago


def registration_open(tour):
    return bool(tour) and tour["start_date"] > today()


app.jinja_env.globals["registration_open"] = registration_open


@app.context_processor
def inject_globals():
    args = {k: v for k, v in request.args.items() if k != "auth"}
    qs = urlencode(args)
    auth = request.args.get("auth")
    return dict(user=session.get("user"),
                avatar_v=session.get("avatar_v", 0),
                current_url=request.path + ("?" + qs if qs else ""),
                auth_open=auth if auth in ("login", "signup") else "",
                year=today().year, members=get_members)


def get_members():
    """Accounts for the members strip above the footer: id, display name and
    photo version only (never emails). Called from the template, so the query
    only runs on pages that render the strip."""
    return fetch_all(
        "SELECT id, COALESCE(NULLIF(name, ''), 'Player') AS name, "
        "avatar IS NOT NULL AS has_avatar, COALESCE(avatar_v, 0) AS avatar_v "
        "FROM app_users ORDER BY id DESC LIMIT 60")


def safe_next(url):
    if url and url.startswith("/") and not url.startswith("//") \
            and "\\" not in url:
        return url
    return url_for("dashboard")


def back_to(url, view, msg):
    flash(msg)
    return redirect(f"{url}{'&' if '?' in url else '?'}auth={view}")


def get_featured():
    """Tournament (not Americano) to feature: from 3 days before its start
    until it ends, otherwise the next one, otherwise the most recent."""
    t = today()
    rows = fetch_all(
        "SELECT * FROM tournaments WHERE kind = 'tournament' "
        "AND %s BETWEEN start_date - 3 AND end_date "
        "ORDER BY start_date LIMIT 1", (t,))
    if rows:
        return rows[0], ("live" if rows[0]["start_date"] <= t else "soon")
    rows = fetch_all(
        "SELECT * FROM tournaments WHERE kind = 'tournament' AND start_date > %s "
        "ORDER BY start_date LIMIT 1", (t,))
    if rows:
        return rows[0], "next"
    rows = fetch_all("SELECT * FROM tournaments WHERE kind = 'tournament' "
                     "ORDER BY start_date DESC LIMIT 1")
    if rows:
        return rows[0], "past"
    return None, None


@app.template_filter("date_ke")
def date_ke(dt, fmt="%d %b %Y"):
    """Formats a timestamp in Nairobi time, e.g. 22 Dec 2026."""
    return dt.astimezone(TZ).strftime(fmt)


def localize(m):
    local = m["scheduled_at"].astimezone(TZ)
    m["time"] = local.strftime("%H:%M")
    m["when"] = local.strftime("%a %d %b, %H:%M")
    m["day"] = local.date()
    return m


def final_podium(f):
    """(winner, runner-up) names from a finished final, else None."""
    if not f or f["status"] != "finished" or not (f["team1_id"] and f["team2_id"]):
        return None
    w = score_winner(f["score"])
    if w == 1:
        return f["team1"], f["team2"]
    if w == 2:
        return f["team2"], f["team1"]
    return None


def group_by_day(matches):
    days = {}
    for m in matches:
        localize(m)
        days.setdefault(m["day"], []).append(m)
    return list(days.items())


@app.errorhandler(psycopg2.Error)
def db_error(e):
    print(e)
    return "Database error. Check DATABASE_URL in your .env file.", 500


# ---------- login rate limiting ----------
MAX_FAILS = 5
LOCKOUT = 15 * 60  # seconds
_fails = {}  # (ip, email) -> list of failure times
_fails_lock = threading.Lock()


def _recent_fails(key):
    cutoff = time.time() - LOCKOUT
    with _fails_lock:
        times = [t for t in _fails.get(key, []) if t > cutoff]
        if times:
            _fails[key] = times
        else:
            _fails.pop(key, None)
        return len(times)


def _record_fail(key):
    with _fails_lock:
        _fails.setdefault(key, []).append(time.time())


# ---------- accounts ----------
def log_in(u):
    session.clear()  # fresh session on login
    session["user"] = u["name"] or u["username"] or u["email"]
    session["email"] = u["email"]
    session["avatar_v"] = u.get("avatar_v") or 0
    session["is_admin"] = bool(u.get("is_admin"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return redirect(url_for("dashboard", auth="login"))
    nxt = safe_next(request.form.get("next"))
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    key = (request.remote_addr, email)
    if not email or not password:
        return back_to(nxt, "login", "Enter your email and password.")
    if _recent_fails(key) >= MAX_FAILS:
        return back_to(nxt, "login",
                       "Too many failed attempts. Try again in 15 minutes.")
    try:
        u = check_login_email(email, password)
    except psycopg2.Error as e:
        print(e)
        return back_to(nxt, "login", "Database error. Try again.")
    if not u:
        _record_fail(key)
        return back_to(nxt, "login", "Invalid email or password.")
    with _fails_lock:
        _fails.pop(key, None)
    log_in(u)
    return redirect(nxt)


@app.post("/signup")
def signup():
    nxt = safe_next(request.form.get("next"))
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not name or not EMAIL_RE.match(email):
        return back_to(nxt, "signup", "Enter your name and a valid email.")
    if len(password) < 8:
        return back_to(nxt, "signup", "Password must be at least 8 characters.")
    try:
        if get_user(email):
            return back_to(nxt, "signup",
                           "An account with this email already exists.")
        create_user(name, email, password)
        u = get_user(email)
    except psycopg2.Error as e:
        print(e)
        return back_to(nxt, "signup", "Database error. Try again.")
    try:  # the account exists by now; a failed link shouldn't block sign-up
        auto_link(email, name)
    except psycopg2.Error as e:
        print(e)
    log_in(u)
    return redirect(nxt)


@app.route("/auth/google")
def google_login():
    nxt = safe_next(request.args.get("next"))
    if not os.environ.get("GOOGLE_CLIENT_ID"):
        return back_to(nxt, "login", "Google sign-in isn't set up yet.")
    session["next"] = nxt
    session["google_signup"] = request.args.get("mode") == "signup"
    return oauth.google.authorize_redirect(
        url_for("google_callback", _external=True))


@app.route("/auth/google/callback")
def google_callback():
    nxt = safe_next(session.pop("next", None))
    signing_up = session.pop("google_signup", False)
    try:
        token = oauth.google.authorize_access_token()
    except Exception as e:
        print(e)
        return back_to(nxt, "login", "Google sign-in was cancelled or failed.")
    info = token.get("userinfo") or {}
    email = (info.get("email") or "").lower()
    if not email or not info.get("email_verified"):
        return back_to(nxt, "login", "Your Google email isn't verified.")
    try:
        # logging in never creates an account, so a deleted one stays deleted
        if not signing_up and not get_user(email):
            return back_to(nxt, "signup", "No account uses that Google email. "
                                          "Sign up to create one.")
        u, created = google_user(email, info.get("name") or email.split("@")[0])
        if created:
            auto_link(email, u["name"] or "")
    except psycopg2.Error as e:
        print(e)
        return back_to(nxt, "login", "Database error. Try again.")
    log_in(u)
    return redirect(nxt)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("dashboard"))


try:  # adds the profile photo columns if they're missing
    ensure_profile_columns()
except psycopg2.Error as e:
    print("Couldn't update app_users columns:", e)

try:
    ensure_news_table()
except psycopg2.Error as e:
    print("Couldn't create the news table:", e)

try:
    ensure_posters_table()
except psycopg2.Error as e:
    print("Couldn't create the posters table:", e)

try:
    ensure_americano_columns()
except psycopg2.Error as e:
    print("Couldn't add the Americano columns:", e)

try:
    ensure_kpf_results_table()
except psycopg2.Error as e:
    print("Couldn't create the KPF results table:", e)


# ---------- public pages ----------
KINDS = {"tournament": "tournaments", "americano": "americanos"}


@app.route("/")
def dashboard():
    kind = request.args.get("k", "tournament")
    if kind not in KINDS:
        kind = "tournament"
    tour, phase = get_featured()
    days_until = (tour["start_date"] - today()).days if tour else None
    if kind == "americano":
        # an Americano happening today belongs in the "upcoming" row
        upcoming = fetch_all(
            "SELECT * FROM tournaments WHERE kind = 'americano' "
            "AND end_date >= %s ORDER BY start_date LIMIT 12", (today(),))
    else:
        upcoming = fetch_all(
            # includes the featured tournament, even once it has started
            "SELECT * FROM tournaments WHERE kind = %s "
            "AND (start_date > %s OR id = %s) ORDER BY start_date LIMIT 12",
            (kind, today(), tour["id"] if tour and phase != "past" else 0))
    past = fetch_all(
        "SELECT * FROM tournaments WHERE kind = %s AND end_date < %s "
        "ORDER BY end_date DESC LIMIT 12", (kind, today()))
    comments = fetch_all(
        "SELECT name, body, created_at FROM comments "
        "ORDER BY created_at DESC LIMIT 20")
    my_rank = get_my_ranking(session["email"]) if session.get("email") else None
    news = latest_news()
    fan = "hero.jpeg"  # picture in the comments section
    return render_template("dashboard.html", active="home", tour=tour,
                           phase=phase, days_until=days_until,
                           upcoming=upcoming, past=past, comments=comments,
                           my_rank=my_rank, fan=fan, today=today(),
                           kind=kind, kind_label=KINDS[kind],
                           clubs=CLUBS, club_cities=CLUB_CITIES, news=news)


@app.route("/search")
def search():
    """Tournaments and players matching ?q=, as a fragment for the home page."""
    q = " ".join(request.args.get("q", "").split())[:60]
    if len(q) < 2:
        return ""
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    tours = fetch_all(
        "SELECT * FROM tournaments WHERE name ILIKE %s OR venue ILIKE %s "
        "ORDER BY start_date DESC LIMIT 8", (like, like))
    rows = fetch_all(
        "SELECT p.player, p.partner, l.id AS level_id, l.name AS level, "
        "       t.id AS tid, t.name AS tournament, t.start_date "
        "FROM (SELECT level_id, player1 AS player, player2 AS partner FROM teams "
        "      UNION ALL "
        "      SELECT level_id, player2, player1 FROM teams) p "
        "JOIN levels l ON l.id = p.level_id "
        "JOIN tournaments t ON t.id = l.tournament_id "
        "WHERE p.player ILIKE %s "
        "ORDER BY lower(p.player), t.start_date DESC LIMIT 40", (like,))
    ranks = fetch_all(
        f"SELECT player, category, rank, points, tournaments FROM ({OFFICIAL_RANKING}) r "
        "WHERE player ILIKE %s ORDER BY rank, player LIMIT 20", (like,))
    players = {}  # name -> {"name", "ranks", "plays"}, one entry per player
    for r in ranks:
        key = " ".join(r["player"].lower().split())
        players.setdefault(key, {"name": r["player"].strip(), "ranks": [],
                                 "plays": []})["ranks"].append(r)
    for r in rows:
        key = " ".join(r["player"].lower().split())
        players.setdefault(key, {"name": r["player"].strip().title(),
                                 "ranks": [], "plays": []})["plays"].append(r)
    return render_template("search_results.html", q=q, tours=tours,
                           players=list(players.values())[:10], today=today())


@app.post("/comment")
def comment():
    email = session.get("email")
    if not email:
        return redirect(url_for("dashboard", auth="login"))
    body = " ".join(request.form.get("body", "").split())[:280]
    if body:
        recent = fetch_all(
            "SELECT 1 FROM comments WHERE user_email = %s "
            "AND created_at > now() - interval '15 seconds'", (email,))
        if not recent:  # one comment per 15 seconds
            run("INSERT INTO comments (user_email, name, body) VALUES (%s, %s, %s)",
                (email, session.get("user") or "Fan", body))
    return redirect(url_for("dashboard") + "#comments")


@app.route("/dashboard")
def dashboard_old():
    return redirect(url_for("dashboard"))


@app.route("/schedule")
def schedule():
    tid = request.args.get("t", type=int)
    tour = None
    if tid:
        rows = fetch_all("SELECT * FROM tournaments WHERE id = %s", (tid,))
        tour = rows[0] if rows else None
    if tour is None:
        tour, _ = get_featured()

    to_play, played = schedule_data(tour)
    return render_template("schedule.html", active="schedule", tour=tour,
                           to_play=to_play, played=played)


def schedule_data(tour):
    """(matches to play, matches played), each grouped by day."""
    if not tour:
        return [], []
    rows = fetch_all(
        "SELECT * FROM match_details WHERE tournament_id = %s "
        "AND scheduled_at IS NOT NULL ORDER BY scheduled_at", (tour["id"],))
    return (group_by_day([m for m in rows if m["status"] != "finished"]),
            group_by_day([m for m in reversed(rows) if m["status"] == "finished"]))


def now_data():
    live = fetch_all(
        "SELECT m.*, t.name AS tournament FROM match_details m "
        "JOIN tournaments t ON t.id = m.tournament_id "
        "WHERE m.status = 'live' ORDER BY m.scheduled_at")
    coming = fetch_all(
        "SELECT m.*, t.name AS tournament FROM match_details m "
        "JOIN tournaments t ON t.id = m.tournament_id "
        "WHERE m.status = 'scheduled' AND m.scheduled_at >= now() "
        "ORDER BY m.scheduled_at LIMIT 5")
    for m in live + coming:
        if m["scheduled_at"]:
            localize(m)
    return live, coming


@app.route("/now")
def now():
    live, coming = now_data()
    tour, _ = get_featured()
    return render_template("now.html", active="now", live=live, coming=coming,
                           tour=tour)


@app.route("/popup/schedule/<int:tid>")
def popup_schedule(tid):
    rows = fetch_all("SELECT * FROM tournaments WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    to_play, played = schedule_data(rows[0])
    return render_template("popup_schedule.html", tour=rows[0],
                           to_play=to_play, played=played)


@app.route("/popup/now")
def popup_now():
    live, coming = now_data()
    return render_template("popup_now.html", live=live, coming=coming)


@app.route("/standing")
def standing():
    cat = request.args.get("c", "men")
    if cat not in ("men", "women"):
        cat = "men"
    live_tours = live_tournaments()
    # while a KPF tournament is on, the live ranking is what people come to see
    view = request.args.get("v", "live" if live_tours else "official")
    if view == "live" and live_tours:
        return render_template("standing.html", active="standing", cat=cat, view="live",
                               rows=live_ranking(cat), live_tours=live_tours)
    rows = fetch_all(
        f"SELECT rank, player, tournaments, points, updated_on FROM ({OFFICIAL_RANKING}) r "
        "WHERE category = %s ORDER BY rank, player", (cat,))
    updated = max((r["updated_on"] for r in rows), default=None)
    return render_template("standing.html", active="standing", cat=cat,
                           rows=rows, updated=updated, view="official",
                           live_tours=live_tours)


@app.route("/results/<int:tid>")
def results(tid):
    """Results for one tournament, loaded into the home page's Results popup."""
    rows = fetch_all("SELECT * FROM tournaments WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    lid = request.args.get("l", type=int)
    if lid:
        return results_level(rows[0], lid)
    levels = fetch_all(
        "SELECT l.id, l.name, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status = 'finished') AS done, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id) AS total "
        "FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order", (tid,))
    finals = {m["level_id"]: m for m in fetch_all(
        "SELECT * FROM match_details WHERE tournament_id = %s AND slot = 'F'",
        (tid,))}
    need = any(not final_podium(finals.get(l["id"])) for l in levels)
    all_st = tournament_standings(tid) if need else {}
    for i, l in enumerate(levels):
        l["color"] = LEVEL_COLORS[i % len(LEVEL_COLORS)]
        l["podium"] = final_podium(finals.get(l["id"]))
        l["leaders"] = [] if l["podium"] else [
            (g, rs[0]["team"]) for g, rs in all_st.get(l["id"], {}).items() if rs]
    return render_template("results.html", tour=rows[0], levels=levels)


KO_ROUNDS = [("Round of 16", "R16-"), ("Quarter-finals", "QF"),
             ("Semi-finals", "SF"), ("Final", "F")]


def results_level(tour, lid):
    """One level's podium, group tables and knockout results, for the popup."""
    lv = fetch_all("SELECT id, name FROM levels WHERE id = %s AND tournament_id = %s",
                   (lid, tour["id"]))
    if not lv:
        abort(404)
    ko = fetch_all(
        "SELECT * FROM match_details WHERE level_id = %s AND stage <> 'group' "
        "AND team1_id IS NOT NULL AND team2_id IS NOT NULL ORDER BY id", (lid,))
    rounds = []
    for title, prefix in KO_ROUNDS:
        ms = [m for m in ko if (m["slot"] == "F" if prefix == "F"
                                else (m["slot"] or "").startswith(prefix))]
        if ms:
            rounds.append((title, ms))
    final = next((m for m in ko if m["slot"] == "F"), None)
    return render_template("results_level.html", tour=tour, level=lv[0],
                           standings=group_standings(lid), rounds=rounds,
                           podium=final_podium(final))


def americano_rules(tour):
    team = tour.get("am_mode") == "team"
    parts = ["Team Americano" if team else "Americano",
             "partners stay together" if team else "partners change every round"]
    if tour.get("am_points"):
        parts.append(f"{tour['am_points']} points per match")
    if tour.get("am_courts"):
        parts.append(f"{tour['am_courts']} court{'s' if tour['am_courts'] > 1 else ''}")
    parts += ["serve changes every 4 points",
              "ranked by total points, then wins, then point difference"]
    return " · ".join(parts)


def americano_view(tour):
    levels = fetch_all(
        "SELECT l.*, "
        "(SELECT count(*) FROM americano_players p WHERE p.level_id = l.id) AS players, "
        "(SELECT count(*) FROM americano_matches m WHERE m.level_id = l.id "
        "   AND m.score_a IS NOT NULL) AS done, "
        "(SELECT count(*) FROM americano_matches m WHERE m.level_id = l.id) AS total "
        "FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order", (tour["id"],))
    for i, l in enumerate(levels):
        l["color"] = LEVEL_COLORS[i % len(LEVEL_COLORS)]

    level_id = request.args.get("l", type=int)
    view = request.args.get("v", "board")
    if view not in ("board", "rounds"):
        view = "board"
    current = next((l for l in levels if l["id"] == level_id), None)

    board, rounds = [], []
    team = tour.get("am_mode") == "team"
    if current:
        players = fetch_all("SELECT * FROM americano_players WHERE level_id = %s",
                            (current["id"],))
        matches = fetch_all("SELECT * FROM americano_match_details WHERE level_id = %s "
                            "ORDER BY round_no, id", (current["id"],))
        board = leaderboard(players, matches, team)
        by_round = {}
        for m in matches:
            by_round.setdefault(m["round_no"], []).append(m)
        rounds = list(by_round.items())

    return render_template("americano.html", active="home", tour=tour,
                           levels=levels, current=current, view=view,
                           board=board, rounds=rounds, rules=americano_rules(tour),
                           team=team)


KPF_TITLES = {"R32": "Round of 32", "R16": "Round of 16", "QF": "Quarter-finals",
              "SF": "Semi-finals", "F": "Final"}
KPF_RULES = ("Best of three sets · star point scoring · a super tie-break replaces "
             "the third set at one set each · same format in the Main and Back Draw")


def kpf_view(tour):
    levels = fetch_all(
        "SELECT l.*, "
        "(SELECT count(*) FROM teams t WHERE t.level_id = l.id) AS teams, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status = 'finished') AS done, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status IN ('scheduled', 'live', 'finished')) AS total "
        "FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order", (tour["id"],))
    for l in levels:
        l["color"] = "#ec4899" if l["name"].startswith("F") else "#3b82f6"

    level_id = request.args.get("l", type=int)
    view = request.args.get("v", "main")
    if view not in ("main", "back"):
        view = "main"
    current = next((l for l in levels if l["id"] == level_id), None)
    plan = fetch_all("SELECT * FROM tournament_plan WHERE tournament_id = %s "
                     "ORDER BY sort_order", (tour["id"],))

    cols, champion = [], None
    if current:
        stages = STAGES if view == "main" else BACK_STAGES
        by = {s: [] for s in stages}
        for m in fetch_all(
                "SELECT * FROM match_details WHERE level_id = %s AND draw = %s "
                "AND stage IN ('R32','R16','QF','SF','F')", (current["id"], view)):
            if m["status"] == "void" or (m["team1"] == "Bye" and m["team2"] == "Bye"):
                continue
            if m["scheduled_at"]:
                localize(m)
            else:
                m["when"] = "Time TBC"
            if m["status"] == "finished":
                s1, s2, g1, g2 = parse_score(m["score"])
                m["w1"], m["w2"] = (s1, g1) > (s2, g2), (s2, g2) > (s1, g1)
            by[m["stage"]].append(m)
        for s in stages:
            by[s].sort(key=lambda m: int(m["slot"].split("-")[1]))
            if by[s]:
                cols.append((KPF_TITLES[s], by[s]))
        final = by["F"][0] if by["F"] else None
        if final and final["status"] == "finished":
            champion = final["team1"] if final["w1"] else final["team2"]

    return render_template("kpf.html", active="schedule", tour=tour, levels=levels,
                           current=current, view=view, cols=cols, champion=champion,
                           plan=plan, rules=KPF_RULES)


@app.route("/tournament/<int:tid>")
def tournament(tid):
    rows = fetch_all("SELECT * FROM tournaments WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    if rows[0]["kind"] == "americano":
        return americano_view(rows[0])
    if rows[0].get("format") == "kpf":
        return kpf_view(rows[0])

    levels = fetch_all(
        "SELECT l.*, "
        "(SELECT count(*) FROM teams t WHERE t.level_id = l.id) AS teams, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id "
        "   AND m.status = 'finished') AS done, "
        "(SELECT count(*) FROM matches m WHERE m.level_id = l.id) AS total "
        "FROM levels l WHERE l.tournament_id = %s ORDER BY l.sort_order", (tid,))
    for i, l in enumerate(levels):
        l["color"] = LEVEL_COLORS[i % len(LEVEL_COLORS)]

    level_id = request.args.get("l", type=int)
    view = request.args.get("v", "groups")
    if view not in ("groups", "live", "ko"):
        view = "groups"
    current = next((l for l in levels if l["id"] == level_id), None)

    ctx: dict[str, Any] = dict(active="schedule", tour=rows[0], levels=levels, current=current,
               view=view, rules=RULES, standings={}, group_matches={},
               complete={}, ko={}, podium=None, live_rows=[])

    if current:
        standings = group_standings(current["id"])
        matches = fetch_all(
            "SELECT * FROM match_details WHERE level_id = %s "
            "ORDER BY scheduled_at NULLS LAST, id", (current["id"],))
        group_matches, ko = {}, {}
        for m in matches:
            if m["scheduled_at"]:
                localize(m)
            else:
                m["time"], m["when"] = "", "Time TBC"
            if m["stage"] == "group":
                group_matches.setdefault(m["group_name"], []).append(m)
            else:
                ko[m["slot"]] = m

        complete = {}
        for g, grp_rows in standings.items():
            ms = group_matches.get(g, [])
            complete[g] = (all(r.get("imported") for r in grp_rows) or
                           (bool(ms) and all(m["status"] == "finished" for m in ms)))

        podium = final_podium(ko.get("F"))

        live_rows = sorted((r for g in standings.values() for r in g),
                           key=lambda r: (-r["w"], -r["gd"], -r["gf"]))
        ctx.update(standings=standings, group_matches=group_matches,
                   complete=complete, ko=ko, podium=podium, live_rows=live_rows)

    return render_template("tournament.html", **ctx)


# ---------- profile ----------
def need_login():
    if not session.get("email"):
        return redirect(url_for("dashboard", auth="login"))


@app.route("/profile")
def profile():
    if (r := need_login()):
        return r
    q = " ".join(request.args.get("q", "").split())[:60]
    results = search_rankings(q) if len(q) >= 2 else []
    u = get_user(session["email"])
    if not u:  # account was deleted elsewhere
        session.clear()
        return redirect(url_for("dashboard"))
    return render_template("profile.html", active="profile", q=q,
                           results=results, me=u,
                           mine=get_my_ranking(session["email"]),
                           msg=request.args.get("m"))


USERNAME_RE = re.compile(r"^[A-Za-z0-9_.]{3,30}$")


@app.post("/profile/details")
def profile_details():
    if (r := need_login()):
        return r
    name = " ".join(request.form.get("name", "").split())[:80]
    username = request.form.get("username", "").strip()
    u = get_user(session["email"])
    if u is None:
        session.clear()
        return redirect(url_for("dashboard", auth="login"))
    if not name:
        return redirect(url_for("profile", m="noname"))
    if username != u["username"]:  # old accounts use their email as username
        if not USERNAME_RE.match(username):
            return redirect(url_for("profile", m="badusername"))
        if username_taken(username, session["email"]):
            return redirect(url_for("profile", m="usertaken"))
    if not update_profile(session["email"], name, username):
        return redirect(url_for("profile", m="usertaken"))
    session["user"] = name
    return redirect(url_for("profile", m="saved"))


@app.post("/profile/photo")
def profile_photo():
    if (r := need_login()):
        return r
    if request.form.get("remove"):
        session["avatar_v"] = 0
        set_avatar(session["email"], None, None)
        return redirect(url_for("profile", m="photoremoved"))
    f = request.files.get("photo")
    data = f.read() if f else b""
    mime = image_type(data) if data else None
    if not mime:
        return redirect(url_for("profile", m="badphoto"))
    session["avatar_v"] = set_avatar(session["email"], data, mime)
    return redirect(url_for("profile", m="photo"))


@app.errorhandler(413)
def too_large(e):
    if request.path == "/profile/photo":
        return redirect(url_for("profile", m="bigphoto"))
    if request.endpoint in ("admin.tour_add", "admin.tour_edit"):
        flash("That poster is too large. The limit is 3 MB.", "error")
        return redirect(request.path)
    return "Upload too large.", 413


@app.route("/me/avatar")
def my_avatar():
    if not session.get("email"):
        abort(404)
    a = get_avatar(session["email"])
    if not a:
        abort(404)
    resp = Response(a[0], mimetype=a[1])
    resp.headers["Cache-Control"] = "private, max-age=31536000"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/avatar/<int:uid>")
def user_avatar(uid):
    """Public profile photo for the members strip, looked up by account id."""
    rows = fetch_all("SELECT avatar, avatar_type FROM app_users "
                     "WHERE id = %s AND avatar IS NOT NULL", (uid,))
    if not rows:
        abort(404)
    resp = Response(bytes(rows[0]["avatar"]), mimetype=rows[0]["avatar_type"])
    # URLs carry ?v=avatar_v, so a new photo gets a new URL
    resp.headers["Cache-Control"] = "public, max-age=31536000"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.route("/poster/<int:pid>")
def poster(pid):
    """Uploaded tournament poster. A new upload always gets a new id."""
    rows = fetch_all("SELECT data, mime FROM posters WHERE id = %s", (pid,))
    if not rows:
        abort(404)
    resp = Response(bytes(rows[0]["data"]), mimetype=rows[0]["mime"])
    resp.headers["Cache-Control"] = "public, max-age=31536000"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@app.post("/profile/delete")
def profile_delete():
    if (r := need_login()):
        return r
    if request.form.get("confirm", "").strip() != "DELETE":
        return redirect(url_for("profile", m="noconfirm"))
    delete_account(session["email"])
    session.clear()
    return redirect(url_for("dashboard"))


@app.post("/profile/ranking")
def profile_ranking():
    if (r := need_login()):
        return r
    ok = link_ranking(session["email"], request.form.get("player", ""),
                      request.form.get("category", ""))
    return redirect(url_for("profile", m="linked" if ok else "taken"))


@app.post("/profile/ranking/remove")
def profile_ranking_remove():
    if (r := need_login()):
        return r
    unlink_ranking(session["email"])
    return redirect(url_for("profile", m="removed"))


# ---------- registration ----------
REG_FIELDS = ("full_name", "contact", "tshirt_size", "level_name",
              "partner_name", "partner_contact", "partner_tshirt_size",
              "payment_ref")
PARTNER_FIELDS = ("partner_name", "partner_contact", "partner_tshirt_size")


def level_names(tid):
    rows = fetch_all("SELECT name FROM levels WHERE tournament_id = %s "
                     "ORDER BY sort_order", (tid,))
    return [r["name"] for r in rows] or DEFAULT_LEVELS


@app.route("/popup/register/<int:tid>", methods=["GET", "POST"])
def popup_register(tid):
    rows = fetch_all("SELECT * FROM tournaments WHERE id = %s", (tid,))
    if not rows:
        abort(404)
    tour = rows[0]
    levels = level_names(tid)
    form = {k: " ".join(request.form.get(k, "").split())[:120] for k in REG_FIELDS}
    if request.method == "GET" and session.get("user"):
        form["full_name"] = session["user"]
    # partners change every round in an individual Americano
    partner_optional = tour["kind"] == "americano" and tour.get("am_mode") != "team"
    ctx = dict(tour=tour, levels=levels, sizes=TSHIRT_SIZES, form=form,
               errors=[], done=False, partner_optional=partner_optional)
    if request.method == "GET" or not registration_open(tour):
        return render_template("popup_register.html", **ctx)

    errors = []
    alone = partner_optional and not any(form[k] for k in PARTNER_FIELDS)
    if not all(v for k, v in form.items() if k not in PARTNER_FIELDS):
        errors.append("Please fill in every field.")
    elif not alone and not all(form[k] for k in PARTNER_FIELDS):
        errors.append("Fill in all of your friend's details, or leave them all empty."
                      if partner_optional else "Please fill in every field.")
    if form["level_name"] and form["level_name"] not in levels:
        errors.append("Choose a level from the list.")
    for k in ("tshirt_size", "partner_tshirt_size"):
        if form[k] and form[k] not in TSHIRT_SIZES:
            errors.append("Choose a T-shirt size from the list.")
            break
    for k in ("contact", "partner_contact"):
        if form[k] and not PHONE_RE.match(form[k]):
            errors.append("Enter phone numbers like 0712 345 678 or +254 712 345 678.")
            break
    if not request.form.get("consent"):
        errors.append("You need to accept the data consent to register.")
    if not errors and fetch_all(
            "SELECT 1 FROM registrations WHERE tournament_id = %s "
            "AND level_name = %s AND contact = %s",
            (tid, form["level_name"], form["contact"])):
        errors.append("This contact is already registered for this level.")
    if errors:
        ctx["errors"] = errors
        return render_template("popup_register.html", **ctx), 400

    run("INSERT INTO registrations (tournament_id, level_name, full_name, contact, "
        "tshirt_size, partner_name, partner_contact, partner_tshirt_size, "
        "payment_ref, consent, user_email) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s)",
        (tid, form["level_name"], form["full_name"], form["contact"],
         form["tshirt_size"], form["partner_name"], form["partner_contact"],
         form["partner_tshirt_size"], form["payment_ref"], session.get("email")))
    ctx["done"] = True
    return render_template("popup_register.html", **ctx)


if __name__ == "__main__":
    # debug mode exposes a code console: only turn it on locally (FLASK_DEBUG=1)
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")

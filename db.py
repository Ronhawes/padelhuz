from dotenv import load_dotenv
load_dotenv()
import os
import threading
from contextlib import contextmanager

import bcrypt
import psycopg2
from psycopg2 import errors as pg_errors
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

_pool = None
_pool_lock = threading.Lock()


def _get_pool():
    global _pool 
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ThreadedConnectionPool(
                    1, 10, os.environ["DATABASE_URL"], sslmode="require",
                    connect_timeout=10, keepalives=1, keepalives_idle=30)
    return _pool


@contextmanager
def connection():
    """Borrows a pooled connection; commits on success, rolls back on error.
    Broken connections are thrown away instead of going back to the the pool."""
    pool = _get_pool()
    conn = pool.getconn()
    broken = False
    try:
        with conn:
            yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        raise
    finally:
        pool.putconn(conn, close=broken or bool(conn.closed))


def run(query, params=None):
    with connection() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone() if cur.description else None


def _fetch_all_once(query, params):
    with connection() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        return cur.fetchall()


def fetch_all(query, params=None):
    try:
        return _fetch_all_once(query, params)
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        # reads are safe to retry once, e.g. when the server dropped an idle connection
        return _fetch_all_once(query, params)


def create_table():
    run("""
        CREATE TABLE IF NOT EXISTS app_users (
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    """)
    # blocks access through Supabase's web API
    run("ALTER TABLE app_users ENABLE ROW LEVEL SECURITY")


def create_registrations_table():
    run("""
        CREATE TABLE IF NOT EXISTS registrations (
            id SERIAL PRIMARY KEY,
            tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
            level_name TEXT NOT NULL,
            full_name TEXT NOT NULL,
            contact TEXT NOT NULL,
            tshirt_size TEXT NOT NULL,
            partner_name TEXT NOT NULL,
            partner_contact TEXT NOT NULL,
            partner_tshirt_size TEXT NOT NULL,
            payment_ref TEXT NOT NULL,
            consent BOOLEAN NOT NULL,
            user_email TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    # blocks access through Supabase's web API
    run("ALTER TABLE registrations ENABLE ROW LEVEL SECURITY")


def add_user(username, password):
    hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    run("INSERT INTO app_users (username, password_hash) VALUES (%s, %s)",
        (username, hashed))


def check_login(username, password):
    row = run("SELECT password_hash FROM app_users WHERE username = %s",
              (username,))
    return row is not None and bcrypt.checkpw(password.encode(), row[0].encode())


def get_user(email):
    rows = fetch_all("SELECT * FROM app_users WHERE email = %s", (email.lower(),))
    return rows[0] if rows else None


def create_user(name, email, password=None):
    email = email.lower()
    hashed = (bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
              if password else None)
    run("INSERT INTO app_users (username, email, name, password_hash) "
        "VALUES (%s, %s, %s, %s)", (email, email, name, hashed))


def check_login_email(email, password):
    u = get_user(email)
    if not u or not u["password_hash"]:
        return None
    ok = bcrypt.checkpw(password.encode(), u["password_hash"].encode())
    return u if ok else None


# A tournament is final the day after it ends, or on its last day once every
# category has a draw and every match has a score.
FINAL_TOURNAMENTS = """
    SELECT t.id FROM tournaments t
    WHERE t.end_date < (now() AT TIME ZONE 'Africa/Nairobi')::date
       OR (t.end_date = (now() AT TIME ZONE 'Africa/Nairobi')::date
           AND EXISTS (SELECT 1 FROM matches m WHERE m.tournament_id = t.id)
           AND NOT EXISTS (SELECT 1 FROM matches m WHERE m.tournament_id = t.id
                           AND m.status IN ('scheduled', 'live'))
           AND NOT EXISTS (SELECT 1 FROM levels l JOIN teams x ON x.level_id = l.id
                           WHERE l.tournament_id = t.id AND NOT EXISTS
                             (SELECT 1 FROM matches m WHERE m.level_id = l.id)))"""

# The published KPF ranking: each player's best result per finished tournament, added
# up. Used as a subquery with the columns the old rankings table had. ranking.py does
# the same sums for the live ranking.
OFFICIAL_RANKING = f"""
    SELECT category, rank() OVER (PARTITION BY category ORDER BY sum(points) DESC)::int
             AS rank,
           (array_agg(player ORDER BY tournament_id DESC))[1] AS player,
           sum(points)::int AS points, count(*)::int AS tournaments,
           max(end_date) AS updated_on
    FROM (SELECT DISTINCT ON (k.category, lower(k.player), k.tournament_id)
                 k.category, k.player, k.tournament_id, k.points, t.end_date
          FROM kpf_results k JOIN tournaments t ON t.id = k.tournament_id
          WHERE k.tournament_id IN ({FINAL_TOURNAMENTS})
          ORDER BY k.category, lower(k.player), k.tournament_id, k.points DESC) best
    GROUP BY category, lower(player)"""


def ensure_kpf_results_table():
    """Ranking points per player and category of each KPF tournament (ranking.py)."""
    run("""
        CREATE TABLE IF NOT EXISTS kpf_results (
            id SERIAL PRIMARY KEY,
            tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
            level_id INTEGER NOT NULL REFERENCES levels(id) ON DELETE CASCADE,
            category TEXT NOT NULL,
            player TEXT NOT NULL,
            reached TEXT NOT NULL,
            points INTEGER NOT NULL
        );
        ALTER TABLE kpf_results ENABLE ROW LEVEL SECURITY""")


def find_ranking_matches(name):
    return fetch_all(
        f"SELECT DISTINCT category, player FROM ({OFFICIAL_RANKING}) r "
        "WHERE lower(trim(player)) = lower(trim(%s))", (name,))


def search_rankings(q, limit=12):
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    return fetch_all(
        "SELECT DISTINCT ON (r.category, lower(r.player)) r.category, r.player, "
        "r.rank, r.points, "
        "EXISTS (SELECT 1 FROM app_users u WHERE u.ranking_category = r.category "
        "  AND lower(u.ranking_player) = lower(r.player)) AS taken "
        f"FROM ({OFFICIAL_RANKING}) r WHERE r.player ILIKE %s "
        "ORDER BY r.category, lower(r.player), r.rank LIMIT %s",
        (like, limit))


def link_ranking(email, player, category):
    """True if linked. False if the name doesn't exist or another account has it."""
    if category not in ("men", "women"):
        return False
    rows = fetch_all(
        f"SELECT player FROM ({OFFICIAL_RANKING}) r WHERE category = %s "
        "AND lower(player) = lower(%s) LIMIT 1", (category, player))
    if not rows:
        return False
    try:
        run("UPDATE app_users SET ranking_player = %s, ranking_category = %s "
            "WHERE email = %s", (rows[0]["player"], category, email.lower()))
    except pg_errors.UniqueViolation:
        return False
    return True


def unlink_ranking(email):
    run("UPDATE app_users SET ranking_player = NULL, ranking_category = NULL "
        "WHERE email = %s", (email.lower(),))


def get_my_ranking(email):
    rows = fetch_all(
        f"WITH rankings AS ({OFFICIAL_RANKING}) "
        "SELECT u.ranking_player AS player, u.ranking_category AS category, "
        "r.rank, r.points, r.tournaments, "
        "(SELECT count(*) FROM rankings x WHERE x.category = u.ranking_category) AS total "
        "FROM app_users u LEFT JOIN LATERAL ("
        "  SELECT * FROM rankings r WHERE r.category = u.ranking_category "
        "  AND lower(r.player) = lower(u.ranking_player) ORDER BY r.rank LIMIT 1"
        ") r ON true "
        "WHERE u.email = %s AND u.ranking_player IS NOT NULL", (email.lower(),))
    return rows[0] if rows else None


def auto_link(email, name):
    """Links automatically only when exactly one ranking has this exact name."""
    m = find_ranking_matches(name)
    if len(m) == 1:
        return link_ranking(email, m[0]["player"], m[0]["category"])
    return False


def google_user(email, name):
    u = get_user(email)
    created = False
    if not u:
        create_user(name, email)
        u = get_user(email)
        created = True
    if u is None:
        raise RuntimeError(f"User {email} could not be created")
    return u, created


def ensure_profile_columns():
    run("ALTER TABLE app_users ADD COLUMN IF NOT EXISTS avatar BYTEA")
    run("ALTER TABLE app_users ADD COLUMN IF NOT EXISTS avatar_type TEXT")
    run("ALTER TABLE app_users ADD COLUMN IF NOT EXISTS avatar_v INTEGER "
        "NOT NULL DEFAULT 0")


def ensure_news_table():
    run("""
        CREATE TABLE IF NOT EXISTS news (
            id SERIAL PRIMARY KEY,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            image_url TEXT,
            link_url TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")
    run("ALTER TABLE news ADD COLUMN IF NOT EXISTS category TEXT "
        "NOT NULL DEFAULT 'general'")


def ensure_posters_table():
    run("""
        CREATE TABLE IF NOT EXISTS posters (
            id SERIAL PRIMARY KEY,
            data BYTEA NOT NULL,
            mime TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )""")


def ensure_americano_columns():
    """Settings chosen when an Americano is created. am_points stays empty when
    matches are played to a timer; team_no is only used by team Americanos."""
    run("ALTER TABLE tournaments ADD COLUMN IF NOT EXISTS am_mode TEXT, "
        "ADD COLUMN IF NOT EXISTS am_players INTEGER, "
        "ADD COLUMN IF NOT EXISTS am_points INTEGER, "
        "ADD COLUMN IF NOT EXISTS am_courts INTEGER")
    run("ALTER TABLE americano_players ADD COLUMN IF NOT EXISTS team_no INTEGER")


def latest_news(limit=6):
    return fetch_all("SELECT * FROM news ORDER BY created_at DESC, id DESC LIMIT %s",
                     (limit,))


def update_profile(email, name, username):
    """False if the username belongs to another account."""
    try:
        run("UPDATE app_users SET name = %s, username = %s WHERE email = %s",
            (name, username, email.lower()))
    except pg_errors.UniqueViolation:
        return False
    return True


def username_taken(username, email):
    return bool(fetch_all(
        "SELECT 1 FROM app_users WHERE lower(username) = lower(%s) "
        "AND email <> %s", (username, email.lower())))


def set_avatar(email, data, mime):
    row = run("UPDATE app_users SET avatar = %s, avatar_type = %s, "
              "avatar_v = avatar_v + 1 WHERE email = %s RETURNING avatar_v",
              (psycopg2.Binary(data) if data else None, mime, email.lower()))
    return row[0] if row else 0


def get_avatar(email):
    rows = fetch_all("SELECT avatar, avatar_type FROM app_users "
                     "WHERE email = %s AND avatar IS NOT NULL", (email.lower(),))
    return (bytes(rows[0]["avatar"]), rows[0]["avatar_type"]) if rows else None


def delete_account(email):
    email = email.lower()
    with connection() as conn, conn.cursor() as cur:  # one transaction
        cur.execute("DELETE FROM comments WHERE user_email = %s", (email,))
        cur.execute("UPDATE registrations SET user_email = NULL "
                    "WHERE user_email = %s", (email,))
        cur.execute("DELETE FROM app_users WHERE email = %s", (email,))


if __name__ == "__main__":  # run this file once to set up
    create_table()
    add_user(input("New username: ").strip(), input("New password: "))
    print("User created")

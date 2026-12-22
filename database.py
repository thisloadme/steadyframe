"""PostgreSQL storage for accounts, sessions, usage and video metadata."""
import hashlib
import hmac
import secrets

import psycopg
from psycopg.rows import dict_row

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email text UNIQUE NOT NULL,
    password_hash text NOT NULL,
    is_admin boolean NOT NULL DEFAULT false,
    pro_until timestamptz,
    upgrade_requested_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash text PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '30 days'
);
CREATE TABLE IF NOT EXISTS video_jobs (
    id text PRIMARY KEY,
    account_id bigint REFERENCES accounts(id),
    guest_key text,
    filename text NOT NULL,
    state text NOT NULL CHECK (state IN ('uploading', 'processing', 'done', 'error')),
    saved boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
    deleted_at timestamptz,
    error text,
    CHECK ((account_id IS NULL) <> (guest_key IS NULL))
);
CREATE INDEX IF NOT EXISTS jobs_account_time ON video_jobs(account_id, created_at);
CREATE INDEX IF NOT EXISTS jobs_guest ON video_jobs(guest_key);
CREATE TABLE IF NOT EXISTS metrics (
    day date NOT NULL,
    metric text NOT NULL,
    value bigint NOT NULL,
    PRIMARY KEY (day, metric)
);
CREATE TABLE IF NOT EXISTS app_settings (key text PRIMARY KEY, value text NOT NULL);
CREATE TABLE IF NOT EXISTS auth_attempts (
    ip_key text NOT NULL,
    bucket timestamptz NOT NULL,
    attempts integer NOT NULL,
    PRIMARY KEY (ip_key, bucket)
);
"""


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"{salt}:{digest}"


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Database:
    def __init__(self, dsn):
        self.dsn = dsn
        with self.connect() as conn:
            conn.execute(SCHEMA)
            conn.execute("INSERT INTO app_settings VALUES ('guest_secret', %s) ON CONFLICT DO NOTHING", (secrets.token_hex(32),))
            self.secret = conn.execute("SELECT value FROM app_settings WHERE key = 'guest_secret'").fetchone()["value"]

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=5)

    def guest_key(self, ip):
        return hmac.new(bytes.fromhex(self.secret), ip.encode(), hashlib.sha256).hexdigest()

    def allow_auth_attempt(self, ip_key):
        with self.connect() as conn:
            conn.execute("DELETE FROM auth_attempts WHERE bucket < now() - interval '1 hour'")
            attempt = conn.execute("""INSERT INTO auth_attempts VALUES (%s,date_trunc('minute',now()),1)
                ON CONFLICT (ip_key,bucket) DO UPDATE SET attempts=auth_attempts.attempts+1 RETURNING attempts""", (ip_key,)).fetchone()
            return attempt["attempts"] <= 10

    def create_account(self, email, password, admin=False):
        with self.connect() as conn:
            return conn.execute("INSERT INTO accounts(email,password_hash,is_admin) VALUES (%s,%s,%s) RETURNING id", (email, password_hash(password), admin)).fetchone()["id"]

    def authenticate(self, email, password):
        with self.connect() as conn:
            account = conn.execute("SELECT id,password_hash FROM accounts WHERE email=%s", (email,)).fetchone()
        stored = account["password_hash"] if account else "0" * 32 + ":" + "0" * 128
        if hmac.compare_digest(password_hash(password, stored.split(":")[0]), stored) and account:
            return account["id"]
        return None

    def session(self, account_id):
        token = secrets.token_urlsafe(32)
        with self.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= now()")
            conn.execute("INSERT INTO sessions(token_hash,account_id) VALUES (%s,%s)", (token_hash(token), account_id))
        return token

    def account(self, token):
        if not token:
            return None
        with self.connect() as conn:
            return conn.execute("""SELECT a.id,a.email,a.is_admin,a.pro_until,a.upgrade_requested_at,
                COALESCE(a.pro_until > now(),false) AS pro FROM sessions s JOIN accounts a ON a.id=s.account_id
                WHERE s.token_hash=%s AND s.expires_at > now()""", (token_hash(token),)).fetchone()

    def logout(self, token):
        if token:
            with self.connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash=%s", (token_hash(token),))

    def usage(self, conn, account_id, guest_key):
        if account_id:
            return conn.execute("""SELECT count(*) AS count FROM video_jobs WHERE account_id=%s
                AND state <> 'error' AND created_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""", (account_id,)).fetchone()["count"]
        return conn.execute("SELECT count(*) AS count FROM video_jobs WHERE guest_key=%s AND state <> 'error'", (guest_key,)).fetchone()["count"]

    def reserve(self, job_id, account_id, guest_key, filename, saved):
        with self.connect() as conn:
            if account_id:
                account = conn.execute("SELECT COALESCE(pro_until > now(),false) AS pro FROM accounts WHERE id=%s FOR UPDATE", (account_id,)).fetchone()
                limit = None if account["pro"] else 5
            else:
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (guest_key,))
                limit = 1
            if limit is not None and self.usage(conn, account_id, guest_key) >= limit:
                return False
            conn.execute("INSERT INTO video_jobs(id,account_id,guest_key,filename,saved,state) VALUES (%s,%s,%s,%s,%s,'uploading')", (job_id, account_id, None if account_id else guest_key, filename, saved))
            return True

    def job_state(self, job_id, state, error=None):
        with self.connect() as conn:
            conn.execute("UPDATE video_jobs SET state=%s,error=%s WHERE id=%s", (state, error, job_id))

    def job(self, job_id):
        with self.connect() as conn:
            return conn.execute("SELECT *, (saved AND state='done') OR expires_at > now() AS available FROM video_jobs WHERE id=%s AND deleted_at IS NULL", (job_id,)).fetchone()

    def videos(self, account_id):
        with self.connect() as conn:
            return conn.execute("""SELECT id,filename,saved,created_at,expires_at FROM video_jobs WHERE account_id=%s
                AND state='done' AND deleted_at IS NULL AND (saved OR expires_at > now()) ORDER BY created_at DESC""", (account_id,)).fetchall()

    def expired(self):
        with self.connect() as conn:
            return conn.execute("SELECT id FROM video_jobs WHERE deleted_at IS NULL AND state IN ('done','error') AND (NOT saved OR state='error') AND expires_at <= now()").fetchall()

    def deleted(self, job_id):
        with self.connect() as conn:
            conn.execute("UPDATE video_jobs SET deleted_at=now(), filename='' WHERE id=%s", (job_id,))

    def recover(self):
        with self.connect() as conn:
            conn.execute("UPDATE video_jobs SET state='error',error='Processing was interrupted. Please try again.', expires_at=now() WHERE state IN ('uploading','processing')")

    def upgrade_request(self, account_id):
        with self.connect() as conn:
            conn.execute("""UPDATE accounts SET upgrade_requested_at=COALESCE(upgrade_requested_at, now())
                WHERE id=%s AND (pro_until IS NULL OR pro_until <= now())""", (account_id,))

    def accounts(self):
        with self.connect() as conn:
            return conn.execute("""SELECT id,email,created_at,pro_until,upgrade_requested_at,
                COALESCE(pro_until > now(),false) AS pro,is_admin FROM accounts ORDER BY created_at DESC""").fetchall()

    def set_pro(self, account_id, active):
        with self.connect() as conn:
            return conn.execute("""UPDATE accounts SET pro_until=CASE WHEN %s THEN greatest(now(),pro_until)+interval '1 month' ELSE NULL END,
                upgrade_requested_at=NULL WHERE id=%s RETURNING id""", (active, account_id)).fetchone()

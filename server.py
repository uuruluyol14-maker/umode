"""
U-Note & U-Mode — Full-Stack Local & Render Server (Zero External Dependencies)
Uses Python stdlib only (http.server + sqlite3) so it runs identically on Windows
and on Render Paid Web Service + 1 GB Persistent Disk (DATA_DIR).
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone, timedelta
import gzip
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", os.path.join(ROOT, "data")))
PDF_DIR = os.path.join(DATA_DIR, "pdfs")
DB_PATH = os.path.join(DATA_DIR, "unote.db")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(PDF_DIR, exist_ok=True)

IST_TZ = timezone(timedelta(hours=3))  # Europe/Istanbul (UTC+3, permanent)
SESSION_TTL_SEC = 14 * 24 * 3600       # 14 days
MAX_PDF_BYTES = 25 * 1024 * 1024       # 25 MB per grade PDF
DEFAULT_TEACHER_PW = os.environ.get("TEACHER_PASSWORD", "ugur2026").strip() or "ugur2026"

STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/fen-paneli.html": ("fen-paneli.html", "text/html; charset=utf-8"),
    "/U-Mode_YolHaritasi.html": ("U-Mode_YolHaritasi.html", "text/html; charset=utf-8"),
    "/U-Mode_Logo.png": ("U-Mode_Logo.png", "image/png"),
    "/fen-brand-logo.png": ("fen-brand-logo.png", "image/png"),
    "/fen-logo.svg": ("fen-logo.svg", "image/svg+xml"),
    "/fen-logo-lockup.svg": ("fen-logo-lockup.svg", "image/svg+xml"),
    "/login-teacher-3d.jpg": ("login-teacher-3d.jpg", "image/jpeg"),
    "/login-parent-3d.jpg": ("login-parent-3d.jpg", "image/jpeg"),
}

KARMA_DEFAULT_KEY = list("BACDCABDBACDCABDBACD")
GRADE_KEYS = ("8", "7", "6", "5")
GRADE_LABELS = {"8": "8. Sınıf", "7": "7. Sınıf", "6": "6. Sınıf", "5": "5. Sınıf"}
WEEKDAY_ORDER = [1, 2, 3, 4, 5, 6, 0]
WEEKDAY_SHORT = {1: "Pzt", 2: "Sal", 3: "Çar", 4: "Per", 5: "Cum", 6: "Cmt", 0: "Paz"}

DB_LOCK = threading.RLock()


def db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    with DB_LOCK, db_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                student_id TEXT,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS grade_pdfs (
                grade TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            """
        )
        # Seed default auth store if absent
        row = conn.execute("SELECT value FROM kv WHERE key='auth'").fetchone()
        if not row:
            auth = {
                "teacherPassword": DEFAULT_TEACHER_PW,
                "parents": {},
                "students": {},
            }
            conn.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES('auth', ?, ?)",
                (json.dumps(auth, ensure_ascii=False), int(time.time())),
            )
        elif os.environ.get("TEACHER_PASSWORD"):
            # If TEACHER_PASSWORD env var is explicitly set on Render, keep teacher pw synced when unchanged
            pass


def kv_get(key, default=None):
    with DB_LOCK, db_conn() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default


def kv_set(key, val):
    payload = json.dumps(val, ensure_ascii=False)
    now = int(time.time())
    with DB_LOCK, db_conn() as conn:
        conn.execute(
            "INSERT INTO kv(key, value, updated_at) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, payload, now),
        )


def tr_lower(s):
    return str(s or "").replace("I", "ı").replace("İ", "i").lower().strip()


def demo_parent_pw(student):
    name = str((student or {}).get("name") or "veli")
    slug = "".join(ch for ch in tr_lower(name) if ch.isalpha())
    return (slug or "veli") + "123"


def get_auth():
    auth = kv_get("auth") or {}
    if not isinstance(auth, dict):
        auth = {}
    auth.setdefault("teacherPassword", DEFAULT_TEACHER_PW)
    auth.setdefault("parents", {})
    auth.setdefault("students", {})
    state = kv_get("state")
    if isinstance(state, dict) and isinstance(state.get("students"), list):
        changed = False
        for s in state["students"]:
            sid = s.get("id")
            if not sid:
                continue
            if not auth["parents"].get(sid):
                pw = str(s.get("parentPassword") or "").strip() or demo_parent_pw(s)
                auth["parents"][sid] = pw
                changed = True
            if not auth["students"].get(sid):
                auth["students"][sid] = auth["parents"][sid]
                changed = True
        if changed:
            kv_set("auth", auth)
    return auth


def default_umode_config():
    grade_exams = {}
    for g in GRADE_KEYS:
        grade_exams[g] = {
            "title": f"{GRADE_LABELS[g]} Fen Branş Denemesi (20 Soru)",
            "answerKey": list(KARMA_DEFAULT_KEY),
            "schedule": {
                "enabled": False,
                "days": [1, 2, 3, 4, 5, 6, 0],
                "startTime": "19:00",
                "endTime": "20:00",
            },
        }
    return {
        "uModeEnabled": True,
        "examWeekX2": False,
        "rewardMode": "pool",
        "rewardPool": [
            "Seçeceğin 1 okuma kitabı veya bilim dergisi",
            "Derste özel kahve / sıcak çikolata & tatlı ikramı",
            "Favori kalem / defter kırtasiye hediyesi",
        ],
        "sharedMonthlyReward": "Seçeceğin 1 kitap veya derste kahve/tatlı ikramı — hocandan teslim al!",
        "gradeExams": grade_exams,
        "studentMeta": {},  # { sid: { avatarId, monthlyPointGoal, prevMonthPoints, vaultOpened, vaultForceReady, selectedPoolIdx, bonuses, timedExam } }
    }


def get_umode_config():
    cfg = kv_get("umode_config")
    base = default_umode_config()
    if isinstance(cfg, dict):
        for k in ("uModeEnabled", "examWeekX2", "rewardMode", "rewardPool", "sharedMonthlyReward"):
            if k in cfg:
                base[k] = cfg[k]
        if isinstance(cfg.get("gradeExams"), dict):
            for g in GRADE_KEYS:
                inc = cfg["gradeExams"].get(g)
                if isinstance(inc, dict):
                    if isinstance(inc.get("title"), str) and inc["title"].strip():
                        base["gradeExams"][g]["title"] = inc["title"].strip()
                    if isinstance(inc.get("answerKey"), list) and len(inc["answerKey"]) == 20:
                        base["gradeExams"][g]["answerKey"] = [str(x).upper() for x in inc["answerKey"][:20]]
                    if isinstance(inc.get("schedule"), dict):
                        sc = inc["schedule"]
                        days = sc.get("days")
                        if not isinstance(days, list) or not days:
                            days = [1, 2, 3, 4, 5, 6, 0]
                        days = [int(d) for d in days if isinstance(d, (int, float)) and 0 <= int(d) <= 6]
                        base["gradeExams"][g]["schedule"] = {
                            "enabled": bool(sc.get("enabled")),
                            "days": days or [1, 2, 3, 4, 5, 6, 0],
                            "startTime": str(sc.get("startTime") or "19:00")[:5],
                            "endTime": str(sc.get("endTime") or "20:00")[:5],
                        }
        if isinstance(cfg.get("studentMeta"), dict):
            base["studentMeta"] = cfg["studentMeta"]
    return base


def get_pdf_meta():
    out = {}
    with DB_LOCK, db_conn() as conn:
        for row in conn.execute("SELECT grade, filename, size_bytes, updated_at FROM grade_pdfs").fetchall():
            fpath = os.path.join(PDF_DIR, f"exam_grade_{row['grade']}.pdf")
            if os.path.isfile(fpath):
                out[row["grade"]] = {
                    "filename": row["filename"],
                    "size": row["size_bytes"],
                    "updatedAt": row["updated_at"],
                }
    return out


def grade_key_of(grade_str):
    for ch in str(grade_str or ""):
        if ch in ("5", "6", "7", "8"):
            return ch
    return "8"


def is_grade_exam_open_now(grade_cfg):
    sc = (grade_cfg or {}).get("schedule") or {}
    if not sc.get("enabled"):
        return True
    days = sc.get("days") or [1, 2, 3, 4, 5, 6, 0]
    try:
        sh, sm = [int(x) for x in str(sc.get("startTime", "19:00")).split(":")[:2]]
        eh, em = [int(x) for x in str(sc.get("endTime", "20:00")).split(":")[:2]]
    except Exception:
        return True
    now = datetime.now(IST_TZ)
    # Python weekday(): Mon=0..Sun=6 -> JS getDay(): Sun=0, Mon=1..Sat=6
    for off in (-1, 0):
        base = (now + timedelta(days=off)).replace(hour=0, minute=0, second=0, microsecond=0)
        js_day = (base.weekday() + 1) % 7
        if js_day not in days:
            continue
        start = base.replace(hour=sh, minute=sm)
        end = base.replace(hour=eh, minute=em)
        if end <= start:
            end += timedelta(days=1)
        if start <= now <= end:
            return True
    return False


def create_session(role, student_id=None):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with DB_LOCK, db_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO sessions(token, role, student_id, created_at, expires_at) VALUES(?, ?, ?, ?, ?)",
            (token, role, student_id, now, now + SESSION_TTL_SEC),
        )
    return token


def get_session(token):
    if not token:
        return None
    now = int(time.time())
    with DB_LOCK, db_conn() as conn:
        row = conn.execute(
            "SELECT token, role, student_id, expires_at FROM sessions WHERE token=?",
            (token,),
        ).fetchone()
        if not row or row["expires_at"] < now:
            if row:
                conn.execute("DELETE FROM sessions WHERE token=?", (token,))
            return None
        return {"token": row["token"], "role": row["role"], "studentId": row["student_id"]}


def delete_session(token):
    if not token:
        return
    with DB_LOCK, db_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def filter_state_for_parent(full_state, sid):
    if not isinstance(full_state, dict):
        return None
    students = [s for s in (full_state.get("students") or []) if s.get("id") == sid]
    if not students:
        return None
    st_clean = dict(students[0])
    st_clean.pop("parentPassword", None)
    return {
        "students": [st_clean],
        "records": {sid: (full_state.get("records") or {}).get(sid, {})},
        "attendance": {sid: (full_state.get("attendance") or {}).get(sid, [])},
        "attendancePayments": {sid: (full_state.get("attendancePayments") or {}).get(sid, [])},
        "messages": [m for m in (full_state.get("messages") or []) if m.get("studentId") == sid],
        "announcements": {sid: (full_state.get("announcements") or {}).get(sid, [])},
        "lessons": [l for l in (full_state.get("lessons") or []) if l.get("studentId") == sid],
        "charges": [c for c in (full_state.get("charges") or []) if c.get("studentId") == sid],
        "topicProgress": {sid: (full_state.get("topicProgress") or {}).get(sid, {})},
        "pdfs": {sid: (full_state.get("pdfs") or {}).get(sid)},
        "slots": full_state.get("slots") or [],
        "agentDrafts": [],
        "dailyReports": [],
        "quickNotes": [],
        "stickyNotes": [],
        "uModeEnabled": full_state.get("uModeEnabled", True),
        "slotCapMigratedTo2": full_state.get("slotCapMigratedTo2", True),
    }


def merge_parent_state(full_state, incoming, sid):
    """Safely merge only parent-owned updates for their own studentId."""
    if not isinstance(full_state, dict) or not isinstance(incoming, dict):
        return full_state
    # 1. Update parentLastSeenAt on own student
    inc_stu = next((s for s in (incoming.get("students") or []) if s.get("id") == sid), None)
    if inc_stu:
        for s in full_state.get("students") or []:
            if s.get("id") == sid and inc_stu.get("parentLastSeenAt"):
                s["parentLastSeenAt"] = max(int(s.get("parentLastSeenAt") or 0), int(inc_stu["parentLastSeenAt"]))
    # 2. Merge parentReadAt & U-Mode exam entries on own records
    inc_recs = (incoming.get("records") or {}).get(sid)
    if isinstance(inc_recs, dict):
        full_recs = full_state.setdefault("records", {}).setdefault(sid, {})
        for area, items in inc_recs.items():
            if not isinstance(items, list):
                continue
            cur_list = full_recs.setdefault(area, [])
            by_id = {r.get("id"): r for r in cur_list if isinstance(r, dict) and r.get("id")}
            for item in items:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                if item["id"] in by_id:
                    if item.get("parentReadAt") and not by_id[item["id"]].get("parentReadAt"):
                        by_id[item["id"]]["parentReadAt"] = item["parentReadAt"]
                    if area == "Performans Analizi" and item.get("umodeExam"):
                        by_id[item["id"]].update(item)
                elif area == "Performans Analizi" and item.get("umodeExam"):
                    cur_list.append(item)
    # 3. Sync parent-authored messages (add/delete own) & mark teacher messages readByParentAt
    inc_msgs = [m for m in (incoming.get("messages") or []) if isinstance(m, dict) and m.get("studentId") == sid]
    cur_msgs = full_state.setdefault("messages", [])
    cur_by_id = {m.get("id"): m for m in cur_msgs if isinstance(m, dict) and m.get("id")}
    inc_ids = {m.get("id") for m in inc_msgs if m.get("id")}
    for m in inc_msgs:
        mid = m.get("id")
        if not mid:
            continue
        author = m.get("author") or m.get("from")
        if mid in cur_by_id:
            if (cur_by_id[mid].get("author") or cur_by_id[mid].get("from")) == "teacher":
                if m.get("readByParentAt") and not cur_by_id[mid].get("readByParentAt"):
                    cur_by_id[mid]["readByParentAt"] = m["readByParentAt"]
        elif author == "parent":
            cur_msgs.append(m)
            cur_by_id[mid] = m
    # Allow parent to delete their own previously sent messages
    full_state["messages"] = [
        m for m in cur_msgs
        if not (
            isinstance(m, dict)
            and m.get("studentId") == sid
            and (m.get("author") or m.get("from")) == "parent"
            and m.get("id") not in inc_ids
        )
    ]
    # 4. Allow booking/cancelling own sid on existing slots
    inc_slots = incoming.get("slots")
    if isinstance(inc_slots, list) and isinstance(full_state.get("slots"), list):
        inc_by_id = {sl.get("id"): sl for sl in inc_slots if isinstance(sl, dict) and sl.get("id")}
        for sl in full_state["slots"]:
            isl = inc_by_id.get(sl.get("id"))
            if not isl:
                continue
            bookings = list(sl.get("bookings") or [])
            wants = sid in (isl.get("bookings") or [])
            if wants and sid not in bookings and len(bookings) < int(sl.get("capacity") or 2):
                bookings.append(sid)
            elif not wants and sid in bookings:
                bookings.remove(sid)
            sl["bookings"] = bookings
    return full_state


class Handler(BaseHTTPRequestHandler):
    def get_token(self):
        auth_hdr = self.headers.get("Authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            return auth_hdr[7:].strip()
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "unote_sid" and v:
                return v.strip()
        return None

    def current_sess(self):
        return get_session(self.get_token())

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 20 * 1024 * 1024:
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def send_json(self, obj, status=200, extra_headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        use_gzip = len(data) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "")
        if use_gzip:
            data = gzip.compress(data, 6)
        self.send_response(status)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_payload(self, data, content_type, status=200):
        use_gzip = len(data) > 1024 and "gzip" in self.headers.get("Accept-Encoding", "") and not content_type.startswith(("image/", "application/pdf"))
        if use_gzip:
            data = gzip.compress(data, 6)
        self.send_response(status)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            return self.send_json({"ok": True, "serverTime": int(time.time() * 1000)})

        if path == "/api/auth/me":
            sess = self.current_sess()
            if not sess:
                return self.send_json({"authenticated": False})
            return self.send_json({"authenticated": True, "role": sess["role"], "studentId": sess["studentId"]})

        if path == "/api/auth/parent-passwords":
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            auth = get_auth()
            return self.send_json({"parents": auth.get("parents", {}), "students": auth.get("students", {})})

        if path == "/api/state":
            sess = self.current_sess()
            if not sess:
                return self.send_json({"error": "Giriş gerekli"}, status=401)
            full_state = kv_get("state")
            if sess["role"] == "teacher":
                return self.send_json({"hasState": full_state is not None, "state": full_state})
            filtered = filter_state_for_parent(full_state, sess["studentId"])
            return self.send_json({"hasState": filtered is not None, "state": filtered})

        if path == "/api/umode/config":
            sess = self.current_sess()
            cfg = get_umode_config()
            pdfs = get_pdf_meta()
            is_teacher = bool(sess and sess["role"] == "teacher")
            out_exams = {}
            for g in GRADE_KEYS:
                ge = cfg["gradeExams"][g]
                item = {
                    "title": ge["title"],
                    "schedule": ge["schedule"],
                    "pdf": pdfs.get(g),
                    "isOpenNow": is_grade_exam_open_now(ge),
                }
                if is_teacher:
                    item["answerKey"] = ge["answerKey"]
                out_exams[g] = item
            stu_meta = cfg["studentMeta"] if is_teacher else (
                {sess["studentId"]: cfg["studentMeta"].get(sess["studentId"], {})} if sess and sess.get("studentId") else {}
            )
            return self.send_json({
                "uModeEnabled": cfg["uModeEnabled"],
                "examWeekX2": cfg["examWeekX2"],
                "rewardMode": cfg["rewardMode"],
                "rewardPool": cfg["rewardPool"],
                "sharedMonthlyReward": cfg["sharedMonthlyReward"],
                "gradeExams": out_exams,
                "studentMeta": stu_meta,
                "serverTime": int(time.time() * 1000),
            })

        if path.startswith("/api/umode/pdf/"):
            gk = grade_key_of(path.rsplit("/", 1)[-1])
            sess = self.current_sess()
            is_teacher = bool(sess and sess["role"] == "teacher")
            cfg = get_umode_config()
            # Server-side anti-cheat time-lock enforcement for students/parents!
            if not is_teacher:
                if not sess:
                    return self.send_json({"error": "Giriş gerekli"}, status=401)
                if not is_grade_exam_open_now(cfg["gradeExams"].get(gk)):
                    return self.send_json({"error": "Deneme şu an saat kilidiyle kapalı"}, status=403)
            fpath = os.path.join(PDF_DIR, f"exam_grade_{gk}.pdf")
            if not os.path.isfile(fpath):
                return self.send_json({"error": "PDF bulunamadı"}, status=404)
            with open(fpath, "rb") as f:
                data = f.read()
            return self.send_payload(data, "application/pdf")

        # Static site files
        if path in STATIC_FILES:
            fname, mime = STATIC_FILES[path]
            fpath = os.path.join(ROOT, fname)
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    data = f.read()
                return self.send_payload(data, mime)

        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/auth/login":
            body = self.read_json() or {}
            role = str(body.get("role") or "teacher")
            pw = str(body.get("password") or "").strip()
            auth = get_auth()
            if role == "teacher":
                if pw == str(auth.get("teacherPassword") or DEFAULT_TEACHER_PW):
                    tok = create_session("teacher", None)
                    cookie = f"unote_sid={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SEC}"
                    return self.send_json(
                        {"ok": True, "role": "teacher", "studentId": None, "token": tok},
                        extra_headers={"Set-Cookie": cookie},
                    )
                return self.send_json({"ok": False, "error": "Şifre hatalı."}, status=401)

            # Parent / student login against live server DB
            state = kv_get("state") or {}
            valid_ids = {s.get("id") for s in (state.get("students") or []) if s.get("id")}
            pw_low = tr_lower(pw)

            def find_sid(exact):
                for mp in (auth.get("parents") or {}, auth.get("students") or {}):
                    for sid, val in mp.items():
                        if sid not in valid_ids:
                            continue
                        v = str(val or "").strip()
                        if not v:
                            continue
                        if (exact and v == pw) or (not exact and tr_lower(v) == pw_low):
                            return sid
                for s in (state.get("students") or []):
                    v = str(s.get("parentPassword") or "").strip()
                    if v and ((exact and v == pw) or (not exact and tr_lower(v) == pw_low)):
                        return s.get("id")
                return None

            sid = find_sid(True) or find_sid(False)
            if sid:
                sess_role = "student" if role == "student" else "parent"
                tok = create_session(sess_role, sid)
                cookie = f"unote_sid={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL_SEC}"
                return self.send_json(
                    {"ok": True, "role": sess_role, "studentId": sid, "token": tok},
                    extra_headers={"Set-Cookie": cookie},
                )
            return self.send_json({"ok": False, "error": "Şifre hatalı. Öğretmeninize danışın."}, status=401)

        if path == "/api/auth/logout":
            delete_session(self.get_token())
            return self.send_json(
                {"ok": True},
                extra_headers={"Set-Cookie": "unote_sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
            )

        if path == "/api/auth/teacher-password":
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            body = self.read_json() or {}
            cur = str(body.get("currentPassword") or "").strip()
            nw = str(body.get("newPassword") or "").strip()
            auth = get_auth()
            if cur != str(auth.get("teacherPassword") or DEFAULT_TEACHER_PW):
                return self.send_json({"error": "Mevcut şifre hatalı."}, status=400)
            if len(nw) < 8:
                return self.send_json({"error": "Yeni şifre en az 8 karakter olmalı."}, status=400)
            auth["teacherPassword"] = nw
            kv_set("auth", auth)
            return self.send_json({"ok": True})

        if path == "/api/auth/parent-password":
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            body = self.read_json() or {}
            sid = str(body.get("studentId") or "").strip()
            nw = str(body.get("newPassword") or "").strip()
            if not sid or not nw:
                return self.send_json({"error": "Öğrenci ve şifre zorunludur."}, status=400)
            auth = get_auth()
            auth["parents"][sid] = nw
            auth["students"][sid] = nw
            kv_set("auth", auth)
            # Also mirror onto student record inside state
            st = kv_get("state")
            if isinstance(st, dict) and isinstance(st.get("students"), list):
                for s in st["students"]:
                    if s.get("id") == sid:
                        s["parentPassword"] = nw
                kv_set("state", st)
            return self.send_json({"ok": True, "studentId": sid, "password": nw})

        if path.startswith("/api/umode/pdf/"):
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            gk = grade_key_of(path.rsplit("/", 1)[-1])
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_PDF_BYTES:
                return self.send_json({"error": "PDF boyutu geçersiz (maks 25 MB)"}, status=400)
            raw = self.rfile.read(length)
            qs = parse_qs(parsed.query)
            fname = (qs.get("name") or [f"{gk}_sinif_deneme.pdf"])[0]
            fname = os.path.basename(fname)[:140] or f"{gk}_sinif_deneme.pdf"
            fpath = os.path.join(PDF_DIR, f"exam_grade_{gk}.pdf")
            tmp_path = fpath + ".tmp"
            with open(tmp_path, "wb") as f:
                f.write(raw)
            os.replace(tmp_path, fpath)
            now = int(time.time())
            with DB_LOCK, db_conn() as conn:
                conn.execute(
                    "INSERT INTO grade_pdfs(grade, filename, size_bytes, updated_at) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(grade) DO UPDATE SET filename=excluded.filename, size_bytes=excluded.size_bytes, updated_at=excluded.updated_at",
                    (gk, fname, len(raw), now),
                )
            return self.send_json({"ok": True, "grade": gk, "filename": fname, "size": len(raw), "updatedAt": now})

        if path == "/api/umode/grade-exam":
            sess = self.current_sess()
            if not sess:
                return self.send_json({"error": "Giriş gerekli"}, status=401)
            body = self.read_json() or {}
            sid = str(body.get("studentId") or sess.get("studentId") or "")
            if sess["role"] != "teacher" and sid != sess.get("studentId"):
                return self.send_json({"error": "Yetkisiz"}, status=403)
            gk = grade_key_of(body.get("grade") or "8")
            answers = body.get("answers") or []
            if not isinstance(answers, list) or len(answers) != 20:
                return self.send_json({"error": "20 cevap gerekli"}, status=400)
            cfg = get_umode_config()
            ge = cfg["gradeExams"][gk]
            key = ge["answerKey"]
            correct = wrong = blank = 0
            for i in range(20):
                a = str(answers[i] or "").upper()
                if not a:
                    blank += 1
                elif a == key[i]:
                    correct += 1
                else:
                    wrong += 1
            net = round(correct - wrong / 3.0, 1)
            minutes = max(1, min(30, int(body.get("minutes") or 1)))
            suspicious = bool(body.get("suspicious"))
            status = "pending" if suspicious else "approved"
            result = {"correct": correct, "wrong": wrong, "blank": blank, "net": net, "minutes": minutes, "suspicious": suspicious}
            meta = cfg["studentMeta"].setdefault(sid, {})
            meta["timedExam"] = {
                "status": status,
                "answers": [str(a or "").upper() for a in answers],
                "result": result,
                "elapsedSec": int(body.get("elapsedSec") or minutes * 60),
            }
            kv_set("umode_config", cfg)
            return self.send_json({"ok": True, "status": status, "result": result, "answerKey": key})

        if path == "/api/umode/student-state":
            sess = self.current_sess()
            if not sess:
                return self.send_json({"error": "Giriş gerekli"}, status=401)
            body = self.read_json() or {}
            sid = str(body.get("studentId") or sess.get("studentId") or "")
            if sess["role"] != "teacher" and sid != sess.get("studentId"):
                return self.send_json({"error": "Yetkisiz"}, status=403)
            cfg = get_umode_config()
            meta = cfg["studentMeta"].setdefault(sid, {})
            for allowed in ("avatarId", "vaultOpened", "selectedPoolIdx"):
                if allowed in body:
                    meta[allowed] = body[allowed]
            kv_set("umode_config", cfg)
            return self.send_json({"ok": True})

        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_PUT(self):
        path = urlparse(self.path).path

        if path == "/api/state":
            sess = self.current_sess()
            if not sess:
                return self.send_json({"error": "Giriş gerekli"}, status=401)
            body = self.read_json()
            if not isinstance(body, dict):
                return self.send_json({"error": "Geçersiz veri"}, status=400)
            if sess["role"] == "teacher":
                kv_set("state", body)
                # Ensure auth store has entries for any newly added students
                get_auth()
                return self.send_json({"ok": True})
            full_state = kv_get("state")
            if full_state is None:
                return self.send_json({"error": "Veri yok"}, status=404)
            merged = merge_parent_state(full_state, body, sess["studentId"])
            kv_set("state", merged)
            return self.send_json({"ok": True})

        if path == "/api/umode/config":
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            body = self.read_json()
            if not isinstance(body, dict):
                return self.send_json({"error": "Geçersiz ayar"}, status=400)
            cfg = get_umode_config()
            for k in ("uModeEnabled", "examWeekX2", "rewardMode", "rewardPool", "sharedMonthlyReward"):
                if k in body:
                    cfg[k] = body[k]
            if isinstance(body.get("gradeExams"), dict):
                for g in GRADE_KEYS:
                    if isinstance(body["gradeExams"].get(g), dict):
                        inc = body["gradeExams"][g]
                        if isinstance(inc.get("title"), str):
                            cfg["gradeExams"][g]["title"] = inc["title"]
                        if isinstance(inc.get("answerKey"), list) and len(inc["answerKey"]) == 20:
                            cfg["gradeExams"][g]["answerKey"] = [str(x).upper() for x in inc["answerKey"]]
                        if isinstance(inc.get("schedule"), dict):
                            cfg["gradeExams"][g]["schedule"] = inc["schedule"]
            if isinstance(body.get("studentMeta"), dict):
                for sid, sm in body["studentMeta"].items():
                    if isinstance(sm, dict):
                        cur = cfg["studentMeta"].setdefault(sid, {})
                        cur.update(sm)
            kv_set("umode_config", cfg)
            return self.send_json({"ok": True})

        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path.startswith("/api/umode/pdf/"):
            sess = self.current_sess()
            if not sess or sess["role"] != "teacher":
                return self.send_json({"error": "Yetkisiz"}, status=403)
            gk = grade_key_of(path.rsplit("/", 1)[-1])
            fpath = os.path.join(PDF_DIR, f"exam_grade_{gk}.pdf")
            if os.path.isfile(fpath):
                try:
                    os.remove(fpath)
                except OSError:
                    pass
            with DB_LOCK, db_conn() as conn:
                conn.execute("DELETE FROM grade_pdfs WHERE grade=?", (gk,))
            return self.send_json({"ok": True})
        self.send_response(404)
        self.end_headers()
        self.wfile.write(b"Not Found")

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "4175"))
    host = os.environ.get("HOST", "0.0.0.0")
    print(f"U-Note & U-Mode Server: http://localhost:{port}/  (DATA_DIR={DATA_DIR})")
    ThreadingHTTPServer((host, port), Handler).serve_forever()

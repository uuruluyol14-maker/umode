/**
 * U-Note & U-Mode — Full-Stack Local & Render Server (Node.js, Zero External Dependencies)
 * Compatible with Render Paid Web Service (runtime: node) + 1 GB Persistent Disk (DATA_DIR).
 */
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const ROOT = __dirname;
const DATA_DIR = path.resolve(process.env.DATA_DIR || path.join(ROOT, 'data'));
const PDF_DIR = path.join(DATA_DIR, 'pdfs');
const STORE_PATH = path.join(DATA_DIR, 'unote_store.json');

fs.mkdirSync(DATA_DIR, { recursive: true });
fs.mkdirSync(PDF_DIR, { recursive: true });

const SESSION_TTL_SEC = 14 * 24 * 3600; // 14 days
const MAX_PDF_BYTES = 25 * 1024 * 1024; // 25 MB
const MAX_JSON_BYTES = 20 * 1024 * 1024; // 20 MB
const ENV_TEACHER_PW = (process.env.TEACHER_PASSWORD || '').trim();
const DEFAULT_TEACHER_PW = ENV_TEACHER_PW || 'ugur2026';

const STATIC_FILES = {
  '/': ['index.html', 'text/html; charset=utf-8'],
  '/index.html': ['index.html', 'text/html; charset=utf-8'],
  '/fen-paneli.html': ['fen-paneli.html', 'text/html; charset=utf-8'],
  '/U-Mode_YolHaritasi.html': ['U-Mode_YolHaritasi.html', 'text/html; charset=utf-8'],
  '/U-Mode_Logo.png': ['U-Mode_Logo.png', 'image/png'],
  '/fen-brand-logo.png': ['fen-brand-logo.png', 'image/png'],
  '/fen-logo.svg': ['fen-logo.svg', 'image/svg+xml'],
  '/fen-logo-lockup.svg': ['fen-logo-lockup.svg', 'image/svg+xml'],
  '/login-teacher-3d.jpg': ['login-teacher-3d.jpg', 'image/jpeg'],
  '/login-parent-3d.jpg': ['login-parent-3d.jpg', 'image/jpeg'],
};

const KARMA_DEFAULT_KEY = 'BACDCABDBACDCABDBACD'.split('');
const GRADE_KEYS = ['8', '7', '6', '5'];
const GRADE_LABELS = { '8': '8. Sınıf', '7': '7. Sınıf', '6': '6. Sınıf', '5': '5. Sınıf' };

function trLower(s) {
  return String(s ?? '').replace(/I/g, 'ı').replace(/İ/g, 'i').toLowerCase().trim();
}

function demoParentPw(student) {
  const name = String(student?.name || 'veli');
  const slug = trLower(name).replace(/[^a-zçğıöşü]/g, '');
  return (slug || 'veli') + '123';
}

function gradeKeyOf(gradeStr) {
  for (const ch of String(gradeStr || '')) {
    if (ch === '5' || ch === '6' || ch === '7' || ch === '8') return ch;
  }
  return '8';
}

function defaultUmodeConfig() {
  const gradeExams = {};
  for (const g of GRADE_KEYS) {
    gradeExams[g] = {
      title: `${GRADE_LABELS[g]} Fen Branş Denemesi (20 Soru)`,
      answerKey: [...KARMA_DEFAULT_KEY],
      schedule: {
        enabled: false,
        days: [1, 2, 3, 4, 5, 6, 0],
        startTime: '19:00',
        endTime: '20:00',
      },
    };
  }
  return {
    uModeEnabled: true,
    examWeekX2: false,
    rewardMode: 'pool',
    rewardPool: [
      'Seçeceğin 1 okuma kitabı veya bilim dergisi',
      'Derste özel kahve / sıcak çikolata & tatlı ikramı',
      'Favori kalem / defter kırtasiye hediyesi',
    ],
    sharedMonthlyReward: 'Seçeceğin 1 kitap veya derste kahve/tatlı ikramı — hocandan teslim al!',
    gradeExams,
    studentMeta: {},
  };
}

// Persistent JSON store with atomic writes (safe across Render restarts/redeploys on Persistent Disk)
let store = {
  auth: {
    teacherPassword: DEFAULT_TEACHER_PW,
    teacherPasswordChanged: false,
    parents: {},
    students: {},
  },
  state: null,
  umode_config: null,
  grade_pdfs: {},
  sessions: {},
};

function loadStore() {
  try {
    if (fs.existsSync(STORE_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(STORE_PATH, 'utf8'));
      if (parsed && typeof parsed === 'object') {
        store = {
          auth: parsed.auth || store.auth,
          state: parsed.state ?? null,
          umode_config: parsed.umode_config ?? null,
          grade_pdfs: parsed.grade_pdfs || {},
          sessions: parsed.sessions || {},
        };
      }
    }
  } catch (e) {
    console.error('Store load error:', e.message);
  }
  if (!store.auth || typeof store.auth !== 'object') {
    store.auth = { teacherPassword: DEFAULT_TEACHER_PW, teacherPasswordChanged: false, parents: {}, students: {} };
  }
  if (ENV_TEACHER_PW && !store.auth.teacherPasswordChanged) {
    store.auth.teacherPassword = ENV_TEACHER_PW;
  }
  if (!store.auth.teacherPassword) store.auth.teacherPassword = DEFAULT_TEACHER_PW;
  store.auth.parents = store.auth.parents || {};
  store.auth.students = store.auth.students || {};
  saveStore();
}

function saveStore() {
  const tmp = `${STORE_PATH}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(store), 'utf8');
  fs.renameSync(tmp, STORE_PATH);
}

loadStore();

function getAuth() {
  const auth = store.auth;
  const st = store.state;
  if (st && Array.isArray(st.students)) {
    let changed = false;
    for (const s of st.students) {
      const sid = s?.id;
      if (!sid) continue;
      if (!auth.parents[sid]) {
        auth.parents[sid] = String(s.parentPassword || '').trim() || demoParentPw(s);
        changed = true;
      }
      if (!auth.students[sid]) {
        auth.students[sid] = auth.parents[sid];
        changed = true;
      }
    }
    if (changed) saveStore();
  }
  return auth;
}

function getUmodeConfig() {
  const cfg = store.umode_config;
  const base = defaultUmodeConfig();
  if (cfg && typeof cfg === 'object') {
    for (const k of ['uModeEnabled', 'examWeekX2', 'rewardMode', 'rewardPool', 'sharedMonthlyReward']) {
      if (k in cfg) base[k] = cfg[k];
    }
    if (cfg.gradeExams && typeof cfg.gradeExams === 'object') {
      for (const g of GRADE_KEYS) {
        const inc = cfg.gradeExams[g];
        if (!inc || typeof inc !== 'object') continue;
        if (typeof inc.title === 'string' && inc.title.trim()) base.gradeExams[g].title = inc.title.trim();
        if (Array.isArray(inc.answerKey) && inc.answerKey.length === 20) {
          base.gradeExams[g].answerKey = inc.answerKey.slice(0, 20).map(x => String(x).toUpperCase());
        }
        if (inc.schedule && typeof inc.schedule === 'object') {
          const sc = inc.schedule;
          const rawDays = Array.isArray(sc.days) ? sc.days : (Array.isArray(sc.weekdays) ? sc.weekdays : [1, 2, 3, 4, 5, 6, 0]);
          const days = rawDays.map(Number).filter(d => Number.isInteger(d) && d >= 0 && d <= 6);
          base.gradeExams[g].schedule = {
            enabled: Boolean(sc.enabled),
            days: days.length ? days : [1, 2, 3, 4, 5, 6, 0],
            startTime: String(sc.startTime || sc.start || '19:00').slice(0, 5),
            endTime: String(sc.endTime || sc.end || '20:00').slice(0, 5),
          };
        }
      }
    }
    if (cfg.studentMeta && typeof cfg.studentMeta === 'object') {
      base.studentMeta = cfg.studentMeta;
    }
  }
  return base;
}

function getPdfMeta() {
  const out = {};
  for (const [grade, meta] of Object.entries(store.grade_pdfs || {})) {
    const fpath = path.join(PDF_DIR, `exam_grade_${grade}.pdf`);
    if (fs.existsSync(fpath)) {
      out[grade] = {
        filename: meta.filename,
        size: meta.size,
        updatedAt: meta.updatedAt,
      };
    }
  }
  return out;
}

function isGradeExamOpenNow(gradeCfg) {
  const sc = gradeCfg?.schedule || {};
  if (!sc.enabled) return true;
  const days = Array.isArray(sc.days) && sc.days.length ? sc.days : [1, 2, 3, 4, 5, 6, 0];
  const [sh, sm] = String(sc.startTime || '19:00').split(':').map(Number);
  const [eh, em] = String(sc.endTime || '20:00').split(':').map(Number);
  if (Number.isNaN(sh) || Number.isNaN(sm) || Number.isNaN(eh) || Number.isNaN(em)) return true;

  // Europe/Istanbul is permanently UTC+3
  const nowIstMs = Date.now() + 3 * 3600 * 1000;
  const nowIst = new Date(nowIstMs);
  for (const off of [-1, 0]) {
    const base = new Date(Date.UTC(nowIst.getUTCFullYear(), nowIst.getUTCMonth(), nowIst.getUTCDate() + off, 0, 0, 0));
    const jsDay = base.getUTCDay(); // Sun=0, Mon=1..Sat=6
    if (!days.includes(jsDay)) continue;
    const startMs = base.getTime() + (sh * 60 + sm) * 60 * 1000;
    let endMs = base.getTime() + (eh * 60 + em) * 60 * 1000;
    if (endMs <= startMs) endMs += 24 * 3600 * 1000;
    if (nowIstMs >= startMs && nowIstMs <= endMs) return true;
  }
  return false;
}

function createSession(role, studentId = null) {
  const token = crypto.randomBytes(32).toString('base64url');
  const now = Math.floor(Date.now() / 1000);
  for (const [t, s] of Object.entries(store.sessions)) {
    if (!s || s.expiresAt < now) delete store.sessions[t];
  }
  store.sessions[token] = { token, role, studentId, createdAt: now, expiresAt: now + SESSION_TTL_SEC };
  saveStore();
  return token;
}

function getSession(token) {
  if (!token) return null;
  const now = Math.floor(Date.now() / 1000);
  const s = store.sessions[token];
  if (!s || s.expiresAt < now) {
    if (s) {
      delete store.sessions[token];
      saveStore();
    }
    return null;
  }
  return { token: s.token, role: s.role, studentId: s.studentId };
}

function deleteSession(token) {
  if (!token || !store.sessions[token]) return;
  delete store.sessions[token];
  saveStore();
}

function filterStateForParent(fullState, sid) {
  if (!fullState || typeof fullState !== 'object') return null;
  const students = (fullState.students || []).filter(s => s && s.id === sid);
  if (!students.length) return null;
  const stClean = { ...students[0] };
  delete stClean.parentPassword;
  return {
    students: [stClean],
    records: { [sid]: fullState.records?.[sid] || {} },
    attendance: { [sid]: fullState.attendance?.[sid] || [] },
    attendancePayments: { [sid]: fullState.attendancePayments?.[sid] || [] },
    messages: (fullState.messages || []).filter(m => m && m.studentId === sid),
    announcements: { [sid]: fullState.announcements?.[sid] || null },
    lessons: (fullState.lessons || []).filter(l => l && l.studentId === sid),
    charges: (fullState.charges || []).filter(c => c && c.studentId === sid),
    topicProgress: { [sid]: fullState.topicProgress?.[sid] || {} },
    pdfs: { [sid]: fullState.pdfs?.[sid] },
    slots: fullState.slots || [],
    agentDrafts: [],
    dailyReports: [],
    quickNotes: [],
    stickyNotes: [],
    uModeEnabled: fullState.uModeEnabled ?? true,
    slotCapMigratedTo2: fullState.slotCapMigratedTo2 ?? true,
  };
}

function mergeParentState(fullState, incoming, sid) {
  if (!fullState || typeof fullState !== 'object' || !incoming || typeof incoming !== 'object') return fullState;
  const incStu = (incoming.students || []).find(s => s && s.id === sid);
  if (incStu && incStu.parentLastSeenAt) {
    for (const s of fullState.students || []) {
      if (s && s.id === sid) {
        s.parentLastSeenAt = Math.max(Number(s.parentLastSeenAt || 0), Number(incStu.parentLastSeenAt));
      }
    }
  }
  const incRecs = incoming.records?.[sid];
  if (incRecs && typeof incRecs === 'object') {
    fullState.records = fullState.records || {};
    fullState.records[sid] = fullState.records[sid] || {};
    const fullRecs = fullState.records[sid];
    for (const [area, items] of Object.entries(incRecs)) {
      if (!Array.isArray(items)) continue;
      fullRecs[area] = fullRecs[area] || [];
      const curList = fullRecs[area];
      const byId = new Map(curList.filter(r => r && r.id).map(r => [r.id, r]));
      for (const item of items) {
        if (!item || typeof item !== 'object' || !item.id) continue;
        if (byId.has(item.id)) {
          const cur = byId.get(item.id);
          if (item.parentReadAt && !cur.parentReadAt) cur.parentReadAt = item.parentReadAt;
          if (area === 'Performans Analizi' && item.umodeExam) Object.assign(cur, item);
        } else if (area === 'Performans Analizi' && item.umodeExam) {
          curList.push(item);
        }
      }
    }
  }
  // Announcements read status
  if (incoming.announcements?.[sid]?.parentReadAt && fullState.announcements?.[sid]) {
    if (!fullState.announcements[sid].parentReadAt) {
      fullState.announcements[sid].parentReadAt = incoming.announcements[sid].parentReadAt;
    }
  }
  // Messages: allow parent to send/delete own messages & mark teacher messages readByParentAt
  const incMsgs = (incoming.messages || []).filter(m => m && typeof m === 'object' && m.studentId === sid);
  fullState.messages = fullState.messages || [];
  const curMsgs = fullState.messages;
  const curById = new Map(curMsgs.filter(m => m && m.id).map(m => [m.id, m]));
  const incIds = new Set(incMsgs.map(m => m.id).filter(Boolean));
  for (const m of incMsgs) {
    if (!m.id) continue;
    const author = m.author || m.from;
    if (curById.has(m.id)) {
      const cur = curById.get(m.id);
      if ((cur.author || cur.from) === 'teacher' && m.readByParentAt && !cur.readByParentAt) {
        cur.readByParentAt = m.readByParentAt;
      }
    } else if (author === 'parent') {
      curMsgs.push(m);
      curById.set(m.id, m);
    }
  }
  fullState.messages = curMsgs.filter(
    m => !(m && typeof m === 'object' && m.studentId === sid && (m.author || m.from) === 'parent' && !incIds.has(m.id))
  );
  // Slots: allow booking/cancelling own sid
  if (Array.isArray(incoming.slots) && Array.isArray(fullState.slots)) {
    const incById = new Map(incoming.slots.filter(sl => sl && sl.id).map(sl => [sl.id, sl]));
    for (const sl of fullState.slots) {
      const isl = incById.get(sl?.id);
      if (!isl) continue;
      const bookings = Array.isArray(sl.bookings) ? [...sl.bookings] : [];
      const wants = Array.isArray(isl.bookings) && isl.bookings.includes(sid);
      const cap = Number(sl.capacity || 2);
      if (wants && !bookings.includes(sid) && bookings.length < cap) bookings.push(sid);
      else if (!wants && bookings.includes(sid)) bookings.splice(bookings.indexOf(sid), 1);
      sl.bookings = bookings;
    }
  }
  return fullState;
}

function getToken(req) {
  const authHdr = String(req.headers.authorization || '');
  if (authHdr.toLowerCase().startsWith('bearer ')) return authHdr.slice(7).trim();
  const cookie = String(req.headers.cookie || '');
  for (const part of cookie.split(';')) {
    const idx = part.indexOf('=');
    if (idx < 0) continue;
    const k = part.slice(0, idx).trim();
    const v = part.slice(idx + 1).trim();
    if (k === 'unote_sid' && v) return v;
  }
  return null;
}

function readBody(req, maxBytes) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', chunk => {
      total += chunk.length;
      if (total > maxBytes) {
        reject(new Error('PAYLOAD_TOO_LARGE'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

async function readJson(req) {
  try {
    const buf = await readBody(req, MAX_JSON_BYTES);
    if (!buf.length) return null;
    return JSON.parse(buf.toString('utf8'));
  } catch {
    return null;
  }
}

function sendPayload(req, res, buf, contentType, status = 200, extraHeaders = {}) {
  const acceptGzip = String(req.headers['accept-encoding'] || '').includes('gzip');
  const compressible = !contentType.startsWith('image/') && !contentType.startsWith('application/pdf');
  const useGzip = acceptGzip && compressible && buf.length > 1024;
  const out = useGzip ? zlib.gzipSync(buf, { level: 6 }) : buf;
  const headers = {
    'Content-Type': contentType,
    'Content-Length': String(out.length),
    'Cache-Control': 'no-store',
    ...extraHeaders,
  };
  if (useGzip) headers['Content-Encoding'] = 'gzip';
  res.writeHead(status, headers);
  res.end(out);
}

function sendJson(req, res, obj, status = 200, extraHeaders = {}) {
  const buf = Buffer.from(JSON.stringify(obj), 'utf8');
  sendPayload(req, res, buf, 'application/json; charset=utf-8', status, extraHeaders);
}

const server = http.createServer(async (req, res) => {
  try {
    const urlObj = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
    const pathname = urlObj.pathname;
    const method = (req.method || 'GET').toUpperCase();
    const sess = getSession(getToken(req));

    // ===== GET =====
    if (method === 'GET') {
      if (pathname === '/api/health') {
        return sendJson(req, res, { ok: true, serverTime: Date.now(), runtime: 'node' });
      }
      if (pathname === '/api/auth/me') {
        if (!sess) return sendJson(req, res, { authenticated: false });
        return sendJson(req, res, { authenticated: true, role: sess.role, studentId: sess.studentId });
      }
      if (pathname === '/api/auth/parent-passwords') {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const auth = getAuth();
        return sendJson(req, res, { parents: auth.parents || {}, students: auth.students || {} });
      }
      if (pathname === '/api/state') {
        if (!sess) return sendJson(req, res, { error: 'Giriş gerekli' }, 401);
        if (sess.role === 'teacher') {
          return sendJson(req, res, { hasState: store.state !== null, state: store.state });
        }
        const filtered = filterStateForParent(store.state, sess.studentId);
        return sendJson(req, res, { hasState: filtered !== null, state: filtered });
      }
      if (pathname === '/api/umode/config') {
        const cfg = getUmodeConfig();
        const pdfs = getPdfMeta();
        const isTeacher = Boolean(sess && sess.role === 'teacher');
        const outExams = {};
        for (const g of GRADE_KEYS) {
          const ge = cfg.gradeExams[g];
          const item = {
            title: ge.title,
            schedule: ge.schedule,
            pdf: pdfs[g] || null,
            isOpenNow: isGradeExamOpenNow(ge),
          };
          if (isTeacher) item.answerKey = ge.answerKey;
          outExams[g] = item;
        }
        const stuMeta = isTeacher
          ? cfg.studentMeta
          : (sess?.studentId ? { [sess.studentId]: cfg.studentMeta[sess.studentId] || {} } : {});
        return sendJson(req, res, {
          uModeEnabled: cfg.uModeEnabled,
          examWeekX2: cfg.examWeekX2,
          rewardMode: cfg.rewardMode,
          rewardPool: cfg.rewardPool,
          sharedMonthlyReward: cfg.sharedMonthlyReward,
          gradeExams: outExams,
          studentMeta: stuMeta,
          serverTime: Date.now(),
        });
      }
      if (pathname.startsWith('/api/umode/pdf/')) {
        const gk = gradeKeyOf(pathname.split('/').pop());
        const isTeacher = Boolean(sess && sess.role === 'teacher');
        const cfg = getUmodeConfig();
        if (!isTeacher) {
          if (!sess) return sendJson(req, res, { error: 'Giriş gerekli' }, 401);
          if (!isGradeExamOpenNow(cfg.gradeExams[gk])) {
            return sendJson(req, res, { error: 'Deneme şu an saat kilidiyle kapalı' }, 403);
          }
        }
        const fpath = path.join(PDF_DIR, `exam_grade_${gk}.pdf`);
        if (!fs.existsSync(fpath)) return sendJson(req, res, { error: 'PDF bulunamadı' }, 404);
        return sendPayload(req, res, fs.readFileSync(fpath), 'application/pdf');
      }
      if (pathname in STATIC_FILES) {
        const [fname, mime] = STATIC_FILES[pathname];
        const fpath = path.join(ROOT, fname);
        if (fs.existsSync(fpath)) {
          return sendPayload(req, res, fs.readFileSync(fpath), mime);
        }
      }
      res.writeHead(404);
      return res.end('Not Found');
    }

    // ===== POST =====
    if (method === 'POST') {
      if (pathname === '/api/auth/login') {
        const body = (await readJson(req)) || {};
        const role = String(body.role || 'teacher');
        const pw = String(body.password || '').trim();
        const auth = getAuth();
        if (role === 'teacher') {
          if (pw === String(auth.teacherPassword || DEFAULT_TEACHER_PW)) {
            const tok = createSession('teacher', null);
            const cookie = `unote_sid=${tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${SESSION_TTL_SEC}`;
            return sendJson(req, res, { ok: true, role: 'teacher', studentId: null, token: tok }, 200, { 'Set-Cookie': cookie });
          }
          return sendJson(req, res, { ok: false, error: 'Şifre hatalı.' }, 401);
        }
        const st = store.state || {};
        const validIds = new Set((st.students || []).map(s => s?.id).filter(Boolean));
        const pwLow = trLower(pw);
        const findSid = exact => {
          for (const mp of [auth.parents || {}, auth.students || {}]) {
            for (const [sid, val] of Object.entries(mp)) {
              if (!validIds.has(sid)) continue;
              const v = String(val || '').trim();
              if (!v) continue;
              if ((exact && v === pw) || (!exact && trLower(v) === pwLow)) return sid;
            }
          }
          for (const s of st.students || []) {
            const v = String(s?.parentPassword || '').trim();
            if (v && ((exact && v === pw) || (!exact && trLower(v) === pwLow))) return s.id;
          }
          return null;
        };
        const sid = findSid(true) || findSid(false);
        if (sid) {
          const sessRole = role === 'student' ? 'student' : 'parent';
          const tok = createSession(sessRole, sid);
          const cookie = `unote_sid=${tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${SESSION_TTL_SEC}`;
          return sendJson(req, res, { ok: true, role: sessRole, studentId: sid, token: tok }, 200, { 'Set-Cookie': cookie });
        }
        return sendJson(req, res, { ok: false, error: 'Şifre hatalı. Öğretmeninize danışın.' }, 401);
      }
      if (pathname === '/api/auth/logout') {
        deleteSession(getToken(req));
        return sendJson(req, res, { ok: true }, 200, { 'Set-Cookie': 'unote_sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0' });
      }
      if (pathname === '/api/auth/teacher-password') {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const body = (await readJson(req)) || {};
        const cur = String(body.currentPassword || '').trim();
        const nw = String(body.newPassword || '').trim();
        const auth = getAuth();
        if (cur !== String(auth.teacherPassword || DEFAULT_TEACHER_PW)) {
          return sendJson(req, res, { error: 'Mevcut şifre hatalı.' }, 400);
        }
        if (nw.length < 8) return sendJson(req, res, { error: 'Yeni şifre en az 8 karakter olmalı.' }, 400);
        auth.teacherPassword = nw;
        auth.teacherPasswordChanged = true;
        saveStore();
        return sendJson(req, res, { ok: true });
      }
      if (pathname === '/api/auth/parent-password') {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const body = (await readJson(req)) || {};
        const sid = String(body.studentId || '').trim();
        const nw = String(body.newPassword || body.password || '').trim();
        if (!sid || !nw) return sendJson(req, res, { error: 'Öğrenci ve şifre zorunludur.' }, 400);
        const auth = getAuth();
        auth.parents[sid] = nw;
        auth.students[sid] = nw;
        if (store.state && Array.isArray(store.state.students)) {
          for (const s of store.state.students) {
            if (s && s.id === sid) s.parentPassword = nw;
          }
        }
        saveStore();
        return sendJson(req, res, { ok: true, studentId: sid, password: nw });
      }
      if (pathname.startsWith('/api/umode/pdf/')) {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const gk = gradeKeyOf(pathname.split('/').pop());
        let raw;
        try {
          raw = await readBody(req, MAX_PDF_BYTES);
        } catch {
          return sendJson(req, res, { error: 'PDF boyutu geçersiz (maks 25 MB)' }, 400);
        }
        if (!raw || !raw.length) return sendJson(req, res, { error: 'PDF boş' }, 400);
        const fname = path.basename(urlObj.searchParams.get('name') || `${gk}_sinif_deneme.pdf`).slice(0, 140) || `${gk}_sinif_deneme.pdf`;
        const fpath = path.join(PDF_DIR, `exam_grade_${gk}.pdf`);
        const tmp = `${fpath}.${process.pid}.tmp`;
        fs.writeFileSync(tmp, raw);
        fs.renameSync(tmp, fpath);
        const now = Math.floor(Date.now() / 1000);
        store.grade_pdfs[gk] = { filename: fname, size: raw.length, updatedAt: now };
        saveStore();
        return sendJson(req, res, { ok: true, grade: gk, filename: fname, size: raw.length, updatedAt: now });
      }
      if (pathname === '/api/umode/grade-exam') {
        if (!sess) return sendJson(req, res, { error: 'Giriş gerekli' }, 401);
        const body = (await readJson(req)) || {};
        const sid = String(body.studentId || sess.studentId || '');
        if (sess.role !== 'teacher' && sid !== sess.studentId) return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const gk = gradeKeyOf(body.grade || '8');
        const answers = body.answers;
        if (!Array.isArray(answers) || answers.length !== 20) {
          return sendJson(req, res, { error: '20 cevap gerekli' }, 400);
        }
        const cfg = getUmodeConfig();
        const key = cfg.gradeExams[gk].answerKey;
        let correct = 0, wrong = 0, blank = 0;
        for (let i = 0; i < 20; i++) {
          const a = String(answers[i] || '').toUpperCase();
          if (!a) blank++;
          else if (a === key[i]) correct++;
          else wrong++;
        }
        const net = Math.round((correct - wrong / 3) * 10) / 10;
        const minutes = Math.max(1, Math.min(30, Number(body.minutes) || 1));
        const suspicious = Boolean(body.suspicious);
        const status = suspicious ? 'pending' : 'approved';
        const result = { correct, wrong, blank, net, minutes, suspicious };
        cfg.studentMeta[sid] = cfg.studentMeta[sid] || {};
        cfg.studentMeta[sid].timedExam = {
          status,
          answers: answers.map(a => String(a || '').toUpperCase()),
          result,
          elapsedSec: Number(body.elapsedSec) || minutes * 60,
        };
        store.umode_config = cfg;
        saveStore();
        return sendJson(req, res, { ok: true, status, result, answerKey: key });
      }
      if (pathname === '/api/umode/student-state') {
        if (!sess) return sendJson(req, res, { error: 'Giriş gerekli' }, 401);
        const body = (await readJson(req)) || {};
        const sid = String(body.studentId || sess.studentId || '');
        if (sess.role !== 'teacher' && sid !== sess.studentId) return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const cfg = getUmodeConfig();
        cfg.studentMeta[sid] = cfg.studentMeta[sid] || {};
        for (const allowed of ['avatarId', 'vaultOpened', 'selectedPoolIdx']) {
          if (allowed in body) cfg.studentMeta[sid][allowed] = body[allowed];
        }
        store.umode_config = cfg;
        saveStore();
        return sendJson(req, res, { ok: true });
      }
      res.writeHead(404);
      return res.end('Not Found');
    }

    // ===== PUT =====
    if (method === 'PUT') {
      if (pathname === '/api/state') {
        if (!sess) return sendJson(req, res, { error: 'Giriş gerekli' }, 401);
        const body = await readJson(req);
        if (!body || typeof body !== 'object') return sendJson(req, res, { error: 'Geçersiz veri' }, 400);
        if (sess.role === 'teacher') {
          store.state = body;
          getAuth();
          saveStore();
          return sendJson(req, res, { ok: true });
        }
        if (store.state === null) return sendJson(req, res, { error: 'Veri yok' }, 404);
        store.state = mergeParentState(store.state, body, sess.studentId);
        saveStore();
        return sendJson(req, res, { ok: true });
      }
      if (pathname === '/api/umode/config') {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const body = await readJson(req);
        if (!body || typeof body !== 'object') return sendJson(req, res, { error: 'Geçersiz ayar' }, 400);
        const cfg = getUmodeConfig();
        for (const k of ['uModeEnabled', 'examWeekX2', 'rewardMode', 'rewardPool', 'sharedMonthlyReward']) {
          if (k in body) cfg[k] = body[k];
        }
        if (body.gradeExams && typeof body.gradeExams === 'object') {
          for (const g of GRADE_KEYS) {
            const inc = body.gradeExams[g];
            if (!inc || typeof inc !== 'object') continue;
            if (typeof inc.title === 'string') cfg.gradeExams[g].title = inc.title;
            if (Array.isArray(inc.answerKey) && inc.answerKey.length === 20) {
              cfg.gradeExams[g].answerKey = inc.answerKey.map(x => String(x).toUpperCase());
            }
            if (inc.schedule && typeof inc.schedule === 'object') cfg.gradeExams[g].schedule = inc.schedule;
          }
        }
        if (body.studentMeta && typeof body.studentMeta === 'object') {
          for (const [sid, sm] of Object.entries(body.studentMeta)) {
            if (sm && typeof sm === 'object') {
              cfg.studentMeta[sid] = { ...(cfg.studentMeta[sid] || {}), ...sm };
            }
          }
        }
        store.umode_config = cfg;
        saveStore();
        return sendJson(req, res, { ok: true });
      }
      res.writeHead(404);
      return res.end('Not Found');
    }

    // ===== DELETE =====
    if (method === 'DELETE') {
      if (pathname.startsWith('/api/umode/pdf/')) {
        if (!sess || sess.role !== 'teacher') return sendJson(req, res, { error: 'Yetkisiz' }, 403);
        const gk = gradeKeyOf(pathname.split('/').pop());
        const fpath = path.join(PDF_DIR, `exam_grade_${gk}.pdf`);
        if (fs.existsSync(fpath)) {
          try { fs.unlinkSync(fpath); } catch {}
        }
        delete store.grade_pdfs[gk];
        saveStore();
        return sendJson(req, res, { ok: true });
      }
      res.writeHead(404);
      return res.end('Not Found');
    }

    res.writeHead(405);
    res.end('Method Not Allowed');
  } catch (err) {
    console.error('Server error:', err);
    res.writeHead(500, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ error: 'Sunucu hatası' }));
  }
});

const PORT = Number(process.env.PORT || 4175);
const HOST = process.env.HOST || '0.0.0.0';
server.listen(PORT, HOST, () => {
  console.log(`U-Note & U-Mode Node Server: http://${HOST}:${PORT}/ (DATA_DIR=${DATA_DIR})`);
});

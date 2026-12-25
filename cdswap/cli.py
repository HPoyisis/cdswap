"""cdswap: let several Claude Desktop accounts share the same Code sessions, archive and local routines, and switch the account the app is signed in to.

Claude Desktop stores data per account:
  ~/Library/Application Support/Claude/claude-code-sessions/<account>/<org>/
    local_<id>.json        session index (conversation bodies live in ~/.claude/projects, shared by all accounts)
    deleted_<id>           the app's own deletion marker (content = deletion time in ms)
    archived-sessions.idx  archive list (consistent with each json's isArchived)
    scheduled-tasks.json   local routine schedule
Sidebar groups and new-session defaults live in the Local Storage of the app's embedded web page and can't be
changed from outside (the config file is only a copy the app writes); cdswap only records the current account's
groups as a template, and after a switch /cdswap-groups applies it through the app's own tools.
Merging is three-way: remember how things looked after the last sync and only take copies that really changed since.
Files are changed only while the app is closed, and every file overwritten or deleted is backed up first. Conversation
files only ever get one Remote Control line appended (see plan_links).
"""
import argparse
import collections
import contextlib
import functools
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

from . import __version__

WIN = sys.platform == 'win32'
if WIN:
    import msvcrt
else:
    import fcntl


def _zh():
    """Traditional Chinese when CDSWAP_LANG or the system locale is Chinese; English otherwise."""
    v = (os.environ.get('CDSWAP_LANG') or os.environ.get('LC_ALL') or os.environ.get('LC_MESSAGES')
         or os.environ.get('LANG') or '')
    if not v and WIN:
        try:
            import ctypes
            return ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x04   # primary language: Chinese
        except Exception:
            return False
    return v.lower().startswith('zh')


ZH = _zh()


def t(en, zh):
    """Message in the current language (tests set ZH directly)."""
    return zh if ZH else en

APP_ID = 'com.anthropic.claudefordesktop'
DEFAULT_STATE = os.path.expanduser('~/.local/state/cdswap')


def win_data(local, roaming):
    """Windows: the app's data folder. Squirrel installs, and MSIX installs that replaced one, use Roaming\\Claude. A fresh MSIX install
    uses the package's private folder, and app versions of December 2026 move that to Claude-Data without telling (public reports:
    anthropics/claude-code issues 103068, 103860, 117298). An old folder can stay behind, so take the one whose config.json is newest.
    main() checks the choice against the running app (see app_elsewhere)."""
    def used(d):
        try:
            return os.path.getmtime(os.path.join(d, 'config.json')) if os.path.isdir(os.path.join(d, 'claude-code-sessions')) else 0
        except OSError:
            return 0
    return max((os.path.join(roaming, 'Claude'), os.path.join(local, 'Claude-Data', 'claude_pzs8sxrjxfjjc'),
                os.path.join(local, 'Packages', 'Claude_pzs8sxrjxfjjc', 'LocalCache', 'Roaming', 'Claude')), key=used)


if WIN:   # the log being written lives in Local for both kinds of install (Squirrel: probe of 2026-10-20; MSIX: 2026-12-23)
    _LOCAL = os.environ.get('LOCALAPPDATA') or os.path.expanduser(r'~\AppData\Local')
    APP_EXE_DIR = os.path.join(_LOCAL, 'AnthropicClaude')   # the real app is app-<version>\claude.exe; the root claude.exe is a launcher stub
    DEFAULT_ROOT = os.path.join(win_data(_LOCAL, os.environ.get('APPDATA') or os.path.expanduser(r'~\AppData\Roaming')), 'claude-code-sessions')
    APP_LOG = os.path.join(_LOCAL, 'Claude', 'logs', 'main.log')   # Roaming\Claude\logs also has one, but it hasn't been written since 2026-08
    WIN_APP_ID = 'com.squirrel.AnthropicClaude.claude'   # Start menu AppID (fixed for Squirrel installs)
    MSIX_DATA = os.path.join(_LOCAL, 'Packages', 'Claude_pzs8sxrjxfjjc')   # exists while the MSIX app is installed (it replaced a Squirrel install by itself, 2026-12-23)
    QUIT_HINT = t("choose Quit anyway in the app's dialog; if there is none, right-click the Claude icon in the system tray "
                  "(bottom-right of the taskbar) and choose Quit, or close the app's window if there is no icon either",
                  '在 app 跳出的視窗選「Quit anyway」（仍要結束）；沒有視窗的話，在工作列右下角系統匣的 Claude 圖示按右鍵選結束（Quit），連圖示都沒有就關掉 app 視窗')
    IMPORT_HINT = t('the app menu Troubleshooting › Import Claude Code CLI Sessions…',
                    'app 選單 Troubleshooting › Import Claude Code CLI Sessions…')
else:
    DEFAULT_ROOT = os.path.expanduser('~/Library/Application Support/Claude/claude-code-sessions')
    APP_LOG = os.path.expanduser('~/Library/Logs/Claude/main.log')
    QUIT_HINT = t('press Cmd+Q', '按 Cmd+Q')
    IMPORT_HINT = t("the app's menu bar Troubleshooting › Import Claude Code CLI Sessions… (if you can't find it, "
                    'type Import into the search box of the Help menu)',
                    'app 選單列 Troubleshooting › Import Claude Code CLI Sessions…（找不到就在選單列「說明」的搜尋框打 Import）')


def lock_nb(f):
    """Non-blocking exclusive lock; raises OSError if another cdswap holds it."""
    if WIN:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def importable_cli():
    """Terminal sessions the app detected but hasn't imported into the sidebar: the last Probe in the app log
    (minus any imports after it); 0 if the log can't be read."""
    try:
        with open(APP_LOG, 'rb') as f:
            f.seek(max(0, f.seek(0, 2) - 2_000_000))
            tail = f.read().decode('utf-8', 'ignore')
    except OSError:
        return 0
    n = 0
    for m in re.finditer(r'\[CCD-SessionRecovery\] (?:Probe: (\d+) importable|Recovery complete: recovered=(\d+))', tail):
        n = int(m.group(1)) if m.group(1) else max(0, n - int(m.group(2)))
    return n
CONFIG = 'claude_desktop_config.json'   # one level above root
PROJECTS = os.path.expanduser('~/.claude/projects')   # conversation files, shared by every account and the terminal
LINK_TAIL = 4 * 1024 * 1024
LINK_MAX = 64 * 1024   # a Remote Control line is about 300 bytes
UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
# Each account's own claude.ai connector settings: keep the target account's values when overwriting an existing copy
ACCOUNT_LOCAL = ('remoteMcpServersConfig', 'enabledMcpTools')
# Remote Control and cloud links: IDs of server-side objects owned by the account that made them (another account gets
# "Session ... not found", and at launch the app retries them: "Previous session is unavailable"), plus the switches that
# make the app reattach them. Each account keeps its own values and a new copy for another account gets none. Names from the
# app's session serializer and from the fields it drops when it copies a session itself (app as of 2026-12-18).
REMOTE_LOCAL = ('bridgeSessionIds', 'cloudSessionId', 'cloudSpawnedTasks', 'envScopeId', 'startedFromEnvironmentId',
                'pinCopyId', 'remoteClientLimits', 'remoteControlAsk', 'remoteControlAutoEligible', 'remoteControlAwaitsSignIn',
                'remoteControlCopyKeptToPark', 'remoteControlDescendant', 'remoteControlFollowsStarter',
                'remoteControlKeptServerCopyId', 'remoteControlLiveAtUpdateQuit', 'remoteControlSpawn',
                'remoteControlStartChoice', 'remoteControlUserEnabled', 'remoteControlUserRequested', 'remoteControlUserToggled')
# User-controlled fields that don't follow conversation progress: take the copy changed since the last sync
STATE_FIELDS = ('isArchived', 'isStarred', 'title')
RUN_FIELDS = ('lastRunAt', 'lastScheduledFor')
SCHED = 'scheduled-tasks.json'
ARCH = 'archived-sessions.idx'
TMP = '.cdswap-tmp-'
STATE_VERSION = 2
KEEP_BACKUPS = 10
DISK_MARGIN = 300 * 1024 * 1024
MISSING = object()


class FormatError(Exception):
    """An app file isn't in the expected format (the app may have been updated): always stop and write nothing."""


class Damaged(FormatError):
    """A login file can't be read at all; the message says how to get a good one back."""


def read_json(path):
    with open(path, 'rb') as f:
        raw = f.read()
    return raw, json.loads(raw)


def dumps(d, **kw):
    return json.dumps(d, ensure_ascii=False, **kw).encode('utf-8', 'surrogatepass')


def compact(d):
    return dumps(d, separators=(',', ':'))


def share(v, pool):
    """Keep equal JSON values once. Every session file carries its own copy of the account's claude.ai connector config
    (about 250 KB each, nearly always the same few connectors); holding all of them took about 3 GB for 3,000 sessions.
    Nothing changes these values in place (plan() copies dicts and replaces top-level keys), so equal ones can be one
    object. Lists are shared item by item too, because configs differ by one connector at a time."""
    k = hashlib.sha256(compact(v)).digest()
    got = pool.get(k)
    if got is None:
        if isinstance(v, list):
            v = [share(x, pool) if isinstance(x, (dict, list)) else x for x in v]
        got = pool[k] = v
    return got


def file_bytes(c):
    """A session file's bytes, so a new copy stays byte-identical to its source. Raw bytes aren't kept in memory (see
    share()): the file is read again and used only if it still holds the data that was planned with; otherwise that data
    is written out compactly."""
    try:
        with open(c['path'], 'rb') as f:
            raw = f.read()
        if json.loads(raw) == c['data']:
            return raw
    except (OSError, ValueError):
        pass
    return compact(c['data'])


def same(a, b):
    return (a is MISSING) == (b is MISSING) and (a is MISSING or a == b)


def merge3(base, vals):
    """Three-way merge. base = value after the last sync; vals = each account's current value (MISSING = absent), in priority order.

    Nobody changed it = base; dicts merge key by key recursively (different accounts changing different keys are all kept);
    a value changed in several places takes the first one by priority.
    """
    changed = [v for v in vals if not same(v, base)]
    if not changed:
        return base
    if isinstance(base, dict) and all(isinstance(v, dict) for v in vals):
        keys = list(base)
        for v in vals:
            keys += [k for k in v if k not in keys]
        out = {}
        for k in keys:
            r = merge3(base.get(k, MISSING), [v.get(k, MISSING) for v in vals])
            if r is not MISSING:
                out[k] = r
        return out
    return changed[0]


def latest(vals):
    """Compare only values of the same type (ISO strings or numbers); mixed types return None = keep the merged result."""
    vals = [v for v in vals if v is not None]
    if vals and (all(isinstance(v, str) for v in vals) or all(isinstance(v, (int, float)) for v in vals)):
        return max(vals)
    return None


def discover(root, pinned):
    """Return ({account: home org folder}, [skipped accounts], [warnings]).

    Home org = the org under the account that holds local_*.json; once determined it is pinned in state and reused,
    never re-derived from mtimes. Several accounts may share one home org (members of the same Team/Enterprise org):
    each still has its own <account>/<org> folder.
    """
    homes, skipped, warns = {}, [], []
    mapped = app_org_map(root)
    for acct in sorted(os.listdir(root)):
        adir = os.path.join(root, acct)
        if not (UUID.match(acct) and os.path.isdir(adir)):
            continue
        best = None
        for org in os.listdir(adir):
            odir = os.path.join(adir, org)
            if not (UUID.match(org) and os.path.isdir(odir)):
                continue
            mts = [os.path.getmtime(os.path.join(odir, f)) for f in os.listdir(odir)
                   if f.startswith('local_') and f.endswith('.json')]
            if mts and (best is None or max(mts) > best[0]):
                best = (max(mts), org)
        cand = best[1] if best else None
        if acct in pinned:
            org = pinned[acct]
            if not os.path.isdir(os.path.join(adir, org)):
                raise FormatError(t(f'account {acct[:8]}: org {org[:8]} used last time is gone',
                                    f'帳號 {acct[:8]} 上次用的 org {org[:8]} 不見了'))
            if cand and cand != org:
                warns.append(t(f'account {acct[:8]}: org {cand[:8]} also has recent sessions; still using {org[:8]} from last time'
                               ' (if the app really switched orgs, delete "homes" from state.json and run again)',
                               f'帳號 {acct[:8]} 的 org {cand[:8]} 最近也有 session，仍沿用上次的 {org[:8]}'
                               '（若 app 真的換了 org：刪掉 state.json 的 homes 再跑）'))
        elif cand:
            org = cand
        elif len(mapped.get(acct, [])) == 1 and os.path.isdir(os.path.join(adir, mapped[acct][0])):
            org = mapped[acct][0]   # new account with no sessions yet: use the app's own "account/org" record
        else:
            skipped.append(acct)
            continue
        homes[acct] = os.path.join(adir, org)
    return homes, skipped, warns


def app_org_map(root):
    """{account: [org]}: accounts that opened the Code tab leave an "account/org" key in claude_desktop_config.json (only key names are read)."""
    try:
        e = read_json(os.path.join(os.path.dirname(root), CONFIG))[1]['preferences']['epitaxyPrefs']['dframe-code-sections']
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    m = {}
    for k in e if isinstance(e, dict) else ():
        a, _, o = k.partition('/')
        if UUID.match(a) and UUID.match(o):
            m.setdefault(a, []).append(o)
    return m


def load_account(odir, pool):
    A = {'dir': odir, 'sessions': {}, 'tombs': {}, 'sched': None, 'arch': None, 'stale': []}
    for f in os.listdir(odir):
        p = os.path.join(odir, f)
        if f.startswith(TMP):
            A['stale'].append(p)   # temp file left by an interrupted run; removed on apply
        elif f.startswith('local_') and f.endswith('.json'):
            _, d = read_json(p)
            if not isinstance(d, dict) or d.get('sessionId') != f[:-5]:
                raise FormatError(t(f'{p}: sessionId does not match the file name', f'{p}：sessionId 與檔名不符'))
            st = os.stat(p)
            d = {k: share(v, pool) if isinstance(v, (dict, list)) else v for k, v in d.items()}
            A['sessions'][f[:-5]] = {'data': d, 'path': p, 'mtime_ns': st.st_mtime_ns, 'mode': st.st_mode & 0o777}
        elif f.startswith('deleted_'):
            if not UUID.match(f[len('deleted_'):]):
                raise FormatError(t(f'{p}: unexpected deletion marker file name', f'{p}：刪除標記檔名不符'))
            try:
                with open(p) as fh:
                    A['tombs']['local_' + f[len('deleted_'):]] = int(fh.read().strip())
            except ValueError:
                raise FormatError(t(f'{p}: deletion marker content is not a timestamp', f'{p}：刪除標記內容不是時間戳'))
    sp = os.path.join(odir, SCHED)
    if os.path.exists(sp):
        _, d = read_json(sp)
        if not (isinstance(d, dict) and isinstance(d.get('scheduledTasks'), list)
                and all(isinstance(x, dict) and isinstance(x.get('id'), str) for x in d['scheduledTasks'])):
            raise FormatError(t(f'{sp}: unexpected routine table format', f'{sp}：排程表格式不符'))
        A['sched'] = {'data': d, 'mtime': os.path.getmtime(sp), 'mode': os.stat(sp).st_mode & 0o777}
    ap = os.path.join(odir, ARCH)
    if os.path.exists(ap):
        _, d = read_json(ap)
        if not (isinstance(d, dict) and d.get('v') == 1 and isinstance(d.get('archived'), list)):
            raise FormatError(t(f'{ap}: unexpected archive list format', f'{ap}：封存清單格式不符'))
        A['arch'] = {'data': d, 'mode': os.stat(ap).st_mode & 0o777}
    return A


def activity(c):
    v = c['data'].get('lastActivityAt')
    return v if isinstance(v, (int, float)) else 0


def bare(x):
    """A cloud session ID without its prefix: the app writes session_<id>, Claude Code writes cse_<id>."""
    return x.split('_', 1)[-1]


def link_ids(d):
    """A session's cloud session IDs, or None if the field has a format we don't know."""
    v = d.get('bridgeSessionIds', [])
    return v if isinstance(v, list) and all(isinstance(x, str) for x in v) else None


SPAWN = 'remoteControlSpawn'
REMOTE_SWITCHES = tuple(k for k in REMOTE_LOCAL if k.startswith('remoteControl') or k == 'pinCopyId')   # they belong to one cloud session


def spawn_id(spawn):
    """The cloud session a session was started from (phone or claude.ai), or ''. The app finds the local session for a message from the
    phone only through this field: without it, it opens a second, empty session with the same title."""
    v = spawn.get('ccrSessionId') if isinstance(spawn, dict) else None
    return bare(v) if isinstance(v, str) else ''


@functools.lru_cache(maxsize=1)
def cleared_links(state_dir, bids):
    """What the one-time clearing of 0.1.5 took away, read from the backups (bids, oldest first):
    ({sid: [cloud session IDs]}, {sid: remoteControlSpawn})."""
    old, spawns = {}, {}

    def add(sid, ids):
        have = old.setdefault(sid, [])
        have += [i for i in ids if i not in have]
    for b in bids:
        bdir = os.path.join(state_dir, 'backups', b)
        try:   # a damaged backup only means fewer links back
            man = read_json(os.path.join(bdir, 'manifest.json'))[1]
            st = man.get('state') or {}
            for sid, ids in (st.get('old_links') or {}).items():   # found by an earlier run whose state was then restored away
                add(sid, ids)
            spawns.update(st.get('old_spawns') or {})
            # Take every backup from before the clearing: an interrupted clearing leaves two, each with part of the links
            saved = man['saved'] if st.get('sessions') and not st.get('remote_local') else []
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        for rel in saved:
            sid, ext = os.path.splitext(os.path.basename(rel))
            if ext != '.json' or not sid.startswith('local_'):
                continue
            try:
                with open(os.path.join(bdir, 'files', rel), 'rb') as f:
                    raw = f.read()
                if b'"bridgeSessionIds"' not in raw and b'"remoteControlSpawn"' not in raw:
                    continue
                d = json.loads(raw)
                ids = link_ids(d)
            except (OSError, ValueError, AttributeError):
                continue
            if ids:
                add(sid, ids)
            if spawn_id(d.get(SPAWN)):
                spawns[sid] = d[SPAWN]
    return old, spawns


def all_links(copies):
    """The cloud session IDs that any account's copy of a session has."""
    return list(dict.fromkeys(i for c in copies.values() for i in link_ids(c['data']) or []))


def plan_now(root, state_dir, relink=False):
    """plan() with the saved state, plus what 0.1.5 cleared if the state doesn't have it yet."""
    state = load_state(state_dir)
    if 'old_links' not in state or 'old_spawns' not in state:
        state['cleared'], state['cleared_spawns'] = cleared_links(state_dir, tuple(backups(state_dir)))
    return plan(root, state, relink)


def plan(root, state, relink=False):
    if state.get('version') != STATE_VERSION:
        state = {k: state[k] for k in ('old_links', 'cleared', 'old_spawns', 'cleared_spawns', 'owners', 'joined', 'phones') if k in state}
    prev = set(state.get('homes', {}))   # accounts in the last sync; a newly added account can't signal a deletion
    homes, skipped, warns = discover(root, state.get('homes', {}))
    pool = {}   # equal values shared across all accounts (see share())
    accts = {a: load_account(d, pool) for a, d in homes.items()}
    writes, removes, conflicts, notes = [], [], [], []   # writes: (path, bytes, mode, mtime_ns or None)
    count = {'new': 0, 'upd': 0, 'del': 0, 'arch': 0, 'sched': 0}
    # The app reads pins straight from isStarred, but the first time an account opens in a current app version, the app also
    # copies that account's old pins from its former store into isStarred (once per account, seen 2026-12-19 and 12-22). That
    # looks exactly like a user change, so only trust pin changes from accounts that have run /cdswap-groups once (pins_ok).
    pins_ok, pins_held = pins_trusted(state), {}
    new_state = {'version': STATE_VERSION, 'homes': {a: os.path.basename(d) for a, d in homes.items()}, 'pins_ok': sorted(pins_ok),
                 'remote_local': True}
    # Before 0.1.5 the REMOTE_LOCAL fields were copied to every account, so no copy shows which account owns its IDs:
    # clear them once in every account, after which each account keeps its own
    reset_remote = bool(state.get('sessions')) and not state.get('remote_local')
    for A in accts.values():
        removes += A['stale']

    # ── sessions ──
    tomb = {}
    for A in accts.values():
        for sid, ts in A['tombs'].items():
            tomb[sid] = max(ts, tomb.get(sid, 0))
    sids = set(tomb)
    for A in accts.values():
        sids |= set(A['sessions'])
    base_sess, sess_state = state.get('sessions', {}), {}

    # The app lists a cloud copy as a session of its own unless some local session has its ID, so clearing the links made every
    # old copy show up. IDs of one account share their first 6 characters (seen on 4 accounts, 2026-12-22): learn whose they are
    # from the links made since the clearing, and give each account only its own IDs back. A session that is deleted in one
    # account and still used in another was never cleared, so it teaches nothing; what it holds in the first run counts as old.
    live = sids - set(tomb)
    left = {sid for A in accts.values() for sid, c in A['sessions'].items() if sid in tomb and activity(c) > tomb[sid]}
    first = 'old_links' not in state
    old_links = dict(state.get('cleared' if first else 'old_links') or {})
    old_spawns = dict(state.get('old_spawns' if 'old_spawns' in state else 'cleared_spawns') or {})

    def copies_of(sid):
        return {a: A['sessions'][sid] for a, A in accts.items() if sid in A['sessions']}

    def born(sid):
        return max([t for c in copies_of(sid).values() for t in [c['data'].get('createdAt')] if isinstance(t, (int, float))], default=0)
    def merge(sid, copies):
        """(the copy with the latest conversation, the data all copies add up to, the accounts whose pin isn't trusted yet)"""
        # conversation progress follows the copy with the latest activity (so an old copy can't overwrite newer progress)
        _, w = max(copies.items(), key=lambda kv: (activity(kv[1]), kv[1]['mtime_ns'], kv[0]))
        merged, base = dict(w['data']), base_sess.get(sid)
        held = set()   # accounts whose pin changes aren't trusted yet: keep their isStarred as is (it mirrors that account's app UI)
        if base is not None:
            for f in STATE_FIELDS:
                chg = {a: c for a, c in copies.items() if c['data'].get(f) != base.get(f)}
                if f == 'isStarred':
                    held = {a for a in chg if a not in pins_ok}
                    chg = {a: c for a, c in chg.items() if a in pins_ok}
                src = max(chg.values(), key=lambda c: c['mtime_ns'])['data'] if chg else base
                if f in src:
                    merged[f] = src[f]
                else:
                    merged.pop(f, None)
        return w, merged, held
    for sid in sorted(left) if first else []:   # never cleared: they must teach nothing even when the marker is gone one day
        ids = list(dict.fromkeys(old_links.get(sid, []) + all_links(copies_of(sid))))
        if ids:
            old_links[sid] = ids
    cleared = set()
    for sid in sorted(live) if reset_remote else []:
        copies = copies_of(sid)
        linked = sum(any(k in c['data'] for k in REMOTE_LOCAL) for c in copies.values())   # an interrupted sync may have made copies without links
        if linked == 1 and sid not in old_links and born(sid) > state.get('synced_at', float('inf')) * 1000:
            continue   # made since the last sync, and no backup shows otherwise: 0.1.4 never copied it, so its links are that account's own
        if any(k in c['data'] for c in copies.values() for k in REMOTE_LOCAL):
            cleared.add(sid)
            ids = list(dict.fromkeys(old_links.get(sid, []) + all_links(copies)))
            if ids:
                old_links[sid] = ids
            for c in sorted(copies.values(), key=activity):
                if spawn_id(c['data'].get(SPAWN)):
                    old_spawns[sid] = c['data'][SPAWN]

    def remote(a, sid):   # the account's data of a session, for reading its Remote Control fields after the clearing
        c = accts[a]['sessions'].get(sid)
        return {} if c is None or sid in cleared else c['data']
    was = {bare(i) for v in old_links.values() for i in v}
    known = state.get('owners') or {}   # what taught it may be deleted since
    seen = {k: {v} for k, v in known.items()}
    holds = {a: {} for a in accts}   # {account: {cloud session: [sessions that get its messages]}}
    for a, A in accts.items():
        for sid in A['sessions'].keys() & (live | left):
            d = remote(a, sid)
            x = spawn_id(d.get(SPAWN))
            if x:
                holds[a].setdefault(x, []).append(sid)
            if sid in live:
                ids = {bare(i) for i in link_ids(d) or []} - was
                if x and x not in map(bare, old_links.get(sid, [])):   # the app got this message in this account, even if the ID is an old one
                    ids.add(x)
                for i in ids:
                    seen.setdefault(i[:6], set()).add(a)
    owner = {k: min(v) for k, v in seen.items() if len(v) == 1}
    # Sessions that were started from the phone with the same name and folder, in whatever account: they all use the oldest one.
    # Every account keeps its own marker, so the oldest session can get the messages of one cloud session per account.
    joined, eldest, same, rest = dict(state.get('joined') or {}), {}, {}, {}   # joined: {cloud session: who gets its messages, and who did before}
    past, apart = state.get('sessions') or {}, set()   # apart: {cloud session whose session got another name}

    def title(sid, then=False):
        return str((past.get(sid, {}) if then else merge(sid, copies_of(sid))[1]).get('title') or '').strip()
    for x, j in joined.items():   # joined more than once: the first one that just got another name, or that is still the same as the shared one
        before = [s for s in j.get('homes', []) if s in live]
        if before and len(j['homes']) > 1:
            to = min(before, key=lambda s: title(s) == title(s, True) and (title(s, True) != title(j['to'], True) or bool(merge(s, copies_of(s))[1].get('isArchived'))))
            if to != j['from']:
                joined[x] = {**j, 'from': to, 'name': title(to, True)}
    gone = {x: j for x, j in joined.items() if j['to'] not in live}   # the shared session was deleted: each phone goes back to the one it had
    for x, j in joined.items():   # one of them got another name since the last sync, so they are not the same: its phone goes back to it
        if j['to'] in live and j['from'] in live:
            joined[x] = {'name': title(j['from']), **j}
            if title(j['from']) not in (joined[x]['name'], title(j['to'])):
                gone[x] = j
                apart.add(x)
            else:
                joined[x]['name'] = title(j['from'])
    lost = {(owner.get(x[:6]), j['from']): j['marker'] for x, j in gone.items() if x in apart or not holds.get(owner.get(x[:6]), {}).get(x)}
    for sid in sorted(live, key=lambda s: (born(s), s)):
        marks = {a: m for a in accts for m in [remote(a, sid).get(SPAWN) or lost.get((a, sid))] if spawn_id(m)}
        m = next(iter(marks.values()), old_spawns.get(sid))
        if not m or m.get('rcChild') or m.get('createdByProgram') or m.get('projectThreadChild'):
            continue
        d = merge(sid, copies_of(sid))[1]
        if d.get('isArchived') or not all(isinstance(v, str) and v.strip() for v in (d.get('title'), m.get('folder'))):
            continue
        to = eldest.setdefault((d['title'].strip(), os.path.normcase(m['folder'])), sid)
        for a, m in marks.items() if to != sid else ():
            x = spawn_id(m)
            has = spawn_id(remote(a, to).get(SPAWN) or lost.get((a, to))) or same.get((a, to), {}).get('x', '')
            if not has and owner.get(spawn_id(old_spawns.get(to))[:6]) == a:   # its own one, which it doesn't have back yet
                has = spawn_id(old_spawns[to])
            taken = x in apart and any(bare(i) not in map(bare, old_links.get(to, [])) for i in link_ids(remote(a, to)) or [])   # by a link made there since
            if has in ('', x) and owner.get(x[:6]) == a and not taken:
                same[a, to] = {'x': x, 'from': sid, 'marker': {k: v for k, v in m.items() if k != 'detachedAt'}}
            else:
                rest[x] = to
        x, its = spawn_id(old_spawns.get(sid)), {spawn_id(remote(a, to).get(SPAWN)) for a in accts} | {spawn_id(old_spawns.get(to))}
        if to != sid and x and x not in joined and x in its:   # an interrupted run: the marker moved, but the state wasn't written
            joined[x] = {'to': to, 'from': sid, 'marker': old_spawns[sid]}
    for (_, to), s in same.items():
        j = joined.get(s['x'], {})
        been = (j.get('homes') or [j['from']]) + [j['to']] if j else []   # joined again, to an older one: remember the way back to each
        joined[s['x']] = {'to': to, 'from': s['from'], 'marker': s['marker'], 'name': title(s['from']), 'homes': (been[:been.index(s['from'])] if s['from'] in been else []) + [s['from']]}
    home = {x: j['marker'] for x, j in gone.items()}
    # Which session was a cloud session started in? If several had its marker (the clearing hit a second session too), the oldest one.
    origin, origins, oldest = {}, {}, sorted((old_links.keys() | old_spawns.keys()) & live, key=lambda s: (born(s), s))
    twice = [(min(both, key=lambda s: (born(s), s)), [x]) for a in accts for x, some in holds[a].items() for both in [live & set(some)] if len(both) > 1]   # an interrupted run
    again = {s['x'] for s in same.values()}   # got another name, but one that an older session has too
    for sid, xs in [(j['from' if x in apart - again or j['to'] not in live else 'to'], [x]) for x, j in sorted(joined.items())] + [(s, [spawn_id(old_spawns.get(s))]) for s in oldest] + [(s, map(bare, old_links.get(s, []))) for s in oldest] + twice:
        for x in xs:
            if x and x not in origin:
                origin[x] = sid
                origins.setdefault(sid, []).append(x)
    give, drop, split, held_off, replaced = {a: {} for a in accts}, {a: {} for a in accts}, [], [], []   # {account: {session: marker to get back / cloud session to let go}}
    for a in accts:
        for sid, xs in sorted(origins.items()):
            d, mine, joins = remote(a, sid), spawn_id(old_spawns.get(sid)), same.get((a, sid), {}).get('x')
            if SPAWN in d:   # nothing to give back, but an interrupted --relink leaves the second session its marker too
                xs = [x for x in xs if x == spawn_id(d[SPAWN]) and len(holds[a][x]) > 1]
            else:
                xs = sorted((x for x in xs if owner.get(x[:6]) == a and (x == mine or x in home or x in holds[a])), key=lambda x: (x != mine, x != joins, x))
            if not xs:
                continue
            x = xs[0]
            others = [o for o in holds[a].get(x, []) if o != sid]
            if any(o not in live or link_ids(remote(a, o)) is None for o in [sid, *others]):
                continue   # in use after it was deleted elsewhere, or a format we don't know: leave everything as it is
            if others and x in home and x not in apart and x != joins:   # the shared session is gone and the app opened a new one for the phone: go on in that one
                continue
            # Taken over by a second session, or a newer Remote Control link was made here: only the user can say which to keep
            newer = SPAWN not in d and any(bare(i) not in map(bare, old_links.get(sid, [])) for i in link_ids(d))
            if (others or newer) and not relink and x not in apart and x != joins:
                split.append(sid)
                continue
            if newer and x == joins:
                # Which of the two links is the later one? The phone's, if they got the same name after the last sync. Else only the user knows
                twins = title(sid, True) and title(sid, True) == title(same[a, sid]['from'], True)
                if not relink and x not in gone and (twins or not past):
                    held_off.append(sid)
                    joined.pop(x)
                    continue
                replaced.append(sid)
            # The app marks a copy that another account opened as detached, never takes that back, and then delivers nothing to it
            give[a][sid] = {k: v for k, v in (d.get(SPAWN) or (old_spawns[sid] if x == mine else home.get(x) or remote(a, others[0])[SPAWN])).items()
                            if k != 'detachedAt'}
            drop[a].update(dict.fromkeys(others + [sid] * newer, x))
            holds[a][x] = [sid]
    moved = {a: {x for sid, x in drop[a].items() if sid not in give[a]} for a in accts}
    relinked, last = 0, []   # last: the sessions that let go, written after the ones that get their marker back
    final = {a: {} for a in accts}   # each account's session data after apply; used to rebuild the archive list
    for sid in sorted(sids):
        copies = {a: A['sessions'][sid] for a, A in accts.items() if sid in A['sessions']}
        if sid in tomb:
            if sid in left:
                # new conversation after the deletion: leave it alone for the user to decide
                conflicts.append((sid, max(copies.values(), key=activity)['data'].get('title') or ''))
                for a, c in copies.items():
                    final[a][sid] = c['data']
                continue
            for c in copies.values():
                removes.append(c['path'])
                count['del'] += 1
            for A in accts.values():
                if sid not in A['tombs']:
                    writes.append((os.path.join(A['dir'], 'deleted_' + sid[len('local_'):]), str(tomb[sid]).encode(), 0o600, None))
            continue

        w, merged, held = merge(sid, copies)
        for a in held:
            pins_held[a] = pins_held.get(a, 0) + 1
        sess_state[sid] = {f: merged[f] for f in STATE_FIELDS if f in merged}
        mtime = max(c['mtime_ns'] for c in copies.values())
        src = None   # the winning copy's file bytes, read once if some account gets it unchanged
        for a, A in accts.items():
            own = copies.get(a)
            new = dict(merged)
            if own is None or sid in cleared:
                for k in REMOTE_LOCAL:
                    new.pop(k, None)
            if own is not None:
                for k in ACCOUNT_LOCAL + (() if sid in cleared else REMOTE_LOCAL) + (('isStarred',) if a in held else ()):
                    if k in own['data']:
                        new[k] = own['data'][k]
                    else:
                        new.pop(k, None)
            have = link_ids(new)
            if have is not None:
                back = [i for i in old_links.get(sid, []) if owner.get(bare(i)[:6]) == a and bare(i) not in map(bare, have)
                        and sid in holds[a].get(bare(i), [sid])]
                if back:
                    new['bridgeSessionIds'] = back + have   # the last one is the current one
                    relinked += sum(bare(i) not in moved[a] for i in back)   # those the app lists already
            if sid in drop[a]:   # these belong to the link that goes away, not to the one that comes back
                for k in REMOTE_SWITCHES:
                    new.pop(k, None)
            if sid in drop[a] or sid in give[a]:
                x = drop[a].get(sid) or spawn_id(give[a][sid])
                new['bridgeSessionIds'] = [i for i in link_ids(new) if bare(i) != x]
            if sid in give[a]:
                new[SPAWN] = give[a][sid]
                new['bridgeSessionIds'].append(new[SPAWN]['ccrSessionId'])   # the last one is the current one
            if own is not None:
                if new == own['data']:
                    final[a][sid] = own['data']
                    continue
                count['upd'] += 1
            else:
                count['new'] += 1
            final[a][sid] = new
            if new == w['data']:
                src = src or file_bytes(w)
                body = src
            else:
                body = compact(new)
            (last if sid in drop[a].keys() - give[a].keys() else writes).append((os.path.join(A['dir'], sid + '.json'), body, (own or w)['mode'], mtime))
    writes += last
    new_state['sessions'], new_state['old_links'], new_state['old_spawns'] = sess_state, old_links, old_spawns
    new_state['owners'] = {**known, **owner}   # only what is certain: two accounts with one start may be a passing mix-up
    done = {(a, to) for (a, to), s in same.items() if spawn_id(give[a].get(to)) == s['x']}
    for x in [x for x in gone if holds.get(owner.get(x[:6]), {}).get(x) == [joined[x]['from']]]:   # it is back: only what was joined before that stays
        j = joined.pop(x)
        been = j.get('homes') or [j['from']]
        before = [s for s in been[:been.index(j['from'])] if s in live]
        if before:
            joined[x] = {**j, 'to': j['from'], 'from': before[0], 'name': title(before[0]), 'homes': before}
    new_state['joined'] = {x: j for x, j in joined.items() if j['to'] in live or j['to'] in left or j['from'] in split}   # split: --relink has to know the way home
    phones = {x: list(c) for x, c in (state.get('phones') or {}).items()}   # {cloud session: every conversation that got its messages}, for plan_links()
    for a, A in accts.items():
        for d in [*(remote(a, sid) for sid in A['sessions']), *final[a].values()]:
            x, cli = spawn_id(d.get(SPAWN)), d.get('cliSessionId')
            if x and isinstance(cli, str) and cli not in phones.setdefault(x, []):
                phones[x].append(cli)
    new_state['phones'] = phones

    def names(some):
        return ', '.join(f'"{(next(final[a][sid].get("title") for a in accts if sid in final[a]) or sid)[:40]}"' for sid in dict.fromkeys(some))
    if done:
        notes.append(t(f'Remote Control: {len(done)} more phone session(s) now use the oldest session of the same name: {names(to for a, to in sorted(done))}. '
                       'The sessions they had opened stay in the list, but get no more messages from the phone. '
                       'If two only happen to have the same name, rename the newer one and sync again: its phone goes back to it',
                       f'Remote Control：另外 {len(done)} 個手機 session 改用同名裡最早的那個：{names(to for a, to in sorted(done))}。'
                       '它們原本開出來的 session 會留在清單上，但不會再收到手機的訊息。'
                       '如果只是剛好同名，把比較晚開的那個改名、再同步一次，它的手機就會回到它那裡'))
    if replaced:
        notes.append(t(f'Remote Control: the link that was turned on before in {names(replaced)} is replaced by the one from the phone; on the phone, use the session you started there',
                       f'Remote Control：{names(replaced)} 之前開的 Remote Control 連結，換成手機開的那一個；手機上請用從手機開的那個'))
    if held_off:
        notes.append(t(f'Remote Control: {names(held_off)} was also started from the phone, but already has a Remote Control link in that account, so nothing was changed. '
                       'To let the phone session use it instead, run: cdswap sync --relink',
                       f'Remote Control：{names(held_off)} 也有從手機開的同名 session，但它在那個帳號已經有 Remote Control 連結，所以先不動。'
                       '要讓手機開的那個改用它，請跑：cdswap sync --relink'))
    rest.update({s['x']: k[1] for k, s in same.items() if k not in done and k[1] not in held_off})
    new_state['unjoined'] = sorted(rest)
    if rest.keys() - set(state.get('unjoined') or []):   # say it once, not at every sync
        notes.append(t(f'Remote Control: not every phone session named {names(rest.values())} could be joined. The usual reason: that account already has one that uses it; go on in that one on the phone',
                       f'Remote Control：{names(rest.values())} 有同名的手機 session 沒有併進來。通常是因為那個帳號已經有一個在用它了，手機上請用原本那個'))
    respawned = {sid for a, g in give.items() for sid in g if (a, sid) not in done}
    if respawned:
        notes.append(t(f'Remote Control: {len(respawned)} session(s) started from the phone or claude.ai get their messages again',
                       f'Remote Control：{len(respawned)} 個由手機或 claude.ai 開啟的 session 會重新收到那邊的訊息'))
    if split:
        notes.append(t(f'Remote Control: messages from the phone or claude.ai no longer reach {names(split)}; the app puts them in another session. '
                       'To send them to the original again, run: cdswap sync --relink (nothing is deleted)',
                       f'Remote Control：手機或 claude.ai 的訊息現在到不了 {names(split)}，app 會放到另一個 session。'
                       '要讓訊息回到原本的 session，請跑：cdswap sync --relink（不會刪除任何東西）'))
    if relinked:
        notes.append(t(f'Remote Control: linked {relinked} old cloud copies to their sessions again, so the app stops listing them separately',
                       f'Remote Control：把 {relinked} 個舊的雲端副本接回原本的 session，app 就不會再把它們另外列出來'))
    if cleared - respawned:
        n = len(cleared - respawned)
        notes.append(t(f'Remote Control: clearing the cloud links of {n} session(s) in every account, once, because older versions copied'
                       ' them to all accounts. Turn it on again with /remote-control where needed',
                       f'Remote Control：一次清掉 {n} 個 session 在所有帳號的雲端連結，因為舊版把它們複製到每個帳號；'
                       '需要的 session 再打 /remote-control 重開'))
    for a, n in pins_held.items():
        notes.append(t(f"pins: account {a[:8]} hasn't run /cdswap-groups in the app yet, so its {n} pin change(s) are not synced"
                       ' (most likely old pins the app brought back). Run it once in that account and they will be used',
                       f'釘選：帳號 {a[:8]} 還沒在 app 跑過 /cdswap-groups，它的 {n} 個釘選變動先不同步'
                       '（多半是 app 帶回的舊釘選）；在那個帳號跑過一次之後就會採用'))

    for a, A in accts.items():
        want ={sid for sid, d in final[a].items() if d.get('isArchived')}
        old = A['arch']['data']['archived'] if A['arch'] else []
        new_list = [s for s in old if s in want or not str(s).startswith('local_')] + sorted(want - set(old))
        if new_list == old:
            continue
        d = dict(A['arch']['data']) if A['arch'] else {'v': 1}
        d['archived'] = new_list
        writes.append((os.path.join(A['dir'], ARCH), compact(d), A['arch']['mode'] if A['arch'] else 0o600, None))
        count['arch'] += 1

    # ── local routines ──
    sched_report = []
    sch = {a: A['sched'] for a, A in accts.items() if A['sched']}
    if sch:
        order = sorted(sch, key=lambda a: (sch[a]['mtime'], a), reverse=True)   # newest → oldest = priority on conflict
        tables = {a: {x['id']: x for x in sch[a]['data']['scheduledTasks']} for a in sch}
        first = 'tasks' not in state
        base_t = state.get('tasks', {})
        vals = []
        for a in order:
            tb = dict(tables[a])
            if base_t and not tb and a in prev:   # whole table emptied = app reset, not your deletion (partial deletions sync normally)
                notes.append(t(f"account {a[:8]}'s routine table was emptied; treating it as an app reset and restoring it from the last sync",
                               f'帳號 {a[:8]} 的 routine 表被清空，視為 app 重設，用上次同步的版本補回'))
            if first or a not in prev or not tb:
                for tid, task in base_t.items():
                    tb.setdefault(tid, task)
            vals.append(tb)
        tasks = merge3(base_t, vals)   # per task, per field: B changes the cron and A only updates the run time; both are kept
        for tid, task in tasks.items():
            task = tasks[tid] = dict(task)
            for k in RUN_FIELDS:
                v = latest([tables[a][tid].get(k) for a in sch if tid in tables[a]])
                if v is not None:
                    task[k] = v   # run times take the latest, so switching accounts doesn't trigger a duplicate catch-up run
        rest_base, rest_vals = state.get('sched_rest', MISSING), []
        for a in order:
            r = {k: v for k, v in sch[a]['data'].items() if k != 'scheduledTasks'}
            if rest_base is not MISSING and (a not in prev or not tables[a]):
                for k, v in rest_base.items():
                    r.setdefault(k, v)
            rest_vals.append(r)
        rest = merge3(rest_base, rest_vals)
        merged = {'scheduledTasks': list(tasks.values()), **rest}
        new_state['tasks'], new_state['sched_rest'] = tasks, rest
        for a, A in accts.items():
            cur = A['sched']['data'] if A['sched'] else None
            if cur == merged:
                continue
            before = list(tables.get(a, {}))
            sched_report.append((a, [x for x in tasks if x not in before], [x for x in before if x not in tasks]))
            writes.append((os.path.join(A['dir'], SCHED), dumps(merged, indent=2), A['sched']['mode'] if A['sched'] else 0o600, None))
            count['sched'] += 1

    # ── sidebar groups: only record a template, write no files (see capture_groups) ──
    groups_note = capture_groups(root, homes, state, new_state)

    return {'homes': homes, 'skipped': skipped, 'warns': warns, 'accts': accts, 'final': final, 'owner': owner, 'relink': len(set(split + held_off)), 'joins': names(to for a, to in sorted(done)),
            'moved': bool(done) or bool(state.get('moved')) or any(spawn_id(m) in home for g in give.values() for m in g.values()),
            'writes': writes, 'removes': removes, 'conflicts': conflicts, 'count': count, 'sched_report': sched_report,
            'groups_note': groups_note, 'notes': notes, 'state': new_state}


def capture_groups(root, homes, state, new_state):
    """Record the signed-in account's sidebar groups as a template that /cdswap-groups applies to other accounts via the app's tools.

    Groups really live in the Local Storage of the app's embedded web page; claude_desktop_config.json is only a copy the app
    writes, and external edits are overwritten when the app starts (tested 2026-10-15). Only the signed-in account's copy is
    fresh, so read only that one and never write any file.
    """
    new_state['groups'] = state.get('groups')
    cur = current_account(root)
    cp = os.path.join(os.path.dirname(root), CONFIG)
    if cur not in homes or not os.path.exists(cp):
        return t("can't tell which account is signed in; keeping the previous template", '看不出目前登入的帳號，分組範本沿用上次')
    _, cfg = read_json(cp)
    e = (cfg.get('preferences') or {}).get('epitaxyPrefs') if isinstance(cfg, dict) else None
    sc = ((e or {}).get('dframe-group-scopes') or {}).get(f'{cur}/{os.path.basename(homes[cur])}')
    if not (isinstance(sc, dict) and isinstance(sc.get('groups', []), list) and isinstance(sc.get('assignments', {}), dict)
            and all(isinstance(g, dict) and 'id' in g and 'name' in g for g in sc.get('groups', []))):
        return t(f'account {cur[:8]} has no groups right now; keeping the previous template', f'帳號 {cur[:8]} 目前沒有分組，範本沿用上次')
    groups = [{'name': g['name'], 'sessions': [k.split(':', 1)[1] for k, gid in sc.get('assignments', {}).items()
                                                if gid == g['id'] and k.startswith('code:')]} for g in sc['groups']]
    if not groups:
        return t(f'account {cur[:8]} has no groups right now; keeping the previous template', f'帳號 {cur[:8]} 目前沒有分組，範本沿用上次')
    new_state['groups'] = {'from': cur, 'at': time.time(), 'groups': groups}
    return t(f'saved {len(groups)} group(s) from {cur[:8]} as the template (after switching to another account, type /cdswap-groups in the app to apply them)',
             f'記下 {cur[:8]} 的 {len(groups)} 個分組當範本（切到其他帳號後在 app 打 /cdswap-groups 套用）')


def groups_for_current(root, state_dir):
    """Group template → the version the signed-in account can apply (drops sessions this account lacks, archived ones,
    and ones nested under a parent session)."""
    tpl = load_state(state_dir).get('groups')
    if not tpl:
        raise SystemExit(t('No group template yet: first run cdswap sync or cdswap switch while signed in to an account that has groups.',
                           '還沒有分組範本：先在有分組的帳號跑一次 cdswap sync 或 cdswap switch。'))
    homes, _, _ = discover(root, load_state(state_dir).get('homes', {}))
    cur = current_account(root)
    if cur not in homes:
        raise SystemExit(t("Can't tell which account Claude Desktop is signed in to.", '看不出 app 目前登入哪個帳號。'))
    out = []
    for g in tpl['groups']:
        keep = []
        for sid in g['sessions']:
            p = os.path.join(homes[cur], sid + '.json')
            if not os.path.exists(p):
                continue
            d = read_json(p)[1]
            # archived ones aren't shown; a forked session follows its parent unless the user moved it to the top level (lineageDetached)
            if not d.get('isArchived') and (d.get('lineageDetached') or not d.get('forkedFromSessionId')):
                keep.append(sid)
        out.append({'name': g['name'], 'sessions': keep})
    # pin template = the merged isStarred from the last sync; unpin_candidates = pinned in this account now but not in the
    # template (most likely old pins the app brought back)
    base = load_state(state_dir).get('sessions', {})
    pinned, extra, now = [], [], []   # now = pinned in this account's files right now (recorded before grouping, which unpins them)
    for f in sorted(os.listdir(homes[cur])):
        if not (f.startswith('local_') and f.endswith('.json')):
            continue
        d = read_json(os.path.join(homes[cur], f))[1]
        if d.get('isArchived'):
            continue
        sid = f[:-5]
        if d.get('isStarred'):
            now.append(sid)
        if base.get(sid, {}).get('isStarred'):
            pinned.append(sid)
        elif d.get('isStarred'):
            extra.append({'session': sid, 'title': d.get('title') or ''})
    return {'source': tpl['from'], 'captured_at': tpl['at'], 'account': cur, 'groups': out,
            'pinned': pinned, 'pinned_now': now, 'unpin_candidates': extra}


# ── Switching the app's signed-in account: quit the app, then rotate login snapshots (only moves encrypted files; never decrypts or prints them) ──
LOGIN_KEYS = ('oauth:tokenCache', 'oauth:tokenCacheV2', 'lastKnownAccountUuid', 'bootSidebarPlaceholder',
              'bootSideSessions')   # keys in config.json; bootSideSessions is probably the sidebar session cache used at startup (first seen in Windows app 3.1623, 2026-10-20)
# On Windows the Cookies live under Network\ (newer Chromium layout), encrypted with the DPAPI key in Local State; Local State is shared per machine and user, so it isn't swapped
LOGIN_FILES = ('cowork-enabled-cli-ops.json',) + ((os.path.join('Network', 'Cookies'), os.path.join('Network', 'Cookies-journal'))
                                                  if WIN else ('Cookies', 'Cookies-journal'))
LOGIN_DIRS = ('IndexedDB',)   # claude.ai web cache; Local Storage is shared by all accounts (it holds every account's groups), so it isn't swapped


def login_dir(state_dir, acct):
    return os.path.join(state_dir, 'logins', acct)


def has_login(state_dir, acct):
    return os.path.isfile(os.path.join(login_dir(state_dir, acct), 'config-keys.json'))


def app_json(app_dir, name):
    """One of the app's own two login records."""
    p = os.path.join(app_dir, name)
    try:
        d = read_json(p)[1]
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise Damaged(t(f"{p} can't be read (it isn't valid JSON). Open the app once so that it writes the file again, then run the same command again",
                        f'{p} 讀不了（不是正確的 JSON）。請開一次 app 讓它重新寫這個檔，再執行同一個指令'))
    return d


def blank(p):
    """No usable cookie file: missing, or empty or all zeros because it hadn't reached the disk before a power loss."""
    if not os.path.exists(p):
        return True
    with open(p, 'rb') as f:
        return not f.read(16).strip(b'\0')


def check_login(state_dir, acct):
    """A saved login must still be what save_login() accepted. The app would otherwise just be signed out, or left with a broken file."""
    d = login_dir(state_dir, acct)
    try:
        ok = (read_json(os.path.join(d, LOGIN_FILES[0]))[1]['ownerAccountId'] == acct
              and isinstance(read_json(os.path.join(d, 'config-keys.json'))[1]['oauth:tokenCacheV2'], str)
              and not blank(os.path.join(d, LOGIN_FILES[1])))
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise Damaged(t(f'the saved login of {acct[:8]} is damaged (a file in it is missing or has no content, e.g. after a power loss). '
                        'Signing in to that account once in the app fixes it: run cdswap add --new, then sign in to it',
                        f'{acct[:8]} 存好的登入壞了（裡面有檔案不見或沒有內容，例如存檔後突然斷電）。'
                        '在 app 重新登入這個帳號一次就會修好：先跑 cdswap add --new，再登入它'))


def has_tokens(app_dir):
    """config.json holds a login cache. A new name for it ('oauth:tokenCacheV3') counts too: save_login() then stops at the unknown format."""
    try:
        return any(v for k, v in read_json(os.path.join(app_dir, 'config.json'))[1].items() if k.startswith('oauth:tokenCache'))
    except (OSError, ValueError, AttributeError, FormatError):
        return True


def signed_out(app_dir):
    """The app has no login to save: it is on its sign-in screen, or a swap by cdswap stopped halfway (that removes lastKnownAccountUuid,
    which the app itself keeps). No login cache alone doesn't mean that: right after signing in, the app may still be waiting for it.
    So ask what the app asks: is there a session cookie? Only cookie names are read. Call this with the app closed (Windows locks the file)."""
    if has_tokens(app_dir):
        return False
    if not app_json(app_dir, 'config.json').get('lastKnownAccountUuid'):
        return True
    p = os.path.join(app_dir, LOGIN_FILES[1])
    if not os.path.exists(p):
        return True
    import sqlite3   # only needed here
    try:
        with contextlib.closing(sqlite3.connect(pathlib.Path(p).absolute().as_uri() + '?immutable=1', uri=True)) as db:
            return not db.execute("SELECT 1 FROM cookies WHERE name IN ('sessionKey', 'sessionKeyV2', 'sessionKeyV3') LIMIT 1").fetchone()
    except sqlite3.Error:
        return False   # can't tell: never throw away what may be a login


def mend_login(state_dir, acct):
    """save_login() was killed between its two renames: put the previous snapshot back."""
    final = login_dir(state_dir, acct)
    if os.path.isdir(final + '.old') and not os.path.isdir(final):
        replace(final + '.old', final)


def save_login(app_dir, state_dir, acct):
    ops = app_json(app_dir, 'cowork-enabled-cli-ops.json')
    if not acct or ops.get('ownerAccountId') != acct:
        raise FormatError(t(f'the app is signed in to {str(ops.get("ownerAccountId"))[:8]}, not {str(acct)[:8]}; not saving a login snapshot',
                            f'目前登入的是 {str(ops.get("ownerAccountId"))[:8]}，不是 {str(acct)[:8]}，不存登入快照'))
    cfg = app_json(app_dir, 'config.json')
    if not has_tokens(app_dir):
        raise RuntimeError(t(f'the app is signed in to {acct[:8]} but has no Claude Code login yet, so there is nothing complete to save. '
                             'Open its Code tab once, then run the same command again (if it shows the sign-in screen, sign in first). '
                             "If this account can't get one, sign out inside the app, then run the command again",
                             f'app 已登入 {acct[:8]}，但還沒拿到 Claude Code 的登入憑證，存下來也不完整。'
                             '請在 app 開一次 Code 分頁，再執行同一個指令（如果停在登入畫面，請先登入）。'
                             '如果這個帳號拿不到憑證，就在 app 裡登出，再執行一次指令'))
    if not isinstance(cfg.get('oauth:tokenCacheV2'), str):
        raise FormatError(t('no login cache found in config.json (the app may have been updated)', 'config.json 找不到登入快取（app 可能改版）'))
    if cfg.get('lastKnownAccountUuid') != acct:   # the two account records disagree = unknown state; never save someone else's login as this account's
        raise FormatError(t(f'config.json records {str(cfg.get("lastKnownAccountUuid"))[:8]}, not {acct[:8]}; not saving a login snapshot',
                            f'config.json 記的是 {str(cfg.get("lastKnownAccountUuid"))[:8]}、不是 {acct[:8]}，不存登入快照'))
    if blank(os.path.join(app_dir, LOGIN_FILES[1])):   # keep the previous snapshot, which may still be good
        raise Damaged(t("the app's cookie file is missing or has no content (e.g. after a power loss), so there is no login to save. "
                        'Open the app, sign in if it asks, then run the same command again',
                        'app 的 cookie 檔不見了或沒有內容（例如突然斷電），沒有登入可以存。請開啟 app，需要的話重新登入，再執行同一個指令'))
    mend_login(state_dir, acct)
    final = login_dir(state_dir, acct)
    old = final + '.old'   # keep the previous snapshot until the new one is in place
    with temporary(final + '.partial') as part:
        os.makedirs(part, mode=0o700)
        atomic_write(os.path.join(part, 'config-keys.json'), dumps({k: cfg[k] for k in LOGIN_KEYS if k in cfg}), 0o600)
        for f in LOGIN_FILES:
            if os.path.exists(os.path.join(app_dir, f)):
                os.makedirs(os.path.dirname(os.path.join(part, f)), exist_ok=True)   # Windows: Network\Cookies
                copy(os.path.join(app_dir, f), os.path.join(part, f))
        for d in LOGIN_DIRS:
            if os.path.isdir(os.path.join(app_dir, d)):
                shutil.copytree(os.path.join(app_dir, d), os.path.join(part, d), copy_function=copy)
        shutil.rmtree(old, ignore_errors=True)
        try:
            if os.path.isdir(final):
                replace(final, old)
            replace(part, final)
        except OSError:
            mend_login(state_dir, acct)
            raise
    shutil.rmtree(old, ignore_errors=True)


def swap_dir(d, new=None):
    """Put the folder `new` in place of d, or nothing. A file held by another program makes the move fail; d then stays as it was."""
    with temporary(d + TMP + 'old') as old:
        if os.path.isdir(d):
            replace(d, old)
        if new:
            try:
                replace(new, d)
            except BaseException:
                with contextlib.suppress(OSError):
                    replace(old, d)
                raise


def restore_login(app_dir, state_dir, acct):
    """Sign the app out in config.json first and write the new login there last: if this stops halfway (another program holds
    the cookie file, the disk is full), the mix counts as signed_out() and is never saved as somebody's login."""
    check_login(state_dir, acct)
    src = login_dir(state_dir, acct)
    _, keys = read_json(os.path.join(src, 'config-keys.json'))
    cp = os.path.join(app_dir, 'config.json')
    cfg = app_json(app_dir, 'config.json')
    mode = os.stat(cp).st_mode & 0o777
    atomic_write(cp, dumps({k: v for k, v in cfg.items() if k not in LOGIN_KEYS}, indent='\t'), mode)
    for dn in LOGIN_DIRS:
        s, d = os.path.join(src, dn), os.path.join(app_dir, dn)
        if os.path.isdir(s):
            with temporary(d + TMP) as new:
                shutil.copytree(s, new, copy_function=copy)
                swap_dir(d, new)
    for f in reversed(LOGIN_FILES):   # the first one names the account: until the rest is in place, current_account() stays the old one
        s, d = os.path.join(src, f), os.path.join(app_dir, f)
        if os.path.exists(s):
            os.makedirs(os.path.dirname(d), exist_ok=True)
            with temporary(d + TMP) as new:
                copy(s, new)
                replace(new, d)
        elif os.path.exists(d):
            os.remove(d)
    for k in LOGIN_KEYS:
        if k in keys:
            cfg[k] = keys[k]   # existing keys are replaced in place
        else:
            cfg.pop(k, None)
    atomic_write(cp, dumps(cfg, indent='\t'), mode)


def logout_app(app_dir):
    """When the target account has no snapshot yet: sign the app out (the current account's snapshot is already saved),
    so it reopens on the sign-in screen."""
    cp = os.path.join(app_dir, 'config.json')
    cfg = app_json(app_dir, 'config.json')
    for k in LOGIN_KEYS:
        cfg.pop(k, None)
    atomic_write(cp, dumps(cfg, indent='\t'), os.stat(cp).st_mode & 0o777)
    for f in LOGIN_FILES:
        if f != 'cowork-enabled-cli-ops.json' and os.path.exists(os.path.join(app_dir, f)):   # the app updates the ops file itself on sign-in
            os.remove(os.path.join(app_dir, f))
    for dn in LOGIN_DIRS:
        swap_dir(os.path.join(app_dir, dn))


def swap_login(app_dir, state_dir, target, saved):
    """Put target's saved login in place (None = sign the app out). If that fails (another program holds the cookie file, the disk is
    full), go back to `saved`, the login stored just before. Afterwards has_tokens() tells whether the app has a whole login."""
    try:
        if target:
            restore_login(app_dir, state_dir, target)
        else:
            logout_app(app_dir)
        return True
    except (OSError, ValueError, FormatError) as e:
        print(t(f"Stopped: the login couldn't be switched ({e}).", f'停手：登入沒換成（{e}）。'), file=sys.stderr)
    if saved:
        with contextlib.suppress(OSError, ValueError, FormatError):
            restore_login(app_dir, state_dir, saved)
    if has_tokens(app_dir):
        print(t(f'The app is still on {str(saved)[:8]}. Run the same command again to retry.',
                f'app 還是 {str(saved)[:8]}。要重試就再執行同一個指令。'), file=sys.stderr)
    else:
        print(t('The app is signed out for now and stays closed; the saved logins are intact. Close programs that may be using '
                'its files (antivirus, backup), then run the same command again.',
                'app 目前是登出狀態、先不重開；存好的登入都還在。請關掉可能占用 app 檔案的程式（防毒、備份），再執行同一個指令。'), file=sys.stderr)
    return False


def resolve_target(root, state_dir, ref):
    """cswap number, email, or the start of an account UUID → account UUID."""
    homes, _, _ = discover(root, load_state(state_dir).get('homes', {}))
    cs = cswap_accounts()
    for a in homes:
        n, email = cswap_of(cs, a, homes)
        if ref in (str(n), email) or (len(ref) >= 6 and a.startswith(ref)):
            return a, n, email
    raise SystemExit(t(f'Account "{ref}" not found. Run cdswap list to see the numbers.', f'找不到帳號「{ref}」。用 cdswap list 看編號。'))


def report(p):
    c = p['count']
    print(t('Accounts (by session count):', '帳號（以 session 數排序）：'))
    for a in sorted(p['accts'], key=lambda a: -len(p['accts'][a]['sessions'])):
        print(t(f"  {a[:8]}  {len(p['accts'][a]['sessions'])} sessions → {len(p['final'][a])} after sync",
                f"  {a[:8]}  {len(p['accts'][a]['sessions'])} 筆 → 同步後 {len(p['final'][a])} 筆"))
    for a in p['skipped']:
        print(t(f"  {a[:8]}  skipped: this account has no sessions yet, so its org can't be determined (open a session in that account first, then run again)",
                f'  {a[:8]}  略過：這個帳號還沒有任何 session，判定不了它用哪個 org（先在該帳號開一個 session 再跑）'))
    for w in p['warns'] + p['notes']:
        print(f'  ⚠️ {w}')
    print(t(f"Sessions: {c['new']} added, {c['upd']} updated, {c['del']} removed per deletion markers; archive list updated in {c['arch']} account(s)",
            f"session：新增 {c['new']}、更新 {c['upd']}、照刪除標記移除 {c['del']}；封存清單更新 {c['arch']} 個帳號"))
    for sid, title in p['conflicts']:
        print(t(f'  ⚠️ Not handled: {sid[6:14]} "{title[:40]}" has new messages after it was deleted in another account; decide yourself whether to delete it',
                f'  ⚠️ 未處理：{sid[6:14]}「{title[:40]}」在某帳號被刪除後又有新對話，請自己決定要不要刪'))
    for a, add, rm in p['sched_report']:
        print(t(f'routine {a[:8]}: ', f'routine {a[:8]}：') + t('; ', '、').join(filter(None, [
            (t('added ', '加入 ') + ', '.join(add)) if add else '', (t('removed ', '移除 ') + ', '.join(rm)) if rm else '',
            t('updated settings or run times', '更新設定或執行時間') if not add and not rm else ''])))
    print(t(f"Sidebar groups: {p['groups_note']}", f"側邊欄分組：{p['groups_note']}"))
    print_importable()


def print_importable():
    n = importable_cli()
    if n:
        print(t(f'Terminal sessions: the app found {n} not yet in the sidebar; import them via {IMPORT_HINT}, and the next sync copies them to the other accounts',
                f'終端機對話：app 偵測到 {n} 個還沒進側邊欄；到 {IMPORT_HINT}匯入，下次同步會補到其他帳號'))


def ls(d):
    try:
        return sorted(os.listdir(d))
    except OSError:   # missing, not a folder, or not readable
        return []


def win_api():
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.restype, k.OpenProcess.argtypes = w.HANDLE, (w.DWORD, w.BOOL, w.DWORD)
    k.WaitForSingleObject.restype, k.WaitForSingleObject.argtypes = w.DWORD, (w.HANDLE, w.DWORD)
    k.GetProcessTimes.argtypes = (w.HANDLE,) + (ctypes.POINTER(w.FILETIME),) * 4
    k.CloseHandle.argtypes = (w.HANDLE,)
    k.CreateFileW.restype, k.CreateFileW.argtypes = w.HANDLE, (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    return ctypes, w, k


def alive(pid, start=None):
    """Is this process still running? start: procStart from Claude Code's registry, a FILETIME as text on Windows, where it tells
    a reused process ID apart (all 10 entries of a real machine matched, 2026-12-22)."""
    if not WIN:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    ctypes, w, k = win_api()   # os.kill(pid, 0) would end the process there
    h = k.OpenProcess(0x1000 | 0x100000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    if not h:
        return ctypes.get_last_error() == 5   # ERROR_ACCESS_DENIED: it exists but belongs to someone else
    try:
        if k.WaitForSingleObject(h, 0) != 0x102:   # WAIT_TIMEOUT: it hasn't ended
            return False
        ft = [w.FILETIME() for _ in range(4)]
        if not start or not k.GetProcessTimes(h, *map(ctypes.byref, ft)):
            return True
        return str((ft[0].dwHighDateTime << 32) + ft[0].dwLowDateTime) == str(start)
    finally:
        k.CloseHandle(h)


def open_conversations(projects, wait=10):
    """Conversations a running Claude Code still has open. The app's own processes can outlive it for a moment and write their
    link again when they end, so wait for those first."""
    reg, end = os.path.join(os.path.dirname(os.path.abspath(projects)), 'sessions'), time.time() + wait
    while True:
        found = {}   # conversation -> started by the app?
        for f in ls(reg):
            try:
                d = read_json(os.path.join(reg, f))[1]
                if alive(d['pid'], d.get('procStart')):
                    found[d['sessionId']] = d.get('entrypoint') == 'claude-desktop'
            except (OSError, ValueError, KeyError, TypeError, AttributeError):   # not a session entry
                continue
        if not any(found.values()) or time.time() > end:
            return set(found)
        time.sleep(0.5)


def link_blocks(f):
    """The Remote Control lines of a conversation file, one LINK_TAIL block at a time, from its end to its start."""
    head, end, rest = b'{"type":"bridge-session",', f.seek(0, 2), b''
    while end > 0:
        start = max(0, end - LINK_TAIL)
        more = min(start, 1)   # the byte before the block shows whether a line starts right at its start
        f.seek(start - more)
        data = f.read(end - start + more) + rest
        cut = data.find(b'\n') + 1 if start else 0   # the first line may start in the block before
        rest = data[more:cut or None][:LINK_MAX]
        if cut or not start:   # else no line starts here that ends here too
            yield [head + x.split(b'\n', 1)[0] for x in (b'\n' + data[cut:]).split(b'\n' + head)[1:]]
        end = start


def link_lines(projects, want, find={}, own={}, strict=True):
    """(file, conversation, its Remote Control lines) for these conversations, from the last 4 MB, or from further back when they don't have
    what is needed. find = {conversation: cloud sessions whose line must not be missed}, own = {conversation: cloud sessions, any of them will do}.
    Not strict: skip a line in an unknown format also near the end."""
    for folder in ls(projects):
        for name in ls(os.path.join(projects, folder)):
            cli, ext = os.path.splitext(name)
            if ext != '.jsonl' or cli not in want:
                continue
            path, recs, seen = os.path.join(projects, folder, name), [], set()
            try:
                with open(path, 'rb') as f:   # files reach 350 MB; Claude Code repeats the line, seen at most 2.9 MB from the end
                    for n, lines in enumerate(link_blocks(f)):
                        good = []
                        for line in lines:
                            try:
                                r = json.loads(line)
                                if r['sessionId'] == cli:   # a fork's file can start with its parent's lines
                                    seen.add(bare(r['bridgeSessionId']))
                                    good.append(r)
                            except ValueError:   # cut off by a crash
                                pass
                            except (KeyError, TypeError, AttributeError) as e:
                                if strict and not n:   # further back it may be from an old version
                                    raise FormatError(f'{path}: {e!r}')
                        recs = good + recs
                        if seen.issuperset(find.get(cli, ())) and (not own.get(cli) or seen & own[cli]):
                            break   # else other accounts wrote more than that since
            except OSError:   # e.g. a link to a drive that isn't connected
                pass
            if recs or cli in find:
                yield path, cli, recs


def plan_links(projects, p, target):
    """Remote Control lines to append for the account the app is signed in to next: [(conversation file, line)]. p is plan()'s result.

    Claude Code reconnects to the last 'bridge-session' line of a conversation file, and every account shares those files. If
    that line belongs to another account, the first try after a switch fails ("Previous session is unavailable"). A later line
    wins, so repeat the target account's own latest line, or add an empty one ("start a new one") if there is none. After /clear a
    session goes on in a new file, so if that one has none, look for the cloud session that the app lists last in the session's
    older files (priorCliSessionIds), unless one of them has it and is open or used by another session now: that one keeps it.
    The owner in a line can be wrong (Claude Code carries it over from an earlier line), so go by each account's own list of IDs.
    An ID that was cleared once (old_links) was in every account's list, so its label proves nothing: it counts only for the session
    that plan() gave it back to, and only if its start shows that it is this account's. For a session that gets messages from the
    phone, the app itself says which cloud session it wants, and the line also says how far that one was read (lastSequenceNum). Take
    the highest number from every conversation that got its messages before, or old messages may be delivered once more.
    """
    try:
        old = {bare(x) for v in (p['state'].get('old_links') or {}).values() for x in v}
        ids = {a: {bare(x) for d in f.values() for x in d.get('bridgeSessionIds') or []} for a, f in p['final'].items()}
        want = {d['cliSessionId'] for d in p['final'][target].values() if d.get('cliSessionId') and not d.get('isArchived')}
        owner = p['owner']   # {first 6 characters of an ID: the account whose IDs start like that}
        phone = {}   # {conversation: the cloud session whose messages it gets}
        for d in p['final'][target].values():
            x = spawn_id(d.get(SPAWN))
            if x and 'detachedAt' not in d[SPAWN] and owner.get(x[:6], target) == target and bare((link_ids(d) or [x])[-1]) == x:
                phone[d.get('cliSessionId')] = x
        used, find = {x: cli for cli, x in phone.items()}, {cli: {x} for cli, x in phone.items()}
        for x, clis in (p['state'].get('phones') or {}).items():
            for cli in clis if x in used else ():
                find.setdefault(cli, set()).add(x)
    except (TypeError, AttributeError) as e:
        raise FormatError(f'bridgeSessionIds / cliSessionId: {e!r}')
    own = {i for i in ids[target] - old if owner.get(i[:6], target) == target}
    known = set().union(old, *ids.values())
    has = {}   # {conversation: this account's cloud sessions that its sessions list}
    for d in p['final'][target].values():
        has.setdefault(d.get('cliSessionId'), set()).update(x for x in map(bare, d.get('bridgeSessionIds') or [])
                                                            if x in own or x in old and owner.get(x[:6]) == target)
    shared = {x for x, n in collections.Counter(x for xs in has.values() for x in xs).items() if n > 1}   # e.g. by a fork
    has = {cli: xs - shared for cli, xs in has.items()}
    busy = open_conversations(projects)   # first: it waits for the app's own processes, which may still write their line
    files, best = list(link_lines(projects, want | find.keys(), find, has)), {}
    for _, _, recs in files:
        for r in recs:
            x, n = bare(r['bridgeSessionId']), r.get('lastSequenceNum')
            if x in used and isinstance(n, int) and (x not in best or n >= best[x]['lastSequenceNum']):
                best[x] = r
    older = {}   # {conversation: (the cloud session that the app lists last, the session's older conversations)}
    for d in p['final'][target].values():
        cli, x, before = d.get('cliSessionId'), bare((link_ids(d) or [''])[-1]), d.get('priorCliSessionIds')
        if cli in want and x in has[cli] and isinstance(before, list):
            older[cli] = x, [c for c in before if isinstance(c, str)]
    mine_in = lambda recs, cli, ids: next((r for r in reversed(recs) if bare(r['bridgeSessionId']) in ids and used.get(bare(r['bridgeSessionId']), cli) == cli), None)
    find, lines = {}, {}   # lines = {older conversation: its lines}
    for _, cli, recs in files:
        if cli in older and not mine_in(recs, cli, own | has[cli]):
            for c in older[cli][1]:
                find.setdefault(c, set()).add(older[cli][0])
    for _, c, recs in link_lines(projects, {c for _, before in older.values() for c in before}, find, strict=False):
        lines.setdefault(c, []).extend(recs)
    taken = busy | {d.get('cliSessionId') for d in p['final'][target].values()}
    seen_to = lambda r: r['lastSequenceNum'] if isinstance(r.get('lastSequenceNum'), int) else -1
    out = []
    for path, cli, recs in files:
        if cli not in want or cli in busy:   # an open one gets its line at the next switch
            continue
        last = bare(recs[-1]['bridgeSessionId']) if recs else ''
        if recs and recs[-1].get('ownerAccountUuid') == target and last not in known and owner.get(last[:6], target) == target:
            continue   # labelled as this account's and in nobody's list, e.g. made in a terminal: believe the label
        x, before = older.get(cli, ('', ()))
        past = [(c, r) for c in before for r in lines.get(c, ()) if bare(r['bridgeSessionId']) == x]
        mine = best.get(phone.get(cli)) or mine_in(recs, cli, own | has[cli]) or not any(c in taken for c, _ in past) and mine_in([r for _, r in past], cli, {x})
        if mine:
            mine = max([mine, *(r for _, r in past if bare(mine['bridgeSessionId']) == x)], key=seen_to)
            new = {**mine, 'sessionId': cli, 'ownerAccountUuid': target, 'ownerOrganizationUuid': os.path.basename(p['homes'][target])}
            if recs and new == recs[-1]:
                continue
        elif not last:
            continue
        else:
            new = {'type': 'bridge-session', 'sessionId': cli, 'bridgeSessionId': '', 'lastSequenceNum': 0}
        out.append((path, compact(new)))
    return out


def append_opener(path, flags):
    """Python's append mode on Windows is a seek and a write, so another program writing at the same time could lose the start of
    its line (285 of 525,000 lines in a stress test). With FILE_APPEND_DATA the system appends in one step."""
    if not WIN:
        return os.open(path, flags)
    ctypes, w, k = win_api()
    h = k.CreateFileW(path, 0x4, 0x7, None, 3, 0x80, None)   # FILE_APPEND_DATA, shared, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    if h == w.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return msvcrt.open_osfhandle(h, os.O_APPEND | os.O_WRONLY | os.O_BINARY)


def add_links(links):
    """Append only: nothing already in a conversation file changes. The file keeps its time, so `claude --resume` keeps its order."""
    n = 0
    for path, line in links:
        st = data = None
        try:
            st = os.stat(path)
            with open(path, 'rb') as f:
                f.seek(-1, 2)
                data = (b'' if f.read(1) == b'\n' else b'\n') + line + b'\n'
            with open(path, 'ab', buffering=0, opener=append_opener) as f:
                if f.write(data) != len(data):
                    raise OSError(f'disk full? {path}')
            n += 1
        except OSError as e:
            print(t(f'  ⚠️ Remote Control link not updated: {e}', f'  ⚠️ Remote Control 連結沒有更新：{e}'))
            if data:
                undo_partial(path, st.st_size, data)
        if data:
            try:
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
    return n


def undo_partial(path, size, data):
    """Remove the start of a line that couldn't be written completely, or the next message would be glued to it."""
    try:
        with open(path, 'rb+') as f:
            f.seek(size)
            rest = f.read()
            if rest and data.startswith(rest):   # never cut anything another program wrote
                f.truncate(size)
    except OSError:
        pass


def backups(state_dir):
    bd = os.path.join(state_dir, 'backups')
    if not os.path.isdir(bd):
        return []
    return sorted(b for b in os.listdir(bd) if os.path.isfile(os.path.join(bd, b, 'manifest.json')))


def apply(root, state_dir, writes, removes, new_state):
    base = os.path.dirname(root)
    removes = [x for x in removes if os.path.exists(x)]
    need = sum(len(b) for _, b, _, _ in writes)
    need += sum(os.path.getsize(x) for x, _, _, _ in writes if os.path.exists(x))
    need += sum(os.path.getsize(x) for x in removes)
    free = shutil.disk_usage(root).free
    if free < need + DISK_MARGIN:
        raise SystemExit(t(f'Not enough disk space: need about {need >> 20} MB plus a {DISK_MARGIN >> 20} MB margin, only {free >> 20} MB free. No files were written.',
                           f'磁碟空間不夠：需要約 {need >> 20} MB 外加 {DISK_MARGIN >> 20} MB 餘裕，只剩 {free >> 20} MB。沒有寫入任何檔。'))

    bd = os.path.join(state_dir, 'backups')
    os.makedirs(bd, mode=0o700, exist_ok=True)
    bid = time.strftime('%Y%m%d-%H%M%S')
    while os.path.exists(os.path.join(bd, bid)) or os.path.exists(os.path.join(bd, bid + '.partial')):
        bid += 'x'
    part = os.path.join(bd, bid + '.partial')
    os.makedirs(part, mode=0o700)
    sp = os.path.join(state_dir, 'state.json')
    man = {'base': base, 'created': [], 'saved': [], 'state': read_json(sp)[1] if os.path.exists(sp) else None}

    def save(path):
        rel = os.path.relpath(path, base)
        dst = os.path.join(part, 'files', rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        copy(path, dst)
        man['saved'].append(rel)

    for path, _, _, _ in writes:
        if os.path.exists(path):
            save(path)
        else:
            man['created'].append(os.path.relpath(path, base))
    for path in removes:
        save(path)
    atomic_write(os.path.join(part, 'manifest.json'), dumps(man, indent=1), 0o600)
    os.rename(part, os.path.join(bd, bid))   # touch app files only after the backup is fully on disk

    for path, body, mode, mtime_ns in writes:
        atomic_write(path, body, mode, mtime_ns)
    for path in removes:
        os.remove(path)
    atomic_write(sp, dumps({'synced_at': time.time(), **new_state}), 0o600)

    for b in backups(state_dir)[:-KEEP_BACKUPS]:
        shutil.rmtree(os.path.join(bd, b))
    return bid


def discard(path):
    """Delete a temporary file or folder, as far as possible. Windows doesn't delete read-only files, so make them writable first."""
    for p in [path] + [os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs]:
        with contextlib.suppress(OSError):
            os.chmod(p, 0o700)
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            os.remove(path)


@contextlib.contextmanager
def temporary(path):
    """A temporary file or folder that the block moves into place. One left by a killed run must not block this one, and after a
    failure none stays behind (it may hold a login)."""
    discard(path)
    try:
        yield path
    finally:
        discard(path)


def copy(src, dst):
    """shutil.copy2, but the data is on the disk when it returns: a power loss right after a rename could leave a file of zeros."""
    with open(src, 'rb') as s, open(dst, 'wb') as d:
        shutil.copyfileobj(s, d)
        d.flush()
        os.fsync(d.fileno())
    shutil.copystat(src, dst)


def atomic_write(path, body, mode, mtime_ns=None):
    with temporary(os.path.join(os.path.dirname(path), TMP + os.path.basename(path))) as tmp:
        with open(tmp, 'wb') as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if mtime_ns:
            os.utime(tmp, ns=(mtime_ns, mtime_ns))
        replace(tmp, path)


def replace(src, dst):
    """os.replace; on Windows, antivirus and indexing services briefly hold freshly written files open, so retry after a short wait when denied."""
    for i in range(10):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WIN or i == 9:
                raise
            time.sleep(0.2)


def restore_plan(root, state_dir, bid):
    """Turn a backup into writes/removes for apply(), so a restore is itself backed up and can be undone."""
    bs = backups(state_dir)
    if not bs:
        raise SystemExit(t('No backups.', '沒有任何備份。'))
    bid = bid or bs[-1]
    if bid not in bs:
        raise SystemExit(t(f'Backup {bid} not found. Available: ', f'找不到備份 {bid}。可用：') + ', '.join(bs))
    bdir = os.path.join(state_dir, 'backups', bid)
    _, man = read_json(os.path.join(bdir, 'manifest.json'))
    base = os.path.dirname(root)
    if os.path.realpath(man['base']) != os.path.realpath(base):
        raise SystemExit(t(f"Backup {bid} belongs to a different location: {man['base']}", f"備份 {bid} 屬於另一個位置：{man['base']}"))
    writes = []
    for rel in man['saved']:
        src = os.path.join(bdir, 'files', rel)
        st = os.stat(src)
        with open(src, 'rb') as f:
            body = f.read()
        try:
            if rel.endswith('.json'):   # sessions, archive list, routines
                json.loads(body)
        except ValueError:   # up to 0.1.9 a power loss could leave zeros in a backup
            raise SystemExit(t(f'Backup {bid} is damaged ({rel}), so it was not used. No files were written. Another one: cdswap backups, then cdswap restore <backup-id>',
                               f'備份 {bid} 損壞了（{rel}），所以沒有用它。沒有寫入任何檔。換一個：先跑 cdswap backups，再跑 cdswap restore <備份編號>')) from None
        writes.append((os.path.join(base, rel), body, st.st_mode & 0o777, st.st_mtime_ns))
    removes = [os.path.join(base, rel) for rel in man['created'] if os.path.exists(os.path.join(base, rel))]
    return bid, writes, removes, {**(man['state'] or {}), 'moved': True}, len(bs) - 1 - bs.index(bid)


def win_app_procs():
    """Windows: claude.exe processes under the app's install folder, Squirrel or MSIX [(pid, parent pid)]; the terminal claude.exe lives elsewhere and doesn't count.
    crashpad (the crash reporter) doesn't count either: it can linger after the app exits and would make us wait for nothing.
    Command lines are matched inside PowerShell only and never returned."""
    d = (APP_EXE_DIR + os.sep).replace("'", "''")
    cmd = ("Get-CimInstance Win32_Process -Filter 'Name=''claude.exe''' | Where-Object { $_.ExecutablePath -and "
           f"($_.ExecutablePath.StartsWith('{d}', [StringComparison]::OrdinalIgnoreCase) -or "
           "$_.ExecutablePath -like '*\\WindowsApps\\Claude_*__pzs8sxrjxfjjc\\*') -and "   # MSIX: the folder name holds the version
           "$_.CommandLine -notlike '*--type=crashpad-handler*' } | ForEach-Object { [string]$_.ProcessId + ' ' + $_.ParentProcessId }")   # no double quotes: Windows rewrites them when building the command line
    r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', cmd],
                       capture_output=True, text=True, errors='replace', timeout=60)
    if r.returncode != 0:
        raise RuntimeError(t(f"can't tell whether Claude Desktop is running (PowerShell: {(r.stderr or r.stdout).strip()[:120]})",
                             f'判斷不了 Claude app 有沒有在執行（PowerShell：{(r.stderr or r.stdout).strip()[:120]}）'))
    return [(int(a), int(b)) for a, b in (ln.split() for ln in r.stdout.splitlines() if len(ln.split()) == 2)
            if a.isdigit() and b.isdigit()]


def win_main_pids(procs):
    """The main process is the one whose parent isn't an app process (all the others are renderer/gpu/utility processes it started)."""
    pids = {p for p, _ in procs}
    return [p for p, pp in procs if pp not in pids]


def login_locked():
    """Windows: the running app holds its cookie file so that nobody else can open it. This shows that the app is open even when
    its processes aren't where win_app_procs() looks, e.g. after it moved to another kind of install. None: no such file (signed out)."""
    try:
        open(os.path.join(os.path.dirname(DEFAULT_ROOT), 'Network', 'Cookies'), 'rb').close()
    except PermissionError:
        return True
    except OSError:
        return None
    return False


def app_elsewhere():
    """Windows, only while the app is open: its MSIX install doesn't hold the cookie file in the folder we use, so its data is somewhere else."""
    return WIN and os.path.isdir(MSIX_DATA) and login_locked() is False


def app_running():
    if WIN:
        return bool(win_app_procs()) or bool(login_locked())
    r = subprocess.run(['osascript', '-e', f'application id "{APP_ID}" is running'], capture_output=True, text=True)
    out = r.stdout.strip()
    if r.returncode != 0 or out not in ('true', 'false'):
        raise RuntimeError(t(f"can't tell whether Claude Desktop is running (osascript: {(r.stderr or out).strip()[:120]})",
                             f'判斷不了 Claude app 有沒有在執行（osascript：{(r.stderr or out).strip()[:120]}）'))
    return out == 'true'


def open_app():
    if WIN:
        app = os.path.basename(MSIX_DATA) + '!Claude' if os.path.isdir(MSIX_DATA) else WIN_APP_ID
        subprocess.run(['explorer.exe', f'shell:AppsFolder\\{app}'])   # Start menu AppID; opened in 0.5 s on real hardware (Squirrel, 2026-10-20)
    else:
        subprocess.run(['open', '-b', APP_ID])


def quit_app(timeout=60):
    if WIN:   # normal close signal to the main process only (no /F). Tested 2026-10-20: with no session running everything exits within 1 s; with a session running it hadn't exited after 20 s (probably a confirmation dialog)
        subprocess.run(['taskkill'] + [a for p in win_main_pids(win_app_procs()) for a in ('/PID', str(p))], capture_output=True)
    else:
        subprocess.run(['osascript', '-e', f'tell application id "{APP_ID}" to quit'], capture_output=True)
    end = time.time() + timeout   # time-based: on Windows each process check spawns PowerShell, which alone takes almost a second
    while time.time() < end:
        if not app_running():
            time.sleep(2)   # let the app finish writing its shutdown files
            return True
        time.sleep(0.5)
    return False


def confirm(msg):
    try:
        return input(msg + ' [y/N] ').strip().lower() in ('y', 'yes')
    except EOFError:
        return False


def save_state(state_dir, new_state):
    atomic_write(os.path.join(state_dir, 'state.json'), dumps({'synced_at': time.time(), **new_state}), 0o600)


def load_state(state_dir):
    sp = os.path.join(state_dir, 'state.json')
    return read_json(sp)[1] if os.path.exists(sp) else {}


def pins_trusted(state):
    """Accounts whose pin changes are synced. Up to 0.1.5 pins_ok held one account (or None) instead of a list."""
    v = state.get('pins_ok') or []
    return {v} if isinstance(v, str) else set(v)


HELP = t("""usage: cdswap <command> [args] [options]

Multi-account sync for Claude Desktop (account numbers match cswap)

Commands:
  cdswap                           full-screen UI (same look as cswap; outside an interactive terminal it runs cdswap list)
  cdswap tui                       same as above, always opens the full-screen UI
  cdswap help                      show this help
  cdswap list                      list app accounts: cswap number, email, session count, signed-in account
  cdswap status                    the account the app is signed in to
  cdswap switch <number|email>     switch the app's signed-in account (quit app → save current login → sync → restore target login → reopen)
  cdswap add                       save the login of the app's current account (like cswap add; afterwards you can switch to it directly)
  cdswap add --new                 add a new account: save the current one, sign out locally, the app reopens on the sign-in screen
                                   (no need to sign out in the app)
  cdswap sync                      sync sessions, archive and routines, and save the current account's sidebar groups as the template
  cdswap sync --dry-run            preview only; works while the app is open
  cdswap sync --relink             also send messages from the phone back to the session they were started in (only when a sync asks for it)
  cdswap groups [--json]           the group template (the version for the current account; /cdswap-groups in the app uses it)
  cdswap link-cli [on|off]         when switching the app, also switch the terminal's cswap to the same account (default off)
  cdswap restore [backup-id]       undo a sync (default: the latest; a restore can itself be undone)
  cdswap backups                   list backups
  cdswap install-command           install the /cdswap-groups command into Claude Code
  cdswap --version                 show the version

Options:
  -y, --yes                        don't ask, just do it
  --no-app                         don't quit/reopen the app for you (the app must already be closed)

Run switch/sync/restore yourself in a terminal (macOS Terminal or Windows PowerShell); don't ask Claude to run them
(quitting the app interrupts Claude too).
Sidebar groups live inside the app and cdswap can't change them; after switching, type /cdswap-groups in any session in the app to apply them.
The first switch to each account needs one manual sign-in; after that you can switch directly.
The language follows the system locale; force it with CDSWAP_LANG=en or CDSWAP_LANG=zh-TW.""",
         """usage: cdswap <command> [args] [options]

Claude 桌面 app 多帳號同步（帳號編號跟 cswap 一致）

Commands:
  cdswap                           全螢幕介面（跟 cswap 同一套外觀；不是互動終端機時＝cdswap list）
  cdswap tui                       同上，明確開啟全螢幕介面
  cdswap help                      顯示這份說明
  cdswap list                      列出 app 帳號：cswap 編號、email、session 數、目前登入
  cdswap status                    目前 app 登入的帳號
  cdswap switch <編號|email>       切換 app 登入的帳號（關 app → 存目前登入 → 同步 → 換上目標登入 → 重開）
  cdswap add                       存下 app 目前登入帳號的登入（像 cswap add；之後可直接 switch 過來）
  cdswap add --new                 加新帳號：存好目前的、在本機登出，app 重開停在登入畫面（不用在 app 按登出）
  cdswap sync                      同步 session／封存／routine，並記下目前帳號的側邊欄分組當範本
  cdswap sync --dry-run            只預覽，app 開著也可以
  cdswap sync --relink             另外讓手機那邊的訊息回到原本的 session（同步時有提示才需要）
  cdswap groups [--json]           分組範本（套用到目前帳號的版本；app 裡打 /cdswap-groups 會用它）
  cdswap link-cli [on|off]         切 app 時終端機 cswap 也跟著切到同一個帳號（預設 off）
  cdswap restore [備份編號]        退回某次同步（預設最近一次；還原本身也能再撤銷）
  cdswap backups                   列出備份
  cdswap install-command           把 /cdswap-groups 指令安裝到 Claude Code
  cdswap --version                 顯示版本

Options:
  -y, --yes                        不問直接做
  --no-app                         不幫你關／開 app（app 必須已經關閉）

請在終端機（macOS 的「終端機」或 Windows 的 PowerShell）執行 switch／sync／restore；不要叫 Claude 代跑（關 app 會連它一起中斷）。
側邊欄分組存在 app 內部，cdswap 改不到；切換帳號後在 app 任一 session 打 /cdswap-groups 套用。
每個帳號第一次 switch 過去時要手動登入一次，之後就能直接切。
語言跟隨系統語系；可用 CDSWAP_LANG=en 或 CDSWAP_LANG=zh-TW 強制指定。""")


CSWAP = 'cswap'
CSWAP_SEQ = os.path.join(os.path.expanduser('~'), '.claude-swap-backup', 'sequence.json')   # cswap's account list on macOS/Windows


def settings(state_dir):
    p = os.path.join(state_dir, 'settings.json')
    return read_json(p)[1] if os.path.exists(p) else {}


def set_setting(state_dir, key, value):
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    atomic_write(os.path.join(state_dir, 'settings.json'), dumps(dict(settings(state_dir), **{key: value})), 0o600)


def link_cli(state_dir, n):
    """With link-cli on, also switch the terminal's cswap to the same number; a failure only warns, since the app has already switched."""
    if not settings(state_dir).get('link_cli'):
        return
    if n is None:
        print(t('▸ Terminal not switched: this account has no cswap number (it will follow once you cswap add it in the terminal)',
                '▸ 終端機沒跟著切：這個帳號在 cswap 沒有編號（在終端機 cswap add 它之後就會跟）'), flush=True)
        return
    print(t(f'▸ Switching the terminal to {n} as well (cswap switch {n})…', f'▸ 終端機也切到 {n}（cswap switch {n}）…'), flush=True)
    try:
        r = subprocess.run([CSWAP, 'switch', str(n)], capture_output=True, text=True, errors='replace', timeout=120, stdin=subprocess.DEVNULL)
        out, ok = (r.stdout + r.stderr).strip(), r.returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        out, ok = str(e), False
    for line in out.splitlines()[-3:]:
        print(f'  {line}', flush=True)
    if not ok:
        print(t(f"  ⚠️ The terminal didn't switch (the app already did); run this in a terminal yourself: cswap switch {n}",
                f'  ⚠️ 終端機沒切成功（app 已經切好了）；請自己在終端機跑：cswap switch {n}'), flush=True)


def launch_tui(args):
    """Full-screen UI built on cswap's Textual components (claude-swap is a dependency); returns only if they fail to load."""
    try:
        from . import tui
    except ImportError as e:   # a claude-swap upgrade changed its internals
        print(t(f'Full-screen UI unavailable ({e}); showing the text list instead.',
                f'全螢幕介面載入失敗（{e}），改用文字模式。'), file=sys.stderr)
        return
    sys.exit(tui.main(['--root', args.root, '--state', args.state]))


def command_file():
    """Where /cdswap-groups is installed: Claude Code's user commands (honours CLAUDE_CONFIG_DIR)."""
    base = os.environ.get('CLAUDE_CONFIG_DIR') or os.path.join(os.path.expanduser('~'), '.claude')
    return os.path.join(base, 'commands', 'cdswap-groups.md')


def command_outdated():
    """Up to 0.1.5, /cdswap-groups didn't run `groups --applying` before it unpins sessions to move them. This version trusts an
    account's pins for good, so if such a run is interrupted, the next sync would unpin them in every account."""
    try:
        with open(command_file(), encoding='utf-8') as f:
            return '--applying' not in f.read()
    except (OSError, ValueError):   # not installed there
        return False


def install_command():
    dst = command_file()
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'commands', 'cdswap-groups.md'), dst)
    print(t(f'Installed /cdswap-groups: {dst}', f'已安裝 /cdswap-groups：{dst}'))
    return 0


def cswap_accounts():
    """[(cswap number, email, account UUID, org UUID)]; empty if cswap isn't installed or fails (only the numbers are missing then).

    `cswap list --json` has no account UUID, so it is read from cswap's own account list (email, UUID and org only, no
    credentials); '' when that is unreadable or the slot's email doesn't match.
    """
    try:
        r = subprocess.run([CSWAP, 'list', '--json'], capture_output=True, text=True, errors='replace', timeout=60)
        accts = json.loads(r.stdout)['accounts']
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return []
    try:
        seq = read_json(CSWAP_SEQ)[1]['accounts']
    except (OSError, ValueError, KeyError, TypeError):
        seq = {}
    out = []
    for a in accts:
        s = (seq if isinstance(seq, dict) else {}).get(str(a.get('number')))
        u = s.get('uuid') if isinstance(s, dict) and s.get('email') == a.get('email') else ''
        out.append((a.get('number'), a.get('email', ''), (u or '').strip(), a.get('organizationUuid') or ''))
    return out


def cswap_of(cs, acct, homes):
    """(cswap number, email) of an app account. Matched by account UUID; otherwise by home org, but only when that org
    belongs to exactly one app account and one unclaimed cswap account (members of a Team org share the org UUID)."""
    for n, email, u, _ in cs:
        if u == acct:
            return n, email
    org = os.path.basename(homes[acct])
    hits = [(n, email) for n, email, u, o in cs if o == org and u not in homes]
    if len(hits) == 1 and sum(os.path.basename(d) == org for d in homes.values()) == 1:
        return hits[0]
    return None, ''


def current_account(root):
    """UUID of the account the app is signed in to (the app's own ownerAccountId; no credentials)."""
    try:
        return read_json(os.path.join(os.path.dirname(root), 'cowork-enabled-cli-ops.json'))[1].get('ownerAccountId')
    except (OSError, ValueError, AttributeError):
        return None


def accounts_table(root, state_dir, only_current=False):
    homes, skipped, _ = discover(root, load_state(state_dir).get('homes', {}))
    cs, cur = cswap_accounts(), current_account(root)
    rows = []
    for a in list(homes) + skipped:
        n, email = cswap_of(cs, a, homes) if a in homes else (None, '')
        count = sum(1 for f in os.listdir(homes[a]) if f.startswith('local_') and f.endswith('.json')) if a in homes else 0
        rows.append((n if n is not None else 99, f"  {n if n is not None else '-'}: {email or t('(no matching cswap account)', '（cswap 沒有對應帳號）')}  "
                     f"{a[:8]}  {count} sessions" + ('  (current)' if a == cur else '') + ('  [saved]' if has_login(state_dir, a) else '')
                     + (t('  (no sessions yet; sync skips it)', '  （還沒有 session，同步會略過）') if a in skipped else ''), a))
    rows.sort()
    if only_current:
        rows = [r for r in rows if r[2] == cur]
        if not rows:
            print(t("Can't tell which account Claude Desktop is signed in to.", '看不出 app 目前登入哪個帳號。'))
            return 1
    print('App accounts:')
    for _, line, _ in rows:
        print(line)
    if not shutil.which(CSWAP):
        print(t("cswap isn't on PATH, so accounts have no numbers. Installed with uv? Run: "
                'uv tool install cdswap --with-executables-from claude-swap',
                '找不到 cswap 指令，所以帳號沒有編號。用 uv 裝的話跑：uv tool install cdswap --with-executables-from claude-swap'))
    print_importable()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='cdswap', add_help=False)
    ap.add_argument('command', nargs='?', choices=['help', 'tui', 'list', 'status', 'switch', 'add', 'sync', 'groups', 'link-cli', 'restore', 'backups',
                                                     'install-command'])
    ap.add_argument('backup_id', nargs='?')   # backup id for restore; target account for switch
    ap.add_argument('-h', '--help', action='store_true')
    ap.add_argument('--version', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--new', action='store_true')
    ap.add_argument('--relink', action='store_true')
    ap.add_argument('--applied', action='store_true')
    ap.add_argument('--applying', action='store_true')
    ap.add_argument('-y', '--yes', action='store_true')
    ap.add_argument('--no-app', action='store_true')
    ap.add_argument('--root', default=DEFAULT_ROOT)
    ap.add_argument('--state', default=DEFAULT_STATE)
    ap.add_argument('--projects')   # conversation files; the real ones are used only with the real --root
    args = ap.parse_args(argv)
    if WIN:   # piped output (e.g. /cdswap-groups reading --json) would use the ANSI code page and crash on CJK or symbols
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure') and not stream.isatty():
                stream.reconfigure(encoding='utf-8', errors='replace')
    if args.help or args.command == 'help':
        print(HELP)
        return 0
    if args.version:
        print(f'cdswap {__version__}')
        return 0
    if args.command == 'install-command':
        return install_command()
    root = os.path.abspath(args.root)
    if args.command != 'link-cli' and not os.path.isdir(root):   # Claude Desktop missing or its Code tab never opened
        print(t(f"Claude Desktop's Code session folder was not found: {root}\nInstall Claude Desktop and open its Code tab once, then try again.",
                f'找不到 Claude 桌面 app 的 Code session 資料夾：{root}\n請先安裝 Claude 桌面 app 並打開過一次 Code 分頁，再試一次。'),
              file=sys.stderr)
        return 2
    if args.command in (None, 'tui'):
        if args.command == 'tui' or (sys.stdin.isatty() and sys.stdout.isatty() and not os.environ.get('CLAUDECODE')):
            launch_tui(args)   # exits when the UI ran
        args.command = 'list'
    real = os.path.realpath(root) == os.path.realpath(DEFAULT_ROOT)
    os.makedirs(args.state, mode=0o700, exist_ok=True)
    if args.command in ('list', 'status'):
        try:
            return accounts_table(root, args.state, only_current=args.command == 'status')
        except FormatError as e:
            print(t(f'Stopped: {e}', f'停手：{e}'), file=sys.stderr)
            return 2
    # Reported by /cdswap-groups: --applying before it unpins pinned sessions to move them (an interrupted run must
    # not spread those unpins), --applied once the pins are back: from then on this account's pin changes are trusted
    if args.command == 'groups' and (args.applied or args.applying):
        cur = current_account(root)
        with open(os.path.join(args.state, 'lock'), 'w') as lk:
            try:
                lock_nb(lk)
            except OSError:
                raise SystemExit(t('Another cdswap is running; try again when it finishes.', '另一個 cdswap 正在跑，等它結束再試。'))
            st = load_state(args.state)
            if not cur or not st:
                raise SystemExit(t("Can't tell which account Claude Desktop is signed in to, or nothing has been synced yet.",
                                   '看不出 app 目前登入哪個帳號，或還沒同步過。'))
            st['pins_ok'] = sorted(pins_trusted(st) | {cur} if args.applied else pins_trusted(st) - {cur})
            atomic_write(os.path.join(args.state, 'state.json'), dumps(st), 0o600)
        if not args.applied:
            print(t(f"Recorded: groups and pins are being applied in account {cur[:8]}; its pin changes are not synced until that is done.",
                    f'已記下：帳號 {cur[:8]} 正在套用分組與釘選，完成前它的釘選變動先不同步。'))
            return 0
        print(t(f"Recorded: account {cur[:8]}'s pins now match the template; from now on its pin changes sync to the other accounts.",
                f'已記下：帳號 {cur[:8]} 的釘選已對齊範本，之後它的釘選變動會同步到其他帳號。'))
        return 0
    if args.command == 'groups':
        if args.json and command_outdated():   # the first step of every /cdswap-groups version, which stops if it fails
            raise SystemExit(t('The installed /cdswap-groups is from an older cdswap and could remove pins in every account. '
                               'Run `cdswap install-command`, then run /cdswap-groups again.',
                               '已安裝的 /cdswap-groups 是舊版 cdswap 的，可能讓所有帳號的釘選消失。先跑 `cdswap install-command`，再重新打一次 /cdswap-groups。'))
        g = groups_for_current(root, args.state)
        if args.json:
            print(json.dumps(g, ensure_ascii=False))
        else:
            print(t(f"Group template from {g['source'][:8]} ({time.strftime('%m-%d %H:%M', time.localtime(g['captured_at']))}), "
                    f"for the current account {g['account'][:8]}:",
                    f"分組範本來自 {g['source'][:8]}（{time.strftime('%m-%d %H:%M', time.localtime(g['captured_at']))}），"
                    f"套用到目前帳號 {g['account'][:8]}："))
            for x in g['groups']:
                print(f"  {x['name']}  {len(x['sessions'])} sessions")
            print(t(f"Pin template: {len(g['pinned'])}; extra pins in this account: {len(g['unpin_candidates'])}",
                    f"釘選範本 {len(g['pinned'])} 個；這個帳號多釘的 {len(g['unpin_candidates'])} 個"))
        return 0
    if args.command == 'link-cli':
        if args.backup_id not in (None, 'on', 'off'):
            raise SystemExit(t('Usage: cdswap link-cli [on|off]', '用法：cdswap link-cli [on|off]'))
        if args.backup_id:
            set_setting(args.state, 'link_cli', args.backup_id == 'on')
        on = settings(args.state).get('link_cli', False)
        print(t(f"link-cli: {'on' if on else 'off'} (", f"link-cli：{'on' if on else 'off'}（")
              + (t('cdswap switch also switches the terminal cswap to the same account', 'cdswap switch 切 app 時，終端機 cswap 也切到同一個帳號') if on
                 else t('only the app switches; run cdswap link-cli on to have the terminal follow', '只切 app；要終端機跟著切就跑 cdswap link-cli on'))
              + t(')', '）'))
        return 0
    lock = open(os.path.join(args.state, 'lock'), 'w')
    try:
        lock_nb(lock)
    except OSError:
        print(t('Another cdswap is running.', '另一個 cdswap 正在跑。'), file=sys.stderr)
        return 1

    if args.command == 'backups':
        for b in backups(args.state):
            print(b)
        return 0

    if args.dry_run and args.command != 'sync':
        print(t('--dry-run works with sync only; nothing was changed.', '--dry-run 只能搭配 sync；沒有做任何變更。'), file=sys.stderr)
        return 2
    writing = not args.dry_run
    if writing and real and os.environ.get('CLAUDECODE'):
        print(t("Run this directly in a terminal, don't ask Claude to run it: quitting the app would interrupt this command too."
                ' (--dry-run previews are fine)',
                '請在終端機直接執行，不要叫 Claude 代跑：關閉 app 會把這個指令一起中斷。'
                '（--dry-run 預覽不受限）'), file=sys.stderr)
        return 3

    def update_links(p, acct):   # only this step stops at an error: Remote Control then needs a second try
        projects = args.projects or (PROJECTS if real else None)
        try:
            n_links = add_links(plan_links(projects, p, acct)) if projects else 0
            if n_links:
                print(t(f'▸ Remote Control: updated the cloud link of {n_links} conversation(s) for this account',
                        f'▸ Remote Control：{n_links} 個對話的雲端連結換成這個帳號的'), flush=True)
        except (FormatError, OSError) as e:
            print(t(f'  ⚠️ Remote Control links left alone: {e}', f'  ⚠️ Remote Control 連結沒有動：{e}'), flush=True)

    closed, had = False, backups(args.state)
    try:
        close_app = writing and real and app_running()
        if close_app and app_elsewhere():
            raise RuntimeError(t(f"Claude Desktop is open but isn't using {os.path.dirname(root)}, so its data must be somewhere else now. "
                                 'If it was just opening or closing, try again; otherwise please report this',
                                 f'Claude app 開著，但沒有在用 {os.path.dirname(root)}，資料應該已經搬到別的地方。'
                                 '如果 app 剛好正在開啟或關閉，請再試一次；不是的話請回報這個問題'))
        if close_app and args.no_app:
            print(t(f'Claude Desktop is still open. Quit it first ({QUIT_HINT}), or drop --no-app to let cdswap quit it.',
                    f'Claude app 還開著。請先關閉（{QUIT_HINT}），或拿掉 --no-app 讓工具代關。'), file=sys.stderr)
            return 3

        if args.command == 'restore':
            bid, writes, removes, st, later = restore_plan(root, args.state, args.backup_id)
            msg = t(f'Restore backup {bid}: put back {len(writes)} original file(s) and delete {len(removes)} file(s) created by that sync',
                    f'還原備份 {bid}：放回 {len(writes)} 個原檔、刪掉 {len(removes)} 個那次同步新建的檔')
            if later:
                msg += t(f' (note: {later} later sync(s) exist; their changes will be rolled back too)',
                         f'（注意：它之後還有 {later} 次同步，那些變更也會一起退回）')
            msg += (t('. The current state is backed up first, so this can be undone', '。還原前會先備份現狀，可以再撤銷')
                    + (t('; Claude Desktop will be quit first', '；會先關閉 Claude app') if close_app else '') + t('. Continue?', '。確定？'))
            if not args.yes and not confirm(msg):
                return 1
            if close_app:
                closed = True
                if not do_quit():
                    return 3
            nb = apply(root, args.state, writes, removes, st)
            print(t(f'Restored backup {bid}. To undo this restore, run: cdswap restore {nb}', f'已還原備份 {bid}。要撤銷這次還原就跑：cdswap restore {nb}'))
            return 0

        if args.command == 'add':   # like cswap add: save the current login (quit the app first so database files aren't saved mid-write)
            cur = current_account(root)
            msg = (t(f'Save the login of the current account {str(cur)[:8]}, sign the app out locally, and reopen it on the sign-in screen so you can sign in to a new account?',
                     f'存好目前帳號 {str(cur)[:8]} 的登入、把 app 在本機登出，重開後停在登入畫面讓你登入新帳號？') if args.new
                   else t(f'Save a login snapshot of the account the app is signed in to ({str(cur)[:8]})?',
                          f'存下 app 目前登入帳號 {str(cur)[:8]} 的登入快照？'))
            if not args.yes and not confirm(msg + (t(' The app will be quit first (running sessions will be interrupted) and reopened when done.',
                                                     '會先關閉 app（執行中的 session 會中斷），完成後自動重開。') if close_app else '')):
                return 1
            if close_app:
                closed = True
                if not do_quit():
                    return 3
            app_dir, cur = os.path.dirname(root), current_account(root)
            out = signed_out(app_dir)
            if out and not args.new:
                raise RuntimeError(t('no account is signed in to the app, so there is no login to save', 'app 目前沒有登入的帳號，沒有登入可以存'))
            if out:
                print(t('▸ No account is signed in to the app; nothing to save', '▸ app 目前沒有登入的帳號，不用存'), flush=True)
            else:
                save_login(app_dir, args.state, cur)
                print(t(f'▸ Saved the login snapshot of {cur[:8]}; you can now cdswap switch to it directly',
                        f'▸ 已存下 {cur[:8]} 的登入快照，之後可以直接 cdswap switch 切過來'), flush=True)
            if args.new:
                was, closed = closed, False   # reopen the app only on a whole login or none, also after Ctrl-C
                done = swap_login(app_dir, args.state, None, None if out else cur)   # local sign-out: bypasses the app's Sign out, so the login isn't revoked on the server
                closed = was and (done or has_tokens(app_dir))
                if not done:
                    return 3
                print(t('▸ Signed out locally. When the app reopens, sign in to the new account and open its Code tab once; '
                        'it is saved automatically when you switch away (or run cdswap add). Also cswap add it in the terminal so the numbers match',
                        '▸ 已在本機登出。app 重開後請登入新帳號，並在那個帳號開一次 Code 分頁；'
                        '之後從它切走時會自動存下（也可以 cdswap add）。終端機也 cswap add 它，編號就會一致'), flush=True)
            return 0

        if args.command == 'switch':
            if not args.backup_id:
                raise SystemExit(t('Which account? For example: cdswap switch 2', '要切到哪個帳號？例如：cdswap switch 2'))
            target, n, email = resolve_target(root, args.state, args.backup_id)
            app_dir, cur = os.path.dirname(root), current_account(root)
            if target == cur and has_tokens(app_dir):
                app_json(app_dir, 'config.json')   # has_tokens() also says yes when it can't be read
                print(t(f'The app is already on {n}: {email}; nothing to switch.', f'app 目前就是 {n}: {email}，不用切。'))
                link_cli(args.state, n)
                return 0
            mend_login(args.state, target)
            known = has_login(args.state, target)
            if known and target != cur:
                check_login(args.state, target)   # before the app is quit; restore_login() checks too, but by then the sessions are synced
            if not args.yes and not confirm(
                    t(f'Switch Claude Desktop to {n}: {email}?', f'切換 Claude app 到 {n}: {email}？')
                    + (t(' The app will be quit first (running sessions will be interrupted) and reopened when done.',
                         '會先關閉 app（執行中的 session 會中斷），完成後自動重開。') if close_app else '')
                    + (t(' The terminal cswap switches too.', '終端機的 cswap 也會一起切。') if n is not None and settings(args.state).get('link_cli') else '')
                    + ('' if known else t('\n(This account has no login snapshot yet: the app will reopen on the sign-in screen; after one sign-in you can switch directly)',
                                          '\n（這個帳號還沒有登入快照：app 重開後會停在登入畫面，登入一次之後就能直接切）'))):
                return 1
            if close_app:
                closed = True
                if not do_quit():
                    return 3
            cur = current_account(root)
            out = signed_out(app_dir)   # only now: the cookie file can be read once the app is closed
            if target == cur and not out and app_json(app_dir, 'config.json').get('lastKnownAccountUuid') == cur:   # else save_login() stops
                print(t(f'The app is already on {n}: {email}; nothing to switch.', f'app 目前就是 {n}: {email}，不用切。'))
                link_cli(args.state, n)
                return 0
            if known:
                check_login(args.state, target)
            if not out:
                print(t(f'▸ Saving the login of the current account {str(cur)[:8]}…', f'▸ 存下目前帳號 {str(cur)[:8]} 的登入…'), flush=True)
                save_login(app_dir, args.state, cur)
            else:
                print(t('▸ No account is signed in to the app; nothing to save', '▸ app 目前沒有登入的帳號，不用存'), flush=True)
            print(t('▸ Syncing sessions, archive, routines…', '▸ 同步 session、封存、routine…'), flush=True)
            p = plan_now(root, args.state)
            report(p)
            if p['writes'] or p['removes']:
                bid = apply(root, args.state, p['writes'], p['removes'], p['state'])
                print(t(f'▸ Written (backup id {bid})', f'▸ 寫入（備份編號 {bid}）'), flush=True)
            else:
                save_state(args.state, p['state'])
            if known:
                print(t(f'▸ Restoring the login of {n}: {email}…', f'▸ 換上 {n}: {email} 的登入…'), flush=True)
            else:
                print(t(f'▸ {n}: {email} has no login snapshot yet: signing the app out first; it will reopen on the sign-in screen, '
                        'so sign in to this account once (after that you can switch directly)',
                        f'▸ {n}: {email} 還沒有登入快照：先把 app 登出，重開後會停在登入畫面，請登入這個帳號一次（之後就能直接切）'), flush=True)
            was, closed = closed, False   # reopen the app only on a whole login or none, also after Ctrl-C
            done = swap_login(app_dir, args.state, target if known else None, None if out else cur)
            closed = was and (done or has_tokens(app_dir))
            if not done:
                return 3
            update_links(p, target)   # after the login swap: a switch that fails before this leaves the conversations as they were
            link_cli(args.state, n)
            print(t('Switch complete. Type /cdswap-groups in any session in the app to apply the sidebar groups.',
                    '切換完成。到 app 任一 session 打 /cdswap-groups 套用側邊欄分組。'), flush=True)
            return 0

        def phone_links(p):   # the phone's messages may go to another conversation now
            cur = current_account(root)
            if (args.relink or p['moved']) and cur in p['homes']:
                update_links(p, cur)

        p = plan_now(root, args.state, args.relink)
        report(p)
        if args.dry_run:
            print(t('(Preview only; no files were written)', '（預覽模式，沒有寫入任何檔）'))
            return 0
        if not p['writes'] and not p['removes']:
            save_state(args.state, p['state'])   # still update the group template
            phone_links(p)   # an interrupted run may have left this step out
            print(t('All accounts are already in sync; nothing to do.', '所有帳號已經一致，不用動。'))
            return 0
        if not args.yes and not confirm(t('Sync now?', '確定要同步？')
                                        + (t(' Claude Desktop will be quit first (running sessions will be interrupted) and reopened after the sync.',
                                             '會先關閉 Claude app（執行中的 session 會中斷），同步完自動重開。') if close_app else '')):
            return 1
        if close_app:
            closed = True
            if not do_quit():
                return 3
            p = plan_now(root, args.state, args.relink)   # the app may have written files while quitting: plan again
            print(t('— App closed; results after rescanning —', '— app 已關閉，重新掃描後的結果 —'))
            report(p)
        bid = apply(root, args.state, p['writes'], p['removes'], p['state'])
        phone_links(p)
        print(t(f'Done. Backup id {bid} (to undo, run: cdswap restore {bid})', f'完成。備份編號 {bid}（要退回就跑：cdswap restore {bid}）'))
        return 0
    except Damaged as e:
        print(t(f'Stopped: {e}\nNo files were written.', f'停手：{e}\n沒有寫入任何檔。'), file=sys.stderr)
        return 2
    except FormatError as e:
        print(t(f'Stopped: {e}\nNo files were written. The app may have been updated; its new format must be checked before this tool is updated.',
                f'停手：{e}\n沒有寫入任何檔。app 可能改版了，要先確認新格式再更新本工具。'), file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(t(f'Stopped: {e}\nNo files were written.', f'停手：{e}\n沒有寫入任何檔。'), file=sys.stderr)
        return 3
    except OSError as e:   # disk full, a file held by another program
        new = [b for b in backups(args.state) if b not in had]   # apply() finishes its backup before it touches the first file
        print(t(f'Stopped: {e}\n', f'停手：{e}\n')
              + (t(f'Some session files may already be written; to put everything back, run: cdswap restore {new[0]}',
                   f'可能已經寫了一部分 session 檔；要全部退回就跑：cdswap restore {new[0]}') if new
                 else t('No files were written.', '沒有寫入任何檔。')), file=sys.stderr)
        return 3
    finally:
        if closed:
            try:
                if not (win_app_procs() if WIN else app_running()):   # Windows: an antivirus may still hold the cookie file we just wrote
                    open_app()
                    print(t('Reopened Claude Desktop.', '已重新開啟 Claude app。'))
            except RuntimeError:
                open_app()


def do_quit():
    wait = 300 if WIN else 60
    print(t('Quitting Claude Desktop…', '正在關閉 Claude app…')
          + (t(f" (the app won't quit by itself while a session is running: {QUIT_HINT}; waiting up to {wait // 60} min)",
               f'（有 session 在跑時 app 不會自己結束：請{QUIT_HINT}；最多等 {wait // 60} 分鐘）') if WIN else ''), flush=True)
    if quit_app(wait):
        return True
    print(t(f"The app didn't quit within {wait} s (a confirmation dialog may be open). No files were written. "
            f'Quit it manually ({QUIT_HINT}), then run the same command again',
            f'app 沒有在 {wait} 秒內關閉（可能跳出確認視窗）。沒有寫入任何檔。'
            f'請手動{QUIT_HINT}，確定結束後再執行同一個指令'), file=sys.stderr)
    return False


if __name__ == '__main__':
    sys.exit(main())

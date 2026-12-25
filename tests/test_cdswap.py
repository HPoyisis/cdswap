#!/usr/bin/env python3
"""cdswap self-test: build fake accounts in a temp dir and check each rule.

Run: python tests/test_cdswap.py (stdlib only, Python 3.9+)
"""
import fnmatch
import inspect
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['CDSWAP_LANG'] = 'en'   # module-level hints (QUIT_HINT, IMPORT_HINT, HELP) are resolved at import time
from cdswap import cli as cas  # noqa: E402
cas.ZH = False   # assertions below match the English messages

A, B, C, D = 'aaaaaaaa', 'bbbbbbbb', 'cccccccc', 'dddddddd'


def uid(tag):
    return f'{tag}-0000-0000-0000-000000000000'


def sk(acct):
    return f'{uid(acct)}/{org(acct)}'   # config key = account/org


def org(acct, n='1'):
    return f'{acct[0] * 8}-{n * 4}-1111-1111-111111111111'


def path(root, acct, name, o=None):
    return os.path.join(root, uid(acct), o or org(acct), name)


def session(root, acct, sid, mtime, o=None, **fields):
    p = path(root, acct, f'local_{uid(sid)}.json', o)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump({'sessionId': f'local_{uid(sid)}', 'cliSessionId': sid, **fields}, f, separators=(',', ':'), ensure_ascii=False)
    os.utime(p, (mtime, mtime))


def put(root, acct, name, obj, mtime=None):
    p = path(root, acct, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))
    if mtime:
        os.utime(p, (mtime, mtime))


def get(root, acct, name):
    p = path(root, acct, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding='utf-8') as f:
        return f.read() if name.startswith('deleted_') else json.load(f)


def snap(top):
    out = {}
    for dp, _, fs in os.walk(top):
        for f in fs:
            p = os.path.join(dp, f)
            with open(p, 'rb') as fh:
                out[os.path.relpath(p, top)] = fh.read()
    return out


def run(root, state, cmd='sync', *extra):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cas.main([cmd, *extra, '--root', root, '--state', state, '-y', '--no-app'])
    return rc, buf.getvalue()


def tasks(root, acct):
    return {t['id']: t for t in get(root, acct, 'scheduled-tasks.json')['scheduledTasks']}


def fake_exe(p, code):
    """Write a fake command (Python body); returns the path to run (Windows can't run a shebang script: wrap it in a .cmd)."""
    with open(p, 'w', encoding='utf-8') as f:
        f.write(f'#!{sys.executable}\n{code}')
    os.chmod(p, 0o755)
    if os.name == 'nt':
        with open(p + '.cmd', 'w', encoding='utf-8') as f:
            f.write(f'@"{sys.executable}" "{p}" %*\n')
        p += '.cmd'
    return p


def main():
    tmp = tempfile.mkdtemp(prefix='cas-test-')
    os.environ['CLAUDE_CONFIG_DIR'] = os.path.join(tmp, 'claude-config')   # never the real /cdswap-groups
    cas.APP_LOG = os.path.join(tmp, 'main.log')   # never read the real app log
    cas.PROJECTS = os.path.join(tmp, 'no-projects')   # never the real conversations
    app = os.path.join(tmp, 'Claude')
    root, state, cfgp = os.path.join(app, 'claude-code-sessions'), os.path.join(tmp, 'state'), os.path.join(app, 'claude_desktop_config.json')
    t0 = 1_700_000_000
    S = {x: f'local_{uid(x)}' for x in ('11111111', '22222222', '33333333', '44444444', '55555555')}
    J = {x: s + '.json' for x, s in S.items()}

    # ── first sync (CJK titles on purpose: non-ASCII bytes must survive copying) ──
    session(root, A, '11111111', t0, title='只在A', lastActivityAt=100)                       # only in A → copied
    session(root, A, '22222222', t0 + 50, title='舊', lastActivityAt=100, remoteMcpServersConfig=['A-conn'])
    session(root, B, '22222222', t0 + 10, title='新', lastActivityAt=200, remoteMcpServersConfig=['B-conn'])
    put(root, B, f'deleted_{uid("33333333")}', '500')                                          # B deleted it
    session(root, A, '33333333', t0, title='該刪', lastActivityAt=300)
    session(root, C, '33333333', t0, title='該刪', lastActivityAt=300)
    put(root, C, f'deleted_{uid("44444444")}', '500')                                          # deleted, then resumed = conflict
    session(root, A, '44444444', t0, title='刪了又聊', lastActivityAt=900)
    session(root, B, '55555555', t0, title='封存', lastActivityAt=100, isArchived=True)
    put(root, B, 'archived-sessions.idx', {'v': 1, 'archived': [S['55555555']]})
    put(root, A, 'scheduled-tasks.json', {'scheduledTasks': [
        {'id': 't1', 'cronExpression': '0 4 * * 1', 'model': 'm-new', 'lastRunAt': '2026-10-01T00:00:00.000Z'},
        {'id': 't2', 'model': 'x', 'lastRunAt': None}], 'recordedSkips': {}}, mtime=t0 + 100)
    put(root, B, 'scheduled-tasks.json', {'scheduledTasks': [
        {'id': 't1', 'cronExpression': '0 4 * * 1', 'model': 'm-old', 'lastRunAt': '2026-10-05T00:00:00.000Z'}], 'recordedSkips': {}}, mtime=t0)
    put(root, D, 'scheduled-tasks.json', {'scheduledTasks': []}, mtime=t0)                       # D has no sessions → skipped
    builtin = [{'id': i, 'kind': i, 'order': n, 'collapsed': False} for n, i in enumerate(('pinned', 'routines'))]
    sessions_sec = {'id': 'sessions', 'kind': 'sessions', 'order': 2, 'collapsed': False}
    g1 = {'id': 'cg-1', 'kind': 'manual', 'name': 'G1', 'order': 2, 'collapsed': False}
    cfg = {'mcpServers': {'x': {'env': {'KEY': 'not-a-real-secret'}}}, 'preferences': {'other': 1, 'epitaxyPrefs': {
        'dframe-group-scopes': {sk(A): {'groups': [{'id': 'cg-1', 'name': 'G1'}], 'assignments': {'code:' + S['11111111']: 'cg-1'},
                                         'order': {'cg-1': ['code:' + S['11111111']]}}},
        'dframe-code-sections': {sk(A): {'sections': builtin + [g1, dict(sessions_sec, order=3)], 'migratedFrom': 1},
                                 sk(B): {'sections': builtin + [sessions_sec], 'migratedFrom': 1},
                                 sk(C): {'sections': builtin + [sessions_sec], 'migratedFrom': 1}}}}}
    with open(cfgp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    opsp = os.path.join(app, 'cowork-enabled-cli-ops.json')

    ck = os.path.join(app, cas.LOGIN_FILES[1])   # Cookies (under Network\ on Windows)

    def login_as(x, tag):   # simulate the app signed in to x: ownerAccountId + config.json login cache + Cookies + IndexedDB
        with open(opsp, 'w', encoding='utf-8') as f:
            json.dump({'ownerAccountId': uid(x)}, f)
        cp = os.path.join(app, 'config.json')
        c = json.load(open(cp, encoding='utf-8')) if os.path.exists(cp) else {'locale': 'zh-TW', 'userThemeMode': 'dark'}
        c.update({'oauth:tokenCache': f'tc-{tag}', 'oauth:tokenCacheV2': f'tc2-{tag}', 'lastKnownAccountUuid': uid(x)})
        with open(cp, 'w', encoding='utf-8') as f:
            json.dump(c, f, indent='\t')
        os.makedirs(os.path.dirname(ck), exist_ok=True)
        with open(ck, 'w', encoding='utf-8') as f:
            f.write(f'cookie-{tag}')
        os.makedirs(os.path.join(app, 'IndexedDB', 'db'), exist_ok=True)
        with open(os.path.join(app, 'IndexedDB', 'db', 'x'), 'w', encoding='utf-8') as f:
            f.write(f'idb-{tag}')

    def login_state():
        c = json.load(open(os.path.join(app, 'config.json'), encoding='utf-8'))
        return (json.load(open(opsp, encoding='utf-8'))['ownerAccountId'], c['oauth:tokenCacheV2'], open(ck, encoding='utf-8').read(),
                open(os.path.join(app, 'IndexedDB', 'db', 'x'), encoding='utf-8').read(), c['locale'])

    login_as(A, 'A')
    cfg_before = open(cfgp, encoding='utf-8').read()
    assert run(root, state)[0] == 0
    with open(path(root, A, J['11111111']), 'rb') as fa, open(path(root, C, J['11111111']), 'rb') as fc:
        assert fa.read() == fc.read(), 'a new copy must be byte-identical to the original'
    assert get(root, A, J['22222222'])['title'] == '新' and get(root, A, J['22222222'])['remoteMcpServersConfig'] == ['A-conn'], 'progress from the newest copy, keep this account\'s connectors'
    assert get(root, C, J['22222222'])['remoteMcpServersConfig'] == ['B-conn']
    assert get(root, A, J['33333333']) is None and get(root, C, J['33333333']) is None, 'deletions must reach every account'
    assert get(root, A, f'deleted_{uid("33333333")}') == '500'
    assert get(root, A, J['44444444'])['title'] == '刪了又聊' and get(root, B, J['44444444']) is None, 'a conflict is neither touched nor spread'
    for x in (A, B, C):
        assert get(root, x, 'archived-sessions.idx')['archived'] == [S['55555555']], f'{x} archive list'
        t = tasks(root, x)
        assert set(t) == {'t1', 't2'} and t['t1']['model'] == 'm-new' and t['t1']['lastRunAt'] == '2026-10-05T00:00:00.000Z', f'{x} routine'
    assert get(root, D, 'scheduled-tasks.json') == {'scheduledTasks': []}, 'an account without sessions is not written'
    assert open(cfgp, encoding='utf-8').read() == cfg_before, 'the sidebar config file is the app\'s copy: cdswap never writes it'
    tpl = cas.load_state(state)['groups']
    assert tpl['from'] == uid(A) and tpl['groups'] == [{'name': 'G1', 'sessions': [S['11111111']]}], f'record the current account A\'s groups as the template: {tpl}'

    p = cas.plan(root, cas.load_state(state))
    assert not p['writes'] and not p['removes'], f'a second run must change nothing: {[w[0] for w in p["writes"]][:3]} {p["removes"][:3]}'

    # ── three-way merge: changes to different things in different accounts are all kept ──
    now = time.time()
    session(root, A, '22222222', now, title='新', lastActivityAt=300, completedTurns=9, remoteMcpServersConfig=['A-conn'])  # A keeps chatting
    s2b = get(root, B, J['22222222'])
    s2b['isArchived'] = True                                                                       # B archives it (activity unchanged, but modified later)
    session(root, B, '22222222', now + 20, **{k: v for k, v in s2b.items() if k not in ('sessionId', 'cliSessionId')})
    tb = get(root, B, 'scheduled-tasks.json')
    tb['scheduledTasks'][0]['cronExpression'] = '0 9 * * *'                                       # B changes the cron
    put(root, B, 'scheduled-tasks.json', tb, mtime=now + 1)
    ta = get(root, A, 'scheduled-tasks.json')
    ta['scheduledTasks'][0]['lastRunAt'] = '2026-10-10T00:00:00.000Z'                             # A only ran it once (table is newer)
    put(root, A, 'scheduled-tasks.json', ta, mtime=now + 30)
    session(root, D, '66666666', now, title='D 的第一個', lastActivityAt=50)                        # D joins; its routine table is empty
    put(root, D, 'scheduled-tasks.json', {'scheduledTasks': []}, mtime=now + 60)

    assert run(root, state)[0] == 0
    for x in (A, B, C, D):
        s2 = get(root, x, J['22222222'])
        assert s2['lastActivityAt'] == 300 and s2['isArchived'] is True, f'{x}: progress from A, archive from B'
        t = tasks(root, x)
        assert set(t) == {'t1', 't2'}, f'{x}: the newly added D must not make routines look deleted'
        assert t['t1']['cronExpression'] == '0 9 * * *' and t['t1']['lastRunAt'] == '2026-10-10T00:00:00.000Z' and t['t1']['model'] == 'm-new', f'{x}: B\'s cron + A\'s run time'
        assert get(root, x, f'local_{uid("66666666")}.json')['title'] == 'D 的第一個'
    for x in (A, B, C):
        assert S['22222222'] in get(root, x, 'archived-sessions.idx')['archived'], f'{x} archive list must be updated too'
    assert cas.load_state(state)['homes'][uid(D)] == org(D)

    # ── whole routine table emptied (app reset): must not spread as a deletion ──
    put(root, B, 'scheduled-tasks.json', {'scheduledTasks': [], 'recordedSkips': {}}, mtime=time.time() + 50)
    rc, out = run(root, state)
    assert rc == 0 and 'treating it as an app reset' in out, out
    for x in (A, B, C):
        assert set(tasks(root, x)) == {'t1', 't2'}, f'{x}: routines must not all be deleted because B\'s table was emptied'

    # ── group template for another account: drop sessions archived there; keep the old template when the current account has no groups ──
    login_as(B, 'B0')
    rc, out = run(root, state, 'groups', '--json')
    g = json.loads(out)
    assert rc == 0 and g['source'] == uid(A) and g['account'] == uid(B) and g['groups'] == [{'name': 'G1', 'sessions': [S['11111111']]}], g
    one = get(root, B, S['11111111'] + '.json')
    put(root, B, S['11111111'] + '.json', {**one, 'forkedFromSessionId': S['22222222']})
    assert json.loads(run(root, state, 'groups', '--json')[1])['groups'][0]['sessions'] == [], 'a nested fork follows its parent'
    put(root, B, S['11111111'] + '.json', {**one, 'forkedFromSessionId': S['22222222'], 'lineageDetached': True})
    assert json.loads(run(root, state, 'groups', '--json')[1])['groups'][0]['sessions'] == [S['11111111']], 'a fork moved to the top level keeps its own group'
    put(root, B, S['11111111'] + '.json', one)
    s1b = get(root, B, J['11111111'])
    session(root, B, '11111111', time.time(), **dict({k: v for k, v in s1b.items() if k not in ('sessionId', 'cliSessionId')}, isArchived=True))
    assert json.loads(run(root, state, 'groups', '--json')[1])['groups'][0]['sessions'] == [], 'archived sessions are not applied'
    session(root, B, '11111111', time.time(), **{k: v for k, v in s1b.items() if k not in ('sessionId', 'cliSessionId')})
    assert run(root, state)[0] == 0 and cas.load_state(state)['groups']['from'] == uid(A), 'B has no groups: the template stays A\'s'

    # ── switching the app account: save the current login, restore the target's; with no snapshot only save, don't restore ──
    login_as(A, 'A')
    assert run(root, state, 'add')[0] == 0 and cas.has_login(state, uid(A)), 'add: save the current login (like cswap add)'
    rc, out = run(root, state, 'switch', uid(B)[:8])
    c = json.load(open(os.path.join(app, 'config.json'), encoding='utf-8'))
    assert rc == 0 and 'sign-in screen' in out and 'oauth:tokenCacheV2' not in c and c['locale'] == 'zh-TW', out   # no snapshot: sign out, stop at the sign-in screen
    assert not os.path.exists(ck) and not os.path.exists(os.path.join(app, 'IndexedDB')), 'signing out must clear the web login'
    assert cas.has_login(state, uid(A)) and not cas.has_login(state, uid(B))
    login_as(B, 'B')                                                                               # the user signs in to B manually in the app
    with open(os.path.join(app, 'config.json'), encoding='utf-8') as f:
        c = json.load(f)
    c['locale'] = 'en-US'                                                                          # settings other than the login must not be swapped
    with open(os.path.join(app, 'config.json'), 'w', encoding='utf-8') as f:
        json.dump(c, f, indent='\t')
    rc, out = run(root, state, 'switch', uid(A)[:8])
    assert rc == 0 and login_state() == (uid(A), 'tc2-A', 'cookie-A', 'idb-A', 'en-US'), (out, login_state())
    rc, out = run(root, state, 'switch', uid(B)[:8])
    assert rc == 0 and login_state() == (uid(B), 'tc2-B', 'cookie-B', 'idb-B', 'en-US'), (out, login_state())
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0, 'already the target account: do nothing'

    # ── a swap that fails halfway (Windows review, 2026-12-23: another program held the cookie file) never spoils a saved login ──
    def saved_logins():
        return {os.path.join(d, f): open(os.path.join(d, f), encoding='utf-8').read() for d, _, fs in os.walk(os.path.join(state, 'logins')) for f in fs}

    def quiet(*a):
        err = io.StringIO()
        with redirect_stderr(err):
            return run(root, state, *a)[0], err.getvalue()
    full, on_b, real_replace = saved_logins(), login_state(), cas.replace

    def held(times):   # the cookie file can't be replaced that many times
        def f(src, dst):
            if dst == ck and times:
                times.pop()
                raise PermissionError(13, 'held by another program')
            return real_replace(src, dst)
        return f
    def swaps(what, want):   # one failure: back on the login just saved; two: signed out, app stays closed, every saved login still good
        try:
            cas.replace = held([1])
            rc, err = quiet(*what)
            assert rc == 3 and 'still on' in err and login_state() == want and saved_logins() == full, err
            cas.replace = held([1, 1])
            rc, err = quiet(*what)
            assert rc == 3 and 'stays closed' in err and cas.signed_out(app) and saved_logins() == full, err
            assert cas.current_account(root) == want[0], 'half a login never names the new account: its old groups would become the template'
        finally:
            cas.replace = real_replace
    swaps(('switch', uid(A)[:8]), on_b)
    rc, out = run(root, state, 'switch', uid(A)[:8])
    on_a = (uid(A), 'tc2-A', 'cookie-A', 'idb-A', 'en-US')
    assert rc == 0 and 'nothing to save' in out and login_state() == on_a and saved_logins() == full, 'then either login still works'
    conf = os.path.join(app, 'config.json')

    def stuck(times, target=conf):   # replacing this file fails that many times; everything else works
        def f(src, dst):
            if dst == target and times:
                times.pop()
                raise PermissionError(13, 'held by another program')
            return real_replace(src, dst)
        return f
    try:
        cas.replace = stuck([1, 1])
        rc, err = quiet('switch', uid(B)[:8])
        assert rc == 3 and 'still on' in err and login_state() == on_a, 'config.json itself is held: nothing changed, so it is not signed out: ' + err
        cas.replace = stuck([1], cas.login_dir(state, uid(A)))
        rc, err = quiet('add')
        assert rc == 3 and saved_logins() == full and login_state() == on_a, 'the new snapshot cannot be put in place: the old one stays: ' + err
    finally:
        cas.replace = real_replace
    # killed between the two renames that put a new snapshot in place: the previous one is used again
    for x, cmd in ((A, ('add',)), (B, ('switch', uid(B)[:8]))):
        d = cas.login_dir(state, uid(x))
        os.rename(d, d + '.old')
        if x == A:
            try:
                cas.replace = stuck([1], d + '.old')   # the save fails as well
                assert quiet(*cmd)[0] == 3 and saved_logins() == full
            finally:
                cas.replace = real_replace
        else:
            assert run(root, state, *cmd)[0] == 0 and login_state() == on_b and saved_logins() == full
    assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and login_state() == on_a
    # cut off in the middle: the old account stays the current one, so its groups (not the target's old ones) are the template on the next try

    def cut(src, dst):
        if dst == ck:
            raise KeyboardInterrupt
        return real_replace(src, dst)
    cas.replace = cut
    try:
        quiet('switch', uid(B)[:8])
        raise AssertionError('should have been interrupted')
    except KeyboardInterrupt:
        pass
    finally:
        cas.replace = real_replace
    assert cas.current_account(root) == uid(A) and cas.signed_out(app) and saved_logins() == full
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b and saved_logins() == full
    assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and login_state() == on_a
    # add --new signs out the same way
    real_logout = cas.logout_app

    def half(app_dir):
        c = {k: v for k, v in json.load(open(conf, encoding='utf-8')).items() if k not in cas.LOGIN_KEYS}
        with open(conf, 'w', encoding='utf-8') as f:
            json.dump(c, f, indent='\t')
        raise PermissionError(13, 'held by another program')
    cas.logout_app = half
    try:
        rc, err = quiet('add', '--new')
        assert rc == 3 and 'still on' in err and 'No files were written' not in err and login_state() == on_a and saved_logins() == full, err
        # Ctrl-C in the middle of a swap: the app is not reopened on half a login
        opened, real = [], (cas.DEFAULT_ROOT, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs, os.environ.pop('CLAUDECODE', None))
        cas.DEFAULT_ROOT, cas.app_elsewhere, cas.win_app_procs = root, lambda: False, lambda: []
        cas.open_app = lambda: opened.append(1)

        def interrupted(app_dir):
            try:
                half(app_dir)
            except PermissionError:
                raise KeyboardInterrupt from None
        try:
            for cmd, fn, fails, reopened in ((('add', '--new'), half, [], [1]), (('add', '--new'), half, [1], []), (('add', '--new'), interrupted, [], []),
                                             (('switch', uid(B)[:8]), None, [1], [1]), (('switch', uid(B)[:8]), None, [1, 1], [])):
                cas.logout_app, cas.replace, running = fn, held(fails), [1]
                cas.app_running = lambda: bool(running)
                cas.do_quit = lambda: not running.clear()
                opened.clear()
                try:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        cas.main([*cmd, '-y', '--root', root, '--state', state])
                except KeyboardInterrupt:
                    pass
                cas.replace = real_replace
                assert opened == reopened and saved_logins() == full, (cmd, fn, opened)
                assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and login_state() == on_a
        finally:
            cas.DEFAULT_ROOT, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs = real[:6]
            if real[6] is not None:
                os.environ['CLAUDECODE'] = real[6]
    finally:
        cas.logout_app = real_logout
    assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and login_state() == on_a and saved_logins() == full
    # ── no login cache in config.json: signed out (e.g. a saved login the app no longer accepts), or signed in a moment ago? the session cookie tells ──

    def edit_config(**kw):
        c = {k: v for k, v in json.load(open(conf, encoding='utf-8')).items() if not k.startswith('oauth:')}
        with open(conf, 'w', encoding='utf-8') as f:
            json.dump({**c, **kw}, f, indent='\t')

    def cookies(*names):
        os.remove(ck)
        db = sqlite3.connect(ck)
        db.execute('CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT)')
        db.executemany("INSERT INTO cookies VALUES ('.claude.ai', ?, '')", [(n,) for n in names])
        db.commit()
        db.close()

    def everything():
        return {os.path.join(d, f): open(os.path.join(d, f), 'rb').read() for d, _, fs in os.walk(app) for f in fs}
    for x, want in ((A, on_a), (B, on_b)):   # back to the same account, then on to another one
        edit_config()
        cookies('lastActiveOrg')
        assert run(root, state, 'switch', uid(x)[:8])[0] == 0 and login_state() == want and saved_logins() == full, f'signed out: {x}'
    for names in (('sessionKey',), ('sessionKeyV2',), ('sessionKeyV3',), None):   # signed in, tokens still to come; None = the cookie file can't be read
        edit_config()
        if names:
            cookies(*names)
        else:
            with open(ck, 'w', encoding='utf-8') as f:
                f.write('not a database')
        before = everything()
        for cmd in (('switch', uid(A)[:8]), ('add', '--new'), ('add',)):
            rc, err = quiet(*cmd)
            assert rc == 3 and 'no Claude Code login yet' in err and 'sign out inside the app' in err and everything() == before and saved_logins() == full, (names, cmd, err)
        rc, out = run(root, state, 'switch', uid(B)[:8])
        assert rc == 0 and 'nothing to switch' in out and everything() == before, (names, out)
    edit_config(**{'oauth:tokenCacheV3': 'x'})
    before = everything()
    assert quiet('switch', uid(A)[:8])[0] == 2 and everything() == before, 'a new name for the login cache is an unknown format, not "signed out"'
    login_as(B, 'B')
    edit_config(**{'oauth:tokenCache': 'tc-B', 'oauth:tokenCacheV2': 'tc2-B'})
    # ── low-severity findings of the Windows retest (2026-12-23) ──
    idb, last = os.path.join(app, 'IndexedDB'), cas.LOGIN_FILES[1]
    assert login_state() == on_b

    def leftovers():
        return [x for t in (app, state) for x in (os.path.join(d, n) for d, ds, fs in os.walk(t) for n in ds + fs) if cas.TMP in x or '.partial' in x]

    def web_held(times, end=0):   # the web cache folder can't be moved away (end=0) or into place (end=1) that many times
        def f(*move):
            if move[end] == idb and times:
                times.pop()
                raise PermissionError(13, 'held by another program')
            return real_replace(*move)
        return f
    # the web cache is held: the same way back as for the cookie file, and add --new doesn't claim success
    for cmd in (('switch', uid(A)[:8]), ('add', '--new')):
        try:
            cas.replace = web_held([1])
            rc, err = quiet(*cmd)
            assert rc == 3 and 'still on' in err and login_state() == on_b and saved_logins() == full and not leftovers(), (cmd, rc, err)
            cas.replace = web_held([1, 1])
            rc, err = quiet(*cmd)
            assert rc == 3 and 'stays closed' in err and cas.signed_out(app) and saved_logins() == full and not leftovers(), (cmd, rc, err)
        finally:
            cas.replace = real_replace
        assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b
    try:
        cas.replace = web_held([1], end=1)
        cas.restore_login(app, state, uid(A))
        raise AssertionError('must fail when the new web cache cannot be moved into place')
    except OSError:
        assert open(os.path.join(idb, 'db', 'x'), encoding='utf-8').read() == 'idb-B' and not leftovers(), 'the old web cache is put back'
    finally:
        cas.replace = real_replace
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b
    # power loss: every file of a login is on the disk before it is moved into place
    real_fsync, synced, moved = os.fsync, {}, []

    def fsync(fd):
        real_fsync(fd)
        synced[os.fstat(fd).st_ino] = os.fstat(fd).st_size

    def checked(src, dst):
        if dst != idb + cas.TMP + 'old' and not dst.endswith('.old'):   # not the old ones on their way out
            for x in [src] if os.path.isfile(src) else [os.path.join(d, n) for d, _, fs in os.walk(src) for n in fs]:
                assert synced.get(os.stat(x).st_ino) == os.path.getsize(x), f'{x} is moved into place before it is on the disk'
                moved.append(os.path.basename(x).split(cas.TMP)[0])
        return real_replace(src, dst)
    try:
        os.fsync, cas.replace = fsync, checked
        assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and login_state() == on_a
    finally:
        os.fsync, cas.replace = real_fsync, real_replace
    assert moved.count('Cookies') == moved.count('x') == 2, f'once into the snapshot, once into the app: {moved}'
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b
    # a saved login that a power loss damaged is not used: nothing happens, and the message says how to repair it
    good = {f: open(os.path.join(cas.login_dir(state, uid(A)), f), 'rb').read() for f in (last, cas.LOGIN_FILES[0], 'config-keys.json')}
    for name, data in [(f, d) for f in good for d in (b'', bytes(4096))] + [(cas.LOGIN_FILES[0], on_b[0].join(('{"ownerAccountId": "', '"}')).encode()), (last, b'')]:
        for f, content in good.items():
            with open(os.path.join(cas.login_dir(state, uid(A)), f), 'wb') as h:
                h.write(data if f == name else content)
        before = {**snap(app), **snap(state)}
        rc, err = quiet('switch', uid(A)[:8])
        assert rc == 2 and 'is damaged' in err and 'cdswap add --new' in err and 'No files were written' in err and 'may have been updated' not in err, (rc, err)
        assert {**snap(app), **snap(state)} == before and login_state() == on_b
        real_confirm, cas.confirm = cas.confirm, lambda msg: 1 / 0
        try:
            with redirect_stderr(io.StringIO()):
                assert cas.main(['switch', uid(A)[:8], '--root', root, '--state', state, '--no-app']) == 2, 'found before asking, so also before the app is quit'
        finally:
            cas.confirm = real_confirm
        edit_config()   # signed out, and the only way back to this account is a damaged snapshot
        with open(opsp, 'w', encoding='utf-8') as f:
            json.dump({'ownerAccountId': uid(A)}, f)
        cookies()
        before = {**snap(app), **snap(state)}
        assert quiet('switch', uid(A)[:8])[0] == 2 and {**snap(app), **snap(state)} == before, 'found before the sync'
        login_as(B, 'B')
        try:
            cas.restore_login(app, state, uid(A))
            raise AssertionError('a damaged login must not be restored')
        except cas.FormatError:
            assert login_state() == on_b
    cas.ZH = True
    try:
        assert '存好的登入壞了' in quiet('switch', uid(A)[:8])[1]
    finally:
        cas.ZH = False
    assert run(root, state, 'add', '--new')[0] == 0   # do what the message says
    rc, err = quiet('add')
    assert rc == 3 and 'no account is signed in' in err and saved_logins()[os.path.join(cas.login_dir(state, uid(B)), last)] == 'cookie-B', err
    login_as(A, 'A')
    edit_config()   # signed in again, tokens still to come: it is on that account, so don't ask for the repair again
    cookies('sessionKey')
    rc, out = run(root, state, 'switch', uid(A)[:8])
    assert rc == 0 and 'nothing to switch' in out, out
    login_as(A, 'A')
    # the app's own cookie file lost its content: the good snapshot is not replaced with it
    assert run(root, state, 'add')[0] == 0 and saved_logins() == full
    for data in (b'', bytes(4096), None):   # None: it is gone, while the app still has the tokens
        os.remove(ck)
        if data is not None:
            with open(ck, 'wb') as f:
                f.write(data)
        before = snap(app)
        for cmd in (('switch', uid(B)[:8]), ('add',), ('add', '--new')):
            rc, err = quiet(*cmd)
            assert rc == 2 and 'cookie file is missing or has no content' in err and snap(app) == before and saved_logins() == full, (cmd, err)
    login_as(A, 'A')
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b and saved_logins() == full, 'repaired'
    # one of the app's two login records can't be read: name it and stop, no traceback
    for p in (conf, opsp):
        with open(p, 'rb') as f:
            good = f.read()
        for data in (good[:-5], b'', bytes(50), b'[]'):
            with open(p, 'wb') as f:
                f.write(data)
            before = everything()
            for cmd in (('switch', uid(A)[:8]), ('switch', uid(B)[:8]), ('add',), ('add', '--new')):
                rc, err = quiet(*cmd)
                assert rc == 2 and p in err and 'Open the app once' in err and everything() == before and saved_logins() == full, (cmd, data, rc, err)
        with open(p, 'wb') as f:
            f.write(good)
    # "already on" only when both records name that account
    edit_config(lastKnownAccountUuid=uid(A))
    cookies('sessionKey')
    before = everything()
    rc, err = quiet('switch', uid(B)[:8])
    assert rc == 3 and 'no Claude Code login yet' in err and everything() == before, (rc, err)
    login_as(B, 'B')
    assert login_state() == on_b
    # the disk is full at any point: the reason is shown, no temporary file with login data stays, and both logins still work
    for n in range(100):
        left = [None] * n

        def full_at(fd):
            if not left:
                left.append(None)   # only once
                left.extend([None] * 1000)
                raise OSError(28, 'No space left on device')
            left.pop()
            real_fsync(fd)
        try:
            os.fsync = full_at
            rc, err = quiet('switch', uid(A)[:8])
        finally:
            os.fsync = real_fsync
        assert not leftovers() and saved_logins() == full, (n, leftovers())
        if rc == 0:
            break
        assert rc == 3 and 'No space left' in err and login_state() == on_b, (n, rc, err)
    assert n > 8 and login_state() == on_a, f'every write of a switch was tried: {n}'
    # read-only files left by a killed run don't block the next one
    os.makedirs(idb + cas.TMP)
    for x in (os.path.join(app, cas.TMP + 'config.json'), ck + cas.TMP, os.path.join(idb + cas.TMP, 'x')):
        with open(x, 'w', encoding='utf-8') as f:
            f.write('left by a killed run')
        os.chmod(x, 0o444)
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0 and login_state() == on_b and saved_logins() == full and not leftovers()
    # ── a write that fails: say what happened instead of a traceback, and which backup undoes it ──
    session(root, B, '99999999', time.time(), title='w')
    real_atomic = cas.atomic_write

    def full_disk(path, *a):
        if os.path.basename(path).startswith('local_'):
            raise OSError(28, 'No space left on device')
        return real_atomic(path, *a)
    cas.atomic_write = full_disk
    try:
        rc, err = quiet('sync')
        assert rc == 3 and f'cdswap restore {cas.backups(state)[-1]}' in err, err
    finally:
        cas.atomic_write = real_atomic
    assert run(root, state)[0] == 0
    # ── Remote Control: the conversation files are shared, so after a switch their last link must not be another account's ──
    proj, reg = os.path.join(tmp, 'claude-home', 'projects'), os.path.join(tmp, 'claude-home', 'sessions')
    os.makedirs(os.path.join(proj, '-p'))
    os.makedirs(reg)
    cas.PROJECTS = proj

    def link(cli, cid, acct=None, **kw):
        return json.dumps({'type': 'bridge-session', 'sessionId': cli, 'bridgeSessionId': cid, 'lastSequenceNum': 0, **kw,
                           **({'ownerAccountUuid': uid(acct), 'ownerOrganizationUuid': org(acct)} if acct else {})}, separators=(',', ':'))

    def talk(cli, *lines, end='\n'):
        p = os.path.join(proj, '-p', cli + '.jsonl')
        with open(p, 'w', encoding='utf-8', newline='') as f:
            f.write('\n'.join(['{"type":"user","text":"話\\n{\\"type\\":\\"bridge-session\\",x"}', *lines]) + end)
        os.utime(p, (t0, t0))
        return p

    def fake_plan(sess_a, sess_b=(), old=(), owner={}):   # {conversation: its Remote Control IDs or other fields}; old = IDs that were cleared once
        side = lambda s: {f'local_{c}': {'cliSessionId': c, **(v if isinstance(v, dict) else {'bridgeSessionIds': v})} for c, v in dict(s).items()}
        return {'final': {uid(A): side(sess_a), uid(B): side(sess_b)}, 'homes': {uid(A): f'/x/{org(A)}', uid(B): f'/x/{org(B)}'},
                'state': {'old_links': {'local_x': list(old)}}, 'owner': {k: uid(v) for k, v in owner.items()}}

    P = fake_plan({'own': ['session_old', 'session_a'], 'cleared': ['session_a0'], 'round': ['session_r'], 'fork': ['session_f'], 'none': [], 'mine': [],
                   'label': ['session_l', 'session_new'], 'newer': ['session_n1'], 'first': [], 'wrong': [], 'empty': [], 'nolink': [], 'arch': {'isArchived': True}, 'term': [], 'torn': [], 'cut': [], 'gone': []}, {'wrong': ['session_w']})
    talk('own', link('own', 'cse_old', A), link('own', 'cse_a', A, lastSequenceNum=7), link('own', 'cse_b', B))
    talk('cleared', link('cleared', 'cse_b', B))   # the app lists an ID that is in no file
    talk('round', link('round', 'cse_r', A), link('round', ''))   # to B, which has none, and back again
    talk('fork', link('parent', 'cse_f', A), link('fork', 'cse_b', B))
    talk('none', link('none', 'cse_b', B))
    talk('mine', link('mine', 'cse_b', B), link('mine', 'cse_a9', A))
    talk('wrong', link('wrong', 'cse_w', A))   # B's cloud session under A's name
    talk('label', link('label', 'cse_l', B))   # A's cloud session under B's name
    talk('newer', link('newer', 'cse_n1', A), link('newer', 'cse_n2', A))   # the newest one was made in a terminal: the app doesn't list it
    with open(os.path.join(proj, '-p', 'first.jsonl'), 'w', encoding='utf-8', newline='') as f:
        f.write(link('first', 'cse_b', B) + '\n')
    open(os.path.join(proj, '.DS_Store'), 'w').close()
    talk('empty', link('empty', 'cse_b', B), link('empty', ''))
    talk('nolink')
    talk('arch', link('arch', 'cse_b', B))
    talk('term', link('term', 'cse_b', B))
    talk('torn', link('torn', 'cse_b', B), end='')
    talk('cut', link('cut', 'cse_b', B), link('cut', 'cse_b', B)[:50])   # a line cut off by a crash, then more conversation
    talk('other', link('other', 'cse_b', B))   # not in the sidebar
    if not cas.WIN:   # making links needs extra rights on Windows
        os.symlink(os.path.join(tmp, 'no-drive', 'gone.jsonl'), os.path.join(proj, '-p', 'gone.jsonl'))
    dead = subprocess.Popen([sys.executable, '-c', ''])
    dead.wait()
    for n, d in {'1': {'sessionId': 'term', 'entrypoint': 'cli', 'pid': os.getpid()}, '2': {'sessionId': 'none', 'entrypoint': 'claude-desktop', 'pid': dead.pid},
                 '3': []}.items():
        with open(os.path.join(reg, n + '.json'), 'w', encoding='utf-8') as f:
            json.dump(d, f)

    def files():
        return {n[:-6]: open(os.path.join(proj, '-p', n), 'rb').read() for n in os.listdir(os.path.join(proj, '-p')) if n != 'gone.jsonl'}

    before = files()
    assert cas.plan_links(proj + os.sep, P, uid(A)) == cas.plan_links(proj, P, uid(A)), 'a trailing slash changes nothing'
    done = cas.add_links(cas.plan_links(proj, P, uid(A)))
    after = files()
    assert all(after[k].startswith(v) for k, v in before.items()), 'append only: what was there stays'
    added = {k: after[k][len(v):].decode() for k, v in before.items() if after[k] != v}
    assert added == {'own': link('own', 'cse_a', A, lastSequenceNum=7) + '\n', 'round': link('round', 'cse_r', A) + '\n', 'torn': '\n' + link('torn', '') + '\n',
                     'label': link('label', 'cse_l', A) + '\n', **{k: link(k, '') + '\n' for k in ('cleared', 'fork', 'none', 'wrong', 'cut', 'first')}}, added
    assert done == len(added)
    assert os.stat(os.path.join(proj, '-p', 'own.jsonl')).st_mtime == t0, 'the time stays, so claude --resume keeps its order'
    assert cas.plan_links(proj, P, uid(A)) == [], 'nothing left to change'
    assert cas.open_conversations.__defaults__[0] >= 10, 'long enough for the app to end its processes'
    with open(os.path.join(reg, '2.json'), 'w', encoding='utf-8') as f:   # an app process that hasn't ended yet
        json.dump({'sessionId': 'none', 'entrypoint': 'claude-desktop', 'pid': os.getpid()}, f)
    t1 = time.time()
    assert cas.open_conversations(proj, wait=1) == {'term', 'none'} and time.time() - t1 >= 1, 'waits for it, then leaves its conversation alone'
    os.remove(os.path.join(reg, '2.json'))
    peer = subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE)
    assert cas.alive(peer.pid) and cas.alive(peer.pid) and peer.poll() is None, 'asking must not end the process'
    assert cas.alive(peer.pid, '1') == (not cas.WIN), 'Windows: another start time means the process ID was reused'
    peer.communicate(b'\n')
    assert not cas.alive(peer.pid)
    far = talk('none', link('none', 'cse_b', B), '{"x":"' + 'y' * 3000 + '"}')
    saved_tail, cas.LINK_TAIL = cas.LINK_TAIL, 2000
    assert saved_tail >= 4 << 20 and cas.plan_links(proj, P, uid(A)) == [], 'only the end of the file is read'
    cas.LINK_TAIL = 4000
    assert [x for x, _ in cas.plan_links(proj, P, uid(A))] == [far]
    cas.LINK_TAIL = saved_tail
    G = fake_plan({'back': ['session_a']}, old=['session_a'])
    back = talk('back', link('back', 'cse_a', A), link('back', 'cse_b', B))
    assert cas.plan_links(proj, G, uid(A)) == [(back, link('back', '').encode())], 'an ID that every account listed once, and nothing shows whose it is: start a new one'
    assert [x for _, x in cas.plan_links(proj, fake_plan({'back': ['session_a']}), uid(A))] == [link('back', 'cse_a', A).encode()], "the app's own link is repeated"
    talk('back', link('back', 'cse_a', A))
    assert cas.plan_links(proj, G, uid(A)) == [(back, link('back', '').encode())], 'also when the last one to use it was this account'
    talk('back', link('back', 'cse_a', B))
    assert cas.plan_links(proj, fake_plan({'back': ['session_a']}, {'back': []}, old=['session_a']), uid(B)) == [(back, link('back', '').encode())], "A's link under B's name"
    talk('back', link('back', 'cse_01BBBB9', A))   # B's by its start, in nobody's list, and labelled as A's
    for own, old, want in (({'01BBBB': B}, [], 1), ({'01BBBB': A}, [], 0), ({'01AAAA': A}, [], 0), ({}, ['session_01BBBB9'], 1)):
        assert len(cas.plan_links(proj, fake_plan({'back': []}, old=old, owner=own), uid(A))) == want, (own, old)
    # an ID that plan() gave back is used again in its own session, so that the cloud session and its name stay
    talk('back', link('back', 'cse_01AAAA1', A), link('back', 'cse_01AAAA2', B, lastSequenceNum=9), link('back', 'cse_01BBBB9', B))
    was = ['session_01AAAA1', 'session_01AAAA2']
    G = fake_plan({'back': was, 'two': []}, {'back': ['session_01BBBB9']}, old=was, owner={'01AAAA': A, '01BBBB': B})
    assert cas.plan_links(proj, G, uid(A)) == [(back, link('back', 'cse_01AAAA2', A, lastSequenceNum=9).encode())]
    assert cas.plan_links(proj, fake_plan({'back': was}, old=was, owner={'01AAAA': B}), uid(A)) == [(back, link('back', '').encode())], "another account's"
    assert cas.plan_links(proj, fake_plan({'back': []}, old=was, owner={'01AAAA': A}), uid(A)) == [(back, link('back', '').encode())], 'not given back to this session'
    assert cas.plan_links(proj, fake_plan({'back': was, 'two': was}, old=was, owner={'01AAAA': A}), uid(A)) == [(back, link('back', '').encode())], 'two sessions list it'
    talk('back', link('back', 'cse_01AAAA2', A))
    assert cas.plan_links(proj, G, uid(A)) == [], 'it is still the last one'
    # after /clear a session goes on in a new file; this account's line is still in an older one
    talk('back', link('back', 'cse_b', B), link('back', ''))
    talk('old1', link('old1', 'cse_a1', A, lastSequenceNum=3), link('old1', 'cse_a2', A, lastSequenceNum=4))
    talk('old2', link('old2', 'cse_a2', A, lastSequenceNum=5), link('old2', 'cse_a3', A, lastSequenceNum=6), link('old2', 'cse_b', B), link('old2', ''))
    talk('old3', link('old3', 'cse_b', B), link('parent', 'cse_a4', A))   # only B used it; a fork's file starts with its parent's lines
    talk('old4', link('old4', 'cse_a2', A, lastSequenceNum=2), link('old4', 'cse_a2', A, lastSequenceNum='9'), '{"type":"bridge-session","sessionId":"old4"}', '{"type":"bridge-session","sessionId":"old4","bridgeSessionId":null}')
    talk('odd', '{"type":"bridge-session","sessionId":"odd","id":1}')
    ids = lambda *n: [f'session_a{i}' for i in n]
    every = lambda prior, own, other={}, old=(), owner={}, **kw: {os.path.basename(f)[:-6]: json.loads(x) for f, x in cas.plan_links(proj, fake_plan(
        {'back': {'bridgeSessionIds': own, 'priorCliSessionIds': prior, **kw}, **other}, old=old, owner=owner), uid(A))}
    go = lambda *a, **kw: [x for f, x in every(*a, **kw).items() if f == 'back']
    for want, got in ((('cse_a3', 6), go(['old1', 'old2', 'old3'], ids(1, 2, 3))), (('cse_a1', 3), go(['no-file', 'old1', 'old2'], ids(1))),
                      (('cse_a2', 5), go(['old1', 'old2'], ids(1, 2))), (('cse_a2', 5), go(['old2', 'old1', 'old4'], ids(1, 2))),   # in several: how far it was read
                      (('cse_a1', 3), go(['old1', 'old2'], ids(1), {'old2': []})),   # another session uses a file that doesn't have it
                      (('cse_a2', 5), go(['old1', 'old2'], ids(3, 2), **{cas.SPAWN: {'ccrSessionId': 'cse_a2'}})),   # gets the phone's messages
                      (('cse_a2', 2), go(['old4', 'odd'], ids(2))),   # lines in an unknown format in an older file are skipped
                      (('cse_a2', 5), go(['old2', None, 7, {}], ids(2))),
                      (('cse_a2', 5), go(['old2'], ids(2), {'x1': {'cliSessionId': 'back', 'isArchived': True}, 'x2': {'cliSessionId': 'back'}})),   # one conversation, three sessions
                      (('cse_a3', 6), go(['old2'], ids(2, 3), old=ids(2, 3), owner={'a2': A, 'a3': A}))):
        assert got == [json.loads(link('back', want[0], A, lastSequenceNum=want[1]))], (want, got)
    for got in (go(['old1', 'old2', 'old3'], ids(1, 2, 3, 4)),   # the newest one is in no file: an older one would be another cloud session
                go(['old2'], ids(3), {'two': {cas.SPAWN: {'ccrSessionId': 'cse_a3'}}}),   # another session gets the phone's messages from it
                go(['old2'], ids(3), {'two': ids(3)}), go(['old2'], ids(3), old=ids(3)), go(['old3'], ids(1)), go([], ids(1)), go(None, ids(1)), go(['old1'], []),
                go('old1', ids(1)), go(5, ids(1)), go({'old1': 1}, ids(1))):
        assert got == [], got   # the file ends with an empty line already
    assert {k: (r['bridgeSessionId'], r['lastSequenceNum']) for k, r in every(['old1', 'old2'], ids(2), {'old2': []}).items()} == {'old2': ('cse_a2', 5)}, 'never one cloud session for two'
    with open(os.path.join(reg, '4.json'), 'w', encoding='utf-8') as f:   # the older conversation is open in a terminal
        json.dump({'sessionId': 'old2', 'entrypoint': 'cli', 'pid': os.getpid()}, f)
    assert go(['old2'], ids(2)) == [] and go(['old1', 'old2'], ids(1)) != []
    os.remove(os.path.join(reg, '4.json'))
    for odd in ({'x': 'session_z'}, 'session_z', 'z'):   # a field in an unknown format: the other sessions still get their line
        assert go(['old2'], ids(2), {'none': {'bridgeSessionIds': odd, 'isArchived': True, cas.SPAWN: {'ccrSessionId': 'cse_q'}}}) != [], odd
    listed, ls0 = [], cas.ls
    cas.ls = lambda d: listed.append(d) or ls0(d)
    try:
        assert go(['no1', 'no2', 'no3', 'old2'], ids(2), {'old1': {'bridgeSessionIds': ids(1), 'priorCliSessionIds': ['no4', 'no5']}}) and listed.count(proj) <= 2, listed
    finally:
        cas.ls = ls0
    talk('old2', link('old2', 'cse_a3', A, lastSequenceNum=6), '{"x":"' + 'y' * 3000 + '"}', link('old2', 'cse_b', B))
    cas.LINK_TAIL = 2000
    try:
        assert [r['bridgeSessionId'] for r in go(['old2'], ids(3))] == ['cse_a3'], 'far from the end of the older file'
    finally:
        cas.LINK_TAIL = saved_tail
    talk('back', link('back', 'cse_a1', A), link('back', 'cse_b', B))
    assert go(['old2'], ids(1, 3))[0]['bridgeSessionId'] == 'cse_a1', 'its own file comes first'
    assert [r['lastSequenceNum'] for r in go(['old1'], ids(1))] == [3], 'after going back to an earlier conversation: how far a later one had read'
    talk('back')
    assert go(['old2'], ids(3)) == [], 'a new conversation that never used Remote Control'
    talk('back', link('back', 'cse_a', A), link('back', 'cse_b', B))
    assert cas.plan_links(proj, fake_plan({'back': ['session_a'], 'two': ['session_a']}), uid(A)) == [(back, link('back', 'cse_a', A).encode())], 'one that was never cleared counts wherever it is listed'
    # other accounts wrote more than one block since: look further back, whatever falls on the border of two blocks
    wide = '{"x":"' + 'y' * 1500 + '"}'
    N = fake_plan({'back': ['session_a1', 'session_a2'], 'none': []}, {'back': ['session_b']})
    for size in (*range(40, 420, 7), 1000, 1700, 5000):
        cas.LINK_TAIL = size
        try:
            for lines, want in (((link('back', 'cse_a1', A), link('back', 'cse_a2', A, lastSequenceNum=5), wide, link('back', 'cse_b', B)), link('back', 'cse_a2', A, lastSequenceNum=5)),
                                ((link('back', 'cse_a2', A), '{"type":"user"}', link('back', 'cse_b', B), wide, wide), link('back', 'cse_a2', A)),
                                ((link('back', 'cse_b', B), wide, link('back', 'cse_a2', A), wide), None),
                                ((link('parent', 'cse_a2', A), link('back', 'cse_b', B), wide), link('back', '')),
                                (('{"type":"bridge-session","sessionId":"back"}', link('back', 'cse_a2', A), wide * 5, link('back', 'cse_b', B)), link('back', 'cse_a2', A))):
                talk('back', *lines)
                assert [x for f, x in cas.plan_links(proj, N, uid(A)) if f == back] == ([want.encode()] if want else []), (size, want)
            talk('back', '{"type":"bridge-session","sessionId":"back"}', wide * 5, link('back', 'cse_b', B))   # an odd line of an old version, far from the end
            assert [x for f, x in cas.plan_links(proj, N, uid(A)) if f == back] == [link('back', '').encode()], size
        finally:
            cas.LINK_TAIL = saved_tail
    for more in (-1, 0, 1):   # a line that starts right where the last block does is read too, also when nothing is looked for
        line = link('back', 'cse_b', B)
        talk('back', 'z' * 99, line, 'z' * (2000 + more - len(line) - 2))
        cas.LINK_TAIL = 2000
        try:
            assert len(cas.plan_links(proj, fake_plan({'back': []}), uid(A))) == (more < 1), more
        finally:
            cas.LINK_TAIL = saved_tail
    text = '\n'.join((link('back', 'cse_1', A), wide, link('back', 'cse_2', B), '{"a":' + link('back', 'cse_no', B) + '}', '', link('back', 'cse_3', A)))
    for end in ('\n', ''):   # every block size gives every line once, also when the last one is not finished
        for size in range(1, 2400):
            cas.LINK_TAIL = size
            try:
                got = [x for block in reversed(list(cas.link_blocks(io.BytesIO((text + end).encode())))) for x in block]
            finally:
                cas.LINK_TAIL = saved_tail
            assert [json.loads(x)['bridgeSessionId'] for x in got] == ['cse_1', 'cse_2', 'cse_3'], (size, end, got)
    big, reads = talk('back', *[wide] * 200, link('back', 'cse_a2', A), link('back', 'cse_b', B)), []

    class Counted(io.FileIO):
        def read(self, n=-1):
            reads.append(n)
            return super().read(n)
    cas.open, cas.LINK_TAIL = lambda p, m='r', **kw: Counted(p) if m == 'rb' and p == back else open(p, m, **kw), 2000
    try:
        assert [x for f, x in cas.plan_links(proj, N, uid(A)) if f == back] == [link('back', 'cse_a2', A).encode()] and reads == [2001], reads
        talk('back', *[wide] * 200, link('back', 'cse_b', B))
        reads.clear()
        assert len(cas.plan_links(proj, fake_plan({'back': []}), uid(A))) == 1 and reads == [2001], 'nothing to look for: only the end is read'
    finally:
        del cas.open
        cas.LINK_TAIL = saved_tail
    talk('back', link('back', 'cse_01BBBB9', B))   # in A's list by mistake: B's by its start
    assert cas.plan_links(proj, fake_plan({'back': ['session_01BBBB9']}, owner={'01BBBB': B}), uid(A)) == [(back, link('back', '').encode())]
    os.remove(back)
    buf, full = io.StringIO(), open(far, 'rb').read()
    with redirect_stdout(buf):
        assert cas.add_links([(os.path.join(proj, 'missing.jsonl'), b'x'), (far, b'x')]) == 1 and 'not updated' in buf.getvalue(), 'a file that is gone is only reported'
    with open(far, 'wb') as f:
        f.write(full)

    class Full(io.FileIO):   # a disk with room for 20 more bytes
        def write(self, b):
            return super().write(b[:20])
    cas.open = lambda p, m='r', **kw: Full(p, 'ab') if m == 'ab' else open(p, m, **kw)
    try:
        with redirect_stdout(buf):
            assert cas.add_links([(far, link('none', '').encode())]) == 0
    finally:
        del cas.open
    assert open(far, 'rb').read() == full, 'a full disk leaves no half line'
    with open(far, 'ab') as f:
        f.write(b'{"type":"brid')
    cas.undo_partial(far, len(full), b'{"type":"bridge-session"}\n')
    assert open(far, 'rb').read() == full, 'a line that was only partly written is removed'
    with open(far, 'ab') as f:
        f.write(b'{"type":"user"}\n')
    cas.undo_partial(far, len(full), b'{"type":"bridge-session"}\n')
    assert open(far, 'rb').read() == full + b'{"type":"user"}\n', "another program's line stays"
    for odd in ('', ',"bridgeSessionId":null'):
        talk('mine', '{"type":"bridge-session","sessionId":"mine"' + odd + '}')
        try:
            cas.plan_links(proj, P, uid(A))
            raise SystemExit('an unknown link format must stop the step')
        except cas.FormatError:
            pass
    talk('mine')
    # through the switch command: each account gets its own link, with its own org
    cli1, one_a, one_b = get(root, A, J['11111111'])['cliSessionId'], get(root, A, J['11111111']), get(root, B, J['11111111'])
    put(root, A, J['11111111'], {**one_a, 'bridgeSessionIds': ['session_1a']})
    put(root, B, J['11111111'], {**one_b, 'bridgeSessionIds': ['session_1b']})
    p1 = talk(cli1, link(cli1, 'cse_1a', A), link(cli1, 'cse_1b', B))
    before = files()
    assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and run(root, state, 'switch', uid(B)[:8])[0] == 0
    assert files() == before, 'with a copied --root, no conversation file is touched unless --projects is given'
    rc, out = run(root, state, 'switch', uid(A)[:8], '--projects', proj)
    assert rc == 0 and 'cloud link of 1 conversation(s)' in out and open(p1, encoding='utf-8').read().endswith('\n' + link(cli1, 'cse_1a', A) + '\n'), out
    # the default folder is used with the real --root
    saved_root, saved_running, saved_elsewhere, claudecode = cas.DEFAULT_ROOT, cas.app_running, cas.app_elsewhere, os.environ.pop('CLAUDECODE', None)
    cas.DEFAULT_ROOT, cas.app_running = root, lambda: False
    try:
        for x, own in ((B, 'cse_1b'), (A, 'cse_1a')):
            rc, out = run(root, state, 'switch', uid(x)[:8])
            assert rc == 0 and 'cloud link of 1 conversation(s)' in out and open(p1, encoding='utf-8').read().endswith('\n' + link(cli1, own, x) + '\n'), out
        cas.app_running = cas.app_elsewhere = lambda: True   # Windows: the open app uses another data folder
        before = files()
        for cmd in (('switch', uid(B)[:8]), ('sync',)):
            err = io.StringIO()
            with redirect_stderr(err):
                rc, _ = run(root, state, *cmd)
            assert rc == 3 and "isn't using" in err.getvalue() and files() == before, 'stops before quitting the app and writes nothing: ' + err.getvalue()
    finally:
        cas.DEFAULT_ROOT, cas.app_running, cas.app_elsewhere = saved_root, saved_running, saved_elsewhere
        if claudecode is not None:
            os.environ['CLAUDECODE'] = claudecode
    before, real_restore = files(), cas.restore_login
    cas.restore_login = lambda *a: (_ for _ in ()).throw(RuntimeError('login broken'))
    try:
        assert run(root, state, 'switch', uid(B)[:8], '--projects', proj)[0] == 3 and files() == before, 'a failed switch leaves the conversations alone'
    finally:
        cas.restore_login = real_restore
    talk(cli1, '{"type":"bridge-session","x":1}')
    rc, out = run(root, state, 'switch', uid(B)[:8], '--projects', proj)
    assert rc == 0 and 'links left alone' in out and login_state()[:2] == (uid(B), 'tc2-B'), out
    login_as(B, 'B')
    put(root, B, J['11111111'], {**get(root, B, J['11111111']), 'bridgeSessionIds': [{'id': 'session_1b'}]})
    rc, out = run(root, state, 'switch', uid(A)[:8], '--projects', proj)
    assert rc == 0 and 'links left alone' in out and 'Switch complete' in out, 'an unknown ID list stops only this step too'
    assert run(root, state, 'switch', uid(B)[:8])[0] == 0
    put(root, A, J['11111111'], {k: v for k, v in get(root, A, J['11111111']).items() if k != 'bridgeSessionIds'})
    put(root, B, J['11111111'], {k: v for k, v in get(root, B, J['11111111']).items() if k != 'bridgeSessionIds'})

    # ── adding a 4th account E: add --new signs out locally (not via the app's Sign out); E is recognised with no sessions yet and gets filled by sync ──
    rc, out = run(root, state, 'add', '--new')
    c = json.load(open(os.path.join(app, 'config.json'), encoding='utf-8'))
    assert rc == 0 and cas.has_login(state, uid(B)) and 'oauth:tokenCacheV2' not in c and not os.path.exists(ck), out
    E = 'eeeeeeee'
    os.makedirs(os.path.join(root, uid(E), org(E)))                                                # empty folder the app creates after signing in to E
    with open(cfgp, encoding='utf-8') as f:
        cc = json.load(f)
    cc['preferences']['epitaxyPrefs']['dframe-code-sections'][sk(E)] = {'sections': [], 'migratedFrom': 1}
    with open(cfgp, 'w', encoding='utf-8') as f:
        json.dump(cc, f, indent=2, ensure_ascii=False)
    login_as(E, 'E')
    assert run(root, state)[0] == 0
    assert get(root, E, J['11111111']) is not None and set(tasks(root, E)) == {'t1', 't2'}, 'new account E must receive every session and routine'
    rc, out = run(root, state, 'switch', uid(A)[:8])
    assert rc == 0 and cas.has_login(state, uid(E)) and login_state()[:2] == (uid(A), 'tc2-A'), out
    rc, out = run(root, state, 'switch', uid(E)[:8])
    assert rc == 0 and login_state()[:2] == (uid(E), 'tc2-E'), out

    # ── link-cli: switching the app also switches the terminal cswap to the same number; off by default, a cswap failure only warns (never calls the real cswap) ──
    log = os.path.join(tmp, 'cswap.log')
    fake = fake_exe(os.path.join(tmp, 'cswap'),   # fake cswap: logs its arguments, fails for account 9
                    f'import sys\nopen({log!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")\n'
                    'sys.exit(1) if sys.argv[2] == "9" else print("Switched to Account-" + sys.argv[2])\n')
    real_cs, cas.CSWAP = cas.cswap_accounts, fake
    cas.cswap_accounts = lambda: [(1, 'a@x', uid(A), org(A)), (9, 'e@x', uid(E), org(E))]
    assert run(root, state, 'switch', '1')[0] == 0 and not os.path.exists(log), 'off by default: leave the terminal alone'
    assert run(root, state, 'link-cli', 'on')[0] == 0 and cas.settings(state)['link_cli'] is True
    rc, out = run(root, state, 'switch', '9')
    assert rc == 0 and login_state()[:2] == (uid(E), 'tc2-E') and "The terminal didn't switch" in out, 'cswap failed: the app still switches, only a warning'
    rc, out = run(root, state, 'switch', '1')
    assert rc == 0 and 'Switched to Account-1' in out and open(log, encoding='utf-8').read() == 'switch 9\nswitch 1\n', out
    assert run(root, state, 'switch', '1')[0] == 0 and open(log, encoding='utf-8').read().endswith('switch 1\nswitch 1\n'), 'app already on the target: the terminal is still aligned'
    rc, out = run(root, state, 'switch', uid(B)[:8])
    assert rc == 0 and 'has no cswap number' in out and login_state()[:2] == (uid(B), 'tc2-B'), out
    asked, real_confirm = [], cas.confirm
    cas.confirm = lambda msg: asked.append(msg)
    try:
        for x in ('1', uid(E)[:8], uid(C)[:8]):
            assert cas.main(['switch', x, '--root', root, '--state', state, '--no-app']) == 1
    finally:
        cas.confirm = real_confirm
    assert ['terminal cswap switches too' in m for m in asked] == [True, True, False], 'only promised when the account has a cswap number'
    assert run(root, state, 'link-cli', 'off')[0] == 0 and cas.settings(state)['link_cli'] is False
    assert 'only the app switches' in run(root, state, 'link-cli')[1]
    cas.ZH = True                                                        # Chinese locale: same message in Traditional Chinese
    try:
        assert '只切 app' in run(root, state, 'link-cli')[1], 'ZH = True must print Chinese'
    finally:
        cas.ZH = False
    cas.CSWAP, cas.cswap_accounts = 'cswap', real_cs

    # ── pins: the app brings an account's old pins back into isStarred; not trusted until /cdswap-groups (groups --applied) has run once in that account ──
    assert cas.load_state(state)['pins_ok'] == [], 'no account is aligned yet'
    assert cas.pins_trusted({'pins_ok': None}) == cas.pins_trusted({}) == set() and cas.pins_trusted({'pins_ok': 'x'}) == {'x'}, 'states written up to 0.1.5'
    P1, P2 = f'local_{uid("a1a1a1a1")}', f'local_{uid("a2a2a2a2")}'
    session(root, A, 'a1a1a1a1', time.time(), title='釘選1', lastActivityAt=500, isStarred=True)
    session(root, A, 'a2a2a2a2', time.time(), title='釘選2', lastActivityAt=500)
    assert run(root, state)[0] == 0 and get(root, B, P1 + '.json')['isStarred'] is True

    def star(acct, sid, v):
        d = get(root, acct, sid + '.json')
        d['isStarred'] = v
        put(root, acct, sid + '.json', d)
    star(B, P1, False)                                                   # the app brings back B's old state: P1 unpinned, P2 pinned
    star(B, P2, True)
    rc, out = run(root, state)
    assert rc == 0 and "hasn't run /cdswap-groups in the app" in out, out
    assert get(root, A, P1 + '.json')['isStarred'] is True and not get(root, A, P2 + '.json').get('isStarred'), 'old pins must not spread'
    assert get(root, B, P1 + '.json')['isStarred'] is False and get(root, B, P2 + '.json')['isStarred'] is True, 'B\'s files keep the copy of its own UI'
    assert cas.command_file().startswith(tmp) and not cas.command_outdated(), 'not installed there: nothing to check'
    os.makedirs(os.path.dirname(cas.command_file()))
    with open(cas.command_file(), 'w', encoding='utf-8') as f:            # the command file of 0.1.5, never installed again
        f.write('1. Run `cdswap groups --json` with Bash.\n9. Run `cdswap groups --applied` with Bash')
    try:
        run(root, state, 'groups', '--json')
        raise AssertionError('an old /cdswap-groups must stop at its first step')
    except SystemExit as e:
        assert 'cdswap install-command' in str(e), e
    assert run(root, state, 'groups')[0] == 0 and run(root, state, 'install-command')[0] == 0 and not cas.command_outdated()
    g = json.loads(run(root, state, 'groups', '--json')[1])
    assert P1 in g['pinned'] and [x['session'] for x in g['unpin_candidates']] == [P2], g
    assert P2 in g['pinned_now'] and P1 not in g['pinned_now'], 'record what this account has pinned now, before grouping'
    assert run(root, state, 'groups', '--applied')[0] == 0 and cas.load_state(state)['pins_ok'] == [uid(B)]
    star(B, P1, True)                                                    # /cdswap-groups re-pins P1, the user decides to keep P2
    assert run(root, state)[0] == 0 and get(root, A, P2 + '.json')['isStarred'] is True, 'pin changes after alignment must sync'
    assert run(root, state, 'groups', '--applying')[0] == 0 and cas.load_state(state)['pins_ok'] == []
    star(B, P1, False)                                                   # /cdswap-groups unpinned P1 to move it and was interrupted
    assert run(root, state)[0] == 0 and get(root, A, P1 + '.json')['isStarred'] is True, 'unpins from an interrupted run must not spread'
    star(B, P1, True)
    assert run(root, state, 'groups', '--applied')[0] == 0
    star(B, P1, False)                                                   # a real unpin in B, then straight to A
    assert run(root, state, 'switch', uid(A)[:8])[0] == 0 and get(root, A, P1 + '.json')['isStarred'] is False
    assert cas.load_state(state)['pins_ok'] == [uid(B)], 'an aligned account stays trusted after a switch'
    star(A, P2, False)                                                   # A has not been aligned yet: held, then used once it is
    assert run(root, state)[0] == 0 and get(root, B, P2 + '.json')['isStarred'] is True, 'each account needs its own first run'
    assert run(root, state, 'groups', '--applied')[0] == 0 and cas.load_state(state)['pins_ok'] == sorted([uid(A), uid(B)])
    assert run(root, state)[0] == 0 and get(root, B, P2 + '.json')['isStarred'] is False

    with open(opsp, 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(C)}, f)                                                   # account records disagree: must not save the wrong snapshot
    before = snap(app)
    assert run(root, state, 'switch', uid(A)[:8])[0] == 2 and snap(app) == before

    # ── terminal sessions: only read the detected count from the app log to remind (importing is left to the app's own menu) ──
    assert cas.importable_cli() == 0 and 'Import Claude Code CLI' not in run(root, state, 'list')[1], 'no log: no reminder'
    with open(cas.APP_LOG, 'w', encoding='utf-8') as f:
        f.write('2026-10-15 11:59:48 [info] [CCD-SessionRecovery] Probe: 3 importable CLI transcript(s)\n'
                '2026-10-15 12:00:01 [info] [CCD-SessionRecovery] Recovery complete: recovered=1, failed=0, skipped=0 of 1 candidates\n')
    rc, out = run(root, state, 'list')
    assert cas.importable_cli() == 2 and 'found 2 not yet in the sidebar' in out and 'Import Claude Code CLI Sessions' in out, out
    assert 'found 2 not yet in the sidebar' in run(root, state, 'sync', '--dry-run')[1], 'the sync report must remind too'
    with open(cas.APP_LOG, 'a', encoding='utf-8') as f:
        f.write('2026-10-15 12:00:02 [info] [CCD-SessionRecovery] Probe: 0 importable CLI transcript(s)\n')
    assert cas.importable_cli() == 0 and 'Terminal sessions:' not in run(root, state, 'list')[1], 'after import the app detects 0 again: no more reminder'

    # ── home org is remembered: a newer session in another org doesn't flip it ──
    session(root, A, '77777777', time.time() + 100, o=org(A, '2'), title='另一個 org', lastActivityAt=999)
    p = cas.plan(root, cas.load_state(state))
    assert p['homes'][uid(A)].endswith(org(A)) and p['warns'], 'must keep last time\'s home org and warn'
    assert not any(org(A, '2') in w[0] for w in p['writes'])

    # ── temp files left by an interrupted run must not block the tool ──
    put(root, A, cas.TMP + f'deleted_{uid("88888888")}', 'x')
    rc, _ = run(root, state)
    assert rc == 0 and not os.path.exists(path(root, A, cas.TMP + f'deleted_{uid("88888888")}')), 'leftover temp files must be cleaned up'

    # ── routine deletion + restore + undoing the restore ──
    tb = get(root, B, 'scheduled-tasks.json')
    tb['scheduledTasks'] = [k for k in tb['scheduledTasks'] if k['id'] != 't2']
    put(root, B, 'scheduled-tasks.json', tb, mtime=time.time() + 200)
    before = snap(app)
    assert run(root, state)[0] == 0
    after = snap(app)
    for x in (A, B, C, D):
        assert list(tasks(root, x)) == ['t1'], f'{x}: t2 deleted in B must be deleted everywhere'
    assert run(root, state, 'restore')[0] == 0
    assert snap(app) == before, 'after restore everything must be byte-identical to before the sync'
    assert run(root, state, 'restore')[0] == 0
    assert snap(app) == after, 'a restore can itself be undone'
    # power loss: every file of a backup is on the disk before the backup counts
    real_fsync, real_rename, synced, kept = os.fsync, os.rename, {}, []

    def fsync(fd):
        real_fsync(fd)
        synced[os.fstat(fd).st_ino] = os.fstat(fd).st_size

    def checked(src, dst):
        if src.endswith('.partial'):
            for x in [os.path.join(d, n) for d, _, fs in os.walk(src) for n in fs]:
                assert synced.get(os.stat(x).st_ino) == os.path.getsize(x), f'{x} is not on the disk yet'
                kept.append(x)
        return real_rename(src, dst)
    os.fsync, os.rename = fsync, checked
    try:
        assert run(root, state, 'restore')[0] == 0 and snap(app) == before and len(kept) > 4, kept
    finally:
        os.fsync, os.rename = real_fsync, real_rename
    # a backup that a power loss damaged is not used, and the message names it; another one still works
    bid = cas.backups(state)[-1]
    files = os.path.join(state, 'backups', bid, 'files')
    hurt = next(os.path.join(d, n) for d, _, fs in os.walk(files) for n in fs if n == 'scheduled-tasks.json')
    with open(hurt, 'rb') as f:
        good = f.read()
    for data in (bytes(len(good)), b'', good[:-9]):
        with open(hurt, 'wb') as f:
            f.write(data)
        try:
            run(root, state, 'restore')
            raise AssertionError('a damaged backup must not be used')
        except SystemExit as e:
            assert bid in str(e) and os.path.relpath(hurt, files) in str(e) and snap(app) == before and cas.backups(state)[-1] == bid, e
    assert run(root, state, 'restore', cas.backups(state)[-2])[0] == 0
    with open(hurt, 'wb') as f:
        f.write(good)
    odd = os.path.join(os.path.dirname(hurt), 'deleted_x')   # only the app knows what may be in a deletion marker
    open(odd, 'wb').close()
    with open(os.path.join(state, 'backups', bid, 'manifest.json'), encoding='utf-8') as f:
        man = json.load(f)
    man['saved'].append(os.path.relpath(odd, files))
    with open(os.path.join(state, 'backups', bid, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(man, f)
    assert run(root, state, 'restore', bid)[0] == 0
    os.remove(os.path.join(app, os.path.relpath(odd, files)))
    assert snap(app) == after

    # ── same Team org: two accounts share one org UUID (each still has its own <account>/<org> folder) ──
    F1, F2 = 'f1f1f1f1', 'f2f2f2f2'
    troot, tstate = os.path.join(tmp, 'team', 'Claude', 'claude-code-sessions'), os.path.join(tmp, 'team', 'state')
    assert org(F1) == org(F2)
    session(troot, F1, '11111111', t0, title='F1 only', lastActivityAt=100)
    session(troot, F2, '22222222', t0, title='F2 only', lastActivityAt=100)
    rc, out = run(troot, tstate)
    assert rc == 0 and get(troot, F2, J['11111111'])['title'] == 'F1 only' and get(troot, F1, J['22222222'])['title'] == 'F2 only', out
    homes = cas.discover(troot, {})[0]
    cs = [(1, 'f1@x', uid(F1), org(F1)), (2, 'f2@x', uid(F2), org(F2))]
    assert [cas.cswap_of(cs, uid(x), homes) for x in (F1, F2)] == [(1, 'f1@x'), (2, 'f2@x')], 'same org: matched by account UUID'
    assert cas.cswap_of([(n, e, '', o) for n, e, _, o in cs], uid(F1), homes) == (None, ''), 'same org, no stored UUID: no number rather than a wrong one'
    assert cas.cswap_of([(1, 'f1@x', '', org(F1))], uid(F1), {uid(F1): homes[uid(F1)]}) == (1, 'f1@x'), 'one-to-one org still matches without a UUID'
    listing = json.dumps({'accounts': [{'number': n, 'email': e, 'organizationUuid': o} for n, e, _, o in cs]})
    seq = {'accounts': {'1': {'email': 'f1@x', 'uuid': uid(F1)}, '2': {'email': 'someone-else@x', 'uuid': uid(F2)}}}
    real_seq, cas.CSWAP_SEQ = cas.CSWAP_SEQ, os.path.join(tmp, 'team', 'sequence.json')
    cas.CSWAP = fake_exe(os.path.join(tmp, 'team', 'cswap'), f'print({listing!r})\n')
    try:
        with open(cas.CSWAP_SEQ, 'w', encoding='utf-8') as f:
            json.dump(seq, f)
        assert cas.cswap_accounts() == [(1, 'f1@x', uid(F1), org(F1)), (2, 'f2@x', '', org(F2))], 'UUID only from the slot with the same email'
        seq['accounts']['2']['email'] = 'f2@x'
        with open(cas.CSWAP_SEQ, 'w', encoding='utf-8') as f:
            json.dump(seq, f)
        assert cas.resolve_target(troot, tstate, '2')[0] == uid(F2), 'cdswap switch 2 must pick the second account of the shared org'
        rc, out = run(troot, tstate, 'list')
        assert rc == 0 and '1: f1@x  f1f1f1f1' in out and '2: f2@x  f2f2f2f2' in out, out
        assert "isn't on PATH" not in out, out
        cas.CSWAP = os.path.join(tmp, 'team', 'no-such-cswap')   # cswap not on PATH (uv only links cdswap): say how to add it
        rc, out = run(troot, tstate, 'list')
        assert rc == 0 and "cswap isn't on PATH" in out and '--with-executables-from claude-swap' in out, out
    finally:
        cas.CSWAP, cas.CSWAP_SEQ = 'cswap', real_seq

    # ── memory: equal connector configs are kept once; copies stay byte-identical without holding raw bytes ──
    mroot = os.path.join(tmp, 'mem', 'Claude', 'claude-code-sessions')
    conn = [{'name': 'c1', 'uuid': 'u1', 'tools': [{'name': 't', 'description': '說明'}]}, {'name': 'c2', 'uuid': 'u2', 'tools': []}]
    session(mroot, A, '11111111', t0, title='a', lastActivityAt=100, remoteMcpServersConfig=conn)
    session(mroot, A, '22222222', t0, title='b', lastActivityAt=100, remoteMcpServersConfig=conn[:1] + [{'name': 'c3', 'uuid': 'u3', 'tools': []}])
    pretty = path(mroot, B, J['33333333'])
    os.makedirs(os.path.dirname(pretty), exist_ok=True)
    with open(pretty, 'w', encoding='utf-8') as f:   # not compact JSON: a copy must keep these exact bytes
        json.dump({'sessionId': S['33333333'], 'title': '縮排', 'lastActivityAt': 100, 'remoteMcpServersConfig': conn}, f, indent=2, ensure_ascii=False)
    p = cas.plan(mroot, {})
    sa, sb = p['accts'][uid(A)]['sessions'], p['accts'][uid(B)]['sessions']
    ca = sa[S['11111111']]['data']['remoteMcpServersConfig']
    assert ca is sb[S['33333333']]['data']['remoteMcpServersConfig'], 'equal connector configs are one object, across accounts'
    assert sa[S['22222222']]['data']['remoteMcpServersConfig'][0] is ca[0], 'configs that differ by one connector share the rest'
    assert not any('raw' in c for c in list(sa.values()) + list(sb.values())), 'raw file bytes are not kept in memory'
    body = [b for w, b, _, _ in p['writes'] if w == path(mroot, A, J['33333333'])]
    assert body == [open(pretty, 'rb').read()], 'a new copy keeps the source bytes, not a re-encoding'
    with open(pretty, 'w', encoding='utf-8') as f:
        f.write('{"sessionId": "changed after planning"}')
    c = sb[S['33333333']]
    assert cas.file_bytes(c) == cas.compact(c['data']), 'a source that changed after planning: write the planned data, not its new bytes'

    # ── Remote Control: cloud links stay with the account that made them; older versions' copies are cleared once ──
    rapp = os.path.join(tmp, 'rc', 'Claude')
    rroot, rstate = os.path.join(rapp, 'claude-code-sessions'), os.path.join(tmp, 'rc', 'state')
    rc_a = {'bridgeSessionIds': ['cse_a1'], 'remoteControlUserEnabled': True, 'pinCopyId': 'cse_a1'}
    session(rroot, A, '11111111', t0, title='rc', lastActivityAt=100, **rc_a)                     # only in A
    session(rroot, A, '22222222', t0, title='both', lastActivityAt=100, bridgeSessionIds=['cse_a2'])
    session(rroot, B, '22222222', t0, title='both', lastActivityAt=200, completedTurns=3, bridgeSessionIds=['cse_b2'])
    assert run(rroot, rstate)[0] == 0
    b1 = get(rroot, B, J['11111111'])
    assert b1['title'] == 'rc' and not set(b1) & set(cas.REMOTE_LOCAL), f'a new copy for another account carries no Remote Control fields: {b1}'
    assert all(get(rroot, A, J['11111111'])[k] == v for k, v in rc_a.items()), 'the account that made the links keeps them'
    a2, b2 = get(rroot, A, J['22222222']), get(rroot, B, J['22222222'])
    assert a2['completedTurns'] == 3 and a2['bridgeSessionIds'] == ['cse_a2'] and b2['bridgeSessionIds'] == ['cse_b2'], 'progress syncs, links stay per account'
    assert cas.load_state(rstate)['remote_local'] is True, 'a first sync has nothing to clear'
    assert not cas.plan(rroot, cas.load_state(rstate))['writes']
    st = cas.load_state(rstate)   # state written by an older version: links were copied everywhere, clear them once in every account
    del st['remote_local'], st['owners']
    cas.save_state(rstate, st)
    before = snap(rapp)
    rc, out = run(rroot, rstate)
    assert rc == 0 and 'clearing the cloud links of 2 session(s)' in out, out
    for x in (A, B):
        for n in ('11111111', '22222222'):
            d = get(rroot, x, J[n])
            assert d['title'] and not set(d) & set(cas.REMOTE_LOCAL), f'{x} {n}: {d}'
    p = cas.plan(rroot, cas.load_state(rstate))
    assert not p['writes'] and not p['notes'], 'cleared once only'
    assert run(rroot, rstate, 'restore')[0] == 0 and snap(rapp) == before, 'the clearing can be undone'

    # ── the cleared links come back, each to its own account, so the app stops listing the old cloud copies separately ──
    oapp = os.path.join(tmp, 'old', 'Claude')
    oroot, ostate = os.path.join(oapp, 'claude-code-sessions'), os.path.join(tmp, 'old', 'state')
    mix = ['session_01AAAAk1', 'session_01BBBBk1', 'session_01AAAAk2', 'session_7random7']   # 0.1.4 copied every link to every account
    for x in (A, B):
        session(oroot, x, '11111111', t0, title='one', lastActivityAt=100, bridgeSessionIds=mix)
        session(oroot, x, '22222222', t0, title='two', lastActivityAt=100, isArchived=True, bridgeSessionIds=['cse_01AAAAk3'])
        session(oroot, x, '33333333', t0, title='three', lastActivityAt=100)
        session(oroot, x, '44444444', t0, title='odd', lastActivityAt=100, bridgeSessionIds=['session_01AAAAk4'])
    assert run(oroot, ostate)[0] == 0
    st = cas.load_state(ostate)
    del st['remote_local'], st['old_links'], st['owners']   # as 0.1.4 left it
    cas.save_state(ostate, st)
    assert run(oroot, ostate)[0] == 0
    links = lambda x, n: get(oroot, x, J[n]).get('bridgeSessionIds')
    assert not any(links(x, n) for x in (A, B) for n in ('11111111', '22222222')), 'cleared in every account first'
    kept = cas.load_state(ostate)['old_links']
    assert kept[S['11111111']] == mix and S['33333333'] not in kept, f'the clearing remembers what it took away: {kept}'
    st = cas.load_state(ostate)
    del st['old_links'], st['owners']   # as 0.1.5 left it: only the backup still has the links
    cas.save_state(ostate, st)
    assert cas.cleared_links(ostate, tuple(cas.backups(ostate))) == (kept, {}), 'read from the backup of the clearing sync'
    assert not cas.plan_now(oroot, ostate)['writes'], 'nobody has a new link yet, so nobody can claim an old one'
    put(oroot, A, J['11111111'], {**get(oroot, A, J['11111111']), 'bridgeSessionIds': ['session_01AAAAn9']})
    put(oroot, A, J['44444444'], {**get(oroot, A, J['44444444']), 'bridgeSessionIds': [{'id': 'new format'}]})
    rc, out = run(oroot, ostate)
    assert rc == 0 and 'linked 3 old cloud copies' in out, out
    assert links(A, '11111111') == ['session_01AAAAk1', 'session_01AAAAk2', 'session_01AAAAn9'], 'own links back, the current one stays last'
    assert links(A, '22222222') == ['cse_01AAAAk3'], 'an archived session gets its links back too'
    assert links(A, '44444444') == [{'id': 'new format'}], 'a format we do not know is left alone'
    assert not any(links(B, n) for n in ('11111111', '22222222', '44444444')), "never another account's link"
    assert not {k for n in ('11111111', '22222222') for k in get(oroot, A, J[n])} & (set(cas.REMOTE_LOCAL) - {'bridgeSessionIds'}), 'links only, no switch that turns Remote Control on'
    p = cas.plan_now(oroot, ostate)
    assert not p['writes'] and not p['notes'], 'the second run has nothing to do'
    put(oroot, B, J['33333333'], {**get(oroot, B, J['33333333']), 'bridgeSessionIds': ['session_01BBBBn1']})
    assert run(oroot, ostate)[0] == 0
    assert links(B, '11111111') == ['session_01BBBBk1'] and not links(B, '22222222'), 'another account claims its own later'
    st = cas.load_state(ostate)
    del st['old_links'], st['owners']
    cas.save_state(ostate, st)
    assert len(cas.backups(ostate)) >= 3 and cas.cleared_links(ostate, tuple(cas.backups(ostate))) == (kept, {}), 'newer backups are passed over'
    put(oroot, B, J['22222222'], {**get(oroot, B, J['22222222']), 'bridgeSessionIds': ['session_01AAAAz1']})
    put(oroot, A, J['33333333'], {**get(oroot, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn8']})
    put(oroot, A, J['11111111'], {k: v for k, v in get(oroot, A, J['11111111']).items() if k != 'bridgeSessionIds'})
    p = cas.plan_now(oroot, ostate)
    assert not p['final'][uid(A)][S['11111111']].get('bridgeSessionIds'), 'two accounts with the same start: not sure whose, so nobody gets them'

    def era(name, n='01AAAA'):   # two accounts as 0.1.4 left them: every link in both; returns (root, state, links of a session)
        r, st_dir = os.path.join(tmp, name, 'Claude', 'claude-code-sessions'), os.path.join(tmp, name, 'state')
        for x in (A, B):
            for k in ('11111111', '22222222', '33333333'):
                session(r, x, k, t0, title=k, lastActivityAt=100, bridgeSessionIds=[f'session_{n}{k[0]}', f'session_01BBBB{k[0]}'])
        assert run(r, st_dir)[0] == 0
        old = cas.load_state(st_dir)
        for k in ('remote_local', 'old_links', 'owners'):
            del old[k]
        cas.save_state(st_dir, old)
        return r, st_dir, lambda x, k: get(r, x, J[k]).get('bridgeSessionIds')

    def forget(st_dir):   # as 0.1.5 left the state
        old = cas.load_state(st_dir)
        cas.save_state(st_dir, {k: v for k, v in old.items() if k not in ('old_links', 'owners')})

    def relink(r, x, k, i):   # the app makes a new link
        d = get(r, x, J[k])
        put(r, x, J[k], {**d, 'bridgeSessionIds': (d.get('bridgeSessionIds') or []) + [i]})

    # a session deleted in A and still used in B was never cleared: it must not teach that A's links are B's
    r, sd, of = era('conflict')
    os.remove(path(r, A, J['33333333']))
    put(r, A, 'deleted_' + uid('33333333'), 150)
    put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'lastActivityAt': 200})
    assert run(r, sd)[0] == 0 and of(B, '33333333') and not of(B, '11111111')
    forget(sd)   # cleared by 0.1.5, which didn't note the session it left out
    relink(r, B, '33333333', 'session_01AAAAx')   # the backups know only some of the links it still has
    p = cas.plan_now(r, sd)
    assert 'session_01AAAAx' in p['state']['old_links'][S['33333333']] and p['owner'] == {}, p['owner']
    p = cas.plan(r, {**cas.load_state(sd), 'cleared': {S['33333333']: ['session_01AAAA3']}})
    assert {'session_01AAAA3', 'session_01AAAAx'} <= set(p['state']['old_links'][S['33333333']]), 'backups that know only some of them are completed'
    cas.save_state(sd, {**cas.load_state(sd), 'old_links': {S['33333333']: ['session_01AAAA3']}})
    p = cas.plan_now(r, sd)   # later on, a link such a session gets is that account's own: keep using it after a switch
    assert p['state']['old_links'][S['33333333']] == ['session_01AAAA3']
    os.makedirs(os.path.join(tmp, 'conflict-home', 'projects', '-p'))
    with open(os.path.join(tmp, 'conflict-home', 'projects', '-p', '33333333.jsonl'), 'w', encoding='utf-8') as f:
        f.write(link('33333333', 'cse_01AAAAx', B) + '\n')
    assert cas.plan_links(os.path.join(tmp, 'conflict-home', 'projects'), p, uid(B)) == [], 'a working link is not given up because of the conflict'
    forget(sd)
    relink(r, B, '11111111', 'session_01BBBBn')
    assert run(r, sd)[0] == 0
    assert of(B, '22222222') == ['session_01BBBB2'] and of(B, '11111111') == ['session_01BBBB1', 'session_01BBBBn'] and not of(A, '22222222'), of(B, '22222222')
    relink(r, B, '11111111', 'session_01AAAA1')   # one of A's old links under B: it was cleared, so it says nothing about whose it is
    assert run(r, sd)[0] == 0 and of(B, '22222222') == ['session_01BBBB2'], of(B, '22222222')
    relink(r, A, '11111111', 'session_01AAAAn')
    assert run(r, sd)[0] == 0 and of(A, '22222222') == ['session_01AAAA2'], 'and it does not keep A from getting its own'

    os.remove(path(r, A, 'deleted_' + uid('33333333')))   # the app removes the marker, e.g. when the conversation is imported again
    os.remove(path(r, B, 'deleted_' + uid('33333333'))) if os.path.exists(path(r, B, 'deleted_' + uid('33333333'))) else None
    for x in (A, B):   # nobody has a new link any more
        put(r, x, J['11111111'], {k: v for k, v in get(r, x, J['11111111']).items() if k != 'bridgeSessionIds'})
        put(r, x, J['22222222'], {k: v for k, v in get(r, x, J['22222222']).items() if k != 'bridgeSessionIds'})
    p = cas.plan_now(r, sd)['final']   # what earlier links showed is remembered: each account still gets its own
    assert [p[uid(x)][S['22222222']].get('bridgeSessionIds') for x in (A, B)] == [['session_01AAAA2'], ['session_01BBBB2']]
    st = cas.load_state(sd)
    del st['owners']
    cas.save_state(sd, st)
    assert run(r, sd)[0] == 0 and not of(A, '22222222') and not of(B, '22222222'), 'its old links teach nothing after the marker is gone either'

    # the clearing was interrupted and run again: both backups count, also when this version reads them after 0.1.5
    r, sd, of = era('interrupted')
    real, left = cas.atomic_write, [3]

    def failing(p_, *a):
        if p_.startswith(r) and p_.endswith('.json'):
            left[0] -= 1
            if left[0] < 0:
                raise OSError('disk full')
        return real(p_, *a)
    cas.atomic_write = failing
    try:
        with redirect_stderr(io.StringIO()):
            assert run(r, sd)[0] == 3, 'should have failed'
    finally:
        cas.atomic_write = real
    assert run(r, sd)[0] == 0
    full = {S[k]: [f'session_01AAAA{k[0]}', f'session_01BBBB{k[0]}'] for k in ('11111111', '22222222', '33333333')}
    assert cas.load_state(sd)['old_links'] == full, cas.load_state(sd)['old_links']
    forget(sd)
    assert cas.cleared_links(sd, tuple(cas.backups(sd))) == (full, {})

    # the first run is undone after the backup of the clearing is gone: the restore's own backup still knows the links
    relink(r, A, '11111111', 'session_01AAAAn')
    assert run(r, sd)[0] == 0 and of(A, '22222222') == ['session_01AAAA2']
    for b in cas.backups(sd)[:-1]:
        shutil.rmtree(os.path.join(sd, 'backups', b))
    assert run(r, sd, 'restore')[0] == 0 and not of(A, '22222222') and 'old_links' not in cas.load_state(sd)
    assert run(r, sd)[0] == 0 and of(A, '22222222') == ['session_01AAAA2'], 'linked again'

    forget(sd)   # the state is lost after the links were given back (interrupted run, older version in between): they still count as old
    assert cas.plan_now(r, sd)['state']['old_links'] == full and of(A, '22222222') == ['session_01AAAA2']
    cas.save_state(sd, {})
    assert cas.plan_now(r, sd)['state']['old_links'] == full, 'also with no state at all'

    # a damaged backup costs links at most, never the sync
    forget(sd)
    for n, text in {'20000101-000000': '', '20000101-000001': '{"state": {"sessions": {"a": {}}}, "saved": ["x/local_1.json"]}', '20000101-000002': '[]'}.items():
        os.makedirs(os.path.join(sd, 'backups', n))
        with open(os.path.join(sd, 'backups', n, 'manifest.json'), 'w', encoding='utf-8') as f:
            f.write(text)
    assert run(r, sd, 'sync', '--dry-run')[0] == 0 and cas.cleared_links(sd, tuple(cas.backups(sd)))[0][S['22222222']]

    # first install on 0.1.5: nothing was cleared, so the first backup holds live links, not old ones
    r, sd = os.path.join(tmp, 'first', 'Claude', 'claude-code-sessions'), os.path.join(tmp, 'first', 'state')
    session(r, A, '11111111', t0, title='x', lastActivityAt=100, bridgeSessionIds=['session_01AAAA1'])
    session(r, B, '11111111', t0, title='x', lastActivityAt=200, bridgeSessionIds=['session_01BBBB1'])
    assert run(r, sd)[0] == 0 and len(cas.backups(sd)) == 1
    forget(sd)
    assert cas.cleared_links(sd, tuple(cas.backups(sd))) == ({}, {})
    assert ' plan(' not in inspect.getsource(cas.main), 'main() plans only through plan_now(), or the cleared links are lost for good'

    # ── sessions started from the phone: the app finds them only through remoteControlSpawn ──
    def spawn(i, **kw):
        return {'ccrSessionId': i, 'folder': '/x', 'rcChild': False, 'createdByProgram': False, **kw}

    def phone(name, upto='0.1.4', known=True):
        """An account pair as `upto` left it. 1 and 2 were started from A's phone; 3 is an ordinary session."""
        r, sd = os.path.join(tmp, name, 'Claude', 'claude-code-sessions'), os.path.join(tmp, name, 'state')
        for x in (A, B):   # 0.1.4 copied the fields to every account
            for k, i in (('11111111', 'cse_01AAAAp1'), ('22222222', 'cse_01AAAAp2')):
                session(r, x, k, t0, title=f'phone {k[0]}', createdAt=1000, lastActivityAt=100, bridgeSessionIds=[i], remoteControlSpawn=spawn(i))
            session(r, x, '33333333', t0, title='plain', lastActivityAt=100)
        assert run(r, sd)[0] == 0
        st = cas.load_state(sd)
        for k in ('remote_local', 'old_links', 'old_spawns', 'owners'):
            del st[k]
        cas.save_state(sd, st)
        if upto != '0.1.4':   # 0.1.5 and 0.1.6 cleared the fields and kept no note of remoteControlSpawn
            assert run(r, sd)[0] == 0 and not any(set(get(r, x, J[k])) & set(cas.REMOTE_LOCAL) for x in (A, B) for k in ('11111111', '22222222'))
            st = cas.load_state(sd)
            for k in ('old_spawns', 'owners') + (('old_links',) if upto == '0.1.5' else ()):
                del st[k]
            cas.save_state(sd, st)
        if known:   # a link made in A since, so A's IDs are known
            put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn']})
        return r, sd, lambda x, k: {f: v for f, v in (get(r, x, f'local_{uid(k)}.json') or {}).items() if f in cas.REMOTE_LOCAL}

    def bound_to(r, x, i):   # as the app looks it up: the local session that gets a message from the phone
        d = os.path.dirname(path(r, x, 'x'))
        all_ = [json.load(open(os.path.join(d, n), encoding='utf-8')) for n in sorted(os.listdir(d)) if n.startswith('local_')]
        return [s['sessionId'] for s in all_ if cas.spawn_id(s.get('remoteControlSpawn')) == cas.bare(i)]

    def later():
        return int(time.time() * 1000) + 5000

    phone1 = {'bridgeSessionIds': ['cse_01AAAAp1'], 'remoteControlSpawn': spawn('cse_01AAAAp1')}
    for upto in ('0.1.5', '0.1.6'):
        r, sd, of = phone('phone-' + upto, upto)
        assert bound_to(r, A, 'cse_01AAAAp1') == [], 'the clearing broke it'
        before = snap(r)
        rc, out = run(r, sd)
        assert rc == 0 and '2 session(s) started from the phone' in out and '--relink' not in out, out
        assert of(A, '11111111') == phone1 and bound_to(r, A, 'cse_01AAAAp2') == [S['22222222']], of(A, '11111111')
        assert not of(B, '11111111') and not of(B, '22222222'), 'never in the other account'
        p = cas.plan_now(r, sd)
        assert not p['writes'] and not p['notes'], p['notes']
        assert run(r, sd, 'restore')[0] == 0 and snap(r) == before

    r, sd, of = phone('phone-unknown', '0.1.6', known=False)
    p = cas.plan_now(r, sd)
    assert not p['writes'] and p['state']['old_spawns'].keys() == {S['11111111'], S['22222222']}, 'not sure whose yet: kept for later'
    cas.save_state(sd, p['state'])
    for b in cas.backups(sd):
        shutil.rmtree(os.path.join(sd, 'backups', b))
    put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn']})
    assert run(r, sd)[0] == 0 and of(A, '11111111') == phone1, 'also when the backups are gone by then'

    # the app opened a second session for 1's messages and it has another name now, and Remote Control was turned on by hand in 2
    r, sd, of = phone('phone-second', '0.1.6', known=False)
    twin = {'bridgeSessionIds': ['cse_01AAAAp1'], 'remoteControlSpawn': spawn('cse_01AAAAp1'), 'pinCopyId': 'cse_01AAAAp1'}
    session(r, A, '55555555', t0 + 9, title='second', lastActivityAt=900, completedTurns=1, **twin)
    put(r, A, J['22222222'], {**get(r, A, J['22222222']), 'bridgeSessionIds': ['session_01AAAAy'], 'remoteControlUserEnabled': True, 'cloudSpawnedTasks': ['t']})
    rc, out = run(r, sd)
    assert rc == 0 and '"phone 1", "phone 2"' in out and 'cdswap sync --relink' in out, out
    assert of(A, '55555555') == twin and not of(A, '11111111') and 'remoteControlSpawn' not in of(A, '22222222'), 'only the user can say which one to keep'
    assert not of(B, '55555555') and get(r, B, J['55555555'])['title'] == 'second'
    assert not cas.plan_now(r, sd)['writes'], 'a switch and the UI never take the messages away from the second session'
    before = snap(r)
    assert run(r, sd, 'sync', '--relink', '--dry-run')[0] == 0 and snap(r) == before
    rc, out = run(r, sd, 'sync', '--relink')
    assert rc == 0 and '2 session(s) started from the phone' in out and 'old cloud copies' not in out, 'both were listed already: ' + out
    assert of(A, '11111111') == phone1 and bound_to(r, A, 'cse_01AAAAp1') == [S['11111111']], 'exactly one session gets the messages: the original'
    assert of(A, '22222222') == {'bridgeSessionIds': ['session_01AAAAy', 'cse_01AAAAp2'], 'remoteControlSpawn': spawn('cse_01AAAAp2'), 'cloudSpawnedTasks': ['t']}, of(A, '22222222')
    d = get(r, A, J['55555555'])
    assert d['completedTurns'] == 1 and d['title'] == 'second' and of(A, '55555555') == {'bridgeSessionIds': []}, 'the second one stays, as an ordinary session'
    assert not cas.plan_now(r, sd)['writes'] and not cas.plan_now(r, sd, True)['writes'] and not cas.plan_now(r, sd)['notes']
    assert run(r, sd, 'restore')[0] == 0 and snap(r) == before

    real_state = (cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs, os.environ.pop('CLAUDECODE', None))
    try:   # the same with the app open: cdswap plans again after quitting it
        cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere = r, os.path.join(tmp, 'no-projects'), lambda: True, lambda: False
        cas.do_quit, cas.open_app, cas.win_app_procs = lambda: True, lambda: None, lambda: []
        with redirect_stdout(io.StringIO()):
            assert cas.main(['sync', '--relink', '-y', '--root', r, '--state', sd]) == 0
        assert of(A, '11111111') == phone1 and of(A, '55555555') == {'bridgeSessionIds': []}
    finally:
        cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs = real_state[:7]
        if real_state[7] is not None:
            os.environ['CLAUDECODE'] = real_state[7]

    # nothing but the second session shows whose the phone's conversation is
    r, sd, of = phone('phone-only', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='second', lastActivityAt=900, **twin)
    assert run(r, sd)[0] == 0 and not of(A, '11111111') and of(A, '22222222')['remoteControlSpawn'] == spawn('cse_01AAAAp2')
    assert run(r, sd, 'sync', '--relink')[0] == 0 and of(A, '11111111') == phone1 and not of(B, '11111111')
    cas.save_state(sd, {})
    assert cas.plan_now(r, sd)['state']['old_spawns'].keys() == {S['11111111'], S['22222222']}, 'read from the backups again when the state is lost'

    # deleted in A and still used in B: never cleared, so B still has A's marker. It must not teach that A's IDs are B's
    r, sd, of = phone('phone-conflict', known=False)
    os.remove(path(r, A, J['11111111']))
    put(r, A, 'deleted_' + uid('11111111'), 150)
    put(r, B, J['11111111'], {**get(r, B, J['11111111']), 'lastActivityAt': 200})
    assert run(r, sd)[0] == 0 and of(B, '11111111') == phone1
    os.remove(path(r, A, 'deleted_' + uid('11111111')))
    p = cas.plan_now(r, sd)
    assert p['owner'] == {} and not set(p['final'][uid(B)][S['22222222']]) & set(cas.REMOTE_LOCAL), p['owner']

    # the original is gone, or its links have a format we don't know: the second session keeps the messages
    for change in ('deleted', 'odd', 'two accounts'):
        r, sd, of = phone('phone-' + change, '0.1.6', known=False)
        session(r, A, '55555555', t0 + 9, title='second', lastActivityAt=900, **twin)
        if change == 'deleted':
            os.remove(path(r, A, J['11111111']))
            put(r, A, 'deleted_' + uid('11111111'), 9999)
        elif change == 'odd':
            put(r, A, J['11111111'], {**get(r, A, J['11111111']), 'bridgeSessionIds': [{'id': 1}]})
        else:
            put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'bridgeSessionIds': ['session_01AAAAz']})
        assert run(r, sd, 'sync', '--relink')[0] == 0 and of(A, '55555555') == twin and bound_to(r, A, 'cse_01AAAAp1') == [S['55555555']], change

    # the clearing hit the second session too (it was undone or interrupted, then run again): the oldest one is the original, whatever its name
    for second in ('00000000', '55555555'):
        for extra in ((), ('--relink',)):
            r, sd, of = phone('phone-same' + second + ''.join(extra), known=False)
            for x in (A, B):
                session(r, x, second, t0, title='second', createdAt=2000, lastActivityAt=900, **twin)
            assert run(r, sd)[0] == 0 and not of(A, '11111111') and not of(A, second) and len(cas.load_state(sd)['old_spawns']) == 3
            put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn']})
            rc, out = run(r, sd, 'sync', *extra)
            assert rc == 0 and bound_to(r, A, 'cse_01AAAAp1') == [S['11111111']] and '--relink' not in out, (second, extra, out)
            p = cas.plan_now(r, sd, bool(extra))
            assert not p['writes'] and not p['notes'], (second, extra, p['notes'])

    # the backup from before the clearing is gone: the second session still has the marker
    r, sd, of = phone('phone-rotated', '0.1.6', known=False)
    for b in cas.backups(sd):
        shutil.rmtree(os.path.join(sd, 'backups', b))
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
    rc, out = run(r, sd)
    assert rc == 0 and '"phone 1"' in out and '"phone 2"' not in out and '--relink' in out and cas.load_state(sd)['old_spawns'] == {}, out
    assert run(r, sd, 'sync', '--relink')[0] == 0 and of(A, '11111111') == phone1 and of(A, '55555555') == {'bridgeSessionIds': []}
    p = cas.plan_now(r, sd)
    assert not p['writes'] and not p['notes'] and p['relink'] == 0, p['notes']

    # the user deletes the second session instead: what it showed is remembered, so the original gets its messages back
    r, sd, of = phone('phone-gone', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
    assert run(r, sd)[0] == 0 and not of(A, '11111111')
    os.remove(path(r, A, J['55555555']))
    put(r, A, 'deleted_' + uid('55555555'), later())
    rc, out = run(r, sd)
    assert rc == 0 and of(A, '11111111') == phone1 and not of(B, '11111111') and '1 session(s) started from the phone' in out, out

    # B has a copy of A's link (0.1.4's first sync was interrupted): nobody's while it lasts, but that isn't remembered
    r, sd, of = phone('phone-mixup', '0.1.6')
    put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'bridgeSessionIds': ['session_01AAAAz']})
    assert run(r, sd)[0] == 0 and not of(A, '11111111') and not of(B, '11111111') and '01AAAA' not in cas.load_state(sd)['owners']
    put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'bridgeSessionIds': []})
    assert run(r, sd)[0] == 0 and of(A, '11111111') == phone1 and not of(B, '11111111')
    assert cas.load_state(sd)['owners']['01AAAA'] == uid(A)
    put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'bridgeSessionIds': ['session_01AAAAz']})
    assert run(r, sd)[0] == 0 and cas.load_state(sd)['owners']['01AAAA'] == uid(A), 'a mix-up does not erase what was certain'

    # --relink stops halfway: the marker is never nowhere, the next sync says so, and --relink finishes it
    for second in ('00000000', '55555555'):
        for backed in (True, False):
            for stop in (1, 2, 3):
                r, sd, of = phone(f'phone-stop{second}{backed}{stop}', '0.1.6', known=False)
                if not backed:
                    for b in cas.backups(sd):
                        shutil.rmtree(os.path.join(sd, 'backups', b))
                session(r, A, second, t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
                real, left = cas.atomic_write, [stop]

                def stops(p_, *a):
                    if os.path.basename(p_).startswith('local_'):
                        left[0] -= 1
                        if left[0] < 0:
                            raise OSError('held by another program')
                    return real(p_, *a)
                cas.atomic_write = stops
                try:
                    with redirect_stderr(io.StringIO()):
                        stopped = run(r, sd, 'sync', '--relink')[0]
                finally:
                    cas.atomic_write = real
                assert bound_to(r, A, 'cse_01AAAAp1'), (second, backed, stop)
                rc, out = run(r, sd)
                assert rc == 0 and ('run: cdswap sync --relink' in out) == (stopped != 0), (second, backed, stop, stopped, out)
                rc, out = run(r, sd, 'sync', '--relink')
                assert rc == 0 and bound_to(r, A, 'cse_01AAAAp1') == [S['11111111']] and of(A, second) == {'bridgeSessionIds': []}, (second, backed, stop, out)
                p = cas.plan_now(r, sd)
                assert not p['writes'] and not p['notes'], (second, backed, stop, p['notes'])

    # B had opened its copy, so the app marked it as detached, and the clearing (or 0.1.4) took that one: it comes back without the mark
    r, sd, of = phone('phone-detached', '0.1.6')
    st = cas.load_state(sd)
    cas.save_state(sd, {**st, 'old_spawns': {k: {**v, 'detachedAt': 5} for k, v in cas.cleared_links(sd, tuple(cas.backups(sd)))[1].items()}})
    assert run(r, sd)[0] == 0 and of(A, '11111111') == phone1, of(A, '11111111')
    r, sd, of = phone('phone-detached2', '0.1.6', known=False)
    for b in cas.backups(sd):
        shutil.rmtree(os.path.join(sd, 'backups', b))
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900,
            bridgeSessionIds=['cse_01AAAAp1'], remoteControlSpawn={**spawn('cse_01AAAAp1'), 'detachedAt': 5})
    assert run(r, sd, 'sync', '--relink')[0] == 0 and of(A, '11111111') == phone1, of(A, '11111111')

    # what the account set itself since the clearing stays when the marker comes back
    r, sd, of = phone('phone-own', '0.1.6')
    mine = {'remoteControlUserEnabled': False, 'cloudSpawnedTasks': ['t'], 'envScopeId': 'e'}
    put(r, A, J['11111111'], {**get(r, A, J['11111111']), **mine})
    assert run(r, sd)[0] == 0 and of(A, '11111111') == {**phone1, **mine}, of(A, '11111111')

    # the clearing is still to come and there is a second session already: one run is enough, and only --relink moves anything
    for extra in ((), ('--relink',)):
        r, sd, of = phone('phone-both' + ''.join(extra), known=False)
        session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
        rc, out = run(r, sd, 'sync', *extra)
        assert rc == 0 and bound_to(r, A, 'cse_01AAAAp1') == [S['11111111' if extra else '55555555']] and ('run: cdswap sync --relink' in out) == (not extra), out
        assert bound_to(r, A, 'cse_01AAAAp2') == [S['22222222']] and not cas.plan_now(r, sd, bool(extra))['writes'], extra

    # the second session was deleted in B and is still used in A: it is left alone, so it keeps the messages
    r, sd, of = phone('phone-left', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=200, **twin)
    assert run(r, sd)[0] == 0
    os.remove(path(r, B, J['55555555']))
    put(r, B, 'deleted_' + uid('55555555'), 300)
    put(r, A, J['55555555'], {**get(r, A, J['55555555']), 'lastActivityAt': 400})
    put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn']})
    for extra in ((), ('--relink',)):
        rc, out = run(r, sd, 'sync', *extra)
        assert rc == 0 and bound_to(r, A, 'cse_01AAAAp1') == [S['55555555']] and 'run: cdswap sync --relink' not in out, (extra, out)

    # deleted in A and used on in B before the clearing, and A's deletion marker is gone: old, although no sync has recorded it
    r, sd, of = phone('phone-unrecorded', known=False)
    os.remove(path(r, A, J['11111111']))
    st = cas.load_state(sd)
    del st['sessions'][S['11111111']]
    cas.save_state(sd, st)
    assert run(r, sd)[0] == 0 and not any(of(x, k) for x in (A, B) for k in ('11111111', '22222222')), "A's links must not become B's"

    # a session made since the last sync is in one account only, so its links are that account's own: the clearing leaves it alone
    r, sd, of = phone('phone-fresh', known=False)
    new = {'bridgeSessionIds': ['cse_01AAAAp6'], 'remoteControlSpawn': spawn('cse_01AAAAp6'), 'remoteControlUserEnabled': True}
    session(r, A, '66666666', t0, title='new', createdAt=later(), lastActivityAt=100, **new)
    rc, out = run(r, sd)
    assert rc == 0 and of(A, '66666666') == new and not of(B, '66666666'), of(A, '66666666')
    assert '2 session(s) started from the phone' in out and 'clearing the cloud links' not in out, 'no advice to turn on what works again'
    assert of(A, '11111111') == phone1 and of(A, '22222222')['remoteControlSpawn'] == spawn('cse_01AAAAp2') and not of(B, '11111111'), 'and it shows whose the old ones are'
    assert not cas.plan_now(r, sd)['writes'] and not cas.plan_now(r, sd)['notes']
    r, sd, of = phone('phone-clear', known=False)
    rc, out = run(r, sd)
    assert rc == 0 and not of(A, '11111111') and cas.load_state(sd)['old_spawns'] == {S['11111111']: spawn('cse_01AAAAp1'), S['22222222']: spawn('cse_01AAAAp2')}
    # the first sync after 0.1.4 stops halfway or is restored, then runs again: a session made since 0.1.4's last sync still keeps its links
    for how in ('stopped', 'restored'):
        r, sd, of = phone('phone-again' + how, known=False)
        session(r, A, '00000000', t0, title='new', createdAt=later(), lastActivityAt=100, **new)
        if how == 'restored':
            cas.save_state(sd, {**cas.load_state(sd), 'synced_at': time.time() - 60})
            session(r, A, '00000000', t0, title='new', createdAt=int(time.time() * 1000) - 30000, lastActivityAt=100, **new)
            assert run(r, sd)[0] == 0 and of(A, '00000000') == new and run(r, sd, 'restore')[0] == 0
        else:
            real, left = cas.atomic_write, [1]

            def stops(p_, *a):
                if os.path.basename(p_).startswith('local_'):
                    left[0] -= 1
                    if left[0] < 0:
                        raise OSError('held by another program')
                return real(p_, *a)
            cas.atomic_write = stops
            try:
                with redirect_stderr(io.StringIO()):
                    assert run(r, sd)[0] == 3 and get(r, B, f'local_{uid("00000000")}.json')
            finally:
                cas.atomic_write = real
        assert run(r, sd)[0] == 0 and of(A, '00000000') == new and not of(B, '00000000'), (how, of(A, '00000000'))

    # an older backup of 0.1.4 was restored: by its date B's session looks new, but a backup shows that the link was copied from A
    r, sd, of = phone('phone-older', known=False)
    st = cas.load_state(sd)
    session(r, B, '66666666', t0, title='new', createdAt=later(), lastActivityAt=100, **new)
    b = os.path.join(sd, 'backups', '20200101-000000')
    os.makedirs(os.path.join(b, 'files'))
    rel = os.path.relpath(path(r, A, f'local_{uid("66666666")}.json'), os.path.dirname(r))
    os.makedirs(os.path.dirname(os.path.join(b, 'files', rel)))
    shutil.copy2(path(r, B, f'local_{uid("66666666")}.json'), os.path.join(b, 'files', rel))
    with open(os.path.join(b, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump({'base': os.path.dirname(r), 'created': [], 'saved': [rel], 'state': st}, f)
    assert run(r, sd)[0] == 0 and not of(A, '66666666') and not of(B, '66666666'), of(B, '66666666')

    # made after the last sync by its date, but in both accounts: the clock was wrong, so nobody knows whose the links are
    r, sd, of = phone('phone-clock', known=False)
    for x in (A, B):
        session(r, x, '66666666', t0, title='new', createdAt=later(), lastActivityAt=100, **new)
    assert run(r, sd)[0] == 0 and not of(A, '66666666') and not of(B, '66666666')

    # the original had a second link as well, and both are with other sessions now: it gets back the one it was started with
    r, sd, of = phone('phone-two', '0.1.6', known=False)
    st = cas.load_state(sd)
    st['old_links'][S['11111111']].insert(0, 'cse_01AAAAa0')
    cas.save_state(sd, st)
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
    session(r, A, '66666666', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, bridgeSessionIds=['cse_01AAAAa0'], remoteControlSpawn=spawn('cse_01AAAAa0'))
    assert run(r, sd, 'sync', '--relink')[0] == 0 and of(A, '11111111') == phone1
    assert of(A, '55555555') == {'bridgeSessionIds': []} and bound_to(r, A, 'cse_01AAAAa0') == [f'local_{uid("66666666")}'], of(A, '66666666')

    # deleted in A and used on in B, with a marker that its list of links doesn't have: it still teaches nothing
    r, sd, of = phone('phone-odd-left', known=False)
    os.remove(path(r, A, J['11111111']))
    put(r, A, 'deleted_' + uid('11111111'), 150)
    put(r, B, J['11111111'], {**get(r, B, J['11111111']), 'lastActivityAt': 200, 'bridgeSessionIds': []})
    assert run(r, sd)[0] == 0 and run(r, sd)[0] == 0 and not of(B, '22222222'), of(B, '22222222')

    # an empty ID is nobody's
    r, sd, of = phone('phone-empty', '0.1.6', known=False)
    cas.save_state(sd, {**cas.load_state(sd), 'old_links': {S['33333333']: ['cse_01AAAAn0']}, 'old_spawns': {}})
    put(r, A, J['22222222'], {**get(r, A, J['22222222']), 'bridgeSessionIds': ['']})
    for extra in ((), ('--relink',)):
        assert run(r, sd, 'sync', *extra)[0] == 0 and not of(A, '33333333').get('remoteControlSpawn')

    # a damaged field is no reason to stop
    r, sd, of = phone('phone-damaged', '0.1.6', known=False)
    for bad in (None, 'x', {}, {'ccrSessionId': 5}, []):
        put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'remoteControlSpawn': bad})
        assert cas.plan_now(r, sd)['state']['old_spawns'] and cas.plan_now(r, sd, True)['final'][uid(A)][S['33333333']]['remoteControlSpawn'] == bad

    # ── the same session started from the phone in several accounts: they all use the oldest one ──
    def many(name, titles=('work',) * 4, folders=('/x',) * 4, extra=({},) * 4):
        """Four accounts; each started a session from its own phone, one after the other. All are synced; nobody has another one's marker."""
        r, sd = os.path.join(tmp, name, 'Claude', 'claude-code-sessions'), os.path.join(tmp, name, 'state')
        for n, x in enumerate((A, B, C, D)):
            i = f'cse_01{x[0].upper() * 4}j'
            session(r, x, str(n + 1) * 8, t0 + n, title=titles[n], createdAt=1000 + n, lastActivityAt=100 + n, **{'bridgeSessionIds': [i], 'remoteControlSpawn': spawn(i, folder=folders[n]), **extra[n]})
        return r, sd, lambda x, k: {f: v for f, v in (get(r, x, f'local_{uid(k)}.json') or {}).items() if f in cas.REMOTE_LOCAL}

    def named(r, title='work'):   # after a sync: the four get one name, in every account
        for x in (A, B, C, D):
            for k in ('11111111', '22222222', '33333333', '44444444'):
                put(r, x, J[k], {**get(r, x, J[k]), 'title': title or 'work ' + k[0]})

    def delete_first(r, *where):
        for x in where:
            os.remove(path(r, x, J['11111111']))
            put(r, x, 'deleted_' + uid('11111111'), later())

    apart = ('work 1', 'work 2', 'work 3', 'work 4')

    def heard(r):   # {account: the sessions its phone's messages reach}
        return [bound_to(r, x, f'cse_01{x[0].upper() * 4}j') for x in (A, B, C, D)]

    first, alone = S['11111111'], [[S[k]] for k in ('11111111', '22222222', '33333333', '44444444')]
    r, sd, of = many('join')
    before = snap(r)
    rc, out = run(r, sd, 'sync', '--dry-run')
    assert rc == 0 and snap(r) == before and '3 more phone session(s)' in out and out.count('"work"') == 1 and '--relink' not in out, out
    assert cas.plan_now(r, sd)['joins'] == '"work"'   # the UI names them before the user presses y
    rc, out = run(r, sd)
    assert rc == 0 and heard(r) == [[first]] * 4 and '3 more phone session(s)' in out and 'get their messages again' not in out, out
    for x in (A, B, C, D):
        i = f'cse_01{x[0].upper() * 4}j'
        assert of(x, '11111111') == {'bridgeSessionIds': [i], 'remoteControlSpawn': spawn(i)}, 'each account keeps its own cloud session'
        assert not any('remoteControlSpawn' in of(x, k) for k in ('22222222', '33333333', '44444444')) and get(r, x, J['44444444'])['title'] == 'work', 'the others stay'
    for again in (False, True):
        p = cas.plan_now(r, sd, again)
        assert not p['writes'] and not p['notes'] and not p['moved'], p['notes']
    for x in (A, B, C, D):
        put(r, x, J['11111111'], {**get(r, x, J['11111111']), 'title': 'work, all of it'})
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4 and not cas.plan_now(r, sd)['writes'], 'the shared one can get a new name'
    for k, new in (('22222222', 'work, all of it'), ('11111111', 'work, still')):   # both get the same new name, one after the other, and then the shared one another
        put(r, A, J[k], {**get(r, A, J[k]), 'title': new, 'lastActivityAt': later()})
        assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4 and not cas.plan_now(r, sd)['writes'], k
    # they are not the same after all: the user gives one a new name, however many syncs later, and its phone goes back to it
    put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'title': 'mine', 'lastActivityAt': later()})
    rc, out = run(r, sd)
    assert rc == 0 and heard(r) == [[first], [first], alone[2], [first]] and '1 session(s) started from the phone' in out and '--relink' not in out, out
    assert of(C, '33333333') == {'bridgeSessionIds': ['cse_01CCCCj'], 'remoteControlSpawn': spawn('cse_01CCCCj')} and of(C, '11111111') == {'bridgeSessionIds': []}, of(C, '11111111')
    for again in (False, True):
        p = cas.plan_now(r, sd, again)
        assert not p['writes'] and not p['notes'] and not p['moved'] and set(p['state']['joined']) == {'01BBBBj', '01DDDDj'}, p['notes']
    put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'title': 'work, still', 'lastActivityAt': later()})
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4, 'and the same name again joins them again'
    st = cas.load_state(sd)   # written by a version that didn't keep the name
    cas.save_state(sd, {**st, 'joined': {x: {k: v for k, v in j.items() if k != 'name'} for x, j in st['joined'].items()}})
    p = cas.plan_now(r, sd)
    assert not p['writes'] and p['state']['joined'] == st['joined'], p['state']['joined']
    cas.save_state(sd, st)
    # the link was turned on by hand in the one that gets another name, while it was joined: the phone's one still comes back
    put(r, B, J['22222222'], {**get(r, B, J['22222222']), 'bridgeSessionIds': ['session_01BBBBh'], 'title': 'mine', 'lastActivityAt': later()})
    rc, out = run(r, sd)
    assert rc == 0 and heard(r) == [[first], alone[1], [first], [first]] and '--relink' not in out, out
    # they only happened to have the same name: undo the sync, give them other names, and they stay apart
    r, sd, of = many('join-undo', titles=apart)
    assert run(r, sd)[0] == 0 and heard(r) == alone
    named(r)
    before = snap(r)
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4
    assert run(r, sd, 'restore')[0] == 0 and snap(r) == before
    named(r, None)
    assert run(r, sd)[0] == 0 and heard(r) == alone and not cas.plan_now(r, sd)['writes']

    # one more account later; the title is what the user sees now, whoever changed it
    r, sd, of = many('join-later', titles=('work', 'work ', 'work', 'other'))
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 3 + alone[3:]
    put(r, D, J['44444444'], {**get(r, D, J['44444444']), 'title': 'work', 'lastActivityAt': 999})
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4

    # not the same: another folder, archived, started by a program, no title; and a session that nobody started from the phone
    for n, (kw, want) in enumerate([({'folders': ('/x', '/y', '/x', '/x')}, 1), ({'extra': ({}, {'isArchived': True}, {}, {})}, 1), ({'titles': ('work', '', 'work', 'work')}, 1),
                                    ({'extra': ({}, {'remoteControlSpawn': spawn('cse_01BBBBj', rcChild=True)}, {}, {})}, 1),
                                    ({'extra': ({}, {'remoteControlSpawn': spawn('cse_01BBBBj', createdByProgram=True)}, {}, {})}, 1),
                                    ({'extra': ({}, {'remoteControlSpawn': spawn('cse_01BBBBj', projectThreadChild=True)}, {}, {})}, 1)]):
        r, sd, of = many(f'join-not{n}', **kw)
        assert run(r, sd)[0] == 0 and heard(r) == [[first], alone[want], [first], [first]], (n, heard(r))
    r, sd, of = many('join-untitled', titles=('', '', 'work', 'work'))
    assert run(r, sd)[0] == 0 and heard(r) == [*alone[:3], alone[2]]
    r, sd, of = many('join-mixup', titles=('work', 'work', 'c', 'd'))   # A has an ID that starts like B's: whose they are is unclear, so nothing is moved
    put(r, A, J['11111111'], {**get(r, A, J['11111111']), 'bridgeSessionIds': ['cse_01BBBBz', 'cse_01AAAAj']})
    assert not cas.plan_now(r, sd)['moved'] and run(r, sd)[0] == 0 and heard(r) == alone and cas.load_state(sd)['joined'] == {}, heard(r)
    r, sd, of = many('join-plain')
    d = get(r, A, J['11111111'])
    put(r, A, J['11111111'], {k: v for k, v in d.items() if k not in cas.REMOTE_LOCAL})
    assert run(r, sd)[0] == 0 and heard(r) == [[], alone[1], alone[1], alone[1]], 'the oldest one that was started from a phone'

    # an account can have only one per session: the second one stays as it is, and the note says so
    r, sd, of = many('join-two')
    session(r, B, '55555555', t0, title='work', createdAt=2000, lastActivityAt=1, bridgeSessionIds=['cse_01BBBBk'], remoteControlSpawn=spawn('cse_01BBBBk'))
    rc, out = run(r, sd)
    assert rc == 0 and heard(r) == [[first]] * 4 and bound_to(r, B, 'cse_01BBBBk') == [S['55555555']] and 'not every phone session named "work"' in out, out
    p = cas.plan_now(r, sd)
    assert not p['writes'] and not p['notes'] and '01BBBBk' not in p['state']['joined'], 'and the next sync does not go on about it'
    session(r, B, '66666666', t0, title='work', createdAt=2001, lastActivityAt=2, bridgeSessionIds=['cse_01BBBBm'], remoteControlSpawn=spawn('cse_01BBBBm'))
    rc, out = run(r, sd)
    assert rc == 0 and 'not every phone session named "work"' in out and not cas.plan_now(r, sd)['notes'], 'a later one is mentioned too, once'
    # the shared session is deleted: B's own one goes back to the phone it was for, not to the second one's
    r, sd, of = many('join-two-gone')
    session(r, B, '55555555', t0, title='work', createdAt=2000, lastActivityAt=1, bridgeSessionIds=['cse_01BBBBa'], remoteControlSpawn=spawn('cse_01BBBBa'))
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4
    delete_first(r, A)
    assert run(r, sd)[0] == 0 and heard(r) == [[]] + [alone[1]] * 3 and bound_to(r, B, 'cse_01BBBBa') == [S['55555555']], heard(r)

    # the app opened a second session for a joined phone, under another name: only the user can say which one to keep
    r, sd, of = many('join-taken')
    assert run(r, sd)[0] == 0
    session(r, B, '55555555', t0, title='new', createdAt=later(), lastActivityAt=1, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
    put(r, B, J['11111111'], {k: v for k, v in get(r, B, J['11111111']).items() if k not in cas.REMOTE_LOCAL})
    rc, out = run(r, sd)
    assert rc == 0 and 'cdswap sync --relink' in out and heard(r)[1] == [S['55555555']], out
    # B starts one more with the first name: that one joins, and the one with the other name keeps its phone
    session(r, B, '66666666', t0, title='work', createdAt=later() + 1, lastActivityAt=2, bridgeSessionIds=['cse_01BBBBz'], remoteControlSpawn=spawn('cse_01BBBBz'))
    rc, out = run(r, sd)
    assert rc == 0 and bound_to(r, B, 'cse_01BBBBz') == [first] and heard(r)[1] == [S['55555555']] and '--relink' not in out and not cas.plan_now(r, sd)['notes'], out
    r, sd, of = many('join-taken-2')
    assert run(r, sd)[0] == 0
    session(r, B, '55555555', t0, title='new', createdAt=later(), lastActivityAt=1, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
    put(r, B, J['11111111'], {k: v for k, v in get(r, B, J['11111111']).items() if k not in cas.REMOTE_LOCAL})
    assert run(r, sd, 'sync', '--relink')[0] == 0 and heard(r) == [[first]] * 4

    # Remote Control was turned on by hand in the oldest one before: that link goes, the phone's one comes
    r, sd, of = many('join-hand', titles=apart)
    assert run(r, sd)[0] == 0
    put(r, B, J['11111111'], {**get(r, B, J['11111111']), 'bridgeSessionIds': ['session_01BBBBh'], 'remoteControlUserEnabled': True})
    named(r)
    rc, out = run(r, sd)
    assert rc == 0 and heard(r) == [[first]] * 4 and 'is replaced by the one from the phone' in out and '--relink' not in out, out
    assert of(B, '11111111') == {'bridgeSessionIds': ['session_01BBBBh', 'cse_01BBBBj'], 'remoteControlSpawn': spawn('cse_01BBBBj')}, of(B, '11111111')
    # both were there at the last sync, or there was none: which link is the later one is unknown, so the one in use stays until the user says so
    for known in (False, True):
        r, sd, of = many(f'join-hand-{known}')
        if known:
            assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4
            st = cas.load_state(sd)
            cas.save_state(sd, {**st, 'joined': {}})   # as after an update from a version that joined nothing
            put(r, B, J['22222222'], {**get(r, B, J['22222222']), 'bridgeSessionIds': ['cse_01BBBBj'], 'remoteControlSpawn': spawn('cse_01BBBBj')})
        hand = {'bridgeSessionIds': ['session_01BBBBh'], 'remoteControlUserEnabled': True}
        put(r, B, J['11111111'], {**{k: v for k, v in get(r, A, J['11111111']).items() if k not in cas.REMOTE_LOCAL}, **hand})
        for again in range(2):
            rc, out = run(r, sd)
            assert rc == 0 and heard(r) == [[first], alone[1], [first], [first]] and of(B, '11111111') == hand and 'already has a Remote Control link' in out and 'not every' not in out, out
        p = cas.plan_now(r, sd)
        assert not p['writes'] and p['relink'] == 1 and not p['moved'] and '01BBBBj' not in p['state']['joined']
        assert run(r, sd, 'sync', '--relink')[0] == 0 and heard(r) == [[first]] * 4 and not cas.plan_now(r, sd)['notes']
    # the shared session is deleted and the phone's own one has such a link: only the user can say, and what the advice says works, also later
    r, sd, of = many('join-hand-home', titles=('work', 'work', 'c', 'd'))
    assert run(r, sd)[0] == 0 and heard(r)[1] == [first]
    put(r, B, J['22222222'], {**get(r, B, J['22222222']), 'bridgeSessionIds': ['session_01BBBBh'], 'remoteControlUserEnabled': True})
    delete_first(r, A)
    for again in range(2):
        rc, out = run(r, sd)
        assert rc == 0 and heard(r)[1] == [] and 'cdswap sync --relink' in out, out
    assert run(r, sd, 'sync', '--relink')[0] == 0 and heard(r)[1] == alone[1] and cas.load_state(sd)['joined'] == {} and not cas.plan_now(r, sd)['notes']
    # stopped halfway, and then the session that should let go got another name: the marker is there twice, and nothing else knows about it
    r, sd, of = many('join-twice', titles=('work', 'mine', 'c', 'd'))
    assert run(r, sd)[0] == 0
    put(r, B, J['11111111'], {**get(r, B, J['11111111']), 'bridgeSessionIds': ['cse_01BBBBj'], 'remoteControlSpawn': spawn('cse_01BBBBj')})
    rc, out = run(r, sd)
    assert rc == 0 and len(heard(r)[1]) == 2 and 'cdswap sync --relink' in out, out
    assert run(r, sd, 'sync', '--relink')[0] == 0 and heard(r)[1] == [first] and not cas.plan_now(r, sd)['notes']
    # after an update from 0.1.6, the second session of a cleared one has another name, and the account starts one more with the first name
    r, sd, of = phone('join-third', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='invoices', createdAt=later(), lastActivityAt=900, **twin)
    session(r, A, '44444444', t0 + 9, title='phone 1', createdAt=later() + 1, lastActivityAt=901, bridgeSessionIds=['cse_01AAAAk'], remoteControlSpawn=spawn('cse_01AAAAk'))
    rc, out = run(r, sd)
    assert rc == 0 and 'cdswap sync --relink' in out and 'not every phone session' in out, out
    assert bound_to(r, A, 'cse_01AAAAp1') == [S['55555555']] and bound_to(r, A, 'cse_01AAAAk') == [S['44444444']] and cas.load_state(sd)['joined'] == {}
    # the shared session is deleted and the next one has such a link: every phone still has a place to go
    r, sd, of = many('join-hand-gone')
    assert run(r, sd)[0] == 0
    put(r, C, J['22222222'], {**get(r, C, J['22222222']), 'bridgeSessionIds': ['session_01CCCCh'], 'remoteControlUserEnabled': True})
    delete_first(r, A)
    assert run(r, sd)[0] == 0 and heard(r) == [[]] + [alone[1]] * 3, heard(r)

    # after an update from 0.1.6: A's phone session was cleared and taken over by a second one, and B has its own. One sync does it all
    r, sd, of = phone('join-old', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='phone 1', createdAt=later(), lastActivityAt=900, **twin)
    session(r, B, '44444444', t0 + 9, title='phone 1', createdAt=later() + 1, lastActivityAt=901, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
    rc, out = run(r, sd)
    assert rc == 0 and '--relink' not in out and bound_to(r, A, 'cse_01AAAAp1') == bound_to(r, B, 'cse_01BBBBj') == [first], out
    p = cas.plan_now(r, sd)
    assert not p['writes'] and not p['notes'], p['notes']

    # B's own one was cleared as well: what is remembered about it must not take the messages back
    r, sd, of = phone('join-both', known=False)
    for x in (A, B):
        session(r, x, '44444444', t0, title='phone 1', createdAt=3000, lastActivityAt=90, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
    assert run(r, sd)[0] == 0
    put(r, A, J['33333333'], {**get(r, A, J['33333333']), 'bridgeSessionIds': ['session_01AAAAn']})
    put(r, B, J['33333333'], {**get(r, B, J['33333333']), 'bridgeSessionIds': ['session_01BBBBn']})
    assert run(r, sd)[0] == 0 and bound_to(r, A, 'cse_01AAAAp1') == [first] and bound_to(r, B, 'cse_01BBBBj') == [S['44444444']]   # it gets its own back first
    assert run(r, sd)[0] == 0 and bound_to(r, B, 'cse_01BBBBj') == [first]
    for again in (False, True):
        p = cas.plan_now(r, sd, again)
        assert not p['writes'] and not p['notes'] and bound_to(r, B, 'cse_01BBBBj') == [first], p['notes']

    st = cas.load_state(sd)
    cas.save_state(sd, {**st, 'version': 0})   # also when the format of the state changes
    assert cas.plan_now(r, sd)['state']['joined']['01BBBBj']['to'] == first and not cas.plan_now(r, sd)['writes']
    cas.save_state(sd, st)
    for x in (A, B):   # deleted: B's phone goes back to the one it had
        os.remove(path(r, x, J['11111111']))
        put(r, x, 'deleted_' + uid('11111111'), later())
    assert run(r, sd)[0] == 0 and bound_to(r, B, 'cse_01BBBBj') == [S['44444444']]

    # the app opened a second session for the same phone, under the same name: the oldest one gets the messages back
    r, sd, of = phone('join-relink', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='phone 1', createdAt=later(), lastActivityAt=900, **twin)
    rc, out = run(r, sd)
    assert rc == 0 and bound_to(r, A, 'cse_01AAAAp1') == [first] and '--relink' not in out and not cas.plan_now(r, sd)['writes'], out

    # a preview exists for sync only: elsewhere --dry-run must not be ignored
    before = snap(r)
    for cmd in (('switch', 'b'), ('restore',), ('add',)):
        with redirect_stderr(io.StringIO()) as err:
            assert run(r, sd, *cmd, '--dry-run')[0] == 2 and 'works with sync only' in err.getvalue() and snap(r) == before, cmd

    # the same with the app open: cdswap plans again after quitting it
    r, sd, of = many('join-open')
    real_state = (cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs, os.environ.pop('CLAUDECODE', None))
    try:
        cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere = r, os.path.join(tmp, 'no-projects'), lambda: True, lambda: False
        cas.do_quit, cas.open_app, cas.win_app_procs = lambda: True, lambda: None, lambda: []
        with redirect_stdout(io.StringIO()):
            assert cas.main(['sync', '-y', '--root', r, '--state', sd]) == 0
        assert heard(r) == [[first]] * 4
    finally:
        cas.DEFAULT_ROOT, cas.PROJECTS, cas.app_running, cas.app_elsewhere, cas.do_quit, cas.open_app, cas.win_app_procs = real_state[:7]
        if real_state[7] is not None:
            os.environ['CLAUDECODE'] = real_state[7]

    # the shared session is deleted, in one account only: every other phone goes back to the session it had, not to a new empty one
    for title, want, said in ((None, alone[1:], ('3 session(s) started from the phone',)), ('work', [alone[1]] * 3, ('1 session(s) started from the phone', '2 more phone session(s)'))):
        r, sd, of = many(f'join-gone{title}')
        assert run(r, sd)[0] == 0
        named(r, title)
        st = cas.load_state(sd)
        cas.save_state(sd, {**st, 'version': 0})   # what is remembered survives a new state format
        assert cas.plan_now(r, sd)['state']['phones'] == st['phones'] and len(st['phones']['01BBBBj']) == 2
        delete_first(r, A)
        rc, out = run(r, sd)
        assert rc == 0 and heard(r) == [[], *want] and all(x in out for x in said) and get(r, B, J['11111111']) is None, out
        assert of(B, '22222222') == {'bridgeSessionIds': ['cse_01BBBBj'], 'remoteControlSpawn': spawn('cse_01BBBBj')}
        p = cas.plan_now(r, sd)
        assert not p['writes'] and not p['notes'] and set(cas.load_state(sd)['joined']) == ({'01CCCCj', '01DDDDj'} if title else set()), 'one sync does it all'
    # the shared one is gone and B's phone wrote before the next sync, so the app opened a new session: under another name B goes on there, without advice that does nothing
    for title, want in (('new', [S['55555555']]), ('work', alone[2])):
        r, sd, of = many('join-gone-' + title)
        assert run(r, sd)[0] == 0
        delete_first(r, A, B, C, D)
        session(r, B, '55555555', t0, title=title, createdAt=later(), lastActivityAt=1, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
        rc, out = run(r, sd)
        assert rc == 0 and heard(r) == [[], want, alone[2], alone[2]] and '--relink' not in out, (heard(r), out)
        assert not cas.plan_now(r, sd)['writes']
    # a phone's own one was deleted before the shared one: it has nowhere to go back to, and nothing about it is kept
    r, sd, of = many('join-gone-both')
    assert run(r, sd)[0] == 0
    for k in ('22222222', '11111111'):
        os.remove(path(r, A, J[k]))
        put(r, A, 'deleted_' + uid(k), later())
        assert run(r, sd)[0] == 0
    assert heard(r) == [[], [], alone[2], alone[2]] and set(cas.load_state(sd)['joined']) == {'01DDDDj'}, cas.load_state(sd)['joined']
    # deleted in one account and still used in another: left alone, and so are the phones
    r, sd, of = many('join-left')
    assert run(r, sd)[0] == 0
    put(r, B, J['11111111'], {**get(r, B, J['11111111']), 'lastActivityAt': later() + 9999})
    for x in (A, C, D):
        os.remove(path(r, x, J['11111111']))
    put(r, A, 'deleted_' + uid('11111111'), later())
    assert run(r, sd)[0] == 0 and heard(r) == [[], [first], alone[2], alone[2]] and set(cas.load_state(sd)['joined']) == {'01BBBBj', '01DDDDj'}, heard(r)

    # joined, and then an even older one gets the same name: every phone still finds its way back
    def twice(name, *titles):
        """The phones of B, C and D share the second session; then the first one gets the same name."""
        r, sd, of = many('join-twice-' + name, titles=titles or ('other', 'work', 'work', 'work'))
        assert run(r, sd)[0] == 0 and heard(r) == [[first]] + [alone[1]] * 3
        give_title(r, '11111111', 'work')
        assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4 and not cas.plan_now(r, sd)['writes']
        return r, sd

    def give_title(r, k, new, **kw):
        put(r, A, J[k], {**get(r, A, J[k]), 'title': new, 'lastActivityAt': later(), **kw})

    def then(r, sd, want):
        rc, out = run(r, sd)
        assert rc == 0 and heard(r) == want and '--relink' not in out, (heard(r), out)
        for again in (False, True):
            p = cas.plan_now(r, sd, again)
            assert not p['writes'] and not p['notes'], p['notes']
            assert all(j['from'] in j['homes'] and j['to'] not in j['homes'] for j in p['state']['joined'].values()), p['state']['joined']
    r, sd = twice('own')
    give_title(r, '33333333', 'mine')
    then(r, sd, [[first], [first], alone[2], [first]])
    r, sd = twice('middle')   # the others still have the same name as the oldest one
    give_title(r, '22222222', 'mine')
    then(r, sd, [[first], alone[1], [first], [first]])
    give_title(r, '44444444', 'mine too')
    then(r, sd, [[first], alone[1], [first], alone[3]])
    r, sd = twice('group')   # the ones that belong together get a new name together
    for k in ('22222222', '33333333', '44444444'):
        give_title(r, k, 'mine')
    then(r, sd, [[first]] + [alone[1]] * 3)
    give_title(r, '33333333', 'not mine')
    then(r, sd, [[first], alone[1], alone[2], alone[1]])
    r, sd = twice('gone')   # C's own session is archived, D's is deleted: they go where they were before
    give_title(r, '33333333', 'work', isArchived=True)
    os.remove(path(r, A, J['44444444']))
    put(r, A, 'deleted_' + uid('44444444'), later())
    then(r, sd, [[first]] * 4)
    give_title(r, '22222222', 'mine')
    then(r, sd, [[first]] + [alone[1]] * 3)
    give_title(r, '33333333', 'mine, but not that one')   # and C's own one is still known
    then(r, sd, [[first], alone[1], alone[2], alone[1]])
    r, sd = twice('shared-gone')   # the oldest one is deleted: the rest is as it was before it came
    delete_first(r, A)
    then(r, sd, [[]] + [alone[1]] * 3)
    give_title(r, '33333333', 'mine')
    then(r, sd, [[], alone[1], alone[2], alone[1]])
    r, sd, of = many('join-twice-renamed', titles=('other', 'work', 'work', 'work'))   # the shared one was given a new name before: the others go along with it
    assert run(r, sd)[0] == 0
    for k, new, want in (('22222222', 'new', [[first]] + [alone[1]] * 3), ('11111111', 'new', [[first]] * 4), ('22222222', 'mine', [[first]] + [alone[1]] * 3)):
        give_title(r, k, new)
        then(r, sd, want)
    r, sd, of = many('join-twice-left', titles=('other', 'work', 'work', 'work'))   # the same, but then C's own one gets another name
    assert run(r, sd)[0] == 0
    for k, new, want in (('22222222', 'new', [[first]] + [alone[1]] * 3), ('11111111', 'new', [[first]] * 4), ('33333333', 'mine', [[first], [first], alone[2], [first]])):
        give_title(r, k, new)
        then(r, sd, want)
    r, sd, of = many('join-twice-middle-gone', titles=('other', 'work', 'work', 'work'))   # the one between is deleted: nobody got another name, so nothing moves
    assert run(r, sd)[0] == 0
    for k in ('22222222', '11111111'):
        give_title(r, k, 'new')
        assert run(r, sd)[0] == 0
    os.remove(path(r, A, J['22222222']))
    put(r, A, 'deleted_' + uid('22222222'), later())
    then(r, sd, [[first]] * 4)
    r, sd, of = many('join-thrice', titles=('a', 'b', 'work', 'work'))
    assert run(r, sd)[0] == 0
    for k, new, want in (('22222222', 'work', [[first]] + [alone[1]] * 3), ('11111111', 'work', [[first]] * 4), ('44444444', 'mine', [[first]] * 3 + [alone[3]])):
        give_title(r, k, new)
        then(r, sd, want)
    r, sd = twice('old-state')   # 0.1.8 and 0.1.9 kept only the last one
    st = cas.load_state(sd)
    cas.save_state(sd, {**st, 'joined': {x: {k: v for k, v in j.items() if k != 'homes'} for x, j in st['joined'].items()}})
    assert not cas.plan_now(r, sd)['writes'] and all(j['from'] == S['22222222'] for j in cas.load_state(sd)['joined'].values())
    give_title(r, '22222222', 'mine')
    then(r, sd, [[first]] + [alone[1]] * 3)
    r, sd, of = many('join-old-state', titles=('other', 'work', 'work', 'work'))   # updated between the two joins
    assert run(r, sd)[0] == 0
    st = cas.load_state(sd)
    cas.save_state(sd, {**st, 'joined': {x: {k: v for k, v in j.items() if k != 'homes'} for x, j in st['joined'].items()}})
    for k, new, want in (('11111111', 'work', [[first]] * 4), ('33333333', 'mine', [[first], [first], alone[2], [first]])):
        give_title(r, k, new)
        then(r, sd, want)
    # a new name that an older session has too: joined with that one in the same run, unless the account has something of its own there
    r, sd, of = many('join-next', titles=('other', 'work', 'work', 'work'))
    assert run(r, sd)[0] == 0
    give_title(r, '33333333', 'other')
    then(r, sd, [[first], alone[1], [first], alone[1]])
    r, sd, of = many('join-next-taken', titles=('other', 'work', 'work', 'work'))
    assert run(r, sd)[0] == 0
    put(r, C, J['11111111'], {**get(r, C, J['11111111']), 'bridgeSessionIds': ['session_01CCCCh']})
    give_title(r, '33333333', 'other')
    for _ in range(2):
        assert run(r, sd)[0] == 0 and heard(r) == [[first], alone[1], alone[2], alone[1]] and of(C, '11111111') == {'bridgeSessionIds': ['session_01CCCCh']}

    # other names are left alone: what only --relink may move stays
    r, sd, of = phone('join-only', '0.1.6')
    put(r, A, J['22222222'], {**get(r, A, J['22222222']), 'bridgeSessionIds': ['session_01AAAAy'], 'remoteControlUserEnabled': True})
    for x, k, i in ((A, '44444444', 'cse_01AAAAw'), (B, '55555555', 'cse_01BBBBw')):
        session(r, x, k, t0, title='work', createdAt=later() + int(k[0]), lastActivityAt=5, bridgeSessionIds=[i], remoteControlSpawn=spawn(i))
    rc, out = run(r, sd)
    assert rc == 0 and bound_to(r, B, 'cse_01BBBBw') == [S['44444444']] and 'cdswap sync --relink' in out and of(A, '22222222')['remoteControlUserEnabled'] is True, out

    # stopped halfway: every phone's messages always have a place to go, and the next sync finishes it
    for stop in range(1, 7):
        r, sd, of = many(f'join-stop{stop}', titles=apart)
        assert run(r, sd)[0] == 0
        named(r)
        real, left = cas.atomic_write, [stop]

        def stops2(p_, *a):
            if os.path.basename(p_).startswith('local_'):
                left[0] -= 1
                if left[0] < 0:
                    raise OSError('held by another program')
            return real(p_, *a)
        cas.atomic_write = stops2
        try:
            with redirect_stderr(io.StringIO()):
                stopped = run(r, sd)[0]
        finally:
            cas.atomic_write = real
        assert all(heard(r)), (stop, heard(r))
        assert stopped == (3 if stop < 6 else 0) and run(r, sd)[0] == 0 and heard(r) == [[first]] * 4, (stop, stopped, heard(r))
        p = cas.plan_now(r, sd)
        assert not p['writes'] and not p['notes'], p['notes']

    # stopped halfway, and the session that lets go had been cleared once: --relink must not take the messages back
    r, sd, of = phone('join-stop-old', known=False)
    for x in (A, B):
        session(r, x, '44444444', t0, title='phone 1', createdAt=3000, lastActivityAt=90, bridgeSessionIds=['cse_01BBBBj'], remoteControlSpawn=spawn('cse_01BBBBj'))
    assert run(r, sd)[0] == 0
    for x, i in ((A, 'session_01AAAAn'), (B, 'session_01BBBBn')):
        put(r, x, J['33333333'], {**get(r, x, J['33333333']), 'bridgeSessionIds': [i]})
    assert run(r, sd)[0] == 0
    old_state = cas.load_state(sd)
    assert run(r, sd)[0] == 0 and bound_to(r, B, 'cse_01BBBBj') == [first]
    cas.save_state(sd, old_state)   # the state is written last
    p = cas.plan_now(r, sd, True)
    assert not p['writes'] and p['relink'] == 0 and bound_to(r, B, 'cse_01BBBBj') == [first], p['notes']

    # the conversation files: how far each phone was read moves along, and the signed-in account's line comes last
    def lines_of(proj, k):
        with open(os.path.join(proj, '-x', k + '.jsonl'), encoding='utf-8') as f:
            return [(j['bridgeSessionId'], j['lastSequenceNum'], (j.get('ownerAccountUuid') or '')[:8], j['sessionId']) for j in map(json.loads, f) if j['type'] == 'bridge-session']

    for current in (C, None):
        r, sd, of = many(f'join-lines{current}')
        proj = os.path.join(tmp, f'join-lines{current}', 'projects')
        os.makedirs(os.path.join(proj, '-x'))
        for n, x in enumerate((A, B, C, D)):
            k, i = str(n + 1) * 8, f'cse_01{x[0].upper() * 4}j'
            own_line = {'type': 'bridge-session', 'sessionId': k, 'ownerAccountUuid': uid(x), 'ownerOrganizationUuid': org(x)}
            with open(os.path.join(proj, '-x', k + '.jsonl'), 'w', encoding='utf-8', newline='') as f:
                f.write(''.join(json.dumps(j, separators=(',', ':')) + '\n' for j in ({'type': 'user', 'text': i}, {**own_line, 'bridgeSessionId': i, 'lastSequenceNum': 0},
                                                                                       {**own_line, 'bridgeSessionId': i, 'lastSequenceNum': 10 + n}, {'type': 'user', 'text': 'x'})))
        if current:
            with open(os.path.join(tmp, f'join-lines{current}', 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
                json.dump({'ownerAccountId': uid(current)}, f)
        old_files = snap(proj)
        assert run(r, sd, 'sync', '--dry-run', '--projects', proj)[0] == 0 and snap(proj) == old_files
        assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and heard(r) == [[first]] * 4
        k = '11111111'
        now = snap(proj)
        assert all(now[f].startswith(old_files[f]) for f in now), 'append only'
        changed = {f for f in now if now[f] != old_files[f]}
        if current:   # the signed-in account can go on at once; the other sessions let go, as after a switch
            assert lines_of(proj, k)[-1] == ('cse_01CCCCj', 12, uid(C)[:8], k) and [lines_of(proj, o)[-1][0] for o in ('22222222', '33333333', '44444444')] == [''] * 3, changed
        else:
            assert not changed, 'nobody is signed in: the next switch does it'
        p = cas.plan_now(r, sd)
        for n, x in enumerate((A, B, C, D)):   # after each switch the phone goes on where it was; the session it had opened lets go
            cas.add_links(cas.plan_links(proj, p, uid(x)))
            assert lines_of(proj, k)[-1][:2] == (f'cse_01{x[0].upper() * 4}j', 10 + n), (x, lines_of(proj, k))
            assert n == 0 or lines_of(proj, str(n + 1) * 8)[-1][0] == '', (x, lines_of(proj, str(n + 1) * 8))
        with open(os.path.join(proj, '-x', k + '.jsonl'), 'a', encoding='utf-8', newline='') as f:   # the others wrote a lot since, also about B's cloud session
            f.write(json.dumps({'type': 'user', 'text': 'cse_01BBBBj' + 'x' * cas.LINK_TAIL}) + '\n' + json.dumps({'type': 'bridge-session', 'sessionId': k, 'bridgeSessionId': 'cse_01DDDDj', 'lastSequenceNum': 13}, separators=(',', ':')) + '\n')
        cas.add_links(cas.plan_links(proj, p, uid(B)))
        assert lines_of(proj, k)[-1] == ('cse_01BBBBj', 11, uid(B)[:8], k), lines_of(proj, k)[-3:]
        if current:   # not the same after all: the conversation files follow at once, with a new name alone and after a restore
            cas.add_links(cas.plan_links(proj, p, uid(C)))
            for way in ('name', 'restore'):
                if way == 'restore':
                    assert run(r, sd, 'restore', '--projects', proj)[0] == 0
                    named(r)
                    assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and heard(r) == [[first]] * 4
                    assert lines_of(proj, k)[-1][0] == 'cse_01CCCCj' and lines_of(proj, '33333333')[-1][0] == '', 'back to where they were joined'
                    assert run(r, sd, 'restore', cas.backups(sd)[0], '--projects', proj)[0] == 0
                put(r, C, J['33333333'], {**get(r, C, J['33333333']), 'title': 'mine', 'lastActivityAt': 999})
                rc, out = run(r, sd, 'sync', '--projects', proj)
                assert rc == 0 and heard(r)[2] == alone[2] and 'updated the cloud link of' in out, out
                assert lines_of(proj, k)[-1][0] == '' and lines_of(proj, '33333333')[-1][:2] == ('cse_01CCCCj', 12), (way, lines_of(proj, k)[-2:], lines_of(proj, '33333333')[-2:])
                now = snap(proj)
                assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and snap(proj) == now

    # the conversation is open in a terminal: its file is left alone
    r, sd, of = many('join-busy')
    base = os.path.join(tmp, 'join-busy')
    proj = os.path.join(base, 'projects')
    os.makedirs(os.path.join(proj, '-x'))
    os.makedirs(os.path.join(base, 'sessions'))
    for k, i, n in (('11111111', 'cse_01AAAAj', 5), ('22222222', 'cse_01BBBBj', 6)):
        with open(os.path.join(proj, '-x', k + '.jsonl'), 'w', encoding='utf-8') as f:
            f.write(json.dumps({'type': 'bridge-session', 'sessionId': k, 'bridgeSessionId': i, 'lastSequenceNum': n}, separators=(',', ':')) + '\n')
    with open(os.path.join(base, 'sessions', '1.json'), 'w', encoding='utf-8') as f:
        json.dump({'sessionId': '11111111', 'entrypoint': 'cli', 'pid': os.getpid()}, f)
    was_files = snap(proj)
    p = cas.plan_now(r, sd)
    assert [os.path.basename(f) for f, _ in cas.plan_links(proj, p, uid(B))] == ['22222222.jsonl']
    os.remove(os.path.join(base, 'sessions', '1.json'))
    assert len(cas.plan_links(proj, p, uid(B))) == 2 and snap(proj) == was_files, 'the next switch makes up for it'
    with open(os.path.join(base, 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(B)}, f)
    assert run(r, sd)[0] == 0 and heard(r) == [[first]] * 4 and snap(proj) == was_files
    rc, out = run(r, sd, 'sync', '--projects', proj)
    assert rc == 0 and 'nothing to do' in out and snap(proj) == was_files, 'a sync that moves no phone writes no conversation file'

    # --relink: the second session knows how far the phone was read; a switch keeps that, even though the ID was cleared once
    r, sd, of = phone('relink-lines', '0.1.6', known=False)
    session(r, A, '55555555', t0 + 9, title='second', createdAt=later(), lastActivityAt=900, **twin)
    proj = os.path.join(tmp, 'relink-lines', 'projects')
    os.makedirs(os.path.join(proj, '-x'))
    for k, n in (('11111111', 7), ('55555555', 9)):
        with open(os.path.join(proj, '-x', k + '.jsonl'), 'w', encoding='utf-8', newline='') as f:
            for i, m in (('cse_01AAAAp1', n), ('', 0)):
                f.write(json.dumps({'type': 'bridge-session', 'sessionId': k, 'bridgeSessionId': i, 'lastSequenceNum': m}, separators=(',', ':')) + '\n')
    with open(os.path.join(tmp, 'relink-lines', 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(A)}, f)
    assert run(r, sd, 'sync', '--relink', '--projects', proj)[0] == 0 and bound_to(r, A, 'cse_01AAAAp1') == [first]
    assert lines_of(proj, '11111111')[-1] == ('cse_01AAAAp1', 9, uid(A)[:8], '11111111'), 'the phone can go on at once'
    cas.add_links(cas.plan_links(proj, cas.plan_now(r, sd), uid(B)))
    assert lines_of(proj, '11111111')[-1][0] == ''
    p = cas.plan_now(r, sd)
    cas.add_links(cas.plan_links(proj, p, uid(A)))
    assert lines_of(proj, '11111111')[-1] == ('cse_01AAAAp1', 9, uid(A)[:8], '11111111') and lines_of(proj, '55555555')[-1][0] == '', lines_of(proj, '11111111')
    cas.add_links(cas.plan_links(proj, cas.plan_now(r, sd), uid(B)))
    p['final'][uid(A)][first]['remoteControlSpawn']['detachedAt'] = 5   # the app sends it nothing any more: an ordinary session, which keeps its cloud session
    assert [(os.path.basename(f), json.loads(j)['bridgeSessionId'], json.loads(j)['lastSequenceNum']) for f, j in cas.plan_links(proj, p, uid(A))] == [('11111111.jsonl', 'cse_01AAAAp1', 9)]

    # the session that let go is archived, or the shared one deleted: how far the phone was read is still found in their files
    r, sd, of = many('join-far')
    proj = os.path.join(tmp, 'join-far', 'projects')
    os.makedirs(os.path.join(proj, '-x'))
    for k, i, n in (('11111111', 'cse_01AAAAj', 5), ('22222222', 'cse_01BBBBj', 6)):
        with open(os.path.join(proj, '-x', k + '.jsonl'), 'w', encoding='utf-8', newline='') as f:
            f.write(json.dumps({'type': 'bridge-session', 'sessionId': k, 'bridgeSessionId': i, 'lastSequenceNum': n}, separators=(',', ':')) + '\n')
    assert run(r, sd, 'sync', '--projects', proj)[0] == 0
    for x in (A, B, C, D):
        put(r, x, J['22222222'], {**get(r, x, J['22222222']), 'isArchived': True})
    was_files = snap(proj)
    cas.add_links(cas.plan_links(proj, cas.plan_now(r, sd), uid(B)))
    assert lines_of(proj, '11111111')[-1] == ('cse_01BBBBj', 6, uid(B)[:8], '11111111') and len(lines_of(proj, '22222222')) == 1, 'an archived one is only read'
    with open(os.path.join(proj, '-x', '11111111.jsonl'), 'a', encoding='utf-8', newline='') as f:
        f.write(json.dumps({'type': 'bridge-session', 'sessionId': '11111111', 'bridgeSessionId': 'cse_01BBBBj', 'lastSequenceNum': 15}, separators=(',', ':')) + '\n')
    for x in (A, B, C, D):
        put(r, x, J['22222222'], {**get(r, x, J['22222222']), 'isArchived': False})
    named(r, None)   # so that nobody else joins it
    os.remove(path(r, A, J['11111111']))
    put(r, A, 'deleted_' + uid('11111111'), later())
    with open(os.path.join(tmp, 'join-far', 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(B)}, f)
    assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and heard(r)[1] == [S['22222222']]
    assert lines_of(proj, '22222222')[-1][:2] == ('cse_01BBBBj', 15) and snap(proj)['-x/11111111.jsonl'.replace('/', os.sep)].startswith(was_files['-x/11111111.jsonl'.replace('/', os.sep)])

    # a sync that moves no phone to another session writes no conversation file, whatever it gives back
    r, sd, of = phone('plain-lines', '0.1.6')
    proj = os.path.join(tmp, 'plain-lines', 'projects')
    os.makedirs(os.path.join(proj, '-x'))
    with open(os.path.join(tmp, 'plain-lines', 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(A)}, f)
    with open(os.path.join(proj, '-x', '11111111.jsonl'), 'w', encoding='utf-8') as f:
        f.write('{"type":"bridge-session","sessionId":"11111111","bridgeSessionId":"cse_01AAAAp1","lastSequenceNum":7}\n{"type":"bridge-session","sessionId":"11111111","bridgeSessionId":"","lastSequenceNum":0}\n')
    was_files = snap(proj)
    assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and of(A, '11111111') == phone1 and snap(proj) == was_files

    # a newer link than the phone's (made in a terminal), or a marker that looks like another account's: not the phone's line
    mark = {'bridgeSessionIds': ['cse_01AAAAx', 'session_01AAAAy'], 'remoteControlSpawn': spawn('cse_01AAAAx')}
    ln = lambda i, n, a: json.dumps({'type': 'bridge-session', 'sessionId': '11111111', 'bridgeSessionId': i, 'lastSequenceNum': n, 'ownerAccountUuid': uid(a), 'ownerOrganizationUuid': org(a)}, separators=(',', ':')) + '\n'

    def write(*lines_):
        with open(os.path.join(proj, '-x', '11111111.jsonl'), 'w', encoding='utf-8', newline='') as f:
            f.write(''.join(lines_))
    write(ln('cse_01AAAAx', 5, A), ln('cse_01AAAAy', 2, A))
    assert cas.plan_links(proj, fake_plan({'11111111': mark}), uid(A)) == []
    write(ln('cse_01AAAAx', 5, A), ln('cse_01BBBBq', 2, B))
    mark['bridgeSessionIds'] = ['cse_01AAAAx']
    back_to = lambda **kw: [json.loads(x)['bridgeSessionId'] for _, x in cas.plan_links(proj, fake_plan({'11111111': mark}, old=['cse_01AAAAx'], **kw), uid(A))]
    assert back_to() == ['cse_01AAAAx'] and back_to(owner={'01AAAA': B}) == ['']

    # the first lines may be a parent conversation's, an odd one stops only this step, and one without a number still counts
    write(ln('cse_01AAAAx', 5, A), ln('cse_01AAAAx', 90, A).replace('11111111', 'parent'), 'x' * cas.LINK_TAIL + '\n', ln('cse_01BBBBq', 2, B))
    assert [json.loads(x)['lastSequenceNum'] for _, x in cas.plan_links(proj, fake_plan({'11111111': mark}), uid(A))] == [5]

    class Broken(io.FileIO):   # e.g. a drive that is disconnected meanwhile
        def read(self, n=-1):
            if self.tell() + n < os.path.getsize(self.name):
                raise OSError('no drive')
            return super().read(n)
    cas.open = lambda p, m='r', **kw: Broken(p) if m == 'rb' and str(p).endswith('.jsonl') else open(p, m, **kw)
    try:
        assert back_to() == [''], 'then only the end of the file counts'
    finally:
        del cas.open
    assert back_to() == ['cse_01AAAAx']

    # the shared conversation has no line at all yet: it still learns how far the phone was read
    r, sd, of = many('join-nolines')
    proj = os.path.join(tmp, 'join-nolines', 'projects')
    os.makedirs(os.path.join(proj, '-x'))
    with open(os.path.join(tmp, 'join-nolines', 'Claude', 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': uid(B)}, f)
    for k in ('11111111', '22222222'):
        with open(os.path.join(proj, '-x', k + '.jsonl'), 'w', encoding='utf-8') as f:
            f.write('{"type":"user"}\n')
    was_files = snap(proj)
    assert run(r, sd, 'sync', '--projects', proj)[0] == 0 and snap(proj) == was_files and heard(r) == [[first]] * 4, 'nothing known, nothing written'
    with open(os.path.join(proj, '-x', '22222222.jsonl'), 'a', encoding='utf-8') as f:
        f.write('{"type":"bridge-session","sessionId":"22222222","bridgeSessionId":"cse_01BBBBj","lastSequenceNum":8}\n')
    cas.add_links(cas.plan_links(proj, cas.plan_now(r, sd), uid(B)))
    assert lines_of(proj, '11111111') == [('cse_01BBBBj', 8, uid(B)[:8], '11111111')]
    assert run(r, sd, 'restore')[0] == 0
    with open(os.path.join(proj, '-x', '22222222.jsonl'), 'a', encoding='utf-8') as f:
        f.write('{"type":"bridge-session","sessionId":"22222222"}\n')
    rc, out = run(r, sd, 'sync', '--projects', proj)
    assert rc == 0 and 'left alone' in out and heard(r) == [[first]] * 4, out

    # ── missing app: friendly message, exit 2, and nothing created ──
    gone, err = os.path.join(tmp, 'no-app', 'claude-code-sessions'), io.StringIO()
    with redirect_stderr(err):
        rc, out = run(gone, os.path.join(tmp, 'no-app-state'), 'list')
    assert rc == 2 and "Code session folder was not found" in err.getvalue() and gone in err.getvalue(), (rc, out, err.getvalue())
    assert not os.path.exists(os.path.join(tmp, 'no-app-state')), 'the guard runs before the state folder is created'
    assert run(gone, os.path.join(tmp, 'no-app-state'), 'link-cli')[0] == 0, 'link-cli does not need the app folder'

    # ── format guard: sessionId doesn't match the file name → exit 2, write nothing ──
    with open(path(root, B, f'local_{uid("99999999")}.json'), 'w', encoding='utf-8') as f:
        json.dump({'sessionId': 'local_wrong'}, f)
    before = snap(app)
    assert run(root, state)[0] == 2
    assert snap(app) == before, 'nothing may be written on a format mismatch'

    # ── Windows layout: Cookies live under Network\; save/restore/sign-out must follow the subfolder ──
    saved_files = cas.LOGIN_FILES
    cas.LOGIN_FILES = ('cowork-enabled-cli-ops.json', os.path.join('Network', 'Cookies'), os.path.join('Network', 'Cookies-journal'))
    try:
        wapp, wst = os.path.join(tmp, 'WinApp'), os.path.join(tmp, 'wstate')
        wck = os.path.join(wapp, 'Network', 'Cookies')

        def wlogin(x, tag):
            os.makedirs(os.path.join(wapp, 'Network'), exist_ok=True)
            with open(os.path.join(wapp, 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
                json.dump({'ownerAccountId': uid(x)}, f)
            with open(os.path.join(wapp, 'config.json'), 'w', encoding='utf-8') as f:
                json.dump({'locale': 'zh-TW', 'oauth:tokenCacheV2': f'tc2-{tag}', 'lastKnownAccountUuid': uid(x),
                           'bootSideSessions': f'side-{tag}'}, f)
            with open(wck, 'w', encoding='utf-8') as f:
                f.write(f'cookie-{tag}')

        wlogin(A, 'A')
        cas.save_login(wapp, wst, uid(A))
        wlogin(B, 'B')
        cas.save_login(wapp, wst, uid(B))
        assert open(os.path.join(cas.login_dir(wst, uid(A)), 'Network', 'Cookies'), encoding='utf-8').read() == 'cookie-A', 'snapshot keeps the subfolder'
        cas.restore_login(wapp, wst, uid(A))
        c = json.load(open(os.path.join(wapp, 'config.json'), encoding='utf-8'))
        assert open(wck, encoding='utf-8').read() == 'cookie-A' and c['oauth:tokenCacheV2'] == 'tc2-A' and c['bootSideSessions'] == 'side-A', 'switched back to A'
        cas.logout_app(wapp)
        assert not os.path.exists(wck) and 'bootSideSessions' not in json.load(open(os.path.join(wapp, 'config.json'), encoding='utf-8')), 'sign-out clears it'
        cas.restore_login(wapp, wst, uid(B))
        assert open(wck, encoding='utf-8').read() == 'cookie-B', 'restore B after signing out'
    finally:
        cas.LOGIN_FILES = saved_files

    # ── Windows quit: send the close signal to the main process only (real process tree, 2026-10-20: the main process's parent is explorer, all others hang under it) ──
    real_run, had = cas.subprocess.run, {k: vars(cas)[k] for k in ('WIN', 'APP_EXE_DIR', 'WIN_APP_ID', 'MSIX_DATA', 'DEFAULT_ROOT') if k in vars(cas)}
    cas.APP_EXE_DIR = 'C:\\Users\\o\'b\\AppData\\Local\\AnthropicClaude'
    try:
        seen = []
        cas.subprocess.run = lambda args, **kw: seen.append(args) or type('R', (), {
            'returncode': 0, 'stderr': '', 'stdout': '8736 15476\r\n23156 8736\r\n22936 8736\r\n\r\nWARNING x\r\n'})()
        procs = cas.win_app_procs()
        assert procs == [(8736, 15476), (23156, 8736), (22936, 8736)], procs
        assert cas.win_main_pids(procs) == [8736], 'only the main process is closed'
        assert "o''b" in seen[0][-1] and '"' not in seen[0][-1], 'PowerShell command: single quotes escaped, no double quotes'
        # MSIX install (a real machine, 2026-12-23): the same command finds the app there, but not the terminal's claude.exe or the app's alias
        like = re.search(r"-or \$_\.ExecutablePath -like '([^']+)'\) -and ", seen[0][-1]).group(1)
        for exe, is_app in ((r'C:\Program Files\WindowsApps\Claude_19.39161.7.0_x64__pzs8sxrjxfjjc\app\Claude.exe', True),
                            (r'C:\Users\b\AppData\Local\Microsoft\WindowsApps\Claude.exe', False), (r'C:\Users\b\.local\bin\claude.exe', False),
                            (r'C:\Users\b\AppData\Roaming\Claude\claude-code\2.1.354\claude.exe', False)):
            assert fnmatch.fnmatchcase(exe.lower(), like.lower()) == is_app, exe
        # an app whose processes we can't find still counts as open while it holds its cookie file
        msix = os.path.join(tmp, 'msix')
        cas.WIN, cas.WIN_APP_ID, cas.MSIX_DATA = True, 'squirrel-id', os.path.join(msix, 'Packages', 'Claude_pzs8sxrjxfjjc')
        cas.DEFAULT_ROOT = os.path.join(msix, 'Claude', 'claude-code-sessions')
        assert cas.app_running(), 'open: its processes are listed'
        cas.subprocess.run = lambda args, **kw: seen.append(args) or type('R', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()
        assert not cas.app_running(), 'closed: no processes, no cookie file'
        cookies = os.path.join(msix, 'Claude', 'Network', 'Cookies')
        os.makedirs(os.path.dirname(cookies))
        open(cookies, 'w').close()
        assert not cas.app_running(), 'closed: no processes, the cookie file can be opened'
        tried = []

        def locked(name, *a):
            tried.append(name)
            raise PermissionError(13, 'used by another process')
        cas.open = locked
        try:
            assert cas.app_running() and tried == [cookies], 'open: the cookie file is held'
            assert not cas.app_elsewhere(), 'and the app uses this folder'
        finally:
            del cas.open
        # the data folder: the one the app wrote to last, whichever kind of install left the others behind
        loc, roam = os.path.join(msix, 'Local'), os.path.join(msix, 'Roaming')
        old = os.path.join(roam, 'Claude')
        assert cas.win_data(loc, roam) == old, 'nothing there yet'
        pack = os.path.join(loc, 'Packages', 'Claude_pzs8sxrjxfjjc', 'LocalCache', 'Roaming', 'Claude')
        for n, d in enumerate((pack, os.path.join(loc, 'Claude-Data', 'claude_pzs8sxrjxfjjc'), old)):
            os.makedirs(d)
            open(os.path.join(d, 'config.json'), 'w').close()
            os.utime(os.path.join(d, 'config.json'), (n + 1, n + 1))
            assert cas.win_data(loc, roam) != d, 'no sessions in it'
            os.makedirs(os.path.join(d, 'claude-code-sessions'))
            assert cas.win_data(loc, roam) == d, d
        for want in (r'shell:AppsFolder\squirrel-id', r'shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude'):   # before and after the MSIX install
            cas.open_app()
            assert seen[-1] == ['explorer.exe', want], seen[-1]
            assert cas.app_elsewhere() == ('!' in want), 'only an MSIX install moves its data'
            os.makedirs(cas.MSIX_DATA, exist_ok=True)
        os.remove(cookies)
        assert not cas.app_elsewhere(), 'signed out: no cookie file, no conclusion'
    finally:
        cas.subprocess.run = real_run
        for k in ('WIN', 'APP_EXE_DIR', 'WIN_APP_ID', 'MSIX_DATA', 'DEFAULT_ROOT'):
            vars(cas).pop(k, None)
        vars(cas).update(had)
    shutil.rmtree(tmp, ignore_errors=True)   # kept when a check fails
    print('cdswap self-test: all passed')


if __name__ == '__main__':
    main()

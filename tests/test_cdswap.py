#!/usr/bin/env python3
"""cdswap self-test: build fake accounts in a temp dir and check each rule.

Run: python tests/test_cdswap.py (stdlib only, Python 3.9+)
"""
import io
import json
import os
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
    cas.APP_LOG = os.path.join(tmp, 'main.log')   # never read the real app log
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
    # ── Remote Control: the conversation files are shared, so after a switch their last link must not be another account's ──
    proj, reg = os.path.join(tmp, 'claude-home', 'projects'), os.path.join(tmp, 'claude-home', 'sessions')
    os.makedirs(os.path.join(proj, '-p'))
    os.makedirs(reg)
    cas.PROJECTS = proj   # never the real conversations

    def link(cli, cid, acct=None, **kw):
        return json.dumps({'type': 'bridge-session', 'sessionId': cli, 'bridgeSessionId': cid, 'lastSequenceNum': 0, **kw,
                           **({'ownerAccountUuid': uid(acct), 'ownerOrganizationUuid': org(acct)} if acct else {})}, separators=(',', ':'))

    def talk(cli, *lines, end='\n'):
        p = os.path.join(proj, '-p', cli + '.jsonl')
        with open(p, 'w', encoding='utf-8', newline='') as f:
            f.write('\n'.join(['{"type":"user","text":"話\\n{\\"type\\":\\"bridge-session\\",x"}', *lines]) + end)
        os.utime(p, (t0, t0))
        return p

    def fake_plan(sess_a, sess_b=()):   # {conversation: its Remote Control IDs or other fields}
        side = lambda s: {f'local_{c}': {'cliSessionId': c, **(v if isinstance(v, dict) else {'bridgeSessionIds': v})} for c, v in dict(s).items()}
        return {'final': {uid(A): side(sess_a), uid(B): side(sess_b)}, 'homes': {uid(A): f'/x/{org(A)}', uid(B): f'/x/{org(B)}'}}

    P = fake_plan({'own': ['session_old', 'session_a'], 'cleared': ['session_a0'], 'round': ['session_r'], 'fork': ['session_f'], 'none': [], 'mine': [],
                   'label': ['session_l', 'session_new'], 'newer': ['session_n1'], 'first': [], 'wrong': [], 'empty': [], 'nolink': [], 'arch': {'isArchived': True}, 'term': [], 'torn': [], 'cut': [], 'gone': []}, {'wrong': ['session_w']})
    talk('own', link('own', 'cse_old', A), link('own', 'cse_a', A, lastSequenceNum=7), link('own', 'cse_b', B))
    talk('cleared', link('cleared', 'cse_b', B))   # after /clear the app still lists the old conversation's ID: it isn't in this file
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
    if not cas.WIN:
        with open(os.path.join(reg, '2.json'), 'w', encoding='utf-8') as f:   # an app process that hasn't ended yet
            json.dump({'sessionId': 'none', 'entrypoint': 'claude-desktop', 'pid': os.getpid()}, f)
        t1 = time.time()
        assert cas.open_conversations(proj, wait=1) == {'term', 'none'} and time.time() - t1 >= 1, 'waits for it, then leaves its conversation alone'
        os.remove(os.path.join(reg, '2.json'))
    far = talk('none', link('none', 'cse_b', B), '{"x":"' + 'y' * 3000 + '"}')
    saved_tail, cas.LINK_TAIL = cas.LINK_TAIL, 2000
    assert saved_tail >= 4 << 20 and cas.plan_links(proj, P, uid(A)) == [], 'only the end of the file is read'
    cas.LINK_TAIL = 4000
    assert [x for x, _ in cas.plan_links(proj, P, uid(A))] == [far]
    cas.LINK_TAIL = saved_tail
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
    assert rc == 0 and '1 conversation(s) no longer point' in out and open(p1, encoding='utf-8').read().endswith('\n' + link(cli1, 'cse_1a', A) + '\n'), out
    # the default folder is used with the real --root
    saved_root, saved_running, claudecode = cas.DEFAULT_ROOT, cas.app_running, os.environ.pop('CLAUDECODE', None)
    cas.DEFAULT_ROOT, cas.app_running = root, lambda: False
    try:
        for x, own in ((B, 'cse_1b'), (A, 'cse_1a')):
            rc, out = run(root, state, 'switch', uid(x)[:8])
            assert rc == 0 and '1 conversation(s) no longer point' in out and open(p1, encoding='utf-8').read().endswith('\n' + link(cli1, own, x) + '\n'), out
    finally:
        cas.DEFAULT_ROOT, cas.app_running = saved_root, saved_running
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
    del st['remote_local']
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
    real_run, had_dir = cas.subprocess.run, hasattr(cas, 'APP_EXE_DIR')
    cas.APP_EXE_DIR = 'C:\\Users\\o\'b\\AppData\\Local\\AnthropicClaude'
    try:
        seen = []
        cas.subprocess.run = lambda args, **kw: seen.append(args) or type('R', (), {
            'returncode': 0, 'stderr': '', 'stdout': '8736 15476\r\n23156 8736\r\n22936 8736\r\n\r\nWARNING x\r\n'})()
        procs = cas.win_app_procs()
        assert procs == [(8736, 15476), (23156, 8736), (22936, 8736)], procs
        assert cas.win_main_pids(procs) == [8736], 'only the main process is closed'
        assert "o''b" in seen[0][-1] and '"' not in seen[0][-1], 'PowerShell command: single quotes escaped, no double quotes'
    finally:
        cas.subprocess.run = real_run
        if not had_dir:
            del cas.APP_EXE_DIR
    print('cdswap self-test: all passed')


if __name__ == '__main__':
    main()

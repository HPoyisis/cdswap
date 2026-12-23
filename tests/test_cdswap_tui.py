"""cdswap full-screen UI self-test (headless, fake data, no network).

Run: python tests/test_cdswap_tui.py
(in an environment with claude-swap installed, e.g. after `pip install -e .`,
because the UI reuses its Textual components)
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from dataclasses import replace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cdswap import tui as T  # noqa: E402
from claude_swap.models import AccountSnapshot, AccountsSnapshot  # noqa: E402
from claude_swap.switcher import ClaudeAccountSwitcher  # noqa: E402
from claude_swap.tui.modals import ConfirmModal  # noqa: E402
from claude_swap.usage_store import UsageEntry  # noqa: E402
from textual.widgets import ListView, Static  # noqa: E402

T.cdswap.ZH = False   # English output by default; pinned to True only around checks on cli.py text

A, B = 'aaaaaaaa-0000-0000-0000-000000000000', 'bbbbbbbb-0000-0000-0000-000000000000'
OA, OB = 'aaaaaaaa-1111-1111-1111-111111111111', 'bbbbbbbb-1111-1111-1111-111111111111'


def fixture():
    app_dir = os.path.join(tempfile.mkdtemp(prefix='cdswap-tui-'), 'Claude')
    root = os.path.join(app_dir, 'claude-code-sessions')
    for acct, org, sid in ((A, OA, 'local_11111111-0000-0000-0000-000000000000'), (B, OB, 'local_22222222-0000-0000-0000-000000000000')):
        os.makedirs(os.path.join(root, acct, org))
        with open(os.path.join(root, acct, org, sid + '.json'), 'w', encoding='utf-8') as f:
            json.dump({'sessionId': sid, 'cliSessionId': sid[6:], 'title': sid[6:14], 'lastActivityAt': 1}, f)
    with open(os.path.join(app_dir, 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
        json.dump({'ownerAccountId': A}, f)   # the app is currently signed in to A
    with open(os.path.join(app_dir, 'config.json'), 'w', encoding='utf-8') as f:
        json.dump({'oauth:tokenCacheV2': 'tc2-A', 'lastKnownAccountUuid': A}, f, indent='\t')
    cookies = os.path.join(app_dir, T.cdswap.LOGIN_FILES[1])   # in a subfolder on Windows
    os.makedirs(os.path.dirname(cookies), exist_ok=True)
    with open(cookies, 'w', encoding='utf-8') as f:
        f.write('cookie-A')
    return root, os.path.join(os.path.dirname(app_dir), 'state')


def snapshot():
    acc = dict(org_name='', kind='oauth', switchable=True, usage=UsageEntry())
    return AccountsSnapshot(active_number='2', taken_at=time.time(), accounts=(   # cswap's CLI is currently on account 2
        AccountSnapshot(number='1', email='a@example.com', org_uuid=OA, is_active=False, **acc),
        AccountSnapshot(number='2', email='b@example.com', org_uuid=OB, is_active=True, **acc)))


async def wait(pilot, cond, what):
    for _ in range(100):
        await pilot.pause(0.05)
        if cond():
            return
    raise AssertionError(f'timed out waiting for: {what}')


def menu_labels(app):
    return [str(i.query_one(Static).render()) for i in app.screen.query_one('#menu', ListView).children]


async def scenario():
    root, state = fixture()
    T.cdswap.APP_LOG = os.path.join(os.path.dirname(root), 'main.log')   # fake app log: 1 terminal session detected
    with open(T.cdswap.APP_LOG, 'w', encoding='utf-8') as f:
        f.write('2026-10-15 12:00:43 [info] [CCD-SessionRecovery] Probe: 1 importable CLI transcript(s)\n')
    app = T.CdswapApp(ClaudeAccountSwitcher(), root=root, state_dir=state)
    ids = {'1': {'email': 'a@example.com', 'uuid': A}, '2': {'email': 'b@example.com', 'uuid': B}}
    app.switcher.account_identity = lambda n: ids[str(n)]   # cswap's stored account UUIDs, without reading the real cswap data
    snap = snapshot()
    app._raw_take = lambda **kw: snap   # fake cswap snapshot, still passed through cdswap's app-account adapter
    async with app.run_test(size=(100, 34)) as pilot:
        await wait(pilot, lambda: app.plan is not None and app.snapshot is not None, 'scan and snapshot')
        with open(os.path.join(os.path.dirname(root), 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
            json.dump({'ownerAccountId': B}, f)   # the user switches to B inside the app: the screen must follow
        await wait(pilot, lambda: '● active' in next(l for l in app.screen.query_one(T.AppAccountsPanel).render().plain.splitlines() if 'b@example.com' in l), 'active follows the app account')
        with open(os.path.join(os.path.dirname(root), 'cowork-enabled-cli-ops.json'), 'w', encoding='utf-8') as f:
            json.dump({'ownerAccountId': A}, f)
        await wait(pilot, lambda: '● active' in next(l for l in app.screen.query_one(T.AppAccountsPanel).render().plain.splitlines() if 'a@example.com' in l), 'active switches back to A')
        assert isinstance(app.screen, T.CdDashboardScreen), type(app.screen)
        assert menu_labels(app) == ['Switch account…', 'Add account…', 'Sync accounts…', 'Restore…',
                                    'Terminal follows app: off', 'Theme…', 'Quit'], menu_labels(app)
        for _ in range(4):
            await pilot.press('down')
        await pilot.press('enter')   # toggle "terminal follows app": label and settings file must change, cursor stays put
        await wait(pilot, lambda: menu_labels(app)[4] == 'Terminal follows app: on', 'toggle turns on')
        assert T.cdswap.settings(state)['link_cli'] is True and app.screen.query_one('#menu', ListView).index == 4
        await pilot.press('enter')
        await wait(pilot, lambda: menu_labels(app)[4] == 'Terminal follows app: off', 'toggle turns back off')
        assert T.cdswap.settings(state)['link_cli'] is False
        panel = app.screen.query_one(T.AppAccountsPanel).render().plain
        line_a = next(l for l in panel.splitlines() if 'a@example.com' in l)
        line_b = next(l for l in panel.splitlines() if 'b@example.com' in l)
        assert '● active' in line_a and '● active' not in line_b, '"active" must mark the app-signed-in account, not cswap\'s CLI account'
        assert '1 sessions' in line_a and 'sync needed' in panel, panel
        assert '1 terminal session to import' in panel and 'Import Claude Code CLI Sessions' in panel, panel
        keys = [k for k, ab in app.screen.active_bindings.items() if ab.binding.show]
        assert 'w' not in keys and {'s', 'y', 'r'} <= set(keys), f'must not inherit cswap w/g/f bindings: {keys}'

        await pilot.press('y')
        await wait(pilot, lambda: isinstance(app.screen, ConfirmModal), 'sync confirm dialog')
        T.cdswap.ZH = True   # the sync report lines come from cli.py, whose English wording is still changing: match the Chinese text
        await pilot.press('y')
        await wait(pilot, lambda: isinstance(app.screen, T.ProgressModal), 'sync progress window')
        await wait(pilot, lambda: app.screen._done, 'sync finished')
        T.cdswap.ZH = False
        assert app.screen._lines and '完成' in '\n'.join(app.screen._lines), app.screen._lines
        assert os.path.exists(os.path.join(root, B, OB, 'local_11111111-0000-0000-0000-000000000000.json')), 'pressing y must really sync'
        await pilot.press('enter')
        await wait(pilot, lambda: 'all accounts in sync' in app.status_line, 'status updates after sync')
        assert app.plan['relink'] == 0 and 'relink' not in app.status_line
        assert '2 sessions cut off from the phone: run cdswap sync --relink' in T.sync_status({**app.plan, 'relink': 2}), 'the advice also shows in the UI'
        assert app.plan['joins'] == '' and 'oldest one of the same name: "work"' in T.sync_status({**app.plan, 'joins': '"work"'}), 'named before the user presses y'

        await pilot.press('r')
        await wait(pilot, lambda: len(menu_labels(app)) == 2, 'restore menu (one backup + back)')
        await pilot.press('enter')
        await wait(pilot, lambda: isinstance(app.screen, ConfirmModal), 'restore confirm dialog')
        await pilot.press('y')
        await wait(pilot, lambda: isinstance(app.screen, T.ProgressModal) and app.screen._done, 'restore finished')
        assert not os.path.exists(os.path.join(root, B, OB, 'local_11111111-0000-0000-0000-000000000000.json')), 'restore must roll back to before the sync'
        await pilot.press('enter')

        await pilot.press('s')   # like cswap: s opens the switch screen
        await wait(pilot, lambda: isinstance(app.screen, T.CdSwitchScreen), 'switch screen')
        await pilot.press('down')
        await pilot.press('enter')
        await wait(pilot, lambda: isinstance(app.screen, ConfirmModal), 'switch confirm dialog')
        T.cdswap.ZH = True   # the "no login snapshot yet" line comes from cli.py: match the Chinese text
        await pilot.press('y')
        await wait(pilot, lambda: isinstance(app.screen, T.ProgressModal) and app.screen._done, 'switch finished')
        T.cdswap.ZH = False
        out = '\n'.join(app.screen._lines)
        assert '還沒有登入快照' in out and T.cdswap.has_login(state, A), out
        await pilot.press('enter')
        await wait(pilot, lambda: 'saved' in next(l for l in app.screen.query_one(T.AppAccountsPanel).render().plain.splitlines() if 'a@example.com' in l), 'A is marked saved')

    # same Team org: both cswap accounts carry the same org UUID; each must still map to its own app account
    app.app_accounts = ({A: (os.path.join(root, A, OA), 1), B: (os.path.join(root, B, OA), 1)}, A)
    team = tuple(replace(a, org_uuid=OA) for a in snap.accounts)
    assert app.app_account_of(team) == {'1': A, '2': B}, app.app_account_of(team)
    ids['2'] = {'email': 'someone-else@example.com', 'uuid': B}
    assert app.app_account_of(team) == {'1': A}, 'a slot whose email differs is not trusted, and the shared org must not guess'
    print('cdswap UI self-test: all passed')


if __name__ == '__main__':
    asyncio.run(scenario())

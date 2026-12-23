"""cdswap full-screen UI: reuses the Textual UI of claude-swap (cswap) directly.

The theme, stylesheet, account cards, usage bars, account-switch screen, confirm dialogs and
usage polling are all cswap's own code. Only these are replaced: the main menu (cdswap's
switch / sync / restore), the "● active" marker (now the account Claude Desktop is signed in
to), the label (adds the session count), an extra sync-status line under the panel, and the
window that shows live progress while an action runs.

Launched by `cdswap` (interactive terminal, no arguments) inside cdswap's own environment,
where claude-swap is a dependency. If claude-swap's internals change, importing this module
raises ImportError and `cli.launch_tui` falls back to the text list.
Reference versions: claude-swap 0.24.1, textual 8.2.8.
"""
import argparse
import contextlib
import io
import os
import sys
import time
from dataclasses import replace

from . import cli as cdswap

try:
    from rich.markup import escape
    from rich.text import Text
    from textual.binding import Binding
    from textual.containers import Vertical, VerticalScroll
    from textual.screen import ModalScreen
    from textual.widgets import Footer, Label, ListView, LoadingIndicator, Static
    from claude_swap.switcher import ClaudeAccountSwitcher
    from claude_swap.tui.app import CswapApp
    from claude_swap.tui.dashboard import DashboardScreen, SwitchScreen
    from claude_swap.tui.modals import ConfirmModal
    from claude_swap.tui.widgets import AccountsPanel
    from claude_swap.tui.theme import Palette
except Exception as e:  # claude-swap changed its internals: cli.launch_tui catches this and falls back to text mode
    raise ImportError(f'claude-swap UI components: {e}') from e

# UI text is English like cswap's; the detailed switch / sync / restore output is cdswap's own report
QUIT_NOTE = 'Claude Desktop quits first (running sessions stop) and reopens when done.'


def sync_status(p):
    """Status line under the panel: what is left to sync; adds a hint when the app detects terminal sessions not yet imported."""
    c, parts = p['count'], []
    if c['new'] or c['upd'] or c['del']:
        parts.append(f"sessions +{c['new']} ~{c['upd']}" + (f" -{c['del']}" if c['del'] else ''))
    if c['sched']:
        parts.append(f"routines {c['sched']}")
    if p['conflicts']:
        parts.append(f"{len(p['conflicts'])} to decide")
    status = f"sync needed · {' · '.join(parts)}   press y to sync" if parts else 'all accounts in sync'
    if p.get('relink'):
        status += f"\n{p['relink']} session{'s' if p['relink'] > 1 else ''} cut off from the phone: run cdswap sync --relink in a terminal"
    if p.get('join'):
        status += f"\n{p['join']} phone session{'s' if p['join'] > 1 else ''} with the same name in several accounts: to use one for all, run cdswap sync --join in a terminal"
    n = p.get('importable')   # terminal sessions detected by the app itself: imported from the app menu; cdswap does not write them
    return status + (f"\n{n} terminal session{'s' if n > 1 else ''} to import: Troubleshooting › Import Claude Code CLI Sessions…"
                     if n else '')


class AppAccountsPanel(AccountsPanel):
    """cswap's accounts panel (the snapshot is now based on the app's account) with a sync-status line underneath."""

    def render(self) -> Text:
        text = super().render()
        if self.app.snapshot is not None:
            text.append('\n\n')
            text.append(self.app.status_line, style=Palette.from_theme(self.app.current_theme).muted)
        return text


class CdDashboardScreen(DashboardScreen, inherit_bindings=False):   # Textual 8: a class argument is needed to not inherit cswap's w/g/f bindings
    """cswap's main screen (accounts panel + nested menu), with the menu replaced by cdswap's actions."""

    BINDINGS = [
        Binding('s', 'open_switch', 'Switch account'),
        Binding('y', 'sync', 'Sync accounts'),
        Binding('r', 'restore', 'Restore'),
        Binding('escape,left', 'menu_back', 'Back', show=False),
        Binding('q', 'app.quit', 'Quit'),
        Binding('j', 'cursor_down', show=False),
        Binding('k', 'cursor_up', show=False),
    ]

    def compose(self):
        yield AppAccountsPanel(id='accounts-panel')
        yield Static('', id='menu-title')
        yield ListView(id='menu')
        yield Footer()

    def _root_entries(self):
        return [
            ('Switch account…', 'switch'),
            ('Add account…', 'add'),
            ('Sync accounts…', 'sync'),
            ('Restore…', 'restore-menu'),
            (f"Terminal follows app: {'on' if cdswap.settings(self.app.state_dir).get('link_cli') else 'off'}", 'link-cli'),
            ('Theme…', 'theme-menu'),
            ('Quit', 'quit'),
        ]

    def _restore_entries(self):
        entries = [(f'{b[:4]}-{b[4:6]}-{b[6:8]} {b[9:11]}:{b[11:13]}:{b[13:15]}{b[15:]}', f'restore:{b}')
                   for b in reversed(cdswap.backups(self.app.state_dir))]
        return entries + [('← back', 'back')]

    async def _dispatch(self, action_id):
        if action_id == 'sync':
            self.app.start_sync()
        elif action_id == 'add':   # like cswap: Add account… expands into a submenu
            await self._push_menu('add account', [('Save current login', 'add-current'),
                                                  ('Sign in a new account…', 'add-new'), ('← back', 'back')])
        elif action_id == 'add-current':
            self.app.confirm_add()
        elif action_id == 'add-new':
            self.app.confirm_add_new()
        elif action_id == 'restore-menu':
            await self._push_menu('restore', self._restore_entries())
        elif action_id.startswith('restore:'):
            self.app.confirm_restore(action_id.split(':', 1)[1])
        elif action_id == 'link-cli':   # when the app switches, the terminal cswap follows (stored in the state dir's settings.json)
            cdswap.set_setting(self.app.state_dir, 'link_cli', not cdswap.settings(self.app.state_dir).get('link_cli'))
            entries = self._root_entries()
            self._menu_stack[-1] = (self._menu_stack[-1][0], entries)
            await self._render_menu()
            self.query_one('#menu', ListView).index = [a for _, a in entries].index('link-cli')
        else:
            await super()._dispatch(action_id)

    def action_sync(self):
        self.app.start_sync()

    async def action_restore(self):
        await self._push_menu('restore', self._restore_entries())


class CdSwitchScreen(SwitchScreen, inherit_bindings=False):
    """cswap's switch screen; it switches the account Claude Desktop is signed in to (cswap's best pick is removed)."""

    BINDINGS = [
        Binding('enter', 'select_highlighted', 'Switch', priority=True),
        Binding('escape,q,s', 'back', 'Back'),
        Binding('j', 'cursor_down', show=False),
        Binding('k', 'cursor_up', show=False),
    ]

    def on_mount(self):
        super().on_mount()
        self.query_one('#list-title', Static).update('switch Claude Desktop to which account?')


class LineWriter(io.TextIOBase):
    """Feeds each line cdswap prints into the progress window as it happens."""

    def __init__(self, emit):
        self.emit, self.buf = emit, ''

    def write(self, s):
        self.buf += s
        while '\n' in self.buf:
            line, self.buf = self.buf.split('\n', 1)
            self.emit(line)
        return len(s)

    def flush(self):
        if self.buf:
            self.emit(self.buf)
            self.buf = ''


class ProgressModal(ModalScreen[None]):
    """Shows each step live while running (reuses cswap's modal styles); can be closed only once finished."""

    # Centered with a translucent backdrop, same settings as cswap's own modals (cswap.tcss only names its own three modals)
    DEFAULT_CSS = '''
    ProgressModal { align: center middle; background: $background 60%; }
    #progress-spin { height: 1; margin-top: 1; }
    '''
    BINDINGS = [Binding('escape,q,enter', 'close', 'Close', show=False)]

    def __init__(self, title):
        super().__init__()
        self._title, self._lines, self._done, self._t0 = title, [], False, time.time()

    def compose(self):
        with Vertical(classes='modal-box modal-box-wide'):
            yield Label(self._title, classes='modal-title', id='progress-title')
            with VerticalScroll(classes='modal-output', id='progress-scroll'):
                yield Static('', id='progress-log')
            yield LoadingIndicator(id='progress-spin')
            yield Static('', classes='modal-hint', id='progress-hint')

    def on_mount(self):
        self.set_interval(1.0, self._tick)
        self._tick()

    def _tick(self):
        if not self._done:
            self.query_one('#progress-hint', Static).update(f'working… {int(time.time() - self._t0)}s · {QUIT_NOTE}')

    def add_line(self, line):
        self._lines.append(line)
        self.query_one('#progress-log', Static).update(Text.from_ansi('\n'.join(self._lines)))
        self.query_one('#progress-scroll', VerticalScroll).scroll_end(animate=False)

    def finish(self, ok):
        self._done = True
        self.query_one('#progress-spin', LoadingIndicator).remove()
        self.query_one('#progress-title', Label).update(f"{self._title} — {'done' if ok else 'failed'}")
        self.query_one('#progress-hint', Static).update(f"{int(time.time() - self._t0)}s · enter close")

    def action_close(self):
        if self._done:
            self.dismiss(None)


class CdswapApp(CswapApp):
    TITLE = 'cdswap'
    # Textual resolves a relative CSS_PATH against the subclass's folder: point explicitly at the stylesheet installed with cswap
    CSS_PATH = os.path.join(os.path.dirname(sys.modules[CswapApp.__module__].__file__), 'cswap.tcss')

    def __init__(self, switcher, *, root, state_dir, detected=None):
        super().__init__(switcher, start='dashboard', detected=detected)
        self.root, self.state_dir = root, state_dir
        self.app_accounts = ({}, None)   # ({account UUID: (home org dir, session count)}, account the app is signed in to)
        self.status_line = 'checking sync status…'
        self.plan = None
        # Make cswap's snapshot follow the app's account: active = the account the app is signed in to, label gets the session count (tests swap _raw_take)
        self._raw_take = self.source.take
        self.source.take = lambda **kw: self._adapt(self._raw_take(**kw))

    def _adapt(self, snap):
        counts, known = self.app_accounts
        current = cdswap.current_account(self.root)   # re-read on every poll: the user may have switched accounts inside the app
        if current != known:
            self.app_accounts = (counts, current)
            try:
                self.call_from_thread(self.refresh_app_state)   # account changed: rescan session counts and sync status
            except RuntimeError:
                pass
        accs, active = [], None
        owner = self.app_account_of(snap.accounts)
        for acc in snap.accounts:
            acct = owner.get(acc.number)
            n = counts[acct][1] if acct else None
            on = acct is not None and acct == current
            active = acc.number if on else active
            tag = f'{acc.display_tag} · {n} sessions' if n is not None else f'{acc.display_tag} · no sessions yet'
            if acct is not None and cdswap.has_login(self.state_dir, acct):
                tag += ' · saved'   # like cswap's managed accounts: login saved, can be switched to directly
            accs.append(replace(acc, is_active=on, org_name=tag))
        return replace(snap, accounts=tuple(accs), active_number=active)

    def app_account_of(self, accounts):
        """{cswap number: app account UUID}, matched the same way as `cdswap list` (by account UUID, or a one-to-one org)."""
        homes = {a: d for a, (d, _) in self.app_accounts[0].items()}
        cs = []
        for acc in accounts:
            try:
                ident = self.switcher.account_identity(acc.number)
                u = ident['uuid'] if ident.get('email') == acc.email else ''
            except Exception:
                u = ''
            cs.append((acc.number, acc.email, u, acc.org_uuid))
        out = {}
        for a in homes:
            n, _ = cdswap.cswap_of(cs, a, homes)
            if n is not None:
                out[n] = a
        return out

    def push_screen(self, screen, *args, **kwargs):
        if type(screen) is DashboardScreen:   # swap the screens cswap pushes for cdswap's versions
            screen = CdDashboardScreen()
        elif type(screen) is SwitchScreen:
            screen = CdSwitchScreen()
        return super().push_screen(screen, *args, **kwargs)

    def on_mount(self):
        super().on_mount()
        self.refresh_app_state()

    # -- cdswap data (disk scans run in a background thread) --
    def refresh_app_state(self):
        self.run_worker(self._scan, thread=True, group='cdswap-scan', exit_on_error=False)

    def _scan(self):
        try:
            homes, _, _ = cdswap.discover(self.root, cdswap.load_state(self.state_dir).get('homes', {}))
            counts = {a: (d, sum(1 for f in os.listdir(d) if f.startswith('local_') and f.endswith('.json')))
                      for a, d in homes.items()}
            full = cdswap.plan_now(self.root, self.state_dir)
            # Keep only the summary the screen needs: the full plan carries every session's data (a few hundred MB) and must not stay resident
            p = {k: full[k] for k in ('count', 'conflicts', 'relink', 'join')}
            p['pending'] = bool(full['writes'] or full['removes'])
            p['importable'] = cdswap.importable_cli()
            del full
            status = sync_status(p)
        except cdswap.FormatError as e:
            counts, p, status = {}, None, f'stopped — app data format changed: {e}'
        except Exception as e:   # an exception in the background thread must not leave the status line stuck on "checking"
            counts, p, status = {}, None, f'cannot read sync status: {e}'
        self.call_from_thread(self._apply_scan, counts, cdswap.current_account(self.root), p, status)

    def _apply_scan(self, counts, current, p, status):
        self.app_accounts, self.plan, self.status_line = (counts, current), p, status
        self.request_refresh()
        for panel in self.query(AppAccountsPanel):
            panel.refresh(layout=True)

    # -- Actions: show each line of cdswap's output live in the progress window --
    def run_cdswap(self, title, argv):
        if self.busy:
            self.notify('Another action is still running', severity='warning')
            return
        self.busy = True
        modal = ProgressModal(title)
        self.push_screen(modal)

        def work():
            writer = LineWriter(lambda line: self.call_from_thread(modal.add_line, line))
            saved_stdin, sys.stdin = sys.stdin, io.StringIO()
            try:
                with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                    try:
                        rc = cdswap.main(argv + ['--root', self.root, '--state', self.state_dir])
                    except SystemExit as e:
                        print(e)
                        rc = 1
                    except Exception as e:
                        print(cdswap.t(f'Error: {e}', f'錯誤：{e}'))
                        rc = 1
                writer.flush()
            finally:
                sys.stdin = saved_stdin
            self.call_from_thread(self._run_done, modal, rc == 0)
        self.run_worker(work, thread=True, group='cdswap-action', exit_on_error=False)

    def _run_done(self, modal, ok):
        self.busy = False
        modal.finish(ok)
        self.refresh_app_state()

    def start_sync(self):
        if self.plan is None:
            self.notify('Still checking sync status…', severity='warning')
            return
        if not self.plan['pending']:
            self.notify('All accounts already in sync')
            return
        p = self.plan
        lines = [sync_status(p).replace('   press y to sync', '')]
        lines += [f'⚠ {sid[6:14]} “{t[:30]}” was deleted in one account but has newer activity — left as is'
                  for sid, t in p['conflicts']]
        self.push_screen(
            ConfirmModal(escape('\n'.join(lines) + '\n\n' + QUIT_NOTE), title='Sync accounts', yes_label='Sync'),
            lambda ok: ok and self.run_cdswap('Sync accounts', ['sync', '-y']))

    def do_switch(self, number):
        """An account was chosen on cswap's switch screen (SwitchScreen pops itself first, so the confirm dialog is deferred)."""
        self.call_later(self._confirm_switch, number)

    def _confirm_switch(self, number):
        snap = self.snapshot
        acc = next((a for a in (snap.accounts if snap else ()) if a.number == number), None)
        acct = self.app_account_of(snap.accounts).get(number) if acc else None
        if acct is None:
            self.notify('This account has no Claude Desktop sessions yet — log into it in the app once', severity='warning')
            return
        if acc.is_active and cdswap.has_tokens(os.path.dirname(self.root)):
            self.notify(f'Claude Desktop is already on {acc.email}')
            return
        first = '' if cdswap.has_login(self.state_dir, acct) else \
            '\n\nFirst switch to this account: the app reopens at the sign-in screen — sign into it once; later switches are direct.'
        self.push_screen(
            ConfirmModal(escape(f'Switch Claude Desktop to {number}: {acc.email}?\n\n'
                                f'Sessions, archives and routines are synced on the way.{first}\n\n{QUIT_NOTE}'),
                         title='Switch account', yes_label='Switch'),
            lambda ok: ok and self.run_cdswap(f'Switch to {number}: {acc.email}', ['switch', acct, '-y']))

    def action_switch_best(self):   # cswap's best pick switches the CLI account; not used here
        pass

    def confirm_add(self):
        current, snap = self.app_accounts[1], self.snapshot
        owner = self.app_account_of(snap.accounts) if snap else {}
        acc = next((a for a in (snap.accounts if snap else ()) if owner.get(a.number) == current), None)
        who = f'{acc.number}: {acc.email}' if acc else str(current)[:8]
        self.push_screen(
            ConfirmModal(escape(f'Save the current Claude Desktop login ({who}) so you can switch back to it directly?\n\n{QUIT_NOTE}'),
                         title='Add account', yes_label='Add'),
            lambda ok: ok and self.run_cdswap(f'Add account {who}', ['add', '-y']))

    def confirm_add_new(self):
        self.push_screen(
            ConfirmModal(escape('Sign in a new account?\n\nThe current login is saved first, then Claude Desktop is signed out '
                                'on this Mac only (the saved login stays valid) and reopens at the sign-in screen. '
                                'Open the Code tab once in the new account so cdswap can find it.\n\n' + QUIT_NOTE),
                         title='Add account', yes_label='Sign in'),
            lambda ok: ok and self.run_cdswap('Sign in a new account', ['add', '--new', '-y']))

    def confirm_restore(self, bid):
        self.push_screen(
            ConfirmModal(escape(f'Restore backup {bid}?\n\nSessions and routines go back to how they were before that sync. '
                                f'The current state is backed up first, so this can be undone.\n\n{QUIT_NOTE}'),
                         title='Restore', yes_label='Restore'),
            lambda ok: ok and self.run_cdswap(f'Restore {bid}', ['restore', bid, '-y']))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='cdswap tui')
    ap.add_argument('--root', default=cdswap.DEFAULT_ROOT)
    ap.add_argument('--state', default=cdswap.DEFAULT_STATE)
    args = ap.parse_args(argv)
    from claude_swap.appearance import detect_terminal_background, drain_stdin
    try:   # like cswap: detect the terminal background before the driver starts
        detected = detect_terminal_background()
    except Exception:
        detected = None
    app = CdswapApp(ClaudeAccountSwitcher(), root=os.path.abspath(args.root), state_dir=args.state, detected=detected)
    try:
        drain_stdin()
    except Exception:
        pass
    app.run()
    return app.return_code or 0


if __name__ == '__main__':
    sys.exit(main())

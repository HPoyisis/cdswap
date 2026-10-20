#!/usr/bin/env python3
r"""cdswap Windows read-only probe: finds where the Claude Desktop app keeps its data on this Windows machine,
how it is installed and which processes it runs, so cdswap's Windows support can be built on facts.

Read-only: it never modifies or deletes any app file and never prints credentials (config files are listed
by key name only, account and org UUIDs are cut to 8 characters, the home directory is shown as ~).
It only writes the report file (by default under probe-out\ next to this script) and, in the temp folder,
creates one test symlink and deletes it again.

Usage (PowerShell, with the Claude app running), from the repo root:
  python tools\probe_windows.py
Optional second step (closes the Claude app and the sessions running in it; asks for confirmation first):
  python tools\probe_windows.py --quit-test
    Sends only a normal close signal (taskkill without /F) to see whether the app exits cleanly,
    then tries to reopen it with its Start menu AppID.
Run on a Mac it is a self-test (reads ~/Library/Application Support/Claude, skips Windows-only items).
"""
import argparse
import json
import locale
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime

WIN = sys.platform == 'win32'
HOME = os.path.expanduser('~')
APPDATA = os.environ.get('APPDATA', '')
LOCAL = os.environ.get('LOCALAPPDATA', '')
LOGIN_KEYS = ('oauth:tokenCache', 'oauth:tokenCacheV2', 'lastKnownAccountUuid', 'bootSidebarPlaceholder')
OUT = []


UUID = re.compile(r'\b([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)
EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+')


def say(s=''):
    OUT.append(EMAIL.sub('<email>', UUID.sub(r'\1…', str(s))))   # the report goes to the cloud: UUIDs keep only 8 chars, emails are masked


def red(p):
    """Replace the home directory with ~ (the report is synced to the cloud; keep the user name out of it)."""
    p = str(p)
    return '~' + p[len(HOME):] if HOME and p.lower().startswith(HOME.lower()) else p


def short(s):
    return str(s)[:8]


def section(title, fn, *a):
    say(f'\n## {title}')
    try:
        fn(*a)
    except Exception as e:   # the probe should bring back as much as it can; one failing section must not stop it
        say(f'(this section failed: {type(e).__name__}: {red(e)})')


def ps(cmd):
    """Run PowerShell and return the parsed JSON (as a list); [] when there is no result."""
    full = '[Console]::OutputEncoding=[Text.Encoding]::UTF8; ' + cmd
    r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', full],
                       capture_output=True, encoding='utf-8-sig', errors='replace', timeout=90)   # utf-8-sig: PowerShell 5.1 may emit a BOM first
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    out = r.stdout.strip()
    if not out:
        return []
    d = json.loads(out)
    return d if isinstance(d, list) else [d]


def keys_of(path):
    with open(path, encoding='utf-8') as f:
        d = json.load(f)
    return d


def stat_line(p):
    st = os.stat(p)
    kind = 'dir' if os.path.isdir(p) else f'{st.st_size} B'
    return f'{kind}, modified {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}'


# ---------- sections ----------

def env_info():
    say(f'System: {platform.system()} {platform.release()} {platform.version()} ({platform.machine()})')
    say(f'Python: {platform.python_version()}, {red(sys.executable)}, utf8_mode={sys.flags.utf8_mode}, '
        f'preferred encoding={locale.getpreferredencoding(False)}, filename encoding={sys.getfilesystemencoding()}')
    for t in ('python', 'python3', 'py', 'uv', 'cswap', 'claude', 'git', 'bash'):
        w = shutil.which(t)
        say(f'  which {t}: {red(w) if w else "-"}')
    say(f'~/.local/bin on PATH: {"yes" if any(os.path.normcase(p).rstrip(os.sep).endswith(os.path.normcase(os.path.join(".local", "bin"))) for p in os.environ.get("PATH", "").split(os.pathsep)) else "no"}')
    say(f'~/.claude/.credentials.json: {"present" if os.path.isfile(os.path.join(HOME, ".claude", ".credentials.json")) else "absent"} (existence only, never read)')
    say(f'~/.claude/projects: {"present" if os.path.isdir(os.path.join(HOME, ".claude", "projects")) else "absent"}')
    d = tempfile.mkdtemp(prefix='cdswap-probe-')
    try:
        os.symlink(os.path.join(d, 'a'), os.path.join(d, 'b'))
        say('Creating a symlink with normal privileges: allowed')
    except OSError as e:
        say(f'Creating a symlink with normal privileges: not allowed ({type(e).__name__}, winerror={getattr(e, "winerror", None)})')
    finally:
        shutil.rmtree(d, ignore_errors=True)


def install_info():
    if not WIN:
        say('(not Windows, skipped)')
        return
    for p in (os.path.join(LOCAL, 'AnthropicClaude'), os.path.join(LOCAL, 'Programs', 'Claude'),
              os.path.join(LOCAL, 'Programs', 'claude-desktop'), os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Claude')):
        if os.path.isdir(p):
            say(f'Install folder {red(p)}: {", ".join(sorted(os.listdir(p))[:30])}')
        else:
            say(f'Install folder {red(p)}: none')
    pk = os.path.join(LOCAL, 'Packages')
    hits = [n for n in (os.listdir(pk) if os.path.isdir(pk) else []) if 'claude' in n.lower() or 'anthropic' in n.lower()]
    say(f'Claude-related entries in %LOCALAPPDATA%\\Packages: {hits or "none"}')
    for a in ps("Get-AppxPackage | Where-Object { $_.Name -like '*Claude*' -or $_.Publisher -like '*Anthropic*' } | "
                "Select-Object Name,PackageFamilyName,Version,SignatureKind,InstallLocation | ConvertTo-Json -Compress"):
        say(f'MSIX package: {a.get("Name")}, {a.get("PackageFamilyName")}, version {a.get("Version")}, {a.get("SignatureKind")}, {red(a.get("InstallLocation"))}')
    for a in ps("Get-StartApps | Where-Object { $_.Name -like '*Claude*' } | ConvertTo-Json -Compress"):
        say(f'Start menu: {a.get("Name")} -> AppID {red(a.get("AppID"))}')


def candidates():
    if not WIN:
        return [os.path.expanduser('~/Library/Application Support/Claude')]
    c = [os.path.join(APPDATA, 'Claude'), os.path.join(LOCAL, 'Claude')]
    pk = os.path.join(LOCAL, 'Packages')
    for n in sorted(os.listdir(pk)) if os.path.isdir(pk) else []:
        if 'claude' in n.lower() or 'anthropic' in n.lower():
            c += [os.path.join(pk, n, 'LocalCache', 'Roaming', 'Claude'), os.path.join(pk, n, 'LocalCache', 'Local', 'Claude')]
    return c


def userdata(d):
    if not os.path.isdir(d):
        say('does not exist')
        return
    for n in sorted(os.listdir(d)):
        say(f'  {n}: {stat_line(os.path.join(d, n))}')

    cp = os.path.join(d, 'config.json')
    if os.path.isfile(cp):
        cfg = keys_of(cp)
        say(f'config.json keys: {sorted(cfg)[:60]}')
        say('  login keys: ' + ', '.join(f'{k}={"present" if k in cfg else "absent"}' for k in LOGIN_KEYS))
        say(f'  lastKnownAccountUuid first 8 chars: {short(cfg.get("lastKnownAccountUuid"))}')
    ops = os.path.join(d, 'cowork-enabled-cli-ops.json')
    if os.path.isfile(ops):
        o = keys_of(ops)
        say(f'cowork-enabled-cli-ops.json keys: {sorted(o)}, ownerAccountId first 8 chars: {short(o.get("ownerAccountId"))}')
    dc = os.path.join(d, 'claude_desktop_config.json')
    if os.path.isfile(dc):
        c = keys_of(dc)
        say(f'claude_desktop_config.json top-level keys: {sorted(c)}')
        sec = ((c.get('preferences') or {}).get('epitaxyPrefs') or {}).get('dframe-code-sections')
        say(f'  preferences.epitaxyPrefs.dframe-code-sections: {"absent" if sec is None else f"{len(sec)} keys"}')
    ls = os.path.join(d, 'Local State')
    if os.path.isfile(ls):
        say(f'Local State top-level keys: {sorted(keys_of(ls))}')
    for rel in ('Cookies', 'Cookies-journal', os.path.join('Network', 'Cookies'), os.path.join('Network', 'Cookies-journal')):
        p = os.path.join(d, rel)
        if os.path.exists(p):
            try:
                open(p, 'rb').close()   # only test whether it opens (Windows may lock it while the app runs); never read the content
                o = 'can be opened'
            except OSError as e:
                o = f'cannot be opened ({type(e).__name__}, winerror={getattr(e, "winerror", None)})'
            say(f'{rel}: {stat_line(p)}, while the app is running it {o}')
        else:
            say(f'{rel}: absent')
    for sub in ('IndexedDB', os.path.join('Local Storage', 'leveldb'), 'claude-code', 'logs'):
        p = os.path.join(d, sub)
        say(f'{sub}: {sorted(os.listdir(p))[:20] if os.path.isdir(p) else "absent"}')
    for log in (os.path.join(d, 'logs', 'main.log'),):
        if os.path.isfile(log):
            with open(log, 'rb') as f:
                f.seek(max(0, os.path.getsize(log) - 2_000_000))
                tail = f.read().decode('utf-8', 'replace')
            probes = re.findall(r'\[CCD-SessionRecovery\] (?:Probe: \d+ importable|Recovery complete: recovered=\d+)', tail)
            say(f'logs/main.log: {stat_line(log)}, {len(probes)} CLI import log entries, last one: {probes[-1] if probes else "-"}')

    root = os.path.join(d, 'claude-code-sessions')
    if not os.path.isdir(root):
        say('claude-code-sessions: absent')
        return
    keys = set()
    for a in sorted(os.listdir(root)):
        ap = os.path.join(root, a)
        if not os.path.isdir(ap):
            say(f'claude-code-sessions/{a} (file)')
            continue
        for o in sorted(os.listdir(ap)):
            op = os.path.join(ap, o)
            if not os.path.isdir(op):
                continue
            fs = os.listdir(op)
            loc = [f for f in fs if f.startswith('local_') and f.endswith('.json')]
            say(f'  account {short(a)} / org {short(o)}: {len(loc)} local_*.json, {sum(f.startswith("deleted_") for f in fs)} deleted_*, '
                f'other: {sorted(f for f in fs if not f.startswith(("local_", "deleted_")))}')
            for f in loc[:20]:
                try:
                    keys |= set(keys_of(os.path.join(op, f)))
                except (OSError, ValueError):
                    pass
    say(f'  union of session file keys: {sorted(keys)}')


def procs():
    """Return [{pid, ppid, name, exe, type}]; type = Electron's --type value, None if absent (main process or CLI)."""
    if not WIN:   # Mac self-test: likewise take only --type from the command line
        args = {}
        for line in subprocess.run(['ps', '-axww', '-o', 'pid=,args='], capture_output=True, text=True).stdout.splitlines():
            pid, _, rest = line.strip().partition(' ')
            m = re.search(r'--type=(\S+)', rest)
            args[pid] = m.group(1) if m else None
        rows = []
        for line in subprocess.run(['ps', '-axo', 'pid=,ppid=,comm='], capture_output=True, text=True).stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) == 3 and 'claude' in parts[2].lower():
                rows.append({'pid': int(parts[0]), 'ppid': int(parts[1]), 'name': os.path.basename(parts[2]), 'exe': parts[2], 'type': args.get(parts[0])})
        return rows
    rows = []
    for p in ps("Get-CimInstance Win32_Process | Where-Object { $_.Name -like '*claude*' } | "
                "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress"):
        m = re.search(r'--type=(\S+)', p.get('CommandLine') or '')   # keep only --type, drop the rest of the command line
        rows.append({'pid': p['ProcessId'], 'ppid': p['ParentProcessId'], 'name': p['Name'],
                     'exe': p.get('ExecutablePath') or '', 'type': m.group(1) if m else None})
    return rows


def main_pids(rows):
    """Electron main process = no --type, and it has child processes that do carry --type."""
    parents = {r['ppid'] for r in rows if r['type']}
    return [r for r in rows if not r['type'] and r['pid'] in parents]


def proc_info():
    rows = procs()
    for r in rows:
        say(f'  pid {r["pid"]} (parent {r["ppid"]}) {r["name"]} type={r["type"] or "-"} {red(r["exe"])}')
    say(f'{len(rows)} in total; identified as the app main process: {[(m["pid"], red(m["exe"])) for m in main_pids(rows)] or "not found"}')


def quit_test():
    if not WIN:
        say('(not Windows, skipped)')
        return
    mains = main_pids(procs())
    if len(mains) != 1:
        say(f'Not exactly one main process ({len(mains)} found), not testing')
        return
    m = mains[0]
    exe = m['exe'].lower()
    if input(f'\nThis sends a normal close signal to {red(m["exe"])} (pid {m["pid"]}); the Claude app and the sessions running in it will be closed. Type yes to confirm: ').strip() != 'yes':
        say('Cancelled by the user')
        return
    r = subprocess.run(['taskkill', '/PID', str(m['pid'])], capture_output=True, encoding='oem', errors='replace')   # taskkill prints in the console code page
    say(f'taskkill (without /F) exit={r.returncode}: {(r.stdout or r.stderr).strip()[:200]}')
    left = None
    for i in range(40):
        time.sleep(0.5)
        left = [p for p in procs() if p['exe'].lower() == exe]
        if not left:
            say(f'All processes with the same path exited after {(i + 1) / 2:.1f} s')
            break
    else:
        say(f'After 20 s, {len(left)} processes with the same path remain: {[(p["pid"], p["type"]) for p in left]} (not force-killed; quit it yourself from the system tray)')
        return
    apps = ps("Get-StartApps | Where-Object { $_.Name -like '*Claude*' } | ConvertTo-Json -Compress")
    if not apps:
        say('Claude not found in the Start menu, cannot test reopening; open the app manually')
        return
    aid = apps[0]['AppID']
    subprocess.run(['explorer.exe', f'shell:AppsFolder\\{aid}'])
    for i in range(40):
        time.sleep(0.5)
        if main_pids(procs()):
            say(f'Reopened with explorer.exe shell:AppsFolder\\{red(aid)}: main process appeared after {(i + 1) / 2:.1f} s')
            return
    say(f'Reopened with shell:AppsFolder\\{red(aid)}: no main process within 20 s; open the app manually')


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='replace')
    ap = argparse.ArgumentParser(description='cdswap Windows read-only probe')
    ap.add_argument('--quit-test', action='store_true', help='(closes the app) test whether a normal close signal makes the app exit cleanly, then reopen it')
    ap.add_argument('--out', help='report path (default: probe-out\\windows-<time>.txt next to this script)')
    a = ap.parse_args()
    say(f'# cdswap Windows probe {datetime.now():%Y-%m-%d %H:%M:%S}{" (--quit-test)" if a.quit_test else ""}')
    section('Environment', env_info)
    section('Installation', install_info)
    for d in candidates():
        section(f'App data folder candidate {red(d)}', userdata, d)
    section('Claude-related processes', proc_info)
    if a.quit_test:
        section('Close / reopen test', quit_test)
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'probe-out',
                                f'{"windows" if WIN else "mac"}-{datetime.now():%Y%m%d-%H%M%S}.txt')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    text = '\n'.join(OUT) + '\n'
    with open(out, 'w', encoding='utf-8') as f:
        f.write(text)
    print(text)
    print(f'Report saved to: {out}')


if __name__ == '__main__':
    main()

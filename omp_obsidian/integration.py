"""Opt-in omp integration and systemd user timers. Never edit omp settings."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from .core import atomic_write, read_text, state_dir


_ASSETS = Path(__file__).with_name('assets')
_SKILLS = ('knowledge-recall', 'knowledge-distill', 'knowledge-curate')
_JOBS = {'review': 'hourly', 'check': 'weekly'}


def _agent_files(root):
    python = Path(sys.executable)
    for path in (root, python):
        if not path.is_absolute() or not str(path).isprintable() or '`' in str(path):
            raise ValueError('Expected an absolute path without controls or backticks.')
    command = shlex.join([str(python), '-P', '-m', 'omp_obsidian', '--vault', str(root)])
    agent = Path.home() / '.omp' / 'agent'
    extension = 'omp-obsidian.js'
    files = {agent / 'extensions' / extension: (_ASSETS / extension).read_bytes()}
    for name in _SKILLS:
        skill = Path('skills') / name / 'SKILL.md'
        template = (_ASSETS / skill).read_text(encoding='utf-8')
        files[agent / skill] = template.replace('omp-obsidian --vault @VAULT@', command).encode()
    return files


def _unit_arg(path, variable=None):
    # Both directives expand specifiers; only ExecStart expands variables.
    value = str(path)
    if not path.is_absolute() or not value.isprintable():
        raise ValueError('Expected an absolute printable path for systemd.')
    value = value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    value = f'{variable}={value}' if variable else value.replace('$', '$$')
    return f'"{value}"'


def _units(root):
    config = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config')
    if not config.is_absolute():
        raise ValueError('XDG_CONFIG_HOME must be absolute.')
    directory = config / 'systemd' / 'user'
    # Keep the venv's Python path (do not dereference its symlink). -P avoids
    # importing an unrelated module from the manager's working directory.
    command = f'{_unit_arg(Path(sys.executable))} -P -m omp_obsidian --vault {_unit_arg(root)}'
    environment = ''.join(
        f'Environment={_unit_arg(Path(value), name)}\n'
        for name in ('XDG_STATE_HOME', 'XDG_CACHE_HOME') if (value := os.getenv(name))
    )
    files = {}
    for job, frequency in _JOBS.items():
        stem = directory / f'omp-obsidian-{job}'
        files[stem.with_suffix('.service')] = (
            f'[Unit]\nDescription=OMP Obsidian {job}\n\n'
            f'[Service]\nType=oneshot\n{environment}ExecStart={command} {job}\nStandardOutput=null\n'
        ).encode()
        files[stem.with_suffix('.timer')] = (
            f'[Unit]\nDescription=OMP Obsidian {frequency} {job}\n\n'
            f'[Timer]\nOnCalendar={frequency}\nPersistent=true\n\n'
            '[Install]\nWantedBy=timers.target\n'
        ).encode()
    return files


def _systemctl(*args):
    result = subprocess.run(['systemctl', '--user', *args], text=True, stdout=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(f'systemctl --user {args[0]} failed. Check your systemd user manager.')
    return result.stdout


def _check_units(units):
    # Even a recorded unit can go missing, exposing a different unit with
    # the same name in a lower-priority directory. Never manage it by name.
    names = {path.name for path in units if not path.exists()}
    if not names:
        return
    # Passing names to list-unit-files returns 1 for an empty match on some
    # systemd versions. A successful unfiltered listing distinguishes errors.
    listing = _systemctl('list-unit-files', '--no-legend', '--no-pager')
    for line in listing.splitlines():
        fields = line.split(maxsplit=1)
        if fields and fields[0] in names:
            raise ValueError(f'Refusing to shadow existing systemd user unit: {fields[0]}')


def _ownership(root):
    manifest = state_dir(root) / 'integration.json'
    try:
        hashes = json.loads(read_text(manifest))
    except FileNotFoundError:
        return manifest, {}
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError(f'Invalid installation record: {manifest}')
    owned = {Path(name): digest for name, digest in hashes.items()}
    # Never take arbitrary deletion targets from disk.
    known = _agent_files(root).keys() | _units(root).keys()
    if not owned.keys() <= known or not all(isinstance(h, str) for h in owned.values()):
        raise ValueError(f'Check installation record and configuration paths: {manifest}')
    return manifest, owned


def _record(manifest, owned):
    data = {str(path): digest for path, digest in owned.items()}
    atomic_write(manifest, json.dumps(data, indent=2) + '\n')


def _unchanged(path, digest):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        return False
    if not path.exists():
        return True
    return digest is not None and path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def install(args):
    root = args.vault
    files = _agent_files(root)
    units = _units(root) if args.schedule else {}
    files.update(units)
    manifest, owned = _ownership(root)
    pending = {}
    for path, content in files.items():
        if not _unchanged(path, owned.get(path)):
            raise ValueError(f'Refusing to replace existing or modified file: {path}')
        if path.exists():
            if hashlib.sha256(content).hexdigest() != owned[path]:
                raise ValueError(f'Uninstall the old integration before updating: {path}')
        else:
            if path.name == 'SKILL.md' and path not in owned and path.parent.exists():
                raise ValueError(f'Refusing to install into existing skill: {path.parent}')
            pending[path] = content

    _check_units(units)

    created = []
    try:
        for path, content in pending.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as out:
                created.append(path)
                out.write(content)
            owned[path] = hashlib.sha256(content).hexdigest()
        if created:
            _record(manifest, owned)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        raise

    if units:
        # Keep the ownership record even if activation fails partway through:
        # uninstall can still disable the timers and remove their units safely.
        _systemctl('daemon-reload')
        _systemctl('enable', '--now', *(p.name for p in units if p.suffix == '.timer'))
        print('Enabled hourly review and weekly check user timers.')
    print(f'Installed omp skills and reminder for {root}. Restart omp to load them.')
    return 0


def uninstall(args):
    manifest, owned = _ownership(args.vault)
    if not owned:
        print('No integration recorded for this vault.')
        return 0
    changed = {path for path, digest in owned.items() if not _unchanged(path, digest)}
    units = {p for p in owned if p.suffix in ('.timer', '.service')}
    if changed & units:
        print('Modified units: leaving the schedule in place.', file=sys.stderr)
        changed.update(units)
    elif units:
        _check_units(units)
        _systemctl('disable', '--now', *(p.name for p in units if p.suffix == '.timer'))
    for path in owned:
        if path in changed:
            print(f'Preserved: {path}', file=sys.stderr)
        elif path.exists():
            path.unlink()
            if path.name == 'SKILL.md' and not any(path.parent.iterdir()):
                path.parent.rmdir()
    if changed & units:
        _record(manifest, {path: owned[path] for path in units})
    else:
        manifest.unlink()
        if units:
            _systemctl('daemon-reload')
    print('Removed unchanged integrations. Restart omp. Vault data was not removed.')
    return int(bool(changed))


def register(subparsers):
    add = subparsers.add_parser('install', help='install three skills and a reminder in ~/.omp/agent')
    add.add_argument('--schedule', action='store_true', help='enable systemd user timers for review and check')
    add.set_defaults(func=install)
    remove = subparsers.add_parser('uninstall', help='remove unmodified omp integrations and user timers')
    remove.set_defaults(func=uninstall, requires_vault=False)

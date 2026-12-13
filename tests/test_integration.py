import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from omp_obsidian.integration import _units


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.agent = self.home / '.omp' / 'agent'
        self.extension = self.agent / 'extensions' / 'omp-obsidian.js'
        self.skill = self.agent / 'skills' / 'knowledge-recall' / 'SKILL.md'
        self.vault = self.home / "Team's notes %n $USER"
        # No access to the host's user bus or systemctl, even on failure paths.
        self.env = {'HOME': str(self.home), 'PATH': str(self.home / 'bin'),
                    'XDG_CONFIG_HOME': str(self.home / 'config')}
        self.run_cli('init')

    def run_cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'omp_obsidian', '--vault', str(self.vault), *args],
            cwd=Path(__file__).resolve().parents[1], env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def test_reinstall_then_uninstall_leaves_notes_and_other_files(self):
        self.run_cli('install')
        self.run_cli('install')
        self.assertFalse((self.home / 'config').exists())
        self.assertTrue(self.extension.is_file())
        for name in ('recall', 'distill', 'curate'):
            skill = self.agent / 'skills' / f'knowledge-{name}' / 'SKILL.md'
            example = next(section for section in skill.read_text(encoding='utf-8').split('`')
                           if '--vault' in section)
            argv = shlex.split(example)
            self.assertEqual(argv[0], sys.executable)
            self.assertEqual(argv[argv.index('--vault') + 1], str(self.vault))
        extra = self.skill.parent / 'extra.txt'
        extra.write_text('mine')
        self.run_cli('uninstall')
        self.run_cli('uninstall')
        self.assertEqual(extra.read_text(), 'mine')
        self.assertTrue((self.vault / 'Home.md').is_file())
        self.assertFalse(self.extension.exists())
        self.assertFalse(self.skill.exists())

    def test_existing_skill_aborts_before_writing_anything(self):
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text('mine')
        self.run_cli('install', status=1)
        self.run_cli('uninstall')
        self.assertFalse(self.extension.exists())
        self.assertEqual(self.skill.read_text(), 'mine')

    def test_modified_skill_survives_both_commands(self):
        self.run_cli('install')
        self.skill.write_text('custom guidance')
        self.run_cli('install', status=1)
        self.run_cli('uninstall', status=1)
        self.assertFalse(self.extension.exists())
        self.assertEqual(self.skill.read_text(), 'custom guidance')

    def test_linked_extension_directory_is_not_followed(self):
        self.agent.mkdir(parents=True)
        (self.agent / 'extensions').symlink_to(self.vault, target_is_directory=True)
        self.run_cli('install', status=1)
        self.assertFalse((self.vault / self.extension.name).exists())
        self.assertFalse(self.skill.exists())

    def test_schedule_preserves_existing_service(self):
        service = self.home / 'config/systemd/user/omp-obsidian-check.service'
        service.parent.mkdir(parents=True)
        service.write_text('mine')
        failure = self.run_cli('install', '--schedule', status=1)
        self.assertIn(str(service), failure.stderr)
        self.assertEqual(service.read_text(), 'mine')
        self.assertFalse(self.extension.exists())

    def test_systemd_arguments_escape_variable_and_specifier_expansion(self):
        files = {path.name: data.decode() for path, data in _units(self.vault).items()}
        for job, cadence in [('review', 'hourly'), ('check', 'weekly')]:
            service = files[f'omp-obsidian-{job}.service']
            timer = files[f'omp-obsidian-{job}.timer']
            self.assertIn(f'OnCalendar={cadence}\n', timer)
            self.assertIn(f'--vault "{self.home}/Team\'s notes %%n $$USER" {job}\n', service)

    @unittest.skipUnless(shutil.which('systemctl'), 'requires systemd')
    def test_clean_offline_systemd_inventory_and_name_collision(self):
        # Query the real client, offline. Never start or enable a timer.
        runtime = self.home / 'run'
        runtime.mkdir(mode=0o700)
        directory = self.home / 'config with spaces' / 'systemd/user'
        directory.mkdir(parents=True)
        env = dict(self.env, PATH=str(Path(shutil.which('systemctl')).parent),
                   SYSTEMD_OFFLINE='1', XDG_RUNTIME_DIR=str(runtime),
                   DBUS_SESSION_BUS_ADDRESS=f'unix:path={runtime}/bus',
                   XDG_CONFIG_HOME=str(directory.parent.parent), SYSTEMD_UNIT_PATH=str(directory))
        name = 'omp-obsidian-review.service'
        near_match = directory / f'other-{name}'
        near_match.write_text('[Service]\nExecStart=/bin/true\n')

        def inventory():
            return subprocess.run(
                [sys.executable, '-B', '-c',
                 'import sys; from pathlib import Path; from omp_obsidian.integration import _check_units; '
                 '_check_units({Path(sys.argv[1])})', self.home / 'missing' / name],
                cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True,
            )

        clean = inventory()
        self.assertEqual(clean.returncode, 0, clean.stderr)
        near_match.rename(directory / name)
        self.assertIn(f'Refusing to shadow existing systemd user unit: {name}', inventory().stderr)

    @unittest.skipUnless(shutil.which('node'), 'requires a JavaScript runtime')
    def test_only_launched_milestones_trigger_once_per_prompt(self):
        self.run_cli('install')
        script = r"""
            import assert from 'node:assert/strict';
            import {readFileSync} from 'node:fs';
            const source = readFileSync(process.argv[1]).toString('base64');
            const {default: install} = await import('data:text/javascript;base64,' + source);
            const hooks = {};
            install({on: (name, handler) => {hooks[name] = handler;}});
            const context = {
                mode: 'tui', agent: {kind: 'main'},
                skills: ['recall', 'distill', 'curate'].map(k => ({name: 'knowledge-' + k})),
            };
            const start = () => hooks.before_agent_start({
                reason: 'prompt', systemPrompt: ['original'],
                get prompt() {throw Error('must not inspect user messages');}
            }, context);
            const launch = (...argv) => hooks.tool_result({
                toolName: 'bash', details: {trace: {history: [{kind: 'Spawn', argv}]}}
            }, context);
            assert.equal(start().systemPrompt[0], 'original');
            assert.equal(launch('echo', 'omp-obsidian log'), undefined);
            assert.equal(launch('omp-obsidian', 'find', 'handoff'), undefined);
            assert.ok(launch('omp-obsidian', '--vault', '/my notes', 'log').additionalContext);
            assert.equal(launch('omp-obsidian', 'handoff'), undefined);
            start();
            assert.ok(launch('/my env/python3', '-P', '-m', 'omp_obsidian',
                             '--vault=/my notes', 'handoff').additionalContext);
        """
        subprocess.run([shutil.which('node'), '--input-type=module', '-e', script, self.extension],
                       env=self.env, check=True)

    def test_timer_uses_explicit_state_and_model_locations(self):
        state = self.home / 'state %n'
        cache = self.home / 'cache $local'
        env = dict(self.env, XDG_STATE_HOME=str(state), XDG_CACHE_HOME=str(cache))
        command = ('import sys; from pathlib import Path; from omp_obsidian.integration import _units; '
                   'print(next(data.decode() for path, data in _units(Path(sys.argv[1])).items() '
                   'if path.name == "omp-obsidian-check.service"))')
        service = subprocess.check_output(
            [sys.executable, '-B', '-c', command, self.vault], env=env, text=True,
            cwd=Path(__file__).resolve().parents[1],
        )
        self.assertIn(f'Environment="XDG_STATE_HOME={self.home}/state %%n"\n', service)
        self.assertIn(f'Environment="XDG_CACHE_HOME={cache}"\n', service)

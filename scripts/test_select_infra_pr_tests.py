"""Offline dependency-selection and safe CLI contract checks."""
import ast
from pathlib import Path
import subprocess
import sys
import unittest

import select_infra_pr_tests as selector

ROOT = Path(__file__).resolve().parents[1]
ALL = {'microservices', 'app', 'probes', 'mtls', 'hooks', 'backup', 'githubbot', 'auxiliary'}
HOOKS = {'hooks', 'backup', 'githubbot', 'auxiliary'}


class SelectionTests(unittest.TestCase):
    def test_unrelated_paths_do_not_select_integrations(self):
        self.assertEqual(selector.select_groups(['README.md', 'ansible/README.md']), set())
        self.assertEqual(selector.select_groups([]), set())

    def test_role_changes_union_without_unrelated_backup(self):
        mtls = 'ansible/roles/app/tasks/mtls-cert.yml'
        backup = 'ansible/roles/restic_backup/templates/restic-backup.service.j2'
        self.assertEqual(selector.select_groups([mtls]), {'app', 'probes', 'mtls'})
        self.assertEqual(selector.select_groups([backup]), {'backup'})
        self.assertEqual(selector.select_groups([mtls, backup, mtls]), {'app', 'probes', 'mtls', 'backup'})

    def test_shared_fixtures_reach_transitive_consumers(self):
        for path, expected in [
            ('ansible/tests/test_hooks.py', {'hooks', 'backup'}),
            ('ansible/tests/test_hooks_release.py', HOOKS),
            ('ansible/filter_plugins/hooks_release.py', HOOKS),
            ('ansible/tests/test_githubbot.py', {'githubbot', 'auxiliary'}),
            ('ansible/tests/docker_stub.py', {'app', 'probes', 'hooks', 'githubbot', 'auxiliary'}),
            ('ansible/inventory/group_vars/auxiliary/vars.yml', HOOKS),
        ]:
            with self.subTest(path=path):
                self.assertEqual(selector.select_groups([path]), expected)

    def test_common_inputs_and_selector_changes_select_every_group(self):
        for path in ['scripts/select_infra_pr_tests.py', 'scripts/test_select_infra_pr_tests.py',
                     '.github/workflows/infra-pr-tests.yml', 'ansible/ansible.cfg',
                     'ansible/deploy-requirements.txt', 'ansible/requirements.yml',
                     'ansible/inventory/group_vars/all/vars.yml']:
            with self.subTest(path=path):
                self.assertEqual(selector.select_groups([path]), ALL)

    def test_specific_playbook_template_and_helper_inputs(self):
        for path, expected in [
            ('ansible/roles/microservices/tasks/https.yml', {'microservices', 'probes', 'mtls'}),
            ('ansible/roles/microservices/tasks/cert.yml', {'microservices', 'mtls'}),
            ('ansible/roles/microservices/tasks/renew-bff-channel.yml', {'microservices', 'mtls'}),
            ('ansible/roles/microservices/defaults/main.yml', {'microservices', 'mtls'}),
            ('.github/workflows/mtls.yml', {'mtls'}),
            ('scripts/ansible-ci-secrets.sh', {'mtls'}),
            ('ansible/roles/microservices/tasks/main.yml', {'microservices', 'probes'}),
            ('ansible/roles/microservices/templates/compose.yml.j2', {'microservices'}),
            ('ansible/tests/test_microservices_deploy.py', {'microservices'}),
            ('ansible/roles/caddy/templates/Caddyfile.j2', {'app'}),
            ('ansible/runtime/prepare.yml', {'app'}),
            ('ansible/roles/app/defaults/main.yml', {'app', 'probes', 'mtls'}),
            ('ansible/inventory/group_vars/backend/vars.yml', {'microservices', 'app', 'probes', 'mtls'}),
            ('ansible/local-mtls.yml', {'mtls'}),
            ('ansible/tasks/verify-hooks-snapshot.yml', {'backup'}),
            ('ansible/roles/hooks/templates/compose.yml.j2', HOOKS),
            ('ansible/initialize-auxiliary-releases.yml', {'auxiliary'}),
            ('ansible/verify.yml', {'app', 'probes', 'hooks', 'backup', 'githubbot', 'auxiliary'}),
        ]:
            with self.subTest(path=path):
                self.assertEqual(selector.select_groups([path]), expected)

    def test_registry_resolves_unique_required_tests_without_opt_ins(self):
        targets = selector.resolve_targets(ALL)
        self.assertEqual(len(targets), len(set(targets)))
        self.assertIn('test_microservices_deploy.TemplateTests', targets)
        self.assertIn('test_hooks_release.LoaderChecks', targets)
        self.assertIn('test_hooks_release.ReleaseChecks', targets)
        self.assertNotIn('test_microservices_deploy.PreflightTests', targets)
        excluded = {
            'test_hooks': {'test_prepare_data_allows_bun_to_write_existing_root_owned_volume'},
            'test_githubbot': {'test_native_preview_recreates_mounted_service_with_uncached_image_without_changes',
                               'test_real_image_config_checker_and_root_owned_sqlite_survive_recreate'},
            'test_auxiliary_deploy': {'test_native_isolated_target_recovery_preserves_neighbor_and_sqlite'},
        }
        for module, opt_ins in excluded.items():
            tree = ast.parse((ROOT / 'ansible/tests' / (module + '.py')).read_text())
            ordinary = {f'{module}.{cls.name}.{method.name}'
                        for cls in tree.body if isinstance(cls, ast.ClassDef)
                        for method in cls.body if isinstance(method, ast.FunctionDef)
                        and method.name.startswith('test_') and method.name not in opt_ins}
            selected = {target for target in targets if target.startswith(module + '.')}
            self.assertEqual(selected, ordinary)
        backup = selector.resolve_targets(['backup'])
        hooks = selector.resolve_targets(['hooks'])
        self.assertIn('test_hooks.HooksChecks.test_rendered_unit_archives_snapshot_and_caddy_but_never_live_database', backup)
        self.assertTrue(set(backup).isdisjoint(hooks))
        self.assertEqual(selector.resolve_targets(['backup', 'backup']), backup)
        with self.assertRaises(ValueError):
            selector.resolve_targets(['not-a-group'])

    def cli(self, *args, data=b''):
        return subprocess.run([sys.executable, str(ROOT / 'scripts/select_infra_pr_tests.py'), *args],
                              input=data, capture_output=True)

    def test_cli_treats_nul_paths_as_data(self):
        self.assertEqual(self.cli(data=b'README.md\0').stdout, b'')
        self.assertEqual(self.cli().stdout, b'')
        result = self.cli(data=b'ansible/roles/restic_backup/a\0ansible/roles/app/odd name\n$(touch NEVER)\0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'app\nbackup\nprobes\n')

    def test_cli_resolves_only_known_group_ids(self):
        result = self.cli('--targets', 'mtls', 'mtls')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'test_mtls\n')
        result = self.cli('--targets', 'test_hooks; echo bad')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'')


if __name__ == '__main__':
    unittest.main()

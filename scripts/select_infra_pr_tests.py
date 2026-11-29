#!/usr/bin/env python3
"""Select offline PR integrations; resolve their fixed unittest targets.

Default stdin is git diff --name-only -z output. --targets GROUP [GROUP ...]
prints targets to pass as argv to python -m unittest from ansible/tests.
Update this registry and its dependency tests when adding a test or input.
Driver PreflightTests/Readiness run unconditionally outside this registry.
"""
import argparse
from collections.abc import Iterable
from fnmatch import fnmatchcase
import os
import sys


COMMON_INPUTS = (
    'scripts/select_infra_pr_tests.py', 'scripts/test_select_infra_pr_tests.py',
    '.github/workflows/infra-pr-tests.yml', 'ansible/ansible.cfg',
    'ansible/*requirements.txt', 'ansible/*requirements.yml',
    'ansible/inventory/group_vars/all/*',
    'ansible/inventory/openstack.yml', 'ansible/inventory/ci.yml',
)
# HooksChecks supplies LoaderChecks; release_state also reaches backup, bot and auxiliary.
HOOKS_INPUTS = (
    'ansible/roles/hooks/*', 'ansible/auxiliary.yml',
    'ansible/inventory/group_vars/auxiliary/*',
    'ansible/tests/test_hooks_release.py', 'ansible/filter_plugins/*',
)

# Explicit method targets keep opt-in native/image tests out of required PR CI,
# and keep backup out of hooks without changing ordinary unittest discovery.
GROUPS = {
    'microservices': {
        'targets': ('test_microservices_deploy.TemplateTests',),
        'paths': ('ansible/roles/microservices/*', 'ansible/deploy-microservices.yml',
                  'ansible/inventory/group_vars/backend/*', 'ansible/inventory/group_vars/gateway/*',
                  'ansible/tests/test_microservices_deploy.py'),
    },
    'app': {
        'targets': ('test_deploy',),
        'paths': ('ansible/roles/app/*', 'ansible/roles/caddy/*', 'ansible/runtime/*',
                  'ansible/deploy-backend.yml', 'ansible/deploy-bff.yml', 'ansible/verify.yml',
                  'ansible/inventory/group_vars/backend/*', 'ansible/inventory/group_vars/gateway/*',
                  'ansible/tests/test_deploy.py', 'ansible/tests/docker_stub.py'),
    },
    'probes': {
        'targets': ('test_backend_probes',),
        'paths': ('ansible/roles/app/*', 'ansible/deploy-backend.yml', 'ansible/deploy-bff.yml',
                  'ansible/renew-mtls.yml', 'ansible/verify.yml',
                  'ansible/roles/microservices/tasks/https.yml', 'ansible/roles/microservices/tasks/main.yml',
                  'ansible/inventory/group_vars/backend/*', 'ansible/inventory/group_vars/gateway/*',
                  'ansible/tests/test_backend_probes.py', 'ansible/tests/docker_stub.py'),
    },
    'mtls': {
        'targets': ('test_mtls',),
        'paths': ('ansible/roles/app/tasks/mtls-cert.yml', 'ansible/roles/app/defaults/*',
                  'ansible/inventory/group_vars/backend/*', 'ansible/inventory/group_vars/gateway/*',
                  'ansible/roles/microservices/defaults/main.yml', 'ansible/roles/microservices/tasks/cert.yml',
                  'ansible/roles/microservices/tasks/https.yml',
                  'ansible/roles/microservices/tasks/renew-bff-channel.yml',
                  'ansible/local-mtls.yml', 'ansible/renew-mtls.yml', 'ansible/tests/test_mtls.py',
                  '.github/workflows/mtls.yml', 'scripts/ansible-ci-secrets.sh'),
    },
    'hooks': {
        'targets': (
            'test_hooks_release.ReleaseChecks',
            'test_hooks_release.LoaderChecks',
            'test_hooks.HooksChecks.test_release_topic_and_token_are_required_for_configured_release_notifications',
            'test_hooks.HooksChecks.test_backend_release_topic_requires_valid_id_and_token',
            'test_hooks.HooksChecks.test_infra_alerts_have_default_topic_and_require_valid_id_and_token',
            'test_hooks.HooksChecks.test_infra_alerts_preflight_accepts_blank_topic_without_api_token',
            'test_hooks.HooksChecks.test_preflight_accepts_no_registry_credentials_and_rejects_invalid_webhook_configuration',
            'test_hooks.HooksChecks.test_sender_preflight_requires_github_secret_and_telegram_settings',
            'test_hooks.HooksChecks.test_proxy_preflight_rejects_missing_and_unsafe_config_without_disclosure',
            'test_hooks.HooksChecks.test_proxy_config_render_is_private_and_matches_input',
            'test_hooks.HooksChecks.test_anonymous_pull_runs_without_login_and_stops_deployment_on_registry_error',
            'test_hooks.HooksChecks.test_compose_uses_image_entrypoint_and_preserves_webhook_secrets',
            'test_hooks.HooksChecks.test_validation_and_templates_support_local_check_mode',
        ),
        'paths': HOOKS_INPUTS + ('ansible/tests/test_hooks.py', 'ansible/tests/docker_stub.py',
                                 'ansible/verify.yml'),
    },
    'backup': {
        'targets': (
            'test_hooks.HooksChecks.test_rendered_unit_archives_snapshot_and_caddy_but_never_live_database',
            'test_hooks.HooksChecks.test_verification_fails_when_backup_snapshot_is_missing',
        ),
        'paths': HOOKS_INPUTS + ('ansible/roles/restic_backup/*',
                                 'ansible/tasks/verify-hooks-snapshot.yml',
                                 'ansible/tests/test_hooks.py', 'ansible/verify.yml'),
    },
    'githubbot': {
        'targets': (
            'test_githubbot.GithubBotChecks.test_compose_contract',
            'test_githubbot.GithubBotChecks.test_preflight_rejects_missing_or_invalid_values_before_changes',
            'test_githubbot.GithubBotChecks.test_shared_token_preflight_and_defaults',
            'test_githubbot.GithubBotChecks.test_secret_template_preserves_compose_environment_without_disclosure',
            'test_githubbot.GithubBotChecks.test_pull_or_checker_failure_prevents_up',
            'test_githubbot.GithubBotChecks.test_first_deployment_preview',
            'test_githubbot.GithubBotChecks.test_verify_requires_exactly_one_running_healthy_container',
        ),
        'paths': HOOKS_INPUTS + ('ansible/tests/test_githubbot.py', 'ansible/tests/docker_stub.py',
                                 'ansible/verify.yml'),
    },
    'auxiliary': {
        'targets': (
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_initialize_existing_project_and_exact_idempotency',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_target_selection_preserves_neighbor_and_confirms',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_checker_failure_preserves_state_and_compose',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_health_failure_retains_desired_then_retry_confirms',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_missing_dependency_fails_before_mutation',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_alerts_targets_only_hooks_and_requires_https',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_actual_image_reference_and_id_are_required_before_confirm',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_failed_network_or_volume_prevents_pull_and_desired_change',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_neighbor_compose_image_is_preserved_when_desired_differs',
            'test_auxiliary_deploy.AuxiliaryDeployChecks.test_full_apply_validates_candidate_before_compose_and_confirms_both',
        ),
        'paths': HOOKS_INPUTS + ('ansible/deploy-auxiliary.yml',
                                 'ansible/initialize-auxiliary-releases.yml', 'ansible/verify.yml',
                                 'ansible/tests/test_auxiliary_deploy.py',
                                 'ansible/tests/test_githubbot.py', 'ansible/tests/docker_stub.py'),
    },
}


def select_groups(paths: Iterable[str]) -> set[str]:
    selected = set()
    for path in paths:
        if any(fnmatchcase(path, pattern) for pattern in COMMON_INPUTS):
            return set(GROUPS)
        selected.update(group for group, rules in GROUPS.items()
                        if any(fnmatchcase(path, pattern) for pattern in rules['paths']))
    return selected


def resolve_targets(groups: Iterable[str]) -> list[str]:
    groups = set(groups)
    unknown = groups - GROUPS.keys()
    if unknown:
        raise ValueError('Unknown test groups: ' + ', '.join(sorted(unknown)))
    return sorted({target for group in groups for target in GROUPS[group]['targets']})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--targets', nargs='+', metavar='GROUP', choices=sorted(GROUPS),
                        help='resolve group IDs instead of reading changed paths')
    args = parser.parse_args()
    if args.targets is not None:
        lines = resolve_targets(args.targets)
    else:
        paths = (os.fsdecode(path) for path in sys.stdin.buffer.read().split(b'\0') if path)
        lines = sorted(select_groups(paths))
    for line in lines:
        print(line)


if __name__ == '__main__':
    main()

"""mtls-cert.yml (infra#160) on a local directory with a test CA: issue, keep, renew, rotate."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

import yaml

ANSIBLE = Path(__file__).resolve().parents[1]
MTLS_WORKFLOW = ANSIBLE.parent / '.github/workflows/mtls.yml'
RUN_URL = 'https://github.com/test/infra/actions/runs/1234'
TEST_SECRET = 'fake-private-daily-key'


def capture_alert(root, *, failed_step):
    steps = yaml.safe_load(MTLS_WORKFLOW.read_text())['jobs']['renew']['steps']
    notify = next(step['run'] for step in steps if step.get('name') == 'Сигнал о сбое в Telegram')
    curl = root / 'curl'
    curl.write_text('#!/bin/bash\nprintf "%s\\0" "$@" > "$CAPTURE"\n')
    curl.chmod(0o700)
    capture = root / 'telegram-args'
    capture.unlink(missing_ok=True)
    result = subprocess.run(
        ['bash', '-eo', 'pipefail', '-c', notify], capture_output=True, text=True, check=True, timeout=10,
        env=dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'], CAPTURE=str(capture),
                 TOKEN='test-token', CHAT='-123', TOPIC='456', RUN_URL=RUN_URL,
                 RUNNER_TEMP=str(root), FAILED_STEP=failed_step),
    )
    if not capture.exists():
        raise AssertionError('Telegram curl did not run: ' + result.stderr)
    return next(arg.removeprefix('text=') for arg in capture.read_text().split('\0')
                if arg.startswith('text='))


def openssl(*args, check=True):
    return subprocess.run(['openssl', *args], capture_output=True, text=True, check=check)


class LocalCA(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='cdd-mtls-test-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.host = self.root / 'opt'
        self.ca = self.new_ca('ca1')
        self.environment = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(self.root / 'tmp'),
                                ANSIBLE_REMOTE_TEMP=str(self.root / 'remote-tmp'), ANSIBLE_FORCE_COLOR='0')
        for name in ('ANSIBLE_VAULT_PASSWORD_FILE', 'ANSIBLE_VAULT_PASSWORD'):
            self.environment.pop(name, None)

    def new_ca(self, name):
        key, cert = self.root / f'{name}.key', self.root / f'{name}.crt'
        openssl('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(key))
        openssl('req', '-x509', '-new', '-key', str(key), '-subj', f'/CN={name}', '-days', '2', '-out', str(cert),
                '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
                '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
        return cert, key



class MtlsCertificates(LocalCA):
    def run_role(self, name='server', **extra):
        uid = os.getuid()
        defaults = yaml.safe_load((ANSIBLE / 'roles/app/defaults/main.yml').read_text())
        certs = {k: dict(v, owner=uid, group=os.getgid()) for k, v in defaults['app_mtls_certs'].items()}
        play = self.root / 'play.yml'
        play.write_text(yaml.safe_dump([{
            'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
            'vars_files': [str(ANSIBLE / 'roles/app/defaults/main.yml')],
            'vars': {'ansible_python_interpreter': sys.executable, 'app_compose_dir': str(self.host),
                     'bff_mtls_ca_cert': self.ca[0].read_text(), 'bff_mtls_ca_key': self.ca[1].read_text()},
            'tasks': [{'ansible.builtin.include_tasks': str(ANSIBLE / 'roles/app/tasks/mtls-cert.yml')}],
            'handlers': [{'name': 'Apply new mTLS files', 'ansible.builtin.debug': {'msg': 'APPLIED {{ app_mtls_name }}'}}],
        }]))
        result = subprocess.run(['ansible-playbook', '-i', 'localhost,', str(play), '-e', json.dumps({
                                'app_backend_address': '192.168.199.8', 'app_mtls_certs': certs, 'app_mtls_name': name, **extra})],
                                cwd=ANSIBLE, env=self.environment, capture_output=True, text=True, timeout=120)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn(self.ca[1].read_text().splitlines()[1], output)
        return output

    def text(self, name, *fields):
        return openssl('x509', '-in', str(self.host / 'mtls' / f'{name}.crt'), '-noout', *fields).stdout

    def test_server_certificate_lifecycle(self):
        mtls = self.host / 'mtls'
        short = dict(app_mtls_cert_days=3, app_mtls_renew_days=2, app_mtls_alert_days=1)
        output = self.run_role(**short)
        self.assertIn('APPLIED server', output)
        # ключ CA на хост не попадает, файлы — только владельцу
        self.assertEqual(sorted(p.name for p in mtls.iterdir()), ['ca.crt', 'server.crt', 'server.key'])
        for path in mtls.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o400, path)
        self.assertEqual(mtls.stat().st_mode & 0o777, 0o700)
        details = self.text('server', '-subject', '-ext', 'subjectAltName,extendedKeyUsage,basicConstraints',
                            '-nameopt', 'RFC2253')
        self.assertIn('subject=CN=cellestial-go-api', details)
        self.assertIn('IP Address:192.168.199.8', details)
        self.assertIn('TLS Web Server Authentication', details)
        self.assertNotIn('Client Authentication', details)
        self.assertIn('CA:FALSE', details)
        openssl('verify', '-CAfile', str(mtls / 'ca.crt'), '-purpose', 'sslserver', '-verify_ip', '192.168.199.8',
                str(mtls / 'server.crt'))
        serial = self.text('server', '-serial')

        # действующий сертификат не трогается
        self.assertNotIn('APPLIED', self.run_role(**short))
        self.assertEqual(self.text('server', '-serial'), serial)

        # меньше app_mtls_renew_days до истечения — перевыпуск на app_mtls_cert_days с тем же назначением
        self.assertIn('APPLIED server', self.run_role())
        self.assertNotEqual(self.text('server', '-serial'), serial)
        self.assertEqual(openssl('x509', '-in', str(mtls / 'server.crt'), '-noout', '-checkend',
                                 str(29 * 86400), check=False).returncode, 0)

        # смена адреса VPS2 — новый IP SAN
        self.assertIn('APPLIED server', self.run_role(app_backend_address='192.168.199.9'))
        self.assertIn('IP Address:192.168.199.9', self.text('server', '-ext', 'subjectAltName'))

    def test_ca_rotation_and_forced_replacement(self):
        mtls = self.host / 'mtls'
        legacy_client = {
            'client': {'cn': 'cellestial-bff', 'usage': 'clientAuth',
                       'owner': os.getuid(), 'group': os.getgid()},
        }
        self.run_role('client', app_mtls_certs=legacy_client)
        self.assertIn('APPLIED client', self.run_role('client'))
        details = self.text('client', '-subject', '-ext', 'extendedKeyUsage', '-nameopt', 'RFC2253')
        self.assertIn('subject=CN=cellestial-bff', details)
        self.assertIn('TLS Web Client Authentication', details)
        self.assertIn('DNS:bff.internal.cellestial.ru', self.text('client', '-ext', 'subjectAltName'))
        self.assertNotIn('IP Address', self.text('client', '-text'))
        old_cert = (mtls / 'client.crt').read_text()
        old_key = openssl('pkey', '-in', str(mtls / 'client.key'), '-pubout').stdout

        # аварийная замена ключа без смены CA
        self.assertIn('APPLIED client', self.run_role('client', app_mtls_force=True))
        self.assertNotEqual(openssl('pkey', '-in', str(mtls / 'client.key'), '-pubout').stdout, old_key)

        # новый CA: перевыпуск, прежний сертификат новому CA больше не доверен
        self.ca = self.new_ca('ca2')
        self.assertIn('APPLIED client', self.run_role('client'))
        self.assertEqual((mtls / 'ca.crt').read_text(), self.ca[0].read_text())
        old = self.root / 'old.crt'
        old.write_text(old_cert)
        self.assertNotEqual(openssl('verify', '-CAfile', str(mtls / 'ca.crt'), str(old), check=False).returncode, 0)
        openssl('verify', '-CAfile', str(mtls / 'ca.crt'), '-purpose', 'sslclient', str(mtls / 'client.crt'))
        self.assertIn('DNS:bff.internal.cellestial.ru', self.text('client', '-ext', 'subjectAltName'))

    def test_local_playbook_issues_a_client_certificate_for_the_current_user(self):
        home = self.root / 'home'
        result = subprocess.run(
            ['ansible-playbook', '-i', 'localhost,', str(ANSIBLE / 'local-mtls.yml'), '-e', json.dumps({
                'ansible_python_interpreter': sys.executable,
                'bff_mtls_ca_cert': self.ca[0].read_text(), 'bff_mtls_ca_key': self.ca[1].read_text()})],
            cwd=ANSIBLE, env=dict(self.environment, HOME=str(home)), capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        mtls = home / '.config/cellestial/mtls'
        self.assertEqual(sorted(p.name for p in mtls.iterdir()), ['ca.crt', 'client.crt', 'client.key'])
        self.assertEqual((mtls / 'client.key').stat().st_uid, os.getuid())
        openssl('verify', '-CAfile', str(self.ca[0]), '-purpose', 'sslclient', str(mtls / 'client.crt'))

    def test_thresholds_must_be_ordered(self):
        play_output = None
        with self.assertRaises(AssertionError) as error:
            play_output = self.run_role(app_mtls_cert_days=10, app_mtls_renew_days=10)
        self.assertIsNone(play_output)
        self.assertIn('app_mtls_cert_days > app_mtls_renew_days > 0', str(error.exception))


class DailyRenewal(LocalCA):
    services = ('identity', 'workspace', 'onlineconf')
    test_key = TEST_SECRET

    def setUp(self):
        super().setUp()
        self.result_path = self.root / 'mtls-failure.json'
        self.gateway = self.root / 'gateway'
        self.projects = self.root / 'backend/microservices'
        self.loaded = self.root / 'loaded'
        self.loaded.mkdir()
        self.requests = []
        self.authenticated_connections = []
        self.keyed_status = {}
        self.ports = {}
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fixture.requests.append((self.server.service, self.path))
                status = fixture.keyed_status.get(self.server.service, 401)
                self.send_response(status if self.headers.get('X-BFF-Key') == fixture.test_key else 403)
                self.send_header('Content-Length', '0')
                self.end_headers()

        # The test servers present exactly what their container loaded at its last restart.
        class Server(ThreadingHTTPServer):
            def get_request(self):
                sock, addr = super().get_request()
                with sock:
                    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    context.load_cert_chain(fixture.loaded / (self.service + '.crt'),
                                            fixture.loaded / (self.service + '.key'))
                    context.load_verify_locations(fixture.ca[0])
                    context.verify_mode = ssl.CERT_REQUIRED

                    def check_sni(sock, name, context):
                        if name != self.service + '.internal.cellestial.ru':
                            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

                    context.sni_callback = check_sni
                    connection = context.wrap_socket(sock, server_side=True)
                    fixture.authenticated_connections.append(self.service)
                    return connection, addr

        for service in self.services:
            server = Server(('127.0.0.1', 0), Handler)
            server.service = service
            self.ports[service] = {'http': server.server_port}
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

        self.events = self.root / 'restarted'
        self.events.touch()
        # Expose only existing containers from the correct Compose project and host.
        binary = self.root / 'docker'
        binary.write_text('''#!/bin/bash
set -eu
case "$1" in
    compose)
        if [[ -e "$ROOT/invalid-env" ]]; then cat "$ROOT/invalid-env" >&2; exit 1; fi
        [[ "$2" = --project-name && "$4 $5" = "ps -q" && "$#" = 6 ]]
        case "$3:$6" in
            cellestial:bff) [[ "$PWD" = "$ROOT/gateway" ]] ;;
            cellestial-services:identity|cellestial-services:workspace|cellestial-services:onlineconf)
                [[ "$PWD" = "$ROOT/backend/microservices" ]] ;;
            *) exit 1 ;;
        esac
        echo "container-$6" ;;
    inspect)
        [[ "$2" = --format ]]
        case "$3" in
            '{{.State.StartedAt}}') cat "$ROOT/loaded/${4#container-}.started" ;;
            '{{.State.Health.Status}}')
                [[ "$4" = container-bff ]]
                if [[ -e "$ROOT/unhealthy" ]]; then echo unhealthy; else echo healthy; fi ;;
            *) exit 1 ;;
        esac ;;
    restart)
        [[ "$#" = 2 && "$2" = container-* ]]
        service=${2#container-}
        echo "$service" >> "$ROOT/restarted"
        date -u -Ins > "$ROOT/loaded/$service.started"
        if [[ ! -e "$ROOT/freeze-$service" ]]; then
            if [[ "$service" = bff ]]; then
                install -m 0600 "$ROOT/gateway/mtls/client.crt" "$ROOT/loaded/bff.crt"
            else
                install -m 0600 "$ROOT/backend/microservices/tls/$service/$service."{crt,key} "$ROOT/loaded/"
            fi
        fi ;;
    *) exit 1 ;;
esac
''')
        binary.chmod(0o700)
        for name in ('bff', *self.services):
            (self.loaded / f'{name}.started').write_text('2000-01-01T00:00:00.000000000Z')
        self.environment.update(PATH=str(self.root) + os.pathsep + self.environment['PATH'], ROOT=str(self.root))
        self.inventory = self.root / 'inventory.yml'
        self.inventory.write_text(yaml.safe_dump({'all': {'children': {
            host: {'hosts': {host + '-test': {'ansible_connection': 'local',
                                              'ansible_host': '127.0.0.1' if host == 'backend' else '127.0.0.2',
                                              'app_mtls_name': name, 'app_compose_dir': str(self.root / host)}}}
            for host, name in [('gateway', 'client'), ('backend', 'server')]
        }}}))

    def daily(self, *, failure=None, **extra):
        defaults = yaml.safe_load((ANSIBLE / 'roles/microservices/defaults/main.yml').read_text())
        variables = {
            'ansible_python_interpreter': sys.executable, 'ansible_become': False,
            'bff_mtls_ca_cert': self.ca[0].read_text(), 'bff_mtls_ca_key': self.ca[1].read_text(),
            'app_backend_address': "{{ hostvars[groups['backend'][0]].ansible_host }}",
            'app_bff_uid': os.getuid(), 'bff_api_key': self.test_key,
            'bff_mtls_failure_path': str(self.result_path),
            'microservices_ports': self.ports, 'microservices_tls': {
                k: dict(v, owner=os.getuid(), group=os.getgid()) for k, v in defaults['microservices_tls'].items()
            }, **extra,
        }
        vars_file = self.root / 'vars.json'
        vars_file.write_text(json.dumps(variables))
        self.events.write_text('')
        self.result_path.unlink(missing_ok=True)
        self.requests.clear()
        self.authenticated_connections.clear()
        result = subprocess.run(['ansible-playbook', '-i', str(self.inventory), 'renew-mtls.yml',
                                 '-e', '@' + str(vars_file)], env=self.environment, cwd=ANSIBLE,
                                capture_output=True, text=True, timeout=180)
        output = result.stdout + result.stderr
        self.assertFalse(self.test_key in output, 'The daily play printed the fixture API key')
        self.assertFalse(self.ca[1].read_text().splitlines()[1] in output, 'The daily play printed the fixture CA key')
        self.assertEqual(result.returncode == 0, failure is None, output)
        if failure:
            self.assertIn(failure, output[output.index("[ERROR]"):])
        else:
            self.assertFalse(self.result_path.exists())
        return self.events.read_text().splitlines()

    def test_workspace_502_alert_names_the_service_and_http_status(self):
        self.keyed_status['workspace'] = 502
        self.daily(failure='Daily mTLS failed for workspace')
        message = capture_alert(self.root, failed_step='renew')
        self.assertIn('Workspace', message)
        self.assertIn('неожиданный ответ API, HTTP 502', message)
        self.assertIn(RUN_URL, message)
        self.assertNotIn(self.test_key, message)
        self.assertEqual(json.loads(self.result_path.read_text()), {
            'owner': 'workspace', 'stage': 'api', 'category': 'http_status', 'status': 502,
        })

    def test_bff_expiry_alert_names_the_shared_client(self):
        self.daily(failure='Daily mTLS failed for bff', app_mtls_alert_days=31)
        message = capture_alert(self.root, failed_step='renew')
        self.assertIn('BFF — сертификат не доживает до порога тревоги', message)
        self.assertIn(RUN_URL, message)
        self.assertNotIn(self.test_key, message)
        self.assertEqual(json.loads(self.result_path.read_text()), {'owner': 'bff', 'stage': 'expiry'})

    def test_compose_error_cannot_leak_environment_values(self):
        (self.root / 'invalid-env').write_text('Invalid .env entry ' + self.test_key)
        self.assertEqual(self.daily(failure='Daily mTLS failed for bff'), [])

    def test_unhealthy_bff_after_restart_fails_the_run(self):
        (self.root / 'unhealthy').touch()
        self.assertEqual(self.daily(failure='unhealthy'), ['bff'])
        self.assertEqual(self.requests, [])

    def test_an_api_outage_does_not_block_other_certificate_owners(self):
        self.keyed_status.update(identity=502, workspace=503)
        restarted = self.daily(failure='Daily mTLS failed for identity')
        self.assertEqual(restarted, ['bff', *self.services])
        self.assertEqual([name for name, _ in self.requests],
                         ['identity', 'identity', 'workspace', 'workspace', 'onlineconf', 'onlineconf'])

    def test_restarted_service_recovers_after_six_refused_tls_connections(self):
        with socket.socket() as unavailable:
            unavailable.bind(('127.0.0.1', 0))
            binary = self.root / 'openssl'
            binary.write_text(f'''#!/bin/bash
set -eu
if [[ "$1 ${{2:-}} ${{3:-}}" = "s_client -connect 127.0.0.1:{self.ports['workspace']['http']}" ]]; then
    exec 9>> "$ROOT/workspace-refusals"
    if [[ $(wc -l < "$ROOT/workspace-refusals") -lt 6 ]]; then
        printf '\\n' >&9
        shift 3
        set -- s_client -connect 127.0.0.1:{unavailable.getsockname()[1]} "$@"
    fi
fi
exec {shlex.quote(shutil.which('openssl'))} "$@"
''')
            binary.chmod(0o700)
            self.assertEqual(self.daily(), ['bff', *self.services])

        self.assertEqual((self.root / 'workspace-refusals').read_text().count('\n'), 6)
        self.assertEqual([name for name, _ in self.requests].count('workspace'), 2)

    def test_untrusted_served_leaf_is_repaired_but_a_missing_peer_is_not_restarted(self):
        self.assertEqual(self.daily(), ['bff', *self.services])
        with socket.socket() as unused_port:
            unused_port.bind(('127.0.0.1', 0))
            ports = dict(self.ports, workspace={'http': unused_port.getsockname()[1]})
            self.assertEqual(self.daily(failure='Certificate check failed for workspace (tls).',
                                        microservices_ports=ports), [])

        # A running service still has a leaf issued by the old CA. Its disk files are current.
        old_cert, old_key = self.new_ca('retired')
        openssl('req', '-new', '-key', str(self.loaded / 'workspace.key'),
                '-subj', '/CN=workspace.internal.cellestial.ru',
                '-addext', 'subjectAltName=DNS:workspace.internal.cellestial.ru',
                '-addext', 'basicConstraints=critical,CA:FALSE', '-addext', 'extendedKeyUsage=serverAuth',
                '-CA', str(old_cert), '-CAkey', str(old_key), '-days', '30',
                '-out', str(self.loaded / 'workspace.crt'))
        (self.root / 'freeze-workspace').touch()
        failure = "Daily mTLS failed for workspace: {'owner': 'workspace', 'stage': 'tls'}"
        self.assertEqual(self.daily(failure=failure, bff_mtls_leaf_wait_seconds=4), ['workspace'])
        self.assertNotIn('workspace', self.authenticated_connections)
        (self.root / 'freeze-workspace').unlink()
        self.assertEqual(self.daily(), ['workspace'])
        self.assertEqual([name for name, _ in self.requests].count('workspace'), 2)

    def test_daily_lifecycle_and_interrupted_replacement(self):
        self.assertEqual(self.daily(), ['bff', *self.services])
        self.assertEqual(self.requests, [(service, path) for service, path in zip(
            self.services, ('/api/v1/users/me', '/api/v1/notebooks', '/admin/access')) for _ in range(2)])
        self.assertEqual(sorted(p.name for p in (self.projects / 'tls').iterdir()), sorted(self.services))
        self.assertFalse((self.root / 'backend/mtls').exists())

        current = {p.name: p.read_bytes() for p in self.loaded.glob('*.crt')}
        self.assertEqual(self.daily(), [])
        self.assertEqual(self.daily(app_mtls_force=True), ['bff', *self.services])
        for name, original in current.items():
            self.assertNotEqual((self.loaded / name).read_bytes(), original)

        workspace = self.projects / 'tls/workspace/workspace.crt'
        workspace.unlink()
        restarted = self.daily()
        self.assertEqual(restarted, ['workspace'])
        # A previous run stopped after changing CA/key. Disk certs are still valid.
        for service, path in [('workspace', workspace.with_name('ca.crt')),
                              ('bff', self.gateway / 'mtls/client.key')]:
            if service == 'bff':
                (self.loaded / 'bff.crt').write_bytes(current['bff.crt'])
                # Issuance installs a prepared key by rename, preserving its earlier mtime.
                prepared = path.with_suffix('.key.new')
                shutil.copy2(path, prepared)
                prepared.replace(path)
            else:
                path.touch()
            self.assertEqual(self.daily(), [service])
        self.assertEqual((self.loaded / 'bff.crt').read_bytes(), (self.gateway / 'mtls/client.crt').read_bytes())
        restarted = self.daily()
        self.assertEqual(restarted, [])

        # Serve a previously issued, valid leaf despite more recent process start.
        for ext in ('crt', 'key'):
            shutil.copyfile(self.loaded / ('workspace.' + ext), self.root / ('old.' + ext))
        workspace.unlink()
        self.assertEqual(self.daily(), ['workspace'])
        for ext in ('crt', 'key'):
            shutil.copyfile(self.root / ('old.' + ext), self.loaded / ('workspace.' + ext))
        (self.root / 'freeze-workspace').touch()
        self.assertEqual(self.daily(failure='Certificate check failed for workspace (fingerprint).'), ['workspace'])
        (self.root / 'freeze-workspace').unlink()
        self.assertEqual(self.daily(), ['workspace'])
        self.assertEqual(self.daily(failure='-checkend', app_mtls_alert_days=31), [])
        workspace.unlink()
        self.assertEqual(self.daily(failure='Certificate check failed for workspace (expiry).',
                                    app_mtls_cert_days=3, app_mtls_renew_days=2), ['workspace'])


class MtlsAlerts(unittest.TestCase):
    def test_runner_preparation_failure_alert_names_the_step_without_ansible_result(self):
        with tempfile.TemporaryDirectory() as directory:
            message = capture_alert(Path(directory), failed_step='install')
        self.assertIn('подготовка runner', message)
        self.assertIn('установка Ansible', message)
        self.assertIn(RUN_URL, message)
        self.assertNotIn(TEST_SECRET, message)

    def test_missing_or_untrusted_ansible_result_uses_a_safe_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'mtls-failure.json'
            cases = {
                'missing': None,
                'invalid JSON': TEST_SECRET,
                'not an object': '[]',
                'unknown owner': json.dumps({'owner': TEST_SECRET, 'stage': 'api'}),
                'unknown stage': json.dumps({'owner': 'workspace', 'stage': [TEST_SECRET]}),
            }
            for case, payload in cases.items():
                with self.subTest(case=case):
                    if payload is not None:
                        path.write_text(payload)
                    message = capture_alert(root, failed_step='renew')
                    self.assertIn('сбой renew-mtls.yml', message)
                    self.assertIn(RUN_URL, message)
                    self.assertNotIn(TEST_SECRET, message)

    def test_alert_discards_untrusted_fields_and_nonnumeric_http_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'mtls-failure.json'
            path.write_text(json.dumps({'owner': 'workspace', 'stage': 'api', 'category': 'http_status',
                                        'status': TEST_SECRET, 'diagnostic': TEST_SECRET}))
            message = capture_alert(root, failed_step='renew')
        self.assertIn('Workspace', message)
        self.assertIn('неожиданный ответ API', message)
        self.assertNotIn('HTTP', message)
        self.assertNotIn(TEST_SECRET, message)


if __name__ == '__main__':
    unittest.main()

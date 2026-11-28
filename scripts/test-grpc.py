#!/usr/bin/env python3
"""Real two-service mTLS/gRPC/PostgreSQL vertical slice; no external DB/target accepted.

Requires JAVA_HOME=Java25, Docker, OpenSSL and --authorization-root pointing to
this slice's AuthorizationService checkout. Builds serially unless --skip-build.
Every fixture secret/cert lives in an owned temporary directory, removed on exit.
"""
import argparse
import base64
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
RPC_PATH = '/finance.accounts.v1.AccountsAccessService/GetCaller'


def run(*args, **kw):
    return subprocess.run(args, check=True, text=True, timeout=kw.pop('timeout', 30), **kw)


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--authorization-root', required=True, type=Path)
    parser.add_argument('--skip-build', action='store_true')
    args = parser.parse_args()
    auth = args.authorization_root.resolve()
    canonical = auth / 'authorization-grpc-contract/src/main/proto/finance/identity/v1/identity.proto'
    mirror = ROOT / 'accounts-grpc-contract/src/main/proto/finance/identity/v1/identity.proto'
    assert canonical.read_bytes() == mirror.read_bytes(), 'Identity contract drift'
    source = json.loads((ROOT / 'accounts-grpc-contract/identity-source.json').read_text())
    assert hashlib.sha256(mirror.read_bytes()).hexdigest() == source['sha256'], 'Pinned contract digest drift'
    java = str(Path(os.environ['JAVA_HOME']) / 'bin/java')
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'JAVA_HOME', 'GRADLE_USER_HOME') if k in os.environ}
    env['JAVA_TOOL_OPTIONS'] = '-XX:ActiveProcessorCount=2'
    if not args.skip_build:
        run('bash', 'gradlew', ':authorization-service:test', ':authorization-service:checkstyleMain',
            ':authorization-service:bootJar', '--no-daemon', '--max-workers=1', cwd=auth, env=env, timeout=1200)
        run('bash', 'gradlew', ':accounts-service:bootJar', ':grpc-e2e:installDist',
            ':accounts-service:checkstyleMain', '--no-daemon', '--max-workers=1', cwd=ROOT, env=env, timeout=1200)
    processes = []
    handles = []
    container = None
    results = []
    redactions = []
    def interrupt(_signal, _frame):
        raise KeyboardInterrupt()
    signal.signal(signal.SIGTERM, interrupt)
    with tempfile.TemporaryDirectory(prefix='finance-grpc-') as directory:
        out = Path(directory)
        out.chmod(0o700)
        def sql(statement):
            return run('docker', 'exec', '-i', container, 'psql', '-v', 'ON_ERROR_STOP=1', '-At',
                       '-U', 'probe', '-d', 'finance_test', input=statement, capture_output=True).stdout.strip()
        def start(jar, properties, name):
            handle = (out / (name + '.log')).open('w'); handles.append(handle)
            # Environment/properties never appear in shell commands or diagnostics.
            config = out / (name + '.properties')
            config.write_text('\n'.join(k + '=' + str(v) for k, v in properties.items()) + '\n'); config.chmod(0o600)
            proc = subprocess.Popen([java, '-XX:ActiveProcessorCount=2', '-Xmx256m', '-jar', str(jar),
                                     '--spring.config.additional-location=file:' + str(config)],
                                    env=env, cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT, start_new_session=True)
            processes.append(proc)
            return proc
        def stop(proc):
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.wait(timeout=5)
        def cert(name, uri=None, server=False):
            key = out / (name + '.key'); req = out / (name + '.csr'); crt = out / (name + '.crt')
            run('openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key), '-out', str(req),
                '-subj', '/CN=' + name, capture_output=True)
            ext = out / (name + '.ext')
            ext.write_text('authorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage='
                           + ('serverAuth' if server else 'clientAuth') + '\nsubjectAltName='
                           + ('DNS:localhost' if server else 'URI:spiffe://finance.test/client/' + uri) + '\n')
            run('openssl', 'x509', '-req', '-in', str(req), '-CA', str(out / 'ca.crt'), '-CAkey', str(out / 'ca.key'),
                '-CAcreateserial', '-out', str(crt), '-days', '1', '-extfile', str(ext), capture_output=True)
            key.chmod(0o600)
            return str(crt), str(key)
        try:
            name = 'finance-grpc-' + uuid.uuid4().hex[:12]
            container = name
            run('docker', 'run', '-d', '--name', name, '--label', 'codex.task=' + name,
                '-p', '127.0.0.1::5432', '--cpus', '1', '--memory', '512m', '--pids-limit', '128',
                '-e', 'POSTGRES_USER=probe', '-e', 'POSTGRES_PASSWORD=fixture-only', '-e', 'POSTGRES_DB=finance_test',
                'postgres:16-alpine', '-c', 'max_connections=30', capture_output=True).stdout.strip()
            for _ in range(60):
                ready = subprocess.run(['docker', 'exec', container, 'pg_isready', '-h', '127.0.0.1', '-U', 'probe', '-d', 'finance_test'], capture_output=True, timeout=5)
                if ready.returncode == 0: break
                time.sleep(0.5)
            else: raise RuntimeError('PostgreSQL readiness timeout')
            migrations = sorted((auth / 'authorization-service/src/main/resources/db/migration').glob('V*.sql'),
                                key=lambda p: int(p.name.split('__')[0][1:]))
            sql('CREATE SCHEMA auth_db;\n' + '\n'.join(p.read_text() for p in migrations) + '''
CREATE ROLE auth_runtime LOGIN PASSWORD 'runtime-fixture-only' NOSUPERUSER;
GRANT USAGE ON SCHEMA auth_db TO auth_runtime;
GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA auth_db TO auth_runtime;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA auth_db TO auth_runtime;
''')
            dbport = run('docker', 'port', container, '5432', capture_output=True).stdout.strip().split(':')[-1]
            run('openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(out / 'ca.key'),
                '-out', str(out / 'ca.crt'), '-days', '1', '-subj', '/CN=Owned finance fixture CA',
                '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign', capture_output=True)
            (out / 'ca.key').chmod(0o600)
            authcert, authkey = cert('auth-server', server=True)
            accountcert, accountkey = cert('accounts-server', server=True)
            httpport, authport, accountport, accounthttp = [port() for _ in range(4)]
            base = 'https://localhost:' + str(httpport)
            context = ssl.create_default_context(cafile=str(out / 'ca.crt'))
            common = {'spring.profiles.active': 'dev', 'server.address': '127.0.0.1', 'logging.level.root': 'INFO',
                      'spring.datasource.url': 'jdbc:postgresql://127.0.0.1:' + dbport + '/finance_test',
                      'spring.datasource.username': 'auth_runtime', 'spring.datasource.password': 'runtime-fixture-only',
                      'spring.datasource.hikari.maximum-pool-size': 4, 'app.grpc.enabled': 'true',
                      'app.grpc.ca': out / 'ca.crt', 'app.grpc.trust-domain': 'finance.test'}
            authprops = common | {'server.port': httpport, 'server.ssl.certificate': 'file:' + authcert,
                'server.ssl.certificate-private-key': 'file:' + authkey, 'app.grpc.port': authport,
                'app.grpc.cert': authcert, 'app.grpc.key': authkey, 'app.oauth.issuer': base,
                'app.pepper.value': 'owned-rpc-fixture', 'app.bcrypt.iterations': 11, 'app.retention.enabled': 'false'}
            authproc = start(auth / 'authorization-service/build/libs/authorization-service-0.0.1-SNAPSHOT.jar', authprops, 'auth')
            def request(path, method='GET', data=None, basic=None, form=False):
                body = (urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()) if data is not None else None
                headers = {'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json'}
                if basic:
                    headers['Authorization'] = 'Basic ' + base64.b64encode((basic[0] + ':' + basic[1]).encode()).decode()
                req = urllib.request.Request(base + path, data=body, method=method, headers=headers)
                with urllib.request.urlopen(req, context=context, timeout=10) as response:
                    value = response.read()
                    return json.loads(value) if value else None
            def wait_ready(url, proc, tls=None):
                last_error = 'no response'
                for _ in range(90):
                    if proc.poll() is not None: raise RuntimeError('Packaged service exited; readiness failed')
                    try:
                        with urllib.request.urlopen(url, context=tls, timeout=1) as response:
                            if json.load(response)['healthy']: return
                    except (OSError, ValueError, urllib.error.URLError) as error:
                        last_error = str(error)
                        time.sleep(0.3)
                raise RuntimeError('Packaged service readiness timeout: ' + last_error)
            wait_ready(base + '/api/deep_ping', authproc, context)
            owner = ('rpc-' + uuid.uuid4().hex[:12] + '@example.com', 'Aa1!SecurityProbe')
            redactions.append(owner[1])
            signup_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with signup_opener.open(base + '/api/csrf', timeout=10) as response:
                nonce = json.load(response)
            registration = urllib.request.Request(base + '/api/sign-up', method='POST',
                data=json.dumps({'firstName': 'RPC', 'lastName': 'Fixture', 'emailAddress': owner[0],
                    'phoneNumber': '1234567890', 'password': owner[1]}).encode(),
                headers={'Content-Type': 'application/json', nonce['headerName']: nonce['token']})
            with signup_opener.open(registration, timeout=10) as response:
                assert response.status == 200
            clients = [request('/api/applications', 'POST', {'application': {'appName': 'RPC ' + str(i),
                'shortDescription': 'Owned RPC fixture', 'redirectUrl': 'https://example.com'}}, basic=owner) for i in range(3)]
            source, target, other = clients
            redactions.extend(c['clientSecret'] for c in clients)
            endpoint = request('/api/applications/' + str(target['applicationId']) + '/endpoints', 'POST',
                {'httpMethod': 'POST', 'path': RPC_PATH, 'action': 'accounts.caller.read'}, basic=owner)
            grant = request('/api/applications/' + str(target['applicationId']) + '/grants', 'POST',
                {'sourceApplicationId': source['applicationId'], 'endpointId': endpoint['endpointId']}, basic=owner)
            def token(recipient=target, scope=None):
                data = {'grant_type': 'client_credentials', 'audience': recipient['clientId']}
                if scope: data['scope'] = scope
                issued = request('/oauth/token', 'POST', data, basic=(source['clientId'], source['clientSecret']), form=True)['access_token']
                redactions.append(issued)
                return issued
            value = token()
            sourcecert, sourcekey = cert('source', source['clientId'])
            recipientcert, recipientkey = cert('recipient', target['clientId'])
            othercert, otherkey = cert('other', other['clientId'])
            accountprops = common | {'server.port': accounthttp, 'app.grpc.port': accountport,
                'app.grpc.cert': accountcert, 'app.grpc.key': accountkey, 'app.grpc.auth-host': 'localhost',
                'app.grpc.auth-port': authport, 'app.grpc.auth-cert': recipientcert, 'app.grpc.auth-key': recipientkey,
                'app.grpc.auth-client-id': target['clientId'], 'app.grpc.auth-client-secret': target['clientSecret'],
                'app.grpc.endpoint-id': endpoint['endpointId'], 'app.grpc.issuer': base}
            accountproc = start(ROOT / 'accounts-service/build/libs/accounts-service-1.0.0.jar', accountprops, 'accounts')
            wait_ready('http://localhost:' + str(accounthttp) + '/api/deep_ping', accountproc)
            properties = {'ca': out / 'ca.crt', 'cert': sourcecert, 'key': sourcekey, 'mode': 'accounts',
                'port': accountport, 'token': value, 'authorization': 'Bearer ' + value, 'subject': source['applicationId'],
                'source': source['clientId'], 'audience': target['clientId'], 'issuer': base}
            def probe(label, expected, **changes):
                fixture = out / 'probe.properties'
                fixture.write_text('\n'.join(k + '=' + str(v) for k, v in (properties | changes | {'expected': expected}).items()) + '\n')
                fixture.chmod(0o600)
                try:
                    run(str(ROOT / 'grpc-e2e/build/install/grpc-e2e/bin/grpc-e2e'), env=env | {'FINANCE_GRPC_FIXTURE': str(fixture)},
                        timeout=15, capture_output=True)
                except subprocess.CalledProcessError as error:
                    diagnostic = error.stderr[-4000:]
                    for secret in redactions:
                        diagnostic = diagnostic.replace(secret, '[REDACTED]')
                    raise AssertionError('RPC case failed: ' + label + '\n' + diagnostic) from None
                results.append(label)
                print('PASS ' + label, flush=True)
            recipient_basic = 'Basic ' + base64.b64encode((target['clientId'] + ':' + target['clientSecret']).encode()).decode()
            probe('authenticated-two-hop-gRPC', 'OK')
            probe('recipient-introspection', 'ACTIVE', mode='auth', port=authport, cert=recipientcert,
                  key=recipientkey, authorization=recipient_basic)
            claims = request('/oauth/introspect', 'POST', {'token': value},
                basic=(target['clientId'], target['clientSecret']), form=True)
            assert claims['active'] and claims['sub'] == str(source['applicationId']) and claims['aud'] == target['clientId']
            probe('recipient-wrong-secret', 'UNAUTHENTICATED', mode='auth', port=authport,
                  cert=recipientcert, key=recipientkey, authorization='Basic ' + base64.b64encode(
                      (target['clientId'] + ':' + 'z' * 43).encode()).decode())
            probe('missing-bearer', 'UNAUTHENTICATED', authorization='')
            probe('duplicate-bearer', 'UNAUTHENTICATED', duplicate='true')
            probe('invalid-token', 'UNAUTHENTICATED', authorization='Bearer ' + 'z' * 43)
            probe('wrong-peer-identity', 'UNAUTHENTICATED', cert=othercert, key=otherkey)
            probe('missing-client-certificate', 'UNAVAILABLE', cert='', key='')
            probe('recipient-cert-cannot-impersonate', 'UNAUTHENTICATED', mode='auth', port=authport,
                  cert=othercert, key=otherkey, authorization=recipient_basic)
            # A valid token for another action is authenticated but not authorized for GetCaller.
            second = request('/api/applications/' + str(target['applicationId']) + '/endpoints', 'POST',
                {'httpMethod': 'POST', 'path': '/other', 'action': 'other.read'}, basic=owner)
            request('/api/applications/' + str(target['applicationId']) + '/grants', 'POST',
                {'sourceApplicationId': source['applicationId'], 'endpointId': second['endpointId']}, basic=owner)
            probe('exact-method-action-required', 'PERMISSION_DENIED', authorization='Bearer ' + token(scope='other.read'))
            endpoint_other = request('/api/applications/' + str(other['applicationId']) + '/endpoints', 'POST',
                {'httpMethod': 'POST', 'path': RPC_PATH, 'action': 'accounts.caller.read'}, basic=owner)
            request('/api/applications/' + str(other['applicationId']) + '/grants', 'POST',
                {'sourceApplicationId': source['applicationId'], 'endpointId': endpoint_other['endpointId']}, basic=owner)
            probe('wrong-audience', 'UNAUTHENTICATED', authorization='Bearer ' + token(other))
            request('/oauth/revoke', 'POST', {'token': value}, basic=(source['clientId'], source['clientSecret']), form=True)
            probe('revoked-token', 'UNAUTHENTICATED')
            expired = token(scope='accounts.caller.read')
            expired_hash = hashlib.sha256(expired.encode()).hexdigest()
            sql("UPDATE auth_db.oauth_tokens SET issued_at=CURRENT_TIMESTAMP-INTERVAL '10 minutes', "
                "expires_at=CURRENT_TIMESTAMP-INTERVAL '1 minute' WHERE token_hash='" + expired_hash + "'")
            probe('expired-token', 'UNAUTHENTICATED', authorization='Bearer ' + expired)
            digest = hashlib.sha256(value.encode()).hexdigest()
            assert sql("SELECT revoked_at IS NOT NULL FROM auth_db.oauth_tokens WHERE token_hash='" + digest + "'") == 't'
            properties['authorization'] = 'Bearer ' + token(scope='accounts.caller.read')
            request('/api/applications/' + str(target['applicationId']) + '/grants/' + str(grant['grantId']), 'DELETE', basic=owner)
            probe('grant-revocation-no-cache', 'UNAUTHENTICATED')
            # New grants must not revive permissions captured by an older token.
            request('/api/applications/' + str(target['applicationId']) + '/grants', 'POST',
                {'sourceApplicationId': source['applicationId'], 'endpointId': endpoint['endpointId']}, basic=owner)
            probe('regrant-does-not-revive-token', 'UNAUTHENTICATED')
            properties['authorization'] = 'Bearer ' + token(scope='accounts.caller.read')
            probe('fresh-token-after-regrant', 'OK')
            old_value = properties['authorization'].split(' ', 1)[1]
            rotated = request('/api/applications/' + str(target['applicationId']) + '/credentials/rotate', 'POST', basic=owner)
            redactions.append(rotated['clientSecret'])
            new_basic = 'Basic ' + base64.b64encode((target['clientId'] + ':' + rotated['clientSecret']).encode()).decode()
            probe('rotated-recipient-old-secret-denied', 'UNAUTHENTICATED', mode='auth', port=authport,
                  cert=recipientcert, key=recipientkey, authorization=recipient_basic)
            probe('rotation-invalidates-old-token', 'INACTIVE', mode='auth', port=authport, cert=recipientcert,
                  key=recipientkey, authorization=new_basic, token=old_value)
            stop(accountproc)
            accountprops['app.grpc.auth-client-secret'] = rotated['clientSecret']
            accountproc = start(ROOT / 'accounts-service/build/libs/accounts-service-1.0.0.jar', accountprops, 'accounts-rotated')
            wait_ready('http://localhost:' + str(accounthttp) + '/api/deep_ping', accountproc)
            properties['authorization'] = 'Bearer ' + token(scope='accounts.caller.read')
            probe('fresh-token-after-rotation', 'OK')
            stop(authproc)
            probe('authorization-outage-fails-closed', 'UNAVAILABLE')
            stop(accountproc)
            for log in out.glob('*.log'):
                text = log.read_text()
                assert all(secret not in text for secret in redactions), 'Secret found in service log'
            results.append('no-plaintext-secrets-in-service-logs')
            print(json.dumps({'checks': len(results), 'results': results, 'production': False}), flush=True)
        except BaseException:
            for log in out.glob('*.log'):
                text = log.read_text()[-20000:]
                for secret in redactions:
                    text = text.replace(secret, '[REDACTED]')
                print(log.name + ': ' + text, flush=True)
            raise
        finally:
            errors = []
            for proc in reversed(processes):
                try: stop(proc)
                except Exception as error: errors.append(type(error).__name__)
            for handle in handles: handle.close()
            if container is not None:
                try:
                    owned = run('docker', 'ps', '-aq', '--filter', 'name=^/' + container + '$', capture_output=True).stdout.strip()
                    if owned:
                        run('docker', 'stop', '--time', '5', container, capture_output=True)
                        run('docker', 'rm', container, capture_output=True)
                    assert not run('docker', 'ps', '-aq', '--filter', 'name=^/' + container + '$', capture_output=True).stdout.strip()
                except Exception as error: errors.append(type(error).__name__)
            if errors: raise RuntimeError('Owned resource cleanup failed: ' + ','.join(errors))
            print('Owned JVMs, probe channels, certificate fixtures and PostgreSQL cleaned', flush=True)


if __name__ == '__main__':
    main()

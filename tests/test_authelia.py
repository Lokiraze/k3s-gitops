import sqlite3
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
AUTH = ROOT / 'kubernetes/apps/security/authelia/app'
SONARR = ROOT / 'kubernetes/apps/media/sonarr/app'
APPS = [('sonarr', 'tv', 80), ('radarr', 'movies', 80), ('lidarr', 'grooves', 8686),
        ('prowlarr', 'prowlarr', 80), ('bazarr', 'bazarr', 6767), ('whisparr', 'whisparr', 6969)]
GAME_ADMINS = ['colony-admin', 'tactics-admin', 'tds-admin', 'steamtactics-admin']


def read(path):
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize('app,host,port', APPS)
def test_only_lokiraze_can_open_apps_and_failures_deny_access(app, host, port):
    directory = SONARR.parent.parent / app / 'app'
    access = read(AUTH / 'configuration.yaml')['access_control']
    assert access['default_policy'] == 'deny'
    assert access['rules'] == [{
        'domain': [host + '.${SECRET_DOMAIN}' for _, host, _ in APPS]
        + ['zwave.${SECRET_DOMAIN}', 'cctv.${SECRET_DOMAIN}', 'librarian.${SECRET_DOMAIN}', 'cleanuparr.${SECRET_DOMAIN}', 'sports.${SECRET_DOMAIN}', 'recyclarr.${SECRET_DOMAIN}']
        + [host + '.${SECRET_DOMAIN}' for host in GAME_ADMINS],
        'subject': 'user:lokiraze', 'policy': 'one_factor',
    }]
    policy = read(directory / 'securitypolicy.yaml')['spec']
    assert policy['targetRefs'] == [{
        'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'name': app,
    }]
    assert policy['extAuth']['failOpen'] is False
    assert policy['extAuth']['http']['path'] == '/api/authz/ext-authz/'
    assert read(AUTH / 'httproute.yaml')['spec']['parentRefs'][0]['name'] == 'envoy-internal'


def test_calibre_web_uses_native_login_on_the_internal_gateway():
    directory = ROOT / 'kubernetes/apps/media/calibre-web/app'
    route = read(directory / 'httproute.yaml')['spec']
    assert route['hostnames'] == ['read.${SECRET_DOMAIN}']
    assert route['parentRefs'] == [{'name': 'envoy-internal', 'namespace': 'network', 'sectionName': 'https'}]
    assert route['rules'] == [{
        'filters': [{
            'type': 'RequestHeaderModifier',
            'requestHeaderModifier': {'remove': ['Remote-User', 'Remote_User']},
        }],
        'backendRefs': [{'name': 'calibre-web', 'port': 8083}],
    }]
    network = read(directory / 'networkpolicy.yaml')['spec']
    assert network['podSelector'] == {'matchLabels': {'app.kubernetes.io/name': 'calibre-web'}}
    assert network['ingress'] == [{
        'from': [{
            'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'network'}},
            'podSelector': {'matchLabels': {'gateway.envoyproxy.io/owning-gateway-name': 'envoy-internal'}},
        }],
        'ports': [{'protocol': 'TCP', 'port': 8083}],
    }]
    resources = read(directory / 'kustomization.yaml')['resources']
    assert './networkpolicy.yaml' in resources
    assert './securitypolicy.yaml' not in resources and './opds-httproute.yaml' not in resources
    ks = read(directory.parent / 'ks.yaml')['spec']
    assert ks['prune'] is True
    assert {'name': 'cluster-apps-authelia'} not in ks.get('dependsOn', [])


def test_recyclarr_ui_and_api_require_authelia():
    directory = SONARR.parent.parent / 'recyclarr/app'
    values = read(directory / 'helmrelease.yaml')['spec']['values']
    env = values['controllers']['main']['containers']['recyclarr']['env']
    assert env['RECYCLARR_AUTH_DISABLED'] == 'true'
    route = read(directory / 'httproute.yaml')['spec']
    assert route['hostnames'] == ['recyclarr.${SECRET_DOMAIN}']
    assert route['parentRefs'] == [{'name': 'envoy-internal', 'namespace': 'network', 'sectionName': 'https'}]
    assert route['rules'] == [{'backendRefs': [{'name': 'recyclarr', 'port': 7982}]}]
    policy = read(directory / 'securitypolicy.yaml')['spec']
    assert policy['targetRefs'] == [{'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'name': 'recyclarr'}]
    assert policy['extAuth']['failOpen'] is False
    assert policy['extAuth']['http']['backendRefs'] == [{'name': 'authelia', 'namespace': 'security', 'port': 9091}]
    assert policy['extAuth']['http']['path'] == '/api/authz/ext-authz/'
    network = read(directory / 'networkpolicy.yaml')['spec']
    assert network['podSelector'] == {'matchLabels': {'app.kubernetes.io/name': 'recyclarr'}}
    assert network['policyTypes'] == ['Ingress']
    assert network['ingress'] == [{
        'from': [{
            'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'network'}},
            'podSelector': {'matchLabels': {'gateway.envoyproxy.io/owning-gateway-name': 'envoy-internal'}},
        }],
        'ports': [{'protocol': 'TCP', 'port': 7982}],
    }]
    resources = read(directory / 'kustomization.yaml')['resources']
    for filename in ('httproute.yaml', 'securitypolicy.yaml', 'networkpolicy.yaml'):
        assert './' + filename in resources
    assert not (directory / 'api-httproute.yaml').exists()
    assert {'name': 'cluster-apps-authelia'} in read(directory.parent / 'ks.yaml')['spec']['dependsOn']


def test_calibre_web_disables_saved_proxy_login_on_a_restored_database(tmp_path):
    directory = ROOT / 'kubernetes/apps/media/calibre-web/app'
    controller = read(directory / 'helmrelease.yaml')['spec']['values']['controllers']['main']
    init = controller['initContainers']['disable-proxy-auth']
    assert init['dependsOn'] == 'verify-restored-data'
    assert init['image'] == controller['containers']['calibre-web']['image']

    database = tmp_path / 'app.db'
    with sqlite3.connect(database) as db:
        db.executescript('''
            CREATE TABLE settings (config_allow_reverse_proxy_header_login BOOLEAN,
                                   config_reverse_proxy_login_header_name VARCHAR, config_anonbrowse INTEGER);
            INSERT INTO settings VALUES (1, 'Remote-User', 0);
            CREATE TABLE user (id INTEGER PRIMARY KEY, name VARCHAR, role INTEGER, password VARCHAR);
            INSERT INTO user VALUES (1, 'admin', 3, 'existing hash'), (2, 'Guest', 32, '');
            CREATE TABLE shelf (user_id INTEGER REFERENCES user(id), name VARCHAR);
            INSERT INTO shelf VALUES (1, 'Favorites');
        ''')

    command = init['command'][-1].replace('/config/app.db', str(database))
    for _ in range(2):
        exec(command, {})
    with sqlite3.connect(database) as db:
        assert db.execute('SELECT * FROM settings').fetchall() == [(0, 'Remote-User', 0)]
        assert db.execute('SELECT * FROM user ORDER BY id').fetchall() == [
            (1, 'admin', 3, 'existing hash'), (2, 'Guest', 32, ''),
        ]
        assert db.execute('SELECT * FROM shelf').fetchall() == [(1, 'Favorites')]


def test_game_admin_routes_require_authelia_and_csrf_protection():
    nsg = ROOT / 'kubernetes/apps/nsg'
    access = nsg / 'admin-access'
    policy = read(access / 'app/securitypolicy.yaml')['spec']
    assert policy['targetRefs'] == [
        {'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'name': name}
        for name in ('colony-colony-admin', 'tactics-tactics-admin', 'tds-admin', 'steamtactics-admin-web')
    ]
    assert policy['csrf'] == {}
    assert policy['extAuth']['failOpen'] is False
    assert policy['extAuth']['http']['backendRefs'] == [
        {'name': 'authelia', 'namespace': 'security', 'port': 9091},
    ]
    grant = read(AUTH / 'referencegrant.yaml')['spec']
    assert {'group': 'gateway.envoyproxy.io', 'kind': 'SecurityPolicy', 'namespace': 'nsg'} in grant['from']
    dependencies = read(access / 'ks.yaml')['spec']['dependsOn']
    assert {'name': 'cluster-apps-authelia'} in dependencies
    gateway_namespace = read(ROOT / 'kubernetes/apps/network/kustomization.yaml')['namespace']
    assert {'name': 'envoy-gateway', 'namespace': gateway_namespace} in dependencies
    for name in ('colony', 'tactics', 'tds', 'steamtactics'):
        assert {'name': 'nsg-admin-access'} in read(nsg / name / 'ks.yaml')['spec']['dependsOn']


@pytest.mark.parametrize('app,host,port', APPS)
def test_only_api_path_bypasses_sso_and_direct_lan_access_is_not_allowed(app, host, port):
    directory = SONARR.parent.parent / app / 'app'
    api = read(directory / 'api-httproute.yaml')['spec']
    assert api['hostnames'] == [host + '.${SECRET_DOMAIN}']
    matches = [{'path': {'type': 'PathPrefix', 'value': '/api'}}]
    if app == 'prowlarr':
        matches.append({'path': {'type': 'RegularExpression', 'value': '^/[0-9]+/(api|download)/?$'}})
    assert api['rules'][0]['matches'] == matches
    assert api['rules'][0]['backendRefs'] == [{'name': app, 'port': port}]
    network = read(directory / 'networkpolicy.yaml')['spec']
    assert network['podSelector']['matchLabels'] == {'app.kubernetes.io/name': app}
    assert network['policyTypes'] == ['Ingress']
    for rule in network['ingress']:
        assert rule['ports'] == [{'protocol': 'TCP', 'port': port}]
        for peer in rule['from']:
            assert 'namespaceSelector' in peer and 'podSelector' in peer
            assert 'ipBlock' not in peer
    env = read(directory / 'helmrelease.yaml')['spec']['values']['controllers']['main']['containers'][app]['env']
    if app == 'bazarr':
        assert env['DYNACONF_AUTH__TYPE'] == '@none'
    else:
        assert env[f'{app.upper()}__AUTH__METHOD'] == 'External'
        assert env[f'{app.upper()}__AUTH__REQUIRED'] == 'Enabled'
    ks = read(directory.parent / 'ks.yaml')['spec']
    assert {'name': 'cluster-apps-authelia'} in ks['dependsOn']
    resources = read(directory / 'kustomization.yaml')['resources']
    for filename in ('securitypolicy.yaml', 'api-httproute.yaml', 'networkpolicy.yaml'):
        assert './' + filename in resources


def test_ldap_secrets_are_encrypted_and_session_storage_is_retained():
    secret = read(AUTH / 'secret.sops.yaml')
    assert 'sops' in secret
    assert all(value.startswith('ENC[') for value in secret['stringData'].values())
    ldap = read(AUTH / 'configuration.yaml')['authentication_backend']['ldap']
    assert ldap['user'] == 'uid=readonly,ou=people,dc=lokiraze,dc=dev'
    assert 'password' not in ldap
    pv, pvc = list(yaml.safe_load_all((AUTH / 'storage.yaml').read_text()))
    assert pv['spec']['persistentVolumeReclaimPolicy'] == 'Retain'
    assert pv['spec']['claimRef']['name'] == pvc['metadata']['name']
    assert pvc['spec']['volumeName'] == pv['metadata']['name']
    ks = read(SONARR.parent / 'ks.yaml')['spec']
    assert {'name': 'cluster-apps-authelia'} in ks['dependsOn']


def test_zwave_ui_is_protected_without_blocking_home_assistant():
    directory = ROOT / 'kubernetes/apps/home/zwave-js-ui/app'
    policy = read(directory / 'securitypolicy.yaml')['spec']
    assert policy['targetRefs'] == [{
        'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'name': 'zwave-js-ui',
    }]
    assert policy['extAuth']['failOpen'] is False
    assert policy['extAuth']['http']['backendRefs'] == [{'name': 'authelia', 'namespace': 'security', 'port': 9091}]
    grant = read(AUTH / 'referencegrant.yaml')['spec']
    assert {'group': 'gateway.envoyproxy.io', 'kind': 'SecurityPolicy', 'namespace': 'home'} in grant['from']
    network = read(directory / 'networkpolicy.yaml')['spec']
    assert network['podSelector']['matchLabels'] == {'app.kubernetes.io/name': 'zwave-js-ui'}
    assert network['policyTypes'] == ['Ingress']
    assert len(network['ingress']) == 2
    for rule, namespace, labels, port in zip(network['ingress'], ['network', 'home'], [
        {'gateway.envoyproxy.io/owning-gateway-name': 'envoy-internal'},
        {'app.kubernetes.io/name': 'home-assistant'},
    ], [8091, 3000]):
        assert rule == {'from': [{
            'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}},
            'podSelector': {'matchLabels': labels},
        }], 'ports': [{'protocol': 'TCP', 'port': port}]}
    resources = read(directory / 'kustomization.yaml')['resources']
    assert './securitypolicy.yaml' in resources and './networkpolicy.yaml' in resources
    assert not (directory / 'api-httproute.yaml').exists()
    assert {'name': 'cluster-apps-authelia'} in read(directory.parent / 'ks.yaml')['spec']['dependsOn']


def test_frigate_browser_is_protected_and_home_assistant_keeps_api_and_rtsp():
    directory = ROOT / 'kubernetes/apps/home/frigate/app'
    policy = read(directory / 'securitypolicy.yaml')['spec']
    assert policy['targetRefs'] == [{
        'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'name': 'frigate',
    }]
    assert policy['extAuth']['failOpen'] is False
    assert policy['extAuth']['http']['backendRefs'] == [{'name': 'authelia', 'namespace': 'security', 'port': 9091}]
    network = read(directory / 'networkpolicy.yaml')['spec']
    assert network['podSelector']['matchLabels'] == {'app.kubernetes.io/name': 'frigate'}
    assert network['policyTypes'] == ['Ingress']
    assert len(network['ingress']) == 2
    for rule, namespace, labels, ports in zip(network['ingress'], ['network', 'home'], [
        {'gateway.envoyproxy.io/owning-gateway-name': 'envoy-internal'},
        {'app.kubernetes.io/name': 'home-assistant'},
    ], [[8971], [8971, 8554]]):
        assert rule == {'from': [{
            'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}},
            'podSelector': {'matchLabels': labels},
        }], 'ports': [{'protocol': 'TCP', 'port': port} for port in ports]}
    values = read(directory / 'helmrelease.yaml')['spec']['values']
    config = yaml.safe_load(values['configMaps']['config']['data']['config.yml'])
    assert config['auth']['enabled'] is False
    assert config['proxy'] == {'header_map': {'user': 'remote-user'}, 'default_role': 'admin'}
    assert 'Remote-User' in policy['extAuth']['http']['headersToBackend']
    resources = read(directory / 'kustomization.yaml')['resources']
    assert './securitypolicy.yaml' in resources and './networkpolicy.yaml' in resources
    assert not (directory / 'api-httproute.yaml').exists()
    assert {'name': 'cluster-apps-authelia'} in read(directory.parent / 'ks.yaml')['spec']['dependsOn']

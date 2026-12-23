"""Keep the real sender manifest's review invalidation within feature boundaries."""

import importlib.util
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('flow_policy_checker', REPO / 'tools/flow-docs/flow_checker.py')
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


@pytest.fixture
def candidate():
    tree = CHECKER.Tree(REPO)
    # Other WIP edits may still await snapshot; this test concerns input ownership.
    loaded = CHECKER.load(tree, 'docs/flow-manifest.json', verify=False)
    base = 'a' * 40
    return tree, loaded, base, CHECKER.fingerprints(tree, loaded, base)


INSTALLER_FEATURES = {
    'sender.distribution', 'sender.build', 'sender.compiled-lifecycle',
    'sender.source-lifecycle', 'sender.release-orchestration',
}


@pytest.mark.parametrize(('path', 'expected'), [
    ('scripts/release-tests/source_acceptance.py', {
        'sender.build', 'sender.source-lifecycle', 'sender.compiled-lifecycle',
        'sender.release-orchestration',
    }),
    ('scripts/watch_checks.py', {'development.delivery'}),
    ('tests/test_watch_checks.py', {'development.delivery'}),
    ('scripts/github-required-checks.json', {'development.delivery'}),
    ('tests/test_required_checks.py', {'development.delivery'}),
    ('docs/agents/delivery.md', {'development.delivery'}),
    ('scripts/windows/install_windows_sender_task.ps1', INSTALLER_FEATURES),
    ('scripts/windows/start_windows_sender.ps1', INSTALLER_FEATURES),
    ('hwmonitor_mqtt/platforms/install.py', INSTALLER_FEATURES),
    ('hwmonitor_mqtt/platforms/detect.py', INSTALLER_FEATURES),
    ('hwmonitor_mqtt/platforms/pve_bootstrap.py', INSTALLER_FEATURES | {'sender.pve-local', 'sender.smart-discovery'}),
    ('hwmonitor_mqtt/platforms/pve_token.py', INSTALLER_FEATURES),
    ('hwmonitor_mqtt/clients/pve.py', INSTALLER_FEATURES | {'sender.smart-discovery'}),
    ('tests/_pwsh.py', INSTALLER_FEATURES),
    ('tests/test_powershell_syntax.py', INSTALLER_FEATURES),
    ('docs/deployment/installation.md', {
        'sender.distribution', 'sender.compiled-lifecycle', 'sender.source-lifecycle',
        'sender.pve-local', 'sender.smart-discovery',
    }),
    ('docs/configuration/pve.env.example', {
        'sender.build', 'sender.release-inspection', 'sender.compiled-lifecycle',
        'sender.release-orchestration', 'sender.source-lifecycle',
        'sender.pve-local', 'sender.smart-discovery',
    }),
    ('uv.lock', {
        'sender.build', 'sender.compiled-lifecycle', 'sender.source-lifecycle',
        'sender.release-orchestration',
    }),
    ('tests/fixtures/release-notices/wmi.txt', {
        'sender.build', 'sender.release-inspection', 'sender.compiled-lifecycle',
        'sender.release-orchestration',
    }),
])
def test_feature_inputs_only_invalidate_their_consumers(candidate, monkeypatch, path, expected):
    tree, loaded, base, before = candidate
    read = tree.read
    monkeypatch.setattr(tree, 'read', lambda name: read(name) + b'\nchanged input\n' if name == path else read(name))
    after = CHECKER.fingerprints(tree, loaded, base)
    assert {feature for feature in before if before[feature] != after[feature]} == expected


@pytest.mark.parametrize('path', [
    'AGENTS.md', 'tools/flow-docs/flow_checker.py', 'docs/flows/contracts.md',
])
def test_common_policy_still_invalidates_every_feature(candidate, monkeypatch, path):
    tree, loaded, base, before = candidate
    read = tree.read
    monkeypatch.setattr(tree, 'read', lambda name: read(name) + b'\nchanged policy\n' if name == path else read(name))
    after = CHECKER.fingerprints(tree, loaded, base)
    assert all(before[feature] != after[feature] for feature in before)


def test_changing_comparison_base_still_invalidates_every_fingerprint(candidate):
    tree, loaded, _, before = candidate
    after = CHECKER.fingerprints(tree, loaded, 'b' * 40)
    assert all(before[feature] != after[feature] for feature in before)


def changed(candidate, manifest, tree=None):
    original_tree, _, base, before = candidate
    sources = {item['path']: item for item in manifest['sources']}
    features = {item['id']: item for item in manifest['features']}
    after = CHECKER.fingerprints(tree or original_tree, (manifest, sources, features), base)
    return {identity for identity in before if before[identity] != after[identity]}


def test_registered_literal_only_invalidates_owner_and_dependents(candidate, monkeypatch):
    from copy import deepcopy
    tree, loaded, _, before = candidate
    manifest = deepcopy(loaded[0])
    feature = next(f for f in manifest['features'] if f['id'] == 'development.delivery')
    path = 'new-registered-input.txt'
    manifest['scope']['include'].append(path)
    manifest['sources'].append({'path': path, 'kind': 'file'})
    feature['mappings'].append({'path': path, 'node': feature['mappings'][0]['node']})
    read = tree.read
    monkeypatch.setattr(tree, 'read', lambda name: b'new' if name == path else read(name))
    closures = CHECKER.closure({f['id']: f for f in manifest['features']})
    expected = {identity for identity, dependencies in closures.items() if feature['id'] in dependencies}
    assert expected != set(before)
    assert changed(candidate, manifest) == expected


def test_removing_registered_input_invalidates_owners(candidate):
    from copy import deepcopy
    manifest = deepcopy(candidate[1][0])
    path = 'docs/agents/delivery.md'
    owners = {f['id'] for f in manifest['features'] if any(m['path'] == path for m in f['mappings'])}
    manifest['scope']['include'].remove(path)
    manifest['sources'] = [s for s in manifest['sources'] if s['path'] != path]
    for feature in manifest['features']:
        feature['mappings'] = [m for m in feature['mappings'] if m['path'] != path]
    assert owners <= changed(candidate, manifest)


def test_removing_include_does_not_hide_registered_content(candidate, monkeypatch):
    from copy import deepcopy
    tree, loaded, _, _ = candidate
    manifest = deepcopy(loaded[0])
    path = 'docs/agents/delivery.md'
    manifest['scope']['include'].remove(path)
    assert changed(candidate, manifest) == set()
    read = tree.read
    monkeypatch.setattr(tree, 'read', lambda name: read(name) + b'changed' if name == path else read(name))
    assert 'development.delivery' in changed(candidate, manifest)


@pytest.mark.parametrize('kind', ['wildcard', 'unregistered', 'exclude'])
def test_scope_policy_changes_invalidate_all(candidate, kind):
    from copy import deepcopy
    manifest = deepcopy(candidate[1][0])
    if kind == 'exclude':
        manifest['scope']['exclude']['new-exclusion'] = 'reason'
    else:
        manifest['scope']['include'].append('new-*' if kind == 'wildcard' else 'new-literal')
    assert changed(candidate, manifest) == set(candidate[3])


def test_load_rejects_unregistered_included_input(candidate, monkeypatch):
    from copy import deepcopy
    tree, loaded, _, _ = candidate
    manifest = deepcopy(loaded[0])
    manifest['scope']['include'].append('unregistered-input')
    monkeypatch.setattr(tree, 'json', lambda path: manifest)
    monkeypatch.setattr(tree, 'entries', {**tree.entries, 'unregistered-input': None})
    monkeypatch.setattr(CHECKER, 'source_record', lambda tree, source: source)
    with pytest.raises(CHECKER.Invalid, match='unregistered source inputs'):
        CHECKER.load(tree, 'docs/flow-manifest.json', verify=True)

"""Negative regression coverage for executable-wrapper provenance and gate reuse."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import stat
import unittest
import urllib.error
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import dependency_governance as g
import maven_wrapper_policy as p
from dependency_governance_selfcheck import canonical_fixture

ROOT = Path(__file__).resolve().parents[2]
CONFIG = json.loads((ROOT / '.github/dependency-governance.json').read_text())
BASE, HEAD = 'a' * 40, 'b' * 40
OLD, NEW = '3.3.4', '3.4.0'
PROPS = 'wrapperVersion={}\ndistributionType=only-script\ndistributionUrl=https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.10.3/apache-maven-3.10.3-bin.zip\ndistributionSha256Sum=' + 'd' * 64 + '\n'
POM = '<project>\n  <build>\n    <plugins>\n      <plugin>\n        <groupId>org.example</groupId>\n        <artifactId>plugin</artifactId>\n        <version>{}</version>\n      </plugin>\n    </plugins>\n  </build>\n</project>\n'


def blob(data):
    return hashlib.sha1(f'blob {len(data)}\0'.encode() + data, usedforsecurity=False).hexdigest()


def archive(version, *, alter=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        for name in ('mvnw', 'mvnw.cmd', 'mvnwDebug', 'mvnwDebug.cmd'):
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (stat.S_IFREG | (0o644 if name.endswith('.cmd') else 0o755)) << 16
            z.writestr(entry, f'official-{name}-{version}\r\n'.encode())
        if alter:
            alter(z)
    return stream.getvalue()


class Api:
    def __init__(self, grouped=True):
        self.source = {}
        self.trees = {}
        self.calls = []
        for commit, version, pom_version in ((BASE, OLD, '1.2.0'), (HEAD, NEW, '1.3.0' if grouped else '1.2.0')):
            self.source[commit] = {p.PROPERTIES: PROPS.format(version), 'pom.xml': POM.format(pom_version),
                                  **{name: f'official-{name}-{version}\r\n' for name in ('mvnw', 'mvnw.cmd')}}
        self.rebind()
        self.files = [{'filename': path, 'status': 'modified', 'sha': blob(self.source[HEAD][path].encode())}
                      for path in (sorted(p.WRAPPER_FILES) + (['pom.xml'] if grouped else []))]
        self.metadata = [{'name': p.DEPENDENCY, 'version': NEW, 'updateType': 'version-update:semver-minor'}]
        if grouped:
            self.metadata.append({'name': 'org.example:plugin', 'version': '1.3.0', 'updateType': 'version-update:semver-minor'})

    def rebind(self):
        for commit in (BASE, HEAD):
            self.trees[commit] = {'sha': commit, 'truncated': False, 'tree': [
                {'path': name, 'type': 'blob', 'mode': p.MODES[name], 'size': len(text.encode()), 'sha': blob(text.encode())}
                for name, text in self.source[commit].items()]}
        if hasattr(self, 'files'):
            for item in self.files:
                item['sha'] = blob(self.source[HEAD][item['filename']].encode())

    def get(self, path):
        self.calls.append(path)
        if path.startswith('/git/commits/'):
            commit = path.split('/')[-1]
            return {'sha': commit, 'tree': {'sha': commit}}
        if path.startswith('/git/trees/'):
            return copy.deepcopy(self.trees[path.split('/')[-1].split('?')[0]])
        raise AssertionError(path)

    def file_at(self, name, commit):
        self.calls.append((name, commit))
        return self.source[commit][name]

    def validate(self, **kwargs):
        return p.validate_wrapper_update(self, self.files, BASE, HEAD, self.metadata, CONFIG,
                                         g.validate_maven_semantic_change, kwargs.get('fetch_archive', archive))


class PolicyTests(unittest.TestCase):
    def test_grouped_pom_and_wrapper_use_existing_semantics(self):
        result = Api().validate()
        self.assertTrue(result['eligible'], result)
        self.assertEqual({x['name'] for x in result['changes']}, {p.DEPENDENCY, 'org.example:plugin'})
        self.assertEqual(len(result['wrapperProvenance']), 2)

    def test_wrapper_only_is_independently_supported(self):
        self.assertTrue(Api(False).validate()['eligible'])

    def test_exact_closed_world_classifier(self):
        api = Api()
        self.assertEqual(g.classify_ecosystem(api.files, CONFIG), 'maven-wrapper')
        for files in (api.files[:-2], api.files + [api.files[0]], api.files + [{'filename': 'arbitrary.sh'}]):
            self.assertEqual(g.classify_ecosystem(files, CONFIG), 'unknown')

    def test_policy_paths_cannot_lose_manual_review(self):
        for name in p.POLICY_FILES:
            config = copy.deepcopy(CONFIG)
            config['manualReviewPaths'].remove(name)
            self.assertIn(f'{name} must require manual review', g.validate_config(config))

    def test_source_bytes_cannot_disagree_with_tree(self):
        api = Api(); api.source[HEAD]['mvnw'] += 'injected'
        self.assertFalse(api.validate()['eligible'])

    def test_bad_head_file_response_is_rejected(self):
        api = Api(); api.files[0]['sha'] = 'f' * 40
        self.assertFalse(api.validate()['eligible'])

    def test_unpublished_script_and_custom_baseline_are_not_erased(self):
        for commit in (BASE, HEAD):
            for name in ('mvnw', 'mvnw.cmd'):
                api = Api(); api.source[commit][name] += 'injected'; api.rebind()
                self.assertFalse(api.validate()['eligible'])

    def test_windows_line_endings_are_byte_exact(self):
        api = Api(); api.source[HEAD]['mvnw.cmd'] = api.source[HEAD]['mvnw.cmd'].replace('\r\n', '\n'); api.rebind()
        self.assertFalse(api.validate()['eligible'])

    def test_runtime_checksum_url_type_and_property_inventory_stay_bound(self):
        mutations = [lambda t: t.replace('d' * 64, 'e' * 64),
                     lambda t: t.replace('3.10.3', '3.10.4'),
                     lambda t: t.replace('only-script', 'bin'),
                     lambda t: t.replace('https://repo.maven.apache.org', 'https://example.invalid'),
                     lambda t: t + 'wrapperUrl=https://example.invalid/x\n',
                     lambda t: t.replace('distributionType=only-script', 'wrapperVersion=3.4.0'),
                     lambda t: t.replace('wrapperVersion=3.4.0', 'wrapperVersion=3.4.0-SNAPSHOT')]
        for mutate in mutations:
            api = Api(); api.source[HEAD][p.PROPERTIES] = mutate(api.source[HEAD][p.PROPERTIES]); api.rebind()
            self.assertFalse(api.validate()['eligible'])

    def test_same_downgrade_and_false_signed_class_rejected(self):
        for version, kind in [('3.3.4', 'patch'), ('3.2.0', 'minor'), ('3.4.0', 'major'), ('4.0.0', 'minor')]:
            api = Api(); api.source[HEAD][p.PROPERTIES] = PROPS.format(version); api.metadata[0].update(version=version, updateType='version-update:semver-' + kind); api.rebind()
            self.assertFalse(api.validate()['eligible'])

    def test_extra_duplicate_missing_and_wrong_signed_intent_rejected(self):
        for mutate in [lambda a: a.metadata.clear(), lambda a: a.metadata.append(a.metadata[0]),
                       lambda a: a.metadata[0].update(version='3.4.1'),
                       lambda a: a.metadata.append({'name': 'unsigned:extra', 'updateType': 'version-update:semver-patch'})]:
            api = Api(); mutate(api); self.assertFalse(api.validate()['eligible'])

    def test_grouped_pom_configuration_change_does_not_hide_in_wrapper_upgrade(self):
        api = Api(); api.source[HEAD]['pom.xml'] += '<execute>evil</execute>\n'; api.rebind()
        self.assertFalse(api.validate()['eligible'])

    def test_unknown_archive_bytes_never_qualify(self):
        self.assertFalse(Api().validate(fetch_archive=lambda v: b'not zip')['eligible'])

    def test_archive_duplicate_extra_traversal_and_symlink_rejected(self):
        for extra in ('mvnw', '../mvnw', '/mvnw', 'evil.sh'):
            with self.subTest(extra=extra):
                raw = archive(NEW, alter=lambda z: z.writestr(extra, 'x'))
                with self.assertRaises(p.PolicyBlock): p.archive_scripts(raw)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            for name in ('mvnw', 'mvnw.cmd', 'mvnwDebug', 'mvnwDebug.cmd'):
                info = zipfile.ZipInfo(name); info.external_attr = (stat.S_IFLNK | 0o777) << 16; z.writestr(info, 'target')
        with self.assertRaises(p.PolicyBlock): p.archive_scripts(stream.getvalue())

    def test_registry_unavailability_does_not_become_semantic_success(self):
        def unavailable(version): raise p.RegistryError('unavailable')
        with self.assertRaises(p.RegistryError): Api().validate(fetch_archive=unavailable)

    def test_registry_redirect_refused(self):
        with self.assertRaises(p.RegistryError): p.NoRedirect().redirect_request(None, None, 302, None, {}, 'https://evil.invalid')

    def test_unsafe_release_never_reaches_transport(self):
        for value in ('../3.4.0', '3.4.0?x', '3.04.0', '3.4.0-SNAPSHOT', '3.4', '0' * 500):
            with patch.object(p.urllib.request, 'build_opener') as transport:
                with self.assertRaises(p.PolicyBlock): p.fetch_distribution(value)
                transport.assert_not_called()


class RegistryTests(unittest.TestCase):
    def response(self, version=NEW):
        raw = archive(version)
        class Response(io.BytesIO):
            status = 200
            def geturl(self): return p.distribution_url(version)
        return Response(raw)

    def test_retry_is_bounded_to_identical_credential_free_get(self):
        with patch.object(p.urllib.request, 'build_opener') as factory, patch.object(p.time, 'sleep') as sleep:
            opener = factory.return_value
            opener.open.side_effect = [TimeoutError(), urllib.error.HTTPError(p.distribution_url(NEW), 503, 'unavailable', {}, None), self.response()]
            self.assertEqual(p.fetch_distribution(NEW), archive(NEW))
            self.assertEqual(opener.open.call_count, 3)
            requests = [c.args[0] for c in opener.open.call_args_list]
            self.assertTrue(all(r is requests[0] for r in requests))
            self.assertNotIn('Authorization', requests[0].headers)
            self.assertEqual(requests[0].get_method(), 'GET')
            self.assertEqual([c.args for c in sleep.call_args_list], [(1,), (2,)])

    def test_permanent_http_and_unknown_transport_never_retry(self):
        for exc in [urllib.error.HTTPError('x', code, 'failed', {}, None) for code in (301, 401, 403, 404, 429, 501)] + [urllib.error.URLError('certificate error')]:
            with patch.object(p.urllib.request, 'build_opener') as factory, patch.object(p.time, 'sleep') as sleep:
                factory.return_value.open.side_effect = exc
                with self.assertRaises(p.RegistryError): p.fetch_distribution(NEW)
                self.assertEqual(factory.return_value.open.call_count, 1); sleep.assert_not_called()


class IntegrationTests(unittest.TestCase):
    def test_real_assessment_reuses_provenance_pom_and_exact_gates(self):
        fixture = Api(); base, head, pull, commit = canonical_fixture()
        pull.update(changed_files=4, created_at=datetime.now(timezone.utc).isoformat())
        pull['head']['ref'] = 'dependabot/maven/group'
        commit['commit']['message'] = ('deps: wrapper and plugin\n---\nupdated-dependencies:\n'
            '- dependency-name: org.apache.maven.wrapper:maven-wrapper\n  dependency-version: 3.4.0\n  update-type: version-update:semver-minor\n'
            '- dependency-name: org.example:plugin\n  dependency-version: 1.3.0\n  update-type: version-update:semver-minor\n...\n' + CONFIG['signedOffBy'])
        orig = fixture.get
        def get(path):
            if path == '/pulls/54': return pull
            if path == '/git/ref/heads/main': return {'object': {'sha': base}}
            return orig(path)
        fixture.get = get
        def paginate(path, selector=None):
            if path == '/pulls/54/files': return fixture.files
            if path == '/pulls/54/commits': return [commit]
            raise AssertionError(path)
        fixture.paginate = paginate
        with patch.object(p, 'fetch_distribution', side_effect=archive), patch.object(g, 'qualification_for_head', return_value={'allSuccess': True}) as qualify:
            result = g.assess_pull(fixture, 54, CONFIG)
            self.assertTrue(result.provenance['eligible'], result.provenance)
            self.assertTrue(result.semantic['eligible'], result.semantic)
            self.assertTrue(result.qualification['allSuccess'])
            qualify.assert_called_once_with(fixture, pull, CONFIG)
            qualify.reset_mock()
            pull['user']['id'] = 1
            denied = g.assess_pull(fixture, 54, CONFIG)
            self.assertFalse(denied.semantic['eligible']); qualify.assert_not_called()

    def test_existing_merger_revalidates_and_never_bypasses_owner_or_failed_gate(self):
        base, head, pull, _ = canonical_fixture()
        good = g.Assessment(pull, base, [], 'maven-wrapper', {'eligible': True}, {'eligible': True}, {'eligible': True}, {'allSuccess': True})
        from dataclasses import replace
        api, owner = unittest.mock.Mock(), unittest.mock.Mock()
        for broken in [replace(good, semantic={'eligible': False}), replace(good, qualification={'allSuccess': False}), replace(good, base_sha='f' * 40)]:
            with patch.object(g, 'assess_pull', return_value=broken), patch.object(g, 'ensure_owner_review_and_approval') as approval:
                self.assertFalse(g.maybe_merge(api, owner, good, CONFIG, True)[0]); approval.assert_not_called(); api.put.assert_not_called()
        with patch.object(g, 'assess_pull', return_value=good), patch.object(g, 'ensure_owner_review_and_approval', side_effect=g.GovernanceError('owner unavailable')):
            with self.assertRaises(g.GovernanceError): g.maybe_merge(api, owner, good, CONFIG, True)
            api.put.assert_not_called()
        with patch.object(g, 'assess_pull', side_effect=[good, good]), patch.object(g, 'ensure_owner_review_and_approval'), patch.object(g, 'has_exact_owner_approval', return_value=False):
            self.assertFalse(g.maybe_merge(api, owner, good, CONFIG, True)[0]); api.put.assert_not_called()


def tree_negative_test(mutate):
    def test(self):
        api = Api(); mutate(api.trees[HEAD]); self.assertFalse(api.validate()['eligible'])
    return test
for label, mutate in {
    'truncated': lambda t: t.update(truncated=True), 'foreign_tree': lambda t: t.update(sha='f' * 40),
    'missing': lambda t: t['tree'].pop(), 'duplicate': lambda t: t['tree'].append(t['tree'][0]),
    'symlink': lambda t: t['tree'][0].update(mode='120000'), 'nonexec_launcher': lambda t: t['tree'][2].update(mode='100644'),
    'gitlink': lambda t: t['tree'][0].update(type='commit'), 'oversize': lambda t: t['tree'][0].update(size=p.MAX_MEMBER + 1),
    'wrong_blob': lambda t: t['tree'][0].update(sha='f' * 40), 'wrong_size': lambda t: t['tree'][0].update(size=True),
}.items():
    setattr(PolicyTests, 'test_tree_' + label, tree_negative_test(mutate))
for status in ('added', 'removed', 'renamed', 'copied'):
    def case(self, status=status):
        api = Api(); api.files[0]['status'] = status; self.assertFalse(api.validate()['eligible'])
    setattr(PolicyTests, 'test_status_' + status, case)



class BoundaryTests(unittest.TestCase):
    """Exercise each boundary independently of later incidental rejections."""

    def test_bad_changed_path_inventory_stops_before_source_reads(self):
        for transform in (
            lambda rows: rows[:-2],
            lambda rows: rows + [copy.deepcopy(rows[0])],
            lambda rows: rows + [{'filename': 'unexpected.sh', 'status': 'modified', 'sha': 'e' * 40}],
        ):
            api = Api()
            api.files = transform(api.files)
            result = api.validate()
            self.assertFalse(result['eligible'], result)
            self.assertEqual(api.calls, [])

    def test_matching_official_downgrade_bytes_still_cannot_authorize_downgrade(self):
        for version, kind in ((OLD, 'patch'), ('3.3.3', 'patch'), ('3.2.0', 'minor'), ('2.9.0', 'major')):
            api = Api(False)
            api.source[HEAD][p.PROPERTIES] = PROPS.format(version)
            for name in ('mvnw', 'mvnw.cmd'):
                api.source[HEAD][name] = f'official-{name}-{version}\r\n'
            api.metadata[0].update(version=version, updateType='version-update:semver-' + kind)
            api.rebind()
            loader = unittest.mock.Mock(side_effect=archive)
            result = api.validate(fetch_archive=loader)
            self.assertFalse(result['eligible'], result)
            self.assertIn('strictly increase', result['reasons'][0])
            loader.assert_not_called()

    def test_unrelated_duplicate_tree_paths_are_not_accepted_inventory(self):
        api = Api()
        extra = {'path': 'unrelated.txt', 'mode': '100644', 'type': 'blob', 'size': 1, 'sha': 'c' * 40}
        api.trees[HEAD]['tree'].extend([extra, copy.deepcopy(extra)])
        result = api.validate()
        self.assertFalse(result['eligible'], result)
        self.assertIn('duplicate', result['reasons'][0])

    def test_archive_byte_bound_precedes_zip_parsing(self):
        for raw in (b'', b'x' * (p.MAX_ARCHIVE + 1)):
            with patch.object(p.zipfile, 'ZipFile') as parser:
                with self.assertRaisesRegex(p.PolicyBlock, 'byte bound'):
                    p.archive_scripts(raw)
                parser.assert_not_called()

    def test_compressed_oversize_member_is_refused_before_any_member_read(self):
        # The complete compressed archive fits the download bound. Each member
        # still has an independent expansion bound, including unused debug files.
        for oversized_name in ('mvnw', 'mvnwDebug.cmd'):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_DEFLATED) as z:
                for name in ('mvnw', 'mvnw.cmd', 'mvnwDebug', 'mvnwDebug.cmd'):
                    entry = zipfile.ZipInfo(name)
                    entry.external_attr = (stat.S_IFREG | 0o755) << 16
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    z.writestr(entry, b'x' * (p.MAX_MEMBER + 1) if name == oversized_name else b'x')
            raw = stream.getvalue()
            self.assertLess(len(raw), p.MAX_ARCHIVE)
            with patch.object(p.zipfile.ZipFile, 'read') as reader:
                with self.assertRaisesRegex(p.PolicyBlock, 'oversized'):
                    p.archive_scripts(raw)
                reader.assert_not_called()

    def test_encryption_flag_is_rejected_before_password_or_member_processing(self):
        raw = bytearray(archive(NEW))
        # Set ZIP general-purpose encryption bit in the first central-directory
        # record. No encrypted fixture or credential is needed to test admission.
        central = raw.index(b'PK\x01\x02')
        raw[central + 8] |= 1
        with patch.object(p.zipfile.ZipFile, 'read') as reader:
            with self.assertRaisesRegex(p.PolicyBlock, 'encrypted'):
                p.archive_scripts(bytes(raw))
            reader.assert_not_called()

    def test_successful_http_body_cannot_hide_foreign_response_identity(self):
        for target in ('https://example.invalid/archive.zip', p.distribution_url(NEW) + '?redirected=1'):
            class ForeignResponse(io.BytesIO):
                status = 200
                def geturl(self):
                    return target
            with patch.object(p.urllib.request, 'build_opener') as factory, patch.object(p.time, 'sleep') as sleep:
                factory.return_value.open.return_value = ForeignResponse(archive(NEW))
                with self.assertRaisesRegex(p.RegistryError, 'response identity'):
                    p.fetch_distribution(NEW)
                self.assertEqual(factory.return_value.open.call_count, 1)
                sleep.assert_not_called()

    def test_empty_or_oversized_registry_body_is_not_a_successful_download(self):
        for raw in (b'', b'x' * (p.MAX_ARCHIVE + 1)):
            class BoundedResponse(io.BytesIO):
                status = 200
                def geturl(self):
                    return p.distribution_url(NEW)
                def read(self, size=-1):
                    if size != p.MAX_ARCHIVE + 1:
                        raise AssertionError('registry response must use exact byte bound')
                    return super().read(size)
            with patch.object(p.urllib.request, 'build_opener') as factory, patch.object(p.time, 'sleep') as sleep:
                factory.return_value.open.return_value = BoundedResponse(raw)
                with self.assertRaisesRegex(p.RegistryError, 'size bound or is empty'):
                    p.fetch_distribution(NEW)
                self.assertEqual(factory.return_value.open.call_count, 1)
                sleep.assert_not_called()

if __name__ == '__main__':
    unittest.main(verbosity=2)

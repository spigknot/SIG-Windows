"""Ensaio e promoção offline; nem o bucket nem a chave privada reais são usados."""
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import sync_r2 as sync


class Bucket:
    """Simula as precondições do R2 e guarda a ordem exata das escritas."""
    def __init__(self, production):
        self.data = {'sync_manifest.json': production}
        self.writes = []

    def get_object(self, *, Bucket, Key):
        assert Bucket == 'sig'
        if Key not in self.data:
            raise ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        body = self.data[Key]
        return {'Body': io.BytesIO(body), 'ETag': '"' + hashlib.md5(body).hexdigest() + '"'}

    def put_object(self, *, Bucket, Key, Body, **kw):
        assert Bucket == 'sig'
        if Key == 'sync_manifest.json':
            if kw['IfMatch'] != self.get_object(Bucket=Bucket, Key=Key)['ETag']:
                raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        else:
            assert kw['IfNoneMatch'] == '*'
            if Key in self.data:
                raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        self.data[Key] = Body if isinstance(Body, bytes) else Body.read()
        self.writes.append(Key)


class SyncR2Tests(unittest.TestCase):
    version = '20261231_001'
    previous = '20261214_001'

    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.package = self.root / 'package'
        keyfile = self.root / 'test.pem'
        keyfile.write_bytes(self.key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.enterContext(patch.object(sync, 'KEY_PATH', keyfile))
        self.enterContext(patch.object(sync.common, 'UPDATE_PUBLIC_KEY_N', self.key.public_key().public_numbers().n))
        for name in sync.common.SYNC_REQUIRED_FILES:
            path = self.package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'app' if name == 'sig.exe' else b'duplicado')
        self.files = sync.snapshot(self.package)
        self.body = sync.make_candidate(self.files, self.version, 1700000000)
        self.digest = hashlib.sha256(self.body).hexdigest()
        self.old = sync.make_candidate(self.files, self.previous, 1690000000)
        self.s3 = Bucket(self.old)
        self.receipt = dict(candidate=self.digest, version=self.version, from_version=self.previous, passed=True)

    def stage(self):
        return sync.stage(self.s3, self.package, self.files, self.body)

    def promote(self):
        return sync.promote(self.s3, self.files, self.version, self.digest, self.receipt)

    def test_stage_reuses_duplicate_content_and_never_touches_production(self):
        self.stage()
        self.assertEqual(3, len(self.s3.writes))
        self.assertEqual(sync.candidate_key(self.digest), self.s3.writes[-1])
        self.assertTrue(all(k.startswith('objects/') for k in self.s3.writes[:-1]))
        self.assertEqual(self.old, self.s3.data['sync_manifest.json'])
        self.stage()
        self.assertEqual(3, len(self.s3.writes))

    def test_interrupted_stage_resumes_without_overwrite(self):
        put = self.s3.put_object
        lock = threading.Lock()

        def interrupted(**kwargs):
            with lock:
                if len(self.s3.writes) == 1:
                    raise OSError('interrompido')
                return put(**kwargs)
        with patch.object(self.s3, 'put_object', side_effect=interrupted), self.assertRaises(OSError):
            self.stage()
        self.assertEqual(1, len(self.s3.writes))
        self.assertNotIn(sync.candidate_key(self.digest), self.s3.data)
        self.stage()
        self.assertEqual(3, len(self.s3.writes))
        self.assertEqual(self.old, self.s3.data['sync_manifest.json'])

    def test_promotion_only_writes_exact_tested_bytes_without_resigning(self):
        self.stage()
        self.s3.writes.clear()
        with patch.object(sync, 'sign_manifest', side_effect=AssertionError):
            self.promote()
        self.assertEqual(['sync_manifest.json'], self.s3.writes)
        self.assertEqual(self.body, self.s3.data['sync_manifest.json'])
        with self.assertRaises(ValueError):
            self.promote()

    def test_racing_publication_cannot_be_overwritten(self):
        self.stage()
        put = self.s3.put_object
        def race(**kwargs):
            self.s3.data['sync_manifest.json'] = 'outra publicação'.encode()
            return put(**kwargs)
        with patch.object(self.s3, 'put_object', side_effect=race), self.assertRaises(ClientError):
            self.promote()
        self.assertEqual('outra publicação'.encode(), self.s3.data['sync_manifest.json'])

    def test_missing_corrupt_or_changed_object_stops_promotion(self):
        self.stage()
        obj = self.s3.writes[0]
        for content in [b'x' * len(self.s3.data[obj]), None]:
            with self.subTest(content=content):
                if content is None:
                    del self.s3.data[obj]
                else:
                    self.s3.data[obj] = content
                with self.assertRaises((ValueError, ClientError)):
                    self.promote()
                self.assertEqual(self.old, self.s3.data['sync_manifest.json'])

    def test_corrupt_existing_key_is_never_repaired_in_place(self):
        key = 'objects/' + self.files['sig.exe']['sha256']
        self.s3.data[key] = b'bad'
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual(b'bad', self.s3.data[key])
        self.assertNotIn(sync.candidate_key(self.digest), self.s3.data)

    def test_local_change_between_snapshot_and_upload(self):
        (self.package / 'sig.exe').write_bytes(b'outro')
        with self.assertRaises(ValueError):
            self.stage()
        self.assertNotIn('objects/' + self.files['sig.exe']['sha256'], self.s3.data)
        self.assertNotIn(sync.candidate_key(self.digest), self.s3.data)

    def test_wrong_receipt_version_digest_or_package_fails_closed(self):
        self.stage()
        for change in [dict(from_version='20261030_001'), dict(version=self.previous),
                       dict(candidate='0'*64), dict(passed=False), dict(passed=1)]:
            with self.subTest(change=change), patch.dict(self.receipt, change), self.assertRaises(ValueError):
                self.promote()
        self.files.pop('sig.exe')
        with self.assertRaises(ValueError):
            self.promote()
        self.assertEqual(self.old, self.s3.data['sync_manifest.json'])

    def test_invalid_signature_unsafe_path_mutable_url_and_wrong_digest(self):
        for field, value in [('github_url',sync.BASE+'/sig.exe'), ('path','_internal/../secret'),
                             ('path','_internal/a:b'), ('path','_internal/a\\b'), ('path','unknown/file')]:
            d = json.loads(self.body)
            if field == 'path':
                d['files'].append(dict(d['files'][0], path=value))
            else:
                d['files'][0][field] = value
            sync.sign_manifest(d)
            raw = json.dumps(d).encode()
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                sync.validate_candidate(raw, hashlib.sha256(raw).hexdigest())
        with self.assertRaises(ValueError):
            sync.validate_candidate(self.body, 'f'*64)
        broken = self.body.replace(b'20261231',b'20261230')
        with self.assertRaises((ValueError, sync.common.SyncError)):
            sync.validate_candidate(broken, hashlib.sha256(broken).hexdigest())
        for invalid in ('../sync_manifest', 'A'*64, 'a'*63):
            with self.assertRaises(ValueError):
                sync.candidate_key(invalid)

    def test_same_version_or_downgrade_is_blocked_even_with_receipt(self):
        self.stage()
        for current in (self.version, '20270101_001'):
            self.s3.data['sync_manifest.json'] = sync.make_candidate(self.files, current, 1700000000)
            self.receipt['from_version'] = current
            with self.assertRaises(ValueError):
                self.promote()
        self.assertNotIn('sync_manifest.json', self.s3.writes)

    def test_legacy_invocation_cannot_publish(self):
        with patch.object(sys,'argv',['sync_r2.py','--package',str(self.package),'--version',self.version]), \
                patch('sys.stderr',io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            sync.main()
        self.assertNotEqual(0,exit_info.exception.code)

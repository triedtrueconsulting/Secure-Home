import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from secure_home import signed
from secure_home.signed import UpdateError

DETAILS = {"product": "laptop", "version": "2026-12-25", "build": 7}


def make_key(folder, name):
    key = Ed25519PrivateKey.generate()
    private, public = folder / f"{name}.pem", folder / f"{name}-public.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return private, public


class SignedTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.release = self.base / "release"
        self.release.mkdir()
        (self.release / "app.bin").write_bytes(b"new version" * 200_000)
        self.private, self.public = make_key(self.base, "own")
        patch = mock.patch.object(signed, "KEY", self.public)
        patch.start()
        self.addCleanup(patch.stop)

    def sign(self, private=None, public=None, **changes):
        with mock.patch.object(signed, "KEY", public or self.public):
            signed.sign(private or self.private, self.release, DETAILS | changes)

    def read(self, product="laptop"):
        return signed.read_manifest(self.release, product)

    def test_accepts_a_genuine_version(self):
        self.sign()
        manifest = self.read()
        self.assertEqual(manifest["build"], 7)
        self.assertEqual(list(manifest["files"]), ["app.bin"])
        target = self.base / "copy"
        signed.copy_checked(
            self.release / "app.bin", target, manifest["files"]["app.bin"]
        )
        self.assertEqual(target.read_bytes(), (self.release / "app.bin").read_bytes())

    def test_refuses_another_key(self):
        self.sign(*make_key(self.base, "other"))
        with self.assertRaisesRegex(UpdateError, "not a genuine"):
            self.read()

    def test_building_with_the_wrong_key_fails(self):
        private, _ = make_key(self.base, "other")
        with self.assertRaisesRegex(UpdateError, "not a genuine"):
            self.sign(private)

    def test_refuses_a_changed_list(self):
        self.sign()
        path = self.release / signed.MANIFEST
        path.write_text(json.dumps(json.loads(path.read_text()) | {"build": 99}))
        with self.assertRaisesRegex(UpdateError, "not a genuine"):
            self.read()

    def test_refuses_a_missing_signature(self):
        self.sign()
        (self.release / signed.SIGNATURE).unlink()
        with self.assertRaises(UpdateError):
            self.read()

    def test_refuses_a_version_for_another_computer(self):
        self.sign()
        with self.assertRaisesRegex(UpdateError, "different kind"):
            self.read("windows")

    def test_refuses_changed_short_and_long_files(self):
        self.sign()
        wanted = self.read()["files"]["app.bin"]
        source, target = self.release / "app.bin", self.base / "copy"
        original = source.read_bytes()
        for changed in (b"X" + original[1:], original[:-1], original + b"more"):
            source.write_bytes(changed)
            with self.assertRaisesRegex(UpdateError, "damaged"):
                signed.copy_checked(source, target, wanted)
            self.assertFalse(target.exists())

    def test_refuses_the_same_and_an_older_version(self):
        signed.check_newer({"build": 8}, 7)
        for build, reason in ((7, "already installed"), (6, "older")):
            with self.assertRaisesRegex(UpdateError, reason):
                signed.check_newer({"build": build}, 7)


if __name__ == "__main__":
    unittest.main()

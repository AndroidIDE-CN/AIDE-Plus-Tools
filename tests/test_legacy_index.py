"""Schema 1 compatibility contract for the released AIDE+ component readers."""

import json
import unittest
import zipfile

from packager import index
from packager.tool import repository, version_key

from . import fixtures
from .fixtures import own_release
from .test_build import BuildCase


class LegacyIndexTest(BuildCase):
    def setUp(self):
        super().setUp()
        self.tool = fixtures.tool()
        self.metadata = {}

    def release(self, version, tag, revision):
        base = f"https://github.com/{repository()}/releases/download/{tag}/"
        archive = f"{tag}-android-arm64.zip"
        described = {
            "schema": 1,
            "id": self.tool.id,
            "name": self.tool.name,
            "summary": self.tool.summary,
            "version": version,
            "revision": revision,
            "tag": tag,
            "channel": "stable",
            "abi": "arm64-v8a",
            "minApi": 26,
            "entry": "program",
            "libraries": "lib",
            "launch": "cwd:.",
            "requiresGlibc": "2.34",
            "upstream": {},
            "runtime": [],
            "license": "MIT",
            "licenses": [],
            "payload": {"files": 1, "bytes": 1},
            "asset": archive,
            "sha256": "c" * 64,
            "size": 10,
            "expandedSize": 20,
        }
        descriptor_url = base + tag + ".json"
        self.metadata[descriptor_url] = json.dumps(described).encode()
        published = own_release(tag)
        published["assets"] = [
            {"name": archive, "size": 10, "digest": "sha256:" + "c" * 64,
             "browser_download_url": base + archive},
            {"name": tag + ".json", "size": 1, "browser_download_url": descriptor_url},
        ]
        return published

    @staticmethod
    def old_client_version(entry):
        """The released clients ignore tag and require a positive revision."""
        revision = entry["revision"]
        if not isinstance(revision, int) or revision < 1:
            raise ValueError("old clients require revision >= 1")
        return entry["version"], revision

    def test_old_clients_read_install_and_order_official_tag_with_positive_revision(self):
        releases = [
            self.release("1.2.0", "demo-1.2.0-1", 1),
            self.release("1.2.0", "demo-1.2.0-2", 2),
            self.release("1.2.0", "demo-1.2.0", 3),
        ]
        archive, metadata = self.build(revision=3)
        asset, description = releases[-1]["assets"]
        self.metadata[description["browser_download_url"]] = metadata.read_bytes()
        asset.update(size=archive.stat().st_size, digest="sha256:" + fixtures.sha256(archive.read_bytes()))
        parsed = json.loads(index.build([self.tool], releases, self.metadata.__getitem__))
        self.assertEqual(1, parsed["schema"])
        entries = parsed["components"][0]["releases"]

        old_versions = [self.old_client_version(entry) for entry in entries]
        self.assertEqual([("1.2.0", 3), ("1.2.0", 2), ("1.2.0", 1)], old_versions)
        newest = max(old_versions, key=lambda item: (version_key(item[0]), item[1]))
        self.assertEqual(("1.2.0", 3), newest)

        official = next(entry for entry in entries if entry["tag"] == "demo-1.2.0")
        self.assertEqual(f"https://github.com/{repository()}/releases/download/"
                         "demo-1.2.0/demo-1.2.0-android-arm64.zip", official["url"])
        # ComponentInstaller in the released clients compares these fields before commit.
        with zipfile.ZipFile(archive) as package:
            package_descriptor = json.loads(package.read("demo/aide-component.json"))
        self.assertEqual(official["id"], package_descriptor["id"])
        self.assertEqual(self.old_client_version(official), self.old_client_version(package_descriptor))
        self.assertEqual(official["sha256"], fixtures.sha256(archive.read_bytes()))
        self.assertEqual("1.2.0-3", f"{package_descriptor['version']}-{package_descriptor['revision']}")


if __name__ == "__main__":
    unittest.main()

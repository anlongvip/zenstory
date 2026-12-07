import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock


SPEC = importlib.util.spec_from_file_location("selfhost_release", Path(__file__).with_name("selfhost-release.py"))
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
SOURCE = "a" * 40


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        project = root / "zenstory-main"
        project.mkdir()
        config = root / "config.json"
        config.write_text(json.dumps({"project_dir": str(project), "registry": "example.d.1ms.run",
                                      "image_prefix": "anlongvip/zenstory",
                                      "server_volumes": ["zenstory_uploads:/app/uploads"],
                                      "api_origin": "https://api.example.test", "web_origin": "https://example.test"}))
        self.release = MODULE.Release(config, SOURCE)
        self.release.stage = Mock(wraps=self.release.stage)

    def prepared(self):
        self.release.overlay.write_text("prepared configuration")
        self.release.state = {
            "request": {"schema": "new", "images": {"server": "new-server", "web": "new-web"}},
            "baseline_schema": "old",
            "overlay_sha256": MODULE.hashlib.sha256(self.release.overlay.read_bytes()).hexdigest(),
        }
        self.release.containers = Mock(return_value=[{"Config": {"Image": "old-server"}},
                                                      {"Config": {"Image": "old-web"}}])
        self.release.database_version = Mock(return_value="old")
        self.release.verify = Mock()
        self.release.run = Mock(return_value="archive TOC")

    def test_migration_failure_never_switches_application(self):
        self.prepared()
        self.release.compose = Mock(side_effect=MODULE.ReleaseError("migration failed"))
        with self.assertRaisesRegex(MODULE.ReleaseError, "migration failed"):
            self.release.apply()
        self.assertEqual(self.release.compose.call_count, 1)
        self.assertEqual(self.release.compose.call_args.args[0], "run")
        self.release.verify.assert_not_called()
        self.assertEqual(self.release.state["stage"], "migrating")

    def test_completed_migration_is_skipped_when_resuming(self):
        self.prepared()
        self.release.database_version.return_value = "new"
        self.release.compose = Mock()
        self.release.apply()
        self.assertEqual(self.release.compose.call_count, 1)
        self.assertEqual(self.release.compose.call_args.args[0], "up")
        self.assertIn("--no-deps", self.release.compose.call_args.args)
        self.assertIn("--timeout", self.release.compose.call_args.args)
        self.release.verify.assert_called_once()

    def test_already_running_images_only_verify(self):
        self.prepared()
        self.release.containers.return_value = [{"Config": {"Image": "new-server"}},
                                                {"Config": {"Image": "new-web"}}]
        self.release.compose = Mock()
        self.release.apply()
        self.release.compose.assert_not_called()
        self.release.run.assert_not_called()
        self.release.verify.assert_called_once()

    def test_changed_overlay_blocks_backup_and_migration(self):
        self.prepared()
        self.release.overlay.write_text("accidentally changed")
        with self.assertRaisesRegex(MODULE.ReleaseError, "overlay has changed"):
            self.release.apply()
        self.release.run.assert_not_called()

    def test_schema_drift_blocks_database_writes(self):
        self.prepared()
        self.release.database_version.return_value = "another_release"
        self.release.compose = Mock()
        with self.assertRaisesRegex(MODULE.ReleaseError, "database moved"):
            self.release.apply()
        self.release.run.assert_not_called()
        self.release.compose.assert_not_called()

    def test_prepare_rejects_direct_registry_before_docker_operations(self):
        self.release.config["registry"] = "ghcr.io"
        self.release.containers = Mock()
        with self.assertRaisesRegex(MODULE.ReleaseError, "1ms"):
            self.release.prepare("20261201_000000")
        self.release.containers.assert_not_called()

    def test_prepare_can_resume_after_a_preflight_failure(self):
        self.release.state = {"stage": "failed", "error": "previous connection failure"}
        self.release.containers = Mock(side_effect=MODULE.ReleaseError("reached container preflight"))
        with self.assertRaisesRegex(MODULE.ReleaseError, "reached container preflight"):
            self.release.prepare("20261201_000000")
        self.assertEqual(self.release.state["stage"], "preparing")
        self.assertEqual(self.release.state["request"]["schema"], "20261201_000000")
        self.assertEqual(self.release.state["request"]["tags"]["server"],
                         "example.d.1ms.run/anlongvip/zenstory-server:zhimo-aaaaaaaaaaaa")

    def test_prepare_pulls_images_by_source_tag_and_pins_resolved_digests(self):
        self.release.containers = Mock(return_value=[{
            "Config": {"Labels": {}},
            "Mounts": [{"Type": "volume", "Name": "zenstory_uploads", "Source": "uploads",
                        "Destination": "/app/uploads"}],
        }])
        self.release.compose = Mock(return_value=json.dumps({"services": {
            "server": {"image": "example.d.1ms.run/anlongvip/zenstory-server@sha256:" + "b" * 64},
            "web": {"image": "example.d.1ms.run/anlongvip/zenstory-web@sha256:" + "c" * 64},
            "migrate": {"image": "example.d.1ms.run/anlongvip/zenstory-server@sha256:" + "b" * 64},
        }}))
        self.release.database_version = Mock(return_value="old")
        pulled = []

        def run(arguments, **_kwargs):
            if arguments[:2] == ["docker", "pull"]:
                pulled.append(arguments[2])
                return ""
            if arguments[:3] == ["docker", "image", "inspect"]:
                image = arguments[3]
                if "@" in image:
                    repository_digest = image
                else:
                    repository = image.rsplit(":", 1)[0]
                    digest = "b" * 64 if "zenstory-server" in repository else "c" * 64
                    repository_digest = f"{repository}@sha256:{digest}"
                return json.dumps([{"Config": {"Labels": {
                    "org.opencontainers.image.revision": SOURCE}}, "RepoDigests": [repository_digest]}])
            return ""

        self.release.run = Mock(side_effect=run)
        self.release.prepare("old")

        self.assertEqual(pulled, [
            "example.d.1ms.run/anlongvip/zenstory-server:zhimo-aaaaaaaaaaaa",
            "example.d.1ms.run/anlongvip/zenstory-web:zhimo-aaaaaaaaaaaa",
        ])
        self.assertEqual(self.release.state["request"]["images"], {
            "server": "example.d.1ms.run/anlongvip/zenstory-server@sha256:" + "b" * 64,
            "web": "example.d.1ms.run/anlongvip/zenstory-web@sha256:" + "c" * 64,
        })
        self.assertEqual(self.release.state["stage"], "prepared")

    def test_failed_image_identity_prevents_prepared_receipt(self):
        self.release.containers = Mock(return_value=[{"Config": {"Labels": {}}, "Mounts": []}])
        images = {service: f"example.d.1ms.run/anlongvip/zenstory-{service}@sha256:{letter * 64}"
                  for service, letter in (("server", "b"), ("web", "c"))}
        self.release.compose = Mock(return_value=json.dumps({"services": {
            service: {"image": image} for service, image in {**images, "migrate": images["server"]}.items()}}))
        self.release.run = Mock(return_value=json.dumps([{"Config": {"Labels": {
            "org.opencontainers.image.revision": "wrong"}}, "RepoDigests": list(images.values())}]))
        with self.assertRaisesRegex(MODULE.ReleaseError, "source revision"):
            self.release.prepare("20261201_000000")
        self.release.stage.assert_called_once()
        self.assertEqual(self.release.state["stage"], "preparing")
        self.assertFalse(self.release.overlay.exists())


if __name__ == "__main__":
    unittest.main()

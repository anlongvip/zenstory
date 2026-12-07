#!/usr/bin/env python3
"""Explicit releases for the existing ZhiMo Story Docker Compose installation."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone
from urllib.request import urlopen


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


class Release:
    def __init__(self, config_path, source):
        require(re.fullmatch(r"[0-9a-f]{40}", source), "source must be a full commit SHA")
        self.config = json.loads(Path(config_path).read_text())
        self.source = source
        self.project = Path(self.config["project_dir"])
        self.deploy = self.project.parent / "deploy"
        self.directory = self.deploy / "releases" / source
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log = self.directory / "release.log"
        self.state_path = self.directory / "receipt.json"
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        self.overlay = self.directory / "compose.yml"

    def stage(self, name, **values):
        self.state.update(values, stage=name, source=self.source,
                          updated_at=datetime.now(timezone.utc).isoformat())
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, indent=2) + "\n")
        temporary.replace(self.state_path)
        print(f"[{name}] {self.directory}", flush=True)

    def run(self, arguments, *, private=False, input_file=None, output_file=None):
        with self.log.open("a") as log:
            log.write(f"\n$ {json.dumps(arguments)}\n")
            log.flush()
            result = subprocess.run(arguments, cwd=self.project, stdin=input_file,
                                    stdout=output_file or subprocess.PIPE, stderr=log)
            if not private and result.stdout:
                log.write(result.stdout.decode(errors="replace"))
        require(result.returncode == 0, f"command failed; inspect {self.log}")
        return (result.stdout or b"").decode()

    def compose(self, *arguments, private=False):
        command = ["docker", "compose", "--progress", "plain", "--env-file",
                   "apps/server/.env.docker", "--env-file", "apps/web/.env.docker",
                   "-p", "zenstory", "-f", "docker-compose.full.yml",
                   "-f", str(self.deploy / "compose.mirror.yml"),
                   "-f", str(self.deploy / "compose.zenstory-prod.override.yml"),
                   "-f", str(self.overlay)]
        return self.run(command + list(arguments), private=private)

    def database_version(self):
        return self.run([
            "docker", "exec", "zenstory-postgres", "sh", "-c",
            'exec psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
            '-v ON_ERROR_STOP=1 -Atc "select version_num from alembic_version"',
        ]).strip()

    def containers(self):
        return json.loads(self.run(["docker", "inspect", "zenstory-server", "zenstory-web",
                                    "zenstory-postgres", "zenstory-redis"], private=True))

    def prepare(self, schema):
        require(re.fullmatch(r"[A-Za-z0-9_]+", schema), "invalid reviewed schema revision")
        registry = self.config["registry"]
        require(re.fullmatch(r"[a-z0-9]+\.d\.1ms\.run", registry),
                "configure the dedicated 1ms registry; direct GHCR fallback is disabled")
        prefix = self.config["image_prefix"]
        require(re.fullmatch(r"[a-z0-9/-]+", prefix), "invalid image prefix")
        release_tag = f"zhimo-{self.source[:12]}"
        tags = {name: f"{registry}/{prefix}-{name}:{release_tag}" for name in ("server", "web")}
        request = dict(tags=tags, schema=schema)
        prior_request = self.state.get("request")
        require(not prior_request or all(prior_request.get(key) == value
                                         for key, value in request.items()),
                "this commit already has a different release request")
        if prior_request and prior_request.get("images"):
            request["images"] = prior_request["images"]
        self.stage("preparing", request=request)
        previous = self.containers()

        # Pull only via the immutable source-derived tag. The resulting image is
        # still pinned by its verified RepoDigest in the production Compose file.
        images = {}
        for service, tag in tags.items():
            self.run(["docker", "pull", tag])
            metadata = json.loads(self.run(["docker", "image", "inspect", tag], private=True))[0]
            revision = metadata["Config"]["Labels"].get("org.opencontainers.image.revision")
            require(revision == self.source,
                    f"{service} image source revision does not match the release")
            repository = tag.rsplit(":", 1)[0]
            digests = {entry[len(repository) + 1:] for entry in metadata["RepoDigests"]
                       if entry.startswith(repository + "@")}
            digest = next(iter(digests), "")
            require(len(digests) == 1 and re.fullmatch(r"sha256:[0-9a-f]{64}", digest),
                    f"{service} image has no unique RepoDigest from the 1ms registry")
            images[service] = f"{repository}@{digest}"
        if prior_request and prior_request.get("images"):
            require(prior_request["images"] == images,
                    "the source tag resolves to different image digests than the failed release")
        request["images"] = images
        self.stage("images_resolved", request=request)

        content = (
            f"services:\n  migrate:\n    image: {json.dumps(images['server'])}\n"
            f"    build: !reset null\n    command: {json.dumps(['alembic', '-c', '/app/alembic.ini', 'upgrade', schema])}\n"
            "    stop_grace_period: 300s\n  server:\n"
            f"    image: {json.dumps(images['server'])}\n    build: !reset null\n"
            f"    volumes: !override {json.dumps(self.config['server_volumes'])}\n"
            "    stop_grace_period: 300s\n  web:\n"
            f"    image: {json.dumps(images['web'])}\n    build: !reset null\n"
        )
        if self.overlay.exists():
            require(self.overlay.read_text() == content, "release overlay has changed")
        else:
            self.overlay.write_text(content)
        effective = json.loads(self.compose("config", "--format", "json", private=True))
        for service, image in {**images, "migrate": images["server"]}.items():
            require(effective["services"][service]["image"] == image,
                    "a Compose layer overrides the pinned 1ms image")
        for image in images.values():
            metadata = json.loads(self.run(["docker", "image", "inspect", image], private=True))[0]
            require(metadata["Config"]["Labels"].get("org.opencontainers.image.revision") == self.source,
                    "image source revision does not match the release")
            require(image in metadata["RepoDigests"], "image digest does not match the release")
        self.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "alembic",
                  images["server"], "-c", "/app/alembic.ini", "show", schema])
        baseline = self.state.get("baseline_schema") or self.database_version()
        require(baseline, "production schema is missing")
        previous_files = self.state.get("previous_compose_files") or previous[0]["Config"]["Labels"].get(
            "com.docker.compose.project.config_files", "")
        previous_mounts = self.state.get("previous_upload_mounts") or [
            {key: mount.get(key) for key in ("Type", "Name", "Source", "Destination")}
            for mount in previous[0]["Mounts"] if mount["Destination"] == "/app/uploads"]
        require(previous_mounts, "existing upload mount is missing")
        self.stage("prepared", request=request, baseline_schema=baseline,
                   previous_compose_files=previous_files, previous_upload_mounts=previous_mounts,
                   overlay_sha256=hashlib.sha256(content.encode()).hexdigest())

    def verify(self):
        request = self.state["request"]
        containers = self.containers()
        for container in containers:
            require(container["State"].get("Health", {}).get("Status") == "healthy",
                    f"{container['Name']} is not healthy")
        for container, service in zip(containers[:2], ("server", "web")):
            require(container["Config"]["Image"] == request["images"][service],
                    f"{service} is running another image")
            require(container["Config"]["Labels"].get("org.opencontainers.image.revision") == self.source,
                    f"{service} is running another source revision")
        uploads = [{key: mount.get(key) for key in ("Type", "Name", "Source", "Destination")}
                   for mount in containers[0]["Mounts"] if mount["Destination"] == "/app/uploads"]
        require(uploads == self.state["previous_upload_mounts"], "upload mount changed")
        require(containers[0]["Config"].get("StopTimeout", 0) >= 300, "server drain is below 300s")
        require(self.database_version() == request["schema"], "production schema does not match")
        with urlopen(self.config["api_origin"].rstrip("/") + "/health/ready", timeout=25) as response:
            readiness = json.load(response)
        require(readiness.get("status") == "ready", "public API is not ready")
        for service in ("database", "redis"):
            require(readiness.get("checks", {}).get(service, {}).get("status") == "ok",
                    f"public API {service} check failed")
        with urlopen(self.config["web_origin"], timeout=25) as response:
            require(response.status == 200, "public web is not HTTP 200")
        self.stage("verified", readiness=readiness, uploads=uploads)

    def apply(self):
        require(self.state.get("request"), "run prepare first")
        require(hashlib.sha256(self.overlay.read_bytes()).hexdigest() == self.state["overlay_sha256"],
                "prepared release overlay has changed")
        request = self.state["request"]
        current = self.containers()[:2]
        if all(container["Config"]["Image"] == request["images"][service]
               for container, service in zip(current, ("server", "web"))):
            self.verify()
            return
        schema = self.database_version()
        require(schema in (self.state["baseline_schema"], request["schema"]),
                "database moved since prepare; review the release again")
        backup = self.directory / "before.dump"
        if not backup.exists():
            temporary = backup.with_suffix(".partial")
            with temporary.open("wb") as output:
                self.run(["docker", "exec", "zenstory-postgres", "sh", "-c",
                          'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -Z9'],
                         output_file=output)
            temporary.replace(backup)
        with backup.open("rb") as input_file:
            self.run(["docker", "exec", "-i", "zenstory-postgres", "pg_restore", "--list"],
                     input_file=input_file)
        digest = hashlib.sha256()
        with backup.open("rb") as input_file:
            for block in iter(lambda: input_file.read(1024 * 1024), b""):
                digest.update(block)
        self.stage("backed_up", backup=str(backup), backup_sha256=digest.hexdigest())
        if schema != request["schema"]:
            self.stage("migrating")
            self.compose("run", "--rm", "--no-deps", "--pull", "never", "migrate")
            require(self.database_version() == request["schema"], "migration revision was not applied")
        self.stage("migrated")
        self.stage("switching")
        self.compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", "--timeout", "300",
                     "--wait", "--wait-timeout", "360", "server", "web")
        self.verify()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).with_suffix(".json")))
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="pull and validate; does not migrate or restart")
    prepare.add_argument("source")
    prepare.add_argument("schema", help="exact migration revision reviewed for this release")
    for name in ("apply", "verify"):
        commands.add_parser(name).add_argument("source")
    arguments = parser.parse_args()
    os.umask(0o077)
    import fcntl
    release = Release(arguments.config, arguments.source)
    with (release.deploy / ".selfhost-release.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReleaseError("another release is running; inspect its receipt") from None
        try:
            if arguments.command == "prepare":
                release.prepare(arguments.schema)
            elif arguments.command == "apply":
                release.apply()
            else:
                require(release.state.get("request"), "run prepare first")
                release.verify()
        except Exception as error:
            release.stage("failed", failed_stage=release.state.get("stage"), error=str(error))
            raise


if __name__ == "__main__":
    try:
        main()
    except (ReleaseError, OSError, ValueError, KeyError) as error:
        print(f"FAILED: {error}", file=sys.stderr)
        sys.exit(1)

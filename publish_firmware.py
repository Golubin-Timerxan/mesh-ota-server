#!/usr/bin/env python3
"""Подготовить релиз Fleet OTA для GitHub Pages."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parent
BASE_URL = "https://golubin-timerxan.github.io/mesh-ota-server"
MANIFEST_PATH = ROOT / "v1/ota/manifest"
DEFAULT_BIN = ROOT.parent / "artifacts/mayak.bin"
OTA_SLOT_SIZE = 0x300000


def app_version(image: bytes) -> str:
    # Заголовок образа (24 байта), заголовок первого сегмента (8 байт), esp_app_desc_t.
    if (len(image) < 112 or len(image) > OTA_SLOT_SIZE or image[0] != 0xE9
            or struct.unpack_from("<H", image, 12)[0] != 9
            or struct.unpack_from("<I", image, 32)[0] != 0xABCD5432):
        raise ValueError("ожидается app-образ ESP32-S3 размером до 3 МиБ")
    version = image[48:80].split(b"\0", 1)[0].decode("ascii")
    project = image[80:112].split(b"\0", 1)[0]
    if project != b"mayak_stage1_light":
        raise ValueError("образ собран для другого проекта")
    version_key(version)
    return version


def version_key(version: str) -> tuple[int, int, int]:
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,2})\.(?:0|[1-9][0-9]{0,2})\.0", version):
        raise ValueError("в образе требуется версия МАЯК X.Y.0. Пересоберите прошивку")
    major, minor, patch = map(int, version.split("."))
    if max(major, minor) > 255:
        raise ValueError("компоненты версии GET_INFO должны помещаться в один байт")
    return major, minor, patch


def write_file(path: Path, content: bytes, *, immutable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temporary_path = Path(temp.name)
        try:
            temp.write(content)
            temp.close()
            temporary_path.chmod(0o644)
            if immutable:
                try:
                    os.link(temporary_path, path)
                except FileExistsError:
                    if path.read_bytes() != content:
                        raise ValueError(f"в каталоге {path.parent.name} уже есть другой бинарный файл")
            else:
                temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def prepare(source: Path, *, inactive: bool) -> tuple[str, str, list[str]]:
    image = source.read_bytes()
    version = app_version(image)
    digest = hashlib.sha256(image).hexdigest()
    binary = ROOT / "firmware" / version / "mayak.bin"
    checksum = binary.with_suffix(".bin.sha256")
    release_manifest = binary.parent / "manifest.json"

    if not inactive and MANIFEST_PATH.exists():
        current = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        if current.get("url") and current.get("sha256"):
            release_version = version_key(version)
            current_version = version_key(current["version"])
            is_replacement = release_version == current_version and digest != current["sha256"]
            if release_version < current_version or is_replacement:
                raise ValueError("для нового образа нужна версия выше текущей")

    manifest = {
        "schema": 1,
        "channel": "stable",
        "version": version,
        "url": f"{BASE_URL}/{binary.relative_to(ROOT).as_posix()}",
        "sha256": digest,
        "sig": "",
        "min_hw": "heltec_v4",
        "force": False,
        "force_id": 0,
        "rollout": {"percent": 100},
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    write_file(binary, image, immutable=True)
    write_file(checksum, f"{digest}  {binary.name}\n".encode("ascii"))
    write_file(release_manifest, manifest_bytes)
    paths = [binary, checksum, release_manifest]
    if not inactive:
        write_file(MANIFEST_PATH, manifest_bytes)
        paths.append(MANIFEST_PATH)
    return version, digest, [path.relative_to(ROOT).as_posix() for path in paths]


def git(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], **kwargs)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=DEFAULT_BIN, help="путь к app-образу МАЯК")
    parser.add_argument("--inactive", action="store_true", help="сохранить релиз без изменения активного манифеста")
    parser.add_argument("--push", action="store_true", help="создать коммит релиза и отправить main в origin")
    args = parser.parse_args()

    try:
        if args.push:
            top = git("rev-parse", "--show-toplevel", check=True, capture_output=True, text=True)
            branch = git("branch", "--show-current", check=True, capture_output=True, text=True)
            if Path(top.stdout.strip()).resolve() != ROOT or branch.stdout.strip() != "main":
                raise ValueError("для --push откройте ветку main в репозитории OTA-сервера")
        version, digest, paths = prepare(args.bin, inactive=args.inactive)
        print(f"МАЯК {version} · SHA-256 {digest}", flush=True)
        for path in paths:
            print(path, flush=True)
        if args.push:
            git("add", "--", *paths, check=True)
            diff = git("diff", "--quiet", "HEAD", "--", *paths)
            if diff.returncode == 1:
                git("commit", "--only", "-m", f"Publish MAYAK {version}", "--", *paths, check=True)
            else:
                diff.check_returncode()
            git("push", "origin", "main", check=True)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Ошибка: {error}\n")


if __name__ == "__main__":
    main()

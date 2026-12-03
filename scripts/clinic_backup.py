import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from time import sleep
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = "/var/lib/clinic/files"
ARCHIVE_PATTERN = re.compile(r"clinic-\d{8}T\d{6}Z")
STATS_SQL = """
SELECT json_build_object(
    'revision', (SELECT version_num FROM alembic_version),
    'patients', (SELECT count(*) FROM patients),
    'encounters', (SELECT count(*) FROM encounters),
    'attachments', (SELECT coalesce(json_agg(json_build_array(storage_key, size_bytes, checksum)), '[]'::json)
                    FROM result_attachments)
)::text
"""


def compose(args, *command, **kwargs):
    environment = os.environ.copy()
    if args.mode == "restore":
        environment.update(CLINIC_DB_PORT=str(args.db_port), CLINIC_WEB_PORT=str(args.web_port))
    return subprocess.run(
        ["docker", "compose", "-p", args.project, *command], cwd=ROOT, env=environment, check=True, **kwargs,
    )


def postgres(args, program, *arguments, **kwargs):
    return compose(
        args, "exec", "-T", "db", "sh", "-ec", 'exec "$0" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"',
        program, *arguments, **kwargs,
    )


def database_stats(args):
    return json.loads(postgres(args, "psql", "-AtX", "-v", "ON_ERROR_STOP=1", "-c", STATS_SQL, capture_output=True).stdout)


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_attachments(archive, expected):
    actual = {}
    with tarfile.open(archive, "r:gz") as files:
        for entry in files:
            name = PurePosixPath(entry.name)
            if name == PurePosixPath(".") and entry.isdir():
                continue
            if len(name.parts) != 1 or not re.fullmatch(r"[0-9a-f]{32}", name.name) or not entry.isfile():
                raise ValueError("Kho tệp chứa đường dẫn hoặc loại tệp không hợp lệ.")
            if name.name in actual:
                raise ValueError("Hai tệp trong bản sao lưu có cùng mã lưu trữ.")
            with files.extractfile(entry) as stream:
                actual[name.name] = (entry.size, hashlib.file_digest(stream, "sha256").hexdigest())
    if any(actual.get(key) != (size, checksum) for key, size, checksum in expected):
        raise ValueError("Tệp đính kèm và metadata PostgreSQL không khớp checksum hoặc kích thước.")


def backup(args):
    backup_root = args.directory.resolve()
    backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = ROOT / ".local" / "backup-locks" / args.project
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.mkdir(exist_ok=False)
    try:
        with TemporaryDirectory(prefix=".partial-", dir=backup_root) as temporary:
            staging = Path(temporary) / "snapshot"
            staging.mkdir()
            started = datetime.now(timezone.utc)
            destination = backup_root / started.strftime("clinic-%Y%m%dT%H%M%SZ")
            database = staging / "database.dump"
            uploads = staging / "uploads.tar.gz"
            running = compose(args, "ps", "-q", "--status", "running", "api", capture_output=True).stdout.strip()
            try:
                if running:
                    compose(args, "stop", "api")
                with database.open("wb") as stream:
                    postgres(args, "pg_dump", "-Fc", stdout=stream)
                stats = database_stats(args)
                with uploads.open("wb") as stream:
                    compose(args, "run", "--rm", "--no-deps", "-T", "--entrypoint", "tar", "api",
                            "--exclude=.pending-*", "-czf", "-", "-C", FILES, ".", stdout=stream)
            finally:
                if running:
                    compose(args, "start", "api")
            validate_attachments(uploads, stats.pop("attachments"))
            manifest = {
                "format": 1, "project": args.project, "created_at": started.isoformat(),
                **stats, "sha256": {path.name: file_hash(path) for path in (database, uploads)},
            }
            (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            staging.rename(destination)
            print(f"Đã sao lưu {manifest['encounters']} lượt khám vào {destination}")
    finally:
        lock.rmdir()


def check_snapshot(directory, manifest):
    if manifest.get("format") != 1 or not manifest.get("revision"):
        raise ValueError("Manifest không đúng định dạng sao lưu CNPM.")
    if any(file_hash(directory / name) != manifest.get("sha256", {}).get(name) for name in ("database.dump", "uploads.tar.gz")):
        raise ValueError("Bản sao lưu không khớp checksum trong manifest.")


def restore(args):
    started = datetime.now(timezone.utc)
    directory = args.directory.resolve(strict=True)
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    check_snapshot(directory, manifest)
    validate_attachments(directory / "uploads.tar.gz", [])
    containers = compose(args, "ps", "-a", "-q", capture_output=True).stdout.strip()
    volumes = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={args.project}"],
        capture_output=True, check=True,
    ).stdout.strip()
    if args.project == manifest.get("project") or containers or volumes:
        raise ValueError("Chọn tên project Docker Compose mới để khôi phục.")
    compose(args, "up", "-d", "db", "--wait")
    with (directory / "database.dump").open("rb") as stream:
        postgres(args, "pg_restore", "--no-owner", "--no-acl", "--single-transaction", "--exit-on-error", stdin=stream)
    stats = database_stats(args)
    if any(stats[name] != manifest[name] for name in ("revision", "patients", "encounters")):
        raise ValueError("Revision hoặc số hồ sơ sau khôi phục không khớp manifest.")
    validate_attachments(directory / "uploads.tar.gz", stats["attachments"])
    compose(args, "build", "api")
    with (directory / "uploads.tar.gz").open("rb") as stream:
        compose(args, "run", "--rm", "--no-deps", "-T", "--entrypoint", "tar", "api",
                "--no-same-owner", "--no-same-permissions", "-xzf", "-", "-C", FILES, stdin=stream)
    with TemporaryDirectory(prefix="cnpm-restore-check-") as temporary:
        restored_files = Path(temporary) / "restored.tar.gz"
        with restored_files.open("wb") as stream:
            compose(args, "run", "--rm", "--no-deps", "-T", "--entrypoint", "tar", "api",
                    "-czf", "-", "-C", FILES, ".", stdout=stream)
        validate_attachments(restored_files, stats["attachments"])
    postgres(args, "psql", "-v", "ON_ERROR_STOP=1", "-c", "UPDATE sessions SET revoked_at = now() WHERE revoked_at IS NULL")
    compose(args, "up", "--build", "-d", "--wait")
    compose(args, "exec", "-T", "api", "python", "-m", "app.integrity")
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    print(f"Đã khôi phục {stats['encounters']} lượt và kiểm tra {len(stats['attachments'])} tệp "
          f"trong project {args.project} sau {elapsed:.1f} giây")


def prune_backups(args):
    directory = args.directory.resolve()
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    days = set()
    weeks = set()
    for path in sorted(directory.iterdir(), reverse=True):
        if not ARCHIVE_PATTERN.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
            continue
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("project") != args.project:
            continue
        day = datetime.fromisoformat(manifest["created_at"]).astimezone(zone).date()
        year, week, _ = day.isocalendar()
        if day not in days and len(days) < 7:
            days.add(day)
        elif day not in days and (year, week) not in weeks and len(weeks) < 4:
            weeks.add((year, week))
        elif path.resolve().parent == directory:
            shutil.rmtree(path)


def daily(args):
    backup(args)
    prune_backups(args)
    compose(args, "run", "--rm", "--no-deps", "--entrypoint", "python", "api", "-m", "app.attachment_maintenance")


def check_rpo(args):
    directory = args.directory.resolve(strict=True)
    for path in sorted(directory.iterdir(), reverse=True):
        if not ARCHIVE_PATTERN.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
            continue
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("project") != args.project:
            continue
        check_snapshot(path, manifest)
        created_at = datetime.fromisoformat(manifest["created_at"])
        current = datetime.now(timezone.utc)
        if created_at.tzinfo is None or created_at > current:
            raise ValueError("Thời điểm bản sao thiếu múi giờ hoặc nằm trong tương lai.")
        if created_at.astimezone(timezone.utc).strftime("clinic-%Y%m%dT%H%M%SZ") != path.name:
            raise ValueError("Thời điểm bản sao không khớp tên thư mục.")
        age = current - created_at
        hours = age.total_seconds() / 3600
        print(f"Bản sao đã xác minh {path.name} · tuổi {hours:.2f} giờ · mục tiêu tối đa 24 giờ.")
        if age > timedelta(hours=24):
            raise ValueError("Bản sao gần nhất đã vượt mục tiêu RPO 24 giờ.")
        return
    raise ValueError("Chưa tìm thấy bản sao đã hoàn tất cho project này.")


def schedule(args):
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    while True:
        current = datetime.now(zone)
        upcoming = datetime.combine(current.date(), time(2), zone)
        if upcoming <= current:
            upcoming += timedelta(days=1)
        sleep((upcoming - current).total_seconds())
        try:
            daily(args)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"Sao lưu theo lịch thất bại: {exc}", flush=True)


def port(value):
    result = int(value)
    if not 1024 <= result <= 65535:
        raise argparse.ArgumentTypeError("Chọn cổng trong khoảng 1024 đến 65535.")
    return result


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Sao lưu database và tệp riêng của hệ thống CNPM.")
    subcommands = parser.add_subparsers(dest="mode", required=True)
    for mode, action in (("backup", backup), ("restore", restore), ("schedule", schedule), ("daily", daily), ("check-rpo", check_rpo)):
        command = subcommands.add_parser(mode)
        command.set_defaults(action=action)
        command.add_argument("--project", required=True)
        command.add_argument("--directory", type=Path, required=True)
        if mode == "restore":
            command.add_argument("--db-port", type=port, required=True, metavar="PORT")
            command.add_argument("--web-port", type=port, required=True, metavar="PORT")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project):
        parser.error("Tên project chỉ dùng chữ thường, số, dấu gạch ngang và gạch dưới.")
    try:
        args.action(args)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()

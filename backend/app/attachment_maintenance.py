"""Remove old upload blobs left unreferenced by an interrupted transaction."""

import re
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import engine, now, settings
from app.models import Attachment

BLOB_NAME = re.compile(r"[0-9a-f]{32}|\.pending-[a-z0-9_]+")


def prune_orphans(db, directory):
    cutoff = (now() - timedelta(hours=24)).timestamp()
    if not directory.is_dir():
        return 0
    keys = list(directory.iterdir())
    candidates = [path for path in keys if BLOB_NAME.fullmatch(path.name) and not path.is_symlink()]
    removed = 0
    for path in candidates:
        try:
            expired = path.is_file() and path.stat().st_mtime < cutoff
        except FileNotFoundError:
            continue
        if not expired:
            continue
        if db.scalar(select(Attachment.id).where(Attachment.storage_key == path.name)) is not None:
            continue
        path.unlink(missing_ok=True)
        removed += 1
    return removed


if __name__ == "__main__":
    with Session(engine()) as database:
        count = prune_orphans(database, settings.files_dir)
    print(f"Đã dọn {count} tệp tạm hoặc không tham chiếu quá 24 giờ.")

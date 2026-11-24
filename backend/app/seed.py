import os

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core import engine
from app.identity import ROLE_LABELS, passwords
from app.models import Role, User, UserRole


def initialize(db, admin_password):
    db.execute(
        insert(Role)
        .values([{"code": code, "label": label} for code, label in ROLE_LABELS.items()])
        .on_conflict_do_nothing()
    )
    if admin_password:
        if not 12 <= len(admin_password) <= 128:
            raise ValueError("CLINIC_ADMIN_PASSWORD phải dài từ 12 đến 128 ký tự.")
        admin_id = db.scalar(
            insert(User)
            .values(
                username="admin",
                display_name="Quản trị phòng khám",
                password_hash=passwords.hash(admin_password),
            )
            .on_conflict_do_nothing()
            .returning(User.id)
        )
        if admin_id:
            db.add(UserRole(user_id=admin_id, role_code="ADMIN"))
    db.commit()


if __name__ == "__main__":
    with Session(engine()) as db:
        initialize(db, os.getenv("CLINIC_ADMIN_PASSWORD", ""))

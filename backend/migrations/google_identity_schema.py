"""Add the unique nullable Google/provider identity index to users.

Run from the backend directory with the project's Python environment after
reviewing duplicate subjects. This migration never changes user records and
aborts with the affected user IDs if non-null duplicates are present.
"""

import sys
from pathlib import Path

from sqlalchemy import inspect, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import mysql_engine


INDEX_NAME = "uq_users_provider_subject"


def ensure_unique_provider_subject(engine):
    """Create the unique index if absent; refuse to alter duplicate data."""
    with engine.begin() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("users"):
            raise RuntimeError("users table is missing; initialize the TrustShare schema first.")
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if "provider_subject" not in user_columns:
            raise RuntimeError("users.provider_subject is missing; reconcile the user schema before this migration.")

        indexes = inspector.get_indexes("users")
        unique_constraints = inspector.get_unique_constraints("users")
        if any(
            item.get("unique") and item.get("column_names") == ["provider_subject"]
            for item in indexes
        ) or any(
            item.get("column_names") == ["provider_subject"]
            for item in unique_constraints
        ):
            return False

        duplicate_subjects = connection.execute(text(
            "SELECT provider_subject FROM users "
            "WHERE provider_subject IS NOT NULL "
            "GROUP BY provider_subject HAVING COUNT(*) > 1"
        )).scalars().all()
        if duplicate_subjects:
            duplicate_users = []
            for subject in duplicate_subjects:
                user_ids = connection.execute(
                    text("SELECT id FROM users WHERE provider_subject = :subject ORDER BY id"),
                    {"subject": subject},
                ).scalars().all()
                duplicate_users.append(", ".join(str(user_id) for user_id in user_ids))
            raise RuntimeError(
                "Cannot create uq_users_provider_subject: duplicate non-null provider_subject "
                "values exist for user IDs " + "; ".join(duplicate_users) + ". "
                "Review and resolve these identities manually, then rerun this migration. "
                "No user records were changed."
            )

        connection.execute(text(
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON users (provider_subject)"
        ))
        return True


if __name__ == "__main__":
    created = ensure_unique_provider_subject(mysql_engine)
    print(
        f"Created {INDEX_NAME}." if created
        else f"Unique provider_subject index already exists ({INDEX_NAME}); no changes made."
    )

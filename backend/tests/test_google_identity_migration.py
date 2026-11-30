import unittest

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.models import User
from migrations.google_identity_schema import ensure_unique_provider_subject


class GoogleIdentityMigrationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, provider_subject VARCHAR(255) NULL)"
            ))

    def tearDown(self):
        self.engine.dispose()

    def test_adds_nullable_unique_index_and_is_idempotent(self):
        self.assertTrue(ensure_unique_provider_subject(self.engine))
        self.assertFalse(ensure_unique_provider_subject(self.engine))
        indexes = inspect(self.engine).get_indexes("users")
        identity_index = next(index for index in indexes if index["name"] == "uq_users_provider_subject")
        self.assertTrue(identity_index["unique"])
        self.assertEqual(identity_index["column_names"], ["provider_subject"])
        model_constraint = next(
            constraint for constraint in User.__table__.constraints
            if constraint.name == "uq_users_provider_subject"
        )
        self.assertTrue(model_constraint.columns.provider_subject.nullable)

        with self.engine.begin() as connection:
            connection.execute(text("INSERT INTO users (id, provider_subject) VALUES (1, NULL), (2, NULL)"))
            connection.execute(text("INSERT INTO users (id, provider_subject) VALUES (3, 'google-subject')"))
            with self.assertRaises(IntegrityError):
                connection.execute(text("INSERT INTO users (id, provider_subject) VALUES (4, 'google-subject')"))

    def test_duplicate_non_null_subjects_abort_without_changing_rows(self):
        with self.engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO users (id, provider_subject) VALUES "
                "(11, 'duplicate-subject'), (12, 'duplicate-subject'), (13, NULL)"
            ))

        with self.assertRaisesRegex(RuntimeError, "duplicate non-null provider_subject") as caught:
            ensure_unique_provider_subject(self.engine)
        self.assertIn("11, 12", str(caught.exception))
        self.assertIn("No user records were changed", str(caught.exception))
        self.assertEqual(
            inspect(self.engine).get_indexes("users"),
            [],
        )
        with self.engine.connect() as connection:
            self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM users")).scalar_one(), 3)


if __name__ == "__main__":
    unittest.main()

import unittest

from app.database import build_mysql_url


class MySQLDatabaseConfigurationTests(unittest.TestCase):
    def test_component_mysql_settings_build_a_pymysql_url_and_escape_credentials(self):
        url = build_mysql_url({
            "MYSQL_USER": "trustshare",
            "MYSQL_PASSWORD": "p@ss:/word",
            "MYSQL_HOST": "mysql.internal",
            "MYSQL_DATABASE": "trustshare",
            "MYSQL_PORT": "3307",
        })
        self.assertEqual(url.drivername, "mysql+pymysql")
        self.assertEqual(url.password, "p@ss:/word")
        self.assertEqual(url.port, 3307)

    def test_provider_mysql_scheme_uses_the_installed_pymysql_driver(self):
        url = build_mysql_url({
            "MYSQL_URL": "mysql://trustshare:example@mysql.internal:3306/trustshare",
        })
        self.assertEqual(url.drivername, "mysql+pymysql")

    def test_database_url_is_used_when_mysql_url_is_not_set(self):
        url = build_mysql_url({
            "DATABASE_URL": "mysql://trustshare:example@mysql.internal:3306/trustshare",
        })
        self.assertEqual(url.drivername, "mysql+pymysql")

    def test_mysql_url_takes_precedence_over_database_url(self):
        url = build_mysql_url({
            "MYSQL_URL": "mysql://primary:example@primary.internal:3306/trustshare",
            "DATABASE_URL": "mysql://secondary:example@secondary.internal:3306/trustshare",
        })
        self.assertEqual(url.username, "primary")
        self.assertEqual(url.host, "primary.internal")

    def test_missing_mysql_configuration_fails_without_building_an_incomplete_url(self):
        with self.assertRaisesRegex(RuntimeError, "Configure MYSQL_URL"):
            build_mysql_url({})

    def test_mysql_url_rejects_missing_components_without_exposing_credentials(self):
        with self.assertRaisesRegex(RuntimeError, "missing required components") as caught:
            build_mysql_url({"MYSQL_URL": "mysql://private-user:private-pass@db.example/"})
        self.assertNotIn("private-pass", str(caught.exception))

    def test_mysql_port_rejects_literal_and_template_references(self):
        for value in ("MYSQLPORT", "MYSQL_PORT", "${MYSQLPORT}", "$MYSQLPORT", "${{MySQL.MYSQLPORT}}"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(RuntimeError, "MYSQL_PORT") as caught:
                    build_mysql_url({
                        "MYSQL_USER": "trustshare",
                        "MYSQL_PASSWORD": "example",
                        "MYSQL_HOST": "mysql.internal",
                        "MYSQL_PORT": value,
                        "MYSQL_DATABASE": "trustshare",
                    })
                if value == "MYSQL_PORT":
                    self.assertEqual(
                        str(caught.exception),
                        "MYSQL_PORT contains an unresolved environment-variable reference.",
                    )
                else:
                    self.assertNotIn(value, str(caught.exception))

    def test_url_rejects_unresolved_port_reference_without_exposing_url(self):
        for reference in ("MYSQLPORT", "${MYSQLPORT}", "${{MySQL.MYSQLPORT}}"):
            with self.subTest(reference=reference):
                with self.assertRaisesRegex(RuntimeError, "MYSQL_URL") as caught:
                    build_mysql_url({
                        "MYSQL_URL": f"mysql+pymysql://user:private@db.internal:{reference}/trustshare",
                    })
                self.assertNotIn("private", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

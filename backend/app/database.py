
import os
import re
from pathlib import Path
from collections.abc import Mapping

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import declarative_base
from pymongo import MongoClient
import redis


# Load environment variables from backend/.env
env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(env_path)


# Shared base for SQLAlchemy models
Base = declarative_base()

_PLACEHOLDER_SYNTAX = re.compile(
    r"\$\{\{[^}]+\}\}|\$\{[^}]+\}|\$\([^)]+\)|\{\{[^}]+\}\}|%[A-Z_][A-Z0-9_]*%|\$[A-Z_][A-Z0-9_]*"
)
_PLACEHOLDER_WORDS = {
    "MYSQLPORT", "MYSQLHOST", "MYSQLDATABASE", "MYSQLUSER", "MYSQLPASSWORD",
    "MYSQLURL", "DATABASEURL", "PORT",
}


def _is_unresolved_placeholder(value: str | None) -> bool:
    if value is None:
        return False
    if _PLACEHOLDER_SYNTAX.search(value):
        return True
    return value.strip().upper().replace("_", "") in _PLACEHOLDER_WORDS


def build_mysql_url(environ: Mapping[str, str] | None = None) -> URL:
    """Use MYSQL_URL, then DATABASE_URL, then validated MYSQL_* components."""
    values = os.environ if environ is None else environ
    url_variable = next(
        (name for name in ("MYSQL_URL", "DATABASE_URL") if values.get(name, "").strip()),
        None,
    )

    if url_variable:
        provider_url = values[url_variable].strip()
        if _PLACEHOLDER_SYNTAX.search(provider_url):
            raise RuntimeError(f"{url_variable} contains an unresolved environment-variable reference.")
        try:
            url = make_url(provider_url)
        except (ArgumentError, ValueError):
            raise RuntimeError(f"{url_variable} is invalid or contains an unresolved connection component.") from None

        # Some providers expose mysql:// URLs. This service installs PyMySQL,
        # not mysqlclient, so select the installed driver explicitly.
        if url.drivername == "mysql":
            url = url.set(drivername="mysql+pymysql")
        elif url.drivername != "mysql+pymysql":
            raise RuntimeError(f"{url_variable} must use the mysql or mysql+pymysql scheme.")

        try:
            url_port = url.port
        except ValueError:
            raise RuntimeError(f"{url_variable} has a non-numeric or unresolved port.") from None
        if url_port is not None and not 1 <= url_port <= 65535:
            raise RuntimeError(f"{url_variable} port must be between 1 and 65535.")

        missing = [
            name for name, value in (
                ("username", url.username),
                ("password", url.password),
                ("host", url.host),
                ("database", url.database),
            ) if value is None or value == ""
        ]
        if missing:
            raise RuntimeError(f"{url_variable} is missing required components: " + ", ".join(missing) + ".")
        for value in (url.username, url.password, url.host, url.database):
            if _is_unresolved_placeholder(value):
                raise RuntimeError(f"{url_variable} contains an unresolved environment-variable reference.")
        return url

    component_names = (
        "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_HOST", "MYSQL_PORT", "MYSQL_DATABASE",
    )
    missing = [name for name in component_names if not values.get(name, "").strip()]
    if missing:
        raise RuntimeError(
            "Configure MYSQL_URL or DATABASE_URL, or all required MySQL settings: "
            + ", ".join(component_names) + "."
        )

    for name in component_names:
        if _is_unresolved_placeholder(values[name]):
            raise RuntimeError(f"{name} contains an unresolved environment-variable reference.")

    try:
        port = int(values["MYSQL_PORT"])
    except ValueError:
        raise RuntimeError("MYSQL_PORT must be a numeric port value.") from None
    if not 1 <= port <= 65535:
        raise RuntimeError("MYSQL_PORT must be between 1 and 65535.")

    # URL.create safely quotes credentials containing reserved URL characters.
    return URL.create(
        "mysql+pymysql",
        username=values["MYSQL_USER"],
        password=values["MYSQL_PASSWORD"],
        host=values["MYSQL_HOST"],
        port=port,
        database=values["MYSQL_DATABASE"],
    )


DATABASE_URL = build_mysql_url()

mysql_engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
)


# MongoDB connection
mongo_client = MongoClient(
    os.getenv("MONGODB_URI", "mongodb://localhost:27017/"),
    serverSelectionTimeoutMS=5000,
)

mongo_db = mongo_client[
    os.getenv("MONGODB_DB", "trustshare")
]


# Redis connection
redis_url = os.getenv("REDIS_URL", "").strip()
redis_client = (
    redis.Redis.from_url(redis_url, decode_responses=True)
    if redis_url
    else redis.Redis(
        host=os.getenv("REDIS_HOST", "localhost"),
        port=int(os.getenv("REDIS_PORT", "6379")),
        db=int(os.getenv("REDIS_DB", "0")),
        decode_responses=True,
    )
)


def test_connections():
    """Test MySQL, MongoDB, and Redis connections."""

    with mysql_engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    print("MySQL connected successfully!")

    mongo_client.admin.command("ping")
    print("MongoDB connected successfully!")

    redis_client.ping()
    print("Redis connected successfully!")


if __name__ == "__main__":
    try:
        test_connections()
    finally:
        mysql_engine.dispose()
        mongo_client.close()
        redis_client.close()

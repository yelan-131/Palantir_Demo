"""Writer endpoints shared by the app, migrations, and the isolated dump worker."""
from __future__ import annotations

from ipaddress import ip_address
import os
from pathlib import Path
import re
from urllib.parse import quote, urlencode


CONNECT_TIMEOUT = 3


def writer_hosts(raw: str) -> tuple[str, ...]:
    """A single port applies to all entries. Reject empty hosts and conninfo."""
    hosts = []
    for token in raw.split(","):
        host = token.strip().lower().removesuffix(".")
        if ":" in host:
            if "%" in host:
                raise ValueError("Unsupported scoped address")
            host = str(ip_address(host))
        elif len(host) > 253 or any(
            not re.fullmatch(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?", part)
            for part in host.split(".")
        ):
            raise ValueError("Invalid PostgreSQL host")
        if host in hosts:
            raise ValueError("Duplicate PostgreSQL host")
        hosts.append(host)
    return tuple(hosts)


def cluster_ca() -> str:
    # asyncpg's ssl='verify-full' loads this file from the process environment.
    path = Path(os.environ.get("PGSSLROOTCERT", ""))
    if os.environ.get("PGSSLMODE") != "verify-full" or not path.is_absolute() or not path.is_file():
        raise ValueError("Set PGSSLMODE=verify-full and mount PGSSLROOTCERT at an absolute path")
    return str(path)


def postgres_url(settings, *, sync: bool) -> str:
    driver = "psycopg2" if sync else "asyncpg"
    auth = quote(settings.POSTGRES_USER, safe="") + ":" + quote(settings.POSTGRES_PASSWORD, safe="")
    prefix = f"postgresql+{driver}://{auth}@"
    port = settings.POSTGRES_PORT
    database = settings.POSTGRES_DB
    if "," not in settings.POSTGRES_HOST:
        return f"{prefix}{settings.POSTGRES_HOST}:{port}/{database}"

    hosts = writer_hosts(settings.POSTGRES_HOST)
    if (not 1 <= port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_.-]+", database)
            or os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE")):
        raise ValueError("Invalid or ambiguous PostgreSQL cluster settings")
    ca = cluster_ca()
    query = dict(host=",".join(hosts), port=",".join([str(port)] * len(hosts)),
                 target_session_attrs="read-write")
    if sync:
        query.update(sslmode="verify-full", sslrootcert=ca, connect_timeout=str(CONNECT_TIMEOUT),
                     gssencmode="disable")
    else:
        query.update(ssl="verify-full")
    return f"{prefix}/{database}?{urlencode(query)}"


async def open_writer(settings, *, server_settings):
    """Bound each connection attempt. Never run or retry an application statement."""
    import asyncpg

    options = dict(port=settings.POSTGRES_PORT, database=settings.POSTGRES_DB,
                   user=settings.POSTGRES_USER, password=settings.POSTGRES_PASSWORD,
                   server_settings=server_settings)
    if "," not in settings.POSTGRES_HOST:
        return await asyncpg.connect(host=settings.POSTGRES_HOST, **options)
    hosts = writer_hosts(settings.POSTGRES_HOST)
    cluster_ca()
    # asyncpg applies its timeout to the whole list. One unreachable gateway
    # must not exhaust the time budget of all remaining addresses.
    for host in hosts:
        try:
            return await asyncpg.connect(host=host, ssl="verify-full", target_session_attrs="read-write",
                                         timeout=CONNECT_TIMEOUT, **options)
        except (OSError, asyncpg.exceptions.PostgresConnectionError, asyncpg.exceptions.CannotConnectNowError,
                asyncpg.exceptions.TargetServerAttributeNotMatched):
            continue
    raise ConnectionError("No writable PostgreSQL gateway available")

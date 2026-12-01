import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql

from ingest import db


def base_url() -> str:
    base = os.environ.get("DATABASE_URL")
    if not base:
        pytest.fail(
            "DATABASE_URL is not set; run `make test-integration` after `make db`"
        )
    return base


@contextmanager
def scratch_db() -> Iterator[str]:
    base = base_url()
    name = f"ingest_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    try:
        yield psycopg.conninfo.make_conninfo(base, dbname=name)
    finally:
        with psycopg.connect(base, autocommit=True) as admin:
            admin.execute(
                sql.SQL("drop database if exists {} with (force)").format(
                    sql.Identifier(name)
                )
            )


@pytest.fixture(scope="session")
def scratch_url() -> Iterator[str]:
    with scratch_db() as url:
        with db.connect(url) as conn:
            db.migrate(conn)
        yield url


@pytest.fixture
def conn(scratch_url: str) -> Iterator[psycopg.Connection]:
    with db.connect(scratch_url) as c:
        c.execute("truncate observation, ingest_run, series restart identity cascade")
        c.commit()
        yield c

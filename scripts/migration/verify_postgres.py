"""Exercise the schema probe on synthetic keys in a new disposable cluster."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory

from examples import example
from probe import read_probe
from snapshot import digest, encode, rehearse
from source_map import CLIENTS
from values import require

HERE = Path(__file__).resolve().parent


class _DisposableSQL:
    """One fresh loopback cluster. All tools use the same private connection."""

    def __init__(self, call, port):
        self._call = call
        self._connection = ("-w", "-h", "127.0.0.1", "-p", str(port), "-d", "postgres", "-U", "fixture")

    def __call__(self, sql):
        return self._call("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", *self._connection, data=sql.encode())

    def dump_backout(self):
        return self._call("pg_dump", "--schema=backout", "--format=custom", *self._connection)

    def schema_definition(self):
        # Only compare these bytes. They never run as SQL. Use the same random
        # psql guard across this process so identical definitions hash alike.
        return self._call("pg_dump", "--schema-only", "--restrict-key=" + _GUARD, *self._connection)

    def restore_backout(self, data):
        require(type(data) is bytes and data.startswith(b"PGDMP"))
        self._call("pg_restore", "--format=custom", "--single-transaction", "--exit-on-error",
                   "--no-owner", "--no-privileges", *self._connection, data=data)


_GUARD = secrets.token_hex(32)


@contextmanager
def disposable(binaries):
    with TemporaryDirectory(prefix="bv-m8-probe-") as scratch:
        root = Path(scratch).resolve()
        cluster = root / "pgdata"
        password = secrets.token_urlsafe(32)
        secret = root / "initpw"
        secret.write_text(password + "\n", encoding="ascii")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

        def call(program, *args, data=None, background=False):
            client = program in ("psql", "pg_dump", "pg_restore")
            return subprocess.run(
                [binaries / (program + (".exe" if os.name == "nt" else "")), *args],
                cwd=root, env=dict(env, PGPASSWORD=password, PGSSLMODE="disable") if client else env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True, timeout=80,
                input=data, stdin=subprocess.DEVNULL if data is None else None,
                stdout=subprocess.DEVNULL if background else subprocess.PIPE,
                stderr=subprocess.DEVNULL if background else None,
            ).stdout

        call("initdb", "-D", cluster, "-U", "fixture", "--auth=scram-sha-256",
             "--encoding=UTF8", "--locale=C", "--pwfile", secret)
        secret.unlink()
        with (cluster / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(f"\nlisten_addresses='127.0.0.1'\nport={port}\nunix_socket_directories=''\n")
        log = root / "postgres.log"
        call("pg_ctl", "start", "-D", cluster, "-l", log, "-w", "-t", "40", background=True)
        try:
            yield _DisposableSQL(call, port)
        finally:
            if os.name == "nt":
                subprocess.run(
                    ["pwsh", "-NonInteractive", "-NoProfile", "-File", HERE.parent / "foundation/Stop-Postgres.ps1",
                     "-PgCtl", binaries / "pg_ctl.exe", "-Cluster", cluster, "-LogFile", log],
                    check=True, creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL,
                )
            else:
                call("pg_ctl", "stop", "-D", cluster, "-m", "fast", "-w")


def expect_rejection(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("unexpected schema acceptance")


def verify(sql):
    script = (HERE / "probe.sql").read_text(encoding="utf-8")
    bundle = example(interrupted=True)
    # Minimal relations exercise actual catalogs, composite keys and counts.
    # Business projections are tested separately. No private DDL is loaded.
    ddl = []
    for name, entry in bundle["sources"].items():
        if name in CLIENTS:
            continue
        fields = ", ".join(f"{field} integer" for field in entry["key"])
        keys = ", ".join(entry["key"])
        values = ", ".join(["n"] * len(entry["key"]))
        ddl.append(f"CREATE TABLE {name} ({fields}, PRIMARY KEY ({keys}));"
                   f"INSERT INTO {name} SELECT {values} FROM generate_series(1,{entry['count']}) n;")
    sql("\n".join(ddl))
    sql("ALTER TABLE orders ADD COLUMN private_example text DEFAULT 'hidden-value';")
    data = sql(script)
    require(b"hidden-value" not in data and b"private_example" not in data)
    require(data == sql(script))
    probe = read_probe(data)
    approved = probe["schema_sha256"]
    for name, observed in probe["sources"].items():
        bundle["sources"][name]["definition_sha256"] = observed["definition_sha256"]
    bundle["schema_sha256"] = digest({k: v["definition_sha256"] for k, v in bundle["sources"].items()})
    raw = encode(bundle).encode()
    result = rehearse(raw, probe_data=data, approved_schema=approved)
    require(result["logical"] == rehearse(encode(example(interrupted=True)).encode())["logical"])
    expect_rejection(lambda: rehearse(raw))
    expect_rejection(lambda: read_probe(b"\n".join(data.splitlines()[:-1])))
    sql("INSERT INTO orders(order_id) VALUES (100);")
    changed = sql(script)
    require(read_probe(changed)["schema_sha256"] == approved)
    expect_rejection(lambda: rehearse(raw, probe_data=changed, approved_schema=approved))
    sql("DELETE FROM orders WHERE order_id = 100; ALTER TABLE orders ADD CHECK (order_id > 0);")
    drift = sql(script)
    require(read_probe(drift)["schema_sha256"] != approved)
    expect_rejection(lambda: rehearse(raw, probe_data=drift, approved_schema=approved))
    sql("ALTER TABLE orders DROP CONSTRAINT orders_pkey;")
    expect_rejection(lambda: read_probe(sql(script)))
    sql("ALTER TABLE orders ADD PRIMARY KEY (order_id); CREATE TABLE unexpected (id integer PRIMARY KEY);")
    expect_rejection(lambda: read_probe(sql(script)))
    print(f"PostgreSQL {probe['server_version']}. {len(probe['sources'])} fictional relations. "
          "Read-only repeat, counts, definitions, primary keys, completeness and drift checks passed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, required=True)
    from verify_projection import verify_projection
    from verify_storage_review import verify_storage_review
    binaries = parser.parse_args().bin.resolve(strict=True)
    with disposable(binaries) as sql:
        verify_storage_review(sql)
    with disposable(binaries) as sql:
        verify(sql)
        verify_projection(sql)

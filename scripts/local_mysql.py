"""Check the local MySQL server from .env (MYSQL_*) and create the database if missing.

Used by start-local.ps1. Exit codes:
  0  server reachable, database exists (created if needed)
  2  no MySQL server answering on MYSQL_HOST:MYSQL_PORT
  3  server answered but login or database creation failed (wrong user/password?)
"""
import os
import sys

from dotenv import load_dotenv

load_dotenv()

host = os.getenv("MYSQL_HOST", "localhost")
port = int(os.getenv("MYSQL_PORT", "3306"))
user = os.getenv("MYSQL_USER", "root")
password = os.getenv("MYSQL_PASSWORD", "")
database = os.getenv("MYSQL_DB", "smc_trader")

try:
    import pymysql
except ImportError:
    print("pymysql is not installed in .venv", file=sys.stderr)
    sys.exit(3)

try:
    conn = pymysql.connect(host=host, port=port, user=user, password=password, connect_timeout=3)
except pymysql.err.OperationalError as exc:
    code = exc.args[0] if exc.args else None
    if code in (2003, 2005, 2006, 2013):  # can't connect / unknown host / gone away / lost
        print(f"No MySQL server at {host}:{port}", file=sys.stderr)
        sys.exit(2)
    print(f"MySQL login failed for user '{user}': {exc.args[1] if len(exc.args) > 1 else exc}", file=sys.stderr)
    sys.exit(3)

try:
    with conn.cursor() as cur:
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database.replace('`', '')}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    conn.commit()
except pymysql.err.MySQLError as exc:
    print(f"Could not create database '{database}': {exc}", file=sys.stderr)
    sys.exit(3)
finally:
    conn.close()

print(f"MySQL {user}@{host}:{port}/{database}")

"""Reads from another database. It never writes there. For that there is only postgres_writer.py.

Nothing here checks who is asking: callers must check access first.
"""

from dataclasses import dataclass, field

from . import (
    remote_bigquery,
    remote_databricks,
    remote_db2,
    remote_hana,
    remote_mysql,
    remote_odoo,
    remote_oracle,
    remote_postgresql,
    remote_rest,
    remote_snowflake,
    remote_sql_server,
    remote_storage,
    remote_supabase,
)
from .lake import LakeError
from .remote_base import Session

OPEN = {
    "postgresql": remote_postgresql.connect,
    "supabase": remote_supabase.connect,
    "sqlserver": remote_sql_server.connect,
    "mysql": remote_mysql.connect,
    "oracle": remote_oracle.connect,
    "db2": remote_db2.connect,
    "hana": remote_hana.connect,
    "databricks": remote_databricks.connect,
    "snowflake": remote_snowflake.connect,
    "bigquery": remote_bigquery.connect,
    "odoo": remote_odoo.connect,
    "s3": remote_storage.connect,
    "gcs": remote_storage.connect,
    "azure": remote_storage.connect,
    "gdrive": remote_storage.connect,
    "sharepoint": remote_storage.connect,
    "supabase_storage": remote_storage.connect,
    "rest": remote_rest.connect,
}

DATABASES = {
    "postgresql": "PostgreSQL",
    "supabase": "Supabase",
    "sqlserver": "SQL Server",
    "mysql": "MySQL or MariaDB",
    "oracle": "Oracle",
    "db2": "Db2",
    "hana": "SAP HANA",
    "databricks": "Databricks",
    "snowflake": "Snowflake",
    "bigquery": "BigQuery",
    "odoo": "Odoo",
}
"""The kinds with tables, and their names. The others have files, or are a web API."""

PAID = {
    "databricks": "Each query starts a SQL warehouse there, which costs money for the time that it runs.",
    "snowflake": "Each query starts a warehouse there, which costs money for the time that it runs.",
    "bigquery": "Each query there costs money for the whole columns that it reads, also with a LIMIT.",
}
"""Where every query costs money."""


@dataclass
class Remote:
    name: str
    kind: str
    host: str
    port: int
    database: str
    username: str
    password: str = field(repr=False)
    encryption: str
    for_admin: bool = False
    """The details of a failed connection name the server and the account."""

    @property
    def is_database(self) -> bool:
        return self.kind in DATABASES

    def open(self, minutes: float = 1) -> Session:
        try:
            return OPEN[self.kind](self, minutes)
        except ConnectionError as error:
            why = f": {error}" if self.for_admin else ". An admin can see why on its page."
            raise LakeError(f"Can't connect to {self.name}{why}") from None

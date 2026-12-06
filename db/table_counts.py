"""Row count of every table, to compare the local database with a restored copy before and after a migration.

  python3 db/table_counts.py > counts_local.txt          (host; DB_HOST/DB_PORT from .env, default localhost:1436)
  docker compose --profile tools run --rm tools python db/table_counts.py

Prints 'schema.table  rows' sorted by name, nothing else, so two runs can be compared with diff.
"""
from common import connect


def main():
    cur = connect("admin").cursor()
    cur.execute("SELECT s.name + '.' + t.name, SUM(p.rows) FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id "
                "JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1) GROUP BY s.name, t.name ORDER BY 1")
    for name, rows in cur.fetchall():
        print(f"{name:<40}{rows}")


if __name__ == "__main__":
    main()

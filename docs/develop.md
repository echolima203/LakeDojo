# Develop

- `server/`: Python, FastAPI, DuckDB and Postgres
- `notebooks/`: runs the Python and Rust cells, and apps, in containers of their own
- `web/`: React and TypeScript
- [`tests/shared_tables/`](../tests/shared_tables/README.md): checks that DuckDB
  and Spark can use the same tables
- `tests/closed_notebooks.py`: checks on a new, empty installation that notebook
  code can't get out of its container or to another person's work.
  `tests/closed_apps.py` does the same for apps

```sh
# The server tests, with their own database and storage
cd server
pip install -r requirements-dev.txt
python install_extensions.py
docker compose -f tests/services.yml up -d --wait
pytest
# The tests of MySQL only run after: docker compose -f tests/mysql.yml up -d --wait
# The tests of Azure only run after: docker compose -f tests/azure.yml up -d --wait
# The tests with a real Odoo only run after: docker compose -f tests/odoo.yml up -d --wait
# The tests with a real Supabase only run after: docker compose -f tests/supabase.yml up -d --wait
# The tests of SQL Server, Oracle, Db2 and SAP HANA only run after what tests/sql_server.yml,
# tests/oracle.yml, tests/db2.yml and tests/hana.yml say about their licences.

# The screens, with live reload, while the app runs on port 8080
cd ../web
npm ci
npm run dev
```

[Release](release.md) says how to make images that people can download.

`tests/upgrade.py` checks that an update of an older installation keeps everything.

## Logo

The original logo files are in `brand/`. The app uses the versions in `web/public/brand/`,
where the letters are drawn as shapes so they look the same without the Inter font.
Shifu's picture is `brand/shifu.png`. The app uses smaller copies, and only the face
where there is little room.

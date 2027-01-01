<picture>
  <source media="(prefers-color-scheme: dark)" srcset="web/public/brand/lakedojo-logo-dark-outlined.svg">
  <img src="web/public/brand/lakedojo-logo-outlined.svg" alt="LakeDojo" height="180">
</picture>

# LakeDojo

A small data workspace that you host yourself. Load files or connect your databases, query them with
SQL, work in notebooks, build dashboards and apps, and ask Shifu, the assistant, in plain language.
Everything runs on one computer and starts with one command.

![A notebook with a query on sample data, shown as a map of CO₂ per person](docs/notebook.webp)

**This is early software.** It has many automated tests, but few people have used it yet. Keep your own
copy of data that matters, and don't put it on the open internet without reading
[Share it with others](#share-it-with-others).

## What it does

- **Catalog**: turn CSV, Excel, Parquet and JSON files into tables, choose who sees which schema, and
  go back to an older version of a table.
- **Connections**: read PostgreSQL, SQL Server, MySQL, MariaDB, Oracle, Db2, SAP HANA, Databricks,
  Snowflake, BigQuery, Supabase, Odoo, cloud storage, Google Drive, SharePoint and web APIs, with or without a copy.
- **SQL editor and notebooks**: SQL, Python and Rust cells that use each other's results, with charts and
  maps. Notebooks from Jupyter and Databricks can be imported, and most SQL from Databricks runs as it is.
- **Undo**: a trash for deleted tables, queries and notebooks, and the earlier versions of each of them.
- **Dashboards, alerts and jobs**: charts with filters, also by email, a message when a number crosses a limit,
  and queries and notebooks on a schedule. A job can also send a finished table to PostgreSQL or Supabase.
- **Apps**: small programs with Streamlit or your own web page, for people who don't write SQL.
- **Shifu**: writes and fixes queries and notebooks and answers questions about your tables. It works with the Claude
  API or another model, also one on your own computer. Without a key, everything else works.
- **Git, API and backups**: notebooks and queries in a Git repository, a small API, and one file with everything to
  restore from.

## Install

You need:

- [Docker](https://docs.docker.com/get-started/get-docker/) with Docker Compose. On Linux, Docker Engine is
  free for everyone. On a Mac or Windows computer, Docker Desktop is free for personal use and small
  companies, but [larger companies need a paid plan](https://docs.docker.com/subscription-billing/desktop-license/).
  [Podman](docs/guide.md#podman) is free
  for everyone and works too. This is tested on Linux, not yet on a Mac or Windows.
- A computer with 8 GB of memory, and 20 GB of free disk space. The installation takes 12 GB.
  About 7 GB of that are build files, which `docker builder prune` deletes, together with those of
  your other projects.

```sh
git clone https://github.com/echolima203/lakedojo
cd lakedojo
docker compose up -d --wait
```

The first start builds everything, which takes 10 to 15 minutes. Then open <http://localhost:8080> and
create the first account. It becomes the admin and can add other people.

No data at hand? Open the Catalog and choose "Sample data".

| To do this | Run |
| --- | --- |
| Stop LakeDojo and keep the data | `docker compose down` |
| Update | make a backup, then `git pull` and `docker compose up -d --wait --build` |
| Use another port | `LAKEDOJO_PORT=9000 docker compose up -d --wait` |
| Allow uploads over 1 GB, here 5 GB | `LAKEDOJO_MAX_UPLOAD_MB=5120 docker compose up -d --wait` |
| Install without Rust, in about 4 minutes and with less disk space | `LAKEDOJO_NOTEBOOKS=python docker compose up -d --wait` |
| Delete everything, data and backups included | `docker compose down --volumes` |

To keep such a setting, write it in a file called `.env` in this folder, such as `LAKEDOJO_PORT=9000`.
After an update an older version can't read the data any more. To go back, restore the backup.

### Share it with others

Only your own computer can open LakeDojo by default. To share it, put it behind a web server that provides
HTTPS, and set `LAKEDOJO_HTTPS=true`. Create the first account before others can reach it, because that
one becomes the admin. People who write notebooks run code on your computer. It runs without a network of its own
and with few rights, but give accounts only to people you trust.

## What leaves your computer

LakeDojo has no telemetry. It contacts others only for what you use:

- **Shifu** sends questions, names of tables and columns and, if an admin allows it, the first rows of
  results to the model that the admin chose. [Exactly what is sent](docs/shifu.md).
- **Connections, Git folders, email and channels** go to the addresses that you enter.
- **Python in notebooks** and **apps** use only the sites that an admin allows, with a list for each. Both are
  empty at first.
- **`%pip install`** and the packages of apps come from PyPI, and **sample data** from GitHub.

The installation itself downloads from Docker Hub, npm, PyPI, crates.io, Debian and DuckDB.

## Read more

- [Guide](docs/guide.md): access, notebooks, dashboards, apps, jobs, Git, API, backups
- [Connections](docs/connections.md): what each database and service needs
- [Shifu](docs/shifu.md): models, skills, memory, what it can do and what it is sent
- [Develop](docs/develop.md): how the code is organized, and how to run the tests

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). The packages that the installation downloads have
their own licenses.

LakeDojo is an independent project. It is not affiliated with, endorsed by or sponsored by Databricks or any
other company named here. Their names are trademarks of their owners, and are only used to say what LakeDojo
works with.

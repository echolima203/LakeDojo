# Connections

A connection reads the tables of another database, or files in the cloud. PostgreSQL, Supabase, SQL
Server, MySQL, MariaDB, Oracle, Db2, SAP HANA, Databricks, Snowflake, Google BigQuery, Odoo, Amazon S3, Azure Blob Storage, Google Cloud Storage, Supabase Storage, Google Drive and
Sheets, SharePoint, OneDrive for Business and web APIs work today. Admins make connections and choose who can use them.

- **Use the tables where they are.** All tables of a connected database are in the Catalog by
  themselves, grouped by schema, and in the search. In any SQL you write the name of the
  connection first, and you can combine them with your own tables:

  ```sql
  SELECT o.country, sum(o.total)
  FROM crm.public.orders AS o JOIN sales.targets USING (country)
  WHERE o.day >= '2026-01-01'
  GROUP BY ALL
  ```

  In MySQL and MariaDB the database takes the place of the schema, as in `shop.webshop.orders`.
  LakeDojo asks only for the columns that you use. Simple conditions on numbers, days and times
  go along to the other database, and so do `=` and `IN` on texts and a `LIMIT` without `ORDER BY`. The
  rest is worked out here, on the rows that came back. For totals over a very large table it is
  faster to let the other database do all of the work, with `remote_query`.
- **Send a query.** `remote_query` takes the name of the connection and a query in the language
  of that database:

  ```sql
  SELECT * FROM remote_query('crm', 'SELECT country, sum(total) AS total FROM orders GROUP BY country')
  ```

  All rows of that inner query come to LakeDojo.
- **Copy tables, on a schedule.** Choose tables on the page of the connection and "Copy to
  LakeDojo". This makes a notebook with the SQL and a job that runs it, and you can change
  both.

  Each run copies all rows again, or only the new and changed ones. For that you choose a column
  that shows what is new, such as the time of the last change, and a key that is different in
  every row. The SQL is then:

  ```sql
  COPY INTO sales.orders
  FROM remote_query('crm', 'SELECT * FROM orders')
  NEW ROWS BY updated_at
  KEY id
  ```

  The first run copies everything. After that LakeDojo asks only for rows from the highest value
  that it has on, and for rows where that column is empty. For a time it starts 10 minutes earlier,
  because a row can be saved a little later than its time says. A row with a known key replaces the
  old one. Rows that were deleted in the source stay in the copy. To copy everything once more, also
  when the source gets other columns, delete the table and run the job again. This works with
  databases, and not with files.
- **Read files in the cloud.** `remote_files` takes the path of a CSV, JSON, Parquet or Excel
  file, or of many with `*`. A `#` picks a sheet of a workbook:

  ```sql
  SELECT * FROM remote_files('archive', 'sales/2026-*.csv')
  SELECT * FROM remote_files('archive', 'budget.xlsx#Travel')
  SELECT * FROM remote_files('drive', 'Budget 2026.gsheet')
  ```

LakeDojo never writes with such a connection. In PostgreSQL, Supabase, MySQL, Oracle and SAP HANA its sessions are read-only. SQL
Server has no such sessions, so there the server first checks that a query is a single `SELECT`, and LakeDojo
never commits. In Databricks and Snowflake each query runs as a part of a `SELECT`, where nothing
else fits. BigQuery first tells LakeDojo what a query would do, and only a `SELECT` goes on. In Odoo, LakeDojo only calls
the functions that read. In Db2 only a `SELECT` can
be opened, and LakeDojo undoes everything when it leaves. Still give it an account that can only read, and only what you want to share:
everyone who may use the connection can read all that the account can read.

- **PostgreSQL**: a `numeric` column without a fixed precision becomes a normal decimal
  number, with about 15 digits.
- **Supabase**: in Supabase, press Connect at the top of your project, copy the connection string of the
  **Session pooler** and paste it as it is. The password of the database goes in its own field. The direct
  connection has another string, which works only over IPv6 unless you pay for an IPv4 address.
  - Encryption is always on, and LakeDojo checks the certificate of Supabase.
  - The schemas that Supabase made for itself, such as `auth` and `storage`, are not in the list. **That only
    hides them.** The user `postgres` can read them, with the accounts of your app and the secrets in the vault,
    and so can everyone who may use the connection. For other people, make a user that reads only your own
    tables. Run this in the SQL editor of Supabase, with a password of your own:

    ```sql
    CREATE ROLE lakedojo_reader LOGIN PASSWORD 'choose-a-long-one' BYPASSRLS;
    GRANT USAGE ON SCHEMA public TO lakedojo_reader;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO lakedojo_reader;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO lakedojo_reader;
    ```

    Then change `postgres.` at the start of the connection string to `lakedojo_reader.`, and keep the rest.
    Without `BYPASSRLS`, tables with row level security look empty.
  - A free project that nobody uses is paused by Supabase after some time. Start it again there.
  - For a Supabase on your own server, use its connection string too. Put `?sslmode=disable` at the end when
    it has no encryption.
- **SQL Server**: sign in with a SQL Server account, because Windows and Entra accounts don't
  work yet. For a named instance, enter its port. Times keep 6 digits after the second.
- **MySQL and MariaDB**: days that don't exist, such as `0000-00-00`, become empty. `tinyint(1)`
  and `boolean` become whole numbers, because they can hold more than 0 and 1.
- **Oracle**: needs Oracle 12.1 or newer, the name of the service, and an account with a password. A
  `NUMBER` without digits becomes a normal decimal number, with about 15 digits, so 5 is shown as 5.0.
  To keep it whole, write `CAST(... AS NUMBER(18))` in the inner query. Encryption works on a port with
  TLS. A server that only accepts Oracle's own network encryption doesn't work yet.
- **Db2**: works with Db2 for Linux, UNIX and Windows, and not yet with Db2 for z/OS or Db2 for i. The
  account signs in with a name and a password. A `DECFLOAT` becomes a normal decimal number, with about
  15 digits, and XML arrives as binary data, so use `XMLSERIALIZE(... AS CLOB)` for it.
- **SAP HANA**: works with SAP HANA 2.0 on your own servers and with SAP HANA Cloud, which must allow
  the address of LakeDojo. The account signs in with a name and a password. Tables, SQL views, CDS views and
  calculation views are all in the list; those that were made in HANA Studio or by SAP BW are in
  the schema `_SYS_BIC`. **Your SAP licence can forbid reading the database directly**, above all a runtime
  licence that came with S/4HANA, ECC or BW, so ask your SAP administrator first.
  - SAP keeps most days in texts such as `20260131`, so write `WHERE "ERDAT" >= '20260101'`.
  - A calculation view adds up by the columns that you ask for. Totals with `sum` are right. For an
    average, a count or a view with input parameters, let HANA do it:
    `remote_query('erp', 'SELECT "REGION", AVG("AMOUNT") FROM "_SYS_BIC"."sales/CV_SALES" GROUP BY "REGION"')`,
    with `(PLACEHOLDER."$$P_YEAR$$" => '2026')` after the name of the view for a parameter.
  - A `DECIMAL` without fixed digits becomes a normal decimal number, with about 15 digits, and
    points and shapes arrive as binary data.
- **Databricks**: works with Databricks on AWS, Azure and Google Cloud. It needs the address of
  the workspace, a catalog, the HTTP path of a SQL warehouse (on its page, under Connection
  details) and an access token (in your Databricks settings, under Developer). **Every query,
  preview and copy starts the warehouse, and Databricks charges for the time that it runs.** Looking
  at the list of tables doesn't. A copy once a day costs less for a table that you use often. Give the warehouse a
  short auto stop. The tables must be in Unity Catalog; older ones in `hive_metastore` are not
  in the list. Arrays, maps and structs become text. Results come straight from the cloud's
  storage, so a firewall has to allow that too.
- **Snowflake**: needs the address of the account, a database, a warehouse and a programmatic access
  token of a user, for a role that can only read. Snowflake may ask for a network policy for that user
  first. **Every query, preview and copy starts the warehouse, and Snowflake charges for the time that
  it runs.** Looking at the list of tables doesn't. Variants, objects and arrays become text.
- **Google BigQuery**: in the Google Cloud console, turn on the BigQuery API, make a service account
  with the roles BigQuery Data Viewer and BigQuery Job User, and make a JSON key for it. **Google charges
  for the data that a query reads, which is whole columns, also with a `LIMIT`.** The list of tables and
  the first rows of a table are free; the first rows of a view are not. Lists and records become text.
- **Odoo**: LakeDojo reads through Odoo's own interface, so it needs no access to the database. It needs the
  address, a user and an API key, which that user makes in the preferences under Security. Odoo 17, 18, 19 and
  20 were tested, in the free Community edition. **Odoo Online allows this only on its Custom plan.** The key
  sees what its user sees, so make a user for LakeDojo who can only read what you want to share. Most keys end
  after some time, three months at most for normal users. Then make a new one and enter it with "Edit".
  - Each model is a table with the name that it has in Odoo's database: `account.move` is
    `erp.public.account_move`. Archived records are in it too. Times are in UTC.
  - A link such as `partner_id` holds the number of the other record, and `partner_id_name` has its name. Lists
    of tags become text. Files, pictures and fields that Odoo works out each time are left out.
  - An empty number arrives as 0, because Odoo itself doesn't show the difference.
  - Odoo runs no SQL. So `remote_query` takes only `SELECT ... FROM ... WHERE ... LIMIT ...` on one table. Totals
    and joins work when you write `erp.public.sale_order` in your own SQL.
  - For your own server you can also connect to its PostgreSQL database. That is faster for large tables, but it
    doesn't follow the access rights of Odoo.
- **Amazon S3**: LakeDojo finds the region itself. The key needs `s3:ListBucket` and
  `s3:GetObject`. Services that work like S3 are fine too, with their own address.
- **Azure**: better than the account key, which can do everything, is a shared access
  signature of the container with only Read and List.
- **Google Cloud Storage**: needs an HMAC key, from Settings, Interoperability in the Google
  Cloud console, for an account with the role Storage Object Viewer.
- **Supabase Storage**: needs the address of the project and an S3 access key, which you make in Supabase in the
  settings of Storage. Such a key opens all buckets and can also write, but LakeDojo only reads, and only in the
  bucket or folder that you enter.
- **Google Drive and Sheets**: in the Google Cloud console, turn on the Google Drive API, make
  a service account and make a JSON key for it. Then share the folder with the email address
  of that account. Google gives sheets up to 10 MB; save larger ones as CSV in the folder.
- **SharePoint and OneDrive for Business**: in Microsoft Entra, an administrator makes an app
  registration with a client secret, and gives it the application permission `Sites.Selected`
  with read access to the site, or `Sites.Read.All` for all sites. Personal OneDrive accounts
  don't work yet.

## Send tables to PostgreSQL or Supabase

A job can copy a finished table to a table in PostgreSQL or Supabase, where your own app reads it.

**The connection.** Under "New connection", choose "Send tables with a job", and list the schemas that it
may write in. It is separate from the connections that read: no SQL can use it, its tables are not in the
Catalog, and one kind can't be turned into the other. Whoever may use it can fill and empty the tables that its
account can write in, so give that account only those tables. In Supabase, run this in the SQL editor, with
a password and tables of your own:

```sql
CREATE ROLE lakedojo_sender LOGIN PASSWORD 'choose-a-long-one' BYPASSRLS;
GRANT USAGE ON SCHEMA public TO lakedojo_sender;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.orders, public.customers TO lakedojo_sender;
```

Then paste the connection string of the **Session pooler**, with `lakedojo_sender.` in the place of
`postgres.` at the start. `BYPASSRLS` lets this one account replace every row. For everyone else, row level
security works as before. When a table numbers its rows itself and you don't send that column, also
`GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO lakedojo_sender`.

**The step.** In a job, press "Send a table to Postgres". Choose the LakeDojo table or view, the connection,
the table there, and what happens to its rows:

- **Replace all rows.** The old rows go and the new ones come. An empty LakeDojo table empties the other one too.
- **Update existing rows and add new ones**, by a key that you choose. Rows that are only there stay, and rows
  that are the same are not touched.

**What you can count on**

- It is all or nothing. The rows first go to a temporary table there and are checked. Then the target changes
  in one transaction. Until that is done, readers see the old rows, and when anything fails they keep them.
- Readers never wait. Programs that write in the table wait while the rows change, which takes seconds
  for a million rows. When another program keeps the table busy for more than a minute, the run stops.
- The table must be there already. LakeDojo only changes its rows, so its policies, permissions, indexes and
  triggers stay. Triggers run as for any other change.
- Columns go by their name, and their types must match. Nothing is rounded or cut: a value that doesn't fit
  stops the run. A `DOUBLE` doesn't go into a `numeric`, because it is not exact; use
  `CAST(total AS DECIMAL(12, 2))` in LakeDojo. A time without a zone doesn't go into a `timestamptz`; use
  `made AT TIME ZONE 'UTC'`.
- A column that only the other table has must get a value from PostgreSQL itself, such as a default. When you
  update by a key it can also be one that may be empty, and it keeps what is in it. When you replace
  all rows, such a column starts again from its default.
- When other tables point to the target with `ON DELETE CASCADE` or `SET NULL`, "Replace all rows" is refused,
  because it would change those tables too.

Each run shows how many rows were sent, how long it took and any error.

Passwords are encrypted before they go in LakeDojo's database, and are never shown again.
The key is in the Docker volume `secrets`, and never in a backup as it is.

Shifu can read the tables of a connected database for a person who may use the connection, and never
more than that person. Each question it asks Databricks, Snowflake or BigQuery can cost money. In Shifu's
settings an admin can limit how many it asks for one answer, or turn this off.

## Web APIs

Many services give their data as JSON over the web. A connection of the kind "Web API (REST)" holds
the address that all requests start with, and the token, key, password or OAuth 2 client that they
need. On its page you try a path, look at the first rows, and take it to the SQL editor or into a
copy with a schedule. In SQL:

```sql
SELECT id, total, customer->>'$.name' AS customer
FROM remote_api('shop', '/orders?status=open')
```

LakeDojo finds the list of rows in the answer and follows the links to the next pages, as OData, SAP
Gateway, GitHub, Shopify and many others give them. When it can't see that, say it on lines below the path:

```sql
SELECT * FROM remote_api('shop', '/orders
rows: result.orders
next: result.cursor as cursor')
```

- `rows:` is the way to the list. `next:` takes a value from the answer into a parameter of the
  next request, and `last.id` means the id of the last row. `page: page` counts pages from 1, or
  from another number with `page: page from 0`. `offset: start` counts rows.
- To copy only what is new, use `COPY INTO` with `{since}`. The first run leaves that parameter out.
  Later runs put in the newest time so far, a few minutes earlier to be sure:

  ```sql
  COPY INTO sales.orders
  FROM remote_api('shop', '/orders?updated_since={since}')
  NEW ROWS BY updated_at KEY id
  ```

- LakeDojo only sends `GET` requests, and never to an address outside the connection. When a service
  asks to slow down, it waits. An answer can be JSON or CSV, not XML. Services that need a `POST`,
  such as GraphQL, don't work. Neither do those where a person has to sign in with a browser.
- Lists and objects inside a row become JSON text, which `->>` takes apart.

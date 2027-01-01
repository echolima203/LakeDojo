# Guide

How each part of LakeDojo works. [Connections](connections.md) and [Shifu](shifu.md) have pages of
their own.

- [Roles and access](#roles-and-access)
- [Workspaces](#workspaces)
- [Sample data](#sample-data)
- [Notebooks](#notebooks)
- [Search](#search)
- [Dashboards](#dashboards)
- [Apps](#apps)
- [Jobs](#jobs)
- [Alerts](#alerts)
- [Git folders](#git-folders)
- [API](#api)
- [Older versions of a table](#older-versions-of-a-table)
- [Backups](#backups)
- [Status](#status)
- [Podman](#podman)

## Roles and access

| Role | Can |
| --- | --- |
| Viewer | Look at shared items, query shared tables |
| Editor | Also create and change items |
| Admin | Also manage people and settings |

Tables and files live in schemas. The person who creates a schema owns it, and
chooses who can read or change what is in it. Other people don't see it at all.
Admins see every schema.

When someone is removed from a workspace, made a viewer or switched off, what runs for them
at that moment is stopped: queries, cells, jobs, answers of Shifu and the Python of their notebooks.

Passwords need 10 characters, and the ones that guessers try first are refused. After 5 wrong
passwords for an account from one place, that place waits a minute. Right passwords never count.
If your own proxy stands in front of LakeDojo, put its address in `.env` as
`LAKEDOJO_PROXY_ADDRESS`, so that LakeDojo can tell visitors apart.

Saved queries and notebooks are private too, until their owner shares them.
Sharing gives people the text, not the results: each person runs it with their
own access to the tables. A query stops after 10 minutes, and one in a job after 24 hours; set
`LAKEDOJO_QUERY_MINUTES` and `LAKEDOJO_JOB_HOURS` to change that.

## Single sign-on

People can sign in at your company's own sign-in page instead of with a password for LakeDojo. It
works with every identity provider that speaks OpenID Connect, such as Microsoft Entra ID, Google,
Okta and Keycloak. SAML is not supported. An admin sets it up under **Single sign-on**:

1. At the identity provider, add LakeDojo as a web application. Give it the redirect address that
   the page shows, which ends in `/api/sso/callback`. Most providers want LakeDojo to be reached over
   HTTPS for that, except on `localhost`.
2. Enter the issuer address, the client ID and the client secret that the provider gave you. The
   secret is stored encrypted and never shown again.
   - Microsoft Entra ID: `https://login.microsoftonline.com/<tenant ID>/v2.0`. Use the address of your
     own tenant, not `common`.
   - Google: `https://accounts.google.com`
   - Okta: `https://<your company>.okta.com`
3. Press **Test and turn on** and sign in at the provider yourself. Only when that works is single
   sign-on on, so a mistake in the settings locks nobody out. A failed test says what went wrong.

Who gets in:

- By default only people who already have an account here. LakeDojo finds it by the email address
  that the provider sends. Under **Users** you can then add someone without a password.
- Or everyone whom the provider lets in, as in Databricks: LakeDojo makes an account at the first
  sign-in, in the workspace and with the role that you choose. You can limit this to your email
  domains. With Google, always do that, or anyone with a Google account may get in.
- After the first sign-in an account belongs to that person at the provider, not to the address. If
  the company later gives the address to someone else, that person does not get the account.

Passwords: you choose whether everyone keeps theirs, or only the admins of LakeDojo. Admins always
keep their passwords, so that trouble at the provider locks nobody out.

Good to know: LakeDojo asks the provider only when someone signs in. Someone who left the company
stays signed in for up to 14 days, and their API tokens keep working, until you turn their account
off under **Users**. Signing out of LakeDojo does not sign out at the provider.

## Workspaces

One LakeDojo can hold several workspaces, for teams or projects that should not see each
other's work. A new installation has one, called Main. The list at the top of the menu shows
where you are and switches to another one. Each browser tab keeps its own.

- Each workspace has its own members, folders, queries, notebooks, dashboards, apps, jobs,
  alerts, API tokens and chats with Shifu. Sharing something reaches only people of the same
  workspace.
- The catalog is one for all workspaces, so a table is never copied. An admin chooses per
  workspace which schemas and connections it can reach, on the page of the workspace. What
  is closed there can't be reached from that workspace by anyone, also not by admins, and
  not through a view. What is open still needs the usual rights on the schema.
- Someone is a viewer, an editor or an admin of each workspace they are in. The admin of a
  workspace chooses its members and can rename it, and nothing more.
- An admin of LakeDojo is in every workspace, makes and removes workspaces, makes accounts
  and keeps the settings: Shifu, AI models, packages, email, backups, status and costs are
  the same for all workspaces.

When someone leaves a workspace, what they made stays there. Their jobs and alerts in it
fail with a message until they are back, and their tokens and deployed apps of that workspace
stop reading tables. Removing a workspace deletes everything that was made in it. The tables
stay, because they belong to the catalog.

A link to something in another workspace says so in its address (`?workspace=3`), and opens
there if you are a member.

## Sample data

No data at hand? "Sample data" in the catalog adds free public tables with one click: CO₂
emissions by country, airports, weather and penguins. LakeDojo downloads them from GitHub.
Each table keeps its source and license in its description.

## Notebooks

A notebook has SQL, Python, Rust and text cells. The result of a SQL cell is ready in
Python as a pandas DataFrame, under the name shown on the cell. Python gets the
first 1,000,000 rows.

Python and Rust run in a container without any network, so code in a notebook can't
reach the database or the stored files. LakeDojo passes on the calls to
[web addresses](#web-addresses) that an admin allows. Each person's code runs as
its own system user and can't see anyone else's. This means that:

- Files that Python or Rust writes are temporary. To keep data, use `CREATE TABLE` in a
  SQL cell.
- Variables are forgotten after 30 minutes without use, and when someone has
  more than 3 notebooks running.

Each running notebook can use 2 GB of memory, and all of them together 4 GB. Set
`LAKEDOJO_NOTEBOOK_USER_MB` and `LAKEDOJO_NOTEBOOK_MEMORY` (such as `8g`) to
change that.

The files that cells write next to the notebook (not tables) are only there while
the notebook runs, and everyone's share 1 GB. One person's running notebooks may
use 300 MB of it together. Above that LakeDojo stops their Python and Rust, removes
those files and says so in the cell. Set `LAKEDOJO_NOTEBOOK_DISK_MB` in `.env` to
change it. Keep data in tables.

These limits count the files that folders show. They keep one notebook or app from filling
the shared room by accident. Someone who signs in and means to can still get around them,
for example with a file that is deleted while a program keeps it open, until their programs
end. Give accounts only to people you trust with the machine's disk.

### Web addresses

Python can call an API or load a file from the web, with requests, pandas and most other libraries:

```python
import requests

reply = requests.get(
    "https://api.open-meteo.com/v1/forecast",
    params={"latitude": 50.85, "longitude": 4.35, "current": "temperature_2m"},
    timeout=30,
)
reply.raise_for_status()
reply.json()["current"]
```

An admin chooses on the page **Packages and web** what notebooks can call, and what
[apps](#web-addresses-in-apps) can: only the sites on a list,
every public site, or nothing. At first the list is empty. When a cell asks for a site that is not on it, the cell
fails and says so, and an admin can allow that site with a button right under the cell.

- The choice is for everyone's notebooks, and for jobs. Whoever writes a notebook that you run can send what
  you can read to an allowed site, so only add sites that you trust.
- Private networks and LakeDojo's own services always stay closed. For a database or an API inside your
  company, use a [connection](connections.md).
- Don't write a key for an API in a cell, because everyone who can read the notebook sees it. A
  [web API connection](connections.md#web-apis) keeps it encrypted.
- aiohttp only works with `trust_env=True`. Rust cells can't call web addresses.

### More Python packages

duckdb, matplotlib, numpy, pandas, plotly, pyarrow, scikit-learn, scipy and seaborn are included.
Charts of Plotly react to the mouse, and its maps of countries work without the internet.
For another one, start a Python cell with a line such as:

```
%pip install lightgbm altair==6.4.0
```

As in Databricks, the packages are for that notebook only, and every person who runs the
notebook gets their own. They stay until Python restarts, so keep the line in the first cell. A
job runs that cell too and gets the same packages. Give a version when it matters.

The notebook still has no network. LakeDojo's server asks PyPI which packages are needed
and downloads them, and the notebook container unpacks them. Only the names of the packages leave
your computer. Two limits follow from this:

- Only packages from PyPI, by name, and only those that come ready-built for Linux and
  this version of Python. Most do. Web addresses, Git and files don't work.
- The packages of one notebook can take 1 GB. Set `LAKEDOJO_PACKAGES_MB` to change that. A
  download can be 1 GB too, so PyTorch and TensorFlow don't fit.

An admin can allow only certain packages, or none, on the page **Packages and web**.

### Rust cells

A Rust cell reads the result of a SQL cell by its name, and shows the last
expression:

```rust
let orders = lakedojo::result("df")?;
let amounts = orders.column::<f64>("amount")?;
lakedojo::Table::new().with("total", [amounts.iter().sum::<f64>()])
```

`column` also gives `i64`, `bool`, `String`, `NaiveDate` and `NaiveDateTime`, or
an `Option` of these when values can be missing. `lakedojo::chart(600, 400, |area|
{ ... })` draws a chart with plotters. These crates are included: chrono,
itertools, ndarray, plotters, rand, rayon, regex, serde and serde_json. To add
one, change `notebooks/rust/evcxr.toml` and `notebooks/rust/crates.lock`, and
update LakeDojo.

The first Rust cell of a notebook takes up to half a minute, and later ones about
a second. Rust makes the first installation several minutes longer and takes
about 2 GB of disk. To leave it out, put `LAKEDOJO_NOTEBOOKS=python` in `.env`.

### Download and import

The download button of a notebook gives a Jupyter file (`.ipynb`), without results. "Import" on the
Notebooks page takes such a file, one from Jupyter, or one that Databricks exported as "IPython notebook" or
"Source file". SQL, Python and text cells come along. Cells in Scala, R or shell become text, and
LakeDojo says so. Code that uses Spark or `dbutils` has to be changed, because LakeDojo has neither.

## AI models

With `ai_query` you ask an AI model something, about one text or about every row of a table. An admin first adds
one or more models on the page **AI models**: Claude, or any service that works like OpenAI's chat completions,
such as a model on your own computer. The model that Shifu uses can be added with one click. The keys stay on
LakeDojo's server. Notebooks never see them.

```sql
SELECT message, ai_query('haiku', 'Is this a complaint? Answer yes or no: ' || message) AS complaint
FROM shop.messages
LIMIT 10
```

```python
df["complaint"] = ai_query("haiku", "Is this a complaint? Answer yes or no: " + df["message"])
```

- **Your text goes to the company behind the model**, with the values that you put in it.
- **Each different text is one question, and each question costs money.** LakeDojo counts them before it sends any.
  Above 20 questions it says how many there are and waits for your yes: with a button for SQL, and with
  `at_most=…` in Python. One query or cell can ask at most 1,000 questions, also in a job. An admin can change
  both numbers.
- To count, LakeDojo first runs a SQL query with empty answers. A filter on an answer, or a question that uses the
  answer of another one, can make the real number different. It never goes above what you agreed to.
- To keep the answers, save them with `CREATE TABLE … AS SELECT`. Views, dashboards, alerts and `UPDATE` can't
  use `ai_query`, because they would pay for the same answers again and again.
- When a query fails or is stopped halfway, its answers are kept for an hour. Run the same query again to go on.
- When a model declines a question, the answer is empty. The line under the result says how many.
- The page **Costs** shows the tokens and costs apart from those of Shifu.

## Search

"Search" at the top, or Ctrl + K (⌘ + K on a Mac), finds everything you can open by its
name: tables, queries, notebooks, dashboards, jobs, schemas, folders, files and
connections. It doesn't look inside them.

## Dashboards

A dashboard shows counters, charts, maps and tables on one page. For each of them, choose a table or
view and its fields: what the bars are for, the values, and how to combine them (sum, average, lowest,
highest, number of rows). Tables of connected databases are in the list too. LakeDojo writes the SQL,
and "Write SQL" shows it, to change it or to write your own.

Filters are a list, a period or a text. With "Choose fields", a filter works on the column that you
choose for it. In your own SQL, use its name with a `$`:

```sql
SELECT city, sum(amount) AS revenue
FROM sales.orders
WHERE ($city IS NULL OR city = $city) AND day BETWEEN $period_from AND $period_to
GROUP BY city
```

- Results are kept for up to an hour, so a dashboard opens fast. "Refresh" runs all queries
  again, for everyone.
- When you share a dashboard, you choose whose access counts. At first people see a chart only if they
  can read every table in its query. With "My access to the tables", LakeDojo reads the tables
  with the access of the owner, only for the queries of this dashboard. When someone else changes a query, its
  chart works like before for the others until the owner approves it.
- "Email" sends the dashboard at the times you choose, to people in LakeDojo who can open it. Each person
  gets the charts as tables and bars, with the data that this person may see. Everyone can stop it for
  themselves. An admin has to set up email first.
- A chart uses the first 1,000 rows of its query, so group the rows.
- The charts are bars (also stacked or horizontal), line, area, bars with a line, donut, pie, map,
  scatter, histogram, heatmap and pivot table. The result of a cell in a notebook, of a query in
  the SQL editor and of a question to Shifu can be shown in the same ways, with "Show as" under it.
  A pandas DataFrame at the end of a Python cell can too, so a map needs no library.
- A map colors countries, found by their name in seven languages or their ISO code, or shows points
  from a latitude and a longitude. "Choose columns" has a choice to write the values on it. It lists the countries that it didn't find. The shapes are part of
  LakeDojo, so nothing is loaded from the internet. They come from Natural Earth (public domain),
  which draws borders by who controls an area. `web/maps/make_world.py` makes the file.

## Apps

An app is a small program with its own page, for people who should look at something, fill in a
form or calculate something, without seeing SQL. Make one on the "Apps" page, or press "Try the CO₂
example". There are two kinds:

- **Streamlit**: only Python. `app.py` imports `streamlit`.
- **Own page**: `index.html` with your own styles and scripts, and optionally `app.py` with a
  [FastAPI](https://fastapi.tiangolo.com) program called `app` that answers what the page asks. Use
  addresses such as `notes`, not `/notes`.

"Deploy" puts the app online for you and for the people you share it with. They open it in LakeDojo with
their own account. What you change later is only online after you deploy again. When the new version
doesn't start, the one from before stays.

The button with the arrow opens only the app, in a new tab. "Share" has that link to give to people.

In `app.py`:

```python
import lakedojo

# A SELECT, as a pandas DataFrame. Give what people type as a value, never inside the SQL
frame = lakedojo.sql("SELECT * FROM sales.orders WHERE country = $country", country="France")

# The app's own SQLite database, for what people write
notes = lakedojo.database()
notes.execute("CREATE TABLE IF NOT EXISTS notes (text, person)")

# Who has the app open. With FastAPI: lakedojo.person(request)
lakedojo.person().name
```

- **An app reads tables with the rights of the person who deployed it.** So everyone who can open it sees
  what it shows, also without access to the tables. An app can't change tables.
- Country maps of Plotly work in Streamlit without the internet. Maps with streets need
  [web addresses](#web-addresses-in-apps).
- For more packages from PyPI, add a file `requirements.txt` with a name on each line. The limits of an admin
  on the page “Packages and web” count here too.
- What an app stores is in the backups. Deploying again keeps it, and deleting the app moves it to the trash with it.
- An app starts when someone opens it and stops after 30 minutes without use. At most 8 run at the
  same time. Then the one that wasn't used for the longest time makes room. To change this, put
  `LAKEDOJO_APP_IDLE_MINUTES`, `LAKEDOJO_APPS_RUNNING`, `LAKEDOJO_APP_MB` (memory of one app, 1536) or
  `LAKEDOJO_APPS_MEMORY` (of all together, `3g`) in `.env`.
- What an app stores, with the files it writes while it runs, may take 500 MB. Above that LakeDojo
  stops the app and says why in its log and when someone opens it. Nothing it stores is removed.
  Under “Log” on the app's page, everyone who may change the app sees how much it stores and can
  clear it, after which it starts again. An admin can give all apps more room with
  `LAKEDOJO_APP_DISK_MB` in `.env`.
- Apps run in their own container, each as its own system user. For the browser an app is another
  site, so its page can't use the account of the person who looks at it.

### Web addresses in apps

Each app has a switch **Internet access**, above its files where you edit it. It is off at first. Whoever may
change the app can turn it on or off, and like a change of the files it counts after a deploy.

Which sites the apps with internet access can use is for an admin to choose, on the page **Packages and web** under
“Web addresses for apps”, apart from the choice for notebooks: only the sites on a list, every public site, or
nothing. At first the list is empty. A change there counts at once, also for apps that run already.

- **The Python of an app** can call an API or load a file, as in a [notebook](#web-addresses). When a site is
  not allowed, the call fails and says so. The site is then under “Log” on the page where you edit the app, and
  an admin can allow it there with a button. Private networks and LakeDojo's own services always stay closed.
- **The page of an app** can load scripts, fonts, pictures and data from the same sites, with https. This happens in
  the browser of the person who looks, so a blocked site only shows in the browser's console and not under “Log”.
  Reload the app after a change.
- Maps with streets, such as `st.map` and Plotly's `scatter_map`, need `*.cartocdn.com`.
- An app reads tables with the rights of the person who deployed it, and it can send what it reads, and what
  people type in it, to an allowed site. So only allow sites that you trust.
- Don't write a key for an API in an app, because everyone who can open the app can read its code.
  A [web API connection](connections.md#web-apis) keeps the key encrypted and gives tables that the app can read.

## Jobs

A job runs saved queries and notebooks one after another: every hour, day, week or
month, or when you start it. To run a Python script or a Rust program, put it in a
notebook. When a step fails, the job stops there. Each run shows its status, how
long it took, and what every step showed. The last 20 runs keep their results.

A step can also send a finished table to PostgreSQL or Supabase, for an app that reads it there. See
[Send tables](connections.md#send-tables-to-postgresql-or-supabase).

A job runs with your access to the tables, and only you see it. If someone else
changed a notebook or query that your job uses, the job stops until you looked at
the change and saved the job again. To fill the same table each time, use `CREATE
OR REPLACE TABLE ... AS SELECT`. Readers see all of the old rows or all of the new
ones, unless its columns changed.

A job can also run the newest version from Git: whatever is in the branch of your Git folder when it
starts. What you did not commit does not run, and your files stay as they are. A step that sends a table is not in Git and runs as you saved it. Each run shows its commit.
Everyone who can push to that branch can then change what runs with your access.

Jobs only run while LakeDojo runs. After a break, a job that was missed runs once.

When a job fails, its owner sees it under Notifications, and can choose for each job to also get an
email or to send it to a channel. An admin sets up the mail server and the channels (Slack, Microsoft
Teams, or any address that takes JSON) on the page "Email and channels".

## Alerts

An alert looks at one number on a schedule, such as the lowest stock, and tells you when it crosses
a limit. It is a `SELECT`, a limit and a schedule, from every 5 minutes to every month. You hear of it once when it
goes off, and not at every check. It also tells you when it can't check the number any more. An alert
reads with your access to the tables, and only you see it.

A channel gets the name, the value of an alert and a link. An error message can quote a value from a
table, so it only goes to the owner. The addresses of channels and the password of the mail server are
encrypted, like the passwords of connections.

## Git folders

A Git folder in the workspace follows a branch of a repository on GitHub, GitLab or any
other server with HTTPS. Queries are `.sql` files there and notebooks are Jupyter files
(`.ipynb`), so GitHub shows them. Dashboards are `.dashboard.json` files. Everything else in the
repository stays as it is, and is not shown in LakeDojo.

- **Pull** takes over what is new. When you and someone else changed the same file, you
  choose which one to keep.
- **Commit** pushes the files you choose, to the same branch or to a new one. What the cells
  showed is never included. The commit carries your name and email address.
- **Pull request** asks on GitHub to bring your branch into the main one. For GitLab and Bitbucket
  you get a link to the page that does it. The token also needs "Pull requests: read and write".
- Click the name of the branch to follow another one. What you did not commit stays.

A private repository, and every push, needs an access token. It is stored encrypted, like
the passwords of connections. A Git folder is personal: other people add the same
repository to their own workspace. Files over 2 MB and repositories over 200 MB are left out.

The repository must be on the public internet. For a Git server on your own network, set
`LAKEDOJO_GIT_ALLOW_INSIDE=true`. That lets every editor reach any address of that network
through a Git folder, so only do it where you trust them with that.

## API

Your own programs can run SQL and start jobs. Make a token on the "API tokens" page (at the
top right), then:

```sh
curl http://localhost:8080/api/v1/sql \
  -H "Authorization: Bearer $LAKEDOJO_TOKEN" -H "Content-Type: application/json" \
  -d '{"sql": "SELECT count(*) FROM sales.orders WHERE city = $city", "values": {"city": "Paris"}}'
```

- `POST /api/v1/sql` runs one statement and gives up to 1,000 rows. A mistake in the SQL
  comes back as `"status": "failed"` with an `error`.
- `GET /api/v1/jobs` lists your jobs, `POST /api/v1/jobs/{job}/runs` starts one, and
  `GET /api/v1/jobs/{job}/runs/{run}` shows how it is going.

A token has the rights of the person who made it, or can only read. Only its hash is stored.
Tokens keep working when you change your own password. They end when an admin gives the account
a new password or switches it off, and when you leave the workspace they were made in.
The other addresses under `/api` are for LakeDojo's own pages and can change at any time.

## SQL from Databricks

The SQL is that of [DuckDB](https://duckdb.org/docs/stable/sql/introduction), and most of what you know from
Databricks works as well, in the SQL editor, SQL cells, jobs and the API:

```sql
CREATE TABLE sales.customers (id BIGINT, name STRING, since DATE) COMMENT 'One row per customer';

MERGE INTO sales.customers t
USING sales.new_customers s ON t.id = s.id
WHEN MATCHED THEN UPDATE SET *
WHEN NOT MATCHED THEN INSERT *;

SELECT date_format(since, 'yyyy-MM') AS month, count(*) FROM sales.customers GROUP BY ALL
```

- **Tables**: `CREATE TABLE` with columns, `ALTER TABLE` (add, rename and drop columns, change a type, rename the
  table), `MERGE INTO`, `TRUNCATE TABLE`, `INSERT`, `UPDATE`, `DELETE`, `DROP TABLE` and `UNDROP TABLE`.
- **Older versions**: `DESCRIBE HISTORY`, `RESTORE TABLE` and `VERSION AS OF`.
- **Looking around**: `SHOW SCHEMAS`, `SHOW TABLES`, `SHOW COLUMNS`, `DESCRIBE`, `EXPLAIN` and
  `information_schema`. You see only what you have access to.
- **Several statements** run one after the other, with `;` between them. The page shows the result of the last
  one. When one fails, the ones before it stay done. `USE schema` counts for the statements after it.
- **Functions** that only Databricks has are translated, such as `date_format`, `datediff`, `nvl` and `collect_list`.
  A function that DuckDB also has does what it does in DuckDB. Lists count from 1, as `list[1]`.
- LakeDojo's tables have no primary keys, partitions or table properties. It leaves those parts out and says so.
- `OPTIMIZE`, `VACUUM`, `GRANT` and streaming are not there. Access is on the page of a schema.

## Trash and earlier versions

What you delete goes to the trash for 30 days: tables, views, queries, notebooks, dashboards and apps. Open it from
"Trash" on the Workspace or Catalog page. A table comes back with its earlier versions. `UNDROP TABLE sales.orders` does
the same in SQL. Everyone who may change a schema sees its deleted tables. Files and schemas don't go to the
trash. `LAKEDOJO_TRASH_DAYS` in `.env` changes the 30 days.

LakeDojo also keeps the last 100 versions of each query, notebook, dashboard and app. The button with the clock shows
what changed since then, and "Restore this version" brings it back.

## Views

A view is a SELECT with a name. It holds no copy: it runs each time someone reads it, so it always shows
the rows as they are now. Make one in the SQL editor or in a SQL cell:

```sql
CREATE OR REPLACE VIEW sales.big_orders AS
SELECT * FROM sales.orders WHERE amount > 1000
```

- Use it wherever a table can be: in SQL, notebooks, dashboards, alerts and apps, and with Shifu. It can
  read other views and tables of connected databases too. `DROP VIEW` deletes it.
- It reads with the rights of the person who made it, as in Databricks. So everyone who can read the schema
  of the view sees its rows, also without access to the tables behind it. Think of that before you put a
  view in a schema that others can open.
- Whoever replaces a view becomes its maker. When its maker loses access to a table behind it, or their
  account is switched off, the view stops working until someone else replaces it.
- For people who can't read the tables behind it, LakeDojo first works out the whole view and then the rest
  of the query. That can be slower on large tables.

## Older versions of a table

Every change to a table keeps the version before it. "History" on the page of a table shows who
changed it and when. You can look at the rows of a version, restore it, or read it in SQL:

```sql
SELECT * FROM sales.orders AT (TIMESTAMP => TIMESTAMP '2026-12-01 09:00')
```

LakeDojo keeps all versions until an admin sets a limit at the bottom of the "Backups" page. A
backup has only the newest version of a table.

## Backups

An admin makes backups on the "Backups" page, by hand or every night. A backup is one zip file
with everything: tables, files, notebooks, queries, dashboards, apps and what they store, jobs,
people and settings. Only
the earlier versions of tables and the packages that people added with `%pip install` are left out.

- **Keep some of them somewhere else.** They are in the Docker volume `backups`, on the same
  computer as LakeDojo. Download them, or let LakeDojo write them in a folder that you already
  back up: `LAKEDOJO_BACKUPS=/path/to/folder docker compose up -d --wait`. On Linux that folder must
  belong to the user 10001.
- **Anyone who has the file can read what is in it**, also private queries. The passwords of
  connections and the API keys in it are encrypted.
- **Restoring replaces everything**, for everyone. LakeDojo first checks the file and makes a backup
  of how it is now. When something goes wrong, it puts everything back as it was.
- **To move to another computer**, set a password for backups first, because only that brings the
  passwords of connections and the API keys along. Then install LakeDojo there, upload the backup
  and restore it. It works with the same version of LakeDojo or a newer one.

## Status

Admins see on the Status page whether the database, the storage, the notebooks and the apps
answer, how much memory and disk space is left, and what runs now. They can stop what takes too
long there. The page shows whose a query, job, notebook or app is, but not what is in it.

## Query log

An admin can turn on a log of every query on the "Query log" page. It is off in a new installation. The log
says who ran a query, when, in which workspace, from where (the SQL editor, a notebook, a dashboard, an app, a
job, an alert, Shifu or the API), how long it took and how it ended.

- **Private queries stay private.** Their SQL is never written in the log, and neither are the errors. Only the
  SQL of a saved query that everyone in its workspace could read when it ran is there.
- The person is the one whose rights the query used. For an app that is who deployed it, and for a job or an
  alert its owner.
- A dashboard that shows a saved result runs no query. Looking at a table or a view in the Catalog is not in the
  log, and neither is what Python and Rust cells do with the data.
- The log keeps a query for 90 days, also after an admin turns it off. It is in the backups too.

## Podman

[Podman](https://podman.io) can take the place of Docker. You also need
[Docker Compose](https://github.com/docker/compose/releases), which is free for everyone too. On Linux, tell
Compose to use Podman, and then follow the README:

```sh
systemctl --user start podman.socket
export DOCKER_HOST=unix://$XDG_RUNTIME_DIR/podman/podman.sock
docker compose up -d --wait
```

Every change of LakeDojo is installed this way too, without Rust cells, and the checks that notebooks and apps
can't get out of their containers run there. LakeDojo was not yet tried with Podman on a Mac or on Windows.

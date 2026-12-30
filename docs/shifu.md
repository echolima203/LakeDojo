# Shifu

Shifu answers questions about your tables with SQL, and writes, explains and
fixes SQL, Python and Rust in the SQL editor and in notebooks. It uses the
[Claude API](https://platform.claude.com/docs) with your own API key. An admin
enters the key on the Shifu page. Anthropic bills that account for each
question, so set a spending limit in the Claude Console.

Shifu can also use another model, through any service that works like OpenAI's chat
completions, or a model on your own computer with a program such as Ollama. An admin
chooses it in Shifu's settings, with an address, the name of the model and a key. For Ollama
on the same computer the address is `http://host.docker.internal:11434/v1`, without a key.

- The model must be able to use tools. LakeDojo checks that when you save the settings.
- Free services often use what you send to improve their products, and allow few questions a
  minute. NVIDIA's free endpoint does both, so use it with sample data only.
- Give a local model room for at least 32,000 tokens (`OLLAMA_CONTEXT_LENGTH` in Ollama).
  With less it silently forgets the start of what it is told.
- Shifu was made and tested with Claude. Small models often make mistakes, so check them
  with the test on the "Quality" page of Shifu.
- PDF files don't work, and pictures only when the model can see them.
- On the Costs page the price is not known. Only the tokens are counted.

"Ask Shifu" at the top of every page opens Shifu beside it. Shifu knows which table,
dashboard, job or run is open, and the chat goes on when you walk to another page. A
notebook has a chat of its own. LakeDojo tries each cell that Shifu proposes there before you see it:
it prepares the query, and looks whether the chart fits and the names exist. An answer goes on when you leave the page. The button at the
top shows when Shifu is still working, and when an answer is ready.

Under "Instructions, skills and memory" on the Shifu page, people say what Shifu should always keep
in mind, and teach it how to do something step by step. Admins can do that for everyone,
and others for themselves. Shifu uses a skill when it fits, or when you choose it with `/`.
The skill "Create a presentation" is there from the start: Shifu proposes an outline, and
when you accept it, LakeDojo makes a PowerPoint file. LakeDojo reads your tables again for
its charts and numbers. The query of each slide is in its notes.

Shifu also has a memory for facts and wishes that count in every chat. Say "Remember that our year
starts in April", or let Shifu suggest something. A card shows the text, and nothing is saved before
you click. Your own memories are only for you, and admins can't see them. An admin can also save one for
everyone. LakeDojo then warns when the text has values out of a result in that chat, because everyone can
read it. The same page shows all of them, to change or delete.

Agreed metrics, in the Catalog, say how a number such as revenue is calculated here. An admin
gives each one a name, a meaning and a `SELECT`, and LakeDojo tries it when it is saved. Shifu uses
that SQL when a question is about the metric. People see only the metrics whose tables they can read.

Admins see on the Costs page what Shifu costs, by day, person and model. It is an
estimate from the tokens in each answer and Anthropic's list prices, which are in
`server/lakedojo/costs.py`. The Claude Console has the real bill.

What Shifu can do is limited by LakeDojo, not by instructions to Claude:

- On its own it can only read. LakeDojo refuses anything other than a `SELECT`.
- It can propose to create, change or delete a table. LakeDojo reads the statement itself and shows the
  table, how many rows it is about, and a warning when data is lost. Nothing runs until the person
  clicks, and then with that person's rights. If the table changed in the meantime, the person sees the
  new numbers first. Everything can be undone in the chat until the table changes again, except
  replacing it with other columns. A deleted table can also come back from the trash.
- Beside a notebook it can propose new or changed cells. They are shown in the
  notebook, and nothing changes or runs until the person accepts them.
- It can propose a new app, and beside the files of an app it can propose changes. Nobody
  else sees them before a person accepts them and deploys the app.
- It reads with the rights of the person who asks, and only the tables chosen
  for the chat.
- It can propose to remember something. Only a click of the person saves it, so text in a table, a file or
  a page can't do that.
- Instructions, skills and memories are only text for Claude, so they never give it more rights.
- A presentation is made only after the person accepts it, with that person's rights.
- Every query it runs is shown, and is in that person's history.
- Chats are private, and so are their files. Admins can't open them either, and the Costs
  page shows only amounts.

What is sent to Anthropic, or to the service that an admin chose instead:

- The questions, the names and descriptions of schemas, tables and columns, and
  the number of rows in a result.
- The code in the SQL editor, or all the cells of the notebook, and the error
  messages, when someone asks Shifu there. An error message can quote a value
  from a table. Of the results in a notebook only the columns and the number of rows are sent. Beside an app: its files, and the
  error that is shown there.
- Beside another page: what the page is about, such as the columns of a table, the SQL
  of a dashboard, or the error messages of a job. The rows on the page are not sent.
- The instructions and the list of skills, and the steps of a skill that it uses.
- What it remembers for this person and for everyone.
- The agreed metrics that the person can see, with their SQL.
- The approved examples that look like the question, with their SQL.
- Files that someone attaches to a question: PDF files, images and text, such as code or a
  log. The whole file is sent, and again with each later question in that chat. A CSV or
  Excel file becomes a table instead. An admin can turn files off.
- The first 50 rows of each result, only if an admin turns on "Send values from
  tables to Claude". This is off at first.

Claude Opus 5.6 is used unless you choose another model. Anthropic keeps
requests to it for 30 days. The API key is stored in LakeDojo's database, and is
never shown again.

## Are the answers correct?

Under each answer you can press "Correct" or "Not correct". Admins see only how many of each there are, by
model. They see an answer when the person who got it chooses "Show it to the admins": the question, the last SQL, a
note and the name of the person, but not the result.

Admins have a page "Quality" for this, from the Shifu page:

- **Test with 20 questions.** Shifu gets fixed questions about made-up tables, and LakeDojo compares its answers
  with the right ones. Do this after choosing another model. It uses the key and model of Shifu's settings, so the
  service bills these questions as usual. LakeDojo makes a schema `shifu_test` for it and deletes it at the end. The
  same test for the command line is `tests/shifu_questions/run.py`, and `notebook.py` beside it has one long
  conversation beside a notebook.
- **Approved examples.** A question with SQL that an admin checked. LakeDojo sends the ones that look like a new
  question together with it, five at most, and only to a person who can read their tables. Shifu builds on them.

## How much Shifu sends

A model remembers nothing between two requests. So each request has everything again: Shifu's rules and tools, the
names of your tables, the notebook that is open, and the chat so far. One question usually takes two to four
requests, because Shifu looks up columns or runs a query before it answers.

- With Claude, the rules and the earlier questions come from Claude's cache, at a small part of the price, when
  you ask again within five minutes. The page **Costs** shows how much was read from the cache.
- Another model only gets the rules that matter now. For example, those for connected databases are left out when
  there are none. Of older questions in a chat it only gets what was asked and answered.
- Start a new chat for a new subject. That is the easiest way to send less.

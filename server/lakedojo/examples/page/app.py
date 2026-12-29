from fastapi import FastAPI, Request
from pydantic import BaseModel

import lakedojo

app = FastAPI()

# The database of this app. What people write goes here, because an app can't change the tables of LakeDojo.
notes = lakedojo.database()
notes.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text, person)")


class Note(BaseModel):
    text: str


@app.get("/visits")
def visits():
    # Reads tables with the rights of the person who deploys this app. Try: SELECT * FROM schema.table
    frame = lakedojo.sql(
        "SELECT * FROM (VALUES ('Monday', 12), ('Tuesday', 30), ('Wednesday', 21)) AS example(day, visits)"
    )
    return frame.to_dict("records")


@app.get("/notes")
def show():
    return [dict(row) for row in notes.execute("SELECT text, person FROM notes ORDER BY id DESC LIMIT 50")]


@app.post("/notes")
def add(note: Note, request: Request):
    notes.execute(
        "INSERT INTO notes (text, person) VALUES (?, ?)", [note.text, lakedojo.person(request).name]
    )

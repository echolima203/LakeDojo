// The addresses are relative: "notes" and not "/notes". Otherwise they don't reach app.py.

async function showVisits() {
  const rows = await (await fetch("visits")).json();
  document.getElementById("visits").replaceChildren(
    ...rows.map(({ day, visits }) => {
      const row = document.createElement("tr");
      row.insertCell().textContent = day;
      row.insertCell().textContent = visits;
      return row;
    }),
  );
}

async function showNotes() {
  const notes = await (await fetch("notes")).json();
  document.getElementById("notes").replaceChildren(
    ...notes.map(({ text, person }) => {
      const item = document.createElement("li");
      // textContent, so that nobody can put a script in a note.
      item.textContent = `${text} (${person})`;
      return item;
    }),
  );
}

document.getElementById("new").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  await fetch("notes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: form.text.value }),
  });
  form.reset();
  showNotes();
});

showVisits();
showNotes();

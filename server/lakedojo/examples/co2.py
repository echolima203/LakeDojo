import plotly.express as px
import streamlit as st

import lakedojo

st.set_page_config(page_title="CO₂ by country", layout="wide")

TABLE = "samples.co2"


# Everyone who opens the app shares these answers for an hour.
@st.cache_data(ttl=3600)
def read(query, **values):
    return lakedojo.sql(query, **values)


st.title("CO₂ by country")
countries = read(f"SELECT DISTINCT country FROM {TABLE} WHERE iso_code IS NOT NULL ORDER BY country")
years = read(f"SELECT min(year) AS first, max(year) AS last FROM {TABLE}").iloc[0]

left, right = st.columns([2, 1])
names = list(countries["country"])
first = [name for name in ("Belgium", "France", "Germany") if name in names]
chosen = left.multiselect("Countries", names, default=first)
measures = {"Total, in million tonnes": "co2", "Per person, in tonnes": "co2_per_capita"}
label = right.radio("Show", list(measures), horizontal=True)
measure = measures[label]

if chosen:
    # The names are values, so they never become part of the SQL.
    lines = read(
        f"""SELECT country, year, {measure} AS value FROM {TABLE}
            WHERE list_contains(string_split($chosen, '|'), country) AND year >= 1900
            ORDER BY year""",
        chosen="|".join(chosen),
    )
    figure = px.line(
        lines, x="year", y="value", color="country", labels={"value": label, "year": "", "country": ""}
    )
    figure.update_layout(hovermode="x unified", margin={"t": 10, "b": 10})
    st.plotly_chart(figure)

year = st.slider("Year of the map", 1900, int(years["last"]), int(years["last"]))
shown = read(
    f"SELECT country, iso_code, {measure} AS value FROM {TABLE} WHERE year = $year AND iso_code IS NOT NULL",
    year=year,
)
figure = px.choropleth(
    shown,
    locations="iso_code",
    color="value",
    hover_name="country",
    color_continuous_scale="Blues",
    # A few very large countries would make all the others look the same.
    range_color=(0, shown["value"].quantile(0.95)),
    labels={"value": label, "iso_code": "Code"},
    projection="natural earth",
)
figure.update_geos(showframe=False, showcoastlines=False)
figure.update_traces(marker_line_color="#aaa", marker_line_width=0.5)
figure.update_layout(margin={"t": 0, "b": 0, "l": 0, "r": 0})
figure.update_coloraxes(colorbar_title=None)
st.plotly_chart(figure)
st.caption("Source: Our World in Data, from the Global Carbon Project. License: CC BY 4.0.")

# What people write stays in the database of this app, not in the tables of LakeDojo.
st.subheader("Notes")
notes = lakedojo.database()
notes.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, country, note, person, at)")

with st.form("note", clear_on_submit=True):
    country = st.selectbox("Country", chosen or names)
    note = st.text_input("Note", max_chars=500)
    if st.form_submit_button("Add note") and note.strip():
        notes.execute(
            "INSERT INTO notes (country, note, person, at) VALUES (?, ?, ?, datetime('now'))",
            [country, note.strip(), lakedojo.person().name],
        )

for row in notes.execute("SELECT * FROM notes ORDER BY id DESC LIMIT 50"):
    st.markdown(f"**{row['country']}** · {row['person']}, {row['at'][:16]} UTC")
    st.text(row["note"])

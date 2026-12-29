import streamlit as st

import lakedojo

st.title("My app")

# Reads tables with the rights of the person who deploys this app. Try your own: SELECT * FROM schema.table
least = st.slider("Show at least", 0, 50, 10)
frame = lakedojo.sql(
    """SELECT * FROM (VALUES ('Monday', 12), ('Tuesday', 30), ('Wednesday', 21), ('Thursday', 44))
       AS example(day, visits)
       WHERE visits >= $least""",
    least=least,
)
st.bar_chart(frame, x="day", y="visits", sort=False)
st.dataframe(frame, hide_index=True)
st.write(f"Hello {lakedojo.person().name}")

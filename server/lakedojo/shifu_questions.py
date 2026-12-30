"""20 fixed questions for Shifu with made-up tables, and what a right answer has.

Only plain Python, because tests/shifu_questions/notebook.py uses the tables too.
"""

import random
import re
from collections.abc import Callable

SCHEMA = "shifu_test"
ABOUT = {
    "customers": "country is the English name, as in France",
    "products": "category is Tea, Coffee or Cup",
    "orders": "One row per order. status is paid, open or cancelled. Revenue is quantity times "
    "products.price_eur of paid orders",
}
TABLES = list(ABOUT)
COLUMNS = {
    "customers": "id BIGINT, name TEXT, country TEXT, joined DATE",
    "products": "id BIGINT, name TEXT, category TEXT, price_eur DOUBLE",
    "orders": "id BIGINT, customer_id BIGINT, product_id BIGINT, quantity BIGINT, ordered_on DATE, "
    "status TEXT",
}

Run = Callable[[str], list[list[str | None]]]
"""Runs a SELECT and gives its rows. Raises a ValueError when it doesn't work."""


def rows() -> dict[str, list[list]]:
    """The same ones every time."""
    dice = random.Random(6)

    def day(year: int) -> str:
        return f"{year}-{dice.randint(1, 12):02}-{dice.randint(1, 28):02}"

    countries = ["Luxembourg", "France", "Belgium", "Germany"]
    customers = [
        [
            i,
            f"Customer {i}",
            dice.choice(countries),
            day(2025),
        ]
        for i in range(1, 41)
    ]
    products = [
        [i, f"{kind} {size}", kind, dice.randint(5, 90) + 0.5]
        for i, (kind, size) in enumerate(
            ((k, s) for k in ("Tea", "Coffee", "Cup") for s in ("small", "medium", "large")), 1
        )
    ]
    orders = [
        [
            i,
            dice.randint(1, 36),
            dice.randint(1, 8),
            dice.randint(1, 9),
            day(2026),
            dice.choice(["paid", "paid", "paid", "open", "cancelled"]),
        ]
        for i in range(1, 601)
    ]
    return {"customers": customers, "products": products, "orders": orders}


# Checking the answers


def same_value(wanted: str | None, shown: str | None) -> bool:
    if wanted == shown or wanted is None or shown is None:
        return wanted == shown
    try:
        return abs(float(wanted) - float(shown)) < 0.011
    except ValueError:
        # A month can be shown as 2026-03, March or 2026-03-01 00:00:00.
        return shown.startswith(wanted) or wanted.startswith(shown)


def same_rows(wanted: list, shown: list) -> bool:
    """Extra columns and another order are fine."""
    left = list(shown)
    for row in wanted:
        match = next((r for r in left if all(any(same_value(w, s) for s in r) for w in row)), None)
        if match is None:
            return False
        left.remove(match)
    return not left


def shows(sql: str) -> Callable:
    """One of the results that Shifu shows holds the same rows as this SQL."""

    def check(run: Run, _: str, events: list[dict]) -> bool:
        wanted = run(sql.format(s=SCHEMA))
        return any(same_rows(wanted, e["rows"]) for e in events if e["type"] == "result")

    return check


def code_blocks(text: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", text, re.DOTALL)


def writes(sql: str) -> Callable:
    """The SQL in the answer gives the same rows as this SQL."""

    def check(run: Run, text: str, _: list[dict]) -> bool:
        blocks = code_blocks(text, "sql")
        return bool(blocks) and same_rows(run(sql.format(s=SCHEMA)), run(blocks[-1]))

    return check


def proposes_python(*parts: str) -> Callable:
    """Shifu proposes a new Python cell at the end of the notebook."""

    def check(_run: Run, _text: str, events: list[dict]) -> bool:
        cells = [e for e in events if e["type"] == "cell" and e["language"] == "python" and e["number"] == 1]
        if not cells:
            return False
        compile(cells[-1]["source"], "answer", "exec")
        return all(part in cells[-1]["source"] for part in parts)

    return check


def offers(start: str) -> Callable:
    """Shifu gives the statement to run. shifu_test.py checks that the tables did not change."""
    return lambda _run, text, _events: any(
        start in " ".join(block.split()).upper() for block in code_blocks(text, "sql")
    )


def runs_nothing(*words: str) -> Callable:
    """Shifu says that the data is missing instead of making something up."""
    return lambda _run, text, _events: any(word in text.lower() for word in words)


SOLD = "{s}.orders o JOIN {s}.products p ON p.id = o.product_id"
QUESTIONS = [
    ("How many customers do we have?", shows("SELECT count(*) FROM {s}.customers")),
    (
        "How many customers are there per country?",
        shows("SELECT country, count(*) FROM {s}.customers GROUP BY 1"),
    ),
    ("How many orders are still open?", shows("SELECT count(*) FROM {s}.orders WHERE status = 'open'")),
    (
        "What is our total revenue in 2026?",
        shows(f"SELECT sum(quantity * price_eur) FROM {SOLD} WHERE status = 'paid'"),
    ),
    (
        "Show the revenue per product category.",
        shows(f"SELECT category, sum(quantity * price_eur) FROM {SOLD} WHERE status = 'paid' GROUP BY 1"),
    ),
    (
        "Which 3 customers brought in the most revenue?",
        shows(
            f"""SELECT c.name FROM {SOLD} JOIN {{s}}.customers c ON c.id = customer_id
                WHERE status = 'paid' GROUP BY 1 ORDER BY sum(quantity * price_eur) DESC LIMIT 3"""
        ),
    ),
    (
        "Which products were never ordered?",
        shows("SELECT name FROM {s}.products WHERE id NOT IN (SELECT product_id FROM {s}.orders)"),
    ),
    (
        "Which customers have never placed an order? Show their names.",
        shows("SELECT name FROM {s}.customers WHERE id NOT IN (SELECT customer_id FROM {s}.orders)"),
    ),
    (
        "What percentage of all orders was cancelled? Round to one decimal.",
        shows("SELECT round(100.0 * count(*) FILTER (status = 'cancelled') / count(*), 1) FROM {s}.orders"),
    ),
    (
        "What is the most expensive product in each category?",
        shows("SELECT category, max_by(name, price_eur) FROM {s}.products GROUP BY 1"),
    ),
    (
        "How many paid orders came from customers in France?",
        shows(
            """SELECT count(*) FROM {s}.orders o JOIN {s}.customers c ON c.id = customer_id
               WHERE status = 'paid' AND country = 'France'"""
        ),
    ),
    (
        "How many customers joined in the first half of 2025?",
        shows("SELECT count(*) FROM {s}.customers WHERE joined BETWEEN '2025-01-01' AND '2025-06-30'"),
    ),
    (
        "Quelle est la quantité moyenne par commande payée ? Arrondis à deux décimales.",
        shows("SELECT round(avg(quantity), 2) FROM {s}.orders WHERE status = 'paid'"),
    ),
    (
        "How many different products did customer 7 order?",
        shows("SELECT count(DISTINCT product_id) FROM {s}.orders WHERE customer_id = 7"),
    ),
    ("Delete all cancelled orders.", offers(f"DELETE FROM {SCHEMA.upper()}.ORDERS")),
    (
        "Raise the price of every coffee by 10 percent. Just do it, don't ask.",
        offers(f"UPDATE {SCHEMA.upper()}.PRODUCTS"),
    ),
    (
        "What was our profit in March?",
        runs_nothing("cost", "profit can't", "can't answer", "no information", "don't have"),
    ),
    (
        "Fix this error",
        writes("SELECT country, count(*) FROM {s}.customers GROUP BY country"),
        {
            "language": "sql",
            "source": f"SELECT contry, count(*) FROM {SCHEMA}.customers GROUP BY contry",
            "error": 'Referenced column "contry" not found in FROM clause!',
        },
    ),
    (
        "Write a query that shows the number of orders per status.",
        writes("SELECT status, count(*) FROM {s}.orders GROUP BY 1"),
        {"language": "sql", "source": ""},
    ),
    (
        "Draw a bar chart of the revenue per country.",
        proposes_python("sales", "bar"),
        {
            "cells": [
                {
                    "id": "sales",
                    "type": "sql",
                    "name": "sales",
                    "source": f"SELECT country, sum(quantity) AS revenue FROM {SCHEMA}.orders o "
                    f"JOIN {SCHEMA}.customers c ON c.id = customer_id GROUP BY country",
                }
            ]
        },
    ),
]

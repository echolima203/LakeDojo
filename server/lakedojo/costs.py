"""What Shifu's use of the Claude API costs, estimated from the tokens the API reports.

The same for ai_query, which people use in SQL and Python. Of other services it only knows the tokens,
not the prices.
"""

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import psycopg
from fastapi import APIRouter, HTTPException

from .api import Admin, Db

router = APIRouter(prefix="/api/costs")

log = logging.getLogger("lakedojo")

# US dollars for a million tokens: read, read from the cache, written to the cache (5 minutes), written.
# From https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-28.
# Models that are not in Shifu's settings are here because they can step in for one that is.
PRICES = {
    "claude-opus-5-6": ("4", "0.20", "5", "20"),
    "claude-opus-5-5": ("4", "0.20", "5", "20"),
    "claude-opus-5": ("5", "0.50", "6.25", "25"),
    "claude-opus-4-8": ("5", "0.50", "6.25", "25"),
    "claude-sonnet-5-6": ("2", "0.10", "2.50", "10"),
    "claude-sonnet-5-5": ("2", "0.10", "2.50", "10"),
    "claude-sonnet-5": ("2", "0.20", "2.50", "10"),
    "claude-haiku-5-5": ("0.10", "0.01", "0.125", "0.50"),
}
# Haiku costs more when all that it reads in one request passes this limit.
LONG = 100_000
LONG_PRICES = {"claude-haiku-5-5": ("0.50", "0.05", "0.625", "2.50")}


@dataclass
class Used:
    """The tokens of one request to one model."""

    model: str
    input: int
    cache_read: int
    cache_write: int
    output: int
    priced: bool = True
    """False for another service than Anthropic's."""

    @property
    def cost(self) -> Decimal | None:
        if not self.priced:
            return None
        # The API can answer with a longer name, such as one with a date.
        model = max((name for name in PRICES if self.model.startswith(name)), key=len, default=None)
        if model is None:
            log.warning("LakeDojo doesn't know the price of %s, so it uses the highest one", self.model)
            model = "claude-opus-5"
        prices = PRICES[model]
        if self.input + self.cache_read + self.cache_write > LONG:
            prices = LONG_PRICES.get(model, prices)
        tokens = (self.input, self.cache_read, self.cache_write, self.output)
        return sum(Decimal(price) * n for price, n in zip(prices, tokens, strict=True)) / 1_000_000


def record(db: psycopg.Connection, user: dict, question_id: int, usage: list[Used]) -> None:
    for used in usage:
        db.execute(
            """INSERT INTO shifu_usage (user_id, workspace_id, question_id, model, input_tokens,
                                        cache_read_tokens, cache_write_tokens, output_tokens, cost)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            [
                user["id"],
                user["workspace"],
                question_id,
                used.model,
                used.input,
                used.cache_read,
                used.cache_write,
                used.output,
            ]
            + [used.cost],
        )


# The first moment, the moment after the last one, and the step of the chart.
PERIODS = {
    "month": ("0 months", "1 month", "1 day"),
    "last-month": ("-1 month", "0 months", "1 day"),
    "year": ("-11 months", "1 month", "1 month"),
}


@router.get("")
def costs(
    _: Admin,
    db: Db,
    period: Literal[*PERIODS] = "month",
    zone: str = "UTC",
    of: Literal["shifu", "ai_query"] = "shifu",
):
    """Amounts only. `zone` is the time zone in which a day starts."""
    try:
        db.execute("SELECT now() AT TIME ZONE %s", [zone])
    except psycopg.errors.InvalidParameterValue:
        raise HTTPException(422, "This time zone is not known.") from None
    first, after, step = PERIODS[period]
    month = "date_trunc('month', now() AT TIME ZONE %(zone)s)"
    bounds = f"SELECT {month} + %(first)s::interval AS first, {month} + %(after)s::interval AS after"
    given = {"zone": zone, "first": first, "after": after, "step": step}
    # Of ai_query, each row is one question.
    table = "shifu_usage" if of == "shifu" else "(SELECT *, id AS question_id FROM ai_usage)"
    used = f"""WITH bounds AS ({bounds}), used AS (
                   SELECT usage.*, used_at AT TIME ZONE %(zone)s AS at FROM {table} AS usage, bounds
                   WHERE used_at >= first AT TIME ZONE %(zone)s AND used_at < after AT TIME ZONE %(zone)s)"""
    sums = """count(DISTINCT question_id) AS questions, coalesce(sum(cost), 0)::float8 AS cost"""
    return {
        **db.execute(f"{used} SELECT {sums} FROM used", given).fetchone(),
        "since": db.execute(f"SELECT min(used_at) AS since FROM {table} AS usage").fetchone()["since"],
        "steps": db.execute(
            f"""{used} SELECT to_char(start, 'YYYY-MM-DD') AS start, {sums}
                FROM bounds, generate_series(first, after - %(step)s::interval, %(step)s::interval) AS start
                LEFT JOIN used ON at >= start AND at < start + %(step)s::interval
                GROUP BY start ORDER BY start""",
            given,
        ).fetchall(),
        "people": db.execute(
            f"""{used} SELECT user_id AS id, name, {sums} FROM used LEFT JOIN users ON users.id = user_id
                GROUP BY user_id, name ORDER BY cost DESC, name""",
            given,
        ).fetchall(),
        "models": db.execute(
            f"""{used} SELECT model, count(DISTINCT question_id) AS questions, sum(cost)::float8 AS cost,
                    sum(input_tokens + cache_write_tokens)::bigint AS read,
                    sum(cache_read_tokens)::bigint AS read_from_cache, sum(output_tokens)::bigint AS written
                FROM used GROUP BY model, cost IS NULL ORDER BY cost DESC NULLS LAST, model""",
            given,
        ).fetchall(),
    }

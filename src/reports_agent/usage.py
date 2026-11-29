"""What a user has spent on the model this month, and the cap on it (#127).

Every model answer comes back with its token counts (loop.Usage). The agent
adds them up per user and calendar month in the store, turns them into an
estimate in US dollars with the prices from tfvars, and stops a user who has
reached the monthly limit until the first of the next month.

The account-wide budget in the organization's foundations repository (`winelake-ai-monthly`) is the
backstop, but it reacts a day late; this is what keeps one user from using
up the month for everybody.

The estimate is ours, not AWS's bill: prices are set by hand (per million
tokens, in the model's four kinds of token), and a turn that fails half-way
is not counted. Zero as the limit means no cap.

The limit in tfvars is everybody's. One user can be given another by hand,
without a deploy: a row in the index table under the user's e-mail with
item `limit` and a number `monthly_limit_usd` (store.Store.user_limit).
It applies from the user's next question; deleting the row puts the user
back on the common limit. Only an administrator of the account can write
it, the agent's role cannot (it has no use for it):

    aws dynamodb put-item --table-name winelake-<env>-reports --item \
      '{"user": {"S": "<e-mail>"}, "item": {"S": "limit"}, "kind": {"S": "limit"}, "monthly_limit_usd": {"N": "60"}}'
"""

import math

import datetime as dt
from zoneinfo import ZoneInfo

SOFIA = "Europe/Sofia"  # the user's month, not UTC's
COUNTERS = ("model_calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
# Which price applies to which counter.
PRICED = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache_read",
    "cache_write_tokens": "cache_write",
}

TEXT_OVER_LIMIT = (
    "Достигнахте месечния си лимит за въпроси към асистента. Лимитът се подновява на първо число на "
    "следващия месец. Запазените Ви разговори и справки остават достъпни. Ако Ви трябва повече преди "
    "това, обърнете се към администратора."
)


def month_key(now: dt.datetime | None = None) -> str:
    """The calendar month in Sofia, as 2026-11."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    return now.astimezone(ZoneInfo(SOFIA)).strftime("%Y-%m")


def cost_usd(counts: dict, prices: dict) -> float:
    """An estimate in US dollars; `prices` are per million tokens."""
    return sum(int(counts.get(counter, 0) or 0) * float(prices.get(price, 0) or 0)
               for counter, price in PRICED.items()) / 1_000_000


def state(counts: dict, prices: dict, limit_usd: float) -> dict:
    """Where a user stands this month. `percent` is None when there is no cap."""
    spent = cost_usd(counts, prices)
    limited = limit_usd > 0
    return {
        "spent_usd": round(spent, 4),
        "limit_usd": limit_usd if limited else None,
        # Rounded up, so that anything used shows as at least 1 %.
        "percent": min(999, math.ceil(spent / limit_usd * 100 - 1e-9)) if limited else None,
        "over": limited and spent >= limit_usd,
    }

# backend/exchange: the practice exchange engine

Pure Python, standard library only: no network, no database, no clock of its own. Every call
takes the time it happens at (an IST-aware datetime). No order ever goes to a broker.

```python
from backend.exchange import Exchange, ExchangeConfig, state_from_dict, state_to_dict
ex = Exchange(config, clock, new_id, state=state_from_dict(saved) if saved else None)
```

## Rules for the host (Plans 2 and 3)

1. **One writer.** Hold one lock (or run on one task) around each call: `open_wallet`,
   `place`, `modify`, `cancel`, `on_tick`, `on_time`, `catch_up`/`catch_up_many`, `prune`.
   Serialise the returned `Changes` **before** releasing the lock. A `Changes` holds the
   engine's live `Order`/`Wallet`/`Position`/`Holding` objects, which the next call changes.
2. **Ids.** `new_id(prefix)` must return an id that is unique forever, across restarts. Use
   UUIDs. Ids are not in the saved state. The engine raises `ValueError` for an invalid id (not
   a non-empty string without `|`) or for one already used by a wallet or order. It raises
   before it stores that entity, but earlier steps of the same call (for example an
   earlier-day close) may already have run. After that error, discard the `Exchange` and
   reload it from the last save.
3. **Save model.** Write `state_to_dict(ex.state)`, which is JSON-safe and carries
   `"version": 1`, in the **same DB transaction** as the rows built from that call's
   `Changes`. Fills and trades exist only in `Changes`, so the snapshot and the rows must
   never diverge. Restart with `state_from_dict(saved)`. It raises `ValueError` on any invalid
   input or unsupported version (migrations go in `serialize._migrate`).
4. **Startup order.** After a restart, call `catch_up_many` over the whole offline gap first,
   with `gap_end` on a whole minute (the next minute boundary after the feed connects; take
   live ticks only from there). Only then call `on_time`, `place`, `modify`, `cancel` or
   `on_tick`. Any of those, stamped on a later day, closes the missed day at its last live
   price, and catch-up then skips that day's candles.
5. **Answer from `Changes.result`.** `place` sets it to the order it created (accepted or
   rejected), or to the existing order on a duplicate `client_order_id`. `modify` and `cancel`
   set it when they applied; when refused it is `None` and the reason is in `notes`. The lists
   may hold other users' entities, because each call first closes earlier days for everyone.
   Their order means nothing, so never read `orders[0]`.
6. **Growth and `prune`.** `ex.prune(before_day)` returns how many orders it removed. It
   removes FILLED, CANCELLED and REJECTED orders whose placed and updated days are both
   earlier than `before_day` and closed (or not trading days). It never removes an OPEN order
   or anything on an open day. Call it, for example, once a day after the 15:30 close with
   today's date, then save the snapshot. The host already stored those orders from earlier
   `Changes`.
   **Dedupe after prune is the host's job.** `place` recognises a repeated
   `client_order_id` only among the orders still in the state. Plan 2 must keep a unique
   constraint on `(user_id, client_order_id)` in Postgres and answer a retry of a pruned id
   from the database.

## Files

`models.py` holds the dataclasses and `Changes`. `rules.py` holds the pricing rules.
`charges.py` holds the charge rates. `exchange.py` holds the engine. `catchup.py` replays
1-minute candles after downtime. `serialize.py` saves and loads the state. `engine/core.py`
holds IST, the session hours, holidays, `Bar` and tick rounding; it is network-free.

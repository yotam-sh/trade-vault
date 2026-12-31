"""Recompute derived state after a mutation, so reads are correct immediately.

Derived state (tax lots, realized P&L, snapshot deposit totals) used to self-heal only at
startup. These helpers run the same repairs synchronously right after a mutation, then
flush, so every page reflects the change without a restart.
"""

from app.connection import flush_db


def recompute_cashflows():
    """Refresh snapshot deposit/withdrawal totals from transactions.

    Use after a deposit / withdrawal / dividend change. Tax lots are unaffected, so they
    are not rebuilt.
    """
    from app.snapshots import repair_net_invested
    repaired = repair_net_invested()
    flush_db()
    return repaired


def recompute_after_trade_change():
    """Full recompute after a buy/sell add/edit/delete.

    Rebuilds tax lots (and each sell's realized P&L) via FIFO replay, then refreshes the
    snapshot totals. This is what makes editing a price or deleting a trade reconcile
    cost basis and realized P&L without a restart.
    """
    from app.tax_lots import rebuild_tax_lots
    from app.snapshots import repair_net_invested
    summary = rebuild_tax_lots()
    repair_net_invested()
    flush_db()
    return summary

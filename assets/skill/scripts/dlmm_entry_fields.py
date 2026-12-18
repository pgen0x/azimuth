"""Entry-time measurement fields journaled on every Solana entry's `signal` block.

Measurement only: no gate, ranking, sizing or exit rule reads these. Every value
comes from data the entry path already fetched (the daemon's candidate payload
and the live gate's DexScreener response); nothing here makes a request. A value
that is missing, malformed or not plausible is None (null in the journal), never
0, so an absent reading can never pass as a measured zero.

The monitor copies `signal` onto the close row, so each field reaches
dlmm_closes.jsonl the same way every other `signal.*` field does.
"""
import math

# Keys this module always writes, so a journaled entry says "unknown" (null)
# rather than leaving the field out.
FIELDS = (
    "pool_age_min", "top10_holder_pct", "gmgn_top10_pct",
    "volume_5m_usd", "volume_30m_usd", "volume_1h_usd", "volume_1h_source",
    "gmgn_smart_wallets", "gmgn_kol_wallets", "is_pvp", "pvp_rival",
)


def _number(value, *, positive=False):
    """A finite non-negative float (strictly positive when asked), else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0 or (positive and number == 0):
        return None
    return number


def _count(value):
    """A whole non-negative count, else None."""
    number = _number(value)
    if number is None or number != int(number):
        return None
    return int(number)


def pool_age_min(created_at_ms, now):
    """Minutes since pool creation, or None when the creation time is unknown
    or lies in the future (clock skew is not an age)."""
    created = _number(created_at_ms, positive=True)
    if created is None or now is None:
        return None
    age = (float(now) * 1000.0 - created) / 60000.0
    return round(age, 1) if age >= 0 else None


def _pvp(candidate):
    """(is_pvp, rival). is_pvp is True when the daemon flagged a rival, False
    only when its rival search returned an answer (pvp_checked), else None."""
    if candidate.get("is_pvp") is True:
        rival = {
            "name": candidate.get("pvp_rival_name") or None,
            "mint": candidate.get("pvp_rival_mint") or None,
            "pool": candidate.get("pvp_rival_pool") or None,
            "tvl_usd": _number(candidate.get("pvp_rival_tvl")),
            "holders": _number(candidate.get("pvp_rival_holders")),
            "fees_sol": _number(candidate.get("pvp_rival_fees_sol")),
        }
        return True, rival
    if candidate.get("pvp_checked") is True:
        return False, None
    return None, None


def entry_fields(candidate, now):
    """The measurement fields for one entry. `now` is unix seconds (injected)."""
    candidate = candidate if isinstance(candidate, dict) else {}
    gates = candidate.get("entry_live_gates")
    gates = gates if isinstance(gates, dict) else {}

    volume_1h = _number(candidate.get("volume_1h_usd"))
    source = "discovery" if volume_1h is not None else None
    if volume_1h is None:
        volume_1h = _number(gates.get("pool_volume_1h_usd"))
        source = "dexscreener_pool" if volume_1h is not None else None

    is_pvp, rival = _pvp(candidate)
    return {
        "pool_age_min": pool_age_min(candidate.get("pool_created_at_ms"), now),
        # Discovery API top-10 share (the field the top10 gate screens on). No
        # token has a 0% top-10 share, so 0 is the API omitting it.
        "top10_holder_pct": _number(candidate.get("top_holders_pct"), positive=True),
        "gmgn_top10_pct": _number(candidate.get("gmgn_top10_pct")),
        "volume_5m_usd": _number(candidate.get("volume_5m_usd")),
        "volume_30m_usd": _number(candidate.get("volume_30m_usd")),
        "volume_1h_usd": volume_1h,
        "volume_1h_source": source,
        "gmgn_smart_wallets": _count(candidate.get("gmgn_smart_wallets")),
        "gmgn_kol_wallets": _count(candidate.get("gmgn_kol_wallets")),
        "is_pvp": is_pvp,
        "pvp_rival": rival,
    }


def pair_volumes(pair):
    """(volume_5m_usd, volume_1h_usd) from one DexScreener pair, each None when
    absent or malformed."""
    volume = pair.get("volume") if isinstance(pair, dict) else None
    volume = volume if isinstance(volume, dict) else {}
    return _number(volume.get("m5")), _number(volume.get("h1"))

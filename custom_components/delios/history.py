"""Historical data import for Delios.

The appliance exposes bucketed energy history via ``/api/v1/chart``.  This
module turns that response into Home Assistant recorder statistics rows and
imports them, so the Energy dashboard can show past consumption/production
instead of only live data from the moment the integration was installed.

Only the pure parsing helpers are unit-tested; the recorder interaction is
best-effort and logged, because it depends on the Home Assistant runtime.
"""
import math
from datetime import datetime, timedelta

try:
    from homeassistant.components.recorder.models.statistics import StatisticMeanType
except Exception:  # noqa: BLE001
    class StatisticMeanType:  # type: ignore[no-redef]
        NONE = 0
        ARITHMETIC = 1
        CIRCULAR = 2


def align_start(dt, period):
    """Round a datetime down to the period's bucket boundary."""
    if period == 0:  # hourly
        return dt.replace(minute=0, second=0, microsecond=0)
    if period == 1:  # daily
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    # monthly
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _add_period(dt, period, count=1):
    if period == 0:
        return dt + timedelta(hours=count)
    if period == 1:
        return dt + timedelta(days=count)
    # monthly
    month = dt.month - 1 + count
    year = dt.year + month // 12
    month = month % 12 + 1
    # clamp day to month length
    day = min(dt.day, _days_in_month(year, month))
    return dt.replace(year=year, month=month, day=day)


def _days_in_month(year, month):
    if month == 12:
        next_month = (year + 1, 1)
    else:
        next_month = (year, month + 1)
    first_next = datetime(next_month[0], next_month[1], 1, tzinfo=None)
    # handle tz-aware by using dt's tzinfo later; this helper is naive-safe
    return (first_next - datetime(year, month, 1)).days


def bucket_starts(start_dt, count, period):
    """Return the start datetime of each of ``count`` buckets."""
    aligned = align_start(start_dt, period)
    result = []
    cur = aligned
    for _ in range(count):
        result.append(cur)
        cur = _add_period(cur, period, 1)
    return result


def split_net_series(net_series):
    """Split a signed net (grid) series into import and export energy lists."""
    imports = []
    exports = []
    for value in (net_series or []):
        if value is None:
            imports.append(0.0)
            exports.append(0.0)
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            imports.append(0.0)
            exports.append(0.0)
            continue
        if not math.isfinite(v):
            imports.append(0.0)
            exports.append(0.0)
            continue
        imports.append(max(v, 0.0))
        exports.append(max(-v, 0.0))
    return imports, exports


def _clean_values(values):
    result = []
    for value in (values or []):
        if value is None:
            result.append(0.0)
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            result.append(0.0)
            continue
        if not math.isfinite(v):
            result.append(0.0)
            continue
        result.append(v)
    return result


def build_statistics(values, start_dt, period, statistic_id, baseline=0.0):
    """Build recorder statistics rows from per-bucket energy values.

    ``values`` is a list of energy amounts (kWh) per bucket. ``baseline`` is
    the cumulative total before the first bucket, used to align historical
    sums with the live sensor's current total.
    """
    values = _clean_values(values)
    starts = bucket_starts(start_dt, len(values), period)
    rows = []
    cumulative = float(baseline)
    for start, value in zip(starts, values):
        cumulative += value
        end = _add_period(start, period, 1)
        rows.append(
            {
                "start": start,
                "end": end,
                "state": cumulative,
                "sum": cumulative,
            }
        )
    return rows


def build_metadata(statistic_id, unit="kWh", mean_type=StatisticMeanType.NONE, unit_class="energy"):
    return {
        "statistic_id": statistic_id,
        "source": "recorder",
        "name": None,
        "unit_of_measurement": unit,
        "has_mean": False,
        "has_sum": True,
        "mean_type": mean_type,
        "unit_class": unit_class,
    }


def _find_entity_id(hass, friendly_name):
    try:
        for state in hass.states.async_all("sensor"):
            if state.attributes.get("friendly_name") == friendly_name:
                return state.entity_id
    except Exception:  # noqa: BLE001
        return None
    return None


async def async_backfill(hass, api, period, days=7, start_date=None, end_date=None):
    """Fetch chart history and import it as recorder statistics.

    ``start_date``/``end_date`` may be ``YYYY-MM-DD`` strings (or date objects)
    defining an explicit range; otherwise the last ``days`` days are used.
    Best-effort: any recorder error is logged and does not raise.
    """
    import logging

    _LOGGER = logging.getLogger(__name__)

    try:
        import homeassistant.util.dt as dt_util
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("delios history: dt_util unavailable: %s", err)
        return

    try:
        from homeassistant.components.recorder import statistics as rec_stats
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("delios history: recorder unavailable: %s", err)
        return

    now = dt_util.now()

    def _parse_date(value):
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return datetime.strptime(value, "%Y-%m-%d").date()
            except ValueError:
                return None
        # date or datetime object
        return getattr(value, "date", lambda: value)()

    sd = _parse_date(start_date)
    ed = _parse_date(end_date)

    if sd is not None or ed is not None:
        if sd is None:
            sd = (ed or now.date()) - timedelta(days=days)
        if ed is None:
            ed = now.date()
        from_dt = datetime(sd.year, sd.month, sd.day, tzinfo=now.tzinfo)
        to_dt = datetime(ed.year, ed.month, ed.day, 23, 59, 59, tzinfo=now.tzinfo)
    else:
        from_dt = now - timedelta(days=days)
        to_dt = now

    try:
        chart = await api.chart(period, from_dt, to_dt)
    except Exception as err:  # noqa: BLE001
        _LOGGER.error("delios history: chart fetch failed: %s", err)
        return

    net = chart.get("netSerie") if isinstance(chart, dict) else None
    sun = chart.get("sunSerie") if isinstance(chart, dict) else None

    imports, exports = split_net_series(net)
    pv_values = _clean_values(sun)

    # Entity id lookup
    import_eid = _find_entity_id(hass, "Delios Grid Import Energy")
    export_eid = _find_entity_id(hass, "Delios Grid Export Energy")
    pv_eid = _find_entity_id(hass, "Delios Calculated PV Energy")

    async def _insert(eid, values):
        if not eid:
            return
        # baseline = current total - range sum, clamped to 0
        current = 0.0
        state = hass.states.get(eid)
        if state is not None and state.state not in ("unknown", "unavailable"):
            try:
                current = float(state.state)
            except (TypeError, ValueError):
                current = 0.0
        range_sum = sum(values)
        baseline = current - range_sum
        if baseline < 0:
            baseline = 0.0
        rows = build_statistics(values, from_dt, period, eid, baseline=baseline)
        if not rows:
            return
        metadata = build_metadata(eid)
        try:
            await rec_stats.async_import_statistics(hass, metadata, rows)
            _LOGGER.info("delios history: imported %d rows for %s", len(rows), eid)
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("delios history: import failed for %s: %s", eid, err)

    await _insert(import_eid, imports)
    await _insert(export_eid, exports)
    await _insert(pv_eid, pv_values)

"""Outages, partial fills, restarts, orphans, duplicates, locks."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal as D

import pytest

from openjarvis.trading import store as st
from openjarvis.trading.models import EntryPlan, ExchangeError
from openjarvis.trading.rules import STEP
from openjarvis.trading.service import Service, health, run_selftest
from openjarvis.trading.store import AlreadyRunning, Store


def is_open(rig):
    return rig.ex.s["pos"] is not None


def test_normal_trade_target(rig):
    assert rig.tick() == "freigegeben"
    pos = rig.store.get("position")
    assert pos["symbol"] == "SOLUSDT" and pos["verified"]
    assert rig.tick() == "beobachten"
    rig.move(2.2)
    rig.tick()
    assert rig.store.get("position") is None
    (trade,) = rig.store.trades()
    assert 0.2 < trade["net_eur"] < 0.45
    assert rig.store.get("wallet_eur") == pytest.approx(20 + trade["net_eur"])
    assert rig.store.status == st.RUNNING


def test_all_agents_are_audited(rig):
    rig.tick()
    event = next(e for e in rig.store.events(50) if e["kind"] == "decision")
    names = [r["agent"] for r in event["data"]["reports"]]
    assert names == ["marktdaten", "technik", "trend", "risiko"]
    assert (rig.sup.execution.name, rig.sup.monitoring.name) == (
        "ausfuehrung",
        "ueberwachung",
    )


def test_stop_with_slippage_books_real_loss(rig):
    rig.tick()
    rig.move(-5)  # gap far beyond the 1 % stop
    rig.tick()
    # 5 % of 0.2 SOL (17 EUR) plus fees, not the planned 1 %
    assert -0.95 < rig.store.trades()[0]["net_eur"] < -0.85


def test_time_exit(rig):
    rig.tick()
    rig.move(0.1, 13 * STEP)
    rig.tick()
    assert not is_open(rig) and len(rig.store.trades()) == 1


def test_entry_slippage_is_capped(rig):
    rig.market.half_spread = D("0.0002")
    rig.market.price["SOLUSDT"] = D(100)
    candles = rig.market.candles
    rig.market.candles = lambda s, i, n=100: [
        (r[0], *(x * 0.99 for x in r[1:5]), r[5]) for r in candles(s, i, n)
    ]
    assert rig.tick() == "abgelehnt"
    assert rig.entries() == 0


def test_duplicate_signal_is_never_sent_twice(rig):
    rig.tick()
    rig.move(2.2, 1000)
    rig.tick()
    rig.store.put("last_bar", 0)  # worst case: the marker is lost
    rig.market.price["SOLUSDT"] = D(100)
    rig.tick()
    assert rig.entries() == 1
    assert any(e["kind"] == "duplicate_signal" for e in rig.store.events(50))


def test_timeout_after_arrival_adopts_the_fill(rig):
    rig.ex.faults["place_entry"] = ["late"]
    rig.tick()
    assert rig.entries() == 1
    assert rig.store.get("position")["verified"]
    assert not rig.store.unresolved()


def test_timeout_before_arrival_is_not_resent(rig):
    rig.ex.faults["place_entry"] = ["lost"]
    rig.tick()
    assert rig.store.unresolved()[0]["status"] == "UNKNOWN"
    for _ in range(3):
        rig.market.now += 30_000
        assert rig.tick() == "beobachten"
    rig.market.now += 60_000
    rig.tick()
    assert not rig.store.unresolved()
    assert rig.entries() == 1 and not is_open(rig)


def test_outage_after_fill_blocks_new_risk(rig):
    rig.ex.faults["place_entry"] = ["late"]
    rig.ex.faults["order"] = ["lost"] * 10
    rig.tick()
    assert rig.store.unresolved()
    rig.ex.faults["positions"] = ["lost"]
    with pytest.raises(ExchangeError):
        rig.tick()
    rig.ex.faults.clear()
    assert is_open(rig)
    rig.market.now += STEP
    rig.tick()
    assert rig.store.get("position")["verified"] and rig.entries() == 1


def test_partial_fill_is_protected_and_booked(rig):
    rig.ex.liquidity = D("0.1")
    rig.tick()
    assert rig.store.get("position")["qty"] == "0.1"
    assert rig.store.get("position")["verified"]
    rig.move(2.2)
    rig.tick()
    assert rig.store.trades()[0]["qty"] == "0.1"


@pytest.mark.parametrize("field", ["stop", "target", "qty", "all"])
def test_missing_protection_closes_and_locks(rig, field):
    place = rig.ex.place_entry

    def broken(plan):
        place(plan)
        if field == "all":
            rig.ex.s["prot"] = []
        else:
            rig.ex.s["prot"][0][field] = "0.01" if field == "qty" else None

    rig.sup.execution.ex.place_entry = broken
    rig.tick()
    assert not is_open(rig)
    assert rig.store.status == st.LOCKED
    assert "Schutz" in rig.alarms()[0]
    rig.market.now += STEP
    rig.tick()
    assert len(rig.store.trades()) == 1 and "place_close" in rig.ex.calls


def test_protection_lost_later(rig):
    rig.tick()
    rig.ex.s["prot"] = []
    rig.tick()
    assert not is_open(rig) and rig.store.status == st.LOCKED


def test_emergency_close_survives_timeouts(rig):
    rig.tick()
    rig.ex.s["prot"] = []
    rig.ex.faults["place_close"] = ["lost", "lost"]
    rig.tick()
    assert is_open(rig) and rig.store.status == st.LOCKED
    for _ in range(4):
        rig.market.now += 30_000
        rig.tick()
    assert not is_open(rig)
    assert len(rig.store.trades()) == 1


def test_unreadable_protection_is_not_trusted_forever(rig):
    rig.ex.faults["protections"] = [None, None] + ["lost"] * 50
    for _ in range(4):
        try:
            rig.tick()
        except ExchangeError:
            pass
        rig.market.now += 30_000
    assert not is_open(rig) and rig.store.status == st.LOCKED


def test_partial_close_finishes_remainder(rig):
    rig.tick()
    rig.ex.liquidity = D("0.1")
    rig.store.kill("test")
    rig.tick()
    assert is_open(rig)
    rig.ex.liquidity = None
    rig.tick()
    rig.tick()
    assert not is_open(rig) and len(rig.store.trades()) == 1


def test_restart_with_open_position(rig):
    rig.tick()
    rig.restart()
    assert rig.tick() == "beobachten"
    rig.move(2.2)
    rig.tick()
    assert len(rig.store.trades()) == 1 and rig.entries() == 1


def test_restart_after_position_closed_while_down(rig):
    rig.tick()
    rig.store.close()
    rig.move(-1.5)
    rig.ex.step()
    rig.start()
    rig.tick()
    assert rig.store.trades()[0]["net_eur"] < 0


@pytest.mark.parametrize("arrived", [True, False])
def test_crash_during_send(rig, arrived):
    """The process dies between journal write and answer."""
    place = rig.ex.place_entry

    def crash(plan):
        if arrived:
            place(plan)
        raise KeyboardInterrupt

    rig.sup.execution.ex.place_entry = crash
    with pytest.raises(KeyboardInterrupt):
        rig.tick()
    rig.ex.place_entry = place
    sent = rig.entries()
    rig.restart()
    assert rig.store.unresolved()[0]["status"] == "PLANNED"
    rig.tick()
    assert bool(rig.store.get("position")) == arrived
    rig.market.now += 200_000
    rig.tick()
    assert not rig.store.unresolved()
    assert rig.entries() == sent


def test_foreign_position_locks_and_is_left_alone(rig):
    rig.ex.place_entry(
        EntryPlan("BTCUSDT", 1, D("0.001"), D(91000), D(89000), D(93000), 1, D(1))
    )
    rig.tick()
    assert rig.store.status == st.LOCKED and is_open(rig)
    assert "Fremde Position" in rig.alarms()[0]


@pytest.mark.parametrize("ours", [True, False])
def test_orphan_open_order(rig, ours):
    order = {"symbol": "SOLUSDT", "status": "new", "filled": "0", "avg": "0"}
    rig.ex.s["orders"]["jv-old-e"] = order
    if ours:
        rig.store.journal(
            "jv-old-e", "entry", "SOLUSDT", {"stop": "1", "target": "2"}, 1
        )
        rig.store.set_order("jv-old-e", "CANCELLED", 1)
    rig.tick()
    if ours:
        assert order["status"] == "cancelled" and rig.store.status == st.RUNNING
    else:
        assert order["status"] == "new" and rig.store.status == st.LOCKED


@pytest.mark.parametrize("ours", [True, False])
def test_orphan_protection(rig, ours):
    rig.tick()
    left = dict(rig.ex.s["prot"][0])
    if not ours:
        left["stop"] = "77"
    rig.move(2.2)
    rig.tick()
    rig.ex.s["prot"] = [left]
    rig.tick()
    assert bool(rig.ex.s["prot"]) != ours
    assert rig.store.status == (st.RUNNING if ours else st.LOCKED)


def test_kill_switch_persists_and_flattens(rig):
    rig.tick()
    Store(rig.path).kill("Test")  # a second process, e.g. the CLI
    rig.restart()
    assert rig.store.status == st.KILLED
    rig.tick()
    assert not is_open(rig)
    rig.market.now += STEP
    assert rig.tick() == "beobachten" and rig.entries() == 1
    rig.store.unlock(1, "geprüft")
    assert rig.store.status == st.RUNNING


def test_kill_works_with_damaged_state(rig):
    rig.store.kill_file.write_text("x")
    rig.store.db.execute("DELETE FROM state WHERE key='lock_reason'")
    assert rig.store.status == st.KILLED


def test_unlock_refused_while_unclear(rig):
    rig.tick()
    rig.store.lock("x", 1)
    with pytest.raises(RuntimeError):
        rig.store.unlock(1, "y")


def test_loss_limit_locks_permanently(rig):
    rig.tick()
    rig.store.put("wallet_eur", 2.6)
    rig.move(-1.5)
    rig.tick()
    assert rig.store.status == st.LOCKED
    with pytest.raises(RuntimeError, match="Verlustgrenze"):
        rig.store.unlock(1, "y")


def test_implausible_or_missing_result_locks(rig):
    rig.tick()
    rig.move(2.2)
    rig.ex.step()
    rig.ex.s["closed"][0][5] = "50"
    rig.tick()
    assert "plausibel" in rig.alarms()[0]


def test_missing_result_locks_after_wait(rig):
    rig.tick()
    rig.move(2.2)
    rig.ex.step()
    rig.ex.s["closed"] = []
    rig.tick()
    assert rig.store.get("position") and rig.store.status == st.RUNNING
    rig.market.now += 301_000
    rig.tick()
    assert rig.store.status == st.LOCKED


@pytest.mark.parametrize(
    "change",
    [
        lambda a: replace(a, permissions=frozenset({"uta_trade", "withdraw"})),
        lambda a: replace(a, permissions=frozenset({"uta_trade", "uta_mgt"})),
        lambda a: replace(a, permissions=frozenset()),
        lambda a: replace(a, unified=False),
        lambda a: replace(a, one_way=False),
        lambda a: replace(a, available_usdt=D(40)),  # would touch the reserve
    ],
)
def test_account_preconditions(rig, change):
    account = change(rig.ex.account())
    rig.ex.account = lambda: account
    assert rig.tick() == "abgelehnt" and rig.entries() == 0


def test_market_preconditions(rig):
    rig.market.half_spread = D("0.0004")
    assert rig.tick() == "abgelehnt"
    rig.store.put("last_bar", 0)
    rig.market.half_spread = D("0.0001")
    rig.market.rate = replace(
        rig.market.rate, rate=0.002, next_ts=rig.market.now + 60_000
    )
    assert rig.tick() == "abgelehnt"
    assert rig.entries() == 0


def test_spread_limit_applies_before_slippage(rig):
    rig.market.half_spread = D("0.0003")
    assert rig.tick() == "abgelehnt"
    decision = rig.store.events(1)[0]["data"]["reports"][-1]
    assert "Spread" in decision["reasons"][0]


def test_execution_refuses_a_second_position(rig):
    rig.tick()
    plan = EntryPlan("BTCUSDT", 1, D("0.0001"), D(91000), D(89000), D(93000), 1, D(1))
    with pytest.raises(RuntimeError):
        rig.sup.execution.open(plan)
    assert rig.entries() == 1


def test_old_signal_is_skipped(rig):
    rig.market.now += 100_000
    assert rig.tick() == "Signal zu alt"


def test_only_one_process(rig):
    rig.store.acquire()
    other = Store(rig.path)
    with pytest.raises(AlreadyRunning):
        other.acquire()
    rig.store.release()
    other.acquire()
    other.close()


def test_service_survives_outage_and_reports(rig):
    service = Service(rig.ex, rig.store)
    service.supervisor = rig.sup
    rig.ex.faults["positions"] = ["lost"] * 6
    for _ in range(6):
        assert service.once().startswith("Fehler")
    assert service.errors == 6 and rig.entries() == 0
    assert any(e["kind"] == "cycle_failed" for e in rig.store.events(9, "ALARM"))
    assert service.once() == "freigegeben" and service.errors == 0


def test_internal_error_locks(rig):
    service = Service(rig.ex, rig.store)
    service.supervisor.tick = lambda: 1 / 0
    service.once()
    assert rig.store.status == st.LOCKED


def test_heartbeat_and_health(rig):
    import time

    assert not health(rig.store)[0]
    now = int(time.time() * 1000)
    rig.store.heartbeat(now, errors=0)
    assert health(rig.store)[0]
    rig.store.heartbeat(now, errors=9)
    assert not health(rig.store)[0]
    rig.store.heartbeat(now - 600_000, errors=0)
    assert not health(rig.store)[0]


def test_watchdog_ends_a_hanging_loop(rig):
    import threading

    codes, release = [], threading.Event()
    service = Service(
        rig.ex, rig.store, stall=0.05,
        abort=lambda code: (codes.append(code), release.set()),
    )  # fmt: skip
    service.once = lambda: release.wait(5) and service.stop.set()
    service.run()
    assert codes == [70]


def test_journal_precedes_send(rig):
    seen = []
    place = rig.ex.place_entry

    def spy(plan):
        with_other_connection = Store(rig.path)
        seen.append(with_other_connection.known(plan.client_oid))
        with_other_connection.db.close()
        place(plan)

    rig.sup.execution.ex.place_entry = spy
    rig.tick()
    assert seen == [True]


def test_selftest_runs_the_real_path(rig):
    lines = list(run_selftest(rig.ex, rig.store, sleep=lambda _: None))
    assert "nachgewiesen" in lines[-2] and lines[-1].startswith("4/4")
    assert not is_open(rig) and rig.store.status == st.RUNNING


def test_selftest_reports_missing_protection(rig):
    place = rig.ex.place_entry

    def unprotected(plan):
        place(plan)
        rig.ex.s["prot"] = []

    rig.ex.place_entry = unprotected
    with pytest.raises(RuntimeError, match="gesperrt"):
        list(run_selftest(rig.ex, rig.store, sleep=lambda _: None))
    assert not is_open(rig) and rig.store.status == st.LOCKED


def test_state_is_json_serialisable(rig):
    rig.tick()
    json.dumps([rig.store.get("position"), rig.store.events(50)])

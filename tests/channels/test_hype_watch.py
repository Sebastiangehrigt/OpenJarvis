"""Offline signal and private Telegram authorization coverage."""

from types import SimpleNamespace

import pytest
from openjarvis.channels.hype_watch import (
    ALIAS,
    Candle,
    HypeWatch,
    analyze,
    parse_candles,
)

NOW = 1_798_255_500.0
INTERVAL = 900_000
ID = "123456789"


class Channel:
    allowed = frozenset({ID})

    def __init__(self):
        self.sent = []

    def outbound_allowlist(self):
        return self.allowed

    def send(self, target, content):
        self.sent.append((target, content))
        return True


def make_series(interval, now=NOW):
    boundary = int(now * 1000) // interval * interval
    return [
        Candle(boundary - n * interval, 99, 100, 98, 99, 100) for n in range(14, 0, -1)
    ]


def sample(now=NOW):
    hype, short, btc = (make_series(i, now) for i in [900_000, 300_000, 900_000])
    end = hype[-1].ts
    hype[-1] = Candle(end, 99, 102, 98, 101, 250)
    short[-1] = Candle(end + 900_000, 100.2, 101, 99.9, 100.5, 50)
    btc[-1] = Candle(btc[-1].ts, 99, 101, 98, 100, 100)
    return hype, short, btc


def payload(ts=NOW, interval=INTERVAL):
    return {
        "code": "00000",
        "requestTime": int(ts * 1000),
        "data": [
            [
                str(c.ts),
                str(c.open),
                str(c.high),
                str(c.low),
                str(c.close),
                "1",
                str(c.volume),
            ]
            for c in make_series(interval, ts)
        ],
    }


def msg(command, chat=ID, sender=ID, channel="telegram"):
    return SimpleNamespace(
        content=command, conversation_id=chat, sender=sender, channel=channel
    )


def test_closed_candles_only():
    p = payload()
    p["data"].append(
        [str(int(NOW * 1000) // INTERVAL * INTERVAL), "0", "0", "0", "0", "0", "0"]
    )
    assert len(parse_candles(p, NOW, INTERVAL)) == 14


@pytest.mark.parametrize(
    "damage", ["stale", "gap", "duplicate", "nan", "wrong_code", "inverted"]
)
def test_bad_data_fails_closed(damage):
    p = payload()
    if damage == "stale":
        p["requestTime"] -= 300_000
    elif damage == "gap":
        p["data"].pop(4)
    elif damage == "duplicate":
        p["data"].append(p["data"][0])
    elif damage == "nan":
        p["data"][-1][6] = "nan"
    elif damage == "wrong_code":
        p["code"] = "10001"
    else:
        p["data"][-1][2] = "1"
    with pytest.raises(ValueError):
        parse_candles(p, NOW, INTERVAL)


def test_signal_requires_closed_retest_and_market_direction():
    hype, short, btc = sample()
    sig = analyze(hype, short, btc)
    assert sig and sig.direction == "Long" and sig.volume_ratio == 2.5
    assert "Kein Hebel" in sig.message()
    btc[-1] = Candle(btc[-1].ts, 99, 100, 98, 98, 100)
    assert analyze(hype, short, btc) is None


def test_no_retest_or_low_volume():
    hype, short, btc = sample()
    short[-1] = Candle(short[-1].ts, 102, 103, 101.9, 102, 100)
    assert analyze(hype, short, btc) is None
    hype[-1] = Candle(hype[-1].ts, 99, 102, 98, 101, 110)
    assert analyze(hype, sample()[1], btc) is None


@pytest.mark.parametrize("allowed", [(), ("-1234",), (ID, "2222222")])
def test_ambiguous_destinations_deny_all(allowed, tmp_path):
    c = Channel()
    c.allowed = frozenset(allowed)

    def never(*args):
        pytest.fail("No network call allowed")

    w = HypeWatch(c, tmp_path / "db", clock=lambda: NOW, fetch=never)
    w.tick()
    assert c.sent == []
    assert "nur" in w.handle(msg("/hype start"))


def test_wrong_sender_cannot_control(tmp_path):
    c = Channel()
    w = HypeWatch(c, tmp_path / "db", clock=lambda: NOW)
    assert "nur" in w.handle(msg("/hype stop", sender="2222"))
    assert w.get("enabled") == "1"
    assert "nur" in w.handle(msg("/hype test", chat="2222"))
    assert not w.test_due
    assert "nur" in w.handle(msg("/hype stop", channel="other"))


def test_test_message_after_minute_and_fixed_alias(tmp_path):
    c = Channel()
    now = [NOW]
    w = HypeWatch(c, tmp_path / "db", clock=lambda: now[0], fetch=lambda *a: [])
    w.handle(msg("/hype stop"))
    assert "eingeplant" in w.handle(msg("/hype test"))
    now[0] += 59
    w.tick()
    assert not c.sent
    now[0] += 1
    w.tick()
    assert len(c.sent) == 1
    assert c.sent[0][0] == ALIAS
    assert "Testnachricht" in c.sent[0][1]
    assert ID not in c.sent[0][1]
    w.tick()
    assert len(c.sent) == 1


def test_expired_auto_test_does_not_send(tmp_path):
    c = Channel()
    w = HypeWatch(
        c,
        tmp_path / "db",
        clock=lambda: NOW,
        test_deadline=NOW - 1,
        fetch=lambda *a: [],
    )
    w.tick()
    assert not c.sent


def test_autotest_and_state_dedup(tmp_path):
    c = Channel()
    now = [NOW]
    w = HypeWatch(
        c,
        tmp_path / "db",
        clock=lambda: now[0],
        test_deadline=NOW + 600,
        fetch=lambda *a: [],
    )
    now[0] += 61
    w.tick()
    assert len(c.sent) == 1
    w2 = HypeWatch(
        c,
        tmp_path / "db",
        clock=lambda: now[0],
        test_deadline=NOW + 600,
        fetch=lambda *a: [],
    )
    now[0] += 61
    w2.tick()
    assert len(c.sent) == 1


def test_restricted_market_failure_and_stop(tmp_path):
    c = Channel()
    calls = []

    def fetch(*args):
        calls.append(args)
        raise ValueError("unavailable")

    w = HypeWatch(c, tmp_path / "db", clock=lambda: NOW, fetch=fetch)
    w.tick()
    assert calls == [("HYPEUSDT", 900_000, NOW)]
    assert not c.sent and "nicht verifiziert" in w.health
    w.handle(msg("/hype stop"))
    w.last_bucket = -1
    w.tick()
    assert len(calls) == 1


def test_auto_test_marker_prevents_later_restart_duplicate(tmp_path):
    c = Channel()
    now = [NOW]
    deadline = NOW + 1000
    w = HypeWatch(
        c,
        tmp_path / "db",
        clock=lambda: now[0],
        test_deadline=deadline,
        fetch=lambda *a: [],
    )
    now[0] += 61
    w.tick()
    assert len(c.sent) == 1
    now[0] += 400
    w2 = HypeWatch(
        c,
        tmp_path / "db",
        clock=lambda: now[0],
        test_deadline=deadline,
        fetch=lambda *a: [],
    )
    now[0] += 61
    w2.tick()
    assert len(c.sent) == 1


def test_confirmed_signal_is_sent_once_to_fixed_destination(tmp_path):
    c = Channel()
    now = int(NOW // 900) * 900 + 400
    hype, short, btc = sample(now)

    def fetch(symbol, interval, stamp):
        assert stamp == now
        return btc if symbol == "BTCUSDT" else (short if interval == 300_000 else hype)

    w = HypeWatch(c, tmp_path / "db", clock=lambda: now, fetch=fetch)
    w.tick()
    assert len(c.sent) == 1 and c.sent[0][0] == ALIAS
    assert "Long-Beobachtung" in c.sent[0][1]
    w.last_bucket = -1
    w.tick()
    assert len(c.sent) == 1


def test_malformed_commands_never_go_to_model(tmp_path):
    w = HypeWatch(Channel(), tmp_path / "db", clock=lambda: NOW)
    assert w.handle(msg("/hype start extra")) is not None
    assert w.handle(msg("/hype@bot stop !")) is not None
    assert w.handle(msg("/hype start extra", sender="222")) is not None
    assert w.handle(msg("hello")) is None

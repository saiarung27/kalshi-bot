"""V2 order layer: yes/no vocabulary -> V2 single-YES-book translation.

Mirrors the translation assertions of the kalshi-agent skill
(~/workspace/skills/kalshi-agent/tests/test_kalshi.py). No network anywhere:
the REST client tests monkeypatch _request and assert only method/path/body.
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import pytest

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.models import (
    OrderPreviewRequest,
    v2_book_side,
    v2_count_str,
    v2_yes_price_dollars,
)


def _req(**kw):
    base = dict(
        ticker="T",
        side="yes",
        action="buy",
        count=1,
        yes_price=50,
        max_cost=100,
        time_in_force="immediate_or_cancel",
    )
    base.update(kw)
    return OrderPreviewRequest(**base)


# ---------------------------------------------------------------------------
# side/action -> V2 book side
# ---------------------------------------------------------------------------

class TestBookSide:
    def test_all_four_mappings(self):
        assert v2_book_side("yes", "buy") == "bid"
        assert v2_book_side("yes", "sell") == "ask"
        assert v2_book_side("no", "buy") == "ask"    # buying NO == selling YES
        assert v2_book_side("no", "sell") == "bid"  # selling NO == buying YES

    def test_case_insensitive(self):
        assert v2_book_side("YES", "BUY") == "bid"
        assert v2_book_side("No", "Sell") == "bid"

    def test_invalid_rejected(self):
        with pytest.raises(ValueError):
            v2_book_side("yes", "hold")
        with pytest.raises(ValueError):
            v2_book_side("maybe", "buy")


# ---------------------------------------------------------------------------
# price translation (cents on traded side -> YES-dollar fixed point)
# ---------------------------------------------------------------------------

class TestPrice:
    def test_yes_passthrough(self):
        assert v2_yes_price_dollars("yes", "buy", 65) == "0.6500"
        assert v2_yes_price_dollars("yes", "sell", 1) == "0.0100"
        assert v2_yes_price_dollars("yes", "sell", 99) == "0.9900"

    def test_no_price_complement(self):
        # buy NO @ 30c == sell YES @ 70c ; sell NO @ 30c == buy YES @ 70c
        assert v2_yes_price_dollars("no", "buy", 30) == "0.7000"
        assert v2_yes_price_dollars("no", "sell", 30) == "0.7000"
        assert v2_yes_price_dollars("no", "buy", 1) == "0.9900"
        assert v2_yes_price_dollars("no", "sell", 99) == "0.0100"

    def test_bounds_rejected(self):
        for bad in (0, 100, -5, 101):
            with pytest.raises(ValueError):
                v2_yes_price_dollars("yes", "buy", bad)
            with pytest.raises(ValueError):
                v2_yes_price_dollars("no", "sell", bad)

    def test_invalid_side_rejected(self):
        with pytest.raises(ValueError):
            v2_yes_price_dollars("yes", "hold", 50)


class TestCount:
    def test_fixed_point(self):
        assert v2_count_str(1) == "1.00"
        assert v2_count_str(10) == "10.00"

    def test_nonpositive_rejected(self):
        for bad in (0, -3):
            with pytest.raises(ValueError):
                v2_count_str(bad)


# ---------------------------------------------------------------------------
# OrderPreviewRequest payload builders
# ---------------------------------------------------------------------------

class TestCreatePayload:
    def test_exact_body(self):
        req = _req(ticker="KXFOO", side="yes", action="buy", count=10,
                   yes_price=65, time_in_force="gtc")
        body = req.to_order_payload()
        assert body == {
            "ticker": "KXFOO",
            "side": "bid",
            "count": "10.00",
            "price": "0.6500",
            "time_in_force": "good_till_canceled",
            "self_trade_prevention_type": "taker_at_cross",
            "client_order_id": req.client_order_id(),
        }

    def test_buy_no_translated(self):
        body = _req(side="no", action="buy", yes_price=30).to_order_payload()
        assert body["side"] == "ask"
        assert body["price"] == "0.7000"

    def test_sell_no_translated(self):
        body = _req(side="no", action="sell", yes_price=30).to_order_payload()
        assert body["side"] == "bid"
        assert body["price"] == "0.7000"

    def test_sell_yes(self):
        body = _req(side="yes", action="sell", yes_price=65).to_order_payload()
        assert body["side"] == "ask"
        assert body["price"] == "0.6500"

    def test_no_v1_fields_leak(self):
        body = _req().to_order_payload()
        for v1_key in ("action", "type", "buy_max_cost", "yes_price", "no_price"):
            assert v1_key not in body

    def test_time_in_force_aliases(self):
        assert _req(time_in_force="ioc").to_order_payload()["time_in_force"] == \
            "immediate_or_cancel"
        assert _req(time_in_force="fok").to_order_payload()["time_in_force"] == \
            "fill_or_kill"
        assert _req(time_in_force="gtc").to_order_payload()["time_in_force"] == \
            "good_till_canceled"

    def test_client_order_id_shape(self):
        req = _req()
        cid = req.client_order_id()
        assert re.fullmatch(r"krb-[0-9a-f]{16}", cid), cid
        # deterministic for identical inputs
        assert _req().client_order_id() == cid

    def test_bad_price_rejected(self):
        with pytest.raises(ValueError):
            _req(yes_price=0).to_order_payload()
        with pytest.raises(ValueError):
            _req(yes_price=100).to_order_payload()


class TestAmendPayload:
    def test_exact_body(self):
        req = _req(ticker="KXFOO", side="yes", action="buy", yes_price=50)
        assert req.to_amend_payload(price_cents=55, count=5) == {
            "ticker": "KXFOO",
            "side": "bid",
            "price": "0.5500",
            "count": "5.00",
        }

    def test_defaults_to_request_price(self):
        body = _req(side="no", action="sell", yes_price=30).to_amend_payload()
        assert body == {
            "ticker": "T",
            "side": "bid",
            "price": "0.7000",
        }

    def test_no_v1_fields_leak(self):
        body = _req().to_amend_payload(price_cents=55)
        for v1_key in ("action", "type", "buy_max_cost", "yes_price", "no_price"):
            assert v1_key not in body


# ---------------------------------------------------------------------------
# REST client wiring (method + path + body; _request monkeypatched, no network)
# ---------------------------------------------------------------------------

class _Capture:
    def __init__(self, client):
        self.calls = []
        client.is_authenticated = lambda: True

        def fake(method, path, params=None, json_body=None):
            self.calls.append((method, path, json_body))
            return {"ok": True}

        client._request = fake


def _wired_client():
    client = KalshiRestClient()
    cap = _Capture(client)
    return client, cap


class TestClientWiring:
    def test_create_posts_to_v2(self):
        client, cap = _wired_client()
        payload = _req(ticker="KXFOO").to_order_payload()
        client.create_order(payload)
        assert cap.calls == [("POST", "/portfolio/events/orders", payload)]

    def test_cancel_deletes_v2_path(self):
        client, cap = _wired_client()
        client.cancel_order("abc123")
        assert cap.calls == [("DELETE", "/portfolio/events/orders/abc123", None)]

    def test_amend_posts_to_v2(self):
        client, cap = _wired_client()
        payload = _req().to_amend_payload(price_cents=60)
        client.amend_order("abc123", payload)
        assert cap.calls == [
            ("POST", "/portfolio/events/orders/abc123/amend", payload)]

    def test_decrease_reduce_by(self):
        client, cap = _wired_client()
        client.decrease_order("abc123", reduce_by=2)
        assert cap.calls == [
            ("POST", "/portfolio/events/orders/abc123/decrease",
             {"reduce_by": "2.00"})]

    def test_decrease_reduce_to(self):
        client, cap = _wired_client()
        client.decrease_order("abc123", reduce_to=1)
        assert cap.calls == [
            ("POST", "/portfolio/events/orders/abc123/decrease",
             {"reduce_to": "1.00"})]

    def test_decrease_requires_exactly_one(self):
        client, cap = _wired_client()
        with pytest.raises(ValueError):
            client.decrease_order("abc123", reduce_by=1, reduce_to=1)
        with pytest.raises(ValueError):
            client.decrease_order("abc123")
        assert cap.calls == []

    def test_auth_still_required(self):
        client = KalshiRestClient()  # no credentials configured
        with pytest.raises(RuntimeError):
            client.create_order({})
        with pytest.raises(RuntimeError):
            client.cancel_order("x")
        with pytest.raises(RuntimeError):
            client.amend_order("x", {})
        with pytest.raises(RuntimeError):
            client.decrease_order("x", reduce_by=1)

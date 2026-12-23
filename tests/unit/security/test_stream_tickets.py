"""The single-use ticket store behind the session event stream."""

from __future__ import annotations

from src.web.stream_tickets import TicketStore


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_ticket_redeems_once_for_its_scope_and_caller() -> None:
    store = TicketStore()
    ticket = store.mint("s1", "10.0.0.1")
    assert store.redeem(ticket, "s1", "10.0.0.1") is True
    assert store.redeem(ticket, "s1", "10.0.0.1") is False


def test_an_unknown_or_empty_ticket_is_refused() -> None:
    store = TicketStore()
    assert store.redeem("", "s1", "10.0.0.1") is False
    assert store.redeem("never-minted", "s1", "10.0.0.1") is False


def test_a_wrong_scope_or_caller_is_refused_and_spends_the_ticket() -> None:
    store = TicketStore()
    for scope, caller in (("s2", "10.0.0.1"), ("s1", "10.0.0.2")):
        ticket = store.mint("s1", "10.0.0.1")
        assert store.redeem(ticket, scope, caller) is False
        assert store.redeem(ticket, "s1", "10.0.0.1") is False


def test_a_ticket_expires() -> None:
    clock = _Clock()
    store = TicketStore(ttl_seconds=30, clock=clock)
    ticket = store.mint("s1", "10.0.0.1")
    clock.now += 30
    assert store.redeem(ticket, "s1", "10.0.0.1") is False


def test_tickets_are_distinct_and_unguessable_in_length() -> None:
    store = TicketStore()
    tickets = {store.mint("s1", "10.0.0.1") for _ in range(50)}
    assert len(tickets) == 50
    assert all(len(t) >= 40 for t in tickets)


def test_minting_without_redeeming_stays_bounded() -> None:
    clock = _Clock()
    store = TicketStore(ttl_seconds=30, max_outstanding=3, clock=clock)
    first = store.mint("s1", "10.0.0.1")
    for _ in range(3):
        store.mint("s1", "10.0.0.1")
    assert len(store._tickets) == 3
    assert store.redeem(first, "s1", "10.0.0.1") is False


def test_expired_tickets_are_swept_on_the_next_mint() -> None:
    clock = _Clock()
    store = TicketStore(ttl_seconds=30, clock=clock)
    store.mint("s1", "10.0.0.1")
    clock.now += 31
    store.mint("s2", "10.0.0.1")
    assert len(store._tickets) == 1

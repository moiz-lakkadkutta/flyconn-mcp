"""The three claims the reviewer_2 prompt suggests, on cached MaleCNS and FlyWire 783."""

from __future__ import annotations

import pytest
from flyconn.data.registry import get_dataset

from flyconn_mcp import reviewer
from flyconn_mcp.datasets import cached_level
from flyconn_mcp.reviewer import Claim, ClaimCard

pytestmark = [
    pytest.mark.golden,
    pytest.mark.skipif(
        any(cached_level(get_dataset(r)) is None for r in ("malecns@1.0", "flywire@783")),
        reason="malecns@1.0 and flywire@783 not both cached",
    ),
]


def play(claim: Claim) -> ClaimCard:
    card = reviewer.state_claim(claim)
    for attack in list(card.attacks_left):
        card = reviewer.attack_claim(card.claim_id, attack)  # pyright: ignore[reportArgumentType]
        assert card.latest is not None
        print(f"{claim.sentence()} | {attack}: {card.latest.outcome} | {card.latest.headline}")
    print("=>", card.verdict, "|", card.repair_hint)
    return card


def outcomes(card: ClaimCard) -> dict[str, str]:
    return {c.attack: c.outcome for c in card.checks if c.outcome != "not_run"}


def test_the_three_suggested_claims_end_differently() -> None:
    sugar = play(Claim(kind="path", source="LB3c", target="MN9", max_hops=2))
    looming = play(Claim(kind="path", source="LC4", target="MN9", max_hops=3))
    escape = play(Claim(kind="path", source="LC4", target="DNp01", max_hops=1, effect="excites"))
    assert sugar.status == "killed" and outcomes(sugar)["stricter_threshold"] == "broke"
    assert outcomes(looming)["the_crowd"] == "not_special"
    assert escape.status == "still_standing" and set(outcomes(escape).values()) == {"held"}


def test_thin_or_undecided_evidence_is_not_still_standing() -> None:
    """Found by the playtest of 2026-12-23: these used to read "You can cite this"."""
    thin = play(Claim(kind="path", source="LLPC1", target="DNa02", max_hops=1))
    assert thin.status == "wounded" and outcomes(thin)["other_fly"] == "weakened"
    broader = play(Claim(kind="path", source="LB3c", target="GNG038", max_hops=1))
    several = play(Claim(kind="top_input", source="T5d", target="VS", top_k=3))
    for card in (broader, several):
        assert outcomes(card)["other_fly"] == "inconclusive"
        assert card.status == "undecided"
    text = next(c.headline for c in several.checks if c.attack == "other_fly")
    assert "VS1, VS2" in text and "[" not in text


def test_uneven_target_is_stated_with_what_was_counted() -> None:
    card = reviewer.state_claim(Claim(kind="path", source="LC4", target="MN9", max_hops=3))
    assert card.caution is not None and "Right MN9: 0 of 126" in card.caution
    assert "386 input synapses in connections of 5 or more (556 in all)" in card.caution

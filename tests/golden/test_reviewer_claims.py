"""The three claims the reviewer_2 prompt suggests, on cached MaleCNS and FlyWire 783."""

from __future__ import annotations

import re

import pytest
from flyconn.data.registry import get_dataset

from flyconn_mcp import claim_page, reviewer, simple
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
    assert card.caution is not None
    assert "386 input synapses in connections of 5 or more (556 in all)" in card.caution
    done = reviewer.finish_claim(card.claim_id)
    assert "right: FALSE. All 126 LC4 neurons connect, and only to the left MN9." in next(
        c.headline for c in done.checks if c.attack == "each_side"
    )


JARGON = re.compile(
    r"LB3|LC4|MN9|DNp01|CB0701|MaleCNS|FlyWire|giant fib|looming|excitat|inhibit|redraw|neuron|"
    r"synap|transmitter|threshold|hops|_|@",
    re.IGNORECASE,
)


def test_simple_version_has_no_codes_or_jargon() -> None:
    """Every message of all three suggested claims, for every attack."""
    assert not JARGON.search(simple.FIRST) and "fruit fly's brain" in simple.FIRST
    for claim in (
        Claim(kind="path", source="LB3c", target="MN9", max_hops=2),
        Claim(kind="path", source="LC4", target="MN9", max_hops=3),
        Claim(kind="path", source="LC4", target="DNp01", max_hops=1, effect="excites"),
    ):
        card = reviewer.state_claim(claim)
        said = [card.say, reviewer.finish_claim(card.claim_id).say]
        card = reviewer.state_claim(claim)
        for attack in list(card.attacks_left):
            said.append(reviewer.attack_claim(card.claim_id, attack).say)  # pyright: ignore[reportArgumentType]
        said.append(reviewer.finish_claim(card.claim_id).say)
        for text in said:
            assert text and not JARGON.search(text), text
            print(text, "\n=====")
        assert "What you learned:" in (said[-1] or "")
        if claim.source == "LB3c":
            assert "Untested idea, not a finding" in (said[-1] or "")


def test_side_counts_are_parts_of_one_number() -> None:
    """71 and 55 are the same 126 cells split by side, not two scores out of 126."""

    def sides(source: str, target: str, hops: int) -> tuple[str, str]:
        claim = Claim(kind="path", source=source, target=target, max_hops=hops)
        card = reviewer.attack_claim(reviewer.state_claim(claim).claim_id, "each_side")
        assert card.say and card.latest
        return card.say.split("\n")[0], card.latest.headline

    say, headline = sides("LC4", "DNp01", 1)
    assert (
        "All 126 danger-spotting cells connect, each to its own side: all 71 on the left to the "
        "left jump cells, and all 55 on the right to the right jump cells." in say
    )
    assert "71 of 126" not in headline and "55 of 126" not in headline
    say, _ = sides("LB3c", "MN9", 2)
    assert "11 of the 23 taste cells connect, and only to the left eating cells." in say
    say, _ = sides("LC4", "MN9", 3)
    assert "All 126 danger-spotting cells connect, and only to the left eating cells." in say
    session = reviewer.open_session(
        reviewer.state_claim(Claim(kind="path", source="LC4", target="DNp01", max_hops=1)).claim_id
    )
    reviewer.attack_claim(session.claim.id, "each_side")
    page = claim_page.render(session)
    assert "of 126 LC4 neurons connect (right" not in page

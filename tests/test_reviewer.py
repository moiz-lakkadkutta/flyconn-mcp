"""Reviewer 2 through a real MCP client session, on hand-placed wiring (offline)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from conftest import write_store
from flyconn.testing import synthetic_connectome
from mcp import Client

from flyconn_mcp import reviewer, simple
from flyconn_mcp.reviewer import Claim
from flyconn_mcp.server import server

pytestmark = pytest.mark.anyio

# SRC -> MID -> TGT strong on both sides; THIN -> TGT 6 synapses, right side only;
# MAYBE -> TGT strong, but its transmitter is a coin flip. P00-P24 are peers that miss TGT.
TYPES = ["SRC", "SRC", "MID", "TGT", "TGT", "THIN", "MAYBE"]
SIDES = ["left", "right", "left", "left", "right", "right", "left"]
EDGES = [(0, 2, 50), (1, 2, 50), (2, 3, 40), (2, 4, 40), (5, 4, 6), (6, 3, 30), (6, 4, 30)]
PEERS = 25


def build(ref: str, edges: list[tuple[int, int, int]], rename: dict[str, str]) -> None:
    neurons, _ = synthetic_connectome(n_neurons=len(TYPES) + PEERS, n_edges=50, seed=1)
    types = TYPES + [f"P{i:02d}" for i in range(PEERS)]
    neurons["cell_type"] = [rename.get(t, t) for t in types]
    neurons["side"] = SIDES + ["left"] * PEERS
    neurons["super_class"] = "sensory"
    neurons.loc[[2, 5, 6], "super_class"] = "central_brain_intrinsic"
    neurons["nt_pred"] = "acetylcholine"
    neurons["nt_conf"] = 1.0
    for c in [c for c in neurons.columns if c.startswith("nt_p_")]:
        neurons[c] = 1.0 if c == "nt_p_acetylcholine" else 0.0
    neurons.loc[6, ["nt_p_acetylcholine", "nt_p_gaba"]] = [0.7, 0.3]
    if ref == "malecns@1.0":
        neurons["fafb_783_cell_type"] = [
            None if t == "THIN" else f"F_{rename.get(t, t)}" for t in types
        ]
    ids = neurons["neuron_id"].to_numpy()
    frame = pd.DataFrame(
        {
            "pre": [ids[a] for a, _, _ in edges],
            "post": [ids[b] for _, b, _ in edges],
            "weight": [w for _, _, w in edges],
        }
    )
    write_store(neurons, frame, ref)


@pytest.fixture
def flies(cache: Path) -> Path:
    build("malecns@1.0", EDGES, {})
    other = [e for e in EDGES if e[0] != 6]  # MAYBE does not contact TGT in the other fly
    build("flywire@783", other, {t: f"F_{t}" for t in TYPES})
    return cache


async def call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def attack(claim: dict[str, Any], *attacks: str) -> dict[str, Any]:
    async with Client(server) as client:
        out = await call(client, "state_claim", **claim)
        for name in attacks:
            out = await call(client, "attack_claim", claim_id=out["claim_id"], attack=name)
    return out


def outcome(card: dict[str, Any], name: str) -> str:
    return next(c["outcome"] for c in card["checks"] if c["attack"] == name)


SOLID = {"kind": "path", "source": "SRC", "target": "TGT", "max_hops": 2, "effect": "excites"}


async def test_new_claim_lists_every_check_as_not_run(flies: Path) -> None:
    card = await attack(SOLID)
    assert card["claim"] == "SRC reaches TGT within 2 steps and excites it"
    assert card["status"] == "untested"
    assert {c["outcome"] for c in card["checks"]} == {"not_run"}
    assert {"silencing_simulation", "rewired_brain"} <= {c["attack"] for c in card["checks"]}
    assert "stricter_threshold" in card["attacks_left"]
    assert "silencing_simulation" not in card["attacks_left"]


async def test_solid_claim_survives_every_available_attack(flies: Path) -> None:
    card = await attack(
        SOLID, "stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd"
    )
    for name in ("stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd"):
        assert outcome(card, name) == "held", (name, card["checks"])
    assert card["status"] == "still_standing"
    assert card["attacks_left"] == []
    assert "not proof" in card["verdict"] and "not run" in card["verdict"].lower()
    assert "_" not in card["verdict"] and "@" not in card["verdict"]  # no internal names
    assert {p["dataset"] for p in card["provenance"]} == {"malecns@1.0", "flywire@783"}


async def test_strength_is_the_product_of_input_fractions(flies: Path) -> None:
    card = await attack(SOLID)
    # MID gets 100 (50 per SRC neuron); TGT-left gets 70, TGT-right 76, 40 of each from MID.
    want = 0.5 * (40 / 70 + 40 / 76) / 2
    assert card["opening"]["numbers"]["strength_per_source_neuron"] == pytest.approx(want, rel=1e-3)


async def test_thin_one_sided_claim_breaks(flies: Path) -> None:
    claim = {"kind": "path", "source": "THIN", "target": "TGT", "max_hops": 1}
    card = await attack(claim, "stricter_threshold", "each_side", "other_fly")
    assert outcome(card, "stricter_threshold") == "broke"
    assert outcome(card, "each_side") == "weakened"
    assert outcome(card, "other_fly") == "inconclusive"  # no name there: never a pass or fail
    assert card["status"] == "killed"
    assert "sign_guesses" not in card["attacks_left"]  # the claim says nothing about sign


async def test_uncertain_transmitter_and_missing_in_other_fly(flies: Path) -> None:
    claim = {"kind": "path", "source": "MAYBE", "target": "TGT", "max_hops": 1, "effect": "excites"}
    card = await attack(claim, "sign_guesses")
    assert outcome(card, "sign_guesses") == "weakened"
    assert card["status"] == "wounded"
    card = await attack(claim, "other_fly")
    assert outcome(card, "other_fly") == "broke"


async def test_a_claim_true_of_everyone_is_not_special(cache: Path) -> None:
    peers = [(len(TYPES) + i, t, 60) for i in range(PEERS) for t in (3, 4)]
    build("malecns@1.0", EDGES + peers, {})
    card = await attack({**SOLID, "effect": None}, "the_crowd")
    assert outcome(card, "the_crowd") == "not_special"
    assert card["status"] == "true_but_not_special"


async def test_false_claim_is_dead_on_arrival(flies: Path) -> None:
    card = await attack({**SOLID, "max_hops": 1})
    assert card["status"] == "false_at_the_start"
    assert card["attacks_left"] == []
    assert "2 steps" in card["repair_hint"]
    assert card["repair_hint"].startswith("Untested alternative, do not cite yet:")


async def test_wrong_sign_is_false_at_the_start(flies: Path) -> None:
    assert (await attack({**SOLID, "effect": "inhibits"}))["status"] == "false_at_the_start"


async def test_top_input_and_top_output_claims(flies: Path) -> None:
    card = await attack(
        {"kind": "top_input", "source": "MID", "target": "TGT", "top_k": 1},
        "stricter_threshold",
        "other_fly",
        "each_side",
    )
    assert card["claim"] == "MID is the top input of TGT"
    assert card["status"] == "still_standing"
    assert "the_crowd" not in card["attacks_left"]  # a rank already compares with the others
    card = await attack({"kind": "top_input", "source": "MAYBE", "target": "TGT", "top_k": 1})
    assert card["status"] == "false_at_the_start"
    assert card["opening"]["numbers"]["rank"] == 2
    card = await attack({"kind": "top_output", "source": "SRC", "target": "MID", "top_k": 1})
    assert card["status"] == "untested"


async def test_repeating_an_attack_points_to_the_ones_left(flies: Path) -> None:
    async with Client(server) as client:
        card = await call(client, "state_claim", **SOLID)
        args = {"claim_id": card["claim_id"], "attack": "each_side"}
        await call(client, "attack_claim", **args)
        again = await client.call_tool("attack_claim", args)
    assert again.is_error
    text = " ".join(getattr(c, "text", "") for c in again.content)
    assert "already" in text and "the_crowd" in text and "each_side" in text


async def test_unknown_claim_id_says_state_it_again(flies: Path) -> None:
    async with Client(server) as client:
        r = await client.call_tool("attack_claim", {"claim_id": "nope", "attack": "each_side"})
    assert r.is_error and "state_claim" in " ".join(getattr(c, "text", "") for c in r.content)


async def test_other_fly_not_cached_is_inconclusive(cache: Path) -> None:
    build("malecns@1.0", EDGES, {})
    card = await attack(SOLID, "other_fly")
    assert outcome(card, "other_fly") == "inconclusive"
    assert "flyconn data pull" in next(
        c["headline"] for c in card["checks"] if c["attack"] == "other_fly"
    )


async def test_prompt_offers_three_claims_and_forbids_own_verdicts() -> None:
    async with Client(server) as client:
        prompts = (await client.list_prompts()).prompts
        assert "reviewer_2" in {p.name for p in prompts}
        text = getattr((await client.get_prompt("reviewer_2")).messages[0].content, "text", "")
    assert "LC4" in text and "LB3c" in text and "never decide" in text
    assert simple.FIRST in text


@pytest.mark.parametrize("module", ["simple", "reviewer", "claim_page"])
def test_modules_import_in_any_order(module: str) -> None:
    subprocess.run([sys.executable, "-c", f"import flyconn_mcp.{module}"], check=True)


async def test_uneven_reconstruction_is_flagged(cache: Path) -> None:
    build("malecns@1.0", [(0, 2, 50), (2, 3, 400), (2, 4, 40)], {})
    card = await attack(SOLID, "each_side")
    assert "less completely reconstructed" in card["latest"]["headline"]


MANY = {f"P{i:02d}": "MANY" for i in range(PEERS)}
MANY_CLAIM = {"kind": "path", "source": "MANY", "target": "TGT", "max_hops": 1}


def many(cache: Path, here: int, there: int) -> None:
    """MANY has 25 neurons; ``here`` / ``there`` of them contact both TGT neurons."""
    links = {n: [(len(TYPES) + i, t, 60) for i in range(n) for t in (3, 4)] for n in (here, there)}
    build("malecns@1.0", EDGES + links[here], MANY)
    build("flywire@783", EDGES + links[there], {"TGT": "F_TGT", **dict.fromkeys(MANY, "F_MANY")})


@pytest.mark.parametrize(("there", "want"), [(2, "weakened"), (3, "held"), (25, "held")])
async def test_a_few_neurons_in_the_other_fly_do_not_count_as_held(
    cache: Path, there: int, want: str
) -> None:
    """The line is 1 in 10 of the source neurons: 2 of 25 is thin, 3 of 25 is not."""
    many(cache, 25, there)
    card = await attack(MANY_CLAIM, "other_fly")
    assert outcome(card, "other_fly") == want
    assert f"{there} of 25" in card["latest"]["headline"]
    assert ("thin" in card["latest"]["headline"]) is (want == "weakened")
    assert card["status"] == ("wounded" if want == "weakened" else "still_standing")


async def test_thin_from_the_start_never_ends_still_standing(cache: Path) -> None:
    many(cache, 1, 25)
    card = await attack(MANY_CLAIM, "stricter_threshold", "each_side")
    assert outcome(card, "stricter_threshold") == outcome(card, "each_side") == "weakened"
    assert card["status"] == "wounded"


async def test_an_inconclusive_check_leaves_the_claim_not_settled(cache: Path) -> None:
    build("malecns@1.0", EDGES, {})  # no second fly
    card = await attack(
        SOLID, "stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd"
    )
    assert card["status"] == "undecided"
    assert "Not settled: other fly" in card["verdict"]


async def test_menu_is_ready_to_show(flies: Path) -> None:
    card = await attack(SOLID, "each_side")
    assert len(card["menu"]) == len(card["attacks_left"]) + 1 and "stop" in card["menu"][-1]
    # 3 was used; the others keep their numbers
    assert [m[:2] for m in card["menu"][:-1]] == ["1.", "2.", "4.", "5."]
    assert not any("_" in m or "hop" in m for m in card["menu"])


async def finish(claim: dict[str, Any], *attacks: str) -> dict[str, Any]:
    async with Client(server) as client:
        out = await call(client, "state_claim", **claim)
        for name in attacks:
            await call(client, "attack_claim", claim_id=out["claim_id"], attack=name)
        return await call(client, "finish_claim", claim_id=out["claim_id"])


async def test_uneven_target_gets_the_side_check_before_the_final_card(cache: Path) -> None:
    build("malecns@1.0", [(0, 2, 50), (2, 3, 400), (5, 4, 40), (6, 4, 3)], {})
    claim = {**SOLID, "effect": None}
    started = await attack(claim)
    assert "40 input synapses in connections of 5 or more (43 in all)" in started["caution"]
    assert "source neurons" not in started["caution"]  # no left/right result before it is run
    assert outcome(await finish(claim, "the_crowd"), "each_side") == "weakened"


async def test_even_target_keeps_skipped_checks_not_run(flies: Path) -> None:
    assert outcome(await finish(SOLID, "the_crowd"), "each_side") == "not_run"


@pytest.mark.parametrize("bad", [{"top_k": 0}, {"top_k": -5}, {"max_hops": 0}, {"min_weight": 1}])
def test_impossible_settings_are_rejected(bad: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        Claim(kind="top_input", source="A", target="B", **bad)


def test_an_unused_setting_does_not_change_the_id() -> None:
    a = Claim(kind="top_input", source="A", target="B")
    assert a.id == Claim(kind="top_input", source="A", target="B", max_hops=2).id


def _split(left: int, right: int, own: tuple[int, int] | None, n: int, connected: int) -> str:
    sides = {
        side: {
            "source_neurons_with_a_route": k,
            "source_neurons": n,
            "same_side_connected": k if own else 0,
            "same_side_total": own[i] if own else 0,
        }
        for i, (side, k) in enumerate((("left", left), ("right", right)))
    }
    return reviewer.side_split(sides, connected, "cells", "TGT")


def test_side_split_says_what_the_two_numbers_are() -> None:
    assert _split(71, 55, (71, 55), 126, 126) == (
        "All 126 cells connect, each to its own side: all 71 on the left to the left TGT, and "
        "all 55 on the right to the right TGT."
    )
    assert "14 of the 143 on the left" in _split(14, 32, (143, 142), 285, 46)
    assert _split(11, 0, None, 23, 11) == (
        "11 of the 23 cells connect, and only to the left TGT. None connect to the right TGT."
    )
    # Overlapping sides: 15 + 18 is more than the 19 that connect, so say how many do both.
    assert _split(15, 18, None, 23, 19) == (
        "19 of the 23 cells connect: 1 only to the left TGT, 4 only to the right TGT, and 14 to "
        "both."
    )
    assert _split(0, 0, None, 23, 0) == "None of the 23 cells connect to either side."


async def test_every_check_carries_its_pass_mark(flies: Path) -> None:
    card = await attack(SOLID, "each_side")
    marks = {c["attack"]: c["pass_mark"] for c in card["checks"]}
    assert all(marks[a] for a in reviewer.ASKS)
    assert "1 in 10" in card["latest"]["pass_mark"]


def test_simple_prompt_forbids_reading_source_and_hooks_do_not_spoil() -> None:
    assert "Never open files" in simple.PROMPT and "parts of one group" in simple.PROMPT
    for hook in simple.HOOKS.values():
        assert not any(x in hook.lower() for x in ("held", "broke", "weak", "special", "survive"))

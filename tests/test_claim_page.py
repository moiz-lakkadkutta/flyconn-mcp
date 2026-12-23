"""The saved claim card: wording from the computed status, not-run rows, rerun, no overwrites."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from test_reviewer import SOLID, build, flies  # noqa: F401  (fixture)

from flyconn_mcp import claim_page, reviewer
from flyconn_mcp.reviewer import Claim, Session

THIN = Claim(kind="path", source="THIN", target="TGT", max_hops=1)


def run(claim: Claim, *attacks: str) -> Session:
    card = reviewer.state_claim(claim)
    for a in attacks:
        reviewer.attack_claim(card.claim_id, a)  # type: ignore[arg-type]
    return reviewer.open_session(card.claim_id)


def words(html: str) -> str:
    body = html[html.index("<body>") :]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))


def test_killed_card_says_what_to_do_and_shows_gaps(flies: Path) -> None:  # noqa: F811
    html = claim_page.render(run(THIN, "stricter_threshold"))
    text = words(html)
    assert "In MaleCNS v1.0, THIN reaches TGT directly" in text
    assert "Killed by the stricter threshold" in text
    assert "Do not cite this as worded." in text and "link vanishes" in text
    assert html.count('class="row not_run"') == 5  # other fly, sides, crowd, two simulations
    assert "convention" in text and "Checks run: 1. Not run: 5." in text


def test_every_status_has_advice(flies: Path) -> None:  # noqa: F811
    solid = Claim(**SOLID)  # type: ignore[arg-type]
    every = ("stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd")
    assert "Do not cite this yet" in words(claim_page.render(run(solid)))
    assert "Still standing so far" in words(claim_page.render(run(solid, "each_side")))
    assert "You can cite this as a wiring result" in words(claim_page.render(run(solid, *every)))
    wrong = solid.model_copy(update={"max_hops": 1})
    text = words(claim_page.render(run(wrong)))
    assert "False as stated" in text and "Untested alternative, do not cite yet:" in text
    maybe = Claim(kind="path", source="MAYBE", target="TGT", max_hops=1, effect="excites")
    assert "Weakened, not killed" in words(claim_page.render(run(maybe, "sign_guesses")))
    assert "not true in the other fly" in words(claim_page.render(run(maybe, "other_fly")))
    assert "No clear answer" in words(claim_page.render(run(THIN, "other_fly")))
    top = Claim(kind="top_input", source="MID", target="TGT")
    text = words(claim_page.render(run(top, "stricter_threshold", "other_fly", "each_side")))
    assert "rank 1 of" in text and "The crowd does not apply" in text


def test_rerun_command_rebuilds_the_same_card(
    flies: Path,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "cards"
    saved = claim_page.save(run(THIN, "stricter_threshold", "each_side"), out)
    before = Path(saved.path).read_text()
    claim_page.rerun([*shlex.split(saved.rerun)[4:], "--out", str(out)])
    assert capsys.readouterr().out.strip().endswith(saved.path)
    assert [p.read_text() for p in out.iterdir()] == [before]


def test_a_different_card_is_not_overwritten(flies: Path, tmp_path: Path) -> None:  # noqa: F811
    first = claim_page.save(run(THIN, "stricter_threshold"), tmp_path / "c")
    second = claim_page.save(run(THIN), tmp_path / "c")
    assert first.path != second.path and Path(first.path).exists()


def test_names_are_escaped(cache: Path) -> None:
    build("malecns@1.0", [(0, 2, 50)], {"SRC": "<b>x"})
    html = claim_page.render(run(Claim(kind="path", source="<b>x", target="MID", max_hops=1)))
    assert "<b>x" not in html and "&lt;b&gt;x" in html


def test_card_names_the_basis_of_the_transmitter_redraws(flies: Path) -> None:  # noqa: F811
    """The same seed redraws differently on a store without full probabilities, so say which."""
    solid = Claim(**SOLID)  # type: ignore[arg-type]
    assert "each transmitter's predicted probability" in words(
        claim_page.render(run(solid, "sign_guesses"))
    ).replace("&#x27;", "'")


def test_command_survives_the_line_break_markup(flies: Path) -> None:  # noqa: F811
    s = run(THIN, "stricter_threshold", "each_side")
    code = re.search(r"<code>(.*?)</code>", claim_page.render(s))
    assert code and re.sub(r"<[^>]+>", "", code[1]) == claim_page.command(s)

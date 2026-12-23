"""The saved claim card: wording from the computed status, not-run rows, rerun, no overwrites."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from test_reviewer import (  # noqa: F401  (flies is a fixture)
    EDGES,
    MANY_CLAIM,
    SOLID,
    build,
    flies,
    many,
)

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
    assert "Killed by the stronger links check" in text
    assert "Do not cite this as worded." in text and "link vanishes" in text
    assert html.count('class="row not_run"') == 5  # other fly, sides, crowd, two simulations
    assert "convention" in text and "Checks run: 1. Not run: 5." in text


def test_every_status_has_advice(flies: Path) -> None:  # noqa: F811
    solid = Claim(**SOLID)  # type: ignore[arg-type]
    every = ("stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd")
    assert "Do not cite this yet" in words(claim_page.render(run(solid)))
    assert "Still standing so far" in words(claim_page.render(run(solid, "each_side")))
    assert "Still standing, 2 checks not run" in words(claim_page.render(run(solid, *every)))
    wrong = solid.model_copy(update={"max_hops": 1})
    text = words(claim_page.render(run(wrong)))
    assert "False as stated" in text and "Untested alternative, do not cite yet:" in text
    maybe = Claim(kind="path", source="MAYBE", target="TGT", max_hops=1, effect="excites")
    assert "Weakened, not killed" in words(claim_page.render(run(maybe, "sign_guesses")))
    assert "not true in the other fly" in words(claim_page.render(run(maybe, "other_fly")))
    assert "Not settled" in words(claim_page.render(run(THIN, "other_fly")))
    top = Claim(kind="top_input", source="MID", target="TGT")
    text = words(claim_page.render(run(top, "stricter_threshold", "other_fly", "each_side")))
    assert "rank 1 of" in text and "The crowd check does not apply" in text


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


def test_inconclusive_or_thin_never_reads_as_support(cache: Path) -> None:
    build("malecns@1.0", EDGES, {})
    solid = Claim(**SOLID)  # type: ignore[arg-type]
    every = ("stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd")
    text = words(claim_page.render(run(solid, *every)))
    assert "Not settled" in text and "Do not cite this as confirmed." in text
    assert "Could not decide: other fly" in text and "supports this" not in text


def test_thin_evidence_shows_its_count_on_the_card(cache: Path) -> None:
    many(cache, 25, 1)
    text = words(claim_page.render(run(Claim(**MANY_CLAIM), "stricter_threshold", "other_fly")))  # type: ignore[arg-type]
    assert "Weakened, not killed" in text
    assert "Weakest count in any check: 1 of 25 MANY neurons connect (in FlyWire 783)" in text
    assert "conventions" in text and "1 in 10" in text


def test_card_explains_cells_effect_and_limits(flies: Path) -> None:  # noqa: F811
    solid = Claim(**SOLID)  # type: ignore[arg-type]
    text = words(claim_page.render(run(solid, "the_crowd")))
    assert "SRC: 2 sensory neurons." in text
    assert "net excitatory (predicted transmitter)" in text
    assert "up to 20% as weakened" in text
    assert "hop" not in text.replace("--max-hops", "")
    wrong = words(claim_page.render(run(solid.model_copy(update={"effect": "inhibits"}))))
    assert "predicted effect is the opposite" in wrong


def test_not_run_never_comes_with_a_result(cache: Path, tmp_path: Path) -> None:
    build("malecns@1.0", [(0, 2, 50), (2, 3, 400), (5, 4, 40)], {})
    claim = Claim(kind="path", source="SRC", target="TGT", max_hops=2)
    assert "Right TGT" not in words(claim_page.render(run(claim)))
    saved = claim_page.save(reviewer.open_session(claim.id), tmp_path / "c")  # runs the check
    html = Path(saved.path).read_text()
    assert "Both sides Weakened" in words(html) and "None connect to the right TGT." in words(html)
    claim_page.rerun([*shlex.split(saved.rerun)[4:], "--out", str(tmp_path / "c")])
    assert [p.read_text() for p in (tmp_path / "c").iterdir()] == [html]


CARD = ["path", "THIN", "TGT", "--max-hops", "1"]


def test_repeated_and_spaced_attacks_still_save(
    flies: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    names = "each_side, stricter_threshold,each_side"
    claim_page.rerun([*CARD, "--attacks", names, "--out", str(tmp_path / "c")])
    assert "Checks run: 2." in words(next((tmp_path / "c").iterdir()).read_text())


@pytest.mark.parametrize(
    ("extra", "says"),
    [
        (["--attacks", "each_side,nope"], "Unknown attack 'nope'"),
        (["--attacks", "sign_guesses"], "does not apply"),
        (["--top-k", "0"], "--top-k"),
        (["--top-k", "-5"], "--top-k"),
        (["--max-hops", "9"], "--max-hops"),
    ],
)
def test_bad_input_is_refused_before_any_work(
    flies: Path,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    extra: list[str],
    says: str,
) -> None:
    monkeypatch.setattr(reviewer, "state_claim", lambda c: pytest.fail("work was started"))
    with pytest.raises(SystemExit) as stop:
        claim_page.rerun([*CARD, "--out", str(tmp_path / "c"), *extra])
    assert stop.value.code in (1, 2) and says in capsys.readouterr().err


def test_unusable_folder_and_ctrl_c_are_one_line(
    flies: Path,  # noqa: F811
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "afile").touch()
    (tmp_path / "ro").mkdir(mode=0o555)
    for name in ("afile", "ro"):
        with pytest.raises(SystemExit) as stop:
            claim_page.rerun([*CARD, "--out", str(tmp_path / name)])
        err = capsys.readouterr().err
        assert stop.value.code == 1 and name in err and err.count("\n") == 1
    for exc in (KeyboardInterrupt(), RuntimeError("Query interrupted")):

        def interrupt(c: Claim, exc: BaseException = exc) -> None:
            raise exc

        monkeypatch.setattr(reviewer, "state_claim", interrupt)
        with pytest.raises(SystemExit) as stop:
            claim_page.rerun([*CARD, "--out", str(tmp_path / "c")])
        assert stop.value.code == 130 and "no card saved" in capsys.readouterr().err

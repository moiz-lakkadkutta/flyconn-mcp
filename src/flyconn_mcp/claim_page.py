"""The claim card as one printable HTML page, and the command that rebuilds it.

Design: docs/reviewer-2.md ("A+"). Colour marks only the checks that were not run. Every word
of advice is chosen here from the computed status, never by the assistant.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import os
import re
import shlex
from html import escape
from importlib.resources import files
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, Field, ValidationError

from flyconn_mcp import reviewer, simple
from flyconn_mcp.reviewer import (
    ASKS,
    CROWD_HELD,
    CROWD_WEAKENED,
    NAMES,
    NOT_AVAILABLE,
    SIGN_HELD,
    SIGN_WEAKENED,
    THIN_SHARE,
    Check,
    Claim,
    Session,
    found_words,
    is_thin,
    label,
    named,
    side_words,
)

OUTCOMES = {
    "held": "Held",
    "weakened": "Weakened",
    "broke": "Broke",
    "not_special": "Not special",
    "inconclusive": "Inconclusive",
    "not_run": "Not run",
}
# What the cells of the suggested claims are known for; from published work, not this tool.
KNOWN_FOR = {
    "LB3c": "taste sugar and water",
    "LC4": "respond to something looming",
    "MN9": "extend the mouthparts to feed",
    "DNp01": "the giant fiber, triggers escape",
}
MARKS = {
    "broke": '<path d="M5 5L25 25M25 5L5 25" stroke-width="5"/>',
    "held": '<path d="M4 16L12 25L27 6" stroke-width="5"/>',
    "weakened": '<path d="M3 18L10 10L18 20L27 11" stroke-width="4"/>',
    "inconclusive": '<circle cx="15" cy="15" r="11" stroke-width="3" stroke-dasharray="5 4"/>',
    "not_special": '<path d="M4 11H26M4 20H26" stroke-width="4.5"/>',
    "not_run": '<rect x="3" y="3" width="24" height="24" fill="#fff" stroke-width="3"/>',
}
MAX_DOTS = 40


class SavedCard(BaseModel):
    path: str = Field(description="The saved HTML file. Give this to the user.")
    rerun: str = Field(description="Command that rebuilds the card, run in the flyconn-mcp folder.")
    say: str | None = Field(
        default=None, description="Simple version: send the user exactly this text."
    )


def _count(t: dict[str, Any]) -> str:
    return f"{t['source_neurons_with_a_route']} of {t['source_neurons']}"


def _weakness(s: Session, attack: str) -> str:
    """Why one check weakened the claim."""
    n = s.results[attack].numbers
    few = f"fewer than 1 in {1 / THIN_SHARE:.0f} source neurons"
    if attack == "stricter_threshold":
        for k, t in n.items():
            if not t["true"]:
                return f"It fails at {k}+ synapses."
            if is_thin(t):
                return f"At {k}+ synapses, {few} connect ({_count(t)})."
    if attack == "other_fly":
        return f"In the other fly, {few} connect ({_count(n)})."
    if attack == "each_side":
        if not all(t["true"] for t in n.values()):
            return "It holds for one side of the brain only."
        return f"On one side, {few} connect."
    if attack == "the_crowd":
        return f"{n['share_at_least_as_strong']:.0%} of comparable neuron types do as well."
    return "Too many redraws of the predicted transmitters change the effect."


def _headline(s: Session) -> tuple[str, str, str]:
    """Title, what to do with the claim, and why, from the computed status."""
    c = s.claim
    status, _ = reviewer.verdict(s)
    todo = [a for a in reviewer._applicable(c) if a not in s.results]  # pyright: ignore[reportPrivateUsage]
    by = {k: reviewer.by_outcome(s).get(k, []) for k in OUTCOMES}
    unsure = f" Could not decide: {named(by['inconclusive'])}." if by["inconclusive"] else ""
    also = f" Also weakened by: {named(by['weakened'])}." if by["weakened"] else ""
    if status == "false_at_the_start":
        why = f"It is not true even at {c.min_weight}+ synapses."
        if s.opening.numbers.get("net_signed"):
            why = "The cells do connect this way, but the predicted effect is the opposite."
        return "False as stated", "Do not cite this.", why
    if status == "untested":
        return "Not attacked yet", "Do not cite this yet.", "It is true as stated, but untested."
    if status == "killed":
        first = by["broke"][0]
        vanished = c.kind == "path" and not any(
            t.get("strength_per_source_neuron", 0)
            for t in s.results[first].numbers.values()
            if isinstance(t, dict)
        )
        why = {
            "stricter_threshold": "The link vanishes when only stronger connections count."
            if vanished
            else "It stops being true when only stronger connections count.",
            "sign_guesses": "Most redraws of the predicted transmitters do not give that effect.",
            "other_fly": "It is not true in the other fly.",
            "each_side": "It is not true for either side of the brain alone.",
        }[first]
        checks = "check" if len(by["broke"]) == 1 else "checks"
        return (
            f"Killed by the {named(by['broke'])} {checks}",
            "Do not cite this as worded.",
            why + also + unsure,
        )
    if status == "true_but_not_special":
        share = s.results["the_crowd"].numbers["share_at_least_as_strong"]
        return (
            "True, but not special",
            "Do not cite this as a special link.",
            f"{share:.0%} of comparable neuron types do at least as well." + also + unsure,
        )
    if status == "wounded":
        why = " ".join(_weakness(s, a) for a in by["weakened"])
        return "Weakened, not killed", "Cite this only with its weak points.", why + unsure
    more = f" {len(todo)} more can still be run." if todo else ""
    if status == "undecided":
        held = f" Held: {named(by['held'])}." if by["held"] else ""
        return "Not settled", "Do not cite this as confirmed.", unsure.strip() + held + more
    if todo:
        rest = f"{len(todo)} more {'check' if len(todo) == 1 else 'checks'} can still be run."
        return "Still standing so far", "Do not cite this yet.", rest
    return (
        f"Still standing, {len(NOT_AVAILABLE)} checks not run",
        "The wiring in these data supports this.",
        f"If you cite it, give the counts below and say what was not run: "
        f"{named(list(NOT_AVAILABLE))}.",
    )


def _fewest(s: Session) -> str:
    """The smallest share of source neurons in any test, so thin evidence cannot hide."""
    c = s.claim
    who = c.source if c.kind == "top_output" else c.target
    tests: list[tuple[str, dict[str, Any]]] = [(f"at {c.min_weight}+ synapses", s.opening.numbers)]
    if r := s.results.get("stricter_threshold"):
        tests += [(f"at {k}+ synapses", t) for k, t in r.numbers.items()]
    if (r := s.results.get("other_fly")) and "source_neurons" in r.numbers:
        tests.append((f"in {label(str(r.numbers['dataset']))}", r.numbers))
    sides = s.results["each_side"].numbers if "each_side" in s.results else {}
    if c.kind == "path" and sides and reviewer.own_sides(sides):
        # Each neuron connects on its own side, so count each side against its own total.
        sides = {k: {**t, "source_neurons": t["same_side_total"]} for k, t in sides.items()}
        tests += [(f"{k} side", t) for k, t in sides.items()]
    else:
        tests += [(f"to the {k} {who}", t) for k, t in sides.items()]
    where, t = min(
        tests, key=lambda x: x[1]["source_neurons_with_a_route"] / x[1]["source_neurons"]
    )
    text = f"{_count(t)} {c.source} neurons connect ({where})"
    if t.get("synapses"):
        text += f", {t['synapses']:,} synapses in all"
    return text


def _dots(k: int, n: int) -> str:
    """k of n as filled and empty dots, or as a bar when there are too many to count."""
    label = f'role="img" aria-label="{k} of {n}"'
    if n > MAX_DOTS:
        return (
            f'<svg {label} class="dots" width="240" height="14" viewBox="0 0 240 14">'
            '<rect x="1" y="2" width="238" height="10" fill="none" stroke="#10243f"/>'
            f'<rect x="1" y="2" width="{238 * k / n:.1f}" height="10" fill="#10243f"/></svg>'
        )
    rows = (n + 23) // 24
    circles = "".join(
        f'<circle cx="{5 + i % 24 * 10}" cy="{7 + i // 24 * 13}" r="3.7" stroke="#10243f" '
        f'stroke-width="1.3" fill="{"#10243f" if i < k else "none"}"/>'
        for i in range(n)
    )
    h = rows * 13 + 1
    return (
        f'<svg {label} class="dots" width="240" height="{h}" viewBox="0 0 240 {h}">{circles}</svg>'
    )


def _evidence(s: Session, r: Check) -> str:
    """The right-hand column of one row, as HTML."""
    c, n = s.claim, r.numbers
    if r.outcome == "inconclusive" and not n:
        return f"<p>{escape(r.headline)}</p>"
    if r.attack == "stricter_threshold":
        tests = {str(c.min_weight): {"true": True, **s.opening.numbers}, **n}
        if c.kind != "path":
            lines = [f"{k}+ synapses: {found_words(c.kind, t)}." for k, t in tests.items()]
            return "".join(f"<p>{escape(x)}</p>" for x in lines)
        return "".join(
            f'<div class="count"><span>{k}+ synapses</span>'
            f"{_dots(t['source_neurons_with_a_route'], t['source_neurons'])}"
            f"<span>{t['source_neurons_with_a_route']} of {t['source_neurons']}</span></div>"
            for k, t in tests.items()
        ) + (
            ""
            if c.effect is None
            else "<p>Predicted net effect: "
            + "; ".join(
                f"{'excitatory' if t.get('net_signed', 0) > 0 else 'inhibitory'} at {k}+"
                for k, t in n.items()
                if t.get("net_signed")
            )
            + ".</p>"
        )
    if r.attack == "other_fly":
        ref = label(str(n["dataset"]))
        names = n["names"]
        text = f"{'True' if n['true'] else 'Not true'} in {ref}: {found_words(c.kind, n)}."
        if r.outcome == "inconclusive":
            text = f"No exact match in {ref}: {n['loose']}. "
            text += f"For that broader type, {found_words(c.kind, n)}."
        elif renamed := [f"{k} is named {v} there" for k, v in names.items() if k != v]:
            text += f" {', '.join(renamed)}."
        return f"<p>{escape(text)}</p>"
    if r.attack == "each_side":
        return f"<p>{escape(f'{side_words(c, n, s.opening)} {s.uneven}'.strip())}</p>"
    if r.attack == "the_crowd":
        group = str(n["peer_group"]).replace("_", " ")
        return (
            f"<p>{n['share_at_least_as_strong']:.1%} of {n['peer_types']} other {escape(group)} "
            f"types reach {escape(c.target)} at least as strongly. Up to {CROWD_HELD:.0%} "
            f"counts as held, up to {CROWD_WEAKENED:.0%} as weakened. "
            f"{n['share_that_reach']:.0%} reach it at all.</p>"
        )
    if r.attack == "sign_guesses":
        extra = (
            " Each neuron is redrawn alone, so an error shared by the whole type would not show."
        )
        return f"<p>{escape(r.headline + extra)}</p>"
    return f"<p>{escape(r.headline)}</p>"


def _row(name: str, outcome: str, evidence: str) -> str:
    return (
        f'<section class="row {outcome}"><svg aria-hidden="true" class="mark" viewBox="0 0 30 30" '
        f'fill="none" stroke="#10243f">{MARKS[outcome]}</svg><h2>{NAMES[name]} '
        f'<strong>{OUTCOMES[outcome]}</strong></h2><div class="evidence">{evidence}</div></section>'
    )


def _methods(c: Claim) -> str:
    text = (
        f"A connection counts if one neuron makes {c.min_weight} or more synapses on another; the "
        "same number is used in both flies, though they were imaged and traced differently. "
    )
    if c.kind == "path":
        text += (
            "A step is one connection. The claim is true if at least one source neuron has a "
            "route. A route's strength multiplies, step by step, the share of the receiving "
            "neuron's input synapses; “as strongly” compares the sum over routes, averaged per "
            "source neuron, between types of the same class. "
        )
    else:
        text += "Rank orders partner types by their total synapses over those connections. "
    few = f"{1 / THIN_SHARE:.0f}"
    limits = [
        f"“thin” below 1 in {few} source neurons (never counts as held; cannot apply to types "
        f"of {few} or fewer, so read the count)"
    ]
    limits.append("2 and 4 times the synapses")
    if c.effect:
        limits.append(f"{SIGN_HELD:.0%} and {SIGN_WEAKENED:.0%} of redraws")
    if c.kind == "path":
        limits.append(f"{CROWD_HELD:.0%} and {CROWD_WEAKENED:.0%} of the crowd")
    text += f"These limits are conventions, not measured cut-offs: {'; '.join(limits)}."
    if c.effect:
        text += (
            " Predicted effect: acetylcholine excites; GABA, glutamate and histamine inhibit; "
            "others count as exciting."
        )
    return text


def _plain(s: Session) -> str:
    """The small print for someone outside the field."""
    few = f"{1 / THIN_SHARE:.0f}"
    text = (
        "This card checks one sentence against wiring maps of fruit fly brains. A map shows which "
        "cells touch, not what a living fly does. Neurons are the brain's cells; synapses are the "
        f"contact points between them; {s.claim.source} neurons are the cells the claim starts "
        "from; a step is one link between two cells. “Held” means the claim passed a mark we "
        "chose ourselves, "
        f"often a low one: 1 in {few} of those cells still connecting is enough. “Not run” means "
        "nobody checked it here, so it is not a pass. "
    )
    if s.repair:
        text += "The untested alternative fits the map, but nobody has tried to break it. "
    return text + "The last two lines let someone else repeat this exactly."


def _cells(s: Session) -> str:
    """What the two cell types are, from the dataset's own labels."""
    w = reviewer.load(s.claim.dataset)
    out: list[str] = []
    for t in (s.claim.source, s.claim.target):
        at = w.ids(t)
        kinds = w.neurons["super_class"].iloc[at].mode()
        kind = f" {str(kinds.iloc[0]).replace('_', ' ')}" if len(kinds) else ""
        known = f" ({KNOWN_FOR[t]})" if t in KNOWN_FOR else ""
        out.append(f"{t}: {len(at)}{kind} neuron{'s' if len(at) != 1 else ''}{known}.")
    maps = {
        "malecns@1.0": "a wiring map of one male fruit fly's brain and nerve cord",
        "flywire@783": "a wiring map of one female fruit fly's brain",
    }
    if about := maps.get(s.claim.dataset):
        out.append(f"{label(s.claim.dataset)} is {about}.")
    return " ".join(out)


def command(s: Session) -> str:
    c = s.claim
    parts = ["uv", "run", "flyconn-mcp", "card", c.kind, c.source, c.target]
    parts += ["--max-hops", str(c.max_hops)] if c.kind == "path" else ["--top-k", str(c.top_k)]
    if c.effect:
        parts += ["--effect", c.effect]
    parts += ["--dataset", c.dataset, "--min-weight", str(c.min_weight)]
    if asked := [a for a in ASKS if a in s.results and a not in s.auto]:
        every = asked == reviewer._applicable(c)  # pyright: ignore[reportPrivateUsage]
        parts += ["--attacks", "all" if every else ",".join(asked)]
    return shlex.join(parts)


def _code(cmd: str) -> str:
    """The command with line breaks allowed only between words and after commas."""
    return " ".join(
        "<wbr>".join(f"<span>{escape(x)}</span>" for x in re.findall(r"[^,]*,|[^,]+$", part))
        for part in cmd.split(" ")
    )


CSS = """
@font-face{font-family:"Schibsted Grotesk";font-weight:400 900;src:url(data:font/woff2;base64,FONT)}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:#fff;color:#10243f;font:16px/1.42 "Schibsted Grotesk",Helvetica,sans-serif;
overflow-wrap:break-word}
main{max-width:794px;margin:0 auto;padding:44px 48px}
header,footer{padding:0 18px}
p{margin:0}
.claim{font-size:20px}
h1{margin:12px 0 10px;font-size:56px;line-height:1.02;font-weight:800;letter-spacing:-.02em;
text-wrap:balance}
.advice{font-size:22px;line-height:1.3;max-width:620px}
.cells{font-size:15px}
.fewest{margin-top:10px;font-size:17px}
.ran{margin:6px 0 22px}
.row{display:grid;grid-template-columns:30px 178px minmax(0,1fr);gap:14px;padding:16px 18px;
border-top:2px solid #10243f;break-inside:avoid}
.not_run{background:#ffb000;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.mark{width:30px;height:30px}
h2{margin:0;font-size:17px;line-height:1.3;font-weight:500}
h2 strong{display:block;font-size:20px;line-height:1.2;font-weight:800}
.not_run h2 strong{font-size:26px}
.evidence{font-size:15px;padding-top:2px}
.count{display:grid;grid-template-columns:100px 240px auto;gap:8px;align-items:center;
justify-content:start;white-space:nowrap}
.dots{max-width:100%}
footer{border-top:2px solid #10243f;padding:16px 18px 0;font-size:13px}
footer p+p{margin-top:8px}
.next{font-size:16px}
header .next{margin-bottom:22px}
code{font:12px/1.4 ui-monospace,Menlo,monospace}code span{white-space:nowrap}
button{font:inherit;font-weight:700;min-height:44px;padding:0 18px;margin-top:16px;cursor:pointer;
color:#10243f;background:#fff;border:2px solid #10243f}
button:hover{background:#10243f;color:#fff}
button:focus-visible{outline:4px solid #1a6dd6;outline-offset:3px}
@media(max-width:640px){
main{padding:26px 0}
header,footer{padding-left:20px;padding-right:20px;margin:0}
.claim{font-size:17px}h1{font-size:38px}.advice{font-size:19px}
.row{grid-template-columns:26px minmax(0,1fr);gap:4px 14px;padding:14px 20px}
.mark{width:26px;height:26px}
h2 strong{display:inline;font-size:18px}h2 strong::before{content:" "}
.not_run h2 strong{font-size:22px;display:block}
.evidence{grid-column:2}
.count{grid-template-columns:1fr auto;gap:0 10px;margin-bottom:6px;justify-content:stretch}
.count .dots{grid-row:2;grid-column:1/3}
}
@media print{
@page{margin:10mm}
main{max-width:none;padding:0}button{display:none}body{font-size:13px}
.row{padding-top:6px;padding-bottom:6px}.evidence{font-size:13px;padding-top:0}h1{font-size:36px}
h2{font-size:15px}h2 strong{font-size:17px}.mark{width:24px;height:24px}
.advice{font-size:16px;max-width:none}.claim{font-size:17px}.cells{font-size:13px}
.fewest{margin-top:6px;font-size:14px}.ran{margin-bottom:10px}.not_run h2 strong{font-size:19px}
footer{padding-top:10px;font-size:12px}
footer p+p{margin-top:5px}code{font-size:11px}
}
"""


def render(s: Session, today: datetime.date | None = None) -> str:
    c = s.claim
    title, advice, why = _headline(s)
    e = escape
    not_run = [a for a in reviewer._applicable(c) if a not in s.results]  # pyright: ignore[reportPrivateUsage]
    rows = [_row(a, r.outcome, _evidence(s, r)) for a in ASKS if (r := s.results.get(a))]
    rows += [
        _row(
            a,
            "not_run",
            f"<p>{e(ASKS[a])}"
            + (" You can still run this." if s.opening.true else " No use: the claim is false.")
            + "</p>",
        )
        for a in not_run
    ]
    rows += [_row(a, "not_run", f"<p>{e(t)}</p>") for a, t in NOT_AVAILABLE.items()]
    claim = f"In {label(c.dataset)}, {c.sentence()}"
    start = "True" if s.opening.true else "Not true"
    unclear = sum(r.outcome == "inconclusive" for r in s.results.values())
    ran = (
        f"{start} as stated at {c.min_weight}+ synapses: {found_words(c.kind, s.opening.numbers)}. "
        f"Checks run: {len(s.results)}"
        + (f", of which {unclear} could not decide" if unclear else "")
        + f". Not run: {len(not_run) + len(NOT_AVAILABLE)}."
    )
    foot: list[str] = []
    alternative = ""
    if s.repair:
        alternative = (
            f'<p class="next"><strong>{reviewer.ALTERNATIVE}</strong> '
            f"{e(reviewer.alternative(s))}</p>"
        )
        if s.opening.true:
            foot.append(alternative)
    known = [t for t in (c.source, c.target) if t in KNOWN_FOR]
    skipped = [
        text
        for name, text in (
            (
                "sign_guesses",
                "The transmitter guess check does not apply: the claim names no effect.",
            ),
            (
                "the_crowd",
                "The crowd check does not apply: a rank already compares with other types.",
            ),
        )
        if name not in reviewer._applicable(c)  # pyright: ignore[reportPrivateUsage]
    ]
    cited = (
        [f"What {' and '.join(known)} are known for comes from published work, not this check."]
        if known
        else []
    )
    notes = ["Wiring only: it does not show what the neurons do.", *cited, *skipped]
    foot.append(f"<p><strong>In plain words.</strong> {e(_plain(s))}</p>")
    foot.append(f"<p><strong>For specialists.</strong> {e(' '.join(notes))}</p>")
    foot.append(f"<p>{e(_methods(c))}</p>")
    prov = next(iter(s.prov.values()))
    sets = " and ".join(label(ref) for ref in s.prov)
    date = today or datetime.date.today()
    foot.append(
        f"<p>Claim {c.id}. Data: {e(sets)}. Seed {c.seed}. flyconn {e(prov.flyconn_version)}, "
        f"flyconn-mcp {e(prov.flyconn_mcp_version)}. {date.day} {date:%B %Y}.</p>"
    )
    foot.append(f"<p>Rebuild it in the flyconn-mcp folder: <code>{_code(command(s))}</code></p>")
    fewest = (
        f'<p class="fewest"><strong>Weakest count in any check: {e(_fewest(s))}.</strong></p>'
        if s.opening.true
        else ""
    )
    font = files("flyconn_mcp").joinpath("assets/schibsted-grotesk-latin.woff2").read_bytes()
    css = CSS.replace("FONT", base64.b64encode(font).decode())
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(c.sentence())}: {e(title)}</title>
<style>{css}</style>
</head>
<body>
<main>
<header>
<p class="claim">{e(claim)}</p>
<p class="cells">{e(_cells(s))}</p>
<h1>{e(title)}</h1>
<p class="advice"><strong>{e(advice)}</strong> {e(why)}</p>
{fewest}<p class="ran">{e(ran)}</p>
{"" if s.opening.true else alternative}
</header>
{"".join(rows)}
<footer>
{"".join(foot)}
<button type="button" onclick="print()">Print this card</button>
</footer>
</main>
</body>
</html>
"""


def _folder(out: Path | None) -> Path:
    """The folder for cards, created if needed; a plain error when it cannot be written to."""
    folder = out or Path(os.environ.get("FLYCONN_MCP_CARDS", "~/flyconn-claims"))
    folder = folder.expanduser()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise reviewer.ToolError(f"Cannot use {folder} as a folder: {exc.strerror}.") from exc
    if not os.access(folder, os.W_OK | os.X_OK):
        raise reviewer.ToolError(f"Cannot write to {folder}: permission denied.")
    return folder


def save(s: Session, out: Path | None = None) -> SavedCard:
    """Write the card. An existing different file is never overwritten."""
    folder = _folder(out)
    reviewer.finish_claim(s.claim.id)
    page = render(s)
    stem = re.sub(r"[^A-Za-z0-9]+", "-", f"{s.claim.source}-{s.claim.target}-{s.claim.id}")
    path, n = folder / f"{stem}.html", 1
    try:
        while path.exists() and path.read_text(encoding="utf-8") != page:
            n += 1
            path = folder / f"{stem}-{n}.html"
        path.write_text(page, encoding="utf-8")
    except OSError as exc:
        raise reviewer.ToolError(f"Cannot save {path}: {exc.strerror}.") from exc
    full = str(path.resolve())
    say = f"Saved: {full}\n\n{simple.invitation(s)}" if simple.known(s.claim) else None
    return SavedCard(path=full, rerun=command(s), say=say)


def _wanted(text: str, c: Claim) -> list[str]:
    """The attacks asked for, checked before anything runs; repeats and spaces are fine."""
    names = list(dict.fromkeys(x.strip() for x in text.split(",") if x.strip()))
    can = reviewer._applicable(c)  # pyright: ignore[reportPrivateUsage]
    if "all" in names:
        return can
    for name in names:
        if name not in ASKS:
            raise reviewer.ToolError(
                f"Unknown attack {name!r}; choose from {', '.join(can)}, or all."
            )
        if name not in can:
            raise reviewer.ToolError(
                f"{name} does not apply to this claim; choose from {', '.join(can)}, or all."
            )
    return names


def rerun(argv: list[str]) -> None:
    """``flyconn-mcp card ...``: state a claim, run the named attacks, save the card."""
    p = argparse.ArgumentParser(prog="flyconn-mcp card", description=rerun.__doc__)
    p.add_argument("kind", choices=get_args(reviewer.Kind))
    p.add_argument("source")
    p.add_argument("target")
    p.add_argument("--max-hops", type=int, default=3, help=f"steps, 1 to {reviewer.MAX_HOPS}")
    p.add_argument("--top-k", type=int, default=1, help=f"1 to {reviewer.MAX_RANK}")
    p.add_argument("--effect", choices=get_args(reviewer.Effect))
    p.add_argument("--dataset", default="malecns@1.0")
    p.add_argument("--min-weight", type=int, default=reviewer.BASE_WEIGHT)
    p.add_argument("--attacks", default="", help="comma-separated, or 'all'")
    p.add_argument("--out", type=Path, help="folder (default: ~/flyconn-claims)")
    a = vars(p.parse_args(argv))
    attacks, out = a.pop("attacks"), a.pop("out")
    try:
        claim = Claim(**a)
    except ValidationError as exc:
        first = exc.errors()[0]
        option = str(first["loc"][0]).replace("_", "-")
        p.error(f"--{option}: {first['msg'].lower()}")
    try:
        wanted = _wanted(attacks, claim)
        _folder(out)
        card = reviewer.state_claim(claim)
        for name in wanted if card.opening.true else []:
            card = reviewer.attack_claim(card.claim_id, name)  # pyright: ignore[reportArgumentType]
        card = reviewer.finish_claim(card.claim_id)
        saved = save(reviewer.open_session(card.claim_id), out)
    except reviewer.ToolError as exc:
        p.exit(1, f"{exc}\n")
    except KeyboardInterrupt:
        p.exit(130, "Interrupted; no card saved.\n")
    except RuntimeError as exc:  # DuckDB turns Ctrl-C during a query into this
        if "interrupted" not in str(exc).lower():
            raise
        p.exit(130, "Interrupted; no card saved.\n")
    print(card.verdict)
    print(saved.path)

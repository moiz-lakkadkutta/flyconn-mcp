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

from pydantic import BaseModel, Field

from flyconn_mcp import reviewer
from flyconn_mcp.reviewer import (
    ASKS,
    CROWD_HELD,
    NOT_AVAILABLE,
    Check,
    Claim,
    Session,
)

NAMES = {
    "stricter_threshold": "Stricter threshold",
    "sign_guesses": "Transmitter redraws",
    "other_fly": "Other fly",
    "each_side": "Each side",
    "the_crowd": "The crowd",
    "silencing_simulation": "Silencing simulation",
    "rewired_brain": "Rewired brain",
}
OUTCOMES = {
    "held": "Held",
    "weakened": "Weakened",
    "broke": "Broke",
    "not_special": "Not special",
    "inconclusive": "Inconclusive",
    "not_run": "Not run",
}
DATASETS = {"malecns@1.0": "MaleCNS v1.0", "flywire@783": "FlyWire 783"}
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


def _dataset(ref: str) -> str:
    return DATASETS.get(ref, ref)


def _headline(s: Session) -> tuple[str, str, str]:
    """Title, what to do with the claim, and why, from the computed status."""
    c = s.claim
    status, _ = reviewer._verdict(s)  # pyright: ignore[reportPrivateUsage]
    todo = [a for a in reviewer._applicable(c) if a not in s.results]  # pyright: ignore[reportPrivateUsage]
    by = {k: [a for a, r in s.results.items() if r.outcome == k] for k in OUTCOMES}
    if status == "false_at_the_start":
        return (
            "False as stated",
            "Do not cite this.",
            f"It is not true even at {c.min_weight}+ synapses.",
        )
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
        names = " and ".join("the " + NAMES[a].lower() for a in by["broke"])
        return f"Killed by {names}", "Do not cite this as worded.", why
    if status == "true_but_not_special":
        share = s.results["the_crowd"].numbers["share_at_least_as_strong"]
        return (
            "True, but not special",
            "Do not cite this as a special link.",
            f"{share:.0%} of comparable neuron types do at least as well.",
        )
    if status == "wounded":
        why = {
            "stricter_threshold": f"It fails at {4 * c.min_weight}+ synapses.",
            "sign_guesses": "Too many redraws of the predicted transmitters change the effect.",
            "each_side": "It holds for one side of the brain only.",
            "the_crowd": "Too many comparable neuron types do as well.",
        }
        return (
            "Weakened, not killed",
            "Cite this only with its weak points.",
            " ".join(why[a] for a in by["weakened"]),
        )
    if status == "undecided":
        return "No clear answer", "Do not cite this yet.", "No check so far could decide."
    if todo:
        rest = f"{len(todo)} more {'check' if len(todo) == 1 else 'checks'} can still be run."
        return "Still standing so far", "Do not cite this yet.", rest
    return (
        "Still standing",
        "You can cite this as a wiring result.",
        "Say which checks were not run.",
    )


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


def _found(c: Claim, t: dict[str, Any]) -> str:
    """One test's result in words."""
    if c.kind == "path":
        text = f"{t['source_neurons_with_a_route']} of {t['source_neurons']} neurons connect"
    elif t["rank"] is None:
        text = "no synapses"
    else:
        text = f"rank {t['rank']} of {t['partner_types']} types, {t['synapses']:,} synapses"
    if (net := t.get("net_signed")) is not None:
        text += f", net {'excitatory' if net > 0 else 'inhibitory' if net < 0 else 'sign unknown'}"
    return text


def _evidence(s: Session, r: Check) -> str:
    """The right-hand column of one row, as HTML."""
    c, n = s.claim, r.numbers
    if r.outcome == "inconclusive" and not n:
        return f"<p>{escape(r.headline)}</p>"
    if r.attack == "stricter_threshold":
        tests = {str(c.min_weight): {"true": True, **s.opening.numbers}, **n}
        if c.kind != "path":
            lines = [f"{k}+ synapses: {_found(c, t)}." for k, t in tests.items()]
            return "".join(f"<p>{escape(x)}</p>" for x in lines)
        return "".join(
            f'<div class="count"><span>{k}+ synapses</span>'
            f"{_dots(t['source_neurons_with_a_route'], t['source_neurons'])}"
            f"<span>{t['source_neurons_with_a_route']} of {t['source_neurons']}</span></div>"
            for k, t in tests.items()
        ) + (
            ""
            if c.effect is None
            else "<p>Net effect: "
            + "; ".join(f"{_found(c, t).split(', net ')[-1]} at {k}+" for k, t in n.items())
            + ".</p>"
        )
    if r.attack == "other_fly":
        ref = _dataset(str(n["dataset"]))
        names = n["names"]
        text = f"{'True' if n['true'] else 'Not true'} in {ref}: {_found(c, n)}."
        if r.outcome == "inconclusive":
            loose = r.headline.split("Name match is loose: ")[-1].rstrip(".")
            text = f"No exact match in {ref}: {loose}. For that broader type, {_found(c, n)}."
        elif renamed := [f"{k} is named {v} there" for k, v in names.items() if k != v]:
            text += f" {', '.join(renamed)}."
        return f"<p>{escape(text)}</p>"
    if r.attack == "each_side":
        who = c.source if c.kind == "top_output" else c.target
        out = [f"{k.capitalize()} {who}: {_found(c, t)}." for k, t in n.items()]
        text = " ".join(out)
        if "Caution" in r.headline:
            kind = "output" if c.kind == "top_output" else "input"
            sides = {k: t["synapses_per_neuron"] for k, t in n.items()}
            low, high = sorted(sides, key=lambda k: sides[k])
            text += (
                f" The {low} {who} has {sides[low]:,.0f} {kind} synapses, the {high} "
                f"{sides[high]:,.0f}, so it may be less completely reconstructed."
            )
        return f"<p>{escape(text)}</p>"
    if r.attack == "the_crowd":
        group = str(n["peer_group"]).replace("_", " ")
        return (
            f"<p>{n['share_at_least_as_strong']:.1%} of {n['peer_types']} other {escape(group)} "
            f"types reach {escape(c.target)} at least as strongly. The limit is {CROWD_HELD:.0%}. "
            f"{n['share_that_reach']:.0%} reach it at all.</p>"
        )
    return f"<p>{escape(r.headline)}</p>"


def _row(name: str, outcome: str, evidence: str) -> str:
    return (
        f'<section class="row {outcome}"><svg aria-hidden="true" class="mark" viewBox="0 0 30 30" '
        f'fill="none" stroke="#10243f">{MARKS[outcome]}</svg><h2>{NAMES[name]} '
        f'<strong>{OUTCOMES[outcome]}</strong></h2><div class="evidence">{evidence}</div></section>'
    )


def _methods(c: Claim) -> str:
    pair = f"A connection counts if one neuron makes {c.min_weight} or more synapses on another."
    if c.kind != "path":
        return pair + " Rank orders partner types by their total synapses over those connections."
    return pair + (
        " A hop is one connection. A route's strength multiplies, hop by hop, the share of the "
        "receiving neuron's input synapses; “as strongly” compares the sum over routes, averaged "
        f"per source neuron, between types of the same class. The {CROWD_HELD:.0%} limit is a "
        "convention, not a measured cut-off."
    )


def command(s: Session) -> str:
    c = s.claim
    parts = ["uv", "run", "flyconn-mcp", "card", c.kind, c.source, c.target]
    parts += ["--max-hops", str(c.max_hops)] if c.kind == "path" else ["--top-k", str(c.top_k)]
    if c.effect:
        parts += ["--effect", c.effect]
    parts += ["--dataset", c.dataset, "--min-weight", str(c.min_weight)]
    if s.results:
        parts += ["--attacks", ",".join(s.results)]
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
h1{margin:6px 0 10px;font-size:56px;line-height:1.02;font-weight:800;letter-spacing:-.02em;
text-wrap:balance}
.advice{font-size:22px;line-height:1.3;max-width:620px}
.ran{margin:10px 0 22px}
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
main{max-width:none;padding:0}button{display:none}body{font-size:14px}
.row{padding-top:8px;padding-bottom:8px}.evidence{font-size:14px}h1{font-size:42px}
.advice{font-size:19px}.claim{font-size:17px}.ran{margin-bottom:14px}
.not_run h2 strong{font-size:22px}
footer{padding-top:10px;font-size:12px}
footer p+p{margin-top:5px}code{font-size:11px}
}
"""


def render(s: Session, today: datetime.date | None = None) -> str:
    c = s.claim
    title, advice, why = _headline(s)
    e = escape
    not_run = [a for a in reviewer._applicable(c) if a not in s.results]  # pyright: ignore[reportPrivateUsage]
    rows = [_row(a, r.outcome, _evidence(s, r)) for a, r in s.results.items()]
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
    claim = f"In {_dataset(c.dataset)}, {c.sentence()}"
    start = "True" if s.opening.true else "Not true"
    ran = (
        f"{start} as stated at {c.min_weight}+ synapses: {_found(c, s.opening.numbers)}. "
        f"Checks run: {len(s.results)}. Not run: {len(not_run) + len(NOT_AVAILABLE)}."
    )
    foot: list[str] = []
    if s.repair:
        k, other = s.repair
        foot.append(
            f'<p class="next"><strong>Untested alternative, do not cite yet:</strong> in '
            f"{e(_dataset(other.dataset))}, counting only {k}+ synapses, {e(other.sentence())}.</p>"
        )
    skipped = [
        text
        for name, text in (
            ("sign_guesses", "Transmitter redraws do not apply: the claim names no effect."),
            ("the_crowd", "The crowd does not apply: a rank already compares with other types."),
        )
        if name not in reviewer._applicable(c)  # pyright: ignore[reportPrivateUsage]
    ]
    foot.append(
        f"<p>{e(' '.join(['Wiring only: it does not show what the neurons do.', *skipped]))}</p>"
    )
    foot.append(f"<p>{e(_methods(c))}</p>")
    prov = next(iter(s.prov.values()))
    sets = " and ".join(_dataset(ref) for ref in s.prov)
    date = today or datetime.date.today()
    foot.append(
        f"<p>Claim {c.id}. Data: {e(sets)}. Seed {c.seed}. flyconn {e(prov.flyconn_version)}, "
        f"flyconn-mcp {e(prov.flyconn_mcp_version)}. {date.day} {date:%B %Y}.</p>"
    )
    foot.append(f"<p>Rebuild it in the flyconn-mcp folder: <code>{_code(command(s))}</code></p>")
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
<h1>{e(title)}</h1>
<p class="advice"><strong>{e(advice)}</strong> {e(why)}</p>
<p class="ran">{e(ran)}</p>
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


def save(s: Session, out: Path | None = None) -> SavedCard:
    """Write the card. An existing different file is never overwritten."""
    folder = out or Path(os.environ.get("FLYCONN_MCP_CARDS", "~/flyconn-claims")).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    page = render(s)
    stem = re.sub(r"[^A-Za-z0-9]+", "-", f"{s.claim.source}-{s.claim.target}-{s.claim.id}")
    path, n = folder / f"{stem}.html", 1
    while path.exists() and path.read_text(encoding="utf-8") != page:
        n += 1
        path = folder / f"{stem}-{n}.html"
    path.write_text(page, encoding="utf-8")
    return SavedCard(path=str(path.resolve()), rerun=command(s))


def rerun(argv: list[str]) -> None:
    """``flyconn-mcp card ...``: state a claim, run the named attacks, save the card."""
    p = argparse.ArgumentParser(prog="flyconn-mcp card", description=rerun.__doc__)
    p.add_argument("kind", choices=get_args(reviewer.Kind))
    p.add_argument("source")
    p.add_argument("target")
    p.add_argument("--max-hops", type=int, default=3, choices=range(1, reviewer.MAX_HOPS + 1))
    p.add_argument("--top-k", type=int, default=1)
    p.add_argument("--effect", choices=get_args(reviewer.Effect))
    p.add_argument("--dataset", default="malecns@1.0")
    p.add_argument("--min-weight", type=int, default=reviewer.BASE_WEIGHT)
    p.add_argument("--attacks", default="", help="comma-separated, or 'all'")
    p.add_argument("--out", type=Path, help="folder (default: ~/flyconn-claims)")
    a = vars(p.parse_args(argv))
    attacks, out = a.pop("attacks"), a.pop("out")
    if a["min_weight"] < reviewer.BASE_WEIGHT:
        p.error(f"--min-weight must be at least {reviewer.BASE_WEIGHT}")
    try:
        card = reviewer.state_claim(Claim(**a))
        wanted = card.attacks_left if attacks == "all" else [x for x in attacks.split(",") if x]
        for name in wanted:
            if name not in ASKS:
                p.error(f"unknown attack {name!r}; choose from {', '.join(ASKS)}")
            card = reviewer.attack_claim(card.claim_id, name)  # pyright: ignore[reportArgumentType]
        saved = save(reviewer.open_session(card.claim_id), out)
    except reviewer.ToolError as exc:
        p.exit(1, f"{exc}\n")
    print(card.verdict)
    print(saved.path)

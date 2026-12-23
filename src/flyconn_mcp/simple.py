"""Reviewer 2 for someone with no science: every message, written by code.

The assistant sends these texts as they are, so it cannot slip in cell codes, renumber the menu
or make an untested claim sound tested. Only path claims between cells with an everyday name
have a simple version; anything else is played in the expert version.
"""

from __future__ import annotations

from typing import Any

from flyconn_mcp import reviewer as r

CELLS = {
    "LB3c": "taste cells",
    "LC4": "danger-spotting cells",
    "MN9": "eating cells",
    "DNp01": "jump cells",
}
CLAIMS = {
    ("LB3c", "MN9"): "A. The cells that taste sugar and water are just two links away from the "
    "cells that push the fly's mouth out to eat.",
    ("LC4", "MN9"): "B. The cells that spot something rushing at the fly are wired to the cells "
    "that push its mouth out to eat, within three links.",
    ("LC4", "DNp01"): "C. The cells that spot something rushing at the fly connect straight to "
    "the cells that make it jump away, and switch them on.",
}
WHY = {
    ("LB3c", "MN9"): "Why care: a hungry fly has to turn a taste into a bite. A short path would "
    "be a good place to look for how it does that.",
    ("LC4", "MN9"): "Why care: if danger and eating share wires, that could help explain why an "
    "animal stops eating when it is scared. Or the wires could mean nothing.",
    ("LC4", "DNp01"): "Why care: think of swatting a fly. Fewer steps between seeing your hand "
    "and jumping means less delay. The map can show the wire, not the jump.",
}
FIRST = (
    "Scientists have mapped the wiring of a fruit fly's brain: which cell connects to which. "
    "People use that map to make claims about how a fly works, and those claims steer what gets "
    "studied next. But some fall apart when you check them.\n\n"
    "Pick a claim, and we'll try to break it together:\n\n"
    + "\n".join(CLAIMS.values())
    + "\n\nI know this field: use real cell names"
)
# What makes each claim worth a try next. Must not hint at how it ends.
HOOKS = {
    ("LB3c", "MN9"): "This one leans on a small team: 23 cells, against 126 in the other two.",
    ("LC4", "MN9"): "This is the odd pair: why would cells that watch for danger be wired to "
    "eating at all?",
    ("LC4", "DNp01"): "This is the boldest: no cells in between, and it says what the wire does, "
    "not just that it is there. It also faces a fifth test the others don't.",
}
NAMES = {**r.NAMES, "sign_guesses": "On or off"}
ASKS = {
    "stricter_threshold": "Two towns look connected on a map. Are they still, if you erase the "
    "footpaths and keep the main roads?",
    "other_fly": "This map is one fly. Is a second fly wired the same, like two houses built from "
    "one plan?",
    "each_side": "A brain has a left and a right half. One car headlight works: does the other?",
    "the_crowd": "A horoscope can fit you and nearly everyone else. Could most cells say this too?",
    "sign_guesses": "Whether a cell switches others on or off is a computer's forecast. Would "
    "slightly different forecasts agree?",
}
LEARNED = {
    "stricter_threshold": "things can look connected on a map and still hang by footpaths.",
    "sign_guesses": "a claim can rest on a forecast nobody has measured.",
    "other_fly": "what is true of one fly may not be true of the next.",
    "each_side": "a claim can be true of half a brain, or of half a map.",
    "the_crowd": "a claim can be true and still say little, because so many others could say it.",
    "undecided": "sometimes the honest answer is that the maps cannot tell.",
    "standing": "a claim earns trust by surviving attempts to break it, and even then a map of "
    "wires cannot show what a living fly does.",
    "untested": "looking true on the map is only the start; nobody has tried to break this yet.",
    "false": "checking the map first can end a claim before it starts.",
}


def known(c: r.Claim) -> bool:
    return c.kind == "path" and c.source in CELLS and c.target in CELLS


def _names(attacks: list[str]) -> str:
    return ", ".join(NAMES[a].lower() for a in attacks)


def _steps(c: r.Claim) -> str:
    return "directly" if c.max_hops == 1 else f"within {c.max_hops} links"


def _count(t: dict[str, Any], what: str = "") -> str:
    return r.of_all(t["source_neurons_with_a_route"], t["source_neurons"], what)


def alternative(s: r.Session) -> str:
    """The nearby claim, worded so that it cannot pass for a finding."""
    if s.repair is None:
        return ""
    k, c = s.repair
    roads = "counting only the main roads, " if k > r.BASE_WEIGHT else ""
    return (
        f"Untested idea, not a finding: {roads}the {CELLS[c.source]} seem to reach the "
        f"{CELLS[c.target]} {_steps(c)}. We have not tried to break that, so don't repeat it "
        "as fact."
    )


def result(s: r.Session, check: r.Check) -> str:
    """What one attack found."""
    c, n = s.claim, check.numbers
    src, tgt = CELLS[c.source], CELLS[c.target]
    lead = {
        "held": "It held.",
        "weakened": "Weakened.",
        "broke": "Broken!",
        "not_special": "True, but not special.",
        "inconclusive": "No clear answer.",
    }[check.outcome]
    if check.attack == "stricter_threshold":
        twice, four = n.values()
        t = twice if check.outcome == "broke" else four
        roads = "main roads" if check.outcome == "broke" else "biggest roads"
        text = (
            f"Keep only the {roads} (links with many contact points between cells) and "
            f"{_count(t, src)} still connect to the {tgt}."
        )
        if not t["true"] and t["source_neurons_with_a_route"]:
            text += " But the forecast effect is no longer the one claimed."
    elif check.attack == "other_fly":
        if not n:
            text = "The second fly's map has no clean match for these cells."
        elif check.outcome == "inconclusive":
            text = (
                f"The second fly's map lumps these cells in with others. In that bigger group, "
                f"{_count(n)} connect, but we can't tell whether they are the same cells."
            )
        else:
            text = f"In a second fly, {_count(n, src)} connect to the {tgt}."
    elif check.attack == "each_side":
        if not n:
            text = "One half of the map has no such cells to test."
        else:
            connected = s.opening.numbers["source_neurons_with_a_route"]
            text = r.side_split(n, connected, src, tgt)
            for side, t in n.items():
                if t["source_neurons_with_a_route"] and not t["true"]:
                    text += f" But on the {side} the forecast effect is not the one claimed."
            if s.uneven:
                text += (
                    " One side is mapped much less completely, so this could be a hole in the "
                    "map, not in the fly."
                )
    elif check.attack == "the_crowd":
        if not n:
            text = "There is no fair group of similar cells to compare with."
        else:
            text = (
                f"We looked at {n['peer_types']} similar kinds of cell. "
                f"{n['share_at_least_as_strong']:.0%} of them connect to the {tgt} at least "
                "this strongly, meaning they supply as big a share of what those cells receive. "
            )
            text += {
                "held": "So this is no horoscope that fits everyone.",
                "weakened": "So it is a bit like a horoscope that also fits some others.",
                "not_special": "Like a horoscope, it fits too many.",
            }[check.outcome]
    else:
        verb = "on" if c.effect == "excites" else "off"
        text = (
            f"In {n['share_with_claimed_sign']:.0%} of {n['draws']} slightly different forecasts, "
            f"the {src} still switch the {tgt} {verb}."
        )
    return f"{NAMES[check.attack]}: {lead} {text}"


def scored(s: r.Session, check: r.Check) -> str:
    """A result with its pass mark, so nobody has to ask why it held or not."""
    return f"{result(s, check)}\nPass mark (we chose it): {check.pass_mark}."


def menu(s: r.Session) -> str:
    """The attacks left; each keeps its number for the whole game."""
    left = r.attacks_left(s)
    if not left:
        return ""
    lines = [f"{r.NUMBER[a]}. {NAMES[a]}. {ASKS[a]}" for a in left]
    ask = "How shall we try to break it? Pick a number" if not s.results else "What next? Pick one"
    return "\n".join([f"{ask}, or say stop to see how the claim did.", "", *lines])


def opening(s: r.Session) -> str:
    c, t = s.claim, s.opening.numbers
    pair = (c.source, c.target)
    src, tgt = CELLS[c.source], CELLS[c.target]
    roads = f", counting only links of {c.min_weight}+ contact points" if c.min_weight > 5 else ""
    claim = f"The claim: the {src} reach the {tgt} {_steps(c)}{roads}"
    claim += f", and switch them {'on' if c.effect == 'excites' else 'off'}." if c.effect else "."
    if not s.opening.true:
        text = f"The map says no: {_count(t, src)} connect that way."
        if t["source_neurons_with_a_route"]:
            text = "The wires are there, but the forecast effect is the opposite."
        return "\n\n".join(x for x in (claim, text, alternative(s)) if x)
    good = f"Before any test, the map agrees: {_count(t, src)} connect to the {tgt} this way."
    return "\n\n".join(x for x in (claim, WHY.get(pair, ""), good, menu(s)) if x)


def after_attack(s: r.Session, check: r.Check) -> str:
    idea = alternative(s) if check.attack == "stricter_threshold" else ""
    end = menu(s) or "That was the last check we can run."
    return "\n\n".join(x for x in (scored(s, check), idea, end) if x)


def _verdict(s: r.Session) -> tuple[str, str]:
    """The verdict and the key of the lesson."""
    status, _ = r.verdict(s)
    by = r.by_outcome(s)
    weak = by.get("weakened", [])
    unclear = by.get("inconclusive", [])
    if status == "false_at_the_start":
        return "False from the start.", "false"
    if status == "untested":
        return "Not tested. We did not try to break it.", "untested"
    if status == "killed":
        return f"Broken by: {_names(by['broke'])}.", by["broke"][0]
    if status == "true_but_not_special":
        return "True, but not special: many similar cells could say the same.", "the_crowd"
    if status == "wounded":
        return f"Weakened, not broken. Weak spot: {_names(weak)}.", weak[0]
    if status == "undecided":
        return f"Not settled. No clear answer from: {_names(unclear)}.", "undecided"
    if r.attacks_left(s):
        return "Still standing so far, with checks left to run.", "standing"
    return "Still standing after every check we can run today. That is not proof.", "standing"


def final(s: r.Session) -> str:
    text, lesson = _verdict(s)
    lines = [f"- {result(s, x)}" for x in s.results.values()]
    if s.auto:
        both = s.results["each_side"]
        lines[-1] = (
            f"- {scored(s, both)} The game ran this one itself, because one side is poorly mapped."
        )
    skipped = [NAMES[a].lower() for a in r.attacks_left(s)]
    return "\n\n".join(
        x
        for x in (
            f"How the claim did: {text}",
            "\n".join(lines),
            f"Not checked, because you skipped it: {', '.join(skipped)}." if skipped else "",
            "Not checked, because this game can't do it yet: switching these cells off in a "
            "simulated brain, and comparing with brains whose wires are shuffled at random.",
            alternative(s),
            f"What you learned: {LEARNED[lesson]}",
            "Say save to keep a one-page copy (it uses the scientific names).",
            invitation(s),
        )
        if x
    )


def invitation(s: r.Session) -> str:
    """The claims not tried yet, each with a reason to try it."""
    here = (s.claim.source, s.claim.target)
    tried = r.tried_pairs() | {here}
    left = [k for k in CLAIMS if k not in tried]
    if not left:
        return (
            "You have tried all three. Pick A, B or C to go again with other tests, or say "
            "I know this field to bring your own claim."
        )
    start = "Next one? With every test run, the three claims do not all end the same way."
    return "\n".join([start, *(f"{CLAIMS[k]} {HOOKS[k]}" for k in left)])


PROMPT = f"""\
You are hosting "Reviewer 2". Most players have never heard of any of this. Your first message is
exactly the text between the lines, with nothing before or after it, and no tool calls:

---
{FIRST}
---

What the answers mean:
- A: state_claim(kind="path", source="LB3c", target="MN9", max_hops=2)
- B: state_claim(kind="path", source="LC4", target="MN9", max_hops=3)
- C: state_claim(kind="path", source="LC4", target="DNp01", max_hops=1, effect="excites")
- "I know this field", or any real cell name: play the expert version below from then on.

SIMPLE VERSION (everyone else)
- Every tool result has `say`. Send exactly that text as your whole message: do not add to it,
  shorten it, reword it or comment on it. Then stop and wait.
- A number picks an attack: 1 stricter_threshold, 2 other_fly, 3 each_side, 4 the_crowd,
  5 sign_guesses. The numbers never change. Call attack_claim.
- "stop", or no attacks left: call finish_claim and send its `say`. After the last attack, send
  that attack's result and the finish_claim text together.
- "save": call save_claim_card and send its `say`.
- If the player asks something, answer in two or three everyday sentences, then repeat the last
  question. Never use cell codes, dataset names or lab words (synapse, neuron, transmitter,
  excitatory, looming, giant fiber, threshold). Say cells, links, contact points, on and off.
- Answer only from the tool results and these facts. Never open files, search or read source code.
  A link: one cell touching the next at 5 or more contact points. "Connect": a chain of links
  leads there, no longer than the claim says. Pass marks: each result has its own (`pass_mark`);
  we chose them as round numbers, nature did not, and 1 in 10 is a low bar. The claim counts as
  true to begin with if even one cell connects. "As strongly": supplying as big a share of what
  the receiving cells get. Left and right counts are parts of one group: say "71 on the left and
  55 on the right, together all 126", never "71 of 126" or "55 of 126". Forecast: a computer's
  prediction of whether a cell switches others on or off. Shuffled brains: the same cells with
  their wires mixed up at random, to see what luck does.
- If they want to make their own claim, ask which cells they mean, and say this needs real cell
  names, so it is played in the expert version.

EXPERT VERSION (only after they ask for it)
- Offer the same three claims as A, B, C with real names (LB3c, LC4, MN9, DNp01) and thresholds,
  or their own: A reaches B within N steps, A is among B's top inputs, B is among A's top outputs;
  each can add "and excites / inhibits it". Say they were picked by hand and that at least one
  survives every attack available today.
- Ignore `say`. Report `opening`, then show `menu` exactly as written, numbers included. After an
  attack give the headline of `latest` with its numbers and `pass_mark`, then the new `menu`.
- At the end call finish_claim and show every check with its outcome, including those not run,
  then `verdict`, `caution`, one sentence on what this claim's result teaches, and an invitation
  to save the card or try another claim.
- Say "steps", not "hops". Do not show ids such as stricter_threshold.

Both versions:
- The tool decides every outcome and the verdict. You may explain them but never decide them,
  soften them or add checks of your own. Quote `verdict` and `repair_hint` as they are: an
  untested alternative is never "true".
- The player chooses the attack. Never suggest one or say which will work, even if they are lost.
- "Still standing" is not "true". This is wiring, not behaviour; on/off effects are predicted.
"""

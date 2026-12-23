"""Reviewer 2: state a claim about wiring, then attack it one check at a time.

Every outcome and the overall verdict are computed here, by fixed rules (docs/reviewer-2.md).
The assistant may explain them but has no way to set them. Missing evidence is always
``inconclusive`` or ``not_run``, never a pass.

Strengths come from sparse matrix-vector products over all connections of at least
``BASE_WEIGHT`` synapses, not from listing paths, so nothing can be truncated.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, cast

import numpy as np
import pandas as pd
import scipy.sparse as sp
from flyconn.data.cache import store_dir
from flyconn.graph.signs import has_nt_probabilities, sign_table
from flyconn.uncertainty.nt import sample_signs
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from flyconn_mcp.compare import naming, resolve
from flyconn_mcp.provenance import Provenance, provenance
from flyconn_mcp.queries import open_store, rows, unknown_type

Kind = Literal["path", "top_input", "top_output"]
Effect = Literal["excites", "inhibits"]
Attack = Literal["stricter_threshold", "sign_guesses", "other_fly", "each_side", "the_crowd"]
Outcome = Literal["held", "weakened", "broke", "not_special", "inconclusive", "not_run"]
Status = Literal[
    "false_at_the_start",
    "untested",
    "killed",
    "true_but_not_special",
    "wounded",
    "undecided",
    "still_standing",
]

BASE_WEIGHT = 5  # connections below this are never loaded; the FlyWire 783 store has none
MAX_HOPS = 4
N_SIGN_DRAWS = 200
SIGN_HELD, SIGN_WEAKENED = 0.95, 0.50
CROWD_HELD, CROWD_WEAKENED = 0.05, 0.20
MIN_PEERS = 20
UNEVEN = 2.0  # left/right synapse ratio above which each_side warns about reconstruction
MAX_CLAIMS = 200
OTHER_FLY = {"malecns@1.0": "flywire@783", "flywire@783": "malecns@1.0"}

ASKS: dict[str, str] = {
    "stricter_threshold": "Does it rest on thin connections? Repeat with 2x and 4x the synapses.",
    "sign_guesses": f"Does it rest on one guess about transmitters? Redraw them {N_SIGN_DRAWS} "
    "times from their predicted probabilities.",
    "other_fly": "Is it one animal's quirk? Repeat in the other connectome.",
    "each_side": "Is it true in both halves of the brain? Test left and right targets apart.",
    "the_crowd": "Could almost any neuron type say this? Compare with every type of its class.",
}
NOT_AVAILABLE: dict[str, str] = {
    "silencing_simulation": "Not available yet: would silence neurons in a simulated brain.",
    "rewired_brain": "Not available yet: would repeat a simulation in brains with shuffled wiring.",
}


# --- wiring ---------------------------------------------------------------------------------


@dataclass
class Wiring:
    """One connectome's connections (>= BASE_WEIGHT synapses) as arrays; rows are neurons."""

    neurons: pd.DataFrame
    weight: np.ndarray
    fraction: sp.csr_matrix  # [pre, post] = synapses / all input synapses of post
    prov: Provenance
    signs: np.ndarray
    _by_threshold: dict[int, sp.csr_matrix] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.types = self.neurons["cell_type"].to_numpy(dtype=object)
        self.sides = self.neurons["side"].to_numpy(dtype=object)
        # flyconn's weights-level download has only the top prediction's confidence, so the
        # same seed gives slightly different redraws there than on a store with probabilities.
        self.nt_basis = (
            "each transmitter's predicted probability"
            if has_nt_probabilities(self.neurons)
            else "the top prediction's confidence only (this copy of the data has no more)"
        )

    def ids(self, cell_type: str) -> np.ndarray:
        return np.flatnonzero(self.types == cell_type)

    def at(self, threshold: int) -> sp.csr_matrix:
        if threshold <= BASE_WEIGHT:
            return self.fraction
        if threshold not in self._by_threshold:
            m = self.fraction.copy()
            m.data = np.where(self.weight >= threshold, m.data, 0.0)
            m.eliminate_zeros()
            self._by_threshold = {threshold: m}  # keep only the latest
        return self._by_threshold[threshold]


_cache: OrderedDict[tuple[str, str], Wiring] = OrderedDict()


def load(ref: str) -> Wiring:
    """Load (and keep for later attacks) one dataset's connections."""
    store = open_store(ref)
    try:
        key = (str(store_dir(store.spec)), str(store.provenance.get("created_utc", "")))
        if key in _cache:
            return _cache[key]
        neurons = store.query("SELECT * FROM neurons ORDER BY neuron_id")
        edges = store.query(
            "WITH i AS (SELECT neuron_id, (row_number() OVER (ORDER BY neuron_id) - 1)::INT AS k "
            "FROM neurons) SELECT a.k AS pre, b.k AS post, e.weight::INT AS w FROM edges e "
            "JOIN i a ON a.neuron_id = e.pre JOIN i b ON b.neuron_id = e.post WHERE e.weight >= ? "
            "ORDER BY 1, 2",
            [BASE_WEIGHT],
        )
        totals = store.query("SELECT post, sum(weight)::DOUBLE AS w FROM edges GROUP BY 1")
        n = len(neurons)
        total = np.zeros(n)
        found = pd.Index(neurons["neuron_id"]).get_indexer(pd.Index(totals["post"]))
        total[found[found >= 0]] = totals["w"].to_numpy()[found >= 0]
        pre, post = edges["pre"].to_numpy(), edges["post"].to_numpy()
        w = edges["w"].to_numpy()
        indptr = np.concatenate([[0], np.cumsum(np.bincount(pre, minlength=n))])
        table = sign_table()
        signs = np.array([table.get(str(v), 0) for v in neurons["nt_pred"]], dtype=float)
        wiring = Wiring(
            neurons=neurons,
            weight=w,
            fraction=sp.csr_matrix((w / total[post], post, indptr), shape=(n, n)),
            prov=provenance(store),
            signs=signs,
        )
    finally:
        store.close()
    _cache[key] = wiring
    while len(_cache) > 2:
        _cache.popitem(last=False)
    return wiring


def strengths(
    w: Wiring, targets: np.ndarray, max_hops: int, threshold: int, signs: np.ndarray | None = None
) -> np.ndarray:
    """Per neuron: summed route strength to the target neurons (averaged over them).

    A route's strength is the product of its input fractions, times the sign of every neuron
    that sends a connection on it when ``signs`` is given. Routes end at the first target.
    """
    m = w.at(threshold)
    x = np.zeros(m.shape[0])  # pyright: ignore[reportOptionalSubscript]
    x[targets] = 1.0 / len(targets)
    out = np.zeros_like(x)
    for _ in range(max_hops):
        x = cast("np.ndarray", m @ x)
        if signs is not None:
            x = x * signs
        out += x
        x[targets] = 0.0
    return out


def _on_route(
    w: Wiring, sources: np.ndarray, targets: np.ndarray, max_hops: int, threshold: int
) -> np.ndarray:
    """Neurons with distance from sources + distance to targets <= max_hops."""
    m = w.at(threshold)

    def distance(step: Any, start: np.ndarray) -> np.ndarray:
        d = np.full(len(w.types), max_hops + 1)
        d[start] = 0
        at = np.zeros(len(w.types))
        at[start] = 1.0
        for k in range(1, max_hops + 1):
            at = (step @ at > 0).astype(float)
            d[(at > 0) & (d > k)] = k
        return d

    return np.flatnonzero(distance(m.T, sources) + distance(m, targets) <= max_hops)


def sampled_net(
    w: Wiring, sources: np.ndarray, targets: np.ndarray, max_hops: int, threshold: int, seed: int
) -> np.ndarray:
    """Net signed strength source -> target for each of N_SIGN_DRAWS transmitter draws."""
    keep = _on_route(w, sources, targets, max_hops, threshold)
    sub = sp.csr_matrix(sp.csr_matrix(w.at(threshold)[keep])[:, keep])
    draws = np.stack(list(sample_signs(w.neurons.iloc[keep], N_SIGN_DRAWS, seed))).T
    tgt = np.isin(keep, targets)
    x = np.zeros((len(keep), N_SIGN_DRAWS))
    x[tgt] = 1.0 / len(targets)
    out = np.zeros_like(x)
    for _ in range(max_hops):
        x = cast("np.ndarray", sub @ x) * draws
        out += x
        x[tgt] = 0.0
    return out[np.isin(keep, sources)].sum(axis=0)


# --- claims ---------------------------------------------------------------------------------


class Claim(BaseModel):
    kind: Kind
    source: str
    target: str
    max_hops: int = 3
    top_k: int = 1
    effect: Effect | None = None
    dataset: str = "malecns@1.0"
    min_weight: int = BASE_WEIGHT
    seed: int = 0

    def sentence(self) -> str:
        s, t = self.source, self.target
        if self.kind == "path":
            hops = "directly" if self.max_hops == 1 else f"within {self.max_hops} hops"
            text = f"{s} reaches {t} {hops}"
        else:
            who, whose = (s, f"input of {t}") if self.kind == "top_input" else (t, f"output of {s}")
            rank = "the top" if self.top_k == 1 else f"among the top {self.top_k}"
            text = f"{who} is {rank} {whose if self.top_k == 1 else whose.replace('put', 'puts')}"
        if self.effect is None:
            return text
        return f"{text} and {self.effect} {t if self.kind == 'top_output' else 'it'}"

    @property
    def id(self) -> str:
        blob = json.dumps(self.model_dump(), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:8]


@dataclass
class Test:
    """The claim evaluated once under one setting."""

    true: bool
    text: str
    numbers: dict[str, Any]


def _sig(x: float) -> float:
    return float(f"{x:.4g}")


def evaluate(c: Claim, w: Wiring, sources: np.ndarray, targets: np.ndarray, threshold: int) -> Test:
    """Is the claim true for these neurons at this synapse threshold (most likely signs)?"""
    wanted = {"excites": 1.0, "inhibits": -1.0, None: None}[c.effect]
    if c.kind == "path":
        per_neuron = strengths(w, targets, c.max_hops, threshold)[sources]
        strength = float(per_neuron.mean())
        numbers: dict[str, Any] = {
            "strength_per_source_neuron": _sig(strength),
            "source_neurons_with_a_route": int((per_neuron > 0).sum()),
            "source_neurons": len(sources),
        }
        ok = strength > 0
        text = f"{numbers['source_neurons_with_a_route']} of {len(sources)} source neurons connect"
        net = None
        if wanted is not None and ok:
            net = float(strengths(w, targets, c.max_hops, threshold, w.signs)[sources].mean())
    else:
        incoming = c.kind == "top_input"
        mine = targets if incoming else sources
        syn = _synapses(w, targets=mine) if incoming else _synapses(w, sources=mine)
        syn = cast("pd.DataFrame", syn[syn["w"] >= threshold])
        labels = w.types[syn["pre" if incoming else "post"].to_numpy()]
        counted = cast("pd.Series", syn.groupby(labels)["w"].sum()).sort_values(ascending=False)
        by_type = {str(k): int(v) for k, v in counted.items()}
        name = c.source if incoming else c.target
        n_syn = by_type.get(name, 0)
        rank = sum(v > n_syn for v in by_type.values()) + 1 if n_syn else None
        ok = rank is not None and rank <= c.top_k
        numbers = {
            "rank": rank,
            "synapses": n_syn,
            "partner_types": len(by_type),
            "top_types": dict(list(by_type.items())[:3]),
        }
        text = f"rank {rank} of {len(by_type)} types, {n_syn:,} synapses" if rank else "no synapses"
        net = None
        if wanted is not None and ok:
            pair = cast("pd.DataFrame", syn[labels == name])
            net = float((pair["w"].to_numpy() * w.signs[pair["pre"].to_numpy()]).sum())
    if wanted is not None and ok:
        assert net is not None
        numbers["net_signed"] = _sig(net)
        ok = net * wanted > 0
        text += f", net {'excitatory' if net > 0 else 'inhibitory' if net < 0 else 'sign unknown'}"
    return Test(bool(ok), text, numbers)


def _synapses(
    w: Wiring, sources: np.ndarray | None = None, targets: np.ndarray | None = None
) -> pd.DataFrame:
    """Connections (pre, post, synapses) out of ``sources`` or into ``targets``."""
    indptr = np.asarray(w.fraction.indptr, dtype=np.int64)
    indices = np.asarray(w.fraction.indices)
    if sources is not None:
        at = np.concatenate([np.arange(int(indptr[s]), int(indptr[s + 1])) for s in sources])
    else:
        at = np.flatnonzero(np.isin(indices, cast("np.ndarray", targets)))
    pre = np.searchsorted(indptr, at, side="right") - 1
    return pd.DataFrame({"pre": pre, "post": indices[at], "w": w.weight[at]})


# --- card -----------------------------------------------------------------------------------


class Check(BaseModel):
    attack: str
    outcome: Outcome
    headline: str = Field(description="What was found, or why it was not run.")
    numbers: dict[str, Any] = Field(default_factory=dict)


class Opening(BaseModel):
    true: bool
    headline: str
    numbers: dict[str, Any]


class ClaimCard(BaseModel):
    claim_id: str = Field(description="Pass this to attack_claim.")
    claim: str
    status: Status
    verdict: str = Field(description="Computed by code. Quote it; do not soften or upgrade it.")
    opening: Opening = Field(description="Whether the claim is true before any attack.")
    latest: Check | None = Field(description="The attack that was just run.")
    checks: list[Check]
    attacks_left: list[str] = Field(description="Attacks not run yet.")
    repair_hint: str | None = Field(description="A nearby claim that the wiring does support.")
    provenance: list[Provenance]


@dataclass
class Session:
    claim: Claim
    opening: Test
    results: dict[str, Check] = field(default_factory=dict)
    prov: dict[str, Provenance] = field(default_factory=dict)
    repair: tuple[int, Claim] | None = None  # (synapse threshold, nearby claim true there)


_sessions: OrderedDict[str, Session] = OrderedDict()


def _applicable(c: Claim) -> list[str]:
    skip = set[str]()
    if c.effect is None:
        skip.add("sign_guesses")
    if c.kind != "path":
        skip.add("the_crowd")
    return [a for a in ASKS if a not in skip]


def _verdict(s: Session) -> tuple[Status, str]:
    c = s.claim
    if not s.opening.true:
        return "false_at_the_start", (
            f"False before any attack: at {c.min_weight}+ synapses in {c.dataset}, "
            f"{s.opening.text}."
        )
    todo = _applicable(c)
    not_run = [a for a in todo if a not in s.results] + list(NOT_AVAILABLE)
    tail = f" Not run: {', '.join(not_run)}."
    if not s.results:
        return "untested", "True in the wiring as stated. Nothing has attacked it yet." + tail
    by: dict[str, list[str]] = {}
    for name, r in s.results.items():
        by.setdefault(r.outcome, []).append(name)
    if hit := by.get("broke"):
        return "killed", f"Killed by {', '.join(hit)}." + tail
    if by.get("not_special"):
        return "true_but_not_special", (
            "True, but not special: many comparable neuron types could make the same claim." + tail
        )
    if hit := by.get("weakened"):
        return "wounded", f"Wounded, not dead: {', '.join(hit)} weakened it." + tail
    unclear = by.get("inconclusive", [])
    held = by.get("held", [])
    if not held:
        return "undecided", f"No attack gave an answer ({', '.join(unclear)})." + tail
    text = f"Still standing after {len(held)} of {len(todo)} available attacks"
    text += f"; {', '.join(unclear)} could not decide" if unclear else ""
    return "still_standing", text + ". That is not proof: this is wiring, not behaviour." + tail


def _card(s: Session, latest: Check | None) -> ClaimCard:
    c = s.claim
    status, verdict = _verdict(s)
    checks = [
        s.results.get(a) or Check(attack=a, outcome="not_run", headline=ASKS[a])
        for a in _applicable(c)
    ] + [Check(attack=a, outcome="not_run", headline=t) for a, t in NOT_AVAILABLE.items()]
    left = [a for a in _applicable(c) if a not in s.results] if s.opening.true else []
    return ClaimCard(
        claim_id=c.id,
        claim=c.sentence(),
        status=status,
        verdict=verdict,
        opening=Opening(
            true=s.opening.true,
            headline=f"At {c.min_weight}+ synapses in {c.dataset}: {s.opening.text}.",
            numbers=s.opening.numbers,
        ),
        latest=latest,
        checks=checks,
        attacks_left=left,
        repair_hint=(
            f"At {s.repair[0]}+ synapses this is true instead: {s.repair[1].sentence()}."
            if s.repair
            else None
        ),
        provenance=list(s.prov.values()),
    )


# --- attacks --------------------------------------------------------------------------------


def _record(s: Session, w: Wiring) -> None:
    prov = w.prov.model_copy(deep=True)
    prov.params = s.claim.model_dump()
    prov.min_weight = s.claim.min_weight
    prov.sign_policy = f"argmax of predicted transmitter; sign_guesses redraws from {w.nt_basis}"
    s.prov[prov.dataset] = prov


def _ends(w: Wiring, c: Claim) -> tuple[np.ndarray, np.ndarray]:
    return w.ids(c.source), w.ids(c.target)


def _stricter_threshold(s: Session, w: Wiring) -> Check:
    c = s.claim
    src, tgt = _ends(w, c)
    tests = {k: evaluate(c, w, src, tgt, k) for k in (2 * c.min_weight, 4 * c.min_weight)}
    twice, four = tests.values()
    outcome: Outcome = "broke" if not twice.true else "held" if four.true else "weakened"
    said = "; ".join(
        f"at {k}+: {'true' if t.true else 'FALSE'} ({t.text})" for k, t in tests.items()
    )
    return Check(
        attack="stricter_threshold",
        outcome=outcome,
        headline=f"Counting only stronger connections, {said}.",
        numbers={str(k): {"true": t.true, **t.numbers} for k, t in tests.items()},
    )


def _sign_guesses(s: Session, w: Wiring) -> Check:
    c = s.claim
    src, tgt = _ends(w, c)
    hops = c.max_hops if c.kind == "path" else 1
    net = sampled_net(w, src, tgt, hops, c.min_weight, c.seed)
    share = float((net > 0).mean() if c.effect == "excites" else (net < 0).mean())
    outcome: Outcome = (
        "held" if share >= SIGN_HELD else "weakened" if share >= SIGN_WEAKENED else "broke"
    )
    return Check(
        attack="sign_guesses",
        outcome=outcome,
        headline=f"{c.source} {c.effect} {c.target} in {share:.0%} of {N_SIGN_DRAWS} redraws of "
        f"the predicted transmitters ({SIGN_HELD:.0%} needed). Drawn from {w.nt_basis}.",
        numbers={
            "share_with_claimed_sign": round(share, 3),
            "draws": N_SIGN_DRAWS,
            "drawn_from": w.nt_basis,
        },
    )


def _other_fly(s: Session, w: Wiring) -> Check:
    c = s.claim

    def unclear(why: str) -> Check:
        return Check(attack="other_fly", outcome="inconclusive", headline=why)

    ref = OTHER_FLY.get(c.dataset)
    if ref is None:
        return unclear(f"No second connectome is set up for {c.dataset}.")
    try:
        a, b = open_store(c.dataset), open_store(ref)
    except ToolError as exc:
        return unclear(str(exc))
    try:
        names = naming(a, b)
        found: dict[str, str] = {}
        broader: list[str] = []
        for t in (c.source, c.target):
            try:
                found[t], _, others = resolve(a, b, t, None, names)
            except ToolError:
                return unclear(f"{t} has no matching name in {ref}, so this tests nothing.")
            if others:
                return unclear(f"{t} matches several types in {ref}: {found[t]}, {others}.")
            back = rows(
                b if names.reversed else a,
                f'SELECT DISTINCT "{names.col_b if names.reversed else names.col_a}" AS x, '
                "cell_type AS t FROM neurons WHERE cell_type IS NOT NULL",
                [],
            )
            if not names.reversed:
                merged = {str(r["t"]) for r in back if str(r["x"]) == found[t]} - {t}
                if merged:
                    broader.append(f"{t} is part of {found[t]} there (with {len(merged)} more)")
    finally:
        a.close()
        b.close()
    other = load(ref)
    _record(s, other)
    there = c.model_copy(update={"source": found[c.source], "target": found[c.target]})
    test = evaluate(there, other, *_ends(other, there), c.min_weight)
    label = f"In {ref}, as {there.source} and {there.target}: "
    said = f"{'true' if test.true else 'FALSE'} ({test.text})."
    if broader:
        said += f" Name match is loose: {'; '.join(broader)}."
    outcome: Outcome = "broke" if not test.true else "inconclusive" if broader else "held"
    return Check(
        attack="other_fly",
        outcome=outcome,
        headline=label + said,
        numbers={"dataset": ref, "names": found, "true": test.true, **test.numbers},
    )


def _each_side(s: Session, w: Wiring) -> Check:
    c = s.claim
    src, tgt = _ends(w, c)
    # Split the end the claim is about: the target, or the source for a top-output claim.
    split = src if c.kind == "top_output" else tgt
    top_output = c.kind == "top_output"
    tests: dict[str, Test] = {}
    traced: dict[str, float] = {}
    for side in ("left", "right"):
        half = split[w.sides[split] == side]
        if not len(half):
            return Check(
                attack="each_side",
                outcome="inconclusive",
                headline=f"No {side} neurons to test, so the two halves cannot be compared.",
            )
        ends = (half, tgt) if c.kind == "top_output" else (src, half)
        tests[side] = evaluate(c, w, *ends, c.min_weight)
        own = _synapses(w, sources=half) if top_output else _synapses(w, targets=half)
        traced[side] = float(own["w"].to_numpy().sum()) / len(half)
    n = sum(t.true for t in tests.values())
    who = c.source if c.kind == "top_output" else c.target
    said = "; ".join(f"{k}: {'true' if t.true else 'FALSE'} ({t.text})" for k, t in tests.items())
    low, high = sorted(traced, key=lambda k: traced[k])
    note = ""
    if traced[high] > UNEVEN * traced[low]:
        what = "output" if top_output else "input"
        note = (
            f" Caution: the {high} {who} has {traced[high]:,.0f} {what} synapses per neuron and "
            f"the {low} {traced[low]:,.0f}, so one side may be less completely reconstructed."
        )
    return Check(
        attack="each_side",
        outcome="held" if n == 2 else "weakened" if n == 1 else "broke",
        headline=f"Testing the {who} neurons of each side apart, {said}.{note}",
        numbers={
            k: {"true": t.true, "synapses_per_neuron": round(traced[k], 1), **t.numbers}
            for k, t in tests.items()
        },
    )


def _the_crowd(s: Session, w: Wiring) -> Check:
    c = s.claim
    src, tgt = _ends(w, c)
    score = strengths(w, tgt, c.max_hops, c.min_weight)
    supers = w.neurons["super_class"]
    modes = supers.iloc[src].mode()
    if modes.empty:
        return Check(
            attack="the_crowd",
            outcome="inconclusive",
            headline=f"{c.source} has no class label, so there is no fair group to compare with.",
        )
    group = str(modes.iloc[0])
    peers = (supers == group).to_numpy() & ~np.isin(w.types, [c.source, c.target])
    grouped = pd.Series(score[peers]).groupby(w.types[peers]).mean()  # drops untyped neurons
    means = np.asarray(grouped, dtype=float)
    if len(means) < MIN_PEERS:
        return Check(
            attack="the_crowd",
            outcome="inconclusive",
            headline=f"Only {len(means)} other {group} types; at least {MIN_PEERS} are needed.",
        )
    mine = float(score[src].mean())
    reach, beat = float((means > 0).mean()), float((means >= mine).mean())
    outcome: Outcome = (
        "held" if beat <= CROWD_HELD else "weakened" if beat <= CROWD_WEAKENED else "not_special"
    )
    return Check(
        attack="the_crowd",
        outcome=outcome,
        headline=f"Of {len(means)} other {group} types, {reach:.0%} also reach {c.target} this "
        f"way, and {beat:.1%} do so at least as strongly as {c.source} ({CROWD_HELD:.0%} allowed).",
        numbers={
            "peer_group": group,
            "peer_types": len(means),
            "share_that_reach": round(reach, 4),
            "share_at_least_as_strong": round(beat, 4),
            "strength_per_source_neuron": _sig(mine),
        },
    )


_RUN: dict[str, Callable[[Session, Wiring], Check]] = {
    "stricter_threshold": _stricter_threshold,
    "sign_guesses": _sign_guesses,
    "other_fly": _other_fly,
    "each_side": _each_side,
    "the_crowd": _the_crowd,
}


def _repair(c: Claim, w: Wiring, threshold: int) -> tuple[int, Claim] | None:
    """The nearest looser claim that is true at ``threshold``, if there is one."""
    src, tgt = _ends(w, c)
    if c.kind == "path":
        for hops in range(c.max_hops + 1, MAX_HOPS + 1):
            looser = c.model_copy(update={"max_hops": hops})
            if evaluate(looser, w, src, tgt, threshold).true:
                return threshold, looser
        return None
    rank = evaluate(c, w, src, tgt, threshold).numbers["rank"]
    if rank is None or rank <= c.top_k:
        return None
    looser = c.model_copy(update={"top_k": rank})
    if evaluate(looser, w, src, tgt, threshold).true:
        return threshold, looser
    return None


def state_claim(c: Claim) -> ClaimCard:
    if c.source == c.target:
        raise ToolError("source and target must be different cell types.")
    store = open_store(c.dataset)
    try:
        for t in (c.source, c.target):
            if not rows(store, "SELECT 1 FROM neurons WHERE cell_type = ? LIMIT 1", [t]):
                raise unknown_type(store, t)
    finally:
        store.close()
    w = load(c.dataset)
    s = Session(claim=c, opening=evaluate(c, w, *_ends(w, c), c.min_weight))
    _record(s, w)
    if not s.opening.true:
        s.repair = _repair(c, w, c.min_weight)
    _sessions[c.id] = s
    _sessions.move_to_end(c.id)
    while len(_sessions) > MAX_CLAIMS:
        _sessions.popitem(last=False)
    return _card(s, None)


def open_session(claim_id: str) -> Session:
    s = _sessions.get(claim_id)
    if s is None:
        raise ToolError(
            f"No open claim {claim_id!r}. Call state_claim first (claims are kept in "
            "memory and are lost when the server restarts)."
        )
    return s


def attack_claim(claim_id: str, attack: Attack) -> ClaimCard:
    s = open_session(claim_id)
    if not s.opening.true:
        raise ToolError("This claim is already false as stated. State a new one with state_claim.")
    left = [a for a in _applicable(s.claim) if a not in s.results]
    options = f"Attacks left: {', '.join(left)}." if left else "No attacks are left; state another."
    if attack in s.results:
        raise ToolError(
            f"{attack} was already run ({s.results[attack].outcome}) and would give the same "
            f"answer. {options}"
        )
    if attack not in left:
        why = (
            "the claim says nothing about excitation or inhibition"
            if attack == "sign_guesses"
            else "a rank already compares it with the other types"
        )
        raise ToolError(f"{attack} does not apply: {why}. {options}")
    w = load(s.claim.dataset)
    result = _RUN[attack](s, w)
    s.results[attack] = result
    if attack == "stricter_threshold" and result.outcome == "broke":
        s.repair = _repair(s.claim, w, 2 * s.claim.min_weight)
    return _card(s, result)


PROMPT = """\
You are hosting "Reviewer 2", a game about claims on real fly-brain wiring.

Open with: "State a claim. I'll try to kill it." Then offer these three, saying they were
picked by hand and that at least one survives every attack available today:

1. "Sugar and water taste cells (LB3c) reach MN9, the motor neuron that extends the fly's
   mouthparts to feed, in just 2 steps."
   state_claim(kind="path", source="LB3c", target="MN9", max_hops=2)
2. "Cells that see something looming (LC4) are wired to feeding: they reach MN9 within 3 steps."
   state_claim(kind="path", source="LC4", target="MN9", max_hops=3)
3. "Those same looming cells (LC4) directly excite the giant fiber (DNp01), the escape neuron."
   state_claim(kind="path", source="LC4", target="DNp01", max_hops=1, effect="excites")

The player can also bring their own claim about any two cell types.

How to play each round:
- Call state_claim. Say in one line whether the claim is true to begin with.
- List attacks_left as a short menu in plain words. Ask which one the player thinks will kill it.
  Stop and wait: the player chooses, never you.
- Call attack_claim with their choice. Give the headline of `latest` in plain words, with its
  numbers, then the menu of attacks left. Mention repair_hint when there is one.
- When no attacks are left, or the player stops, show the claim card: every check with its
  outcome, including those marked not run, and the verdict. Offer to save it as a one-page
  document with save_claim_card, and give the player the path it returns.

Rules:
- The tool decides every outcome and the verdict. You may explain them but never decide them,
  soften them or add checks of your own. Quote `verdict` as it is.
- Do not say in advance which attack will work, and do not guess from what you know.
- "Still standing" is not "true". This is wiring, not behaviour; transmitters are predicted.
"""

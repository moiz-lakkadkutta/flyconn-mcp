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
from pydantic import BaseModel, Field, model_validator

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
MAX_RANK = 100
N_SIGN_DRAWS = 200
SIGN_HELD, SIGN_WEAKENED = 0.95, 0.50
CROWD_HELD, CROWD_WEAKENED = 0.05, 0.20
MIN_PEERS = 20
UNEVEN = 2.0  # left/right synapse ratio above which each_side warns about reconstruction
# A true result carried by a smaller share of the source neurons than this is "thin": it can
# weaken a claim but never count as held. A round-number convention, fixed before looking at
# how often it fires (docs/reviewer-2.md).
THIN_SHARE = 0.10
MAX_CLAIMS = 200
OTHER_FLY = {"malecns@1.0": "flywire@783", "flywire@783": "malecns@1.0"}

DATASETS = {"malecns@1.0": "MaleCNS v1.0", "flywire@783": "FlyWire 783"}
NAMES: dict[str, str] = {
    "stricter_threshold": "Stronger links",
    "sign_guesses": "Transmitter guess",
    "other_fly": "Other fly",
    "each_side": "Both sides",
    "the_crowd": "Crowd",
    "silencing_simulation": "Silencing simulation",
    "rewired_brain": "Rewired brain",
}
ASKS: dict[str, str] = {
    "stricter_threshold": "Is it still true if only stronger links count (2 and 4 times the "
    "synapses)?",
    "other_fly": "Is it also true in a second fly's brain?",
    "each_side": "Is it true for the left and the right side of the brain?",
    "the_crowd": "Could most cell types of the same broad kind say the same?",
    "sign_guesses": "Excite or inhibit is predicted, not measured. Is it still true if those "
    f"predictions are redrawn {N_SIGN_DRAWS} times?",
}
NUMBER = {a: i for i, a in enumerate(ASKS, 1)}  # an attack keeps its number all game
_FEW = f"{1 / THIN_SHARE:.0f}"
PASS_MARKS: dict[str, str] = {
    "stricter_threshold": f"at least 1 in {_FEW} of the cells must still connect at both levels, "
    "2 and 4 times as many contact points per link",
    "other_fly": f"at least 1 in {_FEW} of the same cells must connect in the second fly too",
    "each_side": f"at least 1 in {_FEW} of the cells must connect to the left side, and at least "
    f"1 in {_FEW} to the right side",
    "the_crowd": f"no more than {CROWD_HELD * 100:.0f} in 100 similar kinds of cell may connect "
    f"as strongly; above {CROWD_WEAKENED * 100:.0f} in 100 the claim is not special",
    "sign_guesses": f"at least {SIGN_HELD * 100:.0f} in 100 forecasts must agree",
}
NOT_AVAILABLE: dict[str, str] = {
    "silencing_simulation": "Not available yet: would silence neurons in a simulated brain.",
    "rewired_brain": "Not available yet: would repeat a simulation in brains with shuffled wiring.",
}


def label(ref: str) -> str:
    return DATASETS.get(ref, ref)


def named(attacks: list[str]) -> str:
    """Plain names of checks, as a list in words."""
    names = [NAMES[a].lower() for a in attacks]
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


# --- wiring ---------------------------------------------------------------------------------


@dataclass
class Wiring:
    """One connectome's connections (>= BASE_WEIGHT synapses) as arrays; rows are neurons."""

    neurons: pd.DataFrame
    weight: np.ndarray
    fraction: sp.csr_matrix  # [pre, post] = synapses / all input synapses of post
    prov: Provenance
    signs: np.ndarray
    synapses_in: np.ndarray  # per neuron, over connections of any size
    synapses_out: np.ndarray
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
        n = len(neurons)

        def totals(end: str) -> np.ndarray:
            t = store.query(f"SELECT {end} AS k, sum(weight)::DOUBLE AS w FROM edges GROUP BY 1")
            out = np.zeros(n)
            found = pd.Index(neurons["neuron_id"]).get_indexer(pd.Index(t["k"]))
            out[found[found >= 0]] = t["w"].to_numpy()[found >= 0]
            return out

        total = totals("post")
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
            synapses_in=total,
            synapses_out=totals("pre"),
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
    max_hops: int = Field(default=3, ge=1, le=MAX_HOPS)
    top_k: int = Field(default=1, ge=1, le=MAX_RANK)
    effect: Effect | None = None
    dataset: str = "malecns@1.0"
    min_weight: int = Field(default=BASE_WEIGHT, ge=BASE_WEIGHT)
    seed: int = 0

    @model_validator(mode="after")
    def _drop_unused(self) -> Claim:
        """The same sentence gets the same id: reset the setting this kind does not use."""
        if self.kind == "path":
            self.top_k = 1
        else:
            self.max_hops = 3
        return self

    def sentence(self) -> str:
        s, t = self.source, self.target
        if self.kind == "path":
            hops = "directly" if self.max_hops == 1 else f"within {self.max_hops} steps"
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

    @property
    def solid(self) -> bool:
        return self.true and not is_thin(self.numbers)


def found_words(kind: Kind, t: dict[str, Any]) -> str:
    """One test's numbers in words; used in the game and on the saved card."""
    k, n = t["source_neurons_with_a_route"], t["source_neurons"]
    if kind == "path":
        text = f"{k} of {n} source neurons connect"
        if t.get("synapses") and k:
            text += f", {t['synapses']:,} synapses in all"
    elif t["rank"] is None:
        text = "no synapses"
    else:
        text = (
            f"rank {t['rank']} of {t['partner_types']} types, {t['synapses']:,} synapses from "
            f"{k} of {n} source neurons"
        )
    if (net := t.get("net_signed")) is not None:
        sign = "excitatory" if net > 0 else "inhibitory" if net < 0 else "sign unknown"
        text += f", net {sign} (predicted transmitter)"
    return text


def is_thin(t: dict[str, Any]) -> bool:
    """True result, but under THIN_SHARE of the source neurons carry it."""
    return bool(t["source_neurons_with_a_route"] < THIN_SHARE * t["source_neurons"])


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
        if c.max_hops == 1:
            direct = _synapses(w, sources=sources)
            hit = (direct["w"] >= threshold) & np.isin(direct["post"].to_numpy(), targets)
            numbers["synapses"] = int(np.sum(direct["w"].to_numpy()[np.asarray(hit)]))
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
        pair = cast("pd.DataFrame", syn[labels == name])
        numbers = {
            "source_neurons_with_a_route": len(np.unique(pair["pre"].to_numpy())),
            "source_neurons": len(sources),
            "rank": rank,
            "synapses": n_syn,
            "partner_types": len(by_type),
            "top_types": dict(list(by_type.items())[:3]),
        }
        net = None
        if wanted is not None and ok:
            net = float((pair["w"].to_numpy() * w.signs[pair["pre"].to_numpy()]).sum())
    if wanted is not None and ok:
        assert net is not None
        numbers["net_signed"] = _sig(net)
        ok = net * wanted > 0
    text = found_words(c.kind, numbers)
    if ok and is_thin(numbers):
        text += f"; thin, fewer than 1 in {1 / THIN_SHARE:.0f}"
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
    pass_mark: str = Field(
        default="", description="What this check needs to count as held. A convention we chose."
    )
    numbers: dict[str, Any] = Field(default_factory=dict)


class Opening(BaseModel):
    true: bool
    headline: str
    numbers: dict[str, Any]


class ClaimCard(BaseModel):
    say: str | None = Field(
        description="Simple version: send the user exactly this text and nothing else. Null when "
        "the claim has no simple version. Ignore it in the expert version."
    )
    claim_id: str = Field(description="Pass this to attack_claim.")
    claim: str
    status: Status
    verdict: str = Field(description="Computed by code. Quote it; do not soften or upgrade it.")
    opening: Opening = Field(description="Whether the claim is true before any attack.")
    latest: Check | None = Field(description="The attack that was just run.")
    checks: list[Check]
    attacks_left: list[str] = Field(description="Ids for attack_claim, in the order of `menu`.")
    menu: list[str] = Field(description="Expert version: show these lines exactly as written.")
    caution: str | None = Field(
        description="Expert version: how complete the data are. Tell the user with the final card."
    )
    repair_hint: str | None = Field(
        description="A nearby claim nobody has attacked yet. Quote it with its warning."
    )
    provenance: list[Provenance]


@dataclass
class Session:
    claim: Claim
    opening: Test
    results: dict[str, Check] = field(default_factory=dict)
    prov: dict[str, Provenance] = field(default_factory=dict)
    repair: tuple[int, Claim] | None = None  # (synapse threshold, nearby claim true there)
    uneven: str = ""  # set when one side has far fewer traced synapses than the other
    auto: list[str] = field(default_factory=list)  # checks finish_claim ran by itself


_sessions: OrderedDict[str, Session] = OrderedDict()


def _applicable(c: Claim) -> list[str]:
    skip = set[str]()
    if c.effect is None:
        skip.add("sign_guesses")
    if c.kind != "path":
        skip.add("the_crowd")
    return [a for a in ASKS if a not in skip]


def by_outcome(s: Session) -> dict[str, list[str]]:
    by: dict[str, list[str]] = {}
    for name in ASKS:  # a fixed order, so a rebuilt card reads the same
        if name in s.results:
            by.setdefault(s.results[name].outcome, []).append(name)
    return by


def verdict(s: Session) -> tuple[Status, str]:
    """The worst outcome decides. "Still standing" needs every check that was run to have held."""
    c = s.claim
    if not s.opening.true:
        return "false_at_the_start", (
            f"False before any attack: at {c.min_weight}+ synapses in {label(c.dataset)}, "
            f"{s.opening.text}."
        )
    todo = _applicable(c)
    tail = f" Not run: {named([a for a in todo if a not in s.results] + list(NOT_AVAILABLE))}."
    if not s.results:
        return "untested", "True in the wiring as stated. Nothing has attacked it yet." + tail
    by = by_outcome(s)
    weak, unclear, held = (by.get(k, []) for k in ("weakened", "inconclusive", "held"))
    also = f" Also weakened by: {named(weak)}." if weak else ""
    unsure = f" Could not decide: {named(unclear)}." if unclear else ""
    if hit := by.get("broke"):
        return "killed", f"Killed by: {named(hit)}." + also + unsure + tail
    if by.get("not_special"):
        return "true_but_not_special", (
            "True, but not special: many comparable neuron types could make the same claim."
            + also
            + unsure
            + tail
        )
    if weak:
        return "wounded", f"Wounded, not dead. Weakened by: {named(weak)}." + unsure + tail
    if unclear:
        text = f"Not settled: {named(unclear)} could not give a clear yes or no."
        return "undecided", text + (f" Held: {named(held)}." if held else "") + tail
    return "still_standing", (
        f"Still standing after {len(held)} of {len(todo)} available attacks. That is not proof: "
        "this is wiring, not behaviour." + tail
    )


def attacks_left(s: Session) -> list[str]:
    return [a for a in _applicable(s.claim) if a not in s.results] if s.opening.true else []


ALTERNATIVE = "Untested alternative, do not cite yet:"


def alternative(s: Session) -> str:
    """The nearby claim after the ALTERNATIVE label; the same words in the game and the card."""
    if s.repair is None:
        return ""
    k, c = s.repair
    return f"in {label(c.dataset)}, counting only {k}+ synapses, {c.sentence()}."


def _card(s: Session, latest: Check | None, say: str | None = None) -> ClaimCard:
    c = s.claim
    status, text = verdict(s)
    checks = [
        s.results.get(a)
        or Check(attack=a, outcome="not_run", headline=ASKS[a], pass_mark=PASS_MARKS[a])
        for a in _applicable(c)
    ] + [Check(attack=a, outcome="not_run", headline=t) for a, t in NOT_AVAILABLE.items()]
    left = attacks_left(s)
    return ClaimCard(
        say=say,
        claim_id=c.id,
        claim=c.sentence(),
        status=status,
        verdict=text,
        opening=Opening(
            true=s.opening.true,
            headline=f"At {c.min_weight}+ synapses in {label(c.dataset)}: {s.opening.text}.",
            numbers=s.opening.numbers,
        ),
        latest=latest,
        checks=checks,
        attacks_left=left,
        menu=[f"{NUMBER[a]}. {NAMES[a]}. {ASKS[a]}" for a in left]
        + (["Or say stop to see your claim card."] if left else []),
        caution=s.uneven or None,
        repair_hint=f"{ALTERNATIVE} {alternative(s)}" if s.repair else None,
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
    outcome: Outcome = (
        "broke" if not twice.true else "held" if twice.solid and four.solid else "weakened"
    )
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
        return unclear(f"No second connectome is set up for {label(c.dataset)}.")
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
                return unclear(f"{t} has no matching name in {label(ref)}, so this tests nothing.")
            if others:
                return unclear(
                    f"{t} matches several types in {label(ref)}: "
                    f"{', '.join([found[t], *others])}. No single one can stand in for it."
                )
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
    where = f"In {label(ref)}, as {there.source} and {there.target}: "
    said = f"{'true' if test.true else 'FALSE'} ({test.text})."
    if broader:
        said += f" Name match is loose: {'; '.join(broader)}."
    outcome: Outcome = (
        "broke"
        if not test.true
        else "inconclusive"
        if broader
        else "held"
        if test.solid
        else "weakened"
    )
    return Check(
        attack="other_fly",
        outcome=outcome,
        headline=where + said,
        numbers={
            "dataset": ref,
            "names": found,
            "loose": "; ".join(broader),
            "true": test.true,
            **test.numbers,
        },
    )


def of_all(k: int, n: int, what: str = "") -> str:
    """ "all 126 cells", "none of the 23 cells", "11 of the 23 cells"."""
    text = f"all {n}" if k == n else f"none of the {n}" if k == 0 else f"{k} of the {n}"
    return f"{text} {what}".rstrip()


def own_sides(sides: dict[str, dict[str, Any]]) -> bool:
    """Every source neuron has a side, and only same-side ones connect, on both sides."""
    return all(
        t["same_side_connected"] == t["source_neurons_with_a_route"] > 0 for t in sides.values()
    ) and all(
        sum(x["same_side_total"] for x in sides.values()) == t["source_neurons"]
        for t in sides.values()
    )


def side_split(sides: dict[str, dict[str, Any]], connected: int, src: str, tgt: str) -> str:
    """How the connected source neurons divide over left and right targets (path claims).

    ``connected`` is how many reach any target. The two side counts are parts of that number, so
    they are never written as if each were a separate score out of all neurons.
    """
    left, right = (sides[k]["source_neurons_with_a_route"] for k in ("left", "right"))
    who = of_all(connected, sides["left"]["source_neurons"], src)
    who = who[0].upper() + who[1:]
    if not connected:
        return f"{who} connect to either side."
    if not (left and right):
        full, empty = ("left", "right") if left else ("right", "left")
        return f"{who} connect, and only to the {full} {tgt}. None connect to the {empty} {tgt}."
    if own_sides(sides):
        ll = of_all(left, sides["left"]["same_side_total"])
        rr = of_all(right, sides["right"]["same_side_total"])
        return (
            f"{who} connect, each to its own side: {ll} on the left to the left {tgt}, and {rr} "
            f"on the right to the right {tgt}."
        )
    both = left + right - connected
    return (
        f"{who} connect: {left - both} only to the left {tgt}, {right - both} only to the right "
        f"{tgt}, and {both} to both."
    )


def side_words(c: Claim, sides: dict[str, dict[str, Any]], opening: Test) -> str:
    if c.kind == "path":
        connected = opening.numbers["source_neurons_with_a_route"]
        text = side_split(sides, connected, f"{c.source} neurons", c.target)
        counts = [f"{k} {t['synapses']:,}" for k, t in sides.items() if t.get("synapses")]
        if counts:
            text += f" Synapses: {', '.join(counts)}."
        signs = [
            f"{'excitatory' if t['net_signed'] > 0 else 'inhibitory'} on the {k}"
            for k, t in sides.items()
            if t.get("net_signed")
        ]
        if signs:
            text += f" Net effect (predicted transmitter): {', '.join(signs)}."
        return text
    who = c.source if c.kind == "top_output" else c.target
    return " ".join(f"{k.capitalize()} {who}: {found_words(c.kind, t)}." for k, t in sides.items())


def _halves(c: Claim, w: Wiring) -> dict[str, np.ndarray]:
    """The end the claim is about (the source of a top-output claim), split by side."""
    split = _ends(w, c)[0 if c.kind == "top_output" else 1]
    return {side: split[w.sides[split] == side] for side in ("left", "right")}


def _side_tests(c: Claim, w: Wiring) -> dict[str, Test]:
    src, tgt = _ends(w, c)
    return {
        side: evaluate(
            c, w, *((half, tgt) if c.kind == "top_output" else (src, half)), c.min_weight
        )
        for side, half in _halves(c, w).items()
    }


def _uneven(c: Claim, w: Wiring) -> str:
    """A caution when one side has over UNEVEN times the synapses of the other, else ''."""
    halves = _halves(c, w)
    if not all(len(h) for h in halves.values()):
        return ""
    out = c.kind == "top_output"
    every = w.synapses_out if out else w.synapses_in
    counted: dict[str, float] = {}
    for side, half in halves.items():
        own = _synapses(w, sources=half) if out else _synapses(w, targets=half)
        counted[side] = float(own["w"].to_numpy().sum()) / len(half)
    low, high = sorted(counted, key=lambda k: counted[k])
    if counted[high] <= UNEVEN * counted[low]:
        return ""
    who, what = (c.source, "output") if out else (c.target, "input")
    each = " per neuron" if max(len(h) for h in halves.values()) > 1 else ""
    total = {k: float(every[h].mean()) for k, h in halves.items()}
    return (
        f"The {low} {who} has {counted[low]:,.0f} {what} synapses{each} in connections of "
        f"{BASE_WEIGHT} or more ({total[low]:,.0f} in all); the {high} has {counted[high]:,.0f} "
        f"({total[high]:,.0f} in all). The {low} may be less completely reconstructed."
    )


def _each_side(s: Session, w: Wiring) -> Check:
    c = s.claim
    for side, half in _halves(c, w).items():
        if not len(half):
            return Check(
                attack="each_side",
                outcome="inconclusive",
                headline=f"No {side} neurons to test, so the two halves cannot be compared.",
            )
    src, _ = _ends(w, c)
    tests = _side_tests(c, w)
    who = c.source if c.kind == "top_output" else c.target
    numbers = {k: {"true": t.true, **t.numbers} for k, t in tests.items()}
    if c.kind == "path":
        for side, half in _halves(c, w).items():
            same = src[w.sides[src] == side]
            hit = strengths(w, half, c.max_hops, c.min_weight)[same] > 0
            numbers[side] |= {"same_side_connected": int(hit.sum()), "same_side_total": len(same)}
    said = "; ".join(f"{k}: {'true' if t.true else 'FALSE'}" for k, t in tests.items())
    n = sum(t.true for t in tests.values())
    return Check(
        attack="each_side",
        outcome="broke"
        if n == 0
        else "held"
        if all(t.solid for t in tests.values())
        else "weakened",
        headline=f"Testing the {who} neurons of each side apart, {said}. "
        + side_words(c, numbers, s.opening)
        + (f" Caution: {s.uneven}" if s.uneven else ""),
        numbers=numbers,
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
    kind = group.replace("_", " ")
    peers = (supers == group).to_numpy() & ~np.isin(w.types, [c.source, c.target])
    grouped = pd.Series(score[peers]).groupby(w.types[peers]).mean()  # drops untyped neurons
    means = np.asarray(grouped, dtype=float)
    if len(means) < MIN_PEERS:
        return Check(
            attack="the_crowd",
            outcome="inconclusive",
            headline=f"Only {len(means)} other {kind} types; at least {MIN_PEERS} are needed.",
        )
    mine = float(score[src].mean())
    reach, beat = float((means > 0).mean()), float((means >= mine).mean())
    outcome: Outcome = (
        "held" if beat <= CROWD_HELD else "weakened" if beat <= CROWD_WEAKENED else "not_special"
    )
    return Check(
        attack="the_crowd",
        outcome=outcome,
        headline=f"Of {len(means)} other {kind} types, {reach:.0%} also reach {c.target} this "
        f"way, and {beat:.1%} do so at least as strongly as {c.source}. Up to "
        f"{CROWD_HELD:.0%} counts as held, up to {CROWD_WEAKENED:.0%} as weakened.",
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
    if rank is None or rank <= c.top_k or rank > MAX_RANK:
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
    elif text := _uneven(c, w):
        s.uneven = text
    _sessions[c.id] = s
    _sessions.move_to_end(c.id)
    while len(_sessions) > MAX_CLAIMS:
        _sessions.popitem(last=False)
    return _card(s, None, simple.opening(s) if simple.known(c) else None)


def open_session(claim_id: str) -> Session:
    s = _sessions.get(claim_id)
    if s is None:
        raise ToolError(
            f"No open claim {claim_id!r}. Call state_claim first (claims are kept in "
            "memory and are lost when the server restarts)."
        )
    return s


def tried_pairs() -> set[tuple[str, str]]:
    """Source and target of every claim attacked since the server started."""
    return {(s.claim.source, s.claim.target) for s in _sessions.values() if s.results}


def attack_claim(claim_id: str, attack: Attack) -> ClaimCard:
    s = open_session(claim_id)
    if not s.opening.true:
        raise ToolError("This claim is already false as stated. State a new one with state_claim.")
    left = attacks_left(s)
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
    result.pass_mark = PASS_MARKS[attack]
    s.results[attack] = result
    if attack == "stricter_threshold" and result.outcome == "broke":
        s.repair = _repair(s.claim, w, 2 * s.claim.min_weight)
    return _card(s, result, simple.after_attack(s, result) if simple.known(s.claim) else None)


def finish_claim(claim_id: str) -> ClaimCard:
    """The final card. When one side of the target is poorly mapped, the left/right check is
    run now if the player skipped it: the card may not hint at a result it calls "not run"."""
    s = open_session(claim_id)
    if s.uneven and "each_side" not in s.results:
        s.results["each_side"] = _each_side(s, load(s.claim.dataset))
        s.results["each_side"].pass_mark = PASS_MARKS["each_side"]
        s.auto.append("each_side")
    return _card(s, None, simple.final(s) if simple.known(s.claim) else None)


from flyconn_mcp import simple  # noqa: E402  (simple imports this module)

"""Compare one cell type's partners between two datasets (e.g. MaleCNS vs FlyWire 783).

Same method as ``flyconn.compare.compare_type`` (flyconn ADR-0003): types are matched through
the cross-reference column the releases publish (MaleCNS ``fafb_783_cell_type``), each neuron's
profile is its partner-type fractions, and the statistic (cross-dataset cosine dissimilarity
minus the mean within-dataset left/right dissimilarity) is tested against a permutation null
that shuffles dataset labels within each side.

flyconn builds both full connectivity matrices for this (several GB for MaleCNS + FlyWire).
Here the per-neuron partner counts come from one SQL aggregation per dataset over only the
query type's edges; the profiles, statistic and permutations then follow flyconn step by step,
so the numbers match (checked against flyconn in the tests).
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import pandas as pd
from flyconn.compare import match_types, verdict_for
from flyconn.data.store import Store
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from flyconn_mcp.provenance import Provenance, provenance
from flyconn_mcp.queries import open_store, rows, text, unknown_type

Direction = Literal["upstream", "downstream"]
SIDES = ("left", "right")
UNMATCHED = "__unmatched__"
MAX_PERMUTATIONS = 10_000


class TypeMatch(BaseModel):
    cell_type_a: str
    cell_type_b: str
    n_neurons_a: int = Field(description="Neurons of the type on the left or right side in a.")
    n_neurons_b: int
    matched_by: str = Field(
        description="Cross-reference column used to match the names, or 'given' if type_b was "
        "passed explicitly."
    )
    other_matches: list[str] = Field(
        description="Other types in b that a's cross-reference lists for this type."
    )


class PartnerDifference(BaseModel):
    partner_type: str = Field(description="Partner type, in dataset b's names.")
    fraction_a: float = Field(description="Mean share of the type's synapses in dataset a.")
    fraction_b: float
    difference: float = Field(description="fraction_a - fraction_b.")


class CrossComparison(BaseModel):
    dataset_a: str
    dataset_b: str
    match: TypeMatch
    direction: Direction
    cross_similarity: float = Field(
        description="Cosine similarity of the mean partner profiles of a and b (1 = identical)."
    )
    within_similarity_a: float | None = Field(
        description="Left vs right cosine similarity within a; null if one side has no neurons."
    )
    within_similarity_b: float | None
    statistic: float = Field(
        description="Cross-dataset dissimilarity minus mean within-dataset left/right "
        "dissimilarity; above 0 means a and b differ more than left and right do."
    )
    p_value: float = Field(description="Permutation p-value (labels shuffled within each side).")
    z: float
    verdict: str
    unmatched_fraction_a: float = Field(
        description="Share of a's synapses to partners with no name in b's vocabulary; excluded."
    )
    unmatched_fraction_b: float
    partner_differences: list[PartnerDifference] = Field(
        description="Partner types with the largest |fraction_a - fraction_b|."
    )
    caveats: list[str]
    provenance: Provenance = Field(description="Provenance of dataset a, with all parameters.")
    provenance_b: Provenance


def _xref_column(a: Store, b: Store) -> str | None:
    """Column of ``a`` holding ``b``'s type names (flyconn's rule), if a has it."""
    prefix = {"flywire": "fafb", "hemibrain": "hemibrain", "manc": "manc", "malecns": "malecns"}
    name = prefix.get(b.spec.name)
    col = f"{name}_{b.spec.version.replace('.', '')}_cell_type" if name else None
    return col if col in set(a.query("SELECT * FROM neurons LIMIT 0").columns) else None


def _resolve(
    a: Store, b: Store, cell_type: str, type_b: str | None, xref: str | None
) -> tuple[str, str, list[str]]:
    """b's name for ``cell_type``, how it was matched, and other candidates."""
    if not rows(a, "SELECT 1 FROM neurons WHERE cell_type = ? LIMIT 1", [cell_type]):
        raise unknown_type(a, cell_type)
    if type_b is not None:
        if not rows(b, "SELECT 1 FROM neurons WHERE cell_type = ? LIMIT 1", [type_b]):
            raise unknown_type(b, type_b)
        return type_b, "given", []
    mapping = match_types(a, b, source=xref)
    hits = mapping[mapping["type_a"] == cell_type]
    if hits.empty:
        listed = ""
        if xref:
            found = rows(
                a, f'SELECT DISTINCT "{xref}" AS x FROM neurons WHERE cell_type = ?', [cell_type]
            )
            names = sorted({s for r in found if (s := text(r["x"]))})
            listed = f" Its {xref} is {', '.join(names)}." if names else f" Its {xref} is empty."
        raise ToolError(
            f"{cell_type!r} in {a.ref} has no matching type in {b.ref}.{listed} "
            f"Pass type_b with {b.ref}'s name if you know it (find_neurons on {b.ref} helps)."
        )
    names = [str(x) for x in hits["type_b"]]
    return names[0], str(hits.iloc[0]["source"]), names[1:]


def _profiles(
    store: Store, cell_type: str, label_col: str | None, direction: Direction, min_weight: int
) -> dict[str, pd.DataFrame]:
    """Per-neuron partner-label synapse fractions for each side (rows = neurons).

    Neurons of the type with no partners at the threshold get all-zero rows, as in flyconn.
    """
    own, other = ("pre", "post") if direction == "downstream" else ("post", "pre")
    label = f'p."{label_col}"' if label_col else "p.cell_type"
    counts = store.query(
        f"SELECT q.neuron_id AS nid, coalesce({label}, ?) AS label, sum(e.weight) AS w "
        f"FROM edges e JOIN neurons q ON q.neuron_id = e.{own} "
        f"JOIN neurons p ON p.neuron_id = e.{other} "
        "WHERE q.cell_type = ? AND e.weight >= ? AND q.side IN ('left', 'right') "
        "GROUP BY 1, 2",
        [UNMATCHED, cell_type, min_weight],
    )
    wide = counts.pivot_table(index="nid", columns="label", values="w", aggfunc="sum").fillna(0.0)
    out: dict[str, pd.DataFrame] = {}
    for side in SIDES:
        ids = store.query(
            "SELECT neuron_id FROM neurons WHERE cell_type = ? AND side = ? ORDER BY neuron_id",
            [cell_type, side],
        )["neuron_id"].tolist()
        block = wide.reindex(index=ids, fill_value=0.0).astype(float)
        totals = block.sum(axis=1).to_numpy()
        out[side] = block.div(np.where(totals > 0, totals, 1.0), axis=0)
    return out


def _cosine(u: np.ndarray, v: np.ndarray) -> float:
    nu, nv = np.linalg.norm(u), np.linalg.norm(v)
    return float(u @ v / (nu * nv)) if nu > 0 and nv > 0 else 0.0


def _stat(groups: dict[tuple[str, str], np.ndarray]) -> float:
    """flyconn.compare.types._stat: cross dissimilarity minus mean within L/R dissimilarity."""
    mean = {k: v.mean(axis=0) for k, v in groups.items() if len(v)}
    a = np.vstack([groups[("a", s)] for s in SIDES]).mean(axis=0)
    b = np.vstack([groups[("b", s)] for s in SIDES]).mean(axis=0)
    within = [
        1 - _cosine(mean[(ds, "left")], mean[(ds, "right")])
        for ds in ("a", "b")
        if (ds, "left") in mean and (ds, "right") in mean
    ]
    return 1 - _cosine(a, b) - (float(np.mean(within)) if within else 0.0)


def compare_across_datasets(
    cell_type: str,
    dataset_a: str,
    dataset_b: str,
    type_b: str | None,
    direction: Direction,
    min_weight: int,
    n_permutations: int,
    seed: int,
    top_n: int,
) -> CrossComparison:
    if dataset_a == dataset_b:
        raise ToolError("dataset_a and dataset_b must differ.")
    a, b = open_store(dataset_a), open_store(dataset_b)
    try:
        xref = _xref_column(a, b)
        name_b, matched_by, others = _resolve(a, b, cell_type, type_b, xref)
        frames = {
            ("a", s): f for s, f in _profiles(a, cell_type, xref, direction, min_weight).items()
        } | {("b", s): f for s, f in _profiles(b, name_b, None, direction, min_weight).items()}
        prov_params: dict[str, Any] = {
            "cell_type": cell_type,
            "type_b": name_b,
            "direction": direction,
            "n_permutations": n_permutations,
            "seed": seed,
            "partner_vocabulary_a": xref or "cell_type",
            "partner_vocabulary_b": "cell_type",
            "method": "flyconn.compare.compare_type (ADR-0003), SQL-scoped",
        }
        prov_a = provenance(a, **prov_params)
        prov_b = provenance(b, **prov_params)
    finally:
        a.close()
        b.close()

    n_a = sum(len(frames[("a", s)]) for s in SIDES)
    n_b = sum(len(frames[("b", s)]) for s in SIDES)
    if n_a == 0 or n_b == 0:
        missing = dataset_a if n_a == 0 else dataset_b
        raise ToolError(
            f"No left/right neurons of {cell_type!r}/{name_b!r} in {missing}; the left/right "
            "null model needs sided neurons."
        )

    unmatched: dict[str, list[float]] = {"a": [], "b": []}
    labels: list[str] = []
    for (ds, _), f in frames.items():
        unmatched[ds].extend(f[UNMATCHED].tolist() if UNMATCHED in f.columns else [0.0] * len(f))
        labels.extend(str(c) for c in f.columns if c != UNMATCHED and str(c) not in labels)
    cols = sorted(labels)
    groups: dict[tuple[str, str], np.ndarray] = {}
    for k, f in frames.items():
        kept = f.reindex(columns=cols, fill_value=0.0)
        totals = kept.sum(axis=1).to_numpy()
        groups[k] = kept.div(np.where(totals > 0, totals, 1.0), axis=0).to_numpy()
        if not len(f):
            groups[k] = np.zeros((0, len(cols)))

    observed = _stat(groups)
    mean_a = np.vstack([groups[("a", s)] for s in SIDES]).mean(axis=0)
    mean_b = np.vstack([groups[("b", s)] for s in SIDES]).mean(axis=0)

    def within(ds: str) -> float | None:
        left, right = groups[(ds, "left")], groups[(ds, "right")]
        if not (len(left) and len(right)):
            return None
        return round(_cosine(left.mean(axis=0), right.mean(axis=0)), 4)

    rng = np.random.default_rng(seed)
    null = np.empty(n_permutations)
    for k in range(n_permutations):
        perm: dict[tuple[str, str], np.ndarray] = {}
        for side in SIDES:
            pool = np.vstack([groups[("a", side)], groups[("b", side)]])
            na = len(groups[("a", side)])
            order = rng.permutation(len(pool))
            perm[("a", side)] = pool[order[:na]]
            perm[("b", side)] = pool[order[na:]]
        null[k] = _stat(perm)
    p = float((1 + (null >= observed).sum()) / (n_permutations + 1))
    sd = float(null.std(ddof=1)) if len(null) > 1 else 0.0
    z = float((observed - null.mean()) / sd) if sd > 0 else 0.0

    diffs = sorted(
        (
            PartnerDifference(
                partner_type=c,
                fraction_a=round(float(fa), 4),
                fraction_b=round(float(fb), 4),
                difference=round(float(fa - fb), 4),
            )
            for c, fa, fb in zip(cols, mean_a, mean_b, strict=True)
        ),
        key=lambda d: -abs(d.difference),
    )[:top_n]

    un_a = float(np.mean(unmatched["a"])) if unmatched["a"] else 0.0
    un_b = float(np.mean(unmatched["b"])) if unmatched["b"] else 0.0
    caveats = [
        "Connectomes are wiring; partner fractions use synapse counts with dataset-specific "
        "detection and thresholds.",
        f"Type matching uses the published cross-reference ({xref or 'cell_type'}); partner "
        f"types without a name in {dataset_b} are excluded and reported as unmatched_fraction.",
        "Left/right variability within a brain is the null (Schlegel et al. 2024); differences "
        "between individual animals cannot be separated from sex or dataset.",
    ]
    if max(un_a, un_b) > 0.05:
        caveats.append(
            f"Unmatched partners excluded: {un_a:.0%} of {dataset_a} and {un_b:.0%} of "
            f"{dataset_b} synapses of this type; the comparison covers the rest."
        )
    if min(n_a, n_b) <= 2:
        caveats.append(
            "Very few neurons per type: the permutation test has little resolution; treat the "
            "p-value as descriptive."
        )
    prov_a.min_weight = prov_b.min_weight = min_weight
    return CrossComparison(
        dataset_a=dataset_a,
        dataset_b=dataset_b,
        match=TypeMatch(
            cell_type_a=cell_type,
            cell_type_b=name_b,
            n_neurons_a=n_a,
            n_neurons_b=n_b,
            matched_by=matched_by,
            other_matches=others,
        ),
        direction=direction,
        cross_similarity=round(_cosine(mean_a, mean_b), 4),
        within_similarity_a=within("a"),
        within_similarity_b=within("b"),
        statistic=round(observed, 4),
        p_value=round(p, 4),
        z=round(z, 2),
        verdict=verdict_for(p, observed),
        unmatched_fraction_a=round(un_a, 3),
        unmatched_fraction_b=round(un_b, 3),
        partner_differences=diffs,
        caveats=caveats,
        provenance=prov_a,
        provenance_b=prov_b,
    )

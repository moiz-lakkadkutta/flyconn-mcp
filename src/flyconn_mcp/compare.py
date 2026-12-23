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

from dataclasses import dataclass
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
    partner_type: str = Field(
        description="Partner type, in the names the two datasets share: "
        "dataset b's, or dataset a's when only b publishes a cross-reference."
    )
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
        description="Share of a's synapses to partners with no name in the shared vocabulary; "
        "excluded."
    )
    unmatched_fraction_b: float
    partner_differences: list[PartnerDifference] = Field(
        description="Partner types with the largest |fraction_a - fraction_b|."
    )
    caveats: list[str]
    provenance: Provenance = Field(description="Provenance of dataset a, with all parameters.")
    provenance_b: Provenance


def _xref_column(a: Store, b: Store) -> str | None:
    """Column of ``a`` holding ``b``'s type names (flyconn's rule), if a has it and it is filled.

    The harmonized schema gives every store every cross-reference column, so a column that
    exists can still be entirely null (FlyWire 783 has no MaleCNS names).
    """
    prefix = {"flywire": "fafb", "hemibrain": "hemibrain", "manc": "manc", "malecns": "malecns"}
    name = prefix.get(b.spec.name)
    col = f"{name}_{b.spec.version.replace('.', '')}_cell_type" if name else None
    if col not in set(a.query("SELECT * FROM neurons LIMIT 0").columns):
        return None
    return col if rows(a, f'SELECT 1 FROM neurons WHERE "{col}" IS NOT NULL LIMIT 1', []) else None


@dataclass(frozen=True)
class Naming:
    """How two datasets' type names are put into one vocabulary.

    ``col_a`` / ``col_b`` are the columns that label partners in each dataset; at most one of
    them is a cross-reference column, and the other is ``cell_type``.
    """

    col_a: str
    col_b: str
    source: str  # how the names were matched, for the reader

    @property
    def reversed(self) -> bool:
        return self.col_b != "cell_type"


def naming(a: Store, b: Store) -> Naming:
    """a's cross-reference to b if it is filled, else b's to a, else identical names."""
    if xref := _xref_column(a, b):
        return Naming(xref, "cell_type", xref)
    if xref := _xref_column(b, a):
        return Naming("cell_type", xref, f"{xref} of {b.ref}")
    return Naming("cell_type", "cell_type", "cell_type")


def _split(names: object) -> list[str]:
    return [s for part in (text(names) or "").split(",") if (s := part.strip())]


def resolve(
    a: Store, b: Store, cell_type: str, type_b: str | None, names: Naming
) -> tuple[str, str, list[str]]:
    """b's name for ``cell_type``, how it was matched, and other candidates."""
    if not rows(a, "SELECT 1 FROM neurons WHERE cell_type = ? LIMIT 1", [cell_type]):
        raise unknown_type(a, cell_type)
    if type_b is not None:
        if not rows(b, "SELECT 1 FROM neurons WHERE cell_type = ? LIMIT 1", [type_b]):
            raise unknown_type(b, type_b)
        return type_b, "given", []
    listed = ""
    if names.reversed:
        # b's neurons carry a's names: take b's types that list cell_type, most neurons first.
        found = rows(
            b,
            f'SELECT cell_type, "{names.col_b}" AS x, count(*) AS n FROM neurons '
            f'WHERE cell_type IS NOT NULL AND contains("{names.col_b}", ?) GROUP BY 1, 2',
            [cell_type],
        )
        counts: dict[str, int] = {}
        for r in found:
            if cell_type in _split(r["x"]):
                key = str(r["cell_type"])
                counts[key] = counts.get(key, 0) + int(r["n"])
        hits = sorted(counts, key=lambda t: (-counts[t], t))
    else:
        mapping = match_types(a, b, source=names.col_a)
        hits = [str(x) for x in mapping[mapping["type_a"] == cell_type]["type_b"]]
        if not hits and names.col_a != "cell_type":
            values = rows(
                a,
                f'SELECT DISTINCT "{names.col_a}" AS x FROM neurons WHERE cell_type = ?',
                [cell_type],
            )
            given = sorted({s for r in values if (s := text(r["x"]))})
            listed = f" Its {names.col_a} is {', '.join(given) if given else 'empty'}."
    if not hits:
        raise ToolError(
            f"{cell_type!r} in {a.ref} has no matching type in {b.ref}.{listed} "
            f"Pass type_b with {b.ref}'s name if you know it (find_neurons on {b.ref} helps)."
        )
    hits = list(dict.fromkeys(hits))
    return hits[0], names.source, hits[1:]


def _profiles(
    store: Store, cell_type: str, label_col: str, direction: Direction, min_weight: int
) -> dict[str, pd.DataFrame]:
    """Per-neuron partner-label synapse fractions for each side (rows = neurons).

    Neurons of the type with no partners at the threshold get all-zero rows, as in flyconn.
    """
    own, other = ("pre", "post") if direction == "downstream" else ("post", "pre")
    label = f'p."{label_col}"'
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
        names = naming(a, b)
        name_b, matched_by, others = resolve(a, b, cell_type, type_b, names)
        frames = {
            ("a", s): f
            for s, f in _profiles(a, cell_type, names.col_a, direction, min_weight).items()
        } | {
            ("b", s): f for s, f in _profiles(b, name_b, names.col_b, direction, min_weight).items()
        }
        prov_params: dict[str, Any] = {
            "cell_type": cell_type,
            "type_b": name_b,
            "direction": direction,
            "n_permutations": n_permutations,
            "seed": seed,
            "partner_vocabulary_a": names.col_a,
            "partner_vocabulary_b": names.col_b,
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

    for ds, ref, name in (("a", dataset_a, cell_type), ("b", dataset_b, name_b)):
        if not any(g.any() for (d, _), g in groups.items() if d == ds):
            raise ToolError(
                f"{cell_type!r} and {name_b!r} cannot be compared: {name!r} in {ref} has no "
                f"{direction} partners at min_weight={min_weight} with a name in the shared "
                "vocabulary. This is missing evidence, not a similarity result. "
                "Try a lower min_weight."
            )
    observed = _stat(groups)
    mean_a = np.vstack([groups[("a", s)] for s in SIDES]).mean(axis=0)
    mean_b = np.vstack([groups[("b", s)] for s in SIDES]).mean(axis=0)

    def within(ds: str) -> float | None:
        left, right = groups[(ds, "left")], groups[(ds, "right")]
        if not (len(left) and len(right)):
            return None
        return round(_cosine(left.mean(axis=0), right.mean(axis=0)), 4)

    if names.source == "cell_type" and not (mean_a * mean_b).any():
        raise ToolError(
            f"{cell_type!r} and {name_b!r} cannot be compared: {dataset_a} and {dataset_b} have "
            "no cross-reference for each other's names, and none of the partner names are the "
            "same, so a naming mismatch cannot be told from a difference in wiring."
        )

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
        f"Type matching uses the published cross-reference ({names.source}); partner "
        f"types without a name in {dataset_a if names.reversed else dataset_b} are "
        "excluded and reported as unmatched_fraction.",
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

"""compare_across_datasets on two synthetic stores (malecns@1.0 and flywire@783), offline.

MaleCNS neurons carry ``fafb_783_cell_type``: type T00k maps to FlyWire's F00k, and a few
neurons have no cross-reference, so some partners are unmatched. The SQL-scoped tool is
checked against flyconn's own ``compare_type`` (which builds full matrices) on these stores.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from conftest import write_store
from flyconn.compare import compare_type
from flyconn.data.store import Store
from flyconn.testing import synthetic_connectome
from mcp import Client

from flyconn_mcp.server import server

pytestmark = pytest.mark.anyio


def _flywire_name(t: object) -> object:
    return None if t is None or pd.isna(t) else str(t).replace("T", "F", 1)


@pytest.fixture
def pair(cache: Path) -> Path:
    neurons_a, edges_a = synthetic_connectome(n_neurons=60, n_edges=600, seed=3)
    neurons_a["fafb_783_cell_type"] = neurons_a["cell_type"].map(_flywire_name)
    neurons_a.loc[neurons_a.index[::7], "fafb_783_cell_type"] = None  # no FlyWire match
    neurons_a.loc[0, ["cell_type", "fafb_783_cell_type"]] = ["MULTI", "F000,F001"]
    neurons_a.loc[1, ["cell_type", "fafb_783_cell_type"]] = ["LONELY", None]
    write_store(neurons_a, edges_a, "malecns@1.0")
    neurons_b, edges_b = synthetic_connectome(n_neurons=60, n_edges=600, seed=4)
    neurons_b["cell_type"] = neurons_b["cell_type"].map(_flywire_name)
    write_store(neurons_b, edges_b, "flywire@783")
    return cache


def assert_same(got: float | None, want: float) -> None:
    """flyconn reports NaN for a missing side; the tool reports null (JSON has no NaN)."""
    if math.isnan(want):
        assert got is None
    else:
        assert got == pytest.approx(want, abs=1e-4)


async def call(args: dict[str, Any]) -> dict[str, Any]:
    async with Client(server) as client:
        result = await client.call_tool("compare_across_datasets", args)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def error(args: dict[str, Any]) -> str:
    async with Client(server) as client:
        result = await client.call_tool("compare_across_datasets", args)
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


@pytest.mark.parametrize(
    ("cell_type", "direction", "min_weight"),
    [("T000", "downstream", 1), ("T001", "upstream", 1), ("T002", "downstream", 5)],
)
async def test_matches_flyconn_compare_type(
    pair: Path, cell_type: str, direction: str, min_weight: int
) -> None:
    out = await call(
        {
            "cell_type": cell_type,
            "direction": direction,
            "min_weight": min_weight,
            "n_permutations": 200,
        }
    )
    a, b = Store.open("malecns@1.0"), Store.open("flywire@783")
    ref = compare_type(
        a,
        b,
        cell_type,
        direction="out" if direction == "downstream" else "in",
        n_permutations=200,
        seed=0,
        min_weight=min_weight,
    )
    a.close()
    b.close()
    assert out["match"]["cell_type_b"] == ref.type_b == cell_type.replace("T", "F")
    assert out["match"]["matched_by"] == "fafb_783_cell_type"
    assert (out["match"]["n_neurons_a"], out["match"]["n_neurons_b"]) == (ref.n_a, ref.n_b)
    assert out["cross_similarity"] == pytest.approx(ref.cross_similarity, abs=1e-4)
    assert_same(out["within_similarity_a"], ref.within_similarity_a)
    assert_same(out["within_similarity_b"], ref.within_similarity_b)
    assert out["statistic"] == pytest.approx(ref.statistic, abs=1e-4)
    assert out["p_value"] == pytest.approx(ref.p_value, abs=1e-4)
    assert out["verdict"] == ref.verdict
    assert out["unmatched_fraction_a"] == pytest.approx(ref.unmatched_fraction_a, abs=1e-3)
    top = ref.partner_differences.iloc[0]
    assert abs(out["partner_differences"][0]["difference"]) == pytest.approx(
        abs(float(top["difference"])), abs=1e-4
    )
    prov = out["provenance"]
    assert prov["dataset"] == "malecns@1.0" and prov["min_weight"] == min_weight
    assert out["provenance_b"]["dataset"] == "flywire@783"


async def test_comma_separated_cross_reference_lists_other_matches(pair: Path) -> None:
    out = await call({"cell_type": "MULTI", "n_permutations": 10})
    assert out["match"]["cell_type_b"] == "F000"
    assert out["match"]["other_matches"] == ["F001"]


async def test_type_b_overrides_the_cross_reference(pair: Path) -> None:
    out = await call({"cell_type": "T000", "type_b": "F001", "n_permutations": 10})
    assert out["match"]["cell_type_b"] == "F001"
    assert out["match"]["matched_by"] == "given"


async def test_no_cross_reference_suggests_type_b(pair: Path) -> None:
    text = await error({"cell_type": "LONELY"})
    assert "no matching type in flywire@783" in text and "type_b" in text


async def test_unknown_type_suggests_find_neurons(pair: Path) -> None:
    assert "find_neurons" in await error({"cell_type": "t000"})


async def test_uncached_dataset_gives_pull_command(store: Path) -> None:
    text = await error({"cell_type": "TGT"})
    assert "flyconn data pull flywire@783 --level weights" in text


async def test_reverse_direction_uses_the_other_datasets_cross_reference(pair: Path) -> None:
    """FlyWire has the malecns column but it is empty; MaleCNS holds the names both ways."""
    args = {"direction": "upstream", "min_weight": 1, "n_permutations": 200}
    forward = await call({"cell_type": "T002", **args})
    reverse = await call(
        {"cell_type": "F002", "dataset_a": "flywire@783", "dataset_b": "malecns@1.0", **args}
    )
    assert reverse["match"]["cell_type_b"] == "T002"
    assert "malecns@1.0" in reverse["match"]["matched_by"]
    assert forward["cross_similarity"] > 0
    assert reverse["cross_similarity"] == pytest.approx(forward["cross_similarity"], abs=1e-4)
    assert reverse["statistic"] == pytest.approx(forward["statistic"], abs=1e-4)
    assert reverse["unmatched_fraction_b"] == forward["unmatched_fraction_a"]
    given = await call(
        {
            "cell_type": "F002",
            "type_b": "T002",
            "dataset_a": "flywire@783",
            "dataset_b": "malecns@1.0",
            **args,
        }
    )
    assert given["cross_similarity"] == reverse["cross_similarity"]


async def test_no_comparable_partners_is_an_error_not_a_verdict(cache: Path) -> None:
    """Without any cross-reference no partner names are shared: refuse, never 'no difference'."""
    for ref, seed in (("malecns@1.0", 3), ("flywire@783", 4)):
        neurons, edges = synthetic_connectome(n_neurons=60, n_edges=600, seed=seed)
        if ref == "flywire@783":
            neurons["cell_type"] = neurons["cell_type"].map(_flywire_name)
        write_store(neurons, edges, ref)
    text = await error({"cell_type": "T002", "type_b": "F002", "min_weight": 1})
    assert "cannot be compared" in text


async def test_no_partners_at_threshold_is_an_error_not_a_verdict(pair: Path) -> None:
    text = await error({"cell_type": "T002", "min_weight": 10_000})
    assert "cannot be compared" in text

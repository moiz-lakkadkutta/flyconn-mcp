"""The flyconn MCP server and its tools."""

from __future__ import annotations

import sys
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from flyconn_mcp import __version__, claim_page, compare, paths, queries, reviewer, simple
from flyconn_mcp.compare import CrossComparison
from flyconn_mcp.datasets import DatasetCatalogue, catalogue
from flyconn_mcp.paths import PathSearch
from flyconn_mcp.queries import Direction, NeuronSearch, Partners
from flyconn_mcp.reviewer import ClaimCard

INSTRUCTIONS = """\
flyconn queries public Drosophila connectomes (MaleCNS, FlyWire, BANC, ...) offline and runs
in-silico experiments on them. Wiring is measured; neurotransmitter signs are predicted;
simulation outputs are model predictions. Report results with their controls and provenance,
and never download a dataset without telling the user its size first.
To test whether a claim about wiring holds up, use state_claim and attack_claim; their code
decides each outcome and the verdict, so report those as they are.
"""

server = MCPServer(
    name="flyconn",
    title="flyconn: Drosophila connectome experiments",
    instructions=INSTRUCTIONS,
    website_url="https://github.com/moiz-lakkadkutta/flyconn-mcp",
    version=__version__,
)


@server.tool(
    annotations=ToolAnnotations(
        title="List connectome datasets",
        read_only_hint=True,
        open_world_hint=False,
    )
)
def list_datasets() -> DatasetCatalogue:
    """List the connectome datasets flyconn knows, with licence, citation, download size per
    level, and which level (if any) is already cached on this machine."""
    return catalogue()


_QUERY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
DEFAULT_DATASET = "malecns@1.0"


@server.tool(annotations=_QUERY)
def find_neurons(
    cell_type: Annotated[
        str | None,
        Field(description="Case-insensitive glob on cell type, e.g. 'GNG23*' or 'MN9'."),
    ] = None,
    super_class: Annotated[
        str | None, Field(description="Exact super class, e.g. 'sensory', 'motor'.")
    ] = None,
    dataset: Annotated[str, Field(description="Dataset ref from list_datasets.")] = (
        DEFAULT_DATASET
    ),
    top_n: Annotated[int, Field(ge=1, le=200)] = 20,
) -> NeuronSearch:
    """Search neurons by cell type pattern and/or super class. Returns the match count,
    counts per super class, and the largest matching cell types with their predicted NT."""
    return queries.find_neurons(dataset, cell_type, super_class, top_n)


@server.tool(annotations=_QUERY)
def neuron_partners(
    cell_type: Annotated[str, Field(description="Exact cell type, e.g. 'MN9'.")],
    direction: Annotated[
        Direction, Field(description="upstream (inputs), downstream (outputs), or both.")
    ] = "both",
    min_weight: Annotated[
        int, Field(ge=1, description="Minimum synapses per neuron pair to count an edge.")
    ] = 5,
    dataset: Annotated[str, Field(description="Dataset ref from list_datasets.")] = (
        DEFAULT_DATASET
    ),
    top_n: Annotated[int, Field(ge=1, le=100)] = 10,
) -> Partners:
    """Top upstream and/or downstream partner cell types of a cell type, with synapse counts,
    share of input/output, and signed synapse counts from predicted neurotransmitters."""
    return queries.neuron_partners(dataset, cell_type, direction, min_weight, top_n)


@server.tool(annotations=_QUERY)
def find_paths(
    source_type: Annotated[str, Field(description="Exact source cell type, e.g. 'LB3c'.")],
    target_type: Annotated[str, Field(description="Exact target cell type, e.g. 'MN9'.")],
    max_hops: Annotated[int, Field(ge=1, le=paths.MAX_HOPS)] = 3,
    min_weight: Annotated[
        int, Field(ge=1, description="Base threshold; stability also checks 2x and 4x.")
    ] = 5,
    dataset: Annotated[str, Field(description="Dataset ref from list_datasets.")] = (
        DEFAULT_DATASET
    ),
    top_n: Annotated[int, Field(ge=1, le=50)] = 10,
    seed: Annotated[int, Field(description="Seed for NT-sign sampling.")] = 0,
) -> PathSearch:
    """Paths from one cell type to another, summarized by cell-type sequence: strength,
    net sign from predicted neurotransmitters, and how stable each path is across synapse
    thresholds and NT-sign samples."""
    return paths.find_paths(dataset, source_type, target_type, max_hops, min_weight, top_n, seed)


@server.tool(annotations=_QUERY)
def compare_across_datasets(
    cell_type: Annotated[
        str, Field(description="Exact cell type in dataset_a's names, e.g. 'MN9' in MaleCNS.")
    ],
    dataset_a: Annotated[str, Field(description="Dataset ref from list_datasets.")] = (
        DEFAULT_DATASET
    ),
    dataset_b: Annotated[str, Field(description="Dataset ref to compare against.")] = (
        "flywire@783"
    ),
    type_b: Annotated[
        str | None,
        Field(
            description="dataset_b's name for the type; omit to use the published "
            "cross-reference (e.g. MaleCNS MN9 -> FlyWire CB0701)."
        ),
    ] = None,
    direction: Annotated[
        compare.Direction, Field(description="Compare input partners or output partners.")
    ] = "downstream",
    min_weight: Annotated[int, Field(ge=1)] = 5,
    n_permutations: Annotated[int, Field(ge=10, le=compare.MAX_PERMUTATIONS)] = 1000,
    seed: int = 0,
    top_n: Annotated[int, Field(ge=1, le=50)] = 10,
) -> CrossComparison:
    """Compare one cell type's partner profile between two connectomes (e.g. male MaleCNS vs
    female FlyWire), against the left/right variability within each brain. Returns similarity,
    a permutation p-value, a graded verdict, and the partner types that differ most."""
    return compare.compare_across_datasets(
        cell_type, dataset_a, dataset_b, type_b, direction, min_weight, n_permutations, seed, top_n
    )


@server.tool(annotations=_QUERY)
def state_claim(
    kind: Annotated[
        reviewer.Kind,
        Field(
            description="path: source reaches target within max_hops. top_input: source is among "
            "target's top_k input types. top_output: target is among source's top_k output types."
        ),
    ],
    source: Annotated[str, Field(description="Exact cell type sending the signal, e.g. 'LC4'.")],
    target: Annotated[str, Field(description="Exact cell type receiving it, e.g. 'DNp01'.")],
    max_hops: Annotated[
        int, Field(ge=1, le=reviewer.MAX_HOPS, description="For path claims; 1 = directly.")
    ] = 3,
    top_k: Annotated[
        int, Field(ge=1, le=reviewer.MAX_RANK, description="For top_input / top_output.")
    ] = 1,
    effect: Annotated[
        reviewer.Effect | None,
        Field(description="Set only if the claim says the source excites or inhibits the target."),
    ] = None,
    dataset: Annotated[str, Field(description="Dataset ref from list_datasets.")] = (
        DEFAULT_DATASET
    ),
    min_weight: Annotated[
        int, Field(ge=reviewer.BASE_WEIGHT, description="Synapses for a connection to count.")
    ] = 5,
) -> ClaimCard:
    """Reviewer 2, step 1: state a claim about wiring. Returns whether it is true as stated and
    a claim card listing the attacks that could be run. Let the user pick the attack."""
    return reviewer.state_claim(
        reviewer.Claim(
            kind=kind,
            source=source,
            target=target,
            max_hops=max_hops,
            top_k=top_k,
            effect=effect,
            dataset=dataset,
            min_weight=min_weight,
        )
    )


@server.tool(annotations=_QUERY)
def attack_claim(
    claim_id: Annotated[str, Field(description="claim_id from state_claim.")],
    attack: Annotated[reviewer.Attack, Field(description="One of the card's attacks_left.")],
) -> ClaimCard:
    """Reviewer 2, step 2: run one attack on an open claim and get the updated claim card.
    Outcomes and verdict are computed by fixed rules; explain them, never change them."""
    return reviewer.attack_claim(claim_id, attack)


@server.tool(annotations=_QUERY)
def finish_claim(
    claim_id: Annotated[str, Field(description="claim_id from state_claim.")],
) -> ClaimCard:
    """Reviewer 2, step 3: the final claim card, when the user stops or no attacks are left. Runs
    the left/right check itself if it was skipped and one side is poorly mapped."""
    return reviewer.finish_claim(claim_id)


@server.tool(
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
)
def save_claim_card(
    claim_id: Annotated[str, Field(description="claim_id from state_claim.")],
) -> claim_page.SavedCard:
    """Reviewer 2, last step: save the claim card as a one-page HTML document the user can
    open, print and file. Writes one new file on this computer and returns its path."""
    return claim_page.save(reviewer.open_session(claim_id))


@server.prompt(title="Reviewer 2: I'll try to kill your claim")
def reviewer_2() -> str:
    """State a claim about fly-brain wiring and pick the attacks that might kill it."""
    return simple.PROMPT


def main() -> None:
    """Console entry point: serve over stdio, or rebuild a claim card with ``card ...``."""
    if sys.argv[1:2] == ["card"]:
        claim_page.rerun(sys.argv[2:])
    else:
        server.run()


if __name__ == "__main__":
    main()

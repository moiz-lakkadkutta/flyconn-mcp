# flyconn-mcp

An MCP server that lets Claude, Cursor or any MCP client query public *Drosophila* connectomes
and run in-silico experiments on them through [flyconn](https://github.com/moiz-lakkadkutta/flyconn).
It runs locally. Every answer carries flyconn's provenance and honesty labels.

> Status: pre-alpha. Read-only queries work; experiments-as-jobs is the next milestone
> (see `PLAN.md`, `PROGRESS.md`).

## Install (from source, for now)

```sh
git clone https://github.com/moiz-lakkadkutta/flyconn-mcp && cd flyconn-mcp
uv sync
claude mcp add flyconn -- uv --directory "$PWD" run flyconn-mcp
```

Once released on PyPI: `claude mcp add flyconn -- uvx flyconn-mcp`.

Data lives in flyconn's cache (`$FLYCONN_CACHE`, default `~/.cache/flyconn`). The server never
downloads data itself. Pull a dataset with `flyconn data pull malecns@1.0 --level weights`
(about 1.1 GB) and `flyconn data pull flywire@783 --level weights` (123 MB) for cross-dataset
comparisons; `list_datasets` reports sizes and what is cached.

## Tools

| Tool | Does |
|---|---|
| `list_datasets` | Registered datasets: licence, citation, download size per level, locally cached level |
| `find_neurons` | Neurons by cell-type glob (`GNG23*`, case-insensitive) and/or super class: counts per super class, top types with predicted NT |
| `neuron_partners` | Top upstream / downstream partner types of a cell type: synapses, share of input/output, signed synapses; `min_weight` threshold (default 5) |
| `find_paths` | Paths (≤4 hops) from one cell type to another, grouped by type sequence: strength (product of input fractions), net sign, and stability across synapse thresholds (1×, 2×, 4× `min_weight`) and 100 NT-sign samples. Refuses searches over 300,000 paths rather than ranking a cut-off list |
| `compare_across_datasets` | One cell type's input or output partner profile in two connectomes (default MaleCNS vs FlyWire 783, names matched through the published cross-reference, e.g. MN9 = CB0701), tested against left/right variability: similarity, permutation p-value, graded verdict, partner types that differ most |
| `state_claim`, `attack_claim`, `finish_claim`, `save_claim_card` | Reviewer 2 (below): state a claim about wiring, then pick attacks that might kill it; code decides every outcome |

Every query result includes `provenance`: dataset@version, the store's converter and build
date, flyconn and flyconn-mcp versions, every parameter, the threshold and the sign policy.

### Reviewer 2: "State a claim. I'll try to kill it."

In Claude Code, type `/mcp__flyconn__reviewer_2`. It starts in everyday words; say "I know this
field" for real cell names, thresholds and your own claims ("A reaches B within N steps", "A is
B's top input"). Pick a claim, then choose the attack: a stricter synapse
threshold, redrawn transmitter guesses, another fly, each side of the brain apart, or the crowd
(could any neuron type say this?). You get a claim card with each check held, weakened, broke,
not special, inconclusive or **not run**. Rules and limits: `docs/reviewer-2.md`.

Wait a few seconds after starting Claude Code: "Unknown command" means the server is still
connecting, so try again.

Ask for the card at the end and `save_claim_card` writes it as a one-page HTML file you can print
(in `~/flyconn-claims`, or `$FLYCONN_MCP_CARDS`). Each card carries the command that rebuilds it:

```sh
uv run flyconn-mcp card path LB3c MN9 --max-hops 2 --attacks all
```

Transmitter redraws depend on the data level: a `weights` download has only the top prediction's
confidence, a fuller one has a probability per transmitter. The card says which was used.
The card's typeface, Schibsted Grotesk, is bundled under the SIL Open Font License.

Needs malecns@1.0; the other-fly attack also needs flywire@783. The first attack on a dataset
loads its connections (about 1.6 GB peak RSS with both flies).

### Measured on MaleCNS v1.0 (2026-10-24, M4 Pro, 166,700 neurons, 25.6M edges)

`neuron_partners(cell_type="GNG232", top_n=5)` over stdio, excerpt:

```
query:    GNG232, 2 neurons, acetylcholine (predicted)
upstream: 2,295 synapses at min_weight=5, 39 partner types
  LB3c     13 neurons  481 syn  21.0%  signed +481  acetylcholine
  LB3d     19 neurons  452 syn  19.7%  signed +452  acetylcholine
  GNG452    4 neurons  209 syn   9.1%  signed -209  gaba
downstream: 2,073 synapses, 53 partner types
  GNG041    2 neurons  403 syn  19.4%  signed +403  (GNG232's sign: ACh)
```

`neuron_partners(cell_type="MN9", direction="upstream")`: 6,085 input synapses from 74
types; the top one is DNge062 (556 synapses, +). Each query took ≤0.1 s, and the server's peak
RSS was about 340 MB.

`find_paths(source_type="GNG232", target_type="MN9")` (≤3 hops, min_weight 5): 1,401 neuron
paths in 445 type paths, about 1.8 s and 780 MB peak RSS. The top type paths are
GNG232 › DNge080 › MN9 (+, sign stability 0.95) and GNG232 › GNG108 › MN9 (+, 0.96). The query
prunes in SQL to the ~160 neurons that can lie on such paths and runs flyconn's
`path_stability` on that subgraph. A golden test checks that it finds exactly the full matrix's
paths and strengths, where building the full matrix would peak at ~2.5 GB.

`compare_across_datasets(cell_type="MN9", direction="upstream")` (2026-12-22, vs FlyWire 783):
matched to CB0701; cross-dataset similarity 0.94 against left/right 0.89 (MaleCNS) and 0.99
(FlyWire); verdict "no evidence of difference beyond left/right variability". With one neuron
per side the permutation test is coarse (p = 0.50), and the tool says so in `caveats`.
Comparisons take 0.1–0.2 s at ~330 MB peak RSS; flyconn's own `compare_type`, which builds
both full matrices, peaks at ~2.5 GB. A golden test checks the two agree.

## Honesty

Wiring is measured; neurotransmitters, and so edge signs, are **predicted** (argmax policy,
flyconn ADR-0007). Simulation outputs, when they arrive, are model predictions and run with
rewire / sign-shuffle controls on by default.

## Development

`scripts/check.sh` runs ruff, format check, pyright (strict) and the offline tests. Tests use
flyconn's synthetic connectome and drive the tools through the SDK's in-process MCP client.

Licence: Apache-2.0.

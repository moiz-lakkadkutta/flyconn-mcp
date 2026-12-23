# Reviewer 2 playtest: sceptical connectomics researcher

2026-12-23, commit e24a83f. Simulated persona. Command line only. Numbers were recomputed with a
separate script (DuckDB on the cached Parquet files plus scipy), not with `reviewer.py`.

## 1. Wrong numbers

**"386 input synapses" is mislabelled** (LB3c-MN9 card, and any `each_side` caution).
`_each_side` sums only connections of 5+ synapses, but the card says "has 386 input synapses, the
left 5,699". Totals between listed neurons in `edges.parquet`:

| MN9 | on the card (5+ only) | all, between neurons | `input_synapses_total` |
|---|---|---|---|
| left | 5,699 | 6,012 | 6,358 |
| right | 386 | 556 | 633 |

The footer defines "connection" but not this count. The twofold warning is right either way.
Suggested: "has 386 input synapses in connections of 5 or more (556 in all)".

No other card number differed from the recomputation.

## 2. Verdicts that do not follow

**a. "You can cite this" when only one neuron connects in the other fly.** A path claim is true if
at least one source neuron has a route. This rule decides the opening and four checks (threshold,
other fly, each side, and what counts as reaching) and is not stated on the card.
`path LLPC1 DNa02 --max-hops 1 --attacks all` gives "Still standing. You can cite this as a wiring
result", every check "Held", with:

- 20+ synapses: 2 of 285 neurons (46 at 5+, 12 at 10+)
- FlyWire: 1 of 219 neurons, one connection of 5 synapses, exactly at the floor

Run twice, same card; counts confirmed from Parquet. LC10d to DNp63 (2 of 214 at 20+, 2 of 188 in
FlyWire), LC17 to CB3863 (2 of 353, 3 of 276) and LC4 to WED125 (2 of 126, 4 of 104) do the same.
These were found by searching for thin cases, so they show it can happen, not how often.

**b. An inconclusive check still gives permission to cite.** LB3c directly to GNG038, GNG042,
GNG132 and GNG215 all print "Still standing. You can cite this as a wiring result. Say which checks
were not run." Other fly is Inconclusive on all four, so there is no replication, and the advice
never mentions it. The command-line verdict does ("other_fly could not decide"). By the rules in
`_verdict`, one Held and the rest Inconclusive is enough (read in the code, not reproduced).

**c. "Not special" hides "Weakened".** LC4 to MN9 with all attacks: Each side is Weakened (right
MN9: 0 of 126), but the headline and advice name only the crowd.

## 3. Right MN9: one card is affected without saying so

`cards/LC4-MN9-9fa82c42.html` says "126 of 126 neurons connect" and never mentions that all of them
reach the left MN9 and none the right. Each side is marked Not run, but the imbalance is known when
the target loads. It also moves a number, because the crowd averages over both MN9 neurons:

| LC4 to MN9, share at least as strong | value |
|---|---|
| both (card) | 37.4% (129 of 345) |
| left only | 29.3% (101 of 345) |

Still "Not special". For LB3c, left only gives the same 8.8% (30 of 339), and that card does carry
the caution. Suggested: print the caution whenever a target's sides differ more than twofold.

## 4. Overclaims and suggested wording

- "You can cite this as a wiring result." Suggested: "In these data the wiring supports this. Cite
  it with the counts below and the checks that were not run or could not decide."
- "Held" for Other fly on LC4 to DNp01: true at 5+, but 89 of 104 neurons with 757 synapses against
  126 of 126 with 6,362. In FlyWire it is 25 of 104 at 10+ and 0 of 104 at 20+. Suggested: add
  "far fewer synapses there: 757 against 6,362". The same 5-synapse cut-off is used in two datasets
  with different detection; the card does not say so.
- "excites" and "net excitatory" appear in the claim, opening, other fly and each side without
  "predicted". Only the redraw row says predicted. Suggested: "net excitatory (predicted
  transmitter)". The sign convention (acetylcholine +, GABA, glutamate and histamine -, all others
  +) is not on the card either.
- "100% of 200 redraws" draws each neuron independently. With 126 LC4 neurons, errors cancel: even
  making every non-acetylcholine draw inhibitory I got 100% of 2,000. It cannot show a mistake
  shared by the whole type. Suggested: "assumes each neuron's prediction errs independently".

## 5. Cut-offs

Only the 5% limit is called a convention. Not on the card: the 20% line between Weakened and Not
special (so 8.8% and 37.4% are both shown against "The limit is 5%" with different outcomes), that
2x and 4x are a chosen test, and the one-neuron rule. The 95% is shown, but not as a convention.

## 6. Minor

- "It is not true even at 5+ synapses" reads wrongly when only the sign is false: LC4 is the top
  input of DNp01 (rank 1 of 227) and inhibits it. Suggested: "The predicted effect is the opposite."
- The card prints today's date, so a rebuild on another day will not be byte-identical (from the
  code). The command also omits the output folder; it writes to `~/flyconn-claims`.

## 7. What checked out

- The three cards in `cards/` are byte-identical to fresh runs. The printed commands for LB3c-MN9
  and LC4-DNp01 also reproduced them exactly (run with `--no-sync`, same day).
- LB3c to MN9, 2 hops: 11, 0, 0 of 23 at 5+, 10+, 20+; left 11, right 0. FlyWire LB3 to CB0701
  (its MN9): 19 of 131. Crowd 30 of 339 = 8.8%; 16% reach it.
- LC4 to MN9, 3 hops: 126 of 126 at all three thresholds. Crowd 37.4%, 79% reach it.
- LC4 to DNp01: 126 of 126 at all three; sides 71 and 55; FlyWire 89 of 104; crowd 0 of 345.
- The replacement claim is true: LB3c reaches MN9 within 3 hops at 10+ (18 of 23). It starts
  "Untested alternative, do not cite yet" and does not pass for approved. It could give the 18 of 23.
- Dataset versions match the stores (malecns 1.0, flywire 783).
- Not run rows are impossible to miss at 1280x800 and in the PDF (orange, empty box, large text).
  The PDF is one page. No console errors.
- Claims that should fail did: LC4 among the top 5 inputs of MN9 (no synapses), DNp01 directly
  inhibits LC4 (0 of 2).

## 8. Not tested

The MCP server and `save_claim_card` in a conversation; `top_output`; 4 hops; FlyWire as the
starting dataset; a shuffled-wiring null (the tool has none); rank numbers beyond the one above,
which I did not recompute; paper or greyscale print; phone width; the printed LC4-MN9 command in
its exact form (I ran the same claim and attacks with defaults).

Files: `/private/tmp/claude-502/s/094113037471/scratchpad/play/r2-researcher/` (`indep.py`,
`scan.py`, `v.py`, cards). Nothing was written to `~/flyconn-claims`.

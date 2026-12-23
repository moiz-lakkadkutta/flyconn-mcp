# Reviewer 2: design

2026-12-23, branch `feat/reviewer-2`. Rough version for the owner to play (Gate A).

**Hook:** "State a claim. I'll try to kill it."

## Two depths

- **Simple (default).** For someone with no science. Every message comes from code
  (`simple.py`, the card's `say` field) and the assistant sends it unchanged: no cell codes, no lab
  words, a reason to care before the first choice, one sentence of what was learned at the end.
  It covers path claims between cells that have an everyday name.
- **Expert ("I know this field").** Real cell names, thresholds, counts, and the player's own
  claims: "A reaches B within N steps", "A is among B's top K inputs", "B is among A's top K
  outputs", each with an optional "and excites / inhibits it".

In both, the player picks a claim, picks attacks, and gets a card. An attack keeps its number for
the whole game (1 stronger links, 2 other fly, 3 both sides, 4 crowd, 5 on or off).

A nearby claim that the wiring supports is always worded as untested, by code, in the simple game,
the expert game and on the card.

When one side of the target is far less completely mapped, `finish_claim` runs the left/right
check itself if the player skipped it. "Not run" therefore never comes with a result.

## Attacks and the rules that decide them

Code decides every outcome (`reviewer.py`); the assistant only explains it.

| Attack (name shown) | Question | Held | Weakened | Failed |
|---|---|---|---|---|
| `stricter_threshold` (Stronger links) | Does it rest on thin connections? | true at 2x and 4x the synapse threshold, neither thin | true at 2x, but false at 4x or thin | broke: false at 2x |
| `sign_guesses` (Transmitter guess) | Does it rest on one guess about transmitters? | claimed sign in >= 95 % of 200 draws | >= 50 % | broke: < 50 % |
| `other_fly` (Other fly) | Is it one animal's quirk? | true in the other connectome, not thin | true but thin | broke: false there |
| `each_side` (Both sides) | Is it true in both halves of the brain? | true for left and right targets, neither thin | one side only, or thin | broke: neither |
| `the_crowd` (Crowd) | Could almost any neuron type say this? | <= 5 % of peer types do as well | <= 20 % | not special: > 20 % |

**Thin evidence.** A path claim is true if at least one source neuron has a route. A true result is
*thin* when fewer than 1 in 10 source neurons carry it. Thin can weaken a claim and never counts
as held.

- 10 % is a round-number convention. It was fixed before measuring how often it fires, after the
  playtest had reported LLPC1 to DNa02 (1 of 219 neurons in FlyWire).
- How often it fires, for direct claims between randomly drawn connected types in MaleCNS (seed
  0, one target each): 37 % of 150 source types with 10 or more neurons at 5+ synapses, and none
  of 297 types with fewer than 10.
- It cannot fire for a type of 10 neurons or fewer, because one neuron is already 1 in 10. So
  every card also prints the smallest count found in any test, whatever its size.

**Counting the two sides.** The left and right counts are parts of one number, the source neurons
that connect at all, so they are never shown as two scores out of every neuron. In MaleCNS all 71
left LC4 neurons connect to the left DNp01, all 55 right ones to the right, and none cross. For
LB3c and LC4 to MN9, every neuron that connects reaches the left MN9 only. The 1 in 10 line for
this check still uses all source neurons on each side, which is stricter for cells that keep to
their own side; the rule was not changed with the wording.

**Pass marks.** Each check carries its own `pass_mark` in the tool output, shown with the result.

**Verdict.** The worst outcome decides: broke, then not special, then weakened, then
inconclusive. One inconclusive check makes the claim "Not settled". "Still standing" needs every
check that was run to have held, and its headline counts the checks nobody can run yet.

- Missing evidence is `inconclusive`, never a pass: no name match, no sided neurons, under 20
  peers, or a match that holds only for a broader type name in the other dataset.
- `the_crowd` compares mean strength per source neuron with every other type of the same super
  class. It does not make a claim false; it says the claim is true but unremarkable.
- Strength is the product of input fractions (synapses / all input synapses in the store),
  summed over routes and averaged over target neurons. It is computed exactly with sparse
  products, so nothing is truncated. Routes end at the first target neuron; a route may pass
  an intermediate neuron twice.

## What a second go teaches

Different attacks expose different weaknesses: thin connections, transmitter guesses, one
animal, one side, or a true statement that is true of nearly everything.

## What a professional keeps

A claim card: the claim, each check as held / weakened / broke / not special / inconclusive /
NOT RUN, the numbers, and provenance. `save_claim_card` writes it as a one-page HTML file that
carries the command to rebuild it.

## What could mislead

- "Still standing" is not "true". The card says so and always lists what was not run.
- Wiring is not function. Simulated attacks (silencing, rewired brains) wait for M2 and are
  shown as NOT RUN.
- Two flies are two animals of different sex with different reconstruction; a failure in the
  other fly can be biology or method. The FlyWire store has no connections under 5 synapses.
- A failure on one side can be patchy reconstruction. In MaleCNS the two MN9 neurons have very
  different numbers of traced inputs; `each_side` warns when the sides differ more than twofold.
- The cut-offs (95 %, 5 %, 20 %, and 1 in 10) are conventions. The first three were set after a first look at the
  strengths of about ten candidate claims.
- The three suggested claims were picked by hand, after seeing results, so that each behaves
  differently.

## Claim card: A/B test of three layouts (2026-12-23)

Nine simulated readers (Sonnet; three personas x three cards, each card read first once per
persona), six factual questions on the first card with a key fixed beforehand, then a ranking.
Simulated readers find misreadings; they do not show what real people prefer.

| | Correct answers | Ranked first | Ranked last |
|---|---|---|---|
| A, coloured gaps | 18 of 18 | 5 | 0 |
| B, the thread | 16 of 18 | 0 | 8 |
| C, what you can write | 18 of 18 | 4 | 1 |

- Newcomer: A three times. Fly researcher: A twice, C once. Lab head (grey print): C three times.
- B's two lost points: the starting claim was counted as a fifth check (one reader hedged, scored
  as a miss). One B reader opened all three images at once, so that first read was not clean.
- All nine said C's large replacement claim could be taken as approved, though it is untested.
- Unclear on every card: "stricter threshold", where the 5 % limit comes from, what "at least as
  strongly" measures, and claims that do not name their dataset.

## The built card: "A+"

The owner picked A with five changes from the test. Built in `claim_page.py`:

1. An instruction and a reason under the verdict, chosen by code from the computed status.
2. The dataset is named in the claim.
3. The suggested replacement starts with "Untested alternative, do not cite yet".
4. A methods note says what strength measures and that the 5 % limit is a convention.
5. Filled and empty dots show how many source neurons connect (a bar above 40 neurons).

The starting result sits above the checks, so it is not counted as one. Orange marks only checks
that were not run, which also carry an empty box and the words "Not run".

## Changes after the simulated playtest (2026-12-23)

Reports: `docs/playtests/`. The verdict no longer supports a claim with thin or undecided
evidence; impossible settings and unusable folders are refused before any work; synapse counts
say what they count; the game and the
card use the same plain check names, "steps", and one everyday comparison per attack.

Known and left alone: the two flies use the same 5-synapse line although they were traced
differently (the card says so); the card carries today's date, so a rebuild on another day is
not byte-identical. Ctrl-C in the first two seconds, while Python is still
loading its libraries, still prints a traceback; after that it is one line.

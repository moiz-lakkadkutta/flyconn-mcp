# Reviewer 2: outsider round 3 (2026-12-23)

Simulated player (Claude in character): retired bus mechanic, 67, no biology, curious, impatient,
short replies. This is not evidence that real people would understand or enjoy the game.

Setup: `claude -p --model sonnet`, one process, one session, 10 player messages, claim C played to
the end and saved. No tool was denied. No docs, source or earlier reports were read before the game
ended. The card's text was read afterwards; its layout was not viewed.

Card file created: `/Users/moizp/flyconn-claims/LC4-DNp01-2b9cb7c1.html`

"Seen once" means one observation. "Reproduced" means it happened again in the same session.

## First message alone

- What is this: clear. Scientists mapped a fruit fly's brain wiring, people make claims from it, we try to break one.
- Why anyone does it: clear enough. The claims "steer what gets studied next" and some fall apart.
- What next: pick A, B or C.
- Stay: yes, for one go. C sounds like swatting a fly.

## Words I did not understand

- "wired to", "two steps away", "within three steps": what is a step? (first message, seen once)
- "switch them on" (reproduced)
- "get through" (reproduced; I had to ask, and the answer was good)
- "contact points between cells" (reproduced)
- "similar kinds of cell", "at least this strongly": strong how? (reproduced: attack turn and summary)
- "forecast", for a cell switching others on or off (reproduced)
- "held" (reproduced; the rule behind it is only given if asked)
- "shuffled brains", "simulated brain" (seen once)

## Jargon in the simple version

No cell codes or science jargon in anything the game said. Codes appeared only in the saved file's
path and in the card, and the game warned that the card "uses the scientific names".

## Problems

1. **Both sides reads as a failure marked "held"** (reproduced: attack turn and summary).
   "71 of 126 danger-spotting cells get through to the left jump cells, and 55 of 126 to the right
   ones." Just before, it was 126 of 126. To me, 55 of 126 is less than half. 71 + 55 = 126, so I
   infer each spotting cell links to its own side only. The game never says so. The headlight
   comparison makes me expect "yes, both work", then gives numbers that look like half do.
2. **The pass mark is very low and hidden** (seen once). Asked why 89 of 104 counts, it said it
   holds if "at least 1 in 10 of those cells get through". The answer was honest. The player hears
   "126 of 126 danger-spotting cells" first and is not told the claim passes at 1 in 10.
3. **The game read its own source code to answer that question** (seen once). It ran `grep`,
   `git grep` and `sed` on `src/` in the middle of play. A player in Claude Code would see this. The
   rule is apparently not in what the game tool returns to say. Run from the repo folder; with no
   source to read, the answer may differ.
4. **"On the map it is true so far"** before any attack (seen once). It is hedged, and the next
   sentence asks how to break it, but I heard "true".
5. **"The last two can't be done here yet"** when only two things are listed (seen once). I looked
   for others.
6. Other fly has no everyday comparison; the other four do (reproduced in every menu).

## Checks asked for

- Attack numbers stayed fixed: yes (reproduced). Used ones dropped out, the rest kept their numbers.
- Bare number: "4" ran Crowd. A second "1" got "You already tried number 1, stronger links". Same meaning.
- Untested called true: no flat "true". See problem 4.
- What was not checked: clear. Switching cells off in a simulated brain, and shuffled brains.
  "Wiring, not a fly that was seen jumping" was plain.

## What I learned, in my words

The map has the fly's danger-spotting cells plugged straight into its jump cells. We tried five ways
to knock that down, a second fly included, and none did. It is still only a wiring diagram; nobody
watched a fly jump. I do not get the left and right numbers.

## Ending

It offered A or B, twice (after the summary and after saving). That is an invitation, but a weak
one: nothing says why the next one would go differently or might break. After five "It held" in a
row I felt no suspense.

## Where I would have left

At Both sides: "55 of 126" followed by no explanation, under "It held". I would think the thing was
passing everything.

## Compared with the outsider retest

Gone:

- "What is this" only partly clear; reads as a debate game.
- Fruit flies, brain wiring and the reason for doing it not said.
- "I picked these by hand" sounding rigged.
- Cell codes, "synapses", "MaleCNS", "net excitatory", "redraws", "top prediction's confidence" in chat.
- "Why does that matter" having to be asked.
- Shoe, road-to-London, kitchen and weather comparisons (replaced; see problems 1 and 6).
- Attack numbers changing, numbers meaning claims in one turn and attacks in another, nested numbers.
- Ending not saying what I learned.
- Being asked for "my own claim" without knowing cell names.
- "Fruit fly" missing from the card.

Partly gone:

- Left and right confusion: the "Not run" contradiction did not occur, but the numbers still confuse (problem 1).

Still there (card text):

- "Fewest neurons in any test: 55 of 126 source neurons (right DNp01 only)" is hard to parse.
- Title leads with "In MaleCNS v1.0".
- Dense technical text and a terminal command at the bottom.

Not tested this round:

- The "repair" chat line versus the card (no attack failed).
- How the card looks on a phone, including the orange "Not run" blocks.

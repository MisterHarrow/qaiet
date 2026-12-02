# Stopping stories from turning into themes (proposal, 2026-12-02)

**Status:** both steps are in place.
- **Step 1, the merge guard (N):** `cluster.merge_min_median: 0.55`, `merge_sample: 60`, `cluster.members_close`.
- **Step 2, the neighbour check (M):** `big_story_size: 30`, `neighbours: 3`, `neighbour_threshold: 0.70`, `neighbour_sample: 200`, `cluster.has_neighbours`. If the best story fails it, the next-best is tried.

Both use the member vectors in the 72-hour window. A story with too few vectors there is judged as before.

Replaying the real `cluster.run` over the 14 publishes since 24 November (on a copy of the database):

| | Merges | Huang story | AI-risk warnings | The 25 Nov sell-off | Stories of 5+ items | Items alone |
|---|---|---|---|---|---|---|
| Old rules | 56 | 647, merged with the market slide, the AI-risk warnings and OpenAI's limits | (in the 647) | (in the 647) | 218 | 4,853 |
| N | 24 | 520 | 320 | 24 items, all market headlines | 245 | 4,854 |
| N + M | 32 | 529 | 108 | 26 | 259 | 4,924 |

Under N + M, Amodei's "human control" remarks (33 items) and OpenAI's proposed limits (23) are stories of their own.

What M leaves loose:
- The 108-item AI-risk story is still a mix of "AI at work and in society" pieces.
- A 104-item Nvidia story mixes chip smuggling, Nvidia's cut to gamers' GPU supply and its executives.

M doesn't split the Huang story in the real replay, unlike the earlier simulation: its items share "Nvidia" and "Huang", and the name boost counts toward the neighbour check as it does toward the join.

## The case

On 1 December the second card on the front page read "AI stocks fell across Asia and the US as Nvidia's Jensen Huang returned, while outlets also reported safety and job concerns". The story behind it, `s-923ed972de`, held 449 items from 21 November to 2 December. They covered an AI share sell-off, warnings about AI risk from staff and executives at AI companies, worries about jobs, cyber attacks by AI agents, and the power of tech billionaires.

The 23 November headlines about Nvidia's 31% jump went to the reinstatement story (`s-f82cbea7e1`), because the sell-off story didn't exist until 24 November.

## How it happened

It wasn't a slow drift: two stories were merged.

| When | What happened |
|---|---|
| 25–26 Nov | `s-923ed972de` is a market sell-off story of 12, then 33 items |
| 27–30 Nov | `s-ed334c5512` (staff and executives on control, safety and jobs) grows from 125 to 253 items |
| 1 Dec publish | The two are merged. The market story keeps its ID because its first item is 30 minutes older (`cluster.py` `_merge`, "newer joins older"), so the AI-risk theme carries the market story's ID and headline |
| 2 Dec publish | Four more small stories (18, 11, 9 and 7 items) merge in |

Two rules let it through:

- **Merging compares only the two stories' averages.** The merge test is the centroids' similarity (0.76 or more) plus a shared link or any shared name. A big story's average is generic. 76 news items outside the story score 0.72 or more against this one's, for example "Why we really fear AI".
- **The name check fails for big stories.** `entities` counts every name any member ever had, so a large story shares a name with almost anything. The same weakness affects joining between 0.62 and 0.72 (`cluster.py`, the `gated` line).

How tightly each story holds together (median similarity between pairs of its items):

| Story | Median similarity |
|---|---|
| `s-923ed972de` | 0.47 |
| Reinstatement | 0.53 |
| Post-quantum | 0.64 |
| Anthropic delay | 0.72 |

## What was tried

The 21 real publish times since 24 November were replayed from the stored embeddings (`keep_days: 7`, so nothing earlier). Out of 203 stories with 5 or more items, the table counts how many change and how many split (largest piece under 80%), then how much of three known-good stories stays together.

| Rule | Changed / split | Reinstatement | Post-quantum | Anthropic delay | What happens to the theme |
|---|---|---|---|---|---|
| Today's rules | 0 / 0 | 100% | 100% | 100% | One theme story of 463 items |
| A: also check against the mean of the last 15 items, plus a guard on merging cores | 23 / 9 | 64% | 99% | 100% | Still 232 items |
| B: a floor of 0.55 to the first 10 items | 31 / 9 | 65% | 95% | 100% | Still 237 items: its first items already look like the theme |
| C: only the story's top 8 names count | 59 / 22 | 96% | 95% | 92% | Largest piece 157 items |
| E: stories of 30+ items need 0.72 | 38 / 15 | 92% | 98% | 95% | Still 270 items |
| **N: merge only if the median similarity between the two stories' members is 0.55 or more** | 26 / 11 | 82% | 100% | 100% | 147 items; Amodei's "human control" splits off (44) |
| **M: to join a story of 30+ items, an item must reach 0.70 with 3 of its members** | 32 / 13 | 92% | 98% | 95% | 241 items, but the market sell-off becomes its own story of 48 items |
| **K: M and N together** | 36 / 17 | 48% | 98% | 90% | Broken into coherent stories: jobs 60, OpenAI's limits 44, Amodei 31, market 16+ |
| H/I/J: a nearest-member check at every size | 127–140 / 73–81 | 50–81% | about 95% | about 92% | Far too many splits |

Under K the reinstatement story splits into real sub-stories, not noise:

- the reinstatement itself (301 items)
- Alice Huang and the hearing (149)
- the backlash to Trump's intervention (75)
- analysis (73)

The week and month views' own grouping (`period_merge_threshold`) may join some of them back.

## Proposal

1. **Merge guard (N), first.**
   - Add `cluster.merge_min_median: 0.55`.
   - Before merging two stories that each have 3 or more items, take the median similarity between their members (the last 60 of each), and merge only at 0.55 or more.
   - This blocks exactly the 1 December kind of merge, at the cost of 11 splits in 203 stories.
   - It needs member vectors when merging, which the `embeddings` table already holds.
2. **Neighbour check for big stories (M), second.**
   - Add `cluster.big_story_size: 30`, `neighbours: 3` and `neighbour_threshold: 0.70`.
   - An item joins a story of 30+ items only if it sits close to actual members, not just to the average.
   - Before shipping, build the front page from a replay and look at how the reinstatement story splits. At 0.68 it keeps 71% together.
3. **Not recommended:** the name-based fixes (C, E) don't break up the theme. The core floor (B) doesn't either, because the story's first items were already generic.

## Cost and rollout

- **Cost:** no model calls. Clustering is local (embeddings already stored).
- **Summaries:** split stories get new IDs, so their summaries are written fresh on the next publish. Only the top 12 per view are summarized, so that is within the normal daily spend.
- **Old data:** stories already merged stay merged; the change applies from the next publish.
- **Before merging:** replay with `scratchpad/replay_cluster.py` (not in the repo; it would become a test or a `qa` subcommand), then check the front page in `qa serve`.

## Follow-up: small stories (2026-12-02)

After the first publish with the guard, two copies of one event stayed apart on the energy desk ("the US House passed the permitting bill", 9 and 11 items). Their averages were 0.82 alike, but the median between their items was 0.526, under 0.55.

A replay from 24 November, with the latest database, tested two fixes:

- **Lowering the bar to 0.50 everywhere:**
  - It allowed 29 more merges.
  - About 12 of them rejoined real duplicates.
  - About 10 let theme stories of 130–185 items take in small stories, and the Huang sub-stories merged back into one story of 518 items.
- **A size-aware bar,** `merge_min_median_small: 0.50` when both stories are under `big_story_size` (30), and 0.55 otherwise:
  - It allowed 11 more merges, all between small stories.
  - About 6 were real duplicates: Gaia (twice), EU gas storage, the Dots rollout, the Huang-hearing pieces and a Wall Street session.
  - About 5 are loose small groupings: Indonesia's energy policy, EV batteries, governing AI agents, health statistics, EU AI policy.
  - It left the big stories unchanged: still 6 stories of 100 or more items, and the largest is still 234.

The size-aware bar is in place.

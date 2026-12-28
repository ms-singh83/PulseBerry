# PulseBerry design notes

**Answer: 66 patients.** 215 started metformin. All were adults with type 2 diabetes, and 66 had an HbA1c above 5.7% on a later day.

## Design

- **Cleaning.** Everything loads as text, so no bad value vanishes before a rule sees it. Each row is loaded, rejected or removed, with its line number and reason, and the totals must match. Only exact repeats are removed (1,249). Two different results on one day are both kept, because we cannot know which is right. A blank stop date means ongoing. A stop before its start (70) is blanked, keeping the start.
- **Units.** 25,546 labels contradict their values: total protein of 60 to 80 marked g/dL, and globulin of 2 to 4 marked g/L. The size of the value shows the true unit, so the label is corrected.
- **Impossible values.** 4,547 HbA1c results below 3% are rejected as unrealistic. This cannot affect the answer, which looks above 5.7%.
- **Privacy.** Names, addresses and all IDs become keyed made-up IDs. City, ZIP, coordinates, costs, race and ethnicity are left out, as no question needs them. 2,144 "lab values" were really ECG traces and images, so those are removed. The output is searched for every real identifier, and one match stops publication.
- **Date shifting.** One shift per patient, 1 to 365 days either way. Age is worked out first, since a leap year could move someone across 18.
- **Queries.** Researchers describe a group in checked JSON and get a count. Anything under 10, including zero, gets one identical refusal.

## Several queries that reveal one person

Counting same-day tests too gives a slightly bigger number. Each count is safe alone, but subtracting them exposes the few people in between, so we do not print the second one even here. The guard remembers every answered question and refuses a new group that sits inside, or around, an earlier one with 1 to 9 people between them. History is shared by all users, so two people cannot pool answers. **This is our extra feature.** The idea came from this data: our own check of the same-day rule turned out to be the attack.

## Limits

- Three or more overlapping counts can still be combined to isolate someone. The next step would be a linear audit of all answers, or a privacy budget with added noise. We left noise out because the question needs an exact number.
- A refusal gives a small hint, and useful questions can be blocked by earlier ones.
- If everyone in a group shares a trait, the count reveals it for all of them.
- The dataset file still has one row per made-up patient, with sex and the gaps between dates. Only the data owner should hold it. Researchers get the API.
- There is no login. The server only listens on the local machine.
- Unit fixes cover the tests in our reference table. In other tests, a wrong label with a plausible value passes.

**Left out:** logins, free-text questions through an AI model, and support for other file layouts. Each adds risk or setup without making the answer more correct.

## AI log

Claude Code was used to explore the data, write the code and tests, and draft these documents.

| What it got wrong | How it was caught | What changed |
|---|---|---|
| Patients with no usable birth date were stored as 90 years old, so they counted as adults | A test with 30 February as a birthday | Unknown ages stay unknown |
| A lookup of 10 insurers was built with 371,210 rows, and the run hung | Timing each step | Duplicates removed, run now takes 8 seconds |
| A converted column clashed with the raw `VALUE` column, as SQL ignores case | The first full run failed | Columns renamed |
| The first data check used a DuckDB feature that no longer exists | It crashed | Rewritten, then tested on DuckDB 1.2 to 2.0 |
| A test expected an answer the guard should refuse (30 people after 27) | The test failed | The guard was right, so the test was fixed |
| Some code did not run on Python 3.11, which we say we support | The linter | Rewritten, then tested on 3.11 to 3.13 |

**Changed:** race and ethnicity were kept at first and are now removed. The lowest accepted HbA1c went from 2% to 3%.

**Rejected:**

- Plain hashing of IDs. Anyone with a real ID could hash it and find the match.
- Converting units by label alone. It would have made nearly every globulin value ten times too small.
- Deleting every record dated after death. Most are death certificates.

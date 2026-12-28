# PulseBerry design notes

**Answer: 66 patients.** 215 started metformin. All were adults with type 2 diabetes, and 66 had an HbA1c above 5.7% on a later day.

## Design

- **Cleaning.** Everything loads as text, so no bad value vanishes before a rule sees it. Each row is loaded, rejected or removed, with its line number and reason, and the totals must match. Only exact repeats are removed (1,249). Two different results on one day are both kept, because we cannot know which is right. A blank stop date means ongoing. A stop before its start (70) is blanked, keeping the start.
- **Units.** 25,546 labels contradict their values: total protein of 60 to 80 marked g/dL, and globulin of 2 to 4 marked g/L. The size of the value shows the true unit, so the label is corrected.
- **Privacy.** Names, addresses and all IDs become keyed made-up IDs. City, ZIP, coordinates and costs are left out. 2,144 "lab values" were really ECG traces and images, so those are removed. The output is searched for every real identifier, and one match stops publication.
- **Date shifting.** One shift per patient, 1 to 365 days either way. Age is worked out first, since a leap year could move someone across 18.
- **Queries.** Researchers describe a group in checked JSON and get a count. Anything under 10, including zero, gets one identical refusal.

## Several queries that reveal one person

Counting same-day tests too gives a slightly bigger number. Each count is safe alone, but subtracting them exposes the few people in between, so we do not print the second one even here. The guard remembers every answered question and refuses a new group that sits inside, or around, an earlier one with 1 to 9 people between them. History is shared by all users, so two people cannot pool answers. **This is our extra feature.** The idea came from this data: our own check of the same-day rule turned out to be the attack.

## Limits

- Three or more overlapping counts can still be combined to isolate someone. The next step would be a linear audit of all answers, or a privacy budget with added noise. We left noise out because the question needs an exact number.
- A refusal gives a small hint, and useful questions can be blocked by earlier ones.
- If everyone in a group shares a trait, the count reveals it for all of them.
- The dataset file still has one row per made-up patient, with race, sex and the gaps between dates. Only the data owner should hold it. Researchers get the API.
- There is no login. The server only listens on the local machine.
- Unit fixes cover the tests in our reference table. In other tests, a wrong label with a plausible value passes.
- Some HbA1c values here are as low as 2.3%, which is unrealistic. They are kept, as they cannot affect this answer.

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

**Rejected:** converting globulin by its label, which would have made every value ten times too small.

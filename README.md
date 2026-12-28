# PulseBerry

Turns raw patient CSV files into one clean, private dataset that answers questions with counts, never records.

**Research question:** how many patients aged 18 or over when they started metformin, with type 2 diabetes, had at least one HbA1c above 5.7% after their first metformin date?

**Answer: 66 patients.** It is the same with date shifting on or off, and a second method that shares no code with the pipeline agrees.

## Run it

You need Python 3.11 or newer. Download and unzip the hackathon data first. It is not in this repository.

```bash
pip install -e ".[dev]"
```

```bash
pulseberry run --data path/to/coherent-clinical-data-csv
```

That takes about 8 seconds, prints the answer, and writes the dataset and report to `output/`. It works on any folder with the same four files.

| Command | What it does |
|---|---|
| `pulseberry serve` | Web page and API at http://127.0.0.1:8000 (API docs at `/docs`) |
| `pulseberry break-it --data FOLDER` | Feeds 19 bad inputs in and shows each response |
| `pulseberry verify --data FOLDER` | Recounts the answer from the raw files a second way |
| `pulseberry run --data FOLDER --no-date-shift --out OTHER` | Same run with real dates, to compare answers |
| `pulseberry ask QUESTION` | Counts patients for a question written as JSON |
| `pytest` | Runs the tests on invented patients, no download needed |

## Ask a question

Questions are JSON, never SQL. An optional `index` is a first event, and ages and timing are measured from it.

```bash
pulseberry ask '{"index": {"kind": "drug", "name": "metformin"}, "min_age": 18, "criteria": [{"kind": "lab", "code": "4548-4", "op": ">", "value": 5.7, "when": "after"}]}'
```

`kind` is `diagnosis`, `drug` or `lab`. `when` is `any`, `before`, `on_or_before`, `same_day`, `on_or_after` or `after`. Add `"exclude": true` for patients who do not have something. The API takes the same JSON at `POST /api/count`.

## How it fits together

| File | Job |
|---|---|
| `ingest.py` | Loads the files as plain text and checks the columns |
| `normalize.py` | Applies the cleaning rules |
| `rules.py` | Names and explains every rule |
| `reference/*.csv` | Standard units, conversions and brand names, editable without touching code |
| `privacy.py` | Made-up IDs, date shifting, and the search for leaks |
| `pipeline.py` | Runs the steps and publishes only if every check passes |
| `cohort.py` | The question language |
| `guard.py` | Gives a count or a refusal |
| `verify.py` | The second method |
| `breakit.py` | The bad inputs |

## The secret key

Made-up IDs and date shifts come from a secret key, created on first run at `~/.pulseberry/secret.key`. Keep it private: whoever has it and a real ID can find that patient. Set `PULSEBERRY_KEY` (32 characters or more) to use your own. The same key always gives the same IDs.

## More

- [One page: design, limits and AI log](docs/ONE_PAGE.pdf)
- [Longer design notes](docs/DESIGN_NOTES.md)
- [Demo script](docs/DEMO.md)

Data: [Coherent Data Set](https://registry.opendata.aws/synthea-coherent-data/), MITRE, CC BY 4.0. All patients are synthetic.

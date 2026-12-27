# Demo script (about 3 minutes)

Before recording: run the pipeline once, and use a large terminal font. `DATA` is your data folder.

**1. The answer (45 seconds)**

```bash
pulseberry run --data DATA
```

> One command loads almost 1.9 million rows. Every row is loaded, or listed with a reason, and the totals have to match. The answer is 66 patients.

```bash
pulseberry verify --data DATA
```

> This counts again from the raw files, sharing no code with the pipeline. Both methods agree.

**2. Bad inputs (45 seconds)**

```bash
pulseberry break-it --data DATA
```

> These go into a copy of the real data. Most target a patient who should not be counted, so one mistake would change the 66. An HbA1c of 30 mmol/mol is a healthy 4.9%, not 30%. A name typed into a result is hidden. The answer does not move.

**3. Singling someone out (60 seconds)**

```bash
pulseberry serve
```

Open http://127.0.0.1:8000 and press **Ask both questions**.

> Both groups have more than 10 people, so a simple limit would allow both. Subtract them and you have isolated a handful of patients. The guard remembers the first answer and refuses the second.

**4. What the data was hiding (30 seconds)**

Scroll to **What cleaning did**.

> Over 25,000 protein and globulin results had the wrong unit label. And 2,144 lab values were actually ECG recordings and images, which a search for names would never find.

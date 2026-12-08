# Q-MisinfoGuard

Q-MisinfoGuard studies early cascade growth forecasting on PHEME. A thread is one row in `pheme.db`; its cascade is the reply tree represented by that thread's interaction rows. The intended learning pipeline is `pheme.db` -> `build_cascades.py` -> PyTorch Geometric dataset -> GraphSAGE/GAT. NLP detection scores can be attached to graph nodes when available. Quantum optimization is optional and outside the current scope.

## Modules

| Proposal module | Responsibility | Repository status |
| --- | --- | --- |
| 5.1 Dataset and preprocessing | Load PHEME into SQLite; audit structure data | Implemented in `src/data/` |
| 5.2 NLP detection | Classify source and reply text | Planned; `src/detection/` is a placeholder |
| 5.3 Graph construction | Build one time-windowed graph per cascade | Implemented in `src/graph/build_cascades.py` |
| 5.4 Spread-risk prediction | Convert graphs to PyG and train GraphSAGE/GAT | Planned; `src/gnn/` is a placeholder |
| 5.5 Quantum intervention optimization | Optional intervention optimization | Out of scope |
| 5.6 Dashboard | Present predictions and cascade summaries | Planned; `src/dashboard/` is a placeholder |

## Data Flow

The SQLite database at `data/processed/pheme.db` is the canonical data source. `src/graph/build_cascades.py` reads it and writes one pickle per event plus `manifest.csv`. The default graph window is 60 minutes; `n_replies_after_window_to_horizon` and related counts are stored for later forecasting work, without defining a training target in the builder.

The PyG conversion and GraphSAGE/GAT training stages are not implemented yet. Do not treat the biased sample as an evaluation dataset or use it to report metrics.

## Setup

1. Use Python 3.9 or newer and install dependencies:

	```bash
	python -m pip install -r requirements.txt
	```

2. Download and extract the PHEME archive under `data/raw/`, then build the database as described in [docs/DATA_SETUP.md](docs/DATA_SETUP.md):

	```bash
	python src/data/load_pheme_db.py \
	  --pheme-root data/raw/all-rnr-annotated-threads \
	  --db-path data/processed/pheme.db
	```

3. Build windowed cascade graphs:

	```bash
	python src/graph/build_cascades.py \
	  --db-path data/processed/pheme.db \
	  --out-dir outputs/graphs \
	  --window-minutes 60 \
	  --horizon-hours 24
	```

	Use `--detection-json PATH` to attach optional `risk_score` and `label` values by string `post_id`. Use `--window-minutes none` only for full-cascade diagnostics.

4. Run the tests with `pytest`.

## Repository Layout

```text
q-misinfoguard/
├── data/
│   ├── raw/all-rnr-annotated-threads/   Local PHEME download; ignored by Git
│   ├── processed/pheme.db              Generated SQLite database; ignored by Git
│   └── samples/sample_threads.json      Tracked, biased test sample
├── docs/
│   ├── DATA_SETUP.md
│   ├── DATABASE.md
│   └── PLAN.md
├── notebooks/                          Exploration only
├── outputs/
│   ├── audit/                           Generated audit CSV; ignored by Git
│   ├── graphs/                          Generated per-event graph pickles; ignored
│   └── models/                          Generated checkpoints; ignored
├── src/
│   ├── data/                            SQLite loader, schema, structure audit
│   ├── detection/                       NLP module placeholder
│   ├── gnn/                             PyG and GNN module placeholder
│   ├── graph/                           SQLite graph builder and legacy utilities
│   ├── optimization/                    Optional optimization placeholder
│   └── dashboard/                       Dashboard placeholder
├── tests/
└── requirements.txt
```

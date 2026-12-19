# Research Horizon

## Offline Consolidation (`mode='dream'`)

AMI OS explores bounded offline consolidation (`mode='dream'`), scheduled at most **once per 24 hours** (`max 1x/24h`). During a dream cycle, the kernel reviews recent execution traces, prunes redundant contracts, and tightens skill preconditions without external network access.

## Local dLLM vs. SQL + Small-Model

A key open question is the trade-off between:
- **Local dLLM (e.g., DiffusionGemma):** Parallel token refinement on local hardware.
- **SQL + Small-Model:** Structured graph/vector retrieval in PostgreSQL 17 + `pgvector` paired with a compact local model only for novel contract synthesis.

Both approaches will be benchmarked against the same held-out replay suite and energy/latency budgets.

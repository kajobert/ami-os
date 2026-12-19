# AMI OS Whitepaper

## Architecture

**AMI OS** separates probabilistic synthesis from deterministic execution:

- **AMIkernel (`amikernel/`):** Orchestrates tick execution, contract matching, and `bwrap` sandboxing.
- **PostgreSQL 17 + `pgvector` (`sql/`):** Stores the skill graph, semantic embeddings, execution contracts, and `homeostasis_shadow` metrics.
- **Sandbox (`bwrap`):** Isolates every synthesized or replayed artifact with least-privilege filesystem and namespace boundaries.

## Falsifiable Evaluation

We compare AMI OS against two baselines on the reference task (*"Which backup is the latest complete one?"*, 1 dev + 12 held-out cases):

1. **B0:** Contract-keyed script cache without graph or embeddings.
2. **B1:** Pure LLM invocation per task.

AMI OS is evaluated in `--mode replay` after a simulated disk wipe and model disconnect, requiring **0 inference calls** across all 12 held-out cases.

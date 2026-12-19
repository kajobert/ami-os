# Vision — A.M.I. & AMI OS

**A.M.I.** (*Artificial Mindful Intelligence*) treats intelligence not as stateless token generation, but as a continuous, accountable process grounded in durable state.

## Core Principles

1. **Minimal Kernel (`amikernel/`):** Keep the trusted computing base small (`SLOC <= 3,690`), auditable, and deterministic.
2. **PostgreSQL as Mind Substrate:** Memory, skills, contracts, and homeostasis shadow metrics live in PostgreSQL 17 + `pgvector` with transactional integrity.
3. **Crystallization over Repetition:** Expensive LLM inference is used to discover and verify a skill; once crystallized, execution runs offline in a `bubblewrap` (`bwrap`) sandbox with zero inference calls.
4. **Verifiable Telemetry:** Every run emits a SHA-256 hash-chained event log (`events.jsonl`) inspectable in the static `viewer/`.

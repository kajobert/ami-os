# AMI OS — A.M.I. (*Artificial Mindful Intelligence*)

[![CI](https://github.com/kajobert/ami-os/actions/workflows/ci.yml/badge.svg)](https://github.com/kajobert/ami-os/actions/workflows/ci.yml)
[![SLOC <= 3,690](https://img.shields.io/badge/SLOC-%E2%89%A4%203%2C690-blue)](scripts/check_sloc.py)

> AMI OS / A.M.I. is an independent open-source research project and is unaffiliated with AMI Labs or Rutgers AIOS.

**AMI OS** is a minimal, PostgreSQL-backed operating substrate for **A.M.I.** (*Artificial Mindful Intelligence*), built around **AMIkernel** (`amikernel/`). It compiles recurring reasoning into deterministic, sandboxed skills stored in PostgreSQL 17 + `pgvector` so that learned capabilities survive disk wipes and model disconnection.

## Genesis Coordinates (No-SemVer)

AMI OS does not use SemVer. Every state and release is identified by its Genesis coordinates:

`(Genesis 2026-12-19, UTC timestamp, Day N, tick_seq, git_sha)`

## Falsifiable Offline Claim & Baselines

**Claim:** After solving a class of tasks once, **AMI OS** crystallizes the verified procedure into **AMIkernel** (`amikernel/`) and PostgreSQL. Following a full disk wipe (restoring only the database state) and complete model disconnect, AMI OS solves held-out variants with **0 inference calls**.

- **B0 (Contract-keyed script cache):** Caches scripts keyed by exact contract without graph structure or embeddings.
- **B1 (Pure LLM per task):** Invokes an LLM from scratch on every task instance.
- **Reference Task:** *"Which backup is the latest complete one?"* (`bench/latest_full_backup.py`), evaluated on **1 dev + 12 held-out cases** with **0 inference calls** after disk wipe and model disconnect.

## 1-Command VM Quickstart

Always run AMI OS inside an isolated VM (see [SECURITY.md](SECURITY.md)).

### Lima (macOS / Linux)

```bash
limactl start --name ami-os vm/lima-debian13.yaml
```

### Vagrant (VirtualBox / libvirt)

```bash
cd vm && vagrant up
```

### Inside a fresh Debian 13 VM

```bash
sudo bash scripts/bootstrap.sh
```

## Documentation

- [Vision](docs/VISION.md)
- [Whitepaper](docs/WHITEPAPER.md)
- [Experiment Log](docs/EXPERIMENT_LOG.md)
- [Research Horizon](docs/RESEARCH_HORIZON.md)
- [Security Policy](SECURITY.md)

## Licensing

Code is licensed under the [Apache License 2.0](LICENSE) (see [NOTICE](NOTICE)). Documentation is licensed under [CC BY 4.0](LICENSE-DOCS).

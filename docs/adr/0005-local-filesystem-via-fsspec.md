# ADR-0005: Local filesystem through `fsspec` instead of an S3 emulator

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** NFR-01, NFR-04

## Context
Raw landing files (C-MAPSS text files, gateway batches, API responses) need storage. MinIO, the usual free S3 emulator, stopped publishing community images and binaries in October 2025 and its repository was later archived.

## Decision
Land raw files on the **local filesystem** under `data/landing/` (git-ignored), always accessed through **`fsspec`** URLs, so an S3-compatible store can be swapped in by configuration.

## Alternatives considered
| Option | Why not |
|---|---|
| MinIO | No maintained community distribution. |
| SeaweedFS / Garage | Viable, but another container on an 8 GB machine for no functional gain now. Listed in [future work](../future.md). |

## Consequences
- No object-store semantics (e.g. atomic multi-object commits) are relied on; atomicity lives in the warehouse transaction.

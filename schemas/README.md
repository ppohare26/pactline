# Schemas

| Path | What | License |
|---|---|---|
| `odcs/odcs-json-schema-v3.2.0.json` | Official Open Data Contract Standard v3.2.0 JSON Schema, copied unmodified from [bitol-io/open-data-contract-standard](https://github.com/bitol-io/open-data-contract-standard/tree/main/schema) on 2026-12-06 | Apache License 2.0 (`odcs/LICENSE`) |
| `pactline/pactline-rule-v1.schema.json` | Pactline extension: the `implementation` object of `type: custom, engine: pactline` quality rules ([ADR-0008](../docs/adr/0008-pactline-rules-as-odcs-custom-quality.md)) | MIT (this project) |

The ODCS schema is vendored so validation is reproducible offline and pinned to one version. Upgrading it is a deliberate change with its own PR.

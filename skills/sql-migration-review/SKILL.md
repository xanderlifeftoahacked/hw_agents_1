---
name: sql-migration-review
description: >-
  Review PostgreSQL SQL schema migrations (DDL files, ALTER TABLE, index creation,
  lock contention, and rollback scripts). Use only when reviewing SQL database migrations.
version: 1.0.0
---

1. Read every `.sql` migration file in the target folder.
2. Check for blocking `ALTER TABLE` statements, missing `CONCURRENTLY` on index creation, and unsafe default backfills.
3. Verify each up migration has a matching down migration script.
4. Report risks grouped by table name with concrete SQL rewrites.

---
name: elf-binary-audit
description: >-
  Audit Linux ELF binary hardening flags (PIE, RELRO, NX stack, stack canary)
  from build outputs and linker flags, and produce a concise hardening checklist.
version: 1.0.0
---

1. Inspect the build configuration and compiler/linker flags in the workspace.
2. Check whether `-fPIE -pie`, `-fstack-protector-strong`, `-D_FORTIFY_SOURCE=2`, and `-Wl,-z,relro,-z,now` are enabled.
3. List each hardening control as enabled or missing with the exact flag to add.

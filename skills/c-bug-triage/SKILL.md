---
name: c-bug-triage
description: >-
  Diagnose and fix C systems programming bugs (ring buffers, pointers, bounds checks)
  by reading headers, implementation, and tests, compiling with gcc via Bash, and verifying
  all tests pass without modifying test files.
version: 1.0.0
---

1. Call `list_files` and read the C header (`.h`), implementation (`.c`), and test file (`test_*.c`).
2. Compile and run the existing C tests via `Bash` with `cwd: "."` to observe the exact failure before editing.
3. Identify the root cause in the implementation file only. Never edit or weaken `test_*.c`.
4. Fix the implementation file with `edit_file` or `write_file`, ensuring strict C11 compliance with `-Wall -Wextra -Werror` and proper bounds/wrap-around handling.
5. Recompile with `gcc -Wall -Wextra -Werror -std=c11 ringbuf.c test_ringbuf.c -o test_ringbuf` and execute `./test_ringbuf` via `Bash`.
6. Confirm exit code 0 before reporting the final summary.

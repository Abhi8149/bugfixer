# Professor Demo Guide — Library Management (Medium Level)

This folder is a self-contained demonstration for showing the
complete BugFixer workflow live. It is deliberately medium-sized:
large enough to have real interactions (catalog, members, loans,
fines, search), small enough to explain in a few minutes.

## Files

| File | What it is |
|---|---|
| `library_management.py` | The target code (3 classes, ~200 lines) with **4 intentional bugs** |
| `behavior_spec.md` | The expected behaviour with worked examples **plus 6 ready manual test cases** (these run exactly as written and are the must-pass suite) |
| `library_management_buggy_copy.txt` | Restore copy. Keep this safe — a successful run fixes `library_management.py` itself |
| `DEMO_GUIDE.md` | This file (not read by BugFixer) |

## The code in simple words

- `Book` — one catalog title with total/available copies.
- `Member` — one member; the class rule is **at most 3 books at a time**.
- `Library` — holds books, members and active loans. Main methods:
  `add_book`, `register_member`, `borrow_book` (limit + availability
  + duplicate checks), `calculate_fine` (2 per late day, capped),
  `return_book` (removes the loan, restores a copy, returns fine),
  and `search_books` (case-insensitive, A-to-Z).

## The 4 intentional bugs (your private answer key)

| # | Method | Bug | What a correct test sees |
|---|---|---|---|
| 1 | `borrow_book` | Limit check uses `>` instead of `>=`, so a member with 3 books can borrow a 4th | Borrowing the 4th book does **not** raise |
| 2 | `return_book` | Never puts the copy back (`available_copies` is not increased) | After return, available stays **1 instead of 2** |
| 3 | `calculate_fine` | The 100 cap is missing | 60 days late gives **120 instead of 100** |
| 4 | `search_books` | Matching is case-sensitive **and** sorting is Z-to-A (`reverse=True`) | Searching `"PYTHON"` returns **[] / wrong order** instead of `["Advanced Python", "Python Basics"]` |

Everything else in the file is correct, so the 2 control tests
(normal borrow, unknown ISBN) pass even before repair. Expected
live pattern: **manual suite 4 failed / 2 passed before repair,
6 passed / 0 failed after repair** (AI extra tests may add more
tests around this; the manual 6 are the ones that must flip).

## Test examples already included

`behavior_spec.md` contains 6 executable manual tests:
`test_borrow_limit_is_three`, `test_return_restores_available_copy`,
`test_fine_is_capped_at_100`,
`test_search_is_case_insensitive_and_sorted` (these 4 expose the
bugs), plus `test_control_normal_borrow` and
`test_control_unknown_isbn_rejected` (controls that pass throughout).
The spec also gives numeric behaviour examples (fine 5 days → 10,
60 days → capped 100, search `"PYTHON"` example) that Model 1 uses
for its extra tests.

## How to run the demo

```powershell
# 1. Keep the restore copy safe (do this once, before the live run)
Copy-Item professor_demo\library_management.py professor_demo\library_management_buggy_copy.txt

# 2. Run (CLI)
python main.py professor_demo\library_management.py

# Web alternative: paste library_management.py as code and the
# contents of behavior_spec.md into the Expected behaviour box.
```

**What the professor should see:**
Step 2 Mode A (specification found) → Step 3 manual tests used as
primary (6 cases) → Step 4 manual failures (limit, return, fine,
search) → Step 5 Model 2 root cause naming those methods →
Step 6 same manual tests all pass in the temp environment →
fix propagated into `library_management.py` → report with
`repair_trigger: manual_tests`.

## Restore the buggy demo afterwards

```powershell
Copy-Item professor_demo\library_management_buggy_copy.txt professor_demo\library_management.py
```

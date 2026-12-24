# TSVZ 5.26: its row

As it stood in docs/progress.md at the release (2026-12-24), word for word.

### TSVZ 5.26 (after 5.25)
- **A row that is changed in place and then set again is not saved, without a word:** `row = t['k']; row[1] = 'x'; t['k'] = row` on a `TSVZed` writes nothing, for `.tsv` and `.tsvz` alike: the set compares the row with the list that memory holds, which is the same list, already changed. Memory has the change, the file and every other program do not, and it is gone at the next open. README says to set a row to change it, and this is how many programs would. In every version so far, 3.39 too (by reading, 2026-12-24). State: built and reviewed (2026-12-24), now on feat/526-row (1fb161c, version 5.26) without the message on the rewrite options: a set of the very list that memory holds is always written, and memory goes on holding that list; its price is a line for each such row that was not changed. Reviewed again; the whole suites on three Pythons and the Mac are through; it waits for its push OK. Where: `__setitem__` and `_specSetRow` (`held == row`). From: the design for the row below, 2026-12-24, not asked.


# TSVZ 5.31 (it was planned as 5.30): the findings as they were noted

What two readings of 5.27 and 5.28 found and 5.29 has no room for (2026-12-24 and 2026-12-25). They were found by reading: each is run first; what holds is mended or becomes an entry of docs/limitations.md, what does not is dropped here with a line that says why. The row is in docs/progress.md, "TSVZ 5.30".

### A .tsvz store whose writes keep failing repeats rows
- Kind: deferred
- What the operator sees: during an I/O error on sync, a `TSVZed` of a `.tsvz` store appends its queued rows again and again (315 copies of
  each of 1,000 rows in a test with a 2 s error), and other programs' later writes are undone.
- Why: its commit has no wait between tries, as the `.tsv` one has. Found on 5.27.
- Revisit when: 5.30.

### popitem on a one-column .tsv file in another encoding can remove several keys
- Kind: deferred
- What the operator sees: in a GBK file of one column read as UTF-8, `tsvz popitem` answers one key and removes every key that reads alike.
- Why: keys whose bytes become U+FFFD look the same to it. Found on 5.27.
- Revisit when: 5.30.

### A scrub of a .tsvz store replaces bytes that are not UTF-8
- Kind: deferred
- What the operator sees: `tsvz scrub` writes U+FFFD in place of such bytes, can drop rows whose keys then read alike, and keeps no copy of the
  file; a failed checksum is wiped the same way.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A first part compressed by hand is not read beside numbered parts
- Kind: deferred
- What the operator sees: after `gzip m.tsvz` beside `m.tsvz.1`, reads show the rows of the later parts alone, with exit 0 and a warning
  that names a file that is gone.
- Why: not in 5.29's list; tsvz-rs needs the same mend and a conformance case. Found on 5.27.
- Revisit when: 5.30.

### The first write to a compressed .tsvz file without a last newline is lost
- Kind: deferred
- What the operator sees: `tsvz set g.tsvz.gz jobs 7` on a file made by hand, whose text does not end in a newline, exits 0; the new line is
  joined to the last one, which then reads wrong.
- Why: not in 5.29's list; the same line of code as the `.tsv.gz` case above. Found on 5.27.
- Revisit when: 5.30.

### A key that begins with # in a .tsv file is stored as a comment
- Kind: deferred
- What the operator sees: `tsvz set x.tsv '#general' 5` exits 0, `get` exits 3, and the next scrub drops the line; a `setdefault` adds one
  such line each time.
- Why: the format has no escape for it, and nothing warns outside bulk input. Found on 5.27.
- Revisit when: 5.30.

### A file that cannot be made gives no reason
- Kind: deferred
- What the operator sees: "Failed to create", or "Something catastrophic happened!" from a `clear`, with the system's error lost (a `.tsvz`
  store has it in the chained traceback only).
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A byte order mark before a .tsvz marker line fails a strict append
- Kind: deferred
- What the operator sees: an append with the store's header to a `.tsvz` file whose first marker line has a byte order mark in front raises
  "Header mismatch".
- Why: 5.29 mends the header that begins with `#` or holds `<`, not this. Found on 5.27.
- Revisit when: 5.30.

### A header cell that holds the delimiter never matches in a .tsv-family file
- Kind: deferred
- What the operator sees: with a header such as `['name, first', 'age']` on a `.csv`, a later read, append or `TSVZedLite` raises, and each
  `scrub` with `verifyHeader=False` adds the header once more.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A scrub can change a .tsvz store's column count
- Kind: deferred
- What the operator sees: after a scrub, a strict `TSVZedLite` can refuse rows that it took before, with an error printed and the row not stored.
- Why: not in 5.29's list; keeping one count for the store would change what short rows read as. Found on 5.27.
- Revisit when: 5.30.

### lastLineOnly gives rows that a whole read does not have
- Kind: deferred
- What the operator sees: `lastLineOnly=True` can answer the header of an empty file or a deleted row, answers nothing for a one-column file,
  and is slow on a very long last line.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A library program's warnings go to stdout when stderr takes nothing
- Kind: deferred
- What the operator sees: with standard error closed or full, TSVZ's warnings appear in the program's standard output.
- Why: not in 5.29's list; TSVZ already prints some messages there. Found on 5.27.
- Revisit when: 5.30.

### encoding='utf-16' is accepted and every value comes back damaged
- Kind: deferred
- What the operator sees: a store opened with `utf-16` (or another encoding whose newline is not one byte) reads back garbled values, with a warning.
- Why: not in 5.29's list; nothing refuses such an encoding. Found on 5.27.
- Revisit when: 5.30.

### A blank key is written and never shown
- Kind: deferred
- What the operator sees: `tsvz set s.tsvz ' ' x` exits 0 and no read shows the row.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### getResourceUsage shows 1,024 times too much memory on a Mac
- Kind: deferred
- What the operator sees: the "max resident set size" of `get_resource_usage()` and `getResourceUsage()` is wrong on macOS.
- Why: `ru_maxrss` is in bytes there. Found on 5.27 (traced, not run).
- Revisit when: 5.30.

### format_bytes fails above exbibytes and reads a thousands separator wrong
- Kind: deferred
- What the operator sees: `format_bytes(2**60)` raises `KeyError`, and `format_bytes('1,500 KB')` gives 1.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### Reads can give old values while gzip compresses an older part in place
- Kind: deferred
- What the operator sees: while `gzip` runs on an older part of a `.tsvz` store, reads can show that part's earlier values, with warnings.
- Why: no order of the two files suits both `gzip` and `gunzip`; the answer is a README line (compress to another name, then `mv`). Found on 5.27.
- Revisit when: 5.30.

### A .tsvz TSVZed whose writes fail stops following other programs
- Kind: deferred
- What the operator sees: after "Permission denied ... will retry" (a store it may only read, opened with `defaults=`), it shows old values from then on.
- Why: not in 5.29's list. Found on 5.27 (run as an unprivileged user).
- Revisit when: 5.30.

### A write whose sync fails exits 0
- Kind: deferred
- What the operator sees: with an I/O error at `fsync`, `tsvz set` exits 0, also where the store asks for `disk` acknowledgement, and `-q` hides
  the message.
- Why: not in 5.29's list. Found on 5.27 (the error injected).
- Revisit when: 5.30.

### A suspended tsvz serve holds every command on its store without a word
- Kind: deferred
- What the operator sees: while the server is stopped (Ctrl-Z), every command on the store, `stop` too, hangs with no message.
- Why: not in 5.29's list; the client would have to say after a moment that the server has not answered and that `--x-direct` uses the files.
- Revisit when: 5.30.

### A server's socket can go at the user's last logout
- Kind: deferred
- What the operator sees: after that user's last session ends, commands warn, `tsvz stop` fails, and a new `serve` says "already served".
- Why: the socket is made under `$XDG_RUNTIME_DIR`, which a logout removes (pam_systemd); not in 5.29's list, and tsvz-rs needs the same. Found
  on 5.27 (the folder removed by hand).
- Revisit when: 5.30.

### clear() on a full disk leaves memory empty while a row is queued
- Kind: deferred
- What the operator sees: `clear()` of a `.tsvz` `TSVZed` says "not clearing" and fails, memory shows no rows, and all come back once there is room.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A TSVZClient's set of a row of empty cells deletes the row in a .tsv file with defaults
- Kind: deferred
- What the operator sees: the row is gone, without a word, where a `TSVZed` and a `TSVZedLite` fill it with the defaults.
- Why: the client would have to ask for the defaults first. Found on 5.27.
- Revisit when: 5.30.

### A TSVZClient raises ValueError for the empty key
- Kind: deferred
- What the operator sees: `'' in client`, `get('')`, `pop('', d)` and `del client['']` raise where a `TSVZed` answers that the key is absent.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A value that begins with - can be taken for an option on the command line
- Kind: deferred
- What the operator sees: `tsvz set v.tsv k -v` deletes `k` and exits 0; `-h` as a value prints the help and stores nothing.
- Why: the README shows a negative number only; it is to say that a value which is also an option needs `--` before it. Found on 5.27.
- Revisit when: 5.30.

### Looping over a store beside another writer can raise
- Kind: deferred
- What the operator sees: `for k in t: t[k]` raises "mutated during iteration", and `dict(t)` can raise `KeyError`, while another program adds
  or removes keys; `list(t.items())` does not.
- Why: the README does not say that "thread-safe" leaves out iteration. Found on 5.27.
- Revisit when: 5.30.

### A strict .tsvz store refuses a row wider than its count, which the README says it keeps
- Kind: deferred
- What the operator sees: a strict `.tsvz` store refuses a wider row, also one it holds, with a message; "Upgrading to 5.5" says it keeps it.
- Why: the refusal is the design; the README's line is to be limited to `.tsv`. Found on 5.27.
- Revisit when: 5.30.

### After clear(), a strict .tsvz store without a header keeps the old column count
- Kind: deferred
- What the operator sees: rows of another width are refused after a `clear()`.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### tsvz delete of #_defaults_# can make a one-column .tsv file grow a row
- Kind: deferred
- What the operator sees: `tsvz delete F '#_defaults_#'` on a one-column file writes a bare `#_defaults_#` line, which reads as a row.
- Why: 5.29 mends it for `setDefaults()` alone: at one column the store classes' `del t['#_defaults_#']` writes that row too (run, 2026-12-25). Found on 5.27.
- Revisit when: 5.30.

### Output onto a full disk exits 120
- Kind: deferred
- What the operator sees: `tsvz read` and `len` onto a full disk exit 120, not 1, and `tsvz -V` prints a traceback.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### A value that holds </sep/> warns of a change that a .tsvz store does not make
- Kind: deferred
- What the operator sees: `tsvz set s.tsvz k '</sep/>'` warns that the value will be read back changed, also with `-q`, though it is not.
- Why: not in 5.29's list. Found on 5.27.
- Revisit when: 5.30.

### serve --x-defaults does nothing on a .tsv store or on a .tsvz that exists
- Kind: deferred
- What the operator sees: the defaults given to `serve` are not used, without a word.
- Why: the README and `--help` do not say so. Found on 5.27.
- Revisit when: 5.30.

### copy() and then switchFile() breaks the original TSVZedLite
- Kind: deferred
- What the operator sees: after following `copy()`'s own message, the first store no longer reads right.
- Why: not in 5.29's list; no cas tool uses it. Found on 5.27.
- Revisit when: 5.30.

### get_file_obj('w') hands out a file that takes bytes, not text
- Kind: deferred
- What the operator sees: `write('text')` on it raises, after the file has been emptied.
- Why: not in 5.29's list; 3.39 gave a text file. Found on 5.27.
- Revisit when: 5.30.

### A TSVZedLite's docstring offers a TSVZed as indexes=
- Kind: deferred
- What the operator sees: a set then raises `TypeError`, after its row is in the file.
- Why: the text is to be mended. Found on 5.27.
- Revisit when: 5.30.

### A forked child and its parent share one file position in an inherited TSVZedLite
- Kind: deferred
- What the operator sees: lookups from a `fork()` pool can raise `KeyError` for keys that are there, or give a row that goes on with bytes from
  elsewhere in the file.
- Why: the class says "single process access only", and nothing opens the file again in the child. Found on 5.28 (read; the interleaving not run).
- Revisit when: 5.30.

### After a clear of a multi-part store a TSVZed can miss a row another program added
- Kind: deferred
- What the operator sees: the row does not show until the next change to the store.
- Why: the clear notes the file's state after its own writes, also where another program's row came since its read. Found on 5.28 (read).
- Revisit when: 5.30.

### A .tsv store that always has a row queued reads its whole file at each change
- Kind: deferred
- What the operator sees: two programs that set rows without pause in one large file each parse all of it at every tick; rows reach the file
  once per read, not every 10 ms.
- Why: not in 5.29's list. Found on 5.28.
- Revisit when: 5.30.

### A Ctrl-C during a TSVZed's load leaves a store running that nobody holds
- Kind: deferred
- What the operator sees: the constructor raises, and its store goes on in the background.
- Why: not in 5.29's list. Found on 5.28.
- Revisit when: 5.30.

### A mount that refuses the lock call fails every write
- Kind: deferred
- What the operator sees: on a file system whose lock call answers anything but "not supported", no append, scrub or clear gets through.
- Why: `lockf` is tried only after `EINVAL`; which error a mount such as Lustre gives has not been checked. Found on 5.28 (read).
- Revisit when: 5.30.

### Between hosts on NFS another host's row shows after seconds
- Kind: deferred
- What the operator sees: a follower shows another host's row some seconds late, not after 0.1 s.
- Why: the look is a `stat` by name, which NFS caches. Found on 5.28 (read; not run on NFS).
- Revisit when: 5.30.
- A `scrub` of a loose file with keys that are not UTF-8 can change what a reader sees that is given a header of its own: a line that it keeps becomes the first keyed one behind line 1, which sets that reader's column count (12 of 5,000 random files; found beside tsvz-rs, which keeps the line that protects it, 2026-12-25).
- A `TSVZedLite` whose `close()` fails at the end of the program (a full disk quota) gives up the stores that are still to be closed (run on 5.28 and 5.29, 2026-12-25).
- A `TSVZClient`'s new defaults that are shorter than the old ones leave the old ones' tail (read, 2026-12-25).
- For the specification, proposed by the build of 5.29 and agreed by its review (2026-12-25), not written yet; both tools do so already (TSVZ 5.29, tsvz-rs 0.2.13 the first): §21.2.4, a client uses no pointer file that no process holds locked, or that has more than one name; §21.2.3, a handler stops when its pointer file is no longer at its path (tsvz-rs: 0.2.14). With 5.30, whose change of §20.6 (`tsvz verify`) needs the same steps.

## The rows of docs/progress.md as they stood before the plan of 5.31 (moved here word for word, 2026-12-26)

- **The known limitations that end with a small change** (all 72 entries were read anew on 2026-12-24 by three readers; most are true and stay). State: not started; begun when 5.28 is settled, whose code the changes stand on; written, not run (the main session's kept notes). (1) An append to a compressed `.tsv.gz` whose last line has no end (made by another program) joins two rows, and the new one is lost without a word. (2) Rows that a shell's `>>` appends while a `TSVZed` rewrites its file are cut off: kept, as 5.28 does for a `scrub`. (3) A signal handler that uses the `TSVZClient` that it interrupted waits for ever beside `tsvz serve`: its request gets a connection of its own. (4) Lines that `setDefaults()` leaves behind go at a rewrite, where they pile up today (the user picked "Known limitation (Recommended)" on 2026-11-05, before 5.25 began to write such lines at every change). (5) On a Mac the lock layout of Linux, if a try there says that it works. (6) Smaller ones, six entries that say what is no longer true, and 16 that can be told as 6. From: chief's order of 2026-12-24.
- **What fresh readers found in 5.28's code.** Four readers took the whole of it on 2026-12-24 and 2026-12-25; a limit cut each short, each wrote its report from what it had read, and two more read what was left. Nothing was run: each finding is run first, then mended. Four that stand in 5.28's own code go into 5.28. State: each finding is being run against 5.29 and the version planned from what holds (begun 2026-12-26); the smaller ones are in docs/progress/tsvz-530-findings.md. From: the user, 2026-12-25, typed to chief: "for the reviews and unfinished works, I think we should still finish them."
  - (The faults that lose or redirect rows went to 5.29, above.)
  - A backup beside a store, `cp jobs.tsvz jobs.tsvz.1`, takes every later write: one warning a program, and a line in README on how to back a store up (C1324; tsvz-rs the same).
  - A compressed `.tsv` file with bytes in its middle that do not decode is read up to them only, and a `scrub` then drops the rest, with no copy (5.27 too; tsvz-rs reads on and keeps a `.damaged-` copy): read on behind them, so that one block is all that can be lost, and keep a copy; both tools the same. It follows QT49.
  - Then: a forked child and its parent share one file offset in a `TSVZedLite` they both hold; a signal handler's `sys.exit()` while the program ends already gives up every store at the first signal; a writer thread that cannot start leaves a program that hangs later; `lastLineOnly` is slow with the square of a long last line; a NUL in a snapshot part's header line; a compressed `.bz2` that lost its last byte can hide the next append.
  - Loss or a wrong answer: a reader or a store that follows a `.tsv` can take a line that is still being appended as it stands, so that a live key is missing or cut for one look; a `.tsv` store that always has a row queued reads its whole file at every change of another program; a delimiter that is not ASCII is never read back; `lastLineOnly=True` can give the header or a deleted row; a numbered name such as `app.csv.1` is read with a tab, where tsvz-rs takes the comma.
  - Where the file system refuses: on a mount that takes no locks (Lustre without `flock`, NFS without a lock daemon) every write fails, where 3.39 wrote; a server's syncs do not pass over the errors that a store's own do.
  - `tsvz serve`: the idle limit counts the load; without a stderr a failed request gets no answer; `tsvz stop` ends with exit code 1 on a store that the server may only read.
  - Smaller: a Ctrl-C caught during an open leaves a thread behind; `get_file_obj('w')` gives a binary file, where 3.39 gave a text one; between hosts on NFS another host's row shows after seconds, not 0.1 s (a README line); a signal handler's one-shot append to the file whose append it interrupted waits for ever.
  - From other readers, run on 5.29's branch on 2026-12-25: a store that follows its file on a Python without zstd stops following, with one log line, once another program has compressed an older part to `.zst`, and a `clear()` then empties its memory while the file keeps its rows (a known limitation to propose, with a sentence in README); an error at the close of the old file during a `reload()` leaves the old index on the new file, so that keys raise KeyError.
  - From 5.28's gate (2026-12-25; 5.27 the same): a SIGTERM handler that closes a `TSVZedLite` and ends the program during a set can end it with exit code 1 (`ValueError: seek of closed file`), with no row lost. And one measurement on a quiet host: whether a set and a get through a server take longer than in 5.27.
  - What could go, each a question for the user once a second reader has looked: `get_file_obj()` and `release_file_obj()` (parts of five known limitations hang on them); a closed store, and the copy a forked child inherits, that go on writing (12 of the 72 entries need it); `monitor_external_changes=False`. Smaller, TSVZ's own call: `mapToFile()`'s second try of the same write, the seven inner looks at the delimiter, the emptied line of the compaction and its weighed moves (its whole plan could follow tsvz-rs's simpler rule: a design question of its own), `TSVZedLite`'s second way to append.
  - The cause of the known limitation "A late setDefaults() ... grows it at each rewrite" is found, with a cure of one line.
- **A plain `.tsv` store takes a last line without its end for a whole row,** so a line that a power cut or a kill tore comes back as a shortened row, or as the deletion of its key; and a rewrite in place that is cut short can lose or mix the only line of a key that nobody changed lately. The first is a promise as it stands (README, L1: a file made by hand or by an editor often has no line end behind its last row), and `.tsvz` stores are safe from both: there a line without its end was never written. State: not started; to be looked at from the top with the rest: whether a store that `TSVZed` itself writes can tell a torn line from a whole one, what a rewrite through a new file would cost (owner, links, programs that hold the file open), or whether README should say more plainly which of the two forms is for rows that must not be lost. Rare: an append is one write, and a full disk is taken back. From: a reader of another program that uses TSVZ, 2026-12-24, on files made for it; not asked.
- **A set changes only the cells that a reader of that store would change** (the user, 2026-12-25: "Only what a reader strips (Recommended)", QT51): today `row = t['e']; row[-1] = 'CHANGED'; t['e'] = row` strips every cell of the row and puts the column's default into a cell that `tsvz set` had stored empty on purpose. A set strips only what a reader of that store strips, and fills an empty cell only where the store's marker says so, so that memory still equals what a reload gives. State: not started. From: a second reading of 5.27, 2026-12-25, which ran it.
- **`tsvz verify` exits 1 where the read met damage** (the user, 2026-12-25: "Exit 1 on damage (Recommended)"): today `tsvz -q verify s.tsvz.gz || alert` never alerts when a compressed part is corrupt: the rows that could not be read are passed over, as the specification allows (section 20.6), and the exit code is 0, in every version of both tools. With a sentence in the specification, and tsvz-rs the same (its 0.2.14). State: not started.
- **The price of a set in 5.27 on a quiet host:** 0.15 to 0.5 µs was measured on a busy one, and on the Mac 0.15 to 0.35. State: not started; a measurement, no change planned. From: the build of 5.27, 2026-12-24, not asked.

# TSVZ 5.31: the plan (2026-12-26)

Every finding that lay on the table for the version after 5.29 was run against 5.29, except where the table says "read"; what holds and is worth it is cut into two builds. The scripts and a prototype are in the main session's kept notes. The questions are in docs/progress.md (QT54 to QT59). The rows are in docs/progress.md, "TSVZ 5.31".

## What matters most
1. **One flipped byte in the first block of a `.tsv.gz` empties the store.** `read` shows no rows. `scrub`, or one set through a `TSVZed`, then writes the file without them, with exit 0 and no copy. tsvz-rs reads the rest and keeps a copy. Nobody had listed this; 1a adds the copy, and QT54 asks about the read.
2. A fork pool that looks rows up in one `TSVZedLite` gets `KeyError` for 4 to 20% of the keys that are there.
3. The first write behind a compressed text without a last newline is lost, with exit 0.

## All findings
"1a" and so on name the change that ends it. T = a sentence in README. NI = not an issue. KL = a known limitation.

| Finding | On 5.29 | Bucket, ended by |
|---|---|---|
| `.tsv.gz` with a bad block | true, see above | fix, 1a |
| `.tsvz` store repeats rows on a sync error | true (error injected): 371 copies in 2 s, `.tsv` 7 | fix, 2a |
| `.tsvz` store that may only read stops following | true, with `defaults=` only | fix, 2a |
| Append behind an unfinished compressed text | true: `.tsv.gz`, `.bz2`, `.tsvz.gz`, all writers | fix, 1c |
| `.tsvz` scrub wipes bytes that are not UTF-8, or a failed checksum | true, no copy; tsvz-rs copies the first (its checksum case not run) | fix, 1b |
| Part 0 compressed beside numbered parts | true, a running store drops the rows too; tsvz-rs same | fix, 1d |
| Backup `.1`, `.20261224`, `.2.gz` takes the writes | true; `.bak`, `.old` do not | fix, 1e (C1324) |
| Forked `TSVZedLite` | true: 1,535 and 8,145 of 40,000 | fix, 2c |
| Lite whose `close()` fails at the exit | true, the other store's row is lost | fix, 2c |
| Error at the close in a Lite's `reload()` | true; a second `reload()` heals | fix, 2c |
| SIGTERM handler closes a Lite | true: exit 1 in 27 of 40 | fix, 2c |
| Ctrl-C during an open | true, a thread and a store stay | fix, 2d |
| Writer thread cannot start | true, hangs, both dialects | fix, 2d |
| A set changes other cells (QT51) | true for `.tsvz`; `.tsv` is right | fix, 2b |
| `verify` exits 0 on damage | true, loose files too | fix, 2e |
| `#` key in a `.tsv` | true: `set` exits 0, `get` 3; tsvz-rs refuses it | fix, 2f |
| Sync fails, exit 0 | true (injected), also with `disk` | fix, 2g |
| Server's socket goes at logout | true (folder removed by hand), tsvz-rs too | fix, 2h |
| Client: the empty key | true | fix, 2i |
| Client: shorter defaults | true for `.tsv` | fix, 2i |
| `app.csv.1` read with a tab | true; `.rotated` too | fix, 1g |
| No reason when a file cannot be made | true | fix, 1g |
| Byte order mark before a marker line | true | fix, 1g |
| Warnings go to stdout | true with stderr closed or full | fix, 1g |
| `lastLineOnly` gives the header; slow | true: 4 MiB line 3.8 s, whole read 0.03 s | fix, 1g; the deleted row: docstring |
| Mount without locks | true with ENOSYS or ENOLCK forced; which error Lustre gives is from memory | QT58, 1f |
| Plain `.tsv` last line | true: `job1` alone deletes the row | QT55 |
| Rewrite takes a half line | true: 57 of 105 rewrites; **scrub 0 of 486**, though the entry names it | QT56 |
| `>>` beside a `TSVZed` rewrite | true: 244 of 1,101 lost | KL stays, QT56 |
| `popitem` in another encoding | true: answers one row, removes three | QT57 |
| Suspended server | true | T |
| Value that is an option | true | T |
| Loop beside a writer | true: 44 of 359 passes | T |
| Strict `.tsvz`, wider row | true, by design | T |
| `serve --x-defaults` | true but for a new `.tsvz` | T |
| utf-16 | true, wrong at first sight | T |
| Header cell with the delimiter | true, loud at first use | T |
| `get_file_obj('w')` | true | T |
| `copy()` then `switchFile()`; `indexes=` | true, no cas caller | words in both texts |
| `read \| set -`, stripping off | true: 3 rows become 2 | T |
| `gzip` in place on an older part | true | T |
| NFS shows rows late | read | T |
| `stop` after a folder rename | true, only the words are wrong | words, 2h |
| tsvz-rs drops the reset line | true | tsvz-rs 0.2.14 |
| `.tsv` store with a row always queued | not worse than `.tsvz`: 3 reads against 5 in 3 s, same CPU | NI |
| Scrub, not UTF-8, reader with a header | true, but ASCII keys too (501 of 3,000 files) | NI: KL "Readers given other arguments" |
| Scrub changes the column count | true, strict stores of mixed widths without a header | NI: give the header |
| Strict count after `clear()` | true; the Lite keeps it on purpose | NI |
| Blank key | true, harmless, tsvz-rs same | NI |
| `delete '#_defaults_#'`, one column | true | NI: nobody deletes it there |
| Full disk, exit 120 | true: not 0, and says why | NI |
| `</sep/>` warning | true, harmless | NI |
| `clear()` on a full disk | true, says so, rows come back | NI |
| Client: a row of empty cells | true | NI: README L2 |
| Clear of several parts misses a row | true until the next change | NI: needs parts and that instant |
| No zstd in this Python | true, needs several parts | NI |
| NUL in a snapshot part's header line | true, needs disk damage in line 1 | NI |
| `.bz2` without its last byte | true: 2 of 40 | NI: a kill at exactly that byte |
| U+FEFF first key; dict calls; Lite given 2 columns | true | NI: harmless, or loud |
| `format_bytes`, memory on a Mac | true (Mac: platform name forced) | NI: no caller; see QT59 |
| Handler's one-shot append; handler's client | true, both hang | NI: KL C1344, C1171 stay |
| `setDefaults()` lines pile up | true: 300 changes, 10 KB | KL stays; its text names `setDefaults()` |
| Mac lock layout | not run | not in 5.31: a new lock protocol, one test machine |

## Part 1: files (TSVZ.py up to `_specScrub`, and one line in `_writeFileStarted`)
Prototype +118 −136. In this order, if time gets short:

**1a. Read on behind a damaged later block, and keep a copy.**
- `_checkedMembers`: any damaged member but the first is left out and reading goes on at `_nextMemberStart`. `_cutShortTo`, `_CUT_EXTENSIONS`, `cut` and `extended` go.
- Copy first, through 1b's function: in `_legacyScrub` (`keep=` where the read was damaged), and in `_writeFileStarted` where `self._remake and not (snapshot or self._damaged)`. The last condition stops a new copy at each retry.
- **Risk:** a rewrite killed in a later block now lets old rows back in. I cut 6 rewrites of 160,000 keys at random. 5.29 leaves 110,081 keys right on average; this leaves 136,773 right and 4 with an old value. No deleted key came back. It is worth it.
- Keep both phrases "cut short" and "do not decode" in the message: about 40 test cases match on them.

**1b. The copy.**
- `_specBackupPart(path, fd, teeLogger)` always makes it 0600, with the file's owner. `_hasAcl` and `_matchOwner` go.
- `_specScrub` also copies on `has('utf8') or has('checksum')`. A store that gets such bytes daily gets a copy at each scrub.


**1c. The last line.** `_endsLine(f, codec)`, written before (kept notes), now for `.tsvz` too. It looks at the last 64 KB. Where the last member is longer, an empty line goes first.

**1d. Part 0** (`_storeParts`): the named file missing, numbered parts there, exactly one unnumbered file under another compression: that is part 0.

**1e. Numbered part:** one warning a program in `_specAppendTo` where the ordinal is below `0x5e0be100` (2020 in hex seconds, §17.6). README "Backups": use `.bak`; to mend, `mv s.tsvz.1 s.tsvz`. The warning's text must not advise that `mv` for a `.gz` copy; the prototype's does.

**1f.** Only if QT58 is (a).

**1g. Small:**
- `get_delimiter` asks `_parsePartName(...).ext`; the chain of endings goes. `_verifyFileExistence`'s warning should ask the same (not in the prototype).
- "Failed to create X: <reason>". The two "Something catastrophic" texts go (not in the prototype).
- `.lstrip('\ufeff')` in `_specCheckHeader`.
- `eprint` never falls back to stdout, also where `sys.stderr` is None.
- `lastLineOnly` begins behind the header and joins a long line once.

**Tests:** the scripts, plus these that pin the old rule: `..._bz2_xz_rewrite_cut_short_leaves_no_old_rows`, `..._reading_stops_at_the_old_bytes...`, `..._crc_fails_is_not_used`, `test_rewrite_force_makes_a_file_with_damage...`, `test_no_memory_to_decompress...[a cut member]`, two `test_a_backup_copy_...`.

**Entries:**
- "takes an appended member..." narrows to older versions and other tools.
- "Appends that do not read..." ends (the user, 2026-12-26, QT54: a damaged first block is read on behind too).
- "multi-member rewrite killed..." gets the figures above.

README L1, L5 and the fault-tolerance text follow.

## Part 2: classes, server, command, specification (from `class TSVZed` on, and `_setCells`)
Prototype +94 −46.

**2a. Failing writes.** `_writeFailing` goes. `_specCommitLocked` uses `_failed('append')` and `_worked('append')`. The tick and `_specSync` commit only while `not self._failing('append')`, and the reload goes on. It touches the commit loop only where a write fails: 7 copies in place of 371.

**2b. A set** (`.tsvz` only; markers and keys as before):
- A cell loses its trailing spaces and tabs only, and only while stripping is on. An empty cell takes the default only while `#_fill_empty_with_default_#` is true. A client sends cells as given.
- A row given as text loses its line end first. That is my addition.
- **Pitfall, met in the prototype:** compare the first cell right-stripped with the key, or `['a\n','0']` becomes `['a\n','a\n','0']`.

**2c. Lite.** `_afterFork` opens the file anew where the path still names it. A failed close is said, not raised, in `_atExit` and `_hold`. The two `seek` clean-ups skip a closed file.

**2d. Open.** `start()` goes into the `try`, which catches `BaseException`; where no thread starts, `_workerDone.set()`.

**2e. verify.** Exit 1 for a zero-filled line or an incomplete compressed member, also in a loose compressed file, with one error line that `-q` keeps. An unreadable part stays 1 and a mismatch stays 4. An unfinished tail and bytes that are not UTF-8 are no damage.

**2f. Key.** A `#` key with a value in a loose file: exit 1, as tsvz-rs. Check it before the file is created; the prototype checks after. `appendTabularFile` goes on writing comments. Leave the prototype's blank-key half out.

**2g. Sync.** Exit 1 for every write but `pop` and `popitem`, whose row is printed. The prototype still lets `setdefault` exit 0.

**2h. Socket** always in the temporary directory; the `$XDG_RUNTIME_DIR` branch goes. `stop`'s message adds "or one whose folder was moved" (not in the prototype).

**2i. Client.** `''` is absent. New defaults are padded to the file's width.

**Tests that pin the old:** `test_engine_clear_scrub_verify_and_parts`, two `..._spec_set_defaults_is_persisted`, `..._keeps_queue_when_writes_fail`, `..._sync_keeps_memory_while_writes_fail`, `test_serve_group_socket_is_not_put_in...`, `test_a_0_does_not_take...[tsvz-*]`, `test_tsvzedlite_reload_writes_the_defaults_given...`.

**Specification:**
- §20.2 `verify` and §20.6: "Where no digest differs and the replay met damaged data (§4.10, an incomplete compressed member included), whatever the policy, the status is 1."
- §20.1.3: part 0 under another compression suffix.
- §16.4: a new member begins with a newline where the text before it does not end in one.
- §21.2.3 and §21.2.4: the two sentences that are waiting.

**Conformance:** `4.9-a-checksum-covers-the-zero-bytes` expects 0 and becomes 1; it is the only case that the prototype changes. New cases: `verify` on a damaged member, part 0, the unfinished member. Then the baseline and `tsvz_site_test.py`.

**tsvz-rs 0.2.14:** 2e, 1d (parts.rs:113), 1e, 2h (server.rs:201), the reset line, 1f if taken. It already does 1c, 2f, `.csv.1` and reading on.

## Texts (you, after both parts)
- README, one sentence each: the T rows, and QT55's.
- Two small changes written before (kept notes, t2: 46, 47) are applied. Two deferred entries go.
- The joined entries of t1, t2 and t3 are words only. Check them against today's file first.

## Order, and what is left
- Both builds start from main with 5.30 in it. 5.30 may touch `get_delimiter`, the read loop and the scrub's read, where Part 1 also works. The two parts meet only in README, limitations and lessons.
- **5.32 or later:** the `_remake` state, once 5.31 readers are out and if QT54 is (a); `mapToFile()`'s second try, with the automatic rewrites.
- **Dropped:** the NI rows, and t1's 04, t2's 32, 39 and 48, t3's 68.

## The plain `.tsv` last line: recommendation, README's sentence and no code
- A store cannot tell a torn line from one an editor left; only the missing newline shows, and L1 promises to take it.
- **A rule** (such a line never deletes, and does not count when short) would end three of the four torn shapes, not a cut inside the last cell. It must hold in every reader, the append, the compaction, the server and tsvz-rs, and older versions would read the same file otherwise.
- **A new file and a rename** loses owner, links and open handles; it was rejected once (f329717).
- A `.tsvz` store drops a line torn in an append (run). A rewrite that is cut is another matter: see the last section.
- Sentence, at README line 32: "Keep rows that must not be lost in a `.tsvz` store. A `.tsv`-family file takes a last line without its end for a whole row, so one that a power cut tore can shorten a row or delete its key, and a rewrite that is cut short can lose rows."

## To tell the user
2b changes programs. In a `.tsvz` store, `['j', '', '']` stays empty where it took the defaults, and the last cell of `line.split('\t')` keeps its line break. Both follow from their pick, and both belong first in the upgrade notes.

## What goes from the code
- `_cutShortTo` and its state, about 35 lines
- `_hasAcl` and `_matchOwner`, 23
- the delimiter chain, 18
- `eprint`'s fallback, 8
- `_writeFailing`, 8
- the runtime-directory branch, 4

## Runs of the prototype
- Selections of the existing tests on 3.14: every failure I looked at pins an old behaviour named above, but for the key-cell bug, which is mended. The last run of the damage and scrub tests was 798 passed, 22 failed.
- Lock tests: 177 passed.
- Seven of the scripts also on 3.11 and 3.6: right.

## Not run
- Whole suites, the fuzzers, 5.30's code, the Mac, CentOS 7.
- Real Lustre or NFS, a real disk error, a real power cut, a real logout.
- t1's 04, t2's 32, 39 and 48, t3's 68, the price of a set, the served timings.


## A rewrite that is cut while it writes (designed 2026-12-26, with a prototype)

What was wrong in this file and in docs/progress.md before: `.tsvz` stores are not safe from it. A cut `scrub` of one loses rows at 151 of 159 page ends on 5.29, and 21 of 1,500 real SIGKILLs did it.

**The design:** a rewrite, a scrub, a compaction or a `clear` writes its text twice in the same file: first behind the old text, in pages, the last page first, and syncs it; then over the old text; then it cuts the file and syncs. Every reader takes a key's last line, so at each step the file says every row to every version, to tsvz-rs and to `awk`: no new file, no new rule for a reader, no repair. One function (`_writeText`) for both forms takes the place of six helpers and an undo; about 56 lines more. The price: one sync more, about four times the bytes into the page cache, and room for the text a second time; without that room it writes over the old text at once, as today.

| | 5.29 | the prototype |
|---|---|---|
| Small files, cut at every page end (pages of 64 bytes) | 154 of 762 wrong | 0 of 2,182 |
| 1 KB to 1 MB in 12 shapes, cut at every page end | rows lost in most shapes | 0 wrong |
| Real SIGKILLs on XFS | 9,000: 98 files lost rows, 101 had a row too many | 7,500, 3,413 files cut: 0 wrong |
| A power cut (modelled), a growing file of 1 MB | rows lost in 28 of 50 | none lost, a row too many in 21 of 100 |

Weighed and not taken: words alone (both forms lose rows), a journal beside the file (older readers see the damage; a stale one can undo an edit), a new file and a rename (whoever holds the old file writes into nothing; links, owner, lists).

Left after it, each a question (QT55, QT60): a line torn in an append, and what a power cut can do in the moment of a rewrite.

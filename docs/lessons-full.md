# Lessons: full entries

Why this project's APIs, formats and agreed behaviours had to change. `lessons.md` has one line per
entry: read that first, and look entries up here by date and name rather than reading this whole. New
entries go last, in the same commit as the change:

```markdown
## YYYY-MM-DD <short name>
- Changed: ...
- Why we had to change: ...
- Original design was wrong because: ...
- Lesson: ...
```

## 2026-10-29 TSVZ: strict writes
- Changed: writing text the file's encoding cannot hold raises `TSVZEncodeError` (a `ValueError`) instead of storing `?`; `errors='replace'` brings `?` back.
- Why we had to change: 4.9 stored `?` for such text (for example the lone surrogate `os.fsdecode` gives for a non-UTF-8 file name), so the file no longer held what the program set, and nothing said so.
- Original design was wrong because: the write path replaced what it could not encode, the way a read may show what it cannot decode; a lossy write is never what the caller meant.
- Lesson: a default may be lossy on read (show what is there) but never on write; refuse, and let the caller ask for the loss.

## 2026-10-29 TSVZ: pointer x-delimiter escaping
- Changed: a handler's pointer file writes `x-delimiter` with backslash escapes (`\t`, `\x00`), and clients decode it after their control-character check.
- Why we had to change: every plain `.tsv` handler wrote a raw TAB, which clients and `tsvz stop` rejected as a control character, so no `.tsv` handler was ever found.
- Original design was wrong because: the pointer format allowed a value its own validator refuses; no test routed a `.tsv` store through a handler (the routing test routed 0 of its 23 steps).
- Lesson: a field that can hold any byte needs an escaping rule in the format, and a test of each store kind through the real path.

## 2026-10-29 TSVZ: rewrite order
- Changed: whole rewrites of `.tsv`-family files write over the file from offset 0 and cut it last (spec §19.8's order), instead of emptying it first.
- Why we had to change: another process's background read takes no lock; meeting an emptied file, it undid that process's deletes (two processes on a `.tsv.gz`: 7 of 12 runs clean, now 24 of 24).
- Original design was wrong because: emptying first creates a state, an empty store, that is never a real state of the data, and every reader that does not wait on the lock can see it.
- Lesson: an in-place rewrite should pass only through states a reader can live with; write over, then cut, and make readers notice a cut short (every codec, not only the one that raises).

## 2026-10-29 TSVZ: last chance at close
- Changed: close() and the exit hook try once more to make a damaged file again from memory, whatever `rewrite_on_exit` says and however lately a rewrite was refused or failed. A refusal or failure that lasts to that point is reported again there, and says nothing is tried after it.
- Why we had to change: at the default `rewrite_interval=0` the background writer retried a refused rewrite every second, so close() nearly always fell inside the refusal window and tried nothing. Each refusal and failure was also reported only once. A damaged store's memory, the only good copy, then went with the process without a word. The earlier report had said it would be tried again.
- Original design was wrong because: the retry throttles and the report dedupe were written for a store that keeps running. close() is the one moment with no later try, and it went through the same throttle and dedupe.
- Lesson: when a message promises what happens next, compute that promise from the same state that schedules it. Check every throttle and dedupe at the point of no return (close, exit, a Ctrl-C in either), because that is where "later" stops existing.

## 2026-11-01 TSVZ 5.1: a legacy scrub that writes nothing fails
- Changed: a `tsvz scrub` of a `.tsv`-family file that writes nothing because the file kept changing (three reads, each overtaken by another writer before the write) exits 1 with `scrub refused; nothing was written`, and a `tsvz serve` handler answers refused, as README C6 already said for a `.tsvz`. 5.0 exited 0. `scrubTabularFile` still returns the rows it read, with a warning.
- Why we had to change: the scrub now writes only if the file is still what its read saw (spec §19.8), so it can end having written nothing; reporting that as success tells a cron job or an operator the file was compacted when it was not. 5.0 never skipped: it wrote over the rows another process had appended after its read, and its exit 0 was "true" only because it lost them.
- Original design was wrong because: the legacy scrub was a read followed by a blind write, so it had no "did not write" outcome at all, and the CLI and handler hard-coded success for it while the `.tsvz` path, built later from the spec, returned the real outcome.
- Lesson: when two dialects share a command, give both one result shape (rows, done) from the library, and let the CLI and handler map that one value; a hard-coded `return True` in a caller is a result nobody computed.

## 2026-11-01 TSVZ 5.1: scrubTabularFile(lastLineOnly=True) of a .tsv is a read
- Changed: `scrubTabularFile(..., lastLineOnly=True)` of a `.tsv`-family file returns the last row and writes nothing, as it already did for a `.tsvz`. 3.39 and 5.0 wrote the file back holding only that row, cell by cell as deletion lines (`id\tv\na\t\n3\t\n`), so the store was gone.
- Why we had to change: no caller can want a "scrub" that keeps one row of a key-value store; the flag was passed through from `readTabularFile`, where it means "read only the last line", and the write-back then treated the returned row as a whole store.
- Original design was wrong because: scrub forwarded every read option to its read and wrote back whatever came back, without asking whether the option changes the shape of what is returned (a row, not a dict of rows).
- Lesson: a function built as "read, then write back" must take only read options that keep the result a whole store; an option that changes the result's shape either makes it a pure read or is refused, never written back.

## 2026-11-01 TSVZ 5.1: a legacy scrub keeps the file's #_defaults_# lines
- Changed: a scrub of a `.tsv`-family file writes the defaults in effect at the end of its read (the last non-empty `#_defaults_#` line, its empty cells filled from the line before it as a reader fills them) after the rows, and an empty defaults line it read (defaults off) before the rows, padded to their width. The caller's read-time defaults are neither written nor changed. A scrub, or a header-less `TSVZed` rewrite, of a headed file keeps the header on line 1 (the `TSVZed`'s defaults line right after it) instead of putting an empty line in front of it. 3.39 and 5.0 dropped the defaults lines.
- Why we had to change: rows appended after a scrub got no defaults, and a store that set defaults through the file lost them at its next open; the empty line put in front of a header made a reader given that header read it as a row.
- Original design was wrong because: scrub was written as "clear, then append the rows", and clear knows only the header, so everything in the file that is not a row or the header (defaults lines, the empty line standing for a header) was lost or misplaced. Defaults lines also apply from where they stand, so where they are written is part of what the rows mean.
- Lesson: a compaction must write back everything that changes how the rows read, not only the rows, and put it where it reads the same; test a compaction by reading before and after with every reader, not only by comparing to an expected byte layout.

## 2026-11-03 TSVZ 5.2: --x-header makes line 1 the header for every CLI operation
- Changed: with `tsvz --x-header H`, line 1 of a `.tsv`-family file that is H (an exact match: the same cells, each without the whitespace around it, a trailing empty cell counting) is the header for every operation (`read`, `keys`, `len`, `get`, `has`, `pop`, `popitem`, `delete`, `set`, `append`, `clear`, `scrub`) and for a `tsvz serve STORE --x-header H` handler's requests: never a key, kept by `scrub` and `clear`. A line 1 that differs makes the file header-less (line 1 is a row) with 3.39's "Header mismatch", for reads and the scrub alike, and the scrub of such a file never writes a row equal to H as line 1 (it puts an empty line first). `--x-strict` makes a mismatch an error (exit 1, nothing written), and `tsvz serve --x-strict` is now strict too (5.1 ignored it). 5.1 used `--x-header` only for `set`/`append`/`delete`/`clear`, so `tsvz keys` printed `id a b` and `popitem first` popped the header; the handler ignored it. Without `--x-header` nothing changed. A `.tsvz`'s `pop`, `popitem` and `setdefault` now check `--x-header` as `set` does. The library's own header check (`header=` to `appendTabularFile`, `clearTabularFile`, `TSVZed`) stays 3.39's containment check (`idaho\tvalue` passes for `id\tv`); only the CLI rule is exact.
- Why we had to change: the CLI built its store with the header for some commands (`checkHeader=operation in (...)`) and without it for others, so one file meant two things. Passing the header to the scrub alone (an earlier 5.2 build) made it worse: a loose scrub of `a\t1\nb\t2\na\t\n` kept line 1 as the header while reads took it as a row, and the deleted key `a` came back. A first fix that reused 3.39's containment check hid rows (`--x-header 'id\t'` matched any line starting `id`), and its scrub could move a row equal to H onto line 1, where the next read took it for the header.
- Original design was wrong because: "is line 1 the header?" was answered per command, each by its own library call with its own rule (a read never asked, a write asked by substring, a clear kept the file's line), instead of once for the file. Commands that rewrite a file must read it the way the reads do, and must not write a file whose line 1 the same rule reads differently.
- Lesson: a fact about a file that changes how every row reads (its header, its width, its defaults) is decided in one place that every operation goes through, from the file, never from which command is running, by an exact rule (a loose match turns data into structure). Test it by running every operation on the same file and checking that the rewrite keeps exactly what the reads showed, and that the rewritten file reads the same way under the rule again.

## 2026-11-04 TSVZ 5.3: readers lock, and the file lock is split into byte ranges
- Changed: the inter-process lock layout of `.tsv`-family files (and of `.tsvz` part writes). Readers take a shared
  lock on byte 0 while they read; appends lock byte 1; rewrites lock byte 1, then the whole file. On Linux these
  are open file description locks; on macOS and other POSIX systems every lock is a whole-file `flock` (shared for
  reads). `lockf` remains only where neither works, and then readers do not lock. 3.39 to 5.2 took one exclusive
  whole-file lock per write, and readers took none.
- Why we had to change: tsvzed lets two processes share one `.tsv` and rewrite it periodically. A reader that took
  no lock read another process's in-place rewrite part way, and a delete made in that moment was lost. On macOS
  `lockf` was dropped by any close of the file in the process and did not exclude threads.
- Original design was wrong because: it relied on the rewrite order (2026-10-29: "pass only through states a
  reader can live with"), which an in-place rewrite that moves a key cannot keep; and it used process-owned locks
  where the lockers were threads.
- Lesson: when processes share a file that is rewritten in place, readers take part in the lock from the first
  version. Treat the lock layout (who locks which range, and who owns the lock) as an API, with older versions'
  locks in its compatibility table. Old whole-file locks still exclude every new range, so the change needed no
  flag day.
- Amended (review, same day): Linux grants new shared locks while an exclusive one waits, so readers that overlap
  held a rewrite off for as long as they read, and the appends queued behind it. Reads now pass a gate (byte 2,
  shared, let go once byte 0 is held) that a rewrite takes after byte 1. Lesson: a reader/writer lock built from
  kernel locks needs a turnstile against writer starvation; check fairness before arguing that reads "drain".

## 2026-11-04 TSVZ 5.5: a legacy row is its own cells, and a compaction only drops lines
- Changed: readers of a .tsv-family file no longer cut a row wider than the file's column count (they pad a shorter
  row and drop only empty cells past the count), and writes (`TSVZed[k] =`, `appendTabularFile`, `tsvz set`) pad
  only. A scrub, and a TSVZed rewrite of a healthy file, compact by dropping lines (comments, superseded lines, dead
  keys' lines) through one function, `_legacyCompact`, and keep every other line byte for byte where it was: line 1,
  the `#_defaults_#` lines and the lines a strict reader takes included. The exceptions are named: a key's last line
  may move up into its first line's place, a dead key's line that sets the column count is kept emptied, and a
  header passed with verifyHeader=False is added as line 1. A TSVZed then appends what memory holds that the
  compacted file does not say (rows, deletions, and its defaults at the end when the file does not end with them). A TSVZed reads a one-column file's lone keys as rows, and a whole reload starts
  from the program's own defaults. 3.39 to 5.4 cut rows on every read and wrote back a re-laid-out file (rows padded
  or cut, defaults moved, resets made, line 1 rewritten, the caller's defaults baked into rows).
- Why we had to change: three review rounds of 5.2, and a first width design that still needed a synthetic width
  line, defaults placement rules and four strict-scrub refusals, kept finding cases where a scrub or rewrite changed
  what some reader saw, or erased cells: a differential fuzzer found 32,228 changed views and 341,655 lost cells in
  1.44 M cases of 5.2.
- Original design was wrong because: the read threw data away, and the compaction rebuilt the file from that read,
  so it had to re-create every layout fact readers depend on (the width, where each defaults line stands, line 1),
  and each one it missed changed a reader's view. The width was a fact of the layout that also decided what a row
  means.
- Lesson: a reader may pad or validate but never drop data; a compaction removes what no reader needs and changes
  nothing it keeps, so what every reader sees is kept by construction instead of by rules that rebuild it. Test a
  compaction differentially: old and new readers, both strictnesses and other arguments, on the same bytes before and
  after.
- Amended (review and the user's decisions, same day): a strict reader now takes a wider row whole and drops only a
  narrower one, since hiding a row a writer wrote whole is the data loss the read rule was meant to end; and
  `rewrite_on_load` is off by default (the three automatic rewrites are to go, for explicit `mapToFile()` and scrub
  calls). A rewrite whose cost is a second parse of the file, at every open, by default, made every program pay for
  compaction it never asked for, and an implicit rewrite is a write the caller cannot see or schedule. Lesson: a
  maintenance write (compaction) is something the caller asks for; defaults should not write.
- Amended (2026-11-05, two more review rounds and the user's decisions): `move_to_end` now appends the key's deletion
  line and its row; a one-column delete is a queue item that replay applies and the commit's compaction carries out;
  the memory dump is left only for a damaged, removed or emptied file, through the same rewrite path, and keeps the
  column count; a store following another process no longer rewrites at its next tick; `setDefaults()` may change a
  header-less store's column count. Both review rounds found every data-loss bug in the memory dump and in the state
  (`_unlined`, `_dumpNext`, `_dumpGen`, `_dumpTaken`, an implicit rewrite_on_exit) that existed because those two
  changes were not written when made. Lesson: a change that is not written when made needs state to remember it, and
  that state is where the bugs live. Say it in the form the file already has, or put it in the one queue every other
  write goes through, so reads and retries keep it with no extra part. And when a fuzzer's invariant keeps flagging
  what the design allows ("reopen == memory" against defaults the program changed), restate it as what the operator
  relies on (the rewrite changes nothing the same reader reads) before patching code to it.

## 2026-11-05 TSVZ 5.5: correctColumnNum= on a TSVZed no longer pads
- Changed: `TSVZed(correctColumnNum=N)` no longer makes `N` the store's column count: the count is the one the read
  takes (the header's, the defaults' of two cells or more, or the first keyed line's), rows are not padded to `N`
  or cut to it, and no rewrite writes them that way. `readTabularFile(correctColumnNum=N, strict=False)` still
  pads to `N`.
- Why we had to change: in 5.4 an `N` below the file's width cut rows in memory at the open and in the file at a rewrite in a loose store
  (`N=1` on `a\t1` held `a`, then wrote `a`; `N=2` on `a\t1\t2` wrote `a\t1`) and emptied the file in a strict one, which is data loss on a number
  the caller gave. An `N` above the width padded in a loose store (`N=5` wrote `a\t1` as `a\t1\t\t\t`) and, in a
  strict one, refused the rows (memory empty, the rewrite emptied the file). 5.5 takes the width from the file on
  every path, so that went with it.
- Original design was wrong because: a number the caller gives about the file's layout was trusted over the file,
  and the rewrite then made the file say it. The width is a fact of the layout, found by one rule from the file
  (see 5.2 and 5.5 above), so a second source for it is a way to disagree with the file.
- Lesson: an argument that restates a fact of the file the library can read for itself is a hint at best: read the
  file, and never let the hint rewrite it. A caller who wants padded rows pads them (or gives defaults with that many
  cells, counting the `#_defaults_#` key, or a header line 1 already holds), and the library's padding is the file's own
  rule.

## 2026-11-06 TSVZ 5.6: a reader works on its own copy of defaults
- Changed: `readTabularFile`, `readTSV`, `scrubTabularFile` and `scrubTSV` split text `defaults=` as `TSVZed` does, and read
  a copy, so the file's `#_defaults_#` lines no longer change the caller's list, of a `.tsv` or a `.tsvz`. A sequence keeps
  3.39's meaning (its first cell stands in the key's column).
- Why we had to change: the same call read differently the second time, with the file's defaults taken for the
  preamble; and `defaults='#_defaults_#\tP'` read one character per cell.
- Original design was wrong because: the read used its argument as its working state. `TSVZedLite` then came to rely on
  that to learn the file's defaults, and a `.tsvz` test pinned it as "updated in place", so an argument became an output
  nobody had designed.
- Lesson: an argument is an input: work on a copy, and give what the read found its own way out (a return value, an
  attribute). Before making two entry points agree by routing both through one normaliser, check what each form means
  to each: a shared helper here would have moved every list that does not begin with `#_defaults_#` one cell over.

## 2026-11-06 TSVZ 5.6: rewrite(force=True) always writes
- Changed: `rewrite(force=True)` writes the file whatever `dirty` says, as `mapToFile()` does, and so do `rewrite_on_load`
  and `rewrite_on_exit` (not over damage in a compressed file that no row went after). `rewrite()` without `force` is
  unchanged: it follows another process's change.
- Why we had to change: a row changed in place does not set `dirty`, so `rewrite(force=True)` returned True, wrote nothing,
  and the change went with the store; `rewrite_on_load=True` left comment lines alone. Rewrites are moving to explicit
  calls only, and an explicit call must do what it says.
- Original design was wrong because: `force` in 3.39 meant "do not skip the sync", and the write inside stayed behind
  `dirty`, a flag that says what the store knows it changed, not what the caller asked for. It returned True all the
  same.
- Lesson: a flag named for doing something does it. `dirty` may schedule automatic work; it never gates a call that
  asked for the work. Check what an automatic path would now destroy: a forced write must not ride along into a path
  that never asked (a close over damage).

## 2026-11-06 TSVZ 5.6: a delete is the same act through every door
- Changed: `tsvz delete`, `pop` and `popitem`, a handler's, and `TSVZedLite`'s take a key's lines out of a one-column file
  (`_legacyDropKeys`, on `_legacyDropLines`, which `TSVZed`'s rewrite uses) instead of appending the lone key. Where the file
  has no keyed line nothing is written. `TSVZedLite` takes its column count from its load, and reads a lone row at its
  offset.
- Why we had to change: the lone key is a row there, so a delete exited 0, grew the file, and left the key (and on an
  empty file it created the key). 5.5 fixed `TSVZed` alone, so two APIs disagreed on one file.
- Original design was wrong because: "a delete is an appended line" was each writer's own rule. It is true only at two
  columns or more, and only a reader knows the width: a writer that appends blind cannot tell.
- Lesson: when one rule depends on a fact of the file, every writer asks the file, through one function. Fixing the one
  writer that a test found leaves the others saying the opposite. Ask the first lines, so the common case stays one append.

## 2026-11-06 TSVZ 5.6: a rewrite widens line 1 to the header the program gives
- Changed: a `TSVZed` rewrite of a healthy file whose line 1 is the beginning of the store's header writes the header as
  line 1 and pads the narrower rows and `#_defaults_#` lines to it; memory then reads the file again. 5.5 kept line 1
  always, so its rule that a rewrite of a healthy file only drops lines has this one named exception. Not for a one-column
  file holding rows with no value, which stays as it is with a warning.
- Why we had to change: a program that added a column got "Header mismatch" at every open and an IndexError on the new
  column, and had to edit line 1 by hand; 5.4 had widened it at a rewrite.
- Original design was wrong because: 5.4 wrote its header over whatever line 1 was, which lost a row, and 5.5 answered that
  by never touching line 1. Neither asked what line 1 was. The header the program gives is a fact about the program,
  and line 1 can be told apart from a row only by an exact comparison.
- Lesson: when a rule was added to stop one bad case, check what good case it stopped too, and separate them by an exact
  test rather than by forbidding the operation. A fact that changes how every row reads moves all at once: line 1 alone
  would have made strict readers drop the rows, and from one column it would have turned every lone key into a deletion.


## 2026-11-06 TSVZ 5.6: a delete reads the file under the lock it writes under
- Changed: the one-column delete (`_legacyDropKeys`) takes the rewrite lock first and reads the file through it, then
  writes in place; it has no retry loop, stamp or second look at the width. A row that must move up past a defaults line
  moves with the cells it read; a delete that would change what another row reads (a valued row moved above a
  `#_defaults_#` line) moves nothing. `TSVZedLite` changes its memory only once the file is written, and loads with the
  defaults it was constructed with.
- Why we had to change: the first 5.6 delete read the file, then asked for the lock, and checked a stamp to see whether
  another writer had come between; beside an appender at 200 Hz it failed at every try. It could also change another
  row's value by moving it across a defaults line, and left Lite's memory changed when the write failed.
- Original design was wrong because: the read and the write were two steps with a gap, and the code defended the gap.
  The gap is the cause; the defence added a stamp, a retry and an error path, each its own place to fail.
- Lesson: when a decision is made on a read and acted on with a write, read through the lock that the write holds. Check
  the fix by removing parts: if the retry, the stamp and the error path can go, the design was right.

## 2026-11-06 TSVZ 5.6: a strict store follows a widening header, and a clean store takes in what others wrote
- Changed: a strict `TSVZed` takes a line 1 that extends its header (the same leading cells, then named ones) for another
  program's widening, at open and whenever it follows the file, and its column count becomes the wider header's; it used
  to raise "Header mismatch" and stop following. Any other line 1 is refused as before. A rewrite of a store that has
  changed nothing takes in another process's change first, also with `monitor_external_changes=False`, so it no longer
  deletes a row another process appended; with `createIfNotExist=False` it makes no file where there is none.
  `errors=` is honoured when a widened file is read back.
- Why we had to change: a program that widened its header made every strict reader refuse the file for good, and a
  `monitor_external_changes=False` store deleted another process's row on its next clean rewrite.
- Original design was wrong because: "line 1 is not my header" was read as "the file is not mine". The flag that turns off
  following was also used as the guard against writing over unseen rows, which it was never meant to be.
- Lesson: when a check stops a good case that looks like the bad one, compare exactly (prefix cells, then named ones)
  instead of forbidding both. A flag that turns a check off must not turn off the guard against deleting what the program
  never held.

## 2026-11-06 TSVZ 5.6: a file is compacted at its own width, never the store's
- Changed: a `TSVZed` rewrite of a file of one column (its first keyed line has one cell) compacts it at column count 1, also
  when the store's defaults have two cells or more. `a\nb\nc\n` under `defaults=['#_defaults_#', 'P']` becomes
  `a\nb\nc\n#_defaults_#\tP\n`, not `a\n#_defaults_#\tP\n`. `TSVZedLite`'s delete at one column asks the file with its own
  width too (no defaults), so `setDefaults()` after the load does not make the delete append a lone key that is a row.
- Why we had to change: the compaction took the store's width from the defaults and carried out the lone keys as deletions
  there, with no output; a plain open read three keys before and one after, on every rewrite route. 5.5's README and
  limitations entry described the loss as accepted behaviour; the user chose to fix it in 5.6.
- Original design was wrong because: one number, the store's width, answered two questions: how the store reads the file and
  what the file's lines mean. Only the first can differ between readers; the second is the file's, and the compaction acts on
  it for every reader.
- Lesson: before a writer drops a line, ask which reader's meaning makes it droppable. If that reader is the store and not
  the file, the line stays. Not done: widening such a file to the defaults or to a wider header, because a value-less row at
  two columns is a deletion (limitations.md, "A file of lone keys does not widen").

## 2026-11-06 TSVZ 5.6: a rule that tells two lines apart is one function, exact
- Changed: a strict `TSVZed` that follows a line 1 widened by another program (the same cells as its header, then named
  ones) tells it from other lines with the rule the rewrite uses to write one (`_sameCells`: equal once the whitespace around
  each cell is taken off), not the containment of the header check; it reads the rows of such a file loose, padded, the file
  untouched, and pads a narrower `set` instead of refusing it. A strict store that never met a widening still refuses it.
- Why we had to change: the containment rule let `id\tvalue\tw` pass for a widening of `id\tv`; and the strict read of a
  widened file dropped every row narrower than the new count, so memory held `{}` and a rewrite appended a deletion line for
  each row of the file.
- Original design was wrong because: the same question (is this line 1 my header, widened?) was answered by two rules, the
  looser where the file was read and the exact where it was written. And a strict check built to drop a narrower line was
  applied to a file whose rows are narrower on purpose.
- Lesson: one question, one function. When a check lets a file through to the part that acts on it, the part that acts must
  not be able to disagree with it.

## 2026-11-06 TSVZ: a command that differs from another only in case is a script file, not an entry point
- Changed: `TSVZ` is no longer a console entry point of TSVZ: `setup.py` installs it as the script file `scripts/TSVZ` (`scripts=`), and the other spellings stay entry points. Every spelling is still a command and prints the same version.
- Why we had to change: pip 9.0.3, the pip of EL7 and EL8, reads `entry_points.txt` with a case-folding config parser. With `TSVZ` and `tsvz` in it, `pip3 install -U TSVZ` and `pip3 uninstall TSVZ` stopped with `configparser.DuplicateOptionError`, and the old release stayed installed. The upgrade from a release that has the collision still fails on pip 9 (it reads the old release's metadata): `pip3 install -U pip` once, then it works, and later upgrades need nothing.
- Original design was wrong because: it took a command name for a file name only, where a case-sensitive file system keeps `TSVZ` and `tsvz` apart, and not for the key of a config file that a different tool reads on uninstall.
- Lesson: no two commands in one `entry_points.txt` may differ only in case. Keep one spelling as the entry point and ship the other as a script file, and install and uninstall with the stock pip of the oldest platform the package supports before a release.

## 2026-11-06 TSVZ 5.6: a file's width is the file's, asked of one function
- Changed: `_legacyFileWidth` says the column count a file's own lines give (the header's when line 1 holds it, else 1 when line 1 is one cell, else the first keyed line's), with no reader's defaults in it. A rewrite's widening and compaction, a scrub and every delete ask it. `tsvz delete` and a handler given `--x-defaults` now take a key's lines out of a one-column file where they appended a line that read as a row, and write nothing in a file with no keyed line; a scrub keeps a one-column file's lone keys under wider defaults or a wider header. The read that takes a line 1 for a widening is the only place that says a store followed one, and every whole read says it again; what is appended and a rewrite's own look at its lines read as that read did.
- Why we had to change: three fix rounds each closed findings and opened others in the same logic. Under a wider header with wider defaults a rewrite dropped every lone key (the guard asked the store's defaults, which said two columns, so nothing looked lost), a one-cell line 1 with a valued first row lost the lone keys below it, a delete in an empty file wrote a row because no lines fell through to the defaults, and a flag set from the final width turned on for every header-less store.
- Original design was wrong because: a question about the file was put to the reader. `_legacyLinesWidth` took the reader's defaults, and each route then corrected for them in its own way: a guard, a second call with no defaults, an `if raw`, a width check on a flag. The answer changed with who asked, which is why each fix moved the failure to the next route.
- Lesson: keep "what does this reader make of the file" apart from "what does the file say", and let any write that can lose a line ask only the second. When a guard has to be told to ignore an argument, the argument should not have reached it.

## 2026-11-06 TSVZ 5.7: a daemon thread stays out of the streams at the exit, and a library says nothing unasked
- Changed: every print of the module passes one door (`_say`). `_stopLiveStores`, at exit, closes it to daemon threads once the stores are stopped and waits, up to 5 s, for a print under way; past it, a daemon thread's message goes to file descriptor 2 by `os.write`. "External changes detected" and "Time anomalies detected" print only with `verbose=True`.
- Why we had to change: the interpreter's end freezes a daemon thread where it stands. A writer thread frozen inside a print keeps the stream's lock, the last flush times out on it, and the program dies with `_enter_buffered_busy`, exit 134: 21 of 600 runs on 3.14 and 12 of 600 on 3.6 for a plain program beside an appender, with `verbose=False`.
- Original design was wrong because: it took a print for a thing that can happen anywhere. A daemon thread's print is a lock held across a system call, in a place the exit does not wait for. And a change seen was printed unconditionally, so a library talked on stdout of a program that asked for quiet. Gating on `verbose` alone would have left verbose stores exposed, and a check of `sys.is_finalizing()` before the print leaves the window between the check and the end of the print.
- Lesson: anything a daemon thread does at the moment of exit must be safe to be frozen in; a lock taken there is held for ever. Close the door at the exit, wait for those inside, with a bound, and let what comes after use a path with no lock. Put the door where every print passes, not at the one message that showed the bug.

## 2026-11-07 TSVZ 5.8: a delete keeps every line that sets a reader's count in its place
- Changed: in a loose one-column file, a delete that takes a key's lines out (`_legacyDropLines`: `tsvz delete`, `pop`, `popitem`, a handler, `TSVZedLite`, a `TSVZed` commit or rewrite) takes out only those lines. Where one of them set a reader's column count (the first keyed line, and under `--x-header H` with line 1 not H also the first keyed line after line 1, which a reader given H counts from) and the line that would come in its place has another cell count, the key of a later row that stays goes there with as many empty cells as the line had: a key whose line holds no value first, else one that no row with a value before the place names, never after a line 1 of one cell; a bare `#` on line 1 when the count stays. The CLI and a handler ask the width with the header given (`_ServeStore._dropKeys`, `_legacyDropKeys(xHeader=True)`). `_legacyMoved`, the move-up and the moved key's memory move are gone, and `_legacyDropLines` returns the lines alone.
- Why we had to change: 5.6 kept the count by moving the narrowest row up into the place. A moved row passes the key's earlier lines (dropped as superseded, which a strict reader that drops the later, narrower line still needed), the defaults lines and resets between (padded, dropped, or copied in 5.07's round), and lands on line 1, which a reader given a header skips. Each review round of 5.07 fixed the layout for one family of readers and found new shapes for the other; 5.07 shipped 5.6's delete. In the depth-4 sweep the stand-in leaves the command and 5.07's readers with no changed row (5.6: 320 cells), the 5.6, 5.5 and 3.39 readers with only the 5,235 gained rows that no layout avoids (5.6: 10,315), and readers given a header that line 1 isn't with 17,999 changed cells and nothing else (5.6: about 350,000 verdicts).
- Original design was wrong because: it kept the fact (the count) by moving a neighbour into its place, and a neighbour carries everything that depends on where it stands. Two families of readers count from two different lines, so a moved row is always in the wrong place for one of them.
- Lesson: when one fact that every reader takes from one place has to survive a removal, keep the place and change what it holds; moving a neighbour into it changes what every reader of the neighbour, and of the lines it passes, sees.

## 2026-11-08 TSVZ 5.09: a delete's commit is a delete, not a compaction
- Changed: a `TSVZed`'s commit of a one-column delete (`_snapshotForRewrite(commit=True)`) takes out only the deleted keys'
  lines, with their stand-ins, and compacts nothing: the bytes `tsvz delete`, a handler and `TSVZedLite` write. Comments,
  empty lines and superseded lines stay until a rewrite asked for or a scrub.
- Why we had to change: the commit rewrote through the general rewrite and so also compacted, at the store's own column
  count. In `id\tv\na\nb\t1\nb\t\t1\n`, a store given `id\tv\tw` reads one column from `a`; the compaction dropped `b\t1` as
  superseded there, and 3.39's strict reader given no header, which reads two columns from line 1 and takes only `b\t1`, lost
  `b` (2 + 2 cases at depth 3 of the delete sweep, 88 at depth 4). The other doors, which only drop lines, were right.
- Original design was wrong because: a delete in a one-column file has to be a rewrite, and the rewrite it borrowed brought
  its other job along. A compaction is a maintenance write the caller asks for (the 5.5 lesson); at a delete's commit
  nobody asked for one, and a compaction is right only for the reader whose count it is made at.
- Lesson: when one operation is carried out by another's machinery, it takes only its own effect from it; each of the
  machinery's other effects is a request of its own. A door that does more than the others is the one to check first.
- Reversed by 2026-11-08 TSVZ 5.10 (below): the commit compacts again, with a compaction right for every reader. The
  lesson stands only in part: a compaction was made right for one reader, and taking it out of the commit made files grow.

## 2026-11-08 TSVZ 5.10: a compaction keeps what every count the file is read at takes
- Changed: under a header that line 1 does not hold (line 1 a row to readers given no header, or another program's
  widening of the header), a compaction of a loose file (a `TSVZed` rewrite, a scrub, and again a one-column delete's
  commit) keeps every line that any of the readers takes: the caller's, which counts from the first keyed line after
  line 1, and the readers given no header and given line 1 for a header, which count from line 1 (a store that follows a
  widening is one of them); and, from the review rounds, a file read as one column also for the readers given defaults
  at their count (F1), and each of these readers again given no defaults, at the count it then reads at, where that
  count or its strictness differs (F3b, F9). Each reader's plan is made as before (`_legacyCompactPlan`); a line kept for one reader is
  kept as it is; a key's last line moves into its first line's place, or a dead key's line is emptied, only where every
  plan agrees; and a line kept for another reader brings along the deletion or the last line its own plan needs around
  it. A file with no header, or whose line 1 holds the header, compacts as in 5.9 but for the readers given none. A key's lines now also become one
  line when they are as wide as each other and each strict reader takes both or none of them (5.5 to 5.9: only when
  both strict readers took both). A `TSVZed` delete's commit compacts again, as in 5.8, now for every count.
- Why we had to change: three findings had one cause. W1: a store given `id\tv` on `id\tv\tw\nb\t1\nb\t\t1\nb\t1\n` (line 1
  widened by another program) reads three columns, as every reader given no header does, but its rewrite compacted at the
  count of the line after line 1 (two), where `b\t\t1` is superseded, and every strict reader given no header lost `b`
  (5.6 to 5.9). R2: a delete under a header whose stand-in sets the store's count to one, then a rewrite, the same (72
  tier-1 reader-cases in the store's doors, 396 after `tsvz delete`, at depth 4; 5.07 to 5.9). N2: 5.9 had cured the
  commit's loss of the same kind (Call 3 of the 5.08 design) by taking the compaction out of the commit, and a one-column
  file that a store updates and deletes in then kept every superseded line: 4,056 lines after 4,000 rounds, 80 s
  (quadratic), against 61 lines and 15 s in 5.8.
- Original design was wrong because: a compaction was made for one reader, the caller's, and `_legacyFileWidth` chose
  which count that was, though a file under a header line 1 does not hold is read at two counts by the programs that
  matter. 5.9's fix removed the step from the door where the loss showed instead of making the step right; the step was
  also what kept the file small.
  The first build of 5.10 made the same mistake once more inside one plan: it let a key's lines collapse when a strict
  reader at the plan's count took neither, and the fuzz found a reader at the defaults' count that took one of them
  (`\na\nc\tX\tX\tX\t2\nc\t1\n`, three-cell defaults: the plan read one column, the reader three, and lost `c`). The
  condition that holds at every count is that the two lines are as wide as each other.
  The review of 5.10 found the same mistake twice more, on the reader's arguments rather than its columns. F1: a file the
  one-column rule makes of one column was compacted for the readers at one column alone, though a reader given defaults of
  two cells or more reads it at their count (`a\nc\t1\nc\t5\t6\nc\t3\n`, defaults `[D, '', '']`: written as `a\nc\t1\nc\t3\n`, and `c` lost for every strict
  reader given them, 5.6 to 5.9 and 5.10's first builds). F3b: a strict reader given no defaults takes only the lines as wide as its count (3.39's)
  or at least as wide (5.5's), where the store's defaults, with a value in them, make every line taken (`id\na\t\nb\t\nb\t1\n`,
  `TSVZed(header='id', defaults=[D, 'P'])`, delete `a`: `b\t1` moved up into `b\t`'s place, and 3.39's strict reader lost `b`,
  in a rewrite in 5.4 to 5.9 and in a commit in 5.5 to 5.8; 5.10's first builds did the same). F9 (round 2): the reader given none was planned at the
  caller's count, which a store or scrub with no header takes from its defaults, where a reader given none reads at the
  file's own (`id\tv\tw\nb\t\t1\nb\t1\t2\nb\t1\n`, defaults `[D, 'P']`, a rewrite: `b` from `[b, 1, 2]` to `[b, '', 1]` for 13
  strict readers given none, 5.5 to 5.9 and 5.10's first builds). All three are readers of the compaction now: the defaults' count, and each
  reader again given none, at the count it then reads at.
- Lesson: when one file is read at more than one count (or by more than one rule), a maintenance step keeps what each of
  those readers takes, and changes a line only where all of them agree. A step found right for only one reader is made
  right for every reader, not taken out of the door where the loss showed: it may be what pays for something else. A
  condition checked at one count must be one that holds at every count a reader can take.

## 2026-11-09 TSVZ 5.11: a rule follows its premise to the doors where it holds, and an old reader is modelled as it is
- Changed: the stand-in rule's clause "no row with a value stands in after a line 1 of one cell" (Q3, 5.08) now applies
  only where the deleting program reads line 1 as a row (`tsvz --x-header H delete`, a handler); in a `TSVZed` or a
  `TSVZedLite(strict=False)` given H, a row with a value stands in (the user's answer to Q-A, 2026-11-08). The compaction
  models 3.39's defaults cell by cell (a `#_defaults_#` line cut to the count, filled from the defaults before it), where it
  kept one "strict or not" flag; it plans a `correctColumnNum` the caller gave as one more reader; a key's lines collapse
  when each strict reader takes the moved line where it read the key before; and a widening is refused when a key's only
  line 3.39's strict reader takes holds no value (Q-C).
- Why we had to change: in the store's doors the clause protected 3.39's strict reader at the cost of the deleting store's
  own view (`b` read `[b, 1, Q]` after the delete, and the store's next widening wrote it for everyone, but only in one
  order). The flag kept 3.39's strict reader lenient after a defaults line that made it strict again, and a scrub changed a
  cell for it. The count a caller gave was not planned, and the key order changed for the caller's own readers.
- Original design was wrong because: Q3 was decided for the command's door, where the deleting program reads line 1 as a
  row; the premise is false in a store given H, which counts from the line after line 1, and the rule was applied in every
  door all the same. The flag stood for a list of per-column values, and two states of the list that differ for the reader
  were one state of the flag. The plan listed the readers it could infer from the file and the header, not the one the
  caller named.
- Lesson: a rule bought with one reader's cost holds only where its premise holds; when the premise is about who the
  deleting program is, it is decided per door, from that door's own reading. Model an old reader's state as the reader
  keeps it (a list is not a flag), and plan every reader the caller names, not only those the file implies.

## 2026-11-09 TSVZ 5.12: a choice ranked by one invariant is checked against every invariant, and a reader joins a plan only where it can differ
- Changed: the stand-in for a deleted line that set a reader's count tries line 1's own key first (when its next line
  comes first after the place and is as wide as line 1), where 5.10 and 5.11 tried it last. The compaction plans the
  reader given no header and the caller's defaults at the defaults' count after a line 1 of one cell, under a header line
  1 does not hold, except where it reads every line as the caller's reader does (at the caller's count: a lone key on
  line 1; a bare `#_defaults_#` where no line with a value has another width, or the defaults hold none).
- Why we had to change: the candidates tried before line 1's key come first to a reader that counts from the place, so
  the key order changed for a reopened store and every loose reader given the header (`d\tX\nc\nd\t1\na\t1\n`, delete `c`
  under `d\tX\tz`: `a, d` where memory lists `d, a`), and where the stand-in key's later line is wider than the header,
  5.11's refused widening (Q-C) made that last. The reader given no
  header and the defaults was planned at line 1's one column only, so a line it takes could go: a cell changed for it, and
  after a bare `#_defaults_#` on line 1 a strict one lost a key.
- Original design was wrong because: the candidates were ranked by what each keeps of rows and cells; line 1's key, which
  keeps the order as well (for every reader but 3.39's strict one given a count of one, which gains its row, as the widened
  3.39 entry in docs/limitations.md says), was added later (5.10) and put after the others without asking whether it was safer than they
  are. The deferral's plan moved it before only one of them, and the other reordered the same way. The one-column rule's
  reader stood for "the reader given no header and the defaults", which reads at their count: one entry in the plan stood
  for two readers. The first build of the fix listed it also where it reads as the caller's reader does, and the copy was
  not free: the plans' agreement kept lines no reader needed (14 larger files in 36,000 fuzzed scrubs and rewrites) and
  took about a fifth more time.
- Lesson: rank candidates by every invariant a reader relies on (rows, cells and order); one that keeps them all goes
  first, even when it came later. Plan each reader at the count it reads at, and add a reader to a plan only where an exact
  test says it can read otherwise: a copy of one already planned costs time and keeps lines.

## 2026-11-09 TSVZ 5.13: shutdownEvent is a flag that holds no lock, and no lock another thread waits for is left to a Ctrl-C
- Changed: `TSVZed.shutdownEvent` is a `_Flag`, not a `threading.Event`: the same `is_set()` (and `isSet()`), `set()`,
  `clear()` and `wait()`, with the flag an attribute and each waiter asleep on a lock of its own that `set()` lets go of.
  The store's other signals (a job's done, `_wake`, `_workerDone`) are `_Flag`s too, and the serve writer (a
  `TSVZClient` without a handler, the CLI's one-shot commands, `tsvz serve`) hands its jobs over through a deque and a
  `_Flag` each, where it had one `Condition`. `_memLock` is an RLock that a thread lets go of when it finds itself
  holding it at the start of a section or before it waits for the writer thread. A `.tsvz` store's
  `commitAppendToFile()`, `clear()` and `reload()` run on its writer thread, as a loose store's always did, so no other
  thread takes `writeLock` while the store runs. `_pathLock()` lost its guard lock. 5.07's turning of 3.6's "release
  unlocked lock" `RuntimeError` back into a Ctrl-C is gone: nothing raises it now. The review of the first build added
  three changes: `_SectionLock`'s exit ignores a hold a signal handler already let go of; the 11 sections a main thread
  changes memory in are wrapped in `try`/`except BaseException: letGo(); raise`, so a caught Ctrl-C leaves no hold; and
  the exit lets go of a `.tsvz` store with nothing to write, as it did of a loose one (its commit notes its write).
- Why we had to change: after a Ctrl-C a program could hang at exit, its write done or not, until a second Ctrl-C
  (which abandons what is still queued). 5.12's suite showed it once: the Ctrl-C test hung about 1 run in 250 on 3.6.
  Looking for it found the common case: a Ctrl-C that ended a loop of `store[k] = v` hung the exit in 70 of 960 runs on
  3.14 and 4 of 960 on 3.6, and one that ended a loop of `.tsvz` writes and commits in 27 of 960 on 3.14. A program
  that caught the Ctrl-C and went on hung at its next commit, and a `TSVZClient`'s at its exit.
- Original design was wrong because: it took for granted that a `with` statement always lets go of its lock. In
  CPython a KeyboardInterrupt can be raised just after the lock is taken and before the block is set up (3.14), or
  after the block and before its exit runs (3.6; bpo-29988), and inside `threading.Event` and `Condition`, whose own
  code holds their lock across Python code. The store's threads were built so that the writer thread waits for locks
  that the main thread takes (the Events' and the Condition's, `_memLock`, a `.tsvz` store's `writeLock`) while the
  main thread waits for the writer. 5.07 met the symptom on 3.6 (`RuntimeError: release unlocked lock` out of
  `Condition.wait`) and turned it back into a Ctrl-C without asking what else a Ctrl-C at that point leaves behind.
  The first 5.13 build then took two more things for granted: that a thread which finds a hold at the start of a
  section is a Ctrl-C's (a signal handler that uses the store runs inside the section it interrupted, lets go of
  that section's hold, and the section's exit then raised: a commit or set handler died in 40 of 40 runs, a `SIGTERM`
  handler that closed and exited ended with status 1 in 14 of 40; 5.12 hung in the same cases), and that moving the
  `.tsvz` load to the writer thread cost the exit nothing (it let go of a store with nothing to write only for loose
  stores, so one Ctrl-C during a load waited for the whole load: 6.45 s on a 1.5M-row store, where 5.12 ended in 0.17 s).
  A third: letting go only at the start of the next section left a caught Ctrl-C's hold in place until the program next
  used the store (15 to 17 of 320 write loops on 3.6, 2 to 12 on 3.14), with other threads' sets and a loose store's
  appends held off.
- Lesson: in Python, a Ctrl-C can land between almost any two bytecodes of the main thread, even inside threading's
  own code, and skip a `with` statement's exit; never let another thread wait for a lock the main thread holds across
  Python code. Signal with a flag and a lock per waiter that only `set()` lets go of; hand writes to the thread that owns
  the file; where a lock must be shared, use one that knows its holder, and let the holder drop a hold it finds itself in
  where it can be in no section; let the method a Ctrl-C goes up through drop it too, and let the section's exit accept
  that a signal handler inside it dropped it first (a check of the hold before the release is not enough: the handler
  lands between the check and the release). Work moved to a thread that the exit waits for makes the exit wait for it:
  the exit has to tell a read, which it can leave, from a write, which it finishes. Find such places by raising the
  interrupt at every step of the code in turn, and test the operator's cases too (a Ctrl-C that ends a loop of writes, caught and not; one during a big load; a signal handler that
  uses the store), where the rates are highest. Sharpened in 5.15, when the step sweep went into the suite: step as a
  real signal can land. On 3.12+ that is `sys.monitoring`'s instruction events, which start at a frame's first
  instruction, where settrace's opcode events start late. Up to 3.11 it is settrace's `opcode` events, and only those:
  on 3.9 an opcode event right after a `line` event overwrote the line event's raise, the interrupt ran on, and the next
  C call failed with `SystemError` (CI's 3.9 job, red since 5.13). On 3.11+ the steps the exception table leaves out,
  `NOT_TAKEN` and `NOP`, are skipped: no signal is raised there, and a raise there skipped both the `with` statement's
  exit and the `except` clause, holds a real Ctrl-C never makes. And the sweep keeps no exception object: its traceback
  kept the cut write's open file, whose lock the next write then waited for, a hang no real program meets.

## 2026-11-10 TSVZ 5.15: a job whose waiter left is taken back if it has not begun, and a load stops
- Changed: when a Ctrl-C ends a thread's wait for the store's writer thread, a job the writer thread has not begun
  is taken back (it never runs; the rows it would have written stay queued for the next commit), a load under way
  stops at its next read and changes nothing, and a write under way still runs to its end. At exit nothing is taken
  back. A loose load stops because the waiter swaps the file its reader reads for a stand-in whose every read stops
  it; a `.tsvz` load checks a flag once a 1 MiB chunk. A `.tsvz` `clear()` empties memory inside its job, as it
  lists the queue, where it emptied memory in the calling thread before handing over the file's clear.
- Why we had to change: 5.13's rule was "a KeyboardInterrupt stops the wait, never the write". A `clear()` whose wait
  a Ctrl-C ended ran later all the same, after the rows the program set once it caught the Ctrl-C, and took them out
  of the file (a loose store's memory too; a `.tsvz` store's memory kept them): 63 of 199 steps of a loose `clear()`
  and 153 of 219 of a `.tsvz` one, on 3.14, left the program's next rows apart or gone. And a load nobody waited for
  any more kept the writer thread reading, sharing the interpreter with the main thread's shutdown: a Ctrl-C during a
  1.5M-row load took up to a second or two to end the program.
- Original design was wrong because: it treated two rules as one. "Do not cut a write part way" is about the file:
  a write begun is finished. "Do the write the caller gave up on" is a promise nobody asked for: the caller has
  already gone on, and anything it does next comes before the job, which then runs out of order. And a read whose
  only product is a copy for that caller is work for nobody once the caller left.
- Lesson: when a caller stops waiting, finish only what has begun; take back what has not, and stop work whose only
  product was for that caller (a read into a copy that is swapped in at its end). Stop it from the caller's side, by
  swapping what the work reads, not by a test in its inner loop, which every run pays for.

## 2026-11-10 TSVZ 5.15: a forked child's copy of a store is reset at the fork, by a hook
- Changed: in a child that `fork()` made, each open `TSVZed` drops the rows its parent had queued and gets new locks,
  in an at-fork hook that runs before any of the child's code (`os.register_at_fork` on 3.7+, a wrapper of
  `threading._after_fork` on 3.6). The child's `close()` and normal exit now write the rows it set, except where its
  parent held the file through `get_file_obj()` at the fork, or (3.6) no hook ran; there they write nothing and say so.
- Why we had to change: the child's commit wrote the parent's queued rows too, so they were written twice, and an
  older row could land after the parent's newer one, winning in the file while the parent's memory held the newer.
  Its close and exit wrote nothing at all. And a lock a parent's thread held at the fork (the writer thread holds
  `writeLock` through each commit's write and fsync) stays held in the child, where no thread will let go of it: a
  close or exit that writes would wait for ever on it.
- Original design was wrong because: it treated the child's copy as the store. The queue and the locks belong to the
  parent's threads, which go on in the parent and are not in the child. The first plan for the fix checked the pid at
  every write; that costs a system call per set on every program, for the rare one that forks, and still cannot free
  a lock a dead thread holds.
- Lesson: state a forked child copies from a parent that still owns it (queued work, locks, threads) is reset once,
  before the child's code runs, by the platform's at-fork hook, not by a check at every call. Where the child cannot
  know whether the parent waits for it (a parent holding the file while it waits for the child), it does nothing
  that could wait for the parent, and says what it left undone.
- Missed at first (the 5.15 final review): the mark of a rewrite under way (`_damaged`, set from the write's start until
  the file is on disk). A child forked inside a parent's rewrite took it, and its close wrote its fork-time memory over
  the parent's later rows, as memory "the only good copy". The file's state is the parent's too: list every field a
  write in progress sets, not only the queue and the locks.

## 2026-11-11 TSVZ 5.16: a forked child's store follows the file, whatever monitor_external_changes says
- Changed: in a child that `fork()` made, each `TSVZed`'s `monitor_external_changes` is `True` from the fork on (the
  fork hook, `_afterFork`), whatever the program gave: the child reads the file before a rewrite of its own (a
  one-column delete's or move's commit, `rewrite_on_exit`, a due `rewrite_interval`) and follows what the parent wrote.
  The parent keeps the value it was given.
- Why we had to change: 5.15 made a forked child's `close()` and normal exit write its rows. With monitoring off, a
  one-column delete or move commits by a rewrite that does not read the file first, so a child that deleted or moved a
  key wrote its memory as it was at the fork over the rows its parent set after it: the file ended with `a` alone where
  5.14 kept `a, b, p2` (5.14 lost them only at the child's explicit commit). 5.15 was worse than 5.14 there, found by
  the design check after its release. A child of a store dirty at the fork, with `rewrite_on_exit` or a due
  `rewrite_interval`, did the same at its exit (5.14 too).
- Original design was wrong because: `monitor_external_changes=False` says "no other process writes this file", and a
  fork makes that false: the parent goes on writing it. 5.15's hook reset what the parent's threads own (the queue, the
  locks, a rewrite under way) but kept a setting whose premise the fork broke, and the review rounds found the fork
  state one field at a time. A setting that assumes one writer belongs to the process that gave it, not to the object
  a fork copies.
- Lesson: at a fork, also reset in the child's copy every setting that assumes its process is the file's only writer
  (no monitoring, a rewrite at exit that does not read first): the parent is now another writer. Say so where the
  setting is documented, since the attribute reads otherwise in the child.

## 2026-11-11 TSVZ 5.17: a forked child keeps what it knows of the file and drops what it was doing
- Changed: in a child that `fork()` made, each `TSVZed` now also reads `rewrite_on_exit` `False` and `rewrite_interval`
  `0` from the fork on (as `monitor_external_changes` reads `True` since 5.16), and drops the parent's failed writes to
  try again, their reports and a refused rewrite's back-off. A child's close and exit only append, so a forked child
  no longer compacts the file at its exit unless it sets `rewrite_on_exit` again (the user accepted that cost, picking
  "Take H2 (Recommended)"). A child's own child learns of an ancestor's `get_file_obj()` hold too, and its warning names
  "an ancestor".
- Why we had to change: a child forked after its parent's rewrite failed part way took that rewrite to try again (and
  `rewrite_on_exit`): its close made the file again from its memory, and the parent, still damaged, took that for a
  change it could not merge and wrote over it, losing the child's row (the 5.15 re-review). Each of 5.15's review rounds
  had found one more field the fork hook should reset (`_damaged`, `dirty`, the monitoring setting); the design check
  found the next ones (`_failures`, the rewrite settings) and the grandchild's lost hold.
- Original design was wrong because: the hook reset a list of fields, one per finding, instead of applying a rule; and
  it copied the parent's hold into the child's "parent held" flag only, which the child's own hook then read as its
  own hold, so a grandchild saw none.
- Lesson: decide what a forked copy inherits by a rule, not a list: it keeps what it knows of the shared resource (its
  rows, what it last read of the file, the widths), and drops what the original was doing to it (its queue, its jobs, a
  write under way, failed writes to try again) and every setting that assumes one writer. Carry an ancestor's hold down
  every generation, not only to the first.

## 2026-11-11 TSVZ 5.17: a call made inside a store's own write, on the same thread, runs once that write ends
- Changed: a store with no writer thread (after `close()`, in a forked child) runs one job at a time in the calling
  thread (`_runHere`); a call that a signal handler (or a teeLogger) makes to that store inside such a job, on the same
  thread, is put off until the job ends and returns at once (`self`; `True` for `rewrite()`), where it used to wait for
  ever. A `move_to_end()` that has to follow the file first is put off whole, follow and move. The put-off calls are a
  local of the job's own frame (`_runJob`), not an attribute of the store, and the frame keeps the store's fork mark
  from when the job began (the 5.17 final review: the build had kept them on the store). They are drained from
  `_runHere`, once that frame is gone, only in the process the job began in, and not after a Ctrl-C (the 5.17
  re-review).
- Why we had to change: the job holds `writeLock`, a plain lock, through its write; the handler's commit, `reload()`,
  `clear()` or `rewrite()`, and a move that follows the file, took it again on the same thread and waited for ever
  (5.14 to 5.16: an approved known limitation for forked children and a deferral for closed stores).
- Original design was wrong because: the writer thread gives a store one job at a time, and a store without it ran its
  jobs as plain calls, so a call landing inside one ran inside it: on its lock, a wait for ever; between its locked
  steps, in the middle of its work, which the writer thread never allows. The build then kept the calls it put off on
  the store, and took the stack for exact: the final review found that another thread's call drained them, in the
  middle of the first thread's job (a move ahead of the follow it came after, which undid another writer's change), and
  that a process forked inside the job inherits the stack, so its own commit was taken for a nested call and put off for
  ever. The first fix drained inside the frame, and a call landing after the frame's last look was lost; the next
  drained from `_runHere`, and the re-review found two more holes: a process forked inside the job that returns from the
  handler drains its copy of the parent's line, and makes the parent's calls again (a put-off `clear()` emptied the file
  of what the parent wrote after it), and a Ctrl-C that cut the job just after it took the file lock ended it with the
  traceback still holding the locked file, so the put-off commit made while the Ctrl-C went up waited for ever for that
  lock.
- Lesson: code that serialises work by handing it to a thread must serialise it the same way when it runs the work
  itself. To tell a nested call (a signal handler, a callback) from a new one, ask the call stack: a "busy" flag or a
  lock's owner can be left set by a Ctrl-C, and would then put off every later call with nothing left to make it. The
  stack answers for this thread, and it is the whole story only while the process is the one the job began in: a forked
  process inherits it, so the frame also keeps a mark of the process (the store's fork mark) and the lookup compares
  it, and so does the drain. The mark is the fork hook's: an object the hook does not reach (a closed store) keeps the
  hole, and needs the hook. What the nested call leaves for later belongs to the frame that is waiting for it, not to
  the shared object: kept there, any thread can take it, and a frame that is gone takes it with it. The frame that
  holds it must not be the one that drains it, since a call landing after the frame's last look is lost: drain from
  the caller once the frame is gone. A resource is under its clean-up from the step that takes it: the write took its
  locked file, then ran one more check of the store's own outside the `try` that lets go of it, and its clean-up called
  `_unlockFile` before it closed the file, so a `SystemExit` (`sys.exit()`) or a Ctrl-C landing in either (a real signal
  is taken at a function's entry, as `_unattended()` is called, and at a call) left the file open and locked for as long
  as the exception's traceback lived, and the drain's commit, or a program's own `except SystemExit:` clause that commits
  again, waited for it for ever (the 5.17 round 2 review's N1; the README's handler hung in about 2% of real signals, and
  5.16 hung in a program's clause the same way). Round 2 fixed it where it showed, at the drain, for a Ctrl-C only
  (R1), and the same hang came back with `SystemExit`: the third round's design check found the leak older than 5.17 and
  removed it at its source: the `try` begins where the file is taken, and the file is closed whatever `_unlockFile` did
  (closing the descriptor drops its lock). Put-off work is still dropped after a Ctrl-C, not made in that `finally`: a
  cut can leave `writeLock` held (on Python 3.14, a signal between `with`'s enter and its block), and without the drop a
  Ctrl-C at 5 to 9 steps of a put-off call's sweep hung again. The plan named "a writeLock that knows its holder"; the
  lock is held only through each step of a job, so its owner says nothing between the steps, a holder a Ctrl-C left would
  read as a job under way, and the design check made `writeLock` an `RLock` and swept 5.16 with it: 619 of 1,060 steps
  still hung (the nested commit opens the file again, and waits for the file lock its own write holds). What is left is
  the approved limitation of a lock a cut write leaves held (Python 3.14: 0.4 to 0.6% of real signals), for which a lock
  that knows its holder, letting go of a hold found where the stack shows no job, is a candidate for 5.18, to be measured.

## 2026-11-13 TSVZ 5.18: a TSVZClient made before a fork connects anew in the child
- Changed: in a child that `fork()` made, each `TSVZClient` gets a new lock and drops its connection or local engine at
  the fork (`TSVZClient._afterFork`, from the fork hook `_storesAfterFork`, which walks a weak registry of clients,
  `_CLIENTS`). Its first request there connects anew, by the path a request cut by a Ctrl-C already takes: a
  connection of its own to the handler, or, with no handler, an engine of its own that reads the file afresh. The
  parent's connection and engine are dropped in the child, never closed there.
- Why we had to change: with no handler, the child's first write never returned: the local engine's writer thread was
  the parent's, not in the child. With a handler, the child sent its requests on the parent's connection, so the
  answers crossed: the parent's next read got the child's row (`['a', 'A']` for a get of `b`), a wrong result. A lock a
  parent thread held at the fork (the client's own, one request at a time) was held for ever in the child, so its first
  request waited for ever.
- Original design was wrong because: 5.15's fork hook reset each `TSVZed`, the object a program thinks of as the store,
  and stopped there. A client is another object that holds something of the process's own: a socket shared with the
  parent, an engine with its own thread, a lock. The entry's plan was to reset the engine's writer in the child and
  start its thread again; dropping the copy and connecting at the next use has fewer parts, needs no reset of the
  engine's insides and no thread start in the hook, and covers the connection and the lock too.
- Lesson: the fork hook reaches every kind of object that holds something of the process's own (a connection, an
  engine's thread, a lock), each kind registered in a weak registry the hook walks; one it cannot reach keeps the
  parent's, and a connection shared across the fork crosses the two processes' answers. Reset by dropping the copy and
  taking a path the object already has for a lost connection, not by restarting the parent's machinery in the child.
  On Python 3.6 the hook is called only in a process that has started a thread, so the module starts one.

## 2026-11-13 TSVZ 5.18: a TSVZedLite appends through its own descriptor only while the name still names the file it keeps
- Changed: a `TSVZedLite`'s `.tsvz` append opens the part for itself (so a Ctrl-C that cuts its clean-up cannot leave the
  file locked: the lock goes with that descriptor's close), and uses that descriptor only if `os.path.sameopenfile` says
  it is the file the Lite keeps open. Otherwise (the path names another file: after an `os.chdir()` away from a relative
  path, a rename, a removal or a replace; or the part cannot be opened: made read-only) it appends through the kept
  file, as 5.17 did. A set on a closed Lite raises `ValueError` with nothing written, as in 5.17.
- Why we had to change: the first 5.18 build appended through the path and read through the kept file. When the two
  parted, a set landed in another file (a new file with no header at the path) and the read of that key raised `KeyError`
  (strict) or returned `[]` or another key's row (non-strict); 5.17 worked in every such case. The simplest way to part
  them needs no other process: a relative path, then `os.chdir()`. A set on a closed Lite also wrote its row before it
  raised.
- Original design was wrong because: it gave the Lite two ideas of "its file" (a name for writes, a descriptor for
  reads) and assumed they stay one. A row's offset means something only in the file it was written to; an object that
  keeps a file open owns that file's identity, and a name can come to mean another file.
- Lesson: a second handle on a file an object already holds open is checked against that file (device and inode) before
  it is used, and the object's own handle takes over where the check fails. A path can come to name another file, and
  writes through one and reads through the other then disagree.

## 2026-11-14 TSVZ 5.18: a clean-up finds the file that holds the lock by an attribute read, not by a call or a record on the store
- Changed: `get_file_obj()` marks the file it locked (`_tsvzRaw = None` on it; a codec's writer or a text wrapper over it
  carries that file as its `_tsvzRaw`), and `release_file_obj()` reads the attribute before its clean-up, with no call.
  5.18's first rounds looked it up with `getattr()` inside the clean-up's `try`, the handed-out file standing in when
  the look was cut.
- Why we had to change: `getattr()` is a call, and from Python 3.11 a signal lands at a call. A Ctrl-C there left the
  clean-up the codec's writer as "the locked file": it unlocked, then closed the writer, which wrote its member after
  the unlock, at the hold's own offset, over the row a waiting one-shot append had just written and been told was saved
  (the 5.18 re-review's second round, with real processes). 5.17 made the same call before its `try`, and kept the lock
  there for ever.
- Original design was wrong because: the clean-up asked which object holds the lock with a step that can itself be cut,
  and then had to survive its own cut: a fallback, a second close, a set close order, each fix finding a new fault in
  the next round. The design check's other candidate, a record of the locked file on the store, ended the overwrite
  but made something else worse than 5.17: the store outlives the program's own variable, so a program ended by an
  uncaught Ctrl-C while it held the file no longer had the open file's buffer written as the interpreter ended (a
  `'wb'` hold left the store empty after 21 to 23 of 960 real Ctrl-Cs, where 5.17 lost none on Python 3.11 and 3.14).
- Lesson: a clean-up learns what it must release from something it can read with no call (an attribute set when the
  resource was taken), so no signal can cut the question; and a record of an open file on a longer-lived object keeps
  the interpreter from writing that file at exit, so the rows a dying program held are lost.

## 2026-12-04 TSVZ 5.19: an exception raised in a store's with block reaches the caller
- Changed: `TSVZed.__exit__` and `TSVZedLite.__exit__` close the store and return nothing, where they returned
  `self.close()`, the store. An exception raised inside `with TSVZed(...) as s:` or `with TSVZedLite(...) as s:`, a
  Ctrl-C and `sys.exit()` included, now reaches the caller; `close()` still returns the store. `TSVZClient.__exit__`
  already returned nothing.
- Why we had to change: Python drops an exception when `__exit__` returns a true value, and a store is true once it
  holds a row (a dict's length). So with a row in the store, a failure inside the block was dropped without a word and
  the program went on after the block as if nothing had failed; with an empty store it was raised. Found by 5.19's
  final review's second opinions, run on 5.18 and 5.19.
- Original design was wrong because: `__exit__` handed on `close()`'s return value for convenience, and that value's
  truth decided, by accident, whether a failure inside the block was kept.
- Lesson: `__exit__` returns a value only to drop an exception on purpose; a context manager that does not mean to
  returns nothing, never another method's result, whose truth would then decide.

## 2026-12-21 TSVZ 5.20: one rule names a key
- Changed: a requested key is named through `_keyNames`: the live key a reader
  makes of the key once it is written (`_keyAsRead`: the encoded cell, without the whitespace a reader takes off its end,
  decoded), else the key right-stripped, which is what a class's set stores. It covers `TSVZed` and `TSVZedLite` in any
  store, a `TSVZClient`'s `del` (in a `.tsvz` store its lookups and `pop` too), and the command line and a handler in a
  legacy file. A `TSVZClient`'s set, and in a legacy file its lookups and `pop`, always right-strip the key, as before. A
  `delete` by the command or a handler takes the first of the two only, and `tsvz set` writes its key as given. In a
  `.tsvz` store the command line's name is the spec's alone (§20.2.7). So, in a `.tsv` file of `a` and `a<LF>` (the third
  point holds in a `.tsvz` file too):
  - `tsvz get`, `has`, `pop` and `setdefault` name `a<LF>` for `'a\n'`; before, they named `a`.
  - a delete in a one-column file takes the named key's lines out; before, it took out both keys' lines.
  - a set through `TSVZedLite` or a `.tsvz` `TSVZed` updates `a<LF>`; before, it set `a`.

  Where only `a` is live, `tsvz delete` of `'a\n'` deletes nothing, as before at two columns (in a one-column file it
  deleted `a`). A `TSVZClient` of a `.tsvz` store given `'a\n'` where only `a` is live now reads, pops and deletes `a`, as
  the classes do; before, it found nothing, even right after its own set of `'a\n'`. A `TSVZClient` of a `.tsv` file
  deletes `a` there too, asking first which key it means; before, it did so in a one-column file only, so at two columns
  the row that its own set of `'a\n'` wrote stayed. `tsvz setdefault` of a missing `'a\n'` prints the row it wrote.
- Why we had to change: each command had its own short form of the rule, so a key that `keys` listed could be missed by
  `get`, popped as another key, or deleted together with it, and `for k in t: t[k] = v` added a row beside the one it meant.
- Original design was wrong because: `key.rstrip()` describes the reader's rule but is not it. A reader trims the encoded
  cell, where a line break is `<LF>`, so the two differ on keys such as those that end in a line break or the delimiter.
  Each caller then patched its own copy (the live key first, the line's key stripped too, no strip at all).
- What stays, since changing it would rename keys in programs that work today: a class's set still right-strips a key that
  is not live, and a `TSVZed` still reads `a<LF>` in a legacy file as `a`.
- Why a `TSVZClient`'s set stays outside the rule: only a look at the store tells whether `a<LF>` is live, and after a
  write to a compressed file that look reads all of it (0.2 to 0.4 s at 100,000 rows). A client that looked before each set
  would have taken minutes over a loop of a file's unstripped lines, the likely source of such keys, which means `a` anyway. Its `del`
  looks, or it would miss the row that its own set wrote.
- Lesson: every way in that takes a name asks one function, and that function asks the reader's own code (encode, read
  back) what the name is. A fallback kept for compatibility goes in that function too: in one caller, it is a second rule.
  A delete's fallback is for those whose set strips the key, the classes. `tsvz set` writes its key as given, so
  `tsvz delete` has none: run again, it would take a row nobody named. Where the rule costs a look at the store, only the
  call that would otherwise miss its own row looks, never every write; measure that look in a loop, on the slowest store.

## 2026-12-21 TSVZ 5.20: bulk input is read by the rule of the file it goes into
- Changed: `tsvz set FILE -` and `delete FILE -` on a legacy file read their lines as its reader reads the file's own: a
  line that begins with `#` is a comment, unless it begins with `#_defaults_#`. Before, any line whose first field was
  shaped like a marker (`#_checksum_sha256_#`) was a record, and `#_defaults_#x`, a row to a reader, was skipped.
- Why we had to change: the marker line went into the file as a comment, and one with more cells than the rows padded every
  row of the batch to its count, so a file read back wider than it was given.
- Original design was wrong because: the bulk parser was written for `.tsvz`, where markers exist, and the legacy branch
  shared its first test.
- Lesson: judge a line by the rule of the format it goes into, never by a sibling format's that shares the code.

## 2026-12-21 TSVZ 5.20: a set, delete, pop or move is one step
- Changed: a `TSVZed`'s set, `del`, `pop`, `popitem`, `move_to_end`, `setDefaults()` or marker changes memory and queues its
  line in one call of a C function. A Ctrl-C leaves it made or not made. A signal handler that uses a running store finds
  memory and the queue agreeing wherever it lands, and its own change is never undone, doubled or put out of order (a
  closed store's and a forked child's own writes: docs/limitations.md). `del` of a key
  that a handler's `clear()` took no longer raises `KeyError`, and `popitem()` and `move_to_end()` raise nothing else there
  (but for a move to the beginning that a handler keeps changing the store under: `RecursionError`).
  The `verbose` messages of a set and a delete are fewer, and come after the change. On Python 3.14 a set and a delete cost
  more (docs/upgrading.md, "Upgrading to 5.20").
- Why we had to change: memory and the queue changed one after the other under a lock. A caught Ctrl-C between the two left
  the key apart from the file. A signal handler that used the store there had to be let through the lock its own thread
  held, so the change made itself again afterwards (5.15): it wrote lines twice, lost a new key's place, and could itself be
  cut, by a second handler or a Ctrl-C.
- Original design was wrong because: a lock keeps other threads out, and nothing keeps out a signal handler or a
  KeyboardInterrupt, which run in the thread that holds it. Each release repaired one more place where one could land
  (5.13 the hold left behind, 5.15 the change undone), and the repair was more code to land in.
- What had to come with it: the change is computed before it is made, so it must not be made from something that is no longer
  so. The same call first looks whether anything it was computed from can have changed (the gate), and the change is computed
  again if so. Without that look, three seconds of sets beside `reload()` left 361 keys wrong. The second time it is computed
  with the lock held, where no other thread comes in between: computed again with the way open, as often as it took, a change
  that took longer than the writer thread's tick was never made (a logger of 30 ms a message, a row of 300,000 cells).
- Lesson: a repair after an interruption can itself be interrupted: make the change indivisible, check in the same step that
  what it was computed from still holds, and compute it again if not, where nothing can change it meanwhile: a retry with the
  way still open need never end.

## 2026-12-21 TSVZ 5.20: a read the program did not ask for keeps its '#' keys
- Changed: a `TSVZed` of a `.tsv`-family file keeps the `#` keys memory holds whenever it follows another process's change.
  `reload()` still drops them.
- Why we had to change: with nothing queued the store read only what was appended, and kept them; with a row queued it read
  the file whole, and lost them. The same program lost its key or not by the timing of another process's line.
- Original design was wrong because: the two ways to follow a change were taken for the same thing, and one of them was built
  from `reload()`, which means "make memory the file".
- Lesson: when one job has a fast way and a slow way, what a caller sees must not tell them apart; and what a program keeps
  only in memory leaves it only when the program asks.

## 2026-12-21 TSVZ 5.20: an idle store looks for another process's change less often
- Changed: a `TSVZed` with nothing to do waits one part in 6,000 of the time since it last had something to do (a row
  set, a call that runs on its writer thread, another process's change) between two looks at its file, never less than
  `append_check_delay` (10 ms), and never stretched past 10 of them or 0.1 s, where every look came one delay after the
  last. So a store that had something to do in the last minute looks as often as before (reading rows is not something to
  do), and one idle for ten minutes or more looks ten times a second. A queued row wakes the writer thread and is written
  when the tick was due at `append_check_delay`, as before.
- Why we had to change: an open store nobody used cost 3 to 4 ms of CPU a second, for ever; a server with nine of them
  spent 3.3% of a core on it.
- Original design was wrong because: one number, the writer thread's fixed tick, answered three questions: how late a row
  is written, how many rows go in one commit, and how often to look for another process's change. A set could not wake
  the thread, so the first answer set the cost of a store with no rows to write. Most of that cost was the wake itself,
  not the work done in it: a cheaper tick would have saved under half.
- Lesson: work a program hands over itself wakes the thread that does it; only what nothing can announce (another
  process's change) is polled for, and the poll slows down while it finds nothing. It slows down slowly, at a small share
  of the idle time, so a change is seen late by at most that share of the time the store had sat idle (or one delay, where
  that is longer). Measure the empty wake before making the work in it cheaper. A waker tests one plain attribute, and the
  waiter's longer wait still ends by itself, so a wake lost to a Ctrl-C costs a delay, never a hang.

## 2026-12-21 TSVZ 5.20: an idle .tsvz store makes up for the look it put off before it writes
- Changed: when a row or a job ends an idle wait, the writer thread of a `.tsvz` store first looks for a part that another
  process has begun, and reads it, and then writes. Any other change it reads after it has written, as in its regular tick.
- Why we had to change: another program can begin a higher part (spec §17) beside an open store, and a row that goes to the part
  below it loses to its row for the key. In 5.19 the next look, 10 ms later at most, had the part read before most rows came.
  5.20's idle store looks every 0.1 s: of 480 rows set within 0.1 s of such a part, 236 were lost with the longer waits alone
  and 32 in 5.19; none now. A store in use is as in 5.19.
- Original design was wrong because: the longer wait counted only the looks it saved, not what the next write takes from them:
  the part to write to.
- What was built first and taken out: each commit asked for the highest part itself. A listing at every commit cost a third to
  half of a core beside 10,000 to 30,000 other files (5.19: 4%). Asking only when the directory's time had moved cost nothing,
  but whoever listed then had to note that time, and it was noted too soon (a row below the new part) or not at all (18 to 50%
  of a core again): three reviews in a row found something in this part. A shorter form, a look that moves the commits to the
  new part at once, stopped a store in use where that part cannot be written; 5.19 goes on in the older one. Who begins such a
  part was weighed last: neither TSVZ nor tsvz-rs does, and no program that does is known.
- Lesson: before mending a case, ask who brings it about: that sets what the mend may cost. Where a poll is made slower, make up
  for the looks it left out once, as the longer wait ends and before what ended it runs, not with a question at every
  write: the question needs a remembered answer, and each rule for remembering it is a new way to be wrong.

## 2026-12-22 TSVZ 5.20: mapToFile() and hardMapToFile() take in what another process appended before they write
- Changed: both look at the file under the lock they write under, and take in the rows another process appended since the
  store last read it; a key the program has changed since then, queued or not, keeps the program's row. They wrote memory
  over those rows, with the warning "Overwriting external changes" and a deletion line for each row memory had not read.
  Any other change of the file (replaced, compacted, emptied, cut short, damaged, another header), and any change at all
  with `monitor_external_changes=False`, is still written over with that warning. Where a row another process appended for
  a key the program has changed differs from the program's, a warning of the same form says for how many keys: the first
  builds said nothing there, where 5.19 had warned.
- Why we had to change: the calls README names for compacting a file deleted other writers' rows. Beside an appender, 20
  calls a second lost 733 of 4,068 rows; after `close()`, or in an exit handler, any row added since the store stopped was
  lost; and a store that looks less often while idle would have lost more.
- Original design was wrong because: 3.39's `mapToFile()` meant "memory to the file", for a store that was its file's only
  writer. The writer thread's look every 10 ms then hid most of the loss, so the write was only as right as the last look
  was fresh.
- Lesson: a write that replaces everything looks at what it replaces, when it writes and under the lock it writes under. A
  regular look is for showing changes, never what keeps a write from deleting them: then a longer interval costs
  freshness, not rows this write deletes. It takes in only what can be added to memory, compared with what the file said
  before: reading the file whole in its place (this change's first form) dropped what memory alone held, a row changed in
  place or set while `memoryOnly` was on, which is what a program calls these two to save. Where the look itself fails, a
  call that asks for the write keeps doing it, with a warning, or the program has no way left to save its rows.

## 2026-12-22 TSVZ 5.20: a lock's take is recorded in the C call that makes it
- Changed: every write and read of the file by a `TSVZed`, and `get_file_obj()`, takes `writeLock` inside the `try` that lets
  go of it, by `took.extend(map(lock.acquire, (True,)))`: `took` holds an item exactly when the lock was taken. One method
  (`_underWriteLock`) does it for all but `get_file_obj()`, which returns with the lock held; up to Python 3.9 that method
  keeps the `with` statement. No API changes.
- Why we had to change: at `with lock:` (Python 3.14), and at `lock.acquire()` followed by a note of it (every version), a
  signal's exception could land after the take and before the block or the note. The lock was then held for ever: 28 to 46 of
  8,000 real signals in the commit loop of a store that writes in the main thread, and 2 to 15 of 960 caught Ctrl-Cs around
  `get_file_obj()` in a running one. Two entries of docs/limitations.md planned a lock that knows its holder for it.
- Original design was wrong because: it took "no `try` can tell a lock it took from one it never got" for the end of the
  matter. That is true of an `except` clause, which only sees the exception, and not of a record made in the same C call.
- Lesson: where a signal handler or a Ctrl-C can land between a take and the note of it, make both in one C call
  (`list.extend(map(take, ...))`) inside the `try` whose `finally` reads the note. Look for that before building a lock with
  an owner, or moving the work to another thread. Where a signal can land differs between interpreter versions, so the
  same code is measured on each: up to Python 3.9 one lands between any two steps, and this `finally` hung 23 of 8,000 where
  the `with` hung 6.

## 2026-12-22 TSVZ 5.20: a closed store says what it does not write, and no message ends a write
- Changed: a second `close()`, the program's exit and the end of a closed `TSVZed` say once, as a warning, how many changes
  made after `close()` are not in the file and which call writes them; they were dropped without a word. A message that neither
  stderr nor stdout takes is dropped; its error came out of the call that said it.
- Why we had to change: a row set after `close()` was lost in silence. In a program that had closed its streams (a daemon), the
  first message of a `verbose=True` store ended its write, then its writer thread, and no later row reached the file.
- Original design was wrong because: "a closed store does nothing" was right for the file and wrong for the reader of the
  program; and a message was code like any other, so its failure was the failure of the work around it.
- Lesson: a call that will not write what it holds says so once, with what would. Writing it there was no better: a loop that
  empties a closed store in memory would have emptied its file. Telling about a piece of work is never part of the work: when
  no one can be told, the work goes on.

## 2026-12-22 TSVZ 5.20: a store of a relative path stays with its file after an os.chdir()
- Changed: a `TSVZed`, a `TSVZedLite` (its `switchFile()` too) and a `TSVZClient` that are given a relative path keep,
  beside the name, the path of the directory it was given in and that directory's identity (its device and inode).
  While the program is in that directory they use the name as given, as 5.19 did; from anywhere else, the name behind the
  directory's path. Messages, `repr()`, `str()` and a `TSVZedLite`'s pickle say the same: the name as given, and the
  absolute path once the program has left. On Windows every path goes through `os.path.abspath()`, once.
- Why we had to change: each open used the path as given, so after an `os.chdir()` the store went on in another
  directory. A `.tsv` `TSVZed` wrote a whole new file there and the first file kept only the rows written before; a
  `.tsvz` `TSVZed` and a client put the later rows in a new file there, and the client no longer found the earlier ones.
  A `TSVZedLite`'s `reload()` and `clear_file()` went there too (a compressed one's sets as well; a plain one's stayed
  in the file it held open). A client whose connection ended after the `chdir()` no longer found its handler either.
  Nothing said so.
- Original design was wrong because: a relative path means something only together with a working directory, which is
  the process's and changes under the object. The store kept half of its file's name.
- Not an absolute path from the open on, as the first builds of this had it. While the program is in the directory the
  system resolves the given name in one step, so a rename of the directory, or a `setuid()` or `chroot()` after which its
  path cannot be followed, changes nothing. A path put in the name's place goes stale there: rows were lost, or written
  into another directory made at the old name, and a `.tsvz` clear could empty another store that had taken it. Taking
  the path again at each use left the moments inside a read, a clear and a write, one fix each.
- Not `os.path.abspath()`: it takes a `..` out with the symbolic link before it, by the text, where the system goes to
  the parent of the link's target, so `link/../f` would name another file than the one the store was opened on. The name
  stays whole behind the directory. Where the directory has no path at the open (removed), the name is kept alone, as
  in 5.19.
- Once the file stays put, a read that went elsewhere is worse than before: the view is another file's and the writes
  are this one's. So a `.tsvz` read asks for the path anew each time it is made, and is made again when that changed, in
  the loop that already reads a changing store again. That loop saw a cut only when a part it had listed was gone, and
  then read again by the same name; a compare put around it, in three places, missed the reads that raised and those cut
  away and back.
- Left: another thread's `os.chdir()` between the look at the working directory and the open, and a directory renamed
  once the program has left it (docs/limitations.md).
- Lesson: change only the case that was wrong. Where the name as given was right, go on using it, and keep what the
  other case needs (the directory's path, and its identity to tell the two apart) beside it, not in its place. A new
  reason to do something again belongs in the loop that already does it again, not in one around it.

## 2026-12-22 TSVZ 5.20: release_file_obj() raises for a text hold whose write or sync fails
- Changed: `release_file_obj()` of a file held as text, a compressed store's too, raises the `OSError` of a write or a sync
  that fails, after it has let go of the file and `writeLock`. 5.19 raised for some failed writes and only reported the
  others, a compressed file's hold among them. A hold of bytes, and a file the program closed itself, are still only
  reported.
- Why we had to change: the call returned normally after "Failed to release file", so a program that relies on the
  exception took rows for written that were not on disk.
- Original design was wrong because: the call reported whatever failed and returned; and the first 5.20 builds asked the
  locked file whether the hold was text, which under a codec's writer is the binary file.
- Lesson: decide what a failed call owes its caller by what the caller holds, not by the object underneath: under a
  wrapper the two are of different kinds.

## 2026-12-23 TSVZ 5.21: a stopping handler ends its connections last
- Changed: a `tsvz serve` that stops finishes the requests it has taken, writes its queue, removes its pointer file, closes its
  listener, and ends the open connections, in that order. A request that comes after it began to stop is not taken. The stop
  lasts as long as a `scrub` under way does; once it has said that it waits, a Ctrl-C ends it, with exit status 1. A
  `stop` is noted before its flush: a handler that cannot make its writes durable (a store made read-only) stops all the same
  and answers status 1, which `tsvz stop` says (5.20: the connection ended and the handler served on).
- Why we had to change: 5.20 closed the listener and cut the connections first, and wrote its queue after that. A client that
  found its connection ended went on with the files, and the handler's queue then put an older set of its on top of its newest
  (21 of 40 stops of a handler paused for 0.3 s there). And the process ended over a `scrub` or `clear` that a connection's thread
  still ran, with exit status 0 and no message: 255 to 1,987 of 4,000 rows lost in 3 of 5 stops.
- Original design was wrong because: the stop's order was written for the handler (take nothing more, then tidy up), and the end
  of a connection is an answer to the client: it says that the files are its own again. And daemon threads were let die with the
  process, though one of them could be in the middle of rewriting the store.
- Each request is counted at the one place where all are taken, and the stop waits for that count, not for the store's lock: the
  lock would let a request in that waited for it, and an answer not yet sent, or a row put back, holds none.
- A signal is noted and no longer raised while the handler serves: raised, it could be swallowed where it landed, and a second one
  (`timeout` and shells send two) could land in the stop itself. The accept loop looks every 0.2 s, and the idle time is looked at
  there too, so nothing is taken between the look and the stop.
- Lesson: the end of a connection tells the client that the server is done with its work: make it the last step, after everything
  that work leaves is where the client will look next. A stop waits for the work itself, however long, says so, and lets a person
  who is told what it costs end the wait.

## 2026-12-23 TSVZ 5.21: a popped row nobody got goes back
- Changed: where the answer to a `pop` or `popitem` cannot be sent, the handler sets the row again unless its key was set since;
  where `tsvz pop` or `popitem` cannot print the row, the command does so, through the handler or on the files. A `TSVZClient`
  whose request a Ctrl-C cuts closes its connection at once, so that the handler sees it.
- Why we had to change: the row was deleted before its answer went out, so a client that went away while it waited, a closed pipe
  or a full disk lost it, and nothing said which row.
- Original design was wrong because: an answer that cannot be sent was treated as an answer nobody needs. That of a pop is the
  only copy of what it took.
- Not an acknowledgement by the client: it was measured, and it needs a new exchange in every tool, turns some losses into rows
  given twice, and a program killed just after its pop has lost the row all the same.
- Lesson: an operation that hands over the only copy of something puts it back when the handing over fails, at every step where
  that can be seen; say what a kill can still cost, and name the way that loses nothing.

## 2026-12-23 TSVZ 5.21: a request whose handler goes away
- Changed: a `set`, `append` or `delete` that got no answer (a `tsvz` command's or a `TSVZClient`'s) waits until that handler is
  gone, its pointer file no longer naming it or no process holding the file's lock, 30 s at most, and is made again: a command's
  on the files, a `TSVZClient`'s through a new handler or on the files. A command that only reads uses the files at once.
  (A client's request whose `timeout` ran out is sent again once, at once.) `pop`, `popitem`, `setdefault`, `clear`, `scrub`
  and, in a `.tsvz` store, the `delete` of a key that ends in whitespace are not made again, nor is a `set -` with a marker
  line in it (made twice, the marker binds the rows before it too), nor a request whose handler is
  still there after the 30 s: they may or may not have been applied (`TSVZClient.clear()` was made again in 5.20). A
  `TSVZClient` also makes again what a stopping handler answers that it takes no more, and raises `ConnectionError` where 5.20
  raised the private `_ServeLost`. `tsvz stop` waits for the requests under way; where the server is still there 30 s after it
  answered (5.20: 10 s, then exit 0), or left its pointer file, as one does that was killed or whose wait a Ctrl-C ended, it
  says so and exits 1.
- Why we had to change: the stop's new order keeps the listener open until the queue is written, so a command that came meanwhile
  would have exited 1 where 5.20 used the files; and tsvz-rs's handler hangs up on every connection while it stops: a
  `TSVZClient` raised `_ServeLost` in 60 of 60 such stops. A first build made a write again where a connection reset said that
  the request was never read: the reset is Linux's, and pops queued during a stop, released together, could take the same row
  off the files.
- Original design was wrong because: every lost connection was answered alike, and whether the handler was gone was taken from
  the connection, not from what says it: the pointer file and its lock.
- Lesson: after a lost connection, make again only what may be made twice, and only once the server that had it is gone, which
  its name and its lock tell; say of everything else that it may or may not have been done.

## 2026-12-23 TSVZ 5.21: a fallback names the failure it is for
- Changed: `openFileAsCompressed()` raises the error of an open that fails, where it went on with the plain file after any
  error. The plain file still stands in for `r+`, and in a read for a codec this Python lacks, unless the file begins as the
  codec's do. An `a+` or `w+` mode, which bz2, xz and zstd refuse, raises too. A decompressor's lack of memory is raised as
  `MemoryError` by every read of a compressed file, where it counted as a corrupt member (zlib and zstd report a failed
  allocation of their own as their codec's error).
- Why we had to change: after one open that failed (no descriptor free) and a good one, a read gave the compressed bytes as
  rows, `scrubTabularFile` wrote them over the file, and a write put plain bytes into it. A row written in an `a+` mode on
  `.bz2`, `.xz` or `.zst` was read by no one, nor was any appended after it. A `TSVZed` short of memory read fewer rows of a
  `.tsv.gz` file, and wrote that over it.
- Original design was wrong because: `except Exception` gave one failure's answer (no codec here) to every failure, and
  whatever a decompressor raised was read as a statement about the file's bytes.
- Lesson: a fallback names the failure it is for. A catch-all around it turns every other failure into that one's answer.

## 2026-12-23 TSVZ 5.21: a look that fails changes nothing
- Changed: where an open `.tsvz` `TSVZed` has no file descriptor or memory free, or cannot read its file (of several parts,
  the last one, which appends go to), memory stays as it was. The store says so once and reads again after a second, then up
  to a minute apart, though nothing has changed since; a `reload()` raises, as a `.tsv` store's does. A handler, or a client
  without one, answers with what it could read (status 1) and reads again at the next request. A store that always has a row
  queued reads other processes' changes too, for about a tenth of its time. In a compressed `.tsv` file an I/O error, or no
  memory, is no longer taken for damage: the read raises, as in a plain one.
- Why we had to change: with no descriptor free as another process's change was read, the part was skipped and the change
  noted as read, so a running store showed no row at all until its file changed again. A store whose rows came
  faster than its disk syncs always had one queued, which it took for writes that fail, so it never read again. And a row
  that a writer without the lock (`echo >> s.tsvz`) appended during a commit was noted as the store's own, and not read.
- Original design was wrong because: "I could not look" was given one of the answers a look can have: `os.path.isfile()` says
  False, a listing that failed was an empty one, a part that did not open held nothing, a queue that is not empty meant
  that writes fail. And the change was marked as seen before anyone knew whether it had been.
- Which errors count: only "not there" (`ENOENT`, `ENOTDIR`) says something of the file, and only the process's own
  (`EMFILE`, `ENFILE`, `ENOMEM`) say nothing of any file. Every other is that part's, whether it passes (`ESTALE`, `EACCES`
  for a ticket that ran out) or not (a permission, a bad sector): a list of those that pass would never be complete. What
  is done depends on where it lands, not on which error it is. Without the last part there is nothing to follow, so memory
  stays; an older one, or a directory that cannot be listed, is left to what 5.20 did (the others are followed; the named
  file is taken alone). Two builds did more for those: one kept memory for any part, and then followed none of them when one
  stayed unreadable; the next read an older part again and kept the parts it knew, and each door that did not ask for them
  gave another answer. No program is known to begin a second part, so nobody had the case that all of it was for. Both also
  took parts for missing wherever the directory could not be listed: of a store of one file in such a directory every
  `tsvz read` exited 1, and `pop`, `scrub` and `clear` refused.
- Lesson: "could not look" is an answer of its own. It never stands for "nothing there", nor a full queue for "writes fail":
  keep what is known, look again later, and note a look as made only once it was.

## 2026-12-23 TSVZ 5.21: an empty .tsvz file is a store nobody has begun
- Changed: whoever first writes to a `.tsvz` file that holds nothing writes the header and the defaults it was given before its
  rows, under the append lock: a `TSVZed` (a closed one's and a forked child's too), a `TSVZedLite`, a handler given
  `--x-header`, `tsvz set` (the header only), `appendTabularFile`. Making a missing file is that same append with no rows. A reader takes such a
  file for an empty store with the header it was given; a strict one raised "Header mismatch". No open, read or look writes
  to such a file.
- Why we had to change: a file that was removed or emptied beside an open store came back with the next row alone, and a
  strict open of it then raised over the store's own file. `touch s.tsvz` did the same, and so did two programs that made
  the store at the same moment: one found the file the other had made and not yet written its header to.
- Original design was wrong because: the header was the maker's to write, in a step of its own without the lock, so "the file
  is there" was taken for "the store has been begun". A file can be there without that in three ways: another program made
  it, emptied it, or is just making it.
- A prototype also had an open begin a file that it found empty. That put a header into a file another program had
  truncated and was about to fill, which its text then half overwrote, needed a rule for which opens may write, and one
  look more at each open. Reading the empty file as what it is needs none of it, and is what a `.tsv` file's readers
  already did (README, L9).
- Lesson: that a file exists says nothing of whether it was begun. Who finds it empty under the write lock begins it, and
  making it is that same write; until then every reader reads an empty store, and says nothing is wrong.

## 2026-12-23 TSVZ 5.21: a Lite's reload() holds the file that is there
- Changed: `TSVZedLite.reload()`, and `clear()` of a `.tsv` one, open the file the path names where it is another than the one
  held, and close the old file object. They raise `OSError` where that file cannot be opened for writing. What was read ahead is
  dropped. Where the later parts of a `.tsvz` store cannot be listed, `reload()` changes nothing and says so.
- Why we had to change: after `mv` or an editor put another file in its place, the next set went into the removed file and was
  lost, and a get raised `KeyError`; after a rewrite in place a get could use the bytes read before it.
- Original design was wrong because: `reload()` read the index anew by the path and kept the file object it had opened before.
- Lesson: what is read again by name must be held again by name: offsets into a new file mean nothing in the old one.

## 2026-12-23 TSVZ 5.22: a store that cannot be read is not an empty one
- Changed: where a `.tsvz` store (of several parts, the last one) cannot be read, or no file descriptor or memory is free,
  opening it with `TSVZed` or `TSVZedLite`, and `readTabularFile()`, `scrubTabularFile()` and `clearTabularFile()`, raise that
  `OSError`, whatever `strict` is, as they do for a `.tsv` file. For a part in a codec this Python lacks they raise
  `ImportError` (spec §16.5). In a directory that may not be entered, every one of them, and `appendTabularFile()`, raises
  `PermissionError`, for a `.tsv` file too, and at a link loop its `OSError` (with `strict=True`: `FileNotFoundError` before). The rows read before the error are in the
  `taskDic` the caller gave. `tsvz` and a handler print or send what they could read, with status 1, as before; but a delete or a pop of
  theirs in a `.tsv` file fails where its column count cannot be read: taken for unknown, it made the deletion a line, which is a row in
  a file of one column. A look by name that fails is not that yet (on Windows any does while another program appends): the count is
  looked at again through the file they lock.
- Why we had to change: `readTabularFile()` gave `{}`, with a line on stderr, for a `.tsvz` store the user may not read; with
  `strict=False`, in a directory the user may not enter, it gave `{}` and `appendTabularFile()` dropped its row, both without a
  word. A program that sets what it finds missing then writes its first values over the store's. A `TSVZed` read the store again a
  second later, but never with `monitor_external_changes=False`.
- Original design was wrong because: 5.21's rule, that a look which fails keeps what is known, was given to running stores
  alone. A first look has nothing to keep, so its answer was made up: no rows.
- Left as it was: an older part of several that cannot be read for an I/O or permission error is left out with a warning, and
  where the directory cannot be listed the named file is the store (most stores are one file).
- Lesson: where a look that fails has no older view to keep, it raises. "Empty" and "not there" are answers a program acts on.

## 2026-12-23 TSVZ 5.22: a Lite takes over a read once all of it worked
- Changed: `TSVZedLite.reload()` (and `load()`, now the same) reads into a new index and opens the file it is of; only then do
  the two take the old ones' place, with what says how the rows read. Where any of it fails it raises, and the Lite goes on
  as it was: so too where the file is gone and may not be made, as at an open (a compressed `.tsv`-family file apart, which both take for
  an empty one with `strict` off), and where the parts of a store of several
  cannot be listed (5.21 warned and returned). `clear()` empties the index only once the file is cleared, and `clear_file()` of
  a `.tsv` file, which left it with the old offsets, is the same now. Where the read after a clear, a one-column delete or a
  switch fails, the Lite has no row and a closed file, so a set raises. `switchFile()` takes its two arguments before it reads,
  not after. `load()` added the file's rows to the index. As an open does, `reload()` now takes the column count the file has, writes the defaults given to
  a file without them, and opens a closed Lite's file again.
- Why we had to change: the index was emptied before the read, so a read that failed left fewer rows, or none; a file put in
  its place that could not be opened for writing left the new index over the old file, where a get raised `KeyError`; a compressed
  part begun after a plain one left the plain file open, where a set was lost, and a plain one begun after a compressed one made a
  get raise `AttributeError`.
- Original design was wrong because: the index, the file and the marker state are one view of one file, and were changed one
  by one, each with its own rule for when.
- Lesson: state that has a meaning only together is read together and taken over together, after the last step that can fail.

## 2026-12-23 TSVZ 5.22: a hold for reading takes the reader's lock
- Changed: `get_file_obj('rb')` and `('r')` take the READ lock, as a reader does. Other processes' reads go on meanwhile, on Linux
  their appends too, until a rewrite waits. On Windows it is the one lock there is, which keeps both out, as before. `release_file_obj()` of such a hold notes
  nothing of the file, so what was appended meanwhile is read.
- Why we had to change: on Linux they returned None ("Failed to open file ...: Bad file descriptor") for every store since 5.0:
  an exclusive lock needs a descriptor open for writing. 3.39 to 4.9 printed the same and handed the file out, not locked.
- Original design was wrong because: one lock was asked for whatever the mode, and a release took the file's time for the
  hold's own whatever the hold could have written.
- Lesson: ask for no stronger lock than the handle is open for, and let the end of a hold that could not write note nothing as its
  own.

## 2026-12-23 TSVZ 5.22: a follower compares all it has read
- Changed: a handler, and a `TSVZClient` without one, that finds another program's write in a file that is not compressed compares
  every byte it has read of it (a SHA-256, as for a compressed file since 5.21) before it reads on; after its own writes it
  compares nothing. Spec §18.6 gave the identity, the size and the last bytes as the check to make. While it takes in what was
  appended it counts as not read, so a Ctrl-C that the program catches there makes it read the file again. `tsvz` and a handler
  report a store in a directory they may not enter as that error, where they said "no such store".
- Why we had to change: another program set an early row to a value of the same length, rewrote the file in place and appended
  a row. The last 64 bytes were the same and the file longer, so the handler went on with the old value, for good: in 20 of 20
  forced rounds on `.tsv`, `.csv` and `.tsvz`.
- Original design was wrong because: it took "longer, and its last bytes are there" for "appended to". No mark that another
  program leaves on a file (inode, size, times, any part of its bytes) says that the rest of it is as it was. What a store does itself
  under the lock it does know: the file's stamps just before and after its own append.
- What it costs: about 0.45 ms per MB, at the first look after each write of another program. A limit on how often it compares
  would keep a wrong value for that long; a memory map saved nothing that could be measured, and a file cut short while it is
  mapped kills the process.
- Lesson: a reader that goes on from what it read before compares all of that, or knows from its own writes under the lock that
  nobody else wrote.

## 2026-12-23 TSVZ 5.22: a pop is one step on the files too
- Changed: `pop`, `popitem` and `setdefault` of `tsvz`, a `TSVZClient` and a handler take the store's append lock (a `pop` or
  `popitem` in a file of one column the rewrite lock), follow what was appended since the last look, decide again, and write, all under it. In 5.21 they
  were one step only between the requests of one handler, and the spec (§20.2.5) asked no more. Another client's request
  waits while a pop is written, where a `set` was acknowledged.
- Why we had to change: workers that go on after a server stops work on the files, and stay there when a server starts again.
  Four of them were given 3,931 of 4,500 rows twice.
- Original design was wrong because: it read, decided, and only then took the lock that it wrote under. What was
  decided was of a file that others had changed since.
- A trial wrote only where the file was as the pop had read it, and else tried again. Beside a program that appends all the
  time, on a file that takes longer to compare than the next row takes to come, that need never end. Under the lock the
  file stands still, so one more look is enough; only a file that changed in another way than by appends (rewritten, replaced, a new
  part) is read whole, first without the lock and, where it changes so again, under it (with `lockf`, and on Windows, without it until
  it held still: there it may not be opened again under the lock).
- The locked step runs on the store's writer thread, as the appends of a set and of a delete do (a delete in a file of one column, a
  rewrite, still runs in the caller's thread, where a signal handler that sets a row can hang, as in 5.21). Run in the caller's thread it hung a program
  whose signal handler set a row: the handler waited for the writer thread, that one for the lock, and the lock for the pop that the
  handler had interrupted; and every other program that appends waited with it.
- Lesson: decide under the lock you write under. Look again there and decide again; do not try until nothing moved.

## 2026-12-23 TSVZ 5.23: a read that failed is not a missing key
- Changed: every read of a `TSVZClient` (`in`, `get`, `[]`, `len`, `keys`, `values`, `items`, iteration, `setdefault(key)`) raises
  `OSError` where the store could not be read: whenever the server, or its own engine, answers status 1 with anything but
  `no such store`. The protocol is as it was (both tools' servers send that status and those words already), and so are `tsvz read` and
  `tsvz get`, which print what could be read and exit 1. The error names the store, a write's too. The engine reads a store again
  at the next request after any error that may pass while nothing of the files shows it, of an older part too (tsvz-rs's rule).
- Why we had to change: with no file descriptor free, an I/O error or no permission, `k in c` was False and `c.get(k)` None, with a
  line on stderr, and a program that then set a first value wrote it over the stored row. 5.22 had just ended the same in
  `TSVZed`, `TSVZedLite` and `readTabularFile()`.
- Original design was wrong because: the client took the command's contract (print what can be read, and say so in the exit status)
  and dropped the status: a mapping has no place for one but an exception.
- A missing store goes on holding no key: there the store was asked and answered. Damage that is read around goes on answering, as
  every reader does; under `#_on_corruption_#` `stop` the spec (§4.10) calls the read failed, so it raises.
- Of a part before the last, an error that ends with a change of the file, its mode's too (no permission, a part that is gone), is not
  looked at again before that change: a 5.21 build that read the store at every request for it was taken back then. A store of one
  part that may not be read is looked at again at every request.
- Lesson: an answer that a program acts on ("not there") is given only where the store was asked and answered; a look that failed is
  said as an error, and asked again next time.

## 2026-12-23 TSVZ 5.23: only a file is a part
- Changed: a name with a part's form (`s.tsvz.d`) is a part only where a regular file is there, or a symbolic link to one: spec
  §17.2 says so, and TSVZ.py and tsvz-rs (0.2.8) look; a look that fails leaves it a part. (The conformance runner looks too.)
- Why we had to change: a directory `s.tsvz.d` beside `s.tsvz` was the store's last part. Every write went to it and failed, a read
  exited 1, and a `TSVZedLite` did not open. A read of a FIFO of such a name hung, and tsvz-rs wrote rows into it.
- Original design was wrong because: any hexadecimal number is an ordinal, and so are names that people give (`d`, `bad`, `2026`);
  the name alone was taken for proof that a part is there.
- A numbered link that leads nowhere, or a loop, stays a part that cannot be read. Left out, a store with a part on a disk that is not
  mounted would read as whole, without that part's rows, and without a word. (An unnumbered link whose target does not exist is
  no part, as before: alone, the store is missing.)
- What it costs: about 2 µs a numbered part at each look at the list; nothing for a store of one file.
- Lesson: a name is not enough to take a thing for a store's: look at what it is, and let a look that fails keep it.

## 2026-12-23 TSVZ 5.23: a Lite takes its column count from its read
- Changed: `TSVZedLite` on a `.tsv`-family file takes the column count its read of the file took (the header's, else the first keyed
  line's), as `TSVZed` does since 5.5, at the open and at each `reload()` and `switchFile()`. A file that holds no row has none, but
  under a header, or where it was of one column: the first row set gives it (or a `#_defaults_#` set before it), not another `#` key. So
  a `clear()` without a header forgets it, as `TSVZed`'s does: kept, a wider row set first left the later ones short, and the rows of a
  program that now sets fewer columns would be padded to the old file's for good (run). A row is judged by `strict` in that read, and
  again at a get only by a count that the program gave. A pickle carries the count and the defaults that the program gave, not those found
  (but the one column of a store with no row): one that carried those found started its read from the defaults the file ends with, and so
  read two columns as four. A `copy()` shares the rows, and what this store's read found, but starts its own reads from what the program
  gave.
- Why we had to change: a row shorter than the file's, set before any get, went in as it was. Strict readers (`readTabularFile()`
  by default) left it out and gave the key's old row: a stand-in with random small files found another row than was set in 1,233
  of 10,660 of them. And a wider row got or set first hid the others from a strict Lite: `in` was False for them.
- Original design was wrong because: 3.39's Lite reads no row at its open, only offsets, so it took the count from the first row
  it met. The read had found the count all along, and 5.6 kept it for one column alone.
- Lesson: a fact of the file is taken from the read of the whole file, never from the first row touched.

## 2026-12-23 TSVZ 5.23: a strict Lite pads a row shorter than the file's
- Changed: a strict `TSVZedLite` on a `.tsv`-family file that is given a row shorter than the file's column count pads it with
  empty cells and writes it. It refuses it, with a message, only where the program gave the count (`correctColumnNum=`).
- Why we had to change: 5.22 wrote such a row short before the first get and refused it after one. Now that the count is known from
  the open, refusing it would lose every such row of a program that only writes, and a refusal is a message, no error.
- Original design was wrong because: whether the row was taken hung on what the program had read before it.
- A strict `TSVZed` still refuses such a row, as it has since 3.39.
- Lesson: where a rule begins to hold in more cases, what was taken in them stays taken: do what the row asks for in a form that every
  reader finds.

## 2026-12-23 TSVZ 5.24: a row is as wide as its file says
- Changed: every writer pads a row that holds a value to the count that the file's first lines say: its first keyed line's, and at
  least that of a comment on line 1 that is the writer's own header. The append looks at them through its own locked descriptor
  (`_appendOpen`, `_RowsAsWide`), so `tsvz set`, a client, a server, `appendTabularFile()`, a `TSVZed`, its rewrites and a `TSVZedLite`
  do the same, whatever count each reads the file by. A wider row stays whole, and a deletion line as it was.
- Why we had to change: a strict reader leaves a shorter row out and gives the key's old one, with only a warning. The writers that
  read no file wrote such rows, and so did a store given `defaults=` of fewer cells than the rows. Of 20,000 random small files a
  strict reader given nothing missed a row in 3,008 with 5.23, and in none now.
- Original design was wrong because: the count a store reads by was also the one it padded by, and each writer had its own idea of it: a
  header it was given, the longest row of the call, what its last read had found (kept up to date at a read, a write, a `clear()` and a
  `copy()`: three review rounds of 5.23 ended there). The writers without a store had none.
- What it costs: 5 to 15 µs an append. A `TSVZedLite`'s set costs 4, so it, its file's only writer, looks once until it reads the file
  again. Of a compressed file only the first lines are decoded, not the first member: they are not checked, but a member that fails its
  check is read by nobody.
- Lesson: what a line must look like is a fact of the file: ask the file, where the line is written and under the lock it is written
  under, in the one function that every write goes through. What a store reads by is another question.

## 2026-12-23 TSVZ 5.24: the spec names the words for a missing store
- Changed: spec §21.10.4: a handler answers `no such store`, exactly, where the store has no part, and never for another failure. TSVZ.py
  and tsvz-rs send it already; a conformance check asks for it.
- Why we had to change: since 5.23 a `TSVZClient` tells a store that holds no key from one that could not be read by these words, and the
  spec did not say them: another implementation's handler would have made it raise for a missing store.
- Original design was wrong because: status 1 stands for every failure, and the message was left to each tool as text for people.
- Lesson: words that a program decides by are part of the protocol: write them in the spec when the first program does.

## 2026-12-24 TSVZ 5.24: what is no file at a store's own name is refused
- Changed: where a store's own name is a directory, a FIFO or a socket, and no numbered part goes with it, every command but `stop`,
  `tsvz serve` included, says `Is a directory` or `not a regular file` and exits 1 without opening it (reads said `no such store`), and a
  `TSVZClient` without a server raises. From the library, what would make a store at a FIFO or a socket raises `OSError`. A device
  (/dev/null) is as before.
- Why we had to change: writes opened a FIFO before they failed; `delete`, `clear`, `TSVZed`, `TSVZedLite` and
  `clearTabularFile()` waited for good on a `.tsv` one, or, where someone read it, wrote into it; `serve` started on each of the
  three, every request then failed, and on a FIFO `stop` did not return.
- Original design was wrong because: a name with nothing at it and a name with something else at it had one answer, "no file
  there", and a writer told that made one: an exclusive create that failed meant that another writer had made the file.
- Lesson: "no file there" and "something else is there" are two answers: what makes a missing thing must ask which, before it
  opens anything.

## 2026-12-24 TSVZ 5.25: a TSVZed's clear() keeps the defaults in effect
- Changed: `TSVZed.clear()` of a `.tsv`-family file, and `clear_file()` of one that holds no row, leave the header and a `#_defaults_#`
  line for the defaults in effect where a line of the file set them, cut or padded to the column count that the emptied file reads at (its
  header's, else the rows'), after a reset where the program's own defaults (`defaults=`, `setDefaults()`) fill a cell that these leave
  empty. None is written for the program's own, at one column, or where the encoding cannot write it.
- Why we had to change: up to 5.6 the defaults stayed in memory after a clear, so a row set then was filled. From 5.7 they went (200 of
  200 rows filled with 5.6, 36 with 5.24 right after they were set, none 20 ms later), and defaults changed by key fell back to those
  given as `defaults=`.
- Original design was wrong because: 5.7 had a store with no row read its file again after its own write, for the column count. The
  defaults in memory were not in that file, and the read dropped them; what kept them now and then was a line still queued. A test
  that sets the defaults and clears at once saw only that.
- Tried and not taken: keeping them in memory alone (another program's rows then read filled in this store only, and a set of the same
  row wrote nothing); a line as short as the last value (readers up to 5.4 cut the rows after it, 5.24's first build); a line longer than
  the count (a reader told no defaults fills cells that this store has not).
- Lesson: before memory is read anew from the file, ask what it holds that the file does not say: write that first, or it goes
  without a word.

## 2026-12-24 TSVZ 5.25: setDefaults() replaces the defaults that a line of the file sets
- Changed: `TSVZed.setDefaults()` on a `.tsv`-family file whose lines set the defaults in effect (one it held, one set as
  `t['#_defaults_#'] = ...`, one that a rewrite, a `move_to_end()` or another program wrote) queues a reset and a line for the new ones. With no
  such line, at one column, while `memoryOnly` is on and where the program may not write the file, it changes memory alone, as before; and
  the defaults given last are still what a whole read starts from.
- Why we had to change: the line outlasted what memory held. A row with a cell that the new defaults leave empty read with the old value,
  and once another program had appended, or after a `reload()`, the store filled with the old ones again. So it was in every version, but
  not after a `clear()`, which left no line until 5.25: `t.clear(); t.setDefaults([...])` was right in 5.24. In 2,581 random programs with a
  `setDefaults()` somewhere among their steps, a row got another default than the program had last asked for in 363 with 5.24, 380 with 5.25
  before this, and none now.
- Original design was wrong because: `setDefaults()` was taken for `defaults=` given late, a thing of the program's. But a line of the file wins
  over those at every read, so where there is one, the call changed the one of two places that does not count.
- Tried and not taken: writing the line always, as in a `.tsvz` store. It ends nearly every difference of memory and file, but a file that had none
  gets one: it fills the empty cells of other programs' rows, wins over the `defaults=` that a program gives at its next open, and is one
  more line for a program that is not ours. And, where a line is written, starting a whole read from the defaults of the open: after
  another program's clear, which leaves no line, the store then lost those it had been given.
- Lesson: where a value can come from two places, setting it changes the one that is in effect, or the next read brings the old one back.

## 2026-12-24 TSVZ 5.25: a Lite counts its defaults where its file holds no row
- Changed: `TSVZedLite` on a `.tsv`-family file with no row takes its column count from the header given, else from its defaults (two cells
  or more), else one column stays one, else the first row set says it.
- Why we had to change: the first row set said the count, so a program that began a file with `defaults=` wider than its rows wrote them
  short, without the default, until it was started again: then it read the default there and wrote full rows. Of 3,000 random programs
  of the usual shape, a reader given the same arguments found another row than the store held in 114 with 5.24, and in none now.
- Original design was wrong because: each store worked the count out by itself. A reader takes that of its defaults before it looks at a
  line, a `TSVZed` too, and the Lite took it only where there was a line to read.
- Not taken: one function for both stores. A `TSVZed` also counts the rows it has queued, and a Lite a header that it does not verify: a
  strict `TSVZed` that did so would refuse rows that it takes. Tried and taken out: a `clear()` that made the defaults in effect the
  program's own, for the count: `switchFile()` then read the next file with them, wrote a `.tsvz` one their marker, and a `reload()` brought
  back defaults deleted since.
- Lesson: what a store takes for a fact before its file says it must be what a reader given the same arguments will take, or the first
  session writes what the next one reads otherwise.

## 2026-12-24 TSVZ 5.25: an append looks twice at an unfinished line
- Changed: where a `.tsvz` part that is not compressed ends within a line, an append lets go of both its locks, looks again after 10 ms,
  and cuts that line only where the file's size and the end of its last whole line are the same then. There is no count of looks.
- Why we had to change: `cp new.tsvz s.tsvz` over a store that programs write to. A write in the middle of the copy took the half line at
  its end for one that a killed writer had left and cut it off; the copy went on behind the gap, and rows of the new file were missing: 157
  of 200 copies of 5 MB and 14 of 20 of 50 MB, with one write each, and none now. tsvz-rs 0.2.9 had found it, and has the same rule.
- Original design was wrong because: the lock was taken to keep every other writer out, so what stood at the end was a dead one's. It keeps
  out only those that take it, and one look at a file cannot tell what a dead writer left from what a live one is writing.
- What does not work: to look, and then to look again in the append itself: the copy goes on between the two. The look that decides is the
  one that cuts. To look again at once: the write then lands in the middle of the copy, which goes over it (tsvz-rs's measurement).
- What ends the loop: past the second look another one follows only a change that another program made. A program that never ends a line
  holds the append for as long as it goes on, as one that kept the lock would; what is written is asked for anew at each look, so a pop
  decides again, and a store that the exit has let go of writes nothing.
- Found beside it: a `TSVZedLite` appended at the end that it had seen, through a descriptor opened `r+b`, and so over what the copy had
  written there meanwhile (2 of 60 copies). It appends through one that the system keeps at the end (`O_APPEND`) now, as the others do, and
  notes for its row where the write went, not the end seen before it.
- Found by the review: `popitem()` made its deletion before the first look and compared each look's row with the look before, so at the
  second one the two agreed: it gave the row found under the lock and wrote the deletion of another, which nobody was given. A step that
  was made once and is now repeated compares with what its result was made from, not with its last turn.
- Lesson: a lock says nothing of a program that takes none: before you cut off what looks left behind, look twice with some time between,
  and do it in the look that finds it unchanged.

## 2026-12-24 TSVZ 5.26: a set of the list that the store gave out always writes
- Changed: `t[key] = row` on a `TSVZed` writes a line where `row` is the very list that memory holds for the key (what `t[key]`, `get()`,
  `items()` and the like give), changed or not. Another list, a tuple or a text is compared with memory's row, as before, and writes
  nothing where they are equal. The same for `setDefaults()` given the store's own `defaults`, where a line of the file sets them.
- Why we had to change: `row = t['a']`, `row[1] = 'x'`, `t['a'] = row` wrote nothing and said nothing, in every version up to 5.25 (a `.tsv`
  file in 3.39 too). Memory held the change, and the file, other programs and the next start the old row. README told programs
  to set a row to change it.
- Original design was wrong because: a set was skipped where memory held an equal row, and memory was taken for what the file says. But the
  program holds the same list, so the comparison was of a list with itself, and could never say "changed".
- What it costs: a program that sets rows of the store again without a change adds a line for each (one that saves all of its 1,000 rows
  with `t.update(dict(t))` left 5,001 lines after five runs, where it had left 1,005), and writes over another program's change of such a
  row until its store has read that change (within 0.1 s mostly; later in a busy `.tsvz` store, never with
  `monitor_external_changes=False`).
- Found by the review: the first build put its copy of the row into memory in the place of the program's list. What the program then changed
  in its list (`row[2] = 'y'; t.mapToFile()`) was lost, where 5.25, which did nothing at such a set, had kept it. Memory goes on holding
  that list, and the line queued is the copy.
- Looked at and not taken: a note of what each line says, a hash of its row. It would also see a copy made after the change
  (`t['a'] = list(row)`, which is not written, as before) and need no line for an unchanged row. But it takes 74 bytes a row beside 461 (five
  cells) and 7% of a load in every store, and each place where a row comes from the file or goes to it (sets, deletes, follows, rewrites,
  moves, clears) has to keep it right: where one is forgotten, a change is lost again without a word. Writing every set: a program that
  sets its 100,000 equal rows once a minute adds 7 GB a day, where it adds nothing. Giving out a copy: `t['a'][1] = 'x'; t.mapToFile()`
  is promised.
- Lesson: "nothing changed" is no answer to be had from an object that the caller holds too: where the value given is the very object that
  it would be compared with, take it as changed.

## 2026-12-24 TSVZ 5.27: a set looks at the program's list in the step that changes memory
- Changed: `t[key] = row`, `row` a list, changes memory and queues its line only while the list still holds the cells that the row was made
  from. Where another thread or a signal handler has changed it since, the set is made again from the list as it is then. So where
  several change one list and each sets it after its change, memory and the file have every change.
- Why we had to change: a set makes its row from the list, looks at memory, and then changes memory and queues the line in one step. What
  another set of the same list did in between was undone: the older copy went over it in memory and in the file, or in the file alone. Two
  threads that took one row and set it, 20,000 times each without a pause, with cells of text, ended without one's last value in 58 to 92% of the rounds, and a
  signal aimed at a set lost the handler's change in 4 to 91% (Python 3.14, 3.11, 3.6). 5.25 did the same.
- Original design was wrong because: 5.20 made the change of memory and the line one step, and took what they are made from for settled, as
  it had been read. The store's lock and gate guard the store's own state. The list is the program's, which other threads change without them.
- What ends it: a try takes microseconds, and only a change that lands inside it asks for one more. A cell is asked for its text
  twice at most however often the set is made again, so a slow `__str__` does not hold it up beside a thread that goes on
  changing another cell, nor does one that changes the list itself. A row so wide that a try takes longer than the 5 ms after which
  the interpreter lets another thread run waits for as long as that thread goes on changing it: 100,000 cells did, 30,000 took up to
  0.24 s; and so does a set that prints (`verbose=True`, a row that the store corrects) to a logger that takes 2 ms a message, beside a
  thread that changes the list each millisecond (3.5 s in a test, 7 ms in 5.26). (A set that also ends there would make its text with the
  lock held, and tell a handler's set from a thread's change.)
- Looked at and not taken: a second look once the line is queued, and a set more where the list differs. Memory and the file hold the older
  row until then, and a program that reads it there and sets it makes it last. Writing the cells into the program's own list, so that
  there is only ever one: `row[1] = 5; t['a'] = row` would turn the program's 5 into '5'.
- What it does not end: two lists. A set that changes a cell (a number, spaces at its end, a default filled in) gives memory a new list, as
  before, so threads that put numbers in lose changes as in 5.26 unless they have a lock of their own.
- Price: about 0.15 µs a set on Python 3.14 (0.95 µs before in memory alone, 1.42 with its line queued; `.tsvz` 1.85 and 2.05), up to
  0.5 in a second measurement; both on a loaded host.
- Lesson: a step that is all or nothing is only as good as what it was made from: whatever another can change without your lock is looked at
  inside the step, not before it.

## 2026-12-24 TSVZ 5.27: dirty sees an equal row, and a read alone gives no reason to write
- Changed: a `TSVZed` that reads a second line for a key in a `.tsv`-family file is `dirty`, also where the two rows are equal; not where
  the file is damaged. What only a read found makes no store write but for `rewrite_interval`: one that set nothing leaves a damaged file
  as it is, and with `monitor_external_changes=False` its `rewrite(force=True)` keeps the rows that others added. `dirty` is a property of
  two halves now, what this store did and what it read. A later whole read of the file sets the second half anew.
- Why we had to change: from 5.26 on a set of a row that the store gave writes a line, changed or not, so files grow by equal lines. The
  read passed over an equal row, `dirty` stayed False after an open, and `if t.dirty: t.rewrite(force=True)` and `rewrite_interval`
  never compacted such a file.
- Original design was wrong because: one flag answered three questions: does the file hold more than memory needs, does memory
  hold something that the file lacks, and did a row go in after damage. A read can only say the first. A store that opened a damaged
  `.tsv.gz` in which a key stood twice with different rows took it for the third, and made the file again within moments, though the
  program had set nothing: the rows behind the damage were gone (5.26 and before). With equal rows counted, more files would have met that.
- What stays: `dirty` says that a key stands twice, not that a rewrite makes the file smaller. A rewrite keeps two lines of a key whose
  cell counts differ, and line 1 of a file with no header, as readers given other arguments need them, so such a file is dirty at each
  open (with two different rows it was before).
- Lesson: before a flag is set in one more case, list who reads it and which question each asks of it. Where the questions differ, the new
  case is a second flag.

## 2026-12-24 TSVZ 5.28: a scrub or a clear keeps what others append while it reads
- Changed: a scrub, and a clear of a `.tsvz` store of one part, no longer reads again where another program has only appended since the read. Before it
  locks the file, and under the lock where another row came since, it looks whether the file still begins with the bytes it read (by their digest, as a store that follows a file
  does), and what comes after them goes behind the new content, byte for byte. Such rows are not in what `scrubTabularFile()`
  returns, and a clear leaves them. The copy of a damaged part is made in the rewrite, under its lock. (A clear of a `.tsv`-family file reads
  no rows and was never overtaken.)
- Why we had to change: the file was written only where nobody had written during the read. At 20 MB beside ten rows a second each of the
  three reads was overtaken, and every scrub and every clear of a `.tsvz` gave up (`kept changing`); at 200 MB beside one a second. None of the 20 MB
  runs beside a writer that takes the lock gives up now, and none lost a row.
- Original design was wrong because: it took every change of the file for one that makes the read worthless. An append takes nothing back of
  what was read, and a compacted file must leave its readers in the state the old one left them in anyway (spec §19.4), as rows are
  appended after every scrub. So the rows that come during a read need no rule of their own: the file is, byte for byte, what it is when they come a
  moment after the scrub (a test compares the two on random files). A line that was not ended when it was read is not taken for read.
- What was built first and taken back: the second read under the file's lock, kept until the rewrite was done. It ended the giving up too, but
  other programs waited up to 1.5 s at 20 MB on a busy host (now 0.06 s), and a signal handler of the program, which runs in the thread it interrupted,
  landed in half a second of a held lock where it had met hundredths. A handler that closed its store hung in half of the runs; the lock was then let go of
  wherever TSVZ waits; and a handler that joined the program's own writer thread, a wait that TSVZ does not see, still hung in 21 of 40. That a
  carry-over is possible was seen in that build, and left for three rules it would need; none of the three was needed.
- What to watch: a program that takes no lock (`echo >> f`) had made nearly every scrub give up, and so lost no row to one. Now that a scrub gets to its
  write beside it, a row that comes while the file is written would be cut off (in 17 of 100 scrubs beside twenty rows a second): the file is looked at right before it is
  cut, and where it has grown the old bytes are put back and the scrub reads again (a row that lands between that look and the cut is still lost). A copy over
  the file (`cp`, `scp`) that is under way is no append: it goes on where it was, and the cut split its line in 12 of 24 runs (5.27: 0). So what came meanwhile is
  taken over only where the file has grown, by whole lines, or by whole members where it is compressed. (`scp` first writes the bytes again that are there, where
  it brings a newer version of the file: only the size, which stays, tells that from an append that the read has seen.) A copy that stands at a line's end still
  passes. A store whose own clear left rows of others must not take the file for what its memory holds. A file that a scrub leaves longer
  looks like one that was appended to: a read without the lock compares all that it read (its last 64 bytes were taken for enough).
- Lesson: when a try without a lock is overtaken, first ask what the change took back of the work done. Where it only added, take over what it added in
  the short locked step, instead of doing the long step again under the lock: a lock held for long is held against the program's own code too, and no list of
  the places that wait for it is complete.

## 2026-12-24 TSVZ: a wheel of its own for macOS, without the command file `TSVZ`
- Changed: a release has two wheels. The plain one (`py3-none-any`) is as before. The one for macOS (`py3-none-macosx_10_9_universal2`) is made from it by the build script and lacks the script file `TSVZ`. On a Mac's usual disk that name goes on working, as the disk takes it for `tsvz`; on a volume that tells case apart it is gone.
- Why we had to change: `RECORD` lists `tsvz` and `TSVZ`, one file on a Mac. pip moves each listed file away before it installs or removes anything, and stops at the second name. Up to pip 26.2 the file was gone after that, and a second run went through; from 26.3 on pip puts it back, and no run goes through.
- Original design was wrong because: it took two names for two files. That holds on Linux, but not on every disk of a system the package installs on.
- Lesson: two installed names that differ only in case are one file on a disk that folds case. Where both must stay for Linux, give the other system a wheel with one of the two. The cure reaches only what is installed from it: each old install needs one removal by hand.
## 2026-12-25 TSVZ 5.29: the automatic rewrites say which call to make
- Changed: a `TSVZed` of a `.tsv`-family file that is given `rewrite_on_load`, `rewrite_on_exit` or `rewrite_interval`, as it is opened or as an
  attribute later, says that a later version will ignore it and which call to make instead: once a process for each of the three, to the
  store's `teeLogger`, else on standard error. They work as before. A `.tsvz` store says for itself that it ignores them, as before, and now
  also when the attribute is set later. A forked child is told to call `rewrite(force=True)`, where it was told to set `rewrite_on_exit` again.
- Why we had to change: the user wants rewrites to be calls. `rewrite_on_exit` also saves rows changed in place and not set, so a program
  that is not told would lose them on the day the option stops working. And `rewrite_interval` never did what its text said (a minimum
  time between full rewrites): it counts from the file's last write by any program, so a file that is written more often is never compacted.
- Original design was wrong because: the options rewrite by themselves where a call says when, and so hid when a file is rewritten, and that a
  store in memory and its file differ until then.
- Not taken: a `DeprecationWarning` (hidden by default outside `__main__`, and with `-W error` the store would not open); a line for each
  store, as a `.tsvz` store says it (a program that opens a thousand stores, or one for each request, would say the same thing each
  time); naming `mapToFile()` as the call (it can write over what another program changed).
- Lesson: before an option goes, the code that still obeys it says which call takes its place, once a program, and each such call is run
  beside the option first, over a damaged file too: what the option did on the side (rows saved at the exit) and what it left alone (what
  lies behind the damage of a compressed file, which the call drops) are what its users lose.

## 2026-12-25 TSVZ 5.29: the number 0 is a value
- Changed: a cell, a key or a default given as the number 0 or as `False` is stored as its text, `0` or `False`, in a `TSVZed`, a `TSVZedLite`, a
  `TSVZClient` and by the one-shot calls. The key of a dict given to `appendLinesTabularFile()` is taken as text before it is compared with the first
  cell of its row.
- Why we had to change: `t[host] = [host, 0]`, an exit status, deleted the host from a `.tsv` file of two columns, with one warning a store for the
  first key only; elsewhere the cell was empty or took the default. `t[0] = [0, 'x']` had its value one column off, where `t[1]` was right.
- Original design was wrong because: 3.39 asked `if s` where it meant "is there a cell". Truth is the wrong question for a value that comes from
  the program: 0 and `False` are as much there as 1 and `True` are.
- What stays: a set stores an empty cell for `None`, and for what else is false and no number (`b''`, `[]`); an append writes the text `None` for a
  `None`, as in 3.39. A default of 5 given to a one-shot read fills cells with the number 5, as before.
- Not taken: `None` alone as the empty cell. It is the simpler rule, but `t[host] = [host, output]` with an empty `bytes` would then store the text `b''`,
  where a program that worked finds an empty cell.
- Lesson: whether a value is there is never asked of its truth: test every setter with 0 and False. And mend the values that were wrong, not every
  value the old test took with them.

## 2026-12-25 TSVZ 5.29: a client uses a pointer file only while a handler holds it
- Changed: a `tsvz` command, `tsvz stop` and a `TSVZClient` connect to the handler that a pointer file names only while some process holds the
  exclusive lock that a handler keeps on that file (spec §21.2.3). Where none does, they say so and work on the files (`stop` fails). The look comes once the client is
  connected, so not at a stale file, whose lock a starting `serve` may just be taking; and since it takes a shared lock for a moment, a
  `serve` that finds the file locked looks whether a shared lock goes beside it, and then tries again for up to 0.5 s.
  A handler looks at each request whether its pointer file is still at its place, and stops where it is not.
- Why we had to change: `cp -r` of a served store's folder copies the pointer file too, with its owner and mode. Every command on the copy was answered by
  the original's handler, exit 0: a `clear` of the copy emptied the original. And a folder that was renamed took the held file along, while its
  handler went on at the old name, where a new store may be.
- Original design was wrong because: it checked who wrote the pointer file and whether the socket answers, and never whether the file is
  still that handler's. The lock was there to say it; only `serve` and the wait for a handler that stops asked it.
- Lesson: a file that says where a process is can be copied, restored or left behind. Whoever follows it asks for something that a copy cannot
  have, such as a lock held on that very file, and not only whether its content looks right.

## 2026-12-25 TSVZ 5.29: a store's first line is held against the header as it is written
- Changed: a `.tsvz` store whose first line is what this module writes for the header given holds that header: `#id<TAB>v` for `['#id', 'v']`,
  `#a<lt>b<TAB>v` for `['a<b', 'v']`. A line that holds the header's cells as they are given still does.
- Why we had to change: such a store refused the header it was made with from its first line on. The writer puts no second # in front of a header that begins
  with one, and escapes a <; the check took one # off the line, and compared it with the header as given.
- Original design was wrong because: the writer and the check each had a rule of their own for one line, and no test read a store back with a header
  that the writer changes.
- Lesson: what a check expects is made by the writer's own function, never described a second time. Test it on values that the writer changes.

## 2026-12-25 TSVZ 5.29: the bytes of a delimiter are those it has inside a line
- Changed: a scrub, a widening and a one-column delete of a `.tsv`-family file make a delimiter's bytes as they stand inside a line, and cut a first cell where
  the decoded text says it ends. 5.24 had done so for the padding of an append alone.
- Why we had to change: with `encoding='utf-8-sig'`, `delimiter.encode(encoding)` is a byte order mark and a tab. Splitting on that found nothing: a dead key's
  line stayed whole while its deletion went, and the row was back. Padding with it put U+FEFF at the end of every value in a widened file.
- Original design was wrong because: it took `text.encode(e)` for a function of the text alone. Such codecs encode a whole text, with a beginning, and in
  others a delimiter's byte is half of some character.
- Lesson: encode a piece of a line as a piece of a line, in one helper; and when one place that met an encoding's quirk is mended, look for every other place
  that makes the same bytes.

## 2026-12-25 TSVZ 5.29: a compaction keeps every line of a key that is no text
- Changed: a compaction of a `.tsv`-family file (a scrub, a `TSVZed`'s rewrite) keeps each line of a key that holds U+FFFD, in its place, where the
  lines of that name differ in the key's bytes. Lines with the same bytes are one key's, and are compacted.
- Why we had to change: bytes that do not decode read as U+FFFD, so two keys that differ in those alone read as one key, whose last line took the place of
  its first. For a reader with the file's own encoding a row was gone, for good, and only the usual note on undecodable bytes was printed.
- Original design was wrong because: it dropped what no reader given the same arguments needs, and a reading that had to replace bytes does not know what
  the file holds.
- Not taken: keys told apart by their bytes. A deletion that a program writes has U+FFFD itself (`EF BF BD`) and would then delete neither key: deleted rows
  would come back.
- Lesson: where a read had to replace what it could not decode, the file is worth more than the reading: write back only what was read whole, and leave the rest as it is.

## 2026-12-25 TSVZ 5.29: a delimiter is the character given
- Changed: `delimiter='§'` and `-d '§'` are used as they are; a text with a backslash is still decoded (`\t`).
- Why we had to change: each pass through `get_delimiter()` read the UTF-8 bytes of a character outside ASCII as Latin-1, and the resolved
  delimiter went through it again in seven inner places, so a row was joined with one text and split with another.
- Original design was wrong because: a function that resolves an argument was called on its own result, and was not idempotent for every value.
- Not taken: `None` and `''` as the delimiter that the file's name says, as the docstring had it. They were a tab in every version, so a `.csv` that a program
  wrote so holds tabs, and none of its rows would be found. The docstring says a tab now.
- Lesson: what resolves an argument gives its own result back unchanged, for every value it can give (test f(f(x)) == f(x) outside ASCII). And where
  the text and the code differ on a form that files were written by, the files decide.

## 2026-12-25 TSVZ 5.29: the first signal at the exit is waited out, also where its handler calls sys.exit()
- Changed: a SIGTERM whose handler calls `sys.exit()`, during the program's exit, is taken as a first Ctrl-C there is: the stores' last writes go on, and a second one ends them.
- Why we had to change: the exit's loop caught `KeyboardInterrupt` alone. The usual handler raises `SystemExit`, and a program that passes a signal on
  (`timeout`, a shell) sends it twice within a moment: with 2 ms between the two, rows were lost in 17 of 40 runs, without a word.
- Original design was wrong because: it named the exception of one signal where it meant "the program was told to end".
- Lesson: code that must outlast a signal names every exception by which a handler ends a program, `SystemExit` with `KeyboardInterrupt`.

## 2026-12-26 TSVZ 5.30: a file that an older version wrote with another text for its delimiter is read as meant
- Changed: a line of a `.tsv`-family file that does not hold the delimiter, one outside ASCII, but what 5.28 or older wrote for it, is read as if the
  delimiter stood there, by every reader, and written so by the next scrub or rewrite.
- Why we had to change: 5.29 mended what a program writes for such a delimiter, and with it what it looks for. In the files that were there it found
  no delimiter: each row was a key alone, which is a deletion, and a scrub or a rewrite wrote the header alone, with exit 0. 5.28's
  library did not find the rows either that it had written itself (those of its command it did), but its scrub found and kept them.
- Original design was wrong because: the mend was tested on files that it had written itself, and its README told people to put the old ones right by
  hand. The entry of 5.29 on delimiters says that the files decide; that was asked of `delimiter=None` alone.
- Not taken: every line that holds an older text is an older version's, and a row of our own that holds one gets a mark. It reads also the old rows with
  the delimiter in a cell, but a mark in the file is a change of the format for every reader, for a case nobody has met.
- Lesson: a mend of what a program writes, or of how it splits what it reads, meets the files that every release before it left: write them with the real
  release, and put them through each call that writes a file again. A read that finds no row in a file that has lines is a fault of the read
  until shown otherwise.

## 2026-12-26 TSVZ 5.31: a rewrite puts its text behind the old one first
- Changed: a rewrite in place (a store's, a scrub, a clear, a delete in a file of one column) writes the new text behind the old one and syncs it, writes it over
  the old one and syncs that, and then cuts the file. The parts that reserved space, remembered the overwritten bytes and put them back are gone.
- Why we had to change: the new text went over the old one. A row that had grown since its first line moved the rows behind it over their own only copy, and
  where a kill or a power cut stopped the write they were gone, in a `.tsv` and in a `.tsvz` file: a scrub cut at the end of a page lost rows at most of them.
- Original design was wrong because: the order of 2026-10-29 (write over, then cut) looked at a reader beside a rewrite, never at the file that a dead rewrite leaves;
  and its undo was code that a kill does not run.
- Not taken: a journal beside the file (older readers see the damage, and one left behind can undo an edit), and a new file with a rename (whoever has the old
  one open goes on writing to it; owner, links and access lists go).
- Lesson: change a file so that it is right at every step, to readers that know nothing of the change: what needs a repair needs somebody who comes to make it. Here
  the format already had the means, as a key's last line counts. To test it, record the writes, build what the file holds at each end of a page and between any
  two calls, and read every one of those with every reader; look at the order of the syncs too (a disk can take the cut before the text),
  and read the first copy with each of its pages missing: a deletion line whose key comes again on a later page deleted it.

## 2026-12-26 TSVZ 5.31: a damaged compressed file is read on, and kept before it is written anew
- Changed: a read of a compressed `.tsv`-family file leaves out a damaged member and goes on behind it, as a `.tsvz` read does; up to 5.30 it
  stopped there unless the member was merely cut short, and always at the first. A header that was in the damaged member is the one that the program gives: an
  empty line stands for it in what is read. A scrub of such a file, a delete in one of one column, and a rewrite by a store whose read met damage, first keep a copy of it,
  `<file>.damaged-<time>`, and so does a scrub of a `.tsvz` file that replaces bytes that are not UTF-8 or a checksum that did not hold. Every such copy is
  its owner's alone (mode 0600).
- Why we had to change: one flipped byte hid every row behind it, and the next scrub, or one set, wrote the file without them, with exit 0 and no copy.
- Original design was wrong because: the read stopped so that the old rows that a killed rewrite leaves behind its new ones did not come back. It guarded against a
  file that our own rewrite made by hiding the good rows of every file with other damage; and the rewrite after it wrote what the read had taken, not what was there.
- Lesson: a program that writes a file anew from what a read took keeps the bytes that the read could not take first. And where a guard is there because another
  part of ours leaves a bad state, end that state and take the guard out.

## 2026-12-26 TSVZ 5.31: the first row behind a compressed text begins a line
- Changed: an append to a compressed file, of either kind, looks at the last 64 KB of it, and begins with a newline where the text there is not seen to end in one
  (`_endsLine`). It looked at the last line of a plain file alone. The specification says it too (§16.4).
- Why we had to change: behind `printf 'a\t1' | gzip > s.tsv.gz` the first row went into the last cell of the line before it, and was lost with exit 0.
- Original design was wrong because: it noted that a compressed file's last line "is not looked at", as that costs a read, and left out what that means for the row.
- Lesson: what holds for the plain form of a file holds for its compressed form. A look that is left out there because it costs something is a loss that nobody is
  told of; ask first whether the end alone answers it.

## 2026-12-26 TSVZ 5.32: a set of a .tsvz row changes only what a reader of the store changes
- Changed: a set in a `TSVZed`, a `TSVZedLite` or a `TSVZClient` of a `.tsvz` store takes off a cell the spaces and tabs at its end alone, and only while the store
  strips; an empty cell stays empty unless `#_fill_empty_with_default_#` is true. The key, a marker's cells and every cell of a `.tsv`-family file are taken
  as before, but that a `TSVZClient` of a `.tsvz` store keeps the white space at a key's end that a reader keeps (it takes off spaces, tabs and line ends alone). A row given
  as text loses its line end.
- Why we had to change: a program that read a row, changed one cell and set it again changed the others too: a line break or a no-break space at a cell's end went, in a store
  that strips nothing as well, and a cell that `tsvz set` had stored empty took the column's default, without a word (the user, 2026-12-25: "Only what a reader
  strips (Recommended)").
- Original design was wrong because: the classes took over what 3.39 did to a value for a `.tsv` file, where a cell cannot hold a line break and an empty one reads as
  the default. The new format can say both, and only the command was built to it.
- Lesson: what a program reads and hands back unchanged comes out as it went in. A set normalises by the rule that the format's own reader applies, in the same function, and by no other; a default is
  for what was left out, never for what was given empty.

## 2026-12-26 TSVZ 5.32: tsvz verify exits 1 where its read met damage
- Changed: `tsvz verify` exits 1, with one line that `-q` keeps, where no digest differs and its read met damaged data: zero bytes in a line of a `.tsvz` store, or a
  compressed member that is cut short or fails its check, in a compressed `.tsv`-family file too. Damage counts once a second read, 10 ms later,
  finds it at the same place, as a member being appended reads as cut short; a file that cannot be read is exit 1 too. The specification says so (§20.2.3, §20.6).
- Why we had to change: `tsvz -q verify s.tsvz.gz || alert` never alerted. The rows of a damaged block were passed over with a warning, which `-q` drops, and exit code 0
  (the user, 2026-12-25: "Exit 1 on damage (Recommended)").
- Original design was wrong because: `verify` answered the question "does a digest differ" where its caller asks "is this store sound". A read may go on behind damage; a check
  that saw it has its answer.
- Lesson: the exit code of a check stands for everything the check saw. What only a warning says, no script hears.

## 2026-12-26 TSVZ 5.32: a write that no read would give back, or that the disk did not sync, has failed
- Changed: `tsvz set`, `append` and `setdefault`, a server and a `TSVZClient` refuse a key that begins with `#` for a `.tsv`-family file (exit 1, `OSError`), also with no VALUE, at any
  width, before the file is made, as tsvz-rs does. A command on the files whose sync fails exits 1, and so do `tsvz stop` and `tsvz serve` where the sync of the stop, or of a `pop` that the server answered, fails; a `pop` or
  `popitem`, alone or served, prints the row, its only copy, with exit 0 and the error, where a store with `#_write_ack_#` `disk` had them exit 1 without it. (Not from a file of one column, which it rewrites: an
  error there can mean that the other rows are half written, which exit 0 must not hide.)
- Why we had to change: `tsvz set jobs.tsv '#general' 5` exited 0 and wrote a comment, which no `get` finds. And after an I/O error at the sync the command
  exited 0, and with `-q` said nothing.
- Original design was wrong because: a write counted as done once the bytes were handed over, whatever a reader makes of them; and the sync came after the answer.
- Lesson: the exit code of a write promises that a read gives it back: refuse what the format takes for something else, and answer after the last step that can fail. Where the
  answer itself is the only copy of a thing, hand it over and say the failure beside it.

## 2026-12-27 TSVZ 5.34: a rewrite that finds no room puts the old text back
- Changed: where a rewrite has no room for its text a second time, writes over the old one, and that fails (a file size limit, a full disk, an I/O error, a Ctrl-C), the old bytes are put back, as up to 5.30; where even that fails, the error says that the file is damaged. Of a copy that fails, what the rewrite wrote itself is cut off, before what stood behind the text is written again; what other programs appended before that write stays. Where writing over the old text needs new room too (btrfs, ZFS, bcachefs, network mounts, by the type of the mount: `_WRITES_ANEW`; a Mac), a rewrite without room for its text a second time fails at once, and the file stays as it was. An error that left the file as it was says so (its attribute `unchanged`): a `TSVZed` then goes on following the file, and a `pop` that failed says that the row is in it.
- Why we had to change: 5.31 to 5.33 stopped half way. A `scrub` of a store that others had made longer than its own `ulimit -f` allows left 652 of 900 rows gone at a limit of 10,000 bytes; 5.30 left the file as it was. On a btrfs with less room than the text needs, 5.30 and 5.33 lost up to half the rows, and a put-back alone does not help there: it needs new blocks too.
- Original design was wrong because: 5.31 took out 5.30's reserve and put-back, since a copy behind the old text covers every failure where there is room for one. The branch without a copy kept 5.30's write and lost its guard. Its test made that rewrite fail only at the write behind the old text, never at the write over it.
- Lesson: when a change takes a guard out, list each failure that the guard stood for, and run the program against each, in every branch that still writes the old way. And a put-back is a write: it needs what the first one lacked, so run it on a file system that writes each block anew. It takes nothing away before it has gone through: the old text goes back first, and what is behind it is cut last. Ask the system for the thing itself, not for what mostly goes with it: the refusal's first form went by a device number of the file system's own, and so refused tmpfs, which is safe, and took bcachefs for safe. The type of the mount says it, in one list of names, which tsvz-rs has too.

## 2026-12-28 TSVZ 5.35: a read ends where the file ended as it was opened
- Changed: a read of a file that is not compressed takes what the file held as it was opened, and the rest of the line that this ends within. It went on to wherever the file ended by then.
- Why we had to change: beside a compiled program that appended without a pause, a `scrub` of an 8 KB store read on for 58 s after that program had run for 3 s: rows came faster than they were read.
- Original design was wrong because: a file was read until nothing more came, which is its end only where nobody else writes. A row that comes during a read could be in it or not before, too:
  no caller could rely on it.
- Lesson: a loop that goes on until there is nothing more ends when others let it. What is to be done is fixed as it begins; what comes meanwhile is for the next round.

## 2026-12-28 TSVZ 5.35: a rewrite that fails puts back what was there
- Changed: a rewrite in place that fails puts the old text back and cuts off what it wrote itself, wherever it fails (but what an NFS server counts of a write that it refused stays), with a copy behind the old text and without one; the error then has the attribute
  `unchanged`, and a `pop` that failed says that the row is in the file. It did so only where there was no room for the copy, or as the copy was written. The place of the copy is one write of lines that every
  reader passes over, longer than the copy: rows that come before the copy is there go into it. An error of the cut or of the last sync undoes nothing, and is still one. The
  cut comes in the middle of a pause of a program that appends beside the rewrite, not at any time. (To leave the file long, filled with lines that readers pass over, where no such moment comes was built too, and taken
  out: each review found another fault in that state, and beside a fast program the file grew with each rewrite. The cut comes late instead.)
- Why we had to change: the rewrite had two forms, with a copy and without one, and five rounds of review of 5.34 each found a fault in how one of them ended. An error in the middle left a job neither
  in the list nor given: at 8 to 21 of some 20 to 40 calls that could fail. 9,000 scrubs beside programs that append 1,000 to 4,000 rows a second lost 71 rows at the cut, which came at any time; right behind a row it took 3. But
  that was measured beside rows at an even pace alone. Beside a logger that writes two lines at once every 2 ms, 104 of 200 scrubs lost a row right behind the first of the two (5.34: 1), and
  a wait of a fixed length, 2 ms in a form of tsvz-rs that was not released, took one from 70 of 500 scrubs beside a program that paused for 2 ms.
- Original design was wrong because: 5.31's copy made a kill harmless, and an error was treated as a kill: it was left as it was, though the program still ran and could undo it.
- Lesson: a kill and an error are two things: after a kill the file has to be right as it stands, after an error the program is there to put it back. Give every way out of a change the same end, and
  the second form goes. Where a moment cannot be closed to others, put it into the middle of a pause that was measured on them, not right behind what they did, where a burst goes on, nor after a wait of a
  fixed length, which some rhythm meets; and try it beside bursts and real programs, not beside an even pace alone. And measure such a moment call by call: one `fstat` in
  it was a third of its length.

## 2026-12-28 TSVZ 5.35: room is tried, not asked for
- Changed: where a write over the old text needs new room (btrfs, ZFS, network mounts, a Mac), a rewrite asks the file system's figure and then writes as many bytes as it needs, of its own text, into a file beside the
  store, syncs it and lets it go. An ENOSPC or EDQUOT of that is the refusal; all else says nothing of the room. It asked `fstatvfs` alone.
- Why we had to change: over a user's quota on an NFS share the figure said that there was room. The `scrub` was refused only as it wrote, and in 39 of 40 runs the file was longer then, which took the rest of the quota.
- Original design was wrong because: a file system's free room is an answer to another question than whether this user may write so much here now: it leaves out quotas, counts what is kept back for root, and an NFS client rounds it up.
- Lesson: ask the system for the thing itself: whether a write goes through, only a write says. Make it where a failure costs nothing, before the first change of what matters.

## 2026-12-29 TSVZ 5.36: who opens a file waits until it is cut
- Changed: on Linux, on a disk of the host's own, a rewrite takes a lease of the file (fcntl(2), F_SETLEASE) for its cut: it is given only while nobody else has the file open, and who opens it then waits until it is given back.
  Where it is refused, the cut goes by the shorter of the last two pauses of the program that appends where rows come singly, and by the longest else.
- Why we had to change: 5.35 cut in the middle of the longest pause seen. Beside `gzip -c >>` for each row, one every 0.5 ms, one pause of 1 to 2 ms (the machine's own) had the cut wait until 0.45 to 0.65 ms after a row, just as the next was due: 14 of
  600 scrubs lost a row, 5.34 none. Beside a shell loop without a pause no moment was right, 232 of 600 lost one, and others waited 1 s.
- Original design was wrong because: three forms looked for a moment in which the program happens not to write, and none asked whether it can be kept from writing. It opens the file for each row, and that the kernel can hold up.
- Lesson: before a moment is hidden from programs that you cannot ask, see whether the system can close it to them. A holder of a lease is told by a signal that somebody waits, SIGIO, which ends it: name another
  one (F_SETSIG), each time, as to give the lease back sets it back. And one odd reading must not set a wait for good: go by what two readings in a row agree on.

## 2026-12-30 TSVZ 5.37: a pop reads its list through the file that it holds
- Changed: a `pop` or `popitem` from a `.tsv`-family file that has changed since the store's last look reads it through the open file that its rewrite holds and changes, up to the end that the rewrite measured. It opened
  the file again by its name, read up to a length that was handed over, and asked a second time, once the lines were read, whether the answer was still the same.
- Why we had to change: a job that the one view showed and the other lacked was given and stayed, or was not found, and the pop began again for as long as jobs came. 5.36 made the two agree with a length, a second question and
  a condition on the kind of the lock (under a `lockf` lock the file cannot be opened again, so there a pop waited until the list held still).
- Original design was wrong because: the store and the rewrite were two parts that each knew how to read the file; the lock made sure that nobody wrote between them, but only for programs that take it.
- Lesson: what a step decides by and what it changes are read through one handle, up to one end. With two views each way in which they can differ needs a rule of its own.

## 2026-12-30 TSVZ 5.37: a write that waits for the lock is taken back by the Ctrl-C that ends it
- Changed: a `tsvz` command, or a `TSVZClient` that works on the files itself, whose `append`, `set`, `delete`, `pop`, `popitem` or `setdefault` is cut by a Ctrl-C (or by what a signal handler raises) while it waits for another
  program's lock writes nothing, and the command ends at once with 130. An `append` and a `set` wrote their row once they had the lock, also minutes later; a `pop` kept its row, and the command ended only then.
- Why we had to change: a command that somebody has ended, exit status 130, wrote its row all the same. On a network share whose lock service did not answer it did so ten minutes later, and only a second Ctrl-C ended it.
- Original design was wrong because: the write runs on a thread of its own, which nothing can call back from the kernel's wait for a lock, and the end of the program waited for that thread, whatever it was at.
- Lesson: a wait that nobody can end from outside is left behind, not waited for. The work asks once more, with the lock in its hand and before its first change, whether anybody still wants it. Whoever leaves says so first and looks
  then whether the work has begun; the work says first that it begins and looks then whether anybody is left: so one of the two always sees the other, and only what has begun is waited for.

## 2026-12-30 TSVZ 5.37: who asks for an append waits, before anybody has taken the row
- Changed: a `tsvz` command, `appendTabularFile()` and a `TSVZClient` wait for a compressed block that another program is writing, by the file's name, before they open it, take a lock or ask a server. A `TSVZed`, a `TSVZedLite`
  and a `tsvz serve` never wait. A block counts as a killed writer's once nothing has come to it for 1 s, not 10 ms.
- Why we had to change: the wait lay where the look at the file's end already was, right at the write, in seven places. There the caller holds what it has: a lock (every other append, and a server's reads, stood behind it), the open file
  (`mv new store` meanwhile, and the row went into the file that was gone, with success), and rows that a program had been told are taken (a kill lost them). Each reading found another of these, and each got a rule of its own.
  And with 10 ms nearly every block of a real gzip, whose pieces come some 14 ms apart, was taken for a dead one and broken.
- Original design was wrong because: it asked where the block is met, not who may wait. And the time it waited was measured on a stand-in that wrote every 0.5 ms.
- Lesson: a wait for another program belongs to the one who asks, before anything is opened, locked, sent or promised; who holds what others have been promised does not wait. The pauses that end it are measured on the real program.

## 2026-12-30 TSVZ 5.37: a pop writes the page in which its text ends first, and whole
- Changed: a rewrite of a `.tsv`-family file that is not compressed hides what stands in front of the page in which the new text ends, then writes that page, in one write, and only then the text in front of it. A last line without its end is no longer put into
  the first copy; in a `.tsvz` store it is put aside, as before, and in other files it stays where it is until that write takes its place.
- Why we had to change: a program that writes the line end in front of each job (`printf '\njob'`) leaves its newest job without one, and a rewrite put that line aside: a kill lost the job. Putting it into the first copy, and then into the
  copy behind that, joined with what had come since, each needed rules of its own (the room for the copy, what goes behind the text, what a job in two writes becomes), and each reading of them found new states where a job was lost or made up.
- Original design was wrong because: the one line that no copy holds was handled as a part of the copy, with rules for a writer that goes on. It only has to stay where it is until the write that takes its page's place holds it.
- Lesson: what is not in the copy has to give way to itself: hide only what stands in front of the page that it lies in, then write that page, whole, before the text in front of it, and copy no line that another program may still be writing.

## 2026-12-31 TSVZ 5.38: a job list's last line without its end is taken as in 5.36 again
- Changed: nothing beside 5.36: a `popitem`, `pop` or `delete` from a plain job list waits until that line has its end or has stood still for 10 ms, and takes it for a job then. On the way from 5.36 to 5.38 this rule was changed five times, and none of the five
  is in 5.38. (5.37 had the first, and was not released.)
- Why we had to change: each form was made for one script and broke another.
  1. The wait ends once the next job has come: for `printf '\njob' >>`, beside which a `popitem` stood still for 86 s. With that script on another host of an NFS share it lost 1,389 jobs beside 717 `popitem`s, 5.36 149 beside 492.
  2. No wait, and the line is left to a program that has the list open: for `find >>`, beside which workers are given pieces of jobs. A script that opens the list anew for each piece of a job had the front of it taken: 216 of 3,000, with the first form 4.
  3. Left too where the list has changed within the last 0.03 s: for that script. Where the system cannot say who has the list open (a share, a Mac), the file's age alone decided, and the pieces beside `find` and `awk` were as many as before.
  4. A job once the list is a minute old, whoever has it open: for the speed and the order of a finished list. Blocks of `find` more than a minute apart came in pieces again.
  5. Left however old the list is, but where the system says that nobody has it open: for `find >>` on a share. A list written by `'\n'.join(jobs)`, and a worker that puts a failed job back with `echo "$job" >>`: the two were joined, both lost, in 12 of 12 lists
     on a share, and on a local disk in 33 of 96, as with the fourth form. With 5.36 in none.
- Original design was wrong because: it was not. A program that pauses within a job and a finished list without its last line end leave the same bytes, and want opposite answers, so no rule that looks at the file serves both. Each form was tried against the script
  that it was made for and those that had failed before, not against the scripts that work with the released version.
- Lesson: before the first change of a rule that has to guess what another program means, write the table: the scripts that people run in the rows, the rules in the columns, the released version in the first; and run each cell, on a local disk and on a share, with the
  script on another host too. What is worse than the released version in a row that works today is not built. Where two rows leave the same bytes and want different answers, the released rule stays, and the scripts get a way to say what they mean (`tsvz append`).
- Lesson: a wait can keep more apart than it was made for: this one also kept the list's rewrite to the pauses of the other host, which writes where it last saw the end of the file. Run a shorter one where the wait was long.

## 2026-12-31 TSVZ 5.38: what is said under a file's lock is said behind it
- Changed: a message of a thread that holds a store's file lock is kept until that thread has let go of it. All of them pass one function (`_say`), so none of the 30 places that say something had to change.
- Why we had to change: a program whose standard error is a pipe that is full and that nobody reads stands in its print for ever, and with it the lock that every other program waits for.
- Original design was wrong because: a print was taken for a step that ends.
- Lesson: no lock that others wait for is held over a write to somebody who may not read. Mend it in the one function that all of them pass, not at each place. Only the library's own locks: what a program holds by get_file_obj() can be held for ever, and what was said under it was never said.


## 2026-12-31 TSVZ 5.39: a scrub leaves the line that a program is within to that program
- Changed: where a plain file ends within a line as a `scrub` reads it (or a `clear` a `.tsvz` store), that front stays as it is, behind what is written, unless nobody else has the file open (a lease tells, on a disk of the machine's own; on a share, on a Mac and in another user's file it counts as left once nothing has come for a minute, as what a killed job left would else meet the next job's `>>`). It was dropped from a `.tsvz`
  store and got an end in a `.tsv` file. In a list of one column, whose last line is a job, and in a `.tsv` file with no other line, it still gets one.
- Why we had to change: beside a program that wrote 1,000 bytes every 40 ms, 192 rows were gone after some 300 scrubs of a `.tsvz` store (84 of them gave up), and 105 lines that nobody wrote were in a `.tsv` file; now none. tsvz-rs had the same fault up to 0.2.15.
- Original design was wrong because: a line without its end that stands still for 10 ms was taken for one that a killed program or an editor left. Most programs write in blocks where their output is no terminal, and pause within a line.
- Not changed: an append has no place for its row but behind that front, so it still cuts it off or ends it. And the same wait for a compressed job list was built and taken out again: it was worse beside a script that works today.
- Lesson: what may still be going on is not yours to clear away: leave it at the end, where its writer goes on with it. What only reads the same either way (a file that keeps its last line without an end) is no reason to touch it.


## 2027-01-01 TSVZ 5.39: who only reads a file does not go on with its last line
- Changed: a scrub (or a `clear` of a `.tsvz` store) now takes a left-over line unless a program has the file open for writing (a read lease, which Linux gives exactly then; on a share, on a Mac, in another user's file and for a root without `CAP_LEASE` the minute decides). It asked before whether anybody had the file open (a write lease).
- Why we had to change: beside a `tail -f` a killed job's line stayed at any age, and the next `>>` was joined to it (19 of 20 such rows lost; 5.38 none). A root in a container kept one for good in another user's file.
- Original design was wrong because: what was asked first, "does anybody have it open", was the wrong question. Only who can write the file can go on with the line, and a refusal that says nothing about that (`EACCES`) was taken for a program that holds it.
- Lesson: before you ask the system, say what you decide by the answer, and ask for exactly that; where it will not say, count that as not told, never as an answer.

## 2027-01-01 TSVZ 5.39: on NFS a lock does not make what the client keeps right
- Changed: on an NFS mount whoever has taken a store's lock reads the file past the client's pages (O_DIRECT, `_readsPast`) until the lock is let go of, also where it is opened by its name meanwhile, and writes by them as before (`_byPages`). What a `pop`, a `setdefault` or a `scrub` had read before the lock is compared once under it (but not where a compressed store read as damaged, nor where there is nothing to write: docs/limitations.md). A rewrite locks every
  byte but the last one that a file can have, in place of the whole file: that meets every lock of older versions and of tsvz-rs as before. A file that a program has from `get_file_obj()` is read and written as the program asks.
- Why we had to change: where programs on the file server itself and on a client wrote to one store, rows that were told as written were gone (5.36: 1 of 44,932; tsvz-rs 0.2.16, which locked the whole file for an append too, 1 to 3 in 10,000, under zero bytes), and two hosts were given the same row (5.38: 1 of 55,727) or both set a key.
  Shown by traces of the client's kernel: an answer to another program's open() or stat(), which the server gave before its own append, came behind the lock and counted, so an append went over that row; a page that was read by such a length had zero bytes for the row, and stayed; and while the server has left the file to the client (an NFSv4 delegation) the client grants
  a lock by itself and drops no page for it, so taking the lock twice, or looking at the length behind it (the first two forms of this cure, which lost 2 of 10,373 jobs in tsvz-rs), did not help.
- Original design was wrong because: it took a lock for a promise that what is read under it is the file as it is now. NFS promises that only for what is asked of the server after the lock.
- Lesson: as in docs/lessons.md. Two clients beside each other showed little: tsvz-rs 0.2.16 lost 44 of 16,793 jobs, 0.2.17 gave 1 of 9,368 rows twice, TSVZ 5.38 neither. The file server as a writer showed it within minutes, and the last of the three ways only after 10,000 jobs.

## 2027-01-01 TSVZ 5.39: what is read with O_DIRECT goes into memory that a fork shares
- Changed: each read past an NFS client's pages goes into an anonymous shared mapping of its own (`_readApart`) and is copied out, those of Python's file objects too (`_readsApart`). Off NFS nothing is read otherwise.
- Why we had to change: before the release a program in which one thread used a store on NFS, another called `os.fork()` in a loop and a third worked on other objects lost rows, or was given them twice (CentOS 7 and Rocky 8, NFSv3 and v4.1: 21 lost, 44 twice and 28 that nobody wrote so of 24,528; with the shared memory none of 21,330). `subprocess.run()` in the other thread does it too on Python 3.6 to 3.9, where it forks (3.10 and newer mostly use vfork there); it was run on 3.6.
- Original design was wrong because: it read into Python's own memory. After a fork the next write to a page of that gives the program a new page, and any other object may lie in the page where the buffer begins or ends; the kernel puts the bytes into the old one. open(2) says so, under O_DIRECT.
- Lesson: before you set a flag on a descriptor, read all that its manual page says of it, and who else uses what it touches: here the memory too. Memory that is shared has no copy that it can part from, so no fork is to be waited for.

## 2027-01-01 TSVZ 5.40: where one of two sources can be wrong, read the right one, in place of comparing them
- Changed: on an NFS mount every read of a store goes past the client's pages (`_openToRead`, O_DIRECT), in front of the lock too, and the comparison under the lock went, with all that it kept for it (`past`, `seen`, `doubt`, `_unchanged`, a `TSVZed`'s own). What was read before the lock counts under it where the file's number,
  length and times, which the server gives there, are what they were before that read, as on a disk; else the bytes are compared, as on a disk. Two things can still come between unseen, as on a disk: a rewrite and an append that leave the length as it was within one tick of the server's clock (1 to 10 ms). A time in whole seconds, as ext3 keeps it, says nothing of the rest of its second, so there a `TSVZed`'s rewrite, a scrub and a `pop`, `popitem` or `setdefault` compare the bytes under the lock, on a disk too. (A server's or a client's answer that takes no lock, such as "missing", still goes by the time there.)
  An `open()` asks the server for the length only where no program of this user has the file open already (NFSv4), and not with `nocto`: `_openToRead` looks for the file's end, which does ask. A `TSVZedLite`,
  made for one writer, has the client drop its pages as it opens the file, and then reads rows by them: past them each `lite[key]` would wait for the server.
  Two rules hold that up, wherever a store keeps such a look at a file for later. The look that is kept is the one from before the read, never one from after it: what came in between would count as known. And the one that it is
  compared with is asked of a file that was opened after the last look (`os.fstat`): what the client says of a name can be a minute old, and a server said "empty" by it.
- Why we had to change: on a host where a program kept a `.tsvz` store open for writing, `popitem` gave one of 121 jobs that another host added in a minute, and said for the rest that there was none (CentOS 7 and Rocky 8, NFSv3 and v4.1, every version): while somebody has the file open for writing, the client
  takes the new length and times and keeps the page that lacks the rows. The comparison of 5.39 was not made where the read had ended in damage (a `scrub` of a compressed store left out another host's rows), nor where the answer was that there is nothing to write (a `popitem` said "empty" while jobs were there). Before those, a review found four more in the same place: a file whose last line has no end was never equal,
  a killed program's half line stayed, a store of several parts was read whole under the lock, a `TSVZed` lost rows that were changed in place.
- Original design was wrong because: it took the page for right until something showed otherwise, and nothing that the client says shows it.
- Lesson: as in docs/lessons.md. What the comparison was there for, not to read from the server twice, cost more than it saved: an unchanged `.tsvz` file is now read once, and not again under the lock, but where its times are in whole seconds.

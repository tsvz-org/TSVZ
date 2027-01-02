# Limitations

Approved known limitations and deferrals. Reviewers: read this first, and don't raise these again.

5.19 was a fix-only release (decided 2026-12-04): what was planned for it went to 5.20.

### Some writers and readers still meet another process's rewrite part way
- Kind: known limitation
- What the operator sees: from 5.3 a reader of a `.tsv`-family file (`readTabularFile`, `tsvz get` and `read`, a
  `TSVZed`'s load, `reload()` and background read, `TSVZedLite`'s load, a `tsvz serve` handler) waits while
  another process rewrites the file under its lock, so a `del` of a key in that moment is no longer lost. It still
  can be in these cases:
  - the other writer empties the file before it takes the lock, or takes no lock: 3.39's and 4.9's rewrite of a
    compressed file and their `clear()` (`get_file_obj('wb')`), `scrubTabularFile`, `clearTabularFile`,
    `tsvz scrub` and `tsvz clear` from 3.39 to 5.0, `TSVZedLite` before 5.1, and other tools. A 5.3 reader can meet
    such a file empty (an empty store) or half written (a compressed one then usually reads as damage and is read
    again under the lock; a plain one does not);
  - the reader is TSVZ 5.2 or older, or tsvz-rs: it takes no lock and can see a 5.3 rewrite part way, as before (but a 5.31
    rewrite of a file that is not compressed says every row at each step, to it too).
    Restarting the program on 5.3 ends it;
  - where only `lockf` works (on Linux, a kernel or file system that refuses open file description locks: a kernel
    before 3.15, or a RHEL/CentOS 7 kernel older than 3.10.0-704, i.e. 7.0 to 7.4's own: the backport is in
    3.10.0-704, and 7.9's 3.10.0-1160 has them, checked on CentOS 7.9; elsewhere, a file
    system that refuses `flock`), readers take no lock, because a shared `lockf` would replace the process's own
    write lock; there a delete can still be lost, a read in another thread of the process can still drop a write's
    lock, and two threads' writes do not exclude each other (a new file's header can be written twice), as in 5.2;
  - Windows is unchanged: readers take no lock.
- Why: TSVZ cannot change older programs or other tools, and a writer that empties the file first or ignores the
  lock gives a reader nothing to wait on. On `lockf`-only hosts `lockf` is kept so that 3.39 to 5.2 writers stay
  excluded; `flock` would not exclude them on Linux.
- Revisit when: an operator loses a delete with only 5.3 or later programs on a file, still runs 3.39 to 5.0
  writers beside 5.3, or runs on hosts without open file description locks.
- Approved: 2026-11-02, the user chose "One known limitation (Recommended)" for older writers that empty the file
  before or without the lock, readers from 5.1 and earlier, and Python 3.6 forks, and "Keep lockf (Recommended)"
  for Linux without open file description locks; 2026-11-04, "Accept the wider entry (Recommended)" for this
  wording (readers from 5.2 and earlier, `lockf`-only hosts and Windows folded in); 2026-11-04, "Correct the wording
  (Recommended)" for the RHEL/CentOS 7 kernel range found on the EL7 test VM. Narrowed in 5.15: a Python 3.6 child
  that `fork()` made drops the locks it inherits too, since TSVZ's fork hook runs there (the user chose "Wrap it on
  3.6 (Recommended)", 2026-11-10).

### A running TSVZed of 3.39 to 5.2 cuts rows to its header's count when it reads its file again
- Kind: known limitation
- What the operator sees: a program on TSVZ 3.39 to 5.2 keeps a `TSVZed` open on a `.tsv`-family file whose line 1 is not
  the header it was given (it prints "Header mismatch" at the open), and the file holds a row wider than that header:
  `a\na\t\t1\nb\nb\n` under `id\tv`. Its first load shows the row whole (`[a, '', 1]`). When it reads the file again it
  cuts the row to the header's count (`[a, '']`), and its next rewrite writes the cut row, so the value is gone from
  the file. It reads again at its own `reload()` and whenever it follows a change of the file by another process: a
  rewrite or a scrub by any version (4.9 to 5.2), and also an append or a new modification time alone (3.39, 4.1). A
  scrub or rewrite by 5.14 is such a change as one by 5.13 is; because 5.14's compaction drops lines in more files, it
  writes where 5.13 wrote nothing in a few more (44 of 72,000 scrubs in the 5.14 final review's run), and in each the
  running store read 5.14's bytes exactly as it re-read the file before the scrub. A fresh open reads the row whole,
  before and after. 5.4 and later read the file again as they first read it.
- Why: TSVZ cannot change older programs: their reload starts from the column count their last read ended with, where
  their first load takes it from the file. Any write to the file sets it off, so no writer can avoid it.
- Revisit when: someone runs a 3.39 to 5.2 store beside newer writers on a file whose line 1 is not its header.
  Upgrading that program to 5.4 or later ends it.
- Approved: 2026-11-10, the user chose "KL, release 5.14 (Recommended)". The user did not ask for it explicitly; the 5.14
  final review found it.

### Reads that overlap without a pause can hold off a write that locks the whole file
- Kind: known limitation
- What the operator sees: several processes of TSVZ 5.3 or later read a `.tsv`-family file in a loop, so that one read or another is always under way. A write that locks the
  whole file waits for as long as they go on:
  - on Linux a rewrite or an append by a 3.39 to 5.2 program (in a test with three 5.3 readers looping, a 5.2 rewrite waited 24 s of a 25 s run and a 5.2
    append 23 s), and one by tsvz-rs (all versions up to 0.2.14). A rewrite from 5.3 on shuts a gate that stops new reads while it waits;
  - on macOS and other `flock` systems, any rewrite, and the appends that wait behind it: 18.8 s of a 20 s test run.
- Why: TSVZ cannot change older programs, and their whole-file lock is what keeps them excluded from 5.3 writes. `flock` has no byte ranges and so no
  gate: that needs a second lock on the same file that a reader holds only briefly; `flock` gives one lock per open file, and a separate lock file would
  add a file beside every store.
- Revisit when: an operator runs a 3.39 to 5.2 writer beside busy 5.3 readers and cannot upgrade it (running the writer on 5.3 ends it), or sees rewrites
  stall behind readers on macOS or BSD; or when tsvz-rs takes the lock in byte ranges, as TSVZ does.
- Approved: 2026-11-04, the user chose "Known limitation (Recommended)" for the older programs, and the same for `flock` systems (two entries up to 5.32). The
  words on tsvz-rs: 2026-12-26, chief's decision C1547, not the user's words. To undo, the user says: "end it in tsvz-rs 0.2.14 by a lock on ranges".

### A thread holding get_file_obj() waits for ever on another store of the same file
- Kind: known limitation
- What the operator sees: a thread that holds `get_file_obj()` of a `.tsv`-family store and then waits on another
  TSVZ store of the same file in the same process (its `reload()`, `close()`, a write, or its constructor's load)
  hangs: that store's writer thread waits for the lock this thread holds, which is let go of only at
  `release_file_obj()`. 5.2 hung the same way when the other store's job was a write; from 5.3 its reads wait too
  (on Linux only for the rewrite lock: a `get_file_obj()` in an `a` mode, or an `r` one without `+`, holds a lock that
  reads do not wait for, though under an `r` one they wait behind a rewrite that waits for it). A `readTabularFile` of
  the file in the holding thread itself does not wait.
- Why: the lock is held for the caller across calls, which TSVZ cannot see into; telling another store's thread
  that this thread's lock is its own would need a lock table across stores, the kind of in-process gate that 4.9
  removed after its hangs.
- Revisit when: someone holds `get_file_obj()` while working through a second store of the same file.
- Approved: 2026-11-04, the user chose "Known limitation (Recommended)".

### A second Ctrl-C at exit abandons a write in progress
- Kind: known limitation
- What the operator sees: a program that exits while a `TSVZed` rewrites a `.tsv`-family file waits for the write;
  a Ctrl-C then prints "TSVZ: the write to X is being finished; Ctrl-C again to abandon it". A second Ctrl-C ends
  the program at once and cuts the rewrite where it is, and memory, the good copy, goes with the process. From 5.31
  the file then still says every row that it held, and is only longer until its next rewrite (read a compressed one with 5.31:
  older versions stop at that place); what was set since the last append can be missing. Where the disk had no room for the
  text a second time, rows can be lost, or two mixed, as up to 5.30. A `kill -9` or a power cut during a rewrite does the same.
- Why: an operator who presses Ctrl-C twice wants out now, and an exit that refuses it blocks a clear intent.
  Writing a temporary file and renaming it over the store would survive it, but was rejected for the reasons in
  f329717 (mode, owner, links and other processes' writes lost).
- Revisit when: someone loses a store this way.
- Approved: 2026-10-24, the user chose "One writer thread (Recommended)", whose description said "At exit the
  program finishes a write in progress, and a second Ctrl-C abandons it." Narrowed in 5.31.

### A commit after close(), or in a forked child, that is cut just after its write writes its rows twice
- Kind: known limitation
- What the operator sees: a `TSVZed` has no writer thread once it is closed, nor in a child that `fork()` made, so its commit
  (a rewrite too) runs in the thread that asks, and the rows leave the queue only once they are on disk. A Ctrl-C, or a
  signal handler's `sys.exit()`, that lands between the two leaves them queued, and the next commit writes them again (177
  of 1,301 steps of a `.tsvz` commit on 3.14, 157 of 1,245 of a loose one; 5.19: 195 and 175). The last copy wins, so every read is right, and the file is longer
  until its next rewrite (a `.tsvz` file until a scrub). The exception: where another process writes one of those keys
  between the two copies, the older copy lands last. From 5.29 a forked child's exit makes a cut commit again itself.
- Why: kept queued until they are on disk, no row is lost to a cut (5.15). Telling whether the first copy is there needs a
  look at the file at every commit.
- Revisit when: someone sees another process's write lost behind a repeated older copy.
- Approved: 2026-11-10, the user chose "Approve as KL (Recommended)", and "Build it, skip extra copy (Recommended)" for a cut
  commit; widened 2026-11-12 to a handler's `sys.exit()` inside it: "Widen it (Recommended)". Narrowed in 5.20: a set, delete,
  pop or move is one step, so a handler that lands inside one has no line written twice (chief's decision C1003,
  2026-12-22). The sentence on 5.29: chief's decision C1428, 2026-12-25 (not the user's words; to undo: "QT53 again").

### A Ctrl-C while the writer thread reads another process's change waits for that read
- Kind: known limitation
- What the operator sees: when another process has just changed a big store's file, the `TSVZed` reads it again. A Ctrl-C
  during that read ends the program only once it is done, if a row or a rewrite is still to be written, or the store is in
  a `with` block or being closed (a `.tsvz` store may then read twice). 1.5M rows on a busy machine: 11 to 19 s; with
  nothing to write, 1 to 1.5 s. No row is lost. At the exit, a further Ctrl-C says what is being finished, and one more
  abandons it with the queued rows. A program that calls `close()` itself after the Ctrl-C waits too, with nothing to write:
  5.5 s at 500,000 rows, where the exit alone takes 0.5 s. A second Ctrl-C ends that wait at once, and nothing is lost.
- Why: a stopped read leaves memory without the other process's change, and whatever still uses the store then works on
  it: a waiting call, an exit handler, code after the `with` block. Finishing the read loses nothing. `close()` needs the
  read: the store can be read, changed and written after it.
- Revisit when: someone waits on it in real use. First route: stop it for `.tsvz` stores only, whose file is never written
  from memory.
- Approved: chief's decisions C1026, 2026-12-22, and C1094, 2026-12-23 (the `close()` a program calls itself), not the
  user's words: a known limitation, the exit as in 5.19. To undo, the user says: "a Ctrl-C must end a big TSVZ read at once".

### What is set or deleted after close() is not written by a second close() or the exit
- Kind: known limitation
- What the operator sees: rows set or deleted in a `TSVZed` after `close()` (or by a daemon thread once the exit has closed
  the store) are in memory and in the store's queue, and
  only `commitAppendToFile()` (or, for a `.tsv`-family file, `mapToFile()`, `hardMapToFile()`, `rewrite(force=True)`, or a
  plain `rewrite()` when one is due) writes them. A second `close()`, the program's exit and the end of the store do not
  (nor those of a process forked since), and say so once: "this store is closed, and N queued change(s) are not written to
  the file (set or deleted after close(), or left by a write that failed); commitAppendToFile() writes them". (Until 5.20
  they were dropped without a word. A program that ends by `os._exit()` says nothing, and a daemon thread's very last rows
  can go without that message. From 5.32 a daemon thread's `rewrite()`, `mapToFile()` or `hardMapToFile()` is not begun then:
  `commitAppendToFile()` writes its rows, with the rewrite that a commit needs.)
- Why: the queue holds deletes as well as rows. Written there, it would save a row set too late, but a loop that empties a
  closed store in memory (`popitem()` until it is empty) would then empty its file too, which no version has done.
- Revisit when: someone loses a row this way although the store said so.
- Approved: chief's decision, 2026-12-22 (C1006, widened by C1062), not the user's words.

### A write after close(), or in a forked child, can be cut by a Ctrl-C
- Kind: known limitation
- What the operator sees: a `TSVZed` has no writer thread once it is closed, nor in a child that `fork()` made, so
  a `rewrite()`, `mapToFile()` or `hardMapToFile()` called there runs in the caller's thread, as in 4.9. A Ctrl-C
  cuts the write where it is; if the program goes on, the next rewrite makes the file again from memory under the merge rule.
  From 5.31 the file says each of its rows wherever the write is cut (read a compressed one with 5.31: older versions stop at
  that place). Where the disk had no room for the text a second time, a Ctrl-C's cut is undone from 5.34 (the old text is
  put back); 5.31 to 5.33 could lose rows there.
- Why: calls after `close()` and writes from forked children are rare, and covering them means starting a writer
  thread again in both cases, with its lifetime to get right.
- Revisit when: someone writes through a closed store or from a forked child and hits it.
- Approved: 2026-10-29, the user chose "Known limitation (Recommended)". Narrowed in 5.31 and 5.34.

### A Ctrl-C in a store's clear() after close(), or in a forked child, can leave memory empty and the file full
- Kind: known limitation
- What the operator sees: a program calls `clear()` on a `.tsvz` store that is closed, or was inherited by a forked child,
  and catches a Ctrl-C there. The store then shows no row, and the file still holds them all: a `reload()` brings them back.
  No row is lost. About half of the Ctrl-Cs that land in such a call do this on Python 3.14. A `.tsv`-family store's `clear()`
  can do it too, at 149 of its 2,690 steps. A running store never does: its `clear()` runs on its writer thread. (5.19 the
  same.)
- Why: memory is emptied first, as the queue is listed, so that no row set meanwhile is lost from both; the file is cleared
  after, in the thread that asks. Ending it means moving those writes to another thread, as in the entry on a signal
  handler's set below.
- Revisit when: someone meets it.
- Approved: chief's decision C1041, 2026-12-22, not the user's words. To undo, the user says: "TSVZ must survive a signal at
  any instant in a closed store and a compressed hold".

### A second Ctrl-C inside a set's clean-up, or a Ctrl-C in a write made after close() or in a forked child, can leave a lock held
- Kind: known limitation
- What the operator sees: a program that catches a Ctrl-C and goes on.
  - Two Ctrl-Cs microseconds apart, the first in a change being made again alone or in a move to the beginning, the second as
    it lets go of the store's lock: the main thread keeps the lock until its next commit, `reload()` or `close()`, or the
    exit, and other threads' changes and the store's background writes wait.
  - After `close()`, or in a child that `fork()` made, a store has no writer thread, and `commitAppendToFile()`,
    `rewrite()`, `mapToFile()`, `clear()` and `reload()` run in the thread that asks. A Ctrl-C there can leave the store's lock
    held in the same way. Two Ctrl-Cs about 1 µs apart, the first cutting a rewrite's unlock and the second landing as it
    closes the file, leave the file open and locked under the traceback (simulated, Python 3.6 to 3.14), and the program's next
    commit of that store then waits for ever. What the cut write leaves in the file is the entry "A write after close(), or in
    a forked child, can be cut by a Ctrl-C" above.
- Why: whatever lets go of a lock is itself code a second Ctrl-C can land in; calls after `close()` and writes from forked
  children are rare.
- Revisit when: someone hits it.
- Approved: 2026-11-10, the user chose "Approve as KL (Recommended)" on the question: "One rare case is left, for a
  program that catches Ctrl-C and keeps running: a second Ctrl-C landing inside the cleanup that lets go of the lock,
  or a write after close() or in a forked child, can still leave a store's lock held, and another thread then waits
  for ever (as in 5.12)." The wording is the 5.13 final review's, which adds the `writeLock` case: its hang hits the
  program's own next commit, not only another thread. Widened 2026-11-12 to a handler's `sys.exit()` that lands as a
  write takes `writeLock` on Python 3.14; the user chose "Widen it (Recommended)".
  Narrowed in 5.20. A set, delete or pop holds the store's lock only where it is made again alone (C1003). From Python 3.10 a
  write takes `writeLock` in the C call that records the take, inside the `try` that lets go of it, so neither a caught
  Ctrl-C nor that handler leaves it held (up to Python 3.9 a write takes it by `with`, and a Ctrl-C that lands as that block
  ends still can, and the program's next commit then waits for ever; the handler's case is the next entry): the README's
  handler (set, commit, `sys.exit()`) in a commit loop, 8,000 real signals on Python 3.14, hung in 28 runs on 5.19 and in
  none on 5.20.

### On Python 3.6 to 3.9 a signal handler that ends the process inside a store's own write can still hang, in a few of 8,000 signals
- Kind: known limitation
- What the operator sees: in a store with no writer thread (a forked child's, or one after `close()`), a signal handler that
  sets a row, commits and ends by `sys.exit()` (the README's handler) lands inside the store's own write; its commit is
  put off and made as the write ends (5.17). Up to Python 3.9 the interpreter checks for signals after the instruction
  that ends a `try` or `with` block, so one instruction at the end of each block of the write's clean-up is outside
  every clean-up. A signal that lands there leaves the locked file open under the `SystemExit`'s traceback (or `writeLock`
  held, at the end of its `with` block): the handler's commit waits for that lock for ever, and the process does not end.
  The README's handler in a set-and-commit loop, a real SIGUSR1 from another process, a closed store and a forked child,
  4,000 runs each: 2 of 8,000 hung on 3.6 in each of two such runs (three of the four at the file lock, one at
  `writeLock`), 2 on 3.9 and none on 3.10. From 3.10 a signal is taken only after a call and at a loop's back jump (and at a function's
  entry, on every version), so none lands between a block's last instruction and the next: a timer's signal into a
  function with a `try` and one with a `with`, 3 million calls each, left the `finally` unrun 367 to 755 and 286 to 612 times and
  the lock held 125 to 384 and 189 to 432 times on 3.6 and 3.9 (three runs of the same `gap.py`), and never on 3.10 and
  3.11. The handler's runs hung in none on 3.11 and 3.12 (none
  in 8,000 each), and in none on 3.14 from 5.20 (the lock-held entry). The 5.17 build before this fix (a581b13)
  hung at 230, 220 and 195 of 8,000 on 3.6, 3.9 and 3.10, and 5.16 at about 3 of 4 (3.14).
- Why: the interpreters are end-of-life, kept so the tools still run on them. The file-lock part could be closed by
  arranging each write's `try` (the review of the third fix round, by reading the 3.6 and 3.9 bytecode; not built or run): the file
  stored inside the `try` whose `finally` closes it, before it is locked; the unlock the last step of every path out of
  that `try` (the normal end, each early return and each `except` that ends normally); the close in the `finally`; so
  `_openLocked` could no longer be the step that locks and returns the file (on 3.9 its `return f` falls outside its
  `except`). One signal then leaves at most an unlocked open file. That restructures all four functions of the write path
  that 3.11 and later run, every return and `except` path of each, for 2 of 8,000 signals on end-of-life
  interpreters. The `writeLock` part needs more than a `try`: the end of a `with` block is the gap, and a plain `Lock`
  has no owner for a `finally` to test. (The take that 5.20 records on Python 3.10 and later was tried on 3.6: 23 of 8,000
  hung, where the `with` hung 6, as a `finally` has more steps. So up to 3.9 the `with` stays.)
- Revisit when: someone hits it where they cannot move to Python 3.11 or later, or a closed store or a forked child gets a
  writer thread.
- Approved: 2026-11-12, the user chose "Known limitation (Recommended)" on the 5.17 design check's question: Python 3.6
  to 3.10 keep a few hangs in 8,000 real signals that no arrangement of `try` removes. Re-approved 2026-11-12 after the
  reason was corrected (3.6 to 3.9, and an arrangement exists for the file lock): the user chose "Known limitation,
  corrected (Recommended)".

### A forked child writes nothing at its close or exit when its parent held get_file_obj() at the fork
- Kind: known limitation
- What the operator sees: a child that `fork()` made while its parent held the store's file through `get_file_obj()`
  sets rows on that store. Its `close()` and its normal exit leave them unwritten, and say so once: "the rows this
  forked child set are not written at its close or exit: its parent held the file (get_file_obj) at the fork;
  commitAppendToFile() writes them". That holds even when both have let go of the file since: the close makes no
  rewrite or sync either, which wait for the file's lock. So let go of the file (`release_file_obj()`) before forking;
  or commit in the child, which writes once the parent lets go of the file (and waits for ever if the parent holds it
  while it waits for that child). A commit in the parent before the fork writes none of the child's rows. (The 5.15
  re-review's probe, Python 3.14 and 3.6, `.tsv` with `rewrite_on_exit` and `.tsvz`: a release before the fork wrote
  the child's row in every case; a commit before it, never.)
  - A store with neither `rewrite_on_exit` nor a sync pending at the close: 5.14 the same, without the message.
  - A store with `rewrite_on_exit` (`.tsv`), or with a sync pending at the close (another process's change not yet
    followed, both kinds): 5.14's close wrote the rows by that rewrite or sync once both had let go of the file; where
    the parent still held it and waited for the child, it waited for ever on 3.14 and wrote through the lock it
    inherited on 3.6. 5.15 writes nothing there and ends (the 5.15 final review's probe, run again on its fixes, on
    Python 3.14 and 3.6).
  - A child that calls `commitAppendToFile()` itself while its parent holds the file and waits for it: on Python 3.6
    5.14's child wrote, through the copy of the parent's lock it inherited; 5.15's waits for ever, as 5.14's already did
    on 3.7 and later, since 5.15's fork hook drops the inherited locks on 3.6 too.
  - With `monitor_external_changes=False` too (5.16), a child's `move_to_end()`, and its `checkExternalChanges()`
    followed by `rewrite()`, wait for ever while the parent holds the file and waits for the child, as a default
    (monitoring-on) child's already did in 5.14 and 5.15; a monitoring-off child's returned before, and left its move
    unwritten. They wait where they follow a change to the file (one since the child's store last read or wrote it)
    and the parent's hold keeps that read or its commit out:
    - a hold in a mode without `a` (`'r+b'`, `'wb'`), which takes the rewrite lock and so holds off the read (a
      `'wb'` hold empties the file, itself a change to follow);
    - any hold where the file lock is a whole-file `flock`: POSIX systems other than Linux (by reading);
    - rows the child queued itself, which the follow commits, waiting for the parent's append lock.

    On Linux a child with nothing queued reads beside the default `'ab'` hold, since an append lock takes byte 1 and a
    read bytes 2 and 0 (`_lockFile`), and the call returns; with no change to follow, nothing waits. (The 5.16 final
    review's `s/held.py`, Python 3.14 and 3.6: 3 of 6 mode and operation cases never end, where 5.15 and 5.14 ended in
    all 6. The 5.16 docs pass's `held2.py`, the same Pythons, with the change made apart: with a change to follow,
    under `'ab'` only the cases with rows queued wait and under `'r+b'` all do; with none, no case waits; `'wb'`, on
    3.14, waits in all 6. macOS: the suite's test of 5.17, below, on macOS 26 with Python 3.12 and 3.14, where the lock is
    a whole-file `flock`: the `'ab'` hold with a change to follow waits there too, as stated.)
  - On Python 3.6 the same holds for a child in which TSVZ's fork hook did not run, because a library replaced
    `threading._after_fork` without calling the one it replaced: that child also keeps 5.14's other behaviour (its
    commit writes the rows the parent had queued too, and it keeps the locks the parent's threads held), and its
    message ends "no fork hook ran in it".
  - From 5.17 the same holds for a child's own child, and any later one, where an ancestor held the file at an earlier
    fork: the message ends "an ancestor held the file (get_file_obj) at an earlier fork". 5.15 and 5.16 took the
    grandchild for one whose parent held nothing, and its exit waited for ever for the grandparent's lock while the
    grandparent waited for the child and the child for it (5.14's children wrote nothing at their exit, and ended).
    That is the first half. The second: a grandchild cannot tell whether its ancestor still holds the file and waits for
    it, so it writes nothing where the ancestor let go of the file long before, and 5.16's wrote its row there (the 5.17
    final review's `gcrel.py`: a process holds `get_file_obj()` across the fork of a child, lets go of it and does not
    wait; the child forks a child of its own, which sets a row and ends normally: the row is in the file in 5.16, and in
    5.17 it is not, and the grandchild says so once; Python 3.14 and 3.6). So let go of the file before forking, as for a
    child.
  - From 5.17 a forked child's `rewrite_on_exit` is False (a child takes none of its parent's single-writer settings),
    so the bullet above about a store with `rewrite_on_exit` is a child that set it again.
  - The suite pins the waits above, in the cases `held2.py` ran
    (`test_a_forked_child_whose_parent_holds_the_file_waits_only_where_its_known_limitation_says`, from 5.17): a change
    that ends one fails there, and this entry changes with it. It pins the grandchild's silence too, both halves
    (`test_a_forked_childs_own_child_writes_nothing_at_its_exit_where_an_ancestor_holds_the_file` and
    `..._even_once_the_ancestor_let_go_of_the_file`).
- Why: the child cannot tell whether its parent waits for it while holding the file. A write there waits for the
  parent's lock, and a parent that waits for the child (`waitpid`) would then never let go: the 5.15 plan's first
  design hung there (measured), as 5.14's close did with `rewrite_on_exit` or a pending sync. A child with no fork
  hook may hold a copy of a lock a parent's thread held, and its close would wait for ever on it.
- Revisit when: someone needs those rows written and cannot commit.
- Approved: 2026-11-10, the user chose "Approve as KL (Recommended)": a forked child writes nothing at close or exit
  when its parent held `get_file_obj()` at the fork, and warns once. The Python 3.6 child with no hook is the case the
  user's pick "Wrap it on 3.6 (Recommended)" named: that child keeps 5.14's behaviour and says so once. Widened
  2026-11-11; the user chose "Widen KL-c (Recommended)" (KL-c: this entry's label in the reviews): a child whose parent
  held the file at the fork writes nothing at its close, even when both have let go of it since, for the stores with
  `rewrite_on_exit` or a pending sync, where 5.14 wrote the row. (The question's advice was "write before forking, or
  close the store in the child explicitly"; a `close()` in such a child writes nothing, and a commit before the fork
  writes none of the child's rows, so the advice here is the 5.15 re-review's: let go of the file before forking, or
  commit in the child once the parent has let go.) The Python 3.6 child whose explicit commit now waits for ever while
  the parent holds the file and waits for it: the user chose "Ship it (Recommended)", 2026-11-11. Widened again
  2026-11-11 (the 5.16 final review); the user chose "Approve the widening (Recommended)": with
  `monitor_external_changes=False` a forked child's `move_to_end()` (and `checkExternalChanges()` followed by
  `rewrite()`) waits there too, as a default child's did. The same day the docs pass after the 5.16 re-review stated
  when it waits (a change to follow, and a hold that keeps the read or the commit out), from a second-opinion review:
  that narrows what was approved, and changes no behaviour. Widened again 2026-11-11 (the 5.17 final review); the user
  chose "Approve the widening (Recommended)", with both halves put to them: a grandchild (or a later descendant) writes
  nothing at its close or exit where an ancestor held the file at an earlier fork, so it no longer waits for ever for a
  hold the ancestor still has; and one whose ancestor let go of the file long ago no longer writes its rows at its
  close or exit either, where 5.16's wrote them.

### After a parent's failed rewrite, a forked child no longer mends the file
- Kind: known limitation
- What the operator sees: a store's rewrite fails (a full disk, an I/O error), the program forks, and the parent ends without getting
  one through (a daemon's `os._exit`, a kill). The child's `close()` or normal exit only appends its own rows; 5.16's made the file
  again from its memory. From 5.31 the file then says every row that it held, as a rewrite puts its text behind the old one before it
  writes over that. It can still be damaged where the disk had no room for the text a second time, an I/O error came as it was
  written over the old one and the old text could not be put back either (5.34, and the error then says so; 5.31 to 5.33 did not
  try), or where a parent on 5.30 or older failed: a read of a compressed file then gets some rows as they were before that rewrite, and misses others.
- The way out: call `rewrite(force=True)` in the child (up to 5.28: set `rewrite_on_exit` again there). It mends a compressed file
  only where the parent appended nothing after the damage. Opening the store after the fork mends nothing.
- Why: a forked child takes none of its parent's duties to the file (the 5.17 design check; the user's pick "Take H2
  (Recommended)"): the parent writes the file too, and a child that took the failed rewrite to try again made the parent
  overwrite the child's rows. The child cannot tell a parent that will mend the file from one that will not.
- Revisit when: someone needs it. The next entry is the same design question for the remake a failed rewrite leaves, and
  the two are designed together.
- Approved: 2026-11-11, the user chose "Known limitation (Recommended)" on the 5.17 final review's question: after a
  parent's failed rewrite, a forked child no longer mends the file; the README and its upgrade note say so, with the
  workaround. Widened 2026-11-12: the user chose "Widen W1 with the facts (Recommended)". Narrowed in 5.31, which ends
  the cases that it added.

### A forked child keeps the remake its parent's failed rewrite left, and makes the file again over a live parent's
- Kind: known limitation
- What the operator sees: another writer leaves damage in a `.tsv.gz` file. The store makes the
  file again from memory, and that fails part way (a full disk), and the program then forks. The child sets a row, and its
  commit or close makes the whole file again from its own memory.
  - A parent that still lives takes that for a change it cannot merge ("Overwriting external changes") and writes its own
    memory over it: the child's row is lost.
  - With a parent that has ended, the file stays as the child made it: every row reads right, the child's too.
- Why: each process holds a good copy and cannot tell which of them will write it. A build that asked whether the parent
  had ended brought deleted rows back. The best route known is 55 lines more: it is right in 31 more of 200 cases and still
  wrong in 28, and in four of those it loses the child's own row, which is kept today. Nobody is known to have lost a row
  this way.
- The way out: with a parent that lives, let the parent write the row. Where the parent has ended, the child's commit or
  close makes the file again by itself.
- Revisit when: someone loses rows this way.
- Approved: chief's decision C1093, 2026-12-23, not the user's words; as in 5.16 to 5.20. To undo, the user says: "TSVZ: a
  forked child leaves the repair to a living parent".

### A call a signal handler puts off inside a store's own write is lost when the handler ends the process by os._exit
- Kind: known limitation
- What the operator sees: in a store with no writer thread (a forked child's, or one after `close()`), a signal
  handler's `commitAppendToFile()`, `reload()`, `clear()`, `clear_file()`, `rewrite()`, `mapToFile()`, `hardMapToFile()`,
  `checkExternalChanges()` or `move_to_end()` where it follows the file first (of a `.tsv`-family store; a `.tsvz`
  store puts off only its commit, `reload()`, `clear()`, `clear_file()`, and a `rewrite()`'s commit and reload) that lands inside the store's own write
  is made as soon as that write ends, unless a Ctrl-C ended it (5.17; a Ctrl-C drops it, and a commit's rows stay
  queued for the next commit). A handler that makes such a call and then ends the process by `os._exit()`
  never lets the write end, so the call is not made: set a row, commit and `os._exit(0)` in the handler, and the row is
  not written. By `sys.exit()` the exception unwinds through the write, which makes the calls put off first, and the
  row is written, but for one case where the call waits for ever and the process does not end: on Python 3.6 to 3.9, a
  signal that lands at the end of a `try` or `with` block leaves the
  file locked, or `writeLock` held (2 of 8,000 on 3.6; the entry on Python 3.6 to 3.9, above). 5.16 waited for ever at the commit, so
  neither wrote it (the 5.17 final review's `hs.py`, cases `exit` and `sysexit`, Python 3.14 and 3.6), and at 127 and 121
  of 160 real signals altogether (the round-2 review's `rs2`). The README says: end by `sys.exit()`, not `os._exit()`.
  - The suite pins it (`test_a_signal_handler_that_ends_the_process_inside_a_stores_own_write_keeps_its_commit_only_by_sys_exit`).
- Why: the call waits for the write it landed in, and that write never returns; running it at once, inside the write,
  is what waited for ever.
- Revisit when: someone ends the process from a handler inside such a write and cannot use `sys.exit()`.
- Approved: 2026-11-11, the user chose "Approve as KL (Recommended)" on the 5.17 final review's question: a put-off call
  is lost when the handler ends the process by `os._exit`.

### A signal handler's set inside a forked child's or a closed store's own write can leave memory apart from the file
- Kind: known limitation
- What the operator sees: a `TSVZed` that is closed, or was inherited by a forked child, writes in the thread that asks. A
  signal handler that sets, deletes or moves a row of that store just inside such a write can leave memory and the file
  apart: a new row in the file and not in memory, say, or a deleted one still in memory. One inside a `reload()` can also make
  that call raise `RuntimeError` or `KeyError`. A `reload()` after it makes memory the file again. A running store never does
  this: its writes run on its writer thread. (5.19 the same. A handler's set or delete at each step of a closed store's
  `reload()` on 3.14: apart at 170 to 258 of about 3,500 steps, an error at 34 to 77, and none after one more `reload()`. A set at each step
  of a closed `.tsv` store's `clear()`: apart at 80 of 2,690, in 5.19 at 44 of 2,606.)
  From 5.20 a handler's set inside `mapToFile()` or `hardMapToFile()`, as they take in another process's newer row of its
  key, can also lose the handler's row to that one, in memory and in the file alike (5.19 wrote memory over the file there).
  - A commit, `reload()`, `clear()` or rewrite that the handler calls there is made once the write has ended (5.17), so
    what the handler does next comes before it: a row set after its `clear()` goes with the clear, a read after its
    `reload()` sees the old row, and a `move_to_end()` of a key it then deletes reports "Failed at _move()" later in place
    of the `KeyError`. A second handler's call can come between two such calls of the first.
  - A row that a handler sets or moves inside the last commit of a forked child's `close()` or exit stays in memory only,
    and so does one inside a closed store's commit until the next `commitAppendToFile()`.
  - A process that the handler forks inside a closed store's write has its own commit of that store put off until the write
    ends (lost if it ends inside the handler by `os._exit()`), and where it returns from the handler into that write, it
    makes the calls that wait there a second time (a `clear()` among them empties the file of what its parent wrote since).
    One forked inside a forked child's commit that returns into it can report that commit as failed ("pop from an empty
    deque") though every row is in the file.
- Why: ending it means moving those writes to another thread, which brought waits for ever of its own when it was tried, one
  of them in a running store.
- Revisit when: someone meets it.
- Approved: chief's decision C1041, 2026-12-22, not the user's words. To undo, the user says: "TSVZ must survive a signal at
  any instant in a closed store and a compressed hold".

### A Ctrl-C caught as release_file_obj() begins can leave writeLock held, and the store's next commit then waits for ever
- Kind: known limitation
- What the operator sees: a program holds the store's file with `get_file_obj('ab')`, writes, lets go of it with
  `release_file_obj(f)` in a `finally`, and catches `KeyboardInterrupt` and goes on. A Ctrl-C lands at `release_file_obj()`'s entry, before any
  of its steps. `writeLock` and the file lock stay held, and the next
  commit and the commit at exit wait for ever. Of 960 caught real SIGINTs a run (`gfoki`): 2 on 3.14 and 3 on 3.11
  (tmpfs), none on an XFS disk (5.17); 1 to 5, 4 to 5 and 0 to 1 on 5.18 (three runs each, two on the disk); 5.16: 3; 3 to
  6 and 2 to 6 on 5.20 (six runs each, tmpfs), the only place left where it hung.
  From 5.18, on Python 3.11 and later, the rest of `release_file_obj()` lets go of everything wherever one Ctrl-C
  lands (run on 3.11, 3.12 and 3.14).
  - On Python 3.6 to 3.10 the same program hangs after 8 to 25 of 960 caught Ctrl-Cs (6 to 13 on 3.11 and 3.14; 5.17:
    about 330; 5.20: 10 to 19 on 3.6, 13 on 3.9 and 5 on 3.10). Besides the entry (and, until 5.20, just after `get_file_obj()` took the lock), a Ctrl-C there can land between two steps of `get_file_obj()` or
    `release_file_obj()`, its read of the locked file among them (1 to 6 of 960 on 3.6 and 3.9), or in the program's own
    code between `get_file_obj()`'s return and its `try` (1 to 9 of 960), which no code of TSVZ's can close.
- Why: `_fileObjHeld` is still True there, so no test can tell the leftover from a program that still holds the file.
  `get_file_obj()` is the 3.39 compatibility API, which the store's own writes do not use, and
  this is a few in a thousand Ctrl-Cs caught in a tight loop of it.
- Revisit when: someone hits it, or the store gets a way to tell a leftover from a hold.
- Approved: 2026-11-12, the user chose "Known limitation (Recommended)" on the 5.17 re-review's question: a Ctrl-C at
  `release_file_obj()`'s entry can leave `writeLock` held, and the store's next commit then waits for ever. Widened
  2026-11-13: the user chose "Known limitation (Recommended)" on the 5.18 final review's question: on Python 3.6 to 3.10 a
  caught Ctrl-C around `get_file_obj()` can leave the write lock held a little more often than on 3.11 and later (17 to 22
  of 960 against 9 to 12; 5.17: about 330). Figures from more runs 2026-11-14: the user chose "Update the figures to the
  runs (Recommended)" on the 5.18 review's question: on Python 3.6 to 3.10, 8 to 25 of 960 against 6 to 13 on 3.11 and
  3.14, the same for the build approved on 2026-11-13 and for 5.18 as released.

### A Ctrl-C caught while release_file_obj() closes a compressed hold's codec writer loses what was written through it
- Kind: known limitation
- What the operator sees: a program writes rows through `get_file_obj()` of a compressed store (a codec's writer over the
  locked file) and catches a Ctrl-C that lands inside that writer's close in `release_file_obj()`, part way through. The rows
  of that hold are not in the file: a small member leaves nothing, and no warning; a larger one, or a text hold (whose
  wrapper flushes the codec first), leaves a member cut short, which later reads skip with a warning. The locks are let
  go of and nothing is written after the unlock, so the program can write the rows again.
  Caught Ctrl-Cs in a tight loop of small `.tsv.gz` holds, 960 a run: 138 lost their row on Python 3.14 and 81 on
  3.11, as in 5.19.
  - From 5.20, on Python 3.11 and later, a Ctrl-C anywhere else in `release_file_obj()` after its entry still writes the
    rows under the lock: a plain file's hold, and a compressed one cut before its codec writer's close began (with gzip on
    Python 3.12.10, 3.13.3 and later, also one that lands as that close marks itself closed).
- Why: a codec writer's close (`GzipFile`, `BZ2File`, `LZMAFile`, `ZstdFile`) that a Ctrl-C cut cannot be run again: it
  marks itself closed whatever its writes did. Writing what it left would put a member cut short in the file.
  Ending it needs a codec close of TSVZ's own, or the release on another thread, which
  waited for ever where a signal handler let go of the file inside the program's own write.
- Revisit when: someone writes through a compressed hold.
- Approved: chief's decision, 2026-12-22 (C1041, widened by C1062), not the user's words. To undo, the user says: "TSVZ must
  survive a signal at any instant in a closed store and a compressed hold".

### A store of a relative path can miss its file while another thread changes directory, or once its directory is renamed and the program has left it
- Kind: known limitation
- What the operator sees: a program opens a store by a relative path. If another thread calls `os.chdir()` in the
  instant a write opens the file, that row can land in a new file in the other directory, with no message (a client
  writing without pause beside 6,000 changes: 443 of 76,274 rows; 5.19: 53,010 of 88,053). The store's own writer thread
  is such a thread: a one-thread program that sets a row and then changes directory can meet it too (6 of 2,297 rows of a
  `.tsv.gz` store; 5.19: about half). If a change of directory lands in the
  instant an open or a reload looks for the file, the store can come up empty, or show the other directory's store of
  that name, until it is read again (a client with no handler: once a file is made or removed in its directory). A strict
  store can raise "Header mismatch" or `FileNotFoundError` there instead. Beside a thread that changes directory without
  pause, 46 of 720 opens of a 60,000-row store came up wrong (5.19: 247). A row the program then sets because it found none
  replaces the one in the file. If the
  directory is renamed and the program is no longer in it, writes fail and are reported, or go to the old name if a
  directory was made there again. On macOS a program in a directory below one it may not read cannot ask for its own
  path: a store opened there by a relative path does not stay with its file after an `os.chdir()`, and a `.tsvz` store's
  and a client's writes there fail and are reported, as in 5.19.
- Why: the working directory belongs to the whole process, and following it exactly needs an open directory handle
  passed through every open. 5.19 was wrong in both cases after any `os.chdir()`.
- Revisit when: someone hits it. An absolute path avoids the first case.
- Approved: chief's decision, 2026-12-22 (C1028, widened by C1062), not the user's words. To undo, the user says: "a TSVZ
  store opened by a relative path must never lose its file".

### A parent that forks and ends by os._exit does not write the rows it queued last
- Kind: known limitation
- What the operator sees: a program sets rows, forks a child that outlives it, and ends by `os._exit`, as a
  daemonizing double fork does. The rows it queued in its last `append_check_delay` before the fork (0.01 s by
  default) are written by neither: the child drops them at the fork, since a parent normally writes them. In 5.14 the
  child's explicit `commitAppendToFile()` wrote them (twice where the parent wrote them too), and its close and exit
  wrote nothing, its own rows included; 5.15 writes the child's own rows there. The README says: commit before
  forking a child that outlives its parent.
- Why: the child cannot tell a parent that will write them from one that will not. Committing in a hook before every
  fork would cost a write and an fsync per `os.fork()`, and would wait for ever where the forking thread holds the
  store's lock or its file (`get_file_obj()`).
- Revisit when: someone loses rows this way.
- Approved: 2026-11-10, the user chose "Approve as KL (Recommended)": a parent that forks and ends by `os._exit`
  loses the rows it queued last; the README says to commit before forking.

### A compressed file whose text has no final newline takes an appended member as lines of its own
- Kind: known limitation
- What the operator sees: a `.tsv.gz` (or `.bz2`, `.xz`, `.zst`) written by hand or by another tool whose text
  does not end in a newline: when TSVZ up to 5.30 or another tool (`gzip >>`) appends a member, a `TSVZed` reading it from where it left off
  takes the member's first line as a row of its own, where a full read joins it onto the file's last line. Memory
  then holds one row more than a reopened store, until its next full read. TSVZ always ends its lines.
- Why: only hand-made files are affected; fixing it means tracking whether the decompressed text ends in a newline, in two places.
- Revisit when: someone keeps compressed stores written by another tool.
- Approved: 2026-10-29, the user chose "Known limitation (Recommended)". Narrowed in 5.31, whose own appends to such a file begin a new line.

### A compressed rewrite by 5.30 or older that was killed can bring old rows back
- Kind: known limitation
- What the operator sees: a rewrite of a compressed `.tsv`-family file **by 5.30 or older** that was killed (kill -9, no memory, a power cut) leaves some
  of its new members and then the old file's bytes from there on. A read leaves out the member at that place, with a warning, and reads the old
  members after it. Rows then come back as they were before the rewrite, and so does a key whose delete was not in the file yet (a delete made just
  before that rewrite, or a clear); the next write of a `TSVZed` that read them keeps them (and a copy of the file). In six rewrites of
  160,000 keys, each cut at a random place behind its first member, 136,773 keys on average read right and 4 with an old value. Cut in its first member, which in a small store is
  the whole text: 150 `.tsv.gz` stores of 200 to 5,000 keys gave 54% of their keys, as they were before the rewrite, where 5.30 read none. A rewrite by
  5.31 that is cut says all its rows.
- Why: decoding cannot tell what a killed rewrite left from a member that was damaged otherwise, behind which the members are good.
- Revisit when: somebody meets such a file.
- Approved: 2026-11-04, the user chose "A: stop if first member (Recommended)". Narrowed in 5.31 to what older versions left, and widened to the first member:
  2026-12-26, the user chose "Read on (Recommended)", which reverses that pick. The question they answered said that no deleted key came back; the clause on a
  delete that was not in the file yet, or a clear, was not part of it.

### Behind a damaged first block, a program that gives no header can show deleted keys again
- Kind: known limitation
- What the operator sees: a small compressed `.tsv`-family store whose header and first rows stand in the damaged block, where the first line behind
  it is a delete, read by a program that gives no header: the file is taken for one of a single column, and each key deleted there shows as a row
  with no value. A `TSVZed` that writes the file again keeps those rows, and a copy of the file as it was. Each read says that a block was damaged and
  that line 1 was in it. 5.30 reads nothing of such a file. Where no block of the file can be read at all, a `tsvz delete` without a header has
  nothing to take the columns from either: it appends the deletion line and exits 0, and that line then reads as a row of the key, which a `popitem`
  can give out (with the header it exits 1 and writes nothing).
- The way out: give the header; a scrub of the file with it (`--x-header`) first.
- Why: nothing left in the file says how many columns it has. To look further ahead takes a second pass in each reader.
- Revisit when: someone meets it with a store whose program cannot give a header.
- Approved: chief's decision C1545, 2026-12-26 (not the user's words; to undo: "deleted keys must not show again behind a damaged first block"). It
  comes from the user's answer of 2026-12-26, "Read on (Recommended)". Asked for: no.

### A rewrite without --x-header can put a row equal to H on line 1
- Kind: known limitation
- What the operator sees: a `TSVZed` that makes a damaged, removed or emptied header-less `.tsv`-family file again can
  put a row equal to a header H on its line 1 (`a\t1\nid\tv\na\t\n` becomes `id\tv\n`). In a file of one column a delete, a `tsvz delete`'s
  too, can do so where H is a single cell (`a\nid\nb\n`, delete `a`, H `id`). After that, `tsvz`
  commands with `--x-header H` take that row for the header: `tsvz keys --x-header 'id\tv'` shows nothing, though the
  row stays in the file and reads without `--x-header` show it. Scrubs (`tsvz scrub`, `scrubTabularFile`, a handler)
  and any other `TSVZed` rewrite of a healthy file never change line 1 (a scrub adds a header you pass with
  `verifyHeader=False`, which is not a row; a `TSVZed` rewrite widens a line 1 that is the start of its header).
- Why: a write from memory, or a delete taking line 1 out, does not know the header the CLI is given later.
- Revisit when: an operator meets it after one of those writes.
- Approved: 2026-11-03, the user chose "Known limitation (Recommended)". Narrowed in 5.5 (the scrub and a TSVZed
  rewrite of a healthy file keep line 1). Corrected in 5.32, not by the user: `tsvz delete` does it too.

### Readers given other arguments than the scrub's can see a different file after a scrub or a rewrite
- Kind: known limitation
- What the operator sees: a scrub (`scrubTabularFile`, `tsvz scrub`, a `tsvz serve` handler), and a `TSVZed`
  rewrite of a healthy file (which compacts it the same way), decide which lines are dead with their own reader:
  its header, defaults and column count. A reader given other
  ones can see another file afterwards: one given a header that line 1 is not, which
  takes its column count from a line the scrub may have dropped. From 5.10, under a header that line 1 does not hold
  (line 1 a row, or another program's widening of the header), the compaction also keeps what every reader given no
  header, and every reader given line 1 for its header, takes with the scrub's or the store's defaults (or with none): they
  count from line 1. A `TSVZed` delete's commit compacts the same way from 5.10 (5.9's took out only the deleted keys'
  lines), so a reader given other defaults than the store's can see another file after it too, as after a rewrite. A file of one column is the
  exception, from 5.6: line 1 or the first keyed line after it being one cell, it is compacted as one whatever the scrub
  was given, so a reader that takes it as one column keeps its lone keys. A widening or a rewrite can move a cell's value the same way, with no row lost: a store with
  defaults wider than its header writes them into a row (`id`, `a<TAB>1`, header `id<TAB>v`, three-cell defaults gives
  `a<TAB>1<TAB>Q`, so a reader given no defaults gains Q); a bare `#_defaults_#` in a one-column file becomes a reset once it
  widens, so a plain reader's default-filled cell turns empty; and a store with no header, whose defaults are narrower than the
  file, leaves a plain reader without a default-filled cell. Every reader given the scrub's own arguments, of
  any version from 3.39, sees what it saw before. In fuzzing, about 1% of random files and argument sets, where 5.4
  changed far more of these readers' views. From 5.11 the compaction models 3.39's defaults as that reader keeps them
  (cell by cell; a bare `#_defaults_#` at one column is a row to it and resets nothing), so a line 5.10 kept for it by a
  wrong model can go, and a reader given other arguments can see that: `a\na\na\tX\nb\t2\n#_defaults_#\nb\tX\t2\t1\na\t1\t\n`
  scrubbed with header `a` (line 1 holds it) and defaults `#_defaults_#\t\tQ` drops `a\tX`, and a reader given no header but
  those defaults, which reads at three columns, lists `b, a` where it listed `a, b`; no row or cell changes, and every
  reader given the scrub's arguments reads as before (1 file in 6,000 argument sets of the 5.11 review's fuzz).

  A delete in a one-column file keeps every reader's column count from 5.08 (a stand-in key takes the place of a line
  that set one), with one shape left: under `--x-header H` (`tsvz delete`, `pop`, `popitem`, a handler given H), line 1
  of one cell and not H, when the first keyed line after it goes and only rows with a value could stand in for it. No
  stand-in goes there (the command and every reader given no header read line 1's one column, and a stand-in would be a
  row to 3.39's strict reader), so a reader given H counts from the next keyed line and a cell can change for it:
  `id\na\t\n#_defaults_#\t\tQ\nb\t1\n`, H `id\tv`, delete `a`, and `b` goes from `[b, 1]` to `[b, 1, Q]` for that reader.

  A reader given the file's own encoding can get a key's old value, a deleted key back, or lose a key, where the scrub or
  rewrite read the file as UTF-8 (the command always does), in two cases: two keys that differ only in a no-break or wide
  blank at the end (`bob`, `bob<0xA0>` in cp1252; in latin-1 also 0x85), and a `.psv` file in cp932, GBK or Big5, some of
  whose characters hold the byte of `|`. Up to 5.28 it was so for any two keys that differ only in bytes that are not
  UTF-8. Give the scrub the file's encoding: `scrubTabularFile('f.csv', encoding='cp1252')`; the command has no option for it.
  To the command two such keys are one: `tsvz popitem` on a job list of one column in GBK prints one job and takes out every one whose name reads the
  same, with a warning, and `tsvz delete` does the same. There, use the library with `encoding=`.

  From 5.31 a scrub or a rewrite of a file with a `#_defaults_#` line that is killed or cut between two of its writes can do it too: a program that
  gives itself other defaults than the scrub's then reads some empty cells without its own default, or with the scrub's, and the next scrub keeps
  that. No row is lost. Give every program of a file the same defaults.
- Why: what is dead depends on the reader; keeping every line any reader could need would keep most of the lines a
  compaction exists to drop. For the delete: in that shape, a stand-in that keeps the count for the reader given H gives
  3.39's strict reader a row.
- Revisit when: an operator reads one file with several header or defaults settings and loses rows after a scrub
  or a rewrite. Scrub, and open `TSVZed`s, with the arguments the file's readers use. For the delete: someone hits it, or
  when loose files go.
- Approved: 2026-11-04, the user chose "Known limitation (Recommended)", and "One entry for both (Recommended)"
  for covering `TSVZed` rewrites of a healthy file in the same entry; 2026-11-06, "Keep it (Recommended)" for narrowing it in
  5.6 (a file of one column); 2026-11-06, "Known limitation (Recommended)" for each of the three cell cases above;
  2026-11-07, "Known limitation (Recommended)" for the delete case, then a wider set of shapes. Narrowed in 5.08 to the shape
  the stand-in rule leaves (no stand-in from a row with a value after a line 1 of one cell), which the 2026-11-07 approval
  covers. Narrowed in 5.10 (under a header line 1 does not hold, also kept for the readers that count from line 1). Widened
  in 5.11 (2026-11-09, the user chose "Widen it (Recommended)"): a line 5.10 kept only by its wrong model of 3.39's
  defaults can go, and a reader given no header but the scrub's defaults can then list keys in another order. The paragraph
  on a file's own encoding (5.29): chief's decision C1428, 2026-12-25 (not the user's words; to undo: "QT53 again"); its last two sentences: chief's
  decision C1489, 2026-12-26 (not the user's words; to undo: "an encoding option for the command"). The paragraph on a scrub that is cut (5.31): chief's
  decision C1513, 2026-12-26 (not the user's words; to undo: "a marker line for the reader's own defaults").

### A stdout nobody reads can abort or hold the exit
- Kind: known limitation
- What the operator sees: a verbose `TSVZed` (one that prints) whose program's stdout nobody reads (a full pipe, a stopped
  reader) either ends with `Fatal Python error: _enter_buffered_busy` and exit status -6 (134 in a shell), after about 7 s
  (2 s at 5.6), or, when the writer thread is inside a print just as the exit starts, the exit waits with no limit until
  something reads stdout. A second Ctrl-C then abandons the write in progress, as "A second Ctrl-C at exit abandons a write in
  progress" says. No row is lost. 5.6 does the same. The exit's wait (up to 5 s for a print under way, then the thread writes
  to file descriptor 2) helps only a reader that is slow but still moving.
- Why: nothing safe can free a stream lock held by a frozen thread, and bounding the wait would give up a write that may not
  be on disk yet.
- Revisit when: someone hits it.
- Approved: 2026-11-07, the user chose "Known limitation (Recommended)", first for the abort and again for the corrected
  wording that includes the wait.

### A file whose first keyed line is a bare #_defaults_# reads as one column without defaults
- Kind: known limitation
- What the operator sees: a `.tsv`-family file whose first line with a key is a bare `#_defaults_#` (an empty
  defaults line, for example `\n#_defaults_#\na\t1\t2`), read without defaults of two or more cells and without a
  header that line 1 holds (`readTabularFile(p)`, `tsvz read`, a `TSVZed` given no defaults), takes its column count
  from that line: one. The reader then shows a row named `#_defaults_#`; a strict read (`readTabularFile`'s default)
  drops every row of more than one cell, and a loose one shows them whole. Read with the defaults the file's
  program uses (or its header) it reads right. Scrubs and rewrites keep such a file as it is. A delete of the
  file's first key (`K\n#_defaults_#\t\n`,
  or `K\n<wider row>\n#_defaults_#\n`) takes that row, or the bare line with it, out of the read: the bare line was the
  row `#_defaults_#` at one column and is a reset at the width the file reads at after the delete. No key's row changes.
- Why: the column count comes from the first keyed line in every version from 3.39, and old and new readers must
  agree on it; skipping a bare defaults line there would make 5.5 readers see other rows than older readers of the
  same bytes.
- Revisit when: an operator meets such a file read without its defaults, or when every reader of these files can be
  changed at once.
- Approved: 2026-11-04, the user chose "Known limitation (Recommended)".

### Another process's write can lose to a move or a one-column delete that waits for its commit
- Kind: known limitation
- What the operator sees: a `TSVZed` writes what it has queued at its next tick (`append_check_delay`, 10 ms by default), and the last line of
  a key counts. So another process's write that lands within that tick loses to a queued line of the same key (writes that fail stretch the
  tick to their next try, up to a minute after the cause is gone, in a `.tsv` store and from 5.32 in a `.tsvz` one, which tried every 10 ms;
  `commitAppendToFile()` tries at once), and to two changes that name more than they show:
  - a `move_to_end` of a `.tsv`-family file appends the moved rows again as memory held them, with `last=False` those of every other key. It
    follows the file first, so what was written before the call is kept. In a test 45 of 200 writes within the tick after the call were
    lost, and 26 of 40 at the moment of the call.
  - a delete in a `.tsv`-family file of one column takes the key's lines out of the file as it is at the commit. A rewrite that is
    refused stretches the tick to the refusal, and after another process's whole rewrite the order cannot be told. A write that lands after
    the commit stays.
- Why: a queued change goes to the file at its commit whatever came in meanwhile, and a one-column file cannot hold a deletion line (a
  lone key is a row there), so that delete takes the key's lines out of the file as it then is; closing the window would mean holding
  the file from the change to its commit.
- Revisit when: someone loses a row this way.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)" for each of the two. Widened: 2026-12-26, chief's decision
  C1546, not the user's words. To undo, the user says: "shorter waits for a .tsvz store". Asked for: no.

### Repeated move_to_end of a row read before the defaults grows the file
- Kind: known limitation
- What the operator sees: a row that holds an empty cell the file's defaults would fill (it was read before the
  `#_defaults_#` line, so it reads empty) adds a reset and a defaults line to the file with each `move_to_end`: 300
  moves took a 28-byte file to 11,728 bytes and 600 moves to 23,428. A rewrite takes out about a quarter of that
  (9,037 and 18,037 bytes), and a scrub nothing further. Reads stay correct. Rows filled when the file is opened
  are stable.
- Why: the compaction keeps every `#_defaults_#` line, and changing that rule for this corner adds risk to every
  file.
- Revisit when: someone sees a file grow this way.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)".

### A wider row that a move writes again is lost to old strict readers
- Kind: known limitation
- What the operator sees: for a file `a\t1\na\t1\t2\nb\t3\n`, `move_to_end('a')` appends `a\t` then `a\t1\t2`. 5.5's
  strict readers see `a`; 3.39 to 5.4 strict readers (which take only a line exactly as wide as the column count)
  lose it. Upgrading the readers cures it.
- Why: only 5.5's readers take a row wider than the column count whole; the move writes the row as it is.
- Revisit when: a mixed fleet of 5.5 writers and older strict readers hits it.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)".

### A store emptied at one column, then given a wider row first, loses the lone keys after it
- Kind: known limitation
- What the operator sees: after every key of a one-column store was deleted, `t['x'] = ['x', '1']; t['y'] = ['y']`
  writes `x\t1\ny\n`, and a reopened store takes two columns from the first line, so `y` is a deletion there and is
  gone. A lone cell in a two-column file has meant delete in every version. From an empty file 5.4 and 5.5 both drop
  `y` the same way.
- Why: the first keyed line sets the column count, and a lone key at two columns is a deletion in every version.
- Revisit when: someone hits it.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)".

### move_to_end follows the file first, so it waits for the lock and slows beside a busy writer
- Kind: known limitation
- What the operator sees: `move_to_end` reads what another process changed before it queues the rows it moves, so it
  waits for as long as another process holds the file's lock (the read lock has no timeout: 3.000 s in a test where
  the other process held it for 3 s, against 0.000 s with no holder), and slows when another process writes: on
  100,000 rows with a writer at 20 Hz, 28 moves/s and a slowest call of 1.774 s (5.4: 1.2 million moves/s and
  0.008 s). That cost beside a writer is bounded, and nothing livelocks. It also raises KeyError for a key another process
  has deleted, as its docstring says (5.4 succeeded).
- Why: without that read the rows it appends again undo the other process's change (the entry on a write between a
  `move_to_end` and its commit).
- Revisit when: a program starts calling it on a busy store.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)".

### A move to the beginning under a handler that keeps setting rows can raise RecursionError
- Kind: known limitation
- What the operator sees: a program calls `move_to_end(key, last=False)` on a big `.tsv`-family store while a signal
  handler, a timer's say, sets a row of that store more often than the move can list the other keys. The call raises
  `RecursionError` after some tens of seconds (30,000 rows and a 5 ms timer: 33 to 42 s), and the key is not moved. A
  timer that stops within that time lets the move be made. 5.19 did not end while the timer set a row the store held, and
  raised `RuntimeError` at once where it added one.
- Why: a move to the beginning writes every other key after that one, so it is made again whenever a row changed while it
  listed them, each try from inside the one before. A handler that writes faster than the listing leaves no try a quiet
  one, and trying in a loop instead would only end once the handler stops.
- Revisit when: someone moves a key to the front of a big store beside a handler that keeps writing.
- Approved: chief's decision C1048, 2026-12-22, not the user's words. To undo, the user says: "TSVZ's move to the front must
  finish beside a busy signal handler".

### A same-size change by a writer that takes no lock can be missed by a running TSVZed
- Kind: known limitation
- What the operator sees: a running `TSVZed` notices another process's change by the file's modification time and
  size. A change that keeps the size, made by a writer that takes no lock (another tool, TSVZ before 5.1), can go
  unseen. At a 1 ms tick: 39 of 6000 changes in one run and 90 of 4000 in another (43 of 6000 on 5.4, so it is not
  new). At the default 10 ms tick: 44 of 4000 on 5.5 and 42 on 5.4 in one run, 0 of 2500 in another, so the rate
  moves with the state of the machine. Memory then stays stale until the file changes again. TSVZ's own writers
  were not exposed where readers take the read lock, since their rewrites run behind it: 0 of 8000 on 5.5
  and on 5.4, on Linux with open file description locks. Where readers take no read lock (`lockf`-only hosts and
  Windows, see `_readLock`) that reason does not hold: forced `lockf` and `flock` gave 0 of 1500; Windows was not
  measured.
- Why: the cause is not verified. The misses checked had a file time that had moved, so "the time did not move" is ruled
  out for them; the likely cause is that the time moves before the new bytes land, so a read in between takes the old bytes
  with the new time, but that is not proved. Seeing it for certain would mean reading the file again at every
  tick.
- Revisit when: a real store is edited by such a tool.
- Approved: 2026-11-05, the user chose "Known limitation (Recommended)"; 2026-11-05, "Known limitation
  (Recommended)" again on the default-tick figures.

### A row changed in place and not set can be lost when the store follows another process's change
- Kind: known limitation
- What the operator sees: `t['a'][1] = 'X'` changes memory only. After another process changed the file, the store's next look (after 10 ms by default, up to 0.1 s in an idle store) or `rewrite(force=True)` can read the file over it, without a message: when the file was replaced, compacted or emptied, and also after an append to the same key or while a row of the program's own waits to be written. Setting a new row instead (`t['a'] = ['a', 'X']`) keeps it.
- Why: neither the file nor the queue holds such a change, and memory cannot tell it from the other process's (a row that marks its own change could: see the next entry).
- Revisit when: a program needs in-place changes beside another writer.
- Approved: chief's decision C1046, 2026-12-22, not the user's words. To undo, the user says: "TSVZ must keep rows changed in
  place".

### A row set again unchanged adds a line, and a copy made after a change adds none
- Kind: known limitation
- What the operator sees: a `TSVZed` cannot tell whether a program changed a list that the store gave it. (1) From 5.26 on a set of such a
  list always writes: `t.update(dict(t))` on 1,000 rows adds 1,000 lines at each run. `tsvz scrub` takes them out; in a `.tsv`-family file
  `if t.dirty: t.rewrite(force=True)` after an open does too (5.27). (2) A copy made after the change equals the row in memory: `row = t['a']`,
  `row[1] = 'x'`, `t['a'] = list(row)` writes nothing and says nothing, in every version so far.
- The way out: set only the rows that you changed, and set the row itself (`t['a'] = row`), or copy it before the change (`row = list(t['a'])`).
- Why: the program and memory hold one list. A row that marks its own change would end both, but `t['a']` would then be a class of our own: `yaml.safe_dump`
  refuses it, `yaml.dump` writes what `safe_load` refuses, `type(row) is list` is false, and C code that writes into a list leaves no mark.
- Revisit when: a program loses a change this way and cannot set the row itself.
- Approved: chief's decision C1249, 2026-12-24, not the user's words. To undo, the user says: "let a row mark its own change".

### setDefaults() to another cell count changes how the file reads, not the rows memory holds
- Kind: known limitation
- What the operator sees: `setDefaults()` with another cell count than the file's rows (two cells or more set the
  column count a reader takes) leaves memory's rows as they are, and the file unchanged at the commit (from
  5.25 on, where a line of the file sets defaults, it gets lines for the new ones). A rewrite
  then keeps those rows and adds the defaults line. At two columns a lone key is a deletion, so a store opened with
  such defaults, or given them by `setDefaults()` and then `reload()`, does not hold a one-column file's lone keys
  (`a\nb\n` reads `{}`; a plain open reads the rows). A rewrite of that store (`mapToFile()`, `hardMapToFile()`,
  `rewrite(force=True)`, `rewrite_on_load`, `rewrite_on_exit`, `rewrite_interval` once the store is dirty) keeps every
  key of the file and adds the defaults line: with `defaults=['#_defaults_#', 'P']`, `a\nb\n` becomes
  `a\nb\n#_defaults_#\tP\n` and `a\nb\nc\t1\n` becomes `a\nb\nc\t1\n#_defaults_#\tP\n`; a plain open reads the same keys
  before and after, and the rewrite says nothing. (5.5, and 5.6 until its second fix round, took all but the first lone
  key out of the file with no output: a file is now compacted at its own width, its first keyed line's, never at the
  store's.) `TSVZedLite`'s delete asks the file with its own width too, so `setDefaults()` after the load does not turn
  its lone keys into rows the delete leaves. 5.4 read such a file as `{}` with no defaults at all, and its rewrite took
  out the first lone key too.
- Why: the user chose to allow a `setDefaults()` that changes the column count.
- Revisit when: someone needs the store to hold the lone keys under such defaults (see "A file of lone keys does not
  widen").
- Approved: 2026-11-05, the user chose "Allow it, document it (Recommended)" when asked whether `setDefaults()` may
  change the column count; 2026-11-06, "Fix in 5.6 (Recommended)" on the rows a rewrite took out. The words
  on 5.25: chief's decision C1224, 2026-12-24, not the user's words. To undo, the user says: "setDefaults() writes no line where the
  cell count differs".


### After a line 1 of one cell, a delete under a header can change a cell for readers given it
- Kind: known limitation
- What the operator sees: two shapes are left, one through the command's door and one with a line 1 of two cells; 5.11
  fixed the store's own doors (Noted, below).
  - **The command's delete, then a store's rewrite that widens line 1.** `tsvz --x-header 'id\tv' delete` (or a handler
    given that header) on `id\na\n#_defaults_#\t\tQ\nb\t1\n`, delete `a`: the command reads line 1 as a row, so no row
    with a value stands in after it (Q3, the approved case in "Readers given other arguments"), and the file is
    `id\n#_defaults_#\t\tQ\nb\t1\n`. A `TSVZed` given `id\tv` reads `b` there as `[b, 1, Q]`, and its next rewrite
    widens line 1 and writes that view for every reader: `id\tv\n#_defaults_#\t\tQ\nb\t1\nb\t1\tQ\n`, and every 5.5 and
    later reader, the command, a `TSVZed` and tsvz-rs read `b` as `[b, 1, Q]`; 3.39's readers keep `[b, 1]` (3 file-header
    cases at depth 3 of the 5.09 sweep).
  - **A line 1 that already names the key (shape 2).** `d\tX\na\nd\tY\tZ\n`, delete `a` under header `q`, in every door:
    every key that could stand in is already named by a valued row before the gap (line 1's own `d\tX`), so no stand-in
    goes there, and 3.39's loose reader given `q`, which counts from the gap's place, goes from `[d]` to `[d, Y, Z]`. From
    5.10 line 1's key stands in when the first keyed line after the gap is a row of it as wide as line 1
    (`d\tX\na\nd\tY\n` becomes `d\tX\nd\nd\tY\n`), and from 5.14 also past defaults lines whose first value is in their
    second cell, or in their third where line 1 has two cells (`d\tX\na\n#_defaults_#\tP\nd\tY\n` becomes
    `d\tX\nd\n#_defaults_#\tP\nd\tY\n`); left are that line wider or narrower than line 1 (as here), another key's line,
    or a defaults line first that stops the search (a reset, or a first value that comes later).
  - No row is lost to any reader in these shapes but the old line-1 row that the widening by a rewrite asked for takes
    ([upgrading.md](upgrading.md#upgrading-to-58-from-57), item 3).
- Why: no layout serves both readers. A reader given H counts from the line after line 1, so only a one-cell line keeps
  its count there, and any one-cell keyed line is a row to a reader at one column: 3.39's strict reader, which drops
  `b\t1` there, would show `b`. Where the command deletes it reads line 1 as a row, so 5.08 kept 3.39's strict reader's
  view (Q3, approved for the command's door); a store given H that rewrites later writes its own view, as a widening does.
  In shape 2 a stand-in of line 1's key is a row with a value to a reader at line 1's count, and a stand-in from a row
  with a value that is not as wide gives some reader a cell it did not read.
- Revisit when: someone reads such a file with 3.39 or a loose reader given the header and hits one of the two
  shapes, or when loose files go.
- Noted: 2026-11-07, a deferral under the user's standing rule that deferrals are noted, not asked. 2026-11-08: 5.09
  fixes one of the shapes (3.39's strict reader in the `TSVZed` delete + commit door); 5.10 fixes shape 2 when line 1's key's
  next line is as wide as line 1. 2026-11-09: 5.11 builds the user's answer of 2026-11-08 to Q-A, "A: stand-in in the
  store's own delete": in the `TSVZed` and `TSVZedLite(strict=False)` doors given H, a row with a value stands in after a
  line 1 of one cell (`id\nb\n#_defaults_#\t\tQ\nb\t1\n`), the store and readers given H keep `[b, 1]`, the store's rewrite
  writes the same bytes whether the delete was committed first or not (N1), and so does a `TSVZedLite` delete followed by a
  store's rewrite; 3.39's strict reader given no header or line 1 gains `b` there (the kind approved as Q4). The rest is
  deferred to 5.12 under the same rule.
- Approved: 2026-11-09, the user chose "Known limitation (Recommended)" for the two shapes left after 5.11 (no layout
  serves both readers; the command's door is the approved Q3).

### After a line 1 of two or more cells, a delete under a header can reorder keys for readers given it
- Kind: known limitation
- What the operator sees: under a header that line 1 is not (`q`, or line 1 and one more cell), a delete of the first keyed
  line after line 1 (`tsvz --x-header`, `TSVZedLite(strict=False)`, a `TSVZed` delete and commit) leaves a one-cell
  stand-in. From 5.12 line 1's key stands in where its next line comes first after the place and is as wide as line 1,
  and the readers given the header keep the order. Where line 1's key comes next at another width, the stand-in is chosen
  as in 5.11 and comes first to the readers given the header: `d\tX\nc\nd\t1\t2\na\n` (wider) and `d\tX\tW\nc\nd\t1\na\n`
  (narrower), delete `c`, write `d\tX\na\nd\t1\t2\na\n` and `d\tX\tW\na\nd\t1\na\n`. The store's memory lists `d, a`; a
  reopened store, `TSVZedLite` and every loose `readTabularFile` given the header list `a, d`. No row or cell changes, and
  5.11 writes the same bytes. From 5.14 another key's row first stands in where the deleted line had one cell (past
  defaults lines and resets too), and line 1's key is looked for past defaults lines whose first value is in their second
  cell, or in their third where line 1 has two cells ([upgrading.md](upgrading.md#upgrading-to-514-from-513)). The bytes shown are the
  command's and `TSVZedLite`'s; from 5.14 a `TSVZed` delete and commit also compacts away the stand-in key's later line
  without a value (`d\tX\na\nd\t1\t2\n`), which every reader reads as it reads the command's output. Three shapes are
  left, with the same effect (5.12 and 5.13 choose the same stand-in in each):
  - **Line 1's key past a reset (a defaults line without a value).** `d\tX\nc\n#_defaults_#\t\nd\t1\na\n`, delete `c` under
    `q`, writes `d\tX\na\n#_defaults_#\t\nd\t1\na\n`; a reopened store lists `a, d` where memory lists `d, a`.
  - **Line 1's key past a defaults line whose first value comes later.** `d\tX\tW\nc\n#_defaults_#\t\tQ\nd\t1\t2\na\n` writes
    `d\tX\tW\na\n#_defaults_#\t\tQ\nd\t1\t2\na\n`, listed `a, d`. Where no other key has a later line without a value,
    nothing stands in, and the store's readers given the header count from the defaults line, so a cell changes (a count
    change): `d\tX\tW\nc\n#_defaults_#\t\t\tR\nd\t1\t2\n` writes `d\tX\tW\n#_defaults_#\t\t\tR\nd\t1\t2\n`, and a reopened
    store reads `d` as `[d, 1, 2, R]` where it read `[d, 1, 2]`.
  - **Line 1's key at another width past a valued defaults line.** `d\tX\nc\n#_defaults_#\tP\nd\t1\t2\na\n` writes
    `d\tX\na\n#_defaults_#\tP\nd\t1\t2\na\n`, listed `a, d`.
- Why: a one-cell line of line 1's key is a deletion of that key to every reader that counts from line 1, so it can stand
  in only where the key's next line is one they all take. At another width a strict reader given no header drops that line
  and loses the key: `d\tX\nd\nd\t1\t2\na\n` loses `d` for 3.39's, `d\tX\tW\nd\nd\t1\na\n` for every version's. Any other
  one-cell stand-in comes first to the readers given the header. The same holds past a defaults line, and no stand-in of
  `d` serves these shapes: after a reset, a strict reader given no header and defaults of three cells with a value takes
  line 1, and the reset clears the defaults it took it by, so it drops the row of `d` that follows as narrower than its
  count, and the stand-in's deletion of `d` stays: 5.14's, 5.5's, 3.39's and `TSVZed`'s strict readers lose `d` (the review
  checked them with the real readers). For a first value that comes later, 3.39 cuts a defaults line to its count: given a
  count below that value's cell and defaults whose values lie beyond it (which made it take line 1), it holds no value
  after the line, reads strictly and drops a row of another width than its count, so `d\tX\tW\nd\n#_defaults_#\t\tQ\nd\t1\t2\n` loses `d` for its strict
  `readTabularFile(correctColumnNum=2, defaults=['#_defaults_#', '', 'Q'])`; at another width it is the shape above.
- Revisit when: a layout that serves both readers turns up.
- Approved: 2026-11-09, the user chose "Approve (Recommended)". Not asked for by the user: it remains from the 5.11
  deferral "A stand-in after a line 1 of two or more cells can reorder keys for readers given the header", which 5.12
  fixes where line 1's key comes next as wide as line 1. The question also named a defaults line first; that shape was
  then found fixable and moved to a deferral, which narrows this entry (5.14 builds it).
- Noted: 2026-11-09, the 5.14 review (r514a): the part of "a defaults line first" that 5.14 builds is a defaults line whose
  first value is in the second cell (the third where line 1 has two cells). The three shapes above are the rest, and no
  stand-in can fix them: a `d` stand-in loses `d` for strict readers given no header and three-cell defaults with a
  value (a reset), for 3.39's strict reader given a count below the value's cell (a first value that comes later), and
  at another width as above. They are the part of the approved question that the 5.12 docs had moved out as fixable, folded
  back in here, as its question named "a defaults line first". A reset before another key's row is not among them: that
  key stands in past it (5.14).

### A compaction can keep a strict reader's first line of a key where no other key competes for its place
- Kind: known limitation
- What the operator sees: a scrub, a `TSVZed` rewrite or a delete's commit can keep a line that no reader needs, once:
  `a\na\tX\na\t2\t\na\t\t2\n` scrubbed with header `id\tv`, defaults `[#_defaults_#, '', '']` and count 2 keeps all four
  lines; 5.11 wrote `a\na\tX\na\t\t2\n`, which every reader (5.14's, 5.5's and 3.39's, strict and loose, given no header,
  the header or line 1, with and without the defaults and the count, a `TSVZed`, `TSVZedLite`, the command) reads as it
  reads the file. The reader planned at the defaults' three columns (5.12) keeps `a\t2\t`, the first line of `a` its
  strict variant takes, as that reader's place, though no other key's row comes after it before `a\t\t2`. Compacting the
  output again never grows it.
- Why: a plan keeps a strict reader's first line of a key it takes as the key's place among the keys that reader reads,
  without asking whether another key's row it takes comes before it. Keeping it only keeps lines in their places, so it
  never loses a row. The 5.15 plan's rule (keep that line only where the planned strict reader takes a row between it
  and its last line of the key) passed the exhaustive differential of its planned readers (0 of 1,310,400 compactions
  read otherwise), but the random differential of the writers (5,000 `.tsv` and 1,500 `.csv` files, 4 argument sets
  each) found readers given other arguments than the writer's that it moved, where 5.14 kept the line, in 4 `.tsv` and
  1 `.csv` argument sets: a reader given line 1 for its header where the writer was given none read `a, d` as `d, a`
  (`a\t1\na\t\t1\nd\t1\n\na\t1\t2\n`, defaults `[#_defaults_#, '', '']`), a strict reader given a count of 3 that the
  writer was not given lost a cell (`c` from `[c, 2, X]` to `[c, 2, '']`), and tsvz-rs read `c, b` as `b, c`. So 5.15
  keeps 5.14's compaction; the suite holds the first two files as a test. A rule that covers those readers too risks a wrong
  read against one spare line.
- Revisit when: a file is seen to grow this way, or the compaction is redesigned.
- Approved: chief's decision C985, 2026-12-21, not the user's words. Until 5.20 a deferral.

### A one-column delete rewrites the whole file
- Kind: known limitation
- What the operator sees: in a one-column `.tsv`-family file each `tsvz delete` or `pop`, and each `del` or `pop` of a `TSVZedLite` or a
  `TSVZClient`, rewrites the whole file; a `TSVZed` does so once per commit (`append_check_delay`), however many deletes it holds:
  about 1 s at 100,000 keys. In a file of two columns or more a delete is one appended line.
- The way out: delete many keys at once, with one `tsvz delete F K1 K2 ...` or `tsvz delete F -` (the keys on standard input), or
  through a `TSVZed`: one rewrite a commit, for all the deletes it holds. Or give the file a second column.
- Why: a one-column file cannot hold a deletion line, as a lone key is a row there.
- Revisit when: someone deletes often from a big one-column file.
- Approved: 2026-11-05 (a `TSVZed`) and 2026-11-06 (the others), the user chose "Known limitation (Recommended)" each time.

### A file of lone keys does not widen
- Kind: known limitation
- What the operator sees: with a wider header or defaults on a one-column file with lone keys, a rewrite leaves it one
  column and keeps every key. With defaults of two cells or more, a store reads none of the lone keys (they are deletions
  at its width) and the rewrite adds the defaults line. With a wider header, line 1 is not widened (a warning says the file
  holds rows with no value), and the store prints "Header mismatch" at each open; it reads the lone keys as rows unless its
  defaults or the first row after line 1 give it a wider count (`id\na\t1\nb\n`), when it reads them as deletions and the
  file keeps them all the same. No row is lost. The file widens once every row holds a value. (From 5.08 a `TSVZedLite`
  delete of that first row keeps the store's count: a stand-in, `id\nb\t\nb\n`, so b stays a deletion to it.)
  From 5.11 a key whose only line 3.39's strict reader takes holds no value also keeps line 1 one column, with the same
  warning, when a later line gives it a value but is wider than the header (`id\nb\t\nb\t\t1\n` under `id\tv`): at the
  header's two columns that reader would drop the wider line and take `b\t` as a deletion, and lose `b` (5.6 to 5.10 widened).
- Why: a value-less row at two columns is a deletion, so marking one needs a format change that every reader, the spec and
  tsvz-rs would have to learn.
- Revisit when: the format next changes.
- Approved: 2026-11-06, the user chose "Known limitation (Recommended)". The Lite delete case: the same answer, the same day
  (5.08 closes that case). The widening refused for 3.39's strict reader: 2026-11-08, Q-C, the user chose "Refuse the
  widening (Recommended)".

### A row deleted from a one-column file under wider defaults or a wider header stays as its key
- Kind: known limitation
- What the operator sees: on a one-column file opened by a `TSVZed` with wider defaults (`a\nb\nc\t1\n`,
  `defaults=['#_defaults_#', 'P']`), a deleted row that held a value stays as `c<TAB>` after a rewrite
  (`a\nb\nc\t\n#_defaults_#\tP\n`): the store shows it gone, a plain reader shows c with an empty value. So with a wider
  header: `id\na\t1\nb\n`, `header='id\tv'`, `del t['a']` leaves `id\na\t1\nb\na\t\n`. `tsvz delete`, a handler and a
  `TSVZedLite` ask the file, so they take the key's lines out and leave nothing, whatever was read first. Two exceptions for a
  `TSVZedLite`: a program that gave `correctColumnNum` of two or more is not asked about, so the delete is the appended line; and
  under a header that line 1 isn't, a copy of the key on line 1 stays, in the header's place. From 5.11 the deleted key's own value line goes at a rewrite
  when it is as wide as the deletion (5.10 kept `c\t1` before the `c\t`: one more line per deleted key); one of another
  width stays with it (`c\t1` and `c\t\t` under defaults of three cells).
- The way out: delete such a row with `tsvz delete`, or open the store without the wider defaults or header.
- Why: a `TSVZed` writes a delete as a line as wide as it reads the file itself, and at the file's one column that line is a row. It could
  ask the file at each commit that deletes, as the others do, for a look at its first lines each time and a whole rewrite for each such delete.
- Revisit when: someone deletes rows this way.
- Approved: 2026-11-06, the user chose "Known limitation (Recommended)", and "Widen the entry (Recommended)" for the wider
  header. The reason then given (a fix needs a format change) was wrong: it and "Revisit when" were corrected in 5.32, not by the
  user.

### 3.39's strict reader of a one-column file sees a new row when its last lone key is deleted
- Kind: known limitation
- What the operator sees: a strict reader of 3.39 to 5.4 takes only lines exactly as wide as its column count. After a delete (`tsvz delete`, a
  `TSVZedLite`, a `TSVZed`) it can show a key that it did not show before, in three shapes. It loses no key and reads no cell otherwise; in a
  few files it then lists its keys in the store's order instead of its own. Every reader from 5.5 on reads these files as before or better.
  1. The last lone key of a one-column file goes, and only wider rows are left: `a\nb\t1\n`, delete `a`: it showed `a`, and shows `b`.
  2. From 5.11, a store's own delete under a header that line 1 is not (`TSVZed(p, header='id\tv')`, `TSVZedLite(strict=False)`):
     `id\na\n#_defaults_#\t\tQ\nb\t1\n`, delete `a`, writes `id\nb\n#_defaults_#\t\tQ\nb\t1\n`, and given no header or line 1 it shows `b` as
     `[b]`. When `b`'s later line is wider than the header (`b\t1\t2`), that key also keeps line 1 one column at a rewrite ("A file of lone
     keys does not widen").
  3. A reader given a count of one (`correctColumnNum=1`, with no header or with `verifyHeader=False`), after a delete under a header that
     line 1 is not, where line 1 has two cells or more: it shows line 1's key (from 5.12: `d\tX\nc\nd\t1\na\n`, delete `c` under `q`,
     writes `d\tX\nd\nd\t1\na\n`) or that of the row which comes first after the deleted line (from 5.14: `d\tX\nc\nb\t1\t2\na\n` becomes
     `d\tX\nb\nb\t1\t2\na\n`) beside `a`.
- The way out: upgrade the reader to 5.5 or later.
- Why: no layout serves both. Readers from 5.5 on, and the store, keep their rows and their order only where a line of one cell takes the
  deleted line's place, and an old strict reader at one column takes such a line for a row. A bare `#_defaults_#` would be a row of that name to
  every reader at one column. The key that stands in is one the store has, chosen so that no reader loses a row (5.14).
- Revisit when: nothing in the format can fix it.
- Approved: 2026-11-07, the user chose "Known limitation (Recommended)". The store's own delete: 2026-11-08, Q-A, the user
  chose "A: stand-in in the store's own delete (Recommended)". The delete under a header after a line 1 of two cells or
  more (5.12): 2026-11-09, the user chose "Keep, widen the KL (Recommended)". The stand-in of another key's row (5.14):
  2026-11-09, the user chose "Widen it, keep the fix (Recommended)". Every strict reader before 5.5 (4.1 to 5.4) named in
  this entry: 2026-11-10, the user chose "Name them in the entry (Recommended)". The figures of the sweeps behind it: this file as of 5.28.

### A TSVZed shows a .tsv file's key that ends in a line break as the key without it
- Kind: known limitation
- What the operator sees: a line of a `.tsv`-family file whose key ends in a line break (written `a<LF>`) is a row of its own
  to every reader but a `TSVZed`, which reads it as `a`, as in 5.19. In a one-column file `tsvz delete F a` takes out only the
  lines of `a` (5.19 took both), so a `TSVZed` goes on showing `a` while a line `a<LF>` is there. `tsvz keys F` lists that
  line, and `tsvz delete F $'a\n'` takes it out. The same goes for a key that ends in a tab, in a tab-delimited file
  (`a<sep>`).
- Why: files must read as they did; a `TSVZed` that kept the two apart would show new keys in old files.
- Revisit when: a file with such keys turns up.
- Approved: chief's decision, 2026-12-22 (C1007, widened by C1062), not the user's words.

### A TSVZClient's set writes the key without its line break, even where the file holds the key with it
- Kind: known limitation
- What the operator sees: where a file holds `a<LF>` (from `tsvz set`, or an append function given an unstripped line), a
  client's `c['a\n'] = v` sets `a`, adding or overwriting it, and `a<LF>` keeps its value, as in 5.19. So
  `for k in c: c[k] = v` misses that row. In a `.tsvz` file `c['a\n']` then still reads `a<LF>`. A `del c['a\n']` then
  takes `a<LF>` first, and `a` only when run again (in a one-column file 5.19's one `del` took both). In a `.tsv` file the
  client's `c['a\n']`, `in`, `get` and `pop` look up
  `a` too, though `keys()` lists `a<LF>`: with no row `a`, `dict(c)` raises `KeyError`, as in 5.19. The same goes for a key
  that ends in a tab, in a tab-delimited file, and for the set of a row `a ` in a `.tsvz` file whose stripping is off.
  `TSVZedLite`, and a `TSVZed` on a `.tsvz` file, set `a<LF>`.
- Why: a look before each set would change which row the set writes, and the one use likely to pass such keys, a loop over
  a file's lines, means `a`.
- Revisit when: a user meets it.
- Approved: chief's decisions C1029, 2026-12-22, and C1095, 2026-12-23, not the user's words. To undo, the user says: "a TSVZ client must set a key with
  its line break where the file has one".

### A Python running without its global lock is not supported
- Kind: known limitation
- What the operator sees: from Python 3.13 there is a second build, free-threaded, that runs without the global lock. TSVZ
  installs there, and opening a store (`TSVZed`, `TSVZedLite`, `TSVZClient`, `tsvz serve`) while the lock is off warns once a
  process. A change made just as the store reads its file again can be lost without a word (by reading; none was in 32,000 keys
  set beside `reload()`), and a rewrite of a `.tsv`-family file (`mapToFile()`) beside a program that sets rows without pause can
  fail, is reported and tried again (38 of 70 calls on 3.14, no row lost). `PYTHON_GIL=1` in the environment turns the lock
  on, and neither happens.
- Why: from 5.20 a change of a store is one C call, which is one step only under that lock. Until 5.20 a lock of TSVZ's own
  was around each change (the same runs of 5.19: no rewrite failed); it would slow each set on every Python.
- Revisit when: someone runs TSVZ there, or a free-threaded Python becomes the usual one.
- Approved: chief's decision C1025, 2026-12-22, not the user's words. To undo, the user says: "TSVZ must support a Python
  without the global lock".

### On a Mac, `pip` stops at an upgrade from, or an uninstall of, 5.27 and earlier
- Kind: known limitation
- What the operator sees: on a Mac's usual disk both end with `No such file or directory: .../bin/tsvz`, with pip 26.3 and later on every run; an older pip has removed the file by then, and a second run goes through. Remove the file if it is still there and run the same command again; with `pipx`, uninstall and install; `uv` upgrades as it is. From 5.28 on both go through with pip 21.0 and later, which takes the macOS wheel.
- Why: those releases install `tsvz` and `TSVZ`, one file on such a disk, and pip's list of the installed files names it twice. Nothing in a new release can change the list of the installed one.
- Revisit when: pip takes such names for one, or never.
- Approved: chief's decision C1250, 2026-12-24 (not the user's words); C1263 of the same day, a second wheel for macOS, left this part of it.

### pip 9 cannot upgrade from or uninstall 5.5 and earlier
- Kind: known limitation
- What the operator sees: With pip 9, the pip of EL7 and EL8 (`pip3 --version`), upgrading from 5.5 (5.05) or earlier and `pip3 uninstall TSVZ` of those releases stop with `configparser.DuplicateOptionError: ... option 'tsvz' in section 'console_scripts' already exists`, and nothing changes: the installed release keeps working. Run `pip3 install -U pip` once, then upgrade or uninstall. With `--user` the same happens, except that `pip3 install --user -U TSVZ` with no version does not stop: it installs the new release, which works, and leaves the old release's metadata behind. `pip3 list` then shows the old release after `pip3 uninstall TSVZ`, and the next uninstall stops with that error. To avoid this, run `pip3 install --user -U pip` once first. If it has already happened, run that, run `pip3 uninstall TSVZ` until it says TSVZ is not installed, and install again.
- Why: pip 9 parses the installed release's `entry_points.txt` with a parser that folds case, and nothing in a new release can
  change the old metadata.
- Revisit when: EL's stock pip stops being 9, or never.
- Approved: 2026-11-06, the user chose "Known limitation (Recommended)".

### The `TSVZ` spelling in a venv with a space in its path
- Kind: known limitation
- What the operator sees: With pip 10 or later, in a venv whose path has a space or is too long for the kernel's `#!` line, the `TSVZ` spelling does not start (the error varies: "bad interpreter", `import: command not found`), because pip gives a script file a plain `#!` line: use `tsvz`. With pip 9 no spelling starts in such a venv, as in 5.5. uv and system or `--user` installs are not affected.
- Why: pip writes a plain `#!<python>` line into a script file and a `/bin/sh` wrapper only for an entry point. A launcher that delegates to the lowercase twin overwrites it on a case-insensitive disk under uv. One that execs `mcmd` or `mssh` works, but prints that name for `-V`, breaks `python3 $(which multiCMD)`, and TSVZ has no such sibling.
- Revisit when: someone hits it.
- Approved: 2026-11-06, the user chose "Known limitation (Recommended)".

### A .tsvz store of several parts can lose or hide rows
- Kind: known limitation
- What the operator sees: a `.tsvz` store can be several files (`s.tsvz`, `s.tsvz.1` and so on). No program known to us begins a second
  one, and neither TSVZ nor tsvz-rs ever begins one above the part appends go to; another program, or a person, may.
  1. **A higher part is begun beside an open store.** A row that the store commits before it has found that part goes to the older one,
     where the new part's row for the same key, or its snapshot, wins: the row is lost. Two `pop`s at that moment can be given the same
     row. A `TSVZed` in use finds the part at its next look, 10 ms later at most, and moves to it once no row is queued (an idle one looks
     before it writes; 5.19 did not); one that is closed, in a forked child or opened with `monitor_external_changes=False` does not look,
     and a `TSVZedLite` finds it only when it is read again. Where the directory's time does not move for this machine as the part is made
     (NFS caches it; a pooled file system can show one disk's), only an idle store's look may find it.
  2. **An earlier part cannot be read** (an I/O error, no permission). A `TSVZed`, a `TSVZedLite` and `readTabularFile()` give the other
     parts' rows, with a warning, and a row set for a key that is missing that way wins over the hidden one. A `TSVZClient` raises (its
     reads from 5.23 on). Where the last part, or a store of one, cannot be read, the other three raise too (from 5.22 on).
  3. **Its directory may be entered but not listed** (`chmod 711` for another user), or the listing fails for another reason than a lack
     of file descriptors or memory. The store then reads as the named file alone, without a word, and rows written go into that file,
     below the later parts, whose rows for the same keys still win. A `TSVZedLite` opened while the directory could still be listed keeps
     its rows, and its `reload()` raises.
- The way out: 2: mend the part, then `reload()`. 3: give the reader the right to list the directory (`chmod o+r`).
- Why: 1: 5.20 first had each commit ask for the highest part, and took it out again: the question had to be made cheap beside many
  files, and what made it cheap was wrong in one case after another (docs/lessons-full.md, 2026-12-21). 2: the other parts' rows stay
  usable (not through a `TSVZClient`: a mapping cannot say that rows are missing). 3: such a directory cannot be told from one that holds
  a store of one file, and refusing every store there would stop stores that work today.
- Revisit when: a program begins such parts.
- Approved: chief's decisions, not the user's words; none asked for. 1: C1077, 2026-12-22, and C1172 (the two `pop`s), 2026-12-23; to undo,
  the user says: "TSVZ must look for the highest part at every write". 2: C1173, 2026-12-23; to undo: "raise when any part can't be
  read". 3: C1142, 2026-12-23; to undo: "warn when a store's directory can't be listed".

### A pop or popitem through a handler can lose its row when a process is killed at the wrong moment
- Kind: known limitation
- What the operator sees: a `TSVZClient`'s `pop()` or `popitem()`, or `tsvz pop`, goes through `tsvz serve`. The handler is killed
  (SIGKILL, out of memory) after it wrote the deletion and before it answered: the command exits 1 (a `TSVZClient` raises
  `ConnectionError`) naming no row, and the row is gone. Or the client is killed after the answer was sent and before it used it. Without a
  server the same: the program is killed, or cut by a Ctrl-C, after it deleted the row and before it used or printed it (from 5.36 a Ctrl-C names the row, from 5.37 also between the end of the `pop` and its printing). An answer that
  cannot be sent, or a row that the command cannot print, is put back into the store; where that fails (the server is stopping, the store takes no write) the row is
  printed on standard error.
- The way out, where one program takes the rows: `get` the row, use it, then `delete` it.
- Why: a program killed just after its `pop` has lost the row too, so a kill can always cost one. A client's acknowledgement was
  measured: it needs a new exchange in both tools, helps only new clients, and turns some losses into rows given twice.
- Revisit when: someone runs a job queue on `pop` and loses a row to a kill.
- Approved: chief's decisions C1092 and C1172 (without a server), 2026-12-23, not the user's words. To undo, the user says: "a pop through
  tsvz serve must never lose its row to a kill".

### A killed `pop` can lose a job that another program is just adding
- Kind: known limitation
- What the operator sees: a `pop` or `popitem` from a list of one column (a `delete`, or a `TSVZed`'s own rewrite of it) is killed (SIGKILL, out of memory) while a program that takes no lock adds a job.
  A job written in two writes that part within its name (`find`, awk or Python through a buffer; bash's `printf '\njob'` writes the name in one) can be lost, and its pieces are jobs. Seldom, a job written in one write is lost or cut too: one at the end
  of a 4 KiB page of the file (as one longer than a page always is), or one that comes as a `TSVZed`'s rewrite makes its list longer.
  In a `.tsv`-family file of two columns or more that is not compressed, a `TSVZed`'s own rewrite that is killed while another program is within a row can lose that row, leave half of its value, or take the key's older value along: about as often
  as in 5.36.
- The way out: `tsvz append`.
- Why: a kill ends a write between two pages, and nobody can tell where a writer goes on.
- Revisit when: somebody loses a job so.
- Approved: chief's decision C1940, 2026-12-31, not the user's words. The user did not ask for it. No undo is known.

### A job list that is written with `>` while workers take from it loses jobs
- Kind: known limitation
- What the operator sees: a program that writes a list with `>` (`find ... > jobs.tsv &`) goes on where it was as each `pop`, `popitem` or `delete` rewrites the file: zero bytes stand within a line, and that line reads as another job.
  A job is lost, or one that nobody wrote is given, at many of the pops made while it writes. In every version so far.
- The way out: write the list with `>>`, or under another name and `mv` it there.
- Why: a program without `O_APPEND` writes at a place of its own, which a rewrite of the file does not move.
- Revisit when: somebody loses a job so.
- Approved: chief's decision C1940, 2026-12-31, not the user's words. The user did not ask for it. No undo is known.

### An append to a new store that gets no lock leaves an empty file
- Kind: known limitation
- What the operator sees: on an NFS mount without its lock service `tsvz append new.tsv k v` fails with `No locks available`, exit status 1, and an empty `new.tsv` is there. It reads as an empty store.
- Why: the file is made before it can be locked. To remove it again could take a row that another host has just written into it.
- Revisit when: somebody is misled by such a file.
- Approved: chief's decision C1940, 2026-12-31, not the user's words. The user did not ask for it. To undo, the user says: "remove it again".

### A delete made while a popped row is put back is undone
- Kind: known limitation
- What the operator sees: a `pop` or `popitem` whose answer cannot be sent, or whose row the command cannot print, puts the row
  back. A `delete` or `clear` of that key made between the two is not kept: the row comes back.
- Why: the put-back is a `setdefault`, or for a row that is its key alone a `get` and then a `set` (a value set between those
  two is replaced). Either keeps a row set since, but cannot tell a key deleted since from the one the pop itself deleted.
- Revisit when: someone meets it. tsvz-rs does the same, and has the same entry.
- Approved: chief's decision C1106, 2026-12-23, not the user's words. To undo, the user says: "a delete must hold while a
  popped row is put back".

### On an SMB mount of an older Linux client, commands do not reach tsvz serve, and a read can fail beside an append
- Kind: known limitation
- What the operator sees: on a mount of a Linux client older than 7.0 (measured on 6.1 and 4.18; not with `nobrl`), beside a
  running `tsvz serve` every command warns `ignoring the pointer file: ... cannot be read (Permission denied); using the files
  directly` and does its work on the files (5.20: it failed), and `tsvz stop` fails with the same reason. And a command or a
  program that reads the files while another process appends to them can fail with `Permission denied`, or warn and read them incompletely;
  a `TSVZClient`'s read raises `OSError` then (before 5.23 it found no key). On Windows, where a writer's lock keeps readers out too, such
  a read can fail the same way (not run there).
  After a `scrub` there, commands can exit 1 (`the last part kept changing`) until a tsvz-rs server that has the store open ends.
- The way out: stop the server with SIGTERM; run a read that failed again, after a moment. Where one host alone uses the share, through one
  mount, mount it with `nobrl`: the locks then stay in that mount, and the server is reached.
- Why: such a client turns a lock into one that keeps others from reading the bytes it covers: the `flock` a handler holds on its
  pointer file, and the append's (§18.6), which covers byte 1, which every read reads. A handler that locks a byte nobody reads was
  built for 5.21 and taken out: commands reached it, and its own reads could then fail while another program appended. That a client looks
  once more by itself was tried for 5.23: at once, it met the same append (in a stand-in whose appends hold the file for 1 ms, 21% of the
  reads raised with it and 22% without), and a pause would need the time that an append takes on such a mount, which is not measured.
- Revisit when: someone serves a store on such a mount, or the layout of the store's locks changes, in both tools.
- Approved: chief's decisions C1107 (a read beside an append), C1115 (commands beside a server) and C1183 (a client's read raises
  there, and on Windows), 2026-12-23, not the user's words. To undo, the user says: "move the lock so that a read on a Windows share never fails", or "make tsvz serve reachable
  on a Windows share mounted by an older Linux".

### A write in the middle of a cp over a store can cut a line out of the copy
- Kind: known limitation
- What the operator sees: `cp new.tsvz s.tsvz`, a copy that writes into the file (not `mv`), while a program or `tsvz serve` writes to the
  store.
  (1) A write made before the copy is done can be gone, though it was answered: of 200 writes sent through a server in the middle of a copy
  of 5 MB 16 were, at 50 MB 11 of 20 (5.24: 169 and 20).
  (2) A write can cut a line out of a copy that stands still for more than 10 ms part way. A local `cp` hardly ever does (none in these
  runs, where 5.24 damaged 157 and 14; with tsvz-rs 0.2.9, which has the same rule, 1 of some 2,400). One from a network or a slow disk does:
  at 10 MB a second in blocks of 256 KiB each write damaged the copy, as with 5.24. In one of 32 KiB every 3 ms none was damaged (5.24: 29 of
  30), but every write was gone (5.24: 3).
  A compressed store loses the write, not a line of the copy; a `.tsv`-family file loses nothing of the copy this way.
- The way out: copy the new file beside the store, with the store's owner and mode, then `mv` it over the store:
  `cp -p s.tsvz s.tsvz.new && cp new.tsvz s.tsvz.new && mv s.tsvz.new s.tsvz` (where the store is a link, name the file it leads to: `mv`
  replaces the link). Stop a program that has the store open in a `TSVZedLite` before the `mv`: it goes on with the old file until its
  `reload()`, and what it sets there is lost. A server, a client and a command find the new file by themselves at the next request, a
  `TSVZed` at its next look at the file (with `monitor_external_changes=False` what it sets goes there too, but it reads the new rows only at
  a `reload()`). In a store of several parts the `mv` replaces `s.tsvz` alone: the numbered parts still apply over it, and a running `TSVZed`
  reads it only at a `reload()`, or once another program changes the newest part or the list of parts. Or stop every program that writes for
  as long as the copy takes.
- Why: the copy takes no lock. An append waits where the file ends within a line, and cuts that line (spec §4.3) only where the end is the
  same 10 ms later; it cannot tell a copy that has written nothing yet, or whole lines by chance, from a store that is as it should be.
- Revisit when: someone loses rows this way.
- Approved: chief's decision C1223, 2026-12-24, not the user's words. To undo, the user says: "wait longer behind an unfinished line, for the
  copy that stands still".
- Noted: 2026-12-24, found by the build of tsvz-rs 0.2.9.

### On an SMB mount of a Linux client, programs that write a store at once can lose a row or be given one twice
- Kind: known limitation
- What the operator sees: such a client goes on for a second with the size it has of a file, under a lock too (measured on RHEL 8's 4.18 and
  Samba 4.19). Where several programs write one store there, on one host or on two, a row can be written over another's, so that a set that was
  answered is gone; two `pop`s can be given the same row; and where one host makes a file shorter (a `scrub`, a `clear`, a `pop` in a file of
  one column) while another waits to append, a gap of NUL characters can stay in the file, which readers skip. Commands on two hosts can wait
  a minute and more for each other. 5.21 the same, with far more rows given twice (891 of 3,000; 5.22 none there, 2 of 3,000 in another run).
  On NFS, from one host, no row was given twice. Commands there now and then waited for more than a minute (5.21 too), and 3 rows of 3,000 were
  lost where such a `pop` was killed. Two hosts were not tried.
- The way out: let one program write, or keep the store on a local disk or on NFS. `tsvz serve` helps only where commands reach it (the entry
  above).
- Why: each step would have to ask the server for the file's size and bytes again. A line that does so before an append was tried: a file of
  one column then lost more sets, not fewer. The mount options `cache=none` and `actimeo=0`, tried with tsvz-rs, each ended a part of it only.
- Revisit when: someone shares a store on such a mount.
- Approved: chief's decision C1181, 2026-12-23, not the user's words. To undo, the user says: "make stores safe on SMB mounts". Asked for: no.

### A write under way as tsvz serve stops fails for a user who may use its socket but not write the files
- Kind: known limitation
- What the operator sees: a store served with `--x-group`, and a user of that group who may not write the store's files. Their
  `set`, `append` or `delete` that is under way just as the server stops exits 1 with `Permission denied` (5.20 exited 1 too,
  with other words), though a server started again a moment later would have taken it.
- The way out: run the command again once a server runs.
- Why: such a write is made on the files once the server is gone, which this user may not do. Waiting and trying again for a server
  that may never come was built for 5.21 and taken out.
- Revisit when: someone who shares a store this way meets it.
- Approved: chief's decision C1118, 2026-12-23, not the user's words. To undo, the user says: "a write at a server's stop must try
  again for a user of its socket only". Asked for: no.

### A disk that gives a read error can cost a .tsv file the lines that memory does not hold
- Kind: known limitation
- What the operator sees: a `TSVZed` rewrites its `.tsv`-family file (`mapToFile()`, `hardMapToFile()`, `rewrite(force=True)`, the
  automatic rewrites (`rewrite_on_load`, `rewrite_on_exit`, `rewrite_interval`), a delete in a file of one column) on a disk that gives
  an I/O error as the file is read: what memory holds is written over the file. A row that a `strict=True` store leaves out for its width
  is gone then. So are the file's comment lines, but for a header the store was given. So is, under `mapToFile()` or `hardMapToFile()`, a
  row that another program appended and the store had not read yet, with the warning that it overwrites external changes; the others
  write nothing then. 5.21 and before the same.
- The way out: before a rewrite on a disk that gives errors, copy the file to another one; what the copy holds can be added later.
- Why: a rewrite that raised there would leave a program on a failing disk no way to save the rows it holds.
- Revisit when: someone loses such a line.
- Approved: chief's decision C1141, 2026-12-23, not the user's words. To undo, the user says: "a rewrite must stop when the disk
  gives a read error". Asked for: no. Corrected in 5.32, not by the user: the automatic rewrites and the comment lines.

### A signal handler that uses the TSVZClient whose request it interrupted can wait for ever
- Kind: known limitation
- What the operator sees: a program's signal handler (SIGUSR1, SIGALRM) sets or reads a row through the `TSVZClient` that the signal
  interrupted, and that request never returns: always through `tsvz serve`; without a server, inside a `clear()` or a delete in a file of
  one column, and in a `.tsv` file inside a request's own reads (on macOS more often). Where it does return, a row can rarely be given twice
  (38 of 12,377, with a signal every 1.7 ms). 5.21 the same. From 5.38 on, where a `set` without a server waits for a compressed block and the handler sets the same key, the older value can end up last (30 of 30; 5.36 5 of 30).
- The way out: set a flag in the handler, and make the request in the program's loop.
- Why: without a server each request would need a thread of its own, a thread switch for every read, and a Ctrl-C would no longer stop a
  long read; through a server the handler would need a connection of its own.
- Revisit when: a program meets it.
- Approved: chief's decision C1171, 2026-12-23, not the user's words. To undo, the user says: "design a safe client for signal handlers". The sentence on 5.38: chief's decision C1976, 2027-01-01, not the user's words; to undo as before.
  Asked for: no.

### On Windows, or with lockf locks alone, a pop can wait for as long as the file keeps changing
- Kind: known limitation
- What the operator sees: on Windows, or on a file system that takes `lockf` locks only, a `pop`, `popitem` or `setdefault` in a `.tsvz` store looks
  again for as long as another program rewrites the store faster than it can be read. It has no bound, and a `tsvz serve` on such a file system
  answers nobody else meanwhile. 5.21 answered at once, and could give the row twice. (In a `.tsv`-family file it ends from 5.37 on, but in a job list not before the last line has its end, or has stood still for 10 ms: see "A last line without its end" in the entry on a program that takes no lock.)
- Why: such a store is read by the names of its parts, and under such a lock its file cannot be opened again, so what changed is read without the
  lock. An error after some time would need a number that nothing gives.
- Revisit when: someone meets it.
- Approved: chief's decision C1172, 2026-12-23, not the user's words. To undo, the user says: "give pop an error after some time".
  Asked for: no.

### A Ctrl-C on a pop in a one-column file that waits for another program ends it only once that is done
- Kind: known limitation
- What the operator sees: a `tsvz serve` that is stopped by a Ctrl-C while a `pop` that it was sent waits for the lock of a one-column `.tsv`
  file (another program's long rewrite, or one that holds the file) ends only once that lock is free. (A `tsvz` command and a `TSVZClient`
  without a server end at the first Ctrl-C from 5.37 on, and nothing is written. Up to 5.36 a `pop` waited so too, and an `append` or a `set`
  wrote its row once it had the lock.)
- Why: the server waits for the thread that writes, which can still have rows to write that it has answered for.
- Revisit when: someone meets it.
- Approved: chief's decision C1172, 2026-12-23, not the user's words. To undo, the user says: "give pop an error after some time".
  Asked for: no.

### A strict reader given a comment header can miss a row where the file's first row has another width
- Kind: known limitation
- What the operator sees: a `.tsv`-family file whose header is a comment on line 1. From 5.24 on a row is padded to the file's first row,
  and to that comment only by a writer that is given it (`--x-header`, `header=`). A strict reader that is given it then leaves a row out,
  and gives the key's old one, in two cases:
  1. The comment has more cells than the first row, or there is no row yet, and the writer was not given it: under
     `#id<TAB>v<TAB>w`, `tsvz set F g 1` writes two cells. 5.23 the same.
  2. The first row has more cells than the comment, and the reader is 3.39 to 5.4, which takes only rows of exactly the header's cells:
     under `#id<TAB>v` and a first row of three cells (one more, or a tab at its end), `tsvz set F g 1` writes `g<TAB>1<TAB>`. It reads
     what 5.23 wrote, two cells, which every strict reader given no header leaves out.
- The way out: 1: give the writer the header too, or, where the file has no row yet, write one full row first. 2: upgrade that reader to
  5.5 or later, give it `strict=False`, or give the comment a cell for every column.
- Why: 1: a comment on line 1 is often an ordinary note (`# made by hand<TAB>2026`), and a count guessed from it would put empty cells at the
  end of every row. 2: no width suits both that old reader and a strict one that is given no header.
- Revisit when: someone keeps comment headers and writes without naming them, or reads such a file with 5.4 or earlier.
- Approved: 1: chief's decision C1201, 2026-12-24, not the user's words. To undo, the user says: "take a comment on line 1 for the header".
  2: chief's decision C1205, 2026-12-24, not the user's words. To undo, the user says: "pad rows to the comment's width". Asked for: no.

### A signal handler that waits for a store's file, while the thread it interrupted holds it, waits for ever
- Kind: known limitation
- What the operator sees: a program's signal handler writes to a store, closes a `TSVZed` of it, or waits for a thread or a program that
  writes to it, while the main thread, which it interrupted, holds that file's lock: the program hangs until SIGKILL, and other programs'
  writes to that store wait too. The lock is held while an append, a scrub, a clear or a rewrite writes, not while a scrub or a clear of a
  `.tsvz` reads, and through each read of a `.tsv`-family file. With a signal forced ten times a second: a handler that closes its store hung 3
  of 852 runs of a scrub and 5 of 120 of a clear (5.27: 3 and 6). The way out: set a flag in the handler and write in the program's loop, or
  make every scrub, clear and append of that store, and every read of a `.tsv`-family file, on a thread other than the main one, where
  handlers run.
- Why: a rewrite cannot be left half done.
- Revisit when: a program meets it.
- Approved: chief's decision C1344, 2026-12-25, not the user's words. To undo, the user says: "the write of each scrub and clear in a thread of its own".

### A program that takes no lock can lose a row to a rewrite or a scrub, or make a scrub give up
- Kind: known limitation
- What the operator sees: a program that takes no lock (a shell's `>>`, a copy or a `>` over the store, a `TSVZedLite` that writes to a `.tsv`-family file) writes while a `scrub`, a rewrite
  (`rewrite()`, an automatic one, a key deleted from a file of one column) or a `clear` of a `.tsvz` runs. What comes while the file is read is kept. **On Linux, on a
  disk of the machine's own, a program that opens the file for each row, as a shell does for each `>>`, loses next to nothing to the cut (5.36):** the file is cut while nobody else has it open, and who opens it waits
  until it is. (Only a shell that a busy machine holds up with the file open can still meet the cut in a pause, below: 1 of 400 scrubs beside two endless loops on two processors.) A row of a program that keeps it open (a logger, `done >> store`, `prog >> store &`), or of any where another program has the file open (a reader such as `tail -f`, or a `tsvz` that waits for the lock, as where several workers take jobs from one list: beside a shell loop without a pause four of them lost 3 jobs in 40 `popitem`s on CentOS 7, from a `.gz` list 4 in 1,143, on a Mac 26 in 30; a `popitem` on an NFS server itself beside a client's loop 54 in 700; on a very busy machine beside bursts of jobs four workers 557 in some 8,000. In 5.35 none in 4, 1 in 496, none in 7, 5 in 684 and 219: its `popitem`s from a plain list mostly did not end before such a loop did. This is more than in 5.35: `tsvz append` loses none), where the file is another user's or on a share, where the program that rewrites handles SIGURG itself, and on a Mac, can be lost
  in the very instant in which the file is written or cut, with no message, and on a busy machine all that came in some milliseconds. Programs that lock the file lose none. Runs that lost a row (scrubs of 8 KB on XFS, of 1 MB on NFS; with blocks, scrubs and `pop`s):

  | beside | 5.36 | 5.35 | 5.34 |
  |---|---|---|---|
  | `>>` for each row: a shell loop without a pause | 0 of 800 | 314 of 1,800 | 1,091 of 2,000 |
  | the same, two loops at once | 1 of 400 | 214 of 1,200 | 1,210 of 1,600 |
  | `gzip -c >>` for each row, some 1,500 a second | 0 of 1,200 | 22 of 2,400 | 0 of 2,400 |
  | a program that keeps the file open, single rows, 1,000 to 8,000 a second (busy machines) | 11 of 2,000 | 18 of 2,000 | 66 of 2,000 |
  | **the same, 10,000 a second, on CentOS 7: worse than 5.35** | 22 of 600 | 14 of 600 | 68 of 200 |
  | **the same, some 9,000 a second, on CentOS 7, scrubs of 1 MB: worse than 5.34** (scrubs of 8 KB: 54 and 67 of 300) | 52 of 300 | not counted | 34 of 300 |
  | the same, 10,000 a second, on other machines | 11 of 1,500 | 13 of 1,500 | 9 of 300 |
  | the same, rows in twos and bursts, Python's logging | 0 of 2,600; on a very busy machine 8 of 3,300 | 2 of 4,800; 13 of 3,300 | 81 of 4,800; 3 of 3,300 |
  | the same, without a pause | as 5.35 | 7 of 60 | 25 of 60 |
  | NFS: 20 rows a second of another host (a second mount stood in for it) | as 5.35 | 4 of 260 | 50 of 260 |
  | NFS: 100 to 1,000 rows a second of the host that scrubs | as 5.35 | 0 of 260 | 2 of 260 |
  | **NFS: a block of 450 KB of the host that scrubs, right as the rewrite of a store of 400 KB begins: worse than 5.34** | as 5.35 | 20 of 20 | 0 of 20 |
  | NFS: blocks of 4 to 450 KB of that host, at random times | as 5.35 | 0 of 400 | 2 of 400 |

  - **A last line without its end in a job list** (as in 5.36): a `popitem`, `pop` or `delete` (a `TSVZed`'s own rewrite and `clear()` too), in a list that is not compressed, waits until that line has its end, or nothing has come for 10 ms, and takes it for a job then. So beside a program that pauses within a job a worker is given a piece of it:
    `find`, `grep -rl` and `awk` write blocks of 4 or 8 KiB that end within a line (beside 20 of them, 1 s apart, one worker was given 20 pieces, with 5.36 too). And a `popitem` waits for as long as a script adds jobs with the line end first and never pauses (`printf '\njob' >>`; one of 5.36 stood for 86 s), and so does a `TSVZed`'s rewrite; a Ctrl-C ends a command's wait.
    What `>>` adds behind such a line before a `pop` has come is joined to it (`c`, then `echo d >>`: one job `cd`), as in any text file. The way out: `tsvz append`, or a line end behind each job (`echo "$job" >> jobs.tsv`). To undo, the user says: "a popitem leaves a last line without its end to its program".
  - **In the moment of the cut** (on CentOS 7 0.1 ms for 8 KB, 1 ms for 10 MB, 3.8 ms at the longest; 5.36) a program that opens the store without waiting (GNU `tar`, `gzip -c STORE`, `xz -c STORE`) is told `Resource temporarily unavailable`: run it again. (Of 10,000 `tar`s one after another
    beside a loop of `popitem`s 63 failed, 30 of them so, with 5.35 42.) A signal handler of the program that rewrites, which opens the same store in that moment, waits up to 45 s, and others with it: open no store in a signal handler.
  - **The wait.** Where rows came since the file was read, and the program keeps the file open, it is cut in a pause between them (5.35): once none has come for a quarter to a half of the longest pause so far, or
    of the shorter of the last two where rows come singly (5.36), 2 to 4 ms at the most. Others wait for the lock as long: up to 1 s beside 10,000 rows a second, 1 to 2 s beside a program that never pauses, at times much longer (3 s beside 16 such programs, in 5.34 1.5 s; more than 10 s beside threads
    that compute, as in 5.34), and some 2 s longer beside another host's rows on NFS, or on a slow FUSE mount beside a program whose pauses are shorter than some five looks at the end of the
    file (of 1 ms each: 200 rows a second; in 5.35 beside 50, with the same few lost rows).
  - **Over NFS what another host appends with `>>` can be lost at any time, and can go over what `tsvz append` adds,** whatever runs: its client writes where it last saw the end of the file, so two hosts write over each other. (Beside some 165 jobs a second that a script on the server added, a client that ran one `tsvz popitem` of 5.36 after another lost 98 jobs in 505, and 36 lines came that nobody wrote: two rounds of 45 s, NFSv4.1. And a program that keeps the store open and writes now and then destroys what others add with `tsvz append` too: beside a shell that added a line every 3 s 12 of 76 such rows were gone, and 72 where something on its host read the store ten times a second.) A `scrub` asks the
    server where the file ends before it writes there and before it cuts (5.35; not before the cut where its own host appends too, or after 2 s).
  - **On NFSv4.1 programs on a client can hang where several of them write to one store or take from one list,** for some minutes or until that machine restarts (then a Ctrl-C does not end them, and a shell's `>>` to it hangs too; its lock can stay at the server, and hold up the other hosts), or end with
    `Bad file descriptor`. Seen with CentOS 7 (3.10.0-1160) and Rocky 8 (4.18.0-553), in every version, beside a writer on the file server and between two clients: the client's kernel gives a file back that the server had left to it (a delegation), and waits for a lock of its own. The way out:
    mount it as NFSv3 (`vers=3`), on which none hung. Or `sysctl fs.leases-enable=0` on a Linux server, before the share is mounted: then it leaves no file to a client, and none hung in 123 runs of a minute, where 6 of 127 did with leases. But every program of that host goes without leases then: a rewrite by `tsvz` on its
    own disks cuts a file as on a share, and a file server that uses them (Samba) loses its oplocks.
  - **A block on a share.** Where `>>`, from any host, appends more than the rewrite has room for (some 12 KB, more for a large store) just as it begins to write, the rewrite fails, exit 1, and the old text stays (5.35):
    run it again. Of a block longer than the store by some 20 KB or more about a page is lost then (of a compressed file the member that held it), and a line made of the front of one row and the
    end of another can be left, a row that nobody wrote.
  - **A compressed `.tsv`-family file,** where the program writes a block in several pieces (`gzip` on a Mac always, on CentOS 7 one of more than about 30 KB of rows): that whole block is lost. A `pop`, `popitem` or `delete` of `tsvz`, a `TSVZClient` or a `TSVZedLite` in a
    list of one column (a `TSVZed`'s own from 5.37 only) leaves a block that is not all there yet behind the text (5.36), and loses it only where a piece of it comes in the instant of the cut.
    A `tsvz` command, `appendTabularFile()` and a `TSVZClient` wait, before they open the file, take a lock or ask a server, until a block that is under way is whole, or nothing has come for 1 s (but in a `.lzma` file, where nothing tells where a block begins: 5.38) (5.37; beside `gzip -c` of 1 to 12 MB
    of rows on CentOS 7 all 600 such blocks stayed whole, in 5.36 18 of 600), and from 5.38 on also where its text stops within a row, as that of `pbzip2`, and of `bgzip` before htslib 1.17, does at each block's end (beside such a program 12 appends of 5.36 lost 12 rows and left 24 that nobody wrote, now none; with rows of a few bytes one can still come within a row: 28 of 1,500 appends at 8 bytes a row, 3 at 20, none of 500 at 50). Deferred: a `pop` or `popitem` of a compressed list of one column that comes between the two members of a row that such a program cut gives its front (in 5.36 too: 27 pieces in 993 `popitem`s beside two blocks of some 15 jobs every 60 ms). (To wait there as an append does left 9 of them, and a `popitem` beside `printf '\njob' | gzip -c >>` then waited for three jobs each time, up to 2.7 s, where it now waits for none.) A `TSVZed`'s own rewrite leaves such a block there too, unless nothing has come for 2 s (5.37).
    A program that keeps a `TSVZed` or a `TSVZedLite` open does not wait, and breaks such a block, as up to 5.36: a `TSVZed` holds rows that it has taken, which a kill in the wait would lose, and a `TSVZedLite` is made for
    one writer. (A `TSVZed` that writes within 2 s after such a program was killed puts its row behind the cut block: `tsvz` reads it, `gzip -dc` stops in front of it, and `tsvz verify` exits 1, until a `TSVZed` writes the file again 2 s or more later, or a `tsvz scrub`.) A program that pauses longer within a block still loses it (`slow-program | gzip -c >> store`). So does any block on a share whose server's clock is 2 s or more behind, where an append waits 10 ms only. So does one that goes into a numbered part of a `.tsvz` store (`s.tsvz.2.gz`), which is not looked at. So does any in a `.lzma` file, for which nobody waits (5.38). So does any on a kernel that has `lockf` locks alone (CentOS 7.0 to 7.4), where nobody waits. So does one that begins a block while an append is made:
    beside a program that writes blocks of 400 rows all the time, some 3 ms apart, one program's appends broke 153 of 674 and 160 of 629 blocks (5.36: 305 of 618 and 379 of 613), four programs' 416 of 725 and 428 of 674 (5.36: 614 of 767 and 433 of 677). The way out: `... | tsvz append s.gz -`. And where blocks of more than about 1 MB compressed follow each other without a pause of 1 s (a loop of
    `gzip -c big >> store`), or a program goes on writing one, or blocks whose end nothing shows (text without any line end, zero bytes behind each block, the older lzma format in an `.xz` file), an append waits for as long as that goes on, holding nothing: it says so after 5 to 10 s, and `timeout` or a Ctrl-C ends it.
  - **A program that is within a line** at each of three tries, and goes on with it within 10 ms, as a local `cp` does: the scrub gives up, exit 1 (`kept changing`), nothing written. (A line that stands still
    longer stays, behind what is written, for its program to go on with (5.39), but where no program has the file open for writing: then it is dropped from a `.tsvz` store, and is a row of a `.tsv` file. Where that cannot be told (a share, a Mac, Windows, FAT, most FUSE mounts, another user's file), so it is once the file was not written to for a minute (by the server's clock on a share): a program that pauses longer within a line still loses that row there. A program of an NFSv3 client does not count as having the file open on the file server's own disk, where a scrub takes its line, as in 5.38: run the scrub on a client. What a killed program left stays there within that minute, and, on a disk of the machine's own, while a program has the file open for writing (a `TSVZedLite` does, so its own `clear()` of a `.tsvz` store leaves such a line at any age): a `tsvz append` cuts it off or ends it, but a `>>` is joined to it, loses its row and gives the cut line's key a value that nobody wrote, where 5.38 had dropped the line (`.tsvz`) or ended it (`.tsv`). So do zero bytes that a loss of power left behind a line's text. Not in a `.tsv` list of one column, nor a `.tsv` file with no line but that one, which are scrubbed as in 5.38. A scrub that is killed between its write and its cut leaves such a front as a line.)
  - **A copy over the store** can be lost, or mixed with old rows. One that stands still meanwhile, or stands at a line's end, goes on behind the cut: mostly that leaves empty lines or zero bytes, which a read passes
    over; rows are lost where the scrub makes the file longer, as with a `.tsvz` that has no `#_version_#` line yet (1 of 120 slow copies, up to 800 rows; with rows all 16 bytes long 38 of 40).
- The way out: `tsvz append` in the script; put a new file in a store's place with `mv`.
- Why: only one that opens the file can be held back (by a lease, which Linux gives while nobody else has it open); a cut takes with it what was appended since the last look (only ext4 and XFS can take whole blocks out from before such rows instead, by a call that Python has no name for), and NFS has no append that the server puts at the end.
- Revisit when: somebody loses a row so, or needs it otherwise.
- Approved: a rewrite: 2026-11-06, the user chose "Known limitation (Recommended)"; a scrub: 2026-12-25, the user chose "Known limitation, in the README
  (Recommended)". Narrowed in 5.31: a scrub gets through beside `>>`, where 5.30 gave up in 15 of those 36, and a row that is appended as it writes its first
  copy stays; up to 5.30 a rewrite lost every row that came while it ran, and could take a half-written line for a whole one (5.31 takes one so only where its
  writer stands still within it for 10 ms or more). Two entries up to 5.32. A whole `cp` while a scrub runs: chief's decision C1753, 2026-12-28, not the user's words. To undo, the user says:
  "the scrub compares the old text once more before it writes". Widened in 5.35 to 4,000 to 10,000 single rows a second: chief's decision C1814, 2026-12-29, not the user's words; to undo:
  "both wait for a cut that knows an even stream and cuts right behind a row there". The long block of this host on a share: chief's decision C1815, 2026-12-29, not the user's words; to undo:
  "5.35 waits for a form that looks once more behind its first write". The cut and its figures, and what NFS does: measured on 2026-12-28 and 12-29. In two short counts over NFS, with an earlier form of the cut, one scrub lost rows and none of 5.34 did: 1 of 100 beside 2 rows a second of another client, and 1 of 40 beside a `cat` of 20 MB (one write of it, 512 KB). The moment of the cut: chief's decision C1838, 2026-12-30, not the user's words; to undo: "TSVZ: no lease, a cut goes by the pauses alone". Widened to several workers that take jobs from one list beside a shell's `>>`: chief's decision C1844, 2026-12-30, not the user's words; to undo: "TSVZ: a pop writes spaces over its job's line in place of the cut", in 5.37. Then the user, 2026-12-30: "Leave it, use tsvz append (Recommended)". The option as they saw it: "It stays as in 5.36, a known limitation; README and the notes tell scripts to add jobs with `tsvz append`. Nothing more is built." What an append's wait for a compressed block does not cover, and that this wait has no limit: chief's decision C1940, 2026-12-31, not the user's words; to undo: "take the wait out of 5.37", "a limit on that wait". A last line without its end in a job list: chief's decision C1974, 2027-01-01, not the user's words (it writes out the user's pick of 2026-12-30, above); to undo: "a popitem leaves a last line without its end to its program". NFSv4.1 with CentOS 7 as the client: chief's decision C1975, 2027-01-01, not the user's words; no undo is known. What it says of Rocky 8, of the server, of two clients and of `fs.leases-enable`: chief's decision C2020, 2027-01-01, not the user's words; to undo: "only what was decided for CentOS 7". The bullet "A program that is within a line" in its words of 5.39 (the front of a line stays behind a scrub): chief's decision C2019, 2027-01-01, not the user's words; to undo: "a scrub drops a line without its end at once". Of the wait for a compressed block: that there is none in a `.lzma` file, blocks whose end nothing shows, and the row that a `TSVZed` puts behind a cut block: chief's decision C1977, 2027-01-01, not the user's words; to undo as C1940's. That over NFS a `>>` can go over what `tsvz append` adds: chief's decision C2044, 2027-01-01, not the user's words; to undo: "take the clause out".

### A line torn as it is appended to a .tsv file is read as a shorter row, or deletes its key
- Kind: known limitation
- What the operator sees: a power cut, or a kill within an append of several pages, can leave the last line of a `.tsv`-family file cut. It is read as a
  shortened row, or, cut before its first value, deletes its key. The way out: a `.tsvz` store, which drops such a line.
- Why: only the missing line end tells it from a last line that somebody typed, which README promises to read.
- Revisit when: somebody loses a row so.
- Approved: chief's decision C1502, 2026-12-26, not the user's words. To undo, the user says: "a line without its end never deletes a key, in both tools".
  Asked for: no.

### A power cut in the moment of a rewrite can leave a row too many, or an older value
- Kind: known limitation
- What the operator sees, in a model of a disk that writes pages in any order (no real power cut was tried): a row too many, made of the pieces of two
  lines; a row that was deleted before, back whole (5.30 the same); an older value in a file whose defaults were changed later; a row longer than 4 KB cut
  short. The way out: set or delete that row.
- Why: a disk writes pages in any order, and a rewrite syncs three or four times already.
- Revisit when: somebody finds such a row.
- Approved: chief's decisions C1503 and, for the deleted row, C1514, 2026-12-26, not the user's words. To undo, the user says: "a fourth sync at each
  rewrite". Asked for: no.

### Without a header, a cut rewrite can bring deleted keys back where line 1 is empty and the first row is longer than 4 KB
- Kind: known limitation
- What the operator sees: a `.tsv`-family file of that shape, whose rewrite is killed at one certain moment, shows keys again that were deleted. 5.30 did not
  do so to that file. The way out: give the file a header, or use a `.tsvz` store.
- Why: a rewrite takes the number of columns from the first page of the file; to read on for the first row would cost every rewrite of such a file more.
- Revisit when: somebody meets it.
- Approved: chief's decision C1515, 2026-12-26, not the user's words. To undo, the user says: "read further for the first row". Asked for: no.

### A compressed .tsvz store that stops at damage does not read what is appended after a killed rewrite
- Kind: known limitation
- What the operator sees: in a compressed store with `#_on_corruption_#` `stop`, after a scrub or a rewrite that was killed: rows appended since are not read,
  reads end with exit code 1, and the next scrub moves those rows into the `.damaged-<time>` copy that it keeps. The way out: scrub at once after a kill, or
  take the rows from that copy; or leave the policy at its default, `recover`, which reads on.
- Why: `stop` says that nothing behind a damaged place counts, and a killed rewrite leaves such a place.
- Revisit when: somebody uses `stop` with a compressed store and loses rows so.
- Approved: chief's decision C1516, 2026-12-26, not the user's words. To undo, the user says: "a rewrite of such a store goes over the old text at once".
  Asked for: no.

### A pop from a file of one column whose rewrite fails can lose its row
- Kind: known limitation
- What the operator sees: a `pop` or `popitem` (`tsvz`, or a `TSVZClient`) takes a row out of a `.tsv`-family file of one column by rewriting the file. Where a write or a
  sync of that rewrite fails (an I/O error), it exits 1 (`OSError`) without the row, and the file is as it was, with the row. But where every later write fails too, so that nothing
  can be put back, and where the cut behind the new text or the last sync alone fails, which follow the whole text, the row can be out of the file: the job is in neither place. The error says whether the row is in the file or can be out of it, and names the
  row. A `TSVZedLite` can lose it the same way, and its error does not name it.
  Each new try while the cut or the last sync keeps failing takes out one more row, and with the cut the file more than doubles.
- The way out: put the row that the error names back (`tsvz append`) where the file no longer has it and no other program has taken it since; or a list with a second column (`job1<TAB>-`): a `pop`
  from it appends a line, and prints its row where only the sync fails (on NFS, from 5.39 on, that line is cut off again: it exits 1, and the row stays).
- Why: the error does not say whether all was written but for the last sync, or the write stopped half way. Three builds gave the row out with the error. One gave out a job that was still in the
  list, one exited 0 over a half-written list, and one (for 5.33) wrote the file into a known state after the failure, which could take out a row that a program with no lock had just appended and
  leave a piece of a line as a job.
- Revisit when: somebody loses a job so.
- Approved: chief's decision C1625, 2026-12-27, not the user's words. The user did not ask for it. To undo, the user says: "a one-column file gets a deletion line in
  place of a rewrite". Narrowed in 5.35: up to 5.34 one call that failed could do it, once the text stood behind the old one.

### On Windows, a TSVZedLite that several threads read can miss keys that are there
- Kind: known limitation
- What the operator sees: on Windows, and elsewhere with a file object of the program's own (`fileObj=`), a lookup in one `TSVZedLite` that several threads use can raise `KeyError` for a key that is
  there or, rarely, give cells of another row, as up to 5.31 everywhere: one thread moves the file's position between another's seek and its read.
- The way out: a `TSVZedLite` for each thread, or a `TSVZed`.
- Why: Windows, and such an object, have no read that leaves the file's position alone (`os.pread`), which ends it elsewhere. A lock around the seek and the read was built for 5.33 in two forms and
  taken out: with the first a forked child's lookup waited for ever, with the second one after a Ctrl-C did.
- Revisit when: somebody uses `TSVZedLite` with threads on Windows.
- Approved: chief's decision C1625, 2026-12-27, not the user's words. The user did not ask for it. To undo, the user says: "build the lock a third time".

### A program that ends while its store still reads can, very rarely, die at its very end
- Kind: known limitation
- What the operator sees: a program with a `TSVZed` of a `.tsv`-family file ends while the store's writer thread is in a read that takes more than 0.2 s then (a file of
  more than about 20,000 rows on a busy machine), or as it gets another program's lock: it can end by SIGABRT (exit code 134 in a shell) once all its work is done and written. 5.31
  did so in about one of 4,000 runs beside another program's appends, also with small files; 5.32, which gives the thread 0.2 s to end, in none of 41,000, and in none of 2,000 with
  such long reads.
- The way out: `close()` the store before the program ends.
- Why: the thread hashes what it reads with OpenSSL; its end and OpenSSL's own clean-up as the program ends can free the same memory. A longer wait would hold up every program whose
  store waits for another one's lock. BLAKE2 from Python's own module, with no wait, was built for 5.33 and taken out: the system Pythons of CentOS, Rocky and Alma have no SHA-2 of their own, and in FIPS
  mode no BLAKE2, so the wait has to stay for them; and where the processor has instructions for SHA-256, to follow another program's append took the thread 1.5 to 2.8 times as long.
- Revisit when: somebody sees it.
- Approved: chief's decision C1625, 2026-12-27, not the user's words. The user did not ask for it. To undo, the user says: "a longer wait at the end".

### On btrfs, ZFS, network mounts and a Mac nothing is rewritten without room for the text twice
- Kind: known limitation
- What the operator sees: on a full disk or over a quota a `scrub`, a `rewrite()`, and a `clear`, or a `delete` or `pop` in a file of one column, that a cut alone cannot do,
  fail (`No space left on device` or `Disk quota exceeded`; `tsvz` exits 1), and the file stays as it was (one that is not compressed and has no last line end gets one): on Linux on btrfs, ZFS, bcachefs and a network mount (NFS, SMB,
  Lustre, GPFS, BeeGFS, Ceph, AFS, OrangeFS, Weka, PanFS, sshfs, GlusterFS, 9p, virtiofs), and on a Mac; on mergerfs where the disk that has the file is one of these. Up to 5.33 they wrote
  over the old text there. Everywhere else (ext4, XFS, F2FS, tmpfs) they still do, and put it back where that fails.
- Where the file system's figure says that there is room, the room is tried (5.35), in a file beside the store (`.tsvz-room-<number>`) that is gone again before the store is written to. A program that is killed as
  it tries can leave that file, with rows in it: the next rewrite of that file that tries the room removes it, a `clear` does not (after another file is moved into its place, remove it by hand). Where another program takes the last of the room between the
  two, or no trial can be made (the folder takes no file, or the program cannot give a file the store's owner and group) and a quota is used up, which the figure does not show, such a rewrite fails only as it
  writes (exit status 1): it puts the file back as it was, or, where that needs room too, leaves it longer, and can then do what the entry "On a nearly full share whose server writes each block anew a rewrite can
  fail half way" says.
- A `TSVZed` on a file of one column still gives the row that it pops, from memory. Until there is room the row stays in the file, where another program can take it again, and what the store
  sets after it waits in memory. A `close()` before that leaves the row in the file, and says so.
- On btrfs and ZFS room for the new text once is too little: up to 5.34 such a rewrite could fail once the second text was there; from 5.35 on it is refused (exit status 1), and the file stays as it was. So is a
  `delete`, `pop` or `popitem first` of `tsvz` or a `TSVZClient` (in a compressed file a `popitem` too), and a `TSVZedLite`'s `del`, in a file of one column on a network mount of Linux (the user, 2026-12-29). A `TSVZed`'s own rewrite asks once.
- Rows can still be gone or old, and the error then says that the file is damaged, where nothing tells that the old text cannot be written over: in a container's own layer (overlay) that lies on
  ZFS (one on btrfs is known by its count of inodes, and refused: 5.35), or on a
  FUSE mount that is not named here and lies on btrfs or ZFS; on mergerfs where the program does not see its disks (in a container); on Linux before 3.15 (CentOS 7 before 7.2), and in a
  chroot that is no mount of its own or has no `/proc`; and on systems other than Linux and a Mac (ZFS on FreeBSD, a share on Windows). And under a `ulimit -f` that stops the second text,
  together with a quota that is nearly used up: the size limit alone says nothing of the room, so the old text is written over there on every file system.
- On a btrfs without one free block what a cut alone does fails too, as up to 5.33.
- The way out: make room first, room for the new text once more (for a `pop` or `delete` in a file of one column on a network mount twice), on btrfs, ZFS and a Mac three times to be safe: `rm`, and `truncate -s 0` of a file that you no longer need, work on a full disk.
- Why: btrfs and ZFS write each block anew, and so may the server of a mount: writing over the old text needs room too, and so does putting it back. On a btrfs with less room than the text
  needs, 5.30 and 5.33 lost 3,493 to 10,000 of 20,000 rows, and 5.33 up to as many on an overlay and on a mergerfs over one; a full ext4, XFS, F2FS or tmpfs lost none. The others were not
  run. The list of names is `_WRITES_ANEW` in TSVZ.py.
- Revisit when: somebody has to rewrite a file on such a mount to get room, or loses rows on a mount that the list does not name.
- Approved: the user, 2026-12-27: "Refuse only where unsafe (Recommended)". The option as they saw it: refuse a rewrite without room only on btrfs, ZFS, network mounts and a Mac, by type;
  write over elsewhere (tmpfs, mergerfs, ext4, XFS) as today; the price is a short list of names to keep.
  That a `TSVZed` still gives the row: chief's decision C1674, 2026-12-27, not the user's words. To undo, the user says: "popitem raises on a full share".
  The case of a full disk with a `ulimit -f` no larger than the file (chief's decision C1725, 2026-12-28) has ended in 5.35: the room is looked at there too.

### After a rewrite that failed, a `>>` behind a last line without an end can take that row along
- Kind: deferred
- What the operator sees: the last line of a file has no end, a rewrite of the file fails, and another program appends a row with `>>` before the next try. The two
  are one line in the file then, as in every version; a `TSVZed` that is open reads it so from 5.34 on: the appended row is missing and the last row is changed (`k1199ext` in a job list),
  where 5.33 still had its own last row in memory and wrote that back. From 5.35 on a file that is not compressed gets its last line end first, whatever fails then, so it takes a disk that has no room
  for that one byte (on ext4 and XFS a file that also fills its last block), or a `.tsv.gz` while a row of the store's own waits.
- The way out: `tsvz append`, or any append of TSVZ's own, ends the line first.
- Why: from 5.34 on a store goes on following a file that a failed rewrite left as it was, so that rows which others removed do not come back.
- Revisit when: the next version: whether what is left of it is worth a fix, or is a known limitation.
- Noted: 2026-12-28, found by the last reading of 5.34; narrowed in 5.35.

### The next append to a compressed .tsvz store makes a row of a last line that has no end
- Kind: known limitation
- What the operator sees: the last line of a `.tsvz.gz` (or `.bz2`, `.xz`, `.zst`) store has no end. Such a file comes from a store that was half written when it was compressed, or from
  `printf ... | gzip`. A read leaves that line out; the next append ends it, and from then on it is a row, which can be half a value over a whole one. A `scrub` that is killed part way can show it too, until the next
  one. In a `.tsvz` store that is not compressed an append takes such a line away.
- The way out: `scrub` the store first, which drops the line; or, where it is meant to be a row, compress the text with its last line end.
- Why: nobody can tell there whether the line was cut or is whole.
- Revisit when: somebody meets it.
- Approved: chief's decision C1754, 2026-12-28, not the user's words. To undo, the user says: "the last piece of a compressed file is written anew at an append".

### On a nearly full share whose server writes each block anew a rewrite can fail half way
- Kind: known limitation
- What the operator sees: over a share whose server writes each block anew (btrfs, ZFS), and nearly full, a `scrub` or another rewrite can pass the trial of the room, or have none, and still exit 1 as it
  writes over the old text. A line that nobody wrote, pieces of two lines, can stand in it and look like any other, in a file of one column a job that a later `pop` hands out, and the file can be left
  longer. In tests on NFS with the server on btrfs, with room for 1.3, 1.8 and 2.5 times the text, `sync` and `async`: a `scrub` lost no row; 20 of 120 left such a line, in 5.34 19.
  A `delete` or a `pop` in a file of one column asks there for room for the text twice, as on btrfs and ZFS: without it the command exits 1 (`No space left on device` or `Disk quota exceeded`) and the
  file stays as it was. (A `TSVZed` rewrites such a file as any other: it asks once.) With that room it can still fail half way on a mount with `sync`: the job can be out of the file (the message names it), and a line that nobody wrote can stand in it, with a long
  run of `#`. `pop`s from a list of 1 MB that failed so: 13 of 60 with room for 2.5 times the list, 9 of 40 with 3 times, 1 of 40 with 4 times. On other mounts none did, at 1.3 to 4 times.
  Up to 5.35 it asked for room once: of 120 `pop`s 11 went through, 31 took the job out though they exited 1 and 23 left a line that nobody wrote; 5.34: 9, 36 and 33.
- The way out: make room (on a mount with `sync` 4 times the list was not always enough), or run `tsvz` on the server itself, where btrfs is asked for the room twice and no `pop` failed half way (1.3 to
  2.5 times). After a failure put back the job that the message names (`tsvz append`), delete a line that nobody wrote by hand before the next `pop`, then `scrub`.
- Why: a client cannot tell which servers write so, and to ask for room twice would refuse what goes through on the others (up to 5.35 all 240 rewrites on ext4 and XFS servers did). A job list asks twice
  all the same: a made-up line there is a job that a program then runs.
- Revisit when: somebody loses a job so, or a synced filler (not built) ends the made-up lines.
- Approved: the user, 2026-12-28: "Once on a share". The option as they saw it: "One text's room is enough on a share, as in 5.34; the damage on a btrfs or ZFS server (a job taken out though the command
  failed, made-up lines) is written down as a known limitation." It was not the option that was recommended. That a `delete` or a `pop` of a job list asks for room twice: the user, 2026-12-29: "Job lists ask twice (Recommended)": "Only a file of one column (a job list) asks for the room twice: a `pop` or `delete` without that room exits 1, says so and changes nothing, also on an ext4 or XFS server with room between once and about twice the list. Every store, `scrub` and `clear` stays as picked. In tsvz-rs 0.2.15 and TSVZ 5.36."

### A rewrite that finds a full NFS share only as it writes can leave the file longer
- Kind: deferred
- What the operator sees: the room is tried before a rewrite writes to the store. Where another program takes the last of it after that, where the quota is that of the store's owner and somebody
  else runs the rewrite (or one who may not give a file the store's group), or where the store's folder takes no file (some servers make none once the quota is used up), a `scrub`, another
  rewrite, or a `delete` or `pop` in a file of one column, exits 1 and the file can be longer by up to its own length and a few pages of empty lines, comment lines and zero bytes. Where the
  refused write is the one behind the old text, the rows that were in it are there (where it is the one over it, on a server that writes each block anew: see "On btrfs, ZFS, network mounts and a
  Mac ..."). A `.tsvz` store then warns as it is read; the next `scrub` with room keeps what cannot be read in a `.damaged-` copy (`.tsvz`, `.tsvz.bz2`), and in a folder that takes no new file
  leaves those bytes in the store and goes on warning. Where the server took part of the write and that part ends within a line, a row that `>>` appends behind it can be missing from a plain
  `.tsv` file (seen on a stand-in that cuts it within a page, not where it ends at one; no real share).
- The way out: make room, then `scrub`.
- Why: NFS counts a refused write in the file's length, and the write does not say how far it got: nothing tells those bytes from rows that another program appended meanwhile.
- Revisit when: the next version.
- Noted: 2026-12-28.

### On NFS a scrub of a compressed store can leave out rows that another host has just added, and a pop can miss a job
- Kind: deferred
- What the operator sees: an NFS client can keep a page of a store that it read just before another host appended: with zero bytes for the new rows, though the file's length and time are right. A `scrub` of a compressed store
  (`.gz`, `.bz2`, `.xz`, `.zst`) that reads such a page takes the store's end for damaged. It says so, keeps the whole file as `<file>.damaged-<time>`, and writes the store without those rows, exit status 0. And a `pop`, `popitem` or
  `setdefault`, in a store of any kind, that by such a page has nothing to write answers by it: exit status 3 though the job is there (it stays in the store), or the row as it was before the other host's change. All as up to 5.38, where
  a scrub, a `TSVZed` and a `setdefault` lost rows of stores that are not compressed so too. Such a page mostly goes within 0.2 s, on CentOS 7 now and then only as the next row is appended (2.2 s in one run, with 5.38). **But while a program on that host has the store open for writing** (a shell's `exec >> store.tsvz`, a `TSVZedLite`) it
  stays, also though that program writes nothing: of 121 jobs that another host added in a minute `popitem` gave one, and said for the rest that there is none (CentOS 7 and Rocky 8, NFSv3 and v4.1; a `.tsv` file is not concerned). `get` says there that the key is missing, `read` leaves the row out with exit status 0, both with the warning `ignored uncommitted bytes after the last newline` and zero bytes behind it; and a `scrub` of a `.tsvz.gz` left the
  new row out each time (6 of 6), though no other host was writing by then. Waiting or a new process does not end it. The end of that program does on Rocky 8, not on CentOS 7. `dd if=store.tsvz iflag=nocache count=0` on that host does on both, until another host adds the next row.
- The way out: let no program keep the store open there (`prog | tsvz append store -`, which writes once `prog` has ended). `scrub` a compressed store only on a host where no program has it open for writing, while no other host writes to it, on CentOS 7 after that `dd`; rows that are gone are in the
  `.damaged-` copy. Let a worker that is told that a list is empty ask once more some seconds later before it ends; beside such a program that does not help.
- Why: under the lock the store is compared with what was read before it, but not where that read as damaged, nor where there is nothing to write. The cure is to read past the client's pages before the lock too; then nothing is left to compare.
- Revisit when: the next version.
- Noted: 2027-01-01, with 5.39.

### On NFS a TSVZedLite on a .tsv file learns only at its close that there was no room
- Kind: known limitation
- What the operator sees: on an NFS share with no room left, or over a quota there, `lite['key'] = row` and `del lite['key']` on a `.tsv` file go through, and `close()` raises `No space left on device` or `Disk quota exceeded`. What was
  set or deleted since the room ran out is missing, and the front of a line can stand in the file. A program that ends without a `close()` gets the error on stderr alone, and its exit status does not show it.
- The way out: `close()` the store, or use it in a `with` block, and take an error there for lost rows; or a `TSVZed`, `appendTabularFile()` or a `.tsvz` store, which ask the server at each write (and cut off what had no room).
- Why: it holds the file open and takes no lock on it, so nothing but a sync would ask the server before the close: some 8 ms a row where a set takes 0.1 ms (CentOS 7, NFSv3 and v4.1).
- Revisit when: somebody loses rows so.
- Approved: chief's decision C2018, 2027-01-01, not the user's words. To undo, the user says: "a TSVZedLite syncs each row on NFS".
- Noted: 2027-01-01, with 5.39.

### Where only the cut of a store's rewrite fails, a row that `>>` added meanwhile is lost
- Kind: deferred
- What the operator sees: a `TSVZed` rewrites its file, all of the new text is written, and then the cut behind it, or the write that moves up what others have appended, fails (an I/O error). A row that a shell's `>>` appended while that
  rewrite ran is in the file then, but the store takes the whole file for what it wrote or knew, and its next write of the file leaves the row out: `rewrite()` and `mapToFile()` write it at once, as they try again with
  `hardMapToFile()`. No message names the row. (From 5.36 on such a row stays where the last sync fails, or an earlier call and the old text is put back; `mapToFile()` and `hardMapToFile()` lost it there too.)
- The way out: `tsvz append`, which takes the lock.
- Why: behind the new text the file still holds the rest of the old one, whose rows would come back.
- Revisit when: the next version: a fix, or a known limitation to be asked.
- Noted: 2026-12-28, found by the review of 5.35; narrowed in 5.36.

### On a share a killed rewrite can leave a line of zero bytes
- Kind: known limitation
- What the operator sees: a rewrite of a file on an NFS or SMB share is killed just as it begins to write (53 of 537 kills of a `pop` or `scrub` on NFS, 1 of 355 on SMB; in 5.34 none). A run of zero bytes up to about as long as the store itself, and some 20 KB or more on top,
  then stands behind the last row, as a line of its own, until the next rewrite. No row is lost, and `tsvz` reads every row; `awk` takes the line for a row, a shell's `read` does not. In a `.tsvz` store a read warns of it, `tsvz verify` exits 1, and the next `scrub` leaves a copy of
  the damaged part. One that says `#_on_corruption_#` `stop` ends each read there, exit 1: a row written behind it is not shown, though `tsvz set` exits 0, and that `scrub` (exit 1) keeps it in the copy alone.
- The way out: `scrub` after a kill, before you write to a store that says `stop`; in a script pass over lines of zero bytes.
- Why: the last page of what a rewrite writes there goes in first, so that nothing that another host appends meanwhile is written over; the bytes in front of it are zero until the next write.
- Revisit when: somebody meets it.
- Approved: the user, 2026-12-29: "Known limitation (Recommended)". The option as they saw it: "It stays as its entry says: a kill has to meet a few milliseconds on a share, one `scrub` ends it; nothing is built."

### On a share that is mounted `sync` a killed rewrite can leave a line that nobody wrote
- Kind: known limitation
- What the operator sees: a `pop`, `delete`, `scrub` or other rewrite of a file of one column on an NFS mount with the option `sync` or `noac` (or an SMB mount with `sync` where `stat -f -c %S` says 8192 or more) is killed within a write.
  A line made of the pieces of two can then stand in the file, `job-0002####...`: a job that nobody wrote, which the next `pop` can give and a `scrub` keeps. No row is gone, and in a file of more columns the whole row counts. (By a model of every page at
  which a kill can end a write; 354 kills of a `pop` or `scrub` on a real NFS share with `sync` or `noac` left none; nor did 176 on SMB, whose client writes 4 KiB at a time there.) In this narrow case 5.35 does worse than 5.34.
- The way out: delete that line by hand, before the next `pop`.
- Why: each write waits for the server there. Page by page, which leaves no such line, a rewrite of 1 MB on an NFS share held the lock for 4 s, in 5.34 too; in pieces of what the mount writes with one call 0.2 s.
- Revisit when: somebody finds such a line.
- Approved: 2026-12-29, chief's decision C1789 (not the user's words; the user is told). The user did not ask for it. Undo: "page by page on `sync` mounts too, with those seconds under the lock".

### A strict append looks at the header before it takes the lock
- Kind: known limitation
- What the operator sees: `tsvz append --x-header ... --x-strict`: where another program writes another header just then, the row goes under that one.
- The way out: give every program that writes the store the same header.
- Why: as old as that part (found by the last readings of 5.38). A second look under the lock was built for 5.39 and taken out again: 16 lines that read a compressed file's first block with the file locked, for a case that nobody has met.
- Revisit when: somebody meets it.
- Approved: chief's decision C2016, 2027-01-01, not the user's words. To undo, the user says: "look at the header again under the lock".
- Noted: 2026-12-31, with 5.38.

### An append or a TSVZed's rewrite beside a program that writes in blocks breaks its line
- Kind: known limitation
- What the operator sees: a program writes to the store in blocks that end within a line (`prog >> store &`: most programs, where their output is no terminal), and pauses there for 10 ms or more. A `tsvz append`, `set`, `setdefault`, `delete`, `pop` or `popitem`, or a store's own
  append, that comes then cuts that front of a line off (`.tsvz`) or gives it an end (`.tsv`); so do a `TSVZed`'s `rewrite()` and a `clear` of a `.tsv` file. The rest becomes a line that nobody wrote, and the row is gone.
  Beside 1,000 bytes every 40 ms 188 of 381 sets in a `.tsvz` store did so, 80 of 81 in a `.tsv` file, and 78 of 91 rewrites. (A `scrub`, and a `clear` of a `.tsvz` store, leave such a line to its program from 5.39 on: not in a `.tsv` list of one column, nor a `.tsv` file with no line but that one.)
  Where such a block comes right before the write of an append, its first row goes on in that line, and all that it writes goes in once more behind an empty line (5.39; up to 5.38 that row was gone, though told as written). So the file holds those rows twice, which `tsvz` reads as one, and a line that
  nobody wrote, of the program's front and that row: a worker that takes from a list can be given it. Where the disk is full just then, the command fails, and its rows behind the first can be there all the same.
- The way out: `prog | tsvz append store -`, or a program that writes line by line (`stdbuf -oL prog >> store`, `grep --line-buffered`, `print(..., flush=True)`).
- Why: an append has no other place for its row than behind that front, and a `TSVZed` has taken the front for a row already, as every reader of a `.tsv` file does.
- Revisit when: somebody loses a row so, or needs it otherwise.
- Approved: chief's decision C2017, 2027-01-01, not the user's words. To undo, the user says: "an append waits for that line's end".
- Noted: 2026-12-31, with 5.39.

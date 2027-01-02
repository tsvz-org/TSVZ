# TSVZ

**[tsvz.org](https://tsvz.org)**: the format, its specification and its implementations.

TSVZ is a small, dependency-free library and CLI that keeps an **ordered
key-value store in a delimiter-separated text file**. The first column of each
row is the key; the file behaves like an ordered dictionary that is persisted to
disk as you change it.

Python **3.6+**, one self-contained module (`TSVZ.py`): drop it
next to your code and `import TSVZ`, or install it.

```bash
pip install tsvz          # from PyPI
pip install -e .          # editable, from this directory
```

- With pip 9, the pip of EL7 and EL8 (`pip3 --version`), upgrading from 5.5 (5.05) or earlier and `pip3 uninstall TSVZ` of those releases stop with `configparser.DuplicateOptionError: ... option 'tsvz' in section 'console_scripts' already exists`, and nothing changes: the installed release keeps working. Run `pip3 install -U pip` once, then upgrade or uninstall.
- With `--user` the same happens, except that `pip3 install --user -U TSVZ` with no version does not stop: it installs the new release, which works, and leaves the old release's metadata behind. `pip3 list` then shows the old release after `pip3 uninstall TSVZ`, and the next uninstall stops with that error. To avoid this, run `pip3 install --user -U pip` once first. If it has already happened, run that, run `pip3 uninstall TSVZ` until it says TSVZ is not installed, and install again.
- On a Mac's usual disk, `pip` stops at an upgrade from, or an uninstall of, 5.27 and earlier with `No such file or directory: .../bin/tsvz`. Remove that file if it is still there and run the same command again, once: later releases have a wheel for macOS, which pip takes from 21.0 on and with which both go through. With `pipx`, uninstall and install again; `uv` needs none of this ([reported to pip](https://github.com/pypa/pip/issues/14550)). On a case-sensitive volume that wheel has no `TSVZ` command: use `tsvz` ([limitations](docs/limitations.md#on-a-mac-pip-stops-at-an-upgrade-from-or-an-uninstall-of-527-and-earlier)).
- With pip 10 or later, in a venv whose path has a space or is too long for the kernel's `#!` line, the `TSVZ` spelling does not start (the error varies: "bad interpreter", `import: command not found`), because pip gives a script file a plain `#!` line: use `tsvz`. With pip 9 no spelling starts in such a venv, as in 5.5. uv and system or `--user` installs are not affected.

## Two file dialects, one API

| Extension | Rules |
|---|---|
| `.tsv` `.csv` `.nsv` `.psv` (and any other) | The TSVZ **3.39** format, unchanged. A 3.39 host can read every file this version writes. |
| `.tsvz` `.csvz` `.nsvz` `.psvz` | The **[tsvz-spec-v1](tsvz-spec-v1.md)** append-only key-value log. |

The delimiter follows the extension: tab, comma, NUL, pipe. A trailing
compression suffix (`.gz`, `.bz2`, `.xz`, `.zst`) is allowed on both; `.zst`
needs Python 3.14. A `.csv`, `.nsv` or `.psv` name with something else behind it
(`x.csv.1`, `results.csv.20261226`) is read with tabs: `-d comma` (`-d null`,
`-d pipe`) gives the other. For important or sensitive data, keep the part you write to
uncompressed and compress parts once they no longer change: a damaged
compressed member can lose every record in it (spec §16.4.2). Compress a part under
another name and rename it (`gzip -c s.tsvz.1 > new && mv new s.tsvz.1.gz && rm s.tsvz.1`):
a read that comes in the middle of `gzip s.tsvz.1` takes the half-written file for the later one.

`TSVZed`, `TSVZedLite`, `readTabularFile`, `appendTabularFile`,
`appendLinesTabularFile`, `clearTabularFile`, `scrubTabularFile` (and the
`*TSV` aliases) work on both dialects. `t.dialect` tells you which one a store
uses. A `TSVZed`, `TSVZedLite` or `TSVZClient` opened by a relative path stays
with its file after a later `os.chdir()`. Open it by an absolute path if the program
changes directory right after it changes the store (a `TSVZed` writes on a thread of
its own), or if other threads do.

## Quick start

```python
import TSVZ

t = TSVZ.TSVZed('people.tsvz', header='id\tname\tscore')
t['alice'] = ['alice', 'Alice', '10']
t['bob'] = 'bob\tBob\t20'
t['alice'] = ['alice', 'Alice', '11']   # last write wins
del t['bob']                            # appends a tombstone
print(t['alice'])                       # ['alice', 'Alice', '11']
t.close()
```

To change a row, set it: `t['a'] = [...]`, or `row = t['a']`, `row[1] = 'x'`, `t['a'] = row`.
A `TSVZed` writes the list that it gave you each time you set it, and any other value only where it
differs from the row in memory, so a copy made after the change (`t['a'] = list(row)`) is not
written. In a `.tsv`-family store `mapToFile()` also writes the rows changed in place.

```bash
tsvz set people.tsvz carol Carol 5        # add or update a row (append is the same)
tsvz get people.tsvz carol                # one row; exit 3 if carol is missing
tsvz read people.tsvz                     # every row: a table on a terminal, records in a pipe
tsvz delete people.tsvz carol             # tombstone
tsvz read people.tsvz | tsvz set copy.tsvz -   # copy every row
tsvz clear people.tsvz                    # empty it, keeping the header and markers
tsvz scrub people.tsvz                    # compact it (for .tsvz: archival maintenance)
tsvz verify people.tsvz                   # check #_checksum_*_# segments; exit 4 on a mismatch, 1 on damaged data
tsvz parts events.tsvz                    # list the parts of a multi-part store
tsvz has people.tsvz carol                # exit 0 if carol is live, 3 if not
tsvz pop people.tsvz carol                # print carol's row and delete it
tsvz serve people.tsvz &                  # keep the store loaded; tsvz commands then use it
tsvz stop people.tsvz
tsvz people.tsvz append carol Carol 5     # the 3.39 form still works
tsvz -V
```

## What TSVZ does with `.tsvz` files

- **Reads** everything a conformant writer can produce: markers
  (`#_defaults_#`, `#_strip_trailing_whites_#`, `#_fill_empty_with_default_#`,
  `#_return_defaults_when_missing_#`, ...), escapes (`<sep>`, `<LF>`, `<lt>`,
  `<#>`), tombstones, `#_checksum_<algo>_#` segments (crc32 and every
  fixed-length hashlib algorithm), compressed parts, and **multi-part stores**
  (`store.tsvz.<hex>`, part 0 first, `.rotated` parts skipped). A read starts
  at the last *snapshot part* (one that begins with `#_snapshot_#`, spec
  §19.10, and holds the store's whole state) and skips the history before it;
  `verify` and `parts` still read every part. A store whose parts change while
  they are read (another tool's in-place scrub) is read again, up to three
  times; a read still changing then is incomplete, as is one that leaves out an
  unreadable older part. Of a file that is not compressed, of any format, a read takes
  what was there as the file was opened: rows appended meanwhile are for the next one (5.35).
- **Writes** one file: the named file, or the highest-numbered part of a
  multi-part store. Rows are written as given (no padding); a lone key is a
  tombstone; a row of empty cells (`k\t\t`) is a live row. A value cell loses only what
  every read of the store takes off it: the spaces at its end (and tabs where the
  delimiter is not a tab: a `.tsvz` store keeps a tab, written `<sep>`), while
  `#_strip_trailing_whites_#` is true (its default). A `TSVZed` or `TSVZedLite` right-strips
  a new key, and a marker's cells, of all white space, as before.
- **Compaction is manual.** `scrubTabularFile` / `tsvz scrub f.tsvz` rewrites a
  single-part store in place (same inode). Rows that other programs append after
  its read stay, behind the rows it compacted; those programs wait while the file
  is written and, where rows keep coming, compared with what was read. If one
  rewrites the store meanwhile, or is within a line of a write with no lock (a copy over
  the store), it is read again (what a program with no lock writes in the very instant
  of the rewrite can be lost, a shell's `>>` on Linux only where another program has the file open (a `tsvz` that waits for the lock counts), where the program that rewrites handles SIGURG itself, or where the file is another user's or on a share, and over NFS what another host's `>>` writes at any time: let it use `tsvz append`, which takes the lock); after three reads nothing is written, with a warning
  (`clearTabularFile` does the same). The automatic rewrite options of
  3.39 (`rewrite_on_load`, `rewrite_on_exit`, `rewrite_interval`, `rewrite()`,
  `mapToFile()`, `hardMapToFile()`) are ignored for `.tsvz`, with a warning.
- **Missing keys:** `t[key]` returns the defaults row while
  `#_return_defaults_when_missing_#` is true (its default); `in`, `get`,
  `setdefault` and `pop` behave like a dict.
- **`#` keys** are stored (`<#>key`). Keys of the form `#_name_#` are marker
  writes: `t['#_defaults_#'] = [...]` sets the defaults, and so does
  `setDefaults([...])` once the object is constructed. `#_snapshot_#` is
  refused (spec §19.10.2).
- **Other writers:** a `TSVZed` notices another process's change by the active
  part's inode, size and times and by the list of parts, and reloads. Rows it
  has queued but not yet written stay in memory across that reload, and a live
  key is never missing while it runs. A `TSVZed` of any format looks every
  `append_check_delay` (10 ms by default). At that default, one that has had
  nothing to do for more than a minute (no row set or deleted, no `reload()`,
  no change seen; reading rows does not count) looks less often, down to ten
  times a second from ten minutes on, so another process's row can take up to
  0.1 s to show: a program that reads or changes that row right away calls
  `reload()` first. A read that fails (no file descriptor or memory free, an I/O
  error, a file it may no longer read) leaves memory as it is, says so once and
  is made again, soon at first, then up to a minute apart; a `reload()` the
  program calls raises, and so does opening a store, or reading one once
  (`readTabularFile()`). In a `.tsvz` store of several parts, a part before the
  last that cannot be read for an I/O or permission error is left out, with a
  warning, until the next change or `reload()`. A `.tsvz` store that always has a
  row waiting, because rows come faster than its disk syncs, gives its reads of
  other processes' changes about a tenth of its time. A `for key in t` raises
  `RuntimeError` where such a change, read in meanwhile, adds, deletes or moves a key: loop over `list(t)`. On NFS
  another host's change shows once the mount asks for the file's times again
  (within 3 to 60 s by its manual's defaults), or at a `reload()`.
- **An empty file** is an empty store with the header and the defaults a program
  gives, for a strict one too. A read or an open leaves it as it is, and the
  first append writes the header before its rows, in a `.tsvz` file the defaults
  too. So a file begun again after another program removed or emptied it begins
  with those the store was opened with.

## Command line

`tsvz` follows [tsvz-spec-v1 §20](tsvz-spec-v1.md#20-command-line-interface):
`tsvz [OPTION ...] OPERATION STORE [ARG ...]`, with options anywhere before a
lone `--`. The 3.39 form `tsvz STORE [OPERATION] [ARG ...]` works too; a store
named like an operation then needs a path prefix (`./read`).

- **One engine.** Every operation runs through the engine `tsvz serve` uses,
  in its own process when no server runs, so a command prints the same with or
  without a server.
- **stdout carries only rows.** It gets a table on a terminal and records
  otherwise; `--format table|records` overrides. Records use the store's
  delimiter and escaping, so `tsvz read A | tsvz set B -` copies a store of
  the same variant. (Where `#_strip_trailing_whites_#` is false in A, set it so in B
  first: rows whose keys differ in the blanks at their end become one otherwise.)
- **stderr carries every message.** `-q` prints errors only; `-v` adds detail.
- **Exit status:**
  - 0: done.
  - 1: failed or refused. Also a missing store for `read`, `get`, `scrub`, `verify` and `parts`,
    a store that `set`, `append` or `delete` could not create, a `.tsvz` part that could not
    be read (the rows of the other parts are still printed), a file that `verify` cannot read, a write
    that the disk could not sync before the command ended (a popped row is printed, with exit 0 and the
    error, but for one of a file of one column, which a `pop` rewrites; a server answers a write to a store whose `#_write_ack_#` is `memory`, the default, before it
    syncs, and `tsvz stop` and `tsvz serve` exit 1 where the sync of the stop, or of a `pop`, failed), and a `verify` that met damaged data:
    zero bytes in a line of a `.tsvz` store, or a compressed block that is cut short or fails its check.
  - 2: usage error.
  - 3: `get` found a missing key.
  - 4: `verify` found a checksum mismatch.
- **Arguments are literal.** `tsvz set s.tsvz k 'a<b'` stores `a<b`. A value may
  be a negative number (`-5`); after `--` every argument is positional, so give
  one that could be an option there: `tsvz set -- s.tsvz k -v`. `set KEY`
  alone deletes KEY, as in 3.39. `set KEY ''` stores an empty cell in a `.tsvz`
  store; in a `.tsv` file it deletes KEY, as in 3.39. A KEY that begins with `#` is refused
  for a `.tsv`-family file, where its line would be a comment (but for `#_defaults_#`, and for `delete`).
- **Files are read as UTF-8.** In a `.tsv`-family file in another encoding, keys that read alike are one to the command: `popitem` and
  `delete` take out all of them, with a warning. Use the library with `encoding=` there. (It takes encodings in which a tab and a line end are
  one byte each: convert a UTF-16 file first, `iconv -f UTF-16 -t UTF-8`.)
- **Bulk input.** `set STORE -` and `delete STORE -` read records or keys from
  stdin and append them in one write. An unterminated last line is ignored,
  with a warning. For a `.tsv`-family file the lines are read as the file's own
  are: one that begins with `#` is a comment, unless it begins with `#_defaults_#`.
- **TSVZ extensions:**
  - `--x-header H` and `--x-defaults KEY<d>D1<d>...` decode backslash escapes such as `\t`;
  - `--x-header H` makes line 1 of a `.tsv`-family file its header for every operation
    when line 1 is H: the same number of cells, each equal to H's once the whitespace
    around it is taken off (a trailing empty cell counts: `id\tv\t` is not `id\tv`; a UTF-8
    byte order mark before line 1, as Excel writes one, is skipped). It
    is then never a key, row or count, `scrub` and `clear` keep it, and
    `read --format table` shows it above the rows. When line 1 differs, the file has no
    header and line 1 is a row, with 3.39's "Header mismatch" warning (`--x-strict`: an
    error, exit 1, nothing written). A missing or empty file gets H first. Without
    `--x-header`, line 1 is a row, as in 3.39. (The library's own header check, a
    `header=` given to `readTabularFile`, `appendTabularFile`, `clearTabularFile`,
    `scrubTabularFile` or `TSVZed`, is 3.39's, looser one: each cell of H within the
    cell of line 1 under it, so `idaho\tvalue` passes for `id\tv`. Give a header as a list only with cells that
    do not hold the delimiter: it is written `<sep>` there, which that check takes for a mismatch.) A scrub never changes
    line 1; a `TSVZed` that makes a damaged, removed or emptied header-less file again, or a
    delete in a file of one column (`tsvz delete` too), can put a row equal to H there
    ([limitations](docs/limitations.md#a-rewrite-without---x-header-can-put-a-row-equal-to-h-on-line-1)).
  - `--x-strict` / `--x-force` turn 3.39's column and header checks on or off.

## Serving a store

`tsvz serve STORE` keeps a store loaded in one process and answers requests on a
local socket ([tsvz-spec-v1 §21](tsvz-spec-v1.md#21-write-handler-protocol)).
`tsvz` commands and `TSVZ.TSVZClient` find it through the pointer file
`STORE.serve` and use it instead of re-reading the store. Their output and exit
status stay the same.

- **One appender.** The server batches the sets and deletes it receives into single appends.
  Other writers may still append to the files; the server reads what they add
  before it answers. It then compares all it has read of the last part, about 45 ms
  for 100 MB, so let programs that write often go through the server.
- **Acknowledgement.** A write is acknowledged once it is queued (`#_write_ack_#`
  `memory`, the default), or after `fsync` (`#_write_ack_#` `disk`, or
  `TSVZClient(..., sync=True)`; where the file system cannot sync, once written).
  Reads always see acknowledged writes.
- **Access.** Only the user who started the server can connect (socket mode 0600).
  `--x-group G` or `--x-mode 0660` opens it on purpose. The server listens on a
  Unix-domain socket only; reaching it from other hosts is left to a separate
  adapter (for example TCP with TLS) that would relay to the socket. The socket is
  in a folder `tsvz-*` of its own in the temporary directory (`$TMPDIR`, else `/tmp`; `/tmp`
  too where that path is longer than a socket's can be).
- **Trust.** Clients use `STORE.serve` only while a server holds it (not one that a killed server
  left, nor a copy of it), and only when it is a regular file owned by
  them or by the store's owner, not writable by anyone else, with no second name (a hard link), naming a socket that
  belongs to that owner. Otherwise they warn and use the
  files. `serve` never writes through a symbolic link or into a file it did not
  create.
- **Lifetime.** It runs in the foreground until `tsvz stop STORE`, SIGINT or
  SIGTERM, `--x-idle-timeout S` seconds without connections, or (5.29) the first
  request after its `STORE.serve` is removed or replaced, or a folder on the path it was
  given is renamed (a relative path moves with its folder, and that server goes on). It then finishes
  the requests it has taken, writes and `fsync`s everything and removes
  `STORE.serve` (in a renamed folder it stays). A `scrub` or `clear` under way is waited for, since a cut one
  can leave the store half rewritten: give it time before a SIGKILL (systemd's
  `TimeoutStopSec` is 90 s unless set). Once the server says that it waits,
  a Ctrl-C ends the wait for the requests; a write that another process's lock or
  the file system holds up still takes a SIGKILL. `tsvz stop` waits for the
  requests under way; where the server could not sync the store, did not stop
  cleanly (killed, or a Ctrl-C ended its wait), left `STORE.serve` in a renamed
  folder, or is still there 30 s after it answered, it says so and exits 1. `serve` itself exits
  1 where the sync it makes as it stops, or one of a `pop` that it answered, failed (5.32). While a server
  is suspended (Ctrl-Z, `kill -STOP`) commands wait until it goes on; `--x-direct` uses the files.
  `--x-defaults D` is what a `.tsvz` store that the server makes begins with: set those of any other with
  `tsvz set STORE '#_defaults_#' D1 D2`.
- **While it stops, or when it is killed.** A command that only reads uses the
  files. A `set`, `append` or `delete` that got no answer waits up to 30 s for
  the server to be gone and is then made: a command's on the files, a
  `TSVZClient`'s (its reads too) through a new server or on the files (one whose
  `timeout` ran out is sent again once, at once). A `pop`, `popitem`,
  `setdefault`, `clear` or `scrub` (in a `.tsvz` store, also a `delete` of a key
  that ends in whitespace), or a `set -` or `append -` with a marker line in it
  (a `TSVZClient.update()` with one too), is not made again, nor is any other
  request whose server is still there after 30 s: the command exits 1, a
  `TSVZClient` raises `ConnectionError`, and it may or may not have been applied.
- **`pop` and `popitem`.** The answer is the only copy of the row. When it cannot
  be handed over (the server finds its client gone as it answers, the command
  cannot print it) the row is put back into the store, at the end; where it cannot
  be (its key was set since, the server is stopping, the store takes no write) it
  is printed on standard error. When the server or the client is
  killed at the wrong moment, the row is lost
  ([known](docs/limitations.md#a-pop-or-popitem-through-a-handler-can-lose-its-row-when-a-process-is-killed-at-the-wrong-moment)):
  where one program takes the rows, to be sure of a row `get` it, use it, then
  `delete` it.
  Workers that take rows with `tsvz` or a `TSVZClient` from 5.22 on, or with tsvz-rs
  from 0.2.7 on, are never given the same row, through a server, on the files, or
  both at once; nor do two `setdefault`s both set a key. Not covered: a `TSVZed`'s
  or `TSVZedLite`'s own `pop`, `popitem` and `setdefault`, a file system that
  does not pass locks on to other hosts, and an SMB mount of a Linux client, where a
  row can still be given twice and an append be lost.
- **Job lists.** Scripts add jobs to a list that workers take from with `tsvz append`
  (`... | tsvz append jobs.tsv -`): it takes the lock, and none is lost, beside a program
  that writes to the list with `>>` in blocks too (up to 5.38 some were). A shell's
  `>>` can lose one as a `pop` cuts the list. With `>>`, end each job with its line end,
  a list's last one too (`echo "$job" >> jobs.tsv`): a last line that has no end yet can
  be taken for a job as soon as its program pauses, or be joined to the next job that is
  added. `find`, `grep -rl` and `awk` write in blocks that end within a line, so beside
  `find ... >> jobs.tsv` workers are given pieces of jobs, now and then with a job of a
  `tsvz append` joined to one (which is given by itself too); `find ... | tsvz append jobs.tsv -`
  gives none (the jobs are there once `find` has ended). Never write such a list with `>`: a
  program that writes so goes on where it was, and each `pop` meanwhile can break
  a job (write it under another name and `mv` it there). Take jobs with `tsvz popitem`
  or a `TSVZClient`, not with a `TSVZed`'s `popitem`: that takes from memory without a
  look at the file, so two programs can get one job, the more often the shorter the jobs.
  Each `pop` of a list of one column reads the whole list and writes it again, through a
  server too (over NFS 8 workers on one list of 10 MB got less than one job a second in
  all), so where many workers take from a long list, use several short lists, or give it a
  second column and run a `tsvz serve`, which then takes each job from memory.
- **Bypassing it.** `--x-direct` makes a `tsvz` command use the files. Command
  lines with `--x-header`, `--x-defaults` or `--x-strict`, or another delimiter
  than the server's, use the files too. A server started with `--x-header H`
  answers every request by the `--x-header` rule above, and one started with
  `--x-strict` too answers as a direct `--x-strict` command does: a line 1 that is
  not H fails the request (status 1, nothing written), and reads and scrubs drop
  the rows of another width. It does not start when line 1 is not H then. The
  table of a routed `read --format table` shows no H line: its first row is set
  as the table's header, as with no `--x-header`.
- **SMB mounts.** On an SMB mount of a Linux client before 7.0, commands cannot
  reach a server: they warn and use the files, and only a signal stops it. A read
  of the files during another process's append can fail with `Permission denied` or
  come out incomplete: run it again
  ([known](docs/limitations.md#on-an-smb-mount-of-an-older-linux-client-commands-do-not-reach-tsvz-serve-and-a-read-can-fail-beside-an-append)).

```python
import TSVZ

with TSVZ.TSVZClient('people.tsvz') as people:  # served, or in this process when no server runs
    people['dave'] = ['dave', 'Dave', '41']
    print(people['dave'], len(people), 'alice' in people)
    print(people.pop('dave'))
```

`TSVZClient` has `TSVZed`'s semantics for reading and setting keys, `del`, `in`,
`len`, iteration, `pop`, `popitem`, `setdefault`, `update`, `clear` and
`setDefaults`, but for a key that ends in a line break (in a `.tsv` or `.tsvz` file, also a tab): its set
always right-strips it, and in a `.tsv`-family file its lookups and `pop` do too, also where
the file holds the key with it ([known](docs/limitations.md#a-tsvzclients-set-writes-the-key-without-its-line-break-even-where-the-file-holds-the-key-with-it)).
In a `.tsvz` store its sets and lookups keep other white space at a key's end (a no-break space), as the `tsvz` command does, where a
`TSVZed` takes it off a new key (5.32).
Its `clear` of a `.tsv`-family file is `tsvz clear`'s: it leaves the header its server was given, if any, and no defaults.
Its writes return once they are written (raising `OSError` if they
cannot be), one client may be shared between threads, and without a server it
warns once and works on the files in-process, finishing its writes when the
program exits. It goes on so when a server starts later: open a new client to use
that. A client used in a child that `fork()` made connects anew (or opens its
own engine) at its first request there (5.18). A server of a `.tsv`-family file names its delimiter in
`STORE.serve`, and `TSVZClient` splits string values on it.

## Fault tolerance

TSVZ keeps your data and keeps going when a file is not what it expects, and
says so on stderr (or through `teeLogger`) with one summarised line per problem:

```
TSVZ warning: data.tsvz: invalid UTF-8 replaced with U+FFFD (3 occurrences, first at line 17)
```

Examples: bytes after the last newline of a `.tsvz` file (ignored on read; truncated before the
next append, and quoted; a `.tsv`-family file reads them as its last line), invalid UTF-8, a byte order mark, a newer
`#_version_#`, a marker with a bad value, a checksum mismatch, a damaged
compressed member or a zero-filled line (a member cut short by a crash keeps
the whole lines it decoded; a corrupt member or a zero-filled line is
recovered, skipped or stops the read, as the store's `#_on_corruption_#` says,
`recover` by default, spec §4.9, §4.10, §16.6; a scrub that rewrites such a
part, or replaces invalid UTF-8 or a wrong checksum, keeps the original as
`<part>.damaged-<time>`, which its owner alone can read), a part before the last that
an I/O or permission error keeps from being read, and a delimiter or encoding
argument that conflicts with the extension. A store that cannot be read (no
permission, an I/O error, no file descriptor free) is not one of them: opening or
reading it with `TSVZed`, `TSVZedLite` or `readTabularFile()` raises the `OSError`, or
`ImportError` for a codec this Python lacks. Every read of a `TSVZClient`, `in`, `get()` and
`len()` too, raises `OSError` there (5.23), and so it does where only a part before the last
cannot be read, or where the store's `#_on_corruption_#` is `stop` and damage ended the read. A
missing store raises nothing: it holds no key.

Writing is stricter than reading: a key, value, header or marker that cannot be
encoded as UTF-8, such as the lone surrogate `os.fsdecode` gives for a
non-UTF-8 file name, raises a `ValueError` (`TSVZEncodeError`) that names it
and writes nothing, instead of storing `?`. Pass `errors='replace'` (or any codec
error handler) to the writing functions or to `TSVZed`, `TSVZedLite` and `TSVZClient`
to get the old `?`. `TSVZed` and `TSVZedLite` refuse such a row when it is set. A
rewrite that meets such text leaves the file as it is: `mapToFile()` and
`hardMapToFile()` raise the error, and the rewrites `TSVZed` makes itself report it
once. With a non-UTF-8 `encoding=`, U+FFFD (what the reader puts for a byte it could
not decode) is text that encoding may lack, and it is refused like any other: such a
store is not rewritten (`rewrite_on_load` leaves the file as it is, without failing),
appends of rows that can be written still work, and the delete or update of a key that
holds U+FFFD raises. Such a key stays until the file is edited, the
store cleared, or the store opened with the encoding it was written in; `errors='replace'`
would write `?` for U+FFFD, losing the bytes the file holds there. The `tsvz` command
exits 1 with the message.

A set, `del`, `pop`, `popitem` or `move_to_end` of a `TSVZed` is one step: a Ctrl-C leaves
it made or not made, and a signal handler that uses the store finds memory and what is
to be written agreeing, in the same order (5.20; on a `.tsvz` file `move_to_end` reorders
memory only). Where two threads, or a thread and a signal handler, change one row's list and
each sets it after its change, both changes are kept (5.27).
But a `move_to_end(key, last=False)` under a timer whose handler writes
faster than the move can raise `RecursionError`
([known](docs/limitations.md#a-move-to-the-beginning-under-a-handler-that-keeps-setting-rows-can-raise-recursionerror)).
The one step rests on the interpreter's global lock: a Python running without its global lock
is not supported, and opening a store in one warns once
([known](docs/limitations.md#a-python-running-without-its-global-lock-is-not-supported)).

A `TSVZed` writes a `.tsv`, `.csv`, `.nsv` or `.psv` file (compressed or not) from
its background thread only: `rewrite()`, `mapToFile()`, `hardMapToFile()`,
`commitAppendToFile()`, `clear()`, `clear_file()`, `reload()`, `close()` and the
constructor's load hand it the job and wait, so a Ctrl-C stops the wait: a write the
thread has begun is finished, one it has not begun is not made (its rows stay queued
for the next commit), and a load stops, leaving memory as it was (the call still
raises `KeyboardInterrupt`). At exit a write in progress is
finished: a Ctrl-C (or a `sys.exit()` from a signal handler, 5.29) then says so and keeps
waiting, and a second one abandons it. Once the end of the program is done with a store, a daemon thread's
`rewrite()`, `mapToFile()` or `hardMapToFile()` of it is not begun, since nothing would wait for its end (5.32);
`clear()`, and a rewrite that a commit needs, are made as before. The
thread's own read of another process's change is not stopped, and the end of the program can
wait for it on a big store
([known](docs/limitations.md#a-ctrl-c-while-the-writer-thread-reads-another-processs-change-waits-for-that-read)). A
closed store is freed. (`get_file_obj()` and `release_file_obj()`, kept from 3.39,
hand the locked file to the calling thread; while it holds it, that thread must not wait
on another store of the same file, whose thread waits for this lock. Mode `'w'` takes bytes, `'a'` text. A Ctrl-C caught as
`release_file_obj()` begins can leave the lock held, and the store's next commit then
waits for ever
([known](docs/limitations.md#a-ctrl-c-caught-as-release_file_obj-begins-can-leave-writelock-held-and-the-stores-next-commit-then-waits-for-ever)).
One caught while it closes a compressed file's writer can lose the rows written through that
hold ([known](docs/limitations.md#a-ctrl-c-caught-while-release_file_obj-closes-a-compressed-holds-codec-writer-loses-what-was-written-through-it)).)
A store with no background thread (after `close()`, or in a child that `fork()` made)
writes in the thread that asks, one call at a time, so a Ctrl-C in its `rewrite()`,
`mapToFile()` or `hardMapToFile()` can cut the write where it is; the next rewrite makes the
file again from memory. Until then it says every row it held (5.31; up to 5.30 a compressed
`.tsv`-family file could be unreadable)
([known](docs/limitations.md#a-write-after-close-or-in-a-forked-child-can-be-cut-by-a-ctrl-c)).
A Ctrl-C in a store's `clear()` there can leave memory empty and the file full until a
`reload()`
([known](docs/limitations.md#a-ctrl-c-in-a-stores-clear-after-close-or-in-a-forked-child-can-leave-memory-empty-and-the-file-full)).
What is set or deleted after `close()` is written by `commitAppendToFile()` (for a
`.tsv`-family file also by `mapToFile()`, `hardMapToFile()`, `rewrite(force=True)`, or a
plain `rewrite()` when one is due), not by a second `close()` or the program's exit, which
say so once (5.20;
[known](docs/limitations.md#what-is-set-or-deleted-after-close-is-not-written-by-a-second-close-or-the-exit)).
A call that a signal handler makes to that store inside such a write is made as soon as
the write ends, unless a Ctrl-C ended it (which
drops it, and a commit's rows stay queued for the next commit), and returns at once
(5.17; it waited for ever before). What the handler does to the store after such a call
happens before it: a set after its own `clear()` is lost when the clear is made, and a
read after its `reload()` sees the old row. A row that it sets, deletes or moves itself
inside such a write can leave memory and the file apart until the next `reload()` (or, inside
`mapToFile()` or `hardMapToFile()`, be lost)
([known](docs/limitations.md#a-signal-handlers-set-inside-a-forked-childs-or-a-closed-stores-own-write-can-leave-memory-apart-from-the-file)).
A handler that ends the process by `os._exit()` after such a call loses the call: end by
`sys.exit()`, which makes it first
([known](docs/limitations.md#a-call-a-signal-handler-puts-off-inside-a-stores-own-write-is-lost-when-the-handler-ends-the-process-by-os_exit)),
but on Python 3.6 to 3.9 (measured on 3.6 and 3.9) a signal that lands at the end of a `try` or `with` block can leave the file
locked, or `writeLock` held, and the call waits for ever (2 of 8,000 real signals of a handler that sets a row, commits and
ends by `sys.exit()`, in a commit loop on 3.6; [known](docs/limitations.md#on-python-36-to-39-a-signal-handler-that-ends-the-process-inside-a-stores-own-write-can-still-hang-in-a-few-of-8000-signals)).

A child that `fork()` made (`os.fork()`, or `multiprocessing`'s fork children, which its
`fork` start method makes; Python 3.14's default on Linux, `forkserver`, makes children
that inherit no store) drops the rows its parent had queued, which the parent writes,
and writes the rows it sets itself at its `commitAppendToFile()`, its `close()` and its
normal exit. Parent and children can look rows up in one `TSVZedLite` at the same time, and so can threads (5.32; threads not on Windows, nor with a file object of the program's own).
The child's `TSVZed` follows the file whatever `monitor_external_changes` says, since
the parent writes the file too (5.16), and takes none of its parent's duties to the file
or settings that assume one writer (5.17): the parent's failed writes are the parent's to
try again, and `rewrite_on_exit` and `rewrite_interval` read `False` and `0` in the
child, so its close and exit only append. To have a child compact the file, call
`rewrite(force=True)` in the child before it closes the store. After a failed
rewrite of the parent's the child's close only appends too, where 5.16's made the file again: the file says every
row that it held (5.31), but in rare cases, which that call in the child mends
([known](docs/limitations.md#after-a-parents-failed-rewrite-a-forked-child-no-longer-mends-the-file)).
One that ends by `os._exit`, as `multiprocessing`'s children do, writes only what it
commits or closes. A parent that ends by `os._exit` (a daemon's fork) does not write what
it had queued, so commit before forking a child that outlives its parent.
A child forked while its parent holds `get_file_obj()`, or whose ancestor held it at an
earlier fork (5.17), writes nothing at its close or exit, since the parent may be waiting
for it, and says so, even once both have let go of the file. Its `commitAppendToFile()`
and `rewrite(force=True)` write once the parent lets go, so a child that calls one while its
parent holds the file and waits for it waits for ever. Its
`move_to_end()`, and its `checkExternalChanges()` then `rewrite()`, follow a change to the
file first (one since the child's store last read or wrote it; from 5.16 with
`monitor_external_changes` off too), and wait for ever there as well where the parent's
hold keeps that read or its commit out: a hold in a mode without `a` (`'r+b'`, `'wb'`),
any hold where the file lock is a whole-file `flock` (POSIX systems other than Linux), or
rows the child queued itself, which the follow commits. On Linux, a child with nothing
queued reads beside the default `'ab'` hold, and the call returns. Let go of the file
before forking, and the child's close and exit write. A child that a signal handler forks
inside a `mapToFile()`, `hardMapToFile()` or `rewrite()` finishes that call with its own
memory, as if it had made the call after the fork.

A file another process removed is made
again from memory by the store's next write, an append included; while that rewrite
fails or is refused, the rows are appended to a new file there, and memory keeps all of
them for the rewrite that gets through.

A compressed file is read member by member, and a
member's rows are used only once it passes its codec's check (the gzip CRC-32 and length,
the bzip2 CRCs, the xz check, the zstd content checksum TSVZ writes). A member
that is damaged, or cut short as a writer killed mid-append leaves it, is left out
whole and the members after it are read (5.31; up to 5.30 damage in the first member, or other than a cut one,
stopped the read there; what a killed rewrite by one of those left can [bring old rows back](docs/limitations.md#a-compressed-rewrite-by-530-or-older-that-was-killed-can-bring-old-rows-back)).
Where the header was in the damaged member, the one that the program gives stands for it, and the next rewrite or scrub that is given it writes it again.
One that is given none leaves line 1 empty, and strict programs that give the header then stop with "Header mismatch"; `scrubTabularFile(file, header=...,
verifyHeader=False)` puts it back, and so does copying the `.damaged-<time>` copy over the file and scrubbing that with the header (rows written since are
not in it). A compressed file another writer left damaged is made again too: what the read did not get
goes, and a copy of the file as it was is kept first, `<file>.damaged-<time>`, which its owner
alone can read (5.31; a scrub keeps one too). While that
rewrite fails or is refused (a row changed in place to text the encoding cannot hold), the rows are appended after the
damage, where 5.31 reads them, and memory keeps them for the
next rewrite that gets through. `close()` tries the rewrite once more, whatever
`rewrite_on_exit` says. (5.30 and older read nothing behind damage in the first member, so not what a program that does not read the
store first, such as `tsvz set`, appended there.) Where only the copy cannot be made (a folder that takes no new file), the rewrite is refused until a row has been appended;
the next one then writes the file without the copy, with a warning: what could not be read is then gone.

It knows the size and SHA-256 of the bytes it last read or wrote. When another process
has changed the file, and it is the same file (device and inode) and still begins with
those bytes, nothing this store set is still waiting to be written, and
`setDefaults()` has not changed its defaults in memory alone since, only what follows is read and
applied to memory, as a read of the file applies it: memory keeps an order set by
`move_to_end`. Any other change reloads the file, changing memory
in place, so a live key is never missing meanwhile. Either way memory keeps its `#` keys,
which a `.tsv`-family file does not hold (5.20); `reload()` drops them.

`mapToFile()` and `hardMapToFile()` write memory to the file, and first take in the rows
another process has appended; a key the program has changed, a row changed in place
included, keeps the program's row, and the warning `Overwriting external changes` says how
many such keys there were. They write over any other change of the file (replaced,
compacted, emptied, cut short, damaged, another header, a last line with no line break), and
with `monitor_external_changes=False` over appended rows too, with that warning. With
monitoring on, `rewrite(force=True)` instead follows any change as the background read
does before it writes, so a row changed in place and not set (`t['a'][1] = 'X'`)
[can be lost there](docs/limitations.md#a-row-changed-in-place-and-not-set-can-be-lost-when-the-store-follows-another-processs-change).

A rewrite (a store's, a scrub, a delete in a file of one column, a clear) writes the new text
behind the old one and syncs it, then writes it over the old one, and then cuts the file. Every
reader takes a key's last line, so a kill or a power cut at any point loses no row, in a `.tsv` and
in a `.tsvz` file, and leaves nothing to mend: the file is only longer until its next rewrite,
and its rows can stand in another order (5.31; up to 5.30 rows could be lost, or two mixed). In a compressed `.tsv`-family file a reader of 5.30 or
older stops at such a place: read it with 5.31. A power cut can leave a row too many, an older value, or a row longer than 4 KB cut short
([known](docs/limitations.md#a-power-cut-in-the-moment-of-a-rewrite-can-leave-a-row-too-many-or-an-older-value)), and a cut append to a `.tsv` file half a last line, read as
a shorter row or as a delete ([known](docs/limitations.md#a-line-torn-as-it-is-appended-to-a-tsv-file-is-read-as-a-shorter-row-or-deletes-its-key)); a `.tsvz` store drops it.
A script that reads the file itself (`awk`, `cut`) meets rows twice while a rewrite runs, and after one that was cut, empty lines, and lines
that begin with `#` (`#_rewriting_#`, or the rest of an old line), and on a share a line of zero bytes (5.35): pass over all of them; `tsvz read` gives each row once. A rewrite that fails (an I/O error, no room) puts back what the file held, and
leaves what other programs have appended meanwhile (5.35); a file that is not compressed and had no last line end keeps the one that it got. Where only the last sync fails, the new text stays, and it is
an error all the same. So it is where the cut fails: what was not cut off then stands behind the new text until the next rewrite. It changes no row, but one that was taken out of a file of one column can be there still, and after a `clear` the rows of before can be.
A rewrite needs room for the new text a second time. Without that room it writes over the old text at once, in one write; a kill or a power cut can then still lose rows,
or leave a line made of the pieces of two. Where the new text is longer and the disk has not even the blocks that it adds, it fails instead, and the file stays as it was (5.35).
Where writing over the old text needs room too (on Linux on btrfs, ZFS, bcachefs and a network mount, and on a Mac), it fails instead, and writes nothing over it.
There it tries the room first (5.35), for the new text once more (on btrfs and ZFS twice, as for a `delete` or a `pop` in a file of one column on a network mount, which fails without it), in a file beside
the store (`.tsvz-room-<number>`) that is gone again before the store is written to: a quota shows in a write alone. On a nearly full share whose server writes each block anew a `scrub` or another rewrite can
still fail half way, and on a mount with `sync` so can a `pop` or a `delete` from a job list, some of which did with room for 4 times the list: make room, or run `tsvz` on the server itself
([known](docs/limitations.md#on-a-nearly-full-share-whose-server-writes-each-block-anew-a-rewrite-can-fail-half-way)). A program that is killed as it tries can leave that file, with rows in it: the next
rewrite of that file that tries the room removes it, a `clear` does not (after another file is moved into its place, remove it by hand)
([known](docs/limitations.md#on-btrfs-zfs-network-mounts-and-a-mac-nothing-is-rewritten-without-room-for-the-text-twice)).

A store's rewrite that fails and leaves the file as it was is tried again, and until then the store follows the file as before (5.34).
One whose old text could not be put back, one whose last sync alone failed, any that fails with `monitor_external_changes=False` or that was to write memory over
what another program wrote (`rewrite(reloadInternalFromFile=False)`), a `mapToFile()` or `hardMapToFile()` that fails (memory can hold a row
changed in place), a `clear()` of a `.tsv`-family store that fails, or a rewrite that cannot make again a file that was removed,
leaves memory to count as the good copy, whatever the file holds, as it does when
the store appends after damage another writer left that it cannot make the file again
over yet (that rewrite failed, or waits out a failed one's back-off). Until a rewrite gets through, the file is not
reloaded over memory; the background writer still appends the rows set meanwhile, and
the next rewrite (the background writer's, `rewrite()`, `close()`) makes the file
again from memory. A change another process
made meanwhile is merged into memory first, as above, when the file is still the one
the damage was left in (for a file that was removed, any file made there since) and
still begins with exactly the bytes it left; after a damage that left the file empty
(or removed it), what follows must also begin with this store's header.
Otherwise that change is overwritten, with the warning `Overwriting external changes`.
What cannot be told from an append is merged as one: another process's rewrite of the
same file in place that begins with exactly the bytes the damage left, and, for a store
with no header (or `verifyHeader=False`), anything written to a file the damage left
empty; the keys it sets or deletes then take its values, and the keys it left out keep
memory's. An explicit `reload()` while the file is damaged replaces memory with the
damaged file, as asked, and warns.

On a file system that has no locks at all (by its manual a Lustre mount without `flock`; no real one was tested), rows are
appended without one, with one warning a program (5.31; up to 5.30 that raised), and a scrub or a rewrite
fails. Mount it with `flock`, or let one program at a time write to a file there.

## Backups

Name a copy of a store `STORE.bak`, or put it in another folder: `cp -p jobs.tsvz jobs.tsvz.bak`. A `.tsvz` name with a hexadecimal number behind it
(`jobs.tsvz.1`, `jobs.tsvz.20261224`, `jobs.tsvz.2.gz`) is a part of the store ([spec §17](tsvz-spec-v1.md#17-multi-part-files)): it is read
with the store, and the one with the highest number takes every later row. A write says so once a program where that is a number that a person or
a script gives: a count, a date, `date +%s` (5.31).

Where a copy has taken rows so, do not remove it: it holds every row since. Stop the programs that write to the store, `gunzip` the copy where it is
compressed, and put it in the place of the older file: `mv jobs.tsvz.1 jobs.tsvz`. (With several, join them in the order of their numbers first:
`cat jobs.tsvz jobs.tsvz.1 jobs.tsvz.2 > jobs.new`, `mv jobs.new jobs.tsvz`, and remove the numbered ones.)

## Upgrading to 5.40 from 5.39

**Worse than in 5.39:** on NFS each command and each open of a `.tsvz` store now reads the file over the network, also where nobody has changed it since the last one (a `.tsv` file was read so before); a `pop`, `popitem`, `setdefault` or `scrub` and a `TSVZed`'s `rewrite()` read it once more under the lock, as in 5.39 (8 workers that take from one list of 10 MB with `tsvz popitem`: as fast as 5.39 over NFSv3, some fifth slower over NFSv4.1). Programs that read a large store often go through a server (`tsvz serve`) or keep a `TSVZClient` or a `TSVZed` open, which read it again only once it has changed.

Each request to a `tsvz serve` or a `TSVZClient` on NFS asks the file server, which takes 1 to 3 ms in place of under 1. One that finds rows of another host reads the store's last part again whole. 5.39 did that too, but looked only once in some 3 s, and gave old values until then. `get`s a second through one `TSVZClient` while another host adds rows (Rocky 8, NFSv4.1, a fast network):

| Store | a row a second: 5.39 | 5.40 | 20 rows a second: 5.39 | 5.40 |
|---|---|---|---|---|
| 1 MB | 3,000 | 840 | 5,100 | 370 |
| 10 MB | 3,800 | 590 | 1,700 | 32 |
| 100 MB | 3,400 | 440 | 5 | 7 |

The file server then sends the store once for each row that comes (10 MB at 20 rows a second: 200 MB a second; 5.39: 11). So where many hosts write to a store all the time, keep it small (`scrub` it), or ask once for all: `client.items()`, not `client[key]` in a loop or `dict(client)`. A client that sets and gets in turn slows down too: 246 such turns a second became 32 with a store of 1 MB (20 rows a second from another host), 143 became 56 with 10 MB (one row a second).

**Upgrade if programs on several hosts use a store on NFS.** The file formats are unchanged. Restart a running `tsvz serve`.

**What a script would notice:**
- **On NFS `tsvz` and the library read a store from the server each time,** not from what the client keeps of the file, which can lack rows that another host added. On a host where a program kept a `.tsvz` store open for writing (`exec 9>> store`, a `TSVZedLite`) a `popitem` of 5.39 gave one of 121 jobs that another host added in a minute and said for the rest that there was none (exit 3); now it gives them all (CentOS 7 and Rocky 8, NFSv3 and v4.1). `pop` and `get` said so that a key was missing, and a `scrub` of a compressed store left out such rows (the whole file was kept as `<file>.damaged-<time>`); now they stay. A `TSVZedLite`, which is made for one writer, asks the server as it is opened and at a `reload()`; a file from `get_file_obj()` is read as the client has it.
- **A `tsvz serve` and a `TSVZClient` on NFS ask at each request whether the store has changed;** up to 5.39 they could go by an answer that was 3 to 60 s old (a `TSVZed` still does, and a part that another host has just begun can show as late).
- **Where a file's times are in whole seconds** (ext3, ext4 with inodes of 128 bytes, on a local disk or a file server's) a `pop`, `popitem`, `setdefault` or `scrub` and a `TSVZed`'s `rewrite()` now read the store once more under the lock, each time, some 0.5 to 1 ms for each MB on a disk. Without that a job that another program added within the same second could be lost, or one that it had taken be given again (on a share of an ext3 server 5.39 gave 1 to 2 jobs in 100 to both hosts through a `tsvz serve` and a `TSVZClient`).
- **Still let no program add rows with `>>` to a store on NFS that other hosts write to:** what its shell writes can go over theirs, as before. `prog | tsvz append store -` does not.

## Upgrading to 5.39 from 5.38

**Upgrade if programs on several hosts write to a store on NFS, if an NFS share with stores on it can run full, or if a program appends to a store with `prog >> store &` while you `scrub` it or add rows to it with `tsvz`.** Each host that writes needs 5.39 (tsvz-rs: 0.2.18), and a running `tsvz serve` needs a restart. The file formats are unchanged.

Most programs write in blocks where their output is no terminal, and a block ends within a line. A scrub of 5.38 that met such a front of a line dropped it (`.tsvz`) or gave it an end (`.tsv`), and its rest became a line that nobody wrote: beside 1,000 bytes every 40 ms nearly each scrub lost a row so, now none (on a very busy machine a block that comes in the very moment of the cut [can still be lost](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up), as before). An `append`, `set`, `setdefault`, `delete`, `pop` or `popitem`, a `clear` of a `.tsv` file and a `TSVZed`'s `rewrite()` of one [still cut or end such a line](docs/limitations.md#an-append-or-a-tsvzeds-rewrite-beside-a-program-that-writes-in-blocks-breaks-its-line). `prog | tsvz append store -` breaks none.

**What a script would notice:**
- **On NFS programs on several hosts can write to one store with `tsvz`, the file server among them:** under its lock `tsvz` now reads a file from the server, not from what the client keeps of it (a `TSVZed`'s `mapToFile()` and `hardMapToFile()` write its memory over the file there as before). In 5.38 two `popitem`s on two hosts were given the same row (1 of 55,727 in two-column files). Now none was lost, given twice or set twice by two `setdefault`s (CentOS 7 and Rocky 8, NFSv3 and v4.1). A `scrub` on a host where a program keeps a `.tsvz` store open for writing deleted rows that other hosts had added, with exit status 0 and no copy (5.36 and 5.38). Now they stay; from a compressed store they could still go until 5.40, with a copy kept. Mount the share as NFSv3 (`vers=3`): on NFSv4.1 programs that write to one store or take from one list [can hang](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up), in every version. A `pop` or `popitem` from a store of 100 MB holds the lock some 0.2 s there (5.38: 0.01).
- **On NFS let no program keep a store open for writing (`prog >> store &`, a `TSVZedLite`) while other hosts write to it,** as in every version before. What it adds with `>>` can go over most of the rows that they add with `tsvz append`. And on its host, even if it writes nothing, `tsvz` does not see their rows in a `.tsvz` store: `popitem` says that it is empty, `pop` and `get` that the key is missing (exit status 3), until that program ends, on CentOS 7 also after that (ended in 5.40). Those rows are still in the file. Use `prog | tsvz append store -`, which writes once `prog` has ended, or for one that runs on `prog | while IFS= read -r row; do tsvz append store - <<< "$row"; done`. A row that a shell's `>>` appends there can be lost too.
- **On an NFS share with no room left, or over a quota there, a row that is not stored is no longer told as written.** On CentOS 7 `tsvz append`, `set`, `setdefault` and `delete`, and a `pop` or `popitem` that appends its deletion, exited 0 there though the row was cut or missing: a popped row was given and stayed in the store. Later kernels (Rocky 8, Debian 12) exited 1, but the front of the row stayed in the file. Now they exit 1 (`No space left on device`, `Disk quota exceeded`) and the file stays as it was; the library's calls raise (a `TSVZed` keeps its rows and tries again, as before). So a script that went on there stops now. A `TSVZedLite` on a `.tsv` file [still learns of it only as it is closed](docs/limitations.md#on-nfs-a-tsvzedlite-on-a-tsv-file-learns-only-at-its-close-that-there-was-no-room).
- **Worse than in 5.38:** after a scrub, or a `clear` of a `.tsvz` store, the file can still end within a line: on a disk of the machine's own while a program has it open for writing (a `TSVZedLite` does: its own `clear()` leaves such a line at any age), and elsewhere (a share, a Mac, Windows, another file system, another user's file) where it was written to less than a minute ago (by the server's clock on a share). Where that line's program was killed, the next `>>` goes on with it: its first row is lost, and the cut line's key reads a value that nobody wrote, where 5.38 had dropped the line (`.tsvz`) or ended it (`.tsv`). `tsvz append` there first cuts the line off or ends it. A scrub of a `.tsvz` that is itself killed between its write and its cut leaves such a front as a line, which 5.38 did not. Scrubs that follow each other closely beside such a program also give up (exit 1, nothing written) a little more often.
- **A `tsvz append` beside a program that writes in blocks no longer loses its own row.** Where a block that ends within a line came right before its write, the row went on in that line and was gone, though the command said 0: beside 400 to 1,000 bytes every 10 to 50 ms 1 in 580 rows in a `.tsv` file, now none. So it was with `set`, `setdefault` and `delete`, with the writes of a `TSVZed`, a `TSVZClient` and a server, and with `pop` and `popitem`, whose job was given once more.
- Such rows stand in the file twice then: joined to the program's line, as before, and once more as lines of their own behind an empty line. `tsvz` reads two equal lines as one; `awk` and `wc -l` count both. The program's own line [is still broken](docs/limitations.md#an-append-or-a-tsvzeds-rewrite-beside-a-program-that-writes-in-blocks-breaks-its-line).
- `tsvz pop` and `popitem` print their row before what they have to say of the store (with `2>&1` it now comes first). In 5.38 one that was killed as it stood in a warning that nobody reads had taken its job and printed nothing.
- An append behind `printf 'a\t1' | bgzip >> s.tsv.gz` (a last row without its end, and an empty block) is no longer joined to that row.
- A `delete` or `pop` in a new compressed `.tsv`-family file, and `appendTabularFile(..., header=)` to one, wait for its first block (not in `.lzma`): the one did nothing, the other raised.

## Upgrading to 5.38 from 5.36

5.37 was not released; its changes are in 5.38. The file formats are unchanged. Restart a running `tsvz serve`.

**Upgrade if**
- **programs append to a compressed file with `gzip -c >>` while others write to it:** a write of 5.36 that came between two pieces of a long block broke it, and the block's rows were gone, exit status 0. On CentOS 7 18 of 600 such blocks stayed whole, now all 600. `pbzip2`, and `bgzip` before 1.17, end their blocks within a row: beside blocks cut like that 12 appends of 5.36 lost 12 rows and left 24 that nobody wrote, now none (with rows of a few bytes one can still come within a row: 28 of 1,500 appends at 8 bytes a row, none of 500 at 50);
- **scripts are stopped with a Ctrl-C:** one now ends a `tsvz` command that waits for another program at once, exit status 130, and nothing is written. An `append` or a `set` of 5.36 waited on for the lock, and then wrote its row. (Where a `tsvz serve` runs, a write that it was sent is still made, as before.)

Without either there is little to gain. Job lists in particular work as in 5.36.

**Three things are worse than in 5.36,** the last two rare:
- **A write to a compressed file can wait for as long as others go on writing blocks into it** (`cat big.gz >> store`). Killed meanwhile it has written nothing; a `TSVZClient`'s `timeout` does not end this wait, and what its other threads ask of it, a `close()` too, waits with it, as for a lock. Though nothing is under way, a write also takes up to 1 s longer to a store changed less than 2 s ago whose last block is over about 1 MB compressed (a `gzip -c` of it just written, or a copy), or whose text stops within a row (`printf 'a\t1' | gzip > s.tsv.gz`) or is cut short, as a killed program leaves it.
- A `tsvz popitem` from a damaged compressed list that is killed while it stands in a warning that nobody reads has taken its job without printing it (fixed in 5.39).
- A `TSVZed` that writes to a `.tsv.gz`, `.bz2` or `.xz` file within 2 s after a program was killed within a block there puts its row behind the cut block: `tsvz` reads it, `gzip -dc` stops in front of it, and `tsvz verify` exits 1, until a `TSVZed` writes the file again 2 s or more later, or a `tsvz scrub`. 5.36 built the file anew at once.

**What a script would notice:**
- **An append to a compressed file (but for `.lzma`) waits, before it takes a lock, until a block that is under way is whole and ends a row,** or nothing has come for 1 s (an `append`, `set`, `setdefault`; a `delete` or `pop` in a file of several columns). `scrub` and `clear` do not, and can break it as before. A `pop`, `popitem` or `delete` from a compressed list of one column does not wait, and leaves the block where it is. A program that keeps a `TSVZed` or a `TSVZedLite` open does not wait either, and [can break a block](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up) as before. `... | tsvz append STORE -` in place of `... | gzip -c >> STORE` breaks none.
- **Who waits for a lock or a block says so** after 5 to 10 s, once, on standard error (not with `-q`).
- A `popitem` still waits while a script adds jobs with the line end first and never pauses (`printf '\njob' >>`), but a Ctrl-C ends it at once; 5.36 went on until the script paused. Beside such a script on another host of an NFS share fewer jobs are lost: 72 beside 658 `popitem`s on NFS 4.1 (5.36: 176 beside 595), 83 beside 1,108 on NFS 3 (131 beside 955). A `TSVZed`'s own rewrite waits so too, as in 5.36. How to add jobs is told [above](#serving-a-store), under "Job lists".
- A write refused with `No locks available` (an NFSv3 mount without its lock service) says what ends that: `systemctl start rpc-statd`, or the mount option `nolock` where one host alone writes.
- A program that stands in a warning, as nobody reads its standard error, no longer keeps a store locked (not on Windows).
- The upgrade notes of 5.29 and older are in [docs/upgrading.md](docs/upgrading.md).

## Upgrading to 5.36 from 5.35

**Upgrade if scripts take jobs from a list of one column with `tsvz popitem` or `pop` while others append to it with a shell's `>>`, or scrub or rewrite a store that a shell appends to.** The file formats are unchanged. Restart a running `tsvz serve`.

**Worse than in 5.35, each told below:** jobs that a `>>` loop without a pause appends can be lost where several workers take from the list, or where `popitem` runs on an NFS server beside a client's loop; a `pop`, `popitem first` or `delete` in a list of one column on a nearly full share is refused; of a program that keeps the store open and writes some 10,000 single rows a second a row is lost a little more often; `tar`, `gzip -c` and `xz -c` of a store can fail just as it is cut (run them again); and what a killed writer left at the end of a compressed list of one column stays there.

- **`popitem` gives a job once,** also one that `>>` appends just as it looks at the list. Up to 5.35 such a job could be given, exit status 0, and stay in the list for the next `popitem`; and beside a program that goes on
  appending a `popitem` from a long list did not end before that program did: with 100,000 jobs, and some 20 more a second, 0 of 3 were done after 20 s, now each takes some 1.5 s.
  Four workers on a list of 300 jobs beside some 200 rows a second: 5.35 gave 25 of 337 jobs twice, 5.34 36 of 359, and some `popitem`s of both had not ended after 60 s; 5.36 gave each of 900 once, in 1.1 s at the most (on an NFS server itself beside a client's `>>` 5 jobs in some 4,400 `popitem`s still came twice, with 5.35 48). (As in every read, a line whose writer stands still within it for 10 ms or more is taken for a whole job.)
- **A `pop`, `popitem` or `delete` in a compressed list of one column keeps a block that another program is just writing** (`gzip -c >>` of many jobs): it takes its job from what stands in front of that block. Up to 5.35 the block's jobs
  were gone from the list, exit status 0, with a warning and a `.damaged-` copy: beside blocks written in three pieces one worker lost 175 of some 5,700 jobs, now none (a block of which a piece comes in the very moment of the cut [can still be lost](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up)). What a killed writer left there looks the same: it stays, and
  `tsvz verify` reports it (exit status 1), until the first `pop` after another program has appended, or a `scrub`. (A `TSVZed`'s own rewrite of such a list still takes the block out.)
- **A Ctrl-C while a `pop` or `popitem` takes its job out names the job** (exit status 130, as before): `interrupted (job7 was not given, but can be out of the file)`. Where the list no longer has it and no other worker has taken it, put it
  back with `tsvz append`. Up to 5.35 it was gone without a word. A `TSVZClient` that works on the files itself (no `tsvz serve`) names it too, on standard error or to its `teeLogger`, also where a signal handler of your program raises an error, such as a time limit. Through `tsvz serve` the client names nothing: where the answer cannot be sent, the server puts the job back.
- **On a nearly full share a `pop`, `popitem first` or `delete` in a list of one column (in a compressed list a `popitem` too) now fails, exit status 1, and leaves the list as it was,** where the room is less than about twice the list, on every network mount of Linux (not a `TSVZed`'s own, which asks once, as before): a client cannot tell what its server runs on, and on
  btrfs or ZFS such a `pop` could stop half way, with the job out of the list or a line there that nobody wrote. With room for 1.3 and 1.8 times the list 240 of 240 that 5.35 let through on an ext4 server fail, with 2.5 times none. On a mount with `sync` whose
  server is on btrfs or ZFS it [can still stop half way](docs/limitations.md#on-a-nearly-full-share-whose-server-writes-each-block-anew-a-rewrite-can-fail-half-way). Make room, or run `tsvz` on the server itself. A `scrub` and every other file are asked for the room once, as before.
- **On a slow mount (FUSE) a `scrub` or `pop` beside a program that appends with `>>` holds the lock for as long as elsewhere:** with looks at the end of the file of 1 ms 0.03 s beside 50 to 100 rows a second, in 5.35 2 s.
- **A row that a shell's `>>` appends just as a `scrub`, `pop` or rewrite cuts the file is all but never lost now,** on Linux, on a disk of the machine's own, where the file is yours: the shell waits until it is cut. Beside a shell loop
  without a pause 0 of 800 scrubs lost a row, in 5.35 314 of 1,800 and in 5.34 1,091 of 2,000, and others wait some 10 to 50 ms for the lock, in 5.35 up to 1 s. Where another program has the store open just then
  (a logger, `done >> store`; a reader such as `tail -f`; a second `tsvz` that waits for the lock, as where several workers take jobs from one list), or your program handles SIGURG itself, a row [can still be lost](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up).
  Of a program that keeps the store open and writes 10,000 single rows a second 22 of 600 scrubs on CentOS 7 lost one, with 5.35 14. **Beside a `>>` loop without a pause more jobs are lost than with 5.35** (whose `popitem`s from a plain list on a local disk mostly did not end before the loop did):
  four workers lost 3 in 40 `popitem`s on CentOS 7 (5.35 none in 4), from a `.gz` list 4 in 1,143 (1 in 496), on a Mac 26 in 30 (none in 7); `popitem` on an NFS server itself beside a client's loop lost 54 in 700 (5 in 684).
  On a very busy machine, beside jobs that came in bursts, four workers lost 557 in some 8,000 `popitem`s, with 5.35 219 (and 83 were given twice); on quieter ones 46 of some 27,000, with 5.35 59 (and 201 twice).
  With 1 ms and more between the rows one worker and four lost 5 jobs in all on CentOS 7 and got none twice; with 5.35 they lost 8 and got 273 twice.
  **Where several workers share a list, let all scripts add jobs with `tsvz append`** (many at once: `... | tsvz append jobs.tsv -`): it takes the lock, and none is lost. On a share the cut is as in 5.35.
  In the moment of the cut (0.1 ms for 8 KB, 1 ms for 10 MB) a program that opens the store without waiting (`tar`, `gzip -c STORE`, `xz -c STORE`) is told `Resource temporarily unavailable`: run it again. A signal handler of your program that opens the store just as that program cuts it waits up to 45 s.
- **A row that `>>` appends while a `TSVZed`'s rewrite fails stays in the file** also where only the last sync fails. Where [the cut](docs/limitations.md#where-only-the-cut-of-a-stores-rewrite-fails-a-row-that--added-meanwhile-is-lost)
  fails it can still be lost.
- Also: a store's own append behind a last line that ends in zero bytes, as a loss of power can leave one, no longer takes that row's older value out at the next rewrite. A `.tsvz` file that holds one unfinished line alone has no
  row after a `scrub` that fails; up to 5.35 that line got its end. `tsvz verify` no longer holds in memory what others append while it reads, nor a process some 400 bytes for each new file name that it writes.
  A `pop` that cannot lock its file (a share whose lock service is gone) says that the job is in the file, not that it can be out of it.

## Upgrading to 5.35 from 5.34

**Upgrade if programs append with a shell's `>>` to a store that you scrub or rewrite, or pop jobs from a list of one column, or if a disk can fail or fill up under a store.** The file formats
are unchanged. Restart a running `tsvz serve`.

**Worse than in 5.34, each told below:** a `scrub` beside some 4,000 to 10,000 `>>` rows a second, beside `gzip -c >>` for each row at some 1,300 a second, or of a small store beside one shell loop that never pauses; a Ctrl-C while a `pop` waits; on a share a longer lock, a long block of the scrubbing host's own `>>`, and what a
kill can leave; rewrites that are refused with little room on btrfs, ZFS, a share and a Mac.

- **A rewrite that fails puts back what the file held**, and a failed `tsvz pop` leaves its job in the list (exit status 1). Up to 5.34 an I/O error could leave old and new text both in the file and lose the job. The exceptions: where the
  disk takes no further write, on [a nearly full share whose server writes each block anew](docs/limitations.md#on-a-nearly-full-share-whose-server-writes-each-block-anew-a-rewrite-can-fail-half-way), or where only the last sync or the cut
  behind the new text fails (what was not cut off stays until the next rewrite), the job that the error names
  [can be out of the list](docs/limitations.md#a-pop-from-a-file-of-one-column-whose-rewrite-fails-can-lose-its-row).
- **Rows that a shell's `>>` appends beside a rewrite are safer in most cases** (`tsvz append` still loses none). Where some came during a scrub, the file is cut
  [in a pause between them](docs/limitations.md#a-program-that-takes-no-lock-can-lose-a-row-to-a-rewrite-or-a-scrub-or-make-a-scrub-give-up). In tests with scrubs of 8 KB beside shell loops, Python's logging, bursts and up to 2,000
  single rows a second 2 of 4,800 lost a row, in 5.34 81; beside two shell loops that never pause 214 of 1,200, in 5.34 912. **It is worse than 5.34** beside some 4,000 to 10,000 single rows a second (about 27 of 1,000 lost a row, in 5.34 10), for a `.gz` beside `gzip -c >>` for each row,
  some 1,300 a second (18 of 1,200, in 5.34 none), and for a store of 8 KB beside one shell loop that never pauses (232 of 600, in 5.34 170; of 1 MB 65, in 5.34 372). Others can wait up to 1 s for the lock there. Beside a program that leaves no pause others wait 1 to 2 s, at times much longer, and on a slow FUSE mount too. A Ctrl-C in that wait of a `pop` (exit 130)
  can take the job out without naming it (5.34 too, more rarely; from 5.36 on it is named). Rows that come while a rewrite fails stay, though after a failed cut, last sync or
  putting back a `TSVZed`'s next write can leave them out.
- **On NFS, `>>` from another host than the one that scrubs is still not safe.** A `scrub` now asks the server where the file ends: beside 20 rows a second of another host 4 of 260 scrubs of 1 MB lost a row,
  in 5.34 50. Two hosts that use `>>` also write over each other. In jobs on many nodes write with `tsvz append`, whose lock all nodes see, or `scrub` when none runs.
- **A block that `>>` appends on a share just as a rewrite begins to write,** from any host and of some 12 KB or more (more for a large store), makes the rewrite fail now, exit 1: run it again. Of a block some 20 KB longer than the store a page
  can be lost all the same; where the scrubbing host itself appended it, 5.34 lost nothing of it.
- **On a share a rewrite holds the lock longer:** for 1 MB about 0.1 s on NFS (5.34: 0.05 to 0.07) and 0.1 to 0.2 s on SMB (5.34: 0.03 to 0.06). On one mounted `sync` or `noac` it is shorter: 0.1 to 0.2 s, in 5.34 3 to 4 s.
- **A kill on a share can leave more:** where a rewrite had just begun, [a line of zero bytes](docs/limitations.md#on-a-share-a-killed-rewrite-can-leave-a-line-of-zero-bytes), which loses no row, but `awk` takes it for one (`scrub` before you write to a store that says `#_on_corruption_#` `stop`: it shows no row behind that line); and on an NFS mount with `sync` or `noac` a line
  made of two, in a job list a job that nobody wrote. A `scrub` keeps that one: delete it by hand, before the next `pop` ([entry](docs/limitations.md#on-a-share-that-is-mounted-sync-a-killed-rewrite-can-leave-a-line-that-nobody-wrote)).
- **On btrfs, ZFS, network mounts and a Mac a rewrite first tries the room,** in a file beside the store (`.tsvz-room-<number>`), so the new text is written once more (twice on btrfs and ZFS).
  Over an NFS quota a 5.34 `scrub` could leave the file twice as long. Now it stays as it was, except where no trial can be made, the room is taken after it
  ([entry](docs/limitations.md#a-rewrite-that-finds-a-full-nfs-share-only-as-it-writes-can-leave-the-file-longer)) or the server writes each block anew.
- **Some rewrites that 5.34 let through are now refused** (exit status 1, file unchanged): on a Mac with room for the new text 1.2 times (with 2.5 times all went through), on btrfs 3 of 10 `pop`s with room for it 2.5 times (ZFS, and a container's overlay over btrfs, have the same rule; not run), and on a share with a few
  pages and a 64th less than the copy needs. With less room on btrfs 5.34 failed too, and mostly left the file longer.
- **A read of an uncompressed file ends where it ended when opened.** Up to 5.34 a read beside a program that never paused went on as long as it did.
- Also: a `TSVZed` no longer reads the file anew after an append behind a last line without an end, which undid rows changed in place and not set.
  A new file that cannot be made raises its `FileNotFoundError` from the cause (`e.__cause__.errno`).

## Upgrading to 5.34 from 5.33

**Upgrade if you run 5.31, 5.32 or 5.33, or keep files on btrfs (5.30 loses rows there too; older versions were not run).** A `scrub`, a `rewrite()`, or a `delete` or `pop` in a file of one
column could lose rows where it found no room. The file formats are unchanged. Restart a running `tsvz serve`.

- **If one of these failed with `File too large`, `No space left on device` or `Disk quota exceeded`, look at the store: rows can be gone or old.** It stopped half way: on 5.31 to
  5.33 under a `ulimit -f` shorter than the file, and on btrfs with less room than the text needs. A full ext4 or XFS lost none;
  ZFS, a Mac and network mounts were not run: look there too. Only a backup has such rows, but for one case: a `TSVZed` of a `.tsv` file whose own rewrite failed so, and that
  still runs, has every row. Give it room (free space on the disk or in the quota; for a `ulimit -f`, `prlimit --pid PID --fsize=unlimited` as root): it writes the file again by itself
  within a minute. Stop it only after that.
- **On Linux on btrfs, ZFS, bcachefs and a network mount (NFS, SMB, Lustre, GPFS, BeeGFS, Ceph and others), and on a Mac, such a rewrite now fails at once on a full disk or over a quota**
  (`tsvz`: exit status 1), and the file stays as it was (one that is not compressed and has no last line end gets one); 5.33 wrote over the old text there. So a `tsvz pop` from a job list on a full share gives nothing until there is room, and
  a `clear` can fail too: remove or cut another file first. A `TSVZed` still gives the job, from memory: it stays in the file until there is room, so another program can take it again. What a cut
  alone does (a `pop` of the last job, in a list that is not compressed) is done as before. In a container's own layer (overlay) that lies on btrfs or ZFS, rows can still be lost: make room first there
  ([known](docs/limitations.md#on-btrfs-zfs-network-mounts-and-a-mac-nothing-is-rewritten-without-room-for-the-text-twice), with all the mounts).
- **Everywhere else (ext4, XFS, tmpfs) it still writes over the old text, and now puts that back where it fails.** So a `scrub` that does not make the file longer still goes through on a full disk.
- A `TSVZed` whose rewrite failed and left the file as it was still takes in what other programs change there. 5.33 took its memory for the only good copy: rows that another program had
  removed since came back. A row changed in place and not set can now go with such a change ([known](docs/limitations.md#a-row-changed-in-place-and-not-set-can-be-lost-when-the-store-follows-another-processs-change)).
  After a `mapToFile()` or `hardMapToFile()` that failed (memory can hold a row changed in place), or where the file is not compressed and had no last line end, memory still
  counts as the good copy, as in 5.33: a row that another program removes meanwhile comes back, and one that it set is lost if it rewrote the file too.

## Upgrading to 5.33 from 5.32

The file formats are unchanged. Restart a running `tsvz serve`.

- Where a `pop` or `popitem` by `tsvz` or a `TSVZClient` from a `.tsv`-family file of one column (a job list) fails as it writes the file again, the error names the row, which was
  not given and can be out of the file ([entry](docs/limitations.md#a-pop-from-a-file-of-one-column-whose-rewrite-fails-can-lose-its-row)). The exit status is 1, as before.
- `tsvz verify` of a compressed store beside a program that appends all the time takes two looks at most, where it went on until two agreed.

## Upgrading to 5.32 from 5.31

**Upgrade where a program that forks (a `multiprocessing` pool on Linux up to Python 3.13) looks rows up in a `TSVZedLite` that it opened before, or looks rows up in one
from several threads (threads: not on Windows, where that stays): lookups of keys that are there raised `KeyError`, up to a third of them in a pool of four, 3 to 6% with four
threads, and a few gave a wrong row without a word: the right key with cells of another row in it (4 to 262 of 72,000 in such a pool, at most 2 with threads).** Measured with 5.31; older
versions read in the same way. Look again at what such a program has worked out. The file formats are unchanged. Restart a running `tsvz serve`.

**Look at first**

- **A set in a `.tsvz` store changes only the cells that every read of that store changes.** Up to 5.31 a `TSVZed`, a `TSVZedLite` and a `TSVZClient` took any white
  space off the end of each cell, a line break or a no-break space too, also where `#_strip_trailing_whites_#` is false, and the first two put the column's default
  into an empty cell. So a row that was read, changed in one cell and set again could change in the others. Now only spaces at a cell's end go (tabs too where the
  delimiter is not a tab), and only while the store strips, and an empty cell takes the default only while `#_fill_empty_with_default_#` is true (it is false
  unless a store sets it), as with `tsvz set`. The key is right-stripped as before (but for what a `TSVZClient` keeps, below), and so are the cells of
  `#_defaults_#` and other markers. `.tsv`-family files are as before. In your programs:
  - `t['j'] = ['j', '', '']` (and `None` for a cell) stores two empty cells where it stored the defaults. To store those, give them as cells:
    `t['j'] = ['j', 'x', 'y']`.
  - `t[k] = line.split('\t')` keeps the line break of the last cell. Set the line itself (`t[k] = line`), which loses its line end as before, or
    `line.rstrip('\n').split('\t')`.
- **`tsvz verify` exits 1 where the store holds damaged data:** zero bytes in a line of a `.tsvz` store, or a compressed block that is cut short or fails its check, in a
  compressed `.tsv`-family file too. It exited 0 (for a `.tsvz` store with a warning that `-q` drops). A `.tsv`-family file is not checked for zero bytes, but `verify`
  exits 1 where it cannot be read. Half of a compressed append under way reads as damage too, so damage counts once a second read, 10 ms later, finds it at the same place. An
  append whose compressed block takes longer to come in whole still counts (`gzip >>` of many rows, a suspended program): verify again once it is over. No lock is taken for that. A checksum that does not match is still 4. A script
  that looks for 4 alone misses it: test for any code but 0.
- **A key that begins with `#` is refused for a `.tsv`-family file** by `tsvz set`, `append` and `setdefault` (exit 1), and a `TSVZClient` raises `OSError`; where one of
  several rows has such a key (`client.update()`), none is written. It was written as a comment, which no read gives. `#_defaults_#` is taken as before, and
  `appendTabularFile()` still writes comments.
- **A command on the files whose write the disk could not sync exits 1,** and so does `tsvz serve` where the sync it makes as it stops, or one of a `pop` that it answered, failed; they exited 0 (a command in a `disk`
  store exited 1 already). `tsvz stop` exits 1 then, also where a later sync worked. `pop` and `popitem` print their row and exit 0, with the error, also from such a
  store: there they exited 1 without the row, which was gone. From a file of one column they still do: a `pop` rewrites that file, and where the rewrite fails the row can be gone.

**Also**

- A `.tsvz` store whose writes fail (a full disk, an I/O error, a file it may only read) tries again after 0.1 s, then after twice as long each time, up to a minute, as a `.tsv` one does, and at each
  `commitAppendToFile()` and at the close (its message ends "not reported again until it works", not "will retry"). It tried every 10 ms (where only the sync failed: 371 copies of the rows in 2 s; each try still writes them again). Meanwhile it reads what
  other programs write, which it did not: a row that waits so is written behind what they wrote meanwhile, and goes over their newer row of the same key, up to a minute
  after the cause is gone (5.31 tried within 10 ms).
- `dirty` stays True where a row was deleted or set again while a `rewrite(force=True)` ran. A daemon thread's rewrite is no longer cut by the end of the program (no row was
  lost, but the file stayed longer, and `gzip` could not always read a `.tsv.gz`): a `rewrite()`, `mapToFile()` or `hardMapToFile()` that would begin once the end is done
  with the store is not made, and `rewrite()` returns False; `clear()`, and a rewrite that a commit needs, are made as before.
- A Ctrl-C in the constructor of a `TSVZed`, where the program catches it, leaves no store behind that goes on reading the file, and an error that a signal handler raises there
  (a time limit's) ends the wait for another program's lock, as a Ctrl-C does. Where no thread can be started the constructor raises, and the program no longer hangs later.
- A `TSVZedLite` whose close fails at the end of the program says so, and the other stores still write their rows. A signal handler may close one inside a set and end the program.
- `tsvz serve` keeps its socket in the temporary directory (`/tmp` where its path is too long for a socket); below `$XDG_RUNTIME_DIR` it went as its user's last session ended,
  and no command reached the server any more. `tsvz stop` names the causes that leave `STORE.serve` behind: a renamed folder, a killed server, a Ctrl-C that ended its wait.
- A `TSVZClient` takes the empty key for a missing one (`'' in client`, `get('')`; `setdefault()` gives the default), where it raised `ValueError`, and its `setDefaults()` with
  fewer cells than a `.tsv` file has columns no longer leaves the file's own in the others. In a `.tsvz` store it keeps the white space at a key's end that a reader keeps (a
  no-break space; spaces, tabs and line ends still go): it took it off, so a row read and set back became a second row. Where 5.31's client wrote such a key without the space, that spelling no longer finds
  the row: strip the key in the program.
- A `.tsvz` store keeps its rows while its folder is not there (renamed, or gone with a mount above it), also with no row waiting: it emptied itself in memory, and a `setdefault()`
  once the folder was back could go over a row. A store right at the mount point still empties itself: that folder is there, and empty, while the mount is away.
- A program that ended while its `TSVZed`'s writer thread was still reading could die by `SIGABRT` once its work was done, rarely, beside another program's appends. The end
  now gives such threads up to 0.2 s, all stores together, so a program whose store waits for another program's lock, or is in the whole read of a big file, ends up to 0.2 s later. A read that takes
  longer than that can in principle still end so: `close()` the store before the program ends.

## Upgrading to 5.31 from 5.30

**Upgrade wherever a scrub or a rewrite can be cut short: a job that is killed, a machine that loses power.** Up to 5.30 a `scrub`, a `rewrite()`, an
automatic rewrite or a delete in a file of one column that was cut could lose rows, in a `.tsv` and in a `.tsvz` file. Now it loses none where there is
room for the new text a second time
(what a power cut can still do: see [Fault tolerance](#fault-tolerance)). The file formats are unchanged. Restart a running `tsvz serve`.

**Look at first**

- **A rewrite writes the text twice and syncs it three or four times.** It needs that much free room for a moment, and takes longer on a slow disk. Without the room
  it writes over the file at once, as before. Where one is cut in a compressed `.tsv`-family file, 5.30 and older read up to that place alone, and would write
  the file without the rest: upgrade all programs that use the file together.
- **More `.damaged-<time>` copies, each readable by its own owner alone** (the store's owner where that user or root makes it, else whoever made it). A scrub of a damaged compressed `.tsv`-family file keeps one now, a `TSVZed` that
  makes such a file again too, a delete in one of one column, and a scrub of a `.tsvz` file that replaces invalid UTF-8 or a wrong checksum: a store that gets such bytes daily gets a copy at
  each scrub. A job that collects these copies must run as root, or as the user that made them. Remove them once you have looked at them. A scrub that cannot keep one (a folder
  that takes no new file) ends with exit code 1 and changes nothing, also for one byte that is not UTF-8 or a wrong checksum, where 5.30 went on; such a delete
  fails the same way. A `TSVZed`
  that cannot keep one refuses that rewrite; once it has appended a row, its next one writes the file without the copy, with a warning.
- **A compressed `.tsv`-family file is read on behind damage.** 5.30 stopped at damage in the first block, or other than a block cut short, without the rows behind it (none at all for the first), and the next scrub or set wrote the
  file without them. Read files that a warning named again. A program that gives its header reads a damaged store also where the header itself is gone; one that
  gives none reads it as a file with no header, and where the first line behind the damage is a delete it takes the file for one of one column, and each key
  deleted there for a row ([known](docs/limitations.md#behind-a-damaged-first-block-a-program-that-gives-no-header-can-show-deleted-keys-again)). **Give a scrub of such a file the header (`--x-header`);** the warning of a read says where it is needed. One without it, or a
  `TSVZed` without it that writes the file again, leaves line 1 empty, and a strict read or append that gives the header (`readTabularFile()`,
  `appendTabularFile()` and `TSVZedLite`, unless told otherwise) then raises "Header mismatch". `scrubTabularFile(file, header=..., verifyHeader=False)` puts
  it back, and so does copying the `.damaged-<time>` copy over the file and scrubbing that with the header (rows written since are not in it).
- **Three shapes of files that a killed rewrite can still leave wrong:** a `.tsv` file without a header whose line 1 is empty and whose first row is longer than 4 KB
  can show deleted keys again, which 5.30 did not do ([known](docs/limitations.md#without-a-header-a-cut-rewrite-can-bring-deleted-keys-back-where-line-1-is-empty-and-the-first-row-is-longer-than-4-kb)):
  give it a header. A compressed `.tsvz` store that stops at damage does not read what is appended after the kill
  ([known](docs/limitations.md#a-compressed-tsvz-store-that-stops-at-damage-does-not-read-what-is-appended-after-a-killed-rewrite)): scrub it again at once.
  A file with a `#_defaults_#` line that programs read with different defaults of their own can keep wrong empty cells
  ([known](docs/limitations.md#readers-given-other-arguments-than-the-scrubs-can-see-a-different-file-after-a-scrub-or-a-rewrite)): give every program the same.
- **A backup named `jobs.tsvz.1` takes the store's rows,** as before. A write now says so: see [Backups](#backups).

**Rows that were lost**

- The first row behind a compressed text that does not end in a newline (`printf 'a\t1' | gzip`) was joined to its last line.
- `gzip jobs.tsvz` beside numbered parts hid every row in it. It is read as the first part now.
- A shell's `>>` beside a rewrite loses a row only in the very instant of a write or of the cut, and no half of a line is taken for a whole one unless its
  writer stops within it for 10 ms or more. A scrub gets through beside it.
- With `§`, or another delimiter from U+0080 to U+00BF, two old keys that hold it themselves keep their rows: [what to do first](#upgrading-to-530-from-529).

**Also**

- Where the file system has no locks at all, rows are appended without one, with a warning; it raised.
- Warnings no longer go to standard output where standard error is closed or full.
- A file that cannot be made is said with the reason. `lastLineOnly=True` no longer gives the header of a file with no row, and is quick at a very long line.
- The first scrub of a compressed file writes it again though nothing is to be dropped, as its line 1 is a member of its own now.
- What TSVZ itself writes into a `.tsv.gz` or `.tsvz.gz` file holds no time now, so a second scrub with nothing written in between writes nothing, as in `.bz2` and `.xz`.
- `popitem` in a damaged compressed file of one column could give the same job over and over, and a delete there left its key: both take the key out now.

## Upgrading to 5.30 from 5.29

**If you use a delimiter that is not ASCII (`-d '│'`, `delimiter='é'`), upgrade, and restart what runs (`tsvz serve` too), before the next scrub or
rewrite.** Nothing else has changed.

- 5.29 read no row in a file that 5.28 or older wrote with one from U+00C0 up (`│`, `é`, `→`): `tsvz scrub`, `scrubTabularFile()`,
  `rewrite(force=True)`, `rewrite_on_load=True` and `rewrite_on_exit=True` then left the header alone, with exit 0. 5.30 finds the rows, and the
  next scrub or rewrite writes them with the delimiter itself.
- **A file that 5.29 has emptied so holds its header line and nothing else, a `.tsv.gz` too.** TSVZ leaves no copy of it, and a program that
  runs on follows the file: the rows can only come back from a backup, which 5.30 reads as it is.
- **Copy such a file and look it over before 5.30 writes it anew:** 5.28's library could not read back the rows that it had written itself.
  - Where a program of 5.28 or older also rewrote the file (`rewrite()`, an automatic rewrite, a delete), an older row of a key can stand
    behind the newest. The last one counts: 5.30 reads that, and the next scrub or rewrite drops the others.
  - A row whose last cells are empty can be shorter than the header. A strict read (`readTabularFile()` and `TSVZedLite`, unless told
    otherwise) leaves it out and says so; `strict=False` reads it.
  - A row that holds the delimiter itself in a cell (one that was set as text) keeps its wrong key, as in 5.29. No scrub drops it.
- With `§`, or another one from U+0080 to U+00BF, 5.30 reads as 5.29 does: it finds the rows, those too that 5.28 deleted, but the keys and
  values that 5.28 or older wrote end in stray characters (`Â`). Two old keys that hold the delimiter themselves (`x§y`, `x§z`) read as one:
  **with 5.29 and 5.30 a scrub or rewrite keeps only the last of their rows; from 5.31 it drops no line of a file with such a key.** Look for them
  first, and put another character there by hand (this prints them with their line numbers, and nothing where there are none):

  ```bash
  LC_ALL=C grep -nP '^(?:(?!\xC2\xA7).)*(?<!\xC3\x82)\xC2\xA7.*\xC3\x82\xC2\xA7' STORE.tsv
  ```

  Then take the stray characters out once, while no program has the file open (in both commands, for another character, its second byte goes in
  place of each `A7`: `A6` for `¦`):

  ```bash
  perl -pi -e 's/(\xC3\x83\xC2\x82)?\xC3\x82\xC2\xA7/\xC2\xA7/g' STORE.tsv
  ```

## Upgrading from 5.28 or older
The notes of 5.0 to 5.29 are in [docs/upgrading.md](docs/upgrading.md): read each one from your version on.

## Breaking changes from 3.39

### `.tsv`, `.csv`, `.nsv`, `.psv`: the format is unchanged

| # | Change |
|---|---|
| L1 | Appending after an unterminated last line writes `\n` first (from 5.31 to a compressed file too); 3.39 merged the two lines. |
| L2 | Setting a row whose values are all empty deletes it in memory too (it already meant delete on disk), with a warning. |
| L3 | `TSVZedLite` on a compressed file keeps rows in memory; 3.39 read compressed bytes as text. Rows held in memory (also `#` keys) are returned directly. |
| L4 | New warnings on stderr (invalid encoding, lines dropped by `strict`); data unchanged. |
| L5 | A damaged compressed file no longer raises: a damaged member is left out and the members after it are read (from 5.4 one cut short, from 5.31 any; up to 5.30 damage in the first member stopped the read). |
| L6 | `mapToFile` no longer glues a row it adds at the end of the file to the next one. |
| L7 | `TSVZed`'s `in` and `get` find a key as `t[key]` does (L28). 3.39 matched them exactly, so `'x ' in t` was false while `t['x ']` read `x`, and `t.setdefault('x ', …)` overwrote `x`. |
| L8 | Appending (`TSVZed`, `TSVZedLite`, `appendTabularFile`, `appendLinesTabularFile`) to an existing empty file (no byte, or a compressed file holding only empty streams) writes the store's header first, as creating the file does; 3.39 wrote the rows alone (a read then took the first one for the header), and `appendTabularFile` with `strict` refused the file. |
| L9 | Reading such an empty file with a header (and `verifyHeader`) gives an empty store with that header: `readTabularFile`, `TSVZed` and `TSVZedLite` with `strict` no longer refuse it with `Header mismatch` (a `TSVZed` restarted after a rewrite that left the file empty failed in its constructor), and without `strict` no longer print a header mismatch. |
| L10 | Writing text the file's encoding cannot hold (a lone surrogate from `os.fsdecode`, a character the `encoding=` lacks) raises `TSVZEncodeError`, a `ValueError`, and writes nothing; 3.39 and 4.9 wrote `?`, which `errors='replace'` brings back. |
| L11 | `pop()` and `popitem()` of a `#` key, which lives in memory only, write no tombstone line to the file. |
| L12 | A rewrite of a file whose header line has no newline writes the rows on lines of their own; 3.39 wrote the first one onto the header line. |
| L13 | A compressed file is rewritten in members of at most 1 MiB, as appends already were: the bytes differ, the rows read are the same, and 3.39 reads them. |
| L14 | `TSVZed` opening a compressed file in a codec this Python lacks (zstd before Python 3.14) raises `ImportError` instead of reading the compressed bytes as text. |
| L15 | `scrubTabularFile`, `clearTabularFile`, `tsvz scrub`, `tsvz clear` and `TSVZedLite.clear_file()` write the new content over the file and then cut it, under the file's lock; 3.39 emptied the file first, with no lock, so a reader could meet it empty. |
| L16 | A scrub keeps the rows that other programs append after its read, behind what it writes (5.28; one that a program with no lock writes in the very instant of the write can be lost). A file changed in another way is read again, up to three times; then nothing is written, with a warning (`tsvz scrub` exits 1, C6). 3.39 wrote over rows appended after its read. |
| L17 | `scrubTabularFile(lastLineOnly=True)` returns the last row and writes nothing; 3.39 wrote that row back as deletion lines, and the store was gone. |
| L18 | A scrub keeps every `#_defaults_#` line as the file has it, where it was, so every row reads as it did; 3.39 dropped them, so rows appended later got no defaults. |
| L19 | A scrub never changes line 1, except that a header you pass with `verifyHeader=False` is added; a `TSVZed` rewrite of a healthy file never changes it, unless a delete in a one-column file takes line 1 out or (5.6) line 1 is the start of a wider header the program gives; 3.39 put an empty line in front of a header line, and a reader given the header then read the header as a row. |
| L20 | A row wider than the column count is read whole (only its empty cells past the count go); 3.39 cut it. |
| L21 | `TSVZed` reads a one-column file's lone keys as rows, as `readTabularFile` does (3.39 showed none); a delete there takes the key's lines out at the next commit, not as a line; from 5.6 so do `tsvz delete`, `pop`, `popitem`, a handler and `TSVZedLite`, at once. |
| L22 | Writes never cut a row: a wider row is written whole; 3.39 cut it to the column count. Every writer pads a shorter one to the count that the file's first lines say (5.24). A strict read takes a wider row whole and drops only a narrower one; a strict store refuses only a narrower row, and a strict `TSVZedLite` only where the program gave it `correctColumnNum=` (5.23: else it pads the row). |
| L23 | A scrub, and a `TSVZed` rewrite of a healthy file, drop lines and keep the lines they keep byte for byte, in place (a key's last line may move up into its first line's place; a dead key's line readers take their column count from is kept emptied); 3.39 wrote the rows it read. |
| L24 | A `TSVZed`'s whole reload starts from the defaults the program gave, not those its last read ended with. |
| L25 | A `TSVZed` rewrite writes its defaults line after the rows: a compacting rewrite after the file's lines and before the rows memory adds, only when the file does not already end with those defaults; a rewrite from memory after every row. 3.39 wrote it after the header. |
| L26 | `TSVZed` no longer rewrites the file when it opens it: `rewrite_on_load` defaults to `False`; every rewrite is written whole. |
| L27 | `move_to_end` appends a deletion line and the row; 3.39 reordered memory and rewrote the file. |
| L28 | One rule names a key (5.20): the live key a reader makes of it once it is written (`'a '` is `a`; `'a\n'` is the line `a<LF>`), else the key right-stripped. `tsvz delete` and a server's `delete` never fall back to the right-stripped key; `tsvz set`, and `tsvz setdefault` of a missing key, write KEY as given. A `TSVZed` right-strips the keys it reads from these files, so `a<LF>` is `a` to it; a `TSVZClient` right-strips the key it is given, but for `del`. |

### `.tsvz`, `.csvz`, `.nsvz`, `.psvz`: now tsvz-spec-v1

| # | Change |
|---|---|
| S1 | `.csvz/.nsvz/.psvz` use `, \0 \|` (3.39: tab). A conflicting `delimiter=` or `encoding=` is overridden, with a warning. |
| S2 | A file written by 3.39 under one of these names reads differently (header line becomes data, `key\t\t` deletes come back, `</sep/>` stays literal, an unterminated last line is dropped, single-column files read as empty, empty cells are not defaulted, NULs are not stripped). **Rename such a file to `.tsv`.** |
| S3 | `t[missing]` returns the defaults row instead of raising `KeyError` (see above). |
| S4 | `#` keys are stored; `#_name_#` keys are marker writes. |
| S5 | Automatic rewrites are ignored with a warning; `rewrite_on_load` effectively defaults to `False`; `move_to_end` only reorders memory. |
| S6 | Rows are never trimmed or dropped for their width; `strict` no longer drops rows, but a strict store refuses to set a row of another width than its column count (the header's, else the file's own), one that it has read too; `appendLinesTabularFile` does not pad. |
| S7 | The header is written as a `#` comment; a new file without a header is empty. |
| S8 | An unterminated tail is ignored on read and truncated on append (from 5.25 on once it is the same 10 ms later). |
| S9 | `clear` keeps the active markers; scrub keeps the header comment and drops other comments, custom markers and checksums. |
| S10 | Files named `x.tsvz.<hex>` beside `x.tsvz` are read as parts of the store. |
| S11 | `lastLineOnly` reads forward (slower on large files). |
| S12 | `TSVZedLite.clear()` and `clear_file()` raise `OSError` when the clear is refused (a part could not be read, the path names one part of a store, or the store kept changing). Memory is reloaded from the unchanged store first; where that cannot be read, it stays as it was. For a part in a codec this Python lacks they raise `ImportError` (5.22). |
| S13 | Compressed parts are written in members of at most 1 MiB of records (`#_member_size_#`), Zstandard frames with a checksum; an append reads only the part's end, to see that it ends a line, and repairs nothing. |
| S14 | A zero byte in a value is written `<NUL>`, and a raw zero byte in a record is read as zero-fill damage (spec §4.9): under the default `recover` only the bytes after it are read. **A value that 4.2 or 4.3 wrote with a raw zero byte therefore reads differently in 4.4.** Such values are rare; before upgrading, `grep -c -P '\x00' store.tsvz` (any `.tsvz`, `.csvz` or `.psvz` part) finds them. Stop 4.2 and 4.3 handlers before upgrading: they read `<NUL>` as text, as they read `<CR>`. |
| S15 | A lookup (`t[key]`, `in`, `get`, `del`, `pop`, `setdefault`) takes the live key equal to the one given before the right-stripped one, so a key ending in whitespace (written while `#_strip_trailing_whites_#` was false) can be read and deleted by name (spec §20.2.7). Setting a key right-strips it, unless the live key it names is one no reader strips (`a<LF>`, or `a ` while stripping is off; 5.20); a `TSVZClient`'s set always right-strips it (in a `.tsvz` store its spaces, tabs and line ends alone, 5.32). |
| S16 | A set takes the spaces off a cell's end (and tabs where the delimiter is not a tab) while `#_strip_trailing_whites_#` is true, gives an empty cell the default while `#_fill_empty_with_default_#` is true, and changes no other cell; a key and a marker's cells are right-stripped as before (5.32). |

### The `tsvz` command

3.39 command lines still parse, including abbreviated long options (`--delim`)
and `-d=,`, except the ones C5 and C9 list.

| # | Change |
|---|---|
| C1 | `read` into a pipe or a file prints records instead of the table; `--format table` gives the table. |
| C2 | Every message goes to stderr: "Created …", "File not found", header mismatches, warnings. |
| C3 | `read` and `scrub` of a missing store exit 1 with a message (3.39: exit 0, and `read` printed "File not found" on stdout). |
| C4 | `delete` deletes every KEY it is given (3.39: only the first). |
| C5 | `append` or `delete` without a KEY, or with an empty KEY, is a usage error with exit 2 (3.39 wrote an empty line). |
| C6 | A `clear` or `scrub` that writes nothing (one part of a multi-part store, a store that kept changing, a part that declares a spec version newer than 1, per spec §19.4 and §19.8) exits 1. |
| C7 | `-c/--header`, `--defaults`, `-s/--strict` and `-f/--force` are undocumented aliases of the `--x-` options. `--x-header` and `--x-defaults` keep non-ASCII text. |
| C8 | Usage errors print tsvz's own message, exit 2; the `-h` text is new. |
| C9 | Arguments after STORE for `read`, `clear` and `scrub` are a usage error, exit 2 (3.39 ignored them, so `clear junk` cleared the file). |
| C10 | The table (a terminal, or `--format table`) of `get`, `keys`, `pop`, `popitem`, `setdefault`, and of `read` on a `.tsvz`-family store, shows the rows only: no row is drawn as a header, and no row is cut to the first row's or the terminal's width. `read` of a `.tsv`-family file keeps 3.39's table, whose first row is the file's header line (5.5: padded to the widest row, so no row is cut to it). |
| C11 | The table shows control characters, bidi controls and line separators as escapes (`\r`, `\n`, `\t`, `\xNN`, `\uNNNN`), so no value can move the cursor, reorder the line or restyle the terminal. It sizes columns in terminal columns, so CJK text (two columns a character) lines up. The table is for reading: a backslash in a value is shown as is, so use records for exact values. |
| C12 | While stripping is on, `get`, `has`, `pop`, `delete` and `setdefault` take the live key equal to a KEY ending in a space or tab before the stripped one (spec §20.2.7), so `tsvz keys s \| tsvz delete s -` deletes every key. `delete` of such a KEY reads the store first, and exits 1 without writing when the store cannot be read whole. |

## Spec deviations and interpretations

None of these fails a conformance case: `conformance/reference-baseline.json`,
which lists the cases this implementation does not pass, is empty (see
Conformance testing).

- §17.5: a numbered part opened directly is read alone, with a warning.
- §14.5: the defaults-on-missing read applies to `t[key]` only.
- §18.6: `.tsv`-family readers hold the access lock shared only while they read (byte 0, through the gate at byte 2; a `TSVZed` checks what it read before by identity, size and bytes), appends take the append lock (byte 1), and rewrites take it, the gate, then the whole file (on NFS from Linux all but the last byte that one can have: under a lock on the whole file its client writes whole old pages); on systems other than Linux both are one whole-file `flock`. What remains a deviation: `.tsvz` part readers take no lock (they read again until the parts keep still); where only `lockf` works, writers use it and readers do not lock; Windows readers do not lock; and one-shot appends, the making of a file, scrubs, clears and `.tsvz` part writes also take an in-process lock per path (`_pathLock`), which a `TSVZed`'s own writes do not. See [docs/limitations.md](docs/limitations.md).
- §19.4: a scrub whose rows would read differently under the final markers writes them with stripping and fill-empty off, then restores the final markers after the rows.
- §20.7: `-q` also silences informational messages ("Created …"); only errors remain.
- §20.2: `scrub` of a multi-part store, and `clear` of one part of one, are refused with exit 1; `read`, `get` and `parts` of a numbered part read that part alone, with a warning.
- §20.2.4: on `.tsv`-family files `get` prints nothing for a missing key, `verify` looks for damaged members of a compressed one, `parts` lists the file, and in a file of one column (where a lone key is a row, so a deletion line deletes nothing) `delete`, `pop` and `popitem` take the key's lines out of the file, a whole rewrite, not an appended line.
- §20.3: a bulk input line with an empty key is skipped, with a warning.
- §20.6: a write whose store cannot be created, and a `read`, `get` or `verify` that cannot read every part, or whose parts kept changing through three reads, exit 1 with an error that `-q` keeps.
- §21: a served `.tsv` file with a header line shows that line as a row, as `tsvz read` does (`TSVZed` hides it when given the header).
- §21.8: the server notices changes with `stat()`. It re-reads the part list while the store's directory changed less than 2 s ago. Where another program changed the last part's size, inode, modification time or change time, it compares all it has read of it (5.22) and goes on after that, or, where the bytes differ or an older part changed, reads the store whole, as it does at each request while an I/O error keeps a part from being read (5.23). The change time catches a rewrite whose modification time was set back (`cp -p`, `rsync --inplace -a`); a rewrite in place that keeps a part's size within one clock tick is not seen until another program changes the part again.
- §21.9: `tsvz` commands and `TSVZClient` ask the server to answer writes once they are written (`--x-written`), so a write the server cannot make fails as it would on the files. While writes fail, every answer carries a warning.
- §21.3: `tsvz serve` needs Unix-domain sockets. Where Python has none (Windows), it exits 1, and `tsvz` commands and `TSVZClient` work on the files.
- §20.7: on `.tsv`-family files a `-d` longer than one character is used, as in 3.39, with a warning; a `-d` that does not decode is a usage error.

## Website

The tsvz.org site lives in [tsvz-org/tsvz.org](https://github.com/tsvz-org/tsvz.org).
It renders `tsvz-spec-v1.md` from a checkout of this repository next to its own,
and its tests also check the spec: every § reference names a real section, and
the spec uses only markdown the site renders. Run them after editing the spec
(see Tests); CI runs them on every push here, and the site publishes `main`'s
spec each morning.

## Conformance testing

`tsvzconform.py` tests how closely an implementation of tsvz-spec-v1, in any
language, follows the spec. Its cases are JSON files in `conformance/cases/`,
each naming the § clauses it tests, and it drives an implementation only
through the spec's command line (§20) and handler socket (§21).

```bash
python3 tsvzconform.py --impl ./tsvz --feature crc32,sha256,handler
python3 tsvzconform.py --impl ./tsvz --class reader --only 13
```

Each failure is printed with its input, what was expected, what came back and
a command line that reruns it alone; the summary gives a verdict for each
conformance class (reader, writer, cli, handler). `conformance/README.md`
explains the options and the features to claim, and how to load the cases into
another language's tests.

## Benchmarking implementations

`tsvzbench.py` compares implementations of tsvz-spec-v1, in any language, side
by side on one machine. It drives each one only through the spec's command
line (§20) and, when it has one, its handler socket (§21), so any conformant
`tsvz` tool can be measured as it is.

```bash
python3 tsvzbench.py --impl ref='python3 TSVZ.py' --impl new='../tsvz-rs/target/release/tsvz' \
                     --suite quick --work-dir /mnt/fast-disk/tsvzbench
```

- `--impl NAME=COMMAND`, repeatable: the first is the baseline, and every other
  implementation gets a `×` ratio against it (below 1 is faster). A relative
  COMMAND runs from the directory you start tsvzbench in.
- `--suite smoke|quick|standard|large`: `smoke` checks a setup in seconds,
  `quick` takes about a minute, `standard` (the default, up to 1M rows) about
  five, and `large` (up to 10M rows) twenty or more and ~5 GB of memory for the
  harness itself.
- `--only cold,bulk,perop,maint` picks families: one-shot replays, `set -` and
  `delete -` batches, single operations (CLI and handler), and scrub/clear.
- `--work-dir DIR` keeps the generated fixtures between runs. Put it on the disk
  you mean to measure: not a tmpfs, and not a FUSE file system such as mergerfs
  (the harness warns about those). The default is a `tsvzbench-*` directory here.
- `--json PATH` also writes every raw sample.

The harness writes its own input stores, so every implementation reads the same
bytes, and checks every result against its own replay model: `✓` right, `✗`
wrong output or files, `! N` an unexpected exit status, `⏱` timed out, `refused`
an allowed refusal. It exits 1 when any cell failed. Each command runs under a
small launcher that measures it with `wait4`; a peak RSS shown as `≤8.0 MiB` is
the launcher's own size, so the true peak is no higher. Compare an
implementation with itself to see the noise: a few percent per cell, but the
socket rows, whose latencies are tens of microseconds, can move 10–20% between
runs, because a single run can land in a slower mode as a whole.

## Tests

```bash
python3 -m pytest TSVZ_test.py -q                         # everything, incl. 3.39 differential tests
python3 -m pytest TSVZ_lock_test.py -q                    # file locks between processes and threads (POSIX)
python3 -m pytest ../tsvz.org/tsvz_site_test.py -q        # the spec as tsvz.org renders it (needs the tsvz.org checkout next to this one)
python3 -m pytest tsvzbench_test.py -q                    # the benchmark harness
python3 -m pytest tsvzconform_test.py -q                  # the conformance runner and cases, against the reference
python3 benchTSVZ.py /tmp/b.tsv -n 100000 --compare-old    # benchmark (not a test)
python3 legacyfuzz.py pair --ver OLD/TSVZ.py --ver-b TSVZ.py  # the legacy scrub and rewrite differential fuzzer; see its docstring; run it in a container
```

`TSVZ_old.py` is the frozen 3.39 module the differential tests compare against;
it is not installed. CI (`.github/workflows/test.yml`) runs the four test files on
Python 3.6, 3.9, 3.12 and 3.14. Accepted limitations are listed in
[docs/limitations.md](docs/limitations.md).

## License

GPL-3.0-or-later © Yufei Pan (pan@zopyr.us)

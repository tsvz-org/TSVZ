# TSVZ: tests that failed before a release, and why; full gates

### TSVZ 5.25, runs before its upload (2026-12-24)
- The whole suite at first runs on the code that is released (dfe1331), no failure: Python 3.14 5,716 passed, 3.11 5,573, 3.6 5,572; the Mac on 3.11 5,507 and on 3.9.6 5,498.
- By hand on the Mac, 5.24 beside it: 20 copies of 5 MB with `cp` over a store that `tsvz serve` serves, while a client sets rows: 5.24 damaged all 20, 5.25 none; every set made after a `mv` in place of the `cp` is in the new file.
- Workers that take rows from one store (`popitem()`, `pop`), on the files and through a server: 0 of 13,200 rows given twice and none lost, as with 5.24.

### TSVZ 5.25: a test that failed once in main's CI, and why (written 2026-12-24)
- **`test_a_move_to_the_beginning_made_again_and_again_keeps_no_listing_of_a_try_that_failed`** failed in the Python 3.6 job of run 51625309567 (5,571 others passed; the whole suite had passed on 3.6 before the release). Cause: a limit in the test that is too tight, not the code. The test holds the memory of 30 tries of a move against that of one: less than 3 times; it was 3.14 times. The lists of a try or two can still wait for the garbage collector when the peak is taken. Shown 120 times for each version on each Python, the test's steps by themselves: at most 3.40 times on 3.6, 3.50 on 3.11 and 3.94 on 3.14, over 3 in 9, 12 and 38 of 120 with 5.24 and in 19, 23 and 47 of 120 with 5.25; mostly 1.1. With the fault that the test is there for, 30 tries take about 15 times what one does. The limit becomes 6 in 5.26.

### TSVZ 5.24, runs before its upload (2026-12-24)
- The whole suite at first runs on the code that is released (a31a7a5; after it texts only), no failure: Python 3.14 5,526 passed, 3.11 5,386, 3.6 5,386; the Mac on 3.11 5,320 and on 3.9.6 5,311.
- By hand on the Mac, 5.23 beside it: `tsvz set F.tsv a 1` in a file of three columns is read by a strict reader (5.23: the old row); `delete` and `clear` on a FIFO exit 1 at once (5.23 hung until killed).

### TSVZ 5.23, runs before its upload (2026-12-24)
- The whole suite at first runs on the code that is released (ba23880; after it texts only), no failure: Python 3.14 5,279 passed, 3.11 5,141, 3.6 5,141; the Mac on 3.11 5,075 and on 3.9.6 5,066.
- One warning in the Mac's run on 3.11 (`PytestUnraisableExceptionWarning` in a passed test of a Ctrl-C inside a `pop`): the test raises its Ctrl-C at a line of a named function wherever that runs, and here it was a store left by an earlier test, being cleaned up at that moment. No fault of the code; the test is to collect such stores first (5.25).

### TSVZ 5.22: a test that failed once before its release, and why (written 2026-12-23)
- **`test_a_client_that_goes_on_with_the_files_keeps_the_handler_s_delimiter`** failed once on Python 3.14, in the whole suite at 530c0e6 (1,230 others of that part passed; the same part passed on 3.11). Cause: a limit of the wall clock in the test, not the code. Its helper starts `tsvz serve` and gave it 10 s until the pointer file was there; the server was still starting and had said nothing. A start takes about 0.2 s of CPU, and the machine's load average was over 500 on 32 cores. Shown: 800 starts on the same image, 4 and 64 at once, none hung, the slowest 2.3 s; with a fiftieth of a CPU all of 6 starts came, each in 10.9 to 11.5 s, past the limit. The helper, and nine other waits in the tests for something that must come, have 120 s now (0851625), which costs nothing, as each ends when the thing is there.
- **Twelve tests of a Ctrl-C** failed on the first whole run on the Mac (at d76b965, the same twelve on Python 3.11 and 3.9.6: `test_tsvzed_legacy_ctrl_c_during_a_rewrite_never_cuts_it`, seven of TSVZ_lock_test.py, `test_an_interrupt_prints_the_results_so_far`) and passed on the second. Cause: how the run was started, not the code or the tests. The script ran the two Pythons as background jobs of a shell that is not interactive, which starts them with SIGINT ignored, and Python leaves it so: the tests' Ctrl-C did nothing. Shown: a probe started the same way said `SIG_IGN`, and `default_int_handler` in the foreground; with the signal restored all passed (4,886 and 4,877, 0 failed).

### TSVZ 5.22, runs before its upload (2026-12-23)
- The whole suite at first runs on the code that is released: Python 3.14 5,104 passed, 3.12 4,969, 3.11 4,966, 3.9 4,957, 3.6 4,968 (3.14: the one failure above, at 530c0e6; none on the release's tree, whose tests wait longer); CentOS 7 (kernel 3.10.0-1160.119.1, Python 3.11) 4,966. The Mac: the whole suite one commit before (above), and every test of pops, one-column files and failed looks on the last one (573 and 568); the test of a signal handler inside a `pop` 200 of 200 on each Python.
- Workers that take rows, on the Mac (`flock`) and on CentOS 7 (file times 1 ms coarse): 0 of some 500,000 rows given twice and none lost, on `.tsv`, `.tsvz`, compressed and one-column files, with a server beside them and without; 5.21 gave up to all of them twice.
- An append beside a server that compares 62 MB, on the Mac: 10 to 12 ms in the middle, 18 ms at most (5.21: 0.3 to 0.8 ms).

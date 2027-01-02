"""Inter-process and inter-thread file locks of .tsv-family files (5.3): readers take a shared lock while they read,
and the file lock is split into byte ranges (Linux open file description locks) or is a whole-file flock (macOS and
other POSIX systems). Separate from TSVZ_test.py so the macOS CI job runs exactly these.

Children run with ``sys.executable``; a child that waits for a release file gives up after 30 s."""
import errno
import gzip
import os
import random
import signal
import subprocess
import sys
import threading
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import TSVZ  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='POSIX file locks')

LINUX = sys.platform.startswith('linux')
KINDS = ['ofd', 'flock'] if LINUX else ['flock']
NATIVE = getattr(TSVZ, '_LOCK_KIND', None)
linux_only = pytest.mark.skipif(not LINUX, reason='open file description locks are Linux-only')
needs_fork_hook = pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')  # (TSVZ hooks every fork: os.register_at_fork, or 3.6's wrapper)


def _tsv(tmp_path, n=1000, name='f.tsv'):
	"""A .tsv with the header ``id\\tv`` and ``n`` rows ``k%04d\\tvalue-k%04d``."""
	p = str(tmp_path / name)
	with open(p, 'wb') as f:
		f.write(b'id\tv\n' + b''.join(('k%04d\tvalue-k%04d\n' % (i, i)).encode() for i in range(n)))
	return p


PRELUDE = r'''
import fcntl, os, struct, sys, threading, time
sys.path.insert(0, {here!r})
import TSVZ as T
if sys.argv[1] != '-':
	T._LOCK_KIND = sys.argv[1]
ARGS = sys.argv[2:]

def ofd(f, kind, start, length, wait=True):
	fcntl.fcntl(f.fileno(), 38 if wait else 37, struct.pack('@hhqqi', kind, 0, start, length, 0) + b'\0' * 8)

def say(word):
	sys.stdout.write(word + '\n')
	sys.stdout.flush()

def released(path):
	end = time.monotonic() + 30
	while not os.path.exists(path):
		if time.monotonic() > end:
			sys.exit(2)
		time.sleep(0.01)
'''.format(here=HERE)


def _child(code, *args, **kwargs):
	"""A child running PRELUDE + ``code`` with ``args`` (ARGS); ``kind`` (keyword) sets its _LOCK_KIND."""
	kind = kwargs.pop('kind', '-')
	return subprocess.Popen([sys.executable, '-c', PRELUDE + code, kind] + [str(a) for a in args],
							stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)


def _expect(child, word, timeout=300):
	"""Read the child's lines until one is ``word`` (a store's messages, such as "External changes detected", may
	come first)."""
	seen = []

	def read():
		for line in iter(child.stdout.readline, b''):
			seen.append(line.decode().strip())
			if seen[-1] == word:
				return
	reader = threading.Thread(target=read)
	reader.daemon = True
	reader.start()
	reader.join(timeout)
	if not seen or seen[-1] != word:
		child.kill()
		raise AssertionError('child said {!r}, not {!r}: {}'.format(seen, word, child.stderr.read().decode()[-2000:]))


def _kill(*children):
	for child in children:
		if child is not None and child.poll() is None:
			child.kill()
		if child is not None:
			child.wait()


OTHER = r'''
import errno, fcntl, struct, sys
p, how = sys.argv[1], sys.argv[2]
f = open(p, 'r+b')
try:
	if how == 'lockf':
		fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
	elif how == 'flock':
		fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
	elif how == 'flock-sh':
		fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
	else:
		kind, start, length = {'ofdw': (fcntl.F_WRLCK, 0, 0), 'ofdw1': (fcntl.F_WRLCK, 1, 1),
							   'ofdr0': (fcntl.F_RDLCK, 0, 1), 'ofdw2': (fcntl.F_WRLCK, 2, 1),
							   'ofdr2': (fcntl.F_RDLCK, 2, 1)}[how]
		fcntl.fcntl(f.fileno(), 37, struct.pack('@hhqqi', kind, 0, start, length, 0) + b'\0' * 8)
	print('free')
except OSError as e:
	print('busy' if e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK) else 'error %d' % e.errno)
'''


def _other(path, how):
	"""Whether another process can take the lock ``how`` on ``path`` at once: 'free' or 'busy'."""
	out = subprocess.check_output([sys.executable, '-c', OTHER, path, how])
	return out.decode().strip()


#: A child holding a lock on ARGS[0] until ARGS[0] + '.release' exists. ARGS[1]: 'native' (T._lockFile, its default
#: mode), 'read' (T._readLock), 'lockf' (3.39), 'ofdw' (a whole-file open file description write lock, 4.9 to 5.2).
HOLDER = r'''
p, how = ARGS[0], ARGS[1]
f = open(p, 'r+b')
if how == 'native':
	T._lockFile(f)
elif how == 'read':
	cm = T._readLock(p)
	cm.__enter__()
elif how == 'lockf':
	fcntl.lockf(f, fcntl.LOCK_EX)
elif how == 'ofdw':
	ofd(f, fcntl.F_WRLCK, 0, 0)
say('held')
released(p + '.release')
'''


def _hold(path, how, kind='-'):
	child = _child(HOLDER, path, how, kind=kind)
	_expect(child, 'held')
	return child


def _release(path):
	open(path + '.release', 'w').close()


def _done_within(thread, seconds):
	thread.join(seconds)
	return not thread.is_alive()


@pytest.fixture(params=KINDS)
def kind(request, monkeypatch):
	"""The lock kind this test runs under (forced; children get it too)."""
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', request.param, raising=False)
	return request.param


@pytest.fixture(autouse=True)
def registry_swept():
	"""After every test, no descriptor is left registered as locked."""
	held = getattr(TSVZ, '_HELD', None) or {}
	for fd, entry in list(held.items()):
		if entry[3]() is None:  # (left by a test of TSVZ_test.py in this process, whose program closes its locked file itself: harmless, but it is not this test's)
			held.pop(fd, None)
	yield
	held = getattr(TSVZ, '_HELD', None)
	if held:
		leftover = dict(held)
		held.clear()
		raise AssertionError('descriptors left registered as locked: {}'.format(leftover))


def _here():
	"""This thread's set of the files it holds a TSVZ lock on (5.3)."""
	return TSVZ._heldHere()


# ---------------------------------------------------------------------------
# The lock layer
# ---------------------------------------------------------------------------
@linux_only
def test_lock_modes_take_their_byte_ranges(tmp_path, monkeypatch):
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'ofd', raising=False)
	p = _tsv(tmp_path, 3)
	with open(p, 'r+b') as f:
		assert TSVZ._lockFile(f, TSVZ._APPEND)
		assert [_other(p, h) for h in ('ofdr0', 'ofdr2', 'ofdw1', 'lockf', 'ofdw')] == ['free', 'free', 'busy', 'busy', 'busy']
		TSVZ._unlockFile(f)
		assert TSVZ._lockFile(f, TSVZ._REWRITE)
		assert [_other(p, h) for h in ('ofdr0', 'ofdr2', 'ofdw1', 'lockf')] == ['busy', 'busy', 'busy', 'busy']
		TSVZ._unlockFile(f)
	with open(p, 'rb') as r:
		assert TSVZ._lockFile(r, TSVZ._READ)
		assert [_other(p, h) for h in ('ofdr0', 'ofdw1', 'ofdw2', 'ofdw', 'lockf')] == ['free', 'free', 'free', 'busy', 'busy']
		TSVZ._unlockFile(r)
	assert [_other(p, h) for h in ('ofdr0', 'ofdw1', 'ofdw2', 'ofdw', 'lockf', 'flock')] == ['free'] * 6


@linux_only
def test_a_refused_open_file_description_lock_falls_back_to_lockf_for_writers_and_no_lock_for_reads(tmp_path, monkeypatch):
	import fcntl
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'ofd', raising=False)
	p = _tsv(tmp_path, 3)
	real = fcntl.fcntl

	def refusing(fd, cmd, arg=0):
		if cmd in TSVZ._OFD_COMMANDS:
			raise OSError(errno.EINVAL, 'Invalid argument')  # a kernel before 3.15, or a file system without them
		return real(fd, cmd, arg)
	monkeypatch.setattr(fcntl, 'fcntl', refusing)
	with open(p, 'r+b') as f:
		assert TSVZ._lockFile(f, TSVZ._APPEND)
		assert TSVZ._HELD[f.fileno()][0] == 'lockf'
		assert _other(p, 'lockf') == 'busy'
		TSVZ._unlockFile(f)
		assert _other(p, 'lockf') == 'free'
	with open(p, 'rb') as r:
		assert TSVZ._lockFile(r, TSVZ._READ) is False
		assert r.fileno() not in TSVZ._HELD and not _here()
	with TSVZ._readLock(p):
		assert not TSVZ._HELD
	assert TSVZ.readTabularFile(p, header='id\tv')['k0002'] == ['k0002', 'value-k0002']


def test_the_registry_holds_a_descriptor_only_while_it_is_locked(tmp_path, monkeypatch, kind):
	import fcntl
	p = _tsv(tmp_path, 3)
	with open(p, 'r+b') as f:
		for mode in (TSVZ._APPEND, TSVZ._REWRITE):
			assert TSVZ._lockFile(f, mode)
			assert TSVZ._HELD[f.fileno()][0] == kind and _here()
			TSVZ._unlockFile(f)
			assert f.fileno() not in TSVZ._HELD and not _here()

		def failing(*args, **kwargs):
			raise OSError(errno.ENOLCK, 'No locks available')  # NFS without a lock daemon
		monkeypatch.setattr(fcntl, 'fcntl' if kind == 'ofd' else 'flock', failing)
		with pytest.raises(OSError):
			TSVZ._lockFile(f, TSVZ._REWRITE)
		assert not TSVZ._HELD and not _here()
		assert TSVZ._lockFile(f, TSVZ._READ) is False  # a read never fails because the lock did
		assert not TSVZ._HELD and not _here()


@pytest.mark.parametrize('name', ['ENOTSUP', 'EOPNOTSUPP', 'EINVAL'])
def test_flock_kind_refused_falls_back_to_lockf_for_writers_and_no_lock_for_reads(tmp_path, monkeypatch, name):
	import fcntl
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'flock', raising=False)
	p = _tsv(tmp_path, 3)

	def refusing(*args, **kwargs):
		raise OSError(getattr(errno, name), name)
	monkeypatch.setattr(fcntl, 'flock', refusing)
	with open(p, 'r+b') as f:
		assert TSVZ._lockFile(f, TSVZ._APPEND)
		assert TSVZ._HELD[f.fileno()][0] == 'lockf'
		assert _other(p, 'lockf') == 'busy'
		TSVZ._unlockFile(f)
		assert _other(p, 'lockf') == 'free'
	with open(p, 'rb') as r:
		assert TSVZ._lockFile(r, TSVZ._READ) is False
		assert not TSVZ._HELD
	assert len(TSVZ.readTabularFile(p, header='id\tv')) == 3


def test_flock_kind_reads_share_and_writes_exclude(tmp_path, monkeypatch):
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'flock', raising=False)
	p = _tsv(tmp_path, 3)
	with open(p, 'rb') as r:
		assert TSVZ._lockFile(r, TSVZ._READ)
		assert [_other(p, 'flock-sh'), _other(p, 'flock')] == ['free', 'busy']
		TSVZ._unlockFile(r)
	f, g = open(p, 'r+b'), open(p, 'r+b')
	try:
		assert TSVZ._lockFile(f, TSVZ._APPEND)
		assert _other(p, 'flock-sh') == 'busy'
		second = threading.Thread(target=TSVZ._lockFile, args=(g,), kwargs={'mode': TSVZ._APPEND})
		second.start()
		assert not _done_within(second, 0.5), 'two threads of one process held the write lock at once'
		TSVZ._unlockFile(f)
		assert _done_within(second, 5)
		assert _other(p, 'flock') == 'busy'
		TSVZ._unlockFile(g)
		assert _other(p, 'flock') == 'free'
	finally:
		f.close()
		g.close()


SAME_THREAD = r'''
p = ARGS[0]
f = open(p, 'r+b')
T._lockFile(f, T._REWRITE)
start = time.monotonic()
with T._readLock(p):
	inside = len(T._HELD)
say('own %s %d' % ('fast' if time.monotonic() - start < 2 else 'slow', inside))
done = []
def other():
	with T._readLock(p):
		done.append(time.monotonic())
t = threading.Thread(target=other)
t.start()
t.join(0.5)
say('other ' + ('waits' if t.is_alive() else 'went through'))
T._unlockFile(f)
t.join(5)
say('other ' + ('done' if done else 'stuck'))
'''


def test_a_thread_holding_a_write_lock_reads_its_file_without_waiting(tmp_path, kind):
	p = _tsv(tmp_path, 3)
	child = _child(SAME_THREAD, p, kind=kind)
	try:
		out, err = child.communicate(timeout=10)
	finally:
		_kill(child)
	assert out.decode().split('\n')[:3] == ['own fast 1', 'other waits', 'other done'], err.decode()


def test_a_read_inside_a_read_in_one_thread_takes_no_second_lock(tmp_path, kind):
	p = _tsv(tmp_path, 3)
	with TSVZ._readLock(p):
		assert len(TSVZ._HELD) == 1 and len(_here()) == 1
		with TSVZ._readLock(p):
			assert len(TSVZ._HELD) == 1
		assert len(TSVZ._HELD) == 1 and len(_here()) == 1
	assert not TSVZ._HELD and not _here()


def test_a_file_closed_without_an_unlock_does_not_stop_later_reads_from_locking(tmp_path, kind):
	# Closing a locked file lets go of its lock: this thread's later reads of the file lock again.
	p = _tsv(tmp_path, 3)
	f = open(p, 'r+b')
	TSVZ._lockFile(f)
	fd = f.fileno()
	f.close()  # (a get_file_obj() never released, a Ctrl-C between the lock and its try)
	try:
		assert not _here()
		with TSVZ._readLock(p) as r:
			assert r.fileno() in TSVZ._HELD
			assert _other(p, 'ofdw' if kind == 'ofd' else 'flock') == 'busy'
	finally:
		TSVZ._HELD.pop(fd, None)


def test_a_keyboardinterrupt_inside_a_read_lock_leaves_nothing_registered(tmp_path, kind):
	p = _tsv(tmp_path, 3)
	with pytest.raises(KeyboardInterrupt):
		with TSVZ._readLock(p):
			assert TSVZ._HELD
			raise KeyboardInterrupt
	assert not TSVZ._HELD and not _here()
	assert _other(p, 'ofdw' if kind == 'ofd' else 'flock') == 'free'


@needs_fork_hook
@pytest.mark.filterwarnings('ignore::DeprecationWarning')  # fork() in a process with threads: here on purpose
@pytest.mark.parametrize('mode', ['READ', 'REWRITE'])
def test_a_forked_child_does_not_keep_a_lock_its_parent_held(tmp_path, mode, kind):
	# The child shares the locked open file description. 5.2: its unlock of the inherited descriptor (a copy of the
	# holder's release, a finalizer) dropped the parent's lock while the parent still held it, and a close of it
	# without an unlock kept the lock after the parent let go. 5.3 points it at /dev/null in the child.
	p = _tsv(tmp_path, 3)
	held, release = threading.Event(), threading.Event()
	box = {}
	how = 'ofdw' if kind == 'ofd' else 'flock'

	def holder():
		if mode == 'READ':
			with TSVZ._readLock(p) as f:
				box['f'] = f
				held.set()
				release.wait(20)
		else:
			with open(p, 'r+b') as f:
				TSVZ._lockFile(f)
				box['f'] = f
				held.set()
				release.wait(20)
				TSVZ._unlockFile(f)
	t = threading.Thread(target=holder)
	t.start()
	assert held.wait(10)
	pid = os.fork()
	if pid == 0:
		try:
			TSVZ._unlockFile(box['f'])
			open(p + '.unlocked', 'w').close()
			time.sleep(3)
		finally:
			os._exit(0)
	try:
		end = time.monotonic() + 120
		while not os.path.exists(p + '.unlocked') and time.monotonic() < end:
			time.sleep(0.01)
		assert _other(p, how) == 'busy', "the forked child's unlock dropped the parent's lock"
		release.set()
		t.join(10)
		assert _other(p, how) == 'free', 'the forked child kept the lock'
		assert os.waitpid(pid, os.WNOHANG) == (0, 0)  # (the child was still running)
	finally:
		release.set()
		os.waitpid(pid, 0)


# ---------------------------------------------------------------------------
# Writers take APPEND or REWRITE; older locks
# ---------------------------------------------------------------------------
#: A child holding a raw shared lock, as a 5.3 reader does: ARGS[0] the file, ARGS[1] 'ofdr0' or 'flock-sh'.
READER = r'''
p, how = ARGS[0], ARGS[1]
f = open(p, 'rb')
if how == 'ofdr0':
	ofd(f, fcntl.F_RDLCK, 0, 1)
else:
	fcntl.flock(f, fcntl.LOCK_SH)
say('held')
released(p + '.release')
'''


def test_an_append_goes_through_while_another_process_reads_and_a_rewrite_waits(tmp_path, kind):
	p = _tsv(tmp_path, 20)
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	reader = _child(READER, p, 'ofdr0' if kind == 'ofd' else 'flock-sh')
	try:
		_expect(reader, 'held')
		append = threading.Thread(target=TSVZ.appendTabularFile, args=(p, ['k9999', 'x']), kwargs={'header': 'id\tv'})
		append.start()
		if kind == 'ofd':
			assert _done_within(append, 2), 'an append waited for a reader'
		else:
			assert not _done_within(append, 0.5), 'flock: an append waits for readers'
		rewrite = threading.Thread(target=t.hardMapToFile)
		rewrite.start()
		assert not _done_within(rewrite, 0.5), 'a rewrite went on while another process read the file'
		_release(p)
		assert _done_within(rewrite, 5) and _done_within(append, 5)
	finally:
		_kill(reader)
		t.close()


def test_older_lockf_writers_and_tsvz_locks_exclude_each_other(tmp_path):
	# Design T6, and the macOS check of design 4.6: 3.39's whole-file lockf and every 5.3 mode exclude each other.
	p = _tsv(tmp_path, 20)
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	holder = _hold(p, 'lockf')
	try:
		def read():
			with TSVZ._readLock(p):
				pass
		threads = [threading.Thread(target=TSVZ.appendTabularFile, args=(p, ['k9999', 'x']), kwargs={'header': 'id\tv'}),
				   threading.Thread(target=t.hardMapToFile), threading.Thread(target=read)]
		for thread in threads:
			thread.start()
		time.sleep(0.5)
		assert [thread.is_alive() for thread in threads] == [True, True, True], 'went on under a lockf writer'
		_release(p)
		assert all(_done_within(thread, 5) for thread in threads)
	finally:
		_kill(holder)
		t.close()
	with open(p, 'r+b') as f:
		for mode in (TSVZ._APPEND, TSVZ._REWRITE):
			assert TSVZ._lockFile(f, mode=mode)
			assert _other(p, 'lockf') == 'busy'
			TSVZ._unlockFile(f)
	assert _other(p, 'lockf') == 'free'


# ---------------------------------------------------------------------------
# Entry 1: a delete during another process's rewrite lands
# ---------------------------------------------------------------------------
#: A child that rewrites ARGS[0] under a lock (ARGS[1]: 'lockf', 3.39; 'ofdw', 4.9 to 5.2; 'native', 5.3's own):
#: it empties the file, writes 500 of its 1000 rows, says 'half', and writes the rest once released.
REWRITER = r'''
p, how = ARGS[0], ARGS[1]
rows = [('k%04d\tvalue-k%04d\n' % (i, i)).encode() for i in range(1000)]
f = open(p, 'r+b')
if how == 'lockf':
	fcntl.lockf(f, fcntl.LOCK_EX)
elif how == 'ofdw':
	ofd(f, fcntl.F_WRLCK, 0, 0)
else:
	T._lockFile(f)
f.truncate(0)
f.write(b'id\tv\n' + b''.join(rows[:500]))
f.flush()
say('half')
released(p + '.release')
f.write(b''.join(rows[500:]))
f.flush()
os.fsync(f.fileno())
if how == 'native':
	T._unlockFile(f)
f.close()
'''

#: A child whose TSVZed pauses in the middle of a whole rewrite, its text there twice (from 5.31; it was half way through one), after
#: k0001 was deleted and set again, which moves it to the end of the file.
STORE_REWRITER = r'''
p = ARGS[0]
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
real = T._fsync
def paused(fd):
	real(fd)
	T._fsync = real
	say('half')
	released(p + '.release')
t.memoryOnly = True  # nothing queued: the rewrite writes the moved key
del t['k0001']
t['k0001'] = ['k0001', 'value-k0001']
t.memoryOnly = False
T._fsync = paused
t.hardMapToFile()
t.close()
'''

WRITERS = ['lockf', 'ofdw', 'native']


def _skipUnexcluded(kind, writer):
	if writer == 'ofdw' and not LINUX:
		pytest.skip('open file description locks are Linux-only')
	if kind == 'flock' and LINUX and writer != 'native':
		pytest.skip('flock and POSIX locks do not exclude each other on Linux (why Linux keeps OFD locks)')


def _deleteDuring(tmp_path, kind, code, args, victim, superseded=False):
	p = _tsv(tmp_path)
	if superseded:  # (5.5: a TSVZed rewrite of such a file compacts it, then appends what memory adds)
		with open(p, 'ab') as f:
			f.write(b'k0002\tagain\nk0003\tagain\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	assert len(t) == 1000
	child = _child(code, p, *args, kind=kind)
	try:
		_expect(child, 'half')
		time.sleep(1)  # the store's background read meets the rewrite now
		assert victim in t, 'key missing during the rewrite'
		del t[victim]
		_release(p)
		assert child.wait(20) == 0, child.stderr.read().decode()
		t.commitAppendToFile()
		assert victim not in t
		assert victim not in TSVZ.readTabularFile(p, header='id\tv', strict=False), 'delete lost'
	finally:
		_kill(child)
		t.close()


@pytest.mark.parametrize('writer', WRITERS)
def test_a_delete_during_another_process_locked_rewrite_lands(tmp_path, kind, writer):
	_skipUnexcluded(kind, writer)
	_deleteDuring(tmp_path, kind, REWRITER, [writer], 'k0900')


@pytest.mark.parametrize('superseded', [False, True], ids=['plain', 'superseded-lines'])
def test_a_delete_during_another_tsvzed_whole_rewrite_lands(tmp_path, kind, superseded):
	_deleteDuring(tmp_path, kind, STORE_REWRITER, [], 'k0001', superseded)


# ---------------------------------------------------------------------------
# One-shot reads
# ---------------------------------------------------------------------------
CLI = r'''
sys.exit(T._cliMain(ARGS))
'''


@pytest.mark.parametrize('writer', WRITERS)
def test_one_shot_reads_wait_out_another_process_locked_rewrite(tmp_path, kind, writer):
	_skipUnexcluded(kind, writer)
	p = _tsv(tmp_path)
	child = _child(REWRITER, p, writer, kind=kind)
	cli = None
	results = {}
	try:
		_expect(child, 'half')
		read = threading.Thread(target=lambda: results.update(read=TSVZ.readTabularFile(p, header='id\tv', strict=False)))
		store = threading.Thread(target=lambda: results.update(
			store=TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)))
		read.start()
		store.start()
		cli = _child(CLI, 'get', p, 'k0900', kind=kind)
		time.sleep(1)
		assert read.is_alive() and store.is_alive() and cli.poll() is None, 'a read went on during the rewrite'
		_release(p)
		assert _done_within(read, 10) and _done_within(store, 10)
		out, err = cli.communicate(timeout=20)
		assert child.wait(20) == 0
		assert len(results['read']) == 1000 and 'k0900' in results['read']
		assert len(results['store']) == 1000
		assert b'value-k0900' in out, err
	finally:
		_kill(child, cli)
		if 'store' in results:
			results['store'].close()


GET_FILE_OBJ = r'''
p = ARGS[0]
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
f = t.get_file_obj('r+b')
say('read %d' % len(T.readTabularFile(p, header='id\tv')))
t.release_file_obj(f)
t.close()
'''


def test_a_get_file_obj_holder_reads_its_file_with_readtabularfile(tmp_path, kind):
	# Design T4: the same-thread rule. Without it the read would wait for the thread's own lock, for ever.
	p = _tsv(tmp_path, 20)
	child = _child(GET_FILE_OBJ, p, kind=kind)
	try:
		out, err = child.communicate(timeout=10)
	finally:
		_kill(child)
	assert out.decode().strip() == 'read 20', err.decode()


@pytest.mark.parametrize('mode', ['rb', 'r'])
@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz', 'tsv.bz2', 'tsv.xz', 'tsvz', 'tsvz.gz'])
def test_get_file_obj_for_reading_holds_a_readers_lock(tmp_path, capsys, suffix, mode, kind):
	# It asked for an exclusive lock, which Linux gives no descriptor that is open for reading: None, for every store, from 5.0
	# on. With flock it kept other readers out.
	p, rows = str(tmp_path / ('s.' + suffix)), b'a\tA\nb\tB\n'
	with open(p, 'wb') as f:
		f.write(TSVZ._compressBytes(TSVZ._fileCodec(p), rows) if TSVZ._fileCodec(p) else rows)
	t = TSVZ.TSVZed(p, append_check_delay=60)
	f = t.get_file_obj(mode)
	assert f is not None, capsys.readouterr().out
	assert f.read() == (rows if 'b' in mode else rows.decode())
	reads, appends, rewrites = ('ofdr0', 'ofdw1', 'ofdw') if kind == 'ofd' else ('flock-sh', 'flock', 'flock')
	assert (_other(p, reads), _other(p, appends), _other(p, rewrites)) == ('free', 'free' if kind == 'ofd' else 'busy', 'busy')
	t.release_file_obj(f)
	assert _other(p, rewrites) == 'free' and f.closed and not t.writeLock.locked()
	t['c'] = ['c', 'C']
	t.close()
	assert list(TSVZ.readTabularFile(p, verbose=False)) == ['a', 'b', 'c']


def test_a_reader_waiting_on_a_writer_is_released_when_it_unlocks(tmp_path, kind):
	# H1
	p = _tsv(tmp_path, 20)
	holder = _hold(p, 'native', kind=kind)
	try:
		results = []
		read = threading.Thread(target=lambda: results.append(TSVZ.readTabularFile(p, header='id\tv')))
		read.start()
		assert not _done_within(read, 0.5), 'a read went on while another process held the write lock'
		_release(p)
		assert _done_within(read, 5)
		assert len(results[0]) == 20
	finally:
		_kill(holder)


READ_LIBRARY = r'''
say('reading')
T.readTabularFile(ARGS[0], header='id\tv')
say('done')
'''


@pytest.mark.parametrize('how', ['library', 'cli'])
def test_ctrl_c_ends_a_read_waiting_on_another_process(tmp_path, kind, how):
	# H2
	p = _tsv(tmp_path, 20)
	holder = _hold(p, 'native', kind=kind)
	reader = None
	try:
		if how == 'library':
			reader = _child(READ_LIBRARY, p, kind=kind)
		else:
			reader = _child("say('reading')\n" + CLI, 'read', p, kind=kind)
		_expect(reader, 'reading')
		time.sleep(0.5)
		assert reader.poll() is None, 'the read did not wait'
		reader.send_signal(signal.SIGINT)
		out, err = reader.communicate(timeout=120)
		assert reader.returncode != 0
		if how == 'library':
			assert b'KeyboardInterrupt' in err, err
		assert _other(p, 'ofdw' if kind == 'ofd' else 'flock') == 'busy', 'the holder lost its lock'
	finally:
		_release(p)
		_kill(reader)
		if holder.poll() is None:
			holder.wait(10)
		_kill(holder)
	assert _other(p, 'ofdw' if kind == 'ofd' else 'flock') == 'free', 'the interrupted read left a lock behind'


# ---------------------------------------------------------------------------
# The tsvz serve handler
# ---------------------------------------------------------------------------
def test_a_handler_pop_during_another_process_locked_rewrite_returns_and_deletes_the_row(tmp_path, kind):
	p = _tsv(tmp_path)
	handle = TSVZ._ServeHandle(p)
	handle.lock()
	handle.start(TSVZ._ServeStore(p, create=True))
	serving = threading.Thread(target=handle.serve)
	serving.start()
	child = None
	try:
		with TSVZ.TSVZClient(p) as c:
			assert c.get('k0900') == ['k0900', 'value-k0900']
			child = _child(REWRITER, p, 'native', kind=kind)
			_expect(child, 'half')
			results = []
			pop = threading.Thread(target=lambda: results.append(c.pop('k0900', None)))
			pop.start()
			assert not _done_within(pop, 1), 'the handler answered during the rewrite'
			_release(p)
			assert _done_within(pop, 10)
			assert child.wait(20) == 0
		assert results == [['k0900', 'value-k0900']]
	finally:
		_kill(child)
		handle.stop()
		serving.join(10)
		handle.close()
	assert 'k0900' not in TSVZ.readTabularFile(p, header='id\tv', strict=False)


# ---------------------------------------------------------------------------
# Hangs and starvation
# ---------------------------------------------------------------------------
STORE = r'''
import atexit, signal
p, queued = ARGS[0], ARGS[1] == 'queued'
if queued:
	t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	say('open')
	released(p + '.go')
	t['new'] = ['new', 'N']
	atexit.register(say, 'exiting')  # (runs before TSVZ's own: the last registered runs first)
	say('closing')
	t.close()
else:
	say('opening')
	t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
say('done')
'''


def test_ctrl_c_in_a_store_waiting_on_another_process_lets_the_program_exit(tmp_path, kind):
	# H3: one Ctrl-C ends a program whose store waits in its load for another process's rewrite.
	p = _tsv(tmp_path, 20)
	holder = _hold(p, 'native', kind=kind)
	store = None
	try:
		store = _child(STORE, p, 'load', kind=kind)
		_expect(store, 'opening')
		time.sleep(0.5)
		assert store.poll() is None, 'the load did not wait'
		store.send_signal(signal.SIGINT)
		try:
			out, err = store.communicate(timeout=120)
		except subprocess.TimeoutExpired:
			raise AssertionError('one Ctrl-C did not end the program')
		assert store.returncode != 0 and b'done' not in out
		assert _other(p, 'ofdw' if kind == 'ofd' else 'flock') == 'busy'
	finally:
		_release(p)
		_kill(store, holder)


#: A .tsvz TSVZed whose load, on its writer thread, takes a minute (a 1.5M-row store takes 6 s; this one is made slow).
SLOW_SPEC_LOAD = r'''
p = ARGS[0]
signal = __import__('signal')
signal.signal(signal.SIGINT, signal.default_int_handler)
real = T.TSVZed._specReload
def slow(self):
	say('loading')
	time.sleep(60)
	return real(self)
T.TSVZed._specReload = slow
T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
say('done')
'''


def test_ctrl_c_during_a_tsvz_load_ends_the_program_at_once(tmp_path):
	# 5.13 moved a .tsvz store's load to its writer thread, where a Ctrl-C stops only the wait; the exit then waited for the
	# whole load as for a write (6.45 s after one Ctrl-C on a 1.5M-row store, where 5.12 ended in 0.17 s; ending it sooner took
	# three, the second saying a write was being finished). A load writes nothing, so the exit lets go of the store.
	p = str(tmp_path / 'f.tsvz')
	store = _child(SLOW_SPEC_LOAD, p, env=dict(os.environ, PYTHONUNBUFFERED='1'))
	try:
		_expect(store, 'loading')
		store.send_signal(signal.SIGINT)
		try:
			# 20 s: the exit takes well under a second; the 60 s load is what a program that waits for it takes.
			out, err = store.communicate(timeout=20)
		except subprocess.TimeoutExpired:
			raise AssertionError('one Ctrl-C did not end the program during a .tsvz load')
		assert store.returncode != 0 and b'done' not in out
		assert b'being finished' not in err, err
	finally:
		_kill(store)


def test_a_tsvz_commit_notes_its_write_so_the_exit_never_lets_go_of_one_under_way(tmp_path):
	# The writer thread's own tick commits inline, with no job: without a note of the write (_startWrite) its commit, the
	# queue already taken, looked like nothing to write, and the exit let go of the store in the middle of its append.
	t = TSVZ.TSVZed(str(tmp_path / 'f.tsvz'), header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	try:
		seen = []
		real = t._specCommitLocked
		t._specCommitLocked = lambda: seen.append((threading.current_thread() is threading.main_thread(), t._writing)) or real()
		t['a'] = ['a', '1']
		t._specCommit()  # (what the writer thread's tick calls, called here)
		assert (True, 1) in seen  # noted while it wrote (the exit waits for it)
	finally:
		t._finish()


def test_a_tsvz_store_the_exit_let_go_of_writes_only_what_another_thread_asks_for(tmp_path):
	p = str(tmp_path / 'f.tsvz')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	try:
		t['a'] = ['a', '1']
		t.commitAppendToFile()
		before = open(p, 'rb').read()
		assert t._atExit() is None and t._letGo  # nothing to write (a load is no write): let go of, as a legacy store is
		assert not t._workerRuns()  # every write now runs in the thread that asks for it
		assert t._workerDone.wait(10)  # the writer thread ended, writing nothing
		t['late'] = ['late', 'L']
		results = []
		unattended = threading.Thread(target=lambda: results.append(t._specCommit()))
		t.appendThread, real = unattended, t.appendThread
		unattended.start()
		unattended.join()
		t.appendThread = real
		assert results == [t] and open(p, 'rb').read() == before  # the writer thread starts no write of its own
		t.commitAppendToFile()  # this thread's: written
		assert TSVZ.readTabularFile(p, header='id\tv')['late'] == ['late', 'L']
	finally:
		t._finish()


def test_a_tsvz_store_with_a_row_queued_is_not_let_go_of_by_the_exit(tmp_path):
	p = str(tmp_path / 'f.tsvz')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	try:
		t['a'] = ['a', '1']
		t._atExit()
		assert not t._letGo  # a row is queued: the exit waits for the writer thread, which writes it
		assert TSVZ.readTabularFile(p, header='id\tv')['a'] == ['a', '1']
	finally:
		t._finish()


def test_ctrl_c_at_close_of_a_store_with_a_queued_row_ends_after_three(tmp_path, kind):
	# The store has a row to write and waits for another process's lock. A Ctrl-C stops close()'s wait; at exit the
	# write in progress is waited for again, a Ctrl-C there says it is being finished, and the next abandons it: three
	# in all (as in 5.2, where the wait was for another writer only; documented here, not a new rule). 5.2 on Python
	# 3.9 to 3.12 ended at one: a Ctrl-C in Thread.join() marks the thread as stopped while it runs, so the exit did not
	# wait for it and dropped the row.
	p = _tsv(tmp_path, 20)
	# (unbuffered: before 3.9 stderr into a pipe holds its text until the exit, and the test goes by it)
	store = _child(STORE, p, 'queued', kind=kind, env=dict(os.environ, PYTHONUNBUFFERED='1'))
	holder = None
	try:
		_expect(store, 'open')
		holder = _hold(p, 'native', kind=kind)
		open(p + '.go', 'w').close()
		_expect(store, 'closing')
		seen = []

		def read():
			for line in iter(store.stderr.readline, b''):
				seen.append(line)
		reader = threading.Thread(target=read)
		reader.daemon = True
		reader.start()
		# Each Ctrl-C goes in once the last one has shown: a second sent before the first is taken would be lost.
		time.sleep(0.5)
		store.send_signal(signal.SIGINT)
		_expect(store, 'exiting')
		time.sleep(0.5)
		assert store.poll() is None, b''.join(seen)
		store.send_signal(signal.SIGINT)
		deadline = time.monotonic() + 120
		while time.monotonic() < deadline and not any(b'being finished' in line for line in seen):
			time.sleep(0.02)
		assert any(b'being finished' in line for line in seen), b''.join(seen)
		time.sleep(0.5)
		assert store.poll() is None, b''.join(seen)
		store.send_signal(signal.SIGINT)
		try:
			store.wait(120)
		except subprocess.TimeoutExpired:
			raise AssertionError('three Ctrl-Cs did not end the program')
	finally:
		_release(p)
		_kill(store, holder)


EXIT_QUEUED = r'''
p = ARGS[0]
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
say('open')
released(p + '.go')
t['new'] = ['new', 'N']
say('exiting')
'''


def test_ctrl_c_at_exit_of_a_store_with_a_queued_row_keeps_waiting_and_writes_it(tmp_path, kind):
	# At exit a first Ctrl-C says the write is being finished and keeps waiting: the row is written once the other
	# process lets go. 5.2 on Python 3.9 to 3.12 ended there and dropped the row (Thread.join()'s Ctrl-C quirk).
	p = _tsv(tmp_path, 20)
	store = _child(EXIT_QUEUED, p, kind=kind)
	holder = None
	try:
		_expect(store, 'open')
		holder = _hold(p, 'native', kind=kind)
		open(p + '.go', 'w').close()
		_expect(store, 'exiting')
		# 0.7 s: the exit is waiting for the writer thread by then (it starts within milliseconds of "exiting"), and 0.7 s is
		# 7 of that wait's 0.1 s steps: the Ctrl-C lands as the main thread runs Python code between two of them, where
		# 5.12's threading.Event could be left holding its lock (the exit then hung, about 1 run in 250 on 3.6). On purpose:
		# a Ctrl-C off the step boundary would hide such a bug, not fix it.
		time.sleep(0.7)
		store.send_signal(signal.SIGINT)
		time.sleep(1.5)  # an exit the Ctrl-C ended is gone in milliseconds; 1.5 s allows for a loaded host
		assert store.poll() is None, 'the exit did not wait for the queued row'
		_release(p)
		out, err = store.communicate(timeout=20)  # the write and the exit take well under 1 s: only a hang takes 20 s
		assert b'being finished' in err, err
	finally:
		_release(p)
		_kill(store, holder)
	assert TSVZ.readTabularFile(p, header='id\tv').get('new') == ['new', 'N']


EXIT_REWRITE = r'''
p = ARGS[0]
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
say('open')
released(p + '.go')
say('rewriting')
t.hardMapToFile()
'''


def test_ctrl_c_while_an_explicit_rewrite_waits_for_another_process_finishes_it_at_exit(tmp_path, kind):
	# The exit used to let go of a store whose hardMapToFile() waited for another process's lock (nothing was queued
	# or dirty yet): when the lock came free during the rest of the exit, the thread began the rewrite and was cut as
	# the interpreter ended, leaving a compressed file unreadable. Now the exit waits for the job.
	p = str(tmp_path / 'f.tsv.gz')
	with TSVZ.openFileAsCompressed(p, 'wb') as f:
		f.write(b'id\tv\n' + b''.join(('k%04d\tvalue-k%04d\n' % (i, i)).encode() for i in range(20000)))
	store = _child(EXIT_REWRITE, p, kind=kind)
	holder = None
	try:
		_expect(store, 'open')
		holder = _hold(p, 'native', kind=kind)
		open(p + '.go', 'w').close()
		_expect(store, 'rewriting')
		time.sleep(0.7)
		store.send_signal(signal.SIGINT)
		time.sleep(1)
		assert store.poll() is None, 'the exit let go of a store whose rewrite was waiting'
		_release(p)
		out, err = store.communicate(timeout=30)
	finally:
		_release(p)
		_kill(store, holder)
	rows = TSVZ.readTabularFile(p, header='id\tv', strict=False)
	assert len(rows) == 20000, err


def test_a_store_the_exit_let_go_of_writes_only_what_another_thread_asks_for(tmp_path):
	p = _tsv(tmp_path, 20)
	before = open(p, 'rb').read()
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	try:
		assert t._atExit() is None and t._letGo  # nothing to write: let go of
		assert not t._workerRuns()  # every write now runs in the thread that asks for it
		assert t._workerDone.wait(10)  # the writer thread ended, writing nothing
		t.appendQueue.append(['late', 'L'])
		results = []
		unattended = threading.Thread(target=lambda: results.append(t._startWrite()))
		t.appendThread, real = unattended, t.appendThread
		unattended.start()
		unattended.join()
		t.appendThread = real
		assert results == [False]  # the writer thread starts no write of its own
		assert open(p, 'rb').read() == before
		t.commitAppendToFile()  # this thread's: written
		assert TSVZ.readTabularFile(p, header='id\tv')['late'] == ['late', 'L']
	finally:
		t._finish()


#: An exit handler registered before TSVZ is imported (a lazy import) runs after TSVZ's own exit hook.
LATE_ATEXIT = r'''
import atexit, sys
how, p, here = sys.argv[1], sys.argv[2], sys.argv[3]
STORE = []
def save():
	t = STORE[0]
	t['x'] = ['x', 'saved-at-exit']
	if how == 'commit':
		t.commitAppendToFile()
	elif how == 'hardmap':
		t.hardMapToFile()
	t.close()
atexit.register(save)
sys.path.insert(0, here)
import TSVZ as T
STORE.append(T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False))
'''


@pytest.mark.parametrize('how', ['commit', 'hardmap', 'close'])
def test_an_exit_handler_that_runs_after_tsvz_still_writes(tmp_path, how):
	p = _tsv(tmp_path, 20)
	subprocess.check_call([sys.executable, '-c', LATE_ATEXIT, how, p, HERE], timeout=60)
	assert TSVZ.readTabularFile(p, header='id\tv').get('x') == ['x', 'saved-at-exit']


#: A verbose store whose stdout nobody reads: its writer thread is stopped inside a print when the program ends.
PRINT_AT_EXIT = r"""
import os, sys, time
p, here = sys.argv[1], sys.argv[2]
sys.path.insert(0, here)
import TSVZ as T
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=True, append_check_delay=0.001)
os.write(2, b'open\n')
end = time.monotonic() + 60
while not os.path.exists(p + '.go') and time.monotonic() < end:
	time.sleep(0.01)
os.write(2, b'exiting\n')
"""


@linux_only
def test_a_writer_thread_inside_a_print_at_exit_does_not_abort_the_program(tmp_path):
	import fcntl
	import termios
	import struct
	p = _tsv(tmp_path, 20)
	proc = subprocess.Popen([sys.executable, '-c', PRINT_AT_EXIT, p, HERE], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		fcntl.fcntl(proc.stdout.fileno(), 1031, 4096)  # F_SETPIPE_SZ
		assert proc.stderr.readline() == b'open\n'

		def held():
			return struct.unpack('i', fcntl.ioctl(proc.stdout.fileno(), termios.FIONREAD, b'\0' * 4))[0]
		end, n = time.monotonic() + 60, 0
		while held() < 3500 and time.monotonic() < end:  # (each change seen is a print: the pipe fills, and the next one stops in it)
			n += 1
			with open(p, 'ab') as f:
				f.write(b'n%d\t%d\n' % (n, n))
			time.sleep(0.002)
		assert held() >= 3500
		for _ in range(20):  # (the thread is past what the pipe still takes)
			n += 1
			with open(p, 'ab') as f:
				f.write(b'n%d\t%d\n' % (n, n))
			time.sleep(0.01)
		open(p + '.go', 'w').close()
		assert proc.stderr.readline() == b'exiting\n'
		time.sleep(0.5)  # (the interpreter's end comes while the print still waits for the pipe)
		out, err = proc.communicate(timeout=60)
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.communicate()
	assert proc.returncode == 0, err[-400:]
	assert b'Fatal Python error' not in err


@pytest.mark.parametrize('verbose', [False, True])
def test_a_neighbour_at_exit_aborts_nothing(tmp_path, verbose):
	# A program that ends beside an appender, 40 runs of the one the review's stress aborted 3% of.
	script = "import sys\nsys.path.insert(0, sys.argv[2])\nimport TSVZ as T\nT.TSVZed(sys.argv[1], header='id\\tv', rewrite_on_load=False, verbose=%r)\n" % verbose
	p = _tsv(tmp_path, 20)
	stop = threading.Event()

	def hammer():
		n = 0
		while not stop.is_set():
			n += 1
			with open(p, 'a') as f:
				f.write('n%d\t%d\n' % (n, n))
			time.sleep(0.002)
	thread = threading.Thread(target=hammer)
	thread.start()
	try:
		for _ in range(40):
			run = subprocess.Popen([sys.executable, '-c', script, p, HERE], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
			out, err = run.communicate(timeout=120)
			assert run.returncode == 0, err[-400:]
			assert verbose or not out
	finally:
		stop.set()
		thread.join()


#: A store with a queued row whose commit waits for another process's lock at exit; a later exit handler (registered
#: before TSVZ was imported) lets the other process go, after the second Ctrl-C abandoned the write.
ABANDONED = r'''
import atexit, os, sys, time
p, here, kind = sys.argv[1], sys.argv[2], sys.argv[3]
def later():
	open(p + '.release', 'w').close()
	time.sleep(1.5)  # the rest of the exit: the abandoned write must not start in it
atexit.register(later)
sys.path.insert(0, here)
import TSVZ as T
T._LOCK_KIND = kind
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
sys.stdout.write('open\n'); sys.stdout.flush()
while not os.path.exists(p + '.go'):
	time.sleep(0.01)
t['new'] = ['new', 'N']
sys.stdout.write('exiting\n'); sys.stdout.flush()
'''


def test_a_write_abandoned_at_exit_does_not_start_once_the_lock_comes_free(tmp_path, kind):
	p = _tsv(tmp_path, 20)
	before = open(p, 'rb').read()
	store = subprocess.Popen([sys.executable, '-c', ABANDONED, p, HERE, kind], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	holder = None
	try:
		_expect(store, 'open')
		holder = _hold(p, 'native', kind=kind)
		open(p + '.go', 'w').close()
		_expect(store, 'exiting')
		time.sleep(0.7)
		store.send_signal(signal.SIGINT)  # "is being finished"
		time.sleep(1)
		store.send_signal(signal.SIGINT)  # abandoned; the later handler then lets the holder go
		out, err = store.communicate(timeout=20)
		assert b'being finished' in err, err
		holder.wait(10)
	finally:
		_release(p)
		_kill(store, holder)
	assert open(p, 'rb').read() == before, 'the abandoned write started after the exit let go of it'


#: The same program for a .tsvz store (no header).
ABANDONED_SPEC = ABANDONED.replace("header='id\\tv', rewrite_on_load=False, ", "")


def test_a_tsvz_write_abandoned_at_exit_does_not_start_once_the_lock_comes_free(tmp_path, kind):
	# The same for a .tsvz store, whose commit appends to its active part.
	p = str(tmp_path / 's.tsvz')
	with open(p, 'wb') as f:
		f.write(b''.join(('k%04d\tvalue-k%04d\n' % (i, i)).encode() for i in range(20)))
	before = open(p, 'rb').read()
	assert ABANDONED_SPEC != ABANDONED
	store = subprocess.Popen([sys.executable, '-c', ABANDONED_SPEC, p, HERE, kind], stdout=subprocess.PIPE,
							 stderr=subprocess.PIPE)
	holder = None
	try:
		_expect(store, 'open')
		holder = _hold(p, 'native', kind=kind)
		open(p + '.go', 'w').close()
		_expect(store, 'exiting')
		time.sleep(0.7)
		store.send_signal(signal.SIGINT)
		time.sleep(1)
		store.send_signal(signal.SIGINT)
		out, err = store.communicate(timeout=20)
		assert b'being finished' in err, err
		holder.wait(10)
	finally:
		_release(p)
		_kill(store, holder)
	assert open(p, 'rb').read() == before, 'the abandoned write started after the exit let go of it'


def test_a_handler_reads_a_loose_file_and_compares_it_under_the_read_lock(tmp_path, monkeypatch, kind):
	p = _tsv(tmp_path, 20)
	seen = []

	def locked(name):
		real = getattr(TSVZ, name)

		def call(*args, **kwargs):
			seen.append((name, len(TSVZ._HELD)))
			return real(*args, **kwargs)
		monkeypatch.setattr(TSVZ, name, call)
	locked('_legacyReadLoop')
	locked('_readAfter')
	store = TSVZ._ServeStore(p, create=True)
	with open(p, 'ab') as f:
		f.write(b'theirs\t1\n')
	assert store.has('theirs', None)
	assert seen == [('_legacyReadLoop', 1), ('_readAfter', 1)]
	store.close()


def test_a_held_read_lock_makes_an_older_lockf_writer_wait(tmp_path):
	# Native kind: on macOS this is flock against 3.39 to 5.2's lockf (design 4.6).
	p = _tsv(tmp_path, 3)
	with TSVZ._readLock(p) as f:
		assert f is not None and TSVZ._HELD
		assert _other(p, 'lockf') == 'busy'
	assert _other(p, 'lockf') == 'free'


SETTER = r'''
p, seconds = ARGS[0], float(ARGS[1])
t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=0.001)
say('started')
end = time.monotonic() + seconds
i = 0
while time.monotonic() < end:
	t['s%d-%d' % (os.getpid(), i % 50)] = ['x', str(i)]
	i += 1
	time.sleep(0.001)
t.close()
'''


def test_a_rewrite_is_not_starved_by_two_appending_stores(tmp_path, kind):
	# Design T2: with B and C appending and reading all the time, A's rewrite still gets the file.
	p = str(tmp_path / 'big.tsv')
	with open(p, 'wb') as f:
		f.write(b'id\tv\n')
		row = b'\t' + b'v' * 200 + b'\n'
		f.write(b''.join(b'k%07d' % i + row for i in range(100000)))  # ~20 MB
	a = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	children = []
	try:
		for _ in range(2):
			children.append(_child(SETTER, p, 300, kind=kind))
		for child in children:
			_expect(child, 'started')
		time.sleep(1)
		a.hardMapToFile()
		# (no deadline: how long a rewrite takes is the machine's load. Starved, it would end after they do.)
		assert [child.poll() for child in children] == [None, None], 'the rewrite was starved'
	finally:
		_kill(*children)
		a.close()


# ---------------------------------------------------------------------------
# Entry 2: flock (macOS and other systems; forced on Linux)
# ---------------------------------------------------------------------------
def test_flock_write_lock_survives_other_threads_opening_reading_and_closing_the_file(tmp_path, monkeypatch):
	# Design T5a: a lockf lock was dropped by any close of the file in the process (p1 a).
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'flock', raising=False)
	p = _tsv(tmp_path, 20)
	inside, go = threading.Event(), threading.Event()
	real = TSVZ._appendOpen

	def paused(*args, **kwargs):
		inside.set()
		go.wait(20)
		return real(*args, **kwargs)
	monkeypatch.setattr(TSVZ, '_appendOpen', paused)
	writer = threading.Thread(target=TSVZ.appendTabularFile, args=(p, ['k9999', 'x']), kwargs={'header': 'id\tv'})
	writer.start()
	results = []
	try:
		assert inside.wait(10)
		assert _other(p, 'flock') == 'busy'
		open(p, 'rb').close()
		TSVZ._fileHoldsNothing(p)
		assert _other(p, 'flock') == 'busy', 'another thread closing the file dropped the write lock'
		reader = threading.Thread(target=lambda: results.append(TSVZ.readTabularFile(p, header='id\tv')))
		reader.start()
		assert not _done_within(reader, 0.5), 'a read in another thread went on during the write'
		assert _other(p, 'flock') == 'busy'
	finally:
		go.set()
		writer.join(10)
	assert _done_within(reader, 5)
	assert 'k9999' in results[0]


def test_a_store_commit_and_an_append_in_another_thread_write_one_header(tmp_path, monkeypatch):
	# Design T5b (probe p6): under lockf both found the emptied file empty and both wrote the header.
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'flock', raising=False)
	p = str(tmp_path / 'f.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False)
	real = TSVZ._holdsNothing

	def slow(*args, **kwargs):
		found = real(*args, **kwargs)
		if found and threading.current_thread() is t.appendThread:
			time.sleep(0.5)  # only the store's writer thread pauses, inside its lock
		return found
	monkeypatch.setattr(TSVZ, '_holdsNothing', slow)
	try:
		open(p, 'wb').close()  # emptied (a rewrite cut short, another writer): the next append writes the header first
		t.externalFileUpdateTime = TSVZ.getFileUpdateTimeNs(p)
		t._known = TSVZ._knownNothing()
		t.memoryOnly = True
		t['a'] = ['a', '1']
		t.memoryOnly = False
		t.appendQueue.append(['a', '1'])
		a = threading.Thread(target=t.commitAppendToFile)
		b = threading.Thread(target=lambda: TSVZ.appendTabularFile(p, ['b', '2'], header='id\tv'))
		a.start()
		time.sleep(0.1)
		b.start()
		a.join(10)
		b.join(10)
	finally:
		t.close()
	data = open(p, 'rb').read()
	assert data.count(b'id\tv\n') == 1, data


#: A child that rewrites a compressed .tsv.gz under the file's lock, as a TSVZed rewrite does (over the old bytes,
#: then cut), and pauses with its first member half written: the file then begins with a cut member.
GZ_REWRITER = r"""
import gzip
p = ARGS[0]
new = gzip.compress(b'id\tv\n' + b''.join(('k%04d\tnew-k%04d\n' % (i, i)).encode() for i in range(3000)))
f = open(p, 'r+b')
T._lockFile(f)
f.write(new[:len(new) // 2])
f.flush()
say('half')
released(p + '.release')
f.write(new[len(new) // 2:])
f.truncate()
f.flush()
os.fsync(f.fileno())
T._unlockFile(f)
f.close()
"""


def test_a_header_check_waits_out_another_process_compressed_rewrite(tmp_path, kind):
	# 5.4: the header check of an append (and of a clear, a scrub, a serve handler's write) reads and checks line 1's
	# whole member. Met part way through another process's rewrite, it read a cut first member: "does not decode".
	import gzip
	p = str(tmp_path / 'f.tsv.gz')
	with open(p, 'wb') as f:
		f.write(gzip.compress(b'id\tv\n' + b''.join(('k%04d\told-k%04d\n' % (i, i)).encode() for i in range(3000))))
	child = _child(GZ_REWRITER, p, kind=kind)
	results = {}
	try:
		_expect(child, 'half')

		def check():
			try:
				results['line'] = TSVZ._legacyFirstLine(p, 'utf8', None)
				TSVZ.appendTabularFile(p, ['z', '9'], header='id\tv', strict=True)
				results['done'] = True
			except Exception as e:
				results['error'] = e
		thread = threading.Thread(target=check)
		thread.start()
		time.sleep(1)
		assert thread.is_alive(), ('a header check went on during the rewrite', results)
		_release(p)
		assert _done_within(thread, 20) and child.wait(20) == 0, results
		assert results.get('done') and results['line'] == 'id\tv\n', results
		data = TSVZ.readTabularFile(p, header='id\tv', strict=True)
		assert len(data) == 3001 and data['k0000'] == ['k0000', 'new-k0000'] and data['z'] == ['z', '9']
	finally:
		_kill(child)


LOOP_READER = r'''
p, seconds = ARGS[0], float(ARGS[1])
say('reading')
end = time.monotonic() + seconds
while time.monotonic() < end:
	T.readTabularFile(p, header='id\tv', strict=False)
'''

APPEND_TIMED = r'''
start = time.monotonic()
T.appendTabularFile(ARGS[0], ['zz', 'appended'], header='id\tv')
say('%.2f' % (time.monotonic() - start))
'''


@linux_only
def test_overlapping_one_shot_reads_do_not_hold_off_a_rewrite_or_the_appends_behind_it(tmp_path, monkeypatch):
	# Linux grants new shared locks while an exclusive one waits: readers looping readTabularFile from three
	# processes kept byte 0 held all the time, so a rewrite waited for as long as they read, and every append waited
	# behind it (it holds byte 1). The gate (byte 2) lets no new read start while a rewrite waits.
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'ofd', raising=False)
	p = str(tmp_path / 'big.tsv')
	with open(p, 'wb') as f:
		f.write(b'id\tv\n' + b''.join(b'k%07d\t' % i + b'v' * 100 + b'\n' for i in range(80000)))  # ~9 MB
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
	readers, appender = [], None
	try:
		for _ in range(3):
			readers.append(_child(LOOP_READER, p, 300, kind='ofd'))
		for reader in readers:
			_expect(reader, 'reading')
		time.sleep(1)
		appender = _child('time.sleep(0.5)\n' + APPEND_TIMED, p, kind='ofd')
		t.hardMapToFile()
		# (no deadline: held off, the rewrite and the append would end only after the readers do)
		assert [reader.poll() for reader in readers] == [None, None, None], 'the rewrite was held off by reads'
		out, err = appender.communicate(timeout=300)
		assert appender.returncode == 0, err
		assert [reader.poll() for reader in readers] == [None, None, None], 'an append waited behind the held-off rewrite'
	finally:
		_kill(appender, *readers)
		t.close()


@linux_only
def test_no_read_starts_while_a_rewrite_waits_for_one_in_flight(tmp_path, monkeypatch):
	# The gate, forced: one read is in flight, so the rewrite waits for byte 0, holding byte 2; without either half of the gate the
	# next read would go on beside the first one.
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'ofd', raising=False)
	p = _tsv(tmp_path, 20)
	reader, results = _child(READER, p, 'ofdr0'), []
	try:
		_expect(reader, 'held')

		def rewrite():
			with open(p, 'r+b') as f:
				TSVZ._lockFile(f, TSVZ._REWRITE)
				results.append('rewrite')
				TSVZ._unlockFile(f)
		writing = threading.Thread(target=rewrite)
		writing.start()
		end = time.monotonic() + 60
		while _other(p, 'ofdr2') == 'free' and time.monotonic() < end:
			time.sleep(0.01)
		assert _other(p, 'ofdr2') == 'busy' and _other(p, 'ofdr0') == 'free' and writing.is_alive(), 'the rewrite does not hold the gate as it waits'
		reading = threading.Thread(target=lambda: results.append(len(TSVZ.readTabularFile(p, header='id\tv'))))
		reading.start()
		assert not _done_within(reading, 0.5), 'a read went past a rewrite that waits'
		_release(p)
		assert _done_within(writing, 60) and _done_within(reading, 60)
		assert results == ['rewrite', 20]
	finally:
		_kill(reader)


# ---------------------------------------------------------------------------
# 5.5: a scrub reads once per attempt, under the READ lock, and its write waits out another rewrite
# ---------------------------------------------------------------------------
def test_a_scrub_opens_the_file_once_per_attempt_under_the_read_lock(tmp_path, monkeypatch):
	p = _tsv(tmp_path, 20)
	opens = []
	real = TSVZ._openToRead

	def counting(fileName, *args, **kwargs):
		opens.append((fileName, len(TSVZ._HELD)))
		return real(fileName, *args, **kwargs)
	monkeypatch.setattr(TSVZ, '_openToRead', counting)
	assert len(TSVZ.scrubTabularFile(p, header='id\tv')) == 20
	assert [(name, held) for name, held in opens if held] == [(p, 1)], opens  # (without the lock: the look whether the file holds anything)


@pytest.mark.parametrize('writer', WRITERS)
def test_a_scrub_waits_out_another_process_locked_rewrite(tmp_path, kind, writer):
	_skipUnexcluded(kind, writer)
	p = _tsv(tmp_path)
	child = _child(REWRITER, p, writer, kind=kind)
	results = {}
	try:
		_expect(child, 'half')
		scrub = threading.Thread(target=lambda: results.update(scrub=TSVZ.scrubTabularFile(p, header='id\tv')))
		scrub.start()
		time.sleep(1)
		assert scrub.is_alive(), 'the scrub went on during the rewrite'
		_release(p)
		assert _done_within(scrub, 10)
		assert child.wait(20) == 0
		assert len(results['scrub']) == 1000
		assert len(TSVZ.readTabularFile(p, header='id\tv')) == 1000
	finally:
		_kill(child)


# ---------------------------------------------------------------------------
# 5.5: a TSVZed's compacting rewrite reads the file only through its own locked descriptor
# ---------------------------------------------------------------------------
def _superseded(tmp_path, n=20):
	p = _tsv(tmp_path, n)
	with open(p, 'ab') as f:
		f.write(b'k0001\tagain\n')  # a superseded line: the rewrite compacts the file
	return p


def test_a_compacting_rewrite_opens_nothing_by_name_and_takes_no_read_lock(tmp_path, monkeypatch):
	p = _superseded(tmp_path)
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	inside, compacted = [], []
	real = TSVZ.TSVZed._snapshotForRewrite

	def compacting(self, f, *args):
		inside.append(True)
		try:
			result = real(self, f, *args)
		finally:
			inside.pop()
		compacted.append(result is not None)
		return result

	def guard(name, call):
		def guarded(*args, **kwargs):
			assert not inside, name + ' called during the compaction'
			return call(*args, **kwargs)
		return guarded
	monkeypatch.setattr(TSVZ.TSVZed, '_snapshotForRewrite', compacting)
	monkeypatch.setattr(TSVZ, 'openFileAsCompressed', guard('openFileAsCompressed', TSVZ.openFileAsCompressed))
	monkeypatch.setattr(TSVZ, '_readLock', guard('_readLock', TSVZ._readLock))
	monkeypatch.setattr(TSVZ, 'open', guard('open', open), raising=False)
	t.hardMapToFile()
	t.close()
	assert compacted and compacted[0]
	with open(p, 'rb') as f:
		data = f.read()
	assert data.count(b'\n') == 21 and b'k0001\tagain\n' in data and b'k0001\tvalue' not in data


@linux_only
def test_a_compacting_rewrite_on_the_lockf_fallback_holds_its_lock_while_it_writes(tmp_path, monkeypatch):
	import fcntl
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'ofd', raising=False)
	p = _superseded(tmp_path)
	real = fcntl.fcntl

	def refusing(fd, cmd, arg=0):
		if cmd in TSVZ._OFD_COMMANDS:
			raise OSError(errno.EINVAL, 'Invalid argument')
		return real(fd, cmd, arg)
	monkeypatch.setattr(fcntl, 'fcntl', refusing)
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	seen = []
	write = TSVZ._writeLines

	def writing(*args, **kwargs):
		seen.append(_other(p, 'lockf'))  # (the compaction read the file before this, through the locked descriptor)
		return write(*args, **kwargs)
	monkeypatch.setattr(TSVZ, '_writeLines', writing)
	t.hardMapToFile()
	t.close()
	assert seen and set(seen) == {'busy'}, seen
	assert _other(p, 'lockf') == 'free'
	assert TSVZ.readTabularFile(p, header='id\tv')['k0001'] == ['k0001', 'again']


# ---------------------------------------------------------------------------
# 5.28: what other programs append while a scrub or a clear reads goes behind what it writes, so it gets through beside one that keeps writing
# ---------------------------------------------------------------------------
APPEND_ONE = r'''
T.appendLinesTabularFile(ARGS[0], [[ARGS[1], 'x']], header='id\tv', verifyHeader=False)
'''


def _busy(tmp_path, suffix, damaged=False):
	"""A store of 20 rows, each there twice; ``damaged``: with a corrupt gzip member among them."""
	p = str(tmp_path / ('b' + suffix))
	head = b'' if 'tsvz' in suffix else b'id\tv\n'
	parts = [head + b''.join(b'k%02d\told\n' % i for i in range(20)), b''.join(b'k%02d\tnew\n' % i for i in range(20))]
	if suffix.endswith('.gz'):
		parts = [gzip.compress(part) for part in parts]
		if damaged:
			parts.insert(1, b'\x1f\x8b\x08\x00' + b'\xff' * 40)
	with open(p, 'wb') as f:
		f.write(b''.join(parts))
	return p


def _overtaken(monkeypatch, write, times=99):
	"""``write(i)`` runs to its end in a thread of its own after each of the first ``times`` reads of a scrub or a clear in this thread.
	Returns a list with one item a read."""
	reads = []

	def after(real):
		def read(*args, **kwargs):
			result = real(*args, **kwargs)
			if threading.current_thread() is threading.main_thread():  # (not a store's own reads)
				reads.append(1)
				if len(reads) <= times:
					thread = threading.Thread(target=write, args=(len(reads) - 1,))
					thread.daemon = True
					thread.start()
					assert _done_within(thread, 60), 'the read keeps a writer waiting'
			return result
		return read
	for name in ('_specLoad', '_legacyScrubRead'):
		monkeypatch.setattr(TSVZ, name, after(getattr(TSVZ, name)))
	return reads


def _maintain(p, operation):
	"""Whether the scrub or clear of ``p`` was done."""
	if operation == 'clear':
		return TSVZ._specClear(p)[0]
	return (TSVZ._specScrub(p) if TSVZ._isSpecPath(p) else TSVZ._legacyScrub(p, header='id\tv'))[1]


def _text(p):
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		return f.read()


def _copies(tmp_path):
	return [str(tmp_path / name) for name in os.listdir(str(tmp_path)) if '.damaged-' in name]


NEW = b''.join(b'k%02d\tnew\n' % i for i in range(20))
MAINTAINED = [('scrub', '.tsvz'), ('scrub', '.tsvz.gz'), ('scrub', '.tsv'), ('scrub', '.tsv.gz'), ('clear', '.tsvz'), ('clear', '.tsvz.gz')]


@pytest.mark.parametrize('writer', ['process', 'thread', 'store', 'no lock'])
@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_a_scrub_or_clear_gets_through_beside_a_program_that_writes_during_its_read(tmp_path, monkeypatch, kind, operation, suffix, writer):
	p = _busy(tmp_path, suffix)
	t = TSVZ.TSVZed(p, header='' if 'tsvz' in suffix else 'id\tv', verbose=False) if writer == 'store' else None

	def write(i):
		if writer == 'process':
			child = _child(APPEND_ONE, p, 'o%d' % i, kind=kind)
			assert child.communicate() and child.returncode == 0
		elif writer == 'thread':
			TSVZ.appendLinesTabularFile(p, [['o%d' % i, 'x']], header='id\tv', verifyHeader=False)
		elif writer == 'no lock':
			with open(p, 'ab') as f:
				f.write(gzip.compress(b'o%d\tx\n' % i) if suffix.endswith('.gz') else b'o%d\tx\n' % i)
		else:
			t['o%d' % i] = ['o%d' % i, 'x']
			t.commitAppendToFile()
	reads = _overtaken(monkeypatch, write)
	try:
		assert _maintain(p, operation) is True and len(reads) == 1
	finally:
		if t is not None:
			t.close()
	head = b'' if operation == 'clear' else b'#_version_#\t1\n' + NEW if 'tsvz' in suffix else b'id\tv\n' + NEW
	assert _text(p) == head + b'o0\tx\n'


@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_it_gets_through_where_only_lockf_locks_work(tmp_path, monkeypatch, operation, suffix):
	# (a lockf lock goes with any close of the file in this process: what was appended since the look before the lock is read through the
	# locked file itself)
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'lockf')
	p = _busy(tmp_path, suffix)
	reads, real, held = _overtaken(monkeypatch, lambda i: TSVZ.appendLinesTabularFile(p, [['o', 'x']], header='id\tv', verifyHeader=False)), TSVZ._readAfter, []

	def after(*args, **kwargs):
		result = real(*args, **kwargs)
		held.append(_other(p, 'lockf'))
		if len(held) == 1:
			TSVZ.appendLinesTabularFile(p, [['q', 'x']], header='id\tv', verifyHeader=False)
		return result
	monkeypatch.setattr(TSVZ, '_readAfter', after)
	assert _maintain(p, operation) is True and len(reads) == 1 and held == ['free', 'busy']
	assert _text(p).endswith((b'' if operation == 'clear' else NEW) + b'o\tx\nq\tx\n')


@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_the_lock_is_held_for_the_write_alone(tmp_path, monkeypatch, kind, operation, suffix):
	# (what was read is compared with the file before it is locked: under the lock again only where another row has come since)
	p = _busy(tmp_path, suffix)
	reads = _overtaken(monkeypatch, lambda i: TSVZ.appendLinesTabularFile(p, [['o', 'x']], header='id\tv', verifyHeader=False))
	real, held = TSVZ._readAfter, []
	monkeypatch.setattr(TSVZ, '_readAfter', lambda *args: held.append(bool(TSVZ._heldHere())) or real(*args))
	assert _maintain(p, operation) is True and len(reads) == 1 and held == [False]


def _any_file(rnd, spec, lines):
	"""Lines of a store as programs and people leave them: values, deletions, defaults, comments, empty lines, markers."""
	out = []
	for _ in range(lines):
		out.append(rnd.choice([rnd.choice('abc') + ''.join('\t' + rnd.choice(['', '1', 'x y', 'w ', '<sep>']) for _ in range(rnd.randrange(4))) for _ in range(6)] + [
			'#note', '', '#_defaults_#' + '\tD' * rnd.randrange(3)] + (['#_strip_trailing_whites_#\t' + rnd.choice(['true', 'false']), '#_fill_empty_with_default_#\ttrue',
																		'#_checksum_crc32_#\t00000000', '#_version_#\t1'] if spec else [])))
	return ''.join(line + '\n' for line in out).encode()


@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_the_file_is_as_when_the_rows_come_right_after_the_scrub(tmp_path, monkeypatch, operation, suffix):
	# The rule that a row carried over reads as it did is the one for any row appended after a rewrite (spec §19.4 for a .tsvz store; the
	# compaction keeps the lines a reader's column count comes from, for a .tsv file), so there is no kind of line to look for in it.
	rnd = random.Random(7)
	real, late, p = {name: getattr(TSVZ, name) for name in ('_specLoad', '_legacyScrubRead')}, [], str(tmp_path / ('s' + suffix))

	def write(data):
		with open(p, 'ab') as f:
			f.write(gzip.compress(data) if suffix.endswith('.gz') else data)

	def after(real):
		def read(*args, **kwargs):
			result = real(*args, **kwargs)
			write(late.pop())  # (a second read fails here)
			return result
		return read
	for _ in range(200):
		begin, more, results = _any_file(rnd, 'tsvz' in suffix, rnd.randrange(1, 9)), _any_file(rnd, 'tsvz' in suffix, rnd.randrange(1, 4)), []
		for during in (True, False):
			open(p, 'wb').close()
			write(begin)
			late[:] = [more]
			for name in real:
				monkeypatch.setattr(TSVZ, name, after(real[name]) if during else real[name])
			assert _maintain(p, operation) is True
			if not during:
				write(more)
			results.append(_text(p))
		assert results[0] == results[1], (begin, more)


@pytest.mark.parametrize('goes_on, text', [(b'\no\tx\n', b'id\tv\na\t1\nb\t2\no\tx\n'), (b'3\no\tx\n', b'id\tv\na\t1\nb\t23\no\tx\n')])
def test_a_last_line_without_a_newline_that_another_program_ends_or_goes_on_with(tmp_path, monkeypatch, goes_on, text):
	p = str(tmp_path / 's.tsv')
	with open(p, 'wb') as f:
		f.write(b'id\tv\na\t0\na\t1\nb\t2')

	def write(i):
		with open(p, 'ab') as f:
			f.write(goes_on)
	reads = _overtaken(monkeypatch, write, times=1)
	# (one read fewer where the system does not say who has the file open, as on a Mac: such a line stays as it is there, and is read no further)
	assert _maintain(p, 'scrub') is True and len(reads) in ((1,) if goes_on.startswith(b'\n') else (1, 2))
	assert _text(p) == text


@pytest.mark.parametrize('operation, suffix', [case for case in MAINTAINED if not case[1].endswith('.gz')])
def test_a_line_that_another_program_is_in_the_middle_of_is_not_split(tmp_path, monkeypatch, operation, suffix):
	# (a copy over the file, `cp` or `scp`, goes on where it was: its line, cut there, was lost with the bytes behind it)
	p = _busy(tmp_path, suffix)
	pieces = [b'o\tx\np', b'\tx\n']

	def write(i):
		with open(p, 'ab') as f:
			f.write(pieces[i])
	reads = _overtaken(monkeypatch, write, times=2)
	assert _maintain(p, operation) is True and len(reads) in ((2,) if 'tsvz' in suffix else (2, 3))  # (2: a Mac, as above)
	assert _text(p) == (b'p\tx\n' if operation == 'clear' else (b'#_version_#\t1\n' if 'tsvz' in suffix else b'id\tv\n') + NEW + b'o\tx\np\tx\n')


def test_a_line_that_another_program_begins_after_the_look_before_the_lock_is_not_split(tmp_path, monkeypatch):
	p = _busy(tmp_path, '.tsvz')

	def write(data):
		with open(p, 'ab') as f:
			f.write(data)
	reads, real, looks = _overtaken(monkeypatch, lambda i: write([b'o\tx\n', b'\tx\n'][i]), times=2), TSVZ._readAfter, []

	def after(*args, **kwargs):
		result = real(*args, **kwargs)
		looks.append(1)
		if len(looks) == 1:
			write(b'p')
		return result
	monkeypatch.setattr(TSVZ, '_readAfter', after)
	assert _maintain(p, 'scrub') is True and len(reads) == 2
	assert _text(p) == b'#_version_#\t1\n' + NEW + b'o\tx\np\tx\n'


@pytest.mark.parametrize('operation, suffix', [case for case in MAINTAINED if case[1].endswith('.gz')])
def test_a_member_that_another_program_is_in_the_middle_of_is_not_split(tmp_path, monkeypatch, operation, suffix):
	# (the same copy over a compressed file: the member was lost)
	p = _busy(tmp_path, suffix)
	member = gzip.compress(b'o\tx\np\tx\n')

	def write(i):
		with open(p, 'ab') as f:
			f.write([member[:15], member[15:]][i])
	reads = _overtaken(monkeypatch, write, times=2)
	assert _maintain(p, operation) is True and len(reads) == 3
	assert _text(p) == (b'' if operation == 'clear' else (b'#_version_#\t1\n' if 'tsvz' in suffix else b'id\tv\n') + NEW + b'o\tx\np\tx\n')


@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_a_file_that_is_written_over_with_the_bytes_it_holds_is_read_again(tmp_path, monkeypatch, capfd, operation, suffix):
	# (`scp` of a newer version of the file does so before it comes to the new rows. It does not cut the file first, and goes on where it was, which was
	# then behind the end of what the scrub left)
	p = _busy(tmp_path, suffix)
	with open(p, 'rb') as f:
		data = f.read()

	def write(i):
		with open(p, 'r+b') as f:
			f.write(data[:50])
		os.utime(p, (i, i))  # (a time of its own, by a coarse clock too)
	reads = _overtaken(monkeypatch, write)
	assert _maintain(p, operation) is False and len(reads) == 3
	out, err = capfd.readouterr()
	with open(p, 'rb') as f:
		assert 'kept changing' in out + err and f.read() == data


def test_a_signal_handler_that_raises_as_the_read_is_compared_ends_the_scrub(tmp_path, monkeypatch):
	# (a TimeoutError is an OSError too, and was taken for a file that cannot be looked at: the scrub went on)
	p = _busy(tmp_path, '.tsvz')
	_overtaken(monkeypatch, lambda i: TSVZ.appendLinesTabularFile(p, [['o', 'x']]))
	real, looks = TSVZ._readAfter, []

	def after(*args):
		looks.append(1)
		if len(looks) == 1:
			raise TimeoutError
		return real(*args)
	monkeypatch.setattr(TSVZ, '_readAfter', after)
	with pytest.raises(TimeoutError):
		_maintain(p, 'scrub')
	assert b'\told\n' in _text(p)


@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_a_store_that_is_rewritten_during_every_read_is_given_up_with_nothing_written(tmp_path, monkeypatch, capfd, operation, suffix):
	p = _busy(tmp_path, suffix)
	pack = gzip.compress if suffix.endswith('.gz') else bytes

	def write(i):
		with open(p, 'wb') as f:
			f.write(pack(b'id%d\tv\nz\t1\nz\t2\n' % i))
		os.utime(p, (i, i))  # (as large as the one before, and before Linux 6.13 within the same tick of the clock: it would pass for that one)
	reads = _overtaken(monkeypatch, write)
	assert _maintain(p, operation) is False and len(reads) == 3
	out, err = capfd.readouterr()
	assert 'kept changing' in out + err and _text(p) == b'id2\tv\nz\t1\nz\t2\n'


def test_a_scrub_beside_a_writer_keeps_one_copy_of_a_damaged_part_with_what_was_written_meanwhile(tmp_path, monkeypatch, kind):
	p = _busy(tmp_path, '.tsvz.gz', damaged=True)
	reads = _overtaken(monkeypatch, lambda i: TSVZ.appendLinesTabularFile(p, [['o%d' % i, 'x']]))
	assert _maintain(p, 'scrub') is True and len(reads) == 1
	(copy,) = _copies(tmp_path)
	with open(copy, 'rb') as f:
		data = f.read()
	assert b'\xff' * 40 in data and data.endswith(gzip.compress(b'o0\tx\n', 1)[10:])  # (from 10 on: a member's head has its time)
	assert _text(p) == b'#_version_#\t1\n' + NEW + b'o0\tx\n'


def test_a_damaged_file_moved_over_the_one_that_was_read_is_kept(tmp_path, monkeypatch, kind):
	p = _busy(tmp_path, '.tsvz.gz', damaged=True)
	(tmp_path / 'new').mkdir()
	new = _busy(tmp_path / 'new', '.tsvz.gz', damaged=True)
	with open(new, 'rb') as f:
		data = gzip.compress(b'n\t1\n') + f.read()
	with open(new, 'wb') as f:
		f.write(data)
	reads = _overtaken(monkeypatch, lambda i: os.rename(new, p), times=1)
	assert _maintain(p, 'scrub') is True and len(reads) == 2
	(copy,) = _copies(tmp_path)
	with open(copy, 'rb') as f:
		assert f.read() == data
	assert _text(p) == b'#_version_#\t1\nn\t1\n' + NEW


@pytest.mark.parametrize('times', [1, 99])
@pytest.mark.parametrize('operation, suffix', MAINTAINED)
def test_a_row_that_a_program_with_no_lock_appends_while_the_file_is_written_is_not_cut_off(tmp_path, monkeypatch, operation, suffix, times):
	# (up to 5.30 the scrub gave up beside a program that does so all the time)
	p = _busy(tmp_path, suffix)
	real, rows, pack = TSVZ._fsync, [], gzip.compress if suffix.endswith('.gz') else bytes

	def sync(fd):  # (after each write of the rewrite, and after the cut; not after that of the file in which the room is tried, which not every file system has)
		real(fd)
		if os.fstat(fd).st_ino == os.stat(p).st_ino and len(rows) < times:
			rows.append(b'o%d\tx\n' % len(rows))
			with open(p, 'ab') as f:
				f.write(pack(rows[-1]))
	monkeypatch.setattr(TSVZ, '_fsync', sync)
	# (a compressed .tsv file whose first member holds rows is synced once more: its line 1 goes over alone first)
	assert _maintain(p, operation) is True and len(rows) == (1 if times == 1 or operation == 'clear' and not suffix.endswith('.gz') else 4 if suffix == '.tsv.gz' else 3)
	assert _text(p) == (b'' if 'tsvz' in suffix else b'id\tv\n') + (b'' if operation == 'clear' else b'#_version_#\t1\n' * ('tsvz' in suffix) + NEW) + b''.join(rows)


def test_a_row_that_a_program_with_no_lock_appends_before_the_file_grows_is_not_written_over(tmp_path, monkeypatch):
	# (a first scrub adds the version line: a file with nothing to drop grows over what comes behind it)
	p = str(tmp_path / 's.tsvz')
	with open(p, 'wb') as f:
		f.write(NEW)
	real, reads = TSVZ._readAt, []

	def read(*args):
		data = real(*args)
		reads.append(1)
		if len(reads) == 1:
			with open(p, 'ab') as f:
				f.write(b'o\tx\n')
		return data
	monkeypatch.setattr(TSVZ, '_readAt', read)
	assert _maintain(p, 'scrub') is True
	assert _text(p) == b'#_version_#\t1\n' + NEW + b'o\tx\n'


@pytest.mark.parametrize('when', [1, 2], ids=['first-write', 'second-write'])
@pytest.mark.parametrize('suffix', ['.tsv', '.tsvz', '.tsv.gz'])
def test_a_copy_over_the_file_that_goes_on_while_a_scrub_writes_loses_no_line(tmp_path, monkeypatch, suffix, when):
	# (`cp new.tsv s.tsv` writes at places of its own: what it had written behind the old end was cut off with the scrub's first copy, or up to 5.30 it went
	# on behind the cut, and the hole between is a run of zero bytes)
	p, header = str(tmp_path / ('s' + suffix)), 'id\tv' if suffix != '.tsvz' else ''
	lines = [b'k%04d\t%d\n' % (i % 900, i) for i in range(3000)]
	text = b'id\tv\n' * bool(header) + b''.join(lines)
	at = text.index(lines[2000])
	if suffix.endswith('.gz'):
		text, at = gzip.compress(text[:at]) + gzip.compress(text[at:]), len(gzip.compress(text[:at]))

	def write(begin, end):
		with open(p, 'r+b') as f:
			f.seek(begin)
			f.write(text[begin:end])
	with open(p, 'wb') as f:
		f.write(text[:at])
	real, syncs = os.fsync, []

	def sync(fd):
		real(fd)
		if os.fstat(fd).st_ino != os.stat(p).st_ino:  # (the file in which the room is tried, where a write over the old text needs some)
			return
		syncs.append(1)
		if len(syncs) == when:
			write(at, at + 5000)
	monkeypatch.setattr(TSVZ.os, 'fsync', sync)
	assert _maintain(p, 'scrub') is True
	monkeypatch.undo()
	write(at + 5000, len(text))
	assert _text(p).replace(b'\n\n', b'').count(b'\0') == 0
	with open(p, 'rb') as f:
		assert suffix.endswith('.gz') or b'\0' not in f.read()
	assert TSVZ.readTabularFile(p, header=header) == {'k%04d' % (i % 900): ['k%04d' % (i % 900), '%d' % i] for i in range(3000)}


# (a scrub of a .tsvz file in which nobody has begun a store writes nothing, and so reads once)
@pytest.mark.parametrize('operation, suffix, times, text', [
	('scrub', '.tsv', 2, b'id\tv\na\t2\n'), ('scrub', '.tsvz', 1, b'#id\tv\na\t1\na\t2\n'), ('clear', '.tsvz', 2, b'#id\tv\n')])
def test_a_file_that_is_empty_as_it_is_read_and_then_written_anew_is_read_again(tmp_path, monkeypatch, operation, suffix, times, text):
	# (every file begins with the nothing that was read: its header would go behind what the scrub writes, and be a row; a clear would leave all of it)
	p, name = _busy(tmp_path, suffix), '_specLoad' if 'tsvz' in suffix else '_legacyScrubRead'
	real, reads = getattr(TSVZ, name), []

	def read(*args, **kwargs):
		reads.append(1)
		if len(reads) == 1:
			open(p, 'wb').close()
		result = real(*args, **kwargs)
		if len(reads) == 1:
			with open(p, 'wb') as f:
				f.write((b'#' if 'tsvz' in suffix else b'') + b'id\tv\na\t1\na\t2\n')
		return result
	monkeypatch.setattr(TSVZ, name, read)
	assert _maintain(p, operation) is True and len(reads) == times
	assert _text(p) == text


def test_a_store_reads_the_rows_that_its_clear_left(tmp_path, monkeypatch, kind):
	# (the clear knows nothing of them: it must not say that memory holds what the file does)
	p = _busy(tmp_path, '.tsvz')
	t = TSVZ.TSVZed(p, verbose=False)
	real, wrote = TSVZ._specLoad, []

	def load(*args, **kwargs):
		result = real(*args, **kwargs)
		if not wrote:
			wrote.append(1)
			TSVZ.appendLinesTabularFile(p, [['o', 'x']])
		return result
	monkeypatch.setattr(TSVZ, '_specLoad', load)
	try:
		t.clear()
		end = time.time() + 60
		while list(t) != ['o'] and time.time() < end:
			time.sleep(0.01)
		assert dict(t) == {'o': ['o', 'x']}
	finally:
		t.close()


@pytest.mark.skipif(not hasattr(signal, 'setitimer'), reason='needs a signal')
# (inside the read only of a .tsvz store: a read of a .tsv-family file holds the READ lock, which keeps an append out where locks are flock's)
@pytest.mark.parametrize('operation, suffix, inside', [case + (False,) for case in MAINTAINED] + [case + (True,) for case in MAINTAINED if 'tsvz' in case[1]])
def test_a_signal_handler_that_waits_for_a_writer_does_not_wait_for_the_read_it_interrupted(tmp_path, monkeypatch, kind, operation, suffix, inside):
	# A handler runs in the thread it interrupted. While that thread reads for a scrub it holds nothing that a writer waits for: a program
	# whose handler ends its writer thread, or closes its store, ends. (A first build of 5.28 read again under the lock, and hung here.)
	p = _busy(tmp_path, suffix)
	header = '' if 'tsvz' in suffix else 'id\tv'
	t = TSVZ.TSVZed(p, header=header, verbose=False)
	ended, sent, real = [], [], TSVZ._decodeLine

	def line(*args):
		if inside and not sent and threading.current_thread() is threading.main_thread():
			sent.append(1)
			os.kill(os.getpid(), signal.SIGUSR1)
		return real(*args)
	monkeypatch.setattr(TSVZ, '_decodeLine', line)

	def handler(*args):
		writer = threading.Thread(target=TSVZ.appendLinesTabularFile, args=(p, [['w', 'x']]), kwargs={'header': header, 'verifyHeader': False})
		writer.daemon = True
		writer.start()
		ended.append(_done_within(writer, 60))
		if ended[-1]:  # (else the close would wait for ever too)
			t['h'] = ['h', 'x']
			t.close()
	reads = _overtaken(monkeypatch, lambda i: inside or os.kill(os.getpid(), signal.SIGUSR1))
	was = signal.signal(signal.SIGUSR1, handler)
	try:
		assert _maintain(p, operation) is True
	finally:
		signal.signal(signal.SIGUSR1, was)
		if ended == [True]:
			t.close()
	assert ended == [True] and len(reads) == 1
	if not (inside and operation == 'clear'):  # (such a clear may have read the rows)
		assert _text(p).endswith((b'' if operation == 'clear' else NEW) + b'w\tx\nh\tx\n')


#: ARGV: TSVZ's directory. Run where the kernel lacks open file description locks: which kind of lock does TSVZ take?
_OLD_KERNEL = r'''
import errno, fcntl, sys
real = fcntl.fcntl

def refuses(f, command, *args):
	if command in (36, 37, 38):
		raise OSError(errno.EINVAL, 'Invalid argument')
	return real(f, command, *args)
fcntl.fcntl = refuses
sys.path.insert(0, sys.argv[1])
import TSVZ
print(TSVZ._LOCK_KIND)
'''


@linux_only
def test_a_kernel_without_open_file_description_locks_is_known_as_the_module_is_loaded():
	assert subprocess.check_output([sys.executable, '-c', _OLD_KERNEL, HERE]).split() == [b'lockf']
	assert NATIVE == 'ofd'


@pytest.mark.parametrize('suffix', ['tsv.gz', 'tsvz.gz'])
def test_with_lockf_a_look_for_a_block_lets_go_of_no_lock_that_another_thread_holds(tmp_path, monkeypatch, suffix):
	# (a lockf lock goes with any close of the file in the process: while one thread's pop held it, another one's append looked for a block, and another program was given the same job)
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'lockf', raising=False)
	p = str(tmp_path / ('q.' + suffix))
	with gzip.open(p, 'wb') as f:
		f.write(b'job\t1\na\t1\n')
	client = TSVZ.TSVZClient(p)
	inside, go, looked, gave = threading.Event(), threading.Event(), threading.Event(), []
	appends, awaits = TSVZ._appendOpen, TSVZ._awaitBlock

	def paused(*args, **kwargs):
		if not inside.is_set():
			inside.set()
			go.wait(20)
		return appends(*args, **kwargs)

	def looks(*args, **kwargs):
		awaits(*args, **kwargs)
		if inside.is_set():
			looked.set()
	monkeypatch.setattr(TSVZ, '_appendOpen', paused)
	monkeypatch.setattr(TSVZ, '_awaitBlock', looks)
	pops = threading.Thread(target=lambda: gave.append(client.pop('job')), daemon=True)
	sets = threading.Thread(target=lambda: TSVZ.appendTabularFile(p, ['x', '1'], verbose=False), daemon=True)
	pops.start()
	try:
		assert inside.wait(20) and _other(p, 'lockf') == 'busy'
		sets.start()
		assert looked.wait(20)
		assert _other(p, 'lockf') == 'busy', 'the look let go of the lock of the pop'
	finally:
		go.set()
		pops.join(20)
		sets.join(20)
		client.close()
	assert gave == [['job', '1']] and set(TSVZ.readTabularFile(p, header='', verbose=False)) == {'a', 'x'}

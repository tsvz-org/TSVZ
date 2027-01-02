#! /usr/bin/env python3
# PYTHON_ARGCOMPLETE_OK
# /// script
# requires-python = ">=3.6"
# dependencies = [
# ]
# ///
"""TSVZ: a key-value store kept in a delimiter-separated text file.

Plain ``.tsv`` / ``.csv`` / ``.nsv`` / ``.psv`` files (and any other
extension) keep the exact TSVZ 3.39 format. ``.tsvz`` / ``.csvz`` / ``.nsvz``
/ ``.psvz`` files follow tsvz-spec-v1 (tsvz-spec-v1.md). Both use the same
API: ``TSVZed``, ``TSVZedLite``, ``readTabularFile`` and friends.
"""
import array
import atexit
import binascii
import bisect
import codecs
import contextlib
import errno
import functools
import io
import itertools
import mmap
import operator
import os
import re
import signal
import stat
import struct
import threading
import _thread
import time
import sys
import weakref
from collections import OrderedDict, deque, namedtuple
from collections.abc import MutableMapping
# (binascii, mmap and struct are imported here, not where they are used: after a chroot() a program finds no library, and a thread that imports one under the lock of a file can wait for ever, _codecModule)
RESOURCE_LIB_AVAILABLE = True
try:
	import resource
except ImportError:
	RESOURCE_LIB_AVAILABLE = False

if os.name == 'nt':
	import msvcrt
elif os.name == 'posix':
	import fcntl

version = '5.40'
__version__ = version
author = 'pan@zopyr.us'
COMMIT_DATE = '2027-01-02'

DEFAULT_DELIMITER = '\t'
DEFAULTS_INDICATOR_KEY = '#_defaults_#'

#: Compression suffix -> codec name (spec §16.2). Code dispatches on the name, so each spelling of a codec acts alike.
_CODEC_NAMES = {'gz': 'gzip', 'gzip': 'gzip', 'bz2': 'bzip2', 'bzip2': 'bzip2', 'xz': 'xz', 'lzma': 'xz', 'zst': 'zstd', 'zstd': 'zstd'}
COMPRESSED_FILE_EXTENSIONS = list(_CODEC_NAMES)
#: Codec name -> (its module, the module's decompressor class, the keyword open() and compress() take for
#: the level, the bytes each member begins with). gzip members are decompressed with zlib, one at a time.
_CODECS = {
	'gzip': ('gzip', None, 'compresslevel', b'\x1f\x8b\x08'),
	'bzip2': ('bz2', 'BZ2Decompressor', 'compresslevel', b'BZh'),
	'xz': ('lzma', 'LZMADecompressor', 'preset', b'\xfd7zXZ\x00'),
	'zstd': ('compression.zstd', 'ZstdDecompressor', 'level', b'\x28\xb5\x2f\xfd'),  # Python 3.14+
}


def _codecModule(codec):
	"""The module for ``codec`` (a suffix or a name): gzip, bz2, lzma or compression.zstd. By __import__, which asks for no lock for one that is loaded (importlib.import_module does, up to
	Python 3.10: _codecSupported)."""
	name = _CODECS[_CODEC_NAMES.get(codec, codec)][0]
	__import__(name)
	return sys.modules[name]

def _openStreams(codec, f):
	"""The text of ``codec``'s members in the open binary file ``f`` (at offset 0), as a binary reader that is
	closed without closing ``f``: the members that pass their check, one after another (_checkedMembers). At the
	end of the text it raises _DamagedStream when a member was left out."""
	_codecModule(codec)  # ImportError now for a codec this Python lacks (zstd before 3.14), not at the first read
	return _MemberReader(_MemberStream(f, codec), 1 << 16)


class _DamagedStream(Exception):
	"""Raised by a _MemberReader at the end of its text when a member was damaged: what was left out, and where."""


def _streamDamage(e):
	"""The note a read makes for the error ``e`` reading a compressed legacy file. One that says nothing of what the file
	holds is raised instead (an I/O error, which has an errno where a codec's error has none; no memory)."""
	if getattr(e, 'errno', None) or isinstance(e, MemoryError):
		raise e
	if isinstance(e, _DamagedStream):
		return 'compressed stream is damaged: {}'.format(e)
	return 'compressed stream is damaged ({}: {}); read up to the damage'.format(type(e).__name__, e)


def _skipZeros(src):
	"""Skip the zero bytes at the current offset of ``src`` (a ``_PartBytes``): xz stream padding."""
	while True:
		piece = src.take(1 << 16)
		if not piece:
			return
		zeros = len(piece) - len(bytes(piece).lstrip(b'\0'))
		if zeros < len(piece):
			src.giveBack(len(piece) - zeros)
			return


def _checkedMembers(f, codec, damage):
	"""Yield the text of each member (gzip member, bzip2 or xz stream, zstd frame) of ``codec`` in the open binary
	file ``f`` (at offset 0; it is seeked) once that member has decoded to its end and passed its check, and append
	to ``damage`` a note for each member left out.

	Why: a codec's own reader (GzipFile, BZ2File, LZMAFile, ZstdFile) hands a member's text over as it decodes it
	and checks it only at the member's end. A writer killed mid-append leaves its member cut short; once another
	member is appended after it, that reader decodes the next member's bytes as the rest of the cut one, and its
	last line can end in a garbage value before the check fails. Here a member is held whole (_readMember: memory
	grows with the largest member, which TSVZ writes at most 1 MiB of text into) and used only once it is complete.
	Zero bytes before a gzip member, or after an xz stream (stream padding), are padding, not damage.

	A member that is not complete is damaged. Its bytes run to the next offset after its start where a member of
	the codec begins (its magic bytes: gzip 1F 8B 08, bzip2 'BZh', xz FD '7zXZ' 00, zstd 28 B5 2F FD), as spec
	§16.6 has them.

	It is left out whole, the file's first too, and reading goes on at the next one, as in a .tsvz part: one cut short (what a killed append leaves,
	whose rows its writer was never told were saved), or bytes that do not decode or fail their check. A rewrite that was killed leaves the same
	shape. From 5.31 all its rows are read behind that (_writeText); one of an older version brings back rows as they were (docs/limitations.md).
	(Up to 5.30 a damaged first member stopped the read: nothing was read.) Line 1 goes with the first: an empty line stands for it, as in a file
	that has no header, so that a reader given one takes no row for it.

	A zstd frame written without a content checksum (TSVZ always writes one, spec §16.8) is complete once it
	decodes to its end.

	Returns where the first member that is not all there begins, with no complete one behind it: a writer's, at work or killed (None where the file
	ends otherwise).
	"""
	src = _PartBytes(f)
	name = _CODEC_NAMES[codec]
	given = lost = False
	cut = None
	while True:
		if name == 'xz':
			_skipZeros(src)
		status, output, start, end, error = _readMember(src, codec)
		if status == 'none':
			return cut
		if status == 'complete':
			cut = None
			if output:
				if lost and not given:
					yield b'\n'
				given = True
				yield output
			continue
		lost = True
		if status == 'short' and cut is None:
			cut = start
		following = _nextMemberStart(f, codec, start + 1)
		damage.append('the member at byte {} is cut short or its bytes do not decode ({}): left out{}'.format(
			start, error or 'it ends before the member does', '' if following is None else ', the rest is read'))
		if following is None:
			return cut
		src.seek(following)


def _firstLineIn(f, codec):
	"""Line 1 (bytes, with its newline) of the members of ``codec`` in the open binary file ``f`` (at offset 0; it is
	seeked), as _checkedMembers reads it, without holding the first member: it is decoded in pieces and only line 1
	of it kept, and handed over once the member has passed its check, so a header check of a file another tool
	compressed whole costs its decoding, not its text in memory. b'' where line 1 was in a damaged member. When the first member does not end line 1 (or
	is damaged), the members are read as _openStreams reads them (raising _DamagedStream where no member holds any text)."""
	src = _PartBytes(f, block=1 << 16)
	decompressor = None
	line, ended = [], False
	while True:
		piece = src.take(1 << 12)  # small pieces: what one decodes to is held (xz text can shrink 40-fold)
		if not piece:
			break
		if decompressor is None:
			piece = piece[_gzipPadding(piece, codec):]
			if not piece:
				continue
			decompressor = _newDecompressor(codec)
		try:
			data = decompressor.decompress(piece)
		except Exception:
			break
		if not ended:
			nl = data.find(b'\n')
			line.append(data if nl < 0 else data[:nl + 1])
			ended = nl >= 0
		if decompressor.eof:
			if ended:
				return b''.join(line)
			break
	f.seek(0)
	stream = _openStreams(codec, f)
	try:
		line = stream.readline()
		return b'' if stream.headless else line
	finally:
		stream.close()


def _firstLines(f, codec):
	"""The lines (bytes, with or without their newline) of the open binary file ``f`` from its start, for a caller that takes
	only the first ones. Those of a compressed file are handed over once their member has ended, or a page of its text (_PAGE) has decoded: what an append
	asks of them does not wait for a first member of 100 MB. A member that is damaged there is left out, as a read leaves it out (_checkedMembers):
	what it decodes to can be a line of a hundred cells, and the rows behind it say how wide the file is."""
	f.seek(0)
	if not codec:
		yield from iter(f.readline, b'')  # (not from ``f`` itself: a caller that stops part way would close it)
		return

	def checked(given):
		f.seek(0)
		with contextlib.suppress(_DamagedStream), contextlib.closing(_openStreams(codec, f)) as stream:
			yield from itertools.islice(iter(stream.readline, b''), given, None)
	decompressor, held = None, []  # (``held``: the line not yet ended, in pieces, joined once: a first row can hold a value of 10 MB)
	given = text = 0  # (how many lines were handed over, and to how many bytes the member at hand has decoded)
	ended = False
	for piece in iter(functools.partial(f.read, 1 << 8), b''):  # (256 bytes of a .tsv.gz are some 1 to 2 KB of text)
		while piece:
			if decompressor is None:
				piece = piece.lstrip(b'\0')  # (padding between members)
				if not piece:
					break
				decompressor, text = _newDecompressor(codec), 0
			try:
				held.append(decompressor.decompress(piece))
			except Exception as e:
				_streamDamage(e)  # (raises an I/O error or no memory)
				yield from checked(given)
				return
			piece, decompressor = (decompressor.unused_data, None) if decompressor.eof else (b'', decompressor)
			text += len(held[-1])
			ended = ended or b'\n' in held[-1]
			if ended and (decompressor is None or text >= _PAGE):
				*lines, line = b''.join(held).split(b'\n')
				held, ended, given = [line], False, given + len(lines)
				yield from lines
	if decompressor is not None:  # (cut short)
		yield from checked(given)
	elif any(held):
		yield b''.join(held)


class _MemberStream(io.RawIOBase):
	"""The raw reader under a _MemberReader: the text of the members of ``codec`` in the open binary file ``f`` that
	pass their check (_checkedMembers), with what was left out in ``damage``. Closing it closes ``f`` only when
	``owned``. It seeks as a codec's reader does, by reading again (from the end: by reading to it first)."""

	def __init__(self, f, codec, owned=False):
		self.f, self.codec, self.owned = f, codec, owned
		self.name = getattr(f, 'name', None)
		self._restart()

	def _restart(self):
		self.damage = []
		self.headless = False  # line 1 was in a member that was left out: an empty line stands for it
		self.noted = 0  # the notes in ``damage`` as the last member was handed out: at the end all of them, when that one was whole
		self._members = _checkedMembers(self.f, self.codec, self.damage)
		self._out = memoryview(b'')
		self._pos = 0

	def readable(self):
		return True

	def seekable(self):
		return True

	def readinto(self, b):
		while not len(self._out):
			output = next(self._members, None)
			if output is None:
				return 0
			self._out, self.noted = memoryview(output), len(self.damage)
			self.headless = self.headless or not self._pos and self.noted > 0
		n = min(len(b), len(self._out))
		b[:n] = self._out[:n]
		self._out = self._out[n:]
		self._pos += n
		return n

	def tell(self):
		return self._pos

	def seek(self, offset, whence=io.SEEK_SET):
		if whence == io.SEEK_CUR:
			offset += self._pos
		elif whence == io.SEEK_END:
			while self.readinto(bytearray(1 << 20)):
				pass
			offset += self._pos
		elif whence != io.SEEK_SET:
			raise ValueError('invalid whence ({!r})'.format(whence))
		offset = max(offset, 0)
		if offset < self._pos:
			self.f.seek(0)
			self._restart()
		while self._pos < offset and self.readinto(bytearray(min(1 << 20, offset - self._pos))):
			pass
		return self._pos

	def fileno(self):
		return self.f.fileno()

	def close(self):
		if not self.closed and self.owned:
			self.f.close()
		super(_MemberStream, self).close()


class _MemberReader(io.BufferedReader):
	"""A buffered _MemberStream whose read(), read1() and readline() (iteration too) raise _DamagedStream where they
	would return nothing at the end of the text, when a member was left out: every member that passed its check
	has been read by then, so a read that takes the error for damage has missed none of them. A read() of the rest
	(no size) returns it all, and raises only when called again."""

	@property
	def headless(self):
		return self.raw.headless

	def _end(self, data, size):
		if not data and size != 0 and self.raw.damage:
			raise _DamagedStream('; '.join(self.raw.damage) + (
				'; a scrub (tsvz scrub, scrubTabularFile) keeps a copy and makes the file again, empty: give it the header (--x-header) if the file has one' if not self.raw.tell() else
				'; line 1 was in it: where that was a header, give it to a scrub (--x-header)' if self.raw.headless else ''))
		return data

	def read(self, size=-1):
		return self._end(super(_MemberReader, self).read(size), size)

	def read1(self, size=-1):
		return self._end(super(_MemberReader, self).read1(size), size)

	def readline(self, size=-1):
		return self._end(super(_MemberReader, self).readline(size), size)


def _fileCodec(fileName):
	"""The codec name ``fileName``'s compression suffix names, or None for a file that is not compressed."""
	return _CODEC_NAMES.get(fileName.rpartition('.')[2].lower())

def _isCompressedFile(fileName):
	return _fileCodec(fileName) is not None

def get_delimiter(delimiter = ...,file_name = ''):
	"""
	Resolve the delimiter to use for an operation.

	When the delimiter is not provided (the ``...`` sentinel), it is determined
	automatically: inferred from the file name when one is
	available (a trailing compression extension such as ``.gz`` is ignored for
	the purpose of inference), otherwise falling back to the module default
	(``DEFAULT_DELIMITER``, a tab). ``None`` and ``''`` are that default whatever
	the name says, as in every version. Explicit delimiters (including the aliases
	'comma', 'tab', 'pipe', 'null' and escape sequences) are normalized.

	This function is pure: it has no side effects and never mutates module
	state, so concurrent callers operating on different file types do not
	interfere with one another.

	Parameters:
	- delimiter: The delimiter or alias, or ``...`` to auto-determine.
	- file_name (str, optional): The file name to infer the delimiter from.

	Returns:
	str: The resolved delimiter.
	"""
	if delimiter is ...:
		if not file_name:
			# Nothing to infer from; fall back to the module default.
			return DEFAULT_DELIMITER
		name = _parsePartName(file_name)
		if name.ext in STRICT_EXTENSIONS:
			return _EXTENSION_DELIMITERS[name.ext]
		# Ignore a trailing compression extension so 'data.csv.gz' still
		# infers ',' rather than the tab fallback.
		lowerName = file_name.lower()
		base, _, ext = lowerName.rpartition('.')
		if ext in COMPRESSED_FILE_EXTENSIONS:
			lowerName = base
		if lowerName.endswith('.csv'):
			return ','
		elif lowerName.endswith('.nsv'):
			return '\0'
		elif lowerName.endswith('.psv'):
			return '|'
		else:
			return '\t'
	elif not delimiter:  # (a .csv file that a program wrote so holds tabs: read by its name, none of its rows would be found)
		return DEFAULT_DELIMITER
	elif delimiter == 'comma':
		return ','
	elif delimiter == 'tab':
		return '\t'
	elif delimiter == 'pipe':
		return '|'
	elif delimiter == 'null':
		return '\0'
	else:
		if len(delimiter) == 1 or '\\' not in delimiter:  # (as it is: decoded, any but an ASCII one became other characters, 5.29)
			return delimiter
		# (not by the codec's name: the registry would load a module for it, and after a chroot() none is found)
		return codecs.unicode_escape_decode(delimiter.encode('latin-1', 'backslashreplace'))[0]


#: The delimiters of one ASCII character, as which most lines are read: nothing is to be resolved, or looked for in a file (_processLine).
_ASCII = frozenset(map(chr, range(128)))


@functools.lru_cache(maxsize=None)
def _olderForms(delimiter):
	"""What 5.28 and older wrote between the cells of a ``.tsv``-family file in place of ``delimiter``, where that is not ASCII: its UTF-8 bytes
	taken for characters (U+2502 became U+00E2, U+0094, U+0082), by the command twice, by the library once (twice in a header given as a list, by 3.39
	three times), and once more by each copy() or pickle of a TSVZedLite: up to four times here, a copy of a copy's copy. The longer first; none where
	they hold ``delimiter`` itself, as for an ASCII one, and one from U+0080 to U+00BF, whose rows are found anyway."""
	once = delimiter.encode('utf8', 'surrogatepass').decode('latin-1')
	forms = [] if delimiter in once else [once]
	while forms and len(forms) < 4:
		forms.insert(0, forms[0].encode('utf8').decode('latin-1'))
	return tuple(forms)


def _fromOlder(line, delimiter):
	"""``line``, the text of a line of a ``.tsv``-family file, with ``delimiter`` in it where 5.28 or older wrote something else (_olderForms): 5.29 read
	their rows as keys alone, deletions, and its scrubs and rewrites dropped them. Only a line without ``delimiter`` can be theirs, so no row of
	two cells that a later version wrote is taken for one. (A lone key that holds such a text cannot be told from their row.)"""
	if delimiter not in line:
		for form in _olderForms(delimiter):
			line = line.replace(form, delimiter)
	return line


def _linesFromOlder(raw, delimiter, encoding):
	"""_fromOlder for the lines ``raw`` (bytes) that a scrub or a rewrite is to write again. One that ``encoding`` cannot hold so stays as it is."""
	if not _olderForms(delimiter):
		return raw
	encoding, lines = encoding or 'utf8', []
	for line in raw:
		try:
			text = line.decode(encoding, 'surrogateescape')
			now = _fromOlder(text, delimiter)
			lines.append(line if now == text else now.encode(encoding, 'surrogateescape'))
		except UnicodeError:
			lines.append(line)
	return lines

#: The exit has let go of every store (_closeStreamsToDaemons): from here on a daemon thread stays out of the streams (_say).
_daemonsOut = False
#: The daemon threads inside a print (_say).
_daemonsPrinting = set()
#: How long the exit waits for a daemon thread's print: bounded, a reader of the stream may never read it.
_DAEMON_PRINT_WAIT = 5.0


#: The prints that wait until their thread holds no file's lock any more (_say): its ident -> [(write, message)].
_unsaid = {}


def _sayUnsaid():
	"""What this thread did not say while it held a file's lock (_unlockFile)."""
	if _unsaid and not _heldHere(True):
		for write, message in _unsaid.pop(threading.get_ident(), ()):
			try:
				_say(write, message)
			except Exception:  # (a logger that fails: as _warn has it)
				eprint(message)


def _say(write, message):
	"""Run ``write()``, the print of ``message``: the prints of a store's thread pass here (``eprint``, ``_warn``, the
	store's own). Not ``format_bytes`` and ``get_resource_usage``, which no store thread calls, nor the ``logger.teelog`` calls
	of ``tsvz serve``'s handler, which has its own threads. The interpreter's end freezes a
	daemon thread (a store's writer) where it stands, and one frozen inside a print keeps the stream's lock, so the last
	flush dies with ``Fatal Python error: _enter_buffered_busy``. Once the exit has passed _closeStreamsToDaemons a daemon
	thread never enters a stream: ``message`` goes to file descriptor 2 by a system call, which holds no lock.
	While the thread holds a file's lock, it is kept until that is let go of: a pipe that is full and that nobody reads holds a print up, and
	would hold up every other program that waits for the lock. (Not while the program itself holds it, get_file_obj(): that can be until it ends, and then nothing was said.)"""
	if _heldHere(True):
		_unsaid.setdefault(threading.get_ident(), []).append((write, message))
		return
	_sayUnsaid()  # (of a file that was closed without an unlock)
	me = threading.current_thread()
	if not me.daemon:
		return write()
	_daemonsPrinting.add(me)  # (before the look at _daemonsOut, which the exit sets before it looks here)
	try:
		if not _daemonsOut:
			return write()
	finally:
		_daemonsPrinting.discard(me)
	try:
		os.write(2, (message + '\n').encode('utf8', 'replace'))
	except OSError:
		pass


def _closeStreamsToDaemons(wait=None):
	"""Keep daemon threads out of the streams from here to the interpreter's end (_say), and wait for a print under way,
	``wait`` seconds (None: _DAEMON_PRINT_WAIT) at most (is_alive(): a thread a fork left behind in one is not there to end it)."""
	global _daemonsOut
	_daemonsOut = True
	deadline = time.monotonic() + (_DAEMON_PRINT_WAIT if wait is None else wait)
	while any(thread.is_alive() for thread in list(_daemonsPrinting)) and time.monotonic() < deadline:
		time.sleep(0.001)


def _printOrDrop(*args, **kwargs):
	"""print(), but a message ends no write and no close(): one the stream cannot encode (a directory's name in a path) is
	escaped, and one no stream takes (a daemon closed them) is dropped."""
	with contextlib.suppress(Exception):
		try:
			print(*args, **kwargs)
		except UnicodeEncodeError:
			print(*(str(arg).encode('ascii', 'backslashreplace').decode() for arg in args), **kwargs)


def eprint(*args, **kwargs):
	stream = kwargs.setdefault('file', sys.stderr)
	if stream is not None:  # (None where the program was started with it closed: print() would take standard output for it, which is the program's)
		_say(lambda: _printOrDrop(*args, **kwargs), ' '.join(str(arg) for arg in args))

def _codecWriteOptions(codec, compressLevel):
	"""The keyword arguments ``codec``'s ``open()`` and ``compress()`` take to write at ``compressLevel``."""
	codec = _CODEC_NAMES.get(codec, codec)
	if codec == 'zstd':  # a content checksum on every frame (spec §16.8)
		parameter = _codecModule(codec).CompressionParameter
		return {'options': {parameter.compression_level: compressLevel, parameter.checksum_flag: 1}}
	return {_CODECS[codec][2] if codec else 'compresslevel': compressLevel}


def _openUntruncated(fileName):
	"""Open ``fileName`` for reading and writing at offset 0, creating it when missing (the file's ``_tsvzMade`` is then
	True), without emptying it.

	A rewrite opens it so and empties it only once it holds the file lock: opening it with 'wb' empties it
	before the lock is taken, under another writer that holds it, and for good when the lock then fails.
	"""
	made = []

	def opener(path, flags):
		try:
			return os.open(path, flags)
		except FileNotFoundError:
			made.append(True)
			return os.open(path, flags | os.O_CREAT, 0o666)
	f = open(fileName, 'r+b', opener=opener)
	f._tsvzMade = bool(made)
	return f


def _openToAppend(fileName):
	"""``fileName`` opened as 'a+b' opens it, but never created: a missing file raises FileNotFoundError."""
	return open(fileName, 'a+b', opener=lambda path, flags: os.open(path, flags & ~os.O_CREAT))


def _compressedWriter(fileName, raw, compressLevel=1):
	"""A writer that compresses into the open file ``raw`` with the codec ``fileName`` names, or None for none.
	Its ``_tsvzRaw`` is ``raw``, which closing it does not close (release_file_obj closes both)."""
	codec = _fileCodec(fileName)
	if not codec:
		return None
	writer = _codecModule(codec).open(raw, 'wb', **_codecWriteOptions(codec, compressLevel))
	writer._tsvzRaw = raw
	return writer


class _DropKey(list):
	"""An item of a legacy store's queue: ``[key]``, a delete a line cannot say (a lone key is a row in a one-column
	file). A whole read's replay applies it as a delete; the commit that meets it makes the rewrite that takes every
	line of the key out of the file (_legacyDropLines)."""


class _RewriteRows(object):
	"""What a legacy rewrite writes after its header: the lines ``first`` (bytes), then the rows of a flat snapshot
	of memory, each encoded as it is written, then the lines ``tail`` (bytes), all without their newline; '#'-prefixed
	keys are in-memory only (comments / internal), never written.

	The snapshot is every row's cells in one list (``cells``) and each row's count in an array (``lengths``), made
	from ``values`` (the rows as _snapshotForRewrite listed them; those of '#' keys left out) in one pass that takes each
	row's cells once, so the two always agree: 8 bytes a cell and 4 a row, not the rows' bytes. check() encodes
	every row of it, dropping each, and raises the TSVZEncodeError of one that cannot be written, before anything
	is: it encodes the cells as they are, joined, and sanitizes (_sanitize) only a row that fails so, for the error
	naming its cell (sanitizing replaces only characters every encoding has with ASCII tokens, so it changes no
	row's fate, and the warnings it prints for a reserved token are printed once, by the write). Under an
	``errors`` handler that never raises, there is nothing to check.

	The write encodes the same cells again, so it writes exactly what was checked: a row another thread changes
	in place after the snapshot is written as it was then.
	"""

	widened = False  # the lines were widened to the store's header (_legacyWidened): memory reads the file again after

	def __init__(self, first, values, delimiter, encoding, errors, header, tail=()):
		self.first = first
		self.tail = tail  # lines written after every row
		cells = []
		lengths = array.array('I')
		extend, append = cells.extend, lengths.append
		for value in values:
			if value and not str(value[0]).startswith('#'):
				before = len(cells)
				extend(value)
				append(len(cells) - before)
		self.cells = cells
		self.lengths = lengths
		self.encode = functools.partial(_encodeRow, delimiter=delimiter, encoding=encoding, errors=errors, header=header)
		self.delimiter = delimiter
		self.encoding = encoding or 'utf8'
		self.errors = errors

	def _rows(self):
		"""Each row of the snapshot, as a tuple or a list of its cells."""
		cells, lengths = self.cells, self.lengths
		if lengths and lengths.count(lengths[0]) == len(lengths):
			return zip(*[iter(cells)] * lengths[0])  # every row as wide (the column count): cut in C
		return self._slices()

	def _slices(self):
		cells = self.cells
		start = 0
		for count in self.lengths:
			end = start + count
			yield cells[start:end]
			start = end

	def check(self):
		if not _mayRaise(self.errors):
			return
		encode, delimiter, encoding, errors = self.encode, self.delimiter, self.encoding, self.errors
		for row in self._rows():
			try:
				delimiter.join(row).encode(encoding, errors)
			except (UnicodeEncodeError, TypeError):
				encode(_sanitize(row,delimiter=delimiter))  # raises naming the cell, unless sanitizing it helped

	def __iter__(self):
		for line in self.first:
			yield line
		encode, delimiter = self.encode, self.delimiter
		for row in self._rows():
			yield encode(_sanitize(row,delimiter=delimiter))
		for line in self.tail:
			yield line


class _LinesFile(object):
	"""The lines ``lines`` (bytes, without their newline) read as an open binary file is (readline, iteration, tell),
	without joining them into a second copy."""

	def __init__(self, lines):
		self._lines = lines
		self._next = 0
		self._pos = 0

	def readline(self, *args):
		if self._next >= len(self._lines):
			return b''
		line = self._lines[self._next] + b'\n'
		self._next += 1
		self._pos += len(line)
		return line

	def __iter__(self):
		return self

	def __next__(self):
		line = self.readline()
		if not line:
			raise StopIteration
		return line

	def tell(self):
		return self._pos


def _fileDefaultsAtEnd(lines, width, delimiter, encoding, consumed, strict, start=()):
	"""The defaults the legacy ``lines`` leave in effect at their end, read from ``start`` (none: what the lines
	themselves say; a store's given defaults: what its reader ends with): their #_defaults_# lines alone, in order,
	through _processLine at ``width`` and ``strict``, as a store's reader takes them; line 1 left out when that reader
	takes it for its header (``consumed``). Without the empty cells at the end; [] when they set none."""
	defaults = list(start)
	enc = encoding or 'utf8'
	marks = _inLine(DEFAULTS_INDICATOR_KEY, enc), DEFAULTS_INDICATOR_KEY.encode(enc)  # (utf-8-sig: a line can begin with a mark)
	for line in (itertools.islice(lines, 1, None) if consumed else lines):
		if line.lstrip(b'\x00').startswith(marks):
			_processLine(line.decode(enc, errors='replace') + '\n', {}, width, strict=strict, delimiter=delimiter,
						 defaults=defaults)  # (a line with its newline, as the reader gets it)
	return _trimmedCells(defaults)


def _trimmedCells(cells):
	"""``cells`` without the empty cells at its end."""
	cells = list(cells)
	while cells and not cells[-1]:
		cells.pop()
	return cells


def _fileIdentity(st):
	"""``(st_dev, st_ino)`` of the os.stat_result ``st``: which file it is; (None, None) where the platform gives no
	inode number."""
	return (st.st_dev, st.st_ino) if st.st_ino else (None, None)


def _sha256():
	"""A new digest for what a store or a handler has read of a file, by which it tells what others append from any other change.
	hashlib is imported where it is used: a program that follows, scrubs or clears no file, and meets no checksum but crc32, does without it. It
	loads OpenSSL, on Python 3.14 0.8 MB of a process's own memory and 4 MB that processes share."""
	import hashlib
	return hashlib.sha256()


def _knownNothing():
	"""What a legacy store knows its file holds (TSVZed._known) when it knows the file holds nothing, whichever file it is."""
	return (None, None), 0, _sha256()


class _LoadStopped(BaseException):
	"""A load whose waiter a Ctrl-C took away stops (TSVZed._call): raised on the writer thread, where _runRequests keeps
	it, and never seen elsewhere. A BaseException, so no ``except Exception`` on the way reports it as a failure."""


class _Stopped(object):
	"""Stands in for the file a load job reads once its waiter left (TSVZed._call): each read stops the load. Its methods
	are named, not a __getattr__, which would raise out of a hasattr() that tools make on the module's globals."""
	__slots__ = ()

	def read(self, *args):
		raise _LoadStopped

	readline = seek = fileno = read  # (what _HashingReader, and a read loop, ask of its file)


_STOPPED = _Stopped()


class _HashingReader(object):
	"""The open binary file ``f``, read through it: what is read is hashed (``digest``) and counted (``size``), so
	that what a read parsed is what the store then knows the file holds, byte for byte, even when another writer
	appends meanwhile. A codec's reader reads through it too."""

	def __init__(self, f, digest=None):
		self.f = f
		self.digest = digest or _sha256()
		self.size = 0
		self.at = 0  # the offset in ``f``: a codec's reader seeks back (_checkedMembers), and bytes are hashed once

	def _took(self, data):
		new = self.at + len(data) - self.size  # bytes past the most read so far
		self.at += len(data)
		if new > 0:
			self.digest.update(data if new == len(data) else data[len(data) - new:])
			self.size += new
		return data

	def seek(self, offset, whence=io.SEEK_SET):
		"""Seek ``f``, back to bytes already read (they are not hashed again) or to the end of what was read."""
		self.at = self.f.seek(offset, whence)
		return self.at

	def read(self, size=-1):
		return self._took(self.f.read(size))

	def readline(self, size=-1):
		return self._took(self.f.readline(size))

	def fileno(self):
		return self.f.fileno()

	def __iter__(self):
		return self

	def __next__(self):
		line = self.readline()
		if not line:
			raise StopIteration
		return line

	def tell(self):
		return self.at

	def close(self):
		pass  # (``f`` is its opener's)


def _fileKnown(fd, end=None):
	"""``(identity, size, sha256)`` of the first ``end`` bytes (default: all) the open file descriptor ``fd`` holds,
	read through it: a buffer over it, which a failed write may have left holding bytes, is not flushed (the file is
	closed right after)."""
	st = os.fstat(fd)
	end = st.st_size if end is None else end
	digest = _sha256()
	size = 0
	os.lseek(fd, 0, os.SEEK_SET)
	while size < end:
		chunk = _read(fd, min(1 << 20, end - size))
		if not chunk:
			break
		digest.update(chunk)
		size += len(chunk)
	return _fileIdentity(st), size, digest


def _readAfter(f, known, rest=True, asRead=False):
	"""``(rest, known, endsLine)``: what the open binary file ``f`` holds after the bytes ``known`` (``(identity,
	size, digest)``) says it holds, what is known of it once that is read, and whether what follows begins a line: those
	bytes end one or are none, or it begins with their last line's end, as an append of TSVZ's own does. (Not where they end in a zero byte, as a loss of
	power can leave a line: with its end it is a damaged one, which was read as a row or a deletion without.) None when
	``known`` is None, or the file is not one that begins with them: another file (an
	identity of None stands for any), shorter, or other bytes there. Without ``rest`` nothing of what follows is read (b'').
	``asRead``: the file was not written to since a scrub read it, and its last line may have no end: ``known`` has one there, in the place of zero bytes (_legacyRawLine, _linesKnown)."""
	if known is None:
		return None
	identity, size, digest = known
	if identity[1] is not None and _fileIdentity(os.fstat(f.fileno())) != identity:
		return None
	reader = _HashingReader(f, _Crc32() if isinstance(digest, _Crc32) else None)
	f.seek(0)
	last = b''
	while reader.size < size - asRead:
		chunk = reader.read(min(1 << 20, size - asRead - reader.size))
		if not chunk:
			return None  # shorter now
		last = chunk[-1:]
	if asRead:
		last = reader._took(f.read(1).strip(b'\0') or b'\n')
	if reader.digest.digest() != digest.digest():
		return None
	rest = reader.read() if rest else b''
	return rest, (_fileIdentity(os.fstat(f.fileno())), reader.size, reader.digest), not size or last == b'\n' or last != b'\0' and rest[:1] == b'\n'


def _decodeMembers(codec, data):
	"""``(text, damage)``: what ``data`` (members or frames of ``codec`` one after another, such as what other
	processes appended to a legacy file after a damage) holds, read as a compressed legacy file is read
	(_checkedMembers: the members that pass their check), and a note for each place it is damaged (an
	empty list when it is not)."""
	damage = []
	return b''.join(_checkedMembers(io.BytesIO(data), codec, damage)), damage

# What fsync(2) fails with on a file it cannot sync, whose data is written all the same: EINVAL ("fd is
# bound to a special file which does not support synchronization"), ENOTSUP / EOPNOTSUPP (some FUSE and network
# file systems). Not EIO, ENOSPC or EDQUOT: those mean the data may not be on disk; nor EROFS, which the manual names beside
# EINVAL: ext4 answers it once a disk error has made it read-only, between the write and its sync (5.29).
_FSYNC_UNSUPPORTED = frozenset([errno.EINVAL] + [getattr(errno, name) for name in ('ENOTSUP', 'EOPNOTSUPP') if hasattr(errno, name)])


def _fsync(fd):
	"""os.fsync(fd), which does nothing where the file system cannot sync (_FSYNC_UNSUPPORTED)."""
	try:
		os.fsync(fd)
	except OSError as e:
		if e.errno not in _FSYNC_UNSUPPORTED:
			raise


#: What one write puts into a file whole or not at all, whatever ends the program or the machine: the kernel copies a write page by page and looks
#: for a SIGKILL between two, and a disk takes no less at once (4 KiB is the smallest page there is).
_PAGE = 4096

@contextlib.contextmanager
def _unlessStopped(but=()):
	"""Pass over an error of the file system, and no other: what a signal handler raises can be an OSError too (a time limit's TimeoutError), one without a number.
	``but``: a kind that is raised with one too."""
	try:
		yield
	except OSError as e:
		if e.errno is None or isinstance(e, but):
			raise


#: What a write fails with where there is no room for it.
_NO_ROOM = frozenset(getattr(errno, name) for name in ('ENOSPC', 'EDQUOT', 'EFBIG') if hasattr(errno, name))

#: The lines of a text that say how the rows behind them are read.
_SAYS = re.compile(br'^[\xef\xbb\xbf\0]*#_(?:defaults|strip_trailing_whites|fill_empty_with_default)_#[^\n]*\n', re.M | re.I)

#: The lines at the start of a text up to its first one with a key, from which a reader takes the column count.
_HEAD = re.compile(br'(?:(?:#(?!_defaults_#)[^\n]*|[\0\t\r ]*)\n)*[^\n]*\n')


def _roomFile(fd, path):
	"""``(name, st)``: the file in which _tryRoom writes for the file ``path``, open as ``fd``, and the os.stat of the latter. One name for each file, by its number, beside it (where a
	link leads, the file grows; no part has such a name, spec §17). What an older kill left there is removed first: it takes room."""
	path = os.path.realpath(path)
	with contextlib.suppress(AttributeError), _unlessStopped():  # (mergerfs joins several file systems, and would make it on any of them)
		path = os.fsdecode(os.getxattr(fd, 'user.mergerfs.fullpath'))
	there = os.stat(path)
	name = os.path.join(os.path.dirname(path), '.tsvz-room-{}'.format(there.st_ino))
	with _unlessStopped():
		os.unlink(name)
	return name, there


def _tryRoom(name, there, pieces):
	"""Write ``pieces`` into the new file ``name`` (_roomFile), sync it, empty it and remove it: a user's quota on a server, what a disk keeps back for root and what a client
	rounds up show in no figure, only in a write. An ENOSPC or an EDQUOT of that is raised, before a byte of the store has changed. All else says nothing of the room: no file can
	be made there, it would not be the store's (``there``: on another file system, or of another owner or group, who would pay for it), a size limit or another error stops the
	write. Nothing is removed while it is open (NFS renames such a file, and a kill can leave that name for good; 9p and SMB can answer no fstat for it), so a kill can leave
	the file, until the next rewrite of the store."""
	try:
		trial = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
	except OSError as e:
		if e.errno is None:  # (a signal handler's: _unlessStopped)
			raise
		return
	try:
		try:
			with _unlessStopped():  # (whose quota it is; only root may give a file away)
				os.fchown(trial, there.st_uid, there.st_gid)
			made = os.fstat(trial)
			if (made.st_dev, made.st_uid, made.st_gid) == (there.st_dev, there.st_uid, there.st_gid):
				for piece in pieces:
					_writeAll(trial, piece)
				_fsync(trial)
		finally:
			try:
				with _unlessStopped():
					os.ftruncate(trial, 0)  # (a child that was forked meanwhile holds it open)
			finally:
				os.close(trial)  # (NFS can say only here that there is no room)
	except OSError as e:
		if e.errno is None or e.errno != errno.EFBIG and e.errno in _NO_ROOM:
			raise
	finally:
		with _unlessStopped():
			os.unlink(name)


def _lookForRoom(fd, path, pieces, again, jobList=False):
	"""Raise ENOSPC (or EDQUOT) where there is no room for ``pieces`` behind what the file ``path``, open as ``fd``, holds, nor, on btrfs and ZFS (_ROOM_TWICE), and for a
	``jobList`` on a mount that a server keeps (_KEPT_BY_SERVERS), for ``again`` as well: by the file system's own figure, and then, where a write over what a file holds may need
	new room too (not _writesInPlace), by a trial (_tryRoom), for what no figure shows. A write finds out only once it has taken all that there is, and what other programs write
	there just then fails."""
	trial = None
	if not _writesInPlace(fd):
		if _mountType(fd) in (_ROOM_TWICE | _KEPT_BY_SERVERS if jobList else _ROOM_TWICE):  # (jobList: a `pop` or `delete` in a file of one column)
			pieces = pieces + [again]
		if path:
			with _unlessStopped():  # (the store cannot be looked at: no trial)
				trial = _roomFile(fd, path)
	look = getattr(os, 'fstatvfs', None)  # (Windows has none)
	room = look and look(fd)
	if room and room.f_blocks:  # (some network and FUSE file systems count nothing)
		free = (room.f_bavail - 1) * room.f_frsize  # (an NFS client counts in blocks of its write size, and rounds up: one less is what there is for sure)
		if free < sum(map(len, pieces)):
			raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
	if trial:  # (behind the figure: a trial that has to fail takes the last room there is from others)
		_tryRoom(*trial, pieces)


#: The mounts that a server keeps: it (or the host of a virtual machine) may keep a file on one that writes each block anew. OrangeFS is pvfs2.
_KEPT_BY_SERVERS = frozenset((
	'nfs', 'nfs4', 'cifs', 'smb3', 'lustre', 'gpfs', 'beegfs', 'ceph', 'fuse.ceph-fuse', 'afs', 'pvfs2', 'wekafs', 'panfs', 'fuse.sshfs', 'fuse.glusterfs', '9p', 'virtiofs'))

#: The file systems where a write over what a file holds needs new room, by the type that Linux gives their mounts. On a full disk a rewrite over the old text
#: can stop half way there, and putting that back finds no room either (btrfs, up to 5.33: half the rows gone). tsvz-rs has the same list (src/parts.rs):
#: change both. Not in it: other FUSE mounts, which hand a write on to a file system that they do not name (mergerfs does), and overlays (_writesInPlace).
_WRITES_ANEW = frozenset(('btrfs', 'zfs', 'bcachefs')) | _KEPT_BY_SERVERS  # (the first three write each block anew)

#: Where a rewrite looks for room for its new text a second time, beside the copy (_lookForRoom): btrfs and ZFS, and an overlay, which gets there only where it counts no
#: inodes and lies on one of them; and a `delete` or a `pop` in a file of one column, a job list, on a mount that a server keeps (_KEPT_BY_SERVERS): a line that such a
#: rewrite leaves half made is a job that a later `pop` hands out. Everywhere else the copy's room is enough: a server that writes each block anew can still stop such a
#: rewrite half way, and to ask for twice would refuse what goes through on the others. tsvz-rs has the same rule (src/parts.rs): change both.
_ROOM_TWICE = frozenset(('btrfs', 'zfs', 'overlay', 'fuse.fuse-overlayfs'))


def _mountType(fd):
	"""The type of the mount that the open file is on, as Linux names it ('ext4', 'nfs4', 'fuse.sshfs'); None where it cannot be found out. By the number of its
	mount, which /proc gives from Linux 3.15 on, and CentOS 7's 3.10 from 7.2: a device number does not lead to a btrfs subvolume's. (statfs(2) would need ctypes, which
	a Python built without libffi lacks.)"""
	try:
		with open('/proc/self/fdinfo/{}'.format(fd), 'rb') as info, open('/proc/self/mountinfo', 'rb') as mounts:
			number = re.search(br'^mnt_id:\s*(\d+)$', info.read(), re.M).group(1)
			kind = re.search(br'^%s .*? - (\S+) ' % number, mounts.read(), re.M).group(1).decode('ascii', 'replace')
		if kind != 'fuse.mergerfs':
			return kind
		with open(os.getxattr(fd, 'user.mergerfs.fullpath'), 'rb') as kept:  # (it joins several file systems, and says where on one of them the file is)
			return _mountType(kept.fileno())
	except (OSError, AttributeError) as e:  # (no /proc, an older kernel, or a mount that this process does not see)
		if getattr(e, 'errno', 0) is None:  # (a signal handler's: _unlessStopped)
			raise
		return None


def _writesInPlace(fd):
	"""Whether a write over what the open file holds takes no new room, as on ext4, XFS and tmpfs; what is not known to need some is taken for such a one."""
	kind = _mountType(fd)
	if sys.platform == 'darwin' or kind in _WRITES_ANEW:  # (a Mac's APFS writes each block anew)
		return False
	return kind not in ('overlay', 'fuse.fuse-overlayfs') or os.fstatvfs(fd).f_files > 0  # (it gives the figures of what it lies on: btrfs counts no inodes)


def _served(fd):
	"""The type of the mount that the open file is on (_mountType), where a client goes by what it knows of a file's length for a while, though another host has appended to it since: NFS and SMB. Else
	None. (Lustre, GPFS and Ceph say that they keep their hosts agreed; none of the others was looked at.)"""
	kind = _mountType(fd)
	return kind if kind in ('nfs', 'nfs4', 'cifs', 'smb3') else None


#: The descriptors that are read past the pages of an NFS client until their lock is let go of (_readsPast): fd -> (the flags that it had before, those that it has).
_PAST, _DIRECT = {}, getattr(os, 'O_DIRECT', 0)


def _readApart(fd, length):
	"""os.read() for a file that is read past the client's pages (_readsPast): into memory that nothing else uses and that a fork() shares. Into Python's own, such a read is not to run beside
	a fork() in another thread (open(2), O_DIRECT): who writes to a page of it then, and any object may lie there, gets a copy, and what the server sends goes to the old page. Rows were lost so."""
	try:
		there = mmap.mmap(-1, length)
	except OSError as e:  # (ENOMEM, or EAGAIN: it says nothing of the file, as os.read()'s MemoryError does. As an OSError it passed for damage: mapToFile() wrote over what others had appended)
		if e.errno is None:  # (a signal handler's: _unlessStopped)
			raise
		raise MemoryError(str(e))
	with there:
		return there[:os.readv(fd, [there])]


def _readsApart(f):
	"""Have the open binary file ``f`` fill its buffer by _readApart from now on."""
	fd = f.fileno()

	def readinto(buffer):
		data = _readApart(fd, len(buffer))
		buffer[:len(data)] = data
		return len(data)
	f.raw.readinto, f.raw.readall = readinto, lambda: b''.join(iter(functools.partial(_readApart, fd, _CHUNK), b''))


def _read(fd, length):
	"""os.read(), or _readApart where the file is read past the client's pages."""
	return _readApart(fd, length) if fd in _PAST else os.read(fd, length)


def _readsPast(f):
	"""Have the open file on NFS, which this thread has just locked, read past the pages that its client keeps, until the lock is let go of (_endPast), and ask for its end.

	Such a page can be one that was read by the length from before another host's append, with zero bytes for the rest, and the client takes it for right: a `popitem` moved them up in the place of
	jobs. Nor does the client drop one for a lock that it grants by itself, as while the server has left the file to it (NFSv4). And as it takes a lock it forgets the length, but the answer to another
	program's open() or stat(), which the server gave before, can come behind the lock: an append then went over the rows that another host had added since. With O_DIRECT set each look at the end
	asks the server, and no older answer counts any more."""
	if hasattr(f, 'raw'):  # (a text file, which get_file_obj() gives, has none: nothing reads it here)
		_readsApart(f)
	fd = f.fileno()
	flags, at = fcntl.fcntl(fd, fcntl.F_GETFL), os.lseek(fd, 0, os.SEEK_CUR)
	_PAST[fd] = flags, flags & ~os.O_APPEND | _DIRECT  # (not beside O_APPEND, which NFS refuses)
	with _unlessStopped():
		fcntl.fcntl(fd, fcntl.F_SETFL, _PAST[fd][1])
	os.lseek(fd, 0, os.SEEK_END)
	os.lseek(fd, at, os.SEEK_SET)


def _endPast(fd):
	"""Undo _readsPast: as the lock is let go of, where nothing more is read under it, or where the program that uses TSVZ gets the file."""
	past = _PAST.pop(fd, None)
	if past:
		with _unlessStopped():
			fcntl.fcntl(fd, fcntl.F_SETFL, past[0])


def _byPages(fd, act):
	"""``act()`` with the file open as before _readsPast: for a write, which would go to the server's disk a page at a time with O_DIRECT, and for a look that is to see the programs of this host alone."""
	past = _PAST.get(fd)
	if past is None:
		return act()
	fcntl.fcntl(fd, fcntl.F_SETFL, past[0])
	try:
		return act()
	finally:
		try:  # (who refuses O_DIRECT refuses it here too, and the write is made by now)
			fcntl.fcntl(fd, fcntl.F_SETFL, past[1])
		except OSError as e:  # (_unlessStopped's rule, without its cost: a cut makes these looks in a loop, and on 3.6 they came late enough to change what it saw)
			if e.errno is None:
				raise


def _onNfs(fd):
	"""Whether the open file is on an NFS mount of Linux."""
	if not _DIRECT:
		return False
	device = os.fstat(fd).st_dev
	if os.major(device):  # (a disk: a network mount's is 0, as tmpfs's, btrfs's and an overlay's)
		return False
	if device not in _SERVED:
		_SERVED[device] = _mountType(fd)
	return _SERVED[device] in _NFS


def _openToRead(path):
	"""``path``, open to be read, as every read of a store opens it: on NFS past the client's pages, one of which can be wrong behind a right length and time (_readsPast), for as long as the client
	likes. So what was read without the lock was right then; what came since within one step of the server's clock shows in no _specStamp, and is compared under the lock (_timesTell)."""
	f = open(path, 'rb')
	if _onNfs(f.fileno()):
		_readsApart(f)
		with _unlessStopped():
			fcntl.fcntl(f, fcntl.F_SETFL, _DIRECT)
			os.lseek(f.fileno(), 0, os.SEEK_END)  # (has the server asked for the length and times. An open() alone does not ask where another program of this user has the file open (NFSv4), nor with `nocto`:
			os.lseek(f.fileno(), 0, os.SEEK_SET)  # the client goes by what it knew then)
	return f


def _endsLine(f, size):
	"""Whether the first ``size`` bytes of the open file ``f`` end with a line end. (Under its lock on NFS that byte is read from the server, _readsPast, behind a write of this process too.)"""
	f.seek(size - 1)
	return f.read(1) == b'\n'


def _sizeNow(fd, asks=True):
	"""How long the open, locked file is: as its server has it, which a client of NFS (_readsPast) or SMB asks at a look at the end; or, not ``asks``, as this host sees it (on SMB that asks too)."""
	def look():
		return os.lseek(fd, 0, os.SEEK_END)
	return look() if asks else _byPages(fd, look)


def _writeAt(fd, at, data):
	"""Write ``data`` at the offset ``at`` of the file (unbuffered)."""
	os.lseek(fd, at, os.SEEK_SET)
	_byPages(fd, lambda: _writeAll(fd, data))


def _writeAtEnd(fd, end, data, codec=None):
	"""Write ``data`` behind the file, which a look found ``end`` bytes long, and not over what a program that takes no lock has appended since: with O_APPEND
	(Windows has no way to set it on an open file: there it goes where the file is seen to end just before). Returns where ``data`` begins, and where it ends. Where the
	write fails, what there is of it is cut off again, and no row before or behind it."""
	flags, begun = fcntl.fcntl(fd, fcntl.F_GETFL) if os.name == 'posix' else None, None
	try:
		if flags is None:
			end = os.fstat(fd).st_size
		else:
			fcntl.fcntl(fd, fcntl.F_SETFL, flags & ~_DIRECT | os.O_APPEND)
		os.lseek(fd, end, os.SEEK_SET)
		made = os.write(fd, data)
		begun = os.lseek(fd, 0, os.SEEK_CUR) - made
		_writeAll(fd, memoryview(data)[made:])
		if flags is not None:
			fcntl.fcntl(fd, fcntl.F_SETFL, flags)
	except BaseException:
		if flags is not None:  # (first: with the flag on each write of the cut would go behind the file, again and again)
			fcntl.fcntl(fd, fcntl.F_SETFL, flags)
		now = os.lseek(fd, 0, os.SEEK_CUR)
		if now > end:  # (else there is nothing of it)
			with _unlessStopped():  # (an error of the clean-up does not take the place of a Ctrl-C)
				_cutBehind(fd, now, max(now - len(data), end) if begun is None else begun, codec)  # (None: a Ctrl-C right behind the first write)
		raise
	return begun, begun + len(data)


def _writePlace(fd, end, place, codec, most, path=None):
	"""_writeAtEnd where a server keeps the file. An NFS client appends where it last saw the end, over what another host has put there since. So the last page of ``place`` goes in
	first, up to the end of one (such a client writes whole pages): what others append from then on comes behind it, and what had come before, ``most`` bytes at the most, stands in front, where
	the zero bytes begin. More than that, which the place would go over, is an error, which names ``path``, and what had come stays."""
	last, begun = (end + len(place) - 1) // _PAGE * _PAGE, None

	def begins():
		_sizeNow(fd)
		there = _readAt(fd, end, min(most + 10, last - end))  # (a compressed member ends with up to 9 zero bytes)
		if len(there.rstrip(b'\0')) > most:  # (too much: all of it is looked for, so that the cut below keeps it)
			there = _readAt(fd, end, last - end)
		n = len(there.rstrip(b'\0'))
		if codec and n:  # (a member can end with zero bytes of its own, 9 at the most)
			n = next((i for i in range(n, n + 10) if not _decodeMembers(codec, there[:i])[1]), n)
		return end + n
	try:
		_writeAt(fd, last, bytes(place[-1:]) * _PAGE)
		begun = begins()
		if begun - end > most:  # (with its path in the message and not as the error's file name: a pop then says which job it did not give)
			raise OSError(errno.EAGAIN, '{}: a program that takes no lock appended more than the rewrite has room for, so it is not made: run it again (some of what was appended can be lost)'.format(path or 'the file'))
		_writeAt(fd, begun, place[:last - begun])
	except BaseException:
		if _sizeNow(fd) > last:  # (else nothing of it is there, and what came is not to be taken for it. A write that is refused can lengthen a file on NFS all the same)
			with _unlessStopped():
				_cutBehind(fd, last + _PAGE, begins() if begun is None else begun, codec)
		raise
	return begun, last + _PAGE


def _readAt(fd, at, length):
	"""Up to ``length`` bytes from the offset ``at`` of the file (unbuffered)."""
	chunks = []
	if length > 0:
		os.lseek(fd, at, os.SEEK_SET)
	while length > 0:
		chunk = _read(fd, length)
		if not chunk:
			break
		chunks.append(chunk)
		length -= len(chunk)
	return b''.join(chunks)


def _passedOver(length, codec):
	"""``length`` bytes that every reader passes over, in pieces of a page: zeros in a compressed file, else comments, a line each. What is left of such a line in
	front of a text that ends within it is a comment too. (Empty lines cost a reader more: a million of them some 1.7 s.)"""
	page = b'\0' * _PAGE if codec else b'#' * (_PAGE - 1) + b'\n'
	return [page] * (length // _PAGE) + [page[_PAGE - length % _PAGE:]]


def _piece(fd):
	"""How much _fillIn and _restore write with one call: a page. On an NFS or SMB mount that is `sync` as much as the mount writes with one, a _CHUNK at the most: each call waits for
	the server there, and page by page a rewrite of 1 MB held the lock for 4 s. (Nowhere else: a kill ends a write between two pages, and within a piece that leaves the front of it, and
	so a line made of the pieces of two: in a job list one more job, which every later rewrite keeps.)"""
	mount = os.fstatvfs(fd) if _served(fd) else None
	return min(max(mount.f_frsize // _PAGE, 1) * _PAGE, _CHUNK) if mount and mount.f_flag & os.ST_SYNCHRONOUS else _PAGE


def _fillIn(fd, at, text, lines=False, own=None):
	"""Write ``text`` at ``at``, over what every reader passes over, its last page (_piece) first: a key's last line, which counts, is there before its others. A line that
	goes on from the page before is a piece of one until that page is there: so long it goes on what is passed over; where that is many ``lines`` it gets a `#` of its own.
	``own``: how much of the text has one line for each key; the rest goes page by page everywhere, or a kill could leave a key's older line alone."""
	piece, end = _piece(fd), at + len(text)
	while end > at:
		size = _PAGE if own is not None and end > at + own else piece
		begin = max(at, (end - 1) // size * size)
		mark = b'#' if lines and begin > at and text[begin - at - 1:begin - at] != b'\n' else b''
		_writeAt(fd, begin - len(mark), mark + text[begin - at:end - at])
		end = begin


def _hide(fd, length, first, fill):
	"""Write ``first`` over the start of the file, and the byte ``fill`` over all that follows up to ``length``, a piece at a time: no copy of a large text is made for it."""
	_writeAt(fd, 0, first.ljust(min(length, _CHUNK), fill))
	for at in range(max(len(first), _CHUNK), length, _CHUNK):
		_writeAt(fd, at, fill * min(_CHUNK, length - at))


def _behindText(text):
	"""What goes behind ``text`` where more of an old one may stand there, whose line may go on: a `#`, so that this is passed over, on a line of its own."""
	return b'#' if not text or text.endswith(b'\n') else b'\n#'


def _layOver(fd, text, delimiter):
	"""Write ``text`` over the start of a longer file so that no piece of a line is left wherever a kill cuts it: first one line, behind the lines of the text from which a
	reader takes the column count, that every reader passes over (a marker that none knows, spec §12.3: a comment could be taken for the header), up to the page in which
	the text ends; then that page, with _behindText; then the text in front of it (_fillIn). That page takes the place of the old one at once: so the last line of what
	others have appended, which has no end yet and is in no copy, is there at any time, but where it goes on from the page before or ends right at the end of one, or where the text is longer than what it goes
	over, so that the line is hidden before that page is written (a TSVZed's rewrite that takes its list over the end of a page). Where the line in front does not end before that page (it is longer than a page,
	or ends right at one's end), all goes in one write: laid over in part, a kill left a job that nobody wrote. (It is a whole job where a program writes the line end in front of
	each: `printf '\\njob' >> list`.)"""
	tail = _behindText(text)
	end, last = len(text) + len(tail), max(len(text) - 1, 0) // _PAGE * _PAGE
	if end > _PAGE:  # (else it goes in whole)
		head = _HEAD.match(text, 0, _PAGE)
		head = text[:head.end() if head else text.find(b'\n') + 1]
		if 0 < last <= len(head):  # (the line in front does not end before the last page: see above)
			_writeAt(fd, 0, text + tail)
			return
		hidden = last if end <= last + _PAGE else end  # (all, where the tail goes on into the next page)
		_hide(fd, hidden, (head + b'#_rewriting_#' + delimiter)[:hidden], b'#')
	_fillIn(fd, last, text[last:] + tail)
	_fillIn(fd, 0, memoryview(text)[:last])


def _inPages(text, says):
	"""The whole lines ``text`` with empty lines between them, so that no line that fits in a page goes over the end of one: whichever pages of it are
	there, in the file or on the disk, they hold whole lines. Where the text says how its rows are read (_SAYS), each page says it first,
	beginning with ``says``, what a reader takes before the first of those lines: its rows then read as they do in the text. b'': nothing is said."""
	pages, at, view = [], 0, memoryview(text)  # (slices of it are joined once: no copy of each)
	says = b'\n' + says if says and _SAYS.search(text) else b''  # (as long as the page before it is not there, a page's first line is a part of what is)
	while at < len(text):
		room = _PAGE * (1 + 2 * len(says) // _PAGE) - len(says)
		end = text.rfind(b'\n', at, at + room) + 1 or text.index(b'\n', at) + 1
		pages += says, view[at:end], b'\n' * (-(len(says) + end - at) % _PAGE)
		if says:
			says += b''.join(line.group() for line in _SAYS.finditer(text, at, end))
		at = end
	return b''.join(pages)


def _sameFirst(fd, codec, first):
	"""Whether line 1 of the open file, compressed in ``codec``, is that of the member ``first``, whatever program compressed it."""
	with open(fd, 'rb', closefd=False) as f:
		if fd in _PAST:
			_readsApart(f)
		f.seek(0)
		try:
			return _firstLineIn(f, codec) == _decodeMembers(codec, first)[0]
		except Exception as e:  # (no member of it passes its check: it has no text)
			_raiseNoMemory(e)
			return False


def _pieces(chunks, codec=None, memberSize=None):
	"""The text that ``chunks`` give, whole lines each, as a file compressed in ``codec`` holds it; as they are where it is not compressed (no copy of a large one
	is made). Else the lines up to the first that is no comment or empty (line 1 alone, mostly) make the first piece. (A member of its own goes over the start of
	the old file in one page and is whole there: a reader finds the header, and takes the column count from there and not from what comes to stand behind it.)
	Each chunk is let go of as the next is made."""
	chunks = iter(chunks)
	if not codec:
		return chunks
	pack = functools.partial(_compressBytes, codec, memberSize=memberSize)
	text = next(chunks, None)
	if text is None:
		return iter(())
	head = re.match(br'(?:(?:#(?!_)[^\n]*|[\0\t\r ]*)\n)*[^\n]*\n', text[:_PAGE])  # (a marker line ends them too)
	line = head.end() if head else text.find(b'\n') + 1
	return map(pack, itertools.chain((text[:line],), (text[line:],) if text[line:] else (), chunks))


#: The file systems of a host's own, to which nobody writes but by way of it: a lease (_alone) holds back whoever opens a file there.
_LOCAL = frozenset(('xfs', 'ext4', 'ext3', 'ext2', 'btrfs', 'zfs', 'bcachefs', 'f2fs', 'tmpfs', 'overlay', 'fuse.fuse-overlayfs'))


def _alone(fd, stays=True, reads=False):
	"""Take a lease of the open file (Linux: fcntl(2), F_SETLEASE). Returns whether that went: then no other program has it open, and who opens it, as a shell does for each `>>`, waits until the
	lease is given back (``stays`` False), or the file closed. None where the system does not say who has it open: of another user's file, or where it gives no leases.
	``reads``: of a file open for reading alone: then no program has it open for writing, and who opens it so waits."""
	try:
		# (Whoever waits has the kernel send this process a signal: SIGIO, which ends a program, unless another is named. This one is passed over. Named each time: a lease that is given back sets it back.)
		fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
		fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK if not stays else fcntl.F_RDLCK if reads else fcntl.F_WRLCK)
		return stays
	except OSError as e:
		if e.errno is None:  # (_unlessStopped)
			raise
		return False if e.errno == errno.EAGAIN else None


def _mayLease(fd):
	"""Whether a lease (_alone) is asked for: on a disk of this host's own, on a system that has them, and not where the program handles SIGURG, _alone's signal, itself: it would be
	called each time somebody waits."""
	return _mountType(fd) in _LOCAL and hasattr(fcntl, 'F_SETSIG') and signal.getsignal(signal.SIGURG) in (signal.SIG_DFL, signal.SIG_IGN)


def _leftBehind(path):
	"""Whether nobody goes on with the last line of the file, which has no end: no program has the file open for writing. Where the system does not say (a share, a Mac, another user's file),
	whether nothing has come for a minute (_awaitBlock). Not to be asked while this process has the file open for writing."""
	with contextlib.suppress(FileNotFoundError), open(path, 'rb') as f:
		gone = _alone(f.fileno(), reads=True) if _mayLease(f.fileno()) else None
		if gone:
			_alone(f.fileno(), False)  # (not by the close: a child forked in between keeps the lease, and the scrub's own open waits for it)
		return time.time() - os.fstat(f.fileno()).st_mtime >= _LONG_AGO if gone is None else gone
	return True  # (removed since it was read: who asks looks for that next)


#: How long the cut of a file looks for a good moment, in seconds, and then for any: others wait for it as long. How long nothing is to come to a compressed block before it counts as a killed
#: writer's (_atRest). And when a server is asked that is not to be asked (again).
_CUT_WAIT, _NEVER = 1, float('inf')


def _cutBehind(fd, end, stop, codec=None, beside=False):
	"""Cut the open file at ``stop``, once what programs that take no lock have appended behind ``end`` is moved up to there. Returns whether they have appended any, or had before
	(``beside``: during the rewrite).

	What comes between the last look at the end and the cut is lost. Where a program opens the file for each row, as a shell does for each `>>`, nothing does: the file is cut while nobody else has it open, and who opens
	it then waits (_alone; not on a share). Beside one that keeps it open (a logger, `done >> f`; or a shell that is held up right then) the cut comes in a pause of that program: once it has been still for a quarter to a half of the shorter of its last
	two pauses where that is 0.1 ms or more, else of the longest seen (2 to 4 ms at the most), or for 2 to 4 ms and 500 looks where none is known of which that part is 0.1 ms.
	(The shorter of two: of any two pauses in a row one is between the rows of a burst, where rows come in bursts. Where they come singly a part of the longest was over just as each next row was due once one pause
	had been twice as long as the others: 14 of 600 scrubs beside `gzip -c >>` for each row lost one. Not the last pause alone: `echo a >> f; echo b >> f` are some 40 us apart, and right behind the first of them was
	the worst moment: 104 of 200 scrubs beside a logger of two lines every 2 ms lost a row.) Where there is no such moment within _CUT_WAIT, some looks that find nothing are enough (one that asks a server), and
	after as long again one: the first that comes, which beside a program that never pauses, or while other threads compute, can be much later."""
	if stop >= min(end, os.lseek(fd, 0, os.SEEK_END)):  # (nothing is to go, or another program has cut the file)
		return beside
	served, began = _served(fd), time.monotonic()
	slow = served and os.fstatvfs(fd).f_flag & os.ST_SYNCHRONOUS  # (each write waits for the server)
	# (what a pause is divided by: behind half of it the next row is still as far away as the last, and the rows of one burst come closer on each other than a quarter. By the clock, as a wait
	# of a fixed length ends with the pause of each program that pauses as long, right as its next row comes)
	part = 2 + began * 1e6 % 1000 / 500
	# When the server is asked next; when the last row was seen, and the last look that found none; the longest time between those two; how many looks have found none since that row; the time that
	# the quickest look took (from one that found none to the next; 0: not known yet)
	ask, last, quiet, pause, looks, quick = 0 if served else _NEVER, began, began, 0, 0, 0
	gap = near = 0  # (the last pause, and the shorter of the last two: on NFS and SMB it was not measured)
	alone, local = False, _mayLease(fd)
	while True:
		now = time.monotonic()  # (before the look: a stall of this process is no pause of theirs)
		over, late = now > began + _CUT_WAIT, now > began + 2 * _CUT_WAIT
		if late:
			ask = _NEVER  # (rows of another host have come at each question)
		asks = now >= ask
		sees = asks or ask == _NEVER
		# (30 looks take some 40 us: a program that does not pause appends every 1 to 10 us, and one look alone can come while neither of the two runs. With 10 of them 19 of 700 rewrites
		# beside such a program lost a row, with 30 of them 5. One that asks a server takes some 0.5 ms. Where each takes long, three take longer than those 30 do: on a slow mount 30
		# were longer than the pauses of a program that appends 50 rows a second, and the cut came after 2 s. 500 looks and 2 ms: then a row comes in the cut once in 500 times at the most.)
		few, long = 3 if asks or quick > 0.00002 else 30, 0.001 * part
		still, least = (min(near / part, long), min(few, 10)) if near >= 0.0001 and not served else (min(pause / part, long), few) if pause / part >= 0.0001 else (long, 500)
		alone = alone or local and _alone(fd)
		ready = alone or sees and (not beside or now - last >= still and looks >= least or over and (asks or looks >= few) or late)
		if ready and not (alone or asks or slow or late):
			with _unlessStopped():  # (as it is there: an append at work ends before this write, and is seen; the cut would wait for it too, and take its row. A full btrfs has no room for it)
				_writeAt(fd, 0, _readAt(fd, 0, 1))
		# (A read waits for an append at work too, in an NFS client from Linux 4.8 on, but not as well: 8 of 900 scrubs lost a row with it, none with the write. Where the write takes
		# milliseconds, though, the next row of a program that does not pause came within it each time, and no look was empty for minutes.)
		size = _sizeNow(fd, asks)
		if size < stop:  # (another program has begun the file anew meanwhile, `awk ... > store`: what is there is its own, and a cut would put zero bytes behind it)
			return True
		if ready and size <= end and not ((asks or slow) and _readAt(fd, end, 1)):
			os.ftruncate(fd, stop)
			if alone:  # (else it goes as the file is closed)
				_alone(fd, False)
			return beside
		if asks:
			ask = 2 * time.monotonic() - now  # (and then for as long not: a row that is seen meanwhile is this host's)
		if size > end:
			more = _readAt(fd, end, size - end)
			_writeAt(fd, stop, more if codec else more + (_behindText(more) if end - stop > 1 else b'\n'))
			beside, end, stop = True, end + len(more), stop + len(more)
			# (the time of the row is taken here, after the look: held between the two for as long as the cut waits, this process took the row for an old one and cut right behind it. A program on this host also
			# waits for our write, which a server can take milliseconds to sync: its next row is as far away from there)
			near, gap = min(gap, quiet - last), quiet - last
			pause, last, looks = max(pause, gap), time.monotonic(), 0
			if not asks:
				ask = _NEVER  # (this host sees its own rows as they come; to ask has them synced first, and more come meanwhile)
		elif sees:
			if looks:
				quick = min(quick or _NEVER, now - quiet)
			quiet, looks = now, looks + 1


def _restore(fd, at, old):
	"""Make the file hold the bytes ``old`` at ``at`` again, after a write over them that failed: page by page (_piece), the last one first, and only where it holds others.
	(What stopped that write stops this one too. A size limit, no sooner: nothing is left to undo behind it. A full disk that writes each block anew (btrfs) can stop
	it anywhere: the file is then as if that write had stopped sooner.)"""
	piece = _piece(fd)
	for i in reversed(range(0, len(old), piece)):
		page = old[i:i + piece]
		if _readAt(fd, at + i, len(page)) != page:
			try:
				_writeAt(fd, at + i, page)
			except OSError:
				if _readAt(fd, at + i, len(page)) != page:
					raise


def _putBack(fd, e, old, began, behind, stays, past, codec, copied):
	"""After the error ``e`` in a rewrite: make the open file hold again what it held, ``old`` (None: nothing went over that) and, from ``began`` on, ``behind``, up to
	``stays``, and then what others have appended behind ``past``, where this process's own bytes end. ``e`` says so then: it has the attribute ``unchanged``. Where
	that fails, and there is no copy (``copied``) with which the file says every row all the same, it is damaged, and the error says that. Returns whether it did not."""
	try:
		if old is None:  # (first: it needs no room)
			_cutBehind(fd, past, stays, codec, bool(behind))
		_restore(fd, began, behind)
		if old is not None:
			_restore(fd, 0, old)
			_fsync(fd)
			_cutBehind(fd, past, stays, codec, bool(behind))  # (last: rows of the old text that could not be put back stand there too)
		e.unchanged = True
		return True
	except OSError as undo:
		if old is None or copied:
			return False
		damaged = 'the rewrite failed ({!r}) and the old bytes could not be put back ({}): the file is damaged'.format(e, undo)
		if isinstance(e, Exception):
			raise OSError(getattr(e, 'errno', None) or undo.errno, damaged) from e
		_warn('TSVZ warning: ' + damaged)  # (an interrupt stays an interrupt)


def _writeText(fd, size, pieces, codec=None, delimiter=b'\t', says=b'', headed=False, keep=None, torn=0, seen=None, path=None, jobList=False):
	"""Make the open, locked file, compressed in ``codec``, hold the text ``pieces`` (_pieces) in place (spec §19.8), and sync it.
	``size``: how much of the file its writer knows. What stands behind that, or a program that takes no lock appends meanwhile, stays, byte for
	byte, behind the text. Returns ``(written, length, more)``: whether anything was, how long the text is there, and whether such bytes follow.

	Where the file only grows behind what it holds, or is only cut, that is all that is done. Else the text is written twice: behind the old one
	first, synced, then over it, synced, and the file is cut. Every reader takes a key's last line, so the file says every row at each step, to a reader
	that knows nothing of this (awk, 3.39) too: a kill or a power cut loses none and leaves nothing to repair, the file is only longer until its
	next rewrite. (A power cut in the second write, whose pages reach the disk in any order, can leave a row made of the pieces of two lines.)
	Line 1 is not in the first copy where it is the old one or the header (``headed``), which would be a row there; compressed, it then goes over
	alone and is synced before the rest, unless it is there already (over a page it goes into the copy too, unless it is a header alone). Where there is no room for
	the text twice, it is written over the old one at once, in one write from its start, but not where that needs a page more than there is; where even that may need room
	(_writesInPlace) nothing is, and the room is tried first beside ``path`` (_tryRoom). What fails, puts back what was there
	(_putBack) and raises. (A file that is not compressed and had no last line end keeps the one that it got.) An error of the cut or of the last sync undoes nothing: the text is
	on the disk by then. (Of the latter, ``wrote`` says how long the text is, as the file is what it was to be.)
	``says``: _inPages'. ``keep``: called with ``fd`` before the first change; where it gives False nothing is written. ``torn``: how many of the ``size``
	bytes, at their end, are of no line (a .tsvz part's, never committed).
	``seen``: how long the writer has seen the file: write nothing and return None where more has come since and ends within a line (a copy over the file, that goes on where it
	is, may write that).
	A compressed file has no line to pass over: zero bytes take its place, behind the member of line 1, and both texts are written last page first
	too. A reader leaves out a member that it meets part way, and reads on (_checkedMembers; up to 5.30 it stopped there).
	"""
	pieces = iter(pieces)
	first = next(pieces, b'')
	at = 0
	for piece in itertools.chain((first,), pieces):
		part = min(len(piece), size - at)
		old = _readAt(fd, at, part)
		if len(old) < part or not piece.startswith(old) or codec and 0 < part < len(piece):  # (no slice: a piece can be the whole text)
			break
		at, piece = at + part, piece[part:]
		if piece:
			break
	else:
		piece = b''
		if at == size:  # (it is there)
			return False, at, os.fstat(fd).st_size > size
	if keep is not None and not keep(fd):
		return False, size, os.fstat(fd).st_size > size
	came, served = False, _served(fd)
	end = _sizeNow(fd)
	if at == size == end and (codec or not at or _readAt(fd, at - 1, 1) == b'\n'):
		past = size  # (where the line ends of a piece end, which are there before it is)
		try:
			for piece in itertools.chain((piece,), pieces):
				if not codec and at // _PAGE != (at + len(piece) - 1) // _PAGE:
					_writeAt(fd, at, b'\n' * len(piece))  # (wherever a kill cuts this, a shell's next `>>` begins a line)
					past = at + len(piece)
					_fillIn(fd, at, piece, True)
				else:
					_writeAt(fd, at, piece)
				at += len(piece)
		except BaseException as e:
			# What this process has written is cut off, and what others have appended behind it stays.
			past = max(past, at, os.lseek(fd, 0, os.SEEK_CUR))
			with _unlessStopped():
				_cutBehind(fd, past, size, codec)
				e.unchanged = True
			raise
	elif piece or end > size:
		old = None  # (let go of: of a large file every copy of its text counts)
		text = b''.join(itertools.chain((_readAt(fd, 0, at), piece) if at else (piece,), pieces))  # (one piece alone is it, not a copy)
		if not codec:
			first = text[:text.find(b'\n') + 1]
			if not torn and size and size == end and _readAt(fd, size - 1, 1) != b'\n':
				# The last line gets its end first, as an append gives it one, and a store follows it as one. (Synced: a power cut that takes this page and not one
				# of the copy would else leave a run of zero bytes on that line.)
				with _unlessStopped():  # (no room for it: then there is none for the copy)
					if _writeAtEnd(fd, size, b'\n')[0] == size:
						end = size = size + 1
						_fsync(fd)
		same = _sameFirst(fd, codec, first) if codec else len(first) <= size and _readAt(fd, 0, len(first)) == first
		known = len(first) if headed or same or at >= len(first) else 0
		# A compressed line 1 that is left out of the copy and is not there as it is goes over alone first, synced. Longer than a page, a kill can cut that write
		# too: it goes into the copy, unless it is a header alone, which would be a row there (one that begins with # has the first row in its member).
		if codec and at < known and len(first) > _PAGE and (not headed or _decodeMembers(codec, first)[0].startswith(b'#')):
			known = 0
		lone = codec and at < known
		if says and known:  # (what stands there is not in the copy: where it says how rows are read, the copy says it again)
			says += b''.join(line.group() for line in _SAYS.finditer(_decodeMembers(codec, first)[0] if codec else first))
		at, began = len(text), size - torn
		behind = _readAt(fd, began, end - began)  # (as far as the server said, no further: an NFS client that learns of a longer file shows zero bytes there until it asks again, at the last look below)
		# (how much of it is in the first copy: no piece of a line)
		whole = len(behind) if codec else max(behind.rfind(b'\n') + 1, torn)
		copy = text[known:] + behind[torn:whole]
		if codec and copy and says and not any(b'#_' in part and _SAYS.search(part) for part in _checkedMembers(io.BytesIO(text + behind), codec, [])):
			says = b''  # (as _inPages has it: the writer's own defaults would else be every reader's where a kill leaves the copy. What others have appended counts too)
		if copy and not codec:
			key = first[:-1].split(delimiter)[0]
			if says and key and key[:1] != b'#':  # (at one column a lone key is a row)
				# Where line 1 is a row whose key was deleted and set again, its deletion line stays, for the order. Behind the old text it says nothing
				# new, and it would delete the key where a power cut takes its page and not that of the line further on.
				last = copy.rfind(b'\n' + key + delimiter) + 1
				dead = re.compile(br'^%s(?:%s)*\n' % (re.escape(key), re.escape(delimiter)), re.M)
				if dead.search(copy, 0, last):  # (looked for first: the copy is not made anew for nothing)
					copy = dead.sub(b'', copy[:last]) + copy[last:]
		own = len(copy) - (whole - torn)  # (behind that comes what others have appended)
		bare = not copy  # (nothing is to be copied, as in a clear: then no filler goes over the rest of the old text either, whose rows are still there where the cut fails, with an error)
		if not codec:
			copy = _inPages(copy, says)
		# The copy begins ``ahead`` bytes behind what others have appended, or at the next page: behind where the text will end (and what goes behind that, _behindText), and a line end, or
		# ``lead``: its first line would else go on a last one that has no end, or be read under other defaults. Its place is longer: rows that come before that is written go
		# into the copy too (three pages of them and a 64th of the text, reckoned, not measured: what a program that writes 40,000 rows of 20 bytes a second adds while two large
		# texts are tried at 100 MB a second), and a page of empty lines (or zeros) stays behind it, by which the copy of a killed rewrite is known (_specRewriteInPlace; tsvz-rs
		# looks for it too).
		blank, align, lead = (b'\0', 1, _compressBytes(codec, b'\n' + says)) if codec else (b'\n', _PAGE, b'')
		ahead = max(at - size, 0) + len(lead or blank) + 2
		gap, room = ahead + align, (len(copy) // _PAGE // 64 + 3) * _PAGE + len(copy)
		place = b'' if bare else b''.join([blank * (gap - len(lead)), lead] + _passedOver(room, codec) + [blank * _PAGE])
		stays = past = began + len(behind)  # (where what others have appended ends, and where all ends that this process has written)
		for twice in (False,) if bare else (True, False):
			old, copied = None, False
			try:
				if twice:
					_lookForRoom(fd, path, [copy, memoryview(place)[len(copy):]], text, jobList)
				here = _sizeNow(fd, False) > end  # (what shows before the server is asked again, this host has appended)
				behind += _readAt(fd, stays, _sizeNow(fd) - stays)  # (the last look: some 30 us before the write)
				stays = past = began + len(behind)
				if seen is not None and stays > max(seen, size) and (torn or not behind.endswith(b'\n')):  # (size: with the line end that it got above)
					return None
				if twice:
					end, begin = stays, -(-(stays + ahead) // align) * align
					place = memoryview(place)[gap - (begin - end):]
					if not codec and not behind.endswith(b'\n') and end > began and _isSpecPath(path):  # (in a store a line that has no end yet is no row: it is put aside)
						aside = began + behind.rfind(b'\n') + 1
						_writeAt(fd, aside, b'\n' * (end - aside))
					# Appended: a row that a program with no lock adds since that look then stands in front of this write, not under it. (In one write, of lines that end where
					# a page does: a kill cuts it there, and a shell's next `>>` begins a line.)
					# (O_APPEND also where a server keeps the file and a program on this host appends to it, whose rows it is sure of, a block of any length)
					if served and not here and _sizeNow(fd, False) == end:
						stays, past = _writePlace(fd, end, place, codec, room - len(copy), path)
					else:
						stays, past = _writeAtEnd(fd, end, place, codec)
					place = None
					if stays > end:
						behind += _readAt(fd, end, stays - end)
						begin = -(-(stays + ahead) // align) * align
						if not codec:
							_writeAt(fd, stays, b'\n' * (begin - stays))  # (the lines of its place end elsewhere now)
					end = len(behind) if codec else behind.rfind(b'\n') + 1
					if end > whole:
						more = behind[whole:] if codec else _inPages(behind[whole:end], b'')
						if begin + len(copy) + len(more) + _PAGE <= past:
							copy += more
					_fillIn(fd, begin, copy, not codec, own)
					_fsync(fd)
					copied = True
				late = behind[torn:]
				text += late
				stop = len(text)
				old = _readAt(fd, 0, min(size, stop + 2) if twice or bare else size)  # (all that is written over: of an unfinished line, what stands in its place by now)
				if not twice:
					if stop > stays:
						pages = -(-stays // _PAGE) * _PAGE
						if stop > pages:  # (it needs pages that the file has not: a write that stops in front of one leaves the text cut off until the old one is put back)
							_lookForRoom(fd, None, [memoryview(text)[pages:]], b'')
						# A longer text goes over the old one in one write too, from its start: with its end written behind the old one first, from the middle of a row
						# on, a kill there left a row that nobody wrote. That end goes over what has been appended since the last look: one more, right in front of it.
						more = _readAt(fd, stays, _sizeNow(fd) - stays)
						if seen is not None and more and not more.endswith(b'\n'):
							return None
						behind, late, text, stays = behind + more, late + more, text + more, stays + len(more)
						stop = past = len(text)
					tail = b'' if codec else _behindText(text)[:max(stays - stop, 0)]
					_writeAt(fd, 0, text + tail)
					if stays > stop and not bare:
						with _unlessStopped():  # (over the rest of the old text, whose rows would come back were the cut to fail. A size limit can stop it)
							_writeAt(fd, stop + len(tail), b''.join(_passedOver(stays - stop - len(tail), codec)))
				elif codec:
					if lone:  # (a row can be in it: it is on the disk before the member that held it goes)
						_writeAt(fd, 0, first)
						_fsync(fd)
					_hide(fd, stop, first, b'\0')  # (over the old members: the head of one of them and the tail of a new one could decode to rows)
					_fillIn(fd, 0, text)
				else:
					_layOver(fd, text, delimiter)
				_fsync(fd)  # (before the cut, which the disk may else take first; and a network file system may say only here that there is no room)
				break
			except BaseException as e:
				if not twice and past > stays:  # (of the one write only what is there: others append right behind that)
					past = max(os.lseek(fd, 0, os.SEEK_CUR), stays)
				copy = place = None
				back = _putBack(fd, e, old, began + torn, behind[torn:], stays, past, codec, copied)  # (no piece of a line: a row that has come behind it would go on it)
				code = getattr(e, 'errno', None)
				# (where there is no room for the copy, and nothing is left of it, once more without one. A size limit says nothing of the room, which was looked for)
				if not back or old is not None or not twice or code not in _NO_ROOM or code != errno.EFBIG and not _writesInPlace(fd):
					raise
		came, i = bool(late), max(stop + 2 - stays, 0)
		mark = (lead.rjust(begin - stays, blank) + copy[:_PAGE])[i:] if copied else b''
		if _readAt(fd, stays + i, len(mark)) != mark:
			# A program that writes at places of its own (a copy over the file, `cp`) goes on where it was, at the old end, and has done so meanwhile: nothing is cut.
			# Empty lines (padding) go over what is behind the text, and over the first copy from its end, as far as it is still there.
			if at <= began:
				_writeAt(fd, at, blank * (began - at) + behind)
			for i in reversed(range(0, len(copy), _PAGE)):
				piece = copy[i:i + _PAGE]
				if _readAt(fd, begin + i, len(piece)) != piece:
					break
				_writeAt(fd, begin + i, blank * len(piece))
			came = True
		else:
			came = _cutBehind(fd, past, stop, codec, bool(late))
	else:
		came = _cutBehind(fd, size, at, codec)
	try:
		_fsync(fd)
	except OSError as e:
		e.wrote = at
		raise
	return True, at, came


def _writeLines(f, header, lines, size=0, chunk=None, codec=None, **how):
	"""Make the open, locked file ``f`` hold ``header`` (None for none) and ``lines``, each with its newline, made ``chunk`` bytes at a time
	(_writeText, which ``size``, ``codec`` and ``how`` are for). Returns where they end."""
	chunk = chunk or (_DEFAULT_MEMBER_SIZE if codec else 1 << 18)  # (a plain one is held some four times over as it is written)
	def chunks():
		parts = [] if header is None else [header, b'\n']
		length = 0 if header is None else len(header) + 1
		for line in lines:
			parts.append(line)
			parts.append(b'\n')
			length += len(line) + 1
			if length >= chunk:
				yield b''.join(parts)
				parts = []
				length = 0
		if parts:
			yield b''.join(parts)
	written, end, _ = _writeText(f.fileno(), size, _pieces(chunks(), codec), codec, **how)
	if not written:
		try:
			_fsync(f.fileno())  # (what an append before it wrote)
		except OSError as e:
			e.wrote = end  # (the file holds the text: what stands behind it came meanwhile)
			raise
	return end


class _UpTo(object):
	"""The first ``size`` bytes of the open binary file ``f``, read as a file that ends there. (No raw reader under an io.BufferedReader: that drops a Ctrl-C which
	lands in its tell().)"""

	def __init__(self, f, size):
		self.f, self.size, self.name = f, size, f.name
		self.seek, self.tell, self.fileno, self.flush = f.seek, f.tell, f.fileno, f.flush

	def _left(self):
		return max(self.size - self.f.tell(), 0)

	def read(self, size=-1):
		return self.f.read(self._left() if size < 0 else min(size, self._left()))

	def readline(self, size=-1):
		return self.f.readline(self._left() if size < 0 else min(size, self._left()))

	def wholeMembers(self, codec):
		"""Where the file (compressed in ``codec``) ends within a member, end where that member begins: a program that takes no lock is writing it just
		now, and what it holds is no part of the file yet. A rewrite leaves its bytes behind the text, byte for byte, and the program goes on. (One
		that a killed writer left looks the same, and stays too, until a member stands behind it.)"""
		self.seek(0)
		members = _checkedMembers(self, codec, [])
		while True:
			try:
				next(members)
			except StopIteration as e:
				self.size = self.size if e.value is None else e.value
				return

	def __iter__(self):
		left = self._left()
		while left:
			line = self.f.readline(left)
			if not line:
				return
			left -= len(line)
			yield line


def _settled(f, codec=None):
	"""How far the open file ``f`` goes. Where it is compressed in ``codec``: to its end, or, where it ends within a member that a program may go on with (_atRest), to
	where that begins (_UpTo.wholeMembers). Else its size once its last line has its end, or has stood
	still for _HOLD_STILL (then a program or an editor left it so): a program that takes no lock may be writing it just now, and half a line is another row. (Beside one that writes
	the line end in front of each row, this waits until it pauses. Going on with the last whole line lost jobs: on an NFS share beside another host's 1,389 in 717 `popitem`s, so 149 in 492.)"""
	size = f.seek(0, os.SEEK_END)
	if codec:
		if size and _codecSupported(codec) and _lastByte(f, codec, size) is None and not _atRest(f, size):
			seen = _UpTo(f, f.seek(0, os.SEEK_END))
			seen.wholeMembers(codec)
			size = seen.size
		return size
	while size:
		f.seek(size - 1)
		if f.read(1) == b'\n':
			break
		time.sleep(_HOLD_STILL)
		now = f.seek(0, os.SEEK_END)
		if now == size:
			break
		size = now
	return size


def _closeUnflushed(f):
	"""Close the open file ``f`` without writing what its buffers still hold (after a write that failed, or one a Ctrl-C
	cut); a text file through the buffered file under it. A codec's writer, which has no ``raw``, is closed as it is:
	its close writes what it holds."""
	inner = getattr(getattr(f, 'buffer', f), 'raw', None)  # the descriptor under a buffered file: closing it closes all
	(inner if inner is not None else f).close()


def openFileAsCompressed(fileName,mode = 'rb',encoding = 'utf8',teeLogger = None,compressLevel = 1):
	codec = _fileCodec(fileName)
	if codec and any(c in mode for c in 'wax+'):
		# Writing plain bytes into a compressed file destroys it: refuse when this Python lacks the codec.
		_requireCodec(codec)
	if 'b' not in mode:
		mode += 't'
	kwargs = _codecWriteOptions(codec, compressLevel) if 'r' not in mode else {}
	if 'b' not in mode:
		kwargs['encoding'] = encoding
	if codec:
		try:
			if not any(c in mode for c in 'wax+'):  # a read: member by member, each once its check passes
				raw = _openToRead(fileName)
				try:
					_codecModule(codec)
				except BaseException:
					raw.close()
					raise
				reader = _MemberReader(_MemberStream(raw, codec, owned=True), 1 << 16)
				return reader if 'b' in mode else io.TextIOWrapper(reader, encoding=encoding)
			return _codecModule(codec).open(fileName, mode, **kwargs)
		except (ImportError, ValueError):
			# The plain file stands in for 'r+', which bz2, xz and zstd refuse, and in a read for a codec this Python lacks, unless
			# the file begins as the codec's do. Not for 'a+' or 'w+', which they refuse too: no read finds what is written there,
			# nor what is appended after it. Any other error is raised: it says nothing of what the file holds.
			if 'r' not in mode:
				raise
			if '+' not in mode:
				with _openToRead(fileName) as raw:
					if raw.read(6).startswith(_CODECS[codec][3]):
						_requireCodec(codec)  # (compressed bytes are no rows)
			__teePrintOrNot(f"Failed to open {fileName} with {codec}, trying bin",teeLogger=teeLogger)
	if 't' in mode:
		mode = mode.replace('t','')
		return open(fileName, mode, encoding=encoding)
	if 'b' not in mode:
		mode += 'b'
	return _openToRead(fileName) if mode == 'rb' else open(fileName, mode)

def get_terminal_size():
	'''
	Get the terminal size: stdout's terminal, else stdin's (tsvz read f | less), else COLUMNS and LINES, else 240x50.

	A terminal that reports 0 columns or rows does not know that number (a pty nobody set a size on): it comes from
	the next of these.

	@params:
		None

	@returns:
		(int,int): the number of columns and rows of the terminal
	'''
	columns = rows = 0
	for fd in (1, 0):
		try:
			size = os.get_terminal_size(fd)
		except Exception:
			continue
		columns, rows = columns or size[0], rows or size[1]
	if not (columns and rows):
		import shutil
		size = shutil.get_terminal_size(fallback=(240, 50))  # (before Python 3.11 a terminal's 0 comes back as it is)
		columns, rows = columns or size[0] or 240, rows or size[1] or 50
	return os.terminal_size((columns, rows))

def pretty_format_table(data, delimiter="\t", header=None, full=False):
	"""Format ``data`` as a text table fitted to the terminal; ``full`` keeps every cell whole.

	``header`` names the columns (by default the first row does); ``header=False``
	prints the rows alone, without a header or its rule. Widths count terminal
	columns: an East Asian wide character takes two, a combining mark and an ANSI
	color code none.
	"""
	import unicodedata
	ansi = re.compile(r"(\x1b\[[0-?]*[ -/]*[@-~])")
	def char_width(ch):
		if ch < "\u0300":  # ASCII and Latin-1
			return 1
		if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf") or "\u1160" <= ch <= "\u11ff":
			return 0
		return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
	def visible_len(s):
		if "\x1b" in s:
			s = ansi.sub("", s)
		if not s or max(s) < "\u0300":
			return len(s)
		return sum(char_width(ch) for ch in s)
	def pad(s, width):
		return s + " " * (width - visible_len(s))
	def table_width(col_widths, sep_len):
		# total width = sum of column widths + separators between columns
		return sum(col_widths) + sep_len * (len(col_widths) - 1)
	def cut(s, width):
		# The characters that fit in ``width`` columns, and every color code.
		used, out = 0, []
		for i, piece in enumerate(ansi.split(s)):
			if i % 2:
				out.append(piece)
				continue
			for ch in piece:
				w = char_width(ch)
				if used + w > width:
					width = -1  # full: no further characters
					break
				out.append(ch)
				used += w
		return "".join(out)
	def truncate_to_width(s, width):
		# A cell wider than ``width`` keeps what fits in width - 2 columns, then "..".
		if visible_len(s) <= width:
			return s
		if width < 2:
			return "."[:max(width, 0)]
		return cut(s, width - 2) + ".."
	if not data:
		return ""
	# Normalize input data structure
	if isinstance(data, str):
		data = data.strip("\n").split("\n")
		data = [line.split(delimiter) for line in data]
	elif isinstance(data, dict):
		if isinstance(next(iter(data.values())), dict):
			tempData = [["key"] + list(next(iter(data.values())).keys())] if header is None else []
			tempData.extend([[key] + list(value.values()) for key, value in data.items()])
			data = tempData
		else:
			data = [[key] + list(value) for key, value in data.items()]
	elif not isinstance(data, list):
		data = list(data)
	if isinstance(data[0], dict):
		tempData = [list(data[0].keys())] if header is None else []
		tempData.extend([list(item.values()) for item in data])
		data = tempData
	data = [[str(item) for item in row] for row in data]
	num_cols = len(data[0])
	# Resolve header and rows
	show_header = header is not False
	if header is None:
		header = data[0]
		rows = data[1:]
	else:
		if header is False:
			header = []
		elif isinstance(header, str):
			header = header.split(delimiter)
		# Pad/trim header to match num_cols
		if len(header) < num_cols:
			header = header + [""] * (num_cols - len(header))
		elif len(header) > num_cols:
			header = header[:num_cols]
		rows = data
	# Compute initial column widths based on data and header
	def compute_col_widths(hdr, rows_):
		col_w = [0] * len(hdr)
		for i in range(len(hdr)):
			col_w[i] = max(0, visible_len(hdr[i]), *(visible_len(r[i]) for r in rows_ if i < len(r)))
		return col_w
	# Ensure all rows have the same number of columns
	normalized_rows = []
	for r in rows:
		if len(r) < num_cols:
			r = r + [""] * (num_cols - len(r))
		elif len(r) > num_cols:
			r = r[:num_cols]
		normalized_rows.append(r)
	rows = normalized_rows
	col_widths = compute_col_widths(header, rows)
	# If full=True, keep existing formatting
	# Else try to fit within the terminal width by:
	# 1) Switching to compressed separators if needed
	# 2) Recursively compressing columns (truncating with ".")
	sep = " | "
	hsep = "-+-"
	cols = get_terminal_size()[0]
	def render(hdr, rows, col_w, sep_str, hsep_str):
		rule = hsep_str.join("-" * w for w in col_w)
		out = [sep_str.join(pad(cell, w) for cell, w in zip(hdr, col_w)), rule] if show_header else []
		for row in rows:
			if not any(row):
				out.append(rule)
			else:
				out.append(sep_str.join(pad(truncate_to_width(cell, w), w) for cell, w in zip(row, col_w)))
		return "\n".join(out) + "\n"
	if full:
		return render(header, rows, col_widths, sep, hsep)
	# Try default separators first
	if table_width(col_widths, len(sep)) <= cols:
		return render(header, rows, col_widths, sep, hsep)
	# Use compressed separators (no spaces)
	sep = "|"
	hsep = "+"
	if table_width(col_widths, len(sep)) <= cols:
		return render(header, rows, col_widths, sep, hsep)
	# Begin column compression
	# Track which columns have been compressed already to header width
	header_widths = [visible_len(h) for h in header]
	width_diff = [max(col_widths[i] - header_widths[i],0) for i in range(num_cols)]
	total_overflow_width = table_width(col_widths, len(sep)) - cols
	for i, diff in sorted(enumerate(width_diff), key=lambda x: -x[1]):
		if total_overflow_width <= 0:
			break
		if diff <= 0:
			continue
		reduce_by = min(diff, total_overflow_width)
		col_widths[i] -= reduce_by
		total_overflow_width -= reduce_by
	return render(header, rows, col_widths, sep, hsep)

def format_bytes(size, use_1024_bytes=None, to_int=False, to_str=False,str_format='.2f'):
	"""
	Format the size in bytes to a human-readable format or vice versa.
	From hpcp: https://github.com/yufei-pan/hpcp

	Args:
		size (int or str): The size in bytes or a string representation of the size.
		use_1024_bytes (bool, optional): Whether to use 1024 bytes as the base for conversion. If None, it will be determined automatically. Default is None.
		to_int (bool, optional): Whether to convert the size to an integer. Default is False.
		to_str (bool, optional): Whether to convert the size to a string representation. Default is False.
		str_format (str, optional): The format string to use when converting the size to a string. Default is '.2f'.

	Returns:
		int or str: The formatted size based on the provided arguments.

	Examples:
		>>> format_bytes(1500, use_1024_bytes=False)
		'1.50 K'
		>>> format_bytes('1.5 GiB', to_int=True)
		1610612736
		>>> format_bytes('1.5 GiB', to_str=True)
		'1.50 Gi'
		>>> format_bytes(1610612736, use_1024_bytes=True, to_str=True)
		'1.50 Gi'
		>>> format_bytes(1610612736, use_1024_bytes=False, to_str=True)
		'1.61 G'
	"""
	if to_int or isinstance(size, str):
		if isinstance(size, int):
			return size
		elif isinstance(size, str):
			# Use regular expression to split the numeric part from the unit, handling optional whitespace
			match = re.match(r"(\d+(\.\d+)?)\s*([a-zA-Z]*)", size)
			if not match:
				if to_str:
					return size
				print("Invalid size format. Expected format: 'number [unit]', e.g., '1.5 GiB' or '1.5GiB'")
				print(f"Got: {size}")
				return 0
			number, _, unit = match.groups()
			number = float(number)
			unit  = unit.strip().lower().rstrip('b')
			# Define the unit conversion dictionary
			if unit.endswith('i'):
				# this means we treat the unit as 1024 bytes if it ends with 'i'
				use_1024_bytes = True
			elif use_1024_bytes is None:
				use_1024_bytes = False
			unit  = unit.rstrip('i')
			if use_1024_bytes:
				power = 2**10
			else:
				power = 10**3
			unit_labels = {'': 0, 'k': 1, 'm': 2, 'g': 3, 't': 4, 'p': 5}
			if unit not in unit_labels:
				if to_str:
					return size
				print(f"Invalid unit '{unit}'. Expected one of {list(unit_labels.keys())}")
				return 0
			if to_str:
				return format_bytes(size=int(number * (power ** unit_labels[unit])), use_1024_bytes=use_1024_bytes, to_str=True, str_format=str_format)
			# Calculate the bytes
			return int(number * (power ** unit_labels[unit]))
		else:
			try:
				return int(size)
			except Exception:
				return 0
	elif to_str or isinstance(size, int) or isinstance(size, float):
		if isinstance(size, str):
			try:
				size = size.rstrip('B').rstrip('b')
				size = float(size.lower().strip())
			except Exception:
				return size
		# size is in bytes
		if use_1024_bytes or use_1024_bytes is None:
			power = 2**10
			n = 0
			power_labels = {0 : '', 1: 'Ki', 2: 'Mi', 3: 'Gi', 4: 'Ti', 5: 'Pi'}
			while size >= power:
				size /= power
				n += 1
			return f"{size:{str_format}}{' '}{power_labels[n]}"
		else:
			power = 10**3
			n = 0
			power_labels = {0 : '', 1: 'K', 2: 'M', 3: 'G', 4: 'T', 5: 'P'}
			while size >= power:
				size /= power
				n += 1
			return f"{size:{str_format}}{' '}{power_labels[n]}"
	else:
		try:
			return format_bytes(float(size), use_1024_bytes)
		except Exception as e:
			print(f"Error: {e}")
			print(_traceText())
			print(f"Invalid size: {size}")
		return 0

def get_resource_usage(return_dict = False):
	try:
		if RESOURCE_LIB_AVAILABLE:
			rawResource =  resource.getrusage(resource.RUSAGE_SELF)
			resourceDict = {}
			resourceDict['user mode time'] = f'{rawResource.ru_utime} seconds'
			resourceDict['system mode time'] = f'{rawResource.ru_stime} seconds'
			resourceDict['max resident set size'] = f'{format_bytes(rawResource.ru_maxrss * 1024)}B'
			resourceDict['shared memory size'] = f'{format_bytes(rawResource.ru_ixrss * 1024)}B'
			resourceDict['unshared memory size'] = f'{format_bytes(rawResource.ru_idrss * 1024)}B'
			resourceDict['unshared stack size'] = f'{format_bytes(rawResource.ru_isrss * 1024)}B'
			resourceDict['cached page hits'] = f'{rawResource.ru_minflt}'
			resourceDict['missed page hits'] = f'{rawResource.ru_majflt}'
			resourceDict['swapped out page count'] = f'{rawResource.ru_nswap}'
			resourceDict['block input operations'] = f'{rawResource.ru_inblock}'
			resourceDict['block output operations'] = f'{rawResource.ru_oublock}'
			resourceDict['IPC messages sent'] = f'{rawResource.ru_msgsnd}'
			resourceDict['IPC messages received'] = f'{rawResource.ru_msgrcv}'
			resourceDict['signals received'] = f'{rawResource.ru_nsignals}'
			resourceDict['voluntary context sw'] = f'{rawResource.ru_nvcsw}'
			resourceDict['involuntary context sw'] = f'{rawResource.ru_nivcsw}'
			if return_dict:
				return resourceDict
			return '\n'.join(['\t'.join(line) for line in resourceDict.items()])
	except Exception as e:
		print(f"Error: {e}")
	if return_dict:
		return {}
	return ''

def __teePrintOrNot(message,level = 'info',teeLogger = None):
	"""
	Prints the given message or logs it using the provided teeLogger.

	Parameters:
		message (str): The message to be printed or logged.
		level (str, optional): The log level. Defaults to 'info'.
		teeLogger (object, optional): The logger object used for logging. Defaults to None.

	Returns:
		None
	"""
	def write():
		try:
			if teeLogger:
				try:
					teeLogger.teelog(message,level,callerStackDepth=3)
				except Exception:
					teeLogger.teelog(message,level)
			else:
				print(message,flush=True)
		except Exception:
			_printOrDrop(message,flush=True)
	_say(write, message)

# ---------------------------------------------------------------------------
# 4.1 infrastructure: file names, dialect selection, warnings, locked appends
# ---------------------------------------------------------------------------
STRICT_EXTENSIONS = ('tsvz', 'csvz', 'nsvz', 'psvz')
_EXTENSION_DELIMITERS = {'tsv': '\t', 'csv': ',', 'nsv': '\0', 'psv': '|',
						 'tsvz': '\t', 'csvz': ',', 'nsvz': '\0', 'psvz': '|'}
_HEX_RE = re.compile(r'^[0-9A-Fa-f]+$')
_PartName = namedtuple('_PartName', 'store ext ordinal rotated codec')
#: Read size for spec-dialect parts (tests shrink it to force chunk splits).
_CHUNK = 1 << 20


def _parsePartName(path):
	"""Split a file name per tsvz-spec-v1 Appendix A.

	Returns ``_PartName(store, ext, ordinal, rotated, codec)``: ``store`` is the
	path up to and including the format extension, ``ext`` the lowercase format
	extension ('' when the name has none), ``ordinal`` an int or None,
	``rotated`` a bool and ``codec`` the lowercase compression suffix or ''.
	"""
	rest, codec = path, ''
	head, dot, tail = rest.rpartition('.')
	if dot and tail.lower() in COMPRESSED_FILE_EXTENSIONS:
		rest, codec = head, tail.lower()
	plain = rest
	rotated = False
	head, dot, tail = rest.rpartition('.')
	if dot and tail.lower() == 'rotated':
		rest, rotated = head, True
	ordinal = None
	head, dot, tail = rest.rpartition('.')
	if dot and _HEX_RE.match(tail) and head.rpartition('.')[2].lower() in _EXTENSION_DELIMITERS:
		rest, ordinal = head, int(tail, 16)
	head, dot, tail = rest.rpartition('.')
	ext = tail.lower() if dot else ''
	if ext not in _EXTENSION_DELIMITERS:
		return _PartName(plain, '', None, False, codec)
	return _PartName(rest, ext, ordinal, rotated, codec)


def _isSpecPath(path):
	"""True when ``path`` names a tsvz-spec-v1 file (``.tsvz``/``.csvz``/``.nsvz``/``.psvz``)."""
	return _parsePartName(path).ext in STRICT_EXTENSIONS


@property
def _keptPath(self):
	"""The path of the file an object keeps (its _fileName, or a _ServeStore's path), which an os.chdir() does not move
	(5.20). While the process is in the directory a relative name was given in, it is that name, which the system resolves in
	one step: a rename of the directory takes the file along. Anywhere else it is the path the file had there."""
	name, home, path = self._keptName
	try:
		return name if home is None or os.path.samestat(os.stat(os.curdir), home) else path
	except OSError:  # (no name opens from a working directory that cannot be looked at)
		return path


@_keptPath.setter
def _keptPath(self, name):
	kept = name, None, None  # (alone: an absolute or empty name, or one from a removed directory, which has no path)
	if name and os.name == 'nt':  # (a name can be relative to a drive too; no directory a process is in is renamed there)
		kept = os.path.abspath(name), None, None
	elif name and not os.path.isabs(name):
		with contextlib.suppress(OSError):  # (removed; not abspath() below: a '..' after a link is the link's target's)
			kept = name, os.stat(os.curdir), os.path.join(os.getcwd(), name)
	self._keptName = kept


@property
def _keptPart(self):
	"""The part a .tsvz store appends to (its _activePath): in the directory its _fileName has at this moment."""
	if self._keptName[1] is None:
		return self._keptActive
	return os.path.join(os.path.dirname(self._fileName), os.path.basename(self._keptActive))


@_keptPart.setter
def _keptPart(self, path):
	self._keptActive = path


_REFUSED_RETRY_SECONDS = 1.0  # shortest wait before a refused rewrite is tried again (rewrite_interval when longer);
# doubled at each refusal in a row up to _FAILURE_RETRY_MAX, as a failed write's back-off (from _FAILURE_RETRY_FIRST) is
_FAILURE_RETRY_FIRST = 0.1  # seconds the background writer waits before it tries a failed legacy write again,
_FAILURE_RETRY_MAX = 60.0  # doubled at each failure in a row up to this
_IDLE_DELAYS = 10  # how many append_check_delays a TSVZed with nothing to do waits, at most, between two looks at its file
# (TSVZed._rest): most of an idle look's cost is the thread's wake, so a tenth of the wakes
_IDLE_WAIT = 0.1  # and never more than this many seconds: too short for a person to notice, as _waited's steps (0: it looks
# every append_check_delay however long it is idle, as before 5.20)
_IDLE_SHARE = 6000  # and no more than one part in this of the time since the store last had something to do (a row queued,
# a job, another process's change; reading a row is none): a store used in the last minute (a judgement, not a measured
# figure) looks every append_check_delay (10 ms), as before 5.20, and one idle for ten minutes or more every 0.1 s


class TSVZEncodeError(ValueError):
	"""Text to write cannot be encoded: a lone surrogate (what ``os.fsdecode`` gives for a non-UTF-8 file name), or a character the encoding lacks.

	Writers raise it, before writing anything, unless they were given
	``errors='replace'`` (or another codec error handler) to take the old
	behaviour of writing ``?`` for the character. ``reason`` is the message
	without its advice, which names options of the library (the ``tsvz``
	command prints it alone).
	"""

	def __init__(self, reason, advice=''):
		ValueError.__init__(self, reason + ('; ' + advice if advice else ''))
		self.reason = reason
		self.advice = advice


def _encodingName(encoding):
	try:
		return codecs.lookup(encoding or 'utf8').name.upper()
	except LookupError:
		return str(encoding)


def _unencodable(text, error, encoding, where=None):
	"""The ``TSVZEncodeError`` for ``error``, the ``UnicodeEncodeError`` raised encoding ``text``."""
	name = _encodingName(encoding)
	char = error.object[error.start]
	code = ord(char)
	shown = ascii(char)[1:-1]
	if 0xDC80 <= code <= 0xDCFF:
		what = '{} (an undecodable byte 0x{:02x}, as os.fsdecode gives)'.format(shown, code - 0xDC00)
	elif 0xD800 <= code <= 0xDFFF:
		what = '{} (a lone surrogate)'.format(shown)
	elif code == 0xFFFD:
		what = '{} (U+FFFD, what reading puts for a byte it could not decode), which {} cannot encode'.format(shown, name)
	else:
		what = '{} (U+{:04X}), which {} cannot encode'.format(shown, code, name)
	if code == 0xFFFD:
		# '?' in its place would lose for good the bytes the file holds there.
		advice = ("open the store with the encoding it was written in; errors='replace' would write '?' for it, "
				  "losing the bytes it stands for")
	else:
		advice = "escape it first or pass errors='replace'"
	subject = ascii(text)
	if len(subject) > 100:
		subject = subject[:97] + '...'
	return TSVZEncodeError("cannot write {} as {}{}: it holds {}".format(
		subject, name, ' ({})'.format(where) if where else '', what), advice)


_NEVER_RAISING_HANDLERS = frozenset(('replace', 'ignore', 'xmlcharrefreplace', 'backslashreplace', 'namereplace'))


def _checkErrors(errors):
	"""Return ``errors`` if it names a codec error handler, else raise ``ValueError`` (or ``TypeError``) now, not in the background writer."""
	if not isinstance(errors, str):
		raise TypeError("errors must be the name of a codec error handler such as 'strict' or 'replace', not {}".format(ascii(errors)))
	try:
		codecs.lookup_error(errors)
	except LookupError:
		raise ValueError("unknown errors= handler {}; use 'strict', 'replace' or a registered codec error handler".format(ascii(errors))) from None
	return errors


def _mayRaise(errors):
	"""True when encoding with ``errors`` can fail, so a writer has to check text before it changes anything."""
	return errors not in _NEVER_RAISING_HANDLERS


def _encodeText(text, encoding='utf8', errors='strict', where=None):
	"""``text.encode(encoding, errors)``; a failure is a ``TSVZEncodeError`` naming ``where``."""
	encoding = encoding or 'utf8'
	try:
		return text.encode(encoding, errors)
	except UnicodeEncodeError as e:
		raise _unencodable(text, e, encoding, where) from None


def _encodeRow(cells, delimiter, encoding='utf8', errors='strict', header=None, what='row'):
	"""The bytes of ``cells`` joined by ``delimiter``; a failure names the cell (``what``: 'row', 'header' or 'defaults')."""
	encoding = encoding or 'utf8'
	line = delimiter.join(cells)
	try:
		return line.encode(encoding, errors)
	except UnicodeEncodeError as e:
		char = e.object[e.start]
		for i, cell in enumerate(cells):
			if char in cell:
				if what != 'row':
					where = 'the ' + what if what == 'header' else 'the defaults line'
				elif i == 0:
					where = 'the key'
				else:
					name = header[i] if header and i < len(header) and header[i] else ''
					where = 'column {}{} of key {}'.format(i + 1, " '{}'".format(name) if name else '', ascii(cells[0]))
				raise _unencodable(cell, e, encoding, where) from None
		raise _unencodable(line, e, encoding) from None


def _checkRow(cells, delimiter, encoding='utf8', errors='strict', header=None, what='row'):
	"""Raise ``TSVZEncodeError`` now when ``cells`` could not be written (nothing else: used before state changes)."""
	if _mayRaise(errors):
		_encodeRow(cells, delimiter, encoding, errors, header, what)


def _traceText():
	"""The traceback of the exception being handled, as text. It never raises: making it reads source files and imports modules,
	which fails where no file descriptor is free, and an error raised in an error handler ended a store's writer thread."""
	try:
		import traceback
		return traceback.format_exc()
	except Exception as e:
		return '(no traceback: {})'.format(e)


def _warn(message, teeLogger=None, level='warning'):
	"""Report a tolerance warning through ``teeLogger``, else stderr (never stdout). ``level``: 'error' for one that ``-q``
	must show."""
	if teeLogger:
		try:
			_say(lambda: teeLogger.teelog(message, level), message)
			return
		except Exception:
			pass
	eprint(message)


#: The errors that say no file is there (nothing, or a directory). Any other says that a look at it failed, and nothing of the
#: file.
_MISSING = (FileNotFoundError, NotADirectoryError, IsADirectoryError)
#: And those that are this process's own (no descriptor, no memory free): they say nothing of any file.
_OWN_ERRORS = (errno.EMFILE, errno.ENFILE, errno.ENOMEM)


class _Reporter(object):
	"""Collect tolerance events for one operation and report each kind once.

	``note(kind, where, detail)`` records an event; ``where`` is a location such
	as ``'line 17'`` or None. ``flush()`` prints one line per kind, in first-seen
	order, with the number of occurrences and the first location.
	"""

	def __init__(self, path, teeLogger=None):
		self.path = path
		self.teeLogger = teeLogger
		self._events = OrderedDict()
		self.stop = None  # a load job (TSVZed._specReload): its reads stop once the job's waiter left (TSVZed._call)
		self.failed = None  # the OSError that made the read say nothing of the store (failure)
		self.passing = False  # an error that may pass while nothing of the files changes to show it (failure)
		self.follows = False  # the read keeps what it saw of each part, for what is appended to be told by (_PartInfo.known)

	def failure(self, error, detail, last=True):
		"""A look at a part, or at the list of the parts, failed with the OSError ``error``: the read goes on without it,
		noted 'unreadable'. ``failed`` keeps an error that leaves nothing to follow: this process's own (_OWN_ERRORS), or
		one of the last part, which appends go to (``last``), unless it is gone. ``passing``: not one that ends with a change of
		the file, its mode's too (tsvz-rs has the same rule)."""
		if error.errno in _OWN_ERRORS or last and not isinstance(error, _MISSING):
			self.failed = error
		if not isinstance(error, _MISSING + (PermissionError,)):
			self.passing = True
		self.note('unreadable', None, detail)

	def note(self, kind, where, detail):
		event = self._events.get(kind)
		if event is None:
			self._events[kind] = [1, where, detail]
		else:
			event[0] += 1

	def discard(self, kind):
		"""Forget the events of ``kind`` (for a caller that reports them another way)."""
		self._events.pop(kind, None)

	def has(self, kind):
		"""True when an event of ``kind`` was noted and not yet flushed."""
		return kind in self._events

	def mark(self):
		"""The events noted so far, for ``rewind``."""
		return [(kind, list(event)) for kind, event in self._events.items()]

	def rewind(self, mark):
		"""Forget the events noted since ``mark`` (for a read that is done again), and a look that failed in it."""
		self._events = OrderedDict((kind, list(event)) for kind, event in mark)
		self.failed, self.passing = None, False

	def incomplete(self):
		"""True when the read did not see the whole store: a part was unreadable, a stop policy ended it, or
		parts kept changing under it (it may be torn)."""
		return 'unreadable' in self._events or 'stopped' in self._events or 'torn' in self._events

	def flush(self):
		for count, where, detail in self._events.values():
			message = 'TSVZ warning: {}: {}'.format(self.path, detail)
			if count > 1:
				message += ' ({} occurrences{})'.format(count, ', first at ' + where if where else '')
			elif where:
				message += ' ({})'.format(where)
			_warn(message, self.teeLogger)
		self._events.clear()


def _warnOnce(owner, kind, path, detail, teeLogger=None):
	"""Warn about ``detail`` once per ``owner`` object and ``kind``."""
	warned = owner.__dict__.setdefault('_tsvzWarned', set())
	if kind in warned:
		return
	warned.add(kind)
	_warn('TSVZ warning: {}: {}'.format(path, detail), teeLogger)


_saidNoGil = False  # _warnNoGil's warning was given


def _warnNoGil(teeLogger=None):
	"""As a store is opened: warn, once a process, of a Python running without its global lock (from 3.13, a free-threaded
	build's default). A change of a store is one step only under that lock (_StoreLock), so it is not supported."""
	global _saidNoGil
	if not _saidNoGil and not getattr(sys, '_is_gil_enabled', lambda: True)():
		_saidNoGil = True
		_warn('TSVZ warning: this Python runs without its global lock, which TSVZ does not support: a change can be lost, and a '
			  'rewrite can fail. PYTHON_GIL=1 in its environment turns the lock on', teeLogger)


_saidRewrites = set()  # the automatic rewrites of which _rewriteOption's warning was given


def _rewriteOption(name, when):
	"""A TSVZed's attribute ``name``, one of its three automatic rewrites. They are to go, for a call of the program's: a store that is
	given one, as it is opened or later, says which call, ``when``. Once a process for each, however many stores a program opens (all
	of them get it from the same few lines of its code). A .tsvz store, which never had them, says so for itself."""
	def put(store, value):
		store.__dict__[name] = value
		if not value or '_spec' not in store.__dict__:  # (a subclass that sets it before the constructor, whose own argument then counts)
			return
		if store._spec:
			_warnOnce(store, name, store._fileName, f'{name}={value!r} is ignored for .tsvz; behaviour undefined; use scrubTabularFile '
					  'for archival compaction', store.teeLogger)
		elif name not in _saidRewrites:
			_saidRewrites.add(name)
			_warn(f'TSVZ warning: {store._fileName}: {name}={value!r} works as before, but a later version will ignore it, in every store: '
				  f'call rewrite(force=True) {when} instead, but copy a damaged compressed file first (see "Upgrading to 5.29" in TSVZ\'s docs/upgrading.md; '
				  'said once)', store.teeLogger)
	return property(lambda store: store.__dict__[name], put)


#: path: a weak reference to its lock, which is there for as long as somebody holds it or waits for it. One that is gone leaves with the others, 100 at a time.
_PATH_LOCKS = {}
_dropDead = getattr(weakref, '_remove_dead_weakref', None)  # (one step: drops an entry only where its lock is gone. In every Python so far, for its WeakValueDictionary; without it the locks stay)


def _pathLock(path):
	"""Return the process-wide lock for ``path``.

	One-shot appends (_lockedAppend), the making of a missing file, scrubs and
	clears (_specRewriteInPlace) and .tsvz part writes also hold it while they
	lock the file: ``lockf``, still the fallback where the other locks are
	refused, excludes no thread of the process, and Windows' ``msvcrt`` gives
	up after 10 s. A TSVZed's own writes, which its writeLock serialises, and
	readers do not take it.

	A _SectionLock (5.15): TSVZ's code never takes it inside another hold of it (the whole suite run with a lock that
	logs every re-entry found none but a test's stand-in for another program), so a thread that finds itself holding it
	at a section's start holds it from a Ctrl-C, and each site lets go of it on the way out of one
	(``except BaseException: lock.letGo(); raise``).
	"""
	key, new, lock = os.path.realpath(path), _SectionLock(), None
	if len(_PATH_LOCKS) > 100 and _dropDead:
		for other in list(_PATH_LOCKS):
			_dropDead(_PATH_LOCKS, other)
	while lock is None:
		# (each in one step, so that no two threads get two locks for one path: where a guard lock could be left held by a Ctrl-C and stop every thread's writes, see _Flag)
		lock = _PATH_LOCKS.setdefault(key, weakref.ref(new) if _dropDead else lambda: new)()
		if lock is None:
			_dropDead(_PATH_LOCKS, key)
	return lock


#: The lock modes of ``_lockFile`` (spec §18.6): READ, taken by readers that make state out of the file, shared, for the
#: read (``_readLock``); APPEND, taken by appends and by the making of a missing file; REWRITE, taken by anything that
#: changes bytes already written, and by a read again after damage.
_READ, _APPEND, _REWRITE = 'read', 'append', 'rewrite'

#: How files are locked between processes: 'ofd', Linux open file description locks in byte ranges (READ: byte 2, the
#: gate, shared until byte 0 is held shared; APPEND: byte 1; REWRITE: byte 1, the gate, then the whole file);
#: 'flock', whole-file flock (READ shared, else exclusive) on other POSIX systems; 'lockf', process-owned, where neither works (readers then take no lock); None
#: on Windows (msvcrt, writers only). A writer whose lock is refused falls back to lockf for that descriptor.
_LOCK_KIND = ('ofd' if sys.platform.startswith('linux') else 'flock') if os.name == 'posix' else None

#: The mounts of an NFS client; and how much of a file there a rewrite locks: all but the last byte that one can have. Under a lock on the whole file such a client writes whole pages, over what
#: another host has put there since it looked.
_NFS, _NEARLY_ALL = ('nfs', 'nfs4'), (1 << 63) - 1

#: The Linux open file description lock commands: (wait, no wait).
_OFD_COMMANDS = ((getattr(fcntl, 'F_OFD_SETLKW', 38), getattr(fcntl, 'F_OFD_SETLK', 37))
				 if os.name == 'posix' and sys.platform.startswith('linux') else None)


def _ofdLock(f, kind, start=0, length=0, wait=True):
	"""Set a shared (``fcntl.F_RDLCK``), exclusive (``fcntl.F_WRLCK``) or no (``fcntl.F_UNLCK``) lock owned by the
	open file description on ``length`` bytes from ``start`` (0: to the end, whatever it grows to), waiting for it (``wait``).
	Returns False when the kernel lacks such locks (EINVAL: before Linux 3.15, or a file system without them)."""
	# struct flock: l_type, l_whence, l_start, l_len, l_pid (0 for these locks); trailing padding added.
	request = struct.pack('@hhqqi', kind, os.SEEK_SET, start, length, 0) + b'\0' * 8
	try:
		fcntl.fcntl(f, _OFD_COMMANDS[0] if wait and kind != fcntl.F_UNLCK else _OFD_COMMANDS[1], request)
	except OSError as e:
		if e.errno != errno.EINVAL:
			raise
		return False
	return True


if _LOCK_KIND == 'ofd':
	with contextlib.suppress(OSError), open(os.devnull, 'rb') as _asked:  # (by letting go of a lock that is not held: a kernel that lacks these locks refuses that too)
		if not _ofdLock(_asked, fcntl.F_UNLCK):
			_LOCK_KIND = 'lockf'  # (known before the first look at a store: _awaitBlock)


#: The descriptors TSVZ holds a lock on: fd -> [kind ('ofd', 'flock' or 'lockf': how it is unlocked), the file's
#: _fileIdentity, the locking thread's ident, a weak reference to the file object]. Entered before the lock call,
#: left at the unlock, so a fork at any moment finds every lock the child could inherit (_locksAfterFork).
_HELD = {}


def _heldHere(own=False):
	"""The _fileIdentity of every file this thread holds a TSVZ lock on, through a file object still open (one
	closed without an unlock let go of its lock): a read of one takes no lock (_readLock). ``own``: without those that the program holds (get_file_obj())."""
	me = threading.get_ident()
	held = set()
	for _, key, owner, ref in list(_HELD.values()):
		f = ref()
		if owner == me and f is not None and not f.closed and not (own and hasattr(f, '_tsvzRaw')):
			held.add(key)
	return held


def _locksAfterFork():
	"""In a forked child: the threads that held a path's in-process lock (``_pathLock``) at the fork are not there to
	release it, and the parent's lockf locks are not inherited. Its open file description and flock locks are: each
	descriptor that holds one is pointed at /dev/null, so the child holds none and the parent's lock is as it was (a
	copy of a get_file_obj() holder then fails its writes with EBADF)."""
	_PATH_LOCKS.clear()
	_unsaid.clear()  # (the parent says it)
	_WAITS.clear()
	_tellers.clear()
	held = list(_HELD.items())
	_HELD.clear()
	_PAST.clear()
	inherited = [fd for fd, (kind, _, _, ref) in held if kind != 'lockf' and ref() is not None and not ref().closed]
	if inherited:
		null = os.open(os.devnull, os.O_RDONLY)
		try:
			for fd in inherited:
				os.dup2(null, fd)
		finally:
			os.close(null)


#: What a lock call fails with on a file system that has no locks at all. Not ENOLCK: it has them, and none is free (or, on NFS, no lock daemon answers).
_NO_LOCKS = frozenset(getattr(errno, name) for name in ('ENOSYS', 'ENOTSUP', 'EOPNOTSUPP') if hasattr(errno, name))
_saidNoLocks = []  # _lockFile's warning, once it was given
#: What an ENOLCK means and what ends it, for the message (tried on CentOS 7 and Rocky 8: a mount whose lock service had died before its first lock).
_NO_LOCK_SERVICE = (': on a network mount, the lock service of this host or of the server is not running (`systemctl start rpc-statd` starts it); where one host '
					'alone writes, the mount option `nolock` does without it')

#: What a lock call that is not to wait fails with where another holds the lock.
_BUSY = (errno.EAGAIN, errno.EACCES)

#: Seconds after which who waits for a file's lock (or for a compressed block, _awaitBlock) says so, once: 1 to 3 s are usual beside a program that appends without a
#: pause (docs/limitations.md, "A program that takes no lock ...": the wait).
_LOCK_TOLD = 5
_SERVED = {}  # device number -> the type of the mount (_lockFile)


#: What a wait is for, and what may hold it up (_tellOfWaits).
_AT_LOCK = ('its lock', 'another program holds it, or, on a network mount, its lock service does not answer')
_AT_BLOCK = ('a compressed block', 'a program that takes no lock is writing it there; until that is done, or pauses for {} s'.format(_CUT_WAIT))
_WAITS = {}  # descriptor -> [the file's name (None once it is said), since when, _AT_LOCK or _AT_BLOCK], of each wait that is under way
_tellers = []  # what tells of them (_tellOfWaits), while it runs
_quietWaits = []  # holds something while a command runs with -q: no wait is told then (_cliMain)


def _waitBegins(fd, name, what):
	"""Note a wait for ``what`` (_AT_LOCK, _AT_BLOCK), which _tellOfWaits says when it takes long; the caller takes it out of _WAITS as it ends."""
	_WAITS[fd] = [name, time.monotonic(), what]
	if not _tellers:
		_tellers.append(1)
		try:
			threading.Thread(target=_tellOfWaits, name='tsvz-lock', daemon=True).start()
		except RuntimeError:  # (none can be started: at a limit, or at the interpreter's end)
			_tellers.clear()


def _tellOfWaits():
	"""Say once of each wait that it takes long, for as long as there is one. By a thread: the kernel can hold the call, one that is not to wait too, for as
	long as the server of a network mount does not answer. One for all of them, that goes on for a while: one for each wait cost workers on one list a fifth of their jobs.
	Written to descriptor 2 by one system call, not through sys.stderr: a standard error that nobody reads holds this daemon thread alone, not the program's end
	(a print that stands in the stream holds its lock, and the interpreter's last flush then waits for it for ever)."""
	while True:
		time.sleep(_LOCK_TOLD)
		for wait in list(_WAITS.values()):
			name, waited, (what, why) = wait[0], time.monotonic() - wait[1], wait[2]
			if name is not None and waited >= _LOCK_TOLD:
				wait[0] = None
				if not _quietWaits and sys.stderr is not None:  # (None: started with it closed, and descriptor 2 is then some file of the program's)
					with contextlib.suppress(OSError):
						os.write(2, 'TSVZ warning: {}: waiting for {} for {:.0f} s now, and still waiting: {}\n'.format(name, what, waited, why).encode('utf8', 'backslashreplace'))
		if not _WAITS:
			_tellers.clear()
			if not _WAITS or _tellers:  # (one that began in between found this one still there)
				return
			_tellers.append(1)


def _lockFile(f, mode=_REWRITE):
	"""Lock the open file ``f`` for ``mode`` (_READ, _APPEND, _REWRITE), waiting for it; True when it is locked.

	On Linux the lock belongs to the open file description, in byte ranges
	(spec §18.6): READ byte 0 shared, passing through the gate (byte 2, held
	shared only until byte 0 is), APPEND byte 1, REWRITE byte 1, then the gate,
	then the whole file (on NFS but for its last possible byte, _NEARLY_ALL; and a
	writer reads the file from the server then, _readsPast). Appends never wait for readers; a rewrite waits for
	both, and while it waits no new append or read starts, so the reads in
	flight finish and overlapping reads cannot hold it off (Linux grants new
	shared locks while an exclusive one waits). On other
	POSIX systems it is a whole-file flock (READ shared). Neither is dropped
	when another descriptor of the file closes in this process, and both
	exclude other threads. Every 3.39 to 5.2 lock (one exclusive whole-file
	lockf or open file description lock) excludes every mode, and is excluded.
	A writer's lock the kernel or file system refuses falls back to lockf, which
	closing any descriptor of the file in this process drops; a READ is then
	not taken (a shared lockf would replace this process's own write lock), nor
	when its lock fails in any way: False, and the read goes on unlocked. Where the file
	system has no locks at all (_NO_LOCKS) an append goes on so too, with one warning a program; a rewrite raises.
	Who waits long says so (_tellOfWaits), a read too: a pop, or a scrub, begins with one.
	Windows: msvcrt for writers (from the raw position: see _seekRawStart),
	nothing for READ. Unlock with _unlockFile, before the file is closed.
	"""
	if os.name == 'nt':
		if mode == _READ:
			return False
		msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 2147483647)
		return True
	if os.name != 'posix':
		return False
	kind = _LOCK_KIND
	if mode == _READ and kind not in ('ofd', 'flock'):
		return False
	fd = f.fileno()
	st = os.fstat(fd)
	entry = [kind, _fileIdentity(st), threading.get_ident(), weakref.ref(f)]
	_HELD[fd] = entry  # before the lock call: a fork from now on finds it (an entry left by a file closed unlocked goes)
	_PAST.pop(fd, None)

	def take(wait):
		now = 0 if wait else fcntl.LOCK_NB
		try:
			if kind == 'ofd':
				if mode == _READ:
					ok = _ofdLock(f, fcntl.F_RDLCK, 2, 1, wait) and _ofdLock(f, fcntl.F_RDLCK, 0, 1, wait)
					if ok:
						_ofdLock(f, fcntl.F_UNLCK, 2, 1)  # through the gate
				else:
					ok = _ofdLock(f, fcntl.F_WRLCK, 1, 1, wait)
					if ok and nfs:  # (nobody appends from here on: as long as the file is now, it is until the lock is let go of)
						_readsPast(f)
					ok = ok and (mode == _APPEND or (
						_ofdLock(f, fcntl.F_WRLCK, 2, 1, wait) and (  # (all of it where a server refuses such a length, EINVAL: lockf would wait for this lock's own byte 1 for ever)
							nfs and _ofdLock(f, fcntl.F_WRLCK, 0, _NEARLY_ALL, wait) or _ofdLock(f, fcntl.F_WRLCK, wait=wait))))
			elif kind == 'flock':
				try:
					fcntl.flock(fd, (fcntl.LOCK_SH if mode == _READ else fcntl.LOCK_EX) | now)
					ok = True
				except OSError as e:
					if e.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
						raise
					ok = False
			else:
				ok = False
		except OSError as e:
			if mode != _READ or not wait and e.errno in _BUSY:
				raise
			ok = False
		if not ok and mode != _READ:
			fcntl.lockf(f, fcntl.LOCK_EX | now, _NEARLY_ALL if nfs else 0)
			if nfs:
				_readsPast(f)
			entry[0], ok = 'lockf', True
		return ok
	try:
		if st.st_dev not in _SERVED:
			_SERVED[st.st_dev] = _mountType(fd)
		busy = _SERVED[st.st_dev] in _KEPT_BY_SERVERS  # (there also a call that does not wait can wait for the server)
		nfs = _SERVED[st.st_dev] in _NFS
		if not busy:
			try:
				ok = take(False)
			except OSError as e:
				if e.errno not in _BUSY:
					raise
				busy = True
		if busy:
			try:
				_waitBegins(fd, f.name, _AT_LOCK)
				ok = take(True)
			finally:
				_WAITS.pop(fd, None)
		if not ok:
			_HELD.pop(fd, None)
			return False
	except BaseException as e:
		if _HELD.get(fd) is entry:
			del _HELD[fd]
		_endPast(fd)
		if kind == 'ofd':
			try:
				_ofdLock(f, fcntl.F_UNLCK)  # a Ctrl-C in a later step: the bytes taken before it (byte 1, the gate)
			except BaseException:
				pass
		if getattr(e, 'errno', None) == errno.ENOLCK:
			e.strerror = '{}{}'.format(e.strerror, _NO_LOCK_SERVICE)
		if mode != _APPEND or getattr(e, 'errno', None) not in _NO_LOCKS:
			raise
		if not _saidNoLocks:
			_saidNoLocks.append(f.name)
			_warn('TSVZ warning: {}: its file system has no locks ({}; a Lustre mount without "flock"?): rows are appended without one, and what other programs '
				  'write there at the same time can be lost'.format(f.name, e))
		return False
	return True


@contextlib.contextmanager
def _readLock(path):
	"""Hold the READ lock (_lockFile) on the file ``path`` for the ``with`` block: a rewrite by another process (or
	thread) that holds the file's lock is waited out, so the read never meets it part way. Taken on a descriptor of
	its own, so the reader opens the file as before. Not taken when this thread holds a TSVZ lock on the file
	already (it would wait for itself), where readers do not lock (lockf, Windows), or when the file cannot be
	opened or locked: the read goes on unlocked, and its own open raises what it raises. A Ctrl-C ends the wait.
	Yields the descriptor it opened (None when it opened none)."""
	if _LOCK_KIND not in ('ofd', 'flock'):
		yield
		return
	try:
		f = open(path, 'rb')
	except OSError:
		yield
		return
	locked = False
	try:
		try:
			held = _heldHere()
			if not held or _fileIdentity(os.fstat(f.fileno())) not in held:
				locked = _lockFile(f, _READ)
		except OSError:
			pass  # a read never fails because its lock did
		yield f
	finally:
		try:
			if locked:
				_unlockFile(f)
		finally:
			f.close()


def _tryLockFile(f):
	"""Take an exclusive whole-file lock without waiting; return False when another handle holds it.

	POSIX uses ``flock``: it belongs to the open file description, so closing
	another descriptor of the same file in this process does not drop it.
	Windows locks are mandatory, so there one byte far past the content is
	locked and readers can still read the file.
	"""
	try:
		if os.name == 'posix':
			fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
		elif os.name == 'nt':
			os.lseek(f.fileno(), 1 << 30, os.SEEK_SET)
			msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
		return True
	except OSError as e:
		if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, getattr(errno, 'EDEADLK', -1)):
			return False
		raise  # e.g. ENOLCK: this file system cannot lock


def _unlockFile(f, kind=None):
	"""Release the whole-file lock _lockFile took on ``f``, the way it was taken; nothing when TSVZ holds none on it, unless
	``kind`` says how to let go of one all the same (a Ctrl-C can cut an unlock after it forgot the lock and before it let
	go of it)."""
	try:
		if os.name == 'posix':
			fd = f.fileno()
			_endPast(fd)
			entry = _HELD.pop(fd, None)
			if entry is not None:
				kind = entry[0]
			if kind is None:
				return
			if kind == 'ofd':
				_ofdLock(f, fcntl.F_UNLCK)
			elif kind == 'flock':
				fcntl.flock(fd, fcntl.LOCK_UN)
			else:
				fcntl.lockf(f, fcntl.LOCK_UN)
		elif os.name == 'nt':
			msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 2147483647)
	except Exception:
		pass
	_sayUnsaid()


def _seekRawStart(f):
	"""Move a buffered file object's underlying fd to offset 0.

	A plain ``f.seek(0)`` can be served from the read buffer without moving the
	raw position, but ``msvcrt.locking`` locks from the raw position. Seeking to
	the end first discards the buffer, so the following seek really moves it.
	"""
	f.seek(0, os.SEEK_END)
	f.seek(0)


def _lastNewlineEnd(f, size):
	"""Return the offset just after the last b'\\n' within the first ``size`` bytes of ``f``, or 0."""
	position = size
	while position > 0:
		step = min(65536, position)
		position -= step
		f.seek(position)
		index = f.read(step).rfind(b'\n')
		if index >= 0:
			return position + index + 1
	return 0


#: A compressed file at most this large is decoded to tell whether it holds anything (_holdsNothing): an empty
#: stream is 9 to 40 bytes, and a file of only empty streams is never much larger.
_EMPTY_STREAMS_MAX = 4096


def _holdsNothing(f, codec, size):
	"""True when the open binary file ``f`` (read at its raw level), ``size`` bytes long, holds no line: it has no
	byte, or, compressed in ``codec``, only complete empty streams, which a codec's writer closed with nothing
	written leaves (gzip.open(p, 'wb').close(), a clear of a store with no header). A reader reads the same from
	both: nothing. Only a file of at most _EMPTY_STREAMS_MAX bytes is decoded for it (``f`` is left at offset 0);
	a damaged one holds something (bytes another writer left, not this store's empty file)."""
	if not size:
		return True
	if not codec or size > _EMPTY_STREAMS_MAX or not _codecSupported(codec):
		return False
	f.seek(0)
	data = f.read(size)
	f.seek(0)  # where a rewrite that looked expects it
	text, damage = _decodeMembers(codec, data)
	return not text and not damage


def _fileHoldsNothing(fileName):
	"""_holdsNothing for the file ``fileName``, which exists."""
	with _openToRead(fileName) as f:
		return _holdsNothing(f, _fileCodec(fileName), os.fstat(f.fileno()).st_size)


#: How many of the last bytes of a compressed file an append looks at first (_lastByte): one read gives this many, and a member that a few rows were
#: appended as is some hundred bytes long. Many rows in one call make one of up to _DEFAULT_MEMBER_SIZE of text: where these bytes begin no member, it
#: looks that much further.
_LAST_MEMBER_MAX = 1 << 16


def _lastByte(f, codec, size, padding=b'\0'):
	"""The last byte of the text of the open file ``f``, ``size`` bytes compressed in ``codec``, b'' where its last member holds nothing. None where that is not seen
	to be whole: it begins within the file's last _LAST_MEMBER_MAX + _DEFAULT_MEMBER_SIZE bytes (TSVZ writes none that is longer, but for one line), and nothing but
	``padding`` bytes stands behind it."""
	for look in (_LAST_MEMBER_MAX, _LAST_MEMBER_MAX + _DEFAULT_MEMBER_SIZE):
		f.seek(max(size - look, 0))
		tail = f.read(min(size, look))
		start = tail.rfind(_CODECS[_CODEC_NAMES[codec]][3])
		if start >= 0 or size <= look:
			break
	if start < 0:
		return None
	decompressor, view, last = _newDecompressor(codec), memoryview(tail), b''
	while start < len(tail) and not decompressor.eof:
		try:
			text = decompressor.decompress(view[start:start + (1 << 12)])  # (small pieces: what one decodes to is held, and xz text can shrink 40-fold)
		except Exception as e:  # (damage, or a member's bytes that look like a beginning)
			_raiseUndecoded(e)
			return None
		start, last = start + (1 << 12), text[-1:] or last
	return last if decompressor.eof and not (decompressor.unused_data + tail[start:]).strip(padding) else None


def _textsEnd(f, codec, end):
	"""_lastByte of the first ``end`` bytes of ``f``, past empty members (as `bgzip` ends each of its outputs with, which tell nothing: the one in front does). b'\\n' where no text is there."""
	last = _lastByte(f, codec, end) if end else b'\n'
	while last == b'' and end > 0:
		at = max(end - _LAST_MEMBER_MAX, 0)
		f.seek(at)
		end = at + f.read(end - at).rfind(_CODECS[_CODEC_NAMES[codec]][3])
		last = _lastByte(f, codec, end) if end > 0 else b'\n'
	return last


def _raiseUndecoded(e):
	"""Raise ``e``, which a decoder's call raised, where it is no word of the decoder on its bytes: no memory, or a signal handler's (a time limit's TimeoutError ends a wait)."""
	_raiseNoMemory(e)
	if not (type(e) is OSError or type(e).__name__ in ('error', 'LZMAError', 'ZstdError', 'EOFError')):
		raise e


def _beginsWithLineEnd(f, codec, at):
	"""Whether the member at ``at`` of the open file is seen to begin with a line end."""
	f.seek(at)
	try:
		reader = _newDecompressor(codec)
		for piece in iter(functools.partial(f.read, 1 << 12), b''):  # (a bz2 block, of up to 900 KB, gives nothing until all of it is there)
			text = reader.decompress(piece)
			if text or reader.eof:
				return text[:1] == b'\n'
	except Exception as e:
		_raiseUndecoded(e)
	return False


def _atRest(f, size):
	"""Whether the open file ``f``, seen ``size`` bytes long with no whole member at its end, stays like that: that is a killed writer's, or one too long to look at.
	A program that takes no lock may be writing it just now, in pieces, as `gzip -c >>` does, and what is put between two of them is lost with it. Those of gzip 1.13
	came some 14 ms apart, and further on a busy machine: so once nothing has come for _CUT_WAIT, by the file's time twice that, as this can be a second old already as it
	is set (ext3 keeps whole seconds; nor for _HOLD_STILL: a server's clock can be another)."""
	time.sleep(_HOLD_STILL)
	return f.seek(0, os.SEEK_END) == size and not time.time() - os.fstat(f.fileno()).st_mtime < 2 * _CUT_WAIT  # (a time still to come counts as just now)


#: How old a store's last change is, in seconds, for nobody to be within a block of it (_awaitBlock): a minute. Of a program that pauses that long within one nobody would wait for the next piece
#: anyway (_atRest), and a server's clock that is behind makes a file look older than it is, by some seconds mostly.
_LONG_AGO = 60
#: The requests that append to a store: a pop and a delete too, their deletion lines.
_APPENDS = ('set', 'append', 'setdefault', 'delete', 'pop', 'popitem')


def _awaitBlock(path, operation='append', delimiter='\t'):
	"""Wait until the last member of the compressed file ``path`` is whole and ends a line (_lastByte), or is at rest (_atRest), where a program that takes no lock is writing it just now
	(`gzip -c rows >> store`; `bgzip` and `pbzip2` cut their text into members at a count of bytes): an append between two of its pieces would break it, or the row that goes on in the next. Asked by path, right before the request itself, by a command, a TSVZClient and
	appendTabularFile(), which hold no lock of the file then, have the file not open and have told nobody that a row is taken: so a Ctrl-C or a time limit in here leaves everything as it
	was, and a file that is put in the place of this one meanwhile is the one written to. Nobody else waits: a TSVZed and the writer of a `tsvz serve` hold rows that
	they have taken, which a kill would lose, and others stand behind them; a TSVZedLite is made for one writer. No limit: _tellOfWaits says after _LOCK_TOLD that it waits.
	Returns whether it waited: the caller's server can have stopped since."""
	codec = operation in _APPENDS and _fileCodec(path)
	if not codec or not _codecSupported(codec) or _LOCK_KIND == 'lockf' or path.lower().endswith('.lzma') or not os.path.isfile(path):
		# (_codecSupported first: it loads what the writer thread is not to import. lockf: this look would let go of the lock that another thread holds on the file, as it closes it.
		# .lzma: `lzma -c >>` writes the older format, in which nothing tells, from the end, where a member begins: beside such a program this never ended)
		return False
	with _unlessStopped(TimeoutError), _openToRead(path) as f:  # (what cannot be read here fails at the write, which says so)
		if time.time() - os.fstat(f.fileno()).st_mtime >= _LONG_AGO:  # (to look at the end of one member of many MB, and to see it at rest, took 14 ms at each request)
			return False
		size = f.seek(0, os.SEEK_END)
		seen = _lastByte(f, codec, size, b'') if size else b''
		if seen in (b'', b'\n'):
			return False
		if operation in ('delete', 'pop', 'popitem') and not _isSpecPath(path) and _legacyFileWidth(
				map(_legacyRawLine, _firstLines(f, codec)), (), False, 'utf8', delimiter) == 1:
			return False  # (a list of one column, out of which the key's lines are taken: such a block stays where it is, _dropKeys. -1: no line yet, its first block is under way)
		try:
			_waitBegins(f.fileno(), path, _AT_BLOCK)
			_untilWhole(f, codec, size, seen)
		finally:
			_WAITS.pop(f.fileno(), None)
		return True
	return False


#: After how many members in a row that begin with a line end, each behind one that ends within a line, an append takes it that their program writes the line end first
#: (`printf '\njob' | gzip -c >>`): each line is whole then, and there is no end to wait for. Text that is cut at a count of bytes is so by chance, the more often the shorter its
#: rows are: beside such members 28 of 1,500 appends ended their wait within a row of 8 bytes, 3 of 1,500 within one of 20, none of 500 of 50; with 6, none of 5,000. Not 6: an
#: append waits a pause more for each member, beside such a printf each 0.9 s up to 2.7 s with 3 and 5.4 s with 6, each 1 s up to 3.0 and 6.0 s.
_ENDS_FIRST = 3


def _untilWhole(f, codec, size, seen):
	"""The loops of _awaitBlock, in a function of their own (as _writeAll's is), from the look that saw ``seen`` (_lastByte) at the end of ``size`` bytes. Not even zero bytes
	may stand behind the last member here: another program's rewrite, a pop's, puts its copy and a page of them behind a block that is under way, while it works. Such an
	end counts once it is at rest. No longer than the file has its name: the one that is put in its place is the one written to."""
	first, whole = 0, size if seen else None  # (whole: where the last member that was seen whole ended)
	while size and seen not in (b'', b'\n') and first < _ENDS_FIRST and _fileIdentity(os.stat(f.name)) == _fileIdentity(os.fstat(f.fileno())):
		since = time.monotonic()
		while f.seek(0, os.SEEK_END) == size:
			if _atRest(f, size) or time.monotonic() - since >= _CUT_WAIT and f.seek(0, os.SEEK_END) == size:  # (whatever its time says: a `touch` moves that too. Looked at once
				# more: this process can have been held up itself, by a Ctrl-Z or a busy host, while the other went on)
				return
		size = f.seek(0, os.SEEK_END)
		seen = _lastByte(f, codec, size, b'')
		if seen is not None:
			first, whole = first + 1 if whole and _beginsWithLineEnd(f, codec, whole) else 0, size


def _writeAll(fd, data):
	"""Write all of ``data`` where ``fd`` stands, unbuffered: os.write may take only part of it.

	A function of its own for its loop (5.20): the exception table can leave out the back jump of a loop inside a ``try``
	or ``with`` body, where a Ctrl-C then skips that body's clean-up (Python 3.13; 3.12 leaves the jump out too but looks
	the clause up one instruction before the loop's top, which was inside here). The table covers a call."""
	view = memoryview(data)
	while view:
		view = view[os.write(fd, view):]


def _ownBegin(there, data, served):
	"""Where in ``there``, which ends with what a write that failed has left of ``data``, that begins; an error where it is not seen. On NFS (``served``) it is at the front, with zero bytes where the
	server took only what comes behind them (a large append on a mount with `sync`). A function of its own for its loops: see _writeAll."""
	if served and not all(had in (0, new) for had, new in zip(there, data)):
		raise ValueError('not what was written')
	return 0 if served else next(at for at in range(len(there)) if data.startswith(there[at:]))


def _writeOrCut(f, data, again=True):
	"""Write all of ``data`` at the end of the open file ``f``, past any buffer of it. Returns where it went: in append mode that is behind what a program that takes no lock
	put there meanwhile. An error raises, what was written of ``data`` cut off again.

	Under its lock on NFS (_readsPast) it is synced too. The client takes a write into its pages, and learns only as they go to the server that there is no room. They go as the lock is let go of in
	any case, but that says nothing of an error, and on CentOS 7 the close behind it does not either: a row was told as written that was not there. A later kernel also says here, once, what another
	program's write was refused before: so what fails is written once more (``again``)."""
	fd, start, begun = f.fileno(), f.seek(0, os.SEEK_END), None
	served = fd in _PAST
	try:
		_byPages(fd, lambda: _writeAll(fd, data))
		if served:
			begun = os.lseek(fd, 0, os.SEEK_CUR) - len(data)
			_fsync(fd)
	except BaseException as e:
		cut = False
		try:
			# (behind what there is of data: a write that failed outright did not move it, though on NFS some of it can be there)
			end = start + len(data) if served and begun is None else os.lseek(fd, 0, os.SEEK_CUR)
			if served:
				with _unlessStopped():  # (a server that has refused a write has the client send once more what it took of it: sent behind the cut, that was zero bytes in the file)
					_fsync(fd)
			size = _sizeNow(fd)
			if start < end >= size:  # nothing written after its own bytes
				if begun is None:
					there = _readAt(fd, start, size - start)  # (a program's block can stand in front of them: it stays)
					begun = start + _ownBegin(there, data, served)
				os.ftruncate(fd, min(begun, size))  # (a server that holds less than where ours began: the file gets no longer)
				cut = True
		except Exception:
			pass  # the error raised says the append failed
		if not served or not isinstance(e, OSError) or e.errno is None:  # (None: a signal handler's)
			raise
		if not cut:
			e.uncut, e.strerror = True, '{} (part of it can be in the file: it could not be cut off again)'.format(e.strerror)
		if not cut or not again:
			raise
		return _writeOrCut(f, data, False)
	return max(start, os.lseek(fd, 0, os.SEEK_CUR) - len(data))  # (/dev/null has no end)


#: Seconds between two looks at a file that ends within a line: a .tsvz part before an append (_specAppendTo), a .tsv file before that line
#: is taken for a row (_lineWhole); or within a member (_atRest). A copy under way (`cp new.tsvz s.tsvz`) has written more by
#: then: looks 10 ms apart took none of 600 for an end that a program left behind, 1 ms apart 10 of 200 (measured with tsvz-rs).
_HOLD_STILL = 0.01


class _EndsInLine(Exception):
	"""A .tsvz part ends within a line, not where the last look found it to: args[0] is that end (_appendOpen). Nothing was written."""


def _appendOpen(f, payload, codec=None, header=None, tailPolicy='newline', reporter=None, fsync=False, memberSize=None,
				wide=None, written=None):
	"""Append ``payload`` (whole lines, each ending in b'\\n') to the open file ``f``: the one write of every append
	to a legacy file (and of _specAppendTo's to a spec part). Returns the offset in ``f`` where the payload's first
	line begins (for a compressed file, where what was written begins).

	``f`` is binary, readable and seekable, opened at its raw level ('a+b' or 'r+b', never through a codec) and
	held by the caller: locked (_lockedAppend, TSVZed.commitAppendToFile) or, for TSVZedLite, which never locks a
	legacy file, owned alone. What is written depends on what the file holds:

	- a last line with no b'\\n', in a file that is not compressed, is terminated first (``tailPolicy`` 'newline': to a
	  legacy reader it is a record) or, in a spec part, cut off, as those bytes were never committed (spec §4.3), noted on
	  ``reporter``; in a compressed file, of either kind, an empty line goes first where its text is not seen to end one
	  (_lastByte; one more line under a checksum of the program's own, spec §15.4). It is cut off only where ``tailPolicy``
	  is that same end, the file's
	  size and where its last whole line ends, from a look before this one: else _EndsInLine is raised, and nothing changed;
	- nothing (_holdsNothing: no byte, or only empty compressed streams): ``header`` first, when it is not None:
	  what the file begins with (a legacy store's header line, _specBeginning), without its last newline, b'' for
	  nothing, or a function that makes it, called only then (a header that cannot be encoded refuses only an append
	  that would write it). An append to an empty file writes the header first, as creating the file does: a file a
	  rewrite cut short (a full disk, a KeyboardInterrupt) or another process emptied is left empty, and rows
	  there with no header would read with the first one taken for the header (a mismatch, the row lost).

	Where a program that takes no lock (`prog >> store &`) came between that look and the write with a block that ends within a line, the payload's first row went on in
	that line: told as written, and gone. So all of it goes in once more, behind a line end; two lines that say the same are one to a reader.

	``wide``, for a legacy file (_RowsAsWide), makes the payload's rows as wide as the file's first lines say, looked at here
	through ``f``: under the lock the append holds, no rewrite changes them.

	An empty ``payload`` only begins a file that holds nothing (_specEnsureStore), and leaves any other as it is.

	For a ``codec`` the bytes are compressed as whole members (_compressBytes; ``memberSize``): no codec writer is
	made, whose close would write a member of its own. They are written with os.write, past any buffer of ``f``
	(nothing is left in one for a close to write later), and synced with ``fsync``. An error raises; one in the
	write first cuts off again what it wrote of them, so an append cut short (a full disk) leaves no torn row for
	a reader, or a merge, to take for a row (a failed sync leaves what was all written, but on NFS, _writeOrCut). ``written``, a list, gets
	the bytes written once they all are, as they are on disk.
	"""
	f.flush()
	size = f.seek(0, os.SEEK_END)
	prefix = b''
	if size and payload and not codec:
		if not _endsLine(f, size):
			if tailPolicy == 'newline':
				prefix = b'\n'
				if reporter is not None:
					reporter.note('missing-newline', None, 'last line had no trailing newline; added one before appending')
			else:
				keep = _lastNewlineEnd(f, size)
				if tailPolicy != (size, keep):
					raise _EndsInLine((size, keep))
				f.seek(keep)
				tail = f.read(size - keep)
				f.truncate(keep)
				size = keep
				if reporter is not None:
					reporter.note('truncated-tail', None, 'removed uncommitted tail {!r} before appending'.format(tail[:80]))
	begun = header is None or not _holdsNothing(f, codec, size)
	if not begun:
		prefix = header() if callable(header) else header
		prefix = prefix and prefix + b'\n'
	if wide is not None:
		payload = b'\n'.join(wide(payload.split(b'\n'), _firstLines(f, codec) if begun and size else [prefix]))
	data = prefix + payload
	if not data:
		return size
	if codec:
		data = _compressBytes(codec, data, memberSize=memberSize)
		# (one look, and no wait under the lock: who asks for the append has waited, _awaitBlock. A block that a program with no lock has begun since is broken, as up to 5.36)
		if _textsEnd(f, codec, f.seek(0, os.SEEK_END) if size and begun else 0) != b'\n':
			prefix, data = b'\n', _compressBytes(codec, b'\n') + data
	try:
		start = _writeOrCut(f, data)
		if start > size and not prefix and not (_textsEnd(f, codec, start) == b'\n' if codec else _endsLine(f, start)):
			# (the line end first: another such block can have come since. Behind a front of a member, of which _lastByte sees no end, they would be read as they are: once more too)
			prefix, data = b'\n', (_compressBytes(codec, b'\n') if codec else b'\n') + data
			start = _writeOrCut(f, data)
		if written is not None:
			written.append(data)
		if fsync and f.fileno() not in _PAST:  # (there _writeOrCut did)
			_fsync(f.fileno())  # all of it was written, and is read: a sync that fails leaves it
	finally:
		if not f.closed:  # (a TSVZedLite's, closed by a signal handler that ends the program)
			_endPast(f.fileno())  # (nothing more is read under this lock)
			f.seek(0, os.SEEK_END)  # the offset ``f`` keeps is the file's again
	return start if codec else start + len(prefix)


def _appendStamped(f, payload, *args):
	"""_appendOpen(``f``, ``payload``, *``args``), ``f`` locked by the caller. Returns ``(offset, before, after)``: where the
	payload begins, and the file's ``_specStamp`` just before and after it is written, so no other locked writer's append falls
	between. Where one that takes no lock did (``echo >> s.tsvz``), ``before`` is (), which is no stamp: ``after`` is not then what
	the caller knows and wrote. ``payload`` may be a function of ``f``: where it gives nothing, nothing is written and None
	returned."""
	if callable(payload):
		payload = payload(f)
		if not payload:
			return None
	before, written = _specStamp(os.fstat(f.fileno())), []
	offset = _appendOpen(f, payload, *args, written=written)
	after = _specStamp(os.fstat(f.fileno()))
	return offset, before if after[1] == before[1] + sum(map(len, written)) else (), after


def _lockedAppend(path, payload, tailPolicy, reporter, fsync=False, header=None, codec=None, memberSize=None, wide=None):
	"""Append ``payload`` (whole records ending in b'\\n') to the file ``path`` (_appendStamped), compressed in
	``codec`` when given, under its locks: ``_pathLock`` and the file lock (``_lockFile``), so that no other writer
	that takes them writes between the look at what the file holds and the write. A missing file is created."""
	lock = _pathLock(path)
	try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
		with lock:
			with open(path, 'a+b') as f:
				_lockFile(f, mode=_APPEND)
				try:
					return _appendStamped(f, payload, codec, header, tailPolicy, reporter, fsync, memberSize, wide)
				finally:
					_unlockFile(f)
	except BaseException:
		lock.letGo()
		raise


_CODEC_SUPPORT = {}


def _codecSupported(codec):
	"""True when this Python has ``codec`` (zstd needs Python 3.14; a minimal build may lack lzma or bz2). Checked once per codec."""
	name = _CODEC_NAMES.get(codec, codec)
	if name not in _CODEC_SUPPORT:
		try:
			_newDecompressor(codec)
			_codecModule(codec)  # (the one that compresses as well, here, where who asks for a write looks first (_awaitBlock): a Ctrl-C can leave Python's import lock with the main thread for
			# good (in importlib's own clean-up, which passes over it), and the writer thread, which imported gzip then, waited for it for ever, the file locked)
			_CODEC_SUPPORT[name] = True
		except ImportError:
			_CODEC_SUPPORT[name] = False
	return _CODEC_SUPPORT[name]


def _requireCodec(codec, path=None):
	"""Raise ImportError before any write to a part in a codec this Python lacks (spec §16.5): nothing is written. ``path``:
	the part, for the message."""
	if codec and not _codecSupported(codec):
		raise ImportError('no {} support in this Python'.format(_CODEC_NAMES.get(codec, codec)) + (': {!r}'.format(path) if path else ''))


def _compressBytes(codec, data, level=1, memberSize=None):
	"""Compress ``data`` as complete members of ``codec`` (spec §16.7): each holds at most
	``memberSize`` bytes (default 1 MiB) and ends at a line boundary; a longer line is a
	member of its own. Zstandard frames carry their content checksum (spec §16.8)."""
	_requireCodec(codec)
	name = _CODEC_NAMES.get(codec, codec)
	compress = functools.partial(_codecModule(name).compress, **_codecWriteOptions(name, level))
	if name == 'gzip':  # (bytes 4 to 7 of a member say when it was made: zero, as Python 3.14 leaves them, the same text gives the same bytes, and what a file holds already is not written again)
		def compress(data, dated=compress):
			member = dated(data)
			return member[:4] + bytes(4) + member[8:]
	size = memberSize or _DEFAULT_MEMBER_SIZE
	if len(data) <= size:
		return compress(data)
	members = []
	start = 0
	while start < len(data):
		end = start + size
		if end < len(data):
			cut = data.rfind(b'\n', start, end)
			if cut < 0:
				cut = data.find(b'\n', end)
			end = len(data) if cut < 0 else cut + 1
		members.append(compress(data[start:end]))
		start = end
	return b''.join(members)


def _dirMtimeNs(path):
	"""Modification time (ns) of the directory holding ``path``, or 0."""
	try:
		return os.stat(os.path.dirname(os.path.abspath(path))).st_mtime_ns
	except OSError:
		return 0


def _fitRow(cells, width):
	"""A legacy row fitted to the column count ``width``: a narrower row is padded with empty cells; a wider one keeps
	its cells, less only the empty cells at its end past ``width`` (``a\t1\t\t`` at 2 is ``[a, 1]``, ``a\t1\t2`` stays
	whole). Never drops a non-empty cell. A ``width`` of 0 or less leaves the row as it is. Returns a list."""
	cells = list(cells)
	if width <= 0:
		return cells
	if len(cells) < width:
		return cells + [''] * (width - len(cells))
	end = len(cells)
	while end > width and not cells[end - 1]:
		end -= 1
	return cells[:end]


def _processLine(line,taskDic,correctColumnNum,strict = True,delimiter = ...,defaults = ...,
				 storeOffset = False, offset = -1, reporter = None):
	"""
	Process a line of text and update the task dictionary.

	Parameters:
	line (str): The line of text to process.
	taskDic (dict): The dictionary to update with the processed line.
	correctColumnNum (int): The expected number of columns in the line.
	strict (bool, optional): Whether to strictly enforce the correct number of columns. Defaults to True.
	defaults (list, optional): The default values to use for missing columns. Defaults to [].
	storeOffset (bool, optional): Whether to store the offset of the line in the taskDic. Defaults to False.
	offset (int, optional): The offset of the line in the file. Defaults to -1.
	reporter (_Reporter, optional): Receives a note for each line dropped by strict mode (L4).

	Returns:
	tuple: A tuple containing the updated correctColumnNum and the processed lineCache or offset.

	"""
	if defaults is ...:
		defaults = []
	if delimiter not in _ASCII:
		delimiter = get_delimiter(delimiter)
		line = _fromOlder(line, delimiter)
	line = line.strip('\x00').rstrip('\r\n')
	if not line or (line.startswith('#') and not line.startswith(DEFAULTS_INDICATOR_KEY)):
		# if verbose:
		# 	__teePrintOrNot(f"Ignoring comment line: {line}",teeLogger=teeLogger)
		return correctColumnNum , []
	# we only interested in the lines that have the correct number of columns
	lineCache = _unsanitize(line.split(delimiter),delimiter)
	if not lineCache or not lineCache[0]:
		return correctColumnNum , []
	if correctColumnNum == -1:
		if defaults and len(defaults) > 1:
			correctColumnNum = len(defaults)
		else:
			correctColumnNum = len(lineCache)
		# if verbose:
		# 	__teePrintOrNot(f"detected correctColumnNum: {len(lineCache)}",teeLogger=teeLogger)
	if len(lineCache) == 1 or not any(lineCache[1:]):
		if correctColumnNum == 1: 
			taskDic[lineCache[0]] = lineCache if not storeOffset else offset
		elif lineCache[0] == DEFAULTS_INDICATOR_KEY:
			# if verbose:
			# 	__teePrintOrNot(f"Empty defaults line found: {line}",teeLogger=teeLogger)
			defaults.clear()
			defaults[:] = [DEFAULTS_INDICATOR_KEY]
		else:
			# if verbose:
			# 	__teePrintOrNot(f"Key {lineCache[0]} found with empty value, deleting such key's representaion",teeLogger=teeLogger)
			if lineCache[0] in taskDic:
				del taskDic[lineCache[0]]
		return correctColumnNum , []
	elif len(lineCache) != correctColumnNum:
		if strict and len(lineCache) < correctColumnNum and not any(defaults[1:]):
			# (5.5: strict drops only a narrower line, which it would have to pad; a wider one is taken whole)
			if reporter is not None:
				reporter.note('strict-drop', None, 'dropped a line whose column count is not {} (strict mode)'.format(correctColumnNum))
			return correctColumnNum , []
		else:
			# a narrower line is padded to the column count; a wider one is read whole (a row is its own cells)
			lineCache = _fitRow(lineCache, correctColumnNum)
	if lineCache[0] == DEFAULTS_INDICATOR_KEY and len(lineCache) < len(defaults):
		lineCache += [''] * (len(defaults) - len(lineCache))  # (a defaults cell it lacks is the one before it)
	# now replace empty values with defaults
	if defaults and len(defaults) > 1:
		for i in range(1,len(lineCache)):
			if not lineCache[i] and i < len(defaults) and defaults[i]:
				lineCache[i] = defaults[i]
	if lineCache[0] == DEFAULTS_INDICATOR_KEY:
		# if verbose:
		# 	__teePrintOrNot(f"Defaults line found: {line}",teeLogger=teeLogger)
		defaults[:] = lineCache
		return correctColumnNum , []
	taskDic[lineCache[0]] = lineCache if not storeOffset else offset
	# if verbose:
	# 	__teePrintOrNot(f"Key {lineCache[0]} added",teeLogger=teeLogger)
	return correctColumnNum, lineCache

def _read_last_valid_line_forward(fileName, taskDic, correctColumnNum, verbose=False, teeLogger=None,
								  strict=False, encoding='utf8', delimiter=...,
								  defaults=None, storeOffset=False, begin=0):
	"""
	Forward, single-pass variant of read_last_valid_line for compressed files.

	Backward chunked seeking forces a full re-decompress on every seek (and is not
	reliably supported for some codecs e.g. zstd), so for compressed files we decompress
	once, streaming forward, and keep only the last valid line / offset. A scratch dict is
	used so memory stays flat instead of accumulating the whole file into taskDic.
	"""
	if defaults is None:
		defaults = []
	delimiter = get_delimiter(delimiter, file_name=fileName)
	last_valid = -1 if storeOffset else []
	scratch = {}
	reporter = _Reporter(fileName, teeLogger)
	try:
		with _readLock(fileName), openFileAsCompressed(fileName, 'rb', encoding=encoding, teeLogger=teeLogger) as file:
			while True:
				offset = file.tell()
				try:
					line = file.readline()
				except _DamagedStream as e:  # raised at the end of the text: every member that checks out was read (L5)
					reporter.note('damaged', None, _streamDamage(e))
					break
				if not line:
					break
				if offset < begin or not line.strip():
					continue
				correctColumnNum, lineCache = _processLine(
					line=line.decode(encoding=encoding, errors='replace'),
					taskDic=scratch,
					correctColumnNum=correctColumnNum,
					strict=strict,
					delimiter=delimiter,
					defaults=defaults,
					storeOffset=storeOffset,
					offset=offset,
				)
				if lineCache:
					last_valid = offset if storeOffset else lineCache
	finally:
		reporter.flush()
	return last_valid

def read_last_valid_line(fileName, taskDic, correctColumnNum, verbose=False, teeLogger=None, strict=False,
						 encoding = 'utf8',delimiter = ...,defaults = ...,storeOffset = False, begin = 0):
	"""
	Reads the last valid line from a file.

	Args:
		fileName (str): The name of the file to read.
		taskDic (dict): A dictionary to pass to processLine function.
		correctColumnNum (int): A column number to pass to processLine function.
		verbose (bool, optional): Whether to print verbose output. Defaults to False.
		teeLogger (optional): Logger to use for tee print. Defaults to None.
		encoding (str, optional): The encoding of the file. Defaults to None.
		strict (bool, optional): Whether to enforce strict processing. Defaults to False.
		delimiter (str, optional): The delimiter used in the file. Defaults to None.
		defaults (list, optional): The default values to use for missing columns. Defaults to [].
		storeOffset (bool, optional): Instead of storing the data in taskDic, store the offset of each line. Defaults to False.
		begin (int, optional): Where the first row begins, behind the header (the offset in the text). Defaults to 0.

	Returns:
		list: The last valid line as a list of strings, or an empty list if no valid line is found.
	"""
	if _isSpecPath(fileName):
		return _specReadTabularFile(fileName, teeLogger=teeLogger, lastLineOnly=True, verifyHeader=False,
									verbose=verbose, encoding=encoding, strict=strict, delimiter=delimiter,
									defaults=defaults, correctColumnNum=correctColumnNum, storeOffset=storeOffset)
	chunk_size = 1024  # Read in chunks of 1024 bytes
	last_valid_line = []
	if defaults is ...:
		defaults = []
	delimiter = get_delimiter(delimiter,file_name=fileName)
	if verbose:
		__teePrintOrNot(f"Reading last line only from {fileName}",teeLogger=teeLogger)
	if _isCompressedFile(fileName):
		# Backward seeking through a codec is slow/unsupported; decompress once, forward.
		return _read_last_valid_line_forward(
			fileName, taskDic, correctColumnNum, verbose=verbose, teeLogger=teeLogger,
			strict=strict, encoding=encoding, delimiter=delimiter, defaults=defaults,
			storeOffset=storeOffset, begin=begin)
	with _readLock(fileName), openFileAsCompressed(fileName, 'rb',encoding=encoding, teeLogger=teeLogger) as file:
		file.seek(0, os.SEEK_END)
		file_size = file.tell()
		buffer = b''
		position = file_size
		processedSize = 0

		while position > begin:
			# Read chunks from the end of the file
			read_size = min(chunk_size, position - begin)
			position -= read_size
			file.seek(position)
			chunk = file.read(read_size)
			
			# Prepend new chunk to buffer
			buffer = chunk + buffer
			
			# Split the buffer into lines
			lines = buffer.split(b'\n')

			# When more of the file remains to the left, lines[0] may be an
			# incomplete line; defer it (it is carried into the next chunk via
			# `buffer = lines[0]` below) so it is counted/processed exactly once.
			# Only when we have reached the first line (position == begin) is
			# lines[0] a complete line that must be processed here.
			lowest = 1 if position > begin else 0
			# Process lines from the last to the first
			for i in range(len(lines) - 1, lowest - 1, -1):
				processedSize += len(lines[i]) + 1  # +1 for the newline character
				if lines[i].strip():  # Skip empty lines
					# Process the line
					correctColumnNum, lineCache = _processLine(
						line=lines[i].decode(encoding=encoding,errors='replace'),
						taskDic=taskDic,
						correctColumnNum=correctColumnNum,
						strict=strict,
						delimiter=delimiter,
						defaults=defaults,
						storeOffset=storeOffset,
						offset=file_size - processedSize + 1
					)
					# If the line is valid, return it
					if lineCache:
						if storeOffset :
							return file_size - processedSize + 1
						return lineCache
			
			# Keep the last (possibly incomplete) line in buffer for the next read
			buffer = lines[0]
			# (no row yet: as much as one read brings, which on NFS is a call to the server, some 500 KiB of it. By 1 KiB, 20,000 deletions at a file's end were 235 calls and 28 MB there.
			# A long line: twice as much each time, some twenty at 1 GB)
			chunk_size = max(1024, getattr(os.fstat(file.fileno()), 'st_blksize', 0), len(buffer))

	# Return empty list if no valid line found
	if storeOffset:
		return -1
	return last_valid_line

@functools.lru_cache(maxsize=None)
def _get_sanitization_re(delimiter = ...):
	delimiter = get_delimiter(delimiter)
	return re.compile(r"(</sep/>|</LF/>|<sep>|<LF>|\n|" + re.escape(delimiter) + r")")

_sanitize_replacements = {
	"<sep>":"</sep/>",
	"<LF>":"</LF/>",
	"\n":"<LF>",
}
_inverse_sanitize_replacements = {v: k for k, v in _sanitize_replacements.items()}

def _sanitize(data,delimiter = ...):
	if not data:
		return data
	delimiter = get_delimiter(delimiter)
	def repl(m):
		tok = m.group(0)
		if tok == delimiter:
			return "<sep>"
		if tok == "</sep/>":
			eprint("Warning: '</sep/>' is a reserved token and is invalid as field data; "
				   "it will be read back as the literal '<sep>'.")
			return tok
		if tok == "</LF/>":
			eprint("Warning: '</LF/>' is a reserved token and is invalid as field data; "
				   "it will be read back as the literal '<LF>'.")
			return tok
		return _sanitize_replacements.get(tok, tok)
	pattern = _get_sanitization_re(delimiter)
	if isinstance(data,str):
		return pattern.sub(repl, data)
	else:
		return [pattern.sub(repl,str(segment)) if segment or segment == 0 else '' for segment in data]  # (0 is a value: _textCells)

def _unsanitize(data,delimiter = ...):
	if not data:
		return data
	delimiter = get_delimiter(delimiter)
	def repl(m):
		tok = m.group(0)
		if tok == "<sep>":
			return delimiter
		return _inverse_sanitize_replacements.get(tok, tok)
	pattern = _get_sanitization_re(delimiter)
	if isinstance(data,str):
		return pattern.sub(repl, data.rstrip())
	else:
		return [pattern.sub(repl,str(segment).rstrip()) if segment else '' for segment in data]

def _formatHeader(header,verbose = False,teeLogger = None,delimiter = ...):
	"""
	Format the header string.

	Parameters:
	- header (str or list): The header string or list to format.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- teeLogger (object, optional): The tee logger object for printing output. Defaults to None.

	Returns:
		list: The formatted header list of string.
	"""
	if isinstance(header,str):
		delimiter = get_delimiter(delimiter)
		header = _fromOlder(header, delimiter).split(delimiter)
	else:
		try:
			header = [str(s) for s in header]
		except Exception:
			if verbose:
				__teePrintOrNot('Invalid header, setting header to empty.','error',teeLogger=teeLogger)
			header = []
	return [s.rstrip() for s in header]

def _headerCellsMatch(header, cells):
	"""Whether the formatted line ``cells`` holds ``header`` (the rule of ``_lineContainHeader``)."""
	return len(header) == len(cells) and all(header[i] in cells[i] for i in range(len(header)))


def _sameCells(a, b):
	"""Whether the cell lists ``a`` and ``b`` are the same once the whitespace around each cell is taken off: the exact
	rule by which a header and a line 1 that widens it are told apart (_legacyReadHeader, _legacyWidened), never the
	containment of ``_headerCellsMatch``, under which a line 1 that only resembles the header would pass for it."""
	return len(a) == len(b) and all(x.strip() == y.strip() for x, y in zip(a, b))


def _lineOneCells(line, delimiter):
	"""The cells of ``line``, a legacy line 1, as a header and a line 1 that widens it, or that it widens, are compared
	(_legacyExtendsHeader, _legacyWidened): no line end or UTF-8 byte order mark (Excel writes one), no whitespace around a
	cell, and no empty cells at its end."""
	return _trimmedCells(cell.strip() for cell in _fromOlder(line, delimiter).rstrip('\r\n').lstrip('\ufeff').split(delimiter))


def _legacyHeaderWidth(header, line, delimiter):
	"""How many cells ``line``, a legacy line 1, has, its empty cells at the end too, when it holds ``header`` or widens it (the
	same leading cells, _lineOneCells, then others that are named); else 0."""
	cells = _lineOneCells(line, delimiter)
	if len(cells) < len(header) or not _sameCells(header, cells[:len(header)]) or not all(cells[len(header):]):
		return 0
	return len(_fromOlder(line, delimiter).rstrip('\r\n').split(delimiter))


def _legacyExtendsHeader(header, line, delimiter):
	"""The cell count of ``line``, a legacy line 1, when it is ``header`` widened by a program (_legacyHeaderWidth); else 0. A store
	reads such a file at that count, loose: what its whole read does (_legacyReadHeader) and its rewrite's look at the same lines
	(_snapshotForRewrite) both ask here."""
	return _legacyHeaderWidth(header, line, delimiter) if len(_lineOneCells(line, delimiter)) > len(header) else 0


def _inLine(text, encoding, errors='strict'):
	"""The bytes of ``text``, a delimiter or a marker, as they stand inside a line: utf-8-sig puts a byte order mark before each text
	that it encodes."""
	return ('.' + text).encode(encoding, errors)[len('.'.encode(encoding)):]


def _firstCellIn(line, delimiter, encoding):
	"""The bytes of the first cell of ``line``, which ends where its text says that it does: in an encoding such as GBK the byte of a
	delimiter (``|``) can be the second half of a character."""
	d = _inLine(delimiter, encoding)
	end = line.find(d)
	while end >= 0 and delimiter not in line[:end + len(d)].decode(encoding, errors='replace'):
		end = line.find(d, end + 1)
	return line if end < 0 else line[:end]


class _RowsAsWide(object):
	"""The one rule by which every writer pads a row it adds to a legacy file: to the column count that the file's first lines say
	(count), whatever count the writer itself reads the file by. A strict reader leaves a shorter row out, and goes on giving
	the key's old one. ``header``: the writer's, none where it is not to be verified.

	The count is remembered from the first look that found a keyed line. Only a rewrite changes that line, so each append makes
	one of these, and looks under its lock; a TSVZedLite, the only writer of its file, keeps one until it reads the file again."""

	def __init__(self, header, encoding, delimiter):
		self.header = header
		self.encoding = encoding or 'utf8'
		self.delimiter = delimiter
		self.width = 0  # the count, once a keyed line of the file has said it

	def __call__(self, rows, lines):
		"""The lines ``rows`` (bytes, without their newline) as they are to be written to a file whose first lines are ``lines``: a
		row that holds a value padded with empty cells. A wider one is whole, and a deletion line stays as it is: a reader that
		counts cells the spec's way (tsvz-rs) reads it as one."""
		width, out = self.width, []
		for row in rows:
			text = row.decode(self.encoding, errors='replace')
			cells = text.count(self.delimiter) + 1
			if (cells < width or not width) and any(text.split(self.delimiter)[1:]):
				width = width or self.count(lines, rows)
				if cells < width:
					row += _inLine(self.delimiter, self.encoding) * (width - cells)
			out.append(row)
		return out

	def count(self, lines, rows=()):
		"""What the file's first ``lines`` (bytes, read no further than it must) say, or where none of them is keyed the first of
		``rows``, which go after them: the first keyed line's count, from which a strict reader given nothing counts, and at least
		that of a comment on line 1 that is the header, from which one given it does. -1 for none."""
		lines = iter(lines)
		first = next(lines, b'')
		named = _legacyHeaderWidth(self.header, first.decode(self.encoding, errors='replace'), self.delimiter) if any(self.header) else 0
		keyed = _legacyFileWidth(itertools.chain((first,), lines), (), False, self.encoding, self.delimiter)
		if keyed > 0:
			self.width = max(named, keyed)
			return self.width
		return max(named, _legacyFileWidth(rows, (), False, self.encoding, self.delimiter)) or -1


def _storeWide(store):
	"""_RowsAsWide for ``store``, a TSVZed or a TSVZedLite of a legacy file."""
	return _RowsAsWide(store.header if store.verifyHeader else (), store.encoding, store.delimiter)


def _headerMatches(header, line, delimiter):
	"""Whether ``line`` holds ``header``, as ``_lineContainHeader`` judges it, saying nothing."""
	return _headerCellsMatch(header, _formatHeader(line, delimiter=get_delimiter(delimiter)))


def _isHeaderLine(header, line, delimiter):
	"""Whether ``line`` is the header ``header`` to the CLI's ``--x-header`` rule: the same number of cells, each equal
	once the whitespace around it (and the line's end, and a UTF-8 byte order mark before it, as Excel writes one) is
	taken off. Stricter than 3.39's ``_lineContainHeader``."""
	cells = _fromOlder(line, delimiter).rstrip('\r\n').lstrip('\ufeff').split(delimiter)
	return len(cells) == len(header) and all(a.strip() == b.strip() for a, b in zip(cells, header))


def _headerMismatch(header, line, teeLogger, strict, delimiter):
	"""Print 3.39's "Header mismatch" (as ``_lineContainHeader`` prints it) for ``line``; raise as it does when strict."""
	__teePrintOrNot(f"Header mismatch: \n{_formatHeader(line, delimiter=delimiter)} \n!= \n{header}",teeLogger=teeLogger)
	if strict:
		raise ValueError("Data format error! Header mismatch")


def _lineContainHeader(header,line,verbose = False,teeLogger = None,strict = False,delimiter = ...):
	"""
	Verify if a line contains the header.

	Parameters:
	- header (str): The header string to verify.
	- line (str): The line to verify against the header.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- teeLogger (object, optional): The tee logger object for printing output. Defaults to None.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to False.

	Returns:
	bool: True if the header matches the line, False otherwise.
	"""
	delimiter = get_delimiter(delimiter)
	line = _formatHeader(line,verbose=verbose,teeLogger=teeLogger,delimiter=delimiter)
	if verbose:
		__teePrintOrNot(f"Header: \n{header}",teeLogger=teeLogger)
		__teePrintOrNot(f"First line: \n{line}",teeLogger=teeLogger)
	if not _headerCellsMatch(header, line):
		__teePrintOrNot(f"Header mismatch: \n{line} \n!= \n{header}",teeLogger=teeLogger)
		if strict:
			raise ValueError("Data format error! Header mismatch")
		return False
	return True

def _verifyFileExistence(fileName,createIfNotExist = True,teeLogger = None,header = [],encoding = 'utf8',strict = True,delimiter = ...,errors = 'strict'):
	"""
	Verify the existence of the tabular file.

	Parameters:
	- fileName (str): The path of the tabular file.
	- createIfNotExist (bool, optional): Whether to create the file if it doesn't exist. Defaults to True.
	- teeLogger (object, optional): The tee logger object for printing output. Defaults to None.
	- header (list, optional): The header line to verify against. Defaults to [].
	- encoding (str, optional): The encoding of the file. Defaults to 'utf8'.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to True.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.

	Returns:
	bool: True if the file exists, False otherwise.
	"""
	delimiter = get_delimiter(delimiter, file_name=fileName)
	ext = _parsePartName(fileName).ext
	for name in ('tsv', 'csv', 'nsv', 'psv'):
		if delimiter == _EXTENSION_DELIMITERS[name] and ext != name:
			__teePrintOrNot(f'Warning: Filename {fileName} does not end with .{name}','warning',teeLogger=teeLogger)
	if _noFile(fileName):
		if createIfNotExist:
			# Encode first: a header that cannot be written must not leave an empty file behind.
			headerBytes = _encodeRow(_sanitize(_formatHeader(header,
											 teeLogger=teeLogger,
											 delimiter=delimiter,
											 ),delimiter=delimiter),delimiter,encoding,errors,what='header')
			lock, reason, cause = _pathLock(fileName), 'a directory, or a link that leads nowhere, has that name', None
			try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
				codec = _fileCodec(fileName)
				data = _compressBytes(codec, headerBytes + b'\n') if codec else headerBytes + b'\n'  # before: no gap
				# Not over a file another writer made since it was looked for ('x+b'), nor a link (its target is made),
				# and under the lock, as every writer writes: an append that took it first has written the header.
				# ('+': _writeOrCut reads back what a refused write left, to cut it off)
				with lock, open(os.path.realpath(fileName), 'x+b') as file:  # lockf excludes no thread
					_lockFile(file, mode=_APPEND)
					try:
						if not os.fstat(file.fileno()).st_size:
							_writeOrCut(file, data)
					finally:
						_seekRawStart(file)  # msvcrt unlocks from the raw position: the range it locked
						_unlockFile(file)
				__teePrintOrNot('Created '+fileName,teeLogger=teeLogger)
				return True
			except FileExistsError:
				if os.path.exists(fileName) and not os.path.isdir(fileName):
					_refuseNoFile(fileName)  # (raises for a FIFO or a socket: no writer's file)
					return True  # another writer made it meanwhile (not a directory, nor a link that leads nowhere)
			except Exception as e:
				reason, cause = str(e) or type(e).__name__, e
			except BaseException:
				lock.letGo()
				raise
			__teePrintOrNot('Failed to create {}: {}'.format(fileName, reason),'error',teeLogger=teeLogger)
			if strict:
				raise FileNotFoundError('Failed to create {}: {}'.format(fileName, reason)) from cause  # (a program can tell a full disk by it from a directory of that name)
			return False
		elif strict:
			__teePrintOrNot('File not found','error',teeLogger=teeLogger)
			raise FileNotFoundError("File not found")
		else:
			return False
	return True

def readTSV(fileName,teeLogger = None,header = '',createIfNotExist = False, lastLineOnly = False,verifyHeader = True,
			verbose = False,taskDic = None,encoding = 'utf8',strict = True,delimiter = '\t',defaults = ...,
			correctColumnNum = -1,errors = 'strict'):
	"""
	Compatibility method, calls readTabularFile. 
	Read a Tabular (CSV / TSV / NSV) file and return the data as a dictionary.

	Parameters:
	- fileName (str): The path to the Tabular file.
	- teeLogger (Logger, optional): The logger object to log messages. Defaults to None.
	- header (str or list, optional): The header of the Tabular file. If a string, it should be a tab-separated list of column names. If a list, it should contain the column names. Defaults to ''.
	- createIfNotExist (bool, optional): Whether to create the file if it doesn't exist. Defaults to False.
	- lastLineOnly (bool, optional): Whether to read only the last valid line of the file. Defaults to False.
	- verifyHeader (bool, optional): Whether to verify the header of the file. Defaults to True.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- taskDic (OrderedDict, optional): The dictionary to store the data. Defaults to an empty OrderedDict.
	- encoding (str, optional): The encoding of the file. Defaults to 'utf8'.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to True.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t'.
	- defaults (list or str, optional): The default values to use for missing columns: a list, whose first cell stands in the key's column, or text, which TSVZed reads the same (split at the delimiter, '#_defaults_#' first or not). The caller's list is left as it is. Defaults to [].
	- correctColumnNum (int, optional): The expected number of columns in the file. If -1, it will be determined from the first valid line. Defaults to -1.

	Returns:
	- OrderedDict: The dictionary containing the data from the Tabular file.

	Raises:
	- Exception: If the file is not found or there is a data format error.

	"""
	errors = _checkErrors(errors)
	return readTabularFile(fileName,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,
						   lastLineOnly = lastLineOnly,verifyHeader = verifyHeader,verbose = verbose,taskDic = taskDic,
						   encoding = encoding,strict = strict,delimiter = delimiter,defaults=defaults,
						   correctColumnNum = correctColumnNum,errors = errors)

def readTabularFile(fileName,teeLogger = None,header = '',createIfNotExist = False, lastLineOnly = False,verifyHeader = True,
					verbose = False,taskDic = None,encoding = 'utf8',strict = True,delimiter = ...,defaults = ...,
					correctColumnNum = -1,storeOffset = False,errors = 'strict'):
	"""
	Read a Tabular (CSV / TSV / NSV) file and return the data as a dictionary.

	Parameters:
	- fileName (str): The path to the Tabular file.
	- teeLogger (Logger, optional): The logger object to log messages. Defaults to None.
	- header (str or list, optional): The header of the Tabular file. If a string, it should be a tab-separated list of column names. If a list, it should contain the column names. Defaults to ''.
	- createIfNotExist (bool, optional): Whether to create the file if it doesn't exist. Defaults to False.
	- lastLineOnly (bool, optional): Whether to read only the last valid line of the file. Defaults to False.
	- verifyHeader (bool, optional): Whether to verify the header of the file. Defaults to True.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- taskDic (OrderedDict, optional): The dictionary to store the data. Defaults to an empty OrderedDict.
	- encoding (str, optional): The encoding of the file. Defaults to 'utf8'.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to True.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- defaults (list or str, optional): The default values to use for missing columns: a list, whose first cell stands in the key's column, or text, which TSVZed reads the same (split at the delimiter, '#_defaults_#' first or not). The caller's list is left as it is. Defaults to [].
	- correctColumnNum (int, optional): The expected number of columns in the file. If -1, it will be determined from the first valid line. Defaults to -1.
	- storeOffset (bool, optional): Instead of storing the data in taskDic, store the offset of each line. Defaults to False.
	- errors (str, optional): Reading replaces invalid UTF-8 with U+FFFD whatever this is; it applies only to the header written when createIfNotExist creates the file: 'strict' (the default) raises a ValueError for text the encoding cannot hold, 'replace' writes '?'.
	
	Returns:
	- OrderedDict: The dictionary containing the data from the Tabular file.

	Raises:
	- Exception: If the file is not found or there is a data format error.
	- OSError: If the file cannot be read, whatever ``strict`` is (ImportError: a codec this Python lacks). The rows read before that are in the taskDic given.

	"""
	errors = _checkErrors(errors)
	if _isSpecPath(fileName):
		return _specReadTabularFile(fileName, teeLogger=teeLogger, header=header, createIfNotExist=createIfNotExist,
									lastLineOnly=lastLineOnly, verifyHeader=verifyHeader, verbose=verbose,
									taskDic=taskDic, encoding=encoding, strict=strict, delimiter=delimiter,
									defaults=defaults, correctColumnNum=correctColumnNum, storeOffset=storeOffset,
									errors=errors)
	delimiter = get_delimiter(delimiter,file_name=fileName)
	return _legacyRead(fileName, teeLogger, header, createIfNotExist, lastLineOnly, verifyHeader, verbose, taskDic, encoding,
					   strict, delimiter, _readerDefaults(defaults, delimiter), correctColumnNum, storeOffset, errors)[0]


def _legacyRead(fileName, teeLogger, header, createIfNotExist, lastLineOnly, verifyHeader, verbose, taskDic, encoding, strict,
				delimiter, defaults, correctColumnNum, storeOffset, errors):
	"""readTabularFile for a legacy file: ``(what it returns, the column count the read took)``, -1 for none.

	``delimiter`` is resolved, and ``defaults`` a list (_readerDefaults) that the read works on, so it ends as the
	defaults in effect at the end of the file: a caller who needs those (TSVZedLite) passes its own."""
	if taskDic is None:
		taskDic = {}
	header = _formatHeader(header,verbose = verbose,teeLogger = teeLogger, delimiter = delimiter)
	if not _verifyFileExistence(fileName,createIfNotExist = createIfNotExist,teeLogger = teeLogger,header = header,encoding = encoding,strict = strict,delimiter=delimiter,errors = errors):
		return taskDic, -1
	if _isCompressedFile(fileName) and _fileHoldsNothing(fileName):
		# No byte, or only empty streams: an empty store, as an empty uncompressed file is (below), not a damaged
		# stream (BZ2File and LZMAFile fail on a file with no byte).
		return ((-1 if storeOffset else []) if lastLineOnly else taskDic), -1
	reporter = _Reporter(fileName, teeLogger)
	try:
		# Under the READ lock: another process's rewrite is waited out (a nested read of the file takes no second lock).
		with _readLock(fileName), openFileAsCompressed(fileName, mode ='rb',encoding=encoding,teeLogger=teeLogger) as file:
			start = _legacyReadHeader(file, fileName, header, verifyHeader, verbose, teeLogger, strict, delimiter,
									  correctColumnNum, encoding, reporter, lastLineOnly)
			if start is None:
				return taskDic, -1
			correctColumnNum, lineNo = start
			if lastLineOnly:
				return read_last_valid_line(fileName, taskDic, correctColumnNum, verbose=verbose, teeLogger=teeLogger, strict=strict, delimiter=delimiter, defaults=defaults,storeOffset=storeOffset, begin=file.tell()), correctColumnNum
			correctColumnNum = _legacyReadLoop(file, fileName, taskDic, correctColumnNum, lineNo, strict, delimiter, defaults,
											   storeOffset, encoding, reporter, waits=True)[0]
	finally:
		reporter.flush()
	return taskDic, correctColumnNum


def _legacyReadHeader(file, fileName, header, verifyHeader, verbose, teeLogger, strict, delimiter, correctColumnNum,
					  encoding, reporter, lastLineOnly=False, widening=False, said=None):
	"""Read and check the header line of the open legacy ``file`` when ``header`` is to be verified (readTabularFile).

	Returns ``(correctColumnNum, lineNo)``, the column count and the lines read, or None when a compressed stream
	is damaged inside the header line (noted on ``reporter``: nothing more is read, L5). ``widening``, a store's own
	read: a line 1 that extends ``header`` (the same leading cells, then others that are named) is a program's widening
	of it, not a mismatch: it is the header, and the column count is its own. ``said``, a store's own reads: a list of one
	item, the line 1 whose mismatch was last said; a read says it once for the line, as 3.39 does (a strict one raises
	before it is set).
	"""
	if not (any(header) and verifyHeader):
		return correctColumnNum, 0
	try:
		raw = file.readline()
	except Exception as e:
		if lastLineOnly or not _isCompressedFile(fileName):
			raise
		reporter.note('damaged', None, _streamDamage(e))
		return None
	try:
		line = raw.decode(encoding=encoding)
	except UnicodeDecodeError:
		line = raw.decode(encoding=encoding,errors='replace')
		reporter.note('decode', 'line 1', 'invalid {} replaced with U+FFFD'.format(encoding))
	wider = _legacyExtendsHeader(header, line, delimiter) if widening and raw else 0
	if wider:
		return (wider if correctColumnNum == -1 else correctColumnNum), 1
	# A line 1 that was in a damaged member (``headless``) is taken for this header: nothing in the file says otherwise.
	# A file that holds nothing (no byte, or only empty compressed streams) is an empty store with this header, as
	# an append to it takes it (it writes the header first): not a header mismatch.
	if said is not None and raw and said[0] == line:
		matches = _headerMatches(header, line, delimiter)  # (said already for this line)
	else:
		matches = not raw or getattr(file, 'headless', False) or _lineContainHeader(header,line,verbose = verbose,teeLogger = teeLogger,strict = strict,delimiter = delimiter)
		if said is not None and not matches:
			said[0] = line
	if matches and correctColumnNum == -1:
		correctColumnNum = len(header)
		if verbose:
			__teePrintOrNot(f"correctColumnNum: {correctColumnNum}",teeLogger=teeLogger)
	return correctColumnNum, 1


class _DefaultsByOffset(list):
	"""The defaults that a TSVZedLite's read works on. ``before``: for each #_defaults_# line its offset and those in effect up to it, as
	a row that is read again at its own offset is filled with those that held there (5.29)."""


def _lineWhole(f, text):
	"""``text``, the last that was read of the open file ``f``, with the rest of a last line that has no line break: another program may be
	writing it just now, and as it stands a key alone deletes that key's row, and part of a value replaces the whole one. It is read on
	until nothing has come for _HOLD_STILL (5.29); then it is a line that a program or an editor left so."""
	while text and not text.endswith(b'\n'):
		time.sleep(_HOLD_STILL)
		more = f.readline()
		if not more:
			break
		text += more
	return text


def _legacyReadLoop(file, fileName, taskDic, correctColumnNum, lineNo, strict, delimiter, defaults, storeOffset,
					encoding, reporter, waits=False):
	"""3.39's read loop over the rest of an open legacy file (``readTabularFile``).

	Returns ``(correctColumnNum, committed, lineNo)``: the column count after
	the last line, the offset just past the last line that ends in b'\\n'
	(decompressed bytes for a compressed file) and the number of lines read. ``waits``: a last line with no line break may be one that
	another program is appending just now (_lineWhole). A file that is not compressed is read to where it ends now (_asItIs).
	"""
	upto = os.fstat(file.fileno()).st_size if fileName and not _isCompressedFile(fileName) else 0  # (a pipe says 0)
	committed = file.tell()
	lines = iter(file)
	while True:
		try:
			line = next(lines)
		except StopIteration:
			break
		except Exception as e:
			# L5: a damaged compressed stream ends the read instead of raising.
			if not _isCompressedFile(fileName):
				raise
			reporter.note('damaged', None, _streamDamage(e))
			break
		if waits and not line.endswith(b'\n') and not _isCompressedFile(fileName):  # (the line's end first: the look at the name took a tenth of a read)
			line = _lineWhole(file, line)
		lineNo += 1
		try:
			text = line.decode(encoding=encoding)
		except UnicodeDecodeError:
			text = line.decode(encoding=encoding,errors='replace')
			reporter.note('decode', 'line {}'.format(lineNo), 'invalid {} replaced with U+FFFD'.format(encoding))
		position = file.tell()
		if storeOffset and text.startswith(DEFAULTS_INDICATOR_KEY) and isinstance(defaults, _DefaultsByOffset):
			defaults.before.append((position - len(line), list(defaults)))
		correctColumnNum, _ = _processLine(text,taskDic,correctColumnNum,strict = strict,delimiter=delimiter,defaults = defaults,storeOffset=storeOffset,offset=position-len(line),reporter=reporter)
		if line.endswith(b'\n'):
			committed = position
		elif not _isCompressedFile(fileName):  # (a compressed one's reader has the damage it met still to say)
			break  # (the file's last line: what another process appends to it meanwhile is its rest, no line of its own)
		if upto and position >= upto:
			break
	return correctColumnNum, committed, lineNo

def appendTSV(fileName,lineToAppend,teeLogger = None,header = '',createIfNotExist = False,verifyHeader = True,verbose = False,encoding = 'utf8', strict = True, delimiter = '\t', errors = 'strict'):
	"""
	Compatibility method, calls appendTabularFile.
	Append a line of data to a Tabular file.
	Parameters:
	- fileName (str): The path of the Tabular file.
	- lineToAppend (str or list): The line of data to append. If it is a string, it will be split by delimiter to form a list.
	- teeLogger (optional): A logger object for logging messages.
	- header (str or list, optional): The header line to verify against. If provided, the function will check if the existing header matches the provided header.
	- createIfNotExist (bool, optional): If True, the file will be created if it does not exist. If False and the file does not exist, an exception will be raised.
	- verifyHeader (bool, optional): If True, the function will verify if the existing header matches the provided header. If False, the header will not be verified.
	- verbose (bool, optional): If True, additional information will be printed during the execution.
	- encoding (str, optional): The encoding of the file.
	- strict (bool, optional): If True, the function will raise an exception if there is a data format error. If False, the function will ignore the error and continue.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.
	Raises:
	- Exception: If the file does not exist and createIfNotExist is False.
	- Exception: If the existing header does not match the provided header.
	- ValueError (TSVZEncodeError): If a value, key or header cannot be encoded and errors is 'strict'. Nothing is written.
	"""
	return appendTabularFile(fileName,lineToAppend,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,verifyHeader = verifyHeader,verbose = verbose,encoding = encoding, strict = strict, delimiter = delimiter, errors = errors)

def appendTabularFile(fileName,lineToAppend,teeLogger = None,header = '',createIfNotExist = False,verifyHeader = True,verbose = False,encoding = 'utf8', strict = True, delimiter = ..., errors = 'strict'):
	"""
	Append a line of data to a Tabular file. In a .tsv-family file a row shorter than the file's first is padded with empty cells.
	Parameters:
	- fileName (str): The path of the Tabular file.
	- lineToAppend (str or list): The line of data to append. If it is a string, it will be split by delimiter to form a list.
	- teeLogger (optional): A logger object for logging messages.
	- header (str or list, optional): The header line to verify against. If provided, the function will check if the existing header matches the provided header.
	- createIfNotExist (bool, optional): If True, the file will be created if it does not exist. If False and the file does not exist, an exception will be raised.
	- verifyHeader (bool, optional): If True, the function will verify if the existing header matches the provided header. If False, the header will not be verified.
	- verbose (bool, optional): If True, additional information will be printed during the execution.
	- encoding (str, optional): The encoding of the file.
	- strict (bool, optional): If True, the function will raise an exception if there is a data format error. If False, the function will ignore the error and continue.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.
	Raises:
	- Exception: If the file does not exist and createIfNotExist is False.
	- Exception: If the existing header does not match the provided header.
	- ValueError (TSVZEncodeError): If a value, key or header cannot be encoded and errors is 'strict'. Nothing is written.
	"""
	errors = _checkErrors(errors)
	return appendLinesTabularFile(fileName,[lineToAppend],teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,verifyHeader = verifyHeader,verbose = verbose,encoding = encoding, strict = strict, delimiter = delimiter, errors = errors)

def appendLinesTabularFile(fileName,linesToAppend,teeLogger = None,header = '',createIfNotExist = False,verifyHeader = True,verbose = False,encoding = 'utf8', strict = True, delimiter = ..., errors = 'strict'):
	"""
	Append lines of data to a Tabular file. In a .tsv-family file a row shorter than the file's first is padded with empty cells.
	Parameters:
	- fileName (str): The path of the Tabular file.
	- linesToAppend (list): The lines of data to append. If it is a list of string, then each string will be split by delimiter to form a list.
	- teeLogger (optional): A logger object for logging messages.
	- header (str or list, optional): The header line to verify against. If provided, the function will check if the existing header matches the provided header.
	- createIfNotExist (bool, optional): If True, the file will be created if it does not exist. If False and the file does not exist, an exception will be raised.
	- verifyHeader (bool, optional): If True, the function will verify if the existing header matches the provided header. If False, the header will not be verified.
	- verbose (bool, optional): If True, additional information will be printed during the execution.
	- encoding (str, optional): The encoding of the file.
	- strict (bool, optional): If True, the function will raise an exception if there is a data format error. If False, the function will ignore the error and continue.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.
	Raises:
	- Exception: If the file does not exist and createIfNotExist is False.
	- Exception: If the existing header does not match the provided header.
	- ValueError (TSVZEncodeError): If a value, key or header cannot be encoded and errors is 'strict'. Nothing is written.
	"""
	errors = _checkErrors(errors)
	if _isSpecPath(fileName):
		return _specAppendLinesTabularFile(fileName, linesToAppend, teeLogger=teeLogger, header=header,
										   createIfNotExist=createIfNotExist, verifyHeader=verifyHeader,
										   verbose=verbose, encoding=encoding, strict=strict, delimiter=delimiter,
										   errors=errors)
	delimiter = get_delimiter(delimiter,file_name=fileName)
	header = _formatHeader(header,verbose = verbose,teeLogger = teeLogger,delimiter=delimiter)
	rows = _legacyRows(linesToAppend, delimiter)
	formatted = None
	if createIfNotExist and _mayRaise(errors) and not os.path.isfile(fileName):
		# The file is about to be created with ``header``: format, and so look at, what is written to it before it
		# exists, so that a refused row leaves nothing behind.
		formatted = _legacyFormatPayload(fileName, linesToAppend, teeLogger, header, verifyHeader, verbose, encoding,
										 strict, delimiter, errors, rows, assume=header)
	if not _verifyFileExistence(fileName,createIfNotExist = createIfNotExist,teeLogger = teeLogger,header = header,encoding = encoding,strict = strict,delimiter = delimiter,errors = errors):
		if not createIfNotExist:
			__teePrintOrNot(f'File not found: {fileName}; nothing was appended','error',teeLogger=teeLogger)
		return
	headerLine = None
	if any(header):
		# An existing empty file gets the header first, as one created here does (_appendOpen, which looks under the
		# file lock and encodes it only then: a header that cannot be encoded refuses only an append that writes it,
		# before anything is written). Also when the file was missing above: another process may have made it, empty,
		# before _verifyFileExistence looked. Its rows are formatted as for a file that begins with it.
		headerLine = functools.partial(_encodeRow, _sanitize(header,delimiter=delimiter), delimiter, encoding, errors, what='header')
		if formatted is None and _fileHoldsNothing(fileName):
			formatted = _legacyFormatPayload(fileName, linesToAppend, teeLogger, header, verifyHeader, verbose, encoding,
											 strict, delimiter, errors, rows, assume=header)
	make = functools.partial(_legacyFormatPayload, fileName, linesToAppend, teeLogger, header, verifyHeader, verbose, encoding, strict, delimiter, errors, rows)
	try:
		payload, count = formatted or make()
	except _DamagedStream:  # (line 1 can be in a block that another program is writing just now)
		_awaitBlock(fileName)
		payload, count = make()

	def checked(f):  # (once more under the lock: another file can have been put in the place of the one looked at, as a block was waited for)
		codec = _fileCodec(fileName)
		line = next(_firstLines(f, codec), b'').decode(encoding or 'utf8', errors='replace')
		if line and not _headerMatches(header, line, delimiter) and not _headerMatches(_formatHeader(headerLine().decode(encoding or 'utf8', errors='replace'), delimiter=delimiter), line, delimiter):  # (as given, or as this writes it: <LF> for a line end in a cell, ? for what cannot be encoded)
			f.seek(0)
			if not codec or _firstLineIn(f, codec):  # (else line 1 was in a damaged member, and is taken for the header, as at the first look)
				_lineContainHeader(header, line, teeLogger=teeLogger, strict=True, delimiter=delimiter)
		return payload
	_legacyWritePayload(fileName, checked if strict and verifyHeader and any(header) else payload, count, teeLogger, verbose, headerLine,
						_RowsAsWide(header if verifyHeader else (), encoding, delimiter))


def _legacyWritePayload(fileName, payload, count, teeLogger, verbose, header, wide):
	"""Append the ``payload`` of ``count`` rows (or a function that gives it: _appendStamped) to the existing file (all of it, or nothing), after ``header`` (the
	header line or a function that makes it, None for none) when the file is empty, each as ``wide`` as the file's (_appendOpen)."""
	if not count:
		if verbose:
			__teePrintOrNot(f"No lines to append to {fileName}",teeLogger=teeLogger)
		return
	codec = _fileCodec(fileName)
	_requireCodec(codec)
	# L1: a last line without '\n' is a record to the 3.39 reader; terminate it
	# instead of gluing the new record onto it. Compressed or not, under the file's locks.
	_awaitBlock(fileName)
	reporter = _Reporter(fileName, teeLogger)
	try:
		_lockedAppend(fileName, payload, 'newline', reporter, header=header, codec=codec, wide=wide)
	finally:
		reporter.flush()
	if verbose:
		__teePrintOrNot(f"Appended {count} lines to {fileName}",teeLogger=teeLogger)


def _legacyRows(linesToAppend, delimiter):
	"""``linesToAppend`` as sanitised lists of cells, the key first for a dict, as 3.39 formats them."""
	formatedLines = []
	for line in linesToAppend:
		if isinstance(linesToAppend,dict):
			key = line if isinstance(line,str) else _cellText(line)  # (as a set takes it: 0 is a key too)
			line = linesToAppend[line]
		if isinstance(line,str):
			line = line.split(delimiter)
		elif line:
			# A new list, not the caller's changed in place.
			line = [item if isinstance(item,str) else _cellText(item) for item in line]
		if isinstance(linesToAppend,dict):
			if (not line or line[0] != key):
				line = [key]+line
		formatedLines.append(_sanitize(line,delimiter=delimiter))
	return formatedLines


def _legacyFormatPayload(fileName, linesToAppend, teeLogger, header, verifyHeader, verbose, encoding, strict, delimiter,
						 errors='strict', rows=None, assume=None, first=None):
	"""Format rows as 3.39's ``appendLinesTabularFile`` writes them; return ``(payload, count)``.

	``header`` is a formatted header list and ``delimiter`` a resolved
	delimiter. Rows are sanitised and padded to the column count: the
	header's when the file's first line matches it, else the longest row's;
	a wider row is written whole, less its empty cells past the count (_fitRow).
	The append pads them to what the file's first lines say (_RowsAsWide).
	The bytes are what is written, so a ``TSVZEncodeError`` names a cell that
	would be written. ``rows`` are the rows already made
	by ``_legacyRows``. ``assume`` is the header list that the file's first line
	is (or is to be) when the file is not to be read: the file is about to be
	created, or emptied with that header left. ``first``: the file's first line as text, when the caller has just read
	it (``assume`` stands in for it otherwise): not read again.
	"""
	formatedLines = _legacyRows(linesToAppend, delimiter) if rows is None else rows
	if not formatedLines:
		return b'', 0
	correctColumnNum = max([len(line) for line in formatedLines])
	if any(header) and verifyHeader:
		if assume is not None:
			line = delimiter.join(assume)
		elif first is not None:
			line = first
		else:
			line = _legacyFirstLine(fileName, encoding, teeLogger)
		# (no line 1 in a file that holds something: it was in a damaged member, and is taken for the header, as the reads take it)
		if assume is None and not line or _lineContainHeader(header,line,verbose = verbose,teeLogger = teeLogger,strict = strict,delimiter = delimiter):
			correctColumnNum = len(header)
			if verbose:
				__teePrintOrNot(f"correctColumnNum: {correctColumnNum}",teeLogger=teeLogger)
	# pad the lines to the correct number of columns; a wider one keeps its cells (writes never cut)
	fitted = [_fitRow(row, correctColumnNum) for row in formatedLines]
	payload = b'\n'.join([_encodeRow(line,delimiter,encoding,errors,header) for line in fitted]) + b'\n'
	return payload, len(fitted)

def _legacyFirstLine(fileName, encoding, teeLogger):
	"""The first line of the legacy file ``fileName`` (which exists) as text; '' for a file that holds nothing: no byte,
	or, compressed, only empty streams (a 0-byte .bz2 or .xz is no stream to read, as _fileHoldsNothing's readers know).
	Also for a compressed file whose line 1 was in a damaged member (_firstLineIn).
	Read under the READ lock (_readLock), as every read is: a header check runs before the append takes its lock, and
	met part way, another process's rewrite would read as a damaged first member, or as half its line 1."""
	with _readLock(fileName):
		if _isCompressedFile(fileName) and _fileHoldsNothing(fileName):
			return ''
		codec = _fileCodec(fileName)
		if codec and _codecSupported(codec):  # (else read as openFileAsCompressed falls back to reading it)
			with _openToRead(fileName) as f:
				return _firstLineIn(f, codec).decode(encoding=encoding,errors='replace')
		with openFileAsCompressed(fileName, mode ='rb',encoding=encoding,teeLogger=teeLogger) as file:
			return file.readline().decode(encoding=encoding,errors='replace')

def _legacyKeptHeader(fileName, header, verifyHeader, verbose, teeLogger, encoding, strict, delimiter, warn=True):
	"""The header ``clearTabularFile`` leaves in the file: the file's own first line when a header is given and
	``verifyHeader`` (the header given for a file that holds nothing), else ``header``; [] when it has no cell: the file
	is then left with no header line."""
	if any(header) and verifyHeader:
		try:
			line = _legacyFirstLine(fileName, encoding, teeLogger)
		except Exception:  # a first line the codec cannot decode (gzip: BadGzipFile, zlib.error; bz2, xz, zstd: their own errors): none to keep
			line = ''  # (a scrub or clear makes the file again; an append, which calls _legacyFirstLine itself, raises)
		if line:  # a file that holds nothing ('') is an empty store with any header, as the readers take it: the one given is kept
			if warn and not _lineContainHeader(header,line,verbose = verbose,teeLogger = teeLogger,strict = strict,delimiter = delimiter):
				__teePrintOrNot(f'Warning: Header mismatch in {fileName}. Keeping original header in file...','warning',teeLogger)
			header = _formatHeader(line,verbose = verbose,teeLogger = teeLogger,delimiter=delimiter)
	return header if any(header) else []  # no header: no header line (3.39 wrote an empty one, read back as a row)


def clearTSV(fileName,teeLogger = None,header = '',verifyHeader = False,verbose = False,encoding = 'utf8',strict = False,delimiter = '\t',errors = 'strict'):
	"""
	Compatibility method, calls clearTabularFile.
	Clear the contents of a Tabular file. Will create if not exist.
	Parameters:
	- fileName (str): The path of the Tabular file.
	- teeLogger (optional): A logger object for logging messages.
	- header (str or list, optional): The header line to verify against. If provided, the function will check if the existing header matches the provided header.
	- verifyHeader (bool, optional): If True, the function will verify if the existing header matches the provided header. If False, the header will not be verified.
	- verbose (bool, optional): If True, additional information will be printed during the execution.
	- encoding (str, optional): The encoding of the file.
	- strict (bool, optional): If True, the function will raise an exception if there is a data format error. If False, the function will ignore the error and continue.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.
	"""
	return clearTabularFile(fileName,teeLogger = teeLogger,header = header,verifyHeader = verifyHeader,verbose = verbose,encoding = encoding,strict = strict,delimiter = delimiter,errors = errors)

def clearTabularFile(fileName,teeLogger = None,header = '',verifyHeader = False,verbose = False,encoding = 'utf8',strict = False,delimiter = ...,errors = 'strict'):
	"""
	Clear the contents of a Tabular file. Will create if not exist. Rows that other programs append after a .tsvz store was read for it stay.
	Parameters:
	- fileName (str): The path of the Tabular file.
	- teeLogger (optional): A logger object for logging messages.
	- header (str or list, optional): The header line to verify against. If provided, the function will check if the existing header matches the provided header.
	- verifyHeader (bool, optional): If True, the function will verify if the existing header matches the provided header. If False, the header will not be verified.
	- verbose (bool, optional): If True, additional information will be printed during the execution.
	- encoding (str, optional): The encoding of the file.
	- strict (bool, optional): If True, the function will raise an exception if there is a data format error. If False, the function will ignore the error and continue.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.
	"""
	errors = _checkErrors(errors)
	if _isSpecPath(fileName):
		_specClearTabularFile(fileName, teeLogger=teeLogger, header=header, verifyHeader=verifyHeader,
							  verbose=verbose, encoding=encoding, strict=strict, delimiter=delimiter, errors=errors)
		return
	delimiter = get_delimiter(delimiter,file_name=fileName)
	header = _formatHeader(header,verbose = verbose,teeLogger = teeLogger,delimiter=delimiter)
	_verifyFileExistence(fileName,createIfNotExist = True,teeLogger = teeLogger,header = header,encoding = encoding,strict = True,delimiter=delimiter,errors = errors)
	kept = _legacyKeptHeader(fileName, header, verifyHeader, verbose, teeLogger, encoding, strict, delimiter)
	# With no header the file keeps the empty first line that stands for it, as 3.39 and 5.0 left it (a reader given a
	# header the file lacks takes that line for it, rather than a row).
	_legacyReplace(fileName, kept, True, encoding, delimiter, errors)
	if verbose:
		__teePrintOrNot(f"Cleared {fileName}",teeLogger=teeLogger)

def _isRowLine(text, delimiter):
	"""True when the line ``text`` is a data row to a reader told no header: not what ``_processLine`` skips (empty, a
	comment, a line with no key) and not a defaults line. A first line that is not one is where a reader given a header
	the file lacks loses nothing: it takes that line for the header."""
	line = _legacyLineBody(text)
	if not line or (line.startswith('#') and not line.startswith(DEFAULTS_INDICATOR_KEY)):
		return False
	cells = _unsanitize(_fromOlder(line, delimiter).split(delimiter),delimiter)
	return bool(cells and cells[0] and cells[0] != DEFAULTS_INDICATOR_KEY)

def _legacyBeginsBlankIn(f, encoding, delimiter):
	"""True when the open binary legacy file ``f`` (at its raw level) holds nothing, cannot be read, or begins with a
	line that is not a data row (_isRowLine): then a header-less whole write puts the empty line that stands for a
	header in front of its rows, as 3.39 and 5.0 always do. Read through that descriptor and left open: a lockf lock is dropped by closing any descriptor of the file, so a writer that holds one must not open the
	file again to look. ``f`` is left at offset 0."""
	codec = _fileCodec(f.name)
	try:
		f.flush()
		if _holdsNothing(f, codec, os.fstat(f.fileno()).st_size):
			return True
		f.seek(0)
		line = _firstLineIn(f, codec) if codec else f.readline()
		return not _isRowLine(line.decode(encoding or 'utf8', errors='replace'), delimiter)
	except Exception:
		return True
	finally:
		f.seek(0)

def _legacySays(given, width, delimiter, encoding):
	"""The lines that say the defaults ``given`` anew, a reader's own, to one that has met others in the file (_inPages): the empty one, which takes them off, and
	their own, each as wide as the file's rows (a reader can take its column count from it). b'' at one column, where such a line is a row."""
	lines = [] if width == 1 else [_fitRow([DEFAULTS_INDICATOR_KEY], width)]
	if lines and any(given[1:]):
		lines.append(_fitRow([DEFAULTS_INDICATOR_KEY] + list(given[1:]), width))
	return b''.join(_encodeRow(_sanitize(line,delimiter=delimiter),delimiter,encoding,'replace') + b'\n' for line in lines)

def _legacyReplace(fileName, kept, blank, encoding, delimiter, errors, payload=b'', headed=False, **how):
	"""Make the existing legacy file ``fileName`` hold ``kept``, the header list it keeps (_legacyKeptHeader), and then
	``payload`` (whole lines): the one write of ``clearTabularFile`` and ``scrubTabularFile``. ``delimiter`` is a
	resolved delimiter. Where ``kept`` is empty, ``blank`` says whether the file begins with an empty line in its
	place (never in front of a first line that is a row).

	The new bytes are made whole first, then written in place, under
	its locks (_specRewriteInPlace: spec §18.7 / §19.8, as ``TSVZed``'s whole rewrites do), so a reader that takes no
	lock never meets the file emptied. A compressed file is written as whole members of at most 1 MiB. Nothing is
	written when the header cannot be encoded. ``headed``: whether line 1 of ``payload`` is the header; ``how``: _specRewriteInPlace's. None
	is returned where the file was changed since otherwise than by appends; else the result is not None."""
	# Encoded before the file is written to, which would leave it cut short.
	headerBytes = _encodeRow(_sanitize(kept,delimiter=delimiter),delimiter,encoding,errors,what='header') + b'\n' if kept else b'\n' if blank else b''
	if not stat.S_ISREG(os.stat(fileName).st_mode):
		with open(fileName, 'wb') as f:  # /dev/null holds nothing to empty, and cannot be cut or given space
			f.write(headerBytes + payload)
		return True, None
	return _specRewriteInPlace(fileName, headerBytes + payload, headed=headed or bool(kept), delimiter=_inLine(delimiter, encoding or 'utf8', 'replace'), **how)

def getFileUpdateTimeNs(fileName):
	# return 0 if the file does not exist
	if not os.path.isfile(fileName):
		return 0
	try:
		return os.stat(fileName).st_mtime_ns
	except Exception:
		__teePrintOrNot(f"Failed to get file update time for {fileName}",'error')
		return get_time_ns()

def _updateTimeNs(st):
	"""getFileUpdateTimeNs() of the file ``st`` is the stat of: 0 for one that is not a regular file (/dev/null)."""
	return st.st_mtime_ns if stat.S_ISREG(st.st_mode) else 0

try:
	get_time_ns = time.time_ns
except AttributeError:  # Python 3.6
	def get_time_ns():
		return int(time.time()*1e9)

def scrubTSV(fileName,teeLogger = None,header = '',createIfNotExist = False, lastLineOnly = False,verifyHeader = True,verbose = False,taskDic = None,encoding = 'utf8',strict = False,delimiter = '\t',defaults = ...,errors = 'strict'):
	"""
	Compatibility method, calls scrubTabularFile.
	Scrub a Tabular (CSV / TSV / NSV) file by reading it and writing the contents back into the file.
	Return the data as a dictionary: the rows it read. Rows that other programs append meanwhile stay in the file, behind the others.

	Parameters:
	- fileName (str): The path to the Tabular file.
	- teeLogger (Logger, optional): The logger object to log messages. Defaults to None.
	- header (str or list, optional): The header of the Tabular file. If a string, it should be a tab-separated list of column names. If a list, it should contain the column names. Defaults to ''.
	- createIfNotExist (bool, optional): Whether to create the file if it doesn't exist. Defaults to False.
	- lastLineOnly (bool, optional): Whether to read only the last valid line of the file. Defaults to False.
	- verifyHeader (bool, optional): Whether to verify the header of the file. Defaults to True.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- taskDic (OrderedDict, optional): The dictionary to store the data. Defaults to an empty OrderedDict.
	- encoding (str, optional): The encoding of the file. Defaults to 'utf8'.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to False.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- defaults (list or str, optional): The default values to use for missing columns: a list, whose first cell stands in the key's column, or text, which TSVZed reads the same (split at the delimiter, '#_defaults_#' first or not). The caller's list is left as it is. Defaults to [].
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.

	Returns:
	- OrderedDict: The dictionary containing the data from the Tabular file.

	Raises:
	- Exception: If the file is not found or there is a data format error.

	"""
	return scrubTabularFile(fileName,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,lastLineOnly = lastLineOnly,verifyHeader = verifyHeader,verbose = verbose,taskDic = taskDic,encoding = encoding,strict = strict,delimiter = delimiter,defaults=defaults,errors = errors)

def scrubTabularFile(fileName,teeLogger = None,header = '',createIfNotExist = False, lastLineOnly = False,verifyHeader = True,
					 verbose = False,taskDic = None,encoding = 'utf8',strict = False,delimiter = ...,defaults = ...,correctColumnNum = -1,errors = 'strict'):
	"""
	Scrub a Tabular (CSV / TSV / NSV) file by reading it and writing the contents back into the file.
	If using compressed files. This will recompress the file in whole and possibily increase the compression ratio reducing the file size.
	Return the data as a dictionary: the rows it read. Rows that other programs append meanwhile stay in the file, behind the others. In a .tsv-family file a last line without its end is read as it stands, also where
	the scrub leaves it in the file for its program to go on with.

	For a .tsv-family file the scrub drops comments, empty lines, superseded lines and dead keys' lines, and keeps
	every other line as the file has it, in place (line 1 and every #_defaults_# line included), so every reader
	given the scrub's header, defaults and column count reads the file as before; a strict scrub writes what a loose
	one writes. It never refuses text it cannot encode, because it copies bytes. A header given with
	verifyHeader=False is written first when line 1 is not it.
	
	Parameters:
	- fileName (str): The path to the Tabular file.
	- teeLogger (Logger, optional): The logger object to log messages. Defaults to None.
	- header (str or list, optional): The header of the Tabular file. If a string, it should be a tab-separated list of column names. If a list, it should contain the column names. Defaults to ''.
	- createIfNotExist (bool, optional): Whether to create the file if it doesn't exist. Defaults to False.
	- lastLineOnly (bool, optional): Whether to read only the last valid line of the file. Defaults to False.
	- verifyHeader (bool, optional): Whether to verify the header of the file. Defaults to True.
	- verbose (bool, optional): Whether to print verbose output. Defaults to False.
	- taskDic (OrderedDict, optional): The dictionary to store the data. Defaults to an empty OrderedDict.
	- encoding (str, optional): The encoding of the file. Defaults to 'utf8'.
	- strict (bool, optional): Whether to raise an exception if there is a data format error. Defaults to False.
	- delimiter (str, optional): The delimiter used in the Tabular file. Defaults to '\t' for TSV, ',' for CSV, '\0' for NSV.
	- defaults (list or str, optional): The default values to use for missing columns: a list, whose first cell stands in the key's column, or text, which TSVZed reads the same (split at the delimiter, '#_defaults_#' first or not). The caller's list is left as it is. Defaults to [].
	- correctColumnNum (int, optional): The expected number of columns in the file. If -1, it will be determined from the first valid line. Defaults to -1.
	- errors (str, optional): What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8 file name (os.fsdecode). 'strict' (the default) raises a ValueError (TSVZEncodeError) naming it, before anything is written; 'replace' writes '?' instead.

	Returns:
	- OrderedDict: The dictionary containing the data from the Tabular file.

	Raises:
	- Exception: If the file is not found or there is a data format error.
	- OSError: If the file cannot be read, whatever ``strict`` is (ImportError: a codec this Python lacks).

	"""
	errors = _checkErrors(errors)
	if _isSpecPath(fileName):
		return _specScrubTabularFile(fileName, teeLogger=teeLogger, header=header, createIfNotExist=createIfNotExist,
									 lastLineOnly=lastLineOnly, verifyHeader=verifyHeader, verbose=verbose,
									 taskDic=taskDic, encoding=encoding, strict=strict, delimiter=delimiter,
									 defaults=defaults, correctColumnNum=correctColumnNum, errors=errors)
	if lastLineOnly:  # a read option, as for a .tsvz (a scrub of the last line alone would leave the file holding that)
		return readTabularFile(fileName,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,
							   lastLineOnly = True,verifyHeader = verifyHeader,verbose = verbose,taskDic = taskDic,
							   encoding = encoding,strict = strict,delimiter = delimiter,defaults=defaults,correctColumnNum = correctColumnNum,errors = errors)
	return _legacyScrub(fileName,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,verifyHeader = verifyHeader,
						verbose = verbose,taskDic = taskDic,encoding = encoding,strict = strict,delimiter = delimiter,
						defaults=defaults,correctColumnNum = correctColumnNum,errors = errors)[0]


def _legacyLineBody(text):
	"""``text`` (a legacy line, with or without its newline) as the reader sees it: _processLine strips NULs from the
	start of a line that ends in a newline, and from the end too only when it has none (a file's last line). The
	compaction and the drop work on lines without their newline, so one is put back for them (a .nsv line ends in
	cells that are empty, and the reader keeps those)."""
	return (text + '\n').strip('\x00').rstrip('\r\n')


def _legacyRawLine(line):
	"""A line of a legacy file as the compaction and the drop hold it: bytes without the newline. A file's last line
	may have none, and then the reader strips the NULs at its end (_legacyLineBody): they go here, as the line is
	written with a newline and would otherwise read with them."""
	return line[:-1] if line.endswith(b'\n') else line.rstrip(b'\x00')


def _legacyCells(line, delimiter):
	"""The cells of the legacy line body ``line`` (_legacyLineBody) as _processLine reads them (_unsanitize), quicker when
	it holds no escape: then each is the text between delimiters without the whitespace at its end."""
	cells = line.split(delimiter)
	return _unsanitize(cells, delimiter) if '<' in line else [cell.rstrip() for cell in cells]


def _legacyLineKind(text, width, strictActive, delimiter):
	"""What a read at column count ``width`` makes of the legacy line ``text``, as _processLine decides it, changing
	nothing: ``(kind, key, ncells, strictTakes)``. ``kind`` is 'skip' (comment, empty, no key), 'row', 'delete',
	'defaults' or 'reset' (a #_defaults_# line with no value); ``strictTakes`` whether a strict read applies it, with
	defaults that hold a value in effect where it stands (``strictActive``). A bare #_defaults_# line is a 'reset' at
	every width (at width 1 it is also the row '#_defaults_#' to the reader: the compaction keeps every such line)."""
	line = _legacyLineBody(text)
	if not line or (line.startswith('#') and not line.startswith(DEFAULTS_INDICATOR_KEY)):
		return 'skip', None, 0, False
	cells = _legacyCells(line, delimiter)
	if not cells or not cells[0]:
		return 'skip', None, 0, False
	if len(cells) == 1 or not any(cells[1:]):
		if cells[0] == DEFAULTS_INDICATOR_KEY:
			return 'reset', cells[0], len(cells), True
		return ('row' if width == 1 else 'delete'), cells[0], len(cells), True
	takes = len(cells) >= width or strictActive  # (strict drops only a narrower line)
	return ('defaults' if cells[0] == DEFAULTS_INDICATOR_KEY else 'row'), cells[0], len(cells), takes


def _legacySeveralKeys(raw, delimiter, encoding):
	"""The names among the keys of the legacy lines ``raw`` that stand for several keys: each holds U+FFFD, for bytes that are no text in this
	encoding, and its lines differ in the key's bytes. (Lines with the same bytes there are one key's.)"""
	found, several = {}, set()
	for line in raw:
		text = line.decode(encoding, errors='replace')
		key = _legacyLineKind(text, 1, False, delimiter)[1] if '\ufffd' in text else None
		if key and '\ufffd' in key:
			held = _firstCellIn(line.strip(b'\x00'), delimiter, encoding).rstrip()
			if found.setdefault(key, held) != held:
				several.add(key)
	return several


def _legacyCompactPlan(raw, width, consumed, defaults, delimiter, encoding, matched, still=(), lives=False):
	"""What one reader's compaction of the legacy lines ``raw`` (bytes, without their newline) keeps:
	``(kept, content, moved, lineLife, lifeEnd, width, alone)``, ``width`` the column count it reads at,
	``alone`` whether line 1 is a row or a deletion to it and no other keyed line has line 1's key. ``kept`` has a 1 for each line kept, each a line of ``raw`` byte for
	byte and in its place, but for those in ``content`` (index -> bytes): a key's last line moved up into its first line's
	place (``moved``: first -> last) and a dead key's protected line emptied (built from its own bytes). ``still``: the
	indexes where no line is moved in or emptied. With ``lives``, the key lives this reader reads: ``lineLife`` gives each
	row line its life's number, and each deletion line -2 minus the last row line of its key before it (-1: none; so
	every line that is not a row is below 0, and -1 for any other line), ``lifeEnd`` each life the deletion that ends it
	(-1: none).

	``width`` is the column count of the reader (-1: taken from the first keyed line), ``consumed`` whether it takes line
	1 for its header, ``matched`` whether line 1 holds that header, ``defaults`` the caller's.
	Kept: line 1; every #_defaults_# line; every line of a name that stands for several keys (_legacySeveralKeys, 5.29); for each live key since its last deletion, its first line (its place) and
	its last (its value), and the first and last a strict reader takes, unless nothing between the first and the last
	changes how a row reads, when the last line takes the first one's place; the first keyed line after line 1 when a
	reader takes its column count from it (line 1 holds no key, or a header the reader does not take): a dead key's line
	there is kept emptied (a deletion as wide as it was), or with the deletion that ends it."""
	enc = encoding or 'utf8'
	strictActive = len(defaults) > 1 and any(defaults[1:])
	# 3.39's active defaults, cell by cell (5.11): it cuts or fills a #_defaults_# line to its count, fills the line's empty
	# cells from the defaults before it, and takes the result; a line it then holds with no value beyond the key makes it
	# strict again. Strict while they hold no value, so a line not as wide as its count is dropped.
	oldDefaults = list(defaults)
	strictActiveOld = any(oldDefaults[1:])

	def keyed(i):  # (a keyed line to any reader)
		return _legacyLineKind(raw[i].decode(enc, errors='replace'), 1, False, delimiter)[0] != 'skip'
	line0Keyed = bool(raw) and keyed(0)
	after0 = next((i for i in range(1, len(raw)) if keyed(i)), None)
	protectable = (0,) if after0 is None else (0, after0)
	key0 = _legacyLineKind(raw[0].decode(enc, errors='replace'), 1, False, delimiter)[1] if raw else None
	alone = not consumed  # (line 1 a row or a deletion to this reader, and no other keyed line of its key)
	# Each live key's lines since its last deletion, one slot per key in flat arrays (small per key: memory peaks here
	# during a TSVZed rewrite): its first and last line, the first and last a strict reader takes (-1: none), the cell
	# counts of the first and last, and which strict readers take them (a mask: 1, 5.5's, which takes a wider line; 2,
	# 3.39 to 5.4's, which takes only a line exactly as wide; each keeps its own first and last line taken).
	live = {}  # key -> slot
	first, last, firstTaken, lastTaken = array.array('l'), array.array('l'), array.array('l'), array.array('l')
	firstTakenOld, lastTakenOld = array.array('l'), array.array('l')
	firstN, lastN = array.array('l'), array.array('l')
	firstTakes, lastTakes = bytearray(), bytearray()
	lastFull = bytearray()  # whether the last line is exactly W wide with a value in every cell: no defaults reach it
	rowTaken = (None, bytearray(len(raw)), bytearray(len(raw)))  # (per strict reader, 1 and 2: a 1 for each row line it takes)
	lineLife = array.array('l', [-1]) * len(raw) if lives else None
	lifeEnd = array.array('l') if lives else None  # (a slot is a life: a key starts a new one after each deletion)
	pinfo = {}  # protectable index holding a row -> (key, ncells)
	killer = {}  # protectable index whose key died -> the deletion that ended it
	lastDelete = {}  # key -> its last deletion
	boundaries = []  # #_defaults_# lines, in order
	unread, several = [], None  # lines of the names that stand for several keys; those names, looked for once a key holds U+FFFD
	firstKeyed = None
	for i, line in enumerate(raw):
		if i == 0 and consumed:
			continue
		text = line.decode(enc, errors='replace')
		kind, key, n, takes = _legacyLineKind(text, width, strictActive, delimiter)
		if kind == 'skip':
			continue
		if width == -1:  # the first keyed line sets the column count, as _processLine does
			width = len(defaults) if len(defaults) > 1 else n
			kind, key, n, takes = _legacyLineKind(text, width, strictActive, delimiter)
		if firstKeyed is None:
			firstKeyed = i
		if alone and (key == key0 if i else kind not in ('row', 'delete')):
			alone = False
		takesOld = kind in ('delete', 'reset') or n == width or strictActiveOld
		if not takesOld and kind == 'row' and width == 1:  # (a line with no value is a row at width 1, whatever its cells)
			takesOld = not any(_legacyCells(_legacyLineBody(text), delimiter)[1:])
		mask = (1 if takes else 0) | (2 if takesOld else 0)
		if kind in ('row', 'delete') and '\ufffd' in key:
			several = _legacySeveralKeys(raw, delimiter, enc) if several is None else several
			if key in several:
				unread.append(i)
				if kind == 'row':
					rowTaken[1][i], rowTaken[2][i] = mask & 1, mask >> 1
				continue
		if kind in ('defaults', 'reset'):
			if boundaries and raw[i] == raw[boundaries[-1]] and i not in protectable:
				continue  # (the same line again, nothing between them changing the defaults: it changes nothing)
			boundaries.append(i)
			strictActive = False if kind == 'reset' else (True if takes else strictActive)
			if kind == 'reset':
				if width != 1:  # (at one column a bare #_defaults_# is a row to 3.39, which keeps its defaults)
					oldDefaults = [DEFAULTS_INDICATOR_KEY]
			elif takesOld:
				cells = _legacyCells(_legacyLineBody(text), delimiter)[:width]
				cells += [''] * (width - len(cells))
				oldDefaults = [cell or (oldDefaults[j] if 0 < j < len(oldDefaults) else '') for j, cell in enumerate(cells)]
			strictActiveOld = any(oldDefaults[1:])
		elif kind == 'delete':
			slot = live.pop(key, None)
			if slot is not None:
				for j in protectable:
					if j in pinfo and pinfo[j][0] == key and j >= first[slot]:
						killer[j] = i
				if lives:
					lifeEnd[slot] = i
			if lives:  # (-2 - the last row of the key before it; no row since its last deletion: that one's, 5.14)
				lineLife[i] = -2 - last[slot] if slot is not None else lineLife[lastDelete[key]] if key in lastDelete else -1
			lastDelete[key] = i
		else:
			if i in protectable:
				pinfo[i] = (key, n)
			rowTaken[1][i], rowTaken[2][i] = mask & 1, mask >> 1
			full = bool(boundaries) and n == width and all(  # (only a defaults line before it can matter)
				c.strip() for c in _legacyCells(_legacyLineBody(text), delimiter)[1:])
			slot = live.get(key)
			if slot is None:
				slot = live[key] = len(first)
				first.append(i)
				last.append(i)
				firstTaken.append(i if takes else -1)
				lastTaken.append(i if takes else -1)
				firstTakenOld.append(i if takesOld else -1)
				lastTakenOld.append(i if takesOld else -1)
				firstN.append(n)
				lastN.append(n)
				firstTakes.append(mask)
				lastTakes.append(mask)
				lastFull.append(full)
				if lives:
					lifeEnd.append(-1)
			else:
				last[slot], lastN[slot], lastTakes[slot], lastFull[slot] = i, n, mask, full
				if takes:
					if firstTaken[slot] < 0:
						firstTaken[slot] = i
					lastTaken[slot] = i
				if takesOld:
					if firstTakenOld[slot] < 0:
						firstTakenOld[slot] = i
					lastTakenOld[slot] = i
			if lives:
				lineLife[i] = slot
	kept = bytearray(len(raw))  # (one byte a line: whether it is kept)
	for i in itertools.chain(boundaries, unread):
		kept[i] = 1
	if raw:
		kept[0] = 1
	content = {}
	moved = {}

	ahead = {}  # (per strict reader: (from, the first row line it takes at or after from, -1 for none))

	def takesBefore(bit, start, end):
		# (whether that reader takes a row line in [start, end). The slots come in file order, so the next one asks from
		# further on and the answer is reused: each stretch is searched once, not once per key it lies before)
		got = ahead.get(bit)
		if got is None or got[0] > start or 0 <= got[1] < start:
			got = ahead[bit] = (start, rowTaken[bit].find(1, start))
		return 0 <= got[1] < end

	def inOrder(slot, f):
		# (5.11) Each strict reader that takes the key's first line takes its last, and one that does not, if it takes a line
		# of the key, takes the last and no row of another key before its first: the moved line then reads to it as the
		# last line did, and the key keeps its place among the keys it reads. (A reader that takes the first line and not
		# the last would lose the key; one that takes neither, but a line between, would lose its value.)
		for bit, rFirst in ((1, firstTaken[slot]), (2, firstTakenOld[slot])):
			if rFirst < 0:
				continue
			if not lastTakes[slot] & bit:
				return False
			if not firstTakes[slot] & bit and takesBefore(bit, f + 1, rFirst):
				return False
		return True
	for slot in live.values():
		f, l = first[slot], last[slot]
		kept[f] = 1
		if f == l:
			continue
		# The key becomes one line (its value at its place) when the same defaults reach both places (no defaults line
		# between them), or none can reach its last line (exactly W wide, a value in every cell, for every reader), and
		# both strict readers take both lines, or (5.10) the two lines are as wide as each other and each strict reader
		# takes both or none of the key's: a reader at any count, given any defaults, then takes both or neither, and
		# reads the moved line as it read the last one, or not at all.
		# 5.11: or, the two lines as wide as each other, each strict reader takes the moved line where it took the key
		# before, as it read the last one, and finds no other key's row between (inOrder): a set and a delete of a key in a
		# one-column file under wider defaults (c\t1, c\t) are one line again, where 3.39's strict reader took only the last.
		if ((lastFull[slot] or bisect.bisect_right(boundaries, f) == bisect.bisect_left(boundaries, l))
				and f not in still
				and ((firstTakes[slot] == lastTakes[slot]
					and (firstTakes[slot] == 3 or (firstN[slot] == lastN[slot] and (firstTakes[slot] & 1 or firstTaken[slot] < 0)
						and (firstTakes[slot] & 2 or firstTakenOld[slot] < 0))))
					or (firstN[slot] == lastN[slot] and inOrder(slot, f)))
				and f != 0 and (f not in (firstKeyed, after0) or firstN[slot] == lastN[slot])):
			content[f] = raw[l]
			moved[f] = l
			continue
		kept[l] = 1
		if firstTaken[slot] >= 0:
			kept[firstTaken[slot]] = 1  # (a strict reader's place)
		if lastTaken[slot] >= 0:
			kept[lastTaken[slot]] = 1  # (and its value)
		if firstTakenOld[slot] >= 0:
			kept[firstTakenOld[slot]] = 1  # (the same for an older strict reader, which takes no wider line)
		if lastTakenOld[slot] >= 0:
			kept[lastTakenOld[slot]] = 1
	protected = [0] if raw else []
	if after0 is not None and (not line0Keyed or (consumed and not matched)):
		protected.append(after0)
	for j in protected:
		kept[j] = 1
		if j in killer:
			if j != 0 and pinfo[j][1] > 1 and delimiter != '\x00' and j not in still:
				# Emptied: a deletion as wide as the line was, so a reader takes the same column count from it and
				# the key stays dead; the deletion that ended it is then not needed. (Not in .nsv: its readers strip
				# trailing NULs, so an emptied line would read one cell wide.)
				content[j] = _firstCellIn(raw[j].strip(b'\x00'), delimiter, enc) + _inLine(delimiter, enc) * (pinfo[j][1] - 1)
			else:
				kept[killer[j]] = 1
	if consumed and line0Keyed and not matched:
		# line 1 is a row to a reader given no header: when its key ends deleted, that deletion stays for it
		key0 = _legacyLineKind(raw[0].decode(enc, errors='replace'), width, False, delimiter)[1]
		if key0 is not None and key0 not in live and key0 in lastDelete:
			kept[lastDelete[key0]] = 1
	return kept, content, moved, lineLife, lifeEnd, width, alone


def _legacyCompactReaders(raw, width, consumed, defaults, delimiter, encoding, matched, counts=()):
	"""The readers a compaction of the legacy lines ``raw`` keeps what they take for, as ``(width, consumed, matched,
	defaults)`` (_legacyCompactPlan): the caller's, and, when it takes line 1 for a header line 1 does not hold, the readers that
	count from line 1 as well: given no header (line 1 a row to them, at its count, or the defaults' as the caller's
	reader takes them; a line 1 of one cell at both, 5.12: at one, the one-column rule, so a reader at one column keeps its
	lone keys, and at the defaults', which a reader given them reads at, where it can read otherwise than the caller's) and
	given line 1 for their header (a store that follows a widening of its header among them).
	The caller's reader then counts from the first keyed line after line 1 (or a program that does not follow a
	widening, given the header line 1 widens), and its count is the one ``width`` gives. Each of these readers is given the
	caller's defaults. A reader given none is another reader: it reads at the file's own count, not the defaults', and a
	strict one takes only the lines as wide as its count (3.39's) or at least as wide (5.5's), where defaults with a value
	take every line. So each is listed again, given none and at the count it then reads at, where that count or the
	strictness differs. ``counts``: column counts readers are given explicitly (a scrub's ``correctColumnNum``), each
	another reader given the caller's header and defaults where it differs from ``width`` (5.11), and, given none, at that
	count whatever ``width`` is: a reader given none and a count reads at the count, not at the file's."""
	given = sorted({count for count in counts if count > 0})
	readers = [(width, consumed, matched, defaults)]
	# (the count each reader is given no defaults reads at: the file's. A header the file holds gives it, else the first
	# keyed line's, line 1 left out for a reader that takes it for its header)
	own = [(width if matched else _legacyFileWidth(itertools.islice(raw, 1, None) if consumed else raw, (), False, encoding, delimiter),
			consumed, matched)]
	lone = None  # (line 1 of one cell: its kind, 'row' for a lone key, 'reset' for a bare #_defaults_#)
	if consumed and not matched and raw:
		kind, _, cells, _ = _legacyLineKind(raw[0].decode(encoding or 'utf8', errors='replace'), 1, False, delimiter)
		if kind != 'skip':
			readers.append((cells if cells == 1 or len(defaults) < 2 else len(defaults), False, False, defaults))
			readers.append((cells, True, True, defaults))
			own += [(cells, False, False), (cells, True, True)]
			if cells == 1:
				lone = kind
	if width == 1 and len(defaults) > 1 and not matched:
		# A file the plan reads as one column (the one-column rule) is read at the defaults' count by a reader given them
		# (5.6 to 5.10 kept it for the one-column readers only, and a row such a reader takes was dropped).
		readers.append((len(defaults), consumed, matched, defaults))
	valued = len(defaults) > 1 and any(defaults[1:])
	if valued or any(o[0] != r[0] for o, r in zip(own, readers)):
		counts = {}  # line index (0, or 1 for every later line) -> the cell counts of its lines with a value
		for i, line in enumerate(raw):
			kind, _, cells, _ = _legacyLineKind(line.decode(encoding or 'utf8', errors='replace'), 2, False, delimiter)
			if kind in ('row', 'defaults'):
				counts.setdefault(i > 0, set()).add(cells)
		# (given no defaults the two differ only on a line with a value that is not exactly w cells wide: a file with none
		# needs no twin where the counts agree; where they differ the twin is a reader of its own)
		readers += [(w, c, m, ()) for (w, c, m), r in zip(own, readers)
					if (valued or w != r[0])
					and not (valued and w > 0 and counts.get(True, set()) <= {w} and (c or counts.get(False, set()) <= {w}))]
	if lone and len(defaults) > 1 and (width != len(defaults) or (
			lone == 'reset' and valued and not counts.get(True, set()) <= {len(defaults)})):
		# A reader given no header and the defaults reads a line 1 of one cell at the defaults' count, not at line 1's (5.12;
		# 5.11 listed it there only at a caller's count of one, and a line it takes could go). Not where it reads every line
		# as the caller's reader: at the caller's count, after a lone key (the deletion of a key not yet read), or after a
		# bare #_defaults_#, which leaves it as one given none, where the defaults hold no value or no line with a value
		# differs from that count (a strict and a lenient reader then take the same lines). A plan of its own there kept
		# lines no reader needs. (A line 1 of more cells: line 1's reader is listed at their count already.)
		readers.append((len(defaults), False, False, defaults))
	for count in given:
		if count != width and (count, consumed, matched, defaults) not in readers:
			# (not again where the one-column rule listed it at the defaults' count: a second plan of the same reader, 5.14)
			readers.append((count, consumed, matched, defaults))
		if (valued and (count, consumed, matched, ()) not in readers
				and not (counts.get(True, set()) <= {count} and (consumed or counts.get(False, set()) <= {count}))):
			# (a strict one given none: the count given, its own strictness; as above, not where no line with a value differs
			# from the count: it then takes the lines the reader given the defaults takes)
			readers.append((count, consumed, matched, ()))
	return readers


def _legacyCompactOnce(raw, width, consumed, defaults, delimiter, encoding, matched, counts=()):
	"""One pass of _legacyCompact over the legacy lines ``raw`` (bytes, without their newline): ``(lines, again)``, the
	lines kept, each a line of ``raw`` byte for byte and in its place, but for a key's last line moved up into its first
	line's place and a dead key's protected line emptied (built from its own bytes), for every reader of
	_legacyCompactReaders; ``again`` whether another pass may drop more: a line was emptied, or (5.14) a move was weighed
	against a later deletion of the key (agrees). Taken, the line it came from goes, and a key whose lines lay around
	that line can then move; refused for a row of the key between, this pass drops that row and the next takes the move.
	(A pass that says no can still leave a line droppable, rarely: its own drops can let the next pass's plan propose a
	move it did not, as where another key's row between a key's first line and a strict reader's first line of it goes:
	inOrder.)

	With one reader, what its plan keeps (_legacyCompactPlan). With more, every line any of their plans keeps, and a
	line moved or emptied only where every plan keeps that line with the same bytes, or (an emptied line, which is a
	deletion as wide) a reader at two columns or more keeps no line of that key's life there, or (a moved line) the
	other reader keeps no line there and reads the line it came from as a deletion of a key it already reads dead: the
	deletion that ends the life the line moved to is in (5.11), or one before it with no row of the key between, or the
	line moved to is itself one (5.14); else no plan moves or empties it, and each keeps those lines as they are. A line
	one plan keeps is then another's to read as well: where it is a row of a key that reader reads as deleted after it,
	the deletion stays. (No line stays for a reader that moved
	a key's last line into its first line's place: a move survives only when every plan moves the same bytes there, and
	a plan that collapses a life keeps no other line of it.) Every reader then reads its own plan's rows, in its order:
	a line kept for another reader falls inside a key's life whose first and last line the reader takes are kept, or in a
	life whose end it reads."""
	readers = _legacyCompactReaders(raw, width, consumed, defaults, delimiter, encoding, matched, counts)
	if len(readers) == 1:
		kept, content, moved = _legacyCompactPlan(raw, width, consumed, defaults, delimiter, encoding, matched)[:3]
		return [content.get(i, raw[i]) for i in range(len(raw)) if kept[i]], any(i not in moved for i in content)

	def plans(still=()):
		out = []
		prev = None
		for n, (w, c, m, d) in enumerate(readers):
			if c and m and n and prev is not None and prev[0] == (w, False, False, d) and prev[1][6]:
				continue  # (the readers given line 1 for a header read as those given none but for line 1's key: it has no other line)
			plan = _legacyCompactPlan(raw, w, c, d, delimiter, encoding, m, still, True)
			prev = ((w, c, m, d), plan)
			out.append(plan)
		return out
	every = plans()
	weighed = []  # (the places of moves weighed against a later deletion of the key: 5.14)

	def agrees(other, i, line, source):
		# (the same bytes there; or an emptied line (``source`` None), which reads as a deletion as wide, where the other
		# reader keeps no line of that key's life: it reads the key deleted after it all the same; or (5.11) a line moved
		# from ``source``, the deletion that ends that life to the other reader: it reads the key deleted there instead,
		# and a line of the life kept for another reader gets that deletion back after it. 5.14: or a later deletion of
		# the key to it, with no row of the key between, which it reads the key dead at all the same; the line at i itself
		# being one (a lone key in a one-column plan is a deletion at two columns or more), the key reads dead from there.
		# Not where the other reader keeps that later line: it stays, and the move would only make the line at i another)
		if other[0][i]:
			return other[1].get(i) == line
		life = other[3][i]
		if source is None:
			return life >= 0 and other[4][life] >= 0 and other[5] > 1
		end = other[4][life] if life >= 0 else i
		if end == source:
			return True
		if not (0 <= end < source and other[3][source] < 0 and not other[0][source]):
			return False
		weighed.append(i)  # (taken or refused, the next pass may drop more: ``again``)
		return -2 - other[3][source] < end
	still = {i for plan in every for i, line in plan[1].items()
			 if not all(agrees(other, i, line, plan[2].get(i)) for other in every)}
	if still:
		every = plans(still)
	union = 0
	for plan in every:
		union |= int.from_bytes(plan[0], 'little')
	kept = bytearray(union.to_bytes(len(raw), 'little'))
	content = {}
	movedFrom = {}
	for plan in every:
		content.update(plan[1])  # (where two plans have a line, the same bytes now)
		movedFrom.update(plan[2])
	changed = True
	while changed:
		changed = False
		for own, _, _, lineLife, lifeEnd, _, _ in every:
			# (the lines kept for the other readers alone: a byte 1 for each)
			extra = (int.from_bytes(kept, 'little') & ~int.from_bytes(own, 'little')).to_bytes(len(raw), 'little')
			i = extra.find(1)
			while i >= 0:
				life = lineLife[i]
				if life >= 0:
					end = lifeEnd[life]
					if end >= 0 and not kept[end] and not (i in movedFrom and lineLife[movedFrom[i]] < 0):
						kept[end] = 1  # (a row kept for another reader: this one reads the key deleted after it; not when the
						# line there is a deletion of it to this reader, moved up: that deletion, or a later one, 5.14)
						changed = True
				i = extra.find(1, i + 1)
	return ([content.get(i, raw[i]) for i in range(len(raw)) if kept[i]],
			bool(weighed) or any(i not in plan[2] for plan in every for i in plan[1]))


def _legacyCompact(raw, width, consumed, defaults, delimiter, encoding, matched, counts=()):
	"""The legacy file whose lines are ``raw`` (bytes, without their newline) compacted by dropping lines (comments,
	empty lines, superseded lines, dead keys' lines): what every reader given the caller's arguments takes from it,
	of any version and either strictness, stays, and under a header line 1 does not hold what every reader that counts
	from line 1 takes too, and every reader given a count of ``counts`` (_legacyCompactReaders), because every line kept
	is kept as it is, in its place
	(_legacyCompactOnce). Repeats while a pass empties a line, or (5.14) weighs a move against a later deletion of the
	key: either can make another line droppable (id\na\nb\tX\na\nb\t under defaults of two cells: the second a moves up,
	and only then can b's last line; b\nc\nc\t2\nc: c\t2 refuses c's move and is dropped, and only then is the move
	free). Without the second rule a second scrub took what the first left, in 96 of 10,048 scrubs of random files; with
	it in 2, the 2 where 5.13's does; in longer random files with defaults lines and a count, 18,509 of 360,000 without
	it and 13 with it, where 5.13's settles (and 5.13's own needs a second scrub in 235). At most 4 passes: stopping early
	is less compact, never wrong.

	Nothing is dropped where a line still holds what 5.28 or older wrote for the delimiter (_olderForms): ``encoding`` cannot hold the delimiter, or
	theirs is a row with the delimiter itself in a cell, which they left as it was. Read by that one, it can be a key alone, or the key of another.
	Nor (5.31) with a delimiter from U+0080 to U+00BF, whose older text is a character and it, where a line has it by itself before that text: in the
	key, of which a reader then takes the beginning."""
	older, stray = _olderForms(delimiter), '\xc2' + delimiter
	if older or '\x80' <= delimiter[0] <= '\xbf':
		for text in (line.decode(encoding or 'utf8', errors='replace') for line in raw):
			if any(form in text for form in older) or not older and 0 <= text.find(delimiter) <= text.find(stray):
				return raw
	defaults = list(defaults) if defaults and defaults is not ... else []
	for _ in range(4):
		out, again = _legacyCompactOnce(raw, width, consumed, defaults, delimiter, encoding, matched, counts)
		changed = out != raw
		raw = out
		if not (changed and again):
			break
	return raw


def _legacyHoldsHeader(line0, header, consumed, encoding, delimiter):
	"""Whether line 1 (bytes, or None) holds ``header`` to a reader that takes line 1 for it (``consumed``)."""
	return bool(consumed and line0 is not None
				and _headerMatches(header, line0.decode(encoding or 'utf8', errors='replace').rstrip('\r\n'), delimiter))


def _legacyDropLines(raw, dropAt, skipFirst, widthFromLines, delimiter, encoding, both=False, exact=False):
	"""The legacy lines ``raw`` (bytes, without their newline) without the lines of each key of ``dropAt`` before the
	index it gives (a row queued after a delete stays); line 1 is left alone when a reader takes it for its header
	(``skipFirst``). No line moves and no cell changes. A line's key is what a TSVZed reads it as, right-stripped once
	decoded, or with ``exact`` what every other reader does (``a<LF>`` is then another key than ``a``).

	A reader takes its column count from its first keyed line: the file's first (when the count comes from the lines,
	``widthFromLines``), and with ``both`` also the first after line 1, which a reader that takes line 1 for a header the
	caller holds for a row counts from (--x-header H, line 1 not H). When such a line goes and the line that would come
	in its place has another cell count, a stand-in takes its place: the key of a later row that stays, and as many
	empty cells as the line had, so no reader's count changes. With the same count nothing is needed, but on line 1 with
	``both`` a bare ``#`` keeps the place a header reader skips.

	The key is line 1's own, when the first row after the place is a row of it as wide as line 1 (5.10): every reader
	that read line 1's row reads the key deleted at the stand-in and takes that line back before any other key, a reader
	that counts from the place reads the key first there, as it read that line before, and a compaction keeps that line
	for line 1's readers (_legacyCompact). 5.12 tries it first: any other key comes first to a reader that counts from
	the place, and can so take another key's place in its order (5.10 and 5.11 tried it last). The first row is looked for
	past defaults lines whose first value is in their second cell, or in their third where line 1 has two cells (5.14,
	keepsAValue): a reader that took line 1 takes a line as wide after such a line, as it did. A line without a value resets
	a reader's defaults, and the search stops there (a strict reader given wider defaults with a value takes line 1 and not a
	line as wide after a reset, and would lose the key), and so does a line whose first value comes later (3.39 cuts a
	defaults line to its count, and given a count below that cell it loses the key). Else (5.14), after a line 1 of two cells
	or more, where the place has one cell (a reader that counts from it reads at one column), the first row of another key
	when it holds a value, past every defaults line, a reset too (a stand-in of line 1's key would be lost there, but
	another key's deletes a key not yet read, whatever the defaults): those readers read the key first there, as they read
	that row first before, and line 1's readers, at two columns or more, read the stand-in as the deletion of a key not yet
	read (3.39's strict reader given a count of one, which takes only one-cell lines, gains it, as it gains line 1's
	key). Else one whose later line holds no value: every reader applies that line (a row at one column, a deletion at
	more), so the key reads after it as it did, though a reader that counts from the place then reads that key first.
	Else, unless a line 1 of one cell that the caller reads as a row comes before the place (``both``: its readers
	would read the stand-in as a row, and 3.39's strict read, which drops a wider line at one column, would gain it; Q3),
	a key that no row with a value before the place names (5.11: in a store's own delete under a header line 1 is not, the
	store counts from the place, and a stand-in keeps its cells as they read; 3.39's strict reader given no header gains
	the key, Q4's kind): at two columns or more the stand-in deletes a key not yet read, at one it is a row the key's
	later line replaces. No such row: the line just goes."""
	enc = encoding or 'utf8'
	texts = [line.decode(enc, errors='replace') for line in raw]
	kinds = [_legacyLineKind(text, 1, False, delimiter) for text in texts]
	keys = [key if exact or key is None else key.rstrip() for _, key, _, _ in kinds]

	def goes(i):
		return not (i == 0 and skipFirst) and kinds[i][0] == 'row' and i < dropAt.get(keys[i], 0)

	def valued(i):  # (a row that holds a value: a row, not a deletion, at two columns)
		return _legacyLineKind(texts[i], 2, False, delimiter)[0] == 'row'

	def keepsAValue(i):
		# (a defaults line that holds a value, past which every reader that took line 1 takes a line as wide: 5.5 and later
		# read it whole, but 3.39 cuts it to its count and fills it from its defaults' cells below that count. Given a count
		# below the cell of the line's first value, and defaults whose values lie beyond the count (so that it read line 1),
		# 3.39 holds no value after the line, reads strictly and drops a line of another width than its count: line 1's key's
		# next row, unless line 1 is that wide. So the first value is in the line's second cell, or in its third where line 1 has
		# two; at a count of one a stand-in is a row, and loses nothing. d\tX\tW\nd\n#_defaults_#\t\tQ\nd\t1\t2\n
		# loses d for 3.39's strict reader given a count of two and the defaults [#_defaults_#, '', 'Q'].)
		first = next(n for n, cell in enumerate(_legacyCells(_legacyLineBody(texts[i]), delimiter)) if n and cell)
		return first == 1 or first == 2 == kinds[0][2]

	def keyed(start):
		return next((i for i in range(start, len(raw)) if kinds[i][0] != 'skip'), None)

	def after(i):  # (the next line a reader reads after i: a stand-in, or a keyed line that stays)
		return next((j for j in range(i + 1, len(raw)) if j in stand or (kinds[j][0] != 'skip' and not goes(j))), None)
	places = [keyed(1 if skipFirst else 0)] if widthFromLines else []
	if both and places == [0]:
		places.append(keyed(1))
	stand = {}
	for i in sorted((i for i in places if i is not None and goes(i)), reverse=True):  # (a later stand-in can come in an earlier's place)
		nxt = after(i)
		same = nxt is not None and kinds[nxt][2] == kinds[i][2]  # (a stand-in has as many cells as the line whose place it takes)
		if same and both and i == 0:
			stand[i] = b'#'  # (the count stays: only line 1's place, which a reader given the header skips, is kept)
			continue
		if nxt is None or same:
			continue
		later = [j for j in range(i + 1, len(raw)) if kinds[j][0] == 'row' and not goes(j)]
		# (named: the keys a row with a value before the place names, which is line 1's key alone, and none at line 1's place)
		named = {keys[j] for j in range(i) if valued(j)}
		# (the first row after the place, past defaults lines that hold a value where 3.39 keeps one, 5.14: a reader that took
		# line 1 takes a line as wide after them; a reset, or another defaults line, stops the search)
		row = nxt
		while row is not None and row not in stand and kinds[row][0] == 'defaults' and keepsAValue(row):
			row = after(row)
		key = keys[row] if row is not None and row not in stand and valued(row) else None
		# (another key's first row: past a reset too, as its stand-in deletes a key not yet read, whatever the defaults)
		other = row
		while other is not None and other not in stand and kinds[other][0] in ('defaults', 'reset'):
			other = after(other)
		otherKey = keys[other] if other is not None and other not in stand and valued(other) else None
		if key in named and kinds[row][2] == kinds[0][2]:
			pick = [row]  # (line 1's key: its first row after the place, as wide as line 1; 5.12: tried first)
		elif otherKey is not None and otherKey not in named and i > 0 and kinds[0][0] != 'skip' and kinds[0][2] > 1 and kinds[i][2] == 1:
			pick = [other]  # (5.14: another key's first row after the place, after a line 1 of two cells or more, at one cell)
		else:
			pick = [j for j in later if not valued(j)]
			if not pick and not (both and i > 0 and kinds[0][0] != 'skip' and kinds[0][2] == 1):
				pick = [j for j in later if keys[j] not in named]
		if pick:
			# (NULs at its end are the key's)
			stand[i] = _firstCellIn(raw[pick[0]].lstrip(b'\x00').rstrip(b'\r'), delimiter, enc) + _inLine(delimiter, enc) * (kinds[i][2] - 1)
	return [stand.get(i, line) for i, line in enumerate(raw) if i in stand or not goes(i)]


def _legacyFileWidth(lines, header, consumed, encoding, delimiter):
	"""The column count the legacy lines ``lines`` (bytes, without their newline) say themselves, reading no further than
	it must. Every writer asks this before it treats a line with no value as a row (at 1) or a deletion (at any other): a
	rewrite that widens or compacts, a scrub, a delete. Decided here once, and no reader's defaults count: they say how that
	reader reads, not what the file holds.

	The header's when line 1 holds it (``consumed``: a reader takes line 1 for its header). Else 1 when line 1 is one cell:
	its lone keys are rows to a reader given no header, or given that cell for one. Else the first keyed line's, line 1 left
	out when ``consumed``. -1 for no keyed line."""
	lines = iter(lines)
	line0 = next(lines, None)
	if line0 is None:
		return -1
	if _legacyHoldsHeader(line0, header, consumed, encoding, delimiter):
		return len(header)

	def cellsOf(line):
		if line.startswith(b'#') and not line.startswith(b'#_defaults_#'):  # (a comment, told without decoding it: a file can begin with many)
			return -1
		text = _fromOlder(line.decode(encoding or 'utf8', errors='replace'), delimiter)
		kind, _, cells, _ = _legacyLineKind(text, 1, False, delimiter)
		return -1 if kind == 'skip' else cells
	opening = cellsOf(line0)
	if opening == 1 or (opening != -1 and not consumed):
		return opening
	return next((cells for cells in map(cellsOf, lines) if cells != -1), -1)


def _legacyReaderWidth(raw, header, consumed, matched, encoding, delimiter):
	"""The column count the caller's reader takes from the legacy lines ``raw``, which _legacyCompact keeps what it reads
	at: the file's (_legacyFileWidth), but under a header line 1 does not hold (``matched``) the first keyed line after
	line 1's, which that reader counts from; the readers that count from line 1 are _legacyCompactReaders' others."""
	if consumed and not matched:
		return _legacyFileWidth(itertools.islice(raw, 1, None), (), False, encoding, delimiter)
	return _legacyFileWidth(raw, header, consumed, encoding, delimiter)


def _legacyLinesIn(f, fileName, delimiter, encoding, damage=None):
	"""All the lines of the open legacy file ``f`` (named ``fileName``), bytes without their newline (_linesFromOlder), read through that
	descriptor, which the caller holds locked (never by name: closing another descriptor would drop a lockf lock); [] when it
	holds nothing. Raises when the read meets damage; where ``damage`` is a list, what is damaged goes there (its ``headless``: line 1 was in it), and the lines are those that a read
	takes. ``f`` is left at offset 0."""
	codec = _fileCodec(fileName)
	try:
		f.flush()
		f.seek(0)
		if _holdsNothing(f, codec, os.fstat(f.fileno()).st_size):
			return []
		f.seek(0)
		if not codec:
			return _linesFromOlder(list(map(_legacyRawLine, f)), delimiter, encoding)
		with contextlib.closing(_openStreams(codec, f)) as stream:
			lines = []
			try:
				for line in stream:
					lines.append(_legacyRawLine(line))
			except _DamagedStream as e:
				if damage is None:
					raise
				e.headless = stream.headless
				damage.append(e)
			return _linesFromOlder(lines, delimiter, encoding)
	finally:
		f.seek(0)


def _legacyWidthNow(fileName, header, verifyHeader, encoding, delimiter):
	"""_legacyFileWidth of the legacy file as it is now, under the READ lock; -1 too where it could not be read that far. That says
	nothing of the width (on Windows a read fails while another program appends): _legacyDropKeys then looks through the locked file."""
	try:
		with _readLock(fileName), _openToRead(fileName) as f:
			if not os.fstat(f.fileno()).st_size:
				return -1  # (a link to /dev/zero too, whose first line never ends)
			return _legacyFileWidth(map(_legacyRawLine, _firstLines(f, _fileCodec(fileName))), header, bool(any(header) and verifyHeader),
									encoding, delimiter)
	except Exception:
		return -1


def _legacyDropKeys(fileName, keys, header, verifyHeader, encoding, delimiter, xHeader=False, take=None):
	"""Delete ``keys`` from the legacy file where no line can: a file of one column, where a lone key is a row (and of
	no column count yet, where it would make one). True when that is done: their lines are out of the file
	(_legacyDropLines, which keeps the one column), or there were none. False when the file is of two columns or more
	(_legacyFileWidth), or no line of it can be read (reported): nothing is written, and a deletion line is to say it. A damaged file of one column
	is written again from the lines that a read takes, once a copy of it is kept, as by a scrub: a lone key behind the damage would be a row, and
	each `pop` gave the same one.
	``header`` is formatted and ``delimiter`` resolved. Only those lines go: this compacts nothing, and copies the others
	as bytes.

	``xHeader``: the caller is a --x-header one: line 1, when it is not ``header`` (_isHeaderLine), is a row to it, and a
	reader given ``header`` skips it all the same and counts from the first keyed line after it. Both readers' count is
	kept (_legacyDropLines, ``both``). Decided here, on the line 1 read under the rewrite lock the write is made under,
	not on one read before it.

	Read through the file's REWRITE lock and written under it, as ``TSVZed`` writes, so another process's write
	(an append beside it) cannot fall between the read and the write: no retry, and none is lost. ``keys`` may be a function
	of the open file, called under that lock, to read through it what this reads: where it gives None, or no line holds a key it
	gives, nothing is done and None returned. So where ``take``, called once the lines are read, right before the write, gives
	nothing: whoever waits for it may have left by then. OSError when the read or the write fails."""
	consumed = bool(any(header) and verifyHeader)
	done, damage, headed = [], [], []  # (each is filled as the file is read; headed: line 1 is written as the header, which would be a row in the first copy)

	def build(f):
		codec = _fileCodec(fileName)
		if codec and callable(keys):
			f.wholeMembers(codec)  # (the keys are named from the list as far as it is read here)
		named = keys(f) if callable(keys) else keys
		if not named:
			done.append(None if named is None else True)
			return None
		try:
			# (the first lines say the width, and at two columns or more the delete is a line: the rest is not read)
			width, raw = _legacyFileWidth(map(_legacyRawLine, _firstLines(f, codec)), header, consumed, encoding, delimiter), []
			if width <= 1:
				if codec and not callable(keys):  # (here: a delete in a file of two columns or more reads its first lines alone)
					f.wholeMembers(codec)
				raw = _legacyLinesIn(f, fileName, delimiter, encoding, damage)
				if damage and not raw:
					raise damage[0]
				if damage and consumed and damage[0].headless:  # (the header was in the damaged member: as _legacyScrubRead has it)
					raw[0] = _encodeRow(_sanitize(header,delimiter=delimiter),delimiter,encoding,'replace')
					headed.append(True)
				width = _legacyFileWidth(raw, header, consumed, encoding, delimiter)
		except Exception as e:
			_streamDamage(e)  # (raises an I/O error or no memory, which say nothing of the width: a line would be a row at one column)
			_warn('TSVZ warning: {}: the file cannot be read ({}): the delete can only be a deletion line, which deletes '
				  'nothing if the file is of one column'.format(fileName, e))
			done.append(False)
			return None
		done.append(width <= 1)
		if raw and width <= 1:
			lineOneIsRow = bool(xHeader and any(header) and not _isHeaderLine(header, raw[0].decode(encoding or 'utf8', errors='replace'), delimiter))
			fromLines = lineOneIsRow or not _legacyHoldsHeader(raw[0], header, consumed, encoding, delimiter)
			kept = _legacyDropLines(raw, dict.fromkeys(named, len(raw)), consumed and not lineOneIsRow,
									fromLines, delimiter, encoding, lineOneIsRow, True)
			if kept != raw and (take is None or take()):
				return b''.join(line + b'\n' for line in kept)
		if done[0] and callable(keys):  # (named from a view that is not of this file: a coarse clock gives two rewrites one stamp)
			done[0] = None
		return None
	if _noFile(fileName):
		return False
	_specRewriteInPlace(fileName, None, build=build, keep=lambda fd: not damage or _specBackupPart(fileName, fd), headed=headed, jobList=True)
	return done[0]


def _legacyWidened(raw, header, encoding, delimiter, errors):
	"""The legacy lines ``raw`` (bytes, without their newline) with line 1 widened to ``header``, when line 1 is that
	header's beginning: the same cells, each without the whitespace around it, and fewer of them (empty cells at its end
	not counted). This exact rule, not the containment of _lineContainHeader: a line 1 that only resembles the header may
	be a row, and is left alone. None when it does not apply; False when it would lose rows: in a file of one column
	(_legacyFileWidth) a key whose last line holds no value is a row with no value, that line reads as a deletion at the
	header's width, and no line can hold it there. An earlier line of a key that a later one gives a value loses nothing,
	unless that later line is wider than the header (5.11): 3.39's strict reader, which took the line with no value as a
	row at one column, drops a wider line at the header's count, and would lose the key (Q-C: the widening is refused).

	The lines a reader takes that are narrower than ``header`` are padded with it, each as a loose read already pads it: a
	strict reader, which drops a narrower line, then takes them all, those it dropped at the old column count too. Nothing
	else changes."""
	enc = encoding or 'utf8'
	cells = _lineOneCells(raw[0].decode(enc, errors='replace'), delimiter) if raw else []
	if not cells or len(cells) >= len(header) or not _sameCells(cells, header[:len(cells)]):
		return None
	pad = _inLine(delimiter, enc)
	out = [_encodeRow(_sanitize(list(header),delimiter=delimiter),delimiter,encoding,errors,what='header')]
	valueless = set()  # (the keys whose last line so far holds no value)
	for line in raw[1:]:
		kind, key, count, _ = _legacyLineKind(line.decode(enc, errors='replace'), len(header), False, delimiter)
		if kind == 'delete':
			valueless.add(key)
		elif kind == 'row' and count <= len(header):
			valueless.discard(key)  # (a wider line clears nothing: 3.39's strict reader drops it at the header's count)
		out.append(line.rstrip(b'\r') + pad * (len(header) - count) if kind in ('row', 'defaults') and count < len(header) else line)
	return False if valueless and _legacyFileWidth(raw, header, True, encoding, delimiter) == 1 else out


class _RawTap(object):
	"""The open binary legacy file ``f`` as a read takes it (readline, iteration, tell), keeping each line it hands
	over in ``raw`` (bytes, the newline taken off): what a scrub compacts is what its read took, from the same bytes."""

	def __init__(self, f):
		self.f = f
		self.raw = []
		self._lines = None

	def _keep(self, line):
		if line:
			self.raw.append(_legacyRawLine(line))
		return line

	def readline(self, *args):
		return self._keep(self.f.readline(*args))

	def fileno(self):
		return self.f.fileno()

	def __iter__(self):
		return self

	def __next__(self):
		if self._lines is None:
			self._lines = iter(self.f)
		return self._keep(next(self._lines))

	@property
	def headless(self):
		return getattr(self.f, 'headless', False)

	def tell(self):
		return self.f.tell()


def _legacyScrubRead(fileName, teeLogger, header, verifyHeader, verbose, taskDic, encoding, strict, delimiter, defaults,
					 correctColumnNum):
	"""The one read of a scrub attempt: the legacy file read into ``taskDic`` exactly as readTabularFile reads it (the
	same warnings, damage notes and strict drops), through one open under the READ lock; returns ``(raw, W, known, damaged)``, every
	line that read took (bytes, without the newline, _linesFromOlder; nothing past damage it stopped at), the column count it ended
	with and the bytes it read, as _readAfter takes them (None for a compressed file that does not end with a whole member and
	line), and whether damaged bytes were left out. ``header`` is formatted and ``delimiter`` resolved."""
	reporter = _Reporter(fileName, teeLogger)
	raw, width, known, damaged, openLine = [], correctColumnNum, None, False, False
	codec = _fileCodec(fileName)
	try:
		with _readLock(fileName), _openToRead(fileName) as src:
			hashed = _HashingReader(src) if codec and _codecSupported(codec) else None
			with _openStreams(codec, hashed) if hashed else openFileAsCompressed(fileName, mode='rb', encoding=encoding, teeLogger=teeLogger) if codec else src as file:
				tap = _RawTap(file)
				raw = tap.raw
				start = _legacyReadHeader(tap, fileName, header, verifyHeader, verbose, teeLogger, strict, delimiter,
										  correctColumnNum, encoding, reporter)
				if tap.headless and any(header) and verifyHeader:  # (the damaged member held it: the scrub puts it back)
					raw[0] = _encodeRow(_sanitize(header,delimiter=delimiter),delimiter,encoding,'replace')
				if start is not None:
					width, end, _ = _legacyReadLoop(tap, fileName, taskDic, start[0], start[1], strict, delimiter, defaults, False,
													encoding, reporter)
					if not hashed:
						known = _linesKnown(raw)
						if end < tap.tell():  # (its last line has no end: a program that takes no lock may be writing it just now. What it adds makes the scrub read again)
							time.sleep(_HOLD_STILL)
							# (where a program that writes in blocks can be within it, it stays where it is, behind what is written. Not in a list of one column, whose last line is a job)
							openLine = len(raw) > 1 and _legacyFileWidth(raw, header, bool(any(header) and verifyHeader), encoding, delimiter) != 1
					elif end == tap.tell() and len(file.raw.damage) == file.raw.noted:  # (as _ServeStore._loadLegacy)
						known = (None, None), hashed.size, hashed.digest
		if openLine and not _leftBehind(fileName):
			raw.pop()
			known = _linesKnown(raw)
		damaged = reporter.has('damaged')
	finally:
		reporter.flush()
	return _linesFromOlder(raw, delimiter, encoding), width, known, damaged


def _linesKnown(raw):
	"""The bytes of the legacy lines ``raw``, each with its newline, as _readAfter takes them. A last line that had none is ended by the
	compaction: a file that goes on in it (and not with that newline, as an append does) is then not one that begins so."""
	size, digest = 0, _sha256()
	for i in range(0, len(raw), 4096):
		piece = b'\n'.join(raw[i:i + 4096]) + b'\n'
		size += len(piece)
		digest.update(piece)
	return (None, None), size, digest


def _legacyScrub(fileName,teeLogger = None,header = '',createIfNotExist = False,verifyHeader = True,verbose = False,
				 taskDic = None,encoding = 'utf8',strict = False,delimiter = ...,defaults = ...,correctColumnNum = -1,errors = 'strict'):
	"""Compact a legacy file in place; return ``(taskDic, done)``: the rows read, and whether the file was written (or
	had nothing to write). Lines that other programs append after the read are kept behind what is written
	(_specRewriteInPlace), and are not in ``taskDic``. ``done`` is False when nothing was written because the file kept changing
	in another way (the shape of ``_specScrub``): the read is made again, up to ``_SPEC_REWRITE_ATTEMPTS`` times.

	One read per attempt (_legacyScrubRead) gives the rows and the lines; the lines are compacted by dropping lines
	(_legacyCompact): comments, empty lines, superseded lines and dead keys' lines go, every other line stays as the file
	has it, in its place, so every reader given this scrub's header, defaults and column count, of any version and either
	strictness, reads the file as before. Strict and loose scrubs write the same. Lines are copied as bytes: text the
	encoding cannot hold never refuses a scrub. The one line a scrub may add: a header passed with
	``verifyHeader=False`` goes first when line 1 is not it. A file that holds nothing (no byte, or only empty streams)
	is left as it is; a compressed one is compressed anew, and written only where its bytes are then others."""
	given = list(taskDic.items()) if taskDic else []
	if taskDic is None:
		taskDic = {}
	dlm = get_delimiter(delimiter,file_name=fileName)
	givenDefaults = _readerDefaults(defaults, dlm)
	formatted = _formatHeader(header,delimiter=dlm)
	consumed = bool(any(formatted) and verifyHeader)
	enc = encoding or 'utf8'
	for tries in range(_SPEC_REWRITE_ATTEMPTS):
		if tries:
			# Read again as the caller passed it.
			taskDic.clear()
			taskDic.update(given)
		if not _verifyFileExistence(fileName,createIfNotExist = createIfNotExist,teeLogger = teeLogger,header = formatted,encoding = encoding,strict = strict,delimiter=dlm,errors = errors):
			return taskDic, True
		if _fileHoldsNothing(fileName):
			return taskDic, True  # no byte (or only empty streams) to compact: as it is
		# The stamp is taken before the read, and compared under the file lock.
		stamp = _specFileStamp(fileName)
		if stamp is None:
			continue  # (gone as it was looked at: with no stamp the rewrite would look for no change)
		raw, width, known, damaged = _legacyScrubRead(fileName, teeLogger, formatted, verifyHeader, verbose, taskDic, encoding, strict,
											 dlm, list(givenDefaults), correctColumnNum)
		line0 = raw[0].decode(enc, errors='replace').rstrip('\r\n') if raw else None
		matched = consumed and line0 is not None and _headerMatches(formatted, line0, dlm)
		if consumed and line0 is not None and not matched and not tries:
			__teePrintOrNot(f'Warning: Header mismatch in {fileName}. Keeping original header in file...','warning',teeLogger)
		if _legacyReaderWidth(raw, formatted, consumed, matched, encoding, dlm) == 1:
			width = 1  # (a file of one column is compacted as one, as a TSVZed rewrite does: its lone keys are rows)
		# (a correctColumnNum given is planned too where the header's width replaced it: readers given it read at it)
		lines = _legacyCompact(raw, width, consumed, givenDefaults, dlm, encoding, matched, (correctColumnNum,))
		del raw
		if any(formatted) and (not verifyHeader or not lines) and (line0 is None or not _isHeaderLine(formatted, line0, dlm)):
			# A header given and not checked goes first when line 1 is not it (line 1 stays, as line 2); a read that met
			# damage before line 1 took nothing, and the file is made again with the header given.
			lines.insert(0, _encodeRow(_sanitize(formatted,delimiter=dlm),dlm,encoding,errors,what='header'))
		payload = b''.join(line + b'\n' for line in lines)
		if _specFileStamp(fileName) is None or _legacyReplace(fileName, [], False, encoding, dlm, errors, payload, any(formatted), expect=stamp,
				known=known, says=_legacySays(givenDefaults, width, dlm, encoding),
				keep=(lambda fd: _specBackupPart(fileName, fd, teeLogger)) if damaged else None) is None:
			continue  # another program removed or rewrote the file after the read
		if verbose:
			__teePrintOrNot(f"Cleared {fileName}",teeLogger=teeLogger)
			__teePrintOrNot(f"Appended {len(lines)} lines to {fileName}" if lines else f"No lines to append to {fileName}",teeLogger=teeLogger)
		return taskDic, True
	__teePrintOrNot(f'Warning: scrub of {fileName} skipped: the file kept changing while it was being scrubbed; nothing was written','warning',teeLogger)
	return taskDic, False

# ===========================================================================
# TSVZ spec v1 dialect (.tsvz / .csvz / .nsvz / .psvz) -- see tsvz-spec-v1.md
# ===========================================================================
MAX_SPEC_VERSION = 1
_MARKER_RE = re.compile(r'^#_[A-Za-z0-9_-]+_#$')
#: What a lookup gets for a key that is not live (spec §20.2.7: then the stripped key is tried).
_NO_ROW = object()
_CHECKSUM_RE = re.compile(r'^#_checksum_([A-Za-z0-9_-]+)_#$', re.IGNORECASE)
_ASCII_DIGITS_RE = re.compile(r'^[0-9]+\Z')  # \Z: '$' would also match before a final newline
_SPEC_DECODE_RE = re.compile(r'<(?:sep|LF|CR|NUL|lt|#)>')
_SPEC_TOKENS = {'<LF>': '\n', '<CR>': '\r', '<NUL>': '\0', '<lt>': '<', '<#>': '#'}
_RowState = namedtuple('_RowState', 'defaults strip fillEmpty')
_BOOL_VALUES = {'true': True, 'yes': True, 'on': True, '1': True,
				'false': False, 'no': False, 'off': False, '0': False}
#: Stateful boolean markers: key -> (state attribute, built-in default).
_BOOL_MARKERS = {'#_strip_trailing_whites_#': ('strip', True),
				 '#_fill_empty_with_default_#': ('fillEmpty', False),
				 '#_return_defaults_when_missing_#': ('returnDefaults', True)}
#: Enumerated markers: key -> (state attribute, choices; first is the default).
_ENUM_MARKERS = {'#_rotate_#': ('rotate', ('keep', 'rename', 'delete')),
				 '#_write_ack_#': ('writeAck', ('memory', 'disk')),
				 '#_on_corruption_#': ('onCorruption', ('recover', 'skip', 'stop'))}
#: Advisory marker: the most uncompressed data a writer puts in one compressed member (spec §16.7).
MEMBER_SIZE_KEY = '#_member_size_#'
_DEFAULT_MEMBER_SIZE = 1 << 20
_SPEC_MARKER_KEYS = (frozenset(['#_version_#', DEFAULTS_INDICATOR_KEY, MEMBER_SIZE_KEY]) | frozenset(_BOOL_MARKERS)
					 | frozenset(_ENUM_MARKERS))


def _specDecodeField(field, delimiter):
	"""Decode spec §13 tokens; any other ``<...>`` passes through literally."""
	if '<' not in field:
		return field
	return _SPEC_DECODE_RE.sub(lambda m: delimiter if m.group(0) == '<sep>' else _SPEC_TOKENS[m.group(0)], field)


def _specEncodeField(value, delimiter, isKey=False):
	"""Encode one field per spec §13.3 (``isKey`` also escapes a leading '#')."""
	if '<' in value:
		value = value.replace('<', '<lt>')
	if delimiter in value:
		value = value.replace(delimiter, '<sep>')
	if '\n' in value:
		value = value.replace('\n', '<LF>')
	if '\r' in value:
		value = value.replace('\r', '<CR>')
	if '\0' in value:  # (in .nsvz every zero byte is the delimiter, already <sep>)
		value = value.replace('\0', '<NUL>')
	if isKey and value.startswith('#'):
		value = '<#>' + value[1:]
	return value


def _specFormatRecord(cells, delimiter, marker=False):
	"""Format one record without its '\\n'. ``marker`` writes ``cells[0]`` raw as a marker key.

	Raises ValueError for ``#_snapshot_#``: only a snapshot writes it, as a part's first line
	(spec §19.10.2), and TSVZ writes none; as a record it could make readers skip the parts
	before it."""
	if marker and cells[0].lower() == SNAPSHOT_KEY:
		raise ValueError('{} is not written by a writer appending records: it marks a part that holds the '
						 "store's whole state, written by a snapshot (spec §19.10.2)".format(cells[0]))
	first = cells[0] if marker else _specEncodeField(cells[0], delimiter, isKey=True)
	if len(cells) == 1:
		return first
	return delimiter.join([first] + [_specEncodeField(cell, delimiter) for cell in cells[1:]])


def _specTombstones(keys, delimiter, strip):
	"""``(cells, marker)`` records that delete ``keys`` (spec §9.2) from a store whose stripping is ``strip``.

	While stripping is on a reader strips a tombstone's key too (spec §9.1): the
	tombstone of a key whose encoded form ends in a space or tab, stored while
	stripping was off, would delete the stripped key instead. A batch holding
	one is written with stripping off, and stripping is turned back on after it
	(spec §9.6).
	"""
	rows = [([key], False) for key in keys]
	if strip and any(_specStrippable(key, delimiter) for key in keys):
		rows.insert(0, (['#_strip_trailing_whites_#', 'false'], True))
		rows.append((['#_strip_trailing_whites_#', 'true'], True))
	return rows


def _specFormatRecords(rows, delimiter):
	"""``rows`` (``[(cells, marker), ...]``) as record lines, each with its '\\n'."""
	return ''.join(_specFormatRecord(cells, delimiter, marker=marker) + '\n' for cells, marker in rows)


def _specTombstoneLines(key, delimiter, strip):
	"""The tombstone of ``key`` (spec §9.6) as lines joined by '\\n', without a last '\\n'."""
	return '\n'.join(_specFormatRecord(cells, delimiter, marker=marker)
					 for cells, marker in _specTombstones([key], delimiter, strip))


def _specStrippable(key, delimiter):
	"""True when a reader that strips (spec §7.7) would change ``key``: its encoded form ends in a space or tab."""
	return key.endswith((' ', '\t')) and _specEncodeField(key, delimiter, isKey=True).endswith((' ', '\t'))


def _specNameKey(key, delimiter, strip, live):
	"""The key that a requested ``key`` names (spec §20.2.7) in a store whose stripping is ``strip``.

	While stripping is on, a key a reader would strip names the live key equal
	to it (``live`` holds the live keys), else the key a reader resolves it to.
	"""
	if not strip or key in live or not _specStrippable(key, delimiter):
		return key
	return _keyAsRead(key, delimiter, strip)


def _keyAsRead(key, delimiter, strip=None):
	"""The key a reader makes of ``key`` once it is written: the cell as it is encoded, without the whitespace a reader
	takes off its end, decoded. In a legacy file (``strip`` None) a line break or a delimiter at the end is written
	``<LF>`` or ``<sep>`` and stays, and a blank goes. ``strip``: the stripping of a .tsvz store."""
	if strip is None:
		return _legacyCells(_legacyLineBody(_sanitize(key, delimiter)), delimiter)[0]
	return _specDecodeField(_specEncodeField(key, delimiter, isKey=True).rstrip(' \t'), delimiter) if strip else key


def _plainKey(key):
	"""Whether ``key`` names itself alone (_keyNames): it ends in no whitespace."""
	return key == key.rstrip()


def _keyNames(key, delimiter, strip=None):
	"""The keys that a requested ``key`` may name; the first that is live is the one it names (_namedKey): what a reader makes
	of it once it is written (_keyAsRead), then ``key`` right-stripped, which is the key a class sets for it. One key when the
	two are the same. The one rule for every lookup and delete, by the classes in any store (a loose TSVZed right-strips instead:
	TSVZed._keyToSet) and by the command line in a legacy file, whose ``delete`` takes the first alone; in a .tsvz store the
	command line's is the spec's (_specNameKey).
	A TSVZClient's lookups in a legacy file take the second alone (TSVZClient._named)."""
	if _plainKey(key):
		return (key,)
	name, stripped = _keyAsRead(key, delimiter, strip), key.rstrip()
	return (name,) if name == stripped else (name, stripped)


def _namedKey(names, live):
	"""The one of ``names`` (_keyNames) that is a key of ``live``, else the last."""
	for name in names:
		if name in live:
			return name
	return names[-1]


def _specNamesKeys(rows, delimiter):
	"""True when naming the keys of ``delete`` rows (``[(cells, marker), ...]``) needs the store (spec §20.2.7)."""
	return any(not marker and _specStrippable(cells[0], delimiter) for cells, marker in rows)


def _specDeleteRows(rows, delimiter, strip, live):
	"""The batch ``delete`` appends for ``rows`` (``[(cells, marker), ...]``, spec §20.2, §20.3).

	Every key names a key of the store as it was before the batch, whose
	stripping was ``strip`` and whose live keys are ``live`` (§20.2.7). The
	tombstone of a key a reader would strip is written with stripping off
	(§9.6). A reset of ``#_strip_trailing_whites_#`` in the batch turns
	stripping back on (§10.3, §12.1).
	"""
	batch = []
	named = strip
	guarded = False
	for cells, marker in rows:
		if marker:
			if cells[0].lower() == '#_strip_trailing_whites_#':
				strip, guarded = True, False
			batch.append((cells, marker))
			continue
		key = _specNameKey(cells[0], delimiter, named, live)
		if strip and not guarded and _specStrippable(key, delimiter):
			batch.append((['#_strip_trailing_whites_#', 'false'], True))
			guarded = True
		batch.append(([key], False))
	if guarded:
		batch.append((['#_strip_trailing_whites_#', 'true'], True))
	return batch


class _SpecState(object):
	"""Reader state of spec §12, carried across records and parts."""

	def __init__(self, defaults=None):
		self.newestVersion = 1  # the highest version a #_version_# line declared (spec §19.4, §19.8)
		self.defaults = list(defaults) if defaults and len(defaults) > 1 else [DEFAULTS_INDICATOR_KEY]
		self.strip = True
		self.fillEmpty = False
		self.returnDefaults = True
		self.rotate = 'keep'
		self.writeAck = 'memory'
		self.memberSize = _DEFAULT_MEMBER_SIZE
		self.onCorruption = 'recover'  # what a reader does with damaged data (spec §4.10)
		self.sawDefaults = False
		self.defaultsReset = False  # the last line of the defaults read holds no value
		self.digests = {}
		self.mismatches = []
		self.rowState = None
		self.refresh()

	def refresh(self):
		"""Rebuild ``rowState``, the part of the state a data row binds to (spec §12.4.4)."""
		self.rowState = _RowState(tuple(self.defaults), self.strip, self.fillEmpty)

	@classmethod
	def fromRowState(cls, rowState):
		state = cls(list(rowState.defaults))
		state.strip = rowState.strip
		state.fillEmpty = rowState.fillEmpty
		state.rowState = rowState
		return state


def _asciiLower(text):
	"""``text`` lowercased over ASCII only (spec §12.4.1): other letters keep their case."""
	return ''.join(c.lower() if c < '\x80' else c for c in text)


def _asciiInt(value):
	"""The number the ASCII digits ``value`` spell, else 0. A value of more than 64 significant digits, which int()
	refuses from Python 3.11 when it is very long, counts as 10 ** 64: more than any version or member size."""
	if not _ASCII_DIGITS_RE.match(value):
		return 0
	digits = value.lstrip('0') or '0'
	return int(digits) if len(digits) <= 64 else 10 ** 64


def _specApplyMarker(state, keyLower, values, reporter, where):
	"""Apply an official marker (spec §12.4). Returns False when its value was rejected."""
	value = values[0] if values else ''  # marker lines are not stripped (spec §10.4)
	if keyLower == DEFAULTS_INDICATOR_KEY:
		state.defaults = [DEFAULTS_INDICATOR_KEY] + list(values)
		state.sawDefaults = True
		state.defaultsReset = not any(values)
	elif keyLower == '#_version_#':
		if value:  # an empty value resets to version 1, which changes nothing that is read
			number = _asciiInt(value)
			if number < 1:
				reporter.note('bad-marker', where, 'ignored #_version_# with invalid value {!r}'.format(value))
				return False
			if number > MAX_SPEC_VERSION:
				shown = value if len(value) <= 20 else '{}… ({} digits)'.format(value[:20], len(value))
				reporter.note('newer-version', where, 'declares spec version {}; read as version {}'.format(shown, MAX_SPEC_VERSION))
			state.newestVersion = max(state.newestVersion, number)
	elif keyLower in _BOOL_MARKERS:
		attr, default = _BOOL_MARKERS[keyLower]
		if not value:
			setattr(state, attr, default)
		elif _asciiLower(value) in _BOOL_VALUES:
			setattr(state, attr, _BOOL_VALUES[_asciiLower(value)])
		else:
			reporter.note('bad-marker', where, 'ignored {} with invalid value {!r}'.format(keyLower, value))
			return False
	elif keyLower == MEMBER_SIZE_KEY:
		size = _asciiInt(value)
		if not value:
			state.memberSize = _DEFAULT_MEMBER_SIZE
		elif size >= 1:
			state.memberSize = size
		else:
			reporter.note('bad-marker', where, 'ignored {} with invalid value {!r}'.format(keyLower, value))
			return False
	elif keyLower in _ENUM_MARKERS:
		attr, choices = _ENUM_MARKERS[keyLower]
		if not value:
			setattr(state, attr, choices[0])
		elif _asciiLower(value) in choices:
			setattr(state, attr, _asciiLower(value))
		else:
			reporter.note('bad-marker', where, 'ignored {} with invalid value {!r}'.format(keyLower, value))
			return False
	state.refresh()
	return True


def _specProcessRecord(text, state, delimiter, reporter, where):
	"""Classify and apply one committed record (spec §7.2-§7.9).

	``text`` is the decoded line without its terminator. Returns None for a
	comment, a marker or an empty key; ``(key, None)`` for a tombstone; and
	``(key, row)`` for a data row, where ``row`` holds the key and the written
	cells after stripping, decoding and fill-empty.
	"""
	fields = text.split(delimiter)
	f0 = fields[0]
	if f0.startswith('#'):
		if _MARKER_RE.match(f0):
			keyLower = f0.lower()
			if keyLower in _SPEC_MARKER_KEYS:
				_specApplyMarker(state, keyLower, [_specDecodeField(f, delimiter) for f in fields[1:]], reporter, where)
		return None
	strip = state.strip
	key = _specDecodeField(f0.rstrip(' \t') if strip else f0, delimiter)
	if not key:
		return None
	if len(fields) == 1:
		return (key, None)
	defaults = state.defaults
	fill = state.fillEmpty
	row = [key]
	for j in range(1, len(fields)):
		cell = fields[j]
		if strip:
			cell = cell.rstrip(' \t')
		if '<' in cell:
			cell = _specDecodeField(cell, delimiter)
		if not cell and fill and j < len(defaults):
			cell = defaults[j]
		row.append(cell)
	return (key, row)


class _Crc32(object):
	def __init__(self):
		self.value = 0

	def update(self, data):
		self.value = binascii.crc32(data, self.value)  # (not zlib, which a Python may lack: a plain file is read all the same)

	def digest(self):
		return self.value

	def hexdigest(self):
		return '%08x' % (self.value & 0xffffffff)


_DIGEST_SUPPORT = {}


def _newDigest(algo):
	"""Return a fresh accumulator for ``algo`` (spec §15), or None if unsupported."""
	if algo == 'crc32':
		return _Crc32()
	import hashlib  # (as _sha256's)
	if algo not in map(str.lower, hashlib.algorithms_available):
		return None
	try:
		digest = hashlib.new(algo)
		digest.hexdigest()
		return digest
	except (ValueError, TypeError):
		return None


def _digestSupported(algo):
	if algo not in _DIGEST_SUPPORT:
		_DIGEST_SUPPORT[algo] = _newDigest(algo) is not None
	return _DIGEST_SUPPORT[algo]


def _normalizeDefaults(defaults, delimiter):
	"""Accept every 3.39 ``defaults=`` form and return ``['#_defaults_#', d1, ...]``."""
	if not defaults or defaults is ...:
		return [DEFAULTS_INDICATOR_KEY]
	if isinstance(defaults, str):
		defaults = defaults.split(delimiter)
	else:
		try:
			defaults = list(defaults)
		except Exception:
			return [DEFAULTS_INDICATOR_KEY]
	defaults = _textCells(defaults)
	if not any(defaults):
		return [DEFAULTS_INDICATOR_KEY]
	if defaults[0] != DEFAULTS_INDICATOR_KEY:
		defaults = [DEFAULTS_INDICATOR_KEY] + defaults
	return defaults


def _readerDefaults(defaults, delimiter):
	"""The ``defaults=`` of a legacy reader or scrub as the list it works on, the caller's never: text as TSVZed takes it
	(_normalizeDefaults), a sequence copied as it is, but for a 0, which fills cells as its text (5.29). The first cell of a sequence stands
	in the key's column whatever it holds, as in every reader from 3.39 (``['', 'X']`` fills cell 1), where TSVZed puts
	#_defaults_# in front of one that does not begin with it."""
	if isinstance(defaults, str):
		return _normalizeDefaults(defaults, delimiter)
	return [cell if cell or cell != 0 else str(cell) for cell in defaults] if defaults and defaults is not ... else []


def _textCells(cells):
	"""``cells`` as a set keeps them: text, right-stripped, and an empty cell for None and what else is empty ('', b'', []). The number 0
	and False are values (5.29). A list and no call for each cell: every set comes through here."""
	return [str(cell).rstrip() if cell or cell == 0 else '' for cell in cells]


def _cellText(item):
	"""3.39's conversion of a non-str cell given to the append helpers."""
	try:
		return str(item).rstrip()
	except Exception as e:
		return str(e)


class _PartInfo(object):
	"""What reading one part found: its codec, uncommitted tail and damage."""

	def __init__(self, path, codec=None):
		self.path = path
		self.codec = _parsePartName(path).codec if codec is None else codec
		self.tail = b''
		self.damaged = []  # what was wrong with a compressed part's members, for the warning
		self.lost = False  # damaged data was recovered, skipped or stopped at (spec §4.10): a rewrite keeps a copy
		self.stopped = False  # a stop policy ended the read here (spec §4.10)
		self.state = None  # the reader's marker state, for the corruption policy in force (spec §4.10)
		self.last = True  # it is the last part of the store (_specReplay): the one appends go to
		self.unreadable = False  # the part could not be opened, or this Python lacks its codec
		self.committed = 0  # bytes of committed lines read (decompressed bytes for a compressed part)
		self.lines = 0  # committed lines replayed (set by _specReplay)
		self.stamp = None  # the part's _specStamp just before it was opened
		self.whole = False  # a compressed part was read to its end, its last member whole
		# Once a part is read to its end, its bytes as read (_readAfter), by which an append is told from any other change
		# (_specUnsteady): a plain part's committed lines, all of a compressed one.
		self.seen = None
		# The same where what is appended can be followed (_Reporter.follows): of a compressed part only where its last member and
		# its last line are whole.
		self.known = None
		self.skipped = False  # not read: a later snapshot part holds the store's state (spec §19.10.3)


def _newDecompressor(codec):
	name = _CODEC_NAMES.get(codec, codec)
	if name == 'gzip':
		import zlib
		return zlib.decompressobj(wbits=31)  # one gzip member; the caller starts the next
	module = _codecModule(name)
	make = getattr(module, _CODECS[name][1])
	if name == 'zstd':
		# Any window: zstd's own limit, 2 ** 27, refuses a whole file made with `zstd --long=28` or more, which then counted as damage.
		window = module.DecompressionParameter.window_log_max
		make = functools.partial(make, options={window: window.bounds()[1]})
	try:
		return make()
	except Exception as e:  # (it has read nothing of the file: there is no memory, which zstd says in an error of its own)
		raise MemoryError(str(e))


class _PartBytes(object):
	"""The raw bytes of a part, read in ``_CHUNK`` blocks and handed out in pieces; a piece can be given back."""

	def __init__(self, f, block=_CHUNK):
		self.f = f
		self.size = block  # bytes read from the file at a time
		self.block = b''
		self.at = 0  # offset of the next unread byte in ``block``
		self.base = 0  # raw offset of ``block[0]``

	def offset(self):
		return self.base + self.at

	def seek(self, offset):
		self.f.seek(offset)
		self.block, self.at, self.base = b'', 0, offset

	def take(self, size):
		"""Up to ``size`` unread bytes (a memoryview), or an empty one at the end of the part."""
		if self.at >= len(self.block):
			self.base += len(self.block)
			self.block, self.at = self.f.read(self.size), 0
		piece = memoryview(self.block)[self.at:self.at + size]
		self.at += len(piece)
		return piece

	def giveBack(self, size):
		"""Return the last ``size`` bytes of the piece just taken."""
		self.at -= size


def _gzipPadding(piece, codec):
	"""How many zero bytes start ``piece`` when they are gzip padding before a member (spec §16.6), else 0."""
	if _CODEC_NAMES[codec] != 'gzip':
		return 0
	return len(piece) - len(bytes(piece).lstrip(b'\0'))


def _raiseNoMemory(e):
	"""Raise MemoryError when the decompressor's error ``e`` says there is no memory: that says nothing of what a member
	holds, and is no damage. zlib and zstd each report a failed allocation of their own as their codec's error."""
	text = str(e)
	if isinstance(e, MemoryError) or text.startswith('Error -4 ') or text.endswith(': Allocation error : not enough memory'):
		raise MemoryError(text)


def _readMember(src, codec):
	"""Decode the member at the current offset of ``src`` (a ``_PartBytes``): ``(status, output, start, end, error)``.

	``status`` is 'complete' (it decoded to its end and passed its checks;
	``src`` is left after it), 'short' (the part ended first), 'bad' (it failed
	to decode or its check: ``error``) or 'none' (no member: only gzip zero
	padding, or nothing). ``start`` is where the member begins and ``end`` the
	offset after it, or the end of the part. The whole output is held, so that
	a member is not used before it is known complete (spec §16.6): memory grows
	with the largest member, which writers keep to 1 MiB (spec §16.7).
	"""
	decompressor = _newDecompressor(codec)
	out = []
	start = None
	feed = 4096  # small pieces at first, so many small members cost one pass over the part
	while True:
		piece = src.take(feed)
		if not piece:
			break
		if start is None:
			piece = piece[_gzipPadding(piece, codec):]
			if not piece:
				continue
			start = src.offset() - len(piece)
		try:
			out.append(decompressor.decompress(piece))
		except Exception as e:
			_raiseNoMemory(e)
			return 'bad', b'', start, src.offset(), str(e)
		if decompressor.eof:
			src.giveBack(len(decompressor.unused_data))
			return 'complete', b''.join(out), start, src.offset(), None
		feed = min(feed * 2, _CHUNK)
	if start is None:
		return 'none', b'', src.offset(), src.offset(), None
	return 'short', b''.join(out), start, src.offset(), None


def _nextMemberStart(f, codec, start):
	"""The first raw offset at or after ``start`` where a member of ``codec`` begins (its magic bytes), or None.

	Whether that member is complete does not matter: a damaged member's bytes
	end there (spec §16.6 rule 2).
	"""
	magic = _CODECS[_CODEC_NAMES[codec]][3]
	offset = start
	while True:
		f.seek(offset)
		window = f.read(_CHUNK)
		if len(window) < len(magic):
			return None
		i = window.find(magic)
		if i >= 0:
			return offset + i
		offset += len(window) - len(magic) + 1


#: Yielded by _decompressChunks, returned by _specZeroFill: a stop policy ended the read (spec §4.10).
_STOP = object()


def _gzipHeaderLength(data):
	"""The length of the gzip member header at the start of ``data`` (RFC 1952), or None when it is not all there."""
	if len(data) < 10 or data[:3] != b'\x1f\x8b\x08':
		return None
	flags = data[3]
	pos = 10
	if flags & 4:  # FEXTRA
		if len(data) < pos + 2:
			return None
		pos += 2 + data[pos] + 256 * data[pos + 1]
	for flag in (8, 16):  # FNAME, FCOMMENT: zero-terminated
		if flags & flag:
			end = data.find(b'\0', pos)
			if end < 0:
				return None
			pos = end + 1
	if flags & 2:  # FHCRC
		pos += 2
	return pos if pos <= len(data) else None


def _gzipUnpad(region):
	"""A damaged gzip member's bytes without the zero padding that ends them (spec §16.6 rule 2), keeping the
	zero bytes that are its own: the end of its compressed data, or the rest of a trailer it has begun."""
	import zlib
	stripped = region.rstrip(b'\0')
	zeros = len(region) - len(stripped)
	if not zeros:
		return region
	start = _gzipHeaderLength(region)
	if start is None or start > len(stripped):
		return stripped
	inflater = zlib.decompressobj(-15)  # the compressed data alone, to see where it ends
	try:
		inflater.decompress(stripped[start:])
		if not inflater.eof:  # its last bytes may be zero bytes of its own
			# Fed only zeros, compressed data in a Huffman block ends within a few hundred bytes, fails or
			# never ends. In a stored block it can end only if the block is final, after the rest of its
			# NLEN (both bytes zero only when LEN is 65535) and of its data: at most 2 + 65535 zeros.
			zeros = min(zeros, 2 + 65535)
			fed = 0
			while fed < zeros:  # in pieces, with bounded output
				piece = b'\0' * min(1 << 16, zeros - fed)
				inflater.decompress(piece, 1 << 16)
				while inflater.unconsumed_tail and not inflater.eof:
					inflater.decompress(inflater.unconsumed_tail, 1 << 16)
				if inflater.eof:
					return stripped + b'\0' * (fed + len(piece) - len(inflater.unused_data))  # then padding
				fed += len(piece)
			return stripped
	except zlib.error:
		return stripped  # the zero bytes are not compressed data: padding after a member cut short
	begun = len(inflater.unused_data)  # trailer bytes before the zeros
	if 0 < begun < 8:
		return stripped + b'\0' * min(8 - begun, zeros)
	return stripped


def _decodeAlone(raw, codec):
	"""Decode a damaged member's bytes on their own (spec §16.6 rule 2): ``(cutShort, output, error)``.

	``cutShort`` is True when they merely end before the member does. Otherwise
	``output`` is what the member decoded before it failed: the piece that
	failed is fed again a byte at a time, so none of it is lost with the call
	that raised.
	"""
	step = 1 << 16
	def run(sizes):
		decompressor = _newDecompressor(codec)
		out = []
		pos = 0
		for size in sizes:
			piece = raw[pos:pos + size]
			if not piece:
				break
			try:
				out.append(decompressor.decompress(piece))
			except Exception as e:
				_raiseNoMemory(e)
				return out, pos, str(e)
			pos += len(piece)
			if decompressor.eof:
				break
		return out, None, None
	out, failed, error = run([step] * (len(raw) // step + 1))
	if failed is None:
		return True, b''.join(out), None
	out = run([step] * (failed // step) + [1] * min(step, len(raw) - failed))[0]
	return False, b''.join(out), error


def _decompressChunks(f, info):
	"""Yield what a compressed part contributes (spec §16.6), member by member.

	A complete member's output is used. A damaged member's bytes, up to the next
	member start (complete or not; gzip zero padding left out), are decoded on
	their own: a member cut short contributes what it decoded; a corrupt one
	follows the corruption policy in force at its first byte (spec §4.10): its
	output before the failure (recover), nothing (skip), or ``_STOP`` (stop).
	None is yielded before the next member, so the caller drops the line left
	unfinished at the damage. Damage is recorded on ``info``.
	"""
	src = _PartBytes(f)
	while True:
		status, out, start, end, error = _readMember(src, info.codec)
		if status == 'none':  # (never just after a damaged member: a member begins where it ends)
			info.whole = True
			break
		if status == 'complete':
			if out:
				yield out
			continue
		following = _nextMemberStart(f, info.codec, start + 1)
		stop = f.seek(0, os.SEEK_END) if following is None else following
		f.seek(start)
		raw = f.read(max(stop - start, 0))  # (the file may be cut back meanwhile: the part is then read again)
		if _CODEC_NAMES[info.codec] == 'gzip':
			raw = _gzipUnpad(raw)  # zero padding before the next member (spec §16.6)
		cutShort, out, error = _decodeAlone(raw, info.codec)
		if cutShort:
			info.damaged.append('the member at byte {} is cut short; its whole lines are read'.format(start))
			if out:
				yield out
		else:
			info.lost = True
			policy = info.state.onCorruption if info.state is not None else 'recover'
			if policy == 'stop':
				info.damaged.append('the member at byte {} is corrupt ({}); reading stopped there (#_on_corruption_# stop)'.format(start, error))
				yield _STOP
				return
			if policy == 'skip':
				info.damaged.append('skipped the corrupt member at byte {} ({})'.format(start, error))
			else:
				info.damaged.append('used {} bytes the corrupt member at byte {} decoded before it failed ({}); they are not verified'.format(len(out), start, error))
				if out:
					yield out
		if following is None:
			break
		yield None
		src.seek(following)  # the next member, damaged or not; the search moved the file


def _asItIs(f):
	"""The bytes that the open file ``f`` holds now, in pieces, and the rest of the line that they end within: read on to its end, a file would keep
	its reader for as long as another program appends to it faster than its rows are read."""
	left, piece = os.fstat(f.fileno()).st_size or float('inf'), b'\n'  # (a pipe says 0)
	while left > 0:
		piece = f.read(min(_CHUNK, left))
		if not piece:
			return
		left -= len(piece)
		yield piece
	if not piece.endswith(b'\n'):
		yield f.readline()


def _iterPartLines(info, reporter, label=''):
	"""Yield ``(rawLine, offset)`` for each committed line of one part (spec §4.3).

	A byte order mark at the start of the part's bytes is removed (spec §4.7);
	offsets still count it. Bytes after the last b'\\n' are not yielded; they
	are kept on ``info.tail`` and reported, as is any damage. An unreadable part
	is reported and skipped. ``label`` prefixes locations in reports.
	"""
	try:
		f = _openToRead(info.path)
		st = os.fstat(f.fileno())  # before it is read: a change meanwhile shows. (Not by its name: an NFS client asks its server as it opens a file, and what it says of a name before can be a minute
		info.stamp = _specStamp(st)  # old: the whole file was read a second time for that)
	except OSError as e:
		info.unreadable = True
		reporter.failure(e, 'skipped unreadable part {} ({})'.format(info.path, e), info.last)
		return
	if info.codec and not _codecSupported(info.codec):
		# Spec §16.5: a codec this Python lacks makes the part unreadable; it is not damage to repair.
		info.unreadable = True
		f.close()
		reporter.note('unreadable', None, 'cannot read part {}: no {} support in this Python'.format(info.path, _CODEC_NAMES.get(info.codec, info.codec)))
		return
	rest = b''
	atStart = True
	digest = _sha256() if reporter.follows else _Crc32()  # (which loads no OpenSSL) of info.seen
	with f:
		raw = _HashingReader(f, digest) if info.codec else f
		chunks = _decompressChunks(raw, info) if info.codec else _asItIs(f)
		offset = 0
		try:
			for chunk in chunks:
				if reporter.stop is not None and reporter.stop[5]:
					raise _LoadStopped  # (once a chunk: the load's waiter left, TSVZed._call)
				if chunk is None:  # a damaged member ended: the unfinished line before the next member is dropped
					rest = b''
					atStart = False  # the part's bytes began before this point (spec §4.7)
					continue
				if chunk is _STOP:
					info.stopped = True
					rest = b''  # nothing after the stop is read
					break
				data = rest + chunk if rest else chunk
				if atStart:
					if len(data) < 3 and b'\n' not in data:
						rest = data  # too few bytes yet to tell whether they begin with a byte order mark
						continue
					atStart = False
					if data.startswith(b'\xef\xbb\xbf'):
						if not info.codec:
							digest.update(data[:3])
						data = data[3:]
						offset = 3
						reporter.note('bom', '{}line 1'.format(label), 'stripped a UTF-8 byte order mark')
				start = 0
				while True:
					nl = data.find(b'\n', start)
					if nl < 0:
						break
					yield data[start:nl + 1], offset
					offset += nl + 1 - start
					start = nl + 1
				rest = data[start:]
				if start and not info.codec:
					digest.update(memoryview(data)[:start])
			if _SERVED.get(st.st_dev) in _NFS:
				f.seek(0, os.SEEK_END)  # (has the server asked for the file's length and times: what the client keeps of them can be from before a rewrite that this read met, _specUnsteady)
		except OSError as e:
			info.unreadable = True
			reporter.failure(e, 'stopped reading part {} ({})'.format(info.path, e), info.last)
			e.filename = info.path  # (a read's error names no file, and _specLoad may raise it)
			info.committed = offset
			return
	info.committed = offset
	if rest:
		info.tail = rest
		reporter.note('tail', None, 'ignored uncommitted bytes after the last newline: {!r}'.format(rest[:80]))
	info.seen = (None, None), raw.size if info.codec else offset, digest
	if reporter.follows and (not info.codec or info.whole and not rest):
		info.known = info.seen
	_reportPartDamage(info, reporter)


def _reportPartDamage(info, reporter):
	"""Report what was wrong with a compressed part's members (spec §4.10)."""
	if info.damaged:
		reporter.note('stopped' if info.stopped else 'damaged', None, 'compressed part {}: {}'.format(info.path, '; '.join(info.damaged)))


def _decodeLine(raw, reporter, where):
	"""Decode one committed line as UTF-8 (replacing bad bytes) and drop its terminator (spec §4.2)."""
	try:
		text = raw.decode('utf-8')
	except UnicodeDecodeError:
		text = raw.decode('utf-8', errors='replace')
		reporter.note('utf8', where, 'invalid UTF-8 replaced with U+FFFD')
	if text.endswith('\n'):
		text = text[:-1]
	if text.endswith('\r'):
		text = text[:-1]
	return text


def _specChecksum(state, algo, text, delimiter, reporter, where, position):
	"""Arm or verify-and-reset the ``algo`` accumulator (spec §15.3).

	A mismatch is noted on ``reporter`` and appended to ``state.mismatches`` as
	``position + (algo, expected, computed)``; ``position`` is ``(partPath, lineNo)``.
	"""
	if algo in state.digests:
		fields = text.split(delimiter)
		expected = fields[1].lower() if len(fields) > 1 else ''  # not stripped (spec §10.4)
		if expected:
			actual = state.digests[algo].hexdigest()
			if actual != expected:
				reporter.note('checksum', where, '#_checksum_{}_# mismatch: expected {}, computed {}; data kept'.format(algo, expected, actual))
				state.mismatches.append(tuple(position) + (algo, expected, actual))
	state.digests[algo] = _newDigest(algo)


def _specZeroFill(raw, delimiter, state, reporter, where):
	"""Apply spec §4.9 to one committed line: the bytes to replay, None to ignore the line, or ``_STOP``.

	A zero byte in a .tsvz, .csvz or .psvz record is zero-fill damage, handled by
	the corruption policy in force (spec §4.10).
	"""
	if delimiter == '\0':
		return raw  # the zero byte is the .nsvz delimiter: zero fill cannot be told from data
	cut = raw.rfind(b'\0') + 1
	if not cut:
		return raw
	policy = state.onCorruption
	if policy == 'stop':
		reporter.note('stopped', where, 'a zero-filled line: reading stopped there (#_on_corruption_# stop)')
		return _STOP
	if policy == 'skip':
		reporter.note('zero-fill', where, 'ignored a zero-filled line')
		return None
	reporter.note('zero-fill', where, 'read only the bytes after the zero-filled data in a line')
	return raw[cut:]


def _specReplay(parts, delimiter, state, reporter, infos, start=0):
	"""Replay ``parts`` as one stream (spec §7, §17.4).

	Yields ``(partIndex, offset, text, record)`` for every committed line except
	checksum markers of supported algorithms (``_specReplayLines``). Marker state
	and checksum accumulators in ``state`` carry across parts. One ``_PartInfo``
	per part is appended to ``infos``. The parts before ``start`` (a snapshot part,
	spec §19.10.3) are not read: their infos are marked ``skipped``.
	"""
	multi = len(parts) > 1
	for partIndex, path in enumerate(parts):
		info = _PartInfo(path)
		info.state = state
		info.last = partIndex == len(parts) - 1
		infos.append(info)
		if partIndex < start:
			info.skipped = True
			continue
		label = os.path.basename(path) + ' ' if multi else ''
		yield from _specReplayLines(_iterPartLines(info, reporter, label), info, label, state, delimiter, reporter,
									partIndex=partIndex)
		if info.stopped:  # a stop policy ends the read of the whole store (spec §4.10)
			return


def _specReplayLines(lines, info, label, state, delimiter, reporter, lineNo=0, partIndex=0):
	"""Replay committed lines of the part ``info`` describes (spec §4.9, §7, §15).

	``lines`` yields ``(raw, offset)``: each line with its b'\\n' (a byte order
	mark already removed) and where it begins in the part; ``lineNo`` lines of the
	part come before them. Yields ``(partIndex, offset, text, record)`` for each
	line except checksum markers of supported algorithms, where ``record`` is what
	``_specProcessRecord`` returned; ``offset`` is past any zero fill. Sets
	``info.lines``, and ``info.lost`` and ``info.stopped`` for damaged data.
	"""
	path = info.path
	for raw, offset in lines:
		lineNo += 1
		where = '{}line {}'.format(label, lineNo)
		whole = raw  # digests cover the line as written, zero bytes included (spec §4.9)
		fill = _specZeroFill(raw, delimiter, state, reporter, where)
		if fill is not raw:
			info.lost = True
			if fill is _STOP:
				_reportPartDamage(info, reporter)  # the part reader stops here too, before its own report
				info.stopped = True
				info.lines = lineNo
				info.committed = offset  # where reading stopped: a follower checks the bytes before it
				return
			if fill is None:
				for digest in state.digests.values():
					digest.update(whole)
				continue
			offset += len(raw) - len(fill)
			raw = fill
		text = _decodeLine(raw, reporter, where)
		check = _CHECKSUM_RE.match(text.split(delimiter, 1)[0]) if text.startswith('#_') else None
		algo = check.group(1).lower() if check and _digestSupported(check.group(1).lower()) else None
		for name, digest in state.digests.items():
			if name != algo:
				digest.update(whole)
		if algo:
			_specChecksum(state, algo, text, delimiter, reporter, where, (path, lineNo))
			continue
		yield partIndex, offset, text, _specProcessRecord(text, state, delimiter, reporter, where)
	info.lines = lineNo


SNAPSHOT_KEY = '#_snapshot_#'


def _specIsSnapshotPart(path, delimiter):
	"""True when the part ``path`` begins with a value-less ``#_snapshot_#`` (spec §19.10.1).

	It counts as the first committed line, or the second after a comment. A part
	whose first lines cannot be read whole is not a snapshot part (spec §19.10.3).
	Only the start of the part is read (``_specFirstLines``); a compressed part that
	shows the marker there is read again as a read reads it, which uses a member only
	once it passed its checks, and must show it with no damage.
	"""
	if not _snapshotLines(_specFirstLines(path), delimiter):
		return False
	if not _parsePartName(path).codec:
		return True
	info = _PartInfo(path)
	lines = _iterPartLines(info, _Reporter(path))
	return _snapshotLines((raw for raw, _ in lines), delimiter, info, lines)


def _snapshotLines(lines, delimiter, info=None, close=None):
	"""Whether the first committed ``lines`` (raw, with their ends) of a part make it a snapshot part;
	``info``: the part read had no damage up to the marker. ``lines`` (and ``close``) are closed."""
	quiet = _Reporter('')  # never flushed: nothing found here is reported
	try:
		for lineNo, raw in enumerate(lines, 1):
			if lineNo == 1 and raw.startswith(b'\xef\xbb\xbf'):
				raw = raw[3:]  # spec §4.7
			fields = _decodeLine(raw, quiet, None).split(delimiter)
			if fields[0].lower() == SNAPSHOT_KEY:
				return not (info is not None and info.damaged) and all(f == '' for f in fields[1:])
			if lineNo == 2 or not fields[0].startswith('#') or _MARKER_RE.match(fields[0]):
				return False  # a first line that is not a comment, or a second line
	except _StartUnreadable:
		return False
	finally:
		lines.close()
		if close is not None:
			close.close()
	return False


def _specSnapshotStart(parts, delimiter):
	"""The index of the last snapshot part of ``parts``, where a read may begin (spec §19.10.3); else 0."""
	for index in range(len(parts) - 1, 0, -1):
		if _specIsSnapshotPart(parts[index], delimiter):
			return index
	return 0


def _fileThere(path, reporter, last=True):
	"""os.path.isfile(``path``), but one that is False because the look failed is a failure for ``reporter``, if any."""
	try:
		return stat.S_ISREG(os.stat(path).st_mode)
	except (ValueError,) + _MISSING:
		return False
	except OSError as e:
		if reporter is not None:
			reporter.failure(e, 'could not look at {} ({})'.format(path, e), last)
		return False


def _noFile(path):
	"""True when ``path`` names no file. A look that failed does not say so: False, and the open that follows raises why."""
	look = _Reporter(path)  # (never flushed)
	return not (_fileThere(path, look) or look.failed)


def _refuseNoFile(path):
	"""Raise where a directory, a FIFO or a socket has a store's name and no numbered part goes with it (spec §17.2: only a
	file is a part; a link counts as what it points to): no store is there and none can be made, and an open of a FIFO can
	wait for good or take what is written. A device (/dev/null) is left to be one; a look that fails says nothing."""
	try:
		mode = os.stat(path).st_mode
	except (OSError, ValueError):
		return
	if stat.S_ISDIR(mode):
		error = IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), path)
	elif stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
		error = OSError(errno.EINVAL, 'not a regular file', path)
	else:
		return
	if not (_isSpecPath(path) and _storeParts(path)[0]):
		raise error


def _storeParts(path, reporter=None):
	"""Return ``(parts, active)`` for the store ``path`` names (spec §17).

	``parts`` lists existing parts in replay order: the unnumbered file (part
	0; beside numbered parts, where the named one is gone, the one that is there under another compression) first, then ``<store>.<hex>`` parts by
	integer ordinal; ``.rotated``
	parts are excluded, and so is what is no file (a directory, a FIFO), a
	symbolic link counting as what it points to. ``active`` is the part appends go to: the highest
	numbered part, else ``path``. A path naming a numbered or rotated part is
	read alone (with a warning). Where the directory cannot be listed, the
	named file is taken alone, as the whole store; only where this process had
	no descriptor or memory free does ``reporter`` learn of it (``failure``).
	"""
	name = _parsePartName(path)
	if name.ordinal is not None or name.rotated:
		if reporter is not None:
			reporter.note('fragment', None, 'names one part of a multi-part store; reading that part alone')
		return ([path] if _fileThere(path, reporter) else []), path
	directory = os.path.dirname(name.store)
	base = os.path.basename(name.store)
	own = os.path.basename(path)
	try:
		entries = os.listdir(directory or '.')
	except OSError as e:
		entries = []
		if reporter is not None and e.errno in _OWN_ERRORS:
			reporter.failure(e, 'could not list the directory of {} ({}): parts may be missing'.format(path, e))
	numbered, others = [], []  # (others: the unnumbered file under another compression)
	for entry in entries:
		if entry == own or not (entry == base or entry.startswith(base + '.')):
			continue
		part = _parsePartName(entry)
		if not part.ext or part.store != base or part.rotated:
			continue
		if part.ordinal is None:
			others.append(entry)
			continue
		try:
			if not stat.S_ISREG(os.stat(os.path.join(directory, entry)).st_mode):
				continue
		except OSError:
			pass  # (a look that fails does not say that it is no file: it is a part, and the read says that it cannot be read)
		numbered.append((part.ordinal, entry))
	numbered.sort()
	if reporter is not None:
		for i in range(1, len(numbered)):
			if numbered[i][0] == numbered[i - 1][0]:
				reporter.note('ordinal-tie', None, 'parts {} and {} share an ordinal; ordered by name'.format(numbered[i - 1][1], numbered[i][1]))
	parts = [path] if _fileThere(path, reporter, not numbered) else []
	if not parts and numbered:
		there = [entry for entry in others if _fileThere(os.path.join(directory, entry), None)]
		if len(there) == 1:  # (compressed since, or unpacked: beside numbered parts it is part 0 all the same)
			parts = [os.path.join(directory, there[0])]
			others.remove(there[0])
	for entry in others if reporter is not None else ():
		reporter.note('part0-ambiguous', None, 'ignored {} beside {}: only the named file is part 0'.format(entry, own))
	parts += [os.path.join(directory, entry) for _, entry in numbered]
	return parts, (parts[-1] if numbered else path)


def _storeMissing(store):
	"""True when ``store`` has no part (spec §17.1, §20.2.2). A look that failed does not say so: its error is raised."""
	look = _Reporter(store)  # (never flushed)
	if _storeParts(store, look)[0] if _isSpecPath(store) else _fileThere(store, look):
		return False
	if look.failed:
		raise look.failed
	_refuseNoFile(store)
	return True


#: Reads of a store that changes under them (spec §19.8) before the last one is kept as possibly torn.
_SPEC_READS = 3


def _specUnsteady(parts, infos):
	"""What changed in the parts ``infos`` describe while they were read, for a warning; None when nothing did.

	A part before the last must be as it was just before it was opened. The
	last part may also have grown by appends, as the handler's follower accepts
	them: the same file, longer, and still beginning with the bytes that were read (all of them
	are compared: a rewrite in place that left the part longer has the read's last bytes where it read them). A
	part that was not there to open is not checked.
	"""
	last = len(parts) - 1
	for i, info in enumerate(infos):
		if info.stamp is None:
			continue
		stamp = _specFileStamp(info.path)
		if stamp == info.stamp:
			continue
		if i != last:
			return 'the parts before the last kept changing while they were read'
		appended = stamp is not None and not info.stopped and stamp[0] == info.stamp[0] and stamp[1] > info.stamp[1]
		if appended and info.seen:
			try:
				with _openToRead(info.path) as f:
					appended = _readAfter(f, info.seen, False) is not None
			except OSError:
				appended = False
		if not appended:
			return 'the last part kept changing other than by appends while it was read'
	return None


#: The clock a torn TSVZed load's next read again is timed by.
_specClock = time.monotonic


def _specSteadyRead(read, reporter, now=lambda: None):
	"""Return what ``read(again, path)`` returns, done again while the store changed under it (spec §19.8).

	Readers take no lock, so a part rewritten in place while it is read (a
	scrub) gives a torn view. ``read`` replays the store and returns ``(result,
	parts, infos)``; ``again`` is True from its second call. When
	``_specUnsteady`` finds a part changed, the events the read noted on
	``reporter`` are forgotten and it is done again, up to ``_SPEC_READS``
	times in all. The last read is then kept, noted 'torn': an incomplete read,
	which nothing is written on the strength of. ``path`` is what ``now()`` gives
	before each read: the path then of a store opened by a relative one
	(``_keptPath``). A read by a relative ``path`` that changed while it ran
	(another thread's ``os.chdir()``) may have found no part, or another
	store's, so it is done again too.
	"""
	mark = reporter.mark()
	for attempt in range(_SPEC_READS):
		if attempt:
			reporter.rewind(mark)  # only the read kept reports its tolerance events
		path = now()
		result, parts, infos = read(bool(attempt), path)
		changed = _specUnsteady(parts, infos)
		if changed is None and now() != path and not os.path.isabs(path):
			changed = 'the working directory kept changing while it was read'
		if changed is None:
			return result
	reporter.note('torn', None, '{} ({} reads); the read may be torn'.format(changed, _SPEC_READS))
	return result


def _specVerify(fileName, delimiter, reporter):
	"""Replay the store ``fileName`` names and return its checksum mismatches (spec §15).

	Each mismatch is ``(partPath, lineNo, algo, expected, computed)``, where
	``lineNo`` is the 1-based line of the checksum marker in its part. The
	mismatches are returned rather than reported. A checksum marker whose
	algorithm this Python lacks is reported, since it cannot be verified. A
	read the store changed under is done again (``_specSteadyRead``).
	"""
	def read(again, path):
		state = _SpecState()
		parts, _ = _storeParts(fileName, reporter)
		infos = []
		for _, _, text, _ in _specReplay(parts, delimiter, state, reporter, infos):
			check = _CHECKSUM_RE.match(text.split(delimiter, 1)[0]) if text.startswith('#_') else None
			if check:
				reporter.note('checksum-unsupported', None, '#_checksum_{}_# not verified: this Python does not provide that algorithm'.format(check.group(1).lower()))
		return state.mismatches, parts, infos
	mismatches = _specSteadyRead(read, reporter)
	reporter.discard('checksum')
	return mismatches


class _SpecLoad(object):
	"""Result of ``_specLoad``."""

	def __init__(self):
		self.data = None
		self.state = None
		self.parts = []
		self.active = None
		self.infos = []
		self.transitions = []
		self.correctColumnNum = -1
		self.lastLine = None
		self.headerLine = None
		self.headerChecked = None  # the line the header was checked against, judged out loud once kept


def _specLoad(fileName, delimiter, header=(), verifyHeader=True, strict=True, defaults=None,
			  correctColumnNum=-1, storeOffset=False, taskDic=None, reporter=None, teeLogger=None,
			  verbose=False, now=lambda: None, partial=False):
	"""Replay the store ``fileName`` names into ``taskDic`` (design §4).

	A read that failed (_Reporter.failure), or met a part in a codec this Python lacks (spec §16.5), raises the error, as a
	legacy file's does; the rows it read are in ``taskDic``. With ``partial`` it returns them, and ``reporter`` tells.

	``defaults`` is the normalised ``['#_defaults_#', ...]`` preamble. Rows are
	padded to ``max(W, len(row-bound defaults))`` with the row-bound defaults;
	nothing is trimmed or dropped for its width. Header verification follows
	3.39 (``strict`` raises ``ValueError`` on a mismatch) against the first
	line of part 0 that is neither a marker nor blank. A read the store changed
	under is done again into ``taskDic`` as the caller passed it
	(``_specSteadyRead``), by the path ``now()`` gives then, where it is given.
	"""
	if reporter is None:
		reporter = _Reporter(fileName, teeLogger)
	given = list(taskDic.items()) if taskDic else []

	def read(again, path):
		if again and taskDic is not None:
			taskDic.clear()
			taskDic.update(given)
		load = _specLoadOnce(path or fileName, delimiter, header, verifyHeader, strict, defaults, correctColumnNum,
							 storeOffset, taskDic, reporter, teeLogger, verbose)
		return load, load.parts, load.infos
	load = _specSteadyRead(read, reporter, now)
	if not partial:
		try:
			if reporter.failed:
				raise reporter.failed
			for info in load.infos:
				_requireCodec(None if info.skipped else info.codec, info.path)
		except (OSError, ImportError):
			load = given = taskDic = None  # (a traceback kept with the error must not keep the rows read)
			reporter.discard('unreadable')  # (the error says it)
			raise
	if load.headerChecked is not None:  # judged silently in each read; said, or raised on, once
		_lineContainHeader(_specHeaderAs(header, load.headerChecked, delimiter), load.headerChecked, verbose=verbose,
						   teeLogger=teeLogger, strict=strict, delimiter=delimiter)
	return load


def _specLoadOnce(fileName, delimiter, header, verifyHeader, strict, defaults, correctColumnNum, storeOffset,
				  taskDic, reporter, teeLogger, verbose):
	"""One replay of the store for ``_specLoad``."""
	result = _SpecLoad()
	result.data = taskDic if taskDic is not None else {}
	data = result.data
	state = _SpecState(defaults)
	result.state = state
	parts, active = _storeParts(fileName, reporter)
	result.parts, result.active = parts, active
	activeIndex = len(parts) - 1
	start = _specSnapshotStart(parts, delimiter)  # the parts before a snapshot part are not read (spec §19.10.3)
	if start:
		# The skipped history may have declared defaults: TSVZed and TSVZedLite write none of their own.
		state.sawDefaults = True
	width = correctColumnNum
	headerPending = bool(header and any(header) and verifyHeader)
	firstPartPending = True
	lastRowState = None
	for partIndex, offset, text, record in _specReplay(parts, delimiter, state, reporter, result.infos, start):
		if partIndex == start and firstPartPending and text.strip() and not _MARKER_RE.match(text.split(delimiter, 1)[0]):
			firstPartPending = False
			isComment = text.startswith('#')
			if isComment:
				result.headerLine = text
			if headerPending:
				headerPending = False
				candidate = text[1:] if isComment else text
				result.headerChecked = candidate  # said, or raised on, for the read kept only (_specLoad)
				if _headerMatches(_specHeaderAs(header, candidate, delimiter), candidate, delimiter):
					if not isComment:
						reporter.note('header-as-data', 'line 1', 'first line matches the header but is not a # comment; read as data key {!r} (prefix it with #)'.format(record[0] if record else text))
					if width == -1:
						width = len(header)
				elif strict:
					# (read only to here: any change of the part makes the read again, none is taken for appends)
					result.infos[partIndex].stopped = True
					break  # (_specLoad raises on it, unless the read is done again)
		if record is None:
			if verbose and text.startswith('#_'):
				f0 = text.split(delimiter, 1)[0]
				if _MARKER_RE.match(f0) and f0.lower() not in _SPEC_MARKER_KEYS and f0.lower() != SNAPSHOT_KEY:
					__teePrintOrNot('Ignored unrecognised marker line {!r}'.format(text[:80]), teeLogger=teeLogger)
			continue
		key, row = record
		if row is None:
			data.pop(key, None)
			continue
		width = _specPadRow(row, state, width)
		result.lastLine = (offset, row)
		if storeOffset and partIndex == activeIndex and not result.infos[partIndex].codec:
			if state.rowState is not lastRowState:
				result.transitions.append((offset, state.rowState))
				lastRowState = state.rowState
			data[key] = offset
		else:
			data[key] = row
	if active == fileName and not any(info.lines or info.tail or info.damaged or info.unreadable for info in result.infos):
		# The file holds nothing: an empty store with the header and the defaults given, which its first append writes
		# (_specBeginning). There is no header to compare, and no defaults line for a store to add.
		state.sawDefaults = True
		if headerPending and width == -1:
			width = len(header)
	elif headerPending and not (len(result.infos) > start and (result.infos[start].unreadable or result.infos[start].lost)):
		# No line to compare (part 0 could not be read, or was damaged before any line is no mismatch):
		# said, or raised on, for the read kept only (_specLoad).
		result.headerChecked = ''
	result.correctColumnNum = width
	return result


def _listed(queue):
	"""``queue`` as a list, in one step: a change that lands meanwhile is after it. (Without Python's global lock an append can cut
	the copy: it is made again.)"""
	while True:
		try:
			return list(queue.copy())
		except RuntimeError:
			pass


def _specReplayQueued(load, records, delimiter):
	"""Replay formatted ``records`` not yet committed on ``load`` (a ``_SpecLoad``), as a read after their commit would."""
	quiet = _Reporter('')  # never flushed: they were checked when they were queued
	for record in _listed(records):
		for line in record.split('\n'):
			replayed = _specProcessRecord(line, load.state, delimiter, quiet, None)
			if replayed is None:
				continue
			key, row = replayed
			if row is None:
				load.data.pop(key, None)
			else:
				load.correctColumnNum = _specPadRow(row, load.state, load.correctColumnNum)
				load.data[key] = row


def _setCells(key, value, delimiter, nameKey, strip=None):
	"""``(key, cells)`` as a class's set takes them: the key right-stripped and first, and the cells: in a legacy file right-stripped too (as
	3.39 did); in a .tsvz store, whose stripping is ``strip``, as a reader gives them once they are written (5.32): only the spaces and tabs at
	a cell's end go, and only while it strips. (A marker's cells: as in a legacy file. ``strip`` False: a TSVZClient's, whose store strips.)
	A key the strip changes is the one ``nameKey`` gives. A store's _keyToSet: the live key a reader makes of it, if there is
	one (_keyNames), so a set and a get of one spelling meet, and ``t[k] = v`` for each ``k`` of ``t`` sets k's own row. A
	TSVZClient's: the stripped key (_cells)."""
	given = str(key)
	key = given.rstrip()
	if strip is None or _MARKER_RE.match(key):
		cells = _textCells(value.split(delimiter) if isinstance(value, str) else value)
	else:
		if isinstance(value, str):
			value = value.rstrip('\r\n').split(delimiter)  # (a line of a file: its end is no part of the last cell)
		cells = [str(cell) if cell or cell == 0 else '' for cell in value]
		if strip:
			cells = [_keyAsRead(cell, delimiter, True) if cell.endswith((' ', '\t')) else cell for cell in cells]
	if cells and cells[0].rstrip() == key:
		cells[0] = key  # (given as a line break or a blank behind it, too)
	else:
		cells = [key] + cells
	if key != given:
		key = cells[0] = nameKey(given)
	return key, cells


def _specFill(cells, defaults):
	"""Fill a set row's empty cells with ``defaults`` in place, as a reader of the record does while the store fills (spec §12.4)."""
	for i in range(1, min(len(cells), len(defaults))):
		if not cells[i] and defaults[i]:
			cells[i] = defaults[i]


def _specPadRow(row, state, width):
	"""Pad a data row in place to the store width with its row-bound defaults (design §4.7).

	``width`` is the store width so far (-1 before the first data row); the
	width after this row is returned. Nothing is trimmed.
	"""
	if width == -1:
		width = len(state.defaults) if len(state.defaults) > 1 else len(row)
	target = max(width, len(state.defaults))
	if len(row) < target:
		bound = state.defaults
		row.extend(bound[j] if j < len(bound) else '' for j in range(len(row), target))
	return width


def _specOptions(fileName, delimiter, encoding, reporter):
	"""Return ``(delimiter, 'utf8')`` for a spec path, overriding conflicting arguments (spec §4.1, §5.1)."""
	expected = _EXTENSION_DELIMITERS[_parsePartName(fileName).ext]
	if delimiter is not ... and delimiter and get_delimiter(delimiter) != expected:
		reporter.note('delimiter', None, 'delimiter {!r} conflicts with the file extension; using {!r} (spec §5.1)'.format(get_delimiter(delimiter), expected))
	if encoding:
		try:
			name = codecs.lookup(encoding).name
		except LookupError:
			name = str(encoding)
		if name != 'utf-8':
			reporter.note('encoding', None, 'encoding {!r} conflicts with spec §4.1; using UTF-8'.format(encoding))
	return expected, 'utf8'


def _specHeaderComment(header, delimiter):
	"""Format a header as a spec §11 comment line (without its '\\n')."""
	line = delimiter.join(_specEncodeField(cell, delimiter) for cell in header)
	return line if line.startswith('#') else '#' + line


def _specHeaderAs(header, line, delimiter):
	"""The cells to look for in ``line``, a store's first line without its #, to tell whether it holds ``header``: the header's as a writer puts
	them there (_specHeaderComment: a # of its own is the comment's, a < is escaped) where the line holds those, else as given."""
	written = _specHeaderComment(header, delimiter)[1:].split(delimiter)
	return written if _headerMatches(written, line, delimiter) else header


def _specBeginning(part, store, header, defaults, delimiter, errors='strict'):
	"""What the part ``part`` of the store ``store`` (their names alone count) begins with, written by the first append
	that finds it holding nothing (_appendOpen's ``header``): the header comment and, when ``defaults`` carry a value, the
	``#_defaults_#`` marker, as bytes without the last newline. b'' with neither, and for a part that others may precede
	(spec §11: the header is the store's first line)."""
	lines = []
	if os.path.basename(part) == os.path.basename(store):
		if header and any(header):
			_checkRow(header, delimiter, 'utf-8', errors, what='header')
			lines.append(_specHeaderComment(header, delimiter))
		if defaults and any(defaults[1:]):
			_checkRow(defaults, delimiter, 'utf-8', errors, what='defaults')
			lines.append(_specFormatRecord(defaults, delimiter, marker=True))
	return _encodeText('\n'.join(lines), 'utf-8', errors)


def _specEnsureStore(fileName, createIfNotExist, header, defaults, strict, teeLogger, delimiter, errors='strict'):
	"""Make sure the store exists (3.39 ``_verifyFileExistence`` semantics).

	A new file is made by an append of no rows, which begins it (_specBeginning) unless another program's append came
	first: with neither header nor defaults it is 0 bytes. A file that is there is left as it is, one that holds
	nothing too. Returns False when the store is missing and may not be created (non-strict).
	A look that failed does not say that it is missing: it raises.
	"""
	look = _Reporter(fileName)  # (never flushed)
	if _storeParts(fileName, look)[0]:
		return True
	if look.failed:
		raise look.failed
	if not createIfNotExist:
		if strict:
			__teePrintOrNot('File not found','error',teeLogger=teeLogger)
			raise FileNotFoundError("File not found")
		return False
	if not os.path.isdir(fileName):  # (the append fails at a directory by itself, and strict=False only says so, as for a .tsv)
		_refuseNoFile(fileName)
	beginning = _specBeginning(fileName, fileName, header, defaults, delimiter, errors)  # (one that cannot be written makes no file)
	try:
		_specAppendPayload(fileName, b'', _Reporter(fileName), header=beginning)
		__teePrintOrNot('Created '+fileName,teeLogger=teeLogger)
	except ImportError as e:  # not even an empty file in a codec this Python lacks
		__teePrintOrNot('Failed to create {}: {}'.format(fileName, e),'error',teeLogger=teeLogger)
		if strict:
			raise
		return False
	except Exception as e:
		__teePrintOrNot('Failed to create {}: {}'.format(fileName, e),'error',teeLogger=teeLogger)
		if strict:
			raise FileNotFoundError('Failed to create {}: {}'.format(fileName, e)) from e
		return False
	return True


def _specReadTabularFile(fileName, teeLogger=None, header='', createIfNotExist=False, lastLineOnly=False,
						 verifyHeader=True, verbose=False, taskDic=None, encoding='utf8', strict=True,
						 delimiter=..., defaults=..., correctColumnNum=-1, storeOffset=False, errors='strict'):
	"""``readTabularFile`` for spec paths (same signature and return values as 3.39)."""
	if taskDic is None:
		taskDic = {}
	reporter = _Reporter(fileName, teeLogger)
	try:
		delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
		header = _formatHeader(header, verbose=verbose, teeLogger=teeLogger, delimiter=delimiter)
		initial = _normalizeDefaults(defaults, delimiter)
		if not _specEnsureStore(fileName, createIfNotExist, header, initial, strict, teeLogger, delimiter, errors):
			if lastLineOnly:
				return -1 if storeOffset else []
			return taskDic
		load = _specLoad(fileName, delimiter, header=header, verifyHeader=verifyHeader, strict=strict,
						 defaults=initial, correctColumnNum=correctColumnNum,
						 storeOffset=storeOffset and not lastLineOnly,
						 taskDic={} if lastLineOnly else taskDic, reporter=reporter,
						 teeLogger=teeLogger, verbose=verbose)
	finally:
		reporter.flush()
	if lastLineOnly:
		if load.lastLine is None:
			return -1 if storeOffset else []
		return load.lastLine[0] if storeOffset else load.lastLine[1]
	return taskDic


def _fsyncDirectory(path):
	"""Sync the directory holding ``path``, so a file just created there survives a crash (POSIX)."""
	if os.name != 'posix':
		return
	unsupported = {errno.EINVAL, errno.EACCES} | {getattr(errno, name) for name in ('ENOTSUP', 'EOPNOTSUPP') if hasattr(errno, name)}
	try:
		fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
		try:
			os.fsync(fd)
		finally:
			os.close(fd)
	except OSError as e:
		if e.errno not in unsupported:
			raise  # some network and FUSE file systems do not sync directories, and a write-only one cannot be opened


def _specBackupPart(path, fd, teeLogger=None):
	"""Copy the bytes of the file ``path``, open as ``fd`` and locked by the rewrite that overwrites them, to a new
	``<path>.damaged-<timestamp>`` (``.1``, ``.2``, ... when taken), sync it and say so.

	For a rewrite that drops, or replaces, what a read could not take (spec §16.6), of a part or of a .tsv-family file. The copy is its
	owner's alone, whoever may read the file. Raises OSError when it cannot be made; a partial copy is removed.
	"""
	first = backup = '{}.damaged-{}'.format(path, time.strftime('%Y%m%dT%H%M%S'))
	suffix = 0
	while True:
		try:
			# never overwrite an earlier backup; O_BINARY: no newline translation on Windows
			copy = os.fdopen(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600), 'wb')
			break
		except FileExistsError:
			suffix += 1
			backup = '{}.{}'.format(first, suffix)
	try:
		with copy:
			with contextlib.suppress(AttributeError, OSError):  # (only root may; Windows has none)
				os.fchown(copy.fileno(), os.fstat(fd).st_uid, -1)
			os.lseek(fd, 0, os.SEEK_SET)
			copy.writelines(iter(functools.partial(_read, fd, 1 << 20), b''))
			copy.flush()
			_fsync(copy.fileno())
	except BaseException:
		os.remove(backup)  # a partial copy is no backup
		raise
	_fsyncDirectory(backup)  # the new name is durable before the file is rewritten
	_warn('TSVZ warning: {}: what cannot be read there is not written again: kept its bytes in {}'.format(path, backup), teeLogger)
	return backup


#: The ordinals from here on are times (spec §17.6: the seconds since 1970 in hexadecimal, from 2020 on, or a UUIDv7), as a program gives them that
#: begins a part. One below is a number that a person typed: a backup beside its store (`cp jobs.tsvz jobs.tsvz.1`, `.20261224`). So is one of 9 to 14
#: decimal digits, a date or a time as a script gives it (`date +%s`, `date +%Y%m%d%H%M%S`): in hexadecimal a time has 8 digits, a UUIDv7 has 32.
_TIME_ORDINALS = 0x5e0be100
_saidNumbered = set()  # the stores of which _specAppendTo has said that their rows go to such a part


def _specAppendTo(f, path, payload, reporter, fsync=False, memberSize=None, header=None):
	"""Append whole records to the open part ``f`` (``path``) under its locks (design §5.4), and return what _appendStamped does,
	which also takes a function for ``payload`` (called at each look, so more than once: what it gives must follow from that look alone).

	Uncompressed: an uncommitted tail is truncated first, once it is the same at two looks _HOLD_STILL apart, both locks let go of
	between them: one look cannot tell what a killed writer left from a copy under way (`cp` over the store), whose next piece
	would go behind the cut. No count of looks: another one follows only a change that another program made. Compressed: the
	payload becomes new members of at most ``memberSize`` bytes (spec §16.7);
	of the part only its end is read, to see that it ends a line (_lastByte), and it is not checked for damage, since readers handle a damaged
	member (spec §16.6).
	``header``: _specBeginning, or a function that gives it, written first where the part holds nothing (_appendOpen).
	"""
	name = _parsePartName(path)
	digits = '' if name.ordinal is None else '%x' % name.ordinal  # (as the name has it, but for zeros in front)
	if digits and (name.ordinal < _TIME_ORDINALS or 9 <= len(digits) <= 14 and digits.isdigit()) and name.store not in _saidNumbered:
		_saidNumbered.add(name.store)
		reporter.note('numbered', None, 'rows are written to {0}, which is a part of the store {1} by its name (spec §17). If it is a backup, do not remove it: '
					  'it holds what is written from now on (README, "Backups"). Name the next one {1}.bak'.format(path, name.store))
	lock, end = _pathLock(path), None  # (end: where the last look found the part to end within a line)
	while True:
		try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
			with lock:
				_seekRawStart(f)  # msvcrt locks from the raw position: lock and unlock the same range
				_lockFile(f, mode=_APPEND)
				try:
					return _appendStamped(f, payload, name.codec, header, end, reporter, fsync, memberSize)
				finally:
					try:
						_seekRawStart(f)
					except (OSError, ValueError):  # (ValueError: a signal handler closed a TSVZedLite inside its set, to end the program)
						pass  # a failed write is already propagating; the lock must still be released
					_unlockFile(f)
		except _EndsInLine as e:
			end = e.args[0]
		except BaseException:
			lock.letGo()
			raise
		time.sleep(_HOLD_STILL)


def _specAppendPayload(path, payload, reporter, fsync=False, memberSize=None, header=None):
	"""``_specAppendTo`` the part ``path``; a missing part is created."""
	_requireCodec(_parsePartName(path).codec)
	with open(path, 'a+b') as f:
		return _specAppendTo(f, path, payload, reporter, fsync, memberSize, header)


#: Reads a scrub or clear makes before it gives up on a store that keeps changing: another program's rewrite (a scrub, a clear), a file moved
#: to the name or a row of a program that takes no lock comes between once or twice. Other appends do not count: they are kept (_specRewriteInPlace).
_SPEC_REWRITE_ATTEMPTS = 3


def _specStamp(st):
	"""What identifies a part's bytes between a read and a rewrite: (inode, size, mtime, ctime). The change
	time catches a rewrite to the same size whose modification time was set back (cp -p, rsync -a): no
	program sets it back."""
	return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _timesTell(f, st, past=False):
	"""Whether the same length and times say of the file ``f``, open and locked, its os.fstat ``st``, that it holds what was read of it before. Not in whole seconds (ext3; ext4 with inodes of 128 bytes):
	another program can take a job and add one of the same length within one, and the new job was lost, or the taken one given again. Nor on NFS: a server's clock can go in steps of 10 ms, which no client
	is told, and some 1 in 1,000 jobs went so. ``past``: what is known was read, or compared, under the lock there."""
	return bool(st.st_mtime_ns % 10 ** 9) and (past or f.fileno() not in _PAST)


def _specFileStamp(path):
	"""The ``_specStamp`` of the file ``path``, or None when it cannot be looked at."""
	try:
		return _specStamp(os.stat(path))
	except OSError:
		return None


def _specSnapshot(fileName):
	"""Return ``(parts, stamp)`` before a read: ``stamp`` is the single part's ``_specStamp``, else None."""
	parts, _ = _storeParts(fileName)
	return parts, (_specFileStamp(parts[0]) if len(parts) == 1 else None)


def _specRewriteInPlace(path, content, expect=None, memberSize=None, build=None, known=None, keep=None, says=b'', headed=False, delimiter=None, jobList=False):
	"""Replace a part's bytes in place (same inode, spec §18.7 / §19.8): the write of a spec store's scrub and
	clear, and of a legacy file's (_legacyReplace, _legacyDropKeys).

	``content`` is uncompressed; it is compressed for a compressed part. The
	file is left alone when its bytes already match. Returns ``(written, stamp)``:
	whether it wrote, and the part's ``_specStamp`` then, taken under the lock.
	``expect`` is a ``_specStamp`` taken before the caller read the part, and ``known`` the bytes it
	read (_readAfter): when the part no longer matches the stamp under the lock but still begins with those
	bytes, what other writers have appended since goes behind the new content, byte for byte, and the stamp
	returned is None, as the caller does not know those rows. They read there as they did: ``content`` leaves a reader in the
	state that the bytes read left it in, as for any row that is appended after a rewrite (spec §19.4; _legacyCompact keeps the lines
	that a reader's column count comes from). The same goes for what a program that takes no lock appends during the rewrite. When it begins
	otherwise, is no longer than it was, or ends within a line or a member, the file stays as it was and None is returned.
	A line within which it ended as it was read stays behind the new content too; that of a .tsvz part goes where nobody goes on with it (_leftBehind).
	``build``, instead of ``content``: called with the open file, locked, to read it and return the
	content (None: write nothing), so no other writer's change falls between the read
	and the write. It reads as far as the file went at the last look before (_UpTo): what a program that takes no lock appends from then on stays, and is
	not given by a pop, which gave it twice (5.36). ``build`` can move that end back, to leave out a member that is not all there (_UpTo.wholeMembers).
	``keep``, ``says``, ``headed`` and ``delimiter`` (None: the one that the name says): _writeText's.
	"""
	codec = _parsePartName(path).codec
	_requireCodec(codec)
	begun, rest = expect, b''
	pieces = None if build else list(_pieces((content,), codec, memberSize))  # (before the lock)
	read = known and known[1]
	if not read:
		known = None  # (nothing was read: every file begins with that, one that another program has begun since too)
	gone = read is not None and not codec and _isSpecPath(path) and read < expect[1] and _leftBehind(path)  # (asked while the file is not open for writing here)
	if expect is not None and _specFileStamp(path) != expect:
		# (looked at before the lock too: where nobody comes in between, it is held for the write alone, not while what was read is compared)
		# (what the open below says too, or a Windows lock; no other: a signal handler's TimeoutError is an OSError)
		with contextlib.suppress(FileNotFoundError, PermissionError), _openToRead(path) as f:
			now, found = _specStamp(os.fstat(f.fileno())), _readAfter(f, known)
			if found is None:
				return None
			if _specStamp(os.fstat(f.fileno())) == now:
				expect, rest = now, found[0]
	lock = _pathLock(path)
	try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
		with lock:
			with open(path, 'r+b') as f:
				try:
					_lockFile(f, mode=_REWRITE)
				except OSError as e:
					e.unchanged = True  # (nothing is written yet: a pop says that its job is in the file)
					raise
				try:
					st = os.fstat(f.fileno())
					size, stamp, torn = st.st_size, _specStamp(st), 0
					if expect is not None and (stamp != expect or known and not _timesTell(f, st)):
						found = _readAfter(f, known, asRead=stamp == begun and not codec)
						if found is None:
							return None
						if stamp != begun or b'\n' in found[0]:  # (else nothing came, and what follows is the line that had no end as it was read: see below)
							size, rest = found[1][1], found[0]
					if begun is not None and stamp != begun and (size <= begun[1] or rest and (
							_decodeMembers(codec, rest)[1] if codec else not rest.endswith(b'\n'))):
						# No append did that, or one that is not done: a copy over the file (`cp`, `scp`) is under way, which writes the bytes that are
						# there again first where it brings a newer version of the file, or is within a line or a member. It goes on where it was:
						# the cut would split what it writes there.
						return None
					if (b'\0' if codec else b'\n') * _PAGE in rest:
						return None  # (the first copy of a rewrite that was killed since the read, no rows of another program: _writeText)
					if rest:
						size, stamp = known[1], None
					elif read is not None and not codec and read < size:  # (it ends within a line that is not in ``content``)
						if _isSpecPath(path) and _settled(f) > size:
							return None  # (a program that takes no lock was writing it just now)
						if gone or not _readAt(f.fileno(), read, size - read).strip(b'\0'):  # (zero bytes alone, as a loss of power leaves them, are no line)
							torn = size - read  # (never committed, and nobody goes on with it)
						else:
							size, stamp = read, None  # (a program that writes in blocks, `prog >> s.tsvz &`, can be within it, and goes on with it behind the text)
					if expect is None and not codec:
						size = _settled(f)  # (a line that is just being written shows page by page: its rest would be a line that nobody wrote)
					if build:
						upTo = _UpTo(f, size)  # (a row that comes after that look is no part of it: _writeText keeps it behind the text)
						content = build(upTo)
						if content is None:
							return False, stamp
						size, pieces = upTo.size, _pieces((content,), codec, memberSize)  # (build can have moved the end back)
					done = _writeText(f.fileno(), size, pieces, codec, delimiter or get_delimiter(file_name=path).encode(), says, headed, keep, torn,
									  None if expect is None or codec else st.st_size, path, jobList)
					if done is None:
						return None
					written, _, more = done
					return written, stamp if not written else None if more else stamp and _specStamp(os.fstat(f.fileno()))
				finally:
					try:
						_seekRawStart(f)  # msvcrt unlocks from the raw position: the range it locked
					except OSError:
						pass
					_unlockFile(f)
	except BaseException:
		lock.letGo()
		raise


def _specPreamble(state, delimiter, compensate=False, version=True):
	"""Marker lines that re-create ``state`` (spec §19.2.3a): version, non-default markers, defaults last.

	``compensate`` forces stripping and fill-empty off for the rows that follow
	(the §19.4 compensating layout; ``_specPostamble`` restores them).
	The line that takes the defaults off is one of them too: a store given defaults of its own writes them into a file
	that has no line for them (_specReload, _specBeginning), and they were back (5.29).
	"""
	d = delimiter
	lines = ['#_version_#' + d + '1'] if version else []
	if compensate:
		lines.append('#_strip_trailing_whites_#' + d + 'false')
		lines.append('#_fill_empty_with_default_#' + d + 'false')
	else:
		if not state.strip:
			lines.append('#_strip_trailing_whites_#' + d + 'false')
		if state.fillEmpty:
			lines.append('#_fill_empty_with_default_#' + d + 'true')
	if not state.returnDefaults:
		lines.append('#_return_defaults_when_missing_#' + d + 'false')
	if state.rotate != 'keep':
		lines.append('#_rotate_#' + d + state.rotate)
	if state.writeAck != 'memory':
		lines.append('#_write_ack_#' + d + state.writeAck)
	if state.memberSize != _DEFAULT_MEMBER_SIZE:
		lines.append(MEMBER_SIZE_KEY + d + str(state.memberSize))
	if state.onCorruption != 'recover':
		lines.append('#_on_corruption_#' + d + state.onCorruption)
	if any(state.defaults[1:]):
		lines.append(_specFormatRecord(state.defaults, d, marker=True))
	elif state.defaultsReset:
		lines.append(DEFAULTS_INDICATOR_KEY)
	return lines


class _StartUnreadable(Exception):
	"""The start of a part could not be decoded: its first lines are unknown."""


def _specFirstLines(path, held=None):
	"""Yield the committed lines at the start of a part (``held``: open, and locked by the caller) as they decode, for the 3.39 header check.

	Compressed members are streamed, not held until their check (spec §16.6
	governs records; nothing is read or written from these lines), so the
	check costs only what it decodes. Raises ``_StartUnreadable`` when the part
	cannot be opened, read or decoded before the lines run out.
	"""
	codec = _parsePartName(path).codec
	if codec and not _codecSupported(codec):
		raise _StartUnreadable()
	try:
		f = held or _openToRead(path)
	except OSError:
		raise _StartUnreadable()
	with contextlib.suppress() if held else f:
		try:
			f.seek(0)
			if not codec:
				for raw in f:
					if not raw.endswith(b'\n'):
						return  # uncommitted (spec §4.3)
					yield raw
				return
			src = _PartBytes(f, block=1 << 16)
			decompressor = None
			pending = []  # pieces of the line not yet ended
			while True:
				piece = src.take(1 << 16)
				if not piece:
					return
				if decompressor is None:
					piece = piece[_gzipPadding(piece, codec):]
					if not piece:
						continue
					decompressor = _newDecompressor(codec)
				try:
					data = decompressor.decompress(piece)
				except Exception:
					raise _StartUnreadable()
				if decompressor.eof:
					src.giveBack(len(decompressor.unused_data))
					decompressor = None
				start = 0
				while True:
					nl = data.find(b'\n', start)
					if nl < 0:
						break
					pending.append(data[start:nl + 1])
					yield b''.join(pending)
					pending = []
					start = nl + 1
				if start < len(data):
					pending.append(data[start:])
		except OSError:
			raise _StartUnreadable()


def _specCheckHeader(fileName, header, delimiter, strict, verbose, teeLogger, held=None):
	"""3.39 header verification against the first non-marker, non-blank line of part 0. ``held``: the active part, open and locked by the caller,
	through which it is read where it is that one (a second descriptor, closed, would drop a lockf lock).

	Skipped, as a read skips it, when the start of part 0 cannot be read, and for
	a file that holds nothing, which the next append begins (_specBeginning).
	"""
	parts, active = _storeParts(fileName)
	if active == fileName:
		try:  # before a line is read: another program's header, written between, is then read
			if not parts or (_holdsNothing(held, _parsePartName(fileName).codec, os.fstat(held.fileno()).st_size) if held else _fileHoldsNothing(fileName)):
				return True
		except OSError:
			pass  # (the read below says what it can)
	line = ''
	if parts:
		reporter = _Reporter(fileName)  # not flushed: the full read reports these
		lines = _specFirstLines(parts[0], held if held and parts[0] == held.name else None)
		try:
			for raw in lines:
				text = _decodeLine(raw, reporter, None).lstrip('\ufeff')  # (a byte order mark, as an editor leaves, spec §4.7)
				if text.strip() and not _MARKER_RE.match(text.split(delimiter, 1)[0]):
					line = text
					break
		except _StartUnreadable:
			return True
		finally:
			lines.close()
	candidate = line[1:] if line.startswith('#') else line
	return _lineContainHeader(_specHeaderAs(header, candidate, delimiter), candidate, verbose=verbose, teeLogger=teeLogger, strict=strict,
							  delimiter=delimiter)


def _specAppendLinesTabularFile(fileName, linesToAppend, teeLogger=None, header='', createIfNotExist=False,
								verifyHeader=True, verbose=False, encoding='utf8', strict=True, delimiter=..., errors='strict'):
	"""``appendLinesTabularFile`` for spec paths: rows are written exactly as given (design §5.2)."""
	reporter = _Reporter(fileName, teeLogger)
	try:
		delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
		header = _formatHeader(header, verbose=verbose, teeLogger=teeLogger, delimiter=delimiter)
		records = []
		for line in linesToAppend:
			if isinstance(linesToAppend, dict):
				key = line if isinstance(line, str) else _cellText(line)
				line = linesToAppend[line]
			if isinstance(line, str):
				line = line.split(delimiter)
			elif line:
				line = [item if isinstance(item, str) else _cellText(item) for item in line]
			else:
				line = []
			if isinstance(linesToAppend, dict) and (not line or line[0] != key):
				line = [key] + line
			if not line:
				continue
			_checkRow(line, delimiter, 'utf-8', errors, header)  # before the store is created or touched
			records.append(_specFormatRecord(line, delimiter, marker=bool(_MARKER_RE.match(line[0]))))
		_specAppendRecords(fileName, records, reporter, teeLogger=teeLogger, header=header,
						   createIfNotExist=createIfNotExist, verifyHeader=verifyHeader, verbose=verbose,
						   strict=strict, delimiter=delimiter, errors=errors)
	finally:
		reporter.flush()


def _specAppendRecords(fileName, records, reporter, teeLogger=None, header=(), createIfNotExist=False,
					   verifyHeader=True, verbose=False, strict=True, delimiter='\t', errors='strict'):
	"""Append formatted records (each without its '\\n') to the store in one write (spec §18.2).

	The store is created first when ``createIfNotExist`` allows it (see
	``_specEnsureStore``); ``header`` is a formatted header list. Returns False
	when the store is missing and may not be created.
	"""
	if not _specEnsureStore(fileName, createIfNotExist, header, [DEFAULTS_INDICATOR_KEY], strict, teeLogger, delimiter, errors):
		if not createIfNotExist:
			__teePrintOrNot(f'File not found: {fileName}; nothing was appended','error',teeLogger=teeLogger)
		return False
	if not records:
		if verbose:
			__teePrintOrNot(f"No lines to append to {fileName}",teeLogger=teeLogger)
		return True
	payload = _encodeText(''.join(record + '\n' for record in records), 'utf-8', errors)
	looks = []

	def checked(f):  # (under the lock: another file can have been put in this one's place as a block was waited for)
		if False not in looks:  # (a mismatch with strict=False is said once, and so is what ``verbose`` says: a copy over the store can make hundreds of looks)
			looks.append(_specCheckHeader(fileName, header, delimiter, strict, verbose and not looks, teeLogger, f))
		return payload
	_awaitBlock(fileName)
	_, active = _storeParts(fileName, reporter)
	_specAppendPayload(active, checked if any(header) and verifyHeader else payload, reporter,
					   header=lambda: _specBeginning(active, fileName, header, None, delimiter, errors))
	if verbose:
		__teePrintOrNot(f"Appended {len(records)} lines to {fileName}",teeLogger=teeLogger)
	return True


def _specKeptHeader(load, header, delimiter, errors):
	"""The header line a clear or scrub writes, as a list of 0 or 1 lines: the store's own, else ``header``
	(checked, as it is written only then)."""
	if load.headerLine:
		return [load.headerLine]
	if not any(header):
		return []
	_checkRow(header, delimiter, 'utf-8', errors, what='header')
	return [_specHeaderComment(header, delimiter)]


def _specClearTabularFile(fileName, **kwargs):
	"""``clearTabularFile`` for spec paths (``_specClear``): True when the store was cleared."""
	return _specClear(fileName, **kwargs)[0]


def _specClear(fileName, teeLogger=None, header='', verifyHeader=False, verbose=False,
			   encoding='utf8', strict=False, delimiter=..., errors='strict', defaults=None):
	"""Clear a spec store (design §5.5, §5.8); return ``(cleared, seen)``: whether it was cleared, and the
	``_specStamp`` of the part written, taken under its lock right after the write (None when none was, or when it holds rows of others').
	``defaults``: as a read's, for a store that has no line for them yet.

	A single file is read without a lock and rewritten in place; rows that other
	writers appended since the read stay (_specRewriteInPlace). Where one changed it otherwise it is read again, up to
	``_SPEC_REWRITE_ATTEMPTS`` times. A store whose read may be torn is left
	alone, so a multi-part store never gets tombstones for the keys of a torn
	view. A path naming one part of a multi-part store is refused, and so is a
	single file declaring a spec version newer than ``MAX_SPEC_VERSION``.
	"""
	changing = 'clear skipped: the store kept changing while it was being cleared; nothing was written'
	reporter = _Reporter(fileName, teeLogger)
	attempt = None
	cleared, seen = False, None
	try:
		delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
		header = _formatHeader(header, verbose=verbose, teeLogger=teeLogger, delimiter=delimiter)
		name = _parsePartName(fileName)
		if name.ordinal is not None or name.rotated:
			reporter.note('fragment', None, 'clear skipped: {} names one part of a multi-part store; clear the store path instead; nothing was written'.format(fileName))
			return False, None
		_specEnsureStore(fileName, True, header, [DEFAULTS_INDICATOR_KEY], True, teeLogger, delimiter, errors)
		headerChecked = False
		for _ in range(_SPEC_REWRITE_ATTEMPTS):
			attempt = _Reporter(fileName, teeLogger)  # only the last read reports its tolerance events
			attempt.follows = True
			parts, stamp = _specSnapshot(fileName)
			load = _specLoad(fileName, delimiter, header=header, verifyHeader=False, strict=False, defaults=defaults,
							 reporter=attempt, teeLogger=teeLogger, verbose=verbose)
			if attempt.has('torn'):  # read again already: never clear the keys of a torn view
				attempt.note('changing', None, changing)
				return False, None
			if attempt.incomplete():
				if _storeParts(fileName)[0] != parts:
					continue  # a part went away during the read (a rotation): read again
				attempt.note('refused', None, 'clear skipped: a part of the store could not be read; nothing was written')
				return False, None
			if len(load.parts) > 1:
				tombstones = _specFormatRecords(_specTombstones(load.data, delimiter, load.state.strip), delimiter)
				if tombstones:
					seen = _specAppendPayload(load.active, _encodeText(tombstones, 'utf-8', errors), attempt,
											  memberSize=load.state.memberSize)[2]
				attempt.note('multipart', None, 'cleared a multi-part store by appending tombstones; older parts are not compacted')
				cleared = True
				break
			if stamp is None or load.parts != parts:
				continue  # the set of parts changed under the read
			if load.state.newestVersion > MAX_SPEC_VERSION:
				attempt.note('refused', None, 'clear skipped: the part declares a spec version newer than {} (#_version_#), whose '
							 'markers this TSVZ cannot keep (spec §19.8); nothing was written'.format(MAX_SPEC_VERSION))
				return False, None
			if any(header) and verifyHeader and load.headerLine is not None and not headerChecked:
				headerChecked = True
				line = load.headerLine[1:]
				if not _lineContainHeader(_specHeaderAs(header, line, delimiter), line, verbose=verbose, teeLogger=teeLogger, strict=strict,
										  delimiter=delimiter):
					__teePrintOrNot(f'Warning: Header mismatch in {fileName}. Keeping original header in file...','warning',teeLogger)
			lines = _specKeptHeader(load, header, delimiter, errors) + _specPreamble(load.state, delimiter, version=False)
			done = _specRewriteInPlace(load.parts[0], _encodeText(''.join(line + '\n' for line in lines), 'utf-8', errors),
									   expect=stamp, memberSize=load.state.memberSize, known=load.infos[0].known, says=_specSays(_normalizeDefaults(defaults, delimiter), delimiter))
			if done is not None:
				cleared, seen = True, done[1]
				break
		else:
			attempt.note('changing', None, changing)
	finally:
		reporter.flush()
		if attempt is not None:
			attempt.flush()
	if verbose and cleared:
		__teePrintOrNot(f"Cleared {fileName}",teeLogger=teeLogger)
	return cleared, seen


def _specSays(given, delimiter):
	"""The marker lines after which a reader of its own defaults ``given`` (a list, _normalizeDefaults) reads rows as if it had met no marker before (_inPages)."""
	lines = '#_strip_trailing_whites_#\n#_fill_empty_with_default_#\n{}\n'.format(_specFormatRecord(given, delimiter, marker=True))
	return _encodeText(lines, 'utf-8', 'replace')


def _specPostamble(state, delimiter):
	"""Marker lines that restore stripping / fill-empty after a compensating scrub layout."""
	lines = []
	if state.strip:
		lines.append('#_strip_trailing_whites_#' + delimiter + 'true')
	if state.fillEmpty:
		lines.append('#_fill_empty_with_default_#' + delimiter + 'true')
	return lines


def _specScrubCells(row, state):
	"""Cells to write for a materialised row: extended with '' to the final defaults' width.

	A materialised row already carries every column that is not '' (design
	§4.7); the explicit '' cells keep a final default it was never bound to
	from filling the columns beyond it.
	"""
	final = state.defaults
	if len(final) > len(row):
		return row + [''] * (len(final) - len(row))
	return row


def _specRoundTrips(cells, state):
	"""True when ``cells`` read back unchanged under the final marker state (spec §19.4)."""
	if state.strip:
		for cell in cells:
			if cell and cell[-1] in ' \t':
				return False
	if state.fillEmpty:
		final = state.defaults
		for j in range(1, len(cells)):
			if not cells[j] and j < len(final) and final[j]:
				return False
	return True


def _specScrubTabularFile(fileName, teeLogger=None, header='', createIfNotExist=False, lastLineOnly=False,
						  verifyHeader=True, verbose=False, taskDic=None, encoding='utf8', strict=False,
						  delimiter=..., defaults=..., correctColumnNum=-1, errors='strict'):
	"""``scrubTabularFile`` for spec paths: archival in-place compaction (design §5.7)."""
	if lastLineOnly:
		return _specReadTabularFile(fileName, teeLogger=teeLogger, header=header, createIfNotExist=createIfNotExist,
									lastLineOnly=True, verifyHeader=verifyHeader, verbose=verbose, encoding=encoding,
									strict=strict, delimiter=delimiter, defaults=defaults, correctColumnNum=correctColumnNum,
									errors=errors)
	return _specScrub(fileName, teeLogger=teeLogger, header=header, createIfNotExist=createIfNotExist,
					  verifyHeader=verifyHeader, verbose=verbose, taskDic=taskDic, encoding=encoding,
					  strict=strict, delimiter=delimiter, defaults=defaults, correctColumnNum=correctColumnNum,
					  errors=errors)[0]


def _specScrub(fileName, teeLogger=None, header='', createIfNotExist=False, verifyHeader=True, verbose=False,
			   taskDic=None, encoding='utf8', strict=False, delimiter=..., defaults=..., correctColumnNum=-1, errors='strict'):
	"""Compact a single-part store in place; return ``(taskDic, done)``.

	The store is read without a lock and rewritten in place. Records that other
	writers appended since the read are kept behind what is written, as they are (_specRewriteInPlace), and are not in ``taskDic``; where one
	changed the store otherwise it is read again, up to
	``_SPEC_REWRITE_ATTEMPTS`` times. ``done`` is False when nothing was written because
	the store is missing, has several parts (or the path names one part),
	declares a spec version newer than ``MAX_SPEC_VERSION``, or kept changing. It is None when the read stopped at damaged data (spec
	§4.10): the part was rewritten from what was read, the original kept.
	"""
	if taskDic is None:
		taskDic = {}
	reporter = _Reporter(fileName, teeLogger)
	attempt = None
	try:
		delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
		header = _formatHeader(header, verbose=verbose, teeLogger=teeLogger, delimiter=delimiter)
		initial = _normalizeDefaults(defaults, delimiter)
		if not _specEnsureStore(fileName, createIfNotExist, header, initial, strict, teeLogger, delimiter, errors):
			return taskDic, False
		name = _parsePartName(fileName)
		given = list(taskDic.items()) if taskDic else []
		for tries in range(_SPEC_REWRITE_ATTEMPTS):
			if tries:
				# Read again into the dict as the caller passed it.
				taskDic.clear()
				taskDic.update(given)
			attempt = _Reporter(fileName, teeLogger)  # only the last read reports its tolerance events
			attempt.follows = True
			parts, stamp = _specSnapshot(fileName)
			load = _specLoad(fileName, delimiter, header=header, verifyHeader=verifyHeader, strict=strict,
							 defaults=initial, correctColumnNum=correctColumnNum, taskDic=taskDic,
							 reporter=attempt, teeLogger=teeLogger, verbose=verbose)
			if attempt.has('unreadable'):
				if _storeParts(fileName)[0] != parts:
					continue  # a part went away during the read (a rotation): read again
				attempt.note('refused', None, 'scrub skipped: a part of the store could not be read; nothing was written')
				return taskDic, False
			if len(load.parts) != 1 or name.ordinal is not None or name.rotated:
				attempt.note('multipart', None, 'scrub skipped: TSVZ does not compact multi-part stores or single parts of them; nothing was written')
				return taskDic, False
			if attempt.has('torn'):
				break  # the part kept changing while it was read, which was done again already
			if stamp is None or load.parts != parts:
				continue  # the set of parts changed under the read
			if load.state.newestVersion > MAX_SPEC_VERSION:
				attempt.note('refused', None, 'scrub skipped: the store declares a spec version newer than {0} (#_version_#), which '
							 'this TSVZ reads as version {0} only (spec §6.3); a rewrite would make that reading permanent; '
							 'nothing was written'.format(MAX_SPEC_VERSION))
				return taskDic, False
			info = load.infos[0]
			state = load.state
			if not (info.lines or info.tail or info.damaged or taskDic):
				return taskDic, True  # a store that nobody has begun stays one: its first append writes the header
			rows = [_specScrubCells(row, state) for row in taskDic.values()]
			compensate = not all(_specRoundTrips(cells, state) for cells in rows)
			preamble = _specPreamble(state, delimiter, compensate=compensate)
			lines = _specKeptHeader(load, header, delimiter, errors) + preamble
			# Everything that is to be written is looked at before a copy of a damaged part is kept or the part is
			# touched, and a refused cell is named (its key and column), not the file.
			for line in preamble:
				_encodeText(line, 'utf-8', errors, 'a marker line')
			for cells in rows:
				_checkRow(cells, delimiter, 'utf-8', errors, header)
			lines += [_specFormatRecord(cells, delimiter) for cells in rows]
			if compensate:
				lines += _specPostamble(state, delimiter)

			def keep(fd):
				try:
					return _specBackupPart(load.parts[0], fd, teeLogger)
				except OSError as e:
					attempt.note('refused', None, 'scrub skipped: could not keep a copy of the damaged part ({}); nothing was written'.format(e))
			# (damaged data is not in what is written, or only unverified, spec §4.10, §16.6: the original bytes are kept)
			done = _specRewriteInPlace(load.parts[0], _encodeText(''.join(line + '\n' for line in lines), 'utf-8', errors),
									   expect=stamp, memberSize=state.memberSize, known=info.known, keep=keep if info.lost or info.damaged or attempt.has('utf8') or attempt.has('checksum') else None,
									   says=_specSays(initial, delimiter))
			if done is None:
				continue  # another program rewrote the part after the read
			if attempt.has('refused'):
				return taskDic, False
			written = done[0]
			if verbose:
				__teePrintOrNot(f"Scrubbed {fileName}: {len(rows)} records, {'rewritten' if written else 'unchanged'}",teeLogger=teeLogger)
			# A read that stopped at damaged data was rewritten as far as it went, but it still failed (spec §4.10).
			return taskDic, None if attempt.has('stopped') else True
		attempt.note('changing', None, 'scrub skipped: the store kept changing while it was being compacted; nothing was written')
	finally:
		reporter.flush()
		if attempt is not None:
			attempt.flush()
	return taskDic, False


def getListView(tsvzDic,header = [],delimiter = ...):
	if header:
		if isinstance(header,str):
			header = header.split(get_delimiter(delimiter))
		elif not isinstance(header,list):
			try:
				header = list(header)
			except Exception:
				header = []
	if not tsvzDic:
		if not header:
			return []
		else:
			return [header]
	if not header:
		return list(tsvzDic.values())
	else:
		values = list(tsvzDic.values())
		if values[0] and values[0] == header:
			return values
		else:
			return [header] + values

class _Flag(object):
	"""threading.Event's is_set(), set(), clear() and wait(), with no lock that one thread holds while another waits
	for it: what a store's writer thread and the threads that hand it work signal each other with (5.13).

	A threading.Event holds its Condition's lock while Python code runs, and a KeyboardInterrupt can land where a
	``with`` statement's exit never runs (CPython bpo-29988): a Ctrl-C there left the lock held for ever, and the writer
	thread's next set() waited for it while the main thread waited for the writer (a program hung at exit after its
	first Ctrl-C, about 1 run in 250 of the 3.6 suite's Ctrl-C test). Here the flag is an attribute, and each waiter
	sleeps on a lock of its own that set() lets go of. A waiter puts its lock in before it looks at the flag, and set()
	sets the flag before it lets go of the locks it finds: a waiter either sees the flag or is woken. A Ctrl-C anywhere
	in a wait leaves its lock behind, which only ever costs a later set() a release; one inside set() leaves the waiters
	it did not reach to wake at their timeout, as threading.Event's set() does when it is cut off before notify_all().

	It relies on the GIL: set()'s copy of the waiters is one step against another thread's append or remove. A
	Python running without it (not supported: _warnNoGil) could raise "deque mutated during iteration" there."""
	__slots__ = ('_on', '_waiters')

	def __init__(self):
		self._on = False
		self._waiters = deque()  # each waiting thread's lock, held until a set(); taken out by that thread

	def is_set(self):
		return self._on

	isSet = is_set  # (threading.Event's old name for it)

	def set(self):
		self._on = True
		for bell in list(self._waiters):
			try:
				bell.release()
			except RuntimeError:
				pass  # let go of by an earlier set(): its waiter has not taken it out yet

	def clear(self):
		self._on = False

	def wait(self, timeout=None):
		"""True once the flag is set, or False once ``timeout`` seconds pass first (None: no limit), as Event.wait()."""
		if self._on:
			return True
		bell = threading.Lock()
		bell.acquire()
		self._waiters.append(bell)
		try:
			return self._on or bell.acquire(True, -1 if timeout is None else max(timeout, 0)) or self._on
		finally:
			self._waiters.remove(bell)


class _RLock(_thread.RLock):
	"""An RLock its holder can let go of whole, at a door where it holds none: _ServeStore.lock, which a read nests, is let
	go of where a Ctrl-C leaves _serveRespond (5.15)."""
	__slots__ = ()

	def letGo(self):
		"""Let go of what a Ctrl-C left this thread holding; the caller is in no section. A release that finds no hold is
		ignored, as _SectionLock.__exit__ ignores one: a second signal handler that uses the store, landing between the test
		and the release, let go of it first (5.17; until then the first handler's use of the store raised RuntimeError)."""
		while self._is_owned():
			try:
				self.release()
			except RuntimeError:
				return  # (let go of by a handler inside this call)


class _SectionLock(_RLock):
	"""A lock for sections that TSVZ's own code never nests, which a Ctrl-C cannot leave held for good: a path's lock
	(_pathLock), a TSVZClient's (5.15) and, as a _StoreLock, a TSVZed's _memLock (5.13).

	A KeyboardInterrupt can land just after a ``with`` statement takes its lock and before the block is set up (seen on
	3.14), or where the block's exit never runs (3.6's end of a block; CPython bpo-29988). A plain lock was then held for
	ever, the writer thread waited for it, and the exit for the writer: in 5.12 a Ctrl-C that ended a loop of sets hung
	the exit about 1 time in 14 on 3.14 and 1 in 250 on 3.6. This one is an RLock, which knows the thread that holds it.
	None of TSVZ's sections is entered from inside another (with a plain lock, that waited for ever), but for a change made
	again alone whose call a signal handler made give None once more: it takes _alone's section a second time. A thread that
	holds it as it enters one, or as it waits for the writer thread (letGo), lets go of it first: the hold is a Ctrl-C's, or
	that outer change's, which has nothing left to do in it. Another thread waits for a Ctrl-C's hold until its holder next
	does either, or the exit does. In a TSVZed a set, a delete, a pop or a move holds no lock (5.20, _StoreLock), but a move
	to the beginning and a change made again alone do, and each lets go of its own hold (_alone); what else can leave one
	where the main thread does it is the writer thread's work, after close() and in a forked child (_runHere lets go of it as
	the Ctrl-C goes up).

	A signal handler that uses the store is not TSVZ's code: it runs inside the section it interrupted, and its wait for
	the writer thread lets go of that section's hold. The exit of the interrupted section then finds the lock not held,
	and ignores that (__exit__; a check of the hold before the release leaves a gap that a handler lands in).
	(Its exit is a Python method, about 0.1 microsecond a section dearer than the RLock's own on 3.6, 0.04 on 3.14.)"""
	__slots__ = ()

	def __enter__(self):
		if self._is_owned():
			self.letGo()
		return self.acquire()

	def __exit__(self, *exc):
		try:
			self.release()
		except RuntimeError:
			pass  # not held: a signal handler that used the store inside the section let go of it (letGo)


class _StoreLock(_SectionLock):
	"""A TSVZed's _memLock, and the gate its changes pass (5.20).

	**A change is one C call.** A set, a delete, a pop, a move, new defaults or a marker changes memory and queues its line in
	one ``next(zip(gate, change, line), None)``: zip takes one item from each, in order, and taking it is what calls the C
	function behind it (``itertools.starmap(dict.get, ((self, key),))``). CPython runs a signal handler, raises a
	KeyboardInterrupt and lets another thread run only between two steps of Python code, so none of them finds memory
	changed and the line not queued, and no Ctrl-C leaves a change half made. (Up to 3.11 a garbage collection runs Python
	code inside a C call, where the call allocates: nothing after the change of memory allocates.)

	**The gate comes first.** A section (``with``) is work of many steps on memory: a read's swap, a clear. It takes the lock
	and shuts the gate, and a gate once shut stays shut: it has no item, which ends the zip before anything changed (None).
	So a change takes the gate first (a new one where it is shut: open() waits for another thread's section), then looks at
	memory, the column count and the defaults and makes its line ready. A change of what rows are shaped by (the column
	count, the defaults, a marker) shuts the gate in its own call (shutting()), for a change made ready by them.

	**A change whose call gave None is made again alone** (TSVZed._alone), in a section of its own thread: no other section
	and no other thread's change comes in between, however long it takes to make ready, so it ends. Only what that thread
	runs meanwhile can (a signal handler, a teeLogger): its changes pass a gate of their own (open()), and shut this one
	only where they change what rows are shaped by. (Not popitem(): after a section its key may no longer be at that end,
	so it looks for the key there again, with a new gate.)

	**A set looks at the program's list in the call too, before the gate** (5.27: TSVZed.__setitem__): the list is the program's, whose
	other threads and signal handlers change it whoever holds the lock. A list that is no longer what the row was made from
	ends the zip as a shut gate does, and the set is made again from the list as it is then (TSVZed._setAlone).

	(One C call is one step only under the interpreter's global lock: a Python running without it is not supported, _warnNoGil.)"""
	__slots__ = ('gate', 'mark')  # gate: the open gate, None while it is shut; mark: what each gate not yet shut looks for in it

	def __init__(self):
		self.gate, self.mark = None, []

	def __enter__(self):
		super().__enter__()
		next(zip(*self.shutting()), None)  # (one call: nothing comes between the gate's two halves)
		return True

	def open(self):
		"""A new gate, once another thread's section under way, if one is, has ended. It is for every change; in a section of
		this thread's own, for the caller alone. One C call too, so that a Ctrl-C leaves nothing held."""
		mine = object()
		gate = itertools.takewhile(self.mark.count, itertools.repeat(mine))  # (an item for as long as mark holds ``mine``)
		shared = None if self._is_owned() else gate
		next(zip(iter(self.acquire, None), map(self.mark.append, (mine,)), itertools.starmap(setattr, ((self, 'gate', shared),)),
				 iter(self.release, 0)))
		return gate

	def shutting(self):
		"""The steps of a change that shut every gate."""
		return itertools.starmap(setattr, ((self, 'gate', None),)), iter(self.mark.clear, 0)


def _waited(flag, timeout):
	"""``flag.wait(timeout)`` (a _Flag): a thread's wait for the store's writer thread, which its callers make in steps
	of ``timeout``, 0.1 s: a Ctrl-C stops a lock's wait only on POSIX, and a tenth of a second is too short for a person
	to notice. (It is only ``flag.wait``, kept as the one place the tests stop a wait.)"""
	return flag.wait(timeout)


#: Seconds the exit gives the writer threads of the stores that have nothing to write to end, all together (_giveAMoment). A thread that ends while the interpreter
#: does can free what OpenSSL holds for it beside OpenSSL's own clean-up, and the program ends by SIGABRT once its work is done: about 1 run in
#: 3,600 beside another program's appends (5.31, Python 3.11). The thread needs as long as the read it is in: under 1 ms to follow an append to a
#: .tsv file, about 0.1 s for a whole read of 20,000 rows (a busy machine). A thread that waits for another program's lock holds the end up by all
#: of it, which is still an end at once.
_LET_GO_WAIT = 0.2


def _giveAMoment(stores):
	"""Wait until the writer threads of those of ``stores`` that the exit has let go of have ended, _LET_GO_WAIT at most for all of them: each has been told to end,
	so they do side by side (one wait after another, 50 stores beside held locks took 10 s to end)."""
	by = time.monotonic() + _LET_GO_WAIT
	for store in stores:
		if isinstance(store, TSVZed) and store._letGo and store._workerPid == os.getpid():  # (a forked child has no such thread)
			_waited(store._workerDone, max(by - time.monotonic(), 0))


#: Every TSVZed and TSVZedLite not yet stopped, by id(): _stopLiveStores stops them at exit. Weak: a store
#: stopped (its writer thread ended) and dropped is freed.
_LIVE_STORES = weakref.WeakValueDictionary()
#: Every TSVZed, a closed one too, for _sayNotWritten. Weak, as _LIVE_STORES.
_STORES = weakref.WeakValueDictionary()


def _storesAfterFork():
	"""In a child that fork() made, before any of its code runs: the in-process and file locks it inherits
	(_locksAfterFork), each live store (_afterFork), and each TSVZClient (TSVZClient._afterFork, 5.18)."""
	_locksAfterFork()
	for store in list(_LIVE_STORES.values()):
		store._afterFork()
	for client in list(_CLIENTS.values()):
		client._afterFork()


if hasattr(os, 'register_at_fork'):  # Python 3.7+
	os.register_at_fork(after_in_child=_storesAfterFork)
elif hasattr(threading, '_after_fork'):
	# Python 3.6 has no os.register_at_fork, but os.fork() runs threading._after_fork() in the child (PyOS_AfterFork), once
	# the process has started a thread (3.6 sets its threads up at the first thread start: before that, os.fork() does
	# not call it): the hook goes there (the user's pick, 2026-11-10). 3.6 is frozen, so this private name cannot change
	# under it. A library that later replaces it without calling it turns this off: such a child writes nothing at its
	# close and exit, and says so (TSVZed._commitsAtClose).
	_threadingAfterFork = threading._after_fork

	def _afterFork36():
		try:
			_threadingAfterFork()
		finally:
			_storesAfterFork()
	threading._after_fork = _afterFork36
	# A program that has started no thread yet is reached too (5.18: a served TSVZClient in such a program shared its
	# parent's connection in the child; a TSVZed starts its writer thread, a client with no handler its engine's): start
	# one that does nothing, and wait for it.
	_firstThread36 = threading.Thread(target=lambda: None, name='tsvz-fork-hook-36')  # (named: a program's own first
	# thread keeps the name Thread-1)
	try:
		_firstThread36.start()
		_firstThread36.join()
	except RuntimeError:
		# (no thread can start here, at a thread or memory limit: the import goes on; 3.6 sets its threads up at the
		# attempt, so the hook runs all the same)
		pass


_exitArmed = False  # _stopLiveStores reached its inner try: from there on it takes a first Ctrl-C as the first


def _stopLiveStores(interrupted=False, cut=None, abandoned=True):
	"""At exit, stop every store still running (_atExit: a TSVZed's last rewrite and appends), letting a write in
	progress finish. A first Ctrl-C anywhere before every store is stopped keeps waiting for what is under way, and says
	so; a second abandons it. One in the last step (_closeStreamsToDaemons, which waits up to _DAEMON_PRINT_WAIT for a
	writer thread's print) comes after every row is written, and ends the exit with a traceback. The locals are default
	arguments, so nothing runs before the try (atexit calls it with none); a first Ctrl-C before its inner try leaves
	_exitArmed unset, and _stopLiveStoresAgain, which atexit runs next, stops the stores (5.15)."""
	global _exitArmed
	try:
		while True:  # (once more after a first Ctrl-C, through the stores still live: a stopped one has left _LIVE_STORES)
			try:
				_exitArmed = True
				stores = list(_LIVE_STORES.values())
				for store in reversed(stores):  # the last made first, as atexit runs its own
					if store is cut and isinstance(store, TSVZed) and store._workerRuns():
						# (the store whose stop the first Ctrl-C cut: what is queued and under way, finished. One with no writer thread, a
						# TSVZedLite or a forked child's, is stopped anew, 5.29)
						store._finish()
					else:
						cut = store
						store._atExit()
				_giveAMoment(stores)  # (a Ctrl-C here ends it: no store is left to go through)
				abandoned = False
				return
			except (KeyboardInterrupt, SystemExit):  # (SystemExit: a SIGTERM whose handler ends the program as usual, sys.exit(), 5.29)
				if interrupted:
					raise
				interrupted = True
				if cut is not None and id(cut) in _LIVE_STORES:
					eprint(f"TSVZ: the write to {cut._fileName} is being finished; Ctrl-C again to abandon it")
				elif _LIVE_STORES:
					eprint("TSVZ: the writes still to make are being finished; Ctrl-C again to abandon them")
	finally:
		if abandoned and _exitArmed:  # (a second Ctrl-C, or an error; unarmed, _stopLiveStoresAgain follows)
			for store in list(_LIVE_STORES.values()):
				store._letGo = True  # abandoned: no writer thread starts a write the interpreter's end would cut short
		if _exitArmed:
			# (after the stores: what a last write of theirs reports is still printed; an abandon ends the program at once, so the
			# door shuts without waiting for a print under way)
			_closeStreamsToDaemons(0 if abandoned else None)


def _stopLiveStoresAgain():
	"""Runs at exit right after _stopLiveStores (atexit runs the last registered first, and goes on to the next callback
	after one that raised). When a first Ctrl-C came before that one's inner try, the stores are stopped here, as after
	a first Ctrl-C; a second abandons them. CPython takes a signal at a function's first instruction (RESUME, 3.11+),
	before any try is set up, and 3.6 at the two set-up steps after the outer try's: a first Ctrl-C there skipped the
	whole stop, the queued rows were not written, and nothing stopped the writer threads."""
	if not _exitArmed:
		if _LIVE_STORES:
			eprint("TSVZ: the writes still to make are being finished; Ctrl-C again to abandon them")
		_stopLiveStores(True)


def _sayNotWritten():
	"""Runs at exit once the stores are stopped: each closed one says what waits in its queue (stopAppendThread). __del__
	alone says nothing for a store a daemon thread keeps to the interpreter's end, nor on 3.6 with stderr in a pipe."""
	for store in list(_STORES.values()):
		if store._closed and not store._letGo:
			store.stopAppendThread()  # (not close(), which a subclass may have made its own, to run once)


atexit.register(_sayNotWritten)
atexit.register(_stopLiveStoresAgain)
atexit.register(_stopLiveStores)


# create a tsv class that functions like a ordered dictionary but will update the file when modified
class _TSVZedLoad(OrderedDict):
	"""What ``TSVZed.reload()`` reads a legacy file into, apart from the live store (_readFrom).

	Its rows are shaped as ``TSVZed.__setitem__`` shapes them in memory only (keys and cells right-stripped,
	the column count and the defaults applied), with a column count and defaults of its own. ``dirty`` tells
	that the file holds a key twice (two rows, equal or not, or a row and its deletion).
	"""

	def __init__(self, owner, columns, defaults):
		super().__init__()
		self.owner = owner
		self.columns = columns
		self.defaults = defaults
		self.dirty = False

	def _change(self, key, value):
		"""``(key, row)``, the change a row read for ``key`` makes: its row as __setitem__ shapes it, None for a
		delete; None when it changes no key (an empty key, a row strict refuses, the defaults line: applied here)."""
		key = str(key).rstrip()
		if not key:
			return None
		shaped = self.owner._shapeRow(key, value, self.columns, self.defaults, load=True)
		if shaped is None:
			return None
		value, columns = shaped
		# (a read hands a lone key over only as a row, in a 1-column file; it deletes through __delitem__)
		self.columns = columns
		if key == DEFAULTS_INDICATOR_KEY:
			self.defaults[:] = value
			return None
		return key, value

	def __setitem__(self, key, value):
		change = self._change(key, value)
		if change is None:
			return
		key, value = change
		if value is None:
			OrderedDict.pop(self, key, None)
			return
		if OrderedDict.__contains__(self, key):
			self.dirty = True
		OrderedDict.__setitem__(self, key, value)

	def __contains__(self, key):
		key = str(key)
		return OrderedDict.__contains__(self, key) or OrderedDict.__contains__(self, key.rstrip())

	def __delitem__(self, key):
		key = str(key)
		OrderedDict.__delitem__(self, key if OrderedDict.__contains__(self, key) else key.rstrip())
		self.dirty = True  # the file holds the key twice: its row, and this deletion

	def replay(self, rows):
		"""Apply rows queued for the file, as reading them back will: a row whose values are all empty deletes."""
		for row in rows:
			key = row[0]
			if isinstance(row, _DropKey):
				OrderedDict.pop(self, key, None)
			elif key == DEFAULTS_INDICATOR_KEY:
				self.defaults[:] = row if any(row[1:]) else [DEFAULTS_INDICATOR_KEY]
			elif any(row[1:]) or (len(row) == 1 and self.columns == 1):
				self[key] = row
			else:
				OrderedDict.pop(self, key, None)


class _TSVZedDiff(_TSVZedLoad):
	"""What a compacting ``TSVZed`` rewrite reads its compacted lines into (_readLines): no rows, only whether
	each key the lines leave live reads as memory holds it (``flags[key]`` True or False, _readsAs) or is dead in them (None).
	Memory is looked up without _memLock (a read of one key): a row replaced meanwhile shows as a difference, and is
	written, which is harmless."""

	def __init__(self, owner, columns, defaults):
		super().__init__(owner, columns, defaults)
		self.flags = {}

	def __setitem__(self, key, value):
		change = self._change(key, value)
		if change is not None:
			key, row = change
			self.flags[key] = self._readsAs(row, dict.get(self.owner, key))

	def _readsAs(self, row, held):
		"""True when ``held``, memory's row, written again would read no otherwise than ``row``, as read: the same cells,
		less the empty ones at their end; past them, only what a read pads a row with (empty, or the defaults in effect
		here: memory read it at another column count or with other defaults)."""
		if row == held:
			return True
		if held is None:
			return False
		held = _trimmedCells(held)
		count = len(held)
		defaults = self.defaults
		return row[:count] == held and all(not cell or (count + i < len(defaults) and cell == defaults[count + i])
										   for i, cell in enumerate(row[count:]))

	def __contains__(self, key):
		return True  # (every deletion is noted)

	def __delitem__(self, key):
		self.flags[str(key).rstrip()] = None


class _TSVZedMerge(_TSVZedLoad):
	"""What ``TSVZed._applyAppended`` reads the rows another process appended into, apart from the live store: the
	last change of each key, to apply to memory after, as ``(row, readded)``: its row shaped as a read shapes it
	(None for a delete), and whether a delete came before that row. A read moves a key deleted and set again to
	the end, and keeps the place of one only set: the keys are in the order such a read leaves the ones it adds.
	"""

	def __setitem__(self, key, value):
		change = self._change(key, value)
		if change is not None:
			self._note(*change)

	def _note(self, key, row):
		last = OrderedDict.get(self, key)
		if last is not None and last[0] is not None:
			self.dirty = True  # (as in a load: the file holds the key twice, though memory may not have held it)
		if row is None:
			OrderedDict.__setitem__(self, key, (None, False))
		elif last is not None and last[0] is None:  # set again after a delete: added again, at the end
			OrderedDict.__delitem__(self, key)
			OrderedDict.__setitem__(self, key, (row, True))
		else:
			OrderedDict.__setitem__(self, key, (row, last is not None and last[1]))

	def __contains__(self, key):
		return True  # a delete of a key memory holds: _processLine deletes only what it is told is there

	def __delitem__(self, key):
		self._note(str(key).rstrip(), None)


class TSVZed(OrderedDict):
	"""
	A thread-safe, file-backed ordered dictionary for managing TSV (Tab-Separated Values) files.
	TSVZed extends OrderedDict to provide automatic synchronization between an in-memory
	dictionary and a TSV file on disk. It supports concurrent file access, automatic
	persistence, and configurable sync strategies.
	Parameters
	----------
	fileName : str
		Path to the TSV file to be managed. A store opened by a relative one stays with its file after a later os.chdir() (5.20);
		give an absolute one if the program changes directory right after a change, or in another thread.
	teeLogger : object, optional
		Logger object with a teelog method for logging messages. If None, uses print.
	header : str, optional
		Column header line for the TSV file. Used for validation and file creation.
	createIfNotExist : bool, default=True
		If True, creates the file if it doesn't exist.
	verifyHeader : bool, default=True
		If True, verifies that the file header matches the provided header.
	rewrite_on_load : bool, default=False
		If True, rewrites (compacts) the file when loading, dirty or not (5.6). 5.5 turned the default off (3.39 to 5.4: on).
		The three automatic rewrites (rewrite_on_load, rewrite_on_exit, rewrite_interval) are to go: a later version will ignore them,
		and the first store that is given one says so (5.29). Call rewrite(force=True) instead: after the open, before close(), or now
		and then where ``dirty`` is True. (Copy a damaged compressed file first: the call drops what lies behind the damage, which they leave.)
	rewrite_on_exit : bool, default=False
		If True, rewrites the entire file when closing/exiting, dirty or not (5.6). In a child that fork() made it is False
		(5.17): the parent writes the file too, so the child's close and exit only append; call rewrite(force=True) there to have the
		child write the file whole.
	rewrite_interval : float, default=0
		Rewrites the file of a ``dirty`` store once nobody has written to it for this many seconds: never one that is written more
		often. 0: no such rewrite. In a child that fork() made it is 0 (5.17), as rewrite_on_exit is False.
	append_check_delay : float, default=0.01
		Time (in seconds) between the worker thread's looks: a row set is written to the file at the next one, and another
		process's change is read into memory there. A store with nothing to do (reading rows is not something to do) waits one part in
		6,000 of the time it has had nothing to do where that is longer, up to 10 delays and 0.1 s (5.20): at the default,
		longer from one minute on, and 0.1 s from ten. A program that needs another process's change now calls reload().
	monitor_external_changes : bool, default=True
		If True, monitors and detects external file modifications. In a child that fork() made it is True (5.16): the
		parent writes the file too.
	verbose : bool, default=False
		If True, prints detailed operation logs.
	encoding : str, default='utf8'
		Character encoding for reading/writing the file.
	delimiter : str, optional
		Field delimiter character. Auto-detected from filename if not specified.
	defaults : list or str, optional
		Default values for columns when values are missing.
	strict : bool, default=False
		If True, enforces strict validation of column counts and raises errors on mismatch.
	correctColumnNum : int, default=-1
		Kept for compatibility, and no longer the store's column count (5.5): that is the header's, the
		defaults' (two cells or more) or the first keyed line's, whatever this says, and rows are not
		padded to it or cut to it (5.4 padded them to a count above the file's width in a loose store and
		refused them in a strict one; a count below it cut rows in memory at the open and in the file at a rewrite, or in a
		strict store emptied the file). Pad rows yourself, or give defaults with that many cells counting the '#_defaults_#' key
		(['#_defaults_#', '', '', '', ''] for 5) or a header that line 1 holds.
	errors : str, default='strict'
		What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8
		file name (os.fsdecode). 'strict' raises a ValueError (TSVZEncodeError) naming it, from the
		call that gave the text (setting an item) or from the constructor (a header or defaults),
		before anything is stored or written. 'replace' writes '?' for it, as 3.39 did. A rewrite
		that meets such text (a row changed in place, or U+FFFD under a legacy encoding) leaves the
		file as it is: mapToFile() and hardMapToFile() raise the error, the rewrites TSVZed makes
		itself report it once.
	Attributes
	----------
	version : str
		Version of the TSVZed implementation.
	dirty : bool
		True once this store restates or deletes a key, once it reads a second line for a key in a .tsv-family file that is not
		damaged (another row, an equal one (5.27) or a deletion), and after some failed writes. A new row does not set it, nor do
		comments and deletions of a key that is not there, which a rewrite drops too. A rewrite keeps two lines of a key where their cell
		counts differ, or where one is line 1 of a file with no header: a store that opens such a file is dirty again.
		rewrite_interval writes only then. mapToFile(), hardMapToFile(), rewrite(force=True), rewrite_on_load and
		rewrite_on_exit always write (the last two not over damage no row went after: see _rewrite); nothing else
		rewrites the file, except to make a damaged or removed file again from memory and to compact a one-column file
		after a delete.
	deSynced : bool
		True if synchronization with the file has failed or external changes detected.
	memoryOnly : bool
		If True, changes are kept in memory only and not written to disk. Those made before it was set are written (5.29).
	appendQueue : deque
		Queue of lines waiting to be appended to the file.
	writeLock : threading.Lock
		Lock for ensuring thread-safe file operations.
	shutdownEvent : _Flag
		Set to stop the append worker thread: is_set(), set(), clear() and wait() as a threading.Event's (5.13: not a
		threading.Event, whose lock a Ctrl-C can leave held, see _Flag).
	appendThread : threading.Thread
		Background thread that handles asynchronous file appending.
	Methods
	-------
	load()
		Load or reload data from the TSV file.
	reload()
		Refresh data from the TSV file, discarding in-memory changes. Where the file (of a .tsvz store of several parts,
		the last one) cannot be read it raises, and memory stays. Unsafe after a failed rewrite
		(see Notes): it replaces memory, the only good copy then, with the damaged file, and warns.
	rewrite(force=False, reloadInternalFromFile=None)
		Follow another process's change; force=True then rewrites the entire file with current in-memory data, always
		(it returns False when it could not, and reports why, where mapToFile() raises a refusal). Unlike mapToFile(), it
		follows any change, so a row changed in place and not set can be lost.
	mapToFile()
		Write the whole file from memory, which first takes in the rows another process has appended (from 5.20); a key the
		program has changed keeps the program's row. Any other change of the file, and with monitor_external_changes=False
		appended rows too, is written over, with a warning.
	hardMapToFile()
		The same.
	clear()
		Take every row out of memory and the file. The header and the defaults in effect stay.
	clear_file()
		Empty the file to its header (a .tsvz file keeps its markers too): memory stays as it is. With no row in memory, the
		same as clear().
	commitAppendToFile()
		Write all queued append operations to the file.
	stopAppendThread()
		Stop the background append worker thread and perform final sync, as close() does. A set or delete made after this
		call is written by commitAppendToFile(), not by a second close() or the program's exit, which say so once.
	setDefaults(defaults)
		Set the default values of the columns. In a .tsv-family file they stay in memory, as those given as defaults= do, unless a line of
		the file sets defaults and the program may write it: then it gets lines for these in its place (5.25). A .tsvz file always gets one.
	getListView()
		Get a list representation of the data with headers.
	getResourceUsage(return_dict=False)
		Get current resource usage statistics.
	checkExternalChanges()
		Check if the file has been modified externally.
	close()
		Close the TSVZed object, stopping background threads and syncing data.
	Notes
	-----
	- Setting a row writes a line, unless memory holds an equal one. The list that ``t[key]`` gave the program is always written, as the
	  program may have changed it in place (5.26); a copy of it made after such a change is not. Where threads, or a thread and a signal
	  handler, change one list (a plain ``list``, as ``t[key]`` gives) and each sets it after its change, memory and the file have every
	  change (5.27).
	- The class uses a background thread to handle asynchronous file operations.
	- File locking is implemented for both POSIX and Windows systems.
	- Keys starting with '#' are treated as comments and not persisted to file.
	- The special key '#_defaults_#' is used to store column default values.
	- Supports compressed file formats through automatic detection.
	- Thread-safe for concurrent access from multiple threads.
	- A legacy file (.tsv, .csv, .nsv, .psv, compressed or not) is written by the store's background thread
	  only: rewrite(), mapToFile(), hardMapToFile(), commitAppendToFile(), clear(), reload() and close() hand
	  it the job and wait for it, so a KeyboardInterrupt stops the wait: a write the thread has begun is finished,
	  one it has not begun is taken back (its rows stay queued), and a load stops (5.15). At exit, a write in
	  progress is finished (a second Ctrl-C abandons it); a store with nothing to write is not waited for. A
	  .tsvz-family store's commitAppendToFile(), clear() and reload() are handed to it the same way (5.13; they
	  ran in the calling thread, whose Ctrl-C could leave writeLock held, and the writer thread waited for it).
	  After close() and in a child that fork() made there is no background thread: these run in the calling
	  thread, one at a time, and one a signal handler calls inside another is made once that one ends (5.17).
	- Its reads of a legacy file (the load, reload() and the background read) hold the file's READ lock, so
	  another process's rewrite under the file lock is waited out, never met part way; its appends take the
	  append lock (which, on Linux, readers do not wait for) and its rewrites the rewrite lock (_lockFile).
	- Another process's change to a legacy file that leaves the bytes this store knows it holds where they
	  were (the same file, size and SHA-256) is read from there on and applied to memory; any other change
	  reloads the file, with the queued rows replayed on it.
	- A rewrite of a legacy file that fails and leaves the file as it was (a full disk) is tried again, and the
	  file is followed as before (5.34). One that fails part way (an I/O error), one of a file that is not
	  compressed and had no last line end (it keeps the one that it got), a failed mapToFile() or
	  hardMapToFile(), or one that cannot make again a removed file, leaves the file counted as damaged and
	  memory the only good copy. Until a rewrite gets through, the file is not reloaded over memory (the
	  background writer still appends the rows set meanwhile, merged back as they are); the next rewrite
	  makes it again from memory. Another process's change made
	  meanwhile is merged into memory first when it can have been only appended: the file is the same one
	  (device and inode) and still begins with exactly the bytes the failed rewrite left (a file left empty
	  must then begin with this store's header); otherwise memory is kept and that change is overwritten,
	  with a warning. reload() is unsafe then: it replaces memory with the damaged file, as asked, and warns.
	Examples
	--------
	>>> with TSVZed('data.tsv', header='id\tname\tvalue') as tsv:
	...     tsv['key1'] = ['key1', 'John', '100']
	...     tsv['key2'] = ['key2', 'Jane', '200']
	...     print(tsv['key1'])
	['key1', 'John', '100']
	>>> tsv = TSVZed('data.tsv')
	>>> tsv['key3'] = 'key3\tBob\t300'
	>>> tsv.rewrite(force=True)  # compact the file: one line for each key
	True
	>>> tsv.close()
	"""
	_fileName, _activePath = _keptPath, _keptPart
	rewrite_on_load = _rewriteOption('rewrite_on_load', 'after the open')
	rewrite_on_exit = _rewriteOption('rewrite_on_exit', 'before close()')
	rewrite_interval = _rewriteOption('rewrite_interval', 'now and then where dirty is True')

	def __teePrintOrNot(self,message,level = 'info'):
		def write():
			try:
				if self.teeLogger:
					self.teeLogger.teelog(message,level)
				else:
					print(message,flush=True)
			except Exception:
				_printOrDrop(message,flush=True)
		_say(write, message)

	def getResourceUsage(self,return_dict = False):
		return get_resource_usage(return_dict = return_dict)

	def __init__ (self,fileName,teeLogger = None,header = '',createIfNotExist = True,verifyHeader = True,rewrite_on_load = False,
				  rewrite_on_exit = False,rewrite_interval = 0, append_check_delay = 0.01,monitor_external_changes = True,
				  verbose = False,encoding = 'utf8',delimiter = ...,defaults = None,strict = False,correctColumnNum = -1,errors = 'strict'):
		super().__init__()
		self._constructed = False  # setDefaults() writes a #_defaults_# marker only once this is True
		self._spec = _isSpecPath(fileName)
		self.version = version
		self.strict = strict
		self.externalFileUpdateTime = getFileUpdateTimeNs(fileName)
		self.lastUpdateTime = self.externalFileUpdateTime
		self._fileName = fileName
		self.teeLogger = teeLogger
		self.errors = _checkErrors(errors)
		_warnNoGil(teeLogger)
		if self._spec:
			reporter = _Reporter(fileName, teeLogger)
			self.delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
			reporter.flush()
		else:
			self.delimiter = get_delimiter(delimiter,file_name=fileName)
		self.encoding = encoding
		self._mismatchSaid = [None]  # the line 1 whose header mismatch the whole reads last said (_legacyReadHeader)
		self.setDefaults(defaults)
		self._constructorDefaults = list(self.defaults)
		self.header = _formatHeader(header,verbose = verbose,teeLogger = self.teeLogger,delimiter=self.delimiter)
		_checkRow(self.header, self.delimiter, self.encoding, self.errors, what='header')  # before a thread or a file exists
		self.correctColumnNum = correctColumnNum
		# A whole read of a legacy file starts from the column count and defaults the program gave (the last
		# setDefaults()'s), never from those a previous read ended with. Where no line of the file sets defaults, those in
		# effect are these, the same object (_readFrom); once a line does, or one is queued, ``defaults`` is another.
		self._givenColumns = correctColumnNum
		self._givenDefaults = list(self.defaults)
		self.createIfNotExist = createIfNotExist
		self.verifyHeader = verifyHeader
		if rewrite_on_load is ...:
			# (5.5: off by default; 3.39 to 5.4 rewrote a legacy file on load. Spec stores are never rewritten so.)
			rewrite_on_load = False
		self.rewrite_on_load = rewrite_on_load
		self.rewrite_on_exit = rewrite_on_exit
		self.rewrite_interval = rewrite_interval
		self.monitor_external_changes = monitor_external_changes
		if not monitor_external_changes:
			self.__teePrintOrNot(f"Warning: External changes monitoring disabled for {self._fileName}. Will overwrite external changes.",'warning')
		self.verbose = verbose
		if append_check_delay < 0:
			append_check_delay = 0.00001
			self.__teePrintOrNot('append_check_delay cannot be less than 0, setting it to 0.00001','error')
		self.append_check_delay = append_check_delay
		self.appendQueue = deque()
		self.dirty = False
		self.deSynced = False
		self.memoryOnly = False
		self.writeLock = threading.Lock()
		self._memLock = _StoreLock()  # a section of the writer thread's holds it; a change passes its gate (a set, a delete)
		self._failures = {}  # writes that fail, by kind: when each is tried again, see _failed()
		self._reported = {}  # and the failures of each kind reported since it last went through
		self.shutdownEvent = _Flag()
		if self._spec:
			self._specState = _SpecState(self.defaults)
			self._parts = []
			self._activePath = self._fileName
			self._dirMtimeNs = _dirMtimeNs(fileName)
			self._specTornAt = self._specTornWait = 0.0  # when a failed or torn read is made again (_specSync)
			self._specBusyUntil = 0.0  # while rows are always queued, no read of another process's change begins before (_specSync)
			self._specLoaded = False
		self._requests = deque()  # the jobs _call hands the writer thread
		self._wake = _Flag()  # set when one is handed: the thread does not wait out its tick
		self._workerDone = _Flag()  # set as the writer thread ends (_workerRuns)
		self._workerPid = os.getpid()
		began = False
		self.appendThread  = threading.Thread(target=self._appendWorker,daemon=True)
		try:  # (no call before it: a Ctrl-C there left a store with a thread that never began, whose end waited for it for ever)
			_STORES[id(self)] = _LIVE_STORES[id(self)] = self  # before load(): what it writes is finished at exit, whatever ends the program
			self.appendThread.start()
			began = True
			self.load()
		except BaseException:
			if not began:
				self._workerDone.set()  # (no thread can start, at a limit: none is waited for)
			# It did not load: nothing of it is written at exit. As at the exit, a write under way (rewrite_on_load) is waited for, and a load that
			# waits for another program's lock is not: a Ctrl-C ends that wait, and so does what a signal handler raises (a time limit's).
			self.rewrite_on_exit = False
			self._atExit()
			_giveAMoment([self])
			raise
		self._constructed = True

	def setDefaults(self,defaults):
		given, defaults = defaults, _normalizeDefaults(defaults, self.delimiter)
		_checkRow(defaults, self.delimiter, self.encoding, self.errors, what='defaults')
		if self._spec and self._constructed:
			# Spec rows are written sparse and read back under the file's
			# #_defaults_#, so new defaults are written as that marker.
			self._specSetMarker(DEFAULTS_INDICATOR_KEY, defaults)
			return
		if not self._constructed:  # (no lock exists yet)
			self._givenDefaults = list(defaults)
			self.defaults = defaults
			return
		lock = self._memLock
		gate = lock.gate or lock.open()  # (before the looks: _StoreLock)
		own, columns, rows = self.defaults is self._givenDefaults, self.correctColumnNum, []
		# (at one column no line could; and a program that may only read the file would keep lines that never land, and read it whole at every
		# change of it meanwhile)
		lined = not (own or columns <= 1 or self.memoryOnly) and os.access(self._fileName, os.W_OK)
		if lined and (given is self.defaults or _trimmedCells(defaults) != _trimmedCells(self.defaults)):
			# A line of the file sets those in effect, and would outlast these: a reset and a line for these go after it. (The store's own
			# list equals itself also where the program changed it in place, as in __setitem__.)
			rows = [[DEFAULTS_INDICATOR_KEY] + [''] * (columns - 1)] + ([_fitRow(defaults, columns)] if any(defaults[1:]) else [])
		if not next(zip(gate, self._setting('_givenDefaults', defaults if own else list(defaults)),  # (the defaults a whole read starts from)
						# with no line for them memory's defaults differ from the file's: another process's change is read whole
						self._setting('_readWhole', self._readWhole or not lined), self._setting('defaults', defaults),
						map(self.appendQueue.extend, (iter(rows),)), *lock.shutting()), None):
			return self._alone(TSVZed.setDefaults, given if given is self.defaults else defaults)
		if rows and self._idle:
			self._rouse()

	def load(self):
		self.reload()
		if self.rewrite_on_load and not self._spec:
			# It takes in a change another process made since the read. Over damage no row went after, only an explicit
			# call rewrites: the bytes past it hold rows no read reached.
			self.rewrite(force = not self._remake)
		return self

	def reload(self):
		if self._spec:
			return self._call(self._specReload)
		self._call(self._reload)
		self._accepted()  # memory is the file again: a refusal met later is reported again
		return self

	def _underWriteLock(self, work, *args):
		"""``work(*args)`` with writeLock held, as each write and read of the file runs (get_file_obj() holds it on until
		release_file_obj()). No ``with``: a signal handler's exception could land between that statement's take and its block
		(Python 3.14), and the lock was then held for ever where the store writes in the main thread (after close(), in a
		forked child). Here one C call takes the lock and records it (``took``), inside the try that lets go of it. Up to
		Python 3.9 it is a ``with``: a signal lands between any two steps there, and its exit has fewer than the finally."""
		if sys.version_info < (3, 10):
			with self.writeLock:
				return work(*args)
		lock, took = self.writeLock, []
		try:
			took.extend(map(lock.acquire, (True,)))
			return work(*args)
		finally:
			if took:
				lock.release()

	def _reload(self):
		"""reload() for a legacy file: memory becomes what the file holds (_readFrom), the file made first when it is
		missing and createIfNotExist. While a failed rewrite of this store's has left the file damaged, memory holds
		the only good copy: it is read all the same, as asked, with a warning."""
		def read():
			if self._damaged:
				self.__teePrintOrNot(f"Warning: reload() replaces memory with {self._fileName}, which is damaged and not yet "
									 f"made again from memory (a rewrite of this object's failed: a full disk, an I/O error, "
									 f"the file removed, damage another writer left); memory held the only good copy, and "
									 f"what it held beyond the file is dropped. Without reload(), the next rewrite makes the "
									 f"file again from memory",'warning')
			if self.verbose:
				self.__teePrintOrNot(f"Loading {self._fileName}")
			if _noFile(self._fileName) and not _verifyFileExistence(
					self._fileName, createIfNotExist=self.createIfNotExist, teeLogger=self.teeLogger, header=self.header,
					encoding=self.encoding, strict=self.strict, delimiter=self.delimiter, errors=self.errors):
				self._readFrom(None, True)  # missing and not made: empty, until a commit makes it
			else:
				with _readLock(self._fileName), _openToRead(self._fileName) as f:  # never held while _readLocked waits
					cut = self._readFrom(f, False)
				if cut:
					self._readLocked(lambda f: self._readFrom(f, True))
		self._underWriteLock(read)
		if self.verbose:
			self.__teePrintOrNot(f"Loaded {len(self)} records from {self._fileName}")
			self.__teePrintOrNot(f"correctColumnNum: {self.correctColumnNum}")
			self.__teePrintOrNot(f"TSVZed({self._fileName}) loaded")
		return True

	def _specReload(self):
		"""Load a spec store into memory (design §4); rows bypass __setitem__ so nothing is re-normalised.

		What is still queued is replayed on what was read, as a read once it is committed sees it: under
		writeLock no commit of this object's runs meanwhile, and under _memLock no set is half done.

		A read that failed (_specLoad) raises and leaves memory as it is, as a legacy store's does; the first one ends the open.
		"""
		if self.verbose:
			self.__teePrintOrNot(f"Loading {self._fileName}")
		reporter = _Reporter(self._fileName, self.teeLogger)
		reporter.stop = self._loadJob  # (reload()'s job: the read stops once its waiter left)

		def read():
			load = None
			dirMtime = _dirMtimeNs(self._fileName)  # before the read: a part created during it is a change
			try:
				if _specEnsureStore(self._fileName, self.createIfNotExist, self.header, self._constructorDefaults,
									self.strict, self.teeLogger, self.delimiter, self.errors):
					load = _specLoad(self._fileName, self.delimiter, header=self.header, verifyHeader=self.verifyHeader,
									 strict=self.strict, defaults=self._constructorDefaults, taskDic=OrderedDict(),
									 reporter=reporter, teeLogger=self.teeLogger, verbose=self.verbose, now=lambda: self._fileName)
				elif self._specLoaded and not os.path.isdir(os.path.dirname(self._fileName) or '.'):
					# No part is there, and the folder is not either (renamed, or gone with a mount above it): memory keeps its rows. (A file that alone
					# was removed is an empty store, and so is one right at a mount point whose mount is away.)
					self._specNoteSeen(None)  # (looked at again once a part is there)
					return dirMtime, False
				unreadable = reporter.incomplete()
				torn = reporter.has('torn')
			finally:
				reporter.flush()
			with self._memLock:
				width = -1
				if load is not None:
					_specReplayQueued(load, self.appendQueue, self.delimiter)
				self._replaceRows(load.data if load is not None else {})  # a live key never goes missing meanwhile
				if load is not None:
					self._specState = load.state
					self.defaults = list(load.state.defaults)
					self._parts, self._activePath = load.parts, load.active
					width = load.correctColumnNum
				if self.header and any(self.header) and self.verifyHeader:
					self.correctColumnNum = len(self.header)
				else:
					self.correctColumnNum = width
				if (load is not None and not load.state.sawDefaults and any(self._constructorDefaults[1:])
						and not self.memoryOnly and not unreadable):  # the store's own defaults may be in the unread part
					# Design §5.3: persist constructor defaults by appending, as 3.39 did by rewriting.
					self.appendQueue.append(_specFormatRecord(self._constructorDefaults, self.delimiter, marker=True))
					self._specState.sawDefaults = True
			# The active part as it was just before it was read (else as it is now): whatever is appended
			# after that, even before the read ends, is a change the next check sees.
			info = load.infos[-1] if load is not None and load.infos else None
			self._specNoteSeen(info.stamp if info is not None and info.stamp is not None else _specFileStamp(self._activePath))
			return dirMtime, torn
		dirMtime, torn = self._underWriteLock(read)
		if self.verbose:
			self.__teePrintOrNot(f"Loaded {len(self)} records from {self._fileName}")
		self.lastUpdateTime = self.externalFileUpdateTime
		# The store kept changing under every read: no part watched need change again for the next check to read it again
		# (spec §19.8).
		self._specTorn = torn
		self._specTornAt = 0.0
		self._specTornWait = 0.0  # a load that worked starts the waits over
		self._worked('sync')
		self._dirMtimeNs = dirMtime
		self._specLoaded = True
		return self

	def __missing__(self, key):
		# Spec §14.5: while #_return_defaults_when_missing_# is true a missing key
		# reads as the active defaults. Only t[key] reaches this; get / in /
		# setdefault / pop keep dict semantics.
		if self._spec and self._specState.returnDefaults:
			row = [key] + list(self.defaults[1:])
			if self.correctColumnNum > len(row):
				row += [''] * (self.correctColumnNum - len(row))
			return row
		raise KeyError(key)

	@property
	def dialect(self):
		"""'tsvz' for tsvz-spec-v1 files (.tsvz/.csvz/.nsvz/.psvz), 'tsv' for 3.39-format files."""
		return 'tsvz' if self._spec else 'tsv'

	def _specNoteSeen(self, stamp):
		"""Note ``stamp`` (``_specStamp``, or None) as the active part's that memory and the queue account for."""
		self._specSeen = stamp
		self.externalFileUpdateTime = stamp[2] if stamp else 0

	def _specSync(self, reloadInternalFromFile=None, commit=True):
		"""The part of 3.39's rewrite() that .tsvz keeps: reload after an external change. ``commit``: what is queued is
		appended first; else it stays queued, and the reload replays it on what it reads."""
		if not self.deSynced:
			return False
		if reloadInternalFromFile is None:
			reloadInternalFromFile = self.monitor_external_changes
		if reloadInternalFromFile:
			try:
				if commit:
					if not self._failing('append'):  # (else it stays queued: the store follows the file also where its writes fail)
						self.commitAppendToFile()
					if self.appendQueue and _specClock() < self._specBusyUntil:
						return False  # keep the queue in memory, retry next tick
				# Rows wait and no part of the store is there (its folder renamed or removed, so its writes fail): a read would find none, and take
				# every other row out of memory. 5.31 read nothing while writes failed.
				if self.appendQueue and _specFileStamp(self._activePath) is None and not _storeParts(self._fileName)[0]:
					return False
				start = _specClock()
				try:
					self.reload()
				finally:
					# Where rows come faster than the disk syncs, one is always queued: these reads then take a tenth of the time
					# at most. One of 100,000 rows takes 0.2 s, and at every change they took a whole core and held up a third of
					# the sets. A read that failed counts; one that waited for the lock holds the next off for a minute at most.
					self._specBusyUntil = _specClock() + min(9 * (_specClock() - start), 60.0)
			except Exception as e:
				self._failed('sync', f"Failed to reload {self._fileName} after an external change: {e}; keeping the in-memory state",
							 trace=False, retry=False)
				# A torn view, and a read that failed, are read again after a while, though nothing need have changed: 1 s,
				# doubling to a minute (not for each change read meanwhile).
				self._specTorn = self._specTorn or isinstance(e, (OSError, MemoryError)) and not isinstance(e, _MISSING)
				if self._specTorn and _specClock() >= self._specTornAt:
					self._specTornWait = min(max(1.0, self._specTornWait * 2), 60.0)
					self._specTornAt = _specClock() + self._specTornWait
				# Rows go to a part begun meanwhile (spec §17.7), never back to the named file, which a look that failed gives
				# alone. The change is marked as seen, so that it is not read again at every tick (the directory's time by
				# the next look at the parts, _specExternalChanged).
				path = self._fileName
				parts, active = _storeParts(path)
				if active != path:
					self._parts, self._activePath = parts, active
				self._specNoteSeen(_specFileStamp(self._activePath))
				self.deSynced = False
				return False
		self.deSynced = False
		return True

	def _specExternalChanged(self):
		"""True when another writer changed the active part or the set of parts, or the last load was torn or failed."""
		if self._specTorn and _specClock() >= self._specTornAt:
			return True
		if _specFileStamp(self._activePath) != self._specSeen:
			return True
		dirMtime = _dirMtimeNs(self._fileName)
		if dirMtime != self._dirMtimeNs:
			reporter = _Reporter(self._fileName)  # (never flushed)
			parts = _storeParts(self._fileName, reporter)[0]
			if not reporter.failed:  # (else it is listed again at the next check)
				self._dirMtimeNs = dirMtime
				return parts != self._parts
		return False

	def _checkWritable(self, cells, what='row'):
		"""Raise ``TSVZEncodeError`` now when ``cells`` could not be written: a row is refused before memory, the queue or the file change."""
		if not self.memoryOnly and _mayRaise(self.errors):  # (as _checkRow, a call less for every set)
			_encodeRow(cells, self.delimiter, self.encoding, self.errors, self.header, what)

	def __setitem__(self,key,value,given=None,seen=None):
		"""``t[key] = value``: a row equal to the one memory holds is not written again, but for that very list, which ``t[key]`` gave
		the program: it equals itself also where the program changed it in place, and only a write tells the file (5.26). Memory goes on
		holding that list, so a later change in it is still one of memory's; the line queued is a copy, and says what was set.

		The row is made from ``seen``, a copy of the program's list, and set only while the list still holds that: one that another
		thread or a signal handler changed meanwhile is looked at again. Else the older copy would go over the row that the other had
		set since, in memory and in the file (5.27).
		``given``, ``seen``: of a set made again (_setAlone), where ``value`` is ``seen`` as text; it returns True to be made once more."""
		if self._spec:
			return self._specSetItem(key, value, given, seen)
		key = str(key).rstrip()
		if not key:
			self.__teePrintOrNot('Key cannot be empty','error')
			return
		isDefaults = key == DEFAULTS_INDICATOR_KEY
		written = (isDefaults or not key.startswith('#')) and not self.memoryOnly  # (another '#' key is memory only)
		lock = self._memLock
		gate = lock.gate or lock.open()  # (before the looks: _StoreLock)
		again = given is not None
		if not again:
			given = value if type(value) is list or isinstance(value, str) else tuple(value)  # (an iterator is read once)
			value = seen = given[:]
		columns = self.correctColumnNum
		shaped = self._shapeRow(key, value, columns, self.defaults)
		if shaped is None:
			return
		row, newColumnNum = shaped
		if isDefaults and len(row) > 1 and any(row[1:]) and len(row) < len(self.defaults):
			# R4, as a reader takes this line: a cell it lacks is the one before it
			row = row + self.defaults[len(row):]
		empty = written and len(row) > 1 and not isDefaults and not any(row[1:])
		if empty or (columns != 1 and len(row) == 1):
			# a lone key (no following values) means delete the key, per the
			# TSVZ spec. del is a no-op when the key is absent (tolerated).
			if empty:
				# L2: on disk this row is a delete; make memory agree with the file.
				_warnOnce(self, 'empty-row', self._fileName,
						  f'in .tsv files a row whose values are all empty is a delete; deleted {key!r} (use .tsvz to store empty rows)',
						  self.teeLogger)
			del self[key]
			# (a list that another thread had emptied to fill it again: a row, which that thread may have set before this delete)
			return None if seen == given else again or self._setAlone(key, given)
		if written:
			# What is written is what is checked: the row as cut to the column count and filled with the defaults,
			# and before memory, the queue or the column count change.
			self._checkWritable(row, 'defaults' if isDefaults else 'row')
		if isDefaults:
			change = self._setting('defaults', row)
		else:
			held, kept = dict.get(self, key, _NO_ROW), row
			if held is not _NO_ROW:
				if held == row:
					if held is not given:
						if self.verbose:
							self.__teePrintOrNot(f"Key {key} already exists with the same value")
						return
					kept = held
				self._dirty = True
			change = itertools.starmap(OrderedDict.__setitem__, ((self, key, kept),))
		same = filter(seen.__eq__, (given,))  # (before the gate: a cell's __eq__ can be the program's code)
		steps = (same, gate, change, map(self.appendQueue.append, (row,))) if written else (same, gate, change)
		if isDefaults or (newColumnNum != columns and not key.startswith('#')):  # (another '#' key says nothing of the file's rows)
			steps += (self._setting('correctColumnNum', newColumnNum),) + lock.shutting()
		if not next(zip(*steps), None):
			return again or self._setAlone(key, given)
		if self._idle:
			self._rouse()
		self.lastUpdateTime = get_time_ns()
		if self.verbose:
			self.__teePrintOrNot(f"{'Defaults' if isDefaults else 'Key ' + key} set to {row}" + ('' if written else ' in memory only'))

	def _setAlone(self, key, given):
		"""The set of ``given``, the program's value, whose one call gave None: made again in a section of this thread's own (_alone)
		until the list is as it was looked at. From text, made before the section: a cell's __str__ is the program's code, which may
		wait for a thread that waits for the store's lock. A cell that is still in the list is not asked again, so that a slow one does
		not keep the set behind a thread that goes on changing the list, nor one whose __str__ changes it. (The set still waits, for as long as
		that thread goes on, where the thread gets to run in every try: a row so wide that a try outlasts the 5 ms that the interpreter gives a
		thread, some 100,000 cells (30,000 ended), or, with verbose=True, a row that the store corrects and reports to a slow logger.)"""
		seen, texts = (), ()
		while True:
			known, now = dict(zip(map(id, seen), texts)), given[:]  # (id: ``seen`` still holds the cells)
			texts = now if isinstance(now, str) else [known[id(s)] if id(s) in known else str(s) if s or s == 0 else '' for s in now]
			seen = now
			if not self._alone(TSVZed.__setitem__, key, texts, given, seen):
				return

	def _setting(self, name, value):
		"""A step of a change (_StoreLock): the store's attribute ``name`` set to ``value``."""
		return itertools.starmap(setattr, ((self, name, value),))

	def _alone(self, change, *args):
		"""``change(self, *args)``, a change whose one call gave None (_StoreLock), or one that takes long to make ready, in a
		section of this thread's own."""
		lock = self._memLock
		try:
			with lock:
				return change(self, *args)
		finally:
			lock.letGo()  # (a hold a Ctrl-C left there)

	def _take(self, key, end=None):
		"""Delete ``key``, a key as memory names it, and queue its deletion: its row, or _NO_ROW when memory holds none.
		``end``: popitem()'s way through the keys; _NO_ROW too when ``key`` is no longer the first it gives, or may not be."""
		lock = self._memLock
		gate = lock.gate or lock.open()
		row = dict.get(self, key, _NO_ROW)
		if row is _NO_ROW:
			return row
		if end is not None:
			gate = zip(gate, filter(functools.partial(operator.is_, key), map(next, map(end, (self,)))))
		# (the row that goes: a set since the look can have changed it)
		steps = gate, itertools.starmap(dict.get, ((self, key),)), itertools.starmap(OrderedDict.__delitem__, ((self, key),))
		if not self.memoryOnly and (self._spec or not key.startswith('#')):  # (a legacy '#' key is memory only)
			# (a key read under a legacy encoding= can hold U+FFFD, which that encoding may lack: the delete is refused,
			# not written as the tombstone of another key)
			self._checkWritable([key])
			steps += (map(self.appendQueue.append, (self._deletion(key, row),)),)
		try:
			took = next(zip(*steps), None)
		except KeyError:
			return _NO_ROW  # (it went since the look: nothing was changed or queued)
		if not took:
			return _NO_ROW if end is not None else self._alone(TSVZed._take, key)
		if self._idle:
			self._rouse()
		self.lastUpdateTime = get_time_ns()
		return took[1]

	def _shapeRow(self, key, value, columns, defaults, load=False):
		"""The row ``__setitem__`` keeps for ``key`` (stripped, not empty) and the column count after it; None when strict refuses it.

		A row of the key alone, while ``columns`` is not 1, is a delete; it is returned as it is. What reload()
		reads into shapes its rows with ``load=True``, with its own column count and defaults: a row a read hands over,
		which the read fitted (padded, never cut) and checked, so it is only right-stripped; a cell the strip empties
		(whitespace only) takes the default for it, as 5.4 filled it, and a cell the read left empty stays so.
		"""
		if isinstance(value,str):
			value = value.split(self.delimiter)
		# sanitize the value
		emptied = [bool(s) and not str(s).rstrip() for s in value] if load else None
		value = _textCells(value)
		# the first field in value should be the key
		# add it if it is not there
		if not value or value[0] != key:
			value = [key]+value
			if load:
				emptied.insert(0, False)
		if load:
			if defaults and len(defaults) > 1:
				for i in range(1, min(len(value), len(defaults))):
					if emptied[i] and defaults[i]:
						value[i] = defaults[i]
			return value, (columns if columns > 0 else len(value))
		# (a program whose header is one column, on a file another program widened, sets a lone key for a row: padded, it is
		# a row of no value, which the caller warns of and deletes, rather than a delete that says nothing)
		if columns != 1 and len(value) == 1 and not (self._followedWidening and len(self.header) == 1):
			return value, columns
		# verify the value has the correct number of columns
		if columns > 0:
			if len(value) > columns:
				value = _fitRow(value, columns)  # (its empty cells past the column count go; never a non-empty one)
			if len(value) != columns:
				# (5.5: strict refuses only a narrower row; a wider one is kept. A store that followed another program's
				# widening of its header is on the old header: its rows are narrower than the file's, and are padded)
				if self.strict and len(value) < columns and not self._followedWidening:
					self.__teePrintOrNot(f"Value {value} does not have the correct number of columns: {columns}. Refuse adding key...",'error')
					return None
				elif self.verbose:
					self.__teePrintOrNot(f"Value {value} does not have the correct number of columns: {columns}, correcting...",'warning')
				value = _fitRow(value, columns)  # (padded; a wider row is written whole)
		else:
			columns = len(value)  # taken by __setitem__ once the row is known to be writable
		if defaults and len(defaults) > 1:
			for i in range(1,len(value)):
				if not value[i] and i < len(defaults) and defaults[i]:
					value[i] = defaults[i]
					if self.verbose:
						self.__teePrintOrNot(f"    Replacing empty value at {i} with default: {defaults[i]}")
		return value, columns

	def _nameKey(self, key):
		"""The key a requested ``key`` names: the live key equal to it, else the one of _keyNames."""
		key = str(key)
		return key if OrderedDict.__contains__(self, key) else self._keyToSet(key)

	def _keyToSet(self, key):
		"""The one of _keyNames that ``key`` names here (_setCells); never a live key a reader would strip (.tsvz, §9.6)."""
		if not self._spec:
			# A loose store right-strips every key it reads or sets, so what a reader makes of this one is never live where it
			# differs from this (but for a reserved token or a leading NUL): no look for it, which made a lookup 12 to 19 times slower.
			return key.rstrip()
		return _namedKey(_keyNames(key, self.delimiter, self._specState.strip), dict.keys(self))

	def __getitem__(self, key):
		key = str(key)
		row = dict.get(self, key, _NO_ROW)  # one probe for the usual hit
		return row if row is not _NO_ROW else OrderedDict.__getitem__(self, self._nameKey(key) if self._spec else key.rstrip())

	# A loose store's lookups below strip the key themselves, _keyToSet's rule without its call: a lookup by a key that ends
	# in whitespace then costs what 5.19's did (0.3 µs; with the call, 0.43).

	def __contains__(self, key):
		# OrderedDict.setdefault asks this before it reads or writes, so it names keys as t[key] does.
		key = str(key)
		if not self._spec:
			return dict.__contains__(self, key) or dict.__contains__(self, key.rstrip())
		return dict.__contains__(self, key) or (not _plainKey(key) and dict.__contains__(self, self._keyToSet(key)))

	def get(self, key, default=None):
		key = str(key)
		row = dict.get(self, key, _NO_ROW)
		if row is _NO_ROW:
			if not self._spec:
				row = dict.get(self, key.rstrip(), _NO_ROW)
			elif not _plainKey(key):
				row = dict.get(self, self._keyToSet(key), _NO_ROW)
		return default if row is _NO_ROW else row


	def __delitem__(self,key):
		if self._spec:
			return self._specDelItem(key)
		key = self._nameKey(key)
		if key == DEFAULTS_INDICATOR_KEY:
			lock = self._memLock
			steps = (lock.gate or lock.open(), self._setting('defaults', [DEFAULTS_INDICATOR_KEY])) + lock.shutting()
			if not self.memoryOnly and self.correctColumnNum > 0:  # (before the first row there is none to reset, and the line would make the file one
				# column wide, 5.29)
				steps += (map(self.appendQueue.append, (self._deletion(key),)),)
			if not next(zip(*steps), None):
				return self._alone(TSVZed.__delitem__, key)
			if self._idle:
				self._rouse()
			if self.verbose:
				self.__teePrintOrNot("Defaults cleared")
			return
		# delete the key from the dictionary and update the file
		found = self._take(key) is not _NO_ROW
		if self.verbose:
			self.__teePrintOrNot(f"Key {key} deleted" if found else f"Key {key} not found")

	def _oneColumn(self, row):
		"""True when a deletion line of the legacy row ``row`` would be the key alone and read as a row: the store has one
		column, or none yet while memory holds a one-cell row."""
		return self.correctColumnNum == 1 or (self.correctColumnNum == -1 and (
			len(row) == 1 or any(len(value) == 1 for value in tuple(OrderedDict.values(self)))))

	def _deletion(self, key, row=None):
		"""The line that deletes ``key`` (its row ``row``; None for the defaults line's), for its caller to queue: a deletion
		line or, in a legacy store where that would read as a row, a drop item (_DropKey)."""
		self.dirty = True
		if self._spec:
			# Spec §9.2: a tombstone is the lone key, never padded. One queue item, so it is committed whole.
			return _specTombstoneLines(key, self.delimiter, self._specState.strip)
		if self.correctColumnNum <= 1 and row is not None and self._oneColumn(row):
			return _DropKey([key])
		# The key followed by empty values: on read a row whose values are all empty deletes the key (see _processLine).
		# Fillers MUST be empty strings ('') -- using the delimiter character here would be sanitized to '<sep>' and read
		# back as a non-empty value, resurrecting the deleted key.
		return [key] + [''] * (self.correctColumnNum - 1)

	def _specSetItem(self, key, value, given, seen):
		"""__setitem__ for .tsvz (design §5.2): write the given cells, keep the padded row in memory."""
		again, name = given is not None, str(key)
		if not again:
			given = value if type(value) is list or isinstance(value, str) else tuple(value)
			value = seen = given[:]
		lock = self._memLock
		gate = lock.gate or lock.open()  # (before the looks: _StoreLock)
		key, cells = _setCells(name, value, self.delimiter, self._keyToSet, self._specState.strip)
		if not key:
			self.__teePrintOrNot('Key cannot be empty','error')
			return
		if _MARKER_RE.match(key):
			self._specSetMarker(key, cells)
			return
		if len(cells) == 1:
			del self[key]
			return None if seen == given else again or self._setAlone(name, given)  # (as in __setitem__)
		self._checkWritable(cells)
		columns = self.correctColumnNum
		if self.strict and columns > 0 and len(cells) != columns:
			self.__teePrintOrNot(f"Value {cells} does not have the correct number of columns: {columns}. Refuse adding key...",'error')
			return
		row, record = list(cells), _specFormatRecord(cells, self.delimiter)
		if self._specState.fillEmpty:
			_specFill(row, self.defaults)  # (as a reader fills it: written, a default would lose the blanks at its end)
		width = _specPadRow(row, self._specState, columns if columns > 0 else -1)
		held = dict.get(self, key, _NO_ROW)
		if held is not _NO_ROW:
			if held == row:
				if held is not given:
					return
				row = held  # (memory goes on holding the program's list: __setitem__)
			self._dirty = True
		steps = (filter(seen.__eq__, (given,)), gate, itertools.starmap(OrderedDict.__setitem__, ((self, key, row),)),
				 map(self.appendQueue.append, (record,)))
		if self.memoryOnly:
			steps = steps[:3]
		if width != columns:
			steps += (self._setting('correctColumnNum', width),) + lock.shutting()
		if not next(zip(*steps), None):
			return again or self._setAlone(name, given)
		if self._idle:
			self._rouse()
		self.lastUpdateTime = get_time_ns()

	def _specSetMarker(self, key, value):
		"""Write a reserved-key marker (design §5.2 e); official markers also update the reader state."""
		self._checkWritable(value, 'defaults' if key == DEFAULTS_INDICATOR_KEY else 'row')
		keyLower = key.lower()
		lock = self._memLock
		steps = (lock.gate or lock.open(),)
		reporter = _Reporter(self._fileName, self.teeLogger)
		if keyLower in _SPEC_MARKER_KEYS:
			state = _SpecState()
			state.__dict__.update(self._specState.__dict__)  # (applied to a copy, which takes the store's place for it in the one call)
			if not _specApplyMarker(state, keyLower, value[1:], reporter, None):
				reporter.flush()
				return
			steps += (self._setting('_specState', state), self._setting('defaults', list(state.defaults))) + lock.shutting()
		if not self.memoryOnly:
			steps += (map(self.appendQueue.append, (_specFormatRecord(value, self.delimiter, marker=True),)),)
		if not next(zip(*steps), None):
			return self._alone(TSVZed._specSetMarker, key, value)
		if self._idle:
			self._rouse()
		reporter.flush()
		if self.verbose:
			self.__teePrintOrNot(f"Marker {key} set to {value[1:]}")
		self.lastUpdateTime = get_time_ns()

	def _specDelItem(self, key):
		key = self._nameKey(key)
		if _MARKER_RE.match(key):
			# A lone marker key resets that marker (spec §12.1).
			self._specSetMarker(key, [key])
			return
		if self._take(key) is _NO_ROW and self.verbose:
			self.__teePrintOrNot(f"Key {key} not found")

	def _specCommit(self):
		"""Append the queued records to the active part (design §5.4).

		Records stay queued until the write succeeds; a failure is reported once, and the worker waits
		before it tries again (_failed). Nothing raised here may reach the worker.
		"""
		# (nothing queued, or the exit let go of the store: no write starts that the interpreter's end could cut)
		if not self.appendQueue or not self._startWrite():
			return self
		try:
			self._underWriteLock(self._specCommitLocked)
			return self
		finally:
			self._endWrite()

	def _specCommitLocked(self, items=None):
		"""Append ``items``, the queue's first len(items) records (None: the whole queue), to the active part; the caller
		holds self.writeLock (a non-reentrant lock). True when they are on disk, or there were none.

		They stay queued until they are on disk, as a loose store's rows do (5.15): a Ctrl-C anywhere here (after close()
		or in a forked child this runs in the caller's thread) drops none, where 5.14 took them out first and lost them;
		one after the write and before they leave the queue has them written again by the next commit (the last copy
		wins). The first len(items) are those listed: whatever else takes from the queue holds writeLock (a reload's
		replay, a clear), and a set only appends."""
		if items is None and not self.appendQueue:
			return True  # (nothing queued; a row queued meanwhile waits for the next commit)
		if items is None:
			items = _listed(self.appendQueue)  # (in one step: a set only appends)
		if not items:
			return True
		reporter = _Reporter(self._fileName, self.teeLogger)
		part = self._activePath
		try:
			payload = _encodeText(''.join(item + '\n' for item in items), 'utf-8', self.errors)  # checked when set
			# The exit abandoned the store while this waited for the lock: nothing is written (_unattended).
			written = _specAppendPayload(part, lambda f: None if self._unattended() else payload, reporter, fsync=True,
										 memberSize=self._specState.memberSize,
										 header=lambda: _specBeginning(part, self._keptName[0], self.header, self._constructorDefaults,
																	   self.delimiter, self.errors))
			if written is None:
				reporter.flush()
				return False
			for _ in range(len(items)):
				self.appendQueue.popleft()  # (only those listed: rows queued since stay)
			_, before, after = written
			if before == self._specSeen:
				self._specNoteSeen(after)  # else another writer changed the part first: the next check reloads
			if 'append' in self._failures:
				self._worked('append')
				_warn(f'TSVZ warning: {self._fileName}: writes recovered', self.teeLogger)
		except Exception as e:
			self._failed('append', f"Failed to write at commitAppendToFile to {part}: {e}")
			reporter.flush()
			return False
		reporter.flush()
		return True

	def _specClearFile(self, dropRows=False):
		"""clear_file for .tsvz (design §5.8): commit queued markers, then clear in place. ``dropRows`` (clear()): memory is
		emptied as the queue is listed, in one section of this job (5.15; before, clear() emptied memory in its own thread
		first, and a Ctrl-C before the job ran left memory empty and the file full). A row set before it is listed,
		written, then cleared from the file: in neither. One set after it is queued behind the listed rows and written
		after the clear: in both. When the listed rows cannot be written or the file cleared, the next tick reloads
		(deSynced): memory becomes the file with every queued row replayed, so none is dropped."""
		def empty():
			items = None
			if dropRows:
				with self._memLock:
					OrderedDict.clear(self)
					items = _listed(self.appendQueue)
			if not self._specCommitLocked(items):  # (the rows queued before the clear: their markers outlive it)
				self.__teePrintOrNot(f"Failed to write at clear_file() to {self._fileName}: queued records could not be committed; not clearing",'error')
				self.deSynced = True
				return
			cleared, seen = _specClear(self._fileName, teeLogger=self.teeLogger, header=self.header, verbose=self.verbose,
									   delimiter=self.delimiter, errors=self.errors, defaults=self._constructorDefaults)
			if seen is not None:
				self._specNoteSeen(seen)  # the part as the clear left it: an append after that is a change
			self.dirty = False
			# A skipped clear (reported) left the store as it was: reload it into memory.
			self.deSynced = not cleared
		try:
			self._underWriteLock(empty)
		except Exception as e:
			self.deSynced = True
			self.__teePrintOrNot(f"Failed to write at clear_file() to {self._fileName}: {e}",'error')
			self.__teePrintOrNot(_traceText(),'error')
		return self

	def getListView(self):
		return getListView(self,header=self.header,delimiter=self.delimiter)

	def clear(self):
		# clear the dictionary and update the file
		if self.verbose:
			self.__teePrintOrNot(f"Clearing {self._fileName}")
		if self.memoryOnly:
			super().clear()
			return self
		if self._spec:
			self._call(self._specClearFile, True)  # (memory too, in the job: _specClearFile)
		else:
			self._call(self._clearFile, True)
		self._accepted()  # nothing is left to refuse: a later refusal is reported again
		self.lastUpdateTime = self.externalFileUpdateTime
		return self

	def clear_file(self):
		if self._spec:
			return self._call(self._specClearFile)
		return self._call(self._clearFile, False)

	def _clearFile(self, dropRows):
		"""clear_file() for a legacy file; ``dropRows`` (clear()), or where memory holds no row, also empties memory and drops
		what is queued, once the file is open and locked (when it cannot be, nothing changed), under _memLock: no set is half
		done, and no row set before it is kept or appended after the emptied file. The defaults in effect stay, as a .tsvz store's
		do: where a line of the file set them it gets one for them again, as wide as it reads; else they are the program's own, which
		every read of this store starts from."""
		header = self._headerLine(None, clearing=True)

		def emptied():
			lines = []
			with self._memLock:
				self._dirty = self._dirty and 'listed'  # (as _snapshotForRewrite)
				if dropRows or not self:
					OrderedDict.clear(self)
					self.appendQueue.clear()
					# (the count that the emptied file reads at: the header can have more columns than the rows had)
					count = len(self.header) if any(self.header) and self.verifyHeader else self.correctColumnNum
					# (at one column no row has a cell to fill, and a line would make a lone key a deletion)
					if count > 1 and self.defaults is not self._givenDefaults:
						now = _fitRow(self.defaults[:count], count)
						rows = [now] if any(now[1:]) else []
						# (a reset first, or a cell they leave empty reads as the program's own again: here, or when it next opens the file)
						if any(cell and not kept for own in (self._givenDefaults, self._constructorDefaults) for cell, kept in zip(own, now)):
							rows.insert(0, [DEFAULTS_INDICATOR_KEY] + [''] * (count - 1))
						try:
							lines = [_encodeRow(_sanitize(row,delimiter=self.delimiter),self.delimiter,self.encoding,self.errors,what='defaults') for row in rows]
						except TSVZEncodeError:
							pass  # (read under an encoding that cannot write them back: they go with the rows)
			return header, lines, ()

		try:
			if not self._writeFile(sync=None, snapshot=emptied):
				return self  # reported; tried again later
			if self.verbose:
				self.__teePrintOrNot(f"File {self._fileName} cleared, size: {os.path.getsize(self._fileName)}")
			self._worked('rewrite')
		except Exception as e:
			self._failed('rewrite', f"Failed to write at clear_file() to {self._fileName}: {e}")
			self.deSynced = True
		return self
	
	def __enter__(self):
		return self
	
	def close(self):
		self.stopAppendThread()
		return self

	def __exit__(self,exc_type,exc_value,traceback):
		self.close()  # (None: an exception raised in the with block goes on to the caller; close() returns the store)
	
	def __repr__(self):
		return f"""TSVZed(
file_name:{self._fileName}
teeLogger:{self.teeLogger}
header:{self.header}
correctColumnNum:{self.correctColumnNum}
createIfNotExist:{self.createIfNotExist}
verifyHeader:{self.verifyHeader}
rewrite_on_load:{self.rewrite_on_load}
rewrite_on_exit:{self.rewrite_on_exit}
rewrite_interval:{self.rewrite_interval}
append_check_delay:{self.append_check_delay}
appendQueueLength:{len(self.appendQueue)}
appendThreadAlive:{self._workerRuns()}
dirty:{self.dirty}
deSynced:{self.deSynced}
memoryOnly:{self.memoryOnly}
{dict(self)})"""
	
	def __str__(self):
		return f"TSVZed({self._fileName},{dict(self)})"

	def __del__(self):
		if 'appendThread' not in self.__dict__:
			return  # the constructor refused its arguments before it started anything
		return self.close()

	def popitem(self, last=True):
		# Not OrderedDict.popitem: before Python 3.11 it goes through self[key] and del self[key], which strip the key.
		end = OrderedDict.__reversed__ if last else OrderedDict.__iter__
		while True:
			# (the first of a new iterator, made and read in one call: None for no key)
			key = next(map(next, map(end, (self,))), None)
			if key is None:
				# A section under way can hold memory half made: the store is empty only where the look, made again in one
				# call with a gate, finds no key.
				lock = self._memLock
				got = next(zip(lock.gate or lock.open(), map(next, map(end, (self,)), (None,))), None)
				if got is not None and got[1] is None:
					raise KeyError('dictionary is empty')
				continue
			value = self._take(key, end)
			if value is not _NO_ROW:  # (_NO_ROW: another key is at that end since the look, or a section came)
				return key, value

	__marker = object()

	def pop(self, key, default=__marker):
		'''od.pop(k[,d]) -> v, remove specified key and return the corresponding
		value.  If key is not found, d is returned if given, otherwise KeyError
		is raised.

		'''
		# Not OrderedDict.pop: before Python 3.11 it goes through del self[key], which writes a tombstone too.
		key = self._nameKey(key)
		value = self._take(key)
		if value is _NO_ROW:
			if default is self.__marker:
				raise KeyError(key)
			return default
		return value

	def move_to_end(self, key, last=True):
		'''Move an existing element to the end (or beginning if last is false). Raise KeyError if the element does not
		exist. In a legacy file the move is appended like any other change: the key's deletion, then its row, which is
		where a read puts it. Moving a key to the beginning moves every other key to the end, so it appends two lines
		per key; a rewrite or a scrub takes them out again.
		'''
		key = self._nameKey(key)
		if self._spec:
			super().move_to_end(key, last)
			_warnOnce(self, 'move_to_end', self._fileName,
					  'move_to_end only reorders memory for .tsvz; the file keeps first-appearance order',
					  self.teeLogger)
			return self
		if (not self.memoryOnly and self.monitor_external_changes and not self._failing('sync')
				and (self.deSynced or self._externalChange())):
			# The move queues rows memory holds again, so memory must be the file first: another process's change since
			# the last tick would be undone by those rows. What the writer thread's tick does: follow the change, and
			# rewrite only when one is due. (A stat, so a loop of moves stays cheap.)
			line = None if self._workerRuns() else self._jobHere()
			if line is not None:
				# A signal handler's move inside this store's own write, with no writer thread (after close(), in a forked
				# child): the follow waits for that write to end (_runHere), and so does the move, which must come after it.
				line.extend([(self._checkExternalChanges, ()), (self._rewrite, (False, None, True)), (self._move, (key, last))])
				return self
			self.checkExternalChanges()
			self._call(self._rewrite, False, None, True)
		# (a move to the beginning looks at every row, which takes long: made alone at once)
		return self._move(key, last) if last else self._alone(TSVZed._move, key, last)

	def _move(self, key, last):
		"""move_to_end()'s move of a legacy store's ``key``, once memory follows the file: its own place in memory, and the
		lines that send it, or for a move to the beginning every other key, to the end of the file."""
		lock = self._memLock
		gate = lock.gate or lock.open()  # (before the looks: _StoreLock)
		# (``same``: the steps that end the call when memory no longer holds what the lines are made from)
		if last or self.memoryOnly:
			row = dict.get(self, key)
			if row is None:
				raise KeyError(key)
			moved = [(key, row)]
			same = (filter(functools.partial(operator.is_, row), itertools.starmap(dict.get, ((self, key),))),)
		else:
			if not dict.__contains__(self, key):
				raise KeyError(key)
			moved, same = self._others(key)
		lines = [] if self.memoryOnly else self._moveLines(moved)
		if lines:
			self.dirty = True
		# (a line for the defaults among them: from here on the file sets them, see __init__)
		said = [self._setting('defaults', list(self.defaults))] if any(line[0] == DEFAULTS_INDICATOR_KEY for line in lines) else []
		# (iter(lines): the queue's extend() makes no iterator of its own once memory has changed)
		if not next(zip(*same, gate, itertools.starmap(OrderedDict.move_to_end, ((self, key, last),)),
						map(self.appendQueue.extend, (iter(lines),)), *said), None):
			del moved, same, lines  # (beside a signal handler that keeps writing, try after try: none keeps its listing)
			return self._alone(TSVZed._move, key, last)
		if self._idle:
			self._rouse()
		self.lastUpdateTime = get_time_ns()
		return self

	def _others(self, key):
		"""Every (key, row) but ``key``'s, and the steps that end a change's call unless memory still holds what was listed.
		Keys and rows are listed apart: a listing of items allocates for each row, and up to 3.11 a garbage collection can
		then run Python code, which may add a key, in the middle of it ("OrderedDict mutated during iteration")."""
		keys, rows = list(OrderedDict.keys(self)), list(OrderedDict.values(self))
		return ([(other, row) for other, row in zip(keys, rows) if other != key],
				(filter(functools.partial(operator.eq, keys), map(list, map(OrderedDict.keys, (self,)))),
				 filter(functools.partial(operator.eq, rows), map(list, map(OrderedDict.values, (self,))))))

	def _moveLines(self, moved):
		"""The lines that move each (key, row) of ``moved`` to the end of the legacy file for every reader, in order, each
		checked as a set or a delete is (_checkWritable): a key's deletion, then its row. A row with an empty
		cell the defaults in effect would fill (one read before them) goes between a reset and the same defaults again. A
		'#' key is memory only, and a row with no value (a whitespace-only cell read, right-stripped) is not a line the
		format can write: their lines stay where they are."""
		lines = []
		for key, row in moved:
			if key.startswith('#'):
				continue
			self._checkWritable([key])  # (its deletion, as _take checks it)
			self._checkWritable(row)
			one = self._oneColumn(row)
			if not (one or any(row[1:])):
				continue
			if one:
				lines.append(_DropKey([key]))
			else:
				lines.append([key] + [''] * (self.correctColumnNum - 1) if self.correctColumnNum > 1 else [key])
			defaults = self.defaults
			if not one and any(i < len(defaults) and defaults[i] and not row[i] for i in range(1, len(row))):
				lines += [[DEFAULTS_INDICATOR_KEY], row, _fitRow(defaults, self.correctColumnNum)]
			else:
				lines.append(row)
		return lines

	def __sizeof__(self):
		sizeof = sys.getsizeof
		size = sizeof(super()) + sizeof(True) * 12  # for the booleans / integers
		size += sizeof(self.externalFileUpdateTime)
		size += sizeof(self.lastUpdateTime)
		size += sizeof(self._fileName)
		size += sizeof(self.teeLogger)
		size += sizeof(self.delimiter)
		size += sizeof(self.defaults)
		size += sizeof(self.header)
		size += sizeof(self.appendQueue)
		size += sizeof(self.encoding)
		size += sizeof(self.writeLock)
		size += sizeof(self.shutdownEvent)
		size += sizeof(self.appendThread)
		size += super().__sizeof__()
		return size

	@classmethod
	def fromkeys(cls, iterable, value=None,fileName = None,teeLogger = None,header = '',createIfNotExist = True,verifyHeader = True,rewrite_on_load = False,rewrite_on_exit = False,rewrite_interval = 0, append_check_delay = 0.01,verbose = False,errors = 'strict'):
		'''Create a new ordered dictionary with keys from iterable and values set to value.
		'''
		self = cls(fileName,teeLogger = teeLogger,header = header,createIfNotExist = createIfNotExist,verifyHeader = verifyHeader,
				   rewrite_on_load = rewrite_on_load,rewrite_on_exit = rewrite_on_exit,rewrite_interval = rewrite_interval,
				   append_check_delay = append_check_delay,verbose = verbose,errors = errors)
		for key in iterable:
			self[key] = value
		return self


	def rewrite(self,force = False,reloadInternalFromFile = None):
		if self._spec:
			_warnOnce(self, 'rewrite()', self._fileName,
					  'rewrite() is ignored for .tsvz; behaviour undefined; use scrubTabularFile for archival compaction',
					  self.teeLogger)
			self._specSync(reloadInternalFromFile)
			return False
		made = self._call(self._rewrite, force, reloadInternalFromFile)
		return True if made is self else made  # (self: put off until this store's own write ends, _runHere)

	def _rewrite(self, force=False, reloadInternalFromFile=None, background=False):
		"""rewrite() for a legacy file. ``background``: the background writer's tick, which takes in another process's
		change at every tick, but makes no rewrite while one that failed waits to be tried again (see _failed).

		Following another process's change never rewrites. A rewrite is made when it is asked for (``force``: always,
		dirty or not), and otherwise only when it is due and the file holds more than memory needs (``dirty``) or is
		damaged: rewrite_interval set and over, the file damaged or left damaged with rows after the damage (memory is the
		only good copy), or one that failed being tried again."""
		due = force or self._rewriteDue()
		if not self.deSynced and not due:
			return False
		try:
			clean = reloadInternalFromFile is None and not (self._dirty or self._damaged)  # (memory holds nothing the file lacks)
			if reloadInternalFromFile is None:
				reloadInternalFromFile = self.monitor_external_changes
			# Not while a failed rewrite of this store's has left the file damaged: memory holds the only good copy,
			# and the rewrite below makes the file again from it, merging what another process appended.
			if reloadInternalFromFile and not self._damaged and self._externalChange():
				self._syncFile()
			self._worked('sync')
			if not self._damaged:
				self.deSynced = False  # (followed; a rewrite that failed is tried again as due, not for this flag)
			if self.memoryOnly:
				if self.verbose:
					self.__teePrintOrNot("Memory only mode. Map to file skipped.")
				return False
			made = True
			if force or (due and (self.dirty or self._damaged)):
				if not force and not self._closing and self._refusalPending():
					return False  # the last rewrite was refused (text that cannot be written): try again later, not at every tick
				if background and self._failing('rewrite'):
					return False  # the last one failed: tried again later; another process's change was still taken in above
				if self.verbose:
					self.__teePrintOrNot(f"Rewriting {self._fileName}")
				if clean and not self.createIfNotExist and _noFile(self._fileName):
					made = True  # (a store that holds nothing new has nothing to make the file from: the next commit makes it)
				else:
					# A clean store follows another process's change even with monitoring off (that choice is for
					# overwriting what it changed itself: a rewrite of nothing new must not delete a row it never held).
					made = self._mapToFile(sync=reloadInternalFromFile or clean)
				if made and self.verbose:
					self.__teePrintOrNot(f"{len(self)} records rewrote to {self._fileName}")
			if not self._workerRuns():
				self._commit()
			return made  # False when the rewrite failed or was refused (reported)
		except Exception as e:
			self._failed('sync', f"Failed to write at sync() to {self._fileName}: {e}")
			self.deSynced = True
			return False

	def _rewriteDue(self):
		"""True when a legacy file is due for a rewrite nobody asked for (_rewrite)."""
		return (self._damaged or (self._remake and self._dirty) or 'rewrite' in self._failures or (
			self.dirty and self.rewrite_interval != 0
			and time.time() - getFileUpdateTimeNs(self._fileName) / 1e9 >= self.rewrite_interval))

	def _externalChange(self):
		"""True when the file changed since this object last wrote or read it: another modification time, or another
		size than the bytes it knows (an append that landed right after its own, in the same tick); or it holds another
		process's change a commit wrote after without reading it (_unseen)."""
		try:
			st = os.stat(self._fileName)
		except OSError:
			return False
		return (self._unseen or self.externalFileUpdateTime != _updateTimeNs(st)  # (earlier: an older copy put in its place, 5.29)
				or (self._known is not None and st.st_size != self._known[1]))

	# dirty's two halves: _dirty, this store changed or deleted a row the file holds, or a write of its own failed ('listed' for True while a
	# rewrite writes all that made it so); _twice, a read
	# found a key a second time in a file that is whole. A read alone is a reason to write for rewrite_interval only (5.27): a store
	# that sets nothing follows another program's change and leaves a damaged file as it is, whatever its file holds.
	_twice = False

	@property
	def dirty(self):
		return bool(self._dirty or self._twice)

	@dirty.setter
	def dirty(self, value):
		self._dirty, self._twice = value, False

	# ``(identity, size, sha256)`` of the bytes this store last read or wrote in its legacy file; None when not known.
	_known = None
	# True from when a rewrite starts changing the file until all of it is on disk. While a failed one leaves it True,
	# memory holds the only good copy: the file is never read over it, and the next rewrite makes it again, merging
	# another process's appends (the merge rule, _syncFrom); _known is then what the file held when it stopped.
	# One that failed and left the file as it was (_writeText) leaves this and _known as they were too, in a store that follows the file: it does so as before.
	# Not a mapToFile() or hardMapToFile(): memory can hold a row changed in place there, which is nowhere else.
	_damaged = False
	_readWhole = False  # setDefaults() gave memory defaults the file may not hold: its next change is read whole
	_widthOpen = False  # the last whole read took no column count from the file: its first keyed line will set it
	# A read under the file lock met damage another writer left in a compressed file. It can have held the header, and 5.30 and older read nothing
	# behind such a first member (L5), so the next commit makes the file again from memory and keeps a copy of it.
	_remake = False
	# The last whole read took line 1 for a widening of this store's header (_legacyExtendsHeader): the file reads loose, what
	# is appended to it too, and a narrower set is padded. Set by that read alone, and every whole read sets it again.
	_followedWidening = False
	# A commit appended after another process's change it has not read: the file holds bytes not read into memory, so the
	# next read is whole (_externalChange and _changedSince are True meanwhile). _known still says how the file begins, as
	# far as a commit of a compressed file looked at it for damage and with what that commit wrote (5.17), and the file's
	# time is that write's: the next commit looks only after it (_movedSince). _unseen is then a 1-tuple holding _known as
	# of the last read.
	_unseen = False
	_refusedAt = None  # when a rewrite was last refused for text that cannot be written (_specClock); None when it was not
	_refusalReported = False
	_refusals = 0  # refusals in a row, since the last _accepted(): each doubles the wait before the next try
	_closing = False  # stopAppendThread() makes its last rewrite: none is tried after it
	_closed = False  # stopAppendThread() stopped the store: a later one says what is not written (once _letGo: writes the queue)
	_writing = 0  # write jobs and writes under way on the writer thread (_startWrite): the exit lets go of none of them
	_letGo = False  # the exit let go of the store (_atExit), or abandoned it: its writer thread starts no write
	_exiting = False  # _stopLiveStores stops it at exit: a Ctrl-C there finishes the store, which does not run on
	_loadJob = None  # the load job (reload()'s) the writer thread runs: it stops once its waiter left (_call)
	_idle = False  # the writer thread waits with nothing to do (_rest): the next line queued wakes it (_rouse)
	_forkReset = None  # the pid of the forked child whose fork hook reset the store (_afterFork); a job's frame keeps it (_jobHere)
	_fileObjHeld = False  # what get_file_obj() holds the file for (_READ, _APPEND, _REWRITE), with writeLock, until release_file_obj()
	_parentHeldFile = False  # in a forked child: what the warning says when its parent or an ancestor held the file (get_file_obj) at a fork
	_loadReader = None  # that load's reader of a loose file, whose file _call swaps for _STOPPED

	def _refuse(self, where, error, explicit=False):
		"""Remember that a rewrite was refused with ``error``; raise it for an ``explicit`` call, else report it once.

		mapToFile() and hardMapToFile() called by the program raise it, as a refused set does: the caller learns
		that nothing was written. The rewrites TSVZed makes itself report it, once for each different refusal, and
		again once the file is damaged or the writer thread stops (close() tries none again), until a rewrite goes
		through, clear() or reload() (no traceback: it is not a bug). The wait before a rewrite is tried again starts
		at rewrite_interval (at least a second) and doubles at each refusal in a row, up to a minute (_refusalWait()), as
		a failed write's does; close() does not wait it out.
		"""
		self._refusedAt = _specClock()
		self._refusals += 1
		if explicit:
			raise error
		message = str(error)
		stopped = self._closing or not self._workerRuns()
		if (message, self._damaged, stopped) == self._refusalReported:
			return
		self._refusalReported = (message, self._damaged, stopped)
		if stopped:
			retry = ("None is tried again on its own: this store's writer thread is stopping or stopped (close(), a "
					 "forked child).")
		elif self.rewrite_interval or self._damaged or self._dropQueued():  # (made again, or a delete to write: at any interval)
			wait = self._refusalWait()
			if wait >= _FAILURE_RETRY_MAX:
				retry = f"A rewrite is tried again at most every {wait:g} s."
			else:
				retry = (f"A rewrite is tried again {wait:g} s from now at the earliest, the wait doubling at each refusal "
						 f"in a row up to a minute.")
		else:
			retry = ("With rewrite_interval=0 none is tried again on its own, only one asked for (mapToFile(), "
					 "hardMapToFile(), rewrite(force=True), rewrite_on_exit) or, while damage another writer left is to be made "
					 "good, one at a later append.")
		damaged = (" The file is damaged (a rewrite of this object's failed) or was removed (rows are appended to a new "
				   "one): until a rewrite gets through, memory holds the only good copy." if self._damaged else "")
		self.__teePrintOrNot(f"Refused at {where} to {self._fileName}: {message}. The file is left as it is, and rows that can "
							 f"be written are still appended.{damaged} It is rewritten once every row can be written: set or delete the row; "
							 f"a key that cannot be written cannot be deleted either, so for one, edit the file, clear() the store "
							 f"or open it with the encoding it was written in. {retry}",'error')

	def _refusalWait(self):
		"""Seconds to wait after the last refusal before a rewrite is tried again: ``rewrite_interval`` (at least a
		second) for the first, doubled at each refusal in a row up to a minute, and never less than ``rewrite_interval``."""
		doublings = min(max(self._refusals - 1, 0), 16)  # capped: a long streak must not overflow the float
		first = max(self.rewrite_interval, _REFUSED_RETRY_SECONDS)
		return max(self.rewrite_interval, min(first * 2 ** doublings, _FAILURE_RETRY_MAX))

	def _refusalPending(self):
		"""True while the last rewrite was refused less than ``_refusalWait()`` ago (``rewrite_interval``, at least a
		second, after the first refusal, twice as long after each further one in a row, up to a minute)."""
		return self._refusedAt is not None and _specClock() - self._refusedAt < self._refusalWait()

	def _accepted(self):
		"""A rewrite went through, or memory was emptied or read again: a later refusal is reported again."""
		self._refusedAt = None
		self._refusals = 0
		self._refusalReported = False

	def _failed(self, kind, message, trace=True, retry=True):
		"""A write of ``kind`` ('append', 'rewrite' or 'sync') failed: report ``message`` unless it was since that
		kind last went through, and (``retry``) have the background writer wait before it tries that kind again, 0.1 s
		doubling to a minute. ``retry=False``: the write goes on another way (mapToFile() falls back on
		hardMapToFile()), which counts the try. True when it was reported.
		"""
		if retry:
			state = self._failures.get(kind)
			wait = min(state[0] * 2, _FAILURE_RETRY_MAX) if state else _FAILURE_RETRY_FIRST
			self._failures[kind] = (wait, _specClock() + wait)
		reported = self._reported.setdefault(kind, set())
		if message in reported:
			return False
		reported.add(message)
		self.__teePrintOrNot(message if self._closing else f"{message}; not reported again until it works",'error')
		if trace:
			self.__teePrintOrNot(_traceText(),'error')
		return True

	def _worked(self, kind):
		"""A write of ``kind`` went through: the next failure is reported, and retried soon."""
		self._failures.pop(kind, None)
		self._reported.pop(kind, None)

	def _failing(self, *kinds):
		"""True while the background writer waits to try again a write of one of ``kinds`` that failed."""
		now = _specClock()
		return any(state is not None and now < state[1] for state in map(self._failures.get, kinds))

	def _headerLine(self, f, clearing=False):
		"""The header line a legacy file of this store begins with, as bytes without its newline; None for no header.

		Checked by the constructor: it can be written. A store with no header (['']) begins the file with the empty line
		that stands for one (3.39 and 5.0 did, always) when the file holds nothing or begins with a line that is not a
		data row, and when it is cleared; it never puts one in front of a first line that is a row. ``f`` is the open,
		locked file a rewrite is to write: looked at through it (not by name, which would drop a lockf lock)."""
		if not self.header:
			return None
		if not clearing and not any(self.header) and not _legacyBeginsBlankIn(f, self.encoding, self.delimiter):
			return None
		return _encodeRow(_sanitize(list(self.header),delimiter=self.delimiter),self.delimiter,self.encoding,self.errors,what='header')

	def _readLines(self, kept, consumed, start, strict):
		"""What the legacy lines ``kept`` say, as this store's whole read takes them, streamed (no rows):
		``(flags, width, defaults)``, one flag per key (_TSVZedDiff), and the column count and the defaults the read ended with.
		``start`` and ``strict`` are the count that read starts from and how it reads."""
		diff = _TSVZedDiff(self, self._givenColumns, list(self._givenDefaults))
		reporter = _Reporter(self._fileName, None)  # (never flushed: the store's own reads report)
		stream = _LinesFile(kept)
		if consumed:  # (as _legacyReadHeader takes line 1, saying nothing: the store's own reads warn)
			stream.readline()
		width = _legacyReadLoop(stream, '', diff, start, 1 if consumed else 0, strict, self.delimiter, diff.defaults,
								False, self.encoding, reporter)[0]
		return diff.flags, width, diff.defaults

	def _fileLines(self, f):
		"""The lines of the legacy file (bytes, without their newline), read through the locked ``f``; None when it is to be
		made again from memory instead: damaged, made again, missing, not a regular file or holding nothing, or its
		read meets damage. Never opens the file by name nor takes the READ lock: this thread holds the REWRITE lock,
		and closing another descriptor would drop a lockf lock."""
		if self._damaged or self._remake:
			return None
		try:
			if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or _noFile(self._fileName):
				return None
			return _legacyLinesIn(f, self._fileName, self.delimiter, self.encoding) or None
		except MemoryError:
			raise  # (it says nothing of the file: the rewrite fails, and is tried again)
		except Exception:
			return None  # (damage met: memory is the only good copy)

	def _remadeLines(self, f):
		"""What a file made again from memory begins with, the lines that keep its reading: the header line (None for
		none: _headerLine), its first cell alone for a one-column store holding rows with no value; then, there and under no header, a line that
		keeps the column count. At one column that is memory's first key alone, before its row (5.29: a row of more cells first would
		make the lone keys after it deletions). At more it is the first row memory holds exactly that wide,
		moved to the front, else an empty #_defaults_# line as wide (a reset, deleting nothing)."""
		delimiter, encoding, errors = self.delimiter, self.encoding, self.errors
		line = self._headerLine(f)
		lines = [] if line is None else [line]
		width = self.correctColumnNum
		with self._memLock:
			if any(self.header) or width <= 0:
				if not (width == 1 and len(self.header) > 1 and any(not any(row[1:]) for row in OrderedDict.values(self))):
					return lines
				# (under the whole header those rows would read as deletions: _legacyWidened)
				lines = [_encodeRow(_sanitize(self.header[:1],delimiter=delimiter),delimiter,encoding,errors,what='header')]
			key = next((key for key, row in OrderedDict.items(self) if not str(key).startswith('#')
						and (width == 1 or (len(row) == width and any(row[1:])))), None)
			row = None if key is None else [key] if width == 1 else dict.get(self, key)
			if key is not None and width > 1:
				OrderedDict.move_to_end(self, key, last=False)
		if row is None and width > 1:
			row = [DEFAULTS_INDICATOR_KEY] + [''] * (width - 1)
		if row is not None:
			lines.append(_encodeRow(_sanitize(row,delimiter=delimiter),delimiter,encoding,errors,self.header))
		return lines

	def _snapshotForRewrite(self, f, commit=False):
		"""``(None, lines, queued)``, what a rewrite writes, and the queued rows it takes in, which stay queued until they are on
		disk (_writeFileStarted). A healthy file (Q-D3): its lines (_fileLines) with the queued rows after them, line 1 widened to
		the store's header when it is that header's beginning (_legacyWidened) and the lines
		of drop items' keys left out (_legacyDropLines), compacted as a scrub compacts them (_legacyCompact), but for a
		commit's (``commit``): it widens nothing. A file to
		be made again: only what keeps its reading (_remadeLines); memory holds what was queued. Then, either way, what
		memory held as the queue was looked at that those lines do not say (_RewriteRows, a flat snapshot checked before
		anything is written: a TSVZEncodeError changes nothing): rows that read otherwise (changed in place, put in memory
		straight, every row of a file made again), deletion lines of keys memory did not hold (in a one-column file, those
		keys' lines left out too), and the store's defaults when the lines do not end with them. A change made since is
		queued, and its lines come after these: written here too, a new key would keep its place here, ahead of a key that the
		queue deletes and sets again."""
		delimiter, encoding, errors = self.delimiter, self.encoding, self.errors
		enc = encoding or 'utf8'
		raw = self._fileLines(f)
		remade = raw is None
		# (the queue, memory in its order and the defaults: listed in one C call, so that a change is in all of them or in
		# none, as _StoreLock says; in a section, so that one that is in none makes _dirty True after this)
		with self._memLock:
			queued, held, want = next(zip(map(list, (self.appendQueue,)), map(dict, map(OrderedDict.items, (self,))),
										  map(list, map(getattr, (self,), ('defaults',)))))
			self._dirty = self._dirty and 'listed'
		dropAt = {}  # key -> the lines of it before this index go (a drop item: its lines so far, not a later row's)
		if remade:
			raw, queuedLines = self._remadeLines(f), ()
		else:
			queuedLines = queued
		wide, new = _storeWide(self), []
		for row in queuedLines:  # as the commit would append them: the compaction sees the file as it will be
			if isinstance(row, _DropKey):
				dropAt[row[0]] = len(raw) + len(new)
			elif row and (row[0] == DEFAULTS_INDICATOR_KEY or not str(row[0]).startswith('#')):
				new.append(_encodeRow(_sanitize(row,delimiter=delimiter),delimiter,encoding,errors,self.header))
		raw += wide(new, raw)
		header = list(self.header) if self.header and any(self.header) else []
		consumed = bool(header) and self.verifyHeader
		defaults = list(self._givenDefaults)
		widened = None
		if consumed and not remade and not commit:
			# A rewrite asked for decides on the lines as they read once the queued deletes are made, a lone key they take
			# out being no row the widening would lose, whether or not the writer thread committed its delete first; the
			# deletes are made on the same drop the commit makes (a stand-in where a line set a reader's count). A
			# commit's (``commit``: the rewrite a one-column delete makes) carries out the queue and widens nothing: the
			# delete changes nothing else for the file's other readers, so the next rewrite asked for widens line 1.
			fromLines = not _legacyHoldsHeader(raw[0] if raw else None, header, consumed, encoding, delimiter)
			widened = _legacyWidened(_legacyDropLines(raw, dropAt, consumed, fromLines, delimiter, encoding) if dropAt else raw,
									 header, encoding, delimiter, errors)
			if widened:
				raw = widened
				dropAt = {}  # (the deletes made: line 1 now holds the header, so no line sets a count)
			elif widened is False:
				_warnOnce(self, 'not-widened', self._fileName, 'line 1 is not widened to the header given: the file holds rows '
						  'with no value, which read as deletions at two columns or more', self.teeLogger)
		line0 = raw[0] if raw else None
		matched = _legacyHoldsHeader(line0, header, consumed, encoding, delimiter)
		# A file of one column is compacted as one, whatever the store's defaults say: its lone keys are rows, and at their
		# width they are deletions the compaction would carry out (a\nb\nc under defaults of two cells lost b and c). At
		# two columns or more the defaults set the width of the reader the compaction keeps what it reads for.
		width = _legacyReaderWidth(raw, header, consumed, matched, encoding, delimiter)
		if width != 1 and not matched and len(defaults) > 1:
			width = len(defaults)
		# How the store's read takes these lines: the same width and strictness, or the rewrite takes rows the read kept
		# for rows memory lacks, and adds them again.
		wider = _legacyExtendsHeader(header, line0.decode(enc, errors='replace'), delimiter) if consumed and raw else 0
		start = wider or (len(header) if consumed and (matched or not raw) else -1)
		strict = self.strict and not wider
		del line0
		for _ in range(2):  # (twice when the lines say keys are live that are gone from memory, in a one-column file)
			if dropAt:
				raw = _legacyDropLines(raw, dropAt, consumed, not matched, delimiter, encoding)
			# A commit's rewrite compacts too, or a one-column file that a store updates and deletes in grows with every
			# superseded line, and each delete rewrites all of it (5.9). The compaction keeps what every count the file is
			# read at takes (_legacyCompactReaders): one made at the store's count alone dropped a narrower line superseded
			# there, the only line 3.39's strict reader takes at line 1's two (5.8).
			# (a correctColumnNum the program gave is planned too, 5.11: the store reads at the file's count, but a reader
			# given the store's header, defaults and count reads at it)
			kept = _legacyCompact(raw, width, consumed, defaults, delimiter, encoding, matched, (self._givenColumns,))
			del raw
			flags, diffWidth, _ = self._readLines(kept, consumed, start, strict)
			values = [row for key, row in held.items() if flags.get(key) is not True and not str(key).startswith('#')]
			gone = [key for key, flag in flags.items() if flag is not None and key not in held]
			if not gone or diffWidth > 1:
				break
			if self.correctColumnNum > 1:
				# setDefaults() changed how the file reads, to one column; memory never held these: left as they read.
				gone = []
				break
			# A lone key is a row in a one-column file: a line cannot delete there. Their lines go instead.
			raw, dropAt = kept, dict.fromkeys(gone, len(kept))
		del flags, held
		# (no one-cell line is left: the file now reads at another count, and a reopen would read every row at it, so
		# memory reads the file again once it is written, as it does for a widened line 1)
		readAgain = bool(dropAt) and self.correctColumnNum == 1 and diffWidth > 1
		tail = [_encodeRow(_sanitize([key] + [''] * (diffWidth - 1),delimiter=delimiter),delimiter,encoding,errors,self.header)
				for key in gone]
		# (what the rows and the defaults that memory adds are padded to: a file made again can begin with the first of these rows)
		rowWidth = max(diffWidth, wide.count(kept, [_encodeRow('-' * len(row), delimiter, encoding) for row in values[:1]]))
		# The store's defaults, when the lines do not end with them (plan Q2, answer c): one line padded to the
		# column count (a strict reader takes no other width), with a reset in front when one line cannot say them
		# (a cell the file's defaults set that the store's leave empty: an empty cell takes the one before it).
		# Kept only when the store's reader then ends with them: a line it does not take (a reset at column count 1
		# is a row there) would be added again at every rewrite.
		def endOf(lines, begin=()):
			return _fileDefaultsAtEnd(lines, diffWidth, delimiter, encoding, consumed, strict, begin)
		own = endOf(kept)
		goal = _trimmedCells(want) if any(want[1:]) else [DEFAULTS_INDICATOR_KEY]
		reset = _encodeRow([DEFAULTS_INDICATOR_KEY],delimiter,encoding,errors,what='defaults')
		lines = []
		if any(want[1:]):
			if goal != own:
				lines = [_encodeRow(_sanitize(_fitRow(want, rowWidth),delimiter=delimiter),delimiter,encoding,errors,
									what='defaults')]
				# (from none and from the store's defaults: a strict reader takes a narrower defaults line only under
				# defaults with values, so the file's lines can read differently from the two)
				# (and from the constructor's, which the next start of the program begins with, 5.29)
				if any(endOf(itertools.chain(kept, lines), begin) != goal for begin in ((), defaults, self._constructorDefaults)):
					lines.insert(0, reset)
		elif any(own[1:]) or (remade and any(defaults[1:])):
			lines = [reset]
		if lines and endOf(itertools.chain(kept, lines)) == goal:
			if diffWidth > 0 and not remade:
				kept.extend(lines)  # (before memory's rows: they read with the store's defaults)
			else:
				tail.extend(lines)  # (after the rows: a file made again, or no column count yet, so it does not set one)
		if values and diffWidth > 0:
			# A row memory adds with an empty cell where the defaults then in effect hold a value would read filled:
			# those rows go between a reset and the same defaults again (the file still ends with them). Not for a row with no value:
			# no line says it at two columns or more, so it would add the two again at each rewrite (5.29).
			end = endOf(kept, defaults)
			if any(i < len(end) and end[i] and not str(row[i]).strip() for row in values if any(row[1:]) for i in range(1, len(row))):
				if remade:
					kept.append(reset)  # (the store's reader starts from its own defaults; the file's line is the tail)
				else:
					again = _encodeRow(_sanitize(_fitRow(end, rowWidth),delimiter=delimiter),delimiter,encoding,errors,
									   what='defaults')
					if endOf(itertools.chain(kept, (reset, again))) == end:
						kept.append(reset)
						tail.insert(0, again)
		# (a narrower row padded: it reads the same at this column count, and a strict reader with no defaults in
		# effect, as between a reset and the defaults, would drop it; a lone key stays one, for a reader at one column)
		values = [_fitRow(row, rowWidth) if len(row) < rowWidth and any(row[1:]) else row for row in values]
		rows = _RewriteRows(kept, values, delimiter, encoding, errors, self.header, tail=tail)
		# (memory reads the file again when its lines were widened to the header, or a file made again begins with a
		# header of another width than memory counts: the file's rows are padded to it, or its lone keys are rows, so memory follows)
		rows.widened = bool(widened) or readAgain or (remade and matched and self.correctColumnNum != len(header))
		del values
		rows.check()
		return None, rows, queued

	def _openLocked(self, opener, mode=_REWRITE):
		"""``opener(fileName)``, locked for ``mode`` (_lockFile; closed again when the lock fails)."""
		f = opener(self._fileName)
		try:
			_lockFile(f, mode=mode)
			return f
		except BaseException:
			f.close()
			raise

	def _asFar(self, f):
		"""The open, locked file ``f`` as far as it goes now, without what a program that takes no lock is just writing at its end (_settled): half a member reads as
		damage, and a rewrite would leave its rows out. That is no part of it, nor what comes from then on: it stays behind what is written, and the next look reads it."""
		return _UpTo(f, _settled(f, _fileCodec(self._fileName)))

	def _changedSince(self, f):
		"""True when the open file ``f`` may hold more than memory took in: it moved (_movedSince), or holds another
		process's change not read yet (_unseen: _known may then reach past it, as far as a commit looked for damage)."""
		return self._unseen or self._movedSince(f)

	def _movedSince(self, f):
		"""True when the open file ``f`` may not be as this store last read, wrote or looked at it (_known): unknown,
		another file, size or time."""
		st = os.fstat(f.fileno())
		known = self._known
		return (known is None or st.st_size != known[1] or _updateTimeNs(st) != self.externalFileUpdateTime
				or (known[0][1] is not None and _fileIdentity(st) != known[0]))

	def _writeFile(self, sync=True, snapshot=None, commit=False):
		"""_writeFileStarted, unless the exit has let go of the store (False: nothing is written). Nor does a daemon thread of the program's
		begin a rewrite that it asks for by name once the exit is done with the store: nothing would wait for it, and the interpreter's end
		would cut it. What a commit or a clear() needs is written as before: without it rows stayed unwritten, or in the file."""
		if (snapshot is None and not commit and self._exiting and not self._workerRuns() and threading.current_thread().daemon
				or not self._startWrite()):
			return False
		try:
			return self._writeFileStarted(sync, snapshot, commit)
		finally:
			self._endWrite()

	def _writeFileStarted(self, sync=True, snapshot=None, commit=False):
		"""Write memory (or ``snapshot()``'s, a clear's) over the legacy file, whole (a compressed file as whole members;
		written over the file, then cut to its end): True when all of it is on disk, False when the file could not be
		opened or locked (reported); what stops it raises.

		The file is locked before anything is read and until all of it is on disk. Another process's change is taken
		in first (``sync``; 'appended': only what was appended, _takeAppended; False: overwritten with a warning; None, a
		clear: not looked for) and again if it lands while the rows are taken; while the file is damaged it is merged by the
		merge rule (_syncFrom). What stops the write leaves dirty and deSynced set, and _damaged too, but where it left a file
		that was not damaged as it was (_writeText), the store follows the file, and this was not to go over a change of it and was no mapToFile() or
		hardMapToFile(). The queued rows it writes stay queued until they are on disk, so that a write cut anywhere drops none.
		"""
		def write(sync):
			def removed():
				# Removed (rm, a log rotation): memory is the only copy. Made again whole; what another process writes
				# there meanwhile is merged, whatever file it is. deSynced: tried again if this one is refused, once the
				# refusal wait (_refusalWait) is over, without waiting for the file to keep still for rewrite_interval.
				self.dirty = self.deSynced = self._damaged = True
				self._known, self._unseen = _knownNothing(), False  # merged whatever is there, whichever file it is
			if _noFile(self._fileName):
				removed()
			started = followed = False
			end = None
			try:
				f = self._openLocked(_openUntruncated)
			except Exception as e:
				self._failed('rewrite', f"Failed to open file {self._fileName}: {e}", trace=False)
				self.deSynced = True
				return False
			try:
				if self._unattended():  # the exit let go of the store (abandoned) while this waited for the lock
					return False
				if getattr(f, '_tsvzMade', False):
					removed()  # (since that look: this open made it)
				codec = _fileCodec(self._fileName)
				for attempt in range(3):
					seen = self._asFar(f)
					size = seen.size
					if sync == 'appended' and not self._damaged:
						sync = sync if not self._changedSince(f) or self._takeAppended(seen) else False  # (any other change is written over)
					elif sync is not None and (self._damaged or (sync and (self._changedSince(f) or not _timesTell(f, os.fstat(f.fileno())) and (
							_readAfter(seen, self._known) or [True])[0]))):
						self._syncFrom(seen, True)
					if sync is False and not self._damaged and self._externalChange():
						self.__teePrintOrNot(f"Warning: Overwriting external changes in {self._fileName}",'warning')
					header, lines, queued = snapshot() if snapshot else self._snapshotForRewrite(seen, commit)
					if not sync or self._damaged or attempt == 2 or not self._changedSince(f):
						break
					# A writer that takes no lock appended while the rows were taken: taken in too, and taken again.
					header = lines = None
				if self._remake and not snapshot and size:  # (memory holds what a read took: the rest goes)
					try:
						_specBackupPart(self._fileName, f.fileno(), self.teeLogger)
						self._remake, self._damaged = False, True  # (kept once: a try that fails from here on makes no second copy)
					except OSError as e:
						if not self._damaged:
							raise
						# A try at it has failed already and memory holds the only good copy: a folder that takes no new file would keep it damaged for good.
						_warn(f'TSVZ warning: {self._fileName}: no copy of it could be kept ({e}); it is written all the same', self.teeLogger)
				whole = sync and sync != 'appended' and self.monitor_external_changes and not self._damaged  # (memory is no better a copy than the file. Not where it
				# is to go over what others did there, or a clear has emptied it, nor for mapToFile(): that keeps a row changed in place, which a read would take away)
				started = self._damaged = True
				f.seek(0)
				# In place, over what the file holds (_writeText): no reader meets it emptied, and wherever the write is cut the file says every
				# row. (5.4's in-place write of mapToFile() padded a shorter line with spaces, which readers show as cells.)
				end = _writeLines(f, header, lines, size, codec=codec, path=self._fileName, headed=self.verifyHeader and any(self.header),
								  delimiter=_inLine(self.delimiter, self.encoding or 'utf8', 'replace'),
								  says=_legacySays(self._constructorDefaults, self.correctColumnNum, self.delimiter, self.encoding))  # (as its next start reads)
				f.seek(0, os.SEEK_END)  # (its own bytes end at ``end``: a writer that takes no lock may append after them)
				self._damaged = self._remake = self.deSynced = False
				self.dirty = self._dirty is True  # (by a row deleted or set again since the lines were listed: its line comes behind them)
				# (in one C call: a Ctrl-C caught here, after close(), leaves all of them queued, or none)
				deque(itertools.islice(iter(self.appendQueue.popleft, None), len(queued)), maxlen=0)
				if getattr(lines, 'widened', False) or not self:
					# (no row left: the column count is what the file now says, as a reopen takes it)
					self._readFrom(_UpTo(f, end), True, notes=True)  # (as far as the text: a member that is just being written behind it is no damage)
				elif not snapshot and any(self.defaults[1:]):
					with self._memLock:
						self.defaults = list(self.defaults)  # (a line of the file sets them now, see __init__)
			except BaseException as e:
				if started:
					self.dirty = self.deSynced = True  # made again from memory by the next rewrite
					end = getattr(e, 'wrote', end)  # (what stands behind that is another program's: the next rewrite takes it in, _syncFrom)
					if getattr(e, 'unchanged', False):  # (it is as it was)
						if whole:  # (_known stays, so what others did to the file meanwhile is taken in as ever)
							self._damaged, followed = False, True
						else:  # (memory is to go over what was there; what others have appended behind that is taken in, and nothing that was there before comes back)
							end = size
				raise
			finally:
				try:
					if started:
						# What it wrote, or what stopping it left (the damage): read through the descriptor, before the
						# file is let go of. Its time is noted as this object's own.
						if not followed:
							self._known, self._unseen = _fileKnown(f.fileno(), end), False
						self.externalFileUpdateTime = getFileUpdateTimeNs(self._fileName)
				except Exception:
					self._known = None
				finally:
					try:
						_unlockFile(f)
					finally:  # (closed whatever the unlock did: closing drops the lock, so a signal's exception raised in
						# the unlock, or before this try began, never leaves the file locked under its traceback)
						_closeUnflushed(f)  # a buffer a failed write left is dropped, not written after the unlock
			return True
		return self._underWriteLock(write, sync)

	def _syncFile(self):
		"""Take in another process's change to the legacy file (_syncFrom), reading it as reload() does: under the READ
		lock (_readLock), so another process's rewrite is waited out, never met part way; a read still cut short by
		damage is read again under the write lock, once the READ lock is let go of (_readLocked)."""
		def sync():
			_refuseNoFile(self._fileName)  # (a FIFO that has taken the file's name: the open would wait on it for good, and close() too)
			with _readLock(self._fileName), _openToRead(self._fileName) as f:
				cut = self._syncFrom(f, False)
			if cut:
				self._readLocked(lambda f: self._syncFrom(f, True))
		self._underWriteLock(sync)

	def _readLocked(self, read):
		"""``read(f)`` again with the file open and locked. A read cut short by damage without the lock may have met
		another writer's write in progress, which every writer finishes under the lock; damage still there under it
		stays, and what that read took is known. Not when the file cannot be opened for writing (read-only) or is gone."""
		try:
			f = self._openLocked(lambda path: open(path, 'r+b'))  # removed meanwhile: not made again, empty
		except OSError:
			return
		try:
			read(self._asFar(f))
		finally:
			try:
				_unlockFile(f)
			finally:  # (closed whatever the unlock did: as _writeFileStarted's)
				f.close()

	def _syncFrom(self, f, locked):
		"""Take in what another process changed in the open legacy file ``f``: when it is the same file and still begins
		with the bytes _known says, only what follows is read and applied (_applyAppended), else it is read whole
		(_readFrom). While the file is damaged (the merge rule), any other change is left to the rewrite about to
		start to overwrite, with a warning: memory holds the only good copy. True when, not ``locked``, the read was
		cut short by damage: nothing of it is known, and the caller reads it again under the lock (_readLocked)."""
		seen = getFileUpdateTimeNs(self._fileName)  # before the read: a write landing after it is not noted as seen
		found = None if self._unseen else _readAfter(f, self._known)
		header = None  # True: a row was queued while what follows was read
		# A last line with no newline is read again: what is appended may complete it (a compressed file's appends
		# are members of their own). Not while rows are queued (unless the file is damaged): what follows would go after
		# them in memory, where the file will hold them after it. Nor when a store holds no row (a '#' key is memory only:
		# none of the file's) and the last whole read took no column count from the file (a file with no keyed line yet):
		# its first keyed line sets it, which a whole read takes. (A store emptied at one column is read whole too: a lone
		# key there is a row until a line says otherwise.)
		if (found is not None and (found[2] or self._damaged or _isCompressedFile(self._fileName))
				and (self._damaged or (not self.appendQueue and not self._readWhole
									   and ((self.correctColumnNum != 1 and not self._widthOpen)
											# (one C call, which makes the keys' iterator itself and stops at the first key that
											# is not a '#' key: no thread's set comes into it, and no key past that one is read)
											or not all(map(str.startswith, map(str, itertools.chain.from_iterable(
												map(OrderedDict.keys, (self,)))), itertools.repeat('#'))))))):
			rest, known, _ = found
			if not (locked or _isCompressedFile(self._fileName)):
				whole = _lineWhole(f, rest)
				known[2].update(whole[len(rest):])
				rest, known = whole, (known[0], known[1] + len(whole) - len(rest), known[2])
			header, torn = self._applyAppended(f, rest, self._known[1])
			if header is None:
				cut = torn and not locked  # a member cut short may be an append still being written
				self._known = None if cut else known
				self.externalFileUpdateTime = seen
				return cut
		if self._damaged:
			why = ("another process made it again with a first line that is not this store's header ({!r})".format(header)
				   if isinstance(header, str) else "and they do not follow the bytes the file held then")
			self.__teePrintOrNot(f"Warning: Overwriting external changes in {self._fileName}: they were made while the file was "
								 f"damaged and memory held the only good copy (a rewrite of this object's failed, part way or "
								 f"before it began on damage another writer left), {why}; memory is written over them",'warning')
			return False
		return self._readFrom(f, locked, notes=True)

	def _takeAppended(self, f):
		"""Before mapToFile() or hardMapToFile() writes memory over the open legacy file ``f``: take in what was appended to it
		since this store last read it. A key the program changed since then keeps memory's row, queued or not (a row changed in
		place, one set while memoryOnly was on: a whole read would drop it). False when the file changed in any other way, its
		change cannot be read or is not followed, or ends in a line with no newline or in a member cut short or damaged (what
		is whole before it is taken in): memory is written over it. MemoryError is raised: nothing is written then."""
		try:
			seen, codec = getFileUpdateTimeNs(self._fileName), _fileCodec(self._fileName)
			known = self._unseen[0] if self._unseen else self._known
			found = _readAfter(f, known) if self.monitor_external_changes else None
			if found and (found[2] or codec or found[0][:1] in (b'', b'\n')):  # (else it may go on the last line)
				f.seek(0)
				read = f.read(known[1])
				read = self._readLines((_decodeMembers(codec, read)[0] if codec else read).split(b'\n'), self.verifyHeader and
									   any(self.header), self.correctColumnNum, self.strict and not self._followedWidening)
				# (else: an empty file got another header, or part of what was appended is not taken in)
				if self._applyAppended(f, found[0], known[1], read) == (None, False):
					self._known, self._unseen, self.externalFileUpdateTime = found[1], False, seen
					return True
		except MemoryError:
			raise
		except Exception:
			pass  # (written over with the one warning, as before 5.20)
		return False

	def _applyAppended(self, f, rest, size, read=None):
		"""Apply ``rest``, what follows the first ``size`` bytes of the open legacy file ``f`` (a compressed one read member
		by member), to memory as a read of the file applies it: the last change of a key wins, a key deleted and set
		again moves to the end, a key still queued keeps memory's row, and with ``read``, what those first bytes say
		(_readLines; _takeAppended), so does one memory holds otherwise, and a last line with no newline is left out (``torn``);
		a warning then says for how many such keys what was appended differs.
		Returns ``(header, torn)``: ``header`` None when
		applied; else, after bytes that hold nothing, their first line, which is not this store's header (an append to
		an empty file writes it first), or True when a row was queued meanwhile (not while the file is damaged): what
		follows would go before it in memory. ``torn`` when a compressed member is cut short or does not decode."""
		codec = _fileCodec(self._fileName)
		reporter = _Reporter(self._fileName, self.teeLogger)
		damage = None
		try:  # what it notes is reported however it ends
			if codec:
				rest, damage = _decodeMembers(codec, rest)
				if damage:
					reporter.note('damaged', None, 'compressed stream another process appended is damaged ({}); the rest is '
								  'read'.format('; '.join(damage)))
			if read:  # (not a line still being written: read as it stands, a key alone deletes that key's row)
				whole = rest.rfind(b'\n') + 1
				rest, damage = rest[:whole], damage or whole < len(rest)
			if any(self.header) and self.verifyHeader and _holdsNothing(f, codec, size):
				first, _, rest = rest.partition(b'\n')
				line = first.decode(self.encoding or 'utf8', errors='replace').rstrip()
				if first and not _headerMatches(self.header, line, self.delimiter):
					return line, False
			defaults = list(read[2] if read else self.defaults)
			given = None if read and (self._readWhole or self.defaults != defaults) else self._givenDefaults  # (None: the program's stay)
			changes = _TSVZedMerge(self, self.correctColumnNum, [''] + defaults[1:])  # (a line that sets defaults puts its key there)
			width = _legacyReadLoop(io.BytesIO(rest), '', changes, self.correctColumnNum, 0,
									self.strict and not self._followedWidening,  # (as the whole read took this file)
									self.delimiter, changes.defaults, False, self.encoding, reporter)[0]
		finally:
			reporter.flush()
		with self._memLock:
			# No set or delete is half done, or made in here (_StoreLock).
			if self.appendQueue and not self._damaged and not read:
				return True, False
			queued = set(row[0] for row in _listed(self.appendQueue) if row)  # (a list: as in _dropQueued)
			over = 0  # (with ``read``: the keys memory keeps otherwise than they were appended)
			if changes.dirty:
				self._twice = not self._remake  # (not over damage: _readFrom)
			for key, (row, readded) in changes.items():
				held = dict.get(self, key)
				if key in queued or (read and read[0].get(key) is not (None if held is None else True)):
					if read and row != held:
						over += 1
					continue
				if row is None:
					if held is not None:
						OrderedDict.__delitem__(self, key)  # not OrderedDict.pop: on 3.6 it calls TSVZed.__delitem__
						self._twice = not self._remake  # (not over damage: _readFrom)
				else:
					if held is not None:
						self._twice = not self._remake
					OrderedDict.__setitem__(self, key, row)
					if readded:  # deleted and set again: a read of the file has it at the end, not in its old place
						OrderedDict.move_to_end(self, key)
			if changes.defaults[0] and DEFAULTS_INDICATOR_KEY not in queued and self._givenDefaults is given:
				self.defaults = changes.defaults  # (not when setDefaults() gave others during the read: they stay)
			if self.correctColumnNum == -1 and width > 0:  # (the count what follows took; a '#' key's row gives none)
				self.correctColumnNum = width
		if over:
			self.__teePrintOrNot(f"Warning: Overwriting external changes in {self._fileName}: what was appended since it was last "
								 f"read differs for {over} key(s) this program has changed; the program's rows are written", 'warning')
		if self.verbose:
			self.__teePrintOrNot(f"Read what another process appended to {self._fileName}: {len(self)} records")
		return None, bool(damage)

	def _readFrom(self, f, locked, notes=False):
		"""Make memory what the open legacy file ``f`` holds (None: no file), with the queued rows replayed on it. It is
		read apart from memory, then memory is changed in place under _memLock, never emptied (a key the file still
		holds is never missing for another thread) and takes the file's order. _known is then the bytes read.
		``notes``: keep the '#' keys memory holds, which no file does (_withNotes), as every read the program did not ask for
		does: it follows another process's change, or a line 1 this store widened. reload() drops them (5.20)."""
		seen = getFileUpdateTimeNs(self._fileName)  # before the read: a change during or after it is seen by the next check
		given = self._givenDefaults
		loaded = _TSVZedLoad(self, self._givenColumns, [''] + given[1:])  # (as the first read did; a line that sets defaults puts its key there)
		width = -1
		known = _knownNothing()
		damaged = False
		widened = False
		if f is not None:
			codec = _fileCodec(self._fileName)
			reader = _HashingReader(f)
			job = self._loadJob
			if job is not None:  # (reload()'s job: _call swaps the reader's file for _STOPPED once its waiter left)
				self._loadReader = reader
				if job[5]:
					raise _LoadStopped
			reporter = _Reporter(self._fileName, self.teeLogger)
			try:
				f.seek(0)
				size = os.fstat(f.fileno()).st_size
				if _holdsNothing(f, codec, size):
					reader.read(size)  # no line: an empty store with its header; only the bytes looked at are known
				else:
					_requireCodec(codec)
					stream = _openStreams(codec, reader) if codec else reader
					try:
						start = _legacyReadHeader(stream, self._fileName, self.header, self.verifyHeader, self.verbose,
												  self.teeLogger, self.strict, self.delimiter, -1, self.encoding, reporter,
												  widening=True, said=self._mismatchSaid)
						if start is not None:
							# (the rows of a file another program widened are read loose, padded, the file untouched: a strict
							# reader would drop every row narrower than the new count, and a rewrite then delete them)
							widened = start[0] > len(self.header)
							width = _legacyReadLoop(stream, self._fileName, loaded, start[0], start[1], self.strict and not widened,
													self.delimiter, loaded.defaults, False, self.encoding, reporter, waits=not locked)[0]
					finally:
						if codec:
							stream.close()
				# Read up to damage without the lock: maybe a whole rewrite still being written, so not known. Under it,
				# the damage stays: the bytes after it are known as they are (what follows them is read on from there).
				damaged = reporter.has('damaged')
				cut = not locked and damaged
				if locked and damaged:
					while reader.read(1 << 20):
						pass
			finally:
				reporter.flush()
			known = None if cut else (_fileIdentity(os.fstat(f.fileno())), reader.size, reader.digest)
		with self._memLock:
			# No set or delete is half done, or made in here (_StoreLock). What is
			# queued is not in the file (appends take writeLock, held here): replayed on what was read, as reading it
			# once appended will, so memory stays what the file will hold.
			if width > 0:
				loaded.columns = width  # (the queue is replayed as reading it back will: at the width the read took)
			elif self.correctColumnNum == 1:
				loaded.columns = 1  # (no line read, an emptied store: its rows read back at one column, not as deletions)
			loaded.replay(_listed(self.appendQueue))
			self._replaceRows(self._withNotes(loaded) if notes else loaded)
			if self._givenDefaults is given:  # (not when setDefaults() gave others during the read: they stay)
				self._readWhole = False
				self.defaults = loaded.defaults if loaded.defaults[0] else given
			self._twice = loaded.dirty and not damaged  # (a rewrite over damage drops what lies behind it: only when asked for)
			self._followedWidening = widened
			self._widthOpen = width <= 0
			if width > 0:
				self.correctColumnNum = width  # the column count the read took (the header's, when line 1 holds it)
			elif self.header and any(self.header) and self.verifyHeader:
				self.correctColumnNum = len(self.header)  # (no keyed line: the header's, which the next line written follows)
			elif len(self._givenDefaults) > 1:
				self.correctColumnNum = len(self._givenDefaults)  # (no keyed line: what the store's reader will take)
			elif loaded:
				self.correctColumnNum = len(next(iter(loaded.values())))
			elif self.correctColumnNum != 1 or not self._constructed:  # (the constructor's 1 is correctColumnNum=, no fact of the file)
				self.correctColumnNum = -1
			# (else a one-column file another process emptied: a lone key stays a row, until a line says otherwise, _syncFrom)
		self._known, self._unseen = known, False
		self._damaged = False  # memory is what the file holds, damaged or not
		self._remake = locked and damaged
		self.externalFileUpdateTime = self.lastUpdateTime = seen
		self.deSynced = False  # memory is the file again: a change seen before needs no rewrite
		return known is None and f is not None

	def _withNotes(self, rows):
		"""``rows``, what a whole read of the file gave with the queue replayed, and among them the '#' keys memory holds: each
		stays before the first row of ``rows`` that memory lacks or holds in another order, and else where memory had it. With
		nothing queued that is where following the change line by line leaves it; a row still queued is read after another
		process's rows, so a '#' key set after it can end up before it. The caller holds _memLock."""
		held = list(OrderedDict.items(self))
		notes = [(i, key, row) for i, (key, row) in enumerate(held) if str(key).startswith('#')]
		if not notes:
			return rows
		notes.reverse()  # (taken from the end)
		place = {key: i for i, (key, _) in enumerate(held)}
		merged, last = OrderedDict(), -1
		for key, row in rows.items():
			i = place.get(key, -1)
			last = i if i > last else len(held)  # (no longer in memory's order: past the rows left in place)
			while notes and notes[-1][0] < last:
				merged.__setitem__(*notes.pop()[1:])
			merged[key] = row
		merged.update(note[1:] for note in reversed(notes))
		return merged

	def _replaceRows(self, rows):
		"""Make memory hold the mapping ``rows`` in its order, changed in place, never emptied: a key both hold is never
		missing for another thread meanwhile (a reload). The caller holds _memLock."""
		for key in [key for key in OrderedDict.__iter__(self) if not dict.__contains__(rows, key)]:
			OrderedDict.__delitem__(self, key)
		for key, row in rows.items():
			OrderedDict.__setitem__(self, key, row)
		if list(OrderedDict.__iter__(self)) != list(rows):  # another order: the keys take it, one at a time
			for key in rows:
				OrderedDict.move_to_end(self, key)

	def _rewritten(self):
		"""What mapToFile and hardMapToFile do once _writeFile wrote every row; True."""
		if self.verbose:
			self.__teePrintOrNot(f"{len(self)} records written to {self._fileName}")
			self.__teePrintOrNot(f"File {self._fileName} size: {os.path.getsize(self._fileName)}")
		self._accepted()
		self._worked('rewrite')
		return True

	def hardMapToFile(self):
		if self._spec:
			_warnOnce(self, 'hardMapToFile()', self._fileName,
					  'hardMapToFile() is ignored for .tsvz; behaviour undefined; use scrubTabularFile for archival compaction',
					  self.teeLogger)
			return self
		self._call(self._hardMapToFile, 'appended', True)
		return self

	def _hardMapToFile(self, sync=False, explicit=False, commit=False):
		"""hardMapToFile(); ``sync``: see _writeFile, ``explicit``: see _refuse, ``commit``: see _snapshotForRewrite. True
		when the file is written."""
		try:
			return self._writeFile(sync=sync, commit=commit) and self._rewritten()
		except TSVZEncodeError as e:
			self._refuse('hardMapToFile()', e, explicit)
		except Exception as e:
			self._failed('rewrite', f"Failed to write at hardMapToFile() to {self._fileName}: {e}")
			self.deSynced = True
		return False
	
	def mapToFile(self):
		if self._spec:
			_warnOnce(self, 'mapToFile()', self._fileName,
					  'mapToFile() is ignored for .tsvz; behaviour undefined; use scrubTabularFile for archival compaction',
					  self.teeLogger)
			return self
		self._call(self._mapToFile, 'appended', True)
		return self

	def _mapToFile(self, sync=False, explicit=False):
		"""mapToFile(); rewrite() calls it with ``sync`` (see _writeFile), ``explicit``: see _refuse. True when the file
		is written."""
		if _isCompressedFile(self._fileName):
			return self._hardMapToFile(sync, explicit)  # a compressed file is rewritten whole; it reports its own errors
		try:
			return self._writeFile(sync=sync) and self._rewritten()
		except TSVZEncodeError as e:
			self._refuse('mapToFile()', e, explicit)
			return False
		except Exception as e:
			if self._failed('rewrite', f"Failed to write at mapToFile() to {self._fileName}: {e}", retry=False):
				self.__teePrintOrNot("Trying failback hardMapToFile()")
			self.deSynced = True
			return self._hardMapToFile(sync, explicit)

	def checkExternalChanges(self):
		# (no early return when deSynced: the writer thread's tick may be reading the file as another process's append lands,
		# and clear it on the bytes it saw; a caller's check then looks at the file itself)
		if not self.monitor_external_changes:
			return self
		if self._spec:
			if self._specLoaded and self._specExternalChanged():
				self.deSynced = True
				if self.verbose:
					self.__teePrintOrNot(f"External changes detected in {self._fileName}")
			return self
		self._call(self._checkExternalChanges)
		return self

	def _checkExternalChanges(self):
		"""checkExternalChanges() for a legacy file, on the writer thread: never in the middle of this object's own write."""
		if self._externalChange():
			self.deSynced = True
			if self.verbose:
				self.__teePrintOrNot(f"External changes detected in {self._fileName}")

	def _call(self, fn, *args):
		"""``fn(*args)``, run on the store's writer thread while this one waits. A KeyboardInterrupt stops the wait: a
		write the thread has begun is finished, one it has not begun is taken back (its rows stay queued), and a load
		stops (5.15). Run here on that thread itself, or in this thread when it is not running (after close, in a forked
		child: _runHere)."""
		if self.appendThread is threading.current_thread():
			return fn(*args)
		if not self._workerRuns():
			return self._runHere(fn, args)
		self._memLock.letGo()  # (no section waits for the writer thread, which may need the lock: a hold is a Ctrl-C's)
		job = [fn, args, _Flag(), None, None, False]  # fn, args, done, result, error, stop (its waiter left: a load stops)
		try:  # (from before the job is queued: a Ctrl-C between the two would leave it to run)
			self._requests.append(job)
			self._wake.set()
			if self._waitFor(job):
				return self._runHere(fn, args)  # (the thread stopped before it took the job)
		except BaseException:
			# A Ctrl-C ended the wait. A job not started is taken back: it never runs, so a clear() cannot come after rows
			# the program sets once it caught the Ctrl-C (5.14 ran it later). Not at exit, where queued and running writes
			# are finished. A load under way stops at its next read and changes nothing (_LoadStopped), so the writer
			# thread lets go of the interpreter and the program ends.
			job[5] = True
			if not self._exiting:
				try:
					self._requests.remove(job)
				except ValueError:
					pass  # started (a write runs to its end; a load stops), or never queued
			reader = self._loadReader
			if reader is not None and self._loadJob is job:
				reader.f = _STOPPED  # (a loose load: its next read stops it; nothing is tested per line)
			raise
		if job[4] is not None:
			raise job[4]
		return job[3]

	def _runHere(self, fn, args):
		"""``fn(*args)`` in this thread, for a store whose writer thread does not run (after close(), in a forked child):
		one job at a time, as that thread runs them. A call that a signal handler (or anything else run inside the job,
		such as a teeLogger) makes to this store, on the thread where its job runs, is put off: it joins the job's line
		and is made as soon as the job ends, however it ends unless a Ctrl-C ended it, after any put off before it, and
		returns ``self`` meanwhile (5.17). Run inside the job, it took writeLock again, which the job holds through its
		write, and waited for ever (5.14 to 5.16: a handler's commit, reload(), clear() or rewrite(), or a move that
		follows the file, landing inside a forked child's or a closed store's own write); between the job's locked steps it
		ran in the middle of the job, which a writer thread, one job at a time, never does. A store with a writer thread
		hands its jobs to it, and a handler's call waits there for the job under way, as another thread's does (handlers
		run on the main thread, which hands that thread its jobs).

		The line is a local of the job's own frame (_runJob's), where _jobHere finds it, not an attribute of the store:
		- another thread must not drain it: kept on the store, a second thread's call took the calls this thread's job
		  had put off and made them ahead of the rest of that job (a move before the follow it came after, which undid
		  another writer's change of the row: the 5.17 final review's second opinion);
		- a process forked inside the job must not find it: it inherits the stack, and the fork mark the frame keeps
		  (_forkReset when the job began) is how _jobHere tells it from the process the job began in (a commit there
		  wrote nothing), and the drain (_drain) is made only in the process the job began in: a process forked inside
		  the job that returns from the handler goes on with its copy of the job, and must not make its parent's calls
		  again (a clear() put off there emptied the file of the rows the parent wrote after it).
		The line is drained from here, once the job's frame is gone: a call that lands as that frame ends still joins the
		line, and one that lands after it runs as a job of its own.

		The calls put off are made as jobs of their own, and their callers have gone on, so an error is reported, not
		raised. A KeyboardInterrupt goes up, and drops the calls it did not reach (a commit's rows stay queued; a put-off
		reload, rewrite, move or clear is not made, the handler having been told it was done), as a running store's _call
		takes back a job it has not begun. One that ended the job drops them all, since it was cut where the job was: until
		5.20 a write cut just as it took writeLock left it held (on Python 3.6 to 3.9 one cut as it ends still can:
		docs/limitations.md), and a put-off call made while the Ctrl-C goes up would wait for it for ever. A SystemExit
		(sys.exit()) still drains: a forked child that ends that way runs no exit hook, so the drain is what writes the
		handler's row. What the job's frame leaves open is not the locked file: a write is under its clean-up from the
		step that takes the file, and closes it whatever cut the clean-up (_openLocked, _commitOnceStarted,
		_writeFileStarted, _readLocked), so the drain's commit finds the file free, as a program's own except clause that
		commits again does (the 5.17 build waited for ever for the lock the cut write's traceback held)."""
		line = self._jobHere()
		if line is not None:
			line.append((fn, args))
			return self
		line, fork = deque(), self._forkReset
		try:
			return self._runJob(fn, args, line, fork)
		except KeyboardInterrupt:
			line.clear()
			raise
		finally:
			self._memLock.letGo()  # (a hold a Ctrl-C left in the job's sections)
			self._drain(line, fork)

	def _drain(self, line, fork):
		"""Make the calls put off inside a job (_runHere's ``line``), each as a job of its own, in the process the job began
		in (``fork``: the store's fork mark when it began). A method, not a loop in _runHere's finally: Python 3.12 leaves the
		back jump of a loop in a finally out of the exception table, so a Ctrl-C there skipped the finally's cleanup (as in
		_waitFor)."""
		while line and fork == self._forkReset:
			fn, args = line.popleft()
			try:
				self._runJob(fn, args, line, fork)  # (not _runHere: one put off inside it joins the line)
			except Exception as e:
				self.__teePrintOrNot(f"Failed at {getattr(fn, '__name__', fn)}() for {self._fileName}, a call made inside this "
									 f"store's own write (a signal handler's) and put off until it ended: {e!r}",'error')

	def _runJob(self, fn, args, line, fork):
		"""The frame where _runHere runs a job: _jobHere looks for it on the thread's stack, and reads its locals. ``line``:
		the calls put off inside it (and inside the jobs that make them); ``fork``: the store's fork mark when it began."""
		return fn(*args)

	def _jobHere(self):
		"""The line of calls put off inside this store's job that runs in this thread below the caller (_runJob's frame on
		its stack), or None. The caller is a signal handler (or a teeLogger) that the job ran. The stack says so, so no
		mark is kept that a Ctrl-C could leave set (one would put off every later call, and nothing would write them).

		A frame counts when it is this store's job (``self``: another store's job, or a nested store's, is not), on this
		thread's stack (another thread's is not there), and begun in this process: a process that forks inside a job (a
		handler's ``os.fork()``, ``multiprocessing``'s fork start method) inherits the stack with the frame, but the write
		below it is its parent's, and a call put off there would wait in a line that nothing in the new process drains.
		The fork hook gives that process's store a new mark, which tells it from the frame's. (A closed store has no
		hook: a process forked inside its job keeps the store's mark (None, or the pid of the forked child whose store
		was closed), finds the frame, and its calls are put off until the write it returns into ends, and lost if it ends in the
		handler by os._exit(), where 5.16's waited for ever on the writeLock it inherited held. docs/limitations.md.)"""
		code = TSVZed._runJob.__code__
		frame = sys._getframe(1)
		while frame is not None:
			if frame.f_code is code:
				local = frame.f_locals
				if local.get('self') is self and local.get('fork') == self._forkReset:
					return local.get('line')
			frame = frame.f_back
		return None

	# The wait's loop is a method of its own: Python 3.12 to 3.14 leave a loop's back jump inside a try block out of the
	# exception table, so a Ctrl-C there (a real signal lands at the back jump, in the few instructions after a step of
	# the wait timed out) skipped _call's take-back of the job. A call is covered: the KeyboardInterrupt goes up through
	# it as anywhere else.
	def _waitFor(self, job):
		"""Wait for the writer thread to finish ``job``, in steps: a Ctrl-C stops the wait on every platform. True when the
		thread stopped before it took the job, which is then taken back for the caller to run itself; and in a child that
		a signal handler forked inside this wait, where no writer thread will ever take it (the fork hook dropped the
		parent's jobs, _afterFork): 5.14's child ran it itself; until the 5.15 final review, it waited for ever."""
		while not _waited(job[2], 0.1):
			if not self._workerRuns():
				try:
					self._requests.remove(job)
				except ValueError:
					if self._workerPid == os.getpid():
						continue  # (the writer thread took it, and sets its flag however it ends)
				return True
		return False

	def _workerRuns(self):
		"""True while the writer thread runs and takes jobs: until the end of _appendWorker, not Thread.is_alive() (on
		Python 3.9 to 3.12 a KeyboardInterrupt in Thread.join() marks a running thread stopped); False in a forked
		child, and once the exit has let go of the store (_letGo): then every write runs in the thread that asks for
		it (the interpreter waits for it, but for a daemon thread: _writeFile), and no job waits for the writer thread, which may wait to read (the
		exit itself gives it a moment to end, _giveAMoment)."""
		return not self._letGo and not self._workerDone.is_set() and self._workerPid == os.getpid()

	def _unattended(self):
		"""True on the writer thread once the exit has let go of the store: it starts no write of its own (its tick's
		commits and rewrites, its last commit), and one that was waiting for the file lock writes nothing once it gets
		it, so the interpreter's end never cuts a write short."""
		return self._letGo and threading.current_thread() is self.appendThread

	def _startWrite(self):
		"""Note a write job or a write starting, so the exit waits for it (_atExit); False, and nothing noted, on the
		writer thread once the exit has let go of the store (_unattended). A write another thread asks for after that
		runs in that thread (_workerRuns) and is written, but for a daemon thread's rewrite (_writeFile). It takes _memLock and shuts no gate, as _endWrite does: nothing
		a change is made from changes here, and a gate shut at every commit would have changes made again (_StoreLock)."""
		lock = self._memLock
		_SectionLock.__enter__(lock)
		try:
			if self._unattended():
				return False
			self._writing += 1
			return True
		finally:
			lock.__exit__()

	def _endWrite(self):
		lock = self._memLock
		_SectionLock.__enter__(lock)
		try:
			self._writing -= 1
		finally:
			lock.__exit__()

	def _runRequests(self):
		"""Run, on the writer thread, the jobs _call handed it, in order. A job that writes (all but reload's and
		checkExternalChanges') is not started once the exit has let go of the store."""
		while True:
			try:
				job = self._requests.popleft()
			except IndexError:
				return
			writes = job[0] not in (self._reload, self._specReload, self._checkExternalChanges)
			try:
				if writes and not self._startWrite():
					job[3] = None
				else:
					try:
						self._loadJob = job if job[0] in (self._reload, self._specReload) else None  # (only a load stops)
						job[3] = job[0](*job[1])
					finally:
						self._loadJob = self._loadReader = None
						if writes:
							self._endWrite()
			except BaseException as e:
				job[4] = e
			job[2].set()

	def _appendWorker(self):
		try:
			self._appendWork()
		finally:
			self._workerDone.set()

	def _appendWork(self):
		busy = _specClock()  # when the store last had something to do
		while True:
			self._wake.clear()  # (before the looks at the stop and at the jobs: one that comes after them sets it again)
			if self.shutdownEvent.is_set():
				break
			if self._requests:
				self._runRequests()
				busy = _specClock()  # (a program that asks for something is not idle)
			try:  # nothing stops the thread: the store would stop writing
				if not self.memoryOnly:
					self.checkExternalChanges()
					if self.appendQueue or self.deSynced:
						busy = _specClock()
					if self._spec:
						self._specSync()
					elif not self._failing('sync'):
						self._rewrite(background=True)  # it waits after a failed rewrite itself, but never to take in a change
				# Also to a file a failed rewrite damaged: the rewrite that makes it again merges them back as they
				# are, in their order among another process's appends (the last writer wins). And what was queued before memoryOnly was
				# set: written at the close, it would go over what another process has set since (5.29).
				if not self._failing('append'):
					self.commitAppendToFile()
			except Exception as e:
				self._failed('sync', f"Failed to write at sync() to {self._fileName}: {e}")
			self._rest(busy)
		self._runRequests()
		if self.verbose:
			self.__teePrintOrNot(f"Append worker for {self._fileName} shut down")
		self.commitAppendToFile()

	def _rest(self, busy):
		"""The writer thread's wait between two ticks, append_check_delay; a job ends it. A store that has had nothing to do
		since ``busy`` waits one part in _IDLE_SHARE of that time where that is longer, up to _IDLE_DELAYS delays and
		_IDLE_WAIT, so one that has just been used is looked at as often as ever. The first line queued ends that longer
		wait (_rouse), and the tick then comes when it was due at append_check_delay: rows reach the file as soon, and as
		many in one commit, as if the thread had not slept. A part of a .tsvz store that another program has begun, which the
		looks left out would have found, is read first: the rows then go to it (spec §17.7). Any other change is read in the
		tick, once they are written."""
		delay, now = self.append_check_delay, _specClock()
		quiet = min((now - busy) / _IDLE_SHARE, delay * _IDLE_DELAYS, _IDLE_WAIT)
		if quiet <= delay:
			self._wake.wait(delay)
			return
		self._idle = True  # (before the look at the queue: a line queued meanwhile is seen there, or its set sees this)
		woken = self.appendQueue or self._wake.wait(quiet)
		self._idle = False
		if woken:
			self._wake.clear()  # (before the looks: a job, or the stop, that comes after them sets it again)
			if self._spec and not self.memoryOnly and (self.appendQueue or self._requests):  # (the stop alone needs no read)
				held = [os.path.basename(part) for part in self._parts]  # (the names: an os.chdir() can change the rest)
				if any(os.path.basename(part) not in held for part in _storeParts(self._fileName)[0]):
					self.deSynced = True
					self._specSync(commit=False)
			if not (self._requests or self.shutdownEvent.is_set()):
				self._wake.wait(delay - (_specClock() - now) % delay)

	def _rouse(self):
		"""Wake the writer thread, which waits with nothing to do (_rest), after a change (one kept in memory only queues no
		line: its wake costs an early tick). A Ctrl-C in here costs a queued line at most what is left of the wait."""
		self._idle = False  # (first: the lines queued before the thread runs again need not wake it)
		self._wake.set()

	def commitAppendToFile(self):
		if self._spec:
			return self._call(self._specCommit)
		return self._call(self._commit)

	def _commit(self):
		"""commitAppendToFile() for a legacy file, under writeLock and the file lock. The rows stay queued until they are
		on disk (a merge keeps memory's row for a queued key). When the file held what _known says, what it appended
		is known too and its time noted; else another process's change is still to be taken in (in a compressed file,
		what it appended is first looked at for damage: then the file is made again from memory)."""
		if self._commitOnce() == 'remake':
			self._commitOnce()  # the lock let go of: the file is made again from memory
		return self

	def _rewriteAllowed(self):
		"""False while a rewrite was refused or failed lately (the background writer's back-off), unless the store is
		closing (its last try)."""
		return self._closing or not self._refusalPending() and not self._failing('rewrite')

	def _remakeDue(self):
		"""True when the next commit makes the file again from memory (_remake), unless held back (_rewriteAllowed)."""
		return self._remake and self._rewriteAllowed()

	def _dropQueued(self):
		"""True when a drop item (_DropKey) is queued: the next commit rewrites, as soon as it may (_rewriteAllowed)."""
		return any(isinstance(row, _DropKey) for row in _listed(self.appendQueue))  # (listed in one call)

	def _commitOnce(self):
		"""_commitOnceStarted, unless nothing is queued or the exit has let go of the store (nothing is written)."""
		if not self.appendQueue or not self._startWrite():
			return self
		try:
			return self._commitOnceStarted()
		finally:
			self._endWrite()

	def _commitOnceStarted(self):
		"""_commit(), once: 'remake' when another writer's change it read under the lock is damage (_remakeDue), or when the
		file was removed just before it was opened: either way the next one makes it again from memory."""
		if not self.appendQueue:
			return self
		missing = not os.path.exists(self._fileName)
		dropping = self._dropQueued()
		if self.memoryOnly and (missing or dropping or self._remakeDue()):  # (queued before it was set. Only a rewrite could write them, from a
			# memory that holds what is not to be written)
			self.__teePrintOrNot(f"{len(self.appendQueue)} change(s) made before memoryOnly was set are not written to {self._fileName}",'warning')
			self.appendQueue.clear()
			return self
		if missing or self._remakeDue() or (dropping and self._rewriteAllowed()):
			# Removed (rm, a log rotation): memory is the only copy, so the file is made again from it, as a rewrite
			# makes it, not begun with these rows alone (the next read would then drop every other row from memory).
			# Damaged (_remake): made again too; a rewrite refused, these rows are appended.
			# A drop item says what no line can: the rewrite takes its key's lines out (and writes the queue).
			if self._hardMapToFile(sync=self.monitor_external_changes if dropping and not missing else True, commit=True):
				self._worked('append')
				return self
			if missing:
				return self
			self.dirty = True  # failed or refused: the rewrite that gets through makes the file again

		def append():
			known = looked = None
			try:
				if self.verbose:
					self.__teePrintOrNot(f"Commiting {len(self.appendQueue)} records to {self._fileName}")
				codec = _fileCodec(self._fileName)
				_requireCodec(codec)
				# The file itself, compressed or not (_appendOpen compresses). Never made here: a file with these rows alone
				# would read as another process's, which has none of memory's others.
				f = self._openLocked(_openToAppend, mode=_APPEND)
			except FileNotFoundError:
				return 'remake'  # (removed since the look above)
			except Exception as e:
				self._failed('append', f"Failed to open file {self._fileName}: {e}", trace=False)
				self.deSynced = True
				return self
			try:
				if self._unattended():  # the exit let go of the store (abandoned) while this waited for the lock
					return self
				known = None if self._changedSince(f) else self._known
				if known and known[1] and not codec:
					f.seek(known[1] - 1)
					if f.read(1) == b'\0':  # (a last line that ends in zero bytes, as a loss of power can leave it, reads otherwise with the end that this append gives it: the file is read anew, _readAfter)
						known = None
				if known is None and codec and not self._damaged and self.monitor_external_changes:
					# Damage in the first member of a compressed file stops the reads of 5.30 and older (L5): rows appended after it would
					# be read by none of them. What another process appended after the
					# bytes this store knows is looked at; damaged (or not after them), the file is read now, under the lock,
					# and made again from memory (_remakeDue).
					# With no damage the mark moves past what was looked at and what this commit writes (below), the
					# change still unread (_unseen: the next read is whole), so the next commit looks only at what is
					# appended after it, and at nothing where the file kept still. It looked from the old mark every
					# time: a forked child, which has no tick to read the change, decoded more at each commit (5.16: 0.76
					# ms, then 5.02 ms by its 4,000th, on a 2,000-row .tsv.gz whose parent had written once).
					if self._unseen and not self._movedSince(f):
						looked = self._known  # (as this store's last commit looked at it and left it)
					else:
						seen = self._asFar(f)
						found = _readAfter(seen, self._known)
						if found is None or _decodeMembers(codec, found[0])[1]:
							try:
								self._syncFrom(seen, True)
							except Exception as e:  # the rows are appended all the same
								self._failed('sync', f"Failed to read {self._fileName}: {e}", trace=False)
							if self._remakeDue():
								return 'remake'  # the lock is let go of first (finally)
							known = None if self._changedSince(f) else self._known
						else:
							looked = found[1]
				if self._remake and not self._damaged and not self._refusalPending():
					# Appended after damage, the file not made again (that failed, or waits out its
					# back-off): memory holds the only good copy, as after a rewrite that fails part way (the merge rule).
					self.dirty = self.deSynced = True
					self._damaged, self._unseen = True, False
				elif self._remake:
					self.dirty = True  # appended after the damage while a remake is refused: the next rewrite makes it again
				if known is None and not self._damaged:
					# Another process's change is not known until it is read: the next tick reads all of it, whatever
					# the file's time says (a time that ticks coarsely may not have moved).
					self._unseen, self.externalFileUpdateTime = self._unseen or (self._known,), 0
				rows = _listed(self.appendQueue)  # (in one step: a set only appends)
				if not (dropping and self._closing):
					# (closing with no drop item seen above: one queued since is for the next commit, which makes the rewrite it needs, 5.29)
					# Only what comes before a drop item: a row after it must stay after the lines the drop takes out.
					rows = list(itertools.takewhile(lambda row: not isinstance(row, _DropKey), rows))
				chunks = []
				for row in rows:
					if isinstance(row, _DropKey):
						# The store's last try, and its rewrite did not go through: its row goes on being in the file.
						self.__teePrintOrNot(f"The delete of {row[0]!r} in {self._fileName} is not written: a line cannot say it in a "
											 f"one-column file, and the rewrite that would was refused or failed (reported)",'error')
						continue
					try:
						chunks.append(_encodeRow(_sanitize(row,delimiter=self.delimiter),self.delimiter,self.encoding,self.errors,self.header)+b'\n')
					except TSVZEncodeError as e:
						# A row changed in place after it was set. It is not written, but it must not take
						# the good rows with it: those are written. A rewrite stores it once it can be.
						self.dirty = True
						self.__teePrintOrNot(f"Refused at commitAppendToFile() to {self._fileName}: {e}; the row is not appended, the others are",'error')
				if chunks:
					# An existing empty file (a rewrite cut short, of this object's or another's) gets the header first,
					# as creating it writes it; L1: a hand-edited last line is terminated instead of glued onto.
					reporter = _Reporter(self._fileName, self.teeLogger)
					written = []
					try:
						_appendOpen(f, b''.join(chunks), codec, (lambda: self._headerLine(f)) if any(self.header) else None, 'newline',
									reporter, wide=_storeWide(self), written=written)
						_fsync(f.fileno())  # a sync that fails fails the append: the rows stay queued
					finally:
						reporter.flush()
					mark = known if known is not None else looked if self._unseen else None  # (not once damaged: _known
					# is then what the merge rule takes in after, _syncFrom)
					# (while damaged not past a row of another program that came since the look: the next rewrite finds other bytes there, and writes over all others appended)
					if mark is not None and stat.S_ISREG(os.fstat(f.fileno()).st_mode) and (  # /dev/null holds none of it
							not self._damaged or os.fstat(f.fileno()).st_size == mark[1] + len(written[0])):
						# What it wrote, not what the file now holds: another writer's append that lands meanwhile
						# (one that takes no lock) is still to be read, and one that landed first fails the next look.
						digest = mark[2].copy()
						digest.update(written[0])
						self._known = (_fileIdentity(os.fstat(f.fileno())), mark[1] + len(written[0]), digest)
						self.externalFileUpdateTime = getFileUpdateTimeNs(self._fileName)
				for _ in range(len(rows)):
					self.appendQueue.popleft()  # only those listed: rows queued since stay
				if chunks:
					self._worked('append')
					if self.verbose:
						self.__teePrintOrNot(f"Records commited to {self._fileName}")
			except Exception as e:
				if known is not None and os.fstat(f.fileno()).st_size == known[1]:
					# The append was cut off again (_appendOpen): the file holds what it did, and its time is this
					# store's own, not another process's change.
					self.externalFileUpdateTime = getFileUpdateTimeNs(self._fileName)
				self._failed('append', f"Failed to write at commitAppendToFile to {self._fileName}: {e}")
				self.deSynced = True
			finally:
				try:
					_unlockFile(f)
				finally:  # (closed whatever the unlock did: as _writeFileStarted's)
					f.close()
			return self
		return self._underWriteLock(append)

	def stopAppendThread(self):
		# Stopped already (a second close(), __del__ after a with block, the exit's _sayNotWritten): it does not say so again (5.19),
		# and writes nothing: a loop that empties a closed store in memory keeps its file. What waits in the queue is said once
		# (5.20; a forked child whose first close() said so, _commitsAtClose, says nothing here).
		if self._closed and not self._letGo:
			if self.appendQueue and not self.memoryOnly:
				_warnOnce(self, 'not-written', self._fileName, 'this store is closed, and {} queued change(s) are not written to the '
						  'file (set or deleted after close(), or left by a write that failed); commitAppendToFile() writes '
						  'them'.format(len(self.appendQueue)), self.teeLogger)
			return
		try:
			# Once the exit let go of the store, a close() (another exit handler's) still writes what is queued, here.
			if not self.shutdownEvent.is_set() or self._letGo:
				if not (self._workerRuns() or self._commitsAtClose()):
					pass  # (a forked child that writes nothing at its close: no rewrite or sync either, which wait for the file's lock)
				elif self._spec:
					self._specSync()
					if not self._workerRuns() and self._commitsAtClose():
						self._call(self._specCommit)  # (no writer thread: a forked child's, or the exit let go of the store)
				else:
					self._closing = True
					self._reported = {}  # a failure that lasts to the end is reported once more: nothing tries after it
					try:
						# A damaged file, or one another writer left damaged that rows went after (_remake and _dirty), is
						# tried once more, however lately a rewrite was refused (no failed one's back-off is waited out
						# here either): memory holds the only good copy, and goes with the store. Over damage no row went
						# after, only an explicit call rewrites: the bytes past it hold rows no read reached.
						self.rewrite(force=self.rewrite_on_exit and not self._remake)  # Ensure any final sync operations are performed
						if not self._workerRuns() and self._commitsAtClose():
							self._call(self._commit)  # (no writer thread: a forked child's, or the exit let go of the store)
					except BaseException:
						self._closing = self._exiting  # a Ctrl-C stopped the wait: the store runs on, but not at exit
						raise
			self._finish()
			if not self._closed:
				self._closed = True
				if self.verbose:
					self.__teePrintOrNot(f"Append thread for {self._fileName} stopped")
		except Exception as e:
			self.__teePrintOrNot(f"Failed to stop append thread for {self._fileName}: {e}",'error')
			self.__teePrintOrNot(_traceText(),'error')

	def _afterFork(self):
		"""In a child that fork() made (_storesAfterFork): the store goes on with no writer thread (_workerRuns: the pid).
		Its locks are new, as a thread of the parent's may have held one at the fork and is not here to let go of it
		(its writer thread holds writeLock through each commit's write and fsync). The rows the parent had queued are
		dropped from this copy: the parent writes them, and written here too an older row could land last. What the
		child sets from now on is written by its commitAppendToFile(), and by its close() and normal exit where nothing
		can wait for ever there (_commitsAtClose); a child that ends by os._exit (multiprocessing's do) writes only what
		it commits or closes.

		The file's state is the parent's to mend, as its writes are its to finish: the child takes no _damaged, which a
		rewrite of the parent's under way at the fork sets (or one that failed left), and follows the file as another
		process's store does. Taken, it made the child's close or exit write its fork-time memory over the file (the
		merge rule's "memory is the only good copy", _syncFrom): the parent's later rows lost and its deleted rows back,
		in the file and then in the parent's memory (5.15 final review; 5.14's child waited for ever on its copy of
		writeLock there). The parent holds every row the child's copy does, and its own later ones.

		The child follows the file whatever monitor_external_changes was given (5.16): with it off, a rewrite of the
		child's (a one-column delete's or move's commit, rewrite_on_exit, a due rewrite_interval) wrote its memory over the
		file without reading it, and the rows the parent set after the fork were lost; 5.15's close and exit reached it.

		The rule (5.17): the child keeps its rows and what it knows of the file (_known, _unseen, _remake, the widths,
		dirty), and takes none of the parent's duties to the file (its queue, jobs and load, _damaged, the failed writes
		it is to try again, a refused rewrite's back-off) and none of the settings that assume one writer: monitoring off,
		rewrite_on_exit and rewrite_interval. Taken, the parent's failed rewrite was tried again by the child's close, which
		made the file again from the child's memory; the parent, still damaged, then took that for another writer's change
		it could not merge and wrote over it, and the child's rows were lost (the 5.15 re-review). Its close and exit now
		only append, and the parent's merge rule takes the rows in. So a forked child no longer compacts the file at its
		exit, and does not make the file again after a failed rewrite of the parent's that the parent never gets through
		(a compressed file stays unreadable: docs/limitations.md): a program that wants either calls rewrite(force=True)
		in the child.

		A grandchild learns of an ancestor's hold too (_parentHeldFile holds the warning's text for it): the child's own hook
		had set its _fileObjHeld to False, so its child took it for one that holds nothing, and its exit waited for ever
		for the grandparent's file lock while the grandparent waited for the child (5.15 and 5.16; 5.14 ended there)."""
		self._parentHeldFile = ('its parent held the file (get_file_obj) at the fork' if self._fileObjHeld else
								self._parentHeldFile and 'an ancestor held the file (get_file_obj) at an earlier fork')
		self._fileObjHeld = False
		self.writeLock = threading.Lock()
		self._memLock = _StoreLock()
		self.appendQueue.clear()
		self._requests.clear()
		self._loadJob = self._loadReader = None  # (the parent's writer thread's load, not here: its stop is for it)
		self._writing = 0
		self._damaged = False
		self._failures, self._reported = {}, {}  # (the parent's failed writes are the parent's to try again)
		self._accepted()  # (and its refused rewrite's back-off)
		self.monitor_external_changes = True  # another process, the parent, writes this file: the child follows it
		self.rewrite_on_exit, self.rewrite_interval = False, 0  # (compacting the file is the parent's, which writes it too)
		self._forkReset = os.getpid()

	def _commitsAtClose(self):
		"""True where a store with no writer thread writes at close (stopAppendThread: its queue, and the rewrite or sync
		it makes first): in the process that made it (the exit let go of it), or in a forked child that the fork hook reset
		and whose parent did not hold the file through get_file_obj() at the fork. Elsewhere it writes nothing there, as
		5.14's child did, rewrite_on_exit and a pending sync included (one forked while a parent thread held writeLock
		would wait for ever on its copy; one whose parent holds the file while it waits for the child would wait for the
		parent), and says so once."""
		if self._workerPid == os.getpid() or (self._forkReset == os.getpid() and not self._parentHeldFile):
			return True
		if self.appendQueue:
			_warnOnce(self, 'not-written', self._fileName, 'the rows this forked child set are not written at its close or '
					  'exit: ' + (self._parentHeldFile or 'no fork hook ran in it') + '; commitAppendToFile() writes them',
					  self.teeLogger)
		return False

	def _finish(self):
		"""Stop the writer thread once it has done its jobs and appended the queue; forget the store (_LIVE_STORES)."""
		self.shutdownEvent.set()
		self._wake.set()
		if self.appendThread is not threading.current_thread():
			self._memLock.letGo()  # (as _call)
			while self._workerRuns():
				_waited(self._workerDone, 0.1)  # in steps: a Ctrl-C stops the wait on every platform (not join(): _workerRuns)
		_LIVE_STORES.pop(id(self), None)

	def _followsAtExit(self):
		"""True when the exit makes a rewrite of a legacy file, which may wait to take in another process's change first:
		rewrite_on_exit, or one that is due (_rewrite). (A .tsvz store is never rewritten: only its queue is written.)"""
		return not self._spec and bool(self.rewrite_on_exit or ((self.dirty or self._damaged) and self._rewriteDue()))

	def _atExit(self):
		"""What _stopLiveStores does with a store left running at exit. A store with nothing to write (nothing queued, no
		write job handed to its writer thread or under way there, and no rewrite to make: _followsAtExit) is let go of
		without waiting for that thread, a daemon, which may be waiting for another process's lock to read the file (it gets a
		moment once every store is done with, _giveAMoment): a program whose store waits in its load ends at one Ctrl-C. From then
		on the thread starts no write (_startWrite), so none is cut short as the interpreter ends."""
		self._exiting = True
		with self._memLock:  # (a write ends under it, _endWrite: one that failed has left its flags for this look)
			self._letGo = not (self.appendQueue or self._followsAtExit() or self._requests or self._writing)
		if self._letGo:
			self.shutdownEvent.set()
			self._wake.set()
			_LIVE_STORES.pop(id(self), None)
			return None
		return self.stopAppendThread()
	
	def get_file_obj(self,modes = 'ab'):
		"""The store's file opened in ``modes`` and locked, with writeLock held until release_file_obj() (3.39 API; the
		store's own writes do not use it). 'wb' empties it once locked; for a compressed file 'w' and 'a' modes give
		a writer through its codec over the locked file (a new member at the end for 'a'). None when it cannot be opened or locked (reported).

		'a' modes take the append lock, so on Linux other processes' readers go on while it is held (with flock,
		elsewhere, they wait); 'r' without '+' the read lock, as a reader does (readers go on, and on Linux appends, until a rewrite
		waits for it: then they wait behind that; Windows has one lock, which keeps both out); other modes
		the rewrite lock, which readers wait for (_lockFile). The calling thread reads the file (readTabularFile) without
		waiting for its own lock, but must not write the file another way, nor wait on another store of it (its reload(), close()
		or a write), while it holds it: that write, or that store's thread, waits for this lock, for ever.

		When it fails, or (from Python 3.11) a Ctrl-C is caught inside it, it unlocks the file with nothing more written to
		it, closes it unless a Ctrl-C cuts the close, and lets go of writeLock."""
		reads = not set(modes) & set('awx+')
		# (Linux gives a descriptor open for reading no exclusive lock: EBADF. Windows has no other.)
		mode = _APPEND if 'a' in modes else _READ if reads and os.name != 'nt' else _REWRITE
		file = locked = None
		took = []
		try:
			took.extend(map(self.writeLock.acquire, (True,)))  # (the take and its record in one call: _underWriteLock)
			self._fileObjHeld = _READ if reads else mode  # (a child forked while it is held writes nothing at its close: _commitsAtClose)
			if 'w' in modes:
				_requireCodec(_fileCodec(self._fileName))
				file = _openUntruncated(self._fileName)
			elif modes == 'a+b':
				file = open(self._fileName, 'a+b')
			elif 'a' in modes and '+' not in modes and _fileCodec(self._fileName):
				_requireCodec(_fileCodec(self._fileName))
				file = open(self._fileName, 'ab')  # the codec writes into this locked file, a new member at its end
			else:
				file = openFileAsCompressed(self._fileName, mode=modes, encoding=self.encoding, teeLogger=self.teeLogger)
			_lockFile(file, mode=mode)
			locked = file
			_endPast(file.fileno())  # (the program reads and writes it by itself: on NFS by the client's pages)
			if reads and _onNfs(file.fileno()):
				fcntl.fcntl(file.fileno(), fcntl.F_SETFL, 0)
			file._tsvzRaw = None  # (None: this file itself holds the lock; release_file_obj() reads it with no call)
			if 'w' in modes:
				file.truncate(0)
				file = _compressedWriter(self._fileName, file) or file
			elif 'a' in modes and '+' not in modes and _fileCodec(self._fileName):
				raw = file
				file = _compressedWriter(self._fileName, raw)  # (release_file_obj closes it, trailer and all, before the unlock)
				if 'b' not in modes:
					file = io.TextIOWrapper(file, encoding=self.encoding)
					file._tsvzRaw = raw
			if self.verbose:
				self.__teePrintOrNot(f"File {self._fileName} locked with mode {modes}")
			return file
		except BaseException as e:
			# Each step in the finally of the one before, writeLock let go of last: a Ctrl-C that cuts one still lets go of
			# the rest. (Two if blocks, not a loop: a loop adds a back jump, one more step a signal lands at.)
			try:
				if locked is not None:
					_unlockFile(locked)  # (else _HELD keeps its descriptor, and a later file with the same number looks locked)
			finally:
				try:
					if locked is not None:
						try:
							_closeUnflushed(locked)  # closed first, unflushed: nothing is written after the unlock (no rows yet)
						except Exception:
							pass
					if file is not None and file is not locked:
						try:
							file.close()  # an unlocked file, or the codec's writer or text wrapper over the closed one
						except Exception:
							pass
				finally:
					if took:  # (else the wait for the lock was cut)
						self._fileObjHeld = False
						self.writeLock.release()
			if not took or not isinstance(e, Exception):
				raise  # (nothing taken: a signal handler's error cut the wait, and it is the caller's)
			self._failed('append' if 'a' in modes else 'rewrite', f"Failed to open file {self._fileName}: {e}", trace=False)
			return None

	def release_file_obj(self,file):
		"""Flush, sync, unlock and close ``file`` from get_file_obj(), note the file's time as this object's own (what was
		written through it is not known: _known) unless it was held for reading, and let go of writeLock.

		From Python 3.11 a Ctrl-C caught inside it still writes what was written through the file, under the lock (but
		not a compressed member whose codec writer it cut as it closed), and lets go of the file lock and writeLock; the
		file is closed unless a Ctrl-C cuts the close. Left: a Ctrl-C at this function's entry (docs/limitations.md)."""
		if file is None or not self._fileObjHeld:  # (outside the try: a guard cut inside it would let go of a lock it refused)
			return
		try:  # (attribute reads, no call: from Python 3.11 no signal lands between the entry and the first step below)
			raw = file._tsvzRaw  # the locked file under a codec's writer; None: ``file`` holds the lock itself
		except AttributeError:
			raw = None  # (a file get_file_obj() did not hand out: taken as the locked file)
		if raw is None:
			raw = file
		held = file  # (what the program holds: a text file, plain or over a codec's writer, or bytes; ``file`` changes below)
		try:
			if raw is not file:
				file.close()  # the codec's writer writes all it holds, and its trailer, into the file
				file = raw  # (closed whole: from here the hold is the locked file alone)
			raw.flush()
			if raw.writable():  # (Windows refuses to sync a file open for reading)
				_fsync(raw.fileno())
			file = None  # (written and synced: the clean-up has nothing left to write)
		except Exception as e:
			file = None  # (a write that failed is not tried again)
			self.__teePrintOrNot(f"Failed to release file {self._fileName}: {e}",'error')
			if isinstance(e, OSError) and isinstance(held, io.TextIOBase):
				raise  # (a text hold's failed write or sync, a compressed file's too; 5.19 raised a plain one's failed write from its
				# close; one the program closed: no)
		finally:
			# Each step of the clean-up runs in the finally of the one before, writeLock let go of last, so a Ctrl-C that
			# cuts one still lets go of the rest. A Ctrl-C before the write above ended leaves ``file`` set: the first
			# step writes it then, under the lock, and nothing is written after the unlock.
			try:
				reading = self._fileObjHeld == _READ  # (it wrote nothing: what was appended meanwhile is another's, still to be read)
				if not reading:
					self._known = None  # (first: a cut look at the time then leaves a change to read whole, as another's)
				if file is not None:
					try:
						if raw is not file and not file.closed:
							try:
								file.close()  # (a Ctrl-C before the codec's writer began its close: it closes whole here)
							except Exception:
								pass  # (or one that cut only the close's last step, which marks it closed: its writes ended)
							file = raw
						if raw is file:  # (else a Ctrl-C cut that close: its member, cut short, is dropped with the buffer)
							raw.flush()
							_fsync(raw.fileno())
					except Exception as e:
						self.__teePrintOrNot(f"Failed to release file {self._fileName}: {e}",'error')
				if not reading:
					self.externalFileUpdateTime = getFileUpdateTimeNs(self._fileName)  # noted before the unlock
			finally:
				try:
					_unlockFile(raw)
				finally:
					try:
						_closeUnflushed(raw)  # (closing drops the lock too, where a Ctrl-C cut the unlock)
					finally:
						self._fileObjHeld = False
						self.writeLock.release()
		if self.verbose:
			self.__teePrintOrNot(f"File {self._fileName} unlocked / released")


class TSVZedLite(MutableMapping):
	"""
	A mutable mapping class that provides a dictionary-like interface to a Tabular (TSV by default) file.
	TSVZedLite stores key-value pairs where each row in the file represents an entry, with the first
	column serving as the key. The class maintains an in-memory index of file positions for efficient
	random access while keeping the actual data on disk.
	TSVZedLite is designed for light memory footprint and forgoes some features from TSVZed, Notably,
	- Does not support simultaneous multi-process access, but for lookups in threads and in children that fork() made (5.32; not on Windows).
	- Does not support compressed file formats.
	- Does not support automatic file rewriting on load / exit / periodically.
	- Does not support append worker thread for background writes.
	- Does not support external file change monitoring (reload() reads the file anew; where it cannot be read or
	  opened that raises, and nothing changes).
	- Does not support in-place updates; updates are append-only (a delete in a one-column file takes the key's lines
	  out instead, a whole rewrite each, and reads the file again).
	- Does not support logging via teeLogger.
	- Does not support move_to_end method.
	- Does not support in-memory only mode. ( please just use a dict )
	- Does not lock the file for its reads and appends (a .tsvz write, and a delete in a legacy file whose column count is
	  not known to be two or more, take the exclusive lock other writers take, the delete to look at the file's first
	  lines). Its appends to a legacy file, the header it writes first to an empty one among them, assume it is the
	  only writer.
	- Does not track last update times.
	
	However, it may be preferred in scenarios when:
	- Memory usage needs to be minimized.
	- Working with extremely large datasets where loading everything into memory is impractical.
	- Simplicity and ease of use are prioritized over advanced features.
	- The dataset is primarily write-only with infrequent reads.
	- The application can tolerate the lack of concurrency control. (single process access only)
	- Underlying file system is fast and can do constant time random seek (e.g., SSD).

	Note: It is possible to load a custom dict like object for indexes (a pre-built dict, or another mapping
	that keeps an int as its value; a TSVZed keeps rows)
	to avoid reading the entire data file to load the indexes at startup. 
	Index consistency is not enforced in this case.
	Will raise error if mismatch happen (only checkes key exist in file) and strict mode is enabled.
	If using an external file-backed Index. This can function similar to a key-value store (like nosql).

	Parameters
	----------
	fileName : str
		Path to the Tabular file to read from or create; a relative one (switchFile()'s too) as TSVZed takes it.
	header : str, optional
		Header row for the file. Can be a delimited string or empty string (default: '').
	createIfNotExist : bool, optional
		If True, creates the file if it doesn't exist (default: True).
	verifyHeader : bool, optional
		If True, verifies that the file header matches the provided header (default: True).
	verbose : bool, optional
		If True, prints detailed operation information to stderr (default: False).
	encoding : str, optional
		Character encoding for the file (default: 'utf8').
	delimiter : str, optional
		Field delimiter character. If Ellipsis (...), automatically detects from filename (default: ...).
	defaults : str, list, or None, optional
		Default values for columns. Can be a delimited string, list, or None (default: None).
	strict : bool, optional
		If True (the default), a header that the file's line 1 is not raises, and a read of a .tsv-family file leaves out a
		row narrower than the column count. A narrower row that is set there is padded with empty cells (5.23), or refused
		where correctColumnNum is given; a .tsvz store refuses a row of another length.
	correctColumnNum : int, optional
		Number of columns that rows are to have. -1 (the default): the file's own.
	indexes : dict, optional
		Pre-existing index dictionary mapping keys to file positions (default: ...).
	fileObj : file object, optional
		Pre-existing file object to use (default: ...).
	errors : str, optional
		What to do with text the encoding cannot hold, such as a lone surrogate from a non-UTF-8
		file name (os.fsdecode). 'strict' (default) raises a ValueError (TSVZEncodeError) naming it,
		from the call that gave the text (setting an item) or from the constructor (a header or
		defaults), before anything is stored or written. 'replace' writes '?' for it, as 3.39 did.
	Attributes
	----------
	version : str
		Version identifier for the TSVZedLite format.
	indexes : dict
		Dictionary mapping keys to their file positions (or in-memory data for keys starting with '#').
	fileObj : file object
		Binary file object for reading/writing the underlying file.
	defaults : list
		List of default values for columns, with DEFAULTS_INDICATOR_KEY as the first element.
	correctColumnNum : int
		The validated number of columns per row.
	Notes
	-----
	- Keys starting with '#' are stored in memory only and not written to file.
	- The special key DEFAULTS_INDICATOR_KEY is used to store and retrieve default column values.
	- Empty cells take the defaults: in a .tsv-family file when set, in a .tsvz store only while #_fill_empty_with_default_# is true (false unless set).
	- The class implements the MutableMapping interface, providing dict-like operations.
	- File operations are buffered and written immediately (append-only for updates).
	- Deleted entries are marked by writing a row with only the key (empty values), except in a one-column file, where
	  that is a row: there the key's lines are taken out of the file.
	Examples
	--------
	>>> db = TSVZedLite('data.tsv', header='id\tname\tage')
	>>> db['user1'] = ['user1', 'Alice', '30']
	>>> print(db['user1'])
	['user1', 'Alice', '30']
	>>> del db['user1']
	>>> 'user1' in db
	False
	See Also
	--------
	collections.abc.MutableMapping : The abstract base class that this class implements.
	"""
	_defaultsBefore = []  # (_DefaultsByOffset.before of the .tsv file as read)
	_pendingDefaults = False  # the .tsvz store just read lacks the defaults given: they are still to be written to it
	_fileName, _activePath = _keptPath, _keptPart

	#['__new__', '__repr__', '__hash__', '__lt__', '__le__', '__eq__', '__ne__', '__gt__', '__ge__', '__iter__', '__init__',
	#  '__or__', '__ror__', '__ior__', '__len__', '__getitem__', '__setitem__', '__delitem__', '__contains__', '__sizeof__',
	#  'get', 'setdefault', 'pop', 'popitem', 'keys', 'items', 'values', 'update', 'fromkeys', 'clear', 'copy', '__reversed__',
	#  '__class_getitem__', '__doc__']
	def __init__ (self,fileName,header = '',createIfNotExist = True,verifyHeader = True,
					verbose = False,encoding = 'utf8',
					delimiter = ...,defaults = None,strict = True,correctColumnNum = -1,
					indexes = ..., fileObj = ..., errors = 'strict'
					):
		self._constructed = False  # setDefaults() writes a #_defaults_# marker only once this is True
		self._givenDelimiter = delimiter  # (none: each file's own, by its name)
		self._spec = _isSpecPath(fileName)
		self.version = version
		self.strict = strict
		self._fileName = fileName
		self.errors = _checkErrors(errors)
		_warnNoGil()
		if self._spec:
			reporter = _Reporter(fileName)
			self.delimiter, encoding = _specOptions(fileName, delimiter, encoding, reporter)
			reporter.flush()
		else:
			self.delimiter = get_delimiter(delimiter,file_name=fileName)
		self.encoding = encoding
		self.setDefaults(defaults)
		self._constructorDefaults = list(self.defaults)
		self.header = _formatHeader(header,verbose = verbose,delimiter=self.delimiter)
		_checkRow(self.header, self.delimiter, self.encoding, self.errors, what='header')  # before a file is created
		self.correctColumnNum = correctColumnNum
		self._givenColumns = correctColumnNum
		self.createIfNotExist = createIfNotExist
		self.verifyHeader = verifyHeader
		self._wide = _storeWide(self)
		self.verbose = verbose
		if not self._spec and _isCompressedFile(fileName):  # (L3)
			_warnOnce(self, 'compressed', fileName, 'compressed file: TSVZedLite keeps rows in memory and appends new compressed members')
		self.indexes = dict() if indexes is ... else indexes
		self.fileObj = None if fileObj is ... else fileObj
		if self._spec or indexes is ...:
			index = self._read(hold=fileObj is ...)  # (a .tsvz store given an index too: its markers say how its rows read)
			if indexes is ...:
				self.indexes = index
			self._specFlushPendingDefaults()
		elif fileObj is ...:
			# With an index given, the read that would have made the file is skipped.
			_verifyFileExistence(self._fileName, createIfNotExist = self.createIfNotExist,
								  header = self.header, encoding = self.encoding,
								  strict = self.strict, delimiter = self.delimiter, errors = self.errors)
			self._hold(self._fileName)
		_LIVE_STORES[id(self)] = self  # closed at exit
		self._constructed = True

	# Implement custom methods just for TSVZedLite
	def getResourceUsage(self,return_dict = False):
		return get_resource_usage(return_dict = return_dict)

	@property
	def dialect(self):
		"""'tsvz' for tsvz-spec-v1 files (.tsvz/.csvz/.nsvz/.psvz), 'tsv' for 3.39-format files."""
		return 'tsvz' if self._spec else 'tsv'

	def _nameKey(self, key):
		"""The key a requested ``key`` names: the live key equal to it, else the one of _keyNames."""
		key = str(key)
		return key if key in self.indexes else self._keyToSet(key)

	def _keyToSet(self, key):
		"""As TSVZed's in a .tsvz store. A loose Lite can hold a key that ends in a line break, so it looks there too."""
		return _namedKey(_keyNames(key, self.delimiter, self._specState.strip if self._spec else None), self.indexes)

	def __contains__(self, key):
		if self._spec:
			return self._nameKey(key) in self.indexes
		return MutableMapping.__contains__(self, key)

	def get(self, key, default=None):
		if self._spec:
			return self[key] if key in self else default
		return MutableMapping.get(self, key, default)

	def setdefault(self, key, default=None):
		if self._spec:
			if key not in self:
				self[key] = default
			return self[key]
		return MutableMapping.setdefault(self, key, default)

	def _specLiteLoad(self, target, hold):
		"""_read() for .tsvz: load key -> offset (active, uncompressed part) or key -> row (elsewhere) into ``target``."""
		reporter = _Reporter(self._fileName)
		try:
			if not _specEnsureStore(self._fileName, self.createIfNotExist, self.header, self._constructorDefaults,
									self.strict, None, self.delimiter, self.errors) and hold:
				open(self._fileName, 'r+b').close()  # (not there and not made, or a directory: it raises, as for a plain one; _hold opens no compressed one)
			load = _specLoad(self._fileName, self.delimiter, header=self.header, verifyHeader=self.verifyHeader,
							 strict=self.strict, defaults=self._constructorDefaults,
							 correctColumnNum=self._givenColumns, storeOffset=True, taskDic=target,
							 reporter=reporter, verbose=self.verbose, now=lambda: self._fileName)
			unreadable = reporter.incomplete()
		finally:
			reporter.flush()
		if hold:  # (the part's path from the directory of now, as _keptPart gives it)
			self._hold(os.path.join(os.path.dirname(self._fileName), os.path.basename(load.active)))
		self._activePath = load.active
		self._specState = load.state
		self.defaults = list(load.state.defaults)
		self._transOffsets = [offset for offset, _ in load.transitions]
		self._transStates = [rowState for _, rowState in load.transitions]
		self.correctColumnNum = load.correctColumnNum
		held = sum(1 for value in target.values() if isinstance(value, list))
		if held:
			_warnOnce(self, 'held', self._fileName, f'{held} keys from older or compressed parts are held in memory (offsets cannot address them)')
		self._pendingDefaults = not load.state.sawDefaults and any(self._constructorDefaults[1:]) and not unreadable

	def _specFlushPendingDefaults(self):
		"""Persist constructor defaults the store never declared (design §5.3)."""
		if self._pendingDefaults:
			self._pendingDefaults = False
			self._specWriteMarker(DEFAULTS_INDICATOR_KEY, list(self._constructorDefaults))

	def _lineAt(self, pos):
		"""The line at ``pos`` of the file, as it is now. The file's one position is not used: threads and the processes that fork() made share it,
		and one that moved it between another's seek and its read had that one miss a key that is there (5.32)."""
		f = self.fileObj
		# (another file object is read as it gives its bytes: its descriptor, if it has one, may hold other ones, a gzip.open()'s the compressed)
		if isinstance(getattr(f, 'raw', None), io.FileIO):
			if hasattr(os, 'pread'):
				line = os.pread(f.fileno(), 1 << 12, pos)  # (a page: nearly every line is whole in the first look)
				while b'\n' not in line:  # (a longer one, twice as much at each look; or the file's last, with no end)
					more = os.pread(f.fileno(), len(line) or 1, pos + len(line))
					if not more:
						return line
					line += more
				return line[:line.index(b'\n') + 1]
			f.seek(0, os.SEEK_END)  # (Windows: drops what it had read ahead, as the row may have been written through another descriptor)
		f.seek(pos)
		return f.readline()

	def _specReadAt(self, pos, key=...):
		"""Read the row at ``pos`` under the marker state in force there (found by bisection)."""
		raw = self._lineAt(pos)
		index = bisect.bisect_right(self._transOffsets, pos) - 1
		rowState = self._transStates[index] if index >= 0 else self._specState.rowState
		state = _SpecState.fromRowState(rowState)
		reporter = _Reporter(None)
		record = None
		if raw.endswith(b'\n'):
			record = _specProcessRecord(_decodeLine(raw, reporter, f'offset {pos}'), state, self.delimiter, reporter, None)
		if reporter._events:
			reporter.path = self._fileName  # (asked for only here: a look at the working directory, at every get)
			reporter.flush()
		segments = []
		if record and record[1] is not None:
			segments = record[1]
			target = max(self.correctColumnNum, len(state.defaults))
			if len(segments) < target:
				segments.extend(state.defaults[j] if j < len(state.defaults) else '' for j in range(len(segments), target))
		if self.verbose:
			eprint(f"Read at position {pos}: {segments}")
		if key is not ...:
			if not segments:
				eprint(f"Error: No segments found at position {pos}")
			elif segments[0] != key:
				eprint(f"Warning: Key mismatch at position {pos}: expected {key}, got {segments[0]}")
			else:
				return segments
			if self.strict:
				eprint("Error: Key mismatch and strict mode enabled. Raising KeyError.")
				raise KeyError(key)
			else:
				eprint("Continuing despite key mismatch due to non-strict mode. Expect errors!")
		return segments

	def _specSetItem(self, key, value):
		"""__setitem__ for .tsvz: as TSVZed's, written immediately."""
		key, value = _setCells(key, value, self.delimiter, self._keyToSet, self._specState.strip)
		if not key:
			eprint('Error: Key cannot be empty')
			return
		if _MARKER_RE.match(key):
			self._specWriteMarker(key, value)
			return
		if len(value) == 1:
			del self[key]
			return
		_checkRow(value, self.delimiter, self.encoding, self.errors, self.header)  # before any state changes
		if self.strict and self.correctColumnNum > 0 and len(value) != self.correctColumnNum:
			eprint(f"Error: Value {value} does not have the correct number of columns: {self.correctColumnNum}. Refuse adding key...")
			return
		offset = self._specWrite(_specFormatRecord(value, self.delimiter))
		if self._specState.fillEmpty:
			_specFill(value, self.defaults)
		self.correctColumnNum = _specPadRow(value, self._specState, self.correctColumnNum if self.correctColumnNum > 0 else -1)
		self.indexes[key] = value if offset is None else offset  # a row of a compressed part is held, as a read holds it

	def _specWriteMarker(self, key, value):
		_checkRow(value, self.delimiter, self.encoding, self.errors, self.header,
				  'defaults' if key == DEFAULTS_INDICATOR_KEY else 'row')  # before any state changes
		keyLower = key.lower()
		if keyLower in _SPEC_MARKER_KEYS:
			reporter = _Reporter(self._fileName)
			applied = _specApplyMarker(self._specState, keyLower, value[1:], reporter, None)
			reporter.flush()
			if not applied:
				return
			self.defaults = list(self._specState.defaults)
		self._specWrite(_specFormatRecord(value, self.delimiter, marker=True))

	def _specWrite(self, line):
		"""Append one record (or lines written together) to the active part; return its offset, or None for a compressed part.

		The append opens the part for itself, and its lock goes with that descriptor's close: a Ctrl-C that cuts the append's
		clean-up still drops it (5.18; through the kept fileObj, which lives on, 5.17 left the part append-locked until the
		Lite closed, and its own clear_file() and other processes' appends waited). It does so only while the path still names
		the file the Lite keeps open, since a row's offset is read through that file (_specAppendOwn): once the path names
		another (a rename, a removal or a replace; not an os.chdir(), from 5.20) the append goes through the kept
		file, as 5.17's did, until a reload() opens the other (_hold)."""
		data = _encodeText(line + '\n', 'utf-8', self.errors)
		reporter = _Reporter(self._activePath)

		def header():
			return _specBeginning(reporter.path, self._keptName[0], self.header, self._constructorDefaults, self.delimiter, self.errors)
		try:
			if self.fileObj is None:
				_specAppendPayload(reporter.path, data, reporter, memberSize=self._specState.memberSize, header=header)
				return None
			size = self._specAppendOwn(data, reporter, header)
		finally:
			reporter.flush()
		if not self._transStates or self._specState.rowState is not self._transStates[-1]:
			self._transOffsets.append(size)
			self._transStates.append(self._specState.rowState)
		return size

	def _specAppendOwn(self, data, reporter, header):
		"""``_specAppendTo`` the kept part: through a descriptor of its own while the path names that file (opened without
		creating), else through the kept ``fileObj``. A part that cannot be opened (made read-only, or gone) takes the
		second way too. The part's path is the one ``reporter`` was made with: each look at _activePath is one at the
		working directory, for a relative name."""
		try:
			own = _openToAppend(reporter.path)  # (opened r+b, it wrote over what a program that takes no lock had just put at the end)
		except OSError:
			own = None
		if own is not None:
			with own:  # (its close drops the lock whatever step a Ctrl-C cuts)
				if os.path.sameopenfile(own.fileno(), self.fileObj.fileno()):  # (device and inode; raises for a closed Lite)
					return _specAppendTo(own, reporter.path, data, reporter, memberSize=self._specState.memberSize, header=header)[0]
		try:
			return _specAppendTo(self.fileObj, reporter.path, data, reporter, memberSize=self._specState.memberSize, header=header)[0]
		except BaseException:  # (a Ctrl-C can cut the append's own unlock, and this file lives on: let go of its lock here)
			_unlockFile(self.fileObj, _LOCK_KIND)
			raise

	def setDefaults(self,defaults):
		defaults = _normalizeDefaults(defaults, self.delimiter)
		_checkRow(defaults, self.delimiter, self.encoding, self.errors, what='defaults')
		if self._spec and self._constructed:
			# Spec rows are written sparse and read back under the file's
			# #_defaults_#, so new defaults are written as that marker.
			self._specWriteMarker(DEFAULTS_INDICATOR_KEY, defaults)
			return
		self.defaults = defaults
		if self._constructed:
			self._constructorDefaults = list(defaults)  # (the defaults a whole read starts from)

	def load(self):
		"""Read the file anew, as an open does (reload() is the same). Where it cannot be read, or (not compressed) not be
		opened for writing, that raises, and the Lite goes on with the rows and the file it has (with the new ones where only the
		defaults given could not be written to it). While it reads, both indexes are in memory."""
		if self._spec and os.path.basename(self._activePath) != os.path.basename(self._fileName):
			# (a store of several parts: raises where they cannot be listed, as a read would then take the named file for the store)
			os.listdir(os.path.dirname(self._fileName) or '.')
		index = self._read()
		self.indexes.clear()  # (filled in place: a copy() shares it)
		self.indexes.update(index)
		self._specFlushPendingDefaults()
		return self

	def _anew(self):
		"""load() of the file this Lite just cleared, took lines out of or switched to: what it held says nothing of it. Where
		that fails the Lite has no row and a closed file, so a set raises, whichever file it would go into, until a reload()."""
		self.indexes.clear()
		try:
			self.load()
		except BaseException:
			self.indexes.clear()  # (filled already where only the defaults given could not be written)
			if self.fileObj is None:  # (a compressed file, which a set opens by its path)
				self.fileObj = io.BytesIO()
			self.fileObj.close()
			raise

	def _read(self, hold=True):
		"""The index of the file as it is now: key -> offset, or the row itself where an offset cannot address it. What says
		how those rows read, and (``hold``) the file they are read from, change with it, once all that can fail is done."""
		if self.verbose:
			eprint(f"Loading {self._fileName}")
		index = dict()
		if self._spec:
			self._specLiteLoad(index, hold)
			return index
		# (the read works on ``defaults``, which it leaves as those the file ends with; it
		# starts from the store's own, as a fresh open does, not from those the last read left)
		defaults = _DefaultsByOffset(self._constructorDefaults)
		defaults.before = []
		width = _legacyRead(self._fileName, None, self.header, self.createIfNotExist, False, self.verifyHeader, self.verbose,
							index, self.encoding if self.encoding else None, self.strict, self.delimiter, defaults,
							-1, not _isCompressedFile(self._fileName), self.errors)[1]
		if hold:
			self._hold(self._fileName)
		self.defaults, self._defaultsBefore = list(defaults), defaults.before
		# (the file's count. Where the read met no row: that of the header given, as a TSVZed takes it, but for a comment that is not
		# verified, which no reader counts; else that of the defaults the next read starts from; else one column stays one, where a lone
		# key is a row; else the first row set says it. One that the program gave stays)
		if width <= 0 and any(self.header) and (self.verifyHeader or not self.header[0].startswith('#')):
			width = len(self.header)
		elif width <= 0 and len(self._constructorDefaults) > 1:
			width = len(self._constructorDefaults)
		if self._givenColumns == -1 and (width > 0 or self.correctColumnNum != 1):
			self.correctColumnNum = width
		return index

	def _hold(self, path):
		"""Hold the file ``path`` open to read rows at their offsets: the one held where it still is that one (a copy() shares
		it); else that one is closed once the
		other is open (another program's mv or editor, another part begun). None for a compressed file, whose rows are in
		memory. What a row set in it is padded to is asked of it anew. On NFS what the client has kept of it is dropped: its rows are read by the client's pages, as this is
		the only writer (past them each get would wait for the server)."""
		self._wide = _storeWide(self)
		held = self.fileObj
		if _isCompressedFile(path):
			self.fileObj = None
		elif held is None or held.closed or not os.path.samestat(os.stat(path), os.fstat(held.fileno())):
			self.fileObj = open(path, 'r+b')
		else:
			held = None
		if held is not None:
			self._letGoOf(held)
		if self.fileObj is not None and _onNfs(self.fileObj.fileno()):
			os.posix_fadvise(self.fileObj.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)

	def positions(self):
		return self.indexes.values()

	def reload(self):
		return self.load()

	def getListView(self):
		return getListView(self,header=self.header,delimiter=self.delimiter)

	def clear_file(self):
		"""Clear the store, the file first: a clear that fails before that leaves memory as it is. A .tsvz clear that is refused
		(the reason is reported as a warning) raises OSError, with memory reloaded from the store."""
		if self._spec:
			columns = self.correctColumnNum
			if not _specClearTabularFile(self._fileName, header=self.header, verbose=self.verbose, delimiter=self.delimiter,
										 errors=self.errors):
				self.load()
				raise OSError('{} was not cleared: the clear was refused (see the warning above)'.format(self._fileName))
			self._anew()
			if self.correctColumnNum == -1:
				self.correctColumnNum = columns  # (an emptied file gives none: the store's stays)
			return self
		if self.verbose:
			eprint(f"Clearing {self._fileName}")
		# Written over the file and cut under its lock, as TSVZed's rewrites are (the file object stays the file's).
		clearTabularFile(self._fileName, header=self.header, verbose=self.verbose,
						 encoding=self.encoding, delimiter=self.delimiter, errors=self.errors)
		defaults = self.defaults
		self._anew()
		self.indexes.clear()  # (a header that is not verified reads as a row)
		self.defaults = defaults  # (those in effect stay, in memory alone: a Lite writes no line for them)
		return self

	def switchFile(self,newFileName,createIfNotExist = ...,verifyHeader = ...):
		if createIfNotExist is not ...:
			self.createIfNotExist = createIfNotExist
		if verifyHeader is not ...:
			self.verifyHeader = verifyHeader
		if self.fileObj is not None:
			self.fileObj.close()
		self._fileName = newFileName
		self.correctColumnNum = self._givenColumns  # (the new file's is read from it)
		self._spec = _isSpecPath(newFileName)
		if self._spec:
			self.delimiter = _EXTENSION_DELIMITERS[_parsePartName(newFileName).ext]
			self._specState = _SpecState(self._constructorDefaults)
			self._activePath = self._fileName
		else:
			self.delimiter = get_delimiter(self._givenDelimiter, file_name=newFileName)
		self._anew()
		return self

	# Private methods for reading and writing values for TSVZedLite

	def __headerLine(self):
		"""The header line, encoded: made only when an append writes it to an empty file (_appendOpen); the
		constructor checked it can be."""
		return _encodeRow(_sanitize(self.header,delimiter=self.delimiter),self.delimiter,self.encoding,self.errors,what='header')

	def __writeValues(self,data,headerFirst=True):
		# Encode first: a row that cannot be written must not even terminate the last line.
		encoded = _encodeRow(_sanitize(data,delimiter=self.delimiter),self.delimiter,self.encoding,self.errors,self.header)
		# An empty file gets the header first, as creating it writes it; not for clear_file()'s own. L1: a
		# hand-edited last line is terminated instead of glued onto. TSVZedLite does not lock a legacy file (see
		# the class): it is the only writer, and another process's write between the look and the write is not
		# excluded.
		header = self.__headerLine if headerFirst and any(self.header) else None
		reporter = _Reporter(self._fileName)
		try:
			if self.fileObj is None:
				codec = _fileCodec(self._fileName)
				_requireCodec(codec)
				with open(self._fileName, 'a+b') as f:
					_appendOpen(f, encoded + b'\n', codec, header, 'newline', reporter, wide=self._wide)
				return list(data)
			write_at = _appendOpen(self.fileObj, encoded + b'\n', None, header, 'newline', reporter, wide=self._wide)
		finally:
			reporter.flush()
		if self.verbose:
			eprint(f"Wrote {len(encoded) + 1} bytes at position {write_at}")
		return write_at

	def _checkDelete(self, key):
		"""Raise ``TSVZEncodeError`` now when the tombstone of ``key`` could not be written, before memory changes.

		A .tsvz key was checked when it was set, or decoded from UTF-8: its tombstone can always be written.
		"""
		if not self._spec and _mayRaise(self.errors) and (key == DEFAULTS_INDICATOR_KEY or not key.startswith('#')):
			_checkRow([key], self.delimiter, self.encoding, self.errors, self.header)

	def __mapDeleteToFile(self,key):
		if self._spec:
			self._specWrite(_specTombstoneLines(key, self.delimiter, self._specState.strip))
			return
		# Persist a deletion by appending a tombstone (a lone key with no
		# values); on read such a row deletes the key (see _processLine). The
		# key must already have been removed from self.indexes by the caller --
		# this method does NOT touch the index (previously it re-added the key,
		# pointing it at the tombstone line).
		if key == DEFAULTS_INDICATOR_KEY:
			heldBefore, self.defaults = self.defaults, [DEFAULTS_INDICATOR_KEY]
			if self.verbose:
				eprint("Defaults cleared")
			if self.correctColumnNum > 0:  # (before the first row there is none to reset. As wide as the rows: alone, a file's first line would
				# make it one column wide, 5.29)
				at = self.__writeValues([key] + [''] * (self.correctColumnNum - 1))
				if not isinstance(at, list):
					self._defaultsBefore = self._defaultsBefore + [(at, heldBefore)]
			return
		if key.startswith('#'):
			# comment / internal keys are in-memory only; nothing to persist
			if self.verbose:
				eprint(f"Key {key} deleted in memory")
			return
		# (asked of the file unless the program gave a count of two or more: correctColumnNum is only what the last read took. It
		# decides where the file cannot be looked at: at one column the ask then raises, else a line is written to the file held)
		if self._givenColumns <= 1 and (self.correctColumnNum == 1 or os.path.isfile(self._fileName)) and _legacyDropKeys(
				self._fileName, [key], self.header, self.verifyHeader, self.encoding, self.delimiter):
			# A lone key is a row in a one-column file: its lines went instead, and every offset after them moved.
			held = [(k, v) for k, v in self.indexes.items() if k.startswith('#') and k != DEFAULTS_INDICATOR_KEY]  # (the rows memory alone holds)
			self._anew()
			self.indexes.update(held)
			return
		if self.verbose:
			eprint(f"Writing tombstone line for {key}")
		self.__writeValues([key])

	def __readValuesAtPos(self,pos,key = ...):
		if self._spec:
			return self._specReadAt(pos, key)
		line = self._lineAt(pos).decode(self.encoding,errors='replace')
		held = {}
		self.correctColumnNum, segments = _processLine(
						line=line,
						taskDic=held,
						correctColumnNum=self.correctColumnNum,
						strict=False,  # (the read that listed the row judged it)
						delimiter=self.delimiter,
						defaults=next((list(held) for at, held in self._defaultsBefore if at > pos), self.defaults),
					)
		segments = segments or next(iter(held.values()), [])  # (_processLine returns no row for a lone key in a one-column file)
		if self.verbose:
			eprint(f"Read at position {pos}: {segments}")
		if key is not ...:
			if not segments:
				eprint(f"Error: No segments found at position {pos}")
			elif segments[0] != key:
				eprint(f"Warning: Key mismatch at position {pos}: expected {key}, got {segments[0]}")
			else:
				return segments
			if self.strict:
				eprint("Error: Key mismatch and strict mode enabled. Raising KeyError.")
				raise KeyError(key)
			else :
				eprint("Continuing despite key mismatch due to non-strict mode. Expect errors!")
		return segments

	# Implement basic __getitem__, __setitem__, __delitem__, __iter__, and __len__. needed for MutableMapping
	def __getitem__(self,key):
		key = self._nameKey(key)
		if key not in self.indexes:
			if key == DEFAULTS_INDICATOR_KEY:
				return self.defaults
			if self._spec and self._specState.returnDefaults:
				# Spec §14.5: a missing key reads as the active defaults.
				row = [key] + list(self.defaults[1:])
				if self.correctColumnNum > len(row):
					row += [''] * (self.correctColumnNum - len(row))
				return row
			raise KeyError(key)
		pos = self.indexes[key]
		if isinstance(pos, list):
			# L3: rows held in memory ('#' keys, compressed files, older parts).
			return pos
		return self.__readValuesAtPos(pos,key)

	def __setitem__(self,key,value):
		if self._spec:
			return self._specSetItem(key, value)
		key, value = _setCells(key, value, self.delimiter, self._keyToSet)
		if not key:
			eprint('Error: Key cannot be empty')
			return
		# verify the value has the correct number of columns
		if self.correctColumnNum != 1 and len(value) == 1:
			# a lone key (no following values) means delete the key, per the
			# TSVZ spec. del is a no-op when the key is absent (tolerated).
			del self[key]
			return
		elif self.correctColumnNum > 0:
			if len(value) > self.correctColumnNum:
				value = _fitRow(value, self.correctColumnNum)  # (its empty cells past the column count go)
			if len(value) != self.correctColumnNum:
				if self.strict and len(value) < self._givenColumns:  # (the program's own count: the file's own, 5.23, pads. 5.5: a wider row is kept whole)
					eprint(f"Error: Value {value} does not have the correct number of columns: {self.correctColumnNum}. Refuse adding key...")
					return
				elif self.verbose:
					eprint(f"Warning: Value {value} does not have the correct number of columns: {self.correctColumnNum}, correcting...")
				value = _fitRow(value, self.correctColumnNum)  # (padded; a wider row is written whole)
			newColumnNum = None
		else:
			newColumnNum = len(value)  # taken once the row is known to be writable
		if self.defaults and len(self.defaults) > 1:
			for i in range(1,len(value)):
				if not value[i] and i < len(self.defaults) and self.defaults[i]:
					value[i] = self.defaults[i]
					if self.verbose:
						eprint(f"    Replacing empty value at {i} with default: {self.defaults[i]}")
		if (len(value) > 1 and not any(value[1:]) and key != DEFAULTS_INDICATOR_KEY
				and not key.startswith('#')):
			# L2: on disk this row is a delete; make memory agree with the file.
			_warnOnce(self, 'empty-row', self._fileName,
					  f'in .tsv files a row whose values are all empty is a delete; deleted {key!r} (use .tsvz to store empty rows)')
			del self[key]
			return
		if key == DEFAULTS_INDICATOR_KEY or not key.startswith('#'):
			# What is written is what is checked: the row as cut to the column count and filled with the defaults,
			# and before the index or the column count change.
			_checkRow(value, self.delimiter, self.encoding, self.errors, self.header, what='defaults' if key == DEFAULTS_INDICATOR_KEY else 'row')
		if key == DEFAULTS_INDICATOR_KEY:
			self.defaults = value
			if newColumnNum is not None:
				self.correctColumnNum = newColumnNum
			if self.verbose:
				eprint(f"Defaults set to {value}")
			return
		elif key.startswith('#'):
			if self.verbose:
				eprint(f"Key {key} updated in memory (data in index) as it starts with #")
			self.indexes[key] = value
			return
		if self.verbose:
			eprint(f"Writing {key}: {value}")
		self.indexes[key] = self.__writeValues(value)
		if newColumnNum is not None:
			self.correctColumnNum = newColumnNum

	def __delitem__(self,key):
		key = self._nameKey(key)
		if self._spec:
			if _MARKER_RE.match(key):
				# A lone marker key resets that marker (spec §12.1).
				self._specWriteMarker(key, [key])
				return
			if key not in self.indexes:
				if self.verbose:
					eprint(f"Key {key} not found")
				return
			self._checkDelete(key)
			self.__mapDeleteToFile(key)
			self.indexes.pop(key, None)  # (once it is written: a delete that fails leaves the key, as in the file)
			return
		if key == DEFAULTS_INDICATOR_KEY:
			self.__mapDeleteToFile(key)
			return
		if key not in self.indexes:
			if self.verbose:
				eprint(f"Key {key} not found")
			return
		self._checkDelete(key)
		# Persist the deletion first: a delete that fails (an OSError) leaves the key in memory, as in the file.
		self.__mapDeleteToFile(key)
		self.indexes.pop(key,None)

	def __iter__(self):
		return iter(self.indexes)

	def __len__(self):
		return len(self.indexes)

	# Implement additional methods for dict like interface (order of function are somewhat from OrderedDict)
	def __reversed__(self):
		return reversed(self.indexes)

	def clear(self):
		return self.clear_file()

	def popitem(self, last=True,return_pos = False):
		if last:
			key, pos = self.indexes.popitem()
			self.indexes[key] = pos  # (stays until the delete is written: a delete that fails leaves it, as the file does)
		else:
			try:
				key = next(iter(self.indexes))
			except StopIteration:
				raise KeyError("popitem(): dictionary is empty")
			pos = self.indexes[key]
		self._checkDelete(key)
		if return_pos or isinstance(pos, list):
			value = pos
		else:
			value = self.__readValuesAtPos(pos,key)
		self.__mapDeleteToFile(key)
		self.indexes.pop(key, None)
		return key, value

	__marker = object()
	def pop(self, key, default=__marker, return_pos = False):
		key = self._nameKey(key)
		if key in self.indexes:
			self._checkDelete(key)
		try:
			pos = self.indexes[key]
		except KeyError:
			if default is self.__marker:
				raise KeyError(key)
			elif default is ...:
				return self.defaults
			return default
		if return_pos or isinstance(pos, list):
			value = pos
		else:
			value = self.__readValuesAtPos(pos,key)
		self.__mapDeleteToFile(key)
		self.indexes.pop(key, None)
		return value

	def __sizeof__(self):
		sizeof = sys.getsizeof
		size = sizeof(super()) + sizeof(True) * 6  # for the booleans / integers
		size += sizeof(self._fileName)
		size += sizeof(self.header)
		size += sizeof(self.encoding)
		size += sizeof(self.delimiter)
		size += sizeof(self.defaults)
		size += sizeof(self.indexes)
		size += sizeof(self.fileObj)
		return size
	
	def __repr__(self):
		return f"""TSVZed at {hex(id(self))}(
file_name:{self._fileName}
index_count:{len(self.indexes)}
header:{self.header}
correctColumnNum:{self.correctColumnNum}
createIfNotExist:{self.createIfNotExist}
verifyHeader:{self.verifyHeader}
strict:{self.strict}
delimiter:{self.delimiter}
defaults:{self.defaults}
verbose:{self.verbose}
encoding:{self.encoding}
file_descriptor:{None if self.fileObj is None or self.fileObj.closed else self.fileObj.fileno()}
)"""

	def __str__(self):
		return f"TSVZedLite({self._fileName})"
	
	def __reduce__(self):
		'Return state information for pickling'
		# Return minimal state needed to reconstruct
		return (
			self.__class__,
			(self._fileName, self.header, self.createIfNotExist, self.verifyHeader,
			 self.verbose, self.encoding, self._givenDelimiter, self._constructorDefaults, self.strict,
			 # (an emptied file does not say that it was of one column, where a lone key is a row; a '#' key is memory's alone)
			 1 if self.correctColumnNum == 1 and all(key.startswith('#') for key in self.indexes) else self._givenColumns,
			 ..., ..., self.errors),
			None,
			None,
			None
		)
	def copy(self):
		'Return a shallow copy of the ordered dictionary.'
		new = self.__class__(
			self._fileName,
			self.header,
			self.createIfNotExist,
			self.verifyHeader,
			self.verbose,
			self.encoding,
			self._givenDelimiter,
			self._constructorDefaults,
			self.strict,
			self._givenColumns,
			self.indexes,
			self.fileObj,
			self.errors,
		)
		new.correctColumnNum = self.correctColumnNum  # (what this one's read of the file took)
		if not self._spec:  # (a .tsvz copy has read the file's)
			new.defaults, new._defaultsBefore = self.defaults, self._defaultsBefore
		new._keptName = self._keptName  # (not bound again from the directory of now: a rename takes the copy along too)
		eprint("""
		Warning: Copying TSVZedLite will share the same file object and indexes. 
		Changes in one will affect the other, and a switchFile() of one leaves the other without its file and its rows:
		for another file, open a new TSVZedLite.
		""")
		return new

	@classmethod
	def fromkeys(cls, iterable, value=None,fileName = None,header = '',createIfNotExist = True,verifyHeader = True,verbose = False,encoding = 'utf8',
					delimiter = ...,defaults = None,strict = True,correctColumnNum = -1,errors = 'strict'):
		'''Create a new ordered dictionary with keys from iterable and values set to value.
		'''
		self = cls(fileName,header,createIfNotExist,verifyHeader,verbose,encoding,delimiter,defaults,strict,correctColumnNum,errors = errors)
		for key in iterable:
			self[key] = value
		return self
	
	def __eq__(self, other):
		if isinstance(other, TSVZedLite):
			eprint("Warning: Comparing two TSVZedLite instances will only compare their indexes. Data content is not compared.")
			return self.indexes == other.indexes
		return super().__eq__(other)
	
	def __ior__(self, other):
		self.update(other)
		return self

	# Implement context manager methods
	def __enter__(self):
		return self
	
	def close(self):
		if self.fileObj is not None:
			self.fileObj.close()
		return self

	def _letGoOf(self, f):
		"""Close ``f``, the file this Lite held, where no caller can do anything about an error (NFS tells of a full quota at the close): it is
		said. Raised, it kept the exit from the other stores (_stopLiveStores), and a reload() from the index of the file it holds now."""
		try:
			f.close()
		except OSError as e:
			_warn('TSVZ error: {}: {}'.format(self._fileName, e), level='error')

	def _atExit(self):
		"""What _stopLiveStores does with a store left open at exit."""
		if self.fileObj is not None:
			self._letGoOf(self.fileObj)

	def _afterFork(self):
		pass  # (no queue and no thread, and no position of the file's that a read moves, _lineAt: nothing a forked child inherits needs a reset)

	def __exit__(self,exc_type,exc_value,traceback):
		self.close()  # (None: an exception raised in the with block goes on to the caller, as TSVZed's)




# ===========================================================================
# Write handler (tsvz-spec-v1 §21): the store engine
# ===========================================================================
#: A directory modified less than this long ago may change again within the same
#: timestamp tick, so its part list is checked on every sync until it is older.
_SERVE_RACY_SECONDS = 2.0


def _partRows(store, reporter):
	"""Rows for ``parts`` (spec §20.2): index, ordinal as the file name spells it, path, flags."""
	if _isSpecPath(store):
		parts, active = _storeParts(store, reporter)
	else:
		parts, active = [store], store  # a loose file is its only part (spec §20.2.4)
	rows = []
	for index, path in enumerate(parts):
		name = _parsePartName(path)
		ordinal = ''
		if name.ordinal is not None:
			base = os.path.basename(path)
			if name.codec:
				base = base[:-len(name.codec) - 1]
			ordinal = base.rpartition('.')[2]
		flags = (['active'] if path == active else []) + ([_CODEC_NAMES.get(name.codec, name.codec)] if name.codec else [])
		rows.append([str(index), ordinal, path, ','.join(flags)])
	return rows


#: Writers not closed yet; ``_serveCloseWriters`` closes them when the interpreter exits.
_SERVE_OPEN_WRITERS = weakref.WeakSet()
#: Every TSVZClient, by id() (a mapping is not hashable): the fork hook gives each a connection of its own in the child.
_CLIENTS = weakref.WeakValueDictionary()


def _serveCloseWriters():
	"""At exit: write and fsync what still-open engines have queued (a TSVZClient never closed)."""
	for writer in list(_SERVE_OPEN_WRITERS):
		writer.close()


atexit.register(_serveCloseWriters)


#: A line not read yet (_ServeStore._payload): None is a read that found no line 1.
_UNREAD = object()


class _ServeWriter(object):
	"""The single appender of a store (spec §18.3): each batch of queued payloads is one write.

	``submit`` returns a job; ``wait`` blocks until it is written (and fsync'd, for a ``durable`` one) and raises its
	write error. The thread never takes the store's state lock, and no thread ever waits for a lock another one holds:
	jobs go through a deque, and each says it is done with a _Flag. 5.12's Condition was one lock that every thread
	took, and a Ctrl-C can leave a lock held (bpo-29988, see _Flag): the thread then waited for it for ever, and so did
	the exit's close() (a TSVZClient's, a CLI command's).
	"""

	def __init__(self, store):
		self.store = store
		# (left: whoever waited for it has gone; begun: it writes, or is about to: goes)
		self.queue = deque()  # the jobs: [payload, durable, done (a _Flag), error, left, begun]; a barrier's has no payload, run's a function
		self.batch = []  # those that the thread has taken and not done yet
		self.wake = _Flag()  # set when a job is queued and when the store closes
		self.busy = False  # True from before the thread takes a batch until its jobs are done (barrier)
		self.stopped = False  # True once the thread takes its last batch (_queue)
		self.unsynced = False
		self.closing = False
		self.failing = None  # the last write error, until a batch is written again
		self.syncError = None  # of a sync that a pop, a stop or the close made: what was written before it may not be on the disk
		self.ended = _Flag()  # set as the thread ends (close)
		self.thread = threading.Thread(target=self._run, name='tsvz-writer')
		self.thread.daemon = True
		self.thread.start()
		_SERVE_OPEN_WRITERS.add(self)

	def _queue(self, job):
		"""Hand ``job`` to the thread: False when it had taken its last batch and the job was not in it."""
		self.queue.append(job)
		self.wake.set()
		if self.stopped:
			try:
				self.queue.remove(job)
				return False
			except ValueError:
				pass  # taken: in the last batch
		return True

	def submit(self, payload, durable):
		job = [payload, durable, _Flag(), None, False, False]
		self._enter(job)
		return job

	def _enter(self, job):
		if self.closing or not self._queue(job):
			raise RuntimeError('the store is closing')

	@staticmethod
	def wait(job):
		"""Block until ``job`` is written (a durable one: and fsync'd); raise its write error."""
		job[2].wait()
		if job[3] is not None:
			raise job[3]

	def goes(self, job):
		"""Whether ``job`` is to be written still, asked by the thread right before, the file locked: not where whoever waited for it has left (a Ctrl-C), as that
		one was told that it was not done. (Each says its own first and looks then: of the two one sees the other, so close() never leaves one that writes.)"""
		job[5] = True
		return not job[4]

	def run(self, act):
		"""What ``act()`` gives, called by the thread: a write that decides under the file's lock (a pop's). Not in the caller's thread:
		a signal handler of the program that writes to the store would wait there, for ever, for the lock that the call it
		interrupted holds. ``act`` gets a function that it calls right before it writes (goes)."""
		gave, job = [], [None, False, _Flag(), None, False, False]
		job[0] = lambda: gave.append(act(functools.partial(self.goes, job)))
		try:
			self._enter(job)
			self.wait(job)
		except BaseException:
			job[4] = True
			raise
		return gave[0]

	def barrier(self):
		"""Block until everything submitted so far is written (spec §21.8 read-your-writes)."""
		# The queue looked at before busy: a job queued before this that is not in it any more was taken while busy was
		# True, which stays True until the job is done.
		if self.queue or self.busy:
			job = [b'', False, _Flag(), None, False, False]  # done once every job before it is
			if self._queue(job):
				job[2].wait()
			else:
				self.thread.join()  # (its last batch: written once it ends)

	def close(self):
		"""Write everything queued, fsync it, and stop the thread. Not waited for where it waits for another program's lock for a job that nobody waits for any more:
		it writes nothing then, and ends with the program or once it has the lock."""
		self.closing = True
		self.wake.set()
		jobs = [job for job in self.batch + list(self.queue) if job[0] != b'']  # (a barrier's writes nothing: left or not, it is not waited for)
		if jobs and all(left and not begun for _, _, _, _, left, begun in jobs):
			return
		# (join() alone: on Python 3.9 to 3.12 a Ctrl-C in it marks the thread over, and the end of the program then cuts the write. From the thread itself, where the collector can run a
		# client's close, the join raises: a wait for its own end would never end)
		while self.thread is not threading.current_thread() and self.thread.is_alive() and not self.ended.wait(0.1):
			pass
		self.thread.join(1)  # (ended is the last that the thread does: a Ctrl-C within a join, before Python 3.9.8 and 3.10.0, leaves its lock held for good, and join() at the exit waited for ever)
		_SERVE_OPEN_WRITERS.discard(self)  # (not before: a Ctrl-C in that wait leaves the write under way to the end of the program)
		self.store = None  # no cycle: a closed store's rows are freed now, not by the collector at exit

	def _run(self):
		while not self.stopped:
			self.wake.wait()
			self.wake.clear()
			# Closing: this batch is the last. A job queued from here on is in it or taken back by its submit (_queue);
			# one queued before is in it.
			self.stopped = self.closing
			self.busy = True
			batch = self.batch = []
			while True:
				try:
					batch.append(self.queue.popleft())
				except IndexError:
					break
			for job in batch:
				if callable(job[0]):  # (run's: first, as nothing but what a signal handler set meanwhile can be in its batch)
					try:
						job[0]()
					except Exception as e:
						e.ofJob, job[3] = True, e  # (its own error: _atomic tells it from one that a signal handler raised in the thread that waits)
					job[0] = None
			writes = [job for job in batch if job[0]]
			error = None
			if writes:
				durable = any(job[1] for job in writes)
				try:
					self.store._append(lambda f, writes=writes: b''.join(job[0] for job in writes if self.goes(job)), durable)
				except Exception as e:
					error = e
					_warn('TSVZ error: {}: a batch of {} writes failed: {}'.format(self.store.path, len(writes), e),
						  self.store.teeLogger)
				if error is not None:
					self.failing = str(error) or type(error).__name__
				else:
					self.failing = None
					if not durable:
						self.unsynced = True
			for job in batch:
				if job[0]:
					job[3] = error
				job[2].set()
			self.batch = []
			self.busy = False
		if self.unsynced:
			try:
				self.store._fsync()
			except Exception as e:
				self.syncError = e
				_warn('TSVZ error: {}: fsync failed: {}'.format(self.store.path, e), self.store.teeLogger, 'error')
		self.ended.set()


class _ServeStore(object):
	"""One store's live view for the write handler (spec §21, design §3).

	``data`` maps each live key to its resolved row, in first-appearance
	order, and is always a replay of the store's files: writes are appended
	through ``_ServeWriter`` and come back through ``sync()`` like any other
	writer's. ``sync()`` replays the newly committed bytes of the active part
	and reloads everything when anything else changed. Every public method
	takes ``self.lock``; ``log`` is the teeLogger its messages go to.

	``header`` and ``createDefaults`` (default ``defaults``) are what a missing store is created with
	(``create``), and what a write puts first in a spec store that holds nothing (``_specBeginning``). ``header`` is
	also the CLI's ``--x-header``: a spec store's writes and ``clear`` check it as 3.39 did, and a loose file takes it
	by one rule for every request (``_legacyHeader``). ``lazy``: the store is read at the first request that needs it,
	not here.
	"""

	path = _keptPath
	gave = None  # the row that the last pop or popitem has taken out and given (_cliEngineOp)

	def __init__(self, fileName, delimiter=..., header='', defaults=None, strict=False, teeLogger=None,
				 verbose=False, create=False, createDefaults=None, lazy=False, kept=None):
		self.path = fileName
		if kept is not None:  # (a client's engine: the name as the client keeps it, not bound again from the directory of now)
			self._keptName = kept
		self.spec = _isSpecPath(fileName)
		if self.spec:
			self.delimiter = _EXTENSION_DELIMITERS[_parsePartName(fileName).ext]
		else:
			self.delimiter = get_delimiter(delimiter, file_name=fileName)
		self.defaults = list(defaults) if defaults else []
		self.strict = strict
		self.teeLogger = teeLogger
		self.verbose = verbose
		self.lock = _RLock()  # (reentrant: a read takes it and syncs; a Ctrl-C's hold is let go of in _serveRespond)
		self.mapping = dict if lazy else OrderedDict  # a one-shot read fills a dict faster; popitem reverses either
		self.data = self.mapping()
		self.unreadable = False
		self.stopped = False
		self.parts = self.state = None  # not read yet
		self.mine = None  # the active part's _specStamp while only this store's own appends came after what was read of it (_append)
		self.past = False  # whether all that was read of it was read, or compared since, under its lock on NFS (_readsPast)
		self.given = _formatHeader(header, teeLogger=teeLogger, delimiter=self.delimiter) if header else ['']
		self.header = self.given  # a loose file's: the header in effect, as _legacyHeader last found it
		self.mismatch = None  # the line 1 last warned of (_legacyHeader)
		self.createDefaults = _normalizeDefaults(self.defaults if createDefaults is None else createDefaults, self.delimiter)
		if create:
			self._create()
		if not lazy:
			self.reload(teeLogger)
		self.writer = _ServeWriter(self)

	def _create(self):
		_refuseNoFile(self.path)  # (a handler, and a client's own engine, would go on and fail at every request)
		if self.spec:
			with contextlib.suppress(OSError):  # (a look that failed: the read or write that follows says so)
				_specEnsureStore(self.path, True, self.given, self.createDefaults, False, self.teeLogger, self.delimiter)
		else:
			_verifyFileExistence(self.path, createIfNotExist=True, teeLogger=self.teeLogger, header=self.given,
								 strict=False, delimiter=self.delimiter)

	# -- reading the files ---------------------------------------------------
	def reload(self, log, f=None):
		"""Replay the whole store; ``f``: a loose file, open (at its start) and locked by the caller, to read it through. (The caller has the lock; in _atomic the writer thread calls it
		while the thread that has it waits.)"""
		reporter = _Reporter(self.path, log)
		reporter.follows = True
		try:
			self._noteDirMtime(_dirMtimeNs(self.path))
			if self.spec:
				self._loadSpec(reporter, log)
			else:
				self._loadLegacy(reporter, log, f)
			self.past = f is not None and f.fileno() in _PAST
			self.unreadable = reporter.incomplete()
			self.stopped = reporter.has('stopped')  # a stop policy ended the read (spec §4.10)
		except BaseException:  # (a strict header mismatch; a Ctrl-C the program catches): the next request reads again
			self.parts = None
			raise
		finally:
			reporter.flush()
		# (a look failed that the next may not, or another thread changed directory meanwhile: what was read may be another file)
		if reporter.failed or reporter.passing or reporter.path != self.path:
			self.parts = None  # read again at the next request

	def _legacyHeader(self, line, log):
		"""The header in effect for a loose file whose first line is ``line``: the one rule of ``--x-header``.

		``line`` is None when the file is missing, holds nothing, or its first line cannot be read or was in a damaged member. With a header
		given, line 1 is the header when it is that header (``_isHeaderLine``: the same cells, each without the
		whitespace around it), or when there is no line 1 yet (a write puts the header first). Otherwise 3.39's
		"Header mismatch" is printed and strict raises (nothing is written); loose, the file has no header and line 1
		is a row, for every request, the scrub included. Sets and returns ``self.header``."""
		header = self.given
		if any(header) and line is not None and not _isHeaderLine(header, line, self.delimiter):
			if line != self.mismatch or self.strict:  # (said once for the line, as 3.39 says it)
				self.mismatch = line
				_headerMismatch(header, line, log if log is not None else self.teeLogger, self.strict, self.delimiter)
			header = ['']
		self.header = header
		return header

	def _lineOneNow(self):
		"""The file's first line as it is now, read under the READ lock (_legacyFirstLine); None without a header given, for a
		file that is missing or holds nothing, or a first line that cannot be read."""
		line = None
		if any(self.given) and os.path.isfile(self.path):
			try:
				line = _legacyFirstLine(self.path, 'utf8', self.teeLogger) or None
			except Exception:  # a first line the codec cannot decode: the write or scrub that reads it reports it
				pass
		return line

	def _legacyHeaderNow(self, log):
		"""``_legacyHeader`` for the file as it is now (a write, ``clear`` or ``scrub`` that does not read it)."""
		return self._legacyHeader(self._lineOneNow(), log)

	def _noteDirMtime(self, dirMtime):
		self.dirMtime = dirMtime
		self.dirRacy = time.time() - dirMtime / 1e9 < _SERVE_RACY_SECONDS

	def _stamps(self, parts):
		stamps = {}
		for path in parts:
			try:
				stamps[path] = _specStamp(os.stat(path))
			except OSError:
				stamps[path] = None
		return stamps

	def _loadSpec(self, reporter, log):
		self.parts = _storeParts(self.path)[0]
		before = self._stamps(self.parts)
		load = _specLoad(self.path, self.delimiter, defaults=_normalizeDefaults(self.defaults, self.delimiter),
						 strict=self.strict, taskDic=self.mapping(), reporter=reporter, teeLogger=log,
						 verbose=self.verbose, now=lambda: self.path, partial=True)
		self.data, self.state, self.width = load.data, load.state, load.correctColumnNum
		if load.parts != self.parts or reporter.has('torn'):
			# The part list changed while it was read, or the read may be torn: the next sync reads it again.
			self.parts = load.parts
			self.stamps = {}
		else:
			# As the read kept saw each part when it opened it (a read done again saw them as they are
			# now); a part it did not open (skipped, spec §19.10.3, or after a stop, §4.10) keeps the
			# stamp taken before the read.
			self.stamps = dict(before)
			self.stamps.update((info.path, info.stamp) for info in load.infos if info.stamp is not None)
		info = load.infos[-1] if load.infos else None
		self.offset = info.committed if info is not None else 0
		self.lineNo = info.lines if info is not None else 0
		self.tailSeen = info.tail if info is not None else b''
		self.label = os.path.basename(self.parts[-1]) + ' ' if len(self.parts) > 1 else ''
		self.known = info.known if info is not None else None  # as read: the part may be rewritten since
		self.mine = self.stamps.get(self.parts[-1]) if self.parts else None

	def _loadLegacy(self, reporter, log, held=None):
		self.parts = [self.path] if _fileThere(self.path, reporter) else []
		self.stamps = self._stamps(self.parts)
		self.data = self.mapping()
		self.legacyDefaults = list(self.defaults)
		self.width, self.offset, self.lineNo, self.tailSeen = -1, 0, 0, b''
		self.mine = self.stamps.get(self.path)
		self.known = None  # the file's bytes as parsed (for _readAfter), when they end with a whole line, and a whole member
		self.header = self.given  # (no line 1: a write puts the header first)
		if self.parts:
			try:
				codec = _fileCodec(self.path)
				# A compressed file of no byte is no list to read (on a Python without its codec a read of it said that it tries it as it is). It is opened all the same: one that
				# may not be read fails, as a plain one does.
				empty = codec and self.stamps[self.path] and not self.stamps[self.path][1] and (held or _fileHoldsNothing(self.path))  # (that opens it, for which an NFS client asks its server. Held, it is
				# open: to close a second descriptor would let go of a lockf lock)
				# The bytes are hashed as they are parsed: a writer that takes no lock may change them meanwhile.
				with contextlib.suppress() if held else _readLock(self.path), contextlib.suppress() if held else _openToRead(self.path) as src, contextlib.closing(
						io.BytesIO() if empty else _HashingReader(held or src) if not codec else _openStreams(codec, _HashingReader(held or src)) if _codecSupported(codec) else
						openFileAsCompressed(self.path, mode='rb', teeLogger=self.teeLogger)) as f:
					if any(self.given):
						try:
							raw = f.readline()
						except Exception as e:  # L5: a stream damaged inside line 1 holds nothing more to read
							if not _isCompressedFile(self.path):
								raise
							reporter.note('damaged', None, _streamDamage(e))
							return
						if raw and any(self._legacyHeader(None if getattr(f, 'headless', False) else raw.decode('utf8', errors='replace'), log)):
							self.width, self.lineNo = len(self.header), 1  # the header: not a row
						elif raw:
							self._apply(raw, reporter)  # line 1 is a row
					self.width, self.offset, self.lineNo = _legacyReadLoop(
						f, self.path, self.data, self.width, self.lineNo, self.strict, self.delimiter,
						self.legacyDefaults, False, 'utf8', reporter, waits=True)
					# (not where the last member is damaged or the last line has no newline, nor with a codec this Python lacks)
					if self.offset == f.tell() and (not codec or isinstance(f, _MemberReader) and len(f.raw.damage) == f.raw.noted):
						hashed = f.raw.f if codec else f
						self.known = (None, None), hashed.size, hashed.digest
			except OSError as e:
				reporter.failure(e, 'could not read {} ({})'.format(self.path, e))
		self.label = ''

	def sync(self, log):
		"""Bring the view up to date with the files: follow appends, reload on anything else."""
		with self.lock:
			if self.parts is None or not self._current(log):
				self.reload(log)

	def _current(self, log, f=None):
		"""Follow what was appended to the files since they were last read; False when they changed in any other way. ``f``: the
		active part, open and locked by the caller, to read it through."""
		dirMtime = _dirMtimeNs(self.path)
		if dirMtime != self.dirMtime or self.dirRacy or not self.parts:  # (none: its name can be a link to what was away, 5.29)
			look = _Reporter(self.path)  # (never flushed)
			parts = _storeParts(self.path, look)[0] if self.spec else ([self.path] if _fileThere(self.path, look) else [])
			if not look.failed:  # (else it is listed again at the next request)
				if parts != self.parts:
					return False
				self._noteDirMtime(dirMtime)
		for path in self.parts:
			try:
				st = os.stat(path)
				if f is None and path == self.parts[-1] and _SERVED.get(st.st_dev) in _NFS:  # (what the client says of a name can be a minute old: _openToRead asks the server. Under the lock it has been asked.
					# No part before the last is written to, and to open each was a call or more for every one of them)
					with _openToRead(path) as now:
						st = os.fstat(now.fileno())
				stamp = _specStamp(st)
			except OSError:
				return False
			# (Under the lock the bytes are compared where the file's times do not tell, _timesTell: a `popitem` gave a job that another host had taken and scrubbed away. On NFS only once after a read
			# without the lock. Where nothing is known of a .tsvz part, which ends within a member or a line, it is read anew under the locks that let it be, _atomic)
			doubt = f is not None and path == self.parts[-1] and not _timesTell(f, st, self.past) and (
				self.known or not self.spec or _HELD.get(f.fileno(), (None,))[0] in ('ofd', 'flock'))
			if (doubt or stamp != self.stamps.get(path)) and (path != self.parts[-1] or not self._follow(path, stamp, log, f, doubt)):
				if doubt:
					self.parts = None  # (the look without the lock goes by the stamp and reads nothing again: a pop of a .tsvz store with a lockf lock, and on Windows, looked without an end)
				return False
		return True

	def _follow(self, path, stamp, log, f=None, doubt=False):
		"""Replay what was appended to the active part; False when it changed some other way, or, compressed, by a member that is
		not whole (cut short, damaged or still being written). ``doubt``: the same ``stamp`` does not say here that nothing changed (_timesTell)."""
		codec = _parsePartName(path).codec
		if self.known is None or self.stamps.get(path) is None or self.stopped or (not self.spec and self.lineNo <= 1 and any(self.given)):
			# (no stamp: a read that may be torn, _loadSpec, is made again. A loose file's line 1 is read by a reload, which tells
			# whether it is the header, also once it is whole)
			return False
		past = f is not None and f.fileno() in _PAST
		try:
			if f is not None:
				raw = self._rest(f, stamp, doubt)
			else:  # A loose file is read under the READ lock (a .tsvz part: its steadiness is checked on reload).
				with (contextlib.suppress() if self.spec else _readLock(path)), _openToRead(path) as f:
					raw = self._rest(f, stamp)
		except OSError:
			return False
		if raw is None:
			return False
		data = raw
		if codec:
			# (as a whole read decodes them: zero bytes between two xz streams are padding in a loose file only)
			info, f = _PartInfo(path), io.BytesIO(raw)
			members = list(_decompressChunks(f, info) if self.spec else _checkedMembers(f, codec, info.damaged))
			if info.damaged:
				return False
			data = b''.join(members)
		end = data.rfind(b'\n') + 1
		if (codec or not self.spec) and end < len(data):
			return False  # 3.39 reads an unterminated last line as a record; a reload does too (a member's may go on in the next)
		took = raw if codec else raw[:end]  # (a plain .tsvz part's unfinished last line is read again)
		known = (None, None), self.known[1] + len(took), self.known[2].copy()
		known[2].update(took)
		parts, self.parts = self.parts, None  # (until all of it is done: after an error, or a Ctrl-C that the program catches, it is read whole)
		reporter = _Reporter(self.path, log)
		try:
			if end and self.spec:
				self._replay(data[:end], path, reporter)
			elif end:
				for raw in data[:end].split(b'\n')[:-1]:
					self._apply(raw + b'\n', reporter)
			tail = data[end:]
			if tail and tail != self.tailSeen:
				reporter.note('tail', None, 'ignored uncommitted bytes after the last newline: {!r}'.format(tail[:80]))
			self.tailSeen = tail
		finally:
			reporter.flush()
		self.offset += end
		self.known, self.past = known, past
		self.mine = stamp
		self.stamps[path] = stamp
		self.parts = parts
		return True

	def _rest(self, f, stamp, doubt=False):
		"""What the active part, open as ``f``, holds after the bytes read so far; None when it does not begin with them, or is not
		the file that ``stamp`` is of, its _specStamp by name (another was put in its place).

		They are all compared, as neither its inode, its size and times nor its last bytes tell an append from a rewrite in place
		that a row was appended to; but not where only this store's own appends came since (``mine``), which an equal ``stamp`` says
		only without ``doubt`` (_follow)."""
		if os.fstat(f.fileno()).st_ino != stamp[0]:
			return None
		if stamp == self.mine and not doubt:
			f.seek(self.known[1])
			rest = f.read()
			if _specStamp(os.fstat(f.fileno())) == stamp:
				return rest
		found = _readAfter(f, self.known)
		return found and found[0]

	def _farBehind(self):
		"""True when so much was appended since the last look that to read it takes longer than to compare what is known (it does
		from a thirtieth of that on: 100 MB were read in 1 to 3 s, and compared in 45 ms): not work for a lock's time."""
		try:
			return self.known is None or 30 * (os.stat(self.parts[-1]).st_size - self.known[1]) > self.known[1]
		except (OSError, IndexError):  # (gone, or never there)
			return True

	def _apply(self, raw, reporter):
		"""Replay one line appended to a loose file into the view, as a 3.39 read does."""
		self.lineNo += 1
		try:
			text = raw.decode('utf8')
		except UnicodeDecodeError:
			text = raw.decode('utf8', errors='replace')
			reporter.note('decode', 'line {}'.format(self.lineNo), 'invalid utf8 replaced with U+FFFD')
		self.width, _ = _processLine(text, self.data, self.width, strict=self.strict, delimiter=self.delimiter,
									 defaults=self.legacyDefaults, reporter=reporter)

	def _replay(self, data, path, reporter):
		"""Replay the committed lines ``data`` appended to the active part ``path`` into the view (spec §7)."""
		if self.stopped:
			return  # a stop policy ended the read: nothing after it is read (spec §4.10)
		lines = []
		offset = self.offset
		for raw in data.split(b'\n')[:-1]:
			lines.append((raw + b'\n', offset))
			offset += len(raw) + 1
		if self.offset == 0 and lines[0][0].startswith(b'\xef\xbb\xbf'):  # only at the start of a part (spec §4.7)
			lines[0] = (lines[0][0][3:], 3)
			reporter.note('bom', '{}line {}'.format(self.label, self.lineNo + 1), 'stripped a UTF-8 byte order mark')
		info = _PartInfo(path, '')  # (a compressed part's lines are decoded already)
		for _, _, _, record in _specReplayLines(lines, info, self.label, self.state, self.delimiter, reporter, self.lineNo):
			if record is None:
				continue
			key, row = record
			if row is None:
				self.data.pop(key, None)
			else:
				self.width = _specPadRow(row, self.state, self.width)
				self.data[key] = row
		self.lineNo = info.lines
		if info.stopped:
			self.stopped = self.unreadable = True

	def _fresh(self, log):
		"""Read-your-writes (spec §21.8): wait for queued writes, then follow the files."""
		self.writer.barrier()
		self.sync(log)

	# -- reads ----------------------------------------------------------------
	def missing(self, log):
		"""True when the store has no part (spec §20.2.2); the store is not read for it."""
		with self.lock:
			self.writer.barrier()
			return _storeMissing(self.path)

	def resolve(self, key):
		"""The key a requested key names (spec §20.2.7; _keyNames for a loose file)."""
		if self.spec:
			return _specNameKey(key, self.delimiter, self.state.strip, self.data)
		return _namedKey(_keyNames(key, self.delimiter), self.data)

	def read(self, log):
		with self.lock:
			self._fresh(log)
			return list(self.data.values())  # a row is replaced, never changed, once it is in ``data``

	def get(self, keys, log):
		"""Rows for ``keys`` and whether one was missing (spec §20.2 ``get``, §14.5)."""
		with self.lock:
			self._fresh(log)
			rows = []
			missing = False
			for key in keys:
				key = self.resolve(key)
				row = self.data.get(key)
				if row is None:
					missing = True
					if not (self.spec and self.state.returnDefaults):
						continue
					row = [key] + list(self.state.defaults[1:])
					row += [''] * (self.width - len(row))
				rows.append(list(row))
			return rows, missing

	def has(self, key, log):
		with self.lock:
			self._fresh(log)
			return self.resolve(key) in self.data

	def length(self, log):
		with self.lock:
			self._fresh(log)
			return len(self.data)

	def keys(self, log):
		with self.lock:
			self._fresh(log)
			return list(self.data)

	def verify(self, log):
		"""Checksum mismatches (spec §15), whether every part could be read, and whether that read met damaged data (§4.10). A loose file has
		no checksums; of a compressed one the members have their own."""
		with self.lock:
			self.writer.barrier()
			reporter = _Reporter(self.path, log)

			def look():
				if self.spec:
					return _specVerify(self.path, self.delimiter, reporter)
				if _isCompressedFile(self.path):
					self._loadLegacy(reporter, log)
				else:  # (a plain file has nothing to check but that it can be read: one that this user may not read is not sound)
					try:
						with open(self.path, 'rb'):
							pass
					except OSError as e:
						reporter.failure(e, 'could not read {} ({})'.format(self.path, e))
				return []

			def damage():  # (where the first of each kind is: of a member its offset alone, as the note says more once another one stands behind it)
				return {(where, (re.findall(r' member at byte \d+', detail) or [detail])[0])
						for kind, (_, where, detail) in reporter.mark() if kind in ('damaged', 'zero-fill')}
			try:
				mismatches = look()
				found = damage()
				# A member cut short at the end may be an append under way. Readers take no lock against those, so where damage is all that was found, it
				# counts only where a second look, a moment later (_HOLD_STILL), finds it at the same place: what the next append has begun by then
				# stands behind it.
				if found and not mismatches and not reporter.incomplete():
					time.sleep(_HOLD_STILL)
					reporter.rewind([])
					mismatches = look()
					found &= damage()
					if not found:
						reporter.discard('damaged')
				return mismatches, not reporter.incomplete(), bool(found)
			finally:
				reporter.flush()
				if not self.spec:
					self.parts = None  # (what that read made of the view is not taken over: the next request reads it, as reload() does)

	def partRows(self, log):
		with self.lock:
			self.writer.barrier()
			reporter = _Reporter(self.path, log)
			try:
				return _partRows(self.path, reporter)
			finally:
				reporter.flush()

	# -- writes ---------------------------------------------------------------
	def _payload(self, rows, log, first=_UNREAD):
		"""Bytes for ``rows`` (``[(cells, marker), ...]``), formatted as the direct writers format them. ``first``: the
		file's line 1 as _lineOneNow read it just before (a delete's, _dropKeys), else it is read here. For a .tsvz store
		anything given says that the header was checked just before. Where it is given no file is opened, unless it is None."""
		if self.spec:
			if rows and first is _UNREAD and any(self.header):
				_specCheckHeader(self.path, self.header, self.delimiter, self.strict, self.verbose, log)
			return _specFormatRecords(rows, self.delimiter).encode('utf-8')
		if first is _UNREAD:
			first = self._lineOneNow()  # (read once: the payload's header check takes it from here)
		self._legacyHeader(first, log)
		# Rows for a file that holds nothing yet are fitted to the header it is about to begin with.
		assume = self.header if any(self.header) and first is None and _fileHoldsNothing(self.path) else None
		return _legacyFormatPayload(self.path, [cells for cells, marker in rows], log, self.header, True, self.verbose,
									'utf8', self.strict, self.delimiter, assume=assume, first=first)[0]

	def _tombstone(self, key):
		"""Rows that delete ``key``: written with stripping off when it would strip ``key`` (spec §9.6)."""
		return _specTombstones([key], self.delimiter, self.state.strip) if self.spec else [([key], False)]

	def _dropKeys(self, rows, log, asNow=None, take=None):
		"""The deletions ``rows`` that are still to be written as lines (caller holds the lock). In a loose file of one
		column, where a lone key is a row, the keys' lines are taken out of the file instead (_legacyDropKeys), once
		everything queued is in it. A reset of the defaults is a line at every width.

		The file's width is asked with the header given, as the library's readers take it, even when line 1 is not it and
		is a row to this command (_legacyHeader): a line is a deletion or a row by that one answer, so a reader given that
		header reads what this command deleted the same way, and the command's own count is kept too (_legacyDropKeys,
		``xHeader``).

		Returns ``(rows, first)``: ``first`` is the line 1 read here for the header check, which the payload's check takes
		too (_payload); _UNREAD for a .tsvz store, and where a line was taken out and a reset is left to append (read again).

		``asNow`` and ``take`` (_atomic's) give the rows again once the file is locked for that, and right before it is written; where one gives None, or keys that
		no line holds, ``rows`` is None."""
		if self.spec:
			return rows, _UNREAD

		def named(rows):
			return rows and [cells[0] for cells, marker in rows if cells[0] != DEFAULTS_INDICATOR_KEY]
		keys = named(rows)
		first = self._lineOneNow()
		self._legacyHeader(first, log)  # (says a mismatch, and a strict store raises; whether line 1 is a row: _legacyDropKeys)
		if not keys or _legacyWidthNow(self.path, self.given, True, 'utf8', self.delimiter) > 1:
			return rows, first  # (a look at the first lines: what is queued cannot change them, so no wait for it)
		self.writer.barrier()

		def drop(goes=None):
			try:
				return _legacyDropKeys(self.path, (lambda f: named(asNow(f))) if asNow else keys, self.given, True, 'utf8', self.delimiter, True,
									   goes and functools.partial(take, goes))
			finally:
				self.parts = None  # read again at the next request (``asNow`` read no further than the rewrite does)
		dropped = self.writer.run(drop) if asNow else drop()  # (a delete's here, where a Ctrl-C ends the wait for another program's lock)
		if dropped is False:
			return rows, self._lineOneNow()
		if dropped is None:
			return None, _UNREAD
		rows = [row for row in rows if row[0][0] == DEFAULTS_INDICATOR_KEY]
		return rows, (_UNREAD if rows else first)  # (a reset still to append is checked against line 1 as written)

	def _durable(self, sync):
		return sync or (self.spec and self.state is not None and self.state.writeAck == 'disk')

	def _submit(self, rows, sync, log, first=_UNREAD):
		"""Queue ``rows`` (caller holds the lock); return ``(job, durable)`` or None when there is nothing to write.
		``first``: see _payload."""
		payload = self._payload(rows, log, first)
		if not payload:
			return None
		durable = self._durable(sync)
		return self.writer.submit(payload, durable), durable

	def _ack(self, queued, written=False):
		"""Acknowledge per spec §21.9: after fsync for ``disk``; after the write when ``written``; else at once."""
		if queued is None:
			return
		if queued[1] or written:
			try:
				self.writer.wait(queued[0])  # (a durable job is done once it is fsync'd)
			except BaseException:
				queued[0][4] = True  # (a Ctrl-C: it is not written, unless it is under way)
				raise

	def write(self, rows, sync, log, written=False):
		"""Append ``rows`` (``[(cells, marker), ...]``) as one batch: ``set`` and its bulk input."""
		with self.lock:
			queued = self._submit(rows, sync, log)
		self._ack(queued, written)
		self._wrote(rows, log)

	def _wrote(self, rows, log):
		if self.verbose and log is not None:  # as the direct writers report it
			log.teelog('Appended {} lines to {}'.format(len(rows), self.path) if rows else 'No lines to append to ' + self.path)

	def delete(self, rows, sync, log, written=False):
		"""Append the tombstones of ``delete`` (``[(cells, marker), ...]``) as one batch (spec §20.2.7), or in a loose file
		of one column take the keys' lines out (_dropKeys).

		Naming a key a reader would strip needs the store as it is now, read
		under the lock, so that delete is atomic (spec §21.8.2). Returns False,
		having written nothing, when that read could not be completed.

		A loose file's delete takes each key only as a reader makes of it (the
		first of _keyNames), never right-stripped: it reads nothing, and run
		again it takes no other row. A key that a reader makes nothing of
		(blanks alone) names nothing.
		"""
		if not self.spec:  # (outside the lock: a Ctrl-C at a loop's back jump inside a with can skip its exit, Python 3.12 to 3.14)
			rows = [([key], False) for key in (_keyNames(cells[0], self.delimiter)[0] for cells, marker in rows) if key]
		with self.lock:
			if self.spec and _specNamesKeys(rows, self.delimiter):
				self._fresh(log)
				if self.unreadable:
					return False
				rows = _specDeleteRows(rows, self.delimiter, self.state.strip, self.data)
			rows, first = self._dropKeys(rows, log)
			queued = self._submit(rows, sync, log, first)
		self._ack(queued, written)
		self._wrote(rows, log)
		return True

	def _atomic(self, act, sync, log, drops=False):
		"""The answer of ``act()``, which looks at the view and gives ``(rows, answer)``: the rows to append for that answer, or
		none. ``drops``: they delete (_dropKeys).

		One step for this store's other requests (its lock) and for every program that takes the store's append lock (spec
		§20.2.5): under that lock, on the writer thread (_ServeWriter.run), what was appended since the last look is followed, through
		the locked file itself (closing another descriptor of it would drop a lockf lock, and Windows lets none read it), and ``act``
		is asked again. A store that changed in another way is read whole without the lock first, and if it does so again meanwhile
		under it, a loose file through the locked one too: what is given is what the rewrite of a job list (_dropKeys) finds there, and
		nothing else. (A .tsvz store with a lockf lock, and on Windows, without the lock again until it held still.)"""
		def look():
			return ([], _SERVE_PARTIAL) if self.unreadable else act()

		def asNow(f):  # (the rows by the store as it is, its active part open and locked as ``f``; None: to be looked at again)
			nonlocal rows, answer, taken
			rows = taken = None
			if self.parts is None or not self._current(log, f):
				if not fresh or self.spec and _HELD.get(f.fileno(), (None,))[0] not in ('ofd', 'flock'):
					return None  # (a .tsvz store is opened and closed by its parts' names, which only those two locks allow)
				f.seek(0)
				self.reload(log, f)
				if self.parts is not None and os.fstat(f.fileno()).st_ino not in [(_specFileStamp(p) or (0,))[0] for p in self.parts[-1:]]:
					self.parts = None  # (another file was put in its place, or a newer part begun: that one is to be read, and locked)
					return None
			rows, answer = look()
			return rows

		def take(goes):  # (asked last, right before the write: a Ctrl-C from here on is told which job that is)
			nonlocal rows, taken
			taken = rows and answer
			if not goes():
				rows = taken = None  # (nobody waits for the answer any more: the row stays)
			return rows

		def payload(goes, f):  # (asked at each look of the append: _specAppendTo. ``made``: the rows that ``text`` says)
			return asNow(f) and take(goes) and (text if rows == made else self._payload(rows, log, None if self.spec else first))

		def notSynced(e):  # (a pop's row is out of the file: its answer is its only copy. A stop says it too: flush)
			self.writer.unsynced, self.writer.syncError = True, e
			_warn('TSVZ error: {}: fsync failed: {}'.format(self.path, e), log, 'error')

		def append(goes):
			self._append(functools.partial(payload, goes), durable and not drops)
			if rows:  # (as after a batch of the writer's own)
				self.writer.failing, self.writer.unsynced = None, self.writer.unsynced or not durable
				if self._durable(sync) and (drops or not durable):  # (or what was just followed asks for it)
					try:
						self._fsync()
					except OSError as e:
						if not drops:
							raise
						notSynced(e)
		with self.lock:
			self.writer.barrier()  # (nothing is queued from here on, but by a signal handler, which waits until it is written)
			fresh, rows = False, None  # (the view at hand first: where it has rows to write, the files are compared once, under the lock)
			taken = None  # (the answer whose row the writer thread takes out just now, or has)
			try:
				while rows is None:
					if fresh or self.parts is None or self._farBehind():
						self.sync(log)
					rows, answer = look()
					if not rows and not fresh:
						fresh, rows = True, None
						continue
					first = _UNREAD
					if rows and drops:
						try:
							rows, first = self._dropKeys(rows, log, asNow, take)
						except (OSError, MemoryError) as e:
							# (An error of the rewrite that this is in a file of one column fails the pop, though the row can be out by then: it can have
							# stopped half way through the other rows too, and a loop of pops went on over that, 5.32's reviews. So it says which row
							# that is: nothing else does. An open that fails, which names the file, has taken none.)
							note = ' ({} was not given, {} the file)'.format(answer[0], 'and is in' if getattr(e, 'unchanged', False) else 'but can be out of')
							if isinstance(e, MemoryError):
								e.args = ((str(e) or 'out of memory') + note,)
							elif e.filename is None and e.strerror:
								e.strerror += note
							raise
					if rows:
						made, text, durable = rows, self._payload(rows, log, first), self._durable(sync)
						self.writer.run(append)
					fresh = True
				self.gave = drops and taken
			except BaseException as e:  # (such as a Ctrl-C in the wait for the writer thread, which goes on)
				# (its row is in nobody's hands then, whatever a signal handler raised: said now, as a second Ctrl-C would end that thread too, and to the store's
				# logger, as no reply is going to carry it)
				if drops and taken and getattr(e, 'uncut', False):  # (_writeOrCut)
					e.strerror += ' ({} was not given, but can be out of the file)'.format(self.delimiter.join(taken))
				elif drops and taken and not getattr(e, 'ofJob', False):
					_warn('TSVZ error: {}: interrupted ({} was not given, but can be out of the file)'.format(self.path, self.delimiter.join(taken)), self.teeLogger, 'error')
				raise
		return answer

	def pop(self, key, sync, log):
		"""Atomically return the row of ``key`` and append its tombstone; None when it is missing."""
		def act():
			name = self.resolve(key)
			return (self._tombstone(name), list(self.data[name])) if name in self.data else ([], None)
		return self._atomic(act, sync, log, drops=True)

	def popitem(self, last, sync, log):
		"""Atomically return the row of the last (or first) live key and delete it; None when empty."""
		def act():
			if not self.data:
				return [], None
			if not last:
				key = next(iter(self.data))
			else:  # a dict is reversible from Python 3.8
				key = next(reversed(self.data)) if hasattr(self.data, '__reversed__') else list(self.data)[-1]
			return self._tombstone(key), list(self.data[key])
		return self._atomic(act, sync, log, drops=True)

	def setdefault(self, cells, sync, log):
		"""Atomically return the row of ``cells[0]``, appending ``cells`` first when the key is missing."""
		def act():
			row = self.data.get(self.resolve(cells[0]))
			return ([(cells, False)], None) if row is None else ([], list(row))
		with self.lock:
			row = self._atomic(act, sync, log)
			if row is None:  # written
				size = self.mine and self.mine[1]  # (the file's, as this left it)
				self.sync(log)
				row = self.data.get(self.resolve(cells[0]))  # (named again: what was written may be the key it names now)
				if row is None and not (self.known and self.known[1] == size):
					row = cells  # (another program has taken it since)
				row = list(row) if row is not None else None
		return row

	def clear(self, log):
		"""``clear`` (spec §20.2) through the library; True when the store was cleared."""
		with self.lock:
			self.writer.barrier()
			try:
				if self.spec:
					return _specClearTabularFile(self.path, teeLogger=log, header=self.header, verifyHeader=self.strict,
												 verbose=self.verbose, delimiter=self.delimiter) is not False
				self._legacyHeaderNow(log)  # a strict mismatch is an error; else the file is left with the header given
				return clearTabularFile(self.path, teeLogger=log, header=self.given, verifyHeader=False,
										verbose=self.verbose, delimiter=self.delimiter) is not False
			finally:
				self.parts = None  # read again at the next request

	def scrub(self, log):
		"""``scrub`` (spec §20.2) through the library; True when done, False when refused, None when the read
		stopped at damaged data and the store was rewritten from what was read (spec §4.10)."""
		with self.lock:
			self.writer.barrier()
			try:
				if self.spec:
					return _specScrub(self.path, teeLogger=log, verifyHeader=False, verbose=self.verbose,
									  strict=self.strict, delimiter=self.delimiter, defaults=self.defaults)[1]
				# Line 1 is the header exactly when every read takes it for one, so the scrub keeps what they read; a
				# scrub never changes line 1, so a row equal to the header given never becomes line 1.
				header = self._legacyHeaderNow(log)
				return _legacyScrub(self.path, teeLogger=log, header=header, verifyHeader=True, verbose=self.verbose,
									strict=self.strict, delimiter=self.delimiter, defaults=self.defaults)[1]
			finally:
				self.parts = None  # read again at the next request

	def flush(self):
		"""Write and fsync everything submitted so far (``stop``, spec §21.9)."""
		self.writer.barrier()
		with self.lock:  # (a scrub or clear under way holds it: the answer to a stop waits for that)
			if self.writer.unsynced:  # (else there is nothing of its own to sync, and it may be a store that it can only read)
				try:
					self._fsync()
				except OSError as e:
					self.writer.syncError = e
			if self.writer.syncError is not None:  # (kept: Linux tells of a write that the disk did not take once, and a sync after that works)
				raise self.writer.syncError

	def close(self):
		"""Write and fsync everything queued and stop the writer."""
		self.writer.close()

	# -- called by the writer thread -----------------------------------------------
	def _append(self, payload, fsync):
		"""Append ``payload`` (_specAppendTo) to the active part. ``mine`` goes on naming it where nobody came between the last
		look, or the last of these, and this one."""
		reporter = _Reporter(self.path, self.teeLogger)
		try:
			if self.spec:
				active = _storeParts(self.path)[1]
				done = _specAppendPayload(
					active, payload, reporter, fsync=fsync, memberSize=getattr(self.state, 'memberSize', None),
					header=lambda: _specBeginning(active, self._keptName[0], self.given, self.createDefaults, self.delimiter))
			else:
				codec = _fileCodec(self.path)
				_requireCodec(codec)
				header = None  # a file that holds nothing gets the header given first (_appendOpen)
				if any(self.given):
					header = functools.partial(_encodeRow, _sanitize(self.given, delimiter=self.delimiter),
											   self.delimiter, 'utf8', 'strict', what='header')
				done = _lockedAppend(self.path, payload, 'newline', reporter, fsync=fsync, header=header, codec=codec,
									 wide=_RowsAsWide(self.given, 'utf8', self.delimiter))
			if done:
				self.mine = done[2] if done[1] == self.mine else None
		finally:
			reporter.flush()

	def _fsync(self):
		path = _storeParts(self.path)[1] if self.spec else self.path
		_refuseNoFile(path)  # (a FIFO that has taken the file's name: the open would wait on it for good, and so would a stop)
		if os.path.exists(path):
			with open(path, 'ab') as f:
				_fsync(f.fileno())


# ===========================================================================
# Write handler (tsvz-spec-v1 §21): the protocol
# ===========================================================================
_SERVE_PROTOCOL_VERSION = 1
#: A request or bulk line longer than this closes the connection (spec §21.10).
_SERVE_LINE_LIMIT = 64 << 20
#: operation -> (minimum, maximum) number of arguments (None: no maximum).
_SERVE_ARITY = {
	'read': (0, 0), 'len': (0, 0), 'keys': (0, 0), 'clear': (0, 0), 'scrub': (0, 0), 'verify': (0, 0),
	'parts': (0, 0), 'stop': (0, 0), 'get': (1, None), 'set': (1, None), 'append': (1, None),
	'delete': (1, None), 'has': (1, 1), 'pop': (1, 1), 'popitem': (0, 1), 'setdefault': (2, None),
}
#: The one status 1 that does not fail a TSVZClient's read: a missing store has no key (spec §21.10.4).
_SERVE_MISSING = 'no such store'
_SERVE_UNREADABLE = 'could not read every part of the store'
#: What pop, popitem and setdefault return instead of acting on a store they could not read whole.
_SERVE_PARTIAL = object()
#: Operations that fail on a missing store (spec §20.2.2).
_SERVE_NEED_STORE = ('read', 'get', 'has', 'len', 'keys', 'pop', 'popitem', 'scrub', 'verify', 'parts')
#: Seconds a stop gives the clients to read the answers being sent: one that reads takes the longest line there is
#: (_SERVE_LINE_LIMIT) in a fraction of one, and one that does not is cut off.
_SERVE_FINISH = 5
#: Seconds a stop waits before it says so, and takes a second Ctrl-C: nearly every stop is over by then, and a program that
#: passes a signal on (timeout, a shell) sends it twice within a moment.
_SERVE_TELL = 1
#: A pointer file larger than this is not one (spec §21.2).
_SERVE_POINTER_LIMIT = 64 << 10
#: Seconds a request whose handler went away waits for it to be gone, and ``tsvz stop`` once its handler has answered (tsvz-rs's
#: STOP_WAIT): room for a stop's writes and syncs on a slow disk, and for _SERVE_FINISH, which a client that does not read its
#: answer costs. A request whose handler is still at a scrub or clear after that gives up.
_SERVE_STOP_WAIT = 2 * _SERVE_FINISH + 20
#: tsvz-rs's answer, with status 1, to a request it no longer takes as it stops (its STOPPING): not applied.
_SERVE_STOPPING = 'the handler is stopping'


class _ServeUsage(Exception):
	"""A request that does not follow spec §21.5 / §21.7 (status 2)."""


def _serveEncode(value):
	"""A protocol field (spec §21.4): §13 with TAB, a leading '#' left as written."""
	return _specEncodeField(value, '\t')


def _serveRecordLine(cells, marker):
	"""A record as a protocol line: a marker key as written, a data key with ``<#>`` (spec §21.4)."""
	if marker:
		return '\t'.join([cells[0]] + [_serveEncode(cell) for cell in cells[1:]])
	return _specFormatRecord(cells, '\t')


def _serveDecodeLine(line):
	"""The fields of a protocol record line, decoded per §13."""
	return [_specDecodeField(field, '\t') for field in line.split('\t')]


def _serveParseRequest(line):
	"""Split a request line (spec §21.5) into ``(options, operation, args, rawArgs)``."""
	raw = line.split('\t')
	i = 0
	while i < len(raw) and raw[i].startswith('--'):
		i += 1
	if i >= len(raw) or not raw[i]:
		raise _ServeUsage('missing operation')
	return raw[:i], raw[i], [_specDecodeField(field, '\t') for field in raw[i + 1:]], raw[i + 1:]


def _serveNeedsBulk(line):
	"""True when ``line`` is ``set -`` / ``append -`` / ``delete -``: record lines up to ``#`` follow."""
	try:
		_, operation, _, raw = _serveParseRequest(line)
	except _ServeUsage:
		return False
	return operation in ('set', 'append', 'delete') and raw == ['-']


class _ServeLog(object):
	"""Per-request teeLogger: warnings and errors become ``#!`` lines and also go to ``logger``."""

	def __init__(self, logger=None):
		self.logger = logger
		self.lines = []

	def teelog(self, message, level='info', callerStackDepth=None):
		if level in ('warning', 'error', 'critical'):
			self.lines.append(str(message))
		if self.logger is not None:
			self.logger.teelog(message, level)


def _serveDispatch(store, line, bulk, log):
	"""Run one request against ``store`` (spec §21.7); return ``(status, rows, message)``.

	``rows`` hold the output's fields: each is one output line, as ``_specFormatRecord`` with TAB writes it.
	"""
	options, operation, args, raw = _serveParseRequest(line)
	for option in options:
		if option not in ('--sync', '--x-written'):
			raise _ServeUsage('unknown option {}'.format(option))
	sync = '--sync' in options
	written = '--x-written' in options  # TSVZ extension: acknowledge once written, report failures
	if operation not in _SERVE_ARITY:
		raise _ServeUsage('unknown operation {}'.format(operation))
	low, high = _SERVE_ARITY[operation]
	if len(args) < low or (high is not None and len(args) > high):
		raise _ServeUsage('wrong number of arguments for {}'.format(operation))
	isBulk = operation in ('set', 'append', 'delete') and raw == ['-']
	keys = args if operation in ('get', 'delete', 'has', 'pop') else args[:1]
	if operation not in ('read', 'len', 'keys', 'clear', 'scrub', 'verify', 'parts', 'stop', 'popitem') \
			and not isBulk and '' in keys:
		raise _ServeUsage('a KEY must not be empty')
	if operation in _SERVE_NEED_STORE and store.missing(log):
		return 1, [], _SERVE_MISSING  # spec §20.2.2
	if operation in ('set', 'append', 'delete'):
		if isBulk:
			reporter = _Reporter('<request>', log)
			try:
				rows = _parseRecordLines(bulk or [], '\t', True, operation == 'delete', reporter)
			finally:
				reporter.flush()
		elif operation == 'delete':
			rows = [([key], bool(_MARKER_RE.match(field))) for key, field in zip(args, raw)]
		else:
			rows = [(args, bool(_MARKER_RE.match(raw[0])))]
	elif operation == 'setdefault':
		if _MARKER_RE.match(raw[0]):
			raise _ServeUsage('setdefault takes a data KEY, not a marker')
		rows = [(args, False)]
	if operation in ('set', 'append', 'delete', 'setdefault') and not store.spec:
		for cells, marker in rows:
			if operation != 'delete' and cells[0].startswith('#') and not cells[0].startswith(DEFAULTS_INDICATOR_KEY):  # (as a reader takes the line; tsvz-rs too)
				return 1, [], 'the key {!r} begins with #: in a .tsv-family file its line is a comment, which no read gives; nothing was written'.format(cells[0])
		if _noFile(store.path):
			store._create()  # (made with a line 1, or a key deleted would be that line, a row)
	if operation in ('read', 'get', 'has', 'len', 'keys'):
		# The status is taken under the store lock the read ran under: another request's reload may change
		# ``unreadable`` once the lock is free.
		with store.lock:
			missing = False
			if operation == 'read':
				rows = store.read(log)
			elif operation == 'get':
				rows, missing = store.get(args, log)
			elif operation == 'has':
				rows, missing = [], not store.has(args[0], log)
			elif operation == 'len':
				rows = [[str(store.length(log))]]
			else:
				rows = [[key] for key in store.keys(log)]
			if store.unreadable:  # what could be read, and status 1 (spec §4.10, §21.8.5)
				return 1, rows, _SERVE_UNREADABLE
		return (3 if missing else 0), rows, ''
	if operation in ('set', 'append', 'delete'):
		if operation != 'delete':
			store.write(rows, sync, log, written)
		elif not store.delete(rows, sync, log, written):
			return 1, [], _SERVE_UNREADABLE + '; nothing was written'
		return 0, [], ''
	if operation in ('pop', 'popitem'):
		if operation == 'pop':
			row = store.pop(args[0], sync, log)
		else:
			if args and args[0] not in ('first', 'last'):
				raise _ServeUsage('popitem takes first or last')
			row = store.popitem(not args or args[0] == 'last', sync, log)
		if row is _SERVE_PARTIAL:
			return 1, [], _SERVE_UNREADABLE
		return (3, [], '') if row is None else (0, [row], '')
	if operation == 'setdefault':
		row = store.setdefault(args, sync, log)
		if row is _SERVE_PARTIAL:
			return 1, [], _SERVE_UNREADABLE
		return (3, [], '') if row is None else (0, [row], '')
	if operation in ('clear', 'scrub'):
		done = store.clear(log) if operation == 'clear' else store.scrub(log)
		if done is None:  # spec §4.10: rewritten from a read that stopped at damaged data
			return 1, [], ('the read stopped at damaged data (#_on_corruption_# stop); the store was rewritten from what '
						   'was read, and the original part was kept as a .damaged- copy')
		return (0, [], '') if done else (1, [], '{} refused; nothing was written'.format(operation))
	if operation == 'verify':
		mismatches, readable, damaged = store.verify(log)
		rows = [[str(field) for field in entry] for entry in mismatches]
		if readable and (rows or not damaged):
			return (4 if rows else 0), rows, ''
		return 1, rows, 'the store holds damaged data, which reads pass over' if readable else _SERVE_UNREADABLE
	if operation == 'parts':
		return 0, store.partRows(log), ''
	store.flush()  # stop, the one operation left (spec §21.9.3): a store that cannot be synced is answered with status 1
	return 0, [], ''


def _serveRespond(store, line, bulk=None, logger=None):
	"""The response to one request (spec §21.6), as lines without their '\\n'."""
	log = _ServeLog(logger)
	try:
		status, rows, message = _serveDispatch(store, line, bulk, log)
	except _ServeUsage as e:
		status, rows, message = 2, [], str(e)
	except Exception as e:
		status, rows, message = 1, [], str(e) or type(e).__name__
		if logger is not None:
			logger.teelog('tsvz: {}: request {!r} failed: {}'.format(store.path, line[:80], message), 'error')
	except BaseException:
		store.lock.letGo()  # (none held on entry: what a Ctrl-C left, bpo-29988; see _SectionLock)
		raise
	failing = store.writer.failing
	if failing:
		log.lines.append('TSVZ warning: {}: writes are failing ({}); writes acknowledged before they were written '
						 'may be lost'.format(store.path, failing))
	response = ['#!\t' + _serveEncode(text) for text in log.lines] + [_specFormatRecord(row, '\t') for row in rows]
	response.append('#{}\t{}'.format(status, _serveEncode(message)) if message else '#{}'.format(status))
	return response


def _serveParseResponse(lines):
	"""``(lines, diagnostics, status, message)`` from a response's lines (spec §21.6)."""
	out, diagnostics = [], []
	for line in lines:
		if line.startswith('#!'):
			diagnostics.append(_specDecodeField(line[3:], '\t'))
		elif line.startswith('#'):
			head, _, message = line[1:].partition('\t')
			status = int(head) if _ASCII_DIGITS_RE.match(head) else 1
			return out, diagnostics, status, _specDecodeField(message, '\t')
		else:
			out.append(line)
	raise _ServeLost('the response ended without a status line')


class _ServeLost(Exception):
	"""The connection to a handler broke during a request; whether it was applied is unknown. ``late``: no answer came in the
	client's ``timeout``."""

	def __init__(self, message, late=False):
		Exception.__init__(self, message)
		self.late = late


class _ServeLocal(object):
	"""The in-process stand-in for a handler connection: the same engine and requests, no socket."""

	def __init__(self, store):
		self.store = store

	def request(self, line, bulk=None):
		return _serveParseResponse(_serveRespond(self.store, line, bulk))

	def close(self):
		self.store.close()


def _serveGiveBack(backend, line):
	"""Put a row that ``pop`` or ``popitem`` took, and that cannot be handed over, back into the store, unless its key was set
	since (spec §21.9.4). ``line`` is the row as the response held it, and ``backend`` what the request went to (a _ServeLocal
	or a _ServeConnection). Return what became of the row, to follow "the row was": 'put back', or what else and the row taken,
	which is nowhere else then."""
	try:
		if '\t' in line:
			rows, _, status, message = backend.request('--sync\tsetdefault\t' + line)
		else:
			# A key alone, in a one-column loose file: setdefault takes two cells, so it is looked for, and set where it is gone (as
			# a bulk record: as an argument, the row '-' means a bulk request).
			rows, _, status, message = backend.request('get\t' + line)
			if not rows:
				rows, _, status, message = backend.request('--sync\tset\t-', [line])
	except Exception as e:
		status, message = 1, str(e) or type(e).__name__
	if status != 0:
		return 'not put back ({}): {}'.format(message or 'status {}'.format(status), line)
	if rows[:1] not in ([], [line]):  # (the row its key reads)
		return ('not put back as it was: its key reads {} (written since, or changed as the store now reads it); '
				'the row taken was: {}').format(rows[0], line)
	return 'put back'


# ===========================================================================
# Write handler (tsvz-spec-v1 §21): pointer files, connections and the server
# ===========================================================================
class _ServeBusy(Exception):
	"""Another handler holds the store's pointer file (spec §21.2); ``args[0]`` is its pointer, as a dict."""


class _ServeUnreachable(Exception):
	"""A pointer file whose handler cannot be used; ``quiet`` when that is expected (other host, no permission)."""

	def __init__(self, message, quiet=False):
		Exception.__init__(self, message)
		self.quiet = quiet


class _ServeSignal(BaseException):
	"""A signal ended ``tsvz serve`` while it read the store, before it served (_serveSignals). A BaseException, as
	KeyboardInterrupt is: a read takes an Exception for damage."""


def _servePointerPath(store):
	"""The pointer file of a store (spec §21.2): the store path plus ``.serve``."""
	return store + '.serve'


def _serveReadPointer(path):
	"""Read a pointer file without following links or blocking: ``(fields, stat, problem)``.

	``fields`` is None when there is no pointer file or it does not parse;
	``problem`` says why a file there cannot be a pointer file.
	"""
	try:
		fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
	except FileNotFoundError:
		return None, None, None
	except OSError as e:
		return None, None, '{} is not a regular file ({})'.format(path, e.strerror or e)
	with os.fdopen(fd, 'rb') as f:
		st = os.fstat(f.fileno())
		if not stat.S_ISREG(st.st_mode):
			return None, st, '{} is not a regular file'.format(path)
		try:
			data = f.read(_SERVE_POINTER_LIMIT + 1)
		except OSError as e:  # (the handler's lock keeps it from being read on an SMB mount of a Linux client before 7.0)
			return None, st, '{} cannot be read ({})'.format(path, e.strerror or e)
	if len(data) > _SERVE_POINTER_LIMIT:
		return None, st, '{} is too large to be a pointer file'.format(path)
	lines = data.decode('utf-8', 'replace').split('\n')
	if lines[0] != 'tsvz-handler\t{}'.format(_SERVE_PROTOCOL_VERSION):
		return None, st, None
	fields = {}
	for line in lines[1:]:
		name, tab, value = line.partition('\t')
		if tab:
			fields[name] = _specDecodeField(value, '\t')
	return fields, st, None


def _serveStoreOwner(store):
	"""The uid owning STORE (its unnumbered file, else its first part), or None."""
	parts = _storeParts(store)[0] if _isSpecPath(store) else ([store] if os.path.exists(store) else [])
	for path in parts:
		try:
			return os.stat(path).st_uid
		except OSError:
			continue
	return None


def _serveLookup(store):
	"""The pointer file of ``store``, checked as spec §21.2.4 requires: ``(info, problem)``.

	``info`` is None when there is no usable pointer file; ``problem`` then
	says why one that exists was not trusted (None: nothing to report).
	A pointer file is trusted only when it is a regular file owned by this
	user or by the store's owner, not writable by others, with one name, plain values
	and a Unix-domain socket address.
	"""
	path = _servePointerPath(store)
	for attempt in range(2):
		if attempt:
			time.sleep(0.05)  # a handler may be writing it
		fields, st, problem = _serveReadPointer(path)
		if problem:
			return None, problem
		if st is None:
			return None, None  # no pointer file: no handler
		if fields is not None and 'address' in fields and 'host' in fields:
			break
	else:
		return None, None
	if hasattr(os, 'geteuid'):
		trusted = (os.geteuid(), _serveStoreOwner(store))
		if st.st_uid not in trusted:
			return None, '{} is owned by uid {}, neither you nor the owner of the store'.format(path, st.st_uid)
		if st.st_mode & 0o022:
			return None, '{} is writable by others than its owner'.format(path)
	if st.st_nlink > 1:
		return None, '{} has a second name (a hard link)'.format(path)
	for name, value in fields.items():
		if any(ord(c) < 32 for c in value):
			return None, '{} has control characters in its {}'.format(path, name)
	address = fields['address']
	if not address.startswith('unix:'):
		return None, '{} names {}, which is not a Unix-domain socket'.format(path, address)
	if 'x-delimiter' in fields:  # written with backslash escapes, so that a TAB or NUL is no control character
		fields['x-delimiter'] = codecs.unicode_escape_decode(fields['x-delimiter'])[0]
	fields['owner'] = getattr(st, 'st_uid', None)
	return fields, None


def _serveHeld(path):
	"""Whether a handler holds the pointer file ``path``: its lock, which the system lets go of as the handler's process ends,
	so a handler that was killed holds none, nor does anyone hold a copy of the file. True where that cannot be told. The look takes a
	shared lock for a moment when none is held: a ``serve`` that starts in that moment tries again (_ServeHandle._takeFile)."""
	try:
		fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
		with os.fdopen(fd, 'rb') as f:  # (closing it lets go of what is taken here)
			fcntl.flock(f.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
	except OSError:
		return True
	return False


def _serveWaitGone(store, info, deadline):
	"""Wait until the handler ``info`` of ``store`` is gone, as tsvz-rs tells it: the pointer file no longer names it (its pid
	and address), which a handler that stops removes once what it took is written, or no process holds that file (it was
	killed). False when ``deadline`` (time.monotonic) comes first. A pointer file that cannot be read or is not trusted says
	nothing of the handler."""
	while True:
		found, problem = _serveLookup(store)
		if not problem and (found is None or (found.get('pid'), found['address']) != (info.get('pid'), info['address'])
							or not _serveHeld(_servePointerPath(store))):
			return True
		if time.monotonic() >= deadline:
			return False
		time.sleep(0.05)


class _ServeConnection(object):
	"""A connection to the handler a trusted pointer file names (spec §21.3–§21.6). ``pointer``: that file's path, for a client:
	it is used only while a handler holds it (spec §21.2.3). A copy of a served store's folder has a pointer file that names the
	handler of the original, which would take what is meant for the copy (5.29)."""

	def __init__(self, info, timeout=None, pointer=None):
		import socket
		if info.get('host') != socket.gethostname():
			raise _ServeUnreachable('it runs on host {}'.format(info.get('host')), quiet=True)
		address = info.get('address', '')
		owner = info.get('owner')
		if not address.startswith('unix:') or not hasattr(socket, 'AF_UNIX'):
			raise _ServeUnreachable('{!r} is not a Unix-domain socket this platform can reach'.format(address),
									quiet=True)
		try:
			sock = self._connectUnix(socket, address[5:], owner)
		except OSError as e:
			raise _ServeUnreachable(str(e), quiet=e.errno in (errno.EACCES, errno.EPERM))
		if pointer is not None and not _serveHeld(pointer):  # (once connected: the look takes a stale one's lock for a moment, and a serve may start then)
			sock.close()
			raise _ServeUnreachable('no process holds that file: it is a copy, or its handler was killed; it can be removed')
		sock.settimeout(timeout)
		self.info = info
		self.sock = sock
		self.rfile = sock.makefile('rb')
		self.lock = threading.Lock()

	@staticmethod
	def _connectUnix(socket, path, owner):
		"""Connect to the Unix socket ``path``, which must belong to ``owner`` (spec §21.2.4)."""
		st = os.lstat(path)
		if not stat.S_ISSOCK(st.st_mode):
			raise _ServeUnreachable('{} is not a socket'.format(path))
		if owner is not None and st.st_uid != owner:
			raise _ServeUnreachable('the socket {} is owned by uid {}, not by the owner of the pointer file'.format(
				path, st.st_uid))
		deadline = time.monotonic() + 0.5
		while True:
			sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
			try:
				sock.settimeout(max(0.05, deadline - time.monotonic()))
				sock.connect(path)
				break
			except OSError as e:
				sock.close()
				if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK) and time.monotonic() < deadline:
					time.sleep(0.01)  # the listen queue is full for a moment
					continue
				raise
		peer = getattr(socket, 'SO_PEERCRED', None)
		if peer is not None and owner is not None:
			uid = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, peer, struct.calcsize('3i')))[1]
			if uid != owner:
				sock.close()
				raise _ServeUnreachable('the process behind {} runs as uid {}, not as the owner of the pointer '
										'file'.format(path, uid))
		return sock

	def gone(self):
		"""Whether the handler has closed this connection, on which no request is under way. (Not select.select(), which takes no descriptor over 1023. To connect anew each time was too
		much for a handler with hundreds of clients, that all do so as the block that they waited for ends.)"""
		import selectors
		with selectors.DefaultSelector() as selector:
			selector.register(self.sock, selectors.EVENT_READ)
			return bool(selector.select(0))

	def request(self, line, bulk=None):
		"""Send one request, followed by ``bulk`` record lines and ``#`` when given; return the parsed response."""
		text = line + '\n'
		if bulk is not None:
			text += ''.join(record + '\n' for record in bulk) + '#\n'
		with self.lock:
			try:
				self.sock.sendall(_encodeText(text, 'utf-8'))  # nothing is sent for text that cannot be written
				lines = []
				while True:
					raw = self.rfile.readline()
					if not raw.endswith(b'\n'):
						raise _ServeLost('the handler closed the connection')
					line = raw[:-1].decode('utf-8', 'replace')
					lines.append(line)
					if line.startswith('#') and not line.startswith('#!'):
						return _serveParseResponse(lines)
			except OSError as e:
				raise _ServeLost(str(e), late=not isinstance(e, ConnectionError))

	def close(self):
		for thing in (self.rfile, self.sock):
			try:
				thing.close()
			except Exception:
				pass


_SERVE_CLASSES = {}


def _serveClasses():
	"""The socketserver classes of the handler; ``socketserver`` is imported on first use."""
	if not _SERVE_CLASSES:
		import socketserver

		class Handler(socketserver.StreamRequestHandler):
			def handle(self):
				self.server.serving.connection(self.rfile, self.wfile, self.request)

		_SERVE_CLASSES['handler'] = Handler
		if hasattr(socketserver, 'UnixStreamServer'):
			class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
				daemon_threads = True
				request_queue_size = 128
				timeout = 0.2  # seconds serve() waits for a connection before it looks whether to stop

				def get_request(self):
					try:
						return socketserver.UnixStreamServer.get_request(self)
					except OSError:  # (no descriptor is free: serve() would come back at once, and take a whole core until one is)
						time.sleep(0.05)
						raise

				def handle_timeout(self):
					self.serving.quiet()

			_SERVE_CLASSES['unix'] = UnixServer
	return _SERVE_CLASSES


def _serveSupported():
	"""True when this Python can serve: it has Unix-domain sockets (spec §21.3)."""
	return 'unix' in _serveClasses()


def _serveGroup(group):
	"""A group name or number as a gid (None stays None)."""
	if group is None or group == '':
		return None
	if _ASCII_DIGITS_RE.match(str(group)):
		return int(group)
	import grp
	return grp.getgrnam(group).gr_gid


def _serveIsStop(line):
	"""True when ``line`` is a well-formed ``stop`` request."""
	try:
		options, operation, args, _ = _serveParseRequest(line)
	except _ServeUsage:
		return False
	return operation == 'stop' and not args and set(options) <= {'--sync', '--x-written'}


class _ServeHandle(object):
	"""A running write handler for one store (spec §21; design §3).

	``lock()`` takes the pointer file, ``start(store)`` binds the socket and
	writes the pointer, ``serve()`` answers requests until ``stopping`` is set
	(``stop()``, a signal, the idle timeout), ``close()`` lets the requests taken
	end, writes everything and removes the pointer file and the socket.
	"""

	def __init__(self, storePath, logger=None, group=None, mode=None, idleTimeout=0):
		self.storePath = storePath
		self.logger = logger
		self.group = group
		self.mode = mode
		self.idleTimeout = idleTimeout
		self.pointer = _servePointerPath(storePath)
		self.pointerFile = None
		self.store = None
		self.server = None
		self.socketDir = None
		self.address = None
		self.guard = threading.Lock()
		self.active = 0
		self.sockets = set()
		self.lastActivity = time.monotonic()
		self.stopping = False  # True once anything stops it: serve() returns
		self.closing = False  # True once close() began: no request is taken any more
		self.taken = {}  # the requests taken and not yet answered: the connection of each -> whether its answer is being sent
		self.told = self.abandoned = False  # close() has said that it waits for them; a Ctrl-C after that ended the wait

	def lock(self):
		"""Take over the pointer file (spec §21.2.3); raise ``_ServeBusy`` when another handler has it.

		An existing pointer file must be a regular file. When no handler holds
		its lock it is stale and is removed, never written into: the handler
		then creates its own with O_EXCL, without following symbolic links.
		Errors other than "busy" (a file system without locks) raise OSError.
		"""
		flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
		try:
			try:
				fd = os.open(self.pointer, os.O_RDWR | flags)  # (for writing where that is allowed: NFSv4 locks no other file, flock(2))
			except OSError:
				fd = os.open(self.pointer, os.O_RDONLY | flags)
		except FileNotFoundError:
			fd = None
		except OSError as e:
			raise OSError('{} is not a regular file ({}); remove it'.format(self.pointer, e.strerror or e))
		if fd is not None:
			with os.fdopen(fd, 'rb') as old:  # (closed before the new one is made: an SMB mount keeps the name of an open file)
				if not stat.S_ISREG(os.fstat(old.fileno()).st_mode):
					raise OSError('{} is not a regular file; remove it'.format(self.pointer))
				if not self._takeFile(old):
					raise _ServeBusy(_serveReadPointer(self.pointer)[0] or {})
				if self._isPointer(old):
					self._removeLeft()
					os.unlink(self.pointer)  # stale: replace it rather than write into it
		try:
			fd = os.open(self.pointer, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
		except FileExistsError:
			raise _ServeBusy(_serveReadPointer(self.pointer)[0] or {})
		f = os.fdopen(fd, 'r+b')
		try:
			locked = self._takeFile(f)
		except OSError:
			f.close()
			try:
				os.unlink(self.pointer)
			except OSError:
				pass
			raise
		if not locked or not self._isPointer(f):
			f.close()
			raise _ServeBusy(_serveReadPointer(self.pointer)[0] or {})
		self.pointerFile = f

	@staticmethod
	def _takeFile(f):
		"""_tryLockFile for the pointer file ``f``, tried again while only looks at it hold it (_serveHeld: a shared lock, for a moment, which
		one of our own goes beside; a handler's own lock refuses that). For 0.5 s: a look takes microseconds, but its process can lose
		the processor in it."""
		until = time.monotonic() + 0.5
		while not _tryLockFile(f):
			try:
				fcntl.flock(f.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
			except OSError:
				return False
			fcntl.flock(f.fileno(), fcntl.LOCK_UN)  # (kept, two that start at once would keep each other out)
			if time.monotonic() >= until:
				return False
			time.sleep(0.002)
		return True

	def _removeLeft(self):
		"""Remove the socket that the handler of the stale pointer file left as it was killed, and then its folder, by the rule of
		tsvz-rs: both named as start() names them and this user's, as the pointer file is, and only where the socket refuses a
		connection (a copy of a served store's directory names the socket of a handler that lives)."""
		info = _serveLookup(self.storePath)[0] or {}
		folder, name = os.path.split(info.get('address', '')[len('unix:'):])
		if name == 's' and os.path.basename(folder).startswith('tsvz-') and info['owner'] == os.geteuid():
			try:
				_ServeConnection(info).close()
			except _ServeUnreachable as e:
				if isinstance(e.__context__, ConnectionRefusedError):
					with contextlib.suppress(OSError):  # (a folder that holds more stays)
						os.unlink(os.path.join(folder, name))
						os.rmdir(folder)

	def _isPointer(self, f, unsure=False):
		"""True while the pointer path still names the open file ``f``; ``unsure`` where the look fails (a mount that is away for a moment)."""
		try:
			return os.lstat(self.pointer).st_ino == os.fstat(f.fileno()).st_ino
		except OSError as e:
			return unsure and not isinstance(e, _MISSING)

	def start(self, store):
		"""Bind the socket for ``store`` and write the pointer file."""
		import socket
		import tempfile
		self.store = store
		classes = _serveClasses()
		gid = _serveGroup(self.group)
		mode = self.mode if self.mode is not None else (0o660 if gid is not None else 0o600)
		base = tempfile.gettempdir()  # (not $XDG_RUNTIME_DIR, which goes as its user's last session ends)
		# (a socket's path holds 107 bytes, on a Mac 103, and 16 of them are the folder's name and the socket's)
		self.socketDir = tempfile.mkdtemp(prefix='tsvz-', dir=base if len(os.fsencode(base)) <= 87 else '/tmp')
		path = os.path.join(self.socketDir, 's')
		self.server = classes['unix'](path, classes['handler'])
		if gid is not None:
			os.chown(self.socketDir, -1, gid)
			os.chown(path, -1, gid)
		os.chmod(path, mode)
		os.chmod(self.socketDir, 0o700 | (0o010 if mode & 0o070 else 0) | (0o001 if mode & 0o007 else 0))
		self.address = 'unix:' + path
		self.server.serving = self
		lines = ['tsvz-handler\t{}'.format(_SERVE_PROTOCOL_VERSION), 'address\t' + _serveEncode(self.address),
				 'host\t' + _serveEncode(socket.gethostname()), 'pid\t{}'.format(os.getpid())]
		if not store.spec:
			lines.append('x-delimiter\t' + _serveEncode(store.delimiter.encode('unicode_escape').decode('ascii')))
		f = self.pointerFile
		if hasattr(os, 'fchmod'):
			os.fchmod(f.fileno(), 0o644)  # readable by all, writable by its owner only
		f.seek(0)
		f.truncate()
		f.write(''.join(line + '\n' for line in lines).encode('utf-8'))
		f.flush()
		_fsync(f.fileno())
		self.lastActivity = time.monotonic()  # (idle from here on: a store can take longer to read than idleTimeout)

	def serve(self):
		"""Take connections in this thread, each answered in one of its own, until ``stopping`` is set."""
		while not self.stopping:
			self.server.handle_request()

	def stop(self):
		"""Make ``serve()`` return, within 0.2 s (from any thread)."""
		self.stopping = True

	def quiet(self):
		"""No connection came for a moment: stop once none has been open for ``idleTimeout`` seconds."""
		with self.guard:
			idle = self.idleTimeout and not self.active and time.monotonic() - self.lastActivity >= self.idleTimeout
		if idle:
			if self.logger is not None:
				self.logger.teelog('tsvz: {}: idle for {:g} s; stopping'.format(self.storePath, self.idleTimeout))
			self.stop()

	def close(self):
		"""Let the requests taken end, write and fsync everything, remove the pointer; only then stop listening and end the
		open connections.

		A client that finds the handler gone goes on with the files. A set of its that was still queued here would land on top
		of what it sets next, and a pop there would take a row whose deletion was still queued here."""
		self.stopping = True  # (from here on a signal raises nothing in this thread, _serveSignals)
		with self.guard:
			self.closing = True
		self._finishTaken()
		if self.store is not None:
			self.store.close()
		if self.pointerFile is not None:
			try:
				if self._isPointer(self.pointerFile) and not self.abandoned:  # (left where what was under way was cut, as a kill leaves it)
					os.unlink(self.pointer)
			except OSError:
				pass
			self.pointerFile.close()
			self.pointerFile = None
		if self.server is not None:
			self.server.server_close()  # (a client that connected meanwhile finds its connection ended, its request unread)
		if self.socketDir is not None:
			import shutil  # (it is there: tempfile, which made the directory, imports it)
			shutil.rmtree(self.socketDir, ignore_errors=True)
		with self.guard:
			sockets = list(self.sockets)
		self._cut(sockets)

	def _finishTaken(self):
		"""Wait until every request taken is answered. One that is worked on is waited for however long it takes: the exit would
		cut it, and a scrub or clear cut part way leaves the store half rewritten. A Ctrl-C ends that wait, once it is said. A
		client that does not read its answer is cut off after _SERVE_FINISH."""
		began = worked = time.monotonic()
		while self.taken and not self.abandoned:
			now = time.monotonic()
			if not all(list(self.taken.values())):
				worked = now
			elif now - worked > _SERVE_FINISH:
				self._cut(list(self.taken))
			if not self.told and now - began > _SERVE_TELL:
				self.told = True
				# (_warn: a terminal that is gone takes no message, and that must not end the wait. An error: -q shows it too, as from
				# here on a Ctrl-C cuts what is under way.)
				_warn('tsvz: {}: stopping once the requests under way are done; a Ctrl-C (SIGINT) from now on does not wait for '
					  'them, and can leave a scrub or clear half done'.format(self.storePath), self.logger, 'error')
			time.sleep(0.005)
		self.told, self.abandoned = False, bool(self.taken)  # (a Ctrl-C from here on, or as the last one ended, cuts nothing)

	@staticmethod
	def _cut(sockets):
		"""End these connections, whatever is being read from them or sent."""
		import socket
		for sock in sockets:
			try:
				sock.shutdown(socket.SHUT_RDWR)
			except OSError:
				pass

	def connection(self, rfile, wfile, sock=None):
		"""Answer the requests of one connection (spec §21.3–§21.10)."""
		with self.guard:
			self.active += 1
			if sock is not None:
				self.sockets.add(sock)
		try:
			while True:
				line = self._readLine(rfile)
				if line is None:
					return
				bulk = None
				if _serveNeedsBulk(line):
					bulk = []
					while True:
						record = self._readLine(rfile)
						if record is None:
							return
						if record == '#':
							break
						bulk.append(record)
				with self.guard:
					if self.closing:
						continue  # not taken: close() ends the connection, once what was taken is written
					moved = not self._isPointer(self.pointerFile, unsure=True)
					if not moved:
						self.taken[sock] = False
				if moved:  # (the store's folder was renamed: this handler would work on what is at the old name now)
					if self.logger is not None and not self.stopping:
						self.logger.teelog('tsvz: {}: {} is gone or was replaced; stopping'.format(self.storePath, self.pointer), 'error')
					self.stop()
					return
				try:
					stop = _serveIsStop(line)
					if stop:
						self.stop()  # (first: close() says what it waits for, and a flush that fails stops all the same)
					response = _serveRespond(self.store, line, bulk, self.logger)
					self.taken[sock] = True
					try:
						self._send(wfile, response)
					except OSError:
						self.taken[sock] = False
						self._putBack(line, response)
						raise
					# (Inside the try: a loop that ends in an ``if`` jumps back outside the exception table, Python 3.14.)
					if stop:
						return
				finally:
					del self.taken[sock]
		except OSError:
			return  # the client went away
		finally:
			with self.guard:
				self.active -= 1
				self.sockets.discard(sock)
				self.lastActivity = time.monotonic()

	def _putBack(self, line, response):
		"""The ``response`` to ``line`` could not be sent, as its client went away. That of a ``pop`` or ``popitem`` is the row's
		only copy: put the row back, and say what became of it."""
		rows = _serveParseResponse(response)[0]
		if not rows or _serveParseRequest(line)[1] not in ('pop', 'popitem'):
			return
		became = _serveGiveBack(_ServeLocal(self.store), rows[0])
		if self.logger is not None:
			self.logger.teelog('tsvz: {}: the answer to a pop could not be sent (its client went away); the row was {}'.format(
				self.storePath, became), 'info' if became == 'put back' else 'error')

	def _readLine(self, rfile):
		"""One request line without its terminator; None at the end of the connection or past the limit."""
		raw = rfile.readline(_SERVE_LINE_LIMIT + 1)
		if not raw.endswith(b'\n'):
			return None
		text = raw[:-1].decode('utf-8', 'replace')
		return text[:-1] if text.endswith('\r') else text

	def _send(self, wfile, lines):
		wfile.write(''.join(line + '\n' for line in lines).encode('utf-8', 'replace'))
		wfile.flush()


def _serveSignals(handle):
	"""Make SIGINT, SIGTERM and SIGHUP stop ``handle``; return a function that restores them.

	The first one is noted, and serve() returns: raised where the main thread stood, it could be swallowed there, and a second
	one could cut the stop. Only a read of the store before that is ended by an exception, once. A later one changes nothing,
	but for a Ctrl-C while close() waits for the requests under way, and has said so. A signal that is ignored (``nohup``)
	stays ignored.
	"""
	if threading.current_thread() is not threading.main_thread():
		return lambda: None

	def handler(signum, frame):
		if handle.stopping:
			handle.abandoned = handle.abandoned or (handle.told and signum == signal.SIGINT)
			return
		handle.stopping = True
		if handle.server is None:
			raise _ServeSignal()
	saved = []
	for name in ('SIGINT', 'SIGTERM', 'SIGHUP'):
		number = getattr(signal, name, None)
		if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
			saved.append((number, signal.signal(number, handler)))
	return lambda: [signal.signal(number, old) for number, old in saved]


class _Unconnected(object):
	"""A forked child's TSVZClient before its first request there: nothing to close (the parent's connection and engine
	stay the parent's)."""

	def close(self):
		pass


_UNCONNECTED = _Unconnected()


class TSVZClient(MutableMapping):
	"""A store kept by ``tsvz serve`` (spec §21), as a mapping with ``TSVZed``'s semantics.

	Every operation is one request to the handler that the store's pointer
	file names, so many processes share one loaded store and one writer. A
	``del`` of a key that ends in whitespace (in a ``.tsvz`` store, a lookup or
	``pop`` of one too) may first ask which live key it names, so another writer
	can come between.
	Without a running handler (or when it goes away) the client warns once
	and runs the same engine in this process: the code keeps working, it just
	does not share the loaded store. ``pop``, ``popitem`` and ``setdefault`` are
	one step either way (5.22): no two ``pop``s or ``popitem``s of clients, handlers
	or ``tsvz`` commands are given the same row, and no two ``setdefault``s both set
	a key, unless a new part of a ``.tsvz`` store is begun in that moment. A read, a
	set or a delete whose handler went away
	before it answered is made again once that one is gone; a ``pop``,
	``popitem``, ``setdefault``, ``clear`` or an ``update()`` with a marker in it (in
	a ``.tsvz`` store, also the delete of a key that ends in whitespace) raises
	``ConnectionError``, as does any request whose handler is still there 30 s
	later: it may or may not have been applied.

	- ``c[key]`` returns the row; for a missing key of a ``.tsvz`` store the
	  defaults row while ``#_return_defaults_when_missing_#`` is true (spec
	  §14.5), else ``KeyError``. ``get``, ``in``, ``len`` and iteration behave
	  like a dict; ``keys()``, ``values()`` and ``items()`` return lists.
	- Each of these raises ``OSError`` where the store could not be read (5.23). A missing store has
	  no key; a damaged one has the rows that could be read, but for one whose
	  ``#_on_corruption_#`` is ``stop``, which raises.
	- ``c[key] = value`` right-strips ``key`` and normalises ``value`` as
	  ``TSVZed`` does (a string is split on the delimiter, the key goes first,
	  the cells of a ``.tsv``-family file are right-stripped).
	- ``sync=True`` acknowledges every write only after it is on disk.
	- ``timeout``: seconds to wait for each answer (None: no limit); not for the wait for a compressed block that another program is
	  writing, which comes before a write is asked for.
	- ``fileName``: a relative path is taken as ``TSVZed`` takes it.
	- ``errors``: 'strict' (the default) raises a ``ValueError`` (``TSVZEncodeError``) for a write whose
	  key or value cannot be encoded as UTF-8 (a lone surrogate from a non-UTF-8 file name), before
	  anything is sent; 'replace' writes '?' for it. Any codec error handler is taken (a name that is
	  not one is a ``ValueError`` at construction); text goes to the handler as UTF-8, so what
	  ``'surrogateescape'`` would write as a raw byte arrives as U+FFFD. With 'strict' a
	  key that no store can hold (a lone surrogate) is a missing key, answered here with or without a
	  handler as ``TSVZed`` answers it (``KeyError`` or, while the store returns defaults for a missing
	  key, the defaults row; ``False``; the default; a delete that does nothing); with another handler
	  the key is the one a write of it stores (``'k?'`` for ``replace``). ``setdefault`` of a live key
	  returns its row whatever the default holds.
	"""

	_fileName = _keptPath

	def __init__(self, fileName, sync=False, timeout=None, teeLogger=None, errors='strict'):
		self._errors = _checkErrors(errors)
		self._fileName = fileName
		self._sync = sync
		self._timeout = timeout
		self.teeLogger = teeLogger
		_warnNoGil(teeLogger)
		self._spec = _isSpecPath(fileName)
		self.delimiter = get_delimiter(..., file_name=fileName)
		self._backend = None
		self._lock = _SectionLock()  # (never nested: a hold found at a request's start is a Ctrl-C's, see _SectionLock)
		self._cut = False  # a Ctrl-C cut the last request on the connection: its reply may still come (_request)
		self._connect()
		_CLIENTS[id(self)] = self

	def _afterFork(self):
		"""In a child that fork() made (_storesAfterFork): the connection, or the local engine, is the parent's. A request
		on the parent's connection could read the answer to the parent's (5.17: the parent's next read got the child's row),
		and the local engine's writer thread is not here (5.17: the child's first write waited for ever). The next request
		connects anew, as after a cut one (_request): a connection of its own, or an engine of its own that reads the file
		afresh. The parent's are dropped, and nothing of theirs is written here (the exit's close of the writer copy joins a
		thread that is not in the child). The lock is new too: a thread of the parent's may have held it at the fork."""
		self._lock = _SectionLock()
		if self._backend is not None:  # (a closed client stays closed)
			self._backend, self._cut = _UNCONNECTED, True

	def _connect(self):
		info, problem = _serveLookup(self._fileName)
		reason = problem or 'no handler is running'
		if info is not None:
			try:
				self._backend = _ServeConnection(info, self._timeout, _servePointerPath(self._fileName))
				self.delimiter = info.get('x-delimiter', self.delimiter)  # a loose store's, as its handler splits it
				return
			except _ServeUnreachable as e:
				reason = 'its handler cannot be used ({})'.format(e)
		_warnOnce(self, 'local', self._fileName, '{}; working on the files in this process'.format(reason),
				  self.teeLogger)
		self._backend = _ServeLocal(_ServeStore(self._fileName, delimiter=self.delimiter, teeLogger=self.teeLogger,
												create=True, kept=self._keptName))

	def _request(self, fields, write=False, bulk=None, retry=True):
		"""Send a request; return ``(lines, status, message)``. Usage errors raise ``ValueError``."""
		if bulk is None and fields in (['set', '-'], ['delete', '-']):
			bulk = ['-']  # (a - alone says that records follow, which the handler would wait for: the key - is sent as one, 5.29)
		if write:
			if self._errors == 'strict':
				self._checkSendable(fields, bulk)
			else:
				fields = [self._encoded(text) for text in fields]
				bulk = None if bulk is None else [self._encoded(text) for text in bulk]
		options = (['--sync'] if write and self._sync else []) + (['--x-written'] if write else [])
		line = '\t'.join(options + fields)
		try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
			with self._lock:  # one request at a time on the shared connection (and the wait for a block under the same hold: a close() waits for what has begun)
				# (not for a closed client, whose request raises below)
				if self._backend is not None and _awaitBlock(self._fileName, fields[0], self.delimiter) and not self._cut and isinstance(self._backend, _ServeConnection) and self._backend.gone():
					self._cut = True  # (the handler has stopped in that wait, and a pop, which is sent once, would then be told as one that may have been made)
				if self._cut:  # a Ctrl-C cut the last request: its reply may still come, and would answer this one
					self._backend.close()
					self._connect()
					self._cut = False  # (after the connect: one that fails leaves the next request to try again)
				try:
					for tries in (1, 2):
						try:
							lines, diagnostics, status, message = self._backend.request(line, bulk)
							if retry and status == 1 and message == _SERVE_STOPPING:
								raise _ServeLost(message)  # (tsvz-rs's handler, which closes the connection just after)
							break
						except _ServeLost as e:
							self._backend.close()
							# A request that did not come back is made again (but for a pop and the like), through a new handler or on the
							# files once this one is gone: what it took and has not written would land over what is done there.
							if not (retry and tries == 1 and (e.late or _serveWaitGone(
									self._fileName, self._backend.info, time.monotonic() + _SERVE_STOP_WAIT))):
								raise ConnectionError('the tsvz handler of {} {} ({}); {} {}'.format(
									self._fileName, 'did not answer' if e.late else 'went away', e, fields[0],
									'got no answer' if fields[0] in _CLI_READ_ONLY else 'may or may not have been applied'))
							self._connect()
				except BaseException:
					# Cut part way (a Ctrl-C, or an error that a signal handler of the program's raised): the reply, or the rest of a
					# bulk request, is left on the connection.
					self._cut = isinstance(self._backend, _ServeConnection)  # (a local engine has no reply to lose)
					if self._cut:
						self._backend.close()  # (now, not at the next request: a row popped for nobody goes back into the store)
					raise
		except BaseException:
			self._lock.letGo()
			raise
		for text in diagnostics:
			_warn(text, self.teeLogger, 'error' if text.startswith('TSVZ error:') else 'warning')
		if status == 2:
			raise ValueError(message)
		if status == 1 and (write or message != _SERVE_MISSING):
			raise OSError('{}: {}'.format(self._fileName, message))  # (a read's too: a key that could not be looked for is not a missing one)
		if status == 1:
			_warn('TSVZ warning: {}: {}'.format(self._fileName, message), self.teeLogger)
		return lines, status, message

	@staticmethod
	def _checkSendable(fields, bulk=None):
		"""Raise ``TSVZEncodeError`` when a field of a request cannot be sent as UTF-8."""
		for text in fields + (bulk or []):
			_encodeText(text, 'utf-8')

	def _encoded(self, text):
		"""``text`` as this client's ``errors=`` handler turns it into UTF-8 text: what a writer would store."""
		return _encodeText(text, 'utf-8', self._errors).decode('utf-8', 'replace')

	def _bare(self, key):
		"""``key`` right-stripped: in a .tsvz store of its spaces, tabs and line ends alone, as a reader of one keeps other white space
		(spec §10.2): a row set back with that stripped was a second row, and a delete of it could take the row of the stripped key."""
		return key.rstrip(' \t\r\n') if self._spec else key.rstrip()

	def _cells(self, key, value):
		"""``value`` normalised as ``TSVZed.__setitem__`` does, with ``key`` first, always right-stripped (_bare): whether ``key``
		itself is live only a look at the store tells. (The cells of a .tsvz store's as given: every reader strips them as the store says.)"""
		return _setCells(key, value, self.delimiter, self._bare, False if self._spec else None)[1]

	@staticmethod
	def _fields(cells):
		return [_serveEncode(cell) for cell in cells]

	@property
	def dialect(self):
		"""'tsvz' for tsvz-spec-v1 files (.tsvz/.csvz/.nsvz/.psvz), 'tsv' for 3.39-format files."""
		return 'tsvz' if self._spec else 'tsv'

	def _named(self, key, delete=False):
		"""``(text, absent)``: the key that ``key`` names, as it is sent, and whether no store can hold it.

		With ``errors='strict'`` text that is not UTF-8 (a lone surrogate) names no key: a writer
		refuses it and a reader reads the byte as U+FFFD, never as itself, so nothing is sent
		and the answer is that of a missing key, as ``TSVZed`` and ``TSVZedLite`` answer it.
		With another handler the key is what a write of it would store (``'k?'`` for ``replace``),
		as a ``TSVZed`` with that ``errors=`` writes the tombstone of it.

		A key that ends in whitespace is sent right-stripped, as a set stores it (_cells). But ``key`` itself may be live
		too, as another row (a<LF>), and comes first in a .tsvz store (spec §20.2.7) and for a legacy ``delete`` (the
		first of two _keyNames): there the handler is asked first which of them is live.
		"""
		key = str(key)
		if not key:
			return key, True  # (as in the other classes; a request with an empty KEY is a usage error)
		try:
			key.encode('utf-8')
		except UnicodeEncodeError:
			if self._errors == 'strict':
				return key, True
			key = self._encoded(key)
		stripped = self._bare(key) or key
		if stripped != key and (self._spec or (delete and len(_keyNames(key, self.delimiter)) > 1)):
			lines, status, _ = self._request(['get', _serveEncode(key)])
			if status == 0 and lines:
				return _serveDecodeLine(lines[0])[0], False
			# (3: neither is live. A legacy ``delete`` still sends ``key`` as given: a 5.19 handler not yet restarted says 3
			# for a<LF> alone, and deletes it.)
			if status != 3 or not self._spec:
				return key, False
		return stripped, False

	def __getitem__(self, key):
		name, absent = self._named(key)
		if absent:
			# A missing key reads as the defaults while the store says so (spec §14.5), which only the handler
			# knows: ask for a key that is not in the store (nobody writes 96 random bits) and name the row as asked.
			lines = self._request(['get', 'tsvz-absent-' + os.urandom(12).hex()])[0]
			if not lines:
				raise KeyError(key)
			row = _serveDecodeLine(lines[0])
			row[0] = self._bare(name)
			return row
		lines = self._request(['get', _serveEncode(name)])[0]
		if not lines:
			raise KeyError(key)
		return _serveDecodeLine(lines[0])

	def get(self, key, default=None):
		name, absent = self._named(key)
		if absent:
			return default
		lines, status, _ = self._request(['get', _serveEncode(name)])
		return _serveDecodeLine(lines[0]) if status == 0 and lines else default

	def __contains__(self, key):
		name, absent = self._named(key)
		if absent:
			return False
		return self._request(['has', _serveEncode(name)])[1] == 0

	def __len__(self):
		lines = self._request(['len'])[0]
		return int(lines[0]) if lines else 0  # (none: the store is missing; keys() is empty too)

	def __iter__(self):
		return iter(self.keys())

	def keys(self):
		return [_specDecodeField(line, '\t') for line in self._request(['keys'])[0]]

	def values(self):
		return [_serveDecodeLine(line) for line in self._request(['read'])[0]]

	def items(self):
		return [(row[0], row) for row in self.values()]

	def __setitem__(self, key, value):
		cells = self._cells(key, value)
		if not cells[0]:
			_warn('TSVZ error: {}: a key cannot be empty'.format(self._fileName), self.teeLogger)
			return
		self._request(['set'] + self._fields(cells), write=True)

	def __delitem__(self, key):
		"""Delete ``key``; a missing key is not an error (as in ``TSVZed``)."""
		key, absent = self._named(key, delete=True)
		if absent:
			return  # no such key: a missing key is not an error
		# Resending the delete of a key ending in whitespace could name, and delete, the stripped key (spec §20.2.7).
		retry = not (self._spec and _specStrippable(key, self.delimiter))
		self._request(['delete', _serveEncode(key)], write=True, retry=retry)

	_marker = object()

	def pop(self, key, default=_marker):
		name, absent = self._named(key)
		if absent:
			if default is TSVZClient._marker:
				raise KeyError(key)
			return default
		lines, status, _ = self._request(['pop', _serveEncode(name)], write=True, retry=False)
		if lines:
			return _serveDecodeLine(lines[0])
		if default is TSVZClient._marker:
			raise KeyError(key)
		return default

	def popitem(self, last=True):
		lines = self._request(['popitem', 'last' if last else 'first'], write=True, retry=False)[0]
		if not lines:
			raise KeyError('popitem(): {} is empty'.format(self._fileName))
		row = _serveDecodeLine(lines[0])
		return row[0], row

	def setdefault(self, key, default=None):
		"""The row of ``key``; when it is missing, first set it to ``default`` (None: only look it up)."""
		if default is None:
			return self.get(key)
		cells = self._cells(key, default)
		if len(cells) < 2:
			return self.get(key)
		if not cells[0]:  # (no store holds it: a set says so and writes nothing, and the default is given back, as a TSVZed does)
			self[key] = default
			return default
		if str(key) != cells[0]:
			# cells[0] is stripped as set strips it; a live key equal to ``key`` wins first (spec §20.2.7).
			row = self.get(key)
			if row is not None:
				return row
		if self._errors == 'strict':
			try:
				self._checkSendable(['setdefault'] + self._fields(cells))
			except TSVZEncodeError:
				# Nothing is written for it, so the handler need not decide: when the key is live the default is
				# never looked at (as TSVZed.setdefault, which asks `in` first), else the write is refused.
				row = self.get(cells[0])
				if row is not None:
					return row
				raise
		lines = self._request(['setdefault'] + self._fields(cells), write=True, retry=False)[0]
		return _serveDecodeLine(lines[0]) if lines else None

	def update(self, other=(), **kwds):
		"""Set many keys with one request (one batch append)."""
		pairs = list(other.items()) if hasattr(other, 'items') else list(other)
		pairs += list(kwds.items())
		bulk = []
		for key, value in pairs:
			cells = self._cells(key, value)
			if cells[0]:
				bulk.append(_serveRecordLine(cells, bool(_MARKER_RE.match(cells[0]))))
		if bulk:
			# (with a marker among the records, not made again: _cliRepeatable)
			self._request(['set', '-'], write=True, bulk=bulk, retry=not any(line.startswith('#') for line in bulk))

	def clear(self):
		# Not made again where the handler went away: made twice, it takes the rows another client set between the two.
		self._request(['clear'], write=True, retry=False)

	def setDefaults(self, defaults):
		"""Write ``defaults`` as the store's ``#_defaults_#`` marker (as ``TSVZed.setDefaults``)."""
		if isinstance(defaults, str):
			defaults = defaults.split(self.delimiter)
		cells = _textCells(defaults or [])
		if not cells or cells[0] != DEFAULTS_INDICATOR_KEY:
			cells = [DEFAULTS_INDICATOR_KEY] + cells
		width = 1 if self._spec or not any(cells[1:]) else _legacyWidthNow(self._fileName, (), False, 'utf8', self.delimiter)
		cells += [''] * (width - len(cells))  # (a loose file's column that they leave out has none)
		if width == 1 or '' not in cells[1:]:  # (1: where the reset below would be a row)
			self._request(['set'] + self._fields(cells), write=True)
		else:  # (a cell that a loose file's defaults line leaves empty is the one before it: a reset as wide goes first, 5.29)
			reset = cells[:1] + [''] * (len(cells) - 1)
			self._request(['set', '-'], write=True, bulk=[_serveRecordLine(row, True) for row in (reset, cells)])

	def move_to_end(self, key, last=True):
		raise NotImplementedError('a served store keeps first-appearance order (spec §3.4)')

	def rewrite(self, *args, **kwargs):
		raise NotImplementedError('a served store is compacted with `tsvz scrub`')

	mapToFile = hardMapToFile = rewrite

	def close(self):
		try:  # (a Ctrl-C that skipped the with statement's exit leaves no hold behind: see _SectionLock)
			with self._lock:
				if self._backend is not None:
					self._backend.close()
					self._backend = None
		except BaseException:
			self._lock.letGo()
			raise

	def __del__(self):
		try:
			self.close()
		except Exception:
			pass

	def __enter__(self):
		return self

	def __exit__(self, exc_type, exc_value, traceback):
		self.close()

	def __repr__(self):
		return 'TSVZClient({!r}, {})'.format(self._fileName, 'local' if isinstance(self._backend, _ServeLocal)
											   else 'served')


# ===========================================================================
# Command-line interface (tsvz-spec-v1 §20)
# ===========================================================================
_CLI_OPERATIONS = ('read', 'get', 'set', 'append', 'delete', 'clear', 'scrub', 'verify', 'parts',
				   'has', 'len', 'keys', 'pop', 'popitem', 'setdefault', 'serve', 'stop')
#: option -> (destination, takes a value). The 3.39 spellings -c/--header,
#: --defaults, -s/--strict and -f/--force are undocumented aliases of the
#: --x- extensions (spec §20.7.4).
_CLI_OPTIONS = {
	'-h': ('help', False), '--help': ('help', False),
	'-V': ('version', False), '--version': ('version', False),
	'-q': ('quiet', False), '--quiet': ('quiet', False),
	'-v': ('verbose', False), '--verbose': ('verbose', False),
	'--format': ('format', True),
	'-d': ('delimiter', True), '--delimiter': ('delimiter', True),
	'--x-header': ('header', True), '-c': ('header', True), '--header': ('header', True),
	'--x-defaults': ('defaults', True), '--defaults': ('defaults', True),
	'--x-strict': ('strict', False), '-s': ('strict', False), '--strict': ('strict', False),
	'--x-force': ('force', False), '-f': ('force', False), '--force': ('force', False),
	'--x-direct': ('direct', False), '--x-idle-timeout': ('idleTimeout', True),
	'--x-group': ('group', True), '--x-mode': ('mode', True),
}
_CLI_NEGATIVE_NUMBER_RE = re.compile(r'^-[0-9.]')
_CLI_USAGE = 'usage: tsvz [OPTION ...] OPERATION STORE [ARG ...]   (tsvz -h for help)'
_CLI_HELP = '''usage: tsvz [OPTION ...] OPERATION STORE [ARG ...]
       tsvz [OPTION ...] STORE [OPERATION] [ARG ...]   (3.39 form; OPERATION defaults to read)

TSVZ {version}: key-value stores in .tsv/.csv/.nsv/.psv files (TSVZ 3.39 rules)
and in .tsvz/.csvz/.nsvz/.psvz files (tsvz-spec-v1).

operations:
  read STORE                   print every live row
  get STORE KEY [KEY ...]      print the rows of KEYs (exit 3 if one is missing)
  set STORE KEY [VALUE ...]    write a row; KEY alone deletes it; '-' reads rows from stdin
  append ...                   same as set
  delete STORE KEY [KEY ...]   delete KEYs; '-' reads keys from stdin
  clear STORE                  empty the store; a .tsvz keeps its header and
                               markers, a .tsv the --x-header it is given
  scrub STORE                  compact the store in place (archival maintenance)
  verify STORE                 check #_checksum_*_# segments (exit 4 on a mismatch)
                               and look for damaged data (exit 1)
  parts STORE                  list the parts of a multi-part store
  has STORE KEY                exit 0 if KEY is live, 3 if not
  len STORE                    print the number of live keys
  keys STORE                   print the live keys
  pop STORE KEY                print the row of KEY and delete it (exit 3 if missing)
  popitem STORE [first|last]   pop the first or last live key (default: last)
  setdefault STORE KEY VALUE [VALUE ...]
                               print the row of KEY, setting it to the VALUEs if missing
  serve STORE                  keep STORE loaded and answer requests on a local socket
  stop STORE                   stop the server of STORE

options:
  -h, --help                   show this help
  -V, --version                show the version
  --format table|records       output format (default: table on a terminal, else records)
  -q, --quiet                  print errors only
  -v, --verbose                print more detail
  -d, --delimiter D            .tsv-family delimiter: tab, comma, pipe, null or one character
  --x-header H                 a .tsv's header: line 1 when it is H, else a row
                               (--x-strict: an error); a new file begins with H
  --x-defaults D               defaults row KEY D1 D2 ... joined by the delimiter (KEY is ignored)
  --x-strict, --x-force        turn the 3.39 column and header checks on or off (default: off)
  --x-direct                   work on the files even when a server runs
  --x-idle-timeout S           serve: stop after S seconds without connections
  --x-group G, --x-mode M      serve: let group G connect / set the socket's octal mode
  --                           every argument after this is positional
  (--x-header and --x-defaults decode backslash escapes such as \\t)

exit status: 0 done, 1 failed or refused, 2 usage error, 3 missing key, 4 checksum mismatch
'''


class _CliUsageError(Exception):
	"""A command line that does not follow spec §20.1 / §20.7 (exit status 2)."""


class _CliArgs(object):
	"""A parsed command line (spec §20.1)."""

	def __init__(self):
		self.help = False
		self.version = False
		self.quiet = False
		self.verbose = False
		self.format = None
		self.delimiter = ...
		self.header = ''
		self.defaults = None
		self.strict = False
		self.direct = False
		self.idleTimeout = None
		self.group = None
		self.mode = None
		self.operation = None
		self.store = None
		self.args = []
		self.writeArgs = None  # setdefault: the arguments as a writer must see them (a non-UTF-8 byte kept), when they differ from args


_CLI_UNDECODED_RE = re.compile('[\udc80-\udcff]')


def _cliDecodeArgv(argv, errors='replace'):
	"""Re-decode as UTF-8 the arguments holding bytes the locale could not decode (Python 3.6 under LANG=C).

	Only data arguments go through here: a STORE path stays as the OS decoded
	it, so that ``open()`` encodes it back to the same bytes. A byte that is
	not UTF-8 becomes U+FFFD, as a reader reads it (spec §4.8), so a lookup
	names the key that was stored; for ``errors='surrogateescape'`` it stays
	a lone surrogate, which a writer refuses.
	"""
	return [os.fsencode(arg).decode('utf-8', errors) if _CLI_UNDECODED_RE.search(arg) else arg for arg in argv]


def _cliParseArgs(argv):
	"""Split ``argv`` per spec §20.1 into a ``_CliArgs``; raise ``_CliUsageError`` if it does not parse.

	Options may appear anywhere before a lone ``--``. ``-`` and negative numbers
	(``-5``, ``-.5``) are positional. Single-letter flags combine (``-qv``) and a
	single-letter option takes its value attached (``-dcomma``). The first
	positional argument decides the form: an operation name selects
	``OPERATION STORE [ARG ...]``, anything else the 3.39
	``STORE [OPERATION] [ARG ...]`` form.
	"""
	args = _CliArgs()
	argv = list(argv)
	positionals = []
	i = 0
	while i < len(argv):
		arg = argv[i]
		i += 1
		if arg == '--':
			positionals.extend(argv[i:])
			break
		if not arg.startswith('-') or arg == '-' or _CLI_NEGATIVE_NUMBER_RE.match(arg):
			positionals.append(arg)
			continue
		if arg.startswith('--'):
			name, eq, value = arg.partition('=')
		elif len(arg) > 2 and _CLI_OPTIONS.get(arg[:2], (None, False))[1]:
			value = arg[2:]
			name, eq, value = arg[:2], '=', value[1:] if value.startswith('=') else value  # -dcomma, -d=,
		elif len(arg) > 2:
			name, eq, value = arg[:2], '', ''
			argv.insert(i, '-' + arg[2:])  # -qv: take one flag at a time
		else:
			name, eq, value = arg, '', ''
		if name not in _CLI_OPTIONS and name.startswith('--'):
			# A unique prefix of a long option, as 3.39's argparse accepted (--verb, --delim).
			matches = sorted(option for option in _CLI_OPTIONS if option.startswith(name) and option.startswith('--'))
			if len(set(_CLI_OPTIONS[option] for option in matches)) > 1:
				raise _CliUsageError('ambiguous option {}: {}'.format(name, ', '.join(matches)))
			if matches:
				name = matches[0]
		if name not in _CLI_OPTIONS:
			raise _CliUsageError('unknown option {}'.format(name))
		dest, takesValue = _CLI_OPTIONS[name]
		if takesValue:
			if not eq:
				if i >= len(argv):
					raise _CliUsageError('option {} needs a value'.format(name))
				value = argv[i]
				i += 1
			setattr(args, dest, value)
		elif eq:
			raise _CliUsageError('option {} takes no value'.format(name))
		elif dest == 'force':
			args.strict = False
		else:
			setattr(args, dest, True)
	if args.help or args.version:
		return args
	if args.format not in (None, 'table', 'records'):
		raise _CliUsageError('--format must be table or records, not {!r}'.format(args.format))
	if not positionals:
		raise _CliUsageError('missing OPERATION and STORE')
	if positionals[0] in _CLI_OPERATIONS:
		if len(positionals) < 2:
			raise _CliUsageError('{} needs a STORE'.format(positionals[0]))
		args.operation, args.store, args.args = positionals[0], positionals[1], positionals[2:]
	else:
		args.store = positionals[0]
		if len(positionals) == 1:
			args.operation = 'read'
		elif positionals[1] in _CLI_OPERATIONS:
			args.operation, args.args = positionals[1], positionals[2:]
		else:
			raise _CliUsageError('unknown operation: neither {!r} nor {!r} is one of {}'.format(
				positionals[0], positionals[1], ', '.join(_CLI_OPERATIONS)))
	if args.operation in ('read', 'clear', 'scrub', 'verify', 'parts', 'len', 'keys', 'serve', 'stop') and args.args:
		raise _CliUsageError('{} takes no arguments after STORE'.format(args.operation))
	if args.operation == 'popitem' and args.args not in ([], ['first'], ['last']):
		raise _CliUsageError('popitem takes first or last')
	if args.operation in ('has', 'pop') and len(args.args) > 1:
		raise _CliUsageError('{} takes one KEY'.format(args.operation))
	if args.operation == 'setdefault' and len(args.args) == 1:
		raise _CliUsageError('setdefault needs a KEY and a VALUE')
	if args.operation in ('get', 'set', 'append', 'delete', 'has', 'pop', 'setdefault'):
		if not args.args:
			raise _CliUsageError('{} needs a KEY'.format(args.operation))
		keys = args.args if args.operation in ('get', 'delete') else args.args[:1]
		if '' in keys:
			raise _CliUsageError('{}: a KEY must not be empty'.format(args.operation))
	return args


def _cliWrite(stream, text):
	"""Write ``text`` to ``stream`` as UTF-8 and flush (Python 3.6 under LANG=C cannot encode non-ASCII)."""
	buffer = getattr(stream, 'buffer', None)
	if buffer is None:
		stream.write(text)
	else:
		stream.flush()  # keep the order of text already written through the text layer
		try:
			data = text.encode('utf-8', 'surrogateescape')  # a STORE path the locale could not decode
		except UnicodeEncodeError:
			data = text.encode('utf-8', 'replace')
		data = memoryview(data)
		while data:  # (with PYTHONUNBUFFERED or python -u the stream is raw: one write may take a part of it only)
			took = buffer.write(data)
			if took is None:
				raise BlockingIOError(errno.EAGAIN, 'the output takes no more for now')
			data = data[took:]
	stream.flush()


class _CliLogger(object):
	"""``teeLogger`` for the CLI: every diagnostic on stderr (spec §20.5); ``quiet`` keeps errors only. What stderr does not take (none is
	there, its reader is gone, its disk is full) is dropped, and the work goes on. ``lasting``: a server's, which tries again once
	a disk that was full has room."""

	def __init__(self, stream, quiet=False, lasting=False):
		self.stream = stream
		self.quiet = quiet
		self.lasting = lasting

	def teelog(self, message, level='info', callerStackDepth=None):
		if self.quiet and level not in ('error', 'critical'):
			return
		try:
			_cliWrite(self.stream, '{}\n'.format(message))
		except (OSError, ValueError, AttributeError) as e:
			if not (self.lasting and getattr(e, 'errno', None) in (errno.ENOSPC, errno.EDQUOT, errno.EAGAIN)):
				_cliDropOutput(self.stream)  # (else the interpreter's last flush fails on it, and the command exits 120)


def _cliFormat(args, stdout):
	"""The output format (spec §20.4.3): ``--format``, else table on a terminal and records otherwise."""
	if args.format:
		return args.format
	try:
		return 'table' if stdout.isatty() else 'records'
	except Exception:
		return 'records'


#: Control characters, plus the bidi controls and line separators a terminal may act on (Trojan Source).
_CLI_CONTROL_RE = re.compile('[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069]')
_CLI_CONTROL_ESCAPES = {'\t': '\\t', '\n': '\\n', '\r': '\\r'}


def _cliTableCells(rows):
	"""``rows`` as a table shows them: control characters as ``\\r``, ``\\n``, ``\\t``, ``\\xNN`` or
	``\\uNNNN``, so no cell moves the cursor, reorders the line or sends the terminal an escape sequence.
	The table is for reading; records are exact (a backslash in a value is not escaped here)."""
	def escape(match):
		ch = match.group()
		return _CLI_CONTROL_ESCAPES.get(ch) or ('\\x{:02x}' if ch < '\u0100' else '\\u{:04x}').format(ord(ch))
	return [[_CLI_CONTROL_RE.sub(escape, str(cell)) for cell in row] for row in rows]


def _cliEmitRows(rows, args, stdout, spec, delimiter, headerRow=False, header=None):
	"""Print store rows for ``read`` / ``get`` (spec §20.4): §13 records, 3.39 records or a table.

	The table shows the rows only, each padded to the widest and none truncated to the
	terminal's width. ``headerRow`` keeps 3.39's ``read`` table of a loose file, whose
	first row is the file's header line; ``header``, a loose file's header line that is not
	a row (``--x-header``), is shown there instead. Records never hold it.
	"""
	if _cliFormat(args, stdout) == 'table':
		if headerRow and header:
			rows = [header] + rows
		rows = _cliTableCells(rows)
		if headerRow or not rows:
			if rows:  # (the header row as wide as the widest row: a row is shown whole, never cut to the header)
				width = max(len(row) for row in rows)
				rows[0] = rows[0] + [''] * (width - len(rows[0]))
			_cliWrite(stdout, pretty_format_table(rows, delimiter=delimiter) + '\n')
			return
		width = max(len(row) for row in rows)
		rows = [row + [''] * (width - len(row)) for row in rows]
		_cliWrite(stdout, pretty_format_table(rows, delimiter=delimiter, header=False, full=True) + '\n')
		return
	if spec:
		lines = [_specFormatRecord(row, delimiter) for row in rows]
	else:
		lines = [delimiter.join(_sanitize(row, delimiter=delimiter)) for row in rows]
	_cliWrite(stdout, ''.join(line + '\n' for line in lines))


def _cliEmitFields(rows, header, args, stdout):
	"""Print ``verify`` / ``parts`` rows: TAB-joined §13-encoded fields, or a table under ``header``."""
	if _cliFormat(args, stdout) == 'table':
		if rows:
			_cliWrite(stdout, pretty_format_table(_cliTableCells([header] + rows)) + '\n')
		return
	_cliWrite(stdout, ''.join('\t'.join(_specEncodeField(str(field), '\t') for field in row) + '\n' for row in rows))


class _CliStoreMissing(Exception):
	"""An operation that reads a store found none at STORE (spec §20.2.2, exit status 1)."""


def _cliDecodeEscapes(text, label, logger):
	"""Decode backslash escapes in an extension option's value as 3.39 did (``-c 'id\\tval'``).

	Unlike 3.39, non-ASCII text survives. A value that does not decode is
	reported and ignored ('' is returned), as in 3.39.
	"""
	if text.endswith('\\'):
		text += '\\'
	try:
		return codecs.decode(text.encode('latin-1', 'backslashreplace'), 'unicode_escape')
	except Exception:
		logger.teelog('tsvz: failed to decode {} {!r}; ignored'.format(label, text), 'warning')
		return ''


def _cliDelimiter(args, logger):
	"""STORE's delimiter: a strict extension's own (spec §5.1, §20.7), else ``-d``, else inferred from the name.

	A ``-d`` that does not decode is a usage error; one longer than a
	character is used, as 3.39 did, with a warning.
	"""
	given = None
	if args.delimiter is not ... and args.delimiter:
		try:
			given = get_delimiter(args.delimiter)
		except Exception:
			raise _CliUsageError('-d {!r} is not a delimiter'.format(args.delimiter))
	if _isSpecPath(args.store):
		expected = _EXTENSION_DELIMITERS[_parsePartName(args.store).ext]
		if given is not None and given != expected:
			logger.teelog('TSVZ warning: {}: -d {!r} conflicts with the file extension; using {!r} (spec §5.1)'.format(
				args.store, args.delimiter, expected), 'warning')
		return expected
	if given is None:
		return get_delimiter(args.delimiter, file_name=args.store)
	if len(given) != 1:
		logger.teelog('TSVZ warning: {}: -d {!r} is {} characters long; a delimiter should be one character'.format(
			args.store, args.delimiter, len(given)), 'warning')
	return given


def _cliStdinLines(stdin, reporter):
	"""The committed lines of ``stdin`` (spec §4.3, §20.3), decoded as UTF-8, without terminators.

	An unterminated last line is dropped and reported; a leading byte order
	mark is dropped.
	"""
	source = getattr(stdin, 'buffer', stdin)
	with contextlib.suppress(Exception):  # (one that does not block gave what had come so far, and the rest was lost without a word, 5.29)
		os.set_blocking(source.fileno(), True)
	data = source.read()
	if isinstance(data, str):
		data = data.encode('utf-8', 'surrogateescape')
	lines = data.split(b'\n')
	tail = lines.pop()
	if tail:
		reporter.note('stdin-tail', None, 'ignored an unterminated last line on standard input: {!r}'.format(tail[:80]))
	if lines and lines[0].startswith(b'\xef\xbb\xbf'):
		lines[0] = lines[0][3:]
	return [_decodeLine(raw, reporter, 'line {}'.format(lineNo)) for lineNo, raw in enumerate(lines, 1)]


def _parseRecordLines(texts, delimiter, spec, keysOnly, reporter):
	"""Parse record lines of a stream (spec §20.3) into ``[(cells, marker), ...]``.

	A spec store's line whose first field matches the reserved pattern is a
	marker line (``marker`` True, key kept as written), and its other fields are
	decoded per §13. A legacy file's line is what its reader makes of it
	(_processLine): a comment when it begins with '#', but for a #_defaults_#
	line, and its cells decoded by 3.39's rules. Comment lines and empty lines are
	skipped, and so is a line with an empty key (reported on ``reporter``).
	``keysOnly`` keeps the first field only.
	"""
	rows = []
	for lineNo, text in enumerate(texts, 1):
		fields = (text if spec else _fromOlder(text, delimiter)).split(delimiter)
		if keysOnly:
			fields = fields[:1]
		first = fields[0]
		marker = spec and bool(_MARKER_RE.match(first))
		isRow = marker or not first.startswith('#') or (not spec and first.startswith(DEFAULTS_INDICATOR_KEY))
		if not text or not isRow:
			continue
		if spec:
			cells = [first] + [_specDecodeField(field, delimiter) for field in fields[1:]] if marker else \
				[_specDecodeField(field, delimiter) for field in fields]
		else:
			cells = _unsanitize(fields, delimiter)
		if not cells[0]:
			reporter.note('empty-key', 'line {}'.format(lineNo), 'skipped a line with an empty key')
			continue
		rows.append((cells, marker))
	return rows


def _cliRequestLine(args):
	"""The protocol request (spec §21.5) for a parsed command line: its arguments are literal."""
	return '\t'.join([args.operation] + [_serveEncode(arg) for arg in args.args])


def _cliEmitServed(args, delimiter, logger, stdout, response, header=None):
	"""Print a response (``(rows, diagnostics, status, message)``) as the operation prints on the files (§20.8);
	return the exit status. ``header``: a loose file's header line in effect (``read``'s table shows it)."""
	rows, diagnostics, status, message = response
	for text in diagnostics:  # (an error of the handler's is one here too: -q shows it, as on the files)
		logger.teelog(text, 'error' if text.startswith('TSVZ error:') else 'warning')
	spec = _isSpecPath(args.store)
	operation = args.operation
	if operation in ('read', 'get', 'keys', 'pop', 'popitem', 'setdefault'):
		_cliEmitRows(rows, args, stdout, spec, delimiter, headerRow=operation == 'read' and not spec, header=header)
	elif operation == 'len':
		_cliWrite(stdout, ''.join(row[0] + '\n' for row in rows))
	elif operation == 'verify':
		_cliEmitFields(rows, ['path', 'line', 'algorithm', 'expected', 'computed'], args, stdout)
	elif operation == 'parts':
		_cliEmitFields(rows, ['index', 'ordinal', 'path', 'flags'], args, stdout)
	if message and status in (1, 2):
		logger.teelog('tsvz: {}: {}'.format(args.store, message), 'error')
	return status


_CLI_TAKEN = 'tsvz: {}: interrupted ({} was taken out, and may not have been printed)'


def _cliEmitTaken(args, delimiter, logger, stdout, response, backend, header=None):
	"""_cliEmitServed; a row that ``pop`` or ``popitem`` took and that cannot be printed (a closed pipe, a full disk) goes back
	into the store, through the ``backend`` it came from."""
	try:
		return _cliEmitServed(args, delimiter, logger, stdout, response, header=header)
	except BaseException as e:
		if args.operation not in ('pop', 'popitem') or not response[0]:
			raise
		if not isinstance(e, Exception):  # (a Ctrl-C: the row can be printed already, so it does not go back)
			if not isinstance(backend, _ServeLocal):  # (else _cliEngineOp says it)
				logger.teelog(_CLI_TAKEN.format(args.store, delimiter.join(response[0][0])), 'error')
			raise
		became = _serveGiveBack(backend, _serveRecordLine(response[0][0], False))
		_cliDropOutput(stdout)
		logger.teelog('tsvz: {}: the row taken could not be printed ({}); the row was {}'.format(args.store, e, became), 'error')
		return 1


def _cliDropOutput(stdout):
	"""What ``stdout`` could not take is dropped: the interpreter's last flush would fail on it again."""
	try:
		fd = stdout.fileno()
		os.dup2(os.open(os.devnull, os.O_WRONLY), fd)
	except Exception:
		pass


def _cliSetdefaultLookup(args, delimiter, logger, stdout, request):
	"""``setdefault`` whose arguments hold a byte that is not UTF-8 (spec §20.2.5): it never writes.

	A live KEY is printed as ``setdefault`` prints it and nothing is written; a missing one would have to be
	written with the byte, so it is refused. KEY is looked up as a reader reads it (U+FFFD for the byte, §20.2.7)
	with one ``get`` request (``request``): through a handler that is the handler's own view, in one request, never
	a write with the byte replaced; on the files it is the in-process engine's.
	"""
	rows, diagnostics, status, message = request('\t'.join(['get', _serveEncode(args.args[0])]))
	if status == 3:
		for text in diagnostics:
			logger.teelog(text, 'warning')
		_checkRow(_sanitize(args.writeArgs, delimiter=delimiter), delimiter, 'utf8', 'strict', None)  # raises
	return _cliEmitServed(args, delimiter, logger, stdout, (rows[:1] if status == 0 else [], diagnostics, status, message))


def _cliBulk(args, delimiter, logger, stdin):
	"""The record lines ``set -`` / ``delete -`` read from standard input (spec §20.3), else None."""
	if args.operation not in ('set', 'append', 'delete') or args.args != ['-']:
		return None
	source = _Reporter('<stdin>', logger)
	try:
		rows = _parseRecordLines(_cliStdinLines(stdin, source), delimiter, _isSpecPath(args.store),
								 args.operation == 'delete', source)
	finally:
		source.flush()
	return [_serveRecordLine(cells, marker) for cells, marker in rows]


def _cliEngineOp(args, delimiter, logger, stdin, stdout, bulk):
	"""Every operation but ``serve`` and ``stop``, on the files (spec §20.2). ``bulk``: _cliBulk's records.

	It is one request to an in-process write-handler engine, so it behaves as it does through a handler
	(§20.8), except that a ``delete`` that reads the store is not atomic against other writers (§20.2.5).
	"""
	operation = args.operation
	exists = not _storeMissing(args.store)
	if not exists and operation not in _CLI_CREATES:
		raise _CliStoreMissing()
	if operation == 'setdefault' and not exists:
		# What a refused setdefault would write is looked at before the store is created, so it creates nothing.
		header = _formatHeader(args.header, delimiter=delimiter)
		if any(header):
			_checkRow(header, delimiter, 'utf8', 'strict', what='header')
		if args.defaults and len(args.defaults) > 1:
			_checkRow(args.defaults, delimiter, 'utf8', 'strict', what='defaults')
		if args.writeArgs is not None:
			_checkRow(_sanitize(args.writeArgs, delimiter=delimiter), delimiter, 'utf8', 'strict', None)  # raises
	store = _ServeStore(args.store, delimiter=delimiter, header=args.header, defaults=args.defaults,
						strict=args.strict, teeLogger=logger, verbose=args.verbose,
						create=not exists and operation != 'clear' and _isSpecPath(args.store),  # (clear creates it itself; a loose file: _serveDispatch)
						createDefaults=None if operation == 'setdefault' else [], lazy=True)

	def request(line, bulk=None):
		"""The response to ``line``; the engine's messages go to stderr as they come, at their own level."""
		try:
			status, rows, message = _serveDispatch(store, line, bulk, logger)
		except _ServeUsage as e:
			status, rows, message = 2, [], str(e)
		return rows, [], status, message
	try:
		if args.writeArgs is not None:
			return _cliSetdefaultLookup(args, delimiter, logger, stdout, request)
		written = ['--x-written'] if operation in ('set', 'append', 'delete') else []  # a failed write fails
		with _rowFirst(operation, logger):  # (not around the close(), which can take long: what a Ctrl-C leaves to say is said before it)
			response = request('\t'.join(written + [_cliRequestLine(args)]), bulk)
			status = _cliEmitTaken(args, delimiter, logger, stdout, response, _ServeLocal(store),
								   header=store.header if any(store.header) else None)
	except (KeyboardInterrupt, SystemExit):  # (_cliEmitTaken says nothing for this store)
		if store.gave:  # (in its print, or in the few steps between that and the end of _atomic, which says it up to there)
			logger.teelog(_CLI_TAKEN.format(args.store, delimiter.join(store.gave)), 'error')
		raise
	finally:
		store.close()
	# (a write that may not outlast a power cut has failed, but for a pop's: its row is printed, and a script that took it for failed would drop it)
	return 1 if store.writer.syncError and operation not in ('pop', 'popitem') else status


def _cliServe(args, delimiter, logger, stdin, stdout):
	"""``serve STORE`` (spec §21.13): run a write handler for STORE in the foreground until it is stopped."""
	try:
		idle = float(args.idleTimeout) if args.idleTimeout else 0.0
		mode = int(args.mode, 8) if args.mode else None
		_serveGroup(args.group)
	except (ValueError, KeyError) as e:
		raise _CliUsageError('serve: bad --x-idle-timeout, --x-mode or --x-group ({})'.format(e))
	if not _serveSupported():
		logger.teelog('tsvz: {}: tsvz serve needs Unix-domain sockets, which Python does not provide on this '
					  'platform; tsvz commands work on the files'.format(args.store), 'error')
		return 1
	with contextlib.suppress(OSError, ValueError):  # (a descriptor for each client: a soft limit of 1024 is there for select(), not used here)
		resource.setrlimit(resource.RLIMIT_NOFILE, resource.getrlimit(resource.RLIMIT_NOFILE)[1:] * 2)
	handle = _ServeHandle(args.store, logger=logger, group=args.group, mode=mode, idleTimeout=idle)
	try:
		handle.lock()
	except _ServeBusy as e:
		info = e.args[0]
		logger.teelog('tsvz: {}: already served by pid {} on host {}'.format(
			args.store, info.get('pid', '?'), info.get('host', '?')), 'error')
		return 1
	except OSError as e:
		logger.teelog('tsvz: {}: cannot lock the pointer file {}: {}'.format(
			args.store, handle.pointer, e), 'error')
		return 1
	restore = _serveSignals(handle)  # before the pointer file announces this handler
	try:
		_warnNoGil(logger)
		store = _ServeStore(args.store, delimiter=delimiter, header=args.header, createDefaults=args.defaults,
							strict=args.strict, teeLogger=logger, verbose=args.verbose, create=True)
		handle.start(store)
		logger.teelog('tsvz: serving {} at {} (pid {})'.format(args.store, handle.address, os.getpid()))
		handle.serve()
	except _ServeSignal:
		pass
	finally:
		try:
			handle.close()
		finally:
			restore()
	if handle.abandoned:
		logger.teelog('tsvz: {}: stopped before the requests under way were done; a scrub or clear among them can have left the '
					  'store half rewritten'.format(args.store), 'error')
		return 1
	logger.teelog('tsvz: stopped serving {}'.format(args.store))
	# (what it wrote may not outlast a power cut, and a sync said so: a service manager, or a `wait`, is not told that all went well)
	return 1 if handle.store is not None and handle.store.writer.syncError else 0


def _cliStop(args, delimiter, logger, stdin, stdout):
	"""``stop STORE`` (spec §21.13): ask the handler of STORE to stop, and wait until it has."""
	info, problem = _serveLookup(args.store)
	if info is None:
		logger.teelog('tsvz: {}: {}'.format(args.store, problem or 'no handler is running'), 'error')
		return 1
	try:
		# (no limit: the answer waits for the flush, and so for a scrub or clear under way)
		connection = _ServeConnection(info, pointer=_servePointerPath(args.store))
	except _ServeUnreachable as e:
		logger.teelog('tsvz: {}: the handler does not answer ({})'.format(args.store, e), 'error')
		return 1
	try:
		_, diagnostics, status, why = connection.request('stop')
		for text in diagnostics:  # (such as that writes are failing)
			logger.teelog(text, 'warning')
	except _ServeLost as e:
		status, why = 0, str(e)  # (one that was stopping already answers no more)
	finally:
		connection.close()
	if not _serveWaitGone(args.store, info, time.monotonic() + _SERVE_STOP_WAIT):
		logger.teelog('tsvz: {}: the handler (pid {}) has not stopped within {} s{}'.format(
			args.store, info.get('pid'), _SERVE_STOP_WAIT, ' ({})'.format(why) if why else ''), 'error')
		return 1
	if not status and (_serveLookup(args.store)[0] or {}).get('address') == info['address']:  # (one that stops removes it)
		status, why = 1, ('left its pointer file: the folder of the store was renamed while it ran, or it was killed or a Ctrl-C ended its wait, '
						  'and then a scrub or clear under way can be half done')
	if status:
		logger.teelog('tsvz: {}: the handler stopped, but {}'.format(args.store, why), 'error')
	return 1 if status else 0


_CLI_WRITES_HEADER = ('set', 'append', 'setdefault', 'clear', 'delete', 'scrub', 'serve')
_CLI_CREATES = ('set', 'append', 'delete', 'clear', 'setdefault')  # a missing store (spec §20.2.2)
_CLI_READ_ONLY = ('read', 'get', 'has', 'len', 'keys', 'verify', 'parts')


def _cliHandler(args, delimiter, logger):
	"""A connection to STORE's handler when this command line may go through it (spec §20.8), else None.

	TSVZ routes a command line only when its result does not depend on
	options the handler does not share: no --x-direct, --x-header,
	--x-defaults or --x-strict, and for a loose file the handler's own
	delimiter. A setdefault whose arguments hold a byte that is not UTF-8, which a
	request cannot carry, is answered with one forwarded get of KEY (see
	_cliSetdefaultLookup): it never writes. A pointer whose
	handler does not answer is reported and the files are used; another host's
	handler, or one this user may not connect to, is skipped quietly.
	"""
	if args.operation in ('serve', 'stop', 'parts', 'verify') or args.direct or args.header or args.defaults \
			or args.strict:
		return None  # parts and verify read the files themselves, so they gain nothing from a handler
	info, problem = _serveLookup(args.store)
	if problem:
		logger.teelog('TSVZ warning: {}: ignoring the pointer file: {}; using the files directly'.format(
			args.store, problem), 'warning')
	if info is None:
		return None
	if not _isSpecPath(args.store) and info.get('x-delimiter', delimiter) != delimiter:
		return None
	try:
		return _ServeConnection(info, pointer=_servePointerPath(args.store))
	except _ServeUnreachable as e:
		if not e.quiet:
			logger.teelog('TSVZ warning: {}: the handler in {} does not answer ({}); using the files directly'.format(
				args.store, _servePointerPath(args.store), e), 'warning')
		return None


def _cliRepeatable(args, delimiter, bulk):
	"""Whether this command line, made twice, leaves the store as made once, so that it can be made again where its handler
	went away before it answered: ``set``, ``append`` and ``delete``, but for the ``delete`` of a key that ends in whitespace
	in a .tsvz store, which the second time may name the stripped key (spec §20.2.7; as
	TSVZClient.__delitem__), and for records with a marker among them, which binds the rows after it only (spec §12.4.4)."""
	if bulk is not None and any(line.startswith(('#', '<#>' + DEFAULTS_INDICATOR_KEY[1:])) for line in bulk):  # (a loose file's: _cliBulk)
		return False
	if args.operation != 'delete' or not _isSpecPath(args.store):
		return args.operation in ('set', 'append', 'delete')
	keys = args.args if bulk is None else [_serveDecodeLine(line)[0] for line in bulk]
	return not any(_specStrippable(key, delimiter) for key in keys)


def _cliRouted(connection, args, delimiter, logger, stdin, stdout, bulk):
	"""Run a command line through STORE's handler; print the response as the files would give it (§20.8). ``bulk``: _cliBulk's records.

	Where the handler goes away before it answers, a read is done on the files, and so is a command that may be made
	twice (_cliRepeatable), once that handler is gone. Any other may or may not have been applied."""
	def request(line, bulk=None):
		lines, diagnostics, status, message = connection.request(line, bulk)
		return [_serveDecodeLine(line) for line in lines], diagnostics, status, message
	if args.writeArgs is not None:
		try:
			return _cliSetdefaultLookup(args, delimiter, logger, stdout, request)
		except _ServeLost as e:  # a lookup only: the files answer it as well
			logger.teelog('TSVZ warning: {}: lost the handler ({}); using the files directly'.format(args.store, e),
						  'warning')
			return _cliEngineOp(args, delimiter, logger, stdin, stdout, bulk)
	try:
		written = ['--x-written'] if args.operation in ('set', 'append', 'delete') else []
		response = request('\t'.join(written + [_cliRequestLine(args)]), bulk)
	except _ServeLost as e:
		if args.operation not in _CLI_READ_ONLY and not (_cliRepeatable(args, delimiter, bulk) and _serveWaitGone(
				args.store, connection.info, time.monotonic() + _SERVE_STOP_WAIT)):
			logger.teelog('tsvz: {}: lost the handler ({}); the {} may or may not have been applied'.format(
				args.store, e, args.operation), 'error')
			return 1
		logger.teelog('TSVZ warning: {}: lost the handler ({}); using the files directly'.format(args.store, e), 'warning')
		return _cliEngineOp(args, delimiter, logger, stdin, stdout, bulk)
	with _rowFirst(args.operation, logger):
		return _cliEmitTaken(args, delimiter, logger, stdout, response, connection)


@contextlib.contextmanager
def _rowFirst(operation, logger):
	"""What a ``pop`` or a ``popitem`` has to say waits until its row is printed: a standard error that is full and that nobody reads holds the command up, and one that is killed
	there (`timeout`) had taken its job and told nobody. (Who waits long still says so at once: _tellOfWaits.)"""
	if operation not in ('pop', 'popitem'):
		yield
		return
	stream, logger.stream = logger.stream, io.StringIO()
	try:
		with contextlib.redirect_stdout(logger.stream), contextlib.redirect_stderr(sys.stderr and logger.stream):  # (None stays None: _tellOfWaits)
			yield
	finally:
		logger.stream, said = stream, logger.stream.getvalue()
		if said:
			logger.teelog(said[:-1], 'error')


def _cliMain(argv, stdin=None, stdout=None, stderr=None):
	"""Run one ``tsvz`` command line (spec §20) and return its exit status (§20.6).

	The streams default to ``sys.stdin`` / ``sys.stdout`` / ``sys.stderr``.
	Library messages printed to stdout for 3.39 compatibility go to stderr.
	"""
	stdin = sys.stdin if stdin is None else stdin
	stdout = sys.stdout if stdout is None else stdout
	stderr = sys.stderr if stderr is None else stderr
	try:
		args = _cliParseArgs(argv)
	except _CliUsageError as e:
		_cliWrite(stderr, 'tsvz: {}\n{}\n'.format(e, _CLI_USAGE))
		return 2
	# What a write is given must not be changed silently: a byte that is not UTF-8 stays a lone surrogate
	# and the writer says so (a lookup names U+FFFD, as the reader reads the byte).
	# A lone KEY of set or append is a delete, and setdefault looks KEY up first: those name a key as a reader
	# reads it (U+FFFD); the data to be written keeps the byte. A header or defaults is written by every
	# operation that can create or rewrite a store.
	decoding = 'surrogateescape' if args.operation in ('set', 'append') and len(args.args) > 1 else 'replace'
	if args.operation == 'setdefault':
		raw = _cliDecodeArgv(args.args, 'surrogateescape')
		args.args = _cliDecodeArgv(args.args, 'replace')
		args.writeArgs = raw if raw != args.args else None
	else:
		args.args = _cliDecodeArgv(args.args, decoding)
	headerDecoding = 'surrogateescape' if args.operation in _CLI_WRITES_HEADER else 'replace'
	for name in ('header', 'defaults', 'delimiter'):
		if isinstance(getattr(args, name), str):
			setattr(args, name, _cliDecodeArgv([getattr(args, name)], headerDecoding if name != 'delimiter' else 'replace')[0])
	if args.help:
		_cliWrite(stdout, _CLI_HELP.format(version=version))
		return 0
	if args.version:
		prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else 'tsvz'
		_cliWrite(stdout, '{} {} @ {} by {}\n'.format(prog, version, COMMIT_DATE, author))
		return 0
	logger = _CliLogger(stderr, quiet=args.quiet, lasting=args.operation == 'serve')
	_quietWaits[:] = [True] * args.quiet  # (-q prints errors only: no word of a long wait either)
	try:
		with contextlib.redirect_stdout(stderr):
			delimiter = _cliDelimiter(args, logger)
			args.header = _cliDecodeEscapes(args.header, '--x-header', logger) if args.header else ''
			if args.defaults:
				# 3.39's --defaults names the key column first; it is never used.
				values = _cliDecodeEscapes(args.defaults, '--x-defaults', logger).split(delimiter)
				args.defaults = [DEFAULTS_INDICATOR_KEY] + values[1:]
			else:
				args.defaults = []
			if args.operation in ('set', 'append') and len(args.args) > 1:
				# A value that is not UTF-8 is refused, naming the cell, before a store is created or a request
				# (which cannot carry it) is sent.
				_checkRow(_sanitize(args.args, delimiter=delimiter), delimiter, 'utf8', 'strict',
						  _formatHeader(args.header, delimiter=delimiter))
			run = {'serve': _cliServe, 'stop': _cliStop}.get(args.operation)
			if run is not None:
				return run(args, delimiter, logger, stdin, stdout)
			# (all that can take long comes before the handler is asked for: one that stops meanwhile is not then one that may have made a `pop`)
			bulk = _cliBulk(args, delimiter, logger, stdin)
			_awaitBlock(args.store, args.operation, delimiter)
			connection = _cliHandler(args, delimiter, logger)
			if connection is not None:
				with contextlib.closing(connection):
					return _cliRouted(connection, args, delimiter, logger, stdin, stdout, bulk)
			return _cliEngineOp(args, delimiter, logger, stdin, stdout, bulk)
	except _CliUsageError as e:
		_cliWrite(stderr, 'tsvz: {}\n{}\n'.format(e, _CLI_USAGE))
		return 2
	except _CliStoreMissing:
		logger.teelog('tsvz: {}: no such store'.format(args.store), 'error')
	except BrokenPipeError:
		_cliDropOutput(stdout)  # the reader went away (``tsvz read big | head -1``)
	except KeyboardInterrupt:
		return 130
	except Exception as e:
		# A refusal's advice names options of the library (errors=), which this command does not take.
		text = e.reason if isinstance(e, TSVZEncodeError) else str(e)
		logger.teelog('tsvz: {}: {}'.format(args.store, text or type(e).__name__), 'error')
		if args.verbose:
			logger.teelog(_traceText().rstrip(), 'error')
	finally:
		_quietWaits.clear()
	return 1


def _cliComplete():
	"""Shell completion through argcomplete when it is installed and driving this process (as in 3.39)."""
	if '_ARGCOMPLETE' not in os.environ:
		return
	try:
		import argparse
		import argcomplete
	except ImportError:
		return
	parser = argparse.ArgumentParser(prog='tsvz')
	parser.add_argument('operation', choices=_CLI_OPERATIONS)
	parser.add_argument('store')
	parser.add_argument('args', nargs='*')
	parser.add_argument('-V', '--version', action='store_true')
	parser.add_argument('--format', choices=('table', 'records'))
	parser.add_argument('-q', '--quiet', action='store_true')
	parser.add_argument('-v', '--verbose', action='store_true')
	parser.add_argument('-d', '--delimiter')
	parser.add_argument('--x-header')
	parser.add_argument('--x-defaults')
	parser.add_argument('--x-strict', action='store_true')
	parser.add_argument('--x-force', action='store_true')
	argcomplete.autocomplete(parser, always_complete_options='long')


def __main__():
	_cliComplete()
	sys.exit(_cliMain(sys.argv[1:]))
if __name__ == '__main__':
	__main__()

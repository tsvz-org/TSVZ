#! /usr/bin/env python3
"""Tests for TSVZ (TSVZ.py).

Plain ``test_*`` functions (pytest-style, no class boilerplate), matching the
repo convention. Run them with ``python3 -m pytest TSVZ_test.py -q``, or with
``python3 TSVZ_test.py``, which hands its arguments to pytest. The
differential tests compare the legacy dialect against the frozen 3.39
reference ``TSVZ_old.py`` (``-k 339`` selects them).
"""
import os
import sys
import tempfile
import time
from collections import OrderedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import TSVZ


def _tmp(suffix='.tsv'):
	fd, path = tempfile.mkstemp(suffix=suffix)
	os.close(fd)
	os.remove(path)  # we only want a unique name; let TSVZ create it
	return path


# --------------------------------------------------------------------------
# Issue 1 + 3: deletion must survive a reload (tombstone correctness)
# --------------------------------------------------------------------------
def test_tsvzed_delete_persists_after_reload():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False)
		t['a'] = ['a', 'alice', '1']
		t['b'] = ['b', 'bob', '2']
		time.sleep(0.05)
		del t['a']
		t.close()  # flushes the append queue

		t2 = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False)
		assert 'a' not in t2, f"deleted key resurrected as {t2.get('a')!r}"
		assert 'b' in t2
		t2.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 2: `tsv[key] = key` (a lone key with no values) must delete, not re-add
# --------------------------------------------------------------------------
def test_tsvzed_setitem_lone_key_deletes():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False)
		t['a'] = ['a', 'alice', '1']
		time.sleep(0.05)
		t['a'] = 'a'  # lone key -> delete
		assert 'a' not in t, f"expected delete, got {t.get('a')!r}"
		t.close()
	finally:
		os.path.exists(f) and os.remove(f)


def test_tsvzedlite_setitem_lone_key_deletes():
	f = _tmp()
	try:
		with open(f, 'w') as fh:
			fh.write('id\tname\tval\n')
		lite = TSVZ.TSVZedLite(f, header='id\tname\tval', strict=False)
		lite['a'] = ['a', 'alice', '1']
		lite['a'] = 'a'  # lone key -> delete
		assert 'a' not in lite, f"expected delete, got index {lite.indexes.get('a')!r}"
		lite.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 1 (Lite variant): del lite[key] must persist across a reload
# --------------------------------------------------------------------------
def test_tsvzedlite_delete_persists_after_reload():
	f = _tmp()
	try:
		with open(f, 'w') as fh:
			fh.write('id\tname\tval\n')
		lite = TSVZ.TSVZedLite(f, header='id\tname\tval', strict=False)
		lite['a'] = ['a', 'alice', '1']
		lite['b'] = ['b', 'bob', '2']
		del lite['a']
		assert 'a' not in lite
		lite.close()

		lite2 = TSVZ.TSVZedLite(f, header='id\tname\tval', strict=False)
		assert 'a' not in lite2, f"deleted key resurrected as {lite2.get('a')!r}"
		assert 'b' in lite2
		lite2.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 3: deleting must not raise when the column count is unknown
# --------------------------------------------------------------------------
def test_delete_no_keyerror_when_column_count_unknown():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='', rewrite_on_load=False)
		t['a'] = ['a', 'b']
		time.sleep(0.05)
		t.correctColumnNum = 0  # simulate undetermined column count
		del t['a']  # must not raise KeyError
		assert 'a' not in t
		t.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 4: get_delimiter must be pure (no module-global leakage)
# --------------------------------------------------------------------------
def test_get_delimiter_is_pure():
	# Resolving a csv name must not change what a later bare call returns.
	assert TSVZ.get_delimiter(..., 'a.csv') == ','
	assert TSVZ.get_delimiter(...) == '\t', "bare get_delimiter() leaked the csv delimiter"
	assert TSVZ.get_delimiter(..., 'b.psv') == '|'
	assert TSVZ.get_delimiter(...) == '\t'
	assert TSVZ.DEFAULT_DELIMITER == '\t'


def test_get_delimiter_compressed_extension():
	assert TSVZ.get_delimiter(..., 'data.csv.gz') == ','
	assert TSVZ.get_delimiter(..., 'data.psv.zst') == '|'
	assert TSVZ.get_delimiter(..., 'data.tsv.xz') == '\t'
	assert TSVZ.get_delimiter(..., 'DATA.CSV') == ','  # case-insensitive


# --------------------------------------------------------------------------
# Issue 9: backward last-line reader must report the correct byte offset
# --------------------------------------------------------------------------
def test_read_last_valid_line_offset_across_chunks():
	f = _tmp()
	try:
		header = 'id\tname\tval\n'
		dataline = 'k1\talice\t100\n'
		with open(f, 'wb') as fh:
			fh.write(header.encode())
			fh.write(dataline.encode())
			fh.write(b'\n' * 3000)  # force multiple backward chunks
		true_offset = len(header.encode())
		got = TSVZ.read_last_valid_line(f, {}, correctColumnNum=3, delimiter='\t', storeOffset=True)
		assert got == true_offset, f"offset {got} != {true_offset}"
		with open(f, 'rb') as fh:
			fh.seek(got)
			assert fh.readline() == dataline.encode()
		# non-offset path still returns the right line
		line = TSVZ.read_last_valid_line(f, {}, correctColumnNum=3, delimiter='\t')
		assert line == ['k1', 'alice', '100']
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 6: rewrite must not emit '#' comment keys but must keep #_defaults_#
# --------------------------------------------------------------------------
def test_hardmap_skips_comments_keeps_defaults():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False, defaults='#_defaults_#\t\tNA')
		t['a'] = ['a', 'alice', '1']
		t['#note'] = ['#note', 'should', 'stay-in-ram']
		t.hardMapToFile()
		t.close()
		with open(f) as fh:
			raw = fh.read()
		assert '#note' not in raw, "comment key was written to file"
		assert '#_defaults_#' in raw, "defaults line missing after rewrite"
	finally:
		os.path.exists(f) and os.remove(f)


def test_mapto_skips_comments_keeps_defaults():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False, defaults='#_defaults_#\t\tNA')
		t['a'] = ['a', 'alice', '1']
		t['b'] = ['b', 'bob', '2']
		t['#note'] = ['#note', 'x', 'y']
		t.dirty = True
		t.mapToFile()
		t.close()
		with open(f) as fh:
			raw = fh.read()
		assert '#note' not in raw
		assert '#_defaults_#' in raw
		# data still readable + intact after the in-place rewrite
		t2 = TSVZ.TSVZed(f, header='id\tname\tval', rewrite_on_load=False)
		assert t2['a'] == ['a', 'alice', '1']
		assert t2['b'] == ['b', 'bob', '2']
		t2.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 7: appendLinesTabularFile must not mutate the caller's lists
# --------------------------------------------------------------------------
def test_append_does_not_mutate_input():
	f = _tmp()
	try:
		rows = [['a', 1, 2], ['b', 3, 4]]  # non-str values on purpose
		snapshot = [list(r) for r in rows]
		TSVZ.appendLinesTabularFile(f, rows, header='id\tx\ty', createIfNotExist=True)
		assert rows == snapshot, f"caller list mutated: {rows!r}"
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Issue 8 / format spec: sanitize <-> unsanitize round-trips per definition
# --------------------------------------------------------------------------
def test_sanitize_roundtrip():
	d = '\t'
	# tab char and newline survive a round trip
	for value in ['plain', 'has\ttab', 'has\nlf', 'ends with spaces   ',
				  'literal<sep>here', 'literal<LF>here']:
		san = TSVZ._sanitize(value, delimiter=d)
		back = TSVZ._unsanitize(san, delimiter=d)
		# trailing whitespace is intentionally stripped by the format
		assert back == value.rstrip(), f"{value!r} -> {san!r} -> {back!r}"
	# reserved tokens in file map back to the bare token form
	assert TSVZ._unsanitize('</sep/>', delimiter=d) == '<sep>'
	assert TSVZ._unsanitize('</LF/>', delimiter=d) == '<LF>'


# --------------------------------------------------------------------------
# Issue 12: TSVZedLite with external indexes must create a missing file
# --------------------------------------------------------------------------
def test_tsvzedlite_external_indexes_creates_file():
	f = _tmp()
	try:
		# pass an explicit (empty) index dict so load() is skipped
		lite = TSVZ.TSVZedLite(f, header='id\tname\tval', createIfNotExist=True, indexes={})
		assert os.path.isfile(f)
		lite['a'] = ['a', 'alice', '1']
		assert lite['a'] == ['a', 'alice', '1']
		lite.close()
	finally:
		os.path.exists(f) and os.remove(f)


# --------------------------------------------------------------------------
# Sanity: a normal write/read cycle still works (no regressions)
# --------------------------------------------------------------------------
def test_basic_roundtrip():
	f = _tmp()
	try:
		t = TSVZ.TSVZed(f, header='id\tname\tval')
		t['a'] = ['a', 'alice', '1']
		t['b'] = 'b\tbob\t2'
		t.close()
		t2 = TSVZ.TSVZed(f, header='id\tname\tval')
		assert t2['a'] == ['a', 'alice', '1']
		assert t2['b'] == ['b', 'bob', '2']
		t2.close()
	finally:
		os.path.exists(f) and os.remove(f)


def test_version():
	# (the scripts report the full form; pip and PyPI show it as 5.19)
	assert TSVZ.version == '5.19'
	assert TSVZ.__version__ == '5.19'
	assert not hasattr(TSVZ, 'WalStore')


# ==========================================================================
# Shared helpers for the 4.1 tests
# ==========================================================================
import contextlib
import dis
import functools
import gzip
import zlib
import io
import random
import errno
import json
import shutil
import signal
import stat
import subprocess
import threading
from collections import OrderedDict

import pytest

import TSVZ_old

HERE = os.path.dirname(os.path.abspath(__file__))
LEGACY_HEADER = ['id', 'c1', 'c2']
LEGACY_VALUES = ['a', 'b c', 'x<y', '#hash', '<sep>', '</sep/>', '<LF>', 'multi\nline',
				 'trail  ', ' lead', 'é ü 中', 'tab\there', 'comma,here', 'pipe|here', '']


def _touch(path, content=b''):
	with open(path, 'wb') as f:
		f.write(content)


def _pointer_file(path, content):
	"""A handler's pointer file as tsvz serve leaves it, writable by its owner only, whatever the umask: a client does
	not trust one that others can write."""
	_touch(path, content)
	os.chmod(path, 0o644)


def _tsvz_warnings(capsys):
	return [line for line in capsys.readouterr().err.splitlines() if line.startswith('TSVZ warning:')]


def _content(path):
	with open(path, 'rb') as f:
		data = f.read()
	return gzip.decompress(data) if path.endswith('.gz') else data


def _read_with_339(path):
	"""What 3.39's reader finds in the legacy file at ``path`` (the rows, in order)."""
	return list(TSVZ_old.readTabularFile(path, header=LEGACY_HEADER, strict=False).items())


def _twin_paths(base, suffix):
	old_dir, new_dir = base / 'old', base / 'new'
	old_dir.mkdir(parents=True, exist_ok=True)
	new_dir.mkdir(parents=True, exist_ok=True)
	return str(old_dir / ('data' + suffix)), str(new_dir / ('data' + suffix))


def _legacy_ops(seed, count=40, hash_keys=True):
	rng = random.Random(seed)
	keys = ['k%d' % i for i in range(6)] + (['#memo'] if hash_keys else [])
	ops = []
	for _ in range(count):
		roll = rng.random()
		key = rng.choice(keys)
		if roll < 0.55:
			cells = [rng.choice(LEGACY_VALUES) for _ in range(rng.randint(1, 3))]
			cells[0] = cells[0] or 'v'  # never all-empty: that case is fix L2
			ops.append(('set', key, [key] + cells))
		elif roll < 0.75:
			ops.append(('del', key))
		elif roll < 0.85:
			ops.append(('lone', key))
		elif roll < 0.92:
			ops.append(('defaults', ['#_defaults_#', '', rng.choice(['NA', 'x y'])]))
		else:
			ops.append(('reopen',))
	return ops


def _apply_op(store, op):
	if op[0] == 'set':
		store[op[1]] = list(op[2])
	elif op[0] == 'del':
		del store[op[1]]
	elif op[0] == 'lone':
		store[op[1]] = op[1]
	elif op[0] == 'defaults':
		store['#_defaults_#'] = list(op[1])


# ==========================================================================
# Legacy dialect: differential tests against the frozen 3.39 module
# ==========================================================================
LEGACY_SUFFIXES = ['.tsv', '.csv', '.nsv', '.psv', '.tsv.gz']
SUFFIX_DELIMITERS = {'.tsv': '\t', '.csv': ',', '.nsv': '\x00', '.psv': '|'}


# 3.39's background append worker races the test's own writes, so these lines
# appear or vanish with thread timing. They are dropped before comparison; every
# other stdout line is still compared.
_RACY_STDOUT_PREFIXES = ('External changes detected in ', 'Time anomalies detected in ',
						 'Warning: Overwriting external changes in ')


def _observe(fn, twin_dir):
	"""Run fn with stdout captured; return (outcome, stdout) with the twin dir masked."""
	buf = io.StringIO()
	try:
		with contextlib.redirect_stdout(buf):
			outcome = ('ok', fn())
	except Exception as e:
		outcome = ('raise', type(e).__name__)
	text = buf.getvalue().replace(twin_dir, '<dir>')
	return outcome, ''.join(line for line in text.splitlines(True)
							if not line.startswith(_RACY_STDOUT_PREFIXES))


def _tsvzed_snapshot(mod, path):
	t = mod.TSVZed(path, header=LEGACY_HEADER, rewrite_on_load=False)
	snap = dict(t)
	t.close()
	return snap


def _lite_snapshot(mod, path):
	lite = mod.TSVZedLite(path, header=LEGACY_HEADER, strict=False)
	snap = {k: lite[k] for k in list(lite.indexes)}
	lite.close()
	return snap


def _legacy_read_observations(mod, path, delimiter, twin_dir, compressed):
	obs = []
	for header in (LEGACY_HEADER, ''):
		for strict in (True, False):
			for verify in (True, False):
				obs.append(_observe(lambda: mod.readTabularFile(
					path, header=header, strict=strict, verifyHeader=verify), twin_dir))
	if not compressed:
		obs.append(_observe(lambda: mod.readTabularFile(
			path, header=LEGACY_HEADER, storeOffset=True), twin_dir))
	obs.append(_observe(lambda: mod.read_last_valid_line(path, {}, -1, delimiter=delimiter), twin_dir))
	obs.append(_observe(lambda: _tsvzed_snapshot(mod, path), twin_dir))
	if not compressed:
		obs.append(_observe(lambda: _lite_snapshot(mod, path), twin_dir))
	return obs


def _legacy_corpora(d):
	"""Hand-written legacy files (bytes) using delimiter d."""
	def line(*cells):
		return d.join(cells).encode('utf-8')
	main = [
		line('id', 'c1', 'c2'),
		line('a', 'b c', 'x'),
		line('dup', 'one', 'two'),
		line('dup'),                       # lone key: delete
		line('dup', 'three', 'four'),      # re-set after the delete
		line('k2', 'z', 'w'),
		line('k3', '', ''),                # key followed by empty cells
		line('wide', 'a', 'b', 'c', 'd'),  # wider than header
		line('narrow', 'a'),               # narrower than header
		b'',
		b'   ',
		line('crlf', 'x', 'y') + b'\r',
		b'# a comment',
		line('#note', 'q', 'r'),
		line('#_defaults_#', '', 'NA'),
		line('#_defaults_#'),              # empty defaults line
		line('ts', 'trail  ', 'x '),
		line('tok', '</sep/>', '<sep>'),
		line('lf', '<LF>', 'a'),
		line('late', 'v', 'w'),            # last line, no trailing newline
	]
	return {
		'main': b'\n'.join(main),
		'badheader': b'\n'.join([line('ID', 'X', 'Y'), line('a', 'b', 'c'), line('b', 'c', 'd')]) + b'\n',
		'utf8': b'\n'.join([line('id', 'c1', 'c2'), line('u', 'ok', 'fine'),
		                    b'bad' + d.encode('utf-8') + b'\xff' + d.encode('utf-8') + b'z']) + b'\n',
		'nul': b'\n'.join([line('id', 'c1', 'c2'), line('nul', 'v', 'w') + b'\x00', line('n2', 'p', 'q')]) + b'\n',
	}




def _drive_tsvzed(mod, path, ops):
	seen = []
	# monitor_external_changes=False: with it on, the append worker can mistake this
	# instance's own write for an external change and rewrite queued rows that the
	# same tick then appends again -- a timing race 3.39 has too, so the two modules'
	# bytes could differ by luck. Both modules get the same settings.
	kwargs = dict(header=LEGACY_HEADER, append_check_delay=0.001, monitor_external_changes=False)
	t = mod.TSVZed(path, **kwargs)
	for op in ops:
		if op[0] == 'reopen':
			t.close()
			seen.append(dict(t))
			t = mod.TSVZed(path, **kwargs)
			seen.append(dict(t))
		else:
			_apply_op(t, op)
	t.close()
	seen.append(dict(t))
	t = mod.TSVZed(path, **kwargs)
	seen.append(dict(t))
	t.close()
	return seen


def _drive_lite(mod, path, ops):
	seen = []
	kwargs = dict(header=LEGACY_HEADER, strict=False)
	lite = mod.TSVZedLite(path, **kwargs)
	for op in ops:
		if op[0] == 'reopen':
			lite.close()
			lite = mod.TSVZedLite(path, **kwargs)
			seen.append({key: lite[key] for key in list(lite.indexes)})
		else:
			_apply_op(lite, op)
	seen.append({key: lite[key] for key in list(lite.indexes)})
	lite.close()
	return seen


def _drive_stateless(mod, path, seed, ref=None):
	rng = random.Random(seed)
	out = []
	delimiter = mod.get_delimiter(..., path)
	for _ in range(6):
		rows = []
		for _ in range(rng.randint(1, 4)):
			key = 'k%d' % rng.randint(0, 5)
			rows.append([key] + [rng.choice(LEGACY_VALUES) or 'v' for _ in range(rng.randint(0, 3))])
		mod.appendLinesTabularFile(path, rows, header=LEGACY_HEADER, createIfNotExist=True)
		out.append(dict(mod.readTabularFile(path, header=LEGACY_HEADER, strict=False)))
		strict = dict(mod.readTabularFile(path, header=LEGACY_HEADER, strict=True))
		if ref is not None:
			# 5.5's strict read takes a row wider than the header whole (decision A), where 3.39's dropped it: every
			# key whose row differs from 3.39's strict read of the same bytes has such a row in 5.5
			theirs = dict(ref.readTabularFile(path, header=LEGACY_HEADER, strict=True))
			strict = ('strict', set(theirs) <= set(strict) and all(
				len(strict[k]) > len(LEGACY_HEADER) for k in strict if theirs.get(k) != strict[k]))
		out.append(strict)
		out.append(mod.read_last_valid_line(path, {}, -1, delimiter=delimiter))
	if ref is None:
		out.append(dict(mod.scrubTabularFile(path, header=LEGACY_HEADER)))
		out.append(_content(path))
	else:
		# 5.5's scrub keeps the lines a strict reader takes, and a wide row written whole is not one: the bytes are
		# compared before the scrub, and after it what 3.39's readers see (loose, and strict as 5.5's strict read).
		out.append(_content(path))
		out.append(dict(mod.scrubTabularFile(path, header=LEGACY_HEADER)))
		mine = dict(mod.readTabularFile(path, header=LEGACY_HEADER, strict=True))
		theirs = dict(ref.readTabularFile(path, header=LEGACY_HEADER, strict=True))
		out.append(('scrubbed', dict(ref.readTabularFile(path, header=LEGACY_HEADER, strict=False)),
					set(theirs) <= set(mine) and all(len(mine[k]) > len(LEGACY_HEADER) for k in mine
													 if theirs.get(k) != mine[k])))  # (as the strict views above)
	mod.clearTabularFile(path, header=LEGACY_HEADER)
	out.append(_content(path))
	return out


def _as_339(new, old, delimiter='\t', cut=None, allow=()):
	"""``new`` (what 5.5 shows) with each row that 3.39 shows cut put back to 3.39's cells: a row of ``new`` wider than
	the same row of ``old``, whose first cells are ``old``'s. 5.5 reads a row whole (R1) and writes it whole (Q5);
	3.39 cut it to the column count. A row written whole can also be the line a later read takes its column count
	from, so other rows are padded wider (empty cells, or the defaults for them). That is the one difference the 3.39
	comparisons allow; ``cut`` (a list) collects the rows put back, so a test can check what they were. Lines of file
	bytes are compared cell by cell the same way."""
	if isinstance(new, list) and isinstance(old, list):
		if (len(new) > len(old) and all(isinstance(c, str) for c in new) and all(isinstance(c, str) for c in old)
				and new[:len(old)] == old):
			if cut is not None:
				cut.append(list(new))
			return list(old)
		if len(new) == len(old):
			return [_as_339(n, o, delimiter, cut, allow) for n, o in zip(new, old)]
		return new
	if isinstance(new, tuple) and isinstance(old, tuple) and len(new) == len(old):
		return tuple(_as_339(n, o, delimiter, cut, allow) for n, o in zip(new, old))
	if isinstance(new, dict) and isinstance(old, dict) and list(new) != list(old) and set(old) <= set(new):
		# a strict 3.39 read dropped a row wider than the column count; 5.5's strict read takes it whole (decision A)
		width = max([len(v) for v in old.values() if isinstance(v, list)] or [0])
		extra = [k for k in new if k not in old]
		if all((isinstance(new[k], list) and width and len(new[k]) > width) or k in allow for k in extra) and \
				[k for k in new if k in old] == list(old):
			if cut is not None:
				cut.extend(list(new[k]) if isinstance(new[k], list) else k for k in extra)  # (an offset view: the key)
			new = type(new)((k, v) for k, v in new.items() if k in old)
	if isinstance(new, dict) and isinstance(old, dict) and list(new) == list(old):
		return type(new)((k, _as_339(new[k], old[k], delimiter, cut, allow)) for k in new)
	if isinstance(new, bytes) and isinstance(old, bytes):
		d = delimiter.encode('utf-8')
		newLines, oldLines = new.split(b'\n'), old.split(b'\n')
		if len(newLines) != len(oldLines):
			return new
		lines = []
		for n, o in zip(newLines, oldLines):
			nc, oc = n.split(d), o.split(d)
			if len(nc) > len(oc) and nc[:len(oc)] == oc:
				if cut is not None:
					cut.append(nc)
				n = o
			lines.append(n)
		return b'\n'.join(lines)
	return new


def test_legacy_tsvzed_matches_339(tmp_path):
	for suffix in LEGACY_SUFFIXES:
		for seed in range(4):
			old_path, new_path = _twin_paths(tmp_path / ('%s-%d' % (suffix.replace('.', ''), seed)), suffix)
			ops = _legacy_ops(seed)
			d = SUFFIX_DELIMITERS.get(suffix, '\t')
			# 5.5: a row wider than the header is kept whole (R1, Q5); 3.39 cut it. That is the only difference.
			new = _observe(lambda: _drive_tsvzed(TSVZ, new_path, ops), os.path.dirname(new_path))
			old = _observe(lambda: _drive_tsvzed(TSVZ_old, old_path, ops), os.path.dirname(old_path))
			assert _as_339(new, old) == old, (suffix, seed)
			# Not the bytes: since 5.2 a TSVZed that loads a file holding a key's row and its deletion rewrites it, so
			# the file does not grow with every session. 5.5's rewrite keeps the file's lines (every #_defaults_# line
			# included) and appends what memory adds, so it can be larger than 3.39's; another session's rewrite does
			# not make it grow.
			size = len(_content(new_path))
			again = TSVZ.TSVZed(new_path, header=LEGACY_HEADER, append_check_delay=0.001, monitor_external_changes=False)
			again.close()
			assert len(_content(new_path)) <= size, (suffix, seed)
			assert _as_339(_read_with_339(new_path), _read_with_339(old_path)) == _read_with_339(old_path), (suffix, seed)


def test_legacy_tsvzedlite_matches_339(tmp_path):
	for suffix in ['.tsv', '.csv', '.nsv', '.psv']:
		for seed in range(4):
			old_path, new_path = _twin_paths(tmp_path / ('%s-%d' % (suffix.replace('.', ''), seed)), suffix)
			ops = _legacy_ops(seed, hash_keys=False)
			d = SUFFIX_DELIMITERS[suffix]
			new = _observe(lambda: _drive_lite(TSVZ, new_path, ops), os.path.dirname(new_path))
			old = _observe(lambda: _drive_lite(TSVZ_old, old_path, ops), os.path.dirname(old_path))
			assert _as_339(new, old) == old, (suffix, seed)
			assert _as_339(_content(new_path), _content(old_path), d) == _content(old_path), (suffix, seed)


def test_legacy_stateless_helpers_match_339(tmp_path):
	for suffix in LEGACY_SUFFIXES:
		for seed in range(3):
			old_path, new_path = _twin_paths(tmp_path / ('%s-%d' % (suffix.replace('.', ''), seed)), suffix)
			d = SUFFIX_DELIMITERS.get(suffix, '\t')
			# 5.5 appends a row wider than the header whole (Q5), so a strict read drops it where 3.39 took the cut
			# row: each strict view is compared with 3.39's strict read of the same bytes instead (ref).
			new = _observe(lambda: _drive_stateless(TSVZ, new_path, seed, ref=TSVZ_old), os.path.dirname(new_path))
			old = _observe(lambda: _drive_stateless(TSVZ_old, old_path, seed, ref=TSVZ_old), os.path.dirname(old_path))
			assert _as_339(new, old, d) == old, (suffix, seed)

def test_legacy_read_corpus_matches_339(tmp_path):
	for suffix, d in SUFFIX_DELIMITERS.items():
		for name, content in _legacy_corpora(d).items():
			old_path, new_path = _twin_paths(tmp_path / ('%s-%s' % (name, suffix.replace('.', ''))), suffix)
			_touch(old_path, content)
			_touch(new_path, content)
			old_obs = _legacy_read_observations(TSVZ_old, old_path, d, os.path.dirname(old_path), False)
			new_obs = _legacy_read_observations(TSVZ, new_path, d, os.path.dirname(new_path), False)
			cut = []
			# ('nul\0v\0w\0' is four cells, one empty, at three columns: wider, so 5.5's strict read takes it too)
			assert _as_339(new_obs, old_obs, d, cut, allow={'wide', 'nul'}) == old_obs, (name, suffix)
			# the only rows 3.39 cut: the corpus's wide row, which 5.5 reads as the file has it (R1)
			assert all(row in (['wide', 'a', 'b', 'c', 'd'], 'wide', ['nul', 'v', 'w'], 'nul') for row in cut), (name, suffix, cut)
			assert bool(cut) == (name == 'main' or (name == 'nul' and suffix == '.nsv')), (name, suffix)
			assert _content(new_path) == _content(old_path), (name, suffix)
	# gzip-compressed intact copy of the main corpus file (tab-delimited)
	main = _legacy_corpora('\t')['main']
	old_path, new_path = _twin_paths(tmp_path / 'main-gz', '.tsv.gz')
	_touch(old_path, gzip.compress(main))
	_touch(new_path, gzip.compress(main))
	old_obs = _legacy_read_observations(TSVZ_old, old_path, '\t', os.path.dirname(old_path), True)
	new_obs = _legacy_read_observations(TSVZ, new_path, '\t', os.path.dirname(new_path), True)
	cut = []
	assert _as_339(new_obs, old_obs, '\t', cut, allow={'wide'}) == old_obs
	assert cut and all(row in (['wide', 'a', 'b', 'c', 'd'], 'wide') for row in cut)
	assert _content(new_path) == _content(old_path)


# ==========================================================================
# Infrastructure
# ==========================================================================
def test_parse_part_name():
	P = TSVZ._parsePartName
	assert P('/a/b.c/data.tsvz.1a2b.rotated.gz') == ('/a/b.c/data.tsvz', 'tsvz', 0x1a2b, True, 'gz')
	assert P('data.tsvz') == ('data.tsvz', 'tsvz', None, False, '')
	assert P('data.TSVZ.GZ') == ('data.TSVZ', 'tsvz', None, False, 'gz')
	assert P('data.txt.gz') == ('data.txt', '', None, False, 'gz')
	assert P('data.add') == ('data.add', '', None, False, '')
	assert P('/x.tsv/data') == ('/x.tsv/data', '', None, False, '')
	assert P('tsv') == ('tsv', '', None, False, '')
	assert P('data.tsv.1') == ('data.tsv', 'tsv', 1, False, '')
	assert P('data.tsvz.f.xz').ordinal == 15


def test_is_spec_path():
	assert TSVZ._isSpecPath('a.tsvz') and TSVZ._isSpecPath('a.csvz.10.zst') and TSVZ._isSpecPath('A.NSVZ')
	assert not TSVZ._isSpecPath('a.tsv') and not TSVZ._isSpecPath('a.csv.gz') and not TSVZ._isSpecPath('a.txt')


def test_get_delimiter_strict_extensions():
	assert TSVZ.get_delimiter(..., 'a.tsvz') == '\t'
	assert TSVZ.get_delimiter(..., 'a.csvz') == ','
	assert TSVZ.get_delimiter(..., 'a.nsvz.gz') == '\0'
	assert TSVZ.get_delimiter(..., 'a.psvz.1f') == '|'
	assert TSVZ.get_delimiter(..., 'a.csv') == ','


def test_reporter_summarises_once_per_kind(capsys):
	reporter = TSVZ._Reporter('f.tsvz')
	reporter.note('utf8', 'line 3', 'invalid UTF-8 replaced with U+FFFD')
	reporter.note('utf8', 'line 9', 'invalid UTF-8 replaced with U+FFFD')
	reporter.note('tail', None, "ignored uncommitted bytes after the last newline: b'x'")
	reporter.flush()
	reporter.flush()
	assert _tsvz_warnings(capsys) == [
		'TSVZ warning: f.tsvz: invalid UTF-8 replaced with U+FFFD (2 occurrences, first at line 3)',
		"TSVZ warning: f.tsvz: ignored uncommitted bytes after the last newline: b'x'",
	]


def test_reporter_uses_tee_logger(capsys):
	class Logger(object):
		def __init__(self):
			self.calls = []

		def teelog(self, message, level):
			self.calls.append((message, level))
	log = Logger()
	reporter = TSVZ._Reporter('f.tsvz', log)
	reporter.note('x', 'line 1', 'detail')
	reporter.flush()
	assert log.calls == [('TSVZ warning: f.tsvz: detail (line 1)', 'warning')]
	assert capsys.readouterr().err == ''


def test_warn_once_per_owner(capsys):
	class Owner(object):
		pass
	owner = Owner()
	TSVZ._warnOnce(owner, 'k', 'p.tsv', 'said once')
	TSVZ._warnOnce(owner, 'k', 'p.tsv', 'said once')
	assert _tsvz_warnings(capsys) == ['TSVZ warning: p.tsv: said once']


def test_locked_append_newline_policy(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'a\t1')
	reporter = TSVZ._Reporter(p)
	TSVZ._lockedAppend(p, b'b\t2\n', 'newline', reporter)
	reporter.flush()
	assert open(p, 'rb').read() == b'a\t1\nb\t2\n'
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: last line had no trailing newline; added one before appending' % p]


def test_locked_append_truncate_policy(tmp_path, capsys):
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'a\t1\nbo')
	reporter = TSVZ._Reporter(p)
	TSVZ._lockedAppend(p, b'c\t3\n', 'truncate', reporter)
	reporter.flush()
	assert open(p, 'rb').read() == b'a\t1\nc\t3\n'
	assert _tsvz_warnings(capsys) == ["TSVZ warning: %s: removed uncommitted tail b'bo' before appending" % p]


def test_locked_append_whole_file_uncommitted_and_missing_file(tmp_path):
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'no newline at all')
	TSVZ._lockedAppend(p, b'c\t3\n', 'truncate', TSVZ._Reporter(p))
	assert open(p, 'rb').read() == b'c\t3\n'
	q = str(tmp_path / 'new.tsvz')
	TSVZ._lockedAppend(q, b'd\t4\n', 'truncate', TSVZ._Reporter(q))
	assert open(q, 'rb').read() == b'd\t4\n'


def test_last_newline_end_spans_blocks(tmp_path):
	p = str(tmp_path / 'big')
	_touch(p, b'x\n' + b'y' * 200000)
	with open(p, 'rb') as f:
		assert TSVZ._lastNewlineEnd(f, os.path.getsize(p)) == 2
	_touch(p, b'y' * 70000)
	with open(p, 'rb') as f:
		assert TSVZ._lastNewlineEnd(f, os.path.getsize(p)) == 0


def test_compress_bytes_roundtrip():
	import bz2
	import lzma
	assert gzip.decompress(TSVZ._compressBytes('gz', b'abc\n')) == b'abc\n'
	assert bz2.decompress(TSVZ._compressBytes('bz2', b'abc\n')) == b'abc\n'
	assert lzma.decompress(TSVZ._compressBytes('xz', b'abc\n')) == b'abc\n'


def test_path_lock_is_shared_per_real_path(tmp_path):
	p = str(tmp_path / 'a.tsvz')
	assert TSVZ._pathLock(p) is TSVZ._pathLock(os.path.join(str(tmp_path), '.', 'a.tsvz'))


# ==========================================================================
# Legacy fixes L1 and L6
# ==========================================================================
def test_l1_stateless_append_adds_missing_newline(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\nk1\tx')
	TSVZ.appendTabularFile(p, ['k2', 'y'], header='id\tv')
	assert open(p, 'rb').read() == b'id\tv\nk1\tx\nk2\ty\n'
	assert dict(TSVZ.readTabularFile(p, header='id\tv')) == {'k1': ['k1', 'x'], 'k2': ['k2', 'y']}
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: last line had no trailing newline; added one before appending' % p]


def test_l1_tsvzed_append_adds_missing_newline(tmp_path):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\nk1\tx')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False)
	t['k2'] = ['k2', 'y']
	t.close()
	assert open(p, 'rb').read() == b'id\tv\nk1\tx\nk2\ty\n'


def test_l1_tsvzedlite_append_adds_missing_newline(tmp_path):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\nk1\tx')
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	lite['k2'] = ['k2', 'y']
	assert lite['k2'] == ['k2', 'y'] and lite['k1'] == ['k1', 'x']
	lite.close()
	assert open(p, 'rb').read() == b'id\tv\nk1\tx\nk2\ty\n'


def test_l6_map_to_file_keeps_newline_at_end_of_file(tmp_path):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\ta\tb\nk1\txx\tyy\n')
	t = TSVZ.TSVZed(p, header='id\ta\tb', rewrite_on_load=False)
	t.memoryOnly = True  # keep these rows out of the append queue
	t['k1'] = ['k1', 'x2', 'y2']  # same length: rewritten in place
	t['k2'] = ['k2', 'p', 'q']    # beyond the end of the file
	t['k3'] = ['k3', 'r', 's']
	t.memoryOnly = False
	t.mapToFile()
	t.close()
	# (5.5: the file's lines are kept and what memory adds is appended; k1's first line keeps its place)
	assert open(p, 'rb').read() == b'id\ta\tb\nk1\txx\tyy\nk1\tx2\ty2\nk2\tp\tq\nk3\tr\ts\n'
	assert TSVZ.readTabularFile(p, header='id\ta\tb') == {'k1': ['k1', 'x2', 'y2'], 'k2': ['k2', 'p', 'q'], 'k3': ['k3', 'r', 's']}


# ==========================================================================
# Legacy fixes L4 and L5
# ==========================================================================
def test_l4_invalid_utf8_is_reported_once(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\nk1\t\xff\nk2\t\xfe\n')
	data = TSVZ.readTabularFile(p, header='id\tv')
	assert data['k1'] == ['k1', '�']
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: invalid utf8 replaced with U+FFFD (2 occurrences, first at line 2)' % p]


def test_l4_strict_drops_are_reported(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\tw\nk1\tx\ty\nk2\ty\n')  # (5.5: strict drops a narrower line; a wider one it takes)
	data = TSVZ.readTabularFile(p, header='id\tv\tw', strict=True)
	assert list(data) == ['k1']
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: dropped a line whose column count is not 3 (strict mode)' % p]


def test_l5_damaged_gzip_reads_up_to_the_damage(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv.gz')
	_touch(p, gzip.compress(b'id\tv\nk1\tx\n') + gzip.compress(b'k2\ty\n')[:-6])
	data = TSVZ.readTabularFile(p, header='id\tv')
	assert data['k1'] == ['k1', 'x']
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'compressed stream is damaged' in warnings[0]


def test_l5_corrupt_uncompressed_errors_still_raise(tmp_path):
	with pytest.raises(FileNotFoundError):
		TSVZ.readTabularFile(str(tmp_path / 'missing.tsv'))


def test_l5_damaged_header_line_reads_up_to_the_damage(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv.gz')
	_touch(p, gzip.compress(b'id\tv\nk1\tx\n')[:12])
	data = TSVZ.readTabularFile(p, header='id\tv')
	assert data == {}
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'compressed stream is damaged' in warnings[0]


def test_l4_invalid_utf8_in_header_is_reported_and_matches_339(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\xff\nk1\tx\n')
	data = TSVZ.readTabularFile(p, header='id\tv')
	assert data == TSVZ_old.readTabularFile(p, header='id\tv')
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: invalid utf8 replaced with U+FFFD (line 1)' % p]


# ==========================================================================
# Legacy fixes L2 and L3
# ==========================================================================
def test_l2_tsvzed_all_empty_row_is_a_delete(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	t = TSVZ.TSVZed(p, header='id\ta\tb', rewrite_on_load=False)
	t['k'] = ['k', 'x', 'y']
	t['k'] = ['k', '', '']
	assert 'k' not in t
	t['j'] = ['j', '', '']
	assert 'j' not in t
	t['#scratch'] = ['#scratch', '', '']  # '#' keys stay memory-only, untouched by L2
	assert '#scratch' in t
	t.close()
	assert 'k' not in TSVZ.readTabularFile(p, header='id\ta\tb')
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'values are all empty is a delete' in warnings[0]


def test_l2_tsvzedlite_all_empty_row_is_a_delete(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv')
	lite = TSVZ.TSVZedLite(p, header='id\ta\tb', strict=False)
	lite['k'] = ['k', 'x', 'y']
	lite['k'] = ['k', '', '']
	assert 'k' not in lite.indexes
	lite.close()
	assert 'k' not in TSVZ.readTabularFile(p, header='id\ta\tb')
	assert len(_tsvz_warnings(capsys)) == 1


def test_l3_tsvzedlite_on_gzip_keeps_rows_in_memory(tmp_path, capsys):
	p = str(tmp_path / 'a.tsv.gz')
	TSVZ.appendLinesTabularFile(p, [['k1', 'x']], header='id\tv', createIfNotExist=True)
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	assert lite['k1'] == ['k1', 'x']
	lite['k2'] = ['k2', 'y']
	assert lite['k2'] == ['k2', 'y']
	del lite['k1']
	repr(lite)
	lite.close()
	assert dict(TSVZ.readTabularFile(p, header='id\tv')) == {'k2': ['k2', 'y']}
	assert any('keeps rows in memory' in w for w in _tsvz_warnings(capsys))


def test_l3_tsvzedlite_gzip_clear(tmp_path):
	p = str(tmp_path / 'a.tsv.gz')
	TSVZ.appendLinesTabularFile(p, [['k1', 'x']], header='id\tv', createIfNotExist=True)
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	lite.clear()
	lite.close()
	assert gzip.decompress(open(p, 'rb').read()) == b'id\tv\n'


def test_l3_tsvzedlite_hash_keys_are_readable(tmp_path):
	p = str(tmp_path / 'a.tsv')
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	lite['#memo'] = ['#memo', 'ram only']
	assert lite['#memo'] == ['#memo', 'ram only']
	assert lite.pop('#memo') == ['#memo', 'ram only']
	lite['#memo'] = ['#memo', 'again']
	assert lite.popitem() == ('#memo', ['#memo', 'again'])
	lite.close()


# ==========================================================================
# Spec dialect: codec, reader state, record pipeline (spec §7–§14)
# ==========================================================================
def test_spec_field_codec_roundtrip_every_variant():
	for d in ('\t', ',', '\0', '|'):
		for value in ['a' + d + 'b', '<sep>', '<LF>', 'a<b', '#x', 'x\ny', '<lt>', '<#>', '', 'é<中>', 'c\rr', 'x\r', '<CR>']:
			assert TSVZ._specDecodeField(TSVZ._specEncodeField(value, d), d) == value, (d, value)
			assert TSVZ._specDecodeField(TSVZ._specEncodeField(value, d, isKey=True), d) == value, (d, value)


def test_spec_13_5_examples():
	E, D = TSVZ._specEncodeField, TSVZ._specDecodeField
	assert E('a\tb', '\t') == 'a<sep>b'
	assert E('<sep>', '\t') == '<lt>sep>'
	assert E('<LF>', '\t') == '<lt>LF>'
	assert E('#foo', '\t', isKey=True) == '<#>foo'
	assert E('#foo', '\t') == '#foo'
	assert E('a<b', '\t') == 'a<lt>b'
	assert D('<future>', '\t') == '<future>'
	assert D('</sep/>', '\t') == '</sep/>'
	assert E('a\rb', '\t') == 'a<CR>b' and E('x\r', '\t') == 'x<CR>' and E('<CR>', '\t') == '<lt>CR>'
	assert D('a<CR>b', '\t') == 'a\rb' and D('<cr>', '\t') == '<cr>'


def test_spec_format_record():
	F = TSVZ._specFormatRecord
	assert F(['#k', 'v'], '\t') == '<#>k\tv'
	assert F(['k'], '\t') == 'k'
	assert F(['#_defaults_#', 'a<b', ''], '\t', marker=True) == '#_defaults_#\ta<lt>b\t'
	assert F(['#_defaults_#', 'v'], '\t') == '<#>_defaults_#\tv'


def _process(lines, d='\t', state=None):
	state = state or TSVZ._SpecState()
	reporter = TSVZ._Reporter('t')
	return [TSVZ._specProcessRecord(text, state, d, reporter, None) for text in lines], state, reporter


def test_spec_tombstone_only_without_delimiter():
	out, _, _ = _process(['k', 'k\t', 'k\t\t', '\tv', '', '#c', ' #notcomment\tv', '<#>h\tv'])
	assert out == [('k', None), ('k', ['k', '']), ('k', ['k', '', '']), None, None, None,
				   (' #notcomment', [' #notcomment', 'v']), ('#h', ['#h', 'v'])]


def test_spec_strip_trailing_whites_marker():
	out, _, _ = _process(['k \tv \t', '#_strip_trailing_whites_#\tFALSE', 'k \tv ', '#_STRIP_TRAILING_WHITES_#', 'j\tv '])
	assert out[0] == ('k', ['k', 'v', ''])
	assert out[2] == ('k ', ['k ', 'v '])
	assert out[4] == ('j', ['j', 'v'])


def test_spec_fill_empty_and_defaults_binding():
	out, state, _ = _process(['#_defaults_#\tg\t0', 'a\t\t5', '#_fill_empty_with_default_#\ttrue', 'b\t\t5', '#_defaults_#', 'c\t\t5'])
	assert out[1] == ('a', ['a', '', '5'])
	assert out[3] == ('b', ['b', 'g', '5'])
	assert out[5] == ('c', ['c', '', '5'])
	assert state.defaults == ['#_defaults_#']


def test_spec_bad_marker_values_keep_state(capsys):
	_, state, reporter = _process(['#_fill_empty_with_default_#\tmaybe', '#_version_#\tx',
								   '#_return_defaults_when_missing_#\tno', '#_version_#\t3',
								   '#__custom__#\tanything', '#_unknown_#\t1', '#_rotate_#\tRENAME'])
	reporter.flush()
	assert state.fillEmpty is False and state.returnDefaults is False and state.newestVersion == 3
	assert state.rotate == 'rename'
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 2
	assert 'invalid value' in warnings[0] and '2 occurrences' in warnings[0]
	assert 'declares spec version 3' in warnings[1]


def test_spec_marker_keys_are_case_insensitive_and_values_decoded():
	_, state, _ = _process(['#_DEFAULTS_#\ta<sep>b\t<lt>'])
	assert state.defaults == ['#_defaults_#', 'a\tb', '<']
	assert state.sawDefaults and state.rowState.defaults == ('#_defaults_#', 'a\tb', '<')


def test_spec_state_from_row_state():
	state = TSVZ._SpecState(['#_defaults_#', 'x'])
	state.strip = False
	state.refresh()
	copy = TSVZ._SpecState.fromRowState(state.rowState)
	assert copy.defaults == ['#_defaults_#', 'x'] and copy.strip is False and copy.fillEmpty is False


def test_spec_digests():
	crc = TSVZ._newDigest('crc32')
	crc.update(b'abc')
	assert crc.hexdigest() == '352441c2'
	assert TSVZ._newDigest('sha256') is not None
	assert TSVZ._newDigest('shake_128') is None and TSVZ._newDigest('crc32c') is None and TSVZ._newDigest('blake3') is None
	assert TSVZ._digestSupported('md5') and not TSVZ._digestSupported('nope')


def test_normalize_defaults():
	N = TSVZ._normalizeDefaults
	assert N(None, '\t') == ['#_defaults_#']
	assert N(..., '\t') == ['#_defaults_#']
	assert N('#_defaults_#\tNA\t0', '\t') == ['#_defaults_#', 'NA', '0']
	assert N(['NA', ' 0 '], '\t') == ['#_defaults_#', 'NA', ' 0']
	assert N(['', ''], '\t') == ['#_defaults_#']
	assert N('NA,0', ',') == ['#_defaults_#', 'NA', '0']


def test_spec_version_marker_with_unicode_digits_is_rejected(capsys):
	_, state, reporter = _process(['#_version_#\t²', '#_version_#\t٣'])
	assert state.newestVersion == 1
	reporter.flush()
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1
	assert 'invalid value' in warnings[0] and '2 occurrences' in warnings[0]


# ==========================================================================
# Spec dialect: part reader, checksums, multi-part assembly (§4, §15–§17)
# ==========================================================================
def _replay(paths, d='\t'):
	state = TSVZ._SpecState()
	reporter = TSVZ._Reporter('t')
	infos = []
	data = OrderedDict()
	for _, _, _, record in TSVZ._specReplay(paths, d, state, reporter, infos):
		if record is None:
			continue
		key, row = record
		if row is None:
			data.pop(key, None)
		else:
			data[key] = row
	reporter.flush()
	return data, state, infos


def test_spec_commit_rule_crlf_and_bom(tmp_path, capsys):
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'\xef\xbb\xbfa\t1\r\nb\t2\r\nc\t3')
	data, _, infos = _replay([p])
	assert dict(data) == {'a': ['a', '1'], 'b': ['b', '2']}
	assert infos[0].tail == b'c\t3'
	assert sorted(_tsvz_warnings(capsys)) == sorted([
		'TSVZ warning: t: stripped a UTF-8 byte order mark (line 1)',
		"TSVZ warning: t: ignored uncommitted bytes after the last newline: b'c\\t3'",
	])


def test_spec_invalid_utf8_is_replaced_and_reported(tmp_path, capsys):
	p = str(tmp_path / 'u.tsvz')
	_touch(p, b'a\t\xff\nb\t\xfe\n')
	data, _, _ = _replay([p])
	assert dict(data) == {'a': ['a', '�'], 'b': ['b', '�']}
	assert _tsvz_warnings(capsys) == ['TSVZ warning: t: invalid UTF-8 replaced with U+FFFD (2 occurrences, first at line 1)']


def test_spec_lines_split_across_chunks(tmp_path, monkeypatch):
	monkeypatch.setattr(TSVZ, '_CHUNK', 3)
	p = str(tmp_path / 'a.tsvz')
	_touch(p, 'ключ\tзначение\r\nk2\t中文\n'.encode('utf-8'))
	data, _, _ = _replay([p])
	assert dict(data) == {'ключ': ['ключ', 'значение'], 'k2': ['k2', '中文']}
	g = str(tmp_path / 'b.tsvz.gz')
	_touch(g, gzip.compress('ключ\tзначение\r\n'.encode('utf-8')) + gzip.compress(b'k2\tv\n'))
	data, _, infos = _replay([g])
	assert dict(data) == {'ключ': ['ключ', 'значение'], 'k2': ['k2', 'v']}
	assert not infos[0].damaged


def test_spec_gzip_damage(tmp_path, capsys):
	g = str(tmp_path / 'g.tsvz.gz')
	_touch(g, gzip.compress(b'a\t1\n') + b'\0\0\0' + gzip.compress(b'b\t2\n') + gzip.compress(b'c\t3\n')[:-6])
	data, _, infos = _replay([g])
	assert dict(data) == {'a': ['a', '1'], 'b': ['b', '2'], 'c': ['c', '3']}  # a member cut short keeps its lines
	assert not infos[0].lost and 'cut short' in infos[0].damaged[0]
	_touch(g, gzip.compress(b'a\t1\n') + b'garbage!')
	data, _, infos = _replay([g])
	assert dict(data) == {'a': ['a', '1']} and infos[0].lost  # nothing decodes from the garbage to recover
	assert len(_tsvz_warnings(capsys)) == 2


def test_spec_bz2_and_xz_parts(tmp_path):
	import bz2
	import lzma
	b = str(tmp_path / 'a.tsvz.bz2')
	x = str(tmp_path / 'b.tsvz.xz')
	_touch(b, bz2.compress(b'a\t1\n') + bz2.compress(b'b\t2\n'))
	_touch(x, lzma.compress(b'a\t1\n') + lzma.compress(b'b\t2\n'))
	assert dict(_replay([b])[0]) == dict(_replay([x])[0]) == {'a': ['a', '1'], 'b': ['b', '2']}


@pytest.mark.parametrize('suffix', TSVZ.COMPRESSED_FILE_EXTENSIONS)
def test_every_codec_suffix_writes_its_own_codec(tmp_path, suffix):
	# Each spelling of a codec (.xz and .lzma, .gz and .gzip, ...) compresses with it, through every writer.
	if not TSVZ._codecSupported(suffix):
		pytest.skip('no {} support in this Python'.format(suffix))
	p = str(tmp_path / ('a.tsv.' + suffix))
	with TSVZ.openFileAsCompressed(p, 'wb') as f:
		f.write(b'k\tv\n')
	with open(p, 'rb') as f:
		assert TSVZ._newDecompressor(suffix).decompress(f.read()) == b'k\tv\n'
	assert TSVZ._newDecompressor(suffix).decompress(TSVZ._compressBytes(suffix, b'x\n')) == b'x\n'


def _block_zstd(monkeypatch):
	"""Make this Python look like one without compression.zstd (before 3.14)."""
	monkeypatch.setitem(sys.modules, 'compression.zstd', None)
	if 'compression' in sys.modules:  # Python 3.14+: an earlier import left zstd as an attribute of the package
		monkeypatch.delattr(sys.modules['compression'], 'zstd', raising=False)
	monkeypatch.setattr(TSVZ, '_CODEC_SUPPORT', {}, raising=False)


ZST_JUNK = b'\x28\xb5\x2f\xfdjunk'


def test_spec_part_in_an_unsupported_codec_is_unreadable_and_never_repaired(tmp_path, monkeypatch):
	# Spec §16.5: a reader without a part's codec fails; it neither skips the part nor reads or repairs its bytes.
	_block_zstd(monkeypatch)
	z = str(tmp_path / 'a.tsvz.zst')
	raw = b'\x28\xb5\x2f\xfdjunk'
	_touch(z, raw)
	status, out, err = _run('read', z)
	assert status == 1 and out == '' and 'no zstd support' in err
	status, _, err = _run('set', z, 'k', 'v')
	assert status == 1 and 'no zstd support' in err
	for operation in ('clear', 'scrub'):
		assert _run(operation, z)[0] == 1, operation
	with open(z, 'rb') as f:
		assert f.read() == raw
	assert os.listdir(str(tmp_path)) == ['a.tsvz.zst']


def test_spec_a_store_is_not_created_in_an_unsupported_codec(tmp_path, monkeypatch):
	_block_zstd(monkeypatch)
	new = str(tmp_path / 'new.tsvz.zst')
	status, _, err = _run('set', new, 'k', 'v')
	assert status == 1 and 'no zstd support' in err and not os.path.exists(new)


def test_spec_clear_writes_nothing_when_a_part_cannot_be_read(tmp_path, monkeypatch):
	# Tombstones for the readable parts alone would leave the unreadable part's keys alive.
	_block_zstd(monkeypatch)
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1.zst', ZST_JUNK)
	_touch(base + '.2', b'b\t2\n')
	assert _run('clear', base)[0] == 1
	with open(base + '.1.zst', 'rb') as f:
		assert f.read() == ZST_JUNK
	with open(base + '.2', 'rb') as f:
		assert f.read() == b'b\t2\n'


def _try(call):
	try:
		call()
	except Exception:
		pass


def test_legacy_writes_refuse_a_codec_this_python_lacks(tmp_path, monkeypatch):
	# The older .tsv-family writers used to fall back to plain file I/O over a .zst file and destroy it.
	_block_zstd(monkeypatch)
	p = str(tmp_path / 'a.tsv.zst')
	_touch(p, ZST_JUNK)
	_try(lambda: TSVZ.appendLinesTabularFile(p, [['k', 'v']]))
	_try(lambda: TSVZ.scrubTabularFile(p))
	_try(lambda: TSVZ.TSVZed(p).close())
	with open(p, 'rb') as f:
		assert f.read() == ZST_JUNK
	new = str(tmp_path / 'new.tsv.zst')
	_try(lambda: TSVZ.appendLinesTabularFile(new, [['k', 'v']], createIfNotExist=True))
	assert not os.path.exists(new)


def test_spec_constructor_defaults_are_not_written_when_a_part_cannot_be_read(tmp_path, monkeypatch):
	# The store's own #_defaults_# may be in the part that could not be read.
	_block_zstd(monkeypatch)
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1.zst', ZST_JUNK)
	_touch(base + '.2', b'b\t2\n')
	TSVZ.TSVZed(base, defaults=['k', 'dflt']).close()
	lite = TSVZ.TSVZedLite(base, defaults=['k', 'dflt'])
	assert not lite._pendingDefaults
	lite.close()
	with open(base + '.2', 'rb') as f:
		assert f.read() == b'b\t2\n'


def test_spec_read_then_write_operations_refuse_an_unreadable_store(tmp_path, monkeypatch):
	# setdefault on a key only the unreadable part holds would hide its value; pop and popitem would act on a partial view.
	_block_zstd(monkeypatch)
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1.zst', ZST_JUNK)
	_touch(base + '.2', b'b\t2\n')
	assert _run('setdefault', base, 'k', 'new')[0] == 1
	assert _run('pop', base, 'b')[0] == 1
	assert _run('popitem', base)[0] == 1
	with open(base + '.2', 'rb') as f:
		assert f.read() == b'b\t2\n'


def test_spec_strict_scrub_reports_an_unreadable_first_part_not_a_header_mismatch(tmp_path, monkeypatch, capsys):
	# The header lives in part 0: when part 0 cannot be read, there is no header to compare.
	_block_zstd(monkeypatch)
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1.zst', ZST_JUNK)
	_touch(base + '.2', b'b\t2\n')
	TSVZ.scrubTabularFile(base, header='key\tvalue', strict=True)
	assert 'could not be read' in capsys.readouterr().err
	with open(base + '.1.zst', 'rb') as f:
		assert f.read() == ZST_JUNK
	with open(base + '.2', 'rb') as f:
		assert f.read() == b'b\t2\n'


GZ_CORRUPT = b'\x1f\x8b\x08\x00' + b'\xff' * 40  # a gzip header, then nothing that decodes


def test_spec_scrub_keeps_the_bytes_of_a_damaged_compressed_part(tmp_path, capsys):
	# A scrub compacts what can be read; the damaged original is kept as <part>.damaged-<time>, as an append does.
	p = str(tmp_path / 'm.tsvz.gz')
	original = gzip.compress(b'a\t1\n') + GZ_CORRUPT  # made once: a member's header holds the second it was made in
	_touch(p, original)
	TSVZ.scrubTabularFile(p)
	backups = [name for name in os.listdir(str(tmp_path)) if name.startswith('m.tsvz.gz.damaged-')]
	assert len(backups) == 1 and 'damaged' in capsys.readouterr().err
	with open(str(tmp_path / backups[0]), 'rb') as f:
		assert f.read() == original
	with open(p, 'rb') as f:
		assert gzip.decompress(f.read()).splitlines()[-1] == b'a\t1'


def test_spec_strict_read_reports_a_damaged_first_part_not_a_header_mismatch(tmp_path, capsys):
	# Nothing of part 0 could be decoded, so there is no header to compare.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, GZ_CORRUPT)
	assert TSVZ.readTabularFile(p, header='key\tvalue', strict=True) == {}
	assert 'corrupt' in capsys.readouterr().err


GZ_TRUNCATED_B = gzip.compress(b'b\t2\n')[:-6]  # a member cut short in its trailer, as a crash leaves it


def test_spec_one_shot_append_after_a_cut_member_keeps_its_lines(tmp_path):
	# Spec §16.6: a member cut short keeps its whole lines, also once something is appended after it.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	TSVZ.appendLinesTabularFile(p, [['c', '3']])
	assert set(TSVZ.readTabularFile(p)) == {'a', 'b', 'c'}


def test_spec_append_to_a_compressed_part_reads_none_of_it(tmp_path, monkeypatch):
	# An append costs the same whatever the part's size: it does not read the part (spec §16.4).
	p = str(tmp_path / 'big.tsvz.gz')
	_touch(p, gzip.compress(b''.join(b'k%d\t%s\n' % (i, os.urandom(16).hex().encode()) for i in range(40000))))
	read = []
	real_open = open

	class Counting(object):
		def __init__(self, f):
			self._f = f
		def read(self, *args):
			data = self._f.read(*args)
			read.append(len(data))
			return data
		def __getattr__(self, name):
			return getattr(self._f, name)
		def __enter__(self):
			return self
		def __exit__(self, *exc):
			self._f.close()

	monkeypatch.setattr(TSVZ, 'open', lambda *args, **kwargs: Counting(real_open(*args, **kwargs)), raising=False)
	TSVZ.appendLinesTabularFile(p, [['new', 'v']])
	monkeypatch.undo()
	assert sum(read) == 0
	assert TSVZ.readTabularFile(p)['new'] == ['new', 'v']

def test_engine_writes_a_cut_members_lines_again(tmp_path):
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	store = TSVZ._ServeStore(p, create=True)
	store.write([(['c', '3'], False)], False, None)
	store.close()
	assert set(TSVZ.readTabularFile(p)) == {'a', 'b', 'c'}

def _crc_only_flip(member):
	"""A copy of gzip ``member`` with one bit flipped that only its checksum catches."""
	for pos in range(10, len(member) - 8):
		for bit in range(8):
			bad = bytearray(member)
			bad[pos] ^= 1 << bit
			try:
				zlib.decompressobj(wbits=47).decompress(bytes(bad))
			except zlib.error as e:
				if 'incorrect data check' in str(e):
					return bytes(bad)
	raise AssertionError('no bit flip that only the checksum catches')


def test_spec_a_corrupt_member_is_recovered_by_default_and_scrub_keeps_a_copy(tmp_path, monkeypatch):
	# Spec §4.10 recover: what the member decoded before it failed is used, a byte at a time, so even the
	# piece that failed gives up its output; a scrub, which re-checksums it, keeps the original bytes.
	records = b''.join(b'key%05d\tv\n' % i for i in range(2000))
	bad = _crc_only_flip(gzip.compress(records))
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + bad)
	monkeypatch.setattr(TSVZ, '_CHUNK', 64)  # many small reads: the recovery must not depend on them
	assert len(TSVZ.readTabularFile(p)) == 2001
	monkeypatch.undo()
	TSVZ.scrubTabularFile(p)
	assert any(n.startswith('m.tsvz.gz.damaged-') for n in os.listdir(str(tmp_path)))


def test_spec_a_corrupt_member_is_neither_read_nor_scrubbed_under_skip(tmp_path):
	bad = _crc_only_flip(gzip.compress(b''.join(b'key%05d\tv\n' % i for i in range(2000))))
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'#_on_corruption_#\tskip\na\t1\n') + bad)
	assert set(TSVZ.readTabularFile(p)) == {'a'}
	TSVZ.scrubTabularFile(p)
	with open(p, 'rb') as f:
		assert b'key' not in gzip.decompress(f.read())


def test_spec_records_appended_after_damage_are_read(tmp_path):
	# Spec §16.6: reading goes on after a damaged member, so what was appended after it reads at once.
	p = str(tmp_path / 'm.tsvz.gz')
	big = gzip.compress(b''.join(b'k%05d\t%s\n' % (i, os.urandom(8).hex().encode()) for i in range(8000)))
	_touch(p, gzip.compress(b'a\t1\n') + big[:-1000] + GZ_CORRUPT)
	TSVZ.appendLinesTabularFile(p, [['new', 'row']])
	before = TSVZ.readTabularFile(p)
	assert before['new'] == ['new', 'row'] and 'a' in before and 'k00000' in before  # the cut member keeps its lines
	TSVZ.scrubTabularFile(p)
	assert TSVZ.readTabularFile(p) == before
	assert any(name.startswith('m.tsvz.gz.damaged-') for name in os.listdir(str(tmp_path)))


def test_spec_strict_scrub_of_a_part_damaged_before_any_line(tmp_path, capsys):
	# The repair leaves the part empty; the scrub does not then call that a header mismatch.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, GZ_CORRUPT)
	TSVZ.scrubTabularFile(p, header='key\tvalue', strict=True)
	assert any(name.startswith('m.tsvz.gz.damaged-') for name in os.listdir(str(tmp_path)))


def test_spec_scrub_of_a_part_ending_in_a_cut_member_keeps_its_lines(tmp_path, monkeypatch):
	monkeypatch.setattr(TSVZ, '_SPEC_REWRITE_ATTEMPTS', 1)
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	assert TSVZ._specScrub(p, delimiter='\t')[1] is True
	assert set(TSVZ.readTabularFile(p)) == {'a', 'b'}


def test_spec_scrub_refuses_when_the_damaged_part_cannot_be_backed_up(tmp_path, monkeypatch, capsys):
	# No room for <part>.damaged-<time> (a full disk, a read-only directory): nothing is written.
	def no_room(path, reporter):
		raise OSError(28, 'No space left on device')
	monkeypatch.setattr(TSVZ, '_specBackupPart', no_room)
	p = str(tmp_path / 'm.tsvz.gz')
	raw = gzip.compress(b'a\t1\n') + GZ_CORRUPT
	_touch(p, raw)
	assert TSVZ._specScrub(p, delimiter='\t')[1] is False
	assert 'could not keep a copy' in capsys.readouterr().err
	with open(p, 'rb') as f:
		assert f.read() == raw

def test_spec_backup_leaves_no_partial_copy_when_the_copy_fails(tmp_path, monkeypatch):
	def full(source, target, *args):
		target.write(b'partial')
		raise OSError(28, 'No space left on device')
	monkeypatch.setattr(TSVZ.shutil, 'copyfileobj', full)
	p = str(tmp_path / 'm.tsvz.gz')
	raw = gzip.compress(b'a\t1\n') + GZ_CORRUPT
	_touch(p, raw)
	with pytest.raises(OSError):
		TSVZ._specBackupPart(p, TSVZ._Reporter(p))
	assert os.listdir(str(tmp_path)) == ['m.tsvz.gz']
	with open(p, 'rb') as f:
		assert f.read() == raw

def test_spec_read_stopped_by_an_io_error_counts_as_unreadable(tmp_path, monkeypatch, capsys):
	# A part that opens but cannot be read (EIO) hides its header too: report it, not a header mismatch.
	p = str(tmp_path / 'm.tsvz')
	_touch(p, b'a\t1\n')

	class Failing(object):
		def __init__(self, path, mode):
			pass
		def read(self, size=-1):
			raise OSError(5, 'Input/output error')
		def close(self):
			pass
		def __enter__(self):
			return self
		def __exit__(self, *exc):
			self.close()

	monkeypatch.setattr(TSVZ, 'open', Failing, raising=False)
	assert TSVZ.readTabularFile(p, header='key\tvalue', strict=True) == {}
	assert 'stopped reading' in capsys.readouterr().err


def test_spec_lite_refused_clear_still_writes_pending_defaults(tmp_path, monkeypatch):
	p = str(tmp_path / 'd.tsvz')
	lite = TSVZ.TSVZedLite(p, defaults=['key', 'dflt'])
	lite.close()
	_touch(p, b'a\t1\n')  # the store lost its #_defaults_# marker
	lite = TSVZ.TSVZedLite(p, defaults=['key', 'dflt'])
	_touch(p, b'a\t1\n')
	monkeypatch.setattr(TSVZ, '_specClearTabularFile', lambda *args, **kwargs: False)
	try:
		with pytest.raises(OSError):
			lite.clear()
	finally:
		lite.close()
	with open(p, 'rb') as f:
		assert b'#_defaults_#' in f.read()


def _gzip_members(raw):
	members = []
	while raw:
		d = zlib.decompressobj(31)
		members.append(d.decompress(raw))
		assert d.eof
		raw = d.unused_data
	return members


def test_compressed_writes_are_split_into_members_at_record_boundaries():
	# Spec §16.7: at most memberSize bytes of records in a member; a longer record is a member of its own.
	data = b''.join(b'k%05d\t%s\n' % (i, b'v' * 30) for i in range(3000))
	members = _gzip_members(TSVZ._compressBytes('gz', data, memberSize=10000))
	assert len(members) > 1 and b''.join(members) == data
	assert all(len(m) <= 10000 and m.endswith(b'\n') for m in members)
	long = b'x' * 25000 + b'\n'
	assert _gzip_members(TSVZ._compressBytes('gz', long + b'a\tb\n', memberSize=10000)) == [long, b'a\tb\n']
	assert len(_gzip_members(TSVZ._compressBytes('gz', data))) == 1  # 1 MiB by default


def test_member_size_marker_sets_the_member_size_of_writes_and_scrubs(tmp_path):
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'#_member_size_#\t8192\n#_member_size_#\tbig\na\t1\n'))  # an invalid value is ignored
	t = TSVZ.TSVZed(p)
	for i in range(2000):
		t['k%04d' % i] = ['k%04d' % i, 'v' * 20]
	t.close()
	with open(p, 'rb') as f:
		members = _gzip_members(f.read())
	assert len(members) > 3 and all(len(m) <= 8192 for m in members[1:])
	TSVZ.scrubTabularFile(p)
	with open(p, 'rb') as f:
		members = _gzip_members(f.read())
	assert len(members) > 3 and all(len(m) <= 8192 for m in members)
	assert b'#_member_size_#\t8192\n' in members[0] and len(TSVZ.readTabularFile(p)) == 2001


@pytest.mark.skipif(sys.version_info < (3, 14), reason='zstd needs Python 3.14')
def test_zstd_frames_carry_a_content_checksum(tmp_path):
	# Spec §16.8: the frame header descriptor's content checksum flag (0x04).
	raw = TSVZ._compressBytes('zst', b''.join(b'k%05d\tv\n' % i for i in range(300000)))
	assert raw[4] & 0x04
	p = str(tmp_path / 'z.tsv.zst')
	with TSVZ.openFileAsCompressed(p, 'wb') as f:
		f.write(b'a\tb\n')
	with open(p, 'rb') as f:
		assert f.read()[4] & 0x04


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='open file description locks are Linux-only')
def test_lock_survives_another_descriptor_of_the_part_closing(tmp_path):
	# Spec §18.6: a process-owned POSIX lock would be dropped when any descriptor of the file closes.
	p = str(tmp_path / 'l.tsvz')
	_touch(p, b'a\t1\n')
	with open(p, 'r+b') as held:
		TSVZ._lockFile(held)
		open(p, 'rb').close()  # e.g. a reader in another thread of this process
		probe = ('import fcntl, sys\nf = open(sys.argv[1], "r+b")\n'
				 'try:\n    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\nexcept OSError:\n    sys.exit(3)\nsys.exit(0)\n')
		code = subprocess.call([sys.executable, '-c', probe, p])
		TSVZ._unlockFile(held)
	assert code == 3


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')  # (TSVZ's fork hook: os.register_at_fork, or 3.6's wrapper)
@pytest.mark.filterwarnings('ignore::DeprecationWarning')  # fork() in a process with threads: here on purpose
def test_a_forked_child_does_not_wait_for_a_path_lock_its_parent_held(tmp_path, monkeypatch):
	# A parent thread waits for another process's lock, holding the in-process lock of the path:
	# that thread is not in the child.
	import signal
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'lockf')
	p = str(tmp_path / 'l.tsvz')
	_touch(p, b'a\t1\n')
	hold = ('import fcntl, sys, time\nf = open(sys.argv[1], "r+b")\nfcntl.lockf(f, fcntl.LOCK_EX)\n'
			'print("held", flush=True)\ntime.sleep(1.5)\n')
	holder = subprocess.Popen([sys.executable, '-c', hold, p], stdout=subprocess.PIPE)
	try:
		assert holder.stdout.readline().strip() == b'held'
		writer = threading.Thread(target=TSVZ._lockedAppend, args=(p, b'b\t2\n', 'truncate', TSVZ._Reporter(p)))
		writer.start()
		time.sleep(0.2)  # waiting for the lock, holding the path's in-process lock
		pid = os.fork()
		if pid == 0:
			try:
				signal.alarm(8)
				TSVZ._lockedAppend(p, b'c\t3\n', 'truncate', TSVZ._Reporter(p))
				os._exit(0)
			except BaseException:
				os._exit(1)
		_, status = os.waitpid(pid, 0)
		writer.join(10)
	finally:
		holder.wait(10)
		holder.stdout.close()
	assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0


def _counting_reads(monkeypatch):
	read = []
	real_open = open

	class Counting(object):
		def __init__(self, f):
			self._f = f
		def read(self, *args):
			data = self._f.read(*args)
			read.append(len(data))
			return data
		def __getattr__(self, name):
			return getattr(self._f, name)
		def __enter__(self):
			return self
		def __exit__(self, *exc):
			self._f.close()
	monkeypatch.setattr(TSVZ, 'open', lambda *args, **kwargs: Counting(real_open(*args, **kwargs)), raising=False)
	return read


def test_spec_reading_many_small_members_reads_the_part_once(tmp_path, monkeypatch):
	# One member per record is what per-record appends write; reading must stay linear in the part's size.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, b''.join(gzip.compress(b'k%05d\tv\n' % i) for i in range(5000)))
	read = _counting_reads(monkeypatch)
	assert len(TSVZ.readTabularFile(p)) == 5000
	assert sum(read) <= 2 * os.path.getsize(p) + TSVZ._CHUNK


def _tear_first_append(monkeypatch, path):
	"""Make the next append to ``path`` write half its bytes and then fail, as a full disk would: through the
	write() of a file opened to append to it, or os.write on its descriptor (what appends write with)."""
	torn = []
	fds = set()
	real_open = open
	real_write = os.write

	class Tearing(object):
		def __init__(self, f):
			self._f = f
		def write(self, data):
			if not torn:
				torn.append(len(data))
				self._f.write(data[:len(data) // 2])
				self._f.flush()
				raise OSError(28, 'No space left on device')
			return self._f.write(data)
		def __getattr__(self, name):
			return getattr(self._f, name)
		def __enter__(self):
			return self
		def __exit__(self, *exc):
			self._f.close()

	def opener(name, mode='r', *args, **kwargs):
		f = real_open(name, mode, *args, **kwargs)
		if name == path and 'a' in mode:
			fds.add(f.fileno())
			return Tearing(f)
		return f

	def write(fd, data):
		if fd in fds and not torn:
			torn.append(len(data))
			real_write(fd, bytes(data)[:len(data) // 2])
			raise OSError(28, 'No space left on device')
		return real_write(fd, data)
	monkeypatch.setattr(TSVZ, 'open', opener, raising=False)
	monkeypatch.setattr(TSVZ.os, 'write', write)
	return torn


def test_spec_lite_repeats_the_cut_lines_after_its_append_tore(tmp_path, monkeypatch):
	# Spec §16.4.2: the torn member that held the copy is debris too, so the next append repeats the lines.
	g = str(tmp_path / 'g.tsvz.gz')
	_touch(g, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	lite = TSVZ.TSVZedLite(g)
	torn = _tear_first_append(monkeypatch, g)
	with pytest.raises(OSError):
		lite['c'] = ['c', '3']
	monkeypatch.undo()
	assert torn
	lite['d'] = ['d', '4']
	lite.close()
	assert set(TSVZ.readTabularFile(g)) == {'a', 'b', 'd'}


def test_engine_keeps_the_cut_lines_when_an_append_fails(tmp_path, monkeypatch):
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	store = TSVZ._ServeStore(p, create=True)
	real = TSVZ._specAppendPayload

	def refuse(*args, **kwargs):
		raise OSError(24, 'Too many open files')
	monkeypatch.setattr(TSVZ, '_specAppendPayload', refuse)
	with pytest.raises(OSError):
		store._append(b'c\t3\n', False)
	monkeypatch.setattr(TSVZ, '_specAppendPayload', real)
	store._append(b'd\t4\n', False)
	store.close()
	assert set(TSVZ.readTabularFile(p)) == {'a', 'b', 'd'}


def test_engine_does_not_repeat_cut_lines_written_before_a_failed_sync(tmp_path, monkeypatch):
	# The copy was written whole and is read; only the sync failed. Repeating it later would undo b=9.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_TRUNCATED_B)
	store = TSVZ._ServeStore(p, create=True)
	real = os.fsync

	def failing(fd):
		raise OSError(5, 'Input/output error')
	monkeypatch.setattr(TSVZ.os, 'fsync', failing)
	with pytest.raises(OSError):
		store._append(b'b\t9\n', True)
	monkeypatch.setattr(TSVZ.os, 'fsync', real)
	store._append(b'd\t4\n', False)
	store.close()
	assert TSVZ.readTabularFile(p)['b'] == ['b', '9']


def test_spec_header_check_skips_a_first_part_that_cannot_be_read(tmp_path, monkeypatch):
	# An I/O error reading part 0 (a bad sector) hides the header, as a read is told; the append goes on.
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'#key\tvalue\na\t1\n')
	_touch(base + '.1', b'b\t2\n')
	real_open = open

	class Failing(object):
		def __init__(self, f):
			self._f = f
		def read(self, *args):
			raise OSError(5, 'Input/output error')
		def __iter__(self):
			raise OSError(5, 'Input/output error')
		def __getattr__(self, name):
			return getattr(self._f, name)
		def __enter__(self):
			return self
		def __exit__(self, *exc):
			self._f.close()
	monkeypatch.setattr(TSVZ, 'open', lambda name, mode='r', *a, **k: Failing(real_open(name, mode, *a, **k)) if name == base and 'r' in mode and '+' not in mode else real_open(name, mode, *a, **k), raising=False)
	TSVZ.appendLinesTabularFile(base, [['c', '3']], header='key\tvalue', verifyHeader=True, strict=True)
	monkeypatch.undo()
	assert TSVZ.readTabularFile(base)['c'] == ['c', '3']


def test_spec_backup_does_not_fail_when_the_directory_cannot_be_synced(tmp_path, monkeypatch):
	# Some network and FUSE file systems refuse fsync on a directory.
	real = os.fsync

	def no_directories(fd):
		if stat.S_ISDIR(os.fstat(fd).st_mode):
			raise OSError(errno.EINVAL, 'Invalid argument')
		return real(fd)
	monkeypatch.setattr(TSVZ.os, 'fsync', no_directories)
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_CORRUPT)
	backup = TSVZ._specBackupPart(p, TSVZ._Reporter(p))
	assert os.path.exists(backup)


def test_spec_header_check_of_an_append_reads_only_the_first_lines(tmp_path, monkeypatch):
	# An append's cost must not grow with the store: the 3.39 header check decodes only what it needs.
	p = str(tmp_path / 'big.tsvz.gz')
	_touch(p, gzip.compress(b'#key\tvalue\n' + b''.join(b'k%d\t%s\n' % (i, os.urandom(16).hex().encode()) for i in range(200000))))
	assert os.path.getsize(p) > 2 * TSVZ._CHUNK
	read = _counting_reads(monkeypatch)
	TSVZ.appendLinesTabularFile(p, [['new', 'v']], header='key\tvalue', verifyHeader=True, strict=True)
	monkeypatch.undo()
	assert sum(read) <= TSVZ._CHUNK + (1 << 16)


def test_spec_header_check_of_an_append_skips_gzip_zero_padding(tmp_path):
	p = str(tmp_path / 's.tsvz.gz')
	_touch(p, b'\0' * 16 + gzip.compress(b'#key\tvalue\na\t1\n'))
	TSVZ.appendLinesTabularFile(p, [['new', 'v']], header='key\tvalue', verifyHeader=True, strict=True)
	assert TSVZ.readTabularFile(p)['new'] == ['new', 'v']


def test_spec_header_check_of_an_append_past_a_damaged_first_member(tmp_path):
	# The reader skips that member (spec §16.6); the header it may have held cannot be compared, so the
	# check is skipped, as a read skips it, instead of crashing the append.
	bad = bytearray(gzip.compress(b''.join(b'#key\tvalue\n' + b'k%04d\tv\n' % i for i in range(500))))
	bad[12] ^= 0xff  # inside the deflate data: a decode error
	p = str(tmp_path / 's.tsvz.gz')
	_touch(p, bytes(bad) + gzip.compress(b'a\t1\n'))
	TSVZ.appendLinesTabularFile(p, [['new', 'v']], header='key\tvalue', verifyHeader=True, strict=True)
	assert TSVZ.readTabularFile(p)['new'] == ['new', 'v']


def test_spec_strict_header_check_still_applies_when_only_the_last_member_is_cut(tmp_path):
	# Part 0 has no line besides a marker, and its last member was cut before it decoded anything: nothing
	# was lost, so the missing header is still a mismatch.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'#_version_#\t1\n') + gzip.compress(b'a\t1\n')[:12])
	with pytest.raises(ValueError):
		TSVZ.readTabularFile(p, header='key\tvalue', strict=True)


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='open file description locks are Linux-only')
def test_unlock_uses_the_lock_kind_that_took_the_lock(tmp_path, monkeypatch):
	# A refused open file description lock on one file must not change how another file is unlocked.
	import fcntl
	monkeypatch.setattr(TSVZ, '_OFD_COMMANDS', TSVZ._OFD_COMMANDS)
	p1, p2 = str(tmp_path / 'one.tsvz'), str(tmp_path / 'two.tsvz')
	_touch(p1, b'a\t1\n')
	_touch(p2, b'b\t2\n')
	f1, f2 = open(p1, 'r+b'), open(p2, 'r+b')
	try:
		TSVZ._lockFile(f1)
		real = fcntl.fcntl

		def refuse_two(fd, cmd, arg=0):
			if fd == f2.fileno():
				raise OSError(errno.EINVAL, 'Invalid argument')
			return real(fd, cmd, arg)
		monkeypatch.setattr(fcntl, 'fcntl', refuse_two)
		TSVZ._lockFile(f2)
		TSVZ._unlockFile(f2)
		monkeypatch.setattr(fcntl, 'fcntl', real)
		TSVZ._unlockFile(f1)
		probe = ('import fcntl, sys\nf = open(sys.argv[1], "r+b")\n'
				 'try:\n    fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\nexcept OSError:\n    sys.exit(3)\nsys.exit(0)\n')
		assert subprocess.call([sys.executable, '-c', probe, p1]) == 0
	finally:
		f1.close()
		f2.close()


def test_spec_scrub_backs_up_again_when_the_part_changed(tmp_path, monkeypatch):
	# A writer appended a damaged member between the first backup and the rewrite: it needs a copy too.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + GZ_CORRUPT + gzip.compress(b'b\t2\n'))
	real = TSVZ._specRewriteInPlace
	calls = []
	member = gzip.compress(b'c\t3\n')  # (once: the header holds the time, so two calls a second apart differ)

	def changed_once(path, content, expect=None, memberSize=None):
		if not calls:
			calls.append(1)
			with open(path, 'ab') as f:
				f.write(gzip.compress(b'Q\tq\n')[:-6] + member)
			return None
		return real(path, content, expect=expect, memberSize=memberSize)
	monkeypatch.setattr(TSVZ, '_specRewriteInPlace', changed_once)
	assert TSVZ._specScrub(p, delimiter='\t')[1] is True
	backups = sorted(n for n in os.listdir(str(tmp_path)) if n.startswith('m.tsvz.gz.damaged-'))
	assert len(backups) == 2
	with open(str(tmp_path / backups[-1]), 'rb') as f:
		assert member in f.read()


def test_cli_stop_policy_fails_the_read_but_lets_scrub_rewrite(tmp_path):
	# Spec §4.10 stop: the read fails (exit 1) and changes based on it are refused; a scrub may rewrite
	# what was read, keeping the original bytes, and still exits 1.
	p = str(tmp_path / 's.tsvz')
	raw = b'#_on_corruption_#\tstop\na\t1\n\0\0c\t3\nd\t4\n'
	_touch(p, raw)
	status, out, err = _run('read', p)
	assert (status, out) == (1, 'a\t1\n') and 'stopped' in err
	assert _run('clear', p)[0] == 1
	with open(p, 'rb') as f:
		assert f.read() == raw
	assert _run('scrub', p)[0] == 1
	assert TSVZ.readTabularFile(p) == {'a': ['a', '1']}
	assert any(n.startswith('s.tsvz.damaged-') for n in os.listdir(str(tmp_path)))


def test_cli_every_reading_operation_fails_after_a_stop(tmp_path):
	# Spec §4.10, §20.6: a read that stopped at damaged data has failed, whatever the operation;
	# it still prints what was read before the damage (§21.8.5).
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\n\0\0c\t3\nd\t4\n')
	for args, out in ((('read',), 'a\t1\n'), (('get', 'a'), 'a\t1\n'), (('has', 'a'), ''), (('len',), '1\n'),
					  (('keys',), 'a\n'), (('verify',), '')):
		status, got, _ = _run(args[0], p, *args[1:])
		assert (status, got) == (1, out), args


@pytest.mark.skipif(os.name != 'posix', reason='POSIX permission bits')
@pytest.mark.parametrize('part_mode', [0o600, 0o6777])
def test_a_backup_copy_is_never_more_open_than_its_part(tmp_path, part_mode):
	# The <part>.damaged-<time> copy holds the part's data: readable only by whoever could read the
	# part, writable only by its owner, and never setuid, setgid, sticky or executable.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\n\0\0c\t3\n')
	os.chmod(p, part_mode)
	assert _run('scrub', p)[0] == 1
	backup = [n for n in os.listdir(str(tmp_path)) if n.startswith('s.tsvz.damaged-')][0]
	mode = os.stat(str(tmp_path / backup)).st_mode & 0o7777
	assert mode & ~(part_mode & 0o644) == 0, '%o' % mode


@pytest.mark.skipif(getattr(os, 'geteuid', lambda: -1)() != 0, reason='needs root to give the part another owner')
def test_a_backup_copy_belongs_to_the_owner_and_group_of_its_part(tmp_path):
	# A copy root makes of alice's part stays alice's, in the part's group, not root's.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\n\0\0c\t3\n')
	os.chown(p, 12345, 23456)
	os.chmod(p, 0o640)
	assert _run('scrub', p)[0] == 1
	backup = [n for n in os.listdir(str(tmp_path)) if n.startswith('s.tsvz.damaged-')][0]
	st = os.stat(str(tmp_path / backup))
	assert (st.st_uid, st.st_gid) == (12345, 23456)


@pytest.mark.skipif(not hasattr(os, 'fchown'), reason='POSIX owners')
def test_a_backup_copy_left_in_another_group_loses_its_group_bits(tmp_path, monkeypatch):
	# Where the copy cannot be given the part's group, that group's members must not read it.
	p = str(tmp_path / 'copy')
	_touch(p)
	os.chmod(p, 0o640)
	part = os.stat(p)
	stranger = os.stat_result((part.st_mode, 0, 0, 0, part.st_uid, part.st_gid + 1) + tuple(part)[6:])

	def refuse(*args):
		raise PermissionError(errno.EPERM, 'not permitted')
	monkeypatch.setattr(os, 'fchown', refuse)
	for created in (0o640, 0o600):  # 0o600: what a umask of 077 leaves; it must not be widened
		os.chmod(p, created)
		fd = os.open(p, os.O_RDONLY)
		try:
			TSVZ._matchOwner(fd, stranger)
		finally:
			os.close(fd)
		assert os.stat(p).st_mode & 0o777 == 0o600, '%o' % created


@pytest.mark.skipif(not hasattr(os, 'posix_fallocate'), reason='needs posix_fallocate and RLIMIT_FSIZE')
def test_a_rewrite_that_cannot_get_its_space_leaves_the_part_as_it_was(tmp_path):
	# Spec §19.8: reserve the space first, so a full disk (here a file-size limit) refuses the rewrite
	# before any byte of the part changes.
	import resource
	import signal
	p = str(tmp_path / 's.tsvz')
	original = ('#_defaults_#\tdefault-one\tdefault-two\n' + ''.join('k%d\tv\n' % i for i in range(2000))).encode()
	_touch(p, original)  # scrubbing resolves the defaults into every row: the part grows
	limit = len(original) + 100

	def limited():
		signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
		resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

	done = subprocess.run([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'scrub', p], preexec_fn=limited,
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	assert done.returncode == 1, done.stderr
	with open(p, 'rb') as f:
		assert f.read() == original, 'the part was changed by a rewrite that could not finish'


@pytest.mark.parametrize('call', ['write', 'ftruncate'])
@pytest.mark.parametrize('lines', [5, 2000], ids=['shrinks', 'grows'])
def test_a_rewrite_interrupted_after_a_call_leaves_the_old_bytes_or_once_cut_the_complete_new_ones(tmp_path, monkeypatch, call, lines):
	# A Ctrl-C can land after a write or the cut has happened and before the code notes it. Before the cut the old
	# bytes are put back; once the cut is made (only the cut makes the file shorter, and it follows the whole write)
	# the rewrite is done: the new bytes are complete, and are left.
	p = str(tmp_path / 's.tsvz')
	original = ''.join('k%d\tv\n' % i for i in range(100)).encode()
	_touch(p, original)
	real = getattr(os, call)
	fired = []

	def interrupted(*args):
		result = real(*args)
		if not fired:
			fired.append(call)
			raise KeyboardInterrupt
		return result
	monkeypatch.setattr(os, call, interrupted)
	with pytest.raises(KeyboardInterrupt):
		TSVZ._specRewriteInPlace(p, b'x\n' * lines)
	monkeypatch.undo()
	with open(p, 'rb') as f:
		assert f.read() == (b'x\n' * lines if call == 'ftruncate' and lines == 5 else original)


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_a_rewrite_interrupted_after_the_cut_of_a_large_shrink_leaves_the_complete_new_content(tmp_path, monkeypatch, suffix):
	# Whatever the size cut off: no cut-off tail is kept, so an undo after the cut would have grown the file with NULs.
	p = str(tmp_path / ('big' + suffix))
	with TSVZ.openFileAsCompressed(p, 'wb') as f:
		f.write(b''.join(b'k%d\t%s\n' % (i, os.urandom(30).hex().encode()) for i in range(200000)))  # ~14 MB
	new = b'id\tv\nz\tonly\n'
	real = os.ftruncate
	fired = []

	def cut(fd, length):
		real(fd, length)
		if not fired:
			fired.append(length)
			raise KeyboardInterrupt
	monkeypatch.setattr(os, 'ftruncate', cut)
	with pytest.raises(KeyboardInterrupt):
		TSVZ._specRewriteInPlace(p, new)
	monkeypatch.undo()
	assert fired
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.read() == new
	if suffix == '.tsv':
		assert os.path.getsize(p) == len(new)


@pytest.mark.skipif(not hasattr(os, 'posix_fallocate'), reason='needs RLIMIT_FSIZE')
def test_a_rewrite_that_fails_part_way_puts_the_old_bytes_back(tmp_path):
	# Where no space can be reserved, the write itself fails part way: the bytes it overwrote and
	# the part's size are put back.
	p = str(tmp_path / 's.tsvz')
	original = ''.join('k%d\tv\n' % i for i in range(2000)).encode()
	_touch(p, original)
	limit = len(original) + 100
	code = '\n'.join([
		'import resource, signal, sys',
		'sys.path.insert(0, sys.argv[1])',
		'import TSVZ',
		'TSVZ._reserveSpace = lambda fd, length: None  # a file system that cannot reserve space',
		'signal.signal(signal.SIGXFSZ, signal.SIG_IGN)',
		'resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[3]),) * 2)',
		'try:',
		'    TSVZ._specRewriteInPlace(sys.argv[2], b"x\\n" * int(sys.argv[3]))',
		'except OSError as e:',
		'    print(e.errno)'])
	done = subprocess.run([sys.executable, '-c', code, HERE, p, str(limit)], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True)
	assert done.stdout.strip() == str(errno.EFBIG), done.stderr
	with open(p, 'rb') as f:
		assert f.read() == original, 'the part was left half-rewritten'



def test_cli_tombstones_of_keys_ending_in_space_delete_that_key(tmp_path):
	# While stripping is on, a reader strips a tombstone's key (§9.1): a stored key `k ` (written while
	# stripping was off) must be deleted without deleting `k`.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nk\tv2\n')
	assert _run('popitem', p, 'first')[:2] == (0, 'k \tv1\n')
	assert _run('read', p)[:2] == (0, 'k\tv2\n')
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\n')
	_touch(m + '.1', b'k\tv2\n')
	assert _run('clear', m)[0] == 0
	assert _run('read', m)[:2] == (0, '')


def test_only_a_tombstone_stripping_would_change_is_guarded():
	# Spec §9.6, §10.2: in .tsvz a key's trailing tab is written <sep>, which stripping leaves alone.
	guard = [(['#_strip_trailing_whites_#', 'false'], True), (['k '], False), (['#_strip_trailing_whites_#', 'true'], True)]
	assert TSVZ._specTombstones(['k '], '\t', True) == guard
	assert TSVZ._specTombstones(['k '], '\t', False) == [(['k '], False)]
	assert TSVZ._specTombstones(['k\t'], '\t', True) == [(['k\t'], False)]
	assert TSVZ._specTombstones(['k\t'], ',', True)[0] == guard[0]
	assert TSVZ._specTombstoneLines('k ', '\t', True) == '#_strip_trailing_whites_#\tfalse\nk \n#_strip_trailing_whites_#\ttrue'


def test_a_requested_key_names_the_live_key_equal_to_it():
	# Spec §20.2.7: while stripping is on, the live key equal to a KEY wins; else the key a reader resolves it to.
	assert TSVZ._specNameKey('k ', '\t', True, {'k ': 1, 'k': 2}) == 'k '
	assert TSVZ._specNameKey('k ', '\t', True, {'k': 2}) == 'k'
	assert TSVZ._specNameKey('k \t ', ',', True, {}) == 'k'
	assert TSVZ._specNameKey('k\t', '\t', True, {}) == 'k\t'  # written k<sep>: not stripped
	assert TSVZ._specNameKey('#h <', '\t', True, {}) == '#h <'  # encoded <#>h <lt>: nothing to strip
	assert TSVZ._specNameKey('#h ', '\t', True, {}) == '#h'  # encoded <#>h<space>, decoded again
	assert TSVZ._specNameKey('k ', '\t', False, {}) == 'k '


def test_delete_rows_name_keys_before_the_batch_and_guard_only_what_stripping_changes():
	off, on = (['#_strip_trailing_whites_#', 'false'], True), (['#_strip_trailing_whites_#', 'true'], True)
	reset = (['#_Strip_Trailing_Whites_#'], True)
	live = {'k ': 1, 'k': 2}
	# Both name k<space> (the store before the batch), inside one guard; a plain key joins it unchanged.
	assert TSVZ._specDeleteRows([(['k '], False), (['a'], False), (['k '], False)], '\t', True, live) == \
		[off, (['k '], False), (['a'], False), (['k '], False), on]
	assert TSVZ._specDeleteRows([(['x '], False)], '\t', True, live) == [(['x'], False)]
	# Stripping off before the batch: k<space> names itself, and needs a guard only after a reset turns stripping on.
	assert TSVZ._specDeleteRows([(['k '], False), reset, (['k '], False)], '\t', False, {}) == \
		[(['k '], False), reset, off, (['k '], False), on]
	# A reset inside a guard closes it; the next key that needs one opens another.
	assert TSVZ._specDeleteRows([(['k '], False), reset, (['k '], False)], '\t', True, live) == \
		[off, (['k '], False), reset, off, (['k '], False), on]
	assert not TSVZ._specNamesKeys([(['k\t'], False), (['#_x_# '], True)], '\t')
	assert TSVZ._specNamesKeys([(['k\t'], False)], ',')


def test_cli_delete_names_keys_and_refuses_a_store_it_cannot_read(tmp_path):
	# Spec §20.2.7: naming 'k ' reads the store; a read stopped at damaged data writes nothing and exits 1.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nk\tv2\n')
	assert _run('keys', p)[:2] == (0, 'k \nk\n')
	assert _run('delete', p, '-', stdin='k \nk\n')[0] == 0
	assert _run('read', p)[:2] == (0, '')
	assert _run('set', p, 'k', 'v3')[0] == 0
	assert _run('read', p)[:2] == (0, 'k\tv3\n'), 'stripping is on again after the guard'
	damaged = str(tmp_path / 'd.tsvz')
	original = b'#_on_corruption_#\tstop\nk\t1\n\x00\x00c\t3\n'
	_touch(damaged, original)
	assert _run('delete', damaged, 'k ')[0] == 1
	with open(damaged, 'rb') as f:
		assert f.read() == original
	assert _run('delete', damaged, 'k')[0] == 0, 'a key that names itself needs no read'


@pytest.mark.parametrize('make', [lambda p: TSVZ.TSVZed(p, rewrite_on_load=False), TSVZ.TSVZedLite],
						 ids=['TSVZed', 'TSVZedLite'])
def test_classes_pop_a_key_ending_in_space_by_its_own_tombstone(tmp_path, make):
	# Spec §9.6, through the library classes.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nk\tv2\n')
	t = make(p)
	assert t.popitem(last=False) == ('k ', ['k ', 'v1'])
	t.close()
	assert dict(TSVZ.readTabularFile(p)) == {'k': ['k', 'v2']}


@pytest.mark.parametrize('make', [lambda p: TSVZ.TSVZed(p, rewrite_on_load=False), TSVZ.TSVZedLite,
								  lambda p: TSVZ.TSVZClient(p)], ids=['TSVZed', 'TSVZedLite', 'TSVZClient'])
def test_classes_name_the_live_key_equal_to_a_requested_key(tmp_path, make):
	# Spec §20.2.7: a lookup names the live key equal to it, else the key right-stripped; setting still strips.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nk\tv2\nx\tv3\n')
	t = make(p)
	try:
		assert t['k '] == ['k ', 'v1'] and t['k'] == ['k', 'v2'] and t['x  '] == ['x', 'v3']
		assert 'k ' in t and t.get('k ') == ['k ', 'v1']
		assert 'x  ' in t and t.get('x  ') == ['x', 'v3'] and 'y ' not in t and t.get('y ') is None
		assert t.setdefault('k ', ['z']) == ['k ', 'v1']
		assert t.setdefault('x  ', ['z']) == ['x', 'v3'], 'setdefault must not overwrite the key it names'
		assert t.pop('k ') == ['k ', 'v1']
		assert list(t.keys()) == ['k', 'x']
		t['n '] = ['v4']
		assert list(t.keys()) == ['k', 'x', 'n']
		for key in list(t.keys()):
			del t[key]
		assert len(t) == 0
	finally:
		t.close()
	assert dict(TSVZ.readTabularFile(p)) == {}


def test_client_does_not_resend_a_delete_that_could_name_another_key(tmp_path, monkeypatch):
	# Spec §20.2.7: once k<space> is deleted, a resent `delete 'k '` would name, and delete, k.
	sent = []
	for name in ('s.tsvz', 's.tsv'):
		c = TSVZ.TSVZClient(str(tmp_path / name))
		monkeypatch.setattr(c, '_request', lambda fields, write=False, bulk=None, retry=True: sent.append((fields, retry)))
		del c['k ']
		del c['k\t']  # .tsvz writes k<sep>, never stripped
		del c['k']
		c.close()
	assert [retry for fields, retry in sent] == [False, True, True, True, True, True]


@pytest.mark.parametrize('name', ['s.tsvz', 's.tsv'])
@pytest.mark.parametrize('make', [lambda p: TSVZ.TSVZed(p, rewrite_on_load=False), TSVZ.TSVZedLite],
						 ids=['TSVZed', 'TSVZedLite'])
def test_classes_name_keys_by_their_str(tmp_path, make, name):
	# A key is its str(), as __setitem__ stores it: a (str, Enum) member is not looked up by its value.
	import enum

	class Color(str, enum.Enum):
		RED = 'red'

	p = str(tmp_path / name)
	t = make(p)
	try:
		t['red'] = ['r']
		t[Color.RED] = ['c']
		assert t[Color.RED][:2] == [str(Color.RED), 'c'] and Color.RED in t and t.get(Color.RED)[1] == 'c'
		del t[Color.RED]
		assert Color.RED not in t and list(t.keys()) == ['red']
		assert t.pop(['a'], None) is None and ['a'] not in t  # unhashable keys are named by their str() too
	finally:
		t.close()


def test_tsvzed_pop_writes_one_tombstone(tmp_path):
	# Before Python 3.11 OrderedDict.pop deletes through del self[key], which writes a tombstone of its own.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nx\tv2\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False)
	try:
		assert t.pop('x') == ['x', 'v2'] and t.pop('k ') == ['k ', 'v1']
	finally:
		t.close()
	with open(p, 'rb') as f:
		assert f.read().split(b'\n')[4:] == [b'x', b'#_strip_trailing_whites_#\tfalse', b'k ',
											 b'#_strip_trailing_whites_#\ttrue', b'']


def test_tsvzed_lookups_by_key_iterate_and_delete_every_key(tmp_path):
	# The bug §20.2.7 fixes in the classes: deleting each key by name deleted k twice and left k<space>.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_strip_trailing_whites_#\tfalse\nk \tv1\n#_strip_trailing_whites_#\ttrue\nk\tv2\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False)
	try:
		for key in list(t):
			del t[key]
		assert dict(t) == {}
	finally:
		t.close()
	assert dict(TSVZ.readTabularFile(p)) == {}


def test_engine_stops_following_at_a_zero_filled_line_under_stop(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\n')
	store = TSVZ._ServeStore(p, create=True)
	with open(p, 'ab') as f:
		f.write(b'\0\0b\t2\nc\t3\n')
	store.sync(None)
	assert store.unreadable and store.read(None) == [['a', '1']]
	store.close()


def test_lite_reads_the_record_after_zero_fill_by_its_offset(tmp_path):
	# TSVZedLite reads rows again from their offsets: the offset is that of the bytes after the zeros.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\n\0\0\0c\t3\n')
	lite = TSVZ.TSVZedLite(p)
	try:
		assert lite['c'] == ['c', '3'] and lite['a'] == ['a', '1']
	finally:
		lite.close()


def test_a_zero_byte_in_a_value_round_trips_as_a_token(tmp_path):
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p)
	t['k'] = ['k', 'x\0y']
	t.close()
	with open(p, 'rb') as f:
		assert b'x<NUL>y' in f.read()
	assert TSVZ.readTabularFile(p)['k'] == ['k', 'x\0y']


@pytest.mark.parametrize('length', [5000, 0xff00, 0xfffe, 0xffff])
def test_spec_gzip_unpad_keeps_every_zero_byte_the_compressed_data_needs(length):
	# A final stored block of zero bytes, cut before its trailer: the zeros after its last nonzero byte are its
	# own, up to 2 + 65535 of them when LEN is 65535 (NLEN is then zero); the zeros after it are padding (§16.6).
	header = b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff'
	stored = b'\x01' + length.to_bytes(2, 'little') + (0xffff - length).to_bytes(2, 'little') + b'\0' * length
	region = header + stored + b'\0' * 100  # no trailer: cut short, then padding
	assert len(TSVZ._gzipUnpad(region)) == len(header + stored)
	import tsvzconform
	assert tsvzconform._gzip_unpad(region) == TSVZ._gzipUnpad(region)


def test_spec_decode_alone_tells_a_cut_member_from_a_corrupt_one():
	member = gzip.compress(b''.join(b'k%05d\tv\n' % i for i in range(3000)))
	cutShort, out, error = TSVZ._decodeAlone(member[:-8], 'gz')
	assert cutShort and error is None and out.endswith(b'k02999\tv\n')
	cutShort, out, error = TSVZ._decodeAlone(_crc_only_flip(member), 'gz')
	assert not cutShort and 'incorrect data check' in error and out.endswith(b'k02999\tv\n')


def test_engine_reloads_a_stopped_store_that_was_rewritten(tmp_path):
	# Reading stopped at the zero-filled line, so a rewrite of the bytes before it must be noticed.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\nb\t2\n\0\0\0c\t3\nd\t4\n')
	store = TSVZ._ServeStore(p, create=True)
	assert store.stopped and store.offset > 0
	TSVZ.scrubTabularFile(p)  # in place, same file: what was read, without the damage
	store.sync(None)
	assert not store.stopped and store.read(None) == [['a', '1'], ['b', '2']]
	store.close()


def test_lite_offset_after_a_byte_order_mark_and_zero_fill(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'\xef\xbb\xbf\0\0\0\0a\t1\n')
	lite = TSVZ.TSVZedLite(p)
	try:
		assert lite['a'] == ['a', '1']
	finally:
		lite.close()


def test_marker_values_fold_ascii_case_only(tmp_path):
	# KELVIN SIGN lowercases to k under Unicode rules; spec §12.4.1 folds ASCII only, so 'sKip' is no policy.
	p = str(tmp_path / 's.tsvz')
	_touch(p, '#_on_corruption_#\ts\u212aip\na\t1\n\0\0c\t3\n'.encode('utf-8'))
	assert set(TSVZ.readTabularFile(p)) == {'a', 'c'}


def test_spec_a_byte_order_mark_after_dropped_bytes_is_data(tmp_path):
	# Spec §4.7: only a mark at the start of a part's bytes is removed.
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'abc')[:-8] + gzip.compress(b'\xef\xbb\xbfk\t1\n'))
	assert list(TSVZ.readTabularFile(p)) == ['\ufeffk']


def test_engine_reloads_a_stopped_store_scrubbed_down_to_the_stop(tmp_path):
	# The scrub leaves exactly the bytes before the stop: same size as the follower's offset, but a rewrite.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_version_#\t1\n#_on_corruption_#\tstop\na\t1\nb\t2\n\0\0\0c\t3\nd\t4\n')
	store = TSVZ._ServeStore(p, create=True)
	TSVZ.scrubTabularFile(p)
	with open(p, 'ab') as f:
		f.write(b'e\t5\n')
	store.sync(None)
	assert not store.stopped and store.read(None) == [['a', '1'], ['b', '2'], ['e', '5']]
	store.close()


def test_cli_scrub_of_a_stopped_store_says_it_rewrote(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_on_corruption_#\tstop\na\t1\n\0\0c\t3\nd\t4\n')
	status, _, err = _run('scrub', p)
	assert status == 1 and 'rewritten' in err and 'nothing was written' not in err


def test_spec_a_zero_fill_stop_still_reports_damaged_members(tmp_path, capsys):
	bad = _crc_only_flip(gzip.compress(b''.join(b'k%04d\tv\n' % i for i in range(500))))
	p = str(tmp_path / 'm.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + bad + gzip.compress(b'#_on_corruption_#\tstop\n\0\0z\t9\n'))
	TSVZ.readTabularFile(p)
	err = capsys.readouterr().err
	assert 'not verified' in err and 'stopped' in err


def test_engine_follower_removes_a_byte_order_mark_only_at_the_part_start(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'\xef\xbb\xbf')
	store = TSVZ._ServeStore(p, create=True)
	with open(p, 'ab') as f:
		f.write(b'\xef\xbb\xbfk\t1\n')
	store.sync(None)
	assert store.read(None) == [['\ufeffk', '1']] == list(TSVZ.readTabularFile(p).values())
	store.close()


def test_spec_lite_clear_raises_when_the_clear_is_refused(tmp_path, monkeypatch):
	# A refused clear leaves the store as it was; the caller is told, and memory still matches the store.
	_block_zstd(monkeypatch)
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1.zst', ZST_JUNK)
	_touch(base + '.2', b'b\t2\n')
	lite = TSVZ.TSVZedLite(base)
	try:
		with pytest.raises(OSError, match='not cleared'):
			lite.clear()
		assert dict(lite) == {'b': ['b', '2']}
	finally:
		lite.close()
	with open(base + '.2', 'rb') as f:
		assert f.read() == b'b\t2\n'


@pytest.mark.parametrize('operation', ['clear', 'scrub'])
def test_spec_clear_and_scrub_retry_when_a_part_vanishes_during_the_read(tmp_path, monkeypatch, operation):
	# A part removed between listing and reading (a rotation) changes the store: read again, do not refuse.
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	_touch(base + '.1', b'b\t2\n')
	original = TSVZ._iterPartLines
	gone = []

	def vanishing(info, reporter, *args):
		if info.path.endswith('.1') and not gone:
			gone.append(info.path)
			os.remove(info.path)
		return original(info, reporter, *args)

	monkeypatch.setattr(TSVZ, '_iterPartLines', vanishing)
	if operation == 'clear':
		assert TSVZ._specClearTabularFile(base, delimiter='\t') is True
	else:
		assert TSVZ._specScrub(base, delimiter='\t')[1] is True
	assert gone


def test_spec_non_strict_creation_in_a_missing_codec_returns_instead_of_raising(tmp_path, monkeypatch):
	_block_zstd(monkeypatch)
	new = str(tmp_path / 'new.tsvz.zst')
	assert TSVZ.readTabularFile(new, createIfNotExist=True, strict=False) == {}
	assert not os.path.exists(new)


def test_spec_checksums_arm_verify_and_span_parts(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	body = b'b\t2\n'
	crc = '%08x' % (zlib.crc32(b'a\t1\r\n' + body) & 0xffffffff)
	_touch(base, b'#_checksum_crc32_#\tIGNORED\na\t1\r\n')
	_touch(base + '.f', body + ('#_checksum_crc32_#\t' + crc.upper() + '\n').encode()
		   + b'#_checksum_crc32_#\tdeadbeef\n#_checksum_nope_#\t1\n')
	data, _, _ = _replay([base, base + '.f'])
	assert dict(data) == {'a': ['a', '1'], 'b': ['b', '2']}
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1
	assert 'mismatch: expected deadbeef, computed 00000000' in warnings[0] and 'm.tsvz.f line 3' in warnings[0]


def test_spec_marker_values_are_not_stripped(capsys):
	# Marker lines are not stripped (spec §10.4), so a value with a space around it is invalid and ignored (§12.4.5).
	_, state, reporter = _process(['#_strip_trailing_whites_#\tfalse ', '#_fill_empty_with_default_#\t true'])
	reporter.flush()
	assert state.strip is True and state.fillEmpty is False
	assert 'invalid value' in _tsvz_warnings(capsys)[0]


def test_spec_a_checksum_value_with_a_space_is_a_mismatch(tmp_path, capsys):
	p = str(tmp_path / 'a.tsvz')
	crc = '%08x' % (zlib.crc32(b'a\t1\n') & 0xffffffff)
	_touch(p, ('#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t%s \n' % crc).encode())
	_replay([p])
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'mismatch: expected %s , computed %s' % (crc, crc) in warnings[0]


def test_spec_checksum_covers_other_algorithms_markers(tmp_path, capsys):
	p = str(tmp_path / 'a.tsvz')
	sha_line = b'#_checksum_sha256_#\n'
	crc = '%08x' % (zlib.crc32(sha_line + b'a\t1\n') & 0xffffffff)
	_touch(p, b'#_checksum_crc32_#\n' + sha_line + b'a\t1\n' + ('#_checksum_crc32_#\t%s\n' % crc).encode())
	_replay([p])
	assert _tsvz_warnings(capsys) == []


def test_store_parts_order_and_exclusions(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	for name in ['m.tsvz', 'm.tsvz.10', 'm.tsvz.f', 'm.tsvz.0', 'm.tsvz.11.rotated', 'm.tsvz.12.rotated.gz',
				 'm.tsvz.zz', 'other.tsvz.1', 'm.tsv.2']:
		_touch(str(tmp_path / name))
	reporter = TSVZ._Reporter(base)
	parts, active = TSVZ._storeParts(base, reporter)
	assert [os.path.basename(p) for p in parts] == ['m.tsvz', 'm.tsvz.0', 'm.tsvz.f', 'm.tsvz.10']
	assert os.path.basename(active) == 'm.tsvz.10'
	reporter.flush()
	assert _tsvz_warnings(capsys) == []


def test_store_parts_without_part_zero_and_ties(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1a')
	_touch(base + '.1A.gz')
	reporter = TSVZ._Reporter(base)
	parts, active = TSVZ._storeParts(base, reporter)
	assert [os.path.basename(p) for p in parts] == ['m.tsvz.1A.gz', 'm.tsvz.1a']
	assert active == parts[-1]
	reporter.flush()
	assert len(_tsvz_warnings(capsys)) == 1


def test_store_parts_ambiguous_part_zero(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base)
	_touch(base + '.gz')
	reporter = TSVZ._Reporter(base)
	assert TSVZ._storeParts(base, reporter) == ([base], base)
	reporter.flush()
	assert len(_tsvz_warnings(capsys)) == 1


def test_store_parts_fragment_and_missing(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base)
	_touch(base + '.1')
	reporter = TSVZ._Reporter(base + '.1')
	assert TSVZ._storeParts(base + '.1', reporter) == ([base + '.1'], base + '.1')
	reporter.flush()
	assert 'one part of a multi-part store' in _tsvz_warnings(capsys)[0]
	missing = str(tmp_path / 'none.tsvz')
	assert TSVZ._storeParts(missing) == ([], missing)


def test_spec_unreadable_part_is_skipped(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	os.mkdir(base + '.1')  # a directory named like a part cannot be read
	parts, _ = TSVZ._storeParts(base)
	data, _, _ = _replay(parts)
	assert dict(data) == {'a': ['a', '1']}
	assert 'skipped unreadable part' in _tsvz_warnings(capsys)[0]


# ==========================================================================
# Spec dialect: loading a store through readTabularFile
# ==========================================================================
APPENDIX_C = b'#_version_#\t1\n#_defaults_#\tguest\t0\nalice\tAlice\t30\nbob\tBob\ncarol\t\t25\nalice\tAlice\t31\nbob\n'


def test_spec_appendix_c_via_read_tabular_file(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, APPENDIX_C)
	data = TSVZ.readTabularFile(p)
	assert list(data) == ['alice', 'carol']
	assert data['alice'] == ['alice', 'Alice', '31']
	assert data['carol'] == ['carol', '', '25']


def test_spec_absent_columns_use_row_bound_defaults(tmp_path):
	p = str(tmp_path / 'd.tsvz')
	_touch(p, b'a\t1\n#_defaults_#\tX\tY\tZ\nb\t2\n#_defaults_#\tQ\nc\t3\n')
	data = TSVZ.readTabularFile(p)
	assert data['a'] == ['a', '1']
	assert data['b'] == ['b', '2', 'Y', 'Z']
	assert data['c'] == ['c', '3']


def test_spec_wide_rows_are_kept_and_strict_does_not_drop(tmp_path):
	p = str(tmp_path / 'w.tsvz')
	_touch(p, b'#id\tv\na\t1\nb\t2\t3\t4\nc\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1'], 'b': ['b', '2', '3', '4']}


def test_spec_header_comment_after_markers(tmp_path):
	p = str(tmp_path / 'h.tsvz')
	_touch(p, b'#_version_#\t1\n#id\tv\na\t1\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1']}
	with pytest.raises(ValueError):
		TSVZ.readTabularFile(p, header='other\tcols', strict=True)


def test_spec_header_written_as_data_is_data(tmp_path, capsys):
	p = str(tmp_path / 'h.tsvz')
	_touch(p, b'id\tv\na\t1\n')
	assert TSVZ.readTabularFile(p, header='id\tv') == {'id': ['id', 'v'], 'a': ['a', '1']}
	assert any('not a # comment' in w for w in _tsvz_warnings(capsys))


def test_spec_read_creates_store(tmp_path):
	p = str(tmp_path / 'n.tsvz')
	assert TSVZ.readTabularFile(p, header='id\tv', createIfNotExist=True) == {}
	assert open(p, 'rb').read() == b'#id\tv\n'
	q = str(tmp_path / 'e.tsvz')
	TSVZ.readTabularFile(q, createIfNotExist=True, defaults=['NA'])
	assert open(q, 'rb').read() == b'#_defaults_#\tNA\n'
	z = str(tmp_path / 'z.tsvz.gz')
	TSVZ.readTabularFile(z, header='id\tv', createIfNotExist=True)
	assert gzip.decompress(open(z, 'rb').read()) == b'#id\tv\n'
	e = str(tmp_path / 'empty.tsvz')
	TSVZ.readTabularFile(e, createIfNotExist=True)
	assert open(e, 'rb').read() == b''
	with pytest.raises(FileNotFoundError):
		TSVZ.readTabularFile(str(tmp_path / 'missing.tsvz'))
	assert TSVZ.readTabularFile(str(tmp_path / 'missing.tsvz'), strict=False) == {}


def test_spec_conflicting_delimiter_and_encoding(tmp_path, capsys):
	p = str(tmp_path / 'c.csvz')
	_touch(p, 'k,v<sep>w\n'.encode())
	assert TSVZ.readTabularFile(p, delimiter='\t', encoding='latin-1') == {'k': ['k', 'v,w']}
	warnings = _tsvz_warnings(capsys)
	assert any("delimiter '\\t' conflicts" in w for w in warnings) and any('encoding' in w for w in warnings)
	assert TSVZ.readTabularFile(p, delimiter='comma', encoding='UTF-8') == {'k': ['k', 'v,w']}
	assert _tsvz_warnings(capsys) == []


def test_spec_defaults_argument_is_a_preamble_left_as_the_caller_gave_it(tmp_path):
	p = str(tmp_path / 'p.tsvz')
	_touch(p, b'a\t1\n#_defaults_#\tX\tY\nb\t2\n')
	defaults = ['#_defaults_#', 'P', 'Q']
	data = TSVZ.readTabularFile(p, defaults=defaults)
	assert data['a'] == ['a', '1', 'Q'] and data['b'] == ['b', '2', 'Y']
	assert defaults == ['#_defaults_#', 'P', 'Q']


def test_spec_last_line_only_and_offsets(tmp_path):
	p = str(tmp_path / 'l.tsvz')
	_touch(p, b'#_defaults_#\tD\na\t1\nb\nb\t2\n#_defaults_#\tE\nc\n')
	assert TSVZ.readTabularFile(p, lastLineOnly=True) == ['b', '2']
	assert TSVZ.read_last_valid_line(p, {}, -1) == ['b', '2']
	b_offset = len(b'#_defaults_#\tD\na\t1\nb\n')
	assert TSVZ.readTabularFile(p, lastLineOnly=True, storeOffset=True) == b_offset
	assert TSVZ.readTabularFile(p, storeOffset=True) == {'a': len(b'#_defaults_#\tD\n'), 'b': b_offset}


def test_spec_multipart_read_and_fragment(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'#_defaults_#\tD\na\t1\n')
	_touch(base + '.f', b'b\t2\n')
	_touch(base + '.10', b'a\nc\n')
	_touch(base + '.11.rotated', b'z\t9\n')
	assert TSVZ.readTabularFile(base) == {'b': ['b', '2']}
	assert TSVZ.readTabularFile(base + '.f') == {'b': ['b', '2']}
	assert any('one part of a multi-part store' in w for w in _tsvz_warnings(capsys))


def test_spec_empty_and_marker_only_stores(tmp_path):
	for content in (b'', b'#only a comment\n', b'#_defaults_#\tD\n#_version_#\t1\n'):
		p = str(tmp_path / 'e.tsvz')
		_touch(p, content)
		assert TSVZ.readTabularFile(p) == {}
		assert TSVZ.readTabularFile(p, lastLineOnly=True) == []


# ==========================================================================
# Spec dialect: appends, compressed repair, clear
# ==========================================================================
def test_spec_append_writes_rows_as_given(tmp_path):
	p = str(tmp_path / 'a.tsvz')
	TSVZ.appendLinesTabularFile(p, [['k1', 'x'], ['k2', '', ''], ['#hash', 'a<b'], ['k3'], 'k4\tv4'],
								header='id\tv\tw', createIfNotExist=True)
	assert open(p, 'rb').read() == b'#id\tv\tw\nk1\tx\nk2\t\t\n<#>hash\ta<lt>b\nk3\nk4\tv4\n'
	assert TSVZ.readTabularFile(p, header='id\tv\tw') == {
		'k1': ['k1', 'x', ''], 'k2': ['k2', '', ''], '#hash': ['#hash', 'a<b', ''], 'k4': ['k4', 'v4', '']}


def test_spec_append_dict_and_markers(tmp_path):
	p = str(tmp_path / 'a.tsvz')
	TSVZ.appendLinesTabularFile(p, OrderedDict([('k1', ['x']), ('#_defaults_#', ['D'])]), createIfNotExist=True)
	assert open(p, 'rb').read() == b'k1\tx\n#_defaults_#\tD\n'


def test_spec_append_truncates_torn_tail(tmp_path, capsys):
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'a\t1\nb\t')
	TSVZ.appendTabularFile(p, ['c', '3'])
	assert open(p, 'rb').read() == b'a\t1\nc\t3\n'
	assert _tsvz_warnings(capsys)[-1].endswith("removed uncommitted tail b'b\\t' before appending")


def test_spec_append_goes_to_active_part(tmp_path):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	_touch(base + '.2', b'b\t2\n')
	TSVZ.appendTabularFile(base, ['c', '3'])
	assert open(base + '.2', 'rb').read() == b'b\t2\nc\t3\n'
	assert open(base, 'rb').read() == b'a\t1\n'


def test_spec_append_compressed_adds_member(tmp_path):
	p = str(tmp_path / 'a.tsvz.gz')
	TSVZ.appendLinesTabularFile(p, [['a', '1']], createIfNotExist=True)
	TSVZ.appendLinesTabularFile(p, [['b', '2']])
	assert gzip.decompress(open(p, 'rb').read()) == b'a\t1\nb\t2\n'


def test_spec_append_header_mismatch_strict(tmp_path):
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'#id\tv\n')
	with pytest.raises(ValueError):
		TSVZ.appendTabularFile(p, ['k', 'v'], header='x\ty', strict=True)
	TSVZ.appendTabularFile(p, ['k', 'v'], header='id\tv', strict=True)
	assert open(p, 'rb').read() == b'#id\tv\nk\tv\n'


def test_spec_rewrite_in_place_keeps_inode_and_skips_identical(tmp_path):
	p = str(tmp_path / 'r.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	ino = os.stat(p).st_ino
	assert TSVZ._specRewriteInPlace(p, b'a\t1\n') == (True, TSVZ._specStamp(os.stat(p)))
	assert open(p, 'rb').read() == b'a\t1\n' and os.stat(p).st_ino == ino
	assert TSVZ._specRewriteInPlace(p, b'a\t1\n') == (False, TSVZ._specStamp(os.stat(p)))


def test_spec_clear_keeps_header_and_markers(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'#id\tv\n#_defaults_#\tD\n#_fill_empty_with_default_#\ttrue\na\t1\n# note\nb\t2\n')
	ino = os.stat(p).st_ino
	TSVZ.clearTabularFile(p)
	assert open(p, 'rb').read() == b'#id\tv\n#_fill_empty_with_default_#\ttrue\n#_defaults_#\tD\n'
	assert os.stat(p).st_ino == ino


def test_spec_clear_multipart_appends_tombstones(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	_touch(base + '.2', b'b\t2\n')
	TSVZ.clearTabularFile(base)
	assert TSVZ.readTabularFile(base) == {}
	assert open(base, 'rb').read() == b'a\t1\n'
	assert open(base + '.2', 'rb').read() == b'b\t2\na\nb\n'
	assert any('older parts are not compacted' in w for w in _tsvz_warnings(capsys))


def test_spec_clear_refuses_a_part_declaring_a_newer_spec_version(tmp_path, capsys):
	# Clearing in place keeps the active markers, which TSVZ cannot know for version 2 (spec §19.8).
	p = str(tmp_path / 'v.tsvz')
	for content in (b'#id\tv\n#_version_#\t2\na\t1\n',
					b'#_version_#\t' + b'9' * 5000 + b'\na\t1\n',  # too long for int() on Python 3.11+
					b'#_version_#\t2\na\t1\n#_version_#\t1\nb\t2\n'):  # declared, even when set back to 1
		_touch(p, content)
		TSVZ.clearTabularFile(p)
		assert open(p, 'rb').read() == content
		assert any('clear skipped' in w and 'newer' in w for w in _tsvz_warnings(capsys))
	status, _, err = _run('clear', p)
	assert status == 1 and 'clear refused' in err
	assert open(p, 'rb').read() == content
	base = str(tmp_path / 'm.tsvz')  # a multi-part store is cleared by appending tombstones (§18.8)
	_touch(base, b'#_version_#\t2\na\t1\n')
	_touch(base + '.1', b'b\t2\n')
	assert _run('clear', base)[0] == 0
	assert open(base, 'rb').read() == b'#_version_#\t2\na\t1\n' and open(base + '.1', 'rb').read() == b'b\t2\na\nb\n'


def test_spec_clear_creates_missing_and_empty_files(tmp_path):
	p = str(tmp_path / 'n.tsvz')
	TSVZ.clearTabularFile(p, header='id\tv')
	assert open(p, 'rb').read() == b'#id\tv\n'
	e = str(tmp_path / 'e.tsvz')
	_touch(e)
	TSVZ.clearTabularFile(e)
	assert open(e, 'rb').read() == b''



# ==========================================================================
# Spec dialect: archival scrub (design §5.7)
# ==========================================================================
def test_spec_scrub_compacts_in_place(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#id\tv\n#_defaults_#\tD\na\t1\nb\t2\n# comment\na\t3\nb\n#__tool__#\tmeta\n#_checksum_crc32_#\n')
	ino = os.stat(p).st_ino
	before = TSVZ.readTabularFile(p, header='id\tv')
	assert TSVZ.scrubTabularFile(p, header='id\tv') == before
	assert open(p, 'rb').read() == b'#id\tv\n#_version_#\t1\n#_defaults_#\tD\na\t3\n'
	assert os.stat(p).st_ino == ino
	assert TSVZ.readTabularFile(p, header='id\tv') == before
	mtime = os.stat(p).st_mtime_ns
	TSVZ.scrubTabularFile(p, header='id\tv')
	assert os.stat(p).st_mtime_ns == mtime  # identical content is not rewritten


def test_spec_scrub_fidelity_when_markers_changed(tmp_path):
	p = str(tmp_path / 'f.tsvz')
	_touch(p, b'#id\tname\tage\n#_strip_trailing_whites_#\tfalse\na\tx  \t1\n#_strip_trailing_whites_#\ttrue\n'
			  b'b\tq\n#_defaults_#\tD1\tD2\tD3\n#_fill_empty_with_default_#\ttrue\nc\t\t5\n')
	before = TSVZ.readTabularFile(p, header='id\tname\tage')
	TSVZ.scrubTabularFile(p, header='id\tname\tage')
	after = TSVZ.readTabularFile(p, header='id\tname\tage')
	assert list(after) == list(before)
	for key, row in before.items():
		assert after[key][:len(row)] == row and not any(after[key][len(row):]), (key, row, after[key])
	text = open(p, 'rb').read()
	assert text.index(b'#_fill_empty_with_default_#\tfalse') < text.index(b'a\tx  \t1') < text.index(b'#_fill_empty_with_default_#\ttrue')
	load = TSVZ._specLoad(p, '\t')
	assert load.state.strip and load.state.fillEmpty and load.state.defaults == ['#_defaults_#', 'D1', 'D2', 'D3']


def test_spec_scrub_keeps_marker_like_data_keys_as_data(tmp_path):
	p = str(tmp_path / 'k.tsvz')
	_touch(p, b'<#>_defaults_#\tdata\n<#>plain\tv\n')
	TSVZ.scrubTabularFile(p)
	assert open(p, 'rb').read() == b'#_version_#\t1\n<#>_defaults_#\tdata\n<#>plain\tv\n'
	assert TSVZ.readTabularFile(p) == {'#_defaults_#': ['#_defaults_#', 'data'], '#plain': ['#plain', 'v']}


def test_spec_scrub_refuses_multipart_and_fragments(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\na\n')
	_touch(base + '.2', b'b\t2\n')
	assert TSVZ.scrubTabularFile(base) == {'b': ['b', '2']}
	assert TSVZ.scrubTabularFile(base + '.2') == {'b': ['b', '2']}
	assert open(base, 'rb').read() == b'a\t1\na\n' and open(base + '.2', 'rb').read() == b'b\t2\n'
	assert sum('scrub skipped' in w for w in _tsvz_warnings(capsys)) == 2


def test_spec_scrub_refuses_a_store_declaring_a_newer_spec_version(tmp_path, capsys):
	# TSVZ reads version-2 lines as version 1 (spec §6.3): a rewrite would make that reading permanent.
	p = str(tmp_path / 'v.tsvz')
	for content in (b'#_version_#\t2\na\t1\na\t2\n',
					b'#_version_#\t2\na\t1\n#_version_#\t1\na\t2\n'):  # declared, even when set back to 1
		_touch(p, content)
		assert TSVZ.scrubTabularFile(p) == {'a': ['a', '2']}
		assert open(p, 'rb').read() == content
		assert any('scrub skipped' in w and 'newer' in w for w in _tsvz_warnings(capsys))
	status, _, err = _run('scrub', p)
	assert status == 1 and 'scrub refused' in err
	assert open(p, 'rb').read() == content
	_touch(p, b'#_version_#\t' + b'9' * 5000 + b'\na\t1\n')  # too long for int() on Python 3.11+, still a version
	assert TSVZ.scrubTabularFile(p) == {'a': ['a', '1']}
	assert open(p, 'rb').read() == b'#_version_#\t' + b'9' * 5000 + b'\na\t1\n'
	assert any('scrub skipped' in w and 'newer' in w for w in _tsvz_warnings(capsys))
	_touch(p, b'#_version_#\t1\na\t1\na\t2\n')  # version 1, declared: compacted
	TSVZ.scrubTabularFile(p)
	assert open(p, 'rb').read() == b'#_version_#\t1\na\t2\n'


def test_spec_scrub_compressed_in_place(tmp_path):
	p = str(tmp_path / 's.tsvz.gz')
	_touch(p, gzip.compress(b'a\t1\n') + gzip.compress(b'a\t2\nb\t3\nb\n'))
	ino = os.stat(p).st_ino
	TSVZ.scrubTabularFile(p)
	assert gzip.decompress(open(p, 'rb').read()) == b'#_version_#\t1\na\t2\n'
	assert os.stat(p).st_ino == ino


def test_spec_scrub_empty_stores(tmp_path):
	for content in (b'', b'#id\tv\n', b'a\t1\na\n'):
		p = str(tmp_path / 'e.tsvz')
		_touch(p, content)
		assert TSVZ.scrubTabularFile(p) == {}
		assert TSVZ.readTabularFile(p) == {}


# ==========================================================================
# TSVZed on spec stores: loading and reading (design §5.6, §6)
# ==========================================================================
def _wait_for(predicate, timeout=3.0):
	deadline = time.monotonic() + timeout
	while not predicate() and time.monotonic() < deadline:
		time.sleep(0.01)
	return predicate()


def test_tsvzed_spec_loads_without_rewriting(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, APPENDIX_C)
	mtime = os.stat(p).st_mtime_ns
	t = TSVZ.TSVZed(p)
	assert t.dialect == 'tsvz'
	assert list(t) == ['alice', 'carol'] and t['alice'] == ['alice', 'Alice', '31']
	assert t.defaults == ['#_defaults_#', 'guest', '0']
	t.close()
	assert open(p, 'rb').read() == APPENDIX_C and os.stat(p).st_mtime_ns == mtime


def test_tsvzed_dialect_attribute_for_tsv(tmp_path):
	t = TSVZ.TSVZed(str(tmp_path / 'a.tsv'))
	assert t.dialect == 'tsv'
	t.close()


def test_tsvzed_spec_missing_key_returns_defaults(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, APPENDIX_C)
	t = TSVZ.TSVZed(p)
	assert t['bob'] == ['bob', 'guest', '0']
	assert 'bob' not in t and t.get('bob') is None and t.get('bob', 7) == 7
	assert t.pop('bob', 'x') == 'x'
	t.close()
	_touch(p, APPENDIX_C + b'#_return_defaults_when_missing_#\tfalse\n')
	t = TSVZ.TSVZed(p)
	with pytest.raises(KeyError):
		t['bob']
	t.close()


def test_tsvzed_spec_empty_stores(tmp_path):
	t = TSVZ.TSVZed(str(tmp_path / 'e.tsvz'), header='id\ta\tb')
	assert dict(t) == {} and t['nobody'] == ['nobody', '', '']
	t.close()
	for content in (b'', b'#id\tv\n', b'#_defaults_#\tD\n'):
		p = str(tmp_path / 'm.tsvz')
		_touch(p, content)
		t = TSVZ.TSVZed(p)
		assert dict(t) == {}
		t.close()


def test_tsvzed_legacy_missing_key_still_raises(tmp_path):
	t = TSVZ.TSVZed(str(tmp_path / 'a.tsv'))
	with pytest.raises(KeyError):
		t['nobody']
	t.close()


def test_tsvzed_spec_rewrite_features_warn_and_do_nothing(tmp_path, capsys):
	p = str(tmp_path / 'r.tsvz')
	_touch(p, b'a\t1\na\t2\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=True, rewrite_on_exit=True, rewrite_interval=5)
	assert t.rewrite(force=True) is False
	t.mapToFile()
	t.hardMapToFile()
	t.close()
	assert open(p, 'rb').read() == b'a\t1\na\t2\n'
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 6 and all('ignored for .tsvz' in w for w in warnings)


def test_tsvzed_spec_default_constructor_is_silent(tmp_path, capsys):
	t = TSVZ.TSVZed(str(tmp_path / 'q.tsvz'))
	t.close()
	assert _tsvz_warnings(capsys) == []


def test_tsvzed_spec_move_to_end_is_memory_only(tmp_path, capsys):
	p = str(tmp_path / 'o.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZed(p)
	t.move_to_end('a')
	assert list(t) == ['b', 'a'] and t.rewrite_on_exit is False
	t.close()
	assert open(p, 'rb').read() == b'a\t1\nb\t2\n'
	assert any('move_to_end only reorders memory' in w for w in _tsvz_warnings(capsys))


def test_tsvzed_spec_reloads_on_external_append(tmp_path):
	p = str(tmp_path / 'x.tsvz')
	_touch(p, b'a\t1\n')
	t = TSVZ.TSVZed(p, append_check_delay=0.01)
	time.sleep(0.05)
	with open(p, 'ab') as f:
		f.write(b'b\t2\n')
	st = os.stat(p)
	os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
	assert _wait_for(lambda: 'b' in t)
	assert t['b'] == ['b', '2']
	t.close()


def test_tsvzed_spec_reloads_when_a_new_part_appears(tmp_path):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	t = TSVZ.TSVZed(base, append_check_delay=0.01)
	time.sleep(0.05)
	_touch(base + '.5', b'b\t2\n')
	assert _wait_for(lambda: 'b' in t)
	assert t._activePath == base + '.5'
	t.close()


def test_tsvzed_spec_header_and_defaults_arguments(tmp_path):
	p = str(tmp_path / 'h.tsvz')
	_touch(p, b'#id\tname\tage\nk\tv\n')
	t = TSVZ.TSVZed(p, header='id\tname\tage', defaults=['x', 'y'])
	assert t.correctColumnNum == 3 and t['k'] == ['k', 'v', 'y']
	t.close()


# ==========================================================================
# TSVZed on spec stores: writing (design §5.2–§5.5, §5.8)
# ==========================================================================
def test_tsvzed_spec_writes_rows_tombstones_and_hash_keys(tmp_path):
	p = str(tmp_path / 'w.tsvz')
	t = TSVZ.TSVZed(p, header='id\ta\tb')
	t['k1'] = ['k1', 'x']
	t['k2'] = ['k2', '', '']
	t['#hash'] = 'v<1>'
	t['k3'] = 'k3\ty\tz'
	del t['k3']
	t['k1'] = 'k1'
	assert dict(t) == {'k2': ['k2', '', ''], '#hash': ['#hash', 'v<1>', '']}
	t.close()
	assert open(p, 'rb').read() == b'#id\ta\tb\nk1\tx\nk2\t\t\n<#>hash\tv<lt>1>\nk3\ty\tz\nk3\nk1\n'
	t = TSVZ.TSVZed(p, header='id\ta\tb')
	assert dict(t) == {'k2': ['k2', '', ''], '#hash': ['#hash', 'v<1>', '']}
	t.close()


def test_tsvzed_spec_markers_through_the_api(tmp_path):
	p = str(tmp_path / 'm.tsvz')
	t = TSVZ.TSVZed(p)
	t['#_defaults_#'] = ['G', '0']
	t['a'] = ['a', '', '']
	t['#_return_defaults_when_missing_#'] = 'false'
	t['#__tool__#'] = 'meta'
	t['#_fill_empty_with_default_#'] = 'maybe'  # rejected: not written
	assert t['a'] == ['a', 'G', '0'] and '#__tool__#' not in t
	with pytest.raises(KeyError):
		t['missing']
	del t['#_defaults_#']
	assert t.defaults == ['#_defaults_#']
	t.close()
	assert open(p, 'rb').read() == (b'#_defaults_#\tG\t0\na\tG\t0\n#_return_defaults_when_missing_#\tfalse\n'
									b'#__tool__#\tmeta\n#_defaults_#\n')


def test_tsvzed_spec_wide_values_are_kept(tmp_path):
	p = str(tmp_path / 'w.tsvz')
	t = TSVZ.TSVZed(p, header='id\tv')
	t['k'] = ['k', '1', 'extra']
	assert t['k'] == ['k', '1', 'extra']
	t.close()
	assert TSVZ.readTabularFile(p, header='id\tv') == {'k': ['k', '1', 'extra']}
	s = TSVZ.TSVZed(p, header='id\tv', strict=True)
	s['j'] = ['j', '1', 'extra']  # strict keeps 3.39's refusal
	assert 'j' not in s
	s.close()


def test_tsvzed_spec_constructor_defaults_are_persisted_once(tmp_path):
	p = str(tmp_path / 'd.tsvz')
	_touch(p, b'a\t1\n')
	for _ in range(2):
		t = TSVZ.TSVZed(p, defaults=['X', 'Y'])
		t.close()
	assert open(p, 'rb').read() == b'a\t1\n#_defaults_#\tX\tY\n'
	n = str(tmp_path / 'n.tsvz')
	t = TSVZ.TSVZed(n, header='id\tv', defaults=['X'])
	t.close()
	assert open(n, 'rb').read() == b'#id\tv\n#_defaults_#\tX\n'


def test_tsvzed_spec_append_truncates_torn_tail(tmp_path, capsys):
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'a\t1\nhalf')
	t = TSVZ.TSVZed(p)
	t['b'] = ['b', '2']
	t.close()
	assert open(p, 'rb').read() == b'a\t1\nb\t2\n'
	warnings = _tsvz_warnings(capsys)
	assert any('ignored uncommitted bytes' in w for w in warnings)
	assert any("removed uncommitted tail b'half'" in w for w in warnings)


@pytest.mark.parametrize('cls', ['TSVZed', 'TSVZedLite'])
def test_long_running_writer_writes_a_cut_members_lines_again(tmp_path, cls):
	# Spec §16.4.2: the first append after loading a part that ends in a member cut short repeats its whole lines.
	g = str(tmp_path / 'g.tsvz.gz')
	_touch(g, gzip.compress(b'a\t1\n') + gzip.compress(b'b\t2\nbr')[:-6])
	t = getattr(TSVZ, cls)(g)
	t['c'] = ['c', '3']
	t.close()
	assert TSVZ.readTabularFile(g) == {'a': ['a', '1'], 'b': ['b', '2'], 'c': ['c', '3']}
	assert not any('.damaged-' in name for name in os.listdir(str(tmp_path)))

def test_tsvzed_spec_appends_go_to_the_active_part(tmp_path):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\n')
	_touch(base + '.2', b'b\t2\n')
	t = TSVZ.TSVZed(base)
	t['c'] = ['c', '3']
	del t['a']
	t.close()
	assert open(base, 'rb').read() == b'a\t1\n'
	assert open(base + '.2', 'rb').read() == b'b\t2\nc\t3\na\n'


def test_tsvzed_spec_clear_keeps_markers_queued_before_it(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	t = TSVZ.TSVZed(p, header='id\tv')
	t['a'] = ['a', '1']
	t['#_defaults_#'] = ['D']
	t.clear()
	t['b'] = ['b', '']
	t.close()
	assert open(p, 'rb').read() == b'#id\tv\n#_defaults_#\tD\nb\tD\n'


def test_tsvzed_spec_keeps_queue_when_writes_fail(tmp_path, capsys):
	d = tmp_path / 'sub'
	d.mkdir()
	p = str(d / 'f.tsvz')
	t = TSVZ.TSVZed(p, append_check_delay=0.01)
	t._activePath = str(d / 'missing-dir' / 'f.tsvz')  # every write now fails
	t['a'] = ['a', '1']
	time.sleep(0.1)
	assert _wait_for(lambda: len(t.appendQueue) == 1)
	assert open(p, 'rb').read() == b''
	t._activePath = p
	assert _wait_for(lambda: not t.appendQueue)
	t.close()
	assert open(p, 'rb').read() == b'a\t1\n'
	out = capsys.readouterr()
	assert out.out.count('will retry') == 1 and 'writes recovered' in out.err


def test_two_tsvzed_handles_on_one_tsvz_file(tmp_path):
	p = str(tmp_path / 'shared.tsvz')
	a = TSVZ.TSVZed(p, append_check_delay=0.002)
	b = TSVZ.TSVZed(p, append_check_delay=0.002)
	for i in range(50):
		a['a%d' % i] = ['a%d' % i, str(i)]
		b['b%d' % i] = ['b%d' % i, str(i)]
	a.close()
	b.close()
	data = TSVZ.readTabularFile(p)
	assert len(data) == 100 and data['a7'] == ['a7', '7'] and data['b49'] == ['b49', '49']
	assert open(p, 'rb').read().count(b'\n') == 100


def test_tsvzed_spec_recreates_a_deleted_file_on_append(tmp_path):
	p = str(tmp_path / 'gone.tsvz')
	t = TSVZ.TSVZed(p, monitor_external_changes=False)
	os.remove(p)
	t['a'] = ['a', '1']
	t.close()
	assert open(p, 'rb').read() == b'a\t1\n'


def test_tsvzed_spec_survives_a_failed_external_reload(tmp_path, capsys):
	p = str(tmp_path / 'x.tsvz')
	_touch(p, b'#id\tv\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, append_check_delay=0.01)
	time.sleep(0.05)
	# One external change: another file, with its time already later, replaces the store (a touch and then a utime
	# are two changes, and under load a tick of the writer thread between them reports the failed reload twice)
	other = str(tmp_path / 'next.tsvz')
	_touch(other, b'#other\tcols\n')
	st = os.stat(p)
	os.utime(other, (st.st_atime + 1, st.st_mtime + 1))
	os.replace(other, p)
	assert _wait_for(lambda: not t.deSynced and t._specLoaded)
	time.sleep(0.3)
	t['k'] = ['k', 'v']
	assert t.appendThread.is_alive()
	assert _wait_for(lambda: b'k\tv\n' in open(p, 'rb').read())
	t.close()
	assert capsys.readouterr().out.count('Failed to reload') == 1


def test_tsvzed_spec_lone_surrogate_does_not_kill_the_worker(tmp_path):
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, append_check_delay=0.01, errors='replace')
	t['bad'] = ['bad', b'\xff'.decode('utf-8', 'surrogateescape')]
	assert _wait_for(lambda: b'bad\t?\n' in open(p, 'rb').read())
	t['c'] = ['c', '1']
	assert _wait_for(lambda: b'c\t1\n' in open(p, 'rb').read())
	assert t.appendThread.is_alive()
	t.close()


def test_tsvzed_spec_clear_after_set_leaves_nothing(tmp_path):
	p = str(tmp_path / 'o.tsvz')
	for _ in range(20):
		t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.001)
		t['a'] = ['a', '1']
		t.clear()
		t.close()
		assert TSVZ.readTabularFile(p, header='id\tv') == {}


def test_tsvzed_spec_width_matches_a_reload(tmp_path):
	p = str(tmp_path / 'wd.tsvz')
	t = TSVZ.TSVZed(p, defaults=['X'])
	t['a'] = ['a', '1', '2']
	t['b'] = ['b', '5']
	mem = dict(t)
	t.close()
	assert mem == dict(TSVZ.TSVZed(p, defaults=['X']))


def test_tsvzed_spec_sync_keeps_memory_while_writes_fail(tmp_path):
	d = tmp_path / 'sub'
	d.mkdir()
	p = str(d / 'f.tsvz')
	# (no tick of the writer thread meanwhile: with monitor_external_changes off, a tick between the next two
	# statements ends the sync and clears deSynced; and from 5.13 the sync's commit is a job that wakes the thread, so
	# it is stopped and every write is driven from here)
	t = TSVZ.TSVZed(p, append_check_delay=60, monitor_external_changes=False)
	t.shutdownEvent.set()
	t._wake.set()
	t.appendThread.join(10)
	assert not t.appendThread.is_alive()
	t._activePath = str(d / 'nodir' / 'f.tsvz')
	t['a'] = ['a', '1']
	t.deSynced = True
	assert t._specSync(True) is False
	assert t['a'] == ['a', '1'] and t.deSynced
	t._activePath = p
	t.close()


# ==========================================================================
# TSVZedLite on spec stores
# ==========================================================================
def test_lite_spec_reads_and_writes(tmp_path):
	p = str(tmp_path / 'l.tsvz')
	_touch(p, APPENDIX_C)
	lite = TSVZ.TSVZedLite(p, strict=False)
	assert lite.dialect == 'tsvz'
	assert list(lite) == ['alice', 'carol']
	assert lite['carol'] == ['carol', '', '25'] and lite['alice'] == ['alice', 'Alice', '31']
	assert lite['bob'] == ['bob', 'guest', '0']
	assert 'bob' not in lite and lite.get('bob') is None and lite.get('alice') == ['alice', 'Alice', '31']
	assert lite.setdefault('carol', ['x']) == ['carol', '', '25']
	lite['dave'] = ['dave', 'Dave']
	assert lite['dave'] == ['dave', 'Dave', '0']
	lite['#_defaults_#'] = ['G', '9']
	lite['erin'] = ['erin', 'Erin']
	assert lite['erin'] == ['erin', 'Erin', '9'] and lite['dave'] == ['dave', 'Dave', '0']
	del lite['alice']
	lite.close()
	assert TSVZ.readTabularFile(p) == {'carol': ['carol', '', '25'], 'dave': ['dave', 'Dave', '0'],
									   'erin': ['erin', 'Erin', '9']}


def test_lite_spec_multipart_older_parts_in_memory(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'a\t1\nb\t2\n')
	_touch(base + '.3', b'c\t3\n')
	lite = TSVZ.TSVZedLite(base, strict=False)
	assert lite.indexes['a'] == ['a', '1'] and isinstance(lite.indexes['c'], int)
	lite['d'] = ['d', '4']
	del lite['a']
	lite.close()
	assert open(base + '.3', 'rb').read() == b'c\t3\nd\t4\na\n'
	assert any('held in memory' in w for w in _tsvz_warnings(capsys))


def test_lite_spec_gzip(tmp_path):
	g = str(tmp_path / 'g.tsvz.gz')
	TSVZ.appendLinesTabularFile(g, [['a', '1']], createIfNotExist=True)
	lite = TSVZ.TSVZedLite(g, strict=False)
	lite['b'] = ['b', '2']
	assert lite['a'] == ['a', '1'] and lite['b'] == ['b', '2']
	lite.close()
	assert TSVZ.readTabularFile(g) == {'a': ['a', '1'], 'b': ['b', '2']}


def test_lite_spec_external_indexes(tmp_path):
	p = str(tmp_path / 'x.tsvz')
	_touch(p, b'a\t1\n#_defaults_#\tQ\tR\nb\t2\n')
	offsets = TSVZ.readTabularFile(p, storeOffset=True)
	lite = TSVZ.TSVZedLite(p, indexes=offsets, strict=False)
	assert lite['b'] == ['b', '2', 'R'] and lite['a'] == ['a', '1']
	lite.close()


def test_lite_spec_torn_tail_and_clear(tmp_path):
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'#id\tv\na\t1\nzz')
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	lite['b'] = ['b', '2']
	assert open(p, 'rb').read() == b'#id\tv\na\t1\nb\t2\n'
	lite.clear()
	assert open(p, 'rb').read() == b'#id\tv\n'
	lite['c'] = ['c', '3']
	assert lite['c'] == ['c', '3'] and list(lite) == ['c']
	lite.close()


def test_lite_spec_constructor_defaults_persisted(tmp_path):
	p = str(tmp_path / 'd.tsvz')
	_touch(p, b'a\t1\n')
	lite = TSVZ.TSVZedLite(p, defaults=['X', 'Y'], strict=False)
	lite.close()
	assert open(p, 'rb').read() == b'a\t1\n#_defaults_#\tX\tY\n'


def test_lite_switch_file_between_dialects(tmp_path):
	tsv = str(tmp_path / 'a.tsv')
	tsvz = str(tmp_path / 'b.tsvz')
	_touch(tsv, b'k\tv\n')
	_touch(tsvz, b'k\tw\n')
	lite = TSVZ.TSVZedLite(tsv, strict=False)
	assert lite['k'] == ['k', 'v'] and lite.dialect == 'tsv'
	lite.switchFile(tsvz)
	assert lite['k'] == ['k', 'w'] and lite.dialect == 'tsvz'
	lite.close()

# ==========================================================================
# CLI
# ==========================================================================
def _cli(*args, script='TSVZ.py'):
	return subprocess.run([sys.executable, os.path.join(HERE, script)] + list(args),
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def test_cli_spec_operations(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	assert _cli(p, 'append', 'alice', 'Alice', '30').returncode == 0
	assert _cli(p, 'append', 'bob', 'Bob', '7').returncode == 0
	assert _cli(p, 'delete', 'bob').returncode == 0
	out = _cli(p, 'read')
	assert out.returncode == 0 and 'Alice' in out.stdout and 'Bob' not in out.stdout
	assert open(p, 'rb').read() == b'alice\tAlice\t30\nbob\tBob\t7\nbob\n'
	assert _cli(p, 'scrub').returncode == 0
	assert open(p, 'rb').read() == b'#_version_#\t1\nalice\tAlice\t30\n'
	assert _cli(p, 'clear').returncode == 0
	assert open(p, 'rb').read() == b''


def test_cli_reads_a_store_made_of_numbered_parts_only(tmp_path):
	base = str(tmp_path / 'm.tsvz')
	_touch(base + '.1', b'key1\tvalue1\n')
	out = _cli(base, 'read')
	assert out.returncode == 0 and 'File not found' not in out.stdout and 'value1' in out.stdout


def test_cli_legacy_matches_339(tmp_path):
	"""3.39 file-first command lines leave 3.39's bytes and print 3.39's text (spec §20.1.5).

	Two listed CLI changes apply: 4.1 prints diagnostics on stderr, and prints
	records into a pipe (``--format table`` asks for 3.39's table). Options
	follow the positionals: 3.39's argparse rejects ``STORE -c H append ...``
	on Python 3.6 and 3.7.
	"""
	steps = (['append', 'k', 'v', '-c', 'id\\tval'], ['append', 'w', '1', '2', '3', '-c', 'id\\tval'],  # fitted to H
			 ['append', 'x', 'y', '-c', 'id\\tval\\tmore'], ['append', 'j', 'w'], ['delete', 'k'], ['read'],
			 ['scrub'], ['read'], ['clear', '-c', 'id\\tval'], ['append', 'z', '1', '2', '-c', 'id\\tval'])
	results = []
	for script in ('TSVZ.py', 'TSVZ_old.py'):
		d = tmp_path / script.split('.')[0]
		d.mkdir()
		p = str(d / 'c.tsv')
		outputs = []
		for args in steps:
			if script == 'TSVZ.py':
				r = _cli(p, *(args + ['--format', 'table']), script=script)
				assert 'Created' not in r.stdout
				text = r.stdout + r.stderr
			else:
				r = _cli(p, *args, script=script)
				text = r.stdout
			outputs.append((r.returncode, text.replace(str(d), 'D')))
		results.append((outputs, open(p, 'rb').read()))
	# 5.5 appends a row wider than the header whole (Q5) where 3.39 cut it, and its table shows it whole: the one
	# difference allowed, compared cell by cell (a table's rows parsed back to cells).
	def cells(outputs):
		return [(status, [[c.strip() for c in line.split('|')] for line in text.splitlines() if line and '-+-' not in line]
				 if '-+-' in text else text) for status, text in outputs]
	(new, newBytes), (old, oldBytes) = results
	assert _as_339(cells(new), cells(old)) == cells(old)
	assert _as_339(newBytes, oldBytes) == oldBytes


def test_cli_version():
	out = _cli('-V')
	assert out.returncode == 0 and TSVZ.version in out.stdout


# ==========================================================================
# Round-trip fuzz: memory == reload == scrub + reload (design §8.6)
# ==========================================================================
SPEC_ALPHABET = ['a', 'b', ' ', '\t', ',', '|', '\0', '\n', '<', '>', '#', '_', 'é', '中', '\U0001F600',
				 'sep', 'LF', 'lt', '\r']
LEGACY_ALPHABET = ['a', 'b', ' ', '\t', ',', '|', '\n', '<', '>', 'é', '中', 'sep', 'LF', '\r']


def _fuzz_text(rng, alphabet):
	return ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 6))).rstrip()


def _trim_empty_tail(row):
	row = list(row)
	while len(row) > 2 and row[-1] == '':
		row.pop()
	return row


def _normalised(items):
	return [(key, _trim_empty_tail(row)) for key, row in items]


def _fuzz_session(path, seed, alphabet, legacy):
	rng = random.Random(seed)
	t = TSVZ.TSVZed(path, append_check_delay=0.001)
	for _ in range(40):
		key = _fuzz_text(rng, alphabet) or 'k'
		if legacy:
			key = key.lstrip('#') or 'k'  # '#' keys are memory-only in 3.39 files
		elif key.startswith('#_') and key.endswith('_#'):
			key = 'x' + key  # the reserved marker namespace is not data
		roll = rng.random()
		if roll < 0.6:
			t[key] = [key] + [_fuzz_text(rng, alphabet) for _ in range(rng.randint(1, 3))]
		elif roll < 0.85:
			del t[key]
		else:
			t[key] = key
	t.close()
	return list(t.items())


def _reload_items(path):
	t = TSVZ.TSVZed(path)
	items = list(t.items())
	t.close()
	return items


def test_spec_roundtrip_fuzz(tmp_path):
	for suffix in ('.tsvz', '.csvz', '.nsvz', '.psvz', '.tsvz.gz'):
		for seed in range(6):
			p = str(tmp_path / ('f%d%s' % (seed, suffix)))
			memory = _normalised(_fuzz_session(p, seed, SPEC_ALPHABET, legacy=False))
			assert _normalised(_reload_items(p)) == memory, (suffix, seed)
			lite = TSVZ.TSVZedLite(p, strict=False)
			assert _normalised((key, lite[key]) for key in list(lite.indexes)) == memory, (suffix, seed)
			lite.close()
			TSVZ.scrubTabularFile(p)
			assert _normalised(_reload_items(p)) == memory, (suffix, seed)


def test_legacy_roundtrip_fuzz(tmp_path):
	for suffix in ('.tsv', '.csv', '.nsv', '.psv', '.tsv.gz'):
		for seed in range(6):
			p = str(tmp_path / ('f%d%s' % (seed, suffix)))
			memory = _fuzz_session(p, seed, LEGACY_ALPHABET, legacy=True)
			assert _reload_items(p) == memory, (suffix, seed)
			TSVZ.scrubTabularFile(p)
			assert _reload_items(p) == memory, (suffix, seed)


# ==========================================================================
# Final review fixes: concurrent writers during scrub / clear, TSVZedLite
# locking, setDefaults persistence, part-path clear, huge version, backups
# ==========================================================================
def _append_after_loads(monkeypatch, path, records, times):
	"""Make the first ``times`` calls of ``_specLoad`` commit ``records`` right after they read."""
	real = TSVZ._specLoad
	calls = []

	def loadThenAppend(*args, **kwargs):
		result = real(*args, **kwargs)
		calls.append(1)
		if len(calls) <= times:
			TSVZ.appendLinesTabularFile(path, records)  # another writer commits after the read
		return result
	monkeypatch.setattr(TSVZ, '_specLoad', loadThenAppend)
	return calls


def test_spec_scrub_keeps_a_record_committed_while_it_runs(tmp_path, monkeypatch):
	p = str(tmp_path / 'live.tsvz')
	_touch(p, b'a\t1\na\t2\nb\t1\n')
	calls = _append_after_loads(monkeypatch, p, [['c', 'during']], times=1)
	assert TSVZ.scrubTabularFile(p) == {'a': ['a', '2'], 'b': ['b', '1'], 'c': ['c', 'during']}
	assert len(calls) == 2  # the first attempt saw the store change and was retried
	monkeypatch.undo()
	assert open(p, 'rb').read() == b'#_version_#\t1\na\t2\nb\t1\nc\tduring\n'


def test_spec_scrub_skips_when_the_store_keeps_changing(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'busy.tsvz')
	_touch(p, b'a\t1\na\t2\n')
	calls = _append_after_loads(monkeypatch, p, [['c', 'x']], times=99)
	TSVZ.scrubTabularFile(p)
	monkeypatch.undo()
	assert len(calls) == 3
	assert open(p, 'rb').read() == b'a\t1\na\t2\n' + b'c\tx\n' * 3  # nothing was rewritten
	warnings = _tsvz_warnings(capsys)
	assert any('scrub skipped: the store kept changing while it was being compacted; nothing was written' in w
			   for w in warnings)


def test_spec_clear_retries_when_the_store_changes_after_its_read(tmp_path, monkeypatch):
	# The record and the marker committed after the first read are not lost
	# silently: the clear re-reads, so the record is cleared too and the new
	# #_defaults_# survives the clear (a stale preamble would have dropped it).
	p = str(tmp_path / 'live.tsvz')
	_touch(p, b'#id\tv\na\t1\n')
	calls = _append_after_loads(monkeypatch, p, [['c', 'during'], ['#_defaults_#', 'NEW']], times=1)
	TSVZ.clearTabularFile(p)
	monkeypatch.undo()
	assert len(calls) == 2
	assert open(p, 'rb').read() == b'#id\tv\n#_defaults_#\tNEW\n'
	assert TSVZ.readTabularFile(p) == {}


def test_spec_clear_skips_when_the_store_keeps_changing(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'busy.tsvz')
	_touch(p, b'a\t1\n')
	calls = _append_after_loads(monkeypatch, p, [['c', 'x']], times=99)
	TSVZ.clearTabularFile(p)
	monkeypatch.undo()
	assert len(calls) == 3
	assert open(p, 'rb').read() == b'a\t1\n' + b'c\tx\n' * 3
	assert any('clear skipped: the store kept changing while it was being cleared; nothing was written' in w
			   for w in _tsvz_warnings(capsys))


def test_tsvzed_spec_clear_reloads_when_the_clear_was_skipped(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'busy.tsvz')
	t = TSVZ.TSVZed(p, append_check_delay=0.002)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	_append_after_loads(monkeypatch, p, [['c', 'x']], times=99)
	t.clear()
	monkeypatch.undo()
	assert _wait_for(lambda: 'a' in t and 'c' in t)  # memory follows the store the clear left alone
	t.close()
	assert TSVZ.readTabularFile(p) == {'a': ['a', '1'], 'c': ['c', 'x']}


# --------------------------------------------------------------------------
# Readers take no lock: a part rewritten in place under a read (spec §19.8)
# --------------------------------------------------------------------------
def _during_reads(monkeypatch, trigger, action, afterLines=0):
	"""Run ``action()`` whenever a read of a spec store reaches the part ``trigger``, or once it has read
	``afterLines`` lines of it. Parts are then read unbuffered, 8 bytes at a time, so what a read takes
	after ``action`` comes from the bytes it left. Returns a list with one entry per read of ``trigger``.
	The look at a part's first lines for a snapshot marker (spec §19.10) is no read of it here."""
	real = TSVZ._iterPartLines
	realStart = TSVZ._specSnapshotStart
	realOpen = open
	reads = []
	probing = []

	def start(*args):
		probing.append(1)
		try:
			return realStart(*args)
		finally:
			probing.pop()

	def lines(info, reporter, label=''):
		if info.path == trigger and not probing:
			reads.append(1)
			if not afterLines:
				action()
		for n, item in enumerate(real(info, reporter, label), 1):
			yield item
			if info.path == trigger and n == afterLines and not probing:
				action()

	def unbuffered(path, mode='r', *args, **kwargs):
		return realOpen(path, mode, 0) if mode == 'rb' else realOpen(path, mode, *args, **kwargs)
	monkeypatch.setattr(TSVZ, '_iterPartLines', lines)
	monkeypatch.setattr(TSVZ, '_specSnapshotStart', start)
	monkeypatch.setattr(TSVZ, 'open', unbuffered, raising=False)
	monkeypatch.setattr(TSVZ, '_CHUNK', 8)
	return reads


def _rewrites(path, contents):
	"""An action that rewrites the part ``path`` in place, as a scrub does, with the next of ``contents``
	while any are left (the list can be emptied to stop it; when another thread's read may be running the action,
	under ``action.lock``, which a rewrite in progress holds: ``with action.lock: del contents[:]``). Give each
	another size than the bytes it replaces: the (inode, size, mtime) stamp cannot tell a same-size rewrite
	within one timestamp tick."""
	lock = threading.RLock()

	def action():
		with lock:
			return contents and TSVZ._specRewriteInPlace(path, contents.pop(0))
	action.lock = lock
	return action


_TORN_EARLIER = 'the parts before the last kept changing while they were read (3 reads); the read may be torn'
_TORN_LAST = 'the last part kept changing other than by appends while it was read (3 reads); the read may be torn'


def test_spec_a_part_rewritten_while_the_store_is_read_is_read_again(tmp_path, monkeypatch, capsys):
	# A multi-part scrub may rewrite an earlier part in place: the first read saw part 0 as it was, then
	# part 1, a view the store never had. It is read again.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'z\t9\nunfinished')
	reads = _during_reads(monkeypatch, p + '.1', _rewrites(p, [b'c\t3\n']))
	assert TSVZ.readTabularFile(p) == {'c': ['c', '3'], 'z': ['z', '9']}
	assert len(reads) == 2
	warnings = _tsvz_warnings(capsys)  # only the read kept reports what it found
	assert len(warnings) == 1 and 'uncommitted bytes' in warnings[0] and 'occurrences' not in warnings[0]
	monkeypatch.undo()
	_during_reads(monkeypatch, p + '.1', _rewrites(p, [b'a\t10\n']))
	store = TSVZ._ServeStore(p)  # the handler's reload reads again too
	assert not store.unreadable and store.data == {'a': ['a', '10'], 'z': ['z', '9']}
	store.close()


def test_spec_verify_reads_a_part_rewritten_under_it_again(tmp_path, monkeypatch):
	p = str(tmp_path / 'v.tsvz')
	_touch(p, b'#_checksum_crc32_#\na\t1\n')
	_touch(p + '.1', ('#_checksum_crc32_#\t' + _crc32(b'b\t22\n') + '\n').encode())
	_during_reads(monkeypatch, p + '.1', _rewrites(p, [b'#_checksum_crc32_#\nb\t22\n']))
	assert _run('verify', p) == (0, '', '')  # not the mismatch the first read computed


def test_spec_a_store_that_keeps_changing_under_its_reads_is_torn_and_nothing_acts_on_it(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'z\t9\n')
	flips = [b'c\t3\n', b'a\t1\nb\t2\n'] * 50
	reads = _during_reads(monkeypatch, p + '.1', _rewrites(p, flips))
	TSVZ.readTabularFile(p)
	assert len(reads) == 3
	assert any(_TORN_EARLIER in w for w in _tsvz_warnings(capsys))
	assert _run('read', p)[0] == 1  # a torn read is an incomplete one
	TSVZ.clearTabularFile(p)  # would append tombstones for the keys one read saw, leaving the others live
	assert any('clear skipped: the store kept changing while it was being cleared; nothing was written' in w
			   for w in _tsvz_warnings(capsys))
	store = TSVZ._ServeStore(p)
	assert store.unreadable
	assert store.pop('z', False, None) is TSVZ._SERVE_PARTIAL
	assert store.popitem(True, False, None) is TSVZ._SERVE_PARTIAL
	assert store.setdefault(['q', '1'], False, None) is TSVZ._SERVE_PARTIAL
	del flips[:]  # the store holds still again
	assert store.read(None) in ([['a', '1'], ['b', '2'], ['z', '9']], [['c', '3'], ['z', '9']])
	assert not store.unreadable
	store.close()
	assert open(p + '.1', 'rb').read() == b'z\t9\n'  # nothing was written


def test_spec_a_part_rewritten_to_its_size_with_its_mtime_put_back_is_read_again(tmp_path):
	# cp -p, rsync --inplace -a: the same size, and the modification time set back; the change time,
	# which no program sets back, still moves.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\n')
	_touch(p + '.1', b'b\t2\n')
	store = TSVZ._ServeStore(p)
	st = os.stat(p)
	time.sleep(0.01)
	with open(p, 'r+b') as f:
		f.write(b'a\t9\n')
	os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
	try:
		assert store.get(['a'], None) == ([['a', '9']], False)
	finally:
		store.close()


def test_spec_a_compressed_snapshot_part_whose_first_member_is_corrupt_is_no_snapshot_part(tmp_path):
	# Spec §19.10.3: a part whose first lines cannot be read is not a snapshot part. The member is
	# larger than a first read, so its lines decode before its check fails.
	import random as _random
	rng = _random.Random(7)
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\n')
	rows = b''.join(b'k%d\t%d\n' % (i, rng.getrandbits(64)) for i in range(20000))
	member = bytearray(gzip.compress(b'#_snapshot_#\n' + rows))
	assert len(member) > 1 << 17
	member[-8] ^= 0xFF  # its CRC
	_touch(p + '.1.gz', bytes(member))
	assert not TSVZ._specIsSnapshotPart(p + '.1.gz', '\t')
	assert 'a' in TSVZ.readTabularFile(p, verbose=False)


def test_spec_a_compressed_snapshot_part_whose_first_member_is_cut_short_is_no_snapshot_part(tmp_path):
	# A part cut short holds no whole state (a crash, or a snapshot still being written).
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\n')
	member = gzip.compress(b'#_snapshot_#\n' + b''.join(b'k%d\t%d\n' % (i, i) for i in range(5000)))
	_touch(p + '.1.gz', member[:len(member) // 3])
	assert not TSVZ._specIsSnapshotPart(p + '.1.gz', '\t')
	assert 'a' in TSVZ.readTabularFile(p, verbose=False)


def test_spec_a_torn_tsvzed_load_whose_reload_fails_is_not_read_again_at_every_check(tmp_path, monkeypatch):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'z\t9\n')
	flips = [b'c\t3\n', b'a\t1\nb\t2\n'] * 50
	_during_reads(monkeypatch, p + '.1', _rewrites(p, flips))
	t = TSVZ.TSVZed(p)
	t.stopAppendThread()
	del flips[:]

	def fail(*args, **kwargs):
		raise OSError(errno.EIO, 'Input/output error')
	monkeypatch.setattr(TSVZ, '_specLoad', fail)
	clock = [time.monotonic()]
	monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])
	try:
		t.checkExternalChanges()
		assert t.deSynced
		t.rewrite()  # reloads, which fails: reported, then tried again only after a while
		t.checkExternalChanges()
		assert not t.deSynced
		monkeypatch.undo()  # the store reads again, and the time has come
		clock[0] += 120
		monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])
		t.checkExternalChanges()
		assert t.deSynced
		t.rewrite()
		assert dict(t) == dict(TSVZ.readTabularFile(p, verbose=False))
		assert not t._specTornWait, 'a load that worked starts the waits over'
	finally:
		t.close()


def test_spec_a_store_with_no_header_line_under_a_torn_read_is_judged_on_the_read_kept(tmp_path, monkeypatch):
	# The first read sees part 0 empty, cut short by a rewrite that then completes.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'')
	_touch(p + '.1', b'b\t2\n')
	_during_reads(monkeypatch, p + '.1', _rewrites(p, [b'#k\tv\na\t1\n']))
	assert sorted(TSVZ.readTabularFile(p, header='k\tv', strict=True, verbose=False)) == ['a', 'b']


def test_spec_a_strict_header_mismatch_read_steady_is_raised_at_once(tmp_path):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#k\tv\n' + b''.join(b'r%d\t%d\n' % (i, i) for i in range(1000)))
	rows = {}
	with pytest.raises(ValueError):
		TSVZ.readTabularFile(p, header='x\ty', strict=True, verbose=False, taskDic=rows)
	assert len(rows) <= 1, 'raised at the header, not after the read'


@pytest.mark.parametrize('damage', ['cut', 'corrupt'])
def test_spec_appends_to_a_compressed_part_with_old_damage_do_not_make_it_read_again(tmp_path, monkeypatch, capsys, damage):
	# Damage from an earlier crash stays in the part: appends after it are appends all the same.
	p = str(tmp_path / 's.tsvz.gz')
	old = gzip.compress(b'a\t1\n' * 50)
	old = old[:len(old) // 2] if damage == 'cut' else old[:20] + b'\xff' * 8 + old[28:]
	_touch(p, old + gzip.compress(b'b\t2\n'))

	def append():
		with open(p, 'ab') as f:
			f.write(gzip.compress(b'c\t3\n'))
	reads = _during_reads(monkeypatch, p, append, afterLines=1)
	TSVZ.readTabularFile(p, verbose=False)
	assert len(reads) == 1
	assert _TORN_LAST not in capsys.readouterr().err


def test_spec_a_torn_tsvzed_load_is_read_again_after_a_commit_too(tmp_path, monkeypatch):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'z\t9\n')
	flips = [b'c\t3\n', b'a\t1\nb\t2\n'] * 50
	_during_reads(monkeypatch, p + '.1', _rewrites(p, flips))
	t = TSVZ.TSVZed(p)
	t.stopAppendThread()  # while the store still changes: whatever the worker read again was torn too
	del flips[:]
	t['q'] = ['q', '7']
	t.commitAppendToFile()
	t.checkExternalChanges()
	try:
		assert t.deSynced, 'the torn view is still read again'
	finally:
		t.close()


def test_spec_tsvzed_reads_a_torn_store_again(tmp_path, monkeypatch, capsys):
	# A TSVZed whose load was torn does not keep that view: its next check reads the store again,
	# though no part it watches changed since.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'z\t9\n')
	flips = [b'c\t3\n', b'a\t1\nb\t2\n'] * 50
	rewrite = _rewrites(p, flips)
	_during_reads(monkeypatch, p + '.1', rewrite)
	t = TSVZ.TSVZed(p)
	# (the writer thread's own check reads the torn store again at once, 5.13: its read may be in the middle of a rewrite;
	# that one is let finish, or the file changes once more after `steady` was read: 24 runs of 300 on 3.6)
	with rewrite.lock:
		del flips[:]  # the store holds still again
	steady = dict(TSVZ.readTabularFile(p, verbose=False))
	deadline = time.monotonic() + 10
	while dict(t) != steady and time.monotonic() < deadline:
		time.sleep(0.05)
	try:
		assert dict(t) == steady
	finally:
		t.close()


def test_spec_tsvzed_sees_an_append_made_after_its_load_read_the_part(tmp_path, monkeypatch):
	# Another writer appends once the load has read the part, before the load is done: the next check
	# reads that row.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\n')
	real = TSVZ._iterPartLines

	def lines(info, reporter, label=''):
		for item in real(info, reporter, label):
			yield item
		monkeypatch.undo()
		TSVZ.appendLinesTabularFile(p, [['b', '2']])
	monkeypatch.setattr(TSVZ, '_iterPartLines', lines)
	t = TSVZ.TSVZed(p, append_check_delay=0.01)
	try:
		assert _wait_for(lambda: 'b' in t)
	finally:
		t.close()


def test_spec_tsvzed_commit_does_not_hide_an_append_made_before_it(tmp_path):
	p = str(tmp_path / 's.tsvz')
	t = _stopped(p)
	t['a'] = ['a', '1']
	TSVZ.appendLinesTabularFile(p, [['ext', 'X']])  # another writer, before this object's commit
	t.commitAppendToFile()
	t.checkExternalChanges()
	assert t.deSynced
	t._specSync()
	assert t['ext'] == ['ext', 'X'] and t['a'] == ['a', '1']


def test_spec_tsvzed_clear_does_not_hide_an_append_made_right_after_it(tmp_path, monkeypatch):
	p = str(tmp_path / 's.tsvz')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	real = TSVZ._specRewriteInPlace

	def rewrite(*args, **kwargs):
		done = real(*args, **kwargs)
		monkeypatch.undo()
		TSVZ.appendLinesTabularFile(p, [['ext', 'X']])  # another writer, right after the clear's rewrite
		return done
	monkeypatch.setattr(TSVZ, '_specRewriteInPlace', rewrite)
	t.clear()
	assert 'a' not in t
	t.checkExternalChanges()
	assert t.deSynced
	t._specSync()
	assert dict(t) == {'ext': ['ext', 'X']}


def test_spec_tsvzed_reload_keeps_what_is_set_and_deleted_during_its_read(tmp_path, monkeypatch):
	p = str(tmp_path / 's.tsvz')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t['b'] = ['b', '1']
	t.commitAppendToFile()
	real = TSVZ._specLoad

	def load(*args, **kwargs):
		result = real(*args, **kwargs)
		t['late'] = ['late', '2']  # another thread, while the reload reads: queued, not yet in the file
		del t['a']
		return result
	monkeypatch.setattr(TSVZ, '_specLoad', load)
	t.reload()
	monkeypatch.undo()
	assert dict(t) == {'b': ['b', '1'], 'late': ['late', '2']}
	t.commitAppendToFile()
	assert TSVZ.readTabularFile(p, header='key\tval') == dict(t)


@pytest.mark.parametrize('name, new', [
	('s.tsvz', b'x\t9\n'),  # shorter: the read ends early, with a and b but not c
	('s.tsvz', b'c\t3\nd\t4\ne\t5\nf\t6\n'),  # longer: the read takes a and b, then e and f
	('s.tsvz.gz', b'x\t9\n'),
	# longer, compressed: the part grows on the same inode, which is no append here
	('s.tsvz.gz', b''.join(b'%c%d\t%d\n' % (97 + i % 26, i, i * 7919) for i in range(60))),
])
def test_spec_a_single_part_rewritten_while_it_is_read_is_read_again(tmp_path, monkeypatch, capsys, name, new):
	# TSVZ's own scrub rewrites a one-part store in place: the part is also the last one.
	p = str(tmp_path / name)
	old = b'a\t1\nb\t2\nc\t3\n'
	_touch(p, gzip.compress(old) if name.endswith('.gz') else old)
	reads = _during_reads(monkeypatch, p, _rewrites(p, [new]), afterLines=1)
	assert list(TSVZ.readTabularFile(p)) == [line.split(b'\t')[0].decode() for line in new.splitlines()]
	assert len(reads) == 2
	assert not _tsvz_warnings(capsys)


@pytest.mark.parametrize('name', ['s.tsvz', 's.tsvz.gz'])
def test_spec_records_appended_while_the_store_is_read_do_not_make_it_read_again(tmp_path, monkeypatch, capsys, name):
	p = str(tmp_path / name)
	old = b'a\t1\nb\t2\n'
	_touch(p, gzip.compress(old) if name.endswith('.gz') else old)
	appends = [[['n', 'new']]]
	reads = _during_reads(monkeypatch, p, lambda: appends and TSVZ.appendLinesTabularFile(p, appends.pop()),
						  afterLines=1)
	assert TSVZ.readTabularFile(p) == {'a': ['a', '1'], 'b': ['b', '2'], 'n': ['n', 'new']}
	assert len(reads) == 1
	assert not _tsvz_warnings(capsys)


def test_spec_a_single_part_rewritten_under_every_read_is_torn_and_scrub_and_clear_refuse(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\nc\t3\n')
	flips = [b'x\t9\n', b'a\t1\nb\t2\nc\t3\n'] * 50
	reads = _during_reads(monkeypatch, p, _rewrites(p, flips), afterLines=1)
	TSVZ.readTabularFile(p)
	assert len(reads) == 3
	assert any(_TORN_LAST in w for w in _tsvz_warnings(capsys))
	TSVZ.scrubTabularFile(p)
	assert any('scrub skipped: the store kept changing while it was being compacted; nothing was written' in w
			   for w in _tsvz_warnings(capsys))
	TSVZ.clearTabularFile(p)
	assert any('clear skipped: the store kept changing while it was being cleared; nothing was written' in w
			   for w in _tsvz_warnings(capsys))


def test_engine_reads_a_torn_store_again_rather_than_follow_it(tmp_path, monkeypatch):
	# Each rewrite lengthens the part, so the last one looks like appends after the torn read's offset:
	# following them would keep the torn view. The next sync reads the store again instead.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t0\nb\t0\n')
	grown = [b''.join(b'%c\t%d\n' % (97 + j, i) for j in range(2 + 2 * i)) for i in (1, 2, 3)]
	_during_reads(monkeypatch, p, _rewrites(p, grown), afterLines=1)
	store = TSVZ._ServeStore(p)
	assert store.unreadable and not grown
	assert store.read(None) == [[chr(97 + j), '3'] for j in range(8)]
	assert not store.unreadable
	store.close()


def test_engine_follows_only_after_the_bytes_its_read_saw(tmp_path, monkeypatch):
	# A rewrite that lands just after the reload's read: the follower compares the bytes that read saw, not
	# the rewritten ones, so it reads the store again instead of adding the new bytes' tail to the old view.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	real = TSVZ._specLoad

	def loadThenRewrite(*args, **kwargs):
		result = real(*args, **kwargs)
		TSVZ._specRewriteInPlace(p, b'c\t3\nd\t4\ne\t5\nf\t6\n')
		return result
	monkeypatch.setattr(TSVZ, '_specLoad', loadThenRewrite)
	store = TSVZ._ServeStore(p)
	monkeypatch.undo()
	assert store.read(None) == [['c', '3'], ['d', '4'], ['e', '5'], ['f', '6']]
	store.close()


def test_lite_spec_and_another_process_append_without_losing_records(tmp_path):
	p = str(tmp_path / 'race.tsvz')
	_touch(p, b'seed\tx\n')
	go = str(tmp_path / 'go')
	n = 200
	code = ('import os, sys, time\nsys.path.insert(0, {!r})\nimport TSVZ\n'
			'deadline = time.monotonic() + 20\n'
			'while not os.path.exists({!r}) and time.monotonic() < deadline:\n\tpass\n'
			'for i in range({}):\n\tTSVZ.appendLinesTabularFile({!r}, [["H%d" % i, "v" * 50]])\n').format(HERE, go, n, p)
	helper = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
	written = 0
	try:
		lite = TSVZ.TSVZedLite(p, strict=False)
		_touch(go)  # both writers start now
		# Keep writing for as long as the helper does, so the two writers overlap.
		while written < n or (helper.poll() is None and written < 100000):
			lite['L%d' % written] = ['L%d' % written, 'v' * 50]
			written += 1
		lite.close()
	finally:
		helper.wait()
	data = TSVZ.readTabularFile(p, strict=False)
	missing = [key for key in ['H%d' % i for i in range(n)] + ['L%d' % i for i in range(written)] if key not in data]
	assert not missing, (len(missing), missing[:10])


def test_tsvzed_spec_set_defaults_is_persisted(tmp_path):
	p = str(tmp_path / 'sd.tsvz')
	t = TSVZ.TSVZed(p, header='id\tname\tscore')
	t.setDefaults(['#_defaults_#', 'NONAME', '0'])
	t['k'] = ['k', 'alice']
	t['j'] = ['j', '', '']
	memory = (t['k'], t['j'], list(t.defaults))
	t.close()
	assert memory == (['k', 'alice', '0'], ['j', 'NONAME', '0'], ['#_defaults_#', 'NONAME', '0'])
	assert open(p, 'rb').read() == b'#id\tname\tscore\n#_defaults_#\tNONAME\t0\nk\talice\nj\tNONAME\t0\n'
	t = TSVZ.TSVZed(p, header='id\tname\tscore')
	assert (t['k'], t['j'], list(t.defaults)) == memory
	t.setDefaults(None)  # a reset is written as a lone marker
	assert t.defaults == ['#_defaults_#'] and t['z'] == ['z', '', '']
	t.close()
	t = TSVZ.TSVZed(p, header='id\tname\tscore')
	assert t.defaults == ['#_defaults_#'] and t['k'] == ['k', 'alice', '0']
	t.close()


def test_lite_spec_set_defaults_is_persisted(tmp_path):
	p = str(tmp_path / 'sd.tsvz')
	lite = TSVZ.TSVZedLite(p, header='id\tname\tscore', strict=False)
	lite.setDefaults(['NONAME', '0'])
	lite['k'] = ['k', 'alice']
	lite['j'] = ['j', '', '']
	memory = (lite['k'], lite['j'], list(lite.defaults))
	lite.close()
	assert memory == (['k', 'alice', '0'], ['j', 'NONAME', '0'], ['#_defaults_#', 'NONAME', '0'])
	lite = TSVZ.TSVZedLite(p, header='id\tname\tscore', strict=False)
	assert (lite['k'], lite['j'], list(lite.defaults)) == memory
	lite.close()
	assert open(p, 'rb').read() == b'#id\tname\tscore\n#_defaults_#\tNONAME\t0\nk\talice\nj\tNONAME\t0\n'


def test_set_defaults_during_construction_is_not_written(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'#_defaults_#\tF\na\t1\n')
	t = TSVZ.TSVZed(p, defaults=['X'])  # the file's own #_defaults_# overrides the constructor's
	t.close()
	lite = TSVZ.TSVZedLite(p, defaults=['Y'], strict=False)
	lite.close()
	assert open(p, 'rb').read() == b'#_defaults_#\tF\na\t1\n'


def test_spec_clear_refuses_a_part_path(tmp_path, capsys):
	base = str(tmp_path / 'm.tsvz')
	_touch(base, b'k\tv1\n')
	_touch(base + '.1', b'k\tv2\n')
	_touch(base + '.rotated', b'k\tv0\n')
	TSVZ.clearTabularFile(base + '.1')
	TSVZ.clearTabularFile(base + '.rotated')
	TSVZ.clearTabularFile(base + '.5')  # a part that does not exist is not created
	assert open(base + '.1', 'rb').read() == b'k\tv2\n' and open(base + '.rotated', 'rb').read() == b'k\tv0\n'
	assert not os.path.exists(base + '.5')
	assert TSVZ.readTabularFile(base) == {'k': ['k', 'v2']}
	warnings = [w for w in _tsvz_warnings(capsys) if base in w]
	assert len(warnings) == 3
	assert all('clear skipped: ' in w and 'names one part of a multi-part store; clear the store path instead; nothing was written' in w
			   for w in warnings)


def test_spec_version_marker_with_too_many_digits_does_not_crash(tmp_path, capsys):
	p = str(tmp_path / 'v.tsvz')
	_touch(p, b'#_version_#\t' + b'1' * 5000 + b'\nk\tv\n')
	assert TSVZ.readTabularFile(p) == {'k': ['k', 'v']}
	_, state, reporter = _process(['#_version_#\t' + '1' * 5000])
	reporter.flush()
	warnings = [w for w in _tsvz_warnings(capsys) if w.startswith(('TSVZ warning: t:', 'TSVZ warning: ' + p))]
	# On every Python, int()'s digit limit (3.11+) included: a version above every implemented one.
	assert state.newestVersion > TSVZ.MAX_SPEC_VERSION
	assert len(warnings) == 2 and all('declares spec version' in w for w in warnings)
	assert all(len(w) < 300 for w in warnings)  # the value is shortened, not printed whole


def test_spec_integer_marker_values_are_digits_only_with_no_trailing_newline(tmp_path, capsys):
	# '<LF>' decodes to a newline, which is not a digit (spec §12.4.1): the marker is ignored, never a crash.
	for value in ('0<LF>', '2<LF>'):
		_, state, reporter = _process(['#_version_#\t' + value])
		assert state.newestVersion == 1, value
		assert reporter.has('bad-marker'), value
	_, state, reporter = _process(['#_member_size_#\t5<LF>'])
	assert state.memberSize == TSVZ._DEFAULT_MEMBER_SIZE and reporter.has('bad-marker')
	p = str(tmp_path / 'z.tsvz')
	_touch(p, b'#_version_#\t0<LF>\na\t1\na\t2\n')
	assert TSVZ.readTabularFile(p) == {'a': ['a', '2']}
	assert _run('scrub', p)[0] == 0 and open(p, 'rb').read() == b'#_version_#\t1\na\t2\n'


def test_spec_backup_never_overwrites_a_backup(tmp_path, monkeypatch, capsys):
	g = str(tmp_path / 'g.tsvz.gz')
	monkeypatch.setattr(TSVZ.time, 'strftime', lambda *args: '20261008T120000')
	synced = []
	realFsync = os.fsync
	me = threading.current_thread()

	def fsync(fd):
		if threading.current_thread() is me:  # not a worker left over from another test
			synced.append(os.fstat(fd).st_ino)
		return realFsync(fd)
	monkeypatch.setattr(TSVZ.os, 'fsync', fsync)
	first = gzip.compress(b'a\t1\n') + GZ_CORRUPT
	second = gzip.compress(b'c\t3\n') + GZ_CORRUPT
	for damaged in (first, second):
		_touch(g, damaged)
		reporter = TSVZ._Reporter(g)
		TSVZ._specBackupPart(g, reporter)
		reporter.flush()
	monkeypatch.undo()
	backup = g + '.damaged-20261008T120000'
	assert open(backup, 'rb').read() == first and open(backup + '.1', 'rb').read() == second
	directory = os.stat(str(tmp_path)).st_ino  # the new name is durable too
	assert synced == [os.stat(backup).st_ino, directory, os.stat(backup + '.1').st_ino, directory]
	warnings = [w for w in _tsvz_warnings(capsys) if g in w]
	assert len(warnings) == 2 and warnings[0].endswith(backup) and warnings[1].endswith(backup + '.1')

def test_lite_spec_write_locks_and_unlocks_at_raw_offset_zero(tmp_path, monkeypatch):
	# msvcrt.locking locks from the raw fd position, so the lock and the unlock in
	# TSVZedLite._specWrite must both start at raw offset 0, even after a read has
	# filled the buffered file object's read buffer from offset 0.
	p = str(tmp_path / 'w.tsvz')
	_touch(p, b'k0\t' + b'v' * 200 + b'\nk1\tx\n')
	positions = []
	real_lock, real_unlock = TSVZ._lockFile, TSVZ._unlockFile

	def lock(f, *args, **kwargs):
		positions.append(('lock', os.lseek(f.fileno(), 0, os.SEEK_CUR)))
		return real_lock(f, *args, **kwargs)

	def unlock(f):
		positions.append(('unlock', os.lseek(f.fileno(), 0, os.SEEK_CUR)))
		real_unlock(f)
	monkeypatch.setattr(TSVZ, '_lockFile', lock)
	monkeypatch.setattr(TSVZ, '_unlockFile', unlock)
	lite = TSVZ.TSVZedLite(p, strict=False)
	assert lite['k0'][0] == 'k0'
	lite['k2'] = ['k2', 'y']
	lite.close()
	assert positions == [('lock', 0), ('unlock', 0)]


# ==========================================================================
# CLI (spec §20): parser, logger, writers
# ==========================================================================
def test_cli_parse_canonical_and_file_first_forms():
	P = TSVZ._cliParseArgs
	a = P(['get', 'data.tsvz', 'alice', 'bob'])
	assert (a.operation, a.store, a.args) == ('get', 'data.tsvz', ['alice', 'bob'])
	a = P(['data.tsvz', 'append', 'k', 'v'])
	assert (a.operation, a.store, a.args) == ('append', 'data.tsvz', ['k', 'v'])
	a = P(['data.tsvz'])
	assert (a.operation, a.store, a.args) == ('read', 'data.tsvz', [])
	a = P(['read', './read'])
	assert (a.operation, a.store) == ('read', './read')
	a = P(['./read'])
	assert (a.operation, a.store) == ('read', './read')
	a = P(['set', 'my store.tsvz', 'k', 'v'])
	assert (a.operation, a.store, a.args) == ('set', 'my store.tsvz', ['k', 'v'])


def test_cli_parse_options_anywhere_and_double_dash():
	P = TSVZ._cliParseArgs
	a = P(['-q', 'set', '--format', 'records', 'd.tsvz', 'k', '-v', 'v1', '--x-header=id\\tv'])
	assert a.quiet and a.verbose and a.format == 'records' and a.header == 'id\\tv'
	assert (a.operation, a.store, a.args) == ('set', 'd.tsvz', ['k', 'v1'])
	a = P(['set', 'd.tsvz', 'k', '-5', '-.5', '-'])
	assert a.args == ['k', '-5', '-.5', '-']
	a = P(['set', 'd.tsvz', '--', 'k', '-v', '--format'])
	assert a.args == ['k', '-v', '--format'] and not a.verbose and a.format is None
	assert P(['-dcomma', 'read', 'd.csv']).delimiter == 'comma'
	assert P(['read', 'd.csv', '--delimiter', '|']).delimiter == '|'
	a = P(['-qv', 'read', 'd.tsvz'])
	assert a.quiet and a.verbose
	assert P(['set', 'd.tsvz', '-']).args == ['-']
	assert P(['set', 'd.tsvz', 'k', '']).args == ['k', '']


def test_cli_parse_legacy_aliases():
	P = TSVZ._cliParseArgs
	a = P(['d.tsv', '-c', 'id\\tv', '-s', 'append', 'k', 'v', '--defaults', 'NA'])
	assert a.header == 'id\\tv' and a.strict is True and a.defaults == 'NA'
	assert P(['d.tsv', '-s', '-f', 'read']).strict is False
	assert P(['d.tsv', '--x-strict', 'read']).strict is True
	assert P(['-cid', 'read', 'd.tsv']).header == 'id'


def test_cli_parse_usage_errors():
	P = TSVZ._cliParseArgs
	bad = ([], ['read'], ['frob', 'd.tsvz'], ['d.tsvz', 'frob'], ['read', 'd.tsvz', 'extra'],
		   ['get', 'd.tsvz'], ['set', 'd.tsvz'], ['delete', 'd.tsvz'], ['--bogus', 'read', 'd.tsvz'],
		   ['x-export', 'd.tsvz'], ['read', 'd.tsvz', '--x-bogus'], ['read', 'd.tsvz', '--format', 'json'],
		   ['read', 'd.tsvz', '--format'], ['read', 'd.tsvz', '--quiet=yes'], ['set', 'd.tsvz', '', 'v'],
		   ['get', 'd.tsvz', 'a', ''], ['delete', 'd.tsvz', ''])
	for argv in bad:
		with pytest.raises(TSVZ._CliUsageError):
			P(argv)
	assert P(['-h']).help and P(['read', '--version']).version


def test_cli_logger_and_writers():
	err = io.StringIO()
	log = TSVZ._CliLogger(err)
	log.teelog('w', 'warning')
	log.teelog('i', callerStackDepth=3)
	assert err.getvalue() == 'w\ni\n'
	err = io.StringIO()
	log = TSVZ._CliLogger(err, quiet=True)
	log.teelog('w', 'warning')
	log.teelog('e', 'error')
	log.teelog('i')
	assert err.getvalue() == 'e\n'
	args = TSVZ._CliArgs()
	out = io.StringIO()
	TSVZ._cliEmitRows([['#k', 'a<b', 'x\ty']], args, out, True, '\t')
	assert out.getvalue() == '<#>k\ta<lt>b\tx<sep>y\n'
	out = io.StringIO()
	TSVZ._cliEmitRows([['k', '<sep>']], args, out, False, '\t')
	assert out.getvalue() == 'k\t</sep/>\n'
	out = io.StringIO()
	TSVZ._cliEmitFields([['0', '', 'a\tb.tsvz', 'active']], ['index', 'ordinal', 'path', 'flags'], args, out)
	assert out.getvalue() == '0\t\ta<sep>b.tsvz\tactive\n'
	args.format = 'table'
	out = io.StringIO()
	TSVZ._cliEmitRows([['k', 'v']], args, out, True, '\t')
	assert out.getvalue() == 'k | v\n\n'  # a store row is not a header
	assert TSVZ._cliFormat(TSVZ._CliArgs(), io.StringIO()) == 'records'


# ==========================================================================
# CLI (spec §20): operations
# ==========================================================================
def _run(*argv, stdin=''):
	"""Run the CLI in-process; return (exit status, stdout, stderr)."""
	out, err = io.StringIO(), io.StringIO()
	status = TSVZ._cliMain(list(argv), stdin=io.StringIO(stdin), stdout=out, stderr=err)
	return status, out.getvalue(), err.getvalue()


def test_cli_read_and_get_a_spec_store(tmp_path):
	p = str(tmp_path / 'g.tsvz')
	_touch(p, b'#_defaults_#\t\tNA\nalice\tAlice\t30\nbob\tBob\n<#>tag\ta<sep>b\n')
	assert _run('read', p) == (0, 'alice\tAlice\t30\nbob\tBob\tNA\n<#>tag\ta<sep>b\tNA\n', '')
	assert _run(p) == _run('read', p)  # file-first form; read is the default
	assert _run('get', p, 'bob', 'alice  ', '#tag') == (0, 'bob\tBob\tNA\nalice\tAlice\t30\n<#>tag\ta<sep>b\tNA\n', '')
	# Spec §14.5: a missing key prints the key and the active defaults; exit 3.
	assert _run('get', p, 'carol', 'alice') == (3, 'carol\t\tNA\nalice\tAlice\t30\n', '')
	with open(p, 'ab') as f:
		f.write(b'#_return_defaults_when_missing_#\tfalse\n')
	assert _run('get', p, 'carol') == (3, '', '')
	q = str(tmp_path / 'd.tsvz')
	_touch(q, b'a\tx\n')
	assert _run('read', q, '--x-defaults', 'key\\tD1\\tD2') == (0, 'a\tx\tD2\n', '')
	assert _run('read', q, '--defaults', 'key\\tD1\\tD2') == (0, 'a\tx\tD2\n', '')


def test_cli_read_and_get_a_loose_file_and_missing_stores(tmp_path):
	q = str(tmp_path / 'g.csv')
	_touch(q, b'alice,Alice,30\nbob,B<sep>ob,\n')
	assert _run('read', q) == (0, 'alice,Alice,30\nbob,B<sep>ob,\n', '')
	assert _run('get', q, 'bob ', 'nobody') == (3, 'bob,B<sep>ob,\n', '')
	for argv in (['read', 'none.tsvz'], ['get', 'none.tsvz', 'k'], ['scrub', 'none.tsvz'],
				 ['read', 'none.tsv'], ['get', 'none.tsv', 'k'], ['scrub', 'none.tsv']):
		argv[1] = str(tmp_path / argv[1])
		status, out, err = _run(*argv)
		assert (status, out) == (1, '') and 'no such store' in err
	assert sorted(os.listdir(str(tmp_path))) == ['g.csv']


def test_cli_set_append_and_delete(tmp_path):
	p = str(tmp_path / 's.tsvz')
	for argv in (['set', p, 'alice', 'Alice', '30'], ['append', p, 'bob', ''], ['set', p, '#_defaults_#', '', 'NA'],
				 ['set', p, '#tag', 'a\tb', 'x<y'], ['set', p, 'carol', '-5'], ['set', p, 'dave'],
				 ['delete', p, 'alice', 'nobody']):
		status, out, _ = _run(*argv)
		assert (status, out) == (0, '')
	assert open(p, 'rb').read() == (b'alice\tAlice\t30\nbob\t\n#_defaults_#\t\tNA\n<#>tag\ta<sep>b\tx<lt>y\n'
									b'carol\t-5\ndave\nalice\nnobody\n')
	assert _run('read', p) == (0, 'bob\t\t\n<#>tag\ta<sep>b\tx<lt>y\ncarol\t-5\tNA\n', '')
	fresh = str(tmp_path / 'fresh.tsvz')
	assert _run('delete', fresh, 'k')[0] == 0  # delete creates a missing store (spec §20.2.2)
	assert open(fresh, 'rb').read() == b'k\n'
	q = str(tmp_path / 's.tsv')
	assert _run(q, 'append', 'k', 'v', '-c', 'id\\tval')[0] == 0  # 3.39 file-first form and -c
	assert _run(q, 'delete', 'k', '-c', 'id\\tval')[0] == 0
	assert open(q, 'rb').read() == b'id\tval\nk\tv\nk\t\n'


def test_cli_store_paths_and_values_that_look_like_options(tmp_path, monkeypatch):
	"""Review focus 2 and 3: values after '--', paths with spaces, a store named like an operation."""
	monkeypatch.chdir(str(tmp_path))
	assert _run('set', 'my store.tsvz', 'k', 'v')[0] == 0
	assert _run('set', 'my store.tsvz', '--', 'e', '-v', '--x')[0] == 0
	assert _run('read', 'my store.tsvz') == (0, 'k\tv\ne\t-v\t--x\n', '')
	assert _run('set', './read', 'k', 'v')[0] == 0
	# [:2]: 3.39 warns on stderr that the name does not end with .tsv
	assert _run('./read')[:2] == (0, 'k\tv\n')
	assert _run('read', './read')[:2] == (0, 'k\tv\n')


def test_cli_clear_and_scrub(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'#id\tval\n#_strip_trailing_whites_#\tfalse\na\t1\nb\t2\na\n')
	assert _run('scrub', p) == (0, '', '')
	assert open(p, 'rb').read() == b'#id\tval\n#_version_#\t1\n#_strip_trailing_whites_#\tfalse\nb\t2\n'
	assert _run('clear', p) == (0, '', '')
	assert open(p, 'rb').read() == b'#id\tval\n#_strip_trailing_whites_#\tfalse\n'
	fresh = str(tmp_path / 'fresh.tsvz')
	assert _run('clear', fresh)[0] == 0 and open(fresh, 'rb').read() == b''
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'a\t1\n')
	_touch(m + '.1', b'b\t2\n')
	status, out, err = _run('scrub', m)  # 4.1 refuses to compact a multi-part store
	assert (status, out) == (1, '') and 'scrub skipped' in err and 'scrub refused' in err
	assert open(m, 'rb').read() == b'a\t1\n' and open(m + '.1', 'rb').read() == b'b\t2\n'
	assert _run('-q', 'scrub', m) == (1, '', 'tsvz: {}: scrub refused; nothing was written\n'.format(m))
	status, _, err = _run('clear', m + '.1')  # one part of a multi-part store
	assert status == 1 and 'clear skipped' in err
	assert _run('clear', m)[0] == 0  # multi-part: a tombstone for every live key, appended
	assert open(m + '.1', 'rb').read() == b'b\t2\na\nb\n'


def test_cli_usage_errors_help_and_version(tmp_path):
	p = str(tmp_path / 'u.tsvz')
	for argv in (['frob', p], ['x-export', p], ['read', p, '--x-bogus'], ['--format', 'json', 'read', p],
				 ['get', p], ['set', p, '', 'v']):
		r = _cli(*argv)
		assert (r.returncode, r.stdout) == (2, '') and 'usage: tsvz' in r.stderr
	assert not os.path.exists(p)
	r = _cli('-h')
	assert (r.returncode, r.stderr) == (0, '') and r.stdout.startswith('usage: tsvz')
	r = _cli('read', p, '--version')
	assert r.returncode == 0 and TSVZ.version in r.stdout


def test_cli_streams_and_verbosity(tmp_path):
	p = str(tmp_path / 'o.tsvz')
	r = _cli('set', p, 'k', 'v')
	assert (r.returncode, r.stdout) == (0, '') and 'Created' in r.stderr
	r = _cli('-q', 'set', p, 'j', 'w')
	assert (r.returncode, r.stdout, r.stderr) == (0, '', '')
	r = _cli('-v', 'set', p, 'i', 'x')
	assert (r.returncode, r.stdout) == (0, '') and 'Appended 1 lines' in r.stderr
	with open(p, 'ab') as f:
		f.write(b'torn')
	r = _cli('read', p)
	assert (r.returncode, r.stdout) == (0, 'k\tv\nj\tw\ni\tx\n') and 'TSVZ warning' in r.stderr and 'torn' in r.stderr
	r = _cli('-q', 'read', p)
	assert (r.returncode, r.stdout, r.stderr) == (0, 'k\tv\nj\tw\ni\tx\n', '')
	status, out, err = _run('read', p, '-d', 'comma')  # in-process: the warning text is not ASCII
	assert (status, out) == (0, 'k\tv\nj\tw\ni\tx\n') and 'conflicts with the file extension' in err


def test_cli_output_into_a_closed_pipe(tmp_path):
	"""Review focus 5: a reader that closes the pipe early gets no traceback; the status is 1."""
	p = str(tmp_path / 'big.tsvz')
	_touch(p, b''.join(b'k%d\tv%d\n' % (i, i) for i in range(200000)))
	proc = subprocess.Popen([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'read', p],
							stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	first = proc.stdout.readline()
	proc.stdout.close()
	err = proc.stderr.read()
	proc.wait()
	assert first == b'k0\tv0\n'
	assert proc.returncode == 1 and b'Traceback' not in err and b'Exception ignored' not in err


def test_cli_table_prints_rows_not_a_header(tmp_path):
	"""--format table never draws a store row as a header, and no row loses columns.

	Only ``read`` of a loose file keeps 3.39's table, whose first row is the file's header line.
	"""
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'alice\tAlice\t30\nbob\tBob\t25\tx\n')
	assert _run('get', p, 'alice', '--format', 'table') == (0, 'alice | Alice | 30\n\n', '')
	assert _run('read', p, '--format', 'table') == (0, 'alice | Alice | 30 |  \nbob   | Bob   | 25 | x\n\n', '')
	assert _run('keys', p, '--format', 'table') == (0, 'alice\nbob  \n\n', '')
	q = str(tmp_path / 't.tsv')
	_touch(q, b'id\tname\nalice\tAlice\n')
	assert _run('read', q, '--format', 'table') == (0, 'id    | name \n------+------\nalice | Alice\n\n', '')
	assert _run('get', q, 'alice', '--format', 'table') == (0, 'alice | Alice\n\n', '')


def test_cli_table_shows_control_characters_as_escapes(tmp_path):
	"""A table cell never moves the cursor or styles the terminal: control characters print as escapes."""
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'k\tx<CR>y<LF>z<sep>w\t\x1b[31mred\x07\n')
	row = 'k | x\\ry\\nz\\tw | \\x1b[31mred\\x07\n\n'
	assert _run('read', p, '--format', 'table') == (0, row, '')
	assert _run('get', p, 'k', '--format', 'table') == (0, row, '')


@pytest.mark.skipif(os.name != 'posix', reason='needs a control character in a file name')
def test_cli_parts_table_shows_control_characters_in_paths_as_escapes(tmp_path, monkeypatch):
	monkeypatch.chdir(tmp_path)  # (a short path: the table cuts one past the terminal's width, as a long temp directory is)
	d = tmp_path / 'a\rb'
	d.mkdir()
	p = os.path.join('a\rb', 'c.tsvz')
	_touch(p, b'k\tv\n')
	status, out, _ = _run('parts', p, '--format', 'table')
	assert status == 0 and '\r' not in out and 'a\\rb' in out


def test_cli_table_shows_bidi_and_line_separator_characters_as_escapes(tmp_path):
	"""U+202E and its kin would reorder the rest of the line on a bidi terminal; U+2028/9 can break it."""
	p = str(tmp_path / 'b.tsvz')
	_touch(p, 'k\t\u202eabc\u2066d\u2028e\u200f\n'.encode('utf-8'))
	assert _run('read', p, '--format', 'table') == (0, 'k | \\u202eabc\\u2066d\\u2028e\\u200f\n\n', '')


def test_pretty_format_table_without_a_header():
	assert TSVZ.pretty_format_table([['a', 'bb'], ['ccc', 'd']], header=False, full=True) == 'a   | bb\nccc | d \n'


def test_pretty_format_table_without_a_header_drops_dict_keys():
	assert TSVZ.pretty_format_table([{'k': 'a', 'v': '1'}], header=False, full=True) == 'a | 1\n'
	assert TSVZ.pretty_format_table({'a': {'v': '1'}}, header=False, full=True) == 'a | 1\n'


def test_pretty_format_table_with_a_header_drops_dict_keys():
	assert TSVZ.pretty_format_table([{'a': 1, 'b': 2}], header=['A', 'B'], full=True) == 'A | B\n--+--\n1 | 2\n'


def test_pretty_format_table_pads_wide_characters_by_display_width():
	# East Asian wide characters take two terminal columns, a combining mark none.
	table = TSVZ.pretty_format_table([['name', 'v'], ['中文', '1'], ['abcd', '2'], ['é', '3']], full=True)
	assert table == 'name | v\n-----+--\n中文 | 1\nabcd | 2\né    | 3\n'


def test_pretty_format_table_truncates_wide_characters_to_the_terminal(monkeypatch):
	monkeypatch.setattr(TSVZ, 'get_terminal_size', lambda: (12, 24))
	table = TSVZ.pretty_format_table([['k', 'v'], ['a', '中文中文中文']])
	assert table == 'k|v         \n-+----------\na|中文中文..\n'


def test_pretty_format_table_pads_colored_cells_by_visible_width():
	table = TSVZ.pretty_format_table([['k', 'v'], ['\x1b[31mred\x1b[0m', '1'], ['plain', '2']], full=True)
	assert table == 'k     | v\n------+--\n\x1b[31mred\x1b[0m   | 1\nplain | 2\n'


@pytest.mark.skipif(os.name != 'posix', reason='needs a pseudo-terminal')
def test_cli_prints_a_table_on_a_terminal(tmp_path):
	"""Spec §20.4.3: without --format, a terminal gets the table and a pipe gets records."""
	import pty
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'alice\tAlice\t30\n')
	master, slave = pty.openpty()
	try:
		proc = subprocess.Popen([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'read', p],
								stdout=slave, stderr=subprocess.DEVNULL)
		os.close(slave)
		out = b''
		while True:
			try:
				chunk = os.read(master, 4096)
			except OSError:  # EIO: the child closed the terminal
				break
			if not chunk:
				break
			out += chunk
		proc.wait()
	finally:
		os.close(master)
	assert proc.returncode == 0
	assert b'Alice' in out and b'|' in out and b'\t' not in out
	assert _cli('read', p).stdout == 'alice\tAlice\t30\n'


@pytest.mark.skipif(os.name != 'posix', reason='needs a pseudo-terminal')
def test_get_terminal_size_reads_columns_from_stdin_when_stdout_is_piped():
	"""`tsvz read --format table f | less` on a 200x40 terminal: os.get_terminal_size() fails on the
	pipe, so the TIOCGWINSZ fallback reads stdin, whose winsize struct holds the rows before the columns."""
	import fcntl
	import pty
	import struct
	import termios
	master, slave = pty.openpty()
	try:
		fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 200, 0, 0))
		out = subprocess.run([sys.executable, '-c', 'import TSVZ; print(*TSVZ.get_terminal_size()[:2])'],
							 stdin=slave, stdout=subprocess.PIPE, cwd=HERE, universal_newlines=True, check=True).stdout
	finally:
		os.close(slave)
		os.close(master)
	assert out.split() == ['200', '40']


@pytest.mark.skipif(os.name != 'posix', reason='POSIX locales')
def test_cli_non_ascii_under_the_c_locale(tmp_path):
	"""Review focus 1: UTF-8 arguments, files and output survive LANG=C (ASCII argv and stdio on Python 3.6).

	PYTHONUTF8=0 and PYTHONCOERCECLOCALE=0 give Python 3.7+ the 3.6 behaviour.
	"""
	env = dict(os.environ, LANG='C', LC_ALL='C', PYTHONUTF8='0', PYTHONCOERCECLOCALE='0')
	env.pop('PYTHONIOENCODING', None)
	p = str(tmp_path / 'u.tsvz')

	def run(*args):
		argv = [sys.executable, os.path.join(HERE, 'TSVZ.py')] + [a.encode('utf-8') for a in args]
		return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
	r = run('set', p, 'é', '中', '\U0001F600')
	assert r.returncode == 0 and b'Traceback' not in r.stderr
	assert open(p, 'rb').read() == 'é\t中\t\U0001F600\n'.encode('utf-8')
	r = run('get', p, 'é')
	assert (r.returncode, r.stdout) == (0, 'é\t中\t\U0001F600\n'.encode('utf-8'))
	r = run('read', p, '--format', 'table')
	assert r.returncode == 0 and '中'.encode('utf-8') in r.stdout and b'Traceback' not in r.stderr


# ==========================================================================
# CLI (spec §20.3): bulk input
# ==========================================================================
def test_cli_bulk_set_and_delete(tmp_path):
	p = str(tmp_path / 'b.tsvz')
	data = ('# a comment\n'
			'\n'
			'alice\tAlice\t30\n'
			'<#>_x_#\tdata, not a marker\n'
			'#_defaults_#\t\tNA\n'
			'bob\n'
			'carol\ta<sep>b\tx<lt>y\n'
			'\tno key\n'
			'dave\tunterminated')
	status, out, err = _run('set', p, '-', stdin=data)
	assert (status, out) == (0, '')
	assert open(p, 'rb').read() == (b'alice\tAlice\t30\n<#>_x_#\tdata, not a marker\n#_defaults_#\t\tNA\nbob\n'
									b'carol\ta<sep>b\tx<lt>y\n')
	assert 'unterminated' in err and 'empty key' in err
	status, out, err = _run('delete', p, '-', stdin='alice\tignored\n# comment\n<#>_x_#\n#_defaults_#\n')
	assert (status, out, err) == (0, '', '')
	assert open(p, 'rb').read().endswith(b'carol\ta<sep>b\tx<lt>y\nalice\n<#>_x_#\n#_defaults_#\n')
	assert _run('read', p) == (0, 'carol\ta<sep>b\tx<lt>y\n', '')
	q = str(tmp_path / 'b.csv')
	assert _run('set', q, '-', stdin='k,a<sep>b\n# c\nj,x\n')[0] == 0
	assert open(q, 'rb').read() == b'\nk,a<sep>b\nj,x\n'  # 3.39 starts a header-less file with '\n'
	assert _run('delete', q, '-', stdin='k,whatever\n')[0] == 0
	assert _run('read', q) == (0, 'j,x\n', '')
	fresh = str(tmp_path / 'fresh.tsvz')
	assert _run('set', fresh, '-', stdin='')[0] == 0 and open(fresh, 'rb').read() == b''


def test_cli_bulk_set_is_one_batch(tmp_path, monkeypatch):
	"""Review focus 4: 10 000 records on stdin reach the store in one append (spec §18.2, §20.3)."""
	p = str(tmp_path / 'big.tsvz')
	payloads = []
	real = TSVZ._specAppendPayload

	def spy(path, payload, reporter, **kwargs):
		payloads.append(payload)
		return real(path, payload, reporter, **kwargs)
	monkeypatch.setattr(TSVZ, '_specAppendPayload', spy)
	data = ''.join('k{}\tv{}\n'.format(i, i) for i in range(10000))
	assert _run('set', p, '-', stdin=data)[0] == 0
	assert len(payloads) == 1 and payloads[0] == data.encode()
	assert open(p, 'rb').read() == data.encode()
	assert _run('delete', p, '-', stdin=data)[0] == 0
	assert len(payloads) == 2 and _run('read', p) == (0, '', '')


@pytest.mark.parametrize('ext', ['tsvz', 'csvz', 'nsvz', 'psvz'])
def test_cli_read_piped_into_set_copies_the_store(tmp_path, ext):
	"""Spec §20.3.2: `tsvz read A | tsvz set B -` copies every live row of a same-variant store."""
	src = str(tmp_path / ('a.' + ext))
	dst = str(tmp_path / ('b.' + ext))
	rows = [['alice', 'A, l|i\tce', '30'], ['#hash', '<sep>', 'multi\nline'], ['k', '', 'x<y'],
			['nul', 'a\0b', 'é 中 \U0001F600'], ['#_x_#', 'a key, not a marker', '']]
	TSVZ.appendLinesTabularFile(src, rows[:4], createIfNotExist=True)
	with open(src, 'ab') as f:  # a '#_x_#' data key can only be written in its encoded form
		f.write(TSVZ._specFormatRecord(rows[4], TSVZ._EXTENSION_DELIMITERS[ext]).encode('utf-8') + b'\n')
	status, out, _ = _run('read', src)
	assert status == 0
	assert _run('set', dst, '-', stdin=out)[0] == 0
	expected = list(TSVZ.readTabularFile(src, verifyHeader=False).items())
	assert '#_x_#' in dict(expected)
	assert list(TSVZ.readTabularFile(dst, verifyHeader=False).items()) == expected


# ==========================================================================
# CLI (spec §20.2): verify and parts
# ==========================================================================
def _crc32(data):
	return '%08x' % (zlib.crc32(data) & 0xffffffff)


def test_cli_verify(tmp_path):
	p = str(tmp_path / 'v.tsvz')
	_touch(p, ('#_checksum_crc32_#\na\t1\nb\t2\n#_checksum_crc32_#\t' + _crc32(b'a\t1\nb\t2\n') + '\n'
			   'c\t3\n#_checksum_crc32_#\tdeadbeef\n').encode())
	assert _run('verify', p) == (4, '{}\t6\tcrc32\tdeadbeef\t{}\n'.format(p, _crc32(b'c\t3\n')), '')
	status, out, _ = _run('verify', p, '--format', 'table')
	assert status == 4 and 'expected' in out and 'deadbeef' in out
	m = str(tmp_path / 'm.tsvz')  # a digest runs across parts (spec §17.4); lines count per part
	_touch(m, b'#_checksum_crc32_#\na\t1\n')
	_touch(m + '.1', b'b\t2\n#_checksum_crc32_#\t00000000\n')
	assert _run('verify', m) == (4, '{}.1\t2\tcrc32\t00000000\t{}\n'.format(m, _crc32(b'a\t1\nb\t2\n')), '')
	clean = str(tmp_path / 'clean.tsvz')
	_touch(clean, ('#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t' + _crc32(b'a\t1\n') + '\n').encode())
	assert _run('verify', clean) == (0, '', '')
	plain = str(tmp_path / 'plain.tsvz')
	_touch(plain, b'a\t1\n')
	assert _run('verify', plain) == (0, '', '')  # no markers: nothing to check (spec §20.2.3)
	loose = str(tmp_path / 'loose.tsv')
	_touch(loose, b'#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t00000000\n')
	assert _run('verify', loose) == (0, '', '')  # a loose file has no checksums (spec §20.2.4)
	odd = str(tmp_path / 'odd.tsvz')
	_touch(odd, b'#_checksum_nosuchalgo_#\na\t1\n#_checksum_nosuchalgo_#\tff\n')
	status, out, err = _run('verify', odd)
	assert (status, out) == (0, '') and 'not verified' in err
	status, out, err = _run('verify', str(tmp_path / 'none.tsvz'))
	assert (status, out) == (1, '') and 'no such store' in err


def test_cli_parts(tmp_path):
	base = str(tmp_path / 'e.tsvz')
	_touch(base, b'a\t1\n')
	_touch(base + '.0190c3a1', b'b\t2\n')
	_touch(base + '.0a.gz', gzip.compress(b'c\t3\n'))
	_touch(base + '.2.rotated', b'')
	assert _run('parts', base) == (0, '0\t\t{0}\t\n1\t0a\t{0}.0a.gz\tgzip\n2\t0190c3a1\t{0}.0190c3a1\tactive\n'.format(base), '')
	status, out, _ = _run('parts', base, '--format', 'table')
	assert status == 0 and 'ordinal' in out and '|' in out
	numbered = str(tmp_path / 'n.tsvz')
	_touch(numbered + '.1', b'k\tv\n')
	assert _run('parts', numbered) == (0, '0\t1\t{}.1\tactive\n'.format(numbered), '')
	loose = str(tmp_path / 'x.tsv')
	_touch(loose, b'k\tv\n')
	assert _run('parts', loose) == (0, '0\t\t{}\tactive\n'.format(loose), '')
	packed = str(tmp_path / 'y.tsv.gz')
	_touch(packed, gzip.compress(b'k\tv\n'))
	assert _run('parts', packed) == (0, '0\t\t{}\tactive,gzip\n'.format(packed), '')
	status, out, err = _run('parts', str(tmp_path / 'none.tsvz'))
	assert (status, out) == (1, '') and 'no such store' in err


# ==========================================================================
# CLI: final-review fixes
# ==========================================================================
def test_cli_write_that_cannot_create_the_store_fails(tmp_path):
	"""I1: a write whose store cannot be created exits 1 with an error that -q keeps (spec §20.6)."""
	(tmp_path / 'd.tsv').mkdir()
	for store in (str(tmp_path / 'nodir' / 's.tsvz'), str(tmp_path / 'nodir' / 's.tsv'), str(tmp_path / 'd.tsv')):
		for argv, stdin in ((['set', store, 'k', 'v'], ''), (['append', store, 'k'], ''), (['delete', store, 'k'], ''),
							(['set', store, '-'], 'k\tv\n'), (['delete', store, '-'], 'k\n')):
			status, out, err = _run('-q', *argv, stdin=stdin)
			assert (status, out) == (1, '') and 'tsvz: {}: '.format(store) in err, (store, argv, err)
	assert not os.path.exists(str(tmp_path / 'nodir'))


def test_cli_unreadable_part_fails(tmp_path, monkeypatch):
	"""I2: read, get and verify exit 1 when a part cannot be read; the other parts' rows are still printed."""
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'a\t1\n')
	os.mkdir(m + '.1')  # a numbered part that cannot be opened, even by root
	for argv, rows in ((['read', m], 'a\t1\n'), (['get', m, 'a'], 'a\t1\n'), (['verify', m], '')):
		status, out, err = _run('-q', *argv)
		assert (status, out) == (1, rows) and 'could not read' in err, argv
	p = str(tmp_path / 'p.tsvz')
	_touch(p, b'a\t1\n')
	real = open

	def deny(path, *args, **kwargs):
		if path == p:
			raise PermissionError(13, 'Permission denied', path)
		return real(path, *args, **kwargs)
	monkeypatch.setattr(TSVZ, 'open', deny, raising=False)
	status, out, err = _run('read', p)
	assert (status, out) == (1, '') and 'Permission denied' in err and 'could not read' in err


@pytest.mark.skipif(os.name != 'posix', reason='POSIX locales')
def test_cli_non_ascii_store_name_under_the_c_locale(tmp_path):
	"""I3: a non-ASCII STORE path keeps working where the locale is ASCII (Python 3.6 under LANG=C)."""
	env = dict(os.environ, LANG='C', LC_ALL='C', PYTHONUTF8='0', PYTHONCOERCECLOCALE='0')
	env.pop('PYTHONIOENCODING', None)
	store = os.path.join(str(tmp_path), 'stör.tsvz')

	def run(*args):
		argv = [sys.executable, os.path.join(HERE, 'TSVZ.py')] + [a.encode('utf-8') for a in args]
		return subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
	r = run('set', store, 'k', 'é')
	assert r.returncode == 0 and b'Traceback' not in r.stderr
	assert os.path.exists(store.encode('utf-8'))
	r = run('get', store, 'k')
	assert (r.returncode, r.stdout) == (0, 'k\té\n'.encode('utf-8'))
	r = run('parts', store)
	assert (r.returncode, r.stdout) == (0, b'0\t\t' + store.encode('utf-8') + b'\tactive\n')


def test_cli_parse_short_option_equals_and_long_prefixes():
	"""I4, I5: 3.39's argparse spellings -d=, and unique long-option prefixes still parse."""
	P = TSVZ._cliParseArgs
	assert P(['-d=,', 'read', 'x.csv']).delimiter == ','
	assert P(['read', 'x.tsv', '-c=id']).header == 'id'
	a = P(['--verb', '--delim', 'comma', '--head=id', '--form', 'records', 'read', 'x.csv'])
	assert a.verbose and a.delimiter == 'comma' and a.header == 'id' and a.format == 'records'
	assert P(['--x-s', 'read', 'x.tsv']).strict is True
	for argv in (['--he', 'read', 'x.tsv'], ['--ver', 'read', 'x.tsv'], ['--de', ',', 'read', 'x.tsv'],
				 ['--x-', 'read', 'x.tsv'], ['--bogus', 'read', 'x.tsv']):
		with pytest.raises(TSVZ._CliUsageError):
			P(argv)


def test_cli_delimiter_option_is_checked(tmp_path):
	"""I4: -d=, writes commas; a long -d is warned about; an undecodable -d is a usage error."""
	y = str(tmp_path / 'y.txt')
	assert _run('-d=,', y, 'append', 'a', 'b')[0] == 0
	assert open(y, 'rb').read().endswith(b'a,b\n')
	status, out, err = _run('read', y, '-d', '::')
	assert status == 0 and 'one character' in err
	status, out, err = _run('read', y, '-d', '\\')
	assert (status, out) == (2, '') and 'usage: tsvz' in err


# ==========================================================================
# Write handler (spec §21): library helpers
# ==========================================================================
def test_part_info_counts_committed_bytes(tmp_path):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'a\t1\nb\t2\ntorn')
	info = TSVZ._PartInfo(p)
	reporter = TSVZ._Reporter(p)
	assert [raw for raw, _ in TSVZ._iterPartLines(info, reporter)] == [b'a\t1\n', b'b\t2\n']
	assert (info.committed, info.tail) == (8, b'torn')
	assert TSVZ._specLoad(p, '\t', reporter=TSVZ._Reporter(p)).infos[0].lines == 2


def test_spec_pad_row():
	state = TSVZ._SpecState(['#_defaults_#', 'x', 'y'])
	row = ['k', '1']
	assert TSVZ._specPadRow(row, state, -1) == 3 and row == ['k', '1', 'y']
	row = ['k', '1', '2', '3']
	assert TSVZ._specPadRow(row, state, 3) == 3 and row == ['k', '1', '2', '3']


def test_legacy_read_loop_reports_width_and_committed_offset(tmp_path):
	p = str(tmp_path / 'l.tsv')
	_touch(p, b'k\tv\nj\tw\nlast\tx')
	data = OrderedDict()
	with open(p, 'rb') as f:
		width, committed, lines = TSVZ._legacyReadLoop(f, p, data, -1, 0, False, '\t', [], False, 'utf8', TSVZ._Reporter(p))
	assert (width, committed, lines) == (2, 8, 3)
	assert list(data) == ['k', 'j', 'last']  # 3.39 reads an unterminated last line as a record


def test_legacy_format_payload_is_what_append_writes(tmp_path):
	p = str(tmp_path / 'f.tsv')
	rows = [['k', 'a\tb'], ['j'], ['i', 'x', 'y']]
	payload, count = TSVZ._legacyFormatPayload(p, rows, None, [''], True, False, 'utf8', False, '\t')
	TSVZ.appendLinesTabularFile(p, rows, createIfNotExist=True)
	assert count == 3 and open(p, 'rb').read() == b'\n' + payload
	assert payload == b'k\ta<sep>b\t\nj\t\t\ni\tx\ty\n'


@pytest.mark.skipif(os.name != 'posix', reason='flock')
def test_try_lock_file_excludes_a_second_handle(tmp_path):
	p = str(tmp_path / 'x.serve')
	first = open(p, 'a+b')
	second = open(p, 'a+b')
	try:
		assert TSVZ._tryLockFile(first) is True
		assert TSVZ._tryLockFile(second) is False
		open(p, 'rb').close()  # closing another descriptor keeps a flock
		assert TSVZ._tryLockFile(second) is False
	finally:
		first.close()
	assert TSVZ._tryLockFile(second) is True
	second.close()


def test_parse_record_lines():
	reporter = TSVZ._Reporter('<test>')
	texts = ['# comment', '', 'k\tv<sep>w', '<#>_x_#\tdata', '#_defaults_#\t\tD<lt>', '\tno key', 'j']
	assert TSVZ._parseRecordLines(texts, '\t', True, False, reporter) == [
		(['k', 'v\tw'], False), (['#_x_#', 'data'], False), (['#_defaults_#', '', 'D<'], True), (['j'], False)]
	assert TSVZ._parseRecordLines(texts, '\t', True, True, reporter) == [
		(['k'], False), (['#_x_#'], False), (['#_defaults_#'], True), (['j'], False)]
	assert TSVZ._parseRecordLines(['k,a<sep>b', '#c', 'j,x'], ',', False, False, reporter) == [
		(['k', 'a,b'], False), (['j', 'x'], False)]
	assert reporter._events['empty-key'][0] == 2


# ==========================================================================
# Write handler (spec §21): the store engine
# ==========================================================================
def _view(path):
	"""Rows a direct reader returns for ``path``, in order (what ``tsvz read`` prints)."""
	return [list(row) for row in TSVZ.readTabularFile(path, verifyHeader=False, strict=False).values()]


@pytest.fixture
def engines():
	"""Open ``_ServeStore``s through this fixture so their writer threads stop."""
	opened = []

	def make(path, **kwargs):
		store = TSVZ._ServeStore(path, **kwargs)
		opened.append(store)
		return store
	yield make
	for store in opened:
		store.close()


@pytest.mark.parametrize('name', ['e.tsvz', 'e.psvz', 'e.tsv', 'e.csv'])
def test_engine_follows_direct_appends(tmp_path, engines, name):
	p = str(tmp_path / name)
	d = TSVZ._EXTENSION_DELIMITERS[name.rpartition('.')[2]].encode()
	_touch(p, b'a' + d + b'1\nb' + d + b'2\n')
	store = engines(p)
	assert store.read(None) == _view(p) == [['a', '1'], ['b', '2']]
	TSVZ.appendLinesTabularFile(p, [['c', '3'], ['a']])
	assert store.read(None) == _view(p) == [['b', '2'], ['c', '3']]
	TSVZ.appendLinesTabularFile(p, [['a', '9'], ['b', 'x' + d.decode() + 'y']])
	assert store.read(None) == _view(p)
	assert store.keys(None) == ['b', 'c', 'a'] and store.length(None) == 3
	assert store.has('a', None) and not store.has('z', None)


def test_engine_ignores_a_torn_tail_until_it_is_completed(tmp_path, engines, capsys):
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'a\t1\n')
	store = engines(p)
	with open(p, 'ab') as f:
		f.write(b'b\t2')
	assert store.read(None) == [['a', '1']]
	assert store.read(None) == [['a', '1']]
	assert capsys.readouterr().err.count('ignored uncommitted bytes') == 1  # noted once, not per request
	with open(p, 'ab') as f:
		f.write(b'2\n')
	assert store.read(None) == _view(p) == [['a', '1'], ['b', '22']]


def test_engine_reloads_when_the_store_changes_other_than_by_appending(tmp_path, engines):
	p = str(tmp_path / 'r.tsvz')
	_touch(p, b'a\t1\nb\t2\na\n')
	store = engines(p)
	assert store.read(None) == [['b', '2']]
	TSVZ.scrubTabularFile(p, verifyHeader=False)  # shrinks the file in place
	TSVZ.appendTabularFile(p, ['c', '3'])
	assert store.read(None) == _view(p) == [['b', '2'], ['c', '3']]
	other = str(tmp_path / 'other')
	_touch(other, b'x\t1\ny\t2\n')
	os.replace(other, p)  # a new inode
	assert store.read(None) == [['x', '1'], ['y', '2']]
	with open(p, 'r+b') as f:  # rewritten in place, same size
		f.write(b'q\t7\nz\t8\n')
	st = os.stat(p)  # file times can be coarser than these steps; make the rewrite visible to stat()
	os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
	assert store.read(None) == [['q', '7'], ['z', '8']]
	_touch(p + '.1', b'n\t1\n')  # a new part
	assert store.read(None) == _view(p) == [['q', '7'], ['z', '8'], ['n', '1']]


def test_engine_follows_compressed_and_multi_part_stores(tmp_path, engines):
	g = str(tmp_path / 'g.tsvz.gz')
	_touch(g, gzip.compress(b'a\t1\n'))
	store = engines(g)
	TSVZ.appendTabularFile(g, ['b', '2'])
	assert store.read(None) == _view(g) == [['a', '1'], ['b', '2']]
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'a\t1\n')
	_touch(m + '.1', b'b\t2\n')
	store = engines(m)
	TSVZ.appendTabularFile(m, ['c', '3'])  # goes to the active part, m.tsvz.1
	assert store.read(None) == _view(m) == [['a', '1'], ['b', '2'], ['c', '3']]
	assert open(m + '.1', 'rb').read() == b'b\t2\nc\t3\n'


def test_engine_sees_a_new_part_within_one_directory_timestamp(tmp_path, engines, monkeypatch):
	"""A part created in the same timestamp tick as the last directory change is still found."""
	m = str(tmp_path / 'n.tsvz')
	_touch(m, b'a\t1\n')
	frozen = TSVZ._dirMtimeNs(m)
	monkeypatch.setattr(TSVZ, '_dirMtimeNs', lambda path: frozen)  # the new part leaves the mtime as it was
	store = engines(m)
	_touch(m + '.1', b'b\t2\n')
	assert store.read(None) == [['a', '1'], ['b', '2']]

def test_engine_get_resolves_keys_and_missing_rows(tmp_path, engines):
	p = str(tmp_path / 'g.tsvz')
	_touch(p, b'#_defaults_#\t\tNA\nalice\tAlice\t30\nbob\tBob\n')
	store = engines(p)
	assert store.get(['bob', 'alice  ', 'carol'], None) == ([['bob', 'Bob', 'NA'], ['alice', 'Alice', '30'],
															['carol', '', 'NA']], True)
	assert store.get(['alice'], None) == ([['alice', 'Alice', '30']], False)


def test_engine_writes_what_the_direct_writers_write(tmp_path, engines):
	for name in ('w.tsvz', 'w.tsv'):
		direct, served = str(tmp_path / ('d' + name)), str(tmp_path / ('s' + name))
		store = engines(served, create=True)
		_touch(direct, open(served, 'rb').read())
		rows = [(['k', 'a\tb', ''], False), (['#tag', 'x<y'], False), (['#_defaults_#', '', 'D'], True), (['gone'], False)]
		store.write(rows, False, None)
		TSVZ.appendLinesTabularFile(direct, [cells for cells, marker in rows])
		assert store.read(None) == _view(direct)  # read-your-writes: the read waits for the queued batch
		assert open(served, 'rb').read() == open(direct, 'rb').read()


def test_engine_acknowledges_disk_writes_after_fsync(tmp_path, engines, monkeypatch):
	synced = []
	real = os.fsync
	monkeypatch.setattr(os, 'fsync', lambda fd: (synced.append(fd), real(fd)))
	p = str(tmp_path / 'a.tsvz')
	_touch(p, b'a\t1\n')
	store = engines(p)
	store.write([(['b', '2'], False)], False, None)  # memory: no fsync needed to answer
	store.write([(['c', '3'], False)], True, None)  # --sync
	assert synced
	synced[:] = []
	store.write([(['#_write_ack_#', 'disk'], True)], False, None)
	store.read(None)
	store.write([(['d', '4'], False)], False, None)
	assert synced  # the store's own marker asks for disk


def test_engine_pop_popitem_and_setdefault(tmp_path, engines):
	p = str(tmp_path / 'p.tsvz')
	_touch(p, b'a\t1\nb\t2\nc\t3\n')
	store = engines(p)
	assert store.pop('b', False, None) == ['b', '2'] and store.pop('b', False, None) is None
	assert store.popitem(True, False, None) == ['c', '3'] and store.popitem(False, False, None) == ['a', '1']
	assert store.popitem(True, False, None) is None
	assert store.setdefault(['k', 'v'], False, None) == ['k', 'v']
	assert store.setdefault(['k', 'other'], False, None) == ['k', 'v']
	assert open(p, 'rb').read() == b'a\t1\nb\t2\nc\t3\nb\nc\na\nk\tv\n'


def test_engine_pop_is_atomic_under_concurrency(tmp_path, engines):
	p = str(tmp_path / 'race.tsvz')
	_touch(p, b''.join(b'k%d\t%d\n' % (i, i) for i in range(200)))
	store = engines(p)
	popped = []

	def worker():
		while True:
			row = store.popitem(True, False, None)
			if row is None:
				return
			popped.append(row[0])
	threads = [threading.Thread(target=worker) for _ in range(8)]
	for t in threads:
		t.start()
	for t in threads:
		t.join()
	assert sorted(popped) == sorted('k%d' % i for i in range(200))
	assert store.read(None) == [] == _view(p)


def test_engine_clear_scrub_verify_and_parts(tmp_path, engines):
	p = str(tmp_path / 'c.tsvz')
	_touch(p, b'#id\tval\na\t1\nb\t2\na\n')
	store = engines(p)
	assert store.scrub(None) is True and open(p, 'rb').read() == b'#id\tval\n#_version_#\t1\nb\t2\n'
	assert store.read(None) == [['b', '2']]
	assert store.clear(None) is True and store.read(None) == []
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'a\t1\n')
	_touch(m + '.1', b'#_checksum_crc32_#\nb\t2\n#_checksum_crc32_#\t00000000\n')
	store = engines(m)
	assert store.scrub(None) is False  # 4.1 refuses to compact a multi-part store
	mismatches, readable = store.verify(None)
	assert readable and [entry[:3] for entry in mismatches] == [(m + '.1', 3, 'crc32')]
	assert store.partRows(None) == [['0', '', m, ''], ['1', '1', m + '.1', 'active']]


def test_engine_reports_an_unreadable_part(tmp_path, engines):
	m = str(tmp_path / 'u.tsvz')
	_touch(m, b'a\t1\n')
	os.mkdir(m + '.1')
	store = engines(m)
	assert store.unreadable and store.read(None) == [['a', '1']]


def test_engine_close_writes_and_fsyncs_queued_writes(tmp_path, monkeypatch):
	synced = []
	real = os.fsync
	monkeypatch.setattr(os, 'fsync', lambda fd: (synced.append(fd), real(fd)))
	p = str(tmp_path / 'q.tsvz')
	store = TSVZ._ServeStore(p, create=True)
	for i in range(50):
		store.write([(['k%d' % i, 'v'], False)], False, None)
	store.close()
	assert synced and _view(p) == [['k%d' % i, 'v'] for i in range(50)]

def test_engine_survives_the_store_being_deleted(tmp_path, engines):
	"""Review focus 4: a store removed under the server is recreated by the next write."""
	p = str(tmp_path / 'x.tsvz')
	_touch(p, b'a\t1\n')
	store = engines(p)
	os.remove(p)
	assert store.read(None) == []
	store.write([(['b', '2'], False)], False, None)
	assert store.read(None) == _view(p) == [['b', '2']] and open(p, 'rb').read() == b'b\t2\n'


# ==========================================================================
# Write handler (spec §21): requests and responses
# ==========================================================================
def test_serve_responses(tmp_path, engines):
	p = str(tmp_path / 'r.tsvz')
	_touch(p, b'#_defaults_#\t\tNA\nalice\tAlice\t30\n<#>tag\ta<sep>b\tx\n')
	store = engines(p)
	R = lambda line, bulk=None: TSVZ._serveRespond(store, line, bulk)
	assert R('read') == ['alice\tAlice\t30', '<#>tag\ta<sep>b\tx', '#0']
	assert R('get\talice\tcarol') == ['alice\tAlice\t30', 'carol\t\tNA', '#3']
	assert R('get\t#tag') == ['<#>tag\ta<sep>b\tx', '#0'] == R('get\t<#>tag')
	assert R('has\talice') == ['#0'] and R('has\tnobody') == ['#3']
	assert R('len') == ['2', '#0'] and R('keys') == ['alice', '<#>tag', '#0']
	assert R('set\tbob\tB<lt>b\tline<LF>two') == ['#0']
	assert R('get\tbob') == ['bob\tB<lt>b\tline<LF>two', '#0']
	assert R('setdefault\tbob\tother') == ['bob\tB<lt>b\tline<LF>two', '#0']
	assert R('pop\tbob') == ['bob\tB<lt>b\tline<LF>two', '#0'] and R('pop\tbob') == ['#3']
	assert R('popitem\tfirst') == ['alice\tAlice\t30', '#0']
	assert R('set\t-', ['# comment', 'k\tv', '<#>_x_#\tdata', '#_defaults_#\t\tD']) == ['#0']
	# rows bind the defaults active where they are written: the marker comes after them
	assert R('get\t<#>_x_#\tk') == ['<#>_x_#\tdata\tNA', 'k\tv\tNA', '#0']
	assert R('delete\t-', ['k\tignored', '<#>_x_#']) == ['#0'] and R('has\tk') == ['#3']
	assert R('--sync\tset\tz\t1') == ['#0']
	assert open(p, 'rb').read().endswith(b'k\tv\n<#>_x_#\tdata\n#_defaults_#\t\tD\nk\n<#>_x_#\nz\t1\n')


def test_serve_usage_errors_keep_the_connection_usable(tmp_path, engines):
	store = engines(str(tmp_path / 'u.tsvz'), create=True)
	for line in ('', 'frob', 'x-export', '--bogus\tread', 'read\textra', 'get', 'has\ta\tb', 'set\t\tv',
				 'setdefault\tk', 'setdefault\t#_defaults_#\tx', 'popitem\tmiddle', 'stop'):
		response = TSVZ._serveRespond(store, line)
		assert response[-1].startswith('#2\t') or (line == 'stop' and response[-1].startswith('#1\t')), line
	assert TSVZ._serveRespond(store, 'read') == ['#0']


def test_serve_responses_carry_diagnostics_and_failures(tmp_path, engines, monkeypatch):
	p = str(tmp_path / 'd.tsvz')
	_touch(p, b'a\t1\n')
	store = engines(p)
	with open(p, 'ab') as f:
		f.write(b'torn')
	response = TSVZ._serveRespond(store, 'read')
	assert response[0].startswith('#!\tTSVZ warning: ') and 'torn' in response[0]
	assert response[1:] == ['a\t1', '#0']
	m = str(tmp_path / 'm.tsvz')
	_touch(m, b'a\t1\n')
	_touch(m + '.1', b'b\t2\n')
	store = engines(m)
	assert TSVZ._serveRespond(store, 'scrub')[-1] == '#1\tscrub refused; nothing was written'
	monkeypatch.chdir(str(tmp_path))
	_touch('#h.tsvz', b'#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t0\n')  # a path starting with '#'
	store = engines('#h.tsvz')
	lines, _, status, _ = TSVZ._serveParseResponse(TSVZ._serveRespond(store, 'verify'))
	assert status == 4 and lines[0].startswith('<#>h.tsvz\t3\tcrc32\t0\t')


def test_serve_parse_response():
	assert TSVZ._serveParseResponse(['#!\tw<LF>x', 'k\tv', '#1\tbad<sep>thing']) == (['k\tv'], ['w\nx'], 1, 'bad\tthing')
	with pytest.raises(TSVZ._ServeLost):
		TSVZ._serveParseResponse(['k\tv'])


def test_cli_has_len_keys_pop_popitem_setdefault(tmp_path):
	p = str(tmp_path / 'o.tsvz')
	_touch(p, b'a\t1\n<#>h\t2\nb\t3\n')
	assert _run('has', p, 'a') == (0, '', '') and _run('has', p, 'z') == (3, '', '')
	assert _run('len', p) == (0, '3\n', '') and _run('keys', p) == (0, 'a\n<#>h\nb\n', '')
	assert _run('pop', p, 'a') == (0, 'a\t1\n', '') and _run('pop', p, 'a') == (3, '', '')
	assert _run('popitem', p) == (0, 'b\t3\n', '') and _run('popitem', p, 'first') == (0, '<#>h\t2\n', '')
	assert _run('popitem', p) == (3, '', '')
	assert _run('setdefault', p, 'k', 'v', '-5') == (0, 'k\tv\t-5\n', '')
	assert _run('setdefault', p, 'k', 'other') == (0, 'k\tv\t-5\n', '')
	assert open(p, 'rb').read() == b'a\t1\n<#>h\t2\nb\t3\na\nb\n<#>h\nk\tv\t-5\n'
	fresh = str(tmp_path / 'fresh.tsvz')
	status, out, err = _run('setdefault', fresh, 'k', 'v')
	assert (status, out) == (0, 'k\tv\n') and open(fresh, 'rb').read() == b'k\tv\n'
	q = str(tmp_path / 'o.csv')
	_touch(q, b'a,x<sep>y\nb,2\n')
	assert _run('keys', q) == (0, 'a\nb\n', '') and _run('pop', q, 'a') == (0, 'a,x<sep>y\n', '')
	for argv in (['has', 'none.tsvz', 'k'], ['len', 'none.tsvz'], ['keys', 'none.tsv'], ['pop', 'none.tsvz', 'k'],
				 ['popitem', 'none.tsvz']):
		argv[1] = str(tmp_path / argv[1])
		status, out, err = _run(*argv)
		assert (status, out) == (1, '') and 'no such store' in err
	for argv in (['has', p], ['has', p, 'a', 'b'], ['len', p, 'x'], ['popitem', p, 'middle'], ['setdefault', p, 'k'],
				 ['pop', p, '']):
		with pytest.raises(TSVZ._CliUsageError):
			TSVZ._cliParseArgs(argv)


# ==========================================================================
# Write handler (spec §21): the server
# ==========================================================================
@pytest.fixture
def served():
	"""Start in-thread handlers: ``served(path, **handleOptions)`` returns the ``_ServeHandle``."""
	running = []

	def start(path, **options):
		handle = TSVZ._ServeHandle(path, **options)
		handle.lock()
		handle.start(TSVZ._ServeStore(path, create=True))
		thread = threading.Thread(target=handle.serve)
		thread.start()
		handle.thread = thread
		running.append((handle, thread))
		return handle
	yield start
	for handle, thread in running:
		handle.stop()
		thread.join(10)
		handle.close()


def _raw(address, data):
	"""Send raw bytes to a handler and return everything it answers until it closes or resets; silence raises (2 s)."""
	import socket
	sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	sock.settimeout(2)
	sock.connect(address[len('unix:'):])
	try:
		sock.sendall(data)
		try:
			sock.shutdown(socket.SHUT_WR)
		except OSError as e:
			if e.errno != errno.ENOTCONN:
				raise  # (ENOTCONN: the handler closed the connection already; macOS says so here, Linux does not)
		chunks = []
		while True:
			try:
				chunk = sock.recv(65536)
			except ConnectionResetError:  # (closed with bytes it did not read: the end, as an empty read is)
				chunk = b''
			if not chunk:
				return b''.join(chunks)
			chunks.append(chunk)
	finally:
		sock.close()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_over_a_unix_socket(tmp_path, served):
	p = str(tmp_path / 's.tsvz')
	handle = served(p)
	info = TSVZ._serveFind(p)
	assert info['address'] == handle.address and info['address'].startswith('unix:')
	assert info['pid'] == str(os.getpid()) and info['host'] == __import__('socket').gethostname()
	connection = TSVZ._ServeConnection(info)
	try:
		assert connection.request('set\talice\tAlice') == ([], [], 0, '')
		assert connection.request('set\t-', ['bob\tBob', 'carol']) == ([], [], 0, '')
		assert connection.request('read') == (['alice\tAlice', 'bob\tBob'], [], 0, '')
		assert connection.request('frob')[2:] == (2, 'unknown operation frob')
		assert connection.request('get\tbob') == (['bob\tBob'], [], 0, '')  # still usable after #2
	finally:
		connection.close()
	assert _raw(handle.address, b'len\nkeys\nbogus\n') == b'2\n#0\nalice\nbob\n#0\n#2\tunknown operation bogus\n'


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_closes_a_connection_with_an_overlong_line(tmp_path, served, monkeypatch):
	monkeypatch.setattr(TSVZ, '_SERVE_LINE_LIMIT', 100)
	handle = served(str(tmp_path / 'l.tsvz'))
	assert _raw(handle.address, b'get\t' + b'k' * 200 + b'\nlen\n') == b''
	assert _raw(handle.address, b'len\n') == b'0\n#0\n'

@pytest.mark.skipif(os.name != 'posix', reason='POSIX permissions')
def test_serve_socket_permissions(tmp_path, served):
	def modes(handle):
		path = handle.address[len('unix:'):]
		return os.stat(path).st_mode & 0o777, os.stat(os.path.dirname(path)).st_mode & 0o777
	assert modes(served(str(tmp_path / 'a.tsvz'))) == (0o600, 0o700)
	assert os.stat(str(tmp_path / 'a.tsvz.serve')).st_mode & 0o777 == 0o644
	assert modes(served(str(tmp_path / 'b.tsvz'), group=str(os.getgid()))) == (0o660, 0o710)
	assert modes(served(str(tmp_path / 'c.tsvz'), mode=0o666)) == (0o666, 0o711)


def test_serve_refuses_a_second_handler_for_the_same_store(tmp_path, served):
	p = str(tmp_path / 'b.tsvz')
	served(p)
	second = TSVZ._ServeHandle(p)
	with pytest.raises(TSVZ._ServeBusy) as busy:
		second.lock()
	assert busy.value.args[0]['pid'] == str(os.getpid())


def _serve_process(store, *options):
	"""Start ``tsvz serve STORE`` in the background; return the Popen once its pointer file is written."""
	proc = subprocess.Popen([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'serve', store] + list(options),
							stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	deadline = time.monotonic() + 10
	while TSVZ._serveFind(store) is None:
		if proc.poll() is not None or time.monotonic() > deadline:
			proc.kill()
			raise AssertionError(proc.communicate()[1])
		time.sleep(0.02)
	return proc


def test_tsvz_serve_and_stop(tmp_path):
	p = str(tmp_path / 'p.tsvz')
	proc = _serve_process(p, '--x-header', 'id\\tval')
	try:
		address = TSVZ._serveFind(p)['address']
		r = _cli('serve', p)
		assert r.returncode == 1 and 'already served by pid {}'.format(proc.pid) in r.stderr
		connection = TSVZ._ServeConnection(TSVZ._serveFind(p))
		assert connection.request('set\tk\tv')[2] == 0
		connection.close()
		r = _cli('stop', p)
		assert (r.returncode, r.stdout) == (0, '')
		out, err = proc.communicate(timeout=10)
	finally:
		if proc.poll() is None:
			proc.kill()
	assert proc.returncode == 0 and out == b'' and b'serving' in err and b'stopped serving' in err
	assert open(p, 'rb').read() == b'#id\tval\nk\tv\n'  # the header of a store serve created; the write
	assert not os.path.exists(p + '.serve') and not os.path.exists(os.path.dirname(address[len('unix:'):]))
	r = _cli('stop', p)
	assert r.returncode == 1 and 'no handler is running' in r.stderr


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_tsvz_serve_of_a_tab_or_nul_delimited_file_is_found_and_stopped(tmp_path):
	"""The pointer of a TAB- or NUL-delimited store holds its x-delimiter escaped, and clients use it."""
	for name, delimiter in (('t.tsv', b'\t'), ('n.nsv', b'\0')):
		p = str(tmp_path / name)
		proc = _serve_process(p)  # returns once a client finds the pointer
		try:
			r = _cli('set', p, 'k', 'v')
			assert (r.returncode, r.stderr) == (0, ''), r.stderr  # through the handler: the pointer is not ignored
			r = _cli('stop', p)
			assert r.returncode == 0, r.stderr
			assert proc.wait(10) == 0
		finally:
			if proc.poll() is None:
				proc.kill()
		assert open(p, 'rb').read().endswith(b'k' + delimiter + b'v\n') and not os.path.exists(p + '.serve')


@pytest.mark.skipif(os.name != 'posix', reason='signals')
def test_tsvz_serve_stops_on_sigterm_and_when_idle(tmp_path):
	import signal
	p = str(tmp_path / 'g.tsvz')
	proc = _serve_process(p)
	proc.send_signal(signal.SIGTERM)
	assert proc.wait(10) == 0 and not os.path.exists(p + '.serve')
	proc = _serve_process(p, '--x-idle-timeout', '0.3')
	assert proc.wait(10) == 0 and b'idle for 0.3 s' in proc.stderr.read()
	assert not os.path.exists(p + '.serve')


def test_tsvz_serve_usage_errors(tmp_path):
	p = str(tmp_path / 'u.tsvz')
	for options in (['--x-idle-timeout', 'soon'], ['--x-mode', '9x']):
		r = _cli('serve', p, *options)
		assert r.returncode == 2 and 'serve: bad' in r.stderr and 'usage: tsvz' in r.stderr
	assert _cli('serve', p, 'extra').returncode == 2

@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_close_ends_open_connections(tmp_path, served):
	p = str(tmp_path / 'e.tsvz')
	handle = served(p)
	connection = TSVZ._ServeConnection(TSVZ._serveFind(p))
	try:
		assert connection.request('len')[2] == 0
		handle.stop()
		handle.thread.join(10)
		handle.close()
		with pytest.raises(TSVZ._ServeLost):
			connection.request('len')
	finally:
		connection.close()
	assert TSVZ._serveFind(p) is None

@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_many_concurrent_clients(tmp_path, served):
	"""Review focus 1: interleaved requests from many connections all land, each answered on its own."""
	p = str(tmp_path / 'c.tsvz')
	served(p)
	errors = []

	def client(n):
		connection = TSVZ._ServeConnection(TSVZ._serveFind(p))
		try:
			for i in range(50):
				key = 'c{}k{}'.format(n, i)
				if connection.request('set\t{}\t{}'.format(key, i))[2] != 0 or \
						connection.request('get\t' + key)[0] != ['{}\t{}'.format(key, i)]:
					errors.append(key)
		finally:
			connection.close()
	threads = [threading.Thread(target=client, args=(n,)) for n in range(8)]
	for t in threads:
		t.start()
	for t in threads:
		t.join()
	assert errors == []
	assert len(_view(p)) == 400


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_ignores_bulk_input_cut_off_before_its_end(tmp_path, served):
	"""Review focus 2: a client that disconnects before the closing '#' writes nothing."""
	p = str(tmp_path / 'b.tsvz')
	handle = served(p)
	assert _raw(handle.address, b'set\t-\nk\tv\nj\tw\n') == b''
	assert _raw(handle.address, b'len\n') == b'0\n#0\n' and open(p, 'rb').read() == b''


def test_serve_takes_over_a_stale_pointer(tmp_path, served):
	"""Review focus 3: the pointer file of a crashed handler is replaced by the next one."""
	import socket
	p = str(tmp_path / 's.tsvz')
	_pointer_file(p + '.serve', 'tsvz-handler\t1\naddress\tunix:/gone\nhost\t{}\npid\t1\n'.format(socket.gethostname()).encode())
	assert _run('get', p, 'k')[0] == 1  # no store yet; the stale pointer is reported and skipped
	handle = served(p)
	assert TSVZ._serveFind(p)['address'] == handle.address


# ==========================================================================
# CLI through a handler (spec §20.8)
# ==========================================================================
_ROUTED_STEPS = (
	(['read'], ''), (['get', 'alice', 'nobody'], ''), (['has', 'alice'], ''), (['len'], ''), (['keys'], ''),
	(['set', 'bob', 'B<b', 'two words'], ''), (['set', '#tag', 'v'], ''), (['set', '#_defaults_#', '', 'NA'], ''),
	(['get', 'carol', 'bob'], ''), (['delete', 'alice', 'nobody'], ''),
	(['set', '-'], 'k1\tv1\n# comment\nk2\tv<sep>2\n'), (['delete', '-'], 'k1\tignored\n'),
	(['pop', 'bob'], ''), (['pop', 'bob'], ''), (['popitem', 'first'], ''), (['setdefault', 'k', 'v', '-5'], ''),
	(['setdefault', 'k', 'other'], ''), (['read', '--format', 'table'], ''), (['verify'], ''),
	(['scrub'], ''), (['read'], ''), (['clear'], ''), (['read'], ''), (['popitem'], ''),
)


@pytest.mark.parametrize('suffix', ['.tsvz', '.tsv'])
def test_cli_reads_a_store_only_for_what_needs_its_rows(tmp_path, monkeypatch, suffix):
	"""Every operation runs on the in-process engine, which reads the store only when the answer needs it."""
	p = str(tmp_path / ('r' + suffix))
	_touch(p, b'a\t1\nb\t2\n')
	reads = []
	real = TSVZ._ServeStore.reload
	monkeypatch.setattr(TSVZ._ServeStore, 'reload', lambda self, log: (reads.append(1), real(self, log))[1])
	for argv, stdin in ((['set', 'k', 'v'], ''), (['append', 'j'], ''), (['set', '-'], 'm\tn\n'), (['delete', 'a'], ''),
						(['delete', '-'], 'b\n'), (['parts'], ''), (['verify'], ''), (['scrub'], ''), (['clear'], '')):
		assert _run(argv[0], p, *argv[1:], stdin=stdin)[0] == 0, argv
		assert reads == [], argv
	assert _run('len', p) == (0, '0\n', '') and reads == [1]


def test_cli_reads_a_compressed_loose_file_holding_nothing_as_an_empty_store(tmp_path):
	for suffix in ('.tsv.gz', '.tsv.bz2', '.tsv.xz'):
		p = str(tmp_path / ('e' + suffix))
		_touch(p)
		assert [_run(op, p) for op in ('read', 'len', 'keys')] == [(0, '', ''), (0, '0\n', ''), (0, '', '')], suffix


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
@pytest.mark.parametrize('name', ['d.tsvz', 'd.tsv'])
def test_cli_gives_the_same_results_through_a_handler(tmp_path, served, name):
	"""Spec §20.8: every operation prints the same and exits the same with or without a handler."""
	direct, routed = str(tmp_path / ('direct-' + name)), str(tmp_path / ('routed-' + name))
	start = b'alice\tAlice\t30\n<#>h\tx\ty\n' if name.endswith('z') else b'alice\tAlice\t30\nh\tx\ty\n'
	for path in (direct, routed):
		_touch(path, start)
	served(routed)
	for argv, stdin in _ROUTED_STEPS:
		first = _run(argv[0], direct, *argv[1:], stdin=stdin)
		second = _run(argv[0], routed, *argv[1:], stdin=stdin)
		assert first[:2] == second[:2], argv
	assert open(direct, 'rb').read() == open(routed, 'rb').read()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_cli_routes_only_what_the_handler_can_answer(tmp_path, served, monkeypatch):
	p = str(tmp_path / 'v.tsvz')
	_touch(p, b'a\t1\n')
	served(p)
	requests = []
	real = TSVZ._serveRespond

	def spy(store, line, bulk=None, logger=None):
		requests.append(line)
		return real(store, line, bulk, logger)
	monkeypatch.setattr(TSVZ, '_serveRespond', spy)
	assert _run('get', p, 'a') == (0, 'a\t1\n', '')
	assert _run('--x-direct', 'get', p, 'a') == (0, 'a\t1\n', '')
	assert _run('get', p, 'a', '--x-defaults', 'k\\tD') == (0, 'a\t1\n', '')  # an option the handler lacks
	q = str(tmp_path / 'v.txt')
	_touch(q, b'a|1\n')
	served(q)  # a loose file served with the delimiter its name implies (tab)
	assert _run('get', q, 'a', '-d', 'pipe')[:2] == (0, 'a|1\n')  # 3.39 warns about the name on stderr
	assert requests == ['get\ta']


def test_cli_falls_back_to_the_files_when_the_handler_is_gone(tmp_path):
	import socket
	p = str(tmp_path / 'f.tsvz')
	_touch(p, b'a\t1\n')
	_pointer_file(p + '.serve', 'tsvz-handler\t1\naddress\tunix:{}\nhost\t{}\npid\t1\n'.format(
		str(tmp_path / 'gone.sock'), socket.gethostname()).encode())
	status, out, err = _run('get', p, 'a')
	assert (status, out) == (0, 'a\t1\n') and 'does not answer' in err
	_pointer_file(p + '.serve', b'tsvz-handler\t1\naddress\tunix:/nowhere\nhost\tsome-other-host\npid\t1\n')
	assert _run('get', p, 'a') == (0, 'a\t1\n', '')  # another host's handler: skipped quietly
	assert _run('stop', p)[0] == 1


@pytest.fixture
def short_dir():
	"""A directory for a Unix socket, removed when the test ends: a socket path under macOS's pytest basetemp is over
	macOS's 104-byte limit for one (Linux's is 108). /tmp is short there (/private/tmp)."""
	import shutil
	path = tempfile.mkdtemp(prefix='tsvzt-', dir='/tmp')
	yield path
	shutil.rmtree(path, ignore_errors=True)


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_cli_when_the_handler_drops_the_connection(tmp_path, short_dir):
	"""A read falls back to the files; a write reports that its outcome is unknown."""
	import socket
	path = os.path.join(short_dir, 'drop.sock')
	listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	listener.bind(path)
	listener.listen(8)

	def drop():
		while True:
			try:
				conn, _ = listener.accept()
			except OSError:
				return
			conn.recv(1024)
			conn.close()
	thread = threading.Thread(target=drop)
	thread.daemon = True
	thread.start()
	p = str(tmp_path / 'd.tsvz')
	_touch(p, b'a\t1\n')
	_pointer_file(p + '.serve', 'tsvz-handler\t1\naddress\tunix:{}\nhost\t{}\npid\t1\n'.format(
		path, socket.gethostname()).encode())
	try:
		status, out, err = _run('read', p)
		assert (status, out) == (0, 'a\t1\n') and 'lost the handler' in err
		status, out, err = _run('set', p, 'b', '2')
		assert (status, out) == (1, '') and 'may or may not have been applied' in err
	finally:
		listener.close()


def test_tsvz_commands_through_tsvz_serve(tmp_path):
	p = str(tmp_path / 'e.tsvz')
	proc = _serve_process(p)
	try:
		assert _cli('set', p, 'k', 'v').returncode == 0
		r = _cli('get', p, 'k')
		assert (r.returncode, r.stdout) == (0, 'k\tv\n')
		r = subprocess.run([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'set', p, '-'], input='j\tw\n',
						   stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
		assert r.returncode == 0 and _cli('read', p).stdout == 'k\tv\nj\tw\n'
		assert _cli('stop', p).returncode == 0
		assert proc.wait(10) == 0
	finally:
		if proc.poll() is None:
			proc.kill()
	assert open(p, 'rb').read() == b'k\tv\nj\tw\n'


# ==========================================================================
# TSVZClient: a served store from Python (spec §21)
# ==========================================================================
def _mapping_story(t):
	"""Run the same dict operations on a TSVZed or a TSVZClient; return what they returned."""
	seen = []
	t['alice'] = ['alice', 'Alice', '30']
	t['bob'] = 'bob\tBob\t7'
	t['carol'] = ['Carol', '5']  # the key is put first
	seen += [t['bob'], t.get('nobody', 'missing'), 'alice' in t, 'zed' in t, len(t), list(t)]
	del t['bob']
	seen += [t.pop('carol'), t.pop('carol', 'gone')]
	seen += [t.setdefault('dave', ['dave', 'D', '1']), t.setdefault('dave', ['dave', 'X', '2'])]
	t.update({'erin': ['erin', 'E', '2'], 'fay': 'fay\tF\t3'})
	seen += [sorted(t.keys()), t.popitem(), t.popitem(last=False)]
	del t['nobody']  # a missing key is not an error
	return seen


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
@pytest.mark.parametrize('ext', ['tsvz', 'tsv'])
def test_tsvz_client_behaves_like_tsvzed(tmp_path, served, ext):
	header = 'id\tname\tn' if ext == 'tsvz' else ''  # a .tsv header line is a row when served, as in `tsvz read`
	paths = [str(tmp_path / '{}.{}'.format(name, ext)) for name in ('tsvzed', 'served', 'local')]
	for path in paths[1:]:
		TSVZ.appendLinesTabularFile(path, [], header=header, createIfNotExist=True)
	served(paths[1])
	with TSVZ.TSVZed(paths[0], header=header) as t:
		expected = _mapping_story(t)
	results = []
	for path in paths[1:]:
		with TSVZ.TSVZClient(path) as c:
			results.append(_mapping_story(c))
			assert c.items() == [(row[0], row) for row in _view(path)]
	assert results == [expected, expected]
	assert expected[:6] == [['bob', 'Bob', '7'], 'missing', True, False, 3, ['alice', 'bob', 'carol']]
	views = [[row for row in _view(path) if row[0] != 'id'] for path in paths]
	assert views[0] == views[1] == views[2] == [['dave', 'D', '1'], ['erin', 'E', '2']]


def test_tsvz_client_missing_keys_follow_the_store(tmp_path):
	p = str(tmp_path / 'm.tsvz')
	_touch(p, b'#_defaults_#\t\tNA\na\t1\t2\n')
	with TSVZ.TSVZClient(p) as c:
		assert c['zed'] == ['zed', '', 'NA'] and c.get('zed') is None and 'zed' not in c
		c['#_return_defaults_when_missing_#'] = ['false']  # a marker write
		with pytest.raises(KeyError):
			c['zed']
		c.setDefaults(['', 'X'])
		assert c['a'] == ['a', '1', '2'] and open(p, 'rb').read().endswith(
			b'#_return_defaults_when_missing_#\tfalse\n#_defaults_#\t\tX\n')
		for method in ('move_to_end', 'rewrite', 'mapToFile', 'hardMapToFile'):
			with pytest.raises(NotImplementedError):
				getattr(c, method)('a')


def test_tsvz_client_warns_once_when_no_handler_runs(tmp_path, capsys):
	p = str(tmp_path / 'w.tsvz')
	with TSVZ.TSVZClient(p) as c:
		c['k'] = ['k', 'v']
		assert c['k'] == ['k', 'v'] and len(c) == 1
		assert repr(c) == 'TSVZClient({!r}, local)'.format(p)
	err = capsys.readouterr().err
	assert err.count('working on the files in this process') == 1
	assert open(p, 'rb').read() == b'k\tv\n'


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_tsvz_client_sync_asks_for_disk_acknowledgement(tmp_path, served, monkeypatch):
	p = str(tmp_path / 's.tsvz')
	served(p)
	lines = []
	real = TSVZ._serveRespond
	monkeypatch.setattr(TSVZ, '_serveRespond', lambda store, line, bulk=None, logger=None: (
		lines.append(line), real(store, line, bulk, logger))[1])
	with TSVZ.TSVZClient(p, sync=True) as c:
		c['k'] = 'k\tv'
		assert c['k'] == ['k', 'v']
	assert lines == ['--sync\t--x-written\tset\tk\tv', 'get\tk']


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_tsvz_client_reconnects_or_falls_back(tmp_path, served):
	p = str(tmp_path / 'r.tsvz')
	first = served(p)
	client = TSVZ.TSVZClient(p)
	try:
		client['k'] = ['k', 'v']
		first.stop()
		first.thread.join(10)
		first.close()
		second = served(p)
		assert client['k'] == ['k', 'v']  # the lost connection was replaced by one to the new handler
		assert repr(client).endswith('served)')
		second.stop()
		second.thread.join(10)
		second.close()
		with pytest.raises(ConnectionError):
			client.pop('k')  # not retried: it may have been applied
		assert repr(client).endswith('local)') and client['k'] == ['k', 'v']
	finally:
		client.close()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_tsvz_client_splits_values_on_the_delimiter_of_its_handler(tmp_path):
	p = str(tmp_path / 'c.txt')  # the name implies TAB; the handler was given a comma
	proc = _serve_process(p, '-d', 'comma')
	try:
		with TSVZ.TSVZClient(p) as c:
			c['k'] = 'k,a,b'
			assert c['k'] == ['k', 'a', 'b'] and repr(c).endswith('served)')
		assert _cli('stop', p).returncode == 0 and proc.wait(10) == 0
	finally:
		if proc.poll() is None:
			proc.kill()
	assert open(p, 'rb').read().endswith(b'\nk,a,b\n')


# ==========================================================================
# Write handler: final-review fixes
# ==========================================================================
_ROOT = hasattr(os, 'geteuid') and os.geteuid() == 0
_NOBODY = 65534
_UNIX = hasattr(__import__('socket'), 'AF_UNIX')


def _write_pointer(path, lines, mode=0o644):
	_touch(path, ''.join(line + '\n' for line in lines).encode('utf-8'))
	os.chmod(path, mode)


@pytest.mark.skipif(os.name != 'posix', reason='symlinks')
def test_serve_never_writes_through_a_symlinked_pointer(tmp_path):
	"""C1: a symlink planted at STORE.serve is refused, and its target is left alone."""
	victim = tmp_path / 'victim'
	victim.write_bytes(b'precious\n')
	os.chmod(str(victim), 0o600)
	p = str(tmp_path / 'd.tsvz')
	os.symlink(str(victim), p + '.serve')
	status, out, err = _run('serve', p)
	assert (status, out) == (1, '') and 'not a regular file' in err
	assert victim.read_bytes() == b'precious\n' and os.stat(str(victim)).st_mode & 0o777 == 0o600


@pytest.mark.skipif(not _ROOT, reason='needs root to plant a file owned by another user')
def test_serve_replaces_a_stale_pointer_instead_of_writing_into_it(tmp_path, served):
	"""C1/I1: a stale pointer (here another user's) is replaced by a new file, never written into."""
	p = str(tmp_path / 'o.tsvz')
	_touch(p + '.serve', b'old\n')
	os.chown(p + '.serve', _NOBODY, _NOBODY)
	os.chmod(p + '.serve', 0o666)
	old = open(p + '.serve', 'rb')  # a descriptor opened before the handler starts
	try:
		served(p)
		st = os.stat(p + '.serve')
		assert st.st_uid == os.geteuid() and st.st_mode & 0o777 == 0o644
		assert st.st_ino != os.fstat(old.fileno()).st_ino and old.read() == b'old\n'
	finally:
		old.close()


def test_tsvz_client_writes_survive_exit_without_close(tmp_path):
	"""C2: the in-process engine writes everything when the interpreter exits."""
	p = str(tmp_path / 'x.tsvz')
	code = ("import sys\nsys.path.insert(0, {!r})\nimport TSVZ\nc = TSVZ.TSVZClient({!r})\n"
			"for i in range(300):\n    c['k%d' % i] = ['k%d' % i, 'v']\n").format(HERE, p)
	r = subprocess.run([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	assert r.returncode == 0 and len(_view(p)) == 300


@pytest.mark.skipif(os.name != 'posix', reason='POSIX file types')
def test_clients_ignore_untrusted_pointer_files(tmp_path):
	"""C3: a pointer file that cannot be trusted is reported and the files are used."""
	import socket
	host = socket.gethostname()
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'a\t1\n')
	sock = str(tmp_path / 'none.sock')
	cases = [
		(['tsvz-handler\t1', 'address\ttcp:10.255.255.1:9', 'host\t' + host, 'pid\t1'],
		 0o644, 'not a Unix-domain socket'),
		(['tsvz-handler\t1', 'address\tunix:' + sock, 'host\t' + host, 'pid\t1'], 0o664, 'writable by others'),
		(['tsvz-handler\t1', 'address\tunix:' + sock, 'host\t' + host, 'pid\t1<LF>stop'],
		 0o644, 'control characters'),
	]
	for lines, mode, reason in cases:
		_write_pointer(p + '.serve', lines, mode)
		status, out, err = _run('get', p, 'a')
		assert (status, out) == (0, 'a\t1\n') and reason in err, reason
	os.remove(p + '.serve')
	os.symlink('/dev/zero', p + '.serve')
	status, out, err = _run('get', p, 'a')
	assert (status, out) == (0, 'a\t1\n') and 'not a regular file' in err
	os.remove(p + '.serve')
	os.mkfifo(p + '.serve')
	r = subprocess.run([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'get', p, 'a'], stdout=subprocess.PIPE,
					   stderr=subprocess.PIPE, universal_newlines=True, timeout=20)
	assert (r.returncode, r.stdout) == (0, 'a\t1\n') and 'not a regular file' in r.stderr


@pytest.mark.skipif(not (_ROOT and _UNIX), reason='needs root to make files owned by another user')
def test_clients_trust_only_pointers_and_sockets_of_the_store_owner(tmp_path, served):
	"""C3/I2: another user's pointer, or a socket another user re-created, is not used."""
	import socket
	p = str(tmp_path / 'w.tsvz')
	_touch(p, b'a\t1\n')
	host = socket.gethostname()
	planted = str(tmp_path / 'planted.sock')
	listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
	listener.bind(planted)
	listener.listen(1)
	try:
		os.chown(planted, _NOBODY, _NOBODY)
		_write_pointer(p + '.serve', ['tsvz-handler\t1', 'address\tunix:' + planted, 'host\t' + host, 'pid\t1'])
		status, out, err = _run('get', p, 'a')
		assert (status, out) == (0, 'a\t1\n') and 'socket' in err and 'owned by' in err
		os.chown(p + '.serve', _NOBODY, _NOBODY)
		status, out, err = _run('get', p, 'a')
		assert (status, out) == (0, 'a\t1\n') and 'owned by' in err
	finally:
		listener.close()


def test_routed_writes_report_failures_and_pop_keeps_the_key(tmp_path, served, monkeypatch):
	"""I3: a write the handler cannot make exits 1, as on the files; later answers warn until writes work."""
	p = str(tmp_path / 'f.tsvz')
	_touch(p, b'a\t1\n')
	served(p)
	real = TSVZ._specAppendPayload

	def broken(*args, **kwargs):
		raise OSError(28, 'No space left on device')
	monkeypatch.setattr(TSVZ, '_specAppendPayload', broken)
	status, out, err = _run('set', p, 'b', '2')
	assert (status, out) == (1, '') and 'No space left' in err
	status, out, err = _run('pop', p, 'a')
	assert (status, out) == (1, '') and 'No space left' in err
	status, out, err = _run('get', p, 'a')
	assert (status, out) == (0, 'a\t1\n') and 'writes are failing' in err
	monkeypatch.setattr(TSVZ, '_specAppendPayload', real)
	assert _run('set', p, 'b', '2') == (0, '', '')
	assert _run('get', p, 'b') == (0, 'b\t2\n', '')


@pytest.mark.skipif(not _UNIX, reason='Unix sockets')
def test_routed_output_matches_the_files_in_corner_cases(tmp_path, served, monkeypatch):
	"""I4: parts/verify spelled differently, a deleted store, a legacy last line without a newline."""
	monkeypatch.chdir(str(tmp_path))
	p = str(tmp_path / 'p.tsvz')
	_touch(p, b'#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t0\n')
	served(p)  # the handler knows the absolute path; the client says p.tsvz
	for argv in (['parts', 'p.tsvz'], ['verify', 'p.tsvz']):
		assert _run(*argv)[:2] == _run('--x-direct', *argv)[:2], argv
	os.remove(p)
	for op in ('read', 'len', 'keys', 'get', 'has', 'pop', 'popitem'):
		argv = [op, p] + (['a'] if op in ('get', 'has', 'pop') else [])
		status, out, err = _run(*argv)
		assert (status, out) == (1, '') and 'no such store' in err, op
	q = str(tmp_path / 'q.tsv')
	_touch(q, b'a\t1\nb\t2\n')
	served(q)
	with open(q, 'ab') as f:
		f.write(b'c\t3\nd\t4')  # another writer's last line, without a newline
	for argv in (['get', q, 'd'], ['len', q], ['keys', q]):
		assert _run(*argv)[:2] == _run('--x-direct', *argv)[:2], argv


@pytest.mark.skipif(not _UNIX, reason='Unix sockets')
def test_tsvz_client_is_safe_to_share_between_threads(tmp_path, served):
	"""I5: one TSVZClient used by many threads answers each call with its own result."""
	p = str(tmp_path / 's.tsvz')
	served(p)
	client = TSVZ.TSVZClient(p)
	errors = []

	def work(n):
		for i in range(30):
			key = 't{}k{}'.format(n, i)
			client[key] = [key, str(i)]
			if client[key] != [key, str(i)]:
				errors.append(key)
	try:
		threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
	finally:
		client.close()
	assert errors == [] and len(_view(p)) == 240


@pytest.mark.skipif(not _UNIX, reason='Unix sockets')
def test_serve_group_socket_is_not_put_in_a_private_runtime_dir(tmp_path, served, monkeypatch, short_dir):
	"""I6: a socket meant for a group does not go under a 0700 XDG_RUNTIME_DIR."""
	import pathlib
	xdg = pathlib.Path(short_dir) / 'xdg'  # (the handler binds <xdg>/tsvz-XXXXXXXX/s: short_dir's reason)
	xdg.mkdir()
	os.chmod(str(xdg), 0o700)
	monkeypatch.setenv('XDG_RUNTIME_DIR', str(xdg))
	handle = served(str(tmp_path / 'g.tsvz'), group=str(os.getgid()))
	assert not handle.address.startswith('unix:' + str(xdg))
	assert served(str(tmp_path / 'h.tsvz')).address.startswith('unix:' + str(xdg))


@pytest.mark.skipif(not _UNIX, reason='Unix sockets')
def test_serve_accepts_a_burst_of_connections(tmp_path, served):
	"""I7: many clients connecting at the same moment are all served, none falls back."""
	p = str(tmp_path / 'burst.tsvz')
	served(p)
	info = TSVZ._serveFind(p)
	failures = []
	start = threading.Event()

	def connect():
		start.wait()
		try:
			connection = TSVZ._ServeConnection(info)
		except TSVZ._ServeUnreachable as e:
			failures.append(str(e))
			return
		try:
			connection.request('len')
		finally:
			connection.close()
	threads = [threading.Thread(target=connect) for _ in range(64)]
	for t in threads:
		t.start()
	start.set()
	for t in threads:
		t.join()
	assert failures == []

def test_engine_reloads_on_a_same_size_edit(tmp_path, engines):
	"""M1: an in-place edit that keeps the size is seen, even when the bytes before the offset are unchanged."""
	p = str(tmp_path / 'm.tsvz')
	tail = b''.join(b'filler%02d\tx\n' % i for i in range(10))
	_touch(p, b'a\t100\n' + tail)
	store = engines(p)
	assert store.get(['a'], None)[0] == [['a', '100']]
	with open(p, 'r+b') as f:
		f.write(b'a\t999\n')
	st = os.stat(p)
	os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
	assert store.get(['a'], None)[0] == [['a', '999']]


@pytest.mark.skipif(os.name != 'posix', reason='signals')
def test_tsvz_serve_stops_cleanly_on_sighup(tmp_path):
	"""M2: closing the terminal (SIGHUP) stops the handler cleanly."""
	import signal
	p = str(tmp_path / 'h.tsvz')
	proc = _serve_process(p)
	proc.send_signal(signal.SIGHUP)
	assert proc.wait(10) == 0 and not os.path.exists(p + '.serve')


@pytest.mark.skipif(os.name != 'posix', reason='flock')
def test_serve_reports_a_file_system_without_locks(tmp_path, monkeypatch):
	"""M3: flock failing with ENOLCK is reported as such, not as another handler."""

	def nolock(fd, operation):
		raise OSError(errno.ENOLCK, 'No locks available')
	monkeypatch.setattr(TSVZ.fcntl, 'flock', nolock)
	status, out, err = _run('serve', str(tmp_path / 'l.tsvz'))
	assert (status, out) == (1, '') and 'cannot lock' in err and 'already served' not in err


# ==========================================================================
# Write handler: Unix-domain sockets only
# ==========================================================================
def test_serve_has_no_tcp_option():
	with pytest.raises(TSVZ._CliUsageError):
		TSVZ._cliParseArgs(['serve', 'x.tsvz', '--x-tcp'])


def test_clients_ignore_a_pointer_with_a_tcp_address(tmp_path):
	"""Spec §21.3: a handler listens on a Unix-domain socket; other addresses are not used."""
	import socket
	p = str(tmp_path / 't.tsvz')
	_touch(p, b'a\t1\n')
	_write_pointer(p + '.serve', ['tsvz-handler\t1', 'address\ttcp:127.0.0.1:9', 'host\t' + socket.gethostname(),
								  'pid\t1'])
	status, out, err = _run('get', p, 'a')
	assert (status, out) == (0, 'a\t1\n') and 'not a Unix-domain socket' in err


@pytest.mark.skipif(not _UNIX, reason='Unix sockets')
def test_serve_has_no_auth_operation(tmp_path, served):
	handle = served(str(tmp_path / 'n.tsvz'))
	assert _raw(handle.address, b'auth\tx\nlen\n') == b'#2\tunknown operation auth\n0\n#0\n'


@pytest.mark.skipif(os.name != 'posix', reason='removes socket.AF_UNIX to imitate a platform without it')
def test_serve_needs_unix_domain_sockets(tmp_path):
	"""Without Unix-domain sockets, serve refuses before it touches the store or its pointer file."""
	p = str(tmp_path / 'w.tsvz')
	code = ("import socket, sys\ndel socket.AF_UNIX\nsys.path.insert(0, {!r})\nimport TSVZ\n"
			"sys.exit(TSVZ._cliMain(['serve', {!r}]))\n").format(HERE, p)
	r = subprocess.run([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
					   universal_newlines=True, timeout=20)
	assert r.returncode == 1 and 'Unix-domain sockets' in r.stderr
	assert not os.path.exists(p + '.serve') and not os.path.exists(p)


def test_legacy_upper_case_compressed_name_is_rewritten_as_compressed(tmp_path, capsys):
	# A codec suffix counts in any case: mapToFile rewrites DATA.TSV.GZ whole, as it does data.tsv.gz.
	p = str(tmp_path / 'DATA.TSV.GZ')
	d = TSVZ.TSVZed(p, header='key\tvalue')
	d['a'] = ['a', '1']
	d['b'] = ['b', '2']
	d.close()
	d = TSVZ.TSVZed(p, header='key\tvalue')
	del d['a']
	d.mapToFile()
	d.close()
	captured = capsys.readouterr()
	assert 'Failed to write' not in captured.out + captured.err
	assert 'does not end with' not in captured.out + captured.err
	with open(p, 'rb') as f:
		assert 'b\t2' in gzip.decompress(f.read()).decode().splitlines()


def test_spec_a_read_starts_at_the_last_snapshot_part(tmp_path):
	# Spec §19.10.3: a reader may skip the parts before a part that begins with #_snapshot_#.
	# The parts here are crafted so that a skip shows: the snapshot part does not restate a,
	# which a producer may not do (§19.10.2a), but which tells a skip from a full replay.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#h\tv\na\t1\n')
	_touch(p + '.1', b'#h\tv\n#_snapshot_#\nb\t2\n')
	_touch(p + '.2', b'c\t3\n')
	assert _run('read', p) == (0, 'b\t2\nc\t3\n', '')
	load = TSVZ._specLoad(p, '\t')
	assert load.headerLine == '#h\tv' and len(load.infos) == 3 and load.parts == [p, p + '.1', p + '.2']
	# The last snapshot part, compressed too.
	_touch(p + '.2', b'')
	os.remove(p + '.2')
	_touch(p + '.3.gz', gzip.compress(b'#h\tv\n#_SNAPSHOT_#\nd\t4\n'))
	assert _run('read', p) == (0, 'd\t4\n', '')
	os.remove(p + '.3.gz')
	# Not first (after a header comment), or with a value: not a snapshot part.
	for text in (b'b\t2\n#_snapshot_#\n', b'#_snapshot_#\tx\nb\t2\n', b'#h\tv\n#x\n#_snapshot_#\nb\t2\n'):
		_touch(p + '.1', text)
		assert _run('read', p) == (0, 'a\t1\nb\t2\n', ''), text


def test_spec_a_read_that_skips_history_writes_no_constructor_defaults(tmp_path):
	# The skipped parts may have declared defaults (here: and reset them); TSVZed cannot tell, so
	# it leaves the store's defaults as they are.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_defaults_#\tx\na\t1\n#_defaults_#\n')
	_touch(p + '.1', b'#_snapshot_#\n#_version_#\t1\na\t1\n')
	t = TSVZ.TSVZed(p, defaults=['k', 'd'])
	t.close()
	with open(p + '.1', 'rb') as f:
		assert f.read() == b'#_snapshot_#\n#_version_#\t1\na\t1\n'
	lite = TSVZ.TSVZedLite(p, defaults=['k', 'd'])
	lite['b'] = ['b', '2', '3']
	lite.close()
	with open(p + '.1', 'rb') as f:
		assert f.read() == b'#_snapshot_#\n#_version_#\t1\na\t1\nb\t2\t3\n'


def test_spec_writers_refuse_to_write_the_snapshot_marker(tmp_path):
	# Spec §19.10.2: a writer appending records never writes #_snapshot_#; as the first line of
	# a part it would make readers skip every part before it.
	p = str(tmp_path / 'm.tsvz')
	_touch(p, b'a\t1\nb\t2\n')
	_touch(p + '.1', b'')
	t = TSVZ.TSVZed(p)
	for key in ('#_snapshot_#', '#_SNAPSHOT_#'):
		with pytest.raises(ValueError, match='snapshot'):
			t[key] = ''
		with pytest.raises(ValueError, match='snapshot'):
			del t[key]
	t.close()
	with pytest.raises(ValueError, match='snapshot'):
		TSVZ.appendLinesTabularFile(p, [['#_snapshot_#']])
	for args in (('set', p, '#_snapshot_#'), ('delete', p, '#_snapshot_#')):
		status, out, err = _run(*args)
		assert status != 0 and 'snapshot' in err, (args, status, err)
	assert open(p + '.1', 'rb').read() == b''
	assert _run('read', p) == (0, 'a\t1\nb\t2\n', '')


def test_spec_verify_and_parts_see_the_parts_a_snapshot_part_lets_a_read_skip(tmp_path):
	# Spec §19.10.3-4: the skipped parts still belong to the store.
	p = str(tmp_path / 's.tsvz')
	_touch(p, b'#_checksum_crc32_#\na\t1\n#_checksum_crc32_#\t00000000\n')
	_touch(p + '.1', b'#_snapshot_#\nb\t2\n')
	assert _run('read', p) == (0, 'b\t2\n', '')
	status, out, err = _run('verify', p)
	assert status == 4, (out, err)
	status, out, err = _run('parts', p)
	assert status == 0 and len(out.splitlines()) == 2, out


# ==========================================================================
# Writing text that cannot be encoded as UTF-8 fails loudly (errors='strict')
# ==========================================================================
BAD_NAME = 'bad\udcff.txt'  # what os.fsdecode(b'bad\xff.txt') gives
BAD_SUFFIXES = ('.tsv', '.tsvz')


def _hash(suffix):
	return b'#' if suffix == '.tsvz' else b''  # a strict store's header is a comment


def _bytes(path):
	with open(path, 'rb') as f:
		return f.read()


def _expect_unencodable(excinfo, *shown):
	"""The error is a ValueError that names the text and the character, and points at both ways out."""
	message = str(excinfo.value)
	assert isinstance(excinfo.value, ValueError)
	for part in ('cannot write', 'as UTF-8', '\\udcff', '0xff', "errors='replace'") + shown:
		assert part in message, (part, message)
	assert 'bad\\udcff.txt' in message or 'bad\udcff' not in message  # never the raw surrogate


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
@pytest.mark.parametrize('call', ['appendTabularFile', 'appendLinesTabularFile', 'appendTSV'])
def test_append_refuses_an_unencodable_key_and_leaves_the_file(tmp_path, suffix, call):
	p = str(tmp_path / ('s' + suffix))
	_touch(p, b'id\tv\nk\t1\n')
	row = [BAD_NAME, 'x']
	with pytest.raises(ValueError) as e:
		getattr(TSVZ, call)(p, [row] if call == 'appendLinesTabularFile' else row, header='id\tv', strict=False)
	_expect_unencodable(e, 'the key', "'bad\\udcff.txt'")
	assert _bytes(p) == b'id\tv\nk\t1\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_append_names_the_column_of_an_unencodable_value(tmp_path, suffix):
	p = str(tmp_path / ('s' + suffix))
	_touch(p, b'id\tname\nk\t1\n')
	with pytest.raises(ValueError) as e:
		TSVZ.appendLinesTabularFile(p, [['good', 'fine'], ['k2', BAD_NAME]], header='id\tname', strict=False)
	_expect_unencodable(e, "column 2 'name'", "key 'k2'")
	assert _bytes(p) == b'id\tname\nk\t1\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_append_to_a_new_file_creates_nothing_when_the_row_is_refused(tmp_path, suffix):
	p = str(tmp_path / ('n' + suffix))
	with pytest.raises(ValueError):
		TSVZ.appendLinesTabularFile(p, [[BAD_NAME, 'x']], header='id\tv', createIfNotExist=True, strict=False)
	assert not os.path.exists(p)


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_creating_a_file_refuses_an_unencodable_header_and_creates_nothing(tmp_path, suffix):
	p = str(tmp_path / ('h' + suffix))
	with pytest.raises(ValueError) as e:
		TSVZ.appendLinesTabularFile(p, [['k', 'x']], header=['id', BAD_NAME], createIfNotExist=True, strict=False)
	_expect_unencodable(e, 'the header')
	assert not os.path.exists(p)
	with pytest.raises(ValueError):
		TSVZ.readTabularFile(p, header=['id', BAD_NAME], createIfNotExist=True, strict=False)
	assert not os.path.exists(p)


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_clear_refuses_an_unencodable_header_and_keeps_the_rows(tmp_path, suffix):
	p = str(tmp_path / ('c' + suffix))
	_touch(p, b'id\tv\nk\t1\n')
	with pytest.raises(ValueError) as e:
		TSVZ.clearTabularFile(p, header=['id', 'v' + BAD_NAME])
	_expect_unencodable(e, 'the header')
	assert _bytes(p) == b'id\tv\nk\t1\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_scrub_refuses_an_unencodable_header_and_keeps_the_rows(tmp_path, suffix):
	p = str(tmp_path / ('r' + suffix))
	_touch(p, b'id\tv\nk\t1\n')
	with pytest.raises(ValueError):
		TSVZ.scrubTabularFile(p, header=['id', 'v' + BAD_NAME], verifyHeader=False)
	assert _bytes(p) == b'id\tv\nk\t1\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_errors_replace_writes_a_question_mark_as_before(tmp_path, suffix):
	p = str(tmp_path / ('q' + suffix))
	TSVZ.appendLinesTabularFile(p, [[BAD_NAME, 'x']], header='id\tv', createIfNotExist=True, strict=False,
								errors='replace')
	assert _bytes(p) == _hash(suffix) + b'id\tv\nbad?.txt\tx\n'
	TSVZ.appendTabularFile(p, ['b2\udcff', 'y'], errors='replace')
	assert _bytes(p) == _hash(suffix) + b'id\tv\nbad?.txt\tx\nb2?\ty\n'
	q = str(tmp_path / ('q2' + suffix))  # clearing keeps a strict store's own header line, so clear a new file
	TSVZ.clearTabularFile(q, header=['id', 'v\udcff'], errors='replace')
	assert _bytes(q) == _hash(suffix) + b'id\tv?\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_ordinary_non_ascii_text_still_round_trips(tmp_path, suffix):
	p = str(tmp_path / ('u' + suffix))
	rows = [['café', '中文'], ['\U0001f600', 'naïve']]
	TSVZ.appendLinesTabularFile(p, rows, header=['id', 'vé'], createIfNotExist=True, strict=False)
	assert _bytes(p) == (_hash(suffix).decode() + 'id\tvé\ncafé\t中文\n\U0001f600\tnaïve\n').encode('utf-8')
	back = TSVZ.readTabularFile(p, header=['id', 'vé'], strict=False)
	assert [back[k] for k in back] == rows
	t = TSVZ.TSVZed(p, header=['id', 'vé'])
	t['ü'] = ['ü', '☃']
	t.close()
	lite = TSVZ.TSVZedLite(p, header=['id', 'vé'])
	lite['ö'] = ['ö', '\U0001f4a9']
	assert lite['ö'] == ['ö', '\U0001f4a9']
	lite.close()
	back = TSVZ.readTabularFile(p, header=['id', 'vé'], strict=False)
	assert back['ü'] == ['ü', '☃'] and back['ö'] == ['ö', '\U0001f4a9']


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_reading_raw_invalid_bytes_still_replaces_and_warns(tmp_path, capsys, suffix):
	p = str(tmp_path / ('i' + suffix))
	_touch(p, _hash(suffix) + b'id\tv\nraw\xfe.txt\tx\n')
	data = TSVZ.readTabularFile(p, header='id\tv', strict=False)
	assert list(data) == ['raw�.txt']
	what = 'invalid UTF-8' if suffix == '.tsvz' else 'invalid utf8'
	assert _tsvz_warnings(capsys) == ['TSVZ warning: %s: %s replaced with U+FFFD (line 2)' % (p, what)]


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzed_set_refuses_an_unencodable_key_at_once(tmp_path, suffix):
	p = str(tmp_path / ('z' + suffix))
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.01)
	t['ok'] = ['ok', '1']
	with pytest.raises(ValueError) as e:
		t[BAD_NAME] = [BAD_NAME, 'x']
	_expect_unencodable(e, 'the key')
	with pytest.raises(ValueError) as e:
		t['k2'] = ['k2', BAD_NAME]
	_expect_unencodable(e, "column 2 'v'")
	assert list(t) == ['ok'] and t.correctColumnNum == 2
	t['after'] = ['after', '2']  # the store is still usable
	t.close()
	t.appendThread.join(10)  # (close() returns once _workerDone is set, which is just before the thread ends)
	assert t.appendThread.is_alive() is False
	assert _bytes(p) == _hash(suffix) + b'id\tv\nok\t1\nafter\t2\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzed_refuses_an_unencodable_header_before_it_starts(tmp_path, suffix):
	p = str(tmp_path / ('zh' + suffix))
	before = threading.active_count()
	with pytest.raises(ValueError) as e:
		TSVZ.TSVZed(p, header=['id', BAD_NAME])
	_expect_unencodable(e, 'the header')
	assert not os.path.exists(p)
	assert threading.active_count() == before


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
@pytest.mark.parametrize('cls', ['TSVZed', 'TSVZedLite'])
def test_tsvzed_and_lite_errors_replace_write_a_question_mark(tmp_path, suffix, cls):
	p = str(tmp_path / ('r' + suffix))
	t = getattr(TSVZ, cls)(p, header='id\tv', errors='replace')
	t[BAD_NAME] = [BAD_NAME, 'x']
	t.close()
	assert _bytes(p) == _hash(suffix) + b'id\tv\nbad?.txt\tx\n'


def test_tsvzed_spec_marker_with_an_unencodable_value_is_refused(tmp_path):
	p = str(tmp_path / 'm.tsvz')
	t = TSVZ.TSVZed(p, append_check_delay=0.01)
	with pytest.raises(ValueError):
		t['#_defaults_#'] = ['#_defaults_#', BAD_NAME]
	assert t.defaults == ['#_defaults_#']
	t.close()
	assert _bytes(p) == b''


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzedlite_set_refuses_an_unencodable_key_and_changes_nothing(tmp_path, suffix):
	p = str(tmp_path / ('l' + suffix))
	lite = TSVZ.TSVZedLite(p, header='id\tv')
	lite['ok'] = ['ok', '1']
	before = _bytes(p)
	with pytest.raises(ValueError) as e:
		lite[BAD_NAME] = [BAD_NAME, 'x']
	_expect_unencodable(e, 'the key')
	with pytest.raises(ValueError) as e:
		lite['k2'] = ['k2', BAD_NAME]
	_expect_unencodable(e, "column 2 'v'")
	assert _bytes(p) == before and list(lite) == ['ok']
	lite.close()


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzedlite_refuses_an_unencodable_header_and_creates_nothing(tmp_path, suffix):
	p = str(tmp_path / ('lh' + suffix))
	with pytest.raises(ValueError) as e:
		TSVZ.TSVZedLite(p, header=['id', BAD_NAME])
	_expect_unencodable(e, 'the header')
	assert not os.path.exists(p)


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_cli_set_with_an_unencodable_argument_says_so_and_exits_non_zero(tmp_path, suffix):
	p = str(tmp_path / ('cli' + suffix))
	_touch(p, b'a\t1\n')
	for args in (('set', p, BAD_NAME, 'x'), ('set', p, 'k', BAD_NAME), ('append', p, 'k', BAD_NAME)):
		status, out, err = _run(*args)
		assert status == 1 and out == '', (args, status, out, err)
		assert 'cannot write' in err and '\\udcff' in err and 'Traceback' not in err, err
		assert _bytes(p) == b'a\t1\n'
	assert _run('set', p, 'café', '中')[0] == 0
	assert _run('get', p, 'café')[1] == 'café\t中\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_cli_lookup_of_an_undecodable_argument_still_names_u_fffd(tmp_path, suffix):
	p = str(tmp_path / ('look' + suffix))
	_touch(p, b'\xff\t1\n')
	assert _run('get', p, '\udcff')[1] == '�\t1\n'  # the reader reads the byte as U+FFFD


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzclient_refuses_an_unencodable_write_and_sends_nothing(tmp_path, suffix):
	p = str(tmp_path / ('cl' + suffix))
	c = TSVZ.TSVZClient(p)
	c['ok'] = ['ok', '1']
	before = _bytes(p)
	with pytest.raises(ValueError) as e:
		c[BAD_NAME] = [BAD_NAME, 'x']
	_expect_unencodable(e)
	assert _bytes(p) == before
	c2 = TSVZ.TSVZClient(p, errors='replace')
	c2[BAD_NAME] = [BAD_NAME, 'x']
	assert b'bad?.txt\tx\n' in _bytes(p)


# --- review fixes -----------------------------------------------------------
def _stop(t):
	t.shutdownEvent.set()
	t.appendThread.join()


def test_tsvzed_legacy_commit_keeps_the_good_rows_around_a_refused_one(tmp_path, capsys):
	p = str(tmp_path / 'q.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=5, rewrite_on_load=False)
	t['x'] = ['x', '1']
	t['a'] = ['a', '1']
	t['y'] = ['y', '1']
	t['a'][1] = BAD_NAME  # in place: no __setitem__ sees it
	t.commitAppendToFile()
	assert _bytes(p) == b'id\tv\nx\t1\ny\t1\n'
	assert not t.appendQueue
	assert t.dirty  # a rewrite stores the row once it can be
	assert 'cannot write' in capsys.readouterr().out
	t['a'][1] = 'fixed'
	t.hardMapToFile()
	assert _bytes(p) == b'id\tv\nx\t1\ny\t1\na\tfixed\n'  # (5.5: the file's lines kept, memory's row appended)
	_stop(t)


class _FlipList(list):
	"""A row another thread changes between the check and the write: the first read is good, later ones are not."""
	reads = 0

	def __iter__(self):
		type(self).reads += 1
		return iter(['a', '1'] if type(self).reads == 1 else ['a', BAD_NAME])


@pytest.mark.parametrize('method', ['hardMapToFile', 'mapToFile'])
def test_tsvzed_legacy_rewrite_checks_everything_before_it_touches_the_file(tmp_path, capsys, method):
	# A row that cannot be written refuses the rewrite before the file is touched; one that another thread changes
	# in place after the rewrite took its snapshot of the cells is written as the snapshot has it: the cells are
	# read once, checked, and encoded again from the snapshot as they are written.
	p = str(tmp_path / 'r.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=5, rewrite_on_load=False)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	before = _bytes(p)
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	with pytest.raises(ValueError):
		getattr(t, method)()
	assert _bytes(p) == before  # not emptied
	_FlipList.reads = 0
	OrderedDict.__setitem__(t, 'a', _FlipList(['a', 'changed']))  # (5.5: a row memory must write; it reads ['a', '1'])
	capsys.readouterr()
	getattr(t, method)()
	assert 'Refused' not in capsys.readouterr().out and _FlipList.reads == 1
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == {'a': ['a', '1'], 'b': ['b', '2']} and not t.dirty
	_stop(t)


# A superseded row ('ok' twice) makes the store dirty on load, so rewrite_on_load has something to rewrite.
LEGACY_KEY_ROW = b'id\tv\nr\xe9sum\xe9\t1\nok\t1\nok\t2\n'  # the first key is not ASCII: it reads as 'r\ufffdsum\ufffd'
LEGACY_CELL_ROW = b'id\tv\nk\tr\xe9sum\xe9\nok\t1\nok\t2\n'  # so is the value of k


def _must_write_fffd(t):
	"""5.5: a rewrite of a healthy file copies a line it cannot encode, so a refusal needs a row memory must write: the
	U+FFFD row of LEGACY_KEY_ROW (or LEGACY_CELL_ROW), changed in place. The file still reads as it did."""
	key = 'r\ufffdsum\ufffd' if dict.__contains__(t, 'r\ufffdsum\ufffd') else 'k'
	OrderedDict.__getitem__(t, key)[1] += '0'
	return t


def _open_refused(p, **kwargs):
	"""A TSVZed whose open-time rewrite (rewrite_on_load: rewrite(force=True)) is refused, as 5.4's was for the U+FFFD
	row of the file; 5.5 refuses it for that row changed in place (_must_write_fffd)."""
	# (rewrite_interval is set after the row changes: the file is dirty at open, and with the interval already set and
	# the file older than it, the writer's first tick rewrote it before the row changed, leaving nothing to refuse)
	interval = kwargs.pop('rewrite_interval', None)
	t = TSVZ.TSVZed(p, rewrite_on_load=False, rewrite_interval=0, **kwargs)
	_must_write_fffd(t)
	if interval is not None:
		t.rewrite_interval = interval
	t.rewrite(force=True)
	return t


def test_tsvzed_with_a_legacy_encoding_rewrites_a_file_keeping_a_line_it_cannot_decode_byte_for_byte(tmp_path, capsys):
	# U+FFFD is what reading puts for an undecodable byte; ASCII lacks it, and writing '?' would lose the
	# bytes and rename the key. 5.5: a rewrite of a healthy file copies the line (rewrite_on_load is on by default),
	# so nothing is refused and nothing is lost.
	compacted = b'id\tv\nr\xe9sum\xe9\t1\nok\t2\n'
	p = str(tmp_path / 'e.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', append_check_delay=0.01, rewrite_on_load=True)
	out = capsys.readouterr().out
	assert 'Refused' not in out and 'Traceback' not in out, out
	assert _bytes(p) == compacted
	assert t['r�sum�'] == ['r�sum�', '1'] and t['ok'] == ['ok', '2']
	t.rewrite(force=True)
	for method in (t.hardMapToFile, t.mapToFile):
		method()
	assert _bytes(p) == compacted
	t['new'] = ['new', '3']  # a row that can be written is appended as ever
	assert _wait_for(lambda: _bytes(p) == compacted + b'new\t3\n')
	_must_write_fffd(t)  # memory must write the row now: that rewrite is refused
	with pytest.raises(TSVZ.TSVZEncodeError, match='U\\+FFFD'):
		t.hardMapToFile()
	assert _bytes(p) == compacted + b'new\t3\n'
	OrderedDict.__getitem__(t, 'r\ufffdsum\ufffd')[1] = '1'
	t.close()
	assert _bytes(p) == compacted + b'new\t3\n'
	assert 'Traceback' not in capsys.readouterr().out


@pytest.mark.parametrize('how', ['fix', 'remove'])
def test_tsvzed_with_a_legacy_encoding_rewrites_the_rest_and_the_bad_row_once_fixed_or_removed(tmp_path, capsys, how):
	# 5.5: the open's rewrite copies the line it cannot encode (nothing is refused); a fix or a delete is then written.
	p = str(tmp_path / (how + '.tsv'))
	_touch(p, LEGACY_CELL_ROW)
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', append_check_delay=0.005, rewrite_interval=0.05, rewrite_on_load=True)
	assert 'Refused' not in capsys.readouterr().out and _bytes(p) == b'id\tv\nk\tr\xe9sum\xe9\nok\t2\n'
	time.sleep(0.3)
	assert _bytes(p) == b'id\tv\nk\tr\xe9sum\xe9\nok\t2\n' and 'Refused' not in capsys.readouterr().out
	if how == 'fix':
		t['k'] = ['k', 'fixed']
	else:
		del t['k']
	expected = b'id\tv\nk\tfixed\nok\t2\n' if how == 'fix' else b'id\tv\nok\t2\n'
	rows = lambda: b'\n'.join(line.rstrip() for line in _bytes(p).split(b'\n'))  # an in-place rewrite pads a shorter line
	assert _wait_for(lambda: rows() == expected, 4), _bytes(p)
	_stop(t)


@pytest.mark.parametrize('how', ['delete', 'update', 'pop', 'popitem', 'lone key'])
def test_tsvzed_with_a_legacy_encoding_refuses_to_name_a_key_it_read_as_u_fffd(tmp_path, how):
	# The tombstone or update of 'r�' would be written as 'r?', a key nobody can name again.
	p = str(tmp_path / 'n.tsv')
	original = b'id\tv\nok\t2\nr\xe9\t1\n'
	_touch(p, original)
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', append_check_delay=0.01, rewrite_on_load=False)
	key = 'r�'
	with pytest.raises(ValueError) as e:
		if how == 'delete':
			del t[key]
		elif how == 'update':
			t[key] = [key, '9']
		elif how == 'pop':
			t.pop(key)
		elif how == 'popitem':
			t.popitem()
		else:
			t[key] = key
	assert isinstance(e.value, TSVZ.TSVZEncodeError)
	assert 'U+FFFD' in str(e.value) and 'ASCII' in str(e.value), e.value
	assert t[key] == [key, '1'] and list(t) == ['ok', key]
	time.sleep(0.1)
	assert _bytes(p) == original
	t.close()
	assert _bytes(p) == original


def test_a_legacy_encoding_refuses_a_u_fffd_the_caller_gives(tmp_path):
	p = str(tmp_path / 'c.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', encoding='cp1252', append_check_delay=0.01)
	with pytest.raises(ValueError) as e:
		t['k'] = ['k', 'a�b']
	assert 'U+FFFD' in str(e.value) and 'CP1252' in str(e.value)
	assert 'k' not in t
	with pytest.raises(ValueError):
		TSVZ.appendTabularFile(p, ['k', 'a�b'], encoding='cp1252')
	t.close()
	assert _bytes(p) == b'id\tv\n'
	u = str(tmp_path / 'u.tsv')
	t = TSVZ.TSVZed(u, header='id\tv', append_check_delay=0.01)  # UTF-8 can write it
	t['k'] = ['k', 'a�b']
	t.close()
	assert b'a\xef\xbf\xbdb' in _bytes(u)


@pytest.mark.parametrize('bad', ['Replace', None, 3, 'nonesuch'])
def test_errors_is_checked_where_it_is_given(tmp_path, bad):
	p = str(tmp_path / 'v.tsv')
	exc = (ValueError, TypeError)
	with pytest.raises(exc):
		TSVZ.TSVZed(p, errors=bad)
	with pytest.raises(exc):
		TSVZ.TSVZedLite(p, errors=bad)
	with pytest.raises(exc):
		TSVZ.appendTabularFile(p, ['a', '1'], createIfNotExist=True, errors=bad)
	with pytest.raises(exc):
		TSVZ.clearTabularFile(p, errors=bad)
	with pytest.raises(exc):
		TSVZ.scrubTabularFile(p, errors=bad)
	with pytest.raises(exc):
		TSVZ.TSVZClient(p, errors=bad)
	assert not os.path.exists(p)


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_reads_of_a_key_that_cannot_exist_agree_with_and_without_a_handler(tmp_path, served, mode):
	p = str(tmp_path / 'c.tsvz')
	if mode == 'served':
		if not hasattr(__import__('socket'), 'AF_UNIX'):
			pytest.skip('Unix sockets')
		served(p)
	c = TSVZ.TSVZClient(p)
	c['ok'] = ['ok', '1']
	assert (BAD_NAME in c) is False
	assert c.get(BAD_NAME, 'dflt') == 'dflt'
	t = TSVZ.TSVZed(p, append_check_delay=0.01)  # a missing key reads as the (here empty) defaults, for both
	assert c[BAD_NAME] == t[BAD_NAME] == [BAD_NAME, '']
	_stop(t)
	del c[BAD_NAME]  # no such key: not an error
	assert c.pop(BAD_NAME, 'dflt') == 'dflt'
	with pytest.raises(KeyError):
		c.pop(BAD_NAME)
	assert 'ok' in c
	c.close()


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_takes_the_errors_handlers_it_accepts(tmp_path, served, mode):
	p = str(tmp_path / 'e.tsvz')
	if mode == 'served':
		if not hasattr(__import__('socket'), 'AF_UNIX'):
			pytest.skip('Unix sockets')
		served(p)
	for name, handler in (('r', 'replace'), ('s', 'surrogateescape'), ('b', 'backslashreplace')):
		c = TSVZ.TSVZClient(p, errors=handler)
		c[name] = [name, BAD_NAME]
		assert c[name][1].startswith('bad')
		c.close()


def test_tsvzed_compressed_legacy_file_keeps_monitoring_after_a_rewrite(tmp_path):
	p = str(tmp_path / 'z.tsv.gz')
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=5)
	t['a'] = ['a', '1']
	assert t.monitor_external_changes
	t.mapToFile()
	assert t.monitor_external_changes
	_stop(t)


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_tsvzedlite_refuses_unencodable_defaults_when_they_are_given(tmp_path, suffix):
	lite = TSVZ.TSVZedLite(str(tmp_path / ('d' + suffix)), header='id\tv')
	with pytest.raises(ValueError) as e:
		lite[TSVZ.DEFAULTS_INDICATOR_KEY] = [TSVZ.DEFAULTS_INDICATOR_KEY, BAD_NAME]
	_expect_unencodable(e, 'the defaults line')
	lite['a'] = ['a', '1']  # not blamed on a cell the caller never gave


def test_errors_survive_a_copy_a_pickle_and_fromkeys(tmp_path):
	import pickle
	p = str(tmp_path / 'p.tsv')
	lite = TSVZ.TSVZedLite(p, header='id\tv', errors='replace')
	assert pickle.loads(pickle.dumps(lite)).errors == 'replace'
	lite2 = TSVZ.TSVZedLite.fromkeys(['x'], ['x', 'y'], fileName=str(tmp_path / 'f.tsv'), header='id\tv', errors='replace')
	assert lite2.errors == 'replace'
	lite2[BAD_NAME] = [BAD_NAME, 'z']
	lite.close() if hasattr(lite, 'close') else None
	t = TSVZ.TSVZed.fromkeys(['x'], ['x', 'y'], fileName=str(tmp_path / 'g.tsv'), errors='replace')
	assert t.errors == 'replace'
	_stop(t)


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
@pytest.mark.parametrize('extra', [(), ('--x-header', 'id\tv')])
def test_cli_refused_setdefault_creates_nothing(tmp_path, suffix, extra):
	p = str(tmp_path / ('sd' + suffix))
	status, out, err = _run('setdefault', p, 'k', BAD_NAME, *extra)
	assert status == 1 and out == '', (status, out, err)
	assert 'cannot write' in err and '\\udcff' in err and 'Traceback' not in err, err
	assert not os.path.exists(p) and os.listdir(str(tmp_path)) == []
	status, out, err = _run('setdefault', p, 'k', 'v', '--x-header', 'id\tv' + BAD_NAME)
	assert status == 1 and 'cannot write' in err and os.listdir(str(tmp_path)) == [], err
	_touch(p, b'a\t1\n')
	assert _run('setdefault', p, 'k', BAD_NAME)[0] == 1
	assert _bytes(p) == b'a\t1\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_cli_setdefault_and_lone_set_find_the_key_a_reader_reads(tmp_path, suffix):
	p = str(tmp_path / ('live' + suffix))
	_touch(p, b'\xff\t1\ns\t2\n')
	assert _run('has', p, '\udcff')[0] == 0
	status, out, err = _run('setdefault', p, '\udcff', 'new')  # live: its row, nothing written
	assert (status, out) == (0, '\ufffd\t1\n') and err.count('U+FFFD') == 1, err
	assert _run('setdefault', p, 's', BAD_NAME)[0] == 0  # live: the value is not written
	assert _run('set', p, '\udcff')[0] == 0  # a lone key is a delete, as 'delete' does
	assert _run('has', p, '�')[0] != 0
	assert _run('get', p, 's')[1] == 's\t2\n'


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
@pytest.mark.parametrize('op', ['clear', 'delete'])
def test_cli_clear_and_delete_refuse_a_header_that_is_not_utf8(tmp_path, suffix, op):
	p = str(tmp_path / ('hd' + suffix))
	argv = (op, p) + (('k',) if op == 'delete' else ()) + ('--x-header', 'id\tv' + BAD_NAME)
	status, out, err = _run(*argv)
	assert status == 1 and 'cannot write' in err and 'Traceback' not in err, (status, err)
	assert os.listdir(str(tmp_path)) == []


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_cli_setdefault_through_a_handler_looks_up_as_a_reader_reads(tmp_path, served):
	p = str(tmp_path / 'h.tsvz')
	_touch(p, b'\xff\t1\n')
	served(p)
	status, out, err = _run('setdefault', p, '\udcff', 'new')  # one get through the handler (see _cliSetdefaultLookup)
	assert (status, out, err) == (0, '�\t1\n', '')
	status, out, err = _run('setdefault', p, 'k', BAD_NAME)
	assert status == 1 and 'cannot write' in err, err
	assert _run('has', p, 'k')[0] != 0


# --- second review round: the rewrite takes its snapshot under the lock ----------
@pytest.mark.parametrize('method', ['hardMapToFile', 'mapToFile'])
def test_tsvzed_legacy_rewrite_does_not_cut_a_row_the_writer_appends_after_its_snapshot(tmp_path, monkeypatch, method):
	p = str(tmp_path / 'race.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.001, rewrite_on_load=False)
	t['a'] = ['a', '1']
	assert _wait_for(lambda: b'a\t1' in _bytes(p))
	original = TSVZ._openUntruncated
	state = {'done': False}

	def opening(fileName):
		if not state['done']:
			state['done'] = True
			t['late'] = ['late', '2']  # another thread sets a key just before the file is cut
			_wait_for(lambda: not t.appendQueue, 0.3)  # the writer must not get in before the rewrite is done
		return original(fileName)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	getattr(t, method)()
	monkeypatch.undo()
	assert state['done']
	assert _wait_for(lambda: b'late\t2' in _bytes(p)), _bytes(p)
	_stop(t)
	u = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.01, rewrite_on_load=False)
	assert dict(u) == {'a': ['a', '1'], 'late': ['late', '2']}
	_stop(u)


def test_tsvzed_legacy_concurrent_sets_survive_repeated_rewrites(tmp_path):
	# A rewrite in one thread and sets in another: no row set meanwhile is lost, whether the rewrite
	# reloads (an append of its own is not an external change), cuts the file, or fixes it in place.
	p = str(tmp_path / 'many.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.0005, rewrite_on_load=False)
	stop = threading.Event()

	def setter():
		i = 0
		while not stop.is_set() and i < 1500:
			t['k%d' % i] = ['k%d' % i, str(i)]
			i += 1
			if i % 10 == 0:
				time.sleep(0.001)
		state['count'] = i

	state = {}
	thread = threading.Thread(target=setter)
	thread.start()
	rewrites = [lambda: t.rewrite(force=True), t.hardMapToFile, t.mapToFile]
	n = 0
	while thread.is_alive():
		rewrites[n % 3]()
		n += 1
	thread.join()
	t.close()
	u = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.01, rewrite_on_load=False)
	assert len(u) == state['count'], (len(u), state['count'])
	_stop(u)


@pytest.mark.parametrize('method', ['mapToFile', 'hardMapToFile'])
def test_tsvzed_legacy_refused_rewrite_does_not_delay_reloading_an_external_change(tmp_path, method):
	p = str(tmp_path / 'g.tsv')
	_touch(p, LEGACY_CELL_ROW)
	t = _open_refused(p, header='id\tv', encoding='ascii', rewrite_interval=30, append_check_delay=0.01)  # its rewrite_on_load is refused
	with pytest.raises(TSVZ.TSVZEncodeError):
		getattr(t, method)()  # refused
	assert t._refusedAt is not None
	with open(p, 'ab') as f:  # another process appends
		f.write(b'ext\t9\n')
	assert _wait_for(lambda: 'ext' in t, 2.5), 'the external row was not reloaded while the refusal was pending'
	_stop(t)


def test_tsvzed_legacy_refusal_is_timed_on_the_monotonic_clock(tmp_path, monkeypatch):
	p = str(tmp_path / 'm.tsv')
	_touch(p, LEGACY_CELL_ROW)
	t = _open_refused(p, header='id\tv', encoding='ascii', rewrite_interval=0.05, append_check_delay=5)
	assert t._refusedAt is not None and t.dirty  # its rewrite_on_load is refused
	calls = []
	original = t._mapToFile  # what rewrite() calls
	t._mapToFile = lambda *args, **kwargs: calls.append(1) or original(*args, **kwargs)
	real = time.time
	monkeypatch.setattr(TSVZ.time, 'time', lambda: real() + 3600)  # the wall clock jumps forward an hour
	time.sleep(0.1)
	t.rewrite()
	assert calls == []  # still inside the retry window: it is not the wall clock that counts
	_stop(t)


def test_tsvzed_fromkeys_passes_verbose_as_verbose_and_keeps_monitoring_on(tmp_path):
	# verbose used to land in the tenth positional parameter, monitor_external_changes
	for suffix in ('.tsv', '.tsvz'):
		t = TSVZ.TSVZed.fromkeys(['a', 'b'], ['x', 'y'], fileName=str(tmp_path / ('fk' + suffix)), header='id\tv\tw',
								 verbose=False, rewrite_on_load=False, rewrite_interval=0, append_check_delay=0.01)
		assert t.monitor_external_changes is True and t.verbose is False
		assert t.rewrite_interval == 0 and t.append_check_delay == 0.01 and t.rewrite_on_load is False
		_stop(t)
	t = TSVZ.TSVZed.fromkeys(['a'], ['x', 'y'], fileName=str(tmp_path / 'fv.tsv'), header='id\tv\tw', verbose=True)
	assert t.verbose is True and t.monitor_external_changes is True
	_stop(t)


# --- second review round: scrub looks at everything before it clears; a cut cell is not written ---------
SCRUB_ROWS = b'key\tv1\tv2\nk1\tx\t\nk2\ty\tz\n'


def test_legacy_scrub_never_writes_the_defaults_a_caller_read_with_so_it_cannot_refuse_them(tmp_path):
	# 5.5: a scrub copies the file's lines; the caller's defaults are never written into rows (5.4 wrote them, and
	# refused defaults it could not encode).
	p = str(tmp_path / 'a.tsv')
	_touch(p, SCRUB_ROWS)
	view = TSVZ.scrubTabularFile(p, header='key\tv1\tv2', defaults=['', '', BAD_NAME])
	assert view['k1'] == ['k1', 'x', BAD_NAME]  # (k1's empty v2 takes the default when read)
	assert _bytes(p) == SCRUB_ROWS


def test_legacy_scrub_with_a_legacy_encoding_copies_a_line_it_cannot_decode_byte_for_byte(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'k\t\x81\nj\t1\nj\t2\n')  # 0x81 is undefined in cp1252: it reads as U+FFFD, which cp1252 lacks
	assert TSVZ.scrubTabularFile(p, encoding='cp1252') == {'k': ['k', '\ufffd'], 'j': ['j', '2']}
	assert _bytes(p) == b'k\t\x81\nj\t2\n'  # 5.5: the line is copied, never encoded again, so nothing refuses


def test_legacy_scrub_checks_a_header_it_keeps_and_a_header_it_writes(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, SCRUB_ROWS)
	# the file's own header is kept, so an argument that cannot be written is not written either
	TSVZ.scrubTabularFile(p, header='key\tv1\tv2é' + BAD_NAME, verifyHeader=True)
	assert _bytes(p) == SCRUB_ROWS


def test_cli_scrub_with_defaults_that_are_not_utf8_leaves_the_rows(tmp_path):
	# 5.5: the defaults a scrub reads with are never written, so they cannot refuse it; the rows stay as they were.
	p = str(tmp_path / 'c.tsv')
	_touch(p, SCRUB_ROWS)
	status, out, err = _run('--x-defaults', 'k\t\t' + BAD_NAME, 'scrub', p)
	assert status == 0 and 'Traceback' not in err, err
	assert _bytes(p) == SCRUB_ROWS


@pytest.mark.parametrize('create', [False, True])
def test_append_lines_checks_every_cell_it_writes_a_wider_row_included(tmp_path, create):
	# 5.5: a row wider than the header is written whole (writes never cut), so every one of its cells is checked.
	p = str(tmp_path / 'cut.tsv')
	if not create:
		_touch(p, b'key\tval\n')
	with pytest.raises(ValueError):
		TSVZ.appendLinesTabularFile(p, [['k', 'v', 'extra' + BAD_NAME], ['j', 'w']], header='key\tval', createIfNotExist=create)
	assert not os.path.exists(p) or _bytes(p) in (b'', b'key\tval\n')
	TSVZ.appendLinesTabularFile(p, [['k', 'v', 'extra'], ['j', 'w']], header='key\tval', createIfNotExist=True)
	assert _bytes(p) == b'key\tval\nk\tv\textra\nj\tw\n'
	with pytest.raises(ValueError) as e:
		TSVZ.appendLinesTabularFile(p, [['z', BAD_NAME, 'extra']], header='key\tval')
	assert "column 2 'val'" in str(e.value)
	assert _bytes(p) == b'key\tval\nk\tv\textra\nj\tw\n'


@pytest.mark.parametrize('cls', ['TSVZed', 'TSVZedLite'])
def test_setitem_checks_every_cell_of_a_row_wider_than_the_column_count(tmp_path, cls):
	p = str(tmp_path / 'cut.tsv')
	kwargs = {'append_check_delay': 0.01, 'rewrite_on_load': False} if cls == 'TSVZed' else {}
	t = getattr(TSVZ, cls)(p, header='key\tval', correctColumnNum=2, strict=False, **kwargs)
	with pytest.raises(TSVZ.TSVZEncodeError):
		t['k'] = ['k', 'v', 'extra' + BAD_NAME]  # 5.5: the third cell is written (writes never cut), so it is checked
	assert 'k' not in t
	t['k'] = ['k', 'v', 'extra']
	assert t['k'] == ['k', 'v', 'extra']
	with pytest.raises(TSVZ.TSVZEncodeError):
		t['j'] = ['j', BAD_NAME, 'extra']
	assert 'j' not in t
	if cls == 'TSVZed':
		_stop(t)
	else:
		t.fileObj.close()
	assert _bytes(p) == b'key\tval\nk\tv\textra\n'


@pytest.mark.parametrize('cls', ['TSVZed', 'TSVZedLite'])
def test_a_refused_row_leaves_the_column_count_unset(tmp_path, cls):
	p = str(tmp_path / 'n.tsv')
	kwargs = {'append_check_delay': 0.01, 'rewrite_on_load': False} if cls == 'TSVZed' else {}
	t = getattr(TSVZ, cls)(p, **kwargs)
	assert t.correctColumnNum == -1
	with pytest.raises(TSVZ.TSVZEncodeError):
		t['k'] = ['k', BAD_NAME]
	assert t.correctColumnNum == -1 and len(t) == 0
	t['j'] = ['j', '1', '2']
	assert t.correctColumnNum == 3
	if cls == 'TSVZed':
		_stop(t)


# --- second review round: a .tsvz clear or scrub looks only at what it writes -------------------------
def test_spec_clear_and_scrub_do_not_refuse_a_header_argument_the_store_does_not_take(tmp_path):
	# The store has its own header line, which is kept: an argument that could not be written is not written.
	p = str(tmp_path / 'h.tsvz')
	for operation in ('clear', 'scrub'):
		_touch(p, b'#id\tv\nk\t1\n')
		getattr(TSVZ, operation + 'TabularFile')(p, header=['id', 'v' + BAD_NAME])
		assert _bytes(p) == (b'#id\tv\n' if operation == 'clear' else b'#id\tv\n#_version_#\t1\nk\t1\n')
	_touch(p, b'#id\tv\nk\t1\n')
	assert _run('--x-header', 'id\tv' + BAD_NAME, 'clear', p) == (0, '', '')
	assert _bytes(p) == b'#id\tv\n'
	_touch(p, b'#id\tv\nk\t1\n')
	assert _run('--x-header', 'id\tv' + BAD_NAME, 'scrub', p)[0] == 0
	# a store without one gets it written, and is refused when it cannot be
	_touch(p, b'k\t1\n')
	for operation in ('clear', 'scrub'):
		with pytest.raises(ValueError) as e:
			getattr(TSVZ, operation + 'TabularFile')(p, header=['id', 'v' + BAD_NAME])
		assert 'the header' in str(e.value)
		assert _bytes(p) == b'k\t1\n'


def test_spec_scrub_names_a_refused_cell_and_keeps_no_copy_of_a_part_it_did_not_touch(tmp_path):
	p = str(tmp_path / 'd.tsvz')
	raw = b'k\tv\n\0\0\0j\tw\n'  # damaged: a scrub keeps the original as d.tsvz.damaged-<time> before it rewrites
	_touch(p, raw)
	with pytest.raises(TSVZ.TSVZEncodeError) as e:
		TSVZ.scrubTabularFile(p, taskDic={'z': ['z', BAD_NAME]})
	assert "column 2 of key 'z'" in str(e.value) and 'k\\tv' not in str(e.value), e.value
	assert _bytes(p) == raw and os.listdir(str(tmp_path)) == ['d.tsvz']
	TSVZ.scrubTabularFile(p, taskDic={'z': ['z', 'fine']})
	assert any(n.startswith('d.tsvz.damaged-') for n in os.listdir(str(tmp_path)))


# --- second review round: TSVZClient answers for a key no store holds as TSVZed does ------------------
def _client(p, served, mode, **kwargs):
	if mode == 'served':
		if not hasattr(__import__('socket'), 'AF_UNIX'):
			pytest.skip('Unix sockets')
		served(p)
	return TSVZ.TSVZClient(p, **kwargs)


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_setdefault_of_a_live_key_ignores_a_default_it_could_not_write(tmp_path, served, mode):
	p = str(tmp_path / 'q.tsvz')
	_touch(p, b'k\tv\n')
	c = _client(p, served, mode)
	assert c.setdefault('k', ['k', 'x' + BAD_NAME]) == ['k', 'v']  # as TSVZed, TSVZedLite and the CLI
	assert c.setdefault('k ', ['k ', BAD_NAME]) == ['k', 'v']
	with pytest.raises(TSVZ.TSVZEncodeError):  # not live: the write is refused, nothing is written
		c.setdefault('new', ['new', BAD_NAME])
	with pytest.raises(TSVZ.TSVZEncodeError):
		c.setdefault(BAD_NAME, [BAD_NAME, 'x'])
	assert 'new' not in c and len(c) == 1
	c.close()
	assert _bytes(p) == b'k\tv\n'


DEFAULTS_STORE = b'#_return_defaults_when_missing_#\ttrue\n#_defaults_#\tD\nk\tv\n'


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_reads_a_key_that_cannot_exist_as_a_missing_key_of_the_store(tmp_path, served, mode):
	p = str(tmp_path / 'r.tsvz')
	_touch(p, DEFAULTS_STORE)
	t = TSVZ.TSVZed(p, append_check_delay=0.01)
	l = TSVZ.TSVZedLite(p)
	c = _client(p, served, mode)
	key = 'z' + BAD_NAME[3:]
	assert t[key] == l[key] == [key, 'D']
	assert c[key] == [key, 'D']  # the store returns its defaults for a missing key (§14.5)
	assert c['plain'] == ['plain', 'D']
	assert (key in c, c.get(key, 'dflt')) == (key in t, t.get(key, 'dflt')) == (False, 'dflt')
	c.close()
	_stop(t)


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_reads_a_key_that_cannot_exist_as_a_missing_key_without_defaults(tmp_path, served, mode):
	p = str(tmp_path / 'n.tsvz')
	raw = b'#_return_defaults_when_missing_#\tfalse\nk\tv\n'
	_touch(p, raw)
	c = _client(p, served, mode)
	key = 'z' + BAD_NAME[3:]
	with pytest.raises(KeyError):
		c[key]
	with pytest.raises(KeyError):
		c.pop(key)
	assert c.pop(key, 'dflt') == 'dflt'
	del c[key]
	c.close()
	assert _bytes(p) == raw


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_errors_replace_reads_deletes_and_pops_the_key_it_wrote(tmp_path, served, mode):
	p = str(tmp_path / 'e.tsvz')
	_touch(p, b'x\t0\n')
	c = _client(p, served, mode, errors='replace')
	c['k\udcff'] = ['k\udcff', 'v']  # stores 'k?'
	assert c['k\udcff'] == ['k?', 'v'] and 'k\udcff' in c and c.get('k\udcff') == ['k?', 'v']
	del c['k\udcff']  # TSVZed under errors='replace' writes the tombstone of 'k?' too
	assert 'k?' not in c and 'k\udcff' not in c
	c['j\udcff'] = ['j\udcff', 'w']
	assert c.pop('j\udcff') == ['j?', 'w']
	assert list(c.keys()) == ['x']
	c.close()
	assert _bytes(p) == b'x\t0\nk?\tv\nk?\nj?\tw\nj?\n'


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_cli_routed_setdefault_is_one_atomic_request(tmp_path, served, monkeypatch):
	p = str(tmp_path / 'one.tsvz')
	_touch(p, b'\xff\t1\n')
	served(p)
	sent = []
	request = TSVZ._ServeConnection.request

	def spy(self, line, bulk=None):
		sent.append(line.split('\t')[0:3])
		return request(self, line, bulk)

	monkeypatch.setattr(TSVZ._ServeConnection, 'request', spy)
	assert _run('setdefault', p, 'new', 'v') == (0, 'new\tv\n', '')
	assert [line[1] if line[0].startswith('--') else line[0] for line in sent] == ['setdefault']  # no probe first
	del sent[:]
	# Arguments that hold a byte a request cannot carry: such a setdefault never writes, so it is one get of
	# KEY as a reader reads it (U+FFFD for the byte), answered by the handler; a missing KEY is then refused.
	assert _run('setdefault', p, '\udcff', 'ignored' + BAD_NAME)[:2] == (0, '�\t1\n')
	status, out, err = _run('setdefault', p, 'k', BAD_NAME)
	assert status == 1 and 'cannot write' in err, err
	assert sent == [['get', '�'], ['get', 'k']]
	assert _run('has', p, 'k')[0] != 0


@pytest.mark.parametrize('how', ['del', 'pop', 'popitem_last', 'popitem_first'])
def test_tsvzedlite_refuses_to_delete_a_key_read_as_u_fffd_under_ascii(tmp_path, how):
	# The file holds a byte ascii cannot decode: the key read is 'k\ufffd', whose tombstone ascii cannot
	# write. Deleting it is refused, and the index (its keys and their order) and the file are left as they were.
	p = str(tmp_path / 'a.tsv')
	content = b'k\xff\t2\nok\t1\nz\t3\n' if how == 'popitem_first' else b'ok\t1\nz\t3\nk\xff\t2\n'
	_touch(p, content)
	lite = TSVZ.TSVZedLite(p, header='', encoding='ascii')
	key = 'k\ufffd'
	assert key in lite
	keys = list(lite.indexes)
	with pytest.raises(TSVZ.TSVZEncodeError):
		if how == 'del':
			del lite[key]
		elif how == 'pop':
			lite.pop(key)
		else:
			lite.popitem(last=(how == 'popitem_last'))
	assert list(lite.indexes) == keys and _bytes(p) == content
	assert lite.popitem(last=(how == 'popitem_first'))[0] == ('z' if how == 'popitem_first' else 'ok')  # the other end
	lite.close()


# --- third review round: the legacy writer's locks, stamps and queue ----------
def _stopped(p, **kwargs):
	"""A TSVZed whose background writer is stopped, so a test drives every write itself."""
	kwargs.setdefault('header', 'key\tval')
	kwargs.setdefault('append_check_delay', 0.001)
	kwargs.setdefault('rewrite_on_load', False)
	t = TSVZ.TSVZed(p, **kwargs)
	_stop(t)
	return t


def _dirty(t):
	"""Give ``t`` a row in the file and a newer one queued: a rewrite has something to change."""
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['a'] = ['a', '2']
	t.commitAppendToFile()
	assert t.dirty


def _open_fds():
	return len(os.listdir('/proc/self/fd'))


@pytest.mark.skipif(not os.path.isdir('/proc/self/fd'), reason='counts open descriptors in /proc')
@pytest.mark.parametrize('method', ['mapToFile', 'hardMapToFile'])
def test_tsvzed_legacy_rewrite_whose_file_lock_fails_never_writes_unlocked(tmp_path, method, monkeypatch, capsys):
	p = str(tmp_path / 'nolock.tsv')
	t = _stopped(p)
	_dirty(t)
	before = _bytes(p)
	fds = _open_fds()

	def failing(f, *args, **kwargs):
		raise OSError(errno.ENOLCK, 'No locks available')  # NFS without a lock daemon

	monkeypatch.setattr(TSVZ, '_lockFile', failing)
	getattr(t, method)()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert not t.writeLock.locked()
	assert _open_fds() == fds, 'the file was left open'
	assert out.count('No locks available') == 1 and 'NoneType' not in out and 'failback' not in out, out
	assert _bytes(p) == before  # it never wrote to a file it could not lock, nor emptied it
	assert not t._externalChange()
	assert t.dirty and dict(t) == {'a': ['a', '2']}
	getattr(t, method)()
	assert _bytes(p) == b'key\tval\na\t2\n'


@pytest.mark.parametrize('method', ['mapToFile', 'hardMapToFile'])
def test_tsvzed_legacy_rewrite_that_cannot_open_the_file_reports_why_once(tmp_path, method, monkeypatch, capsys):
	p = str(tmp_path / 'noopen.tsv')
	t = _stopped(p)
	_dirty(t)
	before = _bytes(p)
	real = TSVZ.openFileAsCompressed

	def failing(fileName, mode='rb', *args, **kwargs):
		if mode in ('wb', 'r+b'):
			raise PermissionError(13, 'Permission denied')
		return real(fileName, mode, *args, **kwargs)

	monkeypatch.setattr(TSVZ, 'openFileAsCompressed', failing)
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: failing(fileName, 'wb'), raising=False)
	getattr(t, method)()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert not t.writeLock.locked()
	assert out.count('Permission denied') == 1 and 'NoneType' not in out and 'failback' not in out, out
	assert _bytes(p) == before and t.dirty



def _touch_mtime(f):
	"""What a write that fails with ENOSPC does on Linux all the same: change the file's modification time."""
	now = max(time.time_ns() if hasattr(time, 'time_ns') else int(time.time() * 1e9), os.fstat(f.fileno()).st_mtime_ns + 1000)
	os.utime(f.fileno(), ns=(now, now))


class _FullDiskFile(object):
	"""A file on a full disk: a write stores its first three lines and fails, and so does every flush; each changes the
	time. (Three, so that a whole rewrite written over the file differs from the old bytes it lands on.)"""

	def __init__(self, f):
		self._f = f

	def write(self, data):
		data = bytes(data)
		self._f.write(b''.join(data.splitlines(True)[:3]))
		self._f.flush()
		_touch_mtime(self._f)
		raise OSError(errno.ENOSPC, 'No space left on device')

	def flush(self):
		_touch_mtime(self._f)
		raise OSError(errno.ENOSPC, 'No space left on device')

	def __getattr__(self, name):
		return getattr(self._f, name)


@pytest.mark.parametrize('method', ['rewrite', 'hardMapToFile'])
def test_tsvzed_legacy_rewrite_that_fails_half_way_is_made_again_from_memory(tmp_path, monkeypatch, capsys, method):
	p = str(tmp_path / 'full.tsv')
	t = _stopped(p)
	for i in range(50):
		t['k%d' % i] = ['k%d' % i, str(i)]
	t.commitAppendToFile()
	t['k1'] = ['k1', 'upd']  # an update: dirty
	t.commitAppendToFile()
	rows = dict(t)
	realOpen = TSVZ.openFileAsCompressed

	def opening(fileName, mode='rb', *args, **kwargs):
		f = realOpen(fileName, mode, *args, **kwargs)
		return _FullDiskFile(f) if mode in ('r+b', 'wb') else f

	monkeypatch.setattr(TSVZ, 'openFileAsCompressed', opening)
	if hasattr(TSVZ, '_openUntruncated'):
		realUntruncated = TSVZ._openUntruncated
		monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: _FullDiskFile(realUntruncated(fileName)))
	if method == 'rewrite':
		t.rewrite(force=True)  # the background writer's: mapToFile, then hardMapToFile when that fails
	else:
		t.hardMapToFile()
	monkeypatch.undo()
	capsys.readouterr()
	assert not t.writeLock.locked()
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) != rows and t.deSynced and t.dirty  # the disk filled up
	assert not t._externalChange(), "the rewrite's own damage was taken for another process's change"
	t.rewrite()  # the next tick, once there is space again
	assert dict(t) == rows
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == rows and not t.deSynced and not t.dirty


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('how', ['lock fails', 'interrupted'])
@pytest.mark.parametrize('method', ['hardMapToFile', 'clear_file', 'clear'])
def test_tsvzed_legacy_rewrite_empties_the_file_only_once_it_is_locked(tmp_path, monkeypatch, capsys, suffix, how, method):
	p = str(tmp_path / ('lockwait.' + suffix))
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	before = _bytes(p)
	real = TSVZ._lockFile

	def locking(f, *args, **kwargs):
		mode = getattr(f, 'mode', '')
		if 'w' in str(mode) or mode == 'rb+':  # the rewrite's lock, which another writer holds
			if how == 'interrupted':
				raise KeyboardInterrupt  # Ctrl-C while it waits
			raise OSError(errno.ENOLCK, 'No locks available')
		return real(f, *args, **kwargs)

	monkeypatch.setattr(TSVZ, '_lockFile', locking)
	try:
		getattr(t, method)()
	except KeyboardInterrupt:
		pass
	monkeypatch.undo()
	capsys.readouterr()
	assert not t.writeLock.locked()
	assert _bytes(p) == before, 'the file was emptied before it was locked'
	assert not t._externalChange()
	t.mapToFile()
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == dict(t)


def test_tsvzed_legacy_whole_rewrite_never_shows_a_reader_an_emptied_file(tmp_path, monkeypatch):
	# A whole rewrite wrote the file from its start after truncating it, so a reader that takes no lock met it empty
	# (or cut short) until the new content was written. It now writes the new content over the old from offset 0 and
	# cuts the file to its end last (spec 19.8): at every member it writes, the file is as long as it was.
	p = str(tmp_path / 'order.tsv.gz')
	t = _stopped(p)
	rng = random.Random(3)
	for i in range(60000):
		t['k%d' % i] = ['k%d' % i, '%x' % rng.getrandbits(256)]
	t.commitAppendToFile()
	for i in range(20000):  # the file keeps their lines and the deletes: it is longer than what a rewrite writes
		del t['k%d' % i]
	t.commitAppendToFile()
	rows = dict(t)
	old = os.path.getsize(p)
	seen = []
	real = TSVZ._compressBytes

	def watching(codec, data):  # called before each member is written
		seen.append(os.path.getsize(p))
		return real(codec, data)

	monkeypatch.setattr(TSVZ, '_compressBytes', watching)
	t.hardMapToFile()
	monkeypatch.undo()
	assert len(seen) >= 2, 'the rewrite wrote a single member: the file was not looked at between members'
	assert seen == [old] * len(seen), (old, seen)
	assert 0 < os.path.getsize(p) < old and _back(p) == rows and not t.deSynced


def test_tsvzed_legacy_append_that_cannot_open_the_file_keeps_the_rows_queued(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'q.tsv')
	t = _stopped(p)
	t['b'] = ['b', '1']
	monkeypatch.setattr(TSVZ, 'open', lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, 'Permission denied')), raising=False)
	t.commitAppendToFile()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert 'Permission denied' in out and 'NoneType' not in out, out
	assert not t.writeLock.locked() and list(t.appendQueue) == [['b', '1']]
	t.commitAppendToFile()
	assert _bytes(p) == b'key\tval\nb\t1\n'



class _ErrorLog(object):
	"""A teeLogger that keeps the error lines."""

	def __init__(self):
		self.errors = []

	def teelog(self, message, level='info'):
		if level == 'error':
			self.errors.append(message)


def test_tsvzed_legacy_append_that_keeps_failing_is_reported_once_and_retried_less_often(tmp_path, monkeypatch):
	p = str(tmp_path / 'deny.tsv')
	log = _ErrorLog()
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, teeLogger=log)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	real = open
	opens = []

	def denying(fileName, mode='r', *args, **kwargs):  # the append opens the file itself ('a+b')
		if 'a' in mode:
			opens.append(mode)
			raise PermissionError(13, 'Permission denied')
		return real(fileName, mode, *args, **kwargs)

	monkeypatch.setattr(TSVZ, 'open', denying, raising=False)
	t['b'] = ['b', '1']
	time.sleep(0.5)  # some 400 ticks of the background writer
	monkeypatch.undo()
	assert len(log.errors) == 1 and 'Permission denied' in log.errors[0], log.errors
	assert 1 <= len(opens) <= 6, len(opens)  # tried after 0.1 s, 0.2 s, 0.4 s, ... not at every tick
	assert list(t.appendQueue) == [['b', '1']]
	t.commitAppendToFile()  # an explicit call does not wait
	assert _bytes(p) == b'key\tval\na\t1\nb\t1\n'
	monkeypatch.setattr(TSVZ, 'open', denying, raising=False)
	t['c'] = ['c', '1']
	t.commitAppendToFile()
	monkeypatch.undo()
	assert len(log.errors) == 2, 'a failure after one that went through is reported again'
	t.close()
	assert _bytes(p) == b'key\tval\na\t1\nb\t1\nc\t1\n'


def test_tsvzed_legacy_reload_that_keeps_failing_is_reported_once_and_retried_less_often(tmp_path, monkeypatch):
	p = str(tmp_path / 'strict.tsv')
	log = _ErrorLog()
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, strict=True, teeLogger=log)
	time.sleep(0.05)
	reads = []
	real = TSVZ._legacyReadHeader

	def reading(*args, **kwargs):
		reads.append(1)
		return real(*args, **kwargs)

	monkeypatch.setattr(TSVZ, '_legacyReadHeader', reading)
	with open(p, 'wb') as f:
		f.write(b'other\theader\n')  # another process: a strict store cannot be reloaded
	time.sleep(0.5)
	monkeypatch.undo()
	assert 1 <= len(reads) <= 6, len(reads)
	failures = [e for e in log.errors if e.startswith('Failed') and 'Header mismatch' in e]
	assert len(failures) == 1, log.errors
	with open(p, 'wb') as f:
		f.write(b'key\tval\nx\t1\n')  # put right
	deadline = time.monotonic() + 5
	while 'x' not in t and time.monotonic() < deadline:
		time.sleep(0.01)
	assert t['x'] == ['x', '1']
	t.close()


def test_tsvzed_legacy_reload_after_an_external_change_keeps_rows_set_since_the_last_append(tmp_path, monkeypatch):
	p = str(tmp_path / 'keep.tsv')
	t = _stopped(p)
	_dirty(t)
	with open(p, 'ab') as g:
		g.write(b'ext\tB\n')  # so rewrite() takes it in
	real = TSVZ._readAfter
	state = {'done': False}

	def reading(*args):
		if not state['done']:
			state['done'] = True
			t['late'] = ['late', '1']  # another thread sets a key just before rewrite() reads the change
			del t['a']
		return real(*args)

	monkeypatch.setattr(TSVZ, '_readAfter', reading)
	t.rewrite(force=True)
	monkeypatch.undo()
	assert dict(t) == {'ext': ['ext', 'B'], 'late': ['late', '1']}
	t['ext'] = ['ext', 'C']  # dirty
	t.rewrite(force=True)  # a later rewrite keeps it
	t.commitAppendToFile()
	assert dict(TSVZ.readTabularFile(p, header='key\tval')) == {'ext': ['ext', 'C'], 'late': ['late', '1']}


def test_tsvzed_legacy_set_during_a_reload_is_written(tmp_path, monkeypatch):
	p = str(tmp_path / 'during.tsv')
	t = _stopped(p)
	_dirty(t)
	real = TSVZ._legacyReadHeader

	def reading(*args, **kwargs):
		setter = threading.Thread(target=lambda: t.__setitem__('during', ['during', '1']))
		setter.start()  # the main thread sets a key while the background writer reads the file
		setter.join()
		return real(*args, **kwargs)

	monkeypatch.setattr(TSVZ, '_legacyReadHeader', reading)
	t.reload()
	monkeypatch.undo()
	assert not t.memoryOnly and t['during'] == ['during', '1']
	t.commitAppendToFile()
	assert b'during\t1' in _bytes(p), 'the set was kept in memory only'


_OTHER_WRITER = r'''
import fcntl, os, sys, time
path, stop = sys.argv[1], sys.argv[2]
n = 0
while not os.path.exists(stop):
	with open(path, 'ab') as g:
		fcntl.lockf(g, fcntl.LOCK_EX)
		g.write(b'ext%d\tB\n' % n)
		g.flush()
		fcntl.lockf(g, fcntl.LOCK_UN)
	n += 1
	if n == 11:
		open(path + '.ran', 'w').close()
	time.sleep(0.003)
print(n)
'''


@pytest.mark.skipif(os.name != 'posix', reason='uses fcntl')
def test_tsvzed_legacy_rows_survive_rewrites_and_reloads_for_another_process_stress(tmp_path):
	# The other writer is a process: lockf locks belong to a process, so a thread of this one would lose its
	# lock whenever TSVZed closes a descriptor of the file.
	p = str(tmp_path / 'two.tsv')
	stop = str(tmp_path / 'stop')
	t = TSVZ.TSVZed(p, header='key\tv', append_check_delay=0.0005, rewrite_interval=0.0001, rewrite_on_load=False)
	other = subprocess.Popen([sys.executable, '-c', _OTHER_WRITER, p, stop], stdout=subprocess.PIPE)
	written = 0
	try:
		time.sleep(0.1)
		# (until the other writer has written too: on a loaded host 2000 sets can end before it starts)
		while written < 2000 or not (os.path.exists(p + '.ran') or other.poll() is not None):
			i = written
			t['a%d' % i] = ['a%d' % i, 'A']
			if i % 5 == 0:
				t['a0'] = ['a0', str(i)]  # an overwrite keeps it dirty, so rewrites happen
			if i % 10 == 0:
				time.sleep(0.0005)
			written += 1
	finally:
		_touch(stop)
		count = int(other.communicate(timeout=300)[0])  # (a limit: it ends at its next look at `stop`)
	time.sleep(0.1)
	t.close()
	back = TSVZ.readTabularFile(p, header='key\tv')
	assert count > 10
	assert [k for k in ('a%d' % i for i in range(written)) if k not in back] == []
	assert [k for k in ('ext%d' % j for j in range(count)) if k not in back] == []


def test_tsvzed_legacy_change_right_after_a_rewrite_is_not_taken_for_seen(tmp_path, monkeypatch):
	# A rewrite notes the file's time before it lets go of the lock: a change another process makes right after
	# is still to be taken in, not erased by the next rewrite.
	p = str(tmp_path / 'mask.tsv')
	t = _stopped(p)
	_dirty(t)
	real = TSVZ._closeUnflushed

	def closing(f):
		real(f)
		with open(p, 'ab') as g:  # another process appends right after the rewrite let go of the file lock
			g.write(b'ext\tB\n')

	monkeypatch.setattr(TSVZ, '_closeUnflushed', closing)
	t.mapToFile()
	monkeypatch.undo()
	assert t._externalChange()
	t['a'] = ['a', '3']
	t.rewrite(force=True)  # reloads the change first
	assert t['ext'] == ['ext', 'B'] and b'ext\tB' in _bytes(p)


def test_tsvzed_legacy_reload_notes_the_time_of_what_it_read(tmp_path, monkeypatch):
	p = str(tmp_path / 'r.tsv')
	t = _stopped(p)
	_dirty(t)
	real = TSVZ._legacyReadLoop
	done = []

	def reading(*args, **kwargs):
		out = real(*args, **kwargs)
		if not done:
			done.append(1)
			with open(p, 'ab') as g:  # another process appends once the read is done
				g.write(b'ext\tB\n')
		return out

	monkeypatch.setattr(TSVZ, '_legacyReadLoop', reading)
	t.reload()
	monkeypatch.undo()
	assert 'ext' not in t and t._externalChange()  # not read, so not seen
	t.rewrite(force=True)
	assert t['ext'] == ['ext', 'B'] and b'ext\tB' in _bytes(p)


def test_tsvzed_legacy_append_does_not_mark_an_earlier_external_change_seen(tmp_path):
	p = str(tmp_path / 'ap.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	assert not t._externalChange()
	with open(p, 'ab') as g:  # another process appends before this object's next append
		g.write(b'ext\tB\n')
	t['b'] = ['b', '1']
	t.commitAppendToFile()
	assert t._externalChange()  # still to be reloaded
	t['a'] = ['a', '2']
	t.rewrite(force=True)
	assert _back(p) == {'a': ['a', '2'], 'ext': ['ext', 'B'], 'b': ['b', '1']} == dict(t)


def test_tsvzed_legacy_rewrite_reloads_a_change_made_after_its_reload_instead_of_erasing_it(tmp_path):
	p = str(tmp_path / 'gap.tsv')
	t = _stopped(p)
	_dirty(t)
	with open(p, 'ab') as g:
		g.write(b'ext1\tB\n')  # the rewrite reloads this one first
	real = t._snapshotForRewrite
	state = {'done': False}

	def snapshot(*args, **kwargs):
		if not state['done']:
			state['done'] = True
			with open(p, 'ab') as g:  # another process appends between the reload and the rewrite
				g.write(b'ext2\tB\n')
		return real(*args, **kwargs)

	t._snapshotForRewrite = snapshot
	t.rewrite(force=True)
	assert b'ext2\tB' in _bytes(p), 'the rewrite erased a change it had not read'
	t.rewrite(force=True)  # the next try reloads it, then rewrites
	assert t['ext1'] == ['ext1', 'B'] and t['ext2'] == ['ext2', 'B']
	assert _bytes(p) == b'key\tval\na\t2\next1\tB\next2\tB\n'


def test_tsvzed_legacy_reload_clears_a_change_it_has_read(tmp_path):
	p = str(tmp_path / 'rc.tsv')
	t = _stopped(p)
	_dirty(t)
	with open(p, 'ab') as g:
		g.write(b'ext\tB\n')
	t.checkExternalChanges()
	assert t.deSynced
	t.reload()  # memory is the file again
	calls = []
	original = t._mapToFile
	t._mapToFile = lambda *args, **kwargs: calls.append(1) or original(*args, **kwargs)
	t.rewrite()  # rewrite_interval=0: nothing to do
	assert calls == [] and not t.deSynced and t['ext'] == ['ext', 'B']


def test_tsvzed_legacy_own_writes_never_make_the_writer_rewrite_stress(tmp_path, capsys):
	p = str(tmp_path / 'desync.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.0001, rewrite_interval=0, rewrite_on_load=False)
	calls = []
	original = t._mapToFile
	t._mapToFile = lambda *args, **kwargs: calls.append(threading.current_thread().name) or original(*args, **kwargs)
	for i in range(300):
		t['k'] = ['k', str(i)]  # an overwrite: dirty
		t.clear_file()  # a write of this thread's own while the background writer looks for changes
	time.sleep(0.05)
	t.close()
	assert calls == [] and 'External changes detected' not in capsys.readouterr().out


def _append_external(p, line=b'ext\tB\n'):
	with open(p, 'ab') as g:
		g.write(line)


def _append_late(p, suffix, line):
	"""Another process, a TSVZed of the same store, sets the row ``line`` (b'key\\tvalue\\n') and appends it as a
	TSVZed appends (commitAppendToFile): in its codec, and with the header first to a file a failed rewrite left
	empty, as an append to an empty file writes it."""
	key, _, value = line.rstrip(b'\n').decode().partition('\t')
	other = _stopped(p, verbose=False)
	other[key] = [key, value]
	other.commitAppendToFile()
	assert not other.appendQueue
	other.close()


def test_tsvzed_legacy_append_notes_the_time_before_it_unlocks_the_file(tmp_path, monkeypatch):
	p = str(tmp_path / 'unlock.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	real = TSVZ._unlockFile

	def unlocking(f):
		real(f)
		_append_external(p)  # another writer was waiting for the lock: it appends as soon as it is let go

	monkeypatch.setattr(TSVZ, '_unlockFile', unlocking)
	t.commitAppendToFile()
	monkeypatch.undo()
	assert t._externalChange(), "the other writer's append was taken for this one's"


def _has_zstd():
	try:
		TSVZ._codecModule('zstd')
		return True
	except ImportError:
		return False


# Every codec a legacy store can be written with; .tsv.zst where this Python has compression.zstd (3.14+).
ALL_SUFFIXES = ['tsv', 'tsv.gz', 'tsv.bz2', 'tsv.xz',
				pytest.param('tsv.zst', marks=pytest.mark.skipif(not _has_zstd(), reason='zstd needs Python 3.14'))]


def _compressedAs(suffix, data):
	"""``data`` as another process appends it to a file with ``suffix``: a member (a frame) of its codec."""
	return TSVZ._compressBytes(suffix.rpartition('.')[2], data) if suffix != 'tsv' else data


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('how', ['append', 'rewrite'])
def test_tsvzed_legacy_write_looks_for_external_changes_once_the_file_is_locked(tmp_path, monkeypatch, how, suffix):
	# A change another writer appends just before the lock is granted is found under it, not erased.
	p = str(tmp_path / ('lock.' + suffix))
	t = _stopped(p)
	_dirty(t)
	t['b'] = ['b', '1']
	real = TSVZ._lockFile
	state = {'done': False}

	def locking(f, *args, **kwargs):
		if not state['done']:
			state['done'] = True
			# another writer held the lock and appends just before it is granted here
			_append_external(p, _compressedAs(suffix, b'ext\tB\n'))
		return real(f, *args, **kwargs)

	monkeypatch.setattr(TSVZ, '_lockFile', locking)
	if how == 'append':
		t.commitAppendToFile()
		monkeypatch.undo()
		assert t._externalChange()  # left for the next tick
	else:
		t._mapToFile(sync=True)  # the rewrite rewrite() makes
		monkeypatch.undo()
		assert state['done'] and t['ext'] == ['ext', 'B']  # taken in
		assert TSVZ.readTabularFile(p, header='key\tval', verbose=False).get('ext') == ['ext', 'B'], 'the change was erased'
	t.rewrite(force=True)
	assert t['ext'] == ['ext', 'B'] and TSVZ.readTabularFile(p, header='key\tval', verbose=False) == dict(t)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
def test_tsvzed_legacy_rewrite_takes_in_a_change_made_after_rewrite_looked_for_one(tmp_path, suffix):
	p = str(tmp_path / ('late.' + suffix))
	t = _stopped(p)
	_dirty(t)  # the file holds a twice: a rewrite has something to do
	real = t._mapToFile
	state = {'changes': 1}

	def mapping(*args, **kwargs):
		if state['changes']:
			state['changes'] -= 1
			_append_external(p, _compressedAs(suffix, b'ext\tB\n'))  # a member of the store's own codec
		return real(*args, **kwargs)

	t._mapToFile = mapping  # another process appends after rewrite() looked for changes, before the rewrite
	assert t.rewrite(force=True)  # what close() makes with rewrite_on_exit: there is no next tick
	assert dict(t) == {'a': ['a', '2'], 'ext': ['ext', 'B']}
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == dict(t)
	if suffix == 'tsv':
		assert _bytes(p) == b'key\tval\na\t2\next\tB\n'  # rewritten, not only appended to
	assert not t.deSynced and not t.dirty and not t._externalChange()


def test_tsvzed_legacy_clear_drops_the_rows_set_before_it(tmp_path):
	p = str(tmp_path / 'clr.tsv')
	t = _stopped(p)
	t['#_defaults_#'] = ['#_defaults_#', 'd']
	for i in range(50):
		t['k%d' % i] = ['k%d' % i, 'x']  # queued, not yet appended
	t.clear()
	assert len(t) == 0
	t.commitAppendToFile()
	assert dict(TSVZ.readTabularFile(p, header='key\tval')) == {}, 'rows set before clear() came back'
	assert _bytes(p) == b'key\tval\n#_defaults_#\td\n'  # the defaults stay
	t['after'] = ['after', '1']
	t.commitAppendToFile()
	assert dict(TSVZ.readTabularFile(p, header='key\tval')) == {'after': ['after', '1']}


def test_tsvzed_legacy_clear_and_sets_in_another_thread_agree_stress(tmp_path):
	p = str(tmp_path / 'clrs.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.0002, rewrite_on_load=False)
	stop = threading.Event()

	def setter():
		i = 0
		while not stop.is_set():
			t['k%d' % i] = ['k%d' % i, str(i)]
			i += 1
			if i % 20 == 0:
				time.sleep(0.0002)

	other = threading.Thread(target=setter)
	other.start()
	for _ in range(50):
		time.sleep(0.002)
		t.clear()
	stop.set()
	other.join()
	t.close()
	assert dict(TSVZ.readTabularFile(p, header='key\tval')) == dict(t)



# --- third review round: what a refused rewrite says, and to whom ----------
def _refusals(capsys):
	"""The refused rewrites reported (a row changed in place is also refused by the append, reported apart)."""
	return [line for line in capsys.readouterr().out.splitlines() if line.startswith(('Refused at mapToFile', 'Refused at hardMapToFile'))]


def test_tsvzed_legacy_refusal_is_reported_again_after_clear_reload_or_for_another_row(tmp_path, capsys):
	p = str(tmp_path / 'again.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t['b'] = ['b', '1']
	t.commitAppendToFile()
	t['a'][1] = BAD_NAME  # a row changed in place: the rewrite is refused
	t.dirty = True
	t.rewrite(force=True)
	assert len(_refusals(capsys)) == 1
	t.rewrite(force=True)
	assert _refusals(capsys) == []  # the same refusal: reported once
	t['a'] = ['a', '2']
	t['b'][1] = 'x' + BAD_NAME  # another row now
	t.dirty = True
	t.rewrite(force=True)
	assert len(_refusals(capsys)) == 1, 'a different refusal was not reported'
	t.clear()
	t['c'] = ['c', '1']
	t['c'][1] = BAD_NAME
	t.dirty = True
	t.rewrite(force=True)
	refused = _refusals(capsys)
	assert len(refused) == 1 and "'c'" in refused[0], 'a refusal after clear() was not reported'


def test_tsvzed_legacy_encoding_refusal_is_reported_again_after_reload(tmp_path, capsys):
	p = str(tmp_path / 'r.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _open_refused(p, header='id\tv', encoding='ascii', append_check_delay=0.01)
	assert len(_refusals(capsys)) == 1
	t.reload()
	_must_write_fffd(t).rewrite(force=True)  # (5.5: the reload took the file's row back: changed again)
	assert len(_refusals(capsys)) == 1
	_stop(t)
	assert _bytes(p) == LEGACY_KEY_ROW


@pytest.mark.parametrize('interval', [0, 0.05])
def test_tsvzed_legacy_refusal_says_what_the_user_can_do_and_when_it_is_tried_again(tmp_path, capsys, interval):
	p = str(tmp_path / 'say.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _open_refused(p, header='id\tv', encoding='ascii', append_check_delay=0.01, rewrite_interval=interval)
	refused = _refusals(capsys)
	_stop(t)
	assert len(refused) == 1
	message = refused[0]
	assert 'fixed or removed' not in message  # a key holding U+FFFD cannot be removed through the API
	for part in ('edit the file', 'clear() the store', 'open it with the encoding it was written in'):
		assert part in message, (part, message)
	# errors='replace' would put '?' where the file holds bytes it could not decode: never advised as a way out
	assert "errors='replace' would write '?'" in message and "or pass errors='replace'" not in message
	if interval:
		assert 'tried again 1 s from now at the earliest, the wait doubling at each refusal in a row up to a minute' in message
	else:
		assert 'doubling' not in message and 'rewrite_interval=0 none is tried again on its own' in message
		assert 'only one asked for (mapToFile(), hardMapToFile(), rewrite(force=True), rewrite_on_exit)' in message
		assert 'while damage another writer left is to be made good, one at a later append' in message


def test_unencodable_fffd_error_does_not_advise_replacing_it_with_a_question_mark():
	with pytest.raises(TSVZ.TSVZEncodeError) as e:
		TSVZ._encodeText('r�sum', 'cp1252')
	assert "or pass errors='replace'" not in str(e.value)
	assert "errors='replace' would write '?' for it, losing the bytes it stands for" in str(e.value)
	assert e.value.reason == "cannot write 'r\\ufffdsum' as CP1252: it holds \\ufffd (U+FFFD, what reading puts for a byte it could not decode), which CP1252 cannot encode"
	with pytest.raises(TSVZ.TSVZEncodeError) as e:
		TSVZ._encodeText('bad\udcff', 'utf-8')
	assert str(e.value).endswith("; escape it first or pass errors='replace'") and 'errors=' not in e.value.reason


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_cli_refusal_names_the_cell_and_no_option_it_lacks_with_or_without_a_handler(tmp_path, served, monkeypatch):
	p = str(tmp_path / 'files.tsvz')
	q = str(tmp_path / 'served.tsvz')
	for path in (p, q):
		assert _run('set', path, 'k', 'v')[0] == 0
	served(q)
	before = _bytes(q)
	real = TSVZ._cliEngineOp

	def onTheFiles(args, *rest):
		assert args.store != q, 'not routed through the handler'
		return real(args, *rest)

	monkeypatch.setattr(TSVZ, '_cliEngineOp', onTheFiles)
	errors = []
	for path in (p, q):
		status, out, err = _run('set', path, 'k2', 'v\udcff')
		assert status == 1 and out == '', (status, out, err)
		errors.append(err.replace(path, 'STORE'))
	assert errors[0] == errors[1], errors  # the same message through the handler as on the files
	assert "cannot write 'v\\udcff' as UTF-8 (column 2 of key 'k2')" in errors[0]
	assert 'errors=' not in errors[0] and '--x-written' not in errors[0], errors[0]
	assert _bytes(q) == before
	status, out, err = _run('setdefault', p, 'k3', 'v\udcff')
	assert status == 1 and 'cannot write' in err and 'errors=' not in err, err


@pytest.mark.parametrize('suffix', BAD_SUFFIXES)
def test_cli_setdefault_with_a_byte_it_cannot_write_never_writes_even_when_the_key_goes(tmp_path, monkeypatch, suffix):
	# It looked KEY up with `has`, then sent `setdefault` with the byte replaced (U+FFFD): a delete in between
	# made it write U+FFFD for the user's byte, exit 0.
	p = str(tmp_path / ('sd' + suffix))
	TSVZ.appendLinesTabularFile(p, [['k', 'old']], createIfNotExist=True)
	real = TSVZ._serveDispatch
	sent = []

	def dispatch(store, line, bulk, log):
		sent.append(line.split('\t')[0])
		out = real(store, line, bulk, log)
		TSVZ.appendLinesTabularFile(p, [['k']])  # another writer deletes the key right after
		return out

	monkeypatch.setattr(TSVZ, '_serveDispatch', dispatch)
	assert _run('setdefault', p, 'k', 'v\udcff') == (0, 'k\told\n', '')
	assert sent == ['get'] and b'\xef\xbf\xbd' not in _bytes(p)
	del sent[:]
	status, out, err = _run('setdefault', p, 'k', 'v\udcff')  # now missing: refused
	assert status == 1 and out == '' and "cannot write 'v\\udcff'" in err, err
	assert sent == ['get'] and b'\xef\xbf\xbd' not in _bytes(p)


# --- fourth review round: what stops a legacy rewrite once it has started ---------
def _many(t, n=200):
	"""Give ``t`` ``n`` rows in the file and an update queued: a rewrite has much to write."""
	for i in range(n):
		t['k%d' % i] = ['k%d' % i, 'v%d' % i]
	t.commitAppendToFile()
	t['k1'] = ['k1', 'upd']
	t.commitAppendToFile()
	assert t.dirty
	return dict(t)


def _back(p):
	try:
		return TSVZ.readTabularFile(p, header='key\tval', verbose=False)
	except Exception as e:
		return repr(e)


class _BufferedFullDiskFile(object):
	"""A buffered file on a disk with room for ``room`` more bytes, as Linux has it: a write only fills the buffer,
	and flush() (close() too) writes what fits, changes the file's time and fails with ENOSPC when not all of it
	fits, keeping the rest for the next try. A rewrite under 8 KB, or any compressed one, fails there only."""

	def __init__(self, f, room=0):
		self._f = f
		self._room = room
		self._pending = b''

	def write(self, data):
		self._pending += bytes(data)
		return len(data)

	def flush(self):
		if not self._pending:
			return
		fits, self._pending = self._pending[:self._room], self._pending[self._room:]
		self._room -= len(fits)
		self._f.write(fits)
		self._f.flush()
		_touch_mtime(self._f)
		if self._pending:
			raise OSError(errno.ENOSPC, 'No space left on device')

	def close(self):
		try:
			self.flush()
		finally:
			self._f.close()

	def __getattr__(self, name):
		return getattr(self._f, name)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('where', ['flush', 'fsync'])
@pytest.mark.parametrize('method', ['hardMapToFile', 'rewrite', 'clear_file'])
def test_tsvzed_legacy_rewrite_whose_flush_or_fsync_fails_is_made_again(tmp_path, monkeypatch, capsys, suffix, where, method):
	# release_file_obj swallowed a failed flush, fsync or close: the rewrite whose bytes never reached the disk (they
	# sat in the file's or the codec's buffer) was marked done, and after close() the file was empty or header-only.
	# Its time was also noted before close() wrote the buffer again, which changes it: the damage was then reloaded.
	p = str(tmp_path / ('buf.' + suffix))
	t = _stopped(p)
	rows = _many(t, 20)
	real = TSVZ._openUntruncated
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: _BufferedFullDiskFile(real(fileName), 0 if where == 'flush' else 1 << 20))
	if where == 'fsync':
		def failing(fd):
			raise OSError(errno.EIO, 'Input/output error')
		monkeypatch.setattr(TSVZ.os, 'fsync', failing)
	if method == 'rewrite' and suffix == 'tsv':
		# the in-place rewrite mapToFile makes, failing, then the hardMapToFile it falls back on
		realOpen = TSVZ.openFileAsCompressed
		monkeypatch.setattr(TSVZ, 'openFileAsCompressed', lambda fileName, mode='rb', *a, **k: (
			_BufferedFullDiskFile(realOpen(fileName, mode, *a, **k), 0 if where == 'flush' else 1 << 20) if mode == 'r+b' else realOpen(fileName, mode, *a, **k)))
	if method == 'rewrite':
		t.rewrite(force=True)
	else:
		getattr(t, method)()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert ('No space left' if where == 'flush' else 'Input/output error') in out, out
	assert not t.writeLock.locked()
	assert t.dirty and t.deSynced, 'a rewrite that did not reach the file was marked done'
	assert not t._externalChange(), "its own damage was taken for another process's change"
	t.checkExternalChanges()  # the next tick, once there is room again
	t.rewrite()
	assert dict(t) == rows
	assert _back(p) == rows and not t.dirty and not t.deSynced


_FULL_TMPFS_SCRIPT = r"""
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import TSVZ
suffix, method, d = sys.argv[2], sys.argv[3], sys.argv[4]
p = os.path.join(d, 'store.' + suffix)
filler = os.path.join(d, 'filler')
t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, verbose=False)
t.shutdownEvent.set()
t.appendThread.join()  # every write is driven from here
for i in range(20):
	t['k%d' % i] = ['k%d' % i, 'v%d' % i]
t.commitAppendToFile()
t['k1'] = ['k1', 'upd']
t.commitAppendToFile()
for i in range(20, 2000):  # queued: the rewrite needs pages the file it writes over does not have
	t['k%d' % i] = ['k%d' % i, os.urandom(8).hex()]
rows = dict(t)
real = TSVZ._writeLines

def filling(*args, **kwargs):  # as the rewrite starts: another writer fills the disk
	with open(filler, 'wb') as f:
		try:
			while True:
				f.write(b'\0' * 4096)
				f.flush()
		except OSError:
			pass
	return real(*args, **kwargs)

TSVZ._writeLines = filling
if method == 'rewrite':
	t.rewrite(force=True)
else:
	getattr(t, method)()
TSVZ._writeLines = real
result = {'failed': os.path.exists(filler), 'dirty': t.dirty, 'deSynced': t.deSynced, 'external': t._externalChange()}
if result['failed']:
	os.remove(filler)
t.checkExternalChanges()
t.rewrite()
result['memory'] = dict(t) == rows
t.shutdownEvent.clear()
t.close()
try:
	result['file'] = TSVZ.readTabularFile(p, header='key\tval', verbose=False) == rows
except Exception as e:
	result['file'] = repr(e)
print(json.dumps(result))
"""


def _full_tmpfs(tmp_path, *args, **kwargs):
	"""Run _FULL_TMPFS_SCRIPT (or ``script``) with ``args`` on a 1 MiB tmpfs of its own, in a private mount namespace
	(root on Linux)."""
	import json
	import shutil
	if not sys.platform.startswith('linux') or os.geteuid() != 0 or not shutil.which('unshare'):
		pytest.skip('a real full disk needs root on Linux and unshare (a tmpfs in a private mount namespace)')
	mnt = tmp_path / 'mnt'
	mnt.mkdir()
	script = tmp_path / 'full.py'
	script.write_text(kwargs.get('script', _FULL_TMPFS_SCRIPT))
	command = 'mount -t tmpfs -o size=1m tmpfs "$1" || exit 77; shift; exec "$@"'
	proc = subprocess.run(['unshare', '-m', 'sh', '-c', command, 'sh', str(mnt), sys.executable, str(script),
						   os.path.dirname(os.path.abspath(TSVZ.__file__))] + list(args) + [str(mnt)],
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
	if proc.returncode == 77 or (proc.returncode and 'unshare' in proc.stderr):
		pytest.skip('cannot mount a tmpfs in a private mount namespace here: ' + proc.stderr.strip()[-200:])
	assert proc.returncode == 0, proc.stderr
	return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('method', ['hardMapToFile', 'rewrite'])
def test_tsvzed_legacy_rewrite_on_a_really_full_disk_is_made_again_from_memory(tmp_path, suffix, method):
	result = _full_tmpfs(tmp_path, suffix, method)
	if method == 'rewrite' and suffix == 'tsv':
		assert not result['failed']  # rewritten in place: it needs no room it did not have
	else:
		assert result['failed'] and result['dirty'] and result['deSynced'], result
	assert result == dict(result, external=False, memory=True, file=True), result


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('method', ['hardMapToFile', 'clear_file'])
def test_tsvzed_legacy_rewrite_is_all_on_disk_before_it_unlocks_the_file(tmp_path, monkeypatch, suffix, method):
	# BZ2File.flush() and LZMAFile.flush() do not flush the compressor: release_file_obj unlocked a .bz2 or .xz
	# rewrite with nothing on disk (a .gz one without its trailer), and another writer could append in between.
	p = str(tmp_path / ('u.' + suffix))
	t = _stopped(p)
	_many(t, 500)
	real = TSVZ._unlockFile
	sizes = []

	def unlocking(f):
		sizes.append(os.path.getsize(p))
		real(f)

	monkeypatch.setattr(TSVZ, '_unlockFile', unlocking)
	getattr(t, method)()
	monkeypatch.undo()
	assert sizes == [os.path.getsize(p)], 'bytes on disk when the file was unlocked, and in the end'
	assert _back(p) == (dict(t) if method == 'hardMapToFile' else {})


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('verbose', [False, True])
def test_tsvzed_legacy_failed_release_reports_the_real_error(tmp_path, monkeypatch, capsys, suffix, verbose):
	# release_file_obj logged file.name once it had closed the file: BZ2File and LZMAFile have no name before
	# Python 3.13 (AttributeError), and a closed one refuses it since (ValueError), which hid the real error.
	p = str(tmp_path / ('r.' + suffix))
	t = _stopped(p, verbose=verbose)
	t['a'] = ['a', '1']

	def failing(fd):
		raise OSError(errno.EIO, 'Input/output error')

	monkeypatch.setattr(TSVZ.os, 'fsync', failing)
	t.commitAppendToFile()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert 'Input/output error' in out, out
	assert 'closed file' not in out and 'has no attribute' not in out, out
	assert not t.writeLock.locked()


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('how', ['mapToFile', 'hardMapToFile', 'rewrite', 'rewrite_on_exit'])
def test_tsvzed_legacy_rewrite_of_a_removed_file_makes_it_again_from_memory(tmp_path, suffix, how):
	# A file another process removed is made again from memory, whatever makes the rewrite; a compressed rewrite
	# does not take the file it has just created for another process's change.
	p = str(tmp_path / ('gone.' + suffix))
	t = _stopped(p, rewrite_on_exit=(how == 'rewrite_on_exit'))
	_dirty(t)
	t['b'] = ['b', '1']
	t.commitAppendToFile()
	rows = dict(t)
	os.remove(p)  # rm, a log rotation
	if how == 'rewrite_on_exit':
		t.shutdownEvent.clear()  # the background writer is stopped: close() makes its exit rewrite() all the same
		t.close()
	elif how == 'rewrite':
		assert t.rewrite(force=True)
	else:
		getattr(t, how)()
	assert dict(t) == rows
	assert os.path.exists(p) and _back(p) == rows
	assert not t._externalChange() and not t.dirty and not t.deSynced


def test_tsvzed_legacy_rewrite_that_keeps_failing_still_reloads_another_process_change_at_every_tick(tmp_path, monkeypatch):
	# The background writer skipped all of rewrite() while a failed rewrite waited to be tried again; rewrite() is
	# also its only reload of another process's change, which it then saw up to a minute late.
	p = str(tmp_path / 'ro.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, teeLogger=_ErrorLog())
	_dirty(t)
	real = TSVZ.openFileAsCompressed

	def denying(fileName, mode='rb', *args, **kwargs):
		if mode in ('r+b', 'wb'):
			raise PermissionError(13, 'Permission denied')  # a file this process may append to but not rewrite
		return real(fileName, mode, *args, **kwargs)

	monkeypatch.setattr(TSVZ, 'openFileAsCompressed', denying)
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: denying(fileName, 'wb'))
	t.rewrite(force=True)  # the rewrite is tried, and fails
	assert _wait_for(lambda: not t.appendQueue, 5)  # (what was queued is appended: another writer's bytes follow it)
	assert _wait_for(lambda: t._failing('rewrite'), 5)
	for _ in range(10):
		t._failed('rewrite', 'Permission denied', False)  # it kept failing: the next try is a minute away
	_append_external(p)
	assert _wait_for(lambda: 'ext' in t, 50), 'another process\'s change was not reloaded while the rewrite waits'
	monkeypatch.undo()
	t._worked('rewrite')
	t.close()
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == {'a': ['a', '2'], 'ext': ['ext', 'B']}


def test_tsvzed_legacy_failed_rewrite_and_its_fallback_count_as_one_try(tmp_path, monkeypatch, capsys):
	# A failed mapToFile and the hardMapToFile it falls back on each counted a failure: the wait before the next
	# try grew four times at each failed rewrite, not twice as documented.
	p = str(tmp_path / 'twice.tsv')
	t = _stopped(p)
	_dirty(t)
	realOpen, realUntruncated = TSVZ.openFileAsCompressed, TSVZ._openUntruncated
	monkeypatch.setattr(TSVZ, 'openFileAsCompressed', lambda fileName, mode='rb', *a, **k: (
		_FullDiskFile(realOpen(fileName, mode, *a, **k)) if mode == 'r+b' else realOpen(fileName, mode, *a, **k)))
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: _FullDiskFile(realUntruncated(fileName)))
	waits = []
	for _ in range(3):
		t.rewrite(force=True)  # mapToFile fails, then the hardMapToFile it falls back on
		waits.append(t._failures['rewrite'][0])
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert 'Failed to write at mapToFile()' in out and 'Failed to write at hardMapToFile()' in out, out
	assert waits == [TSVZ._FAILURE_RETRY_FIRST * f for f in (1, 2, 4)], waits
	t.rewrite()
	assert 'rewrite' not in t._failures and _bytes(p) == b'key\tval\na\t2\n'


# --- fifth review round: a rewrite lets go of the file once, whatever stops it where ----------
@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('method', ['rewrite', 'hardMapToFile', 'clear_file', 'append'])
@pytest.mark.parametrize('code', ['EINVAL', 'ENOTSUP', 'EIO', 'ENOSPC'])
def test_tsvzed_legacy_write_on_a_file_system_that_cannot_fsync(tmp_path, monkeypatch, capsys, suffix, method, code):
	# Where fsync always fails because the file system cannot sync (EINVAL, ENOTSUP), a write whose data was written
	# is a written one; only an fsync error that may mean the data is not on disk (EIO, ENOSPC) fails it.
	if not hasattr(errno, code):
		pytest.skip('no errno.' + code + ' here')
	p = str(tmp_path / ('nosync.' + suffix))
	t = _stopped(p)
	_dirty(t)
	calls = []

	def fsync(fd):
		calls.append(fd)
		raise OSError(getattr(errno, code), os.strerror(getattr(errno, code)))

	monkeypatch.setattr(TSVZ.os, 'fsync', fsync)
	if method == 'rewrite':
		t.rewrite(force=True)
	elif method == 'append':
		t['b'] = ['b', '1']
		t.commitAppendToFile()
	else:
		getattr(t, method)()
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert calls
	if code in ('EIO', 'ENOSPC'):
		assert os.strerror(getattr(errno, code)) in out, out
		if method != 'append':
			assert t.deSynced, 'a rewrite whose fsync failed was taken for done'
		return
	assert 'Failed' not in out and 'rror' not in out, out
	assert not t.deSynced and len(calls) == 1, calls
	assert t.dirty == (method == 'append')  # the append leaves the file holding a twice, as it did
	assert _back(p) == ({} if method == 'clear_file' else dict(t))


def _failing_rewrite(monkeypatch, partial=b''):
	"""Make every rewrite fail with ENOSPC, faking one cut short that leaves the file holding exactly ``partial`` (as
	a full disk leaves it when the new content is longer than the old, and the old bytes after it are gone)."""

	def full(file, *args, **kwargs):  # a whole rewrite, written from the start of the file
		file.write(partial)
		file.truncate()
		raise OSError(errno.ENOSPC, 'No space left on device')

	monkeypatch.setattr(TSVZ, '_writeLines', full)  # (5.5: every legacy rewrite is whole)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('method', ['rewrite', 'hardMapToFile', 'rewrite_on_exit'])
def test_tsvzed_legacy_change_after_a_failed_rewrite_is_merged_into_memory_not_reloaded_over_it(tmp_path, monkeypatch, capsys, suffix, method):
	# A rewrite cut short (a full disk) leaves the file damaged and memory the only good copy. Another
	# process's change then made the next rewrite() reload the damaged file over memory: every row was lost, and
	# since 73c6b67 the background writer reloads at every tick while the failed rewrite waits. Main 1688d25 lost
	# them the same way. The rows the other process appended (a set and a delete) are now merged into memory.
	p = str(tmp_path / ('merge.' + suffix))
	t = _stopped(p, rewrite_on_exit=(method == 'rewrite_on_exit'))
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	if method == 'hardMapToFile':
		t.hardMapToFile()
	else:
		assert not t.rewrite(force=True)
	monkeypatch.undo()
	assert dict(t) == rows and t.dirty and t.deSynced
	assert _back(p) != rows  # damaged: half written
	_append_external(p, _compressedAs(suffix, b'ext\tB\nk2\t\n'))  # space is back; another process sets ext, deletes k2
	t.checkExternalChanges()  # the next tick
	if method == 'rewrite_on_exit':
		t.shutdownEvent.clear()  # the background writer is stopped: close() makes its exit rewrite() all the same
		t.close()
	else:
		assert t.rewrite()
	expected = dict(rows, ext=['ext', 'B'])
	del expected['k2']
	assert dict(t) == expected
	assert _back(p) == expected and not t.dirty and not t.deSynced and not t._externalChange()
	assert 'Overwriting external changes' not in capsys.readouterr().out


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_change_after_a_failed_rewrite_that_cannot_be_merged_keeps_memory(tmp_path, monkeypatch, capsys, suffix):
	# Another process rewrote the damaged file (not only appended to it): its change cannot be told apart from the
	# damage, so memory is kept and written, with a warning, rather than the damaged rows reloaded over it.
	p = str(tmp_path / ('nomerge.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	assert t.deSynced and _bytes(p) == b'key\tval\nk0\tv0\n'
	time.sleep(0.01)
	with open(p, 'wb') as g:
		g.write(_compressedAs(suffix, b'key\tval\nother\tX\n'))
	assert t.rewrite()
	assert 'Overwriting external changes' in capsys.readouterr().out
	assert dict(t) == rows and _back(p) == rows and not t.deSynced


def test_tsvzed_legacy_background_writer_never_reloads_a_file_its_failed_rewrite_damaged(tmp_path, monkeypatch):
	# 73c6b67: the background writer reloads another process's change at every tick while a failed rewrite waits to
	# be tried again. When that rewrite had left the file empty, the reload dropped every row; it now merges the change.
	p = str(tmp_path / 'tick.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, teeLogger=_ErrorLog())
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, 'v']
	assert _wait_for(lambda: not t.appendQueue)
	t['k0'] = ['k0', 'w']
	rows = dict(t)
	_failing_rewrite(monkeypatch, partial=b'key\tval\n')  # it left the file holding the header
	t.rewrite(force=True)  # the rewrite is tried, and fails
	assert _wait_for(lambda: not t.appendQueue, 5)  # (what was queued is appended: another writer's bytes follow it)
	assert _wait_for(lambda: t._failing('rewrite'), 5)
	for _ in range(10):
		t._failed('rewrite', 'No space left on device', False)  # it keeps failing: the next try is a minute away
	assert b'k1' not in _bytes(p), 'the rewrite did not damage the file'  # the queued k0 may be appended to it
	_append_external(p)
	deadline = time.monotonic() + 0.5
	while time.monotonic() < deadline:  # many ticks
		assert dict(t) == rows, 'a tick reloaded the damaged file over memory'
		time.sleep(0.01)
	monkeypatch.undo()
	t._worked('rewrite')
	assert _wait_for(lambda: not t.deSynced, 5)
	t.close()
	assert dict(t) == dict(rows, ext=['ext', 'B'])
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == dict(t)


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_rewrite_of_a_removed_file_merges_one_another_process_made_again_meanwhile(tmp_path, suffix):
	# A rewrite that finds the file missing, and another process makes it again before the file is opened and
	# locked: what that process wrote is merged, not overwritten without a warning.
	p = str(tmp_path / ('again.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	os.remove(p)  # rm, a log rotation
	real = TSVZ._openUntruncated

	def opening(*args, **kwargs):
		if not os.path.exists(p):  # another process makes it again, with a row, before this one opens it
			with open(p, 'wb') as g:
				g.write(_compressedAs(suffix, b'key\tval\nnew\tN\n'))
		return real(*args, **kwargs)

	TSVZ._openUntruncated = opening
	try:
		assert t.rewrite(force=True)
	finally:
		TSVZ._openUntruncated = real
	assert dict(t) == dict(rows, new=['new', 'N'])
	assert _back(p) == dict(t) and not t._externalChange()


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('method', ['clear', 'clear_file', 'hardMapToFile'])
def test_tsvzed_legacy_rewrite_needs_no_64_mib_buffer(tmp_path, suffix, method):
	# A whole rewrite wrote through an io.BufferedWriter of 64 MiB, which clear() and clear_file() allocated to
	# write one header line; it was flushed, never closed, and its buffer dropped in the GC on the failure path.
	import tracemalloc
	p = str(tmp_path / ('small.' + suffix))
	t = _stopped(p)
	_many(t, 20)
	tracemalloc.start()
	try:
		getattr(t, method)()
		peak = tracemalloc.get_traced_memory()[1]
	finally:
		tracemalloc.stop()
	assert peak < 4 << 20, peak
	assert _back(p) == ({} if method != 'hardMapToFile' else dict(t))


# --- sixth review round: one release, a merge safe to interrupt, bounded rewrites ----------
class _FailingTruncate(object):
	"""A file whose truncate() fails (an I/O error, a file system that cannot)."""

	def __init__(self, f):
		self._f = f

	def truncate(self, *args):
		raise OSError(errno.EIO, 'Input/output error')

	def __getattr__(self, name):
		return getattr(self._f, name)


def test_tsvzed_legacy_get_file_obj_whose_truncate_fails_does_not_take_the_file_for_its_own(tmp_path, monkeypatch):
	# 639fa34 noted the file as emptied before the truncate: when it failed, get_file_obj's error path noted the
	# file's time as this object's own, and another process's change made before was taken for seen.
	p = str(tmp_path / 'trunc.tsv')
	t = _stopped(p)
	_dirty(t)
	t.commitAppendToFile()
	_append_external(p)
	real = TSVZ._openUntruncated
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: _FailingTruncate(real(fileName)))
	assert t.get_file_obj('wb') is None
	monkeypatch.undo()
	assert not t.writeLock.locked()
	assert b'ext\tB' in _bytes(p) and t._externalChange(), "another process's change was taken for seen"


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_removed_file_that_cannot_be_made_again_does_not_leave_the_store_stuck(tmp_path, monkeypatch, suffix):
	# A rewrite that cannot make a removed file again (the open fails) leaves the store dirty and damaged, so that
	# a later one makes it, merging the file another process made meanwhile: the store follows the file again.
	p = str(tmp_path / ('gone.' + suffix))
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	os.remove(p)  # rm, a log rotation

	def denied(fileName):
		raise OSError(errno.EACCES, 'Permission denied')

	monkeypatch.setattr(TSVZ, '_openUntruncated', denied)
	t.hardMapToFile()  # cannot make it again
	monkeypatch.undo()
	assert t.deSynced and t.dirty and not os.path.exists(p)
	with open(p, 'wb') as g:  # another process makes it again, with a row of its own
		g.write(_compressedAs(suffix, b'key\tval\next\tB\n'))
	t.checkExternalChanges()  # the next tick
	t._worked('rewrite')  # its wait after the failure is over
	t.rewrite()
	assert dict(t) == {'a': ['a', '1'], 'ext': ['ext', 'B']}
	assert _back(p) == dict(t) and not t.deSynced and not t.dirty and not t._damaged


def test_tsvzed_legacy_background_writer_follows_a_removed_file_it_could_not_make_again(tmp_path, monkeypatch):
	p = str(tmp_path / 'gonebg.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, teeLogger=_ErrorLog())
	t['a'] = ['a', '1']
	assert _wait_for(lambda: not t.appendQueue and b'a\t1' in _bytes(p))
	real = TSVZ._openUntruncated

	def denied(fileName):
		raise OSError(errno.EACCES, 'Permission denied')

	monkeypatch.setattr(TSVZ, '_openUntruncated', denied)
	os.remove(p)
	t.clear_file()  # cannot make it again
	assert t.deSynced and t._failing('rewrite')
	with open(p, 'wb') as g:  # another process makes it again
		g.write(b'key\tval\next\tB\n')
	monkeypatch.setattr(TSVZ, '_openUntruncated', real)
	t._worked('rewrite')  # its wait after the failure is over
	assert _wait_for(lambda: not t.deSynced and 'ext' in t, 5), (dict(t), t.deSynced, t.dirty, t._damaged)
	t.close()
	assert dict(t) == {'a': ['a', '1'], 'ext': ['ext', 'B']} and _back(p) == dict(t)


def test_tsvzed_legacy_explicit_reload_of_a_damaged_file_warns_that_memory_is_replaced(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'explicit.tsv')
	t = _stopped(p)
	_many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	capsys.readouterr()
	t.reload()  # as asked: memory is what the file holds
	out = capsys.readouterr().out
	assert 'reload() replaces memory' in out and 'only good copy' in out, out
	assert dict(t) == {'k0': ['k0', 'v0']} and not t._damaged and not t.deSynced
	t.reload()
	assert 'reload() replaces memory' not in capsys.readouterr().out


def _damaged_with_appends(p, monkeypatch, suffix='tsv'):
	"""A store whose rewrite failed part way, a row set since and queued, and another process's appends after the
	damage: a set of rows, a delete, an update and an update of the queued key. Returns it and what to expect."""
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	assert t._damaged and t.deSynced
	t['k4'] = ['k4', 'mine']  # queued, appended after the rewrite
	theirs = b''.join(b'x%d\tX\n' % i for i in range(3)) + b'k2\t\nk3\tnew\nk4\ttheirs\n'
	_append_external(p, _compressedAs(suffix, theirs))
	expected = dict(rows, k3=['k3', 'new'], k4=['k4', 'mine'], **dict(('x%d' % i, ['x%d' % i, 'X']) for i in range(3)))
	del expected['k2']
	return t, expected


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_change_after_a_failed_rewrite_in_the_same_tick_is_merged(tmp_path, monkeypatch, capsys, suffix):
	# On a file system with coarse timestamps (or within one tick) another process's append after the failed rewrite
	# keeps the file's time: the file holds more bytes than the damage all the same, and the next rewrite merges them.
	p = str(tmp_path / ('tick.' + suffix))
	t, expected = _damaged_with_appends(p, monkeypatch, suffix)
	noted = t.externalFileUpdateTime
	os.utime(p, ns=(noted, noted))  # the append left the time as the failed rewrite noted it
	assert t._externalChange()  # told by the size
	assert t.rewrite()
	assert dict(t) == expected and _back(p) == expected
	assert 'Overwriting external changes' not in capsys.readouterr().out


def test_tsvzed_legacy_merge_notes_the_time_from_before_it_read(tmp_path, monkeypatch):
	# The merge takes the file's time before it reads the appended bytes: a write landing after the read (a writer
	# that takes no file lock: a hand edit, open(p, 'ab'), a log rotation) is not noted as seen, as it was not read.
	p = str(tmp_path / 'seen.tsv')
	t, expected = _damaged_with_appends(p, monkeypatch)
	real = TSVZ._readAfter

	def reading(*args):
		found = real(*args)
		_append_external(p, b'late\tL\n')
		later = os.stat(p).st_mtime_ns + 10 ** 9
		os.utime(p, ns=(later, later))
		return found

	monkeypatch.setattr(TSVZ, '_readAfter', reading)
	calls = []

	def refusing(*args):  # the rewrite is refused once the merge is made: what the merge noted stays
		calls.append(1)
		raise TSVZ.TSVZEncodeError('a row changed in place')

	t._snapshotForRewrite = refusing
	t.rewrite()
	monkeypatch.undo()
	del t._snapshotForRewrite
	assert len(calls) == 1 and dict(t) == expected
	assert t._externalChange(), 'the late write was noted as seen'


def test_tsvzed_legacy_merge_keeps_a_row_that_reads_as_the_header(tmp_path, monkeypatch):
	# After a damage that holds bytes, a first appended line equal to the header is a row (key 'key', value 'val'),
	# as reading the file keeps it: merged, not dropped.
	p = str(tmp_path / 'hdr.tsv')
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	_append_external(p, b'key\tval\next\tB\n')
	assert t.rewrite()
	assert dict(t) == dict(rows, key=['key', 'val'], ext=['ext', 'B'])
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == dict(t)


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('theirs', [b'id\tname\tsize\nnew\tN\t1\n', b'new\tN\n'])
def test_tsvzed_legacy_file_made_again_with_another_header_is_not_merged(tmp_path, monkeypatch, capsys, suffix, theirs):
	# A file another process made again with a different header (another store's) was merged as rows: its header
	# became a row, and its rows were taken for this store's, with no check and no warning. A file that begins with
	# a row instead reads the same way (its first line taken for a header that does not match): not merged either.
	p = str(tmp_path / ('other.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	os.remove(p)
	real = TSVZ._openUntruncated

	def opening(*args, **kwargs):
		if not os.path.exists(p):  # another process makes it again, another store's, before this one opens it
			with open(p, 'wb') as g:
				g.write(_compressedAs(suffix, theirs))
		return real(*args, **kwargs)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	assert t.rewrite(force=True)
	monkeypatch.undo()
	out = capsys.readouterr().out
	assert 'Overwriting external changes' in out and repr(theirs.partition(b'\n')[0].decode()) in out, out
	assert dict(t) == rows and _back(p) == rows and not t._damaged


def test_tsvzed_legacy_background_writer_appends_to_a_file_its_rewrite_emptied(tmp_path, monkeypatch, capsys):
	# cccd8c1 held the background writer's rows while a failed rewrite's damage was there, so that they did not make
	# an emptied file begin with a row: they stayed in memory only until a rewrite got through (for good while it
	# was refused), and another process's later row for the same key lost to them in the merge: the last writer no
	# longer won (50ea158 kept it). They are appended as ever, after the header to the emptied file, and merged
	# back as they are, in their order among another process's appends.
	p = str(tmp_path / 'held.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001)
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, 'v']
	assert _wait_for(lambda: not t.appendQueue)
	t['k0'] = ['k0', 'w']  # dirty: the rewrite has something to change
	_failing_rewrite(monkeypatch)
	t.rewrite(force=True)  # the rewrite is tried, and fails
	assert _wait_for(lambda: not t.appendQueue, 5)  # (what was queued is appended: another writer's bytes follow it)
	assert _wait_for(lambda: t._failing('rewrite'), 5)
	for _ in range(10):
		t._failed('rewrite', 'No space left on device', False)  # the next try is a minute away
	assert t._damaged and b'k1' not in _bytes(p)
	t['mine'] = ['mine', 'first']
	assert _wait_for(lambda: not t.appendQueue and b'mine\tfirst' in _bytes(p)), 'the rows were held'
	assert _bytes(p).startswith(b'key\tval\n')
	_append_late(p, 'tsv', b'mine\tlater\n')  # another process, later: the last writer
	_append_late(p, 'tsv', b'new\tN\n')
	monkeypatch.undo()
	t._worked('rewrite')
	assert _wait_for(lambda: not t.deSynced and not t._damaged, 5)
	t.close()
	expected = dict((('k%d' % i, ['k%d' % i, 'v']) for i in range(1, 5)), k0=['k0', 'w'], mine=['mine', 'later'], new=['new', 'N'])
	assert dict(t) == expected and _back(p) == expected
	assert 'Overwriting external changes' not in capsys.readouterr().out


def test_tsvzed_legacy_last_writer_wins_after_a_failed_rewrite(tmp_path, monkeypatch):
	# This object sets K first, while its failed rewrite waits to be tried again; another process sets K later. The
	# held row was queued until the rewrite and the merge skipped the other process's K: 'mine-first' won.
	p = str(tmp_path / 'order.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001)
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, 'v']
	assert _wait_for(lambda: not t.appendQueue)
	t['k0'] = ['k0', 'w']
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tw\n')
	t.rewrite(force=True)  # the rewrite is tried, and fails
	assert _wait_for(lambda: not t.appendQueue, 5)  # (what was queued is appended: another writer's bytes follow it)
	assert _wait_for(lambda: t._failing('rewrite'), 5)
	for _ in range(10):
		t._failed('rewrite', 'No space left on device', False)
	monkeypatch.undo()
	t['K'] = ['K', 'mine-first']  # this process, first
	assert _wait_for(lambda: not t.appendQueue)
	_append_external(p, b'K\ttheirs-later\n')  # another process, later
	t._worked('rewrite')
	assert _wait_for(lambda: not t.deSynced and not t._damaged, 5)
	t.close()
	assert t['K'] == ['K', 'theirs-later'] and _back(p)['K'] == ['K', 'theirs-later']


def test_tsvzed_legacy_damaged_store_whose_rewrite_is_refused_still_appends_its_rows(tmp_path, monkeypatch, capsys):
	# The refusal said 'rows that can be written are still appended', but while a failed rewrite's damage was there
	# the background writer held them, and a refused rewrite never gets through: they were held for good.
	p = str(tmp_path / 'refused.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, encoding='cp1252')
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, 'v']
	assert _wait_for(lambda: not t.appendQueue)
	t['k1'] = ['k1', 'upd']
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv\n')
	# the failed rewrite is tried again only at _worked() below, however long this thread stalls before it
	monkeypatch.setattr(TSVZ, '_FAILURE_RETRY_FIRST', float('inf'))
	t.hardMapToFile()
	monkeypatch.undo()
	with open(p, 'ab') as g:  # another process appends under the file lock, which the background rewrite waits for
		TSVZ._lockFile(g)
		t._worked('rewrite')  # the rewrite is tried again now
		assert t._damaged
		g.write(b'x\t\x81\n')  # a byte cp1252 cannot decode: merged as U+FFFD, which it cannot write
		g.flush()
		TSVZ._unlockFile(g)
	assert _wait_for(lambda: 'x' in t, 5)
	assert _wait_for(lambda: t._refusedAt is not None, 5)
	out = capsys.readouterr().out
	assert 'Refused at' in out and 'still appended. The file is damaged (a rewrite of this object\'s failed)' in out, out
	t['new'] = ['new', 'N']
	assert _wait_for(lambda: not t.appendQueue and b'new\tN' in _bytes(p), 5), 'the row was held'
	t.shutdownEvent.set()
	t.appendThread.join()


def _readerStops(codec, data):
	"""True when the codec's file reader (GzipFile, BZ2File, ...), reading ``data`` from its start, fails before its
	end, as a read of the file does."""
	try:
		with TSVZ._codecModule(codec).open(io.BytesIO(data), 'rb') as f:
			f.read()
	except Exception:
		return True
	return False


class _QuotaFileIO(io.FileIO):
	"""A file on a disk with room for ``room`` more bytes, as the kernel has it: a write takes what fits (a short
	write) and the next one fails with ENOSPC. What reached the disk is exactly the first bytes written; when the write
	fails, the file is cut there too (as a rewrite of new content longer than the old leaves it, with nothing of the
	old bytes after it)."""

	def __init__(self, path, room):
		io.FileIO.__init__(self, os.open(path, os.O_RDWR | os.O_CREAT, 0o666), 'r+', closefd=True)
		self.room = room

	def write(self, data):
		if not self.room:
			io.FileIO.truncate(self, self.tell())
			raise OSError(errno.ENOSPC, 'No space left on device')
		data = bytes(data)[:self.room]
		self.room -= len(data)
		return io.FileIO.write(self, data)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
@pytest.mark.parametrize('room', [10, 100, 5000, 20000])
def test_tsvzed_legacy_compressed_rewrite_cut_short_mid_stream_then_appended_to_is_merged(tmp_path, monkeypatch, suffix, room):
	# What an interrupted or full-disk compressed rewrite really leaves is a member cut short: its header and part of
	# its stream, no end. The damage noted is exactly those bytes, so what another process appends after them (a
	# whole member of its own) is the tail the merge decodes, from its first byte: a clean member sequence, which
	# decodes whole, although the file read from its start stops at the cut. (The stub of _failing_rewrite writes
	# raw bytes as the partial; this is the codec's own writer cut short by the disk, and the file cut where it
	# stopped, as _QuotaFileIO does.)
	p = str(tmp_path / ('cut.' + suffix))
	codec = suffix.rpartition('.')[2]
	t = _stopped(p)
	rng = random.Random(1)
	for i in range(3000):
		t['k%d' % i] = ['k%d' % i, '%x' % rng.getrandbits(64)]
	t.commitAppendToFile()
	t['k1'] = ['k1', 'upd']
	t.commitAppendToFile()
	rows = dict(t)
	monkeypatch.setattr(TSVZ, '_openUntruncated', lambda fileName: io.BufferedRandom(_QuotaFileIO(fileName, room)))
	t.hardMapToFile()
	monkeypatch.undo()
	assert t.deSynced and dict(t) == rows
	cut = _bytes(p)
	assert len(cut) == room and t._known[1:2] == (room,) and t._known[2].digest() == __import__('hashlib').sha256(cut).digest()
	member = TSVZ._compressBytes(codec, b'ext\tB\nk2\t\n')
	_append_external(p, member)  # space is back: another process appends a member
	whole = _bytes(p)
	assert whole[room:] == member  # the tail the merge decodes starts at the member's first byte
	assert _readerStops(codec, whole)  # read from the start by the codec's reader, the file stops at the cut
	assert TSVZ._decodeMembers(codec, whole[room:]) == (b'ext\tB\nk2\t\n', [])
	assert t.rewrite()
	expected = dict(rows, ext=['ext', 'B'])
	del expected['k2']
	assert dict(t) == expected and _back(p) == expected and not t.deSynced


_CUT_TMPFS_SCRIPT = r"""
import hashlib, json, os, random, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
suffix, d = sys.argv[2], sys.argv[3]
codec = suffix.rpartition('.')[2]
p = os.path.join(d, 'store.' + suffix)
filler = os.path.join(d, 'filler')
t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.001, verbose=False)
t.shutdownEvent.set()
t.appendThread.join()
rng = random.Random(1)
for i in range(3000):
	t['k%d' % i] = ['k%d' % i, '%x' % rng.getrandbits(64)]
t.commitAppendToFile()
t['k1'] = ['k1', 'upd']
t.commitAppendToFile()
for i in range(3000, 6000):  # queued: the rewrite needs pages the file it writes over does not have
	t['k%d' % i] = ['k%d' % i, '%x' % rng.getrandbits(64)]
rows = dict(t)
real = TSVZ._writeLines

def filling(*args, **kwargs):  # as the rewrite starts, another writer fills the disk but for 3 pages
	with open(filler, 'wb', buffering=0) as f:  # unbuffered: nothing is left for its close to fail on
		try:
			while True:
				f.write(b'\0' * 4096)
		except OSError:
			pass
	os.truncate(filler, os.path.getsize(filler) - 3 * 4096)
	return real(*args, **kwargs)

TSVZ._writeLines = filling
t.hardMapToFile()  # runs out of room mid-stream
TSVZ._writeLines = real
os.remove(filler)
cut = open(p, 'rb').read()
result = {'deSynced': t.deSynced, 'cut': len(cut), 'damage': [t._known[1], t._known[2].digest() == hashlib.sha256(cut).digest()]}
member = TSVZ._compressBytes(codec, b'ext\tB\nk2\t\n')
with open(p, 'ab') as g:
	g.write(member)
whole = open(p, 'rb').read()
result['head'] = cut[:6].hex()
result['tail'] = whole[len(cut):len(cut) + 6].hex()
try:
	with TSVZ._codecModule(codec).open(__import__('io').BytesIO(whole), 'rb') as f:
		f.read()
	result['wholeStops'] = False
except Exception:
	result['wholeStops'] = True
result['rewrite'] = t.rewrite()
expected = dict(rows, ext=['ext', 'B'])
del expected['k2']
result['memory'] = dict(t) == expected
result['file'] = TSVZ.readTabularFile(p, header='key\tval', verbose=False) == expected
print(json.dumps(result))
"""


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
def test_tsvzed_legacy_compressed_rewrite_cut_short_by_a_really_full_disk_then_appended_to_is_merged(tmp_path, suffix):
	result = _full_tmpfs(tmp_path, suffix, script=_CUT_TMPFS_SCRIPT)
	print(result)
	assert result['deSynced'] and 0 < result['cut'] and result['damage'] == [result['cut'], True], result
	assert result['wholeStops'], result  # read from its start, the file stops at the cut
	assert result == dict(result, rewrite=True, memory=True, file=True), result


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('method', ['hardMapToFile', 'mapToFile'])
def test_tsvzed_legacy_rewrite_memory_does_not_grow_with_the_store(tmp_path, suffix, method):
	# A rewrite encoded the whole store before writing it (to refuse a row that cannot be written before anything
	# is): its peak grew with the store, 159 MiB for 1,000,000 rows (47.6 MiB), where main 1688d25 took 64 MiB. It
	# now checks every row of a flat snapshot of the cells, dropping each, then encodes them again a chunk at a
	# time as it writes: what grows with the store is the snapshot (8 bytes a cell, 4 a row), not the rows' bytes.
	import tracemalloc
	peaks = []
	sizes = []
	for n in (25000, 100000):
		p = str(tmp_path / ('big%d.%s' % (n, suffix)))
		t = _stopped(p)
		for i in range(n):  # straight into memory: a rewrite has it all to write
			TSVZ.OrderedDict.__setitem__(t, 'key%08d' % i, ['key%08d' % i, 'value-%08d some other text %d' % (i, i)])
		t.dirty = True
		sizes.append(sum(len(row[0]) + len(row[1]) + 2 for row in t.values()))
		tracemalloc.start()
		try:
			getattr(t, method)()
			peaks.append(tracemalloc.get_traced_memory()[1])
		finally:
			tracemalloc.stop()
		assert _back(p) == dict(t)
	rows = 100000 - 25000
	# two cells: 20 bytes a row, and 8 more for the list of the rows while they are copied (159 on 50ea158)
	assert peaks[1] - peaks[0] < 36 * rows, (peaks, sizes)


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('method', ['mapToFile', 'hardMapToFile'])
def test_tsvzed_legacy_row_changed_in_place_between_the_check_and_the_write_is_written_as_checked(tmp_path, monkeypatch, capsys, suffix, method):
	# 87359a4 encoded each row again from memory as it wrote it: a row changed in place between the check and the
	# write (not a set, which replaces the row and queues it) so that it could no longer be encoded was left out.
	# In place (mapToFile on an uncompressed file) every later row was then written a line early and the tail cut
	# off: each key after it held the next key's cells and the last row was gone. The write now encodes a flat
	# snapshot of the cells taken with the check: it writes what it checked, every row in its place.
	p = str(tmp_path / ('inplace.' + suffix))
	t = _stopped(p)
	for i in range(8):
		t['k%d' % i] = ['k%d' % i, 'value%d' % i]
	t.commitAppendToFile()
	t['k1'] = ['k1', 'a longer value than it had']  # an in-place rewrite moves every row after it
	rows = dict((key, list(row)) for key, row in t.items())
	realLines = TSVZ._writeLines
	changed = []

	def change():  # between the check and the write
		if not changed:
			changed.append(1)
			t['k2'][1] = 'bad\udcff'  # another thread changes the row in place

	monkeypatch.setattr(TSVZ, '_writeLines', lambda *args, **kwargs: change() or realLines(*args, **kwargs))
	getattr(t, method)()  # explicit: nothing to refuse, nothing raised
	monkeypatch.undo()
	assert changed
	assert 'Refused' not in capsys.readouterr().out
	assert _back(p) == rows, 'a row was left out, and the rows after it moved'
	assert not t.dirty and not t.deSynced


class _FlakyHandler(object):
	"""An ``errors`` handler that writes '?' for what it is given, except at its ``fail``-th call, where it raises."""

	def __init__(self, fail):
		self.calls = 0
		self.fail = fail

	def __call__(self, error):
		self.calls += 1
		if self.calls == self.fail:
			raise error
		return '?', error.end


# --- seventh review round: an append to an empty file, the background writer, a flat snapshot ----------
@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
def test_tsvzed_legacy_append_to_an_empty_file_writes_the_header_first(tmp_path, monkeypatch, suffix):
	# A file left empty (here by a rewrite cut short before its first byte, set up by the stub) holds no header.
	# Another process's TSVZed appended its rows there with no header: its own reload took the first one for the
	# header (a mismatch, the row lost), and the store whose rewrite failed overwrote them, with a warning. Main
	# 1688d25 appended the same. An append to an empty file now writes the header first, as creating the file does.
	p = str(tmp_path / ('empty.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch)  # leaves the file empty
	t.hardMapToFile()
	monkeypatch.undo()
	assert os.path.getsize(p) == 0 and t._known[1] == 0
	other = _stopped(p, verbose=False)  # another process's TSVZed on the store
	other['fromB'] = ['fromB', 'B']
	other.commitAppendToFile()
	assert _back(p) == {'fromB': ['fromB', 'B']}  # the header first: the row is a row
	other.reload()
	assert dict(other) == {'fromB': ['fromB', 'B']}
	other.close()
	assert t.rewrite()
	assert dict(t) == dict(rows, fromB=['fromB', 'B']) and _back(p) == dict(t)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('strict', [True, False])
def test_append_tabular_file_to_an_empty_file_writes_the_header_first(tmp_path, suffix, strict):
	# appendTabularFile refused an empty file with a header (strict: 'Header mismatch'), or appended the row with
	# no header (not strict), where a read then took it for the header, as on main 1688d25.
	p = str(tmp_path / ('empty.' + suffix))
	open(p, 'wb').close()
	TSVZ.appendTabularFile(p, ['a', '1'], header='key\tval', strict=strict)
	TSVZ.appendLinesTabularFile(p, [['b', '2']], header='key\tval', strict=strict)
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, verbose=False) == {'a': ['a', '1'], 'b': ['b', '2']}
	if suffix == 'tsv':
		assert _bytes(p) == b'key\tval\na\t1\nb\t2\n'
	q = str(tmp_path / ('none.' + suffix))
	open(q, 'wb').close()
	TSVZ.appendTabularFile(q, ['c', '3'], header='', strict=strict)  # no header to write
	assert TSVZ.readTabularFile(q, header='', verbose=False) == {'c': ['c', '3']}


def test_append_tabular_file_to_an_empty_file_refuses_a_header_it_cannot_write(tmp_path):
	p = str(tmp_path / 'empty.tsv')
	open(p, 'wb').close()
	with pytest.raises(TSVZ.TSVZEncodeError):
		TSVZ.appendTabularFile(p, ['a', '1'], header='key\tv\udcff', strict=False)
	assert _bytes(p) == b''
	q = str(tmp_path / 'full.tsv')
	with open(q, 'wb') as g:
		g.write(b'key\tv\xff\nx\t1\n')
	TSVZ.appendTabularFile(q, ['a', '1'], header='key\tv\udcff', strict=False)  # the header is only compared here
	assert _bytes(q).endswith(b'\na\t1\n')


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzedlite_append_to_an_empty_file_writes_the_header_first(tmp_path, suffix):
	p = str(tmp_path / ('lite.' + suffix))
	open(p, 'wb').close()
	lite = TSVZ.TSVZedLite(p, header='key\tval', strict=False)
	lite['a'] = ['a', '1']
	assert lite['a'] == ['a', '1']
	lite.close()
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, verbose=False) == {'a': ['a', '1']}
	lite = TSVZ.TSVZedLite(p, header='key\tval')
	assert dict(lite) == {'a': ['a', '1']}
	lite.clear_file()  # its own header once, as before
	lite['b'] = ['b', '2']
	lite.close()
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, verbose=False) == {'b': ['b', '2']}
	if suffix == 'tsv':
		assert _bytes(p) == b'key\tval\nb\t2\n'


@pytest.mark.parametrize('change', [b'K\ttheirs\n', b'K\t\n'])
def test_tsvzed_legacy_merge_takes_another_process_change_of_a_key_a_rewrite_wrote_from_the_queue(tmp_path, monkeypatch, change):
	# A rewrite wrote the queued rows (memory holds them) but never dropped them from the queue: after a later failed
	# rewrite, the merge skipped their keys as still queued, and another process's change of one was dropped without
	# a warning; the stale row was then appended after the rewrite, over it.
	p = str(tmp_path / 'stale.tsv')
	t = _stopped(p)
	rows = _many(t, 5)
	t['K'] = ['K', 'mine']  # queued
	t.hardMapToFile()  # writes it
	assert not t.appendQueue, 'the rows the rewrite wrote are still queued'
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	_append_external(p, change)  # another process, after the damage: sets or deletes K
	assert t.rewrite()
	t.commitAppendToFile()
	expected = dict(rows, K=['K', 'theirs'])
	if change == b'K\t\n':
		del expected['K']
	assert dict(t) == expected and _back(p) == expected


def test_tsvzed_legacy_stale_queued_tombstone_is_not_appended_over_another_process_row(tmp_path):
	# A tombstone a rewrite already wrote stayed queued: rewrite() appended it before it reloaded another process's
	# later row of that key, which was deleted from the file and memory.
	p = str(tmp_path / 'tomb.tsv')
	t = _stopped(p)
	rows = _many(t, 5)
	del t['k2']  # a tombstone, queued
	t.mapToFile()  # writes memory without k2
	assert not t.appendQueue
	_append_external(p, b'k2\tback\n')  # another process sets it again
	t.checkExternalChanges()  # the next tick
	t.rewrite()
	expected = dict(rows, k2=['k2', 'back'])
	assert dict(t) == expected and _back(p) == expected


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_merge_orders_the_keys_as_a_read_of_the_file_does(tmp_path, monkeypatch, suffix):
	# A merged delete and set again of a key memory held kept the key's old place (OrderedDict.__setitem__ on a key
	# it has), where reading the file moves it to the end; a key only set keeps its place, as a read keeps it.
	p = str(tmp_path / ('order.' + suffix))
	t = _stopped(p)
	_many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	_append_external(p, _compressedAs(suffix, b'k1\t\nnew\tN\nk1\tagain\nk3\tset\nn2\tA\nn2\t\nn2\tB\n'))
	assert t.rewrite()
	t.commitAppendToFile()
	assert list(t) == ['k0', 'k2', 'k3', 'k4', 'new', 'k1', 'n2'], list(t)
	assert list(t) == list(_back(p)) and dict(t) == _back(p)
	assert t['k1'] == ['k1', 'again'] and t['k3'] == ['k3', 'set'] and t['n2'] == ['n2', 'B']


def _damaged_with_defaults(p, monkeypatch, suffix):
	"""A three-column store with defaults whose rewrite failed part way, and another process's appends after the
	damage: a row with an empty cell, new defaults, and another such row. Returns it and what to expect."""
	t = _stopped(p, header='key\tval\tx', defaults=[TSVZ.DEFAULTS_INDICATOR_KEY, 'D0'])
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, 'v', 'x']
	t.commitAppendToFile()
	t['k1'] = ['k1', 'upd', 'x']
	t.commitAppendToFile()
	rows = dict(t)
	_failing_rewrite(monkeypatch, partial=b'key\tval\tx\nk0\tv\tx\n')
	t.hardMapToFile()
	monkeypatch.undo()
	assert t._damaged
	theirs = b'e1\t\tX\n' + TSVZ.DEFAULTS_INDICATOR_KEY.encode() + b'\tD1\t\ne2\t\tX\n'
	_append_external(p, _compressedAs(suffix, theirs))
	return t, dict(rows, e1=['e1', 'D0', 'X'], e2=['e2', 'D1', 'X'])


def test_tsvzed_legacy_merge_refused_for_another_header_still_reports_a_damaged_stream(tmp_path, monkeypatch, capsys):
	# The header check returned before the reporter was flushed: the 'compressed stream ... is damaged' note was lost.
	p = str(tmp_path / 'noted.tsv.gz')
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch)  # left empty
	t.hardMapToFile()
	monkeypatch.undo()
	assert t._known[1] == 0
	rng = random.Random(2)
	theirs = b'id\tname\n' + b''.join(b'x%d\t%x\n' % (i, rng.getrandbits(64)) for i in range(20000))  # decoded in pieces
	_append_external(p, TSVZ._compressBytes('gz', theirs) + b'\x1f\x8b\x08\x00 damaged member')
	capsys.readouterr()
	assert t.rewrite()
	captured = capsys.readouterr()
	assert 'compressed stream another process appended is damaged' in captured.err, captured
	assert 'Overwriting external changes' in captured.out and "'id\\tname'" in captured.out, captured
	assert dict(t) == rows and _back(p) == rows


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('partial', [b'', b'key\tval\nk0\tv0\n'])
def test_tsvzed_legacy_file_replaced_after_a_failed_rewrite_is_not_merged_though_it_begins_with_the_damage(tmp_path, monkeypatch, capsys, suffix, partial):
	# The merge took any file that begins with the bytes the damage left for that file appended to: a file another
	# process wrote whole and renamed over it (or removed and made again), beginning with the same bytes (with an
	# empty damage, any file with this store's header), was merged as appends. The damage now notes which file it is.
	p = str(tmp_path / ('replaced.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=partial)
	t.hardMapToFile()
	monkeypatch.undo()
	assert _bytes(p) == partial
	content = partial + _compressedAs(suffix, (b'' if partial else b'key\tval\n') + b'other\tX\n')
	with open(p + '.new', 'wb') as g:
		g.write(content)
	os.replace(p + '.new', p)  # another process's whole rewrite of the store
	capsys.readouterr()
	assert t.rewrite()
	assert 'Overwriting external changes' in capsys.readouterr().out
	assert dict(t) == rows and _back(p) == rows and not t._damaged


def test_tsvzed_legacy_rewrite_in_place_that_begins_with_the_damage_is_merged_as_the_readme_says(tmp_path, monkeypatch, capsys):
	# What cannot be told from an append (README): the same file, written again in place, beginning with the damage.
	p = str(tmp_path / 'inplace.tsv')
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
	t.hardMapToFile()
	monkeypatch.undo()
	with open(p, 'r+b') as g:  # another process's rewrite of the same file
		g.truncate(0)
		g.write(b'key\tval\nk0\tv0\nother\tX\n')
	assert t.rewrite()
	assert 'Overwriting external changes' not in capsys.readouterr().out
	assert dict(t) == dict(rows, other=['other', 'X']) and _back(p) == dict(t)


# --- eighth review round: one append helper, rows kept queued until written, member-by-member merge -------
def _text(p):
	"""What the file ``p`` holds, decoded through its codec."""
	with TSVZ.openFileAsCompressed(p, mode='rb') as f:
		return f.read()


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
def test_append_to_an_empty_compressed_file_looks_and_writes_under_the_file_lock(tmp_path, suffix):
	# appendLinesTabularFile looked at a compressed file's size and wrote the header with no lock (main 1688d25
	# took none either), so two writers could both find it empty and both write the header: the second one was
	# read as a row. The look and the write now hold the path's lock and the file lock, as an uncompressed one did.
	p = str(tmp_path / ('race.' + suffix))
	open(p, 'wb').close()
	name = '_holdsNothing' if hasattr(TSVZ, '_holdsNothing') else '_isEmptyFile'
	real = getattr(TSVZ, name)
	others = []

	def looking(*args, **kwargs):
		empty = real(*args, **kwargs)
		if not others:  # another writer appends while this one has looked and not yet written
			other = threading.Thread(target=TSVZ.appendTabularFile, args=(p, ['b', '2']), kwargs={'header': 'key\tval'})
			others.append(other)
			other.start()
			other.join(0.5)
		return empty

	try:
		setattr(TSVZ, name, looking)
		TSVZ.appendTabularFile(p, ['a', '1'], header='key\tval')
		others[0].join(5)
	finally:
		setattr(TSVZ, name, real)
	assert _text(p).count(b'key\tval\n') == 1, _text(p)
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == {'a': ['a', '1'], 'b': ['b', '2']}


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
def test_append_of_a_store_with_no_header_to_an_empty_file_writes_no_blank_line(tmp_path, suffix):
	# TSVZed.commitAppendToFile and TSVZedLite tested self.header, which is [''] (true) for a store with no header,
	# and wrote a blank first line to an empty file; appendLinesTabularFile tested any(header). One rule now.
	p = str(tmp_path / ('bare.' + suffix))
	open(p, 'wb').close()
	t = _stopped(p, header='')
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t.close()
	assert _text(p) == b'a\t1\n'
	q = str(tmp_path / ('lite.' + suffix))
	open(q, 'wb').close()
	lite = TSVZ.TSVZedLite(q, header='')
	lite['a'] = ['a', '1']
	lite.close()
	assert _text(q) == b'a\t1\n'


def test_tsvzedlite_encodes_its_header_only_to_write_it(tmp_path, monkeypatch):
	# TSVZedLite sanitized and encoded its header at every write, although only an empty file is written one.
	p = str(tmp_path / 'lite.tsv')
	lite = TSVZ.TSVZedLite(p, header='key\tval')
	real = TSVZ._encodeRow
	headers = []

	def encode(*args, **kwargs):
		if kwargs.get('what') == 'header':
			headers.append(args)
		return real(*args, **kwargs)

	monkeypatch.setattr(TSVZ, '_encodeRow', encode)
	for i in range(20):
		lite['k%d' % i] = ['k%d' % i, 'v']
	del lite['k0']
	assert headers == []
	lite.fileObj.truncate(0)  # emptied by another hand: the next write puts the header first
	lite['z'] = ['z', '1']
	assert len(headers) == 1
	lite.close()
	assert _bytes(p) == b'key\tval\nz\t1\n'


def _damaged_compressed(p, monkeypatch, suffix):
	"""A compressed store whose rewrite failed once it had written a whole member (the header and k0): the damage
	holds bytes, and what another process appends after it is merged. Returns it and its rows."""
	t = _stopped(p)
	rows = _many(t, 5)
	_failing_rewrite(monkeypatch, partial=_compressedAs(suffix, b'key\tval\nk0\tv0\n'))
	t.hardMapToFile()
	monkeypatch.undo()
	assert t._damaged and t._known[1] > 0 and t.deSynced
	return t, rows


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
def test_tsvzed_legacy_merge_keeps_an_intact_member_another_process_appended_before_one_cut_short(tmp_path, monkeypatch, capsys, suffix):
	# The merge decoded what followed the damage through the codec's buffered reader (GzipFile, BZ2File, LZMAFile,
	# ZstdFile): an intact member followed by one cut short (another process stopped part way) decoded to nothing,
	# so the intact member's rows were not merged, and the rewrite erased them from the file. It decodes member by
	# member: every complete one is kept; one cut short is left out whole (5.4; before, its whole lines were kept).
	p = str(tmp_path / ('members.' + suffix))
	t, rows = _damaged_compressed(p, monkeypatch, suffix)
	rng = random.Random(3)
	cut = _compressedAs(suffix, b''.join(b'c%d\t%x\n' % (i, rng.getrandbits(32)) for i in range(30000)))
	_append_external(p, _compressedAs(suffix, b'B1\tfromB\nB2\tfromB\n') + cut[:len(cut) // 2])
	capsys.readouterr()
	assert t.rewrite()
	err = capsys.readouterr().err
	assert 'cut short' in err and 'Overwriting external changes' not in err, err
	assert t['B1'] == ['B1', 'fromB'] and t['B2'] == ['B2', 'fromB']
	assert not [key for key in t if key.startswith('c')]
	assert dict(t) == dict(rows, B1=['B1', 'fromB'], B2=['B2', 'fromB']) and _back(p) == dict(t)


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
def test_tsvzed_legacy_merge_reports_bytes_after_another_process_member_that_do_not_decode(tmp_path, monkeypatch, capsys, suffix):
	# Bytes after a complete bz2 or xz stream that do not begin one were taken for its end by BZ2File and LZMAFile,
	# without an error: the merge said nothing of them, where gzip's were reported as damage. Every codec reports
	# them now; the member before them is merged.
	p = str(tmp_path / ('garbage.' + suffix))
	t, rows = _damaged_compressed(p, monkeypatch, suffix)
	_append_external(p, _compressedAs(suffix, b'B1\tfromB\n') + b'not a member of any codec')
	capsys.readouterr()
	assert t.rewrite()
	err = capsys.readouterr().err
	assert 'compressed stream another process appended is damaged' in err and 'do not decode' in err, err
	assert dict(t) == dict(rows, B1=['B1', 'fromB']) and _back(p) == dict(t)


def _empty_stream(p):
	"""Make ``p`` a compressed file that holds only an empty stream, as a codec's writer closed with nothing
	written leaves it (ZstdFile writes no frame then: an empty frame is written instead)."""
	with TSVZ.openFileAsCompressed(p, mode='wb'):
		pass
	if not os.path.getsize(p):
		with open(p, 'wb') as g:
			g.write(TSVZ._compressBytes(p.rpartition('.')[2], b''))
	assert os.path.getsize(p) > 0 and _text(p) == b''


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
@pytest.mark.parametrize('writer', ['append', 'tsvzed', 'lite'])
def test_append_to_a_compressed_file_holding_only_an_empty_stream_writes_the_header_first(tmp_path, suffix, writer):
	# An append looked at the compressed file's size on disk: one holding only an empty stream (gzip.open(p,
	# 'wb').close(), a commit that wrote nothing and closed its codec writer) was not empty, so no header was
	# written, and a read took the first row for the header (a mismatch, the row lost).
	p = str(tmp_path / ('stream.' + suffix))
	_empty_stream(p)
	if writer == 'append':
		TSVZ.appendTabularFile(p, ['a', '1'], header='key\tval')
	elif writer == 'tsvzed':
		t = _stopped(p)
		t['a'] = ['a', '1']
		t.commitAppendToFile()
		t.close()
	else:
		lite = TSVZ.TSVZedLite(p, header='key\tval', strict=False)
		lite['a'] = ['a', '1']
		lite.close()
	assert _text(p) == b'key\tval\na\t1\n'
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == {'a': ['a', '1']}


@pytest.mark.parametrize('suffix', ALL_SUFFIXES[1:])
def test_tsvzed_legacy_commit_that_writes_nothing_leaves_nothing_in_a_compressed_file(tmp_path, suffix):
	# A commit whose only row was refused (changed in place to text the encoding cannot hold) closed its codec
	# writer with nothing written: an empty stream was left in the empty file, and the next append wrote no header.
	p = str(tmp_path / ('nothing.' + suffix))
	open(p, 'wb').close()
	t = _stopped(p, encoding='ascii')
	t['a'] = ['a', '1']
	t['a'][1] = '\xe9'  # changed in place: the queued row cannot be written now
	t.commitAppendToFile()
	assert os.path.getsize(p) == 0
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	assert _text(p) == b'key\tval\nb\t2\n'
	t.close()


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
def test_append_lines_to_a_file_another_process_makes_empty_meanwhile_writes_the_header_first(tmp_path, monkeypatch, suffix):
	# appendLinesTabularFile(createIfNotExist=True) found the file missing, formatted the rows for a file it would
	# create with the header, and passed no header to write; another process made the file, empty, before
	# _verifyFileExistence looked, so the rows went into it with no header (haiku create-race): the first one was
	# then read as the header.
	p = str(tmp_path / ('race.' + suffix))
	real = TSVZ._verifyFileExistence

	def made(fileName, *args, **kwargs):
		open(fileName, 'wb').close()  # another process makes the file, empty
		return real(fileName, *args, **kwargs)

	monkeypatch.setattr(TSVZ, '_verifyFileExistence', made)
	TSVZ.appendLinesTabularFile(p, [['a', '1']], header='key\tval', createIfNotExist=True)
	monkeypatch.undo()
	assert _text(p) == b'key\tval\na\t1\n'
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False) == {'a': ['a', '1']}


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('cut', [True, False])
def test_tsvzed_legacy_append_cut_short_after_a_failed_rewrite_is_not_merged_over_memory(tmp_path, monkeypatch, suffix, cut):
	# commitAppendToFile took the rows off the queue before it wrote them and never put them back. Its append to a
	# file a failed rewrite damaged, cut short on the full disk that caused the damage, left a torn row there; the
	# next rewrite's merge took it for another process's and it replaced memory's good row (rv8 r3: K became
	# ['K', 'a-long'], where main kept the good value). The rows stay queued until they are on disk, so the merge
	# keeps memory's row for their keys, and the torn bytes are cut off again (``cut``; else they stay, as when
	# that fails too).
	p = str(tmp_path / ('torn.' + suffix))
	t, rows = _damaged_compressed(p, monkeypatch, suffix) if suffix != 'tsv' else (None, None)
	if t is None:
		t = _stopped(p)
		rows = _many(t, 5)
		_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv0\n')
		t.hardMapToFile()
		monkeypatch.undo()
	damaged = _bytes(p)
	t['K'] = ['K', 'a-long-good-value']
	torn = _tear_first_append(monkeypatch, p)
	if not cut:
		monkeypatch.setattr(TSVZ.os, 'ftruncate', lambda fd, size: (_ for _ in ()).throw(OSError(28, 'No space left on device')))
	t.commitAppendToFile()
	monkeypatch.undo()
	assert torn and list(t.appendQueue)[-1] == ['K', 'a-long-good-value']
	assert (_bytes(p) == damaged) == cut, _bytes(p)
	t._worked('append')
	t._worked('rewrite')
	assert t.rewrite(force=True)
	assert t['K'] == ['K', 'a-long-good-value'] and _back(p)['K'] == ['K', 'a-long-good-value']
	assert not t.appendQueue and dict(t) == dict(rows, K=['K', 'a-long-good-value']) == _back(p)


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_append_whose_sync_fails_keeps_its_rows_queued(tmp_path, monkeypatch, capsys, suffix):
	# release_file_obj swallowed a failed flush or sync: the append counted as done, its rows off the queue, though
	# they may not be on disk. The sync is the append's own now, and its failure fails it: the rows stay queued.
	p = str(tmp_path / ('sync.' + suffix))
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['b'] = ['b', '2']

	def failing(fd):
		raise OSError(errno.EIO, 'Input/output error')

	monkeypatch.setattr(TSVZ, '_fsync', failing)
	t.commitAppendToFile()
	monkeypatch.undo()
	assert 'Input/output error' in capsys.readouterr().out
	assert list(t.appendQueue) == [['b', '2']] and t._failing('append') and not t.writeLock.locked()
	t.close()
	assert _back(p) == {'a': ['a', '1'], 'b': ['b', '2']}


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
@pytest.mark.parametrize('empty', ['no byte', 'empty stream'])
def test_strict_readers_take_an_existing_empty_legacy_file_for_an_empty_store(tmp_path, suffix, empty):
	# A strict read refused an existing empty legacy file ('Header mismatch'), as main 1688d25 and 3.39 did, though
	# an append now takes it for a store missing its header and writes the header first: a TSVZed(strict=True)
	# restarted after a rewrite that left the file empty failed in its constructor. Such a file (no byte, or only
	# empty compressed streams) reads as an empty store with the given header (the spec says nothing of legacy
	# stores, §5.2); README L9.
	p = str(tmp_path / ('empty.' + suffix))
	if empty == 'no byte':
		open(p, 'wb').close()
	elif suffix == 'tsv':
		pytest.skip('an uncompressed file has no empty stream')
	else:
		_empty_stream(p)
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, verbose=False) == {}
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, lastLineOnly=True, verbose=False) in ({}, None, [])
	t = TSVZ.TSVZed(p, header='key\tval', strict=True, rewrite_on_load=False, append_check_delay=0.001)
	assert dict(t) == {} and t.correctColumnNum == 2
	t['a'] = ['a', '1']
	t.close()
	assert TSVZ.readTabularFile(p, header='key\tval', strict=True, verbose=False) == {'a': ['a', '1']}
	q = str(tmp_path / ('lite.' + suffix))
	if empty == 'no byte':
		open(q, 'wb').close()
	else:
		_empty_stream(q)
	lite = TSVZ.TSVZedLite(q, header='key\tval', strict=True)
	assert dict(lite) == {}
	lite['b'] = ['b', '2']
	lite.close()
	assert TSVZ.readTabularFile(q, header='key\tval', strict=True, verbose=False) == {'b': ['b', '2']}


def test_tsvzed_legacy_map_to_file_of_a_strict_store_writes_the_header_to_an_empty_file(tmp_path):
	# mapToFile compared the empty file's first line with the header and, strict, refused it (a mismatch) before it
	# fell back on hardMapToFile; the file holds nothing to mismatch: the header is written.
	p = str(tmp_path / 'map.tsv')
	t = _stopped(p, strict=True)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	open(p, 'wb').close()
	t.externalFileUpdateTime = TSVZ.getFileUpdateTimeNs(p)
	t.mapToFile()
	assert _bytes(p) == b'key\tval\na\t1\n'
	t.close()


@pytest.mark.parametrize('suffix', ALL_SUFFIXES)
def test_tsvzed_legacy_append_landing_while_the_damage_is_read_is_merged_not_taken_for_damage(tmp_path, monkeypatch, capsys, suffix):
	# The damage is the bytes the file held when it was looked at (fstat), read through to there: bytes another
	# writer (one that takes no lock) appends while they are read are not counted in it, and the merge takes them in.
	p = str(tmp_path / ('during.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	real = os.read
	landed = []

	def reading(fd, n):
		if not landed:
			landed.append(1)
			_append_external(p, _compressedAs(suffix, b'late\tL\n'))  # lands while the damage is read
		return real(fd, n)

	_failing_rewrite(monkeypatch, partial=_compressedAs(suffix, b'key\tval\nk0\tv0\n'))
	monkeypatch.setattr(TSVZ.os, 'read', reading)
	t.hardMapToFile()
	monkeypatch.undo()
	assert landed and t._known[1] < os.path.getsize(p)
	capsys.readouterr()
	assert t.rewrite()
	assert t['late'] == ['late', 'L'] and dict(t) == dict(rows, late=['late', 'L']) and _back(p) == dict(t)
	assert 'Overwriting external changes' not in capsys.readouterr().out




# --- one writer thread, the bytes a store knows of its file, the stores alive at exit ----------
_CTRL_C_SCRIPT = r"""
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import TSVZ
mode, p = sys.argv[2], sys.argv[3]
real = TSVZ._writeLines
hits = [500] if mode != 'twice' else [500, 1500]

def slow(file, header, lines, chunk=1 << 20, codec=None):  # a rewrite slow enough to be interrupted, as a big one is
	def rows():
		for i, line in enumerate(lines):
			if hits and i == hits[0]:
				hits.pop(0)
				os.kill(os.getpid(), signal.SIGINT)  # Ctrl-C
			if i % 100 == 0:
				time.sleep(10 if mode == 'twice' and i > 1500 else 0.01)
			yield line
	return real(file, header, rows(), 4096, codec)

if mode == 'init':
	TSVZ._writeLines = slow
	TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=True)  # a Ctrl-C in its rewrite_on_load ends the program
else:
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, rewrite_on_exit=True)
	TSVZ._writeLines = slow
	if mode == 'close':
		t.close()  # a Ctrl-C in its rewrite ends the program
	# else the program ends, and the rewrite_on_exit is made at exit: a Ctrl-C then, once or twice
"""


@pytest.mark.skipif(os.name != 'posix', reason='the program sends itself a real SIGINT')
@pytest.mark.parametrize('mode', ['init', 'close', 'exit', 'twice'])
def test_tsvzed_legacy_ctrl_c_during_a_rewrite_never_cuts_it(tmp_path, mode):
	# A Ctrl-C lands in the wait of the thread that asked for the write, never in the write: the store's writer
	# thread finishes it, also once the program ends (one in the constructor's rewrite of a .tsv.gz left nothing
	# readable). At exit a first Ctrl-C keeps waiting for the write, and says so; a second abandons it.
	p = str(tmp_path / 'ki.tsv.gz')
	expected = dict(('k%d' % i, ['k%d' % i, 'new%d' % i]) for i in range(5000))
	with gzip.open(p, 'wt') as f:
		f.write('key\tval\n' + ''.join('k{0}\tv{0}\nk{0}\tnew{0}\n'.format(i) for i in range(5000)))
	script = tmp_path / 'ctrl_c.py'
	script.write_text(_CTRL_C_SCRIPT)
	started = time.monotonic()
	proc = subprocess.run([sys.executable, str(script), os.path.dirname(os.path.abspath(TSVZ.__file__)), mode, p],
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
	finishing = proc.stderr.count('is being finished; Ctrl-C again to abandon it')
	if mode == 'twice':
		assert finishing == 1 and time.monotonic() - started < 60, proc.stderr
		try:  # abandoned: not written whole (left as it was, or new bytes over the old ones)
			with gzip.open(p) as f:
				assert f.read().count(b'\n') != 5001
		except (OSError, EOFError):
			pass  # cut part way: damaged
		return
	assert finishing == (mode == 'exit'), proc.stderr
	assert mode == 'exit' or 'KeyboardInterrupt' in proc.stderr, proc.stderr
	assert _back(p) == expected
	with gzip.open(p) as f:
		assert f.read().count(b'\n') == 5001  # written whole


def test_stopped_stores_are_freed(tmp_path):
	# An exit hook of each store's own kept every store alive, with all its rows, until the interpreter exited.
	import gc
	import weakref
	refs = []
	for i in range(3):
		t = TSVZ.TSVZed(str(tmp_path / ('t%d.tsv' % i)), header='key\tval')
		t['a'] = ['a', '1']
		t.close()
		lite = TSVZ.TSVZedLite(str(tmp_path / ('l%d.tsv' % i)), header='key\tval')
		lite['a'] = ['a', '1']
		lite.close()
		refs += [weakref.ref(t), weakref.ref(lite)]
	del t, lite
	gc.collect()
	assert [ref() for ref in refs] == [None] * 6


def test_tsvzed_legacy_ctrl_c_in_an_append_leaves_writelock_free_and_the_row_written_once(tmp_path, monkeypatch):
	# commitAppendToFile caught only Exception: a KeyboardInterrupt in it left writeLock held for good (close() hung)
	# and lost the rows it had taken from the queue.
	p = str(tmp_path / 'ki.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=100, rewrite_on_load=False)
	time.sleep(0.2)  # the writer is in its wait: the commit below is the first append
	t['a'] = ['a', '1']
	real = TSVZ._appendOpen
	calls = []

	def interrupted(*args, **kwargs):
		calls.append(1)
		if len(calls) == 1:
			raise KeyboardInterrupt
		return real(*args, **kwargs)

	monkeypatch.setattr(TSVZ, '_appendOpen', interrupted)
	with pytest.raises(KeyboardInterrupt):
		t.commitAppendToFile()
	assert _wait_for(lambda: t.writeLock.acquire(False) and (t.writeLock.release() or True)), 'writeLock is held for good'
	t.close()
	assert _bytes(p) == b'key\tval\na\t1\n'


def test_tsvzed_legacy_release_file_obj_lets_go_of_writelock_once(tmp_path, monkeypatch):
	# Once its sync failed, release_file_obj let go of writeLock, and then again when another thread had taken it.
	p = str(tmp_path / 'once.tsv')
	t = _stopped(p)
	f = t.get_file_obj('ab')
	f.write(b'a\t1\n')
	held, done = threading.Event(), threading.Event()

	def other():
		with t.writeLock:  # another thread's write, waiting for this one
			held.set()
			done.wait(5)

	def failing(fd):
		raise OSError(errno.EIO, 'Input/output error')

	B = threading.Thread(target=other)
	B.start()
	time.sleep(0.05)
	monkeypatch.setattr(TSVZ, '_fsync', failing)
	t.release_file_obj(f)
	monkeypatch.undo()
	assert held.wait(5)
	locked = t.writeLock.locked()
	done.set()
	B.join()
	assert locked, "release_file_obj let go of the writeLock another thread held"


def test_tsvzed_legacy_clear_that_cannot_open_the_file_keeps_memory(tmp_path, monkeypatch):
	# clear() emptied memory and the queue before it knew it could open the file: memory was empty, the file
	# still held the rows, and nothing tried again.
	p = str(tmp_path / 'clear.tsv')
	_touch(p, b'key\tval\nk0\t0\nk1\t1\n')
	t = _stopped(p)

	def denied(fileName):
		raise PermissionError(13, 'Permission denied')

	monkeypatch.setattr(TSVZ, '_openUntruncated', denied)
	t.clear()
	monkeypatch.undo()
	assert dict(t) == {'k0': ['k0', '0'], 'k1': ['k1', '1']} and _bytes(p) == b'key\tval\nk0\t0\nk1\t1\n'
	t.clear()
	assert dict(t) == {} and _bytes(p) == b'key\tval\n'


def test_tsvzed_legacy_removed_file_never_stops_the_writer_thread(tmp_path):
	# With rewrite_interval set, the writer looked at the time of a file another process had removed and died.
	p = str(tmp_path / 'gone.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, rewrite_interval=5, append_check_delay=0.005)
	t['a'] = ['a', '1']
	t['a'] = ['a', '2']  # dirty: the writer looks at the file's time for rewrite_interval
	assert _wait_for(lambda: b'a\t2' in _bytes(p))
	os.remove(p)  # a log rotation
	time.sleep(0.1)
	assert t.appendThread.is_alive()
	t['b'] = ['b', '1']
	assert _wait_for(lambda: os.path.exists(p) and b'b\t1' in _bytes(p))
	t.close()


def test_tsvzed_legacy_rewrite_on_load_takes_in_a_change_made_after_the_read(tmp_path, monkeypatch):
	# rewrite_on_load overwrote, with a warning, a change another process made right after the load read the file.
	p = str(tmp_path / 'load.tsv')
	_touch(p, b'key\tval\na\t1\na\t2\n')  # a key twice: rewrite_on_load has something to rewrite
	real = TSVZ.TSVZed.rewrite
	appended = []

	def rewrite(self, *args, **kwargs):
		if not appended:
			appended.append(1)
			_append_external(p, b'other\tX\n')  # another process, right after the read
		return real(self, *args, **kwargs)

	monkeypatch.setattr(TSVZ.TSVZed, 'rewrite', rewrite)
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.01, rewrite_on_load=True)
	monkeypatch.undo()
	assert dict(t) == {'a': ['a', '2'], 'other': ['other', 'X']}
	assert _bytes(p) == b'key\tval\na\t2\nother\tX\n'
	t.close()


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_another_process_append_is_read_from_where_the_store_left_off(tmp_path, monkeypatch, suffix):
	# Another process's change used to reload the whole file over memory. When the file still begins with the bytes
	# the store knows it holds, only what follows is read; any other change still reloads it.
	p = str(tmp_path / ('inc.' + suffix))
	t = _stopped(p)
	t['a'] = ['a', '1']
	t['b'] = ['b', '1']
	t.commitAppendToFile()
	t.move_to_end('a')
	t.commitAppendToFile()
	reads = []
	real = TSVZ.TSVZed._readFrom
	monkeypatch.setattr(TSVZ.TSVZed, '_readFrom', lambda self, f, locked: reads.append(1) or real(self, f, locked))
	_append_external(p, _compressedAs(suffix, b'c\t1\nb\t2\n'))  # another process sets c and updates b
	t.checkExternalChanges()
	t.rewrite()  # what the background writer makes at its next tick
	assert reads == [] and dict(t) == {'a': ['a', '1'], 'b': ['b', '2'], 'c': ['c', '1']}
	assert list(t) == ['b', 'a', 'c'] and _back(p) == dict(t) and list(_back(p)) == list(t)
	with open(p, 'wb') as g:  # another process writes the file again: not an append
		g.write(_compressedAs(suffix, b'key\tval\nz\t9\n'))
	t.checkExternalChanges()
	t.rewrite()
	assert reads == [1] and dict(t) == {'z': ['z', '9']}


def _fresh_keys(p):
	r = _stopped(p)
	keys = list(r)
	r.close()
	return keys


@pytest.mark.parametrize('commit_first', [False, True])
def test_tsvzed_legacy_another_process_append_keeps_the_file_order_of_a_queued_row(tmp_path, commit_first):
	# A row this store queued is written after another process's append: memory had it before the appended row,
	# and kept it there, though the file and every read have it after (a later popitem or rewrite went by memory).
	p = str(tmp_path / 'order.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['x'] = ['x', '9']  # queued
	_append_external(p, b'y\t8\n')
	if commit_first:
		t.commitAppendToFile()  # written after y, before y is read
	t.checkExternalChanges()
	t.rewrite()
	t.commitAppendToFile()
	assert list(t) == _fresh_keys(p) == ['a', 'y', 'x']


def test_tsvzed_legacy_row_cleared_by_another_process_does_not_come_back(tmp_path):
	# This store appended a row while the file held another process's row it had not read: the bytes it knew no
	# longer ended where the file did. A clear by a third process then looked like nothing appended, memory kept the
	# cleared row, and the next rewrite wrote it back.
	p = str(tmp_path / 'clear.tsv')
	t = _stopped(p)
	_append_external(p, b'k1\t1\n')
	t['x'] = ['x', '9']
	t.commitAppendToFile()  # k1 is not read before this append
	other = _stopped(p)
	other.clear()
	other.close()
	t.checkExternalChanges()
	t.rewrite()
	assert dict(t) == {}
	t.mapToFile()
	assert _fresh_keys(p) == []


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_file_seen_empty_while_another_process_writes_it_loses_no_row(tmp_path, monkeypatch, suffix):
	# The read found the file empty and then hashed the rows another process wrote right after: the store took them
	# for known without having read them, and its next rewrite wrote memory without them over the file.
	p = str(tmp_path / ('empty.' + suffix))
	content = b'key\tval\n' + b''.join(b'k%d\tv%d\n' % (i, i) for i in range(1000))
	_touch(p, _compressedAs(suffix, content))
	t = _stopped(p)
	t['k1'] = ['k1', 'updated']  # the store is dirty: its rewrite writes memory
	t.commitAppendToFile()
	content = gzip.decompress(_bytes(p)) if suffix.endswith('.gz') else _bytes(p)
	with open(p, 'r+b') as f:  # another process's whole rewrite, emptied first
		f.truncate(0)
	real = TSVZ._holdsNothing

	def holdsNothing(f, codec, size):
		found = real(f, codec, size)
		if found:  # its rows land right after the store looked
			monkeypatch.setattr(TSVZ, '_holdsNothing', real)
			with open(p, 'r+b') as g:
				g.write(_compressedAs(suffix, content))
		return found

	monkeypatch.setattr(TSVZ, '_holdsNothing', holdsNothing)
	t.checkExternalChanges()
	t.rewrite()
	t.checkExternalChanges()
	t.rewrite(force=True)
	assert len(_back(p)) == 1000 and _back(p)['k1'] == ['k1', 'updated']


def test_tsvzed_legacy_compressed_file_read_half_rewritten_loses_no_row(tmp_path):
	# A read of a .tsv.gz that another process was rewriting stopped at the half-written member, yet took every
	# byte its codec had consumed for known: the next read began inside that member, which was then left out.
	p = str(tmp_path / 'torn.tsv.gz')
	rows = b''.join(b'k%04d\t%s\n' % (i, b'x' * 40) for i in range(3000))
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\n' + rows, memberSize=8192))
	t = _stopped(p)
	theirs = TSVZ._compressBytes('gzip', b'key\tval\n' + rows + b'new\tN\n', memberSize=8192)
	with open(p, 'r+b') as f:  # another process's whole rewrite, half written when the tick reads it
		f.truncate(0)
		f.write(theirs[:len(theirs) // 2 + 7])
	t.checkExternalChanges()
	t.rewrite()
	with open(p, 'r+b') as f:  # its rewrite ends
		f.write(theirs)
	t.checkExternalChanges()
	t.rewrite()  # nothing queued: what follows the bytes the store knows is read
	assert len(t) == 3001
	t['mine'] = ['mine', 'M']
	t.rewrite(force=True)
	back = _back(p)
	assert len(back) == 3002 and back['new'] == ['new', 'N'] and back['mine'] == ['mine', 'M']


def test_tsvzed_legacy_compressed_append_read_while_it_is_written_loses_no_row(tmp_path):
	# What another process's append had written of a member was read, and the store took the whole of it for known:
	# the rest of that member was never read.
	p = str(tmp_path / 'append.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\nk0\t0\n'))
	t = _stopped(p)
	batch = TSVZ._compressBytes('gzip', b''.join(b'n%05d\t%s\n' % (i, b'y' * 30) for i in range(3000)))
	with open(p, 'ab') as f:  # half written when the tick reads it
		f.write(batch[:len(batch) // 2])
	t.checkExternalChanges()
	t.rewrite()
	with open(p, 'ab') as f:
		f.write(batch[len(batch) // 2:])
	t.checkExternalChanges()
	t.rewrite()  # nothing queued: what follows the bytes the store knows is read
	assert sum(1 for k in t if k.startswith('n')) == 3000
	t['k0'] = ['k0', 'updated']
	t.rewrite(force=True)
	back = _back(p)
	assert sum(1 for k in back if k.startswith('n')) == 3000 and back['k0'] == ['k0', 'updated']


def test_tsvzed_legacy_another_process_row_takes_the_defaults_of_the_file(tmp_path):
	# What another process appended was filled with this store's defaults (set in memory only by setDefaults()),
	# not with the file's, as every read of the file fills it. Such a change is now read whole, as 4.9 read every
	# change: memory then has the file's defaults again.
	p = str(tmp_path / 'defaults.tsv')
	_touch(p, b'key\tval\tx\n#_defaults_#\tOLD\tOLDX\na\t1\t2\n')
	t = _stopped(p, header='key\tval\tx')
	t.setDefaults(['NEW', 'NEWX'])
	_append_external(p, b'theirs\t\tT\n')
	t.checkExternalChanges()
	t.rewrite()
	assert t['theirs'] == TSVZ.readTabularFile(p, header='key\tval\tx')['theirs'] == ['theirs', 'OLD', 'T']
	assert t.defaults == ['#_defaults_#', 'OLD', 'OLDX']


def test_tsvzed_legacy_another_process_row_takes_the_defaults_this_store_wrote(tmp_path):
	# Defaults this store set as a row and wrote are the file's: another process's row after them takes them.
	p = str(tmp_path / 'written.tsv')
	_touch(p, b'key\tval\tx\n#_defaults_#\tOLD\tOLDX\na\t1\t2\n')
	t = _stopped(p, header='key\tval\tx')
	t['#_defaults_#'] = ['#_defaults_#', 'NEW', 'NEWX']
	t.commitAppendToFile()
	_append_external(p, b'theirs\t\tT\n')
	t.checkExternalChanges()
	t.rewrite()
	assert t['theirs'] == TSVZ.readTabularFile(p, header='key\tval\tx')['theirs'] == ['theirs', 'NEW', 'T']


def test_tsvzed_legacy_row_set_while_another_process_append_is_read_keeps_the_file_order(tmp_path, monkeypatch):
	# A row set while another process's appended rows were being read, after the store had looked at its queue, sat
	# before them in memory and after them in the file.
	p = str(tmp_path / 'race.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	_append_external(p, b'y\t8\n')
	real = TSVZ._legacyReadLoop

	def readLoop(file, fileName, *args):
		if fileName == '':  # the read of what another process appended
			monkeypatch.setattr(TSVZ, '_legacyReadLoop', real)
			t['x'] = ['x', '9']
		return real(file, fileName, *args)

	monkeypatch.setattr(TSVZ, '_legacyReadLoop', readLoop)
	t.checkExternalChanges()
	t.rewrite()
	t.commitAppendToFile()
	assert list(t) == _fresh_keys(p) == ['a', 'y', 'x']


def test_tsvzed_legacy_set_after_the_file_was_removed_keeps_every_row(tmp_path):
	# An append to a removed file made a new file holding only the new row, and the next read made memory that file:
	# every other row was gone. A rewrite makes such a file again from memory; an append now does the same.
	p = str(tmp_path / 'removed.tsv')
	t = _stopped(p)
	for i in range(5):
		t['k%d' % i] = ['k%d' % i, str(i)]
	t.commitAppendToFile()
	os.remove(p)
	t['new'] = ['new', 'N']
	t.commitAppendToFile()
	t.checkExternalChanges()
	t.rewrite()
	assert sorted(t) == ['k0', 'k1', 'k2', 'k3', 'k4', 'new'] and sorted(_back(p)) == sorted(t)


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_same_size_rewrite_of_the_damage_is_not_merged(tmp_path, monkeypatch, capsys, suffix):
	# Another process rewrote the file a failed rewrite left, to the same size and with other bytes: that is not an
	# append, so memory, the good copy, is written over it with the warning, whatever the file's times say.
	p = str(tmp_path / ('same.' + suffix))
	t = _stopped(p)
	rows = _many(t, 5)
	real_lines = TSVZ._writeLines
	_failing_rewrite(monkeypatch, partial=_compressedAs(suffix, b'key\tval\nk0\tv0\n'))
	t.hardMapToFile()
	damaged = _bytes(p)
	theirs = _compressedAs(suffix, b'key\tval\nk0\tv9\n')
	assert len(theirs) == len(damaged) and theirs != damaged
	st = os.stat(p)
	with open(p, 'r+b') as g:  # another process rewrites it in place, to the same size
		g.write(theirs)
	os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # and keeps its modification time
	capsys.readouterr()
	monkeypatch.setattr(TSVZ, '_writeLines', real_lines)
	assert t.rewrite()
	assert 'Overwriting external changes' in capsys.readouterr().out
	assert dict(t) == rows and _back(p) == rows


def test_tsvzed_legacy_a_reload_never_leaves_a_live_key_missing(tmp_path):
	# A reload emptied memory and filled it again: another thread found live keys missing meanwhile.
	p = str(tmp_path / 'swap.tsv')
	_touch(p, b'key\tval\n' + b''.join(b'k%d\t%d\n' % (i, i) for i in range(20000)))
	t = _stopped(p)
	stop = threading.Event()
	misses = []

	def reader():
		while not stop.is_set():
			if 'k19999' not in t:
				misses.append(1)

	th = threading.Thread(target=reader)
	th.start()
	try:
		for _ in range(5):
			t.reload()
	finally:
		stop.set()
		th.join()
	assert not misses and len(t) == 20000


def test_tsvzed_spec_a_reload_never_leaves_a_live_key_missing(tmp_path):
	# The same for a .tsvz store: its reload changes memory in place too.
	p = str(tmp_path / 'swap.tsvz')
	_touch(p, b''.join(b'k%d\t%d\n' % (i, i) for i in range(20000)))
	t = _stopped(p, header='')
	stop = threading.Event()
	misses = []

	def reader():
		while not stop.is_set():
			if 'k19999' not in t:
				misses.append(1)

	th = threading.Thread(target=reader)
	th.start()
	try:
		for _ in range(5):
			t.reload()
	finally:
		stop.set()
		th.join()
	assert not misses and len(t) == 20000 and list(t)[:2] == ['k0', 'k1']


def test_tsvzed_legacy_set_changes_the_column_count_under_memlock(tmp_path):
	# __setitem__ set correctColumnNum outside _memLock, under which a reload sets it too.
	t = _stopped(str(tmp_path / 'cols.tsv'), header='')
	assert t.correctColumnNum == -1
	setter = threading.Thread(target=t.__setitem__, args=('a', ['a', '1', '2']))
	with t._memLock:  # as a reload holds it
		setter.start()
		setter.join(0.2)
		assert t.correctColumnNum == -1, 'the column count changed outside _memLock'
	setter.join()
	assert t.correctColumnNum == 3 and t['a'] == ['a', '1', '2']


def test_tsvzed_legacy_pop_of_a_memory_only_hash_key_writes_no_tombstone(tmp_path):
	# pop() and popitem() queued a tombstone for a '#' key, which is memory only, and it was written to the file.
	p = str(tmp_path / 'hash.tsv')
	t = _stopped(p)
	t['#note'] = ['#note', 'x']
	t['#n2'] = ['#n2', 'y']
	t['a'] = ['a', '1']
	assert t.pop('#note') == ['#note', 'x']
	assert t.popitem(last=False) == ('#n2', ['#n2', 'y'])
	t.commitAppendToFile()
	assert _bytes(p) == b'key\tval\na\t1\n'


def test_tsvzed_legacy_rewrite_after_a_header_with_no_newline_starts_a_line(tmp_path):
	# A file that ends right after its header (a rewrite cut short, an editor): mapToFile wrote the rows on its line.
	p = str(tmp_path / 'nl.tsv')
	_touch(p, b'key\tval')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.mapToFile()
	assert _bytes(p) == b'key\tval\na\t1\n'


@pytest.mark.parametrize('how', ['append', 'rewrite'])
def test_tsvzed_legacy_append_landing_right_after_the_store_s_own_write_is_still_taken_in(tmp_path, monkeypatch, how):
	# A writer that takes no lock appends right after this store's own write, before the store notes what it wrote:
	# what the store knows is the bytes it wrote, not all the file then holds, so the other row is still read.
	p = str(tmp_path / 'after.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	real = TSVZ._fsync
	landed = []

	def syncing(fd):
		real(fd)
		if not landed:
			landed.append(1)
			_append_external(p, b'ext\tB\n')

	monkeypatch.setattr(TSVZ, '_fsync', syncing)
	t['b'] = ['b', '1']
	if how == 'append':
		t.commitAppendToFile()
	else:
		t.mapToFile()
	monkeypatch.undo()
	assert landed
	t.checkExternalChanges()
	t.rewrite()
	assert dict(t) == {'a': ['a', '1'], 'b': ['b', '1'], 'ext': ['ext', 'B']} == _back(p)


@pytest.mark.parametrize('suffix', ['tsv.bz2', 'tsv.xz'])
@pytest.mark.parametrize('rows', [200, 3000])  # what the cut leaves after the new streams: under the codec's 8 KiB read, and over it
def test_tsvzed_legacy_bz2_xz_rewrite_cut_short_leaves_no_old_rows(tmp_path, capsys, suffix, rows):
	# A whole rewrite writes over the file and cuts it at the end. One that stopped before the cut (kill -9, a power
	# cut) left the new streams and then the old file's tail, which BZ2File and LZMAFile take for the end of the file,
	# silently: a store knew only what they read, and read the old members in the tail as another process's append,
	# writing old values and deleted keys back into the file. It is damage, noted as gzip's is.
	p = str(tmp_path / ('torn.' + suffix))
	codec = suffix.rpartition('.')[2]
	rng = random.Random(rows)
	_touch(p, TSVZ._compressBytes(codec, b'key\tval\n' + b''.join(b'k%d\t%032x\n' % (i, rng.getrandbits(128)) for i in range(rows)), memberSize=4096))
	new = TSVZ._compressBytes(codec, b'key\tval\n' + b''.join(b'k%d\tNEW\n' % i for i in range(1, rows, 2)))
	assert len(new) < os.path.getsize(p)
	with open(p, 'r+b') as f:
		f.write(new)
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.001, verbose=False)  # rewrite_on_load: written whole
	time.sleep(0.05)  # background ticks
	t.close()
	back = _back(p)
	assert len(back) == rows // 2 and all(v == ['k' + k[1:], 'NEW'] for k, v in back.items())
	assert 'compressed stream is damaged' in capsys.readouterr().err


def test_tsvzed_legacy_defaults_set_in_memory_survive_the_store_own_append(tmp_path, capsys):
	# setDefaults() made the store forget the bytes it knew, so its own next append was taken for another process's
	# change: the file was read whole and memory's defaults went back to the file's.
	p = str(tmp_path / 'defaults.tsv')
	_touch(p, b'key\tval\tx\n#_defaults_#\tOLD\tOLDX\na\t1\t2\n')
	t = _stopped(p, header='key\tval\tx')
	t.setDefaults(['NEW', 'NEWX'])
	t['b'] = ['b', '', 'B']
	t.commitAppendToFile()
	t.checkExternalChanges()
	t.rewrite()
	t['c'] = ['c', '', 'C']
	assert t['c'] == ['c', 'NEW', 'C'] and t.defaults == ['#_defaults_#', 'NEW', 'NEWX']
	assert 'External changes' not in capsys.readouterr().out


@pytest.mark.skipif(not os.path.exists('/dev/null'), reason='needs /dev/null')
def test_tsvzed_legacy_store_on_dev_null_keeps_its_rows(capsys):
	# /dev/null always holds nothing and its time is no file's: a store took each of its appends for a change of the
	# file and read it again, empty.
	t = _stopped('/dev/null')
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t.checkExternalChanges()
	t.rewrite()
	assert t['a'] == ['a', '1'] and 'External changes' not in capsys.readouterr().out


def test_tsvzed_legacy_change_landing_before_its_own_append_on_a_coarse_clock_is_read(tmp_path):
	# Another process's append landed, then this store's own, within one tick of a file system clock that ticks
	# coarsely: the time had not moved, and the store, which no longer knew the file's bytes, never read the change.
	p = str(tmp_path / 'coarse.tsv')
	t = _stopped(p)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	at = os.stat(p).st_mtime_ns
	_append_external(p)
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	os.utime(p, ns=(at, at))
	t.checkExternalChanges()
	t.rewrite()
	assert dict(t) == _back(p) == {'a': ['a', '1'], 'ext': ['ext', 'B'], 'b': ['b', '2']}


def test_tsvzed_legacy_damaged_gzip_keeps_the_store_own_rows(tmp_path):
	# A read cut short by damage was taken for unknown: a .tsv.gz damaged part way was read whole at every change, up
	# to the damage, and the store's own rows after it went from memory. Read again under the lock, the damage stays
	# and the bytes after it are known.
	p = str(tmp_path / 'damaged.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na\t1\n') + b'garbage echoed\n')
	t = _stopped(p)
	t['mine'] = ['mine', 'M']
	t.commitAppendToFile()
	for _ in range(3):
		t.checkExternalChanges()
		t.rewrite()
	_append_external(p, TSVZ._compressBytes('gzip', b'theirs\tT\n'))
	t.checkExternalChanges()
	t.rewrite()
	assert sorted(t) == ['a', 'mine', 'theirs']


def test_tsvzed_legacy_file_removed_before_the_locked_read_is_not_made_empty(tmp_path, monkeypatch):
	# A read cut short by damage is read again under the lock: a file removed (rm, a log rotation) just before that
	# was made again, empty, and read, emptying memory.
	p = str(tmp_path / 'rotated.tsv.gz')
	t = _stopped(p)
	for i in range(100):
		t['k%d' % i] = ['k%d' % i, 'v']
	t.commitAppendToFile()
	_append_external(p, b'garbage\n')
	real = t._openLocked

	def removed_first(opener):
		monkeypatch.setattr(t, '_openLocked', real)
		os.remove(p)
		return real(opener)

	monkeypatch.setattr(t, '_openLocked', removed_first)
	t.checkExternalChanges()
	t.rewrite()
	assert len(t) == 100 and not os.path.exists(p)
	t['new'] = ['new', 'N']
	t.commitAppendToFile()
	assert len(_back(p)) == 101


@pytest.mark.parametrize('suffix', ['tsv.gz', 'tsv.bz2', 'tsv.xz'])
@pytest.mark.parametrize('damage', ['rewrite', 'append'])
def test_tsvzed_legacy_rows_appended_after_another_writer_damage_survive_a_fresh_open(tmp_path, suffix, damage):
	# Another writer left the file damaged (its whole rewrite stopped before the cut, or its append part way), and
	# every read of a compressed file stops at the damage (L5): a running store appended its rows after it, so the
	# next store to open the file never saw them, and its rewrite on load wrote the file without them.
	p = str(tmp_path / ('damaged.' + suffix))
	codec = suffix.rpartition('.')[2]
	rng = random.Random(7)
	_touch(p, TSVZ._compressBytes(codec, b'key\tval\n' + b''.join(b'k%d\t%032x\n' % (i, rng.getrandbits(128)) for i in range(2000)), memberSize=4096))
	t = _stopped(p)
	if damage == 'rewrite':
		with open(p, 'r+b') as f:  # new streams over the old ones, the cut never made
			f.write(TSVZ._compressBytes(codec, b'key\tval\n' + b''.join(b'k%d\tNEW\n' % i for i in range(2000))))
	else:
		torn = TSVZ._compressBytes(codec, b''.join(b'n%d\t%032x\n' % (i, rng.getrandbits(128)) for i in range(500)))
		_append_external(p, torn[:len(torn) // 2])  # its writer killed part way
	t.checkExternalChanges()
	t.rewrite()
	t['mine'] = ['mine', 'M']
	t.commitAppendToFile()
	t.close()
	fresh = TSVZ.TSVZed(p, header='key\tval', verbose=False)  # the next program's open
	fresh.close()
	back = _back(p)
	assert back['mine'] == ['mine', 'M'] and all('k%d' % i in back for i in range(2000))


def test_tsvzed_legacy_damaged_file_whose_remake_is_refused_still_gets_the_rows_appended(tmp_path, capsys):
	# A rewrite refused (a row changed in place to text the encoding cannot hold) does not hold the rows back: they
	# are appended after the damage, as before.
	p = str(tmp_path / 'refused.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na\t1\n') + b'garbage echoed\n')
	t = _stopped(p, encoding='latin-1')
	t['a'][1] = '€'  # no latin-1 for it: a rewrite is refused
	t['b'] = ['b', 'B2']
	t.commitAppendToFile()
	after = open(p, 'rb').read().partition(b'garbage echoed\n')[2]  # (reads stop at the garbage: it is not a member cut short)
	assert not t.appendQueue and b'b\tB2\n' in TSVZ._decodeMembers('gzip', after)[0]
	assert 'Refused at hardMapToFile()' in capsys.readouterr().out


@pytest.mark.skipif(not os.path.exists('/dev/null'), reason='needs /dev/null')
def test_tsvzed_legacy_rewrite_of_a_store_on_dev_null_succeeds(capsys):
	# A rewrite cut /dev/null to its new length, which a character device refuses (EINVAL): every rewrite failed.
	t = _stopped('/dev/null')
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['a'] = ['a', '2']
	t.rewrite(force=True)
	assert t['a'] == ['a', '2'] and not t.dirty and 'Failed' not in capsys.readouterr().out


@pytest.mark.parametrize('suffix', ['tsv.gz', 'tsv.bz2', 'tsv.xz'])
def test_tsvzed_legacy_row_committed_before_the_store_read_another_writer_damage_is_kept(tmp_path, suffix):
	# Another writer's append was killed part way, and this store committed a row before its next read: the row went
	# after the damage, the next read stopped there and dropped it from memory, and no read of the file had it.
	p = str(tmp_path / ('torn.' + suffix))
	codec = suffix.rpartition('.')[2]
	_touch(p, TSVZ._compressBytes(codec, b'key\tval\n' + b''.join(b'k%d\tv\n' % i for i in range(50))))
	t = _stopped(p)
	rng = random.Random(7)
	torn = TSVZ._compressBytes(codec, b''.join(b'n%d\t%032x\n' % (i, rng.getrandbits(128)) for i in range(500)))
	_append_external(p, torn[:len(torn) // 2])
	t['mine'] = ['mine', 'M']
	t.commitAppendToFile()  # before the next tick's read: an explicit commit, or close()'s
	t.checkExternalChanges()
	t.rewrite()
	assert t['mine'] == ['mine', 'M'] and _back(p)['mine'] == ['mine', 'M'] and len(_back(p)) >= 51


def test_tsvzed_legacy_remake_of_a_damaged_file_waits_out_a_failing_rewrite(tmp_path, monkeypatch):
	# A rewrite that keeps failing (a full copy-on-write disk, which an append still fits on) was tried again at every
	# commit, the whole file encoded each time, not on the background writer's back-off.
	p = str(tmp_path / 'full.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na\t1\n') + b'garbage echoed\n')
	t = _stopped(p)
	assert t._remake
	tries = []

	def failing(*args, **kwargs):
		tries.append(1)
		raise OSError(errno.ENOSPC, 'No space left on device')

	monkeypatch.setattr(TSVZ, '_writeLines', failing)
	monkeypatch.setattr(TSVZ, '_FAILURE_RETRY_FIRST', float('inf'))  # however slow the commits are
	for i in range(10):
		t['k%d' % i] = ['k%d' % i, 'v']
		t.commitAppendToFile()
	assert len(tries) == 1 and not t.appendQueue


def test_tsvzed_legacy_commits_after_another_process_clean_append_read_nothing_whole(tmp_path, monkeypatch):
	# Each commit read the whole compressed file under the lock when another process had appended: two processes that
	# commit every row read it whole at every commit, in lockstep (30 to 100 times slower). Only what was appended is
	# looked at for damage; the next tick reads it, once.
	p = str(tmp_path / 'two.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\n' + b''.join(b'k%d\tv\n' % i for i in range(100))))
	t = _stopped(p)
	reads = []
	real = TSVZ.TSVZed._readFrom
	monkeypatch.setattr(TSVZ.TSVZed, '_readFrom', lambda self, f, locked: reads.append(locked) or real(self, f, locked))
	for i in range(5):
		_append_external(p, TSVZ._compressBytes('gzip', b'ext%d\tE\n' % i))
		t['mine%d' % i] = ['mine%d' % i, 'M']
		t.commitAppendToFile()
	assert reads == []
	t.checkExternalChanges()
	t.rewrite()
	assert len(reads) == 1 and list(t)[100:] == _fresh_keys(p)[100:] and len(t) == 110


def test_tsvzed_legacy_store_that_does_not_monitor_the_file_reads_nothing_at_a_commit(tmp_path):
	# A store with monitor_external_changes=False took in another process's change to a compressed file at its commit.
	p = str(tmp_path / 'blind.tsv.gz')
	t = _stopped(p, monitor_external_changes=False)
	t['x'] = ['x', 'mine']
	t.commitAppendToFile()
	torn = TSVZ._compressBytes('gzip', b''.join(b'n%d\tN\n' % i for i in range(300)))
	_append_external(p, TSVZ._compressBytes('gzip', b'x\ttheirs\ny\ttheirs\n') + torn[:len(torn) // 2])
	t['z'] = ['z', 'Z']
	t.commitAppendToFile()
	assert dict(t) == {'x': ['x', 'mine'], 'z': ['z', 'Z']}


def test_tsvzed_legacy_commit_whose_read_of_another_process_change_fails_still_appends(tmp_path, capsys):
	# The read a commit makes of a compressed file another program wrote again (here with another header, which a strict
	# store refuses) raised inside the append: the row stayed queued at every commit and was gone at close().
	p = str(tmp_path / 'strict.tsv.gz')
	t = _stopped(p, strict=True)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\tnote\nb\t2\tn\n'))
	t['mine'] = ['mine', 'M']
	t.commitAppendToFile()
	assert not t.appendQueue and b'mine\tM\n' in gzip.decompress(open(p, 'rb').read())


def test_tsvzed_legacy_read_that_fails_keeps_set_defaults_reading_the_next_change_whole(tmp_path, monkeypatch):
	# A read cleared setDefaults()'s rule (another process's next change is read whole) before it read: one that
	# failed left memory's defaults on the incremental path.
	p = str(tmp_path / 'defaults.tsv')
	_touch(p, b'key\tval\tx\n#_defaults_#\tOLD\tOLDX\na\t1\t2\n')
	t = _stopped(p, header='key\tval\tx')
	t.setDefaults(['NEW', 'NEWX'])

	def failing(*args):
		raise OSError(errno.EIO, 'Input/output error')

	monkeypatch.setattr(TSVZ, '_legacyReadLoop', failing)
	with pytest.raises(OSError):
		t._readFrom(open(p, 'rb'), False)
	assert t._readWhole


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_tsvzed_legacy_file_rotated_after_an_unread_change_is_made_again_merging_another_store(tmp_path, monkeypatch, capsys, suffix):
	# A store that had committed over another process's change it had not read (_unseen) found the file rotated away;
	# its remake kept _unseen, so while the file was damaged it could not merge: it warned that it was overwriting
	# external changes, and once its first try failed and the other store made the file again, it did overwrite it.
	p = str(tmp_path / ('rotated.' + suffix))
	a, b = _stopped(p), _stopped(p)
	a['a0'] = ['a0', 'A']
	a.commitAppendToFile()
	b['b0'] = ['b0', 'B']
	b.commitAppendToFile()
	a['a1'] = ['a1', 'A']
	a.commitAppendToFile()  # over b0, unread
	os.rename(p, p + '.1')
	real = TSVZ._openUntruncated
	tries = []

	def opening(path):
		if not tries:
			tries.append(1)
			raise OSError(errno.EMFILE, 'Too many open files')
		return real(path)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	a['a2'] = ['a2', 'A']
	a.commitAppendToFile()  # the file is missing: made again from memory, which fails once
	b['b1'] = ['b1', 'B']
	b.commitAppendToFile()  # the other store makes it again first
	a.commitAppendToFile()
	a.rewrite()
	assert sorted(_back(p)) == ['a0', 'a1', 'a2', 'b0', 'b1']
	assert 'Overwriting external changes' not in capsys.readouterr().out


def test_tsvzed_legacy_remake_that_fails_to_open_the_file_is_made_again_by_the_next_rewrite(tmp_path, monkeypatch):
	# A remake of a damaged file that failed before it wrote anything (the file could not be opened) left the store
	# neither dirty nor damaged: the rows it appended after the damage were never written where a read reaches them.
	p = str(tmp_path / 'damaged.tsv.bz2')
	_touch(p, TSVZ._compressBytes('bz2', b'key\tval\na0\tA\n') + b'garbage echoed\n')
	t = _stopped(p)
	assert t._remake
	real = TSVZ._openUntruncated
	tries = []

	def opening(path):
		if not tries:
			tries.append(1)
			raise OSError(errno.EMFILE, 'Too many open files')
		return real(path)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	t['a1'] = ['a1', 'A']
	t.commitAppendToFile()
	t.rewrite()  # the tick's, or close()'s
	assert sorted(_back(p)) == ['a0', 'a1']


def test_tsvzed_legacy_remake_that_fails_to_open_keeps_its_rows_through_a_read(tmp_path, monkeypatch):
	# A remake of a damaged file that failed before it wrote anything left the store undamaged: the rows it appended
	# after the damage were lost from memory by the next read of the file (which stops at the damage), here one that
	# another process's append started. Memory now holds the only good copy, as after a rewrite that fails part way.
	p = str(tmp_path / 'damaged.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na0\tA\n') + b'garbage echoed\n')
	t = _stopped(p)
	real = TSVZ._openUntruncated
	tries = []

	def opening(path):
		if not tries:
			tries.append(1)
			raise OSError(errno.EMFILE, 'Too many open files')
		return real(path)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	t['a1'] = ['a1', 'A']
	t.commitAppendToFile()
	TSVZ.appendTabularFile(p, ['c1', 'C'], header='key\tval', verbose=False)
	t['a2'] = ['a2', 'A']
	t.rewrite()  # reads the file first
	assert sorted(t) == ['a0', 'a1', 'a2', 'c1'] and sorted(_back(p)) == ['a0', 'a1', 'a2', 'c1']


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_a_file_another_writer_made_after_the_look_is_not_emptied(tmp_path, monkeypatch, suffix):
	# A store that found the file missing made it with a truncating open: another writer that had made it meanwhile
	# and committed a row lost the row (two programs starting on a new file; 4.9 did the same).
	p = str(tmp_path / ('new.' + suffix))
	_touch(p, _compressedAs(suffix, b'key\tval\na1\tA\n'))
	real = os.path.isfile
	monkeypatch.setattr(os.path, 'isfile', lambda path: False if path == p else real(path))  # looked before it was made
	assert TSVZ._verifyFileExistence(p, header=['key', 'val'])
	monkeypatch.undo()
	assert _back(p) == {'a1': ['a1', 'A']}


@pytest.mark.skipif(not hasattr(os, 'symlink') or os.name != 'posix', reason='needs symlinks')
@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_a_store_path_that_is_a_link_to_a_missing_file_makes_the_file(tmp_path, suffix):
	# Making the file with 'xb' refused a link whose target is missing (it exists, as a link): the store then failed
	# to read it. A store linked into place before its first run makes the target, as 4.9 did.
	target = str(tmp_path / ('data.' + suffix))
	link = str(tmp_path / ('link.' + suffix))
	os.symlink(target, link)
	t = TSVZ.TSVZed(link, header='key\tval', verbose=False)
	t['a'] = ['a', '1']
	t.close()
	assert os.path.isfile(target) and _back(target) == {'a': ['a', '1']}


@pytest.mark.parametrize('how', ['commit', 'rewrite'])
def test_tsvzed_legacy_remake_that_fails_to_open_keeps_its_rows_when_another_store_remakes_the_file(tmp_path, monkeypatch, capsys, how):
	# A remake of a damaged file that failed to open it, by a commit or by a rewrite (the tick's, close()'s), left the
	# store undamaged: another store then made the file again from its memory, and this store's next rewrite read that
	# file over memory, dropping the row it had appended after the damage, silently. Now the merge rule applies: memory
	# is kept, and the other store's file is written over with the warning.
	p = str(tmp_path / 'damaged.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na0\tA\n') + b'garbage echoed\n')
	monkeypatch.setattr(TSVZ, '_FAILURE_RETRY_FIRST', float('inf'))
	a, b = _stopped(p), _stopped(p)
	real = TSVZ._openUntruncated
	tries = []

	def opening(path):
		if not tries:
			tries.append(1)
			raise OSError(errno.EMFILE, 'Too many open files')
		return real(path)

	monkeypatch.setattr(TSVZ, '_openUntruncated', opening)
	a['a0'] = ['a0', 'X']
	if how == 'commit':
		a.commitAppendToFile()
	else:
		a.rewrite(force=True)
	a['a1'] = ['a1', 'A']
	a.commitAppendToFile()
	b['b1'] = ['b1', 'B']
	b.commitAppendToFile()
	a.rewrite()
	assert 'a1' in a and 'a1' in _back(p) and 'Overwriting external changes' in capsys.readouterr().out


def test_a_directory_at_the_store_path_is_reported_as_not_made(tmp_path):
	# Making the file with 'xb' took a directory at the path for a file another writer had made: the read that followed
	# raised IsADirectoryError even with strict=False, where 4.9 reported that the file could not be made.
	d = tmp_path / 'store.tsv'
	d.mkdir()
	assert TSVZ.readTabularFile(str(d), header='key\tval', createIfNotExist=True, strict=False, verbose=False) == {}
	with pytest.raises(FileNotFoundError):
		TSVZ.readTabularFile(str(d), header='key\tval', createIfNotExist=True, strict=True, verbose=False)


@pytest.mark.parametrize('suffix', ['tsv.gz', 'tsv.xz'])
def test_an_append_that_takes_the_lock_first_writes_the_only_header(tmp_path, monkeypatch, suffix):
	# A file made new had its header written without the lock: an append from another program that found it empty
	# first wrote the header too, and the store read a phantom row 'key' (or a damaged stream).
	p = str(tmp_path / ('new.' + suffix))
	real = TSVZ._lockFile

	def locking(f, *args, **kwargs):
		if getattr(f, 'mode', '') == 'xb':  # the maker, between making the file and taking the lock
			monkeypatch.setattr(TSVZ, '_lockFile', real)
			TSVZ.appendTabularFile(p, ['a1', 'A'], header='key\tval', verbose=False)
		return real(f, *args, **kwargs)

	monkeypatch.setattr(TSVZ, '_lockFile', locking)
	assert TSVZ._verifyFileExistence(p, header=['key', 'val'])
	assert _back(p) == {'a1': ['a1', 'A']}


def test_tsvzed_legacy_commit_after_damage_while_a_rewrite_waits_out_its_back_off_keeps_its_row(tmp_path, monkeypatch, capsys):
	# A store whose last rewrite had failed (it waits out its back-off) read another writer's damage at a commit: it
	# could not make the file again, appended after the damage and stayed undamaged, so when another store made the
	# file again its next read dropped the row, silently.
	p = str(tmp_path / 'damaged.tsv.gz')
	_touch(p, TSVZ._compressBytes('gzip', b'key\tval\na0\tA\n'))
	monkeypatch.setattr(TSVZ, '_FAILURE_RETRY_FIRST', float('inf'))
	s, b = _stopped(p), _stopped(p)
	s._failed('rewrite', 'a rewrite that failed before', trace=False)  # its back-off runs
	torn = TSVZ._compressBytes('gzip', b''.join(b'n%d\tN\n' % i for i in range(300)))
	_append_external(p, torn[:len(torn) // 2])  # a writer killed part way
	s['x'] = ['x', 'X']
	s.commitAppendToFile()
	b['b1'] = ['b1', 'B']
	b.commitAppendToFile()
	s.rewrite()
	assert 'x' in s and 'x' in _back(p) and 'Overwriting external changes' in capsys.readouterr().out


@pytest.mark.skipif(not hasattr(os, 'symlink') or os.name != 'posix', reason='needs symlinks')
def test_a_link_loop_at_the_store_path_is_reported_as_not_made(tmp_path):
	# Making the file with 'xb' took a link loop (it exists, as a link) for a file another writer had made: the read
	# that followed raised OSError (ELOOP) even with strict=False, where 4.9 reported that the file could not be made.
	a, b = str(tmp_path / 'a.tsv'), str(tmp_path / 'b.tsv')
	os.symlink(b, a)
	os.symlink(a, b)
	assert TSVZ.readTabularFile(a, header='key\tval', createIfNotExist=True, strict=False, verbose=False) == {}


def test_two_threads_making_one_file_under_lockf_write_one_header(tmp_path, monkeypatch):
	# Where the file lock is lockf (macOS), it excludes no thread of the process: a thread that made a new .tsv.gz and
	# found it empty under its lock wrote the header after another thread's append had written header and row, and the
	# file read as a damaged stream. Making the file takes the in-process path lock too, as every other writer does.
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'lockf')
	p = str(tmp_path / 'new.tsv.gz')
	real, realLock = os.fstat, TSVZ._lockFile
	maker, appender = [], []

	def locking(f, *args, **kwargs):
		if getattr(f, 'mode', '') == 'xb':
			maker.append(f.fileno())
		return realLock(f, *args, **kwargs)

	def fstat(fd):
		st = real(fd)
		if maker and fd == maker[0] and not appender:  # the maker found the file empty under its lock
			appender.append(threading.Thread(target=TSVZ.appendTabularFile, args=(p, ['a1', 'A']),
											 kwargs=dict(header='key\tval', verbose=False)))
			appender[0].start()
			appender[0].join(0.5)  # it waits for the path lock, or appends now
		return st

	monkeypatch.setattr(TSVZ, '_lockFile', locking)
	monkeypatch.setattr(os, 'fstat', fstat)
	assert TSVZ._verifyFileExistence(p, header=['key', 'val'])
	monkeypatch.setattr(os, 'fstat', real)
	appender[0].join()
	assert _back(p) == {'a1': ['a1', 'A']}


def test_a_file_made_new_is_unlocked_from_its_first_byte(tmp_path, monkeypatch):
	# msvcrt unlocks the bytes from the file's position: the range locked from 0 is unlocked from 0, not from the end
	# of the header just written.
	p = str(tmp_path / 'new.tsv')
	real = TSVZ._unlockFile
	seen = []

	def unlocking(f):
		if getattr(f, 'mode', '') == 'xb':
			seen.append(f.tell())
		return real(f)

	monkeypatch.setattr(TSVZ, '_unlockFile', unlocking)
	assert TSVZ._verifyFileExistence(p, header=['key', 'val'])
	assert seen == [0]


def test_tsvzed_legacy_refusal_of_a_store_to_make_again_says_it_is_tried_again_at_interval_0(tmp_path, capsys):
	# A store whose file is to be made again (a rewrite failed, or it appended after damage) tries a rewrite at every
	# tick, rewrite_interval=0 or not: a refused one is tried again after a second, then after longer and longer, and
	# the report says so.
	p = str(tmp_path / 'again.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _must_write_fffd(TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, rewrite_interval=0,
									 append_check_delay=0.01))
	t.dirty = t.deSynced = t._damaged = True  # as a rewrite that failed leaves it
	refused = []
	assert _wait_for(lambda: refused.extend(_refusals(capsys)) or refused)
	first = t._refusedAt
	assert _wait_for(lambda: t._refusedAt != first)  # tried again on its own
	_stop(t)
	assert len(refused) == 1 and 'tried again 1 s from now at the earliest, the wait doubling at each refusal in a row up to a minute' in refused[0], refused
	assert 'none is tried again on its own' not in refused[0]
	assert _bytes(p) == LEGACY_KEY_ROW


def _refusing_store(tmp_path, monkeypatch, name):
	"""A stopped store whose row 'a' cannot be written, and a clock the test moves: (store, clock, refuse). refuse()
	makes the store's rewrite refused once, as a program's own mapToFile() that raises."""
	t = _stopped(str(tmp_path / name))
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	clock = [1000.0]
	monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])

	def refuse():
		with pytest.raises(ValueError):
			t.mapToFile()
	return t, clock, refuse


def _pending_after(t, clock, seconds):
	"""Whether the refusal just made is still recent ``seconds`` later; the clock is put back after."""
	clock[0] += seconds
	try:
		return t._refusalPending()
	finally:
		clock[0] -= seconds


@pytest.mark.parametrize('name', ['double.tsv', 'double.tsv.gz'])  # a compressed one counts each refusal once too
def test_tsvzed_legacy_refusals_in_a_row_double_the_wait_up_to_a_minute(tmp_path, monkeypatch, name):
	t, clock, refuse = _refusing_store(tmp_path, monkeypatch, name)
	waits = [1, 2, 4, 8, 16, 32, 60, 60, 60]
	for wait in waits:
		refuse()
		assert _pending_after(t, clock, wait - 0.5), wait
		assert not _pending_after(t, clock, wait + 0.5), wait
		clock[0] += wait + 0.5  # the next try comes due, and is refused again
	for _ in range(100):
		refuse()  # a long streak keeps the cap
	assert _pending_after(t, clock, 59.5) and not _pending_after(t, clock, 60.5)
	_stop(t)


def test_tsvzed_legacy_refusal_wait_is_never_less_than_rewrite_interval(tmp_path, monkeypatch):
	p = str(tmp_path / 'interval.tsv')
	t = _stopped(p, rewrite_interval=3)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	clock = [1000.0]
	monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])
	for wait in (3, 6, 12, 24, 48, 60, 60):  # the interval, doubled at each refusal in a row up to a minute
		with pytest.raises(ValueError):
			t.mapToFile()
		assert _pending_after(t, clock, wait - 0.5) and not _pending_after(t, clock, wait + 0.5), wait
	_stop(t)


def test_tsvzed_legacy_close_does_not_wait_out_the_refusal_wait(tmp_path, monkeypatch):
	# close() of a dirty store (its file neither damaged nor to be made again) whose rewrites were refused four times
	# in a row, the row fixed in place since: its last try does not wait out the refusal wait (8 s by then), or the
	# fix would never reach the file.
	p = str(tmp_path / 'close.tsv')
	clock = [1000.0]
	monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])  # stands still: a refusal stays recent
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, rewrite_interval=0.01, append_check_delay=0.01)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])  # bad before the store is dirty: no background rewrite gets through
	t['b'] = ['b', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	assert t.dirty
	for _ in range(4):
		with pytest.raises(ValueError):
			t.mapToFile()
	OrderedDict.__setitem__(t, 'a', ['a', 'fixed'])  # in place: only a rewrite writes it
	time.sleep(0.05)  # the file has kept still for rewrite_interval
	assert t._refusalPending()
	t.close()
	assert TSVZ.readTabularFile(p, header='key\tval', verbose=False)['a'] == ['a', 'fixed']


@pytest.mark.parametrize('how', ['rewrite', 'clear', 'reload'])
def test_tsvzed_legacy_a_rewrite_that_goes_through_starts_the_refusal_wait_again(tmp_path, monkeypatch, how):
	t, clock, refuse = _refusing_store(tmp_path, monkeypatch, 'reset.tsv')
	for wait in (1, 2, 4):
		refuse()
		assert _pending_after(t, clock, wait - 0.5), wait  # the streak doubles the wait
		clock[0] += wait + 0.5
	if how == 'rewrite':
		OrderedDict.__setitem__(t, 'a', ['a', '2'])
		t.dirty = True
		t.rewrite(force=True)  # goes through
		OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	elif how == 'clear':
		t.clear()
		t['a'] = ['a', '1']
		OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	else:
		t.reload()
		OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	assert not t._refusalPending()
	refuse()
	assert _pending_after(t, clock, 0.5) and not _pending_after(t, clock, 1.5)  # a second again, not eight
	_stop(t)


@pytest.mark.parametrize('interval', [0, 60])
def test_tsvzed_legacy_refusal_at_close_says_none_is_tried_again(tmp_path, capsys, interval):
	# close()'s rewrite is the last: its report promises no retry, at any interval.
	p = str(tmp_path / 'close.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _must_write_fffd(TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, rewrite_interval=interval,
									 rewrite_on_exit=True, append_check_delay=60))
	t.dirty = t.deSynced = True  # as a rewrite that failed leaves it
	t.close()
	refused = _refusals(capsys)
	assert len(refused) == 1 and "None is tried again on its own: this store's writer thread is stopping" in refused[0]
	assert 'doubling' not in refused[0] and _bytes(p) == LEGACY_KEY_ROW


def test_tsvzed_legacy_refusal_reported_while_running_is_reported_again_at_close(tmp_path, capsys):
	# The same refusal is reported once while the store runs ("tried again"), and once more by close(): it tries a
	# damaged file once more (rewrite_on_exit or not, however lately one was refused) and none after, and memory, the
	# only good copy, goes with the store.
	p = str(tmp_path / 'twice.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, append_check_delay=0.01)
	t.dirty = t.deSynced = t._damaged = True  # as a rewrite that failed part way leaves it
	refused = []
	assert _wait_for(lambda: refused.extend(_refusals(capsys)) or refused)
	first = t._refusedAt
	assert _wait_for(lambda: t._refusedAt != first)  # tried again: not reported again
	t.close()
	refused += _refusals(capsys)
	assert len(refused) == 2, refused
	assert 'tried again 1 s from now at the earliest, the wait doubling at each refusal in a row up to a minute' in refused[0] and 'None is tried again on its own' in refused[1]
	assert 'memory holds the only good copy' in refused[1] and _bytes(p) == LEGACY_KEY_ROW


def test_tsvzed_legacy_refusal_of_a_store_whose_writer_thread_is_stopped_says_none_is_tried_again(tmp_path, capsys):
	# A store whose writer thread has stopped without close() (as in a forked child, which has none): nothing tries a
	# rewrite on its own there.
	p = str(tmp_path / 'child.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _must_write_fffd(_stopped(p, header='id\tv', encoding='ascii'))
	t.rewrite(force=True)
	refused = _refusals(capsys)
	assert len(refused) == 1 and 'None is tried again on its own' in refused[0] and 'a forked child' in refused[0]
	assert not t._closing and _bytes(p) == LEGACY_KEY_ROW


def test_tsvzed_legacy_refusal_is_not_reported_again_when_only_its_retry_text_would_change(tmp_path, capsys):
	# At rewrite_interval=0 what follows the report hangs on deSynced, which a whole read clears and an incremental one
	# leaves: the same refusal is reported once, however often that flips.
	p = str(tmp_path / 'flip.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _must_write_fffd(TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, append_check_delay=60))
	for deSynced in (True, False, True):
		t.deSynced = deSynced
		t.rewrite(force=True)
	t._wake.set()  # out of its 60 s wait
	_stop(t)
	assert len(_refusals(capsys)) == 1


def test_tsvzed_legacy_refusal_is_reported_again_once_the_file_is_damaged(tmp_path, capsys):
	# Reported while the file was whole, the same refusal is reported again once the file is damaged (a rewrite that
	# failed part way, a removed file): memory now holds the only good copy.
	p = str(tmp_path / 'later.tsv')
	_touch(p, LEGACY_KEY_ROW)
	t = _must_write_fffd(TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, rewrite_interval=60,
									 append_check_delay=60))
	t.rewrite(force=True)
	t._damaged = t.deSynced = True  # as a rewrite that failed part way leaves it
	t.rewrite(force=True)
	t._wake.set()  # out of its 60 s wait
	_stop(t)
	refused = _refusals(capsys)
	assert len(refused) == 2, refused
	assert 'memory holds the only good copy' not in refused[0] and 'memory holds the only good copy' in refused[1]


def test_tsvzed_legacy_close_makes_again_a_file_another_writer_left_damaged_once_the_row_is_fixed(tmp_path):
	# The commit's remake of a compressed file another writer left damaged is refused (k's value reads as U+FFFD,
	# which ASCII cannot hold); k, fixed within that second, is appended after the damage, where no read reaches it.
	# close() tries the remake once more, at rewrite_interval=0 and without rewrite_on_exit.
	p = str(tmp_path / 'd.tsv.gz')
	cut = TSVZ._compressBytes('gzip', b'zz\t1\nyy\t1\n' * 50)[:-30]
	_touch(p, TSVZ._compressBytes('gzip', LEGACY_CELL_ROW) + cut + TSVZ._compressBytes('gzip', b'after\t1\n'))
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t['a'] = ['a', '1']
	assert _wait_for(lambda: t._refusedAt is not None)
	t['k'] = ['k', 'fixed']
	assert _wait_for(lambda: not t.appendQueue)
	t.close()
	back = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert back['k'] == ['k', 'fixed'] and back['a'] == ['a', '1'] and back['ok'] == ['ok', '2']


def test_tsvzed_legacy_rewrite_failure_that_lasts_to_close_is_reported_again(tmp_path, monkeypatch, capsys):
	# Reported once while the store runs, a failure that lasts to close() is reported once more there, with no promise
	# of a later report: the damaged file's memory, the only good copy, goes with the store.
	p = str(tmp_path / 'full.tsv')
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.01, rewrite_on_load=False)
	t['k0'] = ['k0', 'v']
	t['k1'] = ['k1', 'v']
	t.commitAppendToFile()
	_failing_rewrite(monkeypatch, partial=b'key\tval\nk0\tv\n')
	t.hardMapToFile()
	assert t._damaged
	seen = []
	# the background writer tries it again (mapToFile(), then hardMapToFile()): each failure is reported once
	assert _wait_for(lambda: seen.append(capsys.readouterr().out) or 'Failed to write at mapToFile()' in ''.join(seen))
	t.close()
	out = capsys.readouterr().out
	assert 'Failed to write at mapToFile()' in out and 'not reported again' not in out, out


@pytest.mark.parametrize('when', ['queued', 'committed'])
def test_tsvzed_legacy_close_makes_again_a_damaged_file_after_a_refused_mapToFile(tmp_path, monkeypatch, when):
	# An explicit mapToFile() of a store that read damage another writer left is refused (a row changed in place to
	# text ASCII cannot hold). With that row fixed in place, a row set while the refusal is recent is still queued at
	# close(), or appended after the damage: close() makes the file again from memory either way, and the row reads back.
	monkeypatch.setattr(TSVZ, '_REFUSED_RETRY_SECONDS', 60.0)  # recent however slow the run
	p = str(tmp_path / 'd.tsv.gz')
	cut = TSVZ._compressBytes('gzip', b'zz\t1\nyy\t1\n' * 50)[:-30]
	_touch(p, TSVZ._compressBytes('gzip', b'id\tv\nok\t1\nk\t1\n') + cut + TSVZ._compressBytes('gzip', b'after\t1\n'))
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, verbose=False,
					append_check_delay=60 if when == 'queued' else 0.01)
	assert t._remake
	t['ok'][1] = 'r\xe9'
	with pytest.raises(TSVZ.TSVZEncodeError):
		t.mapToFile()
	t['ok'][1] = '2'
	t['new'] = ['new', '1']
	if when == 'committed':
		assert _wait_for(lambda: not t.appendQueue)
	t.close()
	back = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert back['new'] == ['new', '1'] and back['ok'] == ['ok', '2']


def test_tsvzed_legacy_close_interrupted_leaves_a_store_that_runs_on(tmp_path, monkeypatch):
	# A Ctrl-C that stops close()'s wait leaves the store running (its writer finishes the job): it is not closing,
	# which is what a later refusal's report reads to say it is tried again.
	t = TSVZ.TSVZed(str(tmp_path / 'on.tsv'), header='key\tval', append_check_delay=0.01)

	def interrupted(*args, **kwargs):
		raise KeyboardInterrupt

	monkeypatch.setattr(t, 'rewrite', interrupted)
	with pytest.raises(KeyboardInterrupt):
		t.close()
	assert not t._closing and t.appendThread.is_alive()
	monkeypatch.undo()
	t.close()


def test_tsvzed_legacy_ctrl_c_during_the_exit_hooks_rewrite_leaves_the_store_closing(tmp_path, monkeypatch):
	# At exit a Ctrl-C there only stops the wait: _stopLiveStores finishes the store, which does not run on, so a
	# refusal of that last rewrite still says none is tried after it. (rewrite_on_exit: a store with nothing to write
	# is let go of at exit without a rewrite.)
	t = TSVZ.TSVZed(str(tmp_path / 'exit.tsv'), header='key\tval', append_check_delay=0.01, rewrite_on_exit=True)

	def interrupted(*args, **kwargs):
		raise KeyboardInterrupt

	monkeypatch.setattr(t, 'rewrite', interrupted)
	with pytest.raises(KeyboardInterrupt):
		t._atExit()
	assert t._closing
	t._finish()


#: ARGV: TSVZ's directory, the file, the log, HOW. A verbose TSVZed with a teeLogger that sets k: closed by its with
#: block, then freed as the interpreter ends (HOW with: issue #4's case); left open, so the exit hook closes it, then freed
#: (exit); or closed twice, then deleted (twice).
_CLOSED_AGAIN = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import TSVZ
p, log, how = sys.argv[2:5]
class Tee(object):
	'''A teeLogger, as Tee_Logger's is to TSVZ: each line is printed and written to the log.'''
	def teelog(self, message, level='info', **kwargs):
		print('[%s] %s' % (level.upper(), message), flush=True)
		with open(log, 'a') as f:
			f.write('[%s] %s\n' % (level.upper(), message))
kwargs = dict(teeLogger=Tee(), createIfNotExist=True, verbose=True, append_check_delay=60)  # (no second tick)
if p.endswith('.tsv'):  # (the issue's arguments; a .tsvz store warns that it ignores the rewrite ones)
	kwargs.update(rewrite_on_load=False, rewrite_on_exit=True, rewrite_interval=0, strict=False)
if how == 'with':
	with TSVZ.TSVZed(p, **kwargs) as store:
		store['k'] = ['v']
else:
	store = TSVZ.TSVZed(p, **kwargs)
	# k is set once the writer thread's first tick, under way after the load, is over: so k is queued at exit. A commit
	# in that tick could write it; a .tsvz store, with nothing to write, was then let go of at exit and said no line
	# (68 to 121 of 1,500 runs with 32 at once).
	while not store._wake._waiters:
		time.sleep(0.001)
	store['k'] = ['v']
	if how == 'twice':
		store.close()
		store.close()
		del store
print('done', flush=True)
"""


@pytest.mark.parametrize('how', ['with', 'exit', 'twice'])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_store_closed_again_says_it_stopped_once(tmp_path, ext, how):
	# Issue #4: a store closed again (by __del__ after a with block or after the exit hook's close, or by a second close())
	# said "Append thread for ... stopped" each time, the last one as the interpreter ended (with Tee_Logger 6.51, a
	# "Logging error" traceback). A closed store's close() now does nothing, unless the exit let go of it.
	p, log, script = str(tmp_path / ('s.' + ext)), str(tmp_path / 'log.txt'), tmp_path / 'closed_again.py'
	script.write_text(_CLOSED_AGAIN)
	# 60 s: the run takes a fraction of a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, log, how], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and done.stderr == '' and 'done\n' in done.stdout, done.stdout + done.stderr
	with open(log) as f:
		logged = f.read()
	line = '[INFO] Append thread for %s stopped\n' % p
	assert done.stdout.count(line) == 1 and logged.count(line) == 1, done.stdout
	assert TSVZ.readTabularFile(p, header='', verbose=False)['k'][-1] == 'v'


#: ARGV: TSVZ's directory, the file. A verbose store left open with nothing to write, so the exit hook lets go of it; an
#: exit handler that runs after that hook sets a, closes the store, sets b and closes it again.
_CLOSED_AFTER_THE_EXIT_LET_GO = r"""
import atexit, sys
p = sys.argv[2]
def later():
	print('let go', store._letGo, flush=True)
	store['a'] = ['1']
	store.close()
	store['b'] = ['2']
	store.close()
	print('later done', flush=True)
atexit.register(later)  # (before TSVZ's import: atexit runs the last registered first, so this runs after TSVZ's hook)
sys.path.insert(0, sys.argv[1])
import TSVZ
store = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=True, append_check_delay=60)
"""


@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_store_the_exit_let_go_of_writes_at_each_close_and_says_it_stopped_once(tmp_path, ext):
	# Once the exit let go of a store, each close() (another exit handler's) writes what is queued, in the calling
	# thread, as in 5.18; only the line that says the store stopped is not said again (issue #4).
	p, script = str(tmp_path / ('s.' + ext)), tmp_path / 'let_go.py'
	script.write_text(_CLOSED_AFTER_THE_EXIT_LET_GO)
	done = subprocess.run([sys.executable, str(script), HERE, p], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)  # (60 s: as above)
	# (the writer thread, let go of, may say it shut down once the exit has kept it out of stdout: on stderr)
	assert done.returncode == 0 and 'Traceback' not in done.stderr, done.stdout + done.stderr
	assert 'let go True\n' in done.stdout and 'later done\n' in done.stdout, done.stdout
	assert done.stdout.count('Append thread for %s stopped\n' % p) == 1, done.stdout
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert rows['a'] == ['a', '1'] and rows['b'] == ['b', '2'], dict(rows)


@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_row_set_after_close_is_kept_by_a_second_close_for_the_commit(tmp_path, capsys, ext):
	# A closed store still takes rows, written by a commit in the calling thread. A second close() leaves such a row queued,
	# as 5.18's did (it writes nothing), and says nothing (issue #4).
	import gc
	p = str(tmp_path / ('s.' + ext))
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=True, append_check_delay=60)
	t['a'] = ['1']
	t.close()
	t['b'] = ['2']
	t.close()
	t.commitAppendToFile()
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert rows['a'] == ['a', '1'] and rows['b'] == ['b', '2'], dict(rows)
	del t
	gc.collect()
	assert capsys.readouterr().out.count('Append thread for %s stopped\n' % p) == 1


@pytest.mark.parametrize('error', [ValueError, KeyboardInterrupt])
@pytest.mark.parametrize('rows', [0, 1])
@pytest.mark.parametrize('cls', ['TSVZed', 'TSVZedLite'])
def test_an_exception_raised_in_a_stores_with_block_reaches_the_caller(tmp_path, cls, rows, error):
	# __exit__ returned close()'s store, which a row makes true, so Python dropped an exception raised in the with block
	# (a Ctrl-C too) and the program went on after the block. It returns None now; the store is closed as before.
	p = str(tmp_path / 's.tsv')
	with pytest.raises(error):
		with getattr(TSVZ, cls)(p, header='id\tv', verbose=False) as t:
			if rows:
				t['a'] = ['a', '1']
			raise error('raised in the with block')
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == ({'a': ['a', '1']} if rows else {})


def test_tsvzed_legacy_close_makes_a_damaged_file_again_however_lately_a_rewrite_was_refused(tmp_path, monkeypatch):
	monkeypatch.setattr(TSVZ, '_REFUSED_RETRY_SECONDS', 60.0)  # no retry of the background writer's in between
	p = str(tmp_path / 'last.tsv')
	_touch(p, LEGACY_CELL_ROW)
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t.dirty = t.deSynced = t._damaged = True  # as a rewrite that failed part way leaves it
	assert _wait_for(lambda: t._refusedAt is not None)
	t['k'] = ['k', 'fixed']
	t.close()
	assert b'ok\t1' not in _bytes(p) and not t._damaged  # made again, not the fixed row appended after the old ones
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == {'k': ['k', 'fixed'], 'ok': ['ok', '2']}


def test_tsvzed_legacy_removed_file_whose_remake_is_refused_is_made_again_once_the_row_is_fixed(tmp_path, capsys):
	# A removed file is made again from memory at the next write; refused (a row changed in place to text ASCII cannot
	# hold), it is tried again after a second at rewrite_interval=0 too, and goes through once the row is fixed. Before,
	# only the rows set after the removal reached the file, for good.
	p = str(tmp_path / 'rot.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', encoding='ascii', rewrite_interval=0, append_check_delay=0.01)
	for k in 'abc':
		t[k] = [k, '1']
	t.commitAppendToFile()
	t['a'][1] = 'r\xe9sum\xe9'
	os.remove(p)
	t['d'] = ['d', '1']
	t.commitAppendToFile()
	assert t._damaged and t.deSynced and 'removed' in ''.join(_refusals(capsys))
	t['a'] = ['a', '2']
	assert _wait_for(lambda: not t._damaged, 5)
	t.close()
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == {'a': ['a', '2'], 'b': ['b', '1'], 'c': ['c', '1'],
																	  'd': ['d', '1']}


# ==========================================================================
# Scrub and clear of a .tsv-family file write over the file and cut it (spec §18.7, §19.8)
# ==========================================================================
_OVERWRITE_SUFFIXES = ['.tsv', '.tsv.gz', '.tsv.bz2', '.tsv.xz', '.tsv.zst']


def _suffix_or_skip(suffix):
	codec = TSVZ._fileCodec('x' + suffix)
	if codec and not TSVZ._codecSupported(codec):
		pytest.skip('no {} support in this Python'.format(codec))
	return suffix


@contextlib.contextmanager
def _truncating_opens(path):
	"""Yield a list that gets one entry for every open of ``path`` that empties it (a 'w' mode, or O_TRUNC), by
	whichever of open(), io.open() (the codec modules use both) and os.open() it is made."""
	import builtins
	import bz2
	real = {'open': builtins.open, 'io': io.open, 'os': os.open}
	target = os.path.realpath(path)
	seen = []

	def same(name):
		try:
			return os.path.realpath(os.fspath(name)) == target
		except TypeError:  # a descriptor
			return False

	def wrap(kind, call):
		def spy(file, mode='r', *args, **kwargs):
			if same(file) and 'w' in mode:
				seen.append((kind, mode))
			return call(file, mode, *args, **kwargs)
		return spy

	def spy_os(file, flags, *args, **kwargs):
		if same(file) and flags & os.O_TRUNC:
			seen.append(('os.open', flags))
		return real['os'](file, flags, *args, **kwargs)

	with pytest.MonkeyPatch.context() as patch:
		patch.setattr(builtins, 'open', wrap('open', real['open']))
		patch.setattr(io, 'open', wrap('io.open', real['io']))
		patch.setattr(os, 'open', spy_os)
		if hasattr(bz2, '_builtin_open'):  # bz2 keeps its own reference to open()
			patch.setattr(bz2, '_builtin_open', wrap('bz2', bz2._builtin_open))
		yield seen


def _overwrite_fixture(tmp_path, suffix):
	p = str(tmp_path / ('s' + suffix))
	TSVZ.appendLinesTabularFile(p, [['a', '1'], ['b', '2'], ['a', '3'], ['c', '4'], ['b', '5']], header='id\tv',
								createIfNotExist=True)
	return p


@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
@pytest.mark.parametrize('how', ['library', 'cli'])
def test_legacy_scrub_writes_over_the_file_and_never_empties_it(tmp_path, suffix, how):
	# Scrub opened the file with 'wb' and appended the rows afterwards: a reader between the two (it takes no
	# lock) met the file empty, or with its header only.
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	ino = os.stat(p).st_ino
	with _truncating_opens(p) as opens:
		if how == 'library':
			assert TSVZ.scrubTabularFile(p, header='id\tv') == {'a': ['a', '3'], 'b': ['b', '5'], 'c': ['c', '4']}
		else:
			assert _run('scrub', p)[0] == 0
	assert opens == []
	assert os.stat(p).st_ino == ino
	if how == 'library':  # (the CLI passes no header: what it leaves is its own business here)
		assert TSVZ.readTabularFile(p, header='id\tv') == {'a': ['a', '3'], 'b': ['b', '5'], 'c': ['c', '4']}


@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
@pytest.mark.parametrize('how', ['library', 'cli'])
def test_legacy_clear_writes_over_the_file_and_never_empties_it(tmp_path, suffix, how):
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	ino = os.stat(p).st_ino
	with _truncating_opens(p) as opens:
		if how == 'library':
			TSVZ.clearTabularFile(p, header='id\tv')
		else:
			assert _run('clear', p)[0] == 0
	assert opens == []
	assert os.stat(p).st_ino == ino
	if how == 'library':
		with TSVZ.openFileAsCompressed(p, 'rb') as f:
			assert f.read() == b'id\tv\n'


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_legacy_scrub_is_never_seen_shorter_than_its_old_or_new_content(tmp_path, suffix):
	# What a reader that takes no lock can see, from outside: the file never gets shorter than the shorter of what it
	# held and what it is to hold (old code: emptied, then grown row by row).
	p = str(tmp_path / ('big' + suffix))
	rng = random.Random(7)
	rows = [['k%d' % (i % 40000), format(rng.getrandbits(256), 'x')] for i in range(160000)]  # each key twice or more
	TSVZ.appendLinesTabularFile(p, rows, header='id\tv', createIfNotExist=True)
	before = os.stat(p).st_size
	sizes = []
	stop = threading.Event()

	def poll():
		while not stop.is_set():
			sizes.append(os.stat(p).st_size)

	poller = threading.Thread(target=poll)
	poller.start()
	try:
		TSVZ.scrubTabularFile(p, header='id\tv')
	finally:
		stop.set()
		poller.join()
	after = os.stat(p).st_size
	assert after < before and len(sizes) > 50
	assert min(sizes) >= after, 'a reader met the file at {} bytes, shorter than the {} it ends with'.format(min(sizes), after)


def test_legacy_scrub_and_clear_keep_the_files_header_and_write_under_its_lock(tmp_path):
	# The header the file already has is kept when one is given and verified; the write is made under the file's lock
	# (spec §18.6), so a writer holding it is waited for.
	p = str(tmp_path / 'h.tsv')
	TSVZ.appendLinesTabularFile(p, [['a', '1']], header='id\tv', createIfNotExist=True)
	TSVZ.scrubTabularFile(p, header='key\tvalue')  # mismatch: warns, keeps the file's own
	assert open(p, 'rb').read() == b'id\tv\na\t1\n'
	if TSVZ._LOCK_KIND == 'lockf':
		pytest.skip('the lock is a lockf lock here, which two descriptors of one process do not contend for')
	held = open(p, 'r+b')
	TSVZ._lockFile(held)
	done = threading.Event()
	worker = threading.Thread(target=lambda: (TSVZ.clearTabularFile(p, header='key\tvalue', verifyHeader=True), done.set()))
	worker.start()
	try:
		assert not done.wait(0.3) and open(p, 'rb').read() == b'id\tv\na\t1\n'
	finally:
		TSVZ._unlockFile(held)
		held.close()
	worker.join(5)
	assert done.is_set() and open(p, 'rb').read() == b'id\tv\n'


@pytest.mark.skipif(not os.path.exists('/dev/null'), reason='needs /dev/null')
def test_legacy_clear_of_dev_null_still_works():
	# A character device cannot be cut or given space (the rewrite of a regular file does both).
	TSVZ.clearTabularFile('/dev/null', header='id\tv')


# ==========================================================================
# tsvz clear and scrub of a .tsv given no header leave no blank header line
# ==========================================================================
HEADED_TSV = b'id\tv\na\t1\nb\t2\na\t3\n'


def test_cli_scrub_and_clear_of_a_tsv_given_no_header_put_no_empty_line_in_front_of_a_row(tmp_path):
	# The engine passed [''] as the header, which the library writes as an empty first line: a headed file (a store
	# told no header reads its header as a row) lost it from line 1. The empty line that stands for a header stays
	# only where the file had one, and a clear leaves it (3.39 and 5.0 did), as a reader given a header takes it for it.
	p = str(tmp_path / 'h.tsv')
	_touch(p, HEADED_TSV)
	assert _run('scrub', p)[0] == 0
	assert _bytes(p) == b'id\tv\na\t3\nb\t2\n'  # the header stays on line 1
	assert _run('scrub', p)[0] == 0 and _bytes(p) == b'id\tv\na\t3\nb\t2\n'  # and a second scrub changes nothing
	_touch(p, b'\na\t1\nb\t2\na\t3\n')  # as 3.39 and 5.0 make a header-less file
	assert _run('scrub', p)[0] == 0 and _bytes(p) == b'\na\t3\nb\t2\n'
	assert _run('clear', p)[0] == 0
	assert _bytes(p) == b'\n'
	assert _run('read', p) == (0, '', '')


def test_cli_clear_of_a_tsv_given_a_header_keeps_the_files_own(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, HEADED_TSV)
	assert _run('clear', p, '--x-header', 'id\\tv', '--x-strict')[0] == 0
	assert _bytes(p) == b'id\tv\n'
	_touch(p, HEADED_TSV)
	assert _run('clear', p, '--x-header', 'key\\tvalue')[0] == 0  # not strict: the header given is written
	assert _bytes(p) == b'key\tvalue\n'


@pytest.mark.parametrize('mode', ['local', 'served'])
def test_client_clear_of_a_tsv_leaves_the_empty_line_of_a_store_with_no_header(tmp_path, served, mode):
	# The same engine runs behind TSVZClient, in this process or in a `tsvz serve` handler.
	p = str(tmp_path / 'h.tsv')
	_touch(p, HEADED_TSV)
	c = _client(p, served, mode)
	c.clear()
	c.close()
	assert _bytes(p) == b'\n'


def test_serve_store_scrub_of_a_headed_tsv_keeps_its_header_on_line_1(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, HEADED_TSV)
	store = TSVZ._ServeStore(p, lazy=True)
	assert store.scrub(None) is True
	assert _bytes(p) == b'id\tv\na\t3\nb\t2\n'


# ==========================================================================
# A legacy scrub does not scrub away a row appended after its read (spec §19.8)
# ==========================================================================
def _append_between_read_and_write(monkeypatch, p, rows, header='id\tv'):
	"""Make another writer append one of ``rows`` each time scrub has read the file and is about to write it."""
	real = TSVZ._legacyScrubRead
	left = list(rows)

	def read_then_append(*args, **kwargs):
		result = real(*args, **kwargs)
		if left:
			TSVZ.appendLinesTabularFile(p, [left.pop(0)], header=header)
		return result
	monkeypatch.setattr(TSVZ, '_legacyScrubRead', read_then_append)
	return left


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_legacy_scrub_keeps_a_row_appended_between_its_read_and_its_write(tmp_path, monkeypatch, suffix):
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	_append_between_read_and_write(monkeypatch, p, [['z', '9']])
	result = TSVZ.scrubTabularFile(p, header='id\tv')
	expected = {'a': ['a', '3'], 'b': ['b', '5'], 'c': ['c', '4'], 'z': ['z', '9']}
	assert result == expected  # read again after the change, as the file now holds it
	assert TSVZ.readTabularFile(p, header='id\tv') == expected
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.read() == b'id\tv\na\t3\nb\t5\nc\t4\nz\t9\n'


def test_legacy_scrub_given_a_dict_reads_into_it_again_after_a_change(tmp_path, monkeypatch):
	p = _overwrite_fixture(tmp_path, '.tsv')
	_append_between_read_and_write(monkeypatch, p, [['z', '9']])
	mine = OrderedDict([('mine', ['mine', '0'])])
	assert TSVZ.scrubTabularFile(p, header='id\tv', taskDic=mine) is mine
	assert list(mine) == ['mine', 'a', 'b', 'c', 'z']


def test_legacy_scrub_of_a_file_that_keeps_changing_writes_nothing_and_says_so(tmp_path, monkeypatch, capsys):
	p = _overwrite_fixture(tmp_path, '.tsv')
	_append_between_read_and_write(monkeypatch, p, [['y%d' % i, '0'] for i in range(10)])
	before = _bytes(p)
	TSVZ.scrubTabularFile(p, header='id\tv')
	after = _bytes(p)
	assert after.startswith(before) and after.count(b'\ny') == TSVZ._SPEC_REWRITE_ATTEMPTS  # every append is still there
	assert 'kept changing' in capsys.readouterr().out


# ==========================================================================
# Review pass: a compressed file cleared to nothing is still a compressed stream
# ==========================================================================
@pytest.mark.parametrize('suffix', [x for x in _OVERWRITE_SUFFIXES if x != '.tsv'])
def test_legacy_clear_of_a_compressed_file_with_no_header_leaves_a_stream_holding_the_empty_line(tmp_path, suffix):
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	TSVZ.clearTabularFile(p, header=[])
	module = TSVZ._codecModule(TSVZ._fileCodec(p))
	with module.open(p, 'rb') as f:  # (a 0-byte file is no stream to bz2.open, lzma.open, bzcat or xzcat)
		assert f.read() == b'\n'
	assert TSVZ.readTabularFile(p) == {}


@pytest.mark.parametrize('suffix', [x for x in _OVERWRITE_SUFFIXES if x != '.tsv'])
def test_rewrite_in_place_of_a_compressed_file_to_nothing_leaves_an_empty_stream(tmp_path, suffix):
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	assert TSVZ._specRewriteInPlace(p, b'')[0] is True
	module = TSVZ._codecModule(TSVZ._fileCodec(p))
	assert os.path.getsize(p) > 0
	with module.open(p, 'rb') as f:
		assert f.read() == b''


@pytest.mark.parametrize('suffix', [x for x in _OVERWRITE_SUFFIXES if x != '.tsv'])
def test_legacy_clear_and_scrub_of_a_0_byte_compressed_file_do_not_raise(tmp_path, suffix):
	# Another tool left a file with no byte: an empty store to the readers; clear and scrub with a header given
	# read its first line to keep the header.
	p = str(tmp_path / ('z' + _suffix_or_skip(suffix)))
	_touch(p)
	assert TSVZ.scrubTabularFile(p, header='id\tv') == {}
	TSVZ.clearTabularFile(p, header='id\tv', verifyHeader=True)  # (an empty store with that header: the one given is written)
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {}
	_touch(p)
	TSVZ.appendLinesTabularFile(p, [['a', '1']], header='id\tv')  # (formats the row against the file's first line)
	assert TSVZ.readTabularFile(p, header='id\tv') == {'a': ['a', '1']}


# ==========================================================================
# Review pass: no header means no header line (3.39 wrote an empty first line, which the next read took for a row)
# ==========================================================================
def test_legacy_scrub_and_clear_given_no_header_keep_the_empty_line_only_where_it_was(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, HEADED_TSV)
	TSVZ.scrubTabularFile(p)
	assert _bytes(p) == b'id\tv\na\t3\nb\t2\n'  # (the first line is a row to a call told no header: it stays first)
	TSVZ.scrubTabularFile(p)
	assert _bytes(p) == b'id\tv\na\t3\nb\t2\n'
	_touch(p, b'\na\t1\nb\t2\na\t3\n')
	TSVZ.scrubTabularFile(p)
	assert _bytes(p) == b'\na\t3\nb\t2\n'
	TSVZ.clearTabularFile(p)  # a clear leaves it, as 3.39 and 5.0 did
	assert _bytes(p) == b'\n'
	for call in (lambda: TSVZ.clearTabularFile(p, header=''), lambda: TSVZ.clearTSV(p, header=['']),
				 lambda: TSVZ.clearTabularFile(p, header=[])):
		_touch(p, HEADED_TSV)
		call()
		assert _bytes(p) == b'\n'
	_touch(p, HEADED_TSV)
	TSVZ.clearTabularFile(p, header='id\tv', verifyHeader=True)  # the header the file has is kept
	assert _bytes(p) == b'id\tv\n'
	_touch(p, b'\na\t1\n')
	TSVZ.clearTabularFile(p, header='id\tv', verifyHeader=True)  # a file whose first line is empty has none to keep
	assert _bytes(p) == b'\n'


# ==========================================================================
# Review pass: legacy scrub (a skipped scrub fails; defaults; lastLineOnly)
# ==========================================================================
def test_legacy_scrub_of_a_file_that_keeps_changing_is_refused_in_the_cli_and_the_engine(tmp_path, monkeypatch):
	# README C6: a scrub that writes nothing because the store kept changing exits 1, as for a .tsvz.
	p = _overwrite_fixture(tmp_path, '.tsv')
	_append_between_read_and_write(monkeypatch, p, [['y%d' % i, '0'] for i in range(20)])
	status, out, err = _run('scrub', p)
	assert status == 1 and 'scrub refused; nothing was written' in err and 'kept changing' in err + out
	store = TSVZ._ServeStore(p, lazy=True)
	assert store.scrub(None) is False
	assert TSVZ._legacyScrub(p, header='id\tv')[1] is False


def test_legacy_scrub_of_a_quiet_file_is_done(tmp_path):
	p = _overwrite_fixture(tmp_path, '.tsv')
	assert _run('scrub', p)[0] == 0
	assert TSVZ._legacyScrub(p, header='id\tv')[1] is True
	assert TSVZ._legacyScrub(str(tmp_path / 'none.tsv'), header='id\tv', createIfNotExist=True) == ({}, True)


DEFAULTS_TSV = b'id\tv\tw\na\t\t2\n#_defaults_#\tX\tY\nb\t\t3\n'


def _read_with_header(p, header, **kw):
	return {k: list(v) for k, v in TSVZ.readTabularFile(p, header=header, strict=False, **kw).items()}


def test_legacy_scrub_keeps_the_files_defaults_line_where_it_was_and_reads_as_before(tmp_path):
	# 5.0 and 3.39 dropped it, so rows appended later lost their defaults; 5.1 to 5.4 moved it after the rows. 5.5
	# keeps it where it was: every row reads as it did, and a header stays first.
	p = str(tmp_path / 'd.tsv')
	_touch(p, DEFAULTS_TSV)
	before = _read_with_header(p, 'id\tv\tw')
	assert before == {'a': ['a', '', '2'], 'b': ['b', 'X', '3']}
	assert TSVZ.scrubTabularFile(p, header='id\tv\tw') == {'a': ['a', '', '2'], 'b': ['b', 'X', '3']}
	assert _bytes(p) == DEFAULTS_TSV
	assert _read_with_header(p, 'id\tv\tw') == before
	TSVZ.scrubTabularFile(p, header='id\tv\tw')
	assert _bytes(p) == DEFAULTS_TSV  # and a second scrub changes nothing
	t = TSVZ.TSVZed(p, header='id\tv\tw', verbose=False, rewrite_on_load=False)  # a store whose file ends with the defaults in effect
	assert t.defaults == ['#_defaults_#', 'X', 'Y'] and {k: list(v) for k, v in t.items()} == before
	t['c'] = ['c', '', '5']
	t.close()
	assert _read_with_header(p, 'id\tv\tw')['c'] == ['c', 'X', '5']  # a later row still gets them
	TSVZ.clearTabularFile(p, header='id\tv\tw', verifyHeader=True)
	assert _bytes(p) == b'id\tv\tw\n'  # (a clear leaves none, as TSVZed.clear_file does not)


def test_legacy_scrub_without_a_header_keeps_the_defaults_line_off_line_1(tmp_path):
	# 5.0 wrote nothing of it; the first version of this fix wrote it first, in front of the header.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t2\nb\t1\t\n')
	assert _run('scrub', p)[0] == 0
	assert _bytes(p) == b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t2\nb\t1\t\n'  # (5.5: nothing to drop, line 1 kept)
	assert TSVZ.readTabularFile(p, header='id\tv\tw') == {'a': ['a', 'X', '2'], 'b': ['b', '1', 'Y']}  # (strict: the header matches)


def test_tsvzed_made_header_and_defaults_store_survives_tsvz_scrub(tmp_path):
	p = str(tmp_path / 's.tsv')
	t = TSVZ.TSVZed(p, header='id\tv\tw', defaults=['#_defaults_#', 'X', 'Y'], verbose=False)
	t['a'] = ['a', '', '2']
	t['b'] = ['b', '1', '']
	t.hardMapToFile()
	t.close()
	before = _read_with_header(p, 'id\tv\tw')
	assert _run('scrub', p)[0] == 0
	assert _bytes(p).startswith(b'id\tv\tw\n')  # the header is on line 1
	assert TSVZ.readTabularFile(p, header='id\tv\tw') == before  # (strict: it matches the header)
	t = TSVZ.TSVZed(p, header='id\tv\tw', defaults=['#_defaults_#', 'X', 'Y'], verbose=False)
	assert {k: list(v) for k, v in t.items()} == before and list(t) == list(before)
	t.close()


def test_legacy_scrub_does_not_write_the_defaults_a_caller_read_with(tmp_path):
	# `tsvz scrub f.tsv --x-defaults ...` and scrubTabularFile(defaults=...) fill the rows they read; they add no line,
	# and (5.5) they write no defaults into rows: the rows stay as the file has them.
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\tw\na\t\t2\nb\t1\t\n')
	for defaults in (['#_defaults_#', 'X', 'Y'], ['', 'X', 'Y'], ('k', 'X', 'Y')):
		_touch(p, b'id\tv\tw\na\t\t2\nb\t1\t\n')
		assert TSVZ.scrubTabularFile(p, header='id\tv\tw', defaults=defaults) == \
			{'a': ['a', 'X', '2'], 'b': ['b', '1', 'Y']}
		assert _bytes(p) == b'id\tv\tw\na\t\t2\nb\t1\t\n'
	_touch(p, b'id\tv\tw\na\t\t2\nb\t1\t\n')
	assert _run('scrub', p, '--x-defaults', 'k\\tX\\tY')[0] == 0
	assert _bytes(p) == b'id\tv\tw\na\t\t2\nb\t1\t\n'


def test_legacy_scrub_takes_defaults_none_like_the_default(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, b'id\tv\na\t1\na\t2\n')
	assert TSVZ.scrubTabularFile(p, header='id\tv', defaults=None) == {'a': ['a', '2']}
	assert _bytes(p) == b'id\tv\na\t2\n'


def test_legacy_scrub_that_reads_again_starts_from_the_callers_defaults(tmp_path, monkeypatch):
	# A retry read again with the list the first read had changed (a defaults line in the file), so a row before
	# that line took the defaults.
	p = str(tmp_path / 'd.tsv')
	_touch(p, DEFAULTS_TSV)
	_append_between_read_and_write(monkeypatch, p, [['c', '1', '1']], header='id\tv\tw')
	mine = []
	TSVZ.scrubTabularFile(p, header='id\tv\tw', defaults=mine)
	assert _bytes(p) == DEFAULTS_TSV + b'c\t1\t1\n'  # (5.5: the defaults line stays where it was)
	assert mine == []


def test_legacy_scrub_warns_once_of_a_header_mismatch(tmp_path, capsys):
	p = _overwrite_fixture(tmp_path, '.tsv')
	TSVZ.scrubTabularFile(p, header='key\tvalue')
	assert capsys.readouterr().out.count('Header mismatch in') == 1


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_legacy_scrub_with_lastLineOnly_is_a_read_and_writes_nothing(tmp_path, suffix):
	# It wrote each cell of the last row as a deletion line (`id\tv\n3\t\n`), as 3.39 did: the store was gone.
	p = _overwrite_fixture(tmp_path, _suffix_or_skip(suffix))
	before = _bytes(p)
	last = TSVZ.scrubTabularFile(p, header='id\tv', lastLineOnly=True)
	assert last == TSVZ.readTabularFile(p, header='id\tv', lastLineOnly=True) and last
	assert _bytes(p) == before
	assert TSVZ.readTabularFile(p, header='id\tv') == {'a': ['a', '3'], 'b': ['b', '5'], 'c': ['c', '4']}


def test_legacy_scrub_with_a_header_it_cannot_encode_writes_nothing(tmp_path):
	# The header is encoded (in _legacyReplace) before the file is written to, so scrub needs no check of its own.
	p = _overwrite_fixture(tmp_path, '.tsv')
	before = _bytes(p)
	with pytest.raises(TSVZ.TSVZEncodeError):
		TSVZ.scrubTabularFile(p, header='id\tv\ud800', verifyHeader=False, encoding='ascii')
	assert _bytes(p) == before


def test_help_says_what_clear_keeps_of_each_kind_of_store():
	status, out, err = _run('--help')
	text = ' '.join(out.split())
	assert status == 0 and "a .tsvz keeps its header and markers, a .tsv the --x-header it is given" in text
	assert all(len(line) <= 80 for line in out.splitlines() if 'clear STORE' in line or 'x-header it is given' in line)


# ==========================================================================
# Review pass: TSVZedLite.clear_file with its file open writes over the file under the lock
# ==========================================================================
def test_tsvzedlite_clear_file_waits_for_the_lock_and_never_truncates_first(tmp_path):
	# It truncated its own descriptor at once, without the lock: another process appending under the lock at that
	# moment overlapped the header it wrote.
	p = str(tmp_path / 'l.tsv')
	TSVZ.appendLinesTabularFile(p, [['a', '1'], ['b', '2']], header='id\tv', createIfNotExist=True)
	t = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	assert t.fileObj is not None
	if TSVZ._LOCK_KIND == 'lockf':
		pytest.skip('the lock is a lockf lock here, which two descriptors of one process do not contend for')
	before = _bytes(p)
	held = open(p, 'r+b')
	TSVZ._lockFile(held)
	done = threading.Event()
	worker = threading.Thread(target=lambda: (t.clear(), done.set()))
	worker.start()
	try:
		assert not done.wait(0.3) and _bytes(p) == before
	finally:
		TSVZ._unlockFile(held)
		held.close()
	worker.join(5)
	assert done.is_set() and _bytes(p) == b'id\tv\n'
	t['k'] = ['k', '9']  # the store's file object is still usable, at the end
	assert _bytes(p) == b'id\tv\nk\t9\n'
	assert TSVZ.readTabularFile(p, header='id\tv') == {'k': ['k', '9']}


def test_tsvzedlite_clear_of_a_store_with_no_header_leaves_the_empty_line(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	t.clear()
	assert _bytes(p) == b'\n'  # (as 5.0 left it)
	t['c'] = ['c', '3']
	assert _bytes(p) == b'\nc\t3\n'


def test_tsvzedlite_clear_file_refuses_a_header_it_cannot_encode_before_changing_the_file(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZedLite(p, header='id\tv', strict=False, encoding='ascii')
	t.header = ['id', 'v\xe9']
	with pytest.raises(TSVZ.TSVZEncodeError):
		t.clear_file()
	assert _bytes(p) == b'id\tv\na\t1\n'


# ==========================================================================
# A file made with no header begins with an empty line (3.39 and 5.0 do); a rewrite keeps it only where it was
# ==========================================================================
@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
def test_legacy_file_created_with_no_header_begins_with_an_empty_line(tmp_path, suffix):
	# A reader given a header the file lacks (verifyHeader on, strict off: TSVZed's default) takes this line for
	# the header, so it loses no row; with the line gone it took row 1 for the header.
	suffix = _suffix_or_skip(suffix)
	p = str(tmp_path / ('a' + suffix))
	TSVZ.appendLinesTabularFile(p, [['a', '1'], ['b', '2']], createIfNotExist=True)
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.read() == b'\na\t1\nb\t2\n'
	assert TSVZ.readTabularFile(p) == {'a': ['a', '1'], 'b': ['b', '2']}
	assert _read_with_header(p, 'key\tval') == {'a': ['a', '1'], 'b': ['b', '2']}
	q = str(tmp_path / ('q' + suffix))
	TSVZ.readTabularFile(q, createIfNotExist=True)
	with TSVZ.openFileAsCompressed(q, 'rb') as f:
		assert f.read() == b'\n'


def test_tsvzed_tsvzedlite_and_the_cli_create_a_headerless_tsv_with_the_empty_line(tmp_path):
	p = str(tmp_path / 'e.tsv')
	t = TSVZ.TSVZed(p, createIfNotExist=True, rewrite_on_load=False, verbose=False)
	t['a'] = ['a', '1']
	t.close()
	assert _bytes(p) == b'\na\t1\n'
	q = str(tmp_path / 'f.tsv')
	lite = TSVZ.TSVZedLite(q, createIfNotExist=True)
	lite['b'] = ['b', '2']
	assert _bytes(q) == b'\nb\t2\n'
	c = str(tmp_path / 'c.tsv')
	assert _run('set', c, 'k', 'v')[0] == 0
	assert _bytes(c) == b'\nk\tv\n'
	assert _read_with_header(c, 'key\tval') == {'k': ['k', 'v']}


def test_tsvzed_rewrite_of_a_headerless_store_keeps_the_empty_line_only_where_it_was(tmp_path):
	headed = str(tmp_path / 'h.tsv')
	_touch(headed, HEADED_TSV)
	t = TSVZ.TSVZed(headed, verbose=False, rewrite_on_load=False)  # told no header, on a file that has one
	t.hardMapToFile()
	t.close()
	assert _bytes(headed) == b'id\tv\na\t3\nb\t2\n'  # the header stays on line 1 (3.39 and 5.0 pushed it to line 2)
	blank = str(tmp_path / 'b.tsv')
	_touch(blank, b'\na\t1\nb\t2\na\t3\n')
	t = TSVZ.TSVZed(blank, verbose=False, rewrite_on_load=False)
	t.hardMapToFile()
	t.close()
	assert _bytes(blank) == b'\na\t3\nb\t2\n'
	t = TSVZ.TSVZed(headed, verbose=False, rewrite_on_load=False)
	t.clear_file()  # a clear leaves the line, as 3.39 and 5.0 did
	t.close()
	assert _bytes(headed) == b'\n'
	made = str(tmp_path / 'm.tsv.gz')  # a new compressed store
	t = TSVZ.TSVZed(made, createIfNotExist=True, rewrite_on_load=False, verbose=False)
	t['a'] = ['a', '1']
	t.hardMapToFile()
	t.close()
	with TSVZ.openFileAsCompressed(made, 'rb') as f:
		assert f.read() == b'\na\t1\n'


# ==========================================================================
# Fix pass 4: a header-less TSVZed rewrite looks at the file through its locked descriptor
# ==========================================================================
APPENDER = '''
import sys
sys.path.insert(0, %r)
import TSVZ as T
T._LOCK_KIND = 'lockf'
T.appendTabularFile(sys.argv[1], ['z', '9'], header='', verifyHeader=False)
''' % HERE


@pytest.mark.skipif(os.name != 'posix', reason='lockf')
@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_headerless_tsvzed_rewrite_keeps_its_lockf_lock_while_it_writes(tmp_path, monkeypatch, suffix):
	# Where there are no open file description locks (macOS, or a file system refusing them) the lock is a lockf lock,
	# which closing ANY descriptor of the file drops: the rewrite looked at the file's first line by name, closed that,
	# and ran unlocked, so another process's append made meanwhile was lost.
	monkeypatch.setattr(TSVZ, '_LOCK_KIND', 'lockf')
	p = str(tmp_path / ('l' + suffix))
	with TSVZ.openFileAsCompressed(p, 'wb') as f:
		f.write(b'\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
	t['c'] = ['c', '3']
	state = {}
	real = TSVZ._writeLines

	def during(*args, **kwargs):
		if not state:
			state['child'] = subprocess.Popen([sys.executable, '-c', APPENDER, p])
			try:
				state['child'].wait(1.5)
				state['result'] = 'appended during the rewrite: the lock was not held'
			except subprocess.TimeoutExpired:
				state['result'] = 'blocked'
		return real(*args, **kwargs)
	monkeypatch.setattr(TSVZ, '_writeLines', during)
	t.hardMapToFile()
	monkeypatch.setattr(TSVZ, '_writeLines', real)
	t.close()
	state['child'].wait(10)
	assert state['result'] == 'blocked'
	assert 'z' in TSVZ.readTabularFile(p, verifyHeader=False)


NON_ROW_FIRST = [
	('a comment', b'# hosts, by hand\nweb1\t10.0.0.1\nweb2\t10.0.0.2\nweb2\t10.0.0.3\n'),
	('a line with no key', b'\t\nweb1\t10.0.0.1\nweb2\t10.0.0.2\n'),
	('a defaults line', b'#_defaults_#\tX\nweb1\t10.0.0.1\nweb2\t10.0.0.2\n'),
]


@pytest.mark.parametrize('how', ['scrub', 'tsvzed'])
@pytest.mark.parametrize('name,data', NON_ROW_FIRST, ids=[n for n, _ in NON_ROW_FIRST])
def test_headerless_whole_write_of_a_file_whose_first_line_is_no_row_keeps_a_line_1(tmp_path, name, data, how):
	# A reader given a header the file lacks takes the first line for it. Where that line is a comment or a marker, the
	# write dropped it and no empty line took its place, so that reader then lost row 1 (5.0 wrote the empty line).
	# 5.5: a scrub keeps line 1 as the file has it (a memory dump still puts the empty line first).
	p = str(tmp_path / 'f.tsv')
	_touch(p, data)
	before = _read_with_header(p, 'host\tip')
	if how == 'scrub':
		TSVZ.scrubTabularFile(p)
	else:
		t = TSVZ.TSVZed(p, verbose=False, rewrite_on_load=False)
		t.hardMapToFile()
		t.close()
	assert _bytes(p).split(b'\n')[0] == data.split(b'\n')[0]  # (a TSVZed's rewrite of a healthy file too)
	assert set(_read_with_header(p, 'host\tip')) == set(before)
	assert set(TSVZ.readTabularFile(p, verifyHeader=False)) == {'web1', 'web2'}


def test_headerless_tsvzed_rewrite_keeps_the_defaults_line_after_the_first_row_that_is_a_header(tmp_path):
	# Opening a headed store with a TSVZed told no header (rewrite_on_load, 3.39's default) wrote the defaults line
	# first, pushing the header to line 2, and the owner opened with its header then had none.
	h = 'id\tv\tw'
	data = b'id\tv\tw\n#_defaults_#\tX\tY\na\t7\t2\nb\tX\t3\n'
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	t = TSVZ.TSVZed(p, verbose=False, rewrite_on_load=False)
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == data
	owner = TSVZ.TSVZed(p, header=h, verbose=False, rewrite_on_load=False)
	assert owner.defaults == ['#_defaults_#', 'X', 'Y'] and list(owner) == ['a', 'b']
	owner['c'] = ['c', '', '']
	owner.close()
	assert TSVZ.readTabularFile(p, header=h)['c'] == ['c', 'X', 'Y']
	# no rows at all: the line alone
	q = str(tmp_path / 'q.tsv')
	_touch(q, b'\n#_defaults_#\tX\tY\n')
	t = TSVZ.TSVZed(q, verbose=False, rewrite_on_load=False)
	t.hardMapToFile()
	t.close()
	assert _bytes(q) == b'\n#_defaults_#\tX\tY\n'


def test_legacy_scrub_writes_the_files_defaults_line_as_the_file_had_it(tmp_path):
	# The read fills the line's empty cells from the caller's defaults and cuts or pads it to the rows' column count;
	# the line written back is the file's own.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\tw\n#_defaults_#\tX\t\na\t1\t\nb\t2\t\n')
	TSVZ.scrubTabularFile(p, header='id\tv\tw', defaults=['#_defaults_#', 'P', 'Q'])
	assert _bytes(p) == b'id\tv\tw\n#_defaults_#\tX\t\na\t1\t\nb\t2\t\n'  # (not #_defaults_#\tX\tQ; 5.5: where it was)
	_touch(p, b'id\tv\na\t1\n#_defaults_#\tX\tY\n')
	TSVZ.scrubTabularFile(p, header='id\tv')
	assert _bytes(p) == b'id\tv\na\t1\n#_defaults_#\tX\tY\n'  # (not cut to the header's two columns)
	_touch(p, b'id\tv\na\t1\n#_defaults_#\tX\tY\n#_defaults_#\n')
	TSVZ.scrubTabularFile(p, header='id\tv')
	assert _bytes(p) == b'id\tv\na\t1\n#_defaults_#\tX\tY\n#_defaults_#\n'  # (5.5: every defaults line where it was)


# ==========================================================================
# Fix pass 4: an in-place rewrite reads only what it overwrites
# ==========================================================================
@contextlib.contextmanager
def _read_sizes():
	"""Yield a list that gets the size of every os.read() made meanwhile."""
	sizes = []
	real = os.read

	def counting(fd, n):
		data = real(fd, n)
		sizes.append(len(data))
		return data
	with pytest.MonkeyPatch.context() as patch:
		patch.setattr(os, 'read', counting)
		yield sizes


def test_clear_of_a_large_legacy_file_reads_only_a_small_prefix(tmp_path):
	# The undo of a failed rewrite needs the bytes the write overwrites, not the whole old file (5.0's clear read none).
	p = str(tmp_path / 'big.tsv')
	with open(p, 'wb') as f:
		f.write(b'id\tv\n' + b''.join(b'k%d\t%s\n' % (i, b'x' * 90) for i in range(250000)))  # 25 MB
	assert os.path.getsize(p) > 20 * 1024 * 1024
	with _read_sizes() as sizes:
		TSVZ.clearTabularFile(p, header='id\tv', verifyHeader=True)
	assert _bytes(p) == b'id\tv\n'
	assert sum(sizes) < 64 * 1024, sum(sizes)


def test_rewrite_in_place_that_fails_puts_back_the_file_exactly(tmp_path):
	old = b''.join(b'k%d\t%d\n' % (i, i) for i in range(2000))
	for name, new in (('shorter', b'a\t1\n'), ('longer', old + old), ('same size', old[::-1])):
		for failure in ('midwrite', 'reservation'):
			p = str(tmp_path / ('r-%s-%s.tsv' % (name, failure)))
			_touch(p, old)
			with pytest.MonkeyPatch.context() as patch:
				if failure == 'midwrite':
					def partial(fd, data):
						os.lseek(fd, 0, os.SEEK_SET)
						os.write(fd, data[:len(data) // 2 + 1])
						raise KeyboardInterrupt
					patch.setattr(TSVZ, '_writeFrom0', partial)
				else:
					def lengthen(fd, length):
						os.ftruncate(fd, len(old) + len(new) + 7)  # a reservation that took space, then failed
						raise OSError(errno.ENOSPC, 'No space left on device')
					patch.setattr(TSVZ, '_reserveSpace', lengthen)
				with pytest.raises((KeyboardInterrupt, OSError)):
					TSVZ._specRewriteInPlace(p, new)
			assert _bytes(p) == old, (name, failure)


def test_rewrite_in_place_of_the_same_bytes_writes_nothing_and_reads_no_more_than_it_overwrites(tmp_path):
	p = str(tmp_path / 'same.tsv')
	data = b''.join(b'k%d\t%d\n' % (i, i) for i in range(200000))
	_touch(p, data)
	before = os.stat(p).st_mtime_ns
	assert TSVZ._specRewriteInPlace(p, data)[0] is False and os.stat(p).st_mtime_ns == before
	different = data[:6] + b'X' + data[7:]  # the same size
	assert len(different) == len(data)
	with _read_sizes() as sizes:
		assert TSVZ._specRewriteInPlace(p, different)[0] is True
	assert sum(sizes) == len(data)  # what it overwrites: min(old size, new size) from the start
	assert _bytes(p) == different
	shorter = data[:-10]
	with _read_sizes() as sizes:
		assert TSVZ._specRewriteInPlace(p, shorter)[0] is True
	assert sum(sizes) == len(shorter) and _bytes(p) == shorter


def test_legacy_scrub_writes_a_defaults_line_that_reads_as_the_defaults_in_effect(tmp_path):
	# A later defaults line's empty cell is filled from the earlier line (the file's chain); written as the file had
	# it, the Y was lost, and the store's defaults after the scrub differed.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\tw\n#_defaults_#\tX\tY\na\t1\t\n#_defaults_#\tZ\t\nb\t\t2\n')
	h = 'id\tv\tw'

	def look():
		t = TSVZ.TSVZed(p, header=h, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
		defaults = list(t.defaults)
		t.close()
		r = p + '.probe'
		_touch(r, _bytes(p))
		TSVZ.appendTabularFile(r, ['d', '7', ''], header=h)
		return defaults, TSVZ.readTabularFile(r, header=h)['d']
	before = look()
	assert before[0] == ['#_defaults_#', 'Z', 'Y']
	TSVZ.scrubTabularFile(p, header=h)
	assert look() == before
	assert _bytes(p) == b'id\tv\tw\n#_defaults_#\tX\tY\na\t1\t\n#_defaults_#\tZ\t\nb\t\t2\n'  # (5.5: as the file has it)


def test_legacy_scrub_keeps_a_defaults_reset_in_force_for_every_row(tmp_path):
	# After an empty defaults line the caller's read-time defaults no longer reach the rows: written at the end, the
	# reset came after the rows, which the same reader then filled.
	p = str(tmp_path / 'r.tsv')
	h = 'id\tv\tw'
	caller = ['', 'P', 'Q']
	_touch(p, b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t1\n#_defaults_#\nb\t\t2\n')
	before = _read_with_header(p, h, defaults=list(caller))
	assert before['b'] == ['b', '', '2']
	TSVZ.scrubTabularFile(p, header=h, defaults=list(caller))
	assert _read_with_header(p, h, defaults=list(caller)) == before
	# 5.5: the reset stays where the file has it, so it is in force for the rows it was in force for
	assert _bytes(p) == b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t1\n#_defaults_#\nb\t\t2\n'
	for data in (b'a\t1\t\n#_defaults_#\tX\tY\nb\t\t2\n#_defaults_#\nc\t\t3\n',
				 b'\na\t1\t\n#_defaults_#\tX\tY\nb\t\t2\n#_defaults_#\nc\t\t3\n'):
		_touch(p, data)
		before = _read_with_header(p, '')
		TSVZ.scrubTabularFile(p)
		assert _bytes(p) == data and _read_with_header(p, '') == before


def test_header_line_of_a_headerless_store_is_read_through_the_descriptor_it_is_given(tmp_path):
	# The append callback is handed the locked descriptor, so it never needs the call site's any(header) guard.
	p = str(tmp_path / 'h.tsv')
	t = TSVZ.TSVZed(p, verbose=False, rewrite_on_load=False)  # told no header: ['']
	for content, expected in ((b'', b''), (b'\nrow\t1\n', b''), (b'# c\nrow\t1\n', b''), (b'row\t1\n', None)):
		_touch(p, content)
		with open(p, 'a+b') as f:
			assert t._headerLine(f) == expected, content  # (b'' is the empty stand-in line; None: the first line is a row)
	t.close()



# ==========================================================================
# Fix pass 6: the defaults lines a legacy scrub writes read as the defaults in effect, wherever they sit
# ==========================================================================
K = '#_defaults_#'
SCRUB_DEFAULTS = ['', 'P', 'Q']
DEFAULTS_ORDERS = {
	'reset last': ['z\t\t5', K + '\tX\tY', 'a\t\t1', K, 'b\t\t2'],
	'reset first': [K, 'a\t\t1', 'b\t3\t'],
	'reset mid, then a line': ['z\t\t5', K + '\tX\tY', 'a\t\t1', K, 'b\t\t2', K + '\tZ\t', 'c\t7\t'],
	'reset, rows only': ['z\t\t5', K, 'b\t\t2'],
	'chain': [K + '\tX\tY', 'a\t1\t', K + '\tZ\t', 'b\t\t2'],
	'chain, shorter line': [K + '\tX\tY', 'a\t1\t', K + '\tZ', 'b\t\t2'],
	'no defaults lines': ['z\t\t5', 'a\t1\t'],
}
DEFAULTS_LAYOUTS = {'header': ('id\tv\tw\n', 'id\tv\tw'), 'stand-in': ('\n', ''), 'first row': ('r0\tr1\tr2\n', ''),
					'comment': ('# by hand\n', '')}


def _read_defaults(p, header, strict, defaults):
	"""(rows, the defaults at the end) as readTabularFile reads ``p`` with the caller's ``defaults``; the error if it raises."""
	given = list(defaults) if defaults else [K]
	try:
		with contextlib.redirect_stdout(io.StringIO()):
			rows = dict(TSVZ._legacyRead(p, None, header, False, False, bool(header), False, None, 'utf8', strict, '\t', given, -1,
										 False, 'strict')[0])
	except Exception as e:
		return type(e).__name__
	return {k: list(v) for k, v in rows.items()}, given[1:]


@pytest.mark.parametrize('strict', [False, True], ids=['non-strict', 'strict'])
@pytest.mark.parametrize('layout', list(DEFAULTS_LAYOUTS))
@pytest.mark.parametrize('order', list(DEFAULTS_ORDERS))
def test_legacy_scrub_leaves_every_row_and_the_defaults_in_effect_reading_as_before(tmp_path, order, layout, strict):
	# Read the output back: where the scrub and the reader are given the same defaults, nothing reads differently.
	first, header = DEFAULTS_LAYOUTS[layout]
	data = (first + ''.join(l + '\n' for l in DEFAULTS_ORDERS[order])).encode()
	p = str(tmp_path / 'm.tsv')
	for scrub_with in (None, SCRUB_DEFAULTS):
		_touch(p, data)
		before = {bool(read_with): _read_defaults(p, header, strict, read_with) for read_with in (None, SCRUB_DEFAULTS)}
		TSVZ.scrubTabularFile(p, header=header, defaults=list(scrub_with) if scrub_with else ..., strict=strict)
		for read_with in (None, SCRUB_DEFAULTS):
			if (scrub_with is None) != (read_with is None) or isinstance(before[bool(read_with)], str):
				continue  # different defaults, or an input the reader already could not read
			assert _read_defaults(p, header, strict, read_with) == before[bool(read_with)], (_bytes(p), scrub_with, read_with)


@pytest.mark.parametrize('header', ['', 'id\tv\tw'], ids=['header-less', 'headed'])
@pytest.mark.parametrize('first', [b'', b'# by hand\n', b'\t\n'], ids=['stand-in', 'comment', 'no key'])
def test_legacy_scrub_with_a_reset_is_read_back_by_every_reader(tmp_path, first, header):
	# The reset written ahead of the rows is as wide as they are: a 1-cell reset gave a reader its column count.
	if header:
		first = b'id\tv\tw\n'
	elif first == b'':
		first = b'\n'
	p = str(tmp_path / 'r.tsv')
	_touch(p, first + b'a\t1\t\n#_defaults_#\tX\tY\nb\t\t2\n#_defaults_#\nc\t\t3\n')

	def readers():
		out = {}
		for strict in (True, False):
			out[strict] = _read_defaults(p, header, strict, None)[0]
		t = TSVZ.TSVZed(p, header=header, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
		out['TSVZed'] = {k: list(v) for k, v in t.items()}
		t.close()
		return out
	before = readers()
	assert before[False] == {'a': ['a', '1', ''], 'b': ['b', 'X', '2'], 'c': ['c', '', '3']}
	TSVZ.scrubTabularFile(p, header=header)
	assert readers() == before


def test_legacy_scrub_of_one_column_rows_writes_no_reset_that_would_read_as_a_row(tmp_path):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'\na\nb\n#_defaults_#\n')
	before = _read_with_header(p, '')
	TSVZ.scrubTabularFile(p)
	assert _read_with_header(p, '') == before


def test_legacy_scrub_keeps_a_shorter_later_defaults_line_as_it_is(tmp_path):
	p = str(tmp_path / 'c.tsv')
	h = 'id\tv\tw'
	_touch(p, b'id\tv\tw\n#_defaults_#\tX\tY\na\t1\t\n#_defaults_#\tZ\nb\t\t2\n')
	t = TSVZ.TSVZed(p, header=h, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
	before = list(t.defaults)
	t.close()
	assert before == ['#_defaults_#', 'Z', 'Y']
	rows = {strict: _read_defaults(p, h, strict, None) for strict in (False, True)}
	TSVZ.scrubTabularFile(p, header=h)
	assert {strict: _read_defaults(p, h, strict, None) for strict in (False, True)} == rows
	t = TSVZ.TSVZed(p, header=h, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
	assert list(t.defaults) == before
	t.close()
	assert _bytes(p) == b'id\tv\tw\n#_defaults_#\tX\tY\na\t1\t\n#_defaults_#\tZ\nb\t\t2\n'  # (it reads as Z, Y: R4)


# ==========================================================================
# 5.1 follow-up: a header-checking clear of a file that holds nothing keeps the header given
# ==========================================================================
def _holds_nothing(p, kind):
	"""Make ``p`` a file that holds nothing: no byte ('zero'), or, compressed, only one ('one') or two ('two') empty streams."""
	if kind == 'zero':
		_touch(p)
		return
	_empty_stream(p)
	if kind == 'two':
		with open(p, 'ab') as f:
			f.write(TSVZ._compressBytes(p.rpartition('.')[2], b''))
		assert _text(p) == b''


_HOLDS_NOTHING = [(suffix, kind) for suffix in _OVERWRITE_SUFFIXES for kind in ('zero', 'one', 'two')
				  if suffix != '.tsv' or kind == 'zero']


@pytest.mark.parametrize('suffix,kind', _HOLDS_NOTHING)
@pytest.mark.parametrize('how', ['library', 'library-strict', 'cli'])
def test_header_checking_clear_of_an_empty_file_writes_the_header_given_and_warns_of_nothing(tmp_path, capsys, suffix, kind, how):
	# A file with no byte (or a compressed one with only empty streams) reads as an empty store with any header
	# (README L9). The clear took its empty first line for the file's own header: it wrote a blank line and warned of
	# a mismatch (a strict clear raised), and a strict TSVZed given the header then refused the file.
	p = str(tmp_path / ('e' + _suffix_or_skip(suffix)))
	_holds_nothing(p, kind)
	if how == 'cli':
		# _run puts the CLI's stdout and stderr in its own buffers (its warnings go to stderr), not in capsys.
		status, out, err = _run('clear', p, '--x-header', 'id\\tv', '--x-strict')
		out += err
		assert capsys.readouterr().out == ''
	else:
		TSVZ.clearTabularFile(p, header='id\tv', verifyHeader=True, strict=(how == 'library-strict'))
		status, out = 0, capsys.readouterr().out
	assert status == 0 and 'mismatch' not in out.lower(), out
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.read() == b'id\tv\n'
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {}
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
	assert dict(t) == {}
	t['a'] = ['a', '1']
	t.close()
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1']}


@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
def test_header_checking_scrub_of_an_empty_file_changes_nothing(tmp_path, capsys, suffix):
	p = str(tmp_path / ('s' + _suffix_or_skip(suffix)))
	_touch(p)
	assert TSVZ.scrubTabularFile(p, header='id\tv') == {}
	assert 'mismatch' not in capsys.readouterr().out.lower()
	assert os.path.getsize(p) == 0


def test_header_checking_clear_still_keeps_the_files_own_header(tmp_path, capsys):
	p = str(tmp_path / 'k.tsv')
	_touch(p, b'id\tv\na\t1\n')
	TSVZ.clearTabularFile(p, header='key\tvalue', verifyHeader=True)
	assert _bytes(p) == b'id\tv\n' and 'Header mismatch' in capsys.readouterr().out  # (a header the file has, not the given)
	_touch(p, b'\na\t1\n')  # a first line that is empty is the file's own: no header to keep
	TSVZ.clearTabularFile(p, header='key\tvalue', verifyHeader=True)
	assert _bytes(p) == b'\n'


# ==========================================================================
# 5.2: a scrub of a .tsv whose rows were all deleted compacts it (limitations: "does not compact it", 5.1)
# ==========================================================================
def _delete_all_and_scrub_cycles(p, header, cycles=5, writer='append'):
	"""The writer's loop: append 20 keys, delete them all by appending each with empty values, scrub; the sizes after each scrub."""
	sizes = []
	for _ in range(cycles):
		if writer == 'lite':
			t = TSVZ.TSVZedLite(p, header=header, createIfNotExist=True)
			for k in range(20):
				t['k%d' % k] = ['k%d' % k, 'x']
			for k in range(20):
				t['k%d' % k] = ['k%d' % k, '']
		else:
			for k in range(20):
				TSVZ.appendTabularFile(p, ['k%d' % k, 'x'], header=header, createIfNotExist=True)
			for k in range(20):
				TSVZ.appendTabularFile(p, ['k%d' % k, ''], header=header)
		assert TSVZ.scrubTabularFile(p, header=header) == {}
		sizes.append(os.path.getsize(p))
	return sizes


@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
@pytest.mark.parametrize('header,expected', [(['id', 'v'], b'id\tv\n'), ('', b'\nk0\t\n')], ids=['headed', 'headerless'])
def test_legacy_scrub_of_an_all_deleted_file_is_the_same_size_after_every_cycle(tmp_path, suffix, header, expected):
	p = str(tmp_path / ('g' + _suffix_or_skip(suffix)))
	sizes = _delete_all_and_scrub_cycles(p, header)
	assert len(set(sizes)) == 1, sizes  # 5.1: 205, 405, 605, ... (headed .tsv)
	assert _text(p) == expected  # the header; or line 1 and the first keyed line, emptied (5.5: readers take W from it)
	assert TSVZ.readTabularFile(p, header=header) == {}
	TSVZ.appendTabularFile(p, ['a', '1'], header=header)  # and the file is still a store to append to
	assert TSVZ.readTabularFile(p, header=header) == {'a': ['a', '1']}


@pytest.mark.parametrize('header,expected', [(['id', 'v'], b'id\tv\n'), ('', b'\nk0\t\n')], ids=['headed', 'headerless'])
def test_tsvzedlite_deletes_then_scrub_do_not_grow_the_file(tmp_path, header, expected):
	p = str(tmp_path / 'l.tsv')
	sizes = _delete_all_and_scrub_cycles(p, header, writer='lite')
	assert len(set(sizes)) == 1, sizes
	assert _bytes(p) == expected
	t = TSVZ.TSVZedLite(p, header=header)  # it opens the compacted file, and appends to it
	assert len(t) == 0
	t['a'] = ['a', '1']
	assert t['a'] == ['a', '1']


def test_legacy_scrub_of_an_all_deleted_file_with_no_header_given_keeps_line_1(tmp_path):
	# 5.5: line 1 never changes; a row there stays with the deletion that ends it, and a first keyed line after a
	# line 1 that holds none (a reader takes its column count from it) stays emptied. The same size after every scrub.
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\nb\t2\na\t\nb\t\n')
	assert TSVZ.scrubTabularFile(p) == {} and _bytes(p) == b'a\t1\na\t\n'
	_touch(p, b'\na\t1\na\t\n')
	assert TSVZ.scrubTabularFile(p) == {} and _bytes(p) == b'\na\t\n'
	_touch(p, b'#c\n\na\t\n')  # a comment first is no row either
	assert TSVZ.scrubTabularFile(p) == {} and _bytes(p) == b'#c\na\t\n'


ALL_DELETED_DEFAULTS = [
	# (file as it is, what the scrub leaves)
	(b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t2\na\t\t\n', b'id\tv\tw\n#_defaults_#\tX\tY\n'),
	(b'id\tv\tw\na\t\t2\n#_defaults_#\t\t\na\t\t\n', b'id\tv\tw\n#_defaults_#\t\t\n'),
	(b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t2\n#_defaults_#\t\t\na\t\t\n#_defaults_#\tP\t\n',
	 b'id\tv\tw\n#_defaults_#\tX\tY\n#_defaults_#\t\t\n#_defaults_#\tP\t\n'),  # (5.5: every defaults line, where it was)
	(b'id\tv\tw\n#_defaults_#\tX\tY\na\t\t2\na\t\t\n#_defaults_#\t\tZ\n', b'id\tv\tw\n#_defaults_#\tX\tY\n#_defaults_#\t\tZ\n'),
]


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
@pytest.mark.parametrize('before,after', ALL_DELETED_DEFAULTS)
def test_legacy_scrub_of_an_all_deleted_file_keeps_the_defaults_a_non_empty_scrub_keeps(tmp_path, suffix, before, after):
	p = str(tmp_path / ('d' + _suffix_or_skip(suffix)))
	twin = str(tmp_path / ('t' + suffix))  # the same file, not scrubbed
	for path in (p, twin):
		with TSVZ.openFileAsCompressed(path, 'wb') as f:
			f.write(before)

	def read(path):
		defaults = []
		assert TSVZ.readTabularFile(path, header='id\tv\tw', strict=True, defaults=defaults) == {}
		return defaults
	assert TSVZ.scrubTabularFile(p, header='id\tv\tw') == {}
	assert _text(p) == after
	assert read(p) == read(twin)  # reads give the defaults they gave
	size = os.path.getsize(p)
	TSVZ.scrubTabularFile(p, header='id\tv\tw')
	assert _text(p) == after and os.path.getsize(p) == size  # a second scrub changes nothing
	for path in (p, twin):  # a row appended later reads as it did before the scrub
		TSVZ.appendTabularFile(path, ['n', '', '7'], header='id\tv\tw')
	assert TSVZ.readTabularFile(p, header='id\tv\tw') == TSVZ.readTabularFile(twin, header='id\tv\tw')


@pytest.mark.parametrize('suffix', ['.csv', '.nsv', '.psv'])
def test_legacy_scrub_of_an_all_deleted_file_of_another_delimiter_keeps_its_header_in_it(tmp_path, suffix):
	p = str(tmp_path / ('d' + suffix))
	sizes = _delete_all_and_scrub_cycles(p, ['id', 'v'])
	assert len(set(sizes)) == 1, sizes
	assert _bytes(p) == SUFFIX_DELIMITERS[suffix].join(['id', 'v']).encode() + b'\n'


# A scrub leaves later appends reading as they would on the file it was not run on (a twin): its defaults lines stay,
# as wide as the file's lines, and a defaults line is never the first line of a file with no header.
NO_ROW_NO_HEADER_TWINS = [
	# (file, the caller's defaults of the scrub and the reads, the row appended, what the scrub leaves, a header of the
	# file's width for one more read, whether the default strict reads are compared)
	(b'\n#_defaults_#\t\t\na\tx\ty\na\t\t\n', ['#_defaults_#', 'D1', 'D2'], ['n', '', '7'], b'\n#_defaults_#\t\t\n', 'id\tv\tw', True),  # (a)
	# (b): a reader given a header takes the twin's first row for it, and reads it differently, so no header read
	# (5.5: line 1 is a row, so it stays, with the deletion that ends it: the file is left as it is)
	(b'a\t1\t2\t3\n#_defaults_#\tX\na\t\t\t\n', None, ['b', '1', '', '3'], b'a\t1\t2\t3\n#_defaults_#\tX\na\t\t\t\n', None, True),
	(b'a\t1\t2\n#_defaults_#\tX\tY\na\t\t\n', None, ['n', '', '7'], b'a\t1\t2\n#_defaults_#\tX\tY\na\t\t\n', 'id\tv\tw', True),  # (c)
	(b'a\tx\ty\n#_defaults_#\t\t\na\t\t\n', ['#_defaults_#', 'D1', 'D2'], ['n', '', '7'], b'a\tx\ty\n#_defaults_#\t\t\na\t\t\n', 'id\tv\tw', True),
	# a defaults line wider than the rows (5.4 cut it to them; 5.5 keeps it whole, as every line)
	(b'a\t1\t2\n#_defaults_#\tX\tY\tZ\tW\na\t\t\n', None, ['n', '', '7'], b'a\t1\t2\n#_defaults_#\tX\tY\tZ\tW\na\t\t\n', None, False),
]


@pytest.mark.parametrize('before,defaults,row,after,header,strict_reads', NO_ROW_NO_HEADER_TWINS)
def test_legacy_scrub_of_an_all_deleted_file_with_no_header_reads_later_appends_as_the_unscrubbed_file_does(tmp_path, before, defaults, row, after, header, strict_reads):
	p, twin = str(tmp_path / 's.tsv'), str(tmp_path / 't.tsv')
	for path in (p, twin):
		_touch(path, before)
	kwargs = {} if defaults is None else {'defaults': list(defaults)}
	assert TSVZ.scrubTabularFile(p, **kwargs) == {}
	assert _bytes(p) == after
	for path in (p, twin):
		TSVZ.appendTabularFile(path, row)
	reads = [{'strict': False}] + ([{}, {'strict': True}] if strict_reads else []) + ([{'header': header, 'strict': False}] if header else [])
	for read in reads:
		read = dict(read, **kwargs)
		got, was = TSVZ.readTabularFile(p, **read), TSVZ.readTabularFile(twin, **read)
		assert dict(got) == dict(was), (read, got, was)


def test_legacy_scrub_of_an_all_deleted_file_with_no_header_and_no_defaults_keeps_line_1_and_its_deletion(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'a\t1\na\t\n')
	assert TSVZ.scrubTabularFile(p) == {} and _bytes(p) == b'a\t1\na\t\n'  # (5.5: line 1 never changes)


STRICT_SCRUB_DROPPED_LINE = [
	(b'a\t1', '', ['#_defaults_#', '', '']),  # the defaults make it 3 columns wide: "a\t1" is 2
	(b'c\t\t\nc\tX', '', None),  # the first line makes it 3 wide, "c\tX" is 2 (and the key is deleted by the first)
	(b'id\tv\tw\nb\t2', 'id\tv\tw', None),  # (5.5: strict drops only a narrower line, a wider one it takes)
	(b'id\tv\tw\na\t1', 'id\tv\tw', None),
	(b'#_defaults_#\nb\t2', '', ['#_defaults_#', 'P', 'Q']),  # the empty defaults line turns the caller's off
]


@pytest.mark.parametrize('text,header,defaults', STRICT_SCRUB_DROPPED_LINE)
def test_strict_legacy_scrub_keeps_a_line_its_read_dropped_for_its_width(tmp_path, text, header, defaults):
	# The strict read finds no live row, but a line it dropped for its width is not a deletion: writing the file as an
	# empty store (5.2's all-deleted scrub) would lose it. 5.1 to 5.4 left such a file as it was; 5.5 compacts it and
	# keeps the line (a strict scrub writes what a loose one writes). The scrub ends the last line with a newline.
	p = str(tmp_path / 'd.tsv')
	_touch(p, text)
	kwargs = {'header': header, 'strict': True}
	if defaults is not None:
		kwargs['defaults'] = list(defaults)
	assert TSVZ.scrubTabularFile(p, **kwargs) == {}
	assert _bytes(p) == text + b'\n'
	assert TSVZ.readTabularFile(p, header=header, strict=False, **({} if defaults is None else {'defaults': list(defaults)}))  # the row is still there to a loose read


@pytest.mark.parametrize('header,text,after', [
	('id\tv', b'id\tv\na\t1\na\t\n', b'id\tv\n'),
	('', b'\nb\t2\nb\t\n', b'\nb\t\n'),  # (5.5: the first keyed line stays, emptied: readers take W from it)
	('', b'#c\n\na\t\n', b'#c\na\t\n'),  # (5.5: line 1 never changes)
], ids=['headed', 'headerless', 'comment-first'])
def test_strict_legacy_scrub_still_compacts_a_file_whose_every_line_is_a_deletion_comment_or_header(tmp_path, header, text, after):
	p = str(tmp_path / 'e.tsv')
	_touch(p, text)
	assert TSVZ.scrubTabularFile(p, header=header, strict=True) == {}
	assert _bytes(p) == after


def test_strict_legacy_scrub_with_a_row_and_a_dropped_line_keeps_the_line(tmp_path):
	# 5.5: a strict scrub writes what a loose one writes: the line strict readers drop stays (loose readers show it).
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\tw\na\t1\t1\nb\t2\n')
	assert TSVZ.scrubTabularFile(p, header='id\tv\tw', strict=True) == {'a': ['a', '1', '1']}
	assert _bytes(p) == b'id\tv\tw\na\t1\t1\nb\t2\n'
	assert TSVZ.readTabularFile(p, header='id\tv\tw', strict=False) == {'a': ['a', '1', '1'], 'b': ['b', '2', '']}


def _tsvzed_set_delete_sessions(p, sessions=5, **kwargs):
	"""TSVZed with its default settings, one object per session: set 20 keys, delete them, close; the size after each."""
	sizes = []
	for _ in range(sessions):
		t = TSVZ.TSVZed(p, header='id\tv', verbose=False, **kwargs)
		for k in range(20):
			t['k%d' % k] = ['k%d' % k, 'x']
		for k in range(20):
			del t['k%d' % k]
		t.close()
		sizes.append(os.path.getsize(p))
	return sizes


@pytest.mark.parametrize('kwargs', [{'rewrite_on_load': True}, {'rewrite_on_exit': True}], ids=['rewrite_on_load', 'rewrite_on_exit'])
def test_tsvzed_sessions_that_set_and_delete_keys_do_not_grow_the_file(tmp_path, kwargs):
	# 5.1 and 3.39: 205, 405, 605 ... The load rewrote only a file that held a key with two values, not one that held a
	# key's row and its deletion.
	p = str(tmp_path / 'g.tsv')
	sizes = _tsvzed_set_delete_sessions(p, **kwargs)
	assert len(set(sizes)) == 1, sizes
	assert len(TSVZ.TSVZed(p, header='id\tv', verbose=False)) == 0


def test_tsvzed_load_rewrites_a_file_that_holds_a_row_and_its_deletion(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\na\t\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=True)
	assert dict(t) == {'b': ['b', '2']}
	t.close()
	assert _bytes(p) == b'id\tv\nb\t2\n'


def test_legacy_scrub_of_a_missing_file_makes_none_and_returns_nothing(tmp_path):
	# 5.1 returned {} and made nothing; the first 5.2 made the file (a scrub with createIfNotExist=False, the default),
	# and raised for a directory that is not there.
	for name in ('m.tsv', 'm.tsv.gz'):
		p = str(tmp_path / name)
		for kwargs in ({}, {'header': 'id\tv'}, {'header': 'id\tv', 'verifyHeader': False}):
			assert TSVZ.scrubTabularFile(p, **kwargs) == {}
			assert not os.path.exists(p)
			assert TSVZ._legacyScrub(p, **kwargs) == ({}, True)
	gone = str(tmp_path / 'nodir' / 'x.tsv')
	assert TSVZ.scrubTabularFile(gone) == {} and TSVZ.scrubTabularFile(gone, header='id\tv') == {}
	assert not os.path.exists(os.path.dirname(gone))


def test_legacy_scrub_that_is_asked_to_create_the_file_still_does(tmp_path):
	p = str(tmp_path / 'c.tsv')
	assert TSVZ.scrubTabularFile(p, header='id\tv', createIfNotExist=True) == {}
	assert _bytes(p) == b'id\tv\n'


@pytest.mark.parametrize('name', ['plain-text', 'cut-first-member'])
@pytest.mark.parametrize('header', ['', 'id\tv'])
def test_legacy_scrub_of_a_gz_file_whose_first_line_cannot_be_decoded_does_not_raise(tmp_path, capsys, name, header):
	# 5.1 returned {} after the read's damage warning; the first 5.2 raised BadGzipFile / zlib.error reading the first line.
	import gzip
	p = str(tmp_path / 'x.tsv.gz')
	if name == 'plain-text':
		data = b'id\tv\na\t1\nb\t2\n'
	else:
		data = gzip.compress(b'id\tv\n' + b''.join(b'k%d\tv\n' % i for i in range(2000)))[:200] + gzip.compress(b'z\t9\n')
	_touch(p, data)
	assert TSVZ.scrubTabularFile(p, header=header) == {}
	assert any('compressed stream is damaged' in w for w in _tsvz_warnings(capsys))


@pytest.mark.parametrize('strict', [True, False])
def test_header_checking_append_to_a_gz_file_whose_first_line_cannot_be_decoded_raises_and_writes_nothing(tmp_path, strict):
	# As in 5.1: the append reads the first line to check the header, and the error is the codec's. (Only a scrub or a
	# clear, which make the file again, take an undecodable first line for none.)
	import gzip
	for name, data in (('plain', b'id\tv\na\t1\n'),
					   ('cut', gzip.compress(b'id\tv\n' + b''.join(b'k%d\tv\n' % i for i in range(2000)))[:12])):  # (cut inside the gzip header)
		p = str(tmp_path / (name + '.tsv.gz'))
		_touch(p, data)
		with pytest.raises(Exception) as caught:
			TSVZ.appendTabularFile(p, ['new', '9'], header='id\tv', strict=strict)
		assert 'mismatch' not in str(caught.value).lower(), caught.value
		assert _bytes(p) == data


def test_cli_set_with_a_header_on_a_gz_file_whose_first_line_cannot_be_decoded_fails_and_writes_nothing(tmp_path):
	p = str(tmp_path / 'x.tsv.gz')
	_touch(p, b'id\tv\na\t1\n')  # plain text named .gz
	status, out, err = _run('set', p, 'new', '9', '--x-header', 'id\\tv')
	assert status == 1 and _bytes(p) == b'id\tv\na\t1\n'


@pytest.mark.parametrize('kind', ['zero', 'one', 'two'])
@pytest.mark.parametrize('suffix', [x for x in _OVERWRITE_SUFFIXES if x != '.tsv'] + ['.tsv'])
def test_legacy_scrub_of_a_file_that_holds_nothing_leaves_it_as_it_is(tmp_path, suffix, kind):
	if suffix == '.tsv' and kind != 'zero':
		pytest.skip('only a compressed file holds empty streams')
	p = str(tmp_path / ('n' + _suffix_or_skip(suffix)))
	_holds_nothing(p, kind)
	before = _bytes(p)
	for header in ('', 'id\tv'):
		assert TSVZ.scrubTabularFile(p, header=header) == {}
		assert _bytes(p) == before


def test_legacy_scrub_of_an_all_deleted_file_is_given_up_when_the_file_keeps_changing_as_a_non_empty_one_is(tmp_path, monkeypatch, capsys):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'id\tv\na\t1\na\t\n')
	_append_between_read_and_write(monkeypatch, p, [['y%d' % i, '0'] for i in range(10)])
	before = _bytes(p)
	TSVZ.scrubTabularFile(p, header='id\tv')
	after = _bytes(p)
	assert after.startswith(before) and after.count(b'\ny') == TSVZ._SPEC_REWRITE_ATTEMPTS  # nothing written; every append is there
	assert 'kept changing' in capsys.readouterr().out


def test_legacy_scrub_of_an_all_deleted_file_reads_again_after_a_row_is_appended_and_keeps_it(tmp_path, monkeypatch):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'id\tv\na\t1\na\t\n')
	_append_between_read_and_write(monkeypatch, p, [['y', '0']])
	assert TSVZ.scrubTabularFile(p, header='id\tv') == {'y': ['y', '0']}
	assert _bytes(p) == b'id\tv\ny\t0\n'


def test_legacy_scrub_of_an_all_deleted_file_writes_over_the_file_and_never_empties_it(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\na\t\n')
	ino = os.stat(p).st_ino
	with _truncating_opens(p) as opens:
		assert TSVZ.scrubTabularFile(p, header='id\tv') == {}
	assert opens == [] and os.stat(p).st_ino == ino and _bytes(p) == b'id\tv\n'


def test_legacy_scrub_of_an_all_deleted_file_with_a_header_it_cannot_encode_writes_nothing(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'a\t1\na\t\n')  # no header line: the one given is kept, and cannot be written
	before = _bytes(p)
	with pytest.raises(ValueError):
		TSVZ.scrubTabularFile(p, header='id\tv\udcff', verifyHeader=False)
	assert _bytes(p) == before


def test_cli_scrub_of_an_all_deleted_file_compacts_it(tmp_path):
	p = str(tmp_path / 'cli.tsv')
	_touch(p, b'id\tv\na\t1\na\t\n')
	assert _run('scrub', p, '--x-header', 'id\\tv')[0] == 0  # the header is passed to the scrub (checked), so line 1 stays
	assert _bytes(p) == b'id\tv\n'
	_touch(p, b'\na\t1\na\t\n')  # a file with no header line, given none
	assert _run('scrub', p)[0] == 0
	assert _bytes(p) == b'\na\t\n'  # (5.5: the first keyed line stays, emptied: readers take their column count from it)


def test_cli_scrub_with_a_header_keeps_it_when_every_key_including_the_headers_first_cell_was_deleted(tmp_path):
	# `tsvz keys` lists `id`, the header's first cell, as a key: deleting every key listed deletes it too. A scrub given
	# the header keeps line 1 as the header; 5.2 before this read the header line as a key and wrote 0 bytes.
	p = str(tmp_path / 'h.tsv')
	for key, value in (('a', '1'), ('b', '2')):
		assert _run('set', p, key, value, '--x-header', 'id\\tv')[0] == 0
	for key in ('a', 'b', 'id'):
		assert _run('delete', p, key, '--x-header', 'id\\tv')[0] == 0
	assert _run('scrub', p, '--x-header', 'id\\tv')[0] == 0
	assert _bytes(p) == b'id\tv\n'
	assert _run('set', p, 'c', '3')[0] == 0
	assert TSVZ.readTabularFile(p, header='id\tv') == {'c': ['c', '3']}


def test_cli_scrub_without_a_header_still_reads_the_first_line_as_a_row(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, b'id\tv\na\t1\na\t\nid\t\nid\n')
	assert _run('scrub', p)[0] == 0
	assert _bytes(p) == b'id\tv\nid\t\n'  # (5.5: line 1 never changes; the deletion that ends its key stays)
	assert TSVZ.readTabularFile(p) == {}


def test_cli_scrub_with_a_header_and_strict_checks_the_header_and_drops_rows_of_another_width(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'x\tw\na\t1\n')
	status, out, err = _run('scrub', p, '--x-header', 'id\\tv')  # loose: a warning, line 1 is a row (no row goes)
	assert status == 0 and 'Header mismatch' in (out + err) and _bytes(p) == b'x\tw\na\t1\n'
	assert _run('scrub', p, '--x-header', 'id\\tv', '--x-strict')[0] == 1  # strict: the mismatch is an error
	assert _bytes(p) == b'x\tw\na\t1\n'
	_touch(p, b'id\tv\na\t1\t2\nb\t3\n')  # strict drops a row of another width when it reads; 5.5's scrub keeps it
	assert _run('scrub', p, '--x-header', 'id\\tv', '--x-strict')[0] == 0
	assert _bytes(p) == b'id\tv\na\t1\t2\nb\t3\n'
	_touch(p, b'id\tv\na\t1\t2\n')  # and leaves a file with no live row, whose line it dropped (d9bf316)
	assert _run('scrub', p, '--x-header', 'id\\tv', '--x-strict')[0] == 0
	assert _bytes(p) == b'id\tv\na\t1\t2\n'


def test_serve_handlers_scrub_of_an_all_deleted_file_compacts_it(tmp_path):
	p = str(tmp_path / 'srv.tsv')
	_touch(p, b'\na\t1\na\t\n')
	store = TSVZ._ServeStore(p, lazy=True)
	assert store.scrub(None) is True
	assert _bytes(p) == b'\na\t\n'  # (5.5: the first keyed line stays, emptied)


# ==========================================================================
# 5.2: --x-header makes line 1 the header for every CLI operation, when line 1 is that header
# ==========================================================================
_XH_SUFFIXES = ['.tsv', '.csv', '.psv', '.tsv.gz', '.csv.bz2']


class _XH(object):
	"""A loose file of one suffix for the --x-header CLI tests, run as subprocesses: lines go in and come out as text
	with '|' between cells, whatever the file's delimiter and codec."""

	def __init__(self, tmp_path, suffix, name='x'):
		self.path = str(tmp_path / (name + _suffix_or_skip(suffix)))
		self.delimiter = TSVZ.get_delimiter(..., file_name=self.path)
		self.header = 'id\\tv' if self.delimiter == '\t' else 'id' + self.delimiter + 'v'  # as typed: \t decoded

	def put(self, text):
		data = text.replace('|', self.delimiter).encode()
		codec = TSVZ._fileCodec(self.path)
		_touch(self.path, TSVZ._compressBytes(codec, data) if codec and data else data)

	def text(self):
		if not os.path.exists(self.path):
			return None
		with TSVZ.openFileAsCompressed(self.path, 'rb') as f:
			return f.read().decode().replace(self.delimiter, '|')

	def run(self, *args, header=True, strict=False):
		argv = [args[0], self.path] + list(args[1:]) + (['--x-header', self.header] if header else []) + \
			(['--x-strict'] if strict else [])
		r = _cli(*argv)
		return r.returncode, r.stdout.replace(self.delimiter, '|'), r.stderr


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_line_1_that_is_the_header_is_never_a_row(tmp_path, suffix):
	# 5.2 before: keys printed `id a b`, len said 3, read printed the header as a row, popitem first popped it, and a
	# scrub without --x-header then dropped it.
	f = _XH(tmp_path, suffix)
	f.put('id|v\na|1\nb|2\n')
	assert f.run('keys') == (0, 'a\nb\n', '')
	assert f.run('len') == (0, '2\n', '')
	assert f.run('read') == (0, 'a|1\nb|2\n', '')
	for op in ('get', 'has', 'pop'):
		assert f.run(op, 'id')[0] == 3, op  # the header's first cell is no key
	assert f.run('popitem', 'first') == (0, 'a|1\n', '')
	assert f.run('keys') == (0, 'b\n', '')
	assert f.run('set', 'c', '3')[0] == 0 and f.run('append', 'd', '4')[0] == 0
	for key in ('b', 'c', 'id'):
		assert f.run('delete', key)[0] == 0
	assert f.run('read') == (0, 'd|4\n', '')
	assert f.run('scrub') == (0, '', '')
	assert f.text() == 'id|v\nd|4\n'
	assert f.run('delete', 'd')[0] == 0 and f.run('scrub')[0] == 0
	assert f.text() == 'id|v\n'  # every row deleted: the header stays
	assert f.run('len') == (0, '0\n', '') and f.run('read') == (0, '', '')
	assert f.run('set', 'e', '5')[0] == 0 and f.run('clear')[0] == 0
	assert f.text() == 'id|v\n'
	assert f.run('read', header=False) == (0, 'id|v\n', '')  # without --x-header line 1 is a row, as in 5.1


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_line_1_that_is_not_the_header_is_a_row_with_a_warning(tmp_path, suffix):
	f = _XH(tmp_path, suffix)
	f.put('x|w\na|1\n')
	status, out, err = f.run('keys')
	assert (status, out) == (0, 'x\na\n') and 'Header mismatch' in err  # 3.39's warning
	assert f.run('len')[:2] == (0, '2\n') and f.run('read')[:2] == (0, 'x|w\na|1\n')
	assert f.run('get', 'x')[:2] == (0, 'x|w\n') and f.run('has', 'x')[0] == 0
	assert f.run('popitem', 'first')[:2] == (0, 'x|w\n')
	assert f.run('set', 'b', '2')[0] == 0 and f.run('pop', 'b')[:2] == (0, 'b|2\n')
	assert f.text() == 'x|w\na|1\nx\nb|2\nb\n'  # no header put in; a header-less file's deletion is the key alone
	# (5.5: line 1 never changes, so a row there stays with the deletion that ends it)
	assert f.run('scrub')[0] == 0 and f.text() == 'x|w\na|1\nx\n'
	assert f.run('read')[:2] == (0, 'a|1\n')
	# The scrub agrees with the reads (5.2 before kept line 1 as a header here, and brought deleted key a back).
	f.put('a|1\nb|2\na|\n')
	assert f.run('keys')[:2] == (0, 'b\n')
	status, out, err = f.run('scrub')
	assert status == 0 and 'Header mismatch' in err
	assert f.text() == 'a|1\nb|2\na|\n'
	assert f.run('read')[:2] == (0, 'b|2\n') and f.run('read', header=False) == (0, 'b|2\n', '')
	f.put('a|1\na|\n')
	assert f.run('scrub')[0] == 0 and f.text() == 'a|1\na|\n'
	f.put('x|w\na|1\n')
	assert f.run('clear')[0] == 0 and f.text() == 'id|v\n'  # emptied: left with the header given


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_and_strict_line_1_that_is_not_the_header_fails_and_writes_nothing(tmp_path, suffix):
	f = _XH(tmp_path, suffix)
	f.put('x|w\na|1\na|\n')
	before = _bytes(f.path)
	for args in (('read',), ('keys',), ('len',), ('get', 'x'), ('has', 'x'), ('pop', 'x'), ('popitem',),
				 ('delete', 'x'), ('set', 'b', '2'), ('append', 'b', '2'), ('clear',), ('scrub',)):
		status, out, err = f.run(*args, strict=True)
		assert (status, out) == (1, '') and 'Header mismatch' in err, args
		assert _bytes(f.path) == before, args
	f.put('id|v\na|1\na|\n')
	assert f.run('keys', strict=True) == (0, '', '')
	assert f.run('scrub', strict=True) == (0, '', '') and f.text() == 'id|v\n'


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_on_a_missing_or_empty_file_writes_it_first(tmp_path, suffix):
	f = _XH(tmp_path, suffix)
	assert f.run('set', 'a', '1')[0] == 0 and f.text() == 'id|v\na|1\n'
	f.put('')
	assert f.run('keys', strict=True) == (0, '', '')
	assert f.run('set', 'a', '1', strict=True)[0] == 0 and f.text() == 'id|v\na|1\n'
	assert f.run('keys', strict=True) == (0, 'a\n', '')


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_without_x_header_line_1_is_a_row(tmp_path, suffix):
	f = _XH(tmp_path, suffix)
	f.put('id|v\na|1\na|\n')
	assert f.run('keys', header=False) == (0, 'id\n', '')
	assert f.run('len', header=False) == (0, '1\n', '')
	assert f.run('popitem', 'first', header=False) == (0, 'id|v\n', '')
	assert f.run('scrub', header=False)[0] == 0 and f.text() == 'id|v\nid\n'  # (5.5: line 1 and its deletion stay)
	assert f.run('keys', header=False) == (0, '', '')


def test_cli_x_header_read_table_shows_the_header_line_above_the_rows(tmp_path):
	f = _XH(tmp_path, '.tsv')
	f.put('id|v\na|1\n')
	status, out, err = f.run('read', '--format', 'table')
	lines = [line.replace('|', ' ').split() for line in out.splitlines() if line.strip()]
	assert status == 0 and lines[0] == ['id', 'v'] and lines[-1] == ['a', '1'] and out.count('id') == 1, out


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_serve_with_x_header_answers_routed_requests_by_the_same_rule(tmp_path, suffix):
	# 5.2 before: the handler's store had no header; routed keys printed `id a b`, and a routed scrub after deleting
	# every key listed left 0 bytes.
	f = _XH(tmp_path, suffix)
	proc = _serve_process(f.path, '--x-header', f.header)
	try:
		for key, value in (('a', '1'), ('b', '2')):
			assert f.run('set', key, value, header=False)[0] == 0
		assert f.text() == 'id|v\na|1\nb|2\n'
		assert f.run('keys', header=False) == (0, 'a\nb\n', '')  # routed: a client with --x-header is not
		assert f.run('len', header=False) == (0, '2\n', '')
		assert f.run('read', header=False) == (0, 'a|1\nb|2\n', '')
		assert f.run('get', 'id', header=False)[0] == 3
		for key in ('a', 'b', 'id'):
			assert f.run('delete', key, header=False)[0] == 0
		assert f.run('scrub', header=False) == (0, '', '')
		assert f.text() == 'id|v\n'
		assert f.run('set', 'c', '3', header=False)[0] == 0 and f.run('keys', header=False) == (0, 'c\n', '')
		assert f.run('popitem', 'first', header=False) == (0, 'c|3\n', '')
		assert f.run('clear', header=False)[0] == 0 and f.text() == 'id|v\n'
		assert _cli('stop', f.path).returncode == 0
		proc.communicate(timeout=10)
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.communicate()


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_line_1_is_the_header_only_when_its_cells_equal_the_headers(tmp_path, suffix):
	# 3.39's check takes a line holding each cell of H for it: `idaho\tvalue` for `id\tv`, any line for a header with
	# an empty cell. The --x-header rule compares the cells, each without the whitespace around it.
	f = _XH(tmp_path, suffix)
	d = f.delimiter
	for text, header, keys in (('idaho|value\nb|2\n', f.header, 'idaho\nb\n'),
							   ('idaho|5\nb|2\n', 'id' + ('\\t' if d == '\t' else d), 'idaho\nb\n'),
							   ('a|v1\nb|2\n', ('\\t' if d == '\t' else d) + 'v', 'a\nb\n'),
							   ('id|v|\nb|2\n', f.header, 'id\nb\n'),  # a third, empty cell: not the header
							   (' id | v  \nb|2\n', f.header, 'b\n')):  # whitespace around the cells: the header
		f.put(text)
		f.header = header
		status, out, err = f.run('keys')
		assert (status, out) == (0, keys), (text, header, out, err)
		assert ('Header mismatch' in err) == (keys != 'b\n'), (text, err)


@pytest.mark.parametrize('suffix', ['.csv', '.tsv', '.csv.gz'])
def test_cli_x_header_line_1_after_a_utf8_byte_order_mark_is_the_header(tmp_path, suffix):
	# Excel's "CSV UTF-8" begins the file with a byte order mark: line 1 is still the header (5.1 took it, by containment).
	f = _XH(tmp_path, suffix)
	f.put('﻿id|v\na|1\nb|2\nb|\n')
	for strict in (False, True):
		assert f.run('keys', strict=strict) == (0, 'a\n', ''), strict
		assert f.run('len', strict=strict) == (0, '1\n', '')
		assert f.run('read', strict=strict) == (0, 'a|1\n', '')
	assert f.run('set', 'k', '1', strict=True) == (0, '', '')  # (5.5: a wider row would be written whole)
	assert f.text() == '﻿id|v\na|1\nb|2\nb|\nk|1\n'
	assert f.run('scrub', strict=True) == (0, '', '')
	assert f.text() == '﻿id|v\na|1\nk|1\n'  # line 1 kept as it was, the mark included
	assert f.run('keys') == (0, 'a\nk\n', '')
	assert f.run('clear', strict=True) == (0, '', '') and f.text() == 'id|v\n'  # emptied: the header given, no mark


@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_x_header_scrub_of_a_file_with_no_header_never_writes_the_header_as_line_1(tmp_path, suffix):
	# Line 1 `a|1` is a row; a is deleted, so the first row left is `id|v`, the header given. Written first, every read
	# with --x-header would take it for the header. 5.5: a scrub never changes line 1 (it stays, with the deletion that
	# ends its key), so no empty line is put first either.
	f = _XH(tmp_path, suffix)
	f.put('a|1\nid|v\na|\n')
	assert f.run('keys')[:2] == (0, 'id\n')
	assert f.run('scrub')[0] == 0
	assert f.text() == 'a|1\nid|v\na|\n'
	assert f.run('keys')[:2] == (0, 'id\n') and f.run('read', header=False) == (0, 'id|v\n', '')
	assert f.run('scrub')[0] == 0 and f.text() == 'a|1\nid|v\na|\n'  # and a second scrub changes nothing
	f.put('a|1\nb|2\nid|v\na|\n')
	assert f.run('scrub')[0] == 0 and f.text() == 'a|1\nb|2\nid|v\na|\n'
	assert f.run('keys')[:2] == (0, 'b\nid\n')


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
@pytest.mark.parametrize('suffix', _XH_SUFFIXES)
def test_cli_serve_with_x_header_and_strict_is_strict_for_routed_requests(tmp_path, suffix):
	f = _XH(tmp_path, suffix)
	f.put('x|w\na|1\n')
	r = subprocess.run([sys.executable, os.path.join(HERE, 'TSVZ.py'), 'serve', f.path, '--x-header', f.header,
						'--x-strict'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
	assert r.returncode == 1 and 'Header mismatch' in r.stderr  # line 1 is not the header: it does not start
	f.put('id|v\na|1|2\nb|3\n')
	proc = _serve_process(f.path, '--x-header', f.header, '--x-strict')
	try:
		# routed; strict (5.5) takes a row wider than the header whole, and drops only a narrower one
		assert f.run('keys', header=False) == (0, 'a\nb\n', '')
		assert f.run('read', header=False) == (0, 'a|1|2\nb|3\n', '')
		f.put('x|w\nb|3\n')  # another process puts another line 1 in
		before = _bytes(f.path)
		for args in (('keys',), ('read',), ('set', 'c', '1'), ('delete', 'b'), ('pop', 'b'), ('scrub',)):
			status, out, err = f.run(*args, header=False)
			assert (status, out) == (1, '') and 'Header mismatch' in err, (args, status, out, err)
		assert _bytes(f.path) == before
		assert _cli('stop', f.path).returncode == 0
		proc.communicate(timeout=10)
	finally:
		if proc.poll() is None:
			proc.kill()
			proc.communicate()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_with_x_header_reads_a_line_1_written_in_two_appends_as_the_header(tmp_path):
	p = str(tmp_path / 't.tsv')
	_touch(p, b'i')  # a writer has written part of the header so far
	store = TSVZ._ServeStore(p, header='id\tv')
	try:
		store.keys(None)
		with open(p, 'ab') as f:
			f.write(b'd\tv\na\t1\n')
		assert store.keys(None) == ['a']
	finally:
		store.close()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_serve_with_x_header_reads_a_header_appended_to_a_file_that_held_nothing_as_the_header(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p)
	store = TSVZ._ServeStore(p, header='id\tv')
	try:
		assert store.keys(None) == []
		with open(p, 'ab') as f:
			f.write(b'id\tv\na\t1\n')  # another writer puts the header first
		assert store.keys(None) == ['a']
	finally:
		store.close()


# ==========================================================================
# 5.2: get_file_obj('ab') on a compressed store writes its trailer (and bz2/xz/zstd data) before the lock is let go
# ==========================================================================
@pytest.mark.parametrize('modes', ['ab', 'a'])
@pytest.mark.parametrize('suffix', [x for x in _OVERWRITE_SUFFIXES if x != '.tsv'])
def test_get_file_obj_append_on_a_compressed_store_has_written_everything_when_the_lock_is_let_go(tmp_path, monkeypatch, suffix, modes):
	# The codec closed (its gzip trailer, all bz2, xz and zstd data) after the unlock, in the gap another writer appends in.
	p = str(tmp_path / ('f' + _suffix_or_skip(suffix)))
	t = _stopped(p, header='id\tv')
	t['a'] = ['a', '1']
	t.commitAppendToFile()  # an earlier member
	sizes = []
	real = TSVZ._unlockFile
	monkeypatch.setattr(TSVZ, '_unlockFile', lambda f: (sizes.append(os.fstat(f.fileno()).st_size), real(f))[1])
	f = t.get_file_obj(modes)
	rows = ''.join('k%04d\tvalue%d\n' % (i, i) for i in range(2000))
	f.write(rows if 'b' not in modes else rows.encode())
	t.release_file_obj(f)
	monkeypatch.undo()
	assert sizes == [os.path.getsize(p)], sizes
	# what was written reads back, after the earlier member
	expected = {'a': ['a', '1']}
	expected.update(('k%04d' % i, ['k%04d' % i, 'value%d' % i]) for i in range(2000))
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == expected
	t.close()
	u = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False, rewrite_on_exit=False)
	assert {k: list(v) for k, v in u.items()} == expected
	u['z'] = ['z', '9']  # and the store still appends
	u.close()
	assert TSVZ.readTabularFile(p, header='id\tv')['z'] == ['z', '9']


@pytest.mark.parametrize('modes', ['wb', 'ab', 'a'])  # ('w' text was never supported: it hands out a binary file)
@pytest.mark.parametrize('suffix', _OVERWRITE_SUFFIXES)
def test_get_file_obj_gives_a_file_that_release_file_obj_closes_and_unlocks(tmp_path, suffix, modes):
	# 'wb' and a plain .tsv are as before: the bytes (or text) written are in the file once released.
	p = str(tmp_path / ('g' + _suffix_or_skip(suffix)))
	t = _stopped(p, header='id\tv')
	t.commitAppendToFile()
	f = t.get_file_obj(modes)
	line = 'a\t1\n'
	f.write(line.encode() if 'b' in modes else line)
	t.release_file_obj(f)
	assert not t.writeLock.locked()
	assert f.closed and (f._tsvzRaw or f).closed  # (the file handed out, and the locked file under a codec's writer)
	body = _text(p)
	assert body.endswith(b'a\t1\n') and (body == b'a\t1\n') == ('w' in modes)
	t.close()



# --- 5.4: a compressed legacy file is read member by member, each member used once its check passes -------------

_MEMBER_SUFFIXES = ALL_SUFFIXES[1:]
#: Seeds of _cutThenGood whose cut member main's codec readers (GzipFile, LZMAFile) decoded into a garbage value.
_GARBAGE_SEEDS = {'tsv.gz': 17, 'tsv.xz': 34}


def _member(suffix, data):
	return TSVZ._compressBytes(suffix.rpartition('.')[2], data)


def _cutMember(suffix, seed):
	"""``(rows, cut)``: random rows and their member cut short at a random length, as a writer killed mid-append
	leaves it."""
	rng = random.Random(seed)
	rows = b''.join(b'c%d\t%x\n' % (i, rng.getrandbits(32)) for i in range(rng.randint(5, 400)))
	whole = _member(suffix, rows)
	return rows, whole[:rng.randint(12, len(whole) - 1)]


def _read_quiet(p, capsys, **kwargs):
	kwargs.setdefault('header', 'key\tval')
	data = TSVZ.readTabularFile(p, **kwargs)
	return dict((k, list(v)) for k, v in data.items()), _tsvz_warnings(capsys)


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_cut_member_followed_by_a_good_one_is_left_out_whole_and_the_good_one_read(tmp_path, capsys, suffix):
	# Main decoded the cut member's bytes on into the next member's (GzipFile, LZMAFile): for these seeds the cut
	# line ended in a garbage value, and reading stopped there, so the good member after it was never read.
	_, cut = _cutMember(suffix, _GARBAGE_SEEDS.get(suffix, 0))
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + cut + _member(suffix, b'z\t9\n'))
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'z': ['z', '9']}
	assert len(warnings) == 1 and 'compressed stream is damaged' in warnings[0] and 'cut short' in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_cut_last_member_is_left_out_whole(tmp_path, capsys, suffix):
	# The usual killed append: its member is the last. Main used the whole lines it decoded before the end.
	rows, cut = _cutMember(suffix, 5)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + _member(suffix, b'k1\tv1\n') + cut)
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'k1': ['k1', 'v1']}
	assert len(warnings) == 1 and 'cut short' in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_cut_first_member_stops_the_read(tmp_path, capsys, suffix):
	# A whole rewrite killed part way leaves its first member cut short and then the old file's bytes: they are not
	# read (old rows, deleted keys), so a cut first member stops the read, as a codec's reader does.
	_, cut = _cutMember(suffix, 7)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, cut + _member(suffix, b'k1\tv1\n') + _member(suffix, b'k2\tv2\n'))
	data, warnings = _read_quiet(p, capsys, header='')
	assert data == {}
	assert len(warnings) == 1 and 'first member' in warnings[0] and 'stopped' in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_several_cut_members_are_each_left_out(tmp_path, capsys, suffix):
	parts = [_member(suffix, b'key\tval\nk0\tv0\n')]
	for i in range(4):
		parts.append(_cutMember(suffix, 10 + i)[1])
		parts.append(_member(suffix, b'g%d\tv%d\n' % (i, i)))
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, b''.join(parts))
	data, warnings = _read_quiet(p, capsys)
	assert data == dict([('k0', ['k0', 'v0'])] + [('g%d' % i, ['g%d' % i, 'v%d' % i]) for i in range(4)])
	assert len(warnings) == 1 and warnings[0].count('cut short') == 4, warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_file_that_is_one_big_member_reads_whole(tmp_path, capsys, suffix):
	# As another tool writes it (gzip, xz, zstd on the whole file): one member of several MiB.
	rows = b''.join(b'r%d\t%d\n' % (i, i * 7) for i in range(300000))
	p = str(tmp_path / ('g.' + suffix))
	module = TSVZ._codecModule(suffix.rpartition('.')[2])
	_touch(p, module.compress(b'key\tval\n' + rows))
	data, warnings = _read_quiet(p, capsys)
	assert len(data) == 300000 and data['r299999'] == ['r299999', str(299999 * 7)] and not warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_empty_members_read_as_nothing(tmp_path, capsys, suffix):
	empty = _member(suffix, b'')
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, empty + _member(suffix, b'key\tval\nk0\tv0\n') + empty + empty + _member(suffix, b'k1\tv1\n') + empty)
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'k1': ['k1', 'v1']} and not warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_plain_text_named_compressed_reads_no_row_with_a_warning(tmp_path, capsys, suffix):
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, b'key\tval\nk0\tv0\n')
	data, warnings = _read_quiet(p, capsys)
	assert data == {} and len(warnings) == 1 and 'compressed stream is damaged' in warnings[0], warnings


def _flip(data, at):
	return data[:at] + bytes([data[at] ^ 0xff]) + data[at + 1:]


def test_members_a_gzip_member_whose_crc_fails_is_not_used(tmp_path, capsys):
	# Its length is intact, so it decodes to its end; main used its rows, then stopped at the CRC error.
	bad = _flip(_member('tsv.gz', b'b1\tx\nb2\ty\n'), -6)  # in the CRC-32 of the trailer
	p = str(tmp_path / 'g.tsv.gz')
	_touch(p, _member('tsv.gz', b'key\tval\nk0\tv0\n') + bad + _member('tsv.gz', b'z\t9\n'))
	data, warnings = _read_quiet(p, capsys)
	# Not a member cut short: reading stops there, as before (it may be the old bytes a whole rewrite cut short left).
	assert data == {'k0': ['k0', 'v0']}
	assert len(warnings) == 1 and 'do not decode' in warnings[0] and 'stopped' in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_member_with_a_corrupt_byte_gives_none_of_its_rows(tmp_path, capsys, suffix):
	rng = random.Random(1)
	rows = b''.join(b'b%d\t%x\n' % (i, rng.getrandbits(32)) for i in range(2000))
	whole = _member(suffix, rows)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + _flip(whole, len(whole) // 2))
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0']} and len(warnings) == 1, (len(data), warnings)


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_trailing_garbage_is_reported_and_the_members_before_it_read(tmp_path, capsys, suffix):
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + _member(suffix, b'k1\tv1\n') + b'not a member\n')
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'k1': ['k1', 'v1']}
	assert len(warnings) == 1 and 'do not decode' in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_reading_stops_at_the_old_bytes_a_cut_whole_rewrite_left(tmp_path, capsys, suffix):
	# A rewrite writes over the file from offset 0; one killed part way leaves its new members, then the old bytes
	# from the middle of an old member on, then old members, which hold rows as they were. Those are not read: the
	# damaged bytes are not a member cut short, so reading stops there, as before.
	old = _member(suffix, b'key\tval\n' + b''.join(b'k%d\told\n' % i for i in range(3000))) + _member(suffix, b'gone\tback\n')
	new = _member(suffix, b'key\tval\nk0\tnew\n')
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, new + old[len(new) + 40:])
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'new']} and len(warnings) == 1 and 'stopped' in warnings[0], (data, warnings)


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_tsvzed_reads_past_a_cut_member_and_its_next_write_makes_the_file_again(tmp_path, capsys, suffix):
	_, cut = _cutMember(suffix, _GARBAGE_SEEDS.get(suffix, 0))
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + cut + _member(suffix, b'z\t9\n'))
	t = _stopped(p)
	assert dict(t) == {'k0': ['k0', 'v0'], 'z': ['z', '9']}
	t['k2'] = ['k2', 'v2']
	t.commitAppendToFile()
	t.close()
	capsys.readouterr()
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'z': ['z', '9'], 'k2': ['k2', 'v2']} and not warnings, warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_scrub_keeps_the_rows_after_a_cut_member(tmp_path, capsys, suffix):
	# Main read up to the cut member only and wrote that, losing the good members after it.
	_, cut = _cutMember(suffix, 3)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'key\tval\nk0\tv0\n') + cut + _member(suffix, b'z\t9\n'))
	assert dict(TSVZ.scrubTabularFile(p, header='key\tval')) == {'k0': ['k0', 'v0'], 'z': ['z', '9']}
	capsys.readouterr()
	assert _read_quiet(p, capsys) == ({'k0': ['k0', 'v0'], 'z': ['z', '9']}, [])


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_open_file_as_compressed_reads_checked_members_in_text_and_binary(tmp_path, suffix):
	_, cut = _cutMember(suffix, 4)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'a\t1\n') + cut + _member(suffix, b'b\t2\n'))
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.readline() == b'a\t1\n' and f.tell() == 4
		assert f.readline() == b'b\t2\n'
		with pytest.raises(Exception) as caught:
			f.readline()
		assert 'cut short' in str(caught.value)
		f.seek(2)
		assert f.read(2) == b'1\n'
	with TSVZ.openFileAsCompressed(p, 'r') as f:
		assert f.readline() == 'a\t1\n' and f.readline() == 'b\t2\n'



def _rewriteCut(suffix, rng, keys, appends, member=None):
	"""A store compacted into big members, then one-row appends (keys s<j> = old, and d<j> = old, deleted before
	the rewrite), and a whole rewrite of it (k and s keys = new) killed part way: its bytes up to a random X, then
	the old file's from X. ``member``: X inside that member of the rewrite (0 the first). Returns the bytes, or
	None when the rewrite is not shorter than the old file."""
	codec = suffix.rpartition('.')[2]
	old = _member(suffix, b'key\tval\n' + b''.join(b'k%d\told\n' % i for i in range(keys)))
	old += b''.join(_member(suffix, (b'd%d\told\n' if rng.random() < 0.2 else b's%d\told\n') % j) for j in range(appends))
	text = b'key\tval\n' + b''.join(b'k%d\tnew\n' % i for i in range(keys)) + b''.join(b's%d\tnew\n' % j for j in range(appends))
	new = TSVZ._compressBytes(codec, text)
	if len(new) >= len(old):
		return None
	starts = [0]
	while True:
		at = TSVZ._nextMemberStart(io.BytesIO(new), codec, starts[-1] + 1)
		if at is None:
			break
		starts.append(at)
	member = member or 0
	low, high = starts[member] + 20, (starts[member + 1] if member + 1 < len(starts) else len(new)) - 1
	at = rng.randint(low, high)
	if new[:at] == old[:at]:
		return None  # (cut inside the bytes the two begin with: the file is the old one, as it should read)
	return new[:at] + old[at:]


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_one_member_rewrite_killed_part_way_reads_no_old_row(tmp_path, capsys, suffix):
	# 5.4's first build took the cut first member for a killed append and read the old members after it: deleted
	# keys came back and old values won (gz 83 of 150 random cuts, bz2 124, xz 28, zst 148).
	rng = random.Random(1234)
	p = str(tmp_path / ('g.' + suffix))
	tried = 0
	while tried < 25:
		data = _rewriteCut(suffix, rng, rng.randint(200, 2000), rng.randint(200, 3000))
		if data is None:
			continue
		tried += 1
		_touch(p, data)
		read, warnings = _read_quiet(p, capsys, header='')
		assert read == {} and len(warnings) == 1 and 'first member' in warnings[0], (tried, len(read), warnings)


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_multi_member_rewrite_killed_in_its_first_member_reads_no_old_row(tmp_path, capsys, suffix):
	rng = random.Random(77)
	p = str(tmp_path / ('g.' + suffix))
	for _ in range(3):
		data = _rewriteCut(suffix, rng, 160000, 3000, member=0)
		_touch(p, data)
		read, warnings = _read_quiet(p, capsys, header='')
		assert read == {} and len(warnings) == 1 and 'first member' in warnings[0], (len(read), warnings)


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_multi_member_rewrite_killed_in_a_later_member_reads_its_complete_members(tmp_path, capsys, suffix):
	# A known limitation (docs/limitations.md): the old members after the cut one can then be read too.
	rng = random.Random(78)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _rewriteCut(suffix, rng, 160000, 3000, member=1))
	read, warnings = _read_quiet(p, capsys, header='')
	new = [k for k, v in read.items() if v[1] == 'new']
	assert new == ['k%d' % i for i in range(len(new))] and len(new) > 50000 and len(warnings) == 1, (len(new), warnings)


def test_members_gzip_magic_bytes_inside_a_cut_member_do_not_stop_the_read(tmp_path, capsys):
	# The cut member's own bytes hold 1F 8B 08 (stored here: level 0), and what begins there does not decode: 5.4's
	# first build stopped reading there, losing every member after it (4 of 300 cut 1 MiB members).
	import zlib
	rows = b''.join(b'c%d\tv\n' % i for i in range(200)) + b'x\t\x1f\x8b\x08\xff junk\n' + b''.join(b'e%d\tv\n' % i for i in range(200))
	packer = zlib.compressobj(0, zlib.DEFLATED, 31)
	whole = packer.compress(rows) + packer.flush()
	inside = whole.find(b'\x1f\x8b\x08', 1)
	assert inside > 0
	cut = whole[:inside + 200]
	p = str(tmp_path / 'g.tsv.gz')
	_touch(p, _member('tsv.gz', b'key\tval\nk0\tv0\n') + cut + _member('tsv.gz', b'z\t9\n'))
	data, warnings = _read_quiet(p, capsys)
	assert data == {'k0': ['k0', 'v0'], 'z': ['z', '9']} and len(warnings) == 1 and 'stopped' not in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_the_first_line_of_a_one_member_file_is_read_without_holding_the_member(tmp_path, suffix):
	# An append's header check decoded and held the whole member of a file another tool compressed whole (200 MiB
	# of text: 427 MiB, where 5.2 needed 37 MiB).
	import tracemalloc
	p = str(tmp_path / ('g.' + suffix))
	text = b'key\tval\n' + b''.join(b'r%09d\t%012d\n' % (i, i * 7) for i in range(1500000))
	_touch(p, TSVZ._codecModule(suffix.rpartition('.')[2]).compress(text))
	del text
	tracemalloc.start()
	try:
		TSVZ.appendTabularFile(p, ['zz', '1'], header='key\tval')
		peak = tracemalloc.get_traced_memory()[1]
	finally:
		tracemalloc.stop()
	assert peak < 16 << 20, peak  # (the text is 34 MiB)
	assert TSVZ.readTabularFile(p, header='key\tval')['zz'] == ['zz', '1']


def test_members_a_header_check_of_a_file_whose_first_member_is_cut_raises_and_writes_nothing(tmp_path):
	# Its line 1 is not used unchecked (5.2's GzipFile handed a member cut in its trailer over, then appended).
	first = _member('tsv.gz', b'key\tval\nk0\tv0\n')
	data = first[:-5] + _member('tsv.gz', b'z1\t9\n')
	p = str(tmp_path / 'g.tsv.gz')
	_touch(p, data)
	with pytest.raises(Exception) as caught:
		TSVZ.appendTabularFile(p, ['n', '1'], header='key\tval')
	assert 'first member' in str(caught.value) and _bytes(p) == data


def test_members_xz_stream_padding_is_not_damage(tmp_path, capsys):
	p = str(tmp_path / 'g.tsv.xz')
	_touch(p, _member('tsv.xz', b'key\tval\nk0\tv0\n') + b'\0' * 8 + _member('tsv.xz', b'k1\tv1\n') + b'\0' * 4)
	assert _read_quiet(p, capsys) == ({'k0': ['k0', 'v0'], 'k1': ['k1', 'v1']}, [])


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_compressed_reader_seeks_from_the_end_and_read_of_the_rest_raises_when_called_again(tmp_path, suffix):
	_, cut = _cutMember(suffix, 4)
	p = str(tmp_path / ('g.' + suffix))
	_touch(p, _member(suffix, b'a\t1\n') + cut + _member(suffix, b'b\t2\n'))
	with TSVZ.openFileAsCompressed(p, 'rb') as f:
		assert f.seek(0, io.SEEK_END) == 8 and f.seek(-2, io.SEEK_END) == 6 and f.read(2) == b'2\n'
		f.seek(0)
		assert f.read() == b'a\t1\nb\t2\n'
		with pytest.raises(Exception):
			f.read()



@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_two_cut_members_in_a_row_then_a_good_one(tmp_path, capsys, suffix):
	# Two killed appends in a row: 5.4's second build decoded the second cut member as the run of the first, which
	# failed, so the read stopped and the good append after them was lost (gz 95 of 100).
	rng = random.Random(3)
	p = str(tmp_path / ('g.' + suffix))
	for trial in range(20):
		parts = [_member(suffix, b'key\tval\nk0\tv0\n')]
		for _ in range(2):
			whole = _member(suffix, b''.join(b'c%d\t%x\n' % (i, rng.getrandbits(32)) for i in range(rng.randint(5, 400))))
			parts.append(whole[:rng.randint(12, len(whole) - 1)])
		_touch(p, b''.join(parts) + _member(suffix, b'z\t9\n'))
		data, warnings = _read_quiet(p, capsys)
		assert data == {'k0': ['k0', 'v0'], 'z': ['z', '9']}, (trial, len(data), warnings)
		assert len(warnings) == 1 and warnings[0].count('cut short') == 2 and 'stopped' not in warnings[0], warnings


@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_a_cut_last_member_after_a_cut_one_is_noted(tmp_path, capsys, suffix):
	rng = random.Random(5)
	p = str(tmp_path / ('g.' + suffix))
	for trial in range(10):
		parts = [_member(suffix, b'key\tval\nk0\tv0\n')]
		for _ in range(2):
			whole = _member(suffix, b''.join(b'c%d\t%x\n' % (i, rng.getrandbits(32)) for i in range(rng.randint(5, 400))))
			parts.append(whole[:rng.randint(12, len(whole) - 1)])
		_touch(p, b''.join(parts))
		data, warnings = _read_quiet(p, capsys)
		assert data == {'k0': ['k0', 'v0']} and len(warnings) == 1 and warnings[0].count('cut short') == 2, (trial, warnings)


def test_members_an_append_to_a_file_whose_first_member_is_cut_says_what_fixes_it(tmp_path):
	data = _member('tsv.gz', b'key\tval\nk0\tv0\n')[:-5] + _member('tsv.gz', b'z1\t9\n')
	p = str(tmp_path / 'g.tsv.gz')
	_touch(p, data)
	with pytest.raises(Exception) as caught:
		TSVZ.appendTabularFile(p, ['n', '1'], header='key\tval')
	assert 'scrub' in str(caught.value) and _bytes(p) == data



@pytest.mark.parametrize('how', ['read_last_valid_line', 'readTabularFile', 'scrubTabularFile'])
@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_the_last_valid_line_reads_past_a_cut_later_member(tmp_path, capsys, suffix, how):
	# The forward last-line read raised the end-of-text damage (_DamagedStream) instead of returning the last row.
	_, cut = _cutMember(suffix, 0)
	p = str(tmp_path / ('g.' + suffix))
	data = _member(suffix, b'key\tval\nk0\tv0\n') + cut + _member(suffix, b'z\t9\n')
	_touch(p, data)
	if how == 'read_last_valid_line':
		last = TSVZ.read_last_valid_line(p, {}, -1)
	else:
		last = getattr(TSVZ, how)(p, header='key\tval', lastLineOnly=True)
	assert last == ['z', '9'] and _bytes(p) == data
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'cut short' in warnings[0], warnings


@pytest.mark.parametrize('how', ['read_last_valid_line', 'readTabularFile', 'scrubTabularFile'])
@pytest.mark.parametrize('suffix', _MEMBER_SUFFIXES)
def test_members_the_last_valid_line_before_bytes_that_do_not_decode(tmp_path, capsys, suffix, how):
	p = str(tmp_path / ('g.' + suffix))
	data = _member(suffix, b'key\tval\nk0\tv0\n') + _member(suffix, b'k1\tv1\n') + b'not a member\n'
	_touch(p, data)
	if how == 'read_last_valid_line':
		last = TSVZ.read_last_valid_line(p, {}, -1)
	else:
		last = getattr(TSVZ, how)(p, header='key\tval', lastLineOnly=True)
	assert last == ['k1', 'v1'] and _bytes(p) == data
	warnings = _tsvz_warnings(capsys)
	assert len(warnings) == 1 and 'do not decode' in warnings[0], warnings


if __name__ == '__main__':
	sys.exit(pytest.main([__file__] + sys.argv[1:]))


# --- 5.5: a legacy row is its own cells (R1) ---
@pytest.mark.parametrize('cells, width, fitted', [
	(['a'], 3, ['a', '', '']),                      # padded
	(['a', '1'], 2, ['a', '1']),
	(['a', '1', '2'], 2, ['a', '1', '2']),          # wider: kept whole
	(['a', '1', '', ''], 2, ['a', '1']),            # only the empty cells past the width go
	(['a', '', '7'], 2, ['a', '', '7']),            # never a non-empty cell
	(['a', '1', '', '2', ''], 2, ['a', '1', '', '2']),
	(['a', '', ''], 2, ['a', '']),
	(['a', '1', '2'], 0, ['a', '1', '2']),          # no width: as it is
	(['a', '1', ''], -1, ['a', '1', '']),
])
def test_fit_row(cells, width, fitted):
	assert TSVZ._fitRow(cells, width) == fitted
	assert TSVZ._fitRow(tuple(cells), width) == fitted  # (a list, whatever it is given)


def test_a_wide_legacy_row_is_read_whole(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\t2\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False) == {'a': ['a', '1', '2']}
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True, defaults=['', 'D']) == {'a': ['a', '1', '2']}
	assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1', '2']}  # (strict takes it too)
	_touch(p, b'id\tv\tw\na\t1\n')
	assert TSVZ.readTabularFile(p, header='id\tv\tw', strict=True) == {}  # strict drops only a narrower row
	_touch(p, b'id\tv\na\t1\t2\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False, correctColumnNum=2) == {'a': ['a', '1', '2']}
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False, lastLineOnly=True) == ['a', '1', '2']
	assert TSVZ.read_last_valid_line(p, {}, 2) == ['a', '1', '2']
	_touch(p, b'id\tv\na\t\t7\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False) == {'a': ['a', '', '7']}  # a live key, not a deletion
	_touch(p, b'a\t1\t\t\n')
	assert TSVZ.readTabularFile(p, strict=False, correctColumnNum=2) == {'a': ['a', '1']}


def test_a_shorter_defaults_line_keeps_the_defaults_before_it_for_the_cells_it_lacks(tmp_path):
	p = str(tmp_path / 'd.tsv')
	# W 2; the first defaults line is wider (kept whole), the second one shorter than it: its third cell is Y
	_touch(p, b'id\tv\n#_defaults_#\tX\tY\n#_defaults_#\tZ\na\t\t\tq\n')
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False) == {'a': ['a', 'Z', 'Y', 'q']}


def test_cli_and_handler_read_a_wide_legacy_row_whole(tmp_path):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'id\tv\na\t1\t2\n')
	assert _run('read', p, '--x-header', 'id\tv') == (0, 'a\t1\t2\n', '')
	assert _run('get', p, 'a', '--x-header', 'id\tv') == (0, 'a\t1\t2\n', '')
	store = TSVZ._ServeStore(p, header='id\tv')
	try:
		assert store.get(['a'], None) == ([['a', '1', '2']], False)
	finally:
		store.close()


def test_legacy_writes_pad_and_never_cut(tmp_path):
	p = str(tmp_path / 'a.tsv')
	_touch(p, b'id\tv\n')
	TSVZ.appendTabularFile(p, ['a', '1', '2'], header='id\tv')
	TSVZ.appendTabularFile(p, ['b', '1', '', ''], header='id\tv')
	assert open(p, 'rb').read() == b'id\tv\na\t1\t2\nb\t1\n'
	p2 = str(tmp_path / 's.tsv')
	_touch(p2, b'id\tv\n')
	assert _run('set', p2, 'a', '1', '2', '--x-header', 'id\tv')[0] == 0
	assert open(p2, 'rb').read() == b'id\tv\na\t1\t2\n'


def test_tsvzed_keeps_a_wide_row_and_strict_refuses_it(tmp_path):
	p = str(tmp_path / 't.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, rewrite_on_exit=False)
	t['a'] = ['a', 1, 2]
	assert t['a'] == ['a', '1', '2']
	t.close()
	assert open(p, 'rb').read() == b'id\tv\na\t1\t2\n'
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, rewrite_on_exit=False)
	assert dict(t) == {'a': ['a', '1', '2']}
	t.close()
	lite = TSVZ.TSVZedLite(p, header='id\tv', strict=False)
	lite['b'] = ['b', '1', '2']
	assert lite['b'] == ['b', '1', '2']
	lite.close()
	assert open(p, 'rb').read() == b'id\tv\na\t1\t2\nb\t1\t2\n'


@pytest.mark.parametrize('kind', ['tsvzed', 'lite'])
def test_strict_legacy_stores_keep_wider_rows_and_drop_empty_cells_past_the_width(tmp_path, capsys, kind):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\nz\t9\n')
	if kind == 'tsvzed':
		t = TSVZ.TSVZed(p, header='id\tv', strict=True, rewrite_on_load=False, rewrite_on_exit=False)
	else:
		t = TSVZ.TSVZedLite(p, header='id\tv', strict=True, correctColumnNum=2)  # (a legacy TSVZedLite reads no width)
	t['a'] = ['a', '1', '']
	assert t['a'] == ['a', '1']
	t['b'] = ['b', '1', '2']  # (5.5: strict refuses only a narrower row; a wider one is kept whole)
	t['c'] = ['c', '1', '', '2']
	assert t['b'] == ['b', '1', '2'] and t['c'] == ['c', '1', '', '2']
	t['n'] = ['n']  # (a lone key: a delete)
	assert 'does not have the correct number of columns' not in ''.join(capsys.readouterr())
	t.close()
	assert open(p, 'rb').read() == b'id\tv\nz\t9\na\t1\nb\t1\t2\nc\t1\t\t2\n'


# --- 5.5: TSVZed loads (L, R6, Q-D5) ---
def _quiet_tsvzed(p, **kwargs):
	kwargs.setdefault('rewrite_on_load', False)
	kwargs.setdefault('rewrite_on_exit', False)
	kwargs.setdefault('monitor_external_changes', False)
	return TSVZ.TSVZed(p, **kwargs)


@pytest.mark.parametrize('text', [b'a\nb\nc\n', b'a\nb\nc\nb\t\n'])
def test_tsvzed_reads_a_one_column_files_lone_keys_as_rows(tmp_path, text):
	p = str(tmp_path / 'one.tsv')
	_touch(p, text)
	t = _quiet_tsvzed(p)
	try:
		assert dict(t) == dict(TSVZ.readTabularFile(p, strict=False))
		assert list(t) == ['a', 'b', 'c'] and t['a'] == ['a']
		assert t['b'] == (['b', ''] if text.endswith(b'b\t\n') else ['b'])  # (W 1: `b\t` is a row)
	finally:
		t.close()


@pytest.mark.parametrize('defaults', [None, ['#_defaults_#', 'Y']])
def test_tsvzed_and_readTabularFile_agree_on_a_one_column_file_with_a_defaults_line(tmp_path, defaults):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\n#_defaults_#\tX\nb\t\n')
	kwargs = {} if defaults is None else {'defaults': defaults}
	t = _quiet_tsvzed(p, **kwargs)
	try:
		read = TSVZ.readTabularFile(p, strict=False, **kwargs)
		assert dict(t) == {k: [c.rstrip() for c in v] for k, v in read.items()}
	finally:
		t.close()


def test_tsvzed_fills_a_whitespace_only_cell_with_the_defaults_as_5_4(tmp_path):
	# A read right-strips every cell, so a cell of spaces is empty as read (`k\t  ` is a deletion); a cell that is
	# whitespace once unescaped (`<LF>`) is not, and TSVZed's own right-strip empties it: it takes the default (5.4).
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\n#_defaults_#\tNA\nk\t<LF>\n')
	t = _quiet_tsvzed(p, header='id\tv')
	try:
		assert dict(t) == {'k': ['k', 'NA']}
		t.reload()
		assert dict(t) == {'k': ['k', 'NA']}
	finally:
		t.close()
	_touch(p, b'id\tv\nk\t<LF>\n')
	t = _quiet_tsvzed(p, header='id\tv')
	try:
		assert dict(t) == {'k': ['k', '']}  # no defaults in effect: as 5.4
	finally:
		t.close()


def test_tsvzed_follows_an_appended_whitespace_only_cell_with_the_defaults(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\n#_defaults_#\tNA\nj\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, rewrite_on_exit=False, append_check_delay=0.01)
	try:
		with open(p, 'ab') as f:
			f.write(b'k\t<LF>\n')  # another process appends
		assert _wait_for(lambda: 'k' in t)
		assert t['k'] == ['k', 'NA']
	finally:
		t.close()


@pytest.mark.parametrize('how', ['close', 'hardMapToFile'])
def test_tsvzed_memory_dump_writes_a_whitespace_cell_filled_with_the_defaults_never_a_deletion(tmp_path, how):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\n#_defaults_#\tNA\nk\t<LF>\nj\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01)
	os.remove(p)  # memory is written: the dump
	if how == 'close':
		t['z'] = ['z', '1']  # (a commit makes the file again)
		t.close()
	else:
		t.hardMapToFile()
		t.close()
	assert b'k\tNA\n' in _bytes(p) and b'k\t\n' not in _bytes(p)
	t = _quiet_tsvzed(p, header='id\tv')
	try:
		assert t['k'] == ['k', 'NA']
	finally:
		t.close()


def test_a_whole_reload_starts_from_the_defaults_the_program_gave(tmp_path):
	p = str(tmp_path / 'd.tsv')
	text = b'#_defaults_#\na\tX\nb\n'
	_touch(p, text)
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], rewrite_on_load=False, rewrite_on_exit=False,
					monitor_external_changes=False)
	try:
		assert dict(t) == {'a': ['a', 'X']}
		time.sleep(0.05)
		_touch(p, b'#c\n' + text)  # another process rewrites it, a comment line inserted (not an append)
		t.checkExternalChanges()
		t._call(t._syncFile)
		assert dict(t) == {'a': ['a', 'X']}
		t.reload()
		assert dict(t) == {'a': ['a', 'X']}
		t.setDefaults(['#_defaults_#', 'Q'])
		_touch(p, b'a\tX\nb\t\t1\n')
		t.reload()
		assert dict(t) == {'a': ['a', 'X'], 'b': ['b', 'Q', '1']}  # read with the defaults it gave last
	finally:
		t.close()


def test_tsvzed_column_count_after_a_load_is_the_one_the_read_took(tmp_path):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'a\t1\na\t\nb\t1\t2\n')
	t = _quiet_tsvzed(p)
	try:
		assert t.correctColumnNum == 2 and t['b'] == ['b', '1', '2']  # 5.4: 3, the first row's length
	finally:
		t.close()
	t = _quiet_tsvzed(p, strict=True)
	try:
		t['c'] = ['c', '1']
		assert t['c'] == ['c', '1']
	finally:
		t.close()


@pytest.mark.parametrize('text, row', [(b'id\tv\na\t1\t2\nb\t1\nb\t\n', ['a', '1', '2']),
									   (b'id\tv\na\t\t7\nb\t1\nb\t\n', ['a', '', '7'])])
def test_tsvzed_open_keeps_a_wide_row_whole_in_memory(tmp_path, text, row):
	p = str(tmp_path / 'e7.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.01)
	try:
		assert dict(t) == {'a': row}
	finally:
		t.close()


# --- 5.5: the compaction (_legacyLineKind, _legacyCompact) ---
def _kind_corpus():
	lines = ['', '# c', '#c\t1', '\r']
	for key in ('a', '#_defaults_#'):
		for n in range(4):
			for values in __import__('itertools').product(['1', 'X', ''], repeat=n):
				lines.append('\t'.join((key,) + values))
	lines += [line + '\r' for line in lines if line]
	return lines


def test_legacy_line_kind_agrees_with_processLine():
	"""_legacyLineKind classifies a line as _processLine reads it; the guard against the two drifting apart. (The reader
	is given the line with its newline, which keeps the trailing NULs of a .nsv line; the compaction works on lines without
	it.)"""
	D = TSVZ.DEFAULTS_INDICATOR_KEY
	for delimiter in ('\t', '\x00'):
		for text in _kind_corpus():
			text = text.replace('\t', delimiter)
			for nul in (('', delimiter) if delimiter == '\x00' else ('',)):
				line = text + nul
				for width in (1, 2, 3):
					for strictActive in (False, True):
						kind, key, n, takes = TSVZ._legacyLineKind(line, width, strictActive, delimiter)
						seeded = {'a': ['a', 'old']}
						results = {}
						for strict in (False, True):
							taskDic = dict(seeded)
							defaults = [D, 'Z'] if strictActive else [D]
							reporter = TSVZ._Reporter('x', None)
							TSVZ._processLine(line + '\n', taskDic, width, strict=strict, delimiter=delimiter,
											  defaults=defaults, reporter=reporter)
							results[strict] = (taskDic, defaults, reporter.has('strict-drop'))
						where = (line, width, strictActive)
						taskDic, defaults, _ = results[False]
						if kind == 'skip':
							assert taskDic == seeded and defaults == ([D, 'Z'] if strictActive else [D]), where
							continue
						if kind == 'reset':
							if width == 1:  # (at width 1 the reader stores the row '#_defaults_#'; kept anyway)
								assert D in taskDic, where
							else:
								assert defaults == [D], where
						elif kind == 'delete':
							assert key == 'a' and 'a' not in taskDic, where
						elif kind == 'row':
							assert taskDic.get(key) is not None and taskDic.get(key) != ['a', 'old'], where
						else:
							assert defaults[0] == D and any(defaults[1:]) and key == D, where  # (a loose read applies it)
						taskDic, defaults, dropped = results[True]
						assert dropped == (not takes), where
						if kind == 'row':
							assert (taskDic.get(key) != seeded.get(key)) == takes, where


def _compact(raw, header='', defaults=None, delimiter='\t', passes=None):
	hdr = TSVZ._formatHeader(header, delimiter=delimiter) if header else []
	consumed = bool(hdr)
	dflt = list(defaults) if defaults else []
	matched = consumed and bool(raw) and TSVZ._headerMatches(hdr, raw[0].decode('utf8', errors='replace'), delimiter)
	width = len(hdr) if matched else len(dflt) if len(dflt) > 1 else -1
	if passes is None:
		return TSVZ._legacyCompact(raw, width, consumed, dflt, delimiter, 'utf8', matched)
	for _ in range(10):
		out = TSVZ._legacyCompactOnce(raw, width, consumed, dflt, delimiter, 'utf8', matched)[0]
		if out == raw:
			return out
		passes.append(1)
		raw = out
	raise AssertionError('no fixed point in 10 passes')


def _lines(data):
	raw = data.split(b'\n')
	if raw and raw[-1] == b'':
		raw.pop()
	return raw


def _views(mod, path, header, defaults, strict, tsvzed):
	out = []
	kwargs = dict(header=header, strict=strict)
	if defaults is not None:
		kwargs['defaults'] = list(defaults)
	for s in ((False, True) if not strict else (True, False)):
		kwargs['strict'] = s
		try:
			with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
				out.append(('ok', list(mod.readTabularFile(path, **kwargs).items())))
		except Exception as e:
			out.append(('raise', type(e).__name__))
	if tsvzed:
		kwargs['strict'] = strict
		try:
			with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
				t = mod.TSVZed(path, rewrite_on_load=False, rewrite_on_exit=False, monitor_external_changes=False,
							   **kwargs)
				out.append(('ok', list(t.items())))
				t.close()
		except Exception as e:
			out.append(('raise', type(e).__name__))
	return out


D_ = '#_defaults_#'
COMPACT_EXAMPLES = [
	# (text, header, defaults, strict, delimiter, expected)
	('id\tv\na\t\t7\n', 'id\tv', None, False, '\t', 'id\tv\na\t\t7\n'),                     # E1
	('id\tv\na\t1\na\t2\nb\t3\n', 'id\tv', None, False, '\t', 'id\tv\na\t2\nb\t3\n'),
	('id\tv\n# c\na\t1\n', 'id\tv', None, False, '\t', 'id\tv\na\t1\n'),
	('id\tv\na\t1\na\t\n', 'id\tv', None, False, '\t', 'id\tv\n'),
	('a\t1\na\t\nb\t2\nb\t\n', '', None, False, '\t', 'a\t1\na\t\n'),                     # line 1 and its deletion stay
	('\na\t1\na\t\nb\t2\n', '', None, False, '\t', '\na\t\nb\t2\n'),                      # the protected line, emptied
	('\na\x001\na\x00\x00\nb\x002\n', '', None, False, '\x00', '\na\x001\na\x00\x00\nb\x002\n'),  # .nsv: both kept
	('a\nb\nc\nb\t\n', '', None, False, '\t', 'a\nb\nc\nb\t\n'),                          # W 1 (E9)
	('#_defaults_#\tX\na\t1\tX\nb\t2\n', '', None, True, '\t', '#_defaults_#\tX\na\t1\tX\nb\t2\n'),  # S3
	('id\tv\tw\na\t\t1\n#_defaults_#\tX\n', 'id\tv\tw', None, False, '\t', 'id\tv\tw\na\t\t1\n#_defaults_#\tX\n'),  # T1
	('id\tv\tw\na\t1\t\n#_defaults_#\tX\na\t2\t\n', 'id\tv\tw', None, False, '\t',
	 'id\tv\tw\na\t1\t\n#_defaults_#\tX\na\t2\t\n'),                                       # a defaults line between
	('id\tv\na\t1\na\t1\t2\na\t3\n', 'id\tv', None, True, '\t', 'id\tv\na\t3\n'),
	('id\tv\na\t1\na\t1\t2\n', 'id\tv', None, False, '\t', 'id\tv\na\t1\na\t1\t2\n'),    # strict's value and loose's
	('b\t2\nc\t\t\t2\n', '', None, False, '\t', 'b\t2\nc\t\t\t2\n'),                      # E2
	('a\t\t\t1\n', '', [D_, ''], False, '\t', 'a\t\t\t1\n'),                              # E3
	('a\t1\t2\t3\n', '', [D_, 'D'], False, '\t', 'a\t1\t2\t3\n'),                         # E4
	('#_defaults_#\tX\tY\tZ\na\t\n', '', [D_, 'D'], False, '\t', '#_defaults_#\tX\tY\tZ\n'),  # E5
	('id\tv\na\t1\t2\n', 'id\tv', None, False, '\t', 'id\tv\na\t1\t2\n'),                 # E6, C3/C4
	('id\tv\na\t1\t2\nb\t1\nb\t\n', 'id\tv', None, False, '\t', 'id\tv\na\t1\t2\n'),      # E7a
	('id\tv\na\t\t7\nb\t1\nb\t\n', 'id\tv', None, False, '\t', 'id\tv\na\t\t7\n'),        # E7b
	('a\t1\nb\t1\t2\n', '', None, False, '\t', 'a\t1\nb\t1\t2\n'),                        # E8
	('#_defaults_#\tX\na\t1\t2\t3\n', '', None, False, '\t', '#_defaults_#\tX\na\t1\t2\t3\n'),  # E10
	('\n#_defaults_#\na\t1\t2\n', '', None, False, '\t', '\n#_defaults_#\na\t1\t2\n'),    # E11
	('id\tv\nb\t\t2\n', 'id\tv', None, True, '\t', 'id\tv\nb\t\t2\n'),                    # S1
	('id\tv\tw\na\t1\nb\t1\t2\t3\n', 'id\tv\tw', None, False, '\t', 'id\tv\tw\na\t1\nb\t1\t2\t3\n'),  # G1t
	# 5.10: a's lines as wide as each other, and each strict reader takes both or neither (here neither: narrower): one line
	('id\tv\tw\na\t1\na\t2\n', 'id\tv\tw', None, False, '\t', 'id\tv\tw\na\t2\n'),
	('id\tv\tw\na\t1\na\t2\t3\na\t4\n', 'id\tv\tw', None, False, '\t', 'id\tv\tw\na\t1\na\t2\t3\na\t4\n'),
	# ... only when the two lines are as wide as each other: a reader at the defaults' three columns takes c's first
	# line alone (the plan reads at one column, where neither strict reader takes either line)
	('\na\nc\tX\tX\tX\t2\nc\t1\n', '', [D_, '', ''], True, '\t', '\na\nc\tX\tX\tX\t2\nc\t1\n'),
	('b\n#_defaults_#\na\tX\t\tX\na\t1\n', '', [D_, 'P', 'Q'], True, '\t', 'b\n#_defaults_#\na\tX\t\tX\na\t1\n'),
]


@pytest.mark.parametrize('text, header, defaults, strict, delimiter, expected', COMPACT_EXAMPLES)
def test_legacy_compact_byte_examples(tmp_path, text, header, defaults, strict, delimiter, expected):
	raw = _lines(text.encode('utf8'))
	out = _compact(raw, header, defaults, delimiter)
	assert b''.join(line + b'\n' for line in out) == expected.encode('utf8')
	assert _compact(out, header, defaults, delimiter) == out  # (3) idempotent
	d = delimiter.encode()
	for line in out:  # (4) every output line is an input line, or one emptied (a key and delimiters)
		assert line in raw or (line.split(d, 1)[0] and line.rstrip(d) == line.split(d, 1)[0]), line
	suffix = '.nsv' if delimiter == '\x00' else '.tsv'
	before, after = str(tmp_path / ('before' + suffix)), str(tmp_path / ('after' + suffix))
	_touch(before, text.encode('utf8'))
	_touch(after, expected.encode('utf8'))
	# (1) every reader given the example's arguments, and (2) 3.39's reader, sees the same before and after
	assert _views(TSVZ, after, header, defaults, strict, True) == _views(TSVZ, before, header, defaults, strict, True)
	assert _views(TSVZ_old, after, header, defaults, strict, False) == \
		_views(TSVZ_old, before, header, defaults, strict, False)


def test_legacy_compact_reaches_a_fixed_point_within_3_passes():
	import legacyfuzz
	rng = random.Random(55)
	worst = 0
	for _ in range(2000):
		raw = _lines(legacyfuzz.gen_text(rng).encode('utf8'))
		for header in ('', 'id\tv', 'id\tv\tw'):
			for defaults in (None, [D_, 'P'], [D_, 'P', 'Q'], [D_, '', '']):
				passes = []
				_compact(raw, header, defaults, '\t', passes)
				worst = max(worst, len(passes))
	assert worst <= 3
	for text, header, defaults, strict, delimiter, expected in COMPACT_EXAMPLES:
		passes = []
		_compact(_lines(text.encode('utf8')), header, defaults, delimiter, passes)
		assert len(passes) <= 3


def test_a_compaction_under_a_header_line_1_does_not_hold_keeps_every_count_its_readers_read(tmp_path):
	"""5.10: under a header that line 1 is not (a row, or another program's widening of it), the readers given no header and
	given line 1 count from line 1, and a reader given the header from the line after it; a compaction (here as a TSVZed
	rewrite asks it) keeps every row each of them reads, in its order, for this version's and 3.39's readers, strict and
	loose. 5.6 to 5.9 kept them for the reader given the header alone."""
	import legacyfuzz
	rng = random.Random(510)
	before, after = str(tmp_path / 'before.tsv'), str(tmp_path / 'after.tsv')

	def views(path, line1, header):
		out = []
		for mod in (TSVZ, TSVZ_old):
			for strict in (True, False):
				for h in ('', line1) + ((header,) if not strict else ()):
					try:
						with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
							out.append(list(mod.readTabularFile(path, header=h, strict=strict, verbose=False).items()))
					except Exception as e:
						out.append(type(e).__name__)
		return out
	compacted = 0
	for _ in range(1500):
		text = legacyfuzz.gen_text(rng)
		first = rng.choice(['a\t1', 'a\t\t1', 'b', 'id\tv\tw', 'id\tv\tw\tx', 'id', 'c\t\t'])
		raw = _lines((first + '\n' + text).encode('utf8'))
		for header in ('id', 'id\tv', 'q'):
			hdr = TSVZ._formatHeader(header, delimiter='\t')
			if TSVZ._legacyHoldsHeader(raw[0], hdr, True, 'utf8', '\t'):
				continue
			width = TSVZ._legacyReaderWidth(raw, hdr, True, False, 'utf8', '\t')
			out = TSVZ._legacyCompact(list(raw), width, True, [], '\t', 'utf8', False)
			compacted += len(out) < len(raw)
			_touch(before, b''.join(line + b'\n' for line in raw))
			_touch(after, b''.join(line + b'\n' for line in out))
			assert views(after, first, header) == views(before, first, header), (raw, header, out)
	assert compacted > 1000


def test_cli_read_table_shows_a_wide_legacy_row_whole(tmp_path):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'id\tval\nw\t1\t2\t3\nx\ty\n')
	for extra in ((), ('--x-header', 'id\\tval')):
		status, out, err = _run('read', p, '--format', 'table', *extra)
		rows = [[c.strip() for c in line.split('|')] for line in out.splitlines() if line and '-+-' not in line]
		assert status == 0 and ['w', '1', '2', '3'] in rows, out


# --- 5.5: the scrub (S) ---
def _scrub_three_ways(tmp_path, text, header, defaults, strict, delimiter):
	"""The bytes scrubTabularFile, `tsvz scrub` and a handler's scrub leave of ``text``."""
	suffix = '.nsv' if delimiter == '\x00' else '.tsv'
	out = []
	for way in ('library', 'cli', 'handler'):
		p = str(tmp_path / (way + suffix))
		_touch(p, text.encode('utf8'))
		if way == 'library':
			kwargs = {'header': header, 'strict': strict}
			if defaults is not None:
				kwargs['defaults'] = list(defaults)
			TSVZ.scrubTabularFile(p, **kwargs)
		elif way == 'cli':
			argv = ['scrub', p] + (['--x-header', header.replace('\t', '\\t')] if header else [])
			argv += (['--x-defaults', '\\t'.join(defaults)] if defaults is not None else []) + (['--x-strict'] if strict else [])
			assert _run(*argv)[0] == 0
		else:
			store = TSVZ._ServeStore(p, header=header, defaults=list(defaults) if defaults else None, strict=strict)
			try:
				assert store.scrub(None) is True
			finally:
				store.close()
		out.append(_bytes(p))
	return out


@pytest.mark.parametrize('text, header, defaults, strict, delimiter, expected', COMPACT_EXAMPLES)
def test_legacy_scrub_byte_examples_through_the_library_the_cli_and_a_handler(tmp_path, text, header, defaults, strict,
																			   delimiter, expected):
	assert _scrub_three_ways(tmp_path, text, header, defaults, strict, delimiter) == [expected.encode('utf8')] * 3


@pytest.mark.parametrize('text, header', [(b'id\tv\nb\t\t2\n', 'id\tv'), (b'a\t1\nb\t1\t2\n', ''),
										   (b'id\tv\na\t1\na\t1\t2\nb\t\t2\nb\t\n', 'id\tv')])
def test_strict_and_loose_legacy_scrubs_write_the_same_bytes(tmp_path, text, header):
	out = []
	for strict in (False, True):
		p = str(tmp_path / ('s%d.tsv' % strict))
		_touch(p, text)
		TSVZ.scrubTabularFile(p, header=header, strict=strict)
		out.append(_bytes(p))
	assert out[0] == out[1]


def test_legacy_scrub_keeps_a_line_it_cannot_decode_byte_for_byte(tmp_path):
	p = str(tmp_path / 'u.tsv')
	_touch(p, LEGACY_KEY_ROW)
	TSVZ.scrubTabularFile(p, header='id\tv', encoding='ascii')
	assert _bytes(p) == b'id\tv\nr\xe9sum\xe9\t1\nok\t2\n'


def test_cli_x_header_scrub_of_a_headerless_file_never_changes_line_1(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'a\t1\nid\tv\na\t\nb\t2\nb\t3\n')  # line 1 is a row; a later row is the header given
	assert _run('scrub', p, '--x-header', 'id\\tv')[0] == 0
	assert _bytes(p) == b'a\t1\nid\tv\na\t\nb\t3\n'
	assert _run('keys', p, '--x-header', 'id\\tv')[1] == 'id\nb\n'


def test_legacy_scrub_given_a_header_it_does_not_check_puts_it_first(tmp_path):
	# The one line a scrub adds (answer b: as 5.4): line 1 stays, as line 2.
	p = str(tmp_path / 'v.tsv')
	_touch(p, b'a\t1\na\t2\n')
	TSVZ.scrubTabularFile(p, header='id\tv', verifyHeader=False)
	assert _bytes(p) == b'id\tv\na\t1\na\t2\n'  # (line 1 is never dropped: a reader given no header reads it)
	_touch(p, b'id\tv\na\t1\na\t2\n')
	TSVZ.scrubTabularFile(p, header='id\tv', verifyHeader=False)
	assert _bytes(p) == b'id\tv\na\t2\n'  # (line 1 is that header already: nothing added)


# --- 5.5: the TSVZed rewrite of a healthy file compacts it, then appends what memory adds (H) ---
@pytest.mark.parametrize('text, after, row', [(b'id\tv\na\t1\t2\nb\t1\nb\t\n', b'id\tv\na\t1\t2\n', ['a', '1', '2']),
											   (b'id\tv\na\t\t7\nb\t1\nb\t\n', b'id\tv\na\t\t7\n', ['a', '', '7'])])
def test_tsvzed_rewrite_on_load_compacts_a_healthy_file(tmp_path, text, after, row):
	p = str(tmp_path / 'e7.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.01, rewrite_on_load=True)
	try:
		assert _bytes(p) == after and dict(t) == {'a': row}
	finally:
		t.close()
	assert _bytes(p) == after


@pytest.mark.parametrize('method', ['hardMapToFile', 'mapToFile'])
def test_tsvzed_compacting_rewrite_appends_what_memory_holds_that_the_file_does_not_say(tmp_path, method):
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\n# by hand\nk1\t1\nk2\t2\nk3\t3\nk3\t4\n')
	t = _stopped(p, header='id\tv')
	OrderedDict.__getitem__(t, 'k1')[1] = 'x'  # changed in place: no set sees it
	OrderedDict.__setitem__(t, 'z', ['z', '9'])  # put in memory straight
	OrderedDict.__delitem__(t, 'k2')  # removed straight from memory
	getattr(t, method)()
	assert _bytes(p) == b'id\tv\nk1\t1\nk2\t2\nk3\t4\nk1\tx\nz\t9\nk2\t\n'
	for strict in (False, True):
		assert list(TSVZ.readTabularFile(p, header='id\tv', strict=strict).items()) == \
			[('k1', ['k1', 'x']), ('k3', ['k3', '4']), ('z', ['z', '9'])]  # k1 keeps its place
	getattr(t, method)()  # a second rewrite: the key is one line, in its place
	assert _bytes(p) == b'id\tv\nk1\tx\nk3\t4\nz\t9\n'
	_stop(t)


def test_tsvzed_key_normalisation_survives_a_compacting_rewrite(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, b'key\tval\na \t1\na\t\n')
	before = TSVZ.readTabularFile(p, header='key\tval', strict=False)
	t = TSVZ.TSVZed(p, header='key\tval', rewrite_on_load=False, append_check_delay=0.01)
	assert dict(t) == {}
	t.hardMapToFile()
	assert dict(t) == {}
	t.close()
	t = _quiet_tsvzed(p, header='key\tval')
	assert dict(t) == {}
	t.close()
	assert TSVZ.readTabularFile(p, header='key\tval', strict=False) == before


def test_tsvzed_compacting_rewrite_keeps_a_line_1_that_is_not_its_header(tmp_path, capsys):
	p = str(tmp_path / 'l1.tsv')
	_touch(p, b'a\t1\nb\t2\nb\t3\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01)
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == b'a\t1\nb\t3\n'  # (5.4 wrote its header over line 1: a reader given no header lost `a`)
	assert TSVZ.readTabularFile(p, strict=False) == {'a': ['a', '1'], 'b': ['b', '3']}
	assert 'Header mismatch' in capsys.readouterr().out


def test_tsvzed_rewrite_appends_its_defaults_when_the_file_does_not_end_with_them(tmp_path):
	p = str(tmp_path / 'd.tsv')
	t = TSVZ.TSVZed(p, header='id\tname\tval', defaults='#_defaults_#\t\tNA', append_check_delay=0.01)
	t['a'] = ['a', 'Alice', '']
	t['b'] = ['b', '', '3']
	t.commitAppendToFile()
	views = [TSVZ.readTabularFile(p, header='id\tname\tval', **kw) for kw in ({}, {'defaults': ['', '', 'NA']})]
	t.hardMapToFile()
	assert _bytes(p).endswith(b'\n#_defaults_#\t\tNA\n')
	size = len(_bytes(p))
	t.hardMapToFile()
	assert len(_bytes(p)) == size  # the file ends with them now: nothing more
	t.close()
	assert [TSVZ.readTabularFile(p, header='id\tname\tval', **kw) for kw in ({}, {'defaults': ['', '', 'NA']})] == views
	q = str(tmp_path / 'e.tsv')  # a file that already ends with them gets no line
	_touch(q, b'id\tname\tval\na\tAlice\t\n#_defaults_#\t\tNA\n')
	t = TSVZ.TSVZed(q, header='id\tname\tval', defaults='#_defaults_#\t\tNA', rewrite_on_load=False, append_check_delay=0.01)
	t.hardMapToFile()
	t.close()
	assert _bytes(q) == b'id\tname\tval\na\tAlice\t\n#_defaults_#\t\tNA\n'


def test_tsvzed_rewrite_appends_a_reset_when_it_has_no_defaults_and_the_file_ends_with_some(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\na\t1\n#_defaults_#\tX\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01)
	t.setDefaults([])
	t.hardMapToFile()
	assert _bytes(p) == b'id\tv\na\t1\n#_defaults_#\tX\n#_defaults_#\n'
	t.hardMapToFile()
	assert _bytes(p) == b'id\tv\na\t1\n#_defaults_#\tX\n#_defaults_#\n'  # a second rewrite appends nothing
	t.close()
	for strict in (False, True):
		assert TSVZ.readTabularFile(p, header='id\tv', strict=strict) == {'a': ['a', '1']}


def _dump_fixture(tmp_path, name):
	"""A healthy file whose compaction and memory dump differ: line 1 is not the store's header."""
	p = str(tmp_path / name)
	_touch(p, b'a\t1\nb\t2\nb\t3\n')
	return p, TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01, verbose=False)


@pytest.mark.parametrize('how', ['damaged', 'remake', 'removed', 'emptied'])
def test_tsvzed_rewrite_writes_memory_when_the_file_cannot_be_compacted(tmp_path, how):
	p, t = _dump_fixture(tmp_path, how + '.tsv')
	OrderedDict.__setitem__(t, 'c', ['c', '5'])
	if how == 'damaged':
		t._damaged = True  # (as a rewrite that failed half way leaves it)
	elif how == 'remake':
		t._remake = True  # (as a file another writer left damaged leaves it)
	elif how == 'removed':
		os.remove(p)
	else:  # a store whose file holds nothing (it follows another process that empties it, so made here)
		t.close()
		_touch(p, b'')
		t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
		for row in (['b', '3'], ['c', '5']):
			OrderedDict.__setitem__(t, row[0], row)
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == b'id\tv\nb\t3\nc\t5\n'


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('method', ['hardMapToFile', 'mapToFile'])
def test_tsvzed_legacy_compacting_rewrite_memory_grows_with_the_file_not_with_twice_the_store(tmp_path, suffix, method):
	# The compaction holds the file's lines (a whole rewrite holds them to write) and one small record per key; the
	# second parse (what the compacted file says) holds one flag per key, not the rows. Measured slope: SLOPE below.
	import tracemalloc
	peaks = []
	for n in (25000, 100000):
		p = str(tmp_path / ('big%d.%s' % (n, suffix)))
		t = _stopped(p)
		for i in range(n):
			TSVZ.OrderedDict.__setitem__(t, 'key%08d' % i, ['key%08d' % i, 'value-%08d some other text %d' % (i, i)])
		t.dirty = True
		t.hardMapToFile()  # (the file holds nothing yet: memory is written)
		OrderedDict.__getitem__(t, 'key%08d' % (n // 2))[1] = 'changed'
		tracemalloc.start()
		try:
			getattr(t, method)()
			peaks.append(tracemalloc.get_traced_memory()[1])
		finally:
			tracemalloc.stop()
		assert _back(p) == dict(t)
		assert _content(p).endswith(('key%08d\tchanged\n' % (n // 2)).encode())  # compacted, the changed row appended
	slope = (peaks[1] - peaks[0]) / 75000.0
	assert slope < SLOPE, (peaks, slope)


# Bytes a row of a two-cell store: measured 267 to 277 on Python 3.14 and 290 to 297 on 3.6 (5.5's build; the store
# itself is about 280), bound at 1.25 x the highest; the plan's ceiling is 400.
SLOPE = 372


# --- 5.5: deletes in a one-column store (a drop item: the commit compacts) ---
@pytest.mark.parametrize('how', ['del', 'pop', 'popitem'])
def test_a_delete_in_a_one_column_store_takes_its_lines_out_at_the_next_commit(tmp_path, capsys, how):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01)
	capsys.readouterr()
	gone = 'c' if how == 'popitem' else 'b'
	if how == 'del':
		del t['b']
	elif how == 'pop':
		assert t.pop('b') == ['b']
	else:
		assert t.popitem() == ('c', ['c'])
	t.commitAppendToFile()
	left = [k for k in 'abc' if k != gone]
	assert _bytes(p) == b''.join(k.encode() + b'\n' for k in left)  # (a lone key is a row there: its line goes)
	assert capsys.readouterr().out == '' and not t.rewrite_on_exit and not t.dirty
	t.close()
	assert list(TSVZ.readTabularFile(p)) == left
	t = _quiet_tsvzed(p)
	assert list(t) == left
	t.close()


def test_a_delete_in_a_store_with_a_one_cell_header_takes_its_line_out(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\na\nb\n')
	t = TSVZ.TSVZed(p, header='id', rewrite_on_load=False, append_check_delay=0.01)
	del t['a']
	t.close()
	assert _bytes(p).split(b'\n')[0] == b'id' and list(TSVZ.readTabularFile(p, header='id')) == ['b']


def test_a_delete_in_a_store_still_at_no_column_count_holding_one_cell_rows(tmp_path):
	p = str(tmp_path / 'n.tsv')
	_touch(p, b'')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01)
	with open(p, 'ab') as f:
		f.write(b'a\nb\n')  # another process appends one-cell rows
	assert _wait_for(lambda: 'b' in t)
	del t['a']
	t.close()  # (bytes read only after it: a rewrite may be under way)
	assert _bytes(p) == b'b\n'
	assert list(TSVZ.readTabularFile(p)) == ['b']


def test_keys_gone_from_a_one_column_store_another_way_lose_their_lines_at_a_rewrite(tmp_path, monkeypatch):
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60)
	OrderedDict.__delitem__(t, 'a')  # removed straight from memory: a deletion line cannot say it here
	t.hardMapToFile()
	assert list(TSVZ.readTabularFile(p)) == ['b', 'c']
	real = TSVZ._writeLines
	calls = []

	def failing(*args, **kwargs):
		calls.append(1)
		if len(calls) == 1:
			raise OSError(errno.ENOSPC, 'No space left on device')
		return real(*args, **kwargs)
	monkeypatch.setattr(TSVZ, '_writeLines', failing)
	t.clear()  # its write fails (reported): memory is empty, the file still holds the keys
	assert len(t) == 0 and list(TSVZ.readTabularFile(p)) == ['b', 'c']
	t.hardMapToFile()
	t.close()
	assert TSVZ.readTabularFile(p) == {}


def test_tsvzed_rewrite_reads_the_files_defaults_without_the_line_its_header_takes(tmp_path):
	# (fuzzer, 7c/7i) line 1 `#_defaults_#\t1` is the header to a store given one: it sets no defaults for it, so the
	# rewrite appends no reset, once or at every rewrite.
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'#_defaults_#\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t.hardMapToFile()
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == b'#_defaults_#\t1\n'


@pytest.mark.parametrize('text, strict, defaults', [(b'\na\n#_defaults_#\t1\n', True, None),
													 (b'a\n#_defaults_#\t1\n', False, [])])
def test_tsvzed_rewrite_appends_no_defaults_line_its_own_reader_would_not_take(tmp_path, text, strict, defaults):
	# (fuzzer, 7i) at column count 1 a reset is a row, and strict drops a defaults line of another width: such a line
	# would be appended again at every rewrite.
	p = str(tmp_path / 'one.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, strict=strict, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	if defaults is not None:
		t.setDefaults(defaults)
	t.hardMapToFile()
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == text


def test_tsvzed_memory_dump_writes_its_defaults_line_as_wide_as_the_rows(tmp_path):
	# (fuzzer, run 7i) a strict reader took no 2-cell defaults line at width 3, so the next (compacting) rewrite
	# appended one it takes: two rewrites wrote two files.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'')
	t = TSVZ.TSVZed(p, header='id\tv\tw', defaults=['#_defaults_#', 'P'], strict=True, rewrite_on_load=False,
					append_check_delay=0.01, verbose=False)
	t.hardMapToFile()
	first = _bytes(p)
	t.hardMapToFile()
	t.close()
	assert first == _bytes(p) == b'id\tv\tw\n#_defaults_#\tP\t\n'
	assert TSVZ.readTabularFile(p, header='id\tv\tw', strict=True, defaults=[]) == {}


# --- 5.5 review fixes ---
@pytest.mark.parametrize('content, act', [
	(b'\na\nb\n#_defaults_#\tX\nc\n', 'del'),
	(b'\na\nb\nc\n', 'defaults-key-then-del'),
	(b'\na\nb\nc\n', 'setDefaults-then-move'),
])
def test_tsvzed_memory_dump_writes_its_defaults_line_after_the_rows(tmp_path, content, act):
	# A defaults line written before the rows was the first keyed line of a one-column file: readers took two columns
	# from it, so every lone key read as a deletion and the store came back empty.
	p = str(tmp_path / 'one.tsv')
	_touch(p, content)
	t = TSVZ.TSVZed(p, append_check_delay=0.01, verbose=False)
	if act == 'del':
		del t['b']
	elif act == 'defaults-key-then-del':
		t['#_defaults_#'] = ['#_defaults_#', 'X']
		del t['b']
	else:
		t.setDefaults(['', 'X'])
		t.move_to_end('a')
	memory = dict(t)
	t.close()
	assert dict(TSVZ.readTabularFile(p, strict=False)) == memory
	t = _quiet_tsvzed(p)
	assert dict(t) == memory
	t.close()


@pytest.mark.parametrize('how', ['reload', 'follow-a-scrub', 'writer-thread-follows'])
def test_a_one_column_delete_is_not_undone_by_a_whole_read_before_the_rewrite(tmp_path, how):
	# The delete queues no line (a lone key is a row there); a whole read before the next rewrite read b back from
	# the file, and the dump then wrote it again.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n# note\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	del t['b']
	if how == 'reload':
		t.reload()
	elif how == 'follow-a-scrub':
		TSVZ.scrubTabularFile(p)  # another process's rewrite (not an append)
		t._call(t._syncFile)
	else:
		TSVZ.scrubTabularFile(p)
		time.sleep(1.5)
	assert list(t) == ['a', 'c']
	t.close()
	assert list(TSVZ.readTabularFile(p)) == ['a', 'c']


@pytest.mark.parametrize('scrubbed', [False, True], ids=['append', 'append-and-scrub'])
def test_a_one_column_delete_is_undone_by_another_process_setting_the_key_again(tmp_path, scrubbed):
	# (rr3) The delete is in the file at the next commit, so a later write of the key is never lost at close, as it was
	# when the delete waited for a dump at exit. (A write that lands before the delete's commit loses to it, as it loses
	# to a queued deletion line at any other column count: the last to reach the file wins.)
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n# note\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	del t['b']
	t.commitAppendToFile()
	TSVZ.appendTabularFile(p, ['b'])  # another process sets b again (a row at width 1)
	if scrubbed:
		TSVZ.scrubTabularFile(p)  # (and rewrites the file: the store reads it whole)
	assert _wait_for(lambda: 'b' in t)
	t.close()
	assert sorted(TSVZ.readTabularFile(p)) == ['a', 'b', 'c']


def test_o2a_a_wider_row_set_in_a_one_column_store_then_a_delete_keeps_the_other_keys(tmp_path):
	# (rr2) the dump wrote the wider row first: the file then read at two columns, and b, a lone key, was a deletion.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t['a'] = ['a', 'note']
	del t['c']
	memory = dict(t)
	t.close()
	assert memory == {'a': ['a', 'note'], 'b': ['b']}
	assert dict(TSVZ.readTabularFile(p, strict=False)) == memory
	assert list(TSVZ.readTabularFile(p, strict=True)) == ['a', 'b']


# (5.08: the readers a delete must leave as they were, used by the delete tests from here on)
def _reader_rows(rows):
	"""Rows as the readers agree on them: cells stripped, no empty cell at a row's end, no '#' key."""
	out = {}
	for key, row in rows.items():
		row = [cell.strip() for cell in row]
		while len(row) > 1 and not row[-1]:
			row.pop()
		if not key.startswith('#'):
			out[key] = row
	return out


def _every_reader(H, line1):
	"""[(name, read)]: the readers of a file a delete under the header ``H`` changes, as the delete sweep counts them. The
	command's own read (``tsvz --x-header H read``); readTabularFile of this version and of 3.39 (TSVZ_old), strict and
	loose, given no header, ``H``, and line 1 when it is a header of its own (its first cell ``id``, in these tests); TSVZed loose
	and strict and TSVZedLite, given no header and ``H``. A read gives _reader_rows, or None when it raises."""
	def quietly(read):
		def rows(p):
			try:
				with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
					return _reader_rows(read(p))
			except Exception:
				return None
		return rows

	def command(p):
		status, out, _ = _run(*(['--x-header', H] if H else []), 'read', p)
		if status:
			raise ValueError(status)
		return {line.split('\t')[0]: line.split('\t') for line in out.splitlines() if line}

	def tsvzed(p, **kwargs):
		t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, createIfNotExist=False, rewrite_on_load=False, **kwargs)
		try:
			return {key: list(row) for key, row in t.items()}
		finally:
			t.close()

	def lite(p, **kwargs):
		t = TSVZ.TSVZedLite(p, verbose=False, **kwargs)
		try:
			return {key: list(t[key]) for key in t}
		finally:
			t.close()
	given = [('plain', '')] + ([('H', H)] if H else [])
	headers = given + ([('L1', line1)] if line1 and line1 != H and line1.split('\t')[0] == 'id' else [])
	out = [('cmd', quietly(command))]
	for name, mod in (('new', TSVZ), ('339', TSVZ_old)):
		for strict in ('strict', 'loose'):
			for g, h in headers:
				out.append(('%s-%s-%s' % (name, strict, g), quietly(functools.partial(
					mod.readTabularFile, header=h, strict=strict == 'strict', verbose=False))))
	for strict in ('loose', 'strict'):
		for g, h in given:
			out.append(('zed-%s-%s' % (strict, g), quietly(functools.partial(tsvzed, header=h, strict=strict == 'strict'))))
	for g, h in given:
		out.append(('lite-%s' % g, quietly(functools.partial(lite, header=h))))
	return out


def _reader_verdict(before, after, keys):
	"""What a reader that read ``before`` sees after a delete of ``keys``: 'ok' (they are gone, nothing else changed),
	'lost', 'gained' or 'cell' (another key's row changed), with '+stays' when a key it showed is still there, '+made' when
	it shows one it did not; 'raised' when it cannot read the file now; None when it could not before."""
	if before is None:
		return None
	if after is None:
		return 'raised'
	before, after = dict(before), dict(after)
	had = [before.pop(key, None) is not None for key in keys]
	shows = [after.pop(key, None) is not None for key in keys]
	v = 'lost' if set(before) - set(after) else 'gained' if set(after) - set(before) else 'cell' if before != after else 'ok'
	return v + ('+stays' if any(h and s for h, s in zip(had, shows)) else '+made' if any(shows) else '')


def _delete_reads_as_before(p, text, keys, written, H='', door='cli', differ=None, **kwargs):
	"""Delete ``keys`` (a key or a list) from the file ``text`` through ``door``: 'cli' (``tsvz [--x-header H] delete``),
	'lite' (TSVZedLite given H and ``kwargs``) or 'zed' (TSVZed given H and ``kwargs``, then its commit). The file is then
	``written``, and every reader (_every_reader) reads it as before, the keys gone, but for ``differ``, {reader: verdict}.
	Returns the store's memory after the delete (None for the CLI)."""
	keys = [keys] if isinstance(keys, str) else list(keys)
	_touch(p, text)
	readers = _every_reader(H, text.decode().split('\n')[0])
	before = {name: read(p) for name, read in readers}
	_touch(p, text)
	mem = None
	if door == 'cli':
		assert _run(*(['--x-header', H] if H else []), 'delete', p, *keys)[0] == 0
	else:
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			if door == 'lite':
				t = TSVZ.TSVZedLite(p, header=H, verbose=False, **kwargs)
			else:
				kwargs.setdefault('append_check_delay', 60)
				t = TSVZ.TSVZed(p, header=H, verbose=False, rewrite_on_load=False, **kwargs)
			for key in keys:
				del t[key]
			if door == 'zed':
				t.commitAppendToFile()
				mem = dict(t)
			t.close()
	assert _bytes(p) == written
	verdicts = {name: _reader_verdict(before[name], read(p), keys) for name, read in readers}
	assert {name: v for name, v in verdicts.items() if v not in (None, 'ok')} == (differ or {})
	return mem


# 3.39's strict read of a one-column file takes only lone keys: it showed the deleted key alone, and after the delete it
# shows the key of the row that stands in for it, a row it dropped before (Q4: no layout keeps it; 5.6 does the same).
Q4 = {'339-strict-plain': 'gained'}
# Q3: after a line 1 of one cell, no stand-in comes from a row with a value, so a reader given a header that line 1 isn't
# counts from the next line, and a cell changes for it.
Q3 = {'new-loose-H': 'cell', '339-loose-H': 'cell', 'zed-loose-H': 'cell'}


def _one_column_views(p, keys):
	assert list(TSVZ.readTabularFile(p, strict=False)) == keys
	t = _quiet_tsvzed(p)
	try:
		assert list(t) == keys
	finally:
		t.close()


@pytest.mark.parametrize('text, key, expected, keys, differ', [
	# the first keyed line goes and the next keyed line has another count: a later row's key stands in, so the file stays
	# at one column and no line moves
	(b'a\nb\tX\nc\n', 'a', b'c\nb\tX\nc\n', ['b', 'c'], None),
	(b'a\n#_defaults_#\tX\nb\n', 'a', b'b\n#_defaults_#\tX\nb\n', ['b'], None),
	(b'a\nb\tX\nc\tY\nc\n', 'a', b'c\nb\tX\nc\n', ['b', 'c'], None),  # (the commit compacts: c's superseded line goes)
	(b'a\nb\t\nc\tX\n', 'a', b'b\nb\t\nc\tX\n', ['b', 'c'], None),  # (a key whose line holds no value first)
	(b'a\nb\tX\n', 'a', b'b\nb\tX\n', ['b'], Q4),  # (no lone key left: b stands in, and its own line replaces it; Q4)
	(b'\na\nb\tX\nc\n', 'a', b'\nc\nb\tX\n', ['b', 'c'], None),  # (the empty line 1 stays; c's own line is the stand-in's)
	# not the first keyed line, or the next line has the same count: nothing stands in
	(b'a\nb\tX\nc\n', 'c', b'a\nb\tX\n', ['a', 'b'], None),
	(b'a\nb\nc\tX\n', 'a', b'b\nc\tX\n', ['b', 'c'], None),
	# every line of the key goes
	(b'a\nb\nb\t1\nb\t\nc\n', 'b', b'a\nc\n', ['a', 'c'], None),
	(b'a\nb \t1\nc\n', 'b', b'a\nc\n', ['a', 'c'], None),  # (the store names `b ` b)
	(b'a\n', 'a', b'', [], None),
])
def test_a_one_column_delete_keeps_the_column_count_with_a_stand_in(tmp_path, text, key, expected, keys, differ):
	# 5.6 moved the next one-cell line up into the first line's place, and memory's key to the front with it.
	mem = _delete_reads_as_before(str(tmp_path / 'one.tsv'), text, key, expected, door='zed', differ=differ,
								  append_check_delay=0.01)
	assert list(mem) == keys  # (memory keeps its order: no row moved)


def test_a_store_keeps_its_one_column_when_a_stand_in_takes_the_first_lines_place(tmp_path):
	# 5.6 moved b\tX up to line 1, and the store took the file's new column count, 2.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\tX\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	del t['a']
	t.commitAppendToFile()
	assert t.correctColumnNum == 1 and _bytes(p) == b'b\nb\tX\n'
	del t['b']  # (a lone key is a row here: its lines go)
	t.close()
	assert _bytes(p) == b'' and TSVZ.readTabularFile(p, strict=False) == {}


def test_a_one_column_delete_with_only_wider_lines_left_keeps_one_column(tmp_path):
	# 5.6 moved b's row up and the strict store read at its count, 4; the stand-in keeps one column, where a strict
	# reader takes every wider row whole.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'c\nb\t2\tX\t2\n')
	t = TSVZ.TSVZed(p, strict=True, rewrite_on_load=False, append_check_delay=60, verbose=False)
	del t['c']
	t['d'] = ['d', 'X', 'X']
	t.commitAppendToFile()
	assert t.correctColumnNum == 1 and _bytes(p) == b'b\nb\t2\tX\t2\nd\tX\tX\n'
	t.hardMapToFile()
	assert _bytes(p) == b'b\nb\t2\tX\t2\nd\tX\tX\n'  # nothing added again
	t.close()
	assert TSVZ.readTabularFile(p, strict=True) == {'b': ['b', '2', 'X', '2'], 'd': ['d', 'X', 'X']}


def test_a_rewrite_pads_a_narrower_row_written_under_a_reset_for_a_strict_reader(tmp_path):
	p = str(tmp_path / 'wide.tsv')
	_touch(p, b'id\tv\na\t2\tX\t\tX\nb\t2\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, strict=False, verbose=False, monitor_external_changes=False)
	t.setDefaults(['', '', 'Q'])  # four cells: a's empty third value would read filled, so it goes under a reset
	t['a'][1] = 'Z'
	t['a'][3] = ''
	t['b'][1] = 'Z'  # narrower than four
	t.hardMapToFile()
	t.close()
	got = TSVZ.readTabularFile(p, strict=True, defaults=['#_defaults_#', '', '', 'Q'])
	assert got['a'] == ['a', 'Z', 'X', '', 'X'] and got['b'][:2] == ['b', 'Z']


def test_a_strict_store_defaults_line_narrower_than_the_column_count_is_reset_first(tmp_path):
	p = str(tmp_path / 'wide.tsv')
	_touch(p, b'id\tv\na\t\t\t2\tX\n#_defaults_#\tX\t1\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, strict=True, verbose=False, monitor_external_changes=False)
	t.setDefaults(['', '', 'Q'])  # four cells: the file's defaults line is then narrower than the column count
	t['a'][1] = 'Z'
	t.hardMapToFile()
	t.close()
	got = TSVZ.readTabularFile(p, strict=True, defaults=['#_defaults_#', '', '', 'Q'])
	assert got['a'] == ['a', 'Z', '', '2', 'X']


def test_a_row_set_after_a_one_column_delete_stays(tmp_path):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	del t['a']
	t['a'] = ['a']
	del t['b']
	t['d'] = ['d']
	assert list(t) == ['c', 'a', 'd']
	t.commitAppendToFile()
	assert _bytes(p) == b'c\na\nd\n'
	t.close()
	_one_column_views(p, ['c', 'a', 'd'])


def test_a_one_column_delete_reaches_a_compressed_file(tmp_path):
	p = str(tmp_path / 'one.tsv.gz')
	t = TSVZ.TSVZed(p, append_check_delay=60, verbose=False)
	with open(p, 'wb') as f:
		f.write(gzip.compress(b'a\nb\nc\n'))
	t.reload()
	del t['b']
	t.close()
	assert gzip.decompress(_bytes(p)) == b'a\nc\n'


def test_a_refused_one_column_rewrite_appends_what_comes_before_the_drop_and_writes_the_rest_at_close(tmp_path, capsys):
	# A row changed in place that cannot be encoded refuses the rewrite the drop asks for. What was queued before the
	# drop is still appended; a row after it waits, it must stay after the lines the drop takes out. close() is the last
	# try: the rows are appended, and the delete it could not write is reported.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	t['x'] = ['x']
	del t['b']
	t['y'] = ['y']
	t.commitAppendToFile()
	assert _bytes(p) == b'a\nb\nc\nx\n' and [row[0] for row in t.appendQueue] == ['b', 'y']
	assert _refusals(capsys)
	assert t._refusalPending()
	t.commitAppendToFile()  # held back: no second try yet
	assert _bytes(p) == b'a\nb\nc\nx\n'
	t.close()
	assert _bytes(p) == b'a\nb\nc\nx\ny\n'
	assert "The delete of 'b'" in capsys.readouterr().out


def test_a_one_column_delete_goes_through_once_a_refused_row_is_fixed(tmp_path, monkeypatch):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	clock = [1000.0]
	monkeypatch.setattr(TSVZ, '_specClock', lambda: clock[0])
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	del t['b']
	t.commitAppendToFile()
	assert _bytes(p) == b'a\nb\nc\n'
	OrderedDict.__setitem__(t, 'a', ['a'])
	clock[0] += 120
	t.commitAppendToFile()
	assert _bytes(p) == b'a\nc\n'
	t.close()


# --- 5.5: move_to_end appends ---
@pytest.mark.parametrize('text, header, key, appended, keys', [
	(b'id\tv\na\t1\nb\t2\n', 'id\tv', 'a', b'a\t\na\t1\n', ['b', 'a']),
	(b'id\tv\na\t1\nb\t2\n', 'id\tv', 'b', b'b\t\nb\t2\n', ['a', 'b']),
	(b'a\t1\nb\t2\n', '', 'a', b'a\t\na\t1\n', ['b', 'a']),  # (a header-less store, the key on line 1)
	(b'a\t1\t2\nb\t3\t4\n', '', 'a', b'a\t\t\na\t1\t2\n', ['b', 'a']),
])
def test_move_to_end_appends_the_deletion_and_the_row(tmp_path, capsys, text, header, key, appended, keys):
	p = str(tmp_path / 'm.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header=header, rewrite_on_load=False, append_check_delay=60)
	capsys.readouterr()
	memory = dict(t)
	t.move_to_end(key)
	assert list(t) == keys and not t.rewrite_on_exit
	t.commitAppendToFile()
	assert _bytes(p) == text + appended
	assert 'Need to resync' not in capsys.readouterr().out
	t.close()
	assert _bytes(p) == text + appended  # (no rewrite at close)
	for strict in (False, True):
		back = TSVZ.readTabularFile(p, header=header, strict=strict)
		assert list(back) == keys and dict(back) == memory
		assert list(TSVZ_old.readTabularFile(p, header=header, strict=strict)) == keys  # (an older reader)
	t = _quiet_tsvzed(p, header=header)
	assert list(t) == keys
	t.hardMapToFile()  # the compaction keeps the order and the column count
	t.close()
	back = TSVZ.readTabularFile(p, header=header, strict=True)
	assert list(back) == keys and dict(back) == memory


def test_o2b_move_to_end_in_a_store_that_set_a_wider_row_keeps_every_key_for_strict_readers(tmp_path):
	# (rr2) the dump wrote the wider row first: strict readers then took three columns and dropped a and b.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'a\t1\nb\t2\nc\t3\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t['c'] = ['c', '3', 'x']
	t.move_to_end('a')
	t.move_to_end('b')
	memory = dict(t)
	t.close()
	assert list(memory) == ['c', 'a', 'b']
	assert sorted(TSVZ.readTabularFile(p)) == ['a', 'b', 'c']
	assert dict(TSVZ.readTabularFile(p, strict=False)) == memory


@pytest.mark.parametrize('text, header', [(b'id\tv\na\t1\nb\t2\nc\t3\n', 'id\tv'), (b'a\t1\nb\t2\nc\t3\n', ''), (b'a\nb\nc\n', '')])
def test_move_to_end_to_the_beginning_moves_the_other_keys_to_the_end(tmp_path, text, header):
	p = str(tmp_path / 'm.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header=header, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	memory = dict(t)
	t.move_to_end('c', last=False)
	assert list(t) == ['c', 'a', 'b']
	t.close()
	for strict in (False, True):
		back = TSVZ.readTabularFile(p, header=header, strict=strict)
		assert list(back) == ['c', 'a', 'b'] and dict(back) == memory
	t = _quiet_tsvzed(p, header=header)
	assert list(t) == ['c', 'a', 'b'] and dict(t) == memory
	t.close()


def test_move_to_end_in_a_one_column_store_queues_a_drop_and_the_row(tmp_path):
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	t.move_to_end('a')
	assert list(t) == ['b', 'c', 'a']
	t.reload()  # a whole read replays the queue: the move stays
	assert list(t) == ['b', 'c', 'a']
	t.commitAppendToFile()
	assert _bytes(p) == b'b\nc\na\n'
	t.close()
	assert _bytes(p) == b'b\nc\na\n'
	_one_column_views(p, ['b', 'c', 'a'])


def test_move_to_end_of_a_row_read_before_the_defaults_is_not_filled_by_them(tmp_path):
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\tw\na\t\t1\nb\t2\t3\n#_defaults_#\tX\tY\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	memory = dict(t)
	assert memory['a'] == ['a', '', '1']
	t.move_to_end('a')
	t.close()
	for strict in (False, True):
		back = TSVZ.readTabularFile(p, header='id\tv\tw', strict=strict)
		assert list(back) == ['b', 'a'] and dict(back) == memory
	t = _quiet_tsvzed(p, header='id\tv\tw')
	assert list(t) == ['b', 'a'] and t.defaults[:3] == ['#_defaults_#', 'X', 'Y']
	t.close()


def test_move_to_end_of_a_row_the_format_cannot_write_moves_it_in_memory_only(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\nk\t1\nj\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	OrderedDict.__getitem__(t, 'k')[1] = ''  # changed in place: its line would be a deletion
	t.move_to_end('k')
	assert list(t) == ['j', 'k'] and not t.appendQueue
	t.close()
	assert _bytes(p) == b'id\tv\nk\t1\nj\t1\n'


def test_move_to_end_refuses_a_row_it_cannot_write_before_anything_changes(tmp_path):
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	OrderedDict.__setitem__(t, 'a', ['a', BAD_NAME])
	with pytest.raises(ValueError):
		t.move_to_end('a')
	assert list(t) == ['a', 'b'] and not t.appendQueue
	with pytest.raises(KeyError):
		t.move_to_end('nope')
	OrderedDict.__setitem__(t, 'a', ['a', '1'])
	t.close()


def test_move_to_end_commits_while_another_process_appends_and_both_stay(tmp_path):
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	t.move_to_end('a')
	TSVZ.appendTabularFile(p, ['c', '3'], header='id\tv')
	assert _wait_for(lambda: 'c' in t)
	t.close()
	assert sorted(TSVZ.readTabularFile(p, header='id\tv')) == ['a', 'b', 'c']
	t = _quiet_tsvzed(p, header='id\tv')
	assert sorted(t) == ['a', 'b', 'c']
	t.close()


def test_a_queued_one_cell_row_survives_a_whole_read_when_the_program_gave_a_column_count(tmp_path):
	# The replay of the queue judged a one-cell row by the column count the program gave (2: a deletion), not the
	# one the read took (1: a row), so b, queued while another process appended c, was lost.
	p = str(tmp_path / 'one.tsv')
	_touch(p, b'a\n')
	t = TSVZ.TSVZed(p, correctColumnNum=2, rewrite_on_load=False, append_check_delay=5, verbose=False)
	t['b'] = ['b']
	TSVZ.appendTabularFile(p, ['c'])  # another process appends meanwhile
	t._call(t._syncFile)  # the store follows it while b is still queued
	assert 'b' in t
	t.reload()  # a whole read while b is still queued
	assert 'b' in t
	t.commitAppendToFile()
	t.close()
	assert sorted(TSVZ.readTabularFile(p)) == ['a', 'b', 'c']


@pytest.mark.parametrize('text, header, kwargs, ops, want', [
	# p2: defaults switched off: memory's rows read with none (5.4: b = [b, '', 2])
	(b'id\tv\tw\n#_defaults_#\tNA\t\na\t\t1\n', 'id\tv\tw', {}, [('setDefaults', []), ('set', ['b', '', '2'])],
	 {'a': ['a', 'NA', '1'], 'b': ['b', '', '2']}),
	# p9: one line cannot clear a cell the file's defaults set: a reset goes first
	(b'id\tv\tw\n#_defaults_#\t1\t2\na\tx\ty\n', 'id\tv\tw', {}, [('setDefaults', ['', '', 'P']), ('set', ['b', '', 'z'])],
	 {'a': ['a', 'x', 'y'], 'b': ['b', '', 'z']}),
	# p11: the store's defaults of another cell count than the file's (its own reads take their width from the
	# defaults it gave last, Q-D5; a reader given the first ones is not compared)
	(b'id\tv\nd\t\tX\nc\t1\t2\n', '', {'defaults': ['#_defaults_#', 'P']},
	 [('defaults-key', ['#_defaults_#', 'M', 'N']), ('setDefaults', ['', '', 'Q'])], 'reopen only'),
])
def test_tsvzed_rewrite_writes_the_stores_defaults_before_the_rows_memory_adds(tmp_path, text, header, kwargs, ops, want):
	p = str(tmp_path / 'd.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header=header, rewrite_on_load=False, append_check_delay=0.01, verbose=False, **kwargs)
	for op, arg in ops:
		if op == 'setDefaults':
			t.setDefaults(arg)
		elif op == 'defaults-key':
			t['#_defaults_#'] = arg
		else:
			t[arg[0]] = arg
	memory = dict(t)
	if isinstance(want, dict):
		assert memory == want
	t.hardMapToFile()
	given = list(t._givenDefaults)
	t.close()
	if want != 'reopen only':
		assert dict(TSVZ.readTabularFile(p, header=header, strict=False, **kwargs)) == memory
	kwargs = dict(kwargs, defaults=given) if 'defaults' in kwargs else kwargs
	t = TSVZ.TSVZed(p, header=header, rewrite_on_load=False, verbose=False, **kwargs)
	if want == 'reopen only':  # (read at the width of the defaults it gave last, a row gains their cells: Q-D5)
		assert {k: v[:len(memory[k])] for k, v in t.items()} == memory
	else:
		assert dict(t) == memory
	t.close()


def test_a_strict_store_persists_defaults_narrower_than_its_header(tmp_path):
	# p10: the line is padded to the column count, so a strict reader takes it
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\tw\na\tx\ty\n')
	for _ in range(2):
		t = TSVZ.TSVZed(p, header='id\tv\tw', strict=True, defaults=['#_defaults_#', 'NA'], rewrite_on_load=False,
						append_check_delay=0.01, verbose=False)
		t.hardMapToFile()
		t.close()
	assert _bytes(p) == b'id\tv\tw\na\tx\ty\n#_defaults_#\tNA\t\n'


def test_move_to_end_order_is_written_when_the_rewrite_takes_its_rows_again(tmp_path, monkeypatch):
	# A writer that takes no lock appended while the rewrite took its rows: it reads it in and takes them again. The
	# second snapshot did not know memory's order was to be written, compacted the file instead, and the order was lost.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\nc\t3\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	t.move_to_end('a')
	real = TSVZ.TSVZed._snapshotForRewrite
	calls = []

	def snapshot(self, f, *args):
		result = real(self, f, *args)
		if not calls:
			calls.append(1)
			with open(p, 'ab') as g:
				g.write(b'd\t4\n')  # another writer that takes no lock
		return result
	monkeypatch.setattr(TSVZ.TSVZed, '_snapshotForRewrite', snapshot)
	t.rewrite(force=True)  # (a rewrite that takes in another writer's change: rewrite(), the writer thread's)
	monkeypatch.undo()
	assert len(calls) == 1
	order = list(t)  # (where the writer that took no lock's row d lands in it is the race's: b and c come before a)
	assert list(TSVZ.readTabularFile(p, header='id\tv')) == order and 'd' in t
	assert order.index('b') < order.index('a') and order.index('c') < order.index('a')
	t.close()


def test_a_row_memory_adds_with_empty_cells_does_not_read_filled_by_the_files_defaults(tmp_path):
	# (fuzzer, invariant m) b, read before the file's defaults lines, changed in place, was appended after them: its
	# empty cells read as their values. It now goes between a reset and the same defaults again.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\nb\t1\t\t\tX\n\n#_defaults_#\t1\t1\t2\n#_defaults_#\tX\t2\t2')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=0.01, verbose=False)
	OrderedDict.__getitem__(t, 'b')[1] = 'Z'
	memory = dict(t)
	t.hardMapToFile()
	t.close()
	t = _quiet_tsvzed(p)
	assert dict(t) == memory and t.defaults == ['#_defaults_#', 'X', '2', '2']
	t.close()


@pytest.mark.parametrize('text, header, expected', [
	# (7) a key's last line moves up across a defaults line when no defaults can reach it (exactly W, all values)
	('id\tv\na\t1\n#_defaults_#\tX\na\t2\n', 'id\tv', 'id\tv\na\t2\n#_defaults_#\tX\n'),
	('id\tv\na\t1\n#_defaults_#\tX\na\t\n\na\t2\n', 'id\tv', 'id\tv\n#_defaults_#\tX\na\t2\n'),  # (deleted, set again)
	('id\tv\tw\na\t1\t1\n#_defaults_#\tX\na\t2\t\n', 'id\tv\tw', 'id\tv\tw\na\t1\t1\n#_defaults_#\tX\na\t2\t\n'),  # (an empty cell)
	# (8) a defaults line the same as the one before it, nothing between them changing the defaults, goes
	('id\tv\n#_defaults_#\tNA\na\t1\n#_defaults_#\tNA\nb\t\n#_defaults_#\tNA\n', 'id\tv', 'id\tv\n#_defaults_#\tNA\na\t1\n'),
	('id\tv\n#_defaults_#\tNA\n#_defaults_#\n#_defaults_#\tNA\n', 'id\tv', 'id\tv\n#_defaults_#\tNA\n#_defaults_#\n#_defaults_#\tNA\n'),
])
def test_legacy_compact_refinements(tmp_path, text, header, expected):
	raw = _lines(text.encode('utf8'))
	out = _compact(raw, header, None, '\t')
	assert b''.join(line + b'\n' for line in out) == expected.encode('utf8')
	before, after = str(tmp_path / 'b.tsv'), str(tmp_path / 'a.tsv')
	_touch(before, text.encode('utf8'))
	_touch(after, expected.encode('utf8'))
	for strict in (False, True):
		for defaults in (None, ['#_defaults_#', 'P']):
			assert _views(TSVZ, after, header, defaults, strict, True) == _views(TSVZ, before, header, defaults, strict, True)
			assert _views(TSVZ_old, after, header, defaults, strict, False) == _views(TSVZ_old, before, header, defaults, strict, False)


def test_tsvzed_rewrites_keep_a_store_with_defaults_the_same_size_round_after_round(tmp_path):
	# (review p3) a store given defaults that sets every key each round: a defaults line between a key's lines kept
	# both, and a defaults line went in every round, so the file grew by a round's rows each time.
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\n' + b''.join(b'k%d\t%d\n' % (i, i) for i in range(5)))
	sizes = []
	for rnd in range(3):
		t = TSVZ.TSVZed(p, header='id\tv', defaults=['', 'NA'], append_check_delay=0.01, verbose=False)
		for i in range(5):
			t['k%d' % i] = ['k%d' % i, 'r%d-%d' % (rnd, i)]
		t.close()
		t = TSVZ.TSVZed(p, header='id\tv', defaults=['', 'NA'], rewrite_on_load=True, verbose=False)
		t.close()
		sizes.append(_bytes(p).count(b'\n'))
	assert sizes == [7, 7, 7], sizes


def test_legacy_compact_keeps_the_lines_an_older_strict_reader_takes(tmp_path):
	# (fuzzer, c*/cs after decision A) a 5.5 strict reader takes a wider line, a 3.39 to 5.4 one does not: the key's
	# line exactly as wide stays for it.
	text = 'id\tv\na\t1\na\t1\t2\n'
	raw = _lines(text.encode())
	out = _compact(raw, 'id\tv', None, '\t')
	assert b''.join(line + b'\n' for line in out) == text.encode()
	for strict in (False, True):
		p = str(tmp_path / ('s%d.tsv' % strict))
		_touch(p, text.encode())
		TSVZ.scrubTabularFile(p, header='id\tv', strict=strict)
		assert TSVZ_old.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1']}
		assert TSVZ.readTabularFile(p, header='id\tv', strict=True) == {'a': ['a', '1', '2']}


@pytest.mark.parametrize('text', ['c\nb\tX\tX\nb\t\t\na\nb\n', 'a\nb\t1\nb\t\t\t\nc\nb\n'])
def test_legacy_compact_keeps_an_older_strict_readers_place_in_a_one_column_file(tmp_path, text):
	# (fuzzer, co/cs) at width 1 a line with no value is a row to every reader, whatever its cell count
	p = str(tmp_path / 'one.tsv')
	_touch(p, text.encode())
	views = [list(TSVZ_old.readTabularFile(p, strict=s)) for s in (True, False)]
	TSVZ.scrubTabularFile(p)
	assert [list(TSVZ_old.readTabularFile(p, strict=s)) for s in (True, False)] == views


# --- 5.5: nothing rewrites a file unless the program asks ---


@pytest.mark.parametrize('suffix', ['tsv', 'tsv.gz'])
def test_following_another_process_does_not_rewrite_a_dirty_store(tmp_path, suffix):
	# 5.5 up to the redesign: a store dirty when it followed another process's change rewrote the file at its next tick.
	p = str(tmp_path / ('f.' + suffix))
	t = TSVZ.TSVZed(p, header='key\tval', append_check_delay=0.01, verbose=False)
	t['a'] = ['a', '1']
	t['a'] = ['a', '2']  # the file holds a twice: dirty
	t.commitAppendToFile()
	assert t.dirty
	_append_external(p, _compressedAs(suffix, b'b\t1\n'))
	assert _wait_for(lambda: 'b' in t and not t.deSynced, 5)
	before = _bytes(p)
	time.sleep(0.1)  # many ticks
	assert _bytes(p) == before and t.dirty and _back(p) == dict(t)
	lines = _lines(TSVZ._openStreams(TSVZ._fileCodec(p), open(p, 'rb')).read() if suffix != 'tsv' else before)
	assert lines == [b'key\tval', b'a\t1', b'a\t2', b'b\t1']
	t.close()
	assert _bytes(p) == before  # (no rewrite at close either)


def test_a_rewrite_interval_the_program_set_still_rewrites_a_dirty_store(tmp_path):
	p = str(tmp_path / 'i.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.01, rewrite_interval=0.05, verbose=False)
	t['a'] = ['a', '1']
	t['a'] = ['a', '2']
	assert _wait_for(lambda: _bytes(p) == b'id\tv\na\t2\n', 5)
	assert _wait_for(lambda: not t.dirty, 5)  # (the writer clears it after the bytes land)
	t.close()


def test_a_rewrite_that_failed_is_tried_again_on_its_own(tmp_path, monkeypatch):
	# The program asked; the rewrite could not open the file. deSynced no longer brings it back: the failure does.
	p = str(tmp_path / 'r.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', append_check_delay=0.01, verbose=False)
	t['a'] = ['a', '1']
	t['a'] = ['a', '2']
	t.commitAppendToFile()
	real = TSVZ._openUntruncated

	def denied(fileName):
		raise PermissionError(13, 'Permission denied')
	monkeypatch.setattr(TSVZ, '_openUntruncated', denied)
	t.hardMapToFile()
	assert t._failing('rewrite') and b'a\t1' in _bytes(p)
	monkeypatch.setattr(TSVZ, '_openUntruncated', real)
	assert _wait_for(lambda: _bytes(p) == b'id\tv\na\t2\n', 5)
	t.close()


# --- 5.5: a file made again from memory reads as the store does ---
def _remade(p, *a, **k):
	t = TSVZ.TSVZed(p, *a, rewrite_on_load=False, append_check_delay=60, verbose=False, **k)
	os.remove(p)
	return t


def test_a_file_made_again_keeps_the_column_count_by_writing_a_row_that_wide_first(tmp_path):
	# (rr2) the dump wrote the wider row first: every reader then took three columns, and a strict one dropped b.
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = _remade(p)
	t['a'] = ['a', '1', 'x']
	t.hardMapToFile()
	assert _bytes(p) == b'\nb\t2\na\t1\tx\n' and list(t) == ['b', 'a']  # (the empty line: a file begun from nothing)
	t.close()
	assert TSVZ.readTabularFile(p, strict=True) == {'b': ['b', '2'], 'a': ['a', '1', 'x']}


def test_a_file_made_again_with_no_row_that_wide_begins_with_a_reset_that_wide(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'c\t3\n')
	t = _remade(p)
	OrderedDict.__delitem__(t, 'c')
	OrderedDict.__setitem__(t, 'a', ['a', '1', 'x'])
	t.hardMapToFile()
	assert _bytes(p) == b'\n#_defaults_#\t\na\t1\tx\n' and list(t) == ['a']
	t['b'] = ['b', '2']
	t.close()
	assert TSVZ.readTabularFile(p, strict=True) == {'a': ['a', '1', 'x'], 'b': ['b', '2']}  # (b, at the column count)


def test_a_file_made_again_with_no_row_keeps_the_column_count(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'c\t3\n')
	t = _remade(p)
	OrderedDict.__delitem__(t, 'c')
	t.hardMapToFile()
	assert _bytes(p) == b'\n#_defaults_#\t\n'
	t.close()
	t = _quiet_tsvzed(p)
	assert t.correctColumnNum == 2 and dict(t) == {}
	t.close()


def test_a_one_column_file_made_again_stays_one_column(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'b\na\tX\nc\n')
	t = _remade(p)
	t.move_to_end('b')  # (memory holds a first)
	t.hardMapToFile()
	assert _bytes(p).startswith(b'\nc\n') and list(t) == ['c', 'a', 'b']
	t.close()
	assert list(TSVZ.readTabularFile(p, strict=False)) == ['c', 'a', 'b']


@pytest.mark.parametrize('header, first', [('id\tv\tw', b'id\tv\tw\n'), ('', b'')])
def test_a_file_made_again_keeps_a_row_the_defaults_would_fill_between_a_reset_and_the_defaults(tmp_path, header, first):
	# (Step) t['a'] = ['a', '', 'X'], then setDefaults: a dump wrote `a\t\tX` where the store's reader fills it.
	p = str(tmp_path / 'r.tsv')
	_touch(p, first + b'b\t1\t2\n')
	t = TSVZ.TSVZed(p, header=header, rewrite_on_load=False, append_check_delay=60, verbose=False)
	t['a'] = ['a', '', 'X']
	t.commitAppendToFile()
	t.setDefaults(['#_defaults_#', 'NA', ''])
	os.remove(p)
	t.hardMapToFile()
	t.close()
	assert b'#_defaults_#\n' in _bytes(p) and _bytes(p).endswith(b'a\t\tX\n#_defaults_#\tNA\t\n')
	back = TSVZ.TSVZed(p, header=header, defaults=['#_defaults_#', 'NA', ''], rewrite_on_load=False, verbose=False)
	assert back['a'] == ['a', '', 'X'] and back['b'] == ['b', '1', '2'] and back.defaults == ['#_defaults_#', 'NA', '']
	back.close()


def test_a_file_made_again_keeps_a_reset_the_file_held(tmp_path):
	# Memory read the file's reset over the defaults the program gave: a file made again ends with one too.
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'id\tv\na\t1\n#_defaults_#\n')
	t = _remade(p, header='id\tv', defaults=['#_defaults_#', 'P'])
	assert t.defaults == ['#_defaults_#']
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == b'id\tv\na\t1\n#_defaults_#\n'
	back = _quiet_tsvzed(p, header='id\tv', defaults=['#_defaults_#', 'P'])
	assert back.defaults == ['#_defaults_#'] and dict(back) == {'a': ['a', '1']}
	back.close()


def test_a_shorter_defaults_line_set_on_a_store_reads_as_every_reader_takes_it(tmp_path):
	# (rr2, N2) memory took [#, N]; every reader of the line takes [#, N, Q] (R4).
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\nc\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', defaults=['#_defaults_#', 'P', 'Q'], rewrite_on_load=False, append_check_delay=60, verbose=False)
	t['#_defaults_#'] = ['#_defaults_#', 'N']
	assert t.defaults == ['#_defaults_#', 'N', 'Q']
	t['e'] = ['e', '', '', '2']
	assert t['e'] == ['e', 'N', 'Q', '2']
	t.commitAppendToFile()
	memory = dict(t)
	t.close()
	back = _quiet_tsvzed(p, header='id\tv', defaults=['#_defaults_#', 'P', 'Q'])
	assert back.defaults == ['#_defaults_#', 'N', 'Q'] and dict(back) == memory
	back.close()
	t = _quiet_tsvzed(p, header='id\tv', defaults=['#_defaults_#', 'P', 'Q'])
	del t['#_defaults_#']  # (a reset stays a reset)
	assert t.defaults == ['#_defaults_#']
	t.close()


@pytest.mark.parametrize('strict', [True, False])
def test_a_store_on_a_file_with_no_keyed_line_takes_the_column_count_of_the_defaults_it_was_given(tmp_path, strict):
	# (rr3, N5) a strict store accepted a narrower row, then its own reader, which takes the defaults' count, dropped it.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'\n')
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', '', ''], strict=strict, rewrite_on_load=False, append_check_delay=60, verbose=False)
	assert t.correctColumnNum == 3
	t['a'] = ['a', '1']
	t['b'] = ['b', '1', '2']
	assert list(t) == (['b'] if strict else ['a', 'b'])
	memory = dict(t)
	t.close()
	back = _quiet_tsvzed(p, defaults=['#_defaults_#', '', ''], strict=strict)
	assert dict(back) == memory
	back.close()


# --- 5.5 third review: fixes ---
@pytest.mark.parametrize('line, key, last, o2', [
	(b'o2\t7\n', 'a3', False, ['o2', '7']),  # another process changed a row the move puts again
	(b'o2\t\n', 'a3', False, None),  # ... deleted one
	(b'o2\t7\n', 'o2', True, ['o2', '7']),  # ... changed the row that moves
])
def test_move_to_end_follows_the_file_first_so_it_does_not_undo_another_processs_write(tmp_path, line, key, last, o2):
	# The move queues the rows memory holds again, so the old o2 = 0 landed after the other process's line.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'a3\t0\no2\t0\nz\t0\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	with open(p, 'ab') as f:
		f.write(line)  # another process
	t.move_to_end(key, last)
	assert dict.get(t, 'o2') == o2
	t.commitAppendToFile()
	t.close()
	assert TSVZ.readTabularFile(p).get('o2') == o2
	assert set(TSVZ.readTabularFile(p)) == ({'a3', 'z'} | ({'o2'} if o2 else set()))


def test_a_queued_one_cell_row_is_a_row_when_another_store_emptied_a_one_column_file(tmp_path):
	# `a1` was replayed as a deletion (no line was read, so no column count): the program's key was lost.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	b = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	del b['o0']
	b.close()
	assert _bytes(p) == b''
	t['a1'] = ['a1']
	t.checkExternalChanges()
	t.rewrite()
	assert dict(t) == {'a1': ['a1']} and t.correctColumnNum == 1
	t.commitAppendToFile()
	assert _bytes(p) == b'a1\n'
	t.rewrite(force=True)
	t.close()
	assert _bytes(p) == b'a1\n' and list(TSVZ.readTabularFile(p)) == ['a1']


def test_a_nsv_compaction_keeps_the_trailing_empty_cells_the_reader_keeps(tmp_path):
	# The lines were classified without their newline, so their trailing NULs were taken off: `b\0\0` read as a key
	# alone, the compaction dropped the earlier line `b\0`, and a strict reader then saw another column count.
	p = str(tmp_path / 'n.nsv')
	text = b'\nb\x00\na\x002\nb\x00\x00\n'
	_touch(p, text)
	before = {s: dict(TSVZ.readTabularFile(p, strict=s)) for s in (False, True)}
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	memory = dict(t)
	t.hardMapToFile()
	t.close()
	assert {s: dict(TSVZ.readTabularFile(p, strict=s)) for s in (False, True)} == before
	assert dict(TSVZ.readTabularFile(p, strict=True)) == memory and 'a' in memory


def test_a_nsv_drop_keeps_a_line_with_trailing_empty_cells_a_row(tmp_path):
	# `b\0` is a row at one column; the drop of c took the NUL off it, read it as the key alone and moved it up
	# in place of the first line, and a reopened store lost b.
	p = str(tmp_path / 'n.nsv')
	_touch(p, b'c\nb\x00\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	del t['c']
	memory = dict(t)
	t.commitAppendToFile()
	t.close()
	assert list(memory) == ['b']
	assert list(TSVZ.readTabularFile(p)) == ['b'] and list(_quiet_tsvzed(p)) == ['b']


@pytest.mark.parametrize('ext, d', [('.tsv', '\t'), ('.nsv', '\0')])
def test_a_rewrite_puts_a_reset_before_the_stores_defaults_also_in_a_nsv_file(tmp_path, ext, d):
	# The defaults the file's lines end with were read without the newline, so a .nsv line `#_defaults_#<NUL>2<NUL>X<NUL>`
	# lost its last cell, a strict reader dropped it as narrow, and no reset went in front of the store's defaults:
	# c read filled by the file's defaults (2).
	p = str(tmp_path / ('d' + ext))
	_touch(p, 'a\t\t\n#_defaults_#\t\t\t\na\t\t\nc\t\t1\n#_defaults_#\t2\tX\t\n'.replace('\t', d).encode())
	kw = dict(strict=True, defaults=['#_defaults_#', '', ''], rewrite_on_load=False, monitor_external_changes=False, verbose=False)
	t = TSVZ.TSVZed(p, append_check_delay=60, **kw)
	t.setDefaults(['', '', 'Q'])
	t['e'] = ['e', '', '1', '2']
	t.commitAppendToFile()
	t.hardMapToFile()
	given = list(t._givenDefaults)
	t.close()
	kw['defaults'] = given
	t = TSVZ.TSVZed(p, **kw)
	assert dict(t) == {'e': ['e', '', '1', '2'], 'c': ['c', '', '1', 'Q']}
	t.close()


def test_a_nsv_last_line_without_a_newline_is_kept_as_the_reader_takes_it(tmp_path):
	# The reader strips the NULs at the end of a last line that has no newline (`a\0` is the key a, one cell); the
	# rewrite and the scrub end every line with a newline, and then the NUL is a cell: a two-cell line, a deletion.
	for how in ('rewrite', 'scrub'):
		p = str(tmp_path / (how + '.nsv'))
		_touch(p, b'a\x00')
		before = {s: dict(TSVZ.readTabularFile(p, strict=s)) for s in (False, True)}
		assert 'a' in before[False]
		if how == 'rewrite':
			t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
			memory = dict(t)
			t.hardMapToFile()
			t.close()
			assert memory == before[False]
		else:
			TSVZ.scrubTabularFile(p)
		assert {s: dict(TSVZ.readTabularFile(p, strict=s)) for s in (False, True)} == before
		t = _quiet_tsvzed(p)
		assert dict(t) == before[False]
		t.close()


def test_a_header_that_line_1_is_not_does_not_set_the_stores_column_count(tmp_path):
	# Readers take the column count from the first keyed line when line 1 is not the header; memory took the header's,
	# so a deletion of a key of a one-column file was written as a row and the key came back.
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'x\na\nb\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	assert dict(t) == {'a': ['a'], 'b': ['b']} and t.correctColumnNum == 1
	del t['a']
	t.commitAppendToFile()
	t.close()
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	assert list(t) == ['b']
	t.hardMapToFile()
	t.close()
	assert list(TSVZ.readTabularFile(p, header='id\tv', strict=False)) == ['b']


def test_a_header_that_line_1_is_not_gives_rows_the_width_readers_take(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'x\ta\nb\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', rewrite_on_load=False, append_check_delay=60, verbose=False)
	assert t.correctColumnNum == 2
	t['c'] = ['c', '3']
	assert dict(t)['c'] == ['c', '3']
	t.commitAppendToFile()
	t.close()
	assert dict(TSVZ.readTabularFile(p, header='id\tv\tw', strict=False)) == {'b': ['b', '1'], 'c': ['c', '3']}


def test_set_defaults_during_a_whole_read_stays(tmp_path, monkeypatch):
	# The read's swap put the defaults it started with over the ones setDefaults() gave meanwhile: a row filled by the
	# new ones was a deletion until the next whole read.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, append_check_delay=60, verbose=False)
	new = ['#_defaults_#', 'N']
	real = TSVZ._legacyReadLoop

	def loop(*args, **kwargs):
		result = real(*args, **kwargs)
		t.setDefaults(new)  # (from another thread, in the middle of the read)
		return result
	monkeypatch.setattr(TSVZ, '_legacyReadLoop', loop)
	t.reload()
	monkeypatch.undo()
	assert t.defaults == new and t._readWhole
	t['z'] = ['z', '']
	assert dict(t)['z'] == ['z', 'N']
	t.close()


def test_set_defaults_during_the_read_of_an_appended_defaults_line_stays(tmp_path, monkeypatch):
	# _applyAppended put the defaults another process appended over the ones setDefaults() gave while it read them
	# (_readFrom already kept them): a row set next was filled with the other process's defaults.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'key\tval\tx\na\t1\t2\n')
	t = _stopped(p, header='key\tval\tx')
	_append_external(p, b'#_defaults_#\tO\tOX\n')  # another process's defaults line
	new = ['#_defaults_#', 'N', 'NX']
	real = TSVZ._legacyReadLoop
	calls = []

	def loop(stream, fileName, *args, **kwargs):
		result = real(stream, fileName, *args, **kwargs)
		if fileName == '':  # (_applyAppended's read of the tail)
			calls.append(1)
			t.setDefaults(new)  # (from another thread, between its unlocked read of memory's defaults and its apply)
		return result
	monkeypatch.setattr(TSVZ, '_legacyReadLoop', loop)
	t.checkExternalChanges()
	t.rewrite()  # follows it
	monkeypatch.undo()
	assert calls == [1]
	assert t.defaults == new and t._readWhole
	t['z'] = ['z', '', '']
	assert dict(t)['z'] == ['z', 'N', 'NX']
	t.close()


def test_a_rewrite_whose_stand_in_key_a_caller_deletes_meanwhile_takes_its_lines_out_too(tmp_path, monkeypatch, capsys):
	# 5.6 moved c's line up and then read c's row from memory, where a caller deleting c between the two made the rewrite
	# fail. Now c stands in for a, and c deleted from memory while the rewrite runs is a key the lines hold that memory
	# does not: its lines go too, the stand-in with them, and b's key stands in.
	p = str(tmp_path / 'u.tsv')
	_touch(p, b'a\nb\t1\nc\n')
	t = TSVZ.TSVZed(p, rewrite_on_load=False, append_check_delay=60, verbose=False)
	real = TSVZ._legacyDropLines
	calls = []

	def drop(*args):
		out = real(*args)
		if not calls and dict.__contains__(t, 'c'):
			OrderedDict.__delitem__(t, 'c')  # a caller deleting c meanwhile
		calls.append(out)
		return out
	monkeypatch.setattr(TSVZ, '_legacyDropLines', drop)
	capsys.readouterr()
	del t['a']
	assert t.rewrite(force=True) is not False
	monkeypatch.undo()
	assert calls[0] == [b'c', b'b\t1', b'c'] and dict(t) == {'b': ['b', '1']}
	t.close()
	captured = capsys.readouterr()
	assert 'Failed' not in captured.out + captured.err
	assert _bytes(p) == b'b\nb\t1\n'
	assert TSVZ.readTabularFile(p, strict=True, verbose=False) == {'b': ['b', '1']}
	assert TSVZ_old.readTabularFile(p, strict=False, verbose=False) == {'b': ['b']}  # (3.39 loose cuts a row to its key at one column, as before)


# --------------------------------------------------------------------------
# 5.6: the readers take defaults as TSVZed does, and leave the caller's alone
# --------------------------------------------------------------------------
@pytest.mark.parametrize('suffix', ['tsv', 'tsvz'])
@pytest.mark.parametrize('strict', [False, True], ids=['loose', 'strict'])
def test_readTabularFile_leaves_the_callers_defaults_list_alone(tmp_path, suffix, strict):
	# The file's own defaults line went into the caller's list, so the same call then read `x` otherwise.
	p = str(tmp_path / ('d.' + suffix))
	_touch(p, b'x\t\t1\n#_defaults_#\tP\tQ\ny\t\t2\n')
	given = ['#_defaults_#', 'A', 'B']
	first = dict(TSVZ.readTabularFile(p, defaults=given, strict=strict))
	assert given == ['#_defaults_#', 'A', 'B']
	assert dict(TSVZ.readTabularFile(p, defaults=given, strict=strict)) == first


@pytest.mark.parametrize('read', [TSVZ.readTabularFile, TSVZ.readTSV, TSVZ.scrubTabularFile])
def test_a_reader_takes_text_defaults_as_TSVZed_does(tmp_path, read):
	# Text was taken as a sequence of characters: ['x', '_', '1', 'e', 'f', ...].
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'x\t\t1\n')
	t = TSVZ.TSVZed(p, defaults='#_defaults_#\tP\t', verbose=False)
	row = t['x']
	t.close()
	assert row == ['x', 'P', '1']
	for given in ('#_defaults_#\tP\t', 'P\t', ['#_defaults_#', 'P', ''], ('#_defaults_#', 'P', '')):
		_touch(p, b'x\t\t1\n')
		assert read(p, defaults=given, strict=False)['x'] == row, given


def test_a_readers_sequence_keeps_its_first_cell_for_the_key_column(tmp_path):
	# Every reader from 3.39: a first cell that is not #_defaults_# stands in the key's column, it is no default.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'x\t\t1\n')
	for given in (['', 'P', ''], ('k', 'P', '')):
		assert TSVZ.readTabularFile(p, defaults=given, strict=False)['x'] == ['x', 'P', '1']


def test_the_last_line_reader_takes_text_defaults_too(tmp_path):
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'x\t\t1\n')
	assert TSVZ.readTabularFile(p, defaults='#_defaults_#\tP\t', lastLineOnly=True, strict=False) == ['x', 'P', '1']


def test_a_scrub_given_text_defaults_compacts_as_with_the_list(tmp_path):
	# The compaction took the text's characters for defaults: as many columns as characters.
	text = b'x\t\t1\n# c\nx\t2\t3\ny\t\t4\n'
	out = []
	for given in ('#_defaults_#\tP\t', ['#_defaults_#', 'P', '']):
		p = str(tmp_path / 'd.tsv')
		_touch(p, text)
		TSVZ.scrubTabularFile(p, defaults=given, strict=False)
		out.append(_bytes(p))
	assert out[0] == out[1] and b'# c' not in out[0]


def test_tsvzedlite_still_takes_the_files_defaults_line(tmp_path):
	# TSVZedLite reads a row at its offset with the defaults the load ended with.
	p = str(tmp_path / 'd.tsv')
	_touch(p, b'#_defaults_#\tP\tQ\nx\t\t1\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	assert t.defaults == ['#_defaults_#', 'P', 'Q'] and t['x'] == ['x', 'P', '1']
	t.close()


# --------------------------------------------------------------------------
# 5.6: an explicit rewrite writes
# --------------------------------------------------------------------------
def test_rewrite_force_writes_a_row_changed_in_place_on_a_clean_store(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, verbose=False)
	assert not t.dirty
	t['a'][1] = 'X'
	assert t.rewrite(force=True) is True
	assert b'a\tX\n' in _bytes(p)
	t.close()
	assert TSVZ.readTabularFile(p)['a'] == ['a', 'X']


def test_rewrite_force_compacts_a_clean_store(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\n# note\n\nb\t2\n')
	t = TSVZ.TSVZed(p, verbose=False)
	assert not t.dirty
	assert t.rewrite(force=True) is True
	t.close()
	assert _bytes(p) == b'a\t1\nb\t2\n'


def test_rewrite_without_force_still_writes_nothing_on_a_clean_store(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\n# note\n\nb\t2\n')
	t = TSVZ.TSVZed(p, verbose=False)
	t['a'][1] = 'X'
	assert t.rewrite() is False
	t.close()
	assert _bytes(p) == b'a\t1\n# note\n\nb\t2\n'


def test_rewrite_on_exit_writes_a_clean_store(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\n# note\nb\t2\n')
	t = TSVZ.TSVZed(p, rewrite_on_exit=True, verbose=False)
	t['a'][1] = 'X'
	t.close()
	assert b'# note' not in _bytes(p) and TSVZ.readTabularFile(p) == {'a': ['a', 'X'], 'b': ['b', '2']}


def test_rewrite_on_load_compacts_a_clean_file(tmp_path):
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'a\t1\n# note\nb\t2\n')
	TSVZ.TSVZed(p, rewrite_on_load=True, verbose=False).close()
	assert _bytes(p) == b'a\t1\nb\t2\n'


def _damaged_gz(p):
	"""A .tsv.gz whose later rows no read reaches: a whole member, then bytes that do not decode, then a whole member."""
	_touch(p, gzip.compress(b'a\t1\n') + b'\x1f\x8b\x08garbage' + gzip.compress(b'b\t2\n'))


@pytest.mark.parametrize('option', ['rewrite_on_exit', 'rewrite_on_load'])
def test_an_automatic_rewrite_leaves_damage_alone_when_no_row_went_after_it(tmp_path, option):
	# Only memory's rows would be left of the file, and the bytes past the damage hold rows no read reached. A store with
	# nothing to add does not make that choice for the program: only an explicit call does.
	p = str(tmp_path / 'r.tsv.gz')
	_damaged_gz(p)
	before = _bytes(p)
	t = TSVZ.TSVZed(p, verbose=False, **{option: True})
	assert t._remake
	t.close()
	assert _bytes(p) == before


def test_rewrite_force_makes_a_file_with_damage_again_as_mapToFile_does(tmp_path):
	p = str(tmp_path / 'r.tsv.gz')
	_damaged_gz(p)
	t = TSVZ.TSVZed(p, verbose=False)
	assert t._remake and t.rewrite(force=True) is True
	t.close()
	assert gzip.decompress(_bytes(p)) == b'a\t1\n'


# --------------------------------------------------------------------------
# 5.6: a one-column store emptied by another process stays one column
# --------------------------------------------------------------------------
def _follower(p):
	"""A store whose writer does not tick: the test says when it follows the file."""
	return TSVZ.TSVZed(p, append_check_delay=60, verbose=False)


def _follow(t):
	t.checkExternalChanges()
	t.rewrite()


@pytest.mark.parametrize('emptied', ['delete', 'clear'])
def test_a_one_cell_set_after_another_store_emptied_a_one_column_file_is_a_row(tmp_path, emptied):
	# `bdel o0; async; aset a2`: the read found no line, so no column count, and the lone key was a deletion.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\n')
	t, b = _follower(p), _follower(p)
	if emptied == 'delete':
		del b['o0']
	else:
		b.clear()
	b.close()
	_follow(t)
	assert dict(t) == {} and t.correctColumnNum == 1
	t['a2'] = ['a2']
	assert dict(t) == {'a2': ['a2']}
	t.close()
	assert TSVZ.readTabularFile(p) == {'a2': ['a2']}


def test_a_one_cell_set_after_reload_of_an_emptied_one_column_file_is_a_row(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\n')
	t = _follower(p)
	_touch(p, b'')
	t.reload()
	t['a2'] = ['a2']
	t.close()
	assert _bytes(p) == b'a2\n'


def test_a_lone_key_after_another_store_emptied_a_wider_file_stays_a_delete(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\t1\n')
	t, b = _follower(p), _follower(p)
	b.clear()
	b.close()
	_follow(t)
	assert t.correctColumnNum == -1
	t['a2'] = ['a2']
	assert dict(t) == {}
	t.close()
	assert TSVZ.readTabularFile(p) == {}


@pytest.mark.parametrize('emptied', [b'', b'\n'])
def test_what_another_process_appends_to_an_emptied_one_column_file_sets_its_column_count(tmp_path, emptied):
	# Read on from where the store left off, at the one column it held, `y` was a row; a reopen takes two from `x`.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\n')
	t = _follower(p)
	_touch(p, emptied)
	_follow(t)
	with open(p, 'ab') as f:
		f.write(b'x\t1\ny\n')
	_follow(t)
	assert dict(t) == {'x': ['x', '1']} and t.correctColumnNum == 2
	t.close()
	assert TSVZ.readTabularFile(p, strict=False) == {'x': ['x', '1']}


def test_a_store_that_emptied_its_own_one_column_file_reads_what_another_process_appends_as_a_reopen_does(tmp_path):
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'o0\n')
	t = _follower(p)
	del t['o0']
	t.commitAppendToFile()
	assert _bytes(p) == b'' and t.correctColumnNum == 1
	with open(p, 'ab') as f:
		f.write(b'x\t1\ny\n')
	_follow(t)
	assert dict(t) == {'x': ['x', '1']} and t.correctColumnNum == 2
	t.close()


def test_correctColumnNum_1_on_an_empty_file_is_no_column_count(tmp_path):
	# 5.5: the argument is no fact of the file. Only a one-column file a store has read keeps its count through emptying.
	p = str(tmp_path / 'e.tsv')
	_touch(p, b'')
	t = TSVZ.TSVZed(p, correctColumnNum=1, verbose=False)
	assert t.correctColumnNum == -1
	t.close()


def test_a_header_mismatch_is_said_once_for_a_line_1_however_many_changes_follow(tmp_path, capfd):
	# A store that holds no row reads the whole file at each change while no keyed line gave it a column count; line 1 is
	# not its header, and 3.39 says that once for the line (5.07 said it at every change: 46 times for 45 appends).
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	for _ in range(5):
		with open(p, 'ab') as f:
			f.write(b'# n\n')
		_follow(t)
	assert dict(t) == {}
	with open(p, 'ab') as f:
		f.write(b'a\t1\n')
	_follow(t)
	assert dict(t) == {'a': ['a', '1']}
	t.close()
	assert capfd.readouterr().out.count('Header mismatch') == 1


def test_a_header_mismatch_is_said_again_for_another_line_1(tmp_path, capfd):
	# Once for a line, not once for the store: line 1 becomes another line that is not the header either.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'x\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	_touch(p, b'y\ny2\n')
	_follow(t)
	_touch(p, b'y\ny2\ny3\n')
	_follow(t)  # (line 1 is the same line: not said again)
	_touch(p, b'z\ny2\ny3\ny4\n')
	_follow(t)
	t.close()
	out = capfd.readouterr().out
	assert [out.count(line) for line in ("['x']", "['y']", "['z']")] == [1, 1, 1] and out.count('Header mismatch') == 3


def test_a_strict_delete_under_a_header_line_1_is_not_writes_nothing(tmp_path):
	# README: --x-strict makes the mismatch an error, exit 1, nothing written (the delete would have taken line 1 out).
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\nb\t1\n')
	status, out, err = _run('delete', p, 'a', '--x-header', 'id', '--x-strict')
	assert status == 1 and 'Header mismatch' in err
	assert _bytes(p) == b'a\nb\t1\n'


def test_a_line_1_that_only_contains_the_header_is_a_row_to_a_delete(tmp_path):
	# 3.39's containment would take `idx` for the header `id`; the --x-header rule is the same cells (_isHeaderLine).
	p = str(tmp_path / 's.tsv')
	_touch(p, b'idx\nb\n')
	assert _run('keys', p, '--x-header', 'id')[1] == 'idx\nb\n'
	# The next line has the same count, and a bare # keeps line 1's place, which a reader given id skips: at 5.07 b took
	# it, and that reader lost b. A strict one, which took idx for its header, finds none now, as at 5.07.
	_delete_reads_as_before(p, b'idx\nb\n', 'idx', b'#\nb\n', 'id', differ={
		'new-strict-H': 'raised', '339-strict-H': 'raised', 'zed-strict-H': 'raised', 'lite-H': 'raised'})
	assert _run('keys', p, '--x-header', 'id')[1] == 'b\n'


def test_a_strict_store_raises_at_a_header_mismatch_each_time_not_once(tmp_path):
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\n')
	for _ in range(2):
		with pytest.raises(ValueError, match='Header mismatch'):
			TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)


def test_a_store_that_holds_no_row_but_has_a_column_count_reads_only_what_follows(tmp_path, monkeypatch):
	# 5.07 read the whole file at each change of a store with no row (2M lines: 5 s a change, 0.01 s at 5.6).
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	assert t.correctColumnNum == 2 and dict(t) == {}
	whole = []
	real = t._readFrom
	monkeypatch.setattr(t, '_readFrom', lambda f, locked: whole.append(1) or real(f, locked))
	for i in range(3):
		with open(p, 'ab') as f:
			f.write(b'k%d\t1\n' % i)
		_follow(t)
	assert sorted(t) == ['k0', 'k1', 'k2'] and not whole
	t.close()


@pytest.mark.parametrize('text, row', [(b'id\n#_defaults_#\n', ['d']), (b'a\nb\t1\t2\n', ['d', '1'])])
def test_a_store_that_cleared_its_file_shapes_the_next_rows_at_the_count_a_reopen_takes(tmp_path, text, row):
	# The count at open (1, or 3) is not the cleared file's (`id\tv`: 2): a row set after the clear was shaped at the old
	# count, written as a deletion or with an empty cell at its end, and a reopen read it otherwise.
	p = str(tmp_path / 'c.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	t.clear()
	t['d'] = ['d', '1', '2']
	t.commitAppendToFile()
	t['d'] = row
	t.commitAppendToFile()
	mem = dict(t)
	t.close()
	r = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	assert dict(r) == mem and ('d' in r) == (len(row) == 2), _bytes(p)  # (a one-cell row is a deletion at two columns)
	r.close()


@pytest.mark.parametrize('data, kw, how', [
	(b'a\t1\n', {}, 'clear'), (b'x\na\t1\n', {'header': 'id'}, 'clear'), (b'x\ta\na\t1\n', {'header': 'id'}, 'clear'),
	(b'a\t1\n', {}, 'delete-force'), (b'a\t1\n', {}, 'delete-hard'), (b'a\t1\n', {}, 'delete-map'),
	(b'a\t1\n', {'correctColumnNum': 2}, 'clear')])
def test_a_store_a_write_left_with_no_row_takes_the_count_of_the_first_keyed_line_another_process_appends(tmp_path, data, kw, how):
	# A write that leaves a file with no keyed line leaves the store's old column count behind; a reopen reads at the count
	# of the next keyed line (here one cell: a row), and so must the store.
	p = str(tmp_path / 'w.tsv')
	_touch(p, data)
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, **kw)
	if how == 'clear':
		t.clear()
	else:
		del t['a']
		{'delete-force': lambda: t.rewrite(force=True), 'delete-hard': t.hardMapToFile, 'delete-map': t.mapToFile}[how]()
	with open(p, 'ab') as f:
		f.write(b'b\n')
	_follow(t)
	r = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, **kw)
	assert dict(t) == dict(r) and ('b' in r or how != 'clear')
	r.close()
	t.close()


@pytest.mark.parametrize('first', [b'', b'# n\n', b'id\n'])
def test_a_store_with_no_column_count_yet_takes_it_from_the_first_keyed_line_another_process_appends(tmp_path, first):
	p = str(tmp_path / 'w.tsv')
	_touch(p, first)
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	for add in (b'# m\n', b'a\n', b'b\t1\n'):
		with open(p, 'ab') as f:
			f.write(add)
		_follow(t)
	t.close()
	r = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	assert dict(t) == dict(r) and 'a' in r
	r.close()


# --------------------------------------------------------------------------
# 5.08: a delete leaves the other rows as every reader read them (the stand-in rule, _legacyDropLines)
# --------------------------------------------------------------------------
@pytest.mark.parametrize('text, H, key, door, written, differ', [
	# F1: the moved row's earlier line went as superseded, which a strict reader that drops the later narrower one read
	(b'id\tv\tw\na\nb\t1\t2\nb\t1\n', 'id', 'a', 'cli', b'id\tv\tw\nb\nb\t1\t2\nb\t1\n', None),
	(b'id\tv\tw\na\nb\t1\t2\nb\t1\n', 'id', 'a', 'lite', b'id\tv\tw\nb\nb\t1\t2\nb\t1\n', None),
	# F2 and F5: the moved row passed the defaults lines and a reset
	(b'id\tv\tw\na\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\n', 'id', 'a', 'cli',
	 b'id\tv\tw\nb\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\n', None),
	(b'id\tv\tw\na\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\nc\t1\n', 'id', 'a', 'cli',
	 b'id\tv\tw\nb\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\nc\t1\n', None),
	(b'id\tv\tw\na\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\nc\t1\n', 'id', 'a', 'lite',
	 b'id\tv\tw\nb\n#_defaults_#\t\tQ\n#_defaults_#\nb\t1\nc\t1\n', None),
	# the line 1 readers given a header skip: a stand-in at both width lines
	(b'id\na\t\nb\nb\t1\n', 'id\tv', 'a', 'cli', b'id\nb\t\nb\nb\t1\n', None),
	(b'a\nb\n', 'id', 'a', 'cli', b'#\nb\n', None),  # (the same count after: a bare # keeps line 1's place)
	(b'id\tv\n# n\n', 'id', 'zz', 'cli', b'id\tv\n# n\n', None),  # (5.6 wrote zz, a row to a reader given id)
	(b'a\nb\t1\n', 'id', 'a', 'cli', b'b\nb\t1\n', Q4),
	(b'a\t1\nb\n', 'id', 'a', 'cli', b'b\t\nb\n', None),
	(b'x\na\t\nb\n', 'id', 'a', 'cli', b'x\nb\t\nb\n', None),
	(b'id\na\t1\nb\n', 'id\tv', 'a', 'lite', b'id\nb\t\nb\n', None),
	# Q3 A: after a line 1 of one cell, no stand-in from a row with a value: the line just goes
	(b'id\na\t\n#_defaults_#\t\tQ\nb\t1\n', 'id\tv', 'a', 'cli', b'id\n#_defaults_#\t\tQ\nb\t1\n', Q3),
	# no header: a row moved above a defaults line changed a cell (5.6: TSVZedLite read b as [b, 1, Q])
	(b'a\n#_defaults_#\t\tQ\nb\t1\n', '', 'a', 'cli', b'b\n#_defaults_#\t\tQ\nb\t1\n', Q4),
	(b'a\n#_defaults_#\t\tQ\nb\t1\n', '', 'a', 'lite', b'b\n#_defaults_#\t\tQ\nb\t1\n', Q4),
	(b'a\n#_defaults_#\t\tQ\nb\t1\n', '', 'a', 'zed', b'b\n#_defaults_#\t\tQ\nb\t1\n', Q4),
	(b'a\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', '', 'a', 'zed', b'b\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', Q4),
	# 3.39's loose read cut b to its key at one column; at the count of a moved b\t\t1 it read it whole
	(b'a\nb\t\t1\n', '', 'a', 'cli', b'b\nb\t\t1\n', Q4),
	(b'a\nb\t\t1\n', '', 'a', 'lite', b'b\nb\t\t1\n', Q4),
	(b'a\nb\t\t1\n', '', 'a', 'zed', b'b\nb\t\t1\n', Q4),
	# tsvz-rs reads a lone key as a deletion: 5.6's b\n deleted b for it, b\t is a row to it (and here)
	(b'a\nb\t\n', '', 'a', 'cli', b'b\nb\t\n', None),
	(b'a\nb\t\n', '', 'a', 'lite', b'b\nb\t\n', None),
	(b'a\nb\t\n', '', 'a', 'zed', b'b\nb\t\n', None),
	# the next line has the same count: nothing stands in
	(b'a\nb\nc\t1\n', '', 'a', 'cli', b'b\nc\t1\n', None),
	(b'a\nb\nc\t1\n', '', 'a', 'zed', b'b\nc\t1\n', None),
])
def test_a_delete_leaves_the_other_rows_as_every_reader_read_them(tmp_path, text, H, key, door, written, differ):
	# 5.6 and 5.07 kept a reader's column count by moving a row up into the place of the line that set it, which is the
	# wrong place for readers that count from another line: no line moves now; a stand-in keeps the place.
	kwargs = {'strict': False} if door == 'lite' and H else {}
	_delete_reads_as_before(str(tmp_path / 'f.tsv'), text, key, written, H, door, differ, **kwargs)


@pytest.mark.parametrize('door', ['zed', 'cli', 'lite'])
@pytest.mark.parametrize('text, H, written', [
	# The store, given a header line 1 begins, reads at one column from a; 3.39's strict reader given no header reads at two
	# from line 1 and takes only b\t1. 5.08's commit compacted at the store's one column and dropped b\t1 as superseded: b was
	# lost to that reader (Call 3 of the 5.08 design: 2 + 2 cases at depth 3 of the sweep, 88 at depth 4). 5.09's commit
	# compacted nothing; 5.10's compacts for line 1's readers too (_legacyCompactReaders), and b\t1 stays.
	(b'id\tv\na\nb\t1\nb\t\t1\n', 'id\tv\tw', {'zed': b'id\tv\nb\nb\t1\nb\t\t1\n'}),
	(b'id\tv\na\nb\t1\nb\t1\t2\n', 'id\tv\tw', {'zed': b'id\tv\nb\nb\t1\nb\t1\t2\n'}),
	# the commit takes out a comment and a superseded line again (5.09 kept them, and a one-column file grew: N2); `tsvz
	# delete` and a TSVZedLite take out only the key's lines
	(b'a\n# n\nb\t1\nb\n', '', {'zed': b'b\nb\n', 'cli': b'b\n# n\nb\t1\nb\n'}),
])
def test_a_delete_commit_compacts_for_every_count_the_files_readers_read_at(tmp_path, door, text, H, written):
	kwargs = {'strict': False} if door == 'lite' and H else {}
	written = written.get(door, written.get('cli', written['zed']))
	_delete_reads_as_before(str(tmp_path / 'f.tsv'), text, 'a', written, H, door, None, **kwargs)


@pytest.mark.parametrize('door', ['zed', 'cli', 'lite'])
@pytest.mark.parametrize('text, written, differ', [
	# Line 1 names d, the only key that could stand in. 5.8 and 5.9 let nothing stand in, and 3.39's loose reader given q,
	# which counts from the place, went from [d] to [d, Y]. 5.9's first build let d stand in when any later line of it was as
	# wide as line 1; a rewrite then compacted at the one column the stand-in sets and dropped that line (the loss below),
	# and a line of another key between the stand-in and that line moved d after it for strict readers (the order test
	# below). Now d stands in when its next line comes first after the place and is as wide as line 1: every reader of line
	# 1 reads d deleted there and takes that line back before any other key, and a compaction keeps it for them (5.10).
	(b'd\tX\na\nd\tY\n', b'd\tX\nd\nd\tY\n', None),
	# (d's next line wider than line 1: 3.39's strict reader at two columns would not take it back; nothing stands in)
	(b'd\tX\na\nd\tY\tZ\n', b'd\tX\nd\tY\tZ\n', {'339-loose-H': 'cell'}),
	# (a defaults line first: 5.10 to 5.12 let nothing stand in; from 5.14 d stands in past a defaults line that holds a value)
	(b'd\tX\na\n#_defaults_#\tP\nd\tY\n', b'd\tX\nd\n#_defaults_#\tP\nd\tY\n', None),
])
def test_line_1s_key_stands_in_when_its_next_line_is_as_wide_as_line_1(tmp_path, door, text, written, differ):
	kwargs = {'strict': False} if door == 'lite' else {}
	_delete_reads_as_before(str(tmp_path / 'f.tsv'), text, 'a', written, 'q', door, differ, **kwargs)


def _door_deletes_then_rewrites(p, door, H):
	"""Delete a under H through ``door``, then a store given H rewrites the file: 'zedq' (the delete and the rewrite meet in the
	writer thread), 'zedcq' (the delete is committed first) or 'cliw' (``tsvz --x-header H delete``, then a TSVZed given H
	rewrites)."""
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'cliw':
			assert _run('--x-header', H, 'delete', p, 'a')[0] == 0
		t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
		if door != 'cliw':
			del t['a']
		if door == 'zedcq':
			t.commitAppendToFile()
		t.hardMapToFile()
		t.close()


@pytest.mark.parametrize('door', ['zedq', 'zedcq', 'cliw'])
@pytest.mark.parametrize('H', ['q', 'id\tv'])
@pytest.mark.parametrize('text', [b'b\t\t1\na\nb\t\t1\nb\t1\n', b'd\tX\tW\na\nd\t\tY\nd\tY\n'])
def test_a_delete_under_a_header_then_a_rewrite_loses_no_row_to_a_strict_reader_given_no_header(tmp_path, door, H, text):
	# Review round 1 of 5.9 (N1): line 1's own key standing in for the deleted line made the rewrite's compaction, at the one
	# column the stand-in sets, drop the as-wide line as superseded: b was lost to 5.9's strict readTabularFile, a strict
	# TSVZed and 3.39's strict reader (b\t\t1 / b\nb\t1 were all that was left). 5.8's bytes keep both lines.
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	readers = [('new', functools.partial(TSVZ.readTabularFile, strict=True, verbose=False)),
		('339', functools.partial(TSVZ_old.readTabularFile, strict=True, verbose=False))]
	before = {name: set(read(p)) for name, read in readers}
	_door_deletes_then_rewrites(p, door, H)
	for name, read in readers:
		assert set(read(p)) >= before[name] - {'a'}, (name, _bytes(p))
	t = TSVZ.TSVZed(p, strict=True, verbose=False, append_check_delay=60, createIfNotExist=False, rewrite_on_load=False)
	try:
		assert set(t) >= set(before['new']) - {'a'}, _bytes(p)
	finally:
		t.close()
	# (5.10: line 1's key stands in, its next line as wide as line 1, and the rewrite keeps that line for line 1's readers)
	assert _bytes(p) == {b'b\t\t1\na\nb\t\t1\nb\t1\n': b'b\t\t1\nb\nb\t\t1\nb\t1\n',
						 b'd\tX\tW\na\nd\t\tY\nd\tY\n': b'd\tX\tW\nd\nd\t\tY\nd\tY\n'}[text]


def _rewrite_reads_as_before(p, text, H, written, door, differ=None):
	"""``door`` on the file ``text`` under the header ``H``: 'w0' (a TSVZed given H rewrites it: hardMapToFile), 'rf' (the
	same with rewrite(force=True)), or a delete of a and a rewrite (_door_deletes_then_rewrites: 'zedq', 'zedcq', 'cliw').
	The file is then ``written``, and every reader (_every_reader) reads it as before, a gone, in the same key order, but
	for ``differ``, {reader: verdict}."""
	_touch(p, text)
	readers = _every_reader(H, text.decode().split('\n')[0])
	before = {name: read(p) for name, read in readers}
	_touch(p, text)
	if door in ('w0', 'rf'):
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
			t.hardMapToFile() if door == 'w0' else t.rewrite(force=True)
			t.close()
	else:
		_door_deletes_then_rewrites(p, door, H)
	assert _bytes(p) == written
	keys = ['a'] if door not in ('w0', 'rf') else []
	verdicts = {}
	for name, read in readers:
		after = read(p)
		v = _reader_verdict(before[name], after, keys)
		if v == 'ok' and [k for k in before[name] if k not in keys] != [k for k in after if k not in keys]:
			v = 'order'
		if v not in (None, 'ok'):
			verdicts[name] = v
	assert verdicts == (differ or {})


@pytest.mark.parametrize('door', ['w0', 'rf'])
@pytest.mark.parametrize('text, H, written', [
	# W1 (5.6 to 5.9): another program widened line 1. The store follows the widening and reads three columns, as every
	# reader given no header does; its rewrite compacted at the count of the line after line 1 (two), where b\t\t1 is
	# superseded, and strict readers given no header, which read three columns and drop b\t1, lost b. 5.10 compacts for
	# line 1's readers too: nothing here can go.
	(b'id\tv\tw\nb\t1\nb\t\t1\nb\t1\n', 'id\tv', b'id\tv\tw\nb\t1\nb\t\t1\nb\t1\n'),
	(b'id\tv\tw\nb\t1\nb\t\t1\nb\t1\n', 'id', b'id\tv\tw\nb\t1\nb\t\t1\nb\t1\n'),
	# (the line after line 1 of one cell: 5.9 compacted at one column, where b\t1 supersedes b\t1\t2)
	(b'id\tv\tw\nb\nb\t1\t2\nb\t1\n', 'id\tv', b'id\tv\tw\nb\nb\t1\t2\nb\t1\n'),
	# what every reader count lets go still goes
	(b'id\tv\tw\nb\t1\t2\n# n\nb\t3\t4\nc\t1\t2\nc\t\n', 'id\tv', b'id\tv\tw\nb\t3\t4\n'),
])
def test_a_rewrite_by_a_store_whose_line_1_widens_its_header_keeps_what_line_1s_readers_take(tmp_path, door, text, H, written):
	_rewrite_reads_as_before(str(tmp_path / 'f.tsv'), text, H, written, door)


@pytest.mark.parametrize('door', ['zedq', 'zedcq', 'cliw'])
@pytest.mark.parametrize('text, H, written', [
	# R2 (5.07 to 5.9): b stands in for a (no row with a value before the place names it) and sets the store's count to one;
	# the rewrite compacted there, b\t1 superseded b\t\t1, and strict readers given no header, which read three columns
	# from line 1, lost b
	(b'a\t\t1\na\nb\t\t1\nb\t1\n', 'id', {'zed': b'a\t\t1\nb\nb\t\t1\nb\t1\n', 'cliw': b'b\t\t\nb\nb\t\t1\nb\t1\n'}),
	(b'a\t\t1\na\nb\t\t1\nb\t1\n', 'id\tv', {'zed': b'a\t\t1\nb\nb\t\t1\nb\t1\n', 'cliw': b'b\t\t\nb\nb\t\t1\nb\t1\n'}),
	# (5.10 and 5.11: e stood in, and readers given q, which count from the stand-in's place, listed e before d. Line 1's
	# key d is tried first now, its next line coming first after the place and as wide as line 1: no order changes)
	(b'd\tX\tW\na\nd\t\tY\ne\t1\t2\ne\t1\n', 'q', {'zed': b'd\tX\tW\nd\nd\t\tY\ne\t1\t2\ne\t1\n',
															'cliw': b'd\tX\tW\nd\nd\t\tY\ne\t1\t2\ne\t1\n'}),
])
def test_a_delete_under_a_header_then_a_rewrite_keeps_what_line_1s_readers_take(tmp_path, door, text, H, written):
	# As in 5.08 and 5.09, and not the rewrite's: a store given H reads line 1 as its header, so its delete takes out the a
	# after it, which readers given no header read as a's deletion: they now show line 1's a.
	made = {name: 'ok+made' for name in ('cmd', 'new-strict-plain', 'new-loose-plain', '339-strict-plain', '339-loose-plain',
										 'zed-loose-plain', 'zed-strict-plain', 'lite-plain')}
	differ = {'zedq': made, 'zedcq': made}.get(door, {}) if text.startswith(b'a') else {}
	_rewrite_reads_as_before(str(tmp_path / 'f.tsv'), text, H, written['cliw' if door == 'cliw' else 'zed'], door, differ)


def test_a_one_column_store_that_updates_and_deletes_keeps_its_file_small(tmp_path):
	# N2 (5.9): a delete's commit compacted nothing, and each rewrote the whole file: 4,000 rounds of an update and a delete
	# left 4,056 lines and took 82 s (quadratic). 5.10's commit compacts again, for every count the file's readers read at.
	p = str(tmp_path / 'f.tsv')
	_touch(p, ''.join('k%d\n' % i for i in range(20)).encode() + b''.join(b'v%d\t0\n' % i for i in range(3)))
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, rewrite_on_load=False)
	try:
		for i in range(200):
			t['v%d' % (i % 3)] = ['v%d' % (i % 3), str(i + 1)]
			del t['k%d' % i]
			t['k%d' % (i + 20)] = ['k%d' % (i + 20)]
			t.commitAppendToFile()
		mem = {key: list(row) for key, row in t.items()}
	finally:
		t.close()
	assert _bytes(p).count(b'\n') <= 20 + 2 * 3 + 1
	assert {key: list(row) for key, row in TSVZ.readTabularFile(p, strict=False, verbose=False).items()} == mem


@pytest.mark.parametrize('door', ['cli', 'lite', 'zed'])
@pytest.mark.parametrize('H', ['q', 'id\tv'])
def test_a_delete_under_a_header_keeps_the_key_order_every_strict_reader_given_no_header_lists(tmp_path, door, H):
	# Review round 1 of 5.9 (N1): d's later line that the stand-in was taken from need not be the as-wide one (`d\tY` here,
	# narrower than line 1), and strict readers take d again only at the as-wide line, after e: they listed e before d.
	p = str(tmp_path / 'f.tsv')
	text = b'd\tX\tW\na\nd\tY\ne\t1\t2\nd\t\tY\n'
	_touch(p, text)
	readers = [('new', functools.partial(TSVZ.readTabularFile, strict=True, verbose=False)),
		('339', functools.partial(TSVZ_old.readTabularFile, strict=True, verbose=False))]
	before = {name: list(read(p)) for name, read in readers}
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'cli':
			assert _run('--x-header', H, 'delete', p, 'a')[0] == 0
		else:
			t = TSVZ.TSVZedLite(p, header=H, verbose=False, strict=False) if door == 'lite' else TSVZ.TSVZed(
				p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
			del t['a']
			if door == 'zed':
				t.commitAppendToFile()
			t.close()
	for name, read in readers:
		assert list(read(p)) == [k for k in before[name] if k != 'a'], (name, _bytes(p))



@pytest.mark.parametrize('order', ['pause after open', 'commit first', 'plain'])
@pytest.mark.parametrize('rewrite', ['hardMapToFile', 'rewrite', 'none'])
@pytest.mark.parametrize('text, written', [
	(b'id\n# n\na\n', b'id\tv\n'),
	(b'id\n# n\na\nb\t1\n', b'id\tv\nb\t1\n'),
])
def test_a_rewrite_with_a_queued_one_column_delete_widens_line_1_whatever_committed_first(tmp_path, order, rewrite, text, written):
	# 5.6 and 5.07 decided the widening on the lines with the queued delete's key still in them, where a lone `a` is a row
	# of a one-column file that a widened line 1 would lose: id\n when the delete was still queued, id\tv\n when the writer
	# thread's tick had committed it first. With a gone nothing is lost, so a rewrite asked for widens line 1 in every
	# order; the delete's own commit widens nothing (as in every version), so its other readers read line 1 as before; it
	# compacts (5.10, for line 1's readers too): the comment goes. (5.11: b stands in for a, so the store, which counts from
	# the line after line 1, keeps its count: Q-A.)
	if rewrite == 'none':
		written = {b'id\n# n\na\n': b'id\n', b'id\n# n\na\nb\t1\n': b'id\nb\nb\t1\n'}[text]
	p = str(tmp_path / 'q.tsv')
	_touch(p, text)
	before = TSVZ.readTabularFile(p, strict=True, verbose=False)
	t = TSVZ.TSVZed(p, header='id\tv', strict=False, verbose=False, append_check_delay=60)
	if order == 'pause after open':
		time.sleep(0.3)  # (the writer thread's first ticks done: the delete stays queued until the rewrite)
	del t['a']
	if order == 'commit first':
		t.commitAppendToFile()
	if rewrite == 'rewrite':
		t.rewrite(force=True)
	elif rewrite == 'hardMapToFile':
		t.hardMapToFile()
	else:
		t.commitAppendToFile()
	t.close()
	assert _bytes(p) == written
	after = TSVZ.readTabularFile(p, strict=True, verbose=False)  # (a strict reader given no header keeps every other row)
	assert set(after) == set(before) - {'a'}


def test_a_callers_check_looks_at_the_file_even_when_a_change_was_noted(tmp_path, monkeypatch):
	# The follow sweep (ap1.py, 7680 runs on a disk directory) missed 3 to 9 appends at 5.07, 0 in 4 x 7680 now: the writer
	# thread's tick can be following the file as another process's append lands, and clears deSynced on the bytes it saw.
	# A caller's checkExternalChanges() that returned at once on deSynced missed the rest until the next change; it now
	# asks the file each time, on the writer thread, after any tick under way. (The race itself is timing; this pins the call.)
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'x\nb\n')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, strict=False)
	asked = []
	real = t._checkExternalChanges
	t._checkExternalChanges = lambda: (asked.append(1), real())[1]
	try:
		t.deSynced = True
		t.checkExternalChanges()
		assert asked  # (the call asked; a tick may ask too)
	finally:
		del t._checkExternalChanges
		t.close()


def _append_through(writer, p, row):
	"""Append ``row`` under the header ``id<TAB>v`` through one of the writers."""
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if writer == 'TSVZed':
			t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
			t[row[0]] = row
			t.commitAppendToFile()
			t.close()
		elif writer == 'TSVZedLite':
			t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False, strict=False)
			t[row[0]] = row
			t.close()
		elif writer == 'tsvz set':
			assert _run('--x-header', 'id\tv', 'set', p, *row)[0] == 0
		else:
			TSVZ.appendTabularFile(p, row, header='id\tv', strict=False)


@pytest.mark.parametrize('writer', ['TSVZed', 'TSVZedLite', 'tsvz set', 'appendTabularFile'])
@pytest.mark.parametrize('line1, width', [('id\tv\tw\t', 4), ('id\tv\t\t', 4), ('id\tv\t', 3), ('id\tv\tw', 3), ('id\tv', 2)])
@pytest.mark.parametrize('row', [['c', '4', '5'], ['c', '4']])
def test_every_writer_pads_an_appended_row_to_the_cells_line_1_counts(tmp_path, writer, line1, width, row):
	# A line 1 that holds the header given, or widens it, with empty cells at its end (a spreadsheet's unnamed last column):
	# a strict reader given no header counts them, and dropped a narrower row. One rule (_legacyAppendWidth) for every writer;
	# 5.07 had it for TSVZed's widened line 1 only.
	p = str(tmp_path / 'w.tsv')
	_touch(p, (line1 + '\na\t1\t2\n').encode())
	_append_through(writer, p, row)
	assert _bytes(p).split(b'\n')[2] == '\t'.join(row + [''] * (width - len(row))).encode()
	for mod in (TSVZ, TSVZ_old):
		if mod is TSVZ_old and len(row) > width:
			continue
		got = mod.readTabularFile(p, strict=True, verbose=False)
		assert [cell for cell in got['c'] if cell] == row, mod.__name__
	got = TSVZ.readTabularFile(p, header='id\tv', strict=False, verbose=False)
	assert [cell for cell in got['c'] if cell] == row


def test_a_store_emptied_after_a_rewrite_follows_an_append_at_the_count_its_file_says(tmp_path):
	# 5.07's rewrite noted the column count as settled (_widthOpen) though the store's count came from its header, line 1
	# being a comment: emptied, the store then read b\t2 at two columns, where a reopen reads the file's three.
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'# n\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	t['a'] = ['a', '', '1']
	t.commitAppendToFile()
	t.hardMapToFile()
	del t['a']
	t.commitAppendToFile()
	with open(p, 'ab') as f:
		f.write(b'b\t2\n')
	_follow(t)
	r = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	try:
		assert dict(t) == dict(r) == {'b': ['b', '2', '']} and t.correctColumnNum == r.correctColumnNum == 3
	finally:
		r.close()
		t.close()

# --------------------------------------------------------------------------
# 5.6: tsvz and TSVZedLite delete in a one-column file
# --------------------------------------------------------------------------
@pytest.mark.parametrize('text, keys, H, expected', [
	(b'a\nb\nc\n', 'b', '', b'a\nc\n'),
	(b'a\nb\nc\nb\n', 'b', '', b'a\nc\n'),  # (every line of the key)
	(b'a\nb\nc\n', ['a', 'c'], '', b'b\n'),
	(b'a\nb\n', ['a', 'b'], '', b''),
	(b'a\nb\n', 'zz', '', b'a\nb\n'),  # (no key, no line: the file is left as it is)
	(b'a\nb\t1\nc\n', 'a', '', b'c\nb\t1\nc\n'),  # (the one column stays: c stands in for a, no line moves)
	(b'# note\na\nb\n', 'a', '', b'# note\nb\n'),  # (only that key's lines go)
	(b'id\na\nb\n', 'a', 'id', b'id\nb\n'),
	(b'', 'a', '', b''),  # (a lone key written here would be a row: nothing to delete)
])
def test_tsvz_delete_in_a_one_column_file_takes_the_keys_lines_out(tmp_path, text, keys, H, expected):
	_delete_reads_as_before(str(tmp_path / 'o.tsv'), text, keys, expected, H)


def test_tsvz_delete_of_a_missing_one_makes_no_row(tmp_path):
	p = str(tmp_path / 'o.tsv')
	assert _run('delete', p, 'a')[0] == 0
	assert TSVZ.readTabularFile(p) == {} and _run('has', p, 'a')[0] == 3


def test_tsvz_bulk_delete_in_a_one_column_file(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\n')
	assert _run('delete', p, '-', stdin='a\nc\n')[0] == 0
	assert _bytes(p) == b'b\n'


@pytest.mark.parametrize('argv, printed, expected', [
	(('pop', '{p}', 'b'), 'b\n', b'a\nc\n'),
	(('popitem', '{p}'), 'c\n', b'a\nb\n'),
	(('popitem', '{p}', 'first'), 'a\n', b'b\nc\n'),
])
def test_tsvz_pop_in_a_one_column_file_takes_the_keys_lines_out(tmp_path, argv, printed, expected):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\n')
	assert _run(*[arg.format(p=p) for arg in argv])[:2] == (0, printed)
	assert _bytes(p) == expected


def test_tsvz_delete_in_a_compressed_one_column_file(tmp_path):
	p = str(tmp_path / 'o.tsv.gz')
	_touch(p, gzip.compress(b'a\nb\nc\n'))
	assert _run('delete', p, 'b')[0] == 0
	assert list(TSVZ.readTabularFile(p)) == ['a', 'c']


def test_tsvz_delete_at_two_columns_still_appends_one_line(tmp_path):
	p = str(tmp_path / 't.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	assert _run('delete', p, 'a')[0] == 0
	assert _bytes(p) == b'a\t1\nb\t2\na\n'


def test_tsvz_delete_of_every_key_of_a_compressed_one_column_file(tmp_path):
	p = str(tmp_path / 'o.tsv.gz')
	_touch(p, gzip.compress(b'a\nb\n'))
	assert _run('delete', p, 'a', 'b')[0] == 0
	assert TSVZ.readTabularFile(p) == {}
	assert _run('set', p, 'c')[0] == 0
	assert list(TSVZ.readTabularFile(p)) == ['c']


def test_tsvz_delete_of_the_defaults_key_in_a_one_column_file_still_resets_them(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\n')
	assert _run('delete', p, '#_defaults_#')[0] == 0
	assert _bytes(p) == b'a\n#_defaults_#\n'


def test_a_handler_deletes_in_a_one_column_file(tmp_path, served):
	if not hasattr(__import__('socket'), 'AF_UNIX'):
		pytest.skip('Unix sockets')
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\nd\n')
	served(p)
	assert _run('delete', p, 'b')[0] == 0
	assert _run('has', p, 'b')[0] == 3
	assert _run('pop', p, 'c')[:2] == (0, 'c\n')
	assert _run('set', p, 'e')[0] == 0  # (queued behind nothing the drop could lose)
	assert _run('delete', p, 'e')[0] == 0  # (the row it just queued is in the file first)
	assert _run('keys', p)[1] == 'a\nd\n'
	assert _bytes(p) == b'a\nd\n'


@pytest.mark.parametrize('how', ['del', 'pop', 'popitem', 'lone'])
def test_tsvzedlite_delete_in_a_one_column_file(tmp_path, how):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	key = 'c' if how == 'popitem' else 'b'
	if how == 'del':
		del t['b']
	elif how == 'pop':
		assert t.pop('b') == ['b']
	elif how == 'popitem':
		assert t.popitem() == ('c', ['c'])
	else:
		_touch(p, b'a\nb\t1\nc\n')
		t.close()
		t = TSVZ.TSVZedLite(p, strict=False)
		del t['b']
	assert key not in t and 'a' in t and t['a'] == ['a']  # (read at its offset: the offsets moved)
	t.close()
	assert key.encode() not in _bytes(p)
	assert list(TSVZ.readTabularFile(p, strict=False)) == [k for k in 'abc' if k != key]


def test_tsvzedlite_keeps_its_offsets_and_memory_rows_after_a_one_column_delete(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	t['#note'] = ['#note', 'x']
	del t['a']
	assert t['b'] == ['b'] and t['c'] == ['c'] and t['#note'] == ['#note', 'x']
	t['d'] = ['d']  # (appended after what is left, not over it)
	assert t['d'] == ['d'] and t['c'] == ['c']
	t.close()
	assert _bytes(p) == b'b\nc\nd\n'


def test_tsvzedlite_takes_a_one_cell_row_in_a_one_column_file(tmp_path):
	# It knew no column count until a read at an offset, so the row was a delete of a key it did not hold.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	assert t.correctColumnNum == 1
	t['b'] = ['b']
	assert t['b'] == ['b']
	t.close()
	assert _bytes(p) == b'a\nb\n'


def test_tsvzedlite_delete_in_a_compressed_one_column_file(tmp_path):
	p = str(tmp_path / 'o.tsv.gz')
	_touch(p, gzip.compress(b'a\nb\nc\n'))
	t = TSVZ.TSVZedLite(p, strict=False)
	del t['b']
	assert list(t) == ['a', 'c']
	t.close()
	assert list(TSVZ.readTabularFile(p)) == ['a', 'c']


def test_tsvzedlite_delete_at_two_columns_still_appends_one_line(tmp_path):
	p = str(tmp_path / 't.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	del t['a']
	t.close()
	assert TSVZ.readTabularFile(p) == {'b': ['b', '2']} and _bytes(p).startswith(b'a\t1\nb\t2\n')


def test_tsvzedlite_switchFile_takes_the_new_files_column_count(tmp_path):
	one, two = str(tmp_path / 'o.tsv'), str(tmp_path / 't.tsv')
	_touch(one, b'a\nb\n')
	_touch(two, b'x\t1\ny\t2\n')
	t = TSVZ.TSVZedLite(one, strict=False)
	assert t.correctColumnNum == 1
	t.switchFile(two)
	assert t.correctColumnNum == -1
	t.switchFile(one)
	assert t.correctColumnNum == 1
	del t['a']
	t.close()
	assert _bytes(one) == b'b\n'


# --------------------------------------------------------------------------
# 5.6: a rewrite widens line 1 to the header the program gives
# --------------------------------------------------------------------------
WIDE = 'id\tv\tw'


def _widened(p, header=WIDE, how='hardMapToFile', **kwargs):
	"""The store of ``p`` opened with ``header`` and rewritten, still open."""
	t = TSVZ.TSVZed(p, header=header, verbose=False, append_check_delay=60, **kwargs)
	if how == 'rewrite':
		assert t.rewrite(force=True) is True
	else:
		getattr(t, how)()
	return t


@pytest.mark.parametrize('how', ['hardMapToFile', 'mapToFile', 'rewrite'])
def test_a_rewrite_widens_line_1_to_the_header_the_program_gives(tmp_path, capsys, how):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = _widened(p, how=how)
	assert t['a'][2] == '' and t.correctColumnNum == 3  # (no IndexError on the new column, no reopen needed)
	t.close()
	assert _bytes(p) == b'id\tv\tw\na\t1\t\nb\t2\t\n'
	capsys.readouterr()
	t = TSVZ.TSVZed(p, header=WIDE, verbose=False)
	assert dict(t) == {'a': ['a', '1', ''], 'b': ['b', '2', '']}
	t.close()
	assert 'Header mismatch' not in capsys.readouterr().out


@pytest.mark.parametrize('strict', [False, True], ids=['loose', 'strict'])
@pytest.mark.parametrize('header', [WIDE, ''], ids=['header', 'no header'])
def test_every_reader_keeps_the_rows_after_line_1_is_widened(tmp_path, strict, header):
	# Line 1 alone made a strict reader drop every row narrower than the new count, so the rows are padded with it.
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\n#_defaults_#\tP\nb\t\nc\t3\n')
	want = {'a': ['a', '1', ''], 'c': ['c', '3', '']}
	_widened(p).close()
	assert b'#_defaults_#\tP\t\n' in _bytes(p)  # (the defaults line is padded as the rows are)
	rows = dict(TSVZ.readTabularFile(p, header=header, strict=strict))
	rows.pop('id', None)
	assert rows == want


def test_widening_keeps_wider_rows_deletions_comments_and_defaults_as_they_read(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\t2\t3\n# note\nb\t\nc\t3\n#_defaults_#\tP\td\ne\t\t4\n')
	t = _widened(p)
	memory = dict(t)
	t.close()
	assert memory == {'a': ['a', '1', '2', '3'], 'c': ['c', '3', ''], 'e': ['e', 'P', '4']}
	assert dict(TSVZ.readTabularFile(p, header=WIDE)) == memory


@pytest.mark.parametrize('suffix, d, line', [('.csv', b',', b'id,v\na,1\n'), ('.psv', b'|', b'id|v\na|1\n'),
											 ('.nsv', b'\0', b'id\0v\na\x001\n')])
def test_widening_in_the_other_delimiters(tmp_path, suffix, d, line):
	p = str(tmp_path / ('h' + suffix))
	_touch(p, line)
	_widened(p, header=d.decode().join(['id', 'v', 'w'])).close()
	assert _bytes(p) == d.join([b'id', b'v', b'w']) + b'\n' + d.join([b'a', b'1', b'']) + b'\n'


def test_widening_a_compressed_file(tmp_path):
	p = str(tmp_path / 'h.tsv.gz')
	_touch(p, gzip.compress(b'id\tv\na\t1\n'))
	t = _widened(p)
	assert t['a'] == ['a', '1', '']
	t.close()
	assert gzip.decompress(_bytes(p)) == b'id\tv\tw\na\t1\t\n'


def test_widening_a_file_with_crlf_lines_and_a_byte_order_mark(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'\xef\xbb\xbfid\tv\r\na\t1\r\n')
	_widened(p).close()
	assert TSVZ.readTabularFile(p, header=WIDE) == {'a': ['a', '1', '']}
	assert _bytes(p).splitlines()[0] == b'id\tv\tw'


def test_widening_writes_what_memory_changed_and_what_is_queued(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header=WIDE, verbose=False, append_check_delay=60)
	t['a'][1] = 'X'
	t['c'] = ['c', '1', '2']
	t['#note'] = ['#note', 'memory only']
	t.hardMapToFile()
	assert t['c'] == ['c', '1', '2'] and t['b'] == ['b', '2', ''] and t['#note'] == ['#note', 'memory only']
	t.close()
	assert TSVZ.readTabularFile(p, header=WIDE) == {'a': ['a', 'X', ''], 'b': ['b', '2', ''], 'c': ['c', '1', '2']}


@pytest.mark.parametrize('text, header', [
	(b'a\t1\nb\t2\n', WIDE),  # (a row: 5.4 wrote over it, and a reader given no header lost it)
	(b'idaho\tvalue\na\t1\n', WIDE),  # (the old containment rule takes this for `id\tv`: a loose match is no header)
	(b'id\tx\na\t1\n', WIDE),
	(b'id\tv\tw\ta\nb\t1\n', WIDE),  # (a wider line 1: writes never cut)
	(b'id\tv\tw\na\t1\t2\n', WIDE),
	(b'\na\t1\n', WIDE),  # (the empty line that stands for a header: not the start of this one)
])
def test_a_rewrite_leaves_a_line_1_that_is_not_the_start_of_the_header(tmp_path, text, header):
	p = str(tmp_path / 'h.tsv')
	_touch(p, text)
	_widened(p, header=header).close()
	assert _bytes(p).split(b'\n')[0] == text.split(b'\n')[0]


def test_a_header_not_verified_is_not_taken_for_line_1(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\n')
	_widened(p, verifyHeader=False).close()
	assert _bytes(p).split(b'\n')[0] == b'id\tv'


def test_line_1_widens_once_and_a_narrower_program_leaves_it(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\na\t1\n')
	_widened(p).close()
	first = _bytes(p)
	_widened(p).close()
	assert _bytes(p) == first
	_widened(p, header='id\tv').close()  # (a program still on the old header: never cut)
	assert _bytes(p).split(b'\n')[0] == b'id\tv\tw'


def test_a_one_column_file_with_lone_rows_is_not_widened_and_says_why(tmp_path, capsys):
	# A row with no value reads as a deletion at two columns or more: widening would delete every lone key.
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\na\nb\n')
	t = _widened(p, header='id\tv')
	assert dict(t) == {'a': ['a'], 'b': ['b']}
	t.close()
	assert _bytes(p) == b'id\na\nb\n'
	assert 'not widened' in capsys.readouterr().err


def test_a_one_column_header_widens_when_every_row_holds_a_value(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\na\t1\nb\t2\n')
	t = _widened(p, header='id\tv')
	assert dict(t) == {'a': ['a', '1'], 'b': ['b', '2']}
	t.close()
	assert _bytes(p) == b'id\tv\na\t1\nb\t2\n'


def test_a_one_column_file_made_again_under_a_wider_header_keeps_its_lone_rows(tmp_path):
	# The header went in whole, so the lone keys read back as deletions: `id\tv\na\nb\n` reads {}.
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\na\nb\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	os.remove(p)
	t.hardMapToFile()
	t.close()
	assert list(TSVZ.readTabularFile(p, header='id\tv', strict=False)) == ['a', 'b']


# --------------------------------------------------------------------------
# 5.6 fix round: a delete changes no other row; the clean-store rewrite; Lite's memory; strict follows a widening
# --------------------------------------------------------------------------
def _norm(rows):
	"""The rows of a read as the file's readers agree on them: no empty cell at a row's end, no '#_defaults_#' row (what a
	bare defaults line is at one column: it is a reset at two or more)."""
	out = {}
	for key, row in rows.items():
		row = list(row)
		while len(row) > 1 and not row[-1].strip():
			row.pop()
		if key != '#_defaults_#':
			out[key] = row
	return out


DROP_SHAPES = [
	# (name, file, the key deleted)
	('a defaults line, then a row', b'a\n#_defaults_#\tP\nb\t\t1\n', 'a'),
	('a wider defaults line', b'a\n#_defaults_#\tP\tQ\tR\nb\t\t1\n', 'a'),
	('a wider row, then the defaults', b'a\nc\t1\t2\t3\n#_defaults_#\tP\nb\t\t1\n', 'a'),
	('rows after the defaults', b'a\nc\t1\t2\t3\n#_defaults_#\tP\nb\t\t1\nd\t\t2\n', 'a'),
	('a lone key after the defaults', b'a\n#_defaults_#\tP\nb\nc\t\t1\n', 'a'),
	('a bare defaults line', b'a\nc\t1\t2\t3\n#_defaults_#\nb\t4\t5\n', 'a'),
	('empty cells at the end of a row', b'a\n#_defaults_#\tD\tE\tE\ne\tP\tx\t\t \n', 'a'),
	('a whitespace value', b'c\nb\t \n', 'c'),
	('a whitespace value after the defaults', b'e\n#_defaults_#\tD\tD\t\na\t \tP\n', 'e'),
	# The first line left was no wider than any row, so 5.6 moved no row; a strict reader still dropped the defaults line
	# that is narrower than it, and c went from [c, P, 3] to [c, '', 3].
	('no row moves, a narrower defaults line', b'a\nb\t1\t2\n#_defaults_#\tP\nc\t\t3\n', 'a'),
	# A bare defaults line is a row at one column and a reset at two: left, it reset the defaults for the rows after it.
	('a bare defaults line after a defaults line', b'a\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', 'a'),
	('a bare defaults line, a row moves', b'a\nc\t1\t2\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', 'a'),
]


BARE_AFTER_DEFAULTS = ('a bare defaults line after a defaults line', 'a bare defaults line, a row moves')


def _delete_through(door, p, key):
	"""Delete ``key`` through a door (the CLI, TSVZedLite, TSVZed); return the store's memory, None for the CLI."""
	if door == 'cli':
		assert _run('delete', p, key)[0] == 0
		return None
	if door == 'lite':
		t = TSVZ.TSVZedLite(p, strict=False)
		del t[key]
		mem = {k: list(t[k]) for k in t}
		t.close()
		fresh = TSVZ.TSVZedLite(p, strict=False)
		assert mem == {k: list(fresh[k]) for k in fresh}  # (what a fresh open of the file holds)
		fresh.close()
		return mem
	t = TSVZ.TSVZed(p, verbose=False, rewrite_on_load=False, append_check_delay=0.001)
	del t[key]
	mem = dict(t)
	t.close()
	return mem


@pytest.mark.parametrize('door', ['cli', 'lite', 'tsvzed'])
@pytest.mark.parametrize('name,data,key', DROP_SHAPES, ids=[s[0] for s in DROP_SHAPES])
def test_a_delete_in_a_one_column_file_changes_no_other_row(tmp_path, door, name, data, key):
	# `a\n#_defaults_#\tP\nb\t\t1\n`, `tsvz delete f a` left `b\t\t1\n#_defaults_#\tP\n`: b went from [b, P, 1] to [b, '', 1].
	# Since 5.08 no row moves: a stand-in keeps the first line's place (_legacyDropLines); for loose and strict readers.
	if door == 'tsvzed' and name in BARE_AFTER_DEFAULTS:
		pytest.skip("TSVZed's own read takes the bare line for a reset at one column, as 5.5's did (limitations.md): its memory differs before any delete")
	p = str(tmp_path / 'o.tsv')
	_touch(p, data)
	before = [_norm(TSVZ.readTabularFile(p, strict=strict)) for strict in (False, True)]
	mem = _delete_through(door, p, key)
	for strict, was in zip((False, True), before):
		was.pop(key)
		assert _norm(TSVZ.readTabularFile(p, strict=strict)) == was
	if door == 'tsvzed':  # (TSVZedLite reads a row at its offset with the defaults the file ends with: its memory is a fresh open's)
		assert _norm(mem) == before[0]


@pytest.mark.parametrize('text, written, differ', [
	(b'a\n#_defaults_#\tP\nb\t\t1\n', b'b\n#_defaults_#\tP\nb\t\t1\n', Q4),
	(b'a\n#_defaults_#\tP\tQ\tR\nb\t\t1\n', b'b\n#_defaults_#\tP\tQ\tR\nb\t\t1\n', Q4),
	(b'a\nc\t1\t2\t3\n#_defaults_#\tP\nb\t\t1\n', b'c\nc\t1\t2\t3\n#_defaults_#\tP\nb\t\t1\n', Q4),
	(b'a\n#_defaults_#\tP\nb\nc\t\t1\n', b'b\n#_defaults_#\tP\nb\nc\t\t1\n', None),  # (b's line holds no value: first; no Q4)
	(b'a\n#_defaults_#\tD\tE\tE\ne\tP\tx\t\t \n', b'e\n#_defaults_#\tD\tE\tE\ne\tP\tx\t\t \n', Q4),
	(b'a\nb\t1\t2\n#_defaults_#\tP\nc\t\t3\n', b'b\nb\t1\t2\n#_defaults_#\tP\nc\t\t3\n', Q4),
	(b'a\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', b'b\n#_defaults_#\tP\n#_defaults_#\nb\t\t1\n', Q4),
])
def test_a_delete_in_a_one_column_file_leaves_the_defaults_lines_as_they_are(tmp_path, text, written, differ):
	# 5.6 moved a row up past the defaults lines, padded those narrower than it and dropped a bare reset after it, and a
	# cell changed for one reader or another; now a stand-in takes the first line's place and every other line stays.
	_delete_reads_as_before(str(tmp_path / 'o.tsv'), text, 'a', written, differ=differ)


def test_a_store_that_reads_a_key_the_file_holds_twice_is_dirty_but_writes_nothing_of_its_own(tmp_path):
	# A key the file holds twice (here `b`, its row and a later line) makes a store dirty; with the defaults
	# (rewrite_interval=0, rewrite_on_exit=False) nothing rewrites on its own: not at a tick, not at the exit.
	p = str(tmp_path / 'o.tsv')
	data = b'id\tv\tw\nb\t1\n#_defaults_#\t\tQ\nb\t1\n'
	_touch(p, data)
	t = TSVZ.TSVZed(p, verbose=False)
	assert t.dirty and t['b'] == ['b', '1', 'Q']
	time.sleep(0.3)  # (several ticks of the writer thread)
	assert _bytes(p) == data
	t._atExit()  # what the exit does with a store left open
	t.close()
	assert _bytes(p) == data


@pytest.mark.parametrize('how', ['force', 'exit'])
def test_a_clean_store_with_monitoring_off_keeps_a_row_another_process_appended(tmp_path, how):
	# monitor_external_changes=False overwrites what the store changed itself; a store that changed nothing holds nothing the
	# file lacks, so a rewrite of it (rewrite(force=True), rewrite_on_exit) wrote a deletion line for the other process's row.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', monitor_external_changes=False, rewrite_on_exit=(how == 'exit'), verbose=False,
					append_check_delay=60)
	t.get('a')
	_append_external(p, b'c\t3\n')
	if how == 'force':
		assert t.rewrite(force=True)
	t.close()
	assert b'c\t\n' not in _bytes(p)
	assert list(TSVZ.readTabularFile(p, header='id\tv')) == ['a', 'b', 'c']


def test_a_store_that_changed_something_with_monitoring_off_still_overwrites(tmp_path, capsys):
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nx\t9\n')
	t = TSVZ.TSVZed(p, header='id\tv', monitor_external_changes=False, verbose=False, append_check_delay=60)
	# (A store is dirty once it deleted a key or changed a row it held. Setting a new key never sets `dirty`, whatever the
	# writer's timing: this test once set one, and failed every time, not by a race.)
	del t['x']
	_append_external(p, b'c\t3\n')
	assert t.rewrite(force=True)
	t.close()
	assert list(TSVZ.readTabularFile(p, header='id\tv')) == ['a']
	assert 'Overwriting external changes' in capsys.readouterr().out


@pytest.mark.parametrize('how', ['load', 'force', 'exit'])
def test_a_clean_store_given_createIfNotExist_false_does_not_make_the_file(tmp_path, how):
	p = str(tmp_path / 'missing.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', createIfNotExist=False, verbose=False, append_check_delay=60,
					rewrite_on_load=(how == 'load'), rewrite_on_exit=(how == 'exit'))
	if how == 'force':
		assert t.rewrite(force=True) is not False
	t.close()
	assert not os.path.exists(p)


def test_a_store_given_createIfNotExist_false_still_makes_the_file_for_a_row(tmp_path):
	p = str(tmp_path / 'missing.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', createIfNotExist=False, verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t.close()
	assert list(TSVZ.readTabularFile(p, header='id\tv')) == ['a']


def test_tsvzedlite_one_column_delete_keeps_memory_what_a_fresh_open_holds(tmp_path):
	# Reading the file again for its offsets started from the defaults the last read ended with: a file whose defaults line
	# came last was then read at two columns, and `a` (a lone key there) was gone from memory but not from the file.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\n#_defaults_#\tP\nc\t\t1\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	del t['b']
	assert list(t) == ['a', 'c'] and t['a'] == ['a'] and t['c'] == ['c', 'P', '1'] and t.correctColumnNum == 1
	del t['a']  # (was a silent no-op)
	assert list(t) == ['c']
	t.close()
	assert list(TSVZ.readTabularFile(p)) == ['c']


def test_tsvzedlite_one_column_delete_beside_a_defaults_line_with_no_value(tmp_path, capsys):
	# The bare line is what `tsvz delete f '#_defaults_#'` writes. Memory held its old offset and read the wrong line.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'b\n#_defaults_#\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	capsys.readouterr()
	del t['b']
	assert 'mismatch' not in capsys.readouterr().err
	assert 'b' not in t and b'b' not in _bytes(p).split(b'\n')
	assert {k: list(t[k]) for k in t} == {k: list(v) for k, v in TSVZ.TSVZedLite(p, strict=False).items()}
	t.close()


def test_tsvzedlite_keeps_the_rows_memory_alone_holds_through_a_one_column_delete(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	t['#note'] = ['#note', 'x']
	del t['a']
	assert list(t) == ['b', '#note'] or set(t) == {'b', '#note'}
	assert t['#note'] == ['#note', 'x']
	t.close()


@pytest.mark.parametrize('how', ['del', 'pop', 'popitem'])
def test_tsvzedlite_delete_that_fails_leaves_the_key_in_memory_and_in_the_file(tmp_path, monkeypatch, how):
	# The index was changed first: after the failure `'a' in t` was False, a retry was a silent no-op, and the file kept `a`.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	real = TSVZ._specRewriteInPlace

	def fail(*args, **kwargs):
		raise OSError(28, 'No space left on device')
	monkeypatch.setattr(TSVZ, '_specRewriteInPlace', fail)
	key = 'b' if how == 'popitem' else 'a'
	with pytest.raises(OSError):
		if how == 'del':
			del t['a']
		elif how == 'pop':
			t.pop('a')
		else:
			t.popitem()
	monkeypatch.setattr(TSVZ, '_specRewriteInPlace', real)
	assert key in t and list(t) == ['a', 'b'] and _bytes(p) == b'a\nb\n'
	if how == 'del':
		del t['a']
	elif how == 'pop':
		t.pop('a')
	else:
		t.popitem()
	assert key not in t and key.encode() not in _bytes(p)
	t.close()


@pytest.mark.parametrize('suffix', ['.tsv', '.tsv.gz'])
def test_tsvzedlite_reads_after_a_one_column_delete_are_not_served_from_what_it_had_read_ahead(tmp_path, suffix):
	# The file was written under the store's open descriptor: what that had read ahead is stale, and a read at a new offset
	# inside it returned another line (the delete seeks to the end to drop it).
	p = str(tmp_path / ('o' + suffix))
	data = ''.join('k%d\n' % i for i in range(20)).encode()
	if suffix == '.tsv.gz':
		_touch(p, gzip.compress(data))
	else:
		_touch(p, data)
	t = TSVZ.TSVZedLite(p, strict=False)
	assert t['k1'] == ['k1'] and t['k8'] == ['k8']
	del t['k0']
	assert [t[k] for k in ('k5', 'k6', 'k9')] == [['k5'], ['k6'], ['k9']]
	t.close()


def test_tsvzedlite_emptied_one_column_store_stays_one_column_and_a_given_count_stays(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	del t['a']
	assert t.correctColumnNum == 1 and len(t) == 0
	t['x'] = ['x']
	assert list(t) == ['x'] and _bytes(p) == b'x\n'
	t.close()
	q = str(tmp_path / 'two.tsv')
	_touch(q, b'a\nb\t1\n')
	t = TSVZ.TSVZedLite(q, strict=False, correctColumnNum=2)  # (the caller's count: the file is read as it is, the count is for writes)
	assert list(t) == ['a', 'b'] and t.correctColumnNum == 2
	t.reload()
	assert list(t) == ['a', 'b'] and t.correctColumnNum == 2
	t.close()


def test_tsvzedlite_reload_takes_the_count_a_fresh_open_does(tmp_path):
	# A store that was one column and finds another file wider reads as a fresh open: the count is not kept from before.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	assert t.correctColumnNum == 1
	_touch(p, b'a\t1\nb\t2\n')
	t.reload()
	assert t.correctColumnNum == -1 and t['a'] == ['a', '1']
	other = str(tmp_path / 'p.tsv')
	_touch(other, b'x\ny\n')
	t.switchFile(other)
	assert t.correctColumnNum == 1 and list(t) == ['x', 'y']
	t.close()
	t = TSVZ.TSVZedLite(p, strict=False, correctColumnNum=2)
	t.switchFile(other)  # (the caller's count is for the new file too)
	assert t.correctColumnNum == 2 and list(t) == ['x', 'y']
	t.close()


def test_tsvzedlite_set_defaults_is_what_a_reload_starts_from(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\t\t1\nb\t\t2\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	t.setDefaults(['#_defaults_#', 'P', 'Q'])
	t.reload()
	assert t.defaults == ['#_defaults_#', 'P', 'Q'] and t['a'] == ['a', 'P', '1']
	t.close()


_DROP_APPENDER = r'''
import os, sys, time
sys.path.insert(0, %r)
import TSVZ as T
p, stop = sys.argv[1], sys.argv[2]
n = 0
while not os.path.exists(stop):
	T.appendTabularFile(p, ['z%%d' %% n])
	n += 1
	time.sleep(0.005)
print(n)
''' % HERE


def test_a_one_column_delete_beside_a_busy_writer_succeeds_and_loses_no_row(tmp_path):
	# The delete read the file outside the lock and wrote only if it was unchanged, three tries: beside an appender at 200 Hz
	# 147 of 147 failed. It reads under the lock it writes under now, so another process's row cannot fall between.
	p = str(tmp_path / 'o.tsv')
	stop = str(tmp_path / 'stop')
	_touch(p, b''.join(b'k%d\n' % i for i in range(5000)))
	child = subprocess.Popen([sys.executable, '-c', _DROP_APPENDER, p, stop], stdout=subprocess.PIPE)
	deleted = 0
	try:
		deadline = time.monotonic() + 120
		while b'\nz0\n' not in _bytes(p) and time.monotonic() < deadline:  # (the appender is running)
			time.sleep(0.01)
		started = time.monotonic()
		while deleted < 400 and (time.monotonic() - started < 1.5 or deleted < 40):
			assert _run('delete', p, 'k%d' % deleted)[0] == 0
			deleted += 1
	finally:
		_touch(stop)
		out = child.communicate(timeout=60)[0]
	appended = int(out)
	assert appended >= 40 and deleted >= 40
	keys = list(TSVZ.readTabularFile(p, verifyHeader=False))
	assert keys == ['k%d' % i for i in range(deleted, 5000)] + ['z%d' % i for i in range(appended)]


def test_tsvzedlite_one_column_delete_message_names_the_file_once(tmp_path, monkeypatch):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\n')
	monkeypatch.setattr(TSVZ, '_specRewriteInPlace', lambda *a, **k: (_ for _ in ()).throw(OSError(5, 'Input/output error')))
	out, err = io.StringIO(), io.StringIO()
	assert TSVZ._cliMain(['delete', p, 'a'], stdin=io.StringIO(''), stdout=out, stderr=err) != 0
	assert err.getvalue().count(p) <= 1 and _bytes(p) == b'a\nb\n'


def test_a_delete_in_a_one_column_file_damaged_after_its_first_member_says_it_cannot_be_read(tmp_path, capsys):
	# The rows of the first member are read, and the key stays: a deletion line deletes nothing in one column, and the
	# exit status was 0 with nothing said.
	p = str(tmp_path / 'o.tsv.gz')
	_touch(p, gzip.compress(b'a\nb\n') + b'not a member at all')
	assert _run('delete', p, 'a')[0] == 0
	assert 'the file cannot be read' in capsys.readouterr().err


def test_a_handler_does_not_take_a_row_it_is_still_writing_for_one_to_leave(tmp_path, monkeypatch):
	# The keys' lines are taken out once everything queued is in the file (writer.barrier()): a row queued and not yet
	# written would land after the delete and keep the key.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nd\n')
	store = TSVZ._ServeStore(p, create=True)
	real = store._append

	def slow(payload, durable):
		time.sleep(0.4)
		return real(payload, durable)
	monkeypatch.setattr(store, '_append', slow)
	store.write([(['e'], False)], False, None)
	assert store.delete(store._tombstone('e'), False, None)
	store.close()
	assert list(TSVZ.readTabularFile(p)) == ['a', 'd']


def test_a_handler_delete_of_the_defaults_key_is_a_line_in_a_one_column_file(tmp_path):
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\n#_defaults_#\tP\n')  # (a defaults line is not the key's row: it stays, and the reset is a line after it)
	store = TSVZ._ServeStore(p, create=True)
	assert store.delete(store._tombstone(TSVZ.DEFAULTS_INDICATOR_KEY), False, None)
	store.close()
	assert _bytes(p) == b'a\n#_defaults_#\tP\n#_defaults_#\n'


def _widen_by_another_program(p, header):
	"""Another program that adds a column: a TSVZed with the wider ``header`` rewrites the file, widening line 1."""
	other = TSVZ.TSVZed(p, header=header, strict=False, verbose=False, append_check_delay=60)
	other.hardMapToFile()
	return other


def test_a_strict_store_follows_another_programs_widening_of_the_header(tmp_path, capsys):
	# It raised "Header mismatch" once with a traceback, stayed deSynced and stale for good, and its own later sets landed
	# narrow for a strict reader to drop (5.5: strict takes wider rows).
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = _stopped(p, header='id\tv', strict=True)
	other = _widen_by_another_program(p, 'id\tv\tw')
	assert _bytes(p) == b'id\tv\tw\na\t1\t\nb\t2\t\n'
	capsys.readouterr()
	t.checkExternalChanges()
	t.rewrite()
	assert dict(t) == {'a': ['a', '1', ''], 'b': ['b', '2', '']} and t.correctColumnNum == 3 and not t.deSynced
	assert 'Header mismatch' not in capsys.readouterr().out + capsys.readouterr().err
	t['c'] = ['c', '3', 'x']
	t.commitAppendToFile()
	assert dict(TSVZ.readTabularFile(p, header='id\tv\tw', strict=True))['c'] == ['c', '3', 'x']
	t.close()
	other.close()


def test_a_strict_store_opened_on_a_file_with_a_wider_header_takes_it(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\tw\na\t1\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	assert dict(t) == {'a': ['a', '1', '2']} and t.correctColumnNum == 3
	t.close()


@pytest.mark.parametrize('line1', [b'xx\tyy\n', b'id\tother\tw\n', b'id\tv\t\n', b'id\n'])
def test_a_strict_store_still_refuses_a_header_that_is_not_its_own_widened(tmp_path, line1):
	# Only the same leading cells and then named ones are a widening: the rest is a mismatch, as before.
	p = str(tmp_path / 'w.tsv')
	_touch(p, line1 + b'a\t1\n')
	with pytest.raises(ValueError, match='Header mismatch'):
		TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)


def test_a_rewrite_with_errors_replace_widens_a_header_ascii_cannot_write(tmp_path):
	# The widened header line was encoded with errors='strict' whatever the store's errors: TSVZEncodeError.
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv\tcafé', encoding='ascii', errors='replace', strict=False, verbose=False,
					append_check_delay=60)
	t.mapToFile()
	t.close()
	assert _bytes(p) == b'id\tv\tcaf?\na\t1\t\n'


def test_a_file_made_again_under_a_header_wider_than_memory_is_followed_by_memory(tmp_path):
	# The rows are padded in the file; memory kept the old width, so the next row set went in narrow and a strict
	# reader dropped it (the README says a rewrite of any kind follows at once).
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', strict=False, verbose=False, append_check_delay=60)
	assert t.correctColumnNum == 2
	os.remove(p)
	t.hardMapToFile()
	assert _bytes(p) == b'id\tv\tw\na\t1\t\nb\t2\t\n'
	assert dict(t) == {'a': ['a', '1', ''], 'b': ['b', '2', '']} and t.correctColumnNum == 3
	t['c'] = ['c', '3']
	t.close()
	assert dict(TSVZ.readTabularFile(p, header='id\tv\tw', strict=True)) == {
		'a': ['a', '1', ''], 'b': ['b', '2', ''], 'c': ['c', '3', '']}


def test_a_file_made_again_keeps_the_whole_header_when_every_row_holds_a_value(tmp_path):
	# A one-column store whose rows all hold a value is made again under the whole header, not its first cell alone
	# (only rows with no value, which read as deletions under it, keep the narrow line).
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\na\nb\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	os.remove(p)
	t.hardMapToFile()
	t.close()
	assert _bytes(p).split(b'\n')[0] == b'id\tv'
	assert dict(TSVZ.readTabularFile(p, header='id\tv')) == {'a': ['a', '1'], 'b': ['b', '2']}


def test_a_widening_reads_line_1_with_empty_cells_at_its_end_as_the_headers_beginning(tmp_path):
	p = str(tmp_path / 'h.tsv')
	_touch(p, b'id\tv\t\t\na\t1\n')
	t = _widened(p, header='id\tv\tw')
	t.close()
	assert _bytes(p) == b'id\tv\tw\na\t1\t\n'


def test_get_file_obj_that_fails_after_the_lock_lets_go_of_it(tmp_path, monkeypatch):
	# Closing a locked file without unlocking it left its descriptor in _HELD, and a later file that got the same number
	# looked locked: a random failure in the lock tests' teardown.
	p = str(tmp_path / 'g.tsv.gz')
	_touch(p, gzip.compress(b'a\t1\n'))
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	before = dict(TSVZ._HELD)

	def refuse(*args, **kwargs):
		raise OSError(24, 'Too many open files')
	monkeypatch.setattr(TSVZ, '_compressedWriter', refuse)
	assert t.get_file_obj('ab') is None
	monkeypatch.undo()
	assert TSVZ._HELD == before
	assert not t.writeLock.locked()
	t.close()


# --------------------------------------------------------------------------
# 5.6 second fix round: strict stores and widened headers, the width look of a delete, lone keys under defaults
# --------------------------------------------------------------------------
@pytest.mark.parametrize('how', ['mapToFile', 'hardMapToFile', 'rewrite'])
def test_a_strict_store_opened_on_a_file_with_a_wider_line_1_keeps_its_rows_through_a_rewrite(tmp_path, capsys, how):
	# Line 1 extended, the rows not padded: the strict read dropped every row (narrower than the new count), memory held
	# {}, and a rewrite appended a deletion line for each row of the file.
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\tw\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	want = {'a': ['a', '1', ''], 'b': ['b', '2', '']}
	assert dict(t) == want and t.correctColumnNum == 3
	if how == 'rewrite':
		t.rewrite(force=True)
	else:
		getattr(t, how)()
	t.close()
	assert b'a\t\n' not in _bytes(p) and b'b\t\n' not in _bytes(p)
	assert dict(TSVZ.readTabularFile(p, header='id\tv\tw', strict=False)) == want
	assert 'dropped a line' not in capsys.readouterr().err


def test_a_running_strict_store_keeps_its_rows_when_line_1_is_extended_under_it(tmp_path):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	_touch(p, b'id\tv\tw\na\t1\nb\t2\n')
	t.checkExternalChanges()
	t.rewrite(force=True)
	t.close()
	assert b'a\t\n' not in _bytes(p)
	assert list(TSVZ.readTabularFile(p, header='id\tv\tw', strict=False)) == ['a', 'b']


@pytest.mark.parametrize('strict', [True, False])
@pytest.mark.parametrize('data', [b'id\tvalue\tw\na\nb\n', b'idaho\tvalue\tx\na\t1\t2\n'], ids=['a longer cell', 'a prefix'])
def test_a_line_1_that_only_contains_the_header_is_no_widening(tmp_path, capsys, strict, data):
	# The containment rule of the header check let `id\tvalue\tw` pass for a widening of `id\tv`: the strict store opened
	# with no error and held {}, where 5.5 raised. The exact rule: the same cells, then named ones.
	p = str(tmp_path / 'w.tsv')
	_touch(p, data)
	if strict:
		with pytest.raises(ValueError):
			TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
		return
	t = TSVZ.TSVZed(p, header='id\tv', strict=False, verbose=False, append_check_delay=60)
	assert len(t) == len([l for l in data.split(b'\n')[1:] if l])  # (every row is read, as 5.5 read it)
	t.close()


def test_a_delete_on_a_file_of_two_columns_does_not_read_the_file(tmp_path, monkeypatch):
	# The bound, not a timing: the first lines say the width, and at two columns a delete is a line. It read the whole
	# file under the exclusive lock (26 ms for 200k rows, readers and appenders waiting).
	p = str(tmp_path / 'big.tsv')
	_touch(p, b''.join(b'k%d\t%d\n' % (i, i) for i in range(2000)))
	counted = []
	original = TSVZ._legacyRawLine
	monkeypatch.setattr(TSVZ, '_legacyRawLine', lambda line: counted.append(1) or original(line))
	t = TSVZ.TSVZedLite(p, strict=False)
	del counted[:]
	del t['k5']
	t.close()
	assert len(counted) < 20 and _bytes(p).endswith(b'k5\n')  # (a lone key is a deletion at two columns)
	del counted[:]
	assert _run('delete', p, 'k6')[0] == 0
	assert len(counted) < 20 and _bytes(p).endswith(b'k5\nk6\n')


def test_a_delete_on_a_compressed_file_of_two_columns_reads_only_its_first_lines(tmp_path, monkeypatch):
	p = str(tmp_path / 'big.tsv.gz')
	import gzip
	with gzip.open(p, 'wb') as g:
		g.write(b''.join(b'k%d\t%d\n' % (i, i) for i in range(2000)))
	counted = []
	original = TSVZ._legacyRawLine
	monkeypatch.setattr(TSVZ, '_legacyRawLine', lambda line: counted.append(1) or original(line))
	t = TSVZ.TSVZedLite(p, strict=False)
	del counted[:]
	del t['k6']
	t.close()
	assert len(counted) < 20
	with gzip.open(p, 'rb') as g:
		assert g.read().endswith(b'k6\n')


def test_tsvzedlite_delete_after_set_defaults_to_two_cells_takes_the_lone_key_out_of_the_file(tmp_path):
	# a\nb\nc\n, setDefaults() of two cells, del t['a'] appended a lone `a`: a row to any reader that opens the file without
	# those defaults. A store of one column asks the file with its own width.
	p = str(tmp_path / 'o.tsv')
	_touch(p, b'a\nb\nc\n')
	t = TSVZ.TSVZedLite(p, strict=False)
	t.setDefaults(['#_defaults_#', 'P'])
	del t['a']
	t.close()
	assert _bytes(p) == b'b\nc\n'
	assert list(TSVZ.readTabularFile(p)) == ['b', 'c']


def test_a_strict_store_that_followed_a_widening_pads_a_narrower_set_and_writes_it(tmp_path, capsys):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\nx\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	_touch(p, b'id\tv\tw\nx\t1\t2\n')
	t.checkExternalChanges()
	t.rewrite()
	t['y'] = ['y', '5']
	t.commitAppendToFile()
	t.close()
	assert 'Refuse adding key' not in capsys.readouterr().out
	assert _bytes(p) == b'id\tv\tw\nx\t1\t2\ny\t5\t\n'


def test_a_strict_store_that_never_followed_a_widening_still_refuses_a_narrower_set(tmp_path, capsys):
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tv\tw\nx\t1\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', strict=True, verbose=False, append_check_delay=60)
	t['y'] = ['y', '5']
	t.close()
	assert 'Refuse adding key' in capsys.readouterr().out
	assert list(TSVZ.readTabularFile(p, header='id\tv\tw')) == ['x']


def test_a_lone_set_by_a_store_on_a_one_cell_header_that_followed_a_widening_says_it_deletes(tmp_path, capsys):
	# `id` on `id\tname`: a lone key is a row to that program but a deletion on the file, where it cannot be a row. It
	# changed nothing and said nothing.
	p = str(tmp_path / 'w.tsv')
	_touch(p, b'id\tname\nx\t1\n')
	t = TSVZ.TSVZed(p, header='id', strict=True, verbose=False, append_check_delay=60)
	t['c'] = ['c']
	t.close()
	assert 'a row whose values are all empty is a delete' in capsys.readouterr().err
	assert list(TSVZ.readTabularFile(p, header='id\tname')) == ['x']


LONE_ROUTES = ['mapToFile', 'hardMapToFile', 'force', 'load', 'exit']


def _lone_store(p, route, **kwargs):
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], rewrite_on_load=(route == 'load'), rewrite_on_exit=(route == 'exit'),
					verbose=False, append_check_delay=60, **kwargs)
	if route == 'mapToFile':
		t.mapToFile()
	elif route == 'hardMapToFile':
		t.hardMapToFile()
	elif route == 'force':
		t.rewrite(force=True)
	return t


@pytest.mark.parametrize('route', LONE_ROUTES)
@pytest.mark.parametrize('data,want', [(b'a\nb\nc\n', b'a\nb\nc\n#_defaults_#\tP\n'),
									   (b'a\nb\nc\t1\n', b'a\nb\nc\t1\n#_defaults_#\tP\n')], ids=['lone keys', 'lone keys and a row'])
def test_a_rewrite_under_defaults_of_two_cells_keeps_the_lone_keys_of_a_one_column_file(tmp_path, capsys, route, data, want):
	# A lone key is a row in a file of one column and a deletion at the store's width: the compaction took b and c out as
	# deletions (`a\n#_defaults_#\tP\n`), with no output. A file is compacted at its own width, its first keyed line's.
	p = str(tmp_path / 'l.tsv')
	_touch(p, data)
	before = list(TSVZ.readTabularFile(p))
	t = _lone_store(p, route)
	t.close()
	assert list(TSVZ.readTabularFile(p)) == before == ['a', 'b', 'c']
	assert _bytes(p) == want
	captured = capsys.readouterr()
	assert captured.out == '' and captured.err == ''


def test_a_second_rewrite_of_a_file_of_lone_keys_under_defaults_changes_nothing(tmp_path):
	p = str(tmp_path / 'l.tsv')
	_touch(p, b'a\nb\nc\n')
	_lone_store(p, 'hardMapToFile').close()
	first = _bytes(p)
	_lone_store(p, 'hardMapToFile').close()
	assert _bytes(p) == first == b'a\nb\nc\n#_defaults_#\tP\n'


def test_a_store_under_defaults_of_two_cells_adds_a_row_to_a_file_of_lone_keys_and_keeps_them(tmp_path):
	p = str(tmp_path / 'l.tsv')
	_touch(p, b'a\nb\n')
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], verbose=False, append_check_delay=60)
	t['z'] = ['z', '1']
	t.hardMapToFile()
	t.close()
	assert list(TSVZ.readTabularFile(p)) == ['a', 'b', 'z']


def test_a_rewrite_after_set_defaults_of_two_cells_takes_a_deleted_lone_key_out_and_keeps_the_others(tmp_path):
	# The store knows its file is of one column; its defaults then say two cells. Deleting `a` leaves `b\t1\t2` first, wider
	# than the lone `c`, which must move up (at the file's own width it is the first line that sets the count).
	p = str(tmp_path / 'l.tsv')
	_touch(p, b'a\nb\t1\t2\nc\n')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	assert t.correctColumnNum == 1
	t.setDefaults(['#_defaults_#', 'P'])
	del t['a']
	t.hardMapToFile()
	t.close()
	assert set(TSVZ.readTabularFile(p)) == {'b', 'c'}


# --- the file's own width: one rule for the widening, the compaction and the delete ------------------------------------

def _rewritten(p, route, **kwargs):
	"""Open ``p`` with ``kwargs`` and rewrite it by ``route`` (one of LONE_ROUTES)."""
	t = TSVZ.TSVZed(p, rewrite_on_load=(route == 'load'), rewrite_on_exit=(route == 'exit'), verbose=False,
					append_check_delay=60, **kwargs)
	if route == 'mapToFile':
		t.mapToFile()
	elif route == 'hardMapToFile':
		t.hardMapToFile()
	elif route == 'force':
		t.rewrite(force=True)
	t.close()


def _write_store(p, data):
	with open(p, 'wb') as f:
		f.write(gzip.compress(data) if p.endswith('.gz') else data)


def _store_bytes(p):
	with open(p, 'rb') as f:
		data = f.read()
	return gzip.decompress(data) if p.endswith('.gz') else data


WIDER_THAN_ONE_COLUMN = [
	('id\tv', ['#_defaults_#', 'P'], b'id\na\nb\n', {'a', 'b'}),
	('id\tv', ['#_defaults_#', 'P'], b'id\na\nb\t1\nc\n', {'a', 'b', 'c'}),
	('id\tv\tw', ['#_defaults_#', 'P', 'Q'], b'id\na\nb\n', {'a', 'b'}),
	('id\tv', None, b'id\na\nb\n', {'a', 'b'}),
	('id\tv', None, b'id\na\t1\nb\n', {'a', 'b'}),
	('id\tv', None, b'id\na\t\n', {'a'}),
	('id\tv', ['#_defaults_#', 'P'], b'id\na\t1\nb\n', {'a', 'b'}),
]


@pytest.mark.parametrize('route', LONE_ROUTES)
@pytest.mark.parametrize('ext', ['.tsv', '.tsv.gz'])
@pytest.mark.parametrize('header,defaults,data,keys', WIDER_THAN_ONE_COLUMN)
def test_no_row_of_a_one_column_file_is_lost_to_a_wider_header(tmp_path, route, ext, header, defaults, data, keys):
	# Line 1 is the header's beginning and the file holds a row with no value: at the header's width that row is a deletion,
	# so the file does not widen and keeps every key. It was widened and lost them when the store's defaults (N3) or its first
	# row (N4) said a width other than one, the only message "Header mismatch".
	p = str(tmp_path / ('s' + ext))
	_write_store(p, data)
	assert set(TSVZ.readTabularFile(p, header='id', verbose=False)) == keys
	_rewritten(p, route, header=header, defaults=defaults)
	assert set(TSVZ.readTabularFile(p, header='id', verbose=False)) == keys
	assert _store_bytes(p).startswith(b'id\n')


def test_no_row_of_a_one_column_nsv_file_is_lost_to_a_wider_header(tmp_path):
	p = str(tmp_path / 's.nsv')
	_touch(p, b'id\na\nb\n')
	_rewritten(p, 'hardMapToFile', header='id\0v', defaults=['#_defaults_#', 'P'])
	assert set(TSVZ.readTabularFile(p, header='id', verbose=False)) == {'a', 'b'}


def test_a_two_cell_line_1_with_a_lone_key_first_stays_for_the_store_that_reads_it_as_a_row(tmp_path):
	# Under a header of three cells the store takes its count from the first keyed line after line 1: `a` is a row there.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\nb\t1\n')
	_rewritten(p, 'hardMapToFile', header='id\tv\tw')
	assert _bytes(p).startswith(b'id\tv\na\n')


def test_a_rewrite_keeps_a_lone_key_under_a_header_line_1_is_not(tmp_path):
	# Line 1 is one cell, so a reader given no header reads one column and `b` is a row; the store's wrong header does not
	# make it a deletion a rewrite carries out.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'x\na\t1\nb\n')
	_rewritten(p, 'hardMapToFile', header='id\tv')
	assert set(TSVZ.readTabularFile(p, verbose=False)) == {'x', 'a', 'b'}


def test_a_file_widens_once_every_row_holds_a_value(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\na\t1\nb\t2\n')
	_rewritten(p, 'hardMapToFile', header='id\tv', defaults=['#_defaults_#', 'P'])
	assert _bytes(p).startswith(b'id\tv\n') and set(TSVZ.readTabularFile(p, header='id\tv', verbose=False)) == {'a', 'b'}


def test_a_two_column_line_1_widens_past_a_deletion(tmp_path):
	# A line with no value is a deletion at two columns and at three: it holds no row, and does not stop the widening.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\t1\nb\t2\nb\n')
	_rewritten(p, 'hardMapToFile', header='id\tv\tw')
	assert _bytes(p) == b'id\tv\tw\na\t1\t\n'


@pytest.mark.parametrize('ext', ['.tsv', '.tsv.gz'])
@pytest.mark.parametrize('how', ['check', 'force', 'mapToFile'])
def test_a_strict_store_on_a_widened_file_takes_a_narrower_row_appended_by_another_process(tmp_path, ext, how):
	# The whole read of such a file is loose; the read of what was appended was strict, dropped z, and the rewrite then wrote
	# its tombstone from memory: a loose reader lost z.
	p = str(tmp_path / ('s' + ext))
	_write_store(p, b'id\tv\tw\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	TSVZ.appendTabularFile(p, ['z', '9'], header='id\tv\tw', strict=False, verbose=False)
	if how == 'check':
		t.checkExternalChanges()
		t.rewrite()
	elif how == 'force':
		t.rewrite(force=True)
	else:
		t.checkExternalChanges()
		t.rewrite()
		t.mapToFile()  # (it does not follow the file itself: a change must be read first)
	assert t['z'][:2] == ['z', '9']
	t.close()
	assert TSVZ.readTabularFile(p, header='id\tv\tw', strict=False, verbose=False)['z'][:2] == ['z', '9']


def test_a_running_strict_store_takes_what_is_appended_after_line_1_widens_under_it(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	_touch(p, b'id\tv\tw\na\t1\nb\t2\n')
	t.checkExternalChanges()
	t.rewrite()
	assert t._followedWidening and t.correctColumnNum == 3
	with open(p, 'ab') as f:
		f.write(b'z\t9\n')
	t.checkExternalChanges()
	t.rewrite()
	t.mapToFile()
	assert t['z'][:2] == ['z', '9']
	t.close()
	assert set(TSVZ.readTabularFile(p, header='id\tv\tw', strict=False, verbose=False)) == {'a', 'b', 'z'}


def test_a_store_with_no_header_never_followed_a_widening(tmp_path, capsys):
	# A wider file is no widening: a lone set stays a delete, with no warning, and strict still refuses a narrower set.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], verbose=False, append_check_delay=60)
	assert not t._followedWidening
	t['a'] = ['a']
	assert 'a' not in t
	t.close()
	assert list(TSVZ.readTabularFile(p, verbose=False)) == ['b']
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t['a'] = ['a']
	t.close()
	assert capsys.readouterr().err == ''
	_touch(p, b'a\t1\t2\n')
	t = TSVZ.TSVZed(p, strict=True, verbose=False, append_check_delay=60)
	t['y'] = ['y', '5']
	assert 'y' not in t
	t.close()


def test_rows_wider_than_a_loose_stores_header_are_no_widening(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\t1\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	assert not t._followedWidening
	t.close()


def test_a_line_1_with_an_empty_cell_at_its_end_is_no_widening(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\t\nx\t1\n')
	t = TSVZ.TSVZed(p, header='id', verbose=False, append_check_delay=60)
	assert not t._followedWidening
	t.close()


def test_a_store_stops_following_a_widening_when_the_file_goes_back(tmp_path):
	# Set by the read that met it and cleared by the next: the stale flag padded a set that strict should refuse.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\tw\tx\na\t1\t2\t3\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', strict=True, verbose=False, append_check_delay=60)
	assert t._followedWidening
	_touch(p, b'id\tv\tw\na\t1\t2\n')
	t.reload()
	assert not t._followedWidening
	t['y'] = ['y', '5']
	assert 'y' not in t
	t.close()


@pytest.mark.parametrize('data', [b'id\tv\tw\na\t1\t2\t3\t4\nb\t2\n', b'id\tv\tw\na\t1\t2\nb\t3\n',
								  b'id\tv\tw\na\t1\t2\n#_defaults_#\tP\nb\t\t3\n', b'id\tv\tw\na\t1\nb\t2\n'],
						 ids=['wider first row', 'narrower row', 'narrower defaults line', 'narrower rows'])
@pytest.mark.parametrize('route', ['force', 'mapToFile', 'hardMapToFile'])
def test_a_strict_store_on_a_widened_file_leaves_the_file_as_it_is(tmp_path, data, route):
	# The rewrite's own look at its lines read at another width and strictness than the store's read: it took a narrower row
	# or defaults line for one memory held otherwise, and added it again padded.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	_rewritten(p, route, header='id\tv', strict=True)
	assert _bytes(p) == data


@pytest.mark.parametrize('args,want', [(['--x-defaults', 'K\tP'], b''), (['--x-defaults', 'K\tP', '--x-header', 'id\tv'], b''),
									   (['--x-header', 'id\tv'], b''), ([], b'')],
						 ids=['defaults', 'defaults and header', 'header', 'neither'])
def test_a_delete_in_an_empty_file_writes_nothing(tmp_path, args, want):
	# No line, no width: the defaults a reader is given do not make one. It wrote `zz\n`, a row to a plain reader.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'')
	out, err = io.StringIO(), io.StringIO()
	assert TSVZ._cliMain(args + ['delete', p, 'zz'], stdin=io.StringIO(''), stdout=out, stderr=err) == 0
	assert _bytes(p) == want


def test_a_delete_in_a_file_of_comments_writes_nothing_under_defaults(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'# note\n')
	out, err = io.StringIO(), io.StringIO()
	assert TSVZ._cliMain(['--x-defaults', 'K\tP', 'delete', p, 'zz'], stdin=io.StringIO(''), stdout=out, stderr=err) == 0
	assert _bytes(p) == b'# note\n'


def test_a_handler_delete_in_an_empty_file_writes_nothing_under_defaults(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'')
	store = TSVZ._ServeStore(p, create=True)
	store.defaults = ['#_defaults_#', 'P']
	assert TSVZ._serveRespond(store, '--sync\tdelete\tzz')[-1].startswith('#0')
	store.close()
	assert _bytes(p) == b''


def test_a_delete_asks_the_file_not_the_defaults_given_for_its_width(tmp_path):
	# `a\nb\n` is of one column whatever a reader is given: a deletion line there is a row to a plain reader.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\nb\nc\t1\n')
	out, err = io.StringIO(), io.StringIO()
	assert TSVZ._cliMain(['--x-defaults', 'K\tP', 'delete', p, 'b'], stdin=io.StringIO(''), stdout=out, stderr=err) == 0
	assert list(TSVZ.readTabularFile(p, verbose=False)) == ['a', 'c']


def test_a_delete_keeps_a_wide_reset_that_sets_the_files_count(tmp_path):
	# The first keyed line after a's is a reset two cells wide. A stand-in keeps the file at one column in front of it, so the
	# reset reads as it did: without either, the count comes from it, a strict reader drops `c`, and `b` reads the first of
	# its values.
	_delete_reads_as_before(str(tmp_path / 's.tsv'), b'a\n#_defaults_#\t \nb\t\t1\n#_defaults_#\tP\nc\t1\nb\t1\n', 'a',
							b'b\n#_defaults_#\t \nb\t\t1\n#_defaults_#\tP\nc\t1\nb\t1\n', differ=Q4)


def test_line_1_with_whitespace_around_its_cells_is_still_the_header_it_widens(tmp_path):
	# The exact rule takes the whitespace around each cell off, on both routes: a read that follows and a rewrite that widens.
	p = str(tmp_path / 's.tsv')
	_touch(p, b' id\t v \tw\na\t1\t2\n')
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	assert t._followedWidening and t.correctColumnNum == 3
	t.close()
	_touch(p, b' id \na\t1\n')
	_rewritten(p, 'hardMapToFile', header='id\tv')
	assert _bytes(p) == b'id\tv\na\t1\n'


@pytest.mark.parametrize('data', [b'id\nd\t\nd\tx\n', b'id\na\t1\nd\nd\tx\n', b'id\n#_defaults_#\t\tE\nd\t\nd\tx\n'],
						 ids=['alone', 'after a row', 'below a defaults line'])
def test_a_line_with_no_value_a_later_line_of_its_key_supersedes_does_not_stop_the_widening(tmp_path, data):
	# "The file widens once every row holds a value": `d` holds one. Its first line kept the file one column for good, since
	# the compaction keeps both lines of a key that first set the column count.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	_rewritten(p, 'hardMapToFile', header='id\tv\tw')
	assert _bytes(p).startswith(b'id\tv\tw\n')
	assert TSVZ.readTabularFile(p, header='id\tv\tw', verbose=False)['d'][:2] == ['d', 'x']


def test_a_key_whose_last_line_holds_no_value_stops_the_widening(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\nd\tx\nd\n')
	_rewritten(p, 'hardMapToFile', header='id\tv')
	assert _bytes(p).startswith(b'id\n')
	assert 'd' in TSVZ.readTabularFile(p, header='id', verbose=False)


@pytest.mark.parametrize('data,kwargs,keys', [(b'a\nb\nc\n', dict(defaults=['#_defaults_#', 'P']), {'a', 'b', 'c'}),
											  (b'id\na\nb\n', dict(header='id\tv', defaults=['#_defaults_#', 'P']), {'id', 'a', 'b'}),
											  (b'id\na\t1\nb\n', dict(header='id\tv'), {'id', 'a', 'b'})],
						 ids=['defaults', 'header and defaults', 'header'])
def test_a_scrub_compacts_a_one_column_file_as_one(tmp_path, capsys, data, kwargs, keys):
	# As a rewrite does: at the width these arguments read, the lone keys are deletions the scrub carried out with no output.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	assert set(TSVZ.readTabularFile(p, verbose=False)) == keys
	TSVZ.scrubTabularFile(p, strict=False, **kwargs)
	assert set(TSVZ.readTabularFile(p, verbose=False)) == keys


def test_a_row_deleted_from_a_one_column_file_under_wider_defaults_stays_as_its_key(tmp_path):
	# Known limitation: a file that stays one column cannot mark this deletion. The store shows it gone, a plain reader the key.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\nb\nc\t1\n')
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], verbose=False, append_check_delay=60)
	del t['c']
	t.hardMapToFile()
	t.close()
	# (5.10 review F3b kept `c\t1` before it: a strict reader given no defaults takes `c\t` alone at one column, 5.5's both.
	# 5.11 moves `c\t` into its place again: each reader that takes the first line takes the last, and 3.39's strict reader,
	# which takes the last alone, has no row of another key between them)
	assert _bytes(p) == b'a\nb\nc\t\n#_defaults_#\tP\n'
	t = TSVZ.TSVZed(p, defaults=['#_defaults_#', 'P'], verbose=False, append_check_delay=60)
	assert 'c' not in t
	t.close()
	assert [cell for cell in TSVZ.readTabularFile(p, verbose=False)['c'] if cell] == ['c']


def test_a_lite_delete_under_wider_defaults_asks_the_file(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\nb\nc\t1\n')
	t = TSVZ.TSVZedLite(p, defaults=['#_defaults_#', 'P'], strict=False)
	del t['c']
	t.close()
	assert _bytes(p) == b'a\nb\n'


def _lite_reads(t, key, route):
	"""Touch ``key`` of the TSVZedLite ``t`` by ``route``, the way a program does before it deletes."""
	if route == 'contains':
		assert key in t
	elif route == 'get':
		t[key]
	elif route == 'iter':
		list(t)
	elif route == 'items':
		list(t.items())


@pytest.mark.parametrize('route', ['direct', 'contains', 'get', 'iter', 'items'])
@pytest.mark.parametrize('data,kwargs,key,want', [(b'a\nb\nc\t1\n', dict(defaults=['#_defaults_#', 'P']), 'c', b'a\nb\n'),
												  (b'id\na\t1\nb\n', dict(header='id\tv'), 'a', b'id\nb\t\nb\n')],
						 ids=['wider defaults', 'wider header'])
def test_a_lite_delete_asks_the_file_whatever_was_read_first(tmp_path, data, kwargs, key, want, route):
	# A read set the column count to the store's, and the delete took that for the file's: it appended a line that a plain
	# reader shows as the key, where the same delete with no read took the key's lines out. Under the wider header, a's
	# line set the count of the store (it skips line 1): b's key stands in, so b still reads as a deletion to it.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	readers = _every_reader(kwargs.get('header', ''), data.decode().split('\n')[0])
	before = {name: read(p) for name, read in readers}
	t = TSVZ.TSVZedLite(p, strict=False, **kwargs)
	_lite_reads(t, key, route)
	del t[key]
	t.close()
	assert _bytes(p) == want
	assert {name: _reader_verdict(before[name], read(p), [key]) for name, read in readers if before[name] is not None} == {
		name: 'ok' for name, read in readers if before[name] is not None}


def test_a_lite_pop_asks_the_file_too(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\nb\nc\t1\n')
	t = TSVZ.TSVZedLite(p, defaults=['#_defaults_#', 'P'], strict=False)
	assert t.pop('c')[:2] == ['c', '1']
	t.close()
	assert _bytes(p) == b'a\nb\n'


def test_a_lite_delete_given_a_count_of_two_does_not_look_at_the_file(tmp_path, monkeypatch):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	t = TSVZ.TSVZedLite(p, correctColumnNum=2, strict=False)
	monkeypatch.setattr(TSVZ, '_legacyDropKeys', lambda *args: pytest.fail('the delete asked the file'))
	del t['a']
	t.close()
	assert b'a\t1\nb\t2\n' == _bytes(p)[:len(b'a\t1\nb\t2\n')] and list(TSVZ.readTabularFile(p, verbose=False)) == ['b']


def test_a_rewrite_pads_the_defaults_line_to_a_line_1_wider_than_the_header(tmp_path):
	# The rewrite's look at its lines starts from the count the store's read took, line 1's: from the first keyed line, here
	# one cell, it padded nothing, and a strict reader at three columns would drop the defaults line.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\tw\na\n')
	_rewritten(p, 'hardMapToFile', header='id', defaults=['#_defaults_#', 'P'])
	assert _bytes(p).endswith(b'\n#_defaults_#\tP\t\n')


def test_a_row_deleted_from_a_one_column_file_under_a_wider_header_stays_as_its_key(tmp_path):
	# The second shape of the same known limitation: the store reads at two columns, the file stays one.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\na\t1\nb\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	del t['a']
	t.hardMapToFile()
	t.close()
	assert 'a' not in TSVZ.readTabularFile(p, header='id\tv', strict=False, verbose=False)
	assert TSVZ.readTabularFile(p, verbose=False, strict=False)['a'] == ['a', '']


def test_a_key_with_a_superseded_line_moves_after_the_rows_between_them_at_a_widening(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\nd\na\t1\nd\tx\n')
	_rewritten(p, 'hardMapToFile', header='id\tv')
	assert _bytes(p) == b'id\tv\na\t1\nd\tx\n'


def test_no_two_commands_differ_only_in_case():
	pytest.importorskip('setuptools', reason='needs setuptools to run setup.py')
	# pip 9 (stock on EL7 and EL8) reads entry_points.txt with a parser that folds case, so two commands that differ only
	# in case make it fail to upgrade or uninstall the package. The mixed-case command is a script file (scripts=) instead.
	root = os.path.dirname(os.path.abspath(__file__))
	with tempfile.TemporaryDirectory() as egg_base:
		result = subprocess.run([sys.executable, 'setup.py', '-q', 'egg_info', '--egg-base', egg_base],
			cwd=root, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
			universal_newlines=True, timeout=120)
		assert result.returncode == 0, result.stderr
		with open(os.path.join(egg_base, 'TSVZ.egg-info', 'entry_points.txt'), encoding='utf-8') as f:
			names = [line.split('=')[0].strip() for line in f if '=' in line]
		with open(os.path.join(egg_base, 'TSVZ.egg-info', 'SOURCES.txt'), encoding='utf-8') as f:
			sources = f.read().splitlines()
	assert names == ['tsvz']
	# the mixed-case command ships in the sdist as a script, so the two spellings stay two commands
	assert 'scripts/TSVZ' in sources
	with open(os.path.join(root, 'scripts', 'TSVZ'), encoding='utf-8') as f:
		assert f.read().startswith('#!')


# --------------------------------------------------------------------------
# 5.7: no print from a daemon thread at the interpreter's end; one rule for line 1, one column count for a delete
# --------------------------------------------------------------------------
@pytest.mark.parametrize('verbose, shown', [(False, ''), (True, 'External changes detected in ')])
def test_a_change_seen_is_news_only_to_a_verbose_store(tmp_path, capsys, verbose, shown):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	t.verbose = verbose
	capsys.readouterr()
	with open(p, 'ab') as f:
		f.write(b'b\t2\n')
	t.checkExternalChanges()
	out = capsys.readouterr().out
	t.verbose = False
	t.close()
	assert shown in out and (verbose or out == '')


class _Recorder(object):
	def __init__(self):
		self.lines = []

	def teelog(self, message, level='info', **kwargs):
		self.lines.append(message)


def _in_a_daemon_thread(fn):
	thread = threading.Thread(target=fn, daemon=True)
	thread.start()
	thread.join(30)
	assert not thread.is_alive()


def test_past_the_exit_a_daemon_thread_stays_out_of_the_streams(capfd, monkeypatch):
	# A thread frozen in a print keeps the stream's lock, and the interpreter's last flush dies on it. Only the system call.
	class Stream(object):
		def write(self, text):
			pytest.fail('a stream was entered')

		def flush(self):
			pass
	logger = _Recorder()
	monkeypatch.setattr(TSVZ, '_daemonsOut', True)
	real = sys.stdout, sys.stderr
	sys.stdout = sys.stderr = Stream()
	try:
		_in_a_daemon_thread(lambda: TSVZ.eprint('one', 'two'))
		_in_a_daemon_thread(lambda: TSVZ._warn('three', logger))
		_in_a_daemon_thread(lambda: getattr(TSVZ, '__teePrintOrNot')('four', teeLogger=logger))
	finally:
		sys.stdout, sys.stderr = real
	assert logger.lines == [] and capfd.readouterr().err == 'one two\nthree\nfour\n'
	TSVZ.eprint('another thread prints as ever')
	assert capfd.readouterr().err == 'another thread prints as ever\n'


def test_before_the_exit_a_daemon_thread_prints_as_ever(capsys):
	_in_a_daemon_thread(lambda: TSVZ.eprint('one'))
	assert capsys.readouterr().err == 'one\n'


def test_the_exit_waits_for_a_print_under_way_and_no_longer_than_its_bound(monkeypatch):
	monkeypatch.setattr(TSVZ, '_daemonsOut', False)
	monkeypatch.setattr(TSVZ, '_DAEMON_PRINT_WAIT', 0.05)
	release = threading.Event()
	inside = threading.Event()

	def stuck():
		inside.set()
		release.wait(30)
	thread = threading.Thread(target=lambda: TSVZ._say(stuck, 'x'), daemon=True)
	thread.start()
	assert inside.wait(30)
	begun = time.monotonic()
	TSVZ._closeStreamsToDaemons()
	assert time.monotonic() - begun >= 0.05 and TSVZ._daemonsPrinting
	release.set()
	thread.join(30)
	assert not TSVZ._daemonsPrinting


def test_the_main_thread_prints_through_the_streams_past_the_exit_too(capsys, monkeypatch):
	# Only a daemon thread goes round them: a program's own thread at exit (an atexit hook, a handler) still has its streams.
	monkeypatch.setattr(TSVZ, '_daemonsOut', True)
	TSVZ.eprint('main thread')
	assert capsys.readouterr().err == 'main thread\n'


def test_the_door_is_shut_while_the_exit_waits_for_a_print_under_way(capfd, monkeypatch):
	# A print that starts during the wait must not enter a stream, or it is the one the interpreter's end freezes.
	monkeypatch.setattr(TSVZ, '_daemonsOut', False)
	monkeypatch.setattr(TSVZ, '_DAEMON_PRINT_WAIT', 30)
	monkeypatch.setattr(TSVZ, '_daemonsPrinting', set())
	release, inside = threading.Event(), threading.Event()

	def stuck():
		inside.set()
		release.wait(30)
	first = threading.Thread(target=lambda: TSVZ._say(stuck, 'x'), daemon=True)
	first.start()
	assert inside.wait(30)
	closer = threading.Thread(target=TSVZ._closeStreamsToDaemons, daemon=True)
	closer.start()
	try:
		deadline = time.monotonic() + 10
		while not TSVZ._daemonsOut and time.monotonic() < deadline:
			time.sleep(0.001)
		assert TSVZ._daemonsOut and closer.is_alive()  # (shut at once; the wait is still going)
		_in_a_daemon_thread(lambda: TSVZ._say(lambda: pytest.fail('a stream was entered'), 'late'))
	finally:
		release.set()
		first.join(30)
		closer.join(30)
	assert capfd.readouterr().err == 'late\n' and not closer.is_alive()


def test_the_exit_does_not_wait_for_a_thread_that_is_not_there_to_end_its_print(monkeypatch):
	# A fork leaves the parent's threads in the child as objects that are not alive: nothing would ever end their print.
	gone = threading.Thread(target=lambda: None, daemon=True)
	monkeypatch.setattr(TSVZ, '_daemonsPrinting', {gone})
	monkeypatch.setattr(TSVZ, '_daemonsOut', False)
	monkeypatch.setattr(TSVZ, '_DAEMON_PRINT_WAIT', 30)
	begun = time.monotonic()
	TSVZ._closeStreamsToDaemons()
	assert time.monotonic() - begun < 10 and TSVZ._daemonsOut


class _InterruptedStore(object):
	_fileName = 'x.tsv'
	_letGo = False

	def _atExit(self):
		raise KeyboardInterrupt

	def _finish(self):
		raise KeyboardInterrupt


def test_a_ctrl_c_that_abandons_a_write_at_exit_still_shuts_the_door(capsys, monkeypatch):
	store = _InterruptedStore()
	monkeypatch.setattr(TSVZ, '_LIVE_STORES', {1: store})
	monkeypatch.setattr(TSVZ, '_daemonsOut', False)
	monkeypatch.setattr(TSVZ, '_daemonsPrinting', set())
	with pytest.raises(KeyboardInterrupt):
		TSVZ._stopLiveStores()
	assert TSVZ._daemonsOut and store._letGo


@pytest.mark.parametrize('abandon', [True, False])
def test_the_exit_that_abandons_a_write_does_not_wait_for_a_print_under_way(monkeypatch, abandon):
	# "A second Ctrl-C ends the program at once": 7 s from it to the end at 5.07 (the stuck print's 5 s wait), 2 s at 5.06.
	# Without an abandon the exit still waits for the print, up to its bound.
	store = _InterruptedStore()
	if not abandon:
		store._atExit = lambda: None
	monkeypatch.setattr(TSVZ, '_LIVE_STORES', {1: store})
	monkeypatch.setattr(TSVZ, '_daemonsOut', False)
	monkeypatch.setattr(TSVZ, '_daemonsPrinting', set())
	monkeypatch.setattr(TSVZ, '_DAEMON_PRINT_WAIT', 0.5)
	release, inside = threading.Event(), threading.Event()

	def stuck():
		inside.set()
		release.wait(30)
	thread = threading.Thread(target=lambda: TSVZ._say(stuck, 'x'), daemon=True)
	thread.start()
	assert inside.wait(30)
	begun = time.monotonic()
	try:
		TSVZ._stopLiveStores()
	except KeyboardInterrupt:
		assert abandon
	took = time.monotonic() - begun
	release.set()
	thread.join(30)
	assert TSVZ._daemonsOut
	assert (took < 0.4) if abandon else (took >= 0.5)


def test_a_daemon_thread_whose_descriptor_2_cannot_be_written_says_nothing_and_fails_nothing(monkeypatch):
	real = os.write

	def write(fd, data):
		if fd == 2:
			raise OSError(errno.EBADF, 'closed')
		return real(fd, data)
	monkeypatch.setattr(TSVZ, '_daemonsOut', True)
	monkeypatch.setattr(TSVZ.os, 'write', write)
	failed = []

	def say():
		try:
			TSVZ._say(lambda: None, 'x')
		except BaseException as e:
			failed.append(e)
	_in_a_daemon_thread(say)
	assert failed == []


def test_a_time_anomaly_is_news_only_to_a_verbose_store(tmp_path, capsys):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	seen = {}
	for verbose in (False, True):
		t.verbose = verbose
		t.externalFileUpdateTime = int(time.time() * 1e9) + 10 ** 12  # (a file time earlier than the one noted)
		capsys.readouterr()
		t.checkExternalChanges()
		seen[verbose] = capsys.readouterr().out
	t.verbose = False
	t.close()
	assert seen[False] == '' and 'Time anomalies detected in ' in seen[True]


@pytest.mark.parametrize('verbose', [False, True])
def test_a_change_seen_in_a_tsvz_store_is_news_only_to_a_verbose_one(tmp_path, capsys, verbose):
	p = str(tmp_path / 's.tsvz')
	other = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	other['a'] = ['a', '1']
	other.close()
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t.verbose = verbose
	capsys.readouterr()
	b = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	b['b'] = ['b', '2']
	b.close()
	t.checkExternalChanges()
	out = capsys.readouterr().out
	t.verbose = False
	t.close()
	assert ('External changes detected in ' in out) == verbose and (verbose or out == '')


@pytest.mark.parametrize('data, count', [(b'\xef\xbb\xbfid\tv\tw\na\t1\t2\nb\t3\n', 3), (b'id\tv\tw\t\na\t1\t2\nb\t3\n', 4),
										 (b'\xef\xbb\xbfid\tv\tw\t \t\r\na\t1\t2\nb\t3\n', 5)], ids=['bom', 'trailing-cell', 'both'])
def test_a_strict_store_follows_a_widening_as_the_rewrite_tells_one(tmp_path, data, count):
	# One answer: the exact rule that widens a line 1 with a byte order mark or an empty cell at its end follows one too. The
	# count is the line's own, its empty cells at the end included: a strict reader with no header counts so, and drops a
	# row of fewer cells.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	t = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	pad = [''] * (count - 3)
	assert t.correctColumnNum == count and dict(t) == {'a': ['a', '1', '2'] + pad, 'b': ['b', '3', ''] + pad}
	t['c'] = ['c', '4', '5']
	t.hardMapToFile()
	t.close()
	assert _bytes(p).startswith(data[:data.index(b'\n') + 1])
	again = TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)
	assert list(again) == ['a', 'b', 'c']
	again.close()


@pytest.mark.parametrize('data, header, row', [(b'id\tv\t\na\t1\tx\n', 'id', ['c', '4']),
											   (b'id\tv\tw\t\na\t1\t2\tz\n', 'id\tv', ['c', '4', '5'])])
@pytest.mark.parametrize('how', ['append', 'rewrite'])
def test_a_row_a_store_adds_under_a_line_1_with_empty_cells_at_its_end_is_kept_by_every_reader(tmp_path, data, header, row, how):
	# The store counted 2 for `id\tv\t` and appended `c\t4`; a strict reader given no header counts 3 and dropped it.
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	t = TSVZ.TSVZed(p, header=header, verbose=False, append_check_delay=60)
	t['c'] = row
	if how == 'rewrite':
		t.hardMapToFile()
	t.close()
	for kw in ({}, {'strict': True}, {'header': header, 'strict': False}):  # (a strict read with a header line 1 is not: an error, as ever)
		assert 'c' in TSVZ.readTabularFile(p, verbose=False, **kw), (kw, _bytes(p))
	lite = TSVZ.TSVZedLite(p, verbose=False)
	assert 'c' in lite
	lite.close()


@pytest.mark.parametrize('data', [b'id\tv\t\tw\na\t1\n', b'id\tx\tw\na\t1\n'], ids=['gap', 'other-cell'])
def test_a_strict_store_still_refuses_what_is_no_widening(tmp_path, data):
	p = str(tmp_path / 's.tsv')
	_touch(p, data)
	with pytest.raises(ValueError, match='Header mismatch'):
		TSVZ.TSVZed(p, header='id\tv', strict=True, verbose=False, append_check_delay=60)


@pytest.mark.parametrize('line1', [b'id\n', b''], ids=['start-of-header', 'nothing'])
def test_a_lone_key_appended_to_a_file_with_no_keyed_line_reads_as_a_reopen_reads_it(tmp_path, line1):
	p = str(tmp_path / 's.tsv')
	_touch(p, line1)
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	assert dict(t) == {}
	with open(p, 'ab') as f:
		f.write(b'a\n')
	_follow(t)
	reopened = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
	assert dict(t) == dict(reopened)
	reopened.close()
	t.close()
	if line1:
		assert 'a' in t


def test_a_row_appended_to_a_store_with_a_header_and_no_row_is_followed(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\tv\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	with open(p, 'ab') as f:
		f.write(b'a\t1\nb\n')  # (at the header's two columns the lone key is a deletion)
	_follow(t)
	assert dict(t) == {'a': ['a', '1']} and t.correctColumnNum == 2
	t.close()


def test_a_delete_at_two_columns_under_a_header_line_1_is_not_is_a_line(tmp_path):
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\t1\nb\t2\n')
	assert _run('delete', p, 'a', '--x-header', 'id')[0] == 0
	assert _bytes(p) == b'a\t1\nb\t2\na\n'
	assert _run('keys', p, '--x-header', 'id')[1].split() == ['b']
	assert list(TSVZ.readTabularFile(p, header='id', strict=False, verbose=False)) == ['b']


def test_a_delete_under_the_header_line_1_holds_moves_no_row_into_its_place(tmp_path):
	# 5.6's bytes: line 1 is the header, so the first keyed line is line 2's place and the lone key `b<TAB>` stays as it is.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'id\na\nb\t\n')
	assert _run('delete', p, 'a', '--x-header', 'id')[0] == 0
	assert _bytes(p) == b'id\nb\t\n'


def test_a_loose_lite_delete_leaves_line_1_in_the_header_place(tmp_path):
	# 5.6's bytes: a TSVZedLite given a header takes line 1 for its place even when line 1 is not that header.
	p = str(tmp_path / 's.tsv')
	_touch(p, b'a\na\t\t1\n')
	t = TSVZ.TSVZedLite(p, header='id', strict=False, verbose=False)
	try:
		del t['a']
	finally:
		t.close()
	assert _bytes(p) == b'a\n'


def test_a_flag_does_what_a_threading_event_does():
	flag = TSVZ._Flag()
	assert not flag.is_set() and not flag.isSet()
	assert flag.wait(0.01) is False and flag.wait(0) is False and flag.wait(-1) is False
	flag.set()
	flag.set()  # (twice: nothing to let go of the second time)
	assert flag.is_set() and flag.isSet()
	assert flag.wait() is True and flag.wait(0) is True and TSVZ._waited(flag, 0.1) is True
	flag.clear()
	assert not flag.is_set() and flag.wait(0.01) is False
	woken = []
	waiters = [threading.Thread(target=lambda: woken.append(flag.wait())) for _ in range(4)]
	for waiter in waiters:
		waiter.start()
	deadline = time.monotonic() + 10
	while len(flag._waiters) < 4 and time.monotonic() < deadline:
		time.sleep(0.01)
	flag.set()  # every waiter, with no timeout, is woken
	for waiter in waiters:
		waiter.join(10)
	assert woken == [True] * 4 and not flag._waiters


def test_a_ctrl_c_in_a_wait_for_the_writer_thread_leaves_nothing_another_thread_waits_for():
	# A threading.Event holds its lock across Python code, and an interrupt can skip a with statement's exit (bpo-29988):
	# on 3.6 a Ctrl-C there kept the lock, and the writer thread's next set() waited for it for ever (the exit hung after
	# one Ctrl-C; 5.12's flaky Ctrl-C test). A _Flag's set() takes no lock: a waiter cut off by a Ctrl-C leaves its own
	# lock in the list, held or let go of (put there by hand here), and set() and the other waiters go on.
	flag = TSVZ._Flag()
	held, let_go = threading.Lock(), threading.Lock()
	held.acquire()
	flag._waiters.extend([held, let_go])  # a wait cut off before set(), and one cut off after it
	woken = []
	waiter = threading.Thread(target=lambda: woken.append(flag.wait(10)))
	waiter.start()
	deadline = time.monotonic() + 10
	while len(flag._waiters) < 3 and time.monotonic() < deadline:
		time.sleep(0.01)
	setter = threading.Thread(target=flag.set)
	setter.start()
	setter.join(10)
	waiter.join(10)
	assert not setter.is_alive() and woken == [True]
	assert list(flag._waiters) == [held, let_go] and not held.locked()
	flag.set()  # (again: what is left behind costs a release, which raises nothing)


def test_a_section_lock_a_ctrl_c_left_held_is_let_go_of_by_its_holder():
	# A KeyboardInterrupt can land just after a with statement takes its lock and before the block is set up, or where the
	# block's exit never runs (bpo-29988): a plain lock was then held for ever. Taken here by hand, as such a Ctrl-C leaves it.
	lock = TSVZ._SectionLock()
	free = lambda: lock.acquire(False) and lock.release() is None  # (looked at from another thread)

	def elsewhere(fn):
		out = []
		other = threading.Thread(target=lambda: out.append(fn()))
		other.start()
		other.join(10)
		return out
	lock.acquire()
	assert elsewhere(free) == [False]
	with lock:  # this thread's next section lets go of it first
		assert elsewhere(free) == [False]
	assert elsewhere(free) == [True]
	lock.acquire()
	lock.acquire()  # (twice: a Ctrl-C in each of two sections)
	lock.letGo()
	assert elsewhere(free) == [True]
	lock.letGo()  # (nothing held: nothing to do)


def test_a_store_whose_lock_a_ctrl_c_left_held_writes_and_ends(tmp_path):
	# The writer thread's commit takes _memLock: held by this thread from a Ctrl-C in a set, it waited for ever, and so did
	# the commit here and the exit (5.12: 70 of 960 Ctrl-Cs that ended a loop of sets hung the exit on 3.14, 4 on 3.6).
	p = str(tmp_path / 's.tsv')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t._memLock.acquire()  # as such a Ctrl-C leaves it
	t.commitAppendToFile()  # let go of before the wait for the writer thread
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False)['a'] == ['a', '1']
	t._memLock.acquire()
	t['b'] = ['b', '2']  # and by the next set
	t._memLock.acquire()
	t.close()  # and by the close (_finish), as by the exit (_atExit)
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False)['b'] == ['b', '2']
	t._memLock.acquire()
	assert t._atExit() is None


def test_a_serve_writer_takes_back_a_job_queued_after_its_last_batch(tmp_path):
	store = TSVZ._ServeStore(str(tmp_path / 's.tsvz'), create=True)
	writer = store.writer
	writer.wait(writer.submit(b'a\t1\n', False))
	writer.barrier()  # (nothing queued: at once)
	store.close()
	with pytest.raises(RuntimeError, match='closing'):
		writer.submit(b'b\t2\n', False)
	writer.closing = False  # a submit that looked before the close, and queued after the thread's last batch
	with pytest.raises(RuntimeError, match='closing'):
		writer.submit(b'b\t2\n', False)
	assert not writer.queue
	writer.barrier()
	assert TSVZ.readTabularFile(str(tmp_path / 's.tsvz'), verbose=False) == {'a': ['a', '1']}


def _a_wait_that_is_interrupted(monkeypatch):
	waits = []

	def interrupted(event, timeout):
		waits.append(event)
		raise KeyboardInterrupt
	monkeypatch.setattr(TSVZ, '_waited', interrupted)
	return waits


def test_a_call_waiting_for_the_writer_thread_waits_through_waited(tmp_path, monkeypatch):
	# Both waits for the writer thread go through _waited, in steps: a Ctrl-C stops them on every platform.
	t = TSVZ.TSVZed(str(tmp_path / 's.tsv'), verbose=False, append_check_delay=60)
	waits = _a_wait_that_is_interrupted(monkeypatch)
	with pytest.raises(KeyboardInterrupt):
		t.checkExternalChanges()
	assert len(waits) == 1
	monkeypatch.undo()
	t.close()


def test_the_exit_waits_for_the_writer_thread_through_waited(tmp_path, monkeypatch):
	t = TSVZ.TSVZed(str(tmp_path / 's.tsv'), verbose=False, append_check_delay=60)
	waits = _a_wait_that_is_interrupted(monkeypatch)
	with pytest.raises(KeyboardInterrupt):
		t._finish()
	assert len(waits) == 1 and waits[0] is t._workerDone
	monkeypatch.undo()
	t.close()


#: ARGV: TSVZ's directory, a directory for the cases, KIND ('tsv' or 'tsvz'; a handler's 'tsv+nohdr': a store with no header,
#: 'tsv+hash': one that holds a '#' key, memory only), OP, AT ('raise', or a signal handler's name:
#: HANDLERS), START and STOP (the steps swept; STOP 0: to the operation's end) [, 'child']. One case per step of TSVZ's
#: code that OP runs in the main thread, each on a fresh file holding a, b and c. AT 'raise': a KeyboardInterrupt raised
#: at that step and caught, as a program that catches a Ctrl-C and goes on does; then no lock this thread left held (but
#: what the approved KL1 allows after close()), another thread's write through the same store, client or path returns,
#: and (a TSVZed) after one more write, a commit and close(), memory and the file agree but on the operation's own key
#: (deferred: a Ctrl-C between a section's change of memory and its line). A handler's name: that signal handler run at
#: the step, as a real signal's runs inside whatever the main thread was doing; then after a commit and close() memory
#: and the file agree on every key, and memory holds them in the file's order, the file's rows (their values and their
#: order) are those of one of the two serial runs (the operation and then the handler, or the handler and then the
#: operation), a '#' key memory still holds is where a serial run leaves it, and the operation's own line is counted
#: (written twice: docs/limitations.md, "A line can be written twice"). A case that has not ended in 25 s is a hang (its stacks printed), and the parent goes on after
#: it: every hang the sweeps met was a wait for ever, while a case takes 1 to 20 ms. The parent prints the failures and the counts, and exits 1 on any failure or hang.
_STEP_SWEEP = r"""
import dis, faulthandler, os, shutil, subprocess, sys, threading, time
HERE, BASE, KIND, OP, AT = sys.argv[1:6]
KIND, _, STORE = KIND.partition('+')
START, STOP = int(sys.argv[6]), int(sys.argv[7])
sys.path.insert(0, HERE)
import TSVZ as T

# The steps: each step of TSVZ's code in the main thread, the same on every run. 3.12+: every instruction
# (sys.monitoring; settrace's opcode events start late there). 3.7 to 3.11: settrace's opcode events, and only those (on
# 3.9 an opcode event right after a line event overwrites the line event's raise: the interrupt ran on, and the next C
# call failed with SystemError). 3.6: lines. Left out on 3.11+: NOP and NOT_TAKEN, which the exception table leaves
# out (a raise there skips the with statement's exit and the except clause), and where no signal is raised.
MAIN = threading.get_ident()
MON = getattr(sys, 'monitoring', None)
OPCODES = sys.version_info >= (3, 7)
SKIP = frozenset(dis.opmap[o] for o in ('NOT_TAKEN', 'NOP') if o in dis.opmap) if sys.version_info >= (3, 11) else ()
CODE = T._stopLiveStores.__code__.co_filename  # (TSVZ.py, as its code names it)
steps = None


class Steps(object):
	def __init__(self, n, act):
		self.n, self.act, self.count, self.fired, self.where = n, act, 0, False, '?'

	def hit(self, code, offset):
		if code.co_code[offset] in SKIP:
			return
		self.count += 1
		if self.count == self.n:
			self.fired = True  # (counted no more: the steps of the checks that follow are not the operation's)
			line = None
			for start, at in dis.findlinestarts(code):
				if start > offset:
					break
				line = at
			self.where = '%s:%s:%s' % (code.co_name, line, dis.opname[code.co_code[offset]])  # (where it landed, for a failure's note)
			self.act()


def instruction(code, offset):
	if code.co_filename == CODE and not steps.fired and threading.get_ident() == MAIN:
		steps.hit(code, offset)


def local(frame, event, arg):
	if event == ('opcode' if OPCODES else 'line') and not steps.fired:
		steps.hit(frame.f_code, frame.f_lasti)
	return local


def tracer(frame, event, arg):
	if frame.f_code.co_filename != CODE:
		return None
	if OPCODES:
		frame.f_trace_opcodes = True
	return local


if MON:
	MON.use_tool_id(3, 'sweep')
	MON.register_callback(3, MON.events.INSTRUCTION, instruction)
unraisable = []
if hasattr(sys, 'unraisablehook'):  # (3.8+)
	sys.unraisablehook = lambda u: unraisable.append(u.exc_type)


def stepped(n, act, run):
	'''Run ``run()`` with ``act()`` called at its n-th step; True when the step was reached (else ``run`` ended first).
	Returns (reached, the exception ``run`` raised or None).'''
	global steps
	steps = Steps(n, act)
	del unraisable[:]
	if MON:
		MON.set_events(3, MON.events.INSTRUCTION)
	else:
		sys.settrace(tracer)
	error = None
	try:
		run()
	except BaseException as e:
		error = (type(e), repr(e)[:200])  # (not the exception: its traceback would keep the cut write's open file, and its lock)
	finally:
		if MON:
			MON.set_events(3, 0)
		else:
			sys.settrace(None)
	if error is None and KeyboardInterrupt in unraisable:
		# Python dropped it: raised where a generator was being closed, it reports it as unraisable and goes on (3.12,
		# a closed rewrite's compaction plan): no Ctrl-C reaches the program there, nor does TSVZ see one.
		error = (None, 'unraisable')
	return steps.fired, error


def interrupted(error, notes):
	'''Note what the raise did: went up as a KeyboardInterrupt, or was dropped by Python (unraisable).'''
	if error is not None and error[0] is None:
		notes.append('allow:unraisable')
	elif error is None or error[0] is not KeyboardInterrupt:
		notes.append('fail:' + ('uncaught' if error is None else 'other:' + error[1]))


def where():
	return '@' + steps.where


def interrupt():
	raise KeyboardInterrupt


def fileRows(p):
	rows = T.readTabularFile(p, header='id\tv', verbose=False) if KIND == 'tsv' and STORE != 'nohdr' else T.readTabularFile(p, verbose=False)
	return {k: list(v) for k, v in rows.items()}


def apart(t, p):
	mem = {k: list(v) for k, v in t.items() if not k.startswith('#')}  # ('#' keys: memory only)
	rows = fileRows(p)
	return sorted(k for k in set(mem) | set(rows) if mem.get(k) != rows.get(k)), mem, rows


def elsewhere(write):
	'''``write()`` in another thread: False when it has not returned in 5 s (another thread's write takes microseconds:
	this is a wait for a lock left held).'''
	done = []

	def run():
		write()
		done.append(1)
	other = threading.Thread(target=run, daemon=True)
	other.start()
	other.join(5)
	return bool(done)


STORE_OPS = {
	'set': lambda t: t.__setitem__('x', ['x', '1']),
	'set-existing': lambda t: t.__setitem__('a', ['a', '9']),
	'del': lambda t: t.__delitem__('a'),
	'pop': lambda t: t.pop('a'),
	'popitem': lambda t: t.popitem(),
	'move': lambda t: t.move_to_end('a'),
	'move-first': lambda t: t.move_to_end('c', last=False),  # (every other key goes to the end)
	'setdefaults': lambda t: t.setDefaults(['', 'D']),
	'commit': lambda t: t.commitAppendToFile(),
	'reload': lambda t: t.reload(),
	'clear': lambda t: t.clear(),
	'rewrite': lambda t: t.rewrite(force=True),
	'close': lambda t: t.close(),
	'closed-commit': lambda t: t.commitAppendToFile(),  # (after close(): the writer thread's work, in this thread)
	'closed-rewrite': lambda t: t.rewrite(force=True),
	'exit': None,
}
OPKEY = {'set': 'x', 'set-existing': 'a', 'del': 'a', 'pop': 'a', 'popitem': 'c', 'move': 'a', 'move-first': 'c'}


def theExit(t):
	try:
		T._stopLiveStores()
	finally:  # (atexit goes on to the next callback after one that raised)
		again = getattr(T, '_stopLiveStoresAgain', None)
		if again is not None:
			again()


def storeCase(d, n):
	p = os.path.join(d, 'f.' + KIND)
	if KIND == 'tsv':
		with open(p, 'wb') as f:
			f.write(b'id\tv\n')
	t = T.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60 if OP == 'exit' else 0.01)
	for k in 'abc':
		t[k] = [k, '1']
	t.commitAppendToFile()
	if OP in ('commit', 'closed-commit', 'closed-rewrite', 'exit'):
		t['q'] = ['q', '1']  # (something queued)
	if OP.startswith('closed-'):
		t.close()
		t['q2'] = ['q2', '1']
	if OP == 'exit':
		T._exitArmed = T._daemonsOut = False  # (as at the program's one exit)
	reached, error = stepped(n, interrupt, lambda: (theExit if OP == 'exit' else STORE_OPS[OP])(t))
	if not reached:
		t.close()
		return None
	notes = []
	if OP == 'exit':  # (a first Ctrl-C is caught in the exit: it waits for the writes, and only a second abandons them)
		if error is not None and error[0] not in (None, KeyboardInterrupt):
			notes.append('fail:other:' + error[1])
		if 'q' not in fileRows(p):
			notes.append('fail:lost:q')
		return notes
	interrupted(error, notes)
	held = [name for name, lock in (('memLock', t._memLock), ) if lock._is_owned()]
	if OP.startswith('closed-') and t.writeLock.locked():
		held.append('writeLock')  # (no writer thread after close(): left by this thread)
	if held and OP.startswith('closed-'):
		# KL1, approved: a Ctrl-C in a write made after close() can leave the store's lock held (let go of at this
		# thread's next section) or its writeLock (nothing lets go of it): the writes that follow would wait for ever.
		notes.append('allow:kl1:' + '+'.join(held))
		t._memLock.letGo()
		return notes
	if held:
		notes.append('fail:held:' + '+'.join(held))
	if not elsewhere(lambda: t.__setitem__('other', ['other', '1'])):
		notes.append('fail:stuck')
		return notes
	if OP == 'clear':
		t.commitAppendToFile()  # (a clear under way when the Ctrl-C came has ended once a job behind it has)
	t['after'] = ['after', '1']
	if OP == 'closed-rewrite' and KIND == 'tsv':
		# A cut rewrite after close() can leave the file short of rows memory holds; the next rewrite makes it again
		# from memory (approved: "A write after close(), or in a forked child, can be cut by a Ctrl-C").
		t.rewrite(force=True)
	else:
		t.commitAppendToFile()
	t.close()
	keys, mem, rows = apart(t, p)
	lost = [k for k in ('after', 'other') if k not in rows or k not in mem]
	if lost:
		notes.append('fail:lost:' + ','.join(lost))
	if OP == 'closed-commit':
		if 'q2' not in rows:
			notes.append('fail:lost:q2')
		with open(p, 'rb') as f:
			copies = sum(1 for line in f.read().split(b'\n') if line.split(b'\t')[0] == b'q2')
		if copies > 1:
			notes.append('allow:twice')  # (cut after its write: written again by the next commit: "A line can be written twice")
	if OP != 'setdefaults' and keys:  # (a setDefaults() changes how every row reads: not compared)
		if OP in OPKEY and keys == [OPKEY[OP]]:
			# Deferred (5.17): a Ctrl-C between a section's change of memory and its queued line leaves that key apart.
			notes.append('allow:opkey')
		else:
			notes.append('fail:apart:%s mem=%r file=%r' % (','.join(keys), [mem.get(k) for k in keys], [rows.get(k) for k in keys]))
	return notes


CLIENT_OPS = {
	'client-set': lambda c, p, d: c.__setitem__('x', ['x', '1']),
	'client-del': lambda c, p, d: c.__delitem__('a'),
	'client-get': lambda c, p, d: c['a'],
	'client-pop': lambda c, p, d: c.pop('a'),
	'oneshot-append': lambda c, p, d: T.appendTabularFile(p, ['x', '1'], verbose=False),
	'oneshot-create': lambda c, p, d: T.appendTabularFile(p, ['x', '1'], verbose=False, createIfNotExist=True),
	'oneshot-scrub': lambda c, p, d: T.scrubTabularFile(p, verbose=False),
	'oneshot-clear': lambda c, p, d: T.clearTabularFile(p, verbose=False),
	'lite-set': lambda c, p, d: c.__setitem__('x', ['x', '1']),  # (a TSVZedLite: its file stays open between calls)
	'lite-del': lambda c, p, d: c.__delitem__('a'),  # (an appended deletion in a .tsvz file)
}


def clientCase(d, n):
	'''A TSVZClient with no handler (its engine in this process), a TSVZedLite or a one-shot call: no lock left held, and
	another thread's write through the same client (a Lite: to the same path, through a descriptor of its own, which a
	lock left on the Lite's open file holds off) or to the same path returns.'''
	p = os.path.join(d, 'f.' + KIND)
	for k in 'abc':
		T.appendTabularFile(p, [k, '1'], verbose=False, createIfNotExist=True)
	if OP == 'oneshot-create':
		p = os.path.join(d, 'new.' + KIND)  # (made by the append)
	lite = OP.startswith('lite')
	client = T.TSVZClient(p) if OP.startswith('client') else T.TSVZedLite(p, verbose=False) if lite else None
	reached, error = stepped(n, interrupt, lambda: CLIENT_OPS[OP](client, p, d))
	if not reached:
		if client is not None:
			client.close()
		return None
	notes = []
	interrupted(error, notes)
	locks = [('path', T._PATH_LOCKS.get(os.path.realpath(p)))]
	if client is not None and not lite:
		locks.append(('client', client._lock))
		if hasattr(client._backend, 'store'):
			locks.append(('store', client._backend.store.lock))
	held = [name for name, lock in locks if lock is not None and lock._is_owned()]
	if held:
		notes.append('fail:held:' + '+'.join(held))
	if client is not None and not lite:
		write = lambda: client.__setitem__('other', ['other', '1'])
	else:
		write = lambda: T.appendTabularFile(p, ['other', '1'], verbose=False, createIfNotExist=True)
	stuck = not elsewhere(write)
	if stuck:
		notes.append('fail:stuck')
	for _, lock in locks:  # (what the case left, let go of: the next case starts clean)
		while lock is not None and lock._is_owned():
			lock.release()
	if client is not None and not stuck:
		client.close()
	return notes


HANDLED_OPS = {
	'set': lambda t: t.__setitem__('x', ['x', '1']),
	'set-existing': lambda t: t.__setitem__('a', ['a', '9']),
	'del': lambda t: t.__delitem__('a'),
	'pop': lambda t: t.pop('a'),
	'popitem': lambda t: t.popitem(),
	'move': lambda t: t.move_to_end('a'),
	'move-first': lambda t: t.move_to_end('c', last=False),
	'set-defaults-row': lambda t: t.__setitem__(T.DEFAULTS_INDICATOR_KEY, [T.DEFAULTS_INDICATOR_KEY, 'D']),
	'del-defaults-row': lambda t: t.__delitem__(T.DEFAULTS_INDICATOR_KEY),
	'setdefaults': lambda t: t.setDefaults(['', 'D']),
	'set-marker': lambda t: t.__setitem__(T.DEFAULTS_INDICATOR_KEY, [T.DEFAULTS_INDICATOR_KEY, 'D']),
}
DEFAULTS_OPS = ('set-defaults-row', 'del-defaults-row', 'setdefaults', 'set-marker')
MOVE_OPS = ('move', 'move-first')


def own(t):
	'''The handler that sets what the operation sets, another way.'''
	if OP == 'setdefaults':
		t.setDefaults(['', 'H'])
	elif OP in DEFAULTS_OPS:
		t[T.DEFAULTS_INDICATOR_KEY] = [T.DEFAULTS_INDICATOR_KEY, 'H']
	else:
		t[OPKEY[OP]] = [OPKEY[OP], 'H']


def syncAppend(t, p):
	T.appendTabularFile(p, ['z', '1'], verbose=False)  # (another writer's line, under the lock as the format asks)


def syncFollow(t, p):
	t.checkExternalChanges()
	t.rewrite()  # (the writer thread reads the file into memory while the handler waits)


def sync(t, p):
	syncAppend(t, p)
	syncFollow(t, p)


HANDLERS = {
	'reload': lambda t, p: t.reload(),
	'clear': lambda t, p: t.clear(),
	'sync': sync,
	'own': lambda t, p: own(t),
	'commit': lambda t, p: t.commitAppendToFile(),  # (a flush on SIGUSR1)
	'set': lambda t, p: t.__setitem__('z', ['z', '1']),
	'set-b': lambda t, p: t.__setitem__('b', ['b', 'H']),  # (a row the operation may have captured)
	'del': lambda t, p: t.__delitem__('b'),
	# A move of another key, to the end and to the beginning (a legacy store's: a .tsvz move is memory only, its file keeps
	# first-appearance order): a, or b where the operation moves c first (a to the end is then the order it leaves).
	'move-other': lambda t, p: t.move_to_end('a' if OP == 'move-first' else 'b'),
	'movefirst-b': lambda t, p: t.move_to_end('b', last=False),
}
HANDLER_PARTS = {'sync': (syncAppend, syncFollow)}  # (a handler of several steps: the writer thread's flush can land between them)
# What a signal handler's clear() can make the operation it lands in raise, memory and the file agreeing: deferred to
# 5.17 (popitem's StopIteration and RuntimeError, move_to_end's TypeError), or a delete's KeyError for a key gone.
CLEARED = ('KeyError', 'StopIteration', 'RuntimeError', 'TypeError')


def opened(p, setup=True):
	if KIND == 'tsv' and not os.path.exists(p):
		with open(p, 'wb') as f:
			f.write(b'' if STORE == 'nohdr' else b'id\tv\n')
	t = T.TSVZed(p, rewrite_on_load=False, verbose=False, append_check_delay=60, **({} if STORE == 'nohdr' else {'header': 'id\tv'}))
	if setup:
		for k in 'abc':
			t[k] = [k, '1']
			if k == 'a' and STORE == 'hash':
				t['#n'] = ['#n', 'note']  # (memory only: a move to the beginning leaves it where it is)
		if OP == 'del-defaults-row':
			t[T.DEFAULTS_INDICATOR_KEY] = [T.DEFAULTS_INDICATOR_KEY, 'S']
		t.commitAppendToFile()
	return t


_ownLines = []


def ownLines(d):
	'''The lines the operation alone appends to the file (a run with no handler).'''
	if not _ownLines:
		p = os.path.join(d, 'ref.' + KIND)
		t = opened(p)
		with open(p, 'rb') as f:
			before = f.read()
		HANDLED_OPS[OP](t)
		t.commitAppendToFile()
		t.close()
		with open(p, 'rb') as f:
			after = f.read()
		_ownLines.append([line for line in after[len(before):].split(b'\n') if line] if after.startswith(before) else [])
		_ownLines.append(T._normalizeDefaults(t.defaults, t.delimiter) if OP == 'setdefaults' else None)
		os.remove(p)
	return _ownLines


_serialRuns, _serialOrders = [], []


def idle(t):
	'''Wait until the store's writer thread waits for work (in _wake: its tick after the last job it ran is over). A serial
	history's step starts there, so no commit of the writer thread's own lands in it: such a commit is a history of its own
	('c'), and a history without it then has one outcome. (After the set-up's commit, its tick wrote the operation's lines
	before another process's line in about 1 run in 5, and the sweep's one run of that history missed the other outcome.)'''
	end = time.monotonic() + 10
	while not t._wake._waiters and time.monotonic() < end:
		time.sleep(0.001)


def serials(d):
	'''The file's rows, in its order, after each serial history of the operation and the handler (then a commit and close()),
	and memory's keys, in its order ('#' keys too: memory only), after each (serialOrders):
	the operation lands before the handler or after it, or between the steps of one of several steps (a sync: another
	process's line, then following it), and the writer thread's flush can write the operation's lines at any time after it,
	and another process's line lands before or after them. An operation that raises ran nowhere (a clear() took its key).
	A signal handler that lands inside the operation can leave any of these.'''
	if not _serialRuns:
		parts = HANDLER_PARTS.get(AT) or (HANDLERS[AT],)
		count = 0
		for before in range(len(parts) + 1):  # (the handler's steps that come before the operation)
			for flush in [None] + list(range(before, len(parts) + 1)):  # (a flush after the operation, before that step)
				history = []
				for i in range(len(parts) + 1):
					if i == before:
						history.append('o')
					if i == flush:
						history.append('c')
					if i < len(parts):
						history.append(i)
				count += 1
				p = os.path.join(d, 'serial%d.%s' % (count, KIND))
				t = opened(p)
				for step in history:
					idle(t)
					try:
						if step == 'o':
							HANDLED_OPS[OP](t)
						elif step == 'c':
							t.commitAppendToFile()
						else:
							parts[step](t, p)
					except Exception:
						pass
				t.commitAppendToFile()
				t.close()
				rows = list(fileRows(p).items())
				if rows not in _serialRuns:
					_serialRuns.append(rows)
				if list(t.keys()) not in _serialOrders:
					_serialOrders.append(list(t.keys()))
				os.remove(p)
	return _serialRuns


def serialOrders(d):
	serials(d)
	return _serialOrders


def handlerCase(d, n):
	'''A signal handler that uses the store, run at the n-th step of the operation, as a real signal's runs inside
	whatever the main thread was doing: after a commit and close(), memory and the file agree on every key (and on the
	defaults), and the operation's own line is counted (written twice: docs/limitations.md, "A line can be written
	twice").'''
	lines, defaults = ownLines(d)
	p = os.path.join(d, 'f.' + KIND)
	t = opened(p)
	reached, error = stepped(n, lambda: HANDLERS[AT](t, p), lambda: HANDLED_OPS[OP](t))
	if not reached:
		t.close()
		return None
	notes = []
	if error is not None and error[0] is not None:
		if error[0].__name__ in CLEARED:
			notes.append('allow:raised-' + error[0].__name__)
		else:
			notes.append('fail:other:' + error[1])
	t.commitAppendToFile()
	t.close()
	keys, mem, rows = apart(t, p)
	order = [k for k in t.keys() if not k.startswith('#')]
	if keys:
		if STORE == 'nohdr' and AT == 'clear' and all(k not in mem and rows[k] == [k] for k in keys):
			# Deferred (5.17, docs/limitations.md "A signal handler's clear() in a store with no header"): after the clear the
			# store has no column count, and the deletion line written after it is the lone key, which the file reads as a row.
			notes.append('allow:lone-key')
		else:
			notes.append('fail:apart:%s mem=%r file=%r' % (','.join(keys), [mem.get(k) for k in keys], [rows.get(k) for k in keys]))
	elif order != list(rows):  # (the same rows: in the same order?)
		if OP == 'set' and [k for k in order if k != 'x'] == [k for k in rows if k != 'x']:
			# Deferred (5.17, docs/limitations.md "A set of a new key can leave its place in memory apart from the file's"): a
			# handler's line queued between the set's change of memory and its own line; only x's place differs.
			notes.append('allow:new-key-order')
		else:
			notes.append('fail:order mem=%r file=%r' % (order, list(rows)))
	if not keys and not any(note.startswith(('fail', 'allow:raised')) for note in notes):
		if list(rows.items()) not in serials(d):  # (memory and the file agree: a serial order of the two?)
			notes.append('fail:serial:file=%r serial=%r' % (list(rows.items()), serials(d)))
		elif any(k.startswith('#') for k in t.keys()) and list(t.keys()) not in serialOrders(d):
			# (where memory still holds its '#' key, its place among the rows: a serial one? A whole read of the file drops
			# it, and following another process's line while rows are queued reads it whole, as 5.14 did: deferred, 5.17)
			notes.append('fail:memory-order:%r serial=%r' % (list(t.keys()), serialOrders(d)))
	if OP in DEFAULTS_OPS:
		if OP == 'setdefaults':  # (no line: memory holds the defaults the program set, or the handler's own)
			want = [defaults] + ([T._normalizeDefaults(['', 'H'], t.delimiter)] if AT == 'own' else [])
		else:  # (memory's defaults are the file's)
			again = opened(p, setup=False)
			want = [again.defaults]
			again.close()
		if t.defaults not in want:
			notes.append('fail:defaults mem=%r want=%r' % (t.defaults, want))
	with open(p, 'rb') as f:
		copies = f.read().split(b'\n').count(lines[0]) if lines else 0
	if copies > 1:  # (KL-b; a clear drops a row's line or writes it before it clears, so the redo's copy is the only one,
		# but it keeps the defaults: a defaults line or marker it wrote or kept can be queued again by the redo. A move's
		# lines the clear came before (stale rows, which the redo's deletion lines take out again) are written twice.)
		notes.append(('fail' if AT == 'clear' and OP not in DEFAULTS_OPS + MOVE_OPS else 'allow') + ':twice')
	return notes


def case(d, n):
	if AT != 'raise':
		return handlerCase(d, n)
	if OP in CLIENT_OPS:
		return clientCase(d, n)
	return storeCase(d, n)


def child():
	n = START
	while not STOP or n <= STOP:
		d = os.path.join(BASE, 'case%d' % n)
		os.mkdir(d)
		faulthandler.dump_traceback_later(25, exit=True)
		print('CASE %d' % n, flush=True)
		notes = case(d, n)
		faulthandler.cancel_dump_traceback_later()
		shutil.rmtree(d, ignore_errors=True)
		if notes is None:
			print('END %d' % n, flush=True)
			return
		print('R %d %s' % (n, ' '.join(notes + ([where()] if any(note.startswith('fail') for note in notes) else [])) or 'ok'), flush=True)
		n += 1
	print('STOP', flush=True)


def parent():
	start, cases, fails, hangs, tags, shown = START, 0, 0, [], {}, []
	while True:
		proc = subprocess.Popen([sys.executable, __file__] + sys.argv[1:6] + [str(start), str(STOP), 'child'],
								stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		out, err = proc.communicate()
		last, ended = start, False
		for line in out.decode(errors='replace').splitlines():
			if line.startswith('CASE '):
				last = int(line.split()[1])
			elif line.startswith(('END', 'STOP')):
				ended = True
			elif line.startswith('R '):
				cases += 1
				for note in line.split(' ', 2)[2].split(' '):
					if note.startswith(('fail:', 'allow:', 'ok')):
						tag = ':'.join(note.split(':')[:2])
						tags[tag] = tags.get(tag, 0) + 1
				if ' fail:' in line:
					fails += 1
					if len(shown) < 5:
						shown.append(line)
		if ended:
			break
		hangs.append(last)
		shown.append('HANG at step %d (rc %s): %s' % (last, proc.returncode, '\n'.join(
			l for l in err.decode(errors='replace').splitlines() if 'TSVZ.py' in l or l.startswith(('Thread', 'Current')))[-1500:]))
		start = last + 1
		if len(hangs) > 3:
			break
	print('\n'.join(shown))
	print('SUM %s %s %s steps %d..%s cases=%d fails=%d hangs=%d %s' % (sys.argv[3], OP, AT, START, STOP or 'end', cases, fails, len(hangs),
		' '.join('%s=%d' % kv for kv in sorted(tags.items()))))
	sys.exit(1 if fails or hangs else 0)


if sys.argv[-1] == 'child':
	child()
else:
	parent()
"""


def _sweep(tmp_path, kind, op, at, start=1, stop=0):
	script = tmp_path / 'sweep.py'
	script.write_text(_STEP_SWEEP)
	cases = tmp_path / 'cases'
	cases.mkdir()
	try:
		# 480 s: the slowest sweep took 234.5 s (tsv-oneshot-scrub) on Python 3.9 (settrace, the slowest) with -n 32 beside
		# 96 CPU burners: 32 workers and 96 burners, 128 processes on 32 cores, as four suites of 32 workers load a release
		# run (2026-11-13); doubled. A case that hangs is ended by its 25 s watchdog; a sweep with many stuck cases (5 s each)
		# can also take this long, and fails either way.
		done = subprocess.run([sys.executable, str(script), HERE, str(cases), kind, op, at, str(start), str(stop)],
							  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=480)
	except subprocess.TimeoutExpired as e:
		raise AssertionError('the sweep did not end: {}'.format(e.stdout))
	assert done.returncode == 0, done.stdout + done.stderr
	swept = int(done.stdout.split(' cases=')[1].split()[0])
	assert start > 1 or swept >= 20, done.stdout  # (it went through the operation's steps)


#: The operations a Ctrl-C is swept through: (kind, op, START, STOP). The .tsv rewrite after close() has about 9,000 steps
#: on 3.14: in 7 parts of 1,300, so -n spreads them.
_INTERRUPT_SWEPT = ([(kind, op, 1, 0) for kind in ('tsv', 'tsvz') for op in (
	'set', 'set-existing', 'del', 'pop', 'popitem', 'setdefaults', 'commit', 'reload', 'rewrite', 'close')]
	+ [(kind, op, 1, 0) for kind in ('tsv', 'tsvz') for op in ('move', 'move-first')]
	+ [('tsv', 'closed-commit', 1, 0), ('tsvz', 'closed-commit', 1, 0), ('tsvz', 'closed-rewrite', 1, 0)]
	+ [(kind, op, 1, 0) for kind in ('tsv', 'tsvz') for op in ('clear', 'exit')]  # (exit: _stopLiveStores, a row queued)
	+ [(kind, op, 1, 0) for kind in ('tsv', 'tsvz') for op in (  # (a TSVZClient with no handler; one-shot calls; a TSVZedLite:
		# its .tsvz rows sweep the append's lock, its .tsv rows a clean Ctrl-C (lite-set) and the legacy delete's lock (lite-del))
		'client-set', 'client-del', 'client-get', 'client-pop', 'oneshot-append', 'oneshot-create', 'oneshot-scrub', 'oneshot-clear',
		'lite-set', 'lite-del')]
	+ [('tsv', 'closed-rewrite', start, start + 1299 if start < 7801 else 0) for start in range(1, 9100, 1300)])


@pytest.mark.parametrize('kind, op, start, stop', _INTERRUPT_SWEPT,
						 ids=['-'.join(map(str, case)) if case[2] > 1 or case[3] else '-'.join(case[:2]) for case in _INTERRUPT_SWEPT])
def test_a_ctrl_c_caught_at_any_step_of_an_operation_leaves_no_lock_held_and_memory_and_the_file_agreeing(tmp_path, kind, op, start, stop):
	# 5.13 swept a set and a commit; the 5.13 final review's own sweep of the rest was not in the repo, so a change that left
	# a hold there passed the suite. Each step of each operation, stepped as a real signal can land (_STEP_SWEEP).
	_sweep(tmp_path, kind, op, 'raise', start, stop)


#: The (kind, op, handler) a signal handler is swept through: every operation that changes memory in a section, with every
#: kind of handler (a .tsvz move is memory only: no move of a .tsvz store, as its file keeps first-appearance order). A
#: store with no header, and one that holds a '#' key (memory only), with the operations of rows.
_HANDLERS_SWEPT = ('reload', 'clear', 'sync', 'own', 'commit', 'set', 'set-b', 'del')
_ROW_OPS_SWEPT = ('set', 'set-existing', 'del', 'pop', 'popitem', 'move', 'move-first')
_HANDLER_SWEPT = [(kind, op, handler) for kind, ops, handlers in (
	('tsv', _ROW_OPS_SWEPT + ('set-defaults-row', 'del-defaults-row', 'setdefaults'), _HANDLERS_SWEPT + ('move-other', 'movefirst-b')),
	('tsvz', ('set', 'set-existing', 'del', 'pop', 'popitem', 'set-marker'), _HANDLERS_SWEPT),
	('tsv+nohdr', _ROW_OPS_SWEPT, _HANDLERS_SWEPT + ('move-other', 'movefirst-b')),
	('tsv+hash', _ROW_OPS_SWEPT, _HANDLERS_SWEPT + ('move-other', 'movefirst-b')))
	for op in ops for handler in handlers]


@pytest.mark.parametrize('kind, op, handler', _HANDLER_SWEPT, ids=['-'.join(case) for case in _HANDLER_SWEPT])
def test_a_signal_handler_that_uses_the_store_at_any_step_of_an_operation_leaves_memory_and_the_file_agreeing(tmp_path, kind, op, handler):
	# A handler that uses the store lands inside the section it interrupted, and its own section, or its wait for the writer
	# thread, lets go of that section's lock (_SectionLock). Each step of each operation, with each kind of handler: a flush
	# (commit), reload(), clear(), another process's line followed (sync), a set of the operation's own key (own), a set and
	# a delete of other keys.
	_sweep(tmp_path, kind, op, handler)



def test_a_section_lock_whose_hold_a_signal_handler_let_go_of_exits_without_an_error():
	# A signal handler that uses the store lands inside the section it interrupted. Its own section, or its wait for the writer
	# thread, lets go of the hold (taking it for a Ctrl-C's), and the interrupted section's exit then found the lock not held:
	# RuntimeError out of a set (5.13 before this). A check for the hold before the release leaves a gap a handler lands in.
	lock = TSVZ._SectionLock()
	with lock:
		with lock:  # the handler's section: it lets go of the interrupted one's hold first
			pass
	assert not lock._is_owned()
	with lock:
		lock.letGo()  # the handler's wait for the writer thread
	assert not lock._is_owned()
	with pytest.raises(ValueError):  # (an error in the section goes up as it was)
		with lock:
			lock.letGo()
			raise ValueError
	with lock:
		assert lock._is_owned()
	assert not lock._is_owned()
	acquired = []
	other = threading.Thread(target=lambda: acquired.append(lock.acquire(False)))
	other.start()
	other.join(10)
	assert acquired == [True]  # (nothing is left held by the sections above; the lock is the test's own)


def _a_store_whose_next_queueing_runs_a_handler(path, handler):
	"""A TSVZed whose next row queued (inside a set's section) first runs ``handler(store)``: where a signal handler lands."""
	t = TSVZ.TSVZed(path, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	fired = []

	class Queue(type(t.appendQueue)):
		def append(self, item):
			if not fired:
				fired.append(1)
				handler(t)
			super().append(item)
	t.appendQueue = Queue(t.appendQueue)
	return t


def _a_handler_that_sets_and_commits(t):
	t['h'] = ['h', '1']
	t.commitAppendToFile()


@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
@pytest.mark.parametrize('handler', [lambda t: t.commitAppendToFile(), lambda t: t.__setitem__('h', ['h', '1']),
									 _a_handler_that_sets_and_commits], ids=['commit', 'set', 'set-commit'])
def test_a_signal_handler_that_uses_the_store_inside_a_set_does_not_break_the_set(tmp_path, ext, handler):
	# 5.12 waited for ever in these (the handler waited for the lock its own thread held); 5.13 first raised "RuntimeError:
	# cannot release un-acquired lock" out of the set, from its exit, and the program died.
	p = str(tmp_path / ('h.' + ext))
	t = _a_store_whose_next_queueing_runs_a_handler(p, handler)
	t['a'] = ['a', '1']  # (the handler runs inside this set's section)
	t['b'] = ['b', '2']
	assert not t._memLock._is_owned()
	t.close()
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert rows['a'] == ['a', '1'] and rows['b'] == ['b', '2']


@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_sigterm_handler_that_closes_the_store_and_exits_inside_a_set_exits_with_that_exit(tmp_path, ext):
	# The common graceful stop. The exit of the interrupted set's section raised RuntimeError over the SystemExit (exit
	# status 1 instead of 0, 14 runs of 40 on 3.14).
	def stop(t):
		t.close()
		raise SystemExit(0)
	p = str(tmp_path / ('h.' + ext))
	t = _a_store_whose_next_queueing_runs_a_handler(p, stop)
	with pytest.raises(SystemExit) as stopped:
		t['a'] = ['a', '1']  # (the handler runs inside this set's section)
	assert stopped.value.code == 0 and not t._memLock._is_owned()


@pytest.mark.parametrize('when', ['before', 'after'])
@pytest.mark.parametrize('how', ['set', 'delete'])
@pytest.mark.parametrize('last', [False, True])
def test_a_signal_handlers_change_of_a_row_survives_a_move_it_lands_in(tmp_path, monkeypatch, last, how, when):
	# move_to_end has no value of its own, so a signal handler's set or delete of a row, landing inside it, must stay: 5.15's
	# redo set the rows the move had captured before the handler ran, and put them back over its change (a set lost, a
	# deleted row back; a move to the end lost its own key's change); 5.14 kept it when the handler landed after the move's lines
	# were queued. The redo makes the move again with the rows and in the order memory holds now. The handler runs once, as a
	# signal's does: a redo that queued its lines through _queueMoves would otherwise run it again, for ever.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t1\nc\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	target = 'a' if last else 'b'  # (a move to the end queues the key's own row, one to the beginning every other key's)
	real = TSVZ.TSVZed._queueMoves
	ran = []

	def handler():
		ran.append(1)
		if how == 'set':
			t[target] = [target, 'H']
		else:
			del t[target]

	def queueMoves(self, moved):  # (the section's own queueing, where the signal lands: just before it, or just after)
		if when == 'before' and not ran:
			handler()
		queued = real(self, moved)
		if when == 'after' and not ran:
			handler()
		return queued

	monkeypatch.setattr(TSVZ.TSVZed, '_queueMoves', queueMoves)
	t.move_to_end('a' if last else 'c', last=last)
	assert ran == [1] and not t._memLock._is_owned()
	t.commitAppendToFile()
	memory = [(k, list(v)) for k, v in t.items()]
	t.close()
	rows = [(k, list(v)) for k, v in TSVZ.readTabularFile(p, header='id\tv', verbose=False).items()]
	order = ['b', 'c', 'a'] if last else ['c', 'a', 'b']
	want = [(k, [k, 'H' if how == 'set' and k == target else '1']) for k in order if how == 'set' or k != target]
	assert memory == want and rows == want


@pytest.mark.parametrize('when', ['before', 'after'])
def test_a_signal_handlers_own_move_survives_a_move_to_the_beginning_it_lands_in(tmp_path, monkeypatch, when):
	# A move to the beginning sends every other key to the end. 5.15's redo sent them there in the order the section had
	# captured, so a signal handler's own move_to_end of one of them, landing inside it, was undone in memory and file (5.14's
	# memory kept it), and a '#' key (memory only) changed its place. Either serial order gives c, #n, b, a.
	p = str(tmp_path / 'm.tsv')
	_touch(p, b'id\tv\na\t1\nb\t1\nc\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	t['#n'] = ['#n', 'note']
	t.move_to_end('b')
	t.move_to_end('c')  # (memory a, #n, b, c)
	real = TSVZ.TSVZed._queueMoves
	ran = []

	def queueMoves(self, moved):  # (the section's own queueing, where the signal lands: just before it, or just after)
		queued = real(self, moved) if when == 'after' else None
		if not ran:
			ran.append(1)
			t.move_to_end('a')
		return real(self, moved) if when == 'before' else queued

	monkeypatch.setattr(TSVZ.TSVZed, '_queueMoves', queueMoves)
	t.move_to_end('c', last=False)
	assert ran == [1] and not t._memLock._is_owned()
	t.commitAppendToFile()
	memory = list(t.keys())
	t.close()
	assert memory == ['c', '#n', 'b', 'a'] and list(TSVZ.readTabularFile(p, header='id\tv', verbose=False)) == ['c', 'b', 'a']


#: ARGV: TSVZ's directory, 'commit', 'set' or 'reload', the file. A SIGALRM handler that uses the store while the main
#: thread sets new rows and deletes the one set 20 before, in a loop: every 2 ms, 50 calls (reload: one 2 ms after the last
#: ends, for 30 s and at least 50 calls, or 100 s). Real signals: the handler lands wherever Python is. Printed: when the
#: 50th call came, then the sets, the handler's calls, and the loop's keys whose last value (the program's) memory or the
#: file does not hold. Each key is set once, so a change a
#: handler undid stays undone (with keys set again, the next set of the key hid it).
_HANDLER_IN_SETS = r"""
import signal, sys, time
sys.path.insert(0, sys.argv[1])
import TSVZ
how, p = sys.argv[2], sys.argv[3]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False)
calls = [0]
stop = []
def handler(sig, frame):
	if stop:
		return
	calls[0] += 1
	if how == 'commit':
		t.commitAppendToFile()
	elif how == 'reload':
		t.reload()
		# (one at a time, 2 ms after the last ends: a reload can take longer than 2 ms, and a handler that lands in
		# itself goes on landing in itself, to a RecursionError)
		signal.setitimer(signal.ITIMER_REAL, 0.002)
	else:
		t['h%d' % calls[0]] = ['h', str(calls[0])]
signal.signal(signal.SIGALRM, handler)
signal.setitimer(signal.ITIMER_REAL, 0.002, 0 if how == 'reload' else 0.002)
model = {}
i = 0
# (reload: in 30 s, 5.14 left 2 to 11 keys apart in each of 8 runs, 3.14 and 3.6, both kinds; the file grows with every
# set, and each reload reads it whole, so a longer run adds few reloads. At least 50 calls, for a loaded host, where the
# timer's handler runs less often: 24 copies beside 24 CPU burners made 27 to 74 calls in 30 s on 3.11 (2026-11-12); the
# 50th came within 10.9 s there, and within 32.6 s beside 72 burners (3.11, 2026-11-13). 100 s, three times that, ends a
# run that has not got them, which the test then fails.)
start, fifty = time.monotonic(), None
while True:
	now = time.monotonic()
	if fifty is None and calls[0] >= 50:
		fifty = now - start
	if how != 'reload' and calls[0] >= 50 or how == 'reload' and (fifty is not None and now >= start + 30 or now >= start + 100):
		break
	k = 'k%d' % i
	t[k] = [k, str(i)]
	model[k] = [k, str(i)]
	if i >= 20:
		k = 'k%d' % (i - 20)
		del t[k]
		del model[k]
	i += 1
stop.append(1)
signal.setitimer(signal.ITIMER_REAL, 0)
memory = {k: list(v) for k, v in t.items() if k.startswith('k')}
t.close()
rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
written = {k: v for k, v in rows.items() if k.startswith('k')}
print('fifty', fifty)
print(i, calls[0], sorted(k for k in set(model) | set(memory) | set(written) if not model.get(k) == memory.get(k) == written.get(k)))
"""


@pytest.mark.skipif(os.name != 'posix', reason='SIGALRM')
@pytest.mark.parametrize('how, ext', [('commit', 'tsv'), ('set', 'tsv'), ('reload', 'tsv'), ('reload', 'tsvz')])
def test_a_real_signal_handler_that_uses_the_store_while_the_program_sets_rows_leaves_memory_and_the_file_as_it_set_them(tmp_path, how, ext):
	# 5.12 waited for ever at the first signal that landed inside a set. 5.13 and 5.14 went on, but a handler's reload()
	# inside a set or delete undid the change in memory and wrote it all the same: keys whose memory and file differed
	# (2 to 11 in 30 s of reloads). A section that finds its hold let go of now makes its change again.
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_IN_SETS)
	try:
		# 150 s: the run takes about a second (reload: 30 s by design, and up to 100 s on a host too loaded to give it 50
		# calls sooner); only a wait for ever (5.12's) takes this long.
		done = subprocess.run([sys.executable, str(script), HERE, how, p], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
							  universal_newlines=True, timeout=150)
	except subprocess.TimeoutExpired as e:
		raise AssertionError('a handler that used the store waited for ever: {}'.format(e.stderr))
	assert done.returncode == 0 and not done.stderr, done.stderr
	sets, calls, apart = done.stdout.strip().split('\n')[-1].split(' ', 2)  # (the last line: TSVZ prints 'Created' first)
	assert int(calls) >= 50 and apart == '[]', done.stdout


def test_the_methods_that_change_memory_hold_no_cell_variables():
	# A nested function that uses a method's names makes them cell variables of the whole method, read through a cell at
	# every use: the 5.15 plan's first prototype of the redo did that and cost 7 to 9% of a set. The redos are methods.
	for name in ('__setitem__', '__delitem__', 'pop', 'popitem', 'move_to_end', '_move', 'setDefaults', '_specSetItem',
				 '_specSetMarker', '_specDelItem'):
		assert getattr(TSVZ.TSVZed, name).__code__.co_cellvars == (), name  # (5.14's move_to_end had its key, before 3.12)


class _LeakyLock(TSVZ._SectionLock):
	"""A section lock that a Ctrl-C leaves held, in the thread ``victim`` (the one that gets the Ctrl-C) only: ``where``
	'enter', the interrupt lands after the acquire and before the block is set up (seen on 3.14); 'exit', the block's exit is
	cut off before it lets go (3.6's end of a block, bpo-29988)."""
	where = 'enter'
	victim = None

	def __enter__(self):
		self.acquire()
		if self.where == 'enter' and threading.current_thread() is self.victim:
			raise KeyboardInterrupt
		return True

	def __exit__(self, *exc):
		if self.where == 'exit' and threading.current_thread() is self.victim:
			raise KeyboardInterrupt
		self.release()


_MUTATORS = [  # (the file, what is done to a store of the rows a and b; together the 11 sections a main thread changes memory in)
	('tsv', 'setDefaults', lambda t: t.setDefaults(['id', 'q'])),
	('tsv', 'set the defaults', lambda t: t.__setitem__(TSVZ.DEFAULTS_INDICATOR_KEY, [TSVZ.DEFAULTS_INDICATOR_KEY, 'q'])),
	('tsv', 'set a row', lambda t: t.__setitem__('a', ['a', '2'])),
	('tsv', 'delete the defaults', lambda t: t.__delitem__(TSVZ.DEFAULTS_INDICATOR_KEY)),
	('tsv', 'delete a row', lambda t: t.__delitem__('a')),
	('tsv', 'pop', lambda t: t.pop('a')),
	('tsv', 'popitem', lambda t: t.popitem()),
	('tsv', 'move_to_end', lambda t: t.move_to_end('a')),
	('tsvz', 'set a row', lambda t: t.__setitem__('a', ['a', '2'])),
	('tsvz', 'set a marker', lambda t: t.__setitem__('#_note_#', ['#_note_#', 'q'])),
	('tsvz', 'delete a row', lambda t: t.__delitem__('a')),
	('tsvz', 'pop', lambda t: t.pop('a')),
	('tsvz', 'popitem', lambda t: t.popitem()),
]


@pytest.mark.parametrize('where', ['enter', 'exit'])
@pytest.mark.parametrize('ext, name, mutate', _MUTATORS, ids=[ext + ' ' + name for ext, name, _ in _MUTATORS])
def test_a_ctrl_c_that_leaves_a_sets_lock_held_is_let_go_of_by_the_set_it_goes_up_through(tmp_path, ext, name, mutate, where):
	# A program that catches a Ctrl-C and goes on, after a Ctrl-C that landed where the section's exit never ran (15 and 17
	# of 320 runs on 3.6, 12 and 2 of 320 on 3.14, in two measurements for 5.13): another thread's set, and a .tsv store's
	# background appends, waited until this thread used the store again. The interrupt goes up through the method, which
	# lets go of the hold.
	t = TSVZ.TSVZed(str(tmp_path / ('f.' + ext)), header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	real = t._memLock
	leaky = t._memLock = _LeakyLock()
	leaky.where = where
	leaky.victim = threading.current_thread()
	try:
		with pytest.raises(KeyboardInterrupt):
			mutate(t)
		assert not leaky._is_owned(), 'the Ctrl-C left the lock held by this thread'
		free = []

		def probe():  # (another thread could take it: and lets go of it again)
			got = leaky.acquire(False)
			if got:
				leaky.release()
			free.append(got)
		other = threading.Thread(target=probe)
		other.start()
		other.join(10)
		assert free == [True]
	finally:
		t._memLock = real
		t.close()


def _free_elsewhere(lock):
	"""True when another thread can take ``lock`` (and lets go of it again)."""
	free = []

	def probe():
		got = lock.acquire(False)
		if got:
			lock.release()
		free.append(got)
	other = threading.Thread(target=probe)
	other.start()
	other.join(10)
	return free == [True]


_ONE_SHOT_CALLS = {
	'append': lambda p: TSVZ.appendTabularFile(p, ['x', '1'], verbose=False),
	'create': lambda p: TSVZ.appendTabularFile(p, ['x', '1'], verbose=False, createIfNotExist=True),  # (a missing file)
	'scrub': lambda p: TSVZ.scrubTabularFile(p, verbose=False),
	'clear': lambda p: TSVZ.clearTabularFile(p, verbose=False),
}


@pytest.mark.parametrize('where', ['enter', 'exit'])
@pytest.mark.parametrize('call', sorted(_ONE_SHOT_CALLS))
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_ctrl_c_that_leaves_a_paths_lock_held_is_let_go_of_by_the_call_it_goes_up_through(tmp_path, ext, call, where):
	# The one-shot calls hold a path's in-process lock while they lock the file. A Ctrl-C that skipped the with statement's
	# exit there (5.14, an RLock: 47 of 32,303 steps of these calls and a TSVZClient's on 3.14) left it held, and this
	# process's writer threads of that path (a .tsvz TSVZed's appends, a TSVZClient's writer) waited for ever, and so did
	# its exit. A path's lock is never nested by TSVZ's code: a section lock, let go of by the call the Ctrl-C goes up through.
	p = str(tmp_path / ('f.' + ext))
	if call != 'create':
		TSVZ.appendTabularFile(p, ['a', '1'], verbose=False, createIfNotExist=True)
	leaky = TSVZ._PATH_LOCKS[os.path.realpath(p)] = _LeakyLock()
	leaky.where = where
	leaky.victim = threading.current_thread()
	try:
		with pytest.raises(KeyboardInterrupt):
			_ONE_SHOT_CALLS[call](p)
		assert not leaky._is_owned(), 'the Ctrl-C left the lock held by this thread'
		assert _free_elsewhere(leaky)
	finally:
		leaky.letGo()
		TSVZ._PATH_LOCKS.pop(os.path.realpath(p), None)


def test_a_ctrl_c_in_a_one_shot_call_does_not_stop_a_tsvz_stores_commit_of_the_same_path(tmp_path):
	# Worse than 5.12 in 5.13 and 5.14: a .tsvz store's commit runs on its writer thread, which takes the path's lock the
	# caught Ctrl-C left held in the main thread. 5.12 committed in the calling thread, which the RLock let in.
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	leaky = TSVZ._PATH_LOCKS[os.path.realpath(p)] = _LeakyLock()
	leaky.victim = threading.current_thread()
	committed = []

	def commit():
		t['b'] = ['b', '2']
		t.commitAppendToFile()
		committed.append(1)
	try:
		with pytest.raises(KeyboardInterrupt):
			TSVZ.appendTabularFile(p, ['x', '1'], verbose=False)
		leaky.victim = None
		other = threading.Thread(target=commit, daemon=True)
		other.start()
		other.join(10)  # (the commit takes milliseconds; the failure is a wait for ever)
		assert committed, 'the commit waited for the lock the Ctrl-C left held'
		assert TSVZ.readTabularFile(p, verbose=False)['b'] == ['b', '2']
	finally:
		leaky.letGo()  # (what 5.14 left held, so the store can close)
		t.close()
		TSVZ._PATH_LOCKS.pop(os.path.realpath(p), None)


@pytest.mark.parametrize('where', ['enter', 'exit'])
@pytest.mark.parametrize('which', ['client', 'engine'])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_ctrl_c_that_leaves_a_clients_lock_held_is_let_go_of(tmp_path, ext, which, where):
	# A TSVZClient with no handler: its lock (one request at a time) and its engine's (a read nests it, so an RLock, let go
	# of whole where a Ctrl-C leaves _serveRespond, which nothing calls holding it). A Ctrl-C that left either held made
	# another thread's request wait for ever (the engine's: that thread then held the client's, so the first thread's
	# next request waited too).
	c = TSVZ.TSVZClient(str(tmp_path / ('c.' + ext)))
	c['a'] = ['a', '1']
	leaky = _LeakyLock()
	leaky.where = where
	leaky.victim = threading.current_thread()
	if which == 'client':
		c._lock = leaky
	else:
		c._backend.store.lock = leaky
	done = []
	other = None

	def write():
		c['b'] = ['b', '2']
		done.append(1)
	try:
		with pytest.raises(KeyboardInterrupt):
			c['x'] = ['x', '1']
		leaky.victim = None
		other = threading.Thread(target=write, daemon=True)
		other.start()
		other.join(10)  # (a request takes milliseconds; the failure is a wait for ever)
		assert done, "another thread's request waited for the lock the Ctrl-C left held"
		assert c['b'] == ['b', '2']
	finally:
		leaky.letGo()  # (what 5.14 left held, so the other thread and the close end)
		if other is not None:
			other.join(10)
		c.close()


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_a_served_client_answers_each_request_after_a_caught_ctrl_c(tmp_path):
	# A Ctrl-C that landed while a client waited for a handler's reply left the reply unread on the connection, and the
	# next request read it: c['b'] gave a's row, len() raised ValueError, and every later answer was one request behind
	# (5.12 to 5.14). A request a Ctrl-C cut now drops the connection, and the next one connects again first.
	p = str(tmp_path / 'd.tsvz')
	TSVZ.appendTabularFile(p, ['a', '1'], verbose=False, createIfNotExist=True)
	TSVZ.appendTabularFile(p, ['b', '2'], verbose=False)
	proc = _serve_process(p)
	try:
		c = TSVZ.TSVZClient(p)
		connection = c._backend
		assert isinstance(connection, TSVZ._ServeConnection)
		readline = connection.rfile.readline

		def cut(*args):
			connection.rfile.readline = readline
			time.sleep(0.2)  # (the reply comes meanwhile: a local socket's round trip takes microseconds)
			raise KeyboardInterrupt
		connection.rfile.readline = cut
		with pytest.raises(KeyboardInterrupt):
			c['a']
		assert c['b'] == ['b', '2']
		assert len(c) == 2
		assert 'zz' not in c
		c.close()
	finally:
		proc.terminate()
		proc.communicate(timeout=10)


#: ARGV: TSVZ's directory, the store. ``tsvz serve STORE``, with a SIGTERM that it gets as it starts each connection's thread.
_SIGTERM_AS_A_CONNECTION_STARTS = r"""
import os, signal, socketserver, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
real = socketserver.ThreadingMixIn.process_request
def process_request(self, request, address):
	os.kill(os.getpid(), signal.SIGTERM)  # (handled here, as a SIGTERM that comes while a connection's thread starts)
	return real(self, request, address)
socketserver.ThreadingMixIn.process_request = process_request
sys.exit(TSVZ._cliMain(['serve', sys.argv[2]]))
"""


@pytest.mark.skipif(not hasattr(__import__('socket'), 'AF_UNIX'), reason='Unix sockets')
def test_tsvz_serve_stops_on_a_sigterm_that_lands_as_a_connection_starts(tmp_path):
	# socketserver takes an Exception raised while it starts a connection's thread for that request's failure, and goes
	# on: a SIGTERM there (_ServeSignal, an Exception) was swallowed, and the handler served on, until a service manager's
	# SIGKILL skipped its last writes (found under load by the test above: 9 to 11 of 64 runs). Now it goes up, as a Ctrl-C.
	p = str(tmp_path / 's.tsvz')
	script = tmp_path / 'serve.py'
	script.write_text(_SIGTERM_AS_A_CONNECTION_STARTS)
	proc = subprocess.Popen([sys.executable, str(script), HERE, p], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
	try:
		deadline = time.monotonic() + 10
		while TSVZ._serveFind(p) is None:
			if proc.poll() is not None or time.monotonic() > deadline:
				proc.kill()  # (a handler still running would make a communicate() here wait for ever, as the assert's message did)
				raise AssertionError(proc.stderr.read())
			time.sleep(0.02)
		TSVZ._ServeConnection(TSVZ._serveFind(p)).close()  # (the handler starts its thread: the SIGTERM lands there)
		assert proc.wait(10) == 0  # (a handler stops in milliseconds; 5.14 served on for ever)
	finally:
		if proc.poll() is None:
			proc.kill()
		proc.communicate()
	assert not os.path.exists(p + '.serve')
def test_a_tsvz_commit_lists_writes_and_pops_only_the_rows_it_listed(tmp_path, monkeypatch):
	# 5.15: a .tsvz commit lists the queue, writes, then takes out only what it listed, as a loose store's does, so a Ctrl-C
	# anywhere in it drops no row (5.14 took them out first: 559 of 954 steps of a commit after close() lost the row, on
	# 3.14; the step sweep's closed-commit case). A row queued while the write runs stays queued, for the next commit.
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t.close()  # (the commit runs in this thread)
	t['r1'] = ['r1', '1']
	t['r2'] = ['r2', '2']
	real = TSVZ._specAppendPayload

	def append(*args, **kwargs):
		t['r3'] = ['r3', '3']  # (set while the write runs)
		return real(*args, **kwargs)
	monkeypatch.setattr(TSVZ, '_specAppendPayload', append)
	t.commitAppendToFile()
	monkeypatch.undo()
	rows = TSVZ.readTabularFile(p, verbose=False)
	assert rows['r1'] == ['r1', '1'] and rows['r2'] == ['r2', '2'] and 'r3' not in rows
	assert len(t.appendQueue) == 1
	t.commitAppendToFile()
	assert TSVZ.readTabularFile(p, verbose=False)['r3'] == ['r3', '3'] and not t.appendQueue


@pytest.mark.parametrize('where', ['before', 'after'])
def test_a_tsvz_commit_a_ctrl_c_cuts_in_its_write_drops_no_row(tmp_path, monkeypatch, where):
	# A .tsvz commit after close() (or in a forked child) runs in the caller's thread. 5.14 took the rows out of the queue
	# before it wrote them and put them back only for an Exception, so a Ctrl-C in the write dropped them: in memory, not in
	# the file, and no later commit wrote them (5.13 final review: 582 of 996 steps). Now they leave the queue once they are on
	# disk: a Ctrl-C before the write leaves them queued, one after it has them written again by the next commit.
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t.close()  # (the commit runs in this thread)
	t['r1'] = ['r1', '1']
	t['r2'] = ['r2', '2']
	real = TSVZ._specAppendPayload

	def append(*args, **kwargs):
		if where == 'before':
			raise KeyboardInterrupt
		real(*args, **kwargs)
		raise KeyboardInterrupt  # (the rows are on disk, and not yet out of the queue)
	monkeypatch.setattr(TSVZ, '_specAppendPayload', append)
	with pytest.raises(KeyboardInterrupt):
		t.commitAppendToFile()
	monkeypatch.undo()
	assert len(t.appendQueue) == 2
	t.commitAppendToFile()  # (the program caught the Ctrl-C and goes on)
	assert not t.appendQueue
	rows = TSVZ.readTabularFile(p, verbose=False)
	assert rows['r1'] == ['r1', '1'] and rows['r2'] == ['r2', '2']
	with open(p, 'rb') as f:
		copies = [line.split(b'\t')[0] for line in f.read().split(b'\n')].count(b'r1')
	assert copies == (1 if where == 'before' else 2)  # (written again: the last copy wins)


def _a_store_of_rows(path, rows):
	if path.endswith('.tsv'):
		with open(path, 'wb') as f:
			f.write(b'id\tv\n' + b''.join(b'k%d\t%d\n' % (i, i) for i in range(rows)))
	else:
		TSVZ.appendTabularFile(path, ['id', 'v'], verbose=False, createIfNotExist=True)
		with open(path, 'ab') as f:
			f.write(b''.join(b'k%d\t%d\n' % (i, i) for i in range(rows)))
	return TSVZ.TSVZed(path, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)


@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_load_whose_waiter_a_ctrl_c_took_away_stops_and_changes_nothing(tmp_path, monkeypatch, ext):
	# The load runs on the writer thread, which went on reading after a Ctrl-C ended the wait, while the main thread
	# printed the traceback and shut down: a 1.5M-row store took up to a second or two more to end (5.13, 5.14). The read
	# now stops at its next read (a loose file: its reader's file swapped; .tsvz: once a chunk) and memory stays as it was.
	p = str(tmp_path / ('s.' + ext))
	t = _a_store_of_rows(p, 20000)
	OrderedDict.__setitem__(t, 'mem', ['mem', '1'])  # (in memory only: a finished reload drops it)
	held = len(t)
	inside, interrupted = threading.Event(), threading.Event()

	def entered():  # (the writer thread, in the reload's read: it goes on once the Ctrl-C has stopped the wait)
		inside.set()
		interrupted.wait(10)  # (the wait is microseconds; 10 s only ends a broken test)

	if ext == 'tsv':
		real = TSVZ._legacyReadLoop

		def readLoop(*args, **kwargs):
			entered()
			return real(*args, **kwargs)
		monkeypatch.setattr(TSVZ, '_legacyReadLoop', readLoop)
	else:
		real = TSVZ._iterPartLines

		def partLines(*args, **kwargs):
			entered()
			for item in real(*args, **kwargs):
				yield item
		monkeypatch.setattr(TSVZ, '_iterPartLines', partLines)

	def waited(flag, timeout):
		inside.wait(10)
		raise KeyboardInterrupt
	monkeypatch.setattr(TSVZ, '_waited', waited)
	with pytest.raises(KeyboardInterrupt):
		t.reload()
	monkeypatch.undo()
	interrupted.set()
	t['b'] = ['b', '2']
	t.commitAppendToFile()  # (behind the stopped load: the thread runs on)
	assert t['mem'] == ['mem', '1'] and len(t) == held + 1 and t._workerRuns()
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False)['b'] == ['b', '2']
	t.reload()
	assert 'mem' not in t and t['b'] == ['b', '2'] and len(t) == held
	t.close()


def _a_ctrl_c_in_this_threads_waits(monkeypatch):
	"""Each wait of this thread for the writer thread raises KeyboardInterrupt at once; other threads wait as before."""
	me, real = threading.current_thread(), TSVZ._waited

	def waited(flag, timeout):
		if threading.current_thread() is me:
			raise KeyboardInterrupt
		return real(flag, timeout)
	monkeypatch.setattr(TSVZ, '_waited', waited)


def _the_writer_thread_held_off(t):
	"""Hold ``t.writeLock`` in another thread and hand the writer thread a write that waits for it (a commit with
	nothing queued would not); return the function that lets go (the write then ends)."""
	held, done = threading.Event(), threading.Event()

	def hold():
		with t.writeLock:
			held.set()
			done.wait(10)  # (the test lets go within milliseconds; 10 s only ends a broken one)
	holder = threading.Thread(target=hold, daemon=True)
	holder.start()
	held.wait(10)
	def write():
		with t.writeLock:
			pass
	committer = threading.Thread(target=t._call, args=(write,), daemon=True)
	committer.start()
	deadline = time.monotonic() + 10
	while not t._writing and time.monotonic() < deadline:  # (the writer thread took the write, and waits for the lock)
		time.sleep(0.001)
	assert t._writing  # (else a test goes on with no write held off, and tests nothing)

	def letGo():
		done.set()
		holder.join(10)
		committer.join(10)
	return letGo


@pytest.mark.parametrize('exiting', [False, True], ids=['running', 'at exit'])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_job_whose_waiter_a_ctrl_c_took_away_is_taken_back_unless_at_exit(tmp_path, monkeypatch, ext, exiting):
	# A Ctrl-C that ended the wait for a clear() not yet begun left it to run later, after whatever the program set once it
	# caught the Ctrl-C: those rows went from a loose store's memory and file, and from a .tsvz store's file while its
	# memory kept them (5.13 final review: 45 of 227 steps of a .tsvz clear). Now it is taken back, but at exit.
	p = str(tmp_path / ('s.' + ext))
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	t._exiting = exiting
	letGo = _the_writer_thread_held_off(t)
	_a_ctrl_c_in_this_threads_waits(monkeypatch)
	with pytest.raises(KeyboardInterrupt):
		t.clear()
	monkeypatch.undo()
	t['c'] = ['c', '3']
	t['d'] = ['d', '4']
	letGo()
	t.commitAppendToFile()
	memory = dict(t)
	t._exiting = False
	t.close()
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert memory == rows
	assert sorted(rows) == ([] if exiting else ['a', 'b', 'c', 'd'])  # (at exit the clear ran, after c and d were set)


@pytest.mark.skipif(not hasattr(sys, 'monitoring'), reason='sys.monitoring (3.12+), where the exception table has the hole')
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_ctrl_c_at_the_back_jump_of_the_wait_for_the_writer_thread_takes_the_job_back(tmp_path, monkeypatch, ext):
	# Python 3.12 to 3.14 leave a loop's back jump inside a try block out of the exception table, so a KeyboardInterrupt
	# raised there skipped _call's take-back of the job (a real signal lands at a back jump, in the few instructions after
	# a step of the wait timed out): the clear() stayed queued, to run after the rows the program set once it caught the
	# Ctrl-C (5.15 review). The wait's loop is a method of its own, whose call the table covers.
	p = str(tmp_path / ('s.' + ext))
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, rewrite_on_load=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	letGo = _the_writer_thread_held_off(t)
	me, real = threading.current_thread(), TSVZ._waited
	stepped, fired = [], []

	def waited(flag, timeout):
		if threading.current_thread() is not me:
			return real(flag, timeout)
		stepped.append(1)
		return False  # (a step of the wait that ended with the job not done: the loop goes round)
	monkeypatch.setattr(TSVZ, '_waited', waited)
	backward = dis.opmap['JUMP_BACKWARD']

	def jump(code, offset):  # (the first back jump TSVZ's code makes in this thread after a step of its wait)
		if stepped and not fired and threading.current_thread() is me and code.co_filename == TSVZ.__file__ \
				and code.co_code[offset] == backward:
			fired.append(offset)
			raise KeyboardInterrupt
	monitoring = sys.monitoring
	monitoring.use_tool_id(4, 'test')
	monitoring.register_callback(4, monitoring.events.INSTRUCTION, jump)
	monitoring.set_events(4, monitoring.events.INSTRUCTION)
	try:
		with pytest.raises(KeyboardInterrupt):
			t.clear()
	finally:
		monitoring.set_events(4, 0)
		monitoring.register_callback(4, monitoring.events.INSTRUCTION, None)
		monitoring.free_tool_id(4)
	monkeypatch.undo()
	assert fired, 'the loop made no back jump'
	t['c'] = ['c', '3']
	letGo()
	t.commitAppendToFile()
	memory = dict(t)
	t.close()
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert memory == rows and sorted(rows) == ['a', 'b', 'c']  # (the clear never ran)


def test_a_tsvz_clear_keeps_memory_and_file_together_for_a_row_set_while_it_runs(tmp_path):
	# 5.14 emptied memory in the calling thread, then the job committed and cleared the file: a row set in between was
	# committed, then cleared from the file, while memory kept it. Memory is now emptied as the queue is listed, in the job.
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['q'] = ['q', '1']  # (queued at the clear)
	real = t._specCommitLocked
	setting = [True]

	def commit(*args):  # (the writer thread, inside the clear's job; not its tick's commit of q, which may come first)
		if setting and sys._getframe(1).f_code.co_name == '_specClearFile':
			setting.pop()
			t['n'] = ['n', '1']
		return real(*args)
	t._specCommitLocked = commit
	t.clear()
	del t._specCommitLocked
	t.commitAppendToFile()
	rows = TSVZ.readTabularFile(p, verbose=False)
	assert dict(t) == rows == {'n': ['n', '1']}
	t.close()


def test_a_tsvz_clear_that_cannot_clear_drops_no_row(tmp_path, monkeypatch):
	# The clear empties memory in its job: when the file cannot be cleared the store reloads (at its next tick, or at
	# close), and memory is the file again, the rows queued before the clear written.
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
	t['q'] = ['q', '1']

	def refused(*args, **kwargs):
		raise OSError(errno.EIO, 'no clear')
	monkeypatch.setattr(TSVZ, '_specClear', refused)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t.clear()
	monkeypatch.undo()
	t.close()
	assert dict(t) == TSVZ.readTabularFile(p, verbose=False) == {'a': ['a', '1'], 'q': ['q', '1']}


def test_a_tsvz_clear_cut_before_its_job_starts_leaves_memory_as_the_file(tmp_path, monkeypatch):
	# 5.14 emptied memory in the calling thread before it handed the file's clear to the writer thread: a Ctrl-C in the
	# wait left memory empty and the file full (104 of 218 steps of a .tsvz clear() on 3.14).
	p = str(tmp_path / 's.tsvz')
	t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60)
	t['a'] = ['a', '1']
	t['b'] = ['b', '2']
	t.commitAppendToFile()
	letGo = _the_writer_thread_held_off(t)
	_a_ctrl_c_in_this_threads_waits(monkeypatch)
	with pytest.raises(KeyboardInterrupt):
		t.clear()
	monkeypatch.undo()
	assert dict(t) == {'a': ['a', '1'], 'b': ['b', '2']}
	letGo()
	t.close()
	assert dict(t) == TSVZ.readTabularFile(p, verbose=False)


#: ARGV: TSVZ's directory, the file, N. A store with a row queued (no tick writes it), then the program's normal exit, with
#: a KeyboardInterrupt raised in _stopLiveStores before its stop of the stores begins: 3.12+ at its first instruction (a
#: PY_START event, where CPython takes a signal: RESUME), before 3.12 at its N-th line event.
_EXIT_CUT_AT_ITS_START = r"""
import sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, n = sys.argv[2], int(sys.argv[3])
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
t['a'] = ['a', '1']
t.commitAppendToFile()
t['q'] = ['q', '1']
target = TSVZ._stopLiveStores.__code__
fired = []
if hasattr(sys, 'monitoring'):
	def start(code, offset):
		if code is target and not fired:
			fired.append(offset)
			raise KeyboardInterrupt
	sys.monitoring.use_tool_id(3, 'exit')
	sys.monitoring.register_callback(3, sys.monitoring.events.PY_START, start)
	sys.monitoring.set_events(3, sys.monitoring.events.PY_START)
else:
	count = [0]
	def local(frame, event, arg):
		if event == 'line' and not fired:
			count[0] += 1
			if count[0] == n:
				fired.append(n)
				raise KeyboardInterrupt
		return local
	def started(frame, event, arg):
		return local if frame.f_code is target and not fired else None
	sys.settrace(started)
"""


@pytest.mark.parametrize('step', [1, 2, 3])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_first_ctrl_c_before_the_exits_stop_begins_still_writes_the_rows(tmp_path, ext, step):
	# A first Ctrl-C at the exit waits for the queued writes, and only a second abandons them; one that CPython takes
	# before the stop's try is set up skipped the whole stop (3.11+: its first instruction; 3.6: line steps 2 and 3, the
	# loop's and the inner try's set-up): the queued row was not written, unless the writer thread's tick wrote it first.
	if sys.version_info >= (3, 12) and step > 1:
		pytest.skip('3.12+: the PY_START step only')
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'exit.py'
	script.write_text(_EXIT_CUT_AT_ITS_START)
	# 60 s: the program ends in a second; only an exit that waits for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, str(step)], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False).get('q') == ['q', '1'], done.stderr


#: ARGV: TSVZ's directory, CASE, the file. A store with the row a, then fork() (CASE says how), the child's status
#: printed. Each child has 10 s (an alarm): a close or exit takes well under 0.1 s, and the failure is a wait for ever.
_FORKED = r"""
import multiprocessing, os, signal, sys, threading, time
sys.path.insert(0, sys.argv[1])
import TSVZ
case, p = sys.argv[2], sys.argv[3]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				rewrite_on_exit=case in ('file-rewrite', 'dirty', 'dirty-set'),
				rewrite_interval=0.05 if case == 'dirty-interval' else 0,  # (due at the child's exit: it waits 0.2 s)
				monitor_external_changes=not case.startswith('dirty'))
t['a'] = ['a', '1']
t.commitAppendToFile()

def forked(body):
	pid = os.fork()
	if pid == 0:
		signal.alarm(10)
		body()
		sys.exit(0)  # (the normal exit: atexit runs)
	return pid

def status(pid):
	_, code = os.waitpid(pid, 0)
	print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)

if case == 'exit':  # the child sets c and exits
	status(forked(lambda: t.__setitem__('c', ['c', '1'])))
elif case == 'close':  # ... closes, then exits
	status(forked(lambda: (t.__setitem__('c', ['c', '1']), t.close())))
elif case == 'queued':  # p1 queued in the parent at the fork; the child commits after the parent's newer p1
	t['p1'] = ['p1', 'old']
	go, wait = os.pipe()
	def body():
		os.read(go, 1)
		t['c'] = ['c', '1']
		t.commitAppendToFile()
	pid = forked(body)
	t['p1'] = ['p1', 'new']
	t.commitAppendToFile()
	os.write(wait, b'x')
	status(pid)
elif case in ('held', 'nohook'):  # a parent thread holds writeLock at the fork (a commit's write and fsync), 0.5 s
	held = threading.Event()
	def hold():
		with t.writeLock:
			held.set()
			time.sleep(0.5)  # (the child reaches its close milliseconds after the fork)
	threading.Thread(target=hold, daemon=True).start()  # (daemon: with no fork hook, the child's exit would join it)
	held.wait(10)
	if case == 'nohook':  # (3.6: a library replaced threading._after_fork without calling it; the child exits)
		threading._after_fork = lambda: None
		status(forked(lambda: t.__setitem__('c', ['c', '1'])))
	else:
		status(forked(lambda: (t.__setitem__('c', ['c', '1']), t.close())))
elif case.startswith('file'):  # the parent holds get_file_obj() across the fork, and waits for the child before it lets go
	f = t.get_file_obj('ab')
	def body():  # ('file-desynced': another process changed the file, and the parent's writer thread has not followed yet)
		t['c'] = ['c', '1']
		t.deSynced = case == 'file-desynced'
	status(forked(body))
	t.release_file_obj(f)
elif case == 'load':  # the parent's writer thread is in a reload() whose waiter a Ctrl-C took away (TSVZed._call) at the fork
	t._loadJob = [None, (), None, None, None, True]
	t._loadReader = object()
	def body():
		t.reload()  # (here, in the caller's thread: it must not stop for a load that is not its own)
		print('reloaded', sorted(t), flush=True)
	status(forked(body))
elif case in ('mp', 'mpclose'):  # multiprocessing's fork child ends by os._exit
	def body():
		t['c'] = ['c', '1']
		if case == 'mpclose':
			t.close()
	child = multiprocessing.get_context('fork').Process(target=body)
	child.start()
	child.join(10)
	print('child', child.exitcode, flush=True)
elif case in ('writing', 'writing-set'):  # the parent's writer thread is inside a rewrite's write at the fork
	for value in '01':
		t['b'] = ['b', value]
		t.commitAppendToFile()  # (b's first line is superseded: the rewrite takes it out, so the file is not what it was)
	inside, go = threading.Event(), threading.Event()
	write, parent = TSVZ._writeLines, os.getpid()
	def held(*args, **kwargs):  # (the parent's rewrite waits here, its write begun, until the child is forked)
		if os.getpid() == parent and not inside.is_set():
			inside.set()
			go.wait(10)
		return write(*args, **kwargs)
	TSVZ._writeLines = held
	threading.Thread(target=lambda: t.rewrite(force=True), daemon=True).start()
	inside.wait(10)
	ready, ended = os.pipe()
	def body():
		os.read(ready, 1)  # (the parent's rewrite is over, and its set of p2 and its delete of b are in the file)
		if case == 'writing-set':
			t['c'] = ['c', '1']
	pid = forked(body)
	go.set()
	t['p2'] = ['p2', '1']
	del t['b']
	t.commitAppendToFile()  # (behind the rewrite)
	os.write(ended, b'x')
	status(pid)
elif case == 'wait':  # a signal handler forks while this thread waits for the writer thread (_call), a job ahead of its own
	started, done = threading.Event(), threading.Event()
	threading.Thread(target=lambda: t._call(lambda: (started.set(), done.wait(10))), daemon=True).start()
	started.wait(10)
	waited, pids = TSVZ._waited, []
	def handled(flag, timeout):  # (the signal lands in the wait's first step; the child goes on from the handler into it)
		if not pids and threading.current_thread() is threading.main_thread():
			pids.append(os.fork())
			if pids[0] == 0:
				signal.alarm(10)
			else:
				done.set()
		return waited(flag, timeout)
	TSVZ._waited = handled
	t['b'] = ['b', '1']
	t.commitAppendToFile()  # (queued behind the job ahead: the fork lands in its wait)
	if pids[0] == 0:  # the child, its commit returned
		t['c'] = ['c', '1']
		t.close()
		os._exit(0)
	status(pids[0])
elif case.startswith('dirty'):  # monitoring off, the parent dirty at the fork; p2 set after it, the parent's store closed first
	t['a'] = ['a', '2']
	t.commitAppendToFile()  # (a's first line is superseded: dirty)
	ready, ended = os.pipe()
	def body():
		if case == 'dirty-set':
			t['c'] = ['c', '1']  # (a new key: nothing the child changed is in the file yet)
		os.read(ready, 1)  # (the parent's p2 is in the file, and its store closed: the child's exit writes last)
		if case == 'dirty-interval':
			time.sleep(0.2)  # (the file kept still for four times rewrite_interval: its rewrite is due at the exit)
	pid = forked(body)
	t['p2'] = ['p2', '1']
	t.close()
	os.write(ended, b'x')
	status(pid)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('case', ['exit', 'close', 'queued', 'held', 'file', 'file-rewrite', 'file-desynced', 'load', 'mp', 'mpclose', 'nohook',
								  'writing', 'writing-set', 'wait', 'dirty', 'dirty-set', 'dirty-interval'])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_forked_childs_store_drops_the_parents_queue_and_writes_its_own_rows(tmp_path, ext, case):
	# 5.14: a child that fork() made wrote nothing at its close or exit, and its commit wrote the rows its parent had
	# queued too, so they were written twice, and an older row could land after the parent's newer one. At the fork the
	# child's copy now drops the parent's queue and takes new locks (a parent thread may have held one); its close and
	# normal exit write what it set, but where its parent held the file through get_file_obj() (it may be waiting for the
	# child) or no fork hook ran: there it writes nothing, as 5.14 did, and says so. It does not rewrite or sync either, which
	# wait for the lock the parent holds: with rewrite_on_exit, or a store another process's change left to follow
	# (deSynced), 5.14 and 5.15's first build waited for ever there, as a child that sets a row (5.15 review). A child forked
	# while its parent's writer thread runs a load whose waiter a Ctrl-C took away does not inherit the stop (_loadJob): its
	# own reload() ran inline and raised _LoadStopped, which is meant never to leave the writer thread. A child forked while
	# its parent's writer thread was inside a rewrite took the parent's mark of a write under way (_damaged), and at its exit
	# wrote its fork-time memory over the parent's later rows: the parent's new row lost and its deleted row back, in the
	# file and then in the parent's memory (5.15 final review; 5.14's child waited for ever there). A child that a signal
	# handler forked while its thread waited for the writer thread never returned from that call: the job was gone with
	# the parent's (5.14's child ran it itself). A child of a store with monitoring off whose parent was dirty at the fork
	# (superseded lines in the file) made its rewrite at exit (rewrite_on_exit, a due rewrite_interval) without reading
	# the file: its fork-time memory over the parent's row set after the fork (5.15 re-review; 5.14 the same). From 5.16
	# a forked child follows the file whatever monitor_external_changes says.
	if case == 'nohook' and sys.version_info >= (3, 7):
		pytest.skip('3.6: the fork hook is a wrapper of threading._after_fork')
	if case in ('file-rewrite', 'writing', 'writing-set', 'dirty', 'dirty-set', 'dirty-interval') and ext == 'tsvz':
		pytest.skip('a .tsvz store is never rewritten (rewrite_on_exit and rewrite() are ignored)')
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, case, p], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	with open(p, 'rb') as f:
		lines = [line.split(b'\t')[0] for line in f.read().split(b'\n')]
	written = case in ('exit', 'close', 'queued', 'held', 'mpclose', 'writing-set', 'wait', 'dirty-set')
	assert ('c' in rows) == written and lines.count(b'c') == int(written), (rows, done.stderr)
	if case.startswith('dirty'):
		assert rows.get('p2') == ['p2', '1'] and rows['a'] == ['a', '2'], (rows, done.stderr)  # (the parent's after the fork)
	if case == 'queued':
		assert rows['p1'] == ['p1', 'new'] and lines.count(b'p1') == 2  # (the parent's two: the child dropped its copy)
	if case.startswith('writing'):
		assert 'p2' in rows and 'b' not in rows and 'a' in rows, (rows, done.stderr)  # (the parent's later set and delete)
	if case == 'wait':
		assert lines.count(b'b') == 1, (rows, done.stderr)  # (the parent's: the child dropped its copy)
	if case.startswith('file') or case == 'nohook':
		said = 'its parent held the file (get_file_obj) at the fork' if case.startswith('file') else 'no fork hook ran in it'
		assert done.stderr.count(said) == 1, done.stderr


#: ARGV: TSVZ's directory, the file, CASE, END. A one-column store with monitor_external_changes=False holding a and b,
#: then fork(): the child makes CASE's change (delete: del b; move: move_to_end a), the parent sets p2 and commits, and
#: the child then ends by END (exit: its normal exit; close: close(), then os._exit; commit: commitAppendToFile(), then
#: os._exit), its status printed; the parent closes last. Each child has 10 s (an alarm): it ends in well under a
#: second, and a failure here is a lost row, not a wait.
_FORKED_ONE_COLUMN = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, case, end = sys.argv[2], sys.argv[3], sys.argv[4]
t = TSVZ.TSVZed(p, header='id', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				monitor_external_changes=False)
t['a'] = ['a']
t['b'] = ['b']
t.commitAppendToFile()
acted, go = os.pipe(), os.pipe()
pid = os.fork()
if pid == 0:
	signal.alarm(10)
	if case == 'delete':
		del t['b']
	else:
		t.move_to_end('a')
	os.write(acted[1], b'x')
	os.read(go[0], 1)  # (the parent's p2 is in the file)
	if end == 'commit':
		t.commitAppendToFile()
		os._exit(0)
	if end == 'close':
		t.close()
		os._exit(0)
	sys.exit(0)  # (the normal exit: atexit runs)
os.read(acted[0], 1)
t['p2'] = ['p2']
t.commitAppendToFile()
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('end', ['exit', 'close', 'commit'])
@pytest.mark.parametrize('case', ['delete', 'move'])
@pytest.mark.parametrize('ext', ['tsv', 'tsv.gz'])
def test_a_forked_child_of_a_one_column_store_with_monitoring_off_keeps_its_parents_later_rows(tmp_path, ext, case, end):
	# A one-column delete or move is not a line: its commit rewrites the file. With monitor_external_changes=False that
	# rewrite did not read the file first, so a forked child that deleted or moved a key wrote its fork-time memory over
	# the rows its parent set after the fork. 5.14 lost them at the child's explicit commit only; 5.15's close and normal
	# exit, which write the child's rows, lost them too: the file ended with a alone. From 5.16 the child follows the file
	# whatever monitor_external_changes says (the parent, another process, writes it).
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_ONE_COLUMN)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, case, end], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	keys = list(TSVZ.readTabularFile(p, header='id', verbose=False))
	assert 'p2' in keys, (keys, done.stderr)  # (the parent's, after the fork)
	if case == 'delete':
		assert sorted(keys) == ['a', 'p2'], (keys, done.stderr)  # (the child's delete)
	else:
		assert sorted(keys) == ['a', 'b', 'p2'] and keys.index('a') > keys.index('b'), (keys, done.stderr)  # (its move)


#: ARGV: TSVZ's directory, the file, MON ('off' or 'on': monitor_external_changes). A two-column store holding a and b
#: (no rewrite option), then fork(): the parent sets a to 2 and commits, and the child then moves a to the end and ends by
#: its normal exit, its status printed; the parent closes last. The child has 10 s (an alarm) from the parent's go-ahead:
#: it ends in well under a second, and a failure here is a stale row, not a wait. (The alarm started at the fork until
#: 5.17, so a parent slow over its set, commit and fsync on a busy machine failed the test with no fault in the store.)
_FORKED_STALE_MOVE = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mon = sys.argv[2], sys.argv[3] == 'on'
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				monitor_external_changes=mon)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
go = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(go[1])  # (the parent's end: a parent that dies before its go-ahead ends this read, not leaves it waiting)
	os.read(go[0], 1)  # (the parent's a=2 is in the file)
	signal.alarm(10)
	t.move_to_end('a')
	sys.exit(0)  # (the normal exit: atexit runs, and writes the move)
t['a'] = ['a', '2']
t.commitAppendToFile()
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('mon', ['off', 'on'])
@pytest.mark.parametrize('ext', ['tsv', 'tsv.gz'])
def test_a_forked_child_that_moves_a_row_its_parent_changed_after_the_fork_keeps_the_parents_value(tmp_path, ext, mon):
	# A move writes the row again, with the value memory holds. A forked child whose store did not read the file (5.15, with
	# monitor_external_changes=False) held the row as it was at the fork and wrote that stale value after the parent's new
	# one: the file ended with a=1, the child's old copy, where 5.14 kept the parent's a=2 (5.16 final review). From 5.16 the
	# child follows the file first whatever the setting says; 'on' is the control, which 5.15 already kept.
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_STALE_MOVE)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, mon], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert list(rows) == ['b', 'a'] and rows['a'] == ['a', '2'], (list(rows.items()), done.stderr)  # (the move, the parent's value)


#: ARGV: TSVZ's directory, the file, MODE, WHO. A store holding a; this process holds get_file_obj(MODE) across a fork
#: and waits for its child before it lets go. WHO child (the control): the child sets d and ends by its normal exit. WHO
#: grand: the child holds nothing, forks a child of its own and waits for it; that grandchild sets d and ends by its
#: normal exit, and the child ends with its status (100 + the signal that ended it, or its exit code). Alarms: 10 s in the
#: grandchild and 20 s in the child, which outlives a grandchild that waits for ever to report it; each ends in well
#: under a second.
_FORKED_GRANDCHILD = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode, who = sys.argv[2], sys.argv[3], sys.argv[4]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t.commitAppendToFile()
f = t.get_file_obj(mode)
pid = os.fork()
if pid == 0:
	signal.alarm(20)
	if who == 'child':
		t['d'] = ['d', '1']
		sys.exit(0)  # (the normal exit: atexit runs)
	grand = os.fork()
	if grand == 0:
		signal.alarm(10)
		t['d'] = ['d', '1']
		sys.exit(0)
	_, code = os.waitpid(grand, 0)
	os._exit(100 + os.WTERMSIG(code) if os.WIFSIGNALED(code) else os.WEXITSTATUS(code))
_, code = os.waitpid(pid, 0)
t.release_file_obj(f)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('who', ['child', 'grand'])
@pytest.mark.parametrize('mode', ['ab', 'r+b'])
def test_a_forked_childs_own_child_writes_nothing_at_its_exit_where_an_ancestor_holds_the_file(tmp_path, mode, who):
	# A child forked while its parent holds get_file_obj() writes nothing at its close or exit, and says so: the parent may
	# be waiting for it (docs/limitations.md). Its own child did not learn of the hold: the fork hook copied only the direct
	# parent's (_parentHeldFile = _fileObjHeld), and the child's own hook had set its _fileObjHeld to False. So the
	# grandchild's exit wrote its row, waiting for the grandparent's file lock while the grandparent waited for the child
	# and the child for it: all three waited for ever (5.15 and 5.16; 5.14's children wrote nothing at their exit). From
	# 5.17 the hook keeps an ancestor's hold, and the warning names an ancestor. 'child' is the control.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_GRANDCHILD)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, mode, who], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	assert 'd' not in TSVZ.readTabularFile(p, header='id\tv', verbose=False), done.stderr
	said = ('its parent held the file (get_file_obj) at the fork' if who == 'child' else
			'an ancestor held the file (get_file_obj) at an earlier fork')
	assert done.stderr.count(said) == 1, done.stderr


#: ARGV: TSVZ's directory, the file, WHO. A store holding a; this process holds get_file_obj('ab') across a fork, then lets
#: go of it and does not wait while it holds it (it says so by a pipe, and waits for its child after). WHO child (the
#: control): the child sets d and ends by its normal exit. WHO grand: the child forks a child of its own once the file is
#: let go of; that grandchild sets d and ends by its normal exit, and the child ends with its status (100 + the signal that
#: ended it, or its exit code). Alarms: 10 s in the grandchild and 20 s in the child, both from the parent's go-ahead; each
#: ends in well under a second.
_FORKED_GRANDCHILD_AFTER_RELEASE = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, who = sys.argv[2], sys.argv[3]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t.commitAppendToFile()
f = t.get_file_obj('ab')
go = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(go[1])
	os.read(go[0], 1)  # (the parent let go of the file)
	signal.alarm(20)
	if who == 'child':
		t['d'] = ['d', '1']
		sys.exit(0)  # (the normal exit: atexit runs)
	grand = os.fork()
	if grand == 0:
		signal.alarm(10)
		t['d'] = ['d', '1']
		sys.exit(0)
	_, code = os.waitpid(grand, 0)
	os._exit(100 + os.WTERMSIG(code) if os.WIFSIGNALED(code) else os.WEXITSTATUS(code))
t.release_file_obj(f)
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('who', ['child', 'grand'])
def test_a_forked_childs_own_child_writes_nothing_at_its_exit_even_once_the_ancestor_let_go_of_the_file(tmp_path, who):
	# docs/limitations.md, the known limitation about a child forked while its parent held get_file_obj(), widened 2026-11-11
	# (the user's pick "Approve the widening (Recommended)", both halves). A direct child writes nothing at its close or exit
	# even when both have let go of the file since. From 5.17 a grandchild does too, where its ancestor let go of the file
	# long before: it cannot tell whether the ancestor still holds the file and waits for it (the test above: all three
	# waited for ever in 5.15 and 5.16), so it takes the hold at the earlier fork for a hold. 5.16's grandchild wrote its row
	# here. 'child' is the control, as above.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_GRANDCHILD_AFTER_RELEASE)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, who], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	assert list(TSVZ.readTabularFile(p, header='id\tv', verbose=False)) == ['a'], done.stderr
	said = ('its parent held the file (get_file_obj) at the fork' if who == 'child' else
			'an ancestor held the file (get_file_obj) at an earlier fork')
	assert done.stderr.count(said) == 1, done.stderr


#: ARGV: TSVZ's directory, the file, AGAIN ('again': the child sets rewrite_on_exit again; else 'as-forked'). A store with
#: rewrite_on_exit, rewrite_interval and monitoring off, holding a twice (a superseded line) and b; then fork(): the child
#: prints its three settings, sets c and ends by its normal exit; the parent prints its own once the child ended, and
#: ends by os._exit (its own rewrite at exit would hide what the child's exit wrote). The child has 10 s (an alarm): it
#: ends in well under a second.
_FORKED_SETTINGS = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, again = sys.argv[2], sys.argv[3] == 'again'
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				rewrite_on_exit=True, rewrite_interval=3600, monitor_external_changes=False)
for value in '12':
	t['a'] = ['a', value]
	t.commitAppendToFile()
t['b'] = ['b', '1']
t.commitAppendToFile()
pid = os.fork()
if pid == 0:
	signal.alarm(10)
	print('child', t.rewrite_on_exit, t.rewrite_interval, t.monitor_external_changes, flush=True)
	if again:
		t.rewrite_on_exit = True
	t['c'] = ['c', '1']
	sys.exit(0)  # (the normal exit: atexit runs)
_, code = os.waitpid(pid, 0)
print('parent', t.rewrite_on_exit, t.rewrite_interval, t.monitor_external_changes,
	  os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('again', ['as-forked', 'again'])
def test_a_forked_child_takes_none_of_its_parents_single_writer_settings(tmp_path, again):
	# The parent writes the file too, so a forked child takes none of the settings that assume one writer: it follows the
	# file (monitor_external_changes reads True there, 5.16) and does not rewrite it on its own (rewrite_on_exit False,
	# rewrite_interval 0, 5.17). The parent keeps what it was given. So the child's exit only appends: the superseded line of
	# a stays, until a rewrite by anyone; a child that sets rewrite_on_exit again compacts the file at its exit, as before.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_SETTINGS)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, again], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0, done.stdout + done.stderr
	assert 'child False 0 True\n' in done.stdout and 'parent True 3600 False 0\n' in done.stdout, done.stdout + done.stderr
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == {'a': ['a', '2'], 'b': ['b', '1'], 'c': ['c', '1']}
	compacted = b'id\tv\na\t2\nb\t1\nc\t1\n'
	assert (_bytes(p) == compacted) == (again == 'again'), _bytes(p)


#: ARGV: TSVZ's directory, the file (.tsv or .tsv.gz), END, PARENT, AGAIN. A store whose rewrite fails part way (an ENOSPC
#: injected into its write, in this process only) leaves the file damaged and memory the only good copy; then fork(). The
#: child, AGAIN 'again' having set rewrite_on_exit again, sets c2, commits and ends by END (close: close(), then os._exit;
#: exit: its normal exit; roe-exit: the same with rewrite_on_exit, given to the parent's store). PARENT 'closes': the parent
#: sets p2 and commits (merged after the damage) before the child goes on, and closes once it ended, and its rewrite gets
#: through; 'exits': it sets nothing and ends by os._exit, as a daemon's does, and mends nothing. Printed: the damage the
#: parent's rewrite left, and whether what the parent and the child have committed since is appended after it. The child
#: has 10 s (an alarm) from the parent's go-ahead: it ends in well under a second.
_FORKED_DAMAGED_PARENT = r"""
import io, os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, end, parent_ends, again = sys.argv[2:6]
if not p.endswith('.gz'):
	with open(p, 'w') as f:
		f.write('id\tv\n')
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				rewrite_on_exit=end == 'roe-exit')
for value in '01':
	for k in 'abcdefgh':
		t[k] = [k, value * 30]
	t.commitAppendToFile()
t.move_to_end('a')
t.commitAppendToFile()
real, parent, failing = TSVZ._writeLines, os.getpid(), [True]
def cut(file, header, lines, *args, **kwargs):  # (a third of the rewrite written, then the disk is full)
	if failing[0] and os.getpid() == parent:
		buf = io.BytesIO()
		real(buf, header, lines, *args, **kwargs)
		file.write(buf.getvalue()[:len(buf.getvalue()) // 3])
		file.flush()
		raise OSError(28, 'No space left on device (injected)')
	return real(file, header, lines, *args, **kwargs)
TSVZ._writeLines = cut
TSVZ._FAILURE_RETRY_FIRST = 3600  # (the parent's writer thread retries the failed rewrite after 0.1 s, and on a busy host mends the file before the child appends)
t.rewrite(force=True)
failing[0] = False
with open(p, 'rb') as f:
	damage = f.read()
print('damaged', t._damaged, flush=True)
go = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(go[1])
	os.read(go[0], 1)  # (the parent's p2 is in the file)
	signal.alarm(10)
	if again == 'again':
		t.rewrite_on_exit = True
	t['c2'] = ['c2', '2']
	t.commitAppendToFile()
	if end == 'close':
		t.close()
		os._exit(0)
	sys.exit(0)  # (the normal exit: atexit runs)
if parent_ends == 'closes':
	t['p2'] = ['p2', '2']
	t.commitAppendToFile()
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
with open(p, 'rb') as f:
	now = f.read()
print('appended', now.startswith(damage) and len(now) > len(damage), flush=True)
if parent_ends == 'exits':
	os._exit(0)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('ext', ['tsv', 'tsv.gz'])
@pytest.mark.parametrize('end', ['close', 'exit', 'roe-exit'])
def test_a_forked_childs_row_survives_its_parents_failed_rewrite(tmp_path, end, ext):
	# A rewrite that fails part way leaves the file damaged and memory the only good copy, until a rewrite gets through
	# (the merge rule: what another writer appends after the bytes the damage left is merged, anything else overwritten).
	# A child forked then took its parent's failed rewrite to try again, and its rewrite_on_exit: its close or exit made
	# the file again from its memory, and the parent's next rewrite took that for a change it could not merge and wrote
	# over it, so the child's row was lost (5.14 to 5.16; the 5.15 re-review). From 5.17 the child takes none of its
	# parent's duties to the file: its close and exit only append, and the parent's merge rule takes the row in. So the
	# store that did not fork still appends after the damage, and the child's rows land there too ('appended'), for a
	# compressed file as for a plain one.
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_DAMAGED_PARENT)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, end, 'closes', 'as-forked'], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'damaged True' in done.stdout and 'child 0' in done.stdout, done.stdout + done.stderr
	assert 'appended True' in done.stdout, done.stdout + done.stderr
	want = dict((k, [k, '1' * 30]) for k in 'abcdefgh')
	want.update(p2=['p2', '2'], c2=['c2', '2'])
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == want, done.stderr


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('again', ['as-forked', 'again'])
@pytest.mark.parametrize('end', ['close', 'exit'])
def test_a_forked_child_does_not_mend_a_compressed_file_its_parent_failed_to_rewrite_unless_it_sets_rewrite_on_exit_again(
		tmp_path, end, again):
	# docs/limitations.md, known limitation approved 2026-11-11 ("After a parent's failed rewrite, a forked child no longer
	# mends the file"): the child's close and exit only append, so where the parent ends without a rewrite getting through (a
	# daemon's os._exit, a kill), a compressed file stays damaged and every read stops at it, the child's row included. 5.16's
	# child made the file again from its memory at its close or exit. A child that sets rewrite_on_exit again does that now
	# too (the workaround the README gives, as for compaction); so does one that opens the store after the fork. This pins
	# the limitation: a change that ends it fails here, and the entry changes with it.
	p = str(tmp_path / 's.tsv.gz')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_DAMAGED_PARENT)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, end, 'exits', again], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'damaged True' in done.stdout and 'child 0' in done.stdout, done.stdout + done.stderr
	# (the child as forked appended c2 after the damage; one that rewrote left no damage for it to be after)
	assert ('appended True' in done.stdout) == (again == 'as-forked'), done.stdout + done.stderr
	want = dict((k, [k, '1' * 30]) for k in 'abcdefgh')
	want.update(c2=['c2', '2'])
	with contextlib.redirect_stderr(io.StringIO()):
		rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	if again == 'again':
		assert rows == want, (list(rows), done.stderr)
	else:
		assert not any(rows.get(k) == v for k, v in want.items()), (list(rows), done.stderr)


#: ARGV: TSVZ's directory, the file (.tsv.gz). A store of 2,000 rows, then fork(): once the parent has set p2 and committed,
#: the child sets and commits 50 rows one at a time, counting the bytes each commit looks at for damage (_decodeMembers);
#: then another writer (a plain append, as a tool that is not TSVZ) leaves damage after them, and the child sets and
#: commits d and ends by its normal exit. Printed: the bytes the first commit looked at, and those the 49 after it did.
#: The child has 60 s (an alarm) from the parent's go-ahead: it takes about a second.
_FORKED_GZ_COMMITS = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p = sys.argv[2]
TSVZ.appendLinesTabularFile(p, [['k%04d' % i, 'v%d' % i] for i in range(2000)], header='id\tv', createIfNotExist=True,
							verbose=False)
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
go = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(go[1])
	os.read(go[0], 1)  # (the parent's p2 is in the file)
	signal.alarm(60)
	looked = []
	decode = TSVZ._decodeMembers
	def counted(codec, data):
		looked[-1] += len(data)
		return decode(codec, data)
	TSVZ._decodeMembers = counted
	for i in range(50):
		looked.append(0)
		t['c%d' % i] = ['c%d' % i, 'x']
		t.commitAppendToFile()
	print('looked', looked[0], sum(looked[1:]), flush=True)
	with open(p, 'ab') as f:
		f.write(b'\x00\x01 these bytes do not decode \xff\xfe' * 4)
	t['d'] = ['d', 'x']
	t.commitAppendToFile()  # (it finds the damage, and makes the file again from memory)
	sys.exit(0)  # (the normal exit: atexit runs)
t['p2'] = ['p2', '1']
t.commitAppendToFile()
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
def test_a_forked_childs_commits_to_a_compressed_file_look_only_at_what_is_new(tmp_path):
	# A commit to a compressed file that another process changed looks at what that process appended for damage (every read
	# stops at it, so rows appended after it would be read by no one). It looked from the bytes the store last read or
	# wrote, and a forked child has no tick to read the change and move that mark: each commit looked at the parent's
	# member and at every member the child had appended since, so each cost more than the one before (5.16: 0.76 ms, then
	# 5.02 ms by the 4,000th, on a 2,000-row .tsv.gz). From 5.17 the mark moves past what a commit looked at and wrote: the
	# first commit looks at the parent's member, the next ones at nothing (the file kept still), and damage another writer
	# leaves after them is still found (the file made again from memory: every row readable).
	p = str(tmp_path / 's.tsv.gz')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_GZ_COMMITS)
	# 60 s for the child, 120 s here: the run takes a few seconds; only a wait for ever takes this long, on a machine the
	# suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=120)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	first, rest = [int(n) for n in done.stdout.split('looked ')[1].split()[:2]]
	assert 0 < first < 200 and rest == 0, done.stdout  # (the parent's member, of about 30 bytes; then nothing)
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert len(rows) == 2052 and rows['p2'] == ['p2', '1'] and rows['c49'] == ['c49', 'x'] and rows['d'] == ['d', 'x'], len(rows)


#: ARGV: TSVZ's directory, the file (.tsv or .tsvz), WHERE, AT, HANDLER. A store holding a and b; WHERE child: a forked
#: child's store, the parent waiting for it; closed: the store after close(), no fork. The main thread sets c and
#: commits; a signal (SIGUSR1) lands inside that commit, AT lock (.tsv: just after it takes the file's append lock,
#: writeLock held, nothing written yet), fsync (.tsv: after its write) or write (.tsvz: after its append to the active
#: part, under writeLock), and its handler uses the same store. HANDLER: commit (after a set of h), reload, move
#: (move_to_end('a')), moved (the same, after another writer changed a: the move follows the file first), clear, rewrite
#: (rewrite(force=True)) or set (of h). Printed once the commit returns: whether the signal landed, and memory's keys in
#: order; then the store commits what the handler queued, and the test reads the file. 10 s (an alarm): the commit takes
#: milliseconds, and a wait for ever is what fails.
_HANDLER_IN_OWN_WRITE = r"""
import json, os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, where, at, handler = sys.argv[2:6]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
def handle(sig, frame):
	if handler == 'commit':
		t['h'] = ['h', '1']
		t.commitAppendToFile()
	elif handler == 'reload':
		t.reload()
	elif handler in ('move', 'moved'):
		t.move_to_end('a')
	elif handler == 'clear':
		t.clear()
	elif handler == 'rewrite':
		t.rewrite(force=True)
	else:
		t['h'] = ['h', '1']
def work():
	signal.alarm(10)
	signal.signal(signal.SIGUSR1, handle)
	fired, main = [], threading.get_ident()
	name = {'fsync': '_fsync', 'lock': '_lockFile', 'write': '_specAppendPayload'}[at]
	real = getattr(TSVZ, name)
	def hook(*args, **kwargs):
		done = real(*args, **kwargs)
		if not fired and threading.get_ident() == main and (at != 'lock' or kwargs.get('mode') == TSVZ._APPEND):
			fired.append(1)
			os.kill(os.getpid(), signal.SIGUSR1)  # (the handler runs here, in the commit)
		return done
	setattr(TSVZ, name, hook)
	if handler == 'moved':
		with open(p, 'ab') as f:
			f.write(b'a\t2\n')  # (another writer's change of a, which the store has not read)
	t['c'] = ['c', '1']
	t.commitAppendToFile()
	setattr(TSVZ, name, real)
	print(json.dumps([bool(fired), list(t), t.get('a')]), flush=True)
	t.commitAppendToFile()
if where == 'closed':
	t.close()
	work()
	os._exit(0)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGUSR1')
@pytest.mark.parametrize('handler', ['commit', 'reload', 'move', 'moved', 'clear', 'rewrite', 'set'])
@pytest.mark.parametrize('ext, at', [('tsv', 'lock'), ('tsv', 'fsync'), ('tsvz', 'write')])
@pytest.mark.parametrize('where', ['child', 'closed'])
def test_a_forked_childs_or_closed_stores_signal_handler_inside_its_own_write_runs_after_it(tmp_path, where, ext, at, handler):
	# A store with no writer thread (a forked child's, or one after close()) writes in the thread that asks, under writeLock.
	# A signal handler that lands inside such a write and uses the same store took writeLock again on the same thread, and
	# waited for ever: a commit, reload(), clear() or rewrite() wherever it landed, and a move_to_end() that follows the
	# file first (once the write's bytes are in, or after another writer's change). 5.14 to 5.16 alike (docs/limitations.md
	# had them as a known limitation and a deferral). From 5.17 such a call is put off until the write it landed in ends,
	# and made then (a move with its follow, so another writer's change of the row is kept); a set returns at once, as
	# before. Memory and the file then agree. (.tsvz: a commit, reload() or clear(); its move_to_end() only reorders memory,
	# and rewrite() is ignored.)
	if ext == 'tsvz' and handler in ('move', 'moved', 'rewrite'):
		pytest.skip('a .tsvz store neither follows the file for a move nor rewrites')
	p = str(tmp_path / ('s.' + ext))
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_IN_OWN_WRITE)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, where, at, handler], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and (where == 'closed' or 'child 0' in done.stdout), done.stdout + done.stderr
	fired, memory, a = json.loads([line for line in done.stdout.split('\n') if line.startswith('[')][0])  # (TSVZ prints 'Created' first)
	want = {'commit': ['a', 'b', 'c', 'h'], 'reload': ['a', 'b', 'c'], 'move': ['b', 'c', 'a'], 'moved': ['b', 'c', 'a'],
			'clear': [], 'rewrite': ['a', 'b', 'c'], 'set': ['a', 'b', 'c', 'h']}[handler]
	assert fired and memory == want, done.stdout + done.stderr
	if handler == 'moved':
		assert a == ['a', '2'], done.stdout  # (the move followed the other writer's change first)
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert list(rows) == want and (handler != 'moved' or rows['a'] == ['a', '2']), (list(rows.items()), done.stderr)
	assert 'Failed' not in done.stderr, done.stderr


def test_a_second_signal_handler_inside_letgo_lets_the_first_one_go_on():
	# _RLock.letGo() lets go of what this thread holds, as long as it holds it. A second signal handler that uses the store,
	# landing between its test of the hold and its release, let go of the hold itself, and the first handler's release then
	# raised RuntimeError ("cannot release un-acquired lock") out of its commit, set or other use of the store (5.14 to 5.16;
	# the suite's real-signal test met it once under load, its 2 ms timer firing again inside a handler's commit). A release
	# that finds no hold is ignored now, as a section's exit ignores one.
	class Landed(TSVZ._SectionLock):
		second = []

		def _is_owned(self):
			owned = TSVZ._SectionLock._is_owned(self)
			if owned and not Landed.second:
				Landed.second.append(1)
				self.letGo()  # (the second handler's let-go, between the first one's test and its release)
			return owned
	lock = Landed()
	lock.acquire()
	lock.letGo()
	assert Landed.second and not lock._is_owned()


#: ARGV: TSVZ's directory, the file, WHERE, CASE. A store holding a and b; WHERE child: a forked child's store, the parent
#: waiting for it; closed: the store after close(), no fork. The main thread sets c and commits; a signal (SIGUSR1) lands
#: inside that commit, just after its fsync (c written, writeLock held), and its handler does CASE. fork: forks (os.fork(),
#: as multiprocessing's fork start method does) a process that sets g, commits and ends by os._exit, as those children do;
#: os-exit, sys-exit: set h, commit, print that it ends the process, and end it by os._exit(0) or sys.exit(0). Printed by
#: the worker once the commit returns (not after os-exit): the processes the handler forked, waited for. The workers have
#: 10 s (an alarm): they end in well under a second.
_HANDLER_FORKS_OR_ENDS = r"""
import os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, where, case = sys.argv[2:5]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
kids = []
def handle(sig, frame):
	if case == 'fork':
		pid = os.fork()
		if pid == 0:
			signal.alarm(10)
			t['g'] = ['g', '1']
			t.commitAppendToFile()
			os._exit(0)
		kids.append(pid)
	else:
		t['h'] = ['h', '1']
		t.commitAppendToFile()
		print('handler ends the process', flush=True)
		(os._exit if case == 'os-exit' else sys.exit)(0)
def work():
	signal.alarm(10)
	signal.signal(signal.SIGUSR1, handle)
	fired, main = [], threading.get_ident()
	real = TSVZ._fsync
	def hook(*args, **kwargs):
		done = real(*args, **kwargs)
		if not fired and threading.get_ident() == main:
			fired.append(1)
			os.kill(os.getpid(), signal.SIGUSR1)  # (the handler runs here, in the commit)
		return done
	TSVZ._fsync = hook
	t['c'] = ['c', '1']
	t.commitAppendToFile()
	TSVZ._fsync = real
	for pid in kids:
		_, code = os.waitpid(pid, 0)
		print('forked', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
if where == 'closed':
	t.close()
	work()
	os._exit(0)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGUSR1')
def test_a_process_a_signal_handler_forks_inside_a_forked_childs_own_write_commits_what_it_sets(tmp_path):
	# A process forked inside a store's own job inherits the stack, with the frame where the job runs (_runJob), and a call
	# put off there waits in a line that only that job drains. The new process took its commit for a handler's, put it off
	# in its parent's line and wrote nothing: it set a row, committed and ended by os._exit, as multiprocessing's children
	# do, and the row was lost without a word (the 5.17 build the final review looked at; 5.16 wrote it, the fork hook having given the new
	# process fresh locks). The frame keeps the store's fork mark from when its job began, and the new process's hook has
	# given its store another. (A closed store has no hook: docs/limitations.md.)
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_FORKS_OR_ENDS)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, 'child', 'fork'], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout and 'forked 0' in done.stdout, done.stdout + done.stderr
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert list(rows) == ['a', 'b', 'c', 'g'], (list(rows), done.stderr)


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGUSR1')
@pytest.mark.parametrize('end', ['os-exit', 'sys-exit'])
@pytest.mark.parametrize('where', ['child', 'closed'])
def test_a_signal_handler_that_ends_the_process_inside_a_stores_own_write_keeps_its_commit_only_by_sys_exit(tmp_path, where, end):
	# docs/limitations.md, known limitation approved 2026-11-11: a call a handler makes inside a store's own write is made
	# when that write ends. A handler that sets a row, commits and ends the process by os._exit never lets the write end, so
	# the commit is lost, where 5.16 waited for ever at it. By sys.exit the exception unwinds through the write, which makes
	# the calls put off first. The row c, written before the signal landed, is in the file in both.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_FORKS_OR_ENDS)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, where, end], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and (where == 'closed' or 'child 0' in done.stdout), done.stdout + done.stderr
	assert 'handler ends the process' in done.stdout, done.stdout + done.stderr  # (it ran: c is in the file either way)
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert list(rows) == ['a', 'b', 'c'] + (['h'] if end == 'sys-exit' else []), (list(rows), done.stderr)


#: ARGV: TSVZ's directory, the file, WHERE, THREAD. A store with no writer thread (WHERE child: a forked child's; closed:
#: after close()), holding a and b; another writer has changed a to 2 in the file (a plain append the store has not read).
#: The main thread sets c and commits; a signal (SIGUSR1) lands inside that commit, just after its fsync (c written,
#: writeLock held), and its handler calls move_to_end('a'), which has to follow the change first: it is put off. THREAD
#: yes: a second thread calls commitAppendToFile() then, and the main thread's write is held until that thread waits for
#: writeLock (its own commit's write, or a follow that a call of the main thread's it took would make); that thread's
#: waits for the main thread's whole commit to end, put-off calls included. THREAD no: the control. Printed: a's row in
#: memory once both have ended, and whether the second thread waited for writeLock and is still alive. 10 s (an alarm): the
#: run takes a second.
_HANDLER_MOVE_AND_ANOTHER_THREAD = r"""
import os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, where, second = sys.argv[2], sys.argv[3], sys.argv[4] == 'yes'
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
class Lock(object):
	'''writeLock, as the second thread finds it: it tells when that thread is about to wait for the lock, and holds it
	back until the main thread's commit (with what was put off in it) has returned.'''
	def __init__(self, lock, main, waiting, over):
		self.lock, self.main, self.waiting, self.over = lock, main, waiting, over
	def acquire(self, *args, **kwargs):
		if threading.get_ident() != self.main:
			self.waiting.set()
			self.over.wait(5)
		return self.lock.acquire(*args, **kwargs)
	def release(self):
		return self.lock.release()
	def locked(self):
		return self.lock.locked()
	def __enter__(self):
		self.acquire()
		return self
	def __exit__(self, *args):
		self.release()
def work():
	signal.alarm(10)
	signal.signal(signal.SIGUSR1, lambda sig, frame: t.move_to_end('a'))
	main, waiting, over = threading.get_ident(), threading.Event(), threading.Event()
	t.writeLock = Lock(t.writeLock, main, waiting, over)
	other = threading.Thread(target=t.commitAppendToFile, daemon=True)
	fired = []
	real = TSVZ._fsync
	def hook(*args, **kwargs):
		done = real(*args, **kwargs)
		if not fired and threading.get_ident() == main:
			fired.append(1)
			os.kill(os.getpid(), signal.SIGUSR1)  # (the handler's move is put off here, in the commit)
			if second:
				other.start()
				waiting.wait(5)
		return done
	TSVZ._fsync = hook
	with open(p, 'ab') as f:
		f.write(b'a\t2\n')
	t['c'] = ['c', '1']
	t.commitAppendToFile()
	TSVZ._fsync = real
	over.set()
	if second:
		other.join(5)
	t.commitAppendToFile()
	print('a', t.get('a'), flush=True)
	print('second', waiting.is_set(), other.is_alive(), flush=True)  # (it waited for writeLock; it ended)
if where == 'closed':
	t.close()
	work()
	os._exit(0)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGUSR1')
@pytest.mark.parametrize('second', ['alone', 'second thread'])
@pytest.mark.parametrize('where', ['child', 'closed'])
def test_another_threads_commit_does_not_make_the_calls_a_handler_put_off_in_this_threads_write(tmp_path, where, second):
	# The calls a handler put off inside a store's own write (a move's follow, then the move) were kept on the store, so a
	# second thread's call took them first and made them ahead of the rest of the write they were put off in: its commit
	# took the check and the follow's rewrite, waited for writeLock there, and the main thread's write then made the move
	# before the follow. The move took a from memory, a=1, over another writer's a=2 (the 5.17 final review's second
	# opinion, probe l2.py: 20 of 20 runs). The calls are the frame's of the job they were put off in now, so only its
	# thread makes them, in order: a stays 2. (The probe's interleaving is forced: the second thread waits for writeLock, and
	# is let through once the main thread's commit has returned.)
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_MOVE_AND_ANOTHER_THREAD)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, where, 'yes' if second != 'alone' else 'no'],
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and (where == 'closed' or 'child 0' in done.stdout), done.stdout + done.stderr
	assert "a ['a', '2']\n" in done.stdout, done.stdout + done.stderr
	# (the interleaving was forced: the second thread reached writeLock while the main thread's commit was inside its write,
	# and has ended; without it the second-thread case would pass without testing anything)
	assert 'second %s False\n' % (second != 'alone') in done.stdout, done.stdout + done.stderr
	rows = TSVZ.readTabularFile(p, header='id\tv', verbose=False)
	assert list(rows) == ['b', 'c', 'a'] and rows['a'] == ['a', '2'], (list(rows.items()), done.stderr)


def _closed_store(tmp_path):
	t = TSVZ.TSVZed(str(tmp_path / 's.tsv'), header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)
	t.close()
	return t


def test_a_call_put_off_inside_a_stores_own_job_that_fails_is_reported_and_the_calls_after_it_are_made(tmp_path, capsys):
	# The calls a handler puts off run when the job ends, as jobs of their own. Their callers have gone on, so a failure is
	# reported, not raised, and the rest still run (a call put off inside one joins the line).
	t = _closed_store(tmp_path)
	made = []

	def boom():
		raise ValueError('put off and failed')

	def later():
		made.append('later')
		t._call(made.append, 'inside later')  # (put off inside a call made from the line: it joins the line)

	def job():
		# (put off: each returns the store, and nothing has run)
		assert t._call(boom) is t and t._call(later) is t and t._call(made.append, 'third') is t and made == []
		return 'job'

	assert t._call(job) == 'job'
	# (the call put off inside `later` comes after the third, which was put off before it; run at once it would come first)
	assert made == ['later', 'third', 'inside later']
	out = capsys.readouterr().out
	assert 'Failed at boom() for' in out and 'ValueError(' in out and 'put off and failed' in out, out
	assert t._call(made.append, 'next') is None and made[-1] == 'next'  # (nothing left on the store: a call runs at once)


def test_a_ctrl_c_in_a_call_put_off_inside_a_stores_own_job_drops_the_calls_it_did_not_reach(tmp_path):
	# A KeyboardInterrupt goes up from the calls made when the job ends, and the calls it did not reach are dropped, as a
	# running store's _call takes back a job it has not begun. (The 5.17 build the final review looked at kept them on the store for the next call.)
	t = _closed_store(tmp_path)
	made = []

	def interrupted():
		raise KeyboardInterrupt

	def job():
		t._call(made.append, 'first')
		t._call(interrupted)
		t._call(made.append, 'not reached')

	with pytest.raises(KeyboardInterrupt):
		t._call(job)
	assert made == ['first']
	t._call(made.append, 'next')
	t.close()
	assert made == ['first', 'next']


def test_a_call_that_lands_as_a_stores_job_frame_ends_is_made(tmp_path):
	# A signal handler can land at any bytecode, the last ones of a job's frame included. A call put off there must find a
	# line that is still to be made: the line is drained once the frame has gone (_runHere), not by the frame's own last
	# look at it, after which the call would have been lost.
	t = _closed_store(tmp_path)
	made = []
	code = TSVZ.TSVZed._runJob.__code__
	landed = []

	def land(frame, event, arg):  # (a profile function: it runs as the job's frame returns, which is still on the stack)
		if event == 'return' and frame.f_code is code and not landed:
			put_off = t._call(made.append, 'landed') is t  # (put off: it returns the store and has not run)
			landed.append((put_off, list(made)))

	sys.setprofile(land)
	try:
		t._call(made.append, 'job')
	finally:
		sys.setprofile(None)
	assert landed == [(True, ['job'])] and made == ['job', 'landed']


#: ARGV: TSVZ's directory, the file, WHERE, CALL. A store with no writer thread (WHERE closed: after close(); child: a forked
#: child's), holding a and b. The main thread sets c and commits. As that commit's job begins (before it takes writeLock), a
#: signal handler's call lands, as a handler's can: CALL (commit: sets h1 and commits; clear: clear(); rewrite:
#: rewrite(force=True)), which is put off until the job ends. Then a Ctrl-C lands just after the commit's _openLocked() has
#: returned the locked file (simulated: a KeyboardInterrupt raised right after it returns, so that the traceback holds the
#: open file, as it does when a real one lands there). Printed, as JSON: how the commit ended ('KeyboardInterrupt', as a
#: Ctrl-C ends it; 'hung' when it did not return in 10 s, an alarm), whether the Ctrl-C was raised, the keys in memory, and
#: the file's rows after one more commit. The run takes well under a second.
_CTRL_C_AFTER_A_HANDLERS_CALL = r"""
import json, os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, where, call = sys.argv[2:5]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
def work():
	signal.signal(signal.SIGALRM, alarm)
	main = threading.get_ident()
	state = {'handler': False, 'ki': False}
	realCommit, realOpen = TSVZ.TSVZed._commit, TSVZ.TSVZed._openLocked
	def commit(self):
		if not state['handler'] and threading.get_ident() == main:
			state['handler'] = True  # (the handler's call: the job is under way, so it is put off)
			if call == 'commit':
				self['h1'] = ['h1', '1']
				self.commitAppendToFile()
			elif call == 'clear':
				self.clear()
			else:
				self.rewrite(force=True)
		return realCommit(self)
	def openLocked(self, *args, **kwargs):
		f = realOpen(self, *args, **kwargs)
		if state['handler'] and not state['ki'] and threading.get_ident() == main:
			state['ki'] = True
			raise KeyboardInterrupt  # (the Ctrl-C: the file is locked, and the traceback holds it)
		return f
	TSVZ.TSVZed._commit, TSVZ.TSVZed._openLocked = commit, openLocked
	t['c'] = ['c', '1']
	signal.alarm(10)
	try:
		t.commitAppendToFile()
		out = 'returned'
	except KeyboardInterrupt:
		out = 'KeyboardInterrupt'
	except Hung:
		out = 'hung'
	signal.alarm(0)
	TSVZ.TSVZed._commit, TSVZ.TSVZed._openLocked = realCommit, realOpen
	signal.alarm(10)
	try:
		t.commitAppendToFile()
	except Hung:
		out += ' and the next commit hung'
	signal.alarm(0)
	with open(p) as f:
		rows = [line.split('\t')[0] for line in f.read().split('\n')[1:] if line]
	print(json.dumps([out, state['ki'], list(t), rows]), flush=True)
if where == 'closed':
	t.close()
	work()
	os._exit(0)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGALRM')
@pytest.mark.parametrize('call', ['commit', 'clear', 'rewrite'])
@pytest.mark.parametrize('where', ['child', 'closed'])
def test_a_ctrl_c_that_cuts_a_write_after_a_handler_put_off_a_call_is_not_met_with_that_call(tmp_path, where, call):
	# A store with no writer thread (a forked child's, or one after close()) puts off a signal handler's call inside its own
	# write and makes it as the write ends. A Ctrl-C that cut the write just after it took the file lock ended it with the
	# traceback still holding the locked file, so the put-off commit, clear() or rewrite(force=True), made while the
	# KeyboardInterrupt went up, waited for ever for that lock, and the Ctrl-C never reached the program (5.17 build; 5.16 made
	# the handler's call at once, and the Ctrl-C raised KeyboardInterrupt). A Ctrl-C that ends the write drops what it put
	# off now, as a running store's _call takes back a job it has not begun: the rows of a put-off commit stay queued, and the
	# next commit writes them.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'handler.py'
	script.write_text(_CTRL_C_AFTER_A_HANDLERS_CALL)
	# 60 s: the run takes a second; only a wait for ever takes this long (the script's alarms end it sooner), on a machine the
	# suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, where, call], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and (where == 'closed' or 'child 0' in done.stdout), done.stdout + done.stderr
	out, ki, memory, rows = json.loads([line for line in done.stdout.split('\n') if line.startswith('[')][0])
	assert (out, ki) == ('KeyboardInterrupt', True), done.stdout + done.stderr
	want = ['a', 'b', 'c'] + (['h1'] if call == 'commit' else [])
	assert memory == want and rows == want, done.stdout + done.stderr


#: ARGV: TSVZ's directory, the file, WHERE, MODE, POINT, EXC, OP. A store with no writer thread (WHERE closed: after close();
#: child: a forked child's), holding a and b. The main thread sets c and makes OP: commit (commitAppendToFile()), rewrite
#: (rewrite(force=True)) or clear (clear()). A signal's exception EXC (sys: SystemExit, which sys.exit() raises; ki:
#: KeyboardInterrupt) is raised at POINT, a place where a real signal is taken while OP's write holds the locked file:
#: unattended (as the write, just after its _openLocked() returned the locked file, calls _unattended()) or unlock (as its
#: clean-up calls _unlockFile, before the unlock). MODE: two: a first handler's set of h1 and commit land as OP's job begins
#: (put off until the job ends), then the exception is raised; one: at POINT a handler sets h, commits (put off) and ends by
#: the exception, the README's pattern; none: the exception is raised and the program's own except clause commits again
#: before the exception is dropped (a 'flush on Ctrl-C' clause). Printed, as JSON: how OP ended ('hung' when it did not
#: return in 10 s, an alarm), whether POINT was reached, and the file's keys.
_A_CUT_WRITE_AT_THE_LOCKED_FILE = r"""
import json, os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, where, mode, point, exc, op = sys.argv[2:8]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
def work():
	signal.signal(signal.SIGALRM, alarm)
	main = threading.get_ident()
	state = {'first': False, 'point': False, 'opened': False}
	job = {'commit': '_commit', 'rewrite': '_rewrite', 'clear': '_clearFile'}[op]  # (what OP's job runs first)
	realJob, realOpen, realUnlock = getattr(TSVZ.TSVZed, job), TSVZ.TSVZed._openLocked, TSVZ._unlockFile
	realUnattended = TSVZ.TSVZed._unattended
	def at_point():
		if state['point'] or threading.get_ident() != main or (mode == 'two' and not state['first']):
			return
		state['point'] = True
		if mode == 'one':
			t['h'] = ['h', '1']
			t.commitAppendToFile()
		raise SystemExit(0) if exc == 'sys' else KeyboardInterrupt()
	def begin(self, *args, **kwargs):
		if mode == 'two' and not state['first'] and threading.get_ident() == main:
			state['first'] = True
			self['h1'] = ['h1', '1']
			self.commitAppendToFile()
		return realJob(self, *args, **kwargs)
	def openLocked(self, *args, **kwargs):
		f = realOpen(self, *args, **kwargs)
		state['opened'] = True
		return f
	def unattended(self):
		if point == 'unattended' and state['opened']:
			at_point()
		return realUnattended(self)
	def unlock(f):
		if point == 'unlock':
			at_point()
		return realUnlock(f)
	setattr(TSVZ.TSVZed, job, begin)
	TSVZ.TSVZed._openLocked, TSVZ.TSVZed._unattended, TSVZ._unlockFile = openLocked, unattended, unlock
	t['c'] = ['c', '1']
	signal.alarm(10)
	try:
		try:
			if op == 'commit':
				t.commitAppendToFile()
			elif op == 'rewrite':
				t.rewrite(force=True)
			else:
				t.clear()
			out = 'returned'
		except (SystemExit, KeyboardInterrupt) as e:
			out = type(e).__name__
			if mode == 'none':
				t.commitAppendToFile()  # (in the except clause: the traceback, and what it holds, is alive)
				out += ', then the commit in the except clause returned'
	except Hung:
		out = 'hung'
	signal.alarm(0)
	setattr(TSVZ.TSVZed, job, realJob)
	TSVZ.TSVZed._openLocked, TSVZ.TSVZed._unattended, TSVZ._unlockFile = realOpen, realUnattended, realUnlock
	print(json.dumps([out, state['point'], list(TSVZ.readTabularFile(p, header='id\tv', verbose=False))]), flush=True)
if where == 'closed':
	t.close()
	work()
	os._exit(0)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGALRM')
@pytest.mark.parametrize('shape', [
	('two', 'unattended', 'sys'),    # a put-off commit, then a handler's sys.exit()
	('one', 'unattended', 'sys'),    # the README's handler: set, commit, sys.exit()
	('one', 'unlock', 'sys'),
	('none', 'unattended', 'sys'),   # the program's except SystemExit: clause commits again
	('none', 'unattended', 'ki'),    # the program's except KeyboardInterrupt: clause commits again
], ids=lambda shape: '-'.join(shape))
@pytest.mark.parametrize('where', ['child', 'closed'])
@pytest.mark.parametrize('op', ['commit', 'rewrite', 'clear'])
def test_a_signal_that_cuts_a_stores_own_write_after_it_took_the_file_lock_leaves_no_locked_file_for_the_calls_after_it(
		tmp_path, op, where, shape):
	# A store with no writer thread (a forked child's, or one after close()) makes the calls a signal handler puts off inside
	# its own write as that write ends, and a program's own except clause may commit again while the exception that cut the
	# write is alive. A write holds its locked file from the step that takes it: where one of the store's own steps (the
	# check after the open, the clean-up's unlock) was outside the try that lets go of the file, a SystemExit (sys.exit()) or
	# a Ctrl-C landing there left the file open and locked for as long as the exception lived, and the next commit, the put-off
	# one or the clause's, waited for that lock for ever (the README's handler hung in about 2% of real signals in the 5.17
	# build before this fix and in about 3 of 4 in 5.16, and a program's except clause every time it landed there). The file is closed whatever the clean-up did.
	mode, point, exc = shape
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'cut.py'
	script.write_text(_A_CUT_WRITE_AT_THE_LOCKED_FILE)
	# 60 s: the run takes a second; only a wait for ever takes this long (the script's alarm ends it sooner), on a machine the
	# suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, where, mode, point, exc, op], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and (where == 'closed' or 'child 0' in done.stdout), done.stdout + done.stderr
	out, reached, keys = json.loads([line for line in done.stdout.split('\n') if line.startswith('[')][0])
	ended = {'sys': 'SystemExit', 'ki': 'KeyboardInterrupt'}[exc]
	assert reached and out == ended + (', then the commit in the except clause returned' if mode == 'none' else ''), (
		done.stdout + done.stderr)
	# The cut write's row c is written by the commit after it: the put-off one (with the handler's own row), or the
	# clause's; a rewrite cut at the unlock has written it itself. A clear cut at the unlock has emptied the file and memory,
	# so only the handler's row comes after it; one cut after its open has emptied nothing yet.
	if op == 'clear' and point == 'unlock':
		assert keys == ['h'], done.stdout + done.stderr
	else:
		assert keys == ['a', 'b', 'c'] + {'two': ['h1'], 'one': ['h'], 'none': []}[mode], done.stdout + done.stderr


#: ARGV: TSVZ's directory, the file, CALL, SECOND. A forked child's store (the script's worker) holding a and b. The main
#: thread sets c and commits; a signal lands inside that commit just after its fsync (writeLock held), and its handler makes
#: CALL (clear: clear(); rewrite: rewrite(force=True)), which is put off, then forks. The new process G returns from the
#: handler, as a fork that is not followed by exec or _exit does, and so goes on with the write it was forked in, and its
#: end. Before G goes on, the process the job began in (P) finishes its commit and the put-off call, sets x and commits.
#: G ends by os._exit once its copy of the commit returns. SECOND yes: a second signal lands in G at its first fsync (the one
#: of a put-off call it makes again), and its handler sets g and commits. Printed: the file's rows once P's commit and x were
#: written, how G ended, and the file's rows after G ended. 10 s (alarms; G's from P's go-ahead).
_HANDLER_FORKS_AND_RETURNS = r"""
import os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, call, second = sys.argv[2], sys.argv[3], sys.argv[4] == 'yes'
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
def rows():
	return list(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
def work():
	signal.alarm(10)
	go = os.pipe()
	me = [os.getpid(), None]
	def handle(sig, frame):
		if os.getpid() != me[0]:  # (G: the second signal)
			t['g'] = ['g', '1']
			t.commitAppendToFile()
			return
		if call == 'clear':
			t.clear()
		else:
			t.rewrite(force=True)
		pid = os.fork()
		if pid == 0:
			os.close(go[1])
			os.read(go[0], 1)  # (P has written x)
			signal.alarm(10)
			return  # (G goes on with the write it was forked in)
		me[1] = pid
	signal.signal(signal.SIGUSR1, handle)
	fired, main = [], threading.get_ident()
	real = TSVZ._fsync
	def hook(*args, **kwargs):
		done = real(*args, **kwargs)
		if os.getpid() not in fired and threading.get_ident() == main and (second or not fired):
			fired.append(os.getpid())
			os.kill(os.getpid(), signal.SIGUSR1)
		return done
	TSVZ._fsync = hook
	t['c'] = ['c', '1']
	t.commitAppendToFile()
	TSVZ._fsync = real
	if os.getpid() != me[0]:  # G: its copy of the commit returned
		os._exit(0)
	t['x'] = ['x', '1']
	t.commitAppendToFile()
	print('P', rows(), flush=True)
	os.write(go[1], b'x')
	_, code = os.waitpid(me[1], 0)
	print('G', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
	print('after G', rows(), flush=True)
pid = os.fork()
if pid == 0:
	work()
	os._exit(0)
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGUSR1')
@pytest.mark.parametrize('second', ['alone', 'second signal in G'])
@pytest.mark.parametrize('call', ['clear', 'rewrite'])
def test_a_process_a_handler_forks_inside_a_forked_childs_write_does_not_make_its_parents_put_off_call_again(
		tmp_path, call, second):
	# A process G that a handler forks inside a forked child's own write (P's) and that returns from the handler, as a fork
	# with no exec or _exit does, goes on with its copy of the write, and then of the put-off calls waiting in P's line,
	# which it inherited with the stack. A put-off clear() then emptied the file again of what P had set and committed since
	# (the 5.17 re-review; 5.16 waited for ever at the handler's clear()). Worse, a second handler call in G, during that
	# drained call, found the frame, which holds P's fork mark, and was not put off: it waited for ever for G's own writeLock,
	# held by the drained call (the re-review's Haiku lead). The drain is made only in the process whose store has the frame's
	# mark, so G makes none of P's calls, and its own would be put off. (A closed store has no fork hook, and no mark that
	# tells G from P: docs/limitations.md.)
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'handler.py'
	script.write_text(_HANDLER_FORKS_AND_RETURNS)
	# 60 s: the run takes a second; only a wait for ever takes this long (the script's alarms end it sooner), on a machine the
	# suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, call, 'yes' if second != 'alone' else 'no'],
						  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	want = "['a', 'b', 'c', 'x']" if call == 'rewrite' else "['x']"  # (a put-off clear() empties P's file once: the rows set since stay)
	assert done.returncode == 0 and 'G 0\n' in done.stdout and 'child 0\n' in done.stdout, done.stdout + done.stderr
	assert 'P %s\n' % want in done.stdout and 'after G %s\n' % want in done.stdout, done.stdout + done.stderr


#: ARGV: TSVZ's directory, the file, WHEN, END. A .tsv.gz store with monitor_external_changes=False holding a and b; damage
#: (bytes that do not decode, from a writer that is not TSVZ) lands in the file WHEN: before the fork (after the store's
#: load) or after it. The child sets c and ends by END (commit: commitAppendToFile(), then os._exit; close: close(), then
#: os._exit; exit: its normal exit). The child has 10 s (an alarm) from the parent's go-ahead.
_FORKED_AFTER_DAMAGE = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, when, end = sys.argv[2], sys.argv[3], sys.argv[4]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,  # (no tick writes)
				monitor_external_changes=False)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
def damage():
	with open(p, 'ab') as f:
		f.write(b'\x00\x01 these bytes do not decode \xff\xfe' * 4)
if when == 'before':
	damage()
go = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(go[1])
	os.read(go[0], 1)
	signal.alarm(10)
	t['c'] = ['c', '1']
	if end == 'commit':
		t.commitAppendToFile()
		os._exit(0)
	if end == 'close':
		t.close()
		os._exit(0)
	sys.exit(0)  # (the normal exit: atexit runs)
if when == 'after':
	damage()
os.write(go[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('end', ['commit', 'close', 'exit'])
@pytest.mark.parametrize('when', ['before', 'after'])
def test_a_forked_childs_rows_are_readable_after_damage_another_writer_left_with_monitoring_off(tmp_path, when, end):
	# docs/limitations.md, "Appends that do not read the store first land after damage": a TSVZed with
	# monitor_external_changes=False appends without reading the file, so after damage every read stops at, its rows land
	# where no read reaches them. A forked child's store follows the file whatever the setting says (5.16), so its commit
	# finds the damage and makes the file again from memory: 5.15 lost c in all six cases.
	p = str(tmp_path / 's.tsv.gz')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_AFTER_DAMAGE)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, when, end], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	assert TSVZ.readTabularFile(p, header='id\tv', verbose=False) == {'a': ['a', '1'], 'b': ['b', '1'], 'c': ['c', '1']}, \
		done.stderr


#: ARGV: TSVZ's directory, the file, MODE, CHANGED, OP. A store that committed a and b holds get_file_obj(MODE) and prints
#: how its file lock is held (_HELD: 'ofd' byte ranges on Linux, 'flock' elsewhere). CHANGED 'changed': a line is then
#: appended to the file by a plain open() (another writer's change, which the store has not read); 'still': none. The
#: parent then forks, and waits for the child while it holds the file. The child does OP (move: move_to_end('a');
#: set+move: a set first; check+rewrite: checkExternalChanges() then rewrite()) and ends by its normal exit. 10 s (an
#: alarm in the child): one that does not wait ends in well under a second, and a wait for ever is what is looked for.
#: The change comes under the hold because the writer thread looks at the file once more after each commit, and its read
#: waits for the hold: made before it, the change was at times read by then, and the child, with none to follow, rightly
#: did not wait (until 5.20 the test failed so on every Python, from 4 runs in 1,000 to 1 in 4 on a busy machine).
_FORKED_HELD = r"""
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode, changed, op = sys.argv[2], sys.argv[3], sys.argv[4] == 'changed', sys.argv[5]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t['b'] = ['b', '1']
t.commitAppendToFile()
f = t.get_file_obj(mode)
print('lock', sorted(set(held[0] for held in TSVZ._HELD.values())), flush=True)
if changed:
	with open(p, 'ab') as g:
		g.write(b'x\t1\n')
pid = os.fork()
if pid == 0:
	signal.alarm(10)
	if op.startswith('set'):
		t['c'] = ['c', '1']
	if 'move' in op:
		t.move_to_end('a')
	if 'check' in op:
		t.checkExternalChanges()
		t.rewrite()
	sys.exit(0)  # (the normal exit: atexit runs)
_, code = os.waitpid(pid, 0)
t.release_file_obj(f)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGALRM')
@pytest.mark.parametrize('mode, changed, op', [('ab', 'changed', 'move'), ('ab', 'changed', 'set+move'),
											   ('r+b', 'changed', 'move'), ('r+b', 'changed', 'check+rewrite'),
											   ('ab', 'still', 'set+move'), ('r+b', 'still', 'move')])
def test_a_forked_child_whose_parent_holds_the_file_waits_only_where_its_known_limitation_says(tmp_path, mode, changed, op):
	# docs/limitations.md, "A forked child writes nothing at its close or exit when its parent held get_file_obj() at the
	# fork": a child's move_to_end(), and its checkExternalChanges() then rewrite(), wait for ever while the parent holds the
	# file and waits for it, where they follow a change to the file (one since the child's store last read or wrote it) and
	# the hold keeps that read or its commit out: a hold in a mode without 'a' (the rewrite lock, which reads wait for), any
	# hold where the file lock is a whole-file flock, or rows the child queued, which the follow commits. On Linux a child
	# with nothing queued reads beside an 'ab' hold, and with no change to follow nothing waits. This pins those waits (the
	# 5.16 final review's held.py, the docs pass's held2.py): a change that ends one fails here, and the entry changes with it.
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_HELD)
	# 60 s: the run takes a second, or 10 s where the child waits (its alarm); only a wait past the alarm takes this long.
	done = subprocess.run([sys.executable, str(script), HERE, p, mode, changed, op], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child' in done.stdout, done.stdout + done.stderr
	flock = "'flock'" in [line for line in done.stdout.split('\n') if line.startswith('lock ')][0]  # (TSVZ prints 'Created' first)
	waits = changed == 'changed' and ('a' not in mode or flock or op.startswith('set'))
	assert ('child signal %d' % signal.SIGALRM in done.stdout) == waits and ('child 0' in done.stdout) == (not waits), \
		done.stdout + done.stderr


#: ARGV: TSVZ's directory, the file, KIND, CHILD. A store whose writer thread is inside a write (held in _writeLines until
#: the child is forked): KIND clear (clear()'s), interval (the tick's rewrite, rewrite_interval due on a dirty store) or
#: delete (a one-column store's delete, whose commit is a rewrite). Then the parent sets p2 and commits (behind the write),
#: and the child, CHILD set: sets c, none: sets nothing, and ends by its normal exit; the parent closes last. The child has
#: 10 s (an alarm) from the parent's go-ahead: it ends in well under a second.
_FORKED_WRITING = r"""
import os, signal, sys, threading, time
sys.path.insert(0, sys.argv[1])
import TSVZ
p, kind, child = sys.argv[2], sys.argv[3], sys.argv[4]
one = kind == 'delete'
row = (lambda k, v: [k]) if one else (lambda k, v: [k, v])
t = TSVZ.TSVZed(p, header='id' if one else 'id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60,
				rewrite_interval=0.05 if kind == 'interval' else 0)  # (no tick writes: the interval's rewrite is run below)
t['a'] = row('a', '1')
for value in '01':
	t['b'] = row('b', value)
	t.commitAppendToFile()  # (two columns: b's first line is superseded, the store dirty)
if kind == 'interval':
	time.sleep(0.2)  # (the file kept still for four times rewrite_interval: the rewrite is due)
inside, go = threading.Event(), threading.Event()
write, parent = TSVZ._writeLines, os.getpid()
def held(*args, **kwargs):  # (the parent's write waits here, begun, until the child is forked)
	if os.getpid() == parent and not inside.is_set():
		inside.set()
		go.wait(10)
	return write(*args, **kwargs)
TSVZ._writeLines = held
if kind == 'clear':
	job = t.clear
elif kind == 'interval':
	job = lambda: t._call(t._rewrite, False, None, True)  # (what the writer thread's tick runs)
else:
	def job():
		del t['b']
		t.commitAppendToFile()
threading.Thread(target=job, daemon=True).start()
inside.wait(10)
ready = os.pipe()
pid = os.fork()
if pid == 0:
	os.close(ready[1])
	os.read(ready[0], 1)  # (the parent's write is over, and its p2 is in the file)
	signal.alarm(10)
	if child == 'set':
		t['c'] = row('c', '1')
	sys.exit(0)  # (the normal exit: atexit runs)
go.set()
t['p2'] = row('p2', '1')
t.commitAppendToFile()  # (behind the write)
os.write(ready[1], b'x')
_, code = os.waitpid(pid, 0)
print('child', os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code), flush=True)
t.close()
"""


@pytest.mark.skipif(not hasattr(os, 'fork'), reason='fork()')
@pytest.mark.parametrize('child', ['none', 'set'])
@pytest.mark.parametrize('kind', ['clear', 'interval', 'delete'])
def test_a_forked_child_of_a_store_inside_a_write_keeps_what_its_parent_wrote_after(tmp_path, kind, child):
	# The 5.15 final review's fork tests forked inside an explicit rewrite() (the 'writing' cases above); these fork inside a
	# clear()'s write, the tick's interval rewrite and a one-column delete's commit, which set the same mark of a write under
	# way (_damaged): taken by the child, its exit wrote its fork-time memory over the parent's later rows. The child takes
	# none of its parent's duties to the file (5.15; 5.17's rule), so the parent's write, its p2 and its delete stay.
	header = 'id' if kind == 'delete' else 'id\tv'
	p = str(tmp_path / 's.tsv')
	script = tmp_path / 'forked.py'
	script.write_text(_FORKED_WRITING)
	# 60 s: the run takes a second; only a wait for ever takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, kind, child], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	assert done.returncode == 0 and 'child 0' in done.stdout, done.stdout + done.stderr
	keys = sorted(TSVZ.readTabularFile(p, header=header, verbose=False))
	want = {'clear': ['p2'], 'interval': ['a', 'b', 'p2'], 'delete': ['a', 'p2']}[kind] + (['c'] if child == 'set' else [])
	assert keys == sorted(want), (keys, done.stderr)


# --------------------------------------------------------------------------
# 5.08 release review, round 1
# --------------------------------------------------------------------------
@pytest.mark.parametrize('order', ['plain', 'commit first'])
@pytest.mark.parametrize('route', ['hardMapToFile', 'rewrite', 'commit'])
def test_a_rewrite_meeting_a_queued_one_column_delete_keeps_the_row_the_store_read(tmp_path, order, route):
	# `b<TAB>` is a row with no value; widening line 1 to id,v,w with the queued delete's stand-in left out of the lines read as
	# if b were a lone key that could go too, and the rewrite wrote `id,v,w` and `b<TAB>` alone: b lost to a reopen, and the
	# bytes differed with the order. The widening is decided on the lines as the commit leaves them.
	p = str(tmp_path / 'q.tsv')
	_touch(p, b'id\tv\na\nb\t\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', strict=False, verbose=False, append_check_delay=60)
	time.sleep(0.2)  # (the writer thread's first ticks done: the delete stays queued unless committed first)
	del t['a']
	if order == 'commit first':
		t.commitAppendToFile()
	if route == 'hardMapToFile':
		t.hardMapToFile()
	elif route == 'rewrite':
		t.rewrite(force=True)
	else:
		t.commitAppendToFile()
	held = dict(t)
	t.close()
	assert _bytes(p) == b'id\tv\nb\nb\t\n'
	again = TSVZ.TSVZed(p, header='id\tv\tw', strict=False, verbose=False, append_check_delay=60, rewrite_on_load=False)
	assert dict(again) == held == {'b': ['b', '']}
	again.close()


@pytest.mark.parametrize('route, written', [('commit', b'id\tv\n'), ('hardMapToFile', b'id\tv\tw\n')])
def test_a_deletes_own_commit_never_widens_line_1_but_a_rewrite_asked_for_does(tmp_path, route, written):
	# Deleting the file's only keyed lines: the commit widened line 1 as a side effect (a reader given the header `id,v,w` then
	# sees a different file than it did before the delete). A rewrite the program asks for widens.
	p = str(tmp_path / 'c.tsv')
	_touch(p, b'id\tv\na\na\t1\n')
	t = TSVZ.TSVZed(p, header='id\tv\tw', strict=False, verbose=False, append_check_delay=60, rewrite_on_load=False)
	del t['a']
	if route == 'commit':
		t.commitAppendToFile()
	else:
		t.hardMapToFile()
	t.close()
	assert _bytes(p) == written


@pytest.mark.parametrize('writer', ['TSVZed', 'TSVZedLite', 'tsvz delete', 'handler', 'appendTabularFile'])
@pytest.mark.parametrize('line1, padded', [('id\tv\tw\t', b'b\t\t\t'), ('id\tv\t\t', b'b\t\t'), ('id\tv\t', b'b\t\t'),
										   ('id\tv\tw', b'b\t\t'), ('id\tv', b'b\t')])
def test_a_deletion_line_is_not_padded_to_the_cells_line_1_counts(tmp_path, writer, line1, padded):
	# Only a row that holds a value is as wide as line 1 counts its cells: a deletion line written that wide read as a row (or
	# was kept as a key) to a reader that counts cells the spec's way. Every writer writes the deletion line 5.07 wrote.
	p = str(tmp_path / 'd.tsv')
	_touch(p, (line1 + '\na\t1\t2\nb\t3\t4\n').encode())
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if writer == 'TSVZed':
			t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
			del t['b']
			t.commitAppendToFile()
			t.close()
			want = padded
		elif writer == 'TSVZedLite':
			t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False, strict=False)
			del t['b']
			t.close()
			want = b'b'
		elif writer == 'tsvz delete':
			assert _run('--x-header', 'id\tv', 'delete', p, 'b')[0] == 0
			want = b'b\t' if line1 == 'id\tv' else b'b'
		elif writer == 'handler':
			s = TSVZ._ServeStore(p, header='id\tv')
			TSVZ._serveRespond(s, 'delete\tb')
			s.close()
			want = b'b\t' if line1 == 'id\tv' else b'b'
		else:
			TSVZ.appendTabularFile(p, ['b'], header='id\tv', strict=False)
			want = b'b\t' if line1 == 'id\tv' else b'b'
	assert _bytes(p).split(b'\n')[3] == want
	assert list(TSVZ.readTabularFile(p, strict=False, verbose=False)) == ['id', 'a']


@pytest.mark.parametrize('how', ['cli', 'handler'])
def test_a_set_under_x_header_reads_line_1_once(tmp_path, monkeypatch, how):
	# Line 1 is read to say whether it is the header, and the payload's own header check took it again: on a compressed file
	# each read decodes its first member (9.5 ms at 5.07, 18 ms at 5.08 for a 200k-row .tsv.gz).
	p = str(tmp_path / 'r.tsv')
	_touch(p, b'x\ty\tz\na\t1\t2\n')
	reads = []
	original = TSVZ._legacyFirstLine
	monkeypatch.setattr(TSVZ, '_legacyFirstLine', lambda *args: reads.append(1) or original(*args))
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if how == 'cli':
			assert _run('--x-header', 'id\tv', 'set', p, 'c', '3', '4')[0] == 0
		else:
			s = TSVZ._ServeStore(p, header='id\tv')
			TSVZ._serveRespond(s, 'set\tc\t3\t4')
			s.close()
	assert len(reads) == 1
	assert _bytes(p) == b'x\ty\tz\na\t1\t2\nc\t3\t4\n'


@pytest.mark.parametrize('how', ['cli delete', 'cli pop', 'handler delete', 'handler pop'])
@pytest.mark.parametrize('text, lines, written', [
	# at two columns the delete is a line: line 1 is read once, for the delete's header check and the payload's (5.08 read it
	# twice: about 5 ms more per delete on a 200k-row .tsv.gz)
	(b'x\ty\tz\na\t1\t2\n', 1, b'x\ty\tz\na\t1\t2\na\n'),
	# at one column the keys' lines are taken out, and the file is written: nothing is left to append, so no second read
	(b'x\na\nb\n', 1, b'x\nb\n'),
])
def test_a_delete_under_x_header_reads_line_1_once(tmp_path, monkeypatch, how, text, lines, written):
	p = str(tmp_path / 'r.tsv')
	_touch(p, text)
	reads = []
	original = TSVZ._legacyFirstLine
	monkeypatch.setattr(TSVZ, '_legacyFirstLine', lambda *args: reads.append(1) or original(*args))
	door, verb = how.split()
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'cli':
			assert _run('--x-header', 'id\tv', verb, p, 'a')[0] == 0
		else:
			s = TSVZ._ServeStore(p, header='id\tv')
			TSVZ._serveRespond(s, verb + '\ta')
			s.close()
	assert len(reads) == lines
	assert _bytes(p) == written


def test_a_lite_load_does_not_read_line_1_a_second_time(tmp_path, monkeypatch):
	p = str(tmp_path / 'l.tsv')
	_touch(p, b'id\tv\tw\t\na\t1\t2\t\n')
	reads = []
	original = TSVZ._legacyFirstLine
	monkeypatch.setattr(TSVZ, '_legacyFirstLine', lambda *args: reads.append(1) or original(*args))
	t = TSVZ.TSVZedLite(p, header='id\tv', strict=False, verbose=False)
	assert not reads and t._appendWidth == 4
	t['c'] = ['c', '4']
	t.close()
	assert _bytes(p) == b'id\tv\tw\t\na\t1\t2\t\nc\t4\t\t\n'


def test_a_lite_keeps_its_docstring():
	assert TSVZ.TSVZedLite.__doc__ and TSVZ.TSVZedLite.__doc__.lstrip().startswith('A mutable mapping class')
	assert TSVZ.TSVZedLite._appendWidth == 0


@pytest.mark.parametrize('route', ['commit', 'hardMapToFile'])
def test_a_store_that_took_a_delete_out_of_a_one_column_file_holds_what_a_reopen_reads(tmp_path, route):
	# The deleted `a` set the file's count (one); without it the file reads at the defaults line's three, and a reopen reads
	# b with Q. 5.07 moved b up into a's place and kept the count; the stand-in rule leaves the line, so memory follows the file
	# as it does after a widening. 5.08 to 5.10 let nothing stand in after a line 1 of one cell, so b read [b, 1, Q] to the
	# store and a reopen; from 5.11 b stands in (Q-A: the store counts from the line after line 1), and both read [b, 1].
	p = str(tmp_path / 'z.tsv')
	_touch(p, b'x\na\n#_defaults_#\t\tQ\nb\t1\n')
	t = TSVZ.TSVZed(p, header='id', strict=False, verbose=False, append_check_delay=60)
	del t['a']
	if route == 'commit':
		t.commitAppendToFile()
	else:
		t.hardMapToFile()
	held = dict(t)
	count = t.correctColumnNum
	t.close()
	assert _bytes(p) == b'x\nb\n#_defaults_#\t\tQ\nb\t1\n'
	again = TSVZ.TSVZed(p, header='id', strict=False, verbose=False, append_check_delay=60, rewrite_on_load=False)
	assert held == dict(again) == {'b': ['b', '1']} and count == again.correctColumnNum
	again.close()


def _every_view(path, line1, header, defaults, without=()):
	"""What every reader of the file reads: this version's and 3.39's readTabularFile, strict and loose, given no header,
	given line 1 and given the door's header, with no defaults and with the door's; and this version's TSVZed."""
	out = []
	for mod in (TSVZ, TSVZ_old):
		for strict in (True, False):
			for h in {'', line1, header}:
				for d in (None, defaults):
					kwargs = dict(header=h, strict=strict, verbose=False)
					if d:
						kwargs['defaults'] = list(d)
					try:
						with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
							out.append((mod.__name__, strict, h, bool(d),
									[kv for kv in mod.readTabularFile(path, **kwargs).items() if kv[0] not in without]))
					except Exception as e:
						out.append((mod.__name__, strict, h, bool(d), type(e).__name__))
	return sorted(out, key=repr)


# 5.07 to 5.10 compacted a file the plan reads as one column (a lone key is a row) for the readers at one column alone, and
# dropped lines that a reader given defaults of two cells or more takes at their count (5.10's fix, F1): the row of `c`
# here, whose first line (c, 1) is narrower than the defaults' three and whose second (c, 5, 6) is as wide as them.
F1_CASES = [
	# (text, header, defaults, strict, door)
	(b'a\nc\t1\nc\t5\t6\nc\t3\n', '', [D_, '', ''], False, 'scrub'),
	(b'a\nc\t1\nc\t5\t6\nc\t3\n', '', [D_, '', ''], True, 'scrub'),
	(b'c\na\nb\t1\nb\t5\t6\nb\t3\n', 'id\tv', [D_, '', ''], False, 'scrub'),
	(b'c\na\nb\t1\nb\t5\t6\nb\t3\n', 'id\tv', [D_, '', ''], False, 'rewrite'),
	(b'a\nb\t1\nc\t1\nc\t5\t6\nc\t3\n', '', [D_, '', ''], True, 'rewrite'),
	(b'a\nb\t1\nc\t1\nc\t5\t6\nc\t3\n', '', [D_, '', ''], False, 'scrub'),
	(b'x\na\nc\t1\nc\t5\t6\nc\t3\n', 'q', [D_, 'P'], False, 'scrub'),
	# a defaults line between the one-column rule's file and its rows: 5.09 kept c\t1 and c\t3, 5.10 only c\t3
	(b'a\n#_defaults_#\nb\t1\nb\t5\t6\nb\t3\n', '', [D_, 'x', 'y'], False, 'scrub'),
	(b'a\n#_defaults_#\nb\t1\nb\t5\t6\nb\t3\n', '', [D_, 'x', 'y'], True, 'scrub'),
	# F9: no header, so the caller reads at the defaults' count (2 here), while a reader given none reads at the file's own
	# (3): each such reader is planned at the count it reads at. 5.6 to 5.10 planned it at the caller's.
	(b'c\t\t2\nc\t3\t2\nc\t1\n', '', [D_, 'P'], True, 'scrub'),
	(b'c\t\t2\nc\t3\t2\nc\t1\n', '', [D_, 'P'], True, 'rewrite'),
	(b'a\t1\t2\nk\t1\nk\t3\t4\t5\nk\t6\n', '', [D_, 'P'], False, 'scrub'),
	(b'a\t1\t2\nk\t1\nk\t3\t4\t5\nk\t6\n', '', [D_, ''], False, 'scrub'),
	(b'id\tv\tw\nb\t\t1\nb\t1\t2\nb\t1\n', '', [D_, 'P'], False, 'rewrite'),
	(b'id\tv\tw\nb\t\t1\nb\t1\t2\nb\t1\n', '', [D_, 'P'], True, 'rewrite'),
	(b'id\tv\tw\nc\t1\n#_defaults_#\t\tQ\nc\t1\n', '', [D_, 'P'], False, 'scrub'),
	(b'id\tv\tw\nc\t1\n#_defaults_#\t\tQ\nc\t1\n', '', [D_, 'P'], False, 'rewrite'),
]


@pytest.mark.parametrize('text, header, defaults, strict, door', F1_CASES)
def test_a_one_column_file_is_compacted_for_the_readers_given_defaults_too(tmp_path, text, header, defaults, strict, door):
	"""A scrub or a store's rewrite with defaults of two cells or more reads a file the one-column rule makes of one column
	at their count as well, and every reader (given no header, line 1 or the door's, with or without those defaults) reads
	the file as before. The rows are what is checked, not the written bytes."""
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	line1 = text.split(b'\n')[0].decode()
	before = _every_view(p, line1, header, defaults)
	if door == 'scrub':
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			TSVZ.scrubTabularFile(p, header=header, defaults=list(defaults), strict=strict)
	else:
		t = TSVZ.TSVZed(p, header=header, defaults=list(defaults), strict=strict, verbose=False, append_check_delay=60,
						rewrite_on_load=False)
		try:
			t._call(t.hardMapToFile)
		finally:
			t.close()
	assert _every_view(p, line1, header, defaults) == before


# 5.10 modelled a strict reader as the caller's defaults make it: with a value in them it takes every line. A strict reader
# given none takes only the lines as wide as its count (3.39's) or at least as wide (5.5's), so the compaction moved
# `b\t1` into `b\t`'s place (a delete's commit, a rewrite, a scrub) and that reader lost b. Each reader is now listed
# again, given none, when the defaults have a value (F3b).
@pytest.mark.parametrize('route', ['commit', 'rewrite', 'scrub'])
@pytest.mark.parametrize('strict', [False, True])
def test_a_compaction_under_defaults_with_a_value_keeps_the_rows_of_a_strict_reader_given_none(tmp_path, route, strict):
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'id\na\t\nb\t\nb\t1\n')
	defaults = [D_, 'P']
	before = _every_view(p, 'id', 'id', defaults, without=() if route == 'scrub' else ('a',))
	if route == 'scrub':
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			TSVZ.scrubTabularFile(p, header='id', defaults=list(defaults), strict=strict)
	else:
		t = TSVZ.TSVZed(p, header='id', defaults=list(defaults), strict=strict, verbose=False, append_check_delay=60,
						rewrite_on_load=False)
		try:
			del t['a']
			if route == 'commit':
				t.commitAppendToFile()
			else:
				t._call(t.hardMapToFile)
		finally:
			t.close()
	assert _every_view(p, 'id', 'id', defaults) == before


def test_a_strict_reader_given_no_defaults_is_planned_again_only_where_a_line_is_not_as_wide_as_the_count():
	"""F3b's twin readers cost a plan each; they differ from the caller's only on a line with a value that is not exactly
	as wide as the reader's count, so a file with none needs none (and gets the same bytes either way)."""
	defaults = [D_, 'P']
	wide = _lines(b'id\tv\na\t1\nb\t2\n#_defaults_#\tP\n')
	assert len(TSVZ._legacyCompactReaders(wide, 2, True, defaults, '\t', 'utf8', True)) == 1
	mixed = _lines(b'id\tv\na\t1\nb\t2\t3\n')
	assert len(TSVZ._legacyCompactReaders(mixed, 2, True, defaults, '\t', 'utf8', True)) == 2
	narrow_line1 = _lines(b'x\t1\t2\na\t1\n')
	assert len(TSVZ._legacyCompactReaders(narrow_line1, 2, False, defaults, '\t', 'utf8', False)) == 2
	assert len(TSVZ._legacyCompactReaders(narrow_line1, 2, True, defaults, '\t', 'utf8', False)) == 5  # (not the caller's: its twin is identical)
	assert len(TSVZ._legacyCompactReaders(wide, 2, True, [D_, '', ''], '\t', 'utf8', True)) == 1


def test_the_readers_of_a_compaction_are_each_planned_once_and_a_twin_at_the_count_it_reads_at():
	"""F12: line 1 not being one cell, the no-header reader already reads at the defaults' count, so the one-column rule's
	reader there is not listed again. F9: a reader given none reads at the file's own count, not the caller's."""
	lines = _lines(b'x\t1\t2\na\nc\t1\nc\t5\t6\nc\t3\n')
	for defaults in ([D_, 'P'], [D_, 'P', ''], [D_, '', '']):
		readers = TSVZ._legacyCompactReaders(lines, 1, True, defaults, '\t', 'utf8', False)
		assert len(readers) == len({(w, c, m, tuple(d)) for w, c, m, d in readers}), readers
	lines = _lines(b'c\t\t2\nc\t3\t2\nc\t1\n')
	readers = TSVZ._legacyCompactReaders(lines, 2, False, [D_, 'P'], '\t', 'utf8', False)
	assert (3, False, False, ()) in readers and (2, False, False, [D_, 'P']) in readers


# --------------------------------------------------------------------------
# 5.11: the five entries deferred from 5.10 (docs/limitations.md)
# --------------------------------------------------------------------------
Q3_SHAPE = b'id\na\n#_defaults_#\t\tQ\nb\t1\n'


def _planned_views(path, line1, header, defaults):
	"""What the readers a scrub given ``header`` and ``defaults`` keeps the file for read (_legacyCompactReaders), rows in
	order: this version's and 3.39's readTabularFile, strict and loose, given the scrub's header and, when line 1 is not it,
	no header and line 1 too; each given no defaults and the scrub's. (Readers given other arguments are the approved
	"Readers given other arguments than the scrub's".)"""
	heads = {header} | ({'', line1} if header and line1 != header else set())
	out = []
	for mod in (TSVZ, TSVZ_old):
		for strict in (True, False):
			for h in sorted(heads):
				for d in (None, defaults):
					kwargs = dict(header=h, strict=strict, verbose=False)
					if d:
						kwargs['defaults'] = list(d)
					try:
						with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
							out.append((mod.__name__, strict, h, bool(d), list(mod.readTabularFile(path, **kwargs).items())))
					except Exception as e:
						out.append((mod.__name__, strict, h, bool(d), type(e).__name__))
	return out


@pytest.mark.parametrize('door', ['zed', 'lite'])
def test_a_stores_own_delete_after_a_line_1_of_one_cell_takes_a_stand_in_from_a_row_with_a_value(tmp_path, door):
	# Q-A (the user's answer of 2026-11-08: "A: stand-in in the store's own delete"). Under a header line 1 is not, the
	# TSVZed and TSVZedLite(strict=False) doors count from the line after line 1; 5.08 to 5.10 let no row with a value stand
	# in there after a line 1 of one cell, and the store, with every reader given its header, read b as [b, 1, Q]. b stands
	# in now; 3.39's strict reader given no header, which drops b\t1 at line 1's one column, gains b (Q4's kind).
	kwargs = {'strict': False} if door == 'lite' else {}
	mem = _delete_reads_as_before(str(tmp_path / 'f.tsv'), Q3_SHAPE, 'a', b'id\nb\n#_defaults_#\t\tQ\nb\t1\n', 'id\tv', door,
								  {'339-strict-plain': 'gained', '339-strict-L1': 'gained'}, **kwargs)
	assert mem is None or mem == {'b': ['b', '1']}


def test_the_commands_delete_after_a_line_1_of_one_cell_still_takes_no_stand_in_from_a_row_with_a_value(tmp_path):
	# Q3 (2026-11-07) holds where its premise does: the command given --x-header H reads line 1 as a row.
	_delete_reads_as_before(str(tmp_path / 'f.tsv'), Q3_SHAPE, 'a', b'id\n#_defaults_#\t\tQ\nb\t1\n', 'id\tv', 'cli', Q3)


@pytest.mark.parametrize('door', ['zedq', 'zedcq'])
def test_a_stores_delete_then_its_rewrite_writes_the_same_bytes_whichever_was_first(tmp_path, door):
	# N1: with the delete committed before the rewrite, 5.08 to 5.10 widened line 1 and wrote the store's [b, 1, Q] for every
	# reader (b\t1\tQ); with it still queued, everyone kept [b, 1]. The stand-in keeps [b, 1] in both orders.
	p = str(tmp_path / 'f.tsv')
	_touch(p, Q3_SHAPE)
	_door_deletes_then_rewrites(p, door, 'id\tv')
	assert _bytes(p) == b'id\tv\n#_defaults_#\t\tQ\nb\t1\n'
	for mod in (TSVZ, TSVZ_old):
		for header in ('', 'id\tv'):
			assert mod.readTabularFile(p, header=header, strict=False, verbose=False)['b'] == ['b', '1']


def test_a_lite_delete_then_a_stores_rewrite_keeps_the_rows_cells(tmp_path):
	# The same after a TSVZedLite(strict=False) delete: 5.10 left no stand-in, and a TSVZed given the header then widened
	# line 1 and wrote b\t1\tQ for every reader.
	p = str(tmp_path / 'f.tsv')
	_touch(p, Q3_SHAPE)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZedLite(p, header='id\tv', strict=False, verbose=False)
		del t['a']
		t.close()
		t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
		t.hardMapToFile()
		t.close()
	assert _bytes(p) == b'id\tv\n#_defaults_#\t\tQ\nb\t1\n'
	assert TSVZ.readTabularFile(p, verbose=False)['b'] == ['b', '1']


@pytest.mark.parametrize('route', ['hardMapToFile', 'rewrite'])
def test_a_widening_is_refused_when_the_only_line_339s_strict_reader_takes_of_a_key_holds_no_value(tmp_path, route):
	# Q-C (2026-11-08: "Refuse the widening"). At line 1's one column 3.39's strict reader takes b\t as the row b and drops
	# b\t\t1; at the header's two, b\t would be a deletion and b\t\t1 is still too wide: 5.6 to 5.10 widened, and b was lost.
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'id\nb\t\nb\t\t1\n')
	before = TSVZ_old.readTabularFile(p, strict=True, verbose=False)
	assert 'b' in before
	err = io.StringIO()
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
		t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
		t.hardMapToFile() if route == 'hardMapToFile' else t.rewrite(force=True)
		t.close()
	assert _bytes(p).startswith(b'id\n') and 'not widened' in err.getvalue()
	assert TSVZ_old.readTabularFile(p, strict=True, verbose=False) == before
	assert TSVZ.readTabularFile(p, header='id\tv', strict=False, verbose=False)['b'] == ['b', '', '1']


@pytest.mark.parametrize('text, written', [
	(b'id\nb\t\nb\t1\n', b'id\tv\nb\t1\n'),  # (a later line as wide as the header gives b a value 3.39's strict reader takes)
	(b'id\nb\t\nb\t\t1\nb\t2\n', b'id\tv\nb\t\t1\nb\t2\n'),
])
def test_a_widening_still_goes_when_a_later_line_no_wider_than_the_header_gives_the_key_a_value(tmp_path, text, written):
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	t = TSVZ.TSVZed(p, header='id\tv', verbose=False, append_check_delay=60, rewrite_on_load=False)
	t.hardMapToFile()
	t.close()
	assert _bytes(p) == written
	assert TSVZ_old.readTabularFile(p, strict=True, verbose=False)['b'] == ['b', '2' if b'b\t2' in text else '1']


@pytest.mark.parametrize('defaults', [[D_, 'P'], [D_, 'P', 'Q']])
def test_a_set_and_a_delete_in_a_one_column_file_under_wider_defaults_leave_one_line(tmp_path, defaults):
	# 5.10 kept the deleted key's value line as well as the c\t that marks it (2,003 lines after 1,000 rounds; 5.9: 1,003):
	# 3.39's strict reader takes c\t alone at one column, 5.5's both, and the collapse needed both or neither. It needs now
	# that each reader that takes the first line takes the last, and that no other key's row lies between for a reader
	# that takes the last alone.
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'a\nb\nc\t1\n')
	before = _every_view(p, 'a', '', defaults, without=('c',))
	t = TSVZ.TSVZed(p, defaults=list(defaults), verbose=False, append_check_delay=60, rewrite_on_load=False)
	try:
		del t['c']
		t.hardMapToFile()
		for n in range(200):
			t['k%d' % n] = ['k%d' % n, str(n)]
			t.commitAppendToFile()
			del t['k%d' % n]
			t.hardMapToFile()
	finally:
		t.close()
	# (one line per deleted key: the approved "A row deleted from a one-column file ... stays as its key"; with three cells
	# the deletion is wider than c\t1, and the two stay)
	assert _bytes(p).startswith(b'a\nb\nc\t\n' if len(defaults) == 2 else b'a\nb\nc\t1\nc\t\t\n')
	assert len(_lines(_bytes(p))) <= 200 + 5
	assert _every_view(p, 'a', '', defaults, without=['c'] + ['k%d' % n for n in range(200)]) == before


@pytest.mark.parametrize('text', [
	b'a\nb\nc\t1\nd\nc\t\n',  # (3.39's strict reader takes d, then c\t: c after d to it)
	b'a\nc\t1\nd\nc\t\nd\t\n',
])
def test_the_collapse_keeps_a_key_after_the_rows_a_strict_reader_took_before_it(tmp_path, text):
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	defaults = [D_, 'P']
	before = _planned_views(p, 'a', '', defaults)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, defaults=list(defaults))
	assert _planned_views(p, 'a', '', defaults) == before


def test_the_compaction_applies_a_defaults_line_wider_than_the_count_as_339_does(tmp_path):
	# 3.39 cuts a #_defaults_# line to its count and fills it from the defaults in effect; when no value is left, it is
	# strict again, and drops b\t9\t (three cells at two). 5.10 kept it lenient and dropped b\t5\t, the line it took last.
	text = b'id\tv\nb\t1\t\nb\tX\nb\t5\t\n#_defaults_#\t\tP\nb\t9\t\n'
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	defaults = [D_, '', 'Q']
	before = _planned_views(p, 'id\tv', 'id\tv', defaults)
	assert TSVZ_old.readTabularFile(p, header='id\tv', defaults=list(defaults), strict=True, verbose=False)['b'] == ['b', '5']
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, header='id\tv', defaults=list(defaults))
	assert _bytes(p) == text
	assert _planned_views(p, 'id\tv', 'id\tv', defaults) == before


@pytest.mark.parametrize('text, defaults', [
	(b'a\nb\t1\n#_defaults_#\tP\nb\t2\t3\nb\t4\n', [D_, 'Q']),  # (a defaults line at one column: 3.39 cuts it to its key)
	(b'id\tv\tw\nb\t1\n#_defaults_#\t\t\tR\nb\t2\nb\t3\t4\n', [D_, 'P', 'Q']),
	(b'id\tv\nb\t1\t2\n#_defaults_#\tP\nb\t3\t4\n#_defaults_#\t\t\nb\t5\t6\nb\t7\n', [D_, '', 'Q']),
])
def test_the_compaction_keeps_what_339s_strict_reader_takes_after_a_defaults_line(tmp_path, text, defaults):
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)
	line1 = text.split(b'\n')[0].decode()
	header = line1 if line1.startswith('id') else ''
	before = _planned_views(p, line1, header, defaults)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, header=header, defaults=list(defaults))
	assert _planned_views(p, line1, header, defaults) == before


@pytest.mark.parametrize('door', ['scrub', 'rewrite'])
def test_a_scrub_keeps_the_order_for_readers_given_its_correct_column_num(tmp_path, door):
	# A scrub given correctColumnNum and a header of another width compacted at the header's width alone: b\tP\t1, b's
	# place for a reader at two columns (where the lone b is a deletion), went as superseded, and that reader read a
	# before b. The count given is planned as one more reader. (A TSVZed given the count did the same at a rewrite; the
	# store itself reads at the file's count and kept its order, readTabularFile given its arguments did not.)
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'a\nb\nb\tP\t1\na\t1\tP\nb\t1\t2\t3\n')
	kwargs = dict(header='a', defaults=[D_, 'P'], correctColumnNum=2)

	def views():
		out = []
		for mod in (TSVZ, TSVZ_old):
			for strict in (True, False):
				for count in (2, -1):
					read = dict(kwargs, defaults=list(kwargs['defaults']), correctColumnNum=count, strict=strict, verbose=False)
					with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
						out.append(list(mod.readTabularFile(p, **read).items()))
		return out
	before = views()
	assert [list(rows) for rows in before[:1]] == [[('b', ['b', '1', '2', '3']), ('a', ['a', '1', 'P'])]]
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'scrub':
			TSVZ.scrubTabularFile(p, **dict(kwargs, defaults=list(kwargs['defaults'])))
		else:
			t = TSVZ.TSVZed(p, verbose=False, append_check_delay=60, rewrite_on_load=False,
							**dict(kwargs, defaults=list(kwargs['defaults'])))
			assert list(t) == ['b', 'a']
			t.hardMapToFile()
			t.close()
	assert _bytes(p).startswith(b'a\nb\nb\tP\t1\n')
	assert views() == before


def test_a_correct_column_num_as_wide_as_the_scrubs_count_adds_no_reader():
	lines = _lines(b'id\tv\na\t1\nb\t2\t3\n')
	assert TSVZ._legacyCompactReaders(lines, 2, True, [], '\t', 'utf8', True, (2,)) == \
		TSVZ._legacyCompactReaders(lines, 2, True, [], '\t', 'utf8', True)
	assert (3, True, True, []) in TSVZ._legacyCompactReaders(lines, 2, True, [], '\t', 'utf8', True, (3, -1))


@pytest.mark.parametrize('defaults', [[D_, 'P', 'Q'], [D_, 'P']])
def test_a_scrub_given_a_count_keeps_what_a_reader_given_that_count_and_no_defaults_takes(tmp_path, defaults):
	# A reader given correctColumnNum and no defaults reads at the count, not at the file's: it is the twin of the scrub's
	# own reader, planned at the count also when the scrub reads at it (5.11 review). 3.39's strict reader at two takes
	# c\t2 alone; the scrub's own reader (lenient under the defaults) and the twin at the file's three do not need it.
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'x\t1\t2\nc\t1\t\nc\t2\nc\t\t2\n' if len(defaults) == 2 else b'c\t1\t\nc\t2\nc\t\t2\n')
	before = dict(TSVZ_old.readTabularFile(p, correctColumnNum=2, strict=True, verbose=False))
	assert before['c'] == ['c', '2']
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, defaults=list(defaults), correctColumnNum=2)
	assert dict(TSVZ_old.readTabularFile(p, correctColumnNum=2, strict=True, verbose=False)) == before


def test_the_compaction_keeps_every_readers_view_of_random_files_under_defaults(tmp_path):
	"""5.11's collapse and defaults rules on random small files: a scrub given each of several defaults and headers leaves
	every reader (this version's and 3.39's readTabularFile, strict and loose, given no header, line 1 or the scrub's,
	with no defaults and with the scrub's; and a TSVZed) reading the same rows in the same order."""
	rng = random.Random(511)
	p = str(tmp_path / 'f.tsv')
	pool = ['a', 'b', 'c', 'c\t1', 'c\t', 'c\t1\t2', 'c\t\t2', 'b\t1', 'b\t', 'b\t1\t2', 'd', 'd\t1',
			'#_defaults_#\tP', '#_defaults_#\t\tQ', '#_defaults_#', '#_defaults_#\t\t', '# n']
	firsts = [None, 'a', 'id', 'id\tv', 'id\tv\tw', 'c\t1']
	shrunk = 0
	for _ in range(250):
		first = rng.choice(firsts)
		lines = ([first] if first else []) + [rng.choice(pool) for _ in range(rng.randint(2, 6))]
		text = ('\n'.join(lines) + '\n').encode()
		line1 = lines[0]
		header = rng.choice(['', line1 if line1.startswith('id') else '', 'id\tv'])
		defaults = rng.choice([None, [D_, 'P'], [D_, '', 'Q'], [D_, 'P', '']])
		_touch(p, text)
		before = _planned_views(p, line1, header, defaults)
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			try:
				TSVZ.scrubTabularFile(p, header=header, defaults=list(defaults) if defaults else ..., strict=False)
			except Exception:
				continue
		shrunk += len(_bytes(p)) < len(text)
		assert _planned_views(p, line1, header, defaults) == before, (text, header, defaults, _bytes(p))
	assert shrunk > 50


def test_a_count_given_with_valued_defaults_adds_no_twin_where_every_valued_line_is_as_wide():
	# (5.11 review: a scrub given correctColumnNum equal to its width and defaults with a value planned a reader given the
	# count and no defaults even where no line differs from the count, and ran the multi-reader path: 1.37 times the time of
	# 5.10 on 200,000 rows for the same bytes. The twin is needed only where a line with a value is not exactly that wide.)
	lines = _lines(b'id\tv\na\t1\nb\t2\n#_defaults_#\tP\nc\t\n')
	assert TSVZ._legacyCompactReaders(lines, 2, True, [D_, 'P'], '\t', 'utf8', True, (2,)) == \
		TSVZ._legacyCompactReaders(lines, 2, True, [D_, 'P'], '\t', 'utf8', True)
	lines = _lines(b'id\tv\na\t1\nb\t2\t3\n#_defaults_#\tP\n')
	assert (2, True, True, ()) in TSVZ._legacyCompactReaders(lines, 2, True, [D_, 'P'], '\t', 'utf8', True, (2,))


# --------------------------------------------------------------------------
# 5.12: the two entries deferred from 5.11 (docs/limitations.md)
# --------------------------------------------------------------------------
@pytest.mark.parametrize('door', ['zed', 'cli', 'lite'])
@pytest.mark.parametrize('text, written', [
	# (the deferred case: a, which no row with a value before the place names)
	(b'd\tX\nc\nd\t1\na\t1\n', b'd\tX\nd\nd\t1\na\t1\n'),
	# (a key whose later line holds no value, tried first in 5.11, comes first to those readers as well)
	(b'd\tX\nc\nd\t1\na\n', b'd\tX\nd\nd\t1\na\n'),
	(b'd\tX\nc\nd\t1\na\t\n', b'd\tX\nd\nd\t1\na\t\n'),
])
def test_line_1s_key_stands_in_first_so_readers_given_the_header_keep_the_order(tmp_path, door, text, written):
	# 5.10 and 5.11 let a stand in for c: d\tX\na\nd\t1\na\t1\n, and a reopened store and every reader given the header,
	# which count from the place, listed a, d where memory lists d, a. Line 1's key is tried first now, its next line coming
	# first after the place and as wide as line 1: those readers read d there as they read that line before, and line 1's
	# readers read d deleted and taken back at once.
	p = str(tmp_path / 'f.tsv')
	H = 'd\tX\tz'
	kwargs = {'strict': False} if door == 'lite' else {}
	readers = _every_reader(H, 'd\tX')
	_touch(p, text)
	before = {name: read(p) for name, read in readers}
	mem = _delete_reads_as_before(p, text, 'c', written, H, door, None, **kwargs)
	assert mem is None or list(mem) == ['d', 'a']
	for name, read in readers:
		if before[name] is not None:
			assert list(read(p)) == [key for key in before[name] if key != 'c'], name
	t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, createIfNotExist=False, rewrite_on_load=False)
	try:
		assert list(t) == ['d', 'a']
	finally:
		t.close()


def test_a_scrub_keeps_what_a_reader_given_no_header_and_its_defaults_takes_after_a_line_1_of_one_cell(tmp_path):
	# 5.11 planned the reader given no header and the scrub's defaults at line 1's one cell (the one-column rule), where it
	# reads at the defaults' three: c\t2\t, the last line it takes of c, went, and it read c as [c, X, ''] where it read
	# [c, 2, '']. It is planned at the defaults' count too now, as a scrub at one column planned it.
	p = str(tmp_path / 'f.tsv')
	text = b'a\nc\tX\nc\t2\n#_defaults_#\t\t\t\nc\t2\t\nc\t1\n'
	defaults = [D_, 'P', '']
	_touch(p, text)

	def views():
		out = []
		for mod in (TSVZ, TSVZ_old):
			for s in (True, False):
				for h in ('', 'a'):
					for d in (None, defaults):
						kwargs = dict(header=h, strict=s, verbose=False)
						if d:
							kwargs['defaults'] = list(d)
						with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
							out.append((mod.__name__, s, h, bool(d), list(mod.readTabularFile(p, **kwargs).items())))
		return out
	before = views()
	assert ('TSVZ', True, '', True, [('c', ['c', '2', ''])]) in before
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, header='id\tv', defaults=list(defaults), correctColumnNum=2)
	assert _bytes(p) == b'a\nc\tX\n#_defaults_#\t\t\t\nc\t2\t\nc\t1\n'
	assert views() == before


def test_a_line_1_of_one_cell_plans_the_reader_given_no_header_and_the_defaults_at_their_count():
	defaults = [D_, 'P', '']
	lone = _lines(b'a\nc\tX\nc\t2\n')
	reset = _lines(b'#_defaults_#\nc\tX\nc\t2\n')
	for lines, widths in ((lone, (1, 2)), (reset, (1, 2, 3))):
		for width in widths:
			readers = TSVZ._legacyCompactReaders(lines, width, True, defaults, '\t', 'utf8', False)
			assert (3, False, False, defaults) in readers and (1, False, False, defaults) in readers, (lines, width)
			assert len(readers) == len({(w, c, m, tuple(d)) for w, c, m, d in readers}), readers
	# (a lone key at the caller's count, the defaults': it is a deletion of a key not yet read to that reader, which then
	# reads every line as the caller's reader does; a plan of its own kept lines no reader needs)
	assert (3, False, False, defaults) not in TSVZ._legacyCompactReaders(lone, 3, True, defaults, '\t', 'utf8', False)
	# (nor after a bare #_defaults_#, which leaves it as a reader given none, at the caller's count where every line with a
	# value is as wide as that count, or the defaults hold none: a strict reader there takes what a lenient one takes)
	wide = _lines(b'#_defaults_#\nc\tX\t1\nc\t2\t\n')
	assert (3, False, False, defaults) not in TSVZ._legacyCompactReaders(wide, 3, True, defaults, '\t', 'utf8', False)
	assert (3, False, False, [D_, '', '']) not in TSVZ._legacyCompactReaders(reset, 3, True, [D_, '', ''], '\t', 'utf8', False)
	assert (3, False, False, [D_, '', '']) in TSVZ._legacyCompactReaders(reset, 2, True, [D_, '', ''], '\t', 'utf8', False)
	# (a line 1 of two cells: line 1's reader given the defaults is listed at their count already, once)
	readers = TSVZ._legacyCompactReaders(_lines(b'a\t1\nc\tX\n'), 2, True, defaults, '\t', 'utf8', False)
	assert readers.count((3, False, False, defaults)) == 1


@pytest.mark.parametrize('door', ['scrub', 'rewrite'])
def test_a_compaction_keeps_what_a_strict_reader_given_no_header_and_its_defaults_takes_after_a_bare_defaults_line_1(tmp_path, door):
	# (found building 5.12) A bare #_defaults_# on line 1 resets the defaults of a reader given no header, which then reads
	# at their count strictly: c\t2\t is the only line of c it takes. 5.11 planned that reader at one column only, and a
	# scrub given the header id\tv and those defaults, or a TSVZed given them that rewrites, kept only c\t3: c was lost to it.
	p = str(tmp_path / 'f.tsv')
	defaults = [D_, 'P', '']
	_touch(p, b'#_defaults_#\nc\t1\nc\t2\t\nc\t3\n')
	before = {mod.__name__: dict(mod.readTabularFile(p, defaults=list(defaults), strict=True, verbose=False))
			  for mod in (TSVZ, TSVZ_old)}
	assert before['TSVZ'] == {'c': ['c', '2', '']}
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'scrub':
			TSVZ.scrubTabularFile(p, header='id\tv', defaults=list(defaults))
		else:
			t = TSVZ.TSVZed(p, header='id\tv', defaults=list(defaults), verbose=False, append_check_delay=60, rewrite_on_load=False)
			t._call(t.hardMapToFile)
			t.close()
	for mod in (TSVZ, TSVZ_old):
		assert dict(mod.readTabularFile(p, defaults=list(defaults), strict=True, verbose=False)) == before[mod.__name__]


@pytest.mark.parametrize('door', ['scrub', 'rewrite'])
@pytest.mark.parametrize('text, H, defaults, strict, readers', [
	(b'a\t1\na\t\t1\nd\t1\n\na\t1\t2\n', '', [D_, '', ''], False,
	 [dict(header='a\t1', strict=s, defaults=d) for s in (True, False) for d in (None, [D_, '', ''])]),
	(b'a\t1\nb\t1\nc\t2\t\n#_defaults_#\tP\nd\t\nc\t2\tX\n#_defaults_#\nc\t1\n', 'a\t1', [D_, ''], True,
	 [dict(strict=True, correctColumnNum=3, header=h, defaults=d) for h in (None, 'a\t1') for d in (None, [D_, ''])])],
						 ids=['line 1 for a header', 'a count of 3'])
def test_a_compaction_keeps_a_strict_readers_first_line_of_a_key_that_a_reader_given_other_arguments_needs(
		tmp_path, door, text, H, defaults, strict, readers):
	# The 5.15 plan's item 8 kept a strict reader's first line of a key only where that reader takes a row between it and
	# its last. The random differential found readers given other arguments than the writer's that the rule moved: one
	# given line 1 for its header where the writer was given none (a, d became d, a), and one given a count of 3 that the
	# writer was not given (c lost its X). 5.14 kept the line; so does 5.15 (docs/limitations.md: the deferral).
	p = str(tmp_path / 'f.tsv')
	_touch(p, text)

	def views():
		out = []
		for mod in (TSVZ, TSVZ_old):
			for k in readers:
				k = {name: value for name, value in k.items() if value is not None}
				try:
					with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
						out.append(list(mod.readTabularFile(p, verbose=False, **k).items()))
				except Exception as e:
					out.append(type(e).__name__)
		return out
	before = views()
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		if door == 'scrub':
			TSVZ.scrubTabularFile(p, header=H, defaults=list(defaults), strict=strict)
		else:
			t = TSVZ.TSVZed(p, header=H, defaults=list(defaults), strict=strict, verbose=False, append_check_delay=60,
							createIfNotExist=False, rewrite_on_load=False)
			t._call(t.hardMapToFile)
			t.close()
	assert views() == before


def test_after_line_1s_key_stands_in_a_rewrite_widens_and_keeps_the_order_where_5_11_refused(tmp_path):
	# (5.11: a stood in, and its later line is wider than the header, so a store's rewrite refused the widening (Q-C) and
	# the order a, d stayed for every reader given the header. With d standing in, the rewrite widens line 1.)
	p = str(tmp_path / 'f.tsv')
	H = 'd\tX\tz'
	_touch(p, b'd\tX\nc\nd\t1\na\t1\t2\t3\n')
	assert _run('--x-header', H, 'delete', p, 'c')[0] == 0
	assert _bytes(p) == b'd\tX\nd\nd\t1\na\t1\t2\t3\n'
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
		t.hardMapToFile()
		t.close()
	assert _bytes(p) == b'd\tX\tz\nd\t1\t\na\t1\t2\t3\n'
	for mod in (TSVZ, TSVZ_old):
		assert list(mod.readTabularFile(p, header=H, strict=False, verbose=False)) == ['d', 'a']


# --------------------------------------------------------------------------
# 5.14: the compaction entries deferred from 5.12 (docs/limitations.md)
# --------------------------------------------------------------------------
def test_a_one_column_compaction_given_the_defaults_count_plans_that_reader_once():
	# The one-column rule's branch and the loop over the counts given each listed the reader at the defaults' count.
	for consumed in (True, False):
		readers = TSVZ._legacyCompactReaders([b'a', b'c'], 1, consumed, [D_, 'P'], '\t', 'utf8', False, (2,))
		assert readers.count((2, consumed, False, [D_, 'P'])) == 1, readers
		assert len(readers) == len({(w, c, m, tuple(d)) for w, c, m, d in readers}), readers


def test_a_compaction_moves_a_line_up_where_a_later_deletion_ends_the_other_readers_life_of_the_key(tmp_path):
	# 5.12's agrees() took a key's last line moved up into its first line's place only where the deletion that ends the
	# other reader's life of the key was that line itself. Here the one-column plans move the second b\t up into b\tX's
	# place, and the reader given no header and the defaults (three columns) reads b deleted at the first b\t: the move was
	# refused and every line kept. A later deletion of the key, with no row of it between, reads the same to that reader.
	p = str(tmp_path / 'f.tsv')
	text = b'id\nb\tX\nb\t\nb\t\na\t1\t\tX\na\t2\t\t2\n#_defaults_#\n'
	defaults = [D_, 'P', 'Q']
	_touch(p, text)
	before = _planned_views(p, 'id', 'a', defaults)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		TSVZ.scrubTabularFile(p, header='a', defaults=list(defaults), correctColumnNum=2)
	assert _bytes(p) == b'id\nb\t\na\t2\t\t2\n#_defaults_#\n'  # (5.11's bytes; 5.12 kept b\tX and both b\t lines)
	assert _planned_views(p, 'id', 'a', defaults) == before


def test_a_delete_commit_moves_a_lone_key_up_past_its_later_deletion(tmp_path):
	# (the delete door: the store given q reads a\na as a row and its value, and the readers that count from line 1 read
	# both as deletions of a key they never had; 5.12 kept the pair)
	p = str(tmp_path / 'f.tsv')
	mem = _delete_reads_as_before(p, b'd\tX\nc\nd\t1\na\na\n', 'c', b'd\tX\nd\nd\t1\na\n', 'q', 'zed')
	assert list(mem) == ['d', 'a']


def _store_order_after_delete(p, text, H, key):
	"""(memory's keys after a TSVZed given ``H`` deletes ``key`` and commits, a reopened store's keys)."""
	_touch(p, text)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
		del t[key]
		t.commitAppendToFile()
		mem = list(t)
		t.close()
		t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
		again = list(t)
		t.close()
	return mem, again


def _counted_one(p):
	"""3.39's strict readTabularFile given a count of one and no header: it takes only the one-cell lines of a file."""
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		return list(TSVZ_old.readTabularFile(p, strict=True, verbose=False, correctColumnNum=1))


def _deleted_by_a_store(p, text, H, key):
	_touch(p, text)
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZed(p, header=H, verbose=False, append_check_delay=60, rewrite_on_load=False)
		del t[key]
		t.commitAppendToFile()
		t.close()
	return _bytes(p)


@pytest.mark.parametrize('door', ['zed', 'cli', 'lite'])
@pytest.mark.parametrize('H', ['q', 'd\tX\tz'])
@pytest.mark.parametrize('defaults_line', [b'#_defaults_#\t\tQ', b'#_defaults_#\tP', b'#_defaults_#\tP\nnote\n#_defaults_#\t\tQ'])
def test_line_1s_key_stands_in_past_a_defaults_line_that_holds_a_value(tmp_path, door, H, defaults_line):
	# 5.12 tried line 1's key only where its next line came first after the place, so with a defaults line between, a stood
	# in (d\tX\na\n#_defaults_#\t\tQ\nd\t1\na\n), and a reopened store and the loose readers given the header listed a, d.
	# Past a defaults line whose first value is in its second cell, or in its third after a line 1 of two cells, every reader
	# that took line 1 takes a line as wide (3.39 cuts a defaults line to its count and keeps that value), so line 1's key
	# stands in (a first value that comes later: test_line_1s_key_does_not_stand_in_past_a_defaults_line_3_39_turns_strict_at).
	p = str(tmp_path / 'f.tsv')
	text = b'd\tX\nc\n' + defaults_line.replace(b'note', b'# note') + b'\nd\t1\na\n'
	kwargs = {'strict': False} if door == 'lite' else {}
	written = text.replace(b'\nc\n', b'\nd\n', 1)
	_delete_reads_as_before(p, text, 'c', written.replace(b'# note\n', b'') if door == 'zed' else written, H, door, None, **kwargs)
	assert _store_order_after_delete(p, text, H, 'c') == (['d', 'a'], ['d', 'a'])
	assert _counted_one(p) == ['d', 'a']  # (the approved 3.39 entry: that reader shows line 1's key)


def test_a_reset_between_the_place_and_line_1s_key_keeps_5_12s_stand_in(tmp_path):
	# A defaults line with no value resets a reader's defaults: a strict reader given no header and defaults of three cells
	# with a value takes d\tX (they fill it) and not d\t1 after the reset, so a stand-in of d would lose d for it.
	p = str(tmp_path / 'f.tsv')
	text = b'd\tX\nc\n#_defaults_#\t\nd\t1\na\n'
	strict = [functools.partial(mod.readTabularFile, strict=True, verbose=False, defaults=[D_, 'P', 'Q']) for mod in (TSVZ, TSVZ_old)]
	_touch(p, text)
	assert all('d' in read(p) for read in strict)
	assert _run('--x-header', 'q', 'delete', p, 'c')[0] == 0
	assert _bytes(p) == b'd\tX\na\n#_defaults_#\t\nd\t1\na\n'
	assert all('d' in read(p) for read in strict)


@pytest.mark.parametrize('door', ['zed', 'cli', 'lite'])
@pytest.mark.parametrize('H', ['q', 'd\tX\tz'])
def test_the_first_row_after_the_place_stands_in_so_readers_given_the_header_keep_the_order(tmp_path, door, H):
	# 5.11 and 5.12 let a stand in for c (a key whose later line holds no value): d\tX\na\nb\t1\t2\na\n, and a reopened store
	# and every loose reader given the header, which count from the place, listed a, b where memory lists b, a. The first
	# row after the place stands in now, before a later key without a value: those readers read b there first, as they
	# read b\t1\t2 first before, and the readers that count from line 1 read it as the deletion of a key not yet read.
	p = str(tmp_path / 'f.tsv')
	text = b'd\tX\nc\nb\t1\t2\na\n'
	kwargs = {'strict': False} if door == 'lite' else {}
	_delete_reads_as_before(p, text, 'c', b'd\tX\nb\nb\t1\t2\na\n', H, door, None, **kwargs)
	assert _store_order_after_delete(p, text, H, 'c') == (['b', 'a'], ['b', 'a'])
	# (what it costs: 3.39's strict reader given a count of one, which takes only one-cell lines, shows b, as it shows line
	# 1's key where that stands in: the approved 3.39 entry's kind)
	assert _counted_one(p) == ['b', 'a']


def test_without_a_line_1_of_two_cells_the_first_row_after_the_place_does_not_stand_in(tmp_path):
	# (no header: the place is line 1, and 3.39's strict reader given none counts from it at one column and would gain b;
	# a line 1 of one cell: its readers read the stand-in as a row too. 5.12's stand-in stays in both.)
	p = str(tmp_path / 'f.tsv')
	assert _deleted_by_a_store(p, b'c\nb\t1\t2\na\n', '', 'c') == b'a\nb\t1\t2\na\n'
	assert _deleted_by_a_store(p, b'id\nc\nb\t1\t2\na\n', 'id\tv', 'c') == b'id\na\nb\t1\t2\n'  # (the commit compacts a\na)




def test_line_1s_key_does_not_stand_in_past_a_defaults_line_3_39_turns_strict_at(tmp_path):
	# 3.39 cuts a defaults line to its count. Given a count below the cell of the line's first value, and defaults whose
	# values all lie beyond that count (so it reads leniently and takes line 1), it holds no value after the line, turns
	# strict and drops a row of line 1's key that is not as wide as its count: a stand-in of d would lose d for it.
	p = str(tmp_path / 'f.tsv')
	for text, count, defaults in ((b'd\tX\tW\nc\n#_defaults_#\t\t\tR\nd\t1\t2\n', 2, [D_, '', 'Q']),
								  (b'd\tX\tW\nc\n#_defaults_#\t\tQ\nd\t1\t2\n', 2, [D_, '', 'Q']),
								  (b'd\tX\nc\n#_defaults_#\t\t\tR\nd\t1\na\n', 3, [D_, '', '', 'R'])):
		def read(p, count=count, defaults=defaults):  # (3.39 changes the defaults list it is given: a new one each read)
			return TSVZ_old.readTabularFile(p, strict=True, verbose=False, correctColumnNum=count, defaults=list(defaults))
		_touch(p, text)
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			assert 'd' in read(p)
		assert _run('--x-header', 'q', 'delete', p, 'c')[0] == 0
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			assert 'd' in read(p), _bytes(p)


@pytest.mark.parametrize('reset', [b'#_defaults_#\t', b'#_defaults_#\t\t'])
def test_the_first_row_of_another_key_stands_in_past_a_reset(tmp_path, reset):
	# (a reset stops line 1's key's search, not another key's: its stand-in deletes a key no reader that counts from line 1
	# has read, whatever its defaults)
	p = str(tmp_path / 'f.tsv')
	text = b'd\tX\nc\n' + reset + b'\nb\t1\t2\na\n'
	_delete_reads_as_before(p, text, 'c', text.replace(b'\nc\n', b'\nb\n', 1), 'q', 'cli', None)
	assert _store_order_after_delete(p, text, 'q', 'c') == (['b', 'a'], ['b', 'a'])


@pytest.mark.parametrize('text, header, defaults, once', [
	(b'b\nc\nc\t2\nc\n', '', [D_, 'P'], b'b\nc\n'),
	(b'c\na\na\tX\t2\na\n', '', [D_, ''], b'c\na\n'),
	(b'id\tv\na\na\tX\na\n', 'id\tv\tw', None, b'id\tv\na\n'),
	(b'id\na\nb\tX\na\nb\t\n', '', [D_, 'P'], b'id\na\nb\t\n'),
	(b'id\na\t1\t1\nb\t\nd\tX\nb\tX\nd\tX\nb\t\nd\t\n', 'id\tz', [D_, 'P'], b'id\na\t1\t1\nb\t\nd\t\n'),
])
def test_a_scrub_leaves_nothing_for_a_second_scrub_where_it_weighed_a_later_deletion(tmp_path, text, header, defaults, once):
	# 5.14's agrees() takes a lone key's last line up into its first line's place past a later deletion of the key, where
	# the other reader reads no row of the key between them. Either way that goes, a second scrub then dropped more, where
	# 5.13 wrote the first scrub's bytes and stayed there. Refused (the first three: the other reader reads c\t2 between):
	# the pass drops that row, dead to both readers, and only the next finds the move free (b\nc\nc\n, then b\nc\n).
	# Taken (the fourth): the second a goes, which lay between b's lines, and only the next pass moves b's last line up
	# (id\na\nb\tX\nb\t\n, then id\na\nb\t\n). The fifth is both, one after the other. The compaction runs the pass
	# again itself.
	p = str(tmp_path / 'f.tsv')
	kwargs = dict(header=header, strict=False)
	if defaults:
		kwargs['defaults'] = list(defaults)
	line1 = text.split(b'\n')[0].decode()
	_touch(p, text)
	before = _planned_views(p, line1, header, defaults)
	for _ in range(2):  # (the second scrub changes nothing)
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			TSVZ.scrubTabularFile(p, **kwargs)
		assert _bytes(p) == once
		assert _planned_views(p, line1, header, defaults) == before


def test_a_pass_that_weighed_a_later_deletion_asks_for_another():
	# (the pass itself: refusing the move, then taking it, it says another pass can drop more; the third weighs nothing)
	args = (1, False, [D_, 'P'], '\t', 'utf8', False)
	lines, again = TSVZ._legacyCompactOnce([b'b', b'c', b'c\t2', b'c'], *args)
	assert (lines, again) == ([b'b', b'c', b'c'], True)
	assert TSVZ._legacyCompactOnce(lines, *args) == ([b'b', b'c'], True)
	assert TSVZ._legacyCompactOnce([b'b', b'c'], *args) == ([b'b', b'c'], False)
	assert TSVZ._legacyCompact([b'b', b'c', b'c\t2', b'c'], *args) == [b'b', b'c']


def test_a_rewrite_leaves_nothing_for_a_second_rewrite_where_it_weighed_a_later_deletion(tmp_path):
	# (the same through a TSVZed rewrite: 5.14 before this wrote id\tv\na\na\n, and id\tv\na\n at the next rewrite)
	p = str(tmp_path / 'f.tsv')
	_touch(p, b'id\tv\na\na\tX\na\n')
	with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZed(p, header='id\tv\tw', strict=False, verbose=False, append_check_delay=60, rewrite_on_load=False)
		try:
			t.hardMapToFile()
			first = _bytes(p)
			t.hardMapToFile()
			second = _bytes(p)
		finally:
			t.close()
	assert first == second == b'id\tv\na\n'


# --------------------------------------------------------------------------
# 5.18: get_file_obj() and release_file_obj()'s clean-up, a TSVZedLite's .tsvz append, a TSVZClient in a forked child
# --------------------------------------------------------------------------
#: ARGV: TSVZ's directory, the file (.tsv, or .tsv.gz), KIND, NAME, HOW. A running store holding a. KIND release: the
#: program holds the file (get_file_obj: 'ab', or 'a' for .tsv.gz, where the file handed out is a text writer over the
#: locked one), writes k and lets go of it (release_file_obj); KIND except: get_file_obj('ab') of the .tsv.gz, whose codec
#: writer fails (OSError), so its except clause lets go of the lock. A KeyboardInterrupt is raised at the clean-up's call
#: of TSVZ.NAME, once, on the main thread: HOW in as the call begins; after, just after it returned (where a real signal
#: lands from Python 3.11, at the end of the CALL); popped, for _unlockFile, with its _HELD entry gone and the lock not let
#: go of yet. NAME entry, or gap: a KeyboardInterrupt at release_file_obj()'s entry, or just after get_file_obj()'s
#: writeLock.acquire() returned (a settrace call or line event), the known limitation and the 5.20 deferral. The program
#: catches it and goes on. Printed, as JSON: how the call ended, whether the cut was made, writeLock and _fileObjHeld after
#: it, another process's appendTabularFile of o ('returned' or 'hung', 10 s; 'not tried' for NAME entry), the store's next commit
#: of z ('returned' or 'hung': 10 s, 3 s where a hang is what the case pins), and the file's keys.
_A_CTRL_C_IN_THE_FILE_OBJ_CLEAN_UP = r"""
import errno, json, os, signal, subprocess, sys, threading
sys.path.insert(0, sys.argv[1])
import TSVZ
p, kind, name, how = sys.argv[2:6]
t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
t['a'] = ['a', '1']
t.commitAppendToFile()
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
signal.signal(signal.SIGALRM, alarm)
main = threading.get_ident()
state = {'armed': False, 'cut': False}
def cutHere():
	if state['armed'] and not state['cut'] and threading.get_ident() == main:
		state['cut'] = True
		return True
	return False
if name in ('entry', 'gap'):
	import inspect
	target = 'release_file_obj' if name == 'entry' else 'get_file_obj'
	source, start = inspect.getsourcelines(TSVZ.TSVZed.get_file_obj)
	acquired = start + [line.strip() for line in source].index('self.writeLock.acquire()')
	def local(frame, event, arg):
		if event == 'line' and frame.f_lineno == acquired + 1 and cutHere():
			raise KeyboardInterrupt  # (the line after the acquire: the lock is taken, _fileObjHeld not set yet)
		return local
	def trace(frame, event, arg):
		if event == 'call' and frame.f_code.co_name == target and frame.f_code.co_filename == TSVZ.__file__:
			if name == 'entry':
				if cutHere():
					raise KeyboardInterrupt  # (the function's entry: none of its steps made)
				return None
			return local
		return None
else:
	real = getattr(TSVZ, name)
	def cut(*args, **kwargs):
		if not cutHere():
			return real(*args, **kwargs)
		if how == 'popped':
			TSVZ._HELD.pop(args[0].fileno(), None)
		elif how == 'after':
			real(*args, **kwargs)
		raise KeyboardInterrupt
	setattr(TSVZ, name, cut)
out = 'returned'
try:
	if kind == 'except':
		realWriter = TSVZ._compressedWriter
		def failing(*args, **kwargs):
			state['armed'] = True
			raise OSError(errno.EIO, 'Input/output error')
		TSVZ._compressedWriter = failing
		try:
			t.get_file_obj('ab')
		finally:
			TSVZ._compressedWriter = realWriter
	else:
		text = p.endswith('.gz')
		if name == 'gap':
			state['armed'] = True
			sys.settrace(trace)
		try:
			f = t.get_file_obj('a' if text else 'ab')
		finally:
			sys.settrace(None)
		f.write('k\t1\n' if text else b'k\t1\n')
		state['armed'] = True
		if name == 'entry':
			sys.settrace(trace)
		try:
			t.release_file_obj(f)
		finally:
			sys.settrace(None)
except KeyboardInterrupt:
	out = 'KeyboardInterrupt'
if name not in ('entry', 'gap'):
	setattr(TSVZ, name, real)
# (Left held, not held just now: the writer thread's look at the file after the commit above can come as late as here, and
# holds writeLock for its read. Asked with locked(), the test failed so in up to 1 run in 6 on a busy machine, on 3.14.)
writeLock, held = not t.writeLock.acquire(timeout=3 if name in ('entry', 'gap') else 10), t._fileObjHeld
if not writeLock:
	t.writeLock.release()
code = 'import sys\nsys.path.insert(0, %r)\nimport TSVZ\nTSVZ.appendTabularFile(%r, ["o", "1"], header="id\\tv", verbose=False)\n' % (
	sys.argv[1], p)
other = 'not tried'
if name != 'entry':  # (the entry leaves the file locked: the pin is the commit's wait)
	try:
		subprocess.run([sys.executable, '-c', code], timeout=10, check=True)  # (10 s: the whole test takes under 4 s beside 128 CPU burners on 32 cores, 2026-11-13)
		other = 'returned'
	except subprocess.TimeoutExpired:
		other = 'hung'
t['z'] = ['z', '1']
signal.alarm(3 if name in ('entry', 'gap') else 10)
try:
	t.commitAppendToFile()
	commit = 'returned'
except Hung:
	commit = 'hung'
signal.alarm(0)
keys = sorted(TSVZ.readTabularFile(p, header='id\tv', verbose=False)) if commit == 'returned' else None
print(json.dumps([out, state['cut'], writeLock, held, other, commit, keys]), flush=True)
os._exit(0)  # (a store whose writeLock is left held would wait for it at exit)
"""


def _cut_file_obj_clean_up(tmp_path, suffix, kind, name, how):
	p = str(tmp_path / ('s.tsv' + suffix))
	script = tmp_path / 'cut.py'
	script.write_text(_A_CTRL_C_IN_THE_FILE_OBJ_CLEAN_UP)
	# 60 s: the run takes about a second; only a wait for ever takes this long (the script's alarms end it sooner), on a
	# machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, kind, name, how], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	return json.loads(lines[0]), done.stdout + done.stderr


_CLEAN_UP_CUTS = [(name, how) for name in ('_fsync', 'getFileUpdateTimeNs', '_unlockFile', '_closeUnflushed')
				  for how in ('in', 'after') + (('popped',) if name == '_unlockFile' else ())]


@pytest.mark.skipif(os.name != 'posix', reason='SIGALRM')
@pytest.mark.parametrize('name, how', _CLEAN_UP_CUTS, ids=['-'.join(cut) for cut in _CLEAN_UP_CUTS])
@pytest.mark.parametrize('suffix', ['', '.gz'])
def test_a_ctrl_c_caught_in_release_file_obj_lets_go_of_the_lock_and_the_file(tmp_path, suffix, name, how):
	# A program holds the file (get_file_obj), writes, lets go of it (release_file_obj) and catches a Ctrl-C there. Each
	# step of the clean-up now runs in the finally of the one before, writeLock let go of last: 5.17 left writeLock held at
	# a cut look at the file's time or a cut unlock (329 of 960 real Ctrl-Cs in a tight loop), and the store's next commit,
	# and the one at exit, waited for ever. A cut unlock leaves the lock until the close, which drops it.
	(out, cut, writeLock, held, other, commit, keys), log = _cut_file_obj_clean_up(tmp_path, suffix, 'release', name, how)
	assert cut and out == 'KeyboardInterrupt', log
	assert (writeLock, held, other, commit) == (False, False, 'returned', 'returned'), log
	assert keys == ['a', 'k', 'o', 'z'], log


@pytest.mark.skipif(os.name != 'posix', reason='SIGALRM')
@pytest.mark.parametrize('how', ['in', 'after', 'popped'])
def test_a_ctrl_c_in_get_file_objs_clean_up_after_a_failed_open_lets_go_of_the_lock(tmp_path, how):
	# get_file_obj('ab') of a compressed file whose codec writer fails lets go of the file lock, the files and writeLock in
	# its except clause, each step in the finally of the one before: 5.17's unlock there was unprotected, and a Ctrl-C in it
	# left writeLock held.
	(out, cut, writeLock, held, other, commit, keys), log = _cut_file_obj_clean_up(tmp_path, '.gz', 'except', '_unlockFile', how)
	assert cut and out == 'KeyboardInterrupt', log
	assert (writeLock, held, other, commit) == (False, False, 'returned', 'returned'), log
	assert keys == ['a', 'o', 'z'], log


@pytest.mark.skipif(os.name != 'posix', reason='SIGALRM')
@pytest.mark.parametrize('name', ['entry', 'gap'])
def test_a_ctrl_c_at_release_file_objs_entry_or_get_file_objs_acquire_still_leaves_writelock_held(tmp_path, name):
	# Pins: the known limitation "A Ctrl-C caught as release_file_obj() begins can leave writeLock held" (entry) and the 5.20
	# deferral "A Ctrl-C caught just as get_file_obj() takes writeLock leaves it held" (gap): the store's next commit waits
	# for ever (3 s here). A change that ends one fails here, and its entry changes with it.
	(out, cut, writeLock, held, other, commit, keys), log = _cut_file_obj_clean_up(tmp_path, '', 'release', name, '-')
	assert cut and out == 'KeyboardInterrupt', log
	assert (writeLock, held, commit) == (True, name == 'entry', 'hung'), log


#: ARGV: TSVZ's directory, the file (.tsv or .tsv.gz), MODE. A running store holding a; the program holds the file
#: (get_file_obj(MODE)) and writes k, and lets go of it (release_file_obj) under a profile of the calls that function
#: itself makes: a Python call (the codec writer's close) or a C call (flush, getattr), in order. Printed, as JSON: those
#: names, the keys a fresh read finds, and whether the locked file (the file handed out, or its _tsvzRaw) has _tsvzRaw None.
_RELEASE_FILE_OBJS_OWN_CALLS = r"""
import contextlib, io, json, os, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode = sys.argv[2:4]
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
calls = []
def profile(frame, event, arg):
	if event == 'c_call' and frame.f_code.co_name == 'release_file_obj':
		calls.append(getattr(arg, '__name__', repr(arg)))
	elif event == 'call' and frame.f_back is not None and frame.f_back.f_code.co_name == 'release_file_obj':
		calls.append(frame.f_code.co_name)
f = t.get_file_obj(mode)
marked = vars(getattr(f, '_tsvzRaw', None) or f).get('_tsvzRaw', 'missing') is None  # (the locked file says it holds the lock)
f.write('k\t1\n' if 'b' not in mode else b'id\tv\na\t1\nk\t1\n' if 'w' in mode else b'k\t1\n')
sys.setprofile(profile)
t.release_file_obj(f)
sys.setprofile(None)
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	keys = sorted(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
sys.__stdout__.write(json.dumps([calls, keys, marked]) + '\n')
sys.__stdout__.flush()
os._exit(0)
"""


@pytest.mark.parametrize('suffix', ['', '.gz'])
@pytest.mark.parametrize('mode', ['ab', 'wb', 'a'])
def test_release_file_obj_makes_no_call_before_its_first_step(tmp_path, suffix, mode):
	# release_file_obj() reads the file that holds the lock (_tsvzRaw) as an attribute, not with getattr(): from Python 3.11 a
	# signal lands only at a function's entry, a call or a backward jump, so a Ctrl-C cannot land between the function's
	# entry and its first step (the flush of a plain file, the close of a compressed one's codec writer). 5.18's first
	# round called getattr() there: a cut look left the clean-up the codec's writer to unlock, and it wrote its bytes after
	# the unlock, over another process's write (found by the 5.18 re-review's round 2). A later edit that puts a call back
	# fails here.
	p = str(tmp_path / ('s.tsv' + suffix))
	script = tmp_path / 'calls.py'
	script.write_text(_RELEASE_FILE_OBJS_OWN_CALLS)
	# 60 s: the run takes under a second; only a hang takes this long, on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, mode], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	calls, keys, marked = json.loads(lines[0])
	log = done.stdout + done.stderr
	assert calls[:1] == ['close' if suffix else 'flush'], log
	assert 'getattr' not in calls, log
	assert keys == ['a', 'k'], log
	assert marked, log  # (get_file_obj() marks the file that holds the lock: _tsvzRaw None, read with no call)


#: ARGV: TSVZ's directory, the file (.tsv, .tsv.gz, .tsv.bz2 or .tsv.xz), MODE ('wb' rewrites it: the header, a and rows
#: that fill the codec's buffers; 'r+' (text) goes to the end and writes 20 rows there; 'a' (text, a codec's new member)
#: writes 20 rows), HOW (in or after), SIZE (big: 100 rows of 4,000 hex
#: digits, about 200 KB compressed, past every buffer (128 KiB on Python 3.14); mid: 2,000 rows that compress to about 16 KB,
#: of which nothing is in the file at the cut on Python 3.6 to 3.13). A running store holding a; the program holds the file
#: and writes, and another process's appendTabularFile of o is started, which waits for the store's lock. A KeyboardInterrupt
#: is raised at release_file_obj()'s read of the file's _tsvzRaw (TSVZ.getattr, patched; HOW in, as the call begins; after,
#: just after it returned), once: the 5.18 re-review's round 2 cut, which release_file_obj() no longer makes. The program
#: catches it. _unlockFile is wrapped: once the real unlock returned, it waits for the other process to end (so its row
#: is in the file before the clean-up's next step, whatever the machine's speed) and notes the file's bytes. Printed, as
#: JSON: whether the cut was made, the other process ('returned', 'failed N', 'hung' or 'waiting': the lock was never let
#: go of), the file's [size, hash] when the other process had ended, after the release, and after the held file was
#: dropped and collected, whether the store's next commit returned (5 s), how many of the hold's own rows and of a, o and z
#: a fresh read finds, and the other process's stderr.
_ANOTHER_PROCESSS_WRITE_AS_A_HOLD_IS_LET_GO_OF = r"""
import binascii, builtins, contextlib, gc, hashlib, io, json, os, signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode, how, size = sys.argv[2:6]
def look():
	with open(p, 'rb') as f:
		data = f.read()
	return [len(data), hashlib.sha256(data).hexdigest()[:16]]
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
state = {'armed': False, 'cut': False, 'other': 'waiting', 'sizeOther': None}
def cutting(obj, name, *default):
	if state['armed'] and not state['cut'] and name == '_tsvzRaw':
		state['cut'] = True
		if how == 'in':
			raise KeyboardInterrupt
		builtins.getattr(obj, name, *default)
		raise KeyboardInterrupt
	return builtins.getattr(obj, name, *default)
f = t.get_file_obj(mode)
if mode == 'wb':
	f.write(b'id\tv\na\t1\n')
	if size == 'big':
		rows = [b'n%d\t' % i + binascii.hexlify(os.urandom(2000)) + b'\n' for i in range(100)]
	else:
		rows = [b'n%06d\tvalue %d %s\n' % (i, i * 7919 % 1000003, b'x' * 40) for i in range(2000)]
	f.write(b''.join(rows))
else:
	rows = [b'n%d\t1\n' % i for i in range(20)]
	if 'a' not in mode:
		f.seek(0, 2)  # (an 'a' hold writes at the end; a codec's writer cannot seek)
	f.write(b''.join(rows).decode())
mine = set(row.split(b'\t')[0].decode() for row in rows)
code = 'import sys\nsys.path.insert(0, %r)\nimport TSVZ\nTSVZ.appendTabularFile(%r, ["o", "1"], header="id\\tv", verbose=False)\n' % (
	sys.argv[1], p)
other = subprocess.Popen([sys.executable, '-W', 'ignore', '-c', code], stderr=open(p + '.err', 'w'))
realUnlock = TSVZ._unlockFile
def unlock(fobj):
	realUnlock(fobj)
	if state['armed']:
		try:
			other.wait(20)  # (20 s: its append takes milliseconds once the lock is let go of; only a hang takes this long)
			state['other'] = 'returned' if other.returncode == 0 else 'failed %s' % other.returncode
		except subprocess.TimeoutExpired:
			state['other'] = 'hung'
		state['sizeOther'] = look()
TSVZ._unlockFile = unlock
TSVZ.getattr = cutting
state['armed'] = True
try:
	t.release_file_obj(f)
except KeyboardInterrupt:
	pass
sizeRelease = look()
state['armed'] = False
del TSVZ.getattr
TSVZ._unlockFile = realUnlock
del f
gc.collect()
sizeDrop = look()
if state['other'] == 'waiting':  # (the lock was kept: dropping the hold lets the other process go on)
	try:
		other.wait(20)
	except subprocess.TimeoutExpired:
		other.kill()
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
signal.signal(signal.SIGALRM, alarm)
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	t['z'] = ['z', '1']
	signal.alarm(5)  # (5 s: the commit takes milliseconds; only a lock left held (5.17's) takes this long)
	try:
		t.commitAppendToFile()
		commit = 'returned'
	except Hung:
		commit = 'hung'
	signal.alarm(0)
	keys = set(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
err = open(p + '.err').read() if os.path.exists(p + '.err') else ''
sys.__stdout__.write(json.dumps([state['cut'], state['other'], state['sizeOther'], sizeRelease, sizeDrop, commit,
								 len(mine & keys), len(mine), sorted(keys & {'a', 'o', 'z'}), err[-300:]]) + '\n')
sys.__stdout__.flush()
os._exit(0)  # (a store whose writeLock is left held would wait for it at exit)
"""


@pytest.mark.skipif(os.name != 'posix', reason='fcntl locks')
@pytest.mark.parametrize('how', ['in', 'after'])
@pytest.mark.parametrize('suffix, mode, size', [('.gz', 'wb', 'big'), ('.gz', 'wb', 'mid'), ('', 'r+', 'big'),
										  ('.gz', 'a', 'big'), ('.bz2', 'wb', 'mid'), ('.xz', 'wb', 'mid')],
						 ids=['gz-wb-big', 'gz-wb-mid', 'tsv-r+', 'gz-a', 'bz2-wb-mid', 'xz-wb-mid'])
def test_another_processs_write_made_as_a_hold_is_let_go_of_is_never_written_over(tmp_path, suffix, mode, size, how):
	# A program holds the store's file (a compressed rewrite, or a plain file in text mode 'r+'); another process waits for
	# the lock, and writes its row (appendTabularFile) the moment the release lets go of it. Nothing of the hold's may be
	# written after that unlock: the codec's writer and a text file write at the hold's own offset (not O_APPEND), over that
	# row, though the other process was told it was saved. The Ctrl-C that 5.18's round 1 caught at the release's look at
	# _tsvzRaw left the clean-up the codec's writer to close after the unlock: the store read back empty with a warning
	# (found by the 5.18 re-review's round 2, with real processes). release_file_obj() makes no call there now, so the cut
	# is not made; the wrapped _unlockFile makes the other process's write land before every later step, whatever the speed.
	p = str(tmp_path / ('s' + _suffix_or_skip('.tsv' + suffix)))
	script = tmp_path / 'other.py'
	script.write_text(_ANOTHER_PROCESSS_WRITE_AS_A_HOLD_IS_LET_GO_OF)
	# 120 s: the run takes about 0.3 s (2026-11-14); only a hang takes this long (the script's waits and alarm end it
	# sooner), on a machine the suite keeps busy.
	done = subprocess.run([sys.executable, str(script), HERE, p, mode, how, size], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	cut, other, sizeOther, sizeRelease, sizeDrop, commit, found, total, keys, err = json.loads(lines[0])
	log = done.stdout + done.stderr
	assert not cut, log
	assert (other, commit) == ('returned', 'returned'), log
	assert sizeOther == sizeRelease == sizeDrop, log  # (the bytes, not only the size: no byte after the unlock)
	assert (found, keys) == (total, ['a', 'o', 'z']), log


def test_a_second_release_file_obj_of_a_file_let_go_of_leaves_another_threads_writelock(tmp_path):
	# release_file_obj() asks whether get_file_obj() holds the file (_fileObjHeld), not whether writeLock is held: the
	# writer thread holds it for its own writes, and a second release of a file already let go of then let go of that hold.
	p = str(tmp_path / 'twice.tsv')
	t = _stopped(p)
	f = t.get_file_obj('ab')
	f.write(b'a\t1\n')
	t.release_file_obj(f)
	held, done = threading.Event(), threading.Event()

	def other():
		with t.writeLock:  # (standing in for the writer thread's write: this store's is stopped)
			held.set()
			done.wait(10)
	B = threading.Thread(target=other)
	B.start()
	try:
		assert held.wait(10)
		with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
			t.release_file_obj(f)
		assert t.writeLock.locked(), 'the second release let go of the writeLock another thread holds'
	finally:
		done.set()
		B.join()
	t.close()


#: ARGV: TSVZ's directory, the file (.tsvz), NAME, HOW, NTH. A TSVZedLite holding a sets b; a KeyboardInterrupt is raised
#: at the NTH call of TSVZ.NAME in that set's append (_seekRawStart: 1, the append's start, before the lock; 2, after the
#: write; _unlockFile), once: HOW in, as the call begins; after, just after it returned; popped, for _unlockFile, with its
#: _HELD entry gone and the lock not let go of yet. The program catches it and goes on. Printed, as JSON: whether the cut
#: was made, another process's appendTabularFile of o ('returned' or 'hung', 10 s), the Lite's own clear_file() ('returned'
#: or 'hung', 10 s; before any later set, whose own unlock through the same open file hid a lock left there in 5.17), and
#: after a set of c, the Lite's c and len, and the file's keys.
_A_CTRL_C_IN_A_LITES_TSVZ_APPEND = r"""
import json, os, signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, name, how, nth = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
signal.signal(signal.SIGALRM, alarm)
t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False)
t['a'] = ['a', '1']
real = getattr(TSVZ, name)
calls, cut = [0], [False]
def cutting(*args, **kwargs):
	calls[0] += 1
	if calls[0] != nth or cut[0]:
		return real(*args, **kwargs)
	cut[0] = True
	if how == 'popped':
		TSVZ._HELD.pop(args[0].fileno(), None)
	elif how == 'after':
		real(*args, **kwargs)
	raise KeyboardInterrupt
setattr(TSVZ, name, cutting)
try:
	t['b'] = ['b', '2']
except KeyboardInterrupt:
	pass
setattr(TSVZ, name, real)
code = 'import sys\nsys.path.insert(0, %r)\nimport TSVZ\nTSVZ.appendTabularFile(%r, ["o", "1"], verbose=False)\n' % (sys.argv[1], p)
try:
	subprocess.run([sys.executable, '-c', code], timeout=10, check=True)  # (10 s: the whole test takes under 4 s beside 128 CPU burners on 32 cores, 2026-11-13)
	other = 'returned'
except subprocess.TimeoutExpired:
	other = 'hung'
signal.alarm(10)
try:
	t.clear_file()
	cleared = 'returned'
except Hung:
	cleared = 'hung'
signal.alarm(0)
c = None
if cleared == 'returned':
	t['c'] = ['c', '3']
	c = [t.get('c'), len(t), sorted(TSVZ.readTabularFile(p, verbose=False))]
print(json.dumps([cut[0], other, cleared, c]), flush=True)
os._exit(0)  # (a file left locked would hold the exit's close)
"""

_LITE_APPEND_CUTS = [('_seekRawStart', how, nth) for how in ('in', 'after') for nth in (1, 2)] + [
	('_unlockFile', how, 1) for how in ('in', 'after', 'popped')]


@pytest.mark.skipif(os.name != 'posix', reason='SIGALRM')
@pytest.mark.parametrize('name, how, nth', _LITE_APPEND_CUTS, ids=['%s-%s-%d' % cut for cut in _LITE_APPEND_CUTS])
def test_a_ctrl_c_a_tsvzedlite_catches_in_a_tsvz_write_leaves_its_file_unlocked(tmp_path, name, how, nth):
	# A TSVZedLite keeps its .tsvz part open for its lifetime. Its appends went through that open file, so a Ctrl-C that cut
	# the append's clean-up (the seek after the write, or the unlock before its call) left the part append-locked until the Lite
	# closed: its own clear_file() and other processes' appends waited (5.17: 104 of 1,920 caught real Ctrl-Cs). An append now
	# opens the part for itself, and the lock goes with that descriptor's close, whatever step the Ctrl-C cut.
	# The seek's first call and the unlock's 'after' case cut where 5.17 held no lock either: coverage, which 5.17 passes.
	p = str(tmp_path / 'l.tsvz')
	script = tmp_path / 'cut.py'
	script.write_text(_A_CTRL_C_IN_A_LITES_TSVZ_APPEND)
	# 60 s: the run takes about a second; only a wait for ever takes this long (the script's own limits end it sooner).
	done = subprocess.run([sys.executable, str(script), HERE, p, name, how, str(nth)], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	cut, other, cleared, c = json.loads(lines[0])
	assert cut and (other, cleared) == ('returned', 'returned'), done.stdout + done.stderr
	assert c == [['c', '3'], 1, ['c']], done.stdout + done.stderr


def test_a_tsvzedlite_reads_its_rows_right_after_appending_over_an_uncommitted_tail(tmp_path):
	# A Lite reads rows at their offsets through the part it keeps open, and appends through a descriptor of its own: the
	# kept file drops what it read ahead after each append. Here its buffer held the uncommitted tail (bytes after the last
	# newline) that the append cut off and wrote over.
	p = str(tmp_path / 'tail.tsvz')
	t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False)
	for i in range(50):
		t['k%d' % i] = ['k%d' % i, 'v' * 40]
	t.close()
	with open(p, 'ab') as f:
		f.write(b'partial\tno newline' * 3)
	with contextlib.redirect_stderr(io.StringIO()):
		t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False)
		assert t['k49'] == ['k49', 'v' * 40]  # (a read near the end: the kept file's buffer holds the tail)
		t['n'] = ['n', 'new']
		assert (t['n'], t['k49'], t['k0']) == (['n', 'new'], ['k49', 'v' * 40], ['k0', 'v' * 40])
		t['m'] = ['m', 'more']
		assert (t['m'], t['n']) == (['m', 'more'], ['n', 'new'])
	t.close()
	assert sorted(TSVZ.readTabularFile(p, verbose=False)) == sorted(['k%d' % i for i in range(50)] + ['n', 'm'])


def _lite_after(tmp_path, how):
	"""A TSVZedLite of a .tsvz part that holds a, then HOW happens to the part's path (chdir: the part was opened by a
	relative path and the program changes directory; rename, remove, replace: another process's doing; readonly: made 0444;
	closed: the Lite is closed). Returns (the Lite, the part's path, the directory the part lives in, a place to look for new files)."""
	home = tmp_path / 'home'
	home.mkdir()
	away = tmp_path / 'away'
	away.mkdir()
	p = str(home / 'rel.tsvz')
	if how == 'chdir':
		cwd = os.getcwd()
		os.chdir(str(home))
		try:
			t = TSVZ.TSVZedLite('rel.tsvz', header='id\tv', verbose=False)
			t['a'] = ['a', 'A']
		finally:
			os.chdir(cwd)
		return t, p, home, away
	t = TSVZ.TSVZedLite(p, header='id\tv', verbose=False)
	t['a'] = ['a', 'A']
	if how == 'rename':
		os.rename(p, p + '.old')
	elif how == 'remove':
		os.remove(p)
	elif how == 'replace':  # write-beside-and-rename, as an editor, rsync or hpcp does it
		shutil.copy(p, p + '.new')
		os.replace(p + '.new', p)
	elif how == 'readonly':
		os.chmod(p, 0o444)
	elif how == 'closed':
		t.close()
	return t, p, home, away


@pytest.mark.skipif(os.name != 'posix', reason='an open file is renamed or removed on POSIX')
@pytest.mark.parametrize('how', ['rename', 'remove', 'replace'])
def test_a_tsvzedlite_whose_part_was_moved_away_sets_and_reads_through_the_part_it_holds(tmp_path, how):
	# A TSVZedLite appends through a descriptor of its own (5.18: so that a Ctrl-C cannot leave the part locked), and reads
	# its rows through the part it keeps open. When the path no longer names that part (another process renamed, removed or
	# replaced it), the set must still land where the reads look: the first 5.18 build appended to whatever the path named then
	# (a new header-less file after a rename or a removal, the copy after a replace), and the read of the new key raised
	# KeyError. 5.17 appended through the kept part, and so does this.
	t, p, home, away = _lite_after(tmp_path, how)
	try:
		t['b'] = ['b', 'B']
		assert (t['b'], t['a']) == (['b', 'B'], ['a', 'A'])
	finally:
		t.close()
	if how == 'rename':
		assert not os.path.exists(p)
		assert _bytes(p + '.old') == b'#id\tv\na\tA\nb\tB\n'  # (the renamed part holds b)
	elif how == 'remove':
		assert not os.path.exists(p)  # (no new file at the path)
	else:
		assert _bytes(p) == b'#id\tv\na\tA\n'  # (the copy is unchanged: the row went to the old part)


def test_a_tsvzedlite_whose_relative_path_changed_meaning_sets_and_reads_through_the_part_it_holds(tmp_path):
	# The same without another process: the program opened the part by a relative path and changed directory. 5.17 kept
	# working; the 5.18 build wrote b to a new header-less file in the new directory and then raised KeyError on t['b'].
	t, p, home, away = _lite_after(tmp_path, 'chdir')
	cwd = os.getcwd()
	os.chdir(str(away))
	try:
		t['b'] = ['b', 'B']
		assert (t['b'], t['a']) == (['b', 'B'], ['a', 'A'])
		t.close()
		assert os.listdir(str(away)) == []  # (nothing appeared where the program is now)
	finally:
		os.chdir(cwd)
	assert _bytes(p) == b'#id\tv\na\tA\nb\tB\n'  # (the part the Lite holds)


@pytest.mark.skipif(os.name != 'posix' or os.geteuid() == 0, reason='root writes a read-only file')
def test_a_tsvzedlite_whose_part_was_made_read_only_still_sets_through_the_part_it_holds(tmp_path):
	# The part was opened for writing before it was made read-only (a rotation, a chmod -w): opening it again for an append
	# fails with PermissionError, as it did in the 5.18 build; the kept part, opened for writing, still takes the append.
	t, p, home, away = _lite_after(tmp_path, 'readonly')
	try:
		t['b'] = ['b', 'B']
		assert (t['b'], t['a']) == (['b', 'B'], ['a', 'A'])
	finally:
		t.close()
	assert _bytes(p) == b'#id\tv\na\tA\nb\tB\n'


def test_a_set_on_a_closed_tsvzedlite_raises_and_writes_nothing(tmp_path):
	# 5.17 raised ValueError (its kept part is closed) with nothing written; the 5.18 build raised it after the row was in the file.
	t, p, home, away = _lite_after(tmp_path, 'closed')
	before = _bytes(p)
	with pytest.raises(ValueError):
		t['b'] = ['b', 'B']
	assert _bytes(p) == before == b'#id\tv\na\tA\n'


#: ARGV: TSVZ's directory, the file, CASE. A TSVZClient c made before a fork(), used in the child. CASE local: no handler
#: (c's engine runs in this process); the parent holds a, the child sets x and reads a and x. queued: the same, while a
#: parent thread's set of q is in flight at the fork (its request holds c's lock, and the engine's writer thread waits
#: before it writes q). lock: a parent thread holds c's lock across the fork. served: a handler in a thread of the parent;
#: the child's get of a is sent and its answer not read yet (patched: its socket's sendall waits for the parent's go)
#: while the parent gets b. process: the same, with the handler in another process (`tsvz serve`) and no thread started in
#: this one (on Python 3.6, whose fork hook runs only in a process that has started a thread: 5.18 starts one at import).
#: The child ends by sys.exit() (its exit runs), with 10 s (an alarm); its requests 10 s too.
#: Printed, as JSON lines: the child's ('child', what it got or 'hung'), its exit status, the parent's, and the file's
#: keys, one for each line of the file.
_A_CLIENT_ACROSS_A_FORK = r"""
import json, os, signal, subprocess, sys, threading, time
sys.path.insert(0, sys.argv[1])
import TSVZ
p, case = sys.argv[2], sys.argv[3]
class Hung(BaseException):
	pass
def alarm(sig, frame):
	raise Hung()
signal.signal(signal.SIGALRM, alarm)
handle = server = None
# (the child that fork() makes inherits server and the finally below, and leaves by sys.exit(0): there server.poll() is not
# None (its wait finds no such child), which keeps it from killing the handler; the pid guard keeps the child's exit alarm,
# which the finally's alarm(0) would cancel)
main = os.getpid()
# (30 s over the setup, which takes about 0.1 s and waits 20 s at most for the handler to start: a request has no limit of its
# own, and the test's 60 s would end this script and leave the handler running)
signal.alarm(30)
try:
	if case == 'served':
		handle = TSVZ._ServeHandle(p)
		handle.lock()
		handle.start(TSVZ._ServeStore(p, create=True))
		serving = threading.Thread(target=handle.serve, daemon=True)
		serving.start()
	elif case == 'process':
		cli = os.path.join(sys.argv[1], 'TSVZ.py')
		errors = os.path.join(os.path.dirname(p), 'serve.err')  # (the handler's stderr, for the message below)
		with open(errors, 'w') as err:
			server = subprocess.Popen([sys.executable, cli, 'serve', p], stdout=subprocess.DEVNULL, stderr=err)
		# (20 s: the handler starts in 0.06 to 0.08 s on Python 3.6 and 3.14, and in 1.6 s at most beside 128 CPU burners on 32
		# cores, 2026-11-14)
		deadline = time.monotonic() + 20
		while TSVZ._serveFind(p) is None:
			assert server.poll() is None and time.monotonic() < deadline, \
				'the handler did not start (status %s): %s' % (server.poll(), open(errors).read())
			time.sleep(0.02)
	c = TSVZ.TSVZClient(p)
	c['a'] = ['a', 'A']
	c['b'] = ['b', 'B']
	release = threading.Event()
	if case == 'queued':
		writer = c._backend.store.writer
		realAppend, waiting = writer.store._append, threading.Event()
		def held(payload, fsync):
			waiting.set()
			release.wait(20)
			return realAppend(payload, fsync)
		writer.store._append = held
		setter = threading.Thread(target=c.__setitem__, args=('q', ['q', 'Q']))
		setter.start()
		assert waiting.wait(10)  # (q's request holds c's lock, and the writer thread waits before it writes q)
	elif case == 'lock':
		holding = threading.Event()
		def hold():
			with c._lock:
				holding.set()
				release.wait(20)
		holder = threading.Thread(target=hold, daemon=True)
		holder.start()
		assert holding.wait(10)
	sent, go = os.pipe(), os.pipe()
	pid = os.fork()
	if pid == 0:
		signal.alarm(10)
		try:
			if case in ('served', 'process'):
				realRequest = TSVZ._ServeConnection.request
				def request(self, line, bulk=None):
					sock = self.sock
					class Paused(object):
						def sendall(self, data):
							sock.sendall(data)
							os.write(sent[1], b's')  # (the request is on the connection; its answer is not read yet)
							os.read(go[0], 1)
						def __getattr__(self, name):
							return getattr(sock, name)
					self.sock = Paused()
					try:
						return realRequest(self, line, bulk)
					finally:
						self.sock = sock
				TSVZ._ServeConnection.request = request
				got = c['a']
			else:
				c['x'] = ['x', 'X']
				got = [c['a'], c['x']]
		except Hung:
			got = 'hung'
		print(json.dumps(['child', got]), flush=True)
		signal.signal(signal.SIGALRM, signal.SIG_DFL)  # (an exit that waits for ever is ended by the alarm)
		signal.alarm(10)
		sys.exit(0)
	signal.alarm(10)
	try:
		parent = None
		if case in ('served', 'process'):
			os.read(sent[0], 1)
			parent = c['b']
			os.write(go[1], b'g')
		_, code = os.waitpid(pid, 0)
		status = os.WEXITSTATUS(code) if os.WIFEXITED(code) else 'signal %d' % os.WTERMSIG(code)
	except Hung:
		status = 'hung'
		os.write(go[1], b'g')
	# (20 s from here to the last print, so that a handler that stops answering ends this script with its log, not the test's
	# 60 s: the cleanup takes about 0.3 s, mostly the handler's `stop` and exit, and 1.0 s at most beside 128 CPU burners on 32
	# cores, 2026-11-14)
	signal.alarm(20)
	if server is not None:
		assert server.poll() is None, 'the handler stopped before the cleanup (the child must leave it to this process)'
	release.set()
	if case == 'queued':
		setter.join(10)
	print(json.dumps(['status', status]), flush=True)
	print(json.dumps(['parent', parent]), flush=True)
	c['y'] = ['y', 'Y']
	c.close()
	if handle is not None:
		handle.stop()
		serving.join(10)
		handle.close()
	if server is not None:
		subprocess.run([sys.executable, cli, 'stop', p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
		server.wait()
	print(json.dumps(['file', [line.split('\t')[0] for line in open(p).read().split('\n') if line and not line.startswith('#')]]),
		flush=True)
finally:
	if os.getpid() == main:  # (not in the child: it must leave the handler to the parent)
		signal.alarm(0)
		if server is not None and server.poll() is None:  # (a failed case must not leave `tsvz serve` running)
			server.kill()
			server.wait()
os._exit(0)
"""


@pytest.mark.skipif(not hasattr(os, 'fork') or os.name != 'posix', reason='fork() and SIGALRM')
@pytest.mark.parametrize('case', ['local', 'queued', 'lock', 'served', 'process'])
@pytest.mark.parametrize('ext', ['tsv', 'tsvz'])
def test_a_tsvzclient_made_before_a_fork_connects_anew_in_the_child(tmp_path, ext, case):
	# A TSVZClient's connection, or its local engine with its writer thread, and its lock are the process's own: in a child
	# that fork() made, the next request connects anew, or opens an engine of its own (5.18). In 5.17 the child shared its
	# parent's connection, so the answers could cross (the parent's get of b read the child's row a), the local engine's
	# writer thread was not in the child, so its first write waited for ever, and a lock a parent thread held at the fork
	# was held for ever there. The child writes none of the parent's rows, and its exit waits for nothing. The 'process'
	# case (a handler in another process, no thread started here) fails on Python 3.6 without the thread TSVZ starts at
	# import, since 3.6 runs the fork hook only in a process that has started one; on 3.7 and later it passes either way.
	p = str(tmp_path / ('c.' + ext))
	script = tmp_path / 'fork.py'
	script.write_text(_A_CLIENT_ACROSS_A_FORK)
	# 60 s: the run takes about a second; only a wait for ever takes this long (the script's alarms end it sooner).
	done = subprocess.run([sys.executable, str(script), HERE, p, case], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	log = done.stdout + done.stderr
	out = dict(json.loads(line) for line in done.stdout.split('\n') if line.startswith('['))
	assert done.returncode == 0 and out.get('status') == 0, log
	if case in ('served', 'process'):
		assert (out['parent'], out['child']) == (['b', 'B'], ['a', 'A']), log
		assert sorted(out['file']) == ['a', 'b', 'y'], log
	else:
		assert out['child'] == [['a', 'A'], ['x', 'X']], log
		assert sorted(out['file']) == sorted(['a', 'b', 'x', 'y'] + (['q'] if case == 'queued' else [])), log


#: ARGV: TSVZ's directory, a .tsvz file. A thread-start failure as a memory limit makes it (RLIMIT_AS 1 GiB and a 2 GiB thread
#: stack, so pthread_create fails), set before the import. Printed, as JSON: a TSVZedLite's set and get, the version, whether
#: TSVZ's fork hook (_storesAfterFork, seen at its first step) ran in a child that os.fork() made, and whether a thread can
#: start (it must not).
_AN_IMPORT_WHERE_NO_THREAD_CAN_START = r"""
import json, os, resource, sys, threading
resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
threading.stack_size(1 << 31)
sys.path.insert(0, sys.argv[1])
import TSVZ
t = TSVZ.TSVZedLite(sys.argv[2], header='id\tv', verbose=False)
t['a'] = ['a', 'A']
r, w = os.pipe()
real = TSVZ._locksAfterFork  # (the hook's first step, looked up as it runs: os.register_at_fork holds the hook itself)
def mark():
	os.write(w, b'h')
	real()
TSVZ._locksAfterFork = mark
pid = os.fork()
if pid == 0:
	os._exit(0)
os.waitpid(pid, 0)
os.close(w)
hooked = os.read(r, 1) == b'h'
try:
	threading.Thread(target=lambda: None).start()
	started = True
except RuntimeError:
	started = False
print(json.dumps([t['a'], TSVZ.version, hooked, started]))
t.close()
"""


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='RLIMIT_AS limits a thread stack on Linux')
def test_an_import_goes_on_where_no_thread_can_start(tmp_path):
	# On Python 3.6, TSVZ starts one thread at import (so that 3.6 runs the fork hook in a program that has started none).
	# Where no thread can start (here a memory limit: a real pthread_create failure), the import goes on without it, as
	# before 5.18, and a TSVZedLite works; the fork hook still runs in a child, since 3.6 sets its threads up at the attempt.
	# The first 5.18 build raised RuntimeError at the import there. On 3.7 and later the hook is os.register_at_fork's.
	script = tmp_path / 'nothread.py'
	script.write_text(_AN_IMPORT_WHERE_NO_THREAD_CAN_START)
	# 60 s: the run takes about 0.1 s (3.6 to 3.14, in Docker); only a hang takes this long.
	done = subprocess.run([sys.executable, str(script), HERE, str(tmp_path / 'n.tsvz')], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and [json.loads(line) for line in lines] == [[['a', 'A'], TSVZ.version, True, False]], \
		done.stdout + done.stderr


# --------------------------------------------------------------------------
# 5.20: a Ctrl-C in get_file_obj()'s failure path or in release_file_obj() writes nothing after the unlock, and a cut
# release still writes what was written through the file
# --------------------------------------------------------------------------
#: ARGV: TSVZ's directory, the file (.tsv.gz, .tsv.bz2 or .tsv.xz), MODE ('wb', 'ab' or 'a'), CUT, OTHER. A running store
#: holding a; get_file_obj(MODE) with a KeyboardInterrupt raised once the take has locked the file and made the codec's
#: writer, which the program catches. CUT writer: just after TSVZ._compressedWriter made it (patched; the end of that call is
#: where a real signal lands from Python 3.11); wrapper: for 'a', at the line that marks the text wrapper made over it (a
#: settrace line event). OTHER none, or append: another process's appendTabularFile of o, started at the cut, which waits for
#: the lock. _unlockFile is wrapped: once the real unlock returned, it waits for the other process to end (so its row is in
#: the file before the failure path's next step) and notes the file's size and a hash of its bytes. Printed, as JSON: whether
#: the cut was made, how the call ended, whether writeLock stayed held (not free within 5 s) and _fileObjHeld after, the
#: other process ('returned', 'failed N', 'hung' or 'not started'), the file's size before the take, [size, hash] at the
#: unlock and after the writer was dropped and collected, the keys a fresh read finds, and the other process's stderr.
_A_CTRL_C_AS_GET_FILE_OBJ_MAKES_A_CODEC_WRITER = r"""
import contextlib, gc, hashlib, inspect, io, json, os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode, cut, other = sys.argv[2:6]
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
def look():
	with open(p, 'rb') as f:
		data = f.read()
	return [len(data), hashlib.sha256(data).hexdigest()[:16]]
before = look()[0]
code = 'import sys\nsys.path.insert(0, %r)\nimport TSVZ\nTSVZ.appendTabularFile(%r, ["o", "1"], header="id\\tv", verbose=False)\n' % (
	sys.argv[1], p)
state = {'cut': False, 'other': 'not started', 'atUnlock': None, 'proc': None}
def cutHere():
	state['cut'] = True
	if other == 'append':
		state['proc'] = subprocess.Popen([sys.executable, '-W', 'ignore', '-c', code], stderr=open(p + '.err', 'w'))
	raise KeyboardInterrupt
realWriter, realUnlock = TSVZ._compressedWriter, TSVZ._unlockFile
def writer(*args, **kwargs):
	made = realWriter(*args, **kwargs)
	if cut == 'writer' and not state['cut']:
		cutHere()
	return made
source, start = inspect.getsourcelines(TSVZ.TSVZed.get_file_obj)
marked = start + [line.strip() for line in source].index('file._tsvzRaw = raw')
def local(frame, event, arg):
	if event == 'line' and frame.f_lineno == marked and not state['cut']:
		cutHere()  # (the line runs next: the text wrapper is made and named file, not marked yet)
	return local
def trace(frame, event, arg):
	if event == 'call' and frame.f_code is TSVZ.TSVZed.get_file_obj.__code__:
		return local
	return None
def unlock(f):
	realUnlock(f)
	if state['proc'] is not None:
		try:
			state['proc'].wait(20)  # (20 s: its append takes milliseconds once the lock is let go of; only a hang takes this long)
			state['other'] = 'returned' if state['proc'].returncode == 0 else 'failed %s' % state['proc'].returncode
		except subprocess.TimeoutExpired:
			state['other'] = 'hung'
	state['atUnlock'] = look()
TSVZ._compressedWriter, TSVZ._unlockFile = writer, unlock
how = 'returned'
if cut == 'wrapper':
	sys.settrace(trace)
try:
	t.get_file_obj(mode)
except KeyboardInterrupt:
	how = 'KeyboardInterrupt'
finally:
	sys.settrace(None)
TSVZ._compressedWriter, TSVZ._unlockFile = realWriter, realUnlock
held = t._fileObjHeld
writeLock = not t.writeLock.acquire(timeout=5)  # (5 s: the writer thread holds it for milliseconds; a lock a cut left, for ever)
if not writeLock:
	t.writeLock.release()
with contextlib.redirect_stderr(io.StringIO()):
	gc.collect()  # (a writer the cut left to the traceback is collected: its close must not write either)
end = look()
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	keys = sorted(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
err = open(p + '.err').read() if os.path.exists(p + '.err') else ''
sys.__stdout__.write(json.dumps([state['cut'], how, writeLock, held, state['other'], before, state['atUnlock'], end, keys,
								 err[-300:]]) + '\n')
sys.__stdout__.flush()
os._exit(0)
"""


_WRITER_CUTS = [('.tsv.gz', 'wb', 'writer', 'none'), ('.tsv.gz', 'ab', 'writer', 'none'), ('.tsv.gz', 'a', 'writer', 'none'),
				('.tsv.gz', 'a', 'wrapper', 'none'), ('.tsv.bz2', 'a', 'wrapper', 'none'), ('.tsv.xz', 'a', 'wrapper', 'none'),
				('.tsv.gz', 'wb', 'writer', 'append')]


@pytest.mark.skipif(os.name != 'posix', reason='fcntl locks')
@pytest.mark.parametrize('suffix, mode, cut, other', _WRITER_CUTS, ids=['-'.join(case).lstrip('.') for case in _WRITER_CUTS])
def test_a_ctrl_c_as_get_file_obj_makes_a_codec_writer_writes_nothing_after_the_unlock(tmp_path, suffix, mode, cut, other):
	# A Ctrl-C caught while get_file_obj() makes a compressed file's codec writer (or the text wrapper over it): the failure
	# path closes the locked file without a flush before it closes the writer, so nothing is written after the unlock. 5.18
	# closed the writer and then the locked file with a flush: what the codec had put in its buffer (gzip's header, or an
	# empty member) was written after the unlock, at the start of a 'wb' take's emptied file, where a one-shot append that
	# was waiting for the lock had just written its row (the append then fails, or its row is lost).
	p = str(tmp_path / ('s' + _suffix_or_skip(suffix)))
	script = tmp_path / 'writer.py'
	script.write_text(_A_CTRL_C_AS_GET_FILE_OBJ_MAKES_A_CODEC_WRITER)
	# 60 s: the run takes about 0.3 s (2026-11-14); only a hang takes this long (the script's wait ends it sooner).
	done = subprocess.run([sys.executable, str(script), HERE, p, mode, cut, other], stdout=subprocess.PIPE,
						  stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	made, how, writeLock, held, otherEnded, before, atUnlock, end, keys, err = json.loads(lines[0])
	log = done.stdout + done.stderr
	assert made and how == 'KeyboardInterrupt', log
	assert (writeLock, held) == (False, False), log
	assert atUnlock == end, log  # (no byte after the unlock)
	if other == 'append':
		assert otherEnded == 'returned' and keys == ['o'], log
	elif mode == 'wb':
		assert end[0] == 0 and keys == [], log  # (the take emptied the file; nothing of the writer's is in it)
	else:
		assert end[0] == before and keys == ['a'], log


#: ARGV: TSVZ's directory, the file (.tsv or .tsv.gz), MODE ('ab', 'wb', 'a' or 'r+'), CUT. A running store holding a; the
#: program holds the file (get_file_obj(MODE)), writes 30 rows (for 'wb' after the header and a; for 'r+' at the end), and
#: lets go of it (release_file_obj) with a KeyboardInterrupt raised once (a settrace event), which it catches. CUT try: at
#: the first line inside release_file_obj()'s try (where a signal lands on Python 3.6 to 3.10, between two steps before the
#: write); closeentry: at the entry of the codec writer's close it calls (nothing of the close done); markclose: at the entry
#: of the step that marks a gzip writer closed, its writes done (Python 3.12 and later); closein: at the line of that close
#: that flushes its compressor (the close cut part way). _unlockFile is wrapped to note the file's size and a hash of its
#: bytes. Printed, as JSON: whether the cut was made, how the release ended, [size, hash] at the unlock and after the held
#: file was dropped and collected, how many of the 30 rows a fresh read finds, whether it warned, whether writeLock stayed
#: held (not free within 5 s) and _fileObjHeld after, and the keys of a and z (the store's next commit) read back.
_A_CTRL_C_BEFORE_RELEASE_FILE_OBJS_WRITE_ENDED = r"""
import contextlib, gc, hashlib, inspect, io, json, linecache, os, sys
sys.path.insert(0, sys.argv[1])
import TSVZ
p, mode, cut = sys.argv[2:5]
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	t = TSVZ.TSVZed(p, header='id\tv', rewrite_on_load=False, verbose=False, append_check_delay=60)  # (no tick writes)
	t['a'] = ['a', '1']
	t.commitAppendToFile()
def look():
	with open(p, 'rb') as f:
		data = f.read()
	return [len(data), hashlib.sha256(data).hexdigest()[:16]]
f = t.get_file_obj(mode)
rows = ''.join('n%d\t1\n' % i for i in range(30))
if mode == 'wb':
	f.write(b'id\tv\na\t1\n' + rows.encode())
elif mode == 'r+':
	f.seek(0, 2)
	f.write(rows)
else:
	f.write(rows.encode() if 'b' in mode else rows)
state = {'cut': False, 'atUnlock': None}
realUnlock = TSVZ._unlockFile
def unlock(fobj):
	state['atUnlock'] = look()
	realUnlock(fobj)
TSVZ._unlockFile = unlock
release = TSVZ.TSVZed.release_file_obj.__code__
source, start = inspect.getsourcelines(TSVZ.TSVZed.release_file_obj)
stripped = [line.strip() for line in source]
firstStep = start + stripped.index('try:', stripped.index('raw = file')) + 1
def cutHere():
	state['cut'] = True
	raise KeyboardInterrupt
def local(frame, event, arg):
	if state['cut']:
		return None
	if event == 'line':
		if cut == 'try' and frame.f_code is release and frame.f_lineno == firstStep:
			cutHere()
		if cut == 'closein' and frame.f_code.co_name == 'close' and 'compress' in linecache.getline(
				frame.f_code.co_filename, frame.f_lineno) and '.flush()' in linecache.getline(frame.f_code.co_filename, frame.f_lineno):
			cutHere()
	return local
def trace(frame, event, arg):
	if event != 'call' or state['cut']:
		return None
	if frame.f_code is release:
		return local
	caller = frame.f_back.f_code if frame.f_back is not None else None
	if frame.f_code.co_name == 'close' and caller is release:
		if cut == 'closeentry':
			cutHere()
		return local if cut == 'closein' else None
	if cut == 'markclose' and frame.f_code.co_name == '_close' and caller is not None and caller.co_name == 'close':
		cutHere()
	return None
how = 'returned'
sys.settrace(trace)
try:
	t.release_file_obj(f)
except KeyboardInterrupt:
	how = 'KeyboardInterrupt'
finally:
	sys.settrace(None)
TSVZ._unlockFile = realUnlock
held = t._fileObjHeld
writeLock = not t.writeLock.acquire(timeout=5)  # (5 s: the writer thread holds it for milliseconds; a lock a cut left, for ever)
if not writeLock:
	t.writeLock.release()
del f
with contextlib.redirect_stderr(io.StringIO()):
	gc.collect()
end = look()
said = io.StringIO()
with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
	found = set(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
	if not writeLock:  # (else the commit would wait for ever)
		t['z'] = ['z', '1']
		t.commitAppendToFile()
	keys = set(TSVZ.readTabularFile(p, header='id\tv', verbose=False))
sys.__stdout__.write(json.dumps([state['cut'], how, state['atUnlock'], end, sum('n%d' % i in found for i in range(30)),
								 'warning' in said.getvalue(), writeLock, held, sorted(keys & {'a', 'z'})]) + '\n')
sys.__stdout__.flush()
os._exit(0)
"""


_RELEASE_CUTS = [('.tsv', 'ab', 'try'), ('.tsv', 'wb', 'try'), ('.tsv', 'a', 'try'), ('.tsv', 'r+', 'try'),
				 ('.tsv.gz', 'ab', 'closeentry'), ('.tsv.gz', 'wb', 'closeentry'), ('.tsv.gz', 'a', 'closeentry'),
				 ('.tsv.gz', 'ab', 'markclose'), ('.tsv.gz', 'wb', 'markclose'),
				 ('.tsv.gz', 'ab', 'closein'), ('.tsv.gz', 'wb', 'closein')]


@pytest.mark.skipif(os.name != 'posix', reason='fcntl locks')
@pytest.mark.parametrize('suffix, mode, cut', _RELEASE_CUTS, ids=['-'.join(case).lstrip('.') for case in _RELEASE_CUTS])
def test_a_ctrl_c_before_release_file_objs_write_ended_writes_the_rows_under_the_lock(tmp_path, suffix, mode, cut):
	# A Ctrl-C caught inside release_file_obj() before its write ended: the clean-up's first step writes what was written
	# through the file, under the lock, and nothing is written after the unlock. 5.18 closed the locked file unflushed: a
	# binary hold lost its rows ('wb' left the file empty), and a plain file in text mode still wrote them through its close,
	# after the unlock ('r+' then over a row another process appended meanwhile). A compressed hold keeps its rows where the
	# codec writer's close had not begun, or had ended all but its last step (gzip on Python 3.12 and later); one cut part way
	# cannot run again, and its member, cut short, is dropped with the buffer (closein: nothing after the unlock either).
	if cut == 'markclose' and sys.version_info < (3, 12):
		pytest.skip('gzip marks itself closed in a step of its own from Python 3.12')
	p = str(tmp_path / ('s' + suffix))
	script = tmp_path / 'release.py'
	script.write_text(_A_CTRL_C_BEFORE_RELEASE_FILE_OBJS_WRITE_ENDED)
	# 60 s: the run takes about 0.3 s (2026-11-14); only a hang takes this long.
	done = subprocess.run([sys.executable, str(script), HERE, p, mode, cut], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
						  universal_newlines=True, timeout=60)
	lines = [line for line in done.stdout.split('\n') if line.startswith('[')]
	assert done.returncode == 0 and lines, done.stdout + done.stderr
	made, how, atUnlock, end, found, warned, writeLock, held, keys = json.loads(lines[0])
	log = done.stdout + done.stderr
	assert made and how == 'KeyboardInterrupt', log
	assert (writeLock, held) == (False, False), log
	assert atUnlock == end, log  # (no byte after the unlock)
	if cut == 'closein':
		assert (found, warned) == (0, False), log
		assert keys == (['z'] if mode == 'wb' else ['a', 'z']), log
	else:
		assert (found, warned, keys) == (30, False, ['a', 'z']), log


def test_release_file_obj_takes_no_backward_jump_before_its_first_call():
	# From Python 3.11 a signal lands only at a function's entry, a call or a backward jump: release_file_obj() has no
	# backward jump before its first call, so no Ctrl-C lands between its entry and its first step.
	if sys.version_info < (3, 11):
		pytest.skip('Python 3.6 to 3.10 take a signal between other steps too')
	ops = [instruction.opname for instruction in dis.get_instructions(TSVZ.TSVZed.release_file_obj)]
	first = next(i for i, op in enumerate(ops) if op.startswith('CALL'))
	assert not [op for op in ops[:first] if op.startswith('JUMP_BACKWARD') and op != 'JUMP_BACKWARD_NO_INTERRUPT'], ops[:first + 1]

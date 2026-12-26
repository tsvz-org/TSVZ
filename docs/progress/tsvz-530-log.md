# TSVZ 5.30: its progress row

Moved here word for word from docs/progress.md on 2026-12-26, when 5.30 was released.

### TSVZ 5.30 (after 5.29): one mend alone
- **5.29 empties a file that an older version wrote with a delimiter past U+00BF** (`│`, `é`, `→`). Every version up to 5.28 wrote other characters in place of such a delimiter; 5.29 uses it as it is, finds no rows in the old file, and a `scrub`, a `rewrite(force=True)` or `rewrite_on_load=True` then leaves the header alone, with exit 0, where 5.28 left the file as it was. State: building (feat/530, 2026-12-26): such files are read as if they had been written right, or at least never lose a line. 5.29's release notes warn of it since the same day. From: 5.29's own gate, 2026-12-26; it makes an old issue worse, so it goes before everything else here.


CREATE TABLE IF NOT EXISTS image (
    digest TEXT PRIMARY KEY,
    bytes BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS cartridge (
    digest TEXT PRIMARY KEY REFERENCES image(digest),
    title TEXT NOT NULL,
    catalog TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS blueprint (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL REFERENCES cartridge(digest),
    plan TEXT NOT NULL,
    impact TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rehearsal (
    id INTEGER PRIMARY KEY,
    blueprint INTEGER NOT NULL REFERENCES blueprint(id),
    candidate TEXT REFERENCES image(digest),
    receipt TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS imprint (
    id INTEGER PRIMARY KEY,
    rehearsal INTEGER NOT NULL UNIQUE REFERENCES rehearsal(id),
    checksum TEXT NOT NULL REFERENCES image(digest),
    certificate TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS lane (
    name TEXT PRIMARY KEY,
    origin TEXT NOT NULL REFERENCES cartridge(digest),
    active TEXT NOT NULL REFERENCES image(digest),
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    head INTEGER REFERENCES lane_event(id)
);
CREATE TABLE IF NOT EXISTS lane_event (
    id INTEGER PRIMARY KEY,
    lane TEXT NOT NULL REFERENCES lane(name),
    generation INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('activate','rollback')),
    before TEXT NOT NULL REFERENCES image(digest),
    after TEXT NOT NULL REFERENCES image(digest),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    previous_head INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (lane, generation)
);
CREATE TABLE IF NOT EXISTS compat_window (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed')),
    source TEXT NOT NULL REFERENCES cartridge(digest),
    blueprint INTEGER NOT NULL REFERENCES blueprint(id),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
    sequence INTEGER NOT NULL DEFAULT 0 CHECK(sequence >= 0),
    head TEXT REFERENCES image(digest),
    clean_image TEXT REFERENCES image(digest),
    opened TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed TEXT
);
CREATE TABLE IF NOT EXISTS compat_ledger (
    id INTEGER PRIMARY KEY,
    window INTEGER NOT NULL REFERENCES compat_window(id),
    sequence INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    side TEXT NOT NULL CHECK(side IN ('legacy','new')),
    action TEXT NOT NULL CHECK(action IN ('upsert','delete')),
    target_table TEXT NOT NULL,
    row_key TEXT NOT NULL,
    before_image TEXT,
    after_image TEXT,
    receipt TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (window, sequence)
);
CREATE TABLE IF NOT EXISTS compat_quarantine (
    id INTEGER PRIMARY KEY,
    window INTEGER NOT NULL REFERENCES compat_window(id),
    sequence INTEGER NOT NULL,
    side TEXT NOT NULL CHECK(side IN ('legacy','new')),
    target_table TEXT NOT NULL,
    reason TEXT NOT NULL,
    payload TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (window, sequence)
);

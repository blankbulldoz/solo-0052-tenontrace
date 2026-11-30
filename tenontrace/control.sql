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
CREATE TABLE IF NOT EXISTS live_session (
    name TEXT PRIMARY KEY,
    blueprint INTEGER NOT NULL REFERENCES blueprint(id),
    plan_source TEXT NOT NULL REFERENCES cartridge(digest),
    seal_budget INTEGER NOT NULL CHECK(seal_budget >= 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','sealed')),
    base TEXT NOT NULL REFERENCES image(digest),
    latest TEXT NOT NULL REFERENCES image(digest),
    captured INTEGER NOT NULL DEFAULT 0 CHECK(captured >= 0),
    applied INTEGER NOT NULL DEFAULT 0 CHECK(applied >= 0),
    last_rehearsal INTEGER REFERENCES rehearsal(id),
    imprint INTEGER REFERENCES imprint(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sealed_at TEXT
);
CREATE TABLE IF NOT EXISTS live_batch (
    id INTEGER PRIMARY KEY,
    session TEXT NOT NULL REFERENCES live_session(name),
    seq INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','applied','blocked')),
    label TEXT NOT NULL,
    before TEXT NOT NULL REFERENCES image(digest),
    after TEXT NOT NULL REFERENCES image(digest),
    delta TEXT NOT NULL,
    rehearsal INTEGER REFERENCES rehearsal(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (session, seq)
);
CREATE INDEX IF NOT EXISTS live_batch_session ON live_batch(session, seq);

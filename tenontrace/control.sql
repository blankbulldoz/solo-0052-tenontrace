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
    action TEXT NOT NULL CHECK(action IN ('activate','rollback','approval_commit')),
    before TEXT NOT NULL REFERENCES image(digest),
    after TEXT NOT NULL REFERENCES image(digest),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    approval INTEGER REFERENCES lane_approval(id),
    previous_head INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (lane, generation)
);
CREATE TABLE IF NOT EXISTS lane_approval (
    id INTEGER PRIMARY KEY,
    lane TEXT NOT NULL REFERENCES lane(name),
    imprint INTEGER NOT NULL REFERENCES imprint(id),
    candidate TEXT NOT NULL REFERENCES image(digest),
    predecessor TEXT NOT NULL REFERENCES image(digest),
    lane_generation INTEGER NOT NULL,
    ttl_seconds INTEGER NOT NULL CHECK(ttl_seconds > 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','committed','expired','stale_generation','stale_predecessor')),
    event INTEGER REFERENCES lane_event(id),
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lane_approval_lane ON lane_approval(lane, id);

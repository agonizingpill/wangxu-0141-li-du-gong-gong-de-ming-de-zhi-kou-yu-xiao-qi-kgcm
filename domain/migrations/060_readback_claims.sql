CREATE TABLE readback_claims (
    districts_ref TEXT NOT NULL,
    official TEXT NOT NULL CHECK(length(official) BETWEEN 1 AND 400),
    house_no INTEGER NOT NULL CHECK (house_no BETWEEN 1 AND 100000),
    slip_ref TEXT NOT NULL CHECK(length(slip_ref) BETWEEN 1 AND 80),
    roads_ref TEXT NOT NULL,
    team TEXT NOT NULL CHECK(length(team) BETWEEN 1 AND 80),
    claimed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (districts_ref, official, house_no)
);
CREATE INDEX readback_claims_by_slip ON readback_claims (slip_ref);

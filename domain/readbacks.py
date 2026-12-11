"""门牌解释留单 · 里读 · 公共地名地址口语消歧。"""

from domain.contract import require_text, require_int
from domain import editions as editions_module
from domain import roads as roads_module
from runtime.errors import BusinessError


def derive(conn, house_no, incoming, purpose, editions, roads):
    ward = conn.execute('SELECT ward FROM districts_current WHERE ref=?', (roads['districts_ref'],)).fetchone()[0]
    has_side = roads['parity']=='both' or (house_no % 2 == int(roads['parity']=='odd'))
    if not has_side or not roads['first_no'] <= house_no <= roads['last_no']:
        raise BusinessError('House number cannot be confirmed for this street', code='domain_rejection')
    return {'delivery_form': f"{ward} {roads['official']}{house_no}号", 'usage': 'public' if purpose=='问路' else 'needs_review'}


def current(conn, reference):
    return conn.execute(
        "SELECT * FROM readbacks_current WHERE ref=?",
        (reference,),
    ).fetchone()


def claim_owner(conn, districts_ref, official, house_no):
    """Return the slip ref holding the plate for this household, if any."""
    row = conn.execute(
        "SELECT slip_ref FROM readback_claims WHERE districts_ref=? AND official=? AND house_no=?",
        (districts_ref, official, house_no),
    ).fetchone()
    return row["slip_ref"] if row else None


def claim_household(conn, roads, house_no, slip_ref, team):
    """Record the plate for one household against a slip; one plate per household."""
    conn.execute(
        "INSERT INTO readback_claims (districts_ref, official, house_no, slip_ref, roads_ref, team) VALUES (?,?,?,?,?,?)",
        (roads["districts_ref"], roads["official"], house_no, slip_ref, roads["ref"], team),
    )


def read_live(conn, reference):
    row = current(conn, reference)
    if row is None or row["withdrawn"]:
        return None
    editions = editions_module.read_live(conn, row["editions_ref"])
    if editions is None or editions["revision"] != row["editions_revision"]:
        return None
    roads = roads_module.read_live(conn, row["roads_ref"])
    if roads is None or roads["revision"] != row["roads_revision"]:
        return None
    return dict(row)


def apply(conn, body, role):
    reference = require_text(body, "ref", limit=80)
    expect = require_int(body, "expected_revision", 0, 1000000000, default=0)
    source = require_text(body, "source", limit=80, default=role)
    old = current(conn, reference)
    observed = old["revision"] if old else 0
    if expect != observed:
        raise BusinessError("Revision changed since last inspection", code="stale_revision")
    if old and old["withdrawn"]:
        raise BusinessError("Withdrawn references are closed", code="withdrawn")
    house_no = require_int(body, 'house_no', 1, 100000)
    incoming = require_text(body, 'incoming')
    purpose = require_text(body, 'purpose')
    editions = editions_module.read_live(conn, require_text(body, 'editions', limit=80))
    if editions is None:
        raise BusinessError("Unavailable editions reference", code="stale_reference")
    roads = roads_module.read_live(conn, require_text(body, 'roads', limit=80))
    if roads is None:
        raise BusinessError("Unavailable roads reference", code="stale_reference")
    outcome = derive(conn, house_no, incoming, purpose, editions, roads)
    record = {
        'house_no': house_no,
        'incoming': incoming,
        'purpose': purpose,
        'editions_ref': editions["ref"],
        'editions_revision': editions["revision"],
        'roads_ref': roads["ref"],
        'roads_revision': roads["revision"],
        **outcome,
    }
    owner = claim_owner(conn, roads["districts_ref"], roads["official"], house_no)
    if owner is not None and owner != reference:
        raise BusinessError("House number already claimed for this street", code="already_claimed")
    conn.execute("DELETE FROM readback_claims WHERE slip_ref=?", (reference,))
    claim_household(conn, roads, house_no, reference, source)
    save(conn, reference, observed + 1, 0, source, observed or None, record)
    return dict(current(conn, reference))


def save(conn, reference, revision, withdrawn, source, prior, record):
    conn.execute(
        "INSERT INTO readbacks_revisions (ref, revision, withdrawn, source, prior, house_no, incoming, purpose, delivery_form, usage, editions_ref, editions_revision, roads_ref, roads_revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (reference, revision, withdrawn, source, prior, *(record[k] for k in (
            'house_no',
            'incoming',
            'purpose',
            'delivery_form',
            'usage',
            'editions_ref',
            'editions_revision',
            'roads_ref',
            'roads_revision',
        ))),
    )


def inspect(conn, body, role):
    reference = require_text(body, "ref", limit=80)
    row = current(conn, reference)
    if row is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    active = read_live(conn, reference)
    if active is None and role == "viewer":
        return {"ref": reference, "revision": row["revision"], "status": "unavailable"}
    return {**dict(row), "status": "current" if active is not None else "unavailable"}


def history(conn, body, role):
    reference = require_text(body, "ref", limit=80)
    prior_to = require_int(body, "before_revision", 1, 1000000001, default=1000000001)
    maximum = require_int(body, "limit", 1, 100, default=25)
    rows = conn.execute(
        "SELECT * FROM readbacks_revisions WHERE ref=? AND revision<? ORDER BY revision DESC LIMIT ?",
        (reference, prior_to, maximum),
    ).fetchall()
    if not rows and current(conn, reference) is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    return {"ref": reference, "revisions": [dict(row) for row in rows]}


def withdraw(conn, body, role):
    reference = require_text(body, "ref", limit=80)
    expect = require_int(body, "expected_revision", 1, 1000000000)
    reason = require_text(body, "reason", limit=80)
    old = current(conn, reference)
    if old is None:
        raise BusinessError("Reference does not exist", 404, code="not_found")
    if old["revision"] != expect:
        raise BusinessError("Revision changed since last inspection", code="stale_revision")
    if old["withdrawn"]:
        return {"ref": reference, "revision": expect, "status": "withdrawn"}
    conn.execute("DELETE FROM readback_claims WHERE slip_ref=?", (reference,))
    save(conn, reference, expect + 1, 1, reason, expect, old)
    return {"ref": reference, "revision": expect + 1, "status": "withdrawn"}


def claim_segment(conn, body, role):
    """Claim every still-unclaimed household of a registered segment as one atomic box."""
    reference = require_text(body, "ref", limit=72)
    source = require_text(body, "source", limit=80, default=role)
    incoming = require_text(body, "incoming")
    purpose = require_text(body, "purpose")
    editions = editions_module.read_live(conn, require_text(body, "editions", limit=80))
    if editions is None:
        raise BusinessError("Unavailable editions reference", code="stale_reference")
    roads = roads_module.read_live(conn, require_text(body, "roads", limit=80))
    if roads is None:
        raise BusinessError("Unavailable roads reference", code="stale_reference")
    step = 1 if roads["parity"] == "both" else 2
    claimed, taken = [], []
    for house_no in range(roads["first_no"], roads["last_no"] + 1, step):
        if claim_owner(conn, roads["districts_ref"], roads["official"], house_no) is not None:
            taken.append(house_no)
            continue
        record = {
            "house_no": house_no,
            "incoming": incoming,
            "purpose": purpose,
            "editions_ref": editions["ref"],
            "editions_revision": editions["revision"],
            "roads_ref": roads["ref"],
            "roads_revision": roads["revision"],
            **derive(conn, house_no, incoming, purpose, editions, roads),
        }
        claim_household(conn, roads, house_no, f"{reference}-{house_no}", source)
        save(conn, f"{reference}-{house_no}", 1, 0, source, None, record)
        claimed.append(house_no)
    return {"ref": reference, "roads_ref": roads["ref"], "claimed": claimed, "taken": taken}


def available(conn, body, role):
    cursor = require_text(body, "after", limit=80, default="", allow_empty=True)
    maximum = require_int(body, "limit", 1, 1000, default=25)
    official = require_text(body, "official", limit=400, default="", allow_empty=True)
    sql = (
        "SELECT r.* FROM readbacks_current AS r"
        " JOIN editions_current AS e ON e.ref=r.editions_ref AND e.revision=r.editions_revision AND e.withdrawn=0"
        " JOIN roads_current AS ro ON ro.ref=r.roads_ref AND ro.revision=r.roads_revision AND ro.withdrawn=0"
        " JOIN districts_current AS d ON d.ref=ro.districts_ref AND d.revision=ro.districts_revision AND d.withdrawn=0"
        " WHERE r.ref>? AND r.withdrawn=0"
    )
    params = [cursor]
    if official:
        sql += " AND ro.official=?"
        params.append(official)
    sql += " ORDER BY r.ref LIMIT ?"
    params.append(maximum)
    entries = [dict(row) for row in conn.execute(sql, params)]
    return {"entries": entries, "after": entries[-1]["ref"] if len(entries) == maximum else None}

"""Export materialized VNDB data into the compact VNX1 binary index format (`vndb.vnidx`)."""

from __future__ import annotations

import struct
import time
from collections import defaultdict
from pathlib import Path

import duckdb
import zstandard as zstd

from .utils import elapsed_ms, log

VNX_MAGIC = b"VNX1"
SCHEMA_VERSION = 1
INDEX_FILENAME = "vndb.vnidx"
COMPRESSION_NONE = 0
COMPRESSION_ZSTD = 1

SEX_MAP = {"": 0, "f": 1, "m": 2, "b": 3, "n": 4}
GENDER_MAP = {"": 0, "f": 1, "m": 2, "o": 3, "a": 4}

# Row shapes passed to `_serialize_vnidx`:
#   vn:   (id, title, aliases, rating, average, votecount, score_x100, length, devstatus, olang, release_date, has_ero, is_uncensored)
#   char: (id, name, latin, aliases, score, sex, gender)
#   meta: (id, name, latin, score, aliases)  -- tag / trait / staff / producer (tag & trait latin is "")
VnRow = tuple[int, str, list[str], int, int, int, int, int, int, str, int, bool, bool]
CharRow = tuple[int, str, str, list[str], int, str, str]
MetaRow = tuple[int, str, str, int, list[str]]


def _parse_int_id(raw: object) -> int:
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if s and not s[0].isdigit():
        s = s[1:]
    return int(s)


def _clean(text: str | None) -> str:
    # Strings are NUL-terminated in the index, so NUL bytes must never appear inside them.
    return (text or "").replace("\x00", "").strip()


def _write_varint(buf: bytearray, val: int) -> None:
    if val < 0:
        raise ValueError(f"negative varint value: {val}")
    while val >= 0x80:
        buf.append((val & 0x7F) | 0x80)
        val >>= 7
    buf.append(val)


def _write_varints(buf: bytearray, values) -> None:
    for v in values:
        _write_varint(buf, v)


def _write_asc_delta(buf: bytearray, values: list[int]) -> None:
    """Non-decreasing values as deltas from the previous value (the first value is a delta from 0)."""
    prev = 0
    for v in values:
        _write_varint(buf, v - prev)
        prev = v


def _write_desc_delta(buf: bytearray, values: list[int]) -> None:
    for idx, v in enumerate(values):
        _write_varint(buf, v if idx == 0 else values[idx - 1] - v)


def _write_tie_delta_ids(buf: bytearray, ids: list[int], scores: list[int]) -> None:
    """IDs in (score DESC, id ASC) order: delta-coded inside runs of equal score, absolute otherwise."""
    for idx, v in enumerate(ids):
        tie = idx > 0 and scores[idx] == scores[idx - 1]
        _write_varint(buf, v - ids[idx - 1] if tie else v)


def _write_postings(buf: bytearray, lists: list[list[int]], attrs: list[list[int]] | None = None) -> None:
    """Split-stream postings: all counts, then all ascending-delta ordinals, then all 1-byte attributes."""
    _write_varints(buf, (len(lst) for lst in lists))
    for lst in lists:
        _write_asc_delta(buf, lst)
    if attrs is not None:
        for a in attrs:
            buf.extend(bytes(a))


def _dedup_extra_aliases(aliases: list[str] | None, *skip: str | None) -> list[str]:
    excluded = {_clean(s) for s in skip} - {""}
    return sorted({_clean(a) for a in aliases or []} - excluded - {""})


def _build_dict(values: list[str]) -> tuple[list[str], dict[str, int]]:
    entries = [""] + sorted({_clean(v) for v in values} - {""})
    return entries, {s: i for i, s in enumerate(entries)}


def _serialize_vnidx(
    *,
    vns: list[VnRow],
    chars: list[CharRow],
    tags: list[MetaRow],
    traits: list[MetaRow],
    staff: list[MetaRow],
    producers: list[MetaRow],
    tag_children_raw: list[tuple[int, int]],
    trait_children_raw: list[tuple[int, int]],
    vn_tags_raw: list[tuple[int, int, int]],
    char_traits_raw: list[tuple[int, int]],
    vn_staff_raw: list[tuple[int, int, str]],
    vn_producers_raw: list[tuple[int, int]],
    char_vns_raw: list[tuple[int, int, str]],
    char_vas_raw: list[tuple[int, int, int]],
    out_path: Path,
    zstd_level: int,
) -> dict[str, int]:
    """Pack structured tables into a VNX1 binary file and return entity/edge counts.

    Payload layout (all integers ULEB128 unless noted):
      1. counts: vns, chars, tags, traits, staff, producers, olangs, staff_roles, char_roles
      2. VN columns (score DESC, id ASC): score_x100 (desc delta), id (tie delta), rating, average,
         votecount, release_date, packed_meta (raw u8), olang_id, alias_count
      3. Char columns (score DESC, id ASC): score (desc delta), id (tie delta), sex_gender (raw u8), alias_count
      4. tag / trait / staff / producer columns (id ASC): id (asc delta), score, alias_count
      5. tag / trait DAG child lists: per node count + asc-delta child ordinals
      6. vn -> tag ordinals in rank order: counts, ordinals
      7. split-stream postings: trait -> char, staff -> (vn, role), producer -> vn, vn -> (char, role)
      8. va -> (char, vn): counts, asc-delta char ordinals, vn refs
         (k + 1 = k-th distinct vn of that char in vn -> char postings, 0 = escape followed by raw vn ordinal)
      9. NUL-terminated UTF-8 strings: dictionaries, then grouped per entity
         (vn: title + aliases; char: name, latin + aliases; tag/trait: name + aliases;
          staff/producer: name, latin + aliases)
    """
    t0 = time.perf_counter()

    # VNs & Chars: score DESC, id ASC (zero-cost score ordering); meta entities: id ASC (binary search)
    vns.sort(key=lambda r: (-r[6], r[0]))
    chars.sort(key=lambda r: (-r[4], r[0]))
    metas = (tags, traits, staff, producers)
    for rows in metas:
        rows.sort(key=lambda r: r[0])

    vn_ord = {r[0]: i for i, r in enumerate(vns)}
    char_ord = {r[0]: i for i, r in enumerate(chars)}
    tag_ord, trait_ord, staff_ord, producer_ord = ({r[0]: i for i, r in enumerate(rows)} for rows in metas)

    olangs, olang_map = _build_dict([r[9] for r in vns])
    staff_roles, staff_role_map = _build_dict([r[2] for r in vn_staff_raw])
    char_roles, char_role_map = _build_dict([r[2] for r in char_vns_raw])
    for label, dic in (("staff", staff_roles), ("char", char_roles)):
        if len(dic) > 256:
            raise RuntimeError(f"too many distinct {label} roles ({len(dic)} > 256)")
    if len(tags) > 0x10000 or len(traits) > 0x10000:
        raise RuntimeError("tag/trait ordinals must fit in u16")

    vn_aliases = [_dedup_extra_aliases(r[2], r[1]) for r in vns]
    char_latins = ["" if _clean(r[2]) == _clean(r[1]) else _clean(r[2]) for r in chars]
    char_aliases = [_dedup_extra_aliases(r[3], r[1], r[2]) for r in chars]
    meta_latins = [["" if _clean(r[2]) == _clean(r[1]) else _clean(r[2]) for r in rows] for rows in metas]
    meta_aliases = [[_dedup_extra_aliases(r[4], r[1], r[2]) for r in rows] for rows in metas]

    buf = bytearray()

    # 1. counts
    _write_varints(buf, (len(vns), len(chars), *(len(rows) for rows in metas)))
    _write_varints(buf, (len(olangs), len(staff_roles), len(char_roles)))

    # 2. VN columns
    vn_scores = [r[6] for r in vns]
    _write_desc_delta(buf, vn_scores)
    _write_tie_delta_ids(buf, [r[0] for r in vns], vn_scores)
    for col in (3, 4, 5, 10):  # rating, average, votecount, release_date
        _write_varints(buf, (r[col] for r in vns))
    buf.extend(
        max(0, min(7, r[7])) | (max(0, min(3, r[8])) << 3) | (int(r[11]) << 5) | (int(r[12]) << 6) for r in vns
    )
    _write_varints(buf, (olang_map.get(_clean(r[9]), 0) for r in vns))
    _write_varints(buf, (len(a) for a in vn_aliases))

    # 3. Char columns
    char_scores = [r[4] for r in chars]
    _write_desc_delta(buf, char_scores)
    _write_tie_delta_ids(buf, [r[0] for r in chars], char_scores)
    buf.extend(
        (SEX_MAP.get(_clean(r[5]).lower(), 0) & 0x0F) | ((GENDER_MAP.get(_clean(r[6]).lower(), 0) & 0x0F) << 4)
        for r in chars
    )
    _write_varints(buf, (len(a) for a in char_aliases))

    # 4. tag / trait / staff / producer columns
    for rows, aliases in zip(metas, meta_aliases):
        _write_asc_delta(buf, [r[0] for r in rows])
        _write_varints(buf, (r[3] for r in rows))
        _write_varints(buf, (len(a) for a in aliases))

    # 5. DAG child lists
    dag_edge_counts = []
    for raw, ords in ((tag_children_raw, tag_ord), (trait_children_raw, trait_ord)):
        children: list[set[int]] = [set() for _ in range(len(ords))]
        for pid, cid in raw:
            p, c = ords.get(pid), ords.get(cid)
            if p is not None and c is not None and p != c:
                children[p].add(c)
        for ch in children:
            _write_varint(buf, len(ch))
            _write_asc_delta(buf, sorted(ch))
        dag_edge_counts.append(sum(len(ch) for ch in children))

    # 6. vn -> tag ordinals in rank order (rank itself is implied by position)
    vn_tag_best: list[dict[int, int]] = [{} for _ in range(len(vns))]
    for tid, vid, rank in vn_tags_raw:
        to, vo = tag_ord.get(tid), vn_ord.get(vid)
        if to is not None and vo is not None:
            best = vn_tag_best[vo]
            best[to] = min(best.get(to, rank), rank)
    vn_tag_lists = [[to for to, _ in sorted(best.items(), key=lambda kv: (kv[1], kv[0]))] for best in vn_tag_best]
    _write_varints(buf, (len(lst) for lst in vn_tag_lists))
    for lst in vn_tag_lists:
        _write_varints(buf, lst)

    # 7a. trait -> char
    trait_chars: list[set[int]] = [set() for _ in range(len(traits))]
    for tid, cid in char_traits_raw:
        to, co = trait_ord.get(tid), char_ord.get(cid)
        if to is not None and co is not None:
            trait_chars[to].add(co)
    _write_postings(buf, [sorted(s) for s in trait_chars])

    # 7b. staff -> (vn, role)
    staff_vns: list[set[tuple[int, int]]] = [set() for _ in range(len(staff))]
    for sid, vid, role in vn_staff_raw:
        so, vo = staff_ord.get(sid), vn_ord.get(vid)
        if so is not None and vo is not None:
            staff_vns[so].add((vo, staff_role_map.get(_clean(role), 0)))
    staff_items = [sorted(s) for s in staff_vns]
    _write_postings(buf, [[v for v, _ in it] for it in staff_items], [[r for _, r in it] for it in staff_items])

    # 7c. producer -> vn
    producer_vns: list[set[int]] = [set() for _ in range(len(producers))]
    for pid, vid in vn_producers_raw:
        po, vo = producer_ord.get(pid), vn_ord.get(vid)
        if po is not None and vo is not None:
            producer_vns[po].add(vo)
    _write_postings(buf, [sorted(s) for s in producer_vns])

    # 7d. vn -> (char, role)
    vn_chars: list[set[tuple[int, int]]] = [set() for _ in range(len(vns))]
    for vid, cid, role in char_vns_raw:
        vo, co = vn_ord.get(vid), char_ord.get(cid)
        if vo is not None and co is not None:
            vn_chars[vo].add((co, char_role_map.get(_clean(role), 0)))
    vn_char_items = [sorted(s) for s in vn_chars]
    _write_postings(buf, [[c for c, _ in it] for it in vn_char_items], [[r for _, r in it] for it in vn_char_items])

    # 8. va -> (char, vn), vn encoded relative to the char's own (distinct, ascending) vn list
    char_vn_sets: list[set[int]] = [set() for _ in range(len(chars))]
    for vo, items in enumerate(vn_char_items):
        for co, _ in items:
            char_vn_sets[co].add(vo)
    char_vn_local = [{vo: k for k, vo in enumerate(sorted(s))} for s in char_vn_sets]
    va_items: list[set[tuple[int, int]]] = [set() for _ in range(len(staff))]
    for sid, cid, vid in char_vas_raw:
        so, co, vo = staff_ord.get(sid), char_ord.get(cid), vn_ord.get(vid)
        if so is not None and co is not None and vo is not None:
            va_items[so].add((co, vo))
    va_sorted = [sorted(s) for s in va_items]
    _write_varints(buf, (len(it) for it in va_sorted))
    for it in va_sorted:
        _write_asc_delta(buf, [co for co, _ in it])
    for it in va_sorted:
        for co, vo in it:
            k = char_vn_local[co].get(vo)
            if k is None:
                buf.append(0)
                _write_varint(buf, vo)
            else:
                _write_varint(buf, k + 1)

    # 9. NUL-terminated strings, grouped per entity
    def put(text: str) -> None:
        buf.extend(_clean(text).encode("utf-8"))
        buf.append(0)

    for dic in (olangs, staff_roles, char_roles):
        for s in dic:
            put(s)
    for r, aliases in zip(vns, vn_aliases):
        put(r[1])
        for a in aliases:
            put(a)
    for r, latin, aliases in zip(chars, char_latins, char_aliases):
        put(r[1])
        put(latin)
        for a in aliases:
            put(a)
    for i, (rows, latins, aliases_col) in enumerate(zip(metas, meta_latins, meta_aliases)):
        has_latin = i >= 2  # staff & producer
        for r, latin, aliases in zip(rows, latins, aliases_col):
            put(r[1])
            if has_latin:
                put(latin)
            for a in aliases:
                put(a)

    uncompressed = bytes(buf)
    if zstd_level > 0:
        payload = zstd.ZstdCompressor(level=zstd_level).compress(uncompressed)
        compression = COMPRESSION_ZSTD
    else:
        payload = uncompressed
        compression = COMPRESSION_NONE

    header = struct.pack(
        "<4sIB3sIII",
        VNX_MAGIC,
        SCHEMA_VERSION,
        compression,
        b"\x00\x00\x00",
        len(uncompressed),
        len(payload),
        0,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(header + payload)

    log(
        f"wrote {out_path.name}: {len(uncompressed) / 1024 / 1024:.2f} MiB raw -> "
        f"{(len(header) + len(payload)) / 1024 / 1024:.2f} MiB (zstd-{zstd_level}) "
        f"in {elapsed_ms(t0)}ms"
    )
    return {
        "vns": len(vns),
        "chars": len(chars),
        "tags": len(tags),
        "traits": len(traits),
        "staff": len(staff),
        "producers": len(producers),
        "vn_tags": sum(len(lst) for lst in vn_tag_lists),
        "char_traits": sum(len(s) for s in trait_chars),
        "vn_staff": sum(len(it) for it in staff_items),
        "vn_producers": sum(len(s) for s in producer_vns),
        "char_vns": sum(len(it) for it in vn_char_items),
        "char_vas": sum(len(it) for it in va_sorted),
        "tag_dag_edges": dag_edge_counts[0],
        "trait_dag_edges": dag_edge_counts[1],
    }


def export_vnidx_from_duckdb(
    conn: duckdb.DuckDBPyConnection,
    out_path: Path,
    zstd_level: int = 19,
) -> dict[str, int]:
    """Read materialized tables from DuckDB and export `vndb.vnidx`."""
    required = {
        "vn_summary",
        "char_summary",
        "entity_meta",
        "norm_name",
        "vn_tag_ids",
        "tag_parents",
        "vn_staff_ids",
        "vn_producer_ids",
        "char_trait_ids",
        "trait_parents",
        "char_vn_ids",
        "char_va_ids",
    }
    existing = {row[0] for row in conn.execute("SHOW TABLES").fetchall()}
    missing = sorted(required - existing)
    if missing:
        raise RuntimeError(f"Expected materialized tables missing: {', '.join(missing)}")

    def rows(sql: str) -> list[tuple]:
        return conn.execute(sql).fetchall()

    def nn(v: object) -> int:
        return max(0, int(v or 0))

    # Extra aliases for tag/trait/staff/producer
    extra_aliases: dict[tuple[str, int], list[str]] = defaultdict(list)
    for et, raw_id, name in rows(
        """
        SELECT entity_type, id, normed_name
        FROM main.norm_name
        WHERE entity_type IN ('tag', 'trait', 'staff', 'producer')
          AND normed_name IS NOT NULL AND trim(normed_name) <> ''
        """
    ):
        extra_aliases[(et, _parse_int_id(raw_id))].append(name)

    vns: list[VnRow] = []
    for row in rows(
        """
        SELECT id, titles, alias, rating, average, votecount, score,
               length, devstatus, olang, release_date, has_ero, is_uncensored
        FROM main.vn_summary
        """
    ):
        vid = _parse_int_id(row[0])
        vns.append((
            vid,
            _clean(row[1]) or f"v{vid}",
            list(row[2] or []),
            nn(row[3]),
            nn(row[4]),
            nn(row[5]),
            max(0, int(round(float(row[6] or 0.0) * 100.0))),
            nn(row[7]),
            nn(row[8]),
            _clean(row[9]),
            nn(row[10]),
            bool(row[11]),
            bool(row[12]),
        ))

    chars: list[CharRow] = []
    for cid_raw, pname, latin, aliases, score, sex, gender in rows(
        """
        SELECT id, primary_name, primary_name_latin, all_aliases, score, sex, gender
        FROM main.char_summary
        """
    ):
        cid = _parse_int_id(cid_raw)
        chars.append((cid, _clean(pname or latin) or f"c{cid}", _clean(latin), list(aliases or []), nn(score), sex or "", gender or ""))

    metas: dict[str, list[MetaRow]] = {"tag": [], "trait": [], "staff": [], "producer": []}
    prefixes = {"tag": "g", "trait": "i", "staff": "s", "producer": "p"}
    for et, raw_id, pname, lname, sc in rows(
        "SELECT entity_type, id, primary_name, latin_name, score FROM main.entity_meta"
    ):
        if et not in metas:
            continue
        eid = _parse_int_id(raw_id)
        name = _clean(pname or lname) or f"{prefixes[et]}{eid}"
        metas[et].append((eid, name, _clean(lname), max(0, int(round(float(sc or 0)))), extra_aliases.get((et, eid), [])))

    def id_pairs(sql: str) -> list[tuple[int, int]]:
        return [(_parse_int_id(a), _parse_int_id(b)) for a, b in rows(sql)]

    def id_pairs_with_role(sql: str) -> list[tuple[int, int, str]]:
        return [(_parse_int_id(a), _parse_int_id(b), r or "") for a, b, r in rows(sql)]

    return _serialize_vnidx(
        vns=vns,
        chars=chars,
        tags=metas["tag"],
        traits=metas["trait"],
        staff=metas["staff"],
        producers=metas["producer"],
        tag_children_raw=id_pairs("SELECT parent_id, child_id FROM main.tag_parents"),
        trait_children_raw=id_pairs("SELECT parent_id, child_id FROM main.trait_parents"),
        vn_tags_raw=[
            (_parse_int_id(t), _parse_int_id(v), int(r or 0))
            for t, v, r in rows("SELECT tag_id, vn_id, rank FROM main.vn_tag_ids")
        ],
        char_traits_raw=id_pairs("SELECT trait_id, char_id FROM main.char_trait_ids"),
        vn_staff_raw=id_pairs_with_role("SELECT staff_id, vn_id, role FROM main.vn_staff_ids"),
        vn_producers_raw=id_pairs("SELECT producer_id, vn_id FROM main.vn_producer_ids"),
        char_vns_raw=id_pairs_with_role("SELECT vn_id, char_id, role FROM main.char_vn_ids"),
        char_vas_raw=[
            (_parse_int_id(va), _parse_int_id(c), _parse_int_id(v))
            for va, c, v in rows("SELECT va_id, char_id, vn_id FROM main.char_va_ids")
        ],
        out_path=out_path,
        zstd_level=zstd_level,
    )

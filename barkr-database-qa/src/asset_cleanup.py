"""Plan selected-asset deletion without dropping tables or clearing lookups."""
from __future__ import annotations

from dataclasses import dataclass
import heapq

from psycopg2 import sql


ROOT_TABLES = {"SaleEvent", "AssetListing", "AuctionSale", "AuctionLot"}
SHARED_TABLES = {"AssetType", "Source", "AuctionHouse", "Location", "Currency", "PricingType", "DataSource"}


@dataclass(frozen=True)
class ForeignKey:
    child: str
    parent: str
    child_columns: tuple[str, ...]
    parent_columns: tuple[str, ...]


@dataclass(frozen=True)
class Predicate:
    query: object
    parameters: tuple


@dataclass
class CleanupPlan:
    predicates: dict[str, Predicate]
    delete_order: list[str]
    counts: dict[str, int]
    clear_price_pointer: bool


def _alias(table):
    return sql.Identifier("cleanup_" + table)


def _relation(table):
    return sql.Identifier("public", table)


def _topological(nodes, edges):
    successors = {node: set() for node in nodes}
    degrees = dict.fromkeys(nodes, 0)
    for parent, child in set(edges):
        successors[parent].add(child)
        degrees[child] += 1
    ready = [node for node, degree in degrees.items() if degree == 0]
    heapq.heapify(ready)
    result = []
    while ready:
        node = heapq.heappop(ready)
        result.append(node)
        for child in sorted(successors[node]):
            degrees[child] -= 1
            if degrees[child] == 0:
                heapq.heappush(ready, child)
    if len(result) != len(nodes):
        raise ValueError("Unrecognized foreign-key cycle; no deletion was performed.")
    return result


def _price_pointer(fk):
    return (fk.child, fk.parent, fk.child_columns, fk.parent_columns) == (
        "AssetListing", "AssetPrice", ("asset_price_id",), ("asset_price_id",))


def _child_predicate(fk, parent):
    joins = sql.SQL(" AND ").join(
        sql.SQL("{}.{} = {}.{}").format(_alias(fk.child), sql.Identifier(child), _alias(fk.parent), sql.Identifier(target))
        for child, target in zip(fk.child_columns, fk.parent_columns)
    )
    return Predicate(sql.SQL("EXISTS (SELECT 1 FROM {} AS {} WHERE {} AND ({}))").format(
        _relation(fk.parent), _alias(fk.parent), joins, parent.query), parent.parameters)


def inspect_schema(cur):
    cur.execute("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public'")
    columns = {}
    for table, column in cur.fetchall():
        columns.setdefault(table, set()).add(column)
    cur.execute('''SELECT child.relname,parent.relname,
        ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(attnum,ord)
              JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum ORDER BY k.ord),
        ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(attnum,ord)
              JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.attnum ORDER BY k.ord)
        FROM pg_constraint c JOIN pg_class child ON child.oid=c.conrelid
        JOIN pg_namespace cn ON cn.oid=child.relnamespace
        JOIN pg_class parent ON parent.oid=c.confrelid
        JOIN pg_namespace pn ON pn.oid=parent.relnamespace
        WHERE c.contype='f' AND cn.nspname='public' AND pn.nspname='public' ''')
    foreign_keys = [ForeignKey(child, parent, tuple(source), tuple(target)) for child, parent, source, target in cur.fetchall()]
    return columns, foreign_keys


def make_predicates(columns, foreign_keys, asset_types):
    if not {"asset_type_id", "asset_type"}.issubset(columns.get("AssetType", ())):
        raise ValueError("The database has no supported public.AssetType mapping.")
    predicates = {}
    for sale in ("SaleEvent", "AuctionSale"):
        if "asset_type_id" in columns.get(sale, ()):
            predicates[sale] = Predicate(sql.SQL('{}."asset_type_id" IN (SELECT "asset_type_id" FROM public."AssetType" WHERE LOWER(BTRIM("asset_type")) = ANY(%s))').format(_alias(sale)), (list(asset_types),))
    for listing, sale, key in (("AssetListing", "SaleEvent", "sale_event_id"), ("AuctionLot", "AuctionSale", "auction_sale_id")):
        if sale in predicates and key in columns.get(listing, ()) and key in columns.get(sale, ()):
            predicates[listing] = _child_predicate(ForeignKey(listing, sale, (key,), (key,)), predicates[sale])
    if not predicates:
        raise ValueError("No supported current or legacy asset-listing path was found.")
    roots = set(predicates)
    nodes = set(roots)
    while True:
        children = {fk.child for fk in foreign_keys if fk.parent in nodes and fk.child not in ROOT_TABLES}
        if children & SHARED_TABLES:
            raise ValueError("A shared lookup depends on a listing; review the schema before cleanup.")
        expanded = nodes | children
        if expanded == nodes:
            break
        nodes = expanded
    selection_edges = [(fk.parent, fk.child) for fk in foreign_keys if fk.parent in nodes and fk.child in nodes and fk.child not in roots]
    for table in _topological(nodes, selection_edges):
        if table in predicates:
            continue
        parts = [_child_predicate(fk, predicates[fk.parent]) for fk in foreign_keys if fk.child == table and fk.parent in predicates]
        predicates[table] = Predicate(
            sql.SQL(" OR ").join(sql.SQL("({})").format(part.query) for part in parts),
            tuple(value for part in parts for value in part.parameters),
        )
    deletion_edges = [(fk.parent, fk.child) for fk in foreign_keys if fk.parent in nodes and fk.child in nodes and not _price_pointer(fk)]
    return predicates, list(reversed(_topological(nodes, deletion_edges)))


def build_plan(cur, asset_types):
    columns, foreign_keys = inspect_schema(cur)
    predicates, order = make_predicates(columns, foreign_keys, asset_types)
    counts = {}
    for table in order:
        predicate = predicates[table]
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {} AS {} WHERE {}").format(
            _relation(table), _alias(table), predicate.query), predicate.parameters)
        counts[table] = cur.fetchone()[0]
    return CleanupPlan(predicates, order, counts,
                       "AssetListing" in predicates and "asset_price_id" in columns.get("AssetListing", ()))


def execute_plan(cur, plan):
    """Caller owns the transaction; any unexpected dependency rolls it all back."""
    if plan.clear_price_pointer and plan.counts.get("AssetListing", 0):
        predicate = plan.predicates["AssetListing"]
        cur.execute(sql.SQL('UPDATE {} AS {} SET "asset_price_id"=NULL WHERE {}').format(
            _relation("AssetListing"), _alias("AssetListing"), predicate.query), predicate.parameters)
    deleted = {}
    for table in plan.delete_order:
        if not plan.counts[table]:
            deleted[table] = 0
            continue
        predicate = plan.predicates[table]
        cur.execute(sql.SQL("DELETE FROM {} AS {} WHERE {}").format(
            _relation(table), _alias(table), predicate.query), predicate.parameters)
        deleted[table] = cur.rowcount
        if deleted[table] != plan.counts[table]:
            raise RuntimeError(f"{table} changed during cleanup; transaction must be rolled back.")
    return deleted

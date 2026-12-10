"""Select bounded QA samples without rewriting source data."""
from collections import Counter
from dataclasses import replace

from .input_validator import InputBatch


def record_source_name(record: dict) -> str | None:
    for field in ("source_name", "auction_house"):
        value = record.get(field)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def source_label(name: str | None) -> str:
    return name if name is not None else "<missing source_name/auction_house>"


def source_counts(batch: InputBatch) -> Counter:
    return Counter(record_source_name(record) for record in batch.records)


def print_source_inventory(batches: list[InputBatch]) -> Counter:
    totals = Counter()
    print("\nSources in selected input files (after asset filtering):")
    for batch in batches:
        counts = source_counts(batch)
        print(f"{batch.path.name}: {len(counts)} distinct source_name values, {len(batch.records)} listings")
        for name, count in counts.items():
            print(f"  {source_label(name)}: {count} listings")
        totals.update(counts)
    print(f"Total: {len(totals)} distinct sources across selected files.")
    return totals


def _prompt_source_limit(name: str | None, available: int) -> int | None:
    while True:
        try:
            answer = input(f"Listings for {source_label(name)} ({available} available): number, 0 to skip, or 'all' [all]: ").strip()
        except EOFError:
            raise SystemExit("No source listing count supplied; run cancelled before database connection.")
        if not answer or answer.lower() == "all":
            return None
        try:
            count = int(answer)
        except ValueError:
            count = -1
        if count >= 0:
            return count
        print("Enter a non-negative whole number, or 'all'.")


def select_source_batches(batches: list[InputBatch], totals: Counter, *, limit: int | None = None,
                          prompt: bool = False) -> list[InputBatch]:
    limits = {name: _prompt_source_limit(name, available) if prompt else limit
              for name, available in totals.items()}
    remaining = {name: totals[name] if count is None else min(count, totals[name]) for name, count in limits.items()}
    print("\nSelected listings per source (shared across selected files):")
    for name, count in remaining.items():
        requested = "all" if limits[name] is None else limits[name]
        print(f"  {source_label(name)}: {count} of {totals[name]} (requested {requested})")
    selected = []
    for batch in batches:
        records = []
        indices = []
        original_indices = batch.source_record_indices or tuple(range(1, len(batch.records) + 1))
        for index, record in zip(original_indices, batch.records):
            name = record_source_name(record)
            if remaining[name] > 0:
                records.append(record)
                indices.append(index)
                remaining[name] -= 1
        if records:
            selected.append(replace(batch, records=tuple(records), source_record_indices=tuple(indices),
                                    asset_type_counts=dict(Counter(str(record["asset_type"]) for record in records))))
    print(f"Total selected: {sum(len(batch.records) for batch in selected)} listings.")
    return selected


def records_grouped_by_source(batches: list[InputBatch]):
    groups = {}
    for batch in batches:
        for record in batch.records:
            groups.setdefault(record_source_name(record), []).append(record)
    for records in groups.values():
        yield from records


def select_balanced_asset_batches(batches: list[InputBatch], limit: int = 50) -> list[InputBatch]:
    """Split each asset's budget evenly, redistributing shortages to other sources."""
    if limit <= 0:
        raise ValueError("Balanced sample limit must be positive.")
    available = {}
    for batch in batches:
        for record in batch.records:
            asset = str(record["asset_type"]).strip().lower()
            available.setdefault(asset, Counter())[record_source_name(record)] += 1

    remaining = {}
    print(f"\nBalanced Database QA: up to {limit} lots per asset type.")
    for asset, counts in available.items():
        quotas = Counter({name: 0 for name in counts})
        budget = min(limit, sum(counts.values()))
        # Round-robin allocation also handles remainders and sources with few lots.
        while budget:
            for name, count in counts.items():
                if budget and quotas[name] < count:
                    quotas[name] += 1
                    budget -= 1
        print(f"  {asset.title()}: {sum(quotas.values())} of {sum(counts.values())} lots")
        if sum(counts.values()) < limit:
            print(f"    Shortfall: only {sum(counts.values())} lots available (target {limit}).")
        for name, count in counts.items():
            remaining[(asset, name)] = quotas[name]
            print(f"    {source_label(name)}: {quotas[name]} of {count}")

    selected = []
    for batch in batches:
        records, indices = [], []
        original_indices = batch.source_record_indices or tuple(range(1, len(batch.records) + 1))
        for index, record in zip(original_indices, batch.records):
            key = (str(record["asset_type"]).strip().lower(), record_source_name(record))
            if remaining[key]:
                records.append(record)
                indices.append(index)
                remaining[key] -= 1
        if records:
            selected.append(replace(batch, records=tuple(records), source_record_indices=tuple(indices),
                                    asset_type_counts=dict(Counter(str(record["asset_type"]) for record in records))))
    return selected

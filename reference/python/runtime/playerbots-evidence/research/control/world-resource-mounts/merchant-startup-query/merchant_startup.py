"""Project startup merchant candidates from resident main tables 95, 50 and 41."""

from collections import Counter
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from read_table import parse_int
from table_loader import Row, Table

MERCHANT_TABLE = 95
PRODUCT_TABLE = 50
ITEM_TABLE = 41
MERCHANT_INPUT_TABLES = (MERCHANT_TABLE, PRODUCT_TABLE, ITEM_TABLE)
REQUIRED_COLUMNS = {
    MERCHANT_TABLE: {0: 0, 1: 0, 2: 4},
    PRODUCT_TABLE: {0: 0, 1: 0},
    ITEM_TABLE: {0: 0, 37: 0},
}


@dataclass(frozen=True)
class RowSource:
    table_id: int
    path: str
    line: int

    @classmethod
    def from_row(cls, table_id, row):
        return cls(table_id, row.path, row.line)


@dataclass(frozen=True)
class TableSource:
    table_id: int
    status: str
    members: tuple[Mapping, ...]
    missing_members: tuple[str, ...]


@dataclass(frozen=True)
class ProductReference:
    ordinal: int
    product_id: int | None
    status: str
    product_source: RowSource | None = None
    item_id: int | None = None
    item_source: RowSource | None = None
    item_column_37: int | None = None


@dataclass(frozen=True)
class MerchantEntry:
    merchant_id: int | None
    merchant_type: int | None
    status: str
    source: RowSource
    references: tuple[ProductReference, ...] = ()

    def candidates(self):
        return tuple(reference for reference in self.references if reference.status == "candidate")


def _cell(row, column):
    return row.cells[column] if column < len(row.cells) else ""


def _integer(raw):
    # Native integer reads default empty cells to zero. Malformed text remains a diagnostic.
    return parse_int(raw) if raw.strip() else 0


def _lookup(table, source, key, kind, direct_index):
    if table is None:
        return None, f"{kind}_table_unavailable"
    if key in table.ambiguous and not direct_index:
        return None, f"ambiguous_{kind}"
    row = table.by_key.get(key)
    if row is not None:
        return row, "found"
    if source.missing_members:
        return None, f"{kind}_table_incomplete"
    return None, f"missing_{kind}"


def _direct_index(table):
    return (table is not None and bool(table.by_key)
            and 0 <= min(table.by_key) <= max(table.by_key) <= 65_529)


def _reference(ordinal, token, tables, sources, direct):
    try:
        product_id = _integer(token)
    except ValueError:
        return ProductReference(ordinal, None, "invalid_product_id")

    product, status = _lookup(
        tables.get(PRODUCT_TABLE), sources[PRODUCT_TABLE], product_id, "product", direct[PRODUCT_TABLE]
    )
    if product is None:
        return ProductReference(ordinal, product_id, status)

    product_source = RowSource.from_row(PRODUCT_TABLE, product)
    try:
        item_id = _integer(_cell(product, 1))
    except ValueError:
        return ProductReference(ordinal, product_id, "invalid_item_id", product_source)
    if item_id == 0:
        return ProductReference(ordinal, product_id, "zero_item", product_source, item_id)

    item, status = _lookup(tables.get(ITEM_TABLE), sources[ITEM_TABLE], item_id, "item", direct[ITEM_TABLE])
    if item is None:
        return ProductReference(ordinal, product_id, status, product_source, item_id)

    item_source = RowSource.from_row(ITEM_TABLE, item)
    try:
        flag = _integer(_cell(item, 37))
    except ValueError:
        return ProductReference(ordinal, product_id, "invalid_item_flag", product_source, item_id, item_source)
    status = "item_excluded" if flag == 1 else "candidate"
    return ProductReference(ordinal, product_id, status, product_source, item_id, item_source, flag)


@dataclass(frozen=True)
class MerchantStartupIndex:
    entries: tuple[MerchantEntry, ...]
    by_merchant: Mapping[int, MerchantEntry]
    sources: Mapping[int, TableSource]

    @classmethod
    def from_tables(cls, tables: Mapping[int, Table], missing_members=None):
        """Use loaded main table objects. Iterate 95 rows and preserve every column-2 occurrence."""
        missing_members = missing_members or {}
        sources = {}
        available = {}
        for table_id, required in REQUIRED_COLUMNS.items():
            table = tables.get(table_id)
            if table is None:
                status = "unavailable"
                members = ()
            else:
                members = tuple(MappingProxyType(dict(member)) for member in table.members)
                compatible = (table.registration.key_column == 0
                              and all(table.type_code(col) == code for col, code in required.items()))
                status = "available" if compatible else "incompatible_schema"
                if compatible:
                    available[table_id] = table
            sources[table_id] = TableSource(table_id, status, members, tuple(missing_members.get(table_id, ())))

        ordered, registered = [], {}
        if MERCHANT_TABLE in available and PRODUCT_TABLE in available:
            direct = {table_id: _direct_index(available.get(table_id)) for table_id in (PRODUCT_TABLE, ITEM_TABLE)}
            for row in available[MERCHANT_TABLE].records:
                source = RowSource.from_row(MERCHANT_TABLE, row)
                try:
                    merchant_id = _integer(_cell(row, 0))
                except ValueError:
                    ordered.append(MerchantEntry(None, None, "invalid_merchant_id", source))
                    continue
                if merchant_id <= 0:
                    ordered.append(MerchantEntry(merchant_id, None, "nonpositive_merchant_id", source))
                    continue
                if merchant_id in registered:
                    ordered.append(MerchantEntry(merchant_id, None, "duplicate_merchant", source))
                    continue
                try:
                    merchant_type = _integer(_cell(row, 1))
                except ValueError:
                    ordered.append(MerchantEntry(merchant_id, None, "invalid_merchant_type", source))
                    continue
                if merchant_type == 3:
                    entry = MerchantEntry(merchant_id, merchant_type, "deferred_type_3", source)
                else:
                    raw = _cell(row, 2)
                    references = tuple(_reference(i, token, available, sources, direct)
                                       for i, token in enumerate(raw.split("*"))) if raw.strip() else ()
                    entry = MerchantEntry(merchant_id, merchant_type, "registered", source, references)
                ordered.append(entry)
                registered[merchant_id] = entry
        return cls(tuple(ordered), MappingProxyType(registered), MappingProxyType(sources))

    def query(self, merchant_id):
        """Return the first registered row and its ordered references, or None."""
        return self.by_merchant.get(merchant_id)

    def summary(self):
        statuses = Counter(entry.status for entry in self.entries)
        reasons = Counter(reference.status for entry in self.entries for reference in entry.references)
        return {"merchant_rows": len(self.entries), "registered_merchants": len(self.by_merchant),
                "merchant_statuses": dict(statuses), "product_references": sum(reasons.values()),
                "reference_statuses": dict(reasons), "downstream_build": "unverified"}

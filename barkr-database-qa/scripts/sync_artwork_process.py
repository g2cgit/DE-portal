"""Refresh Artwork DB mappings from the supplied process workbook (read-only input)."""
import argparse
import copy
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path


def read_rows(path, sheet_name="ArtworkV2"):
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ["".join(item.itertext()) for item in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall("s:si", ns)]
        links = {item.attrib["Id"]: item.attrib["Target"] for item in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        sheets = ET.fromstring(archive.read("xl/workbook.xml")).findall("s:sheets/s:sheet", ns)
        sheet = next(item for item in sheets if item.attrib["name"] == sheet_name)
        target = links[sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]]
        root = ET.fromstring(archive.read(target.lstrip("/") if target.startswith("/") else "xl/" + target))
        result = []
        for row in root.findall("s:sheetData/s:row", ns):
            if int(row.attrib["r"]) == 1:
                continue
            values = {}
            for cell in row.findall("s:c", ns):
                value = cell.find("s:v", ns)
                text = value.text if value is not None else ""
                if cell.attrib.get("t") == "s":
                    text = strings[int(text)]
                elif cell.attrib.get("t") == "inlineStr":
                    text = "".join(cell.find("s:is", ns).itertext())
                values[re.sub(r"\d", "", cell.attrib["r"])] = text
            if values.get("A") and values.get("B"):
                result.append((int(row.attrib["r"]), values))
        return result


def sync(path, project):
    destination = project / "config/sot_feature_rules/artwork.json"
    rules = json.loads(destination.read_text(encoding="utf-8"))
    ddl = (project / "verified-barkr-database.sql").read_text(encoding="utf-8")
    tables = {m[1]: m[2] for m in re.finditer(r'CREATE TABLE public\."([^"]+)" \((.*?)\n\);', ddl, re.S)}
    mappings = []
    for row, cells in read_rows(path):
        table, column, source, process = (cells.get(key) for key in "ABCD")
        definition = re.search(rf'^\s+{re.escape(column)} (.*?)(?:,)?$', tables[table], re.M)
        if not definition:
            raise ValueError(f"Missing schema destination {table}.{column}")
        definition = definition[1]
        data_type = re.split(r" GENERATED| NOT NULL| PRIMARY KEY| REFERENCES| UNIQUE", definition)[0].rstrip(",")
        # FK source cells describe resolution, rather than scalar ID comparison.
        key = source if source != "\u2014" and (not column.endswith("_id") or column in {"sale_id", "json_id"}) else None
        mappings.append({
            "db_table": table, "db_column": column, "db_column_normalized": column,
            "db_data_type": data_type, "db_nullable": "NOT NULL" not in definition and "PRIMARY KEY" not in definition,
            "json_key": key, "json_key_normalized": key.lower() if key else None,
            "source_json_key": source, "process": process, "severity": "ERROR",
            "process_workbook": path.name, "process_sheet": "ArtworkV2", "process_source_row": row,
        })
        if table == 'ArtworkFeatures' and column == 'unit_id':
            mappings[-1].update(db_nullable=True, loading_policy='NULL_UNIT_WHEN_DIMENSIONS_ARE_MISSING')
        if table == 'ArtworkUnit' and column == 'unit':
            mappings[-1].update(source_nullable=True, loading_policy='NULL_UNIT_WHEN_DIMENSIONS_ARE_MISSING')
    aliases = {"auction_house": "source_name", "auction_title": "sale_title", "auction_url": "sale_url", "lot_number": "asset_number", "lot_url": "asset_url"}
    old_features = rules["features"]
    features = {}
    for key, feature in old_features.items():
        new_key = aliases.get(key, key)
        mapping = next((item for item in mappings if item["json_key"] and item["json_key"].lower() == new_key), None)
        if mapping:
            feature = copy.deepcopy(feature)
            feature.update(mapping)
            feature["source_feature_name"] = mapping["json_key"]
            feature["json_key_normalized"] = new_key
            features[new_key] = feature
            if new_key == 'unit':
                feature.update(nullable=True, missing_value={'allowed': True, 'representation': 'null_only_without_dimensions'},
                               rules=[rule for rule in feature.get('rules', []) if rule not in {'required_key', 'required_value', 'required'}])
    features["data_source"] = {
        **next(item for item in mappings if item["json_key"] == "data_source" and item["db_table"] == "DataSource"),
        "source_feature_name": "data_source", "data_type": "string", "json_data_type": "string",
        "nullable": False, "allowed_values": None, "rules": ["required_key", "required_value", "string"],
    }
    rules.update(features=features, mappings=mappings, mapping_count=len(mappings), feature_count=len(features),
                 process_workbook=path.name, process_sheet="ArtworkV2", database_mapping_source=path.name,
                 unit_null_policy='User-approved: normalize missing-unit markers to NULL only when length/width/height are all NULL. Store no unit lookup row. A supplied dimension requires mm, cm, or in.')
    destination.write_text(json.dumps(rules, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated {len(mappings)} Artwork mappings from {path.name}:ArtworkV2")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workbook", type=Path)
    args = parser.parse_args()
    sync(args.workbook, Path(__file__).resolve().parents[1])

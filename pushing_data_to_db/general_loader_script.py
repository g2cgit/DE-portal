

#!/usr/bin/env python3
"""Run the asset-specific Barkr loader selected below."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any


# Manually set these two values before running this script.
asset_class = "gpu" # The asset class of the JSON file.
input_json = "Data_Load/GPU/failed_lots_gpu_snapshot_scraping.json" # The path of the standardized JSON you will load to the DB.


LOADER_MODULES = {
    "artwork": "loader.barkr_artwork_db_loader",
    "car": "loader.barkr_car_db_loader",
    "card": "loader.barkr_card_db_loader",
    "gpu": "loader.barkr_gpu_db_loader",
    "jet": "loader.barkr_jet_db_loader",
    "jewelry": "loader.barkr_jewelry_db_loader",
    "memorabilia": "loader.barkr_memorabilia_db_loader",
    "watch": "loader.barkr_watch_db_loader",
}

ASSET_CLASS_ALIASES = {
    # Artwork
    "art": "artwork",
    "arts": "artwork",
    "artwork": "artwork",
    "artworks": "artwork",
    # Cars
    "auto": "car",
    "automobile": "car",
    "automobiles": "car",
    "autos": "car",
    "car": "car",
    "cars": "car",
    "vehicle": "car",
    "vehicles": "car",
    # Cards
    "card": "card",
    "cards": "card",
    "collectiblecard": "card",
    "collectiblecards": "card",
    "sportscard": "card",
    "sportscards": "card",
    "tradingcard": "card",
    "tradingcards": "card",
    # GPUs
    "gpu": "gpu",
    "gpus": "gpu",
    "graphicsprocessingunit": "gpu",
    "graphicsprocessingunits": "gpu",
    # Jets
    "aeroplane": "jet",
    "aeroplanes": "jet",
    "aircraft": "jet",
    "airplane": "jet",
    "airplanes": "jet",
    "jet": "jet",
    "jets": "jet",
    "privatejet": "jet",
    "privatejets": "jet",
    # Jewelry
    "jewel": "jewelry",
    "jewelery": "jewelry",
    "jewellery": "jewelry",
    "jewelry": "jewelry",
    "jewels": "jewelry",
    # Memorabilia
    "collectible": "memorabilia",
    "collectibles": "memorabilia",
    "memorabilia": "memorabilia",
    # Watches
    "timepiece": "watch",
    "timepieces": "watch",
    "watch": "watch",
    "watches": "watch",
    "wristwatch": "watch",
    "wristwatches": "watch",
}


class ConfigurationError(ValueError):
    """Raised when the two user-editable settings are invalid."""


def normalize_asset_class(value: Any) -> str:
    """Return one of the eight canonical asset-class names."""
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(
            "asset_class must be set to one of: " + ", ".join(LOADER_MODULES)
        )

    # Case, surrounding whitespace, spaces, hyphens, and underscores are ignored.
    normalized = "".join(character for character in value.casefold() if character.isalnum())
    try:
        return ASSET_CLASS_ALIASES[normalized]
    except KeyError as exc:
        raise ConfigurationError(
            f"Unknown asset_class {value!r}. Expected one of: "
            + ", ".join(LOADER_MODULES)
        ) from exc


def run_loader(selected_asset_class: Any, selected_input_json: Any, *, result_callback=None) -> int:
    """Resolve the selected class and run its existing loader for one JSON file."""
    canonical_asset_class = normalize_asset_class(selected_asset_class)

    if not isinstance(selected_input_json, (str, Path)) or not str(selected_input_json).strip():
        raise ConfigurationError("input_json must be set to the path of a JSON input file")

    json_path = Path(selected_input_json).expanduser().resolve()
    if not json_path.is_file():
        raise ConfigurationError(f"JSON input file not found: {json_path}")

    module_name = LOADER_MODULES[canonical_asset_class]
    if __package__:
        module_name = f"{__package__}.{module_name}"
    loader_module = import_module(module_name)
    if result_callback is not None:
        return loader_module.main(json_path, result_callback=result_callback)
    return loader_module.main(json_path)


def main() -> int:
    return run_loader(asset_class, input_json)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}")
        raise SystemExit(2)

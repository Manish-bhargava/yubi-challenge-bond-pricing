"""Application layer: the evaluation workflow over the engine (no financial formulas here).

``evaluation_schema`` reads and validates the input document,
``market_data_service`` builds the snapshot and calendars, ``demand_service``
parses and runs optional demand analysis, ``pricing_service`` orchestrates one
evaluation, and ``result_json`` writes the versioned output document.
"""
